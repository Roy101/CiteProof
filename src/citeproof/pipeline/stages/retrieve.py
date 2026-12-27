"""Stage 'retrieve': Plan OutboundQuerys (core.matching.queries, privacy policy), call providers
through the transport stack, collect candidates, coverage and evidence. Identifiers sorted and
chunked deterministically; providers run sequentially in 1.0.

The plan follows VERIFICATION_PROTOCOL.md section 9, records in ``record_sort_key`` order and
requests in plan order within a record (section 0.2 rule 1), so a per-run request budget is
exhausted at the same point on every run:

1. **doi.org/ra** for every DOI reading of the run at once (de-duplicated, sorted, batched by
   the resolver in ``max_batch`` chunks). Readings the privacy policy refuses, or every reading
   when ``doi_ra`` is disabled, get an UNAVAILABLE reading and are never sent.
2. **Identifier phase** per entry (:func:`~citeproof.core.matching.queries.
   plan_identifier_phase`): registry and OpenAlex lookups of each registered reading, the arXiv
   DataCite lookup and, after a DataCite NOT_FOUND, the arXiv lookup; DBLP keys, PMIDs,
   PMCIDs, OpenAlex ids and Semantic Scholar ids at their registries, and Europe PMC for a
   biomedical work.
3. **Search phase** when no identifier produced a validated identifier match
   (:func:`~citeproof.core.matching.resolver.search_phase_needed`), one provider at a time in
   the work kind's order, stopping early only under section 9.4
   (:func:`~citeproof.core.matching.resolver.may_stop_search`). A match whose work only an
   aggregator holds, merged from a preprint and its published version
   (:func:`~citeproof.core.verdict.policy.merged_versions_unconfirmed`), does not stop it: the
   remaining registries of record are asked, the other providers skipped.
4. At most one **relation lookup** (section 9.3) for a DOI the adopted record carries that only
   OpenAlex or DBLP reported: doi.org/ra (an answer the run already has is reused), then the
   agency's registry and OpenAlex, each through ``Provider.lookup_related`` so the candidates
   carry ``retrieval = relation``.
5. **Retraction lookups** in the enabled local datasets (Retraction Watch) for the DOIs and
   PMIDs of the best candidate's work cluster, when the best candidate is a MATCH or a
   POSSIBLE retrieved by the entry's own identifier (section 15.1).

A planned request that is refused before sending (``privacy_blocked``, ``disabled``) becomes an
UNAVAILABLE :class:`~citeproof.model.provider.LookupResult` without evidence, so coverage
reports it. A search without any title to send has no query and therefore no lookup row.

Every provider record of a FOUND call becomes a :class:`~citeproof.model.matching.Candidate`
``<provider>:<provider_record_id>`` (first call wins within an entry), with work clusters
assigned by :func:`~citeproof.core.matching.resolver.assign_work_clusters`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from citeproof.config.models import MatchingConfig
from citeproof.core.matching.comparators import WorkView, entry_view, identifier_key
from citeproof.core.matching.constraints import IdentifierState
from citeproof.core.matching.queries import (
    RECORD_REGISTRIES,
    Phase,
    PlannedRequest,
    RaAnswer,
    plan_arxiv_followup,
    plan_doi_routes,
    plan_identifier_phase,
    plan_ra_batches,
    plan_relation_lookup,
    plan_search,
    run_doi_readings,
)
from citeproof.core.matching.resolver import (
    Resolution,
    assign_work_clusters,
    may_stop_search,
    resolve,
    search_phase_needed,
)
from citeproof.core.normalize.venues import VenueIndex
from citeproof.core.verdict.policy import merged_versions_unconfirmed
from citeproof.core.verdict.retraction import subject_keys
from citeproof.core.verdict.signals import RaReading
from citeproof.model.document import Document
from citeproof.model.enums import (
    IdentifierType,
    MatchDecision,
    Outcome,
    ReadTier,
    RetrievalMode,
    UnavailableReason,
    WorkKind,
)
from citeproof.model.evidence import Evidence
from citeproof.model.identifiers import Identifier
from citeproof.model.matching import Candidate
from citeproof.model.provider import LookupResult
from citeproof.model.record import BibRecord
from citeproof.pipeline.context import RunContext
from citeproof.pipeline.stages.normalize import entry_work_kind
from citeproof.pipeline.wiring import ProviderSet
from citeproof.providers.base import ProviderCall, RaResult

__all__ = [
    "RecordRetrieval",
    "RetrieveIn",
    "RetrieveOut",
    "candidates_from",
    "ra_reading",
    "run",
]

_DOI_RA = "doi_ra"
#: Identifier steps whose NOT_FOUND is a documented absence at the identifier's own registry
#: (Europe PMC owns neither PMIDs nor PMCIDs, so its steps are not listed).
_OWNED_STEPS = frozenset(
    {"identifier.dblp", "identifier.pmid", "identifier.openalex", "identifier.s2", "identifier.s2_corpus"}
)


@dataclass(frozen=True, slots=True)
class RecordRetrieval:
    """Everything retrieved for one entry, in plan order.

    ``lookups`` holds every provider call for the entry (refused ones included) and the
    retraction lookups; ``ra`` is doi.org/ra's answer for each DOI reading of the entry;
    ``identifier_states`` what phase I established for identifiers without an id candidate;
    ``candidates`` the entry's candidates with work clusters assigned."""

    record_id: str
    work_kind: WorkKind
    lookups: tuple[LookupResult, ...] = ()
    ra: tuple[RaReading, ...] = ()
    candidates: tuple[Candidate, ...] = ()
    identifier_states: tuple[tuple[str, IdentifierState], ...] = ()


