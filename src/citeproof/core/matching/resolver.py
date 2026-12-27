"""Resolve a BibRecord against its candidates (VERIFICATION_PROTOCOL.md sections 1.3, 10-12).

Steps, all pure and deterministic (candidate order never matters):

1. **Views.** The entry view and one :class:`~citeproof.core.matching.comparators.WorkView` per
   candidate.
2. **Work clusters** (section 1.3, :func:`cluster_ids`): candidates that share a normalized DOI,
   arXiv base id (a ``10.48550/arxiv.<id>`` DOI is the arXiv id), PMID or DBLP key form one
   cluster, transitively over these identifiers only. The id is the smallest member key
   (``arxiv:``/``dblp:``/``doi:``/``pmid:``); a candidate without any such identifier is
   ``cand:<candidate_id>``.
3. **Version relations** (:func:`clusters_version_related`), pairwise and not transitive:
   registry relation evidence between identifiers of the two clusters, the deterministic
   preprint predicate (exactly one side a preprint, title ``exact``/``near``, authors
   ``all_family``, the preprint's earliest year not later than the published latest year), or
   ``resolve.merged_work_version@1`` (:func:`merged_work_predicate`: an aggregator work that
   merged a preprint with its published version, and a registry's published record of it).
4. **Candidate decisions** (``resolve.decision@1``, section 11.2), id candidates first, so the
   entry's identifier states feed ``identifier.conflict@1`` of search candidates:

   1. ``total_weight < lower`` -> ``non_match``
   2. a *break* constraint is ``false`` -> ``non_match``
   3. an id candidate that resolves to another work -> ``non_match``
   4. a constraint is ``unknown`` -> ``abstain``
   5. ``total_weight >= upper`` and no *cap* constraint ``false`` -> ``match``
   6. otherwise ``possible``

5. **Selection** (``resolve.best@1``, section 12.1) with the version adjustment, and
   **ambiguity** (``resolve.ambiguity@1``, section 12.3): MATCHes of different, not
   version-related clusters within ``ambiguity_margin``.

:func:`search_phase_needed` (section 9.2) and :func:`may_stop_search` (section 9.4) let the
retrieve stage drive the plan.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Final

from citeproof.config.models import MatchingConfig
from citeproof.core.matching.comparators import (
    WorkView,
    compare_all,
    compare_authors,
    compare_title,
    compare_venue,
    entry_view,
    identifier_key,
    record_view,
    swapped_name_view,
    year_gap,
)
from citeproof.core.matching.constraints import (
    Effect,
    EvaluatedConstraint,
    IdentifierState,
    evaluate_constraints,
    resolves_to_other_work,
    version_class,
)
from citeproof.core.matching.queries import AGGREGATOR_PROVIDERS, RECORD_REGISTRIES
from citeproof.core.matching.scoring import (
    SUM_RULE,
    VERSION_SPECIFIC_SUPPORT,
    SbmvResult,
    sbmv,
    total_weight,
)
from citeproof.core.normalize.identifiers import arxiv_from_doi
from citeproof.core.normalize.venues import VenueIndex
from citeproof.model.enums import MatchDecision, RecordSourceFormat, RetrievalMode, TriState, WorkKind
from citeproof.model.matching import Candidate, ConstraintOutcome, MatchResult, TraceStep
from citeproof.model.provider import ProviderRecord
from citeproof.model.record import BibRecord

__all__ = [
    "AGGREGATOR_DOI_VERSION_RULE",
    "AGREEMENT_RULE",
    "AMBIGUITY_RULE",
    "BEST_RULE",
    "CLUSTER_RULE",
    "DECISION_RULE",
    "EARLY_STOP_RULE",
    "MERGED_WORK_FLAG",
    "MERGED_WORK_RULE",
    "VERSION_RELATION_TYPES",
    "VERSION_TIE_RULE",
    "CandidateAssessment",
    "Resolution",
    "assign_work_clusters",
    "candidate_sort_key",
    "cluster_ids",
    "clusters_version_related",
    "is_id_candidate",
    "is_merged_work",
    "may_stop_search",
    "merged_work_predicate",
    "preprint_predicate",
    "resolve",
    "resolve_record",
    "search_phase_needed",
    "version_tie",
]

DECISION_RULE: Final = "resolve.decision@1"
BEST_RULE: Final = "resolve.best@1"
AMBIGUITY_RULE: Final = "resolve.ambiguity@1"
CLUSTER_RULE: Final = "resolve.work_cluster@1"
VERSION_RULE: Final = "resolve.version_relation@1"
EARLY_STOP_RULE: Final = "plan.early_stop@1"
AGREEMENT_RULE: Final = "id.agreement@1"
VERSION_TIE_RULE: Final = "resolve.version_tie@3"
MERGED_WORK_RULE: Final = "resolve.merged_work_version@1"
#: OpenAlex flag (provider mapping): the work held a preprint DOI and a published version, so
#: its record merges both and keeps neither one's identifier as its own.
MERGED_WORK_FLAG: Final = "openalex.preprint_doi_moved"
#: ``resolve.merged_work_version@1``: the largest year gap between a merged aggregator work and
#: a registry's published record of it (the preprint year may lead the proceedings year).
_MERGED_WORK_YEAR_GAP: Final = 1
#: ``resolve.merged_work_version@1``: the kinds of a registry record that can be the merged
#: work's published half.
_MERGED_WORK_PUBLISHED_KINDS: Final = frozenset({WorkKind.PROCEEDINGS_ARTICLE, WorkKind.JOURNAL_ARTICLE})

#: Registry relation types (``Relation.type``, verbatim) that make two works versions of each
#: other (section 1.3). Crossref ``is-preprint-of`` counts only when the subject is a preprint.
VERSION_RELATION_TYPES: Final = frozenset(
    {
        # Crossref
        "is-preprint-of",
        "has-preprint",
        "is-version-of",
        "has-version",
        "is-identical-to",
        # DataCite (relatedIdentifierType = DOI)
        "IsPreprintOf",
        "HasPreprint",
        "IsVersionOf",
        "HasVersion",
        "IsPreviousVersionOf",
        "IsNewVersionOf",
        "IsIdenticalTo",
        # arXiv <arxiv:doi>, or a DOI in <arxiv:journal_ref>
        "arxiv:doi",
        "arxiv:journal_ref",
        # OpenAlex: the identifiers of the work's locations (one work holds both versions)
        "location",
    }
)
_PREPRINT_SUBJECT_ONLY: Final = frozenset({"is-preprint-of"})


def candidate_sort_key(m: MatchResult) -> tuple[int, str]:
    """The total order of candidates: ``(-total_weight, candidate_id)``."""
    return (-m.total_weight, m.candidate_id)


# -- clusters --------------------------------------------------------------------------------


def _record_keys(record: ProviderRecord) -> tuple[str, ...]:
    return record_view(record).cluster_keys


#: ``resolve.aggregator_identifier@1``: an aggregator identifier held by a source's own record
#: whose years are more than this many years from the aggregator record's names another version.
_AGGREGATOR_KEY_YEAR_GAP: Final = 1


def _suspect_aggregator_keys(cands: Sequence[Candidate]) -> dict[str, frozenset[str]]:
    """``resolve.aggregator_identifier@1`` (section 1.3): the identifiers of an aggregator record
    (OpenAlex, Semantic Scholar) that a non-aggregator record holds with years more than one
    year away from the aggregator record's. Semantic Scholar gives the 1986 chapter the DOI of
    its 1988 reprint, and the 2001 first edition of a book the DOI of the 2009 second edition:
    such an identifier does not join the aggregator record to that other version's cluster."""
    views = {c.candidate_id: record_view(c.provider_record) for c in cands}
    holders: dict[str, list[WorkView]] = {}
    for c in cands:
        if c.provider_record.provider in AGGREGATOR_PROVIDERS:
            continue
        for k in views[c.candidate_id].cluster_keys:
            holders.setdefault(k, []).append(views[c.candidate_id])
    out: dict[str, frozenset[str]] = {}
    for c in cands:
        if c.provider_record.provider not in AGGREGATOR_PROVIDERS:
            continue
        mine = views[c.candidate_id]
        suspect = frozenset(
            k
            for k in mine.cluster_keys
            if any(
                (gap := year_gap(mine, other)) is not None and gap > _AGGREGATOR_KEY_YEAR_GAP
                for other in holders.get(k, ())
            )
        )
        if suspect:
            out[c.candidate_id] = suspect
    return out


