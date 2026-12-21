"""Benchmark v3: pool generation 3, the v3 build options and the real-strings sampler.

Synthetic inputs only: no network, no committed v3 data is read here.
"""

from __future__ import annotations

import json
import pathlib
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
from citeproof_bench.generators.sources.generation import (
    GENERATION_1,
    GENERATION_2,
    GENERATION_3,
    Exclusion,
    generation,
)
from citeproof_bench.generators.sourcing import run_source
from citeproof_bench.gold import GoldPasteDocument, GoldReference, load_gold
from citeproof_bench.pools import PoolAuthor, PoolFields, PoolWork, write_jsonl

# -- pool generation 3 ----------------------------------------------------------------------------


def test_generation_3_asks_other_queries_and_salts() -> None:
    assert generation(3) is GENERATION_3
    assert GENERATION_3.salt("pmc/doi") == "g3/pmc/doi"
    for earlier in (GENERATION_1, GENERATION_2):
        assert set(earlier.pmc_queries).isdisjoint(GENERATION_3.pmc_queries)
        assert set(earlier.physics_queries).isdisjoint(GENERATION_3.physics_queries)
        assert earlier.collaboration_query != GENERATION_3.collaboration_query
        assert {q for q, _d, _n in earlier.datacite_queries}.isdisjoint(
            q for q, _d, _n in GENERATION_3.datacite_queries
        )
        assert set(earlier.non_english_queries).isdisjoint(GENERATION_3.non_english_queries)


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


def test_exclusion_unites_every_earlier_generation(tmp_path: pathlib.Path) -> None:
    a = tmp_path / "pools-a" / "genuine"
    b = tmp_path / "pools-b" / "genuine"
    write_jsonl(a / "cs.jsonl", [_work("doi:10.9999/a", "An only first generation title", "10.9999/a")])
    write_jsonl(b / "cs.jsonl", [_work("doi:10.9999/b", "An only second generation title", "10.9999/b")])
    ex = Exclusion.from_pools(a, b)
    assert ex.hits(_work("doi:10.9999/a", "Something else entirely here", "10.9999/a"))
    assert ex.hits(_work("doi:10.9999/z", "An only second generation title", "10.9999/z"))
    assert not ex.hits(_work("doi:10.9999/c", "A title of a new third work", "10.9999/c"))
    assert ex.label == "in an earlier pool generation"


def test_generation_3_needs_every_earlier_pool_folder(tmp_path: pathlib.Path) -> None:
    with pytest.raises(ValueError, match="every earlier generation"):
        run_source(
            "datacite",
            tmp_path / "pools-v3",
            tmp_path / "raw",
            offline=True,
            pool_generation=3,
            exclude=[tmp_path / "pools"],
        )


def test_v3_build_defaults() -> None:
    assert CORPUS_BY_MAJOR[3] == "corpus-v3"
    assert SUITE_SEED_BY_MAJOR[3] not in (SUITE_SEED_BY_MAJOR[1], SUITE_SEED_BY_MAJOR[2])
    assert AS_OF_BY_MAJOR[3] > AS_OF_BY_MAJOR[2]
    options = BuildOptions(data=pathlib.Path("."), out=pathlib.Path("."), seed=1, version=3)
    assert options.case_offset == 300


def test_v3_paste_build_is_held_out_guarded(tmp_path: pathlib.Path) -> None:
    corpus = tmp_path / "corpus-v3"
    (corpus / "gold").mkdir(parents=True)
    (corpus / "manifest.json").write_text(json.dumps({"benchmark_major": 3}), encoding="utf-8")
    with pytest.raises(PasteBuildRefused, match="needs --freeze"):
        build_paste_track(
            PasteBuildOptions(corpus=corpus, out=tmp_path / "out", benchmark=3, splits=("test",))
        )
    freeze = tmp_path / "freeze.json"
    freeze.write_text(json.dumps({"corpus": "corpus-v3", "files": {}}), encoding="utf-8")
    with pytest.raises(PasteBuildRefused, match="test split only"):
        build_paste_track(
            PasteBuildOptions(
                corpus=corpus, out=tmp_path / "out", benchmark=3, splits=("dev",), freeze=freeze
            )
        )


# -- real strings ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "Smith J. A title. J Foo. 2019;12:1-5. doi:10.1000/abc.12.",
            "Smith J. A title. J Foo. 2019;12:1-5.",
        ),
        ("A. B. 2019. Title. In Proc. X. https://doi.org/10.1145/123.456", "A. B. 2019. Title. In Proc. X."),
        ("Doe J (2018) Title. Nature 5:1 (DOI: 10.1038/n.1)", "Doe J (2018) Title. Nature 5:1."),
        ("X. Title. J 2019, 3, 4, doi:10.1234/abc; PMID 9", "X. Title. J 2019, 3, 4; PMID 9."),
        ("Doe, J., 2018. Title. J. 5, 1. 10.1016/j.x.2018.01.001", "Doe, J., 2018. Title. J. 5, 1."),
        (
            "Doe, J., 2018. Title without any identifier. J. 5, 1.",
            "Doe, J., 2018. Title without any identifier. J. 5, 1.",
        ),
    ],
)
def test_strip_doi_removes_the_doi_and_its_prefix(text: str, expected: str) -> None:
    out = realstrings.strip_doi(text)
    assert out == expected
    assert "10." not in out.split("2018")[-1] or "doi" not in out.lower()


