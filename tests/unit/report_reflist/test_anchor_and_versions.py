"""What anchors a change of the corrected list (design decision for 0.2.0): the reference's own
DOI, read reliably, that leads to a record agreeing on title, first author and year; or a match
found by a search that agrees at HIGH on title, every author family name, year and the venue,
volume or pages. Volume, issue and pages never come from a record found by a search, and a DOI
that names one version of a work with several is never written (``verdict.version_doi@1``)."""

from __future__ import annotations

import pytest

from citeproof.core.verdict.policy import VERSION_DOI_RULE
from citeproof.model.enums import Confidence, DiffBasis, DiffOp, ReadTier
from citeproof.model.fields import Uncertainty
from citeproof.model.manifest import Report
from citeproof.model.matching import TraceStep
from citeproof.model.record import BibRecord
from citeproof.model.verdict import VerificationResult
from citeproof.report import reflist_exports as rx
from tests.unit.report_reflist.conftest import entry


def _with_level(v: VerificationResult, field: str, level: str) -> VerificationResult:
    assert v.best_match is not None
    comps = tuple(
        c.model_copy(update={"level": level}) if c.field == field else c for c in v.best_match.comparisons
    )
    return v.model_copy(update={"best_match": v.best_match.model_copy(update={"comparisons": comps})})


def _with_reason(record: BibRecord, name: str | None, code: str) -> BibRecord:
    if name is None:
        u = record.uncertainty
        return record.model_copy(
            update={"uncertainty": u.model_copy(update={"reasons": tuple(sorted({*u.reasons, code}))})}
        )
    fv = record.fields[name]
    u = fv.uncertainty
    fields = {
        **record.fields,
        name: fv.model_copy(
            update={"uncertainty": u.model_copy(update={"reasons": tuple(sorted({*u.reasons, code}))})}
        ),
    }
    return record.model_copy(update={"fields": fields})


def _pages(report: Report) -> tuple[BibRecord, VerificationResult]:
    record, v = entry(report, 4)
    assert v is not None
    return record, v


def test_the_reference_s_own_doi_anchors_a_pages_change(report: Report) -> None:
    record, v = _pages(report)
    assert rx._anchor(record, v) == "identifier"
    (c,) = rx.plan_changes(record, v)
    assert c.field == "pages" and c.applied


@pytest.mark.parametrize(
    ("field", "level"),
    [
        ("title", "similar"),
        ("title", "diff"),
        ("authors", "some_overlap"),
        ("authors", "none"),
        ("year", "pm1"),
    ],
)
def test_a_record_that_disagrees_on_title_first_author_or_year_anchors_nothing(
    report: Report, field: str, level: str
) -> None:
    record, v = _pages(report)
    v = _with_level(v, field, level)
    assert rx._anchor(record, v) is None
    (c,) = rx.plan_changes(record, v)
    assert not c.applied and c.review


@pytest.mark.parametrize("name", ["title", "author", "year", "doi"])
def test_an_anchor_field_read_with_a_flag_anchors_nothing(report: Report, name: str) -> None:
    record, v = _pages(report)
    flagged = _with_reason(record, name, "dehyphenation_ambiguous")
    assert rx._anchor(flagged, v) is None
    assert not [c for c in rx.plan_changes(flagged, v) if c.applied]


@pytest.mark.parametrize("code", ["glued_label", "entry_too_short", "title_boundary_guessed"])
def test_a_reference_level_flag_anchors_nothing(report: Report, code: str) -> None:
    record, v = _pages(report)
    flagged = _with_reason(record, None, code)
    assert rx._anchor(flagged, v) is None
    assert not [c for c in rx.plan_changes(flagged, v) if c.applied]


def test_a_doi_that_is_not_the_matched_record_s_anchors_no_identifier_change(report: Report) -> None:
    record, v = _pages(report)
    doi = record.fields["doi"]
    other = record.model_copy(
        update={"fields": {**record.fields, "doi": doi.model_copy(update={"value": "10.9999/other.0001"})}}
    )
    assert rx._anchor(other, v) != "identifier"


