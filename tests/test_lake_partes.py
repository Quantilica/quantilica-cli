"""Regras internas do ``quantilica lake`` que os testes de comando não alcançam."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from quantilica.cli import lake, lake_contrato

SEGUNDO = 1_000_000_000
MTIME = 1_700_000_000 * SEGUNDO


def _arquivo(caminho: Path, conteudo: str, mtime_ns: int) -> Path:
    caminho.write_text(conteudo, encoding="utf-8")
    os.utime(caminho, ns=(mtime_ns, mtime_ns))
    return caminho


@pytest.mark.parametrize(
    ("conteudo", "diferenca", "no_lugar"),
    [
        ("abc", 0, True),
        ("xyz", SEGUNDO, True),  # dentro da folga de 2 s
        ("abc", 3 * SEGUNDO, False),  # mesmo tamanho, outra data
        ("abc", -3 * SEGUNDO, False),
        ("abcd", 0, False),  # mesma data, outro tamanho
    ],
)
def test_copia_no_lugar_exige_tamanho_e_data(
    tmp_path: Path, conteudo: str, diferenca: int, no_lugar: bool
) -> None:
    origem = _arquivo(tmp_path / "origem", "abc", MTIME)
    copia = _arquivo(tmp_path / "copia", conteudo, MTIME + diferenca)
    assert lake._in_place(origem, copia) is no_lugar


MESES = {
    1: ("jan",),
    2: ("fev", "feb"),
    3: ("mar",),
    4: ("abr", "apr"),
    5: ("mai", "may"),
    6: ("jun",),
    7: ("jul",),
    8: ("ago", "aug"),
    9: ("set", "sep"),
    10: ("out", "oct"),
    11: ("nov",),
    12: ("dez", "dec"),
}


def test_os_doze_meses_em_portugues_e_ingles() -> None:
    assert lake_contrato._MESES == {n: mes for mes, ns in MESES.items() for n in ns}
    for nomes in MESES.values():
        for nome in nomes:
            assert lake_contrato._ok_mmm_aaaa(f"{nome}/2024"), nome
            assert lake_contrato._ok_mmm_aaaa(f"{nome.upper()}-2024"), nome
    assert not lake_contrato._ok_mmm_aaaa("xyz/2024")


@pytest.mark.parametrize(
    "contrato",
    [
        '[[coluna]]\nnome = "sexo"\ndominio = "dominio-x/sexo"\n',
        '[dataset]\nid = "sim-do"\n\n[[coluna]]\nnome = "sexo"\n',
    ],
    ids=["sem-dataset", "sem-referencias"],
)
def test_contrato_sem_o_que_conferir_e_pulado(tmp_path: Path, contrato: str) -> None:
    raiz = tmp_path / "lake"
    (raiz / "fonte" / "sim-do").mkdir(parents=True)
    arquivo = tmp_path / "x.columns.toml"
    arquivo.write_text(contrato, encoding="utf-8")

    achados, avisos = lake._auditar_dominios(raiz, None, [arquivo])

    assert achados == []
    assert avisos == ["dominios: 0 dataset(s) com domínio declarado conferidos"]
