"""Windows Job Objects: structures, the ctypes calls (with stand-in DLLs), the job life cycle (with a
stand-in API), the scrubbed environment and the runner's Windows code paths. Processes started
by these tests are ordinary local processes; ``test_real_job_*`` run on Windows only."""

from __future__ import annotations

import contextlib
import ctypes
import os
import signal
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest

from citeproof.adapters.sandbox import host, windows
from citeproof.adapters.sandbox.probe import ToolProbe, probe_python
from citeproof.adapters.sandbox.runner import Isolation, SandboxJob, SandboxRunner, SandboxStatus
from citeproof.adapters.sandbox.windows import (
    CREATE_NEW_PROCESS_GROUP,
    CREATE_NO_WINDOW,
    CREATE_SUSPENDED,
    ERROR_NOT_ENOUGH_QUOTA,
    JOB_OBJECT_LIMIT_ACTIVE_PROCESS,
    JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION,
    JOB_OBJECT_LIMIT_JOB_TIME,
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
    JOB_OBJECT_LIMIT_PROCESS_MEMORY,
    CtypesWin32,
    JobAccounting,
    JobLimits,
    JobsUnavailable,
    Win32Error,
    extended_limit_information,
    job_objects_available,
    run_in_job,
    windows_environment,
)
from citeproof.config.models import SandboxConfig

REAL_POPEN = subprocess.Popen


# -- structures and limits ---------------------------------------------------------------------------


@pytest.mark.skipif(ctypes.sizeof(ctypes.c_void_p) != 8, reason="64-bit layouts")
def test_structure_layouts_match_the_64_bit_win32_headers() -> None:
    assert ctypes.sizeof(windows._BasicLimitInformation) == 64
    assert ctypes.sizeof(windows._IoCounters) == 48
    assert ctypes.sizeof(windows._ExtendedLimitInformation) == 144
    assert ctypes.sizeof(windows._BasicAccountingInformation) == 48
    assert ctypes.sizeof(windows._AssociateCompletionPort) == 16
    assert windows._ExtendedLimitInformation.ProcessMemoryLimit.offset == 112


def test_limit_information() -> None:
    limits = JobLimits(cpu_s=10, memory_bytes=1 << 30)
    info = extended_limit_information(limits)
    basic = info.BasicLimitInformation
    assert basic.LimitFlags == (
        JOB_OBJECT_LIMIT_JOB_TIME
        | JOB_OBJECT_LIMIT_ACTIVE_PROCESS
        | JOB_OBJECT_LIMIT_PROCESS_MEMORY
        | JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION
        | JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    )
    assert basic.PerJobUserTimeLimit == 10 * 10_000_000  # 100 ns units
    assert basic.ActiveProcessLimit == windows.ENGINE_ACTIVE_PROCESSES
    assert info.ProcessMemoryLimit == 1 << 30


@pytest.mark.parametrize("kwargs", [{"cpu_s": 0}, {"memory_bytes": 0}, {"active_processes": 0}])
def test_limits_must_be_positive(kwargs: dict[str, int]) -> None:
    values = {"cpu_s": 1, "memory_bytes": 1, "active_processes": 1, **kwargs}
    with pytest.raises(ValueError):
        JobLimits(**values)


