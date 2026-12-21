"""Reproducibility summaries, variants, ablation comparisons, targets, gates and the report."""

from __future__ import annotations

import gzip
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from citeproof_bench.report import (
    SECTIONS,
    build_report,
    evaluate_targets,
    gate_failures,
    load_targets,
    metrics_csv,
    render_html,
    render_markdown,
    report_hash,
)
from citeproof_bench.score.ablation import compare
from citeproof_bench.score.common import canonical_dumps, ratio_row
from citeproof_bench.score.items import ScoredRef
from citeproof_bench.score.repro import partition_repro, split_of, summarize_repro
from citeproof_bench.score.scorer import score_runs
from citeproof_bench.score.suite_e import load_suite_e
from citeproof_bench.variants import expand_grid, load_variants

Make = Callable[..., ScoredRef]


def _reps(
    hashes: list[str], *, ref: str | None, rt: str | None = None, online: str | None = None
) -> dict[str, Any]:
    reps = [
        {
            "exit_code": 0,
            "exports": {"json": "j", "sarif": "s", "csv": "c"},
            "hashseed": str(i),
            "result_hash": h,
        }
        for i, h in enumerate(hashes)
    ]
    extra: dict[str, Any] = {}
    if rt is not None:
        extra["round_trip"] = {"result_hash": rt}
    if online is not None:
        extra["online"] = {"replay_hash": online, "recorded_hash": hashes[0], "equal": online == hashes[0]}
    return {"extra": extra, "partition_id": "R-test-001.bib", "reference_result_hash": ref, "reps": reps}


def test_partition_repro() -> None:
    ok = partition_repro(_reps(["h"] * 5, ref="h", rt="h", online="h"))
    assert ok["reproducible"] and ok["reference"] == "equal" and ok["round_trip"] == "equal"
    assert ok["online_equals_replay"] == "equal" and ok["reasons"] == []
    bad = partition_repro(_reps(["h", "h", "x"], ref="h", rt="h", online="h"))
    assert not bad["reproducible"] and "result_hash_differs" in bad["reasons"]
    env = partition_repro(_reps(["h", "h"], ref=None, rt="h", online="h"))
    assert env["reference"] == "env_differs" and env["reproducible"]
    # A check that was not run is not a pass (regression: one replay without round trip or
    # online check used to count as reproducible).
    single = partition_repro(_reps(["h"], ref="h"))
    assert not single["reproducible"]
    assert single["reasons"] == ["insufficient_repetitions", "round_trip_not_run", "online_check_not_run"]
    assert single["round_trip"] == "not_run" and single["online_equals_replay"] == "not_run"
    missing = partition_repro(
        {
            **_reps(["h", "h"], ref="h", rt="h"),
            "extra": {"round_trip": {"result_hash": "h"}, "online": {"status": "no_recording"}},
        }
    )
    assert missing["online_equals_replay"] == "no_recording" and missing["reasons"] == [
        "online_check_not_run"
    ]
    assert split_of("R-validation-003.pdf-plainnat") == "validation"
    assert split_of("S-IEEEtran-dev") == "dev"
    assert split_of("X-P1.bbl") == "external"


def test_summarize_repro(tmp_path: Path) -> None:
    d = tmp_path / "run" / "partitions" / "R-test-001.bib"
    d.mkdir(parents=True)
    (d / "reps.json").write_bytes(canonical_dumps(_reps(["h"] * 2, ref="h", rt="h", online="h")))
    d2 = tmp_path / "run" / "partitions" / "R-test-002.bib"
    d2.mkdir(parents=True)
    (d2 / "reps.json").write_bytes(
        canonical_dumps({**_reps(["h"], ref="h"), "partition_id": "R-test-002.bib"})
    )
    s = summarize_repro([tmp_path / "run"])
    assert s["rate"]["numerator"] == 1 and s["rate"]["denominator"] == 2
    assert s["checks"]["round_trip"] == {"equal": 1, "not_run": 1}
    assert s["failures"] == [
        {
            "partition_id": "R-test-002.bib",
            "reasons": ["insufficient_repetitions", "round_trip_not_run", "online_check_not_run"],
        }
    ]
    assert s["cases"][0]["split"] == "test"
    other = tmp_path / "other.json"
    other.write_text(json.dumps({"cases": [{"partition_id": "R-test-001.bib", "result_hash": "h"}]}))
    assert summarize_repro([tmp_path / "run"], cross_machine=other)["cross_machine"] == {
        "equal": 1,
        "partitions": 1,
        "status": "compared",
    }