def cluster_ids(candidates: Iterable[Candidate]) -> dict[str, str]:
    """candidate_id -> work cluster id (section 1.3), independent of candidate order."""
    cands = sorted({c.candidate_id: c for c in candidates}.values(), key=lambda c: c.candidate_id)
    suspect = _suspect_aggregator_keys(cands)
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            lo, hi = sorted((ra, rb))
            parent[hi] = lo

    keys_of: dict[str, tuple[str, ...]] = {}
    for c in cands:
        dropped = suspect.get(c.candidate_id, frozenset())
        keys = tuple(k for k in _record_keys(c.provider_record) if k not in dropped)
        keys_of[c.candidate_id] = keys
        for k in keys:
            parent.setdefault(k, k)
        for k in keys[1:]:
            union(keys[0], k)
    # the root of a component is its smallest key (unions keep the smaller root)
    out: dict[str, str] = {}
    for c in cands:
        keys = keys_of[c.candidate_id]
        out[c.candidate_id] = find(keys[0]) if keys else f"cand:{c.candidate_id}"
    return out


def _cluster_year_fill(views: Mapping[str, WorkView], clusters: Mapping[str, str]) -> dict[str, WorkView]:
    """``resolve.cluster_year@1``: a record without any year takes the year set of the records of
    its work cluster that share an identifier with it directly (the same DOI, arXiv id, PMID or
    DBLP key: the same work, section 1.3). Without it, a deposit that lacks a date (a Crossref
    chapter of a later edition) is compared as if its year agreed with any cited year, and an
    edition of 2016 is confirmed for a reference to the 2007 edition. Records that have a year
    are unchanged, and nothing is filled when no sibling has a year."""
    out = dict(views)
    for cid in sorted(views):
        view = views[cid]
        if view.years:
            continue
        own = set(view.cluster_keys)
        if not own:
            continue
        years: set[int] = set()
        for other in sorted(views):
            if other == cid or clusters.get(other) != clusters.get(cid):
                continue
            sibling = views[other]
            if own & set(sibling.cluster_keys):
                years.update(sibling.years)
        if years:
            out[cid] = replace(view, years=tuple(sorted(years)))
    return out


def assign_work_clusters(candidates: Sequence[Candidate]) -> tuple[Candidate, ...]:
    """The candidates (same order) with ``work_cluster_id`` set by :func:`cluster_ids`."""
    ids = cluster_ids(candidates)
    return tuple(
        c
        if c.work_cluster_id == ids[c.candidate_id]
        else c.model_copy(update={"work_cluster_id": ids[c.candidate_id]})
        for c in candidates
    )


