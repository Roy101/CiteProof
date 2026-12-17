"""Build canonical ``BibRecord`` views from the raw ``FieldValue``s of the format readers.

This is the only place structured views are derived (ARCHITECTURE.md sections 5 and 6,
ADR-021). :func:`normalize_records` runs four steps over all records of one run:

1. **Field values** (:func:`decode_bib_field`). For ``.bib`` entries the raw value is split at
   ``#`` and every ``@string`` macro is replaced from the artifact's macro table, with pybtex
   semantics: macro names are case-insensitive, bare numbers stand for themselves and the
   month macros ``jan`` ... ``dec`` are predefined (:data:`PREDEFINED_MACROS`) unless the file
   redefines them. The expansion is LaTeX; ``FieldValue.value`` is its decoded Unicode
   (:func:`citeproof.core.normalize.latex.decode_field`, DOIs and URLs verbatim). A value that
   refers to an undefined macro has ``value=None``, confidence ``unknown`` with the reason
   ``undefined_macro_in_value`` and a ``bib.undefined_macro`` diagnostic per macro
   (``bibtex.undefined_macro``, CP-SYN-006). A decoded value whose LaTeX had macros without a
   text rule has confidence ``medium`` and ``unknown_macro_dropped``. Values of other source
   formats (``.bbl``, PDF) are decoded by their extractors and kept as they are.
2. **Inheritance** (:mod:`citeproof.core.normalize.inheritance`): ``parents`` and
   ``inherited``.
3. **Views** (:func:`build_views`) over the effective fields (own over inherited):
   ``authors``/``editors`` (pybtex name splitting on the expanded LaTeX, ``others`` kept as
   the truncation marker), ``identifiers``
   (:func:`citeproof.core.normalize.identifiers.extract_identifiers`) and ``issued``
   (:func:`citeproof.core.normalize.dates.entry_issued`). ``view_uncertainty`` keeps "absent
   in source" and "could not parse" apart: a view whose fields are absent (or empty) has no
   entry; a view whose fields exist but could not be parsed is empty with confidence
   ``unknown`` and a reason. Recoverable problems give ``medium`` (``high`` for a reason that
   loses nothing, such as ``author_list_truncated``), merged with the fields' own
   uncertainty (PDF input). Identifiers inherited through ``crossref`` from a parent entry
   (its DOI, URL, eprint, ...) identify the parent, not the child, so they do not enter the
   child's identifier view; container identifiers (ISBN, ISSN) do. For records that are not
   ``.bib`` entries, a view whose fields are absent keeps what the extractor set.
4. **Logical keys** (:func:`assign_logical_keys`, ARCHITECTURE.md section 5.1): keyed records
   get ``key:<casefold(key)>``, the n-th repetition (n >= 1) of the same key in one artifact
   ``#n``; keyless (PDF) records with a title get
   ``pdf:<H("pdf", title key, first-author family key, year)[:16]>`` (the formula of
   :func:`citeproof.core.rules.fingerprints.pdf_logical_key`); without a title the printed
   label is used (``label:<label>``) and the record gets the reason ``label_only_identity``.
   A keyless record with neither title nor label hashes its normalized reference text in
   place of the title, so its key is still content-derived and order independent.

Every step is pure and idempotent: normalizing normalized records gives the same records.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, Literal

from citeproof.core.diagnostics import diagnostic
from citeproof.core.normalize.dates import MONTH_MACROS, MONTH_NAMES, entry_issued
from citeproof.core.normalize.identifiers import IdentifierExtraction, extract_identifiers
from citeproof.core.normalize.inheritance import Backend, resolve_inheritance
from citeproof.core.normalize.latex import decode_field
from citeproof.core.normalize.names import family_key, parse_name_list
from citeproof.core.normalize.text import clean, scrub_surrogates
from citeproof.core.normalize.titles import TitleSource, title_key
from citeproof.core.refparse.reasons import checked_reasons
from citeproof.model.base import check_deterministic_text
from citeproof.model.bibfile import BibFile
from citeproof.model.enums import Confidence, ParentKind, ProvenanceKind, RecordSourceFormat
from citeproof.model.fields import Alternative, FieldValue, Uncertainty
from citeproof.model.identifiers import IdentifierSet
from citeproof.model.person import Person
from citeproof.model.record import BibRecord, DateParts

__all__ = [
    "BIB_EXPAND",
    "IDENTIFIER_FIELDS",
    "LOGICAL_KEY",
    "NOT_INHERITED_FOR_IDENTIFIERS",
    "PREDEFINED_MACROS",
    "TRANSFORM_IDS",
    "ExpandedValue",
    "RecordViews",
    "assign_logical_keys",
    "build_views",
    "decode_bib_field",
    "decode_bib_fields",
    "expand_raw",
    "keyed_logical_keys",
    "keyless_logical_key",
    "macro_table",
    "normalize_records",
    "pdf_logical_key",
]

#: ``@string`` and ``#`` expansion of a ``.bib`` value.
BIB_EXPAND: Final = "bib.expand@1"
#: Logical key assignment.
LOGICAL_KEY: Final = "normalize.logical_key@1"
TRANSFORM_IDS: Final[tuple[str, ...]] = (BIB_EXPAND, LOGICAL_KEY)

#: pybtex/plain.bst predefined month macros (``jan`` -> ``January``).
PREDEFINED_MACROS: Final[Mapping[str, str]] = MappingProxyType(
    {macro: name.capitalize() for macro, name in zip(MONTH_MACROS, MONTH_NAMES, strict=True)}
)

#: Fields that can hold an identifier (their undefined values make the identifier view uncertain).
IDENTIFIER_FIELDS: Final[frozenset[str]] = frozenset(
    {
        "arxiv",
        "dblp",
        "doi",
        "eissn",
        "eprint",
        "isbn",
        "issn",
        "openalex",
        "pmcid",
        "pmid",
        "s2",
        "s2_corpus",
        "url",
    }
)

#: Fields inherited through ``crossref`` that identify the parent work, not the child.
NOT_INHERITED_FOR_IDENTIFIERS: Final[frozenset[str]] = frozenset(
    {
        "archiveprefix",
        "arxiv",
        "dblp",
        "doi",
        "eprint",
        "eprinttype",
        "howpublished",
        "note",
        "openalex",
        "pmcid",
        "pmid",
        "s2",
        "s2_corpus",
        "url",
    }
)

_BIB_FORMATS: Final = frozenset({RecordSourceFormat.BIBTEX_ENTRY, RecordSourceFormat.BIBLATEX_ENTRY})
_DATE_FIELDS: Final = ("date", "year", "month", "day")

_UNDEFINED_MACRO: Final = "undefined_macro_in_value"
_UNKNOWN_MACRO: Final = "unknown_macro_dropped"
_NAME_UNPARSEABLE: Final = "name_unparseable"
_AUTHORS_TRUNCATED: Final = "author_list_truncated"
_ID_UNPARSEABLE: Final = "identifier_unparseable"
_DOI_ALTERNATIVES: Final = "doi_reading_alternatives"
_DATE_UNPARSEABLE: Final = "date_unparseable"
_YEAR_AMBIGUOUS: Final = "year_ambiguous"
_LABEL_ONLY: Final = "label_only_identity"

#: Reasons that lose no information: the view stays ``high``.
_HIGH_REASONS: Final = frozenset({_AUTHORS_TRUNCATED, "year_suffix_letter", "line_break_in_identifier"})


# -- @string / '#' expansion -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ExpandedValue:
    """A raw ``.bib`` value after ``#`` concatenation and macro replacement.

    ``latex`` is ``None`` when a macro is undefined (``undefined`` lists them, lower-cased, in
    order of first use). ``malformed`` is set when the raw value is not a valid sequence of
    ``#``-joined parts; ``latex`` is then the raw text itself."""

    latex: str | None
    undefined: tuple[str, ...] = ()
    malformed: bool = False


