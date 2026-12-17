"""The gate command and report integrity, the smoke gate, report comparison, post-hoc gold
adjudication, ablation plan validation and the A1 matcher variants."""

from __future__ import annotations

import inspect
import json
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from citeproof_bench import report as report_mod
from citeproof_bench.adjudicate import (
    PROBE,
    apply_adjudications,
    gold_row_sha256,
    load_adjudications,
    probe_unindexed,
    qualifying_records,
)
from citeproof_bench.cli import app
from citeproof_bench.report import (
    ReportIntegrityError,
    check_report,
    compare_reports,
    compare_section,
    evaluate_targets,
    gate_failures,
    load_targets,
    report_hash,
    smoke_targets,
)
from citeproof_bench.score.ablation import _pick, load_plan
from citeproof_bench.score.common import ratio_row
from typer.testing import CliRunner

runner = CliRunner()


def _m(
    suite: str, stratum: str, metric: str, num: int, den: int | None, split: str = "test"
) -> dict[str, Any]:
    if den is None:
        return {
            "suite": suite,
            "split": split,
            "stratum": stratum,
            "variant": "default",
            "metric": metric,
            "unit": "count",
            "numerator": num,
            "denominator": None,
            "value": str(num),
            "ci95": [None, None],
            "method": "count",
            "ub95": None,
        }
    return ratio_row(suite, split, stratum, "default", metric, num, den, upper_bound=True).jsonable()


TARGETS: dict[str, Any] = {
    "split": "test",
    "targets": [
        {
            "id": "A",
            "title": "far",
            "level": "gate",
            "requires_accusations": True,
            "checks": [
                {
                    "suite": "GFCWH",
                    "stratum": "all",
                    "metric": "far",
                    "field": "numerator",
                    "op": "==",
                    "threshold": 0,
                }
            ],
        },
        {
            "id": "B",
            "title": "fier",
            "level": "gate",
            "checks": [
                {
                    "suite": "GFCWH",
                    "stratum": "all",
                    "metric": "fier",
                    "field": "value",
                    "op": "<=",
                    "threshold": "0.1",
                }
            ],
        },
    ],
}


def _report(metrics: list[dict[str, Any]], targets: dict[str, Any] = TARGETS) -> dict[str, Any]:
    doc: dict[str, Any] = {"metrics": metrics, "gates": evaluate_targets(targets, metrics), "volatile": {}}
    doc["bench_result_hash"] = report_hash(doc)
    return doc


# ============================================================================ targets


def test_zero_accusation_targets_are_not_informative() -> None:
    quiet = [
        _m("GFCWH", "all", "far", 0, 500),
        _m("GFCWH", "all", "fier", 1, 100),
        _m("all", "all", "accusations_any_class", 0, 900),
    ]
    rows = {r["target_id"]: r for r in evaluate_targets(TARGETS, quiet)}
    assert rows["A"]["status"] == "not_informative" and not rows["A"]["passed"]
    assert "could not fail" in rows["A"]["note"]
    assert rows["B"]["status"] == "pass"
    # an accusation of any class (here of a fabricated reference) makes the zero-FAR pass informative
    loud = [*quiet[:2], _m("all", "all", "accusations_any_class", 3, 900)]
    assert {r["target_id"]: r["status"] for r in evaluate_targets(TARGETS, loud)}["A"] == "pass"
    # without the count the target is not measured
    assert {r["target_id"]: r["status"] for r in evaluate_targets(TARGETS, quiet[:2])}["A"] == "not_measured"


