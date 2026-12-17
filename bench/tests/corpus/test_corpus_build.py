"""``build`` and ``verify`` on a corpus without the TeX tracks (fast, offline)."""

from __future__ import annotations

import csv
import json
import pathlib
from collections import defaultdict
from typing import Any

import pytest
from citeproof_bench.generators.build import BuildOptions, build_corpus, tree_files
from citeproof_bench.generators.verify import verify_corpus
from citeproof_bench.gold import GoldReference, load_gold
from citeproof_bench.seeds import SUITE_SEED_V1
from citeproof_bench.splits import split_for


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory, data_dir: pathlib.Path) -> pathlib.Path:
    out = tmp_path_factory.mktemp("corpus") / "corpus"
    build_corpus(BuildOptions(data=data_dir, out=out, seed=SUITE_SEED_V1, compile_tex=False))
    return out


def _manifest(path: pathlib.Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    return data


def test_rebuild_is_byte_identical(
    built: pathlib.Path, data_dir: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    again = tmp_path / "again"
    build_corpus(BuildOptions(data=data_dir, out=again, seed=SUITE_SEED_V1, compile_tex=False))
    assert tree_files(built) == tree_files(again)
    assert (built / "manifest.json").read_bytes() == (again / "manifest.json").read_bytes()


def test_another_seed_gives_another_corpus(
    built: pathlib.Path, data_dir: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    other = tmp_path / "other"
    build_corpus(
        BuildOptions(data=data_dir, out=other, seed=SUITE_SEED_V1 + 1, compile_tex=False, suites=("F",))
    )
    assert _manifest(other)["tree_hash"] != _manifest(built)["tree_hash"]


def test_minimum_sizes(built: pathlib.Path) -> None:
    c = _manifest(built)["counts"]
    assert c["G.with_doi"] >= 500
    assert c["G.without_doi"] >= 150
    assert c["refs.suite.F"] >= 200
    assert c["refs.suite.C"] >= 200
    assert c["refs.suite.W"] >= 100
    assert c["refs.code.W-TYPO-UNREG"] >= 1
    assert c["refs.suite.H"] >= 100
    assert c["D.groups"] >= 100
    assert c["D.pair_type.same_doi"] >= 1 and c["D.related"] >= 1
    assert c["issues.K.expected"] >= 1 and c["issues.K.forbidden"] >= 1
    domains = [k for k in c if k.startswith("G.domain.")]
    assert len(domains) == 4


def test_every_corruption_wrong_doi_hybrid_and_syntax_code_is_used(built: pathlib.Path) -> None:
    from citeproof_bench.generators import corrupt, hybrid, syntax, wrongdoi

    c = _manifest(built)["counts"]
    for code in corrupt.CODES:
        assert c.get(f"refs.code.{code}", 0) >= 1, code
    for code, _ in wrongdoi.CODES:
        assert c.get(f"refs.code.{code}", 0) >= 1, code
    for code, _ in hybrid.CODES:
        assert c.get(f"refs.code.{code}", 0) >= 1, code
    for code, _ in syntax.DEFECTS:
        assert c.get(f"issues.code.{code}", 0) >= 1, code


def test_manifest_lists_every_file(built: pathlib.Path) -> None:
    m = _manifest(built)
    files = tree_files(built)
    assert set(m["files"]) == set(files)
    assert m["suite_seed"] == SUITE_SEED_V1 and m["tex"] is None
    assert {"gold/references.jsonl", "gold/cases.jsonl", "review/genuine-double-check.csv"} <= set(files)
    assert not any(name.endswith(".pdf") for name in files)


def test_no_work_crosses_splits(built: pathlib.Path) -> None:
    refs: list[GoldReference] = load_gold(built / "gold" / "references.jsonl", "reference")  # type: ignore[assignment]
    splits: dict[str, set[str]] = defaultdict(set)
    for r in refs:
        assert r.split == split_for(r.work_anchor)
        splits[r.work_anchor].add(r.split)
    assert all(len(s) == 1 for s in splits.values())
    per_case: dict[str, list[str]] = defaultdict(list)
    for r in refs:
        per_case[r.case_id].append(r.work_anchor)
    for anchors in per_case.values():
        assert len(anchors) == len(set(anchors))


def test_review_sheet_is_the_double_check_sample(built: pathlib.Path) -> None:
    refs: list[GoldReference] = load_gold(built / "gold" / "references.jsonl", "reference")  # type: ignore[assignment]
    sample = {r.work_anchor for r in refs if r.suite == "G" and r.provenance.double_check_sample}
    with (built / "review" / "genuine-double-check.csv").open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert {r["work_anchor"] for r in rows} == sample
    assert all(r["checked_by"] == "" for r in rows)
    genuine = {r.work_anchor for r in refs if r.suite == "G"}
    assert 0.15 < len(sample) / len(genuine) < 0.25


def test_verify_passes_and_rebuilds(built: pathlib.Path, data_dir: pathlib.Path) -> None:
    report = verify_corpus(data_dir, built, rebuild=True)
    assert report.errors == [] and report.determinism_errors == []
    assert "byte-identical rebuild" in report.checked
    assert report.lines()[-1] == "corpus verified"


def _copy(src: pathlib.Path, dst: pathlib.Path) -> pathlib.Path:
    for rel, data in tree_files(src).items():
        (dst / rel).parent.mkdir(parents=True, exist_ok=True)
        (dst / rel).write_bytes(data)
    (dst / "manifest.json").write_bytes((src / "manifest.json").read_bytes())
    return dst


def test_verify_detects_a_changed_file(
    built: pathlib.Path, data_dir: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    copy = _copy(built, tmp_path / "c")
    bib = next(iter(sorted((copy / "cases").glob("R-*/refs.bib"))))
    bib.write_text(bib.read_text(encoding="utf-8") + "\n% edited\n", encoding="utf-8")
    report = verify_corpus(data_dir, copy, rebuild=False)
    assert any("SHA-256 differs from the manifest" in e for e in report.errors)
    assert any("differs from gold/cases.jsonl" in e for e in report.errors)


def test_verify_detects_an_extra_file_and_bad_gold(
    built: pathlib.Path, data_dir: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    copy = _copy(built, tmp_path / "c")
    (copy / "stray.txt").write_text("x", encoding="utf-8")
    refs = copy / "gold" / "references.jsonl"
    lines = refs.read_text(encoding="utf-8").splitlines()
    row = json.loads(lines[0])
    row["split"] = "test" if row["split"] != "test" else "dev"
    lines[0] = json.dumps(row)
    refs.write_text("\n".join(lines) + "\n", encoding="utf-8")
    report = verify_corpus(data_dir, copy, rebuild=False)
    assert any("stray.txt: not listed" in e for e in report.errors)
    assert any("split" in e for e in report.errors)


def test_verify_without_manifest(tmp_path: pathlib.Path, data_dir: pathlib.Path) -> None:
    report = verify_corpus(data_dir, tmp_path, rebuild=False)
    assert report.errors and "missing" in report.errors[0]


def test_leakage_table_shows_one_formatter_for_every_class(built: pathlib.Path) -> None:
    table = json.loads((built / "derived" / "leakage.json").read_text(encoding="utf-8"))
    assert {"fabricated", "genuine_clean", "hybrid", "wrong_doi"} <= set(table)
    for cls, row in table.items():
        n = row["entries"]
        assert row["canonical_field_order"] == f"{n}/{n}", cls
        matched = int(row["key_pattern"].split("/")[0])
        assert matched / n >= 0.98, cls
        # a `note` field appears only where the class definition puts it (F-PLACEHOLDER)
        if cls != "fabricated":
            assert "note" not in row["fields"], cls
