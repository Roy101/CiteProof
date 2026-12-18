"""macOS ``sandbox-exec``: the generated profile (as text), the probe, the self-test and the runner's
macOS code path. A stand-in ``sandbox-exec`` records the profile and runs the command, so the
code path is exercised on every platform; ``test_real_sandbox_exec_*`` run on macOS only."""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from citeproof.adapters.sandbox import host, macos
from citeproof.adapters.sandbox.macos import (
    DEVICE_WRITES,
    default_private_roots,
    framework_interpreters,
    probe_sandbox_exec,
    real_paths,
    sandbox_exec_argv,
    sandbox_exec_self_test,
    sandbox_profile,
    sbpl_string,
)
from citeproof.adapters.sandbox.probe import ToolProbe, executable_sha256, probe_python
from citeproof.adapters.sandbox.runner import Isolation, SandboxJob, SandboxRunner, SandboxStatus
from citeproof.config.models import SandboxConfig

#: sandbox-exec profiles hold POSIX paths; the stand-in tools are shell scripts.
pytestmark = pytest.mark.posix

EXPECTED = """\
;; CiteProof engine sandbox profile
(version 1)
(allow default)
(deny network*)
(deny mach-lookup)
(allow mach-lookup (global-name "com.apple.system.logger") \
(global-name "com.apple.system.notification_center") \
(global-name "com.apple.system.opendirectoryd.libinfo"))
(deny signal (target others))
(deny ipc-posix-shm*)
(deny ipc-sysv*)
(deny iokit-open)
(deny sysctl-write)
(deny process-fork)
(deny process-exec*)
(allow process-exec* (literal "/opt/tex/bin/bibtex"))
(deny file-write*)
(allow file-write* (subpath "/sbx/run1") (literal "/dev/dtracehelper") (literal "/dev/null") \
(literal "/dev/zero"))
(deny file-read* (subpath "/Users") (subpath "/Users/a"))
(allow file-read* (subpath "/Users/a/venv") (subpath "/opt/tex") (subpath "/sbx/run1"))
(allow file-read-metadata (literal "/Users") (literal "/Users/a"))
"""


def test_profile_text_is_exact() -> None:
    profile = sandbox_profile(
        writable_root="/sbx/run1",
        executables=["/opt/tex/bin/bibtex", "/opt/tex/bin/bibtex"],
        readable=["/opt/tex", "/Users/a/venv"],
        private_roots=["/Users", "/Users/a"],
    )
    assert profile == EXPECTED


def test_profile_is_deterministic_and_order_independent() -> None:
    a = sandbox_profile(
        writable_root="/sbx/r",
        executables=["/b/x", "/a/x"],
        readable=["/z", "/y"],
        private_roots=["/q", "/p"],
    )
    b = sandbox_profile(
        writable_root="/sbx/r",
        executables=["/a/x", "/b/x"],
        readable=["/y", "/z", "/y"],
        private_roots=["/p", "/q"],
    )
    assert a == b
    assert '(allow process-exec* (literal "/a/x") (literal "/b/x"))' in a


def test_profile_denies_network_writes_and_other_programs() -> None:
    profile = sandbox_profile(writable_root="/sbx/r", executables=["/usr/bin/true"], private_roots=["/Users"])
    lines = profile.splitlines()
    assert "(deny network*)" in lines
    assert "(deny file-write*)" in lines
    assert "(deny process-exec*)" in lines and "(deny process-fork)" in lines
    # no launchd service beyond the fixed list, no signals to other processes, no device access
    assert "(deny mach-lookup)" in lines
    assert "(deny signal (target others))" in lines
    assert "(deny iokit-open)" in lines and "(deny sysctl-write)" in lines
    assert "com.apple.coreservices.launchservicesd" not in profile
    # the run directory is the only writable tree; later rules win, so allows follow denies
    assert lines.index("(deny file-write*)") < next(
        i for i, ln in enumerate(lines) if ln.startswith("(allow file-write*")
    )
    for device in DEVICE_WRITES:
        assert f'(literal "{device}")' in profile


