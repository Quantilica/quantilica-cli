"""``default_client`` mora no core; o caminho antigo do cli segue valendo."""

from __future__ import annotations

import ast
import itertools
import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from quantilica.core.http import HttpClient, resolve_verify_from_env

from quantilica.cli import _client_legado, sdk

try:
    from quantilica.core import client as core_client
except (
    ImportError
):  # quantilica-core sem quantilica.core.client (o piso ainda o admite)
    core_client = None

_precisa_do_core_novo = pytest.mark.skipif(
    core_client is None, reason="quantilica-core sem quantilica.core.client"
)

_VARIAVEIS = (
    "QUANTILICA_CA_BUNDLE",
    "QUANTILICA_SSL_VERIFY",
    "QUANTILICA_HTTP_ATTEMPTS",
    "QUANTILICA_HTTP_TIMEOUT",
    "QUANTILICA_HTTP_RETRY_DELAY",
    "QUANTILICA_HTTP_MAX_RESUMES",
)

logger = logging.getLogger("quantilica.cli.sdk")


def _default_client_de_antes() -> HttpClient:
    """O ``default_client`` do ``quantilica.cli.sdk`` antes de ir para o core."""
    verify = resolve_verify_from_env()
    if verify is False:
        logger.warning(
            "TLS verification disabled via QUANTILICA_SSL_VERIFY — "
            "use only for hosts with broken chains"
        )
    attempts = int(os.environ.get("QUANTILICA_HTTP_ATTEMPTS", "5"))
    timeout = float(os.environ.get("QUANTILICA_HTTP_TIMEOUT", "180.0"))
    retry_base_delay = float(os.environ.get("QUANTILICA_HTTP_RETRY_DELAY", "2.0"))
    extra: dict[str, Any] = {}
    max_resumes = os.environ.get("QUANTILICA_HTTP_MAX_RESUMES", "").strip()
    if max_resumes:
        extra["max_resumes"] = int(max_resumes)
    return HttpClient(
        timeout=timeout,
        verify=verify,
        attempts=attempts,
        retry_base_delay=retry_base_delay,
        emulate_browser=True,
        **extra,
    )


def _configuracao(c: HttpClient) -> dict[str, Any]:
    publico = {k: v for k, v in vars(c).items() if not k.startswith("_")}
    publico["logger"] = c.logger.name
    publico["cookies"] = sorted(c.cookies.keys())
    publico["limites"] = (c.limits.max_connections, c.limits.max_keepalive_connections)
    del publico["limits"]
    return publico


@pytest.fixture(autouse=True)
def _ambiente_limpo(monkeypatch: pytest.MonkeyPatch) -> None:
    for nome in _VARIAVEIS:
        monkeypatch.delenv(nome, raising=False)


@_precisa_do_core_novo
def test_o_caminho_antigo_reexporta_o_do_core() -> None:
    assert sdk.default_client is core_client.default_client
    assert "default_client" in sdk.__all__


def test_o_import_do_core_no_sdk_é_um_reexport_explicito() -> None:
    arvore = ast.parse(Path(sdk.__file__).read_text(encoding="utf-8"))
    nomes = [
        alias
        for no in ast.walk(arvore)
        if isinstance(no, ast.ImportFrom) and no.module == "quantilica.core.client"
        for alias in no.names
    ]
    assert [a.name for a in nomes] == ["default_client"]
    assert all(a.asname == a.name for a in nomes)


@pytest.mark.parametrize(
    "ambiente",
    [
        {},
        {"QUANTILICA_HTTP_ATTEMPTS": "9"},
        {"QUANTILICA_HTTP_TIMEOUT": "12.5", "QUANTILICA_HTTP_RETRY_DELAY": "0.5"},
        {"QUANTILICA_HTTP_MAX_RESUMES": "7"},
        {"QUANTILICA_HTTP_MAX_RESUMES": "   "},
        {"QUANTILICA_SSL_VERIFY": "0"},
        {"QUANTILICA_SSL_VERIFY": "true"},
        {"QUANTILICA_CA_BUNDLE": "/nao/existe"},
        {
            "QUANTILICA_HTTP_ATTEMPTS": "2",
            "QUANTILICA_HTTP_TIMEOUT": "5",
            "QUANTILICA_HTTP_RETRY_DELAY": "3",
            "QUANTILICA_HTTP_MAX_RESUMES": "1",
            "QUANTILICA_SSL_VERIFY": "off",
        },
    ],
)
def test_a_configuracao_do_cliente_nao_mudou(
    monkeypatch: pytest.MonkeyPatch, ambiente: dict[str, str]
) -> None:
    for nome, valor in ambiente.items():
        monkeypatch.setenv(nome, valor)
    antes = _configuracao(_default_client_de_antes())
    assert _configuracao(sdk.default_client()) == antes
    assert _configuracao(_client_legado.default_client()) == antes


