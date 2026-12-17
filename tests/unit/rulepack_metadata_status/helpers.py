"""Builders for the metadata and publication-status rule-pack tests (TEST USE ONLY).

The chain is the production one: ``.bib`` text goes through the real reader and the real
records normalizer; provider records become candidates and a :class:`VerificationResult`
that passes the model's own validators; :func:`evidence_view` and :func:`entry_facts` turn
them into rule facts; the real engine runs the two packaged packs
(``metadata-accuracy.yaml``, ``publication-status.yaml``) loaded as built-ins.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from citeproof.core.normalize.names import person_from_display
from citeproof.core.normalize.records import normalize_records
from citeproof.core.rules.checks import builtin_registry
from citeproof.core.rules.context import entry_facts, evidence_view
from citeproof.core.rules.engine import EngineInput, EngineResult, EntrySubject, run_rules
from citeproof.core.rules.loader import RuleSet, RuleSource, load_rules
from citeproof.core.rules.registry import CheckRegistry
from citeproof.formats.bibtex.reader import read_bib
from citeproof.model import (
    BibRecord,
    Candidate,
    DateParts,
    Identifier,
    IdentifierSet,
    IdentifierType,
    OutboundQuery,
    ProviderRecord,
    RetrievalMode,
)
from citeproof.model.duplicates import RelatedLink
from citeproof.model.enums import (
    Confidence,
    MatchDecision,
    Outcome,
    ProviderRole,
    RelatedKind,
    UnavailableReason,
    Verdict,
    WorkKind,
)
from citeproof.model.issue import Issue
from citeproof.model.matching import MatchResult
from citeproof.model.provider import Relation, UpdateNotice
from citeproof.model.rules_context import (
    CheckInput,
    CheckOutcome,
    CtxFacts,
    DocumentFacts,
    EntryFacts,
    ProviderFacts,
)
from citeproof.model.verdict import ProviderCoverage, RetractionReport, VerificationResult
from tests.support.factories import make_evidence, make_evidence_ref, make_request

ROOT = Path(__file__).resolve().parents[3]
RULES_DIR = ROOT / "src" / "citeproof" / "data" / "rules"
PACKS = ("metadata-accuracy.yaml", "publication-status.yaml")
AS_OF = "2026-12-11"
ARTIFACT = "cd" * 32

ROLES: dict[str, ProviderRole] = {
    "arxiv": ProviderRole.ID_REGISTRY,
    "crossref": ProviderRole.SEARCH_REGISTRY,
    "datacite": ProviderRole.SEARCH_REGISTRY,
    "dblp": ProviderRole.SEARCH_REGISTRY,
    "openalex": ProviderRole.SEARCH_REGISTRY,
}


def registry() -> CheckRegistry:
    return builtin_registry()


def rule_set() -> RuleSet:
    sources = [
        RuleSource(name=n, text=(RULES_DIR / n).read_text(encoding="utf-8"), builtin=True) for n in PACKS
    ]
    return load_rules(sources, registry())


def ctx(**kw: Any) -> CtxFacts:
    base: dict[str, Any] = {"as_of_year": 2026, "input_formats": ("bibtex",), "backend": "bibtex"}
    base.update(kw)
    return CtxFacts(**base)


# --------------------------------------------------------------------------- entries
def bib_records(text: str) -> tuple[BibRecord, ...]:
    """Parse ``text`` with the real reader and normalize it with the real records stage."""
    read = read_bib(text.encode("utf-8"), artifact_id=ARTIFACT, path="refs.bib")
    return normalize_records(read.records, [read.bib_file])


def bib_record(text: str) -> BibRecord:
    (rec,) = bib_records(text)
    return rec


# --------------------------------------------------------------------------- provider side
def record(
    provider: str,
    *,
    doi: str | None = "10.1000/xyz",
    title: str | None = "A Study of Things",
    authors: str = "John Smith;Jane Doe",
    year: int | None = 2020,
    container: str | None = None,
    short_containers: tuple[str, ...] = (),
    volume: str | None = None,
    issue: str | None = None,
    pages: str | None = None,
    article_number: str | None = None,
    publisher: str | None = None,
    kind: WorkKind = WorkKind.JOURNAL_ARTICLE,
    record_id: str | None = None,
    **overrides: Any,
) -> ProviderRecord:
    ev = make_evidence(request=make_request(provider=provider, doi=doi or "10.1000/none"))
    people = tuple(p for p in (person_from_display(n) for n in authors.split(";") if n.strip()) if p)
    if "updates" in overrides:
        overrides["updates"] = tuple(
            sorted(
                overrides["updates"],
                key=lambda u: (u.type.value, u.notice_doi or "", u.source, u.record_id or ""),
            )
        )
    return ProviderRecord(
        provider=provider,
        provider_record_id=record_id or doi or f"{provider}-1",
        identifiers=IdentifierSet(doi=doi),
        title=title,
        authors=people,
        issued=DateParts(year=year) if year is not None else None,
        container_title=container,
        short_container_titles=short_containers,
        volume=volume,
        issue=issue,
        pages=pages,
        article_number=article_number,
        publisher=publisher,
        work_kind=kind,
        evidence=make_evidence_ref(ev),
        **overrides,
    )


def notice(
    kind: Any, *, source: str = "crossref", year: int | None = None, doi: str = "10.1000/n1"
) -> UpdateNotice:
    ev = make_evidence(request=make_request(provider="crossref", doi=doi))
    return UpdateNotice(
        type=kind,
        notice_doi=doi,
        source=source,
        date=DateParts(year=year) if year is not None else None,
        evidence=make_evidence_ref(ev),
    )


def preprint_relation(doi: str, *, kind: str = "is-preprint-of") -> Relation:
    ev = make_evidence(request=make_request(provider="crossref", doi=doi))
    return Relation(
        type=kind, target=Identifier(type=IdentifierType.DOI, value=doi), evidence=make_evidence_ref(ev)
    )


def candidate(rec: BibRecord, prec: ProviderRecord, *, by_identifier: bool = True) -> Candidate:
    doi = prec.identifiers.doi
    if by_identifier and doi:
        query = OutboundQuery(
            provider=prec.provider,
            mode=RetrievalMode.IDENTIFIER_LOOKUP,
            identifier=Identifier(type=IdentifierType.DOI, value=doi),
        )
        retrieval = RetrievalMode.IDENTIFIER_LOOKUP
    else:
        query = OutboundQuery(
            provider=prec.provider, mode=RetrievalMode.SEARCH, title="x", title_confidence=Confidence.EXACT
        )
        retrieval = RetrievalMode.SEARCH
    return Candidate(
        candidate_id=f"{prec.provider}:{prec.provider_record_id}",
        record_id=rec.record_id,
        retrieval=retrieval,
        query=query,
        provider_record=prec,
        rank=0,
        work_cluster_id=f"doi:{doi}" if doi else f"cand:{prec.provider}:{prec.provider_record_id}",
    )


def match_result(
    rec: BibRecord, cand: Candidate, decision: MatchDecision = MatchDecision.MATCH
) -> MatchResult:
    return MatchResult(
        record_id=rec.record_id,
        candidate_id=cand.candidate_id,
        work_cluster_id=cand.work_cluster_id,
        comparisons=(),
        constraints=(),
        total_weight=15000,
        upper_threshold=12000,
        lower_threshold=4000,
        decision=decision,
        trace=(),
    )


def coverage(provider: str, outcome: Outcome, reason: UnavailableReason | None = None) -> ProviderCoverage:
    return ProviderCoverage(
        provider=provider,
        role=ROLES[provider],
        relevant_to_work_kind=True,
        outcome=outcome,
        unavailable_reason=reason,
        requests=1,
    )


@dataclass(frozen=True)
class Scenario:
    """One verified entry: its record, candidates and verification result."""

    record: BibRecord
    candidates: tuple[Candidate, ...]
    verification: VerificationResult | None


def scenario(
    entry: str | BibRecord,
    best: ProviderRecord | None,
    *,
    others: Sequence[ProviderRecord] = (),
    unavailable: Mapping[str, UnavailableReason] | None = None,
    verdict: Verdict = Verdict.METADATA_MISMATCH,
    decision: MatchDecision = MatchDecision.MATCH,
    work_kind: WorkKind = WorkKind.JOURNAL_ARTICLE,
    retraction: RetractionReport | None = None,
) -> Scenario:
    """``best`` is the best candidate (decision ``decision``), ``others`` further FOUND
    candidates, ``unavailable`` providers that did not answer (reason per provider)."""
    rec = bib_record(entry) if isinstance(entry, str) else entry
    cands = [candidate(rec, p) for p in ([best] if best is not None else []) + list(others)]
    rows: dict[str, ProviderCoverage] = {
        c.provider_record.provider: coverage(c.provider_record.provider, Outcome.FOUND) for c in cands
    }
    for provider, reason in (unavailable or {}).items():
        rows[provider] = coverage(provider, Outcome.UNAVAILABLE, reason)
    data: dict[str, Any] = {
        "record_id": rec.record_id,
        "verdict": verdict,
        "policy_version": "1",
        "work_kind": work_kind,
        "coverage": tuple(rows[p] for p in sorted(rows)),
    }
    if best is not None:
        data["best_match"] = match_result(rec, cands[0], decision)
    if retraction is not None:
        data["retraction"] = retraction
    return Scenario(rec, tuple(cands), VerificationResult(**data))


def subject(
    s: Scenario,
    *,
    evidence: Mapping[str, ProviderFacts] | None = None,
    related: Sequence[RelatedLink] = (),
    records_by_id: Mapping[str, BibRecord] | None = None,
) -> EntrySubject:
    view = evidence_view(s.verification, s.candidates)
    return EntrySubject(
        record_id=s.record.record_id,
        facts=entry_facts(
            s.record,
            verification=s.verification,
            candidates=s.candidates,
            related=related,
            records_by_id=records_by_id,
        ),
        evidence=dict(evidence) if evidence is not None else dict(view.facts),
        location=s.record.location,
        evidence_refs=view.refs,
        best_provider=view.best_provider,
        verification_refs=view.verification_refs,
    )


def run(entries: Sequence[EntrySubject], *, context: CtxFacts | None = None) -> EngineResult:
    doc = DocumentFacts(record_count=len(entries), citation_count=0)
    inp = EngineInput(ctx=context or ctx(), document=doc, entries=tuple(entries))
    return run_rules(rule_set().rules, registry(), inp, as_of_date=AS_OF)


def run_scenario(s: Scenario, **kw: Any) -> EngineResult:
    context = kw.pop("context", None)
    return run([subject(s, **kw)], context=context)


def issues(result: EngineResult, rule_id: str) -> list[Issue]:
    return [i for i in result.issues if i.rule_id == rule_id]


def counts(result: EngineResult, rule_id: str) -> dict[str, int]:
    a = next(x for x in result.applicability if x.rule_id == rule_id)
    return {
        "evaluated": a.evaluated,
        "not_applicable": a.not_applicable,
        "not_evaluable": a.not_evaluable,
        "passed": a.passed,
        "findings": a.findings,
        "unknown": a.unknown,
    }


# --------------------------------------------------------------------------- direct check calls
def facts(type_: str = "article", **kw: Any) -> EntryFacts:
    base: dict[str, Any] = {
        "key": "k",
        "logical_key": "key:k",
        "type": type_,
        "original_type": type_,
        "source_format": "bibtex_entry",
    }
    base.update(kw)
    return EntryFacts(**base)


def best_facts(**kw: Any) -> ProviderFacts:
    base: dict[str, Any] = {"outcome": Outcome.FOUND, "decision": MatchDecision.MATCH}
    base.update(kw)
    return ProviderFacts(**base)


def call(
    name: str,
    entry: EntryFacts,
    evidence: Mapping[str, ProviderFacts] | None = None,
    **params: object,
) -> CheckOutcome:
    reg = registry()
    spec = reg.get(name)
    assert spec is not None, name
    subject_in = CheckInput(scope="entry", entry=entry, evidence=dict(evidence or {}), ctx=ctx())
    return spec.fn(subject_in, reg.validate_params(name, params))


__all__ = [
    "AS_OF",
    "RelatedKind",
    "Scenario",
    "best_facts",
    "bib_record",
    "bib_records",
    "call",
    "candidate",
    "counts",
    "coverage",
    "ctx",
    "facts",
    "issues",
    "match_result",
    "notice",
    "preprint_relation",
    "record",
    "rule_set",
    "run",
    "run_scenario",
    "scenario",
    "subject",
]