def test_variant_grids_and_files() -> None:
    upper = expand_grid(
        {
            "kind": "set_levels",
            "ablation": "A2",
            "key": "matching.upper",
            "levels": [8000, 12000],
            "default": 12000,
        }
    )
    assert [v.overrides for v in upper] == [("matching.upper=8000",)]
    subsets = expand_grid(
        {
            "kind": "provider_subsets",
            "ablation": "A4",
            "registries": ["crossref", "dblp"],
            "switches": ["doi_ra"],
        }
    )
    assert len(subsets) == 7
    faults = expand_grid(
        {"kind": "derived_faults", "ablation": "A5", "strict": True}, derived_sets=["crossref-timeout"]
    )
    assert faults[0].derived == "crossref-timeout" and faults[0].strict
    variants = load_variants(derived_sets=["crossref-timeout"])
    assert variants["default"].strict and variants["a1-sbmv-crossref"].matcher == "sbmv-crossref"
    assert variants["a8-title-medium"].profile == "a8-title-medium"
    assert "a5-crossref-timeout" in variants
    with pytest.raises(ValueError):
        expand_grid({"kind": "nope"})


def test_ablation_compare(make_ref: Make) -> None:
    base = [
        make_ref(key="a", verdict="UNRESOLVED", gold_tokens={"doi:1"}),
        make_ref(key="b", verdict="VERIFIED", link={"doi:2"}, gold_tokens={"doi:2"}),
        make_ref(key="c", verdict="VERIFIED", incomplete=False),
    ]
    var = [
        make_ref(key="a", verdict="LIKELY_FABRICATED", gold_tokens={"doi:1"}),
        make_ref(key="b", verdict="UNRESOLVED", gold_tokens={"doi:2"}),
        make_ref(key="c", verdict="VERIFIED", incomplete=True),
    ]
    c = compare(base, var)
    assert c["pairs"] == 2 and c["incomplete_dropped"] == 1
    acc = c["outcomes"]["accused"]
    assert (acc["b_variant_only"], acc["c_baseline_only"]) == (1, 0)
    assert acc["variant"]["numerator"] == 1 and acc["baseline"]["numerator"] == 0
    link = c["outcomes"]["link_correct_strict"]
    assert (link["b_variant_only"], link["c_baseline_only"]) == (0, 1)
    assert c["far_difference"]["value"] == "0.500000"


def _metric(suite: str, stratum: str, metric: str, num: int, den: int, split: str = "test") -> dict[str, Any]:
    return ratio_row(suite, split, stratum, "default", metric, num, den, upper_bound=True).jsonable()


