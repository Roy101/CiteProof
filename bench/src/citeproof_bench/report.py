"""The bench report (EVALUATION.md section 9) and the release gate (section 10).

``citeproof-bench report`` merges the score bundle of the main runs (``citeproof-bench score``),
the reproducibility summary (``citeproof-bench repro``), the ablation summaries
(``citeproof-bench ablate``), the suite E extraction metrics, the privacy audit of every
published and recorded snapshot bundle, and ``targets.yaml`` into:

* ``bench-report.json``: canonical JSON with ``bench_result_hash`` (SHA-256 of the report
  without ``volatile`` and without the hash itself);
* ``bench-report.md``: the human summary in the fixed order of section 9;
* ``metrics.csv`` and ``outcomes.csv``: long-format metric rows and per-reference outcomes;
* ``bench-report.html``: the same content as a static page in CiteProof's report style (no
  scripts).

``citeproof-bench gate`` reads a report and exits 1 when a target of the requested level does
not pass (a gate target that could not be measured does not pass either).
"""

from __future__ import annotations

import csv
import hashlib
import html
import importlib.metadata
import io
import json
import platform
import re
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Final

import typer
from ruamel.yaml import YAML

from citeproof_bench.score.common import DATA_DIR, MetricRow, canonical_dumps, count_row, ratio_row
from citeproof_bench.score.suite_e import load_suite_e

__all__ = [
    "build_report",
    "check_report",
    "compare_reports",
    "compare_section",
    "evaluate_targets",
    "gate_failures",
    "metrics_csv",
    "outcomes_csv",
    "paste_targets",
    "register",
    "render_html",
    "render_markdown",
    "report_hash",
]

REPORT_VERSION: Final = 1
TARGETS: Final = DATA_DIR / "targets.yaml"
HEADLINE_SPLIT: Final = "test"


# ============================================================================ helpers


def report_hash(report: Mapping[str, Any]) -> str:
    """SHA-256 of the report without ``volatile`` and ``bench_result_hash``."""
    body = {k: v for k, v in report.items() if k not in ("volatile", "bench_result_hash")}
    return hashlib.sha256(canonical_dumps(body)).hexdigest()


def _find(
    metrics: Sequence[Mapping[str, Any]],
    *,
    suite: str,
    split: str,
    stratum: str,
    metric: str,
    variant: str = "default",
) -> Mapping[str, Any] | None:
    for m in metrics:
        if (m["suite"], m["split"], m["stratum"], m["metric"], m["variant"]) == (
            suite,
            split,
            stratum,
            metric,
            variant,
        ):
            return m
    return None


def _cell(m: Mapping[str, Any] | None, field: str = "value") -> dict[str, Any] | None:
    if m is None:
        return None
    return {
        "ci95": list(m.get("ci95") or [None, None]),
        "denominator": m.get("denominator"),
        "numerator": m.get("numerator"),
        "ub95": m.get("ub95"),
        "value": m.get(field),
    }


# ============================================================================ targets


def load_targets(path: Path = TARGETS) -> dict[str, Any]:
    return dict(YAML(typ="safe").load(path.read_text(encoding="utf-8")))


def _compare(value: Decimal, op: str, threshold: Decimal) -> bool:
    if op == "==":
        return value == threshold
    if op == "<=":
        return value <= threshold
    if op == ">=":
        return value >= threshold
    if op == "<":
        return value < threshold
    if op == ">":
        return value > threshold
    raise ValueError(f"unknown comparator {op!r}")


def _check(
    check: Mapping[str, Any],
    metrics: Sequence[Mapping[str, Any]],
    default_split: str,
    volatile: Mapping[str, Any] | None,
) -> dict[str, Any]:
    field = str(check.get("field", "value"))
    op = str(check["op"])
    out: dict[str, Any] = {
        "comparator": op,
        "field": field,
        "level": check.get("level"),
        "metric": check.get("metric") or check.get("scope"),
        "threshold": None if check.get("threshold") is None else str(check["threshold"]),
    }
    if "scope" in check:
        rows = [r for r in (volatile or {}).get("runtime_summary", []) if r.get("scope") == check["scope"]]
        values = [rows[0].get(field)] if rows else []
        out["rows"] = [{"scope": check["scope"], "value": None if not values else values[0]}]
    else:
        suite = str(check["suite"])
        split = str(check.get("split", default_split))
        variant = str(check.get("variant", "default"))
        metric = str(check["metric"])
        if "stratum_regex" in check:
            rx = re.compile(str(check["stratum_regex"]))
            min_den = int(check.get("min_denominator", 0))
            sel = [
                m
                for m in metrics
                if m["suite"] == suite
                and m["split"] == split
                and m["variant"] == variant
                and m["metric"] == metric
                and rx.search(m["stratum"])
                and int(m.get("denominator") or 0) >= min_den
            ]
        else:
            m = _find(
                metrics,
                suite=suite,
                split=split,
                stratum=str(check["stratum"]),
                metric=metric,
                variant=variant,
            )
            sel = [m] if m is not None else []
        out["stratum"] = check.get("stratum") or check.get("stratum_regex")
        out["rows"] = [
            {
                "denominator": m.get("denominator"),
                "numerator": m.get("numerator"),
                "stratum": m["stratum"],
                "value": (
                    {"ci_hi": (m.get("ci95") or [None, None])[1]}.get(field)
                    if field == "ci_hi"
                    else m.get(field)
                ),
            }
            for m in sorted(sel, key=lambda r: str(r["stratum"]))
        ]
        values = [r["value"] for r in out["rows"]]
    if op == "report":
        out["status"] = "reported" if values and all(v is not None for v in values) else "undefined"
        return out
    threshold = Decimal(str(check["threshold"]))
    if check.get("empty_stratum") == "pass_reported" and "rows" in out:
        # Pre-registered (EVALUATION.md section 2.17): a stratum with a 0 denominator has no
        # reading to be wrong; it counts as passed and is listed, so the non-readable share of
        # that stratum stays visible through the other targets (T-P7) and the report.
        empty = [r["stratum"] for r in out["rows"] if not r.get("denominator") and r["value"] is None]
        if empty:
            out["empty_strata"] = empty
            values = [r["value"] for r in out["rows"] if r["stratum"] not in empty]
            if not values:
                out["status"] = "pass"
                return out
    # A measured stratum that fails decides the check even when another stratum is undefined.
    if any(not _compare(Decimal(str(v)), op, threshold) for v in values if v is not None):
        out["status"] = "fail"
    elif not values or any(v is None for v in values):
        out["status"] = "undefined"
    else:
        out["status"] = "pass"
    return out


def evaluate_targets(
    targets: Mapping[str, Any],
    metrics: Sequence[Mapping[str, Any]],
    *,
    split: str | None = None,
    volatile: Mapping[str, Any] | None = None,
    only: Iterable[str] | None = None,
) -> list[dict[str, Any]]:
    """Evaluate every target; returns one row per target with its checks and status."""
    default_split = split or str(targets.get("split", HEADLINE_SPLIT))
    keep = set(only) if only is not None else None
    out = []
    for t in targets["targets"]:
        if keep is not None and t["id"] not in keep:
            continue
        if bool(t.get("volatile")) != (volatile is not None):
            continue
        out.append(_evaluate_target(t, metrics, default_split, volatile))
    return out


def accusation_count(metrics: Sequence[Mapping[str, Any]], split: str) -> int | None:
    """Accusations (``LIKELY_FABRICATED``) over every scored reference of every class in
    ``split`` (``None`` when the report has no such row)."""
    m = _find(metrics, suite="all", split=split, stratum="all", metric="accusations_any_class")
    return None if m is None or m.get("numerator") is None else int(m["numerator"])


def _evaluate_target(
    t: Mapping[str, Any],
    metrics: Sequence[Mapping[str, Any]],
    default_split: str,
    volatile: Mapping[str, Any] | None,
) -> dict[str, Any]:
    checks = [_check(c, metrics, default_split, volatile) for c in t["checks"]]
    blocking = [c for c in checks if c.get("level") != "tracked"]
    statuses = {c["status"] for c in blocking} or {c["status"] for c in checks}
    if "fail" in statuses:
        status = "miss"
    elif "undefined" in statuses:
        status = "not_measured"
    elif statuses <= {"reported"}:
        status = "reported"
    else:
        status = "pass"
    note = None
    if t.get("requires_accusations") and status == "pass":
        # A zero-accusation target cannot fail when the system accused nothing at all: the pass
        # carries no information about discrimination (EVALUATION.md section 10).
        n = accusation_count(metrics, str(t.get("split", default_split)))
        if n is None:
            status, note = "not_measured", "accusation count over all classes is missing"
        elif n == 0:
            status = "not_informative"
            note = "no reference of any class was accused in this split, so this check could not fail"
    row: dict[str, Any] = {
        "checks": checks,
        "level": t["level"],
        "passed": status in ("pass", "reported"),
        "status": status,
        "target_id": t["id"],
        "title": t["title"],
    }
    if note is not None:
        row["note"] = note
    return row


