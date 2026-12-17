"""Testes de `quantilica lake propor-contrato` (rascunho de contrato de colunas)."""

from __future__ import annotations

import json
import os
from datetime import date, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from quantilica.cli.cli import app

pa = pytest.importorskip("pyarrow")
pq = pytest.importorskip("pyarrow.parquet")
pytest.importorskip("quantilica.analytics.lake_nomes")
schema = pytest.importorskip("quantilica.analytics.schema")

from quantilica.cli import lake_contrato  # noqa: E402

runner = CliRunner()

N = 40  # linhas por arquivo sintético


def _cada(valores: list[str], n: int = N) -> list[str]:
    """Repete ``valores`` em ciclo até ``n`` linhas."""
    return [valores[i % len(valores)] for i in range(n)]


def _tabela_texto() -> pa.Table:
    """Um lake de texto, como o das fontes antigas (quase tudo string)."""
    return pa.table(
        {
            "Data Emissão": _cada(["31/12/2024", "01/02/2025", "15/03/2025"]),
            "Data_ISO": _cada(["2024-12-31", "2025-02-01"]),
            "ATIVO": _cada(["S", "N", "S"]),
            "CNPJ": _cada(["00000000000191", "33000167000101"]),
            "Setor": _cada(["001", "002", "010"]),
            "ja_conforme": _cada(["a", "b"]),
            "Código do Item": _cada(["10", "20", "30"]),
            "Quantidade": _cada(["10", "25", "3", "1200"]),
            "Valor Total": _cada(["1.234,56", "10,50", "99,00"]),
            "Preço Médio": _cada(["1,5", "2,25", "3,125"]),
            "Nota": _cada(["1.5", "2.25", "3"]),
            "Idade": _cada(["10", "-", "20", "30"] + ["40"] * 36),
            "Descrição do Item": _cada(["Arroz", "Feijão", "Açúcar"]),
            "UF": _cada(["SP", "RJ", "MG"]),
            "SIGLA_UF": _cada(["SP", "RJ", "MG"]),
            "Competência": _cada(["202401", "202402", "202403"]),
            "Mês/Ano": _cada(["01/2024", "02/2024"]),
            "Vazia": [None] * N,
        }
    )


def _tabela_tipada() -> pa.Table:
    return pa.table(
        {
            "ano": pa.array(list(range(2000, 2000 + N)), pa.int64()),
            "latitude": pa.array([-23.5 + i / 100 for i in range(N)], pa.float64()),
            "dt_ref": pa.array([date(2024, 1, 1 + i % 28) for i in range(N)]),
            "instante": pa.array([datetime(2024, 1, 1, i % 24) for i in range(N)]),
            "ok": pa.array([i % 2 == 0 for i in range(N)]),
            "co_cidade": pa.array([3550308 + i for i in range(N)], pa.int64()),
        }
    )


@pytest.fixture
def lake(tmp_path: Path) -> Path:
    raiz = tmp_path / "lake"
    antigo = raiz / "fonte-x" / "texto" / "ano=2025" / "p.parquet"
    novo = raiz / "fonte-x" / "texto" / "ano=2026" / "p.parquet"
    for caminho in (antigo, novo):
        caminho.parent.mkdir(parents=True)
        pq.write_table(_tabela_texto(), caminho)
    os.utime(antigo, (1_700_000_000, 1_700_000_000))  # o de 2026 é o mais recente
    (raiz / "fonte-x" / "texto" / "_dataset.json").write_text(
        json.dumps({"dataset_id": "texto", "partition_keys": ["ano"]}),
        encoding="utf-8",
    )
    tipado = raiz / "fonte-x" / "tipado" / "tipado.parquet"
    tipado.parent.mkdir(parents=True)
    pq.write_table(_tabela_tipada(), tipado)
    return raiz


def _arvore(raiz: Path) -> list[tuple[str, int, int]]:
    """Caminho, tamanho e mtime de tudo sob ``raiz`` (para provar que não mudou)."""
    return sorted(
        (str(p.relative_to(raiz)), p.stat().st_size, p.stat().st_mtime_ns)
        for p in raiz.rglob("*")
    )


def _propor(lake: Path, dataset: str = "texto", **kw):
    return lake_contrato.propor_dataset(lake, "fonte-x", dataset, **kw)


def _por_nome(proposta) -> dict:
    return {c.nome: c for c in proposta.colunas}


def _por_atual(proposta) -> dict:
    return {c.nome_atual: c for c in proposta.colunas}


