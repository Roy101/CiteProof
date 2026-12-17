"""adapters.fs.outputs: atomic writes that never leave the output directory ."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from citeproof.adapters.fs.outputs import FILE_MODE, OutputDir, check_relative_path
from citeproof.errors import StorageError, UsageError


def test_write_creates_dirs_and_content(tmp_path: Path) -> None:
    out = OutputDir(tmp_path / "out")
    target = out.write_bytes("reports/run/report.json", b"{}\n")
    assert target == (tmp_path / "out" / "reports" / "run" / "report.json").resolve()
    assert target.read_bytes() == b"{}\n"
    if os.name != "nt":  # Windows has no mode bits beyond read-only
        assert stat.S_IMODE(target.stat().st_mode) == FILE_MODE
    assert out.base == (tmp_path / "out").resolve()


def test_overwrite_is_atomic_and_leaves_no_temp_files(tmp_path: Path) -> None:
    out = OutputDir(tmp_path)
    out.write_bytes("a.txt", b"one")
    inode_before = (tmp_path / "a.txt").stat().st_ino
    out.write_bytes("a.txt", b"two")
    assert (tmp_path / "a.txt").read_bytes() == b"two"
    assert (tmp_path / "a.txt").stat().st_ino != inode_before  # replaced by rename, not rewritten
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.txt"]


def test_write_text_preserves_newlines_and_surrogates(tmp_path: Path) -> None:
    out = OutputDir(tmp_path)
    out.write_text("x.bib", "a\r\nb\n\udcff")
    assert (tmp_path / "x.bib").read_bytes() == b"a\r\nb\n\xff"
    out.write_text("y.bib", "M\u00fcller", encoding="latin-1")
    assert (tmp_path / "y.bib").read_bytes() == b"M\xfcller"


def test_write_many_sorted(tmp_path: Path) -> None:
    out = OutputDir(tmp_path)
    paths = out.write_many({"b.csv": b"b", "a.json": b"a", "d/c.sarif": b"c"})
    assert [p.name for p in paths] == ["a.json", "b.csv", "c.sarif"]
    with pytest.raises(UsageError):
        out.write_many({"ok.txt": b"x", "../bad": b"y"})
    assert not (tmp_path / "ok.txt").exists()  # validated before writing anything


@pytest.mark.parametrize(
    "rel",
    ["", "/etc/passwd", "../x", "a/../../x", "a/./b", "a//b", "a\\b", "C:/x", "trailing/", ".", "a\x00b"],
)
def test_invalid_relative_paths(tmp_path: Path, rel: str) -> None:
    with pytest.raises(UsageError):
        check_relative_path(rel)
    with pytest.raises(UsageError):
        OutputDir(tmp_path / "out").write_bytes(rel, b"x")
    assert not (tmp_path / "x").exists()


@pytest.mark.posix
def test_symlinked_subdir_escape_refused(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    base = tmp_path / "out"
    base.mkdir()
    (base / "link").symlink_to(outside, target_is_directory=True)
    out = OutputDir(base)
    with pytest.raises(UsageError, match="escapes the output directory"):
        out.write_bytes("link/report.json", b"x")
    with pytest.raises(UsageError, match="escapes the output directory"):
        out.write_bytes("link/deeper/report.json", b"x")
    assert list(outside.iterdir()) == []


@pytest.mark.posix
def test_symlink_target_not_replaced(tmp_path: Path) -> None:
    victim = tmp_path / "victim.txt"
    victim.write_bytes(b"keep")
    base = tmp_path / "out"
    base.mkdir()
    (base / "report.json").symlink_to(victim)
    with pytest.raises(UsageError, match="not a regular file"):
        OutputDir(base).write_bytes("report.json", b"overwrite")
    assert victim.read_bytes() == b"keep"
    (base / "dir.json").mkdir()
    with pytest.raises(UsageError, match="not a regular file"):
        OutputDir(base).write_bytes("dir.json", b"x")


@pytest.mark.posix
def test_dangling_symlink_parent_refused(tmp_path: Path) -> None:
    base = tmp_path / "out"
    base.mkdir()
    (base / "d").symlink_to(tmp_path / "nonexistent")
    with pytest.raises(UsageError):
        OutputDir(base).write_bytes("d/x.json", b"x")
    assert not (tmp_path / "nonexistent").exists()


def test_file_in_place_of_directory(tmp_path: Path) -> None:
    out = OutputDir(tmp_path)
    out.write_bytes("f", b"x")
    with pytest.raises(UsageError, match="not a directory"):
        out.write_bytes("f/x.json", b"y")


@pytest.mark.posix
def test_symlinked_base_dir_is_fine(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "alias").symlink_to(real, target_is_directory=True)
    out = OutputDir(tmp_path / "alias")
    out.write_bytes("r.json", b"1")
    assert (real / "r.json").read_bytes() == b"1"


def test_base_errors(tmp_path: Path) -> None:
    f = tmp_path / "file"
    f.write_bytes(b"")
    with pytest.raises((UsageError, StorageError)):
        OutputDir(f)
    with pytest.raises(StorageError):
        OutputDir(tmp_path / "missing", create=False)


@pytest.mark.posix
@pytest.mark.skipif(getattr(os, "geteuid", lambda: -1)() == 0, reason="root ignores directory permissions")
def test_os_failure_is_storage_error_and_cleans_up(tmp_path: Path) -> None:
    base = tmp_path / "ro"
    base.mkdir()
    out = OutputDir(base)
    out.write_bytes("a.txt", b"one")
    base.chmod(0o500)
    try:
        with pytest.raises(StorageError, match="cannot write output"):
            out.write_bytes("a.txt", b"two")
    finally:
        base.chmod(0o700)
    assert (base / "a.txt").read_bytes() == b"one"
    assert sorted(p.name for p in base.iterdir()) == ["a.txt"]


def test_failed_rename_removes_temp_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = OutputDir(tmp_path)
    out.write_bytes("a.txt", b"one")

    def boom(src: str, dst: str) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(StorageError, match="No space left"):
        out.write_bytes("a.txt", b"two")
    monkeypatch.undo()
    assert (tmp_path / "a.txt").read_bytes() == b"one"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.txt"]
