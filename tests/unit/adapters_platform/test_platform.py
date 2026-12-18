"""Platform probes in adapters.platform, with the operating system patched."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from citeproof.adapters import platform as plat
from citeproof.adapters.storage.sqlite import default_user_store_path
from citeproof.api.app import default_workspace
from citeproof.config.loader import default_user_config_path, load_config
from citeproof.errors import StorageError
from citeproof.providers.registry import builtin_names

WIN_ENV = {
    "USERPROFILE": "C:\\Users\\ann",
    "APPDATA": "C:\\Users\\ann\\AppData\\Roaming",
    "LOCALAPPDATA": "C:\\Users\\ann\\AppData\\Local",
}


@pytest.mark.parametrize(
    ("platform_id", "expected"), [("linux", "linux"), ("darwin", "macos"), ("win32", "windows")]
)
def test_current_system_follows_sys_platform(
    monkeypatch: pytest.MonkeyPatch, platform_id: str, expected: str
) -> None:
    monkeypatch.setattr(sys, "platform", platform_id)
    assert plat.current_system() == expected


def test_describe_names_system_and_python() -> None:
    text = plat.describe("windows")
    assert text.startswith("windows ")
    assert f"Python {sys.version_info.major}.{sys.version_info.minor}." in text


def test_user_paths_per_system() -> None:
    linux = {"HOME": "/home/ann"}
    assert plat.user_config_file(linux, system="linux") == Path("/home/ann/.config/citeproof/config.toml")
    assert plat.user_store_file(linux, system="linux") == Path("/home/ann/.cache/citeproof/store.sqlite")
    assert plat.user_data_dir(linux, system="linux") == Path("/home/ann/.local/share/citeproof")
    mac = {"HOME": "/Users/ann"}
    assert plat.user_store_file(mac, system="macos") == Path(
        "/Users/ann/Library/Caches/citeproof/store.sqlite"
    )
    assert plat.user_config_file(WIN_ENV, system="windows") == (
        Path("C:\\Users\\ann\\AppData\\Roaming") / "citeproof" / "config.toml"
    )


def test_running_system_is_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    assert plat.user_data_dir({"HOME": "/Users/ann"}) == Path(
        "/Users/ann/Library/Application Support/citeproof"
    )
    monkeypatch.setattr(sys, "platform", "win32")
    assert plat.user_data_dir(WIN_ENV) == Path("C:\\Users\\ann\\AppData\\Local") / "citeproof"


def test_loader_store_and_workspace_follow_the_system(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    assert default_user_config_path(WIN_ENV) == Path("C:\\Users\\ann\\AppData\\Roaming") / "citeproof" / (
        "config.toml"
    )
    assert default_user_store_path(WIN_ENV) == (
        Path("C:\\Users\\ann\\AppData\\Local") / "citeproof" / "Cache" / "store.sqlite"
    )
    assert default_workspace(WIN_ENV) == Path("C:\\Users\\ann\\AppData\\Local") / "citeproof" / "projects"
    monkeypatch.setattr(sys, "platform", "darwin")
    mac = {"HOME": "/Users/ann"}
    assert default_user_config_path(mac) == Path(
        "/Users/ann/Library/Application Support/citeproof/config.toml"
    )
    assert default_user_store_path(mac) == Path("/Users/ann/Library/Caches/citeproof/store.sqlite")
    assert default_workspace(mac) == Path("/Users/ann/Library/Application Support/citeproof/projects")
    # an explicit system wins over the running one
    assert default_user_config_path({"HOME": "/h"}, system="linux") == Path(
        "/h/.config/citeproof/config.toml"
    )
    assert default_workspace({"HOME": "/h"}, system="linux") == Path("/h/.local/share/citeproof/projects")


def test_store_home_argument_wins_over_environment() -> None:
    got = default_user_store_path({"HOME": "/env"}, home=Path("/arg"), system="linux")
    assert got == Path("/arg/.cache/citeproof/store.sqlite")


def test_store_without_any_home_is_a_storage_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_home() -> Path:
        raise RuntimeError("no home")

    monkeypatch.setattr(Path, "home", staticmethod(no_home))
    with pytest.raises(StorageError, match="no home directory"):
        default_user_store_path({}, system="linux")
    assert default_user_config_path({}, system="linux") is None


def test_macos_user_file_is_read_by_the_loader(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    home = tmp_path / "home"
    cfg = home / "Library" / "Application Support" / "citeproof" / "config.toml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text("[cache]\nttl_days = 3\n", encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()
    # On a Windows host tmp_path is "C:\...", which is not an absolute macOS path, so HOME is
    # ignored there and the home directory comes from Path.home().
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
    loaded = load_config(project_root=project, known_providers=builtin_names("all"), env={"HOME": str(home)})
    assert loaded.config.cache.ttl_days == 3
    assert "user" in [layer.kind for layer in loaded.layers]


def test_read_flags_include_binary_where_it_exists(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "O_BINARY", 0x8000, raising=False)
    monkeypatch.setattr(os, "O_NOFOLLOW", 0x20000, raising=False)
    monkeypatch.setattr(os, "O_CLOEXEC", 0x80000, raising=False)
    monkeypatch.setattr(os, "O_NONBLOCK", 0x800, raising=False)
    flags = plat.read_flags()
    assert flags & 0x8000 and flags & 0x20000 and flags & 0x80000 and flags & 0x800
    assert not plat.read_flags(nonblocking=False) & 0x800


def test_read_flags_without_posix_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    # Windows has none of these; the flags must still be usable
    for name in ("O_NOFOLLOW", "O_CLOEXEC", "O_NONBLOCK", "O_BINARY"):
        monkeypatch.delattr(os, name, raising=False)
    assert plat.read_flags() == os.O_RDONLY


def test_new_file_flags_include_binary_where_it_exists(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "O_BINARY", 0x8000, raising=False)
    flags = plat.new_file_flags()
    assert flags & 0x8000
    assert flags & os.O_WRONLY and flags & os.O_CREAT and flags & os.O_EXCL
    monkeypatch.delattr(os, "O_BINARY")
    monkeypatch.delattr(os, "O_CLOEXEC", raising=False)
    assert plat.new_file_flags() == os.O_WRONLY | os.O_CREAT | os.O_EXCL


def test_read_input_works_without_posix_flags(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from citeproof.adapters.fs.inputs import read_input

    data = b"@misc{a,\r\n  title = {T}\r\n}\r\n\x1a trailing"
    (tmp_path / "refs.bib").write_bytes(data)
    for name in ("O_NOFOLLOW", "O_CLOEXEC", "O_NONBLOCK"):
        monkeypatch.delattr(os, name, raising=False)
    raw = read_input(tmp_path, "refs.bib")
    assert raw.data == data  # raw bytes: CRLF and Ctrl-Z kept
    assert raw.rel_path == "refs.bib"


def test_permission_and_process_capabilities() -> None:
    assert plat.posix_permissions("linux")
    assert plat.posix_permissions("macos")
    assert not plat.posix_permissions("windows")
    assert not plat.supports_process_groups("windows")
    assert not plat.supports_rlimits("windows")
    if os.name == "posix":
        assert plat.supports_process_groups("linux")
        assert plat.supports_rlimits("linux")


def test_rlimits_unavailable_when_resource_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "resource", None)
    assert not plat.supports_rlimits("linux")
