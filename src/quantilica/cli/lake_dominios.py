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
        import duckdb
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
    tipo_tabela: str
    posicao: int | None
    tamanho: int | None
    principal: bool

    @property
    def nome_rotulo(self) -> str:
        """Nome da coluna de rótulo: ``<coluna>_rotulo`` para o domínio principal."""
        if self.principal and self.tipo_tabela == TIPO_ROTULO:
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
        faltam = {
            "dataset",
            "coluna",
            "dominio_dataset",
            "dominio_tabela",
            "tipo_tabela",
        } - cols
        if faltam:
            raise DominioErro(
                f"{fonte}/{DOMINIO_COLUNAS} sem as colunas {', '.join(sorted(faltam))}"
            )

        def opcional(nome: str, padrao: str) -> str:
            return _ident(nome) if nome in cols else padrao

        principal = opcional("principal", "TRUE")
        linhas = con.execute(
            f"SELECT coluna, dominio_dataset, dominio_tabela, tipo_tabela, "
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
            tipo_tabela=str(tt),
            posicao=int(p) if p is not None else None,
            tamanho=int(t) if t is not None else None,
            principal=bool(pr) if pr is not None else True,
        )
        for c, dd, dt, tt, p, t, pr in linhas
    ]


def _filtro_vigencia(referencia: date | None) -> str:
    if referencia is None:
        return "data_fim_vigencia IS NULL"
    d = f"DATE {_lit(referencia.isoformat())}"
    return (
        f"(data_inicio_vigencia IS NULL OR data_inicio_vigencia <= {d}) "
        f"AND (data_fim_vigencia IS NULL OR data_fim_vigencia >= {d})"
    )


def _subconsulta_dominio(
    arquivos: Sequence[Path], v: Vinculo, referencia: date | None
) -> str:
    """Um rótulo por código: entre as linhas vigentes, a de início mais recente."""
    return (
        "SELECT codigo, rotulo FROM ("
        "SELECT trim(codigo) AS codigo, rotulo, ROW_NUMBER() OVER ("
        "PARTITION BY trim(codigo) "
        "ORDER BY data_inicio_vigencia DESC NULLS LAST, sequencia NULLS LAST"
        f") AS _n FROM {_leitura(arquivos)} "
        f"WHERE tabela = {_lit(v.dominio_tabela)} "
        f"AND tipo_tabela = {_lit(v.tipo_tabela)} AND {_filtro_vigencia(referencia)}"
        ") WHERE _n = 1"
    )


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
    """Vínculos que valem: tipo de tabela pedido, colunas pedidas e existentes."""
    if not agrupamentos:
        vinculos = [v for v in vinculos if v.tipo_tabela == TIPO_ROTULO]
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
                "sem domínio (do tipo pedido) para: "
                f"{', '.join(sorted(sem_dominio))}; veja {DOMINIO_COLUNAS}"
                + ("" if agrupamentos else " (agrupamentos só com --agrupamentos)")
            )
        vinculos = [v for v in vinculos if v.coluna in pedidas]
    vinculos = [v for v in vinculos if v.coluna in esquema]
    if not vinculos:
        raise DominioErro(
            f"nenhuma coluna de {dataset} tem domínio do tipo pedido em "
            f"{DOMINIO_COLUNAS}"
        )
    return vinculos


