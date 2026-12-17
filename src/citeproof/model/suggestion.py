"""Manuscript correction suggestions and review-required reasons (report outputs).

Page numbers come from a PDF (physical page + ``/PageLabels`` label) or from a
``.synctex`` file mapping .tex lines to pages. When neither is available the suggestion
has ``location.pdf_page`` None and ``page_unavailable_reason`` set; it never guesses.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from citeproof.model.base import CPModel, SortedStrs
from citeproof.model.evidence import EvidenceRef
from citeproof.model.location import SourceLocation

__all__ = ["ManuscriptSuggestion", "ReviewRequired"]


class ManuscriptSuggestion(CPModel):
    location: SourceLocation
    page_unavailable_reason: Literal["no_pdf_or_synctex", "location_not_mapped"] | None = None
    record_id: str | None = None
    key: str | None = None
    rule_ids: SortedStrs = Field(min_length=1)
    original_text: str
    proposed_text: str | None = Field(description="None = needs manual action (no deterministic proposal).")
    evidence: tuple[EvidenceRef, ...] = ()

    @model_validator(mode="after")
    def _page(self) -> ManuscriptSuggestion:
        if (self.location.pdf_page is None) != (self.page_unavailable_reason is not None):
            raise ValueError("page_unavailable_reason is required iff no page number is known")
        return self


class ReviewRequired(CPModel):
    """Why a record goes into the review-required .bib (one row per record, reasons sorted)."""

    record_id: str
    key: str | None
    reasons: SortedStrs = Field(min_length=1, description="e.g. 'verdict:UNRESOLVED', 'extraction:low'.")
