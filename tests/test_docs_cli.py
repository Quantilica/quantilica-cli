"""Testes dos comandos `quantilica docs` (check, schema, update)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

pytest.importorskip("yaml")
pytest.importorskip("pyarrow")
pl = pytest.importorskip("polars")
pytest.importorskip("quantilica.core.docs")

from quantilica.cli.cli import app  # noqa: E402

runner = CliRunner()

SECTIONS = [
    "Resumo",
    "Ficha técnica",
    "Origem e coleta",
    "Conteúdo",
    "Variáveis",
    "No lake",
    "Cuidados de uso",
    "Exemplos",
    "Referências",
]

HEADER = """\
---
dataset:
  id: vendas
  fonte: alfa
  titulo: Vendas
  resumo: Vendas mensais.
  orgao: Órgão X
  pagina_oficial: https://example.org
  licenca: CC-BY 4.0
  periodicidade: mensal
  cobertura: {inicio: 2020-01, fim: em-curso}
  unidade: uma venda
  granularidade: {espacial: Brasil, temporal: mês}
  formato_bruto: CSV
  lake: {estado: convertido, particoes: [ano], chave: [id_venda], colunas: 2}
  unidades_de_medida: {valor: R$}
  dados_pessoais: nenhum
  eras: []
  revisado_em: 2026-11-07
  versao_fetcher: 1.0.0
