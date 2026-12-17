"""HTTP transport abstraction (port). Providers talk ONLY to a :class:`Transport`.

Concrete transports:

* ``HttpxTransport``       (adapters.http) real network; the only network code path. It keeps
                            only allow-listed response headers (model.snapshot).
* ``RateLimitedTransport`` (adapters.http) per-provider gate; shares a ``GateState`` with
                            the retry layer so a 429/Retry-After pauses the whole provider.
* ``RetryingTransport``    (adapters.http) tenacity retry on 429/5xx/timeouts; every attempt
                            passes the gate; Retry-After above ``max_retry_after_s`` is not
                            waited for (the 429 is returned -> UNAVAILABLE(rate_limited)).
* ``CachingTransport``     (adapters.http) SQLite response cache keyed by request fingerprint.
* ``RecordingTransport``   (snapshot.recorder) records every outcome - response OR transport
                            error - as an :class:`~citeproof.model.snapshot.Exchange`.
* ``ReplayTransport``      (snapshot.replay) answers strictly from a snapshot: rebuilds the
                            HttpResponse or re-raises the recorded TransportError.
* :class:`MemoTransport`   (here) one outcome per fingerprint per run.
* :class:`PrivacyGuardTransport` (here) refuses requests whose queries the privacy policy
                            does not permit (raises PrivacyViolation: a planning bug).
* :class:`FixtureTransport` (here) in-memory recorded fixtures for tests.

Composition, outermost first (one stack per provider; 1.0 runs providers sequentially)::

    online : Memo(PrivacyGuard(Recording(Caching(Retrying(RateLimited(Httpx))))))
    offline: Memo(PrivacyGuard(Recording(Caching(OfflineTerminal))))  # miss -> TransportError(OFFLINE)
    replay : Memo(PrivacyGuard(Replay(snapshot)))   # miss -> NOT_IN_SNAPSHOT / strict error

Secrets (API keys, contact email) are NEVER part of :class:`HttpRequest` values. A request
only names a :class:`Credential` slot; ``HttpxTransport`` injects the value from user
configuration at send time. The request fingerprint, sanitized URL, exchanges and
evidence are therefore secret-free by construction.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Final, Literal, Protocol, runtime_checkable
from urllib.parse import unquote, urlencode, urlsplit

from pydantic import Field, model_validator

from citeproof.errors import PrivacyViolation
from citeproof.model.base import VOLATILE, CPModel, UtcDatetime, canonical_dumps, sha256_hex
from citeproof.model.enums import UnavailableReason
from citeproof.model.provider import OutboundQuery, PrivacyPolicy
from citeproof.model.snapshot import Exchange, filter_response_headers

__all__ = [
    "FIXTURE_TIME",
    "Credential",
    "FixtureAnswer",
    "FixtureTransport",
    "HttpRequest",
    "HttpResponse",
    "MemoTransport",
    "PrivacyGuardTransport",
    "Transport",
    "TransportError",
    "exchange_for_error",
    "exchange_for_response",
]

_SECRET_PARAM_NAMES = frozenset({"api_key", "apikey", "key", "mailto", "email", "token", "access_token"})
_SECRET_HEADER_NAMES = frozenset({"authorization", "x-api-key", "crossref-api-key", "cookie"})

#: Fixed timestamp used by test fixtures (VOLATILE everywhere, so it never affects hashes).
FIXTURE_TIME = datetime(2000, 1, 1, tzinfo=UTC)


class Credential(CPModel):
    """A slot the network transport fills from configuration (never stored in requests/evidence).

    The transport sends ``name`` only when ``slot`` is configured. A ``template`` without
    ``{value}`` is a fixed, public companion value sent only alongside that credential
    (PubMed's ``tool`` accompanies the contact email): like every credential it is outside
    the request fingerprint and the sanitized URL, so the recorded evidence is the same
    whether or not a credential is configured.
    """

    slot: Literal["api_key", "contact_email"]
    placement: Literal["header", "query"]
    name: str = Field(description="Header or query-parameter name, e.g. 'x-api-key', 'mailto'.")
    template: str = Field(default="{value}", description="e.g. 'Bearer {value}'.")

    @property
    def carries_secret(self) -> bool:
        """Whether the rendered value contains the configured secret (and must be redacted)."""
        return "{value}" in self.template


class HttpRequest(CPModel):
    """One request. ``queries`` is the privacy audit record of what this request sends: one
    OutboundQuery for a single lookup or search, several for a batch (OpenAlex
    ``filter=doi:a|b``, doi.org/ra comma lists). It is excluded from the fingerprint (the
    URL/params already encode it) but checked by :class:`PrivacyGuardTransport`."""

    provider: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    method: Literal["GET", "POST", "HEAD"] = "GET"
    url: str = Field(description="Scheme + host + path, WITHOUT query string.")
    params: tuple[tuple[str, str], ...] = ()
    headers: tuple[tuple[str, str], ...] = Field(default=(), description="Public headers only (e.g. Accept).")
    body: bytes | None = None
    credentials: tuple[Credential, ...] = ()
    timeout_s: float = Field(default=20.0, gt=0, le=300)
    queries: tuple[OutboundQuery, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _no_secrets(self) -> HttpRequest:
        parts = urlsplit(self.url)
        if parts.scheme != "https" or not parts.netloc or parts.query or parts.fragment:
            raise ValueError("url must be https://host/path without query or fragment")
        for k, _ in self.params:
            if k.lower() in _SECRET_PARAM_NAMES:
                raise ValueError(f"query parameter {k!r} is secret; declare a Credential instead")
        for k, _ in self.headers:
            if k.lower() in _SECRET_HEADER_NAMES or k.lower() == "user-agent":
                raise ValueError(f"header {k!r} is set by the transport / a Credential, not by providers")
        if any(q.provider != self.provider for q in self.queries):
            raise ValueError("every query of a request must name the request's provider")
        return self

    def sorted_params(self) -> tuple[tuple[str, str], ...]:
        return tuple(sorted(self.params))

    def sanitized_url(self) -> str:
        """The URL as recorded in evidence: sorted public params, no credentials."""
        q = urlencode(self.sorted_params())
        return f"{self.url}?{q}" if q else self.url

    def fingerprint(self) -> str:
        """SHA-256 over (provider, method, url, sorted params, sorted public headers, body hash)."""
        payload = {
            "provider": self.provider,
            "method": self.method,
            "url": self.url,
            "params": [list(p) for p in self.sorted_params()],
            "headers": [[k.lower(), v] for k, v in sorted(self.headers, key=lambda h: (h[0].lower(), h[1]))],
            "body_sha256": None if self.body is None else hashlib.sha256(self.body).hexdigest(),
        }
        return sha256_hex(canonical_dumps(payload))


class HttpResponse(CPModel):
    """A response as providers see it: ONLY allow-listed headers (identical live and on replay)."""

    request_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    status: int = Field(ge=100, le=599)
    headers: tuple[tuple[str, str], ...] = Field(
        default=(), description="Allow-listed (model.snapshot), lower-cased, sorted."
    )
    body: bytes = b""
    retrieved_at: UtcDatetime = Field(json_schema_extra=VOLATILE)
    elapsed_ms: int | None = Field(default=None, ge=0, json_schema_extra=VOLATILE)
    attempts: int = Field(default=1, ge=1, json_schema_extra=VOLATILE)
    from_cache: bool = Field(default=False, json_schema_extra=VOLATILE)
    stale: bool = Field(
        default=False,
        json_schema_extra=VOLATILE,
        description="Offline cache hit served past its TTL (copied to Exchange.stale).",
    )

    @model_validator(mode="after")
    def _normalized_headers(self) -> HttpResponse:
        if self.headers != filter_response_headers(self.headers):
            raise ValueError("response headers must be allow-listed, lower-cased and sorted")
        return self

    def header(self, name: str) -> str | None:
        name = name.lower()
        for k, v in self.headers:
            if k == name:
                return v
        return None

    def body_sha256(self) -> str:
        return hashlib.sha256(self.body).hexdigest()


class TransportError(Exception):
    """Raised when no HTTP response exists (timeout, DNS, offline miss, snapshot miss, run budget).

    Providers convert it to ``Outcome.UNAVAILABLE`` with :attr:`reason` and build HTTP
    evidence for it (``exchange_for_error``); it is never NOT_FOUND. ``retrieved_at`` is
    set by the raising transport from its injected clock (providers never read clocks).
    """

    def __init__(
        self, reason: UnavailableReason, message: str = "", *, retrieved_at: datetime = FIXTURE_TIME
    ) -> None:
        super().__init__(message or reason.value)
        self.reason = reason
        self.retrieved_at = retrieved_at


def exchange_for_response(request: HttpRequest, response: HttpResponse) -> Exchange:
    """The Exchange a recorder stores for ``response``; providers use its id in evidence."""
    return Exchange.build(
        request_fingerprint=request.fingerprint(),
        provider=request.provider,
        method=request.method,
        sanitized_url=request.sanitized_url(),
        status=response.status,
        response_headers=response.headers,
        body_sha256=response.body_sha256(),
        body_size=len(response.body),
        retrieved_at=response.retrieved_at,
        attempts=response.attempts,
        elapsed_ms=response.elapsed_ms,
        from_cache=response.from_cache,
        stale=response.stale,
    )


def exchange_for_error(request: HttpRequest, error: TransportError) -> Exchange:
    """The Exchange recorded for a transport-level failure (no response)."""
    return Exchange.build(
        request_fingerprint=request.fingerprint(),
        provider=request.provider,
        method=request.method,
        sanitized_url=request.sanitized_url(),
        transport_error=error.reason,
        retrieved_at=error.retrieved_at,
        attempts=0,
    )


@runtime_checkable
class Transport(Protocol):
    def send(self, request: HttpRequest) -> HttpResponse:
        """Perform or replay ``request``.

        Returns a response for any HTTP status; raises :class:`TransportError` when there is none.
        """
        ...


class MemoTransport:
    """One outcome per request fingerprint per run (ARCHITECTURE.md section 10 invariant).

    The first outcome for a fingerprint - a response of any status, or a TransportError -
    is returned for every later identical request in the same run. Without it, a 503
    followed by a 200 for the same DOI would make two records differ live, but not on
    replay (a snapshot holds one outcome per fingerprint). One instance per run and
    provider stack; not shared between threads.
    """

    def __init__(self, inner: Transport) -> None:
        self._inner = inner
        self._memo: dict[str, HttpResponse | TransportError] = {}

    def send(self, request: HttpRequest) -> HttpResponse:
        fp = request.fingerprint()
        if fp not in self._memo:
            try:
                self._memo[fp] = self._inner.send(request)
            except TransportError as err:
                self._memo[fp] = err
        hit = self._memo[fp]
        if isinstance(hit, TransportError):
            raise TransportError(hit.reason, str(hit), retrieved_at=hit.retrieved_at)
        return hit


#: Words (four or more letters) of free text a request may send beyond its declared queries:
#: query-syntax words such as ``title.search:`` or ``titles.title:``. Built-in providers use
#: at most two; prose (a manuscript paragraph, an abstract) has many more.
MAX_UNDECLARED_WORDS: Final = 3
_WORD_RE: Final = re.compile(r"[^\W\d_]{4,}")
_SPACE_RE: Final = re.compile(r"\s")


def _words(text: str) -> set[str]:
    decomposed = unicodedata.normalize("NFKD", text)
    folded = "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()
    return set(_WORD_RE.findall(folded))


def undeclared_words(request: HttpRequest) -> tuple[str, ...]:
    """Words of the free text a request sends (parameter values, URL path and body that
    contain white space) that occur in none of its declared queries (title, surnames, year,
    identifier), sorted. Constant parameters (``select`` lists, field names) contain no white
    space and are not free text."""
    allowed: set[str] = set()
    for q in request.queries:
        parts = [q.title or "", " ".join(q.author_surnames), q.provider]
        if q.identifier is not None:
            parts.append(q.identifier.value)
        for part in parts:
            allowed |= _words(part)
    texts = [v for _, v in request.params]
    texts.append(unquote(urlsplit(request.url).path))
    if request.body:
        texts.append(request.body.decode("utf-8", errors="replace"))
    found: set[str] = set()
    for text in texts:
        if _SPACE_RE.search(text):
            found |= _words(text) - allowed
    return tuple(sorted(found))


class PrivacyGuardTransport:
    """Last line of the privacy model: every query of every request must be permitted, and
    the free text the request actually sends must come from those queries (at most
    :data:`MAX_UNDECLARED_WORDS` query-syntax words besides). This also holds a plugin
    provider that declares a permitted query but puts other text on the wire."""

    def __init__(self, inner: Transport, policy: PrivacyPolicy) -> None:
        self._inner = inner
        self._policy = policy

    def send(self, request: HttpRequest) -> HttpResponse:
        for q in request.queries:
            problems = self._policy.violations(q)
            if problems:
                raise PrivacyViolation(f"{request.provider}: " + "; ".join(problems))
        extra = undeclared_words(request)
        if len(extra) > MAX_UNDECLARED_WORDS:
            raise PrivacyViolation(
                f"{request.provider}: the request sends free text that is not in its declared queries "
                f"({len(extra)} undeclared words)"
            )
        return self._inner.send(request)


FixtureAnswer = HttpResponse | UnavailableReason


class FixtureTransport:
    """Deterministic in-memory transport for tests: request fingerprint -> recorded answer(s).

    An answer is an :class:`HttpResponse` or an :class:`UnavailableReason` (raised as a
    TransportError, e.g. TIMEOUT). A sequence is consumed in order (the last answer
    repeats), which models retries and "503 then 200". Unknown requests raise
    ``TransportError(NOT_IN_SNAPSHOT)``; ``calls`` lists the fingerprints sent.
    """

    def __init__(self, fixtures: Mapping[str, FixtureAnswer | Sequence[FixtureAnswer]]) -> None:
        self._fixtures: dict[str, list[FixtureAnswer]] = {}
        for fp, ans in fixtures.items():
            answers: list[FixtureAnswer] = (
                [ans] if isinstance(ans, (HttpResponse, UnavailableReason)) else list(ans)
            )
            if not answers:
                raise ValueError(f"fixture {fp} has no answers")
            for a in answers:
                if isinstance(a, HttpResponse) and a.request_fingerprint != fp:
                    raise ValueError(f"fixture key {fp} does not match response.request_fingerprint")
            self._fixtures[fp] = answers
        self.calls: list[str] = []

    def send(self, request: HttpRequest) -> HttpResponse:
        fp = request.fingerprint()
        self.calls.append(fp)
        answers = self._fixtures.get(fp)
        if answers is None:
            raise TransportError(
                UnavailableReason.NOT_IN_SNAPSHOT, f"no fixture for {request.sanitized_url()}"
            )
        ans = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(ans, UnavailableReason):
            raise TransportError(ans)
        return ans