def test_profile_lets_the_engine_look_up_the_directories_above_its_own() -> None:
    profile = sandbox_profile(
        writable_root="/private/var/folders/xy/T/run",
        executables=["/Users/a/work/.venv/bin/python"],
        readable=["/Users/a/work/.venv"],
        private_roots=["/Users", "/Users/a", "/private/var/folders/xy/T"],
    )
    lookups = [ln for ln in profile.splitlines() if ln.startswith("(allow file-read-metadata")]
    assert lookups == [
        '(allow file-read-metadata (literal "/Users") (literal "/Users/a") (literal "/Users/a/work") '
        '(literal "/private/var/folders/xy/T"))'
    ]
    # only the directories themselves: their contents stay unreadable
    assert '(allow file-read* (subpath "/Users/a/work/.venv") (subpath "/private/var/folders/xy/T/run"))' in (
        profile.splitlines()
    )


def test_framework_python_launcher_adds_the_app_interpreter(tmp_path: Path) -> None:
    version = tmp_path / "Library" / "Frameworks" / "Python.framework" / "Versions" / "3.12"
    launcher = version / "bin" / "python3.12"
    app = version / "Resources" / "Python.app" / "Contents" / "MacOS" / "Python"
    for exe in (launcher, app):
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"")
    venv_python = tmp_path / "venv" / "bin" / "python"
    venv_python.parent.mkdir(parents=True)
    venv_python.symlink_to(launcher)
    assert framework_interpreters([str(venv_python), str(launcher)]) == (str(app),)


def test_framework_interpreter_uses_the_framework_name(tmp_path: Path) -> None:
    version = tmp_path / "PythonT.framework" / "Versions" / "3.13"
    launcher = version / "bin" / "python3.13t"
    app = version / "Resources" / "Python.app" / "Contents" / "MacOS" / "PythonT"
    for exe in (launcher, app):
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"")
    assert framework_interpreters([str(launcher)]) == (str(app),)


def test_other_executables_have_no_framework_interpreter(tmp_path: Path) -> None:
    plain = tmp_path / "python" / "bin" / "python3.12"
    plain.parent.mkdir(parents=True)
    plain.write_bytes(b"")
    # a framework layout whose Python.app is missing adds nothing either
    bare = tmp_path / "Python.framework" / "Versions" / "3.12" / "bin" / "python3.12"
    bare.parent.mkdir(parents=True)
    bare.write_bytes(b"")
    assert framework_interpreters([str(plain), str(bare), "relative/python", ""]) == ()


def test_profile_without_private_roots_has_no_read_rules() -> None:
    profile = sandbox_profile(writable_root="/sbx/r", executables=["/usr/bin/true"])
    assert "file-read" not in profile


