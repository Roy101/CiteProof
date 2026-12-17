"""Exact statistics against published values (EVALUATION.md section 6.15)."""

from __future__ import annotations

from fractions import Fraction

import pytest
from citeproof_bench.stats import (
    bootstrap_percentile,
    clopper_pearson,
    f_beta,
    holm,
    mcnemar_exact,
    ratio_text,
    round6,
    upper_bound_one_sided,
)

# Exact two-sided 95% Clopper-Pearson intervals as printed by R's binom.test (6 decimals).
PUBLISHED = [
    (0, 10, "0.000000", "0.308497"),
    (1, 10, "0.002529", "0.445016"),
    (3, 10, "0.066740", "0.652453"),
    (5, 20, "0.086571", "0.491046"),
    (10, 10, "0.691503", "1.000000"),
    (1, 2, "0.012579", "0.987421"),
    (0, 68, "0.000000", "0.052803"),
]


@pytest.mark.parametrize(("x", "n", "lo", "hi"), PUBLISHED)
def test_clopper_pearson_matches_published_tables(x: int, n: int, lo: str, hi: str) -> None:
    ci = clopper_pearson(x, n)
    assert (ci.lo, ci.hi) == (lo, hi)


def test_zero_over_zero_is_null() -> None:
    assert clopper_pearson(0, 0).pair() == [None, None]
    assert ratio_text(0, 0) is None
    assert upper_bound_one_sided(0, 0) is None


def test_one_sided_upper_bound_rule_of_three() -> None:
    # 1 - 0.05 ** (1/68) = 0.043099...
    assert upper_bound_one_sided(0, 68) == "0.043099"
    assert upper_bound_one_sided(5, 5) == "1.000000"


def test_interval_is_symmetric() -> None:
    a = clopper_pearson(7, 40)
    b = clopper_pearson(33, 40)
    assert round6(1 - Fraction(a.hi or "0")) == b.lo
    assert round6(1 - Fraction(a.lo or "0")) == b.hi


def test_invalid_counts() -> None:
    with pytest.raises(ValueError):
        clopper_pearson(3, 2)


def test_round6_half_even_and_negative() -> None:
    assert round6(Fraction(1, 8_000_000)) == "0.000000"  # 0.125e-6 rounds down
    assert round6(Fraction(5, 10_000_000)) == "0.000000"  # half to even (0)
    assert round6(Fraction(15, 10_000_000)) == "0.000002"  # half to even (2)
    assert round6(Fraction(-1, 4)) == "-0.250000"


def test_mcnemar_exact() -> None:
    assert mcnemar_exact(0, 0).p_exact == 1
    # b=0, c=5: p = 2 * (1/2)^5 = 1/16
    assert mcnemar_exact(0, 5).p_exact == Fraction(1, 16)
    assert mcnemar_exact(5, 0).p_text == "0.062500"
    # b=3, c=3: p = min(1, 2 * P(B <= 3 | 6, 1/2)) = 1
    assert mcnemar_exact(3, 3).p_exact == 1
    # b=1, c=9: 2 * (1 + 10) / 1024
    assert mcnemar_exact(1, 9).p_exact == Fraction(22, 1024)


def test_holm() -> None:
    adj = holm([Fraction(1, 100), Fraction(4, 100), Fraction(3, 100)])
    assert adj == [Fraction(3, 100), Fraction(6, 100), Fraction(6, 100)]
    assert holm([]) == []
    assert holm([Fraction(9, 10), Fraction(8, 10)]) == [Fraction(1), Fraction(1)]


def test_f_beta_null_and_values() -> None:
    assert f_beta(0, 0, 3, Fraction(1)) is None
    assert f_beta(0, 3, 0, Fraction(1)) is None
    assert f_beta(8, 2, 2, Fraction(1)) == Fraction(16, 20)
    # F0.5 = 1.25 TP / (1.25 TP + 0.25 FN + FP)
    assert f_beta(8, 2, 4, Fraction(1, 2)) == Fraction(10, 10 + 1 + 2)


def test_bootstrap_is_seeded_and_deterministic() -> None:
    clusters = [(1, 0), (0, 1), (1, 1), (2, 0), (0, 2)]

    def stat(s: object) -> Fraction | None:
        rows = list(s)  # type: ignore[call-overload]
        den = sum(a + b for a, b in rows)
        return None if den == 0 else Fraction(sum(a for a, _ in rows), den)

    a = bootstrap_percentile(clusters, stat, seed=7, resamples=500)
    b = bootstrap_percentile(clusters, stat, seed=7, resamples=500)
    assert a == b
    assert a.lo is not None and a.hi is not None and Fraction(a.lo) <= Fraction(a.hi)
    assert bootstrap_percentile([], stat, seed=1).pair() == [None, None]
