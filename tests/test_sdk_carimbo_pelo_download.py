"""``stamp_from_response``: o carimbo do nome pelo arquivo baixado.

O servidor de mentira responde ao HEAD com a data D-1 e ao GET com a data D (a
fonte regravou o arquivo entre a consulta e o download). Desligado, o nome da
consulta vale e o conteúdo novo sobrescreve a edição velha; ligado, o arquivo vai
para ``@D`` e a edição anterior fica intacta.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import inspect
import json
import os
from pathlib import Path
from typing import Any

import pytest
from quantilica.core.http import HttpClient
from quantilica.core.manifests import read_manifest_sidecar
from typer.testing import CliRunner

from quantilica.cli.sdk import CheckPlan, FetcherApp
from tests.fake_http_server import BODY, FakeServer
from tests.test_sdk import _grouped

runner = CliRunner()

# O parâmetro vem do core (``HttpClient.download_with_manifest``); com um core
# anterior ao carimbo pelo download, o app o ignora e estes testes não se aplicam.
pytestmark = pytest.mark.skipif(
    "target_for_last_modified"
    not in inspect.signature(HttpClient.download_with_manifest).parameters,
    reason="o quantilica-core instalado não tem target_for_last_modified",
)

D1 = "Mon, 21 Dec 2026 18:00:00 GMT"
D = "Tue, 22 Dec 2026 03:54:48 GMT"
D_TARDE = "Tue, 22 Dec 2026 15:10:00 GMT"
ANTIGA = b"a;b\n1;2\n"
NOVA = BODY
GROUPS = {"exp": {"name": "Exportações"}}


def sha(dado: bytes) -> str:
    return hashlib.sha256(dado).hexdigest()


def path_builder(output_dir: Path, entry: dict[str, Any], last_modified: Any) -> Path:
    dia = last_modified or dt.date.today()
    return output_dir / "exp" / f"{entry['id']}@{dia:%Y%m%d}.csv"


class AppCarimbada(FetcherApp):
    stamp_from_response = True


def montar(
    server: FakeServer, *, ligado: bool, **extra: Any
) -> tuple[FetcherApp, dict[str, Any]]:
    entry = {
        "group": "exp",
        "id": "inf-diario",
        "ext": "csv",
        "year": 2026,
        "url": server.url("/inf_diario.csv"),
    }
    classe = AppCarimbada if ligado else FetcherApp
    app = classe(
        name="demo-fetcher",
        groups_dict=GROUPS,
        aliases_dict={},
        list_datasets=lambda group: [dict(entry)],
        path_builder=path_builder,
        client=HttpClient(attempts=1, retry_base_delay=0.0),
        **extra,
    )
    return app, entry


def servidor(*, head: str | None = D1, get: str | None = D) -> FakeServer:
    server = FakeServer(body_delay=0.0)
    server.body = NOVA
    server.head_last_modified = head
    server.get_last_modified = get
    return server


def edicao_antiga(
    pasta: Path, nome: str, dado: bytes = ANTIGA, quando: str = D1
) -> Path:
    """Uma edição já baixada, com o manifesto e o mtime do Last-Modified dela."""
    caminho = pasta / "exp" / nome
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_bytes(dado)
    caminho.with_name(f"{nome}.manifest.json").write_text(
        json.dumps(
            {
                "manifest_version": 2,
                "source_id": "demo",
                "dataset_id": "exp",
                "producer": "demo-fetcher",
                "sha256": sha(dado),
                "size_bytes": len(dado),
                "url": "http://x.test/inf_diario.csv",
                "path": str(caminho),
                "fetched_at": "2026-12-21T19:00:00Z",
                "source_meta": None,
            }
        ),
        encoding="utf-8",
    )
    epoca = dt.datetime.strptime(quando, "%a, %d %b %Y %H:%M:%S GMT")
    ts = epoca.replace(tzinfo=dt.UTC).timestamp() - 3600  # antes do Last-Modified
    os.utime(caminho, (ts, ts))
    return caminho


def retrato(caminho: Path) -> tuple[bytes, bytes, int]:
    sidecar = caminho.with_name(f"{caminho.name}.manifest.json")
    return caminho.read_bytes(), sidecar.read_bytes(), caminho.stat().st_mtime_ns


def nomes(pasta: Path) -> list[str]:
    return sorted(p.name for p in (pasta / "exp").iterdir())


# --------------------------------------------------------------------------
# download_entry
# --------------------------------------------------------------------------


def test_o_padrao_e_desligado() -> None:
    assert FetcherApp.stamp_from_response is False


def test_ligado_grava_em_d_e_deixa_a_edicao_anterior_intacta(tmp_path: Path) -> None:
    antiga = edicao_antiga(tmp_path, "inf-diario@20261221.csv")
    antes = retrato(antiga)
    with servidor() as server:
        app, entry = montar(server, ligado=True)
        saved = app.download_entry(entry, tmp_path)
        gets = server.count("GET")

    nova = tmp_path / "exp" / "inf-diario@20261222.csv"
    assert saved == nova
    assert nova.read_bytes() == NOVA
    assert retrato(antiga) == antes
    manifesto = read_manifest_sidecar(nova)
    assert manifesto is not None
    assert manifesto.path == str(nova.absolute())
    assert manifesto.sha256 == sha(NOVA)
    assert manifesto.source_meta is not None
    assert manifesto.source_meta.last_modified == "2026-12-22T03:54:48Z"
    assert gets == 1
    assert nomes(tmp_path) == [
        "inf-diario@20261221.csv",
        "inf-diario@20261221.csv.manifest.json",
        "inf-diario@20261222.csv",
        "inf-diario@20261222.csv.manifest.json",
    ]


def test_desligado_e_o_comportamento_de_hoje(tmp_path: Path) -> None:
    antiga = edicao_antiga(tmp_path, "inf-diario@20261221.csv")
    with servidor() as server:
        app, entry = montar(server, ligado=False)
        saved = app.download_entry(entry, tmp_path)

    # O nome da consulta (D-1) vale e o conteúdo novo sobrescreve a edição velha.
    assert saved == antiga
    assert antiga.read_bytes() == NOVA
    assert nomes(tmp_path) == [
        "inf-diario@20261221.csv",
        "inf-diario@20261221.csv.manifest.json",
    ]


def test_ligado_e_desligado_fazem_as_mesmas_requisicoes(tmp_path: Path) -> None:
    contagens = {}
    for ligado in (False, True):
        pasta = tmp_path / str(ligado)
        edicao_antiga(pasta, "inf-diario@20261221.csv")
        with servidor() as server:
            app, entry = montar(server, ligado=ligado)
            app.download_entry(entry, pasta)
            contagens[ligado] = [m for _, m, _ in server.arrivals]
    assert contagens[True] == contagens[False]


def test_head_e_get_concordam_os_nomes_sao_identicos(tmp_path: Path) -> None:
    saidas = {}
    for ligado in (False, True):
        pasta = tmp_path / str(ligado)
        with servidor(head=D, get=D) as server:
            app, entry = montar(server, ligado=ligado)
            saved = app.download_entry(entry, pasta)
        saidas[ligado] = saved.relative_to(pasta)
        assert saved.name == "inf-diario@20261222.csv"
        assert nomes(pasta) == [
            "inf-diario@20261222.csv",
            "inf-diario@20261222.csv.manifest.json",
        ]
    assert saidas[True] == saidas[False]


def test_mesmo_dia_conteudo_diferente_vai_ao_nome_com_hora(tmp_path: Path) -> None:
    primeira = edicao_antiga(tmp_path, "inf-diario@20261222.csv", quando=D)
    antes = retrato(primeira)
    with servidor(head=D_TARDE, get=D_TARDE) as server:
        app, entry = montar(server, ligado=True)
        saved = app.download_entry(entry, tmp_path)

    assert saved == tmp_path / "exp" / "inf-diario@20261222T151000.csv"
    assert saved.read_bytes() == NOVA
    assert retrato(primeira) == antes


def test_mesmo_conteudo_nao_duplica(tmp_path: Path) -> None:
    existente = edicao_antiga(tmp_path, "inf-diario@20261222.csv", dado=NOVA, quando=D)
    with servidor(head=D, get=D) as server:
        app, entry = montar(server, ligado=True)
        saved = app.download_entry(entry, tmp_path, force=True)
    assert saved == existente
    assert nomes(tmp_path) == [
        "inf-diario@20261222.csv",
        "inf-diario@20261222.csv.manifest.json",
    ]


def test_get_sem_last_modified_mantem_o_nome_da_consulta(tmp_path: Path) -> None:
    with servidor(head=D1, get=None) as server:
        app, entry = montar(server, ligado=True)
        saved = app.download_entry(entry, tmp_path)
    assert saved == tmp_path / "exp" / "inf-diario@20261221.csv"
    assert saved.read_bytes() == NOVA


def test_dry_run_continua_calculando_o_nome_pela_consulta(tmp_path: Path) -> None:
    with servidor() as server:
        app, entry = montar(server, ligado=True)
        out = app.download_entry(entry, tmp_path, dry_run=True)
        assert server.count("GET") == 0
    assert out == tmp_path / "exp" / "inf-diario@20261221.csv"
    assert not (tmp_path / "exp").exists()


def test_o_gancho_de_descarte_recebe_o_caminho_final(tmp_path: Path) -> None:
    vistos: list[Path] = []

    class Gancho(AppCarimbada):
        def download_skip_reason(self, entry: dict[str, Any], path: Path) -> str | None:
            vistos.append(path)
            return None

    edicao_antiga(tmp_path, "inf-diario@20261221.csv")
    with servidor() as server:
        base, entry = montar(server, ligado=True)
        app = Gancho(
            name="demo-fetcher",
            groups_dict=GROUPS,
            aliases_dict={},
            list_datasets=lambda group: [entry],
            path_builder=path_builder,
            client=base.client,
        )
        done, total, errors = app.download_datasets([entry], tmp_path, workers=1)
    assert (done, total, errors) == (1, 1, [])
    assert vistos == [tmp_path / "exp" / "inf-diario@20261222.csv"]


# --------------------------------------------------------------------------
# Cliente ou _download_file sem o parâmetro
# --------------------------------------------------------------------------


class _ClienteAntigo:
    """Como um core anterior (ou o ``FtpClient``): sem ``target_for_last_modified``."""

    def __init__(self) -> None:
        self.chamadas: list[dict[str, Any]] = []

    def download_with_manifest(
        self,
        url: str,
        target_path: Path,
        *,
        source_id: str,
        dataset_id: str,
        producer: str,
        progress: Any = None,
    ) -> Path:
        self.chamadas.append({"url": url, "target": target_path})
        return Path(target_path)


def test_cliente_sem_o_parametro_ignora_sem_quebrar(tmp_path: Path) -> None:
    cliente = _ClienteAntigo()
    app = AppCarimbada(
        name="demo-fetcher",
        groups_dict=GROUPS,
        aliases_dict={},
        list_datasets=lambda group: [],
        path_builder=path_builder,
        client=cliente,  # type: ignore[arg-type]
    )
    entry = {"group": "exp", "id": "x", "ext": "csv", "url": "http://x.test/x.csv"}
    saved = app.download_entry(entry, tmp_path)
    assert saved == cliente.chamadas[0]["target"]


def test_download_file_sobrescrito_sem_o_parametro_ignora_sem_quebrar(
    tmp_path: Path,
) -> None:
    recebidos: list[dict[str, Any]] = []

    class Antigo(AppCarimbada):
        def _download_file(  # type: ignore[override]
            self, url: str, output: Path, progress: Any = None
        ) -> Path:
            recebidos.append({"output": output})
            return output

    app = Antigo(
        name="demo-fetcher",
        groups_dict=GROUPS,
        aliases_dict={},
        list_datasets=lambda group: [],
        path_builder=path_builder,
        client=HttpClient(attempts=1),
    )
    entry = {"group": "exp", "id": "x", "ext": "csv", "url": "http://x.test/x.csv"}
    saved = app.download_entry(entry, tmp_path)
    assert saved == recebidos[0]["output"]


# --------------------------------------------------------------------------
# check, sync --from-plan e sync direto
# --------------------------------------------------------------------------


def _invocar(app: FetcherApp, *args: str):
    return runner.invoke(_grouped(app.app), ["fd", *args])


def _plano(app: FetcherApp, pasta: Path, destino: Path) -> CheckPlan:
    result = _invocar(app, "check", "exp", "-o", str(pasta), "--out", str(destino))
    assert result.exit_code == 0, result.output
    return CheckPlan.from_json(destino.read_text(encoding="utf-8"))


def test_sync_from_plan_grava_em_d_e_o_check_seguinte_acha_em_dia(
    tmp_path: Path,
) -> None:
    antiga = edicao_antiga(tmp_path, "inf-diario@20261221.csv")
    antes = retrato(antiga)
    plano_json = tmp_path / "plano.json"
    with servidor() as server:
        app, _ = montar(server, ligado=True)
        plano = _plano(app, tmp_path, plano_json)
        # O plano foi feito com o HEAD em D-1 (a edição velha está defasada)...
        assert [i.action for i in plano.items] == ["download"]
        assert plano.items[0].remote_last_modified == D1
        # ...e a fonte regrava o arquivo antes do download.
        server.head_last_modified = D
        gets_antes = server.count("GET")
        result = _invocar(
            app, "sync", "--from-plan", str(plano_json), "-o", str(tmp_path)
        )
        assert result.exit_code == 0, result.output
        assert server.count("GET") == gets_antes + 1

        nova = tmp_path / "exp" / "inf-diario@20261222.csv"
        assert nova.read_bytes() == NOVA
        assert retrato(antiga) == antes

        # Nem o check nem o sync seguintes baixam de novo.
        plano2 = _plano(app, tmp_path, tmp_path / "plano2.json")
        assert [i.action for i in plano2.items] == ["skip-up-to-date"]
        assert plano2.items[0].local_path == str(nova)
        result = _invocar(app, "sync", "-o", str(tmp_path))
        assert result.exit_code == 0, result.output
        assert server.count("GET") == gets_antes + 1


def test_sync_direto_grava_em_d(tmp_path: Path) -> None:
    antiga = edicao_antiga(tmp_path, "inf-diario@20261221.csv")
    antes = retrato(antiga)
    with servidor() as server:
        app, _ = montar(server, ligado=True)
        result = _invocar(app, "sync", "exp", "-o", str(tmp_path))
    assert result.exit_code == 0, result.output
    assert retrato(antiga) == antes
    assert (tmp_path / "exp" / "inf-diario@20261222.csv").read_bytes() == NOVA


def test_sync_from_plan_desligado_e_o_de_hoje(tmp_path: Path) -> None:
    antiga = edicao_antiga(tmp_path, "inf-diario@20261221.csv")
    plano_json = tmp_path / "plano.json"
    with servidor() as server:
        app, _ = montar(server, ligado=False)
        _plano(app, tmp_path, plano_json)
        result = _invocar(
            app, "sync", "--from-plan", str(plano_json), "-o", str(tmp_path)
        )
    assert result.exit_code == 0, result.output
    assert antiga.read_bytes() == NOVA
    assert nomes(tmp_path) == [
        "inf-diario@20261221.csv",
        "inf-diario@20261221.csv.manifest.json",
    ]


def test_edicao_do_mesmo_dia_ao_lado_nao_e_baixada_de_novo(tmp_path: Path) -> None:
    edicao_antiga(tmp_path, "inf-diario@20261222.csv", quando=D)
    with servidor(head=D_TARDE, get=D_TARDE) as server:
        app, _ = montar(server, ligado=True)
        result = _invocar(app, "sync", "exp", "-o", str(tmp_path))
        assert result.exit_code == 0, result.output
        lado = tmp_path / "exp" / "inf-diario@20261222T151000.csv"
        assert lado.read_bytes() == NOVA
        assert server.count("GET") == 1

        plano = _plano(app, tmp_path, tmp_path / "plano.json")
        assert [i.action for i in plano.items] == ["skip-up-to-date"]
        assert plano.items[0].local_path == str(lado)
        result = _invocar(app, "sync", "exp", "-o", str(tmp_path))
        assert result.exit_code == 0, result.output
        assert server.count("GET") == 1


@pytest.mark.parametrize("ligado", [False, True])
def test_check_de_arquivo_em_dia_nao_muda_com_a_opcao(
    tmp_path: Path, ligado: bool
) -> None:
    """Sem edição ao lado, o plano é o mesmo com a opção ligada ou desligada."""
    with servidor(head=D, get=D) as server:
        app, _ = montar(server, ligado=ligado)
        _invocar(app, "sync", "exp", "-o", str(tmp_path))
        plano = _plano(app, tmp_path, tmp_path / "plano.json")
    item = plano.items[0]
    assert (item.action, item.reason) == ("skip-up-to-date", "local-fresh")
    assert item.local_path == str(tmp_path / "exp" / "inf-diario@20261222.csv")


# --------------------------------------------------------------------------
# check: a opção decide, e o que já está no disco não manda baixar
# --------------------------------------------------------------------------


def _com_last_modified(caminho: Path, iso: str) -> None:
    sidecar = caminho.with_name(f"{caminho.name}.manifest.json")
    corpo = json.loads(sidecar.read_text(encoding="utf-8"))
    corpo["source_meta"] = {"last_modified": iso, "modified_source": "header"}
    sidecar.write_text(json.dumps(corpo), encoding="utf-8")


def _marcar(caminho: Path, quando: str) -> None:
    ts = dt.datetime.strptime(quando, "%a, %d %b %Y %H:%M:%S GMT")
    epoca = ts.replace(tzinfo=dt.UTC).timestamp()
    os.utime(caminho, (epoca, epoca))


@pytest.mark.parametrize(
    ("ligado", "acao"), [(False, "download"), (True, "skip-up-to-date")]
)
def test_check_so_reconhece_a_edicao_ao_lado_com_a_opcao_ligada(
    tmp_path: Path, ligado: bool, acao: str
) -> None:
    """Mesmo disco, mesma fonte: a opção é o que separa "baixar" de "em dia"."""
    edicao_antiga(tmp_path, "inf-diario@20261222.csv", quando=D)
    lado = edicao_antiga(
        tmp_path, "inf-diario@20261222T151000.csv", dado=NOVA, quando=D_TARDE
    )
    _marcar(lado, D_TARDE)
    with servidor(head=D_TARDE, get=D_TARDE) as server:
        app, _ = montar(server, ligado=ligado)
        plano = _plano(app, tmp_path, tmp_path / "plano.json")
    (item,) = plano.items
    assert item.action == acao
    if ligado:
        assert item.local_path == str(lado)


@pytest.mark.parametrize(
    ("ligado", "acao"), [(False, "download"), (True, "skip-up-to-date")]
)
def test_check_com_a_fonte_defasada_nao_manda_baixar_edicao_mais_velha(
    tmp_path: Path, ligado: bool, acao: str
) -> None:
    ocupante = edicao_antiga(
        tmp_path, "inf-diario@20261222.csv", dado=NOVA, quando=D_TARDE
    )
    _marcar(ocupante, D_TARDE)
    _com_last_modified(ocupante, "2026-12-22T15:10:00Z")
    with servidor(head=D, get=D) as server:  # a réplica fala da edição de 03:54
        server.body = ANTIGA
        app, _ = montar(server, ligado=ligado)
        plano = _plano(app, tmp_path, tmp_path / "plano.json")
        (item,) = plano.items
        assert item.action == acao
        if ligado:
            assert item.reason == "local-newer"
            gets = server.count("GET")
            result = _invocar(app, "sync", "exp", "-o", str(tmp_path))
            assert result.exit_code == 0, result.output
            assert server.count("GET") == gets
            assert ocupante.read_bytes() == NOVA


@pytest.mark.parametrize(
    ("ligado", "acao"), [(False, "download"), (True, "skip-up-to-date")]
)
def test_check_reconhece_a_versao_mais_alta_do_dia_tocada_pela_fonte(
    tmp_path: Path, ligado: bool, acao: str
) -> None:
    """A fonte só tocou no arquivo (mesmo conteúdo, data nova às 18:00): a versão mais
    alta do dia, que não leva essa hora no nome, vale."""
    noite = "Tue, 22 Dec 2026 18:00:00 GMT"
    edicao_antiga(tmp_path, "inf-diario@20261222.csv", quando=D)
    topo = edicao_antiga(
        tmp_path, "inf-diario@20261222T151000.csv", dado=NOVA, quando=D_TARDE
    )
    _marcar(topo, noite)
    with servidor(head=noite, get=noite) as server:
        app, _ = montar(server, ligado=ligado)
        plano = _plano(app, tmp_path, tmp_path / "plano.json")
    (item,) = plano.items
    assert item.action == acao
    if ligado:
        assert item.local_path == str(topo)


def test_check_com_a_fonte_defasada_avisa_com_os_nomes(tmp_path: Path) -> None:
    import logging

    import quantilica.cli.sdk as sdk_mod

    avisos: list[str] = []

    class Coletor(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if record.levelno >= logging.WARNING:
                avisos.append(record.getMessage())

    coletor = Coletor()
    sdk_mod.logger.addHandler(coletor)
    try:
        ocupante = edicao_antiga(
            tmp_path, "inf-diario@20261222.csv", dado=NOVA, quando=D_TARDE
        )
        _marcar(ocupante, D_TARDE)
        _com_last_modified(ocupante, "2026-12-22T15:10:00Z")
        with servidor(head=D, get=D) as server:
            server.body = ANTIGA
            app, _ = montar(server, ligado=True)
            _plano(app, tmp_path, tmp_path / "plano.json")
    finally:
        sdk_mod.logger.removeHandler(coletor)
    assert any("inf-diario@20261222.csv" in a and D in a for a in avisos)
