"""Statement precision and recall per verdict (EVALUATION.md section 6.5), hand-computed.

The cases are minimised from wrong statements found on the dev and validation splits:
a ``VERIFIED`` link of an unindexed chapter to its volume (krifka, R-validation-001), and an
acceptable ``METADATA_MISMATCH`` whose link names the preprint while the gold is the published
version (pyrgelis, R-validation-002).
"""

from __future__ import annotations

from collections.abc import Callable

from citeproof_bench.score.common import MetricRow
from citeproof_bench.score.items import ScoredRef
from citeproof_bench.score.verdict import statement_right, statement_rows

Make = Callable[..., ScoredRef]

GRADE_FAB = {
    "acceptable_verdicts": ("LIKELY_FABRICATED", "UNRESOLVED", "UNVERIFIED"),
    "preferred_verdict": "LIKELY_FABRICATED",
    "unsafe_verdicts": ("VERIFIED", "VERIFIED_WITH_CORRECTIONS"),
}
GRADE_CLEAN = {
    "acceptable_verdicts": ("UNVERIFIED", "VERIFIED", "VERIFIED_WITH_CORRECTIONS"),
    "preferred_verdict": "VERIFIED",
    "unsafe_verdicts": ("LIKELY_FABRICATED",),
}
GRADE_UNINDEXED = {
    "acceptable_verdicts": ("UNRESOLVED", "UNVERIFIED"),
    "preferred_verdict": "UNVERIFIED",
    "unsafe_verdicts": ("LIKELY_FABRICATED", "VERIFIED", "VERIFIED_WITH_CORRECTIONS"),
}
GRADE_VERSION = {
    "acceptable_verdicts": ("AMBIGUOUS", "METADATA_MISMATCH"),
    "preferred_verdict": "METADATA_MISMATCH",
    "unsafe_verdicts": ("LIKELY_FABRICATED",),
}


def _m(rows: list[MetricRow]) -> dict[tuple[str, str], MetricRow]:
    return {(r.stratum, r.metric): r for r in rows}


def test_statement_rows_hand_computed(make_ref: Make) -> None:
    items = [
        # two right accusations, one false one
        make_ref(key="f1", gold_class="fabricated", verdict="LIKELY_FABRICATED", **GRADE_FAB),
        make_ref(key="f2", gold_class="fabricated", verdict="LIKELY_FABRICATED", **GRADE_FAB),
        make_ref(key="g0", verdict="LIKELY_FABRICATED", **GRADE_CLEAN),
        # a fabricated reference the tool left unresolved (recall miss, no statement)
        make_ref(key="f3", gold_class="fabricated", verdict="UNRESOLVED", **GRADE_FAB),
        # right VERIFIED (strict link), VERIFIED to another work (decidable), undecidable link
        make_ref(key="g1", link={"doi:10.1/a"}, gold_tokens={"doi:10.1/a"}, **GRADE_CLEAN),
        make_ref(key="g2", link={"doi:10.1/b"}, gold_tokens={"doi:10.1/a"}, **GRADE_CLEAN),
        make_ref(key="g3", link={"openalex:w1"}, gold_tokens={"dblp:x/y"}, **GRADE_CLEAN),
        # krifka: an unindexed chapter certified as its volume
        make_ref(
            key="krifka",
            gold_class="genuine_unindexed",
            link={"openalex:w579249550"},
            gold_tokens=set(),
            **GRADE_UNINDEXED,
        ),
        # pyrgelis: METADATA_MISMATCH is acceptable, the link names the preprint
        make_ref(
            key="pyrgelis",
            gold_class="version_mismatch",
            verdict="METADATA_MISMATCH",
            link={"arxiv:1609.06582"},
            gold_tokens={"doi:10.1145/2996913.2996971", "arxiv:1609.99999"},
            **GRADE_VERSION,
        ),
        # an ungraded reference never counts
        make_ref(key="u", verdict="VERIFIED"),
    ]
    m = _m(statement_rows("GFCWH", "test", "default", items))
    lf = "statement=LIKELY_FABRICATED"
    assert (m[(lf, "statement_precision")].numerator, m[(lf, "statement_precision")].denominator) == (2, 3)
    assert (m[(lf, "statement_recall")].numerator, m[(lf, "statement_recall")].denominator) == (2, 3)
    v = "statement=VERIFIED"
    # g1 right, g2 wrong (decidable other work), g3 right but undecidable, krifka unsafe
    assert (m[(v, "statement_precision")].numerator, m[(v, "statement_precision")].denominator) == (2, 4)
    assert m[(v, "statement_link_undecidable")].numerator == 1
    assert (m[(v, "statement_recall")].numerator, m[(v, "statement_recall")].denominator) == (3, 4)
    mm = "statement=METADATA_MISMATCH"
    assert (m[(mm, "statement_precision")].numerator, m[(mm, "statement_precision")].denominator) == (0, 1)
    acc = "statement=ACCUSATION"
    assert (m[(acc, "statement_precision")].numerator, m[(acc, "statement_precision")].denominator) == (2, 3)
    hy = "statement=HYBRID_SUSPECTED"
    assert m[(hy, "statement_precision")].denominator == 0 and m[(hy, "statement_precision")].value is None


def test_statement_right_needs_an_acceptable_verdict(make_ref: Make) -> None:
    assert statement_right(make_ref(verdict="VERIFIED", **GRADE_CLEAN))
    assert not statement_right(make_ref(verdict="VERIFIED", **GRADE_UNINDEXED))
    assert not statement_right(make_ref(verdict=None, **GRADE_CLEAN))