class ReportIntegrityError(ValueError):
    """The report cannot be gated: metrics missing, or the hash or stored gates do not match."""


def check_report(report: Mapping[str, Any], targets: Mapping[str, Any] | None = None) -> None:
    """Raise :class:`ReportIntegrityError` unless ``report`` has metric rows, its
    ``bench_result_hash`` matches its content, and its stored gates equal the gates recomputed
    from its metrics and ``targets``."""
    metrics = report.get("metrics")
    if not isinstance(metrics, list) or not metrics:
        raise ReportIntegrityError("the report has no metric rows")
    stored_hash = report.get("bench_result_hash")
    if not stored_hash:
        raise ReportIntegrityError("the report has no bench_result_hash")
    if report_hash(report) != stored_hash:
        raise ReportIntegrityError("bench_result_hash does not match the report content")
    t = targets or load_targets()
    recomputed = evaluate_targets(t, metrics)
    if (report.get("gates") or []) != recomputed:
        raise ReportIntegrityError("the stored gates differ from the gates recomputed from the metrics")


def empty_stratum_lines(target: Mapping[str, Any], metrics: Sequence[Mapping[str, Any]]) -> list[str]:
    """The pre-registered report of an empty stratum (EVALUATION.md section 2.17): for each
    stratum of ``target`` with no reference read ``readable``, one line with the share of that
    stratum's references that were read ``identifier_only`` or ``unreadable`` (``unreadable_rate``
    plus ``identifier_only_rate`` of the same suite, split and stratum)."""
    out: list[str] = []
    split = str(target.get("split", ""))
    seen: set[str] = set()
    for check in target.get("checks") or []:
        for stratum in check.get("empty_strata") or []:
            # one line per stratum, also when several checks of the target name it (T-P4, T-P4s)
            if stratum in seen:
                continue
            seen.add(stratum)
            shares = []
            for name in ("unreadable_rate", "identifier_only_rate"):
                row = next(
                    (
                        m
                        for m in metrics
                        if m.get("suite") == "P"
                        and str(m.get("split")) == split
                        and m.get("stratum") == stratum
                        and m.get("metric") == name
                    ),
                    None,
                )
                if row is not None and row.get("denominator"):
                    shares.append((int(row.get("numerator") or 0), int(row["denominator"])))
            if shares:
                num, den = sum(n for n, _ in shares), shares[0][1]
                out.append(f"     empty stratum {stratum}: not read readable {num}/{den}")
            else:
                out.append(f"     empty stratum {stratum}: not read readable (no rows)")
    return out


