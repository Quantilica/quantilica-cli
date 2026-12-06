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


def test_ftp_nunca_recebe_a_dica_de_frescor_do_cli(tmp_path):
    """remote_size/remote_modified do FtpClient ligariam a retencao so do sidecar."""
    client = _FtpSignatureClient()
    app = _app(client)
    entry = _entry(remote_modified="2016-04-25T10:00:00Z", remote_size=1234)
    app.download_entry(entry, tmp_path)
    (call,) = client.calls
    assert call["remote_modified"] is None
    assert call["remote_size"] is None
    # A data da listagem vai só como metadado (este cliente falso não é um
    # FtpClient: a procedência "list" é testada com o FtpClient de verdade).
    assert call["source_modified"] == dt.datetime(2016, 4, 25, 10, tzinfo=dt.UTC)
    assert call["modified_source"] == "catalogo"


def test_remote_size_sozinho_nao_e_repassado(tmp_path):
    client = _FtpSignatureClient()
    app = _app(client)
    app.download_entry(_entry(remote_size=1234), tmp_path)
    (call,) = client.calls
    assert call["remote_size"] is None
    assert call["remote_modified"] is None
    assert call["source_modified"] is None


def test_remote_modified_sem_procedencia_declarada_so_e_list_no_ftp(tmp_path):
    from quantilica.core.ftp import FtpClient

    entry = _entry(remote_modified="2016-04-25T10:00:00Z")

    ftp = FtpClient("ftp.example.test")
    calls: list[dict[str, Any]] = []

    def fake(
        url,
        target_path,
        *,
        source_id,
        dataset_id,
        producer,
        progress=None,
        source_modified=None,
        modified_source=None,
    ):
        calls.append(
            {"source_modified": source_modified, "modified_source": modified_source}
        )
        return target_path

    ftp.download_with_manifest = fake  # type: ignore[method-assign]
    _app(ftp).download_entry(entry, tmp_path)
    assert calls[-1]["modified_source"] == "list"

    http = _HttpSignatureClient()
    _app(http).download_entry(entry, tmp_path)
    assert http.calls[-1]["modified_source"] == "catalogo"
    # Declarada, a procedência da entrada vale em qualquer cliente.
    http2 = _HttpSignatureClient()
    _app(http2).download_entry({**entry, "modified_source": "api"}, tmp_path)
    assert http2.calls[-1]["modified_source"] == "api"


def test_data_so_de_metadado_chega_como_source_modified(tmp_path):
    client = _FtpSignatureClient()
    app = _app(client)
    entry = _entry(source_modified="2026-11-05T00:00:00Z", modified_source="list")
    app.download_entry(entry, tmp_path)
    (call,) = client.calls
    assert call["source_modified"] == dt.datetime(2026, 11, 5, tzinfo=dt.UTC)
    assert call["modified_source"] == "list"
    assert call["remote_modified"] is None


def test_procedencia_sem_data_so_vai_se_for_coleta(tmp_path):
    client = _HttpSignatureClient()
    _app(client).download_entry(_entry(modified_source="catalogo"), tmp_path)
    assert client.calls[-1] == {"source_modified": None, "modified_source": None}
    # A padrao do fetcher segue a mesma regra.
    other = _HttpSignatureClient()
    _app(other, default_modified_source="api").download_entry(_entry(), tmp_path)
    assert other.calls[-1]["modified_source"] is None
    # "coleta" explica a ausencia de data, mesmo declarada na entrada.
    third = _HttpSignatureClient()
    _app(third).download_entry(_entry(modified_source="coleta"), tmp_path)
    assert third.calls[-1] == {"source_modified": None, "modified_source": None}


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


# ---------------------------------------------------------------
# Procedência da data do plano: só a sonda genérica diz "header"
# ---------------------------------------------------------------


def _head_client(payload: bytes = b"0123456789") -> HttpClient:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.method == "HEAD":
            return httpx2.Response(
                200,
                headers={
                    "Content-Length": str(len(payload)),
                    "Last-Modified": "Mon, 01 Jan 2024 10:11:12 GMT",
                },
            )
        return httpx2.Response(200, content=payload)

    return HttpClient(attempts=1, transport=httpx2.MockTransport(handler))


def test_check_generico_marca_a_data_do_plano_como_header(tmp_path):
    app = _app(_head_client())
    item = app.check_entry(_entry(), tmp_path)
    assert item.remote_last_modified == "Mon, 01 Jan 2024 10:11:12 GMT"
    assert item.remote_last_modified_source == "header"


def test_check_sem_last_modified_nao_marca_procedencia(tmp_path):
    client = HttpClient(
        attempts=1,
        transport=httpx2.MockTransport(lambda r: httpx2.Response(200)),
    )
    item = _app(client).check_entry(_entry(), tmp_path)
    assert item.remote_last_modified is None
    assert item.remote_last_modified_source is None


def test_procedencia_da_data_do_plano_faz_ida_e_volta():
    from quantilica.cli.sdk import CheckPlan, CheckPlanItem

    def item(source):
        return CheckPlanItem(
            dataset="g",
            id="x",
            url="https://e/x",
            partition=None,
            local_path="p",
            remote_etag=None,
            remote_last_modified="Mon, 01 Jan 2024 00:00:00 GMT",
            remote_size=None,
            local_exists=False,
            action="download",
            reason="r",
            entry={"url": "https://e/x"},
            remote_last_modified_source=source,
        )

    plan = CheckPlan("f", "o", "t", [item("header"), item(None)])
    restored = CheckPlan.from_json(plan.to_json())
    assert [i.remote_last_modified_source for i in restored.items] == ["header", None]
    # Plano de uma versão anterior (sem a chave) carrega com None.
    assert "remote_last_modified_source" not in plan.to_dict()["items"][1]


@pytest.mark.parametrize(("source", "expected"), [("header", "header"), (None, None)])
def test_sync_from_plan_so_repassa_a_data_com_procedencia_header(
    tmp_path, source, expected
):
    from typer.testing import CliRunner

    from quantilica.cli.sdk import CheckPlan, CheckPlanItem

    entry = _entry()
    plan = CheckPlan(
        "demo-fetcher",
        str(tmp_path),
        "2026-12-06T00:00:00Z",
        [
            CheckPlanItem(
                dataset="g",
                id="g-1",
                url=entry["url"],
                partition=None,
                local_path="p",
                remote_etag=None,
                remote_last_modified="Mon, 01 Jan 2024 10:11:12 GMT",
                remote_size=None,
                local_exists=False,
                action="download",
                reason="not-present",
                entry=entry,
                remote_last_modified_source=source,
            )
        ],
    )
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(plan.to_json(), encoding="utf-8")
    app = _app(
        HttpClient(
            attempts=1,
            transport=httpx2.MockTransport(
                lambda r: httpx2.Response(200, content=b"a;b\n1;2\n")
            ),
        )
    )
    result = CliRunner().invoke(
        app.app, ["sync", "--from-plan", str(plan_file), "-o", str(tmp_path)]
    )
    assert result.exit_code == 0, result.output
    from quantilica.core.manifests import read_sidecar_source_meta

    (written,) = [p for p in tmp_path.rglob("*.csv")]
    meta = read_sidecar_source_meta(written)
    assert meta is not None
    if expected == "header":
        assert meta.last_modified == "2024-01-01T10:11:12Z"
        assert meta.modified_source == "header"
    else:
        assert meta.last_modified is None
