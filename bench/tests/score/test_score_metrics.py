"""Metric functions on hand-computed examples (EVALUATION.md sections 6.2 to 6.7)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from citeproof_bench.score.fabricated import fabricated_rows
from citeproof_bench.score.identity import counts, identity_rows
from citeproof_bench.score.items import ScoredRef
from citeproof_bench.score.verdict import flagged, operating_point, safety_rows, unresolved_rows

Make = Callable[..., ScoredRef]
ALL = [("all", lambda it: True)]


def _row(rows: list[Any], metric: str, stratum: str = "all") -> Any:
    found = [r for r in rows if r.metric == metric and r.stratum == stratum]
    assert len(found) == 1, metric
    return found[0]


def test_identity_counts_strict_and_lenient(make_ref: Make) -> None:
    items = [
        make_ref(key="a", link={"doi:1"}, gold_tokens={"doi:1"}),  # TP
        make_ref(key="b", link={"doi:2"}, gold_tokens={"doi:3"}),  # FP + FN
        make_ref(key="c", verdict="UNRESOLVED", gold_tokens={"doi:4"}),  # FN
        make_ref(key="d", gold_class="hybrid", suite="H", link={"doi:5"}),  # FP (no gold work)
        make_ref(key="e", link={"arxiv:9"}, gold_tokens={"doi:9"}, related={"arxiv:9"}),  # lenient TP
    ]
    assert counts(items) == (1, 3, 3)
    assert counts(items, lenient=True) == (2, 2, 2)
    # decidable: b is decidable (doi vs doi), e is not decidable strictly but is lenient-equal
    assert counts(items, decidable=True) == (1, 3, 3)


def test_identity_rows_null_when_no_link(make_ref: Make) -> None:
    rows = identity_rows(
        "GFCWH", "test", "default", ALL, [make_ref(verdict="UNRESOLVED", gold_tokens={"doi:1"})]
    )
    p = _row(rows, "identity_precision_strict")
    assert (p.numerator, p.denominator, p.value, p.ci95) == (0, 0, None, (None, None))
    assert _row(rows, "identity_recall_strict").value == "0.000000"
    assert _row(rows, "identity_f1_strict").value is None


def test_undecidable_links_are_counted(make_ref: Make) -> None:
    items = [make_ref(link={"doi:10.1/x"}, gold_tokens={"dblp:conf/x"})]
    rows = identity_rows("GFCWH", "test", "default", ALL, items)
    assert _row(rows, "identity_links_undecidable").numerator == 1
    assert _row(rows, "identity_precision_decidable").denominator == 0
    assert _row(rows, "identity_precision_strict").value == "0.000000"


def test_far_fier_fvr(make_ref: Make) -> None:
    items = [
        make_ref(key="g1", verdict="LIKELY_FABRICATED"),
        make_ref(key="g2", verdict="VERIFIED"),
        make_ref(key="g3", verdict="ID_POINTS_ELSEWHERE"),
        make_ref(key="g4", verdict=None, track="pdf-plainnat"),
        make_ref(
            key="w1",
            gold_class="wrong_doi",
            suite="W",
            describes_real_work=True,
            verdict="ID_POINTS_ELSEWHERE",
        ),
        make_ref(key="f1", gold_class="fabricated", suite="F", verdict="VERIFIED"),
        make_ref(key="h1", gold_class="hybrid", suite="H", verdict="HYBRID_SUSPECTED"),
    ]
    rows = safety_rows("GFCWH", "test", "default", ALL, items)
    far = _row(rows, "far")
    assert (far.numerator, far.denominator) == (1, 5)  # g1..g4 and w1 are GEN
    assert far.ub95 is not None
    fier = _row(rows, "fier")
    assert (fier.numerator, fier.denominator) == (2, 4)  # w1 is not GEN_correct_id
    fvr = _row(rows, "fvr")
    assert (fvr.numerator, fvr.denominator) == (1, 2)
    assert _row(rows, "not_extracted_rate").numerator == 1


def test_in_gen_ignores_null_flag(make_ref: Make) -> None:
    assert make_ref(in_gen=None).in_gen()
    assert not make_ref(in_gen=False).in_gen()
    assert not make_ref(gold_class="wrong_doi", describes_real_work=False).in_gen()


def test_fabricated_rows_and_design_ceiling(make_ref: Make) -> None:
    items = [
        make_ref(
            key="f1",
            gold_class="fabricated",
            suite="F",
            verdict="LIKELY_FABRICATED",
            detectable_by_design=True,
            doi_in_input=True,
        ),
        make_ref(
            key="f2",
            gold_class="fabricated",
            suite="F",
            verdict="UNRESOLVED",
            detectable_by_design=True,
            doi_in_input=True,
        ),
        make_ref(
            key="f3", gold_class="fabricated", suite="F", verdict="UNRESOLVED", detectable_by_design=False
        ),
        make_ref(
            key="h1", gold_class="hybrid", suite="H", verdict="LIKELY_FABRICATED", generator_type="H-T/AV"
        ),
        make_ref(key="w1", gold_class="wrong_doi", suite="W", verdict="ID_POINTS_ELSEWHERE"),
        make_ref(key="g1", verdict="ID_POINTS_ELSEWHERE"),
    ]
    rows = fabricated_rows("GFCWH", "test", "default", ALL, items)
    p = _row(rows, "fabricated_precision")
    assert (p.numerator, p.denominator) == (1, 2)
    r = _row(rows, "fabricated_recall")
    assert (r.numerator, r.denominator) == (1, 3)
    ceiling = _row(rows, "fabricated_design_ceiling")
    assert (ceiling.numerator, ceiling.denominator) == (2, 3)
    flag = _row(rows, "fabricated_design_ceiling_gold_flag")
    assert (flag.numerator, flag.denominator) == (2, 3)
    rd = _row(rows, "fabricated_recall_at_design")
    assert (rd.numerator, rd.denominator) == (1, 2)
    ipe = _row(rows, "id_points_elsewhere_precision")
    assert (ipe.numerator, ipe.denominator) == (1, 2)
    wr = _row(rows, "wrong_doi_recall")
    assert (wr.numerator, wr.denominator) == (1, 1)
    hp = _row(rows, "hybrid_precision")
    assert (hp.numerator, hp.denominator, hp.value) == (0, 0, None)


def test_operating_points() -> None:
    assert flagged("OP-accuse", "LIKELY_FABRICATED")
    assert not flagged("OP-accuse", "UNRESOLVED")
    assert flagged("OP-integrity", "HYBRID_SUSPECTED")
    assert flagged("OP-problem", "AMBIGUOUS")
    assert flagged("OP-review", "UNVERIFIED")
    assert not flagged("OP-review", "VERIFIED_WITH_CORRECTIONS")
    assert flagged("OP-review", None)  # not extracted


def test_operating_point_counts(make_ref: Make) -> None:
    items = [
        make_ref(key="a", verdict="UNRESOLVED", gold_class="fabricated"),
        make_ref(key="b", verdict="VERIFIED"),
        make_ref(key="c", verdict="UNVERIFIED"),
    ]
    op = operating_point(items, "OP-review", lambda it: it.gold_class == "fabricated")
    assert (op["tp"], op["fp"], op["tn"], op["fn"]) == (1, 1, 1, 0)
    assert op["fp_rate"] == {"denominator": 2, "numerator": 1, "value": "0.500000"}


def test_unresolved_rows_components(make_ref: Make) -> None:
    items = [
        make_ref(key="a", verdict="UNRESOLVED"),
        make_ref(key="b", verdict="AMBIGUOUS"),
        make_ref(key="c", verdict="VERIFIED"),
        make_ref(key="d", verdict="NOT_CHECKED"),
    ]
    rows = unresolved_rows("GFCWH", "test", "default", ALL, items)
    assert (_row(rows, "unresolved_rate").numerator, _row(rows, "unresolved_rate").denominator) == (2, 4)
    assert _row(rows, "unresolved_rate_ambiguous").numerator == 1
    assert _row(rows, "not_checked_rate").numerator == 1
    assert _row(rows, "unresolved_by_reason", "all|reason=coverage_insufficient").numerator == 1


def test_wrong_doi_recall_restricted_to_inputs_with_a_doi(make_ref: Make) -> None:
    items = [
        make_ref(key="a", gold_class="wrong_doi", verdict="ID_POINTS_ELSEWHERE", input_doi="10.1/x"),
        make_ref(key="b", gold_class="wrong_doi", verdict="VERIFIED_WITH_CORRECTIONS"),
        make_ref(key="c", gold_class="identifier_conflict", verdict="VERIFIED"),
        make_ref(key="d", gold_class="identifier_conflict", verdict=None),
    ]
    rows = {r.metric: r for r in fabricated_rows("GFCWH", "test", "default", ALL, items)}
    assert (rows["wrong_doi_recall"].numerator, rows["wrong_doi_recall"].denominator) == (1, 2)
    vis = rows["wrong_doi_recall_doi_in_input"]
    assert (vis.numerator, vis.denominator) == (1, 1)
    hidden = rows["identifier_error_without_doi_in_input"]
    assert (hidden.numerator, hidden.denominator) == (2, 4)
