"""Engine-availability probes (tests/support/engines.py)."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from tests.support import engines
from tests.support.engines import (
    ENGINE_MARKERS,
    engine_missing,
    probe_engine,
    probe_pandoc,
    probe_sandbox,
    probe_tex,
    require_tools,
)


def _fake_bin(directory: Path, name: str, script: str = "exit 0") -> None:
    exe = directory / name
    exe.write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
    exe.chmod(0o755)


def test_markers_and_dispatch() -> None:
    assert sorted(ENGINE_MARKERS) == ["pandoc", "sandbox", "tex"]
    with pytest.raises(ValueError, match="not an engine marker"):
        probe_engine("network")


@pytest.mark.posix
def test_tex_probe_requires_both_binaries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    status = probe_tex()
    assert not status.available and status.reason == "bibtex not found on PATH"
    _fake_bin(tmp_path, "bibtex")
    assert probe_tex().reason == "kpsewhich not found on PATH"
    _fake_bin(tmp_path, "kpsewhich")
    ok = probe_engine("tex")
    assert ok.available and ok.paths == (str(tmp_path / "bibtex"), str(tmp_path / "kpsewhich"))


@pytest.mark.posix
def test_sandbox_probe_runs_bwrap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    assert probe_sandbox().reason == "bwrap not found on PATH"
    _fake_bin(tmp_path, "bwrap", "echo 'bwrap: No permissions to create new namespace' >&2; exit 1")
    status = probe_sandbox()
    assert not status.available
    assert status.reason == "bwrap cannot create namespaces: bwrap: No permissions to create new namespace"
    _fake_bin(tmp_path, "bwrap", "exit 0")
    assert probe_sandbox().available


@pytest.mark.posix
def test_sandbox_probe_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sleep = shutil.which("sleep")
    assert sleep is not None
    monkeypatch.setenv("PATH", str(tmp_path))
    _fake_bin(tmp_path, "bwrap", f"exec {sleep} 5")
    status = probe_sandbox(timeout_s=0.2)
    assert not status.available and "TimeoutExpired" in status.reason


@pytest.mark.posix
def test_pandoc_probe_prefers_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    _fake_bin(tmp_path, "pandoc")
    assert probe_pandoc().paths == (str(tmp_path / "pandoc"),)


def test_pandoc_probe_falls_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    status = probe_pandoc()
    try:
        import pypandoc  # type: ignore[import-untyped]  # noqa: F401
    except ImportError:
        assert not status.available
    else:
        assert status.available and status.reason == "available (pypandoc_binary)"


def test_probe_reports_real_machine_state() -> None:
    # Whatever this machine has, the probe agrees with shutil.which for TeX.
    status = engines.probe_tex()
    assert status.available == bool(shutil.which("bibtex") and shutil.which("kpsewhich"))


def test_engine_missing_skips_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CITEPROOF_REQUIRE_ENGINES", raising=False)
    with pytest.raises(pytest.skip.Exception):
        engine_missing("pdflatex is not installed")


def test_engine_missing_fails_on_gate_machines(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CITEPROOF_REQUIRE_ENGINES", "1")
    with pytest.raises(pytest.fail.Exception):
        engine_missing("pdflatex is not installed")
    with pytest.raises(pytest.fail.Exception):
        require_tools("sh", "citeproof-no-such-tool")


def test_require_tools_returns_paths() -> None:
    (sh,) = require_tools("sh")
    # shutil.which gives the native path: "/usr/bin/sh", or "C:\...\sh.EXE" on Windows
    assert os.path.isabs(sh)
    assert os.path.splitext(os.path.basename(sh))[0].lower() == "sh"
