"""Nomes de coluna do contrato proposto: o que indicam e como ficam."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from quantilica.cli.lake_contrato import ColunaProposta


# tokens (do nome atual ou do proposto) que denunciam código ou identificador
_TOKENS_CODIGO = frozenset(
    {
        "cnpj",
        "cpf",
        "cep",
        "cnae",
        "ncm",
        "cid",
        "cnes",
        "cbo",
        "codigo",
        "ibge",
        "inscricao",
        "matricula",
        "telefone",
        "fone",
        "protocolo",
        "identificador",
        "id",
    }
)
_PREFIXOS_CODIGO = frozenset({"co", "cd", "cod"})  # só como primeira palavra
_PREFIXOS_MEDIDA = frozenset(
    {"quantidade", "total", "percentual", "valor", "qt", "qtd", "vl", "pc", "pct"}
)
_TOKENS_DATA = frozenset(
    {
        "data",
        "dt",
        "date",
        "nascimento",
        "vencimento",
        "emissao",
        "inicio",
        "fim",
        "periodo",
        "referencia",
        "competencia",
    }
)
_TOKENS_COMPETENCIA = frozenset(
    {"competencia", "periodo", "referencia", "ref", "anomes", "aaaamm", "mes", "comp"}
)
_TOKENS_MONETARIOS = frozenset(
    {
        "valor",
        "vl",
        "preco",
        "pu",
        "saldo",
        "montante",
        "receita",
        "despesa",
        "custo",
        "tarifa",
        "salario",
        "remuneracao",
    }
)


# --- nomes ------------------------------------------------------------------------


def _ascii_minusculo(texto: str) -> str:
    sem = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    return sem.lower()


def _tokens(nome: str) -> list[str]:
    return [t for t in re.split(r"[^0-9a-z]+", _ascii_minusculo(nome)) if t]


def _e_medida(tokens: Sequence[str]) -> bool:
    if not tokens:
        return False
    if tokens[0] in _PREFIXOS_MEDIDA:
        return True
    return tokens[:2] == ["numero", "de"]


def _indica_codigo(*nomes: str) -> bool:
    """Se algum dos nomes diz que a coluna é código ou identificador."""
    for nome in nomes:
        tokens = _tokens(nome)
        if _e_medida(tokens):
            continue
        if tokens and tokens[0] in _PREFIXOS_CODIGO:
            return True
        if _TOKENS_CODIGO & set(tokens):
            return True
    return False


def _sugere_data(*nomes: str) -> bool:
    return any(_TOKENS_DATA & set(_tokens(n)) for n in nomes)


def _sugere_competencia(*nomes: str) -> bool:
    for n in nomes:
        tokens = set(_tokens(n))
        if _TOKENS_COMPETENCIA & tokens or {"ano", "mes"} <= tokens:
            return True
    return False


def _sugere_valor(*nomes: str) -> bool:
    return any(_TOKENS_MONETARIOS & set(_tokens(n)) for n in nomes)


def _escolher_nome(
    nome_atual: str, valores: Sequence[str | None], nomes_mod: Any
) -> tuple[str, str, list[str]]:
    """Nome proposto, o motivo e as dúvidas, a partir do nome atual."""
    revisar: list[str] = []
    candidatos = nomes_mod.sugerir_nome_glossario(nome_atual)
    exatos = [c for c in candidatos if c.exata]
    if len(exatos) == 1:
        c = exatos[0]
        motivo = f"glossário: {nome_atual!r} -> {c.nome}"
        if nomes_mod.GLOSSARIO[c.nome].proposto:
            revisar.append(f"{c.nome!r} é nome ainda só proposto no glossário")
        return c.nome, motivo, revisar
    if len(exatos) > 1:
        escolhido = _desempatar_por_comprimento(exatos, valores, nomes_mod)
        if escolhido is not None:
            return (
                escolhido,
                f"glossário: {nome_atual!r} serve a mais de um conceito; o tamanho "
                f"fixo dos valores aponta {escolhido}",
                [f"confirmar o conceito {escolhido!r} (nome ambíguo na fonte)"],
            )
        opcoes = " ou ".join(c.nome for c in exatos)
        revisar.append(f"nome ambíguo no glossário: {opcoes}")
    nome = nomes_mod.normalizar_nome(nome_atual)
    motivo = (
        "mantido" if nome == nome_atual else f"normalizado: {nome_atual!r} -> {nome}"
    )
    if candidatos and len(exatos) <= 1:
        opcoes = " ou ".join(c.nome for c in candidatos)
        motivo += f" (glossário aproximado, não aplicado: {opcoes})"
    return nome, motivo, revisar


def _desempatar_por_comprimento(
    candidatos: Iterable[Any], valores: Sequence[str | None], nomes_mod: Any
) -> str | None:
    vistos = [v.strip() for v in valores if v is not None and v.strip()]
    if not vistos:
        return None
    ok = []
    for c in candidatos:
        tamanho = nomes_mod.GLOSSARIO[c.nome].comprimento
        if tamanho and all(len(v) == tamanho and v.isdigit() for v in vistos):
            ok.append(c.nome)
    return ok[0] if len(ok) == 1 else None


def _chave(texto: str) -> str:
    """Chave de casamento do contrato (sem caixa, acento nem pontuação)."""
    from quantilica.analytics.lake_nomes import (  # type: ignore[import-not-found]
        chave_de_casamento,
    )

    return chave_de_casamento(texto)


def _com_sufixo(base: str, n: int) -> str:
    sufixo = f"_{n}"
    return base[: 63 - len(sufixo)] + sufixo


def _resolver_nomes(colunas: list[ColunaProposta], nomes_mod: Any) -> None:
    """Garante nomes válidos e distintos (inclusive pela chave de casamento)."""
    usadas: dict[str, str] = {}  # chave -> nome da coluna dona
    for c in colunas:
        if any(p.erro for p in nomes_mod.verificar_nome(c.nome)):
            novo = (
                "limites_" + c.nome[len("bbox_") :]
                if c.nome.startswith("bbox_")
                else nomes_mod.normalizar_nome(c.nome.lstrip("_") or c.nome_atual)
            )
            c.motivos.append(f"nome {c.nome!r} é reservado ou inválido; usei {novo!r}")
            c.revisar.append("nome trocado por conflito com nome reservado")
            c.nome = novo
        base, n = c.nome, 1
        while _chave(c.nome) in usadas:
            n += 1
            c.nome = _com_sufixo(base, n)
        if c.nome != base:
            c.revisar.append(
                f"nome {base!r} já usado por {usadas[_chave(base)]!r}; "
                f"desambiguado como {c.nome!r}"
            )
        usadas[_chave(c.nome)] = c.nome
    for c in colunas:
        if c.nome_atual == c.nome:
            continue
        chave_atual = _chave(c.nome_atual)
        dono = usadas.get(chave_atual)
        if dono is not None and dono != c.nome:
            c.revisar.append(
                f"o nome atual {c.nome_atual!r} casaria também com {dono!r}: "
                "não foi listado em nome_na_fonte"
            )
            continue
        usadas[chave_atual] = c.nome
        c.nome_na_fonte = [c.nome_atual]
    for c in colunas:
        c.nome_na_fonte += [v for v in c.variantes if v not in c.nome_na_fonte]


# ``__module__`` continua o do módulo de onde vieram.
for _objeto in (
    _ascii_minusculo,
    _tokens,
    _e_medida,
    _indica_codigo,
    _sugere_data,
    _sugere_competencia,
    _sugere_valor,
    _escolher_nome,
    _desempatar_por_comprimento,
    _chave,
    _com_sufixo,
    _resolver_nomes,
):
    _objeto.__module__ = "quantilica.cli.lake_contrato"
del _objeto
