"""Comandos `quantilica lake` — selecionar, construir e auditar o lake.

Fluxo: bruto local -> ``select`` (visão só com a versão vigente de cada
arquivo) -> ``build`` (visão -> Parquet) -> ``audit`` (prova que o lake está
completo e íntegro). O ledger do acervo é opcional em todas as etapas.
``propor-contrato`` lê o lake (sem escrever nele) e rascunha o contrato de
colunas de cada dataset de uma fonte. ``rotular`` devolve um dataset com os
rótulos dos domínios (``dominio-colunas`` e ``dominio-<x>``) juntados.

``select`` só depende do ``quantilica-core``. ``build`` e ``audit`` usam o
``quantilica-analytics`` (extra ``lake``), importado só quando o comando roda,
de modo que ``--help`` funciona sem ele.
"""

from __future__ import annotations

import inspect
import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Annotated, Any, cast

import typer
from rich.console import Console
from rich.logging import RichHandler
from rich.markup import escape

if TYPE_CHECKING:
    from quantilica.core.lake import LinkMode as CoreLinkMode

app = typer.Typer(
    help=(
        "Montar e auditar o lake: bruto local → select → build → audit; "
        "propor-contrato rascunha o contrato de colunas; rotular junta os rótulos "
        "dos domínios."
    ),
    no_args_is_help=True,
)

console = Console()
err_console = Console(stderr=True)

ANALYTICS_HINT = (
    'pip install "quantilica-cli[lake]"  (ou: pip install quantilica-analytics)'
)
CORE_HINT = "pip install --upgrade quantilica-core"

EXIT_FAILURE = 1
EXIT_USAGE = 2
EXIT_INTERRUPTED = 130


class LinkMode(StrEnum):
    """Como os arquivos entram na visão (ver ``materialize_view``)."""

    hardlink = "hardlink"
    symlink = "symlink"
    copy = "copy"


def _fail(message: str, code: int = EXIT_FAILURE) -> typer.Exit:
    """Escreve ``message`` em stderr e devolve a saída a ser levantada."""
    err_console.print(f"[red]Erro:[/red] {escape(message)}", highlight=False)
    return typer.Exit(code)


def _missing_analytics(command: str, exc: ImportError) -> typer.Exit:
    return _fail(
        f"'quantilica lake {command}' requer o quantilica-analytics "
        f"({exc}). Instale com: {ANALYTICS_HINT}"
    )


def _split_sources(value: str | None) -> list[str] | None:
    """Converte ``"a,b"`` em ``["a", "b"]``; vazio vira ``None`` (todas)."""
    if value is None:
        return None
    sources = [part.strip() for part in value.split(",") if part.strip()]
    if not sources:
        raise _fail("--sources está vazio: informe fontes separadas por vírgula.", 2)
    return sources


def _selects_versions(source: str) -> bool:
    """Se o conversor instalado de ``source`` declara ``selects_versions``.

    Esse conversor escolhe a versão vigente por conta própria e recebe de
    propósito várias versões do mesmo arquivo. Sem conversor instalado (ou com
    erro ao carregá-lo) devolve ``False``: vale o comportamento geral.
    """
    from quantilica.cli.vigente import converter_selects_versions

    try:
        from quantilica.core.lake import load_lake_converter

        converter = load_lake_converter(source)
    except Exception:
        return False
    return converter_selects_versions(converter, getattr(converter, "convert", None))


def _self_selecting_sources(raw: Path) -> list[str]:
    """Pastas de fonte de ``raw`` cujo conversor declara ``selects_versions``."""
    return sorted(
        entry.name
        for entry in raw.iterdir()
        if entry.is_dir() and _selects_versions(entry.name)
    )


def _files_to_link(root: Path) -> list[str]:
    """Arquivos de ``root`` (relativos, manifestos incluídos, sem ``*.tmp``): o que
    ``_link_all_files`` liga."""
    import os

    rels: list[str] = []
    for current, _, names in os.walk(root):
        base = Path(current).relative_to(root)
        rels.extend(
            (base / name).as_posix() for name in names if not name.endswith(".tmp")
        )
    return rels


def _current_data_files(rels: list[str]) -> list[str]:
    """Os arquivos de dados (sem manifestos) que ``select_current`` escolheria."""
    from quantilica.core.lake import select_current
    from quantilica.core.manifests import MANIFEST_SIDECAR_SUFFIX

    return [r for r in select_current(rels) if not r.endswith(MANIFEST_SIDECAR_SUFFIX)]


_SHA256 = re.compile(r"[0-9a-fA-F]{64}")
_NAME_STAMP = re.compile(r"@(\d{8})(?:T(\d{6}))?")
_RESOURCE_UUID = re.compile(
    r"/resource/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/",
    re.IGNORECASE,
)


def _in_place(src: Path, dst: Path) -> bool:
    """``dst`` já é ``src``: o mesmo arquivo ou uma cópia dele (tamanho e mtime)."""
    import os

    if not os.path.lexists(dst):
        return False
    try:
        if os.path.samefile(src, dst):
            return True
        if os.path.islink(dst) or not os.path.isfile(dst):
            return False
        a, b = src.stat(), dst.stat()
    except OSError:
        return False
    # copy2 preserva o mtime; 2 s de folga para sistemas que o arredondam (FAT)
    return a.st_size == b.st_size and abs(a.st_mtime_ns - b.st_mtime_ns) < 2_000_000_000


def _place_file(src: Path, dst: Path, mode: str) -> str:
    """Põe ``src`` em ``dst`` pelo ``mode``, recuando hardlink → symlink → cópia.

    O vínculo nasce com nome temporário e é renomeado sobre ``dst``: quem lê
    nunca vê o arquivo faltando. Devolve o modo que funcionou.
    """
    import os
    import shutil

    chain = ["hardlink", "symlink", "copy"]
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_dir() and not dst.is_symlink():
        shutil.rmtree(dst)
    tmp = dst.with_name(f".{dst.name}.{os.getpid()}.tmp")
    for attempt in chain[chain.index(mode) :]:
        tmp.unlink(missing_ok=True)
        try:
            if attempt == "hardlink":
                os.link(src, tmp)
            elif attempt == "symlink":
                os.symlink(os.path.abspath(src), tmp)
            else:
                shutil.copy2(src, tmp)
        except OSError:
            tmp.unlink(missing_ok=True)
            if attempt == "copy":
                raise
            continue
        os.replace(tmp, dst)
        return attempt
    raise AssertionError("unreachable")  # pragma: no cover