def _group_end(raw: str, pos: int, closer: str) -> int | None:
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


_BARE_STOP: Final = frozenset(" \t\r\n\f\v#,{}\"=()'%")


def _split(raw: str) -> list[tuple[Literal["text", "macro"], str]] | None:
    """``#``-separated parts of a raw value (same grammar as the ``.bib`` reader)."""
    parts: list[tuple[Literal["text", "macro"], str]] = []
    i = 0
    n = len(raw)
    expect_part = True
    while True:
        while i < n and raw[i].isspace():
            i += 1
        if i >= n:
            return parts if parts and not expect_part else None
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
            parts.append(("text", raw[i + 1 : end - 1]))
            i = end
        else:
            j = i
            while j < n and raw[j] not in _BARE_STOP:
                j += 1
            if j == i:
                return None
            token = raw[i:j]
            parts.append(("text", token) if token.isdigit() else ("macro", token))
            i = j
        expect_part = False


def expand_raw(raw: str, macros: Mapping[str, str]) -> ExpandedValue:
    """Expand one raw ``.bib`` value (pybtex semantics). ``macros`` maps lower-case macro names
    to their LaTeX values; :data:`PREDEFINED_MACROS` apply unless overridden. Whitespace runs
    are collapsed to one space, as BibTeX does when it reads a value."""
    text = scrub_surrogates(raw)
    parts = _split(text)
    if parts is None:
        stripped = text.strip()
        if len(stripped) >= 2 and stripped[0] == "{" and stripped[-1] == "}":
            stripped = stripped[1:-1]
        return ExpandedValue(" ".join(stripped.split()), malformed=True)
    out: list[str] = []
    undefined: list[str] = []
    for kind, part in parts:
        if kind == "macro":
            name = part.lower()
            value = macros.get(name, PREDEFINED_MACROS.get(name))
            if value is None:
                if name not in undefined:
                    undefined.append(name)
                continue
            out.append(value)
        else:
            out.append(part)
    if undefined:
        return ExpandedValue(None, tuple(undefined))
    return ExpandedValue(" ".join("".join(out).split()))


