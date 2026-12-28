"""Gancho de descoberta: a falha de listagem vira erro do ``sync`` e item do ``check``.

Cada fetcher que tinha a cópia do gancho (antt, ons, pdet, pgfn, bcb-microdados) é
reproduzido aqui pela declaração que o substitui, e o comportamento observável
(código de saída, ids e mensagens dos erros, plano do ``check``) é conferido.
"""

from __future__ import annotations

import contextlib
import functools
import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from quantilica.cli import discovery
from quantilica.cli.discovery import (
    DiscoveryFailure,
    DiscoveryReport,
    DiscoverySpec,
)
from quantilica.cli.sdk import EXIT_SYNC_PARTIAL, CheckPlanItem, FetcherApp
from tests.test_sdk import ALIASES, GROUPS, _grouped, make_app, sample_list_datasets

runner = CliRunner()


def _stub_host(app: FetcherApp) -> list[int]:
    """Download e frescor sem rede (o gancho se liga por cima, depois disto)."""
    calls: list[int] = []

    def download(entries, output_dir, workers=4, **kwargs):
        calls.append(len(entries))
        return len(entries), len(entries), []

    def check_entry(entry: dict, output_dir: Path) -> CheckPlanItem:
        return CheckPlanItem(
            dataset=entry["group"],
            id=entry["id"],
            url=entry["url"],
            partition=None,
            local_path=str(output_dir / entry["id"]),
            remote_etag=None,
            remote_last_modified=None,
            remote_size=None,
            local_exists=False,
            action="download",
            reason="not-present",
            entry=dict(entry),
        )

    app.download_datasets = download  # type: ignore[method-assign]
    app.check_entry = check_entry  # type: ignore[method-assign]
    return calls


def _sync(app: FetcherApp, tmp_path: Path, *extra: str) -> tuple[int, dict[str, Any]]:
    out = tmp_path / "resumo.json"
    result = runner.invoke(
        _grouped(app.app),
        ["fd", "sync", "-o", str(tmp_path), "--summary-json", str(out), *extra],
    )
    return result.exit_code, json.loads(
        out.read_text(encoding="utf-8")
    ) if out.exists() else {}


def _check(app: FetcherApp, tmp_path: Path) -> tuple[Any, dict[str, Any]]:
    plan = tmp_path / "plano.json"
    result = runner.invoke(app.app, ["check", "-o", str(tmp_path), "--out", str(plan)])
    return result, json.loads(plan.read_text(encoding="utf-8")) if plan.exists() else {}


def _failures_of(table: dict[str, list[DiscoveryFailure]]):
    return lambda group: table.get(group, [])


IMP = [
    DiscoveryFailure(
        group="imp",
        item="pacote-x",
        error="HTTP 503 do CKAN",
        url="https://example.test/x",
        error_class="RuntimeError",
    )
]


# --- antt / ons: um erro por grupo, causas juntas, ``check`` tolera -----------


def test_sync_direto_conta_o_erro_do_grupo_e_sai_parcial(tmp_path: Path) -> None:
    app = make_app()
    calls = _stub_host(app)
    app.discovery_report(DiscoverySpec(failures=_failures_of({"imp": IMP})))
    code, summary = _sync(app, tmp_path)
    assert code == EXIT_SYNC_PARTIAL
    assert calls == [2]
    assert summary["errors"] == [
        {"id": "descoberta:imp", "message": "pacote-x: RuntimeError: HTTP 503 do CKAN"}
    ]


def test_sync_sem_nada_baixado_por_causa_so_da_descoberta_sai_um(
    tmp_path: Path,
) -> None:
    app = make_app()
    _stub_host(app)

    def nada(entries, output_dir, workers=4, **kwargs):
        return 0, 0, []

    app.download_datasets = nada  # type: ignore[method-assign]
    app.discovery_report(DiscoverySpec(failures=_failures_of({"imp": IMP})))
    code, _ = _sync(app, tmp_path, "imp")
    assert code == 1