@pytest.mark.parametrize(
    ("code", "used", "messages", "expected"),
    [
        (0, None, (1,), None),
        (None, None, (), None),
        (1, None, (windows.JOB_OBJECT_MSG_END_OF_JOB_TIME,), "cpu"),
        (1, None, (windows.JOB_OBJECT_MSG_PROCESS_MEMORY_LIMIT,), "memory"),
        (1, None, (windows.JOB_OBJECT_MSG_ACTIVE_PROCESS_LIMIT,), "processes"),
        (1, None, (4, 7), None),
        (ERROR_NOT_ENOUGH_QUOTA, None, (), "cpu"),
        (1, JobAccounting(cpu_s=10.0, peak_process_memory=0), (), "cpu"),
        (0xC0000017, None, (), "memory"),
        (-1073741801, None, (), "memory"),  # STATUS_NO_MEMORY as a signed value
        (0xC000012D, None, (), "memory"),
        (1, JobAccounting(cpu_s=0.1, peak_process_memory=1000), (), "memory"),
        (1, JobAccounting(cpu_s=0.1, peak_process_memory=100), (), None),
        (3, None, (), None),
    ],
)
def test_classification(
    code: int | None, used: JobAccounting | None, messages: tuple[int, ...], expected: str | None
) -> None:
    assert windows._classify(code, used, JobLimits(cpu_s=10, memory_bytes=1000), messages) == expected


# -- ctypes calls through stand-in DLLs --------------------------------------------------------------


def _value(arg: Any) -> Any:
    return arg.value if isinstance(arg, ctypes.c_void_p) else arg


class FakeKernel32:
    """Records every call; fills the structures the way the real functions do."""

    def __init__(self, *, fail: str | None = None) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.fail = fail
        self.queued: list[int] = [windows.JOB_OBJECT_MSG_PROCESS_MEMORY_LIMIT, 4]

    def _ok(self, name: str) -> int:
        return 0 if self.fail == name else 1

    def CreateJobObjectW(self, attributes: object, name: object) -> int | None:
        self.calls.append(("CreateJobObjectW", attributes, name))
        return None if self.fail == "CreateJobObjectW" else 0x40

    def CreateIoCompletionPort(self, handle: Any, existing: object, key: object, threads: int) -> int | None:
        self.calls.append(("CreateIoCompletionPort", _value(handle), existing, key, threads))
        return None if self.fail == "CreateIoCompletionPort" else 0x44

    def SetInformationJobObject(self, job: Any, cls: int, info: Any, size: int) -> int:
        obj = info._obj
        if cls == windows.JOB_OBJECT_ASSOCIATE_COMPLETION_PORT_INFORMATION:
            self.calls.append(("Associate", _value(job), obj.CompletionKey, obj.CompletionPort, size))
            return self._ok("Associate")
        if cls == windows.JOB_OBJECT_BASIC_UI_RESTRICTIONS:
            self.calls.append(("UiRestrictions", _value(job), obj.UIRestrictionsClass, size))
            return self._ok("UiRestrictions")
        basic = obj.BasicLimitInformation
        self.calls.append(
            (
                "SetLimits",
                _value(job),
                cls,
                basic.LimitFlags,
                basic.PerJobUserTimeLimit,
                obj.ProcessMemoryLimit,
                size,
            )
        )
        return self._ok("SetInformationJobObject")

    def AssignProcessToJobObject(self, job: Any, process: Any) -> int:
        self.calls.append(("Assign", _value(job), _value(process)))
        return self._ok("AssignProcessToJobObject")

    def TerminateJobObject(self, job: Any, code: int) -> int:
        self.calls.append(("Terminate", _value(job), code))
        return self._ok("TerminateJobObject")

    def QueryInformationJobObject(self, job: Any, cls: int, info: Any, size: int, returned: object) -> int:
        obj = info._obj
        if cls == windows.JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION:
            obj.TotalUserTime = 15_000_000
            obj.TotalKernelTime = 5_000_000
        else:
            obj.PeakProcessMemoryUsed = 12345
        self.calls.append(("Query", _value(job), cls, size))
        return self._ok("QueryInformationJobObject")

    def GetQueuedCompletionStatus(
        self, port: Any, message: Any, key: Any, overlapped: Any, timeout: int
    ) -> int:
        assert timeout == 0
        if not self.queued:
            return 0
        message._obj.value = self.queued.pop(0)
        return 1

    def CloseHandle(self, handle: Any) -> int:
        self.calls.append(("Close", _value(handle)))
        return 1


