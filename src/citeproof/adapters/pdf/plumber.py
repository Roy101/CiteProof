"""pdfplumber reader: glyphs, fonts and link annotations of a PDF as a :class:`RawPdf`.

The reader is the only place that touches PDF bytes. It combines:

* pdfplumber ``page.chars`` (pdfminer.six as the parser) with ``laparams=None``. pdfminer's
  layout analysis is never enabled: its box grouping breaks distance ties by ``id()`` and is
  not deterministic (docs/research/08, section 1.3). The page interpreter runs with a
  device that keeps only glyphs, checks a per-page time budget and a per-page glyph limit,
  and hands the result to pdfplumber, which turns it into its usual char dictionaries;
* link annotations read directly from ``/Annots`` (named, explicit and URI targets);
* named destinations and ``/PageLabels`` from :mod:`citeproof.adapters.pdf.pdfium`.

Every coordinate is converted into the page frame of :mod:`citeproof.extract.pdf.raw`
(origin at the top-left corner of the visible box after ``/Rotate``) and rounded to signed
centipoints before anything is sorted. Glyphs and links outside the visible box keep their
coordinates and get the reason ``outside_page_box``. The interpreter also tracks the clipping
region (clip paths and form XObject ``/BBox``es, as bounding boxes); a glyph that lies wholly
outside it keeps its coordinates and gets the reason ``outside_clip_path``.

Unreadable input never raises: an encrypted, damaged, oversized or text-less PDF yields a
:class:`RawPdf` with a status and fixed-template diagnostics. Deciding whether that aborts a
run is the caller's job.
"""

from __future__ import annotations

import dataclasses
import hashlib
import io
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from importlib.metadata import version as _dist_version
from typing import Any, Final

import pdfplumber
from pdfminer.converter import PDFLayoutAnalyzer
from pdfminer.layout import LTPage
from pdfminer.pdfdocument import PDFEncryptionError
from pdfminer.pdfinterp import LITERAL_FORM, PDFPageInterpreter, PDFResourceManager
from pdfminer.pdftypes import PDFObjRef, list_value, resolve1, stream_value
from pdfminer.psparser import PSLiteral, literal_name
from pdfminer.utils import MATRIX_IDENTITY, apply_matrix_pt, decode_text, mult_matrix
from pdfplumber.page import Page as PlumberPage
from pdfplumber.pdf import PDF

from citeproof.adapters.clock import Clock, SystemClock
from citeproof.adapters.pdf.pdfium import UNAVAILABLE as PDFIUM_UNAVAILABLE
from citeproof.adapters.pdf.pdfium import (
    PdfiumDestination,
    PdfiumInfo,
    PdfiumReadError,
    pdfium_versions,
    read_pdfium,
)
from citeproof.adapters.run_guard import pdf_seconds_left, run_guarded, run_stopped
from citeproof.core.diagnostics import diagnostic
from citeproof.extract.pdf.raw import (
    LinkKind,
    PageStatus,
    PdfStatus,
    RawChar,
    RawLinkAnnotation,
    RawNamedDestination,
    RawPage,
    RawPdf,
    RawPdfEngines,
    diagnostic_sort_key,
    to_centipoints,
)
from citeproof.model.fields import Diagnostic
from citeproof.model.location import BBox, SourceLocation

__all__ = [
    "DEFAULT_PDF_LIMITS",
    "PdfReadLimits",
    "engine_versions",
    "read_pdf",
]

_MIB: Final[int] = 1024 * 1024
_OUTSIDE: Final[str] = "outside_page_box"
_CLIPPED: Final[str] = "outside_clip_path"
_PDF_MAGIC: Final[bytes] = b"%PDF-"
#: The PDF header may be preceded by junk; readers accept it within the first KiB.
_HEADER_WINDOW: Final[int] = 1024


@dataclass(frozen=True, slots=True)
class PdfReadLimits:
    """Resource limits for reading one PDF (untrusted input).

    ``max_bytes``: larger files are not opened (``pdf.size_limit``). ``max_pages``: only the
    first pages are read (``pdf.page_limit``). ``page_time_budget_s``: a page whose content
    stream takes longer is discarded (``pdf.page_time_budget``). ``max_chars_per_page``: a
    page with more glyphs is discarded (``pdf.unreadable``). ``document_time_budget_s``: once
    the pages read so far took this long, the remaining pages are discarded the same way
    (``pdf.page_time_budget``), so one small file cannot hold the computer for hours; a page
    that draws the same content stream as a page already over its budget is discarded at once.
    """

    max_bytes: int = 256 * _MIB
    max_pages: int = 2000
    page_time_budget_s: float = 20.0
    max_chars_per_page: int = 200_000
    document_time_budget_s: float = 300.0

    def __post_init__(self) -> None:
        if self.max_bytes < 0 or self.max_pages < 1 or self.max_chars_per_page < 1:
            raise ValueError("PDF limits must be positive")
        if not (self.page_time_budget_s > 0 and math.isfinite(self.page_time_budget_s)):
            raise ValueError("page_time_budget_s must be a positive finite number")
        if not (self.document_time_budget_s > 0 and math.isfinite(self.document_time_budget_s)):
            raise ValueError("document_time_budget_s must be a positive finite number")