def _relation_keys(record: ProviderRecord) -> tuple[str, ...]:
    """Identifier keys this record declares as other versions of itself."""
    out: set[str] = set()
    for rel in record.relations:
        if rel.type not in VERSION_RELATION_TYPES:
            continue
        if rel.type in _PREPRINT_SUBJECT_ONLY and record.work_kind is not WorkKind.PREPRINT:
            continue
        if rel.type == "location" and record.provider != "openalex":
            continue
        out.add(identifier_key(rel.target.type, rel.target.value))
    return tuple(sorted(out))


def preprint_predicate(a: WorkView, b: WorkView, cfg: MatchingConfig) -> bool:
    """The deterministic preprint predicate (section 1.3 (2), docs/research/11 section 2.5)."""
    ca, cb = version_class(a.work_kind), version_class(b.work_kind)
    if (ca == "preprint") == (cb == "preprint"):
        return False
    pre, pub = (a, b) if ca == "preprint" else (b, a)
    level, *_ = compare_title(pre, pub, cfg)
    if level not in ("exact", "near"):
        return False
    if compare_authors(pre, pub)[0] != "all_family":
        return False
    if not pre.years or not pub.years:
        return False
    return min(pre.years) <= max(pub.years)


def merged_work_predicate(
    merged: Candidate,
    merged_view: WorkView,
    other: Candidate,
    other_view: WorkView,
    cfg: MatchingConfig,
    index: VenueIndex | None = None,
) -> bool:
    """``resolve.merged_work_version@1`` (section 1.3 (3)): ``merged`` is an aggregator record
    flagged ``openalex.preprint_doi_moved`` (one work holding a preprint and its published
    version, with neither one's identifier as its own), and ``other`` is a registry of record's
    (:data:`~citeproof.core.matching.queries.RECORD_REGISTRIES`) journal or proceedings article
    with an ``exact`` title, every author's family name in order (``all_family``), years at
    most one apart and a venue that does not differ (``venue.equivalence@1`` not ``diff``).
    ``other`` is then the published half of the merged work, not a competing work.

    ``near`` titles are not enough: they hold for sibling papers by the same authors
    (``Fast ...`` and ``Faster ...``, ``Part I`` and ``Part II``). A dataset, software deposit,
    book or report with the same title is another work, and so is a journal extension or a
    paper at another conference (a differing venue).

    The merged record has no cluster key, and a registry's proceedings record often names no
    arXiv id, so neither registry relations nor the preprint predicate (the merged record's
    kind is unknown, not ``preprint``) can relate the two. A preprint-class record (a DBLP
    CoRR or an arXiv record) never qualifies: it is related to the merged work only through
    the preprint predicate, and a preprint never certifies a published citation."""
    if not is_merged_work(merged):
        return False
    if other.provider_record.provider not in RECORD_REGISTRIES:
        return False
    if other_view.work_kind not in _MERGED_WORK_PUBLISHED_KINDS:
        return False
    level, *_ = compare_title(merged_view, other_view, cfg)
    if level != "exact":
        return False
    if compare_authors(merged_view, other_view)[0] != "all_family":
        return False
    gap = year_gap(merged_view, other_view)
    if gap is None or gap > _MERGED_WORK_YEAR_GAP:
        return False
    return compare_venue(merged_view, other_view, index)[0] != "diff"


def is_merged_work(candidate: Candidate) -> bool:
    """An aggregator record flagged ``openalex.preprint_doi_moved``: one work holding a
    preprint and its published version (``resolve.merged_work_version@1``)."""
    rec = candidate.provider_record
    return rec.provider in AGGREGATOR_PROVIDERS and MERGED_WORK_FLAG in rec.flags


@dataclass(frozen=True, slots=True)
class _Member:
    candidate: Candidate
    view: WorkView
    keys: tuple[str, ...]
    relation_keys: tuple[str, ...]
    lookup_keys: tuple[str, ...] = ()


def clusters_version_related(
    members_a: Sequence[_Member],
    members_b: Sequence[_Member],
    cfg: MatchingConfig,
    index: VenueIndex | None = None,
) -> bool:
    """Section 1.3: relation evidence links an identifier of one cluster to the other, or the
    preprint predicate or the merged-work predicate (``resolve.merged_work_version@1``) holds
    for some pair of members."""
    keys_a = {k for m in members_a for k in m.keys}
    keys_b = {k for m in members_b for k in m.keys}
    if any(k in keys_b for m in members_a for k in m.relation_keys):
        return True
    if any(k in keys_a for m in members_b for k in m.relation_keys):
        return True
    if any(preprint_predicate(x.view, y.view, cfg) for x in members_a for y in members_b):
        return True
    return any(
        merged_work_predicate(x.candidate, x.view, y.candidate, y.view, cfg, index)
        or merged_work_predicate(y.candidate, y.view, x.candidate, x.view, cfg, index)
        for x in members_a
        for y in members_b
    )


# -- assessment ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CandidateAssessment:
    """Everything decided about one candidate (the MatchResult plus internals other stages use)."""

    result: MatchResult
    id_candidate: bool
    sbmv: SbmvResult | None
    constraints: tuple[EvaluatedConstraint, ...]
    resolves_elsewhere: bool
    identifier_same: bool
    work_kind: WorkKind

    @property
    def version_specific_support(self) -> bool:
        """SBMV support has a version-specific feature or an identifier (section 9.4 (2))."""
        if self.id_candidate or self.identifier_same:
            return True
        return self.sbmv is not None and any(f in VERSION_SPECIFIC_SUPPORT for f in self.sbmv.supported)


