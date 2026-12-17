"""The ``extract_pdf_tex`` golden scenario: a PDF + ``.tex`` + ``.bib`` project, replayed.

Files next to this module:

* ``project/paper.tex``, ``project/refs.bib``: a short manuscript citing four real works
  (plain.bst, no hyperref) and a bibliography of five entries, one of them uncited.
* ``project/paper.pdf``: the PDF built from them (see ``NOTE.md``).
* ``snapshot.cpsnap``: the evidence snapshot of one live run over the project with ``as_of``
  2026-12-11 and the default configuration. Re-record with ``CITEPROOF_LIVE=1 .venv/bin/python
  -m tests.golden.extract_pdf_tex.scenario record``.
* ``expected/result.json``: the canonical JSON of the ``AnalysisResult`` of the replay
  (rewritten by ``CITEPROOF_UPDATE_GOLDEN=1``).

The run covers every stage that reads, aligns and verifies the inputs:
:data:`STAGES` (``check`` without the duplicate, consistency, render, correction, statistics
and report stages, which this release does not provide yet).
"""

from __future__ import annotations

import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from citeproof.adapters.clock import FakeClock, SystemClock
from citeproof.config.models import CiteProofConfig, RunOptions
from citeproof.model.enums import RunMode
from citeproof.pipeline.orchestrator import RunOutcome, Runtime, _Pipeline
from citeproof.pipeline.wiring import ReplayInput
from citeproof.snapshot.bundle import SnapshotBundle, read_bundle, write_bundle

__all__ = [
    "AS_OF",
    "EXPECTED",
    "GOLDEN_DIR",
    "PATHS",
    "PROJECT",
    "SNAPSHOT",
    "STAGES",
    "load_bundle",
    "record",
    "replay_result_json",
    "run_replay",
]

GOLDEN_DIR = Path(__file__).resolve().parent
PROJECT = GOLDEN_DIR / "project"
PATHS = ("paper.pdf", "paper.tex", "refs.bib")
SNAPSHOT = GOLDEN_DIR / "snapshot.cpsnap"
EXPECTED = GOLDEN_DIR / "expected" / "result.json"
AS_OF = "2026-12-11"
START = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)
STAGES = ("ingest", "parse", "normalize", "align", "retrieve", "resolve", "verdict", "rules")


def load_bundle() -> SnapshotBundle:
    return read_bundle(SNAPSHOT)


def _run(options: RunOptions, runtime: Runtime) -> RunOutcome:
    pipeline = _Pipeline(PATHS, CiteProofConfig(), options, runtime)
    pipeline.stages = STAGES
    return pipeline.run()


def run_replay(bundle: SnapshotBundle | None = None, *, root: Path = PROJECT) -> RunOutcome:
    """Replay the committed snapshot over the project (strict: every request was recorded)."""
    b = bundle if bundle is not None else load_bundle()
    options = RunOptions(
        command="check",
        mode=RunMode.REPLAY,
        snapshot=b.manifest.snapshot_id,
        strict_replay=True,
        as_of=AS_OF,
        dry_run=True,
    )
    clock = FakeClock(START)
    runtime = Runtime(
        clock=clock, sleeper=clock, project_root=str(root), replay=ReplayInput(manifest=b.manifest, source=b)
    )
    return _run(options, runtime)


def replay_result_json() -> bytes:
    """Canonical JSON of the replayed result (target of the two-process determinism test)."""
    return run_replay().result.canonical_json()


def record() -> Path:
    """Re-record ``snapshot.cpsnap`` from the live registries (needs ``CITEPROOF_LIVE=1``)."""
    if os.environ.get("CITEPROOF_LIVE") != "1":
        raise SystemExit("refusing to contact live registries: set CITEPROOF_LIVE=1")
    clock = SystemClock()
    options = RunOptions(command="check", mode=RunMode.ONLINE, as_of=AS_OF, dry_run=True)
    runtime = Runtime(clock=clock, sleeper=clock, project_root=str(PROJECT))
    outcome = _run(options, runtime)
    bundle = SnapshotBundle.from_builder(outcome.wiring.builder, outcome.snapshot)
    return write_bundle(SNAPSHOT, bundle)


if __name__ == "__main__":  # pragma: no cover - manual recording entry point
    if sys.argv[1:] != ["record"]:
        raise SystemExit("usage: python -m tests.golden.extract_pdf_tex.scenario record")
    print(record())
