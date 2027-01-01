"""Inferência do tipo de uma coluna a partir dos valores."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field

from quantilica.cli._lake.contrato_nomes import (
    _ascii_minusculo,
    _e_medida,
    _sugere_competencia,
    _sugere_data,
    _sugere_valor,
    _tokens,
)
from quantilica.cli._lake.contrato_valores import (
    _RX_DEC_PONTO,
    _RX_DEC_VIRGULA,
    _RX_MES_ANO,
    _fora_do_formato,
    _ok_aaaamm,
    _ok_decimal_ponto_ou_inteiro,
    _ok_decimal_virgula_ou_inteiro,
    _ok_dmy,
    _ok_dmy_ts,
    _ok_inteiro,
    _ok_iso_ts,
    _ok_mmm_aaaa,
    _ok_ymd,
    _ok_ymd8,
    _tem_fuso,
)

TOLERANCIA = 0.001
"""Fração de valores fora do formato que ainda deixa o tipo ser proposto."""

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

# domínios booleanos (valores sem caixa e sem acento) -> (verdadeiro, falso) canônicos
_DOMINIOS_BOOL: tuple[tuple[frozenset[str], tuple[str, str]], ...] = (
    (frozenset({"s", "n"}), ("S", "N")),
    (frozenset({"sim", "nao"}), ("Sim", "Não")),
    (frozenset({"0", "1"}), ("1", "0")),
    (frozenset({"true", "false"}), ("true", "false")),
)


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


# ``__module__`` continua o do módulo de onde vieram.
for _objeto in (
    _Inferencia,
    _lista_curta,
    _inferir_bool,
    _inferir_data,
    _casas_decimais,
    _inferir_numero,
    _separar_sentinelas,
    _tipar,
):
    _objeto.__module__ = "quantilica.cli.lake_contrato"
del _objeto
