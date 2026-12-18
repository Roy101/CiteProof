"""SandboxRunner: runs one engine invocation (bibtex, pandoc, the citeproc-py subprocess) in a fresh
private work directory, confined by the best OS sandbox the host offers, under resource limits,
and maps the outcome to a status.

Design (ARCHITECTURE.md section 12):

* **Work directory.** Every run gets a fresh private temporary directory. The caller supplies the
  input files under fixed, validated names. Under bubblewrap the directory is mounted at
  ``/work`` (the only writable path); elsewhere the host path is replaced by ``/work`` in engine
  messages. The directory is removed afterwards.
* **Isolation mode and sandbox level** (``levels``), chosen once per runner:

  - Linux: ``bwrap`` (os-sandbox) when bubblewrap passes a self-test and ``sandbox.use_bwrap``
    is on: ``--unshare-all --die-with-parent --new-session --clearenv``, ``/usr`` and the probed
    engine directories read-only, ``/proc``, ``/dev``, an explicit ``PATH``, the root remounted
    read-only. Nothing else of the host (``/etc``, ``/home``, ``/tmp``, the network) is visible.
    Otherwise ``rlimits-only`` (limits-only).
  - macOS: ``sandbox-exec`` (os-sandbox) with a profile generated per run (``macos``): no
    network, no writes outside the run's directory, no reads of the user's files, no other
    programs. rlimits apply as well. Without a working ``sandbox-exec``: ``rlimits-only``.
  - Windows: ``job-object`` (limits-only, ``windows``): memory, CPU time and process-count
    limits, kill on close, a scrubbed environment and the private directory. If Job Objects
    cannot be created: ``timeout-only`` (none).
  - Other POSIX systems: ``rlimits-only``.

* **Untrusted jobs.** A job that names ``untrusted`` (a user-supplied ``.bst`` style, the
  citeproc-py fallback renderer) runs only at the os-sandbox level, unless the user allows
  unsandboxed styles (``--allow-unsandboxed-styles``, ``sandbox.allow_unsandboxed_styles``;
  ``sandbox.allow_unisolated`` is the older name of the same setting). Otherwise it is
  ``unavailable`` with the reason. Official styles (found by ``kpsewhich`` or in the pinned CSL
  snapshot) run at every level.
* **Limits.** ``RLIMIT_CPU``, ``RLIMIT_FSIZE`` and ``RLIMIT_AS`` through ``prlimit`` (inside
  bubblewrap) or ``setrlimit`` before ``exec`` (never ``RLIMIT_NPROC``: it counts every process
  of the user and breaks bwrap); Job Object limits on Windows. Where the OS has no file-size
  limit, oversized output is detected after the run. A wall timeout kills the whole process
  group (or job). Output of a run that hit a limit is discarded.
* **Environment.** Fixed: ``LC_ALL=C``, ``SOURCE_DATE_EPOCH=0``, ``max_print_line``,
  ``openout_any=p``, ``openin_any=p``, ``shell_escape=f``, ``BIBINPUTS=.``, ``BSTINPUTS=.``,
  ``HOME`` and ``TMPDIR`` in the work directory. Jobs may add variables but never override
  these. Nothing of the host environment is passed on (Windows: only the system variables a
  program needs to start).
* **Status.** ``ok`` (exit 0), ``error`` (an exit code the job declares as "errors reported, output
  usable", e.g. bibtex's 2), ``fatal`` (any other failure), ``timeout``, ``resource_limit`` and
  ``unavailable``.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from functools import lru_cache
from typing import IO, Final

from citeproof.adapters.clock import Clock, SystemClock
from citeproof.adapters.sandbox import host, macos, windows
from citeproof.adapters.sandbox.levels import ISOLATION_LEVELS, SandboxLevel
from citeproof.adapters.sandbox.probe import (
    SYSTEM_ROOTS,
    ToolProbe,
    is_under,
    probe_bwrap,
    probe_prlimit,
    symbolic_paths,
)
from citeproof.config.models import SandboxConfig
from citeproof.model.evidence import EngineInfo

__all__ = [
    "ALLOW_UNSANDBOXED_HINT",
    "PROTECTED_ENV",
    "WORK_DIR",
    "Isolation",
    "SandboxJob",
    "SandboxLevel",
    "SandboxLimits",
    "SandboxResult",
    "SandboxRunner",
    "SandboxStatus",
    "base_environment",
    "bwrap_self_test",
]

#: Mount point of the per-run work directory inside the sandbox (and its name in messages).
WORK_DIR = "/work"

#: How a user allows untrusted styles to run without an OS sandbox (part of refusal reasons).
ALLOW_UNSANDBOXED_HINT: Final = (
    "--allow-unsandboxed-styles (sandbox.allow_unsandboxed_styles = true) runs it with resource limits only"
)

#: Names of input and output files: flat, fixed, no hidden files, no path separators.
_FILE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")

#: Host directories that merged-/usr systems turn into symlinks into /usr.
_USR_LINKS: tuple[str, ...] = ("bin", "lib", "lib64")


def _limit_signals() -> dict[int, str]:
    """Signals that mean "a resource limit was hit", with the limit's name (POSIX only)."""
    out: dict[int, str] = {}
    for name, limit in (("SIGXCPU", "cpu"), ("SIGXFSZ", "fsize"), ("SIGKILL", "cpu")):
        # the kernel kills with SIGKILL at the hard CPU limit
        number = getattr(signal, name, None)
        if number is not None:
            out[int(number)] = limit
    return out


