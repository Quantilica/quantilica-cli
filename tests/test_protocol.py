"""Contrato coletor × host: tipos e conferência de nomes errados."""

from __future__ import annotations

import sys
import types
from pathlib import Path
from typing import get_type_hints

import pytest
from quantilica.core.catalog import DatasetEntry

from quantilica.cli.protocol import CatalogEntry
from quantilica.cli.sdk import FetcherApp
from quantilica.cli.testing import (
    ProtocolTests,
    check_catalog,
    check_collector,
    check_converter,
)


def _app(classe: type[FetcherApp] = FetcherApp, **kwargs) -> FetcherApp:
    return classe(
        "fake-fetcher",
        groups_dict={"a": {}},
        aliases_dict={},
        list_datasets=lambda grupo: [],
        **kwargs,
    )


def test_entrada_obrigatoria_e_opcional() -> None:
    assert CatalogEntry.__required_keys__ == {"id", "url"}
    assert "remote_size" in CatalogEntry.__optional_keys__
    assert get_type_hints(CatalogEntry)["id"] is str


def test_a_entrada_do_core_e_os_campos_proprios_passam() -> None:
    entrada = DatasetEntry(
        id="x", base_id="x", name="X", url="u", ext="csv", group="g", source="s"
    )
    assert check_catalog([entrada.to_dict()]) == []
    assert check_catalog([{"id": "x", "url": "u", "indice": 1, "date": "d"}]) == []


@pytest.mark.parametrize(
    ("campo", "certo"),
    [
        ("size", "remote_size"),
        ("fallback_url", "fallback_urls"),
        ("pending_publications", "pending_publication"),
        ("expectedformat", "expected_format"),
    ],
)
def test_campo_com_nome_errado(campo: str, certo: str) -> None:
    [problema] = check_catalog([{"id": "x", "url": "u", campo: None}])
    assert repr(campo) in problema and repr(certo) in problema
    assert check_catalog([{"id": "x", "url": "u", campo: None, certo: None}]) == []
    assert check_catalog([{"id": "x", "url": "u", campo: 1}], extra_keys={campo}) == []


def test_campo_ausente_e_tipo_errado() -> None:
    problemas = check_catalog(
        [{"url": "u", "fallback_urls": "http://x", "remote_size": "10"}]
    )
    assert len(problemas) == 3


def test_conversor() -> None:
    def completo(input_dir, lake_dir, *, dataset=None, force=False, extra=1): ...
    def antigo(input_dir, lake_dir): ...
    def errado(input_dir, lake_dir, *, datasets=None): ...
    def curto(input_dir): ...
    def exigente(input_dir, lake_dir, *, ano): ...

    assert check_converter(completo) == []
    assert check_converter(antigo) == []
    assert "'dataset'" in check_converter(errado)[0]
    assert check_converter(curto)
    assert check_converter(exigente)


def test_coletor_padrao_e_substituicoes_certas() -> None:
    class Certo(FetcherApp):
        def _download_file(self, url, output, *args, **kwargs): ...

        def download_entry(self, entry, output_dir, **kwargs): ...

    assert check_collector(_app()) == []
    assert check_collector(_app(Certo)) == []


def test_coletor_com_nomes_errados() -> None:
    class Errado(FetcherApp):
        def _download_file(
            self, url, output, progress=None, *, force=False, expected_sizes=None
        ): ...

        def download_entry(self, entry, output_dir, *, progress=None): ...

    problemas = "\n".join(check_collector(_app(Errado)))
    assert "'expected_size'" in problemas
    assert "download_entry: não aceita a chamada do host com force=" in problemas


def test_gancho_trocado_na_instancia_e_path_builder() -> None:
    app = _app(path_builder=lambda saida, entrada: Path(saida))
    app.check_entry = lambda entrada: None  # type: ignore[assignment,misc]
    problemas = "\n".join(check_collector(app))
    assert "check_entry" in problemas and "path_builder" in problemas


def test_sync_proprio_com_nome_errado() -> None:
    app = _app(build_default_commands=False)

    @app.app.command("sync")
    def sync(output: Path | None = None, threads: int = 4) -> None: ...

    app.command_pipeline(lambda entrada, lake: None)
    [problema] = check_collector(app)
    assert "'workers'" in problema


@pytest.mark.parametrize(
    ("nome", "certo"),
    [
        ("donwload_entry", "download_entry"),
        ("download_skip_reasons", "download_skip_reason"),
        ("_download_files", "_download_file"),
    ],
)
def test_gancho_com_nome_quase_certo(nome: str, certo: str) -> None:
    classe = type("Quase", (FetcherApp,), {nome: lambda self, *a, **k: None})
    [problema] = check_collector(_app(classe))
    assert repr(nome) in problema and repr(certo) in problema


