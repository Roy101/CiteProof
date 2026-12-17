"""Byte-preserving ``.bib`` writer: span edits on the ORIGINAL bytes, never re-serialization.

Every change is a :class:`SpanEdit` (replace ``data[start:end]`` with ``replacement``):

* CHANGE replaces a field's ``value_span`` (delimiters included) with the new raw value;
* REMOVE deletes a field's ``field_span`` plus the comma that separated it (and the whole
  line when the field stood on a line of its own);
* ADD inserts ``name = value`` before the entry's closing delimiter
  (``BibRecord.entry_close_offset``), adding the separating comma when the previous field
  has none and copying the entry's indentation, ``=`` spacing and line ending;
* ``@type`` changes replace the entry type after the ``@``.

:func:`apply_edits` checks that edits do not overlap and copies every other byte
unchanged, so an empty edit set returns the input unchanged (round-trip identity) and
untouched entries, comments, macros, custom fields and brace protection survive byte for
byte. :func:`edits_for_diff` turns a :class:`~citeproof.model.correction.FieldDiff` into
edits after checking that its ``before`` value still matches the file (a stale correction
is refused, never applied to different bytes).

:func:`format_entry` and :func:`format_comment` serialize NEW blocks (records extracted from
a PDF or ``.bbl``, review annotations); they are never used for entries that exist in a
file. Pure: bytes in, bytes out.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from citeproof.formats.bibtex.reader import split_value
from citeproof.model.correction import FieldDiff
from citeproof.model.enums import DiffOp
from citeproof.model.fields import FieldValue
from citeproof.model.record import BibRecord

__all__ = [
    "DuplicateFieldError",
    "SpanEdit",
    "StaleEditError",
    "add_field",
    "apply_edits",
    "apply_field_diffs",
    "brace_value",
    "change_entry_type",
    "change_field",
    "edits_for_diff",
    "format_comment",
    "format_entry",
    "remove_field",
]

_FIELD_NAME: Final = re.compile(r"^[A-Za-z][A-Za-z0-9_\-]*$")
_ENTRY_TYPE: Final = re.compile(r"^[A-Za-z]+$")
_KEY_FORBIDDEN: Final = re.compile(r"[\s,{}()\"#%=\\]")
# bibtexparser (like bibtex) starts a new block at an '@' that begins a line.
_LINE_START_AT: Final = re.compile(r"(?:^|\n)[ \t]*@")
_TYPE_AT: Final = re.compile(rb"@\s*([A-Za-z0-9_]*)")


class StaleEditError(ValueError):
    """The file no longer contains the value an edit was computed for."""


class DuplicateFieldError(ValueError):
    """The entry holds the field more than once (CP-SYN-003): changing or removing one copy
    would leave the other in force, so the edit is refused until the duplicates are resolved."""


@dataclass(frozen=True, slots=True)
class SpanEdit:
    """Replace ``data[start:end]`` with ``replacement`` (``start == end`` inserts)."""

    start: int
    end: int
    replacement: bytes

    def __post_init__(self) -> None:
        if self.start < 0 or self.end < self.start:
            raise ValueError(f"invalid edit span [{self.start}, {self.end})")


def apply_edits(data: bytes, edits: Iterable[SpanEdit]) -> bytes:
    """Apply non-overlapping edits; bytes outside every edited span are copied unchanged.

    Several insertions at the same offset are applied in the given order. An insertion at
    the boundary of a replaced span is allowed; anything else that overlaps raises
    ``ValueError``.
    """
    ordered = sorted(enumerate(edits), key=lambda ie: (ie[1].start, ie[1].end > ie[1].start, ie[0]))
    out: list[bytes] = []
    pos = 0
    for _, e in ordered:
        if e.end > len(data):
            raise ValueError(f"edit [{e.start}, {e.end}) is outside the {len(data)}-byte input")
        if e.start < pos:
            raise ValueError(f"edit [{e.start}, {e.end}) overlaps a previous edit ending at {pos}")
        out.append(data[pos : e.start])
        out.append(e.replacement)
        pos = e.end
    out.append(data[pos:])
    return b"".join(out)


def _encode(text: str, encoding: str) -> bytes:
    try:
        return text.encode(encoding)
    except UnicodeEncodeError as exc:
        raise ValueError(
            f"the new value cannot be written in the file's encoding {encoding}; LaTeX-encode it first"
        ) from exc


def _check_raw_value(raw: str) -> None:
    if split_value(raw) is None or not _balanced(raw) or _LINE_START_AT.search(raw):
        raise ValueError("the new raw value is not a well-formed BibTeX value (delimiters/braces)")


def _balanced(raw: str) -> bool:
    depth = 0
    for c in raw:
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


def brace_value(text: str) -> str:
    """``{text}``; raises ``ValueError`` if ``text`` has unbalanced braces."""
    if not _balanced(text):
        raise ValueError("unbalanced braces in value")
    return "{" + text + "}"


def _check_spans(field: FieldValue, data: bytes, encoding: str) -> None:
    if field.field_span is None or field.value_span is None or field.raw is None:
        raise ValueError(f"field {field.name!r} has no source spans (not read from this .bib file)")
    if data[field.value_span.start : field.value_span.end] != _encode(field.raw, encoding):
        raise StaleEditError(f"field {field.name!r}: the file bytes do not match the recorded value")


def change_field(
    data: bytes, field: FieldValue, new_raw: str, encoding: str = "utf-8"
) -> tuple[SpanEdit, ...]:
    """CHANGE: replace the value (delimiters included) with ``new_raw`` (e.g. ``{10.1/x}``)."""
    _check_spans(field, data, encoding)
    _check_raw_value(new_raw)
    assert field.value_span is not None
    return (SpanEdit(field.value_span.start, field.value_span.end, _encode(new_raw, encoding)),)


def _skip_back_ws(data: bytes, pos: int, *, newlines: bool) -> int:
    ws = b" \t\r\n" if newlines else b" \t"
    while pos > 0 and data[pos - 1] in ws:
        pos -= 1
    return pos


def _skip_fwd_ws(data: bytes, pos: int, *, newlines: bool) -> int:
    ws = b" \t\r\n" if newlines else b" \t"
    while pos < len(data) and data[pos] in ws:
        pos += 1
    return pos


def _line_start(data: bytes, pos: int) -> int:
    nl = data.rfind(b"\n", 0, pos)
    return nl + 1


def remove_field(data: bytes, field: FieldValue, encoding: str = "utf-8") -> tuple[SpanEdit, ...]:
    """REMOVE: delete ``name = value`` and its separating comma, keeping the entry well formed."""
    _check_spans(field, data, encoding)
    assert field.field_span is not None
    a, b = field.field_span.start, field.field_span.end
    after = _skip_fwd_ws(data, b, newlines=True)
    if after < len(data) and data[after : after + 1] == b",":
        end = after + 1
        line_a = _line_start(data, a)
        own_line = not data[line_a:a].strip(b" \t")
        rest = _skip_fwd_ws(data, end, newlines=False)
        if own_line and data[rest : rest + 1] in (b"\n", b"\r"):
            nl_end = rest + 2 if data[rest : rest + 2] == b"\r\n" else rest + 1
            return (SpanEdit(line_a, nl_end, b""),)
        return (SpanEdit(a, _skip_fwd_ws(data, end, newlines=False), b""),)
    before = _skip_back_ws(data, a, newlines=True)
    if before > 0 and data[before - 1 : before] == b",":
        return (SpanEdit(before - 1, b, b""),)
    return (SpanEdit(a, b, b""),)


def _check_entry(data: bytes, record: BibRecord, encoding: str) -> tuple[int, int]:
    """(start, close) of the record's entry after checking the file still holds its bytes."""
    start, end, close = record.location.byte_start, record.location.byte_end, record.entry_close_offset
    if start is None or end is None or close is None:
        raise ValueError(f"record {record.key!r} has no source spans (not read from this .bib file)")
    if data[start:end] != record.raw_text.encode(encoding, "surrogateescape"):
        raise StaleEditError(f"record {record.key!r}: the file bytes do not match the recorded entry")
    return start, close


