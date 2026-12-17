"""Hand-computed checks of the metric functions of suites D, S, K, the syntax stratum, field
corrections, requests, the Badalova & Mayr comparison, reference-unit rates, per-track design
detectability, input DOI detection and the extraction held-out strata."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from citeproof_bench.score.common import GoldSet, MetricRow, Projection
from citeproof_bench.score.consistency import consistency_rows, syntax_rows
from citeproof_bench.score.correction import correction_rows
from citeproof_bench.score.duplicates import duplicate_rows
from citeproof_bench.score.external import external_section
from citeproof_bench.score.extraction import DEVELOPMENT_DOCUMENTS, DocScore, aggregate
from citeproof_bench.score.fabricated import detectable_on_track, fabricated_rows
from citeproof_bench.score.identity import _clusters
from citeproof_bench.score.items import ScoredRef, attach_input_dois, input_doi_map, source_file
from citeproof_bench.score.requests import request_rows
from citeproof_bench.score.style import style_rows
from citeproof_bench.score.verdict import listing, reference_unit_rows, unresolved_rows

Make = Callable[..., ScoredRef]


def _by(rows: Sequence[MetricRow]) -> dict[tuple[str, str], MetricRow]:
    return {(r.stratum, r.metric): r for r in rows}


def _nd(row: MetricRow) -> tuple[int | None, int | None, str | None]:
    return (row.numerator, row.denominator, row.value)


def _proj(
    pid: str, case: str, suite: str, track: str, data: Mapping[str, Any], *, style: str | None = None
) -> Projection:
    return Projection(pid, case, suite, "test", track, style, 0, data)


# ============================================================================ suite D


def test_duplicate_rows_hand_computed() -> None:
    gold = GoldSet(
        duplicates={
            "D-test-001": {
                "groups": [
                    {"keys": ["key:a", "key:b"], "duplicate_class": "confirmed", "canonical_key": "key:a"},
                    {"keys": ["key:c", "key:d"], "duplicate_class": "probable", "canonical_key": "key:c"},
                ],
                "cannot_link": [["key:a", "key:e"]],
                "related": [
                    {"a": "key:c", "b": "key:e", "kind": "version"},
                    {"a": "key:b", "b": "key:e", "kind": "unrelated"},
                ],
                "migration_map": {"key:b": "key:a"},
            }
        }
    )
    data = {
        "records": [{"logical_key": f"key:{k}"} for k in "abcde"],
        "duplicate_groups": [
            {
                "members": ["key:a", "key:b", "key:e"],
                "class": "confirmed",
                "canonical": "key:a",
                "refused_merges": 1,
            },
            {"members": ["key:c", "key:d"], "class": "probable", "canonical": "key:d"},
        ],
        "related_links": [["key:c", "key:e", "version"]],
        "key_migrations": [["b", "a"]],
        "issues": [],
    }
    rows, details = duplicate_rows(
        "test", "default", [_proj("D-test-001.bib", "D-test-001", "D", "bib", data)], gold
    )
    m = _by(rows)
    # gold pairs {ab, cd}; predicted {ab, ae, be, cd}
    assert _nd(m[("all", "pair_precision")]) == (2, 4, "0.500000")
    assert _nd(m[("all", "pair_recall")]) == (2, 2, "1.000000")
    assert _nd(m[("all", "pair_f1")]) == (4, 6, "0.666667")
    assert _nd(m[("all", "confirmed_pair_recall")]) == (1, 1, "1.000000")
    assert _nd(m[("all", "confirmed_pair_precision")]) == (1, 3, "0.333333")
    assert _nd(m[("all", "probable_pair_precision")]) == (1, 1, "1.000000")
    assert _nd(m[("all", "class_exact_accuracy")]) == (2, 2, "1.000000")
    # B-cubed precision (2/3 + 2/3 + 1 + 1 + 1/3) / 5 = 11/15, recall 1, F1 11/13
    assert m[("all", "bcubed_precision")].value == "0.733333"
    assert m[("all", "bcubed_recall")].value == "1.000000"
    assert m[("all", "bcubed_f1")].value == "0.846154"
    assert _nd(m[("all", "exact_group_rate")]) == (1, 2, "0.500000")
    assert _nd(m[("all", "canonical_accuracy")]) == (0, 1, "0.000000")
    assert _nd(m[("all", "migration_map_exact")]) == (1, 1, "1.000000")
    assert m[("all", "cannot_link_violations")].numerator == 1
    assert m[("all", "hard_negative_merges")].numerator == 1
    assert m[("all", "refused_merges_logged")].numerator == 1
    assert _nd(m[("kind=version", "related_precision")]) == (1, 1, "1.000000")
    assert _nd(m[("all", "related_recall")]) == (1, 1, "1.000000")
    # no key collision in the gold: 0/0 is null, never 0 or 1
    assert _nd(m[("all", "key_collision_recall")]) == (0, 0, None)
    assert details[0]["migration_equal"] is True
    assert duplicate_rows("test", "default", [], gold) == ([], [])


# ============================================================================ suite S


def test_style_rows_hand_computed() -> None:
    gold = GoldSet(
        issues={
            "S-plainnat-test": [
                {
                    "suite": "S",
                    "polarity": "expected",
                    "rule_ids": ["CP-STYLE-001"],
                    "logical_key": "key:a",
                    "code": "S-CASE",
                },
                {
                    "suite": "S",
                    "polarity": "expected",
                    "rule_ids": ["CP-STYLE-005"],
                    "logical_key": "key:b",
                    "code": "S-DASH",
                },
                {
                    "suite": "S",
                    "polarity": "forbidden",
                    "rule_ids": ["CP-STYLE-001", "CP-STYLE-002", "CP-STYLE-005", "CP-STYLE-008"],
                    "logical_key": "key:c",
                    "code": "CONTROL",
                },
            ],
            "S-unsrt-test": [
                {
                    "suite": "S",
                    "polarity": "expected",
                    "rule_ids": ["CP-STYLE-001"],
                    "logical_key": "key:a",
                    "code": "S-CASE",
                },
                {
                    "suite": "S",
                    "polarity": "expected",
                    "rule_ids": ["CP-STYLE-005"],
                    "logical_key": "key:b",
                    "code": "S-DASH",
                },
            ],
        }
    )
    ok = _proj(
        "S-plainnat-test",
        "S-plainnat-test",
        "S",
        "bib",
        {
            "renders": [{"engine": "bibtex", "status": "ok"}],
            "issues": [
                {"rule_id": "CP-STYLE-001", "logical_key": "key:a"},
                {"rule_id": "CP-STYLE-005", "logical_key": "key:c"},
                {"rule_id": "CP-STYLE-003", "logical_key": "key:a"},  # not a scored style rule
            ],
        },
        style="plainnat",
    )
    failed = _proj(
        "S-unsrt-test",
        "S-unsrt-test",
        "S",
        "bib",
        {"renders": [{"engine": "bibtex", "status": "failed"}], "issues": []},
        style="unsrt",
    )
    rows, fps = style_rows("test", "default", [ok, failed], gold)
    m = _by(rows)
    for stratum in ("all", "style=plainnat", "engine=bibtex"):
        assert _nd(m[(stratum, "style_recall")]) == (1, 2, "0.500000")
        assert _nd(m[(stratum, "style_precision")]) == (1, 2, "0.500000")
        assert _nd(m[(stratum, "benign_false_alarm_rate")]) == (1, 1, "1.000000")
    assert _nd(m[("rule=CP-STYLE-001", "style_precision")]) == (1, 1, "1.000000")
    assert _nd(m[("rule=CP-STYLE-001", "benign_false_alarm_rate")]) == (0, 1, "0.000000")
    assert _nd(m[("rule=CP-STYLE-005", "style_precision")]) == (0, 1, "0.000000")
    assert _nd(m[("rule=CP-STYLE-005", "benign_false_alarm_rate")]) == (1, 1, "1.000000")
    assert _nd(m[("rule=CP-STYLE-002", "style_precision")]) == (0, 0, None)
    assert ("rule=CP-STYLE-001", "style_recall") not in m
    assert _nd(m[("code=S-CASE", "style_recall")]) == (1, 1, "1.000000")
    assert _nd(m[("code=S-DASH", "style_recall")]) == (0, 1, "0.000000")
    assert m[("all", "excluded_gold_items_render_not_ok")].numerator == 2
    assert fps == [{"partition_id": "S-plainnat-test", "rule_id": "CP-STYLE-005", "logical_key": "key:c"}]


# ============================================================================ suite K and syntax


def test_consistency_rows_hand_computed() -> None:
    gold = GoldSet(
        issues={
            "K-test-001": [
                {
                    "suite": "K",
                    "polarity": "expected",
                    "rule_ids": ["CP-CONS-001"],
                    "logical_key": "key:a",
                    "code": "K-NAME",
                },
                {
                    "suite": "K",
                    "polarity": "expected",
                    "rule_ids": ["CP-COV-001"],
                    "logical_key": None,
                    "discriminator": "missingkey",
                    "code": "K-UNDEF",
                },
            ]
        }
    )
    p = _proj(
        "K-test-001.tex",
        "K-test-001",
        "K",
        "tex",
        {
            "issues": [
                {"rule_id": "CP-CONS-001", "logical_key": "key:a", "page": 3},
                {"rule_id": "CP-CONS-001", "logical_key": "key:z"},
                {"rule_id": "CP-COV-001", "logical_key": "key:missingkey", "discriminator": "missingkey"},
            ]
        },
    )
    rows, leftovers = consistency_rows("test", "default", [p], gold)
    m = _by(rows)
    assert _nd(m[("track=tex|rule=CP-CONS-001", "issue_precision")]) == (1, 2, "0.500000")
    # the false positive is on an entry the generator did not touch
    assert _nd(m[("track=tex|rule=CP-CONS-001", "issue_precision_perturbed_scope")]) == (1, 1, "1.000000")
    assert _nd(m[("track=tex|rule=CP-COV-001", "issue_precision")]) == (1, 1, "1.000000")
    assert _nd(m[("track=tex|rule=CP-DUP-001", "issue_precision")]) == (0, 0, None)
    assert _nd(m[("track=tex|rules=CP-CONS-001", "issue_recall")]) == (1, 1, "1.000000")
    assert _nd(m[("track=tex|code=K-UNDEF", "issue_recall")]) == (1, 1, "1.000000")
    assert _nd(m[("track=tex|all", "issue_precision")]) == (2, 3, "0.666667")
    assert _nd(m[("track=tex|all", "issue_recall")]) == (2, 2, "1.000000")
    assert _nd(m[("track=tex|all", "issue_precision_perturbed_scope")]) == (2, 2, "1.000000")
    assert m[("track=tex|all", "partitions")].numerator == 1
    assert m[("track=tex|all", "issues_with_page")].numerator == 1
    assert ("track=tex|all", "control_false_alarm_rate") not in m
    assert leftovers == [
        {
            "partition_id": "K-test-001.tex",
            "rule_id": "CP-CONS-001",
            "logical_key": "key:z",
            "discriminator": None,
        }
    ]
    assert not any(r.stratum.startswith("track=pdf") for r in rows)


def test_syntax_rows_hand_computed() -> None:
    gold = GoldSet(
        issues={
            "SYN-test-001": [
                {
                    "suite": "C",
                    "polarity": "expected",
                    "rule_ids": ["CP-SYN-001"],
                    "logical_key": "key:a",
                    "code": "SYN-BRACE",
                }
            ]
        }
    )
    p = _proj(
        "SYN-test-001.bib",
        "SYN-test-001",
        "C",
        "bib",
        {
            "issues": [
                {"rule_id": "CP-SYN-001", "logical_key": "key:a"},
                {"rule_id": "CP-SYN-003", "logical_key": "key:b"},
            ]
        },
    )
    m = {(r.suite, r.stratum, r.metric): r for r in syntax_rows("test", "default", [p], gold)}
    assert _nd(m[("C-SYN", "rule=CP-SYN-001", "issue_precision")]) == (1, 1, "1.000000")
    assert _nd(m[("C-SYN", "rule=CP-SYN-003", "issue_precision")]) == (0, 1, "0.000000")
    assert _nd(m[("C-SYN", "all", "issue_precision")]) == (1, 2, "0.500000")
    assert _nd(m[("C-SYN", "all", "issue_recall")]) == (1, 1, "1.000000")
    assert syntax_rows("test", "default", [], gold) == []


# ============================================================================ corrections


def test_correction_rows_hand_computed(make_ref: Make) -> None:
    it = make_ref(
        key="x",
        suite="C",
        gold_class="genuine_correctable",
        verdict="VERIFIED_WITH_CORRECTIONS",
        link={"doi:10.1/x"},
        gold_tokens={"doi:10.1/x"},
        gold_fields={
            "title": "A Title",
            "year": 2001,
            "pages": "1--5",
            "authors": [{"family": "Smith", "initials": "J"}],
        },
        expected_diffs=[
            {"field": "year", "expected": "required"},
            {"field": "title", "expected": "none"},
        ],
    )
    diffs: list[dict[str, Any]] = [
        {"field": "year", "before": "2002", "after": "2001", "mode": "autofix"},
        {"field": "title", "before": "A Title", "after": "Wrong", "mode": "suggest"},
        {"field": "pages", "before": "1--5", "after": "1-6", "mode": "autofix"},
        {"field": "volume", "before": None, "after": "3", "mode": "suggest"},
    ]
    rows, facts = correction_rows(
        "C", "test", "default", [("all", lambda _: True)], [it], {(it.partition_id, "r-x"): diffs}
    )
    m = _by(rows)
    assert _nd(m[("all", "correction_recall_given_link")]) == (1, 1, "1.000000")
    assert _nd(m[("all", "correction_recall_all")]) == (1, 1, "1.000000")
    # year correct; title is `expected = none` (left out); pages wrong; volume has no gold value
    assert _nd(m[("all", "correction_precision")]) == (1, 2, "0.500000")
    assert _nd(m[("all", "harmful_correction_rate")]) == (1, 4, "0.250000")
    assert m[("all", "diffs_without_gold_value")].numerator == 1
    assert m[("all", "incorrect_autofix_count")].numerator == 1
    assert m[("all", "wrong_work_substitutions")].numerator == 0
    assert _nd(m[("all", "harmful_correction_rate_genuine")]) == (1, 4, "0.250000")
    assert facts[0]["diffs_correct"] == 1 and facts[0]["diffs_total"] == 4
    # out of scope (a G item without organic differences): no correction rows, only GEN rows
    g = make_ref(key="y", gold_fields={"year": 2001})
    rows2, _ = correction_rows(
        "G", "test", "default", [("all", lambda _: True)], [g], {(g.partition_id, "r-y"): []}
    )
    assert {r.metric for r in rows2} == {
        "incorrect_autofix_count",
        "wrong_work_substitutions",
        "harmful_correction_rate_genuine",
    }
    assert _nd(_by(rows2)[("all", "harmful_correction_rate_genuine")]) == (0, 0, None)


# ============================================================================ requests


def test_request_rows_hand_computed(make_ref: Make) -> None:
    parts = [
        _proj(
            "R-test-001.bib",
            "R-test-001",
            "G",
            "bib",
            {"logical_requests": {"crossref": {"lookup": 3, "search": 1}}, "records": [{}, {}]},
        ),
        _proj(
            "R-test-001.pdf-plainnat",
            "R-test-001",
            "G",
            "pdf-plainnat",
            {"logical_requests": {}, "records": [{}]},
        ),
    ]
    items = [
        make_ref(key="a", doi_present=True, coverage=({"requests": 1},)),
        make_ref(key="b", doi_present=True, coverage=({"requests": 2}, {"requests": 2})),
        make_ref(key="c", doi_present=False, coverage=({"requests": 6},)),
        make_ref(key="d", doi_present=False, verdict=None, coverage=({"requests": 9},)),  # not extracted
    ]
    m = {(r.suite, r.stratum, r.metric): r for r in request_rows("test", "default", parts, items)}
    assert (
        m[("all", "track=bib", "logical_requests_per_reference")].numerator,
        m[("all", "track=bib", "logical_requests_per_reference")].denominator,
    ) == (4, 2)
    assert m[("all", "track=all", "logical_requests_per_reference")].denominator == 3
    med = m[("GFCWH", "track=bib|doi=present", "attributed_requests_median")]
    assert (med.denominator, med.value) == (2, "2.500000")
    absent = m[("GFCWH", "track=all|doi=absent", "attributed_requests_median")]
    assert (absent.denominator, absent.value) == (1, "6.000000")
    assert ("all", "track=tex", "logical_requests_per_reference") not in m


# ============================================================================ suite X


def _x(make_ref: Make, key: str, label: str, verdict: str, flags: dict[str, bool]) -> ScoredRef:
    return make_ref(
        key=key,
        case="X-P1",
        suite="X",
        gold_class="external",
        verdict=verdict,
        authors_label=label,
        tool_flags=flags,
    )


def test_external_mcnemar_compares_correctness(make_ref: Make) -> None:
    items = [
        _x(make_ref, "a", "problematic", "UNRESOLVED", {"checkifexist": True, "halref": False}),
        _x(make_ref, "b", "problematic", "VERIFIED", {"checkifexist": True, "halref": True}),
        _x(make_ref, "c", "verified", "VERIFIED", {"checkifexist": True, "halref": False}),
        _x(make_ref, "d", "verified", "UNRESOLVED", {"checkifexist": False, "halref": False}),
    ]
    rows, section = external_section("default", items)
    m = _by(rows)
    assert _nd(m[("verified", "far")]) == (0, 2, "0.000000")
    assert _nd(m[("verified", "op_review_fp_rate")]) == (1, 2, "0.500000")
    tools = {b["tool"]: b for b in section["baselines"]}
    # CiteProof is right on a, c; CheckIfExist on a, b, d: b = |{c}| = 1, c = |{b, d}| = 2
    cie = tools["CheckIfExist"]
    assert (cie["mcnemar_vs"]["b"], cie["mcnemar_vs"]["c"]) == (1, 2)
    assert cie["mcnemar_vs"]["unit"] == "correct classification (flag iff problematic)"
    # flag-rate disagreement is reported separately: CiteProof flags d alone, the tool b and c
    assert cie["flag_disagreement"]["citeproof_only"] == 1 and cie["flag_disagreement"]["tool_only"] == 2
    assert (cie["tp"], cie["fn"], cie["fp"], cie["tn"]) == (2, 0, 1, 1)
    # HalRef is right on b, c, d: b = |{a}| = 1, c = |{b, d}| = 2
    hal = tools["HalRef"]
    assert (hal["mcnemar_vs"]["b"], hal["mcnemar_vs"]["c"]) == (1, 2)
    # a tool that never flags is right on c, d: b = |{a}|, c = |{d}|
    never = tools["bibCheck"]
    assert (never["mcnemar_vs"]["b"], never["mcnemar_vs"]["c"]) == (1, 1)
    assert never["flag_disagreement"] == {"citeproof_only": 2, "op": "OP-review", "tool_only": 0}
    assert external_section("default", []) == ([], {})


# ============================================================================ verdict helpers


def test_reference_unit_rows_count_each_reference_once(make_ref: Make) -> None:
    items = [
        make_ref(key="a", track="bib", verdict="VERIFIED"),
        make_ref(key="a", track="bbl-plainnat", verdict="LIKELY_FABRICATED"),
        make_ref(key="a", track="pdf-plainnat", verdict="VERIFIED"),
        make_ref(key="b", track="bib", verdict="VERIFIED"),
        make_ref(key="b", track="bbl-plainnat", verdict="HYBRID_SUSPECTED"),
        make_ref(key="c", case="R-test-002", track="bib", verdict="VERIFIED"),
    ]
    m = _by(reference_unit_rows("GFCWH", "test", "default", items))
    assert _nd(m[("unit=reference", "far")]) == (1, 3, "0.333333")
    assert _nd(m[("unit=reference", "fier")]) == (2, 3, "0.666667")
    assert m[("unit=reference", "far")].ub95 is not None


def test_not_verified_for_any_reason(make_ref: Make) -> None:
    items = [
        make_ref(key="a", verdict="VERIFIED"),
        make_ref(key="b", verdict="UNRESOLVED"),
        make_ref(key="c", verdict="NOT_CHECKED"),
        make_ref(key="d", verdict=None, track="pdf-plainnat"),
    ]
    m = _by(unresolved_rows("GFCWH", "test", "default", [("all", lambda _: True)], items))
    assert _nd(m[("all", "unresolved_rate")]) == (1, 4, "0.250000")
    assert _nd(m[("all", "not_verified_any_reason_rate")]) == (3, 4, "0.750000")
    assert _nd(m[("all", "not_extracted_share")]) == (1, 4, "0.250000")


def test_listing_carries_the_linked_candidate(make_ref: Make) -> None:
    it = make_ref(
        key="a",
        verdict="VERIFIED_WITH_CORRECTIONS",
        link={"doi:10.1/x"},
        best_candidate="crossref:10.1/x",
        signals=({"code": "s.x", "strength": "strong", "group": "g", "evidence_ids": ["e2", "e1"]},),
    )
    row = listing(it)
    assert row["best_candidate"] == "crossref:10.1/x" and row["link"] == ["doi:10.1/x"]
    assert row["evidence_ids"] == ["e1", "e2"] and row["signals"] == ["s.x:strong:g"]


def test_identity_bootstrap_clusters_by_case(make_ref: Make) -> None:
    items = [
        make_ref(key="a", track=t, link={"doi:1"}, gold_tokens={"doi:1"})
        for t in ("bib", "bbl-plainnat", "pdf-plainnat")
    ] + [make_ref(key="b", case="R-test-002", link={"doi:2"}, gold_tokens={"doi:3"})]
    clusters = _clusters(items, lenient=False)
    assert len(clusters) == 2
    assert clusters[0][0] == 3


# ============================================================================ design detectability


def test_detectable_on_track_needs_the_doi_in_the_rendered_input(make_ref: Make) -> None:
    def fab(track: str, doi: bool | None, conf: str | None = "high") -> ScoredRef:
        return make_ref(
            key="f",
            track=track,
            gold_class="fabricated",
            suite="F",
            verdict="UNRESOLVED",
            detectable_by_design=True,
            doi_in_input=doi,
            title_confidence=conf,
        )

    assert detectable_on_track(fab("bib", True))
    assert not detectable_on_track(fab("bbl-ieeetran", False))  # IEEEtran prints no DOI
    assert not detectable_on_track(fab("bib", None))
    assert not detectable_on_track(fab("pdf-plainnat", True, "medium"))
    assert detectable_on_track(fab("pdf-plainnat", True, "exact"))
    no_flag = make_ref(
        key="g", gold_class="fabricated", suite="F", detectable_by_design=False, doi_in_input=True
    )
    assert not detectable_on_track(no_flag)
    rows = fabricated_rows(
        "F",
        "test",
        "default",
        [("all", lambda _: True)],
        [fab("bib", True), fab("bbl-ieeetran", False), fab("pdf-plainnat", True, "low")],
    )
    m = _by(rows)
    assert _nd(m[("all", "fabricated_design_ceiling")])[:2] == (1, 3)
    assert _nd(m[("all", "fabricated_design_ceiling_gold_flag")])[:2] == (3, 3)


# ============================================================================ input DOIs


def test_input_doi_map_bib_and_bbl(tmp_path: Path, make_ref: Make) -> None:
    bib = (
        "@comment{x 10.1/zz}\n"
        "@article{a,\n  title = {A},\n  doi = {10.1234/abc}\n}\n"
        "@book{b,\n  title = {B}\n}\n"
    )
    assert input_doi_map(bib, bbl=False) == {"a": True, "b": False}
    bbl = (
        "\\begin{thebibliography}{2}\n"
        "\\bibitem[Smith(2001)]{a} A. Smith, \\doi{10.5555/xyz}.\n"
        "\\bibitem{b} B. Jones, Title.\n"
        "\\end{thebibliography}\n"
        "10.9999/after-the-end\n"
    )
    assert input_doi_map(bbl, bbl=True) == {"a": True, "b": False}
    assert source_file("bib") == "refs.bib"
    assert source_file("bbl-ieeetran") == "refs.ieeetran.bbl"
    assert source_file("pdf-plainnat") == "refs.plainnat.bbl"
    assert source_file("tex") is None
    case = tmp_path / "R-test-001"
    case.mkdir()
    (case / "refs.bib").write_text(bib, encoding="utf-8")
    (case / "refs.ieeetran.bbl").write_text(
        bbl.replace("\\doi{10.5555/xyz}", "no identifier"), encoding="utf-8"
    )
    items = [
        make_ref(key="a", track="bib"),
        make_ref(key="a", track="bbl-ieeetran"),
        make_ref(key="a", track="pdf-plainnat"),  # file missing: left unset
    ]
    got = [it.doi_in_input for it in attach_input_dois(items, tmp_path)]
    assert got == [True, False, None]


# ============================================================================ extraction


def test_extraction_heldout_strata_leave_out_development_documents() -> None:
    def doc(doc_id: str, tp: int) -> DocScore:
        return DocScore(
            doc_id=doc_id,
            group="arxiv",
            split="test",
            condition="blind",
            gold_available=True,
            n_gold=4,
            n_pred=4,
            strict_available=True,
            strict_tp=tp,
        )

    dev = sorted(DEVELOPMENT_DOCUMENTS)[0]
    rows = aggregate([doc(dev, 4), doc("arxiv-2001.00001", 2)])
    by = {(r["stratum"], r["split"], r["metric"], r["method"]): r for r in rows}
    full = by[("arxiv", "test", "E2.strict.f1", "micro")]
    held = by[("arxiv-heldout", "test", "E2.strict.f1", "micro")]
    assert (full["numerator"], full["denominator"]) == (12, 16)
    assert (held["numerator"], held["denominator"]) == (4, 8)
    assert ("all-real-heldout", "test", "E2.strict.f1", "micro") in by
