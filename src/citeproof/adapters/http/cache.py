"""CachingTransport over the SQLite cache store: key = request fingerprint; TTLs per category
(retraction short TTL, negative TTL); offline mode = cache only.

Composition (ARCHITECTURE.md section 9)::

    online : Memo(PrivacyGuard(Recording(Caching(Retrying(RateLimited(Httpx))))))
    offline: Memo(PrivacyGuard(Recording(Caching(OfflineTerminal))))

* **What is cached.** Responses only, chosen by a classifier (``(request, response) ->
  category | None``). :func:`default_cache_category` caches 2xx answers (``metadata``, or
  ``retraction`` for the providers whose answers feed retraction status: Crossref works,
  OpenAlex) and the documented not-found statuses 400/404/410 (``negative``). It never
  caches 202, 3xx, 401, 403, 429, 5xx, other 4xx, anti-bot pages (:func:`looks_like_anti_bot`)
  or transport errors (timeouts, network errors, offline misses, budgets), so an
  UNAVAILABLE answer is never served from the cache. Wiring may pass a stricter
  provider-aware classifier (for example one that also refuses 200 answers the provider
  maps to ``UNAVAILABLE(unexpected_response)``).
* **TTLs** (online only) come from :class:`~citeproof.config.models.CacheConfig` via
  :func:`~citeproof.adapters.storage.cache_store.ttl_for`.
* **Offline** mode ignores TTLs: any cached answer is used; one served past its TTL has
  ``stale=True`` (VOLATILE, copied to ``Exchange.stale`` by the recorder). A miss reaches
  :class:`OfflineTerminal`, which raises ``TransportError(OFFLINE)``.
* **Hits** are returned as first received, with ``from_cache=True`` and the original
  ``retrieved_at``; the recorder above still records them in the run's snapshot.
* **Per-id slices** of batch answers: :meth:`CachingTransport.store_slices` caches, for
  each id of a batch, a synthetic per-id request (built by the provider/wiring, e.g. the
  singleton form of the request) with the id's part of the answer, linked to the batch
  exchange (``parent_exchange_id``). Adding one DOI to a ``.bib`` then does not miss the
  cache for every other id; a later ``send`` of a slice request is a plain cache hit. With a
  ``slicer`` (wiring passes ``providers.doi_ra.batch_slices`` for doi.org/ra) every fresh
  batch answer is sliced and stored this way automatically.
* **Probe.** :meth:`CachingTransport.has_response` says whether a request would be answered
  from the cache (it is the :class:`~citeproof.providers.base.ResponseProbe` of the stack);
  doi.org/ra uses it to ask only for the DOIs without a stored slice (FR-042).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from citeproof.adapters.clock import Clock
from citeproof.adapters.storage.cache_store import CacheCategory, CacheStore, ttl_for
from citeproof.config.models import CacheConfig
from citeproof.model.enums import UnavailableReason
from citeproof.providers.transport import (
    HttpRequest,
    HttpResponse,
    Transport,
    TransportError,
    exchange_for_response,
)

__all__ = [
    "ANTI_BOT_MARKERS",
    "NEGATIVE_STATUSES",
    "RETRACTION_PROVIDERS",
    "BatchSlicer",
    "CacheClassifier",
    "CachingTransport",
    "OfflineTerminal",
    "default_cache_category",
    "looks_like_anti_bot",
]

CacheClassifier = Callable[[HttpRequest, HttpResponse], CacheCategory | None]
#: Splits a batch answer into per-id ``(singleton request, body)`` slices.
BatchSlicer = Callable[[HttpRequest, HttpResponse], Sequence[tuple[HttpRequest, bytes]]]

#: Providers whose answers feed retraction status (short ``retraction_ttl_days``).
RETRACTION_PROVIDERS: frozenset[str] = frozenset({"crossref", "openalex"})
#: Statuses providers document as "no such record" (VERIFICATION_PROTOCOL.md section 6).
NEGATIVE_STATUSES: frozenset[int] = frozenset({400, 404, 410})
#: Lower-case markers of bot-challenge interstitials (DBLP Anubis, Cloudflare), research note 04.
ANTI_BOT_MARKERS: tuple[bytes, ...] = (
    b"anubis",
    b"making sure you're not a bot",
    b"making sure you&#39;re not a bot",
    b"cf-chl",
    b"challenge-platform",
    b"just a moment...",
)
_SNIFF_BYTES = 65536


def looks_like_anti_bot(response: HttpResponse) -> bool:
    """True for 202 answers and HTML pages carrying a known bot-challenge marker."""
    if response.status == 202:
        return True
    ctype = (response.header("content-type") or "").lower()
    head = response.body[:_SNIFF_BYTES].lower()
    is_html = "html" in ctype or head.lstrip().startswith((b"<!doctype html", b"<html"))
    return is_html and any(m in head for m in ANTI_BOT_MARKERS)


def default_cache_category(request: HttpRequest, response: HttpResponse) -> CacheCategory | None:
    """The cache category of ``response``, or None if it must not be cached."""
    if looks_like_anti_bot(response):
        return None
    if response.status in NEGATIVE_STATUSES:
        return "negative"
    if 200 <= response.status < 300:
        return "retraction" if request.provider in RETRACTION_PROVIDERS else "metadata"
    return None


class OfflineTerminal:
    """Innermost transport of offline mode: nothing is ever sent."""

    def __init__(self, *, clock: Clock) -> None:
        self._clock = clock

    def send(self, request: HttpRequest) -> HttpResponse:
        raise TransportError(
            UnavailableReason.OFFLINE,
            f"{request.provider}: offline and not cached",
            retrieved_at=self._clock.now(),
        )


class CachingTransport:
    """SQLite response cache keyed by request fingerprint."""

    def __init__(
        self,
        inner: Transport,
        store: CacheStore,
        config: CacheConfig,
        *,
        offline: bool,
        classify: CacheClassifier = default_cache_category,
        slicer: BatchSlicer | None = None,
    ) -> None:
        self._inner = inner
        self._store = store
        self._config = config
        self._offline = offline
        self._classify = classify
        self._slicer = slicer
        self.hits = 0
        self.misses = 0
        self.stored = 0

    @property
    def offline(self) -> bool:
        return self._offline

    def has_response(self, request: HttpRequest) -> bool:
        """True when :meth:`send` would answer ``request`` from the cache (no network)."""
        return self._store.lookup(request.fingerprint(), offline=self._offline) is not None

    def send(self, request: HttpRequest) -> HttpResponse:
        fp = request.fingerprint()
        hit = self._store.lookup(fp, offline=self._offline)
        if hit is not None:
            self.hits += 1
            response = hit.to_response()
            if hit.stale:
                response = response.model_copy(update={"stale": True})
            return response
        self.misses += 1
        response = self._inner.send(request)  # TransportError propagates: never cached
        if response.request_fingerprint != fp:
            raise ValueError("inner transport answered a different request fingerprint")
        if not response.from_cache:
            stored = self._put(request, response, parent_exchange_id=None)
            if stored and self._slicer is not None and len(request.queries) > 1:
                self.store_slices(request, response, self._slicer(request, response))
        return response

    def store_slices(
        self,
        parent: HttpRequest,
        response: HttpResponse,
        slices: Sequence[tuple[HttpRequest, bytes]],
    ) -> int:
        """Cache per-id slices of the batch answer ``response`` to ``parent``.

        Each ``(slice_request, body)`` is stored as a response with the batch answer's
        status, headers and ``retrieved_at`` and the slice body, linked to the batch
        exchange. Returns the number of slices stored (0 if the batch answer itself is not
        cacheable). Slice requests must name the batch's provider.
        """
        if self._offline or response.request_fingerprint != parent.fingerprint():
            return 0
        if self._classify(parent, response) is None:
            return 0
        parent_exchange = exchange_for_response(parent, response)
        self._store.evidence.record_exchange(parent_exchange, response.body)
        n = 0
        for req, body in sorted(slices, key=lambda s: s[0].fingerprint()):
            if req.provider != parent.provider:
                raise ValueError("a batch slice must name the batch's provider")
            part = HttpResponse(
                request_fingerprint=req.fingerprint(),
                status=response.status,
                headers=response.headers,
                body=body,
                retrieved_at=response.retrieved_at,
                elapsed_ms=response.elapsed_ms,
                attempts=response.attempts,
            )
            if self._put(req, part, parent_exchange_id=parent_exchange.exchange_id):
                n += 1
        return n

    def _put(self, request: HttpRequest, response: HttpResponse, *, parent_exchange_id: str | None) -> bool:
        if self._offline:
            return False
        category = self._classify(request, response)
        if category is None:
            return False
        stored = self._store.put(
            exchange_for_response(request, response),
            response.body,
            category=category,
            ttl=ttl_for(self._config, category),
            parent_exchange_id=parent_exchange_id,
        )
        if stored:
            self.stored += 1
        return stored
