"""SandboxJob validation, limits, environment, bind computation and the unavailable paths."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from citeproof.adapters.sandbox import runner as runner_mod
from citeproof.adapters.sandbox.probe import ToolProbe, probe_bwrap
from citeproof.adapters.sandbox.runner import (
    PROTECTED_ENV,
    WORK_DIR,
    Isolation,
    SandboxJob,
    SandboxLimits,
    SandboxResult,
    SandboxRunner,
    SandboxStatus,
    base_environment,
    bwrap_self_test,
)
from citeproof.config.models import SandboxConfig
from tests.integration.sandbox.helpers import RunnerFactory, shell_job, shell_tool
from tests.support.engines import engine_missing

pytestmark = pytest.mark.integration


def _no_bwrap(tmp_path: Path) -> ToolProbe:
    """A bwrap probe on a PATH without bubblewrap (simulates a host without it)."""
    empty = tmp_path / "no-bwrap-bin"
    empty.mkdir(exist_ok=True)
    return probe_bwrap(str(empty))


# -- job validation -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name", ["../x", "/etc/passwd", ".hidden", "a/b", "", "x" * 65, "a b", "job.aux\n", "-rf"]
)
def test_invalid_file_names_are_rejected(name: str) -> None:
    with pytest.raises(ValueError, match="invalid sandbox file name"):
        SandboxJob(engine=ToolProbe.unavailable("e", "r"), files=((name, b""),))
    with pytest.raises(ValueError, match="invalid sandbox file name"):
        SandboxJob(engine=ToolProbe.unavailable("e", "r"), collect=(name,))


def test_valid_job_and_duplicate_files() -> None:
    engine = ToolProbe.unavailable("e", "r")
    SandboxJob(engine=engine, files=(("job.aux", b""), ("refs.bib", b""), ("style.bst", b"")))
    with pytest.raises(ValueError, match="duplicate"):
        SandboxJob(engine=engine, files=(("a", b""), ("a", b"x")))


@pytest.mark.parametrize("key", PROTECTED_ENV)
def test_protected_environment_cannot_be_overridden(key: str) -> None:
    with pytest.raises(ValueError, match="fixed by the sandbox"):
        SandboxJob(engine=ToolProbe.unavailable("e", "r"), env=((key, "x"),))


@pytest.mark.parametrize(("key", "value"), [("1BAD", "x"), ("A-B", "x"), ("OK", "a\0b")])
def test_invalid_environment_is_rejected(key: str, value: str) -> None:
    with pytest.raises(ValueError, match="invalid environment variable"):
        SandboxJob(engine=ToolProbe.unavailable("e", "r"), env=((key, value),))


def test_other_job_validation() -> None:
    engine = ToolProbe.unavailable("e", "r")
    with pytest.raises(ValueError, match="NUL"):
        SandboxJob(engine=engine, args=("a\0b",))
    with pytest.raises(ValueError, match="absolute"):
        SandboxJob(engine=engine, extra_binds=("relative",))
    with pytest.raises(ValueError, match="always 'ok'"):
        SandboxJob(engine=engine, error_exit_codes=(0, 2))


# -- limits and environment -----------------------------------------------------------------------


def test_limits_from_default_config_match_the_architecture() -> None:
    limits = SandboxLimits.from_config(SandboxConfig())
    assert limits == SandboxLimits(
        wall_timeout_s=10.0, cpu_s=10, fsize_bytes=5 * 1024 * 1024, address_space_bytes=1024 * 1024 * 1024
    )
    with pytest.raises(ValueError):
        SandboxLimits(wall_timeout_s=0)


def test_base_environment_is_fixed() -> None:
    env = base_environment("/opt/bin:/usr/bin:/bin")
    assert env == {
        "BIBINPUTS": ".",
        "BSTINPUTS": ".",
        "HOME": WORK_DIR,
        "LANG": "C",
        "LC_ALL": "C",
        "PATH": "/opt/bin:/usr/bin:/bin",
        "SOURCE_DATE_EPOCH": "0",
        "TMPDIR": WORK_DIR,
        "max_print_line": "10000",
        "openin_any": "p",
        "openout_any": "p",
        "shell_escape": "f",
    }
    assert set(env) == set(PROTECTED_ENV)
    assert base_environment("/bin", max_print_line=200)["max_print_line"] == "200"


def test_limit_prefix_uses_prlimit_without_nproc(make_runner: RunnerFactory) -> None:
    runner = make_runner(cpu_s=7, fsize_mb=2, address_space_mb=512)
    if not runner.prlimit.available:
        engine_missing("prlimit not installed")
    prefix = runner._limit_prefix()
    assert prefix[1:] == ["--cpu=7:8", f"--fsize={2 * 1024 * 1024}", f"--as={512 * 1024 * 1024}", "--"]
    assert not any("nproc" in arg for arg in prefix)


# -- binds ----------------------------------------------------------------------------------------


def test_bind_pairs_skip_usr_and_collapse_nested(tmp_path: Path) -> None:
    (tmp_path / "tex" / "bin").mkdir(parents=True)
    engine = ToolProbe(
        name="x",
        available=True,
        executable=str(tmp_path / "tex" / "bin" / "x"),
        resolved=str(tmp_path / "tex" / "bin" / "x"),
        version="1",
        bind_paths=(str(tmp_path / "tex"),),
    )
    pairs = runner_mod._bind_pairs(engine, ("/usr/lib", str(tmp_path / "missing")))
    assert pairs == [(str(tmp_path / "tex"), str(tmp_path / "tex"))]


@pytest.mark.posix
def test_symlink_hops_and_link_args(tmp_path: Path) -> None:
    real = tmp_path / "python-3.12.15" / "bin"
    real.mkdir(parents=True)
    (real / "python3.12").write_text("", encoding="utf-8")
    (tmp_path / "python-3.12").symlink_to(tmp_path / "python-3.12.15")
    venv = tmp_path / "venv" / "bin"
    venv.mkdir(parents=True)
    (venv / "python").symlink_to(tmp_path / "python-3.12" / "bin" / "python3.12")
    hops = runner_mod._symlink_hops(str(venv / "python"))
    assert hops == [
        (str(venv / "python"), str(tmp_path / "python-3.12" / "bin" / "python3.12")),
        (str(tmp_path / "python-3.12"), str(tmp_path / "python-3.12.15")),
    ]
    pairs = [(str(tmp_path / "venv"), str(tmp_path / "venv")), (str(real.parent), str(real.parent))]
    # The venv link lies inside a bind; the version alias link does not and must be recreated.
    assert runner_mod._link_args(str(venv / "python"), pairs) == [
        "--symlink",
        str(tmp_path / "python-3.12.15"),
        str(tmp_path / "python-3.12"),
    ]


def test_json_status_parsing() -> None:
    parse = runner_mod._parse_json_status
    assert parse(b"") == (False, None)
    assert parse(b'{ "child-pid": 12 }\n') == (True, None)
    assert parse(b'{ "child-pid": 12 }\n{ "exit-code": 153 }\n') == (True, 153)
    assert parse(b'garbage\n{ "child-pid": 1 }\n{ "exit-code": true }\n') == (True, None)


# -- unavailable ----------------------------------------------------------------------------------


def test_without_bwrap_official_jobs_run_with_limits_only(
    make_runner: RunnerFactory, tmp_path: Path, sandbox_tmp: Path
) -> None:
    runner = make_runner(bwrap=_no_bwrap(tmp_path), os_name="linux")
    assert runner.isolation() == (Isolation.RLIMITS_ONLY, "bubblewrap not installed")
    assert runner.available()
    assert runner.level().value == "limits-only"
    result = runner.run(shell_job("echo hi > out", collect=("out",)))
    assert result.status is SandboxStatus.OK
    assert result.output("out") == b"hi\n"
    assert result.isolation is Isolation.RLIMITS_ONLY
    info = result.engine_info()
    assert info is not None and info.detail["sandbox_level"] == "limits-only"
    assert list(sandbox_tmp.iterdir()) == []


def test_without_bwrap_untrusted_jobs_are_refused(
    make_runner: RunnerFactory, tmp_path: Path, sandbox_tmp: Path
) -> None:
    runner = make_runner(bwrap=_no_bwrap(tmp_path), os_name="linux")
    result = runner.run(shell_job("echo hi > out", collect=("out",), untrusted="a user-supplied .bst style"))
    assert result.status is SandboxStatus.UNAVAILABLE
    assert result.reason == (
        "a user-supplied .bst style runs only inside an OS sandbox, and none is available "
        "(bubblewrap not installed); --allow-unsandboxed-styles (sandbox.allow_unsandboxed_styles = "
        "true) runs it with resource limits only"
    )
    assert result.outputs == () and result.stdout == b""
    assert result.isolation is None
    assert list(sandbox_tmp.iterdir()) == []  # nothing was even created
    assert runner.isolation_for("a user-supplied .bst style")[0] is None
    assert runner.isolation_for(None) == (Isolation.RLIMITS_ONLY, "bubblewrap not installed")


@pytest.mark.parametrize("key", ["allow_unisolated", "allow_unsandboxed_styles"])
def test_allowing_unsandboxed_styles_runs_untrusted_jobs_with_limits_only(
    make_runner: RunnerFactory, tmp_path: Path, key: str
) -> None:
    runner = make_runner(bwrap=_no_bwrap(tmp_path), os_name="linux", **{key: True})
    assert runner.allows_unsandboxed
    assert runner.isolation() == (Isolation.RLIMITS_ONLY, "bubblewrap not installed")
    result = runner.run(shell_job("echo hi > out", collect=("out",), untrusted="a user-supplied .bst style"))
    assert result.status is SandboxStatus.OK and result.isolation is Isolation.RLIMITS_ONLY


def test_bwrap_disabled_by_configuration_selects_limits_only(make_runner: RunnerFactory) -> None:
    runner = make_runner(use_bwrap=False, os_name="linux")
    mode, reason = runner.isolation()
    assert mode is Isolation.RLIMITS_ONLY
    assert reason == "bubblewrap disabled by configuration (sandbox.use_bwrap = false)"
    assert runner.run(shell_job("true")).status is SandboxStatus.OK
    assert runner.run(shell_job("true", untrusted="x")).status is SandboxStatus.UNAVAILABLE


def test_missing_engine_is_unavailable_with_its_reason(make_runner: RunnerFactory) -> None:
    engine = ToolProbe.unavailable("bibtex", "bibtex not found (TeX Live not installed)")
    result = make_runner().run(SandboxJob(engine=engine, args=("job",)))
    assert result.status is SandboxStatus.UNAVAILABLE
    assert result.reason == "bibtex not found (TeX Live not installed)"
    assert result.engine_info() is None


@pytest.mark.posix
def test_bwrap_self_test_reports_reason_for_unusable_bwrap(tmp_path: Path) -> None:
    assert bwrap_self_test(_no_bwrap(tmp_path)) == "bubblewrap not installed"
    broken = tmp_path / "broken-bin"
    broken.mkdir()
    fake = broken / "bwrap"
    fake.write_text(
        "#!/bin/sh\nif [ \"$1\" = --version ]; then echo 'bubblewrap 0.0.1'; exit 0; fi\nexit 1\n"
    )
    fake.chmod(0o755)
    probe = probe_bwrap(str(broken))
    assert probe.available
    reason = bwrap_self_test(probe)
    assert reason is not None and reason.startswith("bubblewrap cannot create namespaces")
    runner = SandboxRunner(SandboxConfig(), bwrap=probe, temp_root=str(tmp_path), os_name="linux")
    assert runner.isolation()[0] is Isolation.RLIMITS_ONLY
    assert runner.run(shell_job("true", untrusted="x")).status is SandboxStatus.UNAVAILABLE
    assert runner.run(shell_job("true")).status is SandboxStatus.OK


def test_result_helpers() -> None:
    engine = shell_tool()
    result = SandboxResult(
        SandboxStatus.OK,
        engine,
        isolation=Isolation.BWRAP,
        outputs=(("a", b"1"), ("b", b"2")),
        bound_paths=("/opt/tex",),
    )
    assert result.output("a") == b"1" and result.output("zz") is None
    info = result.engine_info({"max_print_line": "10000"})
    assert info is not None
    assert info.isolation == "bwrap"
    assert info.detail == {
        "bound_paths": "/opt/tex",
        "max_print_line": "10000",
        "sandbox_level": "os-sandbox",
    }
    assert result.level is not None and result.level.value == "os-sandbox"
    assert info.executable_sha256 == engine.executable_sha256
    assert os.path.isabs(engine.executable or "")
