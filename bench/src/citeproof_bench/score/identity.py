"""Identity resolution: P, R, F1 and F0.5 (EVALUATION.md sections 6.1 and 6.2).

The unit is the reference. A link is the identifier set of the best match's work cluster for
``VERIFIED``, ``VERIFIED_WITH_CORRECTIONS`` and ``METADATA_MISMATCH``; for
``ID_POINTS_ELSEWHERE`` the search-derived MATCH, if any; otherwise no link (abstention). A link
equals the gold work when they share an identifier (*strict*); *lenient* also accepts another
version of the same work that the gold pools record as ``preprint_of``.

* TP: link, gold work, equal;
* FP: link, and (no gold work, or not equal);
* FN: gold work, and (no link, or not equal).

A wrong link counts as both FP and FN. A reference the PDF extraction did not produce has no
link.

Gold work identifiers come from one source record (a DBLP key, a PMC article, an arXiv
listing), so a correct link may carry only identifiers of another scheme (a proceedings DOI
for a DBLP-only gold work). Strict P/R count such links as wrong. The secondary
``identity_*_decidable`` rows leave those references out, and ``identity_links_undecidable``
counts them.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from fractions import Fraction
from typing import Final

from citeproof_bench.score.common import MetricRow, count_row, fscore_row, ratio_row
from citeproof_bench.score.items import ScoredRef

__all__ = ["counts", "identity_rows"]

#: Suites whose references are scored for identity (EVALUATION.md section 6.2).
IDENTITY_SUITES: Final = frozenset({"G", "C", "W", "H", "F"})


def counts(
    items: Sequence[ScoredRef], *, lenient: bool = False, decidable: bool = False
) -> tuple[int, int, int]:
    """(TP, FP, FN) over ``items``; ``decidable`` leaves out links that the identifier rule cannot
    judge (:attr:`ScoredRef.link_decidable`)."""
    tp = fp = fn = 0
    for it in items:
        if decidable and it.link and it.gold_tokens and not it.link_decidable:
            continue
        has_gold = bool(it.gold_tokens)
        equal = it.link_lenient if lenient else it.link_strict
        if it.link:
            if has_gold and equal:
                tp += 1
            else:
                fp += 1
        if has_gold and not (it.link and equal):
            fn += 1
    return tp, fp, fn


def _clusters(items: Sequence[ScoredRef], lenient: bool) -> list[tuple[int, int, int]]:
    """(TP, FP, FN) per case: the bootstrap unit of EVALUATION.md section 6.15 (the track
    renderings of one case are not independent, so they stay in one cluster)."""
    groups: dict[str, list[ScoredRef]] = {}
    for it in items:
        groups.setdefault(it.case_id, []).append(it)
    return [counts(groups[k], lenient=lenient) for k in sorted(groups)]


def identity_rows(
    suite: str,
    split: str,
    variant: str,
    strata: Sequence[tuple[str, Callable[[ScoredRef], bool]]],
    items: Sequence[ScoredRef],
    *,
    bootstrap_strata: frozenset[str] = frozenset({"all", "suite=G+C"}),
) -> list[MetricRow]:
    """P, R (exact intervals) and F1, F0.5 (bootstrap over cases for the strata in
    ``bootstrap_strata``; the others get the point value only) per stratum."""
    rows: list[MetricRow] = []
    scoped = [it for it in items if it.suite in IDENTITY_SUITES]
    for name, pred in strata:
        sel = [it for it in scoped if pred(it)]
        if not sel:
            continue
        for lenient in (False, True):
            tag = "lenient" if lenient else "strict"
            tp, fp, fn = counts(sel, lenient=lenient)
            rows.append(ratio_row(suite, split, name, variant, f"identity_precision_{tag}", tp, tp + fp))
            rows.append(ratio_row(suite, split, name, variant, f"identity_recall_{tag}", tp, tp + fn))
            clusters = (
                _clusters(sel, lenient) if (name in bootstrap_strata and not lenient) else [(tp, fp, fn)]
            )
            resamples = 10_000 if (name in bootstrap_strata and not lenient) else 0
            for metric, beta in (("identity_f1", Fraction(1)), ("identity_f05", Fraction(1, 2))):
                row = fscore_row(
                    suite,
                    split,
                    name,
                    variant,
                    f"{metric}_{tag}",
                    clusters,
                    beta,
                    resamples=max(resamples, 1),
                )
                if resamples == 0:
                    row = MetricRow(**{**row.__dict__, "ci95": (None, None), "method": "point"})
                rows.append(row)
        tp, fp, fn = counts(sel, decidable=True)
        rows.append(ratio_row(suite, split, name, variant, "identity_precision_decidable", tp, tp + fp))
        rows.append(ratio_row(suite, split, name, variant, "identity_recall_decidable", tp, tp + fn))
        undecidable = sum(1 for it in sel if it.link and it.gold_tokens and not it.link_decidable)
        rows.append(count_row(suite, split, name, variant, "identity_links_undecidable", undecidable))
    return rows
