"""The ``verify_bib`` golden scenario: inputs, the committed snapshot and how to run it.

Files next to this module:

* ``refs.bib``: 40 entries; together they reach every row of the verdict decision table
  (VERIFICATION_PROTOCOL.md section 7.1). ``EXPECTED_VERDICTS`` lists the verdict of each key.
* ``snapshot.cpsnap``: the evidence snapshot of one live ``verify`` run over ``refs.bib``
  with ``as_of`` 2026-12-11 and the default configuration (no contact email, no API keys,
  generic User-Agent). It is re-recorded with ``CITEPROOF_LIVE=1 .venv/bin/python -m
  tests.golden.verify_bib.scenario record`` (see ``NOTE.md``).
* ``expected/result.json``: the canonical JSON of the ``AnalysisResult`` that a replay of the
  snapshot produces (rewritten by ``CITEPROOF_UPDATE_GOLDEN=1``).

The functions here are shared by the golden test, the integration tests and the
two-process determinism test (:func:`replay_result_json` runs in a fresh interpreter).
"""

from __future__ import annotations

import os
import sys
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from citeproof.adapters.clock import Clock, FakeClock, Sleeper, SystemClock
from citeproof.config.models import CiteProofConfig, RunOptions
from citeproof.model.enums import RunMode
from citeproof.pipeline import wiring
from citeproof.pipeline.orchestrator import RunOutcome, Runtime, run_pipeline
from citeproof.pipeline.wiring import ReplayInput
from citeproof.providers.transport import FixtureAnswer, FixtureTransport, HttpResponse
from citeproof.snapshot.bundle import SnapshotBundle, read_bundle, write_bundle

__all__ = [
    "AS_OF",
    "BIB",
    "EXPECTED",
    "EXPECTED_VERDICTS",
    "GOLDEN_DIR",
    "SNAPSHOT",
    "START",
    "as_recorded",
    "fixture_transport",
    "load_bundle",
    "online_result_json",
    "record",
    "replay_result_json",
    "run_online",
    "run_replay",
]

GOLDEN_DIR = Path(__file__).resolve().parent
BIB = "refs.bib"
SNAPSHOT = GOLDEN_DIR / "snapshot.cpsnap"
EXPECTED = GOLDEN_DIR / "expected" / "result.json"
AS_OF = "2026-12-11"
START = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)

#: The verdict each entry of refs.bib reaches with the committed snapshot.
EXPECTED_VERDICTS: dict[str, str] = {
    "lecun2015deep": "VERIFIED",
    "he2016resnet": "VERIFIED",
    "wakefield1998": "VERIFIED",
    "silver2016go": "VERIFIED",
    "vaswani2017arxiv": "VERIFIED_WITH_CORRECTIONS",
    "hochreiter1997lstm": "VERIFIED",
    "watson1953": "VERIFIED",
    "shannon1948": "VERIFIED",
    "devlin2019bert": "VERIFIED",
    "kingma2014adam": "VERIFIED_WITH_CORRECTIONS",
    "lecun2015nopages": "VERIFIED_WITH_CORRECTIONS",
    "silver2016pages": "VERIFIED_WITH_CORRECTIONS",
    "hochreiter1997nodoi": "VERIFIED_WITH_CORRECTIONS",
    "vaswani2017short": "METADATA_MISMATCH",
    "lecun2015science": "METADATA_MISMATCH",
    "deeplearning2015wrongdoi": "ID_POINTS_ELSEWHERE",
    "conflict2015": "IDENTIFIER_CONFLICT",
    "hybrid2016go": "HYBRID_SUSPECTED",
    "ren2015faster": "AMBIGUOUS",
    "fabricated2019doi": "LIKELY_FABRICATED",
    "fabricated2024arxiv": "LIKELY_FABRICATED",
    "unverified2021": "UNVERIFIED",
    "unverified2010book": "UNVERIFIED",
    "elsewhere2018pmid": "ID_POINTS_ELSEWHERE",
    "notchecked": "NOT_CHECKED",
    "lancet2010retraction": "VERIFIED_WITH_CORRECTIONS",
    "he2016arxivform": "VERIFIED_WITH_CORRECTIONS",
    "goodfellow2014gan": "VERIFIED_WITH_CORRECTIONS",
    "pedregosa2011sklearn": "VERIFIED",
    "shannon1948year": "VERIFIED_WITH_CORRECTIONS",
    "fabricated2020doi": "LIKELY_FABRICATED",
    "conflict2url": "IDENTIFIER_CONFLICT",
    "thesis2005": "UNVERIFIED",
    "nocheck2": "NOT_CHECKED",
    "krizhevsky2017imagenet": "VERIFIED",
    "unresolved2019notitle": "UNRESOLVED",
    "wakefield1998noauthors": "VERIFIED_WITH_CORRECTIONS",
    "hybrid2017attention": "UNVERIFIED",
    "yearfuture": "UNVERIFIED",
    "breiman2001forests": "VERIFIED",
}


