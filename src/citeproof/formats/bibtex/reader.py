"""Lossless ``.bib`` reader: bytes -> :class:`BibFile` + raw :class:`BibRecord`s (ADR-021).

bibtexparser 2.1.0 runs with an EMPTY parse stack, so it only splits the file into blocks
(entries, ``@string``, ``@preamble``, ``@comment``, implicit comments, failed blocks); no
value is rewritten. This module then

* locates every block in the decoded text and maps it to a byte span of the ORIGINAL bytes,
  so the blocks of :class:`BibFile` tile the file exactly (concatenated spans == file bytes);
* re-scans each entry with the same mark grammar as bibtexparser's splitter to obtain the
  byte spans of every field (``field_span`` = ``name = value``, ``value_span`` = the value
  with its delimiters) and cross-checks the result against bibtexparser's fields;
* classifies each value's delimiter (``brace``, ``quote``, ``bare``, ``concat``) and lists
  the ``@string`` macros it references;
* builds the ``@string`` macro table (:class:`MacroDef`, last definition wins) and the
  inline ``citeproof-disable-next-entry`` directives (:class:`SuppressionDirective`).

It builds NO structured views: ``FieldValue.value`` stays ``None`` (decoding, ``#``
expansion over the macro table, names, identifiers and dates are derived by
:mod:`citeproof.core.normalize`), and ``BibRecord.parents``/``inherited`` stay empty
(:mod:`citeproof.core.normalize.inheritance`). Pure: bytes in, models out.

Encoding: strict UTF-8 first (a byte-order mark is kept as part of the first block); if
the bytes are not valid UTF-8 they are decoded as Latin-1 (lossless, one byte per code
point) and a ``bib.encoding_fallback`` diagnostic is recorded. A caller may force one of
``utf-8``, ``latin-1`` or ``cp1252``; undecodable bytes are then kept via
``surrogateescape``. Byte offsets are always offsets into the original bytes.
"""

from __future__ import annotations

import logging
import re
from bisect import bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import accumulate
from typing import Final, Literal

from bibtexparser.exceptions import BlockAbortedException
from bibtexparser.model import (
    Block,
    DuplicateBlockKeyBlock,
    DuplicateFieldKeyBlock,
    Entry,
    ExplicitComment,
    ImplicitComment,
    ParsingFailedBlock,
    Preamble,
    String,
)
from bibtexparser.splitter import Splitter

from citeproof.core.diagnostics import diagnostic
from citeproof.errors import ParseError
from citeproof.formats.bibtex.directives import scan_directives
from citeproof.formats.detect import detect_bib_dialect
from citeproof.model.base import check_deterministic_text, sha256_hex
from citeproof.model.bibfile import BibBlock, BibFile, BlockKind, MacroDef, SuppressionDirective
from citeproof.model.enums import ProvenanceKind, RecordSourceFormat
from citeproof.model.fields import Delimiter, Diagnostic, FieldValue, Provenance
from citeproof.model.location import ByteSpan, SourceLocation
from citeproof.model.record import BibRecord

__all__ = [
    "SUPPORTED_ENCODINGS",
    "BibReadResult",
    "ValuePart",
    "expand_value",
    "read_bib",
    "split_value",
]

# bibtexparser logs every aborted block as a WARNING; the reader reports them as structured
# diagnostics instead, so the library's log records are not propagated to the application.
_SPLITTER_LOG = logging.getLogger("bibtexparser.splitter")
_SPLITTER_LOG.addHandler(logging.NullHandler())
_SPLITTER_LOG.propagate = False

#: Encodings a caller may force (all ASCII-compatible, so byte offsets are well defined).
SUPPORTED_ENCODINGS: Final[dict[str, str]] = {
    "utf-8": "utf-8",
    "utf8": "utf-8",
    "ascii": "utf-8",
    "us-ascii": "utf-8",
    "latin-1": "latin-1",
    "latin1": "latin-1",
    "iso-8859-1": "latin-1",
    "iso8859-1": "latin-1",
    "cp1252": "cp1252",
    "windows-1252": "cp1252",
}

