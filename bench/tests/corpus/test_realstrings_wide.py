"""The wide real-strings sampler (``real-dev-2``): query plan, selection, DOI removal, output.

Synthetic inputs only: made-up DOIs under 10.9999/ and a fake fetcher, no network.
"""

from __future__ import annotations

import json
import pathlib
from collections import Counter
from typing import Any

from citeproof_bench.generators.sources import realstrings_wide as wide
from citeproof_bench.generators.sources.fetch import FetchResult
from citeproof_bench.gold import GoldPasteDocument, GoldReference, load_gold


def test_query_plan_covers_every_field_year_and_work_type_once() -> None:
    plan = wide.query_plan()
    assert len(plan) == len(set(plan))
    assert len(plan) == (2 * len(wide.FIELD_KEYWORDS) + len(wide.PUBLISHER_ROWS)) * len(wide.YEARS)
    assert {q.year for q in plan} == set(range(2000, 2027))
    kinds = Counter(q.kind for q in plan)
    assert set(kinds) == {"journal", "chapter", "publisher"}
    fields = {q.field for q in plan}
    for needed in ("humanities", "linguistics", "medicine", "physics", "engineering", "cs", "social"):
        assert needed in fields
    for q in plan:
        url = q.url
        assert "has-references:true" in url and f"from-pub-date:{q.start}" in url
        assert q.start.startswith(str(q.year)) and q.end.startswith(str(q.year)) and q.start <= q.end
        if q.kind == "chapter":
            assert "type:book-chapter" in url and q.start.endswith("-01-01")
        else:
            assert "type:journal-article" in url
        if q.kind == "publisher":
            assert f"prefix:{q.key}" in url and "query.container-title" not in url
        else:
            assert all(f"prefix:{p}" in url for p in wide.DEPOSITING_PREFIXES)
    # the plan is fixed: the same twice
    assert [q.url for q in plan] == [q.url for q in wide.query_plan()]


