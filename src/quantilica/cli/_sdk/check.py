"""Conferência remoto × local (``check``), sem baixar."""

from __future__ import annotations

import concurrent.futures
import contextlib
import dataclasses
import datetime as dt
import json
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import typer
from quantilica.core.exceptions import FetchError
from quantilica.core.http import (
    DEFAULT_RETRY_EXCEPTIONS,
    HttpClient,
    HttpStatusError,
    is_remote_more_recent,
)
from quantilica.core.logging import get_logger
from quantilica.core.manifests import manifest_sidecar_path
from quantilica.core.sync import FreshnessPolicy

from quantilica.cli import discovery as _discovery
from quantilica.cli._sdk.entry import (
    PENDING_PUBLICATION_REASON,
    _catalog_size,
    _current_local_version,
    _head_without_validators,
    _is_pending_publication,
    _parse_head_date,
    _parse_head_datetime,
    _partition_label,
    _version_covers_remote,
)
from quantilica.cli._sdk.plan import CheckPlan, CheckPlanItem
from quantilica.cli._sdk.probe import (
    _PROBE_ATTEMPTS,
    _PROBE_RETRY_STATUSES,
    _connect_failure,
    _ProbeNotFoundError,
    _timeout_of,
)
from quantilica.cli.ui import get_console, graceful_executor

if TYPE_CHECKING:
    from quantilica.cli.sdk import FetcherApp


# O mesmo logger de quando tudo morava em ``sdk.py``.
logger = get_logger("quantilica.cli.sdk")


def check_entry(
    self: FetcherApp, entry: dict[str, Any], output_dir: Path
) -> CheckPlanItem:
    """Check one dataset entry against the remote without downloading.

    Performs HEAD requests (same URLs ``download_entry`` would try,
    including ``fallback_urls``) and compares against the local stamped
    file using the same freshness predicate as the download path.

    A ``freshness_policy`` declarada pelo app (``FreshnessPolicy``) só
    muda o ``check`` no ``HEAD_FALLBACK_GET``; sem política, no
    ``HEAD_OR_MANIFEST`` e no ``REMOTE_ONLY`` vale o comportamento acima
    (o ``REMOTE_ONLY`` segue sondando: o planejador de ingestão precisa do
    tamanho remoto e o 404 da fonte tem de aparecer no plano):

    * ``FreshnessPolicy.HEAD_FALLBACK_GET``: além de 403/405, o HEAD
      recusado com 400 ou 501 e o HEAD ``200`` sem nenhum validador
      (``ETag``, ``Last-Modified`` ou ``Content-Length`` positivo) passam ao
      probe ``Range: bytes=0-0`` (uma tentativa só, no segundo caso). O
      arquivo local é comparado pelo nome sem o carimbo ``@data``: a
      versão vigente vai em ``current_local_path``, e ``local_path``
      segue sendo o que o ``sync`` gravaria. Se nem o Range traz
      validador, o veredito é ``download`` com ``no-validators``.

    O veredito leva ``policy`` com a política declarada (informativo).

    Args:
        entry: Dictionary containing dataset metadata (url, id, etc).
        output_dir: Destination directory used for path computation.

    Returns:
        The freshness verdict for the entry.
    """
    if _discovery.is_sentinel(entry):
        return _discovery.sentinel_item(entry)
    policy = self._freshness_policy()
    item = self._check_entry_http(entry, output_dir, policy)
    if policy is not None and item.policy is None:
        item = dataclasses.replace(item, policy=policy.value)
    return item