def macro_table(bib_file: BibFile | None, before: int | None = None) -> dict[str, str]:
    """The ``@string`` table of one artifact: lower-case name -> LaTeX value.

    BibTeX expands a macro when it reads the entry, so an entry at byte ``before`` sees only
    the definitions that start before it (the latest one per name); a macro defined only
    after the entry is undefined for it. ``before=None`` gives the table at the end of the
    file. The reader expands each definition in file order; a definition it could not expand
    (it uses a predefined month macro, or an undefined macro) is expanded again here with
    :data:`PREDEFINED_MACROS` and the definitions that precede it."""
    if bib_file is None:
        return {}
    history = bib_file.macro_history or tuple(sorted(bib_file.macros, key=lambda m: m.span.start))
    table: dict[str, str] = {}
    for macro in history:
        if before is not None and macro.span.start >= before:
            break
        if macro.value is not None:
            table[macro.name] = macro.value
            continue
        expanded = expand_raw(macro.raw, table)
        if expanded.latex is not None and not expanded.malformed:
            table[macro.name] = expanded.latex
        else:
            table.pop(macro.name, None)
    return {name: table[name] for name in sorted(table)}


# -- field values ------------------------------------------------------------------------------


def _min_confidence(values: Iterable[Confidence]) -> Confidence:
    return min(values, key=lambda c: c.rank, default=Confidence.EXACT)


def decode_bib_field(fv: FieldValue, macros: Mapping[str, str]) -> tuple[FieldValue, tuple[str, ...]]:
    """Expand and decode one raw ``.bib`` field. Returns the field with ``value``,
    ``uncertainty`` and ``provenance.transforms`` set, and the undefined macros it uses.
    A field without ``raw`` is returned unchanged."""
    if fv.raw is None:
        return fv, ()
    expanded = expand_raw(fv.raw, macros)
    if expanded.latex is None:
        uncertainty = Uncertainty(confidence=Confidence.UNKNOWN, reasons=checked_reasons([_UNDEFINED_MACRO]))
        value: str | None = None
        transforms: tuple[str, ...] = (BIB_EXPAND,)
    else:
        decoded = decode_field(fv.name, expanded.latex)
        value = decoded.text
        transforms = (BIB_EXPAND, *decoded.transforms)
        if decoded.reasons:
            uncertainty = Uncertainty(confidence=Confidence.MEDIUM, reasons=checked_reasons(decoded.reasons))
        else:
            uncertainty = Uncertainty()
    provenance = fv.provenance.model_copy(update={"transforms": transforms})
    out = fv.model_copy(update={"value": value, "uncertainty": uncertainty, "provenance": provenance})
    return out, expanded.undefined


