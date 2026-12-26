"""Testes de `quantilica lake rotular` e de `lake audit --dominios`."""

from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from quantilica.cli.cli import app

pl = pytest.importorskip("polars")
pq = pytest.importorskip("pyarrow.parquet")
pytest.importorskip("duckdb")

runner = CliRunner()

DOMINIO_COLS = [
    "tabela",
    "tipo_tabela",
    "codigo",
    "rotulo",
    "sequencia",
    "nivel",
    "ignorado",
    "data_inicio_vigencia",
    "data_fim_vigencia",
    "arquivo_origem",
]


def _dominio(linhas: list[tuple]) -> pl.DataFrame:
    """(tabela, tipo, codigo, rotulo, inicio, fim)."""
    return pl.DataFrame(
        {
            "tabela": [x[0] for x in linhas],
            "tipo_tabela": [x[1] for x in linhas],
            "codigo": [x[2] for x in linhas],
            "rotulo": [x[3] for x in linhas],
            "sequencia": list(range(len(linhas))),
            "nivel": [0] * len(linhas),
            "ignorado": [False] * len(linhas),
            "data_inicio_vigencia": [x[4] for x in linhas],
            "data_fim_vigencia": [x[5] for x in linhas],
            "arquivo_origem": ["t.zip:x.cnv"] * len(linhas),
        },
        schema_overrides={
            "data_inicio_vigencia": pl.Date,
            "data_fim_vigencia": pl.Date,
        },
    )


def _gravar(df: pl.DataFrame, destino: Path) -> None:
    destino.parent.mkdir(parents=True, exist_ok=True)
    df.write_parquet(destino)


@pytest.fixture
def lake(tmp_path: Path) -> Path:
    """Fonte `fonte` com dados, `dominio-x` e `dominio-colunas`."""
    raiz = tmp_path / "lake"
    base = raiz / "fonte"
    _gravar(
        pl.DataFrame(
            {
                "sexo": ["1", "2", "9", "7", None, "1"],
                # os dígitos 2-3 são o código do município (posição 2, tamanho 2)
                "local": ["X10Z", "X20Z", "X10Z", "X99Z", "X10Z", "X20Z"],
                "idade": [10, 20, 30, 40, 50, 60],
            }
        ),
        base / "sim-do" / "ano=2022" / "a.parquet",
    )
    _gravar(
        pl.DataFrame({"sexo": ["2"], "local": ["X10Z"], "idade": [70]}),
        base / "sim-do" / "ano=2023" / "a.parquet",
    )
    _gravar(
        _dominio(
            [
                ("sexo", "rotulo", "1", "Masculino (antigo)", None, date(2009, 12, 31)),
                ("sexo", "rotulo", "1", "Masculino", date(2010, 1, 1), None),
                ("sexo", "rotulo", "2", "Feminino", None, None),
                ("sexo", "rotulo", "9", "Ignorado", None, None),
                ("municipio", "rotulo", "10", "Alfa", None, None),
                ("municipio", "rotulo", "20", "Beta", None, None),
                ("regiao", "agrupamento", "10", "Norte", None, None),
                ("regiao", "agrupamento", "20", "Sul", None, None),
            ]
        ),
        base / "dominio-x" / "dominio-x.parquet",
    )
    _gravar(
        pl.DataFrame(
            {
                "dataset": ["sim-do"] * 4,
                "coluna": ["sexo", "local", "local", "idade"],
                "nome_na_fonte": ["SEXO", "LOCAL", "LOCAL", "IDADE"],
                "dominio_dataset": ["dominio-x"] * 4,
                "dominio_tabela": ["sexo", "municipio", "regiao", "sexo"],
                "tipo_tabela": ["rotulo", "rotulo", "agrupamento", "rotulo"],
                "posicao": [None, 2, 2, None],
                "tamanho": [None, 2, 2, None],
                "principal": [True, True, False, True],
            },
            schema_overrides={"posicao": pl.Int32, "tamanho": pl.Int32},
        ),
        base / "dominio-colunas" / "dominio-colunas.parquet",
    )
    return raiz


