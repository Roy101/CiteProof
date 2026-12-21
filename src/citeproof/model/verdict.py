"""Per-reference verification outcome: verdict, signals, provider coverage, retraction status.

The validators here enforce the safety-critical parts of VERIFICATION_PROTOCOL.md
independently of :mod:`citeproof.core.verdict.policy`, so a policy bug cannot produce an
unjustified ``LIKELY_FABRICATED``:

* a signal's independence group and maximum strength are fixed by
  :data:`SIGNAL_CATALOGUE` (never chosen per provider);
* STRONG signals need evidence and a basis of confidence EXACT or HIGH (an extraction
  error cannot become a fabrication signal);
* ``LIKELY_FABRICATED`` needs STRONG signals from at least
  ``thresholds.min_strong_signal_groups`` (>= 2) distinct groups, at least one of them not
  ``search``; at least ``thresholds.min_reachable_providers`` (>= 2) DISTINCT
  search-capable registries that were actually contacted, answered (found/not_found) and
  are relevant to the entry's work kind; a relevance table version; and no candidate at
  MATCH, POSSIBLE or ABSTAIN level;
* for a reference of a plain-text list (``read_tier`` set, VERIFICATION_PROTOCOL.md section
  7.3): an ``unreadable`` reference is NOT_CHECKED with every coverage row
  ``unavailable(input_unreadable)``; an accusing verdict (:data:`ACCUSING_VERDICTS`) needs
  tier ``readable`` and ``identity_fields_high``.
"""

from __future__ import annotations

from typing import Final

from pydantic import Field, model_validator

from citeproof.model.base import OMIT_IF_NONE, CPModel, DeterministicText, SortedStrs
from citeproof.model.correction import FieldDiff
from citeproof.model.enums import (
    Confidence,
    IndependenceGroup,
    MatchDecision,
    Outcome,
    ProviderRole,
    ReadTier,
    RetractionStatus,
    SignalStrength,
    UnavailableReason,
    Verdict,
    WorkKind,
)
from citeproof.model.evidence import EvidenceRef
from citeproof.model.matching import MatchResult, TraceStep
from citeproof.model.provider import UpdateNotice

__all__ = [
    "ACCUSING_VERDICTS",
    "FIXED_PROVIDER_ROLES",
    "MIN_REACHABLE_PROVIDERS",
    "MIN_STRONG_SIGNAL_GROUPS",
    "SIGNAL_CATALOGUE",
    "ProviderCoverage",
    "ProviderRelevanceTable",
    "RetractionReport",
    "Signal",
    "SignalSpec",
    "VerdictThresholds",
    "VerificationResult",
    "reachable_search_providers",
]

#: Floors shared with :class:`citeproof.config.models.VerdictConfig`; config may only raise them.
MIN_STRONG_SIGNAL_GROUPS: Final[int] = 2
MIN_REACHABLE_PROVIDERS: Final[int] = 2

_STRENGTH_RANK: Final[dict[SignalStrength, int]] = {
    SignalStrength.WEAK: 1,
    SignalStrength.MODERATE: 2,
    SignalStrength.STRONG: 3,
}


class SignalSpec(CPModel):
    code: str
    group: IndependenceGroup
    max_strength: SignalStrength
    evidence_provider: str | None = Field(
        default=None, description="A STRONG signal of this code must cite evidence from this provider."
    )
    needs_readings: bool = Field(
        default=False, description="Identifier-derived: every alternative reading must have been checked."
    )
    description: str


def _spec(
    code: str,
    group: IndependenceGroup,
    strength: SignalStrength,
    description: str,
    *,
    evidence_provider: str | None = None,
    needs_readings: bool = False,
) -> tuple[str, SignalSpec]:
    return code, SignalSpec(
        code=code,
        group=group,
        max_strength=strength,
        evidence_provider=evidence_provider,
        needs_readings=needs_readings,
        description=description,
    )


