"""Style-violation detection (suite S; EVALUATION.md section 6.9).

The unit is the injected perturbation (style, rule ids, logical key). TP: a style issue with an
expected rule id on the perturbed entry (``S-ORDER``: ``CP-STYLE-002`` or ``CP-STYLE-008`` on or
naming a swapped entry). FP: a scored style issue (``CP-STYLE-001``, ``-002``, ``-005``,
``-008``) that no perturbation explains, on a clean control or on a perturbed entry. The benign
false-alarm rate is the share of clean controls with any scored style issue.

The token-overlap condition of section 6.9 (the ``StyleComparison`` operation must overlap the
perturbed tokens) is not applied: the gold records the perturbed entry and code, not token
spans. Precision and the benign false-alarm rate are also given per predicted rule id
(``rule=CP-STYLE-...``). Entries of renders whose status is not ``ok``/``ok_with_warnings`` are excluded and
counted.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final

from citeproof_bench.score.common import GoldSet, MetricRow, Projection, count_row, ratio_row
from citeproof_bench.score.consistency import match_issues

__all__ = ["STYLE_RULES", "style_rows"]

STYLE_RULES: Final = frozenset({"CP-STYLE-001", "CP-STYLE-002", "CP-STYLE-005", "CP-STYLE-008"})
OK_RENDER: Final = frozenset({"ok", "ok_with_warnings"})


def style_rows(
    split: str, variant: str, projections: Sequence[Projection], gold: GoldSet
) -> tuple[list[MetricRow], list[dict[str, Any]]]:
    rows: list[MetricRow] = []
    fps: list[dict[str, Any]] = []
    parts = [p for p in projections if p.suite == "S" and p.ok]
    if not parts:
        return rows, fps
    agg: dict[str, list[int]] = {}

    def add(
        stratum: str, tp: int, gold_n: int, pred_hit: int, pred_n: int, benign: int, benign_n: int
    ) -> None:
        slot = agg.setdefault(stratum, [0, 0, 0, 0, 0, 0])
        for n, v in enumerate((tp, gold_n, pred_hit, pred_n, benign, benign_n)):
            slot[n] += v

    excluded = 0
    for p in parts:
        renders = p.data.get("renders") or []
        engine = (renders[0].get("engine") if renders else None) or "none"
        if renders and not all(r.get("status") in OK_RENDER for r in renders):
            excluded += len(gold.issues.get(p.case_id, []))
            continue
        golds = [g for g in gold.issues.get(p.case_id, []) if g["suite"] == "S"]
        m = match_issues(golds, p.data.get("issues") or [], STYLE_RULES)
        style = p.style or "none"
        exp = m.expected()
        forb = m.forbidden()
        benign_hit = sum(1 for _, h in forb if h)
        strata = ["all", f"style={style}", f"engine={engine}"]
        for stratum in strata:
            add(
                stratum,
                sum(h for _, h in exp),
                len(exp),
                sum(m.pred_hit),
                len(m.pred_hit),
                benign_hit,
                len(forb),
            )
        for rule in sorted(STYLE_RULES):
            hits = [h for i, h in zip(m.predicted, m.pred_hit, strict=True) if i["rule_id"] == rule]
            only = match_issues(golds, p.data.get("issues") or [], {rule})
            add(
                f"rule={rule}",
                0,
                0,
                sum(hits),
                len(hits),
                sum(h for _, h in only.forbidden()),
                len(only.forbidden()),
            )
        by_code: dict[str, list[bool]] = {}
        for g, h in exp:
            by_code.setdefault(str(g["code"]), []).append(h)
        for code, hs in by_code.items():
            add(f"code={code}", sum(hs), len(hs), 0, 0, 0, 0)
        for i, hit in zip(m.predicted, m.pred_hit, strict=True):
            if not hit:
                fps.append(
                    {
                        "partition_id": p.partition_id,
                        "rule_id": i["rule_id"],
                        "logical_key": i.get("logical_key"),
                    }
                )
    for stratum, (tp, gn, ph, pn, bh, bn) in sorted(agg.items()):
        if not stratum.startswith("rule="):
            rows.append(ratio_row("S", split, stratum, variant, "style_recall", tp, gn, unit="perturbation"))
        if not stratum.startswith("code="):
            rows.append(ratio_row("S", split, stratum, variant, "style_precision", ph, pn, unit="issue"))
            rows.append(
                ratio_row("S", split, stratum, variant, "benign_false_alarm_rate", bh, bn, unit="control")
            )
    rows.append(count_row("S", split, "all", variant, "excluded_gold_items_render_not_ok", excluded))
    return rows, fps