def _rotular(lake: Path, *args: str):
    return runner.invoke(
        app, ["lake", "rotular", "fonte", "sim-do", "--lake", str(lake), *args]
    )


def _ler(destino: Path) -> pl.DataFrame:
    if destino.suffix == ".csv":
        return pl.read_csv(destino, infer_schema_length=0)
    return pl.read_parquet(destino)


def test_rotulagem_simples_e_codigo_sem_rotulo(lake: Path, tmp_path: Path) -> None:
    saida = tmp_path / "out.parquet"
    result = _rotular(lake, "-p", "ano=2022", "-c", "sexo", "-o", str(saida))
    assert result.exit_code == 0, result.output
    df = _ler(saida)
    # o código permanece e o rótulo vem logo ao lado
    assert df.columns.index("sexo_rotulo") == df.columns.index("sexo") + 1
    assert df["sexo"].to_list() == ["1", "2", "9", "7", None, "1"]
    # vigente: só a linha sem data de fim; "7" não tem rótulo; nulo não é contado
    assert df["sexo_rotulo"].to_list() == [
        "Masculino",
        "Feminino",
        "Ignorado",
        None,
        None,
        "Masculino",
    ]
    assert "sexo_rotulo: 1 de 5 códigos sem rótulo" in result.output
    assert "local_rotulo" not in df.columns


def test_vigencia_por_data_de_referencia(lake: Path, tmp_path: Path) -> None:
    saida = tmp_path / "antigo.parquet"
    result = _rotular(
        lake,
        "-p",
        "ano=2022",
        "-c",
        "sexo",
        "--data-referencia",
        "2005-06-01",
        "-o",
        str(saida),
    )
    assert result.exit_code == 0, result.output
    assert _ler(saida)["sexo_rotulo"][0] == "Masculino (antigo)"
    saida2 = tmp_path / "novo.parquet"
    _rotular(
        lake,
        "-p",
        "ano=2022",
        "-c",
        "sexo",
        "--data-referencia",
        "2010-01-01",
        "-o",
        str(saida2),
    )
    assert _ler(saida2)["sexo_rotulo"][0] == "Masculino"


def test_posicao_e_tamanho(lake: Path, tmp_path: Path) -> None:
    saida = tmp_path / "out.parquet"
    result = _rotular(lake, "-p", "ano=2022", "-c", "local", "-o", str(saida))
    assert result.exit_code == 0, result.output
    df = _ler(saida)
    assert df["local_rotulo"].to_list() == [
        "Alfa",
        "Beta",
        "Alfa",
        None,
        "Alfa",
        "Beta",
    ]
    assert "local_rotulo: 1 de 6 códigos sem rótulo" in result.output


def test_agrupamentos_so_com_a_opcao(lake: Path, tmp_path: Path) -> None:
    saida = tmp_path / "out.parquet"
    assert _rotular(lake, "-p", "ano=2022", "-o", str(saida)).exit_code == 0
    assert "local_regiao" not in _ler(saida).columns
    saida2 = tmp_path / "agr.parquet"
    result = _rotular(lake, "-p", "ano=2022", "--agrupamentos", "-o", str(saida2))
    assert result.exit_code == 0, result.output
    df = _ler(saida2)
    assert df["local_regiao"].to_list()[:2] == ["Norte", "Sul"]
    assert "local_rotulo" in df.columns and "sexo_rotulo" in df.columns