---
"""

VARS = (
    "| Coluna no lake | Na fonte | Tipo | Descrição | Unidade / códigos | Período |\n"
    "|---|---|---|---|---|---|\n"
    "| `id_venda` | ID | int | id | | |\n"
    "| `valor` | VLR | double | valor | R$ | |\n"
)


def page_text(skip: str | None = None) -> str:
    text = HEADER + "\n# Vendas\n\n"
    for title in SECTIONS:
        if title == skip:
            continue
        text += f"## {title}\n\n"
        if title == "Ficha técnica":
            text += "<!-- gerado:ficha -->\n\n"
        if title == "Variáveis":
            text += VARS + "\n"
    return text


def make_repo(root: Path, *, skip: str | None = None, entry_point: bool = True) -> Path:
    datasets = root / "docs" / "datasets"
    datasets.mkdir(parents=True)
    (root / "docs" / "README.md").write_text("# Alfa\n", encoding="utf-8")
    (datasets / "vendas.md").write_text(page_text(skip), encoding="utf-8")
    schema = {
        "fonte": "alfa",
        "dataset": "vendas",
        "gerado_em": "2026-11-07T00:00:00+00:00",
        "particoes": ["ano"],
        "colunas": [
            {"nome": "id_venda", "tipos": ["int64"]},
            {"nome": "valor", "tipos": ["double"]},
        ],
        "arquivos": 1,
    }
    (datasets / "vendas.schema.json").write_text(json.dumps(schema), encoding="utf-8")
    if entry_point:
        (root / "pyproject.toml").write_text(
            '[project]\nname = "alfa-fetcher"\n'
            '[project.entry-points."quantilica.lake"]\nalfa = "alfa.lake:converter"\n',
            encoding="utf-8",
        )
    return root


def no_converter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("quantilica.core.lake.load_lake_converter", lambda _s: None)


def test_docs_help_lists_commands() -> None:
    result = runner.invoke(app, ["docs", "--help"])
    assert result.exit_code == 0
    for name in ("check", "schema", "update", "variaveis"):
        assert name in result.output


def test_check_ok_from_files(tmp_path: Path, monkeypatch) -> None:
    no_converter(monkeypatch)
    repo = make_repo(tmp_path)
    result = runner.invoke(app, ["docs", "check", str(repo)])
    assert result.exit_code == 0, result.output
    assert "1 dataset(s) de alfa" in result.output


def test_check_reports_problems_and_exits_1(tmp_path: Path, monkeypatch) -> None:
    no_converter(monkeypatch)
    repo = make_repo(tmp_path, skip="Exemplos")
    result = runner.invoke(app, ["docs", "check", str(repo)])
    assert result.exit_code == 1
    assert "seções ausentes: Exemplos" in result.output


def test_check_uses_installed_converter_datasets(tmp_path: Path, monkeypatch) -> None:
    converter = SimpleNamespace(source_id="alfa", datasets=lambda: ["vendas", "extra"])
    monkeypatch.setattr(
        "quantilica.core.lake.load_lake_converter", lambda _s: converter
    )
    repo = make_repo(tmp_path)
    result = runner.invoke(app, ["docs", "check", str(repo)])
    assert result.exit_code == 1
    assert "dataset declarado sem página" in result.output


def test_check_source_from_pages_and_option(tmp_path: Path, monkeypatch) -> None:
    no_converter(monkeypatch)
    repo = make_repo(tmp_path, entry_point=False)
    assert runner.invoke(app, ["docs", "check", str(repo)]).exit_code == 0
    wrong = runner.invoke(app, ["docs", "check", str(repo), "--source", "beta"])
    assert wrong.exit_code == 1
    assert "fonte 'alfa' diferente" in wrong.output


def test_check_without_docs_dir(tmp_path: Path) -> None:
    result = runner.invoke(app, ["docs", "check", str(tmp_path)])
    assert result.exit_code == 1


def test_update_rewrites_ficha_and_is_idempotent(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    page = repo / "docs" / "datasets" / "vendas.md"
    first = runner.invoke(app, ["docs", "update", str(repo)])
    assert first.exit_code == 0, first.output
    assert "atualizada" in first.output
    assert "| Dataset | `alfa/vendas` |" in page.read_text(encoding="utf-8")
    second = runner.invoke(app, ["docs", "update", str(repo)])
    assert second.exit_code == 0
    assert "sem mudança" in second.output


def test_update_fails_on_invalid_page(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    (repo / "docs" / "datasets" / "vendas.md").write_text("sem cabeçalho", "utf-8")
    result = runner.invoke(app, ["docs", "update", str(repo)])
    assert result.exit_code == 1


def make_lake(root: Path) -> Path:
    for mes in (1, 2):
        folder = root / "alfa" / "vendas" / "ano=2024" / f"mes={mes}"
        folder.mkdir(parents=True)
        pl.DataFrame({"id_venda": [1], "valor": [1.5]}).write_parquet(
            folder / "p.parquet"
        )
    (root / "alfa" / "vendas" / "_dataset.json").write_text("{}", encoding="utf-8")
    return root


def test_schema_writes_files(tmp_path: Path) -> None:
    lake = make_lake(tmp_path / "lake")
    out = tmp_path / "out"
    result = runner.invoke(
        app, ["docs", "schema", "alfa", "--lake", str(lake), "--out", str(out)]
    )
    assert result.exit_code == 0, result.output
    data = json.loads((out / "vendas.schema.json").read_text(encoding="utf-8"))
    assert data["particoes"] == ["ano", "mes"]
    assert data["arquivos"] == 2
    assert {c["nome"] for c in data["colunas"]} == {"id_venda", "valor"}
    again = runner.invoke(
        app, ["docs", "schema", "alfa", "--lake", str(lake), "--out", str(out)]
    )
    assert "sem mudança" in again.output


def test_schema_dataset_filter_and_errors(tmp_path: Path) -> None:
    lake = make_lake(tmp_path / "lake")
    out = tmp_path / "out"
    bad = runner.invoke(
        app,
        ["docs", "schema", "alfa", "--lake", str(lake), "--out", str(out),
         "--dataset", "nada"],
    )  # fmt: skip
    assert bad.exit_code == 1
    missing = runner.invoke(
        app, ["docs", "schema", "zeta", "--lake", str(lake), "--out", str(out)]
    )
    assert missing.exit_code == 1


# --- docs variaveis ------------------------------------------------------------

CONTRATO = """\
[dataset]
id = "vendas"
contract_version = 2

[[coluna]]
nome = "id_venda"
nome_na_fonte = ["ID"]
tipo = "int64"
descricao = "Identificador da venda."

