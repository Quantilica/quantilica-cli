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
import re as re
import unicodedata as unicodedata
from collections import Counter
from collections.abc import Callable as Callable
from collections.abc import Collection, Sequence
from collections.abc import Iterable as Iterable
from dataclasses import dataclass, field
from datetime import date as date
from pathlib import Path
from typing import TYPE_CHECKING as TYPE_CHECKING
from typing import Any

from quantilica.cli._lake.contrato_inferencia import (  # noqa: F401
    _DOMINIOS_BOOL,
    _casas_decimais,
    _Inferencia,
    _inferir_bool,
    _inferir_data,
    _inferir_numero,
    _lista_curta,
    _separar_sentinelas,
    _tipar,
)
from quantilica.cli._lake.contrato_inferencia import (  # noqa: F401
    LEGENDAS as LEGENDAS,
)
from quantilica.cli._lake.contrato_inferencia import (  # noqa: F401
    SENTINELAS_SUSPEITAS as SENTINELAS_SUSPEITAS,
)
from quantilica.cli._lake.contrato_inferencia import (  # noqa: F401
    TOLERANCIA as TOLERANCIA,
)
from quantilica.cli._lake.contrato_nomes import (  # noqa: F401
    _PREFIXOS_CODIGO,
    _PREFIXOS_MEDIDA,
    _TOKENS_CODIGO,
    _TOKENS_COMPETENCIA,
    _TOKENS_DATA,
    _TOKENS_MONETARIOS,
    _ascii_minusculo,
    _chave,
    _com_sufixo,
    _desempatar_por_comprimento,
    _e_medida,
    _escolher_nome,
    _indica_codigo,
    _resolver_nomes,
    _sugere_competencia,
    _sugere_data,
    _sugere_valor,
    _tokens,
)
from quantilica.cli._lake.contrato_valores import (  # noqa: F401
    _MESES,
    _RX_AAAAMM,
    _RX_DEC_PONTO,
    _RX_DEC_VIRGULA,
    _RX_DMY,
    _RX_DMY_TS,
    _RX_INT,
    _RX_ISO_TS,
    _RX_MES_ANO,
    _RX_MMM_AAAA,
    _RX_YMD,
    _RX_YMD8,
    _ano_plausivel,
    _data_valida,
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
    _sem_zero_a_esquerda,
    _tem_fuso,
)

if TYPE_CHECKING:
    import pyarrow as pa

AMOSTRA_PADRAO = 50_000
"""Linhas lidas, no máximo, do Parquet mais recente."""
MAIOR_ARQUIVO_MB = 256
"""Acima disto o arquivo só é lido por row groups pequenos (nunca inteiro)."""
MAX_EXTRAS = 3
"""Arquivos além do mais recente lidos para amostrar colunas que ele não tem."""
MAX_RODAPES = 200
"""Rodapés lidos para achar colunas que o arquivo mais recente não tem."""
CONTRACT_VERSION = 2

INT32_MAX = 2**31 - 1
# Mesma margem de segurança de um intervalo "folgado": só estreita int64 -> int32
# quando o maior valor observado fica abaixo disto.
FOLGA_INT32 = 1_000_000_000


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
