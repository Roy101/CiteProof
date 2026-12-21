"""Reader behaviour on generated PDFs: geometry, link targets, labels, limits and bad input."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.adapters.pdf import pdfium as pdfium_reader
from citeproof.adapters.pdf import plumber
from citeproof.adapters.pdf.plumber import PdfReadLimits, read_pdf
from citeproof.adapters.run_guard import guarded
from citeproof.core.diagnostics import render
from citeproof.extract.pdf.raw import LinkKind, PageStatus, PdfStatus, RawPdf
from tests.integration.pdf_adapters.corpus_support import FIXTURES
from tests.integration.pdf_adapters.pdfgen import Link, Page, build_pdf


def _codes(raw: RawPdf) -> list[str]:
    return [d.code for d in raw.diagnostics]


def _text(raw: RawPdf, page: int) -> str:
    p = raw.page(page)
    assert p is not None
    return "".join(c.text for c in p.chars)


# -- unreadable input ----------------------------------------------------------------------------


def test_empty_file_is_unreadable_not_an_exception() -> None:
    raw = read_pdf(b"")
    assert raw.status is PdfStatus.UNREADABLE
    assert raw.pages == () and raw.page_count == 0
    assert [(d.code, d.args) for d in raw.diagnostics] == [
        ("pdf.unreadable", {"reason": "the file is empty"})
    ]
    assert raw.size_bytes == 0


def test_bytes_without_pdf_header_are_unreadable() -> None:
    raw = read_pdf(b"<html>not a pdf</html>" * 10)
    assert raw.status is PdfStatus.UNREADABLE
    assert raw.diagnostics[0].args == {"reason": "the file has no PDF header"}


@pytest.mark.parametrize(
    "data",
    [
        b"%PDF-1.4\n",
        b"%PDF-1.7\n1 0 obj << /Type /Catalog >> endobj\ntrailer << /Root 1 0 R >>\n%%EOF",
        b"%PDF-1.4\n" + bytes(range(256)) * 8,
    ],
)
def test_damaged_documents_are_unreadable(data: bytes) -> None:
    raw = read_pdf(data)
    assert raw.status is PdfStatus.UNREADABLE
    assert raw.pages == ()
    assert _codes(raw) == ["pdf.unreadable"]
    assert render(raw.diagnostics[0]).startswith("The PDF could not be read: ")


@pytest.mark.parametrize("fraction", [0.25, 0.5, 0.75, 0.95])
def test_truncated_pdf_never_raises(fraction: float) -> None:
    data = (FIXTURES / "unsrt_cite.pdf").read_bytes()
    cut = data[: int(len(data) * fraction)]
    raw = read_pdf(cut)
    assert raw.size_bytes == len(cut)
    assert raw.status in (PdfStatus.OK, PdfStatus.UNREADABLE)
    if raw.status is PdfStatus.UNREADABLE:
        assert "pdf.unreadable" in _codes(raw)
    # the result is a valid, hashable model either way
    assert len(raw.canonical_hash()) == 64
    assert read_pdf(cut) == raw


def test_size_limit_skips_parsing() -> None:
    data = (FIXTURES / "unsrt_cite.pdf").read_bytes()
    raw = read_pdf(data, limits=PdfReadLimits(max_bytes=1000))
    assert raw.status is PdfStatus.SIZE_LIMIT
    assert raw.pages == ()
    assert [(d.code, d.args) for d in raw.diagnostics] == [
        ("pdf.size_limit", {"size": str(len(data)), "limit": "1000"})
    ]


def test_encrypted_pdf_with_user_password_is_reported() -> None:
    data = build_pdf([Page(lines=[(72, 700, 12, "Secret text")])], user_password=b"secret")
    raw = read_pdf(data)
    assert raw.status is PdfStatus.ENCRYPTED
    assert raw.encrypted is True
    assert raw.pages == ()
    assert _codes(raw) == ["pdf.encrypted"]


def test_encrypted_pdf_with_empty_user_password_is_read() -> None:
    data = build_pdf(
        [
            Page(
                lines=[(72, 700, 12, "Readable text")], links=[Link((70, 695, 140, 712), ("named", "cite.a"))]
            )
        ],
        named_dests={"cite.a": (0, 72, 600)},
        user_password=b"",
    )
    raw = read_pdf(data)
    assert raw.status is PdfStatus.OK
    assert raw.encrypted is True
    assert _text(raw, 1) == "Readable text"
    assert raw.destination("cite.a") is not None
    assert raw.pages[0].links[0].dest_name == "cite.a"


def test_text_less_pdf_reports_no_text_layer() -> None:
    data = build_pdf([Page(raw_content=b"0 0 m 100 100 l S"), Page(raw_content=b"")])
    raw = read_pdf(data)
    assert raw.status is PdfStatus.OK
    assert [(d.code, d.args) for d in raw.diagnostics] == [("pdf.no_text_layer", {"pages": "2"})]


def test_whitespace_only_pages_count_as_text_less() -> None:
    raw = read_pdf(build_pdf([Page(lines=[(72, 700, 12, "   ")])]))
    assert raw.pages[0].chars  # the spaces are glyphs
    assert not raw.has_text_layer
    assert _codes(raw) == ["pdf.no_text_layer"]


# -- limits --------------------------------------------------------------------------------------


def _three_pages() -> bytes:
    return build_pdf([Page(lines=[(72, 700, 12, f"Page {i} text")]) for i in (1, 2, 3)])


def test_page_limit_reads_only_the_first_pages() -> None:
    raw = read_pdf(_three_pages(), limits=PdfReadLimits(max_pages=2))
    assert raw.page_count == 3
    assert [p.number for p in raw.pages] == [1, 2]
    assert [(d.code, d.args) for d in raw.diagnostics] == [("pdf.page_limit", {"pages": "3", "limit": "2"})]


class _SteppingClock(FakeClock):
    """Monotonic time advances by ``step`` seconds per reading once ``slow_after`` readings passed."""

    def __init__(self, step: float, slow_after: int = 0) -> None:
        super().__init__(datetime(2026, 12, 12, tzinfo=UTC))
        self.step = step
        self.slow_after = slow_after
        self.readings = 0

    def monotonic(self) -> float:
        self.readings += 1
        if self.readings > self.slow_after:
            self._mono += self.step
        return self._mono


def test_page_time_budget_discards_slow_pages() -> None:
    raw = read_pdf(_three_pages(), limits=PdfReadLimits(page_time_budget_s=5.0), clock=_SteppingClock(10.0))
    assert raw.status is PdfStatus.OK
    assert [p.status for p in raw.pages] == [PageStatus.TIME_BUDGET_EXCEEDED] * 3
    assert all(p.chars == () for p in raw.pages)
    budget = [d for d in raw.diagnostics if d.code == "pdf.page_time_budget"]
    assert [d.args for d in budget] == [{"page": "1"}, {"page": "2"}, {"page": "3"}]
    assert [d.location.pdf_page if d.location else None for d in budget] == [1, 2, 3]
    assert "pdf.no_text_layer" in _codes(raw)


def test_page_time_budget_not_hit_with_a_still_clock() -> None:
    raw = read_pdf(_three_pages(), clock=_SteppingClock(0.0))
    assert [p.status for p in raw.pages] == [PageStatus.OK] * 3
    assert raw.diagnostics == ()


def test_page_time_budget_is_per_page() -> None:
    # time stands still for the first page and then runs fast
    clock = _SteppingClock(100.0, slow_after=40)
    raw = read_pdf(_three_pages(), limits=PdfReadLimits(page_time_budget_s=50.0), clock=clock)
    statuses = [p.status for p in raw.pages]
    assert statuses[0] is PageStatus.OK
    assert PageStatus.TIME_BUDGET_EXCEEDED in statuses[1:]


def test_glyph_limit_discards_the_page() -> None:
    raw = read_pdf(_three_pages(), limits=PdfReadLimits(max_chars_per_page=5))
    assert [p.status for p in raw.pages] == [PageStatus.CHAR_LIMIT] * 3
    reasons = [d.args["reason"] for d in raw.diagnostics if d.code == "pdf.unreadable"]
    assert reasons == [f"page {n} has more than 5 glyphs" for n in (1, 2, 3)]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_bytes": -1},
        {"max_pages": 0},
        {"max_chars_per_page": 0},
        {"page_time_budget_s": 0.0},
        {"page_time_budget_s": float("inf")},
    ],
)
def test_invalid_limits_are_rejected(kwargs: dict[str, float]) -> None:
    with pytest.raises(ValueError):
        PdfReadLimits(**kwargs)  # type: ignore[arg-type]


def test_damaged_page_content_does_not_abort_the_document(monkeypatch: pytest.MonkeyPatch) -> None:
    real = plumber._interpret

    def flaky(page, rsrcmgr, clock, limits):  # type: ignore[no-untyped-def]
        if page.page_number == 2:
            raise RuntimeError("content stream error at 0x7f00deadbeef")
        real(page, rsrcmgr, clock, limits)

    monkeypatch.setattr(plumber, "_interpret", flaky)
    raw = read_pdf(_three_pages())
    assert [p.status for p in raw.pages] == [PageStatus.OK, PageStatus.UNREADABLE, PageStatus.OK]
    assert [(d.code, d.args) for d in raw.diagnostics] == [
        ("pdf.unreadable", {"reason": "the content of page 2 could not be interpreted"})
    ]
    assert _text(raw, 3) == "Page 3 text"


def test_pdfium_failure_keeps_the_glyphs(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(data: bytes, *, max_pages: int | None = None) -> None:
        raise pdfium_reader.PdfiumReadError("unreadable")

    monkeypatch.setattr(plumber, "read_pdfium", fail)
    data = build_pdf(
        [Page(lines=[(72, 700, 12, "Text")], links=[Link((70, 695, 100, 712), ("named", "cite.a"))])],
        named_dests={"cite.a": (0, 72, 600)},
        page_labels=[(0, "r", "", 1)],
    )
    raw = read_pdf(data)
    assert raw.status is PdfStatus.OK
    assert raw.destinations == ()
    assert raw.page_labels == (None,)
    assert _text(raw, 1) == "Text"
    link = raw.pages[0].links[0]
    assert (link.dest_name, link.dest_page) == ("cite.a", None)
    assert [(d.code, d.args) for d in raw.diagnostics] == [
        ("pdf.unreadable", {"reason": "named destinations and page labels could not be read"})
    ]


def test_pdfium_reader_errors_on_its_own() -> None:
    with pytest.raises(pdfium_reader.PdfiumReadError) as err:
        pdfium_reader.read_pdfium(b"%PDF-1.4\ngarbage")
    assert err.value.reason == "unreadable"
    with pytest.raises(pdfium_reader.PdfiumReadError) as err:
        pdfium_reader.read_pdfium(build_pdf([Page()], user_password=b"pw"))
    assert err.value.reason == "encrypted"


# -- geometry ------------------------------------------------------------------------------------


def test_offset_mediabox_and_cropbox_frame() -> None:
    data = build_pdf(
        [
            Page(
                lines=[(72, 720, 10, "Inside"), (10, 400, 10, "Left")],
                mediabox=(0, 100, 612, 892),
                cropbox=(36, 136, 576, 856),
            )
        ],
        named_dests={"cite.x": (0, 72, 712)},
    )
    raw = read_pdf(data)
    page = raw.pages[0]
    assert (page.width, page.height) == (54000, 72000)
    assert (page.mediabox.x0, page.mediabox.top, page.mediabox.x1, page.mediabox.bottom) == (
        -3600,
        -3600,
        57600,
        75600,
    )
    inside = [c for c in page.chars if c.index < 6]
    left = [c for c in page.chars if c.index >= 6]
    assert "".join(c.text for c in inside) == "Inside"
    assert inside[0].x0 == 3600  # user x 72 - crop x 36
    assert all(not c.reasons for c in inside)
    assert left and all(c.reasons == ("outside_page_box",) for c in left)
    assert left[0].x0 == -2600  # user x 10 - crop x 36: negative, kept as is
    dest = raw.destination("cite.x")
    assert dest is not None and (dest.page, dest.x, dest.top) == (1, 3600, 14400)  # 856 - 712
    assert [(d.code, d.args) for d in raw.diagnostics] == [("pdf.outside_page_box", {"page": "1"})]


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
def test_destinations_and_glyphs_share_the_rotated_frame(rotate: int) -> None:
    """A destination at a text origin lands on that text's first glyph for every /Rotate."""
    data = build_pdf(
        [
            Page(
                lines=[(200, 500, 12, "Anchor")],
                rotate=rotate,
                links=[Link((195, 495, 260, 515), ("named", "d"))],
            )
        ],
        named_dests={"d": (0, 200, 500)},
    )
    raw = read_pdf(data)
    page = raw.pages[0]
    assert page.rotation == rotate
    assert (page.width, page.height) == ((61200, 79200) if rotate in (0, 180) else (79200, 61200))
    first = page.chars[0]
    assert first.text == "A"
    dest = raw.destination("d")
    assert dest is not None and dest.x is not None and dest.top is not None
    # the text origin is a corner region of the first glyph's box (baseline start)
    assert first.x0 - 300 <= dest.x <= first.x1 + 300
    assert first.top - 300 <= dest.top <= first.bottom + 300
    # the link rectangle covers the glyphs
    link = page.links[0]
    assert link.bbox.x0 <= first.x0 and first.x1 <= link.bbox.x1 + 1
    assert link.bbox.top <= first.top and first.bottom <= link.bbox.bottom + 1
    assert all(c.upright is (rotate in (0, 180)) for c in page.chars) or rotate == 180


