"""Montagem dos comandos Typer (``sync``, ``check``, ``pipeline``, ``backfill``...)."""

from __future__ import annotations

import dataclasses
import datetime as dt
import inspect
import json
import os
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

import typer
from quantilica.core.logging import get_logger
from rich.markup import escape
from rich.rule import Rule
from rich.table import Table

from quantilica.cli import discovery as _discovery
from quantilica.cli._sdk.entry import _partition_label
from quantilica.cli._sdk.sync import EXIT_SYNC_PARTIAL, SYNC_WORKERS_ENVVAR
from quantilica.cli.summary import SUMMARY_SCHEMA_VERSION, SummaryRecorder
from quantilica.cli.ui import get_console, setup_rich_logging

if TYPE_CHECKING:
    from quantilica.cli.sdk import FetcherApp


# O mesmo logger de quando tudo morava em ``sdk.py``.
logger = get_logger("quantilica.cli.sdk")


def _sync_accepts_summary_json(callback: Callable[..., Any] | None) -> bool:
    """``True`` se o callback do ``sync`` tem o parâmetro ``summary_json``.

    ``inspect.signature`` segue ``__wrapped__``, então um sync embrulhado com
    ``functools.wraps`` vale pela assinatura do original.
    """
    if callback is None:
        return False
    try:
        return "summary_json" in inspect.signature(callback).parameters
    except (TypeError, ValueError):
        return False