# Same marks as bibtexparser.splitter (escaped delimiters are not marks); block starts and
# newlines are irrelevant inside an entry that bibtexparser already parsed successfully.
_MARK: Final = re.compile(r'(?<!\\)[{}",=]')
_PAREN_MARK: Final = re.compile(r'(?<!\\)[{}",=)]')
_ENTRY_HEAD: Final = re.compile(r"@\s*([\w]*)[ \t]*([{(])")
_ENTRY_TYPE_OK: Final = re.compile(r"^[a-z]+$")
_FIELD_NAME_OK: Final = re.compile(r"^[a-z][a-z0-9_\-]*$")
_MACRO_NAME_OK: Final = re.compile(r"^[a-z0-9_:.+/\-]+$")
_BARE_TOKEN: Final = re.compile(r"[^\s#,{}\"=()'%]+")
_DIGITS: Final = re.compile(r"^[0-9]+$")
# The block-start mark of bibtexparser's splitter (``@type`` + blanks, before ``{``/``(``)
# when it ends the raw text of an aborted block (see ``_Reader.locate``).
_FAILED_TAIL: Final = re.compile(r"@\w*[ \t]*\Z")

_REASON_EOF = "unexpected end of file"
_REASON_NEW_BLOCK = "a new block starts before this one is closed"
_REASON_NO_COMMA = "missing comma after the citation key"
_REASON_NO_EQUALS = "missing '=' after a field name"
_REASON_AFTER_VALUE = "unexpected text after a field value"
_REASON_SYNTAX = "syntax error"
_REASON_NO_KEY = "missing citation key"
_REASON_BAD_TYPE = "invalid entry type"
_REASON_BAD_FIELD = "invalid field name"
_REASON_BAD_MACRO = "invalid @string name"
_REASON_BAD_VALUE = "malformed field value"
_REASON_DISAGREE = "the entry structure could not be determined unambiguously"
_REASON_AT_IN_VALUE = "an '@' inside a braced field value was read as the start of a new block"
_REASON_AT_SPACE = "white space between '@' and the entry type"
# A block start that bibtexparser's splitter left in comment text: BibTeX skips white space
# after '@' (the splitter does not), and an entry type with other characters (``@mi-sc{``)
# is not recognised by the splitter either. Only a line-start '@' is considered, as for any
# block start.
_HIDDEN_HEAD: Final = re.compile(r"(?m)^[ \t]*(@(\s*)([A-Za-z][\w:.+/\-]*)[ \t]*[{(])")
_NON_ENTRY_TYPES: Final = frozenset({"string", "preamble", "comment"})
_OPEN_HEAD: Final = re.compile(r"@\s*[A-Za-z][\w:.+/\-]*[ \t]*([{(])")


def _block_close(text: str, open_at: int) -> int | None:
    """The end (exclusive) of the block whose delimiter (``{`` or ``(``) is at ``open_at``,
    as BibTeX reads it: braces nest, ``@`` and quotes inside them mean nothing; a
    paren-delimited block ends at the first ``)`` outside braces. None if it never closes."""
    paren = text[open_at] == "("
    depth = 0 if paren else 1
    for i in range(open_at + 1, len(text)):
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                return None
            if depth == 0 and not paren:
                return i + 1
        elif ch == ")" and paren and depth == 0:
            return i + 1
    return None


def _inside_value(text: str, open_at: int, pos: int) -> bool:
    """Whether ``pos`` lies inside a braced value of the block opened at ``open_at``."""
    depth = 0
    for ch in text[open_at + 1 : pos]:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
    return depth > 0


# --------------------------------------------------------------------------------------------
# value tokens
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ValuePart:
    """One ``#``-separated part of a raw value.

    ``kind``: ``brace`` (``{...}``), ``quote`` (``"..."``), ``number`` (bare digits) or
    ``macro`` (bare @string name). ``text`` is the part without its outer delimiters (the
    macro name as written for macros). ``start``/``end`` are code-point offsets into the raw
    value (delimiters included).
    """

    kind: Literal["brace", "quote", "number", "macro"]
    text: str
    start: int
    end: int


def _group_end(raw: str, pos: int, closer: str) -> int | None:
    """Index after the delimiter closing the group opened at ``pos`` (``{`` or ``"``)."""
    depth = 0
    i = pos + 1
    n = len(raw)
    while i < n:
        c = raw[i]
        if c == "\\" and i + 1 < n and raw[i + 1] in "{}":
            i += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            if depth == 0:
                return i + 1 if closer == "}" else None
            depth -= 1
        elif c == '"' and closer == '"' and depth == 0:
            return i + 1
        i += 1
    return None


