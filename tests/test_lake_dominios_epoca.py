"""`lake rotular` com ``dominio-epocas``: a tabela muda com o ano (ou mês) da linha."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from quantilica.cli.cli import app

pl = pytest.importorskip("polars")
pytest.importorskip("duckdb")

runner = CliRunner()


def _tabelas(linhas: list[tuple]) -> pl.DataFrame:
    """(tabela, codigo, rotulo, inicio, fim)."""
    n = len(linhas)
    return pl.DataFrame(
        {
            "tabela": [x[0] for x in linhas],
            "tipo_tabela": ["rotulo"] * n,
            "codigo": [x[1] for x in linhas],
            "rotulo": [x[2] for x in linhas],
            "sequencia": list(range(n)),
            "nivel": [0] * n,
            "ignorado": [False] * n,
            "data_inicio_vigencia": [x[3] for x in linhas],
            "data_fim_vigencia": [x[4] for x in linhas],
            "arquivo_origem": ["t.zip:x.cnv"] * n,
        },
        schema_overrides={
            "data_inicio_vigencia": pl.Date,
            "data_fim_vigencia": pl.Date,
        },
    )


def _gravar(df: pl.DataFrame, destino: Path) -> None:
    destino.parent.mkdir(parents=True, exist_ok=True)
    df.write_parquet(destino)


def _vinculos(linhas: list[dict], destino: Path, epocas: bool) -> None:
    padrao: dict = {
        "nome_na_fonte": "C",
        "dominio_dataset": "dominio-x",
        "tipo_tabela": "rotulo",
        "posicao": None,
        "tamanho": None,
        "principal": True,
    }
    esquema = {
        "dataset": pl.String,
        "coluna": pl.String,
        "nome_na_fonte": pl.String,
        "dominio_dataset": pl.String,
        "dominio_tabela": pl.String,
        "tipo_tabela": pl.String,
        "posicao": pl.Int32,
        "tamanho": pl.Int32,
        "principal": pl.Boolean,
    }
    if epocas:
        esquema |= {"desde": pl.String, "ate": pl.String}
        padrao |= {"desde": None, "ate": None}
    _gravar(
        pl.DataFrame([padrao | x for x in linhas], schema=esquema, orient="row"),
        destino,
    )


def _epoca(dataset: str, tabela: str, desde=None, ate=None, coluna="c") -> dict:
    return {
        "dataset": dataset,
        "coluna": coluna,
        "dominio_tabela": tabela,
        "desde": desde,
        "ate": ate,
    }


@pytest.fixture
def lake(tmp_path: Path) -> Path:
    raiz = tmp_path / "lake"
    base = raiz / "fonte"
    for ano in (1995, 2005, 2010):
        _gravar(
            pl.DataFrame({"c": ["1", None], "d": ["1", "1"]}),
            base / "anual" / f"ano={ano}" / "a.parquet",
        )
    for mes in ("10", "11"):
        _gravar(
            pl.DataFrame({"c": ["1"]}),
            base / "mensal" / "ano=1999" / f"mes={mes}" / "a.parquet",
        )
    _gravar(
        _tabelas(
            [
                ("antiga", "1", "Antiga", date(1990, 1, 1), date(1999, 12, 31)),
                ("nova", "1", "Nova", date(2008, 1, 1), None),
                ("dupla", "1", "Dupla velha", None, date(2007, 12, 31)),
                ("dupla", "1", "Dupla atual", date(2008, 1, 1), None),
                ("fixa", "1", "Fixa", None, None),
            ]
        ),
        base / "dominio-x" / "a.parquet",
    )
    _vinculos(
        [{"dataset": "anual", "coluna": "d", "dominio_tabela": "fixa"}],
        base / "dominio-colunas" / "a.parquet",
        epocas=False,
    )
    _vinculos(
        [
            _epoca("anual", "antiga", ate="1999"),
            _epoca("anual", "nova", desde="2008"),
            _epoca("mensal", "antiga", ate="1999-10"),
            _epoca("mensal", "nova", desde="1999-11"),
        ],
        base / "dominio-epocas" / "a.parquet",
        epocas=True,
    )
    return raiz


def _trocar_epocas(lake: Path, linhas: list[dict]) -> None:
    _vinculos(linhas, lake / "fonte" / "dominio-epocas" / "a.parquet", epocas=True)


def _rotular(lake: Path, dataset: str, *args: str):
    return runner.invoke(
        app, ["lake", "rotular", "fonte", dataset, "--lake", str(lake), *args]
    )


def _rotulado(lake: Path, tmp_path: Path, dataset: str, *args: str) -> pl.DataFrame:
    saida = tmp_path / "out.parquet"
    result = _rotular(lake, dataset, "--tudo", "-o", str(saida), *args)
    assert result.exit_code == 0, result.output
    return pl.read_parquet(saida).sort("ano", *(["mes"] if dataset == "mensal" else []))


def test_tabela_pelo_ano_e_periodo_sem_entrada_fica_sem_rotulo(
    lake: Path, tmp_path: Path
) -> None:
    df = _rotulado(lake, tmp_path, "anual")
    assert df.height == 6
    assert df.filter(pl.col("c") == "1").sort("ano")["c_rotulo"].to_list() == [
        "Antiga",
        None,
        "Nova",
    ]
    assert df.filter(pl.col("c").is_null())["c_rotulo"].to_list() == [None] * 3
    assert df["d_rotulo"].to_list() == ["Fixa"] * 6


def test_competencia_no_conjunto_mensal(lake: Path, tmp_path: Path) -> None:
    df = _rotulado(lake, tmp_path, "mensal")
    assert df["c_rotulo"].to_list() == ["Antiga", "Nova"]


def test_vigencia_da_tabela_e_a_do_fim_do_intervalo(lake: Path, tmp_path: Path) -> None:
    _trocar_epocas(
        lake,
        [
            _epoca("anual", "dupla", ate="2007"),
            _epoca("anual", "dupla", desde="2008"),
        ],
    )
    df = _rotulado(lake, tmp_path, "anual", "-c", "c", "--niveis")
    linhas = df.filter(pl.col("c") == "1").sort("ano")
    assert linhas["c_rotulo"].to_list() == ["Dupla velha", "Dupla velha", "Dupla atual"]
    assert linhas["c_rotulo_n0"].to_list() == linhas["c_rotulo"].to_list()


def test_data_de_referencia_nao_muda_a_epoca_e_avisa(
    lake: Path, tmp_path: Path
) -> None:
    saida = tmp_path / "r.parquet"
    result = _rotular(
        lake,
        "anual",
        "--tudo",
        "-o",
        str(saida),
        "--data-referencia",
        "2020-01-01",
    )
    assert result.exit_code == 0, result.output
    assert "por época" in result.output
    df = pl.read_parquet(saida).filter(pl.col("c") == "1").sort("ano")
    assert df["c_rotulo"].to_list() == ["Antiga", None, "Nova"]


def test_limite_de_mes_em_conjunto_anual_e_erro(lake: Path) -> None:
    _trocar_epocas(lake, [_epoca("anual", "nova", desde="2008-01")])
    result = _rotular(lake, "anual", "-c", "c")
    assert result.exit_code == 1
    assert "mensal" in result.output


@pytest.mark.parametrize(
    ("linhas", "erro"),
    [
        ([_epoca("anual", "nova", desde="08")], "AAAA"),
        ([_epoca("anual", "nova")], "desde"),
        ([_epoca("anual", "nova", desde="2008", coluna="d")], "dominio-colunas"),
        ([_epoca("anual", "nao_ha", desde="2008")], "não existe"),
    ],
)
def test_dominio_epocas_ruim_e_erro(lake: Path, linhas: list, erro: str) -> None:
    _trocar_epocas(lake, linhas)
    result = _rotular(lake, "anual")
    assert result.exit_code == 1
    assert erro in " ".join(result.output.split())


def test_auditoria_confere_as_tabelas_por_epoca(lake: Path, tmp_path: Path) -> None:
    contrato = tmp_path / "anual.columns.toml"
    contrato.write_text(
        '[dataset]\nid = "anual"\n[[coluna]]\nnome = "c"\ntipo = "string"\n'
        'dominios_por_epoca = [{dominio = "dominio-x/antiga", ate = "1999"}, '
        '{dominio = "dominio-x/sumida", desde = "2000"}]\n',
        encoding="utf-8",
    )
    result = runner.invoke(
        app,
        [
            "lake",
            "audit",
            "--lake",
            str(lake),
            "--dominios",
            "--contratos",
            str(contrato),
        ]
        + ["--json"],
    )
    achados = [
        f
        for f in json.loads(result.stdout)["findings"]
        if f["category"] == "dominio_inexistente"
    ]
    assert len(achados) == 1 and "sumida" in achados[0]["message"]