# --- o rascunho --------------------------------------------------------------------


def test_nomes_com_acento_e_maiuscula_viram_snake_case(lake: Path) -> None:
    p = _propor(lake)
    atual = _por_atual(p)
    assert atual["Data Emissão"].nome == "data_emissao"
    assert atual["Descrição do Item"].nome == "descricao_do_item"
    assert atual["Descrição do Item"].nome_na_fonte == ["Descrição do Item"]
    assert atual["Descrição do Item"].tipo == "string"


def test_glossario_so_com_casamento_exato(lake: Path) -> None:
    atual = _por_atual(_propor(lake))
    assert atual["CNPJ"].nome == "cnpj"
    assert atual["CNPJ"].tipo == "string"
    assert atual["Competência"].nome == "competencia"
    assert "glossário" in " ".join(atual["Competência"].motivos)
    # sem prefixo traduzido: só o sinal de que o nome precisa de revisão
    assert atual["Código do Item"].nome == "codigo_do_item"


def test_datas_dmy_e_ymd(lake: Path) -> None:
    atual = _por_atual(_propor(lake))
    assert (atual["Data Emissão"].tipo, atual["Data Emissão"].formato) == (
        "date",
        "dmy",
    )
    assert (atual["Data_ISO"].tipo, atual["Data_ISO"].formato) == ("date", "ymd")


def test_competencia_aaaamm_so_com_nome_que_sugere(lake: Path) -> None:
    atual = _por_atual(_propor(lake))
    assert (atual["Competência"].tipo, atual["Competência"].formato) == (
        "date",
        "aaaamm",
    )
    # mesmos dígitos sem pista no nome: não vira data
    inf, _ = lake_contrato.inferir_texto(["202401", "202402"], "valor_x", "valor_x")
    assert inf.tipo == "int64" or inf.tipo == "string"  # nunca date
    assert inf.tipo != "date"


def test_mes_ano_sem_parser_fica_texto_com_aviso(lake: Path) -> None:
    c = _por_atual(_propor(lake))["Mês/Ano"]
    assert c.tipo == "string"
    assert any("MM/AAAA" in r for r in c.revisar)


def test_bool_sn(lake: Path) -> None:
    c = _por_atual(_propor(lake))["ATIVO"]
    assert c.nome == "ativo"
    assert (c.tipo, c.verdadeiro, c.falso) == ("bool", ["S"], ["N"])


def test_codigo_com_zero_a_esquerda_fica_string(lake: Path) -> None:
    atual = _por_atual(_propor(lake))
    assert atual["Setor"].tipo == "string"  # zeros à esquerda, sem pista no nome
    # nome de código: nunca inteiro nem bool, mesmo com dígitos "limpos"
    assert atual["Código do Item"].tipo == "string"


def test_zero_a_esquerda_sem_nome_de_codigo_pede_revisao(lake: Path) -> None:
    c = _por_atual(_propor(lake))["Setor"]
    assert c.tipo == "string"
    assert any("zero à esquerda" in r for r in c.revisar)


def test_inteiro_puro(lake: Path) -> None:
    c = _por_atual(_propor(lake))["Quantidade"]
    assert c.tipo == "int32"


def test_decimal_com_virgula(lake: Path) -> None:
    atual = _por_atual(_propor(lake))
    valor = atual["Valor Total"]
    assert valor.nome == "valor_total"
    assert valor.tipo == "decimal(18,2)"  # nome de valor com 2 casas fixas
    assert valor.separador_decimal == ","
    assert valor.unidade == "R$"
    assert any("decimal" in r for r in valor.revisar)
    preco = atual["Preço Médio"]
    assert (preco.tipo, preco.separador_decimal) == ("float64", ",")
    assert preco.revisar  # a vírgula sempre pede conferência


def test_decimal_com_ponto(lake: Path) -> None:
    c = _por_atual(_propor(lake))["Nota"]
    assert (c.tipo, c.separador_decimal) == ("float64", ".")


def test_sentinela_declarada_e_marcada_para_revisao(lake: Path) -> None:
    c = _por_atual(_propor(lake))["Idade"]
    assert c.tipo == "int32"
    assert c.sentinelas == ["-"]
    assert any("sentinelas" in r for r in c.revisar)