class FakeNtdll:
    def __init__(self, status: int = 0) -> None:
        self.status = status
        self.resumed: list[int] = []

    def NtResumeProcess(self, handle: Any) -> int:
        self.resumed.append(_value(handle))
        return self.status


def test_ctypes_api_life_cycle() -> None:
    k32, nt = FakeKernel32(), FakeNtdll()
    api = CtypesWin32(k32, nt)
    job = api.create_job()
    assert job == 0x40
    api.set_limits(job, JobLimits(cpu_s=3, memory_bytes=64 << 20))
    api.assign(job, 0x99)
    api.resume(0x99)
    used = api.accounting(job)
    assert used == JobAccounting(cpu_s=2.0, peak_process_memory=12345)
    assert api.messages(job) == (windows.JOB_OBJECT_MSG_PROCESS_MEMORY_LIMIT, 4)
    assert api.messages(job) == ()
    api.terminate(job, 1)
    api.close(job)
    assert nt.resumed == [0x99]
    names = [c[0] for c in k32.calls]
    assert names == [
        "CreateJobObjectW",
        "CreateIoCompletionPort",
        "Associate",
        "SetLimits",
        "UiRestrictions",
        "Assign",
        "Query",
        "Query",
        "Terminate",
        "Close",
        "Close",
    ]
    assert k32.calls[1][1] == ctypes.c_void_p(-1).value  # INVALID_HANDLE_VALUE: a new port
    assert k32.calls[2][1:4] == (0x40, 0x40, 0x44)
    set_limits = k32.calls[3]
    assert set_limits[2] == windows.JOB_OBJECT_EXTENDED_LIMIT_INFORMATION
    assert set_limits[4] == 3 * 10_000_000 and set_limits[5] == 64 << 20
    assert set_limits[6] == ctypes.sizeof(windows._ExtendedLimitInformation)
    # clipboard, other windows, global atoms and desktop settings are out of reach
    assert k32.calls[4] == ("UiRestrictions", 0x40, 0xFF, 4)
    assert windows.UI_RESTRICTIONS == 0xFF
    assert k32.calls[-2:] == [("Close", 0x40), ("Close", 0x44)]
    assert api.messages(job) == ()  # port closed with the job


def test_handle_returning_calls_get_a_pointer_result_type() -> None:
    dll = SimpleNamespace(CreateJobObjectW=lambda *a: 1, CreateIoCompletionPort=lambda *a: 2)
    CtypesWin32(dll, FakeNtdll())
    assert dll.CreateJobObjectW.restype is ctypes.c_void_p
    assert dll.CreateIoCompletionPort.restype is ctypes.c_void_p


@pytest.mark.parametrize(
    ("fail", "message"),
    [
        ("CreateJobObjectW", "CreateJobObjectW failed"),
        ("CreateIoCompletionPort", "CreateIoCompletionPort failed"),
        ("Associate", "SetInformationJobObject failed"),
    ],
)
def test_ctypes_job_creation_failures(fail: str, message: str) -> None:
    k32 = FakeKernel32(fail=fail)
    with pytest.raises(Win32Error, match=message):
        CtypesWin32(k32, FakeNtdll()).create_job()
    if fail != "CreateJobObjectW":
        assert ("Close", 0x40) in k32.calls  # nothing leaks


@pytest.mark.parametrize(
    ("fail", "call"),
    [
        ("SetInformationJobObject", lambda api: api.set_limits(0x40, JobLimits(cpu_s=1, memory_bytes=1))),
        ("UiRestrictions", lambda api: api.set_limits(0x40, JobLimits(cpu_s=1, memory_bytes=1))),
        ("AssignProcessToJobObject", lambda api: api.assign(0x40, 1)),
        ("TerminateJobObject", lambda api: api.terminate(0x40, 1)),
        ("QueryInformationJobObject", lambda api: api.accounting(0x40)),
    ],
)
def test_ctypes_call_failures_raise(fail: str, call: Any) -> None:
    expected = "SetInformationJobObject" if fail == "UiRestrictions" else fail
    with pytest.raises(Win32Error, match=f"{expected} failed"):
        call(CtypesWin32(FakeKernel32(fail=fail), FakeNtdll()))