def test_gancho_com_nome_quase_certo_na_instancia() -> None:
    app = _app()
    app.check_entrys = lambda entry, output_dir: None  # type: ignore[attr-defined]
    [problema] = check_collector(app)
    assert "'check_entry'" in problema


def test_nomes_proprios_do_coletor_passam() -> None:
    class Proprio(FetcherApp):
        url_de_entrada = "x"

        def listar_grupo(self, grupo): ...
        def _baixar_com_tamanho(self, url): ...
        def _check_odata(self, entry): ...

    assert check_collector(_app(Proprio)) == []


def test_list_datasets_sem_o_argumento_do_grupo() -> None:
    app = _app()
    app.list_datasets = lambda: []  # type: ignore[assignment]
    [problema] = check_collector(app)
    assert "list_datasets" in problema


@pytest.mark.parametrize("nome", ["_run_sync", "_safe_head_date", "_entry_output"])
def test_gancho_privado_com_assinatura_incompativel(nome: str) -> None:
    classe = type("Torto", (FetcherApp,), {nome: lambda self: None})
    problemas = check_collector(_app(classe))
    assert problemas and all(p.startswith(f"{nome}:") for p in problemas)


def test_gancho_privado_com_assinatura_certa() -> None:
    class Certo(FetcherApp):
        def _run_sync(self, recorder, **kwargs): ...
        def _safe_head_date(self, url): ...
        def _entry_output(self, output_dir, entry, url, last_modified): ...

    assert check_collector(_app(Certo)) == []


def _protocolo(monkeypatch, desvios: dict[str, str]) -> ProtocolTests:
    app = _app(build_default_commands=False)

    @app.app.command("sync")
    def sync(output: Path | None = None, threads: int = 4) -> None: ...

    app.command_pipeline(lambda entrada, lake: None)
    plugin = types.ModuleType("fake_fetcher.plugin")
    plugin.fetcher = app  # type: ignore[attr-defined]
    plugin.convert = lambda entrada, lake: None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "fake_fetcher", types.ModuleType("fake_fetcher"))
    monkeypatch.setitem(sys.modules, "fake_fetcher.plugin", plugin)

    class Kit(ProtocolTests):
        package = "fake_fetcher"
        known_deviations = desvios

    return Kit()


def test_desvio_declarado_passa_e_o_resto_continua(monkeypatch) -> None:
    kit = _protocolo(monkeypatch, {})
    with pytest.raises(AssertionError, match=r"sync\.threads"):
        kit.test_protocolo_ganchos()

    kit = _protocolo(monkeypatch, {"sync.threads": "o sync próprio usa --threads"})
    kit.test_protocolo_ganchos()
    kit.test_protocolo_conversor()
    kit.test_protocolo_desvios()


@pytest.mark.parametrize(
    "desvios",
    [
        {"sync.threads": "motivo", "sync.jobs": "já corrigido"},
        {"sync.threads": "  "},
    ],
)
def test_desvio_sobrando_ou_sem_motivo_acusa(monkeypatch, desvios) -> None:
    with pytest.raises(AssertionError):
        _protocolo(monkeypatch, desvios).test_protocolo_desvios()


@pytest.mark.parametrize("nome", ["check_entries", "download_entries", "checkEntry"])
def test_gancho_no_plural_ou_em_camel_case(nome: str) -> None:
    classe = type("Plural", (FetcherApp,), {nome: lambda self, *a, **k: None})
    [problema] = check_collector(_app(classe))
    assert repr(nome) in problema


def test_desvio_de_um_parametro_nao_cobre_o_gancho_inteiro() -> None:
    def chaves(gancho) -> list[str]:
        classe = type("Torto", (FetcherApp,), {"download_entry": gancho})
        return [p.key for p in check_collector(_app(classe))]  # type: ignore[attr-defined]

    sem_force = chaves(lambda self, entry, output_dir, *, progress=None: None)
    assert sem_force == ["download_entry.force"]
    assert chaves(lambda self: None) == ["download_entry"]


def test_problema_sem_chave_reprova(monkeypatch) -> None:
    kit = _protocolo(monkeypatch, {"sync.threads": "x"})
    with pytest.raises(AssertionError, match="texto solto"):
        kit._reprova(["texto solto"])


def test_plugin_sem_conversor_diz_o_que_declarar(monkeypatch) -> None:
    kit = _protocolo(monkeypatch, {})
    monkeypatch.delattr(sys.modules["fake_fetcher.plugin"], "convert")
    with pytest.raises(AssertionError, match="converter_attr = None"):
        kit.test_protocolo_conversor()
    kit.converter_attr = None  # type: ignore[misc]
    kit.test_protocolo_conversor()