def is_id_candidate(entry: WorkView, candidate: Candidate) -> bool:
    """Retrieved by an identifier already in the entry ("id" effects of section 11.1): an
    ``identifier_lookup`` of any identifier the entry carries (DOI reading, arXiv id, PMID,
    DBLP key, PMCID, OpenAlex id, S2 paper id or CorpusId). Relation follow-ups
    (``retrieval = relation``) and search candidates never are."""
    q = candidate.query.identifier
    if candidate.retrieval is not RetrievalMode.IDENTIFIER_LOOKUP or q is None:
        return False
    return identifier_key(q.type, q.value) in entry.lookup_keys


def _decide(
    total: int,
    constraints: Sequence[EvaluatedConstraint],
    elsewhere: bool,
    cfg: MatchingConfig,
) -> tuple[MatchDecision, str]:
    if total < cfg.lower:
        return MatchDecision.NON_MATCH, f"1: total_weight {total} < lower {cfg.lower}"
    broken = [c.constraint_id for c in constraints if c.effect is Effect.BREAK and c.result is TriState.FALSE]
    if broken:
        return MatchDecision.NON_MATCH, "2: break constraint false: " + ",".join(broken)
    if elsewhere:
        return MatchDecision.NON_MATCH, "3: id.resolves_to_other_work"
    unknown = [c.constraint_id for c in constraints if c.result is TriState.UNKNOWN]
    if unknown:
        return MatchDecision.ABSTAIN, "4: constraint unknown: " + ",".join(unknown)
    capped = [c.constraint_id for c in constraints if c.effect is Effect.CAP and c.result is TriState.FALSE]
    if total >= cfg.upper and not capped:
        return MatchDecision.MATCH, f"5: total_weight {total} >= upper {cfg.upper}"
    if capped:
        return MatchDecision.POSSIBLE, "6: capped by " + ",".join(capped)
    return MatchDecision.POSSIBLE, f"6: lower {cfg.lower} <= total_weight {total} < upper {cfg.upper}"


def _assess(
    record_id: str,
    entry: WorkView,
    member: _Member,
    cluster_id: str,
    cfg: MatchingConfig,
    *,
    id_candidate: bool,
    states: Mapping[str, IdentifierState],
    version_related: bool,
    index: VenueIndex | None,
) -> CandidateAssessment:
    cand = member.candidate
    view = member.view
    comparisons = compare_all(entry, view, cfg, index=index)
    by_field = {c.field: c for c in comparisons}
    total = total_weight(comparisons)
    sb = None if id_candidate else sbmv(entry, view, by_field["title"].score, by_field["venue"].level, cfg)
    constraints, skipped = evaluate_constraints(
        entry,
        view,
        comparisons,
        cfg,
        id_candidate=id_candidate,
        sbmv_result=sb,
        identifier_states=states,
        version_related=version_related,
    )
    elsewhere = id_candidate and resolves_to_other_work(entry, view, cfg)
    decision, why = _decide(total, constraints, elsewhere, cfg)

    trace: list[TraceStep] = [
        TraceStep(
            step="retrieval",
            rule=CLUSTER_RULE,
            result="id" if id_candidate else cand.retrieval.value,
            detail=f"cluster={cluster_id}",
        )
    ]
    trace.extend(
        TraceStep(step="comparison", rule=c.comparator, result=c.level, detail=f"weight={c.weight}")
        for c in comparisons
    )
    trace.append(TraceStep(step="score", rule=SUM_RULE, result=str(total)))
    if sb is not None:
        trace.append(
            TraceStep(
                step="sbmv", rule="sbmv.support@1", result="pass" if sb.passed else "fail", detail=sb.detail()
            )
        )
    for ec in constraints:
        trace.append(
            TraceStep(
                step="constraint",
                rule=ec.constraint_id,
                result=ec.result.value,
                detail=f"effect={ec.effect.value}; {ec.outcome.detail}",
            )
        )
    trace.extend(TraceStep(step="constraint", rule=cid, result="skipped") for cid in skipped)
    if id_candidate:
        trace.append(
            TraceStep(
                step="identifier.validation",
                rule="id.resolves_to_other_work",
                result="true" if elsewhere else "false",
            )
        )
    trace.append(TraceStep(step="decision", rule=DECISION_RULE, result=decision.value, detail=why))

    result = MatchResult(
        record_id=record_id,
        candidate_id=cand.candidate_id,
        work_cluster_id=cluster_id,
        comparisons=comparisons,
        constraints=tuple(ec.outcome for ec in constraints),
        total_weight=total,
        upper_threshold=cfg.upper,
        lower_threshold=cfg.lower,
        decision=decision,
        trace=tuple(trace),
    )
    return CandidateAssessment(
        result=result,
        id_candidate=id_candidate,
        sbmv=sb,
        constraints=constraints,
        resolves_elsewhere=elsewhere,
        identifier_same=by_field["identifier"].level == "same",
        work_kind=view.work_kind,
    )


# -- resolution ------------------------------------------------------------------------------


def _query_key(candidate: Candidate) -> str | None:
    q = candidate.query.identifier
    return None if q is None else identifier_key(q.type, q.value)