@dataclass(frozen=True, slots=True)
class RetrieveIn:
    document: Document
    providers: ProviderSet | None = None
    venue_index: VenueIndex | None = None
    on_evidence: Callable[[Evidence], None] | None = None
    #: Called with (records looked up so far, records in total) after each record; progress
    #: display only, never part of a result.
    on_record: Callable[[int, int], None] | None = None


@dataclass(frozen=True, slots=True)
class RetrieveOut:
    candidates: tuple[Candidate, ...]
    lookups: tuple[LookupResult, ...]
    evidence: tuple[Evidence, ...]
    records: tuple[RecordRetrieval, ...] = field(default=())


def ra_reading(result: RaResult) -> RaReading:
    """The core-side form of one doi.org/ra answer."""
    return RaReading(
        doi=result.doi,
        outcome=result.outcome,
        agency=result.agency,
        unavailable_reason=result.unavailable_reason,
        evidence_id=result.evidence_id,
    )


def candidates_from(record_id: str, lookup: LookupResult) -> tuple[Candidate, ...]:
    """One candidate per record of a FOUND call (cluster ids are assigned later)."""
    out: list[Candidate] = []
    for rank, rec in enumerate(lookup.records):
        cid = f"{rec.provider}:{rec.provider_record_id}"
        out.append(
            Candidate(
                candidate_id=cid,
                record_id=record_id,
                retrieval=lookup.query.mode,
                query=lookup.query,
                provider_record=rec,
                rank=rank,
                work_cluster_id=f"cand:{cid}",
            )
        )
    return tuple(out)


def _refused(pr: PlannedRequest) -> LookupResult:
    assert pr.query is not None and pr.blocked is not None
    detail = "; ".join(pr.violations) if pr.violations else pr.blocked.value
    return LookupResult(
        provider=pr.provider,
        query=pr.query,
        outcome=Outcome.UNAVAILABLE,
        unavailable_reason=pr.blocked,
        message=detail,
    )


class _Run:
    """Mutable state of one retrieve pass (evidence in first-seen order)."""

    def __init__(self, inp: RetrieveIn, matching: MatchingConfig) -> None:
        assert inp.providers is not None
        self.providers = inp.providers
        self.venue_index = inp.venue_index
        self.matching = matching
        self.on_evidence = inp.on_evidence
        self.evidence: dict[str, Evidence] = {}
        #: doi.org/ra answers of this run, by DOI (reused by relation lookups).
        self.agencies: dict[str, RaReading] = {}

    # -- evidence ----------------------------------------------------------------------
    def keep(self, evidence: Sequence[Evidence]) -> None:
        for ev in evidence:
            if ev.evidence_id not in self.evidence:
                self.evidence[ev.evidence_id] = ev
                if self.on_evidence is not None:
                    self.on_evidence(ev)

    # -- doi.org/ra --------------------------------------------------------------------
    def resolve_agencies(self, readings: Sequence[str]) -> dict[str, RaReading]:
        """doi.org/ra answers for ``readings`` (sorted, unique); refused readings included."""
        settings = self.providers.settings
        out: dict[str, RaReading] = {}
        sendable: list[str] = []
        max_batch = self.providers.max_batch(_DOI_RA, 20)
        for chunk in plan_ra_batches(readings, settings, max_batch):
            for pr in chunk:
                assert pr.query is not None and pr.query.identifier is not None
                doi = pr.query.identifier.value
                if pr.blocked is not None:
                    out[doi] = RaReading(doi=doi, outcome=Outcome.UNAVAILABLE, unavailable_reason=pr.blocked)
                elif self.providers.ra is None:
                    out[doi] = RaReading(
                        doi=doi, outcome=Outcome.UNAVAILABLE, unavailable_reason=UnavailableReason.DISABLED
                    )
                else:
                    sendable.append(doi)
        if sendable and self.providers.ra is not None:
            results, evidence = self.providers.ra.resolve(tuple(sendable))
            self.keep(evidence)
            for res in results:
                out[res.doi] = ra_reading(res)
        self.agencies.update(out)
        return out

    # -- calls -------------------------------------------------------------------------
    def call(self, pr: PlannedRequest) -> LookupResult | None:
        """Execute one planned request; ``None`` when there is no query to record."""
        if pr.query is None:
            return None
        if pr.blocked is not None:
            return _refused(pr)
        provider = self.providers.http.get(pr.provider)
        if provider is None:
            return _refused(
                PlannedRequest(pr.provider, pr.phase, pr.step, pr.query, UnavailableReason.DISABLED)
            )
        result: ProviderCall
        if pr.phase is Phase.SEARCH:
            result = provider.search(pr.query)
        elif pr.query.mode is RetrievalMode.RELATION:
            assert pr.query.identifier is not None
            result = provider.lookup_related(pr.query.identifier)
        else:
            assert pr.query.identifier is not None
            result = provider.lookup_by_id(pr.query.identifier)
        self.keep(result.evidence)
        return result.result

    def dataset_call(self, name: str, identifier: Identifier) -> LookupResult:
        result = self.providers.datasets[name].lookup_by_id(identifier)
        self.keep(result.evidence)
        return result.result


