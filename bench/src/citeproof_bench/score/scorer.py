"""Score run folders: every metric of EVALUATION.md section 6 for one or more runs.

:func:`score_runs` reads the run folders written by :mod:`citeproof_bench.runner` (one variant
per folder; several folders of the same variant are pooled, e.g. the dev/validation run and the
test run) and returns the score bundle that :mod:`citeproof_bench.report` turns into the bench
report. Every value is derived from the files on disk; nothing is estimated.

The bundle is canonical JSON-able. Its ``volatile`` part (runtime) never enters a hash.
"""

from __future__ import annotations

import hashlib
import json
import statistics
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from citeproof_bench.score.common import (
    CORPUS_DIR,
    DATA_DIR,
    EXTERNAL_GOLD,
    GoldSet,
    MetricRow,
    Projection,
    count_row,
    load_projection,
    ratio_row,
)
from citeproof_bench.score.consistency import consistency_rows, syntax_rows
from citeproof_bench.score.correction import correction_rows, integrity_for_partition
from citeproof_bench.score.duplicates import duplicate_rows
from citeproof_bench.score.external import external_section
from citeproof_bench.score.fabricated import fabricated_rows
from citeproof_bench.score.identity import identity_rows
from citeproof_bench.score.items import (
    ScoredRef,
    attach_input_dois,
    external_items,
    is_paste,
    load_relations,
    paste_items,
    reference_items,
)
from citeproof_bench.score.paste import paste_outcomes, paste_rows
from citeproof_bench.score.requests import request_rows, request_table
from citeproof_bench.score.style import style_rows
from citeproof_bench.score.verdict import (
    OPERATING_POINTS,
    accusations,
    confusion_rows,
    operating_point,
    per_verdict_precision_rows,
    reference_unit_rows,
    safety_rows,
    statement_rows,
    unresolved_rows,
    unsafe_list,
)

__all__ = ["Stratum", "load_run", "reference_strata", "score_runs"]

Stratum = tuple[str, Callable[[ScoredRef], bool]]
SPLITS: Final = ("dev", "validation", "test")
REF_SUITE: Final = "GFCWH"
CORRECTION_STRATA: Final = ("track=", "suite=", "corruption=", "corruption_origin=")


def _doi(it: ScoredRef) -> str:
    return "present" if it.gold.get("doi_present") else "absent"


def _doi_input(it: ScoredRef) -> str:
    """Whether the rendered input of the item's track carries a DOI (``unknown`` when the case
    file was not found)."""
    if it.doi_in_input is None:
        return "unknown"
    return "present" if it.doi_in_input else "absent"


def _true(it: ScoredRef) -> bool:
    return True


def _suite_gc(it: ScoredRef) -> bool:
    return it.suite in ("G", "C")


def _eq(get: Callable[[ScoredRef], str], value: str) -> Callable[[ScoredRef], bool]:
    def pred(it: ScoredRef) -> bool:
        return get(it) == value

    return pred


def reference_strata(items: Sequence[ScoredRef]) -> list[Stratum]:
    """The strata of EVALUATION.md section 6 present in ``items`` (sorted, deterministic)."""
    strata: list[Stratum] = [("all", _true), ("suite=G+C", _suite_gc)]

    def add(label: str, values: Iterable[str], get: Callable[[ScoredRef], str]) -> None:
        for v in sorted(set(values)):
            strata.append((f"{label}={v}", _eq(get, v)))

    add("suite", (it.suite for it in items), lambda it: it.suite)
    add("track", (it.track for it in items), lambda it: it.track)
    add("track_detail", (it.track_detail for it in items), lambda it: it.track_detail)
    add("domain", (str(it.gold.get("domain")) for it in items), lambda it: str(it.gold.get("domain")))
    add(
        "work_kind", (str(it.gold.get("work_kind")) for it in items), lambda it: str(it.gold.get("work_kind"))
    )
    add("doi", (_doi(it) for it in items), _doi)
    add("doi_input", (_doi_input(it) for it in items), _doi_input)
    add("class", (it.gold_class for it in items), lambda it: it.gold_class)
    add(
        "generator",
        (str(it.gold.get("generator_type")) for it in items if it.gold.get("generator_type")),
        lambda it: str(it.gold.get("generator_type")),
    )
    codes = sorted({str(c) for it in items for c in it.gold.get("corruptions") or []})
    for code in codes:
        strata.append((f"corruption={code}", _where(corruption=code)))
    combos = sorted({(str(it.gold.get("domain")), _doi(it), it.track) for it in items})
    for d, doi, tr in combos:
        strata.append((f"domain={d}|doi={doi}|track={tr}", _where(domain=d, doi=doi, track=tr)))
    combos = sorted({(str(it.gold.get("domain")), _doi_input(it), it.track) for it in items})
    for d, doi, tr in combos:
        strata.append((f"domain={d}|doi_input={doi}|track={tr}", _where(domain=d, doi_input=doi, track=tr)))
    for tr, doi in sorted({(it.track_detail, _doi_input(it)) for it in items}):
        strata.append((f"track_detail={tr}|doi_input={doi}", _where(track_detail=tr, doi_input=doi)))
    for tr in sorted({it.track for it in items}):
        strata.append((f"suite=G+C|track={tr}", _where(gc=True, track=tr)))
    for doi in sorted({_doi(it) for it in items}):
        strata.append((f"suite=G+C|doi={doi}", _where(gc=True, doi=doi)))
    for doi in sorted({_doi_input(it) for it in items}):
        strata.append((f"suite=G+C|doi_input={doi}", _where(gc=True, doi_input=doi)))
    add("corruption_origin", (_origin(it) for it in items), _origin)
    return strata


