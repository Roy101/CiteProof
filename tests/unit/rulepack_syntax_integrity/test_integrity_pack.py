"""CP-INT-001..015 end to end with the packaged ``reference-integrity.yaml``.

The verdict-driven rules (CP-INT-001..007, -014) and the signal rules (CP-INT-011, -012,
-015) read ``entry.verdict``/``entry.signals``, which the verdict policy  computes.
Their fixtures are hand-built :class:`VerificationResult` values that pass the model's own
policy validators, turned into rule facts by the real :func:`entry_facts`.
"""

from __future__ import annotations

from typing import Any

import pytest

from citeproof.core.rules.context import entry_facts, evidence_view
from citeproof.core.rules.engine import EntrySubject
from citeproof.model.enums import (
    Confidence,
    IndependenceGroup,
    MatchDecision,
    Outcome,
    ProviderRole,
    Severity,
    SignalStrength,
    UnavailableReason,
    Verdict,
    WorkKind,
)
from citeproof.model.evidence import EvidenceRef
from citeproof.model.matching import MatchResult
from citeproof.model.record import BibRecord
from citeproof.model.rules_context import ProviderFacts
from citeproof.model.verdict import SIGNAL_CATALOGUE, ProviderCoverage, Signal, VerificationResult
from tests.unit.rulepack_syntax_integrity.helpers import counts, issues, records, run, run_bib

ENTRY = "@article{ref1, author = {Smith, John}, title = {A Title}, journal = {J. Test}, year = 2020}"
EV_ID = "e" * 64


def _record() -> BibRecord:
    (rec,) = records(ENTRY)
    return rec


def cov(provider: str, outcome: Outcome, reason: UnavailableReason | None = None) -> ProviderCoverage:
    return ProviderCoverage(
        provider=provider,
        role=ProviderRole.SEARCH_REGISTRY,
        relevant_to_work_kind=True,
        outcome=outcome,
        unavailable_reason=reason,
        requests=1,
    )


def match(
    rid: str, cand: str, decision: MatchDecision = MatchDecision.MATCH, cluster: str = "doi:10.1/a"
) -> MatchResult:
    return MatchResult(
        record_id=rid,
        candidate_id=cand,
        work_cluster_id=cluster,
        comparisons=(),
        constraints=(),
        total_weight=15000,
        upper_threshold=12000,
        lower_threshold=4000,
        decision=decision,
        trace=(),
    )


def signal(code: str, strength: SignalStrength = SignalStrength.STRONG, provider: str = "crossref") -> Signal:
    spec = SIGNAL_CATALOGUE[code]
    return Signal(
        code=code,
        strength=strength,
        independence_group=IndependenceGroup(spec.group),
        basis_confidence=Confidence.EXACT,
        readings_checked=("10.1000/x",) if spec.needs_readings else (),
        evidence=(
            EvidenceRef(evidence_id=EV_ID, provider=spec.evidence_provider or provider, json_paths=()),
        ),
    )


def verification(verdict: Verdict, **kw: Any) -> VerificationResult:
    rid = _record().record_id
    base: dict[str, Any] = {"record_id": rid, "verdict": verdict, "policy_version": "1"}
    if verdict is Verdict.VERIFIED:
        base["best_match"] = match(rid, "c1")
        base["coverage"] = (cov("crossref", Outcome.FOUND),)
    elif verdict is Verdict.LIKELY_FABRICATED:
        base["relevance_table_version"] = "1.0.0"
        base["work_kind"] = WorkKind.JOURNAL_ARTICLE
        base["signals"] = (signal("doi.not_registered"), signal("search.no_candidate"))
        base["coverage"] = (cov("crossref", Outcome.NOT_FOUND), cov("openalex", Outcome.NOT_FOUND))
    elif verdict is Verdict.AMBIGUOUS:
        base["best_match"] = match(rid, "c1")
        base["alternatives"] = (match(rid, "c2", cluster="doi:10.1/b"),)
        base["coverage"] = (cov("crossref", Outcome.FOUND),)
    elif verdict is Verdict.NOT_CHECKED:
        base["coverage"] = (
            cov("crossref", Outcome.UNAVAILABLE, UnavailableReason.RATE_LIMITED),
            cov("openalex", Outcome.UNAVAILABLE, UnavailableReason.TIMEOUT),
        )
    elif verdict is Verdict.UNRESOLVED:
        base["coverage"] = (
            cov("crossref", Outcome.NOT_FOUND),
            cov("openalex", Outcome.UNAVAILABLE, UnavailableReason.SERVER_ERROR),
        )
    else:
        base["coverage"] = (cov("crossref", Outcome.NOT_FOUND), cov("openalex", Outcome.NOT_FOUND))
    base.update(kw)
    return VerificationResult(**base)


