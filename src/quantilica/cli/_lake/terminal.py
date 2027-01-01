"""Consoles do ``quantilica lake`` e o andamento em stderr."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager

from rich.console import Console
from rich.logging import RichHandler

console = Console()
err_console = Console(stderr=True)


@contextmanager
def _log_to_stderr() -> Iterator[None]:
    """Mostra o andamento (INFO do logger ``quantilica``) em stderr.

    O logger ``quantilica`` (core e analytics) ganha um handler próprio e deixa
    de propagar para a raiz, cujo handler escreve em stdout e sujaria a saída
    ``--json``. O estado anterior é restaurado ao sair.
    """
    logger = logging.getLogger("quantilica")
    saved = (logger.handlers, logger.level, logger.propagate)
    logger.handlers = [
        RichHandler(
            console=err_console,
            show_path=False,
            show_time=True,
            show_level=False,
            rich_tracebacks=True,
        )
    ]
    logger.setLevel(logging.INFO)
    logger.propagate = False
    try:
        yield
    finally:
        logger.handlers, logger.level, logger.propagate = saved


# ``__module__`` continua o do módulo de onde vieram.
for _objeto in (_log_to_stderr,):
    _objeto.__module__ = "quantilica.cli.lake"
del _objeto