def _check_entry_http(
    self: FetcherApp,
    entry: dict[str, Any],
    output_dir: Path,
    policy: FreshnessPolicy | None,
) -> CheckPlanItem:
    """Sondagem HEAD (e Range) do :meth:`check_entry`."""
    dataset = str(entry.get("group") or entry.get("id") or "datasets")
    eid = str(entry.get("id", "unknown"))
    partition = _partition_label(entry)
    fallback_get = policy == FreshnessPolicy.HEAD_FALLBACK_GET
    range_statuses = (400, 403, 405, 501) if fallback_get else (403, 405)
    urls_to_try = [entry["url"]]
    if "fallback_urls" in entry and entry["fallback_urls"]:
        urls_to_try.extend(entry["fallback_urls"])

    head = None
    head_error: Exception | None = None
    not_found = 0
    if not self._em_check_datasets:
        # Chamada avulsa: nada da memória de uma chamada anterior vale aqui.
        self._reset_hosts_check()
    with self._probe_scope() as client:
        for url in urls_to_try:
            ticket = self._hosts_check_ticket()
            try:
                self._guard_host_check(url)
                candidate = cast(HttpClient, client).head(url)  # só HTTP
            except HttpStatusError as exc:
                self._registrar_conexao_check(url, ticket, None)
                head_error = exc
                if exc.status_code == 404:
                    not_found += 1
                    continue
                if exc.status_code in range_statuses:
                    try:
                        probed = self._range_probe(
                            entry,
                            output_dir,
                            url,
                            partition,
                            client=client,
                            by_key=fallback_get,
                        )
                    except _ProbeNotFoundError:
                        # HEAD recusado, mas o GET de probe prova que sumiu.
                        not_found += 1
                        continue
                    if probed is not None:
                        return probed
                break
            except Exception as exc:  # noqa: BLE001 - metadata best effort
                head_error = exc
                if self.probe_fail_fast_on_connect and not isinstance(exc, FetchError):
                    failure = _connect_failure(exc)
                    self._registrar_conexao_check(
                        url, ticket, failure, _timeout_of(client)
                    )
                    if failure is not None:
                        # Fonte possivelmente fora do ar: o item segue como
                        # "download" (o ``sync --from-plan`` o acusa).
                        head_error = self._sem_conexao(url, client, exc)
                break
            self._registrar_conexao_check(url, ticket, None)
            if fallback_get and _head_without_validators(candidate):
                # HEAD 200 sem nada com que comparar: o GET Range pode trazer
                # o tamanho (``Content-Range``). Uma tentativa só: o HEAD
                # respondeu, o Range é um complemento.
                try:
                    probed = self._range_probe(
                        entry,
                        output_dir,
                        url,
                        partition,
                        client=client,
                        attempts=1,
                        by_key=True,
                    )
                except _ProbeNotFoundError:
                    probed = None  # o HEAD respondeu 200: segue com ele
                if probed is not None:
                    return probed
            head = candidate
            break

    if head is None:
        local = self.path_builder(output_dir, entry, None)
        if not_found == len(urls_to_try):
            pending = _is_pending_publication(entry)
            if pending:
                logger.info(
                    "[check] %s ainda não publicado pela fonte (404): %s",
                    eid,
                    PENDING_PUBLICATION_REASON,
                )
            return CheckPlanItem(
                dataset=dataset,
                id=eid,
                url=str(entry["url"]),
                partition=partition,
                local_path=str(local),
                remote_etag=None,
                remote_last_modified=None,
                remote_size=None,
                local_exists=local.exists(),
                action="skip-unavailable",
                reason=PENDING_PUBLICATION_REASON if pending else "remote-404",
                entry=dict(entry),
            )
        return CheckPlanItem(
            dataset=dataset,
            id=eid,
            url=str(entry["url"]),
            partition=partition,
            local_path=str(local),
            remote_etag=None,
            remote_last_modified=None,
            remote_size=None,
            local_exists=local.exists(),
            action="download",
            reason=f"metadata-unavailable: {head_error}",
            entry=dict(entry),
        )

    etag = head.headers.get("ETag")
    size_raw = head.headers.get("Content-Length")
    try:
        size = int(size_raw) if size_raw else None
    except (TypeError, ValueError):
        size = None
    last_modified = _parse_head_date(head.headers.get("Last-Modified"))
    local = self.path_builder(output_dir, entry, last_modified)
    local_newer = False
    if self.stamp_from_response:
        local, local_newer = self._stamped_edition(local, head, entry)
    sidecar = manifest_sidecar_path(local)
    exists = local.exists() or sidecar.exists()
    if fallback_get and _head_without_validators(head):
        # Nem o HEAD nem o Range trouxeram validador: nada prova que o
        # arquivo local está em dia. ``local_path`` é o que o ``sync``
        # gravaria (o planejador acha o histórico por ele); a versão local
        # vigente, achada pelo nome sem o carimbo, vai à parte.
        current = _current_local_version(local)
        return CheckPlanItem(
            dataset=dataset,
            id=eid,
            url=str(head.url),
            partition=partition,
            local_path=str(local),
            remote_etag=None,
            remote_last_modified=None,
            remote_size=None,
            local_exists=exists or current is not None,
            action="download",
            reason="no-validators",
            entry=dict(entry),
            current_local_path=str(current) if current else None,
        )
    # O tamanho do catálogo só conta se o HEAD não declara tamanho nenhum
    # (``Content-Length`` ou ``ETag`` com tamanho) e só dá por defasado o
    # arquivo local MENOR que ele (cópia truncada).
    if local_newer:
        action, reason = "skip-up-to-date", "local-newer"
    elif exists and not is_remote_more_recent(
        head, local, expected_size=_catalog_size(entry)
    ):
        if local.exists():
            action, reason = "skip-up-to-date", "local-fresh"
        else:
            action, reason = "skip-up-to-date", "manifest-fresh"
    else:
        action = "download"
        reason = "not-present" if not exists else "remote-newer"
    return CheckPlanItem(
        dataset=dataset,
        id=eid,
        url=str(head.url),
        partition=partition,
        local_path=str(local),
        remote_etag=etag,
        remote_last_modified=head.headers.get("Last-Modified"),
        remote_size=size,
        local_exists=exists,
        action=action,
        reason=reason,
        entry=dict(entry),
        remote_last_modified_source=(
            "header" if head.headers.get("Last-Modified") else None
        ),
    )


