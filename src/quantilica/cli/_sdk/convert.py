"""Comandos ``convert`` e ``archive`` (bruto → lake)."""

from __future__ import annotations

import contextlib
import inspect
import os
from collections.abc import Callable, Iterator
from importlib.metadata import entry_points
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

import typer
from quantilica.core.logging import get_logger
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from quantilica.cli.ui import get_console, setup_rich_logging
from quantilica.cli.vigente import (
    ViewUnavailableError,
    converter_selects_versions,
    vigente_view,
)

if TYPE_CHECKING:
    from quantilica.cli.sdk import FetcherApp


# O mesmo logger de quando tudo morava em ``sdk.py``.
logger = get_logger("quantilica.cli.sdk")


# Lido pelo ``LakeWriter`` do quantilica-analytics: com ele ligado, a saída gravada
# por uma revisão anterior do conversor é reconvertida. É o canal de
# ``convert --if-converter-older`` para conversores que não recebem a opção.
IF_CONVERTER_OLDER_ENV = "QUANTILICA_IF_CONVERTER_OLDER"


@contextlib.contextmanager
def _env_flag_set(name: str, enabled: bool) -> Iterator[None]:
    """Liga a variável ``name`` (``"1"``) durante o bloco e restaura o valor anterior."""
    if not enabled:
        yield
        return
    previous = os.environ.get(name)
    os.environ[name] = "1"
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = previous


def _analysis_hint(self: FetcherApp) -> str:
    """Comando que instala o extra ``analysis`` no ambiente desta CLI.

    Usa a chave de registro do fetcher (a que ``quantilica install`` e o
    entry point conhecem, ex.: ``td``) e, se não a encontrar, o nome da
    distribuição, que ``quantilica install`` também aceita.

    Returns:
        Texto sem colchetes, seguro para ``console.print``.
    """
    key = self.name
    try:
        for ep in entry_points(group="quantilica.fetchers"):
            if ep.dist is not None and ep.dist.name == self.name:
                key = ep.name
                break
    except (
        Exception
    ):  # pragma: no cover - metadados quebrados não podem mascarar o erro
        pass
    return f"quantilica install {key} --extra analysis"


def _default_lake(self: FetcherApp) -> Path:
    """Raiz padrão do lake: ``lake_root()`` do core."""
    from quantilica.core.lake import lake_root

    return lake_root()


def _run_convert(
    self: FetcherApp,
    func: Callable[..., Any],
    input: Path,
    lake: Path,
    *,
    dataset: list[str] | None = None,
    force: bool = False,
    if_converter_older: bool = False,
) -> Any:
    """Chama ``func`` com os argumentos que ela aceita.

    Conversores legados têm a forma ``func(input, lake)``. ``dataset`` e
    ``force`` só são repassados (como keyword) quando a assinatura os aceita
    ou tem ``**kwargs``. Se o usuário pediu um deles e ``func`` não o
    aceita, sai com código 2 em vez de ignorar a opção em silêncio.

    ``if_converter_older`` é repassado como keyword quando a assinatura o
    aceita; senão vai pela variável de ambiente ``QUANTILICA_IF_CONVERTER_OLDER``
    durante a chamada, que o ``LakeWriter`` do analytics lê. Um conversor
    sem revisão declarada não é afetado, então a opção nunca é erro.
    """
    try:
        params = inspect.signature(func).parameters
    except (TypeError, ValueError):  # pragma: no cover - builtins/C callables
        params = None
    kwargs: dict[str, Any] = {}
    if params is not None:
        var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
        wanted = {"dataset": dataset or None, "force": force or None}
        for name, value in wanted.items():
            if name in params or var_kw:
                kwargs[name] = dataset if name == "dataset" else force
            elif value is not None:
                get_console().print(
                    f"[red]Erro:[/red] este conversor não suporta --{name}."
                )
                raise typer.Exit(2)
        if if_converter_older and "if_converter_older" in params:
            kwargs["if_converter_older"] = True
    # Entrada ausente não é "nada a converter": alguns conversores devolvem
    # resultado vazio sem erro nesse caso, e o lake ficaria sem aviso.
    if not input.exists():
        message = f"diretório de entrada do conversor não existe: {input}"
        get_console().print(f"[red]Erro:[/red] {escape(message)}")
        logger.error("[convert] %s", message)
        raise typer.Exit(1)
    # O conversor lê só a versão vigente de cada arquivo bruto, nunca todas
    # as versões carimbadas da pasta. Quem escolhe a vigente por conta própria
    # (``selects_versions = True``) recebe a pasta original.
    try:
        with vigente_view(input, skip=converter_selects_versions(func)) as (
            source,
            ignored,
        ):
            if ignored:
                get_console().print(
                    f"[dim]Bruto com versões antigas: {ignored} arquivo(s) fora "
                    "da conversão (só a versão vigente é lida).[/dim]"
                )
            with _env_flag_set(
                IF_CONVERTER_OLDER_ENV,
                if_converter_older and "if_converter_older" not in kwargs,
            ):
                return func(source, lake, **kwargs)
    except ViewUnavailableError as exc:
        get_console().print(f"[red]Erro:[/red] {escape(str(exc))}")
        raise typer.Exit(1) from None