def load_bundle() -> SnapshotBundle:
    return read_bundle(SNAPSHOT)


def _options(mode: RunMode, *, snapshot: str | None = None) -> RunOptions:
    return RunOptions(
        command="verify",
        mode=mode,
        snapshot=snapshot,
        as_of=AS_OF,
        dry_run=True,
    )


def run_replay(
    bundle: SnapshotBundle | None = None,
    *,
    root: Path = GOLDEN_DIR,
    config: CiteProofConfig | None = None,
    strict: bool = True,
) -> RunOutcome:
    """Replay the committed snapshot over ``refs.bib`` (no network code path exists)."""
    b = bundle if bundle is not None else load_bundle()
    options = _options(RunMode.REPLAY, snapshot=b.manifest.snapshot_id).model_copy(
        update={"strict_replay": strict}
    )
    clock = FakeClock(START)
    runtime = Runtime(
        clock=clock,
        sleeper=clock,
        project_root=str(root),
        replay=ReplayInput(manifest=b.manifest, source=b),
    )
    return run_pipeline((BIB,), config=config or CiteProofConfig(), options=options, runtime=runtime)


def fixture_transport(bundle: SnapshotBundle) -> FixtureTransport:
    """A live-transport stand-in that answers every recorded request exactly as recorded."""
    answers: dict[str, FixtureAnswer] = {}
    for exchange in bundle.exchanges.values():
        fp = exchange.request_fingerprint
        if exchange.transport_error is not None:
            answers[fp] = exchange.transport_error
            continue
        assert exchange.status is not None and exchange.body_sha256 is not None
        answers[fp] = HttpResponse(
            request_fingerprint=fp,
            status=exchange.status,
            headers=exchange.response_headers,
            body=bundle.blob(exchange.body_sha256),
            retrieved_at=exchange.retrieved_at,
        )
    return FixtureTransport(answers)


def as_recorded() -> AbstractContextManager[object]:
    """Online runs inside it send their requests as the version that made the recording did.

    A request can name the version (DBLP's ``app=CiteProof_<major.minor>``), so an online run
    of a newer version would not find its recorded answer in :func:`fixture_transport`."""
    return mock.patch.object(wiring, "__version__", load_bundle().manifest.tool_version)


def run_online(
    network: object,
    *,
    root: Path = GOLDEN_DIR,
    config: CiteProofConfig | None = None,
    clock: Clock | None = None,
    sleeper: Sleeper | None = None,
    self_check: bool = False,
) -> RunOutcome:
    """An online run whose network layer is ``network`` (a FixtureTransport in tests)."""
    fake = FakeClock(START)
    options = _options(RunMode.ONLINE).model_copy(update={"self_check": self_check})
    runtime = Runtime(
        clock=clock or fake,
        sleeper=sleeper or fake,
        project_root=str(root),
        network=network,
    )
    with as_recorded():
        return run_pipeline((BIB,), config=config or CiteProofConfig(), options=options, runtime=runtime)


def replay_result_json() -> bytes:
    """Canonical JSON of the replayed result (target of the two-process determinism test)."""
    return run_replay().result.canonical_json()


def online_result_json() -> bytes:
    """Canonical JSON of an online run whose network answers from the committed recording."""
    return run_online(fixture_transport(load_bundle())).result.canonical_json()


def record() -> Path:
    """Re-record ``snapshot.cpsnap`` from the live registries (needs ``CITEPROOF_LIVE=1``)."""
    if os.environ.get("CITEPROOF_LIVE") != "1":
        raise SystemExit("refusing to contact live registries: set CITEPROOF_LIVE=1")
    clock = SystemClock()
    options = _options(RunMode.ONLINE)
    runtime = Runtime(clock=clock, sleeper=clock, project_root=str(GOLDEN_DIR))
    outcome = run_pipeline((BIB,), config=CiteProofConfig(), options=options, runtime=runtime)
    bundle = SnapshotBundle.from_builder(outcome.wiring.builder, outcome.snapshot)
    return write_bundle(SNAPSHOT, bundle)


if __name__ == "__main__":  # pragma: no cover - manual recording entry point
    if sys.argv[1:] != ["record"]:
        raise SystemExit("usage: python -m tests.golden.verify_bib.scenario record")
    print(record())
