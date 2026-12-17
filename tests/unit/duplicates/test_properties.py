"""Property tests for the duplicate engine:

* clustering is invariant under input order and edge order;
* no group contains a cannot-link pair (checked independently over every member pair);
* the migration map is acyclic and points to canonical keys;
* group ids depend only on the members.
"""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from citeproof.core.duplicates.clustering import cluster_records
from citeproof.core.duplicates.engine import DuplicateAnalysis, RecordFacts, analyze
from citeproof.core.duplicates.linkage import cannot_links, dup_record
from citeproof.model.duplicates import DuplicateGroup, PairDecision, normalize_key
from citeproof.model.record import BibRecord
from citeproof.pipeline.stages.normalize import entry_work_kind
from tests.unit.duplicates.helpers import DCFG, MCFG, records

pytestmark = pytest.mark.property

TITLES = [
    "Sparse Attention for Long Documents",
    "sparse attention for long documents.",
    "Sparse {A}ttention for Long Document",
    "Erratum: Sparse Attention for Long Documents",
    "Graph Partitioning at Scale",
    "Graph partitioning at scale (extended version)",
]
AUTHORS = ["Doe, Jane and Roe, Richard", "J. Doe and R. Roe", "Doe, J.", "Poe, Ann"]
YEARS = [None, 2019, 2020, 2021, 2024]
DOIS = [None, None, "10.1000/a", "10.1000/b", "https://doi.org/10.1000/A"]
ARXIV = [None, None, "2101.00001", "2101.00002v3"]
TYPES = ["article", "inproceedings", "misc"]
KEYS = ["k1", "k2", "k3", "K1", "k4", "k5", "k6"]

entry = st.fixed_dictionaries(
    {
        "key": st.sampled_from(KEYS),
        "type": st.sampled_from(TYPES),
        "title": st.sampled_from(TITLES),
        "author": st.sampled_from(AUTHORS),
        "year": st.sampled_from(YEARS),
        "doi": st.sampled_from(DOIS),
        "eprint": st.sampled_from(ARXIV),
        "venue": st.sampled_from([None, "TACL", "Transactions of the ACL"]),
        "pages": st.sampled_from([None, "1--20", "1-20", "5--9"]),
    }
)


def _bib(entries: list[dict[str, Any]]) -> str:
    out = []
    for e in entries:
        fields = [f"title = {{{e['title']}}}", f"author = {{{e['author']}}}"]
        if e["year"] is not None:
            fields.append(f"year = {{{e['year']}}}")
        if e["doi"] is not None:
            fields.append(f"doi = {{{e['doi']}}}")
        if e["eprint"] is not None:
            fields.append(f"eprint = {{{e['eprint']}}}")
            fields.append("archivePrefix = {arXiv}")
        if e["venue"] is not None:
            fields.append(("journal" if e["type"] == "article" else "booktitle") + f" = {{{e['venue']}}}")
        if e["pages"] is not None:
            fields.append(f"pages = {{{e['pages']}}}")
        out.append(f"@{e['type']}{{{e['key']},\n  " + ",\n  ".join(fields) + "\n}\n")
    return "\n".join(out)


def _facts(recs: tuple[BibRecord, ...], cited: dict[str, int]) -> dict[str, RecordFacts]:
    return {
        r.record_id: RecordFacts(
            work_kind=entry_work_kind(r),
            citation_count=cited.get(r.key or "", 0),
            file_order=("refs.bib", r.ordinal),
        )
        for r in recs
    }


def _analyze(recs: list[BibRecord], facts: dict[str, RecordFacts]) -> DuplicateAnalysis:
    return analyze(
        [recs],
        facts,
        config=DCFG,
        matching=MCFG,
        cited_known=True,
        tool_version="test",
        config_hash="0" * 64,
    )


def _dump(a: DuplicateAnalysis) -> bytes:
    parts = [
        *(g.export_json() for g in a.groups),
        *(li.export_json() for li in a.related),
        *(p.export_json() for p in a.pairs),
        a.migration_map.export_json() if a.migration_map else b"null",
        *(r.export_json() for r in a.renames),
    ]
    return b"|".join(parts)


bibs = st.lists(entry, min_size=2, max_size=7)
citations = st.dictionaries(st.sampled_from(KEYS), st.integers(min_value=0, max_value=3), max_size=4)


