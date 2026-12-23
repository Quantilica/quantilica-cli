"""Plugins preguiçosos: só o subcomando invocado importa o seu plugin.

Cada teste roda o CLI num subprocesso com fetchers de mentira (distribuições
``*-fetcher`` com entry points, em ``tmp_path``) e confere, ao final, quais
módulos de plugin entraram em ``sys.modules``. Mede o efeito (o que foi
importado), não o tempo.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

_PLUGIN = textwrap.dedent(
    '''
    from types import SimpleNamespace

    import typer
    from quantilica.core.registry import FetcherInfo

    app = typer.Typer(help="Ajuda de {fid}")


    @app.command("sync")
    def sync() -> None:
        """Sincroniza."""
        typer.echo("sync:{fid}")


    app.fetcher_app = SimpleNamespace(
        info=FetcherInfo(id="{fid}", nome="{fid}", aliases={aliases!r}),
        info_declared=True,
        source_id="{fid}",
    )
    '''
)

_PLUGIN_QUEBRADO = "raise ImportError('plugin quebrado de propósito')\n"

_COMANDO = textwrap.dedent(
    """
    import typer

    app = typer.Typer(help="Comando gama")


    @app.command("oi")
    def oi() -> None:
        typer.echo("oi:gama")
    """
)

# (nome do pacote, id canônico, nome do entry point, apelidos)
_FETCHERS = [
    ("alfa", "alfa", "alfa", ("al",)),
    ("beta", "beta", "bt", ()),
]

_RUNNER = textwrap.dedent(
    """
    import json, sys
    from quantilica.cli import cli

    code = 0
    try:
        cli.main()
    except SystemExit as exc:
        code = exc.code
    mods = {m.split(".")[0] for m in sys.modules}
    print("@@" + json.dumps({
        "code": code,
        "plugins": sorted(m for m in mods if m.endswith(("_fetcher", "_cmds"))),
        "pesados": sorted(m for m in mods if m in ("polars", "duckdb")),
    }))
    """
)


def _dist(raiz: Path, nome: str, grupo: str, ep_name: str, alvo: str) -> None:
    info = raiz / f"{nome.replace('-', '_')}-1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: {nome}\nVersion: 1.0\n", encoding="utf-8"
    )
    (info / "entry_points.txt").write_text(
        f"[{grupo}]\n{ep_name} = {alvo}\n", encoding="utf-8"
    )


def _pacote(raiz: Path, modulo: str, arquivo: str, conteudo: str) -> None:
    pkg = raiz / modulo
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / arquivo).write_text(conteudo, encoding="utf-8")


@pytest.fixture(scope="module")
def mundo(tmp_path_factory) -> Path:
    raiz = tmp_path_factory.mktemp("plugins")
    for pacote, fid, ep_name, aliases in _FETCHERS:
        modulo = f"{pacote}_fetcher"
        _pacote(raiz, modulo, "plugin.py", _PLUGIN.format(fid=fid, aliases=aliases))
        _dist(raiz, f"{pacote}-fetcher", "quantilica.fetchers", ep_name,
              f"{modulo}.plugin:app")  # fmt: skip
    _pacote(raiz, "quebrado_fetcher", "plugin.py", _PLUGIN_QUEBRADO)
    _dist(raiz, "quebrado-fetcher", "quantilica.fetchers", "quebrado",
          "quebrado_fetcher.plugin:app")  # fmt: skip
    _pacote(raiz, "gama_cmds", "cli.py", _COMANDO)
    _dist(raiz, "gama-cmds", "quantilica.commands", "gama", "gama_cmds.cli:app")
    return raiz


def _rodar(mundo: Path, *args: str) -> tuple[dict, str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(mundo), *sys.path])
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["NO_COLOR"] = "1"
    env["TERM"] = "dumb"
    # no Windows a saída do filho sai na página de código do console: fixa UTF-8 dos dois lados
    env["PYTHONUTF8"] = "1"
    r = subprocess.run(
        [sys.executable, "-c", _RUNNER, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        env=env,
    )
    linhas = [ln for ln in r.stdout.splitlines() if ln.startswith("@@")]
    assert linhas, r.stderr
    saida = "\n".join(ln for ln in r.stdout.splitlines() if not ln.startswith("@@"))
    return json.loads(linhas[-1][2:]), saida, r.stderr


def _so(plugins: dict, *esperados: str) -> None:
    # fetchers reais instalados no ambiente também contam: nenhum pode entrar
    assert plugins["plugins"] == sorted(esperados)


def test_version_nao_importa_plugin_nem_biblioteca_pesada(mundo):
    r, saida, _ = _rodar(mundo, "--version")
    assert r["code"] == 0
    assert saida.startswith("quantilica ")
    _so(r)
    assert r["pesados"] == []


def test_subcomando_importa_so_o_proprio_plugin(mundo):
    r, saida, _ = _rodar(mundo, "alfa", "sync")
    assert r["code"] == 0
    assert saida.strip() == "sync:alfa"
    _so(r, "alfa_fetcher")
    assert r["pesados"] == []


def test_ajuda_da_fonte_importa_so_a_fonte(mundo):
    r, saida, _ = _rodar(mundo, "alfa", "--help")
    assert r["code"] == 0
    assert "Ajuda de alfa" in saida
    _so(r, "alfa_fetcher")


def test_id_canonico_e_nome_do_entry_point_sem_carregar_os_outros(mundo):
    for nome in ("beta", "bt"):
        r, saida, _ = _rodar(mundo, nome, "sync")
        assert r["code"] == 0, nome
        assert saida.strip() == "sync:beta"
        _so(r, "beta_fetcher")


def test_comando_do_grupo_commands_tambem_e_preguicoso(mundo):
    r, saida, _ = _rodar(mundo, "gama", "oi")
    assert r["code"] == 0
    assert saida.strip() == "oi:gama"
    _so(r, "gama_cmds")


def test_embutido_nao_importa_plugin(mundo):
    r, _, _ = _rodar(mundo, "lake", "--help")
    assert r["code"] == 0
    _so(r)


def test_apelido_ainda_funciona_carregando_todos(mundo):
    r, saida, _ = _rodar(mundo, "al", "sync")
    assert r["code"] == 0
    assert saida.strip().endswith("sync:alfa")
    assert {"alfa_fetcher", "beta_fetcher"} <= set(r["plugins"])


def test_ajuda_de_topo_lista_as_fontes_e_esconde_apelidos(mundo):
    r, saida, _ = _rodar(mundo, "--help")
    assert r["code"] == 0
    for fonte in ("alfa", "beta", "gama"):
        assert fonte in saida
    assert "Ajuda de alfa" in saida
    nomes = [ln.split()[1] for ln in saida.splitlines() if ln.startswith("│ ")]
    assert "bt" not in nomes
    assert "al" not in nomes
    assert "plugin quebrado" in saida


def test_plugin_quebrado_nao_derruba_os_outros_e_o_erro_aparece_na_invocacao(mundo):
    r, saida, _ = _rodar(mundo, "alfa", "sync")
    assert r["code"] == 0
    assert "quebrado" not in saida

    r, saida, err = _rodar(mundo, "quebrado", "sync")
    assert r["code"] == 2
    assert "falha ao carregar plugin 'quebrado'" in saida
    assert "plugin quebrado de propósito" in saida
    assert "No such command" in err


def test_comando_inexistente_continua_sendo_erro_de_uso(mundo):
    r, _, err = _rodar(mundo, "nao-existe")
    assert r["code"] == 2
    assert "No such command" in err
