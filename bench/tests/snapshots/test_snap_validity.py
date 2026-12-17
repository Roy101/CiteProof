"""Validity checks on recorded evidence (EVALUATION.md 2.5 and 2.7) and the release helpers."""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any

import pytest
from citeproof_bench.gold import GoldReference, load_gold
from citeproof_bench.snapshots import (
    CORPUS_DIR,
    EXTERNAL_DIR,
    Deposit,
    deposit_checksums,
    doi_ra_outcomes,
    doi_typo_checks,
    fabricated_validity,
    latest_rows,
    normalize_doi,
    plan_partitions,
)

pytestmark = pytest.mark.skipif(
    not (CORPUS_DIR / "gold" / "references.jsonl").is_file(), reason="the corpus has not been built"
)


def _gold() -> list[GoldReference]:
    return [
        g
        for g in load_gold(CORPUS_DIR / "gold" / "references.jsonl", "reference")
        if isinstance(g, GoldReference)
    ]


def _write(dep: Deposit, pid: str, report: dict[str, Any], evidence: dict[str, Any]) -> None:
    run = dep.run_dir("public", pid)
    run.mkdir(parents=True, exist_ok=True)
    (run / "report.json.gz").write_bytes(gzip.compress(json.dumps(report).encode()))
    (run / "evidence.json.gz").write_bytes(gzip.compress(json.dumps(evidence).encode()))


def _candidate(cid: str, weight: int, level: str) -> dict[str, Any]:
    return {"candidate_id": cid, "total_weight": weight, "comparisons": [{"field": "title", "level": level}]}


def test_fabricated_items_with_close_candidates_go_to_review(tmp_path: Path) -> None:
    gold = _gold()
    case = next(g.case_id for g in gold if g.suite == "F")
    fab = [g for g in gold if g.suite == "F" and g.case_id == case][:3]
    genuine = next(g for g in gold if g.suite == "G" and g.case_id == case)
    assert len(fab) == 3
    records = [{"record_id": f"r{i}", "key": g.key} for i, g in enumerate([*fab, genuine])]
    verifications = [
        {"record_id": "r0", "verdict": "LIKELY_FABRICATED", "best_match": None, "alternatives": []},
        {
            "record_id": "r1",
            "verdict": "UNRESOLVED",
            "best_match": None,
            "alternatives": [_candidate("crossref:10.1/a", 1200, "similar"), _candidate("x:2", 5200, "diff")],
        },
        {
            "record_id": "r2",
            "verdict": "AMBIGUOUS",
            "best_match": _candidate("dblp:k", 900, "near"),
            "alternatives": [],
        },
        {
            "record_id": "r3",
            "verdict": "VERIFIED",
            "best_match": _candidate("crossref:10.1/g", 60000, "exact"),
        },
    ]
    dep = Deposit(tmp_path / "dep")
    _write(
        dep, f"{case}.bib", {"result": {"records": records, "verifications": verifications}}, {"evidence": []}
    )
    parts = [p for p in plan_partitions(CORPUS_DIR, EXTERNAL_DIR, None) if p.case_id == case]
    rows = fabricated_validity(parts, dep, "public", CORPUS_DIR)
    by_key = {r["key"]: r for r in rows}
    assert set(by_key) == {g.key for g in fab}
    assert by_key[fab[0].key]["review"] == "no" and by_key[fab[0].key]["best_candidate"] is None
    assert by_key[fab[1].key]["review"] == "yes" and by_key[fab[1].key]["total_weight"] == 5200
    assert by_key[fab[2].key]["review"] == "yes" and by_key[fab[2].key]["title_level"] == "near"


def test_doi_typo_checks_use_the_recorded_doi_ra_answers(tmp_path: Path) -> None:
    gold = _gold()
    unreg = next(g for g in gold if g.generator_type == "W-TYPO-UNREG" and g.track == "bib")
    other = [
        g
        for g in gold
        if g.generator_type == "W-TYPO-OTHER" and g.track == "bib" and g.case_id == unreg.case_id
    ]
    items = [unreg, *other[:1]]
    records = [
        {"record_id": f"r{i}", "key": g.key, "fields": {"doi": {"value": f"10.9999/T{i}"}}}
        for i, g in enumerate(items)
    ]
    evidence = [
        {
            "kind": "http",
            "provider": "doi_ra",
            "query_interpretation": "doi:10.9999/t0",
            "outcome": "not_found",
        },
        {
            "kind": "http",
            "provider": "doi_ra",
            "query_interpretation": "doi:10.9999/t1",
            "outcome": "not_found",
        },
    ]
    dep = Deposit(tmp_path / "dep")
    _write(dep, f"{unreg.case_id}.bib", {"result": {"records": records}}, {"evidence": evidence})
    parts = [p for p in plan_partitions(CORPUS_DIR, EXTERNAL_DIR, None) if p.case_id == unreg.case_id]
    rows = {r["key"]: r for r in doi_typo_checks(parts, dep, "public", CORPUS_DIR)}
    assert rows[unreg.key]["status"] == "ok" and rows[unreg.key]["expected"] == "not_found"
    if other:
        assert rows[other[0].key]["status"] == "violated"


def test_doi_helpers() -> None:
    assert normalize_doi(" https://doi.org/10.1000/ABC ") == "10.1000/abc"
    assert normalize_doi("doi:10.1/x") == "10.1/x"
    ev: list[dict[str, Any]] = [
        {"kind": "http", "provider": "doi_ra", "query_interpretation": "doi:10.1/B", "outcome": "found"},
        {"kind": "http", "provider": "crossref", "query_interpretation": "doi:10.1/c", "outcome": "found"},
        {"kind": "http", "provider": "doi_ra", "query_interpretation": None, "outcome": "unavailable"},
    ]
    assert doi_ra_outcomes(ev) == {"10.1/b": "found"}


def test_latest_rows_and_checksums(tmp_path: Path) -> None:
    dep = Deposit(tmp_path)
    log = tmp_path / "log.jsonl"
    log.write_text('{"partition_id":"b","n":1}\n{"partition_id":"a","n":1}\n{"partition_id":"b","n":2}\n')
    rows = latest_rows(log)
    assert list(rows) == ["a", "b"] and rows["b"]["n"] == 2
    assert latest_rows(tmp_path / "missing.jsonl") == {}
    (tmp_path / "SHA256SUMS.json").write_text("{}")
    sums = deposit_checksums(dep)
    assert set(sums["files"]) == {"log.jsonl"}
    assert sums["files"]["log.jsonl"]["size"] == log.stat().st_size
