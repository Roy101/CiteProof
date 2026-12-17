"""In-text citation occurrences (LaTeX commands, .aux, hyperref links, PDF text patterns)."""

from __future__ import annotations

from pydantic import Field

from citeproof.model.base import CPModel
from citeproof.model.enums import CitationVia
from citeproof.model.fields import Uncertainty
from citeproof.model.location import SourceLocation

__all__ = ["CitationOccurrence", "occurrence_sort_key"]


def occurrence_sort_key(occurrence_id: str) -> tuple[str, int]:
    """Total order for ``<16 hex>:c<ordinal>`` (numeric ordinal)."""
    prefix, _, rest = occurrence_id.partition(":c")
    return (prefix, int(rest) if rest.isdigit() else -1)


class CitationOccurrence(CPModel):
    occurrence_id: str = Field(
        pattern=r"^[0-9a-f]{16}:c[0-9]+$", description="'<artifact_id[:16]>:c<ordinal>'"
    )
    via: CitationVia
    command: str | None = Field(default=None, description="e.g. 'citep', 'parencite'; None for PDF text.")
    keys: tuple[str, ...] = Field(default=(), description="Citation keys in written order (LaTeX/aux/bcf).")
    labels: tuple[str, ...] = Field(
        default=(),
        description="Printed labels for PDF: '3', '5-7' expanded to '5','6','7', 'Smith et al., 2020'.",
    )
    resolved_record_ids: tuple[str, ...] = Field(default=(), description="Records the citation resolves to.")
    prenote: str | None = None
    postnote: str | None = None
    context: str = Field(default="body", description="'body', 'footnote', 'caption', 'table', 'heading'.")
    location: SourceLocation
    uncertainty: Uncertainty = Uncertainty()
