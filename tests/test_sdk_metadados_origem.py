"""Metadados da origem: o que o plano e a entrada sabem chega ao ``source_meta``."""

from __future__ import annotations

import datetime as dt
import inspect
from pathlib import Path
from typing import Any

import httpx2
import pytest
from quantilica.core.http import HttpClient

from quantilica.cli.sdk import FetcherApp, _coerce_source_datetime

GROUPS = {"g": {"name": "Grupo"}}


def _entry(**extra: Any) -> dict[str, Any]:
    return {
        "group": "g",
        "id": "g-1",
        "ext": "csv",
        "year": 2024,
        "url": "https://example.test/g-1.csv",
        **extra,
    }


def _app(client: Any = None, **overrides: Any) -> FetcherApp:
    kwargs: dict[str, Any] = {
        "name": "demo-fetcher",
        "groups_dict": GROUPS,
        "aliases_dict": {},
        "list_datasets": lambda group: [_entry()],
        "client": client,
    }
    kwargs.update(overrides)
    return FetcherApp(**kwargs)


class _FtpSignatureClient:
    """Assinatura do ``FtpClient.download_with_manifest`` (core 0.29)."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def download_with_manifest(
        self,
        url,
        target_path,
        *,
        source_id,
        dataset_id,
        producer,
        force=False,
        metadata=None,
        progress=None,
        remote_size=None,
        remote_modified=None,
        source_modified=None,
        modified_source=None,
    ):
        self.calls.append(
            {
                "remote_size": remote_size,
                "remote_modified": remote_modified,
                "source_modified": source_modified,
                "modified_source": modified_source,
            }
        )
        return target_path


class _HttpSignatureClient:
    """Assinatura do ``HttpClient.download_with_manifest`` (parcial)."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def download_with_manifest(
        self,
        url,
        target_path,
        *,
        source_id,
        dataset_id,
        producer,
        force=False,
        progress=None,
        source_modified=None,
        modified_source=None,
    ):
        self.calls.append(
            {"source_modified": source_modified, "modified_source": modified_source}
        )
        return target_path


class _OldClient:
    """Cliente de um core anterior: não conhece nenhum dos parâmetros novos."""

    def __init__(self) -> None:
        self.calls = 0

    def download_with_manifest(
        self, url, target_path, *, source_id, dataset_id, producer, progress=None
    ):
        self.calls += 1
        return target_path


def test_coerce_source_datetime_aceita_formas_da_entrada():
    expected = dt.datetime(2026, 12, 6, 9, 30, tzinfo=dt.UTC)
    assert _coerce_source_datetime(expected) == expected
    assert _coerce_source_datetime("2026-12-06T09:30:00Z") == expected
    assert _coerce_source_datetime("2026-12-06T06:30:00-03:00") == expected
    assert _coerce_source_datetime("Sun, 06 Dec 2026 09:30:00 GMT") == expected
    assert _coerce_source_datetime(dt.datetime(2026, 12, 6, 9, 30)) == expected
    assert _coerce_source_datetime(dt.date(2026, 12, 6)) == dt.datetime(
        2026, 12, 6, tzinfo=dt.UTC
    )
    for bad in (None, "", "ontem", 123, True):
        assert _coerce_source_datetime(bad) is None


def test_ftp_com_listagem_inteira_recebe_a_dica_de_frescor_e_a_data(tmp_path):
    client = _FtpSignatureClient()
    app = _app(client)
    entry = _entry(remote_modified="2016-04-25T10:00:00Z", remote_size=1234)
    app.download_entry(entry, tmp_path)
    (call,) = client.calls
    when = dt.datetime(2016, 4, 25, 10, tzinfo=dt.UTC)
    assert call["remote_modified"] == when
    assert call["remote_size"] == 1234
    assert call["source_modified"] == when
    assert call["modified_source"] == "list"


def test_remote_size_sozinho_nao_liga_a_retencao_do_ftp(tmp_path):
    client = _FtpSignatureClient()
    app = _app(client)
    app.download_entry(_entry(remote_size=1234), tmp_path)
    (call,) = client.calls
    assert call["remote_size"] is None
    assert call["remote_modified"] is None


def test_data_so_de_metadado_nao_liga_a_retencao_do_ftp(tmp_path):
    client = _FtpSignatureClient()
    app = _app(client)
    entry = _entry(source_modified="2026-11-05T00:00:00Z", modified_source="list")
    app.download_entry(entry, tmp_path)
    (call,) = client.calls
    assert call["source_modified"] == dt.datetime(2026, 11, 5, tzinfo=dt.UTC)
    assert call["modified_source"] == "list"
    assert call["remote_modified"] is None
    assert call["remote_size"] is None


def test_entrada_declara_a_procedencia_do_catalogo(tmp_path):
    client = _HttpSignatureClient()
    app = _app(client)
    entry = _entry(source_modified="2026-11-30T00:00:00Z", modified_source="catalogo")
    app.download_entry(entry, tmp_path)
    (call,) = client.calls
    assert call["source_modified"] == dt.datetime(2026, 11, 30, tzinfo=dt.UTC)
    assert call["modified_source"] == "catalogo"


def test_data_do_head_do_plano_vai_como_header(tmp_path):
    client = _HttpSignatureClient()
    app = _app(client)
    url = _entry()["url"]
    app._plan_head_times = {url: dt.datetime(2026, 12, 5, 17, 0, 1, tzinfo=dt.UTC)}
    app._plan_head_dates = {url: dt.date(2026, 12, 5)}
    app.download_entry(_entry(), tmp_path)
    (call,) = client.calls
    assert call["source_modified"] == dt.datetime(2026, 12, 5, 17, 0, 1, tzinfo=dt.UTC)
    assert call["modified_source"] == "header"