def _stamped_edition(
    self: FetcherApp, local: Path, head: Any, entry: dict[str, Any]
) -> tuple[Path, bool]:
    """Com ``stamp_from_response``: a edição do dia que já está em dia, se houver.

    Devolve ``(caminho, local_mais_novo)``. Olha, como o download do core, o nome
    do dia (``local``), o irmão com a hora do ``Last-Modified`` do HEAD (onde
    vai a segunda edição do mesmo dia) e a versão mais alta do dia, e devolve a
    primeira em dia (o ``sync`` não baixa de novo o que já está no disco).
    ``local_mais_novo`` diz que o HEAD fala de uma edição mais velha que a mais
    alta do dia (réplica defasada): nada a baixar. Em qualquer outro caso
    devolve ``(local, False)``, também sem ``Last-Modified`` no HEAD ou com um
    core que não conhece o carimbo de hora.
    """
    modified = _parse_head_datetime(head.headers.get("Last-Modified"))
    if modified is None:
        return local, False
    try:
        from quantilica.core.http_stamp import day_versions, family_of, stale_top
        from quantilica.core.lake import timed_version_path
    except ImportError:  # core anterior ao carimbo pelo download
        return local, False
    size = _catalog_size(entry)
    versions = day_versions(local, family_of(local))
    candidates = [local, timed_version_path(local, modified), *versions[-1:]]
    for candidate in dict.fromkeys(candidates):
        present = candidate.exists() or manifest_sidecar_path(candidate).exists()
        if present and not is_remote_more_recent(head, candidate, expected_size=size):
            return candidate, False
    top = stale_top(local, modified)
    if top is not None:
        logger.warning(
            "[check] %s: %s é mais novo que a fonte (Last-Modified %s); nada a "
            "baixar. Se a fonte republicou de fato uma edição mais velha, ela "
            "não é guardada.",
            entry.get("id", "unknown"),
            top.name,
            head.headers.get("Last-Modified"),
        )
        return top, True
    return local, False


def entry_from_plan(self: FetcherApp, data: dict[str, Any]) -> dict[str, Any]:
    """Restaura uma entry desserializada de um :class:`CheckPlan`.

    O padrão retorna uma cópia rasa de ``data``, sem nenhuma
    transformação. Sobrescreva (subclasse ou
    atribuição de função na instância, que recebe só ``data``) quando
    ``check_entry`` serializa objetos ricos (ex.: ``datetime``) na entry.

    Args:
        data: Entry como lida do plano JSON.

    Returns:
        A entry pronta para ``download_entry``/``path_builder``.
    """
    return dict(data)