@settings(max_examples=60, deadline=None)
@given(entries=bibs, cited=citations, data=st.data())
def test_engine_is_invariant_under_input_order(
    entries: list[dict[str, Any]], cited: dict[str, int], data: st.DataObject
) -> None:
    recs = records(_bib(entries))
    facts = _facts(recs, cited)
    first = _analyze(list(recs), facts)
    permuted = data.draw(st.permutations(list(recs)))
    facts_permuted = dict(reversed(list(facts.items())))
    assert _dump(_analyze(permuted, facts_permuted)) == _dump(first)


@settings(max_examples=60, deadline=None)
@given(entries=bibs, cited=citations)
def test_groups_hold_no_cannot_link_pair_and_ids_depend_on_members(
    entries: list[dict[str, Any]], cited: dict[str, int]
) -> None:
    recs = records(_bib(entries))
    result = _analyze(list(recs), _facts(recs, cited))
    by_id = {r.record_id: dup_record(r, entry_work_kind(r)) for r in recs}
    for g in result.groups:
        ids = [m.record_id for m in g.members]
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                assert cannot_links(by_id[ids[i]], by_id[ids[j]], DCFG) == ()
        assert g.cannot_link_checked_all_pairs
        assert g.group_id == DuplicateGroup.compute_id(list(reversed(ids)))
        assert {p.cls.value for p in g.pairs} <= {"confirmed", "probable", "unrelated"}
    seen = [m.record_id for g in result.groups for m in g.members]
    assert len(seen) == len(set(seen))


@settings(max_examples=60, deadline=None)
@given(entries=bibs, cited=citations)
def test_migration_map_is_acyclic_and_points_to_canonical_keys(
    entries: list[dict[str, Any]], cited: dict[str, int]
) -> None:
    recs = records(_bib(entries))
    result = _analyze(list(recs), _facts(recs, cited))
    if result.migration_map is None:
        return
    mode = result.migration_map.key_comparison
    groups = {g.group_id: g for g in result.groups}
    froms = {normalize_key(m.from_key, mode) for m in result.migration_map.migrations}
    for m in result.migration_map.migrations:
        group = groups[m.group_id]
        canonical = next(x for x in group.members if x.record_id == group.canonical_record_id)
        assert m.to_key == canonical.key
        assert normalize_key(m.to_key, mode) not in froms
        assert m.from_record_id != group.canonical_record_id


edges = st.lists(
    st.tuples(
        st.sampled_from("ABCDEF"),
        st.sampled_from("ABCDEF"),
        st.sampled_from(["confirmed", "probable"]),
        st.integers(min_value=0, max_value=40000),
    ),
    max_size=12,
)
forbidden_pairs = st.sets(st.tuples(st.sampled_from("ABCDEF"), st.sampled_from("ABCDEF")), max_size=5)


@settings(max_examples=200, deadline=None)
@given(raw=edges, banned=forbidden_pairs, data=st.data())
def test_clustering_is_invariant_under_edge_and_record_order(
    raw: list[tuple[str, str, str, int]], banned: set[tuple[str, str]], data: st.DataObject
) -> None:
    decisions: dict[tuple[str, str], PairDecision] = {}
    for x, y, cls, w in raw:
        if x == y:
            continue
        a, b = sorted((x, y))
        decisions[(a, b)] = PairDecision.model_validate({"a": a, "b": b, "class": cls, "fs_weight": w})
    bans = {tuple(sorted(p)) for p in banned if p[0] != p[1]}

    def forbidden(x: str, y: str) -> tuple[str, ...]:
        return ("doi.conflict",) if tuple(sorted((x, y))) in bans else ()

    ids = list("ABCDEF")
    base = cluster_records(ids, list(decisions.values()), forbidden)
    shuffled_edges = data.draw(st.permutations(list(decisions.values())))
    shuffled_ids = data.draw(st.permutations(ids))
    again = cluster_records(shuffled_ids, shuffled_edges, forbidden)
    assert [(c.members, c.cls, c.edges, c.refusals) for c in again] == [
        (c.members, c.cls, c.edges, c.refusals) for c in base
    ]
    for c in base:
        for i in range(len(c.members)):
            for j in range(i + 1, len(c.members)):
                assert (c.members[i], c.members[j]) not in bans
