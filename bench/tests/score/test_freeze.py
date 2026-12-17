"""``citeproof-bench freeze``: the scoring configuration is recorded and any change is reported."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from citeproof_bench.freeze import freeze_differences, freeze_record

DATA = Path(__file__).resolve().parents[2] / "data"


def _corpus(tmp: Path) -> Path:
    corpus = tmp / "corpus"
    (corpus / "gold").mkdir(parents=True)
    (corpus / "manifest.json").write_text("{}\n", encoding="utf-8")
    for name in ("references", "issues", "duplicates", "extraction", "cases"):
        (corpus / "gold" / f"{name}.jsonl").write_text("", encoding="utf-8")
    return corpus


def test_freeze_records_scorer_targets_gold_and_source(tmp_path: Path) -> None:
    corpus = _corpus(tmp_path)
    src = tmp_path / "src"
    (src / "core").mkdir(parents=True)
    (src / "core" / "a.py").write_text("x = 1\n", encoding="utf-8")
    rec = freeze_record(corpus, citeproof_src=src)
    files = rec["files"]
    assert "citeproof_bench/score/scorer.py" in files
    assert "citeproof_bench/score/verdict.py" in files
    assert "data/targets.yaml" in files
    assert "corpus/gold/references.jsonl" in files
    assert any(k.startswith("data/adjudications/") for k in files)
    assert rec["citeproof_src"]["files"] == 1
    assert freeze_differences(rec, freeze_record(corpus, citeproof_src=src)) == []


def test_freeze_reports_a_changed_gold_file_and_source(tmp_path: Path) -> None:
    corpus = _corpus(tmp_path)
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.py").write_text("x = 1\n", encoding="utf-8")
    before = json.loads(json.dumps(freeze_record(corpus, citeproof_src=src)))
    (corpus / "gold" / "issues.jsonl").write_text("{}\n", encoding="utf-8")
    (src / "a.py").write_text("x = 2\n", encoding="utf-8")
    diffs = freeze_differences(before, freeze_record(corpus, citeproof_src=src))
    assert "corpus/gold/issues.jsonl: changed" in diffs
    assert "src/citeproof: tree hash changed" in diffs


def test_freeze_reads_the_committed_targets(tmp_path: Path) -> None:
    corpus = _corpus(tmp_path)
    targets = tmp_path / "data"
    shutil.copytree(DATA / "adjudications", targets / "adjudications")
    shutil.copy(DATA / "targets.yaml", targets / "targets.yaml")
    rec = freeze_record(corpus, data=targets, citeproof_src=tmp_path)
    assert (
        rec["files"]["data/targets.yaml"]
        == freeze_record(corpus, citeproof_src=tmp_path)["files"]["data/targets.yaml"]
    )