def preparar(
    lake: Path,
    fonte: str,
    dataset: str,
    *,
    colunas: Sequence[str] | None = None,
    agrupamentos: bool = False,
    referencia: date | None = None,
    particoes: Sequence[str] = (),
    limite: int | None = None,
) -> Rotulagem:
    """Monta a consulta que devolve o dataset com os rótulos juntados.

    O código original permanece; o rótulo entra numa coluna nova logo depois dele
    (``Vinculo.nome_rotulo``). Código sem rótulo fica com rótulo nulo.
    """
    dados = _arquivos_ou_erro(lake, fonte, dataset)
    vinculos = ler_vinculos(lake, fonte, dataset)
    if not vinculos:
        raise DominioErro(
            f"{fonte}/{DOMINIO_COLUNAS} não tem coluna codificada de {dataset!r}"
        )
    con = _conexao()
    try:
        esquema = [
            r[0]
            for r in con.execute(f"DESCRIBE SELECT * FROM {_leitura(dados)}").fetchall()
        ]
    finally:
        con.close()
    vinculos = _escolher_vinculos(vinculos, esquema, colunas, agrupamentos, dataset)

    nomes = [v.nome_rotulo for v in vinculos]
    duplicados = sorted({n for n in nomes if nomes.count(n) > 1})
    colidem = sorted(set(nomes) & set(esquema))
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
    selecao: list[str] = []
    codigos: dict[str, str] = {}
    for i, v in enumerate(vinculos):
        dominio = _arquivos_ou_erro(lake, fonte, v.dominio_dataset)
        valor = f"CAST(d.{_ident(v.coluna)} AS VARCHAR)"
        if v.posicao is not None or v.tamanho is not None:
            inicio = v.posicao or 1
            valor = (
                f"substr({valor}, {inicio}, {v.tamanho})"
                if v.tamanho is not None
                else f"substr({valor}, {inicio})"
            )
        codigos[v.nome_rotulo] = f"trim({valor})"
        juncoes.append(
            f"LEFT JOIN ({_subconsulta_dominio(dominio, v, referencia)}) AS r{i} "
            f"ON trim({valor}) = r{i}.codigo"
        )
    por_coluna: dict[str, list[tuple[int, Vinculo]]] = {}
    for i, v in enumerate(vinculos):
        por_coluna.setdefault(v.coluna, []).append((i, v))
    saida: list[str] = []
    for nome in esquema:
        selecao.append(f"d.{_ident(nome)}")
        saida.append(nome)
        for i, v in por_coluna.get(nome, []):
            selecao.append(f"r{i}.rotulo AS {_ident(v.nome_rotulo)}")
            saida.append(v.nome_rotulo)
    corpo = f"FROM ({base}) AS d " + " ".join(juncoes)
    sql = f"SELECT {', '.join(selecao)} {corpo}"
    contagens = []
    for i, v in enumerate(vinculos):
        codigo = codigos[v.nome_rotulo]
        contagens.append(
            f"count(*) FILTER (WHERE nullif({codigo}, '') IS NOT NULL "
            f"AND r{i}.rotulo IS NULL) AS {_ident(v.nome_rotulo)}, "
            f"count(*) FILTER (WHERE nullif({codigo}, '') IS NOT NULL) "
            f"AS {_ident('_n_' + v.nome_rotulo)}"
        )
    sem_rotulo_sql = f"SELECT {', '.join(contagens)} {corpo}"
    return Rotulagem(
        sql=sql,
        vinculos=vinculos,
        colunas_rotulo=nomes,
        sem_rotulo_sql=sem_rotulo_sql,
        colunas_saida=saida,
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


def tabelas_do_dominio(lake: Path, fonte: str, dataset: str) -> set[str] | None:
    """Valores de ``tabela`` do dataset de domínio; ``None`` se não é um domínio."""
    arquivos = _arquivos_ou_erro(lake, fonte, dataset)
    con = _conexao()
    try:
        cols = {
            r[0]
            for r in con.execute(
                f"DESCRIBE SELECT * FROM {_leitura(arquivos)}"
            ).fetchall()
        }
        if "tabela" not in cols:
            return None
        return {
            str(r[0])
            for r in con.execute(
                f"SELECT DISTINCT tabela FROM {_leitura(arquivos)} "
                "WHERE tabela IS NOT NULL"
            ).fetchall()
        }
    finally:
        con.close()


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
    """Acusa a referência cujo dataset ou tabela de domínio não existe em ``fonte``."""
    cache: dict[str, set[str] | None | str] = {}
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
                cache[dataset] = tabelas_do_dominio(lake, fonte, dataset)
            except DominioErro:
                cache[dataset] = "ausente"
        tabelas = cache[dataset]
        if tabelas == "ausente":
            achado(r, f"o dataset {fonte}/{dataset} não existe no lake")
        elif tabelas is None:
            achado(r, f"{fonte}/{dataset} não tem a coluna 'tabela' (não é um domínio)")
        elif tabela not in tabelas:  # pyright: ignore[reportOperatorIssue]
            achado(r, f"a tabela {tabela!r} não existe em {fonte}/{dataset}")
    return achados
