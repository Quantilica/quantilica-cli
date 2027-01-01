"""Os nomes de ``lake*.py`` continuam lá, mesmo os que mudaram de arquivo."""

from __future__ import annotations

import ast
import importlib
import inspect
from pathlib import Path

import pytest

# Tudo o que cada módulo tinha na 0.41.0, pelo módulo de onde ele o importa hoje
# ("" é o que ele mesmo define). Nome novo não entra; nome daqui não some.
NOMES = {
    "lake": {
        "": (
            "ANALYTICS_HINT CORE_HINT EXIT_FAILURE EXIT_INTERRUPTED EXIT_USAGE "
            "FormatoSaida LinkMode _data_referencia _dentro_de _fail "
            "_formato_da_saida _lake_padrao _missing_analytics _mostrar_linhas "
            "_read_list _split_particoes _split_sources _split_valores app audit "
            "build propor_contrato rotular select"
        ),
        "__future__": "annotations",
        "collections.abc": "Iterator",
        "contextlib": "contextmanager",
        "datetime": "date",
        "enum": "StrEnum",
        "logging": "logging",
        "pathlib": "Path PurePosixPath",
        "quantilica.cli._lake.relatorios": (
            "_auditar_dominios _json_com_dominios _resumo_propostas _texto_com_dominios"
        ),
        "quantilica.cli._lake.selecao": (
            "_NAME_STAMP _RESOURCE_UUID _SHA256 _add_summaries _check_no_overlap "
            "_files_to_link _in_place _name_stamp _own_source_exclusions "
            "_place_file _read_manifest_url_sha _resource_identity _select_with_own "
            "_selects_versions _self_selecting_sources _sync_all_files "
            "_warn_multiple_versions"
        ),
        "quantilica.cli._lake.terminal": "_log_to_stderr console err_console",
        "re": "re",
        "rich.console": "Console",
        "rich.logging": "RichHandler",
        "rich.markup": "escape",
        "typer": "typer",
        "typing": "Annotated Any TYPE_CHECKING cast",
    },
    "lake_contrato": {
        "": (
            "AMOSTRA_PADRAO Amostra CONTRACT_VERSION ColunaProposta FOLGA_INT32 "
            "INT32_MAX MAIOR_ARQUIVO_MB MAX_EXTRAS MAX_RODAPES PropostaDataset "
            "_arquivos_de_amostra _chaves_de_particao _checar_esperado _comentario "
            "_desembrulhar _e_texto _esquemas _intervalos _lit _parquets _tipada "
            "_unidade gravar_rascunho inferir_texto ler_amostra listar_datasets "
            "propor_dataset renderizar_toml"
        ),
        "__future__": "annotations",
        "collections": "Counter",
        "collections.abc": "Callable Collection Iterable Sequence",
        "dataclasses": "dataclass field",
        "datetime": "date",
        "json": "json",
        "pathlib": "Path",
        "quantilica.cli._lake.contrato_inferencia": (
            "LEGENDAS SENTINELAS_SUSPEITAS TOLERANCIA _DOMINIOS_BOOL _Inferencia "
            "_casas_decimais _inferir_bool _inferir_data _inferir_numero "
            "_lista_curta _separar_sentinelas _tipar"
        ),
        "quantilica.cli._lake.contrato_nomes": (
            "_PREFIXOS_CODIGO _PREFIXOS_MEDIDA _TOKENS_CODIGO _TOKENS_COMPETENCIA "
            "_TOKENS_DATA _TOKENS_MONETARIOS _ascii_minusculo _chave _com_sufixo "
            "_desempatar_por_comprimento _e_medida _escolher_nome _indica_codigo "
            "_resolver_nomes _sugere_competencia _sugere_data _sugere_valor _tokens"
        ),
        "quantilica.cli._lake.contrato_valores": (
            "_MESES _RX_AAAAMM _RX_DEC_PONTO _RX_DEC_VIRGULA _RX_DMY _RX_DMY_TS "
            "_RX_INT _RX_ISO_TS _RX_MES_ANO _RX_MMM_AAAA _RX_YMD _RX_YMD8 "
            "_ano_plausivel _data_valida _fora_do_formato _ok_aaaamm "
            "_ok_decimal_ponto_ou_inteiro _ok_decimal_virgula_ou_inteiro _ok_dmy "
            "_ok_dmy_ts _ok_inteiro _ok_iso_ts _ok_mmm_aaaa _ok_ymd _ok_ymd8 "
            "_sem_zero_a_esquerda _tem_fuso"
        ),
        "re": "re",
        "typing": "Any TYPE_CHECKING",
        "unicodedata": "unicodedata",
    },
    "lake_dominios": {
        "": (
            "AchadoDominio CATEGORIA_AUDITORIA DOMINIO_COLUNAS DOMINIO_EPOCAS "
            "DominioErro ESQUEMA_DOMINIO LIMITE_TELA Referencia Rotulagem "
            "SUFIXO_ROTULO TIPO_AGRUPAMENTO TIPO_ROTULO Trecho Vinculo "
            "_FORMATO_PERIODO _PERIODO _Parte _REF _arquivos_do_dominio "
            "_arquivos_ou_erro _conexao _consulta_escalar _escolher_vinculos "
            "_expressao_codigo _filtro_particoes _fim_corrente _juncoes_da_coluna "
            "_ler_epocas _partes conferir_referencias contar_sem_rotulo "
            "contratos_do_conversor contratos_em esquema_do_dominio executar "
            "ler_vinculos parquets_do_dataset preparar referencias_do_contrato"
        ),
        "__future__": "annotations",
        "collections.abc": "Iterable Sequence",
        "dataclasses": "dataclass field replace",
        "datetime": "date timedelta",
        "pathlib": "Path",
        "quantilica.cli._lake.dominios_sql": (
            "_filtro_vigencia _ident _leitura _lit _rotulo_da_linha _sem_referencia "
            "_sql_lista _subconsulta_dominio _vigencia_da_linha"
        ),
        "re": "re",
        "tomllib": "tomllib",
        "typing": "Any",
    },
}


