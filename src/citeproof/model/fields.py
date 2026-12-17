"""Field values with provenance and explicit uncertainty, plus parse diagnostics."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from citeproof.model.base import CPModel, DeterministicText, SortedStrs
from citeproof.model.enums import Confidence, ProvenanceKind
from citeproof.model.evidence import EvidenceRef
from citeproof.model.location import ByteSpan, SourceLocation

__all__ = ["Alternative", "Diagnostic", "FieldValue", "Provenance", "Uncertainty"]


class Alternative(CPModel):
    """One competing reading: a different value, or a different assignment of text to fields."""

    reading: str | None = Field(default=None, description="Alternative value of this one field.")
    field_assignments: dict[str, str] = Field(
        default_factory=dict,
        description="Alternative split of the reference text into fields, e.g. {'title': .., 'journal': ..}.",
    )

    @model_validator(mode="after")
    def _non_empty(self) -> Alternative:
        if self.reading is None and not self.field_assignments:
            raise ValueError("an alternative needs a reading or field assignments")
        return self


class Uncertainty(CPModel):
    """Explicit, ordinal uncertainty. ``reasons`` are stable codes, never free-form guesses.

    Reason codes are registered in :mod:`citeproof.core.refparse.reasons`, e.g.
    ``dehyphenation_ambiguous``, ``field_boundary_ambiguous``, ``ligature_unmapped``,
    ``cid_glyph_unmapped``, ``column_order_uncertain``, ``entry_split_by_indent``,
    ``outside_page_box``, ``label_only_identity``.
    """

    confidence: Confidence = Confidence.EXACT
    reasons: SortedStrs = ()
    alternatives: tuple[Alternative, ...] = Field(
        default=(), description="Competing readings, in deterministic grammar order."
    )

    @model_validator(mode="after")
    def _reasons_required(self) -> Uncertainty:
        if self.confidence not in (Confidence.EXACT, Confidence.HIGH) and not self.reasons:
            raise ValueError("confidence below 'high' must state at least one reason code")
        return self


class Provenance(CPModel):
    kind: ProvenanceKind
    location: SourceLocation | None = None
    evidence: tuple[EvidenceRef, ...] = ()
    transforms: tuple[str, ...] = Field(
        default=(),
        description="Ordered ids of deterministic transforms, e.g. 'normalize.doi@1', 'latex.decode@1'.",
    )
    rule_ids: SortedStrs = Field(
        default=(), description="Grammar/extraction rule ids that produced the value."
    )
    inherited_from: str | None = Field(
        default=None, description="record_id of the crossref/xdata parent (kind 'inherited' only)."
    )

    @model_validator(mode="after")
    def _provider_needs_evidence(self) -> Provenance:
        if self.kind is ProvenanceKind.PROVIDER and not self.evidence:
            raise ValueError("provider provenance must reference evidence")
        if (self.kind is ProvenanceKind.INHERITED) != (self.inherited_from is not None):
            raise ValueError("inherited_from is required iff provenance kind is 'inherited'")
        return self


Delimiter = Literal["brace", "quote", "bare", "concat"]


class FieldValue(CPModel):
    """One bibliographic field.

    * ``raw`` is the source text (LaTeX, braces kept) used for byte-preserving output;
      ``value`` is the decoded Unicode used for comparison (``None`` = could not be decoded).
    * ``name`` is the lower-cased field name; ``raw_name`` keeps the case as written.
    * Byte-preserving writers work on spans only: ``field_span`` covers ``name = value``
      (used for REMOVE), ``value_span`` covers the value including its delimiters (used for
      CHANGE), ``delimiter`` says how the value was written, and ``macro_refs`` lists the
      @string macros it references (a CHANGE decides whether to keep the macro).
    * ``text_span`` is for extracted records: code-point offsets ``[start, end)`` into
      :attr:`BibRecord.raw_text` that the grammar assigned to this field.
    """

    name: str = Field(pattern=r"^[a-z][a-z0-9_\-]*$")
    raw_name: str | None = None
    raw: str | None = None
    value: str | None = None
    provenance: Provenance
    uncertainty: Uncertainty = Uncertainty()
    delimiter: Delimiter | None = None
    field_span: ByteSpan | None = None
    value_span: ByteSpan | None = None
    macro_refs: tuple[str, ...] = ()
    text_span: tuple[int, int] | None = None

    @model_validator(mode="after")
    def _spans(self) -> FieldValue:
        if self.raw_name is not None and self.raw_name.lower() != self.name:
            raise ValueError("raw_name must equal name up to case")
        if self.value_span is not None and (
            self.field_span is None or not self.field_span.contains(self.value_span)
        ):
            raise ValueError("value_span must lie inside field_span")
        if self.text_span is not None and not (0 <= self.text_span[0] <= self.text_span[1]):
            raise ValueError("text_span must be an ordered pair of non-negative offsets")
        if self.macro_refs and self.delimiter not in ("bare", "concat"):
            raise ValueError("macro references only occur in bare or '#'-concatenated values")
        return self


class Diagnostic(CPModel):
    """A parser/extractor message that is not (yet) a rule Issue, e.g. bibtexparser failed blocks.

    Messages are rendered from a fixed template per ``code`` (catalogue:
    :data:`citeproof.core.diagnostics.TEMPLATES`) with structured ``args``. Exception text
    (``str(exc)``) is never stored: it may contain object addresses or temp paths, which
    would make the result hash nondeterministic. ``args`` values are checked for that.
    """

    code: str = Field(pattern=r"^[a-z][a-z0-9_.\-]*$")
    args: dict[str, DeterministicText] = Field(default_factory=dict)
    location: SourceLocation | None = None
