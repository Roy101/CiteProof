"""The paste-safety tests pin the reading engine with every style read in full; the shipped
DOI-only cap has its own tests (``test_doi_only_styles.py``)."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from tests.support.full_reading import full_reading


@pytest.fixture(autouse=True)
def _full_reading(request: pytest.FixtureRequest) -> Iterator[None]:
    """Each test reads lists in full (see :mod:`tests.support.full_reading`), except the tests of
    the shipped DOI-only cap itself."""
    if request.module.__name__.endswith("test_doi_only_styles"):
        yield
        return
    with full_reading():
        yield