def _newline(raw_entry: bytes) -> bytes:
    return b"\r\n" if b"\r\n" in raw_entry else b"\n"


def add_field(
    data: bytes, record: BibRecord, raw_name: str, new_raw: str, encoding: str = "utf-8"
) -> tuple[SpanEdit, ...]:
    """ADD: insert ``raw_name = new_raw`` before the entry's closing delimiter."""
    start, close = _check_entry(data, record, encoding)
    if not _FIELD_NAME.match(raw_name):
        raise ValueError(f"invalid field name {raw_name!r}")
    if raw_name.lower() in record.fields:
        raise ValueError(f"field {raw_name.lower()!r} already exists in {record.key!r}; use CHANGE")
    _check_raw_value(new_raw)
    entry = data[start : close + 1]
    nl = _newline(entry)
    all_fields = [*record.fields.values(), *record.duplicate_fields]
    spanned = [f for f in all_fields if f.field_span is not None and f.value_span is not None]
    last = max(spanned, key=lambda f: f.field_span.end if f.field_span else 0, default=None)
    sep = b" = "
    indent = b"  "
    if last is not None and last.field_span is not None and last.value_span is not None:
        last_name = _encode(last.raw_name or last.name, encoding)
        name_end = last.field_span.start + len(last_name)
        candidate = data[name_end : last.value_span.start]
        if last.value_span.end > last.value_span.start and candidate.strip() == b"=":
            # Copy the spacing around '='; when names are padded to align the values, pad the
            # new name to the same value column.
            before_eq, _, after_eq = candidate.partition(b"=")
            width = len(last_name) + len(before_eq)
            name_bytes = _encode(raw_name, encoding)
            pad = max(width - len(name_bytes), 1) if len(before_eq) > 1 else len(before_eq)
            sep = b" " * pad + b"=" + after_eq
        line_a = _line_start(data, last.field_span.start)
        lead = data[line_a : last.field_span.start]
        if line_a > start and not lead.strip(b" \t"):
            indent = lead
    text = _encode(raw_name, encoding) + sep + _encode(new_raw, encoding)
    content_end = _skip_back_ws(data, close, newlines=True)
    trailing_comma = data[content_end - 1 : content_end] == b","
    multiline = b"\n" in entry
    edits: list[SpanEdit] = []
    if not trailing_comma:
        edits.append(SpanEdit(content_end, content_end, b","))
    if multiline:
        line_ws_start = _skip_back_ws(data, close, newlines=False)
        if data[line_ws_start - 1 : line_ws_start] == b"\n" and line_ws_start > content_end:
            insert = line_ws_start
            payload = indent + text + (b"," if trailing_comma else b"") + nl
        else:
            insert = close
            payload = nl + indent + text + (b"," if trailing_comma else b"") + nl
    else:
        insert = close
        payload = b" " + text + (b"," if trailing_comma else b"")
    edits.append(SpanEdit(insert, insert, payload))
    return tuple(edits)