def test_fith_destination_on_a_quarter_turn_keeps_only_the_defined_axis() -> None:
    data = build_pdf(
        [
            Page(lines=[(72, 700, 12, "Source")], links=[Link((70, 695, 100, 712), ("fith", 1, 600))]),
            Page(lines=[(72, 700, 12, "Target")], rotate=90),
        ]
    )
    link = read_pdf(data).pages[0].links[0]
    assert link.kind is LinkKind.EXPLICIT and link.dest_page == 2
    # /FitH fixes the user-space y; on a page turned by 90 degrees that is the frame x
    assert link.dest_x == 60000 and link.dest_top is None


# -- link targets and labels ---------------------------------------------------------------------


def test_every_link_target_kind() -> None:
    links = [
        Link((100, 695, 120, 712), ("named", "cite.x")),
        Link((130, 695, 150, 712), ("explicit", 1, 72, 500)),
        Link((160, 695, 170, 712), ("fith", 1, 600)),
        Link((180, 695, 190, 712), ("uri", "https://doi.org/10.1000/xyz")),
        Link((200, 695, 210, 712), ("gotor", "other.pdf")),
        Link((220, 695, 230, 712), ("named_dest", "cite.x")),
        Link((240, 695, 250, 712), ("none",)),
        Link((260, 695, 270, 712), ("named", "cite.missing")),
        Link((-50, 695, -10, 712), ("uri", "https://example.org/")),
    ]
    data = build_pdf(
        [Page(lines=[(72, 700, 12, "Body")], links=links), Page(lines=[(72, 700, 12, "Target")])],
        named_dests={"cite.x": (1, 72, 712)},
    )
    got = read_pdf(data).pages[0].links
    assert [ln.index for ln in got] == list(range(9))
    summary = [(ln.kind.value, ln.dest_name, ln.dest_page, ln.dest_x, ln.dest_top, ln.uri) for ln in got]
    assert summary == [
        ("named", "cite.x", 2, 7200, 8000, None),
        ("explicit", None, 2, 7200, 29200, None),
        ("explicit", None, 2, None, 19200, None),
        ("uri", None, None, None, None, "https://doi.org/10.1000/xyz"),
        ("other", None, None, None, None, None),
        ("named", "cite.x", 2, 7200, 8000, None),
        ("other", None, None, None, None, None),
        ("named", "cite.missing", None, None, None, None),
        ("uri", None, None, None, None, "https://example.org/"),
    ]
    assert got[0].bbox.x0 == 10000 and got[0].bbox.top == 8000 and got[0].bbox.bottom == 9700
    assert got[0].is_cite and not got[3].is_cite
    assert [ln.reasons for ln in got][-1] == ("outside_page_box",)
    assert all(ln.reasons == () for ln in got[:-1])


