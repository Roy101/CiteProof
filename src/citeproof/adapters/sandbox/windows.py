"""Windows engine limits: a Job Object per run, a scrubbed environment and a private temp directory.

Windows has no OS sandbox that CiteProof can apply to an arbitrary program without
administrator rights, so the sandbox level there is ``limits-only``. Each engine run is
started suspended, assigned to a fresh Job Object and only then resumed, so the limits apply
from its first instruction:

* ``JOB_OBJECT_LIMIT_PROCESS_MEMORY``: committed memory per process (``address_space_mb``).
* ``JOB_OBJECT_LIMIT_JOB_TIME``: user-mode CPU time of the whole job (``cpu_s``).
* ``JOB_OBJECT_LIMIT_ACTIVE_PROCESS``: a few active processes (:data:`ENGINE_ACTIVE_PROCESSES`),
  enough for a launcher and the program it starts, never a crowd of helpers.
* ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` and ``JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION``:
  closing the job kills whatever is left, and a crash never waits for a debugger dialog.

The wall timeout terminates the job. A failed run hit a limit when the job's completion port
received a limit message (``JOB_OBJECT_MSG_END_OF_JOB_TIME``,
``JOB_OBJECT_MSG_PROCESS_MEMORY_LIMIT``, ...), when its CPU time reached the limit, when it
ended with the exit code Windows uses for an exceeded job time (``ERROR_NOT_ENOUGH_QUOTA``) or
for failed commits (``STATUS_NO_MEMORY``, ``STATUS_COMMITMENT_LIMIT``), or when its peak commit
reached 90 % of the limit.

All Win32 calls go through :class:`Win32Api`; :class:`CtypesWin32` implements it with
``ctypes`` (``kernel32`` and ``ntdll``). Tests substitute either the DLL objects or the whole
API, so the logic is checked on every platform.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import IO, Any, Final, Protocol

from citeproof.adapters.sandbox import host

__all__ = [
    "CREATE_NEW_PROCESS_GROUP",
    "CREATE_NO_WINDOW",
    "CREATE_SUSPENDED",
    "ENGINE_ACTIVE_PROCESSES",
    "ERROR_NOT_ENOUGH_QUOTA",
    "JOB_OBJECT_LIMIT_ACTIVE_PROCESS",
    "JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION",
    "JOB_OBJECT_LIMIT_JOB_TIME",
    "JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE",
    "JOB_OBJECT_LIMIT_PROCESS_MEMORY",
    "LIMIT_MESSAGES",
    "MEMORY_EXIT_CODES",
    "CtypesWin32",
    "JobAccounting",
    "JobLimits",
    "JobOutcome",
    "JobsUnavailable",
    "Win32Api",
    "Win32Error",
    "extended_limit_information",
    "job_objects_available",
    "run_in_job",
    "windows_environment",
]

# -- Win32 constants -------------------------------------------------------------------------------

JOB_OBJECT_LIMIT_JOB_TIME: Final = 0x00000004
JOB_OBJECT_LIMIT_ACTIVE_PROCESS: Final = 0x00000008
JOB_OBJECT_LIMIT_PROCESS_MEMORY: Final = 0x00000100
JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION: Final = 0x00000400
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: Final = 0x00002000

JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION: Final = 1
JOB_OBJECT_BASIC_UI_RESTRICTIONS: Final = 4
JOB_OBJECT_ASSOCIATE_COMPLETION_PORT_INFORMATION: Final = 7
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION: Final = 9

#: User-interface restrictions of the job: no clipboard, no handles to other processes' windows,
#: no global atoms, no system parameter, desktop or display changes and no log-off/shut-down.
JOB_OBJECT_UILIMIT_HANDLES: Final = 0x00000001
JOB_OBJECT_UILIMIT_READCLIPBOARD: Final = 0x00000002
JOB_OBJECT_UILIMIT_WRITECLIPBOARD: Final = 0x00000004
JOB_OBJECT_UILIMIT_SYSTEMPARAMETERS: Final = 0x00000008
JOB_OBJECT_UILIMIT_DISPLAYSETTINGS: Final = 0x00000010
JOB_OBJECT_UILIMIT_GLOBALATOMS: Final = 0x00000020
JOB_OBJECT_UILIMIT_DESKTOP: Final = 0x00000040
JOB_OBJECT_UILIMIT_EXITWINDOWS: Final = 0x00000080
UI_RESTRICTIONS: Final = (
    JOB_OBJECT_UILIMIT_HANDLES
    | JOB_OBJECT_UILIMIT_READCLIPBOARD
    | JOB_OBJECT_UILIMIT_WRITECLIPBOARD
    | JOB_OBJECT_UILIMIT_SYSTEMPARAMETERS
    | JOB_OBJECT_UILIMIT_DISPLAYSETTINGS
    | JOB_OBJECT_UILIMIT_GLOBALATOMS
    | JOB_OBJECT_UILIMIT_DESKTOP
    | JOB_OBJECT_UILIMIT_EXITWINDOWS
)

#: Completion-port messages of a job that mean "a limit was hit", with the limit's name.
JOB_OBJECT_MSG_END_OF_JOB_TIME: Final = 1
JOB_OBJECT_MSG_END_OF_PROCESS_TIME: Final = 2
JOB_OBJECT_MSG_ACTIVE_PROCESS_LIMIT: Final = 3
JOB_OBJECT_MSG_PROCESS_MEMORY_LIMIT: Final = 9
JOB_OBJECT_MSG_JOB_MEMORY_LIMIT: Final = 10
LIMIT_MESSAGES: Final[Mapping[int, str]] = {
    JOB_OBJECT_MSG_END_OF_JOB_TIME: "cpu",
    JOB_OBJECT_MSG_END_OF_PROCESS_TIME: "cpu",
    JOB_OBJECT_MSG_PROCESS_MEMORY_LIMIT: "memory",
    JOB_OBJECT_MSG_JOB_MEMORY_LIMIT: "memory",
    JOB_OBJECT_MSG_ACTIVE_PROCESS_LIMIT: "processes",
}

_INVALID_HANDLE_VALUE: Final = -1

CREATE_SUSPENDED: Final = 0x00000004
CREATE_NEW_PROCESS_GROUP: Final = 0x00000200
CREATE_NO_WINDOW: Final = 0x08000000

#: Exit code of the processes of a job whose CPU time limit was exceeded.
ERROR_NOT_ENOUGH_QUOTA: Final = 1816
#: Exit codes of a process that could not commit memory.
MEMORY_EXIT_CODES: Final[frozenset[int]] = frozenset({0xC0000017, 0xC000012D})
#: Exit code given to the job's processes when the wall timeout terminates them.
_TERMINATED_EXIT_CODE: Final = 1
#: A failed run whose peak commit reached this share of the limit hit the memory limit.
_MEMORY_NEAR_LIMIT: Final = 0.9

_HUNDRED_NS_PER_SECOND: Final = 10_000_000

#: Active processes allowed in the job of one engine run. Many Windows programs are launchers
#: that start the real program as a child and wait for it: the ``python.exe`` of a virtual
#: environment (which runs the citeproc-py worker) starts the base interpreter, and package
#: manager shims and self-extracting executables do the same. With a limit of one such an
#: engine fails before it does anything ("Not enough quota is available"). A small limit keeps
#: the point of the setting: the engine cannot start a crowd of processes, and every process
#: stays in the job, under its CPU and memory limits, and dies when the job is closed.
ENGINE_ACTIVE_PROCESSES: Final = 4


# -- structures ----------------------------------------------------------------------------------


class _BasicLimitInformation(ctypes.Structure):
    _fields_ = (
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    )


class _IoCounters(ctypes.Structure):
    _fields_ = (
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    )


class _BasicUiRestrictions(ctypes.Structure):
    _fields_ = (("UIRestrictionsClass", ctypes.c_uint32),)


class _ExtendedLimitInformation(ctypes.Structure):
    _fields_ = (
        ("BasicLimitInformation", _BasicLimitInformation),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    )


class _AssociateCompletionPort(ctypes.Structure):
    _fields_ = (("CompletionKey", ctypes.c_void_p), ("CompletionPort", ctypes.c_void_p))


class _BasicAccountingInformation(ctypes.Structure):
    _fields_ = (
        ("TotalUserTime", ctypes.c_int64),
        ("TotalKernelTime", ctypes.c_int64),
        ("ThisPeriodTotalUserTime", ctypes.c_int64),
        ("ThisPeriodTotalKernelTime", ctypes.c_int64),
        ("TotalPageFaultCount", ctypes.c_uint32),
        ("TotalProcesses", ctypes.c_uint32),
        ("ActiveProcesses", ctypes.c_uint32),
        ("TotalTerminatedProcesses", ctypes.c_uint32),
    )


# -- values ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class JobLimits:
    """The limits of one job: CPU seconds, committed bytes per process, active processes."""

    cpu_s: int
    memory_bytes: int
    active_processes: int = ENGINE_ACTIVE_PROCESSES

    def __post_init__(self) -> None:
        if self.cpu_s < 1 or self.memory_bytes < 1 or self.active_processes < 1:
            raise ValueError("job limits must be positive")

    @property
    def limit_flags(self) -> int:
        return (
            JOB_OBJECT_LIMIT_JOB_TIME
            | JOB_OBJECT_LIMIT_ACTIVE_PROCESS
            | JOB_OBJECT_LIMIT_PROCESS_MEMORY
            | JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION
            | JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        )


def extended_limit_information(limits: JobLimits) -> _ExtendedLimitInformation:
    """The ``JOBOBJECT_EXTENDED_LIMIT_INFORMATION`` of ``limits``."""
    info = _ExtendedLimitInformation()
    basic = info.BasicLimitInformation
    basic.LimitFlags = limits.limit_flags
    basic.PerJobUserTimeLimit = limits.cpu_s * _HUNDRED_NS_PER_SECOND
    basic.ActiveProcessLimit = limits.active_processes
    info.ProcessMemoryLimit = limits.memory_bytes
    return info


@dataclass(frozen=True)
class JobAccounting:
    """What the job used: CPU time (user + kernel, seconds) and the peak commit of one process."""

    cpu_s: float
    peak_process_memory: int


@dataclass(frozen=True)
class JobOutcome:
    """The end of one run in a job. ``limit`` is ``"cpu"`` or ``"memory"`` when one was hit."""

    returncode: int | None
    timed_out: bool = False
    limit: str | None = None


class Win32Error(OSError):
    """A Win32 call failed (the message names the call; never the engine's output)."""


class JobsUnavailable(RuntimeError):
    """Job Objects cannot be used here (not Windows, or the API could not be loaded)."""


# -- the API -----------------------------------------------------------------------------------


class Win32Api(Protocol):
    """The Win32 calls the runner needs (handles are plain integers)."""

    def create_job(self) -> int: ...

    def set_limits(self, job: int, limits: JobLimits) -> None: ...

    def assign(self, job: int, process: int) -> None: ...

    def resume(self, process: int) -> None: ...

    def terminate(self, job: int, exit_code: int) -> None: ...

    def accounting(self, job: int) -> JobAccounting: ...

    def messages(self, job: int) -> tuple[int, ...]: ...

    def close(self, handle: int) -> None: ...


def _load_dll(name: str) -> Any:
    loader = getattr(ctypes, "WinDLL", None)
    if loader is None:
        raise JobsUnavailable("Job Objects exist on Windows only")
    try:
        return loader(name, use_last_error=True)
    except OSError as exc:
        raise JobsUnavailable(f"{name} could not be loaded") from exc


class CtypesWin32:
    """:class:`Win32Api` over ``kernel32`` and ``ntdll`` (injectable for tests)."""

    def __init__(self, kernel32: Any | None = None, ntdll: Any | None = None) -> None:
        self.kernel32 = kernel32 if kernel32 is not None else _load_dll("kernel32")
        self.ntdll = ntdll if ntdll is not None else _load_dll("ntdll")
        self._ports: dict[int, int] = {}
        # handle-returning calls: the default int result would truncate 64-bit handles
        for name in ("CreateJobObjectW", "CreateIoCompletionPort"):
            func = getattr(self.kernel32, name, None)
            if func is not None:
                with contextlib.suppress(AttributeError, TypeError):
                    func.restype = ctypes.c_void_p

    @staticmethod
    def _check(ok: object, call: str) -> None:
        if not ok:
            raise Win32Error(f"{call} failed")

    def create_job(self) -> int:
        """A new job with its own completion port (limit messages are read from it)."""
        handle = self.kernel32.CreateJobObjectW(None, None)
        self._check(handle, "CreateJobObjectW")
        job = int(handle)
        port = self.kernel32.CreateIoCompletionPort(ctypes.c_void_p(_INVALID_HANDLE_VALUE), None, None, 1)
        if not port:
            self.kernel32.CloseHandle(ctypes.c_void_p(job))
            raise Win32Error("CreateIoCompletionPort failed")
        association = _AssociateCompletionPort(CompletionKey=job, CompletionPort=int(port))
        ok = self.kernel32.SetInformationJobObject(
            ctypes.c_void_p(job),
            JOB_OBJECT_ASSOCIATE_COMPLETION_PORT_INFORMATION,
            ctypes.byref(association),
            ctypes.sizeof(association),
        )
        if not ok:
            self.kernel32.CloseHandle(ctypes.c_void_p(int(port)))
            self.kernel32.CloseHandle(ctypes.c_void_p(job))
            raise Win32Error("SetInformationJobObject failed")
        self._ports[job] = int(port)
        return job

    def set_limits(self, job: int, limits: JobLimits) -> None:
        info = extended_limit_information(limits)
        ok = self.kernel32.SetInformationJobObject(
            ctypes.c_void_p(job),
            JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        self._check(ok, "SetInformationJobObject")
        ui = _BasicUiRestrictions(UIRestrictionsClass=UI_RESTRICTIONS)
        ok = self.kernel32.SetInformationJobObject(
            ctypes.c_void_p(job), JOB_OBJECT_BASIC_UI_RESTRICTIONS, ctypes.byref(ui), ctypes.sizeof(ui)
        )
        self._check(ok, "SetInformationJobObject")

    def assign(self, job: int, process: int) -> None:
        ok = self.kernel32.AssignProcessToJobObject(ctypes.c_void_p(job), ctypes.c_void_p(process))
        self._check(ok, "AssignProcessToJobObject")

    def resume(self, process: int) -> None:
        status = self.ntdll.NtResumeProcess(ctypes.c_void_p(process))
        if status != 0:
            raise Win32Error("NtResumeProcess failed")

    def terminate(self, job: int, exit_code: int) -> None:
        ok = self.kernel32.TerminateJobObject(ctypes.c_void_p(job), exit_code)
        self._check(ok, "TerminateJobObject")

    def accounting(self, job: int) -> JobAccounting:
        basic = _BasicAccountingInformation()
        ok = self.kernel32.QueryInformationJobObject(
            ctypes.c_void_p(job),
            JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION,
            ctypes.byref(basic),
            ctypes.sizeof(basic),
            None,
        )
        self._check(ok, "QueryInformationJobObject")
        extended = _ExtendedLimitInformation()
        ok = self.kernel32.QueryInformationJobObject(
            ctypes.c_void_p(job),
            JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(extended),
            ctypes.sizeof(extended),
            None,
        )
        self._check(ok, "QueryInformationJobObject")
        cpu = (basic.TotalUserTime + basic.TotalKernelTime) / _HUNDRED_NS_PER_SECOND
        return JobAccounting(cpu_s=cpu, peak_process_memory=int(extended.PeakProcessMemoryUsed))

    def messages(self, job: int, limit: int = 256) -> tuple[int, ...]:
        """The messages queued on the job's completion port (without waiting)."""
        port = self._ports.get(job)
        if port is None:
            return ()
        out: list[int] = []
        for _ in range(limit):
            message = ctypes.c_uint32(0)
            key = ctypes.c_void_p(None)
            overlapped = ctypes.c_void_p(None)
            ok = self.kernel32.GetQueuedCompletionStatus(
                ctypes.c_void_p(port), ctypes.byref(message), ctypes.byref(key), ctypes.byref(overlapped), 0
            )
            if not ok:
                break
            out.append(int(message.value))
        return tuple(out)

    def close(self, handle: int) -> None:
        port = self._ports.pop(handle, None)
        self.kernel32.CloseHandle(ctypes.c_void_p(handle))
        if port is not None:
            self.kernel32.CloseHandle(ctypes.c_void_p(port))


def job_objects_available(
    factory: Callable[[], Win32Api] = CtypesWin32,
) -> tuple[Win32Api | None, str | None]:
    """(API, None) when Job Objects can be created here, else (None, reason)."""
    if host.host_os() != host.WINDOWS:
        return None, "Job Objects exist on Windows only"
    try:
        api = factory()
        job = api.create_job()
    except (JobsUnavailable, Win32Error, OSError, AttributeError):
        return None, "Windows Job Objects could not be created"
    api.close(job)
    return api, None


# -- environment --------------------------------------------------------------------------------

#: Variables Windows programs need to start at all (copied from the host when set).
_WINDOWS_SYSTEM_VARS: Final[tuple[str, ...]] = ("COMSPEC", "PATHEXT", "SYSTEMDRIVE", "SYSTEMROOT", "WINDIR")


def windows_environment(
    base: Mapping[str, str], exe_dir: str, work: str, host_env: Mapping[str, str] | None = None
) -> dict[str, str]:
    """The scrubbed environment of a Windows run.

    ``base`` is the fixed engine environment (locale, TeX variables, ``SOURCE_DATE_EPOCH``);
    the system variables Windows needs are copied from the host, ``PATH`` holds only the
    engine's directory and ``System32``, and every temp or profile variable points into the
    private work directory. Nothing else of the host environment is passed on.
    """
    source = os.environ if host_env is None else host_env
    upper = {k.upper(): v for k, v in source.items()}
    env: dict[str, str] = dict(base)
    for name in _WINDOWS_SYSTEM_VARS:
        value = upper.get(name)
        if value:
            env[name] = value
    system_root = env.get("SYSTEMROOT") or "C:\\Windows"
    env["SYSTEMROOT"] = system_root
    env["PATH"] = ";".join(dict.fromkeys([exe_dir, f"{system_root}\\System32"]))
    for name in ("APPDATA", "HOME", "LOCALAPPDATA", "TEMP", "TMP", "TMPDIR", "USERPROFILE"):
        env[name] = work
    return env


# -- running -------------------------------------------------------------------------------------

PopenFactory = Callable[..., "subprocess.Popen[bytes]"]


def _process_handle(proc: subprocess.Popen[bytes]) -> int:
    handle = getattr(proc, "_handle", None)
    if handle is None:
        raise Win32Error("the process handle is not accessible")
    return int(handle)


def _classify(
    returncode: int | None, used: JobAccounting | None, limits: JobLimits, messages: Sequence[int] = ()
) -> str | None:
    """The limit a failed run hit (``cpu``, ``memory``, ``processes``), or None."""
    if returncode is None or returncode == 0:
        return None
    for message in messages:
        if message in LIMIT_MESSAGES:
            return LIMIT_MESSAGES[message]
    code = returncode & 0xFFFFFFFF
    if used is not None and used.cpu_s >= limits.cpu_s:
        return "cpu"
    if code == ERROR_NOT_ENOUGH_QUOTA:
        return "cpu"
    if code in MEMORY_EXIT_CODES:
        return "memory"
    if used is not None and used.peak_process_memory >= limits.memory_bytes * _MEMORY_NEAR_LIMIT:
        return "memory"
    return None


def run_in_job(
    argv: Sequence[str],
    *,
    env: Mapping[str, str],
    cwd: str,
    stdin: IO[bytes],
    stdout: IO[bytes],
    stderr: IO[bytes],
    limits: JobLimits,
    wall_timeout_s: float,
    api: Win32Api,
    popen: PopenFactory | None = None,
) -> JobOutcome:
    """Start ``argv`` suspended, put it into a new limited job, resume it and wait.

    Raises :class:`Win32Error` when the job cannot be set up (the process, if started, is
    killed first) and ``OSError`` when the program cannot be started.
    """
    start = popen if popen is not None else subprocess.Popen
    job = api.create_job()
    try:
        api.set_limits(job, limits)
        proc = start(
            list(argv),
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            cwd=cwd,
            env=dict(env),
            creationflags=CREATE_SUSPENDED | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW,
        )
        try:
            handle = _process_handle(proc)
            api.assign(job, handle)
            api.resume(handle)
        except Win32Error:
            proc.kill()
            proc.wait()
            raise
        timed_out = False
        try:
            proc.wait(timeout=wall_timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                api.terminate(job, _TERMINATED_EXIT_CODE)
            except Win32Error:
                proc.kill()
            proc.wait()
        if timed_out:
            return JobOutcome(returncode=proc.returncode, timed_out=True)
        try:
            used: JobAccounting | None = api.accounting(job)
        except Win32Error:
            used = None
        try:
            messages = api.messages(job)
        except Win32Error:
            messages = ()
        limit = _classify(proc.returncode, used, limits, messages)
        return JobOutcome(returncode=proc.returncode, limit=limit)
    finally:
        api.close(job)