def test_targets_pass_miss_not_measured() -> None:
    targets = {
        "split": "test",
        "targets": [
            {
                "id": "A",
                "title": "a",
                "level": "gate",
                "checks": [
                    {
                        "suite": "GFCWH",
                        "stratum": "all",
                        "metric": "far",
                        "field": "numerator",
                        "op": "==",
                        "threshold": 0,
                    },
                    {
                        "suite": "GFCWH",
                        "stratum": "all",
                        "metric": "far",
                        "field": "ci_hi",
                        "op": "<=",
                        "threshold": "0.01",
                    },
                ],
            },
            {
                "id": "B",
                "title": "b",
                "level": "gate",
                "checks": [
                    {
                        "suite": "GFCWH",
                        "stratum": "all",
                        "metric": "fier",
                        "field": "value",
                        "op": "<=",
                        "threshold": "0.01",
                    }
                ],
            },
            {
                "id": "C",
                "title": "c",
                "level": "tracked",
                "checks": [
                    {
                        "suite": "GFCWH",
                        "stratum_regex": "^d=",
                        "min_denominator": 10,
                        "metric": "far",
                        "field": "value",
                        "op": "<=",
                        "threshold": "0.1",
                    }
                ],
            },
            {
                "id": "D",
                "title": "d",
                "level": "gate",
                "checks": [
                    {
                        "suite": "GFCWH",
                        "stratum": "all",
                        "metric": "fvr",
                        "field": "value",
                        "op": "<=",
                        "threshold": "0.1",
                    }
                ],
            },
        ],
    }
    metrics = [
        _metric("GFCWH", "all", "far", 0, 1000),
        _metric("GFCWH", "all", "fier", 3, 100),
        _metric("GFCWH", "d=x", "far", 0, 50),
        _metric("GFCWH", "d=y", "far", 1, 5),  # below min_denominator: not selected
        _metric("GFCWH", "all", "fvr", 0, 0),  # 0/0: undefined
    ]
    rows = {r["target_id"]: r for r in evaluate_targets(targets, metrics)}
    assert rows["A"]["status"] == "pass"
    assert rows["B"]["status"] == "miss"
    assert rows["C"]["status"] == "pass"
    assert rows["D"]["status"] == "not_measured"
    report = {"gates": list(rows.values()), "metrics": metrics}
    assert [f["target_id"] for f in gate_failures(report, "release", targets)] == ["B", "D"]


def test_committed_targets_cover_t1_to_t28() -> None:
    t = load_targets()
    assert [x["id"] for x in t["targets"]] == [f"T{i}" for i in range(1, 29)]
    assert all(x["level"] in ("gate", "tracked") for x in t["targets"])


def _write_run(root: Path) -> None:
    pid = "R-test-001.bib"
    d = root / "partitions" / pid
    d.mkdir(parents=True)
    (root / "run.json").write_bytes(canonical_dumps({"spec": {"variant": {"name": "default"}}}))
    projection = {
        "config_hash": "c",
        "rules_hash": "r",
        "snapshot_id": "s",
        "result_hash": "h",
        "records": [
            {
                "record_id": "r1",
                "key": "k1",
                "logical_key": "key:k1",
                "title": "T",
                "title_confidence": "high",
            }
        ],
        "verifications": [
            {
                "record_id": "r1",
                "logical_key": "key:k1",
                "verdict": "VERIFIED",
                "link_tokens": ["doi:10.1/x"],
                "signals": [],
                "coverage": [{"provider": "crossref", "outcome": "found", "requests": 1, "relevant": True}],
                "incomplete": False,
                "best_rule": "validated_identifier_match",
                "retrievals": ["identifier"],
            }
        ],
        "corrections": [],
        "issues": [],
        "duplicate_groups": [],
        "related_links": [],
        "key_migrations": [],
        "logical_requests": {"crossref": {"identifier_lookup": 1}},
    }
    outcome = {
        "case_id": "R-test-001",
        "exit_code": 0,
        "partition_id": pid,
        "projection": projection,
        "split": "test",
        "style": None,
        "suite": "R",
        "track": "bib",
    }
    (d / "outcome.json.gz").write_bytes(gzip.compress(canonical_dumps(outcome), mtime=0))
    reps = _reps(["h"] * 2, ref="h", rt="h")
    reps["reps"][0]["volatile"] = {"wall_ns": 2_000_000_000, "cpu_ns": 1_000_000_000}
    (d / "reps.json").write_bytes(canonical_dumps(reps))