def test_sem_falhas_o_sync_sai_zero_e_nao_ganha_erros(tmp_path: Path) -> None:
    app = make_app()
    _stub_host(app)
    app.discovery_report(DiscoverySpec(failures=_failures_of({})))
    code, summary = _sync(app, tmp_path)
    assert code == 0
    assert summary["errors"] == []


def test_check_tolera_a_falha_grava_o_plano_e_sai_zero(tmp_path: Path) -> None:
    app = make_app()
    _stub_host(app)
    app.discovery_report(DiscoverySpec(failures=_failures_of({"imp": IMP})))
    result, plan = _check(app, tmp_path)
    assert result.exit_code == 0, result.output
    por_acao = {i["id"]: (i["action"], i["reason"]) for i in plan["items"]}
    assert por_acao == {
        "exp-monthly": ("download", "not-present"),
        "imp-monthly": ("download", "not-present"),
        "listing-error:imp:pacote-x": ("skip-unavailable", "listing-error"),
    }
    item = next(i for i in plan["items"] if i["reason"] == "listing-error")
    assert item["dataset"] == "imp"
    assert item["entry"] == {
        "id": "listing-error:imp:pacote-x",
        "group": "imp",
        "dataset": "imp",
        "url": "https://example.test/x",
        "type": "listing-error",
        "error": "HTTP 503 do CKAN",
        "error_class": "RuntimeError",
    }


def test_do_check_ao_sync_from_plan_a_falha_sai_parcial(tmp_path: Path) -> None:
    """Contrato de ponta a ponta: o ``check`` sai 0 e o ``sync --from-plan`` sai 3."""
    app = make_app()
    _stub_host(app)
    app.discovery_report(DiscoverySpec(failures=_failures_of({"imp": IMP})))
    result, _ = _check(app, tmp_path)
    assert result.exit_code == 0
    code, summary = _sync(app, tmp_path, "--from-plan", str(tmp_path / "plano.json"))
    assert code == EXIT_SYNC_PARTIAL
    assert [e["id"] for e in summary["errors"]] == ["listing-error:imp:pacote-x"]


def test_grupo_que_so_tem_falha_ainda_grava_o_plano_no_check(tmp_path: Path) -> None:
    """A sentinela impede o ``check`` de tratar o grupo sem arquivo como vazio."""
    app = make_app(
        list_datasets=lambda g: [] if g == "imp" else sample_list_datasets(g)
    )
    _stub_host(app)
    app.discovery_report(DiscoverySpec(failures=_failures_of({"imp": IMP})))
    result, plan = _check(app, tmp_path)
    assert result.exit_code == 0, result.output
    assert [i["reason"] for i in plan["items"]] == ["not-present", "listing-error"]


