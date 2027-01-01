"""Retrato dos comandos do ``FetcherApp`` de ponta a ponta, contra servidor local.

Fixa o que quem agenda ou opera um coletor enxerga: comandos e opções, códigos
de saída, a linha de resumo do ``check``, as mensagens finais e o logger das
mensagens. Vale antes e depois de qualquer reorganização interna do SDK.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from quantilica.cli.sdk import FetcherApp
from tests.fake_http_server import FakeServer

OPCOES = {
    "sync": "--dry-run --force --from-plan --output --summary-json --verbose --workers",
    "check": "--json --out --output --verbose --workers",
    "list": "--verbose",
    "convert": "--dataset --force --if-converter-older --input --lake --output --verbose",
    "pipeline": "--dry-run --lake --output --parquet-dir --summary-json --verbose "
    "--workers",
    "archive": "--input --output --verbose",
    "backfill": "--output --rateio --regional --restart --resume --verbose",
}


def _responde(handler, method: str, path: str) -> bool:
    if "sumiu" not in path and "futuro" not in path:
        return False
    handler.send_response(404)
    handler.send_header("Content-Length", "0")
    handler.end_headers()
    return True


@pytest.fixture
def servidor():
    with FakeServer(body_delay=0.0) as srv:
        data = "Tue, 01 Dec 2026 10:00:00 GMT"
        srv.head_last_modified = srv.get_last_modified = data
        srv.responder = _responde
        yield srv


def _coletor(url: str, saida: Path) -> FetcherApp:
    def entrada(grupo: str, eid: str, **extra):
        return {
            "id": eid,
            "group": grupo,
            "url": f"{url}/{eid}.csv",
            "ext": "csv",
            **extra,
        }

    catalogo = {
        "a": [entrada("a", "a1"), entrada("a", "a2")],
        "b": [
            entrada("b", "b1"),
            entrada("b", "sumiu"),
            entrada("b", "futuro", pending_publication=True),
        ],
        "ruim": [entrada("ruim", "sumiu3")],
        "vazio": [],
    }
    fetcher = FetcherApp(
        "fake-fetcher",
        groups_dict={g: {"name": g.upper()} for g in catalogo},
        aliases_dict={"ab": ["a", "b"]},
        list_datasets=catalogo.__getitem__,
        default_output=saida,
    )

    def converte(input, lake):
        return {"converted": 2, "skipped": 1, "errors": 0}

    fetcher.command_convert(converte)
    fetcher.command_pipeline(converte)
    fetcher.command_archive(lambda entrada, saida: None)
    fetcher.command_backfill(lambda: ["u1", "u2"], lambda unidade: None)
    return fetcher


def _roda(fetcher: FetcherApp, *args: str):
    resultado = CliRunner().invoke(fetcher.app, list(args), terminal_width=200)
    assert resultado.exception is None or isinstance(resultado.exception, SystemExit)
    return resultado.exit_code, " ".join(resultado.output.split())


def test_comandos_e_opcoes(tmp_path: Path) -> None:
    raiz = typer.main.get_command(_coletor("http://127.0.0.1:9", tmp_path).app)
    achado = {
        nome: " ".join(
            sorted(
                o
                for p in cmd.params
                for o in [*p.opts, *p.secondary_opts]
                if o.startswith("--")
            )
        )
        for nome, cmd in raiz.commands.items()
    }
    assert achado == OPCOES


class _Coleta(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.nomes: set[str] = set()

    def emit(self, record: logging.LogRecord) -> None:
        self.nomes.add(record.name)


@pytest.fixture
def loggers_do_cli():
    coleta = _Coleta()
    pai = logging.getLogger("quantilica.cli")
    nivel = pai.level
    pai.addHandler(coleta)
    pai.setLevel(logging.INFO)
    yield coleta.nomes
    pai.removeHandler(coleta)
    pai.setLevel(nivel)


def test_sync_check_e_plano(
    servidor: FakeServer, tmp_path: Path, loggers_do_cli: set[str]
) -> None:
    fetcher = _coletor(f"http://127.0.0.1:{servidor.port}", tmp_path / "raw")
    plano = tmp_path / "plano.json"

    codigo, saida = _roda(fetcher, "check", "ab", "--out", str(plano), "--workers", "1")
    assert codigo == 0
    assert "5 verificado(s): 3 download, 2 skip-unavailable." in saida
    assert [i["reason"] for i in json.loads(plano.read_text())["items"]] == [
        "not-present",
        "not-present",
        "not-present",
        "remote-404",
        "pending-publication",
    ]

    resumo = tmp_path / "resumo.json"
    codigo, saida = _roda(
        fetcher,
        "sync",
        "--from-plan",
        str(plano),
        "--workers",
        "1",
        "--summary-json",
        str(resumo),
    )
    assert codigo == 0
    assert "Concluído: 3/3 arquivo(s) baixado(s)." in saida
    assert json.loads(resumo.read_text())["exit_code"] == 0
    assert sorted(p.name for p in (tmp_path / "raw").rglob("*.csv")) == [
        "a1@20261201.csv",
        "a2@20261201.csv",
        "b1@20261201.csv",
    ]

    codigo, saida = _roda(fetcher, "sync", "b", "--workers", "1")
    assert codigo == 3
    assert "Concluído: 2/3 arquivo(s) baixado(s)." in saida
    assert "1 erro(s): sumiu: HTTP 404" in saida

    codigo, saida = _roda(fetcher, "sync", "ruim", "--workers", "1")
    assert codigo == 1

    assert loggers_do_cli == {"quantilica.cli.sdk"}


def test_saidas_de_erro(tmp_path: Path) -> None:
    fetcher = _coletor("http://127.0.0.1:9", tmp_path / "raw")
    codigo, saida = _roda(fetcher, "sync", "zzz")
    assert codigo == 1
    assert "Grupos válidos: a, b, ruim, vazio, ab" in saida
    for comando in ("sync", "check"):
        codigo, saida = _roda(fetcher, comando, "vazio")
        assert (codigo, "catálogo vazio para vazio" in saida) == (1, True)


def test_list_convert_pipeline_archive_backfill(
    servidor: FakeServer, tmp_path: Path
) -> None:
    fetcher = _coletor(f"http://127.0.0.1:{servidor.port}", tmp_path / "raw")
    lake = str(tmp_path / "lake")

    codigo, saida = _roda(fetcher, "list")
    assert (codigo, "6 dataset(s) no catálogo." in saida) == (0, True)
    codigo, saida = _roda(fetcher, "sync", "a", "--dry-run")
    assert (codigo, "2 arquivo(s) listado(s)." in saida) == (0, True)
    codigo, saida = _roda(fetcher, "pipeline", "a", "--lake", lake, "--workers", "1")
    assert codigo == 0
    assert "Pipeline concluído" in saida
    codigo, saida = _roda(fetcher, "convert", "--lake", lake)
    assert (codigo, "Conversão concluída" in saida) == (0, True)
    codigo, saida = _roda(fetcher, "convert", "--dataset", "a", "--lake", lake)
    assert (codigo, "não suporta --dataset" in saida) == (2, True)
    codigo, saida = _roda(fetcher, "archive")
    assert (codigo, "Arquivo criado em" in saida) == (0, True)
    codigo, saida = _roda(fetcher, "backfill")
    assert (codigo, "(2 unidades)" in saida) == (0, True)


def test_os_ganchos_ficam_na_propria_classe() -> None:
    """Coletores leem ``vars(FetcherApp)`` e apagam ganchos dela nos testes."""
    assert FetcherApp.__mro__ == (FetcherApp, object)
    assert {
        "_download_file",
        "check_datasets",
        "check_entry",
        "download_datasets",
        "download_entry",
        "download_skip_reason",
        "entry_from_plan",
    } <= set(vars(FetcherApp))