def _read_manifest_url_sha(path: Path) -> tuple[str, str]:
    """``(url, sha256)`` do manifesto ao lado de ``path``; vazios sem manifesto."""
    from quantilica.core.manifests import read_manifest_sidecar

    manifest = read_manifest_sidecar(path)
    if manifest is None:
        return "", ""
    return (manifest.url or "").strip(), (manifest.sha256 or "").lower()


def _resource_identity(rel: str, url: str) -> tuple[str, str]:
    """Identidade do recurso de uma versão (a mesma regra do conversor de seleção
    própria e do ledger): na mesma pasta, o id do recurso no CKAN (da URL) ou a
    URL sem consulta; sem URL, o nome sem carimbo."""
    from urllib.parse import urlsplit

    from quantilica.core.lake import file_key

    folder = PurePosixPath(rel).parent.as_posix()
    if not url:
        return folder, "n:" + file_key(PurePosixPath(rel).name).lower()
    match = _RESOURCE_UUID.search(url)
    if match:
        return folder, "r:" + match[1].lower()
    parts = urlsplit(url)
    return folder, (
        f"u:{parts.scheme.lower()}://{parts.netloc.lower()}{parts.path.rstrip('/')}"
    )


def _name_stamp(rel: str) -> str:
    match = _NAME_STAMP.search(PurePosixPath(rel).name)
    return f"{match[1]}{match[2] or '000000'}" if match else ""


def _own_source_exclusions(
    root: Path, name: str, rels: list[str], exclude: list[str]
) -> tuple[set[str], set[str]]:
    """Exclusões de ``--exclude`` numa fonte de seleção própria.

    Devolve ``(excluídos, anteriores)``: os arquivos de dados que o ``--exclude``
    aponta (caminho ``<fonte>/<rel>`` ou sha256) e as versões anteriores do mesmo
    recurso que saem junto. Como o conversor converte a versão mais nova de cada
    recurso entre as que estão na visão, excluir a mais nova (todas as versões do
    carimbo mais novo) traria a anterior de volta; então as anteriores saem
    também, a regra do ledger (exclusão comum faz o mês sumir). O recurso é o da
    URL do manifesto; a "mais nova" é a do carimbo ``@AAAAMMDD`` do nome.
    """
    from quantilica.core.manifests import MANIFEST_SIDECAR_SUFFIX

    digests: set[str] = set()
    paths: set[str] = set()
    prefix = f"{name}/"
    for entry in exclude:
        text = entry.strip().replace("\\", "/")
        if _SHA256.fullmatch(text):
            digests.add(text.lower())
        elif text.startswith(prefix):
            paths.add(PurePosixPath(text[len(prefix) :]).as_posix())
    if not digests and not paths:
        return set(), set()
    data = [r for r in rels if not r.endswith(MANIFEST_SIDECAR_SUFFIX)]
    info = {r: _read_manifest_url_sha(root / r) for r in data}
    excluded: set[str] = set()
    for rel in data:
        sha = info[rel][1]
        if digests and not sha:
            from quantilica.core.files import sha256_file

            sha = sha256_file(root / rel).lower()
        if rel in paths or (sha and sha in digests):
            excluded.add(rel)
    if not excluded:
        return set(), set()
    groups: dict[tuple[str, str], list[str]] = {}
    for rel in data:
        groups.setdefault(_resource_identity(rel, info[rel][0]), []).append(rel)
    behind: set[str] = set()
    for members in groups.values():
        if not excluded.intersection(members):
            continue
        newest = max(_name_stamp(r) for r in members)
        top = [r for r in members if _name_stamp(r) == newest]
        if all(r in excluded for r in top):
            behind.update(r for r in members if _name_stamp(r) != newest)
    return excluded, behind - excluded


def _sync_all_files(
    source: Path, dest: Path, mode: str, skip: set[str] | None = None
) -> dict[str, int]:
    """Sincroniza ``dest`` com todos os arquivos de ``source``, de todas as versões.

    Incremental: liga o que falta, mantém o que já está no lugar (o mesmo
    arquivo, ou uma cópia de mesmo tamanho e mtime) e remove só o que sumiu do
    bruto (ou entrou em ``skip``, junto do manifesto), mais as pastas que ficaram
    vazias. Nunca apaga a pasta para recriá-la. Mesmo recuo de
    ``materialize_view`` (hardlink, symlink, cópia); ignora ``*.tmp``. Devolve
    ``files`` (total na pasta), um contador por modo, ``kept`` e ``removed``.
    """
    import os

    from quantilica.core.manifests import MANIFEST_SIDECAR_SUFFIX

    drop = set(skip or ())
    drop |= {f"{rel}{MANIFEST_SIDECAR_SUFFIX}" for rel in drop}
    wanted = [rel for rel in _files_to_link(source) if rel not in drop]
    counts = {"hardlink": 0, "symlink": 0, "copy": 0, "kept": 0, "removed": 0}
    for rel in sorted(wanted):
        src, dst = source / rel, dest / rel
        if _in_place(src, dst):
            counts["kept"] += 1
        else:
            counts[_place_file(src, dst, mode)] += 1
    counts["files"] = len(wanted)
    keep = set(wanted)
    if dest.is_dir():
        for current, dirs, names in os.walk(dest, topdown=False):
            base = Path(current).relative_to(dest)
            for entry in names:
                if (base / entry).as_posix() not in keep:
                    (Path(current) / entry).unlink()
                    counts["removed"] += 1
            for entry in dirs:
                directory = Path(current) / entry
                if directory.is_symlink():
                    directory.unlink()
                    counts["removed"] += 1
                else:
                    try:
                        directory.rmdir()
                    except OSError:  # não vazia: guarda parte da visão
                        pass
    return counts


def _check_no_overlap(raw: Path, out: Path) -> None:
    """``raw`` e ``out`` não podem ser a mesma pasta nem uma conter a outra."""
    raw_real, out_real = raw.resolve(), out.resolve()
    if (
        raw_real == out_real
        or raw_real in out_real.parents
        or out_real in raw_real.parents
    ):
        raise ValueError(f"raw ({raw}) and out ({out}) must not overlap.")


def _add_summaries(parts: list[Any]) -> dict[str, int]:
    keys = ("files", "hardlink", "symlink", "copy", "kept", "excluded", "removed")
    return {k: sum(getattr(p, k) for p in parts) for k in keys}


