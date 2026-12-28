"""Gancho de descoberta: a falha de listagem que o ``sync`` e o ``check`` contam.

Uma fonte cujo catálogo vem de uma listagem remota (pacotes do CKAN, bucket, FTP,
página) pode falhar sem derrubar o fetcher: o grupo fica sem alguns arquivos e,
sem tratamento, o ``sync`` sai 0 com menos dados. O gancho faz a falha aparecer:

- ``sync``: cada falha vira um erro ``descoberta:<...>`` do resultado; a saída é 3
  (algo baixou) ou 1 (nada baixou). No ``--dry-run`` a saída é 1.
- ``check``: a falha vira um item ``skip-unavailable`` com motivo
  ``listing-error`` do plano (o ``check`` sai 0 e grava o plano dos demais) e o
  ``sync --from-plan`` o conta como erro. Com ``on_check="abort"`` o ``check``
  sai 1 em vez de gravar o plano.

O fetcher só declara como obter as falhas (:class:`DiscoverySpec`) e liga o
gancho em uma linha, em qualquer ponto da construção do app::

    fetcher = FetcherApp(...)
    fetcher.discovery_report(DiscoverySpec(failures=group_failures))

O tratamento mora no host (``FetcherApp``): a listagem de ``sync`` e ``check``, o
``check_datasets`` e o fechamento do ``sync`` consultam a declaração. Nenhum
método do app é trocado, então a ordem das atribuições do fetcher
(``fetcher.check_entry = ...``) não importa. Cada falha gera uma linha ERROR por
comando, escrita pelo host com o logger deste módulo; o ``list`` não consulta o
gancho e não loga.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

import typer
from quantilica.core.logging import get_logger

if TYPE_CHECKING:
    from quantilica.cli.sdk import CheckPlanItem, FetcherApp

__all__ = [
    "ERROR_PREFIX",
    "LISTING_ERROR_TYPE",
    "DiscoveryFailure",
    "DiscoveryReport",
    "DiscoverySpec",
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
        """``<item>: <classe>: <causa>``, sem as partes vazias nem ``": "`` solto."""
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
            ao listar; no ``sync`` e no ``check`` o host o chama no lugar do
            ``list_datasets`` do app.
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

    def validate(self) -> None:
        """Recusa a declaração com ``failures`` e ``listing`` juntos ou nenhum."""
        if (self.failures is None) == (self.listing is None):
            raise ValueError(
                "DiscoverySpec: declare failures ou listing, só um dos dois"
            )


@dataclass
class DiscoveryReport:
    """Falhas vistas na listagem do comando em curso e ainda não reportadas."""

    pending: dict[str, list[DiscoveryFailure]] = field(default_factory=dict)

    def take(self) -> dict[str, list[DiscoveryFailure]]:
        """Devolve as falhas pendentes e zera o estado."""
        pending, self.pending = self.pending, {}
        return pending


def attach(app: FetcherApp, spec: DiscoverySpec) -> DiscoveryReport:
    """Guarda a declaração no ``app`` (``FetcherApp.discovery_report``).

    Raises:
        ValueError: Se ``spec`` é inválida ou o gancho já está ligado.
    """
    spec.validate()
    if app.discovery_spec is not None:
        raise ValueError(f"{app.name}: o gancho de descoberta já está ligado")
    app.discovery_spec = spec
    app.discovery = DiscoveryReport()
    return app.discovery


def reset(app: FetcherApp) -> None:
    """Esquece as falhas de um comando anterior no mesmo processo."""
    if app.discovery is not None:
        app.discovery.pending.clear()


def take_errors(app: FetcherApp) -> list[tuple[str, str]]:
    """Erros do ``sync`` para as falhas pendentes (e as zera)."""
    if app.discovery_spec is None or app.discovery is None:
        return []
    return errors(app.discovery_spec, app.discovery.take())


def is_sentinel(entry: dict[str, Any]) -> bool:
    """A entrada é a sentinela que o ``check`` leva ao plano?"""
    return entry.get("type") == LISTING_ERROR_TYPE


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


def sentinel_item(entry: dict[str, Any]) -> CheckPlanItem:
    """Item do plano para a sentinela: sobrevive à reclassificação do plano."""
    from quantilica.cli.sdk import LISTING_ERROR_REASON, CheckPlanItem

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


def _group_cause(failures: list[DiscoveryFailure], max_causes: int | None) -> str:
    causes = [str(f) for f in failures]
    shown = causes if max_causes is None else causes[:max_causes]
    text = "; ".join(shown)
    rest = len(causes) - len(shown)
    return f"{text}; (+{rest} falha(s))" if rest > 0 else text


def errors(
    spec: DiscoverySpec, pending: dict[str, list[DiscoveryFailure]]
) -> list[tuple[str, str]]:
    """Os erros do ``sync`` para as falhas pendentes (id, mensagem), por grupo."""
    if spec.error_for is not None:
        return [spec.error_for(f) for group in sorted(pending) for f in pending[group]]
    return [
        (f"{ERROR_PREFIX}:{group}", _group_cause(pending[group], spec.max_causes))
        for group in sorted(pending)
    ]


def _seen(
    app: FetcherApp, spec: DiscoverySpec, group: str
) -> tuple[list[dict[str, Any]], dict[str, list[DiscoveryFailure]]]:
    """Entradas do grupo e as falhas vistas, por grupo canônico."""
    if spec.listing is not None:
        listed, found = spec.listing(group)
        return list(listed), {group: list(found)}
    assert spec.failures is not None
    entries = list(app.list_datasets(group))
    canons = spec.groups(group) if spec.groups is not None else [group]
    return entries, {canon: list(spec.failures(canon)) for canon in canons}


def list_group(app: FetcherApp, group: str, *, tolerant: bool) -> list[dict[str, Any]]:
    """Lista o grupo para o ``sync`` ou o ``check`` e registra as falhas.

    Sem o gancho ligado, é só o ``list_datasets`` do app.

    No ``check`` tolerante (``tolerant`` e ``on_check="tolerate"``) cada falha
    entra como sentinela no fim das entradas do grupo; nos demais casos fica
    pendente em ``app.discovery`` até o comando reportá-la. Cada falha gera uma
    linha ERROR.
    """
    spec, report = app.discovery_spec, app.discovery
    if spec is None or report is None:
        return list(app.list_datasets(group))
    scope = spec.tolerate() if tolerant and spec.tolerate else contextlib.nullcontext()
    with scope:
        entries, seen = _seen(app, spec, group)
    for canon, failures in seen.items():
        if not failures:
            report.pending.pop(canon, None)
            continue
        for failure in failures:
            logger.error(
                "%s: descoberta do grupo %s falhou: %s", app.name, canon, failure
            )
        if tolerant and spec.on_check == "tolerate":
            entries = [*entries, *(sentinel(f) for f in failures)]
        else:
            report.pending[canon] = failures
    return entries


def abort_check(app: FetcherApp) -> None:
    """``check`` com ``on_check="abort"``: sai 1 se a listagem teve falha.

    Raises:
        typer.Exit: Com código 1, depois de uma linha ERROR com os grupos.
    """
    spec, report = app.discovery_spec, app.discovery
    if spec is None or report is None or spec.on_check != "abort":
        return
    pending = report.take()
    if pending:
        logger.error(
            "%s: check abortado, descoberta falhou em: %s",
            app.name,
            ", ".join(sorted(pending)),
        )
        raise typer.Exit(1)
