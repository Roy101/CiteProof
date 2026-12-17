"""Live smoke test of the full online transport stack (``network`` marker, opt-in).

One polite request per provider host through
``Memo(PrivacyGuard(Recording(Caching(Retrying(RateLimited(Httpx))))))``. It checks what
the stack guarantees regardless of the registry's answer: the exact CiteProof User-Agent
(no email) went out, no credential was sent (none is configured), and the response
reaching providers carries only lower-cased, sorted, allow-listed headers. Run with
``CITEPROOF_LIVE=1 .venv/bin/pytest -m network tests/live/transport``.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from citeproof.adapters.clock import SystemClock
from citeproof.adapters.http.cache import CachingTransport
from citeproof.adapters.http.httpx_transport import USER_AGENT, HttpxTransport
from citeproof.adapters.http.ratelimit import GateState, RateLimitedTransport
from citeproof.adapters.http.retry import RetryingTransport
from citeproof.adapters.storage.cache_store import CacheStore
from citeproof.adapters.storage.sqlite import USER_STORE_SCHEMA, open_database
from citeproof.config.models import CacheConfig
from citeproof.model.enums import IdentifierType, RetrievalMode, UnavailableReason
from citeproof.model.identifiers import Identifier
from citeproof.model.provider import OutboundQuery, PrivacyPolicy
from citeproof.model.snapshot import filter_response_headers
from citeproof.providers.base import RateLimitPolicy
from citeproof.providers.transport import (
    HttpRequest,
    MemoTransport,
    PrivacyGuardTransport,
    TransportError,
)
from citeproof.snapshot.recorder import RecordingTransport, SnapshotBuilder

pytestmark = pytest.mark.network

DOI = "10.1038/nature14539"
_ACCEPT_JSON = (("accept", "application/json"),)


def _q(provider: str, id_type: IdentifierType, value: str) -> OutboundQuery:
    return OutboundQuery(
        provider=provider,
        mode=RetrievalMode.IDENTIFIER_LOOKUP,
        identifier=Identifier(type=id_type, value=value),
    )


#: provider -> (url, params, headers, query, min_interval_ms) - one polite request each.
CASES: dict[str, tuple[str, tuple[tuple[str, str], ...], tuple[tuple[str, str], ...], OutboundQuery, int]] = {
    "doi_ra": (f"https://doi.org/ra/{DOI}", (), _ACCEPT_JSON, _q("doi_ra", IdentifierType.DOI, DOI), 500),
    "crossref": (
        f"https://api.crossref.org/works/{DOI}",
        (),
        _ACCEPT_JSON,
        _q("crossref", IdentifierType.DOI, DOI),
        1000,
    ),
    "datacite": (
        "https://api.datacite.org/dois/10.48550/arxiv.1706.03762",
        (),
        _ACCEPT_JSON,
        _q("datacite", IdentifierType.DOI, "10.48550/arxiv.1706.03762"),
        1000,
    ),
    "openalex": (
        f"https://api.openalex.org/works/doi:{DOI}",
        (("select", "id,display_name"),),
        _ACCEPT_JSON,
        _q("openalex", IdentifierType.DOI, DOI),
        200,
    ),
    "dblp": (
        "https://dblp.org/search/publ/api",
        (("app", "CiteProof_0.1"), ("format", "json"), ("h", "1"), ("q", "Attention is all you need")),
        _ACCEPT_JSON,
        _q("dblp", IdentifierType.DOI, DOI),
        1500,
    ),
    "arxiv": (
        "https://export.arxiv.org/api/query",
        (("id_list", "1706.03762"),),
        (),
        _q("arxiv", IdentifierType.ARXIV, "1706.03762"),
        3000,
    ),
    "semanticscholar": (
        f"https://api.semanticscholar.org/graph/v1/paper/DOI:{DOI}",
        (("fields", "title"),),
        _ACCEPT_JSON,
        _q("semanticscholar", IdentifierType.DOI, DOI),
        3000,
    ),
    "pubmed": (
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi",
        (("db", "pubmed"), ("id", "26017442"), ("retmode", "json")),
        _ACCEPT_JSON,
        _q("pubmed", IdentifierType.PMID, "26017442"),
        400,
    ),
    "europepmc": (
        "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
        (("format", "json"), ("pageSize", "1"), ("query", f'DOI:"{DOI}"')),
        _ACCEPT_JSON,
        _q("europepmc", IdentifierType.DOI, DOI),
        1000,
    ),
}


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    c = open_database(tmp_path / "store.sqlite", USER_STORE_SCHEMA)
    yield c
    c.close()


@pytest.mark.parametrize("provider", sorted(CASES))
def test_one_polite_request_through_the_full_stack(provider: str, conn: sqlite3.Connection) -> None:
    url, params, headers, query, interval = CASES[provider]
    sent: list[httpx.Request] = []
    clock = SystemClock()
    with httpx.Client(event_hooks={"request": [sent.append]}) as client:
        http = HttpxTransport(clock=clock, client=client)
        state = GateState(
            provider, RateLimitPolicy(min_interval_ms=interval, max_retries=1, max_retry_after_s=10)
        )
        gated = RateLimitedTransport(http, state, clock=clock, sleeper=clock)
        retrying = RetryingTransport(gated, state, clock=clock, sleeper=clock)
        caching = CachingTransport(retrying, CacheStore(conn, clock=clock), CacheConfig(), offline=False)
        sink = SnapshotBuilder()
        stack = MemoTransport(PrivacyGuardTransport(RecordingTransport(caching, sink), PrivacyPolicy()))
        req = HttpRequest(provider=provider, url=url, params=params, headers=headers, queries=(query,))
        try:
            resp = stack.send(req)
        except TransportError as err:
            if err.reason in (UnavailableReason.NETWORK_ERROR, UnavailableReason.TIMEOUT):
                pytest.skip(f"{provider} unreachable: {err.reason.value}")
            raise
    assert sent, "nothing was sent"
    for r in sent:
        assert r.headers["user-agent"] == USER_AGENT
        assert "@" not in r.headers["user-agent"]
        assert "mailto" not in r.url.params and "api_key" not in r.url.params
        assert "x-api-key" not in r.headers and "authorization" not in r.headers
    assert resp.headers == filter_response_headers(resp.headers)
    assert all(k == k.lower() for k, _ in resp.headers)
    assert resp.header("set-cookie") is None and resp.header("server") is None
    assert resp.request_fingerprint == req.fingerprint()
    (ex,) = sink.exchanges.values()
    assert ex.status == resp.status and ex.response_headers == resp.headers
