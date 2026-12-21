"""Person (author/editor) name model.

Parts follow BibTeX's First/von/Last/Jr split (bibtexparser ``SplitNameParts`` or
pybtex ``Person`` produce them; both match ``format.name$``, docs/research/11 section 1.4).
Comparison keys (ASCII-folded family key with particles, initials) are derived in
:mod:`citeproof.core.normalize.names`, not stored here, so the model stays a faithful
record of the source.
"""

from __future__ import annotations

from pydantic import Field, model_validator

from citeproof.model.base import CPModel

__all__ = ["Person"]


class Person(CPModel):
    """One name as written plus its parsed parts (Unicode, LaTeX already decoded)."""

    raw: str = Field(description="Name exactly as in the source (LaTeX not decoded).")
    given: str | None = Field(default=None, description="BibTeX 'First' part, e.g. 'Kaiming' or 'K.'")
    von: str | None = Field(default=None, description="Particles, e.g. 'van', 'de la'.")
    family: str | None = Field(default=None, description="BibTeX 'Last' part.")
    suffix: str | None = Field(default=None, description="BibTeX 'Jr' part.")
    literal: str | None = Field(
        default=None, description="Corporate or unparseable name kept whole (e.g. '{ATLAS Collaboration}')."
    )
    orcid: str | None = Field(default=None, pattern=r"^[0-9]{4}-[0-9]{4}-[0-9]{4}-[0-9]{3}[0-9X]$")
    is_others: bool = Field(default=False, description="BibTeX 'and others' / 'et al.' truncation marker.")
    dblp_homonym_suffix: str | None = Field(
        default=None,
        pattern=r"^[0-9]{4}$",
        description="DBLP disambiguation suffix ('Wei Wang 0001'), stripped.",
    )

    @model_validator(mode="after")
    def _has_name(self) -> Person:
        if not self.is_others and not (self.family or self.literal):
            raise ValueError("a Person needs 'family' or 'literal' unless it is the 'others' marker")
        if self.literal and (self.given or self.family or self.von or self.suffix):
            raise ValueError("'literal' names must not also carry parsed parts")
        return self
