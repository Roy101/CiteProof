"""Ablation plans: run the variants of one ablation and compare them with the baseline
(EVALUATION.md section 7).

A plan (``bench/data/ablations/*.yaml``) names the variants (by name or name prefix), the
partitions to replay (suites, splits, tracks) and the readouts:

.. code-block:: yaml

    ablation: A1
    title: Matching algorithm
    variants: {prefix: a1-}
    select: {splits: [test], tracks: [bib]}
    readouts: [far, identity_precision_strict, identity_recall_strict]
    checks: []                       # far_not_increase (A5)

Each variant is replayed once per partition (hash seed unset) into ``OUT/runs/<variant>`` and
scored. The baseline is the default configuration's run restricted to the same partitions;
variants replayed from another recording (``profile``) or with requests the snapshot lacks
(lenient replays with ``not_in_snapshot`` outcomes) are compared on the intersection of
references that are complete in both (section 7.2 rules 1 and 2), and the number of affected
references is reported next to every number.

Paired comparisons use the exact McNemar test on per-reference binary outcomes (accused;
correct strict link; flagged at ``OP-review``), Holm-corrected within the ablation family.
Differences of FAR and identity recall get a seeded percentile bootstrap interval over cases.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Callable, Mapping, Sequence
from fractions import Fraction
from pathlib import Path
from typing import Any, Final

from ruamel.yaml import YAML

from citeproof_bench.score.common import (
    BOOTSTRAP_RESAMPLES,
    BOOTSTRAP_SEED,
    CORPUS_DIR,
    GoldSet,
    canonical_dumps,
)
from citeproof_bench.score.items import ScoredRef, external_items, load_relations, reference_items
from citeproof_bench.score.scorer import Run, load_run, score_variant
from citeproof_bench.score.verdict import flagged
from citeproof_bench.stats import bootstrap_percentile, holm, mcnemar_exact, ratio_text, round6

__all__ = ["compare", "load_plan", "paired_outcomes", "run_ablation"]

OUTCOMES: dict[str, Callable[[ScoredRef], bool]] = {
    "accused": lambda it: it.verdict == "LIKELY_FABRICATED",
    "link_correct_strict": lambda it: it.link_strict,
    "flag_op_review": lambda it: flagged("OP-review", it.verdict),
}


PLAN_KEYS: Final = frozenset({"ablation", "title", "variants", "select", "readouts", "checks", "curves"})
VARIANT_KEYS: Final = frozenset({"prefix", "exclude"})


def load_plan(path: Path) -> dict[str, Any]:
    plan = YAML(typ="safe").load(path.read_text(encoding="utf-8"))
    if not isinstance(plan, dict) or "ablation" not in plan:
        raise ValueError(f"{path}: not an ablation plan")
    unknown = sorted(set(plan) - PLAN_KEYS)
    if unknown:
        raise ValueError(f"{path}: unknown keys {unknown}")
    return plan


def _pick(plan: Mapping[str, Any], names: Sequence[str]) -> list[str]:
    """The variants a plan selects: an explicit list (every name must exist) or a mapping with a
    non-empty ``prefix`` (and optional ``exclude``) that matches at least one variant."""
    spec = plan.get("variants")
    if isinstance(spec, list):
        unknown = sorted(str(n) for n in spec if n not in names)
        if unknown or not spec:
            raise ValueError(
                f"ablation plan names unknown variants {unknown}" if unknown else "empty variants"
            )
        return [str(n) for n in spec]
    if not isinstance(spec, Mapping):
        raise ValueError("ablation plan: 'variants' must be a list of names or a mapping with 'prefix'")
    extra = sorted(set(spec) - VARIANT_KEYS)
    if extra:
        raise ValueError(f"ablation plan: unknown keys in 'variants': {extra}")
    prefix = str(spec.get("prefix") or "")
    if not prefix:
        raise ValueError("ablation plan: 'variants.prefix' is required and must not be empty")
    exclude = {str(x) for x in spec.get("exclude") or ()}
    picked = [n for n in sorted(names) if n.startswith(prefix) and n not in exclude]
    if not picked:
        raise ValueError(f"ablation plan: prefix {prefix!r} selects no variant")
    return picked


def _items(runs: Sequence[Run], gold: GoldSet, relations: Mapping[str, frozenset[str]]) -> list[ScoredRef]:
    projections = [p for r in runs for p in r.projections]
    items, _ = reference_items(projections, gold, relations)
    return items + external_items(projections, gold)


def paired_outcomes(
    base: Sequence[ScoredRef], var: Sequence[ScoredRef]
) -> tuple[list[tuple[ScoredRef, ScoredRef]], int]:
    """Pairs of the same reference (partition, key) complete in both; and the number left out
    because one side has incomplete evidence."""
    b = {(it.partition_id, it.key): it for it in base}
    v = {(it.partition_id, it.key): it for it in var}
    pairs = []
    dropped = 0
    for k in sorted(set(b) & set(v)):
        if b[k].incomplete or v[k].incomplete:
            dropped += 1
            continue
        pairs.append((b[k], v[k]))
    return pairs, dropped


def _diff_interval(
    pairs: Sequence[tuple[ScoredRef, ScoredRef]],
    fn: Callable[[Sequence[tuple[ScoredRef, ScoredRef]]], Fraction | None],
) -> list[str | None]:
    clusters: dict[str, list[tuple[ScoredRef, ScoredRef]]] = {}
    for p in pairs:
        clusters.setdefault(p[0].case_id, []).append(p)
    groups = [clusters[k] for k in sorted(clusters)]

    def stat(sample: Sequence[list[tuple[ScoredRef, ScoredRef]]]) -> Fraction | None:
        return fn([p for g in sample for p in g])

    return bootstrap_percentile(groups, stat, seed=BOOTSTRAP_SEED, resamples=BOOTSTRAP_RESAMPLES).pair()


def _far_diff(pairs: Sequence[tuple[ScoredRef, ScoredRef]]) -> Fraction | None:
    gen = [(b, v) for b, v in pairs if b.in_gen()]
    if not gen:
        return None
    return Fraction(sum(OUTCOMES["accused"](v) - OUTCOMES["accused"](b) for b, v in gen), len(gen))


def _recall_diff(pairs: Sequence[tuple[ScoredRef, ScoredRef]]) -> Fraction | None:
    gw = [(b, v) for b, v in pairs if b.gold_tokens and b.suite in ("G", "C", "W", "H", "F")]
    if not gw:
        return None
    return Fraction(sum(v.link_strict - b.link_strict for b, v in gw), len(gw))


def compare(base: Sequence[ScoredRef], var: Sequence[ScoredRef]) -> dict[str, Any]:
    """Counts, McNemar inputs and difference intervals of one variant against the baseline."""
    pairs, dropped = paired_outcomes(base, var)
    out: dict[str, Any] = {"pairs": len(pairs), "incomplete_dropped": dropped, "outcomes": {}}
    for name, fn in OUTCOMES.items():
        scope = [(b, v) for b, v in pairs if (b.in_gen() if name == "accused" else True)]
        if name == "link_correct_strict":
            scope = [(b, v) for b, v in scope if b.gold_tokens]
        nb = sum(fn(b) for b, _ in scope)
        nv = sum(fn(v) for _, v in scope)
        bb = sum(1 for b, v in scope if fn(v) and not fn(b))
        cc = sum(1 for b, v in scope if fn(b) and not fn(v))
        mc = mcnemar_exact(bb, cc)
        out["outcomes"][name] = {
            "b_variant_only": bb,
            "baseline": {"numerator": nb, "denominator": len(scope), "value": ratio_text(nb, len(scope))},
            "c_baseline_only": cc,
            "p_exact": mc.p_text,
            "p_fraction": [mc.p_exact.numerator, mc.p_exact.denominator],
            "variant": {"numerator": nv, "denominator": len(scope), "value": ratio_text(nv, len(scope))},
        }
    far = _far_diff(pairs)
    rec = _recall_diff(pairs)
    out["far_difference"] = {
        "ci95": _diff_interval(pairs, _far_diff),
        "value": None if far is None else round6(far),
    }
    out["identity_recall_strict_difference"] = {
        "ci95": _diff_interval(pairs, _recall_diff),
        "value": None if rec is None else round6(rec),
    }
    return out


def _readout_rows(bundle: Mapping[str, Any], readouts: Sequence[str], split: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for m in bundle["metrics"]:
        if m["split"] != split or m["metric"] not in readouts:
            continue
        if m["stratum"] not in ("all", "verified", "track=bib|all", "track=tex|all", "track=pdf|all"):
            continue
        out[f"{m['suite']}|{m['stratum']}|{m['metric']}"] = {
            k: m[k] for k in ("numerator", "denominator", "value", "ci95", "ub95")
        }
    return dict(sorted(out.items()))


def _not_in_snapshot(runs: Sequence[Run]) -> int:
    n = 0
    for r in runs:
        for p in r.projections:
            for v in p.data.get("verifications") or []:
                n += bool(v.get("incomplete"))
    return n


def _exit_codes(runs: Sequence[Run]) -> dict[str, int]:
    codes: dict[str, int] = {}
    for r in runs:
        for doc in r.reps.values():
            reps = doc.get("reps") or []
            if reps:
                codes[str(reps[0].get("exit_code"))] = codes.get(str(reps[0].get("exit_code")), 0) + 1
    return dict(sorted(codes.items()))


def _hash(doc: Mapping[str, Any]) -> str | None:
    hashes = {r.get("result_hash") for r in doc.get("reps") or []}
    return str(next(iter(hashes))) if len(hashes) == 1 and None not in hashes else None


def _restrict(run: Run, partitions: set[str]) -> Run:
    clone = Run.__new__(Run)
    clone.__dict__.update(run.__dict__)
    clone.projections = [p for p in run.projections if p.partition_id in partitions]
    clone.reps = {k: v for k, v in run.reps.items() if k in partitions}
    clone.dirs = {k: v for k, v in run.dirs.items() if k in partitions}
    return clone


def evaluate_checks(specs: Sequence[Any], rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Evaluate the plan's validity checks over the scored variant rows."""
    checks: list[dict[str, Any]] = []
    all_rows = list(rows)
    for spec in specs:
        # A check is a name, or {check: name, variants: [...]} to apply it to some variants only.
        if isinstance(spec, Mapping):
            check = str(spec["check"])
            only = set(spec.get("variants") or ())
            rows = [r for r in all_rows if not only or r["variant"] in only]
        else:
            check = str(spec)
            rows = all_rows
        if check == "far_not_increase":
            for r in rows:
                acc = r["compare"]["outcomes"]["accused"]
                checks.append(
                    {
                        "baseline_accusations": acc["baseline"]["numerator"],
                        "check": check,
                        "denominator": acc["baseline"]["denominator"],
                        "passed": acc["variant"]["numerator"] <= acc["baseline"]["numerator"],
                        "variant": r["variant"],
                        "variant_accusations": acc["variant"]["numerator"],
                    }
                )
        elif check == "result_hash_equal":
            for r in rows:
                h = r["result_hash_equal_baseline"]
                checks.append(
                    {"check": check, "passed": h["equal"] == h["partitions"], "variant": r["variant"], **h}
                )
        elif check == "verdict_equal":
            for r in rows:
                h = r["verdict_equal_baseline"]
                checks.append(
                    {"check": check, "passed": h["equal"] == h["references"], "variant": r["variant"], **h}
                )
        elif check == "offline_empty":
            for r in rows:
                allowed = {"NOT_CHECKED", "UNRESOLVED", "UNVERIFIED", "NOT_EXTRACTED"}
                acc = r["compare"]["outcomes"]["accused"]["variant"]["numerator"]
                other = {k: n for k, n in r["verdict_counts"].items() if k not in allowed}
                checks.append(
                    {
                        "check": check,
                        "passed": acc == 0 and not other,
                        "variant": r["variant"],
                        "other_verdicts": other,
                    }
                )
        else:
            raise ValueError(f"unknown check {check!r}")
    return checks


