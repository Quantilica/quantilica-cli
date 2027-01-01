"""O corpo do comando ``sync`` e a guarda do catálogo vazio."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import TYPE_CHECKING, Any

import typer
from quantilica.core.logging import get_logger
from rich.markup import escape
from rich.table import Table

from quantilica.cli import discovery as _discovery
from quantilica.cli._sdk.entry import (
    PENDING_PUBLICATION_REASON,
    _parse_head_date,
    _parse_head_datetime,
)
from quantilica.cli._sdk.plan import CheckPlan, plan_listing_errors
from quantilica.cli.summary import SummaryRecorder
from quantilica.cli.ui import get_console

if TYPE_CHECKING:
    from quantilica.cli.sdk import FetcherApp


# O mesmo logger de quando tudo morava em ``sdk.py``.
logger = get_logger("quantilica.cli.sdk")


# Código de saída do ``sync`` quando parte dos arquivos baixou e parte falhou.
# O que baixou está íntegro em disco (o agendador pode seguir com a etapa
# seguinte); o código distinto de 0 faz a falha parcial aparecer como alerta. Se
# nada baixou, o código é 1 (falha total). 124/130/143 já são de timeout/sinal, e
# 75/78 (EX_TEMPFAIL/EX_CONFIG, do sysexits) ficam para quem agenda a execução.
EXIT_SYNC_PARTIAL = 3


# Variável de ambiente que define ``--workers`` do ``sync``/``pipeline`` sem
# argumento extra na linha de comando (um agendador nem sempre consegue passar flags). A flag
# explícita vence a variável, que vence o padrão do comando.
SYNC_WORKERS_ENVVAR = "QUANTILICA_SYNC_WORKERS"


def _list_catalog(
    self: FetcherApp, target_groups: list[str], *, tolerant: bool = False
) -> tuple[list[dict[str, Any]], list[str]]:
    """Entradas dos grupos pedidos e os grupos que não devolveram nenhuma.

    ``tolerant`` (o ``check``): o gancho de descoberta leva as falhas ao plano.
    """
    entries: list[dict[str, Any]] = []
    empty: list[str] = []
    _discovery.reset(self)
    for group in target_groups:
        found = _discovery.list_group(self, group, tolerant=tolerant)
        if not found:
            empty.append(group)
        entries.extend(found)
    return entries, empty


def _guard_catalog(
    self: FetcherApp,
    target_groups: list[str],
    entries: list[dict[str, Any]],
    empty: list[str],
    *,
    recorder: SummaryRecorder | None = None,
) -> str | None:
    """Catálogo vazio não é sucesso (``sync`` e ``check``).

    * Nenhuma entrada em nenhum grupo pedido: devolve a mensagem de erro
      ``catálogo vazio para <grupos>``; quem chama a imprime e sai com 1
      (depois de dar ao plugin a chance de somar as causas dele, no
      ``sync``). Exceção: todos os grupos pedidos estão em
      ``expected_empty_groups`` (devolve ``None``).
    * Algum grupo vazio com os outros cheios: aviso em WARNING e
      ``empty_groups`` no resumo; não muda o código de saída. Os grupos de
      ``expected_empty_groups`` não entram.
    """
    expected = self.expected_empty_groups
    unexpected = [g for g in empty if g not in expected]
    if not entries:
        if target_groups and all(g in expected for g in target_groups):
            logger.info(
                "[catálogo] sem entradas em %s (vazio por desenho)",
                ", ".join(target_groups),
            )
            return None
        culprits = unexpected or target_groups
        label = ", ".join(culprits) if culprits else "(nenhum grupo)"
        message = f"catálogo vazio para {label}"
        logger.error("[catálogo] %s", message)
        if recorder is not None:
            recorder.error = message
            recorder.empty_groups = list(unexpected)
        return message
    if unexpected:
        logger.warning(
            "[catálogo] grupo(s) sem entradas: %s (os demais têm entradas)",
            ", ".join(unexpected),
        )
        if recorder is not None:
            recorder.empty_groups = list(unexpected)
    return None


def _fail_empty_catalog(
    self: FetcherApp,
    message: str,
    recorder: SummaryRecorder,
    *,
    output: Path,
    dry_run: bool,
    workers: int,
    force: bool,
) -> None:
    """Termina o ``sync`` de catálogo vazio com saída 1, sem apagar causas.

    Um plugin que sobrescreve ``download_datasets`` pode acrescentar aos
    erros as causas que só ele conhece (ex.: falha de descoberta de um
    grupo). Por isso o ``download_datasets`` roda com a lista vazia (fora do
    ``--dry-run``), os erros dele vão para o resumo e para a tela, e a
    mensagem de catálogo vazio entra junto, em ``error``.
    """
    console = get_console()
    recorder.error = message
    errors: list[tuple[str, str]] = []
    found = _discovery.take_errors(self)
    if not dry_run:
        kwargs: dict[str, Any] = {"workers": workers}
        if force:
            kwargs["force"] = True
        downloaded, total, errors = self.download_datasets([], output, **kwargs)
        errors = [*errors, *found]
        recorder.total, recorder.succeeded = total + len(found), downloaded
        recorder.errors = errors
    else:
        errors = found
        recorder.errors = errors
    console.print(f"[red]Erro:[/red] {escape(message)}")
    if errors:
        console.print(f"[red]{len(errors)} erro(s):[/red]")
        for eid, emsg in errors:
            console.print(f"  {eid}: {emsg}")
    raise typer.Exit(1)


def _run_sync(
    self: FetcherApp,
    recorder: SummaryRecorder,
    *,
    groups: list[str] | None,
    output: Path,
    dry_run: bool,
    workers: int,
    from_plan: Path | None,
    force: bool,
) -> None:
    """Corpo do comando ``sync`` (resolve entradas, baixa e reporta).

    Preenche ``recorder`` e levanta ``typer.Exit`` como o comando sempre
    fez; a gravação do ``--summary-json`` fica com o contexto do chamador.
    """
    console = get_console()
    actual_output = output
    # Falhas de descoberta (do plano do ``check`` ou da listagem): erros do sync.
    listing_errors: list[tuple[str, str]] = []
    _discovery.reset(self)

    plan_head_dates: dict[str, dt.date] | None = None
    plan_head_times: dict[str, dt.datetime] | None = None
    if from_plan is not None:
        try:
            plan = CheckPlan.from_json(from_plan.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            console.print(f"[red]Plano inválido: {exc}[/red]")
            recorder.error = f"Plano inválido: {exc}"
            raise typer.Exit(1) from None
        if not plan.items and plan.expected_empty:
            console.print(
                f"[dim]Plano {from_plan}: catálogo vazio por desenho "
                "(grupos em expected_empty_groups); nada a baixar.[/dim]"
            )
        elif not plan.items:
            # Um plano sem nenhuma entrada verificada só sai de um catálogo
            # vazio: não é "nada a baixar".
            message = f"plano sem nenhuma entrada verificada: {from_plan}"
            console.print(f"[red]Erro:[/red] {escape(message)}")
            recorder.error = message
            raise typer.Exit(1)
        entries = []
        plan_head_dates = {}
        plan_head_times = {}
        for item in plan.items:
            if item.action != "download":
                continue
            entries.append(self.entry_from_plan(dict(item.entry)))
            parsed_lm = _parse_head_date(item.remote_last_modified)
            if parsed_lm is not None:
                if item.url:
                    plan_head_dates[item.url] = parsed_lm
                entry_url = str(item.entry.get("url") or "")
                if entry_url:
                    plan_head_dates[entry_url] = parsed_lm
                parsed_time = (
                    _parse_head_datetime(item.remote_last_modified)
                    if item.remote_last_modified_source == "header"
                    else None
                )
                if parsed_time is not None:
                    if item.url:
                        plan_head_times[item.url] = parsed_time
                    if entry_url:
                        plan_head_times[entry_url] = parsed_time
        listing_errors = plan_listing_errors(plan)
        console.print(
            f"[dim]Plano {from_plan}: {len(entries)} entrada(s) "
            f"com ação 'download' de {len(plan.items)} verificada(s).[/dim]"
        )
    else:
        try:
            target_groups = self.resolve_groups(groups)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            console.print(f"Grupos válidos: {', '.join(self.all_keys)}")
            recorder.error = str(exc)
            raise typer.Exit(1) from None

        entries, empty = self._list_catalog(target_groups)
        empty_message = self._guard_catalog(
            target_groups, entries, empty, recorder=recorder
        )
        if empty_message is not None:
            self._fail_empty_catalog(
                empty_message,
                recorder,
                output=actual_output,
                dry_run=dry_run,
                workers=workers,
                force=force,
            )
        listing_errors = _discovery.take_errors(self)

    recorder.total = len(entries)

    if dry_run:
        recorder.dry_run = True
        table = Table("Grupo", "ID", "URL", title="Arquivos a baixar (dry-run)")
        for e in entries:
            table.add_row(e.get("group", ""), e.get("id", ""), e.get("url", ""))
        console.print(table)
        console.print(f"\n[bold]{len(entries)}[/bold] arquivo(s) listado(s).")
        recorder.succeeded = 0
        recorder.errors = list(listing_errors)
        if listing_errors:
            console.print(
                f"[red]{len(listing_errors)} falha(s) de descoberta no plano:[/red]"
            )
            for eid, emsg in listing_errors:
                console.print(f"  {eid}: {escape(emsg)}")
            raise typer.Exit(1)
        return

    self._plan_head_dates = plan_head_dates
    self._plan_head_times = plan_head_times
    try:
        if force:
            downloaded, total, errors = self.download_datasets(
                entries, actual_output, workers=workers, force=True
            )
        else:
            downloaded, total, errors = self.download_datasets(
                entries, actual_output, workers=workers
            )
    finally:
        self._plan_head_dates = None
        self._plan_head_times = None
    if listing_errors:
        total += len(listing_errors)
        errors = [*errors, *listing_errors]
    recorder.total, recorder.succeeded, recorder.errors = total, downloaded, errors

    console.print(
        f"\n[green]Concluído:[/green] {downloaded}/{total} arquivo(s) baixado(s)."
    )
    pending = [
        eid
        for eid, reason in (
            self.last_download_stats.skipped_items
            if self.last_download_stats is not None
            else []
        )
        if reason == PENDING_PUBLICATION_REASON
    ]
    if pending:
        console.print(
            f"[dim]{len(pending)} entrada(s) ainda não publicada(s) pela fonte "
            f"(404 tolerado, contadas como puladas): "
            f"{escape(', '.join(pending))}[/dim]"
        )
    if errors:
        console.print(f"[red]{len(errors)} erro(s):[/red]")
        for eid, emsg in errors:
            console.print(f"  {eid}: {emsg}")
        # Erros nunca saem como sucesso: parcial (3) se algo baixou,
        # falha total (1) se nada baixou.
        raise typer.Exit(EXIT_SYNC_PARTIAL if downloaded > 0 else 1)
