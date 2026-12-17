"""Sandbox levels, the platform probe and the platform-specific probe environment."""

from __future__ import annotations

import signal

import pytest

from citeproof.adapters.sandbox import host, levels, probe, runner
from citeproof.adapters.sandbox.levels import (
    ISOLATION_LEVELS,
    LEVEL_DETAIL_KEY,
    SandboxLevel,
    level_detail,
    sandbox_level,
)
from citeproof.adapters.sandbox.probe import ToolProbe
from citeproof.adapters.sandbox.runner import Isolation


def test_every_isolation_mode_has_a_level() -> None:
    assert {m.value for m in Isolation} <= set(ISOLATION_LEVELS)
    assert Isolation.BWRAP.level is SandboxLevel.OS_SANDBOX
    assert Isolation.SANDBOX_EXEC.level is SandboxLevel.OS_SANDBOX
    assert Isolation.JOB_OBJECT.level is SandboxLevel.LIMITS_ONLY
    assert Isolation.RLIMITS_ONLY.level is SandboxLevel.LIMITS_ONLY
    assert Isolation.TIMEOUT_ONLY.level is SandboxLevel.NONE
    assert sandbox_level("in-process") is SandboxLevel.NONE


def test_level_values_are_the_documented_names() -> None:
    assert [lv.value for lv in SandboxLevel] == ["os-sandbox", "limits-only", "none"]
    assert LEVEL_DETAIL_KEY == "sandbox_level"


@pytest.mark.parametrize("isolation", [None, "unknown-mode"])
def test_unknown_or_missing_mode_has_no_level(isolation: str | None) -> None:
    assert sandbox_level(isolation) is None
    assert level_detail(isolation) == {}


def test_level_detail() -> None:
    assert level_detail("bwrap") == {"sandbox_level": "os-sandbox"}
    assert level_detail("job-object") == {"sandbox_level": "limits-only"}
    assert levels.level_detail("timeout-only") == {"sandbox_level": "none"}


def test_engine_info_records_the_level_next_to_the_isolation() -> None:
    tool = ToolProbe(name="bibtex", available=True, executable="/x/bibtex", version="0.99e")
    info = tool.engine_info("sandbox-exec", {"style": "plain"})
    assert info.isolation == "sandbox-exec"
    assert info.detail == {"sandbox_level": "os-sandbox", "style": "plain"}
    assert tool.engine_info(None).detail == {}


@pytest.mark.parametrize(
    ("platform", "expected"),
    [
        ("linux", "linux"),
        ("darwin", "darwin"),
        ("win32", "windows"),
        ("cygwin", "other"),
        ("freebsd14", "other"),
    ],
)
def test_host_os(monkeypatch: pytest.MonkeyPatch, platform: str, expected: str) -> None:
    monkeypatch.setattr(host.sys, "platform", platform)
    assert host.host_os() == expected


def test_path_list_separator() -> None:
    assert host.path_list_separator("windows") == ";"
    assert host.path_list_separator("linux") == ":"
    assert host.path_list_separator("darwin") == ":"


def test_probe_environment_on_posix() -> None:
    assert probe._scrubbed_env("/opt/tex/bin", "linux") == {
        "PATH": "/opt/tex/bin:/usr/bin:/bin",
        "LC_ALL": "C",
        "LANG": "C",
    }


def test_probe_environment_on_windows_keeps_only_system_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        probe.os,
        "environ",
        {"SystemRoot": "D:\\Win", "PATHEXT": ".EXE", "SECRET_TOKEN": "x", "USERPROFILE": "C:\\Users\\a"},
    )
    env = probe._scrubbed_env("C:\\texlive\\bin", "windows")
    assert env == {
        "SYSTEMROOT": "D:\\Win",
        "PATHEXT": ".EXE",
        "PATH": "C:\\texlive\\bin;D:\\Win\\System32",
        "LC_ALL": "C",
        "LANG": "C",
    }


def test_probe_environment_on_windows_without_systemroot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(probe.os, "environ", {})
    env = probe._scrubbed_env("C:\\bin", "windows")
    assert env["SYSTEMROOT"] == "C:\\Windows" and env["PATH"] == "C:\\bin;C:\\Windows\\System32"


def test_limit_signals_tolerate_platforms_without_posix_signals(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("SIGXCPU", "SIGXFSZ", "SIGKILL"):
        monkeypatch.delattr(signal, name, raising=False)
    assert runner._limit_signals() == {}


def test_limit_signals_on_posix() -> None:
    table = runner._limit_signals()
    if hasattr(signal, "SIGXCPU"):
        assert table[signal.SIGXCPU] == "cpu" and table[signal.SIGXFSZ] == "fsize"