_DIVISION_SLASH: Final = chr(0x2215)
_TIMES: Final = chr(0x00D7)


def _safe(value: str) -> str:
    try:
        return check_deterministic_text(value)
    except ValueError:
        return value.replace("/", _DIVISION_SLASH).replace("0x", "0" + _TIMES)


def decode_bib_fields(record: BibRecord, macros: Mapping[str, str]) -> BibRecord:
    """Decode every own and duplicate field of a ``.bib`` entry (step 1 of the module
    docstring) and replace its ``bib.undefined_macro`` diagnostics. Other records are
    returned unchanged."""
    if record.source_format not in _BIB_FORMATS:
        return record
    diags = [d for d in record.diagnostics if d.code != "bib.undefined_macro"]
    reported: set[str] = set()
    fields: dict[str, FieldValue] = {}
    for name, fv in record.fields.items():
        decoded, undefined = decode_bib_field(fv, macros)
        fields[name] = decoded
        for macro in undefined:
            if macro not in reported:
                reported.add(macro)
                diags.append(
                    diagnostic("bib.undefined_macro", {"macro": _safe(macro)}, fv.provenance.location)
                )
    duplicates = tuple(decode_bib_field(fv, macros)[0] for fv in record.duplicate_fields)
    return record.model_copy(
        update={"fields": fields, "duplicate_fields": duplicates, "diagnostics": tuple(diags)}
    )


# -- views ---------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RecordViews:
    """The structured views of one record (:func:`build_views`). ``extraction`` is the full
    identifier extraction (every DOI occurrence, invalid values) for rules that need it."""

    authors: tuple[Person, ...]
    editors: tuple[Person, ...]
    identifiers: IdentifierSet
    issued: DateParts | None
    view_uncertainty: dict[str, Uncertainty]
    extraction: IdentifierExtraction | None = None


def _make_uncertainty(
    confidence: Confidence,
    reasons: Iterable[str],
    sources: Iterable[Uncertainty] = (),
    alternatives: Sequence[Alternative] = (),
) -> Uncertainty | None:
    """Merge a parse result with the source fields' uncertainty; ``None`` if nothing to say."""
    all_reasons = set(reasons)
    confidences = [confidence]
    for unc in sources:
        all_reasons.update(unc.reasons)
        confidences.append(unc.confidence)
    merged = _min_confidence(confidences)
    if merged is Confidence.EXACT and not all_reasons and not alternatives:
        return None
    if merged is Confidence.EXACT and (all_reasons or alternatives):
        merged = Confidence.HIGH
    return Uncertainty(
        confidence=merged, reasons=checked_reasons(sorted(all_reasons)), alternatives=tuple(alternatives)
    )


def _parse_confidence(reasons: Iterable[str]) -> Confidence:
    lowered = set(reasons) - _HIGH_REASONS
    if lowered:
        return Confidence.MEDIUM
    return Confidence.HIGH if reasons else Confidence.EXACT


LatexOf = Callable[[FieldValue], str | None]


def _names_view(fv: FieldValue | None, latex_of: LatexOf) -> tuple[tuple[Person, ...], Uncertainty | None]:
    if fv is None:
        return (), None
    latex = latex_of(fv)
    if latex is None:
        reasons = fv.uncertainty.reasons or (_UNDEFINED_MACRO,)
        return (), Uncertainty(confidence=Confidence.UNKNOWN, reasons=checked_reasons(reasons))
    if not latex.strip():
        return (), _make_uncertainty(Confidence.EXACT, (), (fv.uncertainty,))
    parsed = parse_name_list(latex)
    if not parsed.persons and not parsed.truncated:
        failed = {*parsed.reasons, *fv.uncertainty.reasons, _NAME_UNPARSEABLE}
        return (), Uncertainty(confidence=Confidence.UNKNOWN, reasons=checked_reasons(sorted(failed)))
    unc = _make_uncertainty(_parse_confidence(parsed.reasons), parsed.reasons, (fv.uncertainty,))
    return parsed.with_marker(), unc


