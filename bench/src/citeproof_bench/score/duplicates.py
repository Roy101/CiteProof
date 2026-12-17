"""Duplicate detection (suite D; EVALUATION.md section 6.11).

The unit is the unordered entry pair within one ``.bib`` file. Gold same-publication pairs are
the pairs inside gold groups of class ``confirmed`` or ``probable``; a predicted pair is two
entries in one ``DuplicateGroup``. Entries the gold marks as unscored (the middle record of a
transitivity trap) and the second copy of a repeated key (``key_collision``, scored as
``CP-SYN-002``) are left out of the pair metrics.

* pairwise P/R/F1 overall; recall of gold ``confirmed`` pairs; precision of predicted
  ``confirmed`` and of predicted ``probable`` pairs; class-exact accuracy over gold pairs found;
* B-cubed precision and recall over entries (averages of exact ratios; ``method = bcubed``);
* exact-group rate, cannot-link violations (gold cannot-link pairs inside one predicted group),
  hard-negative merges (gold ``unrelated`` pairs inside one group), transitivity-trap refusals;
* related links: P/R per kind on (unordered pair, kind);
* canonical selection: exactly matched groups whose canonical member is the gold canonical key;
* migration map exactness: files whose key migrations equal the gold map;
* key collisions: gold ``key_collision`` groups with a ``CP-SYN-002`` issue on the repeated key.
"""

from __future__ import annotations

from collections.abc import Sequence
from fractions import Fraction
from itertools import combinations
from typing import Any

from citeproof_bench.score.common import GoldSet, MetricRow, Projection, count_row, ratio_row
from citeproof_bench.stats import f_beta, round6

__all__ = ["duplicate_rows"]


def _pairs(members: Sequence[str]) -> set[frozenset[str]]:
    return {frozenset(p) for p in combinations(sorted(set(members)), 2)}


def _value_row(
    split: str, variant: str, stratum: str, metric: str, value: Fraction | None, n: int
) -> MetricRow:
    return MetricRow(
        "D",
        split,
        stratum,
        variant,
        metric,
        "entry",
        None,
        n,
        None if value is None else round6(value),
        (None, None),
        "bcubed",
    )


