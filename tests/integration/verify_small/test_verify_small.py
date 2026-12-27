"""End-to-end ``verify`` over a small real bibliography, replayed from its recorded snapshot."""

from __future__ import annotations

import pytest

from citeproof.model.enums import RetractionStatus
from citeproof.pipeline.orchestrator import RunOutcome
from tests.integration.verify_small.scenario import AS_OF, run_replay, summary

pytestmark = [pytest.mark.integration]

#: The verdict each entry reaches with the committed snapshot (reviewed after recording).
EXPECTED: dict[str, str] = {
    "devlin2018bert": "VERIFIED_WITH_CORRECTIONS",
    "novak2021quantum": "LIKELY_FABRICATED",
    "shannon1948": "VERIFIED_WITH_CORRECTIONS",
    # OpenAlex merges the arXiv preprint and the NeurIPS paper; DBLP's proceedings record
    # confirms the cited version (resolve.merged_work_version@1). The DBLP search was added to
    # the snapshot on 2026-12-26, every other answer reused from the 2026-12-12 recording.
    "vaswani2017": "VERIFIED",
    "wakefield1998": "VERIFIED",
    "watson1953": "VERIFIED",
}


@pytest.fixture(scope="module")
def outcome() -> RunOutcome:
    return run_replay()


def test_verdicts(outcome: RunOutcome) -> None:
    keys = {r.record_id: r.key for r in outcome.result.records}
    got = {keys[v.record_id]: v.verdict.value for v in outcome.result.verifications}
    assert got == EXPECTED, "\n".join(summary(outcome))


def test_retracted_paper_is_flagged(outcome: RunOutcome) -> None:
    keys = {r.record_id: r.key for r in outcome.result.records}
    status = {keys[v.record_id]: v.retraction.status for v in outcome.result.verifications}
    assert status["wakefield1998"] is RetractionStatus.RETRACTED


def test_replay_is_deterministic(outcome: RunOutcome) -> None:
    again = run_replay()
    assert again.result_hash == outcome.result_hash
    assert again.result.canonical_json() == outcome.result.canonical_json()
    assert outcome.manifest.as_of_date == AS_OF
