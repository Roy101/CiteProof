"""Live doi.org/ra checks (``network`` marker; opt-in with ``CITEPROOF_LIVE=1``).

Tri-state invariants only: one batch request with a Crossref DOI, a DataCite DOI and an
unregistered DOI. Run with ``CITEPROOF_LIVE=1 .venv/bin/pytest -m network tests/live/providers_doi_ra``.
"""

from __future__ import annotations

import pytest

from citeproof.adapters.clock import SystemClock
from citeproof.adapters.http.httpx_transport import HttpxTransport
from citeproof.adapters.http.ratelimit import GateState, RateLimitedTransport
from citeproof.model.enums import Outcome
from citeproof.model.provider import PrivacyPolicy
from citeproof.providers.base import ProviderContext
from citeproof.providers.doi_ra import NOT_FOUND_RULE, DoiRaResolver
from citeproof.providers.transport import MemoTransport, PrivacyGuardTransport

pytestmark = pytest.mark.network


def test_batch_resolution() -> None:
    clock = SystemClock()
    http = HttpxTransport(clock=clock)
    ctx = ProviderContext(tool_version="0.1.0")
    caps = DoiRaResolver(http, ctx).capabilities()
    gated = RateLimitedTransport(http, GateState("doi_ra", caps.rate_limit), clock=clock, sleeper=clock)
    resolver = DoiRaResolver(MemoTransport(PrivacyGuardTransport(gated, PrivacyPolicy())), ctx)
    dois = ("10.9999/doesnotexist.xyz", "10.1038/nature14539", "10.48550/arxiv.1706.03762")
    results, evidence = resolver.resolve(dois)
    assert [r.doi for r in results] == list(dois)
    assert len({e.exchange_id for e in evidence}) == 1  # one batch request
    if all(r.outcome is not Outcome.UNAVAILABLE for r in results):
        assert [r.outcome for r in results] == [Outcome.NOT_FOUND, Outcome.FOUND, Outcome.FOUND]
        assert results[1].agency and results[2].agency
        by_id = {e.evidence_id: e for e in evidence}
        assert by_id[results[0].evidence_id or ""].not_found_rule == NOT_FOUND_RULE
    else:
        # an outage or block is UNAVAILABLE for the whole batch, never NOT_FOUND
        assert all(r.outcome is Outcome.UNAVAILABLE for r in results)
