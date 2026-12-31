"""Domínios do lake: rotulagem (``lake rotular``) e checagem da auditoria.

Um *domínio* é uma tabela de códigos e rótulos guardada no próprio lake
(``<fonte>/dominio-<x>/``, uma linha por código)::

    tabela, tipo_tabela, codigo, rotulo, sequencia, nivel, ignorado,
    data_inicio_vigencia, data_fim_vigencia, arquivo_origem

O dataset ``dominio-colunas`` da fonte diz qual domínio vale para cada coluna
codificada de cada dataset::

    dataset, coluna, nome_na_fonte, dominio_dataset, dominio_tabela,
    tipo_tabela, posicao, tamanho, principal

Este módulo lê esses dois formatos (só lê o lake) e depende do DuckDB, que o
``quantilica-analytics`` (extra ``lake``) já traz. Nada é importado na carga do
módulo além da biblioteca padrão.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

DOMINIO_COLUNAS = "dominio-colunas"
"""Dataset (na fonte) com o vínculo coluna -> domínio."""
SUFIXO_ROTULO = "_rotulo"
"""Sufixo da coluna de rótulo do domínio principal (``sexo`` -> ``sexo_rotulo``)."""
TIPO_ROTULO = "rotulo"
TIPO_AGRUPAMENTO = "agrupamento"
LIMITE_TELA = 20
"""Linhas mostradas na tela quando não há ``--saida`` nem ``--limite``."""
CATEGORIA_AUDITORIA = "dominio_inexistente"

_REF = re.compile(r"^(?P<dataset>[^/]+)/(?P<tabela>[^/]+)$")


class DominioErro(ValueError):
    """Erro de uso ou de dados dos domínios, com mensagem para o usuário."""


# --- leitura do lake --------------------------------------------------------------


def parquets_do_dataset(pasta: Path) -> list[Path]:
    """Parquets de um dataset (recursivo, sem pastas ocultas), em ordem."""
    return sorted(
        p
        for p in pasta.rglob("*.parquet")
        if not any(parte.startswith(".") for parte in p.relative_to(pasta).parts)
    )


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


def _conexao() -> Any:
    try:
        import duckdb  # pyright: ignore[reportMissingImports]
    except ImportError as exc:  # pragma: no cover - o extra lake traz o duckdb
        raise DominioErro(f"requer o duckdb ({exc})") from None
    return duckdb.connect(":memory:")


def _arquivos_ou_erro(lake: Path, fonte: str, dataset: str) -> list[Path]:
    pasta = lake / fonte / dataset
    if not pasta.is_dir():
        raise DominioErro(f"o dataset {fonte}/{dataset} não existe em {lake}")
    arquivos = parquets_do_dataset(pasta)
    if not arquivos:
        raise DominioErro(f"o dataset {fonte}/{dataset} não tem Parquet em {lake}")
    return arquivos


# --- rotulagem --------------------------------------------------------------------


@dataclass(frozen=True)
class Vinculo:
    """Uma linha de ``dominio-colunas``: a coluna ``coluna`` usa ``dominio_*``."""

    coluna: str
    dominio_dataset: str
    dominio_tabela: str
    tipo_tabela: str | None
    posicao: int | None
    tamanho: int | None
    principal: bool

    @property
    def nome_rotulo(self) -> str:
        """Nome da coluna de rótulo: ``<coluna>_rotulo`` para o domínio principal;
        ``<coluna>_<tabela>`` para os não principais."""
        if self.principal:
            return f"{self.coluna}{SUFIXO_ROTULO}"
        return f"{self.coluna}_{self.dominio_tabela}"


@dataclass
class Rotulagem:
    """Resultado de :func:`preparar`: a consulta pronta e o que ela junta."""

    sql: str
    vinculos: list[Vinculo]
    colunas_rotulo: list[str]
    sem_rotulo_sql: str
    colunas_saida: list[str] = field(default_factory=list)
    avisos: list[str] = field(default_factory=list)


def ler_vinculos(lake: Path, fonte: str, dataset: str) -> list[Vinculo]:
    """Vínculos coluna -> domínio do ``dataset`` lidos de ``dominio-colunas``."""
    arquivos = _arquivos_ou_erro(lake, fonte, DOMINIO_COLUNAS)
    con = _conexao()
    try:
        cols = {
            r[0]
            for r in con.execute(
                f"DESCRIBE SELECT * FROM {_leitura(arquivos)}"
            ).fetchall()
        }
        faltam = {"dataset", "coluna", "dominio_dataset", "dominio_tabela"} - cols
        if faltam:
            raise DominioErro(
                f"{fonte}/{DOMINIO_COLUNAS} sem as colunas {', '.join(sorted(faltam))}"
            )

        def opcional(nome: str, padrao: str) -> str:
            return _ident(nome) if nome in cols else padrao

        principal = opcional("principal", "TRUE")
        tipo = opcional("tipo_tabela", "NULL")
        linhas = con.execute(
            f"SELECT coluna, dominio_dataset, dominio_tabela, {tipo}, "
            f"{opcional('posicao', 'NULL')}, {opcional('tamanho', 'NULL')}, "
            f"{principal} FROM {_leitura(arquivos)} WHERE dataset = ? "
            f"ORDER BY coluna, {principal} DESC NULLS LAST, dominio_tabela",
            [dataset],
        ).fetchall()
    finally:
        con.close()
    return [
        Vinculo(
            coluna=str(c),
            dominio_dataset=str(dd),
            dominio_tabela=str(dt),
            tipo_tabela=str(tt) if tt is not None else None,
            posicao=int(p) if p is not None else None,
            tamanho=int(t) if t is not None else None,
            principal=bool(pr) if pr is not None else True,
        )
        for c, dd, dt, tt, p, t, pr in linhas
    ]


def _fim_corrente(arquivos: Sequence[Path], tabela: str) -> date | None:
    """Fim da vigência mais recente de uma tabela encerrada; ``None`` se há vigente."""
    con = _conexao()
    try:
        linha = con.execute(
            "SELECT count(*) FILTER (WHERE data_fim_vigencia IS NULL), "
            f"max(data_fim_vigencia) FROM {_leitura(arquivos)} "
            f"WHERE tabela = {_lit(tabela)}"
        ).fetchone()
    finally:
        con.close()
    return linha[1] if linha and not linha[0] else None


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


ESQUEMA_DOMINIO = (
    "tabela",
    "tipo_tabela",
    "codigo",
    "rotulo",
    "nivel",
    "data_inicio_vigencia",
    "data_fim_vigencia",
)
"""Colunas mínimas de um dataset no esquema de domínio (ADR de 25/12/2026)."""


def esquema_do_dominio(
    lake: Path, fonte: str, dataset: str
) -> tuple[list[str], set[str]]:
    """``(colunas do esquema de domínio que faltam, tabelas presentes)``.

    As tabelas só são lidas quando a coluna ``tabela`` existe. Levanta
    :class:`DominioErro` se o dataset não existe na fonte.
    """
    arquivos = _arquivos_ou_erro(lake, fonte, dataset)
    con = _conexao()
    try:
        cols = {
            r[0]
            for r in con.execute(
                f"DESCRIBE SELECT * FROM {_leitura(arquivos)}"
            ).fetchall()
        }
        faltam = [c for c in ESQUEMA_DOMINIO if c not in cols]
        tabelas: set[str] = set()
        if "tabela" in cols:
            tabelas = {
                str(r[0])
                for r in con.execute(
                    f"SELECT DISTINCT tabela FROM {_leitura(arquivos)} "
                    "WHERE tabela IS NOT NULL"
                ).fetchall()
            }
        return faltam, tabelas
    finally:
        con.close()


def _arquivos_do_dominio(lake: Path, fonte: str, v: Vinculo) -> list[Path]:
    """Parquets do domínio de ``v``, depois de conferir esquema e tabela."""
    alvo = f"{fonte}/{v.dominio_dataset}/{v.dominio_tabela}"
    quem = f"{DOMINIO_COLUNAS}: a coluna {v.coluna!r} aponta para {alvo}"
    try:
        faltam, tabelas = esquema_do_dominio(lake, fonte, v.dominio_dataset)
    except DominioErro:
        raise DominioErro(
            f"{quem}, mas o dataset {fonte}/{v.dominio_dataset} não existe no lake "
            "(domínio de outra fonte ou dataset fora do esquema de domínio)"
        ) from None
    if faltam:
        raise DominioErro(
            f"{quem}, mas {fonte}/{v.dominio_dataset} não está no esquema de "
            f"domínio (faltam as colunas: {', '.join(faltam)})"
        )
    if v.dominio_tabela not in tabelas:
        raise DominioErro(
            f"{quem}, mas a tabela {v.dominio_tabela!r} não existe em "
            f"{fonte}/{v.dominio_dataset}"
        )
    return parquets_do_dataset(lake / fonte / v.dominio_dataset)


def _consulta_escalar(
    arquivos: Sequence[Path], tabela: str, expressao: str
) -> int | None:
    con = _conexao()
    try:
        consulta = (
            f"SELECT {expressao} FROM {_leitura(arquivos)} "
            f"WHERE tabela = {_lit(tabela)}"
        )
        linha = con.execute(consulta).fetchone()
    finally:
        con.close()
    return int(linha[0]) if linha and linha[0] is not None else None


def _filtro_particoes(particoes: Sequence[str], colunas: set[str]) -> str:
    """``chave=valor`` (valores separados por vírgula valem como "um destes")."""
    por_chave: dict[str, list[str]] = {}
    for item in particoes:
        chave, sep, valores = item.partition("=")
        chave = chave.strip()
        if not sep or not chave or not valores.strip():
            raise DominioErro(
                f"--particao {item!r} inválido: use chave=valor (ex.: ano=2024)"
            )
        if chave not in colunas:
            raise DominioErro(
                f"--particao: o dataset não tem a coluna {chave!r} "
                f"(colunas: {', '.join(sorted(colunas))})"
            )
        por_chave.setdefault(chave, []).extend(
            v.strip() for v in valores.split(",") if v.strip()
        )
    return " AND ".join(
        f"CAST({_ident(chave)} AS VARCHAR) IN ({', '.join(_lit(v) for v in valores)})"
        for chave, valores in por_chave.items()
    )


def _escolher_vinculos(
    vinculos: list[Vinculo],
    esquema: list[str],
    colunas: Sequence[str] | None,
    agrupamentos: bool,
    dataset: str,
) -> list[Vinculo]:
    """Vínculos que valem: os principais (todos, com ``agrupamentos``), nas colunas
    pedidas e que existem no dataset."""
    if not agrupamentos:
        vinculos = [v for v in vinculos if v.principal]
    if colunas:
        pedidas = list(dict.fromkeys(colunas))
        desconhecidas = [c for c in pedidas if c not in esquema]
        if desconhecidas:
            raise DominioErro(
                f"coluna(s) fora do dataset {dataset}: {', '.join(desconhecidas)}"
            )
        sem_dominio = {c for c in pedidas if c not in {v.coluna for v in vinculos}}
        if sem_dominio:
            raise DominioErro(
                f"sem domínio para: {', '.join(sorted(sem_dominio))}; "
                f"veja {DOMINIO_COLUNAS}"
                + ("" if agrupamentos else " (não principais só com --agrupamentos)")
            )
        vinculos = [v for v in vinculos if v.coluna in pedidas]
    vinculos = [v for v in vinculos if v.coluna in esquema]
    if not vinculos:
        raise DominioErro(
            f"nenhuma coluna de {dataset} tem domínio no {DOMINIO_COLUNAS}"
        )
    return vinculos


#: Formato do código de período pelo comprimento, para casar com coluna de data.
_FORMATO_PERIODO = {4: "%Y", 6: "%Y%m", 8: "%Y%m%d"}


def _expressao_codigo(
    v: Vinculo, arquivos: Sequence[Path], alias: str, tipo: str = "VARCHAR"
) -> str:
    """Código da linha: a coluna inteira ou a parte ``posicao``/``tamanho``.

    Coluna de data (``tipo`` do DuckDB) vira o período como a tabela o escreve
    (``202208``), pelo comprimento do ``codigo``; com ``posicao``, ``AAAAMMDD``.

    Com ``posicao`` e sem ``tamanho``, o tamanho é o comprimento máximo do
    ``codigo`` da tabela de domínio (e não "até o fim do valor").
    """
    valor = f"CAST({alias}.{_ident(v.coluna)} AS VARCHAR)"
    if tipo == "DATE" or tipo.startswith("TIMESTAMP"):
        largura = 8
        if v.posicao is None and v.tamanho is None:
            largura = _consulta_escalar(
                arquivos, v.dominio_tabela, "max(length(trim(codigo)))"
            )
        if (formato := _FORMATO_PERIODO.get(largura or 0)) is not None:
            valor = f"strftime({alias}.{_ident(v.coluna)}, {_lit(formato)})"
    if v.posicao is None and v.tamanho is None:
        return f"trim({valor})"
    tamanho = v.tamanho
    if tamanho is None:
        tamanho = _consulta_escalar(
            arquivos, v.dominio_tabela, "max(length(trim(codigo)))"
        )
    inicio = v.posicao or 1
    if tamanho is None:
        return f"trim(substr({valor}, {inicio}))"
    return f"trim(substr({valor}, {inicio}, {tamanho}))"


def preparar(  # noqa: PLR0913
    lake: Path,
    fonte: str,
    dataset: str,
    *,
    colunas: Sequence[str] | None = None,
    agrupamentos: bool = False,
    referencia: date | None = None,
    particoes: Sequence[str] = (),
    limite: int | None = None,
    niveis: bool = False,
    data_da_linha: str | None = None,
) -> Rotulagem:
    """Monta a consulta que devolve o dataset com os rótulos juntados.

    O código original permanece; o rótulo entra numa coluna nova logo depois dele
    (``Vinculo.nome_rotulo``), o do nível mais específico da tabela. Com ``niveis``
    entram também ``<rótulo>_n<k>``, um por nível. Código sem rótulo fica com rótulo
    nulo. A saída tem sempre o número de linhas da entrada.
    """
    if data_da_linha is not None and referencia is not None:
        raise DominioErro(
            "--data-da-linha e --data-referencia não combinam: escolha uma"
        )
    dados = _arquivos_ou_erro(lake, fonte, dataset)
    vinculos = ler_vinculos(lake, fonte, dataset)
    if not vinculos:
        raise DominioErro(
            f"{fonte}/{DOMINIO_COLUNAS} não tem coluna codificada de {dataset!r}"
        )
    con = _conexao()
    try:
        tipos = {
            r[0]: str(r[1])
            for r in con.execute(f"DESCRIBE SELECT * FROM {_leitura(dados)}").fetchall()
        }
        esquema = list(tipos)
    finally:
        con.close()
    if data_da_linha is not None and data_da_linha not in esquema:
        raise DominioErro(
            f"--data-da-linha: o dataset não tem a coluna {data_da_linha!r}"
        )
    vinculos = _escolher_vinculos(vinculos, esquema, colunas, agrupamentos, dataset)
    # esquema, tabela e arquivos de cada domínio, antes de montar qualquer SQL
    arquivos_de = [_arquivos_do_dominio(lake, fonte, v) for v in vinculos]
    fins = [
        _fim_corrente(a, v.dominio_tabela) if referencia is None else None
        for v, a in zip(vinculos, arquivos_de, strict=True)
    ]
    quando = " nas linhas sem data" if data_da_linha is not None else ""
    avisos = [
        f"{v.dominio_dataset}/{v.dominio_tabela} não tem linhas vigentes: vale a "
        f"última vigência, até {fim.isoformat()}{quando}"
        for v, fim in zip(vinculos, fins, strict=True)
        if fim is not None
    ]
    maximos = [
        (_consulta_escalar(a, v.dominio_tabela, "max(coalesce(nivel, 0))") or 0)
        if niveis
        else None
        for v, a in zip(vinculos, arquivos_de, strict=True)
    ]
    extras = [
        [f"{v.nome_rotulo}_n{k}" for k in range((m or 0) + 1)] if m is not None else []
        for v, m in zip(vinculos, maximos, strict=True)
    ]
    nomes = [v.nome_rotulo for v in vinculos]
    todos = nomes + [n for grupo in extras for n in grupo]
    duplicados = sorted({n for n in todos if todos.count(n) > 1})
    colidem = sorted(set(todos) & set(esquema))
    if duplicados or colidem:
        raise DominioErro(
            "nome de coluna de rótulo repetido ou já existente no dataset: "
            + ", ".join(duplicados + colidem)
        )

    filtro = _filtro_particoes(particoes, set(esquema)) if particoes else ""
    base = f"SELECT * FROM {_leitura(dados)}"
    if filtro:
        base += f" WHERE {filtro}"
    if limite is not None:
        base += f" LIMIT {int(limite)}"

    juncoes: list[str] = []
    expressoes: dict[int, list[tuple[str, str]]] = {}  # i -> [(nome, expressão)]
    for i, v in enumerate(vinculos):
        codigo = _expressao_codigo(v, arquivos_de[i], "d", tipos[v.coluna])
        m = maximos[i]
        fim = fins[i]
        if data_da_linha is None:
            sub = _subconsulta_dominio(arquivos_de[i], v, referencia, m, fim)
            juncoes.append(f"LEFT JOIN ({sub}) AS r{i} ON {codigo} = r{i}.codigo")
            pares = [(v.nome_rotulo, f"r{i}.rotulo")]
            pares += [
                (f"{v.nome_rotulo}_n{k}", f"r{i}.n{k}")
                for k in range((m or 0) + 1)
                if m is not None
            ]
        else:
            pares = [
                (
                    v.nome_rotulo,
                    _rotulo_da_linha(
                        arquivos_de[i], v, codigo, data_da_linha, None, fim
                    ),
                )
            ]
            if m is not None:
                pares += [
                    (
                        f"{v.nome_rotulo}_n{k}",
                        _rotulo_da_linha(
                            arquivos_de[i], v, codigo, data_da_linha, k, fim
                        ),
                    )
                    for k in range(m + 1)
                ]
        expressoes[i] = pares
    por_coluna: dict[str, list[int]] = {}
    for i, v in enumerate(vinculos):
        por_coluna.setdefault(v.coluna, []).append(i)
    selecao: list[str] = []
    saida: list[str] = []
    for nome in esquema:
        selecao.append(f"d.{_ident(nome)}")
        saida.append(nome)
        for i in por_coluna.get(nome, []):
            for rotulo, expressao in expressoes[i]:
                selecao.append(f"{expressao} AS {_ident(rotulo)}")
                saida.append(rotulo)
    sql = f"SELECT {', '.join(selecao)} FROM ({base}) AS d " + " ".join(juncoes)
    contagens = []
    for i, v in enumerate(vinculos):
        codigo = _expressao_codigo(v, arquivos_de[i], "t", tipos[v.coluna])
        contagens.append(
            f"count(*) FILTER (WHERE nullif({codigo}, '') IS NOT NULL "
            f"AND t.{_ident(v.nome_rotulo)} IS NULL), "
            f"count(*) FILTER (WHERE nullif({codigo}, '') IS NOT NULL)"
        )
    sem_rotulo_sql = f"SELECT {', '.join(contagens)} FROM ({sql}) AS t"
    return Rotulagem(
        sql=sql,
        vinculos=vinculos,
        colunas_rotulo=nomes,
        sem_rotulo_sql=sem_rotulo_sql,
        colunas_saida=saida,
        avisos=avisos,
    )


def contar_sem_rotulo(r: Rotulagem) -> dict[str, tuple[int, int]]:
    """Por coluna de rótulo: ``(códigos sem rótulo, códigos não vazios)``."""
    con = _conexao()
    try:
        linha = con.execute(r.sem_rotulo_sql).fetchone() or ()
    finally:
        con.close()
    return {
        nome: (int(linha[2 * i] or 0), int(linha[2 * i + 1] or 0))
        for i, nome in enumerate(r.colunas_rotulo)
    }


def executar(
    r: Rotulagem, destino: Path | None = None, formato: str = "parquet"
) -> Any:
    """Grava o resultado em ``destino`` (Parquet ou CSV) ou devolve as linhas."""
    con = _conexao()
    try:
        if destino is None:
            cursor = con.execute(r.sql)
            nomes = [d[0] for d in cursor.description]
            return nomes, cursor.fetchall()
        opcoes = (
            "FORMAT parquet, COMPRESSION zstd"
            if formato == "parquet"
            else ("FORMAT csv, HEADER true")
        )
        con.execute(f"COPY ({r.sql}) TO {_lit(str(destino))} ({opcoes})")
        return None
    finally:
        con.close()


# --- auditoria --------------------------------------------------------------------


@dataclass(frozen=True)
class Referencia:
    """Um ``dominio`` (ou item de ``dominios_agrupamento``) declarado num contrato."""

    dataset: str
    coluna: str
    chave: str
    ref: str


def referencias_do_contrato(texto: str) -> tuple[str | None, list[Referencia]]:
    """``(id do dataset, referências de domínio)`` de um contrato TOML.

    Lê só o TOML (independe da versão do ``quantilica-analytics``): as chaves
    ``dominio`` e ``dominios_agrupamento`` de cada ``[[coluna]]``.
    """
    dados = tomllib.loads(texto)
    bloco = dados.get("dataset")
    dataset_id = bloco.get("id") if isinstance(bloco, dict) else None
    if not isinstance(dataset_id, str):
        return None, []
    refs: list[Referencia] = []
    for coluna in dados.get("coluna") or []:
        if not isinstance(coluna, dict):
            continue
        nome = str(coluna.get("nome", "?"))
        if isinstance(coluna.get("dominio"), str):
            refs.append(Referencia(dataset_id, nome, "dominio", coluna["dominio"]))
        extras = coluna.get("dominios_agrupamento")
        if isinstance(extras, list):
            refs.extend(
                Referencia(dataset_id, nome, "dominios_agrupamento", item)
                for item in extras
                if isinstance(item, str)
            )
    return dataset_id, refs


def contratos_em(caminho: Path) -> list[Path]:
    """Contratos de um arquivo, de uma pasta ou de um repositório de fetcher."""
    if caminho.is_file():
        return [caminho]
    achados = sorted(caminho.glob("*.columns.toml"))
    achados += sorted(caminho.glob("src/*/contratos/*.columns.toml"))
    return achados


def contratos_do_conversor(conversor: Any) -> list[tuple[str, Path]]:
    """Contratos ``contratos/*.columns.toml`` do pacote que define o conversor."""
    import importlib.resources as recursos

    modulo = getattr(conversor, "__module__", None) or getattr(
        type(conversor), "__module__", ""
    )
    pacote = modulo.split(".")[0] if modulo else ""
    if not pacote:
        return []
    try:
        pasta = recursos.files(pacote) / "contratos"
        if not pasta.is_dir():
            return []
        return [
            (item.name, Path(str(item)))
            for item in sorted(pasta.iterdir(), key=lambda i: i.name)
            if item.name.endswith(".columns.toml")
        ]
    except (ModuleNotFoundError, OSError, TypeError):
        return []


@dataclass(frozen=True)
class AchadoDominio:
    """Um domínio declarado que não existe no lake."""

    fonte: str
    dataset: str
    coluna: str
    chave: str
    ref: str
    motivo: str

    @property
    def mensagem(self) -> str:
        return f"coluna {self.coluna}: {self.chave} = {self.ref!r}: {self.motivo}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": CATEGORIA_AUDITORIA,
            "source": self.fonte,
            "dataset": self.dataset,
            "path": f"{self.fonte}/{self.dataset}",
            "message": self.mensagem,
        }


def conferir_referencias(
    lake: Path, fonte: str, refs: Iterable[Referencia]
) -> list[AchadoDominio]:
    """Acusa a referência cujo dataset ou tabela de domínio não existe em ``fonte``,
    ou cujo dataset não está no esquema de domínio (:data:`ESQUEMA_DOMINIO`)."""
    cache: dict[str, tuple[list[str], set[str]] | None] = {}
    achados: list[AchadoDominio] = []

    def achado(r: Referencia, motivo: str) -> None:
        achados.append(
            AchadoDominio(fonte, r.dataset, r.coluna, r.chave, r.ref, motivo)
        )

    for r in refs:
        m = _REF.match(r.ref)
        if not m:
            achado(r, "formato inválido (esperado '<dataset>/<tabela>')")
            continue
        dataset, tabela = m["dataset"], m["tabela"]
        if dataset not in cache:
            try:
                cache[dataset] = esquema_do_dominio(lake, fonte, dataset)
            except DominioErro:
                cache[dataset] = None
        achou = cache[dataset]
        if achou is None:
            achado(r, f"o dataset {fonte}/{dataset} não existe no lake")
        elif achou[0]:
            achado(
                r,
                f"{fonte}/{dataset} não está no esquema de domínio "
                f"(faltam as colunas: {', '.join(achou[0])})",
            )
        elif tabela not in achou[1]:
            achado(r, f"a tabela {tabela!r} não existe em {fonte}/{dataset}")
    return achados
