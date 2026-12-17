"""CP-STAT-001..008 end to end with the packaged ``publication-status.yaml``.

Retraction statuses are produced by the real ``retraction.status@1`` synthesis from provider
records with update notices; preprint relations come from a registry relation of the
matched record (``published_version_doi``) or from a ``preprint_of`` link between two
records of the bibliography.
"""

from __future__ import annotations

from typing import Any

import pytest

from citeproof.core.rules.context import provider_facts
from citeproof.core.verdict.retraction import subject_keys, synthesize
from citeproof.model.duplicates import RelatedLink
from citeproof.model.enums import (
    MatchDecision,
    Outcome,
    RelatedKind,
    RetractionStatus,
    Severity,
    UnavailableReason,
    UpdateType,
    Verdict,
    WorkKind,
)
from citeproof.model.rules_context import ProviderFacts
from citeproof.model.verdict import RetractionReport
from tests.unit.rulepack_metadata_status.helpers import (
    bib_records,
    counts,
    issues,
    notice,
    preprint_relation,
    record,
    rule_set,
    run,
    run_scenario,
    scenario,
    subject,
)

STAT_IDS = tuple(f"CP-STAT-{n:03d}" for n in range(1, 9))
RETRACTION_RULES = ("CP-STAT-001", "CP-STAT-002", "CP-STAT-004", "CP-STAT-005", "CP-STAT-006", "CP-STAT-008")

ARTICLE = (
    "@article{wakefield1998,\n  author = {Wakefield, A. J.},\n  title = {Ileal-lymphoid-nodular hyperplasia},\n"
    "  journal = {The Lancet},\n  year = 1998,\n  doi = {10.1016/s0140-6736(97)11096-0}\n}\n"
)
DOI = "10.1016/s0140-6736(97)11096-0"


def lancet(**kw: Any) -> Any:
    base: dict[str, Any] = {
        "doi": DOI,
        "title": "Ileal-lymphoid-nodular hyperplasia",
        "authors": "A. J. Wakefield",
        "year": 1998,
        "container": "The Lancet",
    }
    base.update(kw)
    return record("crossref", **base)


def report_for(rec: Any, outcome: Outcome = Outcome.FOUND) -> RetractionReport:
    subject_ids = subject_keys([rec])
    return synthesize(subject_ids, [rec], {"crossref": outcome})


def run_with_notices(*notices: Any, flags: tuple[str, ...] = ()) -> Any:
    rec = lancet(updates=tuple(notices), flags=flags)
    s = scenario(ARTICLE, rec, verdict=Verdict.VERIFIED, retraction=report_for(rec))
    return run_scenario(s)


# rule id -> (notice types that trigger it, expected status)
RETRACTION_CASES: dict[
    str, list[tuple[tuple[tuple[UpdateType, int | None], ...], tuple[str, ...], RetractionStatus]]
] = {
    "CP-STAT-001": [
        (((UpdateType.RETRACTION, 2010),), (), RetractionStatus.RETRACTED),
        (((UpdateType.PARTIAL_RETRACTION, 2010),), (), RetractionStatus.PARTIALLY_RETRACTED),
        ((), ("is_retracted",), RetractionStatus.RETRACTED),
    ],
    "CP-STAT-002": [
        (((UpdateType.EXPRESSION_OF_CONCERN, 2009),), (), RetractionStatus.EXPRESSION_OF_CONCERN)
    ],
    "CP-STAT-004": [
        (((UpdateType.WITHDRAWAL, 2010),), (), RetractionStatus.WITHDRAWN),
        (((UpdateType.REMOVAL, 2010),), (), RetractionStatus.REMOVED),
    ],
    "CP-STAT-005": [
        (((UpdateType.CORRECTION, 2001),), (), RetractionStatus.CORRECTED),
        (((UpdateType.ERRATUM, 2001),), (), RetractionStatus.CORRECTED),
    ],
    "CP-STAT-006": [(((UpdateType.CORRECTION, 2001),), ("is_retracted",), RetractionStatus.AMBIGUOUS)],
    "CP-STAT-008": [
        (((UpdateType.RETRACTION, 2010), (UpdateType.REINSTATEMENT, 2012)), (), RetractionStatus.REINSTATED)
    ],
}