#: The complete signal catalogue (VERIFICATION_PROTOCOL.md section 2). Adding a code is a
#: policy change (bump ``VerdictConfig.policy_version``).
SIGNAL_CATALOGUE: Final[dict[str, SignalSpec]] = dict(
    [
        _spec(
            "doi.not_registered",
            IndependenceGroup.DOI_RA,
            SignalStrength.STRONG,
            "doi.org/ra states 'DOI does not exist' for every reading of the DOI",
            evidence_provider="doi_ra",
            needs_readings=True,
        ),
        _spec(
            "id.not_registered",
            IndependenceGroup.ID_RESOLUTION,
            SignalStrength.STRONG,
            "a non-DOI identifier (arXiv, PMID, DBLP key) is documented as non-existent by its owner",
            needs_readings=True,
        ),
        _spec(
            "id.resolves_to_other_work",
            IndependenceGroup.ID_RESOLUTION,
            SignalStrength.STRONG,
            "an identifier resolves, but the hard identity constraints against the entry fail",
        ),
        _spec(
            "search.no_candidate",
            IndependenceGroup.SEARCH,
            SignalStrength.STRONG,
            "no candidate >= lower threshold in >= min_reachable_providers relevant search registries",
        ),
        _spec(
            "hybrid.fields_from_two_works",
            IndependenceGroup.HYBRID,
            SignalStrength.STRONG,
            "disjoint field subsets match two different works at MATCH level",
        ),
        _spec(
            "hybrid.authors_disjoint_on_exact_title",
            IndependenceGroup.HYBRID,
            SignalStrength.STRONG,
            "a work with the exact normalized title exists, but no author family name overlaps",
        ),
        _spec(
            "venue.not_publishing_in_year",
            IndependenceGroup.VENUE,
            SignalStrength.MODERATE,
            "registries know the venue but list no works in the cited year",
        ),
        _spec(
            "venue.issn_unregistered",
            IndependenceGroup.VENUE,
            SignalStrength.MODERATE,
            "the cited ISSN is unknown to the registries",
        ),
        _spec(
            "internal.doi_prefix_venue_mismatch",
            IndependenceGroup.INTERNAL,
            SignalStrength.WEAK,
            "the DOI prefix belongs to a different publisher than the venue",
        ),
        _spec(
            "internal.year_after_as_of_date",
            IndependenceGroup.INTERNAL,
            SignalStrength.WEAK,
            "the cited year is later than the run's as_of_date",
        ),
        _spec(
            "internal.page_range_implausible",
            IndependenceGroup.INTERNAL,
            SignalStrength.WEAK,
            "the page range is descending or implausibly long",
        ),
    ]
)

#: Built-in providers whose role is fixed (plugins declare theirs in capabilities).
FIXED_PROVIDER_ROLES: Final[dict[str, ProviderRole]] = {
    "doi_ra": ProviderRole.REGISTRATION_AGENCY,
    "retraction_watch": ProviderRole.DATASET,
    "crossref": ProviderRole.SEARCH_REGISTRY,
    "datacite": ProviderRole.SEARCH_REGISTRY,
    "openalex": ProviderRole.SEARCH_REGISTRY,
    "dblp": ProviderRole.SEARCH_REGISTRY,
    "semanticscholar": ProviderRole.SEARCH_REGISTRY,
    "arxiv": ProviderRole.ID_REGISTRY,
    "pubmed": ProviderRole.ID_REGISTRY,
    "europepmc": ProviderRole.ID_REGISTRY,
}