def _identifier_view(
    effective: Mapping[str, FieldValue], crossref_parents: frozenset[str]
) -> tuple[IdentifierExtraction, Uncertainty | None, bool]:
    """Returns the extraction, its uncertainty and whether any identifier field was present."""
    values: dict[str, str] = {}
    field_reasons: dict[str, tuple[str, ...]] = {}
    field_alts: dict[str, tuple[Alternative, ...]] = {}
    undefined = False
    present = False
    sources: list[Uncertainty] = []
    for name in sorted(effective):
        fv = effective[name]
        origin = fv.provenance.inherited_from
        if (
            origin is not None
            and origin in crossref_parents
            and name in NOT_INHERITED_FOR_IDENTIFIERS
            and fv.provenance.kind is ProvenanceKind.INHERITED
        ):
            continue
        if fv.value is None:
            if name in IDENTIFIER_FIELDS:
                undefined = True
                present = True
            continue
        values[name] = fv.value
        if fv.uncertainty.reasons:
            field_reasons[name] = fv.uncertainty.reasons
        if fv.uncertainty.alternatives:
            field_alts[name] = fv.uncertainty.alternatives
        if name in IDENTIFIER_FIELDS and fv.value.strip():
            present = True
            sources.append(fv.uncertainty)
    extraction = extract_identifiers(values, field_reasons=field_reasons, field_alternatives=field_alts)
    reasons = set(extraction.reasons)
    alternatives: list[Alternative] = []
    for occurrence in extraction.dois:
        result = occurrence.result
        for reading in result.readings:
            if reading != extraction.identifiers.doi and all(a.reading != reading for a in alternatives):
                alternatives.append(Alternative(reading=reading))
        if len(result.readings) > 1:
            reasons.add(_DOI_ALTERNATIVES)
    if extraction.invalid:
        reasons.add(_ID_UNPARSEABLE)
    if undefined:
        reasons.add(_UNDEFINED_MACRO)
    present = present or bool(extraction.dois) or bool(extraction.arxiv_ids)
    if (extraction.invalid or undefined) and extraction.identifiers.is_empty():
        unc: Uncertainty | None = Uncertainty(
            confidence=Confidence.UNKNOWN,
            reasons=checked_reasons(sorted(reasons | {r for s in sources for r in s.reasons})),
            alternatives=tuple(alternatives),
        )
    else:
        unc = _make_uncertainty(_parse_confidence(reasons), reasons, sources, alternatives)
    return extraction, unc, present


def _issued_view(effective: Mapping[str, FieldValue]) -> tuple[DateParts | None, Uncertainty | None, bool]:
    present = [effective[n] for n in _DATE_FIELDS if n in effective]
    main = [fv for fv in present if fv.name in ("date", "year")]
    if not main:
        return None, None, False
    values = {fv.name: fv.value for fv in present if fv.value is not None}
    if all(not (fv.value or "").strip() for fv in main) and all(fv.value is not None for fv in main):
        return None, None, False
    result = entry_issued(values)
    reasons = set(result.reasons)
    if any(fv.value is None for fv in present):
        reasons.add(_UNDEFINED_MACRO)
    sources = [fv.uncertainty for fv in present]
    if result.issued is None:
        if not reasons:
            reasons.add(_DATE_UNPARSEABLE)
        reasons.update(r for s in sources for r in s.reasons)
        return (
            None,
            Uncertainty(confidence=Confidence.UNKNOWN, reasons=checked_reasons(sorted(reasons))),
            True,
        )
    alternatives = [Alternative(reading=str(y)) for y in result.year_alternatives]
    if alternatives:
        reasons.add(_YEAR_AMBIGUOUS)
    return result.issued, _make_uncertainty(_parse_confidence(reasons), reasons, sources, alternatives), True