DEFAULT_PDF_LIMITS: Final[PdfReadLimits] = PdfReadLimits()

#: Why destinations and page labels are missing when pypdfium2 is not installed (a platform
#: without a build of it). Citations are then aligned with references by their labels and
#: text alone, as for a PDF made without hyperref.
PDFIUM_MISSING_REASON: Final = (
    "pypdfium2 is not installed, so hyperref destinations and page labels were not read; "
    "citations are matched to references by their labels and text"
)


def engine_versions() -> RawPdfEngines:
    """Versions of pdfplumber, pdfminer.six, pypdfium2 and the PDFium build in use."""
    pypdfium2_v, pdfium_build = pdfium_versions()
    return RawPdfEngines(
        pdfplumber=_dist_version("pdfplumber"),
        pdfminer=_dist_version("pdfminer.six"),
        pypdfium2=pypdfium2_v,
        pdfium=pdfium_build,
    )


# -- page interpretation with a budget ------------------------------------------------------------


class _BudgetExceeded(Exception):
    pass


class _CharLimitExceeded(Exception):
    pass


_Rect = tuple[float, float, float, float]  # (x0, y0, x1, y1), pdfminer device space


def _intersect(a: _Rect | None, b: _Rect) -> _Rect:
    if a is None:
        return b
    return (max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3]))


def _device_rect(points: Sequence[tuple[float, float]], ctm: Any) -> _Rect | None:
    """Bounding box in device space of user-space ``points`` under ``ctm``."""
    if not points:
        return None
    xs: list[float] = []
    ys: list[float] = []
    for x, y in points:
        dx, dy = apply_matrix_pt(ctm, (x, y))
        xs.append(dx)
        ys.append(dy)
    return (min(xs), min(ys), max(xs), max(ys))


def _path_points(path: Sequence[Any]) -> list[tuple[float, float]]:
    """The points (end and control points) of a pdfminer path; its hull bounds the path."""
    out: list[tuple[float, float]] = []
    for seg in path:
        nums = [v for v in seg[1:] if isinstance(v, (int, float)) and not isinstance(v, bool)]
        out.extend((float(nums[i]), float(nums[i + 1])) for i in range(0, len(nums) - 1, 2))
    return out


#: A glyph is hidden only when its box lies wholly outside the clip, by more than this many
#: points (glyph boxes come from font metrics, so ink may reach a little beyond them).
_CLIP_TOLERANCE: Final[float] = 1.0


def _clipped(bbox: _Rect, clip: _Rect | None) -> bool:
    if clip is None:
        return False
    x0, y0, x1, y1 = bbox
    t = _CLIP_TOLERANCE
    return x1 < clip[0] - t or x0 > clip[2] + t or y1 < clip[1] - t or y0 > clip[3] + t


class _GlyphDevice(PDFLayoutAnalyzer):
    """pdfminer device that keeps glyphs only (no paths or images) and enforces the limits.

    Layout analysis stays off (``laparams=None``): ``end_page`` only collects objects.
    ``clip`` is the bounding box of the clipping region in force (set by
    :class:`_ClipInterpreter`); ``clipped`` records, per glyph in drawing order, whether the
    glyph lies wholly outside it and so is not visible.
    """

    def __init__(
        self,
        rsrcmgr: PDFResourceManager,
        *,
        pageno: int,
        clock: Clock,
        deadline: float,
        max_chars: int,
    ) -> None:
        super().__init__(rsrcmgr, pageno=pageno, laparams=None)
        self._clock = clock
        self._deadline = deadline
        self._max_chars = max_chars
        self._chars = 0
        self.result: LTPage | None = None
        self.clip: _Rect | None = None
        self.clipped: list[bool] = []

    def _check(self) -> None:
        if self._clock.monotonic() > self._deadline:
            raise _BudgetExceeded

    def receive_layout(self, ltpage: LTPage) -> None:
        self.result = ltpage

    def render_char(self, *args: Any, **kwargs: Any) -> float:
        self._chars += 1
        if self._chars > self._max_chars:
            raise _CharLimitExceeded
        self._check()
        adv: float = super().render_char(*args, **kwargs)
        item = self.cur_item._objs[-1]
        self.clipped.append(_clipped(item.bbox, self.clip))
        return adv

    def render_string(self, *args: Any, **kwargs: Any) -> None:
        self._check()
        super().render_string(*args, **kwargs)

    def paint_path(self, *args: Any, **kwargs: Any) -> None:
        self._check()  # vector graphics are not needed for text extraction

    def render_image(self, *args: Any, **kwargs: Any) -> None:
        self._check()

    def begin_figure(self, *args: Any, **kwargs: Any) -> None:
        self._check()
        super().begin_figure(*args, **kwargs)

    def set_ctm(self, ctm: Any) -> None:
        self._check()
        super().set_ctm(ctm)


