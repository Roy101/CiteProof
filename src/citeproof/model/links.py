"""Alignment of records across artifacts (PDF reference <-> .bib entry <-> .bbl item).

Produced by :mod:`citeproof.core.consistency.alignment` in this order: identical keys,
then hyperref ``cite.<key>`` anchors, then printed labels, then list order (only for lists
of equal length whose labels agree), then a fixed-weight metadata match with abstention.
Consumers: style comparison (rendered expected vs extracted actual), coverage for PDFs,
attribution checks, page numbers for .bib entries, corrected BibTeX for PDF+bib inputs.
"""

from __future__ import annotations

from pydantic import Field, model_validator

from citeproof.model.base import CPModel
from citeproof.model.enums import LinkMethod
from citeproof.model.fields import Uncertainty
from citeproof.model.matching import TraceStep

__all__ = ["RecordLink"]


class RecordLink(CPModel):
    """``left`` is the structured source (.bib/.bbl record), ``right`` the rendering of it
    (PDF reference or .bbl item). At most one link per (left, right)."""

    left_record_id: str
    right_record_id: str
    method: LinkMethod
    uncertainty: Uncertainty = Uncertainty()
    trace: tuple[TraceStep, ...] = Field(default=(), description="Why the alignment was made.")

    @model_validator(mode="after")
    def _distinct(self) -> RecordLink:
        if self.left_record_id == self.right_record_id:
            raise ValueError("a record cannot be linked to itself")
        return self
