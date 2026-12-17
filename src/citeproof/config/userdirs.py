"""Per-user directories for configuration, cache and data on Linux, macOS and Windows.

Pure: the environment, the operating system name and the home directory are arguments. The
platform probes that supply them live in :mod:`citeproof.adapters.platform`; the configuration
loader calls :func:`user_dirs` with its own environment mapping.

Rules (the first that applies wins, per directory):

1. An *absolute* ``XDG_CONFIG_HOME`` / ``XDG_CACHE_HOME`` / ``XDG_DATA_HOME`` is honoured on
   every operating system (a relative value is ignored, as the XDG Base Directory
   specification requires). This keeps one override that works everywhere.
2. The native location of the operating system:

   * Linux: ``~/.config/citeproof``, ``~/.cache/citeproof``, ``~/.local/share/citeproof``;
   * macOS: ``~/Library/Application Support/citeproof`` (configuration and data) and
     ``~/Library/Caches/citeproof``;
   * Windows: ``%APPDATA%\\citeproof`` (configuration), ``%LOCALAPPDATA%\\citeproof\\Cache``
     and ``%LOCALAPPDATA%\\citeproof`` (data).

   Any other system uses the Linux layout. On Windows a missing ``APPDATA`` or
   ``LOCALAPPDATA`` falls back to ``<home>\\AppData\\Roaming`` / ``<home>\\AppData\\Local``.

The home directory is ``HOME`` (``USERPROFILE`` first on Windows) from the environment, else
the ``home`` argument. Without either, the directories that need it are ``None``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from typing import Final, Literal

__all__ = [
    "APP_DIR_NAME",
    "SystemName",
    "UserDirs",
    "is_absolute_for",
    "system_name",
    "user_dirs",
]

#: The folder name used below every base directory.
APP_DIR_NAME: Final = "citeproof"

SystemName = Literal["linux", "macos", "windows", "other"]


def system_name(platform_id: str) -> SystemName:
    """Map a ``sys.platform`` value to the operating system family."""
    if platform_id.startswith("linux"):
        return "linux"
    if platform_id == "darwin":
        return "macos"
    if platform_id == "win32":
        return "windows"
    return "other"  # including cygwin and msys, whose paths are POSIX paths


def is_absolute_for(path: str, system: SystemName) -> bool:
    """Whether ``path`` is absolute on ``system`` (``C:\\x`` on Windows, ``/x`` elsewhere)."""
    if not path:
        return False
    flavour: PurePath = PureWindowsPath(path) if system == "windows" else PurePosixPath(path)
    return flavour.is_absolute()


@dataclass(frozen=True, slots=True)
class UserDirs:
    """The three per-user directories (already including the ``citeproof`` folder)."""

    system: SystemName
    config: Path | None
    cache: Path | None
    data: Path | None

    @property
    def config_file(self) -> Path | None:
        """The user configuration file ``<config>/config.toml``."""
        return None if self.config is None else self.config / "config.toml"

    @property
    def store_file(self) -> Path | None:
        """The user store ``<cache>/store.sqlite`` (cache, evidence, snapshots, datasets)."""
        return None if self.cache is None else self.cache / "store.sqlite"


def _home(env: Mapping[str, str], system: SystemName, home: Path | None) -> Path | None:
    names = ("USERPROFILE", "HOME") if system == "windows" else ("HOME",)
    for name in names:
        value = env.get(name, "")
        if is_absolute_for(value, system):
            return Path(value)
    return home


def _xdg(env: Mapping[str, str], name: str, system: SystemName) -> Path | None:
    value = env.get(name, "")
    return Path(value) / APP_DIR_NAME if is_absolute_for(value, system) else None


def _env_dir(env: Mapping[str, str], name: str, system: SystemName) -> Path | None:
    value = env.get(name, "")
    return Path(value) if is_absolute_for(value, system) else None


def _under(base: Path | None, *parts: str) -> Path | None:
    return None if base is None else base.joinpath(*parts)


def user_dirs(env: Mapping[str, str], system: SystemName, home: Path | None = None) -> UserDirs:
    """Resolve the per-user directories (see the module docstring for the rules)."""
    h = _home(env, system, home)
    if system == "macos":
        support = _under(h, "Library", "Application Support", APP_DIR_NAME)
        config, cache, data = support, _under(h, "Library", "Caches", APP_DIR_NAME), support
    elif system == "windows":
        roaming = _env_dir(env, "APPDATA", system) or _under(h, "AppData", "Roaming")
        local = _env_dir(env, "LOCALAPPDATA", system) or _under(h, "AppData", "Local")
        config = _under(roaming, APP_DIR_NAME)
        cache = _under(local, APP_DIR_NAME, "Cache")
        data = _under(local, APP_DIR_NAME)
    else:
        config = _under(h, ".config", APP_DIR_NAME)
        cache = _under(h, ".cache", APP_DIR_NAME)
        data = _under(h, ".local", "share", APP_DIR_NAME)
    return UserDirs(
        system=system,
        config=_xdg(env, "XDG_CONFIG_HOME", system) or config,
        cache=_xdg(env, "XDG_CACHE_HOME", system) or cache,
        data=_xdg(env, "XDG_DATA_HOME", system) or data,
    )