def test_sentinela_em_coluna_de_texto_nao_vira_nulo() -> None:
    inf, sentinelas = lake_contrato.inferir_texto(
        ["a", "b", "-", "c"] * 10, "Obs", "obs"
    )
    assert inf.tipo == "string"
    assert sentinelas == []
    assert any("suspeito" in r for r in inf.revisar)


def test_sentinela_rara_nao_conta() -> None:
    valores = ["10"] * 5000 + ["-"]  # 0,02% da amostra: abaixo do piso de 0,1%
    inf, sentinelas = lake_contrato.inferir_texto(valores, "Idade", "idade")
    assert sentinelas == []
    assert inf.tipo == "int32"  # o resto passa no tipo; o "-" cabe na tolerância
    assert any("não são inteiros" in r for r in inf.revisar)


def test_legenda_de_sigilo_mantem_flag_como_texto() -> None:
    inf, sentinelas = lake_contrato.inferir_texto(["S", "N", "x"] * 20, "f", "f")
    assert inf.tipo == "string"
    assert sentinelas == []


def test_coluna_vazia_na_amostra(lake: Path) -> None:
    c = _por_atual(_propor(lake))["Vazia"]
    assert c.tipo == "string"
    assert c.revisar


def test_nome_duplicado_e_desambiguado(lake: Path) -> None:
    atual = _por_atual(_propor(lake))
    nomes = {atual["UF"].nome, atual["SIGLA_UF"].nome}
    assert nomes == {"sigla_uf", "sigla_uf_2"}
    segundo = next(
        c for c in (atual["UF"], atual["SIGLA_UF"]) if c.nome == "sigla_uf_2"
    )
    assert any("desambiguado" in r for r in segundo.revisar)


def test_colunas_ja_tipadas_sao_preservadas(lake: Path) -> None:
    p = _propor(lake, "tipado")
    atual = _por_atual(p)
    assert atual["ano"].tipo == "int32"  # int64 no lake, intervalo pequeno
    assert atual["latitude"].tipo == "float64"
    assert (atual["dt_ref"].tipo, atual["dt_ref"].formato) == ("date", "ymd")
    assert atual["instante"].tipo == "timestamp"
    assert atual["ok"].tipo == "bool"
    # código gravado como inteiro volta a ser texto, com aviso
    assert atual["co_cidade"].tipo == "string"
    assert any("código" in r for r in atual["co_cidade"].revisar)
    assert p.pct_tipadas == pytest.approx(100 * 5 / 6)


def test_particao_fica_fora_do_contrato(lake: Path) -> None:
    p = _propor(lake)
    assert "ano" not in _por_nome(p)
    assert "colunas de partição" in p.toml


def test_amostra_do_arquivo_mais_recente_e_so_ele(lake: Path) -> None:
    p = _propor(lake)
    assert p.arquivo is not None
    assert "ano=2026" in str(p.arquivo)


def test_rascunho_passa_no_check_definition(lake: Path) -> None:
    for dataset in ("texto", "tipado"):
        p = _propor(lake, dataset)
        contrato = schema.DataContract.from_toml(p.toml)
        contrato.check_definition()
        assert contrato.version == 2
        assert [f.name for f in contrato.fields] == [c.nome for c in p.colunas]
    assert p.toml.startswith("# RASCUNHO GERADO")


def test_toml_traz_motivo_na_linha_anterior(lake: Path) -> None:
    linhas = _propor(lake).toml.splitlines()
    for i, linha in enumerate(linhas):
        if linha == "[[coluna]]":
            assert linhas[i - 1].startswith("# ")


def test_renomeacoes_so_as_que_mudam(lake: Path) -> None:
    p = _propor(lake)
    por_de = {r["de"]: r["para"] for r in p.renomeacoes}
    assert por_de["Data Emissão"] == "data_emissao"
    assert por_de["CNPJ"] == "cnpj"
    assert "ja_conforme" not in por_de  # já conforme
    assert por_de["Quantidade"] == "quantidade"  # só a caixa muda
    corpo = json.loads(p.renomeacoes_json)
    assert corpo["dataset_id"] == "texto"
    assert corpo["fonte"] == "fonte-x"
    assert corpo["renomeacoes"] == p.renomeacoes


def test_arquivo_grande_so_le_o_rodape(lake: Path) -> None:
    p = _propor(lake, maior_mb=0)  # nenhum row group cabe em 0 MB
    assert p.avisos
    assert "só o rodapé" in p.avisos[0]
    assert _por_atual(p)["Data Emissão"].tipo == "string"  # sem amostra: texto
    schema.DataContract.from_toml(p.toml).check_definition()


