"""Shared fixtures: the compiled vendored SARIF schema."""

from __future__ import annotations

import pytest

from citeproof.adapters.data import read_bytes
from citeproof.report.sarif_validate import SCHEMA_RESOURCE, SarifSchema


@pytest.fixture(scope="session")
def sarif_schema() -> SarifSchema:
    return SarifSchema.from_bytes(read_bytes(SCHEMA_RESOURCE))
