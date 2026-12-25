"""Benchmark v4: pool generation 4, the wider exclusion, the v4 build options and the
version-2 real-strings sampler.

Synthetic inputs only: no network, no committed v4 data is read here.
"""

from __future__ import annotations

import datetime
import json
import pathlib
import re
from typing import Any

import pytest
from citeproof_bench.generators.build import (
    AS_OF_BY_MAJOR,
    CORPUS_BY_MAJOR,
    SUITE_SEED_BY_MAJOR,
    BuildOptions,
    PasteBuildOptions,
    PasteBuildRefused,
    build_paste_track,
)
from citeproof_bench.generators.sources import realstrings
from citeproof_bench.generators.sources.fetch import FetchResult
from citeproof_bench.generators.sources.generation import (
    GENERATION_1,
    GENERATION_2,
    GENERATION_3,
    GENERATION_4,
    Exclusion,
    generation,
    gold_row_identity,
)
from citeproof_bench.generators.sourcing import run_source
from citeproof_bench.gold import GoldPasteDocument, load_gold
from citeproof_bench.pools import PoolAuthor, PoolFields, PoolWork, write_jsonl

# -- pool generation 4 ----------------------------------------------------------------------------


def test_generation_4_asks_other_queries_and_salts() -> None:
    assert generation(4) is GENERATION_4
    assert GENERATION_4.salt("pmc/doi") == "g4/pmc/doi"
    for earlier in (GENERATION_1, GENERATION_2, GENERATION_3):
        assert set(earlier.pmc_queries).isdisjoint(GENERATION_4.pmc_queries)
        assert set(earlier.physics_queries).isdisjoint(GENERATION_4.physics_queries)
        assert earlier.collaboration_query != GENERATION_4.collaboration_query
        assert {q for q, _d, _n in earlier.datacite_queries}.isdisjoint(
            q for q, _d, _n in GENERATION_4.datacite_queries
        )
        assert set(earlier.non_english_queries).isdisjoint(GENERATION_4.non_english_queries)
        assert earlier.non_english_years != GENERATION_4.non_english_years


def _work(work_id: str, title: str, doi: str | None = None) -> PoolWork:
    return PoolWork(
        work_id=work_id,
        domain="cs",
        work_kind="journal_article",
        identifiers={"doi": doi} if doi else {},
        registry="crossref",
        fields=PoolFields(entry_type="article", title=title, doi=doi),
        source_id="dblp-dump",
        source_record=work_id,
        licence="CC0-1.0",
        verifying_url="https://example.org/",
    )


def _gold_row(doi: str, title: str, *, real: bool = True, anchor: str | None = None) -> dict[str, Any]:
    return {
        "case_id": "R-test-001",
        "key": "k",
        "work_anchor": anchor or f"doi:{doi}",
        "gold_work": {"doi": doi},
        "gold_fields": {"title": title},
        "describes_real_work": real,
        # a field an older or newer schema has: the row is read without validation
        "unknown_field": 1,
    }


def test_gold_row_identity_mirrors_the_reference_identity() -> None:
    keys = gold_row_identity(_gold_row("10.9999/ABC", "A Title Of Some Length"))
    # the anchor is kept as written, the identifier is lowered, as in reference_identity
    assert keys == {"doi:10.9999/ABC", "doi:10.9999/abc", "title:a title of some length"}
    fake = gold_row_identity(_gold_row("10.9999/x", "Invented Title Of A Fake", real=False, anchor="gen:1"))
    assert fake == {"doi:10.9999/x"}


def test_exclusion_from_paths_reads_pools_corpora_doi_lists_and_fixtures(tmp_path: pathlib.Path) -> None:
    pools = tmp_path / "pools"
    write_jsonl(
        pools / "genuine" / "cs.jsonl", [_work("doi:10.9999/p", "A pool work title here", "10.9999/p")]
    )
    corpus = tmp_path / "corpus"
    (corpus / "gold").mkdir(parents=True)
    (corpus / "gold" / "references.jsonl").write_text(
        json.dumps(_gold_row("10.9999/g", "A gold work with a title")) + "\n", encoding="utf-8"
    )
    dois = tmp_path / "dois.txt"
    dois.write_text("# cited works of another set\n10.9999/L\n\nnot a doi\n", encoding="utf-8")
    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()
    (fixtures / "a.bib").write_text("@article{x, doi = {10.9999/f}}\n", encoding="utf-8")
    ex = Exclusion.from_paths(pools, corpus, dois, fixtures)
    assert ex.label == "in an earlier set"
    for doi in ("10.9999/p", "10.9999/g", "10.9999/l", "10.9999/f"):
        assert ex.hits(_work(f"doi:{doi}", "Some unrelated other title", doi)), doi
    assert ex.hits(_work("doi:10.9999/z", "A gold work with a title", "10.9999/z"))
    assert not ex.hits(_work("doi:10.9999/n", "A brand new work title", "10.9999/n"))
    with pytest.raises(FileNotFoundError):
        Exclusion.from_paths(tmp_path / "missing")


