"""Sandbox levels: how strongly an engine run was confined, recorded next to the isolation mode.

Every engine run records its isolation mode (``EngineInfo.isolation``) and, derived from it,
one of three levels (``EngineInfo.detail["sandbox_level"]``):

* ``os-sandbox``: the operating system confines the engine. No network, no writes outside
  the private work directory, no view of the user's files (bubblewrap on Linux,
  ``sandbox-exec`` on macOS).
* ``limits-only``: resource limits (CPU time, memory, file size or process count), a wall
  timeout, a scrubbed environment and a private work directory, but no filesystem or network
  confinement (rlimits on Linux and macOS without an OS sandbox, a Job Object on Windows).
* ``none``: only a wall timeout and a private work directory (no limit mechanism exists), or
  an in-process engine.

The level describes the environment of a run. It is recorded in the RENDER evidence and in the
run manifest; it never changes a verdict.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Final

__all__ = ["ISOLATION_LEVELS", "LEVEL_DETAIL_KEY", "SandboxLevel", "level_detail", "sandbox_level"]


class SandboxLevel(StrEnum):
    OS_SANDBOX = "os-sandbox"
    LIMITS_ONLY = "limits-only"
    NONE = "none"


#: Isolation mode (``EngineInfo.isolation``) -> sandbox level.
ISOLATION_LEVELS: Final[Mapping[str, SandboxLevel]] = {
    "bwrap": SandboxLevel.OS_SANDBOX,
    "in-process": SandboxLevel.NONE,
    "job-object": SandboxLevel.LIMITS_ONLY,
    "rlimits-only": SandboxLevel.LIMITS_ONLY,
    "sandbox-exec": SandboxLevel.OS_SANDBOX,
    "timeout-only": SandboxLevel.NONE,
}

#: Key of the level in ``EngineInfo.detail``.
LEVEL_DETAIL_KEY: Final = "sandbox_level"


def sandbox_level(isolation: str | None) -> SandboxLevel | None:
    """The level of an isolation mode; None for no mode or an unknown one."""
    if isolation is None:
        return None
    return ISOLATION_LEVELS.get(isolation)


def level_detail(isolation: str | None) -> dict[str, str]:
    """``{"sandbox_level": level}`` for a known isolation mode, else an empty mapping."""
    level = sandbox_level(isolation)
    return {} if level is None else {LEVEL_DETAIL_KEY: level.value}
