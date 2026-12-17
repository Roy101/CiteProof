"""Live PubMed E-utilities checks (``network`` marker; ``CITEPROOF_LIVE=1`` to run).

Tri-state invariants and mapped-path presence only, never volatile metadata. Requests go
through ``Memo(PrivacyGuard(Retrying(RateLimited(Httpx))))`` with the provider's own pacing
(keyless, no email, no tool) and at most one retry; two requests in total.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from citeproof.adapters.clock import SystemClock
from citeproof.adapters.http.httpx_transport import HttpxTransport
from citeproof.adapters.http.ratelimit import GateState, RateLimitedTransport
from citeproof.adapters.http.retry import RetryingTransport
from citeproof.model.enums import IdentifierType, Outcome, UnavailableReason
from citeproof.model.identifiers import Identifier
from citeproof.model.provider import PrivacyPolicy
from citeproof.providers.base import ProviderCall, ProviderContext
from citeproof.providers.pubmed import NOT_FOUND_RULE, PubMedProvider
from citeproof.providers.transport import MemoTransport, PrivacyGuardTransport

pytestmark = pytest.mark.network

_TRANSIENT = {
    UnavailableReason.RATE_LIMITED,
    UnavailableReason.SERVER_ERROR,
    UnavailableReason.TIMEOUT,
    UnavailableReason.NETWORK_ERROR,
}


@pytest.fixture(scope="module")
def provider() -> Iterator[PubMedProvider]:
    clock = SystemClock()
    http = HttpxTransport(clock=clock)
    ctx = ProviderContext(tool_version="0.1.0")
    policy = PubMedProvider(http, ctx).capabilities().rate_limit
    state = GateState("pubmed", policy.model_copy(update={"max_retries": 1, "max_retry_after_s": 10}))
    gated = RateLimitedTransport(http, state, clock=clock, sleeper=clock)
    stack = MemoTransport(
        PrivacyGuardTransport(RetryingTransport(gated, state, clock=clock, sleeper=clock), PrivacyPolicy())
    )
    yield PubMedProvider(stack, ctx)
    http.close()


def _skip_if_unavailable(call: ProviderCall) -> None:
    if call.result.outcome is Outcome.UNAVAILABLE:
        assert call.result.unavailable_reason in _TRANSIENT, call.result
        assert all(e.not_found_rule is None for e in call.evidence)
        pytest.skip(f"pubmed unavailable: {call.result.unavailable_reason}")


def test_known_pmid_is_found_with_mapped_paths(provider: PubMedProvider) -> None:
    call = provider.lookup_by_id(Identifier(type=IdentifierType.PMID, value="9500320"))
    for ev in call.evidence:
        assert ev.sanitized_url is not None
        assert "email" not in ev.sanitized_url and "tool=" not in ev.sanitized_url
    _skip_if_unavailable(call)
    assert call.result.outcome is Outcome.FOUND
    (rec,) = call.result.records
    assert rec.identifiers.pmid == "9500320"
    paths = set(call.evidence[0].json_paths_used)
    assert {"$.result.9500320.uid", "$.result.9500320.title", "$.result.9500320.pubtype[*]"} <= paths
    assert rec.title and rec.authors and rec.issued is not None


def test_unassigned_pmid_is_never_found(provider: PubMedProvider) -> None:
    call = provider.lookup_by_id(Identifier(type=IdentifierType.PMID, value="99999999"))
    _skip_if_unavailable(call)
    assert call.result.outcome is Outcome.NOT_FOUND
    assert call.evidence[0].not_found_rule == NOT_FOUND_RULE
