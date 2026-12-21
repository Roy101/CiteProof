"""The ``paste_check`` golden scenario: the full ``check`` pipeline over a pasted APA reference
list (``project/refs.txt``), replayed, with the report formats a pasted list is read in.

* ``project/refs.txt``: :data:`tests.support.paste_world.PASTE_LIST`, a numbered list with one
  reference of each kind the reference list outputs handle (unchanged, a DOI of another work,
  a wrong year, wrong pages, a missing DOI, a reference no registry knows, an unreadable line);
* ``snapshot.cpsnap``: the evidence snapshot of one ``check`` run over the project with
  ``as_of`` 2026-12-12. The registry answers come from :class:`tests.support.paste_world.PasteWorld`
  (a fixed table of works under the unassigned DOI prefix 10.9999; nothing is contacted). The
  corrected list patches the user's text, so no style rendering is recorded. Rebuild it with
  ``python -m tests.golden.paste_check.scenario record`` (see ``NOTE.md``);
* ``expected/``: every file the report stage writes for the replay (rewritten by
  ``CITEPROOF_UPDATE_GOLDEN=1``).
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path

from citeproof.adapters.clock import FakeClock
from citeproof.config.models import CiteProofConfig, ProviderConfig, ReportConfig, RunOptions
from citeproof.model.enums import RunMode
from citeproof.pipeline.orchestrator import RunOutcome, Runtime, run_pipeline
from citeproof.pipeline.wiring import ReplayInput
from citeproof.snapshot.bundle import SnapshotBundle, read_bundle, write_bundle
from tests.support.full_reading import full_reading
from tests.support.paste_world import PasteWorld

__all__ = [
    "AS_OF",
    "EXPECTED_DIR",
    "FORMATS",
    "PATHS",
    "PROJECT",
    "SNAPSHOT",
    "config",
    "load_bundle",
    "record",
    "run_replay",
]

GOLDEN_DIR = Path(__file__).resolve().parent
PROJECT = GOLDEN_DIR / "project"
PATHS = ("refs.txt",)
SNAPSHOT = GOLDEN_DIR / "snapshot.cpsnap"
EXPECTED_DIR = GOLDEN_DIR / "expected"
AS_OF = "2026-12-12"
START = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
#: The registries of the scenario (the fake world answers these three).
PROVIDERS = frozenset({"crossref", "openalex", "doi_ra"})
FORMATS = ("json", "csv", "sarif", "html", "reflist")


def config() -> CiteProofConfig:
    """The default configuration with the three registries of the world and the formats above."""
    base = CiteProofConfig()
    return base.model_copy(
        update={
            "providers": {name: ProviderConfig(enabled=name in PROVIDERS) for name in base.providers},
            "report": ReportConfig(formats=FORMATS, output_dir="citeproof-out"),
        }
    )


def load_bundle() -> SnapshotBundle:
    return read_bundle(SNAPSHOT)


def run_replay(bundle: SnapshotBundle | None = None, *, cfg: CiteProofConfig | None = None) -> RunOutcome:
    """Replay the committed snapshot over the project (strict: every request was recorded).

    The list is read in full (:func:`tests.support.full_reading.full_reading`): the golden pins the
    reading and corrected-list engine, not the 0.2.0 cap that checks pasted lists by DOI only."""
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
        clock=clock,
        sleeper=clock,
        project_root=str(PROJECT),
        replay=ReplayInput(manifest=b.manifest, source=b),
    )
    with full_reading():
        return run_pipeline(PATHS, config=cfg or config(), options=options, runtime=runtime)


def record() -> Path:
    """Rebuild ``snapshot.cpsnap``: a ``check`` run against :class:`PasteWorld`; the run's own
    snapshot is written."""
    clock = FakeClock(START)
    options = RunOptions(command="check", mode=RunMode.ONLINE, as_of=AS_OF, dry_run=True)
    runtime = Runtime(clock=clock, sleeper=clock, project_root=str(PROJECT), network=PasteWorld())
    with full_reading():
        outcome = run_pipeline(PATHS, config=config(), options=options, runtime=runtime)
    bundle = SnapshotBundle.from_builder(outcome.wiring.builder, outcome.snapshot)
    return write_bundle(SNAPSHOT, bundle)


if __name__ == "__main__":  # pragma: no cover - manual recording entry point
    if sys.argv[1:] != ["record"]:
        raise SystemExit("usage: python -m tests.golden.paste_check.scenario record")
    print(record())
