"""Source locations in text artifacts (line/column) and PDFs (page + bounding boxes).

Conventions:
* lines and columns are 1-based; columns count Unicode code points (SARIF
  ``columnKind = unicodeCodePoints``); ``end_column`` is exclusive;
* byte offsets are 0-based into the original artifact bytes (end exclusive) and are
  what byte-preserving rewrites (key migration, corrected .bib) operate on;
* PDF pages are 1-based physical page indexes; ``page_label`` is the printed label
  from ``/PageLabels`` when present;
* PDF coordinates are SIGNED integer centipoints (1/100 pt), origin top-left as in
  pdfplumber, rounded before storage so sorting and hashing are exact. Glyphs outside the
  visible page box (offset MediaBox/CropBox, bleed, rotated pages) have negative or
  out-of-range coordinates; they are kept as-is, and the extractor adds the uncertainty
  reason ``outside_page_box`` to anything built from them instead of failing;
* :class:`ByteSpan` is a half-open byte range ``[start, end)`` into the artifact bytes.
"""

from __future__ import annotations

from pydantic import Field, model_validator

from citeproof.model.base import Centipoints, CPModel, RelPath, Sha256Hex

__all__ = ["BBox", "ByteSpan", "PdfRegion", "SourceLocation"]


class ByteSpan(CPModel):
    """Half-open byte range ``[start, end)`` into the original artifact bytes."""

    start: int = Field(ge=0)
    end: int = Field(ge=0)

    @model_validator(mode="after")
    def _ordered(self) -> ByteSpan:
        if self.end < self.start:
            raise ValueError("ByteSpan end < start")
        return self

    def contains(self, other: ByteSpan) -> bool:
        return self.start <= other.start and other.end <= self.end


class BBox(CPModel):
    x0: Centipoints
    top: Centipoints
    x1: Centipoints
    bottom: Centipoints

    @model_validator(mode="after")
    def _ordered(self) -> BBox:
        if self.x0 > self.x1 or self.top > self.bottom:
            raise ValueError("bbox must satisfy x0 <= x1 and top <= bottom")
        return self


class PdfRegion(CPModel):
    """One rectangle on one page; a reference spanning a column/page break has several."""

    page: int = Field(ge=1)
    bbox: BBox


class SourceLocation(CPModel):
    artifact_id: Sha256Hex | None = Field(default=None, description="SHA-256 of the input artifact bytes.")
    path: RelPath | None = Field(default=None, description="Project-relative POSIX path of the artifact.")
    line: int | None = Field(default=None, ge=1)
    column: int | None = Field(default=None, ge=1)
    end_line: int | None = Field(default=None, ge=1)
    end_column: int | None = Field(default=None, ge=1)
    byte_start: int | None = Field(default=None, ge=0)
    byte_end: int | None = Field(default=None, ge=0)
    pdf_page: int | None = Field(default=None, ge=1)
    page_label: str | None = None
    regions: tuple[PdfRegion, ...] = ()
    logical: str | None = Field(
        default=None, description="Logical location, e.g. 'he2016deep' or 'he2016deep.title' (SARIF)."
    )

    @model_validator(mode="after")
    def _consistent(self) -> SourceLocation:
        if (self.byte_start is None) != (self.byte_end is None):
            raise ValueError("byte_start and byte_end must be given together")
        if self.byte_start is not None and self.byte_end is not None and self.byte_end < self.byte_start:
            raise ValueError("byte_end < byte_start")
        if self.end_line is not None and self.line is not None and self.end_line < self.line:
            raise ValueError("end_line < line")
        return self
