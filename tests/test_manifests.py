"""Tests for the `quantilica manifests` inspection commands."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from quantilica.core.dates import isoformat_utc, utc_now
from quantilica.core.manifests import DownloadManifest, SourceMetadata
from typer.testing import CliRunner

from quantilica.cli.manifests import (
    _CADENCE,
    _NO_DEADLINE,
    _WEEKDAYS,
    _staleness,
    app,
    iter_manifests,
    parse_since,
)

runner = CliRunner()


def write_manifest(
    root: Path,
    data_name: str,
    *,
    subdir: str = "",
    **overrides: object,
) -> Path:
    """Write a manifest next to a (fictitious) data file and return its path."""
    defaults: dict[str, object] = {
        "source_id": "rtn",
        "dataset_id": "rtn",
        "url": "https://example.test/data",
        "fetched_at": isoformat_utc(),
        "sha256": "abc123",
        "size_bytes": 2048,
    }
    defaults.update(overrides)
    manifest = DownloadManifest(**defaults)  # type: ignore[arg-type]
    target_dir = root / subdir if subdir else root
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / f"{data_name}.manifest.json"
    manifest.write_json(path)
    return path


# --- parse_since -----------------------------------------------------------


def test_parse_since_duration():
    before = utc_now() - timedelta(days=7, seconds=2)
    after = utc_now() - timedelta(days=7) + timedelta(seconds=2)
    parsed = parse_since("7d")
    assert before < parsed < after


def test_parse_since_iso_date():
    parsed = parse_since("2026-05-01")
    assert parsed.year == 2026 and parsed.month == 5 and parsed.day == 1


def test_parse_since_invalid():
    import typer

    with pytest.raises(typer.BadParameter):
        parse_since("not-a-date")


# --- iter_manifests ----------------------------------------------------------


def test_iter_manifests_finds_nested(tmp_path: Path):
    write_manifest(tmp_path, "a.xlsx")
    write_manifest(tmp_path, "b.zip", subdir="2020")
    found = list(iter_manifests(tmp_path))
    assert len(found) == 2


def test_iter_manifests_skips_malformed(tmp_path: Path):
    write_manifest(tmp_path, "good.xlsx")
    (tmp_path / "bad.xlsx.manifest.json").write_text("{not json", encoding="utf-8")
    found = list(iter_manifests(tmp_path))
    assert len(found) == 1
    assert found[0][1]["source_id"] == "rtn"


# --- list --------------------------------------------------------------------


def test_list_empty(tmp_path: Path):
    result = runner.invoke(app, ["list", "-r", str(tmp_path)])
    assert result.exit_code == 0
    assert "Nenhum manifesto" in result.stdout


def test_list_shows_manifests(tmp_path: Path):
    write_manifest(tmp_path, "rtn.xlsx", source_id="tesouro")
    result = runner.invoke(app, ["list", "-r", str(tmp_path)])
    assert result.exit_code == 0
    assert "tesouro" in result.stdout
    assert "1 manifesto" in result.stdout


def test_list_filters_by_source(tmp_path: Path):
    write_manifest(tmp_path, "a.xlsx", source_id="tesouro")
    write_manifest(tmp_path, "b.xlsx", source_id="inmet")
    result = runner.invoke(app, ["list", "-r", str(tmp_path), "--source", "inmet"])
    assert result.exit_code == 0
    assert "inmet" in result.stdout
    assert "tesouro" not in result.stdout


def test_list_filters_by_since(tmp_path: Path):
    old = isoformat_utc(utc_now() - timedelta(days=40))
    write_manifest(tmp_path, "old.xlsx", dataset_id="velho", fetched_at=old)
    write_manifest(tmp_path, "new.xlsx", dataset_id="novo")
    result = runner.invoke(app, ["list", "-r", str(tmp_path), "--since", "7d"])
    assert result.exit_code == 0
    assert "novo" in result.stdout
    assert "velho" not in result.stdout


# --- show --------------------------------------------------------------------


def test_show_by_manifest_path(tmp_path: Path):
    path = write_manifest(tmp_path, "rtn.xlsx", sha256="deadbeef")
    result = runner.invoke(app, ["show", str(path)])
    assert result.exit_code == 0
    assert "deadbeef" in result.stdout


def test_show_by_data_file_path(tmp_path: Path):
    write_manifest(tmp_path, "rtn.xlsx", sha256="deadbeef")
    result = runner.invoke(app, ["show", str(tmp_path / "rtn.xlsx")])
    assert result.exit_code == 0
    assert "deadbeef" in result.stdout


def test_show_missing(tmp_path: Path):
    result = runner.invoke(app, ["show", str(tmp_path / "absent.xlsx")])
    assert result.exit_code == 2
    assert "não encontrado" in result.stdout


# --- status ------------------------------------------------------------------


def test_status_groups_datasets(tmp_path: Path):
    write_manifest(tmp_path, "a.xlsx", dataset_id="ds1")
    write_manifest(tmp_path, "b.xlsx", dataset_id="ds1")
    write_manifest(tmp_path, "c.xlsx", dataset_id="ds2")
    result = runner.invoke(app, ["status", "-r", str(tmp_path)])
    assert result.exit_code == 0
    assert "ds1" in result.stdout
    assert "ds2" in result.stdout


def test_status_flags_stale_by_cadence(tmp_path: Path):
    old = isoformat_utc(utc_now() - timedelta(days=10))
    write_manifest(
        tmp_path,
        "daily.xlsx",
        dataset_id="diario",
        fetched_at=old,
        metadata={"expected_cadence": "daily"},
    )
    result = runner.invoke(app, ["status", "-r", str(tmp_path)])
    assert result.exit_code == 0
    assert "atrasado" in result.stdout


def test_status_flags_stale_by_source_meta_cadence(tmp_path: Path):
    old = isoformat_utc(utc_now() - timedelta(days=10))
    write_manifest(
        tmp_path,
        "daily.xlsx",
        dataset_id="diario",
        fetched_at=old,
        source_meta=SourceMetadata(expected_cadence="daily"),
    )
    result = runner.invoke(app, ["status", "-r", str(tmp_path)])
    assert result.exit_code == 0
    assert "atrasado" in result.stdout


# --- cadências: weekdays e irregular ----------------------------------------


def _verdict(cadence: str | None, collected: datetime, seen: datetime) -> str:
    data = {"metadata": {"expected_cadence": cadence}} if cadence else {}
    return _staleness([(collected, data)], collected, seen - collected)


# 2026-12-04 é sexta-feira.
FRIDAY = datetime(2026, 12, 4, 20, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("seen", "late"),
    [
        (datetime(2026, 12, 5, 12, 0, tzinfo=UTC), False),  # sábado
        (datetime(2026, 12, 6, 23, 59, tzinfo=UTC), False),  # domingo
        (datetime(2026, 12, 7, 9, 0, tzinfo=UTC), False),  # segunda
        (datetime(2026, 12, 8, 9, 0, tzinfo=UTC), True),  # terça: faltou segunda
        (datetime(2026, 12, 14, 9, 0, tzinfo=UTC), True),
    ],
)
def test_weekdays_age_is_counted_in_business_days(seen: datetime, late: bool):
    verdict = _verdict("weekdays", FRIDAY, seen)
    assert ("atrasado" in verdict) is late
    assert ("em dia" in verdict) is not late


def test_weekdays_collected_on_a_weekend_is_not_late_on_monday():
    saturday = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
    assert "em dia" in _verdict(
        "weekdays", saturday, datetime(2026, 12, 7, 9, tzinfo=UTC)
    )


def test_daily_still_counts_calendar_days():
    # A mesma sexta vista no domingo à noite já passa de 1,5 dia corrido.
    assert "atrasado" in _verdict(
        "daily", FRIDAY, datetime(2026, 12, 6, 23, tzinfo=UTC)
    )


def test_irregular_is_never_late_and_shows_the_absent_cadence_marker():
    ancient = datetime(2020, 1, 1, tzinfo=UTC)
    now = datetime(2026, 12, 8, tzinfo=UTC)
    assert _verdict("irregular", ancient, now) == _verdict(None, ancient, now)
    assert "atrasado" not in _verdict("irregular", ancient, now)


def test_status_cli_weekdays_and_irregular(tmp_path: Path):
    old = isoformat_utc(utc_now() - timedelta(days=60))
    write_manifest(
        tmp_path,
        "a.xlsx",
        dataset_id="uteis",
        fetched_at=old,
        metadata={"expected_cadence": "weekdays"},
    )
    write_manifest(
        tmp_path,
        "b.xlsx",
        dataset_id="avulso",
        fetched_at=old,
        metadata={"expected_cadence": "irregular"},
    )
    result = runner.invoke(app, ["status", "-r", str(tmp_path)])
    assert result.exit_code == 0
    lines = {ln for ln in result.stdout.splitlines() if "uteis" in ln or "avulso" in ln}
    assert any("uteis" in ln and "atrasado" in ln for ln in lines)
    assert any("avulso" in ln and "atrasado" not in ln for ln in lines)


def test_every_registry_cadence_is_known_here():
    registry = pytest.importorskip("quantilica.core.registry")
    cadencias = getattr(registry, "CADENCIAS", None)
    if cadencias is None:
        pytest.skip("quantilica-core instalado sem CADENCIAS")
    known = set(_CADENCE) | _NO_DEADLINE | {_WEEKDAYS}
    assert set(cadencias) <= known, set(cadencias) - known


def test_known_cadences_literal_list():
    known = set(_CADENCE) | _NO_DEADLINE | {_WEEKDAYS}
    assert known == {
        "daily",
        "weekdays",
        "weekly",
        "monthly",
        "quarterly",
        "yearly",
        "irregular",
    }