def change_entry_type(
    data: bytes, record: BibRecord, new_type: str, encoding: str = "utf-8"
) -> tuple[SpanEdit, ...]:
    """Replace the entry type after ``@`` (``@type`` diffs)."""
    if not _ENTRY_TYPE.match(new_type):
        raise ValueError(f"invalid entry type {new_type!r}")
    start, _ = _check_entry(data, record, encoding)
    m = _TYPE_AT.match(data, start)
    if m is None or m.group(1).decode("ascii", "replace") != record.original_entry_type:
        raise StaleEditError(f"record {record.key!r}: the entry type is not where it was recorded")
    return (SpanEdit(m.start(1), m.end(1), new_type.encode("ascii")),)


def edits_for_diff(
    data: bytes, record: BibRecord, diff: FieldDiff, encoding: str = "utf-8"
) -> tuple[SpanEdit, ...]:
    """Edits for one diff on ``record`` (the diff's effective target), checking ``before``."""
    if record.record_id != diff.effective_target:
        raise ValueError(f"diff targets {diff.effective_target}, not {record.record_id}")
    if diff.field == "@type":
        if diff.op is not DiffOp.CHANGE or diff.after is None:
            raise ValueError("the entry type can only be changed")
        if diff.before is not None and diff.before not in (record.original_entry_type, record.entry_type):
            raise StaleEditError(f"record {record.key!r}: entry type differs from the diff's 'before'")
        return change_entry_type(data, record, diff.after, encoding)
    field = record.fields.get(diff.field)
    if diff.op is DiffOp.ADD:
        assert diff.after is not None
        return add_field(data, record, diff.field, diff.after, encoding)
    if field is None:
        raise StaleEditError(f"record {record.key!r} has no field {diff.field!r}")
    if field.raw != diff.before:
        raise StaleEditError(
            f"record {record.key!r}, field {diff.field!r}: value differs from the diff's 'before'"
        )
    copies = 1 + sum(1 for f in record.duplicate_fields if f.name == diff.field)
    if copies > 1:
        raise DuplicateFieldError(
            f"record {record.key!r} has {copies} {diff.field!r} fields; resolve the duplicates first"
        )
    if diff.op is DiffOp.REMOVE:
        return remove_field(data, field, encoding)
    assert diff.after is not None
    return change_field(data, field, diff.after, encoding)


