"""``download_datasets`` paralelo: cada thread enxerga o próprio cliente.

As threads compartilham o objeto do app; ``self.client`` tem de ser o da thread
que lê, e o das demais (e o de quem está fora delas) não pode mudar.
"""

from __future__ import annotations

import threading
from pathlib import Path

from quantilica.core.http import HttpClient

from quantilica.cli.sdk import FetcherApp

ENTRADAS = [{"id": f"e{i}", "url": f"http://127.0.0.1:9/e{i}.csv"} for i in range(2)]


def _app(classe: type[FetcherApp], tmp_path: Path, client: HttpClient) -> FetcherApp:
    return classe(
        "fake-fetcher",
        groups_dict={"a": {}},
        aliases_dict={},
        list_datasets=lambda grupo: ENTRADAS,
        default_output=tmp_path,
        client=client,
    )


def test_cada_thread_le_o_proprio_cliente(tmp_path: Path) -> None:
    barreira = threading.Barrier(2, timeout=10)
    vistos: list[tuple[object, object]] = []
    fora: list[object] = []

    class Espiao(FetcherApp):
        def download_entry(self, entry, output_dir, **kwargs):
            antes = self.client
            # Só segue quando as duas threads já têm o cliente delas.
            barreira.wait()
            vistos.append((antes, self.client))
            leitor = threading.Thread(target=lambda: fora.append(self.client))
            leitor.start()
            leitor.join()
            return output_dir / entry["id"]

    base = HttpClient()
    app = _app(Espiao, tmp_path, base)
    assert app.download_datasets(ENTRADAS, tmp_path, workers=2)[0] == 2

    assert all(antes is depois for antes, depois in vistos)
    assert len({id(depois) for _, depois in vistos}) == 2
    assert all(depois is not base for _, depois in vistos)
    assert fora == [base, base]
    assert app.client is base


def test_atribuir_o_cliente_vale_para_o_app(tmp_path: Path) -> None:
    app = _app(FetcherApp, tmp_path, HttpClient())
    outro = HttpClient()
    app.client = outro
    assert app.client is outro
