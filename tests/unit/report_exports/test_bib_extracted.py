"""``bib-extracted``: extracted records as annotated BibTeX that the reader accepts."""

from __future__ import annotations

import re

import pytest

from citeproof.formats.bibtex.reader import read_bib
from citeproof.model.enums import Confidence, RecordSourceFormat
from citeproof.model.fields import Alternative, Uncertainty
from citeproof.model.manifest import Report
from citeproof.model.record import BibRecord
from citeproof.report.bib_exports import CONFIDENCE_FIELD, bib_extracted, export_files, extracted_entries
from tests.integration.style_compare.helpers import bib_records
from tests.unit.report_exports.conftest import Project, with_result

pytestmark = [pytest.mark.integration]

COMMENT_HEAD = re.compile(r"^@comment\{extracted (\S+)$", re.MULTILINE)


def _reparse(data: bytes) -> tuple[BibRecord, ...]:
    read = read_bib(data, artifact_id="cd" * 32, path="extracted.bib")
    assert [b for b in read.bib_file.blocks if b.kind == "failed"] == []
    assert [d.code for d in read.diagnostics] == []
    return read.records


def _decoded(data: bytes) -> dict[str, BibRecord]:
    return {r.key or "": r for r in bib_records(data.decode("utf-8"))}


def test_pdf_references_round_trip(pdf_numeric: Project) -> None:
    data = bib_extracted(pdf_numeric.report)
    records = _reparse(data)
    pdf = [
        r for r in pdf_numeric.report.result.records if r.source_format is RecordSourceFormat.PDF_REFERENCE
    ]
    assert len(records) == len(pdf) == 6
    keys = [r.key or "" for r in records]
    assert len({k.casefold() for k in keys}) == len(keys)
    assert COMMENT_HEAD.findall(data.decode()) == [r.record_id for r in pdf]
    decoded = _decoded(data)
    for entry, source in zip(extracted_entries(pdf_numeric.report), pdf, strict=True):
        got = decoded[entry.key]
        assert got.entry_type == source.entry_type
        for name, fv in source.fields.items():
            assert got.fields[name].value == fv.value, name
        assert got.fields[CONFIDENCE_FIELD].value == "high"
        assert [p.family for p in got.authors] == [p.family for p in source.authors]


def test_every_entry_is_marked_as_extracted(pdf_numeric: Project) -> None:
    text = bib_extracted(pdf_numeric.report).decode()
    assert text.startswith("@comment{CiteProof extracted bibliography\n")
    assert "NOT verified records" in text
    assert text.count("@comment{extracted ") == text.count(f"  {CONFIDENCE_FIELD} = ") == 6
    assert "source: numeric_planted.pdf, page 2 (PDF reference list)" in text
    assert "printed label: [6]" in text
    assert "key: generated from the first author's family name" in text
    assert "text: [6] Donald E. Knuth. Literate programming." in text


def test_bbl_items_keep_their_keys(latex_planted: Project) -> None:
    data = bib_extracted(latex_planted.report)
    records = _reparse(data)
    bbl = [
        r for r in latex_planted.report.result.records if r.source_format is RecordSourceFormat.BBL_BIBITEM
    ]
    assert [r.key for r in records] == [r.key for r in bbl]
    assert "key: the record's own citation key" in data.decode()
    decoded = _decoded(data)
    for source in bbl:
        for name, fv in source.fields.items():
            assert decoded[source.key or ""].fields[name].value == fv.value


def test_bib_only_run_has_an_empty_export(verify_fix: Project) -> None:
    data = bib_extracted(verify_fix.report)
    assert _reparse(data) == ()
    assert "extracted entries: 0" in data.decode()


def _edited(report: Report, edit: dict[int, BibRecord]) -> Report:
    records = tuple(edit.get(i, r) for i, r in enumerate(report.result.records))
    return with_result(report, records=records)


