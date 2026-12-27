"""Unified diffs for corrected .bib and migrated .tex files.

The output is the standard ``diff -u`` format with ``a/`` and ``b/`` project-relative file
names and no timestamps, so ``patch -p1`` (and ``git apply``) applies it from the project
root. Diffs are computed on bytes, line by line (a line ends at ``\\n``; a ``\\r\\n`` ending
stays part of the line), so the file encoding is never re-interpreted and every byte of the
original is reproduced. A last line without a line break carries the
``\\ No newline at end of file`` marker that ``patch`` expects.

The tools that apply the diff must not translate line endings either. On Windows, GNU
``patch`` needs ``--binary`` for files with ``\\r\\n`` endings, and ``git apply`` converts
the patched files to ``\\r\\n`` when ``core.autocrlf`` is set
(``git -c core.autocrlf=false apply`` keeps the bytes).

:func:`diff_report` prefixes the per-file diffs with a header comment (``#`` lines) that
identifies the run: result hash, config hash, rules hash, state hashes, style hash, snapshot
id, ``as_of_date`` and software versions. ``patch`` and ``git apply`` skip such leading text.
When the diff adds fields an entry lacked (fills, :func:`added_fields`), the header lists each
one with the registry it was taken from, so that the added values are checked.
"""

from __future__ import annotations

import difflib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final

from citeproof.model.correction import Correction
from citeproof.model.enums import CorrectionKind
from citeproof.model.manifest import RunManifest
from citeproof.report.csv_report import manifest_header

__all__ = ["ADDED_FIELDS_TITLE", "FileChange", "added_fields", "diff_report", "file_label", "unified_diff"]

#: First header line of the list of added fields.
ADDED_FIELDS_TITLE: Final = "added fields (from the registry record; check them):"

_NO_NEWLINE: Final = b"\\ No newline at end of file\n"
_QUOTE_ESCAPES: Final = {'"': '\\"', "\\": "\\\\", "\t": "\\t", "\n": "\\n", "\r": "\\r"}


@dataclass(frozen=True, slots=True)
class FileChange:
    """One file: its project-relative POSIX path and its bytes before and after the change."""

    path: str
    before: bytes
    after: bytes

    def __post_init__(self) -> None:
        _check_path(self.path)

    @property
    def changed(self) -> bool:
        return self.before != self.after


def _check_path(path: str) -> None:
    if not path or path.startswith("/") or "\\" in path or (len(path) > 1 and path[1] == ":"):
        raise ValueError(f"diff paths must be project-relative POSIX paths, got {path!r}")
    if any(part in ("", ".", "..") for part in path.split("/")):
        raise ValueError(f"diff paths must not contain empty, '.' or '..' segments, got {path!r}")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in path if ch != "\t"):
        raise ValueError(f"diff paths must not contain control characters, got {path!r}")


def file_label(prefix: str, path: str) -> str:
    """The ``---``/``+++`` file name as ``git`` writes it.

    A name with a double quote, backslash or tab is C-quoted (``"a/x\\"y"``); a name with a
    space gets a trailing tab so that ``patch`` reads the whole name.
    """
    name = f"{prefix}/{path}"
    if any(ch in _QUOTE_ESCAPES for ch in name):
        return '"' + "".join(_QUOTE_ESCAPES.get(ch, ch) for ch in name) + '"'
    if " " in name:
        return name + "\t"
    return name


def _lines(data: bytes) -> list[bytes]:
    """Lines split at ``\\n`` only, each keeping its terminator."""
    parts = data.split(b"\n")
    out = [p + b"\n" for p in parts[:-1]]
    if parts[-1]:
        out.append(parts[-1])
    return out


def unified_diff(before: bytes, after: bytes, path: str, *, context_lines: int = 3) -> bytes:
    """A unified diff of one file (empty when the bytes are equal)."""
    _check_path(path)
    if context_lines < 0:
        raise ValueError("context_lines must be >= 0")
    if before == after:
        return b""
    a, b = _lines(before), _lines(after)
    old = file_label("a", path).encode("utf-8")
    new = file_label("b", path).encode("utf-8")
    out: list[bytes] = []
    for n, line in enumerate(
        difflib.diff_bytes(difflib.unified_diff, a, b, old, new, n=context_lines, lineterm=b"\n")
    ):
        if n < 2:
            # difflib writes the label and an empty date column ("--- a/x\n"); keep the label as is
            out.append(line)
        elif line.endswith(b"\n"):
            out.append(line)
        else:
            out.append(line + b"\n" + _NO_NEWLINE)
    return b"".join(out)


def _header(manifest: RunManifest) -> bytes:
    lines = ["# citeproof unified diff"]
    lines.extend(f"# {key}: {value}" for key, value in manifest_header(manifest))
    return ("\n".join(lines) + "\n").encode("utf-8")


def added_fields(corrections: Iterable[Correction], applied: Iterable[str]) -> tuple[str, ...]:
    """Header lines for the fills among the ``applied`` correction ids: the title, then
    ``key.field = value  (from <registry>, evidence <id12>)`` per fill, sorted by key and field.
    Empty when no fill is written."""
    wanted = set(applied)
    rows: list[tuple[str, str, str]] = []
    for c in corrections:
        if c.kind is not CorrectionKind.FILL or c.correction_id not in wanted:
            continue
        d = c.diffs[0]
        ref = d.evidence[0]
        name = d.key or d.record_id
        line = f"  {name}.{d.field} = {d.after}  (from {ref.provider}, evidence {ref.evidence_id[:12]})"
        rows.append((name, d.field, _one_line(line)))
    if not rows:
        return ()
    return (ADDED_FIELDS_TITLE, *(line for _, _, line in sorted(rows)))


def _one_line(text: str) -> str:
    return " ".join(text.replace("\r", " ").split("\n")).replace("\t", " ")


def diff_report(
    changes: Iterable[FileChange],
    manifest: RunManifest | None = None,
    *,
    context_lines: int = 3,
    notes: Sequence[str] = (),
) -> bytes:
    """The diffs of several files in path order, after the run header when a manifest is given.
    ``notes`` are further header lines (the added fields of :func:`added_fields`).

    Unchanged files contribute nothing. Two changes for the same path are an error.
    """
    items = sorted(changes, key=lambda c: c.path)
    seen = [c.path for c in items]
    if len(set(seen)) != len(seen):
        raise ValueError("each path may appear only once in a diff")
    body = b"".join(unified_diff(c.before, c.after, c.path, context_lines=context_lines) for c in items)
    head = _header(manifest) if manifest is not None else b""
    if notes:
        head += "".join(f"# {_one_line(n)}\n" for n in notes).encode("utf-8")
    return head + body