def build_views(record: BibRecord, latex_of: LatexOf | None = None) -> RecordViews:
    """Derive the structured views of one record from its effective fields (step 3).

    ``latex_of`` returns the LaTeX text of a field for name splitting (for ``.bib`` entries
    the macro-expanded raw value, ``None`` if it cannot be expanded); the default uses the
    decoded value, else the raw text."""
    get_latex: LatexOf = latex_of or (lambda fv: fv.value if fv.value is not None else fv.raw)
    effective = record.effective_fields()
    keep_existing = record.source_format not in _BIB_FORMATS
    uncertainty: dict[str, Uncertainty] = {}

    def keep(view: str) -> None:
        if keep_existing and view in record.view_uncertainty:
            uncertainty[view] = record.view_uncertainty[view]

    authors, unc = _names_view(effective.get("author"), get_latex)
    if "author" not in effective and keep_existing:
        authors = record.authors
        keep("authors")
    elif unc is not None:
        uncertainty["authors"] = unc
    editors, unc = _names_view(effective.get("editor"), get_latex)
    if "editor" not in effective and keep_existing:
        editors = record.editors
        keep("editors")
    elif unc is not None:
        uncertainty["editors"] = unc

    crossref_parents = frozenset(
        p.record_id for p in record.parents if p.kind is ParentKind.CROSSREF and p.record_id is not None
    )
    extraction, unc, present = _identifier_view(effective, crossref_parents)
    identifiers = extraction.identifiers
    if not present and keep_existing:
        identifiers = record.identifiers
        keep("identifiers")
    elif unc is not None:
        uncertainty["identifiers"] = unc

    issued, unc, present = _issued_view(effective)
    if not present and keep_existing:
        issued = record.issued
        keep("issued")
    elif unc is not None:
        uncertainty["issued"] = unc
    keep("entry_type")
    return RecordViews(
        authors=authors,
        editors=editors,
        identifiers=identifiers,
        issued=issued,
        view_uncertainty={k: uncertainty[k] for k in sorted(uncertainty)},
        extraction=extraction,
    )


# -- logical keys --------------------------------------------------------------------------------