def test_generation_4_needs_every_earlier_pool_folder(tmp_path: pathlib.Path) -> None:
    corpus = tmp_path / "corpus"
    (corpus / "gold").mkdir(parents=True)
    (corpus / "gold" / "references.jsonl").write_text("", encoding="utf-8")
    pools = []
    for name in ("pools", "pools-v2"):
        write_jsonl(tmp_path / name / "genuine" / "cs.jsonl", [])
        pools.append(tmp_path / name)
    # three paths, but only two of them are pool folders
    with pytest.raises(ValueError, match="every earlier pool generation"):
        run_source(
            "datacite",
            tmp_path / "pools-v4",
            tmp_path / "raw",
            offline=True,
            pool_generation=4,
            exclude=[*pools, corpus],
        )


def test_v4_build_defaults() -> None:
    assert CORPUS_BY_MAJOR[4] == "corpus-v4"
    assert SUITE_SEED_BY_MAJOR[4] not in {SUITE_SEED_BY_MAJOR[n] for n in (1, 2, 3)}
    assert AS_OF_BY_MAJOR[4] > AS_OF_BY_MAJOR[3]
    options = BuildOptions(data=pathlib.Path("."), out=pathlib.Path("."), seed=1, version=4)
    assert options.case_offset == 400


def test_v4_paste_build_is_held_out_guarded(tmp_path: pathlib.Path) -> None:
    corpus = tmp_path / "corpus-v4"
    (corpus / "gold").mkdir(parents=True)
    (corpus / "manifest.json").write_text(json.dumps({"benchmark_major": 4}), encoding="utf-8")
    with pytest.raises(PasteBuildRefused, match="needs --freeze"):
        build_paste_track(
            PasteBuildOptions(corpus=corpus, out=tmp_path / "out", benchmark=4, splits=("test",))
        )
    freeze = tmp_path / "freeze.json"
    freeze.write_text(json.dumps({"corpus": "corpus-v4", "files": {}}), encoding="utf-8")
    with pytest.raises(PasteBuildRefused, match="test split only"):
        build_paste_track(
            PasteBuildOptions(
                corpus=corpus, out=tmp_path / "out", benchmark=4, splits=("dev",), freeze=freeze
            )
        )


# -- real strings, version 2 ----------------------------------------------------------------------


def _ref(citing: str, journal: str, doi: str, order: int, label: str = "acm") -> realstrings.RealRef:
    return realstrings.RealRef(
        citing_doi=citing,
        journal=journal,
        domain="cs",
        label=label,
        ref_key=f"k{order}",
        order=order,
        text=f"Doe J. 2019. Title number {order}. J. {order}. https://doi.org/{doi}",
        doi=doi,
        record=PoolFields(
            entry_type="article",
            title=f"Title number {order}",
            authors=(PoolAuthor(family="Doe", given="J"),),
            year=2019,
            container="J.",
            volume=str(order),
            doi=doi,
        ),
        registry="crossref",
        work_kind="journal_article",
    )


def test_version_2_samples_with_its_own_salts() -> None:
    v1, v2 = realstrings.SAMPLING_V1, realstrings.SAMPLING_V2
    assert v1.salt("real/day") == "real/day"
    assert v2.salt("real/day") == "v2/real/day"
    assert v2.generator != v1.generator
    days = {realstrings._day("10.1/x", y, v2) for y in v2.years}
    assert days != {realstrings._day("10.1/x", y, v1) for y in v1.years}


def test_select_lists_caps_labels_and_journals_and_drops_short_lists() -> None:
    sampling = realstrings.Sampling(
        generator="t",
        queries=(),
        years=(2020,),
        salt_prefix="t/",
        articles_per_query=1,
        min_list=3,
        max_list=10,
        lists_per_label=2,
        lists_per_journal=1,
        strip_rule="half",
    )
    refs = []
    # five articles of one label in five journals: two are kept
    for a in range(5):
        refs += [_ref(f"10.5/a{a}", f"issn:a{a}", f"10.7/a{a}-{i}", i, label="one") for i in range(1, 5)]
    # three articles of another label in one journal: one is kept
    for b in range(3):
        refs += [_ref(f"10.5/b{b}", "issn:b", f"10.7/b{b}-{i}", i, label="two") for i in range(1, 5)]
    # a list that is too short
    refs += [_ref("10.5/c", "issn:c", f"10.7/c-{i}", i, label="three") for i in range(1, 3)]
    lists = realstrings.select_lists(refs, sampling)
    labels = [lst[0].label for lst in lists]
    assert labels.count("one") == 2 and labels.count("two") == 1 and "three" not in labels
    assert all([r.order for r in lst] == sorted(r.order for r in lst) for lst in lists)
    assert lists == realstrings.select_lists(list(reversed(refs)), sampling)


