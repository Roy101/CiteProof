"""Verdict identifier checks for every routed identifier (VERIFICATION_PROTOCOL.md sections 2.2,
7.1 row 9 and 9.1): PMID (PubMed, Europe PMC fallback), PMCID (Europe PMC, never an absence
fact), OpenAlex work id (OpenAlex), Semantic Scholar paper id and CorpusId (Semantic Scholar)."""

from __future__ import annotations

import pytest

from citeproof.core.verdict.policy import POLICY_RULE
from citeproof.core.verdict.signals import ID_OWNERS, check_identifiers, entry_identifiers
from citeproof.model import (
    Identifier,
    IdentifierSet,
    IdentifierType,
    Outcome,
    UnavailableReason,
    Verdict,
    VerificationResult,
    WorkKind,
)
from tests.unit.verdict.builders import Run, entry, provider_record, view

FAKE_TITLE = "Neural reference verification with contrastive graph priors"
S2_ID = "204e3073870fae3d05bcbc2f6a8e263d9b72e776"

#: (entry field, value, identifier type, checking provider, documented absence rule or None)
CASES = [
    ("pmid", "29999991", IdentifierType.PMID, "pubmed", "pubmed.esummary_uid_error@1"),
    ("pmcid", "PMC3159421", IdentifierType.PMCID, "europepmc", None),
    ("openalex", "W2963403868", IdentifierType.OPENALEX, "openalex", "openalex.404_singleton@1"),
    ("s2", S2_ID, IdentifierType.S2, "semanticscholar", "semanticscholar.404_paper@1"),
    ("s2_corpus", "13756489", IdentifierType.S2_CORPUS, "semanticscholar", "semanticscholar.404_paper@1"),
]
IDS = [c[0] for c in CASES]


def _fake(field: str, value: str) -> object:
    return entry(
        {"title": FAKE_TITLE, "author": "Smith, J. and Lee, K.", "year": "2022", field: value},
        entry_type="article",
    )


def _checks(run: Run) -> tuple[object, ...]:
    ids = entry_identifiers(run.record, view(run.record, run.kind))
    return check_identifiers(ids, tuple(run.lookups), run.evidence, tuple(run.ra_answers))


def row(result: VerificationResult) -> int:
    step = next(t for t in result.trace if t.rule == POLICY_RULE)
    return int(step.result.split(":")[0].removeprefix("row "))


def test_owner_table() -> None:
    assert {t: o for t, (o, _) in ID_OWNERS.items()} == {
        IdentifierType.DBLP: "dblp",
        IdentifierType.PMID: "pubmed",
        IdentifierType.PMCID: "europepmc",
        IdentifierType.OPENALEX: "openalex",
        IdentifierType.S2: "semanticscholar",
        IdentifierType.S2_CORPUS: "semanticscholar",
    }


@pytest.mark.parametrize(("field", "value", "id_type", "provider", "rule"), CASES, ids=IDS)
def test_entry_identifier_is_listed(
    field: str, value: str, id_type: IdentifierType, provider: str, rule: str | None
) -> None:
    rec = _fake(field, value)
    (ident,) = entry_identifiers(rec, view(rec, WorkKind.JOURNAL_ARTICLE))  # type: ignore[arg-type]
    assert ident.type is id_type and ident.readings == (value,) and ident.field == field
    assert ident.key == f"{id_type.value}:{value}"


@pytest.mark.parametrize(("field", "value", "id_type", "provider", "rule"), CASES, ids=IDS)
def test_documented_absence(
    field: str, value: str, id_type: IdentifierType, provider: str, rule: str | None
) -> None:
    ident = Identifier(type=id_type, value=value)
    run = Run(_fake(field, value), WorkKind.JOURNAL_ARTICLE).lookup(provider, ident, Outcome.NOT_FOUND)  # type: ignore[arg-type]
    (chk,) = _checks(run)
    assert chk.checked  # type: ignore[attr-defined]
    assert chk.absent is (rule is not None)  # type: ignore[attr-defined]
    # an absence under another rule is never documented absence
    other = Run(_fake(field, value), WorkKind.JOURNAL_ARTICLE).lookup(  # type: ignore[arg-type]
        provider, ident, Outcome.NOT_FOUND, rule=f"{provider}.some_other_rule@1"
    )
    (chk,) = _checks(other)
    assert chk.checked and not chk.absent  # type: ignore[attr-defined]