def duplicate_rows(
    split: str, variant: str, projections: Sequence[Projection], gold: GoldSet
) -> tuple[list[MetricRow], list[dict[str, Any]]]:
    parts = [p for p in projections if p.case_id.startswith("D-") and p.ok]
    rows: list[MetricRow] = []
    details: list[dict[str, Any]] = []
    if not parts:
        return rows, details
    tp = fp = fn = 0
    conf_gold = conf_found = 0
    pred_conf = pred_conf_ok = pred_prob = pred_prob_ok = 0
    class_ok = class_n = 0
    b3p: list[Fraction] = []
    b3r: list[Fraction] = []
    exact = gold_groups = 0
    cannot = hard_neg = 0
    canon_ok = canon_n = 0
    mig_ok = 0
    coll_ok = coll_n = 0
    refused = 0
    rel_counts: dict[str, list[int]] = {}
    for p in parts:
        g = gold.duplicates.get(p.case_id)
        if g is None:
            continue
        unscored = set(g.get("unscored") or ())
        collisions = [grp for grp in g["groups"] if grp["duplicate_class"] == "key_collision"]
        skip = unscored | {k for grp in collisions for k in grp["keys"] if "#" in k}
        ggroups = [grp for grp in g["groups"] if grp["duplicate_class"] in ("confirmed", "probable")]
        gold_pair_class: dict[frozenset[str], str] = {}
        for grp in ggroups:
            keys = [k for k in grp["keys"] if k not in skip]
            for pr in _pairs(keys):
                gold_pair_class[pr] = grp["duplicate_class"]
        pgroups = [grp for grp in p.data.get("duplicate_groups") or []]
        pred_pair_class: dict[frozenset[str], str] = {}
        for grp in pgroups:
            keys = [k for k in grp["members"] if k not in skip]
            for pr in _pairs(keys):
                pred_pair_class[pr] = str(grp["class"])
        gold_pairs, pred_pairs = set(gold_pair_class), set(pred_pair_class)
        tp += len(gold_pairs & pred_pairs)
        fp += len(pred_pairs - gold_pairs)
        fn += len(gold_pairs - pred_pairs)
        for pr, cls in gold_pair_class.items():
            if cls == "confirmed":
                conf_gold += 1
                conf_found += pr in pred_pairs
            if pr in pred_pairs:
                class_n += 1
                class_ok += pred_pair_class[pr] == cls
        for pr, cls in pred_pair_class.items():
            if cls == "confirmed":
                pred_conf += 1
                pred_conf_ok += pr in gold_pairs
            elif cls == "probable":
                pred_prob += 1
                pred_prob_ok += pr in gold_pairs
        # B-cubed over the file's entries
        entries = {r["logical_key"] for r in p.data.get("records") or [] if r.get("logical_key")} - skip
        gmap: dict[str, set[str]] = {e: {e} for e in entries}
        for grp in ggroups:
            gkeys = {k for k in grp["keys"] if k in entries}
            for k in gkeys:
                gmap[k] = gkeys
        pmap: dict[str, set[str]] = {e: {e} for e in entries}
        for grp in pgroups:
            pkeys = {k for k in grp["members"] if k in entries}
            for k in pkeys:
                pmap[k] = pkeys
        for e in sorted(entries):
            inter = len(pmap[e] & gmap[e])
            b3p.append(Fraction(inter, len(pmap[e])))
            b3r.append(Fraction(inter, len(gmap[e])))
        # groups, canonical selection
        pred_sets = {frozenset(k for k in grp["members"] if k not in skip): grp for grp in pgroups}
        for grp in ggroups:
            gold_groups += 1
            gset = frozenset(k for k in grp["keys"] if k not in skip)
            if gset in pred_sets:
                exact += 1
                canon_n += 1
                canon_ok += pred_sets[gset].get("canonical") == grp["canonical_key"]
        for a, b in g.get("cannot_link") or []:
            cannot += sum(1 for grp in pgroups if a in grp["members"] and b in grp["members"])
        for rel in g.get("related") or []:
            if rel["kind"] == "unrelated":
                hard_neg += sum(
                    1 for grp in pgroups if rel["a"] in grp["members"] and rel["b"] in grp["members"]
                )
        refused += sum(int(grp.get("refused_merges") or 0) for grp in pgroups)
        # related links
        pred_rel = {(frozenset((a, b)), k) for a, b, k in p.data.get("related_links") or []}
        gold_rel = {
            (frozenset((r["a"], r["b"])), r["kind"])
            for r in g.get("related") or []
            if r["kind"] != "unrelated"
        }
        for kind in sorted({k for _, k in pred_rel | gold_rel}):
            slot = rel_counts.setdefault(kind, [0, 0, 0])
            pk = {x for x in pred_rel if x[1] == kind}
            gk = {x for x in gold_rel if x[1] == kind}
            slot[0] += len(pk & gk)
            slot[1] += len(pk)
            slot[2] += len(gk)
        # migration map
        pred_map = {f"key:{a}": f"key:{b}" for a, b in p.data.get("key_migrations") or []}
        gold_map = dict(g.get("migration_map") or {})
        mig_ok += pred_map == gold_map
        details.append(
            {
                "case_id": p.case_id,
                "migration_equal": pred_map == gold_map,
                "missing_migrations": sorted(set(gold_map.items()) - set(pred_map.items())),
                "extra_migrations": sorted(set(pred_map.items()) - set(gold_map.items())),
            }
        )
        # key collisions
        sev = {(i.get("rule_id"), i.get("logical_key")) for i in p.data.get("issues") or []}
        for grp in collisions:
            coll_n += 1
            coll_ok += any(("CP-SYN-002", k) in sev for k in grp["keys"])
    s = "all"
    rows.append(ratio_row("D", split, s, variant, "pair_precision", tp, tp + fp, unit="pair"))
    rows.append(ratio_row("D", split, s, variant, "pair_recall", tp, tp + fn, unit="pair"))
    f1 = f_beta(tp, fp, fn, Fraction(1))
    rows.append(
        MetricRow(
            "D",
            split,
            s,
            variant,
            "pair_f1",
            "pair",
            2 * tp,
            2 * tp + fp + fn,
            None if f1 is None else round6(f1),
            (None, None),
            "point",
        )
    )
    rows.append(
        ratio_row("D", split, s, variant, "confirmed_pair_recall", conf_found, conf_gold, unit="pair")
    )
    rows.append(
        ratio_row("D", split, s, variant, "confirmed_pair_precision", pred_conf_ok, pred_conf, unit="pair")
    )
    rows.append(
        ratio_row("D", split, s, variant, "probable_pair_precision", pred_prob_ok, pred_prob, unit="pair")
    )
    rows.append(ratio_row("D", split, s, variant, "class_exact_accuracy", class_ok, class_n, unit="pair"))
    bp = sum(b3p, Fraction(0)) / len(b3p) if b3p else None
    br = sum(b3r, Fraction(0)) / len(b3r) if b3r else None
    rows.append(_value_row(split, variant, s, "bcubed_precision", bp, len(b3p)))
    rows.append(_value_row(split, variant, s, "bcubed_recall", br, len(b3r)))
    bf = None if bp is None or br is None or bp + br == 0 else 2 * bp * br / (bp + br)
    rows.append(_value_row(split, variant, s, "bcubed_f1", bf, len(b3p)))
    rows.append(ratio_row("D", split, s, variant, "exact_group_rate", exact, gold_groups, unit="group"))
    rows.append(ratio_row("D", split, s, variant, "canonical_accuracy", canon_ok, canon_n, unit="group"))
    rows.append(ratio_row("D", split, s, variant, "migration_map_exact", mig_ok, len(details), unit="file"))
    rows.append(ratio_row("D", split, s, variant, "key_collision_recall", coll_ok, coll_n, unit="group"))
    rows.append(count_row("D", split, s, variant, "cannot_link_violations", cannot))
    rows.append(count_row("D", split, s, variant, "hard_negative_merges", hard_neg))
    rows.append(count_row("D", split, s, variant, "refused_merges_logged", refused))
    for kind, (ok, pn, gn) in sorted(rel_counts.items()):
        rows.append(ratio_row("D", split, f"kind={kind}", variant, "related_precision", ok, pn, unit="link"))
        rows.append(ratio_row("D", split, f"kind={kind}", variant, "related_recall", ok, gn, unit="link"))
    rok = sum(v[0] for v in rel_counts.values())
    rows.append(
        ratio_row(
            "D",
            split,
            s,
            variant,
            "related_precision",
            rok,
            sum(v[1] for v in rel_counts.values()),
            unit="link",
        )
    )
    rows.append(
        ratio_row(
            "D", split, s, variant, "related_recall", rok, sum(v[2] for v in rel_counts.values()), unit="link"
        )
    )
    return rows, details