@pytest.mark.parametrize(
    ("rule_id", "types", "flags", "status"),
    [(rid, t, f, st) for rid, cases in sorted(RETRACTION_CASES.items()) for t, f, st in cases],
)
def test_retraction_rules_positive(
    rule_id: str,
    types: tuple[tuple[UpdateType, int | None], ...],
    flags: tuple[str, ...],
    status: RetractionStatus,
) -> None:
    notices = [notice(t, year=y, doi=f"10.1016/n{i}") for i, (t, y) in enumerate(types)]
    rec = lancet(updates=tuple(notices), flags=flags)
    assert report_for(rec).status is status
    res = run_with_notices(*notices, flags=flags)
    (issue,) = issues(res, rule_id)
    assert issue.key == "wakefield1998"
    # exactly one retraction rule fires for one status
    assert sorted(i.rule_id for i in res.issues if i.rule_id in RETRACTION_RULES) == [rule_id]
    assert issue.evidence, "the retraction report's notices are the evidence"


@pytest.mark.parametrize("rule_id", RETRACTION_RULES)
def test_retraction_rules_negative(rule_id: str) -> None:
    res = run_with_notices()  # Crossref answered and lists no notice: none_found
    assert issues(res, rule_id) == []
    assert counts(res, rule_id)["passed"] == 1


def test_retraction_rules_do_not_fire_when_the_sources_were_unreachable() -> None:
    rec = lancet()
    report = synthesize(subject_keys([rec]), [], {"crossref": Outcome.UNAVAILABLE})
    assert report.status is RetractionStatus.NOT_CHECKED
    s = scenario(
        ARTICLE,
        None,
        verdict=Verdict.NOT_CHECKED,
        unavailable={"crossref": UnavailableReason.RATE_LIMITED},
        retraction=report,
    )
    res = run_scenario(s)
    for rule_id in RETRACTION_RULES:
        assert issues(res, rule_id) == []


def test_retraction_messages_and_severities() -> None:
    res = run_with_notices(notice(UpdateType.RETRACTION, year=2010))
    (issue,) = issues(res, "CP-STAT-001")
    assert issue.message == "'wakefield1998' has been retracted."
    assert issue.severity is Severity.ERROR
    res = run_with_notices(notice(UpdateType.EXPRESSION_OF_CONCERN, year=2010))
    (issue,) = issues(res, "CP-STAT-002")
    assert issue.severity is Severity.WARNING


# --------------------------------------------------------------------------- CP-STAT-007
def test_notice_cited_instead_of_the_work() -> None:
    notice_rec = lancet(
        doi="10.1016/s0140-6736(10)60175-4",
        title="Retraction—Ileal-lymphoid-nodular hyperplasia",
        kind=WorkKind.NOTICE,
    )
    res = run_scenario(scenario(ARTICLE, notice_rec))
    (issue,) = issues(res, "CP-STAT-007")
    assert (
        issue.message == "'wakefield1998' resolves to a notice (retraction/correction), not to the article."
    )
    assert issue.severity is Severity.WARNING
    neg = run_scenario(scenario(ARTICLE, lancet()))
    assert issues(neg, "CP-STAT-007") == [] and counts(neg, "CP-STAT-007")["passed"] == 1


def test_notice_rule_needs_a_match_and_evidence() -> None:
    notice_rec = lancet(kind=WorkKind.NOTICE)
    res = run_scenario(
        scenario(ARTICLE, notice_rec, verdict=Verdict.UNVERIFIED, decision=MatchDecision.POSSIBLE)
    )
    assert issues(res, "CP-STAT-007") == [] and counts(res, "CP-STAT-007")["not_applicable"] == 1
    s = scenario(ARTICLE, notice_rec)
    sparse = provider_facts(notice_rec, MatchDecision.MATCH).model_copy(update={"work_kind": None})
    evidence = {
        "crossref": ProviderFacts(outcome=Outcome.UNAVAILABLE, unavailable_reason=UnavailableReason.TIMEOUT),
        "dblp": sparse,
        "best": sparse,
    }
    res = run([subject(s, evidence=evidence)])
    assert issues(res, "CP-STAT-007") == [] and counts(res, "CP-STAT-007")["not_evaluable"] == 1


