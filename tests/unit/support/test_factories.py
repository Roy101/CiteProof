"""The model builders in tests/support/factories.py produce valid, consistent, deterministic models."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from citeproof.model import Outcome, UnavailableReason
from tests.support import factories as f


def test_builders_produce_valid_models() -> None:
    ev = f.make_evidence()
    assert ev.evidence_id == ev.expected_id()
    ex = f.make_exchange()
    assert ex.exchange_id == ex.expected_id()
    assert ev.exchange_id == ex.exchange_id  # same default request and response
    call = f.make_provider_call(ev)
    assert call.result.evidence_ids == (ev.evidence_id,)
    rec = f.make_bib_record()
    assert rec.identifiers.doi == f.DOI and (rec.fields["title"].value or "").startswith("Deep")
    cand = f.make_candidate(rec)
    assert cand.record_id == rec.record_id and cand.work_cluster_id == f"doi:{f.DOI}"
    assert f.make_search_query().fields_sent


def test_builders_are_deterministic() -> None:
    assert f.make_bib_record().canonical_json() == f.make_bib_record().canonical_json()
    assert f.make_candidate().canonical_json() == f.make_candidate().canonical_json()


def test_overrides_keep_ids_consistent() -> None:
    ev = f.make_evidence(503, Outcome.UNAVAILABLE, unavailable_reason=UnavailableReason.SERVER_ERROR)
    assert ev.http_status == 503 and ev.evidence_id == ev.expected_id()
    assert not ev.json_paths_used
    rec = f.make_bib_record(3, "smith2020", fields={"title": "A title"})
    assert rec.record_id.endswith(":3") and rec.identifiers.doi is None
    other = f.make_provider_record(doi="10.1234/abc", title="Other")
    assert other.title == "Other"
    keyless = f.make_candidate(
        provider_record=other.model_copy(
            update={"identifiers": other.identifiers.model_copy(update={"doi": None})}
        )
    )
    assert keyless.work_cluster_id.startswith("cand:")


def test_builders_still_enforce_invariants() -> None:
    with pytest.raises(ValidationError):
        f.make_evidence(429, Outcome.FOUND)  # 429 can never be FOUND
    with pytest.raises(ValidationError):
        f.make_lookup_result(outcome=Outcome.NOT_FOUND)  # records only on FOUND