def test_ctypes_resume_failure_raises() -> None:
    with pytest.raises(Win32Error, match="NtResumeProcess"):
        CtypesWin32(FakeKernel32(), FakeNtdll(status=0xC0000008)).resume(1)


@pytest.mark.skipif(sys.platform == "win32", reason="checks the behaviour off Windows")
def test_ctypes_api_is_unavailable_off_windows() -> None:
    with pytest.raises(JobsUnavailable):
        CtypesWin32()


def test_job_objects_available_off_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host, "host_os", lambda: "linux")
    assert job_objects_available() == (None, "Job Objects exist on Windows only")


def test_job_objects_available_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host, "host_os", lambda: "windows")
    k32 = FakeKernel32()
    api, reason = job_objects_available(lambda: CtypesWin32(k32, FakeNtdll()))
    assert api is not None and reason is None
    assert ("Close", 0x40) in k32.calls  # the probe job is closed again

    def broken() -> CtypesWin32:
        raise JobsUnavailable("kernel32 could not be loaded")

    assert job_objects_available(broken) == (None, "Windows Job Objects could not be created")
    failing = lambda: CtypesWin32(FakeKernel32(fail="CreateJobObjectW"), FakeNtdll())  # noqa: E731
    assert job_objects_available(failing) == (None, "Windows Job Objects could not be created")


# -- environment ------------------------------------------------------------------------------------


def test_windows_environment_is_scrubbed() -> None:
    host_env = {
        "SystemRoot": "C:\\Windows",
        "ComSpec": "C:\\Windows\\system32\\cmd.exe",
        "PATHEXT": ".COM;.EXE",
        "USERPROFILE": "C:\\Users\\someone",
        "CITEPROOF_CROSSREF_API_KEY": "secret",
        "PATH": "C:\\Users\\someone\\bin;C:\\Windows",
    }
    base = {"LC_ALL": "C", "SOURCE_DATE_EPOCH": "0", "PATH": "", "HOME": "w", "TMPDIR": "w"}
    env = windows_environment(base, "C:\\texlive\\bin\\windows", "C:\\Temp\\run\\work", host_env)
    assert env == {
        "LC_ALL": "C",
        "SOURCE_DATE_EPOCH": "0",
        "SYSTEMROOT": "C:\\Windows",
        "COMSPEC": "C:\\Windows\\system32\\cmd.exe",
        "PATHEXT": ".COM;.EXE",
        "PATH": "C:\\texlive\\bin\\windows;C:\\Windows\\System32",
        "APPDATA": "C:\\Temp\\run\\work",
        "HOME": "C:\\Temp\\run\\work",
        "LOCALAPPDATA": "C:\\Temp\\run\\work",
        "TEMP": "C:\\Temp\\run\\work",
        "TMP": "C:\\Temp\\run\\work",
        "TMPDIR": "C:\\Temp\\run\\work",
        "USERPROFILE": "C:\\Temp\\run\\work",
    }
    assert "secret" not in env.values()


def test_windows_environment_without_systemroot() -> None:
    env = windows_environment({}, "C:\\bin", "C:\\w", {})
    assert env["SYSTEMROOT"] == "C:\\Windows" and env["PATH"] == "C:\\bin;C:\\Windows\\System32"


# -- the job life cycle with a stand-in API ---------------------------------------------------------


