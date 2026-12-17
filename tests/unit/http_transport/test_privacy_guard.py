"""The privacy guard checks what a request sends, not only what it declares."""

from __future__ import annotations

from pathlib import Path

import pytest

from citeproof.errors import PrivacyViolation
from citeproof.model.enums import Confidence, IdentifierType, RetrievalMode
from citeproof.model.identifiers import Identifier
from citeproof.model.provider import OutboundQuery, PrivacyPolicy
from citeproof.providers.transport import (
    MAX_UNDECLARED_WORDS,
    FixtureTransport,
    HttpRequest,
    PrivacyGuardTransport,
    undeclared_words,
)
from tests.support.http_fixtures import load_cases

FIXTURES = Path(__file__).parents[2] / "fixtures" / "http"
DOI_Q = OutboundQuery(
    provider="crossref",
    mode=RetrievalMode.IDENTIFIER_LOOKUP,
    identifier=Identifier(type=IdentifierType.DOI, value="10.1000/x"),
)
TITLE_Q = OutboundQuery(
    provider="crossref",
    mode=RetrievalMode.SEARCH,
    title="Attention is all you need",
    title_confidence=Confidence.HIGH,
    author_surnames=("Vaswani", "Shazeer"),
    year=2017,
)


def _send(request: HttpRequest) -> list[str]:
    fixture = FixtureTransport({})
    with pytest.raises(PrivacyViolation, match="free text that is not in its declared queries"):
        PrivacyGuardTransport(fixture, PrivacyPolicy()).send(request)
    return fixture.calls


def test_declared_lookup_carrying_manuscript_text_is_refused() -> None:
    req = HttpRequest(
        provider="crossref",
        url="https://api.example.org/x",
        params=(("query", "full secret manuscript paragraph ..."),),
        queries=(DOI_Q,),
    )
    assert undeclared_words(req) == ("full", "manuscript", "paragraph", "secret")
    assert _send(req) == []  # nothing reached the wire
    body = HttpRequest(
        provider="crossref",
        method="POST",
        url="https://api.example.org/x",
        body=b'{"text": "we propose a novel method for private inference"}',
        queries=(DOI_Q,),
    )
    assert _send(body) == []


def test_search_text_made_of_the_declared_query_passes() -> None:
    req = HttpRequest(
        provider="crossref",
        url="https://api.crossref.org/works",
        params=(
            ("query.bibliographic", "Attention is all you need Vaswani Shazeer 2017"),
            ("select", "DOI,ISBN,ISSN,author,container-title,issued,title,type,volume"),
        ),
        queries=(TITLE_Q,),
    )
    assert undeclared_words(req) == ()


def test_every_recorded_provider_request_passes_the_guard() -> None:
    """The built-in providers stay well inside the allowance (at most two syntax words)."""
    worst = 0
    for provider_dir in sorted(p for p in FIXTURES.iterdir() if p.is_dir() and not p.name.startswith("_")):
        for case in load_cases(provider_dir):
            for exchange in case.exchanges:
                worst = max(worst, len(undeclared_words(exchange.recorded.request)))
    assert worst < MAX_UNDECLARED_WORDS