class _Entry:
    """Retrieval state of one entry."""

    def __init__(self, run: _Run, record: BibRecord, ra: Mapping[str, RaReading]) -> None:
        self.run = run
        self.record = record
        self.kind = entry_work_kind(record)
        self.view: WorkView = entry_view(record, self.kind)
        unread = self.view.read_tier is ReadTier.UNREADABLE  # never looked up (section 7.3)
        self.ra = () if unread else tuple(ra[d] for d in self.view.dois if d in ra)
        self.lookups: list[LookupResult] = []
        self.candidates: dict[str, Candidate] = {}
        self.states: dict[str, IdentifierState] = {}

    def add(self, lookup: LookupResult | None) -> LookupResult | None:
        if lookup is None:
            return None
        self.lookups.append(lookup)
        if lookup.outcome is Outcome.FOUND:
            for c in candidates_from(self.record.record_id, lookup):
                self.candidates.setdefault(c.candidate_id, c)
        return lookup

    def clustered(self) -> tuple[Candidate, ...]:
        cands = tuple(self.candidates[k] for k in sorted(self.candidates))
        return assign_work_clusters(cands)

    def resolution(self) -> Resolution:
        return resolve(
            self.view,
            self.record.record_id,
            self.clustered(),
            self.run.matching,
            identifier_states=self.states,
            venue_index=self.run.venue_index,
        )

    # -- phases ------------------------------------------------------------------------
    def identifier_phase(self) -> None:
        settings = self.run.providers.settings
        answers = {r.doi: RaAnswer(doi=r.doi, outcome=r.outcome, agency=r.agency) for r in self.ra}
        plan = plan_identifier_phase(self.view, answers, settings)
        for doi in plan.not_registered:
            self.states[identifier_key(IdentifierType.DOI, doi)] = IdentifierState.ABSENT
        for doi in plan.registered_without_registry:
            self.states.setdefault(identifier_key(IdentifierType.DOI, doi), IdentifierState.UNVALIDATED)
        for pr in plan.requests:
            lk = self.add(self.run.call(pr))
            if pr.step == "identifier.arxiv.datacite" and lk is not None:
                follow = plan_arxiv_followup(self.view, lk.outcome, settings)
                if follow is not None:
                    ax = self.add(self.run.call(follow))
                    if (
                        lk.outcome is Outcome.NOT_FOUND
                        and ax is not None
                        and ax.outcome is Outcome.NOT_FOUND
                        and self.view.arxiv is not None
                    ):
                        self.states[f"arxiv:{self.view.arxiv}"] = IdentifierState.ABSENT
            elif pr.step in _OWNED_STEPS and lk is not None:
                ident = pr.query.identifier if pr.query is not None else None
                if ident is not None and lk.outcome is Outcome.NOT_FOUND:
                    self.states[identifier_key(ident.type, ident.value)] = IdentifierState.ABSENT

    def search_phase(self, resolution: Resolution) -> Resolution:
        """Section 9.2, one search at a time, stopping early under section 9.4.

        A match that may stop the search but whose work only an aggregator holds, merged
        from a preprint and its published version (``verdict.merged_versions@1``,
        ``verdict.merged_versions_preprint@1``), does not stop it: the verdict would not
        certify that match, so the remaining registries of record in the plan
        (:data:`~citeproof.core.matching.queries.RECORD_REGISTRIES`) are still asked whether
        they hold the cited version. Other providers (aggregators, plugins) are skipped while
        that holds, since their records cannot confirm the version. Once a provider adds
        candidates and the stop conditions no longer hold, the search goes on as an ordinary
        search, every remaining provider included."""
        if not search_phase_needed(resolution):
            return resolution
        confirming = False
        for pr in plan_search(self.view, self.run.providers.settings):
            if confirming and pr.provider not in RECORD_REGISTRIES:
                continue
            before = len(self.candidates)
            lk = self.add(self.run.call(pr))
            if lk is None or len(self.candidates) == before:
                continue
            resolution = self.resolution()
            confirming = False
            if may_stop_search(resolution):
                best = resolution.best
                if (
                    best is None
                    or merged_versions_unconfirmed(self.view, best, resolution, self.candidates) is None
                ):
                    break
                confirming = True
        return resolution

    def relation_phase(self, resolution: Resolution) -> Resolution:
        best = resolution.best
        if best is None or best.result.decision not in (MatchDecision.MATCH, MatchDecision.POSSIBLE):
            return resolution
        cluster = best.result.work_cluster_id
        members = [
            self.candidates[a.result.candidate_id]
            for a in resolution.assessments
            if a.result.work_cluster_id == cluster and a.result.candidate_id in self.candidates
        ]
        doi = self.candidates[best.result.candidate_id].provider_record.identifiers.doi
        if doi is None:
            return resolution
        seen_by = sorted(
            {m.provider_record.provider for m in members if m.provider_record.identifiers.doi == doi}
        )
        pr = plan_relation_lookup(self.view, doi, seen_by, self.run.providers.settings)
        if pr is None:
            return resolution
        if not pr.sendable:
            self.add(self.run.call(pr))
            return resolution
        reading = self.run.agencies.get(doi) or self.run.resolve_agencies((doi,)).get(doi)
        if reading is None or reading.outcome is not Outcome.FOUND:
            return resolution
        before = len(self.candidates)
        answer = RaAnswer(doi=doi, outcome=reading.outcome, agency=reading.agency)
        for route in plan_doi_routes(answer, self.run.providers.settings, mode=RetrievalMode.RELATION):
            self.add(self.run.call(route))
        return self.resolution() if len(self.candidates) != before else resolution

    def retraction_phase(self, resolution: Resolution) -> None:
        datasets = self.run.providers.datasets
        best = resolution.best
        if not datasets or best is None:
            return
        by_id = best.id_candidate and best.result.decision is MatchDecision.POSSIBLE
        if best.result.decision is not MatchDecision.MATCH and not by_id:
            return
        cluster = best.result.work_cluster_id
        members = [
            self.candidates[a.result.candidate_id].provider_record
            for a in resolution.assessments
            if a.result.work_cluster_id == cluster and a.result.candidate_id in self.candidates
        ]
        keys = subject_keys(members)
        for name in sorted(datasets):
            for key in keys:
                kind, _, value = key.partition(":")
                ident = Identifier(type=IdentifierType(kind), value=value)
                self.lookups.append(self.run.dataset_call(name, ident))

    def retrieve(self) -> RecordRetrieval:
        self.identifier_phase()
        resolution = self.resolution()
        resolution = self.search_phase(resolution)
        resolution = self.relation_phase(resolution)
        self.retraction_phase(resolution)
        return RecordRetrieval(
            record_id=self.record.record_id,
            work_kind=self.kind,
            lookups=tuple(self.lookups),
            ra=self.ra,
            candidates=self.clustered(),
            identifier_states=tuple(sorted(self.states.items())),
        )


