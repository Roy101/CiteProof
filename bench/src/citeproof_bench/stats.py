"""Exact statistics of the benchmark (EVALUATION.md sections 6 and 6.15), standard library only.

* :func:`ratio_text`: an exact rational printed with 6 decimals under ROUND_HALF_EVEN, ``None``
  for 0/0.
* :func:`clopper_pearson`: the exact two-sided Clopper-Pearson interval. The beta quantiles are
  found by bisection on the exact binomial CDF. Bisection points are dyadic rationals
  ``m / 2**32``, so every CDF value is computed in integer arithmetic without rounding, and the
  quantile is bracketed to ``2**-32`` (below 1e-9). A floating-point estimate only chooses
  where the exact search starts; every decision is an exact comparison.
* :func:`upper_bound_one_sided`: the exact one-sided upper bound used for "zero events in n
  trials" (the rule of three: about ``3 / n`` at 95%).
* :func:`mcnemar_exact`: the exact McNemar test (two-sided binomial test on the discordant pairs).
* :func:`holm`: Holm-Bonferroni adjusted p-values within one family.
* :func:`bootstrap_percentile`: a seeded percentile bootstrap over clusters (cases or
  documents) for statistics that are not proportions (F-scores, differences between variants).

Nothing here uses floating point to decide a count; floats appear only in reported interval
ends, which are rounded to 6 decimals before they leave this module.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
from typing import Final

__all__ = [
    "BISECTION_BITS",
    "Interval",
    "bootstrap_percentile",
    "clopper_pearson",
    "f_beta",
    "holm",
    "mcnemar_exact",
    "ratio_text",
    "round6",
    "upper_bound_one_sided",
]

#: Bisection depth: the bracket width is 2**-BISECTION_BITS (2.3e-10 < 1e-9).
BISECTION_BITS: Final = 32
_SCALE: Final = 1 << BISECTION_BITS


def round6(value: Fraction | int) -> str:
    """``value`` with exactly 6 decimals, ROUND_HALF_EVEN, computed exactly."""
    q = Fraction(value) * 1_000_000
    floor = q.numerator // q.denominator
    rem = q - floor
    if rem > Fraction(1, 2) or (rem == Fraction(1, 2) and floor % 2 == 1):
        floor += 1
    sign = "-" if floor < 0 else ""
    floor = abs(floor)
    return f"{sign}{floor // 1_000_000}.{floor % 1_000_000:06d}"


def ratio_text(numerator: int, denominator: int) -> str | None:
    """``numerator / denominator`` with 6 decimals (ROUND_HALF_EVEN); ``None`` when the
    denominator is 0 (a metric with nothing to measure is ``null``, never 0 or 1)."""
    if denominator == 0:
        return None
    if numerator < 0 or denominator < 0:
        raise ValueError("counts are non-negative")
    return round6(Fraction(numerator, denominator))


def _cdf_le(x: int, n: int, m: int) -> Fraction:
    """P(X <= x) for X ~ Binomial(n, p) with p = m / 2**BISECTION_BITS, exactly.

    Terms are built incrementally: N_k = C(n, k) m**k (S - m)**(n - k) is an integer and
    N_{k+1} = N_k (n - k) m / ((k + 1)(S - m)) divides exactly. The smaller tail is summed."""
    if x < 0:
        return Fraction(0)
    if x >= n:
        return Fraction(1)
    s = _SCALE
    if m == 0:
        return Fraction(1)
    if m == s:
        return Fraction(0)
    q = s - m
    total_den = s**n
    if x <= n // 2:
        term = q**n  # k = 0
        acc = term
        for k in range(x):
            term = term * (n - k) * m // ((k + 1) * q)
            acc += term
        return Fraction(acc, total_den)
    # upper tail P(X >= x + 1), summed from k = n downwards
    term = m**n  # k = n
    acc = term
    for k in range(n, x + 1, -1):
        term = term * k * q // ((n - k + 1) * m)
        acc += term
    return 1 - Fraction(acc, total_den)


def _float_cdf_le(x: int, n: int, p: float) -> float:
    """Floating-point P(X <= x); only used to place the exact bracket (see :func:`_certify`)."""
    if x < 0:
        return 0.0
    if x >= n:
        return 1.0
    if p <= 0.0:
        return 1.0
    if p >= 1.0:
        return 0.0
    lp, lq = math.log(p), math.log1p(-p)
    lg = math.lgamma
    base = lg(n + 1)

    def term(k: int) -> float:
        return math.exp(base - lg(k + 1) - lg(n - k + 1) + k * lp + (n - k) * lq)

    if x <= n // 2:
        return min(1.0, math.fsum(term(k) for k in range(x + 1)))
    return max(0.0, 1.0 - math.fsum(term(k) for k in range(x + 1, n + 1)))


def _certify(pred: Callable[[int], bool], estimate: int) -> int:
    """The smallest m in [0, 2**BISECTION_BITS] with ``pred(m)`` true, for a predicate that is
    monotone (false ... false true ... true) and true at 2**BISECTION_BITS. Every decision is an
    exact evaluation; ``estimate`` only chooses where the exact search starts: the bracket is
    widened by doubling steps around it and then bisected."""
    est = min(max(estimate, 0), _SCALE)
    if pred(est):
        hi, step = est, 1
        lo = est - step
        while lo >= 0 and pred(lo):
            hi = lo
            step *= 2
            lo = est - step
        lo = max(lo, -1)
    else:
        lo, step = est, 1
        hi = est + step
        while hi < _SCALE and not pred(hi):
            lo = hi
            step *= 2
            hi = est + step
        hi = min(hi, _SCALE)
    # invariant: pred(lo) false (or lo == -1), pred(hi) true
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if pred(mid):
            hi = mid
        else:
            lo = mid
    return hi


def _float_quantile(f: Callable[[float], bool]) -> float:
    lo, hi = 0.0, 1.0
    for _ in range(80):
        mid = (lo + hi) / 2
        if f(mid):
            hi = mid
        else:
            lo = mid
    return hi


@lru_cache(maxsize=8192)
def _upper_m(x: int, n: int, tail: Fraction) -> int:
    """Smallest dyadic numerator m (of 2**BISECTION_BITS) with P(X <= x | m) <= tail: the
    upper end p_U lies in ((m - 1) / 2**BITS, m / 2**BITS]."""
    t = float(tail)
    est = _float_quantile(lambda p: _float_cdf_le(x, n, p) <= t)
    return _certify(lambda m: _cdf_le(x, n, m) <= tail, round(est * _SCALE))


@lru_cache(maxsize=8192)
def _lower_m(x: int, n: int, tail: Fraction) -> int:
    """Largest dyadic numerator m with P(X >= x | m) <= tail: the lower end p_L lies in
    [m / 2**BITS, (m + 1) / 2**BITS)."""
    t = float(tail)
    est = _float_quantile(lambda p: 1.0 - _float_cdf_le(x - 1, n, p) > t)
    first_above = _certify(lambda m: 1 - _cdf_le(x - 1, n, m) > tail, round(est * _SCALE))
    return first_above - 1


@dataclass(frozen=True)
class Interval:
    """An interval with its ends as 6-decimal strings (``None`` when undefined)."""

    lo: str | None
    hi: str | None

    def pair(self) -> list[str | None]:
        return [self.lo, self.hi]


def _end6(m: int) -> str:
    """m / 2**BISECTION_BITS with 6 decimals (ROUND_HALF_EVEN). The bracket width (2**-32) is far
    below the printed resolution, so this equals the exact quantile rounded to 6 decimals except
    when that quantile lies within 2**-32 of a rounding boundary."""
    return round6(Fraction(m, _SCALE))


def clopper_pearson(x: int, n: int, confidence: Fraction = Fraction(95, 100)) -> Interval:
    """Exact two-sided Clopper-Pearson interval for x successes in n trials.

    ``x = 0`` gives a lower end of 0 and ``x = n`` an upper end of 1. ``n = 0`` gives
    ``(None, None)``. Ends are printed with 6 decimals (ROUND_HALF_EVEN), as published tables
    print them."""
    if n < 0 or x < 0 or x > n:
        raise ValueError("need 0 <= x <= n")
    if n == 0:
        return Interval(None, None)
    tail = (1 - confidence) / 2
    lo = "0.000000" if x == 0 else _end6(_lower_m(x, n, tail))
    hi = "1.000000" if x == n else _end6(_upper_m(x, n, tail))
    return Interval(lo, hi)


def upper_bound_one_sided(x: int, n: int, confidence: Fraction = Fraction(95, 100)) -> str | None:
    """Exact one-sided upper confidence bound: the p with P(X <= x | p) = 1 - confidence.

    For x = 0 this is 1 - (1 - confidence)**(1/n), about 3/n at 95% (the rule of three
    quoted in EVALUATION.md sections 0, 2.13 and 6.15)."""
    if n < 0 or x < 0 or x > n:
        raise ValueError("need 0 <= x <= n")
    if n == 0:
        return None
    if x == n:
        return "1.000000"
    return _end6(_upper_m(x, n, 1 - confidence))


def f_beta(tp: int, fp: int, fn: int, beta: Fraction) -> Fraction | None:
    """F-beta from counts: (1 + b^2) TP / ((1 + b^2) TP + b^2 FN + FP); ``None`` when P or R
    is undefined (0/0), as EVALUATION.md section 6.2 requires."""
    if tp + fp == 0 or tp + fn == 0:
        return None
    b2 = beta * beta
    den = (1 + b2) * tp + b2 * fn + fp
    if den == 0:
        return None
    return Fraction((1 + b2) * tp) / den


@dataclass(frozen=True)
class McNemar:
    """Exact McNemar test: ``b`` = only the first flags, ``c`` = only the second flags."""

    b: int
    c: int
    p_exact: Fraction

    @property
    def p_text(self) -> str:
        return round6(self.p_exact)


def mcnemar_exact(b: int, c: int) -> McNemar:
    """Two-sided exact binomial test on the discordant pairs: p = min(1, 2 P(B <= min(b, c)))
    with B ~ Binomial(b + c, 1/2); p = 1 when there are no discordant pairs."""
    if b < 0 or c < 0:
        raise ValueError("counts are non-negative")
    n = b + c
    if n == 0:
        return McNemar(b, c, Fraction(1))
    k = min(b, c)
    tail = sum(math.comb(n, i) for i in range(k + 1))
    p = Fraction(2 * tail, 2**n)
    return McNemar(b, c, min(Fraction(1), p))


def holm(p_values: Sequence[Fraction]) -> list[Fraction]:
    """Holm-Bonferroni adjusted p-values, in the input order."""
    m = len(p_values)
    order = sorted(range(m), key=lambda i: (p_values[i], i))
    adjusted = [Fraction(0)] * m
    running = Fraction(0)
    for rank, i in enumerate(order):
        value = min(Fraction(1), (m - rank) * p_values[i])
        running = max(running, value)
        adjusted[i] = running
    return adjusted


def bootstrap_percentile[T](
    clusters: Sequence[T],
    statistic: Callable[[Sequence[T]], Fraction | None],
    *,
    seed: int,
    resamples: int = 10_000,
    confidence: Fraction = Fraction(95, 100),
) -> Interval:
    """Seeded percentile bootstrap over ``clusters`` (resampled with replacement).

    ``statistic`` maps a resample to an exact value or ``None`` (undefined resamples are
    dropped and the interval is taken over the defined ones). The ends are the order
    statistics at floor(a/2 * B) and ceil((1 - a/2) * B) - 1 of the sorted defined values."""
    if not clusters:
        return Interval(None, None)
    rng = random.Random(seed)  # noqa: S311 - a seeded, reproducible resampler, not a secret
    n = len(clusters)
    values: list[Fraction] = []
    for _ in range(resamples):
        sample = [clusters[rng.randrange(n)] for _ in range(n)]
        v = statistic(sample)
        if v is not None:
            values.append(v)
    if not values:
        return Interval(None, None)
    values.sort()
    b = len(values)
    tail = (1 - confidence) / 2
    lo_i = math.floor(tail * b)
    hi_i = max(lo_i, math.ceil((1 - tail) * b) - 1)
    return Interval(round6(values[lo_i]), round6(values[min(hi_i, b - 1)]))
