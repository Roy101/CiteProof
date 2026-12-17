"""Duplicate groups, pairwise linkage decisions, related-publication links, consolidation and keys.

Model (ARCHITECTURE.md section 23):

* A :class:`DuplicateGroup` is a MERGE cluster (class confirmed or probable) from
  constrained clustering. Its validator enforces the transitivity guarantee: no member
  pair inside a group may carry a cannot-link, the clustering attests that cannot-links
  were evaluated for EVERY member pair (not only blocked pairs), the canonical record is
  a member, and key migrations point to the canonical key.
* Related publications (preprint -> published, conference -> journal extension, erratum,
  retraction notice) are never merged. They are pairwise :class:`RelatedLink` edges
  between records or groups, so chains (preprint -> conference -> journal) and a group
  that is also related to another group are representable.
* Identical citation keys: two entries with the same key that are the same publication
  form an ordinary group (no migration needed: citations already use that key). Two
  entries with the same key that are DIFFERENT publications get a :class:`KeyRename`
  proposal (``key`` -> ``key_2``) and never a merge.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from citeproof.model.base import CPModel, Millibits, SortedStrs, canonical_dumps, sha256_hex
from citeproof.model.correction import FieldDiff
from citeproof.model.enums import DuplicateClass, RelatedKind
from citeproof.model.evidence import EvidenceRef
from citeproof.model.matching import FieldComparison

__all__ = [
    "ConsolidatedField",
    "DuplicateGroup",
    "GroupMember",
    "KeyComparison",
    "KeyMigration",
    "KeyMigrationMap",
    "KeyRename",
    "PairDecision",
    "RelatedLink",
    "normalize_key",
]

#: bibtex compares citation keys case-insensitively; biber compares them exactly.
KeyComparison = Literal["bibtex_casefold", "biber_exact"]


def normalize_key(key: str, mode: KeyComparison) -> str:
    return key.casefold() if mode == "bibtex_casefold" else key


class PairDecision(CPModel):
    """Classification of one candidate pair (a < b by record_id)."""

    a: str
    b: str
    cls: DuplicateClass = Field(alias="class")
    related_kind: RelatedKind | None = None
    rule_ids: SortedStrs = ()
    comparisons: tuple[FieldComparison, ...] = ()
    fs_weight: Millibits | None = None
    cannot_links: SortedStrs = Field(
        default=(), description="Violated cannot-link constraints, e.g. 'doi.conflict'."
    )
    diagnostics: SortedStrs = Field(
        default=(), description="e.g. 'identifier-conflict' (metadata match, DOIs differ)."
    )
    evidence: tuple[EvidenceRef, ...] = ()

    @model_validator(mode="after")
    def _shape(self) -> PairDecision:
        if self.a >= self.b:
            raise ValueError("pair must be ordered a < b")
        if (self.cls is DuplicateClass.RELATED) != (self.related_kind is not None):
            raise ValueError("related_kind is required iff class is 'related'")
        if self.cannot_links and self.cls in (DuplicateClass.CONFIRMED, DuplicateClass.PROBABLE):
            raise ValueError("pairs violating a cannot-link constraint can never be duplicates")
        return self


class GroupMember(CPModel):
    record_id: str
    key: str | None
    logical_key: str
    raw_text: str = Field(description="Original bibliographic record as written.")
    citation_count: int | None = Field(
        default=None, ge=0, description="\\cite uses in .tex; None if unknown."
    )


class ConsolidatedField(CPModel):
    field: str
    value: str | None
    source: str = Field(description="'entry:<key>' or '<provider>:<id>@<snapshot>'.")
    rule: str
    conflicts: tuple[str, ...] = Field(
        default=(), description="Other members' differing values (reported, not lost)."
    )


class KeyMigration(CPModel):
    """``from`` -> ``to`` for one non-canonical member. ``to`` is the canonical member's key."""

    from_key: str = Field(alias="from")
    to_key: str = Field(alias="to")
    from_record_id: str
    group_id: str
    cls: DuplicateClass = Field(alias="class")
    key_comparison: KeyComparison = "bibtex_casefold"
    evidence: tuple[EvidenceRef, ...] = ()

    @model_validator(mode="after")
    def _no_self(self) -> KeyMigration:
        cmp = self.key_comparison
        if normalize_key(self.from_key, cmp) == normalize_key(self.to_key, cmp):
            raise ValueError("migration from a key to itself (under the backend's key comparison)")
        if self.cls not in (DuplicateClass.CONFIRMED, DuplicateClass.PROBABLE):
            raise ValueError("only confirmed/probable duplicates migrate keys; related publications never do")
        return self


