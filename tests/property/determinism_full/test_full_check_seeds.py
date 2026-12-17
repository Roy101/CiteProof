"""The full ``check`` and every report file are the same in fresh interpreters under different
hash seeds, and the same as in this process (VOLATILE report fields excluded)."""

from __future__ import annotations

import hashlib

import pytest

from tests.golden.full_check.scenario import output_digest
from tests.support.processes import DEFAULT_SEEDS, assert_seed_independent, run_callable

pytestmark = [pytest.mark.property, pytest.mark.slow]


def test_full_check_exports_are_independent_of_pythonhashseed() -> None:
    assert len(DEFAULT_SEEDS) >= 3
    runs = run_callable("tests.golden.full_check.scenario:output_digest", DEFAULT_SEEDS)
    digest = assert_seed_independent(runs)
    here = output_digest()
    assert digest == hashlib.sha256(here).hexdigest()
    lines = here.decode("utf-8").splitlines()
    assert lines[0].startswith("result_hash ")
    names = [line.split(" ", 1)[1] for line in lines[2:]]
    for expected in ("report.json", "report.sarif", "report.html", "changes.diff", "suggestions.json"):
        assert expected in names
