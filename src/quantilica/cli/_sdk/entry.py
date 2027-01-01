"""Leitura da entrada do catálogo, datas e o layout canônico do bruto."""

from __future__ import annotations

import contextlib
import datetime as dt
import email.utils
import re
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from quantilica.core.http import HttpStatusError
from quantilica.core.manifests import read_sidecar_source_meta
from quantilica.core.registry import FetcherInfo
from quantilica.core.storage import StampedDataRepository, format_partition_token


class DataRepository(StampedDataRepository):
    """Canonical data repository layout shared by Quantilica fetchers.

    Inherits standard path resolution from
    :class:`quantilica.core.storage.BaseDataRepository`, storing files under
    ``{dataset_id}/`` directly with stamped filenames following the ecosystem
    convention ``{slug}[_{partition}]@{YYYYMMDD}.{ext}``.
    """


def default_path_builder(
    output_dir: Path,
    entry: dict[str, Any],
    last_modified: dt.date | None = None,
) -> Path:
    """Canonical path builder used when a fetcher does not provide one.

    Args:
        output_dir: The root output directory.
        entry: The dataset entry dictionary.
        last_modified: The last modified date of the dataset.

    Returns:
        Path: The destination path for the entry.
    """
    return DataRepository(output_dir).path_for_entry(entry, last_modified=last_modified)


def make_resolve_groups(
    groups_dict: dict[str, dict[str, Any]],
    aliases_dict: Mapping[str, list[str] | str],
) -> Callable[[Iterable[str] | None], list[str]]:
    """Build a resolver mapping group keys/aliases to canonical group IDs.

    Args:
        groups_dict: Dictionary of dataset groups and their metadata.
        aliases_dict: Dictionary of alias mappings to dataset groups.

    Returns:
        Callable: A function receiving group keys and/or aliases (or None for
        all groups) and returning the deduplicated canonical group IDs in
        declaration order. Raises ValueError on unknown keys.
    """
    groups = list(groups_dict)
    aliases = dict(aliases_dict)

    def resolve(keys: Iterable[str] | None = None) -> list[str]:
        resolved: list[str] = []
        for key in groups if keys is None else keys:
            target = aliases.get(key)
            expanded = (
                ([target] if isinstance(target, str) else list(target))
                if target is not None
                else ([key] if key in groups_dict else [])
            )
            if not expanded:
                raise ValueError(f"Grupo desconhecido: {key!r}")
            for canon in expanded:
                if canon not in resolved:
                    resolved.append(canon)
        return resolved

    return resolve


def derive_fetcher_info(name: str) -> FetcherInfo:
    """Deriva um :class:`FetcherInfo` mínimo do nome do fetcher.

    Usado quando o fetcher ainda não declara ``info``: o id é o ``name`` sem o
    sufixo ``-fetcher``, normalizado (``bcb_sgs-fetcher`` -> ``bcb-sgs``).
    """
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower().removesuffix("-fetcher"))
    slug = slug.strip("-") or "fetcher"
    return FetcherInfo(id=slug, nome=slug)


# Marca na entrada do catálogo (``entry["pending_publication"] = True``): o
# período corrente é gerado antes de a fonte publicá-lo (virada de ano/mês). Um
# 404 nessa entrada (em todas as URLs dela) não é erro: o ``sync`` a conta como
# pulada, com este motivo, e o ``check`` a devolve como ``skip-unavailable``.
PENDING_PUBLICATION_KEY = "pending_publication"


PENDING_PUBLICATION_REASON = "pending-publication"


# Falha de descoberta vista pelo ``check``: o fetcher devolve, no lugar das entradas
# que não conseguiu listar, um item ``skip-unavailable`` com este motivo e a causa
# em ``entry["error"]`` (e ``entry["error_class"]``, se houver). O plano dos demais
# itens é gravado e o ``check`` sai 0; o ``sync --from-plan`` conta cada item como
# erro (saída 3 se algo baixou, 1 se nada).
LISTING_ERROR_REASON = "listing-error"


def _partition_label(entry: dict[str, Any]) -> str | None:
    """Human-readable partition label for a dataset entry."""
    return format_partition_token(entry)


def _parse_head_date(value: str | None) -> dt.date | None:
    """Parse an HTTP Last-Modified header value into a date, or None."""
    if not value:
        return None
    with contextlib.suppress(Exception):
        return email.utils.parsedate_to_datetime(value).date()
    return None


def _parse_head_datetime(value: str | None) -> dt.datetime | None:
    """Parse an HTTP ``Last-Modified`` into an aware UTC datetime, or None."""
    if not value:
        return None
    with contextlib.suppress(Exception):
        parsed = email.utils.parsedate_to_datetime(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.UTC)
        return parsed.astimezone(dt.UTC)
    return None


def _catalog_size(entry: dict[str, Any]) -> int | None:
    """Tamanho em bytes que o catálogo declara em ``entry["remote_size"]``.

    Só vale um inteiro positivo (ou o texto de um, como vem de um JSON de
    catálogo): zero, negativo, booleano, fração ou texto ilegível viram
    ``None``, porque um tamanho duvidoso faria o cliente recusar um download
    íntegro. É o tamanho que o catálogo afirma, nunca uma estimativa.
    """
    raw = entry.get("remote_size")
    if isinstance(raw, bool):
        return None
    if isinstance(raw, str):
        text = raw.strip()
        # Só dígitos ASCII: ``"²".isdigit()`` é verdadeiro e ``int("²")`` falha.
        if text.isascii() and text.isdecimal():
            raw = int(text)
    if isinstance(raw, int) and raw > 0:
        return raw
    return None