_LIMIT_SIGNALS: Final[Mapping[int, str]] = _limit_signals()


#: prlimit exits 127 with this message when it cannot execute the engine.
_PRLIMIT_EXEC_FAILED = 127
_PRLIMIT_EXEC_MESSAGE = b"prlimit: failed to execute"
#: sandbox-exec reports its own failures (for example a rejected profile) with this prefix.
_SANDBOX_EXEC_MESSAGE = b"sandbox-exec:"


class SandboxStatus(StrEnum):
    OK = "ok"
    ERROR = "error"
    FATAL = "fatal"
    TIMEOUT = "timeout"
    RESOURCE_LIMIT = "resource_limit"
    UNAVAILABLE = "unavailable"


class Isolation(StrEnum):
    """How an engine run is confined (recorded as ``EngineInfo.isolation``)."""

    BWRAP = "bwrap"
    SANDBOX_EXEC = "sandbox-exec"
    JOB_OBJECT = "job-object"
    RLIMITS_ONLY = "rlimits-only"
    TIMEOUT_ONLY = "timeout-only"

    @property
    def level(self) -> SandboxLevel:
        """The sandbox level of this mode (os-sandbox, limits-only or none)."""
        return ISOLATION_LEVELS[self.value]


@dataclass(frozen=True)
class SandboxLimits:
    """Resource limits of one run (defaults: ARCHITECTURE.md section 12)."""

    wall_timeout_s: float = 10.0
    cpu_s: int = 10
    fsize_bytes: int = 5 * 1024 * 1024
    address_space_bytes: int = 1024 * 1024 * 1024

    def __post_init__(self) -> None:
        if self.wall_timeout_s <= 0 or self.cpu_s < 1 or self.fsize_bytes < 1 or self.address_space_bytes < 1:
            raise ValueError("sandbox limits must be positive")

    @classmethod
    def from_config(cls, config: SandboxConfig) -> SandboxLimits:
        return cls(
            wall_timeout_s=config.wall_timeout_s,
            cpu_s=config.cpu_s,
            fsize_bytes=config.fsize_mb * 1024 * 1024,
            address_space_bytes=config.address_space_mb * 1024 * 1024,
        )


#: Variables a job can never override (security and determinism).
PROTECTED_ENV: tuple[str, ...] = (
    "BIBINPUTS",
    "BSTINPUTS",
    "HOME",
    "LANG",
    "LC_ALL",
    "PATH",
    "SOURCE_DATE_EPOCH",
    "TMPDIR",
    "max_print_line",
    "openin_any",
    "openout_any",
    "shell_escape",
)


def base_environment(path: str, home: str = WORK_DIR, max_print_line: int = 10000) -> dict[str, str]:
    """The fixed environment of every engine run (``home`` is ``/work`` inside the sandbox)."""
    return {
        "BIBINPUTS": ".",
        "BSTINPUTS": ".",
        "HOME": home,
        "LANG": "C",
        "LC_ALL": "C",
        "PATH": path,
        "SOURCE_DATE_EPOCH": "0",
        "TMPDIR": home,
        "max_print_line": str(max_print_line),
        "openin_any": "p",
        "openout_any": "p",
        "shell_escape": "f",
    }