def test_page_labels_with_styles_and_prefixes() -> None:
    pages = [Page(lines=[(72, 700, 12, str(i))]) for i in range(6)]
    data = build_pdf(pages, page_labels=[(0, "r", "", 1), (2, "D", "", 1), (4, "D", "A-", 7)])
    raw = read_pdf(data)
    assert raw.page_labels == ("i", "ii", "1", "2", "A-7", "A-8")
    assert [
        d.location.page_label
        for d in read_pdf(data, limits=PdfReadLimits(max_pages=1)).diagnostics
        if d.location
    ] == [None]


def test_no_page_labels_means_none() -> None:
    raw = read_pdf(_three_pages())
    assert raw.page_labels == (None, None, None)


def test_diagnostics_carry_page_labels_and_artifact_id() -> None:
    data = build_pdf(
        [Page(lines=[(72, 700, 12, "x")]), Page(lines=[(-30, 700, 12, "out")])],
        page_labels=[(0, "r", "", 1)],
    )
    raw = read_pdf(data)
    (d,) = raw.diagnostics
    assert d.code == "pdf.outside_page_box"
    assert d.location is not None
    assert (d.location.pdf_page, d.location.page_label, d.location.artifact_id) == (2, "ii", raw.sha256)


def test_reading_is_deterministic_in_process() -> None:
    data = build_pdf(
        [
            Page(
                lines=[(72, 700, 12, "Det"), (-5, 10, 9, "edge")],
                links=[Link((70, 695, 100, 712), ("uri", "u"))],
            )
        ],
        named_dests={"b": (0, 1, 2), "a": (0, 3, 4)},
    )
    first = read_pdf(data)
    assert [d.name for d in first.destinations] == ["a", "b"]
    for _ in range(3):
        assert read_pdf(data).canonical_json() == first.canonical_json()


