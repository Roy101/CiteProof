"""Shared provider conformance suite over the recorded doi.org/ra fixtures."""

from __future__ import annotations

from pathlib import Path

from citeproof.providers.base import ProviderContext
from citeproof.providers.doi_ra import DoiRaResolver
from citeproof.providers.transport import Transport
from tests.support.provider_conformance import ProviderConformanceSuite

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "http" / "doi_ra"


class TestDoiRaConformance(ProviderConformanceSuite):
    fixture_dir = FIXTURES

    def make_provider(self, transport: Transport) -> DoiRaResolver:
        return DoiRaResolver(transport, ProviderContext(tool_version="0.1.0"))
