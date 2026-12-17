"""Plain data model of a PDF as read by the adapter (``adapters.pdf``): chars, links, destinations.

This module is the boundary between PDF I/O and the pure extraction pipeline. The reader in
``adapters.pdf.plumber`` fills these models; everything in ``extract.pdf`` consumes them.

Conventions (ARCHITECTURE.md sections 5 and 13):

* All coordinates are SIGNED integer centipoints (1/100 pt), rounded with :func:`to_centipoints`
  before storage, in a top-left frame whose origin is the top-left corner of the page's
  visible box (the CropBox, or the MediaBox when there is none) after ``/Rotate`` is applied.
  ``x`` grows to the right and ``top``/``bottom`` grow downwards, as in pdfplumber.
* Glyphs outside the visible box keep their (possibly negative or out-of-range) coordinates
  and carry the uncertainty reason ``outside_page_box``; glyphs wholly outside the clipping
  region in force carry ``outside_clip_path``. Nothing is clipped or dropped here; the layout
  stage leaves out what is not visible (``extract.pdf.chars.is_hidden``).
* Chars are kept in content-stream order (``index``), which is the only order that is both
  total and meaningful before layout analysis; consumers sort with explicit total keys that
  end in ``index``.
* Pages are 1-based physical page numbers. ``label`` is the printed label from
  ``/PageLabels`` (``None`` when the document defines no labels).
* Collections are sorted and validated, so the canonical JSON of a :class:`RawPdf` (and its
  :meth:`~citeproof.model.base.CPModel.content_hash`) is a deterministic function of the
  input bytes and the reader versions recorded in :attr:`RawPdf.engines`.
"""

from __future__ import annotations

import itertools
import math
from enum import StrEnum
from typing import Literal

from pydantic import Field, field_validator, model_validator

from citeproof.core.refparse.reasons import checked_reasons
from citeproof.model.base import (
    Centipoints,
    CentipointSize,
    CPModel,
    Sha256Hex,
    SortedStrs,
    canonical_dumps,
    stable_jsonable,
)
from citeproof.model.fields import Diagnostic
from citeproof.model.location import BBox

__all__ = [
    "RAW_PDF_FORMAT_VERSION",
    "LinkKind",
    "PageStatus",
    "PdfStatus",
    "RawChar",
    "RawLinkAnnotation",
    "RawNamedDestination",
    "RawPage",
    "RawPdf",
    "RawPdfEngines",
    "diagnostic_sort_key",
    "to_centipoints",
]

#: Bumped when the serialized shape or the coordinate conventions of :class:`RawPdf` change.
RAW_PDF_FORMAT_VERSION: Literal[1] = 1

#: Destination view types as named in the PDF specification (table 151), plus ``unknown``.
DestinationView = Literal["XYZ", "Fit", "FitH", "FitV", "FitR", "FitB", "FitBH", "FitBV", "unknown"]


def to_centipoints(value: float) -> int:
    """Round a PDF length in points to integer centipoints (round half to even).

    Raises ``ValueError`` for NaN and infinities; the reader drops such glyphs and counts them
    in :attr:`RawPage.dropped_glyphs`.
    """
    v = float(value)
    if not math.isfinite(v):
        raise ValueError("non-finite PDF coordinate")
    return round(v * 100)


class PdfStatus(StrEnum):
    """Whole-document read status."""

    OK = "ok"
    ENCRYPTED = "encrypted"  # needs a password; nothing was read
    UNREADABLE = "unreadable"  # not a PDF, empty, or damaged beyond the parser's recovery
    SIZE_LIMIT = "size_limit"  # larger than the configured byte limit; not opened


class PageStatus(StrEnum):
    """Per-page read status. A page that is not ``ok`` has no chars."""

    OK = "ok"
    UNREADABLE = "unreadable"  # the content stream could not be interpreted
    TIME_BUDGET_EXCEEDED = "time_budget_exceeded"  # chars discarded (diagnostic pdf.page_time_budget)
    CHAR_LIMIT = "char_limit"  # more glyphs than the per-page limit; chars discarded


class LinkKind(StrEnum):
    """Target kind of a link annotation."""

    NAMED = "named"  # GoTo to a named destination, e.g. hyperref ``cite.<key>``
    EXPLICIT = "explicit"  # GoTo to an explicit [page /View ...] array
    URI = "uri"  # URI action
    OTHER = "other"  # other action types (GoToR, Launch, JavaScript, ...) or no target