@dataclass(frozen=True)
class SandboxJob:
    """One engine invocation.

    ``engine`` is the probe of the executable to run; ``args`` follow the executable in argv and
    must not contain user-supplied paths (use the fixed file names of ``files``). ``collect``
    names the files read back from the work directory after the run. ``error_exit_codes`` are
    non-zero exit codes that mean "errors reported, output usable" (bibtex: 2). ``untrusted``
    says what makes the job untrusted (``"a user-supplied .bst style"``); such a job runs only
    inside an OS sandbox unless unsandboxed styles are allowed.
    """

    engine: ToolProbe
    args: tuple[str, ...] = ()
    files: tuple[tuple[str, bytes], ...] = ()
    collect: tuple[str, ...] = ()
    env: tuple[tuple[str, str], ...] = ()
    stdin: bytes | None = None
    error_exit_codes: tuple[int, ...] = ()
    extra_binds: tuple[str, ...] = ()
    untrusted: str | None = None

    def __post_init__(self) -> None:
        names = [n for n, _ in self.files]
        for name in (*names, *self.collect):
            if not _FILE_NAME.fullmatch(name):
                raise ValueError(f"invalid sandbox file name {name!r}")
        if len(set(names)) != len(names):
            raise ValueError("duplicate sandbox input file name")
        for key, value in self.env:
            if not _ENV_NAME.fullmatch(key) or "\0" in value:
                raise ValueError(f"invalid environment variable {key!r}")
            if key in PROTECTED_ENV:
                raise ValueError(f"environment variable {key!r} is fixed by the sandbox")
        for arg in self.args:
            if "\0" in arg:
                raise ValueError("argument contains a NUL byte")
        for path in self.extra_binds:
            if not os.path.isabs(path):
                raise ValueError("extra binds must be absolute paths")
        if any(code == 0 for code in self.error_exit_codes):
            raise ValueError("exit code 0 is always 'ok'")
        if self.untrusted is not None and not self.untrusted.strip():
            raise ValueError("an untrusted job says what is untrusted")


@dataclass(frozen=True)
class SandboxResult:
    """Outcome of one run. ``stdout``/``stderr``/``outputs`` are raw bytes; the caller parses them.

    For ``timeout`` and ``resource_limit`` the outputs and stdout are discarded (empty).
    ``elapsed_s`` is host timing and must never reach a hashed field.
    """

    status: SandboxStatus
    engine: ToolProbe
    reason: str | None = None
    isolation: Isolation | None = None
    exit_code: int | None = None
    signal: int | None = None
    limit: str | None = None
    stdout: bytes = b""
    stderr: bytes = b""
    outputs: tuple[tuple[str, bytes], ...] = ()
    bound_paths: tuple[str, ...] = ()
    elapsed_s: float | None = field(default=None, compare=False)

    def output(self, name: str) -> bytes | None:
        return dict(self.outputs).get(name)

    @property
    def level(self) -> SandboxLevel | None:
        """The sandbox level of the run (None when nothing ran)."""
        return self.isolation.level if self.isolation is not None else None

    def engine_info(self, extra_detail: Mapping[str, str] | None = None) -> EngineInfo | None:
        """EngineInfo with isolation mode, sandbox level and bound paths; None if the engine is missing."""
        if not self.engine.available:
            return None
        detail: dict[str, str] = {}
        if self.bound_paths:
            detail["bound_paths"] = symbolic_paths(self.bound_paths)
        if extra_detail:
            detail.update(extra_detail)
        return self.engine.engine_info(self.isolation.value if self.isolation else None, detail)


# -- bwrap command construction ----------------------------------------------------------------


def _usr_link_args() -> list[str]:
    """``--symlink usr/X /X`` for merged-/usr hosts, ``--ro-bind /X /X`` where /X is a real dir."""
    args: list[str] = []
    for name in _USR_LINKS:
        host_dir = f"/{name}"
        if os.path.islink(host_dir):
            args += ["--symlink", os.readlink(host_dir), host_dir]
        elif os.path.isdir(host_dir):
            args += ["--ro-bind", host_dir, host_dir]
    return args


def _bind_pairs(engine: ToolProbe, extra: Sequence[str]) -> list[tuple[str, str]]:
    """``(source, destination)`` read-only binds needed by the engine, outside ``/usr``, collapsed."""
    wanted: dict[str, str] = {}
    candidates = list(engine.bind_paths) + list(extra)
    if engine.executable:
        candidates.append(os.path.dirname(engine.executable))
    if engine.resolved:
        candidates.append(os.path.dirname(engine.resolved))
    for dest in candidates:
        dest = os.path.normpath(dest)
        src = os.path.realpath(dest)
        if not os.path.exists(src):
            continue
        if any(is_under(dest, r) and is_under(src, r) for r in SYSTEM_ROOTS):
            continue
        wanted.setdefault(dest, src)
    pairs: list[tuple[str, str]] = []
    for dest in sorted(wanted):
        if any(is_under(dest, d) and is_under(wanted[dest], s) for s, d in pairs):
            continue
        pairs.append((wanted[dest], dest))
    return pairs


def _symlink_hops(path: str, max_hops: int = 40) -> list[tuple[str, str]]:
    """Every ``(link, target)`` passed while resolving ``path`` component by component."""
    hops: list[tuple[str, str]] = []
    current = os.path.normpath(os.path.abspath(path))
    for _ in range(max_hops):
        parts = current.split("/")
        for i in range(2, len(parts) + 1):
            prefix = "/".join(parts[:i])
            if os.path.islink(prefix):
                target = os.readlink(prefix)
                hops.append((prefix, target))
                base = target if os.path.isabs(target) else os.path.join(os.path.dirname(prefix), target)
                current = os.path.normpath(os.path.join(base, *parts[i:]))
                break
        else:
            break
    return hops