def _select_with_own(
    raw: Path,
    out: Path,
    mode: str,
    exclude: list[str],
    own: list[str],
) -> tuple[dict[str, int], dict[str, dict[str, int]]]:
    """``lake select`` quando há fontes de seleção própria.

    Cada pasta de fonte tem a sua rodada: as comuns passam por ``materialize_view``
    (só a versão vigente de cada arquivo) e as de seleção própria são sincronizadas
    de forma incremental (``_sync_all_files``). Assim ``out/<fonte>`` das últimas
    nunca é apagado para ser recriado (nem some da visão durante a execução, nem
    copia tudo de novo em ``--mode copy``). Entradas de ``--exclude`` valem nas duas;
    nas de seleção própria, excluir a versão mais nova de um recurso tira também as
    anteriores do mesmo recurso (``_own_source_exclusions``).
    """
    import os
    import shutil

    from quantilica.core.lake import materialize_view

    sources = sorted(e.name for e in raw.iterdir() if e.is_dir())
    stray = sorted(e.name for e in raw.iterdir() if not e.is_dir())
    if stray:
        err_console.print(
            f"[yellow]Aviso:[/yellow] {len(stray)} arquivo(s) soltos na raiz de "
            f"{escape(str(raw))} (por exemplo: {escape(', '.join(stray[:3]))}) ficam "
            "fora da visão: o bruto é uma pasta por fonte.",
            highlight=False,
        )
    parts: list[Any] = []
    removed_extra = 0
    for name in sources:
        if name in own:
            continue
        prefix = f"{name}/"
        local: list[str] = []
        for entry in exclude:
            text = entry.strip().replace("\\", "/")
            if _SHA256.fullmatch(text):
                local.append(text)
            elif text.startswith(prefix):
                local.append(text[len(prefix) :])
        parts.append(
            materialize_view(
                raw / name,
                out / name,
                mode=cast("CoreLinkMode", mode),
                exclude=local or None,
            )
        )
    # pastas da visão que não são mais fonte do bruto
    if out.is_dir():
        for entry in out.iterdir():
            if entry.name in sources:
                continue
            if entry.is_dir() and not entry.is_symlink():
                removed_extra += sum(len(f) for _, _, f in os.walk(entry)) or 1
                shutil.rmtree(entry)
            else:
                entry.unlink()
                removed_extra += 1
    totals = _add_summaries(parts)
    totals["removed"] += removed_extra
    linked: dict[str, dict[str, int]] = {}
    for name in own:
        rels = _files_to_link(raw / name)
        gone, behind = _own_source_exclusions(raw / name, name, rels, exclude)
        counts = _sync_all_files(raw / name, out / name, mode, gone | behind)
        counts["excluded"] = len(gone)
        counts["behind"] = len(behind)
        if behind:
            examples = ", ".join(sorted(f"{name}/{r}" for r in behind)[:3])
            err_console.print(
                f"[yellow]Aviso:[/yellow] --exclude tirou a versão mais nova de "
                f"{len(gone)} recurso(s) de {escape(name)}; {len(behind)} versão(ões) "
                f"anterior(es) do mesmo recurso saem junto (por exemplo: "
                f"{escape(examples)}), para o conversor não converter a anterior.",
                highlight=False,
            )
        linked[name] = counts
        for key in ("hardlink", "symlink", "copy", "kept", "removed", "files"):
            totals[key] += counts[key]
        totals["excluded"] += counts["excluded"]
    return totals, linked


def _warn_multiple_versions(input: Path, sources: list[str] | None) -> None:
    """Avisa em stderr quando uma fonte de ``--sources`` tem mais de uma versão
    do mesmo arquivo em ``input``.

    O build converte tudo o que está na entrada; ela deveria ser a visão
    vigente (``lake select``). Só avisa: não muda o que o build faz. Sem
    ``--sources`` não varre nada: seria percorrer o input inteiro (o lake todo)
    só para avisar, e o build já lê essas pastas. Fontes cujo conversor declara
    ``selects_versions`` ficam de fora: elas recebem várias versões de propósito.
    """
    from quantilica.cli.vigente import superseded_versions

    if not sources:
        return
    names = sources
    old: list[str] = []
    for name in names:
        folder = input / name
        if folder.is_dir() and not _selects_versions(name):
            old.extend(f"{name}/{rel}" for rel in superseded_versions(folder))
    if not old:
        return
    examples = ", ".join(old[:3]) + (", ..." if len(old) > 3 else "")
    err_console.print(
        f"[yellow]Aviso:[/yellow] {escape(str(input))} tem {len(old)} arquivo(s) "
        "com versão mais nova do mesmo arquivo (por exemplo: "
        f"{escape(examples)}). O build converte todos; a entrada deveria ser a "
        "visão vigente: rode 'quantilica lake select' e use a pasta dela em "
        "--input.",
        highlight=False,
    )