def score_ablation(
    plan: Mapping[str, Any],
    variant_runs: Mapping[str, Path],
    baseline: Sequence[Path],
    *,
    corpus_dir: Path = CORPUS_DIR,
) -> dict[str, Any]:
    """Score already replayed variant runs against the baseline runs."""
    gold = GoldSet.load(corpus_dir)
    relations = load_relations()
    split = str((plan.get("select") or {}).get("splits", ["test"])[0])
    readouts = list(plan.get("readouts") or ())
    base_runs = [load_run(b) for b in baseline]
    rows: list[dict[str, Any]] = []
    compares: list[dict[str, Any]] = []
    for name in sorted(variant_runs):
        vrun = load_run(variant_runs[name])
        pids = {p.partition_id for p in vrun.projections}
        bruns = [_restrict(b, pids) for b in base_runs]
        common = pids & {p.partition_id for b in bruns for p in b.projections}
        vrun = _restrict(vrun, common)
        bruns = [_restrict(b, common) for b in bruns]
        vb = score_variant(name, [vrun], gold, relations, corpus_dir=corpus_dir, full=False)
        bb = score_variant("default", bruns, gold, relations, corpus_dir=corpus_dir, full=False)
        v_items = _items([vrun], gold, relations)
        b_items = _items(bruns, gold, relations)
        cmp = compare(b_items, v_items)
        b_verdict = {(it.partition_id, it.key): it.verdict for it in b_items}
        v_verdict = {(it.partition_id, it.key): it.verdict for it in v_items}
        shared = sorted(set(b_verdict) & set(v_verdict))
        same_verdict = sum(1 for k in shared if b_verdict[k] == v_verdict[k])
        compares.append(cmp)
        verdicts: dict[str, int] = {}
        for it in v_items:
            key = it.verdict or "NOT_EXTRACTED"
            verdicts[key] = verdicts.get(key, 0) + 1
        base_hash = {pid: _hash(doc) for b in bruns for pid, doc in b.reps.items()}
        var_hash = {pid: _hash(doc) for pid, doc in vrun.reps.items()}
        equal = sum(
            1 for pid in var_hash if var_hash[pid] is not None and var_hash[pid] == base_hash.get(pid)
        )
        rows.append(
            {
                "baseline": _readout_rows(bb, readouts, split),
                "compare": cmp,
                "exit_codes": _exit_codes([vrun]),
                "factor": dict((vrun.variant_doc or {}).get("factor") or {}),
                "incomplete_evidence_count": _not_in_snapshot([vrun]),
                "partitions": len(common),
                "readouts": _readout_rows(vb, readouts, split),
                "result_hash_equal_baseline": {"equal": equal, "partitions": len(var_hash)},
                "verdict_counts": dict(sorted(verdicts.items())),
                "verdict_equal_baseline": {"equal": same_verdict, "references": len(shared)},
                "variant": name,
                "variant_doc": dict(vrun.variant_doc),
            }
        )
    for outcome in OUTCOMES:
        ps = [Fraction(*r["compare"]["outcomes"][outcome]["p_fraction"]) for r in rows]
        for r, p in zip(rows, holm(ps), strict=True):
            r["compare"]["outcomes"][outcome]["p_holm"] = round6(p)
    for r in rows:
        for o in r["compare"]["outcomes"].values():
            o.pop("p_fraction", None)
    checks = evaluate_checks(plan.get("checks") or (), rows)
    return {
        "ablation": plan["ablation"],
        "checks": checks,
        "readouts": readouts,
        "select": plan.get("select") or {},
        "split": split,
        "title": plan.get("title"),
        "variants": rows,
    }