class _ClipInterpreter(PDFPageInterpreter):
    """pdfminer interpreter that tracks the clipping region as a bounding box.

    pdfminer ignores clipping (``W``/``W*`` are no-ops), so text that a figure's clip path or
    a form XObject's ``/BBox`` hides (an included PDF page cut down to its figure, with the
    rest of that page's text still in the stream) would be read as page text. Each clip is
    intersected as the bounding box of its path; a box contains the true region, so a glyph
    outside the box is certainly not visible. Clipping by text (``Tr`` 4-7) is not tracked.
    """

    device: _GlyphDevice

    def __init__(
        self, rsrcmgr: PDFResourceManager, device: _GlyphDevice, inherited: _Rect | None = None
    ) -> None:
        super().__init__(rsrcmgr, device)
        self._inherited = inherited
        self._child: _Rect | None = None
        self.clip: _Rect | None = inherited
        self._clips: list[_Rect | None] = []

    def dup(self) -> _ClipInterpreter:
        return _ClipInterpreter(self.rsrcmgr, self.device, self._child)

    def _set_clip(self, clip: _Rect | None) -> None:
        self.clip = clip
        self.device.clip = clip

    def init_state(self, ctm: Any) -> None:
        super().init_state(ctm)
        self._clips = []
        self._set_clip(self._inherited)

    def do_q(self) -> None:
        self._clips.append(self.clip)
        super().do_q()

    def do_Q(self) -> None:
        if self.gstack and self._clips:
            self._set_clip(self._clips.pop())
        super().do_Q()

    def _clip_to_path(self) -> None:
        rect = _device_rect(_path_points(self.curpath), self.ctm)
        if rect is not None:
            self._set_clip(_intersect(self.clip, rect))

    def do_W(self) -> None:
        self._clip_to_path()

    def do_W_a(self) -> None:
        self._clip_to_path()

    def do_Do(self, xobjid_arg: Any) -> None:
        child: _Rect | None = self.clip
        try:
            xobj = stream_value(self.xobjmap[literal_name(xobjid_arg)])
            if xobj.get("Subtype") is LITERAL_FORM and "BBox" in xobj:
                bbox = _box(xobj["BBox"])
                matrix = list_value(xobj.get("Matrix", MATRIX_IDENTITY))
                if bbox is not None and len(matrix) == 6:
                    corners = [(bbox[0], bbox[1]), (bbox[2], bbox[3]), (bbox[0], bbox[3]), (bbox[2], bbox[1])]
                    form_ctm = mult_matrix(tuple(float(v) for v in matrix), self.ctm)  # type: ignore[arg-type]
                    rect = _device_rect(corners, form_ctm)
                    if rect is not None:
                        child = _intersect(self.clip, rect)
        except Exception:  # an unreadable XObject is pdfminer's to report; keep the clip as is
            child = self.clip
        self._child = child
        try:
            super().do_Do(xobjid_arg)
        finally:
            self._child = None
            self.device.clip = self.clip


def _content_ids(page: PlumberPage) -> frozenset[int]:
    """Object numbers of the content streams a page draws (empty when not known)."""
    contents = getattr(page.page_obj, "contents", None) or ()
    ids = {getattr(c, "objid", None) for c in contents}
    return frozenset(i for i in ids if isinstance(i, int))


def _interpret(
    page: PlumberPage,
    rsrcmgr: PDFResourceManager,
    clock: Clock,
    limits: PdfReadLimits,
) -> list[bool]:
    """Run the content stream of ``page`` and install the glyph-only layout on it.

    Returns, per glyph in drawing order, whether the clipping region hides it.
    """
    device = _GlyphDevice(
        rsrcmgr,
        pageno=page.page_number,
        clock=clock,
        deadline=clock.monotonic() + limits.page_time_budget_s,
        max_chars=limits.max_chars_per_page,
    )
    interpreter = _ClipInterpreter(rsrcmgr, device)
    interpreter.process_page(page.page_obj)
    if device.result is None:  # pragma: no cover - pdfminer always ends the page
        raise ValueError("no page result")
    # pdfplumber derives page.chars from this cached layout (it is what Page.layout builds,
    # minus paths and images, and with the same laparams=None).
    page._layout = device.result
    return device.clipped


