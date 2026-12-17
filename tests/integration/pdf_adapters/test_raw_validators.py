"""Invariants of the ``RawPdf`` data types: every validator rejects the malformed shape it
guards against, and the accessors return what the pure pipeline expects."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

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
    to_centipoints,
)
from citeproof.model.location import BBox, SourceLocation

ENGINES = RawPdfEngines(pdfplumber="0", pdfminer="0", pypdfium2="0", pdfium="0")
BOX = BBox(x0=0, top=0, x1=100, bottom=100)


def char(index: int, text: str = "a") -> RawChar:
    return RawChar(index=index, text=text, font="F", size=1000, x0=0, top=0, x1=10, bottom=10, upright=True)


def link(index: int, page: int = 1, **kw: Any) -> RawLinkAnnotation:
    args: dict[str, Any] = {"kind": LinkKind.NAMED, "dest_name": "cite.a"}
    args.update(kw)
    return RawLinkAnnotation(page=page, index=index, bbox=BOX, **args)


def page(number: int = 1, **kw: Any) -> RawPage:
    return RawPage(number=number, width=1000, height=1000, mediabox=BOX, **kw)


def pdf(**kw: Any) -> RawPdf:
    args: dict[str, Any] = {"sha256": "a" * 64, "size_bytes": 1, "status": PdfStatus.OK, "engines": ENGINES}
    args.update(kw)
    return RawPdf(**args)


def test_non_finite_coordinates_are_refused() -> None:
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError, match="non-finite"):
            to_centipoints(bad)
    assert to_centipoints(1.005) == round(1.005 * 100)


def test_char_bbox_must_be_ordered() -> None:
    with pytest.raises(ValidationError, match="x0 <= x1"):
        RawChar(index=0, text="a", font="F", size=1000, x0=10, top=0, x1=0, bottom=10, upright=True)
    assert char(0).bbox == BBox(x0=0, top=0, x1=10, bottom=10)


@pytest.mark.parametrize(
    ("kw", "message"),
    [
        ({"kind": LinkKind.NAMED, "dest_name": None}, "needs dest_name"),
        ({"kind": LinkKind.EXPLICIT, "dest_name": "cite.a"}, "only set for named"),
        ({"kind": LinkKind.URI, "dest_name": None}, "uri is set exactly"),
        ({"kind": LinkKind.EXPLICIT, "dest_name": None, "uri": "https://x"}, "uri is set exactly"),
        ({"kind": LinkKind.OTHER, "dest_name": None, "dest_page": 2}, "no destination position"),
        ({"kind": LinkKind.URI, "dest_name": None, "uri": "https://x", "dest_x": 5}, "no destination"),
        ({"kind": LinkKind.OTHER, "dest_name": None, "dest_top": 5}, "no destination position"),
    ],
)
def test_link_shapes_are_checked(kw: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        link(0, **kw)


def test_link_is_cite_only_for_cite_destinations() -> None:
    assert link(0).is_cite
    assert not link(0, dest_name="section.1").is_cite
    assert not link(0, kind=LinkKind.URI, dest_name=None, uri="https://x").is_cite


def test_page_orders_and_status() -> None:
    with pytest.raises(ValidationError, match="chars must be sorted"):
        page(chars=(char(1), char(1)))
    with pytest.raises(ValidationError, match="links must be sorted"):
        page(links=(link(2), link(1)))
    with pytest.raises(ValidationError, match="carry that page number"):
        page(links=(link(0, page=2),))
    with pytest.raises(ValidationError, match="carries no chars"):
        page(status=PageStatus.CHAR_LIMIT, chars=(char(0),))
    assert not page(chars=(char(0, " "),)).has_text
    assert page(chars=(char(0, " "), char(1, "x"))).has_text


def test_document_orders_and_status() -> None:
    a = RawNamedDestination(name="cite.a", page=1)
    b = RawNamedDestination(name="cite.b")
    with pytest.raises(ValidationError, match="destinations must be sorted"):
        pdf(destinations=(b, a))
    with pytest.raises(ValidationError, match="destinations must be sorted"):
        pdf(destinations=(a, a))
    late = diagnostic("pdf.no_text_layer", {"pages": "1"}).model_copy(
        update={"location": SourceLocation(artifact_id="b" * 64, pdf_page=2)}
    )
    early = diagnostic("pdf.no_text_layer", {"pages": "1"})
    with pytest.raises(ValidationError, match="diagnostics must be sorted"):
        pdf(diagnostics=(late, early))
    assert pdf(diagnostics=(early, late)).diagnostics == (early, late)
    with pytest.raises(ValidationError, match="strictly increasing number"):
        pdf(page_count=2, pages=(page(2), page(1)))
    with pytest.raises(ValidationError, match="exceeds page_count"):
        pdf(page_count=1, pages=(page(1), page(2)))
    with pytest.raises(ValidationError, match="unread PDF carries no pages"):
        pdf(status=PdfStatus.ENCRYPTED, page_count=1, pages=(page(1),))


def test_accessors() -> None:
    dests = (
        RawNamedDestination(name="cite.a", page=1, view="XYZ", x=0, top=0),
        RawNamedDestination(name="section.1", page=1),
    )
    doc = pdf(page_count=3, pages=(page(1, label="i"), page(3)), destinations=dests)
    assert doc.page(1) is not None
    assert doc.page(2) is None
    assert doc.destination("section.1") == dests[1]
    assert doc.destination("cite.zzz") is None
    assert doc.cite_destinations == (dests[0],)
    assert doc.page_labels == ("i", None)
    assert not doc.has_text_layer
    assert (
        doc.canonical_hash()
        == pdf(page_count=3, pages=(page(1, label="i"), page(3)), destinations=dests).canonical_hash()
    )
