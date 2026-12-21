"""``build --track paste``: the held-out guard and the build outputs (EVALUATION.md 2.17).

A benchmark-2 corpus (the held-out test split) is rendered only after a passing
``freeze --check``; the v1 test split is never rendered. The corpus used here is a small
temporary benchmark-2 corpus made from three v1 dev references, never corpus-v2 itself.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from citeproof_bench.freeze import freeze_record
from citeproof_bench.generators.build import (
    HELDOUT_BUILD_LOG,
    PasteBuildOptions,
    PasteBuildRefused,
    build_paste_track,
)
from citeproof_bench.generators.paste import parse_bib
from citeproof_bench.gold import GoldPasteDocument, load_gold
from citeproof_bench.seeds import SUITE_SEED_V1

V1 = Path(__file__).resolve().parents[2] / "data" / "corpus"
GOLD_FILES = ("references", "issues", "duplicates", "extraction", "cases")


def _held_out_corpus(tmp: Path, *, major: int = 2, split: str = "test") -> Path:
    """A benchmark-``major`` corpus with one reference case of three v1 dev references."""
    corpus = tmp / "corpus-x"
    case_id = f"R-{split}-901"
    bib_v1 = (V1 / "cases" / "R-dev-001" / "refs.bib").read_text(encoding="utf-8")
    entries = bib_v1.split("\n\n")[:3]
    bib = "\n\n".join(entries).rstrip("\n") + "\n"
    keys = [e.key for e in parse_bib(bib)]
    (corpus / "cases" / case_id).mkdir(parents=True)
    (corpus / "cases" / case_id / "refs.bib").write_text(bib, encoding="utf-8")
    (corpus / "gold").mkdir()
    (corpus / "manifest.json").write_text(json.dumps({"benchmark_major": major}), encoding="utf-8")
    case: dict[str, Any] = json.loads(
        next(
            line
            for line in (V1 / "gold" / "cases.jsonl").read_text(encoding="utf-8").splitlines()
            if '"case_id":"R-dev-001"' in line
        )
    )
    case.update(
        case_id=case_id,
        split=split,
        entries=len(keys),
        inputs={"refs.bib": hashlib.sha256(bib.encode()).hexdigest()},
        pdf=None,
        tracks=["bib"],
    )
    refs = []
    for line in (V1 / "gold" / "references.jsonl").read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if row["case_id"] == "R-dev-001" and row["key"] in keys:
            row.update(case_id=case_id, split=split)
            refs.append(json.dumps(row))
    assert len(refs) == len(keys)
    for name in GOLD_FILES:
        (corpus / "gold" / f"{name}.jsonl").write_text("", encoding="utf-8")
    (corpus / "gold" / "cases.jsonl").write_text(json.dumps(case) + "\n", encoding="utf-8")
    (corpus / "gold" / "references.jsonl").write_text("\n".join(refs) + "\n", encoding="utf-8")
    return corpus


def _options(corpus: Path, tmp: Path, **kw: Any) -> PasteBuildOptions:
    base: dict[str, Any] = {"corpus": corpus, "out": tmp / "out", "benchmark": 2, "splits": ("test",)}
    base.update(kw)
    return PasteBuildOptions(**base)


def test_held_out_build_refuses_without_a_freeze(tmp_path: Path) -> None:
    corpus = _held_out_corpus(tmp_path)
    with pytest.raises(PasteBuildRefused, match="needs --freeze"):
        build_paste_track(_options(corpus, tmp_path))
    with pytest.raises(PasteBuildRefused, match="no freeze record"):
        build_paste_track(_options(corpus, tmp_path, freeze=tmp_path / "missing.json"))
    assert not (tmp_path / "out").exists()


def test_held_out_build_refuses_a_failing_freeze_check(tmp_path: Path) -> None:
    corpus = _held_out_corpus(tmp_path)
    record = freeze_record(corpus)
    record["files"]["data/targets.yaml"] = "0" * 64  # the targets changed since the freeze
    frozen = tmp_path / "freeze.json"
    frozen.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(PasteBuildRefused, match="freeze --check fails"):
        build_paste_track(_options(corpus, tmp_path, freeze=frozen))
    other = dict(freeze_record(corpus), corpus="corpus-y")
    frozen.write_text(json.dumps(other), encoding="utf-8")
    with pytest.raises(PasteBuildRefused, match="freeze record is for corpus"):
        build_paste_track(_options(corpus, tmp_path, freeze=frozen))
    assert not (tmp_path / "out").exists()


def test_held_out_build_refuses_other_splits_and_benchmarks(tmp_path: Path) -> None:
    corpus = _held_out_corpus(tmp_path)
    frozen = tmp_path / "freeze.json"
    frozen.write_text(json.dumps(freeze_record(corpus)), encoding="utf-8")
    with pytest.raises(PasteBuildRefused, match="test split only"):
        build_paste_track(_options(corpus, tmp_path, splits=("dev",), freeze=frozen))
    with pytest.raises(PasteBuildRefused, match="benchmark 2 corpus"):
        build_paste_track(_options(corpus, tmp_path, benchmark=1, splits=("dev",)))
    with pytest.raises(PasteBuildRefused, match="v1 test split is not rendered"):
        build_paste_track(PasteBuildOptions(corpus=V1, out=tmp_path / "out", splits=("test",)))


def test_held_out_build_runs_after_a_passing_freeze_check(tmp_path: Path) -> None:
    corpus = _held_out_corpus(tmp_path)
    frozen = tmp_path / "freeze.json"
    frozen.write_text(json.dumps(freeze_record(corpus)), encoding="utf-8")
    summary = build_paste_track(_options(corpus, tmp_path, freeze=frozen))
    out = tmp_path / "out"
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["benchmark_major"] == 2 and manifest["splits"] == ["test"]
    assert manifest["generator"] == "paste@1.0" and len(manifest["csl_sha256"]) == 10
    docs = [d for d in load_gold(out / "gold" / "paste.jsonl", "paste") if isinstance(d, GoldPasteDocument)]
    assert docs and {d.split for d in docs} == {"test"}
    for d in docs:
        data = (out / "cases" / d.case_id / d.file).read_bytes()
        assert hashlib.sha256(data).hexdigest() == d.sha256
    assert (out / "derived" / "leakage.json").is_file()
    assert summary.tree_hash == manifest["tree_hash"]
    # a second build is byte-identical
    first = {p.relative_to(out).as_posix(): p.read_bytes() for p in sorted(out.rglob("*")) if p.is_file()}
    build_paste_track(_options(corpus, tmp_path, freeze=frozen))
    second = {p.relative_to(out).as_posix(): p.read_bytes() for p in sorted(out.rglob("*")) if p.is_file()}
    assert first == second
    # every held-out build is logged, append-only, next to the freeze record; the second is disclosed
    log = [json.loads(x) for x in (tmp_path / HELDOUT_BUILD_LOG).read_text(encoding="utf-8").splitlines()]
    assert [row["number"] for row in log] == [1, 2]
    assert log[0]["tree_hash"] == manifest["tree_hash"]
    assert log[0]["freeze_sha256"] == hashlib.sha256(frozen.read_bytes()).hexdigest()


def test_held_out_build_refuses_a_seed_or_a_case_subset(tmp_path: Path) -> None:
    corpus = _held_out_corpus(tmp_path)
    frozen = tmp_path / "freeze.json"
    frozen.write_text(json.dumps(freeze_record(corpus)), encoding="utf-8")
    with pytest.raises(PasteBuildRefused, match="--seed is refused"):
        build_paste_track(_options(corpus, tmp_path, freeze=frozen, seed=SUITE_SEED_V1))
    with pytest.raises(PasteBuildRefused, match="--case is refused"):
        build_paste_track(_options(corpus, tmp_path, freeze=frozen, cases=("R-test-901",)))
    assert not (tmp_path / "out").exists()
    assert not (tmp_path / HELDOUT_BUILD_LOG).exists()


def test_freeze_covers_the_held_out_build_code(tmp_path: Path) -> None:
    files = freeze_record(_held_out_corpus(tmp_path))["files"]
    for name in ("build.py", "commands.py", "paste.py"):
        assert f"citeproof_bench/generators/{name}" in files
    for name in ("seeds.py", "snapshots.py", "runner.py"):
        assert f"citeproof_bench/{name}" in files
    assert any(k.startswith("data/variants/") for k in files)


def test_v1_build_of_selected_cases_matches_the_plan(tmp_path: Path) -> None:
    """A build restricted to some cases writes the files the full plan deals them."""
    from citeproof_bench.generators import paste

    build_paste_track(PasteBuildOptions(corpus=V1, out=tmp_path / "out", cases=("R-validation-001",)))
    docs = [
        d
        for d in load_gold(tmp_path / "out" / "gold" / "paste.jsonl", "paste")
        if isinstance(d, GoldPasteDocument)
    ]
    cases = [
        json.loads(line)
        for line in (V1 / "gold" / "cases.jsonl").read_text(encoding="utf-8").splitlines()
        if json.loads(line)["case_id"].startswith("R-") and json.loads(line)["split"] in ("dev", "validation")
    ]
    by_split: dict[str, list[str]] = {}
    for c in cases:
        by_split.setdefault(c["split"], []).append(c["case_id"])
    plan = paste.plan_items(by_split, SUITE_SEED_V1)["R-validation-001"]
    assert {d.case_id for d in docs} == {"R-validation-001"}
    assert sorted(d.document_id.split(".", 1)[1] for d in docs) == sorted(t for t, *_ in plan.items)