# -- geometry -------------------------------------------------------------------------------------


def _num(v: object) -> float | None:
    v = resolve1(v)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if math.isfinite(f) else None


def _box(v: object) -> tuple[float, float, float, float] | None:
    v = resolve1(v)
    if not isinstance(v, (list, tuple)) or len(v) != 4:
        return None
    nums = [_num(x) for x in v]
    if any(n is None for n in nums):
        return None
    a, b, c, d = (n for n in nums if n is not None)
    return (min(a, c), min(b, d), max(a, c), max(b, d))


@dataclass(frozen=True, slots=True)
class _Geometry:
    """Maps PDF user space of one page into the :mod:`raw` page frame.

    Mirrors pdfminer's page CTM for ``/Rotate`` and pdfplumber's flip to a top-left origin,
    then moves the origin to the top-left corner of the visible box, so chars (through
    pdfplumber), link rectangles and destinations share one frame.
    """

    rotation: int
    mb: tuple[float, float, float, float]  # raw MediaBox (x0, y0, x1, y1), user space
    ctm: tuple[float, float, float, float, float, float]
    device_height: float
    plumber_mb_x0: float
    plumber_mb_top: float
    crop_x0: float  # visible box, pdfplumber frame
    crop_top: float
    width: float
    height: float

    @classmethod
    def of(cls, page: PlumberPage) -> _Geometry:
        rotation = int(page.rotation) % 360
        if rotation not in (0, 90, 180, 270):
            rotation = 0
        mb = _box(page.page_obj.mediabox) or (0.0, 0.0, 612.0, 792.0)
        x0, y0, x1, y1 = mb
        if rotation == 90:
            ctm = (0.0, -1.0, 1.0, 0.0, -y0, x1)
        elif rotation == 180:
            ctm = (-1.0, 0.0, 0.0, -1.0, x1, y1)
        elif rotation == 270:
            ctm = (0.0, 1.0, -1.0, 0.0, y1, -x0)
        else:
            ctm = (1.0, 0.0, 0.0, 1.0, -x0, -y0)
        pmb = tuple(float(v) for v in page.mediabox)
        pcb = tuple(float(v) for v in page.cropbox)
        return cls(
            rotation=rotation,
            mb=mb,
            ctm=ctm,
            device_height=pmb[3] - pmb[1],
            plumber_mb_x0=pmb[0],
            plumber_mb_top=pmb[1],
            crop_x0=pcb[0],
            crop_top=pcb[1],
            width=pcb[2] - pcb[0],
            height=pcb[3] - pcb[1],
        )

    def plumber_to_frame(self, x: float, top: float) -> tuple[float, float]:
        return (x - self.crop_x0, top - self.crop_top)

    def user_to_frame(self, x: float, y: float) -> tuple[float, float]:
        a, b, c, d, e, f = self.ctm
        xd = a * x + c * y + e
        yd = b * x + d * y + f
        return self.plumber_to_frame(xd + self.plumber_mb_x0, (self.device_height - yd) + self.plumber_mb_top)

    def user_rect_to_frame(
        self, rect: tuple[float, float, float, float]
    ) -> tuple[float, float, float, float]:
        xs: list[float] = []
        tops: list[float] = []
        for ux, uy in ((rect[0], rect[1]), (rect[2], rect[3]), (rect[0], rect[3]), (rect[2], rect[1])):
            fx, ft = self.user_to_frame(ux, uy)
            xs.append(fx)
            tops.append(ft)
        return (min(xs), min(tops), max(xs), max(tops))

    def frame_bbox(self) -> tuple[int, int]:
        return (to_centipoints(self.width), to_centipoints(self.height))


def _outside(x0: int, top: int, x1: int, bottom: int, width: int, height: int) -> bool:
    return x0 < 0 or top < 0 or x1 > width or bottom > height


# -- strings and destinations ---------------------------------------------------------------------


def _clean_text(s: str) -> str:
    """Replace lone surrogates (invalid in UTF-8 output) with U+FFFD."""
    if not any(0xD800 <= ord(ch) <= 0xDFFF for ch in s):
        return s
    return "".join("�" if 0xD800 <= ord(ch) <= 0xDFFF else ch for ch in s)