@pytest.mark.parametrize(
    ("ref", "kept"),
    [
        (
            {
                "unstructured": "Doe J. 2019. A title here. J. 1, 2.",
                "DOI": "10.1/x",
                "doi-asserted-by": "publisher",
            },
            True,
        ),
        (
            {
                "unstructured": "Doe J. 2019. A title here. J. 1, 2.",
                "DOI": "10.1/x",
                "doi-asserted-by": "crossref",
            },
            False,
        ),
        (
            {
                "unstructured": "Doe J. 2019. <i>A title</i> here. J. 1, 2.",
                "DOI": "10.1/x",
                "doi-asserted-by": "publisher",
            },
            False,
        ),
        (
            {
                "unstructured": "Doe J. A title here without a year. J.",
                "DOI": "10.1/x",
                "doi-asserted-by": "publisher",
            },
            False,
        ),
        (
            {
                "unstructured": "Doe J. 2019. A title. J. 1. doi:10.1234/other",
                "DOI": "10.1234/x",
                "doi-asserted-by": "publisher",
            },
            False,
        ),
        ({"DOI": "10.1/x", "doi-asserted-by": "publisher"}, False),
    ],
)
def test_keep_rules(ref: dict[str, Any], kept: bool) -> None:
    assert isinstance(realstrings._keep(ref), tuple) is kept


def _ref(citing: str, journal: str, doi: str, order: int) -> realstrings.RealRef:
    return realstrings.RealRef(
        citing_doi=citing,
        journal=journal,
        domain="cs",
        label="acm",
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


def _journals() -> tuple[str, str]:
    """A journal of each half."""
    dev = next(
        j
        for j in (f"issn:{n:04d}-0000" for n in range(100))
        if realstrings._bucket(realstrings.HALF_SALT + j) % 2 == 0
    )
    test = next(
        j
        for j in (f"issn:{n:04d}-0000" for n in range(100))
        if realstrings._bucket(realstrings.HALF_SALT + j) % 2 == 1
    )
    return dev, test


def test_halves_split_by_journal_and_never_share_a_cited_work() -> None:
    dev_j, test_j = _journals()
    refs = [_ref("10.5/dev1", dev_j, f"10.7777/d{i}", i) for i in range(1, 9)]
    refs += [_ref("10.5/dev2", dev_j, f"10.7777/e{i}", i) for i in range(1, 9)]
    # the test article cites two works a dev article cites too
    refs += [_ref("10.5/test1", test_j, f"10.7777/t{i}", i) for i in range(1, 9)]
    refs += [_ref("10.5/test1", test_j, "10.7777/d1", 20), _ref("10.5/test1", test_j, "10.7777/e2", 21)]
    halves = realstrings.build_halves(refs)
    assert {r.citing_doi for lst in halves["dev"] for r in lst} == {"10.5/dev1", "10.5/dev2"}
    assert {r.citing_doi for lst in halves["test"] for r in lst} == {"10.5/test1"}
    dev = {r.doi for lst in halves["dev"] for r in lst}
    test = {r.doi for lst in halves["test"] for r in lst}
    assert not dev & test and len(test) == 8


def test_write_half_is_valid_gold_and_strips_half_of_the_dois(tmp_path: pathlib.Path) -> None:
    dev_j, _ = _journals()
    lst = [_ref("10.5/dev1", dev_j, f"10.7777/d{i}", i) for i in range(1, 41)]
    manifest = realstrings.write_half(tmp_path, "dev", [lst], case_prefix="RS-dev", split="dev")
    refs = load_gold(tmp_path / "corpus" / "gold" / "references.jsonl", "reference")
    docs = load_gold(tmp_path / "paste" / "gold" / "paste.jsonl", "paste")
    assert len(refs) == 40 and len(docs) == 1
    doc = docs[0]
    assert isinstance(doc, GoldPasteDocument)
    text = (tmp_path / "paste" / "cases" / "RS-dev-001" / doc.file).read_text(encoding="utf-8")
    for e in doc.entries:
        assert text[e.start : e.end] == text.splitlines()[e.line - 1]
        assert e.doi_input == ("doi.org/" in text[e.start : e.end])
        assert (e.noise == "nodoi") is (not e.doi_input)
    for r in refs:
        assert isinstance(r, GoldReference) and r.gold_class == "genuine_clean"
    stripped = manifest["counts"]["doi_stripped"]
    assert 8 <= stripped <= 32  # half by hash, never all or none on 40 references
    meta = [json.loads(x) for x in (tmp_path / "meta" / "references.jsonl").read_text().splitlines()]
    assert all(m["original_text"].startswith("Doe J. 2019.") for m in meta)


def test_fixture_identities_read_dois_arxiv_ids_and_titles(tmp_path: pathlib.Path) -> None:
    (tmp_path / "a.bib").write_text(
        "@article{x,\n  title = {A Fixture Title Of Four Words},\n  doi = {10.1234/ABC.5},\n}\n",
        encoding="utf-8",
    )
    (tmp_path / "b.json").write_text(
        '{"title": "Another fixture work title", "id": "arXiv:2101.00001", "pmid": "31415926"}',
        encoding="utf-8",
    )
    keys = realstrings.fixture_identities([tmp_path])
    assert "doi:10.1234/abc.5" in keys
    assert "arxiv:2101.00001" in keys
    assert "pmid:31415926" in keys
    assert any(k.startswith("title:") and "fixture title" in k for k in keys)
    assert any(k.startswith("title:") and "another fixture" in k for k in keys)