def _overrule_elsewhere(
    id_assessments: Sequence[CandidateAssessment], candidates: Mapping[str, Candidate]
) -> tuple[list[CandidateAssessment], list[TraceStep]]:
    """``id.agreement@1``: an identifier does not resolve to another work while another record
    retrieved by the same identifier is the entry's work (a MATCH or a POSSIBLE that does not
    itself resolve elsewhere). An aggregator that attached the DOI to a second work (an OpenAlex
    record of another title) is then a conflict between sources, not evidence against the
    entry: the record keeps its NON_MATCH decision (it is never adopted) but no longer counts as
    ``id.resolves_to_other_work``."""
    agreeing = {
        k
        for a in id_assessments
        if not a.resolves_elsewhere
        and a.result.decision in (MatchDecision.MATCH, MatchDecision.POSSIBLE)
        and (k := _query_key(candidates[a.result.candidate_id])) is not None
    }
    out: list[CandidateAssessment] = []
    steps: list[TraceStep] = []
    for a in id_assessments:
        key = _query_key(candidates[a.result.candidate_id])
        if a.resolves_elsewhere and key in agreeing:
            a = replace(a, resolves_elsewhere=False)
            steps.append(
                TraceStep(
                    step="identifier.validation",
                    rule=AGREEMENT_RULE,
                    result="overruled",
                    detail=f"{a.result.candidate_id}: another record of {key} is the entry's work",
                )
            )
        out.append(a)
    return out, steps


#: ``resolve.aggregator_doi_version@1``: an aggregator record (OpenAlex, Semantic Scholar) whose
#: DOI's own registry record is another version of the work.
AGGREGATOR_DOI_VERSION_RULE: Final = "resolve.aggregator_doi_version@1"
_VERSION_EVIDENCE_FIELDS: Final = ("year", "pages", "venue")


def _aggregator_doi_version(
    assessments: Sequence[CandidateAssessment], candidates: Mapping[str, Candidate]
) -> tuple[list[CandidateAssessment], list[TraceStep]]:
    """``resolve.aggregator_doi_version@1``: a search MATCH from an aggregator whose record
    carries a DOI is capped at POSSIBLE when another source's own record of that DOI (Crossref,
    DataCite, DBLP, ...) is not a MATCH and differs from the entry in a year, page or venue the
    aggregator record agrees with. The aggregator then joined the entry's work to another
    version's DOI (Semantic Scholar gives the 1986 chapter the DOI of its 1988 reprint): the DOI
    is not the entry's identity, so it is neither linked, nor proposed, nor a source of page
    claims."""
    registry: dict[str, list[CandidateAssessment]] = {}
    for a in assessments:
        rec = candidates[a.result.candidate_id].provider_record
        if rec.provider not in AGGREGATOR_PROVIDERS and rec.identifiers.doi:
            registry.setdefault(rec.identifiers.doi.casefold(), []).append(a)
    out: list[CandidateAssessment] = []
    steps: list[TraceStep] = []
    for a in assessments:
        rec = candidates[a.result.candidate_id].provider_record
        doi = rec.identifiers.doi.casefold() if rec.identifiers.doi else None
        if (
            a.id_candidate
            or a.result.decision is not MatchDecision.MATCH
            or rec.provider not in AGGREGATOR_PROVIDERS
            or doi is None
            or arxiv_from_doi(doi) is not None
        ):
            out.append(a)
            continue
        mine = {c.field: c.level for c in a.result.comparisons}
        conflict = None
        for b in registry.get(doi, ()):
            if b.result.decision is MatchDecision.MATCH:
                continue
            theirs = {c.field: c.level for c in b.result.comparisons}
            fields = [
                f for f in _VERSION_EVIDENCE_FIELDS if theirs.get(f) == "diff" and mine.get(f) != "diff"
            ]
            if fields:
                conflict = f"{b.result.candidate_id} differs in {','.join(fields)}"
                break
        if conflict is None:
            out.append(a)
            continue
        outcome = ConstraintOutcome(
            constraint_id=AGGREGATOR_DOI_VERSION_RULE, result=TriState.FALSE, detail=conflict
        )
        trace = (
            *a.result.trace[:-1],
            TraceStep(
                step="constraint",
                rule=AGGREGATOR_DOI_VERSION_RULE,
                result=TriState.FALSE.value,
                detail=f"effect={Effect.CAP.value}; {conflict}",
            ),
            TraceStep(
                step="decision",
                rule=DECISION_RULE,
                result=MatchDecision.POSSIBLE.value,
                detail=f"6: capped by {AGGREGATOR_DOI_VERSION_RULE}",
            ),
        )
        result = a.result.model_copy(
            update={
                "constraints": (*a.result.constraints, outcome),
                "decision": MatchDecision.POSSIBLE,
                "trace": trace,
            }
        )
        out.append(
            replace(
                a,
                result=result,
                constraints=(*a.constraints, EvaluatedConstraint(outcome=outcome, effect=Effect.CAP)),
            )
        )
        steps.append(
            TraceStep(
                step="identifier.validation",
                rule=AGGREGATOR_DOI_VERSION_RULE,
                result="capped",
                detail=f"{a.result.candidate_id}: {conflict}",
            )
        )
    return out, steps