def _pdf_string(v: object) -> str | None:
    v = resolve1(v)
    if isinstance(v, bytes):
        return _clean_text(decode_text(v))
    if isinstance(v, str):
        return _clean_text(v)
    if isinstance(v, PSLiteral):
        name = v.name
        return _clean_text(name.decode("latin-1") if isinstance(name, bytes) else str(name))
    return None


@dataclass(frozen=True, slots=True)
class _LinkTarget:
    kind: LinkKind
    dest_name: str | None = None
    explicit: list[object] | None = None
    uri: str | None = None


def _link_target(annot: Mapping[str, object]) -> _LinkTarget:
    dest = annot.get("Dest")
    if dest is None:
        action = resolve1(annot.get("A"))
        if isinstance(action, dict):
            kind = resolve1(action.get("S"))
            kind_name = kind.name if isinstance(kind, PSLiteral) else None
            if kind_name == "URI":
                uri = _pdf_string(action.get("URI"))
                return _LinkTarget(LinkKind.URI, uri=uri) if uri else _LinkTarget(LinkKind.OTHER)
            if kind_name == "GoTo":
                dest = action.get("D")
            else:
                return _LinkTarget(LinkKind.OTHER)
    if dest is None:
        return _LinkTarget(LinkKind.OTHER)
    resolved = resolve1(dest)
    if isinstance(resolved, dict):  # a destination dictionary {/D [...]}
        resolved = resolve1(resolved.get("D"))
    if isinstance(resolved, (list, tuple)):
        return _LinkTarget(LinkKind.EXPLICIT, explicit=list(resolved))
    name = _pdf_string(resolved)
    if name:
        return _LinkTarget(LinkKind.NAMED, dest_name=name)
    return _LinkTarget(LinkKind.OTHER)


def _explicit_position(
    dest: Sequence[object],
    page_of_objid: Mapping[int, int],
    geometries: Sequence[_Geometry],
) -> tuple[int | None, int | None, int | None]:
    """(page, x, top) of an explicit destination array ``[page /View ...]``."""
    if not dest:
        return (None, None, None)
    target = dest[0]
    page: int | None = None
    if isinstance(target, PDFObjRef):
        page = page_of_objid.get(int(target.objid))
    if page is None:
        return (None, None, None)
    view = resolve1(dest[1]) if len(dest) > 1 else None
    view_name = view.name if isinstance(view, PSLiteral) else ""
    x: float | None = None
    y: float | None = None
    if view_name == "XYZ":
        x = _num(dest[2]) if len(dest) > 2 else None
        y = _num(dest[3]) if len(dest) > 3 else None
    elif view_name in ("FitH", "FitBH"):
        y = _num(dest[2]) if len(dest) > 2 else None
    elif view_name in ("FitV", "FitBV"):
        x = _num(dest[2]) if len(dest) > 2 else None
    elif view_name == "FitR":
        x = _num(dest[2]) if len(dest) > 2 else None
        y = _num(dest[5]) if len(dest) > 5 else None
    fx, ftop = _position_in_frame(geometries[page - 1], x, y)
    return (page, fx, ftop)


def _position_in_frame(geo: _Geometry, x: float | None, y: float | None) -> tuple[int | None, int | None]:
    """Convert a destination point with optional coordinates; a missing one stays ``None``."""
    if x is None and y is None:
        return (None, None)
    # An unspecified coordinate is taken as the MediaBox origin only to run the transform;
    # the converted value along that axis is discarded below.
    ux = geo.mb[0] if x is None else x
    uy = geo.mb[1] if y is None else y
    fx, ftop = geo.user_to_frame(ux, uy)
    if geo.rotation in (90, 270):  # the axes swap under a quarter turn
        return (
            None if y is None else to_centipoints(fx),
            None if x is None else to_centipoints(ftop),
        )
    return (None if x is None else to_centipoints(fx), None if y is None else to_centipoints(ftop))


def _destinations(
    info: PdfiumInfo | None, geometries: Sequence[_Geometry]
) -> tuple[RawNamedDestination, ...]:
    if info is None:
        return ()
    out: dict[tuple[str, int, str, int, int], RawNamedDestination] = {}
    for d in info.destinations:
        rd = _raw_destination(d, geometries)
        key = (
            rd.name,
            -1 if rd.page is None else rd.page,
            rd.view,
            -(10**12) if rd.x is None else rd.x,
            -(10**12) if rd.top is None else rd.top,
        )
        out[key] = rd
    return tuple(out[k] for k in sorted(out))


