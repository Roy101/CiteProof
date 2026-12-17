"""Retraction status synthesis (VERIFICATION_PROTOCOL.md section 15, ``retraction.status@1``)."""

from __future__ import annotations

import pytest

from citeproof.core.verdict.retraction import (
    compare_dates,
    not_checked,
    record_subject_keys,
    source_outcomes,
    subject_keys,
    synthesize,
)
from citeproof.model import Outcome, ProviderRecord, UnavailableReason, WorkKind
from citeproof.model.enums import RetractionStatus, UpdateType
from citeproof.model.provider import UpdateNotice, update_sort_key
from citeproof.model.record import DateParts
from tests.support.factories import make_evidence_ref
from tests.unit.verdict.builders import Run, doi_id, entry, provider_record

DOI = "10.1016/s0140-6736(97)11096-0"
NOTICE = "10.1016/s0140-6736(10)60175-4"
SUBJECT = (f"doi:{DOI}",)


def notice(
    kind: UpdateType,
    source: str,
    *,
    notice_doi: str | None = NOTICE,
    record_id: str | None = None,
    date: DateParts | None = None,
) -> UpdateNotice:
    return UpdateNotice(
        type=kind,
        notice_doi=notice_doi,
        source=source,
        record_id=record_id,
        date=date,
        evidence=make_evidence_ref(),
    )


def rec(
    provider: str,
    *updates: UpdateNotice,
    flags: tuple[str, ...] = (),
    title: str = "Ileal-lymphoid-nodular hyperplasia",
    doi: str = DOI,
    pmid: str | None = None,
) -> ProviderRecord:
    return provider_record(
        provider,
        doi,
        title=title,
        year=1998,
        doi=doi,
        pmid=pmid,
        flags=flags,
        updates=tuple(sorted(updates, key=update_sort_key)),
    )


ANSWERED = {"crossref": Outcome.FOUND, "openalex": Outcome.FOUND, "retraction_watch": Outcome.FOUND}


def test_wakefield_retracted_and_notices_deduplicated() -> None:
    date = DateParts(year=2010, month=2, day=6)
    records = [
        rec(
            "crossref",
            notice(UpdateType.RETRACTION, "publisher", date=date),
            notice(UpdateType.RETRACTION, "retraction-watch", date=date),
        ),
        rec(
            "retraction_watch", notice(UpdateType.RETRACTION, "retraction-watch", record_id="7262", date=date)
        ),
        rec("openalex", flags=("is_retracted",)),
    ]
    report = synthesize(SUBJECT, records, ANSWERED)
    assert report.status is RetractionStatus.RETRACTED
    # crossref's retraction-watch copy and the dataset row share (type, notice_doi, source)
    assert [(n.type, n.source) for n in report.notices] == [
        (UpdateType.RETRACTION, "publisher"),
        (UpdateType.RETRACTION, "retraction-watch"),
    ]
    assert report.sources_checked == ("crossref", "openalex", "retraction_watch")
    assert report.ambiguity is None


def test_records_of_other_works_are_ignored() -> None:
    other = rec("crossref", notice(UpdateType.RETRACTION, "publisher"), doi="10.1000/other")
    report = synthesize(SUBJECT, [other, rec("crossref")], {"crossref": Outcome.FOUND})
    assert report.status is RetractionStatus.NONE_FOUND
    assert report.notices == ()


