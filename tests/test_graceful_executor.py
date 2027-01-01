"""``graceful_executor`` não deixa trabalho solto em segundo plano."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import typer

from quantilica.cli.ui import graceful_executor


def test_erro_no_bloco_espera_os_pendentes() -> None:
    feitos: list[int] = []

    def trabalho(i: int) -> None:
        time.sleep(0.02)
        feitos.append(i)

    with pytest.raises(ValueError, match="falhou"):
        with graceful_executor(1) as executor:
            for i in range(3):
                executor.submit(trabalho, i)
            raise ValueError("falhou")
    assert feitos == [0, 1, 2]


@pytest.mark.parametrize(
    "sinal", [KeyboardInterrupt, SystemExit, typer.Exit, typer.Abort]
)
def test_interrupcao_cancela_os_pendentes(sinal: type[BaseException]) -> None:
    livre = threading.Event()
    feitos: list[int] = []

    def trabalho(i: int) -> None:
        livre.wait(5)
        feitos.append(i)

    with pytest.raises(sinal):
        with graceful_executor(1) as executor:
            futures = [executor.submit(trabalho, i) for i in range(3)]
            while not futures[0].running():
                time.sleep(0.001)
            raise sinal
    livre.set()
    futures[0].result(5)
    assert [f.cancelled() for f in futures] == [False, True, True]
    assert feitos == [0]


_COLETOR = """
import signal, sys, time
from pathlib import Path
from quantilica.cli.sdk import FetcherApp

# Quem roda a suíte com ``&`` ou ``nohup`` deixa o SIGINT ignorado nos filhos.
signal.signal(signal.SIGINT, signal.default_int_handler)

feitos = Path(sys.argv.pop(1))

class Lento(FetcherApp):
    def download_entry(self, entry, output_dir, *, progress=None, force=False):
        time.sleep(0.2)
        with feitos.open("a") as f:
            f.write(entry["id"] + "\\n")
        return None

def listar(grupo):
    return [{"id": f"e{i}", "url": f"https://exemplo/{i}"} for i in range(40)]

Lento(
    name="lento",
    help="x",
    groups_dict={"g": {"description": "g", "datasets": ["d"]}},
    aliases_dict={},
    list_datasets=listar,
    path_builder=lambda raiz, entrada, modificado: Path(raiz) / entrada["id"],
).app()
"""


@pytest.mark.skipif(os.name == "nt", reason="sinal POSIX")
def test_ctrl_c_no_sync_cancela_os_pendentes(tmp_path: Path) -> None:
    """SIGINT de verdade: o host o troca por ``typer.Exit`` dentro do bloco."""
    script = tmp_path / "lento.py"
    script.write_text(_COLETOR, encoding="utf-8")
    feitos = tmp_path / "feitos"
    resumo = tmp_path / "resumo.json"
    comando = [sys.executable, str(script), str(feitos), "sync"]
    comando += ["-o", str(tmp_path / "raw"), "--workers", "2"]
    processo = subprocess.Popen(
        [*comando, "--summary-json", str(resumo)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    limite = time.monotonic() + 30
    while not feitos.exists() and processo.poll() is None:
        assert time.monotonic() < limite
        time.sleep(0.01)
    processo.send_signal(signal.SIGINT)
    saida, _ = processo.communicate(timeout=30)
    assert processo.returncode == 130, saida
    assert len(feitos.read_text(encoding="utf-8").split()) < 20
    assert resumo.exists()
