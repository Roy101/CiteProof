"""Validators of the provider port models (``providers/base.py``): each invariant rejects a
violating instance and accepts a valid one."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from citeproof.model.base import canonical_dumps, sha256_hex
from citeproof.model.enums import Outcome, ProviderRole, QueryField, UnavailableReason
from citeproof.model.snapshot import DatasetLookup, dataset_fingerprint
from citeproof.providers.base import (
    DatasetAnswer,
    ProviderCall,
    ProviderCapabilities,
    RaResult,
    RateHeaderRule,
    RateLimitPolicy,
)
from tests.support.factories import make_evidence, make_lookup_result

SHA = "a" * 64


def _caps(**overrides: Any) -> ProviderCapabilities:
    fields: dict[str, Any] = {
        "name": "acme",
        "adapter_version": "acme@1",
        "role": ProviderRole.SEARCH_REGISTRY,
        "supports_search": True,
        "search_fields": (QueryField.TITLE,),
        "rate_limit": RateLimitPolicy(min_interval_ms=0),
        "data_license": "CC0",
        "terms_url": "https://example.org/terms",
    }
    fields.update(overrides)
    return ProviderCapabilities(**fields)


def test_rate_header_rule_needs_a_recorded_lower_case_header() -> None:
    ok = RateHeaderRule(header="retry-after", meaning="reset", action="pause_provider")
    assert ok.header == "retry-after"
    with pytest.raises(ValidationError, match="allow-list"):
        RateHeaderRule(header="Retry-After", meaning="reset", action="pause_provider")
    with pytest.raises(ValidationError, match="allow-list"):
        RateHeaderRule(header="x-not-recorded", meaning="reset", action="pause_provider")


def test_capabilities_privacy_invariants() -> None:
    assert _caps().supports_search
    with pytest.raises(ValidationError, match="query fields"):
        _caps(search_fields=())
    with pytest.raises(ValidationError, match="search registries"):
        _caps(role=ProviderRole.ID_REGISTRY)
    with pytest.raises(ValidationError, match="search registries"):
        _caps(supports_search=False, search_fields=())
    with pytest.raises(ValidationError, match="allow-listed"):
        _caps(response_headers_read=("x-secret-header",))


def test_provider_call_lists_exactly_its_evidence() -> None:
    evidence = make_evidence()
    result = make_lookup_result(evidence)
    assert ProviderCall(result=result, evidence=(evidence,)).evidence == (evidence,)
    with pytest.raises(ValidationError, match="exactly the returned evidence"):
        ProviderCall(result=result, evidence=())


def test_ra_result_shape() -> None:
    assert RaResult(doi="10.1/x", outcome=Outcome.FOUND, agency="Crossref", evidence_id=SHA).agency
    assert RaResult(doi="10.1/x", outcome=Outcome.UNAVAILABLE, unavailable_reason=UnavailableReason.TIMEOUT)
    with pytest.raises(ValidationError, match="unavailable_reason"):
        RaResult(doi="10.1/x", outcome=Outcome.UNAVAILABLE)
    with pytest.raises(ValidationError, match="cite evidence"):
        RaResult(doi="10.1/x", outcome=Outcome.NOT_FOUND)
    with pytest.raises(ValidationError, match="agency"):
        RaResult(doi="10.1/x", outcome=Outcome.FOUND, evidence_id=SHA)
    with pytest.raises(ValidationError, match="agency"):
        RaResult(doi="10.1/x", outcome=Outcome.NOT_FOUND, agency="Crossref", evidence_id=SHA)


def _lookup(rows: list[list[tuple[str, str]]], row_count: int) -> DatasetLookup:
    blob = canonical_dumps([[list(p) for p in r] for r in rows])
    return DatasetLookup.build(
        fingerprint=dataset_fingerprint("retraction_watch", "2026-12-01", "doi:10.1/x"),
        dataset="retraction_watch",
        dataset_version="2026-12-01",
        dataset_sha256=SHA,
        key="doi:10.1/x",
        row_count=row_count,
        rows_sha256=sha256_hex(blob),
        retrieved_at=datetime(2026, 12, 12, tzinfo=UTC),
    )


def test_dataset_answer_rows_sorted_and_counted() -> None:
    rows = ((("a", "1"), ("b", "2")),)
    assert DatasetAnswer(lookup=_lookup([list(rows[0])], 1), rows=rows).rows == rows
    with pytest.raises(ValidationError, match="sorted"):
        DatasetAnswer(lookup=_lookup([list(rows[0])], 1), rows=((("b", "2"), ("a", "1")),))
    with pytest.raises(ValidationError, match="row count"):
        DatasetAnswer(lookup=_lookup([list(rows[0])], 2), rows=rows)
