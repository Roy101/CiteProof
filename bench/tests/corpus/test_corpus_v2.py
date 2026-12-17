"""Benchmark v2: split v2, donors from the item's split, realistic fake DOIs, pool generation 2.

Each test is built from a defect found in benchmark v1 (EVALUATION.md section 13.19, items 11
and 12): related versions of one work in different splits, fake DOIs whose fixed parts were
randomized (``10.1016/t.hkbjcy.6653.07.834`` for an Elsevier journal), and a suite ``W`` with
fewer than 100 DOI mismatches.
"""

from __future__ import annotations

import json
import pathlib
import random
import re
from typing import Any

import pytest
from citeproof_bench.generators.build import BuildOptions, build_corpus
from citeproof_bench.generators.fabricated import realistic_suffix
from citeproof_bench.generators.sources.generation import (
    GENERATION_1,
    GENERATION_2,
    Exclusion,
    identity_keys,
)
from citeproof_bench.gold import GoldReference, load_gold
from citeproof_bench.pools import PoolFields, PoolRelation, PoolWork
from citeproof_bench.splits import SPLIT_SALT, SplitScheme, split_for, split_units

DOI_MISMATCH: tuple[str, ...] = ("W-HIJACK", "W-NEAR", "W-TYPO-OTHER", "W-TWO-IDS")


def _work(work_id: str, title: str, *, doi: str | None = None, rel: tuple[str, ...] = ()) -> PoolWork:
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
        relations=tuple(PoolRelation(kind="has_preprint", work_id=r) for r in rel),
    )


# -- split v2 -------------------------------------------------------------------------------------


def test_split_v1_separates_versions_that_split_v2_keeps_together(works: list[PoolWork]) -> None:
    """The v1 defect on the committed pools: a work and its preprint or extended version fall
    into different splits under split v1; under split v2 they never do."""
    ids = {w.work_id for w in works}
    pairs = sorted({(w.work_id, r.work_id) for w in works for r in w.relations if r.work_id in ids})
    assert pairs
    apart_v1 = [p for p in pairs if split_for(p[0]) != split_for(p[1])]
    assert apart_v1, "split v1 is expected to separate some versions of a work"
    scheme = SplitScheme.v2(works)
    assert [p for p in pairs if scheme.split(p[0]) != scheme.split(p[1])] == []


def test_split_units_join_relations_identifiers_and_titles() -> None:
    a = _work("doi:10.1/a", "Learning to rank with deep nets", doi="10.1/a", rel=("arxiv:1501.00001",))
    b = _work("arxiv:1501.00001", "A different preprint title of the work")
    c = _work("dblp:conf/x/Y20", "Learning to Rank with Deep Nets")  # same normalized title as a
    d = _work("doi:10.1/d", "Another paper entirely", doi="10.1/d")
    e = _work("dblp:journals/z/Q21", "Introduction")  # too short to join by title
    f = _work("dblp:journals/z/R21", "Introduction")
    units = split_units([a, b, c, d, e, f])
    assert units["doi:10.1/a"] == units["arxiv:1501.00001"] == units["dblp:conf/x/Y20"]
    assert units["doi:10.1/d"] == "doi:10.1/d"
    assert units["dblp:journals/z/Q21"] != units["dblp:journals/z/R21"]
    scheme = SplitScheme.v2([a, b, c, d, e, f])
    assert scheme.salt != SPLIT_SALT
    assert len({scheme.split(x) for x in ("doi:10.1/a", "arxiv:1501.00001", "dblp:conf/x/Y20")}) == 1


def test_split_v1_scheme_is_the_v1_function() -> None:
    v1 = SplitScheme()
    for i in range(50):
        assert v1.split(f"doi:10.1/{i}") == split_for(f"doi:10.1/{i}")


# -- realistic fake DOIs --------------------------------------------------------------------------


def _structure(suffix: str) -> str:
    """Letters and separators of a suffix, digit runs replaced by ``#``."""
    return re.sub(r"\d+", "#", suffix)


@pytest.mark.parametrize(
    ("exemplar", "year", "kept"),
    [
        # Elsevier: journal marker and year form kept (v1 made 10.1016/t.hkbjcy.6653.07.834)
        ("j.chemosphere.2016.09.116", 2016, "j.chemosphere.2021."),
        # Springer: journal code s11229 kept, year as 0YY
        ("s11229-019-02345-6", 2019, "s11229-021-"),
        # Elsevier before 2000: ISSN and (YY) kept
        ("0097-8485(94)80025-1", 1994, "0097-8485(21)"),
        # BMC: ISSN kept
        ("1475-2875-8-212", 2009, "1475-2875-"),
        # SciELO: ISSN and year inside the long run kept
        ("s0034-89102000000300003", 2000, "s0034-89102021"),
        # APS: journal marker kept
        ("physreva.87.052142", 2013, "physreva."),
        # IEEE conference: conference code and year kept
        ("isdfs55398.2022.9800828", 2022, "isdfs55398.2021."),
        # Oxford: a letter code whose number is the article number
        ("bbaa290", 2020, "bbaa"),
        # IEEE journal: series number at the start kept
        ("64.395351", 1995, "64."),
    ],
)
def test_realistic_suffix_keeps_fixed_parts(exemplar: str, year: int, kept: str) -> None:
    for seed in range(20):
        fake = realistic_suffix(random.Random(seed), exemplar, year, 2021)  # noqa: S311 - deterministic
        assert fake is not None and fake != exemplar
        assert fake.startswith(kept), (exemplar, fake)
        assert _structure(fake) == _structure(exemplar), (exemplar, fake)


def test_realistic_suffix_without_digits_is_none() -> None:
    assert realistic_suffix(random.Random(0), "abc.def", None, 2021) is None  # noqa: S311


