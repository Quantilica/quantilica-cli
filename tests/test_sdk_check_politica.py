"""``check_entry`` e a ``freshness_policy`` declarada pelo app."""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
from pathlib import Path

import httpx2
import pytest
from quantilica.core.http import HttpClient
from quantilica.core.sync import FreshnessPolicy

from quantilica.cli.sdk import CheckPlan, FetcherApp, _current_local_version
from tests.test_sdk import make_app

ENTRY = {
    "group": "exp",
    "id": "exp-anual",
    "ext": "csv",
    "year": 2023,
    "url": "https://example.test/exp-anual.csv",
}
HOJE = "20261214"


def _stamped(output_dir: Path, entry: dict, last_modified: dt.date | None) -> Path:
    stamp = last_modified.strftime("%Y%m%d") if last_modified else HOJE
    return output_dir / entry["group"] / f"{entry['id']}_{entry['year']}@{stamp}.csv"


def _app(handler, policy, **kwargs) -> tuple[FetcherApp, list[httpx2.Request]]:
    seen: list[httpx2.Request] = []

    def wrapped(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return handler(request)

    app = make_app(
        client=HttpClient(attempts=1, transport=httpx2.MockTransport(wrapped)),
        freshness_policy=policy,
        path_builder=_stamped,
        **kwargs,
    )
    return app, seen


def _touch(path: Path, content: bytes = b"a,b\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _sem_validadores_head(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(200)


# -- REMOTE_ONLY: o check segue sondando e o veredito é o de sempre ----------

_ENTRY_FALLBACK = {**ENTRY, "fallback_urls": ["https://mirror.test/exp-anual.csv"]}


def _head_ok(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(
        200,
        headers={
            "Content-Length": "4",
            "ETag": '"abc"',
            "Last-Modified": "Sat, 28 Nov 2026 07:14:16 GMT",
        },
    )


def _tudo_404(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(404)


def _so_o_espelho(request: httpx2.Request) -> httpx2.Response:
    if request.url.host == "example.test":
        return httpx2.Response(404)
    return _head_ok(request)


@pytest.mark.parametrize(
    ("entry", "handler", "reason"),
    [
        (ENTRY, _head_ok, "not-present"),
        (_ENTRY_FALLBACK, _head_ok, "not-present"),
        (_ENTRY_FALLBACK, _tudo_404, "remote-404"),
        (_ENTRY_FALLBACK, _so_o_espelho, "not-present"),
    ],
    ids=["head-ok", "com-fallback", "tudo-404", "so-o-espelho"],
)
@pytest.mark.parametrize("com_local", [False, True])
def test_remote_only_tem_o_mesmo_veredito_de_quem_nao_declara(
    tmp_path: Path, entry, handler, reason, com_local
):
    """Planejador (``local_path``, ``remote_size``, 404): igual ao sem política."""
    if com_local:
        _touch(tmp_path / "exp" / "exp-anual_2023@20261101.csv")
    sem, vistos_sem = _app(handler, None)
    com, vistos_com = _app(handler, FreshnessPolicy.REMOTE_ONLY)
    item_sem = sem.check_entry(entry, tmp_path)
    item_com = com.check_entry(entry, tmp_path)
    assert item_sem.reason == reason or com_local
    assert item_com.policy == "remote_only" and item_sem.policy is None
    assert dataclasses.replace(item_com, policy=None) == item_sem
    assert [(r.method, str(r.url)) for r in vistos_com] == [
        (r.method, str(r.url)) for r in vistos_sem
    ]
    assert item_com.current_local_path is None


# -- HEAD_FALLBACK_GET ------------------------------------------------------


def test_head_sem_validadores_range_uma_tentativa_e_nome_do_sync(tmp_path: Path):
    """Range que falha: uma tentativa só; ``local_path`` é o que o sync grava."""
    antiga = _touch(tmp_path / "exp" / "exp-anual_2023@20261101.csv")

    def handler(request: httpx2.Request) -> httpx2.Response:
        return (
            httpx2.Response(200) if request.method == "HEAD" else httpx2.Response(503)
        )

    app, seen = _app(handler, FreshnessPolicy.HEAD_FALLBACK_GET)
    item = app.check_entry(ENTRY, tmp_path)
    assert [r.method for r in seen] == ["HEAD", "GET"]
    assert (item.action, item.reason) == ("download", "no-validators")
    assert item.policy == "head_fallback_get"
    assert item.local_path == str(tmp_path / "exp" / f"exp-anual_2023@{HOJE}.csv")
    assert item.current_local_path == str(antiga)
    assert item.local_exists is True


def test_head_sem_validadores_sem_local_baixa_como_antes(tmp_path: Path):
    def handler(request: httpx2.Request) -> httpx2.Response:
        return (
            httpx2.Response(200) if request.method == "HEAD" else httpx2.Response(503)
        )

    app, _ = _app(handler, FreshnessPolicy.HEAD_FALLBACK_GET)
    item = app.check_entry(ENTRY, tmp_path)
    assert item.local_exists is False and item.current_local_path is None
    assert item.local_path.endswith(f"@{HOJE}.csv")


def test_range_compara_com_a_versao_local_pela_chave(tmp_path: Path):
    """O nome do sync leva a data de hoje: o tamanho vale contra a versão vigente."""

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.method == "HEAD":
            return httpx2.Response(200)
        assert request.headers["Range"] == "bytes=0-0"
        return httpx2.Response(
            206, headers={"Content-Range": "bytes 0-0/4"}, content=b"a"
        )

    vigente = _touch(tmp_path / "exp" / "exp-anual_2023@20261201.csv", b"a,b\n")
    app, seen = _app(handler, FreshnessPolicy.HEAD_FALLBACK_GET)
    item = app.check_entry(ENTRY, tmp_path)
    assert [r.method for r in seen] == ["HEAD", "GET"]
    assert (item.action, item.reason) == ("skip-up-to-date", "size-match-range-probe")
    assert item.remote_size == 4
    assert item.current_local_path == str(vigente)
    assert item.local_path.endswith(f"@{HOJE}.csv")


def test_range_com_tamanho_diferente_baixa(tmp_path: Path):
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.method == "HEAD":
            return httpx2.Response(200)
        return httpx2.Response(
            206, headers={"Content-Range": "bytes 0-0/9"}, content=b"a"
        )

    _touch(tmp_path / "exp" / "exp-anual_2023@20261201.csv", b"a,b\n")
    app, _ = _app(handler, FreshnessPolicy.HEAD_FALLBACK_GET)
    item = app.check_entry(ENTRY, tmp_path)
    assert (item.action, item.reason, item.remote_size) == (
        "download",
        "range-probe",
        9,
    )


def test_range_sem_tamanho_mas_com_etag_nao_descarta_o_validador(tmp_path: Path):
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.method == "HEAD":
            return httpx2.Response(200)
        return httpx2.Response(
            206,
            headers={"ETag": '"v7"', "Last-Modified": "Sat, 28 Nov 2026 07:14:16 GMT"},
            content=b"a",
        )

    app, _ = _app(handler, FreshnessPolicy.HEAD_FALLBACK_GET)
    item = app.check_entry(ENTRY, tmp_path)
    assert (item.action, item.reason) == ("download", "range-probe")
    assert item.remote_etag == '"v7"' and item.remote_size is None
    assert item.remote_last_modified == "Sat, 28 Nov 2026 07:14:16 GMT"
    assert item.remote_last_modified_source == "header"
    assert item.local_path.endswith("@20261128.csv")


def test_range_sem_nenhum_validador_cai_em_no_validators(tmp_path: Path):
    def handler(request: httpx2.Request) -> httpx2.Response:
        # Corpo comprimido: o Content-Length não é o tamanho real, o probe desiste.
        if request.method == "HEAD":
            return httpx2.Response(200)
        return httpx2.Response(200, headers={"Content-Encoding": "gzip"}, content=b"a")

    app, _ = _app(handler, FreshnessPolicy.HEAD_FALLBACK_GET)
    item = app.check_entry(ENTRY, tmp_path)
    assert (item.action, item.reason) == ("download", "no-validators")


@pytest.mark.parametrize("status", [400, 403, 405, 501])
def test_head_recusado_vai_ao_range_na_f2(tmp_path: Path, status: int):
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.method == "HEAD":
            return httpx2.Response(status)
        return httpx2.Response(
            206, headers={"Content-Range": "bytes 0-0/9"}, content=b"a"
        )

    app, seen = _app(handler, FreshnessPolicy.HEAD_FALLBACK_GET)
    item = app.check_entry(ENTRY, tmp_path)
    assert [r.method for r in seen] == ["HEAD", "GET"]
    assert (item.action, item.reason, item.remote_size) == (
        "download",
        "range-probe",
        9,
    )


def test_head_com_validadores_nao_usa_range(tmp_path: Path):
    app, seen = _app(_head_ok, FreshnessPolicy.HEAD_FALLBACK_GET)
    item = app.check_entry(ENTRY, tmp_path)
    assert [r.method for r in seen] == ["HEAD"] and item.remote_size == 4


# -- Sem política e HEAD_OR_MANIFEST: comportamento antigo ------------------


@pytest.mark.parametrize("policy", [None, FreshnessPolicy.HEAD_OR_MANIFEST])
def test_head_200_sem_validadores_nao_usa_range(tmp_path: Path, policy):
    app, seen = _app(_sem_validadores_head, policy)
    item = app.check_entry(ENTRY, tmp_path)
    assert [r.method for r in seen] == ["HEAD"]
    assert item.reason == "not-present" and item.current_local_path is None


@pytest.mark.parametrize("policy", [None, FreshnessPolicy.HEAD_OR_MANIFEST])
@pytest.mark.parametrize("status", [400, 501])
def test_head_400_e_501_nao_usam_range_fora_da_f2(tmp_path: Path, policy, status):
    app, seen = _app(lambda r: httpx2.Response(status), policy)
    item = app.check_entry(ENTRY, tmp_path)
    assert [r.method for r in seen] == ["HEAD"]
    assert item.action == "download"


@pytest.mark.parametrize("status", [403, 405])
def test_head_403_405_seguem_no_range_sem_politica(tmp_path: Path, status):
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.method == "HEAD":
            return httpx2.Response(status)
        return httpx2.Response(
            206, headers={"Content-Range": "bytes 0-0/9"}, content=b"a"
        )

    app, seen = _app(handler, None)
    item = app.check_entry(ENTRY, tmp_path)
    assert [r.method for r in seen] == ["HEAD", "GET"]
    assert item.reason == "range-probe" and item.policy is None


def test_sem_politica_head_sonda_normalmente(tmp_path: Path):
    app, seen = _app(_head_ok, None)
    item = app.check_entry(ENTRY, tmp_path)
    assert len(seen) == 1
    assert item.remote_etag == '"abc"' and item.reason == "not-present"
    assert item.policy is None


# -- Plano: campos opcionais -------------------------------------------------


def test_plano_serializa_policy_e_current_local_path_so_quando_ha(tmp_path: Path):
    app, _ = _app(_sem_validadores_head, FreshnessPolicy.HEAD_FALLBACK_GET)
    _touch(tmp_path / "exp" / "exp-anual_2023@20261101.csv")
    item = app.check_entry(ENTRY, tmp_path)
    plan = CheckPlan(
        fetcher="f", output_dir=str(tmp_path), generated_at="", items=[item]
    )
    data = plan.to_dict()["items"][0]
    assert data["policy"] == "head_fallback_get"
    assert data["current_local_path"].endswith("@20261101.csv")
    assert CheckPlan.from_json(plan.to_json()).items[0] == item
    puro = dataclasses.replace(item, policy=None, current_local_path=None)
    dados = CheckPlan(
        fetcher="f", output_dir="", generated_at="", items=[puro]
    ).to_dict()["items"][0]
    assert "policy" not in dados and "current_local_path" not in dados


# -- _current_local_version -------------------------------------------------


def test_current_local_version_sem_pasta_ou_sem_arquivo(tmp_path: Path):
    target = tmp_path / "exp" / "a_2023@20261201.csv"
    assert _current_local_version(target) is None
    _touch(tmp_path / "exp" / "outro_2023@20261201.csv")
    assert _current_local_version(target) is None


def test_current_local_version_escolhe_a_mais_nova_da_mesma_extensao(tmp_path: Path):
    _touch(tmp_path / "exp" / "a_2023@20261101.csv")
    _touch(tmp_path / "exp" / "a_2023@20261105.csv")
    _touch(tmp_path / "exp" / "a_2023@20261230.zip")
    _touch(tmp_path / "exp" / "a_2023@20261231.csv.tmp")
    target = tmp_path / "exp" / "a_2023@20261201.csv"
    assert _current_local_version(target) == tmp_path / "exp" / "a_2023@20261105.csv"


def test_current_local_version_carimbo_com_hora(tmp_path: Path):
    _touch(tmp_path / "exp" / "a@20261105T080000.csv")
    _touch(tmp_path / "exp" / "a@20261105T200000.csv")
    _touch(tmp_path / "exp" / "a@20261104.csv")
    got = _current_local_version(tmp_path / "exp" / "a@20261201.csv")
    assert got == tmp_path / "exp" / "a@20261105T200000.csv"


def test_current_local_version_conta_sidecar_sem_o_dado(tmp_path: Path):
    _touch(tmp_path / "exp" / "a_2023@20261101.csv.manifest.json", b"{}")
    target = tmp_path / "exp" / "a_2023@20261201.csv"
    assert _current_local_version(target) == tmp_path / "exp" / "a_2023@20261101.csv"


def test_current_local_version_arquivo_sem_carimbo_e_o_mais_antigo(tmp_path: Path):
    _touch(tmp_path / "exp" / "a_2023.csv")
    target = tmp_path / "exp" / "a_2023@20261201.csv"
    assert _current_local_version(target) == tmp_path / "exp" / "a_2023.csv"
    _touch(tmp_path / "exp" / "a_2023@20260101.csv")
    assert _current_local_version(target) == tmp_path / "exp" / "a_2023@20260101.csv"


@pytest.mark.parametrize("ext", ["pdf", "ods", "xlsx", "csv.gz", "tar.zst"])
def test_current_local_version_qualquer_extensao(tmp_path: Path, ext: str):
    _touch(tmp_path / "exp" / f"a@20261101.{ext}")
    got = _current_local_version(tmp_path / "exp" / f"a@20261201.{ext}")
    assert got == tmp_path / "exp" / f"a@20261101.{ext}"


def test_current_local_version_nao_confunde_extensoes_empilhadas(tmp_path: Path):
    _touch(tmp_path / "exp" / "a@20261101.csv.gz")
    _touch(tmp_path / "exp" / "a@20261102.csv.zip")
    _touch(tmp_path / "exp" / "a@20261103.csv")
    assert (
        _current_local_version(tmp_path / "exp" / "a@20261201.csv.gz")
        == tmp_path / "exp" / "a@20261101.csv.gz"
    )
    assert (
        _current_local_version(tmp_path / "exp" / "a@20261201.csv.zip")
        == tmp_path / "exp" / "a@20261102.csv.zip"
    )


# -- Comparação por chave respeita Last-Modified e ETag do Range --------------


def _range_405(headers: dict[str, str]):
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.method == "HEAD":
            return httpx2.Response(405)
        return httpx2.Response(
            206, headers={"Content-Range": "bytes 0-0/4", **headers}, content=b"a"
        )

    return handler


def _vigente(tmp_path: Path, etag: str | None = None) -> Path:
    arquivo = _touch(tmp_path / "exp" / "exp-anual_2023@20261101.csv", b"a,b\n")
    if etag is not None:
        Path(f"{arquivo}.manifest.json").write_text(
            json.dumps({"size_bytes": 4, "source_meta": {"etag": etag}}),
            encoding="utf-8",
        )
    return arquivo


@pytest.mark.parametrize(
    ("last_modified", "acao", "motivo", "sufixo"),
    [
        ("Thu, 10 Dec 2026 10:00:00 GMT", "download", "range-probe", "@20261210.csv"),
        (
            "Sun, 01 Nov 2026 10:00:00 GMT",
            "skip-up-to-date",
            "size-match-range-probe",
            "@20261101.csv",
        ),
        (
            "Wed, 28 Oct 2026 10:00:00 GMT",
            "skip-up-to-date",
            "size-match-range-probe",
            "@20261028.csv",
        ),
    ],
    ids=["lm-mais-novo", "lm-igual", "lm-mais-antigo"],
)
def test_range_por_chave_respeita_o_last_modified(
    tmp_path: Path, last_modified, acao, motivo, sufixo
):
    vigente = _vigente(tmp_path)
    app, _ = _app(
        _range_405({"Last-Modified": last_modified}), FreshnessPolicy.HEAD_FALLBACK_GET
    )
    item = app.check_entry(ENTRY, tmp_path)
    assert (item.action, item.reason) == (acao, motivo)
    assert item.local_path.endswith(sufixo)
    assert item.current_local_path == str(vigente)


def test_range_lm_mais_novo_e_o_resultado_do_main_sem_politica(tmp_path: Path):
    """O veredito de ``download`` é o mesmo de quem não declara política."""
    _vigente(tmp_path)
    cab = {"Last-Modified": "Thu, 10 Dec 2026 10:00:00 GMT"}
    sem, _ = _app(_range_405(cab), None)
    com, _ = _app(_range_405(cab), FreshnessPolicy.HEAD_FALLBACK_GET)
    a = sem.check_entry(ENTRY, tmp_path)
    b = com.check_entry(ENTRY, tmp_path)
    assert (a.action, a.reason, a.local_path) == (b.action, b.reason, b.local_path)


@pytest.mark.parametrize(
    ("etag_remoto", "etag_gravado", "acao"),
    [
        ('"novo"', '"velho"', "download"),
        ('"igual"', '"igual"', "skip-up-to-date"),
        ('"qualquer"', None, "skip-up-to-date"),
    ],
    ids=["diferente", "igual", "sidecar-sem-etag"],
)
def test_range_por_chave_respeita_o_etag(
    tmp_path: Path, etag_remoto, etag_gravado, acao
):
    _vigente(tmp_path, etag_gravado)
    app, _ = _app(_range_405({"ETag": etag_remoto}), FreshnessPolicy.HEAD_FALLBACK_GET)
    item = app.check_entry(ENTRY, tmp_path)
    assert item.action == acao
    assert item.remote_etag == etag_remoto


def test_range_head_200_sem_validadores_tambem_respeita_o_last_modified(tmp_path: Path):
    _vigente(tmp_path)

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.method == "HEAD":
            return httpx2.Response(200)
        return httpx2.Response(
            206,
            headers={
                "Content-Range": "bytes 0-0/4",
                "Last-Modified": "Thu, 10 Dec 2026 10:00:00 GMT",
            },
            content=b"a",
        )

    app, _ = _app(handler, FreshnessPolicy.HEAD_FALLBACK_GET)
    item = app.check_entry(ENTRY, tmp_path)
    assert (item.action, item.reason) == ("download", "range-probe")