def test_profile_lists_real_paths_of_symlinks(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    profile = sandbox_profile(writable_root=str(link), executables=["/usr/bin/true"])
    assert f'(subpath "{link}")' in profile and f'(subpath "{real}")' in profile


@pytest.mark.parametrize("bad", [{"writable_root": "relative"}, {"executables": []}])
def test_profile_arguments_are_checked(bad: dict[str, object]) -> None:
    kwargs: dict[str, object] = {"writable_root": "/sbx", "executables": ["/usr/bin/true"]}
    kwargs.update(bad)
    with pytest.raises(ValueError):
        sandbox_profile(**kwargs)  # type: ignore[arg-type]


def test_sbpl_string_escapes_quotes_and_backslashes() -> None:
    assert sbpl_string("/a b/c") == '"/a b/c"'
    assert sbpl_string('/x"y') == '"/x\\"y"'
    assert sbpl_string("/x\\y") == '"/x\\\\y"'


@pytest.mark.parametrize("bad", ["/a\nb", "/a\x00b", "/a\x7fb", "/a\tb"])
def test_sbpl_string_refuses_control_characters(bad: str) -> None:
    with pytest.raises(ValueError, match="control characters"):
        sbpl_string(bad)


def test_real_paths_skips_relative_and_empty() -> None:
    assert real_paths(["", "rel/x", "/a/../b"]) == ("/b",)


def test_default_private_roots_cover_user_trees(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(macos.tempfile, "gettempdir", lambda: "/var/folders/xy/T")
    roots = default_private_roots(home="/Users/someone")
    for expected in ("/Users", "/Volumes", "/Users/someone", "/var/folders/xy/T", "/private/tmp"):
        assert expected in roots
    assert "/" not in default_private_roots(home="/")


def test_argv() -> None:
    assert sandbox_exec_argv("/usr/bin/sandbox-exec", "(version 1)\n", ["/bin/x", "-a"]) == [
        "/usr/bin/sandbox-exec",
        "-p",
        "(version 1)\n",
        "/bin/x",
        "-a",
    ]
    with pytest.raises(ValueError):
        sandbox_exec_argv("/usr/bin/sandbox-exec", "p", ["relative"])
    with pytest.raises(ValueError):
        sandbox_exec_argv("/usr/bin/sandbox-exec", "p", [])


# -- probe and self-test ---------------------------------------------------------------------------

#: A stand-in for sandbox-exec: checks ``-p PROFILE``, keeps the profile in the working directory
#: (the engine's work directory) and runs the command.
FAKE_SANDBOX_EXEC = """#!/bin/sh
[ "$1" = "-p" ] || { echo "sandbox-exec: usage" >&2; exit 64; }
printf '%s' "$2" > sandbox.sb 2>/dev/null
shift 2
exec "$@"
"""

#: A stand-in that rejects every profile, as sandbox-exec does for an invalid one.
REJECTING_SANDBOX_EXEC = """#!/bin/sh
echo "sandbox-exec: syntax error in profile" >&2
exit 65
"""


def _script(tmp_path: Path, name: str, body: str) -> Path:
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def _tool(path: Path) -> ToolProbe:
    return ToolProbe(
        name="sandbox-exec",
        available=True,
        executable=str(path),
        resolved=str(path),
        version="macOS 15.0",
        executable_sha256=executable_sha256(str(path)),
    )


def test_probe_is_unavailable_off_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host, "host_os", lambda: "linux")
    probe = probe_sandbox_exec()
    assert not probe.available and probe.reason == "sandbox-exec exists on macOS only"


def test_probe_on_macos(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(host, "host_os", lambda: "darwin")
    monkeypatch.setattr(macos.platform, "mac_ver", lambda: ("15.1", ("", "", ""), "arm64"))
    fake = _script(tmp_path, "sandbox-exec", FAKE_SANDBOX_EXEC)
    probe = probe_sandbox_exec(str(fake))
    assert probe.available and probe.version == "macOS 15.1"
    assert probe.executable_sha256 == executable_sha256(str(fake))
    missing = probe_sandbox_exec(str(tmp_path / "absent"))
    assert not missing.available and missing.reason == "sandbox-exec not available"


def test_self_test_passes_with_a_working_sandbox_exec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    here = tmp_path / "caller"
    here.mkdir()
    monkeypatch.chdir(here)
    assert sandbox_exec_self_test(_tool(_script(tmp_path, "sandbox-exec", FAKE_SANDBOX_EXEC))) is None
    # the self-test runs in its own scratch directory and leaves nothing in the caller's
    assert list(here.iterdir()) == []


def test_self_test_reports_a_rejected_profile(tmp_path: Path) -> None:
    reason = sandbox_exec_self_test(_tool(_script(tmp_path, "sbx-reject", REJECTING_SANDBOX_EXEC)))
    assert reason == "sandbox-exec could not apply the sandbox profile"


def test_self_test_of_a_missing_tool() -> None:
    assert sandbox_exec_self_test(ToolProbe.unavailable("sandbox-exec", "sandbox-exec not available")) == (
        "sandbox-exec not available"
    )


def test_self_test_of_an_unstartable_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: object, **kwargs: object) -> object:
        raise OSError("exec format error")

    monkeypatch.setattr(macos.subprocess, "run", boom)
    tool = ToolProbe(name="sandbox-exec", available=True, executable="/nope/sbx-boom", version="x")
    assert sandbox_exec_self_test(tool) == "sandbox-exec could not be started"


# -- the runner on macOS ---------------------------------------------------------------------------


def _sh() -> ToolProbe:
    path = "/bin/sh"
    return ToolProbe(
        name="sh", available=True, executable=path, resolved=os.path.realpath(path), version="system"
    )


def _darwin_runner(tmp_path: Path, sandbox_exec: ToolProbe, **config: object) -> SandboxRunner:
    root = tmp_path / "sandbox-tmp"
    root.mkdir(exist_ok=True)
    return SandboxRunner(
        SandboxConfig.model_validate({"wall_timeout_s": 5.0, **config}),
        sandbox_exec=sandbox_exec,
        os_name="darwin",
        temp_root=str(root),
    )


def test_runner_uses_sandbox_exec_on_macos(tmp_path: Path) -> None:
    runner = _darwin_runner(tmp_path, _tool(_script(tmp_path, "sandbox-exec", FAKE_SANDBOX_EXEC)))
    assert runner.isolation() == (Isolation.SANDBOX_EXEC, None)
    assert runner.level().value == "os-sandbox"
    assert not runner.bwrap.available and runner.bwrap.reason == "bubblewrap exists on Linux only"
    job = SandboxJob(
        engine=_sh(),
        args=("-c", "echo out; pwd"),
        collect=("sandbox.sb",),
        untrusted="a user-supplied .bst style",
    )
    result = runner.run(job)
    assert result.status is SandboxStatus.OK, result
    assert result.stdout == b"out\n/work\n"  # the host work path never reaches messages
    profile = (result.output("sandbox.sb") or b"").decode()
    assert profile.startswith(";; CiteProof engine sandbox profile\n")
    assert "(deny network*)" in profile
    assert '(allow process-exec* (literal "/bin/sh")' in profile
    info = result.engine_info()
    assert info is not None and info.isolation == "sandbox-exec"
    assert info.detail["sandbox_level"] == "os-sandbox"
    assert list((tmp_path / "sandbox-tmp").iterdir()) == []


def test_runner_allows_the_interpreter_of_a_framework_python(tmp_path: Path) -> None:
    version = tmp_path / "Python.framework" / "Versions" / "3.12"
    app = version / "Resources" / "Python.app" / "Contents" / "MacOS" / "Python"
    app.parent.mkdir(parents=True)
    app.write_bytes(b"")
    launcher = _script(tmp_path, "launcher", "#!/bin/sh\necho launched\n")
    (version / "bin").mkdir()
    (version / "bin" / "python3.12").symlink_to(launcher)
    python = ToolProbe(
        name="python",
        available=True,
        executable=str(version / "bin" / "python3.12"),
        resolved=str(launcher),
        version="3.12.0",
    )
    runner = _darwin_runner(tmp_path, _tool(_script(tmp_path, "sandbox-exec", FAKE_SANDBOX_EXEC)))
    result = runner.run(SandboxJob(engine=python, collect=("sandbox.sb",)))
    assert result.status is SandboxStatus.OK, result
    assert result.stdout == b"launched\n"
    profile = (result.output("sandbox.sb") or b"").decode()
    assert f'(literal "{app}")' in next(
        ln for ln in profile.splitlines() if ln.startswith("(allow process-exec*")
    )


def test_runner_maps_a_rejected_profile_to_fatal(tmp_path: Path) -> None:
    runner = _darwin_runner(tmp_path, _tool(_script(tmp_path, "sandbox-exec", FAKE_SANDBOX_EXEC)))
    assert runner.isolation()[0] is Isolation.SANDBOX_EXEC
    runner._sandbox_exec = _tool(_script(tmp_path, "sbx-reject", REJECTING_SANDBOX_EXEC))
    result = runner.run(SandboxJob(engine=_sh(), args=("-c", "true")))
    assert result.status is SandboxStatus.FATAL
    assert result.reason == "sh could not be started inside the sandbox"


def test_runner_on_macos_without_sandbox_exec_uses_limits_only(tmp_path: Path) -> None:
    runner = _darwin_runner(tmp_path, ToolProbe.unavailable("sandbox-exec", "sandbox-exec not available"))
    assert runner.isolation() == (Isolation.RLIMITS_ONLY, "sandbox-exec not available")
    ok = runner.run(SandboxJob(engine=_sh(), args=("-c", "echo hi")))
    assert ok.status is SandboxStatus.OK and ok.stdout == b"hi\n"
    refused = runner.run(
        SandboxJob(engine=_sh(), args=("-c", "true"), untrusted="the citeproc-py fallback renderer")
    )
    assert refused.status is SandboxStatus.UNAVAILABLE
    assert refused.reason is not None and "(sandbox-exec not available)" in refused.reason
    allowed = _darwin_runner(
        tmp_path,
        ToolProbe.unavailable("sandbox-exec", "sandbox-exec not available"),
        allow_unsandboxed_styles=True,
    )
    assert (
        allowed.run(SandboxJob(engine=_sh(), args=("-c", "true"), untrusted="x")).status is SandboxStatus.OK
    )


def test_runner_on_macos_rejecting_self_test_uses_limits_only(tmp_path: Path) -> None:
    runner = _darwin_runner(tmp_path, _tool(_script(tmp_path, "sbx-reject2", REJECTING_SANDBOX_EXEC)))
    assert runner.isolation() == (Isolation.RLIMITS_ONLY, "sandbox-exec could not apply the sandbox profile")


def test_macos_limits_are_still_enforced(tmp_path: Path) -> None:
    runner = _darwin_runner(tmp_path, _tool(_script(tmp_path, "sandbox-exec", FAKE_SANDBOX_EXEC)), cpu_s=1)
    result = runner.run(SandboxJob(engine=_sh(), args=("-c", "while :; do :; done")))
    assert result.status is SandboxStatus.RESOURCE_LIMIT and result.limit == "cpu"


# -- real sandbox-exec (macOS only; runs in the CI matrix) -----------------------------------------

darwin_only = pytest.mark.skipif(sys.platform != "darwin", reason="sandbox-exec exists on macOS only")


@darwin_only
def test_real_sandbox_exec_is_the_isolation_mode(tmp_path: Path) -> None:
    runner = SandboxRunner(SandboxConfig(), temp_root=str(tmp_path))
    assert runner.isolation() == (Isolation.SANDBOX_EXEC, None)


@darwin_only
def test_real_sandbox_exec_confines_python(tmp_path: Path) -> None:
    python = probe_python()
    if not python.available:
        pytest.skip(python.reason or "python unavailable")
    secret = Path.home() / f".citeproof-sandbox-test-{os.getpid()}"
    secret.write_text("host-only-secret", encoding="utf-8")
    outside = Path.home() / f".citeproof-sandbox-write-{os.getpid()}"
    code = f"""
import socket
results = []
try:
    socket.create_connection(("1.1.1.1", 53), timeout=3).close(); results.append("net-open")
except OSError:
    results.append("net-blocked")
try:
    open({str(secret)!r}).read(); results.append("read-open")
except OSError:
    results.append("read-blocked")
try:
    open({str(outside)!r}, "w").write("x"); results.append("write-open")
except OSError:
    results.append("write-blocked")
open("inside.txt", "w").write("ok")
print(",".join(results))
"""
    try:
        runner = SandboxRunner(SandboxConfig(wall_timeout_s=20.0))
        result = runner.run(SandboxJob(engine=python, args=("-I", "-c", code), collect=("inside.txt",)))
        assert result.status is SandboxStatus.OK, result
        assert result.stdout.strip() == b"net-blocked,read-blocked,write-blocked"
        assert result.output("inside.txt") == b"ok"
        assert not outside.exists()
    finally:
        secret.unlink()
        if outside.exists():
            outside.unlink()


@darwin_only
def test_real_sandbox_exec_refuses_other_programs(tmp_path: Path) -> None:
    result = SandboxRunner(SandboxConfig()).run(SandboxJob(engine=_sh(), args=("-c", "/bin/echo spawned")))
    assert b"spawned" not in result.stdout
    assert result.status is not SandboxStatus.OK