@pytest.mark.parametrize(("field", "value", "id_type", "provider", "rule"), CASES, ids=IDS)
@pytest.mark.parametrize(
    "reason",
    [UnavailableReason.RATE_LIMITED, UnavailableReason.PRIVACY_BLOCKED, UnavailableReason.DISABLED],
)
def test_unanswered_lookup_leaves_the_identifier_unchecked(
    field: str,
    value: str,
    id_type: IdentifierType,
    provider: str,
    rule: str | None,
    reason: UnavailableReason,
) -> None:
    ident = Identifier(type=id_type, value=value)
    run = Run(_fake(field, value), WorkKind.JOURNAL_ARTICLE).lookup(  # type: ignore[arg-type]
        provider, ident, Outcome.UNAVAILABLE, reason=reason
    )
    (chk,) = _checks(run)
    assert not chk.checked and reason.value in chk.unchecked_reason  # type: ignore[attr-defined]
    (chk,) = _checks(Run(_fake(field, value), WorkKind.JOURNAL_ARTICLE))  # type: ignore[arg-type]
    assert not chk.checked and "no lookup" in chk.unchecked_reason  # type: ignore[attr-defined]


@pytest.mark.parametrize(("field", "value", "id_type", "provider", "rule"), CASES, ids=IDS)
def test_unchecked_identifier_without_match_is_unresolved(
    field: str, value: str, id_type: IdentifierType, provider: str, rule: str | None
) -> None:
    """Row 9: a routed identifier the policy blocked (or its registry did not answer) cannot
    be checked, so an entry with no match is UNRESOLVED, never LIKELY_FABRICATED."""
    run = Run(_fake(field, value), WorkKind.JOURNAL_ARTICLE)  # type: ignore[arg-type]
    run.lookup(
        provider,
        Identifier(type=id_type, value=value),
        Outcome.UNAVAILABLE,
        reason=UnavailableReason.PRIVACY_BLOCKED,
    )
    run.search("crossref", Outcome.NOT_FOUND)
    run.search("openalex", Outcome.NOT_FOUND)
    res = run.decide()
    assert res.verdict is Verdict.UNRESOLVED and row(res) == 9


@pytest.mark.parametrize(
    ("field", "value", "id_type", "provider", "rule"),
    [c for c in CASES if c[4]],
    ids=[c[0] for c in CASES if c[4]],
)
def test_documented_absence_and_empty_searches_reach_likely_fabricated(
    field: str, value: str, id_type: IdentifierType, provider: str, rule: str | None
) -> None:
    run = Run(_fake(field, value), WorkKind.JOURNAL_ARTICLE)  # type: ignore[arg-type]
    run.lookup(provider, Identifier(type=id_type, value=value), Outcome.NOT_FOUND)
    run.search("crossref", Outcome.NOT_FOUND)
    run.search("openalex", Outcome.NOT_FOUND)
    res = run.decide()
    assert res.verdict is Verdict.LIKELY_FABRICATED
    sig = next(s for s in res.signals if s.code == "id.not_registered")
    assert {e.provider for e in sig.evidence} == {provider}