@dataclass(frozen=True, slots=True)
class Resolution:
    """The outcome of resolving one entry.

    * ``assessments``: every candidate, sorted by ``(-total_weight, candidate_id)``;
    * ``best`` / ``best_rule``: the selected candidate and the step of ``resolve.best@1`` that
      chose it (``validated_identifier_match``, ``best_match``, ``version_adjusted``,
      ``best_possible``, ``best_abstain``, ``best_non_match`` or ``none``);
    * ``alternatives``: every other candidate with ``total_weight >= lower``, in candidate order;
    * ``ambiguous`` / ``competitors``: section 12.3; ``margin``: distance to the nearest
      competitor (``None`` without competitors);
    * ``identifier_states``: the entry's identifier keys and what their lookups established;
    * ``version_tied``: the MATCHes of the other version class that make the result ambiguous
      under ``resolve.version_tie@3`` (``ambiguous`` is then true).
    """

    record_id: str
    assessments: tuple[CandidateAssessment, ...]
    best: CandidateAssessment | None
    best_rule: str
    alternatives: tuple[MatchResult, ...]
    ambiguous: bool
    competitors: tuple[MatchResult, ...]
    margin: int | None
    validated_identifier_match: bool
    identifier_states: tuple[tuple[str, IdentifierState], ...]
    version_related_pairs: tuple[tuple[str, str], ...]
    trace: tuple[TraceStep, ...]
    version_tied: tuple[MatchResult, ...] = ()

    @property
    def matches(self) -> tuple[MatchResult, ...]:
        return tuple(a.result for a in self.assessments)

    @property
    def best_match(self) -> MatchResult | None:
        return None if self.best is None else self.best.result

    def version_related(self, cluster_a: str, cluster_b: str) -> bool:
        if cluster_a == cluster_b:
            return True
        pair = tuple(sorted((cluster_a, cluster_b)))
        return pair in self.version_related_pairs


def _derive_states(
    entry: WorkView,
    id_assessments: Sequence[CandidateAssessment],
    candidates: Mapping[str, Candidate],
    given: Mapping[str, IdentifierState],
) -> dict[str, IdentifierState]:
    rank = {
        IdentifierState.VALIDATED: 3,
        IdentifierState.UNVALIDATED: 2,
        IdentifierState.ABSENT: 1,
    }
    derived: dict[str, IdentifierState] = {}
    for a in id_assessments:
        q = candidates[a.result.candidate_id].query.identifier
        if q is None:
            continue
        key = identifier_key(q.type, q.value)
        d = a.result.decision
        state = (
            IdentifierState.VALIDATED
            if d is MatchDecision.MATCH
            else IdentifierState.UNVALIDATED
            if d in (MatchDecision.POSSIBLE, MatchDecision.ABSTAIN)
            else IdentifierState.ABSENT
        )
        if key not in derived or rank[state] > rank[derived[key]]:
            derived[key] = state
    out: dict[str, IdentifierState] = {}
    for key in entry.lookup_keys:
        if key in derived:
            out[key] = derived[key]
        else:
            out[key] = given.get(key, IdentifierState.UNAVAILABLE)
    return out


