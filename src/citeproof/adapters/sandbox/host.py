"""Platform probe for the sandbox: which operating system family the engines run on.

All platform-specific sandbox code branches on :func:`host_os`, never on ``sys.platform``
directly, so that tests can select the macOS or Windows code paths by patching this one
function.
"""

from __future__ import annotations

import sys
from typing import Final, Literal

__all__ = ["DARWIN", "LINUX", "OTHER", "WINDOWS", "HostOS", "host_os", "path_list_separator"]

HostOS = Literal["linux", "darwin", "windows", "other"]

LINUX: Final = "linux"
DARWIN: Final = "darwin"
WINDOWS: Final = "windows"
OTHER: Final = "other"


def host_os() -> HostOS:
    """``linux``, ``darwin`` (macOS), ``windows`` or ``other`` (other POSIX systems)."""
    platform = sys.platform
    if platform.startswith("linux"):
        return "linux"
    if platform == "darwin":
        return "darwin"
    if platform == "win32":
        return "windows"
    return "other"


def path_list_separator(os_name: str) -> str:
    """The separator of ``PATH``-style lists on ``os_name``."""
    return ";" if os_name == WINDOWS else ":"
