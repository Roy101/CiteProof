"""Status mapping, limits, output capture and cleanup, under bwrap and in rlimits-only mode."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from citeproof.adapters.sandbox.probe import ToolProbe, probe_bwrap
from citeproof.adapters.sandbox.runner import WORK_DIR, Isolation, SandboxJob, SandboxRunner, SandboxStatus
from tests.integration.sandbox.helpers import RunnerFactory, shell_job, shell_tool
from tests.support.engines import engine_missing

pytestmark = pytest.mark.integration

#: rlimits-only applies setrlimit/prlimit before exec and maps POSIX signals; Windows engines run in
#: a Job Object instead (tests/unit/sandbox_platforms/test_windows.py).
posix_rlimits = pytest.mark.skipif(
    sys.platform == "win32",
    reason="rlimits-only mode does not exist on Windows; engines run in a Job Object there",
)

MODES = [
    pytest.param(Isolation.BWRAP, marks=pytest.mark.sandbox, id="bwrap"),
    pytest.param(Isolation.RLIMITS_ONLY, marks=posix_rlimits, id="rlimits-only"),
]


def _runner(make_runner: RunnerFactory, mode: Isolation, tmp_path: Path, **config: object) -> SandboxRunner:
    if mode is Isolation.RLIMITS_ONLY:
        # No OS sandbox on any host: neither bubblewrap (Linux) nor sandbox-exec (macOS).
        empty = tmp_path / "no-bwrap-bin"
        empty.mkdir(exist_ok=True)
        config = {
            "bwrap": probe_bwrap(str(empty)),
            "sandbox_exec": ToolProbe.unavailable("sandbox-exec", "sandbox-exec not available"),
            "allow_unisolated": True,
            **config,
        }
    runner = make_runner(**config)
    assert runner.isolation()[0] is mode
    return runner


@pytest.mark.parametrize("mode", MODES)
def test_ok_run_captures_outputs_stdout_and_stdin(
    make_runner: RunnerFactory, mode: Isolation, tmp_path: Path, sandbox_tmp: Path
) -> None:
    runner = _runner(make_runner, mode, tmp_path)
    job = shell_job(
        "cat in.txt > out.txt; printf 'from-stdin:'; cat; printf 'err' >&2; pwd > where; ln -s /etc/passwd link",
        files=(("in.txt", b"payload\n"),),
        collect=("out.txt", "where", "link", "never-written"),
        stdin=b"hello",
    )
    result = runner.run(job)
    assert result.status is SandboxStatus.OK, result
    assert result.reason is None and result.exit_code == 0 and result.signal is None
    assert result.isolation is mode
    assert result.stdout == b"from-stdin:hello"
    assert result.stderr == b"err"
    assert result.output("out.txt") == b"payload\n"
    # Symlinks are never followed when collecting; missing files are absent.
    assert result.output("link") is None and result.output("never-written") is None
    assert [name for name, _ in result.outputs] == ["out.txt", "where"]
    if mode is Isolation.BWRAP:
        assert result.output("where") == b"/work\n"
    info = result.engine_info()
    assert info is not None and info.isolation == mode.value
    assert result.elapsed_s is not None and result.elapsed_s >= 0
    assert list(sandbox_tmp.iterdir()) == []  # work directory removed


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    ("code", "declared", "status"),
    [(2, (2,), SandboxStatus.ERROR), (2, (), SandboxStatus.FATAL), (1, (2,), SandboxStatus.FATAL)],
)
def test_exit_code_mapping(
    make_runner: RunnerFactory,
    mode: Isolation,
    tmp_path: Path,
    code: int,
    declared: tuple[int, ...],
    status: SandboxStatus,
) -> None:
    runner = _runner(make_runner, mode, tmp_path)
    job = shell_job(f"echo partial > out; exit {code}", collect=("out",), error_exit_codes=declared)
    result = runner.run(job)
    assert result.status is status
    assert result.exit_code == code
    assert result.reason == f"sh exited with status {code}"
    assert result.output("out") == b"partial\n"  # error/fatal keep the (partial) output


@pytest.mark.parametrize("mode", MODES)
def test_wall_timeout_discards_output_and_kills_children(
    make_runner: RunnerFactory, mode: Isolation, tmp_path: Path, sandbox_tmp: Path
) -> None:
    runner = _runner(make_runner, mode, tmp_path, wall_timeout_s=1.0, cpu_s=30)
    marker = f"31.{uuid.uuid4().int % 10**8}"
    job = shell_job(f"echo started > out; echo noise; sleep {marker} & sleep 60", collect=("out",))
    result = runner.run(job)
    assert result.status is SandboxStatus.TIMEOUT
    assert result.reason == "sh exceeded the wall timeout of 1 s"
    assert result.outputs == () and result.stdout == b""
    assert result.elapsed_s is not None and result.elapsed_s < 10
    survivors = subprocess.run(
        [shutil.which("pgrep") or "/usr/bin/pgrep", "-f", f"sleep {marker}"], capture_output=True, check=False
    )
    assert survivors.stdout == b"", "a child process outlived the timeout"
    assert list(sandbox_tmp.iterdir()) == []


@pytest.mark.parametrize("mode", MODES)
def test_cpu_limit_is_a_resource_limit(make_runner: RunnerFactory, mode: Isolation, tmp_path: Path) -> None:
    runner = _runner(make_runner, mode, tmp_path, wall_timeout_s=20.0, cpu_s=1)
    result = runner.run(shell_job("echo x > out; while :; do :; done", collect=("out",)))
    assert result.status is SandboxStatus.RESOURCE_LIMIT
    assert result.limit == "cpu"
    assert result.reason == "sh hit the cpu resource limit"
    assert result.outputs == ()


@pytest.mark.parametrize("mode", MODES)
def test_oversized_output_hits_fsize_and_is_discarded(
    make_runner: RunnerFactory, mode: Isolation, tmp_path: Path
) -> None:
    runner = _runner(make_runner, mode, tmp_path, fsize_mb=1)
    result = runner.run(shell_job("head -c 3000000 /dev/zero > big.bbl", collect=("big.bbl",)))
    assert result.status is SandboxStatus.RESOURCE_LIMIT
    assert result.limit == "fsize"
    assert result.reason == "sh hit the fsize resource limit"
    assert result.outputs == ()


@pytest.mark.parametrize("mode", MODES)
def test_oversized_stdout_hits_fsize(make_runner: RunnerFactory, mode: Isolation, tmp_path: Path) -> None:
    runner = _runner(make_runner, mode, tmp_path, fsize_mb=1)
    result = runner.run(shell_job("head -c 3000000 /dev/zero"))
    assert result.status is SandboxStatus.RESOURCE_LIMIT
    assert result.limit == "fsize"
    assert result.stdout == b""


@pytest.mark.parametrize("mode", MODES)
def test_other_signals_are_fatal(make_runner: RunnerFactory, mode: Isolation, tmp_path: Path) -> None:
    runner = _runner(make_runner, mode, tmp_path)
    result = runner.run(shell_job("kill -TERM $$"))
    assert result.status is SandboxStatus.FATAL
    assert result.signal == 15
    assert result.reason == "sh was terminated by signal 15"


@pytest.mark.parametrize("mode", MODES)
def test_host_environment_is_not_visible(
    make_runner: RunnerFactory, mode: Isolation, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CITEPROOF_SECRET_TOKEN", "s3cr3t-value")
    monkeypatch.setenv("CITEPROOF_CROSSREF_EMAIL", "someone@example.org")
    runner = _runner(make_runner, mode, tmp_path)
    result = runner.run(shell_job("env", env=(("JOB_VAR", "1"),)))
    assert result.status is SandboxStatus.OK
    env = dict(line.split("=", 1) for line in result.stdout.decode().splitlines() if "=" in line)
    assert "CITEPROOF_SECRET_TOKEN" not in env and "CITEPROOF_CROSSREF_EMAIL" not in env
    assert b"s3cr3t-value" not in result.stdout
    assert env["LC_ALL"] == "C" and env["SOURCE_DATE_EPOCH"] == "0" and env["max_print_line"] == "10000"
    assert env["openout_any"] == "p" and env["openin_any"] == "p" and env["shell_escape"] == "f"
    assert env["JOB_VAR"] == "1"
    # the engine's own directory first, then the system directories, without repeats (on macOS
    # the shell is /bin/sh, which gives "/bin:/usr/bin"; on Linux it is under /usr/bin)
    engine_dir = os.path.dirname(shell_tool().executable or "")
    assert env["PATH"] == ":".join(dict.fromkeys([engine_dir, "/usr/bin", "/bin"]))
    expected = {k for k in env if k not in ("PWD", "SHLVL", "_", "OLDPWD")}
    assert expected == {
        "BIBINPUTS",
        "BSTINPUTS",
        "HOME",
        "JOB_VAR",
        "LANG",
        "LC_ALL",
        "PATH",
        "SOURCE_DATE_EPOCH",
        "TMPDIR",
        "max_print_line",
        "openin_any",
        "openout_any",
        "shell_escape",
    }
    if mode is Isolation.BWRAP:
        assert env["HOME"] == WORK_DIR


@posix_rlimits
def test_rlimits_only_normalizes_the_work_dir_in_messages(make_runner: RunnerFactory, tmp_path: Path) -> None:
    runner = _runner(make_runner, Isolation.RLIMITS_ONLY, tmp_path)
    result = runner.run(shell_job("pwd; pwd >&2"))
    assert result.stdout == b"/work\n" and result.stderr == b"/work\n"


@posix_rlimits
def test_rlimits_without_prlimit_binary_uses_setrlimit(make_runner: RunnerFactory, tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    runner = _runner(
        make_runner,
        Isolation.RLIMITS_ONLY,
        tmp_path,
        prlimit=ToolProbe.unavailable("prlimit", "prlimit not installed"),
        fsize_mb=1,
    )
    assert runner._limit_prefix() == []
    result = runner.run(shell_job("head -c 3000000 /dev/zero > big", collect=("big",)))
    assert result.status is SandboxStatus.RESOURCE_LIMIT and result.limit == "fsize"
    assert runner.run(shell_job("exit 0")).status is SandboxStatus.OK


@posix_rlimits
def test_rlimits_only_engine_that_cannot_start_is_fatal(make_runner: RunnerFactory, tmp_path: Path) -> None:
    runner = _runner(
        make_runner,
        Isolation.RLIMITS_ONLY,
        tmp_path,
        prlimit=ToolProbe.unavailable("prlimit", "prlimit not installed"),
    )
    ghost = ToolProbe(name="ghost", available=True, executable=str(tmp_path / "nope"), version="1")
    result = runner.run(SandboxJob(engine=ghost))
    assert result.status is SandboxStatus.FATAL
    assert result.reason == "ghost could not be started"


@posix_rlimits
def test_work_directory_removed_even_if_engine_locks_it(
    make_runner: RunnerFactory, tmp_path: Path, sandbox_tmp: Path
) -> None:
    runner = _runner(make_runner, Isolation.RLIMITS_ONLY, tmp_path)
    result = runner.run(shell_job("mkdir -p d/e && touch d/e/f && chmod 000 d/e d"))
    assert result.status is SandboxStatus.OK
    assert list(sandbox_tmp.iterdir()) == []


def test_shell_helper_is_absolute() -> None:
    assert os.path.isabs(shell_tool().executable or "")


@posix_rlimits
def test_rlimits_only_engine_missing_behind_prlimit_is_fatal(
    make_runner: RunnerFactory, tmp_path: Path
) -> None:
    runner = _runner(make_runner, Isolation.RLIMITS_ONLY, tmp_path)
    if not runner.prlimit.available:
        engine_missing("prlimit not installed")
    ghost = ToolProbe(name="ghost", available=True, executable=str(tmp_path / "nope"), version="1")
    result = runner.run(SandboxJob(engine=ghost))
    assert result.status is SandboxStatus.FATAL
    assert result.reason == "ghost could not be started"


@posix_rlimits
def test_rlimits_only_records_no_bound_paths(make_runner: RunnerFactory, tmp_path: Path) -> None:
    runner = _runner(make_runner, Isolation.RLIMITS_ONLY, tmp_path)
    result = runner.run(shell_job("true"))
    assert result.status is SandboxStatus.OK
    assert result.bound_paths == ()
    info = result.engine_info()
    assert info is not None and info.isolation == "rlimits-only" and "bound_paths" not in info.detail


@pytest.mark.parametrize("mode", MODES)
def test_concurrent_runs_are_independent(
    make_runner: RunnerFactory, mode: Isolation, tmp_path: Path, sandbox_tmp: Path
) -> None:
    from concurrent.futures import ThreadPoolExecutor

    runner = _runner(make_runner, mode, tmp_path)
    jobs = [
        shell_job(f"cat in > out; echo {i} >> out", files=(("in", b"job"),), collect=("out",))
        for i in range(6)
    ]
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(runner.run, jobs))
    assert [r.output("out") for r in results] == [f"job{i}\n".encode() for i in range(6)]
    assert list(sandbox_tmp.iterdir()) == []
