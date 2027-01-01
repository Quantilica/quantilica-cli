"""Trechos de SQL do ``lake rotular``."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from quantilica.cli.lake_dominios import Vinculo


def _sql_lista(arquivos: Sequence[Path]) -> str:
    return "[" + ", ".join(_lit(str(a)) for a in arquivos) + "]"


def _lit(valor: str) -> str:
    return "'" + valor.replace("'", "''") + "'"


def _ident(nome: str) -> str:
    return '"' + nome.replace('"', '""') + '"'


def _leitura(arquivos: Sequence[Path]) -> str:
    return (
        f"read_parquet({_sql_lista(arquivos)}, hive_partitioning = true, "
        "union_by_name = true)"
    )


def _sem_referencia(fim: date | None) -> str:
    """Filtro das linhas correntes: sem fim ou, na tabela encerrada, as do último."""
    if fim is None:
        return "data_fim_vigencia IS NULL"
    return f"data_fim_vigencia = DATE {_lit(fim.isoformat())}"


def _filtro_vigencia(referencia: date | None, fim: date | None = None) -> str:
    if referencia is None:
        return _sem_referencia(fim)
    d = f"DATE {_lit(referencia.isoformat())}"
    return (
        f"(data_inicio_vigencia IS NULL OR data_inicio_vigencia <= {d}) "
        f"AND (data_fim_vigencia IS NULL OR data_fim_vigencia >= {d})"
    )


def _vigencia_da_linha(coluna: str, fim: date | None = None) -> str:
    """Vigência pela data da coluna ``coluna`` da linha de dados (alias ``d``)."""
    dt = f"TRY_CAST(d.{_ident(coluna)} AS DATE)"
    return (
        f"CASE WHEN {dt} IS NULL THEN {_sem_referencia(fim)} ELSE "
        f"(data_inicio_vigencia IS NULL OR data_inicio_vigencia <= {dt}) "
        f"AND (data_fim_vigencia IS NULL OR data_fim_vigencia >= {dt}) END"
    )


def _subconsulta_dominio(
    arquivos: Sequence[Path],
    v: Vinculo,
    referencia: date | None,
    niveis: int | None,
    fim: date | None = None,
) -> str:
    """Um rótulo por código: o do maior ``nivel`` entre as linhas vigentes.

    Em cada nível vale a linha de início de vigência mais recente. Com ``niveis``
    (o maior nível da tabela) sai também uma coluna ``n<k>`` por nível.
    """
    extras = "".join(
        f", max(rotulo) FILTER (WHERE nivel = {k}) AS n{k}"
        for k in range(niveis + 1 if niveis is not None else 0)
    )
    return (
        f"SELECT codigo, arg_max(rotulo, nivel) AS rotulo{extras} FROM ("
        "SELECT trim(codigo) AS codigo, coalesce(nivel, 0) AS nivel, rotulo, "
        "ROW_NUMBER() OVER ("
        "PARTITION BY trim(codigo), coalesce(nivel, 0) "
        "ORDER BY data_inicio_vigencia DESC NULLS LAST, sequencia NULLS LAST"
        f") AS _n FROM {_leitura(arquivos)} "
        f"WHERE tabela = {_lit(v.dominio_tabela)} "
        f"AND {_filtro_vigencia(referencia, fim)}"
        ") WHERE _n = 1 GROUP BY codigo"
    )


def _rotulo_da_linha(
    arquivos: Sequence[Path],
    v: Vinculo,
    codigo: str,
    coluna_data: str,
    nivel: int | None,
    fim: date | None = None,
) -> str:
    """Rótulo por subconsulta correlacionada (vigência pela data da linha)."""
    onde_nivel = f"AND coalesce(nivel, 0) = {nivel} " if nivel is not None else ""
    return (
        f"(SELECT rotulo FROM {_leitura(arquivos)} "
        f"WHERE tabela = {_lit(v.dominio_tabela)} AND trim(codigo) = {codigo} "
        f"{onde_nivel}AND {_vigencia_da_linha(coluna_data, fim)} "
        "ORDER BY coalesce(nivel, 0) DESC, data_inicio_vigencia DESC NULLS LAST, "
        "sequencia NULLS LAST LIMIT 1)"
    )


# ``__module__`` continua o do módulo de onde vieram.
for _objeto in (
    _sql_lista,
    _lit,
    _ident,
    _leitura,
    _sem_referencia,
    _filtro_vigencia,
    _vigencia_da_linha,
    _subconsulta_dominio,
    _rotulo_da_linha,
):
    _objeto.__module__ = "quantilica.cli.lake_dominios"
del _objeto
