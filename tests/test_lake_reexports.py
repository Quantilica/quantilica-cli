"""Os nomes que saíram de ``lake*.py`` continuam exportados de lá."""

from __future__ import annotations

import ast
import importlib
from pathlib import Path

import pytest

PUBLICOS = {
    "lake": ["console", "err_console"],
    "lake_contrato": ["LEGENDAS", "SENTINELAS_SUSPEITAS", "TOLERANCIA"],
}


@pytest.mark.parametrize("modulo", PUBLICOS)
def test_nome_publico_movido_e_um_reexport_explicito(modulo: str) -> None:
    # Sem ``nome as nome``, o pyright de quem usa o pacote o dá como privado.
    fachada = importlib.import_module(f"quantilica.cli.{modulo}")
    arvore = ast.parse(Path(fachada.__file__).read_text(encoding="utf-8"))
    importados = {
        alias.name: (alias.asname, no.module)
        for no in arvore.body
        if isinstance(no, ast.ImportFrom)
        and (no.module or "").startswith("quantilica.cli._lake.")
        for alias in no.names
    }
    publicos = {n for n in importados if not n.startswith("_")}
    assert publicos == set(PUBLICOS[modulo])
    for nome in publicos:
        apelido, origem = importados[nome]
        assert apelido == nome
        interno = importlib.import_module(origem)
        assert getattr(fachada, nome) is getattr(interno, nome)
