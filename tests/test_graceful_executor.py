"""``graceful_executor`` não deixa trabalho solto em segundo plano."""

from __future__ import annotations

import threading
import time

import pytest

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


@pytest.mark.parametrize("sinal", [KeyboardInterrupt, SystemExit])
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