def test_pmcid_absence_at_europepmc_is_no_signal() -> None:
    """Europe PMC mirrors PubMed Central: its empty answer is not the PMCID's absence."""
    run = Run(_fake("pmcid", "PMC3159421"), WorkKind.JOURNAL_ARTICLE)  # type: ignore[arg-type]
    run.lookup("europepmc", Identifier(type=IdentifierType.PMCID, value="PMC3159421"), Outcome.NOT_FOUND)
    run.search("crossref", Outcome.NOT_FOUND)
    run.search("openalex", Outcome.NOT_FOUND)
    res = run.decide()
    assert "id.not_registered" not in {s.code for s in res.signals}
    assert res.verdict is not Verdict.LIKELY_FABRICATED


def test_pmid_is_checked_by_a_europepmc_record_when_pubmed_did_not_answer() -> None:
    pmid = Identifier(type=IdentifierType.PMID, value="9500320")
    rec = provider_record("europepmc", "MED:9500320", title="T", pmid="9500320")
    run = Run(_fake("pmid", "9500320"), WorkKind.JOURNAL_ARTICLE)  # type: ignore[arg-type]
    run.lookup("pubmed", pmid, Outcome.UNAVAILABLE, reason=UnavailableReason.SERVER_ERROR)
    run.lookup("europepmc", pmid, Outcome.FOUND, rec)
    (chk,) = _checks(run)
    assert chk.checked and not chk.absent  # type: ignore[attr-defined]
    assert {e.provider for e in chk.evidence} == {"europepmc"}  # type: ignore[attr-defined]
    # a Europe PMC record without the PMID does not check it
    other = provider_record("europepmc", "MED:1", title="T").model_copy(
        update={"identifiers": IdentifierSet(pmid="1")}
    )
    run2 = Run(_fake("pmid", "9500320"), WorkKind.JOURNAL_ARTICLE)  # type: ignore[arg-type]
    run2.lookup("pubmed", pmid, Outcome.UNAVAILABLE, reason=UnavailableReason.SERVER_ERROR)
    run2.lookup("europepmc", pmid, Outcome.FOUND, other)
    (chk,) = _checks(run2)
    assert not chk.checked and "server_error" in chk.unchecked_reason  # type: ignore[attr-defined]
    # Europe PMC's empty answer never makes the PMID absent
    run3 = Run(_fake("pmid", "9500320"), WorkKind.JOURNAL_ARTICLE)  # type: ignore[arg-type]
    run3.lookup("pubmed", pmid, Outcome.UNAVAILABLE, reason=UnavailableReason.TIMEOUT)
    run3.lookup("europepmc", pmid, Outcome.NOT_FOUND)
    (chk,) = _checks(run3)
    assert not chk.checked and not chk.absent  # type: ignore[attr-defined]


def test_lookup_of_the_entrys_openalex_id_verifies_the_entry() -> None:
    title = "Deep Residual Learning for Image Recognition"
    rec = entry(
        {
            "title": title,
            "author": "He, Kaiming and Zhang, Xiangyu and Ren, Shaoqing and Sun, Jian",
            "year": "2016",
            "booktitle": "2016 IEEE Conference on Computer Vision and Pattern Recognition (CVPR)",
            "pages": "770--778",
            "openalex": "W2194775991",
        },
        entry_type="inproceedings",
    )
    found = provider_record(
        "openalex",
        "W2194775991",
        title=title,
        authors="Kaiming He; Xiangyu Zhang; Shaoqing Ren; Jian Sun",
        year=2016,
        kind=WorkKind.PROCEEDINGS_ARTICLE,
        container="2016 IEEE Conference on Computer Vision and Pattern Recognition (CVPR)",
        pages="770-778",
    ).model_copy(update={"identifiers": IdentifierSet(openalex="W2194775991")})
    run = Run(rec, WorkKind.PROCEEDINGS_ARTICLE)
    run.lookup(
        "openalex", Identifier(type=IdentifierType.OPENALEX, value="W2194775991"), Outcome.FOUND, found
    )
    res = run.decide()
    assert res.best_match is not None and res.best_match.candidate_id == "openalex:W2194775991"
    assert res.verdict in (Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS)
    (chk,) = _checks(run)
    assert chk.checked and not chk.absent  # type: ignore[attr-defined]