def split_value(raw: str) -> tuple[ValuePart, ...] | None:
    """Split a raw BibTeX value into its ``#``-concatenated parts; ``None`` if malformed.

    Braces escaped with a backslash are not counted (as in bibtexparser's splitter).
    """
    parts: list[ValuePart] = []
    i = 0
    n = len(raw)
    expect_part = True
    while True:
        while i < n and raw[i].isspace():
            i += 1
        if i >= n:
            return tuple(parts) if parts and not expect_part else None
        if not expect_part:
            if raw[i] != "#":
                return None
            i += 1
            expect_part = True
            continue
        c = raw[i]
        if c in '{"':
            end = _group_end(raw, i, "}" if c == "{" else '"')
            if end is None:
                return None
            parts.append(ValuePart("brace" if c == "{" else "quote", raw[i + 1 : end - 1], i, end))
            i = end
        else:
            m = _BARE_TOKEN.match(raw, i)
            if m is None:
                return None
            tok = m.group(0)
            parts.append(ValuePart("number" if _DIGITS.match(tok) else "macro", tok, i, m.end()))
            i = m.end()
        expect_part = False


def expand_value(raw: str, macros: Mapping[str, str]) -> str | None:
    """Concatenate the parts of ``raw``, replacing macros from ``macros`` (lower-case names).

    Returns ``None`` when ``raw`` is malformed or references an undefined macro. The result
    is still LaTeX source (inner braces kept); decoding is :mod:`citeproof.core.normalize`'s job.
    """
    parts = split_value(raw)
    if parts is None:
        return None
    out: list[str] = []
    for p in parts:
        if p.kind == "macro":
            v = macros.get(p.text.lower())
            if v is None:
                return None
            out.append(v)
        else:
            out.append(p.text)
    return "".join(out)


def _classify(raw: str) -> tuple[Delimiter | None, tuple[str, ...]]:
    parts = split_value(raw)
    if not parts:
        return None, ()
    refs: list[str] = []
    for p in parts:
        name = p.text.lower()
        if p.kind == "macro" and name not in refs:
            refs.append(name)
    if len(parts) > 1:
        return "concat", tuple(refs)
    kind = parts[0].kind
    delim: Delimiter = "brace" if kind == "brace" else "quote" if kind == "quote" else "bare"
    return delim, tuple(refs)


def _braces_balanced(raw: str) -> bool:
    """BibTeX semantics: every brace counts (even after a backslash), depth never negative."""
    depth = 0
    for c in raw:
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


# --------------------------------------------------------------------------------------------
# offsets
# --------------------------------------------------------------------------------------------


class _Offsets:
    """Code-point offset -> byte offset and -> (line, column), both 1-based for lines/columns."""

    def __init__(self, text: str, encoding: str) -> None:
        self._identity = encoding != "utf-8" or text.isascii()
        self._bytes: list[int] = []
        if not self._identity:
            self._bytes = [0, *accumulate(_utf8_len(c) for c in text)]
        self._line_starts = [0]
        pos = text.find("\n")
        while pos >= 0:
            self._line_starts.append(pos + 1)
            pos = text.find("\n", pos + 1)

    def byte(self, i: int) -> int:
        return i if self._identity else self._bytes[i]

    def line_col(self, i: int) -> tuple[int, int]:
        line = bisect_right(self._line_starts, i)
        return line, i - self._line_starts[line - 1] + 1


def _utf8_len(c: str) -> int:
    o = ord(c)
    if o < 0x80:
        return 1
    if o < 0x800:
        return 2
    if 0xDC80 <= o <= 0xDCFF:  # surrogateescape'd undecodable byte
        return 1
    if o < 0x10000:
        return 3
    return 4


def _decode(data: bytes, encoding: str | None) -> tuple[str, str, bool]:
    """(text, encoding used, fallback happened)."""
    if encoding is not None:
        enc = SUPPORTED_ENCODINGS.get(encoding.strip().lower().replace("_", "-"))
        if enc is None:
            raise ParseError(f"unsupported .bib encoding {encoding!r}; use one of utf-8, latin-1, cp1252")
        text = data.decode(enc, errors="surrogateescape")
        if text.encode(enc, errors="surrogateescape") != data:  # pragma: no cover - codec guarantee
            raise ParseError(f"the bytes do not round-trip through {enc}")
        return text, enc, False
    try:
        return data.decode("utf-8"), "utf-8", False
    except UnicodeDecodeError:
        return data.decode("latin-1"), "latin-1", True


# --------------------------------------------------------------------------------------------
# entry scanning
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _FieldScan:
    raw_name: str
    raw_value: str
    name_start: int
    value_start: int
    value_end: int  # exclusive; value_start == value_end for an empty value
    eq: int