def run_verified(v: VerificationResult | None, evidence: dict[str, ProviderFacts] | None = None) -> Any:
    rec = _record()
    view = evidence_view(v)
    subject = EntrySubject(
        record_id=rec.record_id,
        facts=entry_facts(rec, verification=v),
        evidence=evidence if evidence is not None else dict(view.facts),
        location=rec.location,
        verification_refs=view.verification_refs,
    )
    return run([subject])


VERDICT_RULES: dict[str, Verdict] = {
    "CP-INT-001": Verdict.LIKELY_FABRICATED,
    "CP-INT-002": Verdict.ID_POINTS_ELSEWHERE,
    "CP-INT-003": Verdict.IDENTIFIER_CONFLICT,
    "CP-INT-004": Verdict.HYBRID_SUSPECTED,
    "CP-INT-005": Verdict.AMBIGUOUS,
    "CP-INT-006": Verdict.UNVERIFIED,
    "CP-INT-007": Verdict.UNRESOLVED,
    "CP-INT-014": Verdict.NOT_CHECKED,
}


@pytest.mark.parametrize(("rule_id", "verdict"), sorted(VERDICT_RULES.items()))
def test_verdict_rules_fire_only_for_their_verdict(rule_id: str, verdict: Verdict) -> None:
    pos = run_verified(verification(verdict))
    (issue,) = issues(pos, rule_id)
    assert issue.key == "ref1"
    # exactly one verdict rule fires per entry
    fired = sorted(i.rule_id for i in pos.issues if i.rule_id in VERDICT_RULES)
    assert fired == [rule_id]
    for other in (Verdict.VERIFIED, *[v for v in VERDICT_RULES.values() if v is not verdict]):
        assert issues(run_verified(verification(other)), rule_id) == [], other


def test_verdict_rules_are_unknown_without_a_verification_result() -> None:
    res = run_verified(None)
    for rule_id in VERDICT_RULES:
        assert issues(res, rule_id) == []
        assert counts(res, rule_id)["unknown"] == 1  # never silently "passed"


def test_likely_fabricated_message_and_severity() -> None:
    (issue,) = issues(run_verified(verification(Verdict.LIKELY_FABRICATED)), "CP-INT-001")
    assert issue.severity is Severity.ERROR
    assert issue.message == (
        "'ref1' could not be found and independent signals indicate it does not exist (LIKELY_FABRICATED)."
    )
    assert issue.evidence  # the verification's evidence is attached


def test_unverified_message_is_not_an_accusation() -> None:
    (issue,) = issues(run_verified(verification(Verdict.UNVERIFIED)), "CP-INT-006")
    assert issue.severity is Severity.INFO and "not evidence of fabrication" in issue.message


def test_id_points_elsewhere_proposes_the_best_match_doi() -> None:
    best = ProviderFacts(outcome=Outcome.FOUND, decision=MatchDecision.MATCH, doi="10.1000/right")
    (issue,) = issues(run_verified(verification(Verdict.ID_POINTS_ELSEWHERE), {"best": best}), "CP-INT-002")
    assert issue.field == "doi" and issue.expected == "10.1000/right"
    assert issue.message.endswith("best match by metadata: '10.1000/right'.")


