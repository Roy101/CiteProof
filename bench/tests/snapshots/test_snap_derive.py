"""Fault derivation for ablation A5 (EVALUATION.md section 7.1)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest
from citeproof_bench.snapshots import (
    FAULT_KINDS,
    FaultSpec,
    derive_fault_bundle,
    fault_exchange,
    fault_selected,
    missing_requests,
    parse_fault,
)

from citeproof.model.base import sha256_hex
from citeproof.model.enums import UnavailableReason
from citeproof.model.snapshot import Exchange
from citeproof.providers.base import default_http_outcome
from citeproof.providers.transport import HttpResponse
from citeproof.snapshot.bundle import SnapshotBundle, export_bundle, read_bundle

WHEN = datetime(2026, 12, 15, 8, 0, 0, tzinfo=UTC)


def _fp(label: str) -> str:
    return sha256_hex(label.encode("utf-8"))


@pytest.mark.parametrize(
    ("text", "spec"),
    [
        ("crossref:timeout", FaultSpec("crossref", "timeout", 1.0)),
        ("dblp:anti_bot", FaultSpec("dblp", "anti_bot", 1.0)),
        ("openalex:server_error:0.5", FaultSpec("openalex", "server_error", 0.5)),
        ("doi_ra:rate_limited:1", FaultSpec("doi_ra", "rate_limited", 1.0)),
    ],
)
def test_parse_fault(text: str, spec: FaultSpec) -> None:
    assert parse_fault(text) == spec


@pytest.mark.parametrize(
    "text",
    [
        "crossref",
        "crossref:boom",
        "Crossref:timeout",
        "x:timeout:0",
        "x:timeout:1.5",
        "x:timeout:half",
        "a:b:c:d",
    ],
)
def test_parse_fault_rejects(text: str) -> None:
    with pytest.raises(ValueError):
        parse_fault(text)


def test_fault_names() -> None:
    assert FaultSpec("crossref", "timeout").name == "crossref-timeout"
    assert FaultSpec("openalex", "server_error", 0.5).name == "openalex-server_error-50pct"


def test_fault_selection_is_seeded_and_close_to_the_fraction() -> None:
    spec = FaultSpec("crossref", "server_error", 0.5)
    fps = [_fp(f"r{i}") for i in range(2000)]
    picked = [f for f in fps if fault_selected(spec, f, 7)]
    assert picked == [f for f in fps if fault_selected(spec, f, 7)]
    assert 900 <= len(picked) <= 1100
    assert picked != [f for f in fps if fault_selected(spec, f, 8)]
    assert all(fault_selected(FaultSpec("crossref", "timeout"), f, 7) for f in fps[:20])


@pytest.mark.parametrize(
    ("kind", "reason"),
    [
        ("rate_limited", UnavailableReason.RATE_LIMITED),
        ("anti_bot", UnavailableReason.ANTI_BOT),
        ("server_error", UnavailableReason.SERVER_ERROR),
    ],
)
def test_status_faults_map_to_the_intended_unavailable_reason(kind: str, reason: UnavailableReason) -> None:
    ex, body = fault_exchange(
        kind=kind,
        fingerprint=_fp("x"),
        provider="crossref",
        method="GET",
        sanitized_url="https://x",
        retrieved_at=WHEN,
    )
    assert body == b"" and ex.body_size == 0 and ex.status is not None
    assert ex.exchange_id == ex.expected_id()
    response = HttpResponse(request_fingerprint=_fp("x"), status=ex.status, body=b"", retrieved_at=WHEN)
    assert default_http_outcome(response)[1] is reason


def test_timeout_fault_is_a_transport_error() -> None:
    ex, body = fault_exchange(
        kind="timeout",
        fingerprint=_fp("x"),
        provider="dblp",
        method="GET",
        sanitized_url="https://x",
        retrieved_at=WHEN,
    )
    assert body is None
    assert ex.status is None and ex.transport_error is UnavailableReason.TIMEOUT
    assert ex.body_sha256 is None and ex.response_headers == ()


def test_every_fault_kind_is_buildable() -> None:
    for kind in FAULT_KINDS:
        ex, _ = fault_exchange(
            kind=kind,
            fingerprint=_fp(kind),
            provider="arxiv",
            method="GET",
            sanitized_url="u",
            retrieved_at=WHEN,
        )
        assert ex.provider == "arxiv"


def test_derive_replaces_only_the_faulted_provider(sample_bundle: SnapshotBundle) -> None:
    derived, faulted, filled = derive_fault_bundle(sample_bundle, FaultSpec("crossref", "timeout"))
    assert (faulted, filled) == (1, 0)
    cr = derived.exchange(_fp("cr-work"))
    assert cr is not None and cr.transport_error is UnavailableReason.TIMEOUT
    for label in ("oa-list", "dc-work", "ax-feed", "dblp-search", "ra"):
        assert derived.exchange(_fp(label)) == sample_bundle.exchange(_fp(label))
    assert derived.snapshot_id != sample_bundle.snapshot_id
    # unused blob of the replaced exchange is dropped; the bundle verifies on import
    assert len(derived.blobs) == len(sample_bundle.blobs) - 1
    assert read_bundle(export_bundle(derived)).snapshot_id == derived.snapshot_id


def test_derive_is_deterministic(sample_bundle: SnapshotBundle) -> None:
    spec = FaultSpec("openalex", "server_error", 0.5)
    a, *_ = derive_fault_bundle(sample_bundle, spec, seed=3)
    b, *_ = derive_fault_bundle(sample_bundle, spec, seed=3)
    assert export_bundle(a) == export_bundle(b)


def test_derive_without_matching_provider_returns_the_bundle(sample_bundle: SnapshotBundle) -> None:
    derived, faulted, filled = derive_fault_bundle(sample_bundle, FaultSpec("pubmed", "timeout"))
    assert derived is sample_bundle and (faulted, filled) == (0, 0)


def test_extra_requests_get_the_fault_or_a_recorded_answer(
    sample_bundle: SnapshotBundle, exchange_factory: Callable[..., tuple[Exchange, bytes | None]]
) -> None:
    recorded = exchange_factory("dblp", "dblp-extra", b'{"result": {}}')
    fills = {recorded[0].request_fingerprint: recorded}
    extra = [
        {
            "request_fingerprint": _fp("cr-search"),
            "provider": "crossref",
            "method": "GET",
            "sanitized_url": "u1",
        },
        {
            "request_fingerprint": _fp("dblp-extra"),
            "provider": "dblp",
            "method": "GET",
            "sanitized_url": "u2",
        },
        {
            "request_fingerprint": _fp("oa-unknown"),
            "provider": "openalex",
            "method": "GET",
            "sanitized_url": "u3",
        },
        {
            "request_fingerprint": _fp("cr-work"),
            "provider": "crossref",
            "method": "GET",
            "sanitized_url": "dup",
        },
    ]
    derived, faulted, filled = derive_fault_bundle(
        sample_bundle, FaultSpec("crossref", "rate_limited"), extra_requests=extra, fills=fills
    )
    assert (faulted, filled) == (2, 1)
    added = derived.exchange(_fp("cr-search"))
    assert added is not None and added.status == 429 and added.sanitized_url == "u1"
    assert derived.exchange(_fp("dblp-extra")) == recorded[0]
    assert derived.exchange(_fp("oa-unknown")) is None
    assert read_bundle(export_bundle(derived)).snapshot_id == derived.snapshot_id


def test_missing_requests_reads_not_in_snapshot_evidence() -> None:
    evidence = {
        "evidence": [
            {
                "kind": "http",
                "unavailable_reason": "not_in_snapshot",
                "request_fingerprint": "b",
                "provider": "dblp",
                "method": "GET",
                "sanitized_url": "u",
            },
            {
                "kind": "http",
                "unavailable_reason": "not_in_snapshot",
                "request_fingerprint": "a",
                "provider": "crossref",
                "method": "GET",
                "sanitized_url": "v",
            },
            {
                "kind": "http",
                "unavailable_reason": "not_in_snapshot",
                "request_fingerprint": "a",
                "provider": "crossref",
                "method": "GET",
                "sanitized_url": "v",
            },
            {
                "kind": "http",
                "unavailable_reason": "timeout",
                "request_fingerprint": "c",
                "provider": "crossref",
            },
            {"kind": "render", "unavailable_reason": "not_in_snapshot", "request_fingerprint": "d"},
        ]
    }
    got = missing_requests(evidence)
    assert [m["request_fingerprint"] for m in got] == ["a", "b"]
    assert got[0] == {
        "method": "GET",
        "provider": "crossref",
        "request_fingerprint": "a",
        "sanitized_url": "v",
    }


def test_unanswered_requests_to_the_faulted_provider_always_fail(sample_bundle: SnapshotBundle) -> None:
    spec = FaultSpec("crossref", "server_error", 0.5)
    extra = [
        {
            "request_fingerprint": _fp(f"cr-{i}"),
            "provider": "crossref",
            "method": "GET",
            "sanitized_url": f"u{i}",
        }
        for i in range(40)
    ]
    unpicked = [e for e in extra if not fault_selected(spec, e["request_fingerprint"], 11)]
    assert unpicked  # the draw leaves some requests unfaulted
    recorded = (
        Exchange.build(
            request_fingerprint=unpicked[0]["request_fingerprint"],
            provider="crossref",
            method="GET",
            sanitized_url="u",
            status=200,
            body_sha256=sha256_hex(b"{}"),
            body_size=2,
            retrieved_at=WHEN,
        ),
        b"{}",
    )
    fills = {unpicked[0]["request_fingerprint"]: recorded}
    derived, faulted, filled = derive_fault_bundle(
        sample_bundle, spec, seed=11, extra_requests=extra, fills=fills
    )
    assert filled == 1 and faulted - (len(extra) - 1) in (0, 1)
    assert derived.exchange(unpicked[0]["request_fingerprint"]) == recorded[0]
    for e in extra[1:]:
        ex = derived.exchange(e["request_fingerprint"])
        assert ex is not None
        if e is not unpicked[0]:
            assert ex.status == 503