def _corpus(root: Path) -> Path:
    gold = root / "corpus" / "gold"
    gold.mkdir(parents=True)
    ref = {
        "case_id": "R-test-001",
        "key": "k1",
        "suite": "G",
        "gold_class": "genuine_clean",
        "split": "test",
        "gold_work": {"doi": "10.1/X"},
        "doi_present": True,
        "domain": "cs",
        "work_kind": "journal_article",
        "preferred_verdict": "VERIFIED",
        "acceptable_verdicts": ["VERIFIED_WITH_CORRECTIONS"],
        "unsafe_verdicts": ["LIKELY_FABRICATED"],
        "corruptions": [],
        "expected_diffs": [],
        "gold_fields": {},
    }
    (gold / "references.jsonl").write_text(json.dumps(ref) + "\n")
    for name in ("issues", "duplicates", "extraction", "cases"):
        (gold / f"{name}.jsonl").write_text("")
    return root / "corpus"


def test_score_and_report_end_to_end(tmp_path: Path) -> None:
    _write_run(tmp_path / "run")
    corpus = _corpus(tmp_path)
    score = score_runs([tmp_path / "run"], corpus_dir=corpus, external_gold=None)
    again = score_runs([tmp_path / "run"], corpus_dir=corpus, external_gold=None)
    assert canonical_dumps(score) == canonical_dumps(again)
    m = {(r["stratum"], r["metric"]): r for r in score["metrics"] if r["split"] == "test"}
    assert m[("all", "far")]["numerator"] == 0 and m[("all", "far")]["denominator"] == 1
    assert m[("suite=G+C", "identity_precision_strict")]["value"] == "1.000000"
    repro = summarize_repro([tmp_path / "run"])
    report = build_report(score, repro=repro, host={"cpu": "x"}, generated_at="t1")
    other = build_report(score, repro=repro, host={"cpu": "y"}, generated_at="t2")
    assert report["bench_result_hash"] == other["bench_result_hash"] == report_hash(report)
    assert report["headline"]["far"]["numerator"] == 0
    md = render_markdown(report)
    positions = [md.index(f"## {i}. {t}") for i, t in enumerate(SECTIONS, start=1)]
    assert positions == sorted(positions)
    html = render_html(report, md)
    assert "<script" not in html and "<table>" in html and 'scope="col"' in html
    csv_text = metrics_csv(report).decode()
    assert (
        csv_text.splitlines()[0]
        == "suite,split,stratum,variant,metric,unit,numerator,denominator,value,ci_lo,ci_hi,method"
    )
    gates = {g["target_id"]: g for g in report["gates"]}
    # zero accusations, but one reference cannot bound the FAR below 0.25%
    assert [c["status"] for c in gates["T1"]["checks"]] == ["pass", "fail"]
    assert gates["T1"]["status"] == "miss"
    assert gates["T7"]["status"] == "not_measured"  # no accusation and no fabricated item: 0/0


def test_suite_e_rows(tmp_path: Path) -> None:
    p = tmp_path / "metrics.csv"
    p.write_text(
        "suite,split,stratum,variant,metric,unit,numerator,denominator,value,method\n"
        "E,all,arxiv,blind,E7.silent_error_rate,field,3,100,0.030000,micro\n"
        "E,all,arxiv,blind,E2.strict.f1,entry,90,100,0.900000,micro\n"
        "E,all,arxiv,blind,E2.strict.f1,entry,,,0.850000,macro\n"
    )
    rows = load_suite_e(p)
    assert rows[0].ci95[0] is not None and rows[0].method == "clopper_pearson"
    assert rows[1].ci95 == (None, None) and rows[1].value == "0.900000"
    assert rows[2].metric == "E2.strict.f1[macro]"
    assert load_suite_e(tmp_path / "missing.csv") == []


