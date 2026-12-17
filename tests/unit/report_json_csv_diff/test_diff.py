"""Unified diffs: format details, file names, the run header and an exact re-application."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from citeproof.report.diff import FileChange, diff_report, file_label, unified_diff
from tests.unit.report_json_csv_diff.builders import base_report

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "keymigrate"
_HUNK = re.compile(rb"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def apply_diff(original: bytes, diff: bytes) -> bytes:
    """Apply a one-file unified diff strictly (every context and removed line must match)."""
    src = original.split(b"\n")
    src_lines = [line + b"\n" for line in src[:-1]] + ([src[-1]] if src[-1] else [])
    lines = diff.split(b"\n")
    body = [line + b"\n" for line in lines[:-1]]
    assert body[0].startswith(b"--- ") and body[1].startswith(b"+++ ")
    out: list[bytes] = []
    pos = 0
    i = 2
    while i < len(body):
        m = _HUNK.match(body[i])
        assert m, body[i]
        start = int(m.group(1))
        start = start - 1 if int(m.group(2) or 1) else start
        out.extend(src_lines[pos:start])
        pos = start
        i += 1
        while i < len(body) and not body[i].startswith(b"@@"):
            line = body[i]
            no_newline = i + 1 < len(body) and body[i + 1].startswith(b"\\ No newline")
            text = line[1:-1] if no_newline else line[1:]
            if line.startswith((b" ", b"-")):
                assert src_lines[pos] == text, (src_lines[pos], text)
                pos += 1
            if line.startswith((b" ", b"+")):
                out.append(text)
            i += 2 if no_newline else 1
    out.extend(src_lines[pos:])
    return b"".join(out)


class TestUnifiedDiff:
    def test_matches_the_key_migration_fixture(self) -> None:
        before = (FIXTURES / "sample.tex").read_bytes()
        after = (FIXTURES / "sample.expected.tex").read_bytes()
        expected = (FIXTURES / "sample.expected.diff").read_bytes()
        assert unified_diff(before, after, "sample.tex") == expected

    def test_equal_bytes_give_no_diff(self) -> None:
        assert unified_diff(b"a\nb\n", b"a\nb\n", "x.bib") == b""

    def test_git_style_labels_without_timestamps(self) -> None:
        diff = unified_diff(b"a\nb\nc\n", b"a\nB\nc\n", "sub/refs.bib")
        assert diff == b"--- a/sub/refs.bib\n+++ b/sub/refs.bib\n@@ -1,3 +1,3 @@\n a\n-b\n+B\n c\n"

    def test_context_lines(self) -> None:
        before = b"".join(b"%d\n" % n for n in range(20))
        after = before.replace(b"10\n", b"ten\n")
        diff = unified_diff(before, after, "x.tex", context_lines=1)
        assert b"@@ -10,3 +10,3 @@\n 9\n-10\n+ten\n 11\n" in diff
        with pytest.raises(ValueError):
            unified_diff(before, after, "x.tex", context_lines=-1)

    def test_missing_final_newline_is_marked(self) -> None:
        diff = unified_diff(b"a\nb", b"a\nc", "x.bib")
        assert diff.endswith(b"-b\n\\ No newline at end of file\n+c\n\\ No newline at end of file\n")
        assert apply_diff(b"a\nb", diff) == b"a\nc"
        added = unified_diff(b"a", b"a\n", "x.bib")
        assert added == b"--- a/x.bib\n+++ b/x.bib\n@@ -1 +1 @@\n-a\n\\ No newline at end of file\n+a\n"

    def test_crlf_and_non_utf8_bytes_are_kept(self) -> None:
        before = b"@misc{k,\r\n  title = {Caf\xe9},\r\n}\r\n"
        after = before.replace(b"Caf\xe9", b"Caf\xe9s")
        diff = unified_diff(before, after, "latin1.bib")
        assert b"-  title = {Caf\xe9},\r\n+  title = {Caf\xe9s},\r\n" in diff
        assert apply_diff(before, diff) == after

    def test_new_and_emptied_file_contents(self) -> None:
        assert apply_diff(b"", unified_diff(b"", b"x\n", "x.bib")) == b"x\n"
        diff = unified_diff(b"x\ny\n", b"", "x.bib")
        assert b"@@ -1,2 +0,0 @@" in diff
        assert apply_diff(b"x\ny\n", diff) == b""


class TestFileNames:
    def test_plain(self) -> None:
        assert file_label("a", "refs.bib") == "a/refs.bib"

    def test_space_gets_a_trailing_tab(self) -> None:
        assert file_label("b", "my refs.bib") == "b/my refs.bib\t"
        diff = unified_diff(b"a\n", b"b\n", "dir x/my refs.bib")
        assert diff.startswith(b"--- a/dir x/my refs.bib\t\n+++ b/dir x/my refs.bib\t\n")

    def test_quotes_and_backslashes_are_c_quoted(self) -> None:
        assert file_label("a", 'say "hi".bib') == '"a/say \\"hi\\".bib"'

    def test_utf8_names(self) -> None:
        diff = unified_diff(b"a\n", b"b\n", "réf.bib")
        assert diff.startswith("--- a/réf.bib\n".encode())

    @pytest.mark.parametrize(
        "path", ["/etc/passwd", "../x.bib", "a/../x.bib", "C:x.bib", "a\\b.bib", "", "a//b", "./x", "a\nb"]
    )
    def test_rejects_non_project_relative_paths(self, path: str) -> None:
        with pytest.raises(ValueError):
            FileChange(path, b"", b"x")
        with pytest.raises(ValueError):
            unified_diff(b"", b"x", path)


class TestDiffReport:
    def test_header_records_the_run(self) -> None:
        manifest = base_report().manifest
        data = diff_report([FileChange("refs.bib", b"a\n", b"b\n")], manifest)
        header = [line for line in data.decode().splitlines() if line.startswith("#")]
        assert header[0] == "# citeproof unified diff"
        text = "\n".join(header)
        for value in (
            manifest.config_hash,
            manifest.rules_hash,
            manifest.snapshot_id,
            manifest.result_hash,
            manifest.as_of_date,
            manifest.state.suppressions_sha256,
            manifest.state.baseline_sha256,
            manifest.state.approvals_sha256,
            "rapidfuzz==3.14.7",
        ):
            assert value in text
        assert "lab-pc-07" not in data.decode()
        assert data.endswith(b"--- a/refs.bib\n+++ b/refs.bib\n@@ -1 +1 @@\n-a\n+b\n")

    def test_files_in_path_order_unchanged_skipped(self) -> None:
        data = diff_report(
            [
                FileChange("z.tex", b"1\n", b"2\n"),
                FileChange("same.bib", b"s\n", b"s\n"),
                FileChange("a.bib", b"x\n", b"y\n"),
            ]
        )
        labels = [line for line in data.splitlines() if line.startswith(b"--- ")]
        assert labels == [b"--- a/a.bib", b"--- a/z.tex"]
        assert not data.startswith(b"#")

    def test_no_changes(self) -> None:
        assert diff_report([]) == b""
        assert diff_report([FileChange("a.bib", b"x", b"x")], base_report().manifest).startswith(
            b"# citeproof"
        )

    def test_duplicate_paths_are_rejected(self) -> None:
        with pytest.raises(ValueError, match="only once"):
            diff_report([FileChange("a.bib", b"x\n", b"y\n"), FileChange("a.bib", b"x\n", b"z\n")])

    def test_changed(self) -> None:
        assert FileChange("a.bib", b"x", b"y").changed
        assert not FileChange("a.bib", b"x", b"x").changed


_LINE = st.sampled_from([b"a", b"b", b"c", b"", b"@x{k,", b"}", b"\xe9", b"t = {v}"])
_ENDING = st.sampled_from([b"\n", b"\r\n"])


@st.composite
def _files(draw: st.DrawFn) -> bytes:
    lines = draw(st.lists(st.tuples(_LINE, _ENDING), max_size=25))
    data = b"".join(text + end for text, end in lines)
    if draw(st.booleans()) and data:
        data = data.rstrip(b"\r\n") or data
    return data


@settings(max_examples=300, deadline=None)
@given(before=_files(), after=_files(), context=st.integers(min_value=0, max_value=4))
def test_applying_the_diff_reproduces_the_new_bytes(before: bytes, after: bytes, context: int) -> None:
    diff = unified_diff(before, after, "refs.bib", context_lines=context)
    if before == after:
        assert diff == b""
    else:
        assert apply_diff(before, diff) == after