def test_amostra_limita_as_linhas(lake: Path) -> None:
    p = _propor(lake, n=10)
    assert p.linhas_amostradas == 10
    assert p.linhas_total == N


def test_amostra_toma_o_primeiro_e_o_ultimo_row_group(tmp_path: Path) -> None:
    arquivo = tmp_path / "grupos.parquet"
    valores = [f"{i + 1:02d}/01/2024" for i in range(10)] + ["texto"] * 10
    pq.write_table(pa.table({"d": valores}), arquivo, row_group_size=10)
    a = lake_contrato.ler_amostra(arquivo, n=8)
    assert a.textos["d"] == valores[:4] + valores[10:14]


def test_coluna_so_em_arquivo_antigo_e_amostrada_dele(tmp_path: Path) -> None:
    pasta = tmp_path / "lake" / "f" / "d"
    pasta.mkdir(parents=True)
    velho, novo = pasta / "a.parquet", pasta / "b.parquet"
    pq.write_table(pa.table({"x": ["1", "2"], "DT_ANTIGA": ["01/01/2020"] * 2}), velho)
    pq.write_table(pa.table({"x": ["3", "4"]}), novo)
    os.utime(velho, (1_600_000_000, 1_600_000_000))
    p = lake_contrato.propor_dataset(tmp_path / "lake", "f", "d")
    c = _por_atual(p)["DT_ANTIGA"]
    assert c.tipo == "date"
    assert any("só em arquivos antigos" in r for r in c.revisar)


def test_tipo_varia_entre_arquivos(tmp_path: Path) -> None:
    pasta = tmp_path / "lake" / "f" / "d"
    pasta.mkdir(parents=True)
    pq.write_table(pa.table({"x": ["1", "2"]}), pasta / "a.parquet")
    pq.write_table(pa.table({"x": pa.array([1, 2], pa.int64())}), pasta / "b.parquet")
    os.utime(pasta / "a.parquet", (1_600_000_000, 1_600_000_000))
    c = _por_atual(lake_contrato.propor_dataset(tmp_path / "lake", "f", "d"))["x"]
    assert any("varia entre arquivos" in r for r in c.revisar)


def test_nome_reservado_do_motor_fica_fora(tmp_path: Path) -> None:
    pasta = tmp_path / "lake" / "f" / "d"
    pasta.mkdir(parents=True)
    pq.write_table(
        pa.table({"x": ["1", "2"], "_origem": ["a", "b"]}), pasta / "a.parquet"
    )
    p = lake_contrato.propor_dataset(tmp_path / "lake", "f", "d")
    assert [c.nome_atual for c in p.colunas] == ["x"]
    assert "_origem" in p.toml  # só no cabeçalho, como coluna reservada
    assert 'nome = "_origem"' not in p.toml and 'nome = "origem"' not in p.toml


@pytest.mark.parametrize(
    ("valores", "nome", "tipo"),
    [
        (["0", "1", "1", "0"], "flag", "bool"),
        (["Sim", "Não", "Sim"], "pago", "bool"),
        (["true", "false"], "ativo", "bool"),
        (["S", "N", "X"], "x", "string"),  # domínio com outra letra
        (["0", "1", "1", "0"], "quantidade", "int32"),  # medida não vira flag
        (["12345", "23456", "34567"], "n", "string"),  # tamanho fixo de código
        (["2024", "2023", "2022"], "ano", "int32"),
        (["12345678901", "2"], "n", "int64"),
        (["Jan-2024", "Fev-2024", "dez/2023"], "mes_ref", "date"),
        (["2024-01-05T10:00:00Z"], "criado_em", "timestamp_utc"),
        (["05/01/2024 10:30"], "criado_em", "timestamp"),
        (["31/02/2024"] * 3, "d", "string"),  # data impossível
        (["20240131", "20240201"], "data_x", "date"),
        (["20240131", "20240201"], "numero", "string"),  # 8 dígitos fixos: código
    ],
)
def test_inferencia_por_amostra(valores: list[str], nome: str, tipo: str) -> None:
    inf, _ = lake_contrato.inferir_texto(valores, nome, nome)
    assert inf.tipo == tipo


# --- o comando ---------------------------------------------------------------------


def _rodar(lake: Path, out: Path, *extra: str):
    return runner.invoke(
        app,
        ["lake", "propor-contrato", "fonte-x", "--lake", str(lake), "--out", str(out)]
        + list(extra),
        terminal_width=200,
    )