def command_pipeline(
    self: FetcherApp, convert_func: Callable[..., Any]
) -> Callable[..., Any]:
    """Register the standard ``pipeline`` subcommand (sync → convert).

    Step 1/2 invokes the built-in ``sync`` command (same flags: groups,
    ``-o/--output``, ``--workers``, ``--dry-run``, ``--verbose``) and step
    2/2 invokes ``convert_func(output, lake)`` as in :meth:`command_convert`
    (``--lake`` defaults to ``lake_root()``; ``--parquet-dir`` is kept as an
    alias for backwards compatibility).
    With ``--dry-run`` the plan is only listed and the conversion step is
    skipped. An ``ImportError`` from ``convert_func`` is treated as
    missing analytical extras.

    Args:
        convert_func: Callable receiving ``(output, lake)`` paths and
            performing the conversion.

    Returns:
        The original ``convert_func`` (usable as a decorator).
    """
    console = get_console()
    default_lake = self._default_lake()
    # A opção só aparece na ajuda do pipeline se o 'sync' registrado a aceita
    # (um sync próprio, p. ex. com build_default_commands=False, pode não ter):
    # quem sonda a ajuda (um agendador) não pode ter falso positivo.
    summary_visible = _sync_accepts_summary_json(self._registered_sync())

    @self.app.command("pipeline")
    def pipeline(
        ctx: typer.Context,
        groups: Annotated[
            list[str] | None,
            typer.Argument(
                help="Grupos a baixar. Use 'list' para ver grupos "
                "disponíveis. Padrão: todos."
            ),
        ] = None,
        output: Annotated[
            Path | None,
            typer.Option("-o", "--output", help="Diretório de saída"),
        ] = None,
        lake: Annotated[
            Path | None,
            typer.Option(
                "--lake",
                "--parquet-dir",
                help="Raiz do lake de destino (padrão: QUANTILICA_LAKE_DIR)",
            ),
        ] = None,
        workers: Annotated[
            int,
            typer.Option(
                "--workers",
                envvar=SYNC_WORKERS_ENVVAR,
                min=1,
                help="Downloads paralelos (o padrão e a variável de ambiente "
                "aparecem ao lado).",
            ),
        ] = 4,
        dry_run: Annotated[
            bool, typer.Option("--dry-run", help="Listar arquivos sem baixar")
        ] = False,
        verbose: Annotated[
            bool, typer.Option("--verbose", help="Logs detalhados")
        ] = False,
        # Valor-padrão (não Annotated): 'hidden' depende de uma variável do
        # fechamento, que as anotações adiadas (__future__) não enxergam.
        summary_json: Path | None = typer.Option(  # noqa: B008
            None,
            "--summary-json",
            help="Resumo JSON do passo de download (o mesmo do 'sync'; "
            "o exit_code do arquivo é o do download, não o do pipeline).",
            hidden=not summary_visible,
        ),
    ) -> None:
        setup_rich_logging(verbose, console=console)
        actual_output = output or self.default_output
        lake_out = lake or default_lake
        # Só repassa quando pedido: um 'sync' sobrescrito por um fetcher
        # pode não conhecer a opção.
        sync_extra: dict[str, Any] = {}

        console.print(Rule("[bold]Passo 1/2: Download[/bold]"))
        # O 'sync' efetivo: o que o typer resolve pelo nome (o último
        # registrado), padrão ou do plugin, chamado só com o que ele aceita.
        sync_callback = self._registered_sync()
        sync_cmd = self._sync_command() if sync_callback is not None else None
        if sync_cmd is None:
            console.print(
                "[red]Erro:[/red] pipeline requer o comando 'sync' "
                "(build_default_commands=True)."
            )
            raise typer.Exit(1) from None
        sync_kwargs = self._pipeline_sync_kwargs(
            sync_cmd,
            ctx,
            groups=groups,
            output=actual_output,
            dry_run=dry_run,
            workers=workers,
            verbose=verbose,
        )
        if sync_kwargs is None:
            raise typer.Exit(2)
        if summary_json is not None:
            if _sync_accepts_summary_json(sync_callback):
                sync_extra["summary_json"] = summary_json
            else:
                print(
                    "[Aviso] o 'sync' deste fetcher não aceita --summary-json; "
                    "o pipeline segue sem o resumo.",
                    file=sys.stderr,
                )
        sync_partial = False
        try:
            # O callback do typer preenche com o padrão do click o que não vai
            # nos argumentos (sem os OptionInfo dos padrões em estilo
            # 'x: T = typer.Option(...)').
            ctx.invoke(sync_cmd.callback, **sync_kwargs, **sync_extra)
        except typer.Exit as exc:
            # Falha parcial não impede converter o que já baixou; o código
            # parcial é devolvido ao final. Falha total ou outros códigos
            # interrompem o pipeline como antes.
            if exc.exit_code != EXIT_SYNC_PARTIAL:
                raise
            sync_partial = True

        if dry_run:
            console.print(
                "\n[yellow]Dry-run:[/yellow] conversão (passo 2/2) não executada."
            )
            return

        console.print(Rule("[bold]Passo 2/2: Conversão[/bold]"))
        try:
            result = self._run_convert(convert_func, actual_output, lake_out)
        except ImportError:
            console.print(
                f"[red]Erro:[/red] pipeline (conversão) requer extras de "
                f"análise: {self._analysis_hint()}"
            )
            raise typer.Exit(1) from None
        if self._report_convert(result, console):
            console.print("[red]✗[/red] Pipeline concluído com erros na conversão.")
            raise typer.Exit(1)
        if sync_partial:
            console.print(
                "[yellow]![/yellow] Pipeline concluído com download parcial: "
                f"lake em [dim]{lake_out}[/dim]."
            )
            raise typer.Exit(EXIT_SYNC_PARTIAL)
        console.print(
            f"[green]✓[/green] Pipeline concluído: lake em [dim]{lake_out}[/dim]."
        )

    return convert_func