def _origin(it: ScoredRef) -> str:
    """``real`` (an organic difference between the citing source and the registry record: the
    gold value is the registry value, so scoring it is circular), ``synthetic`` (only seeded
    corruptions) or ``none``."""
    codes = [str(c) for c in it.gold.get("corruptions") or []]
    if "REAL" in codes:
        return "real"
    return "synthetic" if codes else "none"


def _where(
    *,
    corruption: str | None = None,
    domain: str | None = None,
    doi: str | None = None,
    doi_input: str | None = None,
    track: str | None = None,
    track_detail: str | None = None,
    gc: bool = False,
    gold_class: str | None = None,
    gen: bool = False,
    work_kind: str | None = None,
) -> Callable[[ScoredRef], bool]:
    """A conjunction of simple conditions on a scored reference."""

    def pred(it: ScoredRef) -> bool:
        if corruption is not None and corruption not in (it.gold.get("corruptions") or []):
            return False
        if domain is not None and str(it.gold.get("domain")) != domain:
            return False
        if doi is not None and _doi(it) != doi:
            return False
        if doi_input is not None and _doi_input(it) != doi_input:
            return False
        if track is not None and it.track != track:
            return False
        if track_detail is not None and it.track_detail != track_detail:
            return False
        if gc and it.suite not in ("G", "C"):
            return False
        if gold_class is not None and it.gold_class != gold_class:
            return False
        if gen and not it.in_gen():
            return False
        return work_kind is None or str(it.gold.get("work_kind")) == work_kind

    return pred


def _unresolved_scopes(items: Sequence[ScoredRef]) -> list[Stratum]:
    scopes: list[Stratum] = [
        ("genuine_clean|doi=present", _where(gold_class="genuine_clean", doi="present")),
        ("genuine_clean|doi=absent", _where(gold_class="genuine_clean", doi="absent")),
        ("genuine_unindexed", _where(gold_class="genuine_unindexed")),
        ("gen", _where(gen=True)),
    ]
    for d in sorted({str(it.gold.get("domain")) for it in items}):
        scopes.append(
            (
                f"genuine_clean|doi=absent|domain={d}",
                _where(gold_class="genuine_clean", doi="absent", domain=d),
            )
        )
        scopes.append((f"gen|domain={d}", _where(gen=True, domain=d)))
    for k in sorted({str(it.gold.get("work_kind")) for it in items}):
        scopes.append((f"gen|work_kind={k}", _where(gen=True, work_kind=k)))
    for tr in sorted({it.track for it in items}):
        scopes.append(
            (
                f"genuine_clean|doi=present|track={tr}",
                _where(gold_class="genuine_clean", doi="present", track=tr),
            )
        )
    return scopes


# ============================================================================ loading


class Run:
    """One run folder: its manifest, projections, repetition files and corrected bibliographies."""

    def __init__(self, root: Path) -> None:
        self.root = root
        manifest = json.loads((root / "run.json").read_bytes())
        self.manifest: Mapping[str, Any] = manifest
        variant = (manifest.get("spec") or {}).get("variant") or {}
        self.variant: str = str(variant.get("name") or "default")
        self.variant_doc: Mapping[str, Any] = variant
        self.projections: list[Projection] = []
        self.reps: dict[str, Mapping[str, Any]] = {}
        self.dirs: dict[str, Path] = {}
        for d in sorted((root / "partitions").iterdir()) if (root / "partitions").is_dir() else ():
            out = d / "outcome.json.gz"
            reps = d / "reps.json"
            if not out.is_file() or not reps.is_file():
                continue
            p = load_projection(out)
            self.projections.append(p)
            self.reps[p.partition_id] = json.loads(reps.read_bytes())
            self.dirs[p.partition_id] = d