def test_comando_grava_os_dois_arquivos_e_resume(lake: Path, tmp_path: Path) -> None:
    out = tmp_path / "saida"
    result = _rodar(lake, out)
    assert result.exit_code == 0, result.output
    assert sorted(p.name for p in out.iterdir()) == [
        "texto.columns.toml",
        "texto.renomeacoes.json",
        "tipado.columns.toml",
        "tipado.renomeacoes.json",
    ]
    assert "dataset" in result.output and "texto" in result.output
    contrato = schema.DataContract.from_toml(out / "texto.columns.toml")
    contrato.check_definition()
    corpo = json.loads((out / "texto.renomeacoes.json").read_text(encoding="utf-8"))
    assert {"de": "UF", "para": "sigla_uf"} in corpo["renomeacoes"] or {
        "de": "UF",
        "para": "sigla_uf_2",
    } in corpo["renomeacoes"]


def test_comando_nao_escreve_no_lake(lake: Path, tmp_path: Path) -> None:
    antes = _arvore(lake)
    result = _rodar(lake, tmp_path / "saida")
    assert result.exit_code == 0, result.output
    assert _arvore(lake) == antes


def test_comando_filtra_por_dataset(lake: Path, tmp_path: Path) -> None:
    out = tmp_path / "saida"
    result = _rodar(lake, out, "--dataset", "tipado")
    assert result.exit_code == 0, result.output
    assert sorted(p.name for p in out.iterdir()) == [
        "tipado.columns.toml",
        "tipado.renomeacoes.json",
    ]


def test_comando_dataset_inexistente_falha(lake: Path, tmp_path: Path) -> None:
    result = _rodar(lake, tmp_path / "saida", "--dataset", "nada")
    assert result.exit_code == 1
    assert not (tmp_path / "saida").exists()


def test_comando_fonte_inexistente_falha(lake: Path, tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "lake",
            "propor-contrato",
            "outra",
            "--lake",
            str(lake),
            "--out",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 1


def test_comando_recusa_out_dentro_do_lake(lake: Path) -> None:
    antes = _arvore(lake)
    result = _rodar(lake, lake / "contratos")
    assert result.exit_code == 1
    assert _arvore(lake) == antes


def test_comando_usa_a_variavel_do_lake(
    lake: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QUANTILICA_LAKE_DIR", str(lake))
    out = tmp_path / "saida"
    result = runner.invoke(
        app, ["lake", "propor-contrato", "fonte-x", "--out", str(out)]
    )
    assert result.exit_code == 0, result.output
    assert (out / "texto.columns.toml").exists()


def test_comando_repassa_amostra(lake: Path, tmp_path: Path) -> None:
    out = tmp_path / "saida"
    result = _rodar(lake, out, "--dataset", "texto", "--amostra", "7")
    assert result.exit_code == 0, result.output
    assert "# linhas lidas: 7 de 40" in (out / "texto.columns.toml").read_text(
        encoding="utf-8"
    )


def test_help_do_comando() -> None:
    result = runner.invoke(
        app, ["lake", "propor-contrato", "--help"], terminal_width=200
    )
    assert result.exit_code == 0
    for opcao in (
        "SOURCE",
        "--dataset",
        "--lake",
        "--out",
        "--amostra",
        "--maior-arquivo-mb",
        "RASCUNHO",
    ):
        assert opcao in result.output


def test_cabecalhos_que_so_diferem_na_caixa_viram_uma_coluna(tmp_path: Path) -> None:
    pasta = tmp_path / "lake" / "f" / "d"
    pasta.mkdir(parents=True)
    pq.write_table(pa.table({"CNPJ_Fundo": ["1", "2"]}), pasta / "a.parquet")
    pq.write_table(pa.table({"CNPJ_FUNDO": ["3", "4"]}), pasta / "b.parquet")
    os.utime(pasta / "a.parquet", (1_600_000_000, 1_600_000_000))
    p = lake_contrato.propor_dataset(tmp_path / "lake", "f", "d")
    assert [c.nome for c in p.colunas] == ["cnpj_fundo"]
    assert sorted(p.colunas[0].nome_na_fonte) == ["CNPJ_FUNDO", "CNPJ_Fundo"]
    assert {r["de"] for r in p.renomeacoes} == {"CNPJ_FUNDO", "CNPJ_Fundo"}
    contrato = schema.DataContract.from_toml(p.toml)
    assert len(contrato.fields) == 1