def command_backfill(
    self: FetcherApp,
    units: Callable[[], Iterable[str]],
    run_unit: Callable[..., None],
    *,
    name: str = "backfill",
    help: str = "Executar carga histórica (backfill) com checkpoint",
) -> None:
    """Register a backfill subcommand with persistent checkpointing (P5).

    Units completed are tracked in ``<output>/.backfill/<name>.json``.
    By default execution resumes from previous checkpoint (``--resume``);
    use ``--restart`` to ignore existing checkpoints.
    Handles SIGINT gracefully by persisting state before exit.
    """
    console = get_console()

    @self.app.command(name, help=help)
    def backfill(
        output: Annotated[
            Path | None,
            typer.Option("-o", "--output", help="Diretório de saída"),
        ] = None,
        resume: Annotated[
            bool,
            typer.Option(
                "--resume/--restart",
                help="Retomar do checkpoint ou reiniciar",
            ),
        ] = True,
        verbose: Annotated[
            bool, typer.Option("--verbose", help="Logs detalhados")
        ] = False,
        rateio: Annotated[
            bool,
            typer.Option(
                "--rateio",
                help="Carga histórica de rateio e ganhadores por município",
            ),
        ] = False,
        regional: Annotated[
            bool,
            typer.Option(
                "--regional",
                help="Carga de séries regionais e de municípios",
            ),
        ] = False,
    ) -> None:
        setup_rich_logging(verbose, console=console)
        actual_output = output or self.default_output
        backfill_dir = actual_output / ".backfill"
        backfill_dir.mkdir(parents=True, exist_ok=True)
        checkpoint_path = backfill_dir / f"{name}.json"

        completed: set[str] = set()
        failed: dict[str, str] = {}

        if resume and checkpoint_path.is_file():
            try:
                with open(checkpoint_path, encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    completed = set(data.get("completed", []))
                    failed = dict(data.get("failed", {}))
                    console.print(
                        f"[dim]Checkpoint carregado: {len(completed)} "
                        f"concluídos, {len(failed)} com erro.[/dim]"
                    )
            except Exception as exc:
                console.print(f"[yellow]Aviso:[/yellow] Falha ao ler checkpoint: {exc}")

        def save_checkpoint() -> None:
            tmp_checkpoint = checkpoint_path.with_suffix(".tmp")
            payload = {
                "name": name,
                "updated_at": dt.datetime.now(dt.UTC).isoformat(),
                "completed": sorted(completed),
                "failed": failed,
            }
            with open(tmp_checkpoint, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            tmp_checkpoint.replace(checkpoint_path)

        import inspect

        kwargs: dict[str, Any] = {}
        if rateio:
            kwargs["rateio"] = True
        if regional:
            kwargs["regional"] = True

        units_sig = inspect.signature(units)
        params = units_sig.parameters
        unit_call_args: list[Any] = []
        if len(params) >= 1 and list(params.keys())[0] not in (
            "rateio",
            "regional",
        ):
            unit_call_args.append(actual_output)
        unit_call_kwargs = {k: v for k, v in kwargs.items() if k in params}
        unit_list = list(units(*unit_call_args, **unit_call_kwargs))
        total = len(unit_list)
        # Falha de unidade que a lista atual não gera mais (ex.: uma unidade
        # de erro de uma listagem que agora funciona) nunca vai rodar de
        # novo: não pode prender o backfill em saída 1 para sempre.
        current_units = set(unit_list)
        vanished = [u for u in failed if u not in current_units]
        for unit in vanished:
            del failed[unit]
        if vanished:
            logger.info(
                "[backfill] %d falha(s) do checkpoint de unidade(s) fora da "
                "lista atual, descartada(s): %s",
                len(vanished),
                ", ".join(vanished[:10]) + (" ..." if len(vanished) > 10 else ""),
            )
        remaining = [u for u in unit_list if u not in completed]
        console.print(f"Iniciando {name}: {len(remaining)}/{total} unidades pendentes.")

        run_sig = inspect.signature(run_unit)
        takes_output = len(run_sig.parameters) >= 2

        try:
            for unit in remaining:
                try:
                    if takes_output:
                        run_unit(unit, actual_output)
                    else:
                        run_unit(unit)
                    completed.add(unit)
                    failed.pop(unit, None)
                except Exception as exc:
                    failed[unit] = str(exc)
                    console.print(f"  [red]✗[/red] {unit}: {exc}")
                save_checkpoint()
        except KeyboardInterrupt:
            save_checkpoint()
            console.print(
                "\n[yellow]Interrompido por SIGINT. Checkpoint salvo.[/yellow]"
            )
            raise typer.Exit(130) from None

        save_checkpoint()
        if failed:
            console.print(
                f"[red]Backfill concluído com {len(failed)} falhas em "
                f"{total} unidades.[/red]"
            )
            raise typer.Exit(1)
        console.print(
            f"[green]✓[/green] Backfill {name} concluído com sucesso "
            f"({total} unidades)."
        )


def _registered_sync(self: FetcherApp) -> Callable[..., Any] | None:
    """Callback do comando ``sync`` efetivo neste app, se houver.

    Quando mais de um ``sync`` foi registrado (o padrão do ``FetcherApp`` e
    um do plugin, por exemplo), o typer fica com o ÚLTIMO de cada nome; é
    esse que o usuário executa e que o ``pipeline`` precisa chamar.
    """
    found: Callable[..., Any] | None = None
    for cmd in self.app.registered_commands:
        callback = cmd.callback
        name = cmd.name
        if name is None and callback is not None:
            # nome padrão do typer: o da função, com "_" virando "-"
            name = callback.__name__.lower().replace("_", "-")
        if name == "sync" and callback is not None:
            found = callback
    return found


def _sync_command(self: FetcherApp) -> Any | None:
    """O comando ``sync`` como o typer o resolve por nome (objeto do click)."""
    try:
        root = typer.main.get_command(self.app)
    except Exception:  # noqa: BLE001 - app sem comandos/typer incompatível
        return None
    commands = getattr(root, "commands", None)
    return commands.get("sync") if commands else None


def _pipeline_sync_kwargs(
    sync_cmd: Any,
    ctx: typer.Context,
    *,
    groups: list[str] | None,
    output: Path,
    dry_run: bool,
    workers: int,
    verbose: bool,
) -> dict[str, Any] | None:
    """Argumentos do ``pipeline`` que o ``sync`` efetivo sabe receber.

    Só repassa o que o comando do click declara. O que o ``pipeline``
    precisa de verdade (``output``, ``--dry-run`` pedido, grupos pedidos)
    e o ``sync`` não aceita é erro claro (mensagem em stdout, retorna
    ``None``); ``workers`` e ``verbose`` são opcionais e ficam de fora sem
    erro (``--workers`` na linha de comando avisa em stderr).

    Os grupos vão para o parâmetro ``groups`` ou, se não houver, para o
    único argumento posicional variádico do ``sync`` (ex.: ``datasets``).
    """
    console = get_console()
    params = {p.name: p for p in sync_cmd.params if p.name}
    kwargs: dict[str, Any] = {}

    def refuse(what: str) -> None:
        console.print(
            f"[red]Erro:[/red] o 'sync' deste fetcher não aceita {what}, "
            "que o pipeline precisa repassar; rode 'sync' e 'convert' em "
            "separado."
        )

    if "output" not in params:
        refuse("-o/--output")
        return None
    kwargs["output"] = output

    if "dry_run" in params:
        kwargs["dry_run"] = dry_run
    elif dry_run:
        refuse("--dry-run")
        return None

    if groups:
        target = "groups" if "groups" in params else None
        if target is None:
            variadic = [
                n
                for n, p in params.items()
                if getattr(p, "param_type_name", "") == "argument"
                and getattr(p, "nargs", 1) == -1
            ]
            if len(variadic) == 1:
                target = variadic[0]
        if target is None:
            refuse("grupos como argumento")
            return None
        kwargs[target] = groups

    if "workers" in params:
        kwargs["workers"] = workers
    else:
        source = ctx.get_parameter_source("workers")
        if source is not None and source.name == "COMMANDLINE":
            print(
                "[Aviso] o 'sync' deste fetcher não aceita --workers; "
                "o pipeline segue sem a opção.",
                file=sys.stderr,
            )
    if "verbose" in params:
        kwargs["verbose"] = verbose
    required = [
        f"--{n.replace('_', '-')}"
        if getattr(p, "param_type_name", "") != "argument"
        else n
        for n, p in params.items()
        if getattr(p, "required", False) and n not in kwargs
    ]
    if required:
        refuse(f"rodar sem {', '.join(required)} (obrigatório no 'sync' dele)")
        return None
    return kwargs


def _build_commands(self: FetcherApp) -> None:
    console = get_console()

    @self.app.command("sync")
    def sync(
        groups: Annotated[
            list[str] | None,
            typer.Argument(
                help="Grupos a baixar. Use 'list' para ver grupos disponíveis. Padrão: todos."
            ),
        ] = None,
        output: Annotated[
            Path | None, typer.Option("-o", "--output", help="Diretório de saída")
        ] = None,
        dry_run: Annotated[
            bool, typer.Option("--dry-run", help="Listar arquivos sem baixar")
        ] = False,
        workers: Annotated[
            int,
            typer.Option(
                "--workers",
                envvar=SYNC_WORKERS_ENVVAR,
                min=1,
                help="Downloads paralelos (o padrão e a variável de ambiente "
                "aparecem ao lado).",
            ),
        ] = 4,
        from_plan: Annotated[
            Path | None,
            typer.Option(
                "--from-plan",
                help="Baixar somente as entradas com ação 'download' "
                "de um plano gerado por 'check' (ignora a seleção "
                "de grupos).",
            ),
        ] = None,
        force: Annotated[
            bool,
            typer.Option(
                "--force",
                help="Ignora a checagem de frescor local (arquivo/sidecar) "
                "e baixa todas as entradas selecionadas (útil com --from-plan)",
            ),
        ] = False,
        verbose: Annotated[
            bool, typer.Option("--verbose", help="Logs detalhados")
        ] = False,
        summary_json: Annotated[
            Path | None,
            typer.Option(
                "--summary-json",
                help="Grava neste arquivo (atômico) um resumo JSON da "
                "execução: contadores, bytes, erros e código de saída "
                f"(esquema versão {SUMMARY_SCHEMA_VERSION}). Não altera o "
                "código de saída do comando.",
            ),
        ] = None,
    ) -> None:
        setup_rich_logging(verbose, console=console)
        actual_output = output or self.default_output
        with SummaryRecorder(
            summary_json,
            fetcher=self.name,
            command="sync",
            stats_source=lambda: self.last_download_stats,
        ) as recorder:
            self.last_download_stats = None
            self._run_sync(
                recorder,
                groups=groups,
                output=actual_output,
                dry_run=dry_run,
                workers=workers,
                from_plan=from_plan,
                force=force,
            )

    @self.app.command("check")
    def check(
        groups: Annotated[
            list[str] | None,
            typer.Argument(
                help="Grupos a verificar. Use 'list' para ver grupos disponíveis. Padrão: todos."
            ),
        ] = None,
        output: Annotated[
            Path | None, typer.Option("-o", "--output", help="Diretório de saída")
        ] = None,
        workers: Annotated[
            int, typer.Option("--workers", help="Verificações paralelas")
        ] = 4,
        as_json: Annotated[
            bool,
            typer.Option(
                "--json",
                help="Imprime o plano em JSON (para 'sync --from-plan')",
            ),
        ] = False,
        out: Annotated[
            Path | None,
            typer.Option(
                "--out",
                help="Grava o plano JSON neste arquivo (atômico) e imprime "
                "só um resumo; prevalece sobre --json",
            ),
        ] = None,
        verbose: Annotated[
            bool, typer.Option("--verbose", help="Logs detalhados")
        ] = False,
    ) -> None:
        setup_rich_logging(verbose, console=console)
        actual_output = output or self.default_output

        try:
            target_groups = self.resolve_groups(groups)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            console.print(f"Grupos válidos: {', '.join(self.all_keys)}")
            raise typer.Exit(1) from None

        entries, empty = self._list_catalog(target_groups, tolerant=True)
        empty_message = self._guard_catalog(target_groups, entries, empty)
        # O plugin pode abortar o check por conta própria (ex.: falha de
        # descoberta): ele roda antes da mensagem de catálogo vazio.
        _discovery.abort_check(self)
        plan = self.check_datasets(entries, actual_output, workers=workers)
        if empty_message is not None:
            console.print(f"[red]Erro:[/red] {escape(empty_message)}")
            raise typer.Exit(1)
        if not entries:
            plan = dataclasses.replace(plan, expected_empty=True)

        if out is not None:
            tmp = out.with_name(f".{out.name}.{os.getpid()}.tmp")
            try:
                out.parent.mkdir(parents=True, exist_ok=True)
                try:
                    tmp.write_text(plan.to_json(), encoding="utf-8")
                    os.replace(tmp, out)
                finally:
                    tmp.unlink(missing_ok=True)
            except OSError as exc:
                console.print(f"[red]Falha ao gravar o plano em {out}: {exc}[/red]")
                raise typer.Exit(1) from None
            console.print(f"{plan.summary_line()} Plano gravado em {out}")
        elif as_json:
            print(plan.to_json())
        else:
            plan.render_table()

    @self.app.command("list")
    def cmd_list(
        verbose: Annotated[
            bool, typer.Option("--verbose", help="Logs detalhados")
        ] = False,
    ) -> None:
        setup_rich_logging(verbose, console=console)

        for group_id, group_info in self.groups.items():
            table = Table(
                "ID",
                "Partição",
                "Extensão",
                "URL",
                title=f"[bold]{group_id}[/bold] — {group_info.get('name', '')}",
            )
            for entry in self.list_datasets(group_id):
                table.add_row(
                    entry.get("id", ""),
                    _partition_label(entry) or "—",
                    entry.get("ext", ""),
                    entry.get("url", ""),
                )
            console.print(table)

        total = sum(len(self.list_datasets(g)) for g in self.all_group_keys)
        console.print(f"\n[bold]{total}[/bold] dataset(s) no catálogo.")