class RawChar(CPModel):
    """One glyph as drawn, with its font, size and bounding box.

    ``text`` is what the PDF maps the glyph to. It can hold more than one code point (a
    ligature such as ``fi``), a spacing accent drawn as its own glyph (``¨``), or the
    pdfminer marker ``(cid:N)`` for glyphs without a Unicode mapping. Normalization is the job
    of ``extract.pdf.chars``; the reader only replaces lone surrogates with U+FFFD.
    """

    index: int = Field(ge=0, description="Position in the page's content-stream glyph order.")
    text: str = Field(min_length=1)
    font: str = Field(description="PDF font name as stored, including any subset prefix (ABCDEF+).")
    size: CentipointSize
    x0: Centipoints
    top: Centipoints
    x1: Centipoints
    bottom: Centipoints
    upright: bool = Field(description="False for rotated or vertical text (e.g. an arXiv side stamp).")
    reasons: SortedStrs = ()

    @model_validator(mode="after")
    def _check(self) -> RawChar:
        if self.x0 > self.x1 or self.top > self.bottom:
            raise ValueError("RawChar bbox must satisfy x0 <= x1 and top <= bottom")
        checked_reasons(self.reasons)
        return self

    @property
    def bbox(self) -> BBox:
        return BBox(x0=self.x0, top=self.top, x1=self.x1, bottom=self.bottom)


class RawLinkAnnotation(CPModel):
    """A ``/Link`` annotation and its resolved target.

    For ``named`` links ``dest_name`` is the destination name (hyperref: ``cite.<key>``);
    ``dest_page``/``dest_x``/``dest_top`` are filled when the destination resolves. For
    ``explicit`` links they come from the destination array. ``uri`` is set for ``uri`` links.
    """

    page: int = Field(ge=1)
    index: int = Field(ge=0, description="Position in the page's /Annots array.")
    bbox: BBox
    kind: LinkKind
    dest_name: str | None = None
    dest_page: int | None = Field(default=None, ge=1)
    dest_x: Centipoints | None = None
    dest_top: Centipoints | None = None
    uri: str | None = None
    reasons: SortedStrs = ()

    @model_validator(mode="after")
    def _check(self) -> RawLinkAnnotation:
        if self.kind is LinkKind.NAMED and not self.dest_name:
            raise ValueError("a named link needs dest_name")
        if self.kind is not LinkKind.NAMED and self.dest_name is not None:
            raise ValueError("dest_name is only set for named links")
        if (self.kind is LinkKind.URI) != (self.uri is not None):
            raise ValueError("uri is set exactly for uri links")
        if self.kind in (LinkKind.URI, LinkKind.OTHER) and (
            self.dest_page is not None or self.dest_x is not None or self.dest_top is not None
        ):
            raise ValueError("uri/other links have no destination position")
        checked_reasons(self.reasons)
        return self

    @property
    def is_cite(self) -> bool:
        """True for hyperref citation links (``cite.*`` destinations)."""
        return self.dest_name is not None and self.dest_name.startswith("cite.")


class RawNamedDestination(CPModel):
    """A named destination of the document (``/Dests`` or the ``/Names`` dest tree).

    ``page`` is ``None`` when the destination does not resolve to a page of the document.
    ``x``/``top`` are in the target page's frame and ``None`` when the view leaves them
    unspecified (``/Fit``, or ``null`` operands of ``/XYZ``).
    """

    name: str = Field(min_length=1)
    page: int | None = Field(default=None, ge=1)
    view: DestinationView = "unknown"
    x: Centipoints | None = None
    top: Centipoints | None = None

    @property
    def is_cite(self) -> bool:
        return self.name.startswith("cite.")


def _dest_key(d: RawNamedDestination) -> tuple[str, int, str, int, int]:
    return (
        d.name,
        -1 if d.page is None else d.page,
        d.view,
        -(10**12) if d.x is None else d.x,
        -(10**12) if d.top is None else d.top,
    )


