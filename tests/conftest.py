"""Root conftest : loads the CiteProof pytest plugin and pytester.

Markers, the ``CITEPROOF_LIVE`` / ``CITEPROOF_BENCH`` / ``CITEPROOF_REQUIRE_ENGINES`` /
``CITEPROOF_UPDATE_GOLDEN`` switches and the hypothesis profiles are implemented in
:mod:`tests.support.pytest_plugin` (see its docstring and CONTRIBUTING.md, "Test tiers").
"""

from __future__ import annotations

pytest_plugins = ("pytester", "tests.support.pytest_plugin")