def _link_args(executable: str, pairs: Sequence[tuple[str, str]]) -> list[str]:
    """``--symlink`` arguments recreating symlinks on the way to the executable that no bind covers."""
    args: list[str] = []
    seen: set[str] = set()
    for link, target in _symlink_hops(executable):
        if link in seen or any(is_under(link, r) for r in SYSTEM_ROOTS):
            continue
        if any(is_under(link, dest) for _src, dest in pairs):
            continue
        seen.add(link)
        args += ["--symlink", target, link]
    return args


def _base_bwrap_args(bwrap: str) -> list[str]:
    return [
        bwrap,
        "--unshare-all",
        "--die-with-parent",
        "--new-session",
        "--clearenv",
        "--ro-bind",
        "/usr",
        "/usr",
        *_usr_link_args(),
        "--proc",
        "/proc",
        "--dev",
        "/dev",
    ]


@lru_cache(maxsize=8)
def _self_test_cached(bwrap: str, sha256: str | None) -> str | None:
    true_bin = shutil.which("true", path="/usr/bin:/bin") or "/usr/bin/true"
    argv = [*_base_bwrap_args(bwrap), "--", true_bin]
    try:
        proc = subprocess.run(  # noqa: S603  (fixed argv)
            argv, capture_output=True, stdin=subprocess.DEVNULL, timeout=10.0, env={}, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return "bubblewrap could not be started"
    if proc.returncode != 0:
        return "bubblewrap cannot create namespaces (unprivileged user namespaces may be disabled)"
    return None


def bwrap_self_test(bwrap: ToolProbe) -> str | None:
    """Run ``true`` in an empty sandbox; None when it works, else the reason (cached per binary)."""
    if not bwrap.available or bwrap.executable is None:
        return bwrap.reason or "bubblewrap not installed"
    return _self_test_cached(bwrap.executable, bwrap.executable_sha256)


# -- helpers --------------------------------------------------------------------------------------


def _read_regular(path: str, limit: int) -> bytes | None:
    """Read at most ``limit`` bytes of a regular file without following symlinks."""
    flags = (
        os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0)
    )
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        chunks: list[bytes] = []
        remaining = limit
        while remaining > 0:
            chunk = os.read(fd, min(remaining, 1 << 20))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def _size(path: str) -> int:
    try:
        st = os.lstat(path)
    except OSError:
        return 0
    return st.st_size if stat.S_ISREG(st.st_mode) else 0


def _force_rmtree(path: str) -> None:
    """Remove a work tree even if the engine removed permissions inside it."""

    def _onexc(func: Callable[..., object], target: str, exc: BaseException) -> None:
        parent = os.path.dirname(target)
        with contextlib.suppress(OSError):
            os.chmod(parent, stat.S_IRWXU)
            if os.path.isdir(target) and not os.path.islink(target):
                os.chmod(target, stat.S_IRWXU)
        with contextlib.suppress(OSError):
            func(target)

    for root, dirs, _files in os.walk(path):
        for name in dirs:
            with contextlib.suppress(OSError):
                full = os.path.join(root, name)
                if not os.path.islink(full):
                    os.chmod(full, stat.S_IRWXU)
    shutil.rmtree(path, onexc=_onexc)
    if os.path.exists(path):  # pragma: no cover - last resort
        shutil.rmtree(path, ignore_errors=True)


def _parse_json_status(raw: bytes) -> tuple[bool, int | None]:
    """(child started, exit code) from bwrap's ``--json-status-fd`` stream."""
    started = False
    code: int | None = None
    for line in raw.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            if "child-pid" in obj:
                started = True
            value = obj.get("exit-code")
            if isinstance(value, int) and not isinstance(value, bool):
                code = value
    return started, code


def _preexec_limits(limits: SandboxLimits, *, address_space_required: bool = True) -> Callable[[], None]:
    """rlimits through ``resource`` before ``exec`` (when the prlimit binary is not used).

    macOS does not enforce ``RLIMIT_AS`` and may refuse to set it; there it is applied where
    possible (``address_space_required=False``). CPU and file-size limits are always set.
    """

    def apply() -> None:
        import resource

        resource.setrlimit(resource.RLIMIT_CPU, (limits.cpu_s, limits.cpu_s + 1))
        resource.setrlimit(resource.RLIMIT_FSIZE, (limits.fsize_bytes, limits.fsize_bytes))
        try:
            resource.setrlimit(resource.RLIMIT_AS, (limits.address_space_bytes, limits.address_space_bytes))
        except (ValueError, OSError):
            if address_space_required:
                raise

    return apply


#: stdin, stdout and stderr of one run.
_Streams = tuple[IO[bytes], IO[bytes], IO[bytes]]