def resolve(
    entry: WorkView,
    record_id: str,
    candidates: Sequence[Candidate],
    cfg: MatchingConfig,
    *,
    identifier_states: Mapping[str, IdentifierState] | None = None,
    venue_index: VenueIndex | None = None,
    swapped_names: bool = False,
) -> Resolution:
    """Resolve one entry against its candidates (sections 10-12).

    ``identifier_states`` gives, per entry identifier key (``doi:<doi>``, ``arxiv:<id>``,
    ``pmid:<id>``, ``dblp:<key>``), what the identifier phase established when no id candidate
    shows it (``absent`` for "DOI does not exist", ``unvalidated`` for a DOI registered at an
    agency without a 1.0 registry, ``unavailable`` otherwise). States derived from id
    candidates take precedence. Candidates of other records are ignored; candidate order never
    matters."""
    given = identifier_states or {}
    unique = {c.candidate_id: c for c in candidates if c.record_id == record_id}
    ordered = [unique[k] for k in sorted(unique)]
    clusters = cluster_ids(ordered)
    members: dict[str, _Member] = {}
    by_cluster: dict[str, list[_Member]] = {}
    # ``authors.swapped_name@1`` (pasted references, ``swapped_names``): a registry name with
    # given and family exchanged or run together also has the printed family's key, when the
    # printed initials fit
    views = {
        c.candidate_id: swapped_name_view(entry, c.provider_record)
        if swapped_names
        else record_view(c.provider_record)
        for c in ordered
    }
    views = _cluster_year_fill(views, clusters)
    for c in ordered:
        view = views[c.candidate_id]
        m = _Member(c, view, view.cluster_keys, _relation_keys(c.provider_record), view.lookup_keys)
        members[c.candidate_id] = m
        by_cluster.setdefault(clusters[c.candidate_id], []).append(m)

    # every pair of clusters, evaluated once (pairwise, never transitive)
    cluster_names = sorted(by_cluster)
    related_cache: dict[tuple[str, str], bool] = {
        (ca, cb): clusters_version_related(by_cluster[ca], by_cluster[cb], cfg, venue_index)
        for i, ca in enumerate(cluster_names)
        for cb in cluster_names[i + 1 :]
    }

    def related(ca: str, cb: str) -> bool:
        if ca == cb:
            return True
        return related_cache[(ca, cb) if ca < cb else (cb, ca)]

    entry_keys = set(entry.cluster_keys)
    entry_lookup_keys = set(entry.lookup_keys)
    # clusters that hold an entry identifier (any lookup identifier: an OpenAlex or Semantic
    # Scholar record with the entry's work id holds it), or that a registry relation links to one
    entry_clusters = sorted(
        {
            cl
            for cl, ms in by_cluster.items()
            if any(k in entry_lookup_keys for m in ms for k in m.lookup_keys)
        }
    )

    def related_to_entry(cluster: str) -> bool:
        ms = by_cluster[cluster]
        if any(k in entry_keys for m in ms for k in m.relation_keys):
            return True
        return any(related(cluster, ec) for ec in entry_clusters if ec != cluster)

    id_flags = {cid: is_id_candidate(entry, c) for cid, c in unique.items()}
    id_assessments = [
        _assess(
            record_id,
            entry,
            members[cid],
            clusters[cid],
            cfg,
            id_candidate=True,
            states={},
            version_related=False,
            index=venue_index,
        )
        for cid in sorted(unique)
        if id_flags[cid]
    ]
    id_assessments, overruled = _overrule_elsewhere(id_assessments, unique)
    states = _derive_states(entry, id_assessments, unique, given)
    search_assessments = [
        _assess(
            record_id,
            entry,
            members[cid],
            clusters[cid],
            cfg,
            id_candidate=False,
            states=states,
            version_related=related_to_entry(clusters[cid]),
            index=venue_index,
        )
        for cid in sorted(unique)
        if not id_flags[cid]
    ]
    assessments = sorted([*id_assessments, *search_assessments], key=lambda a: candidate_sort_key(a.result))
    assessments, capped = _aggregator_doi_version(assessments, unique)

    merged_ids = frozenset(cid for cid, c in unique.items() if is_merged_work(c))
    best, rule, steps = _select(entry, assessments, related, merged_ids)
    steps = [*overruled, *capped, *steps]
    ambiguous = False
    competitors: list[MatchResult] = []
    margin: int | None = None
    version_tied: tuple[MatchResult, ...] = ()
    if best is not None and rule in ("best_match", "version_adjusted"):
        bc = best.result.work_cluster_id
        competitors = [
            a.result
            for a in assessments
            if a.result.decision is MatchDecision.MATCH
            and a.result.work_cluster_id != bc
            and not related(bc, a.result.work_cluster_id)
        ]
        if competitors:
            margin = min(best.result.total_weight - c.total_weight for c in competitors)
            ambiguous = margin < cfg.ambiguity_margin
        steps.append(
            TraceStep(
                step="ambiguity",
                rule=AMBIGUITY_RULE,
                result="ambiguous" if ambiguous else "clear",
                detail=(
                    f"nearest competitor margin={margin} threshold={cfg.ambiguity_margin}"
                    if margin is not None
                    else "no competitor in another, not version-related cluster"
                ),
            )
        )
        if not ambiguous and rule == "best_match":
            tied = version_tie(entry, best, assessments, related, cfg)
            version_tied = tuple(sorted(tied, key=candidate_sort_key))
            if tied:
                ambiguous = True
                competitors = [*competitors, *tied]
                margin = min(best.result.total_weight - c.total_weight for c in tied)
                steps.append(
                    TraceStep(
                        step="ambiguity",
                        rule=VERSION_TIE_RULE,
                        result="ambiguous",
                        detail="the entry names no version; "
                        + ", ".join(
                            f"{c.candidate_id} margin={best.result.total_weight - c.total_weight}"
                            for c in tied
                        )
                        + f" threshold={cfg.ambiguity_margin}",
                    )
                )

    best_id = None if best is None else best.result.candidate_id
    alternatives = tuple(
        a.result
        for a in assessments
        if a.result.candidate_id != best_id and a.result.total_weight >= cfg.lower
    )
    pairs = tuple(sorted(p for p, v in related_cache.items() if v))
    return Resolution(
        record_id=record_id,
        assessments=tuple(assessments),
        best=best,
        best_rule=rule,
        alternatives=alternatives,
        ambiguous=ambiguous,
        competitors=tuple(sorted(competitors, key=candidate_sort_key)),
        margin=margin,
        validated_identifier_match=rule == "validated_identifier_match",
        identifier_states=tuple(sorted(states.items())),
        version_related_pairs=pairs,
        trace=tuple(steps),
        version_tied=version_tied,
    )


def _select(
    entry: WorkView,
    assessments: Sequence[CandidateAssessment],
    related: Callable[[str, str], bool],
    merged_ids: frozenset[str] = frozenset(),
) -> tuple[CandidateAssessment | None, str, list[TraceStep]]:
    def pick(items: Iterable[CandidateAssessment]) -> CandidateAssessment | None:
        return min(items, key=lambda a: candidate_sort_key(a.result), default=None)

    def step(rule: str, best: CandidateAssessment | None) -> list[TraceStep]:
        return [
            TraceStep(
                step="best",
                rule=BEST_RULE,
                result=rule,
                detail=""
                if best is None
                else f"{best.result.candidate_id} weight={best.result.total_weight}",
            )
        ]

    matches = [a for a in assessments if a.result.decision is MatchDecision.MATCH]
    id_match = pick(a for a in matches if a.id_candidate)
    if id_match is not None:
        return id_match, "validated_identifier_match", step("validated_identifier_match", id_match)
    b0 = pick(matches)
    if b0 is not None:
        entry_class = version_class(entry.work_kind)
        if entry_class == "any":
            # The entry names no version: no version class is preferred, so the strongest
            # match stands (a version tie is decided by ``version_tie`` below).
            return b0, "best_match", step("best_match", b0)
        c0 = b0.result.work_cluster_id
        same_class = [
            a
            for a in matches
            if related(c0, a.result.work_cluster_id) and version_class(a.work_kind) == entry_class
        ]
        chosen = pick(same_class)
        if (
            chosen is not None
            and chosen.result.candidate_id != b0.result.candidate_id
            and (b0.result.candidate_id not in merged_ids or _agrees_as_well(chosen, b0))
        ):
            return chosen, "version_adjusted", step("version_adjusted", chosen)
        return b0, "best_match", step("best_match", b0)
    possibles = [a for a in assessments if a.result.decision is MatchDecision.POSSIBLE]
    best_possible = min(
        possibles, key=lambda a: (0 if a.id_candidate else 1, *candidate_sort_key(a.result)), default=None
    )
    if best_possible is not None:
        return best_possible, "best_possible", step("best_possible", best_possible)
    abstain = pick(a for a in assessments if a.result.decision is MatchDecision.ABSTAIN)
    if abstain is not None:
        return abstain, "best_abstain", step("best_abstain", abstain)
    non_match = pick(
        a
        for a in assessments
        if a.result.decision is MatchDecision.NON_MATCH and a.result.total_weight >= a.result.lower_threshold
    )
    if non_match is not None:
        return non_match, "best_non_match", step("best_non_match", non_match)
    return None, "none", step("none", None)


