"""Field-level differences and corrections. Entries are never deleted; nothing is applied silently.

Identity (ARCHITECTURE.md section 5.1): ``record_id`` depends on the artifact bytes and is
for display only. Approvals are stored and matched on :meth:`FieldDiff.identity` /
:attr:`Correction.correction_id`, which use the target record's ``logical_key`` and the
proposed change itself, so an approval survives unrelated edits of the .bib file (an
applied fix, a typo fix elsewhere, an inserted entry). Approvals whose identity no longer
occurs are reported as orphaned (CP-ENG-003, stage-finding code ``engine.approval_orphaned``;
RULE_SPECIFICATION.md sections 4.1 and 15).
"""

from __future__ import annotations

from typing import Any, Final

from pydantic import Field, model_validator

from citeproof.model.base import CPModel, SortedStrs, canonical_dumps, sha256_hex
from citeproof.model.enums import ApprovalState, CorrectionMode, DiffBasis, DiffOp
from citeproof.model.evidence import EvidenceRef

__all__ = [
    "IDENTIFIER_FIELDS",
    "IDENTITY_FIELDS",
    "PROVIDER_LINEAGE",
    "Correction",
    "FieldDiff",
    "lineage_of",
]

#: Fields that identify WHICH publication an entry is. Changing them from a search match
#: would silently attach a different identity, so AUTOFIX is forbidden for them unless the
#: value came from a lookup of an identifier already present in the entry.
#: ``@type`` is the pseudo-field for the entry type.
IDENTITY_FIELDS: Final[frozenset[str]] = frozenset(
    {"doi", "title", "author", "year", "date", "@type", "eprint", "isbn", "pmid"}
)

#: Identifier fields: removing one needs evidence that it points elsewhere (not a rule alone).
IDENTIFIER_FIELDS: Final[frozenset[str]] = frozenset(
    {"doi", "eprint", "arxivid", "isbn", "issn", "pmid", "pmcid"}
)

#: Source lineage per provider. OpenAlex and Semantic Scholar largely ingest Crossref
#: metadata, so for agreement counting they are conservatively in the crossref lineage;
#: agreement means agreement of independent lineages, not of providers.
PROVIDER_LINEAGE: Final[dict[str, str]] = {
    "crossref": "crossref",
    "openalex": "crossref",
    "semanticscholar": "crossref",
    "datacite": "datacite",
    "arxiv": "arxiv",
    "dblp": "dblp",
    "pubmed": "nlm",
    "europepmc": "nlm",
}


def lineage_of(provider: str) -> str:
    """Lineage group of a provider; unknown (plugin) providers are their own lineage."""
    return PROVIDER_LINEAGE.get(provider, provider)


class FieldDiff(CPModel):
    """One proposed field change.

    * ``record_id`` is the record the finding is about; ``target_record_id`` is the record
      whose bytes change (a correction to a value inherited through crossref/xdata
      targets the parent). ``logical_key`` is the TARGET's logical key.
    * ``agreeing_lineages`` lists the independent source lineages that agree on ``after``
      (see :data:`PROVIDER_LINEAGE`).
    """

    record_id: str
    target_record_id: str | None = Field(default=None, description="None = same as record_id.")
    logical_key: str = Field(min_length=1)
    key: str | None
    field: str = Field(pattern=r"^(@type|[a-z][a-z0-9_\-]*)$")
    op: DiffOp
    before: str | None = Field(description="Original raw value (LaTeX as written).")
    after: str | None = Field(description="Proposed raw value, LaTeX-encoded, brace protection re-applied.")
    basis: DiffBasis
    evidence: tuple[EvidenceRef, ...] = ()
    rule_id: str | None = None
    agreeing_lineages: SortedStrs = ()

    @model_validator(mode="after")
    def _shape(self) -> FieldDiff:
        if self.op is DiffOp.ADD and (self.before is not None or self.after is None):
            raise ValueError("add: before must be None and after set")
        if self.op is DiffOp.REMOVE and (self.before is None or self.after is not None):
            raise ValueError("remove: before set and after None")
        if self.op is DiffOp.CHANGE and (
            self.before is None or self.after is None or self.before == self.after
        ):
            raise ValueError("change: before and after set and different")
        if not self.evidence and self.rule_id is None:
            raise ValueError("every diff (remove included) needs evidence or a deterministic rule id")
        if self.op is DiffOp.REMOVE and self.field in IDENTIFIER_FIELDS and not self.evidence:
            raise ValueError("removing an identifier needs evidence that it points elsewhere")
        if self.basis in (DiffBasis.IDENTIFIER_LOOKUP, DiffBasis.SEARCH_MATCH) and not self.evidence:
            raise ValueError(f"basis {self.basis.value!r} needs evidence")
        if self.agreeing_lineages and not self.evidence:
            raise ValueError("agreeing lineages must be backed by evidence")
        return self

    @property
    def effective_target(self) -> str:
        return self.target_record_id or self.record_id

    def identity(self) -> str:
        """Approval identity: independent of artifact bytes, record ordinals and evidence ids."""
        payload: dict[str, Any] = {
            "v": 1,
            "logical_key": self.logical_key,
            "field": self.field,
            "op": self.op.value,
            "before": self.before,
            "after": self.after,
        }
        return sha256_hex(canonical_dumps(payload))


class Correction(CPModel):
    """A reviewable unit: all diffs for one record proposed by one rule/stage.

    ``correction_id`` = :meth:`compute_id` over the diffs' identities; it is the primary key
    of the approvals table. ``state`` comes from the approvals store and is covered by the
    run manifest's ``state.approvals_sha256``.
    """

    correction_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    record_id: str
    key: str | None
    diffs: tuple[FieldDiff, ...] = Field(min_length=1)
    mode: CorrectionMode
    state: ApprovalState = ApprovalState.PROPOSED
    reason: str = ""

    @staticmethod
    def compute_id(diffs: tuple[FieldDiff, ...]) -> str:
        return sha256_hex(canonical_dumps({"v": 1, "diffs": sorted(d.identity() for d in diffs)}))

    @model_validator(mode="after")
    def _invariants(self) -> Correction:
        if self.correction_id != self.compute_id(self.diffs):
            raise ValueError("correction_id must equal Correction.compute_id(diffs)")
        if self.mode is CorrectionMode.NONE:
            raise ValueError("a Correction proposes something: mode must be suggest or autofix")
        if any(d.record_id != self.record_id for d in self.diffs):
            raise ValueError("all diffs of a correction concern its record_id")
        if self.mode is CorrectionMode.AUTOFIX:
            for d in self.diffs:
                if d.field in IDENTITY_FIELDS and d.basis is not DiffBasis.IDENTIFIER_LOOKUP:
                    raise ValueError(
                        f"AUTOFIX of identity field {d.field!r} is only allowed from a lookup of an "
                        "identifier already in the entry; use SUGGEST"
                    )
                if d.basis in (DiffBasis.CONSOLIDATION, DiffBasis.USER):
                    raise ValueError("consolidation and user diffs always need explicit approval")
                if d.op is DiffOp.REMOVE:
                    raise ValueError("removals are never autofixed")
        return self