# --------------------------------------------------------------------------- CP-STAT-003
PREPRINT = (
    "@misc{vaswani2017,\n  author = {Vaswani, Ashish and Shazeer, Noam},\n  title = {Attention Is All You Need},\n"
    "  year = 2017,\n  eprint = {1706.03762},\n  archiveprefix = {arXiv}\n}\n"
)
PUBLISHED_DOI = "10.5555/3295222.3295349"


def arxiv_record(**kw: Any) -> Any:
    base: dict[str, Any] = {
        "doi": "10.48550/arxiv.1706.03762",
        "title": "Attention Is All You Need",
        "authors": "Ashish Vaswani;Noam Shazeer",
        "year": 2017,
        "kind": WorkKind.PREPRINT,
    }
    base.update(kw)
    return record("datacite", **base)


def test_superseded_preprint_from_a_registry_relation() -> None:
    rec = arxiv_record(relations=(preprint_relation(PUBLISHED_DOI),))
    res = run_scenario(scenario(PREPRINT, rec, verdict=Verdict.VERIFIED, work_kind=WorkKind.PREPRINT))
    (issue,) = issues(res, "CP-STAT-003")
    assert issue.message == f"Preprint 'vaswani2017' has a published version ({PUBLISHED_DOI})."
    assert issue.expected == PUBLISHED_DOI
    assert issue.severity is Severity.INFO
    assert issue.correction_policy.value == "suggest"


def test_preprint_without_a_known_published_version() -> None:
    res = run_scenario(
        scenario(PREPRINT, arxiv_record(), verdict=Verdict.VERIFIED, work_kind=WorkKind.PREPRINT)
    )
    assert issues(res, "CP-STAT-003") == [] and counts(res, "CP-STAT-003")["passed"] == 1


def test_published_work_with_a_preprint_relation_is_not_superseded() -> None:
    # a journal article whose record names a preprint relation is not itself a preprint
    rec = arxiv_record(kind=WorkKind.JOURNAL_ARTICLE, relations=(preprint_relation(PUBLISHED_DOI),))
    res = run_scenario(scenario(PREPRINT, rec, verdict=Verdict.VERIFIED, work_kind=WorkKind.JOURNAL_ARTICLE))
    assert issues(res, "CP-STAT-003") == [] and counts(res, "CP-STAT-003")["passed"] == 1


def test_unverified_entry_without_relations_is_unknown() -> None:
    s = scenario(
        PREPRINT,
        None,
        verdict=Verdict.NOT_CHECKED,
        work_kind=WorkKind.UNKNOWN,
        unavailable={"datacite": UnavailableReason.TIMEOUT},
    )
    res = run_scenario(s)
    assert issues(res, "CP-STAT-003") == [] and counts(res, "CP-STAT-003")["unknown"] == 1


BOTH = (
    PREPRINT + "@inproceedings{vaswani2017nips,\n  author = {Vaswani, Ashish and Shazeer, Noam},\n"
    "  title = {Attention Is All You Need},\n  booktitle = {Advances in Neural Information Processing Systems},\n"
    "  year = 2017\n}\n"
)


def test_superseded_preprint_from_a_bibliography_relation() -> None:
    pre, pub = bib_records(BOTH)
    a, b = sorted((pre, pub), key=lambda r: r.record_id)
    link = RelatedLink(
        a=a.record_id,
        b=b.record_id,
        kind=RelatedKind.PREPRINT_OF,
        direction="a_to_b" if a is pre else "b_to_a",
    )
    by_id = {pre.record_id: pre, pub.record_id: pub}
    subjects = [
        subject(
            scenario(
                r,
                None,
                verdict=Verdict.NOT_CHECKED,
                work_kind=WorkKind.UNKNOWN,
                unavailable={"crossref": UnavailableReason.TIMEOUT},
            ),
            related=[link],
            records_by_id=by_id,
        )
        for r in (pre, pub)
    ]
    res = run(subjects)
    (issue,) = issues(res, "CP-STAT-003")
    assert issue.key == "vaswani2017"
    assert issue.message == "Preprint 'vaswani2017' has a published version (entry 'vaswani2017nips')."
    assert issue.expected is None  # replacing the reference is another publication: advice only
    c = counts(res, "CP-STAT-003")
    assert c["findings"] == 1 and c["unknown"] == 1  # the published entry is not judged a preprint


