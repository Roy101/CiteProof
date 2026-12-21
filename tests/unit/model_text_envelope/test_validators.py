"""Model validators for plain-text references (VERIFICATION_PROTOCOL.md section 7.3).

* a ``text_reference`` record has a read tier; other records have none (or ``structured``);
* a verification result of a text reference states ``identity_fields_high``; an unreadable
  reference is NOT_CHECKED with every row ``unavailable(input_unreadable)``; an accusing verdict
  needs tier ``readable`` and ``identity_fields_high``;
* the new optional fields are left out of the canonical JSON when unset (existing outputs keep
  their bytes).
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from citeproof.model.enums import (
    Outcome,
    ProviderRole,
    ReadTier,
    RecordSourceFormat,
    UnavailableReason,
    Verdict,
)
from citeproof.model.location import SourceLocation
from citeproof.model.record import BibRecord
from citeproof.model.verdict import ACCUSING_VERDICTS, ProviderCoverage, VerificationResult

AID = "a" * 64


def _record(fmt: RecordSourceFormat, tier: ReadTier | None, key: str | None = None) -> BibRecord:
    return BibRecord(
        record_id=f"{AID[:16]}:0",
        artifact_id=AID,
        ordinal=0,
        source_format=fmt,
        key=key,
        entry_type="misc",
        original_entry_type="misc",
        location=SourceLocation(artifact_id=AID, path="refs.txt", line=1),
        raw_text="Smith, J. (2019). A title.",
        read_tier=tier,
    )


def test_text_records_need_a_read_tier() -> None:
    assert _record(RecordSourceFormat.TEXT_REFERENCE, ReadTier.READABLE).read_tier is ReadTier.READABLE
    with pytest.raises(ValidationError):
        _record(RecordSourceFormat.TEXT_REFERENCE, None)


def test_text_records_are_keyless() -> None:
    with pytest.raises(ValidationError):
        _record(RecordSourceFormat.TEXT_REFERENCE, ReadTier.READABLE, key="smith2019")


def test_other_records_have_no_text_tier() -> None:
    with pytest.raises(ValidationError):
        _record(RecordSourceFormat.BIBTEX_ENTRY, ReadTier.READABLE, key="k")
    assert _record(RecordSourceFormat.BIBTEX_ENTRY, None, key="k").read_tier is None


def test_unset_read_tier_is_not_serialized() -> None:
    rec = _record(RecordSourceFormat.BIBTEX_ENTRY, None, key="k")
    assert b"read_tier" not in rec.canonical_json()
    v = VerificationResult(record_id="r", verdict=Verdict.UNVERIFIED, policy_version="1")
    assert b"read_tier" not in v.canonical_json() and b"identity_fields_high" not in v.canonical_json()


def _row(reason: UnavailableReason | None, outcome: Outcome = Outcome.UNAVAILABLE) -> ProviderCoverage:
    return ProviderCoverage(
        provider="crossref",
        role=ProviderRole.SEARCH_REGISTRY,
        relevant_to_work_kind=True,
        outcome=outcome,
        unavailable_reason=reason,
        requests=0 if reason is not None and not reason.sends_request else 1,
    )


def _result(
    verdict: Verdict, tier: ReadTier | None, high: bool | None, *rows: ProviderCoverage
) -> VerificationResult:
    return VerificationResult(
        record_id="r",
        verdict=verdict,
        policy_version="1",
        coverage=rows,
        read_tier=tier,
        identity_fields_high=high,
    )


def test_unreadable_is_not_checked_and_never_looked_up() -> None:
    ok = _result(Verdict.NOT_CHECKED, ReadTier.UNREADABLE, False, _row(UnavailableReason.INPUT_UNREADABLE))
    assert ok.read_tier is ReadTier.UNREADABLE
    with pytest.raises(ValidationError, match="NOT_CHECKED"):
        _result(Verdict.UNVERIFIED, ReadTier.UNREADABLE, False)
    with pytest.raises(ValidationError, match="input_unreadable"):
        _result(Verdict.NOT_CHECKED, ReadTier.UNREADABLE, False, _row(UnavailableReason.OFFLINE))


def test_input_unreadable_sends_no_request() -> None:
    assert not UnavailableReason.INPUT_UNREADABLE.sends_request


@pytest.mark.parametrize("verdict", sorted(ACCUSING_VERDICTS, key=lambda v: v.value))
@pytest.mark.parametrize(
    ("tier", "high"),
    [(ReadTier.READABLE, False), (ReadTier.IDENTIFIER_ONLY, False)],
)
def test_accusing_verdicts_need_a_reliable_reading(verdict: Verdict, tier: ReadTier, high: bool) -> None:
    with pytest.raises(ValidationError, match="read reliably"):
        _result(verdict, tier, high)


def test_identity_fields_high_needs_tier_readable() -> None:
    with pytest.raises(ValidationError):
        _result(Verdict.UNVERIFIED, ReadTier.IDENTIFIER_ONLY, True)
    with pytest.raises(ValidationError):
        _result(Verdict.UNVERIFIED, ReadTier.READABLE, None)
    with pytest.raises(ValidationError):
        _result(Verdict.UNVERIFIED, None, False)


def test_readable_reference_with_high_identity_may_be_accused() -> None:
    v = _result(Verdict.HYBRID_SUSPECTED, ReadTier.READABLE, True, _row(None, Outcome.NOT_FOUND))
    assert v.verdict is Verdict.HYBRID_SUSPECTED


# -- the verdict stage ties every result back to its record ------------------------------------------


def test_the_verdict_stage_refuses_a_result_that_lost_the_records_tier() -> None:
    from citeproof.pipeline.stages.verdict import check_text_envelope

    record = _record(RecordSourceFormat.TEXT_REFERENCE, ReadTier.UNREADABLE)
    good = _result(Verdict.NOT_CHECKED, ReadTier.UNREADABLE, False, _row(UnavailableReason.INPUT_UNREADABLE))
    check_text_envelope(record, good)
    # a result built without a tier passes the model validator, but not the stage
    bypass = VerificationResult(record_id="r", verdict=Verdict.UNVERIFIED, policy_version="1")
    with pytest.raises(ValueError, match="read tier"):
        check_text_envelope(record, bypass)
    # a readable record whose identity fields are not HIGH (no title, author, year here)
    readable = _record(RecordSourceFormat.TEXT_REFERENCE, ReadTier.READABLE)
    with pytest.raises(ValueError, match="identity_fields_high"):
        check_text_envelope(readable, _result(Verdict.UNVERIFIED, ReadTier.READABLE, True))
    check_text_envelope(readable, _result(Verdict.UNVERIFIED, ReadTier.READABLE, False))
    # other records are not text references: nothing to tie
    check_text_envelope(_record(RecordSourceFormat.BIBTEX_ENTRY, None, key="k"), bypass)
