"""``check_entry`` respeita a ``freshness_policy`` declarada pelo app."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import httpx2
from quantilica.core.http import HttpClient
from quantilica.core.sync import FreshnessPolicy

from quantilica.cli.sdk import FetcherApp, _current_local_version
from tests.test_sdk import make_app

ENTRY = {
    "group": "exp",
    "id": "exp-anual",
    "ext": "csv",
    "year": 2023,
    "url": "https://example.test/exp-anual.csv",
}


def _stamped_today(output_dir: Path, entry: dict, last_modified: dt.date | None):
    stamp = (last_modified or dt.date(2026, 12, 14)).strftime("%Y%m%d")
    return output_dir / entry["group"] / f"{entry['id']}_{entry['year']}@{stamp}.csv"


def _app(handler, policy: FreshnessPolicy | None, **kwargs) -> tuple[FetcherApp, list]:
    seen: list[httpx2.Request] = []

    def wrapped(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return handler(request)

    app = make_app(
        client=HttpClient(attempts=1, transport=httpx2.MockTransport(wrapped)),
        freshness_policy=policy,
        path_builder=_stamped_today,
        **kwargs,
    )
    return app, seen


def _touch(path: Path, content: bytes = b"a,b\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


# -- REMOTE_ONLY ------------------------------------------------------------


def test_remote_only_nao_sonda_e_sem_versao_baixa(tmp_path: Path):
    app, seen = _app(lambda r: httpx2.Response(500), FreshnessPolicy.REMOTE_ONLY)
    item = app.check_entry(ENTRY, tmp_path)
    assert seen == []
    assert (item.action, item.reason) == ("download", "not-present")
    assert item.local_exists is False
    assert item.remote_etag is None and item.remote_size is None


def test_remote_only_acha_versao_local_pela_chave(tmp_path: Path):
    old = _touch(tmp_path / "exp" / "exp-anual_2023@20261101.csv")
    new = _touch(tmp_path / "exp" / "exp-anual_2023@20261120.csv")
    app, seen = _app(lambda r: httpx2.Response(500), FreshnessPolicy.REMOTE_ONLY)
    item = app.check_entry(ENTRY, tmp_path)
    assert seen == []
    assert item.local_exists is True
    assert Path(item.local_path) == new != old
    assert (item.action, item.reason) == ("download", "remote-only-revalidate")


def test_remote_only_aceita_nome_do_app_como_string(tmp_path: Path):
    app, seen = _app(lambda r: httpx2.Response(500), "remote_only")  # type: ignore[arg-type]
    item = app.check_entry(ENTRY, tmp_path)
    assert seen == [] and item.reason == "not-present"


# -- HEAD_FALLBACK_GET ------------------------------------------------------


def test_head_fallback_get_head_sem_validadores_usa_range(tmp_path: Path):
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.method == "HEAD":
            return httpx2.Response(200)
        assert request.headers["Range"] == "bytes=0-0"
        return httpx2.Response(
            206, headers={"Content-Range": "bytes 0-0/4"}, content=b"a"
        )

    local = _touch(tmp_path / "exp" / "exp-anual_2023@20261201.csv")
    app, seen = _app(handler, FreshnessPolicy.HEAD_FALLBACK_GET)
    # O range probe compara com o nome calculado pelo path_builder.
    app.path_builder = lambda d, e, lm: local  # type: ignore[assignment]
    item = app.check_entry(ENTRY, tmp_path)
    assert [r.method for r in seen] == ["HEAD", "GET"]
    assert (item.action, item.reason) == ("skip-up-to-date", "size-match-range-probe")
    assert item.remote_size == 4


def test_head_fallback_get_sem_validadores_em_nenhum_probe_baixa(tmp_path: Path):
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.method == "HEAD":
            return httpx2.Response(200)
        # Corpo comprimido: o Content-Length não é o tamanho real, o probe desiste.
        return httpx2.Response(
            200, headers={"Content-Encoding": "gzip"}, content=b"abc"
        )

    _touch(tmp_path / "exp" / "exp-anual_2023@20261101.csv")
    app, _ = _app(handler, FreshnessPolicy.HEAD_FALLBACK_GET)
    item = app.check_entry(ENTRY, tmp_path)
    assert (item.action, item.reason) == ("download", "no-validators")
    assert item.local_exists is True
    assert item.local_path.endswith("exp-anual_2023@20261101.csv")


def test_head_fallback_get_head_400_vai_ao_range(tmp_path: Path):
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.method == "HEAD":
            return httpx2.Response(400)
        return httpx2.Response(
            206, headers={"Content-Range": "bytes 0-0/9"}, content=b"a"
        )

    app, _ = _app(handler, FreshnessPolicy.HEAD_FALLBACK_GET)
    item = app.check_entry(ENTRY, tmp_path)
    assert (item.action, item.reason) == ("download", "range-probe")
    assert item.remote_size == 9


def test_head_com_validadores_nao_usa_range(tmp_path: Path):
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.method == "HEAD"
        return httpx2.Response(200, headers={"Content-Length": "4"})

    app, seen = _app(handler, FreshnessPolicy.HEAD_FALLBACK_GET)
    item = app.check_entry(ENTRY, tmp_path)
    assert len(seen) == 1 and item.remote_size == 4


# -- Sem política e HEAD_OR_MANIFEST: comportamento antigo ------------------


def _sem_validadores(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(200)


def test_sem_politica_head_sem_validadores_nao_usa_range(tmp_path: Path):
    app, seen = _app(_sem_validadores, None)
    item = app.check_entry(ENTRY, tmp_path)
    assert [r.method for r in seen] == ["HEAD"]
    assert item.reason == "not-present"


def test_head_or_manifest_head_400_nao_usa_range(tmp_path: Path):
    app, seen = _app(lambda r: httpx2.Response(400), FreshnessPolicy.HEAD_OR_MANIFEST)
    item = app.check_entry(ENTRY, tmp_path)
    assert [r.method for r in seen] == ["HEAD"]
    assert item.action == "download"


def test_sem_politica_head_ainda_sonda_normalmente(tmp_path: Path):
    app, seen = _app(
        lambda r: httpx2.Response(200, headers={"Content-Length": "4", "ETag": '"x"'}),
        None,
    )
    item = app.check_entry(ENTRY, tmp_path)
    assert len(seen) == 1
    assert item.remote_etag == '"x"' and item.reason == "not-present"


# -- _current_local_version -------------------------------------------------


def test_current_local_version_sem_pasta_ou_sem_arquivo(tmp_path: Path):
    target = tmp_path / "exp" / "a_2023@20261201.csv"
    assert _current_local_version(target) is None
    (tmp_path / "exp").mkdir()
    _touch(tmp_path / "exp" / "outro_2023@20261201.csv")
    assert _current_local_version(target) is None


def test_current_local_version_escolhe_mais_nova_e_respeita_extensao(tmp_path: Path):
    _touch(tmp_path / "exp" / "a_2023@20261101.csv")
    _touch(tmp_path / "exp" / "a_2023@20261105.csv")
    _touch(tmp_path / "exp" / "a_2023@20261230.zip")
    _touch(tmp_path / "exp" / "a_2023@20261231.csv.tmp")
    target = tmp_path / "exp" / "a_2023@20261201.csv"
    found = _current_local_version(target)
    assert found == tmp_path / "exp" / "a_2023@20261105.csv"


def test_current_local_version_conta_sidecar_sem_o_dado(tmp_path: Path):
    _touch(tmp_path / "exp" / "a_2023@20261101.csv.manifest.json", b"{}")
    target = tmp_path / "exp" / "a_2023@20261201.csv"
    assert _current_local_version(target) == tmp_path / "exp" / "a_2023@20261101.csv"


def test_current_local_version_arquivo_sem_carimbo(tmp_path: Path):
    _touch(tmp_path / "exp" / "a_2023.csv")
    target = tmp_path / "exp" / "a_2023@20261201.csv"
    assert _current_local_version(target) == tmp_path / "exp" / "a_2023.csv"
