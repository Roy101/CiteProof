"""Golden-file helper: exact comparison, readable diffs and update mode."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.support.golden import UPDATE_ENV, GoldenMismatch, assert_golden, golden_diff, update_mode


@pytest.fixture(autouse=True)
def _no_update(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(UPDATE_ENV, raising=False)


def test_equal_bytes_pass(tmp_path: Path) -> None:
    p = tmp_path / "expected.json"
    p.write_bytes(b'{"a":1}\n')
    assert_golden(b'{"a":1}\n', p)
    assert_golden('{"a":1}\n', p)


def test_mismatch_shows_unified_diff(tmp_path: Path) -> None:
    p = tmp_path / "report.csv"
    p.write_bytes(b"key,verdict\nhe2016,verified\nsmith2020,unresolved\n")
    with pytest.raises(GoldenMismatch) as info:
        assert_golden(b"key,verdict\nhe2016,verified\nsmith2020,likely_fabricated\n", p)
    msg = str(info.value)
    assert f"{UPDATE_ENV}=1" in msg
    assert "--- report.csv (expected)" in msg and "+++ report.csv (actual)" in msg
    assert "-smith2020,unresolved\n" in msg and "+smith2020,likely_fabricated\n" in msg
    assert " he2016,verified\n" in msg  # context line
    assert "expected sha256" in msg and "actual   sha256" in msg


def test_invisible_differences_are_visible() -> None:
    diff = golden_diff(b"a\nb\n", b"a\r\nb")
    assert "+a [CRLF]" in diff and "+b [no newline at end]" in diff
    diff = golden_diff(b"x\n", b"x \n")
    assert "+x  [trailing whitespace]" in diff
    assert golden_diff(b"same", b"same").endswith("(identical)\n")


def test_binary_content_is_summarized() -> None:
    diff = golden_diff(b"%PDF\x00\x01\x02", b"%PDF\x00\x01\x03")
    assert "binary content differs; first difference at byte offset 6" in diff
    assert "binary" in golden_diff(b"\xff\xfe", b"text")


def test_long_diffs_are_truncated() -> None:
    a = b"".join(b"line %d\n" % i for i in range(500))
    b = b"".join(b"LINE %d\n" % i for i in range(500))
    diff = golden_diff(a, b, max_lines=50)
    assert "more diff lines omitted" in diff
    assert diff.count("\n") < 60


def test_missing_golden_file_fails_with_hint(tmp_path: Path) -> None:
    with pytest.raises(GoldenMismatch, match="does not exist; create it with CITEPROOF_UPDATE_GOLDEN=1"):
        assert_golden(b"x", tmp_path / "missing.txt")


def test_update_mode_rewrites(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(UPDATE_ENV, "1")
    assert update_mode()
    p = tmp_path / "expected" / "deep" / "out.sarif"
    assert_golden(b"new\n", p)  # creates directories
    assert p.read_bytes() == b"new\n"
    before = p.stat().st_mtime_ns
    assert_golden(b"new\n", p)  # unchanged content is not rewritten
    assert p.stat().st_mtime_ns == before
    assert_golden("changed\n", p)
    assert p.read_bytes() == b"changed\n"
    monkeypatch.setenv(UPDATE_ENV, "yes")
    assert not update_mode()
    with pytest.raises(GoldenMismatch):
        assert_golden(b"other\n", p)