@dataclass(frozen=True, slots=True)
class _EntryScan:
    raw_type: str
    key: str
    fields: tuple[_FieldScan, ...]
    close: int  # index of the closing delimiter


def _strip_bounds(text: str, a: int, b: int) -> tuple[int, int]:
    seg = text[a:b]
    left = len(seg) - len(seg.lstrip())
    right = len(seg.rstrip())
    if right <= left:
        return a + left, a + left
    return a + left, a + right


def _scan_entry(text: str, start: int, end: int) -> _EntryScan | None:
    """Re-scan an entry that bibtexparser parsed as ``text[start:end]`` (mirrors its splitter)."""
    head = _ENTRY_HEAD.match(text, start)
    if head is None:
        return None
    closing = "}" if head.group(2) == "{" else ")"
    marks = (_MARK if closing == "}" else _PAREN_MARK).finditer(text, head.end(), end)
    first = next(marks, None)
    if first is None:
        return None
    if first.group(0) == closing:
        return _EntryScan(head.group(1), text[head.end() : first.start()].strip(), (), first.start())
    if first.group(0) != ",":
        return None
    key = text[head.end() : first.start()].strip()
    fields: list[_FieldScan] = []
    key_start = first.end()
    pending: re.Match[str] | None = None
    while True:
        eq = pending if pending is not None else next(marks, None)
        pending = None
        if eq is None:
            return None
        if eq.group(0) == closing:
            if text[key_start : eq.start()].strip():
                return None
            return _EntryScan(head.group(1), key, tuple(fields), eq.start())
        if eq.group(0) != "=":
            return None
        quoted = False
        depth = 0
        stop: re.Match[str] | None = None
        for m in marks:
            g = m.group(0)
            if g == '"' and depth == 0:
                pos = m.start()
                if (
                    quoted
                    and pos > 0
                    and pos + 2 < len(text)
                    and text[pos - 1] == "{"
                    and text[pos + 1] == "}"
                ):
                    continue
                quoted = not quoted
            elif g == "{" and not quoted:
                depth += 1
            elif g == "}" and not quoted and depth > 0:
                depth -= 1
            elif g in (",", closing) and not quoted and depth == 0:
                stop = m
                break
        if stop is None:
            return None
        name_a, name_b = _strip_bounds(text, key_start, eq.start())
        val_a, val_b = _strip_bounds(text, eq.end(), stop.start())
        fields.append(
            _FieldScan(
                raw_name=text[name_a:name_b],
                raw_value=text[val_a:val_b],
                name_start=name_a,
                value_start=val_a,
                value_end=val_b,
                eq=eq.start(),
            )
        )
        if stop.group(0) == ",":
            key_start = stop.end()
        else:
            key_start = stop.start()
            pending = stop


# --------------------------------------------------------------------------------------------
# reader
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BibReadResult:
    """Output of :func:`read_bib`.

    ``diagnostics`` are file-level (encoding fallback, failed blocks, duplicate keys);
    record-level ones (duplicate fields, unbalanced braces in a value) are in
    ``BibRecord.diagnostics``. ``encoding`` is the codec the byte spans were computed with;
    writers encode replacement text with it.
    """

    bib_file: BibFile
    records: tuple[BibRecord, ...]
    diagnostics: tuple[Diagnostic, ...]
    encoding: str
    text: str


@dataclass(frozen=True, slots=True)
class _Located:
    block: Block
    start: int  # code-point offsets into the decoded text
    end: int


def _safe_arg(value: str) -> str:
    """Diagnostic args must be DeterministicText; neutralize path-like keys."""
    try:
        return check_deterministic_text(value)
    except ValueError:
        return value.replace("/", "\u2215").replace("0x", "0\u00d7")


def _abort_reason(block: ParsingFailedBlock) -> str:
    err = block.error
    reason = err.abort_reason if isinstance(err, BlockAbortedException) else ""
    if reason.startswith("Unexpectedly reached end of file"):
        return _REASON_EOF
    if reason.startswith("Unexpected block start"):
        return _REASON_NEW_BLOCK
    if reason.startswith("Expected comma after entry key"):
        return _REASON_NO_COMMA
    if reason.startswith(("Expected a `=`", "Expected equals sign")):
        return _REASON_NO_EQUALS
    if reason.startswith("Expected either a `,`"):
        return _REASON_AFTER_VALUE
    return _REASON_SYNTAX