@pytest.mark.parametrize(
    ("rule_id", "code", "strength"),
    [
        ("CP-INT-011", "doi.not_registered", SignalStrength.STRONG),
        ("CP-INT-012", "id.not_registered", SignalStrength.STRONG),
        ("CP-INT-015", "internal.doi_prefix_venue_mismatch", SignalStrength.WEAK),
    ],
)
def test_signal_rules(rule_id: str, code: str, strength: SignalStrength) -> None:
    pos = run_verified(verification(Verdict.UNVERIFIED, signals=(signal(code, strength),)))
    (issue,) = issues(pos, rule_id)
    assert issue.key == "ref1"
    neg = run_verified(verification(Verdict.UNVERIFIED))
    assert issues(neg, rule_id) == [] and counts(neg, rule_id)["passed"] == 1
    other = next(c for c in ("doi.not_registered", "id.not_registered") if c != code)
    assert issues(run_verified(verification(Verdict.UNVERIFIED, signals=(signal(other),))), rule_id) == []


# --------------------------------------------------------------------------- identifier rules
BASE = "author = {A}, title = {T}, journal = {J}, year = 2020"
ID_CASES: list[tuple[str, str, str, list[tuple[str, str | None, str | None]]]] = [
    (
        "CP-INT-008",
        f"@article{{a, {BASE}, doi = {{10.1000}}}}",
        f"@article{{a, {BASE}, doi = {{https://doi.org/10.1000/xyz}}}}",
        [("a", "doi", None)],
    ),
    (
        "CP-INT-008",
        f"@article{{a, {BASE}, doi = {{<10.1000/XYZ>}}}}",
        f"@article{{a, {BASE}}}",
        [("a", "doi", "10.1000/xyz")],
    ),
    (
        "CP-INT-009",
        f"@article{{b, {BASE}, issn = {{0028-0835}}}}",
        f"@article{{b, {BASE}, issn = {{0028-0836}}}}",
        [("b", "issn", None)],
    ),
    (
        "CP-INT-010",
        f"@article{{c, {BASE}, url = {{https://doi.org/10.1000/XYZ}}}}",
        f"@article{{c, {BASE}, doi = {{10.1000/xyz}}, url = {{https://doi.org/10.1000/XYZ}}}}",
        [("c", "doi", "10.1000/xyz")],
    ),
    (
        "CP-INT-013",
        f"@article{{d, {BASE}, eprint = {{0713.1234}}, archiveprefix = {{arXiv}}}}",
        f"@article{{d, {BASE}, eprint = {{0704.0001}}, archiveprefix = {{arXiv}}}}",
        [("d", "eprint", None)],
    ),
]


@pytest.mark.parametrize(("rule_id", "positive", "negative", "expected"), ID_CASES)
def test_identifier_rules(
    rule_id: str, positive: str, negative: str, expected: list[tuple[str, str | None, str | None]]
) -> None:
    pos = run_bib(positive)
    assert sorted((i.key, i.field, i.expected) for i in issues(pos, rule_id)) == expected
    neg = run_bib(negative)
    assert issues(neg, rule_id) == []
    assert counts(neg, rule_id)["unknown"] == 0


def test_identifier_rule_messages() -> None:
    res = run_bib(f"@book{{b, {BASE}, isbn = {{978-3-16-148410-1}}}}")
    (issue,) = issues(res, "CP-INT-009")
    assert issue.message == "ISBN '978-3-16-148410-1' of 'b' has an invalid check digit."
    res = run_bib(f"@article{{c, {BASE}, url = {{https://doi.org/10.1000/XYZ}}}}")
    (issue,) = issues(res, "CP-INT-010")
    assert issue.message == "'c' has a DOI only inside a URL; add doi = {10.1000/xyz}."
    res = run_bib(f"@article{{a, {BASE}, doi = {{10.1000}}}}")
    (issue,) = issues(res, "CP-INT-008")
    assert issue.message == "doi '{10.1000}' of 'a' is not a valid DOI." and issue.expected is None


def test_doi_syntax_is_not_applicable_without_a_doi() -> None:
    res = run_bib(f"@article{{a, {BASE}}}")
    assert counts(res, "CP-INT-008") == {
        "evaluated": 1,
        "not_applicable": 1,
        "passed": 0,
        "findings": 0,
        "unknown": 0,
    }