def _read_list(path: Path) -> list[str]:
    """Lê um arquivo texto com um item por linha (vazias e ``#`` ignoradas)."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise _fail(f"não consegui ler {path}: {exc}") from exc
    items: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            items.append(line)
    return items


@contextmanager
def _log_to_stderr() -> Iterator[None]:
    """Mostra o andamento (INFO do logger ``quantilica``) em stderr.

    O logger ``quantilica`` (core e analytics) ganha um handler próprio e deixa
    de propagar para a raiz, cujo handler escreve em stdout e sujaria a saída
    ``--json``. O estado anterior é restaurado ao sair.
    """
    logger = logging.getLogger("quantilica")
    saved = (logger.handlers, logger.level, logger.propagate)
    logger.handlers = [
        RichHandler(
            console=err_console,
            show_path=False,
            show_time=True,
            show_level=False,
            rich_tracebacks=True,
        )
    ]
    logger.setLevel(logging.INFO)
    logger.propagate = False
    try:
        yield
    finally:
        logger.handlers, logger.level, logger.propagate = saved


@app.command("select")
def select(
    raw: Annotated[
        Path,
        typer.Option(
            "--raw",
            help="Diretório do bruto (uma pasta por fonte)",
            exists=True,
            file_okay=False,
        ),
    ],
    out: Annotated[
        Path,
        typer.Option(
            "--out",
            help="Diretório da visão vigente (usado só para a visão)",
            file_okay=False,
        ),
    ],
    mode: Annotated[
        LinkMode,
        typer.Option(
            "--mode",
            help="Como os arquivos entram na visão; se falhar, recua "
            "hardlink → symlink → cópia",
        ),
    ] = LinkMode.hardlink,
    exclude: Annotated[
        Path | None,
        typer.Option(
            "--exclude",
            help="Arquivo texto com um sha256 ou caminho relativo por linha "
            "(vazias e # ignoradas) que não devem ir ao lake",
            exists=True,
            dir_okay=False,
        ),
    ] = None,
) -> None:
    """Cria a visão vigente: só a versão mais recente de cada arquivo bruto.

    Fontes cujo conversor instalado declara ``selects_versions`` (o conversor
    escolhe a versão vigente por conta própria, como o antt) entram na visão
    com todas as versões, sem seleção, sincronizadas de forma incremental (a
    pasta delas na visão nunca é apagada para ser recriada). ``--exclude`` vale
    para elas: excluir a versão mais nova de um recurso tira também as
    anteriores do mesmo recurso.
    """
    try:
        from quantilica.core.lake import materialize_view
    except ImportError as exc:
        raise _fail(
            f"'quantilica lake select' requer um quantilica-core mais novo "
            f"({exc}). Atualize com: {CORE_HINT}"
        ) from None

    excluded = _read_list(exclude) if exclude is not None else []
    own: list[str] = _self_selecting_sources(raw)
    linked: dict[str, dict[str, int]] = {}
    try:
        _check_no_overlap(raw, out)
        if own:
            totals, linked = _select_with_own(raw, out, mode.value, excluded, own)
        else:
            totals = _add_summaries(
                [materialize_view(raw, out, mode=mode.value, exclude=excluded or None)]
            )
    except (ValueError, OSError) as exc:
        raise _fail(str(exc)) from exc

    console.print(f"[green]✓[/green] Visão em [dim]{out}[/dim]", highlight=False)
    typer.echo(f"  arquivos:   {totals['files']}")
    typer.echo(
        f"  criados:    hardlink={totals['hardlink']} symlink={totals['symlink']} "
        f"copy={totals['copy']}"
    )
    typer.echo(f"  mantidos:   {totals['kept']}")
    typer.echo(f"  excluídos:  {totals['excluded']}")
    typer.echo(f"  removidos:  {totals['removed']}")
    for name, counts in linked.items():
        line = (
            f"  {name}: seleção própria do conversor, {counts['files']} arquivo(s) "
            "de todas as versões (sem escolher a vigente)"
        )
        if counts["behind"]:
            line += f"; {counts['behind']} versão(ões) anterior(es) retirada(s)"
        typer.echo(line)


def _accepts(func: Any, name: str) -> bool:
    """Se ``func`` aceita a keyword ``name`` (explícita ou por ``**kwargs``)."""
    try:
        params = inspect.signature(func).parameters
    except (TypeError, ValueError):  # pragma: no cover - callables sem assinatura
        return True
    return name in params or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
    )


@app.command("build")
def build(
    input: Annotated[
        Path,
        typer.Option(
            "-i",
            "--input",
            help="Visão vigente (saída de 'lake select'): uma pasta por fonte",
            exists=True,
            file_okay=False,
        ),
    ],
    lake: Annotated[
        Path,
        typer.Option(
            "--lake",
            "-o",
            help="Raiz do lake; o estado da construção fica em <lake>/.build/",
            file_okay=False,
        ),
    ],
    sources: Annotated[
        str | None,
        typer.Option(
            "--sources",
            help="Fontes a construir, separadas por vírgula (padrão: todas "
            "as que têm conversor)",
        ),
    ] = None,
    dataset: Annotated[
        str | None,
        typer.Option(
            "--dataset",
            "--datasets",
            help="Datasets a construir, separados por vírgula (padrão: todos da fonte)",
        ),
    ] = None,
    profile: Annotated[
        str | None,
        typer.Option(
            "--profile",
            help=(
                "Perfil de recursos: 'batch' (6 workers x 14GB) ou "
                "'monolithic' (1 worker x 64GB). Os nomes antigos "
                "'96gb-batch' e '96gb-monolithic' ainda são aceitos"
            ),
        ),
    ] = None,
    workers: Annotated[
        int | None,
        typer.Option("--workers", min=1, help="Processos em paralelo"),
    ] = None,
    memory: Annotated[
        str | None,
        typer.Option("--memory", help="Limite de memória do DuckDB por tarefa (12GB)"),
    ] = None,
    threads: Annotated[
        int | None,
        typer.Option("--threads", min=1, help="Threads do DuckDB por tarefa"),
    ] = None,
    scratch: Annotated[
        Path | None,
        typer.Option(
            "--scratch",
            help="Diretório temporário (extração e DuckDB); use um disco rápido",
            file_okay=False,
        ),
    ] = None,
    force: Annotated[
        bool,
        typer.Option("--force", help="Refaz todas as tarefas e reconverte tudo"),
    ] = False,
    if_converter_older: Annotated[
        bool,
        typer.Option(
            "--if-converter-older",
            help="Reconverte só o que foi gravado por uma revisão anterior do "
            "conversor (o restante é pulado; conversores sem revisão não mudam)",
        ),
    ] = False,
    retry_errors: Annotated[
        bool,
        typer.Option(
            "--retry-errors",
            help="Refaz só as tarefas que falharam na execução mais recente",
        ),
    ] = False,
    no_disk_check: Annotated[
        bool,
        typer.Option(
            "--no-disk-check", help="Não compara o espaço livre com a estimativa"
        ),
    ] = False,
    allow_sleep: Annotated[
        bool,
        typer.Option(
            "--allow-sleep", help="Não impede a suspensão do sistema durante a obra"
        ),
    ] = False,
) -> None:
    """Converte a visão vigente em Parquet; retoma uma execução interrompida."""
    try:
        # extra opcional `lake`: ausente do ambiente de dev padrão
        from quantilica.analytics.lake_build import (  # pyright: ignore[reportMissingImports]
            InsufficientDiskError,
            LakeBuildError,
            lake_build,
        )
    except ImportError as exc:
        raise _missing_analytics("build", exc) from None

    if if_converter_older and not _accepts(lake_build, "if_converter_older"):
        raise _fail(
            "--if-converter-older pede uma versão mais nova do quantilica-analytics."
        )
    # só vai quando pedido: um analytics mais antigo não conhece a keyword
    extra: dict[str, Any] = {"if_converter_older": True} if if_converter_older else {}
    wanted = _split_sources(sources)
    _warn_multiple_versions(input, wanted)
    wanted_datasets = (
        [part.strip() for part in dataset.split(",") if part.strip()]
        if dataset
        else None
    )
    try:
        with _log_to_stderr():
            summary = lake_build(
                input,
                lake,
                sources=wanted,
                datasets=wanted_datasets,
                profile=profile,
                workers=workers,
                memory=memory,
                threads=threads,
                scratch=scratch,
                force=force,
                retry_errors=retry_errors,
                check_disk=not no_disk_check,
                prevent_sleep=not allow_sleep,
                **extra,
            )
    except KeyboardInterrupt:
        err_console.print(
            "[yellow]Interrompido.[/yellow] O que terminou ficou registrado; "
            "rode o mesmo comando de novo para retomar."
        )
        raise typer.Exit(EXIT_INTERRUPTED) from None
    except InsufficientDiskError as exc:
        raise _fail(f"espaço em disco insuficiente: {exc}") from exc
    except LakeBuildError as exc:
        raise _fail(str(exc)) from exc

    typer.echo(summary.format())
    if summary.has_errors:
        raise _fail("a construção terminou com erros (veja acima).")
    console.print(f"[green]✓[/green] Lake em [dim]{lake}[/dim].", highlight=False)


@app.command("audit")
def audit(
    lake: Annotated[
        Path,
        typer.Option(
            "--lake",
            help="Raiz do lake a auditar",
            exists=True,
            file_okay=False,
        ),
    ],
    input: Annotated[
        Path | None,
        typer.Option(
            "-i",
            "--input",
            help="Visão vigente (ou bruto) de onde o lake saiu; habilita as "
            "checagens de proveniência e cobertura",
            exists=True,
            file_okay=False,
        ),
    ] = None,
    ledger: Annotated[
        Path | None,
        typer.Option(
            "--ledger",
            help="Exportação do ledger (opcional) para conferir a proveniência",
            exists=True,
            dir_okay=False,
        ),
    ] = None,
    sources: Annotated[
        str | None,
        typer.Option(
            "--sources", help="Auditar só estas fontes (separadas por vírgula)"
        ),
    ] = None,
    no_readers: Annotated[
        bool,
        typer.Option(
            "--no-readers",
            help="Não roda check_dataset (DuckDB, Polars, PyArrow); é a etapa cara",
        ),
    ] = False,
    no_integrity: Annotated[
        bool,
        typer.Option(
            "--no-integrity",
            help="Lê só o rodapé dos Parquets, não o último row group",
        ),
    ] = False,
    exceptions: Annotated[
        Path | None,
        typer.Option(
            "--exceptions",
            help="Arquivo texto com caminhos brutos (aceita padrões fnmatch) "
            "sabidamente sem Parquet, como os corrompidos na fonte",
            exists=True,
            dir_okay=False,
        ),
    ] = None,
    rehash: Annotated[
        bool,
        typer.Option(
            "--rehash",
            help="Recalcula o sha256 do bruto em vez de confiar no manifesto",
        ),
    ] = False,
    workers: Annotated[
        int | None,
        typer.Option("--workers", min=1, help="Threads que leem os rodapés"),
    ] = None,
    colunas: Annotated[
        bool,
        typer.Option(
            "--colunas/--no-colunas",
            help="Confere também as colunas: nome fora do padrão, tipo proibido, "
            "tipo instável entre arquivos, divergência do contrato e falhas de "
            "cast (padrão: desligado)",
        ),
    ] = False,
    cast_nulls_max_frac: Annotated[
        float,
        typer.Option(
            "--cast-nulls-max-frac",
            min=0.0,
            max=1.0,
            help="Fração máxima de valores que viraram nulo por falha de cast "
            "(rodapé quantilica.cast_nulls) antes de virar achado; só vale com "
            "--colunas",
        ),
    ] = 0.001,
    dominios: Annotated[
        bool,
        typer.Option(
            "--dominios/--no-dominios",
            help="Confere se cada `dominio` (e `dominios_agrupamento`) declarado "
            "nos contratos de colunas existe no lake: o dataset de domínio e a "
            "tabela dentro dele (achado `dominio_inexistente`, que reprova). Os "
            "contratos vêm do pacote do conversor de cada fonte e de --contratos "
            "(padrão: desligado)",
        ),
    ] = False,
    contratos: Annotated[
        list[Path] | None,
        typer.Option(
            "--contratos",
            help="Contrato (.columns.toml), pasta de contratos ou repositório de "
            "fetcher (src/<pacote>/contratos/) para --dominios; repetível",
            exists=True,
        ),
    ] = None,
    json_stdout: Annotated[
        bool,
        typer.Option(
            "--json", help="Imprime o relatório em JSON no stdout, no lugar do texto"
        ),
    ] = False,
    json_file: Annotated[
        Path | None,
        typer.Option(
            "--json-file",
            help="Grava o relatório em JSON neste arquivo (o texto continua no "
            "stdout, a menos que --json também seja dado)",
            dir_okay=False,
        ),
    ] = None,
) -> None:
    """Audita o lake; sai com 0 se aprovado e com 1 se houver achados.

    Achados informativos (como `schema_version_ausente`, de um Parquet gravado
    antes do rodapé de versão) aparecem no resumo, mas não reprovam a saída.
    Com `--dominios`, uma coluna de contrato cujo `dominio` aponta para dataset ou
    tabela inexistente no lake vira o achado `dominio_inexistente` (reprova).
    """
    if contratos and not dominios:
        raise _fail("--contratos só vale com --dominios.", EXIT_USAGE)
    try:
        # extra opcional `lake`: ausente do ambiente de dev padrão
        from quantilica.analytics.lake_audit import (  # pyright: ignore[reportMissingImports]
            lake_audit,
        )
    except ImportError as exc:
        raise _missing_analytics("audit", exc) from None

    if colunas and not _accepts(lake_audit, "checks_de_colunas"):
        raise _fail("--colunas pede uma versão mais nova do quantilica-analytics.")
    # só vai quando o motor conhece as keywords (um analytics antigo não as tem)
    column_args: dict[str, Any] = (
        {"checks_de_colunas": colunas, "cast_nulls_max_frac": cast_nulls_max_frac}
        if _accepts(lake_audit, "checks_de_colunas")
        else {}
    )
    wanted = _split_sources(sources)
    known = _read_list(exceptions) if exceptions is not None else []
    try:
        with _log_to_stderr():
            report = lake_audit(
                lake,
                input_dir=input,
                ledger=ledger,
                sources=wanted,
                readers=not no_readers,
                integrity=not no_integrity,
                known_exceptions=known,
                rehash=rehash,
                workers=workers,
                **column_args,
            )
    except KeyboardInterrupt:
        err_console.print("[yellow]Interrompido.[/yellow]")
        raise typer.Exit(EXIT_INTERRUPTED) from None
    except (OSError, ValueError) as exc:
        raise _fail(str(exc)) from exc

    achados_dominio: list[Any] = []
    notas_dominio: list[str] = []
    if dominios:
        achados_dominio, notas_dominio = _auditar_dominios(
            lake, wanted, contratos or []
        )
    ok = report.ok and not achados_dominio
    if achados_dominio or notas_dominio:
        texto = _texto_com_dominios(report, achados_dominio, notas_dominio, ok)
        corpo_json = _json_com_dominios(report, achados_dominio, notas_dominio, ok)
    else:
        texto = report.to_text()
        corpo_json = report.to_json()
    if json_file is not None:
        try:
            json_file.write_text(corpo_json + "\n", encoding="utf-8")
        except OSError as exc:
            raise _fail(f"não consegui gravar {json_file}: {exc}") from exc
        err_console.print(f"Relatório JSON em [dim]{json_file}[/dim]", highlight=False)
    typer.echo(corpo_json if json_stdout else texto)
    if not ok:
        raise typer.Exit(EXIT_FAILURE)


def _auditar_dominios(
    lake: Path, sources: list[str] | None, caminhos: list[Path]
) -> tuple[list[Any], list[str]]:
    """Confere os domínios declarados nos contratos; devolve (achados, avisos).

    Contratos: os do pacote do conversor de cada fonte (entry point
    ``quantilica.lake``) e os de ``caminhos``. Um contrato é conferido na fonte que
    tem o dataset dele no lake; o domínio é procurado na mesma fonte.
    """
    from quantilica.cli import lake_dominios as dom

    fontes = sources or sorted(
        d.name
        for d in lake.iterdir()
        if d.is_dir() and not d.name.startswith((".", "_"))
    )
    pares: list[tuple[str, str]] = []  # (fonte ou "", texto do contrato)
    avisos: list[str] = []
    for fonte in fontes:
        try:
            from quantilica.core.lake import load_lake_converter

            conversor = load_lake_converter(fonte)
        except Exception:
            conversor = None
        if conversor is None:
            continue
        for _nome, caminho in dom.contratos_do_conversor(conversor):
            pares.append((fonte, caminho.read_text(encoding="utf-8")))
    for caminho in caminhos:
        achados_arquivos = dom.contratos_em(caminho)
        if not achados_arquivos:
            avisos.append(f"--contratos {caminho}: nenhum *.columns.toml encontrado")
        pares.extend(("", c.read_text(encoding="utf-8")) for c in achados_arquivos)
    if not pares:
        avisos.append(
            "dominios: nenhum contrato de colunas encontrado (informe --contratos "
            "ou instale o fetcher da fonte); nada conferido"
        )
        return [], avisos

    achados: list[Any] = []
    vistos: set[tuple[str, str, str, str, str]] = set()
    conferidos = 0
    for fonte_do_par, texto in pares:
        try:
            dataset_id, refs = dom.referencias_do_contrato(texto)
        except ValueError as exc:
            avisos.append(f"dominios: contrato ilegível ({exc})")
            continue
        if dataset_id is None or not refs:
            continue
        candidatas = [fonte_do_par] if fonte_do_par else fontes
        for fonte in candidatas:
            if not (lake / fonte / dataset_id).is_dir():
                continue
            conferidos += 1
            for a in dom.conferir_referencias(lake, fonte, refs):
                chave = (a.fonte, a.dataset, a.coluna, a.chave, a.ref)
                if chave not in vistos:
                    vistos.add(chave)
                    achados.append(a)
    avisos.append(f"dominios: {conferidos} dataset(s) com domínio declarado conferidos")
    return achados, avisos


def _texto_com_dominios(
    report: Any, achados: list[Any], avisos: list[str], ok: bool
) -> str:
    """Texto do motor mais o bloco de domínios (o status final inclui o dele)."""
    texto = report.to_text()
    if not ok and report.ok:
        texto = texto.replace(": APROVADO", f": REPROVADO ({len(achados)} achados)", 1)
    linhas = [f"  aviso: {a}" for a in avisos]
    if achados:
        from quantilica.cli.lake_dominios import CATEGORIA_AUDITORIA

        linhas.append(
            f"  {CATEGORIA_AUDITORIA}: {len(achados)}  "
            "(domínio declarado no contrato que não existe no lake)"
        )
        linhas += [f"    {a.fonte}/{a.dataset}: {a.mensagem}" for a in achados]
    return texto + "\n" + "\n".join(linhas)


def _json_com_dominios(
    report: Any, achados: list[Any], avisos: list[str], ok: bool
) -> str:
    import json

    from quantilica.cli.lake_dominios import CATEGORIA_AUDITORIA

    corpo = report.to_dict()
    corpo["ok"] = ok
    corpo["findings"] = [*corpo["findings"], *(a.to_dict() for a in achados)]
    if achados:
        corpo["findings_by_category"][CATEGORIA_AUDITORIA] = len(achados)
    corpo["notes"] = [*corpo["notes"], *avisos]
    corpo["checks"]["dominios"] = "ok" if not achados else "reprovado"
    return json.dumps(corpo, indent=2, ensure_ascii=False)


def _lake_padrao() -> Path | None:
    """Raiz padrão do lake (``QUANTILICA_LAKE_DIR``), se o core a resolve."""
    try:
        from quantilica.core.lake import lake_root
    except ImportError:  # pragma: no cover - core sem o módulo lake
        return None
    return lake_root()


def _dentro_de(pasta: Path, raiz: Path) -> bool:
    try:
        pasta.resolve().relative_to(raiz.resolve())
    except ValueError:
        return False
    return True


@app.command("propor-contrato")
def propor_contrato(
    source: Annotated[
        str,
        typer.Argument(metavar="SOURCE", help="Id da fonte (pasta do lake)"),
    ],
    dataset: Annotated[
        list[str] | None,
        typer.Option(
            "--dataset",
            help="Dataset a propor (repetível ou separado por vírgula); "
            "padrão: todos da fonte",
        ),
    ] = None,
    lake: Annotated[
        Path | None,
        typer.Option(
            "--lake",
            help="Raiz do lake, só lida (padrão: QUANTILICA_LAKE_DIR)",
            file_okay=False,
        ),
    ] = None,
    out: Annotated[
        Path,
        typer.Option(
            "--out",
            help="Pasta dos rascunhos (<dataset>.columns.toml e "
            "<dataset>.renomeacoes.json); nunca dentro do lake",
            file_okay=False,
        ),
    ] = Path("contratos-propostos"),
    amostra: Annotated[
        int,
        typer.Option(
            "--amostra",
            min=1,
            help="Linhas lidas, no máximo, do Parquet mais recente de cada dataset",
        ),
    ] = 50_000,
    maior_arquivo_mb: Annotated[
        int,
        typer.Option(
            "--maior-arquivo-mb",
            min=1,
            help="Acima deste tamanho o Parquet só é lido por row groups que "
            "caibam nele (nunca inteiro); se nenhum couber, só o rodapé",
        ),
    ] = 256,
) -> None:
    """Rascunha o contrato de colunas (TOML) e o mapa de renomeação do lake.

    Para cada dataset da fonte lê o rodapé e uma amostra do Parquet mais recente
    e propõe, por coluna, o nome conformado (glossário ou snake_case ASCII), o
    tipo e o formato de leitura do texto. Cada decisão vem justificada num
    comentário e a dúvida, marcada com `# REVISAR`. O resultado é um RASCUNHO para
    revisão humana: nomes descritivos, sentinelas (`x`, `*` podem ser legenda) e
    descrições ficam por conta de quem revisa. O lake não é alterado.
    """
    try:
        # extra opcional `lake`: ausente do ambiente de dev padrão
        import pyarrow  # noqa: F401
        from quantilica.analytics.lake_nomes import (  # noqa: F401  # pyright: ignore[reportMissingImports]
            normalizar_nome,
        )
        from quantilica.analytics.schema import (  # pyright: ignore[reportMissingImports]
            ContratoInvalido,
        )
    except ImportError as exc:
        raise _missing_analytics("propor-contrato", exc) from None
    from quantilica.cli import lake_contrato

    raiz = lake if lake is not None else _lake_padrao()
    if raiz is None or not raiz.is_dir():
        raise _fail(
            "informe o lake com --lake (ou QUANTILICA_LAKE_DIR)"
            + (f"; {raiz} não existe" if raiz is not None else "")
        )
    if _dentro_de(out, raiz):
        raise _fail("--out não pode ficar dentro do lake: o comando só lê o lake.")
    disponiveis = lake_contrato.listar_datasets(raiz, source)
    if not disponiveis:
        raise _fail(f"a fonte {source!r} não tem datasets com Parquet em {raiz}")
    pedidos = [
        parte.strip()
        for item in (dataset or [])
        for parte in item.split(",")
        if parte.strip()
    ]
    ausentes = [d for d in pedidos if d not in disponiveis]
    if ausentes:
        raise _fail(
            f"dataset(s) inexistentes em {source}: {', '.join(ausentes)} "
            f"(disponíveis: {', '.join(disponiveis)})"
        )
    alvo = pedidos or disponiveis

    propostas = []
    falhas: list[str] = []
    for dataset_id in alvo:
        try:
            proposta = lake_contrato.propor_dataset(
                raiz,
                source,
                dataset_id,
                n=amostra,
                maior_mb=maior_arquivo_mb,
            )
            lake_contrato.gravar_rascunho(proposta, out)
        except KeyboardInterrupt:
            err_console.print("[yellow]Interrompido.[/yellow]")
            raise typer.Exit(EXIT_INTERRUPTED) from None
        except (OSError, ValueError, ContratoInvalido) as exc:
            falhas.append(dataset_id)
            err_console.print(
                f"[red]Erro:[/red] {escape(dataset_id)}: {escape(str(exc))}",
                highlight=False,
            )
            continue
        for aviso in proposta.avisos:
            err_console.print(
                f"[yellow]Aviso[/yellow] {escape(dataset_id)}: {escape(aviso)}",
                highlight=False,
            )
        propostas.append(proposta)

    if propostas:
        typer.echo(_resumo_propostas(propostas))
        typer.echo(
            f"✓ Rascunhos em {out} (revise antes de usar; o lake não foi alterado)."
        )
    if falhas:
        raise _fail(f"sem rascunho para: {', '.join(falhas)}")


def _resumo_propostas(propostas: list[Any]) -> str:
    """Tabela de texto: uma linha por dataset."""
    cabecalho = ("dataset", "colunas", "tipadas", "renomear", "revisar")
    linhas = [
        (
            p.dataset_id,
            str(len(p.colunas)),
            f"{p.pct_tipadas:.0f}%",
            str(len(p.renomeacoes)),
            str(p.a_revisar),
        )
        for p in propostas
    ]
    larguras = [
        max(len(cabecalho[i]), *(len(linha[i]) for linha in linhas))
        for i in range(len(cabecalho))
    ]

    def formatar(linha: tuple[str, ...]) -> str:
        celulas = [linha[0].ljust(larguras[0])] + [
            linha[i].rjust(larguras[i]) for i in range(1, len(linha))
        ]
        return "  ".join(celulas).rstrip()

    saida = [formatar(cabecalho), formatar(tuple("-" * w for w in larguras))]
    saida += [formatar(linha) for linha in linhas]
    return "\n".join(saida)


class FormatoSaida(StrEnum):
    """Formato do arquivo de ``lake rotular``."""

    parquet = "parquet"
    csv = "csv"


def _split_valores(itens: list[str] | None) -> list[str]:
    return [p.strip() for item in (itens or []) for p in item.split(",") if p.strip()]


def _formato_da_saida(
    saida: Path | None, formato: FormatoSaida | None
) -> FormatoSaida | None:
    """O formato pedido ou o da extensão de ``saida`` (``.parquet`` ou ``.csv``)."""
    if saida is None or formato is not None:
        return formato
    sufixo = saida.suffix.lower()
    if sufixo == ".parquet":
        return FormatoSaida.parquet
    if sufixo == ".csv":
        return FormatoSaida.csv
    raise _fail(
        f"não sei o formato de {saida.name}: use .parquet ou .csv, ou --formato",
        EXIT_USAGE,
    )


def _data_referencia(texto: str | None) -> date | None:
    if texto is None:
        return None
    try:
        return date.fromisoformat(texto)
    except ValueError:
        raise _fail(
            f"--data-referencia {texto!r} inválida: use AAAA-MM-DD", EXIT_USAGE
        ) from None


@app.command("rotular")
def rotular(
    source: Annotated[
        str, typer.Argument(metavar="SOURCE", help="Id da fonte (pasta do lake)")
    ],
    dataset: Annotated[
        str, typer.Argument(metavar="DATASET", help="Dataset de dados a rotular")
    ],
    lake: Annotated[
        Path | None,
        typer.Option(
            "--lake",
            help="Raiz do lake, só lida (padrão: QUANTILICA_LAKE_DIR)",
            file_okay=False,
        ),
    ] = None,
    coluna: Annotated[
        list[str] | None,
        typer.Option(
            "-c",
            "--coluna",
            help="Coluna a rotular (repetível ou separada por vírgula); padrão: "
            "todas as que o dominio-colunas liga a um domínio",
        ),
    ] = None,
    agrupamentos: Annotated[
        bool,
        typer.Option(
            "--agrupamentos",
            help="Junta também os domínios não principais (`dominios_agrupamento` "
            "do contrato: faixa, capítulo, região); padrão: só o principal",
        ),
    ] = False,
    niveis: Annotated[
        bool,
        typer.Option(
            "--niveis",
            help="Tabela hierárquica: além do rótulo do nível mais específico, "
            "uma coluna <coluna>_rotulo_n<k> por nível (n0 = o mais amplo)",
        ),
    ] = False,
    data_da_linha: Annotated[
        str | None,
        typer.Option(
            "--data-da-linha",
            metavar="COLUNA",
            help="Vigência pela data desta coluna de cada linha, no lugar de uma "
            "data de referência única (data nula: o vigente)",
        ),
    ] = None,
    data_referencia: Annotated[
        str | None,
        typer.Option(
            "--data-referencia",
            metavar="AAAA-MM-DD",
            help="Vigência do domínio nesta data (início <= data <= fim, nulo = "
            "aberto); padrão: o vigente (sem data de fim)",
        ),
    ] = None,
    particao: Annotated[
        list[str] | None,
        typer.Option(
            "-p",
            "--particao",
            metavar="CHAVE=VALOR",
            help="Só esta partição/valor (ex.: ano=2024; repetível; valores "
            "separados por vírgula valem como 'um destes')",
        ),
    ] = None,
    limite: Annotated[
        int | None,
        typer.Option(
            "-n",
            "--limite",
            min=1,
            help="No máximo N linhas (padrão: 20 na tela; sem limite com --saida "
            "só se houver --particao ou --tudo)",
        ),
    ] = None,
    tudo: Annotated[
        bool,
        typer.Option(
            "--tudo",
            help="Com --saida, aceita materializar o dataset inteiro (sem "
            "--particao nem --limite)",
        ),
    ] = False,
    saida: Annotated[
        Path | None,
        typer.Option(
            "-o",
            "--saida",
            help="Arquivo de saída (.parquet ou .csv, pela extensão); sem ele, "
            "mostra as linhas na tela. Nunca dentro do lake",
            dir_okay=False,
        ),
    ] = None,
    formato: Annotated[
        FormatoSaida | None,
        typer.Option("--formato", help="Formato da saída (padrão: pela extensão)"),
    ] = None,
) -> None:
    """Devolve o dataset com os rótulos dos códigos juntados.

    Lê o dataset `dominio-colunas` da fonte para saber qual tabela de domínio vale
    para cada coluna codificada, e junta o rótulo numa coluna nova ao lado do
    código, que permanece: `sexo` ganha `sexo_rotulo` (domínio principal; um
    não principal, com --agrupamentos, vira `<coluna>_<tabela>`). Tabela
    hierárquica (uma linha por nível): o rótulo é o do nível mais específico e a
    saída nunca tem mais linhas que a entrada; --niveis acrescenta um por nível.
    Código sem rótulo fica com rótulo nulo, e o comando informa quantos por
    coluna. `posicao`/`tamanho` do vínculo valem quando só parte do valor é o
    código (sem `tamanho`, vale o comprimento máximo do código da tabela).
    O lake só é lido. Exige o extra `lake`.

    Exemplo: quantilica lake rotular datasus sim-do -p ano=2022 -c sexo -o do.csv
    """
    try:
        import duckdb  # noqa: F401  # pyright: ignore[reportMissingImports]
    except ImportError as exc:
        raise _missing_analytics("rotular", exc) from None
    from quantilica.cli import lake_dominios as dom

    raiz = lake if lake is not None else _lake_padrao()
    if raiz is None or not raiz.is_dir():
        raise _fail(
            "informe o lake com --lake (ou QUANTILICA_LAKE_DIR)"
            + (f"; {raiz} não existe" if raiz is not None else "")
        )
    referencia = _data_referencia(data_referencia)
    if saida is not None and _dentro_de(saida, raiz):
        raise _fail("--saida não pode ficar dentro do lake: o comando só lê o lake.")
    fmt = _formato_da_saida(saida, formato)
    particoes = _split_valores(particao)
    if saida is not None and limite is None and not particoes and not tudo:
        raise _fail(
            "sem --particao nem --limite, --saida materializaria o dataset inteiro: "
            "restrinja o período ou confirme com --tudo.",
            EXIT_USAGE,
        )
    if saida is None and limite is None:
        limite = dom.LIMITE_TELA
    try:
        plano = dom.preparar(
            raiz,
            source,
            dataset,
            colunas=_split_valores(coluna) or None,
            agrupamentos=agrupamentos,
            niveis=niveis,
            data_da_linha=data_da_linha,
            referencia=referencia,
            particoes=particoes,
            limite=limite,
        )
        if saida is None:
            nomes, linhas = dom.executar(plano)
        else:
            saida.parent.mkdir(parents=True, exist_ok=True)
            dom.executar(plano, saida, (fmt or FormatoSaida.parquet).value)
        contagens = dom.contar_sem_rotulo(plano)
    except dom.DominioErro as exc:
        raise _fail(str(exc)) from exc
    except KeyboardInterrupt:
        err_console.print("[yellow]Interrompido.[/yellow]")
        raise typer.Exit(EXIT_INTERRUPTED) from None
    except OSError as exc:
        raise _fail(str(exc)) from exc
    except Exception as exc:  # erro do DuckDB (esquema, arquivo ilegível)
        if exc.__class__.__module__.startswith("duckdb"):
            raise _fail(f"{exc.__class__.__name__}: {exc}") from exc
        raise

    if saida is None:
        _mostrar_linhas(nomes, linhas)
    else:
        err_console.print(f"✓ Gravado em [dim]{saida}[/dim]", highlight=False)
    for aviso in plano.avisos:
        err_console.print(f"[yellow]{escape(aviso)}[/yellow]", highlight=False)
    for vinculo in plano.vinculos:
        sem, total = contagens[vinculo.nome_rotulo]
        marca = "[yellow]" if sem else "[dim]"
        err_console.print(
            f"{marca}{escape(vinculo.nome_rotulo)}: {sem} de {total} códigos sem "
            f"rótulo ({escape(vinculo.dominio_dataset)}/"
            f"{escape(vinculo.dominio_tabela)})[/]",
            highlight=False,
        )


def _mostrar_linhas(nomes: list[str], linhas: list[tuple[Any, ...]]) -> None:
    from rich.table import Table

    tabela = Table(show_header=True, header_style="bold")
    for nome in nomes:
        tabela.add_column(nome, overflow="fold")
    for linha in linhas:
        tabela.add_row(*("" if v is None else str(v) for v in linha))
    console.print(tabela)
