"""A limit the program that runs a check puts on the reading of its inputs.

A server many people use (``citeproof serve`` with private sessions) gives each check a time
limit and can ask a running check to stop (its owner deleted their checks, or the server is
stopping). Most of a check notices between two registry lookups; the reading of a PDF
notices through this module: the run worker sets a guard for the thread that runs the check,
and the PDF reader treats the pages left once the guard has run out like pages over their own
time budget (``pdf.page_time_budget``). Such a server also gives each check one time budget
for reading all of its PDF files together (:func:`pdf_seconds_left`), so that a few small
hostile files cannot hold the server's only run worker for long. Without a guard (the
command line, the desktop app) nothing changes.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

__all__ = ["guarded", "pdf_seconds_left", "run_guarded", "run_stopped"]

_local = threading.local()


@contextmanager
def guarded(stopped: Callable[[], bool], *, pdf_seconds: float | None = None) -> Iterator[None]:
    """Within the block, :func:`run_stopped` of this thread asks ``stopped``; with
    ``pdf_seconds``, all PDF files read in the block share that many seconds (wall clock)."""
    previous = getattr(_local, "stopped", None), getattr(_local, "pdf_deadline", None)
    _local.stopped = stopped
    _local.pdf_deadline = None if pdf_seconds is None else time.monotonic() + pdf_seconds
    try:
        yield
    finally:
        _local.stopped, _local.pdf_deadline = previous


def run_stopped() -> bool:
    """True when the check running in this thread must stop (no guard: never)."""
    stopped: Callable[[], bool] | None = getattr(_local, "stopped", None)
    return bool(stopped is not None and stopped())


def run_guarded() -> bool:
    """True inside :func:`guarded` (a check run by a server many people use)."""
    return getattr(_local, "stopped", None) is not None


def pdf_seconds_left() -> float | None:
    """Seconds left of the PDF time budget the check of this thread shares between all its
    PDF files (``None``: no such budget)."""
    deadline: float | None = getattr(_local, "pdf_deadline", None)
    return None if deadline is None else deadline - time.monotonic()