def test_a_configuracao_com_o_ambiente_da_operacao_em_todas_as_combinacoes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opcoes = {
        "QUANTILICA_HTTP_ATTEMPTS": (None, "3"),
        "QUANTILICA_HTTP_TIMEOUT": (None, "45"),
        "QUANTILICA_HTTP_MAX_RESUMES": (None, "4"),
        "QUANTILICA_SSL_VERIFY": (None, "no"),
    }
    for combinacao in itertools.product(*opcoes.values()):
        for nome in _VARIAVEIS:
            monkeypatch.delenv(nome, raising=False)
        for nome, valor in zip(opcoes, combinacao, strict=True):
            if valor is not None:
                monkeypatch.setenv(nome, valor)
        assert _configuracao(sdk.default_client()) == _configuracao(
            _default_client_de_antes()
        )


def test_o_aviso_de_tls_desligado_continua_sendo_emitido(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("QUANTILICA_SSL_VERIFY", "0")
    with caplog.at_level(logging.WARNING):
        sdk.default_client()
    assert "TLS verification disabled" in caplog.text


def test_o_piso_de_timeout_chega_pelo_caminho_antigo() -> None:
    assert sdk.default_client(min_timeout=300.0).timeout == 300.0
    assert sdk.default_client().timeout == 180.0


def test_core_sem_o_modulo_novo_usa_a_copia_do_cli() -> None:
    """Com um core que ainda não tem ``quantilica.core.client`` o import não quebra."""
    codigo = (
        "import sys; sys.modules['quantilica.core.client'] = None\n"
        "from quantilica.cli.sdk import default_client\n"
        "print(default_client.__module__)\n"
        "print(default_client(min_timeout=300).timeout)\n"
    )
    ambiente = {k: v for k, v in os.environ.items() if k not in _VARIAVEIS}
    saida = subprocess.run(
        [sys.executable, "-c", codigo],
        capture_output=True,
        text=True,
        check=True,
        env=ambiente,
    ).stdout.split()
    assert saida == ["quantilica.cli._client_legado", "300.0"]


_FINDER = """
import importlib.abc, importlib.util, sys


class Quebrado(importlib.abc.Loader):
    def create_module(self, spec):
        return None

    def exec_module(self, module):
        raise {erro}


class Finder(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name == "quantilica.core.client":
            return importlib.util.spec_from_loader(name, Quebrado())


sys.meta_path.insert(0, Finder())
try:
    import quantilica.cli.sdk as sdk
except BaseException as exc:
    print(type(exc).__name__, exc)
else:
    print("importou", sdk.default_client.__module__)
"""


def _importa_com_core_client_quebrado(erro: str) -> str:
    ambiente = {k: v for k, v in os.environ.items() if k not in _VARIAVEIS}
    return subprocess.run(
        [sys.executable, "-c", _FINDER.format(erro=erro)],
        capture_output=True,
        text=True,
        check=True,
        env=ambiente,
    ).stdout.strip()


def test_defeito_de_import_dentro_do_modulo_novo_nao_cai_na_reserva() -> None:
    saida = _importa_com_core_client_quebrado(
        "ImportError(\"cannot import name 'algo_novo' from 'quantilica.core.http'\")"
    )
    assert saida == (
        "ImportError cannot import name 'algo_novo' from 'quantilica.core.http'"
    )


def test_modulo_ausente_dentro_do_modulo_novo_tambem_nao_cai_na_reserva() -> None:
    saida = _importa_com_core_client_quebrado(
        "ModuleNotFoundError('No module named outro', name='outro')"
    )
    assert saida == "ModuleNotFoundError No module named outro"


def test_so_a_ausencia_do_proprio_modulo_usa_a_reserva() -> None:
    saida = _importa_com_core_client_quebrado(
        "ModuleNotFoundError('No module named quantilica.core.client',"
        " name='quantilica.core.client')"
    )
    assert saida == "importou quantilica.cli._client_legado"
