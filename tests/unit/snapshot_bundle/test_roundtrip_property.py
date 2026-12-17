"""Property: export -> import -> export is byte-identical over generated snapshots,
in memory and through a real evidence store."""

from __future__ import annotations

import tempfile
from datetime import timedelta
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from citeproof.adapters.clock import FakeClock
from citeproof.adapters.storage.evidence_store import EvidenceStore
from citeproof.adapters.storage.sqlite import USER_STORE_SCHEMA, open_database
from citeproof.model.enums import UnavailableReason
from citeproof.model.snapshot import Exchange
from citeproof.snapshot.bundle import (
    SnapshotBundle,
    export_bundle,
    export_snapshot,
    import_bundle,
    read_bundle,
)
from citeproof.snapshot.recorder import SnapshotBuilder
from tests.unit.snapshot_bundle.helpers import T0, dataset_lookup, render_run, req, resp, rows_blob

pytestmark = pytest.mark.property

_DOI = st.from_regex(r"10\.[0-9]{4}/[a-z0-9]{1,8}", fullmatch=True)
_BODY = st.binary(max_size=300) | st.sampled_from([b"", b"busy", b'{"title":"T"}'])
_HEADER_EXTRA = st.lists(
    st.tuples(
        st.sampled_from(["retry-after", "etag", "x-ratelimit-remaining", "location"]),
        st.text("0123456789", min_size=1, max_size=4),
    ),
    max_size=3,
    unique_by=lambda h: h[0],
)


@st.composite
def _exchange(draw: st.DrawFn) -> tuple[Exchange, bytes | None]:
    doi = draw(_DOI)
    provider = draw(st.sampled_from(["crossref", "datacite", "openalex"]))
    request = req(doi, provider)
    when = T0 + timedelta(seconds=draw(st.integers(0, 10_000)))
    if draw(st.booleans()):
        reason = draw(st.sampled_from([UnavailableReason.TIMEOUT, UnavailableReason.NETWORK_ERROR]))
        ex = Exchange.build(
            request_fingerprint=request.fingerprint(),
            provider=provider,
            method="GET",
            sanitized_url=request.sanitized_url(),
            transport_error=reason,
            retrieved_at=when,
            attempts=draw(st.integers(1, 4)),
        )
        return ex, None
    body = draw(_BODY)
    r = resp(
        doi,
        draw(st.sampled_from([200, 404, 429, 503])),
        body,
        draw(st.sampled_from(["application/json", "text/plain", "text/html; charset=utf-8"])),
        extra=tuple(draw(_HEADER_EXTRA)),
        provider=provider,
    )
    from citeproof.providers.transport import exchange_for_response

    ex = exchange_for_response(request, r).model_copy(
        update={"elapsed_ms": draw(st.none() | st.integers(0, 5000)), "from_cache": draw(st.booleans())}
    )
    return ex, body


@st.composite
def snapshots(draw: st.DrawFn) -> SnapshotBundle:
    b = SnapshotBuilder()
    for ex, body in draw(st.lists(_exchange(), max_size=6)):
        if b.exchange(ex.request_fingerprint) is None:  # one outcome per fingerprint
            b.record_exchange(ex, body)
    for key in draw(st.lists(_DOI, max_size=3, unique=True)):
        rows = rows_blob(draw(st.lists(st.fixed_dictionaries({"OriginalPaperDOI": _DOI}), max_size=2)))
        b.record_dataset(dataset_lookup(f"doi:{key}", rows), rows)
    for style in draw(st.lists(st.sampled_from(["5" * 64, "6" * 64, "7" * 64]), max_size=2, unique=True)):
        outs = {
            n: draw(_BODY)
            for n in draw(
                st.lists(st.sampled_from(["job.bbl", "job.blg", "stdout"]), min_size=1, unique=True)
            )
        }
        b.record_render(render_run(outs, style=style, exit_status=draw(st.none() | st.integers(0, 3))), outs)
    as_of = draw(st.dates(min_value=T0.date().replace(year=2000), max_value=T0.date())).isoformat()
    datasets = draw(
        st.dictionaries(
            st.sampled_from(["retraction_watch", "ltwa"]), st.text("0123456789-", min_size=1, max_size=10)
        )
    )
    manifest = b.manifest(
        as_of, tool_version=draw(st.sampled_from(["0.1.0", "0.2.0"])), created_at=T0, datasets=datasets
    )
    return SnapshotBundle.from_builder(b, manifest)


@given(snapshots())
@settings(max_examples=60, deadline=None)
def test_export_import_export_is_byte_identical(bundle: SnapshotBundle) -> None:
    first = export_bundle(bundle)
    back = read_bundle(first)
    assert back == bundle
    assert export_bundle(back) == first


@given(snapshots())
@settings(max_examples=25, deadline=None, suppress_health_check=[HealthCheck.too_slow])
def test_round_trip_through_the_evidence_store(bundle: SnapshotBundle) -> None:
    first = export_bundle(bundle)
    with tempfile.TemporaryDirectory() as tmp:
        conn = open_database(Path(tmp) / "store.sqlite", USER_STORE_SCHEMA)
        try:
            store = EvidenceStore(conn, clock=FakeClock(T0))
            manifest = import_bundle(store, first)
            assert manifest.snapshot_id == bundle.snapshot_id
            assert export_snapshot(store, manifest.snapshot_id) == first
            # importing again is idempotent
            assert import_bundle(store, first) == manifest
            assert export_snapshot(store, manifest.snapshot_id) == first
        finally:
            conn.close()
