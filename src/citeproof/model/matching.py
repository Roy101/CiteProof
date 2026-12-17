"""Candidate retrieval and identity-resolution results with a complete decision trace."""

from __future__ import annotations

from pydantic import Field

from citeproof.model.base import CPModel, DeterministicText, Millibits, Score
from citeproof.model.enums import MatchDecision, RetrievalMode, TriState
from citeproof.model.evidence import EvidenceRef
from citeproof.model.provider import OutboundQuery, ProviderRecord

__all__ = ["Candidate", "ConstraintOutcome", "FieldComparison", "MatchResult", "TraceStep"]


class Candidate(CPModel):
    """A provider record that might be the work a BibRecord refers to."""

    candidate_id: str = Field(description="'<provider>:<provider_record_id>' (unique within a run).")
    record_id: str
    retrieval: RetrievalMode
    query: OutboundQuery
    provider_record: ProviderRecord
    rank: int = Field(ge=0, description="Provider result position (0 = first); informational only.")
    work_cluster_id: str = Field(
        description=(
            "Work cluster: candidates from different providers that share an identifier (DOI, "
            "arXiv base id, or a provider cross-id such as OpenAlex ids.doi) are ONE work. "
            "'doi:<doi>' | 'arxiv:<id>' | 'cand:<candidate_id>' (no shared identifier). "
            "AMBIGUOUS is only ever decided across different clusters."
        ),
        pattern=r"^(doi|arxiv|pmid|dblp|cand):.+$",
    )


class FieldComparison(CPModel):
    """One comparator applied to one field: agreement level and its fixed configured weight."""

    field: str
    comparator: str = Field(description="Versioned comparator id, e.g. 'title.indel_ratio@1'.")
    left: str | None
    right: str | None
    score: Score | None = Field(
        default=None, description="Raw similarity in [0,1], 6 dp; None if not computable."
    )
    level: str = Field(description="Agreement level, e.g. 'exact', 'near', 'similar', 'diff', 'missing'.")
    weight: Millibits = Field(
        description="Configured Fellegi-Sunter weight for this level (integer milli-bits)."
    )


class ConstraintOutcome(CPModel):
    """A hard identity constraint and its Kleene value.

    Examples: 'doi.conflict', 'year.gap>1', 'first_author.family'.
    """

    constraint_id: str
    result: TriState = Field(
        description="'true' = constraint satisfied, 'false' = violated, 'unknown' = no data."
    )
    detail: DeterministicText = ""
    evidence: tuple[EvidenceRef, ...] = ()


class TraceStep(CPModel):
    """One deterministic step of a decision, in execution order."""

    step: str = Field(
        description="e.g. 'identifier.doi.resolve', 'constraints', 'score', 'threshold', 'ambiguity'."
    )
    rule: str = Field(description="Versioned rule/policy id that decided this step.")
    result: str
    detail: DeterministicText = ""


class MatchResult(CPModel):
    record_id: str
    candidate_id: str
    work_cluster_id: str = Field(pattern=r"^(doi|arxiv|pmid|dblp|cand):.+$")
    comparisons: tuple[FieldComparison, ...]
    constraints: tuple[ConstraintOutcome, ...]
    total_weight: Millibits
    upper_threshold: Millibits
    lower_threshold: Millibits
    decision: MatchDecision
    trace: tuple[TraceStep, ...]
