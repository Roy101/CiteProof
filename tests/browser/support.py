"""Skip or fail: without a built bundle (``CITEPROOF_BROWSER_BUNDLE``) or a Chrome binary the
browser tests skip; with ``CITEPROOF_REQUIRE_BROWSER=1`` or ``CITEPROOF_REQUIRE_ENGINES=1`` they
fail instead, so a CI job that means to test the browser edition can never pass without it."""

from __future__ import annotations

import os
from typing import NoReturn

import pytest


def browser_required() -> bool:
    """True when a missing bundle or browser must fail the run."""
    return "1" in (os.environ.get("CITEPROOF_REQUIRE_BROWSER"), os.environ.get("CITEPROOF_REQUIRE_ENGINES"))


def skip_or_fail(reason: str) -> NoReturn:
    """Skip the test, or fail it when the browser edition is required."""
    if browser_required():
        pytest.fail(f"required for the browser edition tests: {reason}", pytrace=False)
    pytest.skip(reason)