def test_opcao_de_colunas_e_coluna_sem_dominio(lake: Path, tmp_path: Path) -> None:
    saida = tmp_path / "out.parquet"
    result = _rotular(lake, "-p", "ano=2022", "-c", "sexo,local", "-o", str(saida))
    assert result.exit_code == 0, result.output
    df = _ler(saida)
    assert {"sexo_rotulo", "local_rotulo"} <= set(df.columns)
    assert "idade_rotulo" not in df.columns  # só as colunas pedidas
    ruim = _rotular(
        lake, "-c", "nao_existe", "-o", str(tmp_path / "x.parquet"), "--tudo"
    )
    assert ruim.exit_code == 1
    assert "nao_existe" in ruim.output


def test_saida_csv_e_particao(lake: Path, tmp_path: Path) -> None:
    saida = tmp_path / "out.csv"
    result = _rotular(lake, "-p", "ano=2023", "-c", "sexo", "-o", str(saida))
    assert result.exit_code == 0, result.output
    with saida.open(encoding="utf-8", newline="") as fh:
        linhas = list(csv.DictReader(fh))
    assert len(linhas) == 1
    assert linhas[0]["sexo"] == "2" and linhas[0]["sexo_rotulo"] == "Feminino"
    assert linhas[0]["ano"] == "2023"


def test_formato_explicito_e_extensao_desconhecida(lake: Path, tmp_path: Path) -> None:
    sem_ext = tmp_path / "saida.dados"
    assert _rotular(lake, "-p", "ano=2023", "-o", str(sem_ext)).exit_code == 2
    assert (
        _rotular(
            lake, "-p", "ano=2023", "--formato", "csv", "-o", str(sem_ext)
        ).exit_code
        == 0
    )
    assert sem_ext.read_text(encoding="utf-8").startswith("sexo,")


def test_nao_materializa_o_dataset_inteiro_sem_querer(
    lake: Path, tmp_path: Path
) -> None:
    saida = tmp_path / "out.parquet"
    recusa = _rotular(lake, "-o", str(saida))
    assert recusa.exit_code == 2
    assert not saida.exists()
    assert _rotular(lake, "--tudo", "-o", str(saida)).exit_code == 0
    assert _ler(saida).height == 7
    assert (
        _rotular(lake, "-n", "2", "-o", str(tmp_path / "dois.parquet")).exit_code == 0
    )
    assert _ler(tmp_path / "dois.parquet").height == 2


def test_tela_tem_limite_padrao(lake: Path) -> None:
    result = _rotular(lake, "-n", "1", "-c", "sexo")
    assert result.exit_code == 0, result.output
    assert "sexo_rotulo" in result.output


def test_saida_dentro_do_lake_e_recusada(lake: Path) -> None:
    result = _rotular(lake, "--tudo", "-o", str(lake / "fonte" / "x.parquet"))
    assert result.exit_code == 1
    assert "dentro do lake" in result.output


def test_dataset_ou_dominio_colunas_ausente(lake: Path, tmp_path: Path) -> None:
    result = runner.invoke(
        app, ["lake", "rotular", "fonte", "nada", "--lake", str(lake)]
    )
    assert result.exit_code == 1
    assert "nada" in result.output
    vazio = tmp_path / "lake2"
    (vazio / "fonte" / "sim-do").mkdir(parents=True)
    pl.DataFrame({"sexo": ["1"]}).write_parquet(
        vazio / "fonte" / "sim-do" / "a.parquet"
    )
    result = runner.invoke(
        app, ["lake", "rotular", "fonte", "sim-do", "--lake", str(vazio)]
    )
    assert result.exit_code == 1
    assert "dominio-colunas" in result.output


def test_data_de_referencia_invalida(lake: Path) -> None:
    assert _rotular(lake, "--data-referencia", "ontem").exit_code == 2


def test_particao_invalida(lake: Path) -> None:
    assert _rotular(lake, "-p", "ano").exit_code == 1
    assert _rotular(lake, "-p", "mes=1").exit_code == 1


def test_help_lista_as_opcoes() -> None:
    result = runner.invoke(app, ["lake", "rotular", "--help"], env={"COLUMNS": "200"})
    for opcao in (
        "--coluna",
        "--agrupamentos",
        "--data-referencia",
        "--particao",
        "--limite",
        "--saida",
        "--tudo",
    ):
        assert opcao in result.output