class FakeApi:
    """A :class:`Win32Api` that records calls; ``terminate`` kills the assigned processes."""

    def __init__(
        self,
        *,
        used: JobAccounting | None = None,
        messages: tuple[int, ...] = (),
        fail: str | None = None,
    ) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.used = used or JobAccounting(cpu_s=0.01, peak_process_memory=1 << 20)
        self.queued = messages
        self.fail = fail
        self.assigned: list[int] = []

    def _maybe_fail(self, name: str) -> None:
        if self.fail == name:
            raise Win32Error(f"{name} failed")

    def create_job(self) -> int:
        self.calls.append(("create_job",))
        self._maybe_fail("create_job")
        return 7

    def set_limits(self, job: int, limits: JobLimits) -> None:
        self.calls.append(("set_limits", job, limits))

    def assign(self, job: int, process: int) -> None:
        self.calls.append(("assign", job))
        self._maybe_fail("assign")
        self.assigned.append(process)

    def resume(self, process: int) -> None:
        self.calls.append(("resume",))

    def terminate(self, job: int, exit_code: int) -> None:
        self.calls.append(("terminate", job, exit_code))
        self._maybe_fail("terminate")
        for pid in self.assigned:
            with contextlib.suppress(OSError):
                os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))

    def accounting(self, job: int) -> JobAccounting:
        self.calls.append(("accounting", job))
        self._maybe_fail("accounting")
        return self.used

    def messages(self, job: int) -> tuple[int, ...]:
        self.calls.append(("messages", job))
        return self.queued

    def close(self, handle: int) -> None:
        self.calls.append(("close", handle))


class FakeWinPopen(REAL_POPEN):  # type: ignore[type-arg]
    """Popen that accepts Windows creation flags (records them) and exposes ``_handle``."""

    started: ClassVar[list[dict[str, Any]]] = []

    def __init__(self, args: Any, **kwargs: Any) -> None:
        flags = kwargs.pop("creationflags", 0)
        FakeWinPopen.started.append({"args": args, "creationflags": flags, "env": kwargs.get("env")})
        super().__init__(args, **kwargs)
        self._handle = self.pid


@pytest.fixture
def win_popen(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[dict[str, Any]]]:
    FakeWinPopen.started = []
    monkeypatch.setattr(subprocess, "Popen", FakeWinPopen)
    yield FakeWinPopen.started


def _streams(tmp_path: Path) -> tuple[Any, Any, Any]:
    (tmp_path / "in").write_bytes(b"")
    return (tmp_path / "in").open("rb"), (tmp_path / "out").open("wb"), (tmp_path / "err").open("wb")


@pytest.mark.posix
def test_run_in_job_order_and_flags(tmp_path: Path, win_popen: list[dict[str, Any]]) -> None:
    api = FakeApi()
    fin, fout, ferr = _streams(tmp_path)
    with fin, fout, ferr:
        outcome = run_in_job(
            ["/bin/sh", "-c", "echo hi"],
            env={"A": "1"},
            cwd=str(tmp_path),
            stdin=fin,
            stdout=fout,
            stderr=ferr,
            limits=JobLimits(cpu_s=2, memory_bytes=1 << 26),
            wall_timeout_s=5.0,
            api=api,
        )
    assert outcome == windows.JobOutcome(returncode=0)
    assert (tmp_path / "out").read_bytes() == b"hi\n"
    assert [c[0] for c in api.calls] == [
        "create_job",
        "set_limits",
        "assign",
        "resume",
        "accounting",
        "messages",
        "close",
    ]
    (started,) = win_popen
    assert started["creationflags"] == CREATE_SUSPENDED | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
    assert started["env"] == {"A": "1"}


@pytest.mark.posix
def test_run_in_job_timeout_terminates_the_job(tmp_path: Path, win_popen: list[dict[str, Any]]) -> None:
    api = FakeApi()
    fin, fout, ferr = _streams(tmp_path)
    with fin, fout, ferr:
        outcome = run_in_job(
            ["/bin/sh", "-c", "while :; do :; done"],
            env={},
            cwd=str(tmp_path),
            stdin=fin,
            stdout=fout,
            stderr=ferr,
            limits=JobLimits(cpu_s=30, memory_bytes=1 << 26),
            wall_timeout_s=0.5,
            api=api,
        )
    assert outcome.timed_out
    assert ("terminate", 7, 1) in api.calls and api.calls[-1] == ("close", 7)