def run(ctx: RunContext, inp: RetrieveIn) -> RetrieveOut:
    """Contract: pure given ``ctx`` (I/O objects are passed in by the orchestrator)."""
    if inp.providers is None:
        records = tuple(
            RecordRetrieval(record_id=r.record_id, work_kind=entry_work_kind(r)) for r in inp.document.records
        )
        return RetrieveOut(candidates=(), lookups=(), evidence=(), records=records)
    state = _Run(inp, ctx.config.matching)
    ordered = sorted(inp.document.records, key=lambda r: (r.artifact_id, r.ordinal))
    views = [entry_view(r, entry_work_kind(r)) for r in ordered]
    agencies = state.resolve_agencies(run_doi_readings(views))
    per_record: list[RecordRetrieval] = []
    total = len(ordered)
    for done, record in enumerate(ordered, start=1):
        per_record.append(_Entry(state, record, agencies).retrieve())
        if inp.on_record is not None:
            inp.on_record(done, total)
    candidates = tuple(c for r in per_record for c in r.candidates)
    lookups = tuple(lk for r in per_record for lk in r.lookups)
    evidence = tuple(state.evidence[k] for k in sorted(state.evidence))
    return RetrieveOut(candidates=candidates, lookups=lookups, evidence=evidence, records=tuple(per_record))
