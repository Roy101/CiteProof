"""pypdfium2 reader: named destinations (hyperref ``cite.*``) and ``/PageLabels``.

PDFium resolves both the PDF 1.1 ``/Dests`` dictionary and the PDF 1.2 ``/Names`` dest tree,
and implements every ``/PageLabels`` numbering style, so the reader does not re-implement
them. Results are in PDF user space (origin bottom-left, unrotated); the caller
(``adapters.pdf.plumber``) converts positions into the page frame of
:mod:`citeproof.extract.pdf.raw`. The PDFium build is reported by :func:`pdfium_versions`
and recorded in :class:`~citeproof.extract.pdf.raw.RawPdfEngines`.

PDFium is not thread-safe, so every call into it holds :data:`_PDFIUM_LOCK`.
"""

from __future__ import annotations

import ctypes
import math
import threading
from dataclasses import dataclass
from typing import Final

try:
    import pypdfium2 as pdfium
    import pypdfium2.raw as pdfium_c
    import pypdfium2.version as pdfium_version
except ImportError:  # no pypdfium2 build for this platform: read_pdfium reports "unavailable"
    pdfium = pdfium_c = pdfium_version = None

__all__ = [
    "MAX_DESTINATIONS",
    "PDFIUM_AVAILABLE",
    "UNAVAILABLE",
    "PdfiumDestination",
    "PdfiumInfo",
    "PdfiumReadError",
    "pdfium_versions",
    "read_pdfium",
]

#: Upper bound on named destinations read from one document (hostile files can declare millions).
MAX_DESTINATIONS: Final[int] = 200_000
#: Upper bound on the byte length of one destination name or page label buffer.
_MAX_NAME_BYTES: Final[int] = 64 * 1024

_PDFIUM_LOCK = threading.Lock()

#: Whether pypdfium2 could be imported. Without it named destinations and page labels are not
#: read; ``read_pdfium`` raises ``PdfiumReadError("unavailable")`` and the caller says so.
PDFIUM_AVAILABLE: Final[bool] = pdfium is not None
#: Reason code and version text used when pypdfium2 is not installed.
UNAVAILABLE: Final = "unavailable"

_VIEWS: Final[dict[int, str]] = (
    {
        pdfium_c.PDFDEST_VIEW_XYZ: "XYZ",
        pdfium_c.PDFDEST_VIEW_FIT: "Fit",
        pdfium_c.PDFDEST_VIEW_FITH: "FitH",
        pdfium_c.PDFDEST_VIEW_FITV: "FitV",
        pdfium_c.PDFDEST_VIEW_FITR: "FitR",
        pdfium_c.PDFDEST_VIEW_FITB: "FitB",
        pdfium_c.PDFDEST_VIEW_FITBH: "FitBH",
        pdfium_c.PDFDEST_VIEW_FITBV: "FitBV",
    }
    if pdfium_c is not None
    else {}
)