def test_relation_and_registry_both_known_give_one_finding_each() -> None:
    pre, pub = bib_records(BOTH)
    a, b = sorted((pre, pub), key=lambda r: r.record_id)
    link = RelatedLink(
        a=a.record_id,
        b=b.record_id,
        kind=RelatedKind.PREPRINT_OF,
        direction="a_to_b" if a is pre else "b_to_a",
    )
    rec = arxiv_record(relations=(preprint_relation(PUBLISHED_DOI),))
    s = scenario(pre, rec, verdict=Verdict.VERIFIED, work_kind=WorkKind.PREPRINT)
    res = run([subject(s, related=[link], records_by_id={pre.record_id: pre, pub.record_id: pub})])
    found = issues(res, "CP-STAT-003")
    assert sorted(i.discriminator for i in found) == [f"doi:{PUBLISHED_DOI}", "key:vaswani2017nips"]


# --------------------------------------------------------------------------- pack shape
def test_status_pack_shape() -> None:
    rules = {r.id: r for r in rule_set().rules if r.id.startswith("CP-STAT")}
    assert sorted(rules) == list(STAT_IDS)
    for rid, r in rules.items():
        assert r.correction_policy.mode.value in ("none", "suggest"), rid  # never automatic
        assert r.correction_policy.field is None, rid  # another publication is never substituted


# --------------------------------------------------------------------------- precision cases
# Minimised from benchmark items R-dev-001 (engelfriet2015a2zg), R-validation-002
# (banerjee2017qbsg) and R-validation-003 (deluca2018y2zv).
ERRATUM = (
    "@article{engelfriet2015,\n  author = {Engelfriet, Joost},\n"
    "  title = {Erratum to: Top-down Tree Transducers with Regular Look-ahead},\n"
    "  journal = {Theory of Computing Systems},\n  year = 2015,\n  doi = {10.1007/s00224-015-9647-z}\n}\n"
)


def test_an_entry_that_cites_the_notice_is_not_told_it_resolves_to_one() -> None:
    notice_rec = record(
        "crossref",
        doi="10.1007/s00224-015-9647-z",
        title="Erratum to: Top-down Tree Transducers with Regular Look-ahead",
        authors="Joost Engelfriet",
        year=2015,
        container="Theory of Computing Systems",
        kind=WorkKind.NOTICE,
    )
    res = run_scenario(scenario(ERRATUM, notice_rec))
    assert issues(res, "CP-STAT-007") == [] and counts(res, "CP-STAT-007")["not_applicable"] == 1


PUBLISHED_WITH_ARXIV_DOI = (
    "@article{banerjee2017,\n  author = {Vaswani, Ashish and Shazeer, Noam},\n"
    "  title = {Attention Is All You Need},\n  journal = {Linear Algebra and its Applications},\n"
    "  year = 2017,\n  doi = {10.48550/arxiv.1706.03762}\n}\n"
)


def test_an_entry_naming_a_journal_is_not_called_a_preprint() -> None:
    # The entry describes the published article; its identifier names the preprint. That is a
    # metadata finding (wrong version identifier), not a cited preprint.
    rec = arxiv_record(relations=(preprint_relation(PUBLISHED_DOI),))
    s = scenario(PUBLISHED_WITH_ARXIV_DOI, rec, verdict=Verdict.VERIFIED, work_kind=WorkKind.PREPRINT)
    res = run_scenario(s)
    assert issues(res, "CP-STAT-003") == [] and counts(res, "CP-STAT-003")["passed"] == 1


PREPRINT_WITH_PUBLISHED_DOI = (
    "@misc{deluca2018,\n  author = {Vaswani, Ashish and Shazeer, Noam},\n  title = {Attention Is All You Need},\n"
    f"  year = 2017,\n  doi = {{{PUBLISHED_DOI}}},\n  eprint = {{1706.03762}},\n  archiveprefix = {{arXiv}}\n}}\n"
)


def test_a_preprint_entry_that_already_names_the_published_doi_is_not_told_so() -> None:
    rec = arxiv_record(relations=(preprint_relation(PUBLISHED_DOI),))
    s = scenario(PREPRINT_WITH_PUBLISHED_DOI, rec, verdict=Verdict.VERIFIED, work_kind=WorkKind.PREPRINT)
    res = run_scenario(s)
    assert issues(res, "CP-STAT-003") == [] and counts(res, "CP-STAT-003")["passed"] == 1