def test_uncertainty_annotations_and_lowest_confidence(pdf_numeric: Project) -> None:
    report = pdf_numeric.report
    first = report.result.records[0]
    title = first.fields["title"].model_copy(
        update={
            "uncertainty": Uncertainty(
                confidence=Confidence.LOW,
                reasons=("field_boundary_ambiguous",),
                alternatives=(Alternative(reading="Attention is all you need. In Advances"),),
            )
        }
    )
    record = first.model_copy(
        update={
            "fields": {**first.fields, "title": title},
            "uncertainty": Uncertainty(confidence=Confidence.MEDIUM, reasons=("column_order_uncertain",)),
        }
    )
    text = bib_extracted(_edited(report, {0: record})).decode()
    block = text.split("@comment{extracted " + first.record_id, 1)[1].split("\n}\n", 1)[0]
    assert "confidence: medium (column_order_uncertain)" in block
    assert (
        "field title: low (field_boundary_ambiguous); alternative readings: Attention is all you need"
        in block
    )
    assert f"{CONFIDENCE_FIELD} = {{low}}," in block
    _reparse(text.encode())


NASTY = "100% {sure} & #1: $x_y$ back\\slash @home Erd\u0151s\u2013R\u00e9nyi ~ caf\u00e9 \u6771\u4eac}"


def test_special_characters_are_escaped(pdf_numeric: Project) -> None:
    report = pdf_numeric.report
    first = report.result.records[0]
    fields = {
        **first.fields,
        "title": first.fields["title"].model_copy(update={"value": NASTY}),
        "doi": first.fields["title"].model_copy(update={"name": "doi", "value": "10.1000/a_b%c"}),
        "note": first.fields["title"].model_copy(update={"name": "note", "value": "line one\n@misc{x,\n}"}),
    }
    record = first.model_copy(update={"fields": fields, "raw_text": "[1] text with } and @article{y,"})
    data = bib_extracted(_edited(report, {0: record}))
    (entry, *_) = _reparse(data)
    assert entry.fields["doi"].raw == "{10.1000/a_b%c}"
    decoded = _decoded(data)[extracted_entries(_edited(report, {0: record}))[0].key]
    title = decoded.fields["title"].value or ""
    # characters the decoder reads back exactly
    for part in (
        "100% ",
        "& #1: $x_y$ back\\slash",
        "Erd\u0151s\u2013R\u00e9nyi",
        "~ caf\u00e9",
        "\u6771\u4eac",
    ):
        assert part in title
    assert (decoded.fields["note"].value or "").startswith("line one @misc")
    starts = [line for line in data.decode().splitlines() if line.lstrip().startswith("@")]
    assert all(re.match(r"^@(comment\{|[a-z]+\{[^,\s]+,$)", line) for line in starts), starts


def test_keys_stay_unique_within_the_file(latex_planted: Project) -> None:
    report = latex_planted.report
    records = report.result.records
    bbl = [i for i, r in enumerate(records) if r.source_format is RecordSourceFormat.BBL_BIBITEM]
    first, second = records[bbl[0]], records[bbl[1]]
    clash = second.model_copy(update={"key": (first.key or "").upper()})
    text = bib_extracted(_edited(report, {bbl[1]: clash})).decode()
    keys = [r.key or "" for r in _reparse(text.encode())]
    assert len({k.casefold() for k in keys}) == len(keys)
    renamed = f"{(first.key or '').upper()}_2"
    assert renamed in keys
    assert f"is used by an earlier entry of this file; written as {renamed}" in text


def test_export_files_names(pdf_numeric: Project) -> None:
    files = export_files(pdf_numeric.report, ["bib-extracted", "bib-review", "migration-map"])
    assert list(files) == ["extracted.bib", "migration-map.csv", "migration-map.json", "review-required.bib"]
    assert files["extracted.bib"] == bib_extracted(pdf_numeric.report)


def test_output_is_deterministic(pdf_numeric: Project, tmp_path_factory: pytest.TempPathFactory) -> None:
    from tests.integration.style_compare.helpers import pipeline
    from tests.unit.report_exports.conftest import CONSISTENCY, _copy

    root = tmp_path_factory.mktemp("again")
    _copy(CONSISTENCY / "pdf", root, ("numeric_planted.pdf",))
    again = pipeline(root, ("numeric_planted.pdf",), command="fix").report
    assert bib_extracted(again) == bib_extracted(pdf_numeric.report)