def test_head_do_plano_vence_a_data_do_catalogo(tmp_path):
    client = _HttpSignatureClient()
    app = _app(client)
    url = _entry()["url"]
    app._plan_head_times = {url: dt.datetime(2026, 12, 5, 17, tzinfo=dt.UTC)}
    app._plan_head_dates = {url: dt.date(2026, 12, 5)}
    entry = _entry(source_modified="2020-01-01T00:00:00Z", modified_source="catalogo")
    app.download_entry(entry, tmp_path)
    (call,) = client.calls
    assert call["source_modified"] == dt.datetime(2026, 12, 5, 17, tzinfo=dt.UTC)
    assert call["modified_source"] == "header"


def test_sem_data_a_procedencia_padrao_do_fetcher_vai_sozinha(tmp_path):
    client = _HttpSignatureClient()
    app = _app(client, default_modified_source="coleta")
    app.download_entry(_entry(), tmp_path)
    (call,) = client.calls
    assert call["source_modified"] is None
    assert call["modified_source"] == "coleta"


def test_procedencia_padrao_como_atributo_de_classe(tmp_path):
    class ColetaApp(FetcherApp):
        default_modified_source = "coleta"

    client = _HttpSignatureClient()
    app = ColetaApp(
        name="demo-fetcher",
        groups_dict=GROUPS,
        aliases_dict={},
        list_datasets=lambda group: [],
        client=client,  # type: ignore[arg-type]
    )
    app.download_entry(_entry(), tmp_path)
    assert client.calls[0]["modified_source"] == "coleta"


def test_data_conhecida_nao_e_trocada_pela_procedencia_padrao(tmp_path):
    client = _HttpSignatureClient()
    app = _app(client, default_modified_source="coleta")
    entry = _entry(source_modified="2026-11-30T00:00:00Z", modified_source="catalogo")
    app.download_entry(entry, tmp_path)
    assert client.calls[0]["modified_source"] == "catalogo"


def test_nada_a_repassar_nao_manda_kwargs_novos(tmp_path):
    client = _HttpSignatureClient()
    _app(client).download_entry(_entry(), tmp_path)
    assert client.calls == [{"source_modified": None, "modified_source": None}]


def test_cliente_antigo_nao_recebe_parametros_que_nao_conhece(tmp_path):
    client = _OldClient()
    app = _app(client, default_modified_source="coleta")
    entry = _entry(remote_modified="2026-11-30T00:00:00Z", remote_size=10)
    app.download_entry(entry, tmp_path)
    assert client.calls == 1


def test_valor_ilegivel_na_entrada_e_ignorado(tmp_path):
    client = _FtpSignatureClient()
    app = _app(client)
    entry = _entry(remote_modified="ontem", remote_size="muito", modified_source="")
    app.download_entry(entry, tmp_path)
    (call,) = client.calls
    assert call == {
        "remote_size": None,
        "remote_modified": None,
        "source_modified": None,
        "modified_source": None,
    }


def test_download_file_sobrescrito_sem_os_parametros_novos_continua_funcionando(
    tmp_path,
):
    class Legado(FetcherApp):
        def _download_file(self, url, output, progress=None, *, force=False):
            return output

    app = Legado(
        name="demo-fetcher",
        groups_dict=GROUPS,
        aliases_dict={},
        list_datasets=lambda group: [],
        client=_HttpSignatureClient(),  # type: ignore[arg-type]
        default_modified_source="coleta",
    )
    entry = _entry(remote_modified="2026-11-30T00:00:00Z", remote_size=10)
    assert app.download_entry(entry, tmp_path).suffix == ".csv"


@pytest.mark.skipif(
    "source_modified"
    not in inspect.signature(HttpClient.download_with_manifest).parameters,
    reason="exige o quantilica-core com os metadados da origem (>=0.29)",
)
class TestComCoreReal:
    """O sidecar gravado pelo core de verdade, sem rede (MockTransport)."""

    @staticmethod
    def _meta(out: Path):
        from quantilica.core.manifests import read_sidecar_source_meta

        return read_sidecar_source_meta(out)

    @staticmethod
    def _client(headers: dict[str, str] | None = None) -> HttpClient:
        def handler(request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(200, content=b"a;b\n1;2\n", headers=headers or {})

        return HttpClient(attempts=1, transport=httpx2.MockTransport(handler))

    def test_data_do_catalogo_chega_ao_sidecar(self, tmp_path: Path):
        app = _app(self._client())
        entry = _entry(
            source_modified="2026-11-30T00:00:00Z", modified_source="catalogo"
        )
        out = app.download_entry(entry, tmp_path)
        meta = self._meta(out)
        assert meta is not None
        assert meta.last_modified == "2026-11-30T00:00:00Z"
        assert meta.modified_source == "catalogo"

    def test_servidor_sem_data_registra_coleta(self, tmp_path: Path):
        app = _app(self._client(), default_modified_source="coleta")
        out = app.download_entry(_entry(), tmp_path)
        meta = self._meta(out)
        assert meta is not None
        assert meta.last_modified is None
        assert meta.modified_source == "coleta"

    def test_last_modified_do_servidor_vence_a_data_do_chamador(self, tmp_path: Path):
        client = self._client({"Last-Modified": "Sun, 06 Dec 2026 09:30:00 GMT"})
        app = _app(client, default_modified_source="coleta")
        entry = _entry(
            source_modified="2020-01-01T00:00:00Z", modified_source="catalogo"
        )
        out = app.download_entry(entry, tmp_path)
        meta = self._meta(out)
        assert meta is not None
        assert meta.last_modified == "2026-12-06T09:30:00Z"
        assert meta.modified_source == "header"
