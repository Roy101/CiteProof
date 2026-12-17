"""Shared provider conformance suite over the recorded Crossref fixtures."""

from __future__ import annotations

from pathlib import Path

from citeproof.providers.base import ProviderContext
from citeproof.providers.crossref import CrossrefProvider
from citeproof.providers.transport import Transport
from tests.support.provider_conformance import ProviderConformanceSuite

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "http" / "crossref"


class TestCrossrefConformance(ProviderConformanceSuite):
    fixture_dir = FIXTURES

    def make_provider(self, transport: Transport) -> CrossrefProvider:
        return CrossrefProvider(transport, ProviderContext(tool_version="0.1.0"))
