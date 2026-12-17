"""Helpers for the sandbox tests: shell "engines" and bibtex jobs."""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Callable
from functools import cache
from pathlib import Path

from citeproof.adapters.sandbox.probe import ToolProbe, executable_sha256, probe_bibtex, probe_kpsewhich
from citeproof.adapters.sandbox.runner import SandboxJob, SandboxRunner
from tests.support.engines import engine_missing

#: ``make_runner(**config)`` fixture type (``SandboxConfig`` keys, plus the runner's probes and ``os_name``).
RunnerFactory = Callable[..., SandboxRunner]


def shell_tool(name: str = "sh") -> ToolProbe:
    """A ToolProbe for a system shell (sh/bash have no parseable ``--version``; tests only)."""
    path = shutil.which(name, path="/usr/bin:/bin")
    if path is None:
        engine_missing(f"{name} not available")
    resolved = os.path.realpath(path)
    return ToolProbe(
        name=name,
        available=True,
        executable=path,
        resolved=resolved,
        version="system",
        executable_sha256=executable_sha256(resolved),
    )


def shell_job(script: str, *, name: str = "sh", **kwargs: object) -> SandboxJob:
    return SandboxJob(engine=shell_tool(name), args=("-c", script), **kwargs)  # type: ignore[arg-type]


AUX = b"\\relax\n\\citation{*}\n\\bibstyle{style}\n\\bibdata{refs}\n"
BIB = (
    b"@article{doe2020,\n  author = {Doe, Jane and Roe, Richard},\n  title = {A Title},\n"
    b"  journal = {Journal of Tests},\n  year = {2020},\n  volume = {3},\n  pages = {1--10}\n}\n"
)


@cache
def bibtex_tool() -> ToolProbe:
    """The bibtex probe, computed once per test session (it runs kpsewhich several times)."""
    return probe_bibtex()


@cache
def kpse_bst(name: str) -> bytes:
    found = subprocess.run(
        [probe_kpsewhich().executable or "kpsewhich", f"{name}.bst"],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    ).stdout.strip()
    if not found:
        engine_missing(f"{name}.bst not found by kpsewhich")
    return Path(found).read_bytes()


def bibtex_job(
    *, aux: bytes = AUX, bib: bytes = BIB, bst: bytes | None = None, error_exit_codes: tuple[int, ...] = (2,)
) -> SandboxJob:
    return SandboxJob(
        engine=bibtex_tool(),
        args=("-terse", "job"),
        files=(
            ("job.aux", aux),
            ("refs.bib", bib),
            ("style.bst", bst if bst is not None else kpse_bst("plain")),
        ),
        collect=("job.bbl", "job.blg"),
        error_exit_codes=error_exit_codes,
    )