# -- a server many people use ------------------------------------------------------------------


def _shared_stream_pdf(pages: int) -> bytes:
    """A PDF whose pages all draw one and the same content stream."""
    stream = b"BT /F1 12 Tf 72 700 Td (Shared page) Tj ET"
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids ["
        + " ".join(f"{5 + i} 0 R" for i in range(pages)).encode()
        + b"] /Count "
        + str(pages).encode()
        + b" >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    objs += [
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 3 0 R "
        b"/Resources << /Font << /F1 4 0 R >> >> >>"
    ] * pages
    pdf = bytearray(b"%PDF-1.7\n")
    offsets = []
    for i, obj in enumerate(objs):
        offsets.append(len(pdf))
        pdf += f"{i + 1} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(pdf)
    pdf += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    pdf += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    pdf += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(pdf)


def test_a_check_on_a_shared_server_has_one_pdf_budget() -> None:
    with guarded(lambda: False, pdf_seconds=0.0):
        raw = read_pdf(_three_pages())
    assert [p.status for p in raw.pages] == [PageStatus.TIME_BUDGET_EXCEEDED] * 3
    with guarded(lambda: False, pdf_seconds=600.0):
        assert [p.status for p in read_pdf(_three_pages()).pages] == [PageStatus.OK] * 3


def test_pages_sharing_slow_content_are_read_once_on_a_shared_server(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = FakeClock(datetime(2026, 12, 12, tzinfo=UTC))
    original = plumber._interpret

    def slow(*args: object, **kwargs: object) -> list[bool]:
        done = original(*args, **kwargs)  # type: ignore[arg-type]
        clock.sleep(30.0)  # just over half the page budget below
        return done

    monkeypatch.setattr(plumber, "_interpret", slow)
    data = _shared_stream_pdf(3)
    limits = PdfReadLimits(page_time_budget_s=50.0)
    # the command line reads every page (no shared server)
    assert [p.status for p in read_pdf(data, limits=limits, clock=clock).pages] == [PageStatus.OK] * 3
    with guarded(lambda: False):
        raw = read_pdf(data, limits=limits, clock=clock)
    assert [p.status for p in raw.pages] == [PageStatus.OK] + [PageStatus.TIME_BUDGET_EXCEEDED] * 2
