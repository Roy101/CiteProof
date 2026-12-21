"""The duplicate engine: blocking -> pair classification -> constrained clustering -> canonical
entry, consolidation, related links, key migration map and identical-key renames
(ARCHITECTURE.md section 23; docs/research/11).

:func:`populations` decides which records are compared with each other: the ``.bib`` entries of
all bibliography files together when there are any (a project may hold one publication in two
files); otherwise each artifact's keyed renderings (``.bbl`` items, ``thebibliography``) or
PDF references on their own. Records of different representations of the same bibliography
are linked by the alignment stage, never grouped as duplicates.

:func:`analyze` runs the engine over the populations. Records are processed in record-id
order, every collection it returns is sorted, and pair decisions are cached per pair, so the
result is a pure function of the records, their evidence and the configuration. Entries are
never deleted: groups, links, migrations and renames are proposals.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final

from citeproof.config.models import DuplicatesConfig, MatchingConfig
from citeproof.core.duplicates.blocking import candidate_pairs
from citeproof.core.duplicates.canonical import COMPLETENESS_FIELDS, CanonicalCandidate, select_canonical
from citeproof.core.duplicates.clustering import Ambiguity, Cluster, all_pairs
from citeproof.core.duplicates.clustering import cluster as cluster_population
from citeproof.core.duplicates.consolidate import consolidate
from citeproof.core.duplicates.linkage import (
    ID_DISJOINT,
    IDENTIFIER_CONFLICT,
    SHARED_ID_CONFLICT,
    DupRecord,
    PairOutcome,
    cannot_links,
    classify,
    display_key,
    dup_record,
)
from citeproof.core.duplicates.migration import ambiguous_keys, build_map, group_migrations, key_renames
from citeproof.core.duplicates.relations import RecordEvidence
from citeproof.core.normalize.venues import VenueIndex
from citeproof.model.citation import CitationOccurrence
from citeproof.model.document import Document
from citeproof.model.duplicates import (
    DuplicateGroup,
    GroupMember,
    KeyComparison,
    KeyMigration,
    KeyMigrationMap,
    KeyRename,
    PairDecision,
    RelatedLink,
    normalize_key,
)
from citeproof.model.enums import (
    DuplicateClass,
    InputFormat,
    RecordSourceFormat,
    RelatedKind,
    Verdict,
    WorkKind,
)
from citeproof.model.evidence import EvidenceRef
from citeproof.model.record import BibRecord, record_sort_key

__all__ = [
    "CITED_TWICE_RULE",
    "CONFIRMED_RULE",
    "NON_CANONICAL_CITED_RULE",
    "PROBABLE_RULE",
    "DuplicateAnalysis",
    "RecordFacts",
    "analyze",
    "citation_counts",
    "key_comparison_for",
    "populations",
]

CONFIRMED_RULE: Final = "CP-DUP-001"
PROBABLE_RULE: Final = "CP-DUP-002"
NON_CANONICAL_CITED_RULE: Final = "CP-DUP-003"
CITED_TWICE_RULE: Final = "CP-DUP-004"

_SOURCES: Final = frozenset({RecordSourceFormat.BIBTEX_ENTRY, RecordSourceFormat.BIBLATEX_ENTRY})
_VERIFIED: Final = frozenset({Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS})


@dataclass(frozen=True, slots=True)
class RecordFacts:
    """Per-record inputs of the engine besides the record itself."""

    work_kind: WorkKind = WorkKind.UNKNOWN
    evidence: RecordEvidence | None = None
    verdict: Verdict | None = None
    citation_count: int | None = None
    file_order: tuple[str, int] = ("", 0)


@dataclass(frozen=True, slots=True)
class DuplicateAnalysis:
    """Everything the engine found (all collections sorted).

    ``pairs`` are the reportable pair decisions (every decision that is not ``unrelated``,
    carries a cannot-link, or reaches ``duplicates.lower``), sorted by ``(a, b)``;
    ``near_duplicates`` are the decisions separated only by conflicting identifiers
    (diagnostic ``identifier-conflict``, rule CP-DUP-008) or sharing an identifier their
    metadata contradict (diagnostic ``shared-identifier-conflict``, rule CP-DUP-009).
    """

    groups: tuple[DuplicateGroup, ...] = ()
    related: tuple[RelatedLink, ...] = ()
    pairs: tuple[PairDecision, ...] = ()
    near_duplicates: tuple[PairDecision, ...] = ()
    migration_map: KeyMigrationMap | None = None
    renames: tuple[KeyRename, ...] = ()
    refused_merges: tuple[str, ...] = field(default=())


# -- inputs --------------------------------------------------------------------------------------


def populations(document: Document) -> tuple[tuple[BibRecord, ...], ...]:
    """The record populations compared for duplicates (see the module docstring)."""
    sources = tuple(r for r in document.records if r.source_format in _SOURCES)
    if sources:
        return (sources,)
    by_artifact: dict[str, list[BibRecord]] = {}
    for r in document.records:
        by_artifact.setdefault(r.artifact_id, []).append(r)
    return tuple(tuple(by_artifact[a]) for a in sorted(by_artifact) if len(by_artifact[a]) > 1)


def key_comparison_for(document: Document) -> KeyComparison:
    """``biber_exact`` when the project uses biber (a ``.bcf``, a biblatex ``.bbl`` or biblatex
    entries), else ``bibtex_casefold``."""
    if any(a.format is InputFormat.BCF for a in document.artifacts):
        return "biber_exact"
    biber_formats = (RecordSourceFormat.BIBLATEX_ENTRY, RecordSourceFormat.BIBLATEX_BBL_ENTRY)
    if any(r.source_format in biber_formats for r in document.records):
        return "biber_exact"
    return "bibtex_casefold"


def citation_counts(citations: Sequence[CitationOccurrence]) -> dict[str, int]:
    """``\\cite`` uses per record id (occurrences that resolve to the record)."""
    counts: dict[str, int] = {}
    for c in citations:
        for rid in sorted(set(c.resolved_record_ids)):
            counts[rid] = counts.get(rid, 0) + 1
    return counts


# -- engine --------------------------------------------------------------------------------------


@dataclass
class _Population:
    records: dict[str, BibRecord]
    dups: dict[str, DupRecord]
    cfg: DuplicatesConfig
    mcfg: MatchingConfig
    venue_index: VenueIndex | None
    cache: dict[tuple[str, str], PairOutcome] = field(default_factory=dict)
    id_index: dict[str, set[str]] = field(default_factory=dict)

    def outcome(self, x: str, y: str) -> PairOutcome:
        pair = (x, y) if x < y else (y, x)
        hit = self.cache.get(pair)
        if hit is None:
            hit = classify(
                self.dups[pair[0]],
                self.dups[pair[1]],
                self.cfg,
                self.mcfg,
                venue_index=self.venue_index,
                identifier_bridge=self.identifier_bridge(*pair),
            )
            self.cache[pair] = hit
        return hit

    def _holders(self, rid: str) -> set[str]:
        """Records (other than ``rid``) that share an identifier with ``rid``."""
        if not self.id_index:
            for other, d in self.dups.items():
                for k in d.id_keys:
                    self.id_index.setdefault(k, set()).add(other)
        out: set[str] = set()
        for k in self.dups[rid].id_keys:
            out.update(self.id_index.get(k, ()))
        out.discard(rid)
        return out

    def identifier_bridge(self, x: str, y: str) -> bool:
        """Some third record of the population shares an identifier with ``x`` and one with ``y``."""
        if not self.dups[x].id_keys or not self.dups[y].id_keys:
            return False
        return bool((self._holders(x) & self._holders(y)) - {x, y})

    def forbidden(self, x: str, y: str) -> tuple[str, ...]:
        bridge = self.identifier_bridge(x, y)
        reasons = set(cannot_links(self.dups[x], self.dups[y], self.cfg, identifier_bridge=bridge))
        decision = self.outcome(x, y).decision
        if decision.cls is DuplicateClass.CONFIRMED:
            # A registry 'is-identical-to' relation ties identifiers of different kinds together.
            reasons.discard(ID_DISJOINT)
        # Metadata vetoes and identifiers contradicted by the metadata (linkage rule 4).
        reasons.update(decision.cannot_links)
        if decision.cls is DuplicateClass.RELATED and decision.related_kind is not None:
            reasons.add(f"related:{decision.related_kind.value}")
        return tuple(sorted(reasons))


def _completeness(record: BibRecord) -> int:
    fields = record.effective_fields()

    def present(name: str) -> bool:
        fv = fields.get(name)
        if fv is None:
            return False
        text = fv.value if fv.value is not None else fv.raw
        return bool(text and text.strip())

    return sum(1 for group in COMPLETENESS_FIELDS if any(present(n) for n in group))


def _refusal_text(
    pop: _Population, a: str, b: str, violations: Sequence[tuple[str, str, tuple[str, ...]]]
) -> str:
    # Display keys are sorted so the text does not depend on the record ids (file positions).
    parts = sorted(
        "/".join(sorted((display_key(pop.dups[x]), display_key(pop.dups[y])))) + f": {','.join(r)}"
        for x, y, r in violations
    )
    pair = " ~ ".join(sorted((display_key(pop.dups[a]), display_key(pop.dups[b]))))
    return f"merge {pair} refused (cannot-link {'; '.join(parts)})"


def _ambiguity_text(pop: _Population, amb: Ambiguity) -> str:
    # Display keys are sorted so the text does not depend on the record ids (file positions).
    who = ", ".join(sorted(display_key(pop.dups[x]) for x in amb.members))
    candidates = " / ".join(
        sorted("+".join(sorted(display_key(pop.dups[x]) for x in group)) for group in amb.candidates)
    )
    parts = sorted(
        "/".join(sorted((display_key(pop.dups[x]), display_key(pop.dups[y])))) + f": {','.join(r)}"
        for x, y, r in amb.violations
    )
    return (
        f"merge of {who} left undecided: it matches {candidates} equally well and they cannot be "
        f"merged (cannot-link {'; '.join(parts)})"
    )


def _tie_keys(records: Sequence[BibRecord], dups: Mapping[str, DupRecord]) -> dict[str, str]:
    """Content-derived identities that order equally strong merge edges (never record ids,
    which follow the position of an entry in its file)."""
    return {r.record_id: f"{dups[r.record_id].logical_key}\x00{r.raw_text}" for r in records}


def _group(
    pop: _Population,
    cluster: Cluster,
    facts: Mapping[str, RecordFacts],
    *,
    cited_known: bool,
    mode: KeyComparison,
) -> tuple[DuplicateGroup, list[BibRecord]]:
    """The group of a cluster (without key migrations) and its members in canonical order."""
    ids = list(cluster.members)
    candidates = []
    for rid in ids:
        rec = pop.records[rid]
        f = facts.get(rid, RecordFacts())
        dup = pop.dups[rid]
        candidates.append(
            CanonicalCandidate(
                record_id=rid,
                key=rec.key,
                citation_count=f.citation_count if cited_known else None,
                verified_doi=bool(dup.dois) and f.verdict in _VERIFIED,
                published=not dup.is_preprint,
                completeness=_completeness(rec),
                file_order=f.file_order,
            )
        )
    canonical_id, reason = select_canonical(candidates, prefer_most_cited=pop.cfg.prefer_most_cited_key)
    ranked = sorted(
        (c for c in candidates if c.record_id != canonical_id),
        key=lambda c: (
            -(c.citation_count or 0),
            0 if c.verified_doi else 1,
            0 if c.published else 1,
            -c.completeness,
            c.file_order,
            c.record_id,
        ),
    )
    others = [pop.records[c.record_id] for c in ranked]
    canonical = pop.records[canonical_id]
    rule_id = CONFIRMED_RULE if cluster.cls is DuplicateClass.CONFIRMED else PROBABLE_RULE
    fields, diffs = consolidate(
        canonical,
        others,
        rule_id=rule_id,
        ids_alias=pop.cfg.use_biblatex_ids_alias and mode == "biber_exact",
    )
    members = tuple(
        GroupMember(
            record_id=rid,
            key=pop.records[rid].key,
            logical_key=pop.dups[rid].logical_key,
            raw_text=pop.records[rid].raw_text,
            citation_count=facts.get(rid, RecordFacts()).citation_count if cited_known else None,
        )
        for rid in ids
    )
    pairs = tuple(pop.outcome(x, y).decision for x, y in all_pairs(ids))
    triggered = {rule_id}
    if cited_known:
        cited = [m for m in members if (m.citation_count or 0) > 0]
        if len(cited) > 1:
            triggered.add(CITED_TWICE_RULE)
        canon_key = canonical.key
        if any(
            m.record_id != canonical_id
            and m.key is not None
            and canon_key is not None
            and normalize_key(m.key, mode) != normalize_key(canon_key, mode)
            for m in cited
        ):
            triggered.add(NON_CANONICAL_CITED_RULE)
    refused = tuple(
        sorted(
            {_refusal_text(pop, r.a, r.b, r.violations) for r in cluster.refusals}
            | {_ambiguity_text(pop, a) for a in cluster.ambiguities}
        )
    )
    group = DuplicateGroup.model_validate(
        {
            "group_id": DuplicateGroup.compute_id(ids),
            "class": cluster.cls,
            "members": members,
            "pairs": pairs,
            "cannot_link_checked_all_pairs": True,
            "triggered_rule_ids": tuple(sorted(triggered)),
            "canonical_record_id": canonical_id,
            "canonical_reason": reason,
            "consolidation": fields,
            "proposed_diffs": diffs,
            "refused_merges": refused,
        }
    )
    return group, [canonical, *others]


def _with_migrations(group: DuplicateGroup, migrations: tuple[KeyMigration, ...]) -> DuplicateGroup:
    if not migrations:
        return group
    data = {name: getattr(group, name) for name in DuplicateGroup.model_fields}
    data["key_migrations"] = migrations
    return DuplicateGroup.model_validate(data)


def _edge_evidence(group: DuplicateGroup) -> tuple[EvidenceRef, ...]:
    refs = {(r.evidence_id, r.provider, r.json_paths): r for p in group.pairs for r in p.evidence}
    return tuple(refs[k] for k in sorted(refs))


def _related_links(decisions: Sequence[PairOutcome], side_of: Mapping[str, str]) -> tuple[RelatedLink, ...]:
    merged: dict[
        tuple[str, str, RelatedKind],
        tuple[str, set[str], dict[tuple[str, str, tuple[str, ...]], EvidenceRef]],
    ] = {}
    for outcome in decisions:
        d = outcome.decision
        if d.cls is not DuplicateClass.RELATED or d.related_kind is None or outcome.source is None:
            continue
        target = d.b if outcome.source == d.a else d.a
        src_side, dst_side = side_of.get(outcome.source, outcome.source), side_of.get(target, target)
        if src_side == dst_side:
            continue
        a, b = sorted((src_side, dst_side))
        direction = "a_to_b" if src_side == a else "b_to_a"
        k = (a, b, d.related_kind)
        if k not in merged:
            merged[k] = (direction, set(), {})
        entry = merged[k]
        if entry[0] != direction:
            # Opposite directions for the same pair of sides: keep the first (in pair order).
            continue
        entry[1].update(d.rule_ids)
        for r in d.evidence:
            entry[2][(r.evidence_id, r.provider, r.json_paths)] = r
    links = [
        RelatedLink(
            a=a,
            b=b,
            kind=kind,
            direction="a_to_b" if direction == "a_to_b" else "b_to_a",
            rule_ids=tuple(sorted(rules)),
            evidence=tuple(refs[x] for x in sorted(refs)),
        )
        for (a, b, kind), (direction, rules, refs) in merged.items()
    ]
    return tuple(sorted(links, key=lambda li: (li.a, li.b, li.kind.value)))


def _reportable(d: PairDecision, lower: int) -> bool:
    return d.cls is not DuplicateClass.UNRELATED or bool(d.cannot_links) or (d.fs_weight or 0) >= lower


def analyze(
    groups_of_records: Sequence[Sequence[BibRecord]],
    facts: Mapping[str, RecordFacts],
    *,
    config: DuplicatesConfig,
    matching: MatchingConfig,
    venue_index: VenueIndex | None = None,
    key_comparison: KeyComparison = "bibtex_casefold",
    cited_known: bool = False,
    tool_version: str,
    config_hash: str,
    snapshot_id: str | None = None,
) -> DuplicateAnalysis:
    """Run the duplicate engine over the record populations ``groups_of_records``."""
    mode = key_comparison
    all_groups: list[DuplicateGroup] = []
    all_related: list[RelatedLink] = []
    all_pairs_out: dict[tuple[str, str], PairDecision] = {}
    renames: list[KeyRename] = []
    migrations: list[KeyMigration] = []
    refused: set[str] = set()
    every_record: list[BibRecord] = []

    for population in groups_of_records:
        records = sorted(population, key=lambda r: r.record_id)
        if len(records) < 2:
            every_record.extend(records)
            continue
        every_record.extend(records)
        dups = {
            r.record_id: dup_record(
                r,
                facts.get(r.record_id, RecordFacts()).work_kind,
                facts.get(r.record_id, RecordFacts()).evidence,
            )
            for r in records
        }
        pop = _Population(
            records={r.record_id: r for r in records},
            dups=dups,
            cfg=config,
            mcfg=matching,
            venue_index=venue_index,
        )
        ordered = [dups[r.record_id] for r in records]
        outcomes: list[PairOutcome] = []
        for i, j in candidate_pairs(ordered):
            outcomes.append(pop.outcome(ordered[i].record_id, ordered[j].record_id))
        clustered = cluster_population(
            dups, (o.decision for o in outcomes), pop.forbidden, tie_keys=_tie_keys(records, dups)
        )
        clusters = clustered.clusters
        refused.update(_ambiguity_text(pop, a) for a in clustered.ambiguities)

        population_groups: list[DuplicateGroup] = []
        for cluster in clusters:
            group, _ = _group(pop, cluster, facts, cited_known=cited_known, mode=mode)
            population_groups.append(group)
            for r in cluster.refusals:
                refused.add(_refusal_text(pop, r.a, r.b, r.violations))
        excluded = ambiguous_keys(population_groups, records, mode)
        for group in population_groups:
            moves = group_migrations(group, mode, excluded=excluded, evidence=_edge_evidence(group))
            migrations.extend(moves)
            all_groups.append(_with_migrations(group, moves))

        side_of = {m.record_id: f"group:{g.group_id}" for g in population_groups for m in g.members}
        all_related.extend(_related_links(outcomes, side_of))
        for o in outcomes:
            if _reportable(o.decision, config.lower):
                all_pairs_out[(o.decision.a, o.decision.b)] = o.decision
        for g in population_groups:
            for p in g.pairs:
                all_pairs_out[(p.a, p.b)] = p

        member_of = {m.record_id: g.group_id for g in population_groups for m in g.members}
        same: dict[tuple[str, str], bool] = {}
        for x, y in all_pairs([r.record_id for r in records if r.key]):
            kx, ky = pop.records[x].key, pop.records[y].key
            if kx is None or ky is None or normalize_key(kx, mode) != normalize_key(ky, mode):
                continue
            same[(x, y)] = x in member_of and member_of.get(x) == member_of.get(y)
        in_input_order = sorted(
            records, key=lambda r: (facts.get(r.record_id, RecordFacts()).file_order, r.record_id)
        )
        renames.extend(key_renames(in_input_order, same, mode))

    pairs = tuple(all_pairs_out[k] for k in sorted(all_pairs_out))
    return DuplicateAnalysis(
        groups=tuple(sorted(all_groups, key=lambda g: g.group_id)),
        related=tuple(sorted(all_related, key=lambda li: (li.a, li.b, li.kind.value))),
        pairs=pairs,
        near_duplicates=tuple(
            p for p in pairs if IDENTIFIER_CONFLICT in p.diagnostics or SHARED_ID_CONFLICT in p.diagnostics
        ),
        migration_map=build_map(
            migrations, tool_version=tool_version, config_hash=config_hash, snapshot_id=snapshot_id, mode=mode
        ),
        renames=tuple(sorted(renames, key=lambda k: record_sort_key(k.record_id))),
        refused_merges=tuple(sorted(refused)),
    )