def _range_probe(
    self: FetcherApp,
    entry: dict[str, Any],
    output_dir: Path,
    url: str,
    partition: str | None,
    client: Any = None,
    *,
    attempts: int | None = None,
    by_key: bool = False,
) -> CheckPlanItem | None:
    """Probe ``GET`` com ``Range: bytes=0-0`` quando o ``HEAD`` é recusado.

    Nunca lê o corpo: se o servidor ignorar o Range e responder 200, a
    resposta é fechada sem consumir o body.

    Args:
        attempts: Número de tentativas do GET (padrão ``_PROBE_ATTEMPTS``).
        by_key: Compara com a versão local vigente achada pelo nome sem o
            carimbo ``@data`` (``current_local_path``), em vez de só com o
            nome que o ``sync`` gravaria, mas só se ela cobre o ``Last-Modified``
            (carimbo do nome >= a data dele) e o ``ETag`` (igual ao
            ``source_meta.etag`` do sidecar, quando este o guarda) da
            resposta; senão compara com o ``local`` do ``sync``. Sem tamanho mas com ``ETag`` ou
            ``Last-Modified`` na resposta, devolve o veredito com esses
            validadores (``download``) em vez de descartá-los.

    Returns:
        O veredito da entrada, ou ``None`` se o client não suporta
        streaming ou o probe falhou (mantém o comportamento padrão).

    Raises:
        _ProbeNotFoundError: Se o GET de probe responder 404.
    """
    maybe_stream = getattr(
        client if client is not None else self.client, "stream", None
    )
    if not callable(maybe_stream):
        return None
    stream: Callable[..., Any] = maybe_stream  # callable() narrows to object
    probe_headers = (
        {"Range": "bytes=0-0", "Accept-Encoding": "identity"}
        if self.probe_use_range
        else {"Accept-Encoding": "identity"}
    )
    max_attempts = attempts if attempts is not None else _PROBE_ATTEMPTS
    for attempt in range(1, max_attempts + 1):
        try:
            with stream(
                "GET",
                url,
                # identity: Content-Length/Content-Range devem refletir o
                # tamanho real, não o comprimido.
                headers=probe_headers,
            ) as response:
                headers = response.headers
                status = response.status_code
                final_url = str(response.url)
            break
        except HttpStatusError as exc:
            if exc.status_code == 404:
                raise _ProbeNotFoundError(url) from exc
            failure: Exception = exc
            retryable = exc.status_code in _PROBE_RETRY_STATUSES
        except DEFAULT_RETRY_EXCEPTIONS as exc:
            failure, retryable = exc, True
        except Exception as exc:  # noqa: BLE001 - probe é best effort
            failure, retryable = exc, False
        # 429/5xx ou erro de transporte transitório (ex.: 503 intermitente
        # do gov.br): sem nova tentativa, uma URL removida viraria
        # "download" e falharia com 404 no sync.
        if retryable and attempt < max_attempts:
            from quantilica.cli import sdk  # a espera que os testes encurtam

            time.sleep(sdk._PROBE_BACKOFF_S * attempt)
            continue
        # WARNING: uma execução agendada não roda com --verbose e precisa registrar a causa.
        logger.warning(
            "[check] probe Range falhou para %s após %d tentativa(s): %r",
            url,
            attempt,
            failure,
        )
        return None

    total: int | None = None
    content_range = headers.get("Content-Range")
    if status == 206 and content_range and "/" in content_range:
        raw = content_range.rsplit("/", 1)[1].strip()
        total = int(raw) if raw.isdigit() else None
    elif status == 200:
        encoding = (headers.get("Content-Encoding") or "identity").strip()
        if encoding.lower() != "identity":
            return None  # Content-Length seria o tamanho comprimido
        raw = (headers.get("Content-Length") or "").strip()
        total = int(raw) if raw.isdigit() else None
    if total is None and not (
        by_key and (headers.get("ETag") or headers.get("Last-Modified"))
    ):
        return None

    last_modified = _parse_head_date(headers.get("Last-Modified"))
    local = self.path_builder(output_dir, entry, last_modified)
    # Com ``by_key``, o arquivo que vale é a versão local vigente (o nome do
    # ``sync`` leva a data do servidor, ou a de hoje sem ela).
    current = _current_local_version(local) if by_key else None
    # A versão vigente só vale se ainda cobre o que o Range diz da fonte
    # (``Last-Modified`` e ``ETag``); senão compara-se com o nome do ``sync``.
    covers = current is not None and _version_covers_remote(current, headers)
    compared = current if current is not None and covers else local
    sidecar = manifest_sidecar_path(compared)
    local_exists = compared.exists()
    exists = local_exists or sidecar.exists()
    action, reason = "download", "range-probe"
    if total is not None:
        if local_exists and compared.stat().st_size == total:
            action, reason = "skip-up-to-date", "size-match-range-probe"
        elif sidecar.exists():
            with contextlib.suppress(OSError, ValueError, AttributeError):
                data = json.loads(sidecar.read_text(encoding="utf-8"))
                if data.get("size_bytes") == total:
                    action, reason = "skip-up-to-date", "size-match-range-probe"
    return CheckPlanItem(
        dataset=str(entry.get("group") or entry.get("id") or "datasets"),
        id=str(entry.get("id", "unknown")),
        url=final_url,
        partition=partition,
        local_path=str(local),
        remote_etag=headers.get("ETag"),
        remote_last_modified=headers.get("Last-Modified"),
        remote_size=total,
        local_exists=exists,
        action=action,
        reason=reason,
        entry=dict(entry),
        remote_last_modified_source="header" if headers.get("Last-Modified") else None,
        current_local_path=str(current) if current else None,
    )


