"""File-level structure of a .bib artifact, for lossless, byte-preserving round trips.

The reader (:mod:`citeproof.formats.bibtex.reader`) produces one :class:`BibFile` per .bib
artifact. Every byte of the file belongs to exactly one block (implicit comments
included), so the writer can reproduce the file from the original bytes plus spans and
edit only the spans a correction touches. Inline suppression directives are parsed here
and handed to :mod:`citeproof.core.rules.suppressions` through :attr:`BibFile.directives`.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from citeproof.model.base import CPModel, Sha256Hex
from citeproof.model.location import ByteSpan, SourceLocation

__all__ = ["BibBlock", "BibFile", "MacroDef", "SuppressionDirective"]

BlockKind = Literal["entry", "string", "preamble", "comment", "implicit_comment", "failed"]


class BibBlock(CPModel):
    """One top-level block. ``record_id`` is set for entries, ``name`` for @string blocks."""

    kind: BlockKind
    span: ByteSpan
    record_id: str | None = None
    name: str | None = None
    diagnostic_codes: tuple[str, ...] = Field(default=(), description="For 'failed' blocks: parse errors.")

    @model_validator(mode="after")
    def _shape(self) -> BibBlock:
        if (self.kind == "entry") != (self.record_id is not None):
            raise ValueError("record_id is required iff kind is 'entry'")
        if (self.kind == "string") != (self.name is not None):
            raise ValueError("name is required iff kind is 'string'")
        return self


class MacroDef(CPModel):
    """An @string definition (name lower-cased; BibTeX macro names are case-insensitive)."""

    name: str = Field(pattern=r"^[a-z0-9_:.+/\-]+$")
    raw: str
    value: str | None = Field(description="Expanded, decoded value; None if expansion failed.")
    span: ByteSpan


class SuppressionDirective(CPModel):
    """``% citeproof-disable-next-entry RULE[,RULE] -- justification`` (inSource suppression).

    ``justification`` is None when missing (that is itself a CP-ENG-001 finding).
    ``target_record_id`` is None when no entry follows (CP-ENG-002 unused directive).
    """

    scope: Literal["next-entry"] = "next-entry"
    rule_ids: tuple[str, ...] = Field(min_length=1)
    justification: str | None = None
    target_record_id: str | None = None
    location: SourceLocation


class BibFile(CPModel):
    artifact_id: Sha256Hex
    dialect: Literal["bibtex", "biblatex"]
    size: int = Field(ge=0)
    blocks: tuple[BibBlock, ...]
    macros: tuple[MacroDef, ...] = ()
    directives: tuple[SuppressionDirective, ...] = ()
    macro_history: tuple[MacroDef, ...] = Field(
        default=(),
        description=(
            "Every @string definition in file order, redefinitions included. BibTeX expands a "
            "macro when it reads the entry, so an entry sees only the definitions before it."
        ),
    )

    @model_validator(mode="after")
    def _tiles_file(self) -> BibFile:
        pos = 0
        for b in self.blocks:
            if b.span.start != pos:
                raise ValueError(f"blocks must tile the file without gaps/overlaps (gap at byte {pos})")
            pos = b.span.end
        if pos != self.size:
            raise ValueError("blocks must cover the whole file")
        names = [m.name for m in self.macros]
        if names != sorted(names) or len(set(names)) != len(names):
            raise ValueError("macros must be unique and sorted by name (last definition wins in reader)")
        starts = [m.span.start for m in self.macro_history]
        if starts != sorted(starts) or len(set(starts)) != len(starts):
            raise ValueError("macro_history must be in file order")
        return self
