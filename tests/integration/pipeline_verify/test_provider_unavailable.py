"""CP-ENG-007: an enabled provider that was unavailable is reported once per provider.

Positive: an offline run (every HTTP provider unavailable) and the recorded verify run, where
Semantic Scholar answered one lookup with HTTP 429. Negative: a run in which every provider
is disabled (a switched-off provider is not a failure), and the stage-finding helper on rows
without an unavailable outcome or refused by policy (disabled, privacy).
"""

from __future__ import annotations

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.config.models import CiteProofConfig, ProviderConfig, RunOptions
from citeproof.model.enums import Outcome, ProviderRole, RunMode, UnavailableReason, Verdict
from citeproof.model.verdict import ProviderCoverage, VerificationResult
from citeproof.pipeline.orchestrator import RunOutcome, Runtime, run_pipeline
from citeproof.pipeline.stages import verdict as verdict_stage
from tests.golden.verify_bib.scenario import AS_OF, BIB, GOLDEN_DIR, START, load_bundle, run_replay

pytestmark = [pytest.mark.integration, pytest.mark.slow]


def _run(config: CiteProofConfig) -> RunOutcome:
    clock = FakeClock(START)
    options = RunOptions(command="verify", mode=RunMode.OFFLINE, as_of=AS_OF, dry_run=True)
    runtime = Runtime(clock=clock, sleeper=clock, project_root=str(GOLDEN_DIR))
    return run_pipeline((BIB,), config=config, options=options, runtime=runtime)


def _eng7(outcome: RunOutcome) -> dict[str, str]:
    return {i.discriminator: i.message for i in outcome.result.issues if i.rule_id == "CP-ENG-007"}


def test_offline_run_reports_every_consulted_provider_once() -> None:
    outcome = _run(CiteProofConfig())
    found = _eng7(outcome)
    consulted = sorted(
        {
            c.provider
            for v in outcome.result.verifications
            for c in v.coverage
            if c.provider != "retraction_watch"
        }
    )
    assert sorted(found) == consulted
    assert found["crossref"] == "Provider unavailable: crossref for 37 of 37 entries (offline)."


def test_recorded_rate_limit_is_reported_for_that_provider_only() -> None:
    outcome = run_replay(load_bundle())
    assert _eng7(outcome) == {
        "semanticscholar": "Provider unavailable: semanticscholar for 1 of 11 entries (rate_limited)."
    }


def test_disabled_providers_are_not_reported() -> None:
    base = CiteProofConfig()
    config = base.model_copy(
        update={"providers": {name: ProviderConfig(enabled=False) for name in base.providers}}
    )
    outcome = _run(config)
    assert _eng7(outcome) == {}
    assert outcome.result.verifications  # the entries were still graded


def test_helper_is_empty_without_unavailable_rows() -> None:
    assert verdict_stage.provider_unavailable_findings(()) == {}


def _row(
    provider: str, outcome: Outcome, reason: UnavailableReason | None, requests: int
) -> ProviderCoverage:
    return ProviderCoverage(
        provider=provider,
        role=ProviderRole.SEARCH_REGISTRY,
        relevant_to_work_kind=True,
        outcome=outcome,
        unavailable_reason=reason,
        requests=requests,
    )


def _result(record_id: str, *rows: ProviderCoverage) -> VerificationResult:
    return VerificationResult(
        record_id=record_id, verdict=Verdict.UNRESOLVED, policy_version="1", coverage=rows
    )


def test_helper_counts_entries_and_ignores_policy_refusals() -> None:
    results = (
        _result(
            "a",
            _row("crossref", Outcome.UNAVAILABLE, UnavailableReason.TIMEOUT, 1),
            _row("openalex", Outcome.UNAVAILABLE, UnavailableReason.PRIVACY_BLOCKED, 0),
        ),
        _result(
            "b",
            _row("crossref", Outcome.FOUND, None, 1),
            _row("openalex", Outcome.FOUND, None, 1),
        ),
        _result("c", _row("crossref", Outcome.UNAVAILABLE, UnavailableReason.RATE_LIMITED, 1)),
        _result("d", _row("dblp", Outcome.UNAVAILABLE, UnavailableReason.DISABLED, 0)),
    )
    found = verdict_stage.provider_unavailable_findings(results)
    (crossref,) = found["engine.provider_unavailable"]
    assert crossref.discriminator == "crossref"
    assert crossref.message_args == {"detail": "crossref for 2 of 3 entries (rate_limited, timeout)"}
