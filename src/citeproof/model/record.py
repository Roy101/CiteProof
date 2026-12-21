"""BibRecord: the canonical, normalized reference, whatever its source format."""

from __future__ import annotations

from pydantic import Field, model_validator

from citeproof.model.base import OMIT_IF_NONE, CPModel, Sha256Hex
from citeproof.model.enums import (
    KEYLESS_SOURCE_FORMATS,
    ParentKind,
    ProvenanceKind,
    ReadTier,
    RecordSourceFormat,
)
from citeproof.model.fields import Diagnostic, FieldValue, Uncertainty
from citeproof.model.identifiers import IdentifierSet
from citeproof.model.location import SourceLocation
from citeproof.model.person import Person

__all__ = ["VIEW_NAMES", "BibRecord", "DateParts", "ParentRef", "record_sort_key"]

#: Structured views that may carry their own uncertainty (``BibRecord.view_uncertainty``).
VIEW_NAMES: tuple[str, ...] = ("authors", "editors", "identifiers", "issued", "entry_type")


class DateParts(CPModel):
    year: int = Field(ge=1, le=9999)
    month: int | None = Field(default=None, ge=1, le=12)
    day: int | None = Field(default=None, ge=1, le=31)

    @model_validator(mode="after")
    def _day_needs_month(self) -> DateParts:
        if self.day is not None and self.month is None:
            raise ValueError("day requires month")
        return self


class ParentRef(CPModel):
    """A crossref/xdata/xref link from an entry to a parent entry (``key`` as written)."""

    kind: ParentKind
    key: str = Field(min_length=1)
    record_id: str | None = Field(default=None, description="Resolved parent record; None if missing.")


def record_sort_key(record_id: str) -> tuple[str, int]:
    """Total order for record ids ``<16 hex>:<ordinal>`` (numeric ordinal, not lexicographic)."""
    prefix, _, ordinal = record_id.partition(":")
    return (prefix, int(ordinal) if ordinal.isdigit() else -1)


