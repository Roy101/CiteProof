"""The browser tests skip without a bundle, and fail when the browser edition is required."""

from __future__ import annotations

import pytest

from tests.browser.support import browser_required, skip_or_fail


@pytest.mark.parametrize(
    ("env", "required"),
    [
        ({}, False),
        ({"CITEPROOF_REQUIRE_BROWSER": "1"}, True),
        ({"CITEPROOF_REQUIRE_ENGINES": "1"}, True),
        ({"CITEPROOF_REQUIRE_BROWSER": "0"}, False),
    ],
)
def test_skip_or_fail(monkeypatch: pytest.MonkeyPatch, env: dict[str, str], required: bool) -> None:
    monkeypatch.delenv("CITEPROOF_REQUIRE_BROWSER", raising=False)
    monkeypatch.delenv("CITEPROOF_REQUIRE_ENGINES", raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert browser_required() is required
    expected = pytest.fail.Exception if required else pytest.skip.Exception
    with pytest.raises(expected, match="no bundle"):
        skip_or_fail("no bundle")
