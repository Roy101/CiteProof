"""A polite, caching HTTP fetcher for pool sourcing.

* A generic User-Agent and no contact e-mail address (none is configured for sourcing).
* A fixed minimum interval per host (the documented public limits, or slower).
* No retry loops: a failed request is recorded as failed and the item is skipped. A later
  sourcing run may try again, but a run never retries until it "succeeds".
* Every response body is cached under the raw-source directory by the SHA-256 of its URL, so
  a re-run of the sourcing step reads the same bytes; the cache index records each URL,
  status and body SHA-256.

The raw-source directory lives outside the repository. Downloaded bodies are untrusted data:
they are parsed with lxml (no network access, no entity expansion beyond the parser defaults)
or ``json``, never executed.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import time
from dataclasses import dataclass
from typing import Final

import httpx

__all__ = ["USER_AGENT", "FetchResult", "Fetcher"]

USER_AGENT: Final = "citeproof-bench/0.1 (benchmark corpus sourcing)"

#: Minimum seconds between two requests to the same host.
HOST_INTERVALS: Final[dict[str, float]] = {
    "api.crossref.org": 0.6,
    "api.datacite.org": 0.5,
    "eutils.ncbi.nlm.nih.gov": 0.5,
    "export.arxiv.org": 3.5,
    "doi.org": 0.5,
    "www.rfc-editor.org": 1.0,
    "www2.census.gov": 1.0,
}
_DEFAULT_INTERVAL: Final = 1.0


@dataclass(frozen=True)
class FetchResult:
    url: str
    status: int
    body: bytes
    from_cache: bool
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and self.status == 200


class Fetcher:
    """Cached GET requests with per-host pacing."""

    def __init__(
        self,
        cache_dir: pathlib.Path,
        *,
        timeout: float = 60.0,
        offline: bool = False,
        intervals: dict[str, float] | None = None,
    ) -> None:
        self.cache_dir = cache_dir
        #: Per-host minimum intervals of this fetcher (slower than the defaults, never faster).
        self.intervals = {
            h: max(v, HOST_INTERVALS.get(h, _DEFAULT_INTERVAL)) for h, v in (intervals or {}).items()
        }
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.offline = offline
        self._client: httpx.Client | None = None
        self._timeout = timeout
        self._last: dict[str, float] = {}
        self.requests = 0
        self.failures: list[tuple[str, str]] = []

    def _key(self, url: str) -> str:
        return hashlib.sha256(url.encode("utf-8")).hexdigest()

    def _client_(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(
                headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"},
                timeout=self._timeout,
                follow_redirects=False,
            )
        return self._client

    def _pace(self, host: str) -> None:
        interval = self.intervals.get(host, HOST_INTERVALS.get(host, _DEFAULT_INTERVAL))
        last = self._last.get(host)
        now = time.monotonic()
        if last is not None and now - last < interval:
            time.sleep(interval - (now - last))
        self._last[host] = time.monotonic()

    def get(self, url: str) -> FetchResult:
        key = self._key(url)
        body_path = self.cache_dir / f"{key}.body"
        meta_path = self.cache_dir / f"{key}.json"
        if meta_path.exists():
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            body = body_path.read_bytes() if body_path.exists() else b""
            return FetchResult(url, int(meta["status"]), body, True, meta.get("error"))
        if self.offline:
            return FetchResult(url, 0, b"", False, "offline")
        host = httpx.URL(url).host
        self._pace(host)
        self.requests += 1
        error: str | None = None
        try:
            response = self._client_().get(url)
            status = response.status_code
            body = response.content
            if status != 200:
                error = f"http {status}"
        except httpx.HTTPError as exc:
            status = 0
            body = b""
            error = type(exc).__name__
        if error is not None:
            self.failures.append((url, error))
        # Transient failures are not cached, so a later sourcing run may try once more.
        if status in (200, 404, 410):
            body_path.write_bytes(body)
            meta_path.write_text(
                json.dumps(
                    {
                        "url": url,
                        "status": status,
                        "sha256": hashlib.sha256(body).hexdigest(),
                        "error": error,
                    },
                    sort_keys=True,
                ),
                encoding="utf-8",
            )
        return FetchResult(url, status, body, False, error)

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None