def test_pages_from_a_search_found_record_are_never_written(report: Report) -> None:
    record, v = _pages(report)
    diff = v.field_differences[0].model_copy(update={"basis": DiffBasis.SEARCH_MATCH})
    (c,) = rx.plan_changes(record, v.model_copy(update={"field_differences": (diff,)}))
    assert not c.applied and "never changed from such a record" in c.note


@pytest.mark.parametrize("field", ["volume", "number"])
def test_volume_and_issue_from_a_search_found_record_are_never_written(report: Report, field: str) -> None:
    record, v = _pages(report)
    diff = v.field_differences[0].model_copy(
        update={"basis": DiffBasis.SEARCH_MATCH, "field": field, "before": "45", "after": "46"}
    )
    (c,) = rx.plan_changes(record, v.model_copy(update={"field_differences": (diff,)}))
    assert not c.applied


def test_a_doi_change_to_another_version_of_the_work_is_only_reported(report: Report) -> None:
    record, v = _pages(report)
    printed = record.field_value("doi")
    assert printed is not None
    version = "10.9999/miq.2021.0512.v2"
    diff = v.field_differences[0].model_copy(update={"field": "doi", "before": printed, "after": version})
    step = TraceStep(
        step="difference",
        rule=VERSION_DOI_RULE,
        result="other_version",
        detail=f"{version}: crossref: has-version",
    )
    forced = v.model_copy(update={"field_differences": (diff,), "trace": (*v.trace, step)})
    (c,) = rx.plan_changes(record, forced)
    assert not c.applied and c.review
    assert f"another version of this work has the DOI {version}" in c.note
    # the same change without the version step is written (positive control)
    (plain,) = rx.plan_changes(record, v.model_copy(update={"field_differences": (diff,)}))
    assert plain.applied


def test_an_identifier_only_reference_is_never_changed(report: Report) -> None:
    record, v = _pages(report)
    weak = record.model_copy(update={"read_tier": ReadTier.IDENTIFIER_ONLY})
    forced = v.model_copy(update={"read_tier": ReadTier.IDENTIFIER_ONLY, "identity_fields_high": False})
    assert rx._anchor(weak, forced) is None
    assert not [c for c in rx.plan_changes(weak, forced) if c.applied]


def test_a_doi_of_another_work_is_never_replaced_even_on_a_full_match(report: Report) -> None:
    # the reference may combine two works, so the matching work's DOI is only reported
    record, v = entry(report, 2)
    assert v is not None
    (c,) = [c for c in rx.plan_changes(record, v) if c.field == "doi"]
    assert not c.applied and c.after
    for field, level in (("authors", "first_family"), ("venue", "diff"), ("pages", "diff")):
        weaker = _with_level(v, field, level)
        (w,) = [c for c in rx.plan_changes(record, weaker) if c.field == "doi"]
        assert not w.applied, (field, level)


def test_a_low_confidence_anchor_field_anchors_nothing(report: Report) -> None:
    record, v = _pages(report)
    fv = record.fields["title"]
    low = record.model_copy(
        update={
            "fields": {
                **record.fields,
                "title": fv.model_copy(
                    update={
                        "uncertainty": Uncertainty(
                            confidence=Confidence.MEDIUM, reasons=("author_list_truncated",)
                        )
                    }
                ),
            }
        }
    )
    assert rx._anchor(low, v) is None


def _volume_unread(report: Report, after: str) -> tuple[BibRecord, VerificationResult]:
    record, v = _pages(report)
    fields = {k: f for k, f in record.fields.items() if k not in ("volume", "number")}
    diff = v.field_differences[0].model_copy(
        update={"field": "volume", "op": DiffOp.ADD, "before": None, "after": after}
    )
    return record.model_copy(update={"fields": fields}), v.model_copy(update={"field_differences": (diff,)})


def test_a_volume_printed_but_not_read_is_not_suggested_as_missing(report: Report) -> None:
    record, v = _pages(report)
    printed = record.fields["volume"].value
    assert printed and printed in (record.entry_text or "")
    record, v = _volume_unread(report, str(printed))
    assert rx.plan_changes(record, v) == ()


def test_a_volume_not_printed_is_still_suggested_positive_control(report: Report) -> None:
    record, v = _volume_unread(report, "987")
    (c,) = rx.plan_changes(record, v)
    assert c.field == "volume" and c.after == "987"
