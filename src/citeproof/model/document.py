"""Input artifacts and the parsed manuscript/document model (output of the ingest+extract stages)."""

from __future__ import annotations

from pydantic import Field, model_validator

from citeproof.model.base import CPModel, RelPath, Sha256Hex
from citeproof.model.bibfile import BibFile
from citeproof.model.citation import CitationOccurrence, occurrence_sort_key
from citeproof.model.enums import InputFormat, InputRole, StyleKind
from citeproof.model.fields import Diagnostic, Provenance
from citeproof.model.person import Person
from citeproof.model.record import BibRecord

__all__ = ["Document", "InputArtifact", "StyleRef"]


class InputArtifact(CPModel):
    artifact_id: Sha256Hex = Field(description="SHA-256 of the exact input bytes.")
    path: RelPath
    format: InputFormat
    role: InputRole
    size: int = Field(ge=0)
    encoding: str | None = Field(default=None, description="Detected text encoding; None for binary (PDF).")


class StyleRef(CPModel):
    """A citation style: ``name`` is a .bst basename or CSL id.

    ``sha256`` is the content hash of the style file actually used (kpsewhich-resolved
    .bst, vendored CSL, or user file); it is recorded in the RunManifest so a user style
    named by a config path is covered by the determinism guarantee. ``artifact_id`` is
    set for style files given as inputs.
    """

    kind: StyleKind
    name: str
    sha256: Sha256Hex | None = Field(default=None, description="None only before resolution.")
    artifact_id: Sha256Hex | None = None
    source: str = Field(description="'kpsewhich', 'csl-snapshot@<sha>', or 'user'.")


class Document(CPModel):
    """Everything extracted from the inputs of one run, before any network access."""

    artifacts: tuple[InputArtifact, ...]
    records: tuple[BibRecord, ...] = ()
    citations: tuple[CitationOccurrence, ...] = ()
    detected_style: StyleRef | None = Field(
        default=None, description="From \\bibliographystyle / .bcf / PDF heuristics."
    )
    page_count: int | None = Field(default=None, ge=0)
    bib_files: tuple[BibFile, ...] = Field(
        default=(), description="Lossless file structure of every .bib input (blocks, macros, directives)."
    )
    manuscript_authors: tuple[Person, ...] = Field(
        default=(),
        description="Authors of the manuscript itself (self-citation metric). Empty = unknown; "
        "the metric is then not applicable.",
    )
    manuscript_authors_provenance: Provenance | None = Field(
        default=None,
        description="\\author in .tex (input), PDF title page (extracted, with uncertainty) or "
        "[manuscript] authors in config (user).",
    )
    diagnostics: tuple[Diagnostic, ...] = ()

    @model_validator(mode="after")
    def _sorted(self) -> Document:
        ids = [a.artifact_id for a in self.artifacts]
        if ids != sorted(ids):
            raise ValueError("artifacts must be sorted by artifact_id")
        rec = [(r.artifact_id, r.ordinal) for r in self.records]
        if rec != sorted(rec):
            raise ValueError("records must be sorted by (artifact_id, ordinal)")
        occ = [occurrence_sort_key(c.occurrence_id) for c in self.citations]
        if occ != sorted(occ):
            raise ValueError("citations must be sorted by occurrence id (artifact prefix, numeric ordinal)")
        bf = [b.artifact_id for b in self.bib_files]
        if bf != sorted(set(bf)) or not set(bf) <= set(ids):
            raise ValueError("bib_files must be unique, sorted and belong to input artifacts")
        if bool(self.manuscript_authors) != (self.manuscript_authors_provenance is not None):
            raise ValueError("manuscript_authors and their provenance are given together")
        return self