class PdfiumReadError(Exception):
    """PDFium could not open the document. ``reason`` is a fixed code, never library text."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class PdfiumDestination:
    """A named destination in PDF user space (``page_index`` is 0-based)."""

    name: str
    page_index: int | None
    view: str
    x: float | None
    y: float | None


@dataclass(frozen=True, slots=True)
class PdfiumInfo:
    page_count: int
    #: One entry per page (0-based index); ``None`` when the document defines no label.
    page_labels: tuple[str | None, ...]
    #: In PDFium's enumeration order (the caller sorts).
    destinations: tuple[PdfiumDestination, ...]
    #: True when the destination count exceeded :data:`MAX_DESTINATIONS` and was truncated.
    destinations_truncated: bool


def pdfium_versions() -> tuple[str, str]:
    """``(pypdfium2 version, PDFium build)``, e.g. ``('5.15.2', '159.0.8149.0@sourcebuild-toolchained')``;
    ``('unavailable', 'unavailable')`` without pypdfium2."""
    if pdfium_version is None:
        return UNAVAILABLE, UNAVAILABLE
    return str(pdfium_version.PYPDFIUM_INFO), str(pdfium_version.PDFIUM_INFO)


def _finite(v: float) -> float | None:
    return v if math.isfinite(v) else None


def _page_label(doc: pdfium.PdfDocument, index: int) -> str | None:
    n = int(pdfium_c.FPDF_GetPageLabel(doc.raw, index, None, 0))
    if n <= 0:
        return None
    if n > _MAX_NAME_BYTES:
        return None
    buf = ctypes.create_string_buffer(n)
    pdfium_c.FPDF_GetPageLabel(doc.raw, index, buf, n)
    return _decode_utf16(buf.raw[:n])


def _decode_utf16(data: bytes) -> str:
    text = data.decode("utf-16-le", errors="replace")
    return text.split("\x00", 1)[0]


def _destination(doc: pdfium.PdfDocument, index: int) -> PdfiumDestination | None:
    buflen = ctypes.c_long(0)
    pdfium_c.FPDF_GetNamedDest(doc.raw, index, None, ctypes.byref(buflen))
    if buflen.value <= 0 or buflen.value > _MAX_NAME_BYTES:
        return None
    buf = ctypes.create_string_buffer(buflen.value)
    dest = pdfium_c.FPDF_GetNamedDest(doc.raw, index, buf, ctypes.byref(buflen))
    name = _decode_utf16(buf.raw[: max(0, buflen.value)])
    if not name:
        return None
    if not dest:
        return PdfiumDestination(name=name, page_index=None, view="unknown", x=None, y=None)
    page_index = int(pdfium_c.FPDFDest_GetDestPageIndex(doc.raw, dest))
    n_params = ctypes.c_ulong(0)
    params = (ctypes.c_float * 4)()
    view_code = int(pdfium_c.FPDFDest_GetView(dest, ctypes.byref(n_params), params))
    view = _VIEWS.get(view_code, "unknown")
    x: float | None = None
    y: float | None = None
    if view == "XYZ":
        has_x, has_y, has_z = ctypes.c_int(0), ctypes.c_int(0), ctypes.c_int(0)
        fx, fy, fz = ctypes.c_float(0), ctypes.c_float(0), ctypes.c_float(0)
        ok = pdfium_c.FPDFDest_GetLocationInPage(
            dest,
            ctypes.byref(has_x),
            ctypes.byref(has_y),
            ctypes.byref(has_z),
            ctypes.byref(fx),
            ctypes.byref(fy),
            ctypes.byref(fz),
        )
        if ok:
            x = _finite(float(fx.value)) if has_x.value else None
            y = _finite(float(fy.value)) if has_y.value else None
    elif view in ("FitH", "FitBH") and n_params.value >= 1:
        y = _finite(float(params[0]))
    elif view in ("FitV", "FitBV") and n_params.value >= 1:
        x = _finite(float(params[0]))
    elif view == "FitR" and n_params.value >= 4:
        x = _finite(float(params[0]))
        y = _finite(float(params[3]))
    return PdfiumDestination(
        name=name,
        page_index=page_index if page_index >= 0 else None,
        view=view,
        x=x,
        y=y,
    )


def read_pdfium(data: bytes, *, max_pages: int | None = None) -> PdfiumInfo:
    """Read page labels and named destinations from PDF ``data``.

    Labels are read for the first ``max_pages`` pages (all when ``None``). Raises
    :class:`PdfiumReadError` with reason ``encrypted`` (a password is required),
    ``unreadable`` (PDFium cannot open the bytes) or ``unavailable`` (pypdfium2 is not
    installed).
    """
    if pdfium is None:
        raise PdfiumReadError(UNAVAILABLE)
    with _PDFIUM_LOCK:
        try:
            doc = pdfium.PdfDocument(data)
        except pdfium.PdfiumError as exc:
            if exc.err_code in (pdfium_c.FPDF_ERR_PASSWORD, pdfium_c.FPDF_ERR_SECURITY):
                raise PdfiumReadError("encrypted") from None
            raise PdfiumReadError("unreadable") from None
        try:
            page_count = len(doc)
            n_labels = page_count if max_pages is None else min(page_count, max_pages)
            labels = tuple(_page_label(doc, i) for i in range(n_labels))
            count = int(pdfium_c.FPDF_CountNamedDests(doc.raw))
            truncated = count > MAX_DESTINATIONS
            dests: list[PdfiumDestination] = []
            for i in range(min(count, MAX_DESTINATIONS)):
                d = _destination(doc, i)
                if d is not None:
                    dests.append(d)
            return PdfiumInfo(
                page_count=page_count,
                page_labels=labels,
                destinations=tuple(dests),
                destinations_truncated=truncated,
            )
        finally:
            doc.close()