def _raw_destination(d: PdfiumDestination, geometries: Sequence[_Geometry]) -> RawNamedDestination:
    view = d.view if d.view in ("XYZ", "Fit", "FitH", "FitV", "FitR", "FitB", "FitBH", "FitBV") else "unknown"
    if d.page_index is None or not 0 <= d.page_index < len(geometries):
        return RawNamedDestination(name=d.name, page=None, view=view)
    x, top = _position_in_frame(geometries[d.page_index], d.x, d.y)
    return RawNamedDestination(name=d.name, page=d.page_index + 1, view=view, x=x, top=top)


# -- pages ----------------------------------------------------------------------------------------


def _chars(
    page: PlumberPage, geo: _Geometry, clipped: Sequence[bool] | None = None
) -> tuple[list[RawChar], int, bool]:
    """(chars in content-stream order, dropped glyph count, any glyph outside the visible box).

    ``clipped`` holds one flag per glyph in drawing order (pdfplumber lists the chars in the
    same order); a glyph whose flag is set gets the reason ``outside_clip_path``. When the
    flags are missing or their count differs, none is used.
    """
    width, height = geo.frame_bbox()
    out: list[RawChar] = []
    dropped = 0
    any_outside = False
    chars = page.chars
    flags = clipped if clipped is not None and len(clipped) == len(chars) else [False] * len(chars)
    for index, ch in enumerate(chars):
        text = _clean_text(str(ch.get("text") or ""))
        try:
            x0f, topf = geo.plumber_to_frame(float(ch["x0"]), float(ch["top"]))
            x1f, bottomf = geo.plumber_to_frame(float(ch["x1"]), float(ch["bottom"]))
            x0, x1 = sorted((to_centipoints(x0f), to_centipoints(x1f)))
            top, bottom = sorted((to_centipoints(topf), to_centipoints(bottomf)))
            size = abs(to_centipoints(float(ch.get("size") or 0.0)))
        except (KeyError, TypeError, ValueError, OverflowError):
            dropped += 1
            continue
        if not text:
            dropped += 1
            continue
        outside = _outside(x0, top, x1, bottom, width, height)
        any_outside = any_outside or outside
        out.append(
            RawChar(
                index=index,
                text=text,
                font=_clean_text(str(ch.get("fontname") or "")),
                size=size,
                x0=x0,
                top=top,
                x1=x1,
                bottom=bottom,
                upright=bool(ch.get("upright", True)),
                reasons=tuple(r for r, on in ((_CLIPPED, flags[index]), (_OUTSIDE, outside)) if on),
            )
        )
    return out, dropped, any_outside


def _links(
    page: PlumberPage,
    geo: _Geometry,
    named: Mapping[str, RawNamedDestination],
    page_of_objid: Mapping[int, int],
    geometries: Sequence[_Geometry],
) -> tuple[RawLinkAnnotation, ...]:
    annots = resolve1(page.page_obj.annots)
    if not isinstance(annots, (list, tuple)):
        return ()
    width, height = geo.frame_bbox()
    out: list[RawLinkAnnotation] = []
    for index, ref in enumerate(annots):
        annot = resolve1(ref)
        if not isinstance(annot, dict):
            continue
        subtype = resolve1(annot.get("Subtype"))
        if not (isinstance(subtype, PSLiteral) and subtype.name == "Link"):
            continue
        rect = _box(annot.get("Rect"))
        if rect is None:
            continue
        try:
            fx0, ftop, fx1, fbottom = geo.user_rect_to_frame(rect)
            x0, top, x1, bottom = (to_centipoints(v) for v in (fx0, ftop, fx1, fbottom))
        except (ValueError, OverflowError):
            continue
        target = _link_target(annot)
        dest_page: int | None = None
        dest_x: int | None = None
        dest_top: int | None = None
        if target.kind is LinkKind.NAMED and target.dest_name is not None:
            d = named.get(target.dest_name)
            if d is not None:
                dest_page, dest_x, dest_top = d.page, d.x, d.top
        elif target.kind is LinkKind.EXPLICIT and target.explicit is not None:
            dest_page, dest_x, dest_top = _explicit_position(target.explicit, page_of_objid, geometries)
        out.append(
            RawLinkAnnotation(
                page=page.page_number,
                index=index,
                bbox=BBox(x0=x0, top=top, x1=x1, bottom=bottom),
                kind=target.kind,
                dest_name=target.dest_name,
                dest_page=dest_page,
                dest_x=dest_x,
                dest_top=dest_top,
                uri=target.uri,
                reasons=(_OUTSIDE,) if _outside(x0, top, x1, bottom, width, height) else (),
            )
        )
    return tuple(out)


# -- document -------------------------------------------------------------------------------------


