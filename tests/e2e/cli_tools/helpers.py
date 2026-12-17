"""Shared helpers of the extraction, correction, duplicate, key-migration and rendering command
tests: project copies, output listings, diff handling and a strict unified-diff applier."""

from __future__ import annotations

import re
from pathlib import Path

from tests.e2e.cli_core.helpers import Completed, isolated_env, run_cli
from tests.integration.report_stage.helpers import copy_project, tree

__all__ = [
    "EXPECTED",
    "GOLDEN",
    "ROOT",
    "Completed",
    "apply_diff",
    "copy_project",
    "diff_body",
    "isolated_env",
    "outputs",
    "run_cli",
    "split_diff",
    "tree",
]

ROOT = Path(__file__).resolve().parents[3]
GOLDEN = ROOT / "tests" / "golden"
EXPECTED = Path(__file__).resolve().parent / "expected"

_HUNK = re.compile(rb"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def outputs(directory: Path) -> dict[str, bytes]:
    """Every file below ``directory`` (relative POSIX path -> bytes)."""
    if not directory.is_dir():
        return {}
    return {
        p.relative_to(directory).as_posix(): p.read_bytes()
        for p in sorted(directory.rglob("*"))
        if p.is_file()
    }


def diff_body(diff: bytes) -> bytes:
    """A diff without its ``#`` run header (which records software versions)."""
    lines = diff.splitlines(keepends=True)
    i = 0
    while i < len(lines) and lines[i].startswith(b"#"):
        i += 1
    return b"".join(lines[i:])


def split_diff(diff: bytes) -> dict[str, bytes]:
    """The per-file parts of a multi-file unified diff (path -> part, ``--- a/`` line first)."""
    body = diff_body(diff)
    parts: dict[str, bytes] = {}
    starts = [m.start() for m in re.finditer(rb"^--- a/", body, flags=re.MULTILINE)]
    for n, start in enumerate(starts):
        end = starts[n + 1] if n + 1 < len(starts) else len(body)
        part = body[start:end]
        path = part.split(b"\n", 1)[0][len(b"--- a/") :].decode("utf-8").rstrip("\t")
        parts[path] = part
    return parts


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