@pytest.mark.posix
def test_run_in_job_kills_the_process_when_it_cannot_be_assigned(
    tmp_path: Path, win_popen: list[dict[str, Any]]
) -> None:
    api = FakeApi(fail="assign")
    fin, fout, ferr = _streams(tmp_path)
    with fin, fout, ferr, pytest.raises(Win32Error):
        run_in_job(
            ["/bin/sh", "-c", "while :; do :; done"],
            env={},
            cwd=str(tmp_path),
            stdin=fin,
            stdout=fout,
            stderr=ferr,
            limits=JobLimits(cpu_s=30, memory_bytes=1 << 26),
            wall_timeout_s=10.0,
            api=api,
        )
    assert "resume" not in [c[0] for c in api.calls]
    assert api.calls[-1] == ("close", 7)


# -- the runner on Windows -------------------------------------------------------------------------


def _sh() -> ToolProbe:
    return ToolProbe(
        name="sh", available=True, executable="/bin/sh", resolved=os.path.realpath("/bin/sh"), version="x"
    )


def _win_runner(tmp_path: Path, api: Any | None, **config: object) -> SandboxRunner:
    root = tmp_path / "sandbox-tmp"
    root.mkdir(exist_ok=True)
    return SandboxRunner(
        SandboxConfig.model_validate({"wall_timeout_s": 5.0, **config}),
        win32=api,
        os_name="windows",
        temp_root=str(root),
    )


@pytest.mark.posix
def test_runner_uses_a_job_object_on_windows(tmp_path: Path, win_popen: list[dict[str, Any]]) -> None:
    api = FakeApi()
    runner = _win_runner(tmp_path, api)
    assert runner.isolation() == (
        Isolation.JOB_OBJECT,
        "Windows offers no OS sandbox for engines",
    )
    assert runner.level().value == "limits-only"
    assert not runner.bwrap.available and not runner.prlimit.available
    result = runner.run(
        SandboxJob(engine=_sh(), args=("-c", "echo hi; echo x > out.txt"), collect=("out.txt",))
    )
    assert result.status is SandboxStatus.OK, result
    assert result.stdout == b"hi\n" and result.output("out.txt") == b"x\n"
    info = result.engine_info()
    assert (
        info is not None and info.isolation == "job-object" and info.detail["sandbox_level"] == "limits-only"
    )
    (limits,) = [c[2] for c in api.calls if c[0] == "set_limits"]
    assert limits == JobLimits(
        cpu_s=10, memory_bytes=1024 * 1024 * 1024, active_processes=windows.ENGINE_ACTIVE_PROCESSES
    )
    env = win_popen[0]["env"]
    assert env["TEMP"] == env["TMP"] == env["USERPROFILE"] == env["HOME"]
    assert env["TEMP"].endswith("work") and env["SOURCE_DATE_EPOCH"] == "0" and env["openout_any"] == "p"
    assert env["PATH"].startswith("/bin;")
    assert list((tmp_path / "sandbox-tmp").iterdir()) == []


@pytest.mark.posix
def test_engine_jobs_leave_room_for_a_launcher_and_its_program(
    tmp_path: Path, win_popen: list[dict[str, Any]]
) -> None:
    # The python.exe of a Windows virtual environment starts the base interpreter as a child and
    # waits for it; with a limit of one active process the citeproc-py worker could never start.
    api = FakeApi()
    result = _win_runner(tmp_path, api).run(SandboxJob(engine=_sh(), args=("-c", "true")))
    assert result.status is SandboxStatus.OK
    (limits,) = [c[2] for c in api.calls if c[0] == "set_limits"]
    assert limits.active_processes >= 2
    assert extended_limit_information(limits).BasicLimitInformation.ActiveProcessLimit >= 2
    assert limits.limit_flags & JOB_OBJECT_LIMIT_ACTIVE_PROCESS


