"""Platform probes: the one place that asks which operating system CiteProof runs on.

Everything that differs between Linux, macOS and Windows and is not a sandbox detail goes
through this module, so the rest of the code base stays platform-neutral and every branch
can be tested on any machine by passing ``system=`` (or patching :func:`current_system`):

* :func:`current_system` and :func:`describe`: the operating system family and a short,
  human-readable description for ``--version`` style output (never hashed);
* :func:`user_dirs`, :func:`user_config_file`, :func:`user_store_file`,
  :func:`user_data_dir`: the per-user configuration, cache and data locations
  (``XDG_*`` overrides on every system, otherwise the native locations; see
  :mod:`citeproof.config.userdirs`);
* :func:`read_flags`: ``os.open`` flags for reading an input file as raw bytes. On Windows
  ``O_BINARY`` is required, otherwise the C runtime translates CRLF and stops at Ctrl-Z, and
  the same file would hash differently there; flags that a system lacks are left out;
* :func:`new_file_flags`: ``os.open`` flags for creating a new file that holds raw bytes
  (``O_BINARY`` on Windows, where a text-mode descriptor writes every ``\\n`` as ``\\r\\n``);
* :func:`posix_permissions`: whether ``chmod`` modes such as ``0o600`` mean anything (on
  Windows only the read-only bit exists; a per-user profile directory is private already);
* :func:`supports_process_groups` and :func:`supports_rlimits`: what the process-control
  code can rely on.
"""

from __future__ import annotations

import os
import platform as stdlib_platform
import sys
from collections.abc import Mapping
from pathlib import Path

from citeproof.config.userdirs import SystemName, UserDirs, system_name
from citeproof.config.userdirs import user_dirs as resolve_user_dirs

__all__ = [
    "SystemName",
    "UserDirs",
    "current_system",
    "describe",
    "new_file_flags",
    "posix_permissions",
    "read_flags",
    "supports_process_groups",
    "supports_rlimits",
    "user_config_file",
    "user_data_dir",
    "user_dirs",
    "user_store_file",
]


def current_system() -> SystemName:
    """The operating system family this process runs on."""
    return system_name(sys.platform)


def _system(system: SystemName | None) -> SystemName:
    return current_system() if system is None else system


def _home() -> Path | None:
    try:
        return Path.home()
    except RuntimeError:
        return None


def describe(system: SystemName | None = None) -> str:
    """``"<system> <machine>, Python <x.y.z>"`` for diagnostics (not part of any result)."""
    s = _system(system)
    machine = stdlib_platform.machine() or "unknown"
    return f"{s} {machine}, Python {stdlib_platform.python_version()}"


def user_dirs(env: Mapping[str, str] | None = None, *, system: SystemName | None = None) -> UserDirs:
    """The per-user configuration, cache and data directories for ``system``."""
    return resolve_user_dirs(os.environ if env is None else env, _system(system), _home())


def user_config_file(
    env: Mapping[str, str] | None = None, *, system: SystemName | None = None
) -> Path | None:
    """The user configuration file (it need not exist)."""
    return user_dirs(env, system=system).config_file


def user_store_file(env: Mapping[str, str] | None = None, *, system: SystemName | None = None) -> Path | None:
    """The user store database (cache, evidence, snapshots, datasets)."""
    return user_dirs(env, system=system).store_file


def user_data_dir(env: Mapping[str, str] | None = None, *, system: SystemName | None = None) -> Path | None:
    """The per-user data directory (projects created through the web UI live below it)."""
    return user_dirs(env, system=system).data


def read_flags(*, nonblocking: bool = True) -> int:
    """``os.open`` flags for reading a regular file as raw bytes without following a final
    symlink: ``O_RDONLY`` plus whichever of ``O_BINARY``, ``O_NOFOLLOW``, ``O_CLOEXEC`` and
    (with ``nonblocking``) ``O_NONBLOCK`` this system has."""
    names = ["O_BINARY", "O_NOFOLLOW", "O_CLOEXEC"]
    if nonblocking:
        names.append("O_NONBLOCK")
    flags = os.O_RDONLY
    for name in names:
        flags |= int(getattr(os, name, 0))
    return flags


def new_file_flags() -> int:
    """``os.open`` flags for creating a file that must not exist yet and writing raw bytes to
    it: ``O_WRONLY | O_CREAT | O_EXCL`` plus whichever of ``O_BINARY`` and ``O_CLOEXEC`` this
    system has."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    for name in ("O_BINARY", "O_CLOEXEC"):
        flags |= int(getattr(os, name, 0))
    return flags


def posix_permissions(system: SystemName | None = None) -> bool:
    """True when file mode bits (``0o600``, ``0o644``) are enforced by the system."""
    return _system(system) != "windows"


def supports_process_groups(system: SystemName | None = None) -> bool:
    """True when ``start_new_session`` and ``os.killpg`` are available."""
    return _system(system) != "windows" and hasattr(os, "killpg")


def supports_rlimits(system: SystemName | None = None) -> bool:
    """True when the ``resource`` module (``setrlimit``) can be used."""
    if _system(system) == "windows":
        return False
    try:
        import resource  # noqa: F401
    except ImportError:
        return False
    return True