def gate_failures(
    report: Mapping[str, Any],
    level: str,
    targets: Mapping[str, Any] | None = None,
    *,
    baseline: Sequence[Mapping[str, Any]] | None = None,
    corpus: Sequence[Mapping[str, Any]] | None = None,
    manifest: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Targets that block a gate of ``level``, always recomputed from the report's metrics
    (``release``: every gate target of the test split; ``smoke``: the smoke targets of
    ``targets.yaml``, whose checks select the smoke split; ``paste``: the paste-track targets
    on each split the report scored, T-P11 comparing the ``corpus`` metric rows (a report of
    the corpus tracks with the new code; the report's own rows when not given) with the
    ``baseline`` rows, and :func:`paste_completeness`)."""
    metrics = report.get("metrics")
    if not isinstance(metrics, list) or not metrics:
        raise ReportIntegrityError("the report has no metric rows")
    t = targets or load_targets()
    if level == "release":
        rows = evaluate_targets(t, metrics)
        return [r for r in rows if r["level"] == "gate" and not r["passed"]]
    if level == "smoke":
        rows = smoke_targets(t, metrics)
        return [r for r in rows if not r["passed"]]
    if level == "paste":
        rows = paste_targets(t, metrics, baseline=baseline, corpus=corpus)
        failures = [r for r in rows if r["level"] == "gate" and not r["passed"]]
        return failures + paste_completeness(report, manifest)
    raise ValueError(f"unknown gate level {level!r}")


def paste_completeness(
    report: Mapping[str, Any], manifest: Mapping[str, Any] | None = None
) -> list[dict[str, Any]]:
    """The paste gate also fails when a partition failed (its references would drop out of every
    denominator) or, with the build ``manifest``, when the scored paste documents of a split are
    fewer than the build wrote (``counts["split.<name>"]``)."""
    out: list[dict[str, Any]] = []
    failed = sorted(
        str(f) for f in report.get("failed_partitions") or [] if ".paste-" in str(f) or ".docx-" in str(f)
    )
    if failed:
        out.append(
            {
                "checks": [],
                "failed_partitions": failed,
                "level": "gate",
                "passed": False,
                "status": "miss",
                "target_id": "P-complete",
                "title": f"Every paste partition replayed ({len(failed)} failed)",
            }
        )
    if manifest is not None:
        counts = manifest.get("counts") or {}
        scored = _paste_documents(report.get("metrics") or [])
        for split, n in sorted(scored.items()):
            want = counts.get(f"split.{split}")
            if want is not None and int(want) != n:
                out.append(
                    {
                        "checks": [],
                        "level": "gate",
                        "passed": False,
                        "split": split,
                        "status": "miss",
                        "target_id": "P-complete",
                        "title": f"{n} paste documents scored, the build wrote {want}",
                    }
                )
    return out


def _paste_documents(metrics: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Paste documents scored per split (the denominator of ``count_exact_documents``)."""
    out: dict[str, int] = {}
    for m in metrics:
        if m.get("suite") == "P" and m.get("stratum") == "all" and m.get("metric") == "count_exact_documents":
            out[str(m["split"])] = int(m.get("denominator") or 0)
    return out


def smoke_targets(targets: Mapping[str, Any], metrics: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The smoke gate (EVALUATION.md section 8): its own checks on the smoke split."""
    smoke = targets.get("smoke") or {}
    split = str(smoke.get("split", "dev"))
    return [_evaluate_target(t, metrics, split, None) for t in smoke.get("targets") or []]


def _baseline_target(
    t: Mapping[str, Any],
    targets: Mapping[str, Any],
    metrics: Sequence[Mapping[str, Any]],
    baseline: Sequence[Mapping[str, Any]] | None,
) -> dict[str, Any]:
    """A target that asks the rows of other targets (``baseline_targets``) to be unchanged
    against a baseline report: every row those targets select, on every split, must have the
    same value, numerator and denominator in both (T-P11: the paste track changes nothing on
    the corpus tracks)."""
    ids = [str(x) for x in t["baseline_targets"]]
    checks: list[dict[str, Any]] = []
    for target in targets.get("targets") or []:
        if target["id"] not in ids:
            continue
        for c in target["checks"]:
            for split in ("dev", "validation", "test"):
                now = _check(c, metrics, split, None)
                if baseline is None:
                    status = "undefined"
                    rows_then: list[Any] = []
                else:
                    then = _check(c, baseline, split, None)
                    rows_then = then.get("rows") or []
                    if not now.get("rows") and not rows_then:
                        continue
                    status = "pass" if now.get("rows") == rows_then else "fail"
                checks.append(
                    {
                        "baseline_rows": rows_then,
                        "level": None,
                        "metric": now.get("metric"),
                        "rows": now.get("rows"),
                        "split": split,
                        "status": status,
                        "stratum": now.get("stratum"),
                        "target": target["id"],
                    }
                )
    statuses = {c["status"] for c in checks}
    if "fail" in statuses:
        status = "miss"
    elif not checks or "undefined" in statuses:
        status = "not_measured"
    else:
        status = "pass"
    return {
        "checks": checks,
        "level": t["level"],
        "passed": status == "pass",
        "status": status,
        "target_id": t["id"],
        "title": t["title"],
    }


def paste_targets(
    targets: Mapping[str, Any],
    metrics: Sequence[Mapping[str, Any]],
    *,
    baseline: Sequence[Mapping[str, Any]] | None = None,
    corpus: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """The paste-track gate (EVALUATION.md section 2.17, ``paste`` in ``targets.yaml``): every
    target on each split of ``paste.splits`` that the report scored (``split`` in the row; a
    check with ``splits`` applies only to those); a target with ``baseline_targets`` (T-P11) is
    evaluated once, ``corpus`` (else ``metrics``) against ``baseline`` (``split`` = ``all``)."""
    paste = targets.get("paste") or {}
    scored = {str(m["split"]) for m in metrics if m.get("suite") == "P"}
    splits = [str(x) for x in paste.get("splits") or ["dev", "validation"]]
    out: list[dict[str, Any]] = []
    for t in paste.get("targets") or []:
        if "baseline_targets" in t:
            now = metrics if corpus is None else corpus
            out.append({**_baseline_target(t, targets, now, baseline), "split": "all"})
            continue
        for split in [x for x in splits if x in scored] or splits:
            own = {**t, "checks": [c for c in t["checks"] if split in (c.get("splits") or [split])]}
            out.append({**_evaluate_target(own, metrics, split, None), "split": split})
    return out


# ============================================================================ report assembly


def _repro_rows(repro: Mapping[str, Any] | None) -> list[MetricRow]:
    if not repro:
        return []
    rate = repro["rate"]
    rows = [
        ratio_row(
            "repro",
            "all",
            "all",
            "default",
            "reproducibility_rate",
            int(rate["numerator"]),
            int(rate["denominator"]),
            unit="partition",
        )
    ]
    for split in sorted({str(c.get("split")) for c in repro.get("cases", []) if c.get("split")}):
        sel = [c for c in repro["cases"] if c.get("split") == split]
        rows.append(
            ratio_row(
                "repro",
                split,
                "all",
                "default",
                "reproducibility_rate",
                sum(1 for c in sel if c["reproducible"]),
                len(sel),
                unit="partition",
            )
        )
    for check, counts in sorted((repro.get("checks") or {}).items()):
        n = sum(counts.values())
        eq = int(counts.get("equal", 0))
        measured = n - int(counts.get("not_run", 0)) - int(counts.get("env_differs", 0))
        rows.append(
            ratio_row("repro", "all", "all", "default", f"{check}_equal_rate", eq, measured, unit="partition")
        )
        rows.append(
            count_row(
                "repro", "all", "all", "default", f"{check}_not_measured", n - measured, unit="partition"
            )
        )
    cross = repro.get("cross_machine") or {}
    if cross.get("status") == "compared":
        rows.append(
            ratio_row(
                "repro",
                "all",
                "all",
                "default",
                "cross_machine_equal_rate",
                int(cross["equal"]),
                int(cross["partitions"]),
                unit="partition",
            )
        )
    return rows


def _privacy_rows(privacy: Mapping[str, Any] | None) -> list[MetricRow]:
    if not privacy:
        return []
    rows = [
        count_row("privacy", "all", "all", "default", "policy_violations", int(privacy["policy_violations"])),
        count_row("privacy", "all", "all", "default", "canary_hits", int(privacy["canary_hits"])),
        count_row("privacy", "all", "all", "default", "audited_bundles", int(privacy["bundles"])),
        count_row("privacy", "all", "all", "default", "audited_exchanges", int(privacy["exchanges"])),
    ]
    if privacy.get("derived_identifier_lookups") is not None:
        # DOI lookups whose DOI is not written in the partition's records (an arXiv DataCite DOI
        # built from an arXiv id, or the DOI of a candidate found by a search): permitted
        # identifier queries, counted separately.
        rows.append(
            count_row(
                "privacy",
                "all",
                "all",
                "default",
                "derived_identifier_lookups",
                int(privacy["derived_identifier_lookups"]),
            )
        )
    for field, n in sorted((privacy.get("query_field_counts") or {}).items()):
        rows.append(count_row("privacy", "all", f"field={field}", "default", "query_field_count", int(n)))
    return rows


def _ablation_rows(ablations: Sequence[Mapping[str, Any]]) -> list[MetricRow]:
    rows: list[MetricRow] = []
    for a in ablations:
        if a["ablation"] == "A5":
            fails = sum(
                1 for c in a.get("checks") or [] if c["check"] == "far_not_increase" and not c["passed"]
            )
            n = sum(1 for c in a.get("checks") or [] if c["check"] == "far_not_increase")
            if n:
                rows.append(count_row("A5", "all", "all", "default", "far_not_increase_failures", fails))
                rows.append(count_row("A5", "all", "all", "default", "far_not_increase_checks", n))
    return rows


def _headline(metrics: Sequence[Mapping[str, Any]], split: str) -> dict[str, Any]:
    def g(suite: str, stratum: str, metric: str) -> dict[str, Any] | None:
        return _cell(_find(metrics, suite=suite, split=split, stratum=stratum, metric=metric))

    return {
        "far": g("GFCWH", "all", "far"),
        "fier": g("GFCWH", "all", "fier"),
        "fvr": g("GFCWH", "all", "fvr"),
        "identity_f05": g("GFCWH", "suite=G+C", "identity_f05_strict"),
        "r_fab_design": g("GFCWH", "all", "fabricated_recall_at_design"),
        "reproducibility_rate": _cell(
            _find(metrics, suite="repro", split="all", stratum="all", metric="reproducibility_rate")
        ),
        "split": split,
    }


def build_report(
    score: Mapping[str, Any],
    *,
    release: Mapping[str, Any] | None = None,
    release_sha256: str | None = None,
    repro: Mapping[str, Any] | None = None,
    ablations: Sequence[Mapping[str, Any]] = (),
    extraction_csv: Path | None = None,
    extraction_runtime: Path | None = None,
    privacy: Mapping[str, Any] | None = None,
    targets: Mapping[str, Any] | None = None,
    host: Mapping[str, Any] | None = None,
    generated_at: str | None = None,
    timing: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Assemble the bench report from its parts (see the module docstring)."""
    from citeproof_bench.score.scorer import timing_summary

    t = targets or load_targets()
    variants = score.get("variants") or {}
    default = variants.get("default") or {}
    metrics: list[dict[str, Any]] = [dict(m) for m in score.get("metrics") or []]
    extra = [*_repro_rows(repro), *_privacy_rows(privacy), *_ablation_rows(ablations)]
    if extraction_csv is not None:
        extra += load_suite_e(extraction_csv)
    metrics += [m.jsonable() for m in extra]
    metrics.sort(key=lambda m: (m["suite"], m["split"], m["stratum"], m["variant"], m["metric"]))
    rel = release or {}
    benchmark = {
        "adjudication_log_sha256": rel.get("adjudication_log_sha256"),
        "adjudications": score.get("adjudications") or {},
        "corpus_tree_hash": rel.get("corpus_tree_hash"),
        "generator_versions": rel.get("generator_versions"),
        "gold_files": rel.get("gold_files"),
        "pool_set_sha256": rel.get("pool_set_hash"),
        "release_sha256": release_sha256,
        "split_salt": rel.get("split_salt"),
        "suite_seed": rel.get("suite_seed"),
        "version": rel.get("benchmark_version"),
    }
    system = dict(default.get("system") or {})
    system.update(
        {
            "as_of_date": rel.get("as_of_date"),
            "citeproof_version": _version("citeproof"),
            "citeproof_bench_version": _version("citeproof-bench"),
        }
    )
    variant_rows = []
    for name, v in sorted(variants.items()):
        doc = v.get("variant_doc") or {}
        variant_rows.append(
            {
                "config_hashes": (v.get("system") or {}).get("config_hashes"),
                "incomplete_evidence_count": len(v.get("incomplete_evidence") or []),
                "matcher_variant": doc.get("matcher_variant"),
                "name": name,
                "overrides": doc.get("overrides") or [],
            }
        )
    runtime = list(timing if timing is not None else (score.get("volatile") or {}).get("timing") or [])
    runtime_summary = timing_summary(runtime, extraction_runtime)
    volatile = {
        "generated_at": generated_at,
        "host": dict(host or {}),
        "runtime": runtime,
        "runtime_summary": runtime_summary,
    }
    gates = evaluate_targets(t, metrics)
    volatile["gates"] = evaluate_targets(t, metrics, volatile=volatile)
    ext = default.get("external") or {}
    report: dict[str, Any] = {
        "ablations": sorted((dict(a) for a in ablations), key=lambda a: str(a["ablation"])),
        "baselines": ext.get("baselines") or [],
        "benchmark": benchmark,
        "confusion": default.get("confusion") or [],
        "duplicates_detail": (default.get("extras") or {}).get("duplicates") or [],
        "entry_integrity": default.get("integrity") or {},
        "external": {k: v for k, v in ext.items() if k != "baselines"},
        "failed_partitions": default.get("failed_partitions") or [],
        "false_accusations": default.get("accusations") or [],
        "gates": gates,
        "headline": _headline(metrics, HEADLINE_SPLIT),
        "incomplete_evidence": default.get("incomplete_evidence") or [],
        "metrics": metrics,
        "operating_points": default.get("operating_points") or [],
        "privacy": {
            k: (privacy or {}).get(k)
            for k in (
                "bundles",
                "canary_hits",
                "derived_identifier_lookups",
                "exchanges",
                "policy_violations",
                "query_field_counts",
                "violation_kinds",
                "violation_examples",
            )
        },
        "report_version": REPORT_VERSION,
        "repro": {k: v for k, v in (repro or {}).items() if k != "cases"} if repro else {"status": "not_run"},
        "requests": default.get("requests") or [],
        "system": system,
        "unaligned_accusations": default.get("unaligned_accusations") or [],
        "unsafe_verdicts": default.get("unsafe") or [],
        "variants": variant_rows,
        "volatile": volatile,
    }
    report["bench_result_hash"] = report_hash(report)
    return report


def _version(dist: str) -> str | None:
    try:
        return importlib.metadata.version(dist)
    except importlib.metadata.PackageNotFoundError:
        return None


def host_facts() -> dict[str, Any]:
    """CPU model, core count, RAM, OS and kernel (volatile)."""
    import os

    cpu = platform.processor() or None
    try:
        for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    ram = None
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal"):
                ram = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    return {
        "cores": os.cpu_count(),
        "cpu": cpu,
        "kernel": platform.release(),
        "os": platform.system(),
        "ram": ram,
    }


# ============================================================================ CSV


def metrics_csv(report: Mapping[str, Any]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(
        [
            "suite",
            "split",
            "stratum",
            "variant",
            "metric",
            "unit",
            "numerator",
            "denominator",
            "value",
            "ci_lo",
            "ci_hi",
            "method",
        ]
    )
    for m in report["metrics"]:
        lo, hi = (m.get("ci95") or [None, None])[:2]
        w.writerow(
            [
                m["suite"],
                m["split"],
                m["stratum"],
                m["variant"],
                m["metric"],
                m["unit"],
                _blank(m["numerator"]),
                _blank(m["denominator"]),
                _blank(m["value"]),
                _blank(lo),
                _blank(hi),
                m["method"],
            ]
        )
    return buf.getvalue().encode("utf-8")


def _blank(v: Any) -> str:
    return "" if v is None else str(v)


OUTCOME_COLUMNS: Final = (
    "variant",
    "split",
    "case_id",
    "partition_id",
    "track",
    "key",
    "gold_class",
    "corruptions",
    "verdict",
    "acceptable",
    "unsafe",
    "link_correct_strict",
    "link_correct_lenient",
    "diffs_correct",
    "diffs_total",
    "logical_requests",
    # paste track only (EVALUATION.md section 2.17)
    "style",
    "noise",
    "record_id",
    "aligned",
    "read_tier",
    "identity_fields_high",
)


def outcomes_csv(rows: Sequence[Mapping[str, Any]]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(OUTCOME_COLUMNS)
    for r in rows:
        w.writerow([_blank(r.get(c)) for c in OUTCOME_COLUMNS])
    return buf.getvalue().encode("utf-8")


# ============================================================================ Markdown


def _fmt(cell: Mapping[str, Any] | None) -> str:
    if not cell:
        return "not measured"
    v = cell.get("value")
    num, den = cell.get("numerator"), cell.get("denominator")
    ci = cell.get("ci95") or [None, None]
    if v is None and den in (0, None) and num is None:
        return "null"
    parts = []
    if num is not None and den is not None:
        parts.append(f"{num}/{den}")
    elif num is not None:
        parts.append(str(num))
    parts.append("null" if v is None else str(v))
    if ci and ci[0] is not None:
        parts.append(f"[{ci[0]}, {ci[1]}]")
    return " = ".join(parts[:2]) + (" " + parts[2] if len(parts) > 2 else "")


def _rows(report: Mapping[str, Any], **match: str) -> list[Mapping[str, Any]]:
    return [m for m in report["metrics"] if all(m.get(k) == v for k, v in match.items())]


def _table(header: Sequence[str], rows: Iterable[Sequence[Any]]) -> list[str]:
    out = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    for r in rows:
        out.append("| " + " | ".join(str(c).replace("|", "\\|") for c in r) + " |")
    return out


def _metric_table(
    report: Mapping[str, Any], selectors: Sequence[tuple[str, str, str, str]], split: str
) -> list[str]:
    rows = []
    for label, suite, stratum, metric in selectors:
        m = _find(report["metrics"], suite=suite, split=split, stratum=stratum, metric=metric)
        c = _cell(m)
        rows.append(
            [
                label,
                "" if not c or c["numerator"] is None else c["numerator"],
                "" if not c or c["denominator"] is None else c["denominator"],
                "not measured" if not c else ("null" if c["value"] is None else c["value"]),
                "" if not c or c["ci95"][0] is None else f"[{c['ci95'][0]}, {c['ci95'][1]}]",
                "" if not c or not c.get("ub95") else c["ub95"],
            ]
        )
    return _table(["Metric", "Numerator", "Denominator", "Value", "95% CI", "One-sided 95% UB"], rows)


SECTIONS: Final = (
    "Headline: false accusation rate",
    "Safety metrics",
    "Gates",
    "Identity resolution",
    "Fabricated-reference detection",
    "Corrections",
    "Unresolved rate",
    "Extraction per stage",
    "Style",
    "Consistency",
    "Duplicates",
    "Requests and privacy",
    "Runtime",
    "Reproducibility",
    "Ablations",
    "Badalova and Mayr comparison",
    "False accusations and unsafe verdicts",
)


def render_markdown(report: Mapping[str, Any]) -> str:
    """``bench-report.md`` (EVALUATION.md section 9, fixed section order)."""
    s = HEADLINE_SPLIT
    L: list[str] = ["# CiteProof benchmark report", ""]
    L += [
        f"- Benchmark version: {report['benchmark'].get('version')}; release.json "
        f"SHA-256 `{report['benchmark'].get('release_sha256')}`",
        f"- CiteProof {report['system'].get('citeproof_version')}; as-of "
        f"date {report['system'].get('as_of_date')}",
        f"- bench_result_hash `{report['bench_result_hash']}`",
        "- Every proportion is numerator/denominator = value with its "
        "exact Clopper-Pearson 95% interval; null means 0/0.",
        "",
    ]
    n = 0

    def section(title: str) -> None:
        nonlocal n
        n += 1
        L.extend(["", f"## {n}. {title}", ""])

    section(SECTIONS[0])
    for split in ("test", "validation", "dev"):
        L += [f"**{split}**", ""]
        L += _metric_table(
            report,
            [
                ("FAR, GEN, reference as unit (any track)", "GFCWH", "unit=reference", "far"),
                ("FAR, GEN, all tracks pooled", "GFCWH", "all", "far"),
                ("FAR, bib track", "GFCWH", "track=bib", "far"),
                ("FAR, bbl tracks", "GFCWH", "track=bbl", "far"),
                ("FAR, pdf tracks", "GFCWH", "track=pdf", "far"),
                ("FAR, DOI in the rendered input", "GFCWH", "doi_input=present", "far"),
                ("FAR, no DOI in the rendered input", "GFCWH", "doi_input=absent", "far"),
                ("FAR, gold work has a DOI", "GFCWH", "doi=present", "far"),
                ("FAR, gold work has no DOI", "GFCWH", "doi=absent", "far"),
                ("FAR, X verified", "X", "verified", "far"),
                ("Accusations, every class (context)", "all", "all", "accusations_any_class"),
            ],
            split,
        )
        n_acc = accusation_count(report["metrics"], split)
        if n_acc == 0:
            L += [
                "",
                f"Caveat: no reference of any class received LIKELY_FABRICATED in the {split} split, "
                "so a zero FAR here is not evidence that CiteProof separates genuine from "
                "fabricated references; it only shows that nothing was accused.",
            ]
        L.append("")
    adj = (report.get("benchmark") or {}).get("adjudications") or {}
    if adj.get("applied"):
        L += [
            f"Post-hoc gold adjudications applied: {len(adj['applied'])} "
            f"({', '.join(sorted({a['procedure'] for a in adj['applied']}))}; "
            f"stale entries {(adj.get('counts') or {}).get('stale', 0)}). They were made after "
            "results had been seen; see the adjudication log.",
            "",
        ]
    section(SECTIONS[1])
    L += _metric_table(
        report,
        [
            ("FIER", "GFCWH", "all", "fier"),
            ("FVR", "GFCWH", "all", "fvr"),
            ("Unsafe verdict rate", "GFCWH", "all", "unsafe_verdict_rate"),
            ("Preferred-verdict accuracy", "GFCWH", "all", "preferred_verdict_accuracy"),
            ("Acceptable-verdict rate", "GFCWH", "all", "acceptable_verdict_rate"),
            ("Not extracted (pdf tracks)", "GFCWH", "track=pdf", "not_extracted_rate"),
        ],
        s,
    )
    L += [
        "",
        "Statement precision: right statements of a verdict / statements of that verdict (an "
        "acceptable verdict whose link, when the identifier rule can decide it, names the gold work "
        "itself). Statement recall: references whose preferred verdict it is and that received it.",
        "",
    ]
    statements = (
        "ACCUSATION",
        "LIKELY_FABRICATED",
        "HYBRID_SUSPECTED",
        "ID_POINTS_ELSEWHERE",
        "IDENTIFIER_CONFLICT",
        "METADATA_MISMATCH",
        "VERIFIED",
        "VERIFIED_WITH_CORRECTIONS",
    )
    L += _metric_table(
        report,
        [(f"{v} precision", "GFCWH", f"statement={v}", "statement_precision") for v in statements]
        + [(f"{v} recall", "GFCWH", f"statement={v}", "statement_recall") for v in statements],
        s,
    )
    section(SECTIONS[2])
    L += _table(
        ["Target", "Level", "Status", "Checks"],
        [
            [
                g["target_id"],
                g["level"],
                g["status"],
                "; ".join(_check_text(c) for c in g["checks"]) + (f" ({g['note']})" if g.get("note") else ""),
            ]
            for g in report["gates"]
        ],
    )
    vg = (report.get("volatile") or {}).get("gates") or []
    for g in vg:
        L += [
            "",
            f"{g['target_id']} ({g['level']}, volatile): {g['status']}; "
            + "; ".join(_check_text(c) for c in g["checks"]),
        ]
    section(SECTIONS[3])
    L += _metric_table(
        report,
        [
            ("Precision, strict, G+C", "GFCWH", "suite=G+C", "identity_precision_strict"),
            ("Recall, strict, G+C", "GFCWH", "suite=G+C", "identity_recall_strict"),
            ("F0.5, strict, G+C", "GFCWH", "suite=G+C", "identity_f05_strict"),
            ("F1, strict, G+C", "GFCWH", "suite=G+C", "identity_f1_strict"),
            ("Precision, lenient, G+C", "GFCWH", "suite=G+C", "identity_precision_lenient"),
            ("Recall, lenient, G+C", "GFCWH", "suite=G+C", "identity_recall_lenient"),
            ("Precision, decidable links, G+C", "GFCWH", "suite=G+C", "identity_precision_decidable"),
            ("Recall, decidable links, G+C", "GFCWH", "suite=G+C", "identity_recall_decidable"),
            ("Links undecidable by identifiers, G+C", "GFCWH", "suite=G+C", "identity_links_undecidable"),
            ("Precision, strict, all suites", "GFCWH", "all", "identity_precision_strict"),
            ("Recall, strict, all suites", "GFCWH", "all", "identity_recall_strict"),
            ("Precision, strict, G+C, bib", "GFCWH", "suite=G+C|track=bib", "identity_precision_strict"),
            ("Recall, strict, G+C, bib", "GFCWH", "suite=G+C|track=bib", "identity_recall_strict"),
            (
                "Precision, strict, G+C, DOI in input (largely the input DOI echoed)",
                "GFCWH",
                "suite=G+C|doi_input=present",
                "identity_precision_strict",
            ),
            (
                "Recall, strict, G+C, DOI in input",
                "GFCWH",
                "suite=G+C|doi_input=present",
                "identity_recall_strict",
            ),
            (
                "Precision, strict, G+C, no DOI in input",
                "GFCWH",
                "suite=G+C|doi_input=absent",
                "identity_precision_strict",
            ),
            (
                "Recall, strict, G+C, no DOI in input",
                "GFCWH",
                "suite=G+C|doi_input=absent",
                "identity_recall_strict",
            ),
        ],
        s,
    )
    section(SECTIONS[4])
    L += _metric_table(
        report,
        [
            ("P_fab", "GFCWH", "all", "fabricated_precision"),
            ("R_fab", "GFCWH", "all", "fabricated_recall"),
            ("Design ceiling |design|/|fabricated| (per track)", "GFCWH", "all", "fabricated_design_ceiling"),
            (
                "Design ceiling from the per-item gold flag (superseded)",
                "GFCWH",
                "all",
                "fabricated_design_ceiling_gold_flag",
            ),
            ("R_fab@design", "GFCWH", "all", "fabricated_recall_at_design"),
            ("Suspicion precision", "GFCWH", "all", "suspicion_precision"),
            ("Suspicion recall", "GFCWH", "all", "suspicion_recall"),
            ("Wrong DOI recall (T8)", "GFCWH", "all", "wrong_doi_recall"),
            (
                "Wrong DOI recall, inputs carrying a DOI (diagnostic)",
                "GFCWH",
                "all",
                "wrong_doi_recall_doi_in_input",
            ),
            (
                "Identifier-error items whose input carries no DOI",
                "GFCWH",
                "all",
                "identifier_error_without_doi_in_input",
            ),
            ("ID_POINTS_ELSEWHERE precision (T8)", "GFCWH", "all", "id_points_elsewhere_precision"),
            ("Hybrid recall (T9)", "GFCWH", "all", "hybrid_recall"),
            ("Hybrid precision (T9)", "GFCWH", "all", "hybrid_precision"),
        ],
        s,
    )
    section(SECTIONS[5])
    L += _metric_table(
        report,
        [
            (
                "Correction precision CP, synthetic corruptions",
                "GFCWH",
                "corruption_origin=synthetic",
                "correction_precision",
            ),
            (
                "Correction precision CP, organic REAL differences (circular)",
                "GFCWH",
                "corruption_origin=real",
                "correction_precision",
            ),
            (
                "Correction precision CP, uncorrupted references",
                "GFCWH",
                "corruption_origin=none",
                "correction_precision",
            ),
            ("Correction precision CP, pooled", "GFCWH", "all", "correction_precision"),
            ("Correction recall CR, given a correct link", "GFCWH", "all", "correction_recall_given_link"),
            ("Correction recall CR, all", "GFCWH", "all", "correction_recall_all"),
            ("Harmful correction rate", "GFCWH", "all", "harmful_correction_rate"),
            ("Incorrect autofix count", "GFCWH", "all", "incorrect_autofix_count"),
            ("Wrong-work substitutions", "GFCWH", "all", "wrong_work_substitutions"),
            ("Diffs without a gold value (excluded)", "GFCWH", "all", "diffs_without_gold_value"),
            ("Entry-integrity violations", "GFCWH", "bib", "entry_integrity_violations"),
            ("Corrected .bib files checked", "GFCWH", "bib", "entry_integrity_files"),
        ],
        s,
    )
    section(SECTIONS[6])
    sel = [
        ("genuine_clean, DOI present", "GFCWH", "genuine_clean|doi=present", "unresolved_rate"),
        ("genuine_clean, DOI absent", "GFCWH", "genuine_clean|doi=absent", "unresolved_rate"),
        ("genuine_unindexed", "GFCWH", "genuine_unindexed", "unresolved_rate"),
        ("GEN", "GFCWH", "gen", "unresolved_rate"),
        ("GEN, NOT_CHECKED", "GFCWH", "gen", "not_checked_rate"),
        (
            "genuine_clean, DOI present: not verified for any reason",
            "GFCWH",
            "genuine_clean|doi=present",
            "not_verified_any_reason_rate",
        ),
        ("GEN: not verified for any reason", "GFCWH", "gen", "not_verified_any_reason_rate"),
    ]
    for m in _rows(report, suite="GFCWH", split=s, metric="unresolved_rate"):
        if m["stratum"].startswith("genuine_clean|doi=absent|domain="):
            sel.append((m["stratum"], "GFCWH", m["stratum"], "unresolved_rate"))
    L += _metric_table(report, sel, s)
    reasons = [
        m
        for m in _rows(report, suite="GFCWH", split=s)
        if m["metric"] in ("unresolved_by_reason", "not_checked_by_reason")
        and m["stratum"].startswith("gen|reason=")
    ]
    if reasons:
        L += ["", "Reasons (GEN):", ""]
        L += _table(
            ["Metric", "Reason", "Count"],
            [[m["metric"], m["stratum"].split("reason=", 1)[1], m["numerator"]] for m in reasons],
        )
    section(SECTIONS[7])
    erows = []
    for stratum in ("arxiv", "publisher", "humanities", "synthetic", "generated", "all-real"):
        for metric in (
            "E2.strict.f1",
            "E2.lenient.f1",
            "E4.conditional.title.precision",
            "E4.conditional.authors.precision",
            "E4.conditional.year.precision",
            "E5.hyperref-links.precision",
            "E5.hyperref-links.recall",
            "E7.silent_error_rate",
        ):
            em = _find(
                report["metrics"], suite="E", split="all", stratum=stratum, metric=metric, variant="blind"
            )
            if em is not None:
                c = _cell(em)
                assert c is not None
                erows.append(
                    [
                        stratum,
                        metric,
                        c["numerator"],
                        c["denominator"],
                        c["value"],
                        "" if c["ci95"][0] is None else f"[{c['ci95'][0]}, {c['ci95'][1]}]",
                    ]
                )
    L += (
        _table(["Stratum (blind)", "Metric", "Numerator", "Denominator", "Value", "95% CI"], erows)
        if erows
        else ["Not measured."]
    )
    section(SECTIONS[8])
    srows = [
        m
        for m in _rows(report, suite="S", split=s)
        if m["metric"] in ("style_precision", "style_recall", "benign_false_alarm_rate")
    ]
    L += (
        _table(
            ["Stratum", "Metric", "Numerator", "Denominator", "Value", "95% CI"], [_mrow(m) for m in srows]
        )
        if srows
        else ["Not measured."]
    )
    section(SECTIONS[9])
    krows = [
        m
        for m in _rows(report, suite="K", split=s)
        if m["metric"]
        in ("issue_precision", "issue_recall", "issue_precision_perturbed_scope", "control_false_alarm_rate")
        and ("|rule=" in m["stratum"] or "|rules=" in m["stratum"] or m["stratum"].endswith("|all"))
    ]
    krows += [m for m in _rows(report, suite="C-SYN", split=s) if m["stratum"] == "all"]
    L += (
        _table(
            ["Suite", "Stratum", "Metric", "Numerator", "Denominator", "Value", "95% CI"],
            [[m["suite"], *_mrow(m)] for m in krows],
        )
        if krows
        else ["Not measured."]
    )
    section(SECTIONS[10])
    drows = [m for m in _rows(report, suite="D", split=s)]
    L += (
        _table(
            ["Stratum", "Metric", "Numerator", "Denominator", "Value", "95% CI"], [_mrow(m) for m in drows]
        )
        if drows
        else ["Not measured."]
    )
    section(SECTIONS[11])
    rq = [
        m
        for m in _rows(report, split=s)
        if m["metric"]
        in (
            "logical_requests_per_reference",
            "attributed_requests_median",
            "attributed_requests_per_reference",
            "identifier_only_resolution_rate",
        )
    ]
    L += _table(
        ["Suite", "Stratum", "Metric", "Numerator", "Denominator", "Value"],
        [
            [
                m["suite"],
                m["stratum"],
                m["metric"],
                _blank(m["numerator"]),
                _blank(m["denominator"]),
                _blank(m["value"]),
            ]
            for m in rq
        ],
    )
    pv = report.get("privacy") or {}
    L += [
        "",
        f"Privacy audit: {pv.get('bundles')} bundles, {pv.get('exchanges')} exchanges; "
        f"policy violations {pv.get('policy_violations')}; canary hits {pv.get('canary_hits')}; "
        f"query fields {json.dumps(pv.get('query_field_counts'), sort_keys=True)}; "
        f"DOI lookups of identifiers not written in the input (permitted) "
        f"{_blank(pv.get('derived_identifier_lookups'))}.",
    ]
    section(SECTIONS[12])
    rs = (report.get("volatile") or {}).get("runtime_summary") or []
    L += ["Runtime is volatile (excluded from bench_result_hash).", ""]
    L += _table(
        [
            "Scope",
            "Cases",
            "Median wall s per case",
            "p95 wall s per case",
            "Median wall s per 100 references",
        ],
        [
            [
                r["scope"],
                r["cases"],
                r["median_case_wall_s"],
                r["p95_case_wall_s"],
                _blank(r["median_wall_s_per_100_references"]),
            ]
            for r in rs
        ],
    )
    host = (report.get("volatile") or {}).get("host") or {}
    L += [
        "",
        f"Host: {host.get('cpu')}, {host.get('cores')} cores, {host.get('ram')}, "
        f"{host.get('os')} {host.get('kernel')}.",
    ]
    section(SECTIONS[13])
    rp = report.get("repro") or {}
    L += _metric_table(
        report,
        [
            ("Reproducibility rate", "repro", "all", "reproducibility_rate"),
            ("Round trip equal", "repro", "all", "round_trip_equal_rate"),
            ("Online equals replay", "repro", "all", "online_equals_replay_equal_rate"),
            ("Equal to release reference hash", "repro", "all", "reference_equal_rate"),
            ("Cross-machine equal", "repro", "all", "cross_machine_equal_rate"),
        ],
        "all",
    )
    L += [
        "",
        f"Hash seeds: {', '.join(rp.get('hashseeds') or [])}; repetitions "
        f"per partition: {rp.get('n')}; cross-machine: {(rp.get('cross_machine') or {}).get('status')}.",
    ]
    for f in rp.get("failures") or []:
        L.append(f"- failure {f['partition_id']}: {', '.join(f['reasons'])}")
    section(SECTIONS[14])
    for a in report.get("ablations") or []:
        L += [
            "",
            f"### {a['ablation']}: {a.get('title')}",
            "",
            f"Partitions: split {a['split']}, selection {json.dumps(a.get('select'), sort_keys=True)}.",
            "",
        ]
        L += _ablation_table(a)
        L += [
            "",
            "Readouts (numerator/denominator; the baseline row is the default run on the "
            "partitions of the first variant):",
            "",
        ]
        L += _readout_table(a)
        L.append("")
        for c in a.get("checks") or []:
            facts = {k: v for k, v in c.items() if k not in ("check", "variant", "passed")}
            verdict = "pass" if c["passed"] else "FAIL"
            L.append(f"- check {c['check']} {c['variant']}: {verdict} {json.dumps(facts, sort_keys=True)}")
    section(SECTIONS[15])
    ext = report.get("external") or {}
    L += _metric_table(
        report,
        [
            ("FAR on verified", "X", "verified", "far"),
            ("OP-review FP rate on verified", "X", "verified", "op_review_fp_rate"),
        ],
        "test",
    )
    L += ["", "Operating points of CiteProof (positive class: problematic):", ""]
    L += _table(
        ["Operating point", "TP", "TN", "FP", "FN", "Recall", "FP rate"],
        [
            [o["op"], o["tp"], o["tn"], o["fp"], o["fn"], _ratio(o["recall"]), _ratio(o["fp_rate"])]
            for o in ext.get("operating_points") or []
        ],
    )
    L += [
        "",
        "Tools as published. Exact McNemar test of correct classification (a reference is "
        "classified correctly when it is flagged iff the authors label it problematic) against "
        "CiteProof OP-review on the same 104 references, Holm-corrected over the six tools. "
        "b = CiteProof right and the tool wrong, c = the reverse. The flag-disagreement columns "
        "count references only one side flags; they say nothing about which side is right.",
        "",
    ]
    L += _table(
        [
            "Tool",
            "TP",
            "TN",
            "FP",
            "FN",
            "Recall",
            "FP rate",
            "b (CiteProof right, tool wrong)",
            "c (tool right, CiteProof wrong)",
            "p exact",
            "p Holm",
            "Flagged by CiteProof only",
            "Flagged by tool only",
        ],
        [
            [
                b["tool"],
                b["tp"],
                b["tn"],
                b["fp"],
                b["fn"],
                _ratio(b["recall"]),
                _ratio(b["fp_rate"]),
                b["mcnemar_vs"]["b"],
                b["mcnemar_vs"]["c"],
                b["mcnemar_vs"]["p_exact"],
                b["mcnemar_vs"]["p_holm"],
                _blank((b.get("flag_disagreement") or {}).get("citeproof_only")),
                _blank((b.get("flag_disagreement") or {}).get("tool_only")),
            ]
            for b in report.get("baselines") or []
        ],
    )
    L += ["", "Caveats:", ""] + [f"- {c}" for c in ext.get("caveats") or []]
    section(SECTIONS[16])
    L += [f"False accusations of GEN items: {len(report.get('false_accusations') or [])}.", ""]
    if report.get("false_accusations"):
        L += _table(
            ["Case", "Key", "Track", "Gold class", "Verdict", "Signals", "Evidence ids"],
            [
                [
                    a["case_id"],
                    a["key"],
                    a["track"],
                    a["gold_class"],
                    a["verdict"],
                    ", ".join(a["signals"]),
                    ", ".join(a["evidence_ids"]),
                ]
                for a in report["false_accusations"]
            ],
        )
    unsafe = report.get("unsafe_verdicts") or []
    L += [
        "",
        f"Unsafe verdicts: {len(unsafe)}. A VERIFIED or VERIFIED_WITH_CORRECTIONS verdict carries no "
        "signals; its row shows the linked work (best candidate) instead. Integrity verdicts list "
        "their signals and evidence ids.",
        "",
    ]
    if unsafe:
        L += _table(
            ["Case", "Key", "Track", "Gold class", "Verdict", "Best candidate", "Signals", "Evidence ids"],
            [
                [
                    a["case_id"],
                    a["key"],
                    a["track"],
                    a["gold_class"],
                    a["verdict"],
                    _blank(a.get("best_candidate")),
                    ", ".join(a["signals"]),
                    ", ".join(a["evidence_ids"]),
                ]
                for a in unsafe
            ],
        )
    changes = (report.get("volatile") or {}).get("compare")
    if changes is not None:
        L += compare_section(changes)
    return "\n".join(L).rstrip() + "\n"


def compare_section(changes: Sequence[Mapping[str, Any]]) -> list[str]:
    """The "Changes against the previous report" section (``report --compare``)."""
    L = ["", "## Changes against the previous report", ""]
    if not changes:
        L.append("No metric row changed.")
        return L
    return L + _table(
        ["Change", "Metric (suite, split, stratum, variant, metric)", "Previous", "Now"],
        [
            [
                c["change"],
                c["metric"],
                _ratio_cell(c.get("old_ratio")) or "-",
                _ratio_cell(c.get("new_ratio")) or "-",
            ]
            for c in changes
        ],
    )


def _mrow(m: Mapping[str, Any]) -> list[Any]:
    ci = m.get("ci95") or [None, None]
    return [
        m["stratum"],
        m["metric"],
        _blank(m["numerator"]),
        _blank(m["denominator"]),
        "null" if m["value"] is None else m["value"],
        "" if ci[0] is None else f"[{ci[0]}, {ci[1]}]",
    ]


def _ratio(r: Mapping[str, Any]) -> str:
    return f"{r['numerator']}/{r['denominator']} = {'null' if r['value'] is None else r['value']}"


def _check_text(c: Mapping[str, Any]) -> str:
    vals = ", ".join(
        f"{r.get('stratum') or r.get('scope')}: {r['value'] if r['value'] is not None else 'null'}"
        + (
            ""
            if not r.get("denominator")
            else f" ({r['numerator']}/{r['denominator']})"
            if r.get("numerator") is not None
            else f" (n={r['denominator']})"
        )
        for r in c.get("rows") or []
    )
    lvl = " [tracked]" if c.get("level") == "tracked" else ""
    head = f"{c['metric']} {c['field']} {c['comparator']} {c['threshold']}"
    return f"{head}: {c['status']}{lvl} ({vals or 'no row'})"


def _ratio_cell(m: Mapping[str, Any] | None) -> str:
    if not m:
        return ""
    if m.get("numerator") is None:
        return "" if m.get("value") is None else str(m["value"])
    return f"{m['numerator']}/{m['denominator']}"


def _readout_table(a: Mapping[str, Any]) -> list[str]:
    """One row per variant (and the baseline of the first variant) with every readout."""
    keys = sorted({k for r in a["variants"] for k in (r.get("readouts") or {})})
    if not keys:
        return []
    rows: list[list[Any]] = []
    first = a["variants"][0] if a["variants"] else None
    if first is not None:
        rows.append(
            ["baseline (default)", *(_ratio_cell((first.get("baseline") or {}).get(k)) for k in keys)]
        )
    for r in a["variants"]:
        rows.append([r["variant"], *(_ratio_cell((r.get("readouts") or {}).get(k)) for k in keys)])
    return _table(["Variant", *keys], rows)


def _ablation_table(a: Mapping[str, Any]) -> list[str]:
    header = [
        "Variant",
        "Partitions",
        "Incomplete evidence",
        "Accused GEN (variant/baseline)",
        "b/c",
        "p Holm",
        "Correct strict links (variant/baseline)",
        "p Holm",
        "FAR difference [95% CI]",
        "Identity recall difference [95% CI]",
    ]
    rows = []
    for r in a["variants"]:
        acc = r["compare"]["outcomes"]["accused"]
        lk = r["compare"]["outcomes"]["link_correct_strict"]
        fd = r["compare"]["far_difference"]
        rd = r["compare"]["identity_recall_strict_difference"]
        rows.append(
            [
                r["variant"],
                r["partitions"],
                r["incomplete_evidence_count"],
                f"{acc['variant']['numerator']}/{acc['variant']['denominator']} "
                f"vs {acc['baseline']['numerator']}/{acc['baseline']['denominator']}",
                f"{acc['b_variant_only']}/{acc['c_baseline_only']}",
                acc["p_holm"],
                f"{lk['variant']['numerator']}/{lk['variant']['denominator']} vs "
                f"{lk['baseline']['numerator']}/{lk['baseline']['denominator']}",
                lk["p_holm"],
                "n/a" if fd["value"] is None else f"{fd['value']} [{fd['ci95'][0]}, {fd['ci95'][1]}]",
                "n/a" if rd["value"] is None else f"{rd['value']} [{rd['ci95'][0]}, {rd['ci95'][1]}]",
            ]
        )
    return _table(header, rows)


# ============================================================================ HTML


def _css() -> str:
    import importlib.resources

    root = importlib.resources.files("citeproof") / "web" / "static" / "css" / "citeproof.css"
    try:
        return root.read_text(encoding="utf-8")
    except (FileNotFoundError, OSError):
        return ""


_MD_TABLE_SEP: Final = re.compile(r"^\|(?:---\|)+$")


def render_html(report: Mapping[str, Any], markdown: str | None = None) -> str:
    """A static page (no scripts) of the Markdown summary, styled with CiteProof's report CSS."""
    md = markdown if markdown is not None else render_markdown(report)
    body: list[str] = []
    toc: list[tuple[str, str]] = []
    lines = md.splitlines()
    i = 0
    in_list = False
    while i < len(lines):
        line = lines[i]
        if line.startswith("|") and i + 1 < len(lines) and _MD_TABLE_SEP.match(lines[i + 1]):
            if in_list:
                body.append("</ul>")
                in_list = False
            head = _cells(line)
            i += 2
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                rows.append(_cells(lines[i]))
                i += 1
            body.append('<div class="table-wrap"><table><thead><tr>')
            body.extend(f'<th scope="col">{html.escape(h)}</th>' for h in head)
            body.append("</tr></thead><tbody>")
            for r in rows:
                body.append("<tr>" + "".join(_td(c) for c in r) + "</tr>")
            body.append("</tbody></table></div>")
            continue
        if line.startswith("- "):
            if not in_list:
                body.append("<ul>")
                in_list = True
            body.append(f"<li>{_inline(line[2:])}</li>")
        else:
            if in_list:
                body.append("</ul>")
                in_list = False
            if line.startswith("# "):
                body.append(f"<h1>{_inline(line[2:])}</h1>")
            elif line.startswith("## "):
                anchor = "s" + str(len(toc) + 1)
                toc.append((anchor, line[3:]))
                body.append(
                    f'</section><section class="section" id="{anchor}" aria-labelledby="{anchor}-h"><h2 '
                    f'id="{anchor}-h">{_inline(line[3:])}</h2>'
                )
            elif line.startswith("### "):
                body.append(f"<h3>{_inline(line[4:])}</h3>")
            elif line.strip():
                body.append(f"<p>{_inline(line)}</p>")
        i += 1
    if in_list:
        body.append("</ul>")
    nav = "".join(f'<li><a href="#{a}">{html.escape(t)}</a></li>' for a, t in toc)
    return (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>CiteProof benchmark report</title>"
        f"<style>{_css()}\n.tone-pass{{color:#1a7f37}}.tone-miss{{color:#d1242f}}.tone-nm{{color:#9a6700}}</style></head>"
        '<body><a class="skip-link" href="#main">Skip to content</a>'
        '<header class="site-header"><span class="product">CiteProof</span>'
        '<span class="context">Benchmark report <span class="hash mono">'
        f"{html.escape(str(report.get('bench_result_hash')))}</span></span></header>"
        f'<div class="layout"><nav class="toc" aria-label="Sections"><ul>{nav}</ul></nav>'
        f'<main id="main"><section>{"".join(body)}</section></main></div>'
        '<footer class="site-footer">Generated from run outputs on disk; '
        "runtime figures are volatile.</footer>"
        "</body></html>\n"
    )


def _cells(line: str) -> list[str]:
    parts = re.split(r"(?<!\\)\|", line.strip())[1:-1]
    return [p.strip().replace("\\|", "|") for p in parts]


_NUMERIC: Final = re.compile(r"^-?[0-9][0-9./ =\[\],-]*$")


def _td(c: str) -> str:
    status = {"pass": "tone-pass", "miss": "tone-miss", "not_measured": "tone-nm", "FAIL": "tone-miss"}.get(c)
    if status:
        return f'<td><span class="badge {status}">{html.escape(c.replace("_", " "))}</span></td>'
    cls = ' class="num"' if _NUMERIC.match(c) else ""
    return f"<td{cls}>{_inline(c)}</td>"


def _inline(text: str) -> str:
    out = html.escape(text)
    out = re.sub(r"`([^`]+)`", r'<code class="mono">\1</code>', out)
    return re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", out)


# ============================================================================ privacy audit


def audit_release(release_root: Path, records: Mapping[str, Sequence[Mapping[str, Any]]]) -> dict[str, Any]:
    """Audit every published and recorded bundle of every recording profile in the release (and
    the derived A5 bundles) against the records of its partition."""
    from citeproof_bench.score.privacy import audit_bundle, privacy_summary

    rel = json.loads((release_root / "release.json").read_bytes())
    seen: set[str] = set()
    audits = []
    jobs: list[tuple[str, str, str]] = []
    for _profile, rec in sorted(rel["recordings"].items()):
        min_conf = (
            "medium"
            if any(s.endswith("min_title_confidence=medium") for s in rec.get("settings") or [])
            else "high"
        )
        for pid, row in sorted(rec["partitions"].items()):
            for which in ("recorded", "published"):
                b = (row.get(which) or {}).get("bundle")
                if b and b not in seen:
                    seen.add(b)
                    jobs.append((pid, str(b), min_conf))
    for _name, d in sorted(((rel.get("derived") or {}).get("public") or {}).items()):
        for pid, row in sorted((d.get("partitions") or {}).items()):
            b = row.get("bundle")
            if b and b not in seen:
                seen.add(b)
                jobs.append((pid, str(b), "high"))
    for pid, bundle, min_conf in jobs:
        recs = records.get(pid)
        if recs is None:
            continue
        a = audit_bundle(release_root / bundle, recs, min_title_confidence=min_conf)
        a["bundle"] = bundle
        a["partition_id"] = pid
        audits.append(a)
    out = privacy_summary(audits)
    out["bundles_without_records"] = sum(1 for pid, _, _ in jobs if pid not in records)
    return out


# ============================================================================ CLI


def _read_json(path: Path | None) -> Any:
    return None if path is None else json.loads(path.read_bytes())


def cmd_report(
    score: Annotated[Path, typer.Option("--score", help="Score bundle written by `score`.")],
    out: Annotated[Path, typer.Option("--out", help="Output folder.")],
    deposit: Annotated[Path | None, typer.Option("--deposit", help="Snapshot release folder.")] = None,
    repro: Annotated[Path | None, typer.Option("--repro", help="repro.json written by `repro`.")] = None,
    ablation: Annotated[list[Path] | None, typer.Option("--ablation", help="ablation.json files.")] = None,
    extraction: Annotated[Path | None, typer.Option("--extraction", help="Suite E metrics.csv.")] = None,
    extraction_runtime: Annotated[
        Path | None, typer.Option("--extraction-runtime", help="Suite E runtime JSON.")
    ] = None,
    privacy: Annotated[
        Path | None, typer.Option("--privacy", help="Privacy audit JSON (computed when missing).")
    ] = None,
    runs: Annotated[
        list[Path] | None, typer.Option("--runs", help="Run folders (records for the privacy audit).")
    ] = None,
    compare: Annotated[Path | None, typer.Option("--compare", help="A previous bench-report.json.")] = None,
    timing_score: Annotated[
        Path | None, typer.Option("--timing-score", help="Score bundle of a dedicated serial timing run.")
    ] = None,
) -> None:
    """Write bench-report.{json,md,html}, metrics.csv and outcomes.csv (EVALUATION.md section 9)."""
    from datetime import UTC, datetime

    score_doc = _read_json(score)
    rel = None
    rel_sha = None
    if deposit is not None:
        rel_path = deposit / "release.json"
        rel = json.loads(rel_path.read_bytes())
        rel_sha = hashlib.sha256(rel_path.read_bytes()).hexdigest()
    priv = _read_json(privacy) if privacy is not None and privacy.is_file() else None
    if priv is None and deposit is not None and runs:
        from citeproof_bench.score.scorer import load_run

        records: dict[str, list[Mapping[str, Any]]] = {}
        for r in runs:
            for p in load_run(r).projections:
                records.setdefault(p.partition_id, list(p.data.get("records") or []))
        priv = audit_release(deposit, records)
        if privacy is not None:
            privacy.write_bytes(canonical_dumps(priv))
    report = build_report(
        score_doc,
        release=rel,
        release_sha256=rel_sha,
        repro=_read_json(repro),
        ablations=[_read_json(a) for a in ablation or []],
        extraction_csv=extraction,
        extraction_runtime=extraction_runtime,
        privacy=priv,
        host=host_facts(),
        generated_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        timing=None
        if timing_score is None
        else (_read_json(timing_score).get("volatile") or {}).get("timing") or [],
    )
    if compare is not None:
        old = _read_json(compare)
        report["volatile"]["compare"] = compare_reports(old, report)
    out.mkdir(parents=True, exist_ok=True)
    md = render_markdown(report)
    (out / "bench-report.json").write_bytes(canonical_dumps(report))
    (out / "bench-report.md").write_text(md, encoding="utf-8")
    (out / "bench-report.html").write_text(render_html(report, md), encoding="utf-8")
    (out / "metrics.csv").write_bytes(metrics_csv(report))
    outcomes = ((score_doc.get("variants") or {}).get("default") or {}).get("outcomes") or []
    (out / "outcomes.csv").write_bytes(outcomes_csv(outcomes))
    # the report without its volatile part is also written in CSV form (bench-report.csv)
    (out / "bench-report.csv").write_bytes(metrics_csv(report))
    typer.echo(f"bench_result_hash {report['bench_result_hash']}")
    statuses: dict[str, int] = {}
    for g in report["gates"]:
        statuses[g["status"]] = statuses.get(g["status"], 0) + 1
    typer.echo("targets: " + ", ".join(f"{k} {v}" for k, v in sorted(statuses.items())))


def compare_reports(old: Mapping[str, Any], new: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Metric rows that changed between two reports: ``changed`` (value, numerator or
    denominator differ), ``added`` (only in ``new``) and ``removed`` (only in ``old``); sorted by
    metric key."""

    def key(m: Mapping[str, Any]) -> tuple[str, str, str, str, str]:
        return (m["suite"], m["split"], m["stratum"], m["variant"], m["metric"])

    def cell(m: Mapping[str, Any] | None) -> dict[str, Any] | None:
        if m is None:
            return None
        return {"denominator": m.get("denominator"), "numerator": m.get("numerator"), "value": m.get("value")}

    a = {key(m): m for m in old.get("metrics") or []}
    b = {key(m): m for m in new.get("metrics") or []}
    out = []
    for k in sorted(set(a) | set(b)):
        o, n = a.get(k), b.get(k)
        if o is None:
            change = "added"
        elif n is None:
            change = "removed"
        elif cell(o) != cell(n):
            change = "changed"
        else:
            continue
        out.append(
            {
                "change": change,
                "metric": "|".join(k),
                "new": None if n is None else n.get("value"),
                "new_ratio": cell(n),
                "old": None if o is None else o.get("value"),
                "old_ratio": cell(o),
            }
        )
    return out


def cmd_gate(
    report: Annotated[Path, typer.Argument(help="bench-report.json")],
    level: Annotated[str, typer.Option("--level", help="release, smoke or paste")] = "release",
    baseline: Annotated[
        Path | None,
        typer.Option("--baseline", help="--level paste: report of the previous release (T-P11)."),
    ] = None,
    corpus_report: Annotated[
        Path | None,
        typer.Option(
            "--corpus-report", help="--level paste: report of the corpus tracks with this code (T-P11)."
        ),
    ] = None,
    paste_build: Annotated[
        Path | None,
        typer.Option(
            "--paste-build", help="--level paste: the paste build (its manifest counts the documents)."
        ),
    ] = None,
) -> None:
    """Check a report against targets.yaml; exit 1 when a gate does not pass."""
    if level not in ("release", "smoke", "paste"):
        typer.echo("error: --level must be release, smoke or paste", err=True)
        raise typer.Exit(2)
    base_rows: list[Mapping[str, Any]] | None = None
    if baseline is not None:
        try:
            base_doc = _read_json(baseline)
        except (OSError, ValueError) as exc:
            typer.echo(f"error: cannot read {baseline}: {type(exc).__name__}", err=True)
            raise typer.Exit(3) from None
        base_rows = list((base_doc or {}).get("metrics") or []) if isinstance(base_doc, dict) else None
    try:
        doc = _read_json(report)
    except (OSError, ValueError) as exc:
        typer.echo(f"error: cannot read {report}: {type(exc).__name__}", err=True)
        raise typer.Exit(3) from None
    if not isinstance(doc, dict):
        typer.echo("error: the report is not a JSON object", err=True)
        raise typer.Exit(3)
    corpus_rows: list[Mapping[str, Any]] | None = None
    manifest: Mapping[str, Any] | None = None
    try:
        if corpus_report is not None:
            corpus_doc = _read_json(corpus_report)
            corpus_rows = (
                list((corpus_doc or {}).get("metrics") or []) if isinstance(corpus_doc, dict) else None
            )
        if paste_build is not None:
            manifest = _read_json(paste_build / "manifest.json")
    except (OSError, ValueError) as exc:
        typer.echo(f"error: cannot read an input: {type(exc).__name__}", err=True)
        raise typer.Exit(3) from None
    targets = load_targets()
    try:
        check_report(doc, targets)
        failures = gate_failures(
            doc, level, targets, baseline=base_rows, corpus=corpus_rows, manifest=manifest
        )
    except ReportIntegrityError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(3) from None
    if level == "release":
        shown = evaluate_targets(targets, doc["metrics"])
    elif level == "smoke":
        shown = smoke_targets(targets, doc["metrics"])
    else:
        shown = paste_targets(targets, doc["metrics"], baseline=base_rows, corpus=corpus_rows)
        shown += paste_completeness(doc, manifest)
    for g in shown:
        where = f" {g['split']}" if "split" in g else ""
        typer.echo(f"{g['target_id']:4} {g['level']:8} {g['status']}{where}")
        for line in empty_stratum_lines(g, doc["metrics"]):
            typer.echo(line)
    if failures:
        typer.echo(
            f"gate {level}: {len(failures)} target(s) not passed: "
            + ", ".join(f["target_id"] for f in failures)
        )
        raise typer.Exit(1)
    typer.echo(f"gate {level}: passed")


def register(app: typer.Typer) -> None:
    """Add ``report`` and ``gate``."""
    app.command("report")(cmd_report)
    app.command("gate")(cmd_gate)
