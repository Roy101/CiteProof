"""Field-level differences and corrections. Entries are never deleted; nothing is applied silently.

Identity (ARCHITECTURE.md section 5.1): ``record_id`` depends on the artifact bytes and is
for display only. Approvals are stored and matched on :meth:`FieldDiff.identity` /
:attr:`Correction.correction_id`, which use the target record's ``logical_key`` and the
proposed change itself, so an approval survives unrelated edits of the .bib file (an
applied fix, a typo fix elsewhere, an inserted entry). Approvals whose identity no longer
occurs are reported as orphaned (CP-ENG-003, stage-finding code ``engine.approval_orphaned``;
RULE_SPECIFICATION.md sections 4.1 and 15).

Kinds and safe corrections (VERIFICATION_PROTOCOL.md section 14.7): a ``fill`` adds one field
the entry lacks, with the value of the registry record of the confirmed match; every other
correction is a ``fix``. ``safe`` marks the corrections that "Accept all safe fixes" approves in
one action. Neither changes ``correction_id``.
"""

from __future__ import annotations

from typing import Any, Final

from pydantic import Field, model_validator

from citeproof.model.base import CPModel, SortedStrs, canonical_dumps, sha256_hex
from citeproof.model.enums import ApprovalState, CorrectionKind, CorrectionMode, DiffBasis, DiffOp
from citeproof.model.evidence import EvidenceRef

__all__ = [
    "IDENTIFIER_FIELDS",
    "IDENTITY_FIELDS",
    "PROVIDER_LINEAGE",
    "REGISTRIES_OF_RECORD",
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


#: Providers whose records are the registry of record of a work (the deposit itself, not an
#: aggregation of other deposits). Only their values are added to an entry as a fill.
REGISTRIES_OF_RECORD: Final[frozenset[str]] = frozenset({"crossref", "datacite", "dblp", "arxiv", "pubmed"})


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

    ``kind`` is ``fill`` when the correction adds one field the entry lacks from a registry of
    record (:data:`REGISTRIES_OF_RECORD`); the provider of its evidence is the registry the
    value was "added from". ``safe`` is set by the planner (``corrections.fill@1`` and the
    autofix gates); a safe correction never removes a value, never rests on a consolidation, a
    user value or a rule, and is either an ``autofix`` correction or a fill.
    """

    correction_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    record_id: str
    key: str | None
    diffs: tuple[FieldDiff, ...] = Field(min_length=1)
    mode: CorrectionMode
    state: ApprovalState = ApprovalState.PROPOSED
    reason: str = ""
    kind: CorrectionKind = CorrectionKind.FIX
    safe: bool = False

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
        if self.kind is CorrectionKind.FILL:
            if len(self.diffs) != 1:
                raise ValueError("a fill adds exactly one field")
            (d,) = self.diffs
            if d.op is not DiffOp.ADD:
                raise ValueError("a fill only adds a field the entry lacks")
            if d.basis not in (DiffBasis.IDENTIFIER_LOOKUP, DiffBasis.SEARCH_MATCH) or not d.evidence:
                raise ValueError("a fill takes its value from registry evidence")
            if d.evidence[0].provider not in REGISTRIES_OF_RECORD:
                raise ValueError("a fill takes its value from a registry of record, never an aggregator")
        if self.safe:
            if self.mode is not CorrectionMode.AUTOFIX and self.kind is not CorrectionKind.FILL:
                raise ValueError("a safe correction is an autofix correction or a fill")
            for d in self.diffs:
                if d.op is DiffOp.REMOVE:
                    raise ValueError("a safe correction never removes a value")
                if d.basis in (DiffBasis.CONSOLIDATION, DiffBasis.USER, DiffBasis.RULE):
                    raise ValueError("a safe correction takes its values from registry evidence")
                if d.field in IDENTITY_FIELDS and d.basis is not DiffBasis.IDENTIFIER_LOOKUP:
                    raise ValueError(
                        f"a safe correction of identity field {d.field!r} needs a lookup of an identifier "
                        "already in the entry"
                    )
        return self

    @property
    def added_from(self) -> str | None:
        """The registry a fill's value was added from (``None`` for a fix)."""
        if self.kind is not CorrectionKind.FILL:
            return None
        return self.diffs[0].evidence[0].provider
