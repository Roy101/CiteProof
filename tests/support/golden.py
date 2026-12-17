"""Golden-file comparison: exact bytes, a readable unified diff, and an update mode.

Usage::

    from tests.support.golden import assert_golden

    def test_report(tmp_path):
        assert_golden(render_report(...), GOLDEN_DIR / "expected" / "report.json")

Comparison is byte for byte. On a mismatch the failure message shows a unified diff of
the text (decoded as UTF-8 with backslash escapes for invalid bytes) and both SHA-256
hashes; binary content that does not decode as text is summarized instead of diffed.

``CITEPROOF_UPDATE_GOLDEN=1`` rewrites the expected file (creating parent directories)
and the assertion passes. A missing expected file without the update flag fails and
says how to create it. Every golden update must be reviewed as a diff and explained in
the change description.
"""

from __future__ import annotations

import difflib
import hashlib
import os
from pathlib import Path

__all__ = ["UPDATE_ENV", "GoldenMismatch", "assert_golden", "golden_diff", "update_mode"]

UPDATE_ENV = "CITEPROOF_UPDATE_GOLDEN"
_MAX_DIFF_LINES = 200


class GoldenMismatch(AssertionError):
    """Raised when actual bytes differ from the committed golden file (or it is missing)."""


def update_mode() -> bool:
    """True iff ``CITEPROOF_UPDATE_GOLDEN=1``."""
    return os.environ.get(UPDATE_ENV) == "1"


def _as_bytes(actual: bytes | str) -> bytes:
    return actual.encode("utf-8") if isinstance(actual, str) else actual


def _looks_binary(data: bytes) -> bool:
    if b"\x00" in data:
        return True
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return True
    return False


def _display_lines(data: bytes) -> list[str]:
    """Text lines for diffing, with invisible differences made visible as ASCII markers."""
    out: list[str] = []
    for line in data.decode("utf-8").splitlines(keepends=True):
        if line.endswith("\r\n"):
            body, marker = line[:-2], " [CRLF]"
        elif line.endswith(("\n", "\r", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029")):
            body, marker = line[:-1], "" if line.endswith("\n") else f" [line break {ord(line[-1]):#x}]"
        else:
            body, marker = line, " [no newline at end]"
        if body != body.rstrip(" \t"):
            marker += " [trailing whitespace]"
        out.append(body + marker + "\n")
    return out


def golden_diff(
    expected: bytes, actual: bytes, *, name: str = "golden", max_lines: int = _MAX_DIFF_LINES
) -> str:
    """A unified diff (expected -> actual) of two byte strings, or a summary for binary data.

    Lines keep their endings, and a missing final newline is marked, so whitespace-only and
    line-ending differences remain visible. The diff is truncated after ``max_lines`` lines.
    """
    sha_e = hashlib.sha256(expected).hexdigest()
    sha_a = hashlib.sha256(actual).hexdigest()
    header = (
        f"expected sha256 {sha_e} ({len(expected)} bytes)\nactual   sha256 {sha_a} ({len(actual)} bytes)\n"
    )
    if expected == actual:
        return header + "(identical)\n"
    if _looks_binary(expected) or _looks_binary(actual):
        prefix = 0
        for x, y in zip(expected, actual, strict=False):
            if x != y:
                break
            prefix += 1
        return header + f"binary content differs; first difference at byte offset {prefix}\n"

    diff = list(
        difflib.unified_diff(
            _display_lines(expected), _display_lines(actual), f"{name} (expected)", f"{name} (actual)"
        )
    )
    if len(diff) > max_lines:
        omitted = len(diff) - max_lines
        diff = [*diff[:max_lines], f"... {omitted} more diff lines omitted\n"]
    return header + "".join(diff)


def assert_golden(actual: bytes | str, expected_path: Path) -> None:
    """Assert ``actual`` equals the bytes of ``expected_path``; rewrite it in update mode.

    ``str`` input is encoded as UTF-8 (no newline translation); pass ``bytes`` for exports.
    """
    data = _as_bytes(actual)
    path = Path(expected_path)
    if update_mode():
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists() or path.read_bytes() != data:
            path.write_bytes(data)
        return
    if not path.exists():
        raise GoldenMismatch(
            f"golden file {path} does not exist; create it with {UPDATE_ENV}=1 and review the result"
        )
    expected = path.read_bytes()
    if expected != data:
        raise GoldenMismatch(
            f"output differs from golden file {path} "
            f"(re-run with {UPDATE_ENV}=1 to accept, then review the diff):\n"
            + golden_diff(expected, data, name=path.name)
        )
