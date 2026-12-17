"""macOS OS sandbox: ``sandbox-exec`` with a profile generated for each engine run.

The profile (Sandbox Profile Language) is plain text built deterministically from sorted,
de-duplicated paths, so the same engine and work directory always give the same profile:

* ``(deny network*)``: no network of any kind.
* ``(deny file-write*)`` except below the private temporary directory of the run (which holds
  the work directory and the captured output) and a few character devices (``/dev/null``).
* ``(deny file-read*)`` of the user's files (``/Users``, ``/Volumes``, the home directory, the
  shared temporary directories), then read access again for the engine's own directories
  (the TeX tree, the virtual environment, the packages the citeproc-py worker imports) and
  the run's directory. Rules later in a profile take precedence over earlier ones.
* ``(deny process-fork)`` and ``(deny process-exec*)`` except the engine executable itself.

``sandbox-exec`` ships with every macOS release in ``/usr/bin``. A self-test runs ``true``
under a generated profile once per binary; when the tool is missing or the profile cannot be
applied, the runner falls back to resource limits only and records that level.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import tempfile
from collections.abc import Iterable, Sequence
from functools import lru_cache
from typing import Final

from citeproof.adapters.sandbox import host
from citeproof.adapters.sandbox.probe import ToolProbe, executable_sha256

__all__ = [
    "DEVICE_WRITES",
    "SANDBOX_EXEC_PATH",
    "default_private_roots",
    "probe_sandbox_exec",
    "real_paths",
    "sandbox_exec_argv",
    "sandbox_exec_self_test",
    "sandbox_profile",
    "sbpl_string",
]

#: Where macOS installs ``sandbox-exec``.
SANDBOX_EXEC_PATH: Final = "/usr/bin/sandbox-exec"

#: Character devices an engine may write to (everything else outside the run directory is denied).
DEVICE_WRITES: Final[tuple[str, ...]] = ("/dev/dtracehelper", "/dev/null", "/dev/zero")

#: Trees that hold the user's own files on macOS.
_USER_TREES: Final[tuple[str, ...]] = ("/Users", "/Volumes", "/private/tmp", "/private/var/tmp")

#: Header line of every generated profile.
_HEADER: Final = ";; CiteProof engine sandbox profile"


def sbpl_string(value: str) -> str:
    """``value`` as a quoted SBPL string literal; control characters are refused."""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError("a sandbox profile path cannot contain control characters")
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def real_paths(paths: Iterable[str]) -> tuple[str, ...]:
    """Sorted, unique absolute paths, each given as written and as its real path.

    The sandbox matches the resolved path of a file (``/var`` is ``/private/var`` on macOS),
    so both spellings are listed.
    """
    out: set[str] = set()
    for path in paths:
        if not path or not os.path.isabs(path):
            continue
        norm = os.path.normpath(path)
        out.add(norm)
        out.add(os.path.realpath(norm))
    return tuple(sorted(out))


def default_private_roots(home: str | None = None) -> tuple[str, ...]:
    """Trees an engine must not read: the user trees, the home directory, the temp directory."""
    roots = list(_USER_TREES)
    home_dir = home if home is not None else os.path.expanduser("~")
    if home_dir and os.path.isabs(home_dir) and os.path.normpath(home_dir) != "/":
        roots.append(home_dir)
    temp = tempfile.gettempdir()
    if temp and os.path.isabs(temp) and os.path.normpath(temp) != "/":
        roots.append(temp)
    return real_paths(roots)


#: The only launchd services an engine may look up: logging, notifications and user and
#: group lookups by the C library. Everything else (LaunchServices, the pasteboard, other
#: applications' services) is denied, so the engine cannot ask another process to act for it.
MACH_SERVICES: Final[tuple[str, ...]] = (
    "com.apple.system.logger",
    "com.apple.system.notification_center",
    "com.apple.system.opendirectoryd.libinfo",
)


def _filters(kind: str, paths: Sequence[str]) -> str:
    return " ".join(f"({kind} {sbpl_string(p)})" for p in paths)


def sandbox_profile(
    *,
    writable_root: str,
    executables: Iterable[str],
    readable: Iterable[str] = (),
    private_roots: Iterable[str] = (),
) -> str:
    """The SBPL profile of one engine run (deterministic: sorted, unique paths).

    ``writable_root`` is the private temporary directory of the run (work directory and
    captured output); ``executables`` the engine's executable (as invoked and resolved);
    ``readable`` the directories the engine needs; ``private_roots`` the trees it must not see.
    """
    if not os.path.isabs(writable_root):
        raise ValueError("the writable root of a sandbox profile must be an absolute path")
    root = real_paths([writable_root])
    exes = real_paths(executables)
    if not exes:
        raise ValueError("a sandbox profile names the engine executable")
    reads = real_paths([*readable, writable_root])
    private = real_paths(private_roots)
    lines = [
        _HEADER,
        "(version 1)",
        "(allow default)",
        "(deny network*)",
        "(deny mach-lookup)",
        f"(allow mach-lookup {_filters('global-name', MACH_SERVICES)})",
        "(deny signal (target others))",
        "(deny ipc-posix-shm*)",
        "(deny ipc-sysv*)",
        "(deny iokit-open)",
        "(deny sysctl-write)",
        "(deny process-fork)",
        "(deny process-exec*)",
        f"(allow process-exec* {_filters('literal', exes)})",
        "(deny file-write*)",
        f"(allow file-write* {_filters('subpath', root)} {_filters('literal', DEVICE_WRITES)})",
    ]
    if private:
        lines.append(f"(deny file-read* {_filters('subpath', private)})")
        lines.append(f"(allow file-read* {_filters('subpath', reads)})")
    return "\n".join(lines) + "\n"


def sandbox_exec_argv(sandbox_exec: str, profile: str, command: Sequence[str]) -> list[str]:
    """``sandbox-exec -p PROFILE COMMAND...`` (the command starts with an absolute path)."""
    if not command or not os.path.isabs(command[0]):
        raise ValueError("the sandboxed command starts with an absolute executable path")
    return [sandbox_exec, "-p", profile, *command]


def probe_sandbox_exec(path: str = SANDBOX_EXEC_PATH) -> ToolProbe:
    """``sandbox-exec`` (macOS only). It has no version option; the macOS release is recorded."""
    name = "sandbox-exec"
    if host.host_os() != host.DARWIN:
        return ToolProbe.unavailable(name, "sandbox-exec exists on macOS only")
    resolved = os.path.realpath(path)
    if not os.path.isfile(resolved) or not os.access(resolved, os.X_OK):
        return ToolProbe.unavailable(name, "sandbox-exec not available", path)
    release = platform.mac_ver()[0] or "unknown"
    try:
        sha = executable_sha256(resolved)
    except OSError:
        return ToolProbe.unavailable(name, "sandbox-exec not available", path)
    return ToolProbe(
        name=name,
        available=True,
        executable=path,
        resolved=resolved,
        version=f"macOS {release}",
        banner=f"sandbox-exec (macOS {release})",
        executable_sha256=sha,
    )


@lru_cache(maxsize=8)
def _self_test_cached(sandbox_exec: str, sha256: str | None) -> str | None:
    true_bin = shutil.which("true", path="/usr/bin:/bin") or "/usr/bin/true"
    scratch = tempfile.mkdtemp(prefix="citeproof-sbx-")
    try:
        profile = sandbox_profile(
            writable_root=scratch,
            executables=[true_bin],
            readable=[os.path.dirname(true_bin)],
            private_roots=default_private_roots(),
        )
        argv = sandbox_exec_argv(sandbox_exec, profile, [true_bin])
        try:
            proc = subprocess.run(  # noqa: S603  (fixed argv)
                argv,
                capture_output=True,
                stdin=subprocess.DEVNULL,
                timeout=10.0,
                env={},
                cwd=scratch,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return "sandbox-exec could not be started"
        if proc.returncode != 0:
            return "sandbox-exec could not apply the sandbox profile"
        return None
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def sandbox_exec_self_test(tool: ToolProbe) -> str | None:
    """Run ``true`` under a generated profile; None when it works, else the reason (cached)."""
    if not tool.available or tool.executable is None:
        return tool.reason or "sandbox-exec not available"
    return _self_test_cached(tool.executable, tool.executable_sha256)
