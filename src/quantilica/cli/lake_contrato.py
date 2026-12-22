"""Rascunho de contrato de colunas a partir do lake (``lake propor-contrato``).

Lê o rodapé e uma amostra dos Parquets de um dataset e propõe, por coluna, o nome
conformado, o tipo e o formato de leitura do texto. O resultado é um RASCUNHO:
cada decisão leva o motivo num comentário, e a dúvida vem marcada com
``# REVISAR``. Nada é escrito no lake.

A heurística é de propósito simples e transparente (regex sobre os valores não
vazios da amostra), sem tradução de prefixos crípticos (``co_``, ``nu_``...): o
nome descritivo é decisão de quem revisa.

O módulo só depende da biblioteca padrão na importação; ``pyarrow`` e o
``quantilica-analytics`` (nomes, glossário e verificação do contrato) são
importados quando as funções rodam, como o resto do plugin ``lake``.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import pyarrow as pa

AMOSTRA_PADRAO = 50_000
"""Linhas lidas, no máximo, do Parquet mais recente."""
MAIOR_ARQUIVO_MB = 256
"""Acima disto o arquivo só é lido por row groups pequenos (nunca inteiro)."""
TOLERANCIA = 0.001
"""Fração de valores fora do formato que ainda deixa o tipo ser proposto."""
MAX_EXTRAS = 3
"""Arquivos além do mais recente lidos para amostrar colunas que ele não tem."""
MAX_RODAPES = 200
"""Rodapés lidos para achar colunas que o arquivo mais recente não tem."""
CONTRACT_VERSION = 2

INT32_MAX = 2**31 - 1
# Mesma margem de segurança de um intervalo "folgado": só estreita int64 -> int32
# quando o maior valor observado fica abaixo disto.
FOLGA_INT32 = 1_000_000_000

# valores que costumam significar "sem dado" (chave: minúsculo e sem espaços)
SENTINELAS_SUSPEITAS = frozenset(
    {
        "-",
        "--",
        "*",
        "**",
        "***",
        ".",
        "...",
        "x",
        "n/d",
        "n/a",
        "na",
        "nd",
        "n.d.",
        "n.a.",
        "nan",
        "null",
        "none",
        "s/i",
        "-9999",
        "#n/d",
    }
)

# legendas de sigilo: num domínio de flag elas o tornam texto (ADR do lake)
LEGENDAS = frozenset({"x", "*", "**", "***"})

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

_MESES = {
    "jan": 1,
    "fev": 2,
    "feb": 2,
    "mar": 3,
    "abr": 4,
    "apr": 4,
    "mai": 5,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "ago": 8,
    "aug": 8,
    "set": 9,
    "sep": 9,
    "out": 10,
    "oct": 10,
    "nov": 11,
    "dez": 12,
    "dec": 12,
}

# domínios booleanos (valores sem caixa e sem acento) -> (verdadeiro, falso) canônicos
_DOMINIOS_BOOL: tuple[tuple[frozenset[str], tuple[str, str]], ...] = (
    (frozenset({"s", "n"}), ("S", "N")),
    (frozenset({"sim", "nao"}), ("Sim", "Não")),
    (frozenset({"0", "1"}), ("1", "0")),
    (frozenset({"true", "false"}), ("true", "false")),
)

_RX_INT = re.compile(r"^-?\d+$")
_RX_MES_ANO = re.compile(r"^(0?[1-9]|1[0-2])/\d{4}$")
_RX_DMY = re.compile(r"^(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})$")
_RX_YMD = re.compile(r"^(\d{4})[-/](\d{2})[-/](\d{2})$")
_RX_YMD8 = re.compile(r"^(\d{4})(\d{2})(\d{2})$")
_RX_AAAAMM = re.compile(r"^(\d{4})[-/]?(\d{2})$")
_RX_MMM_AAAA = re.compile(r"^([A-Za-zçÇ]{3})[-/](\d{4})$")
_RX_ISO_TS = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(:\d{2}(\.\d{1,9})?)?"
    r"(Z|[+-]\d{2}(:?\d{2})?)?$"
)
_RX_DMY_TS = re.compile(
    r"^(\d{1,2})/(\d{1,2})/(\d{4})[ T](\d{1,2}):(\d{2})(:\d{2})?"
    r"(Z|[+-]\d{2}(:?\d{2})?)?$"
)
_RX_DEC_VIRGULA = re.compile(r"^-?(\d{1,3}(\.\d{3})+|\d+),\d+$")
_RX_DEC_PONTO = re.compile(r"^-?\d+\.\d+$")


# --- modelo -----------------------------------------------------------------------


@dataclass
class ColunaProposta:
    """Uma coluna do rascunho, com o que se decidiu e por quê."""

    nome_atual: str
    nome: str
    tipo: str
    formato: str | None = None
    sentinelas: list[str] = field(default_factory=list)
    verdadeiro: list[str] = field(default_factory=list)
    falso: list[str] = field(default_factory=list)
    separador_decimal: str | None = None
    unidade: str | None = None
    nome_na_fonte: list[str] = field(default_factory=list)
    motivos: list[str] = field(default_factory=list)
    revisar: list[str] = field(default_factory=list)
    ja_tipada: bool = False
    sem_amostra: bool = False
    variantes: list[str] = field(default_factory=list)

    @property
    def tipo_logico(self) -> str:
        if self.tipo.startswith("decimal"):
            return "decimal"
        if self.tipo in ("timestamp", "timestamp_utc"):
            return "timestamp"
        return self.tipo


@dataclass
class Amostra:
    """O que se leu de um Parquet: valores de texto e intervalos dos inteiros."""

    arquivo: Path
    linhas_total: int
    linhas_amostradas: int
    esquema: pa.Schema
    textos: dict[str, list[str | None]]
    intervalos: dict[str, tuple[int, int]]
    dispensada: bool = False  # arquivo grande demais: só o rodapé foi lido


@dataclass
class PropostaDataset:
    """O rascunho de um dataset."""

    fonte: str
    dataset_id: str
    arquivo: Path | None
    colunas: list[ColunaProposta]
    toml: str
    linhas_amostradas: int = 0
    linhas_total: int = 0
    avisos: list[str] = field(default_factory=list)

    @property
    def renomeacoes(self) -> list[dict[str, str]]:
        return [
            {"de": de, "para": c.nome}
            for c in self.colunas
            for de in (c.nome_atual, *c.variantes)
            if de != c.nome
        ]

    @property
    def renomeacoes_json(self) -> str:
        corpo = {
            "dataset_id": self.dataset_id,
            "fonte": self.fonte,
            "renomeacoes": self.renomeacoes,
        }
        return json.dumps(corpo, ensure_ascii=False, indent=2) + "\n"

    @property
    def pct_tipadas(self) -> float:
        if not self.colunas:
            return 0.0
        return 100.0 * sum(c.ja_tipada for c in self.colunas) / len(self.colunas)

    @property
    def a_revisar(self) -> int:
        return sum(1 for c in self.colunas if c.revisar)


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


# --- inferência sobre texto -------------------------------------------------------


def _data_valida(ano: int, mes: int, dia: int) -> bool:
    try:
        date(ano, mes, dia)
    except ValueError:
        return False
    return True


def _ano_plausivel(ano: int) -> bool:
    return 1900 <= ano <= 2100


def _ok_dmy(v: str) -> bool:
    m = _RX_DMY.match(v)
    return bool(m) and _data_valida(int(m[3]), int(m[2]), int(m[1]))


def _ok_ymd(v: str) -> bool:
    m = _RX_YMD.match(v)
    return bool(m) and _data_valida(int(m[1]), int(m[2]), int(m[3]))


def _ok_ymd8(v: str) -> bool:
    m = _RX_YMD8.match(v)
    return (
        bool(m)
        and _ano_plausivel(int(m[1]))
        and _data_valida(int(m[1]), int(m[2]), int(m[3]))
    )


def _ok_aaaamm(v: str) -> bool:
    m = _RX_AAAAMM.match(v)
    return bool(m) and _ano_plausivel(int(m[1])) and 1 <= int(m[2]) <= 12


def _ok_mmm_aaaa(v: str) -> bool:
    m = _RX_MMM_AAAA.match(v)
    return bool(m) and _ascii_minusculo(m[1]) in _MESES


def _ok_iso_ts(v: str) -> bool:
    m = _RX_ISO_TS.match(v)
    return (
        bool(m)
        and _data_valida(int(m[1]), int(m[2]), int(m[3]))
        and int(m[4]) < 24
        and int(m[5]) < 60
    )


def _ok_dmy_ts(v: str) -> bool:
    m = _RX_DMY_TS.match(v)
    return (
        bool(m)
        and _data_valida(int(m[3]), int(m[2]), int(m[1]))
        and int(m[4]) < 24
        and int(m[5]) < 60
    )


def _tem_fuso(v: str) -> bool:
    return bool(re.search(r"(Z|[+-]\d{2}(:?\d{2})?)$", v)) and not re.search(
        r"^\d{1,2}/\d{1,2}/\d{4}[ T]\d{1,2}:\d{2}(:\d{2})?$", v
    )


def _sem_zero_a_esquerda(v: str) -> bool:
    digitos = v.lstrip("-")
    return not (len(digitos) > 1 and digitos.startswith("0"))


def _ok_inteiro(v: str) -> bool:
    return bool(_RX_INT.match(v)) and _sem_zero_a_esquerda(v)


def _ok_decimal_virgula_ou_inteiro(v: str) -> bool:
    if _RX_DEC_VIRGULA.match(v):
        return _sem_zero_a_esquerda(v.split(",")[0].replace(".", ""))
    return _ok_inteiro(v)


def _ok_decimal_ponto_ou_inteiro(v: str) -> bool:
    if _RX_DEC_PONTO.match(v):
        return _sem_zero_a_esquerda(v.split(".")[0])
    return _ok_inteiro(v)


def _fora_do_formato(
    cont: Counter[str], ok: Callable[[str], bool]
) -> tuple[float, list[str]]:
    """Fração dos valores que ``ok`` recusa e até 3 exemplos (os mais comuns)."""
    total = sum(cont.values())
    ruins = [(v, c) for v, c in cont.items() if not ok(v)]
    n_ruins = sum(c for _, c in ruins)
    ruins.sort(key=lambda p: (-p[1], p[0]))
    exemplos = [v for v, _ in ruins[:3]]
    return (n_ruins / total if total else 1.0), exemplos


@dataclass
class _Inferencia:
    tipo: str
    formato: str | None = None
    verdadeiro: list[str] = field(default_factory=list)
    falso: list[str] = field(default_factory=list)
    separador_decimal: str | None = None
    motivo: str = ""
    revisar: list[str] = field(default_factory=list)


def _lista_curta(valores: Iterable[str], limite: int = 3) -> str:
    amostra = list(valores)[:limite]
    return ", ".join(repr(v)[:40] for v in amostra)


def _ano_so_digitos(cont: Counter[str]) -> bool:
    return all(v.isdigit() for v in cont)


def _inferir_bool(cont: Counter[str]) -> _Inferencia | None:
    dominio = {_ascii_minusculo(v): v for v in cont}
    chaves = set(dominio)
    for conjunto, (canon_v, canon_f) in _DOMINIOS_BOOL:
        if not chaves <= conjunto:
            continue
        if conjunto == {"0", "1"} and len(chaves) < 2:
            return None  # um 0/1 sozinho é número, não flag
        vistos = {v for v in cont}
        verdadeiros = [
            v for v in vistos if _ascii_minusculo(v) == _ascii_minusculo(canon_v)
        ]
        falsos = [v for v in vistos if _ascii_minusculo(v) == _ascii_minusculo(canon_f)]
        verdadeiro = sorted(set(verdadeiros) | {canon_v})
        falso = sorted(set(falsos) | {canon_f})
        revisar = []
        if len(chaves) == 1:
            revisar.append(
                "só um valor do domínio apareceu na amostra; confirmar que é flag"
            )
        return _Inferencia(
            "bool",
            verdadeiro=verdadeiro,
            falso=falso,
            motivo=f"domínio {sorted(chaves)} é de flag ({canon_v}/{canon_f})",
            revisar=revisar,
        )
    return None


def _inferir_data(
    cont: Counter[str], nome_atual: str, nome: str, esperado: frozenset[str] | None
) -> _Inferencia | None:
    candidatos: list[tuple[str, Callable[[str], bool], str]] = [
        ("dmy", _ok_dmy, "DD/MM/AAAA"),
        ("ymd", _ok_ymd, "AAAA-MM-DD"),
    ]
    if _sugere_data(nome_atual, nome) or (esperado and "date" in esperado):
        candidatos.append(("ymd", _ok_ymd8, "AAAAMMDD"))
    if _sugere_competencia(nome_atual, nome) or (esperado and "date" in esperado):
        candidatos.append(("aaaamm", _ok_aaaamm, "AAAAMM"))
    candidatos.append(("mmm-aaaa", _ok_mmm_aaaa, "Mmm-AAAA"))
    for formato, ok, descricao in candidatos:
        frac, exemplos = _fora_do_formato(cont, ok)
        if frac <= TOLERANCIA:
            revisar = []
            if frac > 0:
                revisar.append(
                    f"{frac:.2%} dos valores da amostra fora de {descricao} "
                    f"(ex.: {_lista_curta(exemplos)})"
                )
            if formato == "aaaamm" or descricao == "AAAAMMDD":
                revisar.append(f"confirmar que {descricao} é data e não código")
            return _Inferencia(
                "date",
                formato=formato,
                motivo=f"data no formato {descricao} (formato {formato!r})",
                revisar=revisar,
            )
    frac, _ = _fora_do_formato(cont, lambda v: bool(_RX_MES_ANO.match(v)))
    if frac <= TOLERANCIA:
        return _Inferencia(
            "string",
            motivo="mês/ano (MM/AAAA): o contrato ainda não tem parser para ele",
            revisar=[
                "formato MM/AAAA sem parser (dmy, ymd, aaaamm, mmm-aaaa, "
                "serial_excel): mantido como texto; precisa de um parser novo "
                "ou de tratamento no conversor"
            ],
        )
    for ok, formato in ((_ok_iso_ts, "iso"), (_ok_dmy_ts, "dmy_hms")):
        frac, exemplos = _fora_do_formato(cont, ok)
        if frac <= TOLERANCIA:
            com_fuso = any(_tem_fuso(v) for v in cont)
            tipo = "timestamp_utc" if com_fuso else "timestamp"
            revisar = [
                "instante com fuso: será convertido para UTC"
                if com_fuso
                else "instante sem fuso: documentar como horário de Brasília"
            ]
            if frac > 0:
                revisar.append(
                    f"{frac:.2%} dos valores fora do formato (ex.: "
                    f"{_lista_curta(exemplos)})"
                )
            return _Inferencia(
                tipo,
                formato=formato,
                motivo=f"instante no formato {formato!r}",
                revisar=revisar,
            )
    return None


def _casas_decimais(valores: Iterable[str], sep: str) -> set[int]:
    return {len(v.split(sep)[1]) for v in valores if sep in v}


def _inferir_numero(
    cont: Counter[str], nome_atual: str, nome: str
) -> _Inferencia | None:
    """Inteiro, float64 ou decimal(p,s); ``None`` se não é número."""
    frac_int, ex_int = _fora_do_formato(cont, _ok_inteiro)
    if frac_int <= TOLERANCIA:
        validos = [v for v in cont if _ok_inteiro(v)]
        digitos = max(len(v.lstrip("-")) for v in validos)
        tamanhos = {len(v.lstrip("-")) for v in validos}
        if len(tamanhos) == 1 and digitos >= 5 and sum(cont.values()) >= 2:
            return None  # tamanho fixo de 5+ dígitos: parece código
        tipo = "int32" if digitos <= 9 else "int64"
        revisar = []
        if frac_int > 0:
            revisar.append(
                f"{frac_int:.2%} dos valores da amostra não são inteiros "
                f"(ex.: {_lista_curta(ex_int)})"
            )
        return _Inferencia(
            tipo,
            motivo=f"inteiros sem zero à esquerda (até {digitos} dígitos) -> {tipo}",
            revisar=revisar,
        )
    ruim_v, ex_v = _fora_do_formato(cont, _ok_decimal_virgula_ou_inteiro)
    ruim_p, ex_p = _fora_do_formato(cont, _ok_decimal_ponto_ou_inteiro)
    tem_virgula = any(_RX_DEC_VIRGULA.match(v) for v in cont)
    tem_ponto = any(_RX_DEC_PONTO.match(v) for v in cont)
    if ruim_v <= TOLERANCIA and tem_virgula and not tem_ponto:
        sep, exemplos, frac = ",", ex_v, ruim_v
    elif ruim_p <= TOLERANCIA and tem_ponto and not tem_virgula:
        sep, exemplos, frac = ".", ex_p, ruim_p
    else:
        return None
    revisar = []
    if frac > 0:
        revisar.append(
            f"{frac:.2%} dos valores fora do formato numérico "
            f"(ex.: {_lista_curta(exemplos)})"
        )
    if sep == ",":
        revisar.append(
            "separador decimal vírgula (milhar com ponto): confirmar na fonte"
        )
    casas = _casas_decimais(
        (v for v in cont if _RX_DEC_VIRGULA.match(v) or _RX_DEC_PONTO.match(v)), sep
    )
    if _sugere_valor(nome_atual, nome) and len(casas) == 1 and max(casas) <= 4:
        n = max(casas)
        inteiros = max(len(v.lstrip("-").split(sep)[0].replace(".", "")) for v in cont)
        p = max(18, inteiros + n)
        revisar.append(
            f"valor monetário com {n} casa(s) fixas: proposto decimal({p},{n}) "
            "em vez de float64; conferir a exatidão exigida"
        )
        return _Inferencia(
            f"decimal({p},{n})",
            separador_decimal=sep,
            motivo=f"decimais ({sep!r}) com {n} casa(s) fixas em nome de valor",
            revisar=revisar,
        )
    return _Inferencia(
        "float64",
        separador_decimal=sep,
        motivo=f"decimais com separador {sep!r} -> float64",
        revisar=revisar,
    )


def _separar_sentinelas(
    valores: Sequence[str | None],
) -> tuple[Counter[str], dict[str, int], int]:
    """Valores não vazios, os suspeitos de sentinela (com a contagem) e o total."""
    total = len(valores)
    cont: Counter[str] = Counter()
    for v in valores:
        if v is None:
            continue
        s = v.strip()
        if s:
            cont[s] += 1
    suspeitos = {
        v: c
        for v, c in cont.items()
        if _ascii_minusculo(v) in SENTINELAS_SUSPEITAS and c / max(total, 1) >= 0.001
    }
    return cont, suspeitos, total


def inferir_texto(
    valores: Sequence[str | None],
    nome_atual: str,
    nome: str,
    esperado: frozenset[str] | None = None,
) -> tuple[_Inferencia, list[str]]:
    """Tipo proposto para uma coluna de texto e as sentinelas que o sustentam.

    ``valores`` é a amostra (``None`` e texto em branco contam como nulo).
    Devolve a inferência e as sentinelas declaradas (vazio se nenhuma).
    """
    cont, suspeitos, total = _separar_sentinelas(valores)
    if not cont:
        return (
            _Inferencia(
                "string",
                motivo="amostra sem nenhum valor preenchido",
                revisar=["coluna vazia na amostra: tipo não verificado"],
            ),
            [],
        )
    codigo = _indica_codigo(nome_atual, nome)
    sem_suspeitos = Counter({v: c for v, c in cont.items() if v not in suspeitos})
    # os valores suspeitos e frequentes saem antes do teste: se o resto fecha
    # num tipo, eles viram sentinelas declaradas (sempre para revisão)
    sentinelas = sorted(suspeitos) if sem_suspeitos else []
    base = sem_suspeitos if sentinelas else cont
    inf = _tipar(base, nome_atual, nome, esperado, codigo)
    if inf is not None and inf.tipo == "bool":
        legendas = [v for v in sentinelas if _ascii_minusculo(v) in LEGENDAS]
        if legendas:
            inf = _Inferencia(
                "string",
                motivo=(
                    f"domínio de flag com legenda {legendas}: fica texto "
                    "(sigilo não é nulo)"
                ),
                revisar=["domínio de flag com legenda de sigilo: manter texto?"],
            )
            sentinelas = []
            suspeitos = {}
    if inf is not None and inf.tipo != "string":
        if sentinelas:
            pct = ", ".join(f"{v!r} ({suspeitos[v] / total:.2%})" for v in sentinelas)
            inf.revisar.append(
                f"sentinelas declaradas {pct}: nulo de verdade ou legenda "
                "(sigilo)? conferir na fonte"
            )
            inf.motivo += f"; sentinelas {sentinelas} tiradas antes do teste"
        return inf, sentinelas
    if inf is None:
        inf = _Inferencia(
            "string", motivo="texto: nenhum formato tipado cobriu a amostra"
        )
        if codigo:
            inf.motivo = "texto: o nome indica código ou identificador"
    if not codigo:
        zeros = [v for v in sem_suspeitos if v.isdigit() and len(v) > 1 and v[0] == "0"]
        if zeros and all(v.isdigit() for v in sem_suspeitos):
            inf.revisar.append(
                "só dígitos, com zero à esquerda (ex.: "
                f"{_lista_curta(sorted(zeros))}): código de largura fixa ou "
                "número preenchido? se for número (idade, contagem), declare int32"
            )
    for v, c in suspeitos.items():
        inf.revisar.append(
            f"valor suspeito de sentinela {v!r} ({c / total:.2%} da amostra) "
            "mantido como texto"
        )
    return inf, []


def _tipar(
    cont: Counter[str],
    nome_atual: str,
    nome: str,
    esperado: frozenset[str] | None,
    codigo: bool,
) -> _Inferencia | None:
    """Primeiro tipo cujo teste a amostra passa; ``None`` é texto."""
    if not codigo:
        # datas ficam antes de bool e inteiro: AAAAMMDD e AAAAMM são só dígitos
        inf = _inferir_data(cont, nome_atual, nome, esperado)
        if inf is not None:
            return inf
        medida = _e_medida(_tokens(nome)) or _e_medida(_tokens(nome_atual))
        inf = None if medida else _inferir_bool(cont)
        if inf is not None:
            return inf
        return _inferir_numero(cont, nome_atual, nome)
    # código: só a data explícita (com separadores) ainda pode ser tipada
    if _sugere_data(nome_atual, nome):
        return _inferir_data(cont, nome_atual, nome, esperado)
    return None


# --- colunas já tipadas no Parquet ------------------------------------------------


def _desembrulhar(tipo: pa.DataType) -> tuple[pa.DataType, bool]:
    import pyarrow as pa

    em_dicionario = False
    while pa.types.is_dictionary(tipo):
        tipo = tipo.value_type
        em_dicionario = True
    return tipo, em_dicionario


def _tipada(
    c: ColunaProposta,
    tipo: pa.DataType,
    intervalo: tuple[int, int] | None,
    codigo: bool,
) -> bool:
    """Preenche ``c`` a partir do tipo Arrow; ``False`` se for texto (a inferir)."""
    import pyarrow as pa

    tipo, dicionario = _desembrulhar(tipo)
    if dicionario:
        c.revisar.append("coluna dictionary no Parquet (tipo proibido): virou texto")
    if pa.types.is_string(tipo) or pa.types.is_large_string(tipo):
        return False
    c.ja_tipada = True
    if pa.types.is_null(tipo):
        c.ja_tipada = False
        c.tipo = "string"
        c.motivos.append("tipo: coluna do tipo null no lake; tratada como texto")
        c.revisar.append("coluna null no lake (sem valores): conferir a fonte")
        return True
    if pa.types.is_boolean(tipo):
        c.tipo = "bool"
        c.verdadeiro, c.falso = ["true", "1"], ["false", "0"]
        c.motivos.append("tipo: bool no lake (preservado)")
        c.revisar.append("já bool no lake: confirmar os valores de verdadeiro/falso")
    elif pa.types.is_integer(tipo):
        if codigo:
            c.tipo = "string"
            c.ja_tipada = False
            c.motivos.append("tipo: inteiro no lake, mas o nome indica código")
            c.revisar.append(
                "código gravado como inteiro: o texto da fonte pode ter zeros à "
                "esquerda; conferir a largura"
            )
            return True
        largo = (
            pa.types.is_int64(tipo)
            or pa.types.is_uint32(tipo)
            or pa.types.is_uint64(tipo)
        )
        if not largo:
            c.tipo = "int32"
            c.motivos.append(f"tipo: {tipo} no lake -> int32")
        elif intervalo and max(abs(intervalo[0]), abs(intervalo[1])) <= FOLGA_INT32:
            c.tipo = "int32"
            c.motivos.append(
                f"tipo: {tipo} no lake, intervalo {intervalo[0]}..{intervalo[1]} "
                "no arquivo mais recente -> int32"
            )
        else:
            c.tipo = "int64"
            faixa = f" (intervalo {intervalo[0]}..{intervalo[1]})" if intervalo else ""
            c.motivos.append(f"tipo: {tipo} no lake preservado como int64{faixa}")
    elif pa.types.is_floating(tipo):
        c.tipo = "float64"
        c.motivos.append(f"tipo: {tipo} no lake -> float64")
        if _sugere_valor(c.nome_atual, c.nome):
            c.revisar.append("valor monetário em ponto flutuante: avaliar decimal(p,s)")
    elif pa.types.is_decimal(tipo):
        c.tipo = f"decimal({tipo.precision},{tipo.scale})"
        c.motivos.append(f"tipo: {tipo} no lake preservado")
    elif pa.types.is_date(tipo):
        c.tipo, c.formato = "date", "ymd"
        c.motivos.append("tipo: date no lake (preservado)")
        c.revisar.append("já date no lake: o formato ymd é do texto da fonte, conferir")
    elif pa.types.is_timestamp(tipo):
        c.tipo = "timestamp_utc" if tipo.tz else "timestamp"
        c.formato = "iso"
        c.motivos.append(f"tipo: {tipo} no lake -> {c.tipo}")
        c.revisar.append(
            "já instante no lake: o formato iso é do texto da fonte, conferir"
        )
    else:
        c.tipo = "string"
        c.ja_tipada = False
        c.motivos.append(f"tipo: {tipo} sem equivalente no contrato; usei texto")
        c.revisar.append(f"tipo Arrow {tipo} não é suportado pelo contrato")
    return True


# --- unidade ----------------------------------------------------------------------


def _unidade(c: ColunaProposta) -> None:
    primeira = c.nome.split("_", 1)[0]
    if primeira == "percentual":
        c.unidade = "%"
        c.motivos.append("unidade: '%' pelo prefixo percentual_")
    elif primeira == "valor":
        c.unidade = "R$"
        c.motivos.append("unidade: 'R$' pelo prefixo valor_")
        c.revisar.append("unidade R$ presumida pelo nome: confirmar a moeda")


def _checar_esperado(c: ColunaProposta, nomes_mod: Any) -> None:
    """Compara o tipo proposto com o que o nome exige (a auditoria cobra o mesmo)."""
    esperado = nomes_mod.tipos_logicos_esperados(c.nome)
    if not esperado or c.tipo_logico in esperado or c.sem_amostra:
        return
    if esperado == frozenset({"string"}) and c.tipo_logico != "string":
        c.revisar.append(
            f"o nome {c.nome!r} exige texto, mas a amostra apontava {c.tipo}; "
            "usei string"
        )
        c.tipo, c.formato = "string", None
        c.sentinelas, c.verdadeiro, c.falso = [], [], []
        c.separador_decimal = None
        c.ja_tipada = False
        return
    c.revisar.append(
        f"tipo {c.tipo} difere do que o nome {c.nome!r} pede "
        f"({', '.join(sorted(esperado))})"
    )


# --- leitura do Parquet -----------------------------------------------------------


def listar_datasets(lake: Path, fonte: str) -> list[str]:
    """Ids dos datasets de uma fonte (subpastas com Parquet), em ordem."""
    base = lake / fonte
    if not base.is_dir():
        return []
    achados = []
    for d in sorted(base.iterdir()):
        if d.is_dir() and not d.name.startswith((".", "_")):
            if any(True for _ in d.rglob("*.parquet")):
                achados.append(d.name)
    return achados


def _parquets(pasta: Path) -> list[Path]:
    arquivos = [
        p
        for p in pasta.rglob("*.parquet")
        if not any(parte.startswith(".") for parte in p.relative_to(pasta).parts)
    ]
    # mais recente primeiro (mtime; empate pelo caminho, que ordena as partições)
    arquivos.sort(key=lambda p: (p.stat().st_mtime_ns, str(p)), reverse=True)
    return arquivos


def _chaves_de_particao(pasta: Path) -> list[str]:
    try:
        dados = json.loads((pasta / "_dataset.json").read_text(encoding="utf-8"))
        return [str(k) for k in dados.get("partition_keys", [])]
    except (OSError, ValueError):
        return []


def ler_amostra(
    arquivo: Path,
    colunas_texto: Collection[str] | None = None,
    *,
    n: int = AMOSTRA_PADRAO,
    maior_mb: int = MAIOR_ARQUIVO_MB,
) -> Amostra:
    """Rodapé e até ``n`` linhas de texto de ``arquivo``, sem escrever nada.

    Lê o primeiro e o último row group (metade das linhas de cada um). Um arquivo
    acima de ``maior_mb`` só tem lidos os row groups que cabem nesse limite; se
    nenhum couber, só o rodapé é lido (``dispensada``). Os intervalos dos inteiros
    vêm das estatísticas do rodapé, de todos os row groups.
    """
    import pyarrow as pa
    import pyarrow.parquet as pq

    pf = pq.ParquetFile(arquivo)
    md = pf.metadata
    esquema = pf.schema_arrow
    textos_alvo = [
        f.name
        for f in esquema
        if (colunas_texto is None or f.name in colunas_texto) and _e_texto(f.type)
    ]
    intervalos = _intervalos(pf)
    grande = arquivo.stat().st_size > maior_mb * 2**20
    grupos = [0] if md.num_row_groups <= 1 else [0, md.num_row_groups - 1]
    if md.num_row_groups == 0:
        grupos = []
    if grande:
        grupos = [
            g for g in grupos if md.row_group(g).total_byte_size <= maior_mb * 2**20
        ]
    amostra = Amostra(
        arquivo=arquivo,
        linhas_total=md.num_rows,
        linhas_amostradas=0,
        esquema=esquema,
        textos={},
        intervalos=intervalos,
        dispensada=bool(textos_alvo) and not grupos,
    )
    if not textos_alvo or not grupos:
        return amostra
    cota = max(n // len(grupos), 1)
    pedaco: dict[str, list[str | None]] = {nome: [] for nome in textos_alvo}
    lidas = 0
    for g in grupos:
        restantes = cota
        for lote in pf.iter_batches(
            batch_size=min(restantes, 16_384), row_groups=[g], columns=textos_alvo
        ):
            tabela = pa.Table.from_batches([lote]).slice(0, restantes)
            for nome in textos_alvo:
                col = tabela[nome]
                if pa.types.is_dictionary(col.type):
                    col = col.cast(col.type.value_type)
                pedaco[nome].extend(col.to_pylist())
            restantes -= tabela.num_rows
            lidas += tabela.num_rows
            if restantes <= 0:
                break
    amostra.textos = pedaco
    amostra.linhas_amostradas = lidas
    return amostra


def _e_texto(tipo: pa.DataType) -> bool:
    import pyarrow as pa

    tipo, _ = _desembrulhar(tipo)
    return pa.types.is_string(tipo) or pa.types.is_large_string(tipo)


def _intervalos(pf: Any) -> dict[str, tuple[int, int]]:
    """Mínimo e máximo dos inteiros, pelas estatísticas de todos os row groups."""
    import pyarrow as pa

    md = pf.metadata
    saida: dict[str, tuple[int, int]] = {}
    inteiros = {f.name for f in pf.schema_arrow if pa.types.is_integer(f.type)}
    if not inteiros or md.num_row_groups == 0:
        return saida
    indice = {
        md.row_group(0).column(j).path_in_schema: j for j in range(md.num_columns)
    }
    for nome in inteiros:
        j = indice.get(nome)
        if j is None:
            continue
        baixo = alto = None
        for g in range(md.num_row_groups):
            st = md.row_group(g).column(j).statistics
            if st is None or not st.has_min_max:
                baixo = alto = None
                break
            baixo = st.min if baixo is None else min(baixo, st.min)
            alto = st.max if alto is None else max(alto, st.max)
        if baixo is not None and alto is not None:
            saida[nome] = (int(baixo), int(alto))
    return saida


def _esquemas(arquivos: Sequence[Path]) -> dict[Path, dict[str, pa.DataType]]:
    """Esquema de até ``MAX_RODAPES`` arquivos (só os rodapés), do mais recente."""
    import pyarrow.parquet as pq

    saida: dict[Path, dict[str, pa.DataType]] = {}
    for caminho in arquivos[:MAX_RODAPES]:
        try:
            esq = pq.read_schema(caminho)
        except (OSError, ValueError):
            continue
        saida[caminho] = {campo.name: campo.type for campo in esq}
    return saida


def _arquivos_de_amostra(
    por_arquivo: dict[Path, dict[str, pa.DataType]], recente: Path
) -> list[tuple[Path, set[str] | None]]:
    """O mais recente (todas as colunas) e até ``MAX_EXTRAS`` que cobrem as faltantes.

    Cada extra é o arquivo, entre os de rodapé lido, que traz mais colunas ainda
    sem amostra; só essas colunas são lidas dele.
    """
    plano: list[tuple[Path, set[str] | None]] = [(recente, None)]
    cobertas = set(por_arquivo.get(recente, {}))
    for _ in range(MAX_EXTRAS):
        faltam = {n for esq in por_arquivo.values() for n in esq} - cobertas
        if not faltam:
            break
        melhor, ganho = max(
            ((arq, len(faltam & esq.keys())) for arq, esq in por_arquivo.items()),
            key=lambda par: par[1],
        )
        if ganho == 0:
            break
        plano.append((melhor, faltam & por_arquivo[melhor].keys()))
        cobertas |= set(por_arquivo[melhor])
    return plano


# --- montagem do rascunho ---------------------------------------------------------


def propor_dataset(
    lake: Path,
    fonte: str,
    dataset_id: str,
    *,
    n: int = AMOSTRA_PADRAO,
    maior_mb: int = MAIOR_ARQUIVO_MB,
) -> PropostaDataset:
    """Rascunho de contrato do dataset ``fonte/dataset_id`` (só lê o lake)."""
    from quantilica.analytics import (  # type: ignore[import-not-found]
        lake_nomes as nomes_mod,
    )
    from quantilica.analytics.lake_nomes import (  # type: ignore[import-not-found]
        RESERVADOS,
        tipo_logico_de_arrow,
    )
    from quantilica.analytics.schema import (  # type: ignore[import-not-found]
        DataContract,
    )

    pasta = lake / fonte / dataset_id
    arquivos = _parquets(pasta)
    if not arquivos:
        raise FileNotFoundError(f"{pasta}: nenhum Parquet")
    particoes = _chaves_de_particao(pasta)
    recente = arquivos[0]
    por_arquivo = _esquemas(arquivos)
    tipos_por_coluna: dict[str, list[pa.DataType]] = {}
    for esq in por_arquivo.values():
        for nome_col, tipo_col in esq.items():
            lista = tipos_por_coluna.setdefault(nome_col, [])
            if tipo_col not in lista:
                lista.append(tipo_col)
    amostras = [
        ler_amostra(arq, cols, n=n, maior_mb=maior_mb)
        for arq, cols in _arquivos_de_amostra(por_arquivo, recente)
    ]
    amostra = amostras[0]
    dona: dict[str, Amostra] = {}
    for a in reversed(amostras):  # a mais recente vence
        for nome_col in a.esquema.names:
            dona[nome_col] = a

    avisos: list[str] = []
    if amostra.dispensada:
        avisos.append(
            f"arquivo acima de {maior_mb} MB sem row group pequeno: só o rodapé "
            "foi lido; colunas de texto ficam como string"
        )
    colunas: list[ColunaProposta] = []
    reservadas: list[str] = []
    nomes_atuais = [f.name for f in amostra.esquema]
    nomes_atuais += [nome for nome in tipos_por_coluna if nome not in nomes_atuais]
    # cabeçalhos que só diferem na caixa, no acento ou na pontuação são a mesma
    # coluna em eras diferentes: uma coluna do contrato com os dois nomes na fonte
    grupos: dict[str, list[str]] = {}
    for nome_atual in nomes_atuais:
        if nome_atual not in RESERVADOS:
            grupos.setdefault(_chave(nome_atual), []).append(nome_atual)
    variantes = {g[0]: g[1:] for g in grupos.values() if len(g) > 1}
    absorvidas = {v for vs in variantes.values() for v in vs}
    for nome_atual in nomes_atuais:
        if nome_atual in RESERVADOS:
            reservadas.append(nome_atual)
            continue
        if nome_atual in absorvidas:
            continue
        origem = dona.get(nome_atual, amostra)
        no_recente = nome_atual in amostra.esquema.names
        tipo_arrow = (
            origem.esquema.field(nome_atual).type
            if nome_atual in origem.esquema.names
            else tipos_por_coluna[nome_atual][0]
        )
        valores = origem.textos.get(nome_atual, [])
        nome, motivo_nome, revisar = _escolher_nome(nome_atual, valores, nomes_mod)
        c = ColunaProposta(nome_atual, nome, "string")
        c.motivos.append(f"nome: {motivo_nome}")
        if nome_atual in variantes:
            c.variantes = variantes[nome_atual]
            c.motivos.append(
                "nome: cabeçalhos que só diferem na caixa/acento (mesma coluna em "
                f"outras eras): {', '.join(repr(v) for v in c.variantes)}"
            )
        c.revisar.extend(revisar)
        if any(p.codigo == "prefixo_criptico" for p in nomes_mod.verificar_nome(nome)):
            c.revisar.append("nome descritivo (prefixo críptico de fonte)")
        if not no_recente:
            onde = origem.arquivo.relative_to(lake)
            c.motivos.append(f"amostra: coluna ausente do mais recente; lida de {onde}")
            c.revisar.append(
                "coluna ausente do arquivo mais recente (só em arquivos antigos): "
                "conferir se ainda existe na fonte ou se é sinônimo de outra"
            )
        codigo = _indica_codigo(nome_atual, nome)
        if not _tipada(c, tipo_arrow, origem.intervalos.get(nome_atual), codigo):
            esperado = nomes_mod.tipos_logicos_esperados(nome)
            if nome_atual in origem.textos:
                inf, sentinelas = inferir_texto(valores, nome_atual, nome, esperado)
                c.tipo, c.formato = inf.tipo, inf.formato
                c.verdadeiro, c.falso = inf.verdadeiro, inf.falso
                c.separador_decimal = inf.separador_decimal
                c.sentinelas = sentinelas
                c.motivos.append(f"tipo: {inf.motivo}")
                c.revisar.extend(inf.revisar)
            else:
                c.sem_amostra = True
                c.motivos.append("tipo: texto (sem amostra)")
                c.revisar.append("sem amostra de valores: tipo não verificado")
        tipos_vistos = {
            tipo_logico_de_arrow(str(_desembrulhar(t)[0]))
            for t in tipos_por_coluna.get(nome_atual, [])
        }
        if len(tipos_vistos) > 1:
            c.revisar.append(
                "tipo varia entre arquivos do dataset: "
                + ", ".join(sorted(tipos_vistos))
            )
        colunas.append(c)
    _resolver_nomes(colunas, nomes_mod)
    for c in colunas:
        _checar_esperado(c, nomes_mod)
        _unidade(c)
    proposta = PropostaDataset(
        fonte=fonte,
        dataset_id=dataset_id,
        arquivo=recente,
        colunas=colunas,
        toml="",
        linhas_amostradas=amostra.linhas_amostradas,
        linhas_total=amostra.linhas_total,
        avisos=avisos,
    )
    proposta.toml = renderizar_toml(proposta, lake, particoes, reservadas)
    # o rascunho tem de ser um contrato válido: falha aqui é bug desta função
    DataContract.from_toml(proposta.toml).check_definition()
    return proposta


# --- TOML -------------------------------------------------------------------------


def _lit(valor: Any) -> str:
    if isinstance(valor, bool):
        return "true" if valor else "false"
    if isinstance(valor, list):
        return "[" + ", ".join(_lit(v) for v in valor) + "]"
    if isinstance(valor, str):
        return json.dumps(valor, ensure_ascii=False)
    return repr(valor)


def _comentario(texto: str) -> str:
    return " ".join(texto.split())[:300]


def renderizar_toml(
    p: PropostaDataset,
    lake: Path,
    particoes: Sequence[str] = (),
    reservadas: Sequence[str] = (),
) -> str:
    """O texto do rascunho: cabeçalho, ``[dataset]`` e uma ``[[coluna]]`` por coluna."""
    try:
        origem = str(p.arquivo.relative_to(lake)) if p.arquivo else "-"
    except ValueError:  # pragma: no cover - arquivo fora do lake
        origem = str(p.arquivo)
    linhas = [
        "# RASCUNHO GERADO — revisar antes de usar",
        f"# gerado por `quantilica lake propor-contrato` ({p.fonte}/{p.dataset_id})",
        f"# arquivo amostrado: {origem}",
        f"# linhas lidas: {p.linhas_amostradas} de {p.linhas_total}",
        "# cada coluna traz o motivo das decisões e, em `# REVISAR`, as dúvidas",
        "# preencha as descrições, confira nomes, tipos e sentinelas e só então use",
    ]
    if particoes:
        linhas.append(
            "# colunas de partição (vêm do caminho, fora do contrato): "
            + ", ".join(particoes)
        )
    if reservadas:
        linhas.append(
            "# colunas reservadas do motor (fora do contrato): " + ", ".join(reservadas)
        )
    linhas += [f"# AVISO: {a}" for a in p.avisos]
    linhas += [
        "",
        "[dataset]",
        f"id = {_lit(p.dataset_id)}",
        f"contract_version = {CONTRACT_VERSION}",
    ]
    for c in p.colunas:
        linhas.append("")
        linhas += [f"# {_comentario(m)}" for m in c.motivos]
        linhas += [f"# REVISAR {_comentario(r)}" for r in c.revisar]
        linhas += ["[[coluna]]", f"nome = {_lit(c.nome)}"]
        if c.nome_na_fonte:
            linhas.append(f"nome_na_fonte = {_lit(c.nome_na_fonte)}")
        linhas.append(f"tipo = {_lit(c.tipo)}")
        if c.formato:
            linhas.append(f"formato = {_lit(c.formato)}")
        if c.separador_decimal:
            linhas.append(f"separador_decimal = {_lit(c.separador_decimal)}")
        if c.sentinelas:
            linhas.append(f"sentinelas = {_lit(c.sentinelas)}")
        if c.verdadeiro:
            linhas.append(f"verdadeiro = {_lit(c.verdadeiro)}")
            linhas.append(f"falso = {_lit(c.falso)}")
        linhas.append('descricao = ""')
        if c.unidade:
            linhas.append(f"unidade = {_lit(c.unidade)}")
    return "\n".join(linhas) + "\n"


def gravar_rascunho(p: PropostaDataset, destino: Path) -> tuple[Path, Path]:
    """Grava ``<destino>/<id>.columns.toml`` e ``<id>.renomeacoes.json``."""
    destino.mkdir(parents=True, exist_ok=True)
    toml = destino / f"{p.dataset_id}.columns.toml"
    renomes = destino / f"{p.dataset_id}.renomeacoes.json"
    toml.write_text(p.toml, encoding="utf-8")
    renomes.write_text(p.renomeacoes_json, encoding="utf-8")
    return toml, renomes