class _Reader:
    def __init__(
        self,
        data: bytes,
        artifact_id: str,
        path: str | None,
        encoding: str | None,
        dialect: Literal["bibtex", "biblatex"] | None,
    ) -> None:
        self.data = data
        self.artifact_id = artifact_id
        self.path = path
        self.text, self.encoding, fallback = _decode(data, encoding)
        self.off = _Offsets(self.text, self.encoding)
        self.dialect: Literal["bibtex", "biblatex"] = dialect or detect_bib_dialect(self.text)
        self.diagnostics: list[Diagnostic] = []
        if fallback:
            self.diagnostics.append(
                diagnostic("bib.encoding_fallback", {"encoding": "latin-1"}, self.loc(0, 0))
            )

    # -- helpers ---------------------------------------------------------------------------

    def span(self, a: int, b: int) -> ByteSpan:
        return ByteSpan(start=self.off.byte(a), end=self.off.byte(b))

    def loc(self, a: int, b: int, logical: str | None = None) -> SourceLocation:
        line, col = self.off.line_col(a)
        end_line, end_col = self.off.line_col(b)
        return SourceLocation(
            artifact_id=self.artifact_id,
            path=self.path,
            line=line,
            column=col,
            end_line=end_line,
            end_column=end_col,
            byte_start=self.off.byte(a),
            byte_end=self.off.byte(b),
            logical=logical,
        )

    # -- block location --------------------------------------------------------------------

    def locate(self, blocks: Sequence[Block]) -> list[_Located]:
        """Find each block's source text, in order. Only right after an aborted block may the
        splitter skip non-blank characters (it drops the character it aborted on)."""
        located: list[_Located] = []
        cursor = 0
        after_failure = False
        for block in blocks:
            raw = block.raw
            if not isinstance(raw, str) or not raw:
                raise ParseError("the .bib splitter returned a block without source text")
            pos = self.text.find(raw, cursor)
            if after_failure and (pos < 0 or self.text[cursor:pos].strip()):
                # A block aborted on the start of the next block (``@type`` before its ``{``
                # or ``(``) ends WITH that mark, which the splitter then re-reads as the start
                # of the next block: the two raw texts overlap. Clip the failed block there.
                prev = located[-1]
                tail = _FAILED_TAIL.search(self.text, prev.start, prev.end)
                if tail is not None and tail.start() > prev.start and self.text.startswith(raw, tail.start()):
                    located[-1] = _Located(prev.block, prev.start, tail.start())
                    pos = tail.start()
            if pos < 0 or (self.text[cursor:pos].strip() and not after_failure):
                raise ParseError("the .bib splitter returned blocks out of source order")
            located.append(_Located(block, pos, pos + len(raw)))
            cursor = pos + len(raw)
            # The character dropped after an aborted block may also lie after the implicit
            # comment that follows it (paren-delimited blocks); skipped text is tiled as an
            # implicit comment either way.
            after_failure = type(block) is ParsingFailedBlock or (
                after_failure and isinstance(block, ImplicitComment)
            )
        if self.text[cursor:].strip() and not after_failure:
            raise ParseError("the .bib splitter did not account for the end of the file")
        return located

    # -- main ------------------------------------------------------------------------------

    def run(self) -> BibReadResult:
        try:
            # == bibtexparser.parse_string(text, parse_stack=[]): splitting only, no middleware.
            library = Splitter(self.text).split()
        except Exception as exc:  # bibtexparser raises only on internal parser-state bugs
            raise ParseError("the .bib file could not be split into blocks") from exc
        located = self.locate(library.blocks)

        # Tile the file: whitespace between located blocks joins the following implicit
        # comment or forms an implicit comment block of its own. The splitter leaves the rest
        # of an aborted block's line as an implicit comment; it is absorbed into the failed
        # block (bibtex also skips it).
        pieces: list[tuple[BlockKind, int, int, _Located | None]] = []
        cursor = 0
        i = 0
        while i < len(located):
            item = located[i]
            if isinstance(item.block, ImplicitComment):
                pieces.append(("implicit_comment", cursor, item.end, item))
                cursor = item.end
                i += 1
                continue
            if item.start > cursor:
                pieces.append(("implicit_comment", cursor, item.start, None))
            end = item.end
            nxt = located[i + 1] if i + 1 < len(located) else None
            if (
                type(item.block) is ParsingFailedBlock
                and nxt is not None
                and isinstance(nxt.block, ImplicitComment)
                and "\n" not in self.text[end : nxt.start]
            ):
                end = nxt.end
                i += 1
            pieces.append(("entry", item.start, end, item))
            cursor = end
            i += 1
        if cursor < len(self.text):
            pieces.append(("implicit_comment", cursor, len(self.text), None))
        # Merge adjacent implicit comments (e.g. a whitespace gap followed by a comment).
        merged: list[tuple[BlockKind, int, int, _Located | None]] = []
        for p in pieces:
            if merged and p[0] == "implicit_comment" and merged[-1][0] == "implicit_comment":
                merged[-1] = ("implicit_comment", merged[-1][1], p[2], p[3] or merged[-1][3])
            else:
                merged.append(p)

        merged, forced = self._recover_hidden_blocks(merged)

        blocks: list[BibBlock] = []
        records: list[BibRecord] = []
        macro_values: dict[str, str] = {}
        macros: dict[str, MacroDef] = {}
        macro_history: list[MacroDef] = []
        pending_directives: list[tuple[int, int, tuple[str, ...], str | None]] = []
        directives: list[SuppressionDirective] = []
        key_seen: dict[str, list[tuple[str, int, int]]] = {}

        def flush_directives(target: str | None) -> None:
            for a, b, rules, just in pending_directives:
                directives.append(
                    SuppressionDirective(
                        rule_ids=rules, justification=just, target_record_id=target, location=self.loc(a, b)
                    )
                )
            pending_directives.clear()

        def add_entry(outcome: BibRecord | BibBlock, a: int, b: int) -> None:
            if isinstance(outcome, BibBlock):
                blocks.append(outcome)
                flush_directives(None)
                return
            records.append(outcome)
            blocks.append(BibBlock(kind="entry", span=self.span(a, b), record_id=outcome.record_id))
            flush_directives(outcome.record_id)
            key_seen.setdefault(str(outcome.key).casefold(), []).append((str(outcome.key), a, b))

        for kind, a, b, piece in merged:
            if a in forced:
                # A recovered block: an entry if CiteProof's own scanner reads it completely.
                scan = _scan_entry(self.text, a, b)
                if scan is None or scan.close != b - 1 or scan.raw_type.lower() in _NON_ENTRY_TYPES:
                    blocks.append(self._failed(a, b, forced[a]))
                    flush_directives(None)
                else:
                    add_entry(self._entry(None, a, b, len(records)), a, b)
                continue
            if kind == "implicit_comment" or piece is None:
                blocks.append(BibBlock(kind="implicit_comment", span=self.span(a, b)))
                self._collect_directives(a, b, pending_directives)
                continue
            block = piece.block
            if isinstance(block, DuplicateBlockKeyBlock):
                inner = block.ignore_error_block
                block = inner if inner is not None else block
            if isinstance(block, DuplicateFieldKeyBlock):
                inner = block.ignore_error_block
                block = inner if inner is not None else block
            if isinstance(block, ExplicitComment):
                blocks.append(BibBlock(kind="comment", span=self.span(a, b)))
                self._collect_directives(a, b, pending_directives)
            elif isinstance(block, Preamble):
                blocks.append(BibBlock(kind="preamble", span=self.span(a, b)))
            elif isinstance(block, String):
                name = str(block.key).strip().lower()
                if not _MACRO_NAME_OK.match(name):
                    blocks.append(self._failed(a, b, _REASON_BAD_MACRO))
                    continue
                raw_value = str(block.value).strip()
                value = expand_value(raw_value, macro_values)
                if value is not None:
                    macro_values[name] = value
                else:
                    macro_values.pop(name, None)
                macros[name] = MacroDef(name=name, raw=raw_value, value=value, span=self.span(a, b))
                macro_history.append(macros[name])
                blocks.append(BibBlock(kind="string", span=self.span(a, b), name=name))
            elif isinstance(block, Entry):
                add_entry(self._entry(block, a, b, len(records)), a, b)
            elif isinstance(block, ParsingFailedBlock):
                blocks.append(self._failed(a, b, _abort_reason(block)))
                flush_directives(None)
            else:  # pragma: no cover - bibtexparser 2.1.0 has no other block types
                blocks.append(self._failed(a, b, _REASON_SYNTAX))
                flush_directives(None)
        flush_directives(None)

        for occurrences in key_seen.values():
            if len(occurrences) > 1:
                key, a, b = occurrences[1]
                self.diagnostics.append(
                    diagnostic(
                        "bib.duplicate_key",
                        {"key": _safe_arg(key), "count": str(len(occurrences))},
                        self.loc(a, b, logical=key),
                    )
                )

        bib_file = BibFile(
            artifact_id=self.artifact_id,
            dialect=self.dialect,
            size=len(self.data),
            blocks=tuple(blocks),
            macros=tuple(macros[k] for k in sorted(macros)),
            directives=tuple(directives),
            macro_history=tuple(macro_history),
        )
        return BibReadResult(
            bib_file=bib_file,
            records=tuple(records),
            diagnostics=tuple(self.diagnostics),
            encoding=self.encoding,
            text=self.text,
        )

    # -- pieces ----------------------------------------------------------------------------

    def _recover_hidden_blocks(
        self, pieces: list[tuple[BlockKind, int, int, _Located | None]]
    ) -> tuple[list[tuple[BlockKind, int, int, _Located | None]], dict[int, str]]:
        """Correct the two places where bibtexparser's splitter and BibTeX disagree on where a
        block starts, so that no entry disappears and no phantom entry appears:

        * an aborted block whose braces close only after later blocks (an ``@type{`` at the
          start of a line inside a braced value) absorbs those blocks, as BibTeX reads it;
        * a line-start ``@ type{`` (white space after ``@``) or ``@ty-pe{`` (a type the
          splitter does not recognise) inside implicit-comment text is a block: an entry when
          CiteProof's own scanner reads it completely, else a failed block, never comment
          text.

        Returns the new tiling and the start offsets of the pieces that are failed blocks."""
        forced: dict[int, str] = {}
        out: list[tuple[BlockKind, int, int, _Located | None]] = []
        i = 0
        while i < len(pieces):
            kind, a, b, item = pieces[i]
            i += 1
            if item is None or type(item.block) is not ParsingFailedBlock:
                out.append((kind, a, b, item))
                continue
            head = _OPEN_HEAD.match(self.text, a)
            if head is None or not _inside_value(self.text, head.start(1), b):
                out.append((kind, a, b, item))
                continue
            close = _block_close(self.text, head.start(1))
            if close is None or close <= b:
                out.append((kind, a, b, item))
                continue
            end = b
            while i < len(pieces) and pieces[i][1] < close:
                n_kind, _, n_end, _ = pieces[i]
                i += 1
                if n_end <= close:
                    end = n_end
                elif n_kind == "implicit_comment":
                    end = close
                    pieces.insert(i, ("implicit_comment", close, n_end, None))
                else:
                    end = n_end
            forced[a] = _REASON_AT_IN_VALUE
            out.append((kind, a, end, item))

        final: list[tuple[BlockKind, int, int, _Located | None]] = []
        for kind, a, b, item in out:
            if kind != "implicit_comment" or a in forced:
                final.append((kind, a, b, item))
                continue
            cursor = a
            for match in _HIDDEN_HEAD.finditer(self.text, a, b):
                start = match.start(1)
                if start < cursor or match.group(3).lower() == "comment":
                    continue
                close = _block_close(self.text, match.end(1) - 1)
                end = b if close is None or close > b else close
                if start > cursor:
                    final.append(("implicit_comment", cursor, start, None))
                final.append(("entry", start, end, None))
                if match.group(2):
                    forced[start] = _REASON_AT_SPACE
                elif not _ENTRY_TYPE_OK.match(match.group(3).lower()):
                    forced[start] = _REASON_BAD_TYPE
                else:
                    forced[start] = _REASON_SYNTAX
                cursor = end
            if cursor == a:
                final.append((kind, a, b, item))
            elif cursor < b:
                final.append(("implicit_comment", cursor, b, None))
        return final, forced

    def _collect_directives(
        self, a: int, b: int, sink: list[tuple[int, int, tuple[str, ...], str | None]]
    ) -> None:
        for d in scan_directives(self.text[a:b]):
            sink.append((a + d.start, a + d.end, d.rule_ids, d.justification))

    def _failed(self, a: int, b: int, reason: str) -> BibBlock:
        codes = ["bib.block_failed"]
        location = self.loc(a, b)
        self.diagnostics.append(diagnostic("bib.block_failed", {"reason": reason}, location))
        if not _braces_balanced(self.text[a:b]):
            codes.append("bib.unbalanced_braces")
            self.diagnostics.append(
                diagnostic("bib.unbalanced_braces", {"line": str(location.line)}, location)
            )
        return BibBlock(kind="failed", span=self.span(a, b), diagnostic_codes=tuple(codes))

    def _entry(self, block: Entry | None, a: int, b: int, ordinal: int) -> BibRecord | BibBlock:
        """``block`` is bibtexparser's reading of the entry, cross-checked against CiteProof's
        own scan; None for a block recovered by :meth:`_recover_hidden_blocks`."""
        scan = _scan_entry(self.text, a, b)
        if scan is None or scan.close != b - 1:
            return self._failed(a, b, _REASON_DISAGREE)
        if block is not None:
            expected = [(str(f.key), str(f.value)) for f in block.fields]
            if scan.key != block.key or [(f.raw_name, f.raw_value) for f in scan.fields] != expected:
                return self._failed(a, b, _REASON_DISAGREE)
        if not scan.key:
            return self._failed(a, b, _REASON_NO_KEY)
        entry_type = scan.raw_type.lower()
        if not _ENTRY_TYPE_OK.match(entry_type):
            return self._failed(a, b, _REASON_BAD_TYPE)
        if any(not _FIELD_NAME_OK.match(f.raw_name.lower()) for f in scan.fields):
            return self._failed(a, b, _REASON_BAD_FIELD)
        if any(f.raw_value and split_value(f.raw_value) is None for f in scan.fields):
            return self._failed(a, b, _REASON_BAD_VALUE)

        key = scan.key
        record_id = f"{self.artifact_id[:16]}:{ordinal}"
        fields: dict[str, FieldValue] = {}
        duplicates: list[FieldValue] = []
        record_diags: list[Diagnostic] = []
        reported_dups: set[str] = set()
        for f in scan.fields:
            name = f.raw_name.lower()
            field_end = f.value_end if f.value_end > f.value_start else f.eq + 1
            delim, refs = _classify(f.raw_value)
            value_span = self.span(f.value_start, f.value_end) if f.value_end > f.value_start else None
            if value_span is None:
                value_span = self.span(field_end, field_end)
            fv = FieldValue(
                name=name,
                raw_name=f.raw_name,
                raw=f.raw_value,
                value=None,
                provenance=Provenance(
                    kind=ProvenanceKind.INPUT,
                    location=self.loc(f.name_start, field_end, logical=f"{key}.{name}"),
                ),
                delimiter=delim,
                field_span=self.span(f.name_start, field_end),
                value_span=value_span,
                macro_refs=refs,
            )
            if name in fields:
                duplicates.append(fv)
                if name not in reported_dups:
                    reported_dups.add(name)
                    record_diags.append(
                        diagnostic(
                            "bib.duplicate_field",
                            {"field": name, "key": _safe_arg(key)},
                            self.loc(f.name_start, field_end, logical=f"{key}.{name}"),
                        )
                    )
            else:
                fields[name] = fv
            if not _braces_balanced(f.raw_value):
                line, _ = self.off.line_col(f.value_start)
                record_diags.append(
                    diagnostic(
                        "bib.unbalanced_braces",
                        {"line": str(line)},
                        self.loc(f.value_start, f.value_end, logical=f"{key}.{name}"),
                    )
                )
        source_format = (
            RecordSourceFormat.BIBLATEX_ENTRY
            if self.dialect == "biblatex"
            else RecordSourceFormat.BIBTEX_ENTRY
        )
        return BibRecord(
            record_id=record_id,
            artifact_id=self.artifact_id,
            ordinal=ordinal,
            source_format=source_format,
            key=key,
            entry_type=entry_type,
            original_entry_type=scan.raw_type,
            fields=fields,
            duplicate_fields=tuple(duplicates),
            raw_text=self.text[a:b],
            location=self.loc(a, b, logical=key),
            entry_close_offset=self.off.byte(scan.close),
            diagnostics=tuple(record_diags),
        )


def read_bib(
    data: bytes,
    *,
    artifact_id: str | None = None,
    path: str | None = None,
    encoding: str | None = None,
    dialect: Literal["bibtex", "biblatex"] | None = None,
) -> BibReadResult:
    """Read one ``.bib`` artifact losslessly.

    ``artifact_id`` defaults to the SHA-256 of ``data``; ``path`` is the project-relative
    path used in locations; ``encoding`` forces a codec (see module docstring); ``dialect``
    overrides content-based detection (:func:`citeproof.formats.detect.detect_bib_dialect`).

    Partial failures never raise: a malformed block becomes a ``failed`` block plus a
    ``bib.block_failed`` diagnostic while every other block is read. :class:`ParseError` is
    raised only for an unsupported forced encoding or an internal splitter failure.
    """
    aid = artifact_id if artifact_id is not None else sha256_hex(data)
    return _Reader(data, aid, path, encoding, dialect).run()
