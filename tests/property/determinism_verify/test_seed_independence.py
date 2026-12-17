"""The verify slice gives the same bytes in fresh interpreters under different hash seeds."""

from __future__ import annotations

import hashlib

import pytest

from tests.golden.verify_bib.scenario import EXPECTED
from tests.support.processes import DEFAULT_SEEDS, assert_seed_independent, run_callable

pytestmark = [pytest.mark.property, pytest.mark.slow]


def test_replay_is_independent_of_pythonhashseed() -> None:
    assert len(DEFAULT_SEEDS) >= 3
    runs = run_callable("tests.golden.verify_bib.scenario:replay_result_json", DEFAULT_SEEDS)
    digest = assert_seed_independent(runs)
    assert digest == hashlib.sha256(EXPECTED.read_bytes()).hexdigest()


def test_online_run_is_independent_of_pythonhashseed() -> None:
    runs = run_callable("tests.golden.verify_bib.scenario:online_result_json", DEFAULT_SEEDS)
    digest = assert_seed_independent(runs)
    assert digest == hashlib.sha256(EXPECTED.read_bytes()).hexdigest()