@dataclass(frozen=True)
class _Exit:
    """How a launched process ended (before status mapping)."""

    returncode: int | None
    timed_out: bool = False
    limit: str | None = None
    json_status: bytes = b""


# -- the runner -----------------------------------------------------------------------------------


class SandboxRunner:
    """Runs :class:`SandboxJob`\\ s in the best sandbox the host offers (see the module docstring).

    ``bwrap``, ``prlimit`` and ``sandbox_exec`` are tool probes and ``win32`` the Windows API;
    pass unavailable probes to simulate a host without them. ``os_name`` selects the platform
    code path (default: :func:`citeproof.adapters.sandbox.host.host_os`). ``temp_root`` is where
    the per-run work directories are created.
    """

    def __init__(
        self,
        config: SandboxConfig | None = None,
        *,
        bwrap: ToolProbe | None = None,
        prlimit: ToolProbe | None = None,
        sandbox_exec: ToolProbe | None = None,
        win32: windows.Win32Api | None = None,
        os_name: str | None = None,
        temp_root: str | None = None,
        clock: Clock | None = None,
    ) -> None:
        self.config = config or SandboxConfig()
        self.limits = SandboxLimits.from_config(self.config)
        self.os_name = os_name if os_name is not None else host.host_os()
        linux = self.os_name == host.LINUX
        if bwrap is not None:
            self.bwrap = bwrap
        elif linux:
            self.bwrap = probe_bwrap()
        else:
            self.bwrap = ToolProbe.unavailable("bwrap", "bubblewrap exists on Linux only")
        if prlimit is not None:
            self.prlimit = prlimit
        elif linux:
            self.prlimit = probe_prlimit()
        else:
            self.prlimit = ToolProbe.unavailable("prlimit", "prlimit exists on Linux only")
        self._sandbox_exec = sandbox_exec
        self._win32 = win32
        self.temp_root = temp_root
        self.clock: Clock = clock or SystemClock()
        self._isolation: tuple[Isolation, str | None] | None = None

    # availability -------------------------------------------------------------------------------

    @property
    def allows_unsandboxed(self) -> bool:
        """True when untrusted styles may run without an OS sandbox (user opt-in)."""
        return bool(self.config.allow_unisolated)

    @property
    def sandbox_exec(self) -> ToolProbe:
        if self._sandbox_exec is None:
            self._sandbox_exec = macos.probe_sandbox_exec()
        return self._sandbox_exec

    def _linux_isolation(self) -> tuple[Isolation, str | None]:
        if not self.config.use_bwrap:
            reason: str | None = "bubblewrap disabled by configuration (sandbox.use_bwrap = false)"
        else:
            reason = bwrap_self_test(self.bwrap)
        return (Isolation.BWRAP, None) if reason is None else (Isolation.RLIMITS_ONLY, reason)

    def _darwin_isolation(self) -> tuple[Isolation, str | None]:
        reason = macos.sandbox_exec_self_test(self.sandbox_exec)
        return (Isolation.SANDBOX_EXEC, None) if reason is None else (Isolation.RLIMITS_ONLY, reason)

    def _windows_isolation(self) -> tuple[Isolation, str | None]:
        if self._win32 is None:
            api, why = windows.job_objects_available()
            if api is None:
                return Isolation.TIMEOUT_ONLY, f"Windows offers no OS sandbox for engines, and {why}"
            self._win32 = api
        return Isolation.JOB_OBJECT, "Windows offers no OS sandbox for engines"

    def isolation(self) -> tuple[Isolation, str | None]:
        """(isolation mode, why no OS sandbox is used). The reason is None at the os-sandbox level."""
        if self._isolation is None:
            if self.os_name == host.LINUX:
                self._isolation = self._linux_isolation()
            elif self.os_name == host.DARWIN:
                self._isolation = self._darwin_isolation()
            elif self.os_name == host.WINDOWS:
                self._isolation = self._windows_isolation()
            else:
                self._isolation = (Isolation.RLIMITS_ONLY, "no OS sandbox on this platform")
        return self._isolation

    def level(self) -> SandboxLevel:
        """The sandbox level engine runs get on this host."""
        return self.isolation()[0].level

    def available(self) -> bool:
        """Whether trusted jobs (official styles) can run: always, at some sandbox level."""
        return True

    def refusal(self, untrusted: str | None) -> str | None:
        """Why a job with ``untrusted`` content may not run here; None when it may."""
        if untrusted is None:
            return None
        mode, why = self.isolation()
        if mode.level is SandboxLevel.OS_SANDBOX or self.allows_unsandboxed:
            return None
        return (
            f"{untrusted} runs only inside an OS sandbox, and none is available ({why}); "
            f"{ALLOW_UNSANDBOXED_HINT}"
        )

    def isolation_for(self, untrusted: str | None = None) -> tuple[Isolation | None, str | None]:
        """:meth:`isolation` for a job with ``untrusted`` content: mode None when it is refused."""
        refused = self.refusal(untrusted)
        if refused is not None:
            return None, refused
        return self.isolation()

    # running ------------------------------------------------------------------------------------

    def run(self, job: SandboxJob) -> SandboxResult:
        if not job.engine.available or job.engine.executable is None:
            missing = job.engine.reason or f"{job.engine.name} not found"
            return SandboxResult(SandboxStatus.UNAVAILABLE, job.engine, reason=missing)
        refused = self.refusal(job.untrusted)
        if refused is not None:
            return SandboxResult(SandboxStatus.UNAVAILABLE, job.engine, reason=refused)
        mode, _reason = self.isolation()
        tmp = tempfile.mkdtemp(prefix="citeproof-sandbox-", dir=self.temp_root)
        try:
            work = os.path.join(tmp, "work")
            capture = os.path.join(tmp, "capture")
            os.mkdir(work, 0o700)
            os.mkdir(capture, 0o700)
            for name, data in job.files:
                with open(os.path.join(work, name), "xb") as fh:
                    fh.write(data)
            return self._execute(job, mode, tmp, work, capture)
        finally:
            _force_rmtree(tmp)

    def _limit_prefix(self) -> list[str]:
        lim = self.limits
        if self.os_name != host.LINUX or not self.prlimit.available or self.prlimit.executable is None:
            return []
        return [
            self.prlimit.executable,
            f"--cpu={lim.cpu_s}:{lim.cpu_s + 1}",
            f"--fsize={lim.fsize_bytes}",
            f"--as={lim.address_space_bytes}",
            "--",
        ]

    def _posix_path(self, exe_dir: str) -> str:
        return ":".join(dict.fromkeys([exe_dir, "/usr/bin", "/bin"]))

    def _execute(self, job: SandboxJob, mode: Isolation, tmp: str, work: str, capture: str) -> SandboxResult:
        engine = job.engine
        assert engine.executable is not None
        stdin_path = os.path.join(capture, "stdin")
        with open(stdin_path, "wb") as fh:
            fh.write(job.stdin or b"")
        bound: tuple[str, ...] = ()
        start = self.clock.monotonic()
        with (
            open(stdin_path, "rb") as fin,
            open(os.path.join(capture, "stdout"), "wb") as fout,
            open(os.path.join(capture, "stderr"), "wb") as ferr,
        ):
            streams = (fin, fout, ferr)
            try:
                if mode is Isolation.BWRAP:
                    pairs = _bind_pairs(engine, self._extra_binds(job))
                    bound = tuple(dest for _src, dest in pairs)
                    ended = self._run_bwrap(job, pairs, work, streams)
                elif mode is Isolation.JOB_OBJECT:
                    ended = self._run_job_object(job, work, streams)
                elif mode is Isolation.TIMEOUT_ONLY:
                    ended = self._run_timeout_only(job, work, streams)
                else:
                    ended = self._run_posix(job, mode, tmp, work, streams)
            except windows.Win32Error:
                reason = f"{engine.name} could not be placed in a Windows Job Object"
                return SandboxResult(SandboxStatus.FATAL, engine, reason=reason, isolation=mode)
            except OSError:
                if mode is Isolation.BWRAP:
                    status, reason = SandboxStatus.UNAVAILABLE, "bubblewrap could not be started"
                elif mode is Isolation.SANDBOX_EXEC:
                    status, reason = SandboxStatus.UNAVAILABLE, "sandbox-exec could not be started"
                else:
                    status, reason = SandboxStatus.FATAL, f"{engine.name} could not be started"
                return SandboxResult(status, engine, reason=reason, isolation=mode, bound_paths=bound)
        elapsed = self.clock.monotonic() - start
        return self._result(job, mode, ended, elapsed, work, capture, bound)

    def _extra_binds(self, job: SandboxJob) -> tuple[str, ...]:
        prefix = self._limit_prefix()
        if prefix and not is_under(os.path.realpath(self.prlimit.executable or ""), "/usr"):
            return (*job.extra_binds, os.path.dirname(prefix[0]))
        return job.extra_binds

    def _wait(self, proc: subprocess.Popen[bytes], *, group: bool) -> bool:
        """Wait up to the wall timeout; on timeout kill the process group (or the process)."""
        try:
            proc.wait(timeout=self.limits.wall_timeout_s)
        except subprocess.TimeoutExpired:
            killpg = getattr(os, "killpg", None)
            if group and killpg is not None:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    killpg(proc.pid, getattr(signal, "SIGKILL", signal.SIGTERM))
            else:
                with contextlib.suppress(OSError):
                    proc.kill()
            proc.wait()
            return True
        return False

    def _run_bwrap(
        self,
        job: SandboxJob,
        pairs: Sequence[tuple[str, str]],
        work: str,
        streams: _Streams,
    ) -> _Exit:
        engine = job.engine
        assert engine.executable is not None and self.bwrap.executable is not None
        env = base_environment(
            self._posix_path(os.path.dirname(engine.executable)), WORK_DIR, self.config.max_print_line
        )
        env.update(dict(job.env))
        status_r, status_w = os.pipe()
        try:
            argv = _base_bwrap_args(self.bwrap.executable)
            for src, dest in pairs:
                argv += ["--ro-bind", src, dest]
            argv += _link_args(engine.executable, pairs)
            argv += ["--bind", work, WORK_DIR, "--remount-ro", "/", "--chdir", WORK_DIR]
            for key in sorted(env):
                argv += ["--setenv", key, env[key]]
            command = [*self._limit_prefix(), engine.executable, *job.args]
            argv += ["--json-status-fd", str(status_w), "--", *command]
            try:
                proc = subprocess.Popen(  # noqa: S603  (argv built from probed executables)
                    argv,
                    stdin=streams[0],
                    stdout=streams[1],
                    stderr=streams[2],
                    cwd=work,
                    env={},
                    start_new_session=True,
                    pass_fds=(status_w,),
                )
            finally:
                os.close(status_w)
            timed_out = self._wait(proc, group=True)
            raw = b""
            os.set_blocking(status_r, False)
            with contextlib.suppress(BlockingIOError, OSError):
                while chunk := os.read(status_r, 65536):
                    raw += chunk
            return _Exit(proc.returncode, timed_out=timed_out, json_status=raw)
        finally:
            os.close(status_r)

    def _run_posix(self, job: SandboxJob, mode: Isolation, tmp: str, work: str, streams: _Streams) -> _Exit:
        """rlimits-only (Linux, macOS fallback, other POSIX) and sandbox-exec (macOS)."""
        engine = job.engine
        assert engine.executable is not None
        env = base_environment(
            self._posix_path(os.path.dirname(engine.executable)), work, self.config.max_print_line
        )
        env.update(dict(job.env))
        prefix = self._limit_prefix()
        command = [*prefix, engine.executable, *job.args]
        # Whether the kernel accepts RLIMIT_AS is a property of the machine the engine runs on,
        # not of the platform code path selected through ``os_name`` (macOS refuses it).
        kernel_has_as = host.host_os() != host.DARWIN
        if mode is Isolation.SANDBOX_EXEC:
            assert self.sandbox_exec.executable is not None
            executables = [p for p in (engine.executable, engine.resolved) if p]
            executables += macos.framework_interpreters(executables)
            readable = [*engine.bind_paths, *job.extra_binds]
            readable += [os.path.dirname(p) for p in executables]
            profile = macos.sandbox_profile(
                writable_root=tmp,
                executables=executables,
                readable=readable,
                private_roots=macos.default_private_roots(),
            )
            argv = macos.sandbox_exec_argv(self.sandbox_exec.executable, profile, command)
        else:
            argv = command
        proc = subprocess.Popen(  # noqa: S603  (argv built from probed executables)
            argv,
            stdin=streams[0],
            stdout=streams[1],
            stderr=streams[2],
            cwd=work,
            env=env,
            start_new_session=True,
            preexec_fn=None if prefix else _preexec_limits(self.limits, address_space_required=kernel_has_as),
        )
        timed_out = self._wait(proc, group=True)
        return _Exit(proc.returncode, timed_out=timed_out)

    def _windows_env(self, job: SandboxJob, work: str) -> dict[str, str]:
        engine = job.engine
        assert engine.executable is not None
        base = base_environment("", work, self.config.max_print_line)
        base.update(dict(job.env))
        return windows.windows_environment(base, os.path.dirname(engine.executable), work)

    def _run_job_object(self, job: SandboxJob, work: str, streams: _Streams) -> _Exit:
        engine = job.engine
        assert engine.executable is not None and self._win32 is not None
        outcome = windows.run_in_job(
            [engine.executable, *job.args],
            env=self._windows_env(job, work),
            cwd=work,
            stdin=streams[0],
            stdout=streams[1],
            stderr=streams[2],
            limits=windows.JobLimits(cpu_s=self.limits.cpu_s, memory_bytes=self.limits.address_space_bytes),
            wall_timeout_s=self.limits.wall_timeout_s,
            api=self._win32,
        )
        return _Exit(outcome.returncode, timed_out=outcome.timed_out, limit=outcome.limit)

    def _run_timeout_only(self, job: SandboxJob, work: str, streams: _Streams) -> _Exit:
        """Windows without Job Objects: scrubbed environment, private directory and wall timeout."""
        engine = job.engine
        assert engine.executable is not None
        proc = subprocess.Popen(  # noqa: S603  (argv built from probed executables)
            [engine.executable, *job.args],
            stdin=streams[0],
            stdout=streams[1],
            stderr=streams[2],
            cwd=work,
            env=self._windows_env(job, work),
            creationflags=windows.CREATE_NEW_PROCESS_GROUP | windows.CREATE_NO_WINDOW,
        )
        timed_out = self._wait(proc, group=False)
        return _Exit(proc.returncode, timed_out=timed_out)

    # status mapping -----------------------------------------------------------------------------

    def _oversized(self, job: SandboxJob, work: str, capture: str) -> bool:
        """Output above the file-size limit (modes without an OS file-size limit)."""
        cap = self.limits.fsize_bytes
        paths = [os.path.join(capture, "stdout"), os.path.join(capture, "stderr")]
        paths += [os.path.join(work, name) for name in job.collect]
        return any(_size(p) > cap for p in paths)

    def _result(
        self,
        job: SandboxJob,
        mode: Isolation,
        ended: _Exit,
        elapsed: float,
        work: str,
        capture: str,
        bound: tuple[str, ...],
    ) -> SandboxResult:
        engine = job.engine
        cap = self.limits.fsize_bytes
        stdout = _read_regular(os.path.join(capture, "stdout"), cap) or b""
        stderr = _read_regular(os.path.join(capture, "stderr"), cap) or b""
        if mode is not Isolation.BWRAP:
            for host_path in dict.fromkeys([work, os.path.realpath(work)]):
                stdout = stdout.replace(host_path.encode(), WORK_DIR.encode())
                stderr = stderr.replace(host_path.encode(), WORK_DIR.encode())

        def done(
            status: SandboxStatus,
            reason: str | None,
            *,
            code: int | None = None,
            sig: int | None = None,
            limit: str | None = None,
            keep_output: bool = False,
        ) -> SandboxResult:
            outputs: list[tuple[str, bytes]] = []
            if keep_output:
                for name in sorted(set(job.collect)):
                    data = _read_regular(os.path.join(work, name), cap + 1)
                    if data is not None:
                        outputs.append((name, data))
            return SandboxResult(
                status,
                engine,
                reason=reason,
                isolation=mode,
                exit_code=code,
                signal=sig,
                limit=limit,
                stdout=stdout if keep_output else b"",
                stderr=stderr,
                outputs=tuple(outputs),
                bound_paths=bound,
                elapsed_s=elapsed,
            )

        def limit_hit(limit: str, code: int | None, sig: int | None = None) -> SandboxResult:
            return done(
                SandboxStatus.RESOURCE_LIMIT,
                f"{engine.name} hit the {limit} resource limit",
                code=code,
                sig=sig,
                limit=limit,
            )

        if ended.timed_out:
            seconds = f"{self.limits.wall_timeout_s:g}"
            return done(SandboxStatus.TIMEOUT, f"{engine.name} exceeded the wall timeout of {seconds} s")

        returncode = ended.returncode if ended.returncode is not None else 1
        posix = mode not in (Isolation.JOB_OBJECT, Isolation.TIMEOUT_ONLY)
        sig: int | None = None
        code: int | None
        if mode is Isolation.BWRAP:
            started, code = _parse_json_status(ended.json_status)
            if not started:
                return done(SandboxStatus.UNAVAILABLE, "bubblewrap could not set up the sandbox")
            if code is None:
                return done(SandboxStatus.FATAL, f"{engine.name} could not be started inside the sandbox")
        elif posix:
            code = 128 - returncode if returncode < 0 else returncode
        else:
            code = returncode
        if ended.limit is not None:
            return limit_hit(ended.limit, code)
        if code == _PRLIMIT_EXEC_FAILED and stderr.startswith(_PRLIMIT_EXEC_MESSAGE):
            where = " inside the sandbox" if mode is Isolation.BWRAP else ""
            return done(SandboxStatus.FATAL, f"{engine.name} could not be started{where}", code=code)
        if mode is Isolation.SANDBOX_EXEC and code != 0 and stderr.startswith(_SANDBOX_EXEC_MESSAGE):
            return done(
                SandboxStatus.FATAL, f"{engine.name} could not be started inside the sandbox", code=code
            )
        # 128+n is how bwrap (and shells, and prlimit's exec'd child) report death by signal n.
        if posix and code > 128:
            sig = code - 128

        if sig is not None and sig in _LIMIT_SIGNALS:
            return limit_hit(_LIMIT_SIGNALS[sig], code, sig)
        if not posix and self._oversized(job, work, capture):
            return limit_hit("fsize", code)
        if code == 0:
            return done(SandboxStatus.OK, None, code=code, keep_output=True)
        if sig is not None:
            reason = f"{engine.name} was terminated by signal {sig}"
            return done(SandboxStatus.FATAL, reason, code=code, sig=sig, keep_output=True)
        status = SandboxStatus.ERROR if code in job.error_exit_codes else SandboxStatus.FATAL
        return done(status, f"{engine.name} exited with status {code}", code=code, keep_output=True)