[[coluna]]
nome = "valor"
nome_na_fonte = ["VLR", "vlr"]
tipo = "float64"
descricao = "Valor vendido."
unidade = "R$"
"""


def make_repo_com_contrato(root: Path, contrato: str = CONTRATO) -> Path:
    repo = make_repo(root)
    pasta = repo / "src" / "alfa_fetcher" / "contratos"
    pasta.mkdir(parents=True)
    (pasta / "vendas.columns.toml").write_text(contrato, encoding="utf-8")
    return repo


def test_variaveis_regenera_a_tabela_e_e_idempotente(tmp_path: Path) -> None:
    repo = make_repo_com_contrato(tmp_path)
    page = repo / "docs" / "datasets" / "vendas.md"
    antes = page.read_text(encoding="utf-8")
    result = runner.invoke(app, ["docs", "variaveis", str(repo)])
    assert result.exit_code == 0, result.output
    assert "vendas: tabela Variáveis atualizada" in result.output
    depois = page.read_text(encoding="utf-8")
    assert "| `id_venda` | `ID` | inteiro | Identificador da venda. | — | — |" in depois
    assert "| `valor` | `VLR` / `vlr` | número | Valor vendido. | R$ | — |" in depois
    assert "| `id_venda` | ID | int | id | | |" not in depois
    # o resto da página não muda
    assert depois.replace(depois.split("## Variáveis")[1].split("##")[0], "") == (
        antes.replace(antes.split("## Variáveis")[1].split("##")[0], "")
    )
    again = runner.invoke(app, ["docs", "variaveis", str(repo)])
    assert again.exit_code == 0
    assert "sem mudança" in again.output
    assert page.read_text(encoding="utf-8") == depois


def test_variaveis_usa_o_periodo_do_esquema(tmp_path: Path) -> None:
    repo = make_repo_com_contrato(tmp_path)
    schema_path = repo / "docs" / "datasets" / "vendas.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    schema["colunas"][1].update(periodo_inicio="2021-01", periodo_fim="2026-08")
    schema_path.write_text(json.dumps(schema), encoding="utf-8")
    runner.invoke(app, ["docs", "variaveis", str(repo)])
    texto = (repo / "docs" / "datasets" / "vendas.md").read_text(encoding="utf-8")
    assert "| R$ | 2021-01 a 2026-08 |" in texto


def test_variaveis_check_nao_grava_e_sai_com_1(tmp_path: Path) -> None:
    repo = make_repo_com_contrato(tmp_path)
    page = repo / "docs" / "datasets" / "vendas.md"
    antes = page.read_text(encoding="utf-8")
    result = runner.invoke(app, ["docs", "variaveis", str(repo), "--check"])
    assert result.exit_code == 1
    assert "difere do contrato" in result.output
    assert page.read_text(encoding="utf-8") == antes
    assert runner.invoke(app, ["docs", "variaveis", str(repo)]).exit_code == 0
    ok = runner.invoke(app, ["docs", "variaveis", str(repo), "--check"])
    assert ok.exit_code == 0, ok.output
    assert "em dia" in ok.output


def test_variaveis_dataset_inexistente_e_sem_contratos(tmp_path: Path) -> None:
    repo = make_repo_com_contrato(tmp_path)
    ruim = runner.invoke(app, ["docs", "variaveis", str(repo), "--dataset", "x"])
    assert ruim.exit_code == 1
    assert "sem contrato de colunas para: x" in ruim.output
    certo = runner.invoke(app, ["docs", "variaveis", str(repo), "--dataset", "vendas"])
    assert certo.exit_code == 0

    sem = make_repo(tmp_path / "outro")
    nada = runner.invoke(app, ["docs", "variaveis", str(sem)])
    assert nada.exit_code == 0
    assert "Nenhum contrato" in nada.output


def test_variaveis_erros_de_pagina_e_esquema(tmp_path: Path) -> None:
    repo = make_repo_com_contrato(tmp_path)
    page = repo / "docs" / "datasets" / "vendas.md"
    original = page.read_text(encoding="utf-8")

    page.write_text(original.replace("## Variáveis", "## Outra"), encoding="utf-8")
    sem_secao = runner.invoke(app, ["docs", "variaveis", str(repo)])
    assert sem_secao.exit_code == 1
    assert "Variáveis" in sem_secao.output

    page.write_text(original, encoding="utf-8")
    schema = repo / "docs" / "datasets" / "vendas.schema.json"
    schema.rename(schema.with_name("x.json"))
    sem_esquema = runner.invoke(app, ["docs", "variaveis", str(repo)])
    assert sem_esquema.exit_code == 1
    assert "vendas.schema.json não existe" in sem_esquema.output
    assert page.read_text(encoding="utf-8") == original


def test_variaveis_contrato_invalido(tmp_path: Path) -> None:
    repo = make_repo_com_contrato(tmp_path, "[dataset\n")
    result = runner.invoke(app, ["docs", "variaveis", str(repo)])
    assert result.exit_code == 1
    assert "contrato de colunas inválido" in result.output


def test_check_confere_o_contrato(tmp_path: Path, monkeypatch) -> None:
    no_converter(monkeypatch)
    repo = make_repo_com_contrato(tmp_path)
    # Tabela escrita à mão ('int', 'double'): com contrato, o Tipo vira erro.
    ruim = runner.invoke(app, ["docs", "check", str(repo)])
    assert ruim.exit_code == 1
    assert "Tipo 'int' não confere" in ruim.output
    assert runner.invoke(app, ["docs", "variaveis", str(repo)]).exit_code == 0
    bom = runner.invoke(app, ["docs", "check", str(repo)])
    assert bom.exit_code == 0, bom.output
    assert "1 com contrato de colunas" in bom.output


def test_check_sem_contrato_segue_igual(tmp_path: Path, monkeypatch) -> None:
    no_converter(monkeypatch)
    repo = make_repo(tmp_path)
    result = runner.invoke(app, ["docs", "check", str(repo)])
    assert result.exit_code == 0, result.output
    assert "contrato" not in result.output


def test_variaveis_legenda_opt_in_idempotente_e_preserva_a_intro(
    tmp_path: Path,
) -> None:
    repo = make_repo_com_contrato(tmp_path)
    page = repo / "docs" / "datasets" / "vendas.md"
    sem = runner.invoke(app, ["docs", "variaveis", str(repo)])
    assert sem.exit_code == 0, sem.output
    sem_legenda = page.read_text(encoding="utf-8")
    assert "gerado:legenda-variaveis" not in sem_legenda
    com = runner.invoke(app, ["docs", "variaveis", str(repo), "--legenda"])
    assert com.exit_code == 0, com.output
    assert "atualizada" in com.output
    texto = page.read_text(encoding="utf-8")
    assert texto.count("<!-- gerado:legenda-variaveis -->") == 1
    assert "**Tipo**" in texto and "**Nulos**" in texto
    assert "Unidade / códigos" in texto.split("gerado:legenda-variaveis")[1]
    # a tabela e o resto da página ficam iguais; só o bloco entrou
    sem_bloco = re.sub(
        r"<!-- gerado:legenda-variaveis -->.*?<!-- /gerado:legenda-variaveis -->",
        "",
        texto,
        flags=re.DOTALL,
    )
    assert sem_bloco.split() == sem_legenda.split()
    again = runner.invoke(app, ["docs", "variaveis", str(repo), "--legenda"])
    assert "sem mudança" in again.output
    assert page.read_text(encoding="utf-8") == texto
    # sem --legenda o bloco existente não é tocado e --check segue em dia
    plain = runner.invoke(app, ["docs", "variaveis", str(repo), "--check"])
    assert plain.exit_code == 0, plain.output
    assert page.read_text(encoding="utf-8") == texto
    # --legenda --check acusa a página sem legenda
    page.write_text(sem_legenda, encoding="utf-8")
    ck = runner.invoke(app, ["docs", "variaveis", str(repo), "--legenda", "--check"])
    assert ck.exit_code == 1
    assert page.read_text(encoding="utf-8") == sem_legenda
