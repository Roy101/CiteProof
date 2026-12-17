"""The Badalova & Mayr comparison (suite X; EVALUATION.md section 2.13).

The authors' labels are used unchanged: ``verified`` references are in GEN (the FAR
denominator) and ``problematic`` is the positive class of the flag tables. CiteProof is shown
at the four operating points next to the six tools; an exact McNemar test compares the
*correctness* of CiteProof's ``OP-review`` classification with each tool's on the same 104
references (a reference is classified correctly when it is flagged iff the authors label it
``problematic``): ``b`` counts references CiteProof classifies correctly and the tool does not,
``c`` the reverse; two-sided binomial test on the discordant pairs, Holm correction over the six
tests. The flag-rate disagreement (CiteProof flags and the tool does not, and the reverse),
which says nothing about which one is right, is reported separately as
``flag_disagreement``.

The set supports FAR and flag rates, not fabricated precision or recall.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final

from citeproof_bench.score.common import MetricRow, ratio_row
from citeproof_bench.score.items import ScoredRef
from citeproof_bench.score.verdict import OPERATING_POINTS, flagged, operating_point
from citeproof_bench.stats import holm, mcnemar_exact, ratio_text, round6

__all__ = ["CAVEATS", "TOOLS", "external_section"]

#: Tool column -> tool name (the CSV columns of the 1.3.0 release).
TOOLS: Final[dict[str, str]] = {
    "checkifexist": "CheckIfExist",
    "hallucitechecker": "HalluCiteChecker",
    "hallucinator": "Hallucinator",
    "halref": "HalRef",
    "refchecker": "RefChecker",
    "bibcheck": "bibCheck",
}
CAVEATS: Final = (
    "The tools were run in June-July 2026 (bibCheck in November 2026) with unpinned versions.",
    "CiteProof runs against a frozen snapshot with its own as_of_date.",
    "With n = 68 verified references, zero accusations give a one-sided 95% upper bound of 4.3%.",
    "The set is a sanity gate (zero accusations among verified), not a rate target.",
)


def _problematic(it: ScoredRef) -> bool:
    return it.gold.get("authors_label") == "problematic"


def external_section(variant: str, items: Sequence[ScoredRef]) -> tuple[list[MetricRow], dict[str, Any]]:
    """Metric rows (FAR on verified, title confidence) and the comparison table."""
    rows: list[MetricRow] = []
    if not items:
        return rows, {}
    verified = [it for it in items if it.gold.get("authors_label") == "verified"]
    acc = sum(1 for it in verified if it.verdict == "LIKELY_FABRICATED")
    rows.append(ratio_row("X", "test", "verified", variant, "far", acc, len(verified), upper_bound=True))
    flagged_review = sum(1 for it in verified if flagged("OP-review", it.verdict))
    rows.append(
        ratio_row("X", "test", "verified", variant, "op_review_fp_rate", flagged_review, len(verified))
    )
    high = sum(1 for it in items if it.title_confidence in ("high", "exact"))
    rows.append(ratio_row("X", "test", "all", variant, "title_high_confidence_share", high, len(items)))
    for doc in sorted({it.case_id for it in items}):
        sub = [it for it in items if it.case_id == doc and it.gold.get("authors_label") == "verified"]
        n = sum(1 for it in sub if it.verdict == "LIKELY_FABRICATED")
        rows.append(
            ratio_row("X", "test", f"document={doc}|verified", variant, "far", n, len(sub), upper_bound=True)
        )
    ops = []
    for op in OPERATING_POINTS:
        row = operating_point(items, op, _problematic)
        row.update(suite="X", variant=variant)
        ops.append(row)
    review = {it.key: flagged("OP-review", it.verdict) for it in items}
    tests = []
    for col, name in TOOLS.items():
        b = c = 0
        only_ours = only_tool = 0
        tp = tn = fp = fn = 0
        for it in items:
            tool = bool((it.gold.get("tool_flags") or {}).get(col))
            ours = review[it.key]
            pos = _problematic(it)
            ours_ok = ours == pos
            tool_ok = tool == pos
            b += ours_ok and not tool_ok
            c += tool_ok and not ours_ok
            only_ours += ours and not tool
            only_tool += tool and not ours
            tp += tool and pos
            fn += (not tool) and pos
            fp += tool and not pos
            tn += (not tool) and not pos
        tests.append((name, b, c, mcnemar_exact(b, c), tp, tn, fp, fn, only_ours, only_tool))
    adjusted = holm([t[3].p_exact for t in tests])
    baselines = []
    for (name, b, c, mc, tp, tn, fp, fn, only_ours, only_tool), p_holm in zip(tests, adjusted, strict=True):
        baselines.append(
            {
                "flag_disagreement": {"citeproof_only": only_ours, "op": "OP-review", "tool_only": only_tool},
                "fn": fn,
                "fp": fp,
                "fp_rate": {"denominator": fp + tn, "numerator": fp, "value": ratio_text(fp, fp + tn)},
                "mcnemar_vs": {
                    "b": b,
                    "c": c,
                    "unit": "correct classification (flag iff problematic)",
                    "op": "OP-review",
                    "p_exact": mc.p_text,
                    "p_holm": round6(p_holm),
                },
                "recall": {"denominator": tp + fn, "numerator": tp, "value": ratio_text(tp, tp + fn)},
                "suite": "X",
                "tn": tn,
                "tool": name,
                "tp": tp,
            }
        )
    verdicts: dict[str, dict[str, int]] = {}
    for it in items:
        lab = str(it.gold.get("authors_label"))
        v = it.verdict or "NOT_EXTRACTED"
        verdicts.setdefault(lab, {})
        verdicts[lab][v] = verdicts[lab].get(v, 0) + 1
    section = {
        "baselines": baselines,
        "caveats": list(CAVEATS),
        "operating_points": ops,
        "verdicts_by_label": {k: dict(sorted(v.items())) for k, v in sorted(verdicts.items())},
    }
    return rows, section
