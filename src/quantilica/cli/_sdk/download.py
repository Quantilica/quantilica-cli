"""Download de uma entrada e da lista delas, com os ganchos deles."""

from __future__ import annotations

import concurrent.futures
import contextlib
import datetime as dt
import functools
import inspect
import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import typer
from quantilica.core.exceptions import FetchError
from quantilica.core.ftp import FtpClient
from quantilica.core.http import HttpClient, HttpStatusError, ProgressCallback
from quantilica.core.logging import get_logger
from quantilica.core.storage import expected_format_for_path
from rich.console import Group
from rich.live import Live

from quantilica.cli._sdk.entry import (
    PENDING_PUBLICATION_REASON,
    _catalog_size,
    _coerce_source_datetime,
    _is_not_found,
    _is_pending_publication,
)
from quantilica.cli.summary import DownloadStats
from quantilica.cli.ui import (
    ProgressPool,
    get_console,
    graceful_executor,
    make_batch_progress,
    make_download_progress,
)

if TYPE_CHECKING:
    from quantilica.cli.sdk import FetcherApp


# O mesmo logger de quando tudo morava em ``sdk.py``.
logger = get_logger("quantilica.cli.sdk")


def _download_file(
    self: FetcherApp,
    url: str,
    output: Path,
    progress: ProgressCallback | None = None,
    *,
    force: bool = False,
    dataset_id: str | None = None,
    expected_format: str | None = None,
    source_modified: dt.datetime | None = None,
    modified_source: str | None = None,
    expected_size: int | None = None,
    target_for_last_modified: Callable[[dt.datetime], Path] | None = None,
) -> Path:
    """Baixa ``url`` em ``output`` com o ``download_with_manifest`` do cliente.

    ``target_for_last_modified`` (só com ``stamp_from_response``) recalcula o
    destino pelo ``Last-Modified`` da resposta do GET e protege o bruto
    existente de ser sobrescrito (ver o do cliente HTTP do core). Só é
    repassado se o cliente aceita o parâmetro; o caminho devolvido é o final.

    ``expected_size`` é o tamanho em bytes que o catálogo conhece do
    arquivo (``entry["remote_size"]``, ver :func:`_catalog_size`). Vai ao
    cliente HTTP do core, que só o usa quando o servidor não declara o
    tamanho (``Content-Length`` e ``Content-Range`` valem mais): um
    download menor que ele é recusado e o arquivo local menor que ele
    (cópia truncada) é baixado de novo. Só é repassado se positivo e se o cliente aceita o
    parâmetro (o ``FtpClient`` e um core anterior à 0.34 não aceitam).

    ``source_modified``/``modified_source`` são o que o chamador já sabe da
    origem (catálogo, listagem, HEAD do plano) e vão ao sidecar
    (``source_meta``); só são repassados se o cliente aceita o parâmetro, e
    o que o servidor responde na hora (``Last-Modified``, ``MDTM``)
    continua valendo mais que a data do chamador. Sem data nenhuma, vale
    ``default_modified_source`` (ex.: ``"coleta"``). Uma procedência sem
    data só vai ao cliente quando é ``"coleta"``.

    Nada daqui liga a dica de frescor do FTP (``remote_size`` e
    ``remote_modified`` do ``FtpClient``): a data do ``LIST`` tem precisão
    de minuto ou de dia e hora local, e nunca igualaria o ``MDTM`` gravado.
    """
    if dataset_id:
        resolved_dataset_id = dataset_id
    elif (
        output.parent.name.isdigit()
        and len(output.parent.name) == 4
        and output.parent.parent.name not in ("", ".")
    ):
        resolved_dataset_id = output.parent.parent.name
    else:
        resolved_dataset_id = output.parent.name or self.source_id
    # `force` só é repassado quando True: clients/subclasses antigos não
    # precisam aceitar o kwarg.
    extra: dict[str, Any] = {"force": True} if force else {}
    # Deduplication by SHA-256 for REMOTE_ONLY sources.
    # When freshness_policy is REMOTE_ONLY, we skip the HEAD probe and rely on
    # content hash comparison to avoid creating new @YYYYMMDD versions for
    # unchanged content.
    try:
        from quantilica.core.sync import FreshnessPolicy

        if getattr(
            self, "freshness_policy", None
        ) == FreshnessPolicy.REMOTE_ONLY and self._client_accepts(
            "deduplicate_by_sha256"
        ):
            extra["deduplicate_by_sha256"] = True
    except Exception:
        pass
    # F4: valida a assinatura do payload automaticamente pela extensão do
    # destino (Soft-200 HTML, WAF e arquivos truncados). Passe
    # ``expected_format=""`` para desativar em casos especiais. Clientes
    # que não aceitam o kwarg (ex.: FtpClient) são ignorados.
    fmt = (
        expected_format
        if expected_format is not None
        else expected_format_for_path(output.name)
    )
    if fmt and self._client_accepts("expected_format"):
        extra["expected_format"] = fmt
    origin = modified_source
    if source_modified is None and origin is None:
        origin = self.default_modified_source
    if source_modified is None and origin != "coleta":
        # Sem data, só "coleta" explica a ausência; outra procedência
        # sozinha afirmaria uma data que não existe.
        origin = None
    if source_modified is not None:
        if self._client_accepts("source_modified"):
            extra["source_modified"] = source_modified
        else:
            # Sem a data, a procedência sozinha diria que não há data.
            origin = None
    if origin is not None and self._client_accepts("modified_source"):
        extra["modified_source"] = origin
    if (
        expected_size is not None
        and not isinstance(expected_size, bool)
        and expected_size > 0
        and self._client_accepts("expected_size")
    ):
        extra["expected_size"] = int(expected_size)
    if target_for_last_modified is not None and self._client_accepts(
        "target_for_last_modified"
    ):
        extra["target_for_last_modified"] = target_for_last_modified
    return self.client.download_with_manifest(
        url,
        output,
        source_id=self.source_id,
        dataset_id=resolved_dataset_id,
        producer=self.name,
        progress=progress,
        **extra,
    )