def _convert_counts(result: Any) -> dict[str, Any] | None:
    """Extrai ``converted``/``skipped``/``errors`` do retorno de um conversor.

    Aceita um objeto com esses atributos ou um dicionário de contagens.
    Valores podem ser inteiros ou coleções (usa-se o tamanho nas contagens).

    Returns:
        ``{"converted": int, "skipped": int, "errors": int,
        "error_items": list}`` ou ``None`` se o retorno não tiver o formato.
    """
    keys = ("converted", "skipped", "errors")
    if isinstance(result, dict):
        raw = {k: result.get(k) for k in keys}
        present = any(k in result for k in keys)
    else:
        raw = {k: getattr(result, k, None) for k in keys}
        present = any(hasattr(result, k) for k in keys)
    if not present:
        return None

    def count(value: Any) -> int:
        if value is None:
            return 0
        if isinstance(value, int | float):
            return int(value)
        return len(value)

    errors = raw["errors"]
    items = (
        list(errors)
        if errors is not None and not isinstance(errors, int | float)
        else []
    )
    return {
        "converted": count(raw["converted"]),
        "skipped": count(raw["skipped"]),
        "errors": count(errors),
        "error_items": items,
    }


def _report_convert(self: FetcherApp, result: Any, console: Console) -> bool:
    """Imprime o sumário da conversão. Retorna ``True`` se houve erros."""
    counts = self._convert_counts(result)
    if counts is None:
        return False
    table = Table(show_header=False, box=None, pad_edge=False)
    table.add_row("[green]convertidos[/green]", str(counts["converted"]))
    table.add_row("[dim]pulados[/dim]", str(counts["skipped"]))
    table.add_row(
        "[red]erros[/red]" if counts["errors"] else "[dim]erros[/dim]",
        str(counts["errors"]),
    )
    console.print(table)
    for item in counts["error_items"]:
        console.print(f"  [red]✗[/red] {escape(str(item))}")
    return counts["errors"] > 0