def load_run(root: Path) -> Run:
    return Run(root)


# ============================================================================ helpers


def _diffs_by_record(projections: Sequence[Projection]) -> dict[tuple[str, str], list[Mapping[str, Any]]]:
    out: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for p in projections:
        for d in p.data.get("corrections") or []:
            if d.get("record_id") is None:
                continue
            out.setdefault((p.partition_id, str(d["record_id"])), []).append(d)
    return out


def _integrity(runs: Sequence[Run], corpus_dir: Path, split: str | None = None) -> dict[str, Any]:
    totals = {
        "entries": 0,
        "missing_or_reordered": 0,
        "unbalanced": 0,
        "changed_untouched": 0,
        "changed_other_field": 0,
    }
    files = 0
    failures: list[dict[str, Any]] = []
    for run in runs:
        for p in run.projections:
            if p.track != "bib" or not p.ok or (split is not None and p.split != split):
                continue
            res = integrity_for_partition(
                corpus_dir / "cases" / p.case_id / "refs.bib",
                run.dirs[p.partition_id] / "corrected.bib",
                p.data.get("corrections") or [],
            )
            if res is None:
                continue
            files += 1
            for k, v in res.items():
                totals[k] += int(v)
            bad = {k: v for k, v in res.items() if k != "entries" and v}
            if bad:
                failures.append({"partition_id": p.partition_id, **bad})
    violations = sum(v for k, v in totals.items() if k != "entries")
    return {"failures": failures, "files": files, "totals": totals, "violations": violations}