def _source_origin_kwargs(
    self: FetcherApp, entry: dict[str, Any], url: str
) -> dict[str, Any]:
    """O que o plano e a entrada já sabem da origem de ``url``.

    Devolve ``source_modified`` e ``modified_source`` (os que houver) para
    o ``_download_file``, só se ele os aceita (um ``_download_file``
    sobrescrito por um fetcher antigo não os recebe). É só metadado do
    sidecar: nada aqui muda o frescor.

    Chaves da entrada (todas opcionais; valor ilegível é ignorado):

    * ``source_modified`` e ``modified_source``: data de origem que o
      catálogo conhece e sua procedência (``"catalogo"``, ``"list"``,
      ``"api"``...; ``"catalogo"`` se ausente).
    * ``remote_modified``: a data da listagem. Sem ``modified_source``
      declarado, a procedência é ``"list"`` se o cliente é um
      ``FtpClient`` e ``"catalogo"`` nos demais.
    * ``remote_size``: ignorado aqui (não é metadado de origem nem serve à
      dica de frescor do FTP); o tamanho vai ao cliente como
      ``expected_size`` por ``download_entry``.

    A data do HEAD do plano vale ``"header"``, e vence a da entrada, por
    ser a do servidor, mas só quando o plano diz que ela veio do
    ``Last-Modified`` da sonda genérica (``remote_last_modified_source``):
    um ``check_entry`` próprio pode pôr no plano a data de um catálogo.
    """
    found: dict[str, Any] = {}
    declared = entry.get("modified_source")
    declared_source = str(declared) if declared else None
    plan_times = self._plan_head_times
    plan_time = (
        plan_times.get(url)
        if plan_times is not None and not self._is_remote_only()
        else None
    )
    listed = _coerce_source_datetime(entry.get("remote_modified"))
    catalogued = _coerce_source_datetime(entry.get("source_modified"))
    if plan_time is not None:
        found["source_modified"] = plan_time
        found["modified_source"] = "header"
    elif catalogued is not None:
        found["source_modified"] = catalogued
        found["modified_source"] = declared_source or "catalogo"
    elif listed is not None:
        found["source_modified"] = listed
        found["modified_source"] = declared_source or (
            "list" if isinstance(self.client, FtpClient) else "catalogo"
        )
    if not found:
        return {}
    try:
        params = inspect.signature(self._download_file).parameters
    except (ValueError, TypeError):
        return found
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return found
    return {k: v for k, v in found.items() if k in params}


def _client_accepts(self: FetcherApp, kwarg: str) -> bool:
    """Tell whether ``client.download_with_manifest`` takes ``kwarg``.

    Clients such as ``FtpClient`` do not accept every HTTP-only option, so
    optional kwargs are only forwarded when the signature allows them (or
    when it cannot be inspected, to keep the previous behaviour).
    """
    try:
        sig = inspect.signature(self.client.download_with_manifest)
    except (ValueError, TypeError):
        return True
    return any(
        p.kind == inspect.Parameter.VAR_KEYWORD or p.name == kwarg
        for p in sig.parameters.values()
    )


def download_skip_reason(
    self: FetcherApp, entry: dict[str, Any], path: Path
) -> str | None:
    """Gancho opcional: motivo de um download que não deve contar como baixado.

    Chamado pelo ``sync`` depois de ``download_entry`` devolver ``path``.
    Se devolver um texto, a entrada vai para ``skipped_items`` do resumo com
    esse motivo (sem erro); ``None`` (padrão) mantém o sucesso normal.
    """
    return None