class BibRecord(CPModel):
    """One reference from one input artifact.

    * ``record_id`` = ``"<artifact_id[:16]>:<ordinal>"``: a DISPLAY and in-run join id,
      stable only for identical input bytes. Anything that must survive edits of the
      bibliography (approvals, baselines, suppressions) uses ``logical_key`` instead.
    * ``logical_key`` (set by :mod:`citeproof.core.normalize.records`): for keyed records
      ``key:<casefold(key)>``, suffixed ``#<n>`` for the n-th (n >= 1) repetition of the
      same key in the artifact; for keyless PDF records ``pdf:<H(normalized title,
      first-author family, year)[:16]>``; only when the title is UNKNOWN does it fall back
      to ``label:<printed label>`` with the uncertainty reason ``label_only_identity``.
    * ``key`` is the citation key (BibTeX/BBL/LaTeX) and ``None`` for keyless records (PDF
      references and references of a plain-text list, :data:`KEYLESS_SOURCE_FORMATS`);
      ``label`` is the printed label (``"[12]"``, ``"Smith et al., 2020"``) when known.
    * ``fields`` holds the entry's OWN fields (custom ones included), keyed by lower-case
      field name. Values inherited through ``parents`` (crossref/xdata) are in
      ``inherited`` with provenance kind ``inherited``; the effective view is
      ``{**inherited, **fields}`` (see :meth:`effective_fields`). Writers only ever edit
      ``fields``; a correction to an inherited value targets the parent record.
    * ``duplicate_fields`` keeps every repeated occurrence of a field after the first (the
      first is in ``fields``), so CP-SYN duplicate-field checks and lossless output work.
    * Structured views (``authors``, ``editors``, ``identifiers``, ``issued``) are derived
      by :mod:`citeproof.core.normalize` only (the reader emits raw fields). Their own
      uncertainty is in ``view_uncertainty`` so a rule can tell "absent in the source"
      (view empty, no entry) from "could not parse" (view empty, confidence UNKNOWN).
    * ``raw_text`` is the exact source text of the entry/reference (decoded with
      ``surrogateescape`` so byte-preserving writers can recover the bytes).
    * ``entry_close_offset`` is the byte offset of the entry's closing delimiter; ADD
      diffs insert before it.
    * ``read_tier`` says how reliably a reference of a plain-text list was read
      (:class:`~citeproof.model.enums.ReadTier`); ``None`` for every other source. It bounds
      the verdicts the record may receive (VERIFICATION_PROTOCOL.md section 7.3).
    * ``entry_text`` is the text a reference of a plain-text list was read from: its lines
      joined and de-hyphenated, without the printed label. The ``text_span`` of its fields
      index this text (``raw_text`` keeps the user's text exactly as given). ``None`` for every
      other source.
    """

    record_id: str = Field(pattern=r"^[0-9a-f]{16}:[0-9]+$")
    artifact_id: Sha256Hex
    ordinal: int = Field(ge=0, description="0-based position of the entry in its artifact.")
    source_format: RecordSourceFormat
    key: str | None = None
    label: str | None = None
    logical_key: str | None = Field(
        default=None, pattern=r"^(key:.+|pdf:[0-9a-f]{16}|label:.+)$", description="See class docstring."
    )
    entry_type: str = Field(pattern=r"^[a-z]+$", description="Normalized lowercase type, e.g. 'article'.")
    original_entry_type: str = Field(description="Type exactly as written, e.g. 'Article'.")
    fields: dict[str, FieldValue] = Field(default_factory=dict)
    duplicate_fields: tuple[FieldValue, ...] = ()
    parents: tuple[ParentRef, ...] = ()
    inherited: dict[str, FieldValue] = Field(default_factory=dict)
    authors: tuple[Person, ...] = ()
    editors: tuple[Person, ...] = ()
    identifiers: IdentifierSet = IdentifierSet()
    issued: DateParts | None = None
    view_uncertainty: dict[str, Uncertainty] = Field(default_factory=dict)
    raw_text: str
    location: SourceLocation
    entry_close_offset: int | None = Field(default=None, ge=0)
    uncertainty: Uncertainty = Uncertainty()
    diagnostics: tuple[Diagnostic, ...] = ()
    read_tier: ReadTier | None = Field(default=None, exclude_if=OMIT_IF_NONE)
    entry_text: str | None = Field(default=None, exclude_if=OMIT_IF_NONE)

    @model_validator(mode="after")
    def _invariants(self) -> BibRecord:
        if not self.record_id.startswith(self.artifact_id[:16] + ":"):
            raise ValueError("record_id must start with artifact_id[:16]")
        if int(self.record_id.split(":", 1)[1]) != self.ordinal:
            raise ValueError("record_id ordinal mismatch")
        for name, fv in self.fields.items():
            if fv.name != name:
                raise ValueError(f"fields[{name!r}].name is {fv.name!r}")
            if fv.provenance.kind is ProvenanceKind.INHERITED:
                raise ValueError("inherited values belong in 'inherited', not 'fields'")
        for name, fv in self.inherited.items():
            if fv.name != name or fv.provenance.kind is not ProvenanceKind.INHERITED:
                raise ValueError(f"inherited[{name!r}] must be named {name!r} with provenance 'inherited'")
            if name in self.fields:
                raise ValueError(f"{name!r} is both an own and an inherited field (own fields win)")
        for fv in self.duplicate_fields:
            if fv.name not in self.fields:
                raise ValueError(f"duplicate field {fv.name!r} has no first occurrence in 'fields'")
        for view in self.view_uncertainty:
            if view not in VIEW_NAMES:
                raise ValueError(f"view_uncertainty key {view!r} is not one of {VIEW_NAMES}")
        keyless = self.source_format in KEYLESS_SOURCE_FORMATS
        if not keyless and not self.key:
            raise ValueError("records other than PDF and text references must carry a citation key")
        if keyless and self.key is not None:
            raise ValueError("PDF and text references have no citation key (use label / logical_key)")
        text = self.source_format is RecordSourceFormat.TEXT_REFERENCE
        if text and self.read_tier is None:
            raise ValueError("text references carry a read_tier")
        if not text and self.read_tier not in (None, ReadTier.STRUCTURED):
            raise ValueError(f"read_tier {self.read_tier} is for text references only")
        if not text and self.entry_text is not None:
            raise ValueError("entry_text is for text references only")
        return self

    def field_value(self, name: str) -> str | None:
        """Effective (own, else inherited) decoded value of a field."""
        fv = self.fields.get(name) or self.inherited.get(name)
        return None if fv is None else fv.value

    def effective_fields(self) -> dict[str, FieldValue]:
        """Own fields over inherited ones (bibtex/biber inheritance already applied)."""
        return {**self.inherited, **self.fields}
