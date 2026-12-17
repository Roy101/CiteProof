"""Engine-availability probes behind the ``tex``, ``sandbox`` and ``pandoc`` markers.

A probe answers "can a test that needs this engine run here?" It never raises: it returns an
:class:`EngineStatus` with a human-readable reason. ``tests/support/pytest_plugin.py`` uses
it to skip such tests (or to fail them under ``CITEPROOF_REQUIRE_ENGINES=1``).

* ``tex``: ``bibtex`` and ``kpsewhich`` on ``PATH`` (TeX Live).
* ``sandbox``: ``bwrap`` on ``PATH`` *and* able to create the namespaces the sandbox runner
  uses (unprivileged user namespaces can be disabled by the kernel or AppArmor, in which
  case bwrap exists but cannot run anything).
* ``pandoc``: ``pandoc`` on ``PATH`` or the binary bundled by ``pypandoc_binary`` (the
  ``pandoc`` extra).

``citeproof.adapters.sandbox.probe`` is the reference probe for production code; these
probes only gate tests. A test that needs a further tool (``pdflatex``, ``biber``) calls
:func:`engine_missing`, which skips, or fails under ``CITEPROOF_REQUIRE_ENGINES=1``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import NoReturn

import pytest

__all__ = [
    "ENGINE_MARKERS",
    "EngineStatus",
    "engine_missing",
    "probe_engine",
    "probe_pandoc",
    "probe_sandbox",
    "probe_tex",
    "require_tools",
]


def engine_missing(reason: str) -> NoReturn:
    """Skip the running test because a tool is missing; fail instead on gate machines
    (``CITEPROOF_REQUIRE_ENGINES=1``), where every engine-backed test must run."""
    if os.environ.get("CITEPROOF_REQUIRE_ENGINES") == "1":
        pytest.fail(f"required tool unavailable (CITEPROOF_REQUIRE_ENGINES=1): {reason}", pytrace=False)
    pytest.skip(reason)


def require_tools(*names: str) -> tuple[str, ...]:
    """The paths of ``names`` on PATH, or :func:`engine_missing` naming the absent ones."""
    found = [shutil.which(n) for n in names]
    missing = [n for n, p in zip(names, found, strict=True) if p is None]
    if missing:
        engine_missing(f"not found on PATH: {', '.join(missing)}")
    return tuple(p for p in found if p is not None)


@dataclass(frozen=True)
class EngineStatus:
    """Result of one probe: availability, the reason when unavailable, and the binary paths."""

    marker: str
    available: bool
    reason: str
    paths: tuple[str, ...] = ()


def _which_all(marker: str, names: tuple[str, ...]) -> EngineStatus:
    found: list[str] = []
    for name in names:
        path = shutil.which(name)
        if path is None:
            return EngineStatus(marker, False, f"{name} not found on PATH")
        found.append(path)
    return EngineStatus(marker, True, "available", tuple(found))


def probe_tex() -> EngineStatus:
    """TeX Live: both bibtex and kpsewhich must be on PATH."""
    return _which_all("tex", ("bibtex", "kpsewhich"))


def probe_sandbox(timeout_s: float = 10.0) -> EngineStatus:
    """bubblewrap: present on PATH and able to unshare all namespaces (runs /bin/true or true)."""
    status = _which_all("sandbox", ("bwrap",))
    if not status.available:
        return status
    true_bin = shutil.which("true") or "/bin/true"
    cmd = [status.paths[0], "--ro-bind", "/", "/", "--unshare-all", "--die-with-parent", true_bin]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout_s, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return EngineStatus("sandbox", False, f"bwrap could not be started: {type(exc).__name__}")
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        return EngineStatus(
            "sandbox",
            False,
            "bwrap cannot create namespaces: " + (detail[0] if detail else f"exit {proc.returncode}"),
        )
    return status


def probe_pandoc() -> EngineStatus:
    """pandoc on PATH, else the binary bundled with pypandoc_binary (the ``pandoc`` extra)."""
    path = shutil.which("pandoc")
    if path is not None:
        return EngineStatus("pandoc", True, "available", (path,))
    try:
        import pypandoc  # type: ignore[import-untyped]

        bundled = str(pypandoc.get_pandoc_path())
    except (ImportError, OSError, RuntimeError):
        return EngineStatus("pandoc", False, "pandoc not found on PATH and pypandoc_binary not installed")
    return EngineStatus("pandoc", True, "available (pypandoc_binary)", (bundled,))


#: Marker name -> probe. The plugin gates exactly these markers.
ENGINE_MARKERS: Mapping[str, Callable[[], EngineStatus]] = {
    "pandoc": probe_pandoc,
    "sandbox": probe_sandbox,
    "tex": probe_tex,
}


def probe_engine(marker: str) -> EngineStatus:
    """Probe the engine behind ``marker`` (one of :data:`ENGINE_MARKERS`)."""
    try:
        probe = ENGINE_MARKERS[marker]
    except KeyError:
        raise ValueError(f"{marker!r} is not an engine marker; known: {sorted(ENGINE_MARKERS)}") from None
    return probe()