def _entry_output(
    self: FetcherApp,
    output_dir: Path,
    entry: dict[str, Any],
    url: str,
    last_modified: dt.date | None,
) -> Path:
    """O destino de ``entry`` baixada de ``url`` com o carimbo ``last_modified``.

    É o ``path_builder`` da entrada; numa URL de reserva (``fallback_urls``)
    com outra extensão, o nome leva a extensão dela.
    """
    output = self.path_builder(output_dir, entry, last_modified)
    # Use original ext for output filename but override if url has different one
    if url != entry["url"]:
        actual_ext = url.split(".")[-1]
        if "ext" in entry and output.name.endswith(f".{entry['ext']}"):
            new_name = output.name[: -(len(entry["ext"]) + 1)] + f".{actual_ext}"
            output = output.with_name(new_name)
    return output


def _stamped_output(
    self: FetcherApp,
    output_dir: Path,
    entry: dict[str, Any],
    url: str,
    modified: dt.datetime,
) -> Path:
    """O destino pelo ``Last-Modified`` do GET (``stamp_from_response``).

    A mesma convenção do nome calculado pela consulta: o dia de
    ``modified``, que o core entrega no fuso em que o servidor escreveu a
    data (``_parse_head_date`` lê o dia do mesmo modo), então HEAD e GET que
    concordam dão exatamente o nome de sempre.
    """
    return self._entry_output(output_dir, entry, url, modified.date())


def _file_accepts(self: FetcherApp, kwarg: str) -> bool:
    """Tell whether ``_download_file`` (possibly overridden) takes ``kwarg``."""
    try:
        params = inspect.signature(self._download_file).parameters
    except (ValueError, TypeError):
        return False
    return any(
        p.kind == inspect.Parameter.VAR_KEYWORD or p.name == kwarg
        for p in params.values()
    )


def download_entry(
    self: FetcherApp,
    entry: dict[str, Any],
    output_dir: Path,
    *,
    dry_run: bool = False,
    progress: ProgressCallback | None = None,
    force: bool = False,
) -> Path:
    """Download one dataset entry and return the destination path.

    Args:
        entry: Dictionary containing dataset metadata (url, id, etc).
        output_dir: Destination directory.
        dry_run: If True, computes the destination path without downloading.
        progress: Optional callback to track download progress.
        force: Se True, ignora a checagem de frescor local e baixa sempre.

    Returns:
        The local path where the file was (or would be) saved.

    Raises:
        FetchError: If no valid URLs could be downloaded.
        HttpStatusError: On non-404 HTTP errors.
    """
    urls_to_try = [entry["url"]]
    if "fallback_urls" in entry and entry["fallback_urls"]:
        urls_to_try.extend(entry["fallback_urls"])

    entry_dataset_id = (
        str(entry.get("group") or entry.get("dataset") or entry.get("id") or "") or None
    )

    last_err = None

    for url in urls_to_try:
        try:
            plan_dates = self._plan_head_dates
            if (
                plan_dates is not None
                and url in plan_dates
                and not self._is_remote_only()
            ):
                last_modified: dt.date | None = plan_dates[url]
            else:
                last_modified = self._safe_head_date(url)
            output = self._entry_output(output_dir, entry, url, last_modified)

            if dry_run:
                return output
            dl_kwargs: dict[str, Any] = {"progress": progress}
            if force:
                dl_kwargs["force"] = True
            dl_kwargs.update(self._source_origin_kwargs(entry, url))
            if entry_dataset_id is not None:
                try:
                    sig = inspect.signature(self._download_file)
                    if any(
                        p.kind == inspect.Parameter.VAR_KEYWORD
                        or p.name == "dataset_id"
                        for p in sig.parameters.values()
                    ):
                        dl_kwargs["dataset_id"] = entry_dataset_id
                except (ValueError, TypeError):
                    dl_kwargs["dataset_id"] = entry_dataset_id
            # O tamanho do catálogo é o da URL principal; as de reserva
            # (``fallback_urls``) podem ser outro arquivo.
            catalog_size = _catalog_size(entry) if url == entry["url"] else None
            if catalog_size is not None:
                try:
                    sig = inspect.signature(self._download_file)
                    if any(
                        p.kind == inspect.Parameter.VAR_KEYWORD
                        or p.name == "expected_size"
                        for p in sig.parameters.values()
                    ):
                        dl_kwargs["expected_size"] = catalog_size
                except (ValueError, TypeError):
                    dl_kwargs["expected_size"] = catalog_size
            entry_format = entry.get("expected_format")
            if entry_format is not None:
                try:
                    sig = inspect.signature(self._download_file)
                    if any(
                        p.kind == inspect.Parameter.VAR_KEYWORD
                        or p.name == "expected_format"
                        for p in sig.parameters.values()
                    ):
                        dl_kwargs["expected_format"] = str(entry_format)
                except (ValueError, TypeError):
                    dl_kwargs["expected_format"] = str(entry_format)
            if self.stamp_from_response and self._file_accepts(
                "target_for_last_modified"
            ):
                dl_kwargs["target_for_last_modified"] = functools.partial(
                    self._stamped_output, output_dir, entry, url
                )
            return self._download_file(url, output, **dl_kwargs)
        except HttpStatusError as exc:
            if exc.status_code == 404:
                last_err = exc
                continue
            raise

    if last_err:
        raise last_err
    raise FetchError(f"No valid URLs for {entry.get('id', 'unknown')}")


