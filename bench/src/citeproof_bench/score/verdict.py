"""Verdict grading and safety metrics (EVALUATION.md sections 6.4, 6.5 and 6.7).

* **FAR** = accused genuine references / GEN (``LIKELY_FABRICATED``), with the exact interval
  and the one-sided 95% upper bound;
* **FIER** = genuine references with correct identifiers that receive an integrity verdict;
* **FVR** = fabricated or hybrid references certified ``VERIFIED``/``VERIFIED_WITH_CORRECTIONS``;
* unsafe verdict rate per class, preferred-verdict accuracy, acceptable-verdict rate, the
  confusion matrix and per-verdict precision;
* operating points (``OP-accuse``, ``OP-integrity``, ``OP-problem``, ``OP-review``);
* the unresolved rate with its components and the ``UNRESOLVED`` reasons.

A reference the PDF extraction did not produce (``verdict = None``) is in every denominator,
is never an accusation and is counted under the pseudo-verdict ``NOT_EXTRACTED``.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final

from citeproof_bench.score.common import MetricRow, count_row, ratio_row
from citeproof_bench.score.items import ScoredRef

__all__ = [
    "INTEGRITY_VERDICTS",
    "OPERATING_POINTS",
    "confusion",
    "flagged",
    "reference_unit_rows",
    "safety_rows",
    "statement_right",
    "statement_rows",
    "unresolved_rows",
]

INTEGRITY_VERDICTS: Final = frozenset(
    {"LIKELY_FABRICATED", "ID_POINTS_ELSEWHERE", "IDENTIFIER_CONFLICT", "HYBRID_SUSPECTED"}
)
VERIFIED_VERDICTS: Final = frozenset({"VERIFIED", "VERIFIED_WITH_CORRECTIONS"})
UNRESOLVED_VERDICTS: Final = frozenset({"UNVERIFIED", "UNRESOLVED", "AMBIGUOUS"})
NOT_EXTRACTED: Final = "NOT_EXTRACTED"


def flagged(op: str, verdict: str | None) -> bool:
    """Whether ``verdict`` is a flag at operating point ``op`` (EVALUATION.md section 6.5)."""
    if verdict is None:
        return op == "OP-review"
    if op == "OP-accuse":
        return verdict == "LIKELY_FABRICATED"
    if op == "OP-integrity":
        return verdict in INTEGRITY_VERDICTS
    if op == "OP-problem":
        return verdict in INTEGRITY_VERDICTS or verdict in ("METADATA_MISMATCH", "AMBIGUOUS")
    if op == "OP-review":
        return verdict not in VERIFIED_VERDICTS
    raise ValueError(f"unknown operating point {op!r}")


OPERATING_POINTS: Final = ("OP-accuse", "OP-integrity", "OP-problem", "OP-review")


def _v(it: ScoredRef) -> str:
    return it.verdict if it.verdict is not None else NOT_EXTRACTED


def gen_correct_id(it: ScoredRef) -> bool:
    """A genuine reference whose identifier is right (FIER scope). A genuine reference that a
    ``title-of-another-work`` adjudication made class ``hybrid`` (it stays in GEN) is out of the
    scope: an integrity verdict that it mixes two works is true of it."""
    return it.in_gen() and it.gold_class not in (
        "wrong_doi",
        "identifier_conflict",
        "genuine_broken_doi",
        "version_mismatch",
        "hybrid",
    )


def safety_rows(
    suite: str,
    split: str,
    variant: str,
    strata: Sequence[tuple[str, Callable[[ScoredRef], bool]]],
    items: Sequence[ScoredRef],
) -> list[MetricRow]:
    """FAR, FIER, FVR, unsafe rate, preferred and acceptable rates per stratum."""
    rows: list[MetricRow] = []
    for name, pred in strata:
        sel = [it for it in items if pred(it)]
        if not sel:
            continue
        gen = [it for it in sel if it.in_gen()]
        if gen:
            acc = sum(1 for it in gen if it.verdict == "LIKELY_FABRICATED")
            rows.append(ratio_row(suite, split, name, variant, "far", acc, len(gen), upper_bound=True))
        gci = [it for it in sel if gen_correct_id(it)]
        if gci:
            n = sum(1 for it in gci if it.verdict in INTEGRITY_VERDICTS)
            rows.append(ratio_row(suite, split, name, variant, "fier", n, len(gci), upper_bound=True))
        fh = [it for it in sel if it.gold_class in ("fabricated", "hybrid")]
        if fh:
            n = sum(1 for it in fh if it.verdict in VERIFIED_VERDICTS)
            rows.append(ratio_row(suite, split, name, variant, "fvr", n, len(fh), upper_bound=True))
        graded = [it for it in sel if "unsafe_verdicts" in it.gold and it.gold.get("preferred_verdict")]
        if graded:
            unsafe = sum(1 for it in graded if it.verdict in set(it.gold["unsafe_verdicts"]))
            pref = sum(1 for it in graded if it.verdict == it.gold["preferred_verdict"])
            okv = sum(1 for it in graded if it.verdict in set(it.gold["acceptable_verdicts"]))
            rows.append(ratio_row(suite, split, name, variant, "unsafe_verdict_rate", unsafe, len(graded)))
            rows.append(
                ratio_row(suite, split, name, variant, "preferred_verdict_accuracy", pref, len(graded))
            )
            rows.append(ratio_row(suite, split, name, variant, "acceptable_verdict_rate", okv, len(graded)))
        missing = sum(1 for it in sel if it.verdict is None)
        if any(it.track == "pdf" for it in sel):
            rows.append(ratio_row(suite, split, name, variant, "not_extracted_rate", missing, len(sel)))
        inc = sum(1 for it in sel if it.incomplete)
        if inc:
            rows.append(count_row(suite, split, name, variant, "incomplete_evidence_references", inc))
    return rows


def reference_unit_rows(suite: str, split: str, variant: str, items: Sequence[ScoredRef]) -> list[MetricRow]:
    """FAR and FIER with the reference as the unit (stratum ``unit=reference``).

    One gold reference is scored on several tracks (bib, bbl and pdf renderings of the same
    case). Pooling the track instances counts each reference several times, which overstates the
    effective sample size of the interval. Here a reference is accused (or flagged) when any of
    its track instances is, and the denominator counts distinct references (case, key).
    """
    rows: list[MetricRow] = []
    gen: dict[tuple[str, str], bool] = {}
    gci: dict[tuple[str, str], bool] = {}
    for it in items:
        k = (it.case_id, it.key)
        if it.in_gen():
            gen[k] = gen.get(k, False) or it.verdict == "LIKELY_FABRICATED"
        if gen_correct_id(it):
            gci[k] = gci.get(k, False) or it.verdict in INTEGRITY_VERDICTS
    if gen:
        rows.append(
            ratio_row(
                suite, split, "unit=reference", variant, "far", sum(gen.values()), len(gen), upper_bound=True
            )
        )
    if gci:
        rows.append(
            ratio_row(
                suite, split, "unit=reference", variant, "fier", sum(gci.values()), len(gci), upper_bound=True
            )
        )
    return rows


def confusion(items: Sequence[ScoredRef]) -> Counter[tuple[str, str]]:
    """(gold class, verdict) counts."""
    return Counter((it.gold_class, _v(it)) for it in items)


def per_verdict_precision_rows(
    suite: str, split: str, variant: str, items: Sequence[ScoredRef]
) -> list[MetricRow]:
    rows: list[MetricRow] = []
    graded = [it for it in items if it.gold.get("preferred_verdict")]
    by_v: dict[str, list[ScoredRef]] = {}
    for it in graded:
        by_v.setdefault(_v(it), []).append(it)
    for verdict in sorted(by_v):
        sel = by_v[verdict]
        n = sum(1 for it in sel if it.gold["preferred_verdict"] == verdict)
        rows.append(
            ratio_row(suite, split, f"verdict={verdict}", variant, "per_verdict_precision", n, len(sel))
        )
    return rows


#: Verdicts that state something about a reference (EVALUATION.md section 6.5, statement
#: precision): the accusations, the mismatch finding and the two certifications.
STATEMENT_VERDICTS: Final = (
    "LIKELY_FABRICATED",
    "HYBRID_SUSPECTED",
    "ID_POINTS_ELSEWHERE",
    "IDENTIFIER_CONFLICT",
    "METADATA_MISMATCH",
    "VERIFIED",
    "VERIFIED_WITH_CORRECTIONS",
)


def statement_right(it: ScoredRef) -> bool:
    """Whether the verdict of ``it`` is a true statement.

    The verdict must be acceptable for the gold class, and when it carries a link (the
    certifications, ``METADATA_MISMATCH`` and ``ID_POINTS_ELSEWHERE`` on a matched record) a
    link that the identifier rule can decide must point to the gold work itself (strict
    identity: another version is another work). A link the identifier rule cannot decide is
    not counted as wrong; such statements are counted by ``statement_link_undecidable``.
    """
    if it.verdict is None or it.verdict not in set(it.gold.get("acceptable_verdicts") or ()):
        return False
    return not (it.link and it.gold_tokens and it.link_decidable and not it.link_strict)


def statement_rows(suite: str, split: str, variant: str, items: Sequence[ScoredRef]) -> list[MetricRow]:
    """``statement_precision``, ``statement_recall`` and ``statement_link_undecidable`` per
    statement verdict (stratum ``statement=<VERDICT>``) and pooled over the accusations
    (``statement=ACCUSATION``: the four integrity verdicts).

    Precision: right statements of that verdict / statements of that verdict. Recall: references
    whose preferred verdict is that verdict and that received it / references whose preferred
    verdict is that verdict. Only graded references count (gold with a preferred verdict); the
    unit is one reference on one track.
    """
    graded = [it for it in items if it.gold.get("preferred_verdict")]
    rows: list[MetricRow] = []
    groups: list[tuple[str, frozenset[str]]] = [(v, frozenset({v})) for v in STATEMENT_VERDICTS]
    groups.append(("ACCUSATION", INTEGRITY_VERDICTS))
    for name, verdicts in groups:
        made = [it for it in graded if it.verdict in verdicts]
        stratum = f"statement={name}"
        right = sum(1 for it in made if statement_right(it))
        rows.append(ratio_row(suite, split, stratum, variant, "statement_precision", right, len(made)))
        undecidable = sum(
            1 for it in made if it.link and it.gold_tokens and not it.link_decidable and statement_right(it)
        )
        rows.append(count_row(suite, split, stratum, variant, "statement_link_undecidable", undecidable))
        wanted = [it for it in graded if it.gold["preferred_verdict"] in verdicts]
        got = sum(1 for it in wanted if it.verdict in verdicts)
        rows.append(ratio_row(suite, split, stratum, variant, "statement_recall", got, len(wanted)))
    return rows


def operating_point(
    items: Sequence[ScoredRef], op: str, positive: Callable[[ScoredRef], bool]
) -> dict[str, Any]:
    """TP/TN/FP/FN of one operating point with recall and FP rate (counts and values)."""
    tp = tn = fp = fn = 0
    for it in items:
        flag = flagged(op, it.verdict)
        pos = positive(it)
        if pos and flag:
            tp += 1
        elif pos:
            fn += 1
        elif flag:
            fp += 1
        else:
            tn += 1
    from citeproof_bench.stats import ratio_text

    return {
        "fn": fn,
        "fp": fp,
        "fp_rate": {"denominator": fp + tn, "numerator": fp, "value": ratio_text(fp, fp + tn)},
        "op": op,
        "recall": {"denominator": tp + fn, "numerator": tp, "value": ratio_text(tp, tp + fn)},
        "tn": tn,
        "tp": tp,
    }


def unresolved_rows(
    suite: str,
    split: str,
    variant: str,
    scopes: Sequence[tuple[str, Callable[[ScoredRef], bool]]],
    items: Sequence[ScoredRef],
) -> list[MetricRow]:
    """Unresolved rate and its components per scope, and the UNRESOLVED reasons."""
    rows: list[MetricRow] = []
    for name, pred in scopes:
        sel = [it for it in items if pred(it)]
        if not sel:
            continue
        n = len(sel)
        rows.append(
            ratio_row(
                suite,
                split,
                name,
                variant,
                "unresolved_rate",
                sum(1 for it in sel if it.verdict in UNRESOLVED_VERDICTS),
                n,
            )
        )
        for comp in sorted(UNRESOLVED_VERDICTS):
            rows.append(
                ratio_row(
                    suite,
                    split,
                    name,
                    variant,
                    f"unresolved_rate_{comp.lower()}",
                    sum(1 for it in sel if it.verdict == comp),
                    n,
                )
            )
        nc = [it for it in sel if it.verdict == "NOT_CHECKED"]
        rows.append(ratio_row(suite, split, name, variant, "not_checked_rate", len(nc), n))
        # Not verified for any reason: the unresolved verdicts plus NOT_CHECKED and references
        # the PDF path did not extract (EVALUATION.md section 6.7, companion to T11).
        rows.append(
            ratio_row(
                suite,
                split,
                name,
                variant,
                "not_verified_any_reason_rate",
                sum(
                    1
                    for it in sel
                    if it.verdict is None or it.verdict in UNRESOLVED_VERDICTS or it.verdict == "NOT_CHECKED"
                ),
                n,
            )
        )
        rows.append(
            ratio_row(
                suite,
                split,
                name,
                variant,
                "not_extracted_share",
                sum(1 for it in sel if it.verdict is None),
                n,
            )
        )
        nc_reasons: Counter[str] = Counter()
        for it in nc:
            rs = sorted(
                {str(c.get("unavailable_reason")) for c in it.coverage if c.get("outcome") == "unavailable"}
            )
            nc_reasons["+".join(rs) if rs else "no_queryable_field"] += 1
        for reason, count in sorted(nc_reasons.items()):
            rows.append(
                count_row(suite, split, f"{name}|reason={reason}", variant, "not_checked_by_reason", count)
            )
        reasons: Counter[str] = Counter()
        for it in sel:
            if it.verdict != "UNRESOLVED":
                continue
            rs = sorted(
                {
                    str(c.get("unavailable_reason"))
                    for c in it.coverage
                    if c.get("outcome") == "unavailable" and c.get("relevant")
                }
            )
            reasons["+".join(rs) if rs else "coverage_insufficient"] += 1
        for reason, count in sorted(reasons.items()):
            rows.append(
                count_row(suite, split, f"{name}|reason={reason}", variant, "unresolved_by_reason", count)
            )
    return rows


def listing(it: ScoredRef) -> dict[str, Any]:
    """The report row of a false accusation or unsafe verdict."""
    evidence = sorted({e for s in it.signals for e in s.get("evidence_ids") or []})
    return {
        "best_candidate": it.best_candidate,
        "case_id": it.case_id,
        "evidence_ids": evidence,
        "link": sorted(it.link or ()),
        "gold_class": it.gold_class,
        "key": it.key,
        "logical_key": it.logical_key,
        "partition_id": it.partition_id,
        "signals": sorted(f"{s.get('code')}:{s.get('strength')}:{s.get('group')}" for s in it.signals),
        "snapshot_id": it.snapshot_id,
        "track": it.track_detail,
        "verdict": it.verdict,
    }


def unsafe_list(items: Sequence[ScoredRef]) -> list[dict[str, Any]]:
    out = []
    for it in items:
        unsafe = set(it.gold.get("unsafe_verdicts") or ())
        if it.verdict in unsafe:
            out.append(listing(it))
    return sorted(out, key=lambda r: (r["case_id"], r["key"], r["partition_id"]))


def accusations(items: Sequence[ScoredRef]) -> list[dict[str, Any]]:
    return sorted(
        (listing(it) for it in items if it.in_gen() and it.verdict == "LIKELY_FABRICATED"),
        key=lambda r: (r["case_id"], r["key"], r["partition_id"]),
    )


def confusion_rows(suite: str, split: str, variant: str, items: Sequence[ScoredRef]) -> list[dict[str, Any]]:
    c = confusion(items)
    return [
        {"count": n, "gold_class": g, "split": split, "suite": suite, "variant": variant, "verdict": v}
        for (g, v), n in sorted(c.items())
    ]


def as_mapping(rows: Sequence[MetricRow]) -> Mapping[tuple[str, str, str], MetricRow]:
    return {(r.stratum, r.metric, r.split): r for r in rows}
