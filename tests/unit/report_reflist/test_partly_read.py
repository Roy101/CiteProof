"""A "partly read" reference (tier ``identifier_only``: its DOI was read reliably, its title,
authors or year were not) is looked up by its DOI, but nothing is written into the corrected list
for it (design decision for 0.2.0): every difference is reported, to compare by hand, and every
surface (label, sentence, list summary, corrected list) says so in the same words."""

from __future__ import annotations

from citeproof.model.enums import ReadTier, Verdict
from citeproof.model.manifest import Report
from citeproof.model.record import BibRecord
from citeproof.model.verdict import VerificationResult
from citeproof.report import reflist_exports as rx
from tests.unit.report_reflist.conftest import entry


def _anchored_change(report: Report) -> tuple[BibRecord, VerificationResult]:
    """Reference 4 of the scenario: its own DOI anchors a pages change that is written in."""
    record, v = entry(report, 4)
    assert v is not None
    assert v.verdict is Verdict.VERIFIED_WITH_CORRECTIONS
    assert any(c.applied for c in rx.plan_changes(record, v))  # positive control
    return record, v


def _partly_read(record: BibRecord) -> BibRecord:
    return record.model_copy(update={"read_tier": ReadTier.IDENTIFIER_ONLY})


def _with_record(report: Report, record: BibRecord) -> Report:
    records = [record if r.record_id == record.record_id else r for r in report.result.records]
    return report.model_copy(update={"result": report.result.model_copy(update={"records": records})})


def test_a_partly_read_reference_is_never_changed_even_when_its_doi_anchors_the_record(
    report: Report,
) -> None:
    record, v = _anchored_change(report)
    # the anchor alone would allow the change: the tier rule withholds it
    changes = rx.plan_changes(_partly_read(record), v)
    assert changes
    assert not [c for c in changes if c.applied]
    for c in changes:
        assert c.review
        assert c.note == rx._PARTLY_READ
        assert "Compare with the registry record by hand." in c.note


def test_a_partly_read_reference_keeps_its_differences_as_reported_items(report: Report) -> None:
    record, v = _anchored_change(report)
    full = rx.plan_changes(record, v)
    partly = rx.plan_changes(_partly_read(record), v)
    # same fields and values (an applied change keeps the user's dash form; a reported one the
    # registry's)
    assert [(c.field, c.before) for c in full] == [(c.field, c.before) for c in partly]
    assert all(c.after for c in partly)


def test_the_corrected_list_keeps_a_partly_read_reference_as_given(report: Report) -> None:
    record, _v = _anchored_change(report)
    partly = _partly_read(record)
    (rl,) = rx.reference_lists(_with_record(report, partly))
    item = next(i for i in rl.items if i.record.record_id == record.record_id)
    assert item.corrected is None
    assert not item.changed
    assert item.label.endswith(f"({rx.DOI_ONLY_NOTE})")
    assert rx.DOI_ONLY_NOTE == "partly read: looked up by its DOI"
    assert item.sentence.endswith(rx._PARTLY_READ_SENTENCE)
    assert "compare by hand" in item.sentence
    assert record.raw_text.strip() in rl.corrected
    assert "partly read)" in rl.summary
    assert "by DOI only" not in rl.summary


def test_a_partly_read_reference_without_differences_gets_no_extra_sentence(report: Report) -> None:
    record, v = _anchored_change(report)
    plain = v.model_copy(update={"verdict": Verdict.VERIFIED, "field_differences": ()})
    partly = _partly_read(record)
    changes = rx.plan_changes(partly, plain)
    assert changes == ()
    assert rx._PARTLY_READ_SENTENCE not in rx._sentence(partly, plain, changes)


def test_a_readable_reference_is_not_described_as_partly_read(report: Report) -> None:
    record, v = _anchored_change(report)
    changes = rx.plan_changes(record, v)
    assert rx._PARTLY_READ_SENTENCE not in rx._sentence(record, v, changes)
    assert not [c for c in changes if c.note == rx._PARTLY_READ]
