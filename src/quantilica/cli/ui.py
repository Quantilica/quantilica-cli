"""Shared Rich-based helpers for quantilica fetcher CLI plugins.

These helpers are host-only: ``plugin.py`` modules run inside the
``quantilica-cli`` host, which pulls in ``rich`` via the ``cli`` extra
(``quantilica-core[cli]``). Standalone argparse CLIs should keep using
:func:`quantilica.core.logging.configure_cli_logging` instead.
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import logging
import threading
from collections.abc import Callable, Generator

import typer

try:
    from rich.console import Console
    from rich.logging import RichHandler
    from rich.progress import (
        BarColumn,
        DownloadColumn,
        MofNCompleteColumn,
        Progress,
        SpinnerColumn,
        TextColumn,
        TimeElapsedColumn,
        TimeRemainingColumn,
        TransferSpeedColumn,
    )
except ModuleNotFoundError as exc:  # pragma: no cover
    raise ModuleNotFoundError(
        "quantilica.core.cli requires the 'cli' extra; install quantilica-core[cli]"
    ) from exc


_console: Console | None = None


def get_console() -> Console:
    """Return a process-wide shared Rich console.

    Returns:
        The shared Rich Console instance.
    """
    global _console
    if _console is None:
        _console = Console()
    return _console


def setup_rich_logging(
    verbose: bool,
    *,
    console: Console | None = None,
) -> None:
    """Configure logging via ``RichHandler`` without breaking progress bars.

    ``verbose=False`` → WARNING only; ``verbose=True`` → DEBUG.

    Args:
        verbose: Whether to enable verbose logging.
        console: Optional Rich Console to use for logging.
    """
    level = logging.DEBUG if verbose else logging.WARNING
    logging.basicConfig(
        level=level,
        format="%(message)s",
        datefmt="[%X]",
        handlers=[RichHandler(console=console or get_console(), show_path=False)],
        force=True,
    )


def make_batch_progress(console: Console | None = None) -> Progress:
    """Build a Progress for overall/batch tracking (file counts).

    Args:
        console: Optional Rich Console to use.

    Returns:
        A Rich Progress instance configured for batch tracking.
    """
    return Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
        TimeElapsedColumn(),
        TimeRemainingColumn(),
        console=console or get_console(),
    )


def make_download_progress(console: Console | None = None) -> Progress:
    """Build a Progress for individual file downloads (bytes/speed).

    Args:
        console: Optional Rich Console to use.

    Returns:
        A Rich Progress instance configured for individual file downloads.
    """
    return Progress(
        SpinnerColumn(),
        TextColumn("[dim]{task.description}[/dim]"),
        BarColumn(),
        DownloadColumn(),
        TransferSpeedColumn(),
        TimeRemainingColumn(),
        console=console or get_console(),
    )


def expand_years_cli(
    years: list[str] | None,
    default_range: str | None = None,
    console: Console | None = None,
) -> list[int]:
    """Expand CLI year/range arguments (e.g. ``["2020:2022", "2024"]``).

    If ``years`` is empty and ``default_range`` is provided, it expands the
    default range. Prints a warning to the console/stderr for any invalid specs.

    Args:
        years: List of year strings or ranges to expand.
        default_range: A default range to use if years is empty.
        console: Optional Rich Console for printing warnings.

    Returns:
        A list of expanded year integers.
    """
    from quantilica.core.dates import expand_year_range

    con = console or get_console()
    specs = years if years else ([default_range] if default_range else [])
    result: list[int] = []
    for arg in specs:
        try:
            result.extend(expand_year_range(arg))
        except ValueError:
            con.print(f"[yellow]Aviso:[/yellow] ano/intervalo inválido '{arg}'")
    return result


class ProgressPool:
    """Manages a fixed pool of rich progress bars for concurrent workers.

    Args:
        workers: The number of progress bar tasks to initialize.
        file_prog: The Rich Progress instance to add tasks to.
    """

    def __init__(self, workers: int, file_prog: Progress):
        self.lock = threading.Lock()
        self.file_prog = file_prog
        self.available = [
            file_prog.add_task("[dim]Inativo[/dim]", total=1) for _ in range(workers)
        ]

    @contextlib.contextmanager
    def acquire(
        self, description: str
    ) -> Generator[Callable[[int, int], None], None, None]:
        """Acquires a progress bar task and returns an update callback.

        Args:
            description: The description to show for this task.

        Yields:
            A callback function to update progress with downloaded and total bytes.
        """
        with self.lock:
            task_id = self.available.pop(0)
        self.file_prog.update(task_id, description=description, completed=0, total=None)

        def update_cb(downloaded: int, total: int) -> None:
            if downloaded == 0 and total == 0:
                self.file_prog.update(task_id, completed=0)
                return
            self.file_prog.update(task_id, completed=downloaded, total=total or None)

        try:
            yield update_cb
        finally:
            with self.lock:
                self.file_prog.update(
                    task_id,
                    description="[dim]Inativo[/dim]",
                    completed=0,
                    total=1,
                )
                self.available.append(task_id)


@contextlib.contextmanager
def graceful_executor(
    max_workers: int,
) -> Generator[concurrent.futures.ThreadPoolExecutor, None, None]:
    """ThreadPoolExecutor that leaves no work running in the background.

    An interruption (``KeyboardInterrupt``, ``SystemExit``, or the ``typer.Exit``
    the host raises on Ctrl-C) cancels what is pending. Any other error inside the
    block is raised only after the pending work finishes.

    Args:
        max_workers: Maximum number of threads in the pool.

    Yields:
        A thread pool executor instance.
    """
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=max_workers)
    # Python 3.9+ supports cancel_futures=True, which automatically
    # cancels pending futures during shutdown.
    try:
        try:
            yield executor
        except (typer.Exit, typer.Abort):
            raise
        except Exception:
            executor.shutdown(wait=True)
            raise
        executor.shutdown(wait=True)
    except (KeyboardInterrupt, SystemExit, typer.Exit, typer.Abort):
        # SystemExit: o SIGTERM do --summary-json; sem cancelar, as entradas
        # pendentes continuariam baixando até o fim depois do sinal.
        executor.shutdown(wait=False, cancel_futures=True)
        raise