def test_check_report_detects_missing_metrics_hash_and_tampered_gates() -> None:
    good = _report([_m("GFCWH", "all", "far", 0, 10), _m("GFCWH", "all", "fier", 0, 10)])
    check_report(good, TARGETS)
    with pytest.raises(ReportIntegrityError, match="no metric rows"):
        check_report({}, TARGETS)
    with pytest.raises(ReportIntegrityError, match="no bench_result_hash"):
        check_report({k: v for k, v in good.items() if k != "bench_result_hash"}, TARGETS)
    tampered = json.loads(json.dumps(good))
    tampered["gates"][1]["passed"] = not tampered["gates"][1]["passed"]
    with pytest.raises(ReportIntegrityError, match="does not match"):
        check_report(tampered, TARGETS)
    tampered["bench_result_hash"] = report_hash(tampered)
    with pytest.raises(ReportIntegrityError, match="stored gates differ"):
        check_report(tampered, TARGETS)
    no_gates = {k: v for k, v in good.items() if k != "gates"}
    no_gates["bench_result_hash"] = report_hash(no_gates)
    with pytest.raises(ReportIntegrityError, match="stored gates differ"):
        check_report(no_gates, TARGETS)
    # the failures are recomputed from the metrics, never read from the stored gates
    failing = _report([_m("GFCWH", "all", "far", 0, 10), _m("GFCWH", "all", "fier", 5, 10)])
    failing["gates"] = []
    # A: no accusation count in the report, so not measured; B: the FIER misses
    assert [f["target_id"] for f in gate_failures(failing, "release", TARGETS)] == ["A", "B"]
    with pytest.raises(ValueError):
        gate_failures(failing, "nightly", TARGETS)


def _invoke(tmp_path: Path, doc: Any, *args: str) -> Any:
    path = tmp_path / "bench-report.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return runner.invoke(app, ["gate", str(path), *args])


def test_gate_command_exit_codes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(report_mod, "load_targets", lambda: TARGETS)
    good = _report(
        [
            _m("GFCWH", "all", "far", 0, 10),
            _m("GFCWH", "all", "fier", 0, 10),
            _m("all", "all", "accusations_any_class", 2, 20),
        ]
    )
    res = _invoke(tmp_path, good)
    assert res.exit_code == 0, res.output
    assert "gate release: passed" in res.output
    # an empty report, or one without gates, can never pass
    assert _invoke(tmp_path, {}).exit_code == 3
    no_gates = {k: v for k, v in good.items() if k != "gates"}
    no_gates["bench_result_hash"] = report_hash(no_gates)
    assert _invoke(tmp_path, no_gates).exit_code == 3
    assert _invoke(tmp_path, [1, 2]).exit_code == 3
    # a report whose metrics fail cannot be passed by editing its stored gates
    bad = _report([_m("GFCWH", "all", "far", 0, 10), _m("GFCWH", "all", "fier", 5, 10)])
    for g in bad["gates"]:
        g["passed"], g["status"] = True, "pass"
    assert _invoke(tmp_path, bad).exit_code == 3
    bad["bench_result_hash"] = report_hash(bad)
    assert _invoke(tmp_path, bad).exit_code == 3
    # a well-formed report with a failing metric fails the gate
    res = _invoke(tmp_path, _report([_m("GFCWH", "all", "far", 0, 10), _m("GFCWH", "all", "fier", 5, 10)]))
    assert res.exit_code == 1 and "B" in res.output
    # smoke on a malformed report: integrity error, not a traceback
    res = _invoke(tmp_path, {}, "--level", "smoke")
    assert (res.exit_code == 3 and res.exception is None) or isinstance(res.exception, SystemExit)
    assert _invoke(tmp_path, good, "--level", "weekly").exit_code == 2
    unreadable = tmp_path / "broken.json"
    unreadable.write_text("{not json", encoding="utf-8")
    assert runner.invoke(app, ["gate", str(unreadable)]).exit_code == 3


def test_committed_smoke_gate_can_pass_on_a_clean_smoke_report() -> None:
    targets = load_targets()
    smoke = targets["smoke"]
    assert smoke["split"] == "dev" and len(smoke["partitions"]) == 20
    clean = [
        _m("GFCWH", "all", "far", 0, 300, split="dev"),
        _m("GFCWH", "all", "unsafe_verdict_rate", 0, 300, split="dev"),
        _m("D", "all", "cannot_link_violations", 0, None, split="dev"),
        _m("privacy", "all", "policy_violations", 0, None, split="all"),
        _m("privacy", "all", "canary_hits", 0, None, split="all"),
        _m("repro", "all", "reproducibility_rate", 20, 20, split="all"),
    ]
    rows = smoke_targets(targets, clean)
    assert [r["target_id"] for r in rows] == ["S1", "S2", "S3", "S4", "S5"]
    assert all(r["passed"] for r in rows), rows
    doc = _report(clean, targets)
    assert gate_failures(doc, "smoke", targets) == []
    # no smoke check reads suite X or the cross-machine leg
    for t in smoke["targets"]:
        for c in t["checks"]:
            assert c["suite"] != "X" and c["metric"] != "cross_machine_equal_rate"
    dirty = [*clean[:1], _m("GFCWH", "all", "unsafe_verdict_rate", 2, 300, split="dev"), *clean[2:]]
    assert [f["target_id"] for f in gate_failures(_report(dirty, targets), "smoke", targets)] == ["S2"]