def _fachada(modulo: str):
    return importlib.import_module(f"quantilica.cli.{modulo}")


@pytest.mark.parametrize("modulo", NOMES)
def test_todo_nome_continua_la_e_e_o_mesmo_objeto(modulo: str) -> None:
    fachada = vars(_fachada(modulo))
    esperados = {n for grupo in NOMES[modulo].values() for n in grupo.split()}
    assert esperados - set(fachada) == set()
    for origem, grupo in NOMES[modulo].items():
        if not origem:
            continue
        fonte = importlib.import_module(origem)
        for nome in grupo.split():
            # ``import x`` amarra o próprio módulo; ``from x import y``, o atributo.
            esperado = fonte if origem == nome else getattr(fonte, nome)
            assert fachada[nome] is esperado, nome


@pytest.mark.parametrize("modulo", NOMES)
def test_module_continua_o_da_fachada(modulo: str) -> None:
    fachada = _fachada(modulo)
    for origem, grupo in NOMES[modulo].items():
        if origem and not origem.startswith("quantilica.cli._lake."):
            continue
        for nome in grupo.split():
            objeto = getattr(fachada, nome)
            if inspect.isfunction(objeto) or inspect.isclass(objeto):
                assert objeto.__module__ == fachada.__name__, nome


@pytest.mark.parametrize("modulo", NOMES)
def test_nome_publico_so_repassado_e_um_reexport_explicito(modulo: str) -> None:
    # Sem ``nome as nome``, o pyright de quem usa o pacote o dá como privado.
    arvore = ast.parse(Path(_fachada(modulo).__file__).read_text(encoding="utf-8"))
    usados = {no.id for no in ast.walk(arvore) if isinstance(no, ast.Name)}
    for no in arvore.body:
        if not isinstance(no, (ast.Import, ast.ImportFrom)):
            continue
        interno = (getattr(no, "module", None) or "").startswith("quantilica.cli._")
        for alias in no.names:
            nome = alias.asname or alias.name
            if not nome.startswith("_") and (interno or nome not in usados):
                if getattr(no, "module", None) != "__future__":
                    assert alias.asname == alias.name, nome