class _Diagnostics:
    def __init__(self, sha256: str) -> None:
        self._sha256 = sha256
        self.items: list[Diagnostic] = []

    def add(
        self,
        code: str,
        args: Mapping[str, str] | None = None,
        *,
        page: int | None = None,
        label: str | None = None,
    ) -> None:
        location = SourceLocation(artifact_id=self._sha256, pdf_page=page, page_label=label)
        self.items.append(diagnostic(code, args or {}, location))

    def sorted(self) -> tuple[Diagnostic, ...]:
        return tuple(sorted(self.items, key=diagnostic_sort_key))


def _unread(
    sha256: str,
    size: int,
    status: PdfStatus,
    diags: _Diagnostics,
    engines: RawPdfEngines,
    *,
    page_count: int = 0,
    encrypted: bool = False,
) -> RawPdf:
    return RawPdf(
        sha256=sha256,
        size_bytes=size,
        status=status,
        encrypted=encrypted,
        page_count=page_count,
        engines=engines,
        diagnostics=diags.sorted(),
    )


def _is_encryption_failure(exc: BaseException) -> bool:
    """True when ``exc`` (or an exception it wraps) is pdfminer's encryption error."""
    cur: BaseException | None = exc
    for _ in range(16):  # bounded walk over wrapped exceptions, causes and contexts
        if cur is None:
            return False
        if isinstance(cur, PDFEncryptionError):
            return True
        wrapped = cur.args[0] if cur.args and isinstance(cur.args[0], BaseException) else None
        cur = wrapped or cur.__cause__ or cur.__context__
    return False


def read_pdf(
    data: bytes,
    *,
    limits: PdfReadLimits = DEFAULT_PDF_LIMITS,
    clock: Clock | None = None,
) -> RawPdf:
    """Read PDF ``data`` into a :class:`RawPdf`; never raises for bad input.

    The result is a deterministic function of the bytes, the limits and the engine versions
    (except when a page hits the time budget, which is reported as a diagnostic).
    """
    clk: Clock = clock if clock is not None else SystemClock()
    sha256 = hashlib.sha256(data).hexdigest()
    size = len(data)
    engines = engine_versions()
    diags = _Diagnostics(sha256)

    if size > limits.max_bytes:
        diags.add("pdf.size_limit", {"size": str(size), "limit": str(limits.max_bytes)})
        return _unread(sha256, size, PdfStatus.SIZE_LIMIT, diags, engines)
    if size == 0:
        diags.add("pdf.unreadable", {"reason": "the file is empty"})
        return _unread(sha256, size, PdfStatus.UNREADABLE, diags, engines)
    if _PDF_MAGIC not in data[:_HEADER_WINDOW]:
        diags.add("pdf.unreadable", {"reason": "the file has no PDF header"})
        return _unread(sha256, size, PdfStatus.UNREADABLE, diags, engines)

    try:
        pdf = pdfplumber.open(io.BytesIO(data), laparams=None)
    except Exception as exc:  # pdfminer raises many exception types for damaged files
        if _is_encryption_failure(exc):
            diags.add("pdf.encrypted")
            return _unread(sha256, size, PdfStatus.ENCRYPTED, diags, engines, encrypted=True)
        diags.add("pdf.unreadable", {"reason": "the document structure could not be parsed"})
        return _unread(sha256, size, PdfStatus.UNREADABLE, diags, engines)

    try:
        return _read_open_pdf(pdf, data, sha256, size, engines, diags, limits, clk)
    finally:
        pdf.close()