def _head_without_validators(response: Any) -> bool:
    """``True`` se a resposta de HEAD não traz nada com que comparar.

    Sem ``ETag``, sem ``Last-Modified`` e sem ``Content-Length`` positivo,
    nenhuma comparação com o arquivo local prova que ele está em dia.
    """
    headers = response.headers
    if headers.get("ETag") or headers.get("Last-Modified"):
        return False
    raw = (headers.get("Content-Length") or "").strip()
    return not (raw.isascii() and raw.isdecimal() and int(raw) > 0)


_VERSION_STAMP = re.compile(r"@(\d{8})(?:T(\d{6}))?(?=\.|$)")


def _split_stamp(name: str) -> tuple[str, str]:
    """``(nome sem o carimbo, carimbo)`` de um arquivo bruto.

    ``x_2023@20261105.csv`` -> ``("x_2023.csv", "20261105T000000")``; sem
    carimbo, o carimbo é vazio (a versão mais antiga possível).
    """
    found = list(_VERSION_STAMP.finditer(name))
    if not found:
        return name, ""
    m = found[-1]
    stamp = f"{m.group(1)}T{m.group(2) or '000000'}"
    return name[: m.start()] + name[m.end() :], stamp


def _current_local_version(target: Path) -> Path | None:
    """Versão local vigente de ``target``, achada pelo nome sem o carimbo.

    Duas versões são o mesmo arquivo quando só o carimbo ``@AAAAMMDD`` (ou
    ``@AAAAMMDDTHHMMSS``) do nome difere (``x@20261021.csv`` e ``x.csv``): o
    resto do nome, extensões inclusive, tem de ser igual (sem distinguir
    maiúsculas). Isso vale para qualquer extensão e não confunde ``.csv.gz``
    com ``.csv.zip``. Vale a de carimbo mais novo; a sem carimbo é a mais
    antiga. Um sidecar ``.manifest.json`` sem o dado (retenção efêmera) também
    conta, e temporários ``.tmp`` são ignorados. Sem nenhuma versão, ``None``.
    """
    directory = target.parent
    if not directory.is_dir():
        return None
    wanted = _split_stamp(target.name)[0].lower()
    suffix = ".manifest.json"
    best: tuple[str, str] | None = None
    try:
        children = list(directory.iterdir())
    except OSError:
        return None
    for child in children:
        name = child.name
        if name.endswith(suffix):
            name = name[: -len(suffix)]
        elif not child.is_file() or name.endswith(".tmp"):
            continue
        bare, stamp = _split_stamp(name)
        if bare.lower() != wanted:
            continue
        if best is None or (stamp, name) > best:
            best = (stamp, name)
    return directory / best[1] if best else None


def _version_covers_remote(current: Path, headers: Mapping[str, str]) -> bool:
    """A versão local vigente ``current`` ainda vale diante dos validadores do Range?

    ``Last-Modified``: só vale se a data do carimbo do nome (sem carimbo, a do
    mtime do arquivo) é maior ou igual à dele; uma fonte que republicou depois
    do carimbo não é coberta pela versão vigente. ``ETag``: se o sidecar da
    versão guarda o ``ETag`` de origem (``source_meta.etag``), tem de ser
    igual; sem o dado no sidecar, o ``ETag`` não decide. Sem nenhum dos dois
    cabeçalhos, a versão vale.
    """
    lm = _parse_head_date(headers.get("Last-Modified"))
    if lm is not None:
        stamp = _split_stamp(current.name)[1]
        if stamp:
            local_day = dt.datetime.strptime(stamp[:8], "%Y%m%d").date()
        else:
            try:
                local_day = dt.datetime.fromtimestamp(
                    current.stat().st_mtime, tz=dt.UTC
                ).date()
            except OSError:
                return False
        if local_day < lm:
            return False
    etag = headers.get("ETag")
    if etag:
        meta = None
        with contextlib.suppress(OSError, ValueError, TypeError, AttributeError):
            meta = read_sidecar_source_meta(current)
        recorded = getattr(meta, "etag", None)
        if recorded and recorded != etag:
            return False
    return True


def _coerce_source_datetime(value: Any) -> dt.datetime | None:
    """Turn a date a catalogue entry carries into an aware UTC datetime.

    Accepts ``datetime`` (naive is taken as UTC), ``date`` (midnight UTC), an
    ISO 8601 string (``Z`` or offset) or an HTTP-date. Anything else, or an
    unparseable text, is ``None``: the date is optional metadata and a bad
    value must never stop a download.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, dt.datetime):
        parsed = value
    elif isinstance(value, dt.date):
        parsed = dt.datetime(value.year, value.month, value.day)
    elif isinstance(value, str) and value.strip():
        text = value.strip()
        try:
            parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return _parse_head_datetime(text)
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.UTC)
    return parsed.astimezone(dt.UTC)


def _is_pending_publication(entry: Mapping[str, Any]) -> bool:
    """``True`` se a entrada traz a marca ``pending_publication``."""
    return bool(entry.get(PENDING_PUBLICATION_KEY))


def _is_not_found(exc: BaseException | None) -> bool:
    """``True`` se ``exc`` é um ``HttpStatusError`` 404 (ou foi causado por um).

    Segue só ``__cause__`` (``raise X from 404``), nunca ``__context__``: uma
    falha (tempo esgotado, 5xx) levantada enquanto um 404 era tratado não é um
    404 e não pode ser perdoada.
    """
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, HttpStatusError) and exc.status_code == 404:
            return True
        exc = exc.__cause__
    return False
