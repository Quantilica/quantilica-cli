"""Planos do ``sync --dry-run`` e do ``check``."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.table import Table

from quantilica.cli._sdk.entry import LISTING_ERROR_REASON, _parse_head_date
from quantilica.cli.ui import get_console


@dataclass(frozen=True)
class SyncPlanItem:
    """A single dataset file planned for synchronization.

    Args:
        dataset: Canonical dataset (group) identifier.
        partition: Human-readable partition label (e.g. ``2023-05``), or None.
        filename: The stamped file name for the entry.
        url: Remote URL for the resource.
        target: Local destination path.
        dataset_name: Optional human-readable dataset name.
    """

    dataset: str
    partition: str | None
    filename: str
    url: str
    target: Path
    dataset_name: str = ""


@dataclass(frozen=True)
class SyncPlan:
    """Preview plan for a synchronization run (``--dry-run``).

    Args:
        items: Planned :class:`SyncPlanItem` entries.
        skipped: Number of entries ignored (outside of coverage).
    """

    items: list[SyncPlanItem] = field(default_factory=list)
    skipped: int = 0

    def render_table(self, console: Console | None = None) -> None:
        """Render the plan as a Rich table with a summary footer.

        Args:
            console: Optional Rich Console to print to (defaults to the shared
                console from :mod:`quantilica.cli.ui`).
        """
        con = console or get_console()
        table = Table(
            "Dataset",
            "Partição",
            "Arquivo",
            "URL",
            title="Arquivos a baixar (dry-run)",
        )
        for item in self.items:
            table.add_row(
                item.dataset,
                item.partition or "—",
                item.filename,
                item.url,
            )
        con.print(table)
        con.print(
            f"Total: {len(self.items)} arquivos planejados. "
            f"{self.skipped} ignorados fora de cobertura."
        )


def _short_remote(item: CheckPlanItem) -> str:
    """Compact remote description for table display (narrow terminals)."""
    date = _parse_head_date(item.remote_last_modified)
    remote = date.isoformat() if date else (item.remote_last_modified or "—")
    if item.remote_size:
        remote += f" ({item.remote_size} B)"
    return remote


@dataclass(frozen=True)
class CheckPlanItem:
    """Freshness verdict for a single dataset entry (no download performed).

    Args:
        dataset: Canonical dataset (group) identifier.
        id: Dataset entry identifier.
        url: Remote URL that was checked.
        partition: Human-readable partition label, or None.
        local_path: Local destination path the entry maps to: o que o ``sync``
            gravaria (``path_builder`` com a data do servidor, quando a sonda a
            traz). É por esse caminho que o planejador de ingestão acha o
            histórico da entrada; não é a versão local que já existe (ver
            ``current_local_path``).
        remote_etag: Remote ETag header, or None.
        remote_last_modified: Remote Last-Modified header, or None.
        remote_size: Remote Content-Length, or None.
        local_exists: Whether the artifact already exists locally — this
            covers either the raw file itself or its ephemeral ``.manifest.json``
            sidecar marker (file deleted for retention, sidecar still fresh).
        action: ``"download"``, ``"skip-up-to-date"`` or ``"skip-unavailable"``
            (todas as URLs da entrada responderam 404 no HEAD).
        reason: Machine-readable reason for the action.
        entry: Original dataset entry (allows ``sync --from-plan`` round-trip).
        remote_last_modified_source: Origin of ``remote_last_modified``:
            ``"header"`` only when the generic probe read it from the server's
            ``Last-Modified``. ``None`` (default, also in plans written by older
            versions and by overridden ``check_entry``) means unknown: the date
            is then not recorded as a header date in the sidecar.
        policy: ``freshness_policy`` declarada pelo app que produziu o veredito
            (``"head_or_manifest"``, ``"head_fallback_get"`` ou ``"remote_only"``),
            ou ``None`` sem política declarada. Só informativo.
        current_local_path: Versão local vigente achada pelo nome sem o carimbo
            ``@data``, quando existe e o ``check`` a procurou (hoje, nos vereditos
            do ``HEAD_FALLBACK_GET`` por Range ou sem validadores). Só
            informativo: nenhum consumidor decide por ele.
    """

    dataset: str
    id: str
    url: str
    partition: str | None
    local_path: str
    remote_etag: str | None
    remote_last_modified: str | None
    remote_size: int | None
    local_exists: bool
    action: str
    reason: str
    entry: dict[str, Any]
    remote_last_modified_source: str | None = None
    policy: str | None = None
    current_local_path: str | None = None


@dataclass(frozen=True)
class CheckPlan:
    """Freshness plan for a verification run (``check`` command).

    Args:
        fetcher: Name of the fetcher that produced the plan.
        output_dir: Output directory the plan was computed against.
        generated_at: ISO-8601 UTC timestamp of plan generation.
        items: Per-entry verdicts.
        expected_empty: ``True`` quando o catálogo veio vazio e todos os grupos
            pedidos estão em ``expected_empty_groups`` do plugin (vazio por
            desenho): o ``sync --from-plan`` aceita esse plano sem itens.
    """

    fetcher: str
    output_dir: str
    generated_at: str
    items: list[CheckPlanItem] = field(default_factory=list)
    expected_empty: bool = False

    def render_table(self, console: Console | None = None) -> None:
        """Render the plan as a Rich table with a summary footer."""
        con = console or get_console()
        table = Table(
            "Dataset",
            "ID",
            "Ação",
            "Motivo",
            "Remoto",
            title="Verificação remoto × local (check)",
        )
        for item in self.items:
            table.add_row(
                item.dataset,
                item.id,
                item.action,
                item.reason,
                _short_remote(item),
            )
        con.print(table)
        con.print(self.summary_line())

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON-serializable representation of the plan."""
        extra: dict[str, Any] = {"expected_empty": True} if self.expected_empty else {}
        return {
            "fetcher": self.fetcher,
            "output_dir": self.output_dir,
            "generated_at": self.generated_at,
            **extra,
            "items": [
                {
                    "dataset": it.dataset,
                    "id": it.id,
                    "url": it.url,
                    "partition": it.partition,
                    "local_path": it.local_path,
                    "remote_etag": it.remote_etag,
                    "remote_last_modified": it.remote_last_modified,
                    "remote_size": it.remote_size,
                    "local_exists": it.local_exists,
                    "action": it.action,
                    "reason": it.reason,
                    "entry": it.entry,
                    **(
                        {"remote_last_modified_source": it.remote_last_modified_source}
                        if it.remote_last_modified_source
                        else {}
                    ),
                    **({"policy": it.policy} if it.policy else {}),
                    **(
                        {"current_local_path": it.current_local_path}
                        if it.current_local_path
                        else {}
                    ),
                }
                for it in self.items
            ],
        }

    def summary_line(self) -> str:
        """Return a one-line summary with the total and per-action counts."""
        counts: dict[str, int] = {}
        for item in self.items:
            counts[item.action] = counts.get(item.action, 0) + 1
        summary = ", ".join(f"{v} {k}" for k, v in sorted(counts.items()))
        return f"[bold]{len(self.items)}[/bold] verificado(s): {summary}."

    def to_json(self) -> str:
        """Serialize the plan to a JSON string (for ``sync --from-plan``)."""
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=2)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CheckPlan:
        """Rebuild a plan from :meth:`to_dict` output.

        Raises:
            ValueError: If the payload is not a valid check plan.
        """
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise ValueError("not a check plan: missing 'items' list")
        items = []
        for raw in data["items"]:
            if not isinstance(raw, dict):
                raise ValueError("not a check plan: invalid item")
            try:
                entry = raw["entry"]
                action = raw["action"]
                eid = raw["id"]
            except KeyError as exc:
                raise ValueError(f"not a check plan: item missing {exc}") from exc
            if not isinstance(entry, dict) or action not in (
                "download",
                "skip-up-to-date",
                "skip-unavailable",
            ):
                raise ValueError("not a check plan: invalid item")
            items.append(
                CheckPlanItem(
                    dataset=str(raw.get("dataset", "")),
                    id=str(eid),
                    url=str(raw.get("url", "")),
                    partition=raw.get("partition"),
                    local_path=str(raw.get("local_path", "")),
                    remote_etag=raw.get("remote_etag"),
                    remote_last_modified=raw.get("remote_last_modified"),
                    remote_size=raw.get("remote_size"),
                    local_exists=bool(raw.get("local_exists", False)),
                    action=action,
                    reason=str(raw.get("reason", "")),
                    entry=entry,
                    remote_last_modified_source=(
                        str(raw["remote_last_modified_source"])
                        if raw.get("remote_last_modified_source")
                        else None
                    ),
                    policy=str(raw["policy"]) if raw.get("policy") else None,
                    current_local_path=(
                        str(raw["current_local_path"])
                        if raw.get("current_local_path")
                        else None
                    ),
                )
            )
        return cls(
            fetcher=str(data.get("fetcher", "")),
            output_dir=str(data.get("output_dir", "")),
            generated_at=str(data.get("generated_at", "")),
            items=items,
            expected_empty=bool(data.get("expected_empty", False)),
        )

    @classmethod
    def from_json(cls, payload: str) -> CheckPlan:
        """Parse a plan serialized with :meth:`to_json`.

        Raises:
            ValueError: If the payload is not valid JSON or not a plan.
        """
        try:
            data = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise ValueError(f"not a check plan: invalid JSON ({exc})") from exc
        return cls.from_dict(data)


def plan_listing_errors(plan: CheckPlan) -> list[tuple[str, str]]:
    """Falhas de descoberta do plano, como pares ``(id, mensagem)`` de erro do sync.

    Um item ``skip-unavailable`` com motivo ``listing-error`` é a falha de
    listagem que o ``check`` registrou; a mensagem é ``<error_class>: <error>``
    (ou só o ``error``) da entrada. Sem texto na entrada, cita a URL do item.
    """
    found: list[tuple[str, str]] = []
    for item in plan.items:
        if item.action != "skip-unavailable" or item.reason != LISTING_ERROR_REASON:
            continue
        error_class = item.entry.get("error_class")
        message = str(item.entry.get("error") or f"listagem de {item.url}")
        found.append(
            (
                item.id or item.dataset,
                f"{error_class}: {message}" if error_class else message,
            )
        )
    return found