def _read_open_pdf(
    pdf: PDF,
    data: bytes,
    sha256: str,
    size: int,
    engines: RawPdfEngines,
    diags: _Diagnostics,
    limits: PdfReadLimits,
    clock: Clock,
) -> RawPdf:
    encrypted = getattr(pdf.doc, "encryption", None) is not None
    try:
        all_pages: list[PlumberPage] = list(pdf.pages)
    except Exception as exc:
        if _is_encryption_failure(exc):
            diags.add("pdf.encrypted")
            return _unread(sha256, size, PdfStatus.ENCRYPTED, diags, engines, encrypted=True)
        diags.add("pdf.unreadable", {"reason": "the page tree could not be parsed"})
        return _unread(sha256, size, PdfStatus.UNREADABLE, diags, engines, encrypted=encrypted)
    page_count = len(all_pages)
    if page_count == 0:
        diags.add("pdf.unreadable", {"reason": "the document has no pages"})
        return _unread(sha256, size, PdfStatus.UNREADABLE, diags, engines, encrypted=encrypted)

    try:
        info: PdfiumInfo | None = read_pdfium(data, max_pages=limits.max_pages)
    except PdfiumReadError as err:
        info = None
        if err.reason == PDFIUM_UNAVAILABLE:
            diags.add("engine.unavailable", {"engine": "pypdfium2", "reason": PDFIUM_MISSING_REASON})
        else:
            diags.add("pdf.unreadable", {"reason": "named destinations and page labels could not be read"})
    if info is not None and info.destinations_truncated:
        diags.add("pdf.unreadable", {"reason": "the document has too many named destinations"})

    geometries = [_Geometry.of(p) for p in all_pages]
    destinations = _destinations(info, geometries)
    named: dict[str, RawNamedDestination] = {}
    for d in destinations:
        named.setdefault(d.name, d)
    page_of_objid: dict[int, int] = {}
    for p in all_pages:
        pageid = getattr(p.page_obj, "pageid", None)
        if isinstance(pageid, int):
            page_of_objid.setdefault(pageid, p.page_number)

    to_read = all_pages[: limits.max_pages]
    if page_count > limits.max_pages:
        diags.add("pdf.page_limit", {"pages": str(page_count), "limit": str(limits.max_pages)})

    rsrcmgr = PDFResourceManager(caching=True)
    pages: list[RawPage] = []
    document_deadline = clock.monotonic() + limits.document_time_budget_s
    slow_streams: set[int] = set()
    guarded = run_guarded()
    for page in to_read:
        number = page.page_number
        geo = geometries[number - 1]
        label = (
            info.page_labels[number - 1] if info is not None and number - 1 < len(info.page_labels) else None
        )
        width, height = geo.frame_bbox()
        mfx0, mftop, mfx1, mfbottom = geo.user_rect_to_frame(geo.mb)
        mediabox = BBox(
            x0=to_centipoints(mfx0),
            top=to_centipoints(mftop),
            x1=to_centipoints(mfx1),
            bottom=to_centipoints(mfbottom),
        )
        links = _links(page, geo, named, page_of_objid, geometries)
        status = PageStatus.OK
        chars: list[RawChar] = []
        dropped = 0
        streams = _content_ids(page)
        try:
            if run_stopped():
                raise _BudgetExceeded  # the check this file belongs to is over its limit
            if streams and streams <= slow_streams:
                raise _BudgetExceeded  # the same content as a page that was over its budget
            left = document_deadline - clock.monotonic()
            shared = pdf_seconds_left()
            if shared is not None:
                left = min(left, shared)  # all PDF files of a check on a shared server
            if left <= 0:
                raise _BudgetExceeded  # the whole file (or the check's PDF budget) has taken its time
            page_limits = limits
            if left < limits.page_time_budget_s:
                page_limits = dataclasses.replace(limits, page_time_budget_s=left)
            began = clock.monotonic()
            clipped = _interpret(page, rsrcmgr, clock, page_limits)
            if streams and guarded and clock.monotonic() - began > limits.page_time_budget_s / 2:
                # on a shared server, a page that took more than half its budget marks its
                # content as slow too: pages drawing the same content are not read again
                slow_streams.update(streams)
            chars, dropped, any_outside = _chars(page, geo, clipped)
            if any_outside:
                diags.add("pdf.outside_page_box", {"page": str(number)}, page=number, label=label)
        except _BudgetExceeded:
            slow_streams.update(streams)
            status = PageStatus.TIME_BUDGET_EXCEEDED
            diags.add("pdf.page_time_budget", {"page": str(number)}, page=number, label=label)
        except _CharLimitExceeded:
            status = PageStatus.CHAR_LIMIT
            diags.add(
                "pdf.unreadable",
                {"reason": f"page {number} has more than {limits.max_chars_per_page} glyphs"},
                page=number,
                label=label,
            )
        except Exception:  # a damaged content stream must not abort the document
            status = PageStatus.UNREADABLE
            diags.add(
                "pdf.unreadable",
                {"reason": f"the content of page {number} could not be interpreted"},
                page=number,
                label=label,
            )
        finally:
            page.close()
        pages.append(
            RawPage(
                number=number,
                label=label,
                width=max(width, 0),
                height=max(height, 0),
                rotation=geo.rotation,
                mediabox=mediabox,
                status=status,
                chars=tuple(chars) if status is PageStatus.OK else (),
                links=links,
                dropped_glyphs=dropped,
            )
        )

    if not any(p.has_text for p in pages):
        diags.add("pdf.no_text_layer", {"pages": str(len(pages))})

    return RawPdf(
        sha256=sha256,
        size_bytes=size,
        status=PdfStatus.OK,
        encrypted=encrypted,
        page_count=page_count,
        pages=tuple(pages),
        destinations=destinations,
        engines=engines,
        diagnostics=diags.sorted(),
    )
