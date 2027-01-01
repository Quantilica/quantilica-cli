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

import logging as logging
import re as re
from collections.abc import Iterator as Iterator
from contextlib import contextmanager as contextmanager
from datetime import date
from enum import StrEnum
from pathlib import Path
from pathlib import PurePosixPath as PurePosixPath
from typing import TYPE_CHECKING as TYPE_CHECKING
from typing import Annotated, Any
from typing import cast as cast

import typer
from rich.console import Console as Console
from rich.logging import RichHandler as RichHandler
from rich.markup import escape

from quantilica.cli._lake.relatorios import (  # noqa: F401
    _auditar_dominios,
    _json_com_dominios,
    _resumo_propostas,
    _texto_com_dominios,
)
from quantilica.cli._lake.selecao import (  # noqa: F401
    _NAME_STAMP,
    _RESOURCE_UUID,
    _SHA256,
    _add_summaries,
    _check_no_overlap,
    _files_to_link,
    _in_place,
    _name_stamp,
    _own_source_exclusions,
    _place_file,
    _read_manifest_url_sha,
    _resource_identity,
    _select_with_own,
    _selects_versions,
    _self_selecting_sources,
    _sync_all_files,
    _warn_multiple_versions,
)
from quantilica.cli._lake.terminal import (
    _log_to_stderr,
)
from quantilica.cli._lake.terminal import (  # noqa: F401
    console as console,
)
from quantilica.cli._lake.terminal import (
    err_console as err_console,
)

app = typer.Typer(
    help=(
        "Montar e auditar o lake: bruto local → select → build → audit; "
        "propor-contrato rascunha o contrato de colunas; rotular junta os rótulos "
        "dos domínios."
    ),
    no_args_is_help=True,
)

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
                if_converter_older=if_converter_older,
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
                checks_de_colunas=colunas,
                cast_nulls_max_frac=cast_nulls_max_frac,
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


def _lake_padrao() -> Path:
    """Raiz padrão do lake (``QUANTILICA_LAKE_DIR``)."""
    from quantilica.core.lake import lake_root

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
    if not raiz.is_dir():
        raise _fail(
            f"informe o lake com --lake (ou QUANTILICA_LAKE_DIR); {raiz} não existe"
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


class FormatoSaida(StrEnum):
    """Formato do arquivo de ``lake rotular``."""

    parquet = "parquet"
    csv = "csv"


def _split_valores(itens: list[str] | None) -> list[str]:
    return [p.strip() for item in (itens or []) for p in item.split(",") if p.strip()]


def _split_particoes(itens: list[str] | None) -> list[str]:
    """Um ``chave=valores`` por item: ``ano=2006,mes=06`` são dois filtros e, em
    ``ano=1999,2008``, o pedaço sem ``=`` é outro valor da chave anterior."""
    saida: list[str] = []
    for item in itens or []:
        do_item: list[str] = []
        for pedaco in (p.strip() for p in item.split(",")):
            if not pedaco:
                continue
            if "=" in pedaco or not do_item:
                do_item.append(pedaco)
            else:
                do_item[-1] += f",{pedaco}"
        saida += do_item
    return saida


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
    Coluna cujo código muda de sentido com o tempo (dataset `dominio-epocas`) usa a
    tabela do ano (ou da competência) da linha; período sem tabela fica sem rótulo.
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
    particoes = _split_particoes(particao)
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
            f"rótulo ({escape(vinculo.alvo)})[/]",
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
