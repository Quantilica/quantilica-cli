"""Gancho de descoberta: a falha de listagem que o ``sync`` e o ``check`` contam.

Uma fonte cujo catálogo vem de uma listagem remota (pacotes do CKAN, bucket, FTP,
página) pode falhar sem derrubar o fetcher: o grupo fica sem alguns arquivos e,
sem tratamento, o ``sync`` sai 0 com menos dados. O gancho faz a falha aparecer:

- ``sync`` direto: cada falha vira um erro ``descoberta:<...>`` do resultado do
  ``download_datasets``; a saída é 3 (algo baixou) ou 1 (nada baixou).
- ``check``: a falha vira um item ``skip-unavailable`` com motivo
  ``listing-error`` do plano (o ``check`` sai 0 e grava o plano dos demais) e o
  ``sync --from-plan`` o conta como erro. Com ``on_check="abort"`` o ``check``
  sai 1 em vez de gravar o plano.

O fetcher só declara como obter as falhas (:class:`DiscoverySpec`) e liga o
gancho em uma linha::

    fetcher = FetcherApp(...)
    fetcher.discovery_report(DiscoverySpec(failures=group_failures))

A ligação troca ``list_datasets``, ``download_datasets`` e ``check_entry`` do
próprio objeto: faça-a depois de qualquer troca desses métodos por atribuição, e
uma única vez por ``FetcherApp``.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import typer
from quantilica.core.logging import get_logger

from quantilica.cli.sdk import LISTING_ERROR_REASON, CheckPlanItem

if TYPE_CHECKING:
    from quantilica.cli.sdk import FetcherApp

__all__ = [
    "ERROR_PREFIX",
    "LISTING_ERROR_TYPE",
    "DiscoveryFailure",
    "DiscoveryReport",
    "DiscoverySpec",
    "install_discovery",
]

logger = get_logger(__name__)

#: ``type`` da entrada sentinela que o ``check`` leva ao plano.
LISTING_ERROR_TYPE = "listing-error"
#: Prefixo do id dos erros que o ``sync`` soma ao resultado.
ERROR_PREFIX = "descoberta"


@dataclass(frozen=True)
class DiscoveryFailure:
    """Uma falha de descoberta: o que não se conseguiu listar e por quê.

    Attributes:
        group: Grupo canônico em que a falha foi vista.
        item: O recurso que falhou (pacote, dataset, trimestre, página).
        error: A causa.
        url: Onde a listagem foi tentada.
        error_class: Nome da classe do erro; vazio quando não há exceção.
        dataset: Rótulo da falha no plano do ``check`` (campos ``group`` e
            ``dataset`` da sentinela). Sem ele vale ``group``; fetchers cujo plano
            lista por dataset, e não por grupo, passam o dataset aqui.
    """

    group: str
    item: str
    error: str
    url: str = ""
    error_class: str = ""
    dataset: str | None = None

    def __str__(self) -> str:
        """``<item>: <classe>: <causa>``, sem as partes vazias."""
        return ": ".join(p for p in (self.item, self.error_class, self.error) if p)


@dataclass(frozen=True)
class DiscoverySpec:
    """Como o fetcher obtém as falhas de descoberta e como elas se reportam.

    Declare ``failures`` **ou** ``listing``:

    Attributes:
        failures: ``grupo canônico -> falhas``, consultado depois que o
            ``list_datasets`` do app listou o grupo (a fonte guarda as falhas da
            última listagem).
        listing: ``grupo -> (entradas, falhas)``, para quem só obtém as falhas
            ao listar; substitui o ``list_datasets`` do app.
        groups: ``grupo pedido -> grupos canônicos`` cujas falhas consultar
            (padrão: o próprio grupo). Só vale com ``failures``.
        on_check: ``"tolerate"`` (padrão) leva a falha ao plano como sentinela;
            ``"abort"`` faz o ``check`` sair 1 sem gravar plano.
        error_for: ``falha -> (id do erro, mensagem)``. Sem ele, o ``sync`` conta
            um erro por grupo (``descoberta:<grupo>``, causas separadas por
            ``; ``); com ele, um erro por falha.
        max_causes: Quantas causas a mensagem do erro de um grupo cita (``None``
            cita todas); o resto vira ``(+N falha(s))``. Só vale sem ``error_for``.
        tolerate: Contexto que envolve a listagem do ``check`` (para o catálogo
            da fonte registrar a falha em vez de levantar).
    """

    failures: Callable[[str], Iterable[DiscoveryFailure]] | None = None
    listing: (
        Callable[[str], tuple[Sequence[dict[str, Any]], Iterable[DiscoveryFailure]]]
        | None
    ) = None
    groups: Callable[[str], Iterable[str]] | None = None
    on_check: Literal["tolerate", "abort"] = "tolerate"
    error_for: Callable[[DiscoveryFailure], tuple[str, str]] | None = None
    max_causes: int | None = 5
    tolerate: Callable[[], AbstractContextManager[Any]] | None = None


@dataclass
class DiscoveryReport:
    """Falhas vistas ao listar e ainda não reportadas, por grupo canônico."""

    pending: dict[str, list[DiscoveryFailure]] = field(default_factory=dict)

    def take(self) -> dict[str, list[DiscoveryFailure]]:
        """Devolve as falhas pendentes e zera o estado."""
        pending, self.pending = self.pending, {}
        return pending


def sentinel(failure: DiscoveryFailure) -> dict[str, Any]:
    """Entrada sentinela de uma descoberta que falhou (vai ao plano do ``check``)."""
    label = failure.dataset or failure.group
    return {
        "id": f"{LISTING_ERROR_TYPE}:{failure.group}:{failure.item}",
        "group": label,
        "dataset": label,
        "url": failure.url,
        "type": LISTING_ERROR_TYPE,
        "error": failure.error,
        "error_class": failure.error_class,
    }


def _group_cause(failures: list[DiscoveryFailure], max_causes: int | None) -> str:
    causes = [str(f) for f in failures]
    shown = causes if max_causes is None else causes[:max_causes]
    text = "; ".join(shown)
    rest = len(causes) - len(shown)
    return f"{text}; (+{rest} falha(s))" if rest > 0 else text


def _errors(
    spec: DiscoverySpec, pending: dict[str, list[DiscoveryFailure]]
) -> list[tuple[str, str]]:
    if spec.error_for is not None:
        return [spec.error_for(f) for group in sorted(pending) for f in pending[group]]
    return [
        (f"{ERROR_PREFIX}:{group}", _group_cause(pending[group], spec.max_causes))
        for group in sorted(pending)
    ]


def _sentinel_item(entry: dict[str, Any]) -> CheckPlanItem:
    """Item do plano para a sentinela: sobrevive à reclassificação do plano."""
    return CheckPlanItem(
        dataset=str(entry.get("group") or "datasets"),
        id=str(entry.get("id", "unknown")),
        url=str(entry.get("url", "")),
        partition=None,
        local_path="",
        remote_etag=None,
        remote_last_modified=None,
        remote_size=None,
        local_exists=False,
        action="skip-unavailable",
        reason=LISTING_ERROR_REASON,
        entry=dict(entry),
    )


class _Hook:
    """Os métodos do ``app`` que o gancho troca, com o estado de uma instalação."""

    def __init__(self, app: FetcherApp, spec: DiscoverySpec) -> None:
        self.app = app
        self.spec = spec
        self.report = DiscoveryReport()
        self.list_inner = app.list_datasets
        self.download_inner = app.download_datasets
        self.check_entry_inner = app.check_entry
        self.check_datasets_inner = app.check_datasets

    def _seen(self, group: str) -> tuple[list[dict[str, Any]], dict[str, list[Any]]]:
        """Entradas do grupo e as falhas vistas, por grupo canônico."""
        spec = self.spec
        if spec.listing is not None:
            listed, found = spec.listing(group)
            return list(listed), {group: list(found)}
        assert spec.failures is not None
        entries = list(self.list_inner(group))
        canons = spec.groups(group) if spec.groups is not None else [group]
        return entries, {canon: list(spec.failures(canon)) for canon in canons}

    def list_group(self, group: str) -> list[dict[str, Any]]:
        tolerant = self.app.listing_tolerant
        spec = self.spec
        with (
            spec.tolerate() if tolerant and spec.tolerate else contextlib.nullcontext()
        ):
            entries, seen = self._seen(group)
        for canon, failures in seen.items():
            if not failures:
                self.report.pending.pop(canon, None)
                continue
            for failure in failures:
                logger.error(
                    "%s: descoberta do grupo %s falhou: %s",
                    self.app.name,
                    canon,
                    failure,
                )
            if tolerant and spec.on_check == "tolerate":
                entries = [*entries, *(sentinel(f) for f in failures)]
            else:
                self.report.pending[canon] = failures
        return entries

    def download_datasets(
        self, *args: Any, **kwargs: Any
    ) -> tuple[int, int, list[Any]]:
        pending = self.report.take()
        downloaded, total, errors = self.download_inner(*args, **kwargs)
        found = _errors(self.spec, pending)
        return downloaded, total + len(found), [*errors, *found]

    def check_entry(self, entry: dict[str, Any], output_dir: Path) -> CheckPlanItem:
        if entry.get("type") == LISTING_ERROR_TYPE:
            return _sentinel_item(entry)
        return self.check_entry_inner(entry, output_dir)

    def check_datasets(self, *args: Any, **kwargs: Any) -> Any:
        pending = self.report.take()
        if pending:
            for group in sorted(pending):
                logger.error(
                    "%s: check abortado, descoberta do grupo %s falhou: %s",
                    self.app.name,
                    group,
                    _group_cause(pending[group], None),
                )
            raise typer.Exit(1)
        return self.check_datasets_inner(*args, **kwargs)


def install_discovery(app: FetcherApp, spec: DiscoverySpec) -> DiscoveryReport:
    """Liga o gancho de descoberta em ``app`` (ver o módulo).

    Raises:
        ValueError: Se ``spec`` não declara exatamente um de ``failures`` e
            ``listing``, ou se o gancho já foi ligado neste ``app``.
    """
    if (spec.failures is None) == (spec.listing is None):
        raise ValueError("DiscoverySpec: declare failures ou listing, só um dos dois")
    if app.discovery is not None:
        raise ValueError(f"{app.name}: o gancho de descoberta já está ligado")
    hook = _Hook(app, spec)
    app.list_datasets = hook.list_group
    app.download_datasets = hook.download_datasets  # type: ignore[method-assign]
    app.check_entry = hook.check_entry  # type: ignore[method-assign]
    if spec.on_check == "abort":
        app.check_datasets = hook.check_datasets  # type: ignore[method-assign]
    app.discovery = hook.report
    return hook.report
