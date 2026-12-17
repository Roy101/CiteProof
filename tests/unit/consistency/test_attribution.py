"""Attribution mismatches: printed author-year labels against the cited entries (PDF labels
against the PDF's own list and the aligned ``.bib`` entries; ``.bbl`` labels against the ``.bib``
entry of the same key)."""

from __future__ import annotations

from pathlib import Path

from citeproof.core.consistency.attribution import (
    attribution_mismatches,
    compare_label,
    mismatch_item,
    split_mismatch_item,
)
from citeproof.core.consistency.coverage import parse_author_year_label
from citeproof.model.citation import CitationOccurrence
from citeproof.model.document import Document, InputArtifact
from citeproof.model.enums import (
    CitationVia,
    Confidence,
    InputFormat,
    InputRole,
    LinkMethod,
    RecordSourceFormat,
)
from citeproof.model.fields import Uncertainty
from citeproof.model.links import RecordLink
from citeproof.model.location import SourceLocation
from tests.integration.extraction.helpers import BIB_ID, PDF_ID, WORKS, normalized, printed, record
from tests.unit.consistency.helpers import project

GOLDEN = Path(__file__).resolve().parents[2] / "golden" / "consistency"


def _artifacts() -> tuple[InputArtifact, ...]:
    return (
        InputArtifact(
            artifact_id=BIB_ID,
            path="refs.bib",
            format=InputFormat.BIBTEX,
            role=InputRole.BIBLIOGRAPHY,
            size=1,
        ),
        InputArtifact(
            artifact_id=PDF_ID, path="paper.pdf", format=InputFormat.PDF, role=InputRole.MANUSCRIPT, size=1
        ),
    )


def _pdf_cite(
    n: int, labels: tuple[str, ...], resolved: tuple[str, ...], *, unresolved: bool = False
) -> CitationOccurrence:
    return CitationOccurrence(
        occurrence_id=f"{PDF_ID[:16]}:c{n}",
        via=CitationVia.PDF_TEXT,
        labels=labels,
        resolved_record_ids=resolved,
        location=SourceLocation(artifact_id=PDF_ID, path="paper.pdf", pdf_page=1),
        uncertainty=Uncertainty(
            confidence=Confidence.LOW if unresolved else Confidence.HIGH,
            reasons=("citation_target_unresolved",) if unresolved else (),
        ),
    )


def test_items_round_trip() -> None:
    assert mismatch_item("a:b", "year") == "a:b:year"
    assert split_mismatch_item("a:b:year") == ("a:b", "year")
    assert split_mismatch_item("plain") == ("plain", "")


def test_compare_label() -> None:
    bib = normalized(
        [record(BIB_ID, 0, RecordSourceFormat.BIBTEX_ENTRY, key="he", fields=WORKS["he2016deep"])]
    )[0]
    ok = parse_author_year_label("He et al. (2016)")
    assert ok is not None and compare_label(ok, bib) == ()
    year = parse_author_year_label("He et al. (2015b)")
    assert year is not None and compare_label(year, bib) == ("year",)
    both = parse_author_year_label("Zhang and Ren, 2015")
    assert both is not None and compare_label(both, bib) == ("author", "year")