def apply_field_diffs(
    data: bytes,
    records: Mapping[str, BibRecord],
    diffs: Sequence[FieldDiff],
    encoding: str = "utf-8",
) -> bytes:
    """Apply diffs (looked up by their effective target record id) to the original bytes.

    Two diffs touching the same bytes raise ``ValueError`` (overlap); a diff whose
    ``before`` no longer matches raises :class:`StaleEditError`. Nothing else changes.
    """
    edits: list[SpanEdit] = []
    for diff in diffs:
        record = records.get(diff.effective_target)
        if record is None:
            raise ValueError(f"unknown target record {diff.effective_target}")
        edits.extend(edits_for_diff(data, record, diff, encoding))
    return apply_edits(data, edits)


def format_entry(
    entry_type: str,
    key: str,
    fields: Sequence[tuple[str, str]],
    *,
    indent: str = "  ",
    newline: str = "\n",
) -> str:
    """Serialize a NEW entry; ``fields`` are ``(name, raw value)`` pairs in output order.

    Raw values must be complete BibTeX values (``{...}``, ``"..."``, a number or a macro);
    use :func:`brace_value` for plain text.
    """
    if not _ENTRY_TYPE.match(entry_type):
        raise ValueError(f"invalid entry type {entry_type!r}")
    if not key or _KEY_FORBIDDEN.search(key):
        raise ValueError(f"invalid citation key {key!r}")
    lines = [f"@{entry_type}{{{key},"]
    names: set[str] = set()
    for name, raw in fields:
        if not _FIELD_NAME.match(name) or name.lower() in names:
            raise ValueError(f"invalid or repeated field name {name!r}")
        names.add(name.lower())
        _check_raw_value(raw)
        lines.append(f"{indent}{name} = {raw},")
    lines.append("}")
    return newline.join(lines) + newline


def format_comment(text: str, *, newline: str = "\n") -> str:
    """Serialize an ``@comment{...}`` block (braces in ``text`` must balance)."""
    if not _balanced(text) or _LINE_START_AT.search(text):
        raise ValueError("comment text has unbalanced braces or an '@' at the start of a line")
    return "@comment{" + text + "}" + newline
