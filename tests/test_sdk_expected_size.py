"""``remote_size`` do catálogo vira ``expected_size`` do cliente HTTP do core."""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

import httpx2
import pytest
from quantilica.core.http import HttpClient, HttpStatusError, IncompleteDownloadError

from quantilica.cli.sdk import FetcherApp, _catalog_size

GROUPS = {"g": {"name": "Grupo"}}
BODY = b"a;b\n" + b"1;2\n" * 64


def _entry(**extra: Any) -> dict[str, Any]:
    return {
        "group": "g",
        "id": "g-1",
        "ext": "csv",
        "year": 2024,
        "url": "https://example.test/g-1.csv",
        **extra,
    }


def _app(client: Any) -> FetcherApp:
    return FetcherApp(
        name="demo-fetcher",
        groups_dict=GROUPS,
        aliases_dict={},
        list_datasets=lambda group: [_entry()],
        client=client,
    )


class _SizedClient:
    """Aceita ``expected_size`` como o ``HttpClient`` do core 0.34."""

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
        expected_size=None,
    ):
        self.calls.append({"url": url, "expected_size": expected_size})
        return target_path


class _UnsizedClient:
    """Cliente sem ``expected_size`` (``FtpClient``, core anterior)."""

    def __init__(self) -> None:
        self.calls = 0

    def download_with_manifest(
        self, url, target_path, *, source_id, dataset_id, producer, progress=None
    ):
        self.calls += 1
        return target_path


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (1024, 1024),
        ("2048", 2048),
        (" 7 ", 7),
        (0, None),
        (-5, None),
        (True, None),
        (12.5, None),
        ("12.5", None),
        ("²", None),
        ("٣", None),
        ("１２", None),
        ("", None),
        ("abc", None),
        (None, None),
    ],
)
def test_catalog_size_so_aceita_inteiro_positivo(raw, expected):
    assert _catalog_size({"remote_size": raw}) == expected


def test_catalog_size_sem_chave():
    assert _catalog_size({}) is None


def test_remote_size_da_entrada_vai_como_expected_size(tmp_path):
    client = _SizedClient()
    app = _app(client)
    app.download_entry(_entry(remote_size=1234), tmp_path)
    assert [c["expected_size"] for c in client.calls] == [1234]


def test_sem_tamanho_nada_muda(tmp_path):
    client = _SizedClient()
    app = _app(client)
    app.download_entry(_entry(), tmp_path)
    app.download_entry(_entry(remote_size=0), tmp_path)
    app.download_entry(_entry(remote_size=None), tmp_path)
    assert [c["expected_size"] for c in client.calls] == [None, None, None]


def test_tamanho_nao_vai_a_cliente_que_nao_o_aceita(tmp_path):
    client = _UnsizedClient()
    app = _app(client)
    out = app.download_entry(_entry(remote_size=99), tmp_path)
    assert out.suffix == ".csv"
    assert client.calls == 1


def test_tamanho_vale_so_para_a_url_principal(tmp_path):
    client = _SizedClient()
    seen: list[tuple[str, int | None]] = []

    def download(url, target_path, **kwargs):
        seen.append((url, kwargs.get("expected_size")))
        if url.endswith("principal.csv"):
            raise HttpStatusError(url, 404)
        return target_path

    client.download_with_manifest = download  # type: ignore[method-assign]
    app = _app(client)
    entry = _entry(
        url="https://example.test/principal.csv",
        fallback_urls=["https://example.test/reserva.csv"],
        remote_size=500,
    )
    app.download_entry(entry, tmp_path)
    assert seen == [
        ("https://example.test/principal.csv", 500),
        ("https://example.test/reserva.csv", None),
    ]


def test_download_file_sobrescrito_sem_o_parametro_nao_o_recebe(tmp_path):
    class Legacy(FetcherApp):
        def _download_file(self, url, output, progress=None, *, force=False):
            return output

    app = Legacy(
        name="demo-fetcher",
        groups_dict=GROUPS,
        aliases_dict={},
        list_datasets=lambda group: [],
        client=_SizedClient(),  # type: ignore[arg-type]
    )
    assert app.download_entry(_entry(remote_size=10), tmp_path).suffix == ".csv"