@pytest.mark.parametrize(
    ("kinds", "status"),
    [
        ((UpdateType.CORRECTION,), RetractionStatus.CORRECTED),
        ((UpdateType.ERRATUM, UpdateType.EXPRESSION_OF_CONCERN), RetractionStatus.EXPRESSION_OF_CONCERN),
        ((UpdateType.PARTIAL_RETRACTION, UpdateType.CORRECTION), RetractionStatus.PARTIALLY_RETRACTED),
        ((UpdateType.WITHDRAWAL, UpdateType.PARTIAL_RETRACTION), RetractionStatus.WITHDRAWN),
        ((UpdateType.REMOVAL, UpdateType.WITHDRAWAL), RetractionStatus.REMOVED),
        ((UpdateType.RETRACTION, UpdateType.REMOVAL), RetractionStatus.RETRACTED),
        ((UpdateType.NEW_VERSION, UpdateType.OTHER), RetractionStatus.NONE_FOUND),
    ],
)
def test_highest_rank_wins(kinds: tuple[UpdateType, ...], status: RetractionStatus) -> None:
    notices = [notice(k, "publisher", notice_doi=f"10.1/n{i}") for i, k in enumerate(kinds)]
    report = synthesize(SUBJECT, [rec("crossref", *notices)], {"crossref": Outcome.FOUND})
    assert report.status is status
    assert len(report.notices) == len(kinds)


def test_label_disagreement_keeps_the_higher_rank() -> None:
    records = [
        rec("crossref", notice(UpdateType.CORRECTION, "publisher")),
        rec("retraction_watch", notice(UpdateType.RETRACTION, "retraction-watch", record_id="1")),
    ]
    report = synthesize(SUBJECT, records, ANSWERED)
    assert report.status is RetractionStatus.RETRACTED
    assert report.ambiguity == f"label_disagreement:{NOTICE}"


def test_reinstatement_after_the_retraction() -> None:
    records = [
        rec(
            "crossref",
            notice(UpdateType.RETRACTION, "publisher", date=DateParts(year=2019, month=3)),
            notice(UpdateType.REINSTATEMENT, "publisher", notice_doi="10.1/r", date=DateParts(year=2020)),
        )
    ]
    assert synthesize(SUBJECT, records, ANSWERED).status is RetractionStatus.REINSTATED


def test_reinstatement_before_the_retraction_keeps_retracted() -> None:
    records = [
        rec(
            "crossref",
            notice(UpdateType.RETRACTION, "publisher", date=DateParts(year=2021)),
            notice(UpdateType.REINSTATEMENT, "publisher", notice_doi="10.1/r", date=DateParts(year=2020)),
        )
    ]
    assert synthesize(SUBJECT, records, ANSWERED).status is RetractionStatus.RETRACTED


@pytest.mark.parametrize(
    ("retracted", "reinstated"),
    [
        (DateParts(year=2020, month=5), DateParts(year=2020)),  # same year, coarser precision
        (None, DateParts(year=2020)),
    ],
)
def test_reinstatement_order_unknown(retracted: DateParts | None, reinstated: DateParts) -> None:
    records = [
        rec(
            "crossref",
            notice(UpdateType.RETRACTION, "publisher", date=retracted),
            notice(UpdateType.REINSTATEMENT, "publisher", notice_doi="10.1/r", date=reinstated),
        )
    ]
    report = synthesize(SUBJECT, records, ANSWERED)
    assert (report.status, report.ambiguity) == (RetractionStatus.AMBIGUOUS, "reinstatement_order_unknown")


def test_reinstatement_without_notice() -> None:
    records = [rec("crossref", notice(UpdateType.REINSTATEMENT, "publisher"))]
    report = synthesize(SUBJECT, records, ANSWERED)
    assert (report.status, report.ambiguity) == (RetractionStatus.AMBIGUOUS, "reinstatement_without_notice")


def test_is_retracted_flag_alone_synthesizes_an_openalex_notice() -> None:
    report = synthesize(SUBJECT, [rec("openalex", flags=("is_retracted",))], {"openalex": Outcome.FOUND})
    assert report.status is RetractionStatus.RETRACTED
    (n,) = report.notices
    assert (n.type, n.source, n.record_id) == (UpdateType.RETRACTION, "openalex", DOI)


