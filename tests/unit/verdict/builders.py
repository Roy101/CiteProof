"""Builders for verdict tests: a :class:`Run` collects one entry's provider calls (with consistent
evidence), its candidates, resolves them with the real resolver and applies the real policy.

Provider answers follow the formats observed in the design notes in docs/research (doi.org/ra "DOI does not
exist", Crossref 404 text/plain, DataCite JSON:API 404, arXiv ``totalResults = 0``, 429/5xx,
timeouts). TEST USE ONLY."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cache
from typing import Any

from ruamel.yaml import YAML

from citeproof.adapters.data import read_text
from citeproof.config.models import MatchingConfig, VerdictConfig
from citeproof.core.matching.comparators import identifier_key
from citeproof.core.matching.constraints import IdentifierState
from citeproof.core.matching.resolver import Resolution, resolve
from citeproof.core.verdict.policy import VerdictInputs, decide
from citeproof.core.verdict.signals import RaReading
from citeproof.model import (
    BibRecord,
    Candidate,
    Confidence,
    Evidence,
    Identifier,
    IdentifierType,
    LookupResult,
    OutboundQuery,
    Outcome,
    ProviderRecord,
    RetrievalMode,
    UnavailableReason,
    VerificationResult,
    WorkKind,
)
from citeproof.model.provider import NO_EVIDENCE_REASONS
from citeproof.model.verdict import ProviderRelevanceTable
from citeproof.providers.transport import HttpRequest
from tests.support.factories import make_evidence
from tests.unit.matching.builders import CFG, candidate, entry, provider_record, view

__all__ = [
    "CFG",
    "NOT_FOUND_RULES",
    "Run",
    "arxiv_id",
    "dblp_id",
    "doi_id",
    "entry",
    "provider_record",
    "relevance",
    "view",
]

#: The documented not-found rules (VERIFICATION_PROTOCOL.md section 6).
NOT_FOUND_RULES = {
    "doi_ra": "doi_ra.does_not_exist@1",
    "crossref": "crossref.404_text_plain@1",
    "datacite": "datacite.404_json@1",
    "openalex": "openalex.404_singleton@1",
    "arxiv": "arxiv.total_results_zero@1",
    "dblp": "dblp.404_key@1",
    "pubmed": "pubmed.esummary_uid_error@1",
    "europepmc": "europepmc.hit_count_zero@1",
    "semanticscholar": "semanticscholar.404_paper@1",
    "retraction_watch": "retraction_watch.no_row@1",
}
_STATUS = {
    UnavailableReason.RATE_LIMITED: 429,
    UnavailableReason.SERVER_ERROR: 503,
    UnavailableReason.ANTI_BOT: 202,
    UnavailableReason.BLOCKED: 403,
    UnavailableReason.AUTH_REQUIRED: 401,
    UnavailableReason.UNEXPECTED_RESPONSE: 200,
}


@cache
def relevance() -> ProviderRelevanceTable:
    """The packaged relevance table (data/verification/provider_relevance.yaml)."""
    raw = YAML(typ="safe").load(read_text("verification/provider_relevance.yaml"))
    return ProviderRelevanceTable.model_validate(raw)


def doi_id(doi: str) -> Identifier:
    return Identifier(type=IdentifierType.DOI, value=doi)


def arxiv_id(value: str) -> Identifier:
    return Identifier(type=IdentifierType.ARXIV, value=value)


def dblp_id(value: str) -> Identifier:
    return Identifier(type=IdentifierType.DBLP, value=value)


def _query(provider: str, *, ident: Identifier | None, title: str | None) -> OutboundQuery:
    if ident is not None:
        return OutboundQuery(provider=provider, mode=RetrievalMode.IDENTIFIER_LOOKUP, identifier=ident)
    return OutboundQuery(
        provider=provider,
        mode=RetrievalMode.SEARCH,
        title=title or "search",
        title_confidence=Confidence.EXACT,
    )


def _evidence(
    provider: str,
    query: OutboundQuery,
    outcome: Outcome,
    *,
    reason: UnavailableReason | None = None,
    rule: str | None = None,
    serial: int = 0,
) -> Evidence:
    tag = query.identifier.value if query.identifier is not None else f"search{serial}"
    req = HttpRequest(
        provider=provider,
        url=f"https://api.{provider}.example.org/works/{serial}",
        headers=(("accept", "application/json"),),
        params=(("q", tag),),
        queries=(query,),
    )
    if outcome is Outcome.UNAVAILABLE:
        assert reason is not None
        if reason in _STATUS:
            return make_evidence(
                _STATUS[reason], Outcome.UNAVAILABLE, request=req, unavailable_reason=reason, body=b"{}"
            )
        # transport error / offline / budget: recorded without a response
        return make_evidence(
            200,
            Outcome.UNAVAILABLE,
            request=req,
            unavailable_reason=reason,
            http_status=None,
            response_sha256=None,
            response_media_type=None,
            response_size=None,
        )
    if outcome is Outcome.NOT_FOUND:
        status = 200 if provider in ("doi_ra", "arxiv", "retraction_watch") or query.title else 404
        return make_evidence(status, Outcome.NOT_FOUND, request=req, not_found_rule=rule, body=b"{}")
    return make_evidence(200, Outcome.FOUND, request=req, body=f'{{"q":"{tag}"}}'.encode())


@dataclass
class Run:
    """One entry, its provider calls in plan order, and its candidates."""

    record: BibRecord
    kind: WorkKind
    lookups: list[LookupResult] = field(default_factory=list)
    evidence: dict[str, Evidence] = field(default_factory=dict)
    candidates: list[Candidate] = field(default_factory=list)
    ra_answers: list[RaReading] = field(default_factory=list)
    states: dict[str, IdentifierState] = field(default_factory=dict)
    _serial: int = 0

    def _call(
        self,
        provider: str,
        outcome: Outcome,
        *,
        ident: Identifier | None = None,
        title: str | None = None,
        records: tuple[ProviderRecord, ...] = (),
        reason: UnavailableReason | None = None,
        rule: str | None = None,
    ) -> LookupResult:
        self._serial += 1
        query = _query(provider, ident=ident, title=title)
        if outcome is Outcome.UNAVAILABLE and reason in NO_EVIDENCE_REASONS:
            lk = LookupResult(provider=provider, query=query, outcome=outcome, unavailable_reason=reason)
        else:
            if outcome is Outcome.NOT_FOUND and rule is None:
                rule = NOT_FOUND_RULES.get(provider, f"{provider}.no_record@1")
            ev = _evidence(provider, query, outcome, reason=reason, rule=rule, serial=self._serial)
            self.evidence[ev.evidence_id] = ev
            lk = LookupResult(
                provider=provider,
                query=query,
                outcome=outcome,
                unavailable_reason=reason,
                records=records,
                evidence_ids=(ev.evidence_id,),
            )
        self.lookups.append(lk)
        mode = RetrievalMode.IDENTIFIER_LOOKUP if ident is not None else RetrievalMode.SEARCH
        for rank, rec in enumerate(records):
            self.candidates.append(
                candidate(self.record, rec, retrieval=mode, lookup=ident, rank=rank)
                if ident is not None
                else candidate(self.record, rec, rank=rank)
            )
        return lk

    def ra(
        self,
        doi: str,
        outcome: Outcome,
        *,
        agency: str = "Crossref",
        reason: UnavailableReason | None = UnavailableReason.SERVER_ERROR,
    ) -> Run:
        """doi.org/ra's answer for one reading, recorded like ``DoiRaResolver.resolve``: one
        batch evidence (``doi_ra.does_not_exist@1`` for "DOI does not exist")."""
        self._serial += 1
        query = _query("doi_ra", ident=doi_id(doi), title=None)
        why = reason if outcome is Outcome.UNAVAILABLE else None
        eid: str | None = None
        if why is None or why.sends_request:
            rule = NOT_FOUND_RULES["doi_ra"] if outcome is Outcome.NOT_FOUND else None
            ev = _evidence("doi_ra", query, outcome, reason=why, rule=rule, serial=self._serial)
            self.evidence[ev.evidence_id] = ev
            eid = ev.evidence_id
        self.ra_answers.append(
            RaReading(
                doi=doi,
                outcome=outcome,
                agency=agency if outcome is Outcome.FOUND else None,
                unavailable_reason=why,
                evidence_id=eid,
            )
        )
        return self

    def lookup(
        self,
        provider: str,
        ident: Identifier,
        outcome: Outcome,
        *records: ProviderRecord,
        reason: UnavailableReason | None = UnavailableReason.SERVER_ERROR,
        rule: str | None = None,
    ) -> Run:
        self._call(
            provider,
            outcome,
            ident=ident,
            records=records,
            reason=reason if outcome is Outcome.UNAVAILABLE else None,
            rule=rule,
        )
        return self

    def search(
        self,
        provider: str,
        outcome: Outcome,
        *records: ProviderRecord,
        reason: UnavailableReason | None = UnavailableReason.SERVER_ERROR,
    ) -> Run:
        self._call(
            provider,
            outcome,
            title="search title",
            records=records,
            reason=reason if outcome is Outcome.UNAVAILABLE else None,
        )
        return self

    def identifier_states(self) -> dict[str, IdentifierState]:
        """What the retrieve stage passes the resolver: ``absent`` for readings doi.org/ra
        reports as not existing (plus any explicit ``states``)."""
        out = {
            identifier_key(IdentifierType.DOI, a.doi): IdentifierState.ABSENT
            for a in self.ra_answers
            if a.outcome is Outcome.NOT_FOUND
        }
        out.update(self.states)
        return out

    def resolution(self, matching: MatchingConfig = CFG) -> Resolution:
        return resolve(
            view(self.record, self.kind),
            self.record.record_id,
            self.candidates,
            matching,
            identifier_states=self.identifier_states(),
        )

    def inputs(self, matching: MatchingConfig = CFG, **overrides: Any) -> VerdictInputs:
        fields: dict[str, Any] = {
            "record": self.record,
            "work_kind": self.kind,
            "resolution": self.resolution(matching),
            "candidates": tuple(self.candidates),
            "lookups": tuple(self.lookups),
            "ra": tuple(self.ra_answers),
            "evidence": dict(self.evidence),
            "as_of_year": 2026,
        }
        fields.update(overrides)
        return VerdictInputs(**fields)

    def decide(
        self,
        *,
        matching: MatchingConfig = CFG,
        verdict: VerdictConfig | None = None,
        **overrides: Any,
    ) -> VerificationResult:
        return decide(
            self.inputs(matching, **overrides),
            matching=matching,
            verdict=verdict or VerdictConfig(),
            relevance=relevance(),
        )