def _h(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


def keyed_logical_keys(keys: Sequence[str]) -> tuple[str, ...]:
    """Logical keys for the keyed records of ONE artifact, given in file order."""
    seen: dict[str, int] = {}
    out: list[str] = []
    for key in keys:
        folded = " ".join(key.split()).casefold() or "?"  # a malformed key may hold line breaks
        n = seen.get(folded, 0)
        seen[folded] = n + 1
        out.append(f"key:{folded}" if n == 0 else f"key:{folded}#{n}")
    return tuple(out)


def pdf_logical_key(normalized_title: str, first_author_family: str | None, year: int | None) -> str:
    """``pdf:<H("pdf", title, family, year)[:16]>`` over already normalized inputs."""
    return "pdf:" + _h("pdf", normalized_title, first_author_family or "", str(year or ""))[:16]


def _first_family(record: BibRecord) -> str | None:
    for person in record.authors:
        if not person.is_others:
            return family_key(person) or None
    return None


def keyless_logical_key(record: BibRecord) -> tuple[str, bool]:
    """The logical key of a record without a citation key, and whether it rests on the printed
    label only (step 4 of the module docstring)."""
    fv = record.fields.get("title") or record.inherited.get("title")
    title = title_key(fv.value, TitleSource.PLAIN) if fv is not None and fv.value else ""
    year = record.issued.year if record.issued is not None else None
    if title:
        return pdf_logical_key(title, _first_family(record), year), False
    label = " ".join((record.label or "").split())
    if label:
        return f"label:{label}", True
    text = clean(record.raw_text).casefold()
    return pdf_logical_key(text, _first_family(record), year), False


def assign_logical_keys(records: Sequence[BibRecord]) -> tuple[BibRecord, ...]:
    """Set ``logical_key`` on every record (step 4). Repetitions of a key are counted per
    artifact in ordinal order; a record whose identity rests on its label gets the reason
    ``label_only_identity`` (and loses it when it no longer does)."""
    by_artifact: dict[str, list[int]] = {}
    for i, rec in enumerate(records):
        if rec.key is not None:
            by_artifact.setdefault(rec.artifact_id, []).append(i)
    keyed: dict[int, str] = {}
    for indices in by_artifact.values():
        ordered = sorted(indices, key=lambda i: records[i].ordinal)
        for i, lk in zip(ordered, keyed_logical_keys([records[i].key or "" for i in ordered]), strict=True):
            keyed[i] = lk
    out: list[BibRecord] = []
    for i, rec in enumerate(records):
        label_only = False
        if i in keyed:
            logical = keyed[i]
        else:
            logical, label_only = keyless_logical_key(rec)
        reasons = set(rec.uncertainty.reasons)
        if label_only:
            reasons.add(_LABEL_ONLY)
        else:
            reasons.discard(_LABEL_ONLY)
        update: dict[str, object] = {"logical_key": logical}
        if tuple(sorted(reasons)) != rec.uncertainty.reasons:
            confidence = rec.uncertainty.confidence
            if not reasons and confidence.rank < Confidence.HIGH.rank:
                confidence = Confidence.HIGH
            update["uncertainty"] = rec.uncertainty.model_copy(
                update={"reasons": checked_reasons(sorted(reasons)), "confidence": confidence}
            )
        out.append(rec.model_copy(update=update))
    return tuple(out)


# -- the whole step ------------------------------------------------------------------------------


def normalize_records(
    records: Sequence[BibRecord],
    bib_files: Iterable[BibFile] = (),
    *,
    backend: Backend | None = None,
) -> tuple[BibRecord, ...]:
    """Normalize all records of one run (module docstring steps 1-4), in the given order.

    ``bib_files`` supply the ``@string`` tables (matched by ``artifact_id``); ``backend``
    (``bibtex`` or ``biber``) selects the inheritance semantics, ``None`` uses each entry's
    dialect. The result is re-validated by the model, so every invariant of
    :class:`BibRecord` holds."""
    files: dict[str, BibFile] = {bf.artifact_id[:16]: bf for bf in bib_files}
    entry_start: dict[str, int] = {
        block.record_id: block.span.start
        for bf in files.values()
        for block in bf.blocks
        if block.record_id is not None
    }
    tables: dict[tuple[str, int | None], dict[str, str]] = {}

    def macros_for(record_id: str) -> Mapping[str, str]:
        prefix = record_id.split(":", 1)[0]
        bib_file = files.get(prefix)
        if bib_file is None:
            return {}
        start = entry_start.get(record_id)
        history = bib_file.macro_history or bib_file.macros
        # Entries between the same two definitions share one table.
        preceding = None if start is None else sum(1 for m in history if m.span.start < start)
        key = (prefix, preceding)
        if key not in tables:
            tables[key] = macro_table(bib_file, before=start)
        return tables[key]

    decoded = [decode_bib_fields(rec, macros_for(rec.record_id)) for rec in records]
    inherited = resolve_inheritance(decoded, backend=backend)
    with_views: list[BibRecord] = []
    for rec in inherited:
        latex_of: LatexOf | None = None
        if rec.source_format in _BIB_FORMATS:
            rid = rec.record_id

            def latex_of_bib(fv: FieldValue, rid: str = rid) -> str | None:
                if fv.raw is None:
                    return fv.value
                origin = fv.provenance.inherited_from or rid
                return expand_raw(fv.raw, macros_for(origin)).latex

            latex_of = latex_of_bib
        views = build_views(rec, latex_of)
        with_views.append(
            rec.model_copy(
                update={
                    "authors": views.authors,
                    "editors": views.editors,
                    "identifiers": views.identifiers,
                    "issued": views.issued,
                    "view_uncertainty": views.view_uncertainty,
                }
            )
        )
    keyed = assign_logical_keys(with_views)
    return tuple(BibRecord.model_validate(rec.model_dump()) for rec in keyed)
