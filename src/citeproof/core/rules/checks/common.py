"""Generic checks and the shared value helpers of the built-in check modules.

Generic checks (usable by any rule pack; RULE_SPECIFICATION.md section 5):

* ``common.year_valid`` (predicate): ``entry.year`` lies between ``min_year`` and
  ``ctx.as_of_year + max_ahead``. "Now" is always the run's ``as_of_date`` (``ctx.as_of_year``),
  never the wall clock.
* ``common.missing_fields`` (detector): one of ``fields`` is absent or blank; one sub-finding
  per field.
* ``common.length_out_of_bounds`` (detector): the text of ``field`` is shorter than
  ``min_length`` or longer than ``max_length`` code points (whitespace collapsed).

Shared helpers (used by :mod:`~citeproof.core.rules.checks.bibtex` and
:mod:`~citeproof.core.rules.checks.identifiers`):

* :func:`split_value` parses a ``.bib`` field value as written (``FieldFacts.raw``: ``{...}``,
  ``"..."``, a bare number or macro name, or ``#``-concatenations of them) into
  :class:`Piece` values, with bibtex's own brace counting (every ``{``/``}`` counts, escaped
  or not, exactly as bibtex and btparse count them).
* :func:`field_text` is the text a check compares: the decoded ``value`` when the records
  stage produced one, otherwise the delimiter-stripped raw text (``None`` while a macro is
  unexpanded).
* :func:`data_model` resolves ``data_model: auto`` to ``bibtex`` or ``biblatex``.

Everything here is a pure function of its arguments.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Final, Literal

from pydantic import Field, model_validator

from citeproof.core.rules.registry import CheckSpec
from citeproof.model.base import CPModel
from citeproof.model.enums import RecordSourceFormat
from citeproof.model.rules_context import (
    CheckInput,
    CheckOutcome,
    CtxFacts,
    EntryFacts,
    FieldFacts,
    SubFinding,
)

__all__ = [
    "CHECKS",
    "DataModel",
    "NoParams",
    "Piece",
    "data_model",
    "describe_chars",
    "field_text",
    "is_blank",
    "own_raw_fields",
    "raw_text",
    "split_value",
]

DataModel = Literal["bibtex", "biblatex"]
PieceKind = Literal["brace", "quote", "bare"]

_BARE_STOP: Final = frozenset('#{}"=,') | frozenset(" \t\r\n\f\v")


class NoParams(CPModel):
    """Params model of checks without parameters (any key is rejected at load time)."""


@dataclass(frozen=True, slots=True)
class Piece:
    """One concatenation operand of a ``.bib`` value: the text inside ``{...}`` or ``"..."``
    (delimiters removed, inner braces kept), or a bare token (a number or a macro name)."""

    kind: PieceKind
    text: str

    @property
    def is_macro(self) -> bool:
        return self.kind == "bare" and not self.text.isdigit()


def _skip_ws(raw: str, i: int) -> int:
    while i < len(raw) and raw[i].isspace():
        i += 1
    return i


def split_value(raw: str) -> tuple[Piece, ...] | None:
    """Parse a field value as written into its ``#``-separated pieces.

    Returns ``None`` when the value is malformed: unbalanced braces (bibtex counts every
    brace, ``\\{`` included), an unterminated quoted string, a missing operand around ``#`` or
    trailing text after the last operand."""
    pieces: list[Piece] = []
    i = _skip_ws(raw, 0)
    n = len(raw)
    if i >= n:
        return None
    while True:
        if i >= n:
            return None
        ch = raw[i]
        if ch == "{":
            depth = 0
            j = i
            while j < n:
                c = raw[j]
                if c == "{":
                    depth += 1
                elif c == "}":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            if j >= n:
                return None
            pieces.append(Piece("brace", raw[i + 1 : j]))
            i = j + 1
        elif ch == '"':
            depth = 0
            j = i + 1
            while j < n:
                c = raw[j]
                if c == "{":
                    depth += 1
                elif c == "}":
                    depth -= 1
                    if depth < 0:
                        return None
                elif c == '"' and depth == 0:
                    break
                j += 1
            if j >= n:
                return None
            pieces.append(Piece("quote", raw[i + 1 : j]))
            i = j + 1
        else:
            j = i
            while j < n and raw[j] not in _BARE_STOP:
                j += 1
            if j == i:
                return None
            pieces.append(Piece("bare", raw[i:j]))
            i = j
        i = _skip_ws(raw, i)
        if i >= n:
            return tuple(pieces)
        if raw[i] != "#":
            return None
        i = _skip_ws(raw, i + 1)


def raw_text(ff: FieldFacts) -> str | None:
    """The delimiter-stripped raw text of a field (LaTeX kept), ``None`` when it contains an
    unexpanded macro, is malformed, or no raw text exists."""
    if ff.raw is None:
        return None
    if ff.delimiter is None:
        return ff.raw  # extracted (non-.bib) values carry no delimiters
    pieces = split_value(ff.raw)
    if pieces is None or any(p.is_macro for p in pieces):
        return None
    return "".join(p.text for p in pieces)


def field_text(ff: FieldFacts | None) -> str | None:
    """The text a check compares: the decoded ``value`` when present (macros expanded by the
    records stage), else :func:`raw_text`."""
    if ff is None:
        return None
    if ff.value is not None:
        return ff.value
    return raw_text(ff)


def is_blank(ff: FieldFacts) -> bool | None:
    """Whether a field is empty or whitespace only (``None`` when that cannot be told, e.g.
    a macro whose expansion is unknown)."""
    if ff.raw is not None and ff.delimiter is not None:
        pieces = split_value(ff.raw)
        if pieces is None:
            return None
        if any(p.kind == "bare" for p in pieces):
            return False  # a number, or a macro (undefined macros are CP-SYN-006)
        return all(not p.text.strip() for p in pieces)
    text = ff.value if ff.value is not None else ff.raw
    return None if text is None else not text.strip()


def own_raw_fields(entry: EntryFacts) -> Iterator[tuple[str, FieldFacts]]:
    """Fields written in the entry itself (not inherited through crossref/xdata) that carry
    raw source text, in field-name order. Inherited values are checked on their parent."""
    for name in sorted(entry.fields):
        ff = entry.fields[name]
        if not ff.inherited and ff.raw is not None:
            yield name, ff


def data_model(entry: EntryFacts, ctx: CtxFacts, requested: str = "auto") -> DataModel:
    """``bibtex`` or ``biblatex``: an explicit choice wins; ``auto`` follows ``ctx.backend``
    (``biber`` means biblatex) and, for an unknown backend, the entry's detected dialect."""
    if requested == "bibtex":
        return "bibtex"
    if requested == "biblatex":
        return "biblatex"
    if ctx.backend == "biber":
        return "biblatex"
    if ctx.backend == "bibtex":
        return "bibtex"
    return "biblatex" if entry.source_format is RecordSourceFormat.BIBLATEX_ENTRY else "bibtex"


def describe_chars(chars: str) -> str:
    """Distinct characters in first-occurrence order, comma-separated; whitespace, control and
    other invisible characters are written as ``U+XXXX``."""
    seen: list[str] = []
    for ch in chars:
        if ch not in seen:
            seen.append(ch)
    return ", ".join(ch if ch.isprintable() and not ch.isspace() else f"U+{ord(ch):04X}" for ch in seen)


# --------------------------------------------------------------------------- generic checks
class YearValidParams(CPModel):
    min_year: int = Field(default=1500, ge=0)
    max_ahead: int = Field(default=1, ge=0)


class MissingFieldsParams(CPModel):
    fields: tuple[str, ...] = Field(min_length=1)


class LengthParams(CPModel):
    field: str = Field(pattern=r"^[a-z][a-z0-9_\-]*$")
    min_length: int = Field(default=0, ge=0)
    max_length: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _ordered(self) -> LengthParams:
        if self.max_length is not None and self.max_length < self.min_length:
            raise ValueError("max_length must be >= min_length")
        return self


def _year_valid(subject: CheckInput, params: YearValidParams) -> CheckOutcome:
    entry = subject.entry
    if entry is None or entry.year is None:
        return CheckOutcome(value=None)
    return CheckOutcome(value=params.min_year <= entry.year <= subject.ctx.as_of_year + params.max_ahead)


def _missing_fields(subject: CheckInput, params: MissingFieldsParams) -> CheckOutcome:
    entry = subject.entry
    if entry is None:  # pragma: no cover - CheckInput guarantees the root
        return CheckOutcome(value=None)
    findings: list[SubFinding] = []
    unknown = False
    for name in sorted(set(params.fields)):
        ff = entry.fields.get(name)
        blank = True if ff is None else is_blank(ff)
        if blank is None:
            unknown = True
        elif blank:
            findings.append(SubFinding(discriminator=name, field=name, message_args={"missing": name}))
    if findings:
        return CheckOutcome(value=True, findings=tuple(findings))
    return CheckOutcome(value=None if unknown else False)


def _length_out_of_bounds(subject: CheckInput, params: LengthParams) -> CheckOutcome:
    entry = subject.entry
    if entry is None:  # pragma: no cover
        return CheckOutcome(value=None)
    text = field_text(entry.fields.get(params.field))
    if text is None:
        return CheckOutcome(value=None)
    length = len(" ".join(text.split()))
    too_long = params.max_length is not None and length > params.max_length
    return CheckOutcome(value=length < params.min_length or too_long, message_args={"length": str(length)})


CHECKS: Final[tuple[CheckSpec, ...]] = (
    CheckSpec(
        name="common.length_out_of_bounds",
        version="1.0.0",
        scope="entry",
        params_model=LengthParams,
        fn=_length_out_of_bounds,
        message_args=("length",),
    ),
    CheckSpec(
        name="common.missing_fields",
        version="1.0.0",
        scope="entry",
        params_model=MissingFieldsParams,
        fn=_missing_fields,
        message_args=("missing",),
    ),
    CheckSpec(
        name="common.year_valid",
        version="1.0.0",
        scope="entry",
        params_model=YearValidParams,
        fn=_year_valid,
    ),
)
