"""Testes de `quantilica lake rotular` e de `lake audit --dominios`."""

from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from quantilica.cli import lake as lake_cli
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
    """(tabela, tipo, codigo, rotulo, inicio, fim[, nivel])."""
    return pl.DataFrame(
        {
            "tabela": [x[0] for x in linhas],
            "tipo_tabela": [x[1] for x in linhas],
            "codigo": [x[2] for x in linhas],
            "rotulo": [x[3] for x in linhas],
            "sequencia": list(range(len(linhas))),
            "nivel": [x[6] if len(x) > 6 else 0 for x in linhas],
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
                "causa": ["A00", "B00", "A00", "A00", "Z99", "A00"],
                "cod": ["A000", "B000", "A000", "C000", "A000", "B000"],
                "dt": ["2005-06-01", "2020-01-01", None, "2020-01-01"]
                + ["2005-06-01"] * 2,
            }
        ),
        base / "sim-do" / "ano=2022" / "a.parquet",
    )
    _gravar(
        pl.DataFrame(
            {
                "sexo": ["2"],
                "local": ["X10Z"],
                "idade": [70],
                "causa": ["B00"],
                "cod": ["A000"],
                "dt": ["2020-01-01"],
            }
        ),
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
                # hierárquica: uma linha por nível (0 = mais amplo), tipo agrupamento
                ("cid", "agrupamento", "A00", "Cap I", None, None, 0),
                ("cid", "agrupamento", "A00", "Cólera", None, None, 1),
                ("cid", "agrupamento", "B00", "Cap II", None, None, 0),
                ("cid", "agrupamento", "B00", "Herpes", None, None, 1),
                (
                    "cid",
                    "agrupamento",
                    "B00",
                    "Herpes (antigo)",
                    None,
                    date(2000, 1, 1),
                    1,
                ),
                # códigos de 3 posições; o valor da coluna tem 4
                ("grupo", "rotulo", "A00", "Grupo A", None, None),
                ("grupo", "rotulo", "B00", "Grupo B", None, None),
            ]
        ),
        base / "dominio-x" / "dominio-x.parquet",
    )
    _gravar(
        pl.DataFrame(
            {
                "dataset": ["sim-do"] * 6,
                "coluna": ["sexo", "local", "local", "idade", "causa", "cod"],
                "nome_na_fonte": ["SEXO", "LOCAL", "LOCAL", "IDADE", "CAUSA", "COD"],
                "dominio_dataset": ["dominio-x"] * 6,
                "dominio_tabela": [
                    "sexo",
                    "municipio",
                    "regiao",
                    "sexo",
                    "cid",
                    "grupo",
                ],
                # tipo REAL da tabela de destino: a do CID é agrupamento e principal
                "tipo_tabela": [
                    "rotulo",
                    "rotulo",
                    "agrupamento",
                    "rotulo",
                    "agrupamento",
                    "rotulo",
                ],
                "posicao": [None, 2, 2, None, None, 1],
                "tamanho": [None, 2, 2, None, None, None],
                "principal": [True, True, False, True, True, True],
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


@pytest.mark.parametrize(
    "particao", [["ano=2022,2023"], ["ano=2022", "ano=2023"], [" ano=2022, 2023 "]]
)
def test_particao_com_varios_valores(
    lake: Path, tmp_path: Path, particao: list[str]
) -> None:
    saida = tmp_path / "out.csv"
    opcoes = [x for p in particao for x in ("-p", p)]
    result = _rotular(lake, *opcoes, "-c", "sexo", "-o", str(saida))
    assert result.exit_code == 0, result.output
    with saida.open(encoding="utf-8", newline="") as fh:
        assert {linha["ano"] for linha in csv.DictReader(fh)} == {"2022", "2023"}


def test_particao_com_chaves_diferentes_no_mesmo_item() -> None:
    assert lake_cli._split_particoes(["ano=2006,mes=06"]) == ["ano=2006", "mes=06"]
    assert lake_cli._split_particoes(["ano=2006,2007,mes=06"]) == [
        "ano=2006,2007",
        "mes=06",
    ]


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


# --- domínio principal do tipo agrupamento, níveis, esquema, tamanho, data da linha --


def test_principal_do_tipo_agrupamento_e_rotulado(lake: Path, tmp_path: Path) -> None:
    saida = tmp_path / "out.parquet"
    result = _rotular(lake, "-p", "ano=2022", "-c", "causa", "-o", str(saida))
    assert result.exit_code == 0, result.output
    df = _ler(saida)
    # nível mais específico; "Z99" não existe na tabela
    assert df["causa_rotulo"].to_list() == [
        "Cólera",
        "Herpes",
        "Cólera",
        "Cólera",
        None,
        "Cólera",
    ]
    assert "causa_rotulo: 1 de 6" in result.output


def test_tabela_hierarquica_nao_duplica_linhas(lake: Path, tmp_path: Path) -> None:
    saida = tmp_path / "out.parquet"
    result = _rotular(lake, "--tudo", "--niveis", "-c", "causa", "-o", str(saida))
    assert result.exit_code == 0, result.output
    df = _ler(saida)
    assert df.height == 7  # igual à entrada (6 + 1), apesar dos 2 níveis
    # a junção não garante a ordem das linhas: confere por código
    niveis = df.select("causa", "causa_rotulo_n0", "causa_rotulo_n1").unique()
    assert sorted(niveis.rows()) == [
        ("A00", "Cap I", "Cólera"),
        ("B00", "Cap II", "Herpes"),
        ("Z99", None, None),
    ]
    colunas = df.columns
    assert colunas[colunas.index("causa_rotulo") + 1] == "causa_rotulo_n0"
    sem = _rotular(lake, "--tudo", "-c", "causa", "-o", str(tmp_path / "s.parquet"))
    assert _ler(tmp_path / "s.parquet").height == 7
    assert "causa_rotulo_n0" not in _ler(tmp_path / "s.parquet").columns, sem.output


def test_posicao_sem_tamanho_usa_o_maior_codigo(lake: Path, tmp_path: Path) -> None:
    saida = tmp_path / "out.parquet"
    result = _rotular(lake, "-p", "ano=2022", "-c", "cod", "-o", str(saida))
    assert result.exit_code == 0, result.output
    # "A000" -> "A00" (3 = comprimento máximo do código de `grupo`), não "A000"
    assert _ler(saida)["cod_rotulo"].to_list() == [
        "Grupo A",
        "Grupo B",
        "Grupo A",
        None,
        "Grupo A",
        "Grupo B",
    ]


def test_data_da_linha_escolhe_a_vigencia_de_cada_linha(
    lake: Path, tmp_path: Path
) -> None:
    saida = tmp_path / "out.parquet"
    result = _rotular(
        lake, "-p", "ano=2022", "-c", "sexo", "--data-da-linha", "dt", "-o", str(saida)
    )
    assert result.exit_code == 0, result.output
    df = _ler(saida)
    # linha 0: 2005 -> antigo; linha 5 (sexo 1, 2005) -> antigo; data nula -> vigente
    assert df["sexo_rotulo"][0] == "Masculino (antigo)"
    assert df["sexo_rotulo"][5] == "Masculino (antigo)"
    assert df["sexo_rotulo"][1] == "Feminino"
    saida2 = tmp_path / "n.parquet"
    result = _rotular(
        lake,
        "-p",
        "ano=2022",
        "-c",
        "causa",
        "--niveis",
        "--data-da-linha",
        "dt",
        "-o",
        str(saida2),
    )
    assert result.exit_code == 0, result.output
    assert _ler(saida2).height == 6
    assert _rotular(lake, "--data-da-linha", "x", "-c", "sexo").exit_code == 1
    conflito = _rotular(
        lake, "--data-da-linha", "dt", "--data-referencia", "2005-01-01", "-c", "sexo"
    )
    assert conflito.exit_code == 1


def _com_vinculo_extra(lake: Path, *, dataset: str, tabela: str) -> None:
    """Dataset `sim-x` (dados) com a coluna `estranha` ligada a `dataset/tabela`."""
    base = lake / "fonte"
    arquivo = base / "dominio-colunas" / "dominio-colunas.parquet"
    novo = pl.DataFrame(
        {
            "dataset": ["sim-x"],
            "coluna": ["estranha"],
            "nome_na_fonte": ["ESTRANHA"],
            "dominio_dataset": [dataset],
            "dominio_tabela": [tabela],
            "tipo_tabela": [None],
            "posicao": [None],
            "tamanho": [None],
            "principal": [True],
        },
        schema_overrides={
            "tipo_tabela": pl.String,
            "posicao": pl.Int32,
            "tamanho": pl.Int32,
        },
    )
    pl.concat([pl.read_parquet(arquivo), novo]).write_parquet(arquivo)
    _gravar(pl.DataFrame({"estranha": ["1"]}), base / "sim-x" / "a.parquet")


def _rotular_x(lake: Path):
    return runner.invoke(
        app, ["lake", "rotular", "fonte", "sim-x", "--lake", str(lake)]
    )


def test_alvo_fora_do_esquema_de_dominio_e_erro_de_uso(lake: Path) -> None:
    # `sim-do` é um dataset de dados: tem a coluna `sexo`, mas não o esquema
    _com_vinculo_extra(lake, dataset="sim-do", tabela="sexo")
    result = _rotular_x(lake)
    assert result.exit_code == 1
    assert "BinderException" not in result.output
    saida = " ".join(result.output.split())
    assert "estranha" in saida and "sim-do" in saida
    assert "rotulo" in saida and "faltam" in saida


def test_alvo_inexistente_ou_de_outra_fonte(lake: Path) -> None:
    _com_vinculo_extra(lake, dataset="dominio-outra-fonte", tabela="sexo")
    result = _rotular_x(lake)
    assert result.exit_code == 1
    saida = " ".join(result.output.split())
    assert "dominio-outra-fonte" in saida and "não existe" in saida


def test_tabela_ausente_no_dominio_e_erro(lake: Path) -> None:
    _com_vinculo_extra(lake, dataset="dominio-x", tabela="nao_ha")
    result = _rotular_x(lake)
    assert result.exit_code == 1
    assert "nao_ha" in result.output


def test_auditoria_acusa_dataset_fora_do_esquema_de_dominio(
    lake: Path, tmp_path: Path
) -> None:
    pytest.importorskip("quantilica.analytics.lake_audit")
    # `sim-do` tem a coluna `sexo`, mas não é um dataset de domínio
    texto = (
        CONTRATO_BOM
        + """
[[coluna]]
nome = "causa"
tipo = "string"
dominio = "sim-do/sexo"
"""
    )
    result = _audit(lake, _contrato(tmp_path, texto), "--json")
    achados = _achados_dominio(result.output)
    assert len(achados) == 1
    assert "esquema de domínio" in achados[0]["message"]
    assert "tipo_tabela" in achados[0]["message"] or "rotulo" in achados[0]["message"]


def _com_dominio(lake: Path, linhas: list[tuple], coluna: str, tabela: str) -> None:
    """Acrescenta linhas a ``dominio-x`` e liga ``coluna`` a ``tabela``."""
    alvo = lake / "fonte" / "dominio-x" / "dominio-x.parquet"
    pl.concat([pl.read_parquet(alvo), _dominio(linhas)]).write_parquet(alvo)
    alvo = lake / "fonte" / "dominio-colunas" / "dominio-colunas.parquet"
    df = pl.read_parquet(alvo)
    nova = df.head(1).with_columns(
        pl.lit(coluna).alias("coluna"), pl.lit(tabela).alias("dominio_tabela")
    )
    pl.concat([df.filter(pl.col("coluna") != coluna), nova]).write_parquet(alvo)


def test_tabela_encerrada_usa_a_ultima_vigencia_com_aviso(
    lake: Path, tmp_path: Path
) -> None:
    fins = date(2005, 12, 31), date(2010, 12, 31)
    _com_dominio(
        lake,
        [
            ("sx", "rotulo", "1", "Masc (primeira)", None, fins[0]),
            ("sx", "rotulo", "1", "Masc (última)", date(2006, 1, 1), fins[1]),
        ],
        "sexo",
        "sx",
    )
    destino = tmp_path / "s.parquet"
    r = _rotular(lake, "-c", "sexo", "--tudo", "-o", str(destino))
    assert r.exit_code == 0, r.output
    df = _ler(destino).filter(pl.col("sexo") == "1")
    assert set(df["sexo_rotulo"]) == {"Masc (última)"}
    assert "2010-12-31" in " ".join(r.output.split())
    # com a data da linha, a data nula também usa a última; as outras, a sua
    r = _rotular(
        lake, "-c", "sexo", "--data-da-linha", "dt", "--tudo", "-o", str(destino)
    )
    assert r.exit_code == 0, r.output
    df = _ler(destino).filter((pl.col("sexo") == "1") & (pl.col("dt") == "2005-06-01"))
    assert set(df["sexo_rotulo"]) == {"Masc (primeira)"}


def test_coluna_de_data_casa_com_codigo_de_periodo(lake: Path, tmp_path: Path) -> None:
    for arq in (lake / "fonte" / "sim-do").rglob("*.parquet"):
        df = pl.read_parquet(arq)
        df.with_columns(pl.col("dt").str.to_date()).write_parquet(arq)
    _com_dominio(
        lake,
        [("per", "rotulo", "200506", "Jun/2005", None, None)],
        "dt",
        "per",
    )
    destino = tmp_path / "s.parquet"
    r = _rotular(lake, "-c", "dt", "--tudo", "-o", str(destino))
    assert r.exit_code == 0, r.output
    df = _ler(destino)
    assert set(df.filter(pl.col("dt") == date(2005, 6, 1))["dt_rotulo"]) == {"Jun/2005"}
    assert df.filter(pl.col("dt") == date(2020, 1, 1))["dt_rotulo"].null_count() > 0
