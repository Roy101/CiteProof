"""Deterministic reproducibility (EVALUATION.md section 6.14).

For each partition the runner made N replays in fresh processes with isolated stores
(``PYTHONHASHSEED`` 0, 1, 2, 12345 and unset). ``repro(c) = 1`` iff

* every replay gives the same ``result_hash``;
* every export (JSON with the manifest's volatile fields removed, SARIF, CSV, corrected
  bibliography) has one SHA-256 across the replays;
* the hash equals the release's ``reference_result_hash`` for the run's environment
  fingerprint (when the release has one for that fingerprint);
* the bundle round trip (export, import into an empty store, replay) gives the same hash;
* online = replay: the unredacted recorded bundle replays to the online run's hash.

A missing check is reported and is not counted as a pass: a partition with fewer than two
replays (``insufficient_repetitions``), without a round trip (``round_trip_not_run``) or without
the online check (``online_check_not_run``; also when the recording or bundle is missing) is not
reproducible. A missing release reference hash for the run's environment fingerprint
(``reference = env_differs``, another machine) is reported but is not a failure.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from citeproof_bench.stats import clopper_pearson, ratio_text

__all__ = ["partition_repro", "summarize_repro"]


def partition_repro(reps_doc: dict[str, Any]) -> dict[str, Any]:
    reps = reps_doc.get("reps") or []
    hashes = sorted({str(r.get("result_hash")) for r in reps})
    reasons: list[str] = []
    if not reps or any(r.get("result_hash") is None for r in reps):
        reasons.append("replay_failed")
    if len(hashes) != 1:
        reasons.append("result_hash_differs")
    if len(reps) < 2:
        reasons.append("insufficient_repetitions")
    for fmt in ("json", "sarif", "csv", "bib_corrected"):
        values = {str((r.get("exports") or {}).get(fmt)) for r in reps}
        if len(values) > 1:
            reasons.append(f"export_differs:{fmt}")
    ref = reps_doc.get("reference_result_hash")
    if ref is None:
        reference = "env_differs"
    elif hashes == [ref]:
        reference = "equal"
    else:
        reference = "differs"
        reasons.append("reference_hash_differs")
    extra = reps_doc.get("extra") or {}
    rt = extra.get("round_trip")
    if rt is None:
        round_trip = "not_run"
        reasons.append("round_trip_not_run")
    elif rt.get("result_hash") is not None and [rt["result_hash"]] == hashes:
        round_trip = "equal"
    else:
        round_trip = "differs"
        reasons.append("round_trip_differs")
    on = extra.get("online")
    if on is None:
        online = "not_run"
        reasons.append("online_check_not_run")
    elif on.get("equal"):
        online = "equal"
    elif on.get("status") in ("no_recording", "bundle_missing"):
        online = on["status"]
        reasons.append("online_check_not_run")
    else:
        online = "differs"
        reasons.append("online_differs")
    return {
        "distinct_hashes": len(hashes),
        "online_equals_replay": online,
        "partition_id": reps_doc.get("partition_id"),
        "reasons": reasons,
        "reference": reference,
        "repetitions": len(reps),
        "reproducible": not reasons,
        "result_hash": hashes[0] if len(hashes) == 1 else None,
        "round_trip": round_trip,
    }


_SPLIT = re.compile(r"(?:^|-)(dev|validation|test)(?:-|\\.|$)")


def split_of(partition_id: str) -> str:
    """The split named in a partition id (``external`` when none is)."""
    m = _SPLIT.search(partition_id.split(".")[0])
    return m.group(1) if m else "external"


def summarize_repro(run_dirs: Sequence[Path], *, cross_machine: Path | None = None) -> dict[str, Any]:
    """The ``repro`` section of the report over every partition of ``run_dirs``."""
    rows = []
    hashseeds: set[str] = set()
    for run in run_dirs:
        for path in sorted((run / "partitions").glob("*/reps.json")):
            doc = json.loads(path.read_bytes())
            hashseeds.update(str(r.get("hashseed")) for r in doc.get("reps") or [])
            row = partition_repro(doc)
            row["split"] = split_of(str(row["partition_id"]))
            rows.append(row)
    rows.sort(key=lambda r: str(r["partition_id"]))
    ok = sum(1 for r in rows if r["reproducible"])
    n = len(rows)
    ci = clopper_pearson(ok, n)
    counts: dict[str, dict[str, int]] = {}
    for field in ("reference", "round_trip", "online_equals_replay"):
        c: dict[str, int] = {}
        for r in rows:
            c[str(r[field])] = c.get(str(r[field]), 0) + 1
        counts[field] = dict(sorted(c.items()))
    cross: dict[str, Any] = {"status": "not_run"}
    if cross_machine is not None and cross_machine.is_file():
        other = json.loads(cross_machine.read_bytes())
        mine = {r["partition_id"]: r for r in rows}
        theirs = {r["partition_id"]: r for r in other.get("cases", [])}
        common = sorted(set(mine) & set(theirs))
        equal = sum(1 for pid in common if mine[pid].get("result_hash") == theirs[pid].get("result_hash"))
        cross = {"equal": equal, "partitions": len(common), "status": "compared"}
    return {
        "cases": rows,
        "case_count": n,
        "checks": counts,
        "cross_machine": cross,
        "failures": [
            {"partition_id": r["partition_id"], "reasons": r["reasons"]}
            for r in rows
            if not r["reproducible"]
        ],
        "hashseeds": sorted(hashseeds),
        "n": max((r["repetitions"] for r in rows), default=0),
        "rate": {"ci95": [ci.lo, ci.hi], "denominator": n, "numerator": ok, "value": ratio_text(ok, n)},
    }
