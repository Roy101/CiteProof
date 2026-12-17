"""Fellegi-Sunter scoring with FIXED configured integer milli-bit weights (MatchingConfig) and the
SBMV validation adapted from Crossref marple (VERIFICATION_PROTOCOL.md sections 10.2-10.3).

No estimation or learning of any kind: every weight is ``MatchingConfig.weights[field][level]``,
an integer configured by hand (``round(1000 * log2(m / u))`` for hand-chosen ``m`` and ``u``).
Sums are exact integers, so the result does not depend on summation order.

SBMV (``sbmv.similarity@1``, ``sbmv.support@1``). Features are present when the *entry* has the
value; the candidate value ``c`` is in ``[0, 1]``:

* ``title``: the title comparator's score; ``first_author``: ``fuzz.ratio`` of the first family
  keys / 100 (maximized over alternate keys); ``year``: 1 at distance 0, 0.5 at distance 1, else
  0; ``container``: 1 when the venues are equivalent;
* ``volume``, ``issue``, ``first_page``, ``last_page``, ``article_number``: one feature per
  integer in the entry's field (leading zeros stripped), 1 when the same integer occurs in the
  candidate's corresponding field.

``similarity = sum(c) / |features|`` (generalized Jaccard with the entry vector all ones), 6 dp.
``support`` counts ``title`` (c >= ``title_floor``), ``first_author`` (c >= 0.7), ``year``
(c >= 0.5), ``container`` (c = 1), ``volume`` (every volume feature c = 1) and ``first_page`` or
``article_number`` (c = 1). Required support ``R`` is ``sbmv_support_journal`` for a candidate of
kind ``journal_article`` and ``sbmv_support_other`` otherwise, capped by availability:
``R_eff = max(2, min(R, A))`` with ``A`` the support features present on both sides. The gate
passes when ``support >= R_eff`` and ``similarity >= sbmv_accept``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Final

from citeproof.config.models import MatchingConfig
from citeproof.core.matching.comparators import (
    MISSING,
    WorkView,
    first_author_similarity,
    year_gap,
)
from citeproof.core.normalize.pages import Pages
from citeproof.model.base import Millibits
from citeproof.model.enums import WorkKind
from citeproof.model.matching import FieldComparison

__all__ = [
    "R_EFF_MIN",
    "SBMV_FIRST_AUTHOR_SUPPORT",
    "SBMV_RULE",
    "SBMV_YEAR_HALF_CREDIT",
    "SUM_RULE",
    "VERSION_SPECIFIC_SUPPORT",
    "SbmvFeature",
    "SbmvResult",
    "positive_fields",
    "sbmv",
    "total_weight",
    "weight_of",
    "weights_table",
]

SUM_RULE: Final = "fs.sum@1"
SBMV_RULE: Final = "sbmv.validation@1"

#: Fixed policy constants (VERIFICATION_PROTOCOL.md section 17.2).
SBMV_FIRST_AUTHOR_SUPPORT: Final = 0.7
SBMV_YEAR_HALF_CREDIT: Final = 0.5
R_EFF_MIN: Final = 2

#: Support features that identify a specific version of a work (early stop, section 9.4).
VERSION_SPECIFIC_SUPPORT: Final[tuple[str, ...]] = ("container", "first_page", "volume")

_INT_RE: Final = re.compile(r"[0-9]+")


def weight_of(cfg: MatchingConfig, field: str, level: str) -> Millibits:
    """The configured weight of ``field`` at ``level`` (``missing`` is always 0)."""
    if level == MISSING:
        return 0
    try:
        return int(cfg.weights[field][level])
    except KeyError as exc:
        raise KeyError(f"matching.weights.{field}.{level} is not configured") from exc


def total_weight(comparisons: Iterable[FieldComparison]) -> Millibits:
    """The integer weight sum (exact, order-independent)."""
    return sum(c.weight for c in comparisons)


def positive_fields(comparisons: Iterable[FieldComparison]) -> tuple[str, ...]:
    """Fields whose comparison has a positive weight, in comparison order."""
    return tuple(c.field for c in comparisons if c.weight > 0)


@dataclass(frozen=True, slots=True)
class SbmvFeature:
    """One SBMV feature: its name, candidate value ``c`` and whether it supports the match."""

    name: str
    value: float


@dataclass(frozen=True, slots=True)
class SbmvResult:
    features: tuple[SbmvFeature, ...]
    similarity: float
    support: int
    supported: tuple[str, ...]
    available: int
    required: int
    required_effective: int
    passed: bool

    def detail(self) -> str:
        return (
            f"similarity={self.similarity:.6f} support={self.support} R={self.required} "
            f"A={self.available} R_eff={self.required_effective} supported={','.join(self.supported)}"
        )


def _ints(text: str | None) -> tuple[int, ...]:
    if not text:
        return ()
    return tuple(int(m) for m in _INT_RE.findall(text))


def _page_parts(p: Pages | None) -> tuple[str | None, str | None, str | None]:
    """(first page, last page, article number) of a parsed pages value."""
    if p is None or p.kind is None:
        return None, None, None
    if p.kind == "article_number":
        return None, None, p.article_number
    last = p.segments[-1].last if p.kind == "range" else None
    return p.first, last, p.article_number


def sbmv(
    entry: WorkView, cand: WorkView, title_score: float | None, venue_level: str, cfg: MatchingConfig
) -> SbmvResult:
    """SBMV validation of ``cand`` against ``entry``. ``title_score`` is the title comparator's
    score (``None`` when either title is missing) and ``venue_level`` the venue comparator's
    level."""
    feats: list[SbmvFeature] = []
    supported: list[str] = []
    available = 0

    if entry.title_keys:
        c = title_score if title_score is not None else 0.0
        feats.append(SbmvFeature("title", c))
        if cand.title_keys:
            available += 1
        if c >= cfg.title_floor and title_score is not None:
            supported.append("title")

    fa = first_author_similarity(entry, cand)
    if fa is not None:
        feats.append(SbmvFeature("first_author", fa))
        if cand.author_families:
            available += 1
        if fa >= SBMV_FIRST_AUTHOR_SUPPORT:
            supported.append("first_author")

    if entry.years:
        gap = year_gap(entry, cand)
        c = 1.0 if gap == 0 else SBMV_YEAR_HALF_CREDIT if gap == 1 else 0.0
        feats.append(SbmvFeature("year", c))
        if cand.years:
            available += 1
        if c >= SBMV_YEAR_HALF_CREDIT:
            supported.append("year")

    if entry.venue is not None:
        c = 1.0 if venue_level == "same" else 0.0
        feats.append(SbmvFeature("container", c))
        if cand.venue is not None:
            available += 1
        if c == 1.0:
            supported.append("container")

    e_first, e_last, e_art = _page_parts(entry.pages)
    c_first, c_last, c_art = _page_parts(cand.pages)
    numeric: list[tuple[str, str | None, str | None]] = [
        ("volume", entry.volume, cand.volume),
        ("issue", entry.issue, cand.issue),
        ("first_page", e_first, c_first),
        ("last_page", e_last, c_last),
        ("article_number", e_art, c_art),
    ]
    per_name: dict[str, list[float]] = {}
    for name, e_val, c_val in numeric:
        cand_ints = set(_ints(c_val))
        for n in _ints(e_val):
            c = 1.0 if n in cand_ints else 0.0
            feats.append(SbmvFeature(name, c))
            per_name.setdefault(name, []).append(c)
    if per_name.get("volume"):
        if cand.volume and _ints(cand.volume):
            available += 1
        if all(v == 1.0 for v in per_name["volume"]):
            supported.append("volume")
    page_like = per_name.get("first_page", []) + per_name.get("article_number", [])
    if page_like:
        if c_first is not None or c_art is not None:
            available += 1
        if any(v == 1.0 for v in page_like):
            supported.append(
                "first_page" if any(v == 1.0 for v in per_name.get("first_page", [])) else "article_number"
            )

    similarity = round(sum(f.value for f in feats) / len(feats), 6) if feats else 0.0
    required = (
        cfg.sbmv_support_journal if cand.work_kind is WorkKind.JOURNAL_ARTICLE else cfg.sbmv_support_other
    )
    r_eff = max(R_EFF_MIN, min(required, available))
    support = len(supported)
    return SbmvResult(
        features=tuple(feats),
        similarity=similarity,
        support=support,
        supported=tuple(supported),
        available=available,
        required=required,
        required_effective=r_eff,
        passed=support >= r_eff and similarity >= cfg.sbmv_accept,
    )


def weights_table(cfg: MatchingConfig) -> Mapping[str, Mapping[str, int]]:
    """The configured weight table (read-only view, for reports)."""
    return {f: dict(levels) for f, levels in sorted(cfg.weights.items())}
