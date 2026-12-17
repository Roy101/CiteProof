"""API request counts (EVALUATION.md section 6.13).

* **Logical requests** of a run: distinct HTTP request fingerprints of its evidence (requests
  that were never sent, such as ``disabled`` or ``privacy_blocked`` lookups, are not counted),
  per provider and plan step (``identifier_lookup``, ``doi_ra``, ``search``; the step is read
  from the recorded URL). Logical requests are identical between the online run and its
  replay.
* **Per reference**: the run total divided by the run's references, and the per-record
  attribution (the sum of ``ProviderCoverage.requests``; it can exceed the distinct count,
  because requests are shared between records).
* **Identifier-only resolution rate**: references with a DOI whose verdict was reached by a
  validated identifier match with no search-retrieved candidate, over references with a DOI.
  It is read from the resolution trace (``resolve.best@1 = validated_identifier_match``), so a
  search that returned nothing is not visible to it.
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from fractions import Fraction
from typing import Any

from citeproof_bench.score.common import MetricRow, Projection, ratio_row
from citeproof_bench.score.items import ScoredRef, track_family
from citeproof_bench.stats import round6

__all__ = ["request_rows", "request_table"]


def _plain(
    suite: str, split: str, stratum: str, variant: str, metric: str, num: int, den: int, unit: str
) -> MetricRow:
    value = None if den == 0 else round6(Fraction(num, den))
    return MetricRow(suite, split, stratum, variant, metric, unit, num, den, value, (None, None), "ratio")


def request_table(projections: Sequence[Projection], variant: str) -> list[dict[str, Any]]:
    """Rows of the report's ``requests`` section: per suite, track, provider and plan step."""
    agg: dict[tuple[str, str, str, str], list[int]] = {}
    for p in projections:
        if not p.ok:
            continue
        refs = len(p.data.get("records") or [])
        for provider, steps in (p.data.get("logical_requests") or {}).items():
            for step, n in steps.items():
                slot = agg.setdefault((p.suite, track_family(p.track), provider, step), [0, 0])
                slot[0] += int(n)
        tot = agg.setdefault((p.suite, track_family(p.track), "*", "*"), [0, 0])
        tot[0] += sum(
            int(n) for steps in (p.data.get("logical_requests") or {}).values() for n in steps.values()
        )
        tot[1] += refs
    refs_by: dict[tuple[str, str], int] = {(k[0], k[1]): v[1] for k, v in agg.items() if k[2] == "*"}
    out = []
    for (suite, track, provider, step), (n, _) in sorted(agg.items()):
        refs = refs_by.get((suite, track), 0)
        out.append(
            {
                "logical_requests": n,
                "per_reference": None if refs == 0 else round6(Fraction(n, refs)),
                "plan_step": step,
                "provider": provider,
                "references": refs,
                "suite": suite,
                "track": track,
                "variant": variant,
            }
        )
    return out


def request_rows(
    split: str, variant: str, projections: Sequence[Projection], items: Sequence[ScoredRef]
) -> list[MetricRow]:
    rows: list[MetricRow] = []
    for track in ("bib", "bbl", "pdf", "tex", "all"):
        parts = [p for p in projections if p.ok and (track == "all" or track_family(p.track) == track)]
        if not parts:
            continue
        total = sum(
            int(n)
            for p in parts
            for steps in (p.data.get("logical_requests") or {}).values()
            for n in steps.values()
        )
        refs = sum(len(p.data.get("records") or []) for p in parts)
        rows.append(
            _plain(
                "all",
                split,
                f"track={track}",
                variant,
                "logical_requests_per_reference",
                total,
                refs,
                "request",
            )
        )
    for track in ("bib", "bbl", "pdf", "all"):
        sel = [it for it in items if it.extracted and (track == "all" or it.track == track)]
        for doi in (True, False):
            sub = [it for it in sel if bool(it.gold.get("doi_present")) == doi]
            if not sub:
                continue
            per = sorted(it.requests for it in sub)
            med = statistics.median(per)
            label = "present" if doi else "absent"
            rows.append(
                MetricRow(
                    "GFCWH",
                    split,
                    f"track={track}|doi={label}",
                    variant,
                    "attributed_requests_median",
                    "request",
                    None,
                    len(per),
                    round6(Fraction(med).limit_denominator(2)),
                    (None, None),
                    "median",
                )
            )
            rows.append(
                _plain(
                    "GFCWH",
                    split,
                    f"track={track}|doi={label}",
                    variant,
                    "attributed_requests_per_reference",
                    sum(per),
                    len(per),
                    "request",
                )
            )
        with_doi = [it for it in sel if it.gold.get("doi_present")]
        if with_doi:
            ok = sum(
                1
                for it in with_doi
                if it.best_rule == "validated_identifier_match" and "search" not in it.retrievals
            )
            rows.append(
                ratio_row(
                    "GFCWH",
                    split,
                    f"track={track}",
                    variant,
                    "identifier_only_resolution_rate",
                    ok,
                    len(with_doi),
                )
            )
    return rows
