"""End-to-end ``verify`` over ``tests/fixtures/e2e/verify_small/refs.bib``.

The fixture directory holds a small real bibliography and ``snapshot.cpsnap``, the evidence
snapshot of one live run with the default configuration (no contact email, no API keys,
generic User-Agent). Re-record it with::

    CITEPROOF_LIVE=1 .venv/bin/python -m tests.integration.verify_small.scenario record

The command prints one line per entry (key, verdict, matched provider and the decision-table
row) so the live answer can be reviewed before the snapshot is committed.
"""

from __future__ import annotations

import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from citeproof.adapters.clock import FakeClock, SystemClock
from citeproof.config.models import CiteProofConfig, RunOptions
from citeproof.model.enums import RunMode
from citeproof.pipeline.orchestrator import RunOutcome, Runtime, run_pipeline
from citeproof.pipeline.wiring import ReplayInput
from citeproof.snapshot.bundle import SnapshotBundle, read_bundle, write_bundle

__all__ = ["AS_OF", "BIB", "FIXTURE_DIR", "SNAPSHOT", "record", "run_replay", "summary"]

FIXTURE_DIR = Path(__file__).resolve().parents[2] / "fixtures" / "e2e" / "verify_small"
BIB = "refs.bib"
SNAPSHOT = FIXTURE_DIR / "snapshot.cpsnap"
AS_OF = "2026-12-12"
START = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)


def _options(mode: RunMode, snapshot: str | None = None) -> RunOptions:
    return RunOptions(command="verify", mode=mode, snapshot=snapshot, as_of=AS_OF, dry_run=True)


def run_replay(bundle: SnapshotBundle | None = None) -> RunOutcome:
    """Replay the committed snapshot strictly (a request it did not record is an error)."""
    b = bundle if bundle is not None else read_bundle(SNAPSHOT)
    options = _options(RunMode.REPLAY, b.manifest.snapshot_id).model_copy(update={"strict_replay": True})
    clock = FakeClock(START)
    runtime = Runtime(
        clock=clock,
        sleeper=clock,
        project_root=str(FIXTURE_DIR),
        replay=ReplayInput(manifest=b.manifest, source=b),
    )
    return run_pipeline((BIB,), config=CiteProofConfig(), options=options, runtime=runtime)


def summary(outcome: RunOutcome) -> list[str]:
    """One line per entry: key, verdict, the best candidate's work cluster, the retraction
    status and the decision-table row."""
    result = outcome.result
    keys = {r.record_id: r.key or r.record_id for r in result.records}
    lines: list[str] = []
    for v in sorted(result.verifications, key=lambda v: keys[v.record_id]):
        row = next((s.result for s in v.trace if s.step == "verdict"), "")
        best = v.best_match.work_cluster_id if v.best_match is not None else "-"
        lines.append(
            f"{keys[v.record_id]:<16} {v.verdict.value:<26} {v.retraction.status.value:<11} {best:<40} {row}"
        )
    return lines


def record() -> Path:
    """Run ``verify`` live and write the snapshot (needs ``CITEPROOF_LIVE=1``)."""
    if os.environ.get("CITEPROOF_LIVE") != "1":
        raise SystemExit("refusing to contact live registries: set CITEPROOF_LIVE=1")
    clock = SystemClock()
    runtime = Runtime(clock=clock, sleeper=clock, project_root=str(FIXTURE_DIR))
    outcome = run_pipeline(
        (BIB,), config=CiteProofConfig(), options=_options(RunMode.ONLINE), runtime=runtime
    )
    for line in summary(outcome):
        print(line)
    print(f"result_hash {outcome.result_hash}")
    bundle = SnapshotBundle.from_builder(outcome.wiring.builder, outcome.snapshot)
    return write_bundle(SNAPSHOT, bundle)


if __name__ == "__main__":  # pragma: no cover - manual recording entry point
    if sys.argv[1:] != ["record"]:
        raise SystemExit("usage: python -m tests.integration.verify_small.scenario record")
    print(record())