class Signal(CPModel):
    """A named observation that contributes to a verdict (codes: :data:`SIGNAL_CATALOGUE`).

    ``independence_group`` must equal the catalogue group of ``code``; providers never
    choose it. ``basis_confidence`` is the confidence of the input the signal rests on
    (e.g. the extracted title or DOI); for identifier signals it may be HIGH only if every
    alternative reading (``readings_checked``, e.g. both dehyphenations) was looked up.
    """

    code: str = Field(pattern=r"^[a-z][a-z0-9_.]*$")
    strength: SignalStrength
    independence_group: IndependenceGroup
    basis_confidence: Confidence
    basis_fields: SortedStrs = ()
    readings_checked: SortedStrs = ()
    detail: DeterministicText = ""
    evidence: tuple[EvidenceRef, ...] = ()

    @model_validator(mode="after")
    def _catalogue(self) -> Signal:
        spec = SIGNAL_CATALOGUE.get(self.code)
        if spec is None:
            raise ValueError(f"unknown signal code {self.code!r} (see SIGNAL_CATALOGUE)")
        if self.independence_group is not spec.group:
            raise ValueError(
                f"signal {self.code!r} belongs to group {spec.group.value!r}, "
                f"not {self.independence_group.value!r}"
            )
        if _STRENGTH_RANK[self.strength] > _STRENGTH_RANK[spec.max_strength]:
            raise ValueError(f"signal {self.code!r} is at most {spec.max_strength.value!r}")
        if self.strength is SignalStrength.STRONG:
            if not self.evidence:
                raise ValueError("STRONG signals must cite evidence")
            if self.basis_confidence not in (Confidence.EXACT, Confidence.HIGH):
                raise ValueError("STRONG signals need a basis of confidence 'exact' or 'high'")
            wanted = spec.evidence_provider
            if wanted and not any(e.provider == wanted for e in self.evidence):
                raise ValueError(f"{self.code!r} must cite {spec.evidence_provider!r} evidence")
            if spec.needs_readings and not self.readings_checked:
                raise ValueError(f"{self.code!r} must list every identifier reading that was checked")
        return self


class ProviderCoverage(CPModel):
    """What happened when ONE provider was consulted for this record (tri-state, never collapsed).

    ``requests`` counts requests actually attempted. It may be 0 only for reasons decided
    before sending (disabled, offline, not_in_snapshot, unsupported, run budget, privacy).
    ``relevant_to_work_kind`` comes from :class:`ProviderRelevanceTable`.
    """

    provider: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    role: ProviderRole
    relevant_to_work_kind: bool
    outcome: Outcome
    unavailable_reason: UnavailableReason | None = None
    requests: int = Field(ge=0)

    @model_validator(mode="after")
    def _shape(self) -> ProviderCoverage:
        if (self.outcome is Outcome.UNAVAILABLE) != (self.unavailable_reason is not None):
            raise ValueError("unavailable_reason is required iff outcome is 'unavailable'")
        never_sent = self.unavailable_reason is not None and not self.unavailable_reason.sends_request
        if self.requests == 0 and not never_sent:
            raise ValueError("requests >= 1 unless the provider was never contacted (disabled/offline/...)")
        if never_sent and self.requests != 0:
            raise ValueError(f"reason {self.unavailable_reason} means nothing was sent: requests must be 0")
        fixed = FIXED_PROVIDER_ROLES.get(self.provider)
        if fixed is not None and fixed is not self.role:
            raise ValueError(f"provider {self.provider!r} has the fixed role {fixed.value!r}")
        return self


def reachable_search_providers(coverage: tuple[ProviderCoverage, ...]) -> tuple[str, ...]:
    """Distinct search registries that were contacted, answered and are relevant (sorted)."""
    names = {
        c.provider
        for c in coverage
        if c.role is ProviderRole.SEARCH_REGISTRY
        and c.relevant_to_work_kind
        and c.outcome in (Outcome.FOUND, Outcome.NOT_FOUND)
        and c.requests >= 1
    }
    return tuple(sorted(names))


class VerdictThresholds(CPModel):
    """Thresholds the policy used, recorded per result so the validator checks the real ones."""

    min_strong_signal_groups: int = Field(default=MIN_STRONG_SIGNAL_GROUPS, ge=MIN_STRONG_SIGNAL_GROUPS)
    min_reachable_providers: int = Field(default=MIN_REACHABLE_PROVIDERS, ge=MIN_REACHABLE_PROVIDERS)


class ProviderRelevanceTable(CPModel):
    """Which search registries are relevant for search coverage, per work kind.

    Packaged as ``citeproof/data/verification/provider_relevance.yaml``; its SHA-256 is
    recorded in ``SoftwareVersions.data``. A work kind mapped to fewer than
    ``MIN_REACHABLE_PROVIDERS`` registries can never be LIKELY_FABRICATED (by design:
    books, theses, software, standards, web pages).
    """

    version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")
    relevant: dict[WorkKind, tuple[str, ...]]

    @model_validator(mode="after")
    def _complete(self) -> ProviderRelevanceTable:
        missing = [k.value for k in WorkKind if k not in self.relevant]
        if missing:
            raise ValueError(f"relevance table misses work kinds: {missing}")
        for kind, providers in self.relevant.items():
            if list(providers) != sorted(set(providers)):
                raise ValueError(f"providers for {kind.value!r} must be sorted and unique")
            for p in providers:
                role = FIXED_PROVIDER_ROLES.get(p)
                if role is not None and role is not ProviderRole.SEARCH_REGISTRY:
                    raise ValueError(f"{p!r} is not a search registry and cannot provide search coverage")
        return self

    def is_relevant(self, kind: WorkKind, provider: str) -> bool:
        return provider in self.relevant[kind]