#: Fields on which a registry record must agree with the entry at least as well as a merged
#: aggregator work to replace it as the best match (:func:`_agrees_as_well`).
_MERGED_WORK_FIELDS: Final = ("title", "year", "venue")


def _agrees_as_well(chosen: CandidateAssessment, merged: CandidateAssessment) -> bool:
    """``resolve.merged_work_version@1``: a related registry record replaces the merged
    aggregator work as the best match only when it compares with the entry at least as well on
    title, year and venue (comparison weights). A record of a student abstract, a workshop
    paper or a demo with the merged work's title and authors is otherwise another work, and the
    merged work stays the best (and uncertified, ``verdict.merged_versions@1``)."""

    def weight(a: CandidateAssessment, name: str) -> int:
        return next((c.weight for c in a.result.comparisons if c.field == name), 0)

    return all(weight(chosen, f) >= weight(merged, f) for f in _MERGED_WORK_FIELDS)


def version_tie(
    entry: WorkView,
    best: CandidateAssessment,
    assessments: Sequence[CandidateAssessment],
    related: Callable[[str, str], bool],
    cfg: MatchingConfig,
) -> list[MatchResult]:
    """``resolve.version_tie@3``: the entry does not say which version it cites (version class
    ``any``: a ``misc`` entry, or an item read from typeset text with only authors, title and
    year) and a MATCH of the *other* version class (the preprint of a published best, or the
    reverse), in the same work cluster or a version-related one, is within ``ambiguity_margin``
    or compares with the entry exactly as the best does on every field that can tell versions
    apart (:data:`VERSION_FIELDS`). Choosing either would be a guess, so the result is ambiguous
    (section 12.3)."""
    if version_class(entry.work_kind) != "any":
        return []
    bc = best.result.work_cluster_id
    best_class = version_class(best.work_kind)
    return [
        a.result
        for a in assessments
        if a.result.decision is MatchDecision.MATCH
        and a.result.candidate_id != best.result.candidate_id
        and (a.result.work_cluster_id == bc or related(bc, a.result.work_cluster_id))
        and version_class(a.work_kind) not in (best_class, "any")
        and best_class != "any"
        and (
            best.result.total_weight - a.result.total_weight < cfg.ambiguity_margin
            or _same_version_evidence(best.result, a.result)
        )
    ]


#: Comparisons that can tell a preprint from its published version.
VERSION_FIELDS: Final = ("identifier", "year", "venue", "pages")


def _same_version_evidence(a: MatchResult, b: MatchResult) -> bool:
    """``resolve.version_tie@3``: the entry's identifier, year, venue and pages compare with
    both records at the same level, so nothing the entry gives prefers either version; a weight
    gap then comes from how each record spells the authors or the title, which every version
    shares."""

    def levels(r: MatchResult) -> dict[str, str]:
        return {c.field: c.level for c in r.comparisons if c.field in VERSION_FIELDS}

    return levels(a) == levels(b)


def search_phase_needed(resolution: Resolution) -> bool:
    """Section 9.2: the search phase runs when no identifier of the entry produced a validated
    identifier match."""
    return not resolution.validated_identifier_match


def may_stop_search(resolution: Resolution) -> bool:
    """Section 9.4 early stop, evaluated after each search provider: the best candidate is a
    MATCH, its SBMV support has a version-specific feature (container, volume, first page) or
    an identifier, and no MATCH of another, not version-related cluster is within
    ``ambiguity_margin`` (a version tie, ``resolve.version_tie@3``, does not count)."""
    best = resolution.best
    if best is None or best.result.decision is not MatchDecision.MATCH:
        return False
    if not best.version_specific_support:
        return False
    # a version tie is not resolved by asking more registries: it does not hold the search open
    return not resolution.ambiguous or bool(resolution.version_tied)


def resolve_record(
    record: BibRecord,
    work_kind: WorkKind,
    candidates: Sequence[Candidate],
    cfg: MatchingConfig,
    *,
    identifier_states: Mapping[str, IdentifierState] | None = None,
    venue_index: VenueIndex | None = None,
) -> Resolution:
    """:func:`resolve` for a :class:`BibRecord` (builds the entry view)."""
    return resolve(
        entry_view(record, work_kind),
        record.record_id,
        candidates,
        cfg,
        identifier_states=identifier_states,
        venue_index=venue_index,
        swapped_names=record.source_format is RecordSourceFormat.TEXT_REFERENCE,
    )