def _check_entry_isolated(
    self: FetcherApp, entry: dict[str, Any], output_dir: Path
) -> CheckPlanItem:
    """Run :meth:`check_entry` without letting one entry abort the check.

    An unexpected error (e.g. ``OSError`` while building the local path)
    is retried once; if it persists the entry becomes a conservative
    ``download`` verdict, so the plan still covers every other entry
    instead of the whole ``check`` exiting 1.
    """
    for attempt in (1, 2):
        try:
            return self.check_entry(entry, output_dir)
        except Exception as exc:  # noqa: BLE001 - isolate per entry
            failure = exc
            if attempt == 1:
                time.sleep(1.0)
    eid = str(entry.get("id", "unknown"))
    logger.warning(
        "[check] falha ao verificar %s (%s: %s); marcada para download",
        eid,
        type(failure).__name__,
        failure,
    )
    return CheckPlanItem(
        dataset=str(entry.get("group") or entry.get("id") or "datasets"),
        id=eid,
        url=str(entry.get("url", "")),
        partition=_partition_label(entry),
        local_path="",
        remote_etag=None,
        remote_last_modified=None,
        remote_size=None,
        local_exists=False,
        action="download",
        reason=f"check-error: {type(failure).__name__}: {failure}",
        entry=dict(entry),
    )


def check_datasets(
    self: FetcherApp,
    entries: list[dict[str, Any]],
    output_dir: Path,
    workers: int = 4,
) -> CheckPlan:
    """Checks freshness for a list of dataset entries (no downloads).

    Args:
        entries: List of dataset entries to check.
        output_dir: The base directory used for path computation.
        workers: Maximum number of parallel checks.

    Returns:
        A :class:`CheckPlan` with one verdict per entry.
    """
    results: list[CheckPlanItem | None] = [None] * len(entries)
    self._reset_hosts_check()
    self._em_check_datasets = True
    self._check_thread_local = threading.local()
    self._check_clients = []

    def _worker(index: int, entry: dict[str, Any]) -> None:
        if _discovery.is_sentinel(entry):
            results[index] = _discovery.sentinel_item(entry)
            return
        results[index] = self._check_entry_isolated(entry, output_dir)
        if (index + 1) % 100 == 0 or index + 1 == len(entries):
            logger.info("[check] %d/%d verificados", index + 1, len(entries))

    try:
        with graceful_executor(max_workers=workers) as executor:
            try:
                futures = {
                    executor.submit(_worker, index, entry): index
                    for index, entry in enumerate(entries)
                }
                for future in concurrent.futures.as_completed(futures):
                    future.result()
            except KeyboardInterrupt:
                get_console().print("\n[yellow]Interrompido.[/yellow]")
                raise typer.Exit(130) from None
    finally:
        # A memória de host e o pool do check são de uma execução só.
        self._em_check_datasets = False
        self._check_thread_local = None
        with self._check_clients_lock:
            to_close = list(self._check_clients)
            self._check_clients.clear()
        for client in to_close:
            with contextlib.suppress(Exception):
                client.close()
        self._reset_hosts_check()

    generated = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    return CheckPlan(
        fetcher=self.name,
        output_dir=str(output_dir),
        generated_at=generated,
        items=[item for item in results if item is not None],
    )