def test_is_retracted_with_only_a_correction_is_ambiguous() -> None:
    records = [
        rec("crossref", notice(UpdateType.CORRECTION, "publisher")),
        rec("openalex", flags=("is_retracted",)),
    ]
    report = synthesize(SUBJECT, records, ANSWERED)
    assert (report.status, report.ambiguity) == (
        RetractionStatus.AMBIGUOUS,
        "is_retracted_without_retraction_notice",
    )


def test_pulled_without_notice() -> None:
    report = synthesize(SUBJECT, [rec("openalex", flags=("is_pulled",))], {"openalex": Outcome.FOUND})
    assert (report.status, report.ambiguity) == (RetractionStatus.AMBIGUOUS, "pulled_without_notice")


def test_title_stamp_only() -> None:
    report = synthesize(
        SUBJECT, [rec("crossref", title="RETRACTED: Ileal-lymphoid-nodular hyperplasia")], ANSWERED
    )
    assert (report.status, report.ambiguity) == (RetractionStatus.AMBIGUOUS, "title_stamp_only")


def test_never_not_retracted_none_found_lists_sources() -> None:
    sources = {
        "crossref": Outcome.FOUND,
        "retraction_watch": Outcome.NOT_FOUND,
        "openalex": Outcome.UNAVAILABLE,
    }
    report = synthesize(SUBJECT, [rec("crossref")], sources)
    assert report.status is RetractionStatus.NONE_FOUND
    assert report.sources_checked == ("crossref", "retraction_watch")
    assert report.sources_unavailable == ("openalex",)


def test_not_checked_when_no_source_answered() -> None:
    report = synthesize(SUBJECT, [], {"crossref": Outcome.UNAVAILABLE})
    assert report.status is RetractionStatus.NOT_CHECKED
    assert report.sources_unavailable == ("crossref",)
    assert (
        synthesize((), [rec("crossref", notice(UpdateType.RETRACTION, "publisher"))], ANSWERED)
        == not_checked()
    )


def test_subject_keys_and_pmid_subjects() -> None:
    r = rec("pubmed", notice(UpdateType.RETRACTION, "pubmed"), pmid="9500320")
    assert record_subject_keys(r) == (f"doi:{DOI}", "pmid:9500320")
    assert subject_keys([r, rec("crossref")]) == (f"doi:{DOI}", "pmid:9500320")
    report = synthesize(("pmid:9500320",), [r], {"pubmed": Outcome.FOUND})
    assert report.status is RetractionStatus.RETRACTED


def test_source_outcomes() -> None:
    run = Run(entry({"title": "T", "doi": DOI}), WorkKind.JOURNAL_ARTICLE)
    run.lookup("crossref", doi_id(DOI), Outcome.FOUND, rec("crossref"))
    run.lookup("retraction_watch", doi_id(DOI), Outcome.NOT_FOUND)
    run.lookup("openalex", doi_id(DOI), Outcome.UNAVAILABLE, reason=UnavailableReason.TIMEOUT)
    run.lookup("europepmc", doi_id("10.1000/other"), Outcome.NOT_FOUND)  # not about the subject
    run.search("pubmed", Outcome.FOUND, rec("pubmed", pmid="9500320"))  # search hit of the subject
    assert source_outcomes(tuple(run.lookups), SUBJECT) == {
        "crossref": Outcome.FOUND,
        "openalex": Outcome.UNAVAILABLE,
        "pubmed": Outcome.FOUND,
        "retraction_watch": Outcome.NOT_FOUND,
    }


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        (DateParts(year=2010), DateParts(year=2011), -1),
        (DateParts(year=2012, month=1), DateParts(year=2011, month=12), 1),
        (DateParts(year=2010, month=2, day=6), DateParts(year=2010, month=2, day=6), 0),
        (DateParts(year=2010), DateParts(year=2010, month=2), None),
        (None, DateParts(year=2010), None),
    ],
)
def test_compare_dates(a: DateParts | None, b: DateParts | None, expected: int | None) -> None:
    assert compare_dates(a, b) == expected
