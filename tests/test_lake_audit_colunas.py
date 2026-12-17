"""Testes das opções de colunas de `quantilica lake audit` (--colunas, cast-nulls)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from quantilica.cli.cli import app

pytest.importorskip("quantilica.analytics.lake_audit")
pl = pytest.importorskip("polars")
pq = pytest.importorskip("pyarrow.parquet")

from quantilica.analytics.lake import LakeWriter  # noqa: E402
from quantilica.core.lake import DatasetDescriptor  # noqa: E402

runner = CliRunner()


@pytest.fixture
def corpus(tmp_path: Path):
    core_lake = pytest.importorskip("quantilica.core.lake")
    if not hasattr(core_lake, "materialize_view"):
        pytest.skip("quantilica-core sem materialize_view")
    from tests.lake_fixtures import build_corpus

    return build_corpus(tmp_path)


def _motor_com_colunas() -> None:
    import inspect

    from quantilica.analytics.lake_audit import lake_audit

    if "checks_de_colunas" not in inspect.signature(lake_audit).parameters:
        pytest.skip("quantilica-analytics sem as checagens de colunas")


@pytest.fixture
def lake_float(tmp_path: Path) -> Path:
    """Lake com `valor` float64: só o achado informativo (sem versão de esquema)."""
    _motor_com_colunas()
    raiz = tmp_path / "lake"
    writer = LakeWriter(
        raiz / "alfa" / "vendas",
        DatasetDescriptor(
            source_id="alfa",
            dataset_id="vendas",
            alias="vendas",
            partition_keys=["ano"],
            partition_types={"ano": "varchar"},
        ),
    )
    origem = tmp_path / "vendas_2025@20261021.csv"
    origem.write_text("valor\n1.5\n", encoding="utf-8")
    writer.write_polars(
        pl.DataFrame({"valor": [1.5, 2.5, 3.5]}), origem, partitions={"ano": "2025"}
    )
    return raiz


def _renomear_valor(lake: Path) -> None:
    """Regrava o Parquet com `valor` -> `Valor Total`, mantendo o rodapé."""
    arquivo = next(lake.rglob("*.parquet"))
    rodape = pq.read_schema(arquivo).metadata
    tabela = pq.read_table(arquivo)
    tabela = tabela.rename_columns(
        ["Valor Total" if n == "valor" else n for n in tabela.column_names]
    )
    pq.write_table(tabela.replace_schema_metadata(rodape), arquivo)


def _audit(lake: Path, *extra: str):
    return runner.invoke(
        app, ["lake", "audit", "--lake", str(lake), "--no-readers", *extra]
    )


def test_colunas_desligado_por_padrao(corpus) -> None:
    _motor_com_colunas()
    result = _audit(corpus.lake)
    assert result.exit_code == 0, result.output
    assert "tipo_proibido" not in result.output


def test_colunas_mostra_as_categorias_e_reprova(corpus) -> None:
    _motor_com_colunas()
    result = _audit(corpus.lake, "--colunas")
    assert result.exit_code == 1
    assert "tipo_proibido" in result.output  # `valor` é int64: o nome pede decimal
    assert "schema_version_ausente" in result.output


def test_schema_version_ausente_e_so_informativo(lake_float: Path) -> None:
    result = _audit(lake_float, "--colunas")
    assert result.exit_code == 0, result.output
    assert "APROVADO" in result.output
    assert "schema_version_ausente" in result.output


def test_json_traz_as_categorias_de_colunas(corpus) -> None:
    _motor_com_colunas()
    result = _audit(corpus.lake, "--colunas", "--json")
    assert result.exit_code == 1
    corpo = json.loads(result.output)
    assert "tipo_proibido" in corpo["findings_by_category"]


def test_nome_fora_do_padrao_reprova(lake_float: Path) -> None:
    _renomear_valor(lake_float)
    result = _audit(lake_float, "--colunas")
    assert result.exit_code == 1
    assert "nome_coluna" in result.output


def test_sem_colunas_a_auditoria_ignora_o_nome(lake_float: Path) -> None:
    _renomear_valor(lake_float)
    result = _audit(lake_float, "--no-colunas")
    assert result.exit_code == 0, result.output
    assert "nome_coluna" not in result.output


def test_opcoes_de_colunas_chegam_ao_motor(
    corpus, monkeypatch: pytest.MonkeyPatch
) -> None:
    _motor_com_colunas()
    motor = sys.modules["quantilica.analytics.lake_audit"]
    vistos: dict = {}
    real = motor.lake_audit

    def espiao(lake_dir, **kwargs):
        vistos.update(kwargs)
        return real(lake_dir, **kwargs)

    monkeypatch.setattr(motor, "lake_audit", espiao)
    _audit(corpus.lake)
    assert vistos["checks_de_colunas"] is False
    assert vistos["cast_nulls_max_frac"] == 0.001
    _audit(corpus.lake, "--colunas", "--cast-nulls-max-frac", "0.05")
    assert vistos["checks_de_colunas"] is True
    assert vistos["cast_nulls_max_frac"] == 0.05


def test_motor_antigo_sem_colunas_pede_atualizacao(
    corpus, monkeypatch: pytest.MonkeyPatch
) -> None:
    motor = sys.modules["quantilica.analytics.lake_audit"]
    real = motor.lake_audit

    def antigo(
        lake_dir,
        *,
        input_dir=None,
        ledger=None,
        sources=None,
        readers=True,
        integrity=True,
        known_exceptions=(),
        rehash=False,
        workers=None,
    ):
        return real(
            lake_dir,
            input_dir=input_dir,
            ledger=ledger,
            sources=sources,
            readers=readers,
            integrity=integrity,
            known_exceptions=known_exceptions,
            rehash=rehash,
            workers=workers,
        )

    monkeypatch.setattr(motor, "lake_audit", antigo)
    ok = _audit(corpus.lake)
    assert ok.exit_code == 0, ok.output
    pedido = _audit(corpus.lake, "--colunas")
    assert pedido.exit_code != 0


def test_cast_nulls_fora_do_intervalo_e_erro_de_uso(corpus) -> None:
    assert _audit(corpus.lake, "--cast-nulls-max-frac", "2").exit_code == 2


def test_help_lista_as_opcoes_novas() -> None:
    result = runner.invoke(app, ["lake", "audit", "--help"], env={"COLUMNS": "200"})
    assert "--colunas" in result.output
    assert "--no-colunas" in result.output
    assert "--cast-nulls-max-frac" in result.output