def test_stripped_keys_take_exactly_half_of_a_list_by_hash() -> None:
    for n in range(1, 31):
        cited = [f"10.9999/w{n}.{i}" for i in range(n)]
        got = wide.stripped_keys("10.9999/citing", cited)
        assert len(got) in (n // 2, n // 2 + 1) and got <= set(cited)
        if n % 2 == 0:
            assert len(got) == n // 2
        # order of the list does not matter, and the choice is the same every time
        assert got == wide.stripped_keys("10.9999/citing", list(reversed(cited)))
    # another citing work makes another choice
    cited = [f"10.9999/x{i}" for i in range(20)]
    assert wide.stripped_keys("10.9999/a", cited) != wide.stripped_keys("10.9999/b", cited)


def _wref(
    citing: str, order: int, *, fld: str = "physics", kind: str = "journal", doi: str = ""
) -> wide.WideRef:
    from citeproof_bench.pools import PoolAuthor, PoolFields

    doi = doi or f"10.9999/{citing.rsplit('/', 1)[-1]}.{order}"
    return wide.WideRef(
        citing_doi=citing,
        container="issn:0000-0000",
        container_title="Journal of Made-up Studies",
        publisher="Example Press",
        work_type="journal-article",
        year=2015,
        field=fld,
        query_kind=kind,
        ref_key=f"k{order}",
        order=order,
        text=f"Quorvak T, Ellisandre P (2011) Made-up title number {order}. J Madeup Stud {order}:1-9. "
        f"https://doi.org/{doi}",
        doi=doi,
        record=PoolFields(
            entry_type="article",
            title=f"Made-up title number {order}",
            authors=(PoolAuthor(family="Quorvak", given="T"), PoolAuthor(family="Ellisandre", given="P")),
            year=2011,
            container="Journal of Made-up Studies",
            volume=str(order),
            doi=doi,
        ),
        registry="crossref",
        work_kind="journal_article",
    )


def test_select_lists_takes_strata_in_turn_until_the_target() -> None:
    lists = [[_wref(f"10.9999/p{i}", j) for j in range(1, 11)] for i in range(10)]
    lists += [[_wref(f"10.9999/h{i}", j, fld="humanities") for j in range(1, 11)] for i in range(2)]
    chosen = wide.select_lists(lists, 40)
    assert sum(len(x) for x in chosen) == 40
    # the small stratum is not crowded out by the large one
    assert sum(1 for x in chosen if x[0].field == "humanities") == 2
    assert len(wide.select_lists(lists, 10_000)) == len(lists)
    assert wide.select_lists(lists, 40) == chosen


def test_exclusion_keys_from_a_corpus_folder_and_a_doi_file(tmp_path: pathlib.Path) -> None:
    gold = tmp_path / "corpus" / "gold"
    gold.mkdir(parents=True)
    row = {
        "gold_work": {"doi": "10.9999/Cited.1"},
        "work_anchor": "doi:10.9999/cited.1",
        "gold_fields": {"title": "A made-up registry title"},
        "provenance": {"source_record": "10.9999/Citing.7#b12"},
    }
    (gold / "references.jsonl").write_text(json.dumps(row) + "\n\n", encoding="utf-8")
    keys = wide.exclusion_keys(tmp_path / "corpus")
    assert {"doi:10.9999/cited.1", "doi:10.9999/citing.7", "title:a made up registry title"} <= keys
    dois = tmp_path / "dois.txt"
    dois.write_text("10.9999/one\nhttps://doi.org/10.9999/Two.\nnot a doi\n", encoding="utf-8")
    assert wide.exclusion_keys(dois) == {"doi:10.9999/one", "doi:10.9999/two"}
    (tmp_path / "empty").mkdir()
    assert wide.exclusion_keys(tmp_path / "empty") == set()


class _FakeFetcher:
    """Answers the list queries with prepared items and the gold batch with Crossref records."""

    def __init__(self, items: list[dict[str, Any]]) -> None:
        self.items = items
        self.urls: list[str] = []

    def get(self, url: str) -> FetchResult:
        self.urls.append(url)
        if "filter=doi:" in url:
            dois = [p.split(":", 1)[1] for p in url.split("filter=", 1)[1].split("&", 1)[0].split(",")]
            body = {"message": {"items": [self._record(d) for d in dois if not d.endswith(".gone")]}}
        elif url.startswith("https://doi.org/ra/"):
            body = [{"DOI": d, "status": "DOI does not exist"} for d in url.rsplit("/ra/", 1)[1].split(",")]
        elif (
            "until-pub-date:2000-" in url
            and "type:journal-article" in url
            and "query.container-title=history" in url
        ):
            body = {"message": {"items": self.items}}
        else:
            body = {"message": {"items": []}}
        return FetchResult(url, 200, json.dumps(body).encode(), False)

    @staticmethod
    def _record(doi: str) -> dict[str, Any]:
        return {
            "DOI": doi,
            "type": "journal-article",
            "title": [f"Record of {doi}"],
            "author": [{"family": "Quorvak", "given": "T"}],
            "issued": {"date-parts": [[2011]]},
            "container-title": ["Journal of Made-up Studies"],
        }


def _item(citing: str, n: int, *, issn: str = "0000-0001") -> dict[str, Any]:
    refs: list[dict[str, Any]] = []
    for i in range(1, n + 1):
        doi = f"10.9999/{citing.rsplit('/', 1)[-1]}.{i}"
        refs.append(
            {
                "key": f"{citing}_ref{i}",
                "unstructured": f"Quorvak T (2011) Made-up cited work {i}. J Madeup Stud 3:1-9",
                "DOI": doi,
                "doi-asserted-by": "publisher",
            }
        )
    # references the rules leave out: Crossref-matched DOI, no DOI, markup
    refs.append(
        {
            "unstructured": "Ellisandre P (2010) Matched later. J Madeup 1:2",
            "DOI": "10.9999/m",
            "doi-asserted-by": "crossref",
        }
    )
    refs.append({"unstructured": "Ellisandre P (2010) No DOI at all in this one. J Madeup 1:2"})
    refs.append(
        {
            "unstructured": "<i>Ellisandre</i> P (2010) Markup. J Madeup 1:2",
            "DOI": "10.9999/k",
            "doi-asserted-by": "publisher",
        }
    )
    return {
        "DOI": citing,
        "type": "journal-article",
        "ISSN": [issn],
        "container-title": ["Journal of Made-up Studies"],
        "publisher": "Example Press",
        "issued": {"date-parts": [[2000, 5]]},
        "reference": refs,
    }


def test_harvest_keeps_usable_references_drops_excluded_works_and_writes_valid_gold(
    tmp_path: pathlib.Path,
) -> None:
    items = [
        _item("10.9999/A1", 12),
        _item("10.9999/A2", 3),  # too few usable references
        _item("10.9999/A3", 10),  # excluded citing work
    ]
    items[0]["reference"][4]["DOI"] = "10.9999/a1.gone"  # no registry record: dropped
    fetcher = _FakeFetcher(items)
    plan = [q for q in wide.query_plan() if q.kind == "journal" and q.key == "history" and q.year == 2000]
    excluded = {"doi:10.9999/a3", "doi:10.9999/a1.2"}
    got = wide.harvest_wide(fetcher, excluded, plan)  # type: ignore[arg-type]
    assert {r.citing_doi for r in got.refs} == {"10.9999/a1"}
    dois = [r.doi for r in got.refs]
    assert "10.9999/a1.2" not in dois and "10.9999/a1.gone" not in dois and len(dois) == 10
    assert all(r.record is not None and r.field == "humanities" for r in got.refs)
    assert got.skipped["too few usable references"] >= 1
    manifest = wide.write_set(tmp_path, got.refs)
    refs = load_gold(tmp_path / "corpus" / "gold" / "references.jsonl", "reference")
    docs = load_gold(tmp_path / "paste" / "gold" / "paste.jsonl", "paste")
    assert len(refs) == 10 and len(docs) == 1
    doc = docs[0]
    assert isinstance(doc, GoldPasteDocument)
    assert all(isinstance(r, GoldReference) and r.gold_class == "genuine_clean" for r in refs)
    text = (tmp_path / "paste" / "cases" / doc.case_id / doc.file).read_text(encoding="utf-8")
    for e in doc.entries:
        assert text[e.start : e.end] == text.splitlines()[e.line - 1]
    assert sum(1 for e in doc.entries if e.noise == "nodoi") == 5  # exactly half
    meta = [json.loads(x) for x in (tmp_path / "meta" / "references.jsonl").read_text().splitlines()]
    assert {m["field"] for m in meta} == {"humanities"} and all(m["citing_year"] == 2000 for m in meta)
    # the deposited text is kept exactly
    assert all(m["original_text"].startswith("Quorvak T (2011) Made-up cited work") for m in meta)
    assert manifest["counts"]["references"] == 10 and manifest["counts"]["doi_stripped"] == 5
    assert manifest["counts"]["by_publisher"] == {"Example Press": [1, 10]}
    rd = [
        json.loads(x) for x in (tmp_path / "real-dev-input" / "example-press.jsonl").read_text().splitlines()
    ]
    assert len(rd) == 10 and rd[0]["record"]["authors"] == [{"family": "Quorvak"}]


def test_harvest_takes_one_list_per_query_and_caps_a_journal(tmp_path: pathlib.Path) -> None:
    items = [_item(f"10.9999/B{i}", 9) for i in range(6)]
    plan = [q for q in wide.query_plan() if q.kind == "journal" and q.key == "history" and q.year == 2000]
    got = wide.harvest_wide(_FakeFetcher(items), set(), plan * 5)  # type: ignore[arg-type]
    # the same query asked five times: one list each time, at most PER_CONTAINER from one journal
    assert len({r.citing_doi for r in got.refs}) == wide.PER_CONTAINER


def test_the_openalex_gap_variant_replays_the_gap_recording_strictly() -> None:
    from citeproof_bench.snapshots import PROFILES
    from citeproof_bench.variants import load_variants

    v = load_variants()["openalex-gap"]
    assert v.profile == "a5-gap-openalex" and v.strict and v.ablation is None and not v.overrides
    assert "providers.openalex.max_requests_per_run=0" in PROFILES[v.profile].settings


def test_a_release_without_a_public_recording_replays_under_its_own_profile(tmp_path: pathlib.Path) -> None:
    from citeproof_bench.runner import Release
    from citeproof_bench.variants import load_variants

    row = {
        "published": {"bundle": "published/a5-gap-openalex/p.cpsnap", "snapshot_id": "s1"},
        "recorded": {"bundle": "recorded/a5-gap-openalex/p.cpsnap", "snapshot_id": "s1", "result_hash": "h"},
        "reference_result_hash": {"fp": "h"},
    }
    recordings = {"a5-gap-openalex": {"settings": [], "partitions": {"P1": row}}}
    release = Release(tmp_path, {"recordings": recordings})
    variant = load_variants()["openalex-gap"]
    assert release.bundle(variant, "P1") == (tmp_path / "published/a5-gap-openalex/p.cpsnap", "s1")
    # the deposit's only recording is the reference its replays are checked against
    assert release.reference_profile() == "a5-gap-openalex"
    assert release.reference_hash("P1", "fp") == "h"
    assert release.reference_hash("P1", "other") is None
    assert release.recorded_bundle("P1") == (tmp_path / "recorded/a5-gap-openalex/p.cpsnap", "s1", "h")


def test_a_release_with_several_recordings_and_none_public_checks_no_hash(tmp_path: pathlib.Path) -> None:
    from citeproof_bench.runner import Release

    row = {"reference_result_hash": {"fp": "h"}, "recorded": None}
    recordings = {name: {"settings": [], "partitions": {"P1": row}} for name in ("a5-gap-openalex", "other")}
    release = Release(tmp_path, {"recordings": recordings})
    assert release.reference_profile() is None
    assert release.reference_hash("P1", "fp") is None


def test_the_exclusion_counts_a_pool_works_citing_work_from_version_1_1(tmp_path: pathlib.Path) -> None:
    from citeproof_bench.generators.sources.realstrings import excluded_identities
    from citeproof_bench.pools import CitingRecord, PoolFields, PoolWork

    fields = PoolFields(entry_type="article", title="A made-up pool title", doi="10.9999/pool.1")
    work = PoolWork(
        work_id="doi:10.9999/pool.1",
        domain="cs",
        work_kind="journal_article",
        identifiers={"doi": "10.9999/pool.1"},
        registry="crossref",
        fields=fields,
        source_id="crossref-refs",
        source_record="10.9999/Citing.3#b4",
        licence="CC-BY-4.0",
        verifying_url="https://example.org/",
        citing=CitingRecord(
            source_id="crossref-refs",
            citing_work="10.9999/Citing.3",
            ref_id="b4",
            licence="CC-BY-4.0",
            fields=fields,
        ),
    )
    folder = tmp_path / "data" / "pools" / "genuine"
    folder.mkdir(parents=True)
    (folder / "cs.jsonl").write_text(work.model_dump_json() + "\n", encoding="utf-8")
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    new = excluded_identities(tmp_path / "data", repo, ["pools"], [])
    old = excluded_identities(tmp_path / "data", repo, ["pools"], [], pool_citing_works=False)
    assert "10.9999/citing.3" in new and "10.9999/citing.3" not in old
    assert new - old == {"10.9999/citing.3"}
    assert wide.GENERATOR == "real-strings-wide@1.1" and wide.GENERATOR_V1_0 == "real-strings-wide@1.0"
