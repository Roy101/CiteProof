"""Fixtures shared by the multi-user tests."""

from __future__ import annotations

import datetime as dt

import pytest


@pytest.fixture
def next_day(monkeypatch: pytest.MonkeyPatch) -> None:
    """The public usage numbers read on the next UTC day, when today's counts are published."""
    monkeypatch.setattr(
        "citeproof.api.app._summary_now", lambda: dt.datetime.now(dt.UTC) + dt.timedelta(days=1)
    )