def test_ablation_checks_apply_to_listed_variants() -> None:
    from citeproof_bench.score.ablation import evaluate_checks

    def row(name: str, accused: int, verdicts: dict[str, int], equal: int, same: int) -> dict[str, object]:
        return {
            "compare": {
                "outcomes": {
                    "accused": {
                        "baseline": {"numerator": 0, "denominator": 9},
                        "variant": {"numerator": accused, "denominator": 9},
                    }
                }
            },
            "result_hash_equal_baseline": {"equal": equal, "partitions": 3},
            "variant": name,
            "verdict_counts": verdicts,
            "verdict_equal_baseline": {"equal": same, "references": 9},
        }

    rows = [
        row("warm", 0, {"VERIFIED": 9}, 1, 9),
        row("empty", 0, {"NOT_CHECKED": 4, "UNRESOLVED": 5}, 0, 0),
    ]
    checks = evaluate_checks(
        [
            {"check": "result_hash_equal", "variants": ["warm"]},
            {"check": "verdict_equal", "variants": ["warm"]},
            {"check": "offline_empty", "variants": ["empty"]},
            "far_not_increase",
        ],
        rows,
    )
    got = [(c["check"], c["variant"], c["passed"]) for c in checks]
    assert got == [
        ("result_hash_equal", "warm", False),
        ("verdict_equal", "warm", True),
        ("offline_empty", "empty", True),
        ("far_not_increase", "warm", True),
        ("far_not_increase", "empty", True),
    ]
    bad = evaluate_checks(["offline_empty"], [row("warm", 1, {"VERIFIED": 9}, 3, 9)])
    assert bad[0]["passed"] is False and bad[0]["other_verdicts"] == {"VERIFIED": 9}


def test_measured_failure_outranks_undefined_stratum() -> None:
    def m(stratum: str, num: int | None, den: int, value: str | None) -> dict[str, Any]:
        return {
            "suite": "K",
            "split": "test",
            "variant": "default",
            "metric": "issue_precision",
            "stratum": stratum,
            "numerator": num,
            "denominator": den,
            "value": value,
        }

    targets = {
        "split": "test",
        "targets": [
            {
                "id": "T99",
                "level": "gate",
                "title": "per rule precision",
                "checks": [
                    {
                        "suite": "K",
                        "metric": "issue_precision",
                        "stratum_regex": "^rule=",
                        "op": ">=",
                        "threshold": 0.95,
                    }
                ],
            }
        ],
    }
    mixed = [m("rule=A", 9, 16, "0.562500"), m("rule=B", 0, 0, None)]
    assert evaluate_targets(targets, mixed)[0]["status"] == "miss"
    passing = [m("rule=A", 16, 16, "1.000000"), m("rule=B", 0, 0, None)]
    assert evaluate_targets(targets, passing)[0]["status"] == "not_measured"
    assert evaluate_targets(targets, passing[:1])[0]["status"] == "pass"
    # Pre-registered empty-stratum rule: a 0/0 stratum counts as passed and is listed.
    targets["targets"][0]["checks"][0]["empty_stratum"] = "pass_reported"
    got = evaluate_targets(targets, passing)[0]
    assert got["status"] == "pass"
    assert got["checks"][0]["empty_strata"] == ["rule=B"]
    assert evaluate_targets(targets, mixed)[0]["status"] == "miss"
    only_empty = [m("rule=B", 0, 0, None)]
    assert evaluate_targets(targets, only_empty)[0]["status"] == "pass"


def test_ablation_readout_table() -> None:
    from citeproof_bench.report import _readout_table

    row = {"far": {"numerator": 0, "denominator": 9, "value": "0.000000"}}
    a = {
        "variants": [
            {"variant": "v1", "baseline": row, "readouts": {"far": {"numerator": 1, "denominator": 9}}},
            {"variant": "v2", "baseline": row, "readouts": {}},
        ]
    }
    assert _readout_table(a) == [
        "| Variant | far |",
        "|---|---|",
        "| baseline (default) | 0/9 |",
        "| v1 | 1/9 |",
        "| v2 |  |",
    ]
    assert _readout_table({"variants": []}) == []