@pytest.mark.posix
def test_windows_exit_codes_are_never_read_as_signals(
    tmp_path: Path, win_popen: list[dict[str, Any]]
) -> None:
    runner = _win_runner(tmp_path, FakeApi())
    error = runner.run(SandboxJob(engine=_sh(), args=("-c", "exit 2"), error_exit_codes=(2,)))
    assert error.status is SandboxStatus.ERROR and error.exit_code == 2
    high = runner.run(SandboxJob(engine=_sh(), args=("-c", "exit 137")))
    assert high.status is SandboxStatus.FATAL and high.signal is None
    assert high.reason == "sh exited with status 137"


@pytest.mark.posix
@pytest.mark.parametrize(
    ("api", "limit"),
    [
        (FakeApi(messages=(windows.JOB_OBJECT_MSG_END_OF_JOB_TIME,)), "cpu"),
        (FakeApi(used=JobAccounting(cpu_s=0.1, peak_process_memory=1 << 30)), "memory"),
    ],
)
def test_job_limits_become_resource_limits(
    tmp_path: Path, win_popen: list[dict[str, Any]], api: FakeApi, limit: str
) -> None:
    result = _win_runner(tmp_path, api).run(SandboxJob(engine=_sh(), args=("-c", "echo partial; exit 1")))
    assert result.status is SandboxStatus.RESOURCE_LIMIT and result.limit == limit
    assert result.reason == f"sh hit the {limit} resource limit"
    assert result.stdout == b"" and result.outputs == ()


@pytest.mark.posix
def test_windows_wall_timeout(tmp_path: Path, win_popen: list[dict[str, Any]]) -> None:
    api = FakeApi()
    result = _win_runner(tmp_path, api, wall_timeout_s=0.5).run(
        SandboxJob(engine=_sh(), args=("-c", "while :; do :; done"))
    )
    assert result.status is SandboxStatus.TIMEOUT
    assert any(c[0] == "terminate" for c in api.calls)


@pytest.mark.posix
def test_windows_oversized_output_is_a_file_size_limit(
    tmp_path: Path, win_popen: list[dict[str, Any]]
) -> None:
    python = probe_python()
    if not python.available:
        pytest.skip(python.reason or "python unavailable")
    job = SandboxJob(engine=python, args=("-I", "-c", "import sys; sys.stdout.write('x' * 1_200_000)"))
    result = _win_runner(tmp_path, FakeApi(), fsize_mb=1).run(job)
    assert result.status is SandboxStatus.RESOURCE_LIMIT and result.limit == "fsize"


@pytest.mark.posix
def test_windows_job_setup_failure_is_fatal(tmp_path: Path, win_popen: list[dict[str, Any]]) -> None:
    result = _win_runner(tmp_path, FakeApi(fail="assign")).run(
        SandboxJob(engine=_sh(), args=("-c", "while :; do :; done"))
    )
    assert result.status is SandboxStatus.FATAL
    assert result.reason == "sh could not be placed in a Windows Job Object"


@pytest.mark.posix
def test_untrusted_jobs_are_refused_on_windows_unless_allowed(
    tmp_path: Path, win_popen: list[dict[str, Any]]
) -> None:
    job = SandboxJob(engine=_sh(), args=("-c", "true"), untrusted="a user-supplied .bst style")
    refused = _win_runner(tmp_path, FakeApi()).run(job)
    assert refused.status is SandboxStatus.UNAVAILABLE
    assert refused.reason == (
        "a user-supplied .bst style runs only inside an OS sandbox, and none is available (Windows "
        "offers no OS sandbox for engines); --allow-unsandboxed-styles "
        "(sandbox.allow_unsandboxed_styles = true) runs it with resource limits only"
    )
    assert win_popen == []
    allowed = _win_runner(tmp_path, FakeApi(), allow_unsandboxed_styles=True).run(job)
    assert allowed.status is SandboxStatus.OK


