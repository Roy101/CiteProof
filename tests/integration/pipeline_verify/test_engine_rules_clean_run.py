"""Negative fixtures for the engine-diagnostic rules: a replayed run without suppression
directives, suppression records, stored approvals, deprecated rule ids or rendering differences
evaluates CP-ENG-001..006 and raises none of them."""

from __future__ import annotations

import pytest

from citeproof.pipeline.orchestrator import RunOutcome
from tests.golden.verify_bib.scenario import load_bundle, run_replay

pytestmark = [pytest.mark.integration, pytest.mark.slow]

CLEAN_ENGINE_RULES = tuple(f"CP-ENG-00{n}" for n in range(1, 7))


@pytest.fixture(scope="module")
def replayed() -> RunOutcome:
    return run_replay(load_bundle())


@pytest.mark.parametrize("rule_id", CLEAN_ENGINE_RULES)
def test_engine_rule_is_evaluated_and_silent_on_a_clean_run(replayed: RunOutcome, rule_id: str) -> None:
    assert [i for i in replayed.result.issues if i.rule_id == rule_id] == []
    (row,) = [a for a in replayed.result.rule_applicability if a.rule_id == rule_id]
    assert row.evaluated >= 1
    assert row.findings == 0