def _timing(runs: Sequence[Run]) -> list[dict[str, Any]]:
    """Median and p95 wall/CPU per case, normalized per reference and per PDF page (volatile)."""
    rows: list[dict[str, Any]] = []
    for run in runs:
        for p in run.projections:
            reps = run.reps[p.partition_id].get("reps") or []
            wall = sorted(
                int((r.get("volatile") or {}).get("wall_ns") or 0)
                for r in reps
                if (r.get("volatile") or {}).get("wall_ns")
            )
            cpu = sorted(
                int((r.get("volatile") or {}).get("cpu_ns") or 0)
                for r in reps
                if (r.get("volatile") or {}).get("cpu_ns")
            )
            if not wall:
                continue
            refs = len(p.data.get("records") or [])
            rows.append(
                {
                    "cpu_median_s": round(statistics.median(cpu) / 1e9, 3) if cpu else None,
                    "partition_id": p.partition_id,
                    "references": refs,
                    "runs": len(wall),
                    "suite": p.suite,
                    "track": p.track,
                    "variant": run.variant,
                    "wall_median_s": round(statistics.median(wall) / 1e9, 3),
                    "wall_p95_s": round(wall[max(1, -(-95 * len(wall) // 100)) - 1] / 1e9, 3),
                }
            )
    return sorted(rows, key=lambda r: (r["variant"], r["partition_id"]))


def _p95(values: Sequence[float]) -> float | None:
    if not values:
        return None
    v = sorted(values)
    return v[max(1, -(-95 * len(v) // 100)) - 1]


def timing_summary(rows: Sequence[Mapping[str, Any]], extract_runtime: Path | None) -> list[dict[str, Any]]:
    """Per-track runtime summaries (and the ``extract`` timing of suite E when available)."""
    out: list[dict[str, Any]] = []
    groups: dict[str, list[Mapping[str, Any]]] = {}
    for r in rows:
        fam = str(r["track"]).split("-")[0]
        groups.setdefault(f"{r['suite']}|{fam}", []).append(r)
        groups.setdefault(f"all|{fam}", []).append(r)
    for name in sorted(groups):
        g = groups[name]
        per100 = [float(r["wall_median_s"]) * 100 / r["references"] for r in g if r["references"]]
        med = [float(r["wall_median_s"]) for r in g]
        out.append(
            {
                "cases": len(g),
                "median_case_wall_s": round(statistics.median(med), 3),
                "median_wall_s_per_100_references": round(statistics.median(per100), 3) if per100 else None,
                "p95_case_wall_s": round(_p95(med) or 0.0, 3),
                "scope": name,
            }
        )
    if extract_runtime is not None and extract_runtime.is_file():
        docs = json.loads(extract_runtime.read_bytes())
        for cond in sorted({str(d.get("condition")) for d in docs}):
            per_doc = [
                statistics.median(d["wall_ns"]) / 1e9
                for d in docs
                if d.get("condition") == cond and d.get("wall_ns")
            ]
            if per_doc:
                out.append(
                    {
                        "cases": len(per_doc),
                        "median_case_wall_s": round(statistics.median(per_doc), 3),
                        "median_wall_s_per_100_references": None,
                        "p95_case_wall_s": round(_p95(per_doc) or 0.0, 3),
                        "scope": f"E|extract|{cond}",
                    }
                )
    return out


def _outcome_rows(
    variant: str, items: Sequence[ScoredRef], facts: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    by_item = {(f["item"].partition_id, f["item"].key): f for f in facts}
    rows = []
    for it in items:
        f = by_item.get((it.partition_id, it.key))
        acceptable = set(it.gold.get("acceptable_verdicts") or ()) | {it.gold.get("preferred_verdict")}
        rows.append(
            {
                "acceptable": None if not it.gold.get("preferred_verdict") else it.verdict in acceptable,
                "case_id": it.case_id,
                "corruptions": "+".join(str(c) for c in it.gold.get("corruptions") or []),
                "diffs_correct": f["diffs_correct"] if f else 0,
                "diffs_total": f["diffs_total"] if f else 0,
                "gold_class": it.gold_class,
                "key": it.key,
                "link_correct_lenient": it.link_lenient,
                "link_correct_strict": it.link_strict,
                "logical_requests": it.requests,
                "partition_id": it.partition_id,
                "split": it.split,
                "track": it.track_detail,
                "unsafe": it.verdict in set(it.gold.get("unsafe_verdicts") or ()),
                "variant": variant,
                "verdict": it.verdict or "NOT_EXTRACTED",
            }
        )
    return sorted(rows, key=lambda r: (r["variant"], r["case_id"], r["key"], r["partition_id"]))


def _incomplete(items: Sequence[ScoredRef]) -> list[dict[str, Any]]:
    return sorted(
        (
            {"key": it.key, "partition_id": it.partition_id, "verdict": it.verdict}
            for it in items
            if it.incomplete
        ),
        key=lambda r: (r["partition_id"], r["key"]),
    )


# ============================================================================ scoring


def score_variant(
    variant: str,
    runs: Sequence[Run],
    gold: GoldSet,
    relations: Mapping[str, frozenset[str]],
    *,
    corpus_dir: Path = CORPUS_DIR,
    full: bool = True,
) -> dict[str, Any]:
    """Score the runs of one variant (``full`` adds the per-reference outcome rows).

    Paste-track partitions (EVALUATION.md section 2.17) are scored by
    :func:`citeproof_bench.score.paste.paste_rows` only (suite ``P``, bundle key ``paste``);
    every other metric is computed without them, so adding them changes no other row."""
    every = [p for r in runs for p in r.projections]
    pasted = [p for p in every if is_paste(p)]
    projections = [p for p in every if not is_paste(p)]
    failed = sorted(p.partition_id for p in every if not p.ok)
    items, unaligned = reference_items(projections, gold, relations)
    items = attach_input_dois(items, corpus_dir / "cases")
    diffs = _diffs_by_record(projections)
    metrics: list[MetricRow] = []
    confusion: list[dict[str, Any]] = []
    ops: list[dict[str, Any]] = []
    facts_all: list[Mapping[str, Any]] = []
    extras: dict[str, Any] = {"duplicates": [], "consistency_unmatched": [], "style_unmatched": []}
    for split in SPLITS:
        sel = [it for it in items if it.split == split]
        parts = [p for p in projections if p.split == split]
        if sel:
            strata = reference_strata(sel)
            metrics += safety_rows(REF_SUITE, split, variant, strata, sel)
            metrics += reference_unit_rows(REF_SUITE, split, variant, sel)
            metrics += identity_rows(REF_SUITE, split, variant, strata, sel)
            fab_strata = [
                s for s in strata if s[0] == "all" or s[0].startswith(("track=", "suite=", "domain=", "doi="))
            ]
            fab_strata = [s for s in fab_strata if "|" not in s[0]]
            metrics += fabricated_rows(REF_SUITE, split, variant, fab_strata, sel)
            corr_strata = [
                s
                for s in strata
                if s[0] in ("all",)
                or s[0].startswith(("track=", "suite=", "corruption=", "corruption_origin="))
            ]
            corr_strata = [s for s in corr_strata if "|" not in s[0]]
            rows, facts = correction_rows(REF_SUITE, split, variant, corr_strata, sel, diffs)
            metrics += rows
            facts_all += facts
            metrics += unresolved_rows(REF_SUITE, split, variant, _unresolved_scopes(sel), sel)
            metrics += per_verdict_precision_rows(REF_SUITE, split, variant, sel)
            metrics += statement_rows(REF_SUITE, split, variant, sel)
            confusion += confusion_rows(REF_SUITE, split, variant, sel)
            for op in OPERATING_POINTS:
                for label, positive in (
                    ("fabricated", lambda it: it.gold_class == "fabricated"),
                    ("problem", lambda it: not it.in_gen()),
                ):
                    row = operating_point(sel, op, positive)
                    row.update(positive=label, split=split, suite=REF_SUITE, variant=variant)
                    ops.append(row)
            metrics += request_rows(split, variant, parts, sel)
        if parts:
            k_rows, k_left = consistency_rows(split, variant, parts, gold)
            metrics += k_rows
            extras["consistency_unmatched"] += k_left
            metrics += syntax_rows(split, variant, parts, gold)
            s_rows, s_left = style_rows(split, variant, parts, gold)
            metrics += s_rows
            extras["style_unmatched"] += s_left
            d_rows, d_details = duplicate_rows(split, variant, parts, gold)
            metrics += d_rows
            extras["duplicates"] += d_details
    x_items = external_items(projections, gold)
    x_rows, x_section = external_section(variant, x_items)
    metrics += x_rows
    for split in SPLITS:
        scope = [it for it in items + x_items if it.split == split or (split == "test" and it.suite == "X")]
        if scope:
            metrics.append(
                ratio_row(
                    "all",
                    split,
                    "all",
                    variant,
                    "accusations_any_class",
                    sum(1 for it in scope if it.verdict == "LIKELY_FABRICATED"),
                    len(scope),
                )
            )
    if x_items:
        confusion += confusion_rows("X", "test", variant, x_items)
    integrity = _integrity(runs, corpus_dir)
    for split in SPLITS:
        per = _integrity(runs, corpus_dir, split)
        if per["files"]:
            metrics.append(
                count_row(REF_SUITE, split, "bib", variant, "entry_integrity_violations", per["violations"])
            )
            metrics.append(count_row(REF_SUITE, split, "bib", variant, "entry_integrity_files", per["files"]))
    incomplete = _incomplete(items + x_items)
    fingerprints = sorted(
        {str(d.get("env_fingerprint")) for r in runs for d in r.reps.values() if d.get("env_fingerprint")}
    )
    snapshot_ids = sorted({str(p.data.get("snapshot_id")) for p in projections if p.data.get("snapshot_id")})
    system = {
        "config_hashes": sorted(
            {str(p.data.get("config_hash")) for p in projections if p.data.get("config_hash")}
        ),
        "environment_fingerprints": fingerprints,
        "rules_hashes": sorted(
            {str(p.data.get("rules_hash")) for p in projections if p.data.get("rules_hash")}
        ),
        "snapshot_ids_sha256": hashlib.sha256("\n".join(snapshot_ids).encode()).hexdigest(),
        "snapshots": len(snapshot_ids),
    }
    bundle: dict[str, Any] = {
        "system": system,
        "accusations": accusations(items + x_items),
        "confusion": sorted(
            confusion, key=lambda r: (r["suite"], r["split"], r["variant"], r["gold_class"], r["verdict"])
        ),
        "external": x_section,
        "extras": {k: sorted(v, key=lambda r: json.dumps(r, sort_keys=True)) for k, v in extras.items()},
        "failed_partitions": failed,
        "incomplete_evidence": incomplete,
        "integrity": integrity,
        "metrics": [m.jsonable() for m in sorted(metrics, key=MetricRow.sort_key)],
        "operating_points": sorted(ops, key=lambda r: (r["suite"], r["split"], r["positive"], r["op"])),
        "partitions": len(projections),
        "references": len(items),
        "requests": request_table(projections, variant),
        "unaligned_records": len(unaligned),
        "unaligned_accusations": sorted(
            (u for u in unaligned if u.get("verdict") == "LIKELY_FABRICATED"),
            key=lambda r: (r["partition_id"], r["record_id"]),
        ),
        "unsafe": unsafe_list(items + x_items),
        "variant": variant,
        "variant_doc": dict(runs[0].variant_doc) if runs else {},
    }
    p_items: list[ScoredRef] = []
    if pasted:
        p_items, p_unaligned = paste_items(pasted, gold, relations)
        p_metrics: list[MetricRow] = []
        p_details: dict[str, Any] = {}
        for split in SPLITS:
            rows, details = paste_rows(split, variant, pasted, gold, p_items, p_unaligned)
            p_metrics += rows
            if details:
                p_details[split] = details
        bundle["metrics"] = [m.jsonable() for m in sorted(metrics + p_metrics, key=MetricRow.sort_key)]
        bundle["paste"] = {
            "details": p_details,
            "documents": len(pasted),
            "failed_partitions": sorted(f for f in failed if ".paste-" in f or ".docx-" in f),
            "references": len(p_items),
            "unaligned_records": len(p_unaligned),
        }
    if full:
        bundle["outcomes"] = sorted(
            _outcome_rows(variant, items + x_items, facts_all) + paste_outcomes(variant, p_items),
            key=lambda r: (r["variant"], r["case_id"], r["key"], r["partition_id"]),
        )
    return bundle


def corpus_pools(corpus: Path) -> Path:
    """The pool folder a corpus was built from (``pools_dir`` of its manifest; ``pools`` for v1)."""
    manifest = corpus / "manifest.json"
    name = "pools"
    if manifest.is_file():
        name = str(json.loads(manifest.read_text(encoding="utf-8")).get("pools_dir", "pools"))
    return DATA_DIR / name


def score_runs(
    runs: Sequence[Path],
    *,
    corpus_dir: Path | None = None,
    external_gold: Path | None = EXTERNAL_GOLD,
    full: bool = True,
    paste_dir: Path | None = None,
) -> dict[str, Any]:
    """Score run folders (grouped by variant) and return the score bundle (``paste_dir``: the
    paste-track build whose ``gold/paste.jsonl`` scores the paste partitions)."""
    corpus = corpus_dir or CORPUS_DIR
    gold = GoldSet.load(corpus, external_gold, paste_dir=paste_dir)
    relations = load_relations(corpus_pools(corpus) / "genuine")
    loaded = [load_run(r) for r in runs]
    by_variant: dict[str, list[Run]] = {}
    for run in loaded:
        by_variant.setdefault(run.variant, []).append(run)
    variants = {
        name: score_variant(name, rs, gold, relations, corpus_dir=corpus, full=full)
        for name, rs in sorted(by_variant.items())
    }
    metrics = sorted(
        (m for v in variants.values() for m in v["metrics"]),
        key=lambda m: (m["suite"], m["split"], m["stratum"], m["variant"], m["metric"]),
    )
    timing = _timing(loaded)
    entries: list[dict[str, str | None]] = [
        {"case_id": c, "key": k, "procedure": str(r["adjudication"]["procedure"]), "track": None}
        for (c, k), r in gold.references.items()
        if r.get("adjudication")
    ]
    for (c, k, t), r in gold.track_references.items():
        entries.append({"case_id": c, "key": k, "procedure": str(r["adjudication"]["procedure"]), "track": t})
    applied = sorted(entries, key=lambda e: (str(e["case_id"]), str(e["key"]), str(e["track"] or "")))
    return {
        "adjudications": {
            "applied": applied,
            "counts": dict(sorted(gold.adjudications.items())),
            "issue_counts": dict(sorted(gold.issue_adjudications.items())),
        },
        "metrics": metrics,
        "runs": [str(r.root.name) for r in loaded],
        "variants": variants,
        "volatile": {"timing": timing},
    }


def headline_row(metrics: Sequence[Mapping[str, Any]], **match: str) -> Mapping[str, Any] | None:
    """The unique metric row matching every ``match`` field (or ``None``)."""
    found = [m for m in metrics if all(m.get(k) == v for k, v in match.items())]
    return found[0] if len(found) == 1 else None


def far_row(
    metrics: Sequence[Mapping[str, Any]], split: str, variant: str = "default"
) -> Mapping[str, Any] | None:
    return headline_row(metrics, suite=REF_SUITE, split=split, stratum="all", variant=variant, metric="far")


def ratio(n: int, d: int, suite: str = REF_SUITE, split: str = "test") -> MetricRow:
    """Shorthand used by the report for derived proportions."""
    return ratio_row(suite, split, "all", "default", "derived", n, d)
