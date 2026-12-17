"""Golden ``verify_bib``: replaying the committed snapshot reproduces the committed result bytes."""

from __future__ import annotations

import pytest

from citeproof.model.enums import Verdict
from citeproof.pipeline.orchestrator import RunOutcome
from tests.golden.verify_bib.scenario import (
    AS_OF,
    EXPECTED,
    EXPECTED_VERDICTS,
    load_bundle,
    run_replay,
)
from tests.support.golden import assert_golden

pytestmark = [pytest.mark.golden, pytest.mark.integration, pytest.mark.slow]


@pytest.fixture(scope="module")
def outcome() -> RunOutcome:
    return run_replay()


def test_result_is_byte_identical_to_golden(outcome: RunOutcome) -> None:
    assert_golden(outcome.result.canonical_json(), EXPECTED)


def test_every_verdict_row_is_covered(outcome: RunOutcome) -> None:
    keys = {r.record_id: r.key for r in outcome.result.records}
    got = {keys[v.record_id]: v.verdict.value for v in outcome.result.verifications}
    assert got == EXPECTED_VERDICTS
    assert len(got) == 40
    assert {Verdict(v) for v in got.values()} == set(Verdict)


def test_manifest_records_replay_inputs(outcome: RunOutcome) -> None:
    bundle = load_bundle()
    manifest = outcome.manifest
    assert manifest.command == "verify"
    assert manifest.as_of_date == AS_OF
    assert manifest.snapshot_id == bundle.manifest.snapshot_id
    assert manifest.stages_run == ("ingest", "parse", "normalize", "retrieve", "resolve", "verdict", "rules")
    assert manifest.result_hash == outcome.result_hash
    assert bundle.manifest.as_of_date == AS_OF


def test_snapshot_carries_no_credentials() -> None:
    bundle = load_bundle()
    for exchange in bundle.exchanges.values():
        url = exchange.sanitized_url.lower()
        for marker in ("mailto=", "email=", "api_key=", "api-key", "token="):
            assert marker not in url, exchange.sanitized_url
    for sha in bundle.blobs:
        assert b"@example" not in bundle.blob(sha)