class KeyRename(CPModel):
    """Identical citation keys on DIFFERENT publications: propose renaming the later entry."""

    record_id: str
    from_key: str
    to_key: str
    reason: Literal["identical_key_distinct_publications"] = "identical_key_distinct_publications"
    key_comparison: KeyComparison = "bibtex_casefold"

    @model_validator(mode="after")
    def _differs(self) -> KeyRename:
        cmp = self.key_comparison
        if normalize_key(self.from_key, cmp) == normalize_key(self.to_key, cmp):
            raise ValueError("a rename must produce a different key")
        return self


class RelatedLink(CPModel):
    """A pairwise relation between two records (or groups, as 'group:<id>'); never a merge."""

    a: str = Field(description="record_id or 'group:<group_id>'; a < b")
    b: str
    kind: RelatedKind
    direction: Literal["a_to_b", "b_to_a"] = Field(
        description="e.g. preprint_of a_to_b: a is the preprint of b."
    )
    rule_ids: SortedStrs = ()
    evidence: tuple[EvidenceRef, ...] = ()

    @model_validator(mode="after")
    def _ordered(self) -> RelatedLink:
        if self.a >= self.b:
            raise ValueError("related link must be ordered a < b")
        return self


class DuplicateGroup(CPModel):
    """A merge cluster from constrained clustering (confirmed or probable)."""

    group_id: str = Field(description="DuplicateGroup.compute_id(member record_ids).")
    cls: DuplicateClass = Field(alias="class")
    members: tuple[GroupMember, ...] = Field(min_length=2)
    pairs: tuple[PairDecision, ...] = ()
    cannot_link_checked_all_pairs: bool = Field(
        description="Clustering evaluated the cannot-link predicates for EVERY member pair at merge "
        "time, independently of blocking."
    )
    triggered_rule_ids: SortedStrs = ()
    canonical_record_id: str
    canonical_reason: tuple[str, ...] = Field(
        default=(), description="Tie-break steps that selected the canonical."
    )
    consolidation: tuple[ConsolidatedField, ...] = ()
    proposed_diffs: tuple[FieldDiff, ...] = ()
    key_migrations: tuple[KeyMigration, ...] = ()
    refused_merges: tuple[str, ...] = Field(
        default=(), description="Merges refused by cannot-link, with reason."
    )

    @staticmethod
    def compute_id(record_ids: tuple[str, ...] | list[str]) -> str:
        return sha256_hex(canonical_dumps({"v": 1, "members": sorted(record_ids)}))

    @model_validator(mode="after")
    def _shape(self) -> DuplicateGroup:
        if self.cls not in (DuplicateClass.CONFIRMED, DuplicateClass.PROBABLE):
            raise ValueError("groups are merge clusters; related publications are RelatedLinks")
        ids = [m.record_id for m in self.members]
        if ids != sorted(ids) or len(set(ids)) != len(ids):
            raise ValueError("members must be unique and sorted by record_id")
        if self.group_id != self.compute_id(ids):
            raise ValueError("group_id must equal DuplicateGroup.compute_id(member record_ids)")
        member_set = set(ids)
        if self.canonical_record_id not in member_set:
            raise ValueError("canonical_record_id must be a member")
        if not self.cannot_link_checked_all_pairs:
            raise ValueError("merge groups require cannot-link checks over all member pairs")
        for p in self.pairs:
            if p.a not in member_set or p.b not in member_set:
                raise ValueError(f"pair ({p.a}, {p.b}) references a non-member")
            if p.cannot_links:
                raise ValueError(f"pair ({p.a}, {p.b}) violates a cannot-link inside a merge group")
        canonical = next(m for m in self.members if m.record_id == self.canonical_record_id)
        by_id = {m.record_id: m for m in self.members}
        for km in self.key_migrations:
            if km.group_id != self.group_id:
                raise ValueError("key migration belongs to another group")
            if canonical.key is None or km.to_key != canonical.key:
                raise ValueError("key migrations must point to the canonical member's key")
            src = by_id.get(km.from_record_id)
            if src is None or src.key != km.from_key or km.from_record_id == self.canonical_record_id:
                raise ValueError("key migrations must start from a non-canonical member's own key")
        return self


class KeyMigrationMap(CPModel):
    """Exported artifact; chains are flattened (A->B, B->C => A->C), cycles are an error."""

    tool_version: str
    config_hash: str
    snapshot_id: str | None
    key_comparison: KeyComparison = "bibtex_casefold"
    migrations: tuple[KeyMigration, ...]

    @model_validator(mode="after")
    def _flat(self) -> KeyMigrationMap:
        norm = self.key_comparison
        froms = [normalize_key(m.from_key, norm) for m in self.migrations]
        if len(set(froms)) != len(froms):
            raise ValueError("a key may migrate to only one target")
        from_set = set(froms)
        if any(normalize_key(m.to_key, norm) in from_set for m in self.migrations):
            raise ValueError("migration chains must be flattened")
        if any(m.key_comparison != norm for m in self.migrations):
            raise ValueError("all migrations must use the map's key comparison")
        if froms != sorted(froms):
            raise ValueError("migrations must be sorted by (normalized) from key")
        return self
