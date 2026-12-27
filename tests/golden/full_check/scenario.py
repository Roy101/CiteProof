"""The ``full_check`` golden scenario: the full ``check`` pipeline over a PDF + ``.tex`` + ``.bib``
project, replayed, with every report format.

Inputs are the project of the ``extract_pdf_tex`` scenario (``tests/golden/extract_pdf_tex/
project``: ``paper.pdf``, ``paper.tex``, ``refs.bib``). Files next to this module:

* ``snapshot.cpsnap``: the evidence snapshot of one ``check`` run over the project with
  ``as_of`` 2026-12-11 and the default configuration. It holds the registry exchanges and the
  sandboxed ``plain.bst`` rendering. Rebuild it with ``.venv/bin/python -m
  tests.golden.full_check.scenario record`` (see ``NOTE.md``).
* ``expected/``: every file the report stage writes for the replay (rewritten by
  ``CITEPROOF_UPDATE_GOLDEN=1``).
"""

from __future__ import annotations

import hashlib
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from citeproof.adapters.clock import FakeClock
from citeproof.adapters.storage.project_store import ProjectStore
from citeproof.config.models import CiteProofConfig, ReportConfig, RunOptions
from citeproof.model.base import canonical_dumps, stable_jsonable
from citeproof.model.enums import RunMode
from citeproof.pipeline import wiring
from citeproof.pipeline.orchestrator import RunOutcome, Runtime, run_pipeline
from citeproof.pipeline.wiring import ReplayInput
from citeproof.snapshot.bundle import SnapshotBundle, read_bundle, write_bundle
from citeproof.snapshot.replay import ReplayTransport
from tests.golden.extract_pdf_tex import scenario as source_scenario

__all__ = [
    "AS_OF",
    "EXPECTED_DIR",
    "GOLDEN_DIR",
    "PATHS",
    "PROJECT",
    "SNAPSHOT",
    "START",
    "config",
    "load_bundle",
    "output_digest",
    "record",
    "run_replay",
]

GOLDEN_DIR = Path(__file__).resolve().parent
PROJECT = source_scenario.PROJECT
PATHS = source_scenario.PATHS
SNAPSHOT = GOLDEN_DIR / "snapshot.cpsnap"
EXPECTED_DIR = GOLDEN_DIR / "expected"
AS_OF = "2026-12-11"
START = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)


def config(*, output_dir: str = "citeproof-out") -> CiteProofConfig:
    """The default configuration with every report format selected."""
    return CiteProofConfig(report=ReportConfig(formats=("all",), output_dir=output_dir))


def load_bundle() -> SnapshotBundle:
    return read_bundle(SNAPSHOT)


def run_replay(
    bundle: SnapshotBundle | None = None,
    *,
    root: Path = PROJECT,
    dry_run: bool = True,
    cfg: CiteProofConfig | None = None,
    project_store: ProjectStore | None = None,
    user_conn: sqlite3.Connection | None = None,
    no_store: bool = False,
) -> RunOutcome:
    """Replay the committed snapshot over the project (strict: every request was recorded)."""
    b = bundle if bundle is not None else load_bundle()
    options = RunOptions(
        command="check",
        mode=RunMode.REPLAY,
        snapshot=b.manifest.snapshot_id,
        strict_replay=True,
        as_of=AS_OF,
        dry_run=dry_run,
        no_store=no_store,
    )
    clock = FakeClock(START)
    runtime = Runtime(
        clock=clock,
        sleeper=clock,
        project_root=str(root),
        replay=ReplayInput(manifest=b.manifest, source=b),
        project_store=project_store,
        user_conn=user_conn,
    )
    return run_pipeline(PATHS, config=cfg or config(), options=options, runtime=runtime)


def output_digest() -> bytes:
    """``result_hash`` and the SHA-256 of every report file of the replay, VOLATILE fields of the
    report excluded (the target of the two-process, three-seed determinism test)."""
    outcome = run_replay()
    lines = [f"result_hash {outcome.result_hash}"]
    lines.append(
        "report_stable " + hashlib.sha256(canonical_dumps(stable_jsonable(outcome.report))).hexdigest()
    )
    lines.extend(f"{hashlib.sha256(data).hexdigest()} {name}" for name, data in outcome.outputs.items())
    return ("\n".join(lines) + "\n").encode("utf-8")


def record() -> Path:
    """Rebuild ``snapshot.cpsnap``: a ``check`` run whose registry answers come from the
    ``extract_pdf_tex`` snapshot (the recorded live responses, unmodified) and whose style is
    rendered by the local bibtex in the sandbox; the run's own snapshot is then written. The run
    sends its requests as the version that made the source recording did (DBLP's request names
    the version), so that every request finds its recorded answer."""
    source = source_scenario.load_bundle()
    clock = FakeClock(START)
    options = RunOptions(command="check", mode=RunMode.ONLINE, as_of=AS_OF, dry_run=True)
    runtime = Runtime(
        clock=clock,
        sleeper=clock,
        project_root=str(PROJECT),
        network=ReplayTransport(source, strict=True),
    )
    with mock.patch.object(wiring, "__version__", source.manifest.tool_version):
        outcome = run_pipeline(PATHS, config=config(), options=options, runtime=runtime)
    if not outcome.result.renders or outcome.manifest.style is None:
        raise SystemExit("the style was not rendered: bibtex and the sandbox are needed to record")
    bundle = SnapshotBundle.from_builder(outcome.wiring.builder, outcome.snapshot)
    return write_bundle(SNAPSHOT, bundle)


if __name__ == "__main__":  # pragma: no cover - manual recording entry point
    if sys.argv[1:] != ["record"]:
        raise SystemExit("usage: python -m tests.golden.full_check.scenario record")
    print(record())
