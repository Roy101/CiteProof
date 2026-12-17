"""Download of a pinned Zenodo record through the Zenodo REST API.

``GET https://zenodo.org/api/records/<id>`` gives the record metadata (version, licence,
file list); ``GET .../files/<name>/content`` gives each file. Requests are made one at a
time with a fixed pause between them, a generic User-Agent and no contact details, and are
never retried: a failed request is reported as unavailable with the HTTP status or error
class. Files already present in the source folder with the pinned SHA-256 are not
downloaded again. The downloaded bytes are untrusted data; they are only hashed and parsed.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import httpx

from citeproof_bench.external.pins import PinnedRecord

__all__ = [
    "PAUSE_SECONDS",
    "USER_AGENT",
    "ZENODO_API",
    "FetchedSource",
    "SourceUnavailable",
    "fetch_record",
]

ZENODO_API: Final = "https://zenodo.org/api/records"
USER_AGENT: Final = "citeproof-bench"
#: Pause before every request after the first (Zenodo allows 60 requests a minute for guests).
PAUSE_SECONDS: Final = 2.0
_TIMEOUT: Final = httpx.Timeout(30.0, connect=10.0)
_MAX_BYTES: Final = 16 * 1024 * 1024
RECORD_FILE: Final = "record.json"
FILES_DIR: Final = "files"


class SourceUnavailable(Exception):
    """A request failed (network error, timeout or a non-200 status); never retried."""

    def __init__(self, url: str, reason: str) -> None:
        self.url = url
        self.reason = reason
        super().__init__(f"{url}: {reason}")


@dataclass(frozen=True, slots=True)
class FetchedSource:
    """The record metadata and the file bytes, plus which files came from the local copy."""

    record: dict[str, Any]
    files: dict[str, bytes]
    reused: tuple[str, ...]
    requests: int


def _get(client: httpx.Client, url: str) -> bytes:
    try:
        with client.stream("GET", url) as response:
            if response.status_code != 200:
                raise SourceUnavailable(url, f"HTTP {response.status_code}")
            chunks: list[bytes] = []
            total = 0
            for chunk in response.iter_bytes():
                total += len(chunk)
                if total > _MAX_BYTES:
                    raise SourceUnavailable(url, f"response larger than {_MAX_BYTES} bytes")
                chunks.append(chunk)
            return b"".join(chunks)
    except httpx.TimeoutException:
        raise SourceUnavailable(url, "timeout") from None
    except httpx.HTTPError as exc:
        raise SourceUnavailable(url, type(exc).__name__) from None


def fetch_record(
    pin: PinnedRecord,
    source_dir: Path,
    *,
    client: httpx.Client | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> FetchedSource:
    """Fetch the record metadata and every pinned file of ``pin`` into ``source_dir``.

    The record metadata is always fetched again (the licence is checked on every run). A
    file is downloaded only when ``source_dir/files/<name>`` is absent or its SHA-256 differs
    from the pin; downloaded bytes are written whatever their hash, so a mismatch can be
    inspected, and the caller compares them with the pins."""
    own = client is None
    http = client or httpx.Client(
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        timeout=_TIMEOUT,
        follow_redirects=True,
    )
    requests = 0
    try:
        record_url = f"{ZENODO_API}/{pin.record_id}"
        record_bytes = _get(http, record_url)
        requests += 1
        try:
            record = json.loads(record_bytes)
        except ValueError:
            raise SourceUnavailable(record_url, "the response is not JSON") from None
        if not isinstance(record, dict):
            raise SourceUnavailable(record_url, "the response is not a JSON object")
        files_dir = source_dir / FILES_DIR
        files_dir.mkdir(parents=True, exist_ok=True)
        (source_dir / RECORD_FILE).write_bytes(record_bytes)
        files: dict[str, bytes] = {}
        reused: list[str] = []
        for pinned in pin.files:
            local = files_dir / pinned.name
            if local.is_file():
                data = local.read_bytes()
                if hashlib.sha256(data).hexdigest() == pinned.sha256:
                    files[pinned.name] = data
                    reused.append(pinned.name)
                    continue
            sleep(PAUSE_SECONDS)
            data = _get(http, f"{record_url}/files/{pinned.name}/content")
            requests += 1
            local.write_bytes(data)
            files[pinned.name] = data
        return FetchedSource(record=record, files=files, reused=tuple(reused), requests=requests)
    finally:
        if own:
            http.close()