@pytest.mark.skipif(
    "expected_size"
    not in inspect.signature(HttpClient.download_with_manifest).parameters,
    reason="exige o quantilica-core com expected_size (>=0.34)",
)
class TestComCoreReal:
    """O cliente do core de verdade, sem rede (MockTransport)."""

    @staticmethod
    def _client(body: bytes, *, content_length: bool = False) -> HttpClient:
        def handler(request: httpx2.Request) -> httpx2.Response:
            if content_length:
                return httpx2.Response(200, content=body)
            # Corpo em partes, sem Content-Length: como o servidor do portal.
            return httpx2.Response(200, stream=_Chunked(body))

        return HttpClient(attempts=1, transport=httpx2.MockTransport(handler))

    def test_download_truncado_e_detectado(self, tmp_path: Path):
        app = _app(self._client(BODY[:48]))
        with pytest.raises(IncompleteDownloadError):
            app.download_entry(_entry(remote_size=len(BODY)), tmp_path)
        assert not list(tmp_path.rglob("*.csv"))

    def test_download_integro_com_tamanho_conhecido(self, tmp_path: Path):
        app = _app(self._client(BODY))
        out = app.download_entry(_entry(remote_size=len(BODY)), tmp_path)
        assert out.read_bytes() == BODY

    def test_sem_tamanho_o_truncado_passa_como_antes(self, tmp_path: Path):
        app = _app(self._client(BODY[:48]))
        out = app.download_entry(_entry(), tmp_path)
        assert out.read_bytes() == BODY[:48]


class _Chunked(httpx2.AsyncByteStream, httpx2.SyncByteStream):
    """Corpo em duas partes, sem tamanho declarado."""

    def __init__(self, body: bytes) -> None:
        self.body = body

    def __iter__(self):
        half = len(self.body) // 2
        yield self.body[:half]
        yield self.body[half:]


def _head_app(headers: dict[str, str]) -> FetcherApp:
    """App cujo HEAD devolve ``headers`` (e nenhum ``Last-Modified``)."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, headers=headers)

    return _app(HttpClient(attempts=1, transport=httpx2.MockTransport(handler)))


def _local(app: FetcherApp, tmp_path: Path, entry: dict[str, Any], size: int) -> None:
    local = app.path_builder(tmp_path, entry, None)
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_bytes(b"x" * size)


class TestCheckComTamanhoDoCatalogo:
    """``check_entry``: o tamanho do catálogo entra no julgamento do local."""

    def test_local_menor_que_o_catalogo_e_baixado(self, tmp_path: Path):
        entry = _entry(remote_size=100)
        app = _head_app({})
        _local(app, tmp_path, entry, 40)
        item = app.check_entry(entry, tmp_path)
        assert item.action == "download"
        assert item.reason == "remote-newer"

    def test_local_igual_ou_maior_fica_fresco(self, tmp_path: Path):
        entry = _entry(remote_size=100)
        app = _head_app({})
        _local(app, tmp_path, entry, 100)
        assert app.check_entry(entry, tmp_path).action == "skip-up-to-date"
        _local(app, tmp_path, entry, 150)
        assert app.check_entry(entry, tmp_path).action == "skip-up-to-date"

    def test_sem_tamanho_no_catalogo_nada_muda(self, tmp_path: Path):
        entry = _entry()
        app = _head_app({})
        _local(app, tmp_path, entry, 40)
        assert app.check_entry(entry, tmp_path).action == "skip-up-to-date"

    def test_content_length_do_head_vale_mais_que_o_catalogo(self, tmp_path: Path):
        entry = _entry(remote_size=100)
        app = _head_app({"Content-Length": "40"})
        _local(app, tmp_path, entry, 40)
        # O catálogo (100) seria "menor"; o servidor diz 40: em dia.
        assert app.check_entry(entry, tmp_path).action == "skip-up-to-date"

    def test_etag_com_tamanho_vale_mais_que_o_catalogo(self, tmp_path: Path):
        entry = _entry(remote_size=100)
        app = _head_app({"ETag": '"1793725707.93-40"'})
        _local(app, tmp_path, entry, 40)
        assert app.check_entry(entry, tmp_path).action == "skip-up-to-date"


def test_download_file_sobrescrito_estilo_antt_nao_passa_duas_vezes(tmp_path):
    """``_download_file(self, url, output, *args, **kwargs)`` que põe o seu."""
    import functools

    client = _SizedClient()
    seen: list[Any] = []

    class Plugin(FetcherApp):
        @functools.wraps(FetcherApp._download_file, assigned=(), updated=())
        def _download_file(self, url, output, *args, **kwargs):
            seen.append(kwargs.get("expected_size"))
            kwargs.pop("expected_size", None)
            return FetcherApp._download_file(
                self, url, output, *args, expected_size=777, **kwargs
            )

    app = Plugin(
        name="demo-fetcher",
        groups_dict=GROUPS,
        aliases_dict={},
        list_datasets=lambda group: [],
        client=client,  # type: ignore[arg-type]
    )
    app.download_entry(_entry(remote_size=123), tmp_path)
    assert seen == [123]
    assert [c["expected_size"] for c in client.calls] == [777]