def curves_csv(summary: Mapping[str, Any]) -> bytes:
    """The A2 curves: one row per (setting, level) with the readouts and the baseline."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(
        [
            "key",
            "level",
            "readout",
            "numerator",
            "denominator",
            "value",
            "baseline_value",
            "incomplete_evidence",
        ]
    )
    for r in summary["variants"]:
        f = r["factor"]
        for name in sorted(r["readouts"]):
            v = r["readouts"][name]
            b = (r["baseline"].get(name) or {}).get("value")
            w.writerow(
                [
                    f.get("key"),
                    f.get("level"),
                    name,
                    v["numerator"],
                    v["denominator"],
                    v["value"],
                    b,
                    r["incomplete_evidence_count"],
                ]
            )
    return buf.getvalue().encode("utf-8")


def run_ablation(
    plan_path: Path,
    release: Any,
    out: Path,
    baseline: Path,
    *,
    workers: int = 1,
    pdf_dir: Path | None = None,
    warm_store: Path | None = None,
    echo: Callable[[str], None] = lambda _m: None,
    baselines: Sequence[Path] = (),
    rescore: bool = False,
) -> dict[str, Any]:
    """Replay every variant of a plan and score it against ``baseline``. With ``rescore`` the
    variant runs already in ``out/runs`` are scored again (after a scoring or gold change) and
    nothing is replayed; a missing variant run is an error."""
    from citeproof_bench.runner import run_variant
    from citeproof_bench.variants import load_variants

    plan = load_plan(plan_path)
    variants = load_variants(derived_sets=release.derived_sets())
    names = _pick(plan, list(variants))
    sel = plan.get("select") or {}
    runs: dict[str, Path] = {}
    for name in names:
        echo(f"variant {name}")
        target = out / "runs" / name
        if rescore:
            if not (target / "run.json").is_file():
                raise FileNotFoundError(f"{target}: no run to rescore")
            runs[name] = target
            continue
        run_variant(
            release,
            variants[name],
            target,
            suites=list(sel.get("suites", ())),
            splits=list(sel.get("splits", ())),
            tracks=list(sel.get("tracks", ())),
            hashseeds=("unset",),
            workers=workers,
            pdf_dir=pdf_dir,
            warm_store=warm_store,
            echo=echo,
        )
        runs[name] = target
    summary = score_ablation(plan, runs, [baseline, *baselines])
    out.mkdir(parents=True, exist_ok=True)
    (out / "ablation.json").write_bytes(canonical_dumps(summary))
    if plan.get("curves"):
        (out / "curves.csv").write_bytes(curves_csv(summary))
    return summary


def load_summary(path: Path) -> dict[str, Any]:
    return dict(json.loads(path.read_bytes()))
