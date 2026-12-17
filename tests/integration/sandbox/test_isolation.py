"""Isolation under bubblewrap: filesystem, network, writes outside /work and the Python engine."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from citeproof.adapters.sandbox.probe import ToolProbe, probe_python
from citeproof.adapters.sandbox.runner import WORK_DIR, Isolation, SandboxJob, SandboxStatus
from tests.integration.sandbox.helpers import RunnerFactory, shell_job

pytestmark = [pytest.mark.integration, pytest.mark.sandbox]


def test_bwrap_is_the_isolation_mode(make_runner: RunnerFactory) -> None:
    assert make_runner().isolation() == (Isolation.BWRAP, None)


def test_etc_passwd_and_host_files_are_not_readable(make_runner: RunnerFactory, tmp_path: Path) -> None:
    secret = tmp_path / "host-secret.txt"
    secret.write_text("TOP-SECRET-HOST-DATA\n", encoding="utf-8")
    script = f"cat /etc/passwd; cat '{secret}'; cat ~/.bashrc; ls -a /; ls /home /tmp /etc /root"
    result = make_runner().run(shell_job(script))
    assert result.status is SandboxStatus.FATAL  # the last command failed
    assert b"root:" not in result.stdout
    assert b"TOP-SECRET-HOST-DATA" not in result.stdout
    top = set(result.stdout.decode().split())
    assert top <= {
        ".",
        "..",
        "bin",
        "dev",
        "lib",
        "lib64",
        "proc",
        "usr",
        "work",
        "home",
        "opt",
        "root",
        "tmp",
    }
    assert "etc" not in top
    assert b"No such file or directory" in result.stderr


def test_network_is_unreachable(make_runner: RunnerFactory) -> None:
    script = "exec 3<>/dev/tcp/1.1.1.1/80 && echo CONNECTED; exec 3<>/dev/tcp/127.0.0.1/80 && echo LOOPBACK"
    result = make_runner().run(shell_job(script, name="bash"))
    assert b"CONNECTED" not in result.stdout and b"LOOPBACK" not in result.stdout
    assert result.status is SandboxStatus.FATAL


def test_network_is_unreachable_from_python(make_runner: RunnerFactory) -> None:
    code = (
        "import socket\n"
        "for host in ('1.1.1.1', 'doi.org'):\n"
        "    try:\n"
        "        socket.create_connection((host, 443), timeout=3)\n"
        "        print('CONNECTED', host)\n"
        "    except OSError as exc:\n"
        "        print('blocked', type(exc).__name__)\n"
    )
    result = make_runner().run(SandboxJob(engine=probe_python(), args=("-I", "-c", code)))
    assert result.status is SandboxStatus.OK, result.stderr
    assert b"CONNECTED" not in result.stdout
    assert result.stdout.count(b"blocked") == 2


def test_writes_outside_work_fail(make_runner: RunnerFactory, tmp_path: Path) -> None:
    escape = tmp_path / "escaped.txt"
    sandbox_tmp_target = "/tmp/escaped.txt"  # noqa: S108  (a path inside the sandbox)
    targets = ["/escaped.txt", "/usr/escaped.txt", sandbox_tmp_target, "/proc/escaped.txt", str(escape)]
    script = "; ".join(f"(echo x > '{t}') 2>/dev/null && echo WROTE:{t}" for t in targets)
    script += "; echo ok > /work/inside.txt"
    result = make_runner().run(shell_job(script, collect=("inside.txt",)))
    assert b"WROTE" not in result.stdout, result.stdout
    assert result.output("inside.txt") == b"ok\n"
    assert not escape.exists()
    assert not Path("/escaped.txt").exists()


def test_process_namespace_is_private(make_runner: RunnerFactory) -> None:
    result = make_runner().run(shell_job("ls /proc | grep -c '^[0-9][0-9]*$'"))
    assert result.status is SandboxStatus.OK
    assert int(result.stdout.decode().strip()) <= 5


def test_engine_missing_inside_the_sandbox_is_fatal(make_runner: RunnerFactory, tmp_path: Path) -> None:
    ghost = ToolProbe(
        name="ghost", available=True, executable=str(tmp_path / "missing" / "ghost"), version="1"
    )
    result = make_runner().run(SandboxJob(engine=ghost))
    assert result.status is SandboxStatus.FATAL
    assert result.reason == "ghost could not be started inside the sandbox"


def test_python_engine_runs_with_its_venv_and_records_binds(make_runner: RunnerFactory) -> None:
    code = "import os, citeproc, lxml; print(os.getcwd()); print(os.environ['HOME'])"
    result = make_runner().run(SandboxJob(engine=probe_python(), args=("-I", "-c", code)))
    assert result.status is SandboxStatus.OK, result.stderr
    assert result.stdout.decode().split() == [WORK_DIR, WORK_DIR]
    info = result.engine_info()
    assert info is not None
    assert info.name == "python" and info.isolation == "bwrap"
    bound = info.detail.get("bound_paths", "")
    real_prefix = os.path.realpath(os.sys.prefix)  # type: ignore[attr-defined]
    assert real_prefix.startswith("/usr") or "<venv>" in bound.split(":")
    # Host-specific prefixes never reach the hashed engine identity.
    assert real_prefix not in bound
    assert os.path.expanduser("~") not in bound


def test_engine_messages_never_contain_the_host_work_dir(
    make_runner: RunnerFactory, sandbox_tmp: Path
) -> None:
    result = make_runner().run(shell_job("pwd; ls /nonexistent-dir"))
    assert result.stdout == b"/work\n"
    assert str(sandbox_tmp).encode() not in result.stdout + result.stderr


def test_python_binds_ignore_cwd_and_pythonpath_entries(
    make_runner: RunnerFactory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    canary_dir = tmp_path / "cwd-like"
    canary_dir.mkdir()
    canary = canary_dir / "canary.txt"
    canary.write_text("CANARY-HOST-DATA\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(canary_dir))
    engine = probe_python()
    assert engine.available
    assert not any(str(canary_dir).startswith(b) for b in engine.bind_paths)
    code = (
        "import citeproc, lxml\n"
        f"try:\n    print(open({str(canary)!r}).read())\n"
        "except OSError as exc:\n    print('blocked', type(exc).__name__)\n"
    )
    result = make_runner().run(SandboxJob(engine=engine, args=("-I", "-c", code)))
    assert result.status is SandboxStatus.OK, result.stderr
    assert b"CANARY-HOST-DATA" not in result.stdout
    assert b"blocked" in result.stdout