def test_smoke_partitions_are_listed_by_the_runner() -> None:
    from citeproof_bench.runner import smoke_partitions

    assert smoke_partitions() == sorted(load_targets()["smoke"]["partitions"])


# ============================================================================ comparison


def test_compare_reports_lists_changed_added_and_removed_rows() -> None:
    old = {"metrics": [_m("D", "all", "a", 1, 2), _m("D", "all", "b", 1, 2), _m("D", "all", "gone", 1, 1)]}
    new = {"metrics": [_m("D", "all", "a", 1, 2), _m("D", "all", "b", 2, 2), _m("D", "all", "new", 0, 1)]}
    changes = compare_reports(old, new)
    assert [(c["change"], c["metric"]) for c in changes] == [
        ("changed", "D|test|all|default|b"),
        ("removed", "D|test|all|default|gone"),
        ("added", "D|test|all|default|new"),
    ]
    assert changes[0]["old_ratio"] == {"denominator": 2, "numerator": 1, "value": "0.500000"}
    assert changes[1]["new_ratio"] is None and changes[2]["old_ratio"] is None
    md = "\n".join(compare_section(changes))
    assert "## Changes against the previous report" in md
    assert "| removed | D\\|test\\|all\\|default\\|gone | 1/1 | - |" in md
    assert "Metric (suite, split, stratum, variant, metric)" in md
    assert compare_reports(old, old) == []
    assert "No metric row changed." in compare_section([])
    # the report renders the section when a comparison was made
    src = Path(report_mod.__file__).read_text(encoding="utf-8")
    assert "L += compare_section(changes)" in src


# ============================================================================ adjudication


def _gold(**kw: Any) -> dict[str, Any]:
    row = {
        "case_id": "R-test-001",
        "key": "bowlby1988",
        "gold_class": "genuine_unindexed",
        "gold_fields": {
            "title": "A Secure Base",
            "year": 1988,
            "authors": [{"family": "Bowlby", "initials": "J"}],
        },
        "gold_work": None,
        "preferred_verdict": "UNRESOLVED",
        "acceptable_verdicts": ["UNRESOLVED"],
        "unsafe_verdicts": ["VERIFIED"],
    }
    row.update(kw)
    return row


def _rec(doi: str, title: str, kind: str, year: int, families: list[str]) -> dict[str, Any]:
    return {
        "DOI": doi,
        "title": [title],
        "type": kind,
        "issued": {"date-parts": [[year]]},
        "author": [{"family": f} for f in families],
    }


def test_qualifying_records_rules() -> None:
    gold = _gold()
    recs = [
        _rec("10.4324/B", "A Secure Base", "book", 2005, ["Bowlby"]),  # reprint: book, author agrees
        _rec("10.4324/A", "A secure base", "monograph", 1988, ["Bowlby"]),
        _rec("10.1/review", "A Secure Base", "journal-article", 1988, ["Bowlby"]),  # not a book
        _rec("10.1/other", "A Secure Base", "book", 1988, ["Holmes"]),  # another author
        _rec("10.1/chap", "A Secure Base", "book-chapter", 1990, ["Bowlby"]),  # chapter, other year
        _rec("10.1/title", "A Secure Basis", "book", 1988, ["Bowlby"]),  # another title
    ]
    hits = qualifying_records(gold, recs)
    assert [h["doi"] for h in hits] == ["10.4324/a", "10.4324/b"]
    assert [h["year_equal"] for h in hits] == [True, False]
    # an anonymous gold author needs an equal year instead
    anon = _gold(gold_fields={"title": "A Secure Base", "year": 1988, "authors": [{"family": "Anon"}]})
    assert [h["doi"] for h in qualifying_records(anon, recs)] == ["10.1/other", "10.4324/a"]
    assert qualifying_records(_gold(gold_fields={"title": ""}), recs) == []