@pytest.mark.posix
def test_without_job_objects_windows_runs_with_a_timeout_only(
    tmp_path: Path, win_popen: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(host, "host_os", lambda: "linux")  # Job Objects cannot be created here
    runner = _win_runner(tmp_path, None)
    assert runner.isolation() == (
        Isolation.TIMEOUT_ONLY,
        "Windows offers no OS sandbox for engines, and Job Objects exist on Windows only",
    )
    assert runner.level().value == "none"
    result = runner.run(SandboxJob(engine=_sh(), args=("-c", "echo hi")))
    assert result.status is SandboxStatus.OK and result.stdout == b"hi\n"
    assert result.engine_info() is not None
    assert win_popen[0]["creationflags"] == CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
    slow = _win_runner(tmp_path, None, wall_timeout_s=0.5).run(
        SandboxJob(engine=_sh(), args=("-c", "while :; do :; done"))
    )
    assert slow.status is SandboxStatus.TIMEOUT
    untrusted = runner.run(SandboxJob(engine=_sh(), args=("-c", "true"), untrusted="x"))
    assert untrusted.status is SandboxStatus.UNAVAILABLE


# -- real Job Objects (Windows only; runs in the CI matrix) ------------------------------------------

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Job Objects exist on Windows only")


def _python() -> ToolProbe:
    python = probe_python()
    if not python.available:
        pytest.skip(python.reason or "python unavailable")
    return python


@windows_only
def test_real_job_runs_python(tmp_path: Path) -> None:
    runner = SandboxRunner(SandboxConfig(wall_timeout_s=30.0), temp_root=str(tmp_path))
    assert runner.isolation()[0] is Isolation.JOB_OBJECT
    code = "import os; open('out.txt', 'w').write(os.environ['TEMP'] == os.getcwd() and 'ok' or 'no')"
    result = runner.run(SandboxJob(engine=_python(), args=("-I", "-c", code), collect=("out.txt",)))
    assert result.status is SandboxStatus.OK, result
    assert result.output("out.txt") == b"ok"


@windows_only
def test_real_job_memory_limit(tmp_path: Path) -> None:
    runner = SandboxRunner(SandboxConfig(wall_timeout_s=30.0, address_space_mb=128), temp_root=str(tmp_path))
    result = runner.run(SandboxJob(engine=_python(), args=("-I", "-c", "b = bytearray(512 * 1024 * 1024)")))
    assert result.status is SandboxStatus.RESOURCE_LIMIT and result.limit == "memory", result


@windows_only
def test_real_job_cpu_limit(tmp_path: Path) -> None:
    runner = SandboxRunner(SandboxConfig(wall_timeout_s=30.0, cpu_s=1), temp_root=str(tmp_path))
    result = runner.run(SandboxJob(engine=_python(), args=("-I", "-c", "while True: pass")))
    assert result.status is SandboxStatus.RESOURCE_LIMIT and result.limit == "cpu", result


@windows_only
def test_real_job_refuses_more_processes_than_the_limit(tmp_path: Path) -> None:
    runner = SandboxRunner(SandboxConfig(wall_timeout_s=30.0), temp_root=str(tmp_path))
    # the engine itself plus this many concurrent children is always above the limit
    count = windows.ENGINE_ACTIVE_PROCESSES
    child = "[sys.executable, '-I', '-c', 'import time; time.sleep(5)']"
    code = f"import subprocess, sys; procs = [subprocess.Popen({child}) for _ in range({count})]"
    result = runner.run(SandboxJob(engine=_python(), args=("-I", "-c", code)))
    assert result.status is SandboxStatus.RESOURCE_LIMIT and result.limit == "processes", result