class RetractionReport(CPModel):
    status: RetractionStatus
    notices: tuple[UpdateNotice, ...] = ()
    sources_checked: SortedStrs = ()
    sources_unavailable: SortedStrs = ()
    ambiguity: str | None = None


#: Verdicts that say something is wrong with the reference itself (it may be invented, or its
#: identifier names another work). A text reference may receive one only when it was read
#: reliably (VERIFICATION_PROTOCOL.md section 7.3).
ACCUSING_VERDICTS: Final[frozenset[Verdict]] = frozenset(
    {
        Verdict.LIKELY_FABRICATED,
        Verdict.ID_POINTS_ELSEWHERE,
        Verdict.IDENTIFIER_CONFLICT,
        Verdict.HYBRID_SUSPECTED,
    }
)


#: Decisions that rule out LIKELY_FABRICATED: an ABSTAIN candidate (a hard constraint was
#: 'unknown') may be the cited work, so an accusation is impossible while one exists.
_BLOCKS_FABRICATION = (MatchDecision.MATCH, MatchDecision.POSSIBLE, MatchDecision.ABSTAIN)


class VerificationResult(CPModel):
    record_id: str
    verdict: Verdict
    policy_version: str = Field(description="Version of the verdict policy that produced this result.")
    thresholds: VerdictThresholds = VerdictThresholds()
    relevance_table_version: str | None = Field(
        default=None,
        description="Version of the ProviderRelevanceTable used; required for LIKELY_FABRICATED.",
    )
    work_kind: WorkKind = WorkKind.UNKNOWN
    signals: tuple[Signal, ...] = ()
    best_match: MatchResult | None = None
    alternatives: tuple[MatchResult, ...] = Field(
        default=(), description="Other candidates considered, sorted by (-total_weight, candidate_id)."
    )
    coverage: tuple[ProviderCoverage, ...] = Field(default=(), description="One row per provider, sorted.")
    field_differences: tuple[FieldDiff, ...] = ()
    retraction: RetractionReport = RetractionReport(status=RetractionStatus.NOT_CHECKED)
    trace: tuple[TraceStep, ...] = ()
    read_tier: ReadTier | None = Field(
        default=None,
        exclude_if=OMIT_IF_NONE,
        description="The record's read tier (text references only, VERIFICATION_PROTOCOL.md section 7.3).",
    )
    identity_fields_high: bool | None = Field(
        default=None,
        exclude_if=OMIT_IF_NONE,
        description="Text references: title, first author and year read at HIGH from a reliably "
        "bounded reference; None for other sources.",
    )

    @model_validator(mode="after")
    def _text_envelope(self) -> VerificationResult:
        """VERIFICATION_PROTOCOL.md section 7.3, independent of the policy."""
        tier = self.read_tier
        if tier is None or tier is ReadTier.STRUCTURED:
            if self.identity_fields_high is not None:
                raise ValueError("identity_fields_high is set for text references only")
            return self
        if self.identity_fields_high is None:
            raise ValueError("a text reference's result states identity_fields_high")
        if self.identity_fields_high and tier is not ReadTier.READABLE:
            raise ValueError("identity_fields_high requires read tier 'readable'")
        if tier is ReadTier.UNREADABLE:
            if self.verdict is not Verdict.NOT_CHECKED:
                raise ValueError("an unreadable reference is always NOT_CHECKED")
            if any(c.unavailable_reason is not UnavailableReason.INPUT_UNREADABLE for c in self.coverage):
                raise ValueError("an unreadable reference is never looked up (input_unreadable)")
        if self.verdict in ACCUSING_VERDICTS and not (
            tier is ReadTier.READABLE and self.identity_fields_high
        ):
            raise ValueError(
                f"{self.verdict.value} needs a text reference read reliably "
                "(tier 'readable' and identity_fields_high)"
            )
        return self

    @model_validator(mode="after")
    def _policy_invariants(self) -> VerificationResult:
        providers = [c.provider for c in self.coverage]
        if providers != sorted(set(providers)):
            raise ValueError("coverage must have exactly one row per provider, sorted by provider")
        keys = [(s.code, s.detail) for s in self.signals]
        if keys != sorted(set(keys)):
            raise ValueError("signals must be unique and sorted by (code, detail)")
        alt_keys = [(-a.total_weight, a.candidate_id) for a in self.alternatives]
        if alt_keys != sorted(alt_keys):
            raise ValueError("alternatives must be sorted by (-total_weight, candidate_id)")

        v = self.verdict
        best = self.best_match
        if v in (Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS, Verdict.METADATA_MISMATCH) and not best:
            raise ValueError(f"{v.value} requires best_match")
        if v in (Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS) and (
            best is None or best.decision is not MatchDecision.MATCH
        ):
            raise ValueError(f"{v.value} requires a best_match with decision 'match'")
        if v is Verdict.VERIFIED_WITH_CORRECTIONS and not self.field_differences:
            raise ValueError("VERIFIED_WITH_CORRECTIONS requires field_differences")
        if v is Verdict.VERIFIED and self.field_differences:
            raise ValueError("VERIFIED means no field differences")
        version_tie = any(
            step.step == "ambiguity"
            and step.rule.startswith("resolve.version_tie@")
            and step.result == "ambiguous"
            for step in self.trace
        )
        if v is Verdict.AMBIGUOUS and (
            best is None
            or best.decision is not MatchDecision.MATCH
            or not any(
                a.decision is MatchDecision.MATCH
                and (
                    a.work_cluster_id != best.work_cluster_id
                    # a version tie: the preprint and the published record of one cluster
                    or (version_tie and a.candidate_id != best.candidate_id)
                )
                for a in self.alternatives
            )
        ):
            raise ValueError(
                "AMBIGUOUS needs two MATCH-level candidates from different work clusters "
                "(or two versions of one work in a version tie)"
            )
        if v is Verdict.NOT_CHECKED and any(c.outcome is not Outcome.UNAVAILABLE for c in self.coverage):
            raise ValueError("NOT_CHECKED means no provider answered")
        if (
            v in (Verdict.UNRESOLVED, Verdict.UNVERIFIED)
            and best is not None
            and (best.decision is MatchDecision.MATCH)
        ):
            raise ValueError(f"{v.value} cannot have a MATCH-level best candidate")
        if v is Verdict.LIKELY_FABRICATED:
            blocking = (best is not None and best.decision in _BLOCKS_FABRICATION) or any(
                a.decision in _BLOCKS_FABRICATION for a in self.alternatives
            )
            self._check_fabrication(blocking)
        return self

    def _check_fabrication(self, any_blocking: bool) -> None:
        if any_blocking:
            raise ValueError(
                "LIKELY_FABRICATED is impossible when any candidate is MATCH, POSSIBLE or ABSTAIN"
            )
        if self.relevance_table_version is None:
            raise ValueError(
                "LIKELY_FABRICATED requires the provider relevance table (relevance_table_version)"
            )
        strong = {s.independence_group for s in self.signals if s.strength is SignalStrength.STRONG}
        if len(strong) < self.thresholds.min_strong_signal_groups:
            raise ValueError(
                "LIKELY_FABRICATED requires STRONG signals from >= "
                f"{self.thresholds.min_strong_signal_groups} "
                "independent groups"
            )
        if not strong - {IndependenceGroup.SEARCH}:
            raise ValueError("LIKELY_FABRICATED can never rest on search absence alone")
        reachable = reachable_search_providers(self.coverage)
        if len(reachable) < self.thresholds.min_reachable_providers:
            raise ValueError(
                f"LIKELY_FABRICATED requires >= {self.thresholds.min_reachable_providers} distinct, "
                "relevant search registries that were actually reachable"
            )
