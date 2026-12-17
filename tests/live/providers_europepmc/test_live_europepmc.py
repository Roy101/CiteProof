"""Live Europe PMC checks (``network`` marker; ``CITEPROOF_LIVE=1`` to run).

Tri-state invariants and mapped-path presence only, never volatile metadata. Requests go
through ``Memo(PrivacyGuard(Retrying(RateLimited(Httpx))))`` with the provider's own pacing
(no email) and at most one retry; three requests in total. Europe PMC intermittently answers
502/503 (observed while recording), which must give UNAVAILABLE and skips the check.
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
from citeproof.providers.europepmc import NOT_FOUND_RULE, EuropePmcProvider
from citeproof.providers.transport import MemoTransport, PrivacyGuardTransport

pytestmark = pytest.mark.network

_TRANSIENT = {
    UnavailableReason.RATE_LIMITED,
    UnavailableReason.SERVER_ERROR,
    UnavailableReason.TIMEOUT,
    UnavailableReason.NETWORK_ERROR,
}


@pytest.fixture(scope="module")
def provider() -> Iterator[EuropePmcProvider]:
    clock = SystemClock()
    http = HttpxTransport(clock=clock)
    ctx = ProviderContext(tool_version="0.1.0")
    policy = EuropePmcProvider(http, ctx).capabilities().rate_limit
    state = GateState("europepmc", policy.model_copy(update={"max_retries": 1, "max_retry_after_s": 10}))
    gated = RateLimitedTransport(http, state, clock=clock, sleeper=clock)
    stack = MemoTransport(
        PrivacyGuardTransport(RetryingTransport(gated, state, clock=clock, sleeper=clock), PrivacyPolicy())
    )
    yield EuropePmcProvider(stack, ctx)
    http.close()


def _skip_if_unavailable(call: ProviderCall) -> None:
    if call.result.outcome is Outcome.UNAVAILABLE:
        assert call.result.unavailable_reason in _TRANSIENT, call.result
        assert all(e.not_found_rule is None for e in call.evidence)
        pytest.skip(f"europepmc unavailable: {call.result.unavailable_reason}")


@pytest.mark.parametrize(
    ("id_type", "value"),
    [(IdentifierType.DOI, "10.1016/s0140-6736(97)11096-0"), (IdentifierType.PMCID, "PMC7255293")],
)
def test_known_identifiers_are_found_with_mapped_paths(
    provider: EuropePmcProvider, id_type: IdentifierType, value: str
) -> None:
    call = provider.lookup_by_id(Identifier(type=id_type, value=value))
    _skip_if_unavailable(call)
    assert call.result.outcome is Outcome.FOUND
    rec = call.result.records[0]
    assert getattr(rec.identifiers, id_type.value) == value
    paths = set(call.evidence[0].json_paths_used)
    assert "$.hitCount" in paths
    assert any(p.endswith(".pubTypeList.pubType[*]") for p in paths)
    assert rec.title and rec.authors and rec.issued is not None


def test_unregistered_doi_is_never_found(provider: EuropePmcProvider) -> None:
    call = provider.lookup_by_id(
        Identifier(type=IdentifierType.DOI, value="10.9999/citeproof-does-not-exist-0001")
    )
    _skip_if_unavailable(call)
    assert call.result.outcome is Outcome.NOT_FOUND
    assert call.evidence[0].not_found_rule == NOT_FOUND_RULE
