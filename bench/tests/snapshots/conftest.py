"""Shared fixtures of the snapshot tests: synthetic exchanges and bundles built with the
snapshot models, so redaction and fault derivation are tested without any recorded data."""

from __future__ import annotations

import importlib.util
import json
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

BENCH_ROOT = Path(__file__).resolve().parents[2]
if importlib.util.find_spec("citeproof_bench") is None:  # pragma: no cover - depends on the install
    sys.path.insert(0, str(BENCH_ROOT / "src"))

from citeproof.model.base import sha256_hex  # noqa: E402
from citeproof.model.enums import SnapshotEntryKind, UnavailableReason  # noqa: E402
from citeproof.model.snapshot import Exchange, SnapshotEntry, SnapshotManifest  # noqa: E402
from citeproof.snapshot.bundle import SnapshotBundle  # noqa: E402

WHEN = datetime(2026, 12, 15, 8, 0, 0, tzinfo=UTC)
AS_OF = "2026-12-15"


def fp(text: str) -> str:
    """A request fingerprint for a label."""
    return sha256_hex(text.encode("utf-8"))


def make_exchange(
    provider: str,
    label: str,
    body: bytes | None = b"{}",
    *,
    status: int | None = 200,
    error: UnavailableReason | None = None,
    content_type: str = "application/json",
) -> tuple[Exchange, bytes | None]:
    common = {
        "request_fingerprint": fp(label),
        "provider": provider,
        "method": "GET",
        "sanitized_url": f"https://example.org/{provider}/{label}",
        "retrieved_at": WHEN,
    }
    if error is not None:
        return Exchange.build(transport_error=error, **common), None
    assert body is not None
    return (
        Exchange.build(
            status=status,
            body_sha256=sha256_hex(body),
            body_size=len(body),
            response_headers=(("content-type", content_type),),
            **common,
        ),
        body,
    )


def make_bundle(items: list[tuple[Exchange, bytes | None]]) -> SnapshotBundle:
    exchanges: dict[str, Exchange] = {}
    blobs: dict[str, bytes] = {}
    entries = []
    for ex, body in items:
        exchanges[ex.exchange_id] = ex
        ids: tuple[str, ...] = ()
        if body is not None:
            assert ex.body_sha256 is not None
            blobs[ex.body_sha256] = body
            ids = (ex.body_sha256,)
        entries.append(
            SnapshotEntry(
                kind=SnapshotEntryKind.HTTP,
                fingerprint=ex.request_fingerprint,
                record_id=ex.exchange_id,
                blob_ids=ids,
            )
        )
    ordered = tuple(sorted(entries, key=SnapshotEntry.sort_key))
    manifest = SnapshotManifest(
        snapshot_id=SnapshotManifest.compute_id(AS_OF, ordered, {}),
        as_of_date=AS_OF,
        entries=ordered,
        tool_version="0.1.0.dev0",
        created_at=WHEN,
    )
    return SnapshotBundle(manifest=manifest, exchanges=exchanges, blobs=blobs)


CROSSREF_WORK = json.dumps(
    {
        "status": "ok",
        "message": {
            "DOI": "10.1000/x1",
            "title": ["A study"],
            "abstract": "<jats:p>Third-party prose.</jats:p>",
            "reference": [{"key": "r1", "abstract": "nested"}],
        },
    }
).encode()
OPENALEX_LIST = json.dumps(
    {"results": [{"id": "W1", "title": "A", "abstract_inverted_index": {"word": [0]}}, {"id": "W2"}]}
).encode()
DATACITE_WORK = json.dumps(
    {"data": {"id": "10.5061/x", "attributes": {"titles": [{"title": "Data"}], "descriptions": [{"d": "x"}]}}}
).encode()
ARXIV_FEED = (
    b'<?xml version="1.0" encoding="UTF-8"?>\n<feed xmlns="http://www.w3.org/2005/Atom">'
    b"<entry><id>http://arxiv.org/abs/1706.03762v7</id><title>Attention</title>"
    b"<summary>The dominant sequence\n transduction models &lt;are&gt; based.</summary>"
    b"<author><name>A. Vaswani</name></author></entry>"
    b"<entry><title>Other</title><summary type='text'>More</summary></entry></feed>\n"
)
DBLP_HITS = json.dumps({"result": {"hits": {"hit": [{"info": {"title": "T"}}]}}}).encode()


@pytest.fixture
def sample_bundle() -> SnapshotBundle:
    return make_bundle(
        [
            make_exchange("crossref", "cr-work", CROSSREF_WORK),
            make_exchange("openalex", "oa-list", OPENALEX_LIST),
            make_exchange("datacite", "dc-work", DATACITE_WORK),
            make_exchange("arxiv", "ax-feed", ARXIV_FEED, content_type="application/atom+xml"),
            make_exchange("dblp", "dblp-search", DBLP_HITS),
            make_exchange("doi_ra", "ra", None, status=None, error=UnavailableReason.TIMEOUT),
        ]
    )


@pytest.fixture
def exchange_factory() -> Callable[..., tuple[Exchange, bytes | None]]:
    return make_exchange


@pytest.fixture
def bundle_factory() -> Callable[[list[tuple[Exchange, bytes | None]]], SnapshotBundle]:
    return make_bundle