def _expand_group(self: FetcherApp, key: str) -> list[str]:
    if key in self.aliases:
        return self.aliases[key]
    if key in self.groups:
        return [key]
    return []


def download_datasets(
    self: FetcherApp,
    entries: list[dict[str, Any]],
    output_dir: Path,
    workers: int = 4,
    *,
    force: bool = False,
) -> tuple[int, int, list[tuple[str, str]]]:
    """Executes parallel download for a list of dataset entries.

    Args:
        entries: List of dataset entries to download.
        output_dir: The target base directory for downloads.
        workers: Maximum number of parallel downloads.
        force: Se True, ignora a checagem de frescor local e baixa tudo.

    Returns:
        A tuple containing:
        - downloaded_count: Number of successfully downloaded files.
        - total_count: Total number of files attempted.
        - errors_list: A list of tuples containing the dataset ID and the error message.
    """
    console = get_console()
    total = len(entries)
    overall = make_batch_progress(console)
    file_prog = make_download_progress(console)
    overall_task = overall.add_task("[cyan]Baixando...[/cyan]", total=total)

    downloaded = 0
    errors: list[tuple[str, str]] = []
    pool = ProgressPool(workers=workers, file_prog=file_prog)
    stats = self.last_download_stats = DownloadStats()

    # Pooling por worker: cada thread mantém seu HttpClient com keep-alive.
    thread_local = threading.local()
    _worker_clients: list[HttpClient] = []
    # O client do app (ou o da thread que chamou).
    base_client = self.client

    def _get_worker_client() -> HttpClient | FtpClient:
        if isinstance(base_client, FtpClient):
            return base_client
        if not hasattr(thread_local, "client"):
            # Reusa config do client canônico, mas com sessão persistente.
            c = self._clone_http_client(base_client)
            c.__enter__()
            thread_local.client = c
            _worker_clients.append(c)
        return thread_local.client  # type: ignore[return-value]

    def _worker(entry: dict[str, Any]) -> bool:
        # ``self.client`` passa a ser o desta thread (com pooling); as outras
        # e o app não veem a troca.
        self._thread_state().client = _get_worker_client()
        try:
            eid = entry.get("id", "unknown")
            with pool.acquire(description=f"[cyan]{eid}[/cyan]") as cb:
                measured = stats.track().forwarding(cb)
                if force:
                    saved = self.download_entry(
                        entry, output_dir, progress=measured, force=True
                    )
                else:
                    saved = self.download_entry(entry, output_dir, progress=measured)
                reason = self.download_skip_reason(entry, saved)
                if reason:
                    # Gancho do plugin: o arquivo não foi mantido (não conta
                    # como baixado) e também não é erro.
                    stats.skipped(str(eid), reason)
                else:
                    stats.succeeded(measured)
                return True
        except Exception as exc:
            eid = str(entry.get("id", "unknown"))
            if _is_pending_publication(entry) and _is_not_found(exc):
                # Período corrente que a fonte ainda não publicou: não é
                # erro do arquivo (não afeta o código de saída).
                logger.info(
                    "[sync] %s ainda não publicado pela fonte (404); "
                    "entrada pulada (%s).",
                    eid,
                    PENDING_PUBLICATION_REASON,
                )
                stats.skipped(eid, PENDING_PUBLICATION_REASON)
                return True
            stats.failed()
            errors.append((entry.get("id", "unknown"), str(exc)))
            return False
        finally:
            del self._thread_state().client

    with graceful_executor(max_workers=workers) as executor:
        try:
            with Live(
                Group(overall, file_prog),
                console=console,
                refresh_per_second=10,
            ):
                futures = {executor.submit(_worker, entry): entry for entry in entries}
                for future in concurrent.futures.as_completed(futures):
                    overall.update(overall_task, advance=1)
                    if future.result():
                        downloaded += 1
        except KeyboardInterrupt:
            console.print("\n[yellow]Interrompido.[/yellow]")
            raise typer.Exit(130) from None
        finally:
            for c in _worker_clients:
                with contextlib.suppress(Exception):
                    c.close()

    return downloaded, total, errors
