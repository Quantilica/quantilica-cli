"""Contrato coletor × host: tipos e conferência de nomes errados."""

from __future__ import annotations

from pathlib import Path
from typing import get_type_hints

import pytest
from quantilica.core.catalog import DatasetEntry

from quantilica.cli.protocol import CatalogEntry
from quantilica.cli.sdk import FetcherApp
from quantilica.cli.testing import check_catalog, check_collector, check_converter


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
