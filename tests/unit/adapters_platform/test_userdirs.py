"""Per-user directories on Linux, macOS and Windows (pure rules, any host)."""

from __future__ import annotations

from pathlib import Path

import pytest

from citeproof.config.userdirs import is_absolute_for, system_name, user_dirs


@pytest.mark.parametrize(
    ("platform_id", "expected"),
    [
        ("linux", "linux"),
        ("linux2", "linux"),
        ("darwin", "macos"),
        ("win32", "windows"),
        ("cygwin", "other"),
        ("freebsd14", "other"),
        ("emscripten", "other"),
    ],
)
def test_system_name(platform_id: str, expected: str) -> None:
    assert system_name(platform_id) == expected


def test_absolute_paths_per_system() -> None:
    assert is_absolute_for("/home/a", "linux")
    assert not is_absolute_for("rel/dir", "linux")
    assert not is_absolute_for("", "linux")
    assert is_absolute_for("C:\\Users\\a", "windows")
    assert is_absolute_for("\\\\server\\share\\x", "windows")
    assert not is_absolute_for("/home/a", "windows")  # no drive: not absolute on Windows
    assert not is_absolute_for("C:\\Users\\a", "macos")


def test_linux_defaults() -> None:
    dirs = user_dirs({"HOME": "/home/ann"}, "linux")
    assert dirs.config == Path("/home/ann/.config/citeproof")
    assert dirs.cache == Path("/home/ann/.cache/citeproof")
    assert dirs.data == Path("/home/ann/.local/share/citeproof")
    assert dirs.config_file == Path("/home/ann/.config/citeproof/config.toml")
    assert dirs.store_file == Path("/home/ann/.cache/citeproof/store.sqlite")


def test_other_systems_use_the_linux_layout() -> None:
    assert user_dirs({"HOME": "/u"}, "other") == user_dirs({"HOME": "/u"}, "linux").__class__(
        system="other",
        config=Path("/u/.config/citeproof"),
        cache=Path("/u/.cache/citeproof"),
        data=Path("/u/.local/share/citeproof"),
    )


def test_macos_defaults() -> None:
    dirs = user_dirs({"HOME": "/Users/ann"}, "macos")
    assert dirs.config == Path("/Users/ann/Library/Application Support/citeproof")
    assert dirs.data == dirs.config
    assert dirs.cache == Path("/Users/ann/Library/Caches/citeproof")
    assert dirs.config_file == Path("/Users/ann/Library/Application Support/citeproof/config.toml")


def test_windows_defaults_from_appdata() -> None:
    env = {
        "USERPROFILE": "C:\\Users\\ann",
        "APPDATA": "C:\\Users\\ann\\AppData\\Roaming",
        "LOCALAPPDATA": "C:\\Users\\ann\\AppData\\Local",
    }
    dirs = user_dirs(env, "windows")
    assert dirs.config == Path("C:\\Users\\ann\\AppData\\Roaming") / "citeproof"
    assert dirs.cache == Path("C:\\Users\\ann\\AppData\\Local") / "citeproof" / "Cache"
    assert dirs.data == Path("C:\\Users\\ann\\AppData\\Local") / "citeproof"
    assert dirs.store_file == Path("C:\\Users\\ann\\AppData\\Local") / "citeproof" / "Cache" / "store.sqlite"


def test_windows_falls_back_to_the_profile_directory() -> None:
    dirs = user_dirs({"USERPROFILE": "D:\\home\\bob", "HOME": "/ignored"}, "windows")
    assert dirs.config == Path("D:\\home\\bob") / "AppData" / "Roaming" / "citeproof"
    assert dirs.cache == Path("D:\\home\\bob") / "AppData" / "Local" / "citeproof" / "Cache"
    # a relative APPDATA is not trusted
    rel = user_dirs({"USERPROFILE": "D:\\home\\bob", "APPDATA": "Roaming"}, "windows")
    assert rel.config == dirs.config


def test_xdg_overrides_win_on_every_system() -> None:
    for system, root in (("linux", "/x"), ("macos", "/x"), ("windows", "C:\\x")):
        env = {
            "HOME": "/home/a",
            "USERPROFILE": "C:\\Users\\a",
            "XDG_CONFIG_HOME": f"{root}cfg",
            "XDG_CACHE_HOME": f"{root}cache",
            "XDG_DATA_HOME": f"{root}data",
        }
        dirs = user_dirs(env, system)  # type: ignore[arg-type]
        assert dirs.config == Path(f"{root}cfg") / "citeproof"
        assert dirs.cache == Path(f"{root}cache") / "citeproof"
        assert dirs.data == Path(f"{root}data") / "citeproof"


def test_relative_xdg_is_ignored() -> None:
    dirs = user_dirs({"HOME": "/h", "XDG_CONFIG_HOME": "rel", "XDG_CACHE_HOME": "./c"}, "linux")
    assert dirs.config == Path("/h/.config/citeproof")
    assert dirs.cache == Path("/h/.cache/citeproof")


def test_home_argument_is_the_fallback_and_none_without_any_home() -> None:
    assert user_dirs({}, "linux", Path("/fallback")).config == Path("/fallback/.config/citeproof")
    assert user_dirs({"HOME": "/env"}, "linux", Path("/fallback")).config == Path("/env/.config/citeproof")
    nothing = user_dirs({}, "linux", None)
    assert (nothing.config, nothing.cache, nothing.data) == (None, None, None)
    assert nothing.config_file is None
    assert nothing.store_file is None
    # XDG alone is enough even without a home directory
    assert user_dirs({"XDG_CACHE_HOME": "/c"}, "macos", None).store_file == Path("/c/citeproof/store.sqlite")
