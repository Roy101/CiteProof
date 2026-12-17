"""Shared setup of the browser-edition tests (see ``tests.browser.support`` for skipping)."""

from __future__ import annotations

import pytest


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "browser: drives the built browser edition in headless Chrome (skips without a bundle)"
    )