def test_probe_and_apply_adjudications(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from citeproof_bench import adjudicate

    row = _gold()
    other = _gold(key="clean", gold_class="genuine_clean")
    (tmp_path / "R-test-001.bib.cpsnap").write_bytes(b"")
    monkeypatch.setattr(
        adjudicate,
        "_case_records",
        lambda bundles: [_rec("10.4324/A", "A Secure Base", "book", 1988, ["Bowlby"])] if bundles else [],
    )
    entries = probe_unindexed([row, other], tmp_path)
    assert len(entries) == 1
    e = entries[0]
    assert e["procedure"] == PROBE and e["post_hoc"] is True
    assert e["changes"]["gold_class"] == "genuine_clean" and e["changes"]["gold_work"]["doi"] == "10.4324/a"
    assert e["previous"]["gold_class"] == "genuine_unindexed"
    assert e["gold_sha256"] == gold_row_sha256(row)
    refs = {("R-test-001", "bowlby1988"): dict(row), ("R-test-001", "clean"): dict(other)}
    assert apply_adjudications(refs, entries) == {"applied": 1, "stale": 0}
    new = refs[("R-test-001", "bowlby1988")]
    assert new["gold_class"] == "genuine_clean" and new["adjudication"]["procedure"] == PROBE
    assert "VERIFIED" not in new["unsafe_verdicts"]
    # an entry whose gold row changed is stale and is not applied
    refs2 = {("R-test-001", "bowlby1988"): _gold(gold_fields={"title": "Changed"})}
    assert apply_adjudications(refs2, entries) == {"applied": 0, "stale": 1}
    assert refs2[("R-test-001", "bowlby1988")]["gold_class"] == "genuine_unindexed"
    log = tmp_path / "logs"
    log.mkdir()
    (log / "a.jsonl").write_text("\n".join(json.dumps(x) for x in entries) + "\n\n", encoding="utf-8")
    assert load_adjudications(log) == entries
    assert load_adjudications(tmp_path / "missing") == []


def test_committed_adjudication_log_applies_to_the_committed_gold() -> None:
    from citeproof_bench.score.common import GoldSet

    gold = GoldSet.load()
    assert gold.adjudications["stale"] == 0 and gold.adjudications["applied"] >= 1
    applied = [r for r in gold.references.values() if r.get("adjudication")]
    tracked = list(gold.track_references.values())
    # an entry that builds on an earlier one changes the same row twice
    assert len(applied) + len(tracked) <= gold.adjudications["applied"]
    assert all(r["adjudication"]["post_hoc"] for r in [*applied, *tracked])
    by_procedure: dict[str, list[dict[str, object]]] = {}
    for r in [*applied, *tracked]:
        by_procedure.setdefault(str(r["adjudication"]["procedure"]), []).append(r)
    assert all(r["gold_class"] == "genuine_clean" for r in by_procedure.get("unindexed-registry-probe@3", []))
    # track-level rows change typeset tracks only, never the .bib track
    assert tracked and all(r["gold_class"] == "genuine_clean" for r in tracked)
    assert all(
        r["adjudication"]["procedure"] in ("identifier-visibility@3", "registry-evidence-review@2")
        for r in tracked
    )
    visibility = [r for r in tracked if r["adjudication"]["procedure"] == "identifier-visibility@3"]
    assert {str(r["adjudication"]["previous"]["gold_class"]) for r in visibility} == {
        "genuine_broken_doi",
        "identifier_conflict",
        "wrong_doi",
    }
    assert GoldSet.load(adjudications=None).adjudications == {}


def test_identifier_visibility_rows_are_rechecked_against_the_case_files() -> None:
    """An independent check of every committed identifier-visibility entry: the offending
    identifier really is absent from the track's ``\\bibitem`` (looked up again here with a plain
    substring search), it is present in the ``.bib`` entry, and the entry names a typeset
    track only."""
    import re

    from citeproof_bench.adjudicate import ADJUDICATION_DIR, TYPESET_TRACKS
    from citeproof_bench.score.common import DATA_DIR

    rows = [
        json.loads(line)
        for line in (ADJUDICATION_DIR / "identifier-visibility.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip()
    ]
    assert len(rows) == 208
    cases = DATA_DIR / "corpus" / "cases"
    for row in rows:
        assert row["track"] in TYPESET_TRACKS and row["changes"]["gold_class"] == "genuine_clean"
        case = cases / row["case_id"]
        bib = case.joinpath("refs.bib").read_text(encoding="utf-8").lower()
        bbl = case.joinpath(TYPESET_TRACKS[row["track"]]).read_text(encoding="utf-8")
        start = bbl.index("\\bibitem")
        items = re.split(r"\\bibitem", bbl[start:])
        mine = [it for it in items if "{" + row["key"] + "}" in it[:400]]
        assert len(mine) == 1, (row["case_id"], row["key"])
        flat = re.sub(r"[\s{}~]|\\-|\\penalty0|\\allowbreak", "", mine[0].lower()).replace("\\_", "_")
        for ev in row["evidence"]:
            ident = str(ev["identifier"]).lower()
            assert ident in bib
            assert ident.replace(" ", "") not in flat, (row["case_id"], row["key"], ident)


# ============================================================================ ablation plans


def test_ablation_plan_variant_selection_is_validated(tmp_path: Path) -> None:
    names = ["a1-a", "a2-b", "a3-x", "a3-y"]
    assert _pick({"variants": {"prefix": "a3-"}}, names) == ["a3-x", "a3-y"]
    assert _pick({"variants": {"prefix": "a3-", "exclude": ["a3-y"]}}, names) == ["a3-x"]
    assert _pick({"variants": ["a2-b"]}, names) == ["a2-b"]
    bad: dict[str, Any]
    for bad in (
        {"variants": {"names": ["a3-x"]}},  # a typo must not select the whole registry
        {"variants": {}},
        {"variants": {"prefix": ""}},
        {"variants": {"prefix": "a9-"}},
        {"variants": ["a9-z"]},
        {"variants": []},
        {"variants": "a3-x"},
    ):
        with pytest.raises(ValueError):
            _pick(bad, names)
    plan = tmp_path / "p.yaml"
    plan.write_text("ablation: A3\nvariants: {prefix: a3-}\nreadout: [far]\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unknown keys"):
        load_plan(plan)
    plan.write_text("title: x\n", encoding="utf-8")
    with pytest.raises(ValueError, match="not an ablation plan"):
        load_plan(plan)


def test_committed_ablation_plans_select_variants() -> None:
    from citeproof_bench.score.common import DATA_DIR
    from citeproof_bench.variants import load_variants

    names = sorted(load_variants(derived_sets=["crossref-timeout"]))
    plans = sorted((DATA_DIR / "ablations").glob("*.yaml"))
    assert plans
    for p in plans:
        plan = load_plan(p)
        if plan["ablation"] == "A5":
            continue  # its variants exist once the fault-injected sets are derived
        assert _pick(plan, names), p.name


# ============================================================================ A1 matcher variants


def test_resolver_signatures_the_matcher_variants_rely_on() -> None:
    from citeproof.core.matching import resolver
    from citeproof.core.verdict import policy

    params = list(inspect.signature(resolver._assess).parameters)
    assert params[:5] == ["record_id", "entry", "member", "cluster_id", "cfg"]
    alt = list(inspect.signature(policy._alternatives).parameters)
    assert alt == ["resolution", "best", "cfg", "extra"]
    assert {"candidate", "view"} <= set(resolver._Member.__dataclass_fields__)


def test_assess_inputs_positional_and_keyword() -> None:
    from citeproof_bench.variants import _assess_inputs

    assert _assess_inputs(("r", "E", "M", "c", "C"), {"id_candidate": True}) == ("E", "M", "C")
    assert _assess_inputs(("r",), {"entry": "E", "member": "M", "cluster_id": "c", "cfg": "C"}) == (
        "E",
        "M",
        "C",
    )


def test_decision_functions(monkeypatch: pytest.MonkeyPatch) -> None:
    from citeproof_bench.variants import _exact_title, _jaccard, _levenshtein, _rule_baseline

    e = SimpleNamespace(title_keys=("deep learning",))
    assert _exact_title(e, SimpleNamespace(title_keys=("deep learning", "x")), None, None)
    assert not _exact_title(e, SimpleNamespace(title_keys=("deep learnin",)), None, None)
    assert _jaccard("a b c", "b c d") == 0.5
    assert _jaccard("", "a") == 0.0
    assert _levenshtein("kitten", "sitting") == round(1 - 3 / 7, 6)
    assert _levenshtein("same", "same") == 1.0

    from citeproof.config.models import MatchingConfig

    cfg = MatchingConfig()

    def view(title: str, families: tuple[str, ...], year: int | None) -> Any:
        return SimpleNamespace(
            title_keys=(title,),
            author_families=families,
            year=year,
            years=() if year is None else (year,),
        )

    import citeproof.core.matching.comparators as comp

    entry = view("a study of things", ("smith",), 2001)
    same = view("a study of things", ("smith",), 2002)
    far_year = view("a study of things", ("smith",), 2005)
    other_author = view("a study of things", ("jones",), 2001)
    other_title = view("something else entirely", ("smith",), 2001)
    monkeypatch.setattr(
        comp,
        "title_similarity",
        lambda a, b: (
            (1.0, a.title_keys[0], b.title_keys[0]) if a.title_keys == b.title_keys else (0.1, "", "")
        ),
    )
    monkeypatch.setattr(comp, "year_gap", lambda a, b: abs(a.year - b.year))
    monkeypatch.setattr(comp, "families_compatible", lambda a, b: a == b)
    assert _rule_baseline(entry, same, None, cfg)
    assert not _rule_baseline(entry, far_year, None, cfg)
    assert not _rule_baseline(entry, other_author, None, cfg)
    assert not _rule_baseline(entry, other_title, None, cfg)
    assert not _rule_baseline(entry, view("a study of things", (), 2001), None, cfg)


@dataclass(frozen=True)
class _Assessment:
    result: Any
    resolves_elsewhere: bool = False


def test_patch_decision_rewrites_the_decision_and_keeps_competitors(monkeypatch: pytest.MonkeyPatch) -> None:
    from citeproof_bench.variants import _patch_decision

    from citeproof.core.matching import resolver
    from citeproof.core.verdict import policy
    from citeproof.model.enums import MatchDecision
    from citeproof.model.matching import MatchResult

    def result(decision: MatchDecision) -> MatchResult:
        return MatchResult(
            record_id="r",
            candidate_id="crossref:a",
            work_cluster_id="doi:10.1/a",
            comparisons=(),
            constraints=(),
            total_weight=1000,
            upper_threshold=12000,
            lower_threshold=4000,
            decision=decision,
            trace=(),
        )

    calls: list[tuple[Any, ...]] = []

    def fake_assess(*args: Any, **kwargs: Any) -> _Assessment:
        return _Assessment(result(MatchDecision.NON_MATCH), resolves_elsewhere=kwargs.get("elsewhere", False))

    def fake_alternatives(resolution: Any, best: Any, cfg: Any, extra: Any = ()) -> tuple[Any, ...]:
        calls.append(tuple(extra))
        return ()

    monkeypatch.setattr(resolver, "_assess", fake_assess)
    monkeypatch.setattr(policy, "_alternatives", fake_alternatives)
    seen: list[Any] = []

    def decide(entry: Any, view: Any, candidate: Any, cfg: Any) -> bool:
        seen.append((entry, view, candidate, cfg))
        return True

    _patch_decision("demo", decide)
    member = SimpleNamespace(view="V", candidate="C")
    assess: Any = resolver._assess
    alternatives: Any = policy._alternatives
    a = assess("r", "E", member, "c", "CFG")
    assert a.result.decision is MatchDecision.MATCH
    assert a.result.trace[-1].rule == "bench.matcher_variant@1" and a.result.trace[-1].detail == "demo"
    assert seen == [("E", "V", "C", "CFG")]
    # the identifier check is kept: a candidate whose identifier resolves elsewhere stays NON_MATCH
    b = assess("r", "E", member, "c", "CFG", elsewhere=True)
    assert b.result.decision is MatchDecision.NON_MATCH
    resolution = SimpleNamespace(competitors=(SimpleNamespace(candidate_id="crossref:low"),))
    alternatives(resolution, None, None, ("x",))
    assert calls == [("x", "crossref:low")]


def test_matcher_variant_entry_point_usage() -> None:
    from citeproof_bench.variants import MATCHER_VARIANTS, main

    assert main([]) == 2
    assert main(["matcher", "exact-title", "check"]) == 2
    assert main(["matcher", "nope", "--", "check"]) == 2
    assert sorted(MATCHER_VARIANTS) == [
        "exact-title",
        "rule-baseline",
        "sbmv-crossref",
        "title-jaccard",
        "title-levenshtein",
    ]