def test_o_list_nao_consulta_o_gancho_nem_loga(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logged: list[str] = []
    monkeypatch.setattr(
        discovery.logger, "error", lambda msg, *args: logged.append(msg % args)
    )
    app = make_app()
    _stub_host(app)
    app.discovery_report(DiscoverySpec(failures=_failures_of({"imp": IMP})))
    result = runner.invoke(_grouped(app.app), ["fd", "list"])
    assert result.exit_code == 0, result.output
    assert logged == []
    assert app.discovery is not None
    assert app.discovery.pending == {}


def test_a_falha_fica_pendente_por_grupo_ate_ser_reportada() -> None:
    app = make_app()
    _stub_host(app)
    report = app.discovery_report(DiscoverySpec(failures=_failures_of({"imp": IMP})))
    app._list_catalog(["imp", "exp"])
    assert list(report.pending) == ["imp"]
    assert report.take() == {"imp": IMP}
    assert report.pending == {}


def test_listagem_que_volta_a_dar_certo_limpa_a_falha_pendente() -> None:
    estado = {"imp": list(IMP)}
    app = make_app()
    _stub_host(app)
    report = app.discovery_report(DiscoverySpec(failures=lambda g: estado.get(g, [])))
    app._list_catalog(["imp"])
    assert list(report.pending) == ["imp"]
    estado["imp"] = []
    app._list_catalog(["imp"])
    assert report.pending == {}


def test_max_causes_corta_a_mensagem_do_grupo(tmp_path: Path) -> None:
    falhas = [
        DiscoveryFailure(group="imp", item=f"p{i}", error=f"e{i}", error_class="E")
        for i in range(7)
    ]
    app = make_app()
    _stub_host(app)
    app.discovery_report(DiscoverySpec(failures=_failures_of({"imp": falhas})))
    _, summary = _sync(app, tmp_path)
    (erro,) = summary["errors"]
    assert erro["message"] == (
        "p0: E: e0; p1: E: e1; p2: E: e2; p3: E: e3; p4: E: e4; (+2 falha(s))"
    )


def test_causa_sem_classe_omite_a_classe_e_sem_item_omite_o_item() -> None:
    assert str(DiscoveryFailure(group="g", item="i", error="x")) == "i: x"
    assert str(DiscoveryFailure(group="g", item="i", error="x", error_class="E")) == (
        "i: E: x"
    )
    assert str(DiscoveryFailure(group="g", item="", error="x")) == "x"


def test_groups_expande_o_grupo_pedido_em_canonicos(tmp_path: Path) -> None:
    pedidos: list[str] = []

    def failures(canon: str) -> list[DiscoveryFailure]:
        pedidos.append(canon)
        return IMP if canon == "imp" else []

    app = make_app()
    _stub_host(app)
    app.discovery_report(
        DiscoverySpec(
            failures=failures,
            groups=lambda g: app.aliases.get(g, [g]),
        ),
    )
    app._list_catalog(["trade"])
    assert pedidos == ["exp", "imp"]


def test_tolerate_envolve_so_a_listagem_do_check(tmp_path: Path) -> None:
    eventos: list[str] = []

    @contextlib.contextmanager
    def tolerate():
        eventos.append("entra")
        try:
            yield
        finally:
            eventos.append("sai")

    app = make_app(list_datasets=lambda g: (eventos.append(f"lista {g}"), [])[1])
    _stub_host(app)
    app.discovery_report(
        DiscoverySpec(
            failures=_failures_of({}),
            tolerate=tolerate,
        ),
    )
    app._list_catalog(["exp"])
    assert eventos == ["lista exp"]
    eventos.clear()
    _check(app, tmp_path)
    assert eventos[:3] == ["entra", "lista exp", "sai"]
    assert eventos.count("entra") == 2


# --- pgfn / pdet: um erro por falha, ``error_for`` e rótulo do plano ---------


def test_erro_por_falha_com_id_e_mensagem_do_fetcher(tmp_path: Path) -> None:
    falhas = [
        DiscoveryFailure(
            group="imp", item="2026_trimestre_03", error="ausente", url="u"
        ),
        DiscoveryFailure(
            group="imp", item="2026_trimestre_04", error="ausente", url="u"
        ),
    ]
    app = make_app()
    _stub_host(app)
    app.discovery_report(
        DiscoverySpec(
            failures=_failures_of({"imp": falhas}),
            error_for=lambda f: (f"descoberta:{f.group}:{f.item}", f.error),
        ),
    )
    code, summary = _sync(app, tmp_path)
    assert code == EXIT_SYNC_PARTIAL
    assert summary["errors"] == [
        {"id": "descoberta:imp:2026_trimestre_03", "message": "ausente"},
        {"id": "descoberta:imp:2026_trimestre_04", "message": "ausente"},
    ]


def test_listing_devolve_entradas_e_falhas_juntas_e_o_rotulo_vai_ao_plano(
    tmp_path: Path,
) -> None:
    chamadas: list[str] = []

    def listing(group: str):
        chamadas.append(group)
        falha = DiscoveryFailure(
            group=group,
            item="caged-2020-for",
            error="LIST recusado",
            url="ftp://ftp.example.test",
            error_class="OSError",
            dataset="caged-2020-for",
        )
        return sample_list_datasets(group), [falha] if group == "imp" else []

    app = make_app(
        list_datasets=lambda g: pytest.fail("o listing substitui o list_datasets")
    )
    _stub_host(app)
    app.discovery_report(
        DiscoverySpec(
            listing=listing,
            error_for=lambda f: (f"descoberta:{f.item}", f"{f.error_class}: {f.error}"),
        ),
    )
    code, summary = _sync(app, tmp_path)
    assert code == EXIT_SYNC_PARTIAL
    assert summary["errors"] == [
        {"id": "descoberta:caged-2020-for", "message": "OSError: LIST recusado"}
    ]
    assert chamadas == ["exp", "imp"]
    _, plan = _check(app, tmp_path)
    item = next(i for i in plan["items"] if i["reason"] == "listing-error")
    assert item["dataset"] == "caged-2020-for"
    assert item["id"] == "listing-error:imp:caged-2020-for"
    assert item["entry"]["group"] == item["entry"]["dataset"] == "caged-2020-for"


# --- bcb-microdados: o ``check`` aborta em vez de tolerar ---------------------


def test_on_check_abort_sai_um_sem_gravar_plano_e_loga(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    logged: list[str] = []
    monkeypatch.setattr(
        discovery.logger, "error", lambda msg, *args: logged.append(msg % args)
    )
    falhas = [
        DiscoveryFailure(group="imp", item="imp", error="descoberta desligada"),
        DiscoveryFailure(group="imp", item="2026-01", error="listagem falhou"),
    ]
    app = make_app()
    _stub_host(app)
    app.discovery_report(
        DiscoverySpec(
            failures=_failures_of({"imp": falhas}), on_check="abort", max_causes=None
        ),
    )
    result, plan = _check(app, tmp_path)
    assert result.exit_code == 1
    assert plan == {}
    assert logged == [
        "comex-fetcher: descoberta do grupo imp falhou: imp: descoberta desligada",
        "comex-fetcher: descoberta do grupo imp falhou: 2026-01: listagem falhou",
        "comex-fetcher: check abortado, descoberta falhou em: imp",
    ]


def test_on_check_abort_sem_falha_checa_normalmente(tmp_path: Path) -> None:
    app = make_app()
    _stub_host(app)
    app.discovery_report(DiscoverySpec(failures=_failures_of({}), on_check="abort"))
    result, plan = _check(app, tmp_path)
    assert result.exit_code == 0, result.output
    assert len(plan["items"]) == 2


def test_on_check_abort_mantem_o_erro_do_sync_com_todas_as_causas(
    tmp_path: Path,
) -> None:
    falhas = [
        DiscoveryFailure(group="imp", item=f"i{i}", error="falhou") for i in range(8)
    ]
    app = make_app()
    _stub_host(app)
    app.discovery_report(
        DiscoverySpec(
            failures=_failures_of({"imp": falhas}), on_check="abort", max_causes=None
        ),
    )
    code, summary = _sync(app, tmp_path)
    assert code == EXIT_SYNC_PARTIAL
    (erro,) = summary["errors"]
    assert erro["id"] == "descoberta:imp"
    assert erro["message"] == "; ".join(f"i{i}: falhou" for i in range(8))


# --- Contrato do gancho --------------------------------------------------------


def test_o_estado_fica_no_app_e_o_metodo_do_app_liga_o_gancho() -> None:
    app = make_app()
    _stub_host(app)
    assert app.discovery is None
    report = app.discovery_report(DiscoverySpec(failures=_failures_of({})))
    assert isinstance(report, DiscoveryReport)
    assert app.discovery is report


def test_ligar_duas_vezes_e_declaracao_invalida_sao_recusadas() -> None:
    app = make_app()
    _stub_host(app)
    with pytest.raises(ValueError, match="só um dos dois"):
        app.discovery_report(DiscoverySpec())
    with pytest.raises(ValueError, match="só um dos dois"):
        app.discovery_report(
            DiscoverySpec(failures=_failures_of({}), listing=lambda g: ([], [])),
        )
    app.discovery_report(DiscoverySpec(failures=_failures_of({})))
    with pytest.raises(ValueError, match="já está ligado"):
        app.discovery_report(DiscoverySpec(failures=_failures_of({})))


def _espia_check_entry(app: FetcherApp, vistos: list[str]) -> None:
    original = app.check_entry

    def espia(entry: dict, output_dir: Path) -> CheckPlanItem:
        vistos.append(entry["id"])
        return original(entry, output_dir)

    app.check_entry = espia  # type: ignore[method-assign]


@pytest.mark.parametrize("ligar_antes", [True, False])
def test_a_ordem_entre_discovery_report_e_a_troca_de_metodos_nao_importa(
    tmp_path: Path, ligar_antes: bool
) -> None:
    """``check_entry`` e ``download_datasets`` atribuídos antes ou depois dão o mesmo."""
    app = make_app()
    vistos: list[str] = []
    spec = DiscoverySpec(failures=_failures_of({"imp": IMP}))
    if ligar_antes:
        app.discovery_report(spec)
    _stub_host(app)
    _espia_check_entry(app, vistos)
    if not ligar_antes:
        app.discovery_report(spec)
    result, plan = _check(app, tmp_path)
    assert result.exit_code == 0, result.output
    assert [(i["id"], i["action"], i["reason"]) for i in plan["items"]] == [
        ("exp-monthly", "download", "not-present"),
        ("imp-monthly", "download", "not-present"),
        ("listing-error:imp:pacote-x", "skip-unavailable", "listing-error"),
    ]
    assert vistos == ["exp-monthly", "imp-monthly"]
    code, summary = _sync(app, tmp_path)
    assert code == EXIT_SYNC_PARTIAL
    assert [e["id"] for e in summary["errors"]] == ["descoberta:imp"]


def test_metodos_definidos_na_classe_do_fetcher_tambem_valem(tmp_path: Path) -> None:
    class MeuApp(FetcherApp):
        def download_datasets(self, entries, output_dir, workers=4, *, force=False):
            return len(entries), len(entries), []

        def check_entry(self, entry: dict, output_dir: Path) -> CheckPlanItem:
            raise AssertionError("a sentinela não passa pelo check_entry do fetcher")

        def check_datasets(self, entries, output_dir, workers=4):
            return super().check_datasets(
                [e for e in entries if e.get("type") == "listing-error"],
                output_dir,
                workers,
            )

    app = MeuApp(
        name="comex-fetcher",
        groups_dict=GROUPS,
        aliases_dict=ALIASES,
        list_datasets=sample_list_datasets,
    )
    app.discovery_report(DiscoverySpec(failures=_failures_of({"imp": IMP})))
    result, plan = _check(app, tmp_path)
    assert result.exit_code == 0, result.output
    assert [i["reason"] for i in plan["items"]] == ["listing-error"]
    code, summary = _sync(app, tmp_path)
    assert code == EXIT_SYNC_PARTIAL
    assert [e["id"] for e in summary["errors"]] == ["descoberta:imp"]


def test_check_entry_direto_na_sentinela_devolve_o_item_do_plano() -> None:
    app = make_app()
    sentinela = {"id": "listing-error:g:i", "group": "g", "type": "listing-error"}
    item = app.check_entry(sentinela, Path("."))
    assert (item.action, item.reason, item.dataset) == (
        "skip-unavailable",
        "listing-error",
        "g",
    )


# --- Pendência entre comandos, logs, texto do erro, dry-run ----------------------


def test_list_seguido_de_sync_de_outro_grupo_nao_acusa_o_grupo_nao_pedido(
    tmp_path: Path,
) -> None:
    app = make_app()
    _stub_host(app)
    app.discovery_report(DiscoverySpec(failures=_failures_of({"imp": IMP})))
    runner.invoke(_grouped(app.app), ["fd", "list"])
    app._list_catalog(["imp"])  # um comando que listou e não reportou
    assert app.discovery is not None and list(app.discovery.pending) == ["imp"]
    code, summary = _sync(app, tmp_path, "exp")
    assert code == 0
    assert summary["errors"] == []
    assert app.discovery.pending == {}


def test_sync_from_plan_nao_herda_pendencia_de_um_comando_anterior(
    tmp_path: Path,
) -> None:
    app = make_app()
    _stub_host(app)
    app.discovery_report(DiscoverySpec(failures=_failures_of({"imp": IMP})))
    sem_falha = make_app()
    _stub_host(sem_falha)
    plano = tmp_path / "plano.json"
    runner.invoke(sem_falha.app, ["check", "-o", str(tmp_path), "--out", str(plano)])
    app._list_catalog(["imp"])
    code, summary = _sync(app, tmp_path, "--from-plan", str(plano))
    assert code == 0, summary
    assert summary["errors"] == []


def test_cada_falha_gera_uma_linha_error_por_comando_pelo_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    logged: list[str] = []
    monkeypatch.setattr(
        discovery.logger, "error", lambda msg, *args: logged.append(msg % args)
    )
    falhas = [
        DiscoveryFailure(group="imp", item="a", error="x", error_class="E"),
        DiscoveryFailure(group="imp", item="b", error="y", error_class="E"),
    ]
    app = make_app()
    _stub_host(app)
    app.discovery_report(DiscoverySpec(failures=_failures_of({"imp": falhas})))
    _sync(app, tmp_path)
    assert logged == [
        "comex-fetcher: descoberta do grupo imp falhou: a: E: x",
        "comex-fetcher: descoberta do grupo imp falhou: b: E: y",
    ]
    logged.clear()
    _check(app, tmp_path)
    assert len(logged) == 2


def test_causa_vazia_nao_deixa_dois_pontos_solto_no_fim(tmp_path: Path) -> None:
    falha = DiscoveryFailure(group="imp", item="pacote", error="", error_class="E")
    assert str(falha) == "pacote: E"
    app = make_app()
    _stub_host(app)
    app.discovery_report(DiscoverySpec(failures=_failures_of({"imp": [falha]})))
    _, summary = _sync(app, tmp_path)
    assert summary["errors"] == [{"id": "descoberta:imp", "message": "pacote: E"}]


def test_dry_run_com_falha_de_descoberta_reporta_e_sai_um(tmp_path: Path) -> None:
    app = make_app()
    _stub_host(app)
    app.discovery_report(DiscoverySpec(failures=_failures_of({"imp": IMP})))
    code, summary = _sync(app, tmp_path, "--dry-run")
    assert code == 1
    assert [e["id"] for e in summary["errors"]] == ["descoberta:imp"]


def test_grupo_sem_nenhuma_entrada_e_com_falha_sai_um_e_reporta_a_causa(
    tmp_path: Path,
) -> None:
    app = make_app(list_datasets=lambda g: [])
    _stub_host(app)
    app.discovery_report(DiscoverySpec(failures=_failures_of({"imp": IMP})))
    code, summary = _sync(app, tmp_path, "imp")
    assert code == 1
    assert [e["id"] for e in summary["errors"]] == ["descoberta:imp"]
    assert "catálogo vazio" in summary["error"]


# --- Paridade com a cópia que o fetcher mantinha ------------------------------

_TOLERANT_LISTING = False


class _AppComACopia(FetcherApp):
    """A cópia do gancho que o ons-fetcher e o antt-fetcher mantinham no plugin."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._falhas_descoberta: dict[str, list[str]] = {}
        self.list_datasets = self.listar_grupo

    def listar_grupo(self, group: str) -> list[dict[str, Any]]:
        entries = sample_list_datasets(group)
        registros = [f for f in IMP if f.group == group]
        if not registros:
            self._falhas_descoberta.pop(group, None)
            return entries
        if _TOLERANT_LISTING:
            return [*entries, *(_sentinela_da_copia(group, r) for r in registros)]
        self._falhas_descoberta[group] = [str(r) for r in registros]
        return entries

    def download_datasets(self, entries, output_dir, workers=4, *, force=False):
        falhas, self._falhas_descoberta = self._falhas_descoberta, {}
        downloaded, total, errors = len(entries), len(entries), []
        erros = [(f"descoberta:{g}", "; ".join(c)) for g, c in sorted(falhas.items())]
        return downloaded, total + len(erros), errors + erros

    def check_entry(self, entry: dict[str, Any], output_dir: Path) -> CheckPlanItem:
        if entry.get("type") == "listing-error":
            return CheckPlanItem(
                dataset=str(entry.get("group") or "datasets"),
                id=str(entry.get("id", "unknown")),
                url=str(entry.get("url", "")),
                partition=None,
                local_path="",
                remote_etag=None,
                remote_last_modified=None,
                remote_size=None,
                local_exists=False,
                action="skip-unavailable",
                reason="listing-error",
                entry=dict(entry),
            )
        return CheckPlanItem(
            dataset=entry["group"],
            id=entry["id"],
            url=entry["url"],
            partition=None,
            local_path=str(output_dir / entry["id"]),
            remote_etag=None,
            remote_last_modified=None,
            remote_size=None,
            local_exists=False,
            action="download",
            reason="not-present",
            entry=dict(entry),
        )


def _sentinela_da_copia(grupo: str, falha: DiscoveryFailure) -> dict[str, Any]:
    return {
        "id": f"listing-error:{grupo}:{falha.item}",
        "group": grupo,
        "dataset": grupo,
        "url": falha.url,
        "type": "listing-error",
        "error": falha.error,
        "error_class": falha.error_class,
    }


def _tolerar_da_copia(callback: Any) -> Any:
    @functools.wraps(callback)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        global _TOLERANT_LISTING
        anterior, _TOLERANT_LISTING = _TOLERANT_LISTING, True
        try:
            return callback(*args, **kwargs)
        finally:
            _TOLERANT_LISTING = anterior

    return wrapper


def _app_com_a_copia() -> FetcherApp:

    app = _AppComACopia(
        name="comex-fetcher",
        groups_dict=GROUPS,
        aliases_dict=ALIASES,
        list_datasets=sample_list_datasets,
    )
    for info in app.app.registered_commands:
        if info.name == "check" and info.callback is not None:
            info.callback = _tolerar_da_copia(info.callback)
    return app


def _app_com_o_gancho() -> FetcherApp:
    app = make_app()
    app.download_datasets = lambda entries, output_dir, workers=4, **kw: (
        len(entries),
        len(entries),
        [],
    )
    app.check_entry = _AppComACopia.check_entry.__get__(app)
    app.discovery_report(DiscoverySpec(failures=_failures_of({"imp": IMP})))
    return app


def _sem_hora(plan: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in plan.items() if k != "generated_at"}


def test_o_gancho_reproduz_a_copia_do_fetcher_no_sync_e_no_check(
    tmp_path: Path,
) -> None:
    antigo, novo = tmp_path / "antigo", tmp_path / "novo"
    antigo.mkdir()
    novo.mkdir()
    copia, gancho = _app_com_a_copia(), _app_com_o_gancho()
    codigo_novo, resumo_novo = _sync(gancho, novo)
    codigo_antigo, resumo_antigo = _sync(copia, antigo)
    assert codigo_novo == codigo_antigo == EXIT_SYNC_PARTIAL
    for chave in ("started_at", "finished_at", "duration_seconds"):
        resumo_novo.pop(chave), resumo_antigo.pop(chave)
    assert resumo_novo == resumo_antigo
    plano_novo = _check(gancho, novo)[1]
    plano_antigo = _check(copia, antigo)[1]
    for plano, base in ((plano_novo, novo), (plano_antigo, antigo)):
        plano["output_dir"] = plano["output_dir"].replace(str(base), "BASE")
        for item in plano["items"]:
            item["local_path"] = item["local_path"].replace(str(base), "BASE")
    assert _sem_hora(plano_novo) == _sem_hora(plano_antigo)