# --- auditoria --------------------------------------------------------------------

CONTRATO_BOM = """
[dataset]
id = "sim-do"

[[coluna]]
nome = "sexo"
tipo = "string"
dominio = "dominio-x/sexo"

[[coluna]]
nome = "local"
tipo = "string"
dominio = "dominio-x/municipio"
dominio_posicao = 2
dominio_tamanho = 2
dominios_agrupamento = ["dominio-x/regiao"]
"""

CONTRATO_RUIM = (
    CONTRATO_BOM
    + """
[[coluna]]
nome = "idade"
tipo = "int32"
dominio = "dominio-x/tabela_que_nao_existe"

[[coluna]]
nome = "extra"
tipo = "string"
dominio = "dominio-fantasma/qualquer"
"""
)


def _audit(lake: Path, contratos: Path, *extra: str):
    return runner.invoke(
        app,
        [
            "lake",
            "audit",
            "--lake",
            str(lake),
            "--no-readers",
            "--no-integrity",
            "--dominios",
            "--contratos",
            str(contratos),
            *extra,
        ],
    )


def _contrato(tmp_path: Path, texto: str) -> Path:
    pasta = tmp_path / "contratos"
    pasta.mkdir(exist_ok=True)
    (pasta / "sim-do.columns.toml").write_text(texto, encoding="utf-8")
    return pasta


def _achados_dominio(saida: str) -> list[dict]:
    corpo = json.loads(saida)
    return [f for f in corpo["findings"] if f["category"] == "dominio_inexistente"]


def test_auditoria_acusa_dominio_inexistente(lake: Path, tmp_path: Path) -> None:
    pytest.importorskip("quantilica.analytics.lake_audit")
    result = _audit(lake, _contrato(tmp_path, CONTRATO_RUIM), "--json")
    assert result.exit_code == 1, result.output
    corpo = json.loads(result.output)
    achados = _achados_dominio(result.output)
    motivos = " | ".join(a["message"] for a in achados)
    assert len(achados) == 2
    assert "tabela_que_nao_existe" in motivos
    assert "dominio-fantasma" in motivos
    assert corpo["findings_by_category"]["dominio_inexistente"] == 2
    assert corpo["ok"] is False
    assert corpo["checks"]["dominios"] == "reprovado"


def test_auditoria_com_dominios_validos_nao_acusa(lake: Path, tmp_path: Path) -> None:
    pytest.importorskip("quantilica.analytics.lake_audit")
    result = _audit(lake, _contrato(tmp_path, CONTRATO_BOM), "--json")
    assert _achados_dominio(result.output) == []
    assert "conferidos" in json.dumps(json.loads(result.output)["notes"])


def test_auditoria_texto_mostra_o_achado(lake: Path, tmp_path: Path) -> None:
    pytest.importorskip("quantilica.analytics.lake_audit")
    result = _audit(lake, _contrato(tmp_path, CONTRATO_RUIM))
    assert result.exit_code == 1
    assert "dominio_inexistente: 2" in result.output
    assert "REPROVADO" in result.output


def test_dominios_desligado_por_padrao(lake: Path, tmp_path: Path) -> None:
    pytest.importorskip("quantilica.analytics.lake_audit")
    result = runner.invoke(
        app, ["lake", "audit", "--lake", str(lake), "--no-readers", "--json"]
    )
    assert _achados_dominio(result.output) == []
    assert "dominios" not in json.loads(result.output)["checks"]


def test_contratos_sem_dominios_e_erro_de_uso(lake: Path, tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "lake",
            "audit",
            "--lake",
            str(lake),
            "--contratos",
            str(_contrato(tmp_path, CONTRATO_BOM)),
        ],
    )
    assert result.exit_code == 2