def test_pdf_label_against_aligned_bib_entry() -> None:
    bib_fields = dict(WORKS["he2016deep"], year="2017")  # the .bib says 2017, the PDF prints 2016
    recs = normalized(
        [
            record(BIB_ID, 0, RecordSourceFormat.BIBTEX_ENTRY, key="he2016deep", fields=bib_fields),
            record(PDF_ID, 0, RecordSourceFormat.PDF_REFERENCE, fields=printed("he2016deep")),
        ]
    )
    bib, pdf = recs
    link = RecordLink(left_record_id=bib.record_id, right_record_id=pdf.record_id, method=LinkMethod.METADATA)
    cite = _pdf_cite(1, ("He et al. 2016",), (pdf.record_id, bib.record_id))
    doc = Document(artifacts=_artifacts(), records=recs, citations=(cite,))
    assert attribution_mismatches(doc, (link,)) == {cite.occurrence_id: ("he2016deep:year",)}
    # without the link nothing is compared
    assert attribution_mismatches(doc, ()) == {cite.occurrence_id: ()}
    # an agreeing entry gives nothing
    agree = normalized(
        [record(BIB_ID, 0, RecordSourceFormat.BIBTEX_ENTRY, key="he2016deep", fields=WORKS["he2016deep"])]
    )
    doc2 = Document(artifacts=_artifacts(), records=(agree[0], pdf), citations=(cite,))
    assert attribution_mismatches(doc2, (link,)) == {cite.occurrence_id: ()}


def test_unresolved_pdf_label_with_another_year() -> None:
    recs = normalized(
        [
            record(PDF_ID, 0, RecordSourceFormat.PDF_REFERENCE, fields=printed("he2016deep")),
            record(PDF_ID, 1, RecordSourceFormat.PDF_REFERENCE, fields=printed("lecun2015deep")),
        ]
    )
    wrong_year = _pdf_cite(1, ("He et al. 2019",), (), unresolved=True)
    unknown = _pdf_cite(2, ("Nobody 2019",), (), unresolved=True)
    # an extractor-resolved label is never second-guessed
    trusted = _pdf_cite(3, ("He et al. 2019",), (recs[0].record_id,))
    doc = Document(artifacts=_artifacts(), records=recs, citations=(wrong_year, unknown, trusted))
    out = attribution_mismatches(doc)
    assert out[wrong_year.occurrence_id] == ("He 2016:year",)
    assert out[unknown.occurrence_id] == ()
    assert out[trusted.occurrence_id] == ()


def test_numeric_pdf_labels_are_not_compared() -> None:
    recs = normalized(
        [record(PDF_ID, 0, RecordSourceFormat.PDF_REFERENCE, label="[1]", fields=printed("he2016deep"))]
    )
    cite = _pdf_cite(1, ("1",), (recs[0].record_id,))
    doc = Document(artifacts=_artifacts(), records=recs, citations=(cite,))
    assert attribution_mismatches(doc) == {cite.occurrence_id: ()}


def test_stale_bbl_label_against_bib(tmp_path: Path) -> None:
    files = {
        name: (GOLDEN / "latex_planted" / name).read_text(encoding="utf-8")
        for name in ("paper.tex", "refs.bib", "paper.bbl")
    }
    p = project(tmp_path, files)
    mismatches = {f.keys: f.attribution_mismatches for f in p.citations if f.attribution_mismatches}
    assert mismatches == {("smith2019bayes",): ("smith2019bayes:year",)}


def test_bbl_written_by_bibtex_agrees(tmp_path: Path) -> None:
    files = {
        name: (GOLDEN / "clean" / name).read_text(encoding="utf-8")
        for name in ("paper.tex", "refs.bib", "paper.bbl")
    }
    p = project(tmp_path, files)
    assert p.citations and all(f.attribution_mismatches == () for f in p.citations)


def test_author_year_pdf_fixture(tmp_path: Path) -> None:
    p = project(
        tmp_path, {"authoryear_planted.pdf": (GOLDEN / "pdf" / "authoryear_planted.pdf").read_bytes()}
    )
    by_label = {f.labels: f for f in p.citations}
    assert by_label[("Smith et al. 2019",)].attribution_mismatches == ("Smith 2020:year",)
    assert by_label[("Smith et al. 2019",)].unresolved_keys == ()
    assert by_label[("Jones and Lee 2018",)].attribution_mismatches == ()
    assert by_label[("Taylor and Moore, 2015",)].unresolved_keys == ("Taylor and Moore, 2015",)
    assert p.out.document_facts.cited_but_missing == ("Taylor and Moore, 2015",)