@pytest.mark.parametrize("n", [1, 2, 7, 10, 33, 40])
def test_half_rule_strips_exactly_half_of_every_list(n: int) -> None:
    lst = [_ref("10.5/h", "issn:h", f"10.7/h{i}", i) for i in range(1, n + 1)]
    got = realstrings._stripped_half(lst)
    assert len(got) in (n // 2, n // 2 + 1) and (n % 2 == 1 or len(got) == n // 2)
    assert got == realstrings._stripped_half(list(lst))


def test_write_half_version_2_strips_half_and_records_the_generator(tmp_path: pathlib.Path) -> None:
    lst = [_ref("10.5/w", "issn:w", f"10.7777/w{i}", i) for i in range(1, 21)]
    manifest = realstrings.write_half(
        tmp_path, "test", [lst], case_prefix="RS2-test", split="test", sampling=realstrings.SAMPLING_V2
    )
    assert manifest["generator"] == realstrings.GENERATOR_V2
    assert manifest["counts"]["doi_stripped"] == 10
    docs = load_gold(tmp_path / "paste" / "gold" / "paste.jsonl", "paste")
    doc = docs[0]
    assert isinstance(doc, GoldPasteDocument) and doc.case_id == "RS2-test-001"
    assert sum(1 for e in doc.entries if e.noise == "nodoi") == 10
    assert all(e.doi_input is (e.noise == "clean") for e in doc.entries)


def test_excluded_real_strings_reads_citing_articles_journals_and_cited_works(tmp_path: pathlib.Path) -> None:
    folder = tmp_path / "real"
    (folder / "meta").mkdir(parents=True)
    rows = [{"citing_doi": "10.5/C", "cited_doi": "10.7/X", "journal": "issn:1234-5678"}]
    (folder / "meta" / "references.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8"
    )
    keys, journals = realstrings.excluded_real_strings([folder])
    assert keys == {"doi:10.5/c", "doi:10.7/x"}
    assert journals == frozenset({"issn:1234-5678"})
    with pytest.raises(FileNotFoundError):
        realstrings.excluded_real_strings([tmp_path / "nothing"])


class _StubFetcher:
    """Answers the one list query with fixed items; counts nothing else."""

    def __init__(self, items: list[dict[str, Any]]) -> None:
        self.body = json.dumps({"message": {"items": items}}).encode()

    def get(self, url: str) -> FetchResult:
        return FetchResult(url=url, status=200, body=self.body, from_cache=True)


def _item(doi: str, issn: str, cited: list[str]) -> dict[str, Any]:
    refs = [
        {
            "key": f"r{i}",
            "unstructured": f"Doe J. 2019. A cited work number {i}. J. {i}, 1-2.",
            "DOI": c,
            "doi-asserted-by": "publisher",
        }
        for i, c in enumerate(cited)
    ]
    return {"DOI": doi, "ISSN": [issn], "reference": refs}


def test_harvest_skips_excluded_citing_articles_and_journals(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Rec:
        def __init__(self, doi: str) -> None:
            self.fields = PoolFields(entry_type="article", title=f"Work {doi}", doi=doi)
            self.registry = "crossref"
            self.work_kind = "journal_article"

    monkeypatch.setattr(
        realstrings, "registration_agencies", lambda _f, dois: dict.fromkeys(dois, "Crossref")
    )
    monkeypatch.setattr(realstrings, "lookup", lambda _f, doi, _a: _Rec(doi))
    items = [
        _item("10.5/seen", "1111-1111", [f"10.7/s{i}" for i in range(12)]),
        _item("10.5/journal", "2222-2222", [f"10.7/j{i}" for i in range(12)]),
        _item("10.5/new", "3333-3333", [f"10.7/n{i}" for i in range(12)]),
    ]
    sampling = realstrings.Sampling(
        generator="t",
        queries=(("10.5", "cs", "x"),),
        years=(2020,),
        salt_prefix="t/",
        articles_per_query=3,
        min_list=10,
        max_list=40,
    )
    got = realstrings.harvest(
        _StubFetcher(items),  # type: ignore[arg-type]
        {"doi:10.5/seen", "doi:10.7/n0"},
        sampling,
        frozenset({"issn:2222-2222"}),
    )
    assert {r.citing_doi for r in got.refs} == {"10.5/new"}
    # an excluded cited work is dropped from the kept list
    assert len(got.refs) == 11 and "10.7/n0" not in {r.doi for r in got.refs}
    reasons = {reason for _x, reason in got.skipped}
    assert {"citing article is an excluded work", "citing journal of an excluded set"} <= reasons


class _UrlFetcher(_StubFetcher):
    def __init__(self) -> None:
        super().__init__([])
        self.urls: list[str] = []

    def get(self, url: str) -> FetchResult:
        self.urls.append(url)
        return super().get(url)


def test_query_window_is_one_day_in_version_1_and_a_month_in_version_2() -> None:
    for sampling, days in ((realstrings.SAMPLING_V1, 0), (realstrings.SAMPLING_V2, 30)):
        one = realstrings.Sampling(
            **{**sampling.__dict__, "queries": (("10.5", "cs", "x"),), "years": (2020,)}
        )
        f = _UrlFetcher()
        realstrings.harvest(f, set(), one)  # type: ignore[arg-type]
        m = re.search(r"from-pub-date:([\d-]+),until-pub-date:([\d-]+)", f.urls[0])
        assert m is not None
        start, end = (datetime.date.fromisoformat(x) for x in m.groups())
        assert (end - start).days == days