# -- pool generation 2 ----------------------------------------------------------------------------


def test_generation_1_keeps_the_v1_salts_and_quotas() -> None:
    assert GENERATION_1.salt("pmc/doi") == "pmc/doi"
    assert GENERATION_1.quota(37) == 37
    assert GENERATION_2.salt("pmc/doi") == "g2/pmc/doi"
    assert set(GENERATION_1.pmc_queries).isdisjoint(GENERATION_2.pmc_queries)
    assert set(GENERATION_1.physics_queries).isdisjoint(GENERATION_2.physics_queries)


def test_exclusion_hits_identity_title_and_related_version(works: list[PoolWork]) -> None:
    ex = Exclusion()
    for w in works:
        ex.keys |= identity_keys(w)
    w0 = next(w for w in works if w.fields.doi and w.fields.title)
    assert ex.hits(w0)
    assert ex.hits(_work("doi:10.9999/new", w0.fields.title or "", doi="10.9999/new"))
    related = next(w for w in works if w.relations)
    assert ex.hits(_work("doi:10.9999/x", "A title never used before here", rel=(related.work_id,)))
    assert not ex.hits(_work("doi:10.9999/y", "A title never used before here", doi="10.9999/y"))


# -- a v2 build (on the v1 pools, without TeX) ----------------------------------------------------


@pytest.fixture(scope="module")
def built_v2(tmp_path_factory: pytest.TempPathFactory, data_dir: pathlib.Path) -> pathlib.Path:
    out = tmp_path_factory.mktemp("corpus-v2") / "corpus"
    build_corpus(
        BuildOptions(
            data=data_dir,
            out=out,
            seed=20261216,
            compile_tex=False,
            as_of="2026-12-16",
            version=2,
            splits=("test",),
        )
    )
    return out


def test_v2_build_has_only_the_test_split_with_offset_case_ids(built_v2: pathlib.Path) -> None:
    refs = [r for r in load_gold(built_v2 / "gold" / "references.jsonl", "reference")]
    assert refs and {r.split for r in refs} == {"test"}
    cases = [json.loads(line) for line in (built_v2 / "gold" / "cases.jsonl").read_text().splitlines()]
    for c in cases:
        m = re.search(r"-(\d{3})$", c["case_id"])
        assert c["case_id"].endswith("-v2") or (m is not None and int(m.group(1)) > 200), c["case_id"]
    manifest: dict[str, Any] = json.loads((built_v2 / "manifest.json").read_text())
    assert manifest["benchmark_major"] == 2 and manifest["splits_built"] == ["test"]
    assert manifest["generators"]["fabricated"] == "2.0"


def test_v2_anchors_are_in_their_split(built_v2: pathlib.Path, works: list[PoolWork]) -> None:
    scheme = SplitScheme.v2(works)
    for r in load_gold(built_v2 / "gold" / "references.jsonl", "reference"):
        assert isinstance(r, GoldReference)
        if not r.work_anchor.startswith("gen:"):
            assert scheme.split(r.work_anchor) == "test", r.work_anchor


CORPUS_V2 = pathlib.Path(__file__).resolve().parents[2] / "data" / "corpus-v2"


def _v2_refs() -> list[GoldReference]:
    path = CORPUS_V2 / "gold" / "references.jsonl"
    if not path.is_file():
        pytest.skip("corpus v2 has not been built")
    return [r for r in load_gold(path, "reference") if isinstance(r, GoldReference)]


def test_committed_v2_fake_dois_follow_a_genuine_doi_of_their_venue() -> None:
    """Every fake DOI of the committed v2 corpus has the prefix and the letter/separator
    structure of the genuine DOI it was made from, and differs from it."""
    refs = _v2_refs()
    log = json.loads((CORPUS_V2 / "build-log.json").read_text(encoding="utf-8"))["log"]
    exemplar_of = {e["seed"]: e["doi_exemplar"] for e in log.get("fabricated_doi", []) if "doi_exemplar" in e}
    fakes = [
        r
        for r in refs
        if r.gold_class == "fabricated"
        and r.gold_fields.doi
        and r.generator_type != "F-PLACEHOLDER"
        and not (r.generator_type or "").endswith("+REALDOI")
    ]
    assert len(fakes) >= 20
    for r in fakes:
        doi = r.gold_fields.doi or ""
        exemplar = exemplar_of[r.provenance.seed]
        assert doi.split("/", 1)[0] == exemplar.split("/", 1)[0]
        assert _structure(doi.split("/", 1)[1]) == _structure(exemplar.split("/", 1)[1]), (doi, exemplar)
        assert doi != exemplar


def test_committed_v2_has_100_doi_mismatches_and_v1_test_sizes() -> None:
    refs = _v2_refs()
    by_type: dict[str, int] = {}
    for r in refs:
        by_type[r.generator_type or r.suite] = by_type.get(r.generator_type or r.suite, 0) + 1
    assert sum(by_type.get(c, 0) for c in DOI_MISMATCH) >= 100
    suites: dict[str, int] = {}
    for r in refs:
        suites[r.suite] = suites.get(r.suite, 0) + 1
    # the per-suite sizes of the v1 test split (EVALUATION.md section 2.15)
    v1_test = {"G": 585, "F": 94, "C": 115, "H": 63, "W": 58}
    for suite, n in v1_test.items():
        assert suites.get(suite, 0) >= n * 0.95, (suite, suites.get(suite))


def test_v2_w_reaches_100_doi_mismatches_by_design() -> None:
    from citeproof_bench.generators.build import SIZES_V2
    from citeproof_bench.generators.wrongdoi import code_for_index

    total = SIZES_V2["W"]
    mismatches = sum(1 for i in range(total) if code_for_index(i, total) in DOI_MISMATCH)
    assert mismatches >= 100
