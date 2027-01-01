"""Formatos reconhecidos nos valores de texto de uma coluna."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from datetime import date

from quantilica.cli._lake.contrato_nomes import _ascii_minusculo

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


# ``__module__`` continua o do módulo de onde vieram.
for _objeto in (
    _data_valida,
    _ano_plausivel,
    _ok_dmy,
    _ok_ymd,
    _ok_ymd8,
    _ok_aaaamm,
    _ok_mmm_aaaa,
    _ok_iso_ts,
    _ok_dmy_ts,
    _tem_fuso,
    _sem_zero_a_esquerda,
    _ok_inteiro,
    _ok_decimal_virgula_ou_inteiro,
    _ok_decimal_ponto_ou_inteiro,
    _fora_do_formato,
):
    _objeto.__module__ = "quantilica.cli.lake_contrato"
del _objeto
