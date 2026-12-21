"""Root conftest : loads the CiteProof pytest plugin and pytester.

Markers, the ``CITEPROOF_LIVE`` / ``CITEPROOF_BENCH`` / ``CITEPROOF_REQUIRE_ENGINES`` /
``CITEPROOF_UPDATE_GOLDEN`` switches and the hypothesis profiles are implemented in
:mod:`tests.support.pytest_plugin` (see its docstring and CONTRIBUTING.md, "Test tiers").
"""

from __future__ import annotations

pytest_plugins = ("pytester", "tests.support.pytest_plugin")


from collections.abc import Iterator  # noqa: E402

import pytest  # noqa: E402

from citeproof.adapters.http.ratelimit import share_pacing_across_runs  # noqa: E402


@pytest.fixture(autouse=True)
def _pacing_per_run() -> Iterator[None]:
    """A hosted server made by one test shares registry pacing process-wide: end that after
    each test, so later tests pace each run on its own again (the default)."""
    yield
    share_pacing_across_runs(False)