def command_convert(self: FetcherApp, func: Callable[..., Any]) -> Callable[..., Any]:
    """Register the standard ``convert`` subcommand (raw → lake).

    The generated command exposes ``-i/--input``, ``--lake`` (aliases
    ``-o``/``--output``; default ``lake_root()``), ``--dataset`` (repeatable),
    ``--force``, ``--if-converter-older`` and ``--verbose``. ``func`` is called
    as ``func(input, lake, dataset=..., force=...)``; the keywords are only
    passed when its signature accepts them, so legacy ``func(input, output)``
    converters keep working. ``--if-converter-older`` reaches ``func`` as
    ``if_converter_older=True`` when it accepts the keyword, and otherwise
    through the ``QUANTILICA_IF_CONVERTER_OLDER`` environment variable for the
    duration of the call (see ``quantilica.analytics.lake.LakeWriter``).

    If ``func`` returns an object (or dict) with ``converted``, ``skipped``
    and ``errors``, a summary is rendered and the command exits with code 1
    when there are errors. An ``ImportError`` propagating from ``func`` is
    treated as missing analytical extras and exits with code 1.

    Args:
        func: Callable performing the conversion.

    Returns:
        The original ``func`` (the method can be used as a decorator).
    """
    console = get_console()
    default_lake = self._default_lake()

    @self.app.command("convert")
    def convert(
        input: Annotated[
            Path,
            typer.Option(
                "-i",
                "--input",
                help="Diretório de origem com arquivos brutos",
            ),
        ] = self.default_output,
        lake: Annotated[
            Path,
            typer.Option(
                "--lake",
                "-o",
                "--output",
                help="Raiz do lake de destino (padrão: QUANTILICA_LAKE_DIR)",
            ),
        ] = default_lake,
        dataset: Annotated[
            list[str] | None,
            typer.Option(
                "--dataset", help="Filtrar dataset(s) específico(s) a converter"
            ),
        ] = None,
        force: Annotated[
            bool,
            typer.Option(
                "--force", help="Forçar reconversão mesmo se sha256 coincidir"
            ),
        ] = False,
        if_converter_older: Annotated[
            bool,
            typer.Option(
                "--if-converter-older",
                help="Reconverter só os arquivos gravados por uma revisão "
                "anterior do conversor (ignora conversores sem revisão)",
            ),
        ] = False,
        verbose: Annotated[
            bool, typer.Option("--verbose", help="Logs detalhados")
        ] = False,
    ) -> None:
        setup_rich_logging(verbose, console=console)
        try:
            result = self._run_convert(
                func,
                input,
                lake,
                dataset=dataset,
                force=force,
                if_converter_older=if_converter_older,
            )
        except ImportError:
            console.print(
                f"[red]Erro:[/red] convert requer extras de análise: "
                f"{self._analysis_hint()}"
            )
            raise typer.Exit(1) from None
        failed = self._report_convert(result, console)
        if failed:
            console.print("[red]✗[/red] Conversão concluída com erros.")
            raise typer.Exit(1)
        console.print(f"[green]✓[/green] Conversão concluída em [dim]{lake}[/dim].")

    return func


def command_archive(
    self: FetcherApp, func: Callable[[Path, Path], Any]
) -> Callable[[Path, Path], Any]:
    """Register the standard ``archive`` subcommand.

    Mirrors :meth:`command_convert` with the canonical flags
    (``-i/--input``, ``-o/--output``, ``--verbose``) and delegates to
    ``func(input, output)``. An ``ImportError`` propagating from ``func``
    is treated as missing analytical extras and exits gracefully with
    code 1.

    Args:
        func: Callable receiving ``(input, output)`` paths and creating
            the historical archive.

    Returns:
        The original ``func`` (the method can be used as a decorator).
    """
    console = get_console()

    @self.app.command("archive")
    def archive(
        input: Annotated[
            Path,
            typer.Option(
                "-i",
                "--input",
                help="Diretório de dados a arquivar",
            ),
        ] = self.default_output,
        output: Annotated[
            Path,
            typer.Option("-o", "--output", help="Diretório do arquivo histórico"),
        ] = self.default_output,
        verbose: Annotated[
            bool, typer.Option("--verbose", help="Logs detalhados")
        ] = False,
    ) -> None:
        setup_rich_logging(verbose, console=console)
        try:
            func(input, output)
        except ImportError:
            console.print(
                f"[red]Erro:[/red] archive requer extras de análise: "
                f"{self._analysis_hint()}"
            )
            raise typer.Exit(1) from None
        console.print(f"[green]✓[/green] Arquivo criado em [dim]{output}[/dim].")

    return func