class RawPage(CPModel):
    """One physical page: geometry, glyphs and link annotations.

    ``width``/``height`` are the visible box after rotation. ``mediabox`` is the MediaBox in
    the same frame (it can extend beyond the visible box, so it may have negative
    coordinates). ``dropped_glyphs`` counts glyphs with non-finite coordinates.
    """

    number: int = Field(ge=1)
    label: str | None = None
    width: CentipointSize
    height: CentipointSize
    rotation: Literal[0, 90, 180, 270] = 0
    mediabox: BBox
    status: PageStatus = PageStatus.OK
    chars: tuple[RawChar, ...] = ()
    links: tuple[RawLinkAnnotation, ...] = ()
    dropped_glyphs: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _check(self) -> RawPage:
        indexes = [c.index for c in self.chars]
        if any(b <= a for a, b in itertools.pairwise(indexes)):
            raise ValueError("RawPage.chars must be sorted by strictly increasing index")
        link_idx = [ln.index for ln in self.links]
        if any(b <= a for a, b in itertools.pairwise(link_idx)):
            raise ValueError("RawPage.links must be sorted by strictly increasing index")
        if any(ln.page != self.number for ln in self.links):
            raise ValueError("every link of a page must carry that page number")
        if self.status is not PageStatus.OK and self.chars:
            raise ValueError("a page that was not read completely carries no chars")
        return self

    @property
    def has_text(self) -> bool:
        """True when the page has at least one glyph that is not whitespace."""
        return any(not c.text.isspace() for c in self.chars)


class RawPdfEngines(CPModel):
    """Versions of the libraries that produced the data (part of the determinism inputs)."""

    pdfplumber: str
    pdfminer: str
    pypdfium2: str
    pdfium: str = Field(description="PDFium build, e.g. '159.0.8149.0@sourcebuild-toolchained'.")


def diagnostic_sort_key(d: Diagnostic) -> tuple[int, str, bytes]:
    """Total order for reader diagnostics: page (0 = document), code, canonical args."""
    page = d.location.pdf_page if d.location is not None and d.location.pdf_page is not None else 0
    return (page, d.code, canonical_dumps(stable_jsonable(d)))


class RawPdf(CPModel):
    """A PDF as read: per-page glyphs and links, named destinations, labels and diagnostics.

    ``page_count`` is the number of pages in the document; ``pages`` holds the pages that
    were read (fewer when the page limit applied, none when ``status`` is not ``ok``).
    """

    format_version: Literal[1] = RAW_PDF_FORMAT_VERSION
    sha256: Sha256Hex
    size_bytes: int = Field(ge=0)
    status: PdfStatus
    encrypted: bool = False
    page_count: int = Field(default=0, ge=0)
    pages: tuple[RawPage, ...] = ()
    destinations: tuple[RawNamedDestination, ...] = ()
    engines: RawPdfEngines
    diagnostics: tuple[Diagnostic, ...] = ()

    @field_validator("destinations")
    @classmethod
    def _dests_sorted(cls, v: tuple[RawNamedDestination, ...]) -> tuple[RawNamedDestination, ...]:
        keys = [_dest_key(d) for d in v]
        if any(b <= a for a, b in itertools.pairwise(keys)):
            raise ValueError("RawPdf.destinations must be sorted and unique")
        return v

    @field_validator("diagnostics")
    @classmethod
    def _diags_sorted(cls, v: tuple[Diagnostic, ...]) -> tuple[Diagnostic, ...]:
        keys = [diagnostic_sort_key(d) for d in v]
        if any(b < a for a, b in itertools.pairwise(keys)):
            raise ValueError("RawPdf.diagnostics must be sorted by diagnostic_sort_key")
        return v

    @model_validator(mode="after")
    def _check(self) -> RawPdf:
        numbers = [p.number for p in self.pages]
        if any(b <= a for a, b in itertools.pairwise(numbers)):
            raise ValueError("RawPdf.pages must be sorted by strictly increasing number")
        if numbers and numbers[-1] > self.page_count:
            raise ValueError("a page number exceeds page_count")
        if self.status is not PdfStatus.OK and self.pages:
            raise ValueError("an unread PDF carries no pages")
        return self

    # -- convenience accessors for the pure pipeline -------------------------------------------

    def page(self, number: int) -> RawPage | None:
        """The read page with physical number ``number`` (1-based), or ``None``."""
        for p in self.pages:
            if p.number == number:
                return p
        return None

    def destination(self, name: str) -> RawNamedDestination | None:
        """The first destination called ``name`` (in sorted order), or ``None``."""
        for d in self.destinations:
            if d.name == name:
                return d
        return None

    @property
    def cite_destinations(self) -> tuple[RawNamedDestination, ...]:
        """Hyperref ``cite.*`` destinations, sorted by name."""
        return tuple(d for d in self.destinations if d.is_cite)

    @property
    def page_labels(self) -> tuple[str | None, ...]:
        """Printed labels of the read pages, in page order."""
        return tuple(p.label for p in self.pages)

    @property
    def has_text_layer(self) -> bool:
        """True when at least one read page has a non-whitespace glyph."""
        return any(p.has_text for p in self.pages)

    def canonical_hash(self) -> str:
        """SHA-256 of the canonical JSON (the determinism probe compares this across processes)."""
        return self.content_hash()
