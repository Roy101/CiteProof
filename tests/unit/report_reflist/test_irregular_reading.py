"""Every reason code that means "not read reliably" keeps a reference out of the corrected list,
whatever field the reader put it on, and a venue read starting like another field does too
(``report.reflist_exports``, ``verdict.text_basis@1``, ``verdict.text_cross_check@1``).

The codes come from :data:`~citeproof.core.refparse.reasons.READING_UNRELIABLE_REASONS`, which is
every registered code not listed as neutral: a code a reader adds later is covered here without
being named."""

from __future__ import annotations

from typing import Any

import pytest

from citeproof.core.refparse.reasons import READING_ENTRY_REASONS, READING_UNRELIABLE_REASONS
from citeproof.core.verdict.policy import text_basis_unreliable
from citeproof.model.manifest import Report
from citeproof.model.record import BibRecord
from citeproof.model.verdict import VerificationResult
from citeproof.report.reflist_exports import plan_changes
from tests.unit.report_reflist.conftest import entry

#: Fields whose doubt stops every change of the reference: the change rests on them.
ANCHOR_FIELDS = ("title", "author", "year", "doi")


def _changed(report: Report) -> list[tuple[BibRecord, VerificationResult]]:
    """The references of the replayed list that get a change written in."""
    out = []
    for number in range(1, 8):
        try:
            record, v = entry(report, number)
        except IndexError:
            break
        if v is not None and any(c.applied for c in plan_changes(record, v)):
            out.append((record, v))
    assert out, "the replayed list must have a written change (positive control)"
    return out


def _with_entry_reason(record: BibRecord, code: str) -> BibRecord:
    u = record.uncertainty
    return record.model_copy(update={"uncertainty": u.model_copy(update={"reasons": (*u.reasons, code)})})


def _with_field(record: BibRecord, name: str, **update: Any) -> BibRecord:
    fv = record.fields[name]
    return record.model_copy(update={"fields": {**record.fields, name: fv.model_copy(update=update)}})


def _with_field_reason(record: BibRecord, name: str, code: str) -> BibRecord:
    u = record.fields[name].uncertainty
    return _with_field(record, name, uncertainty=u.model_copy(update={"reasons": (*u.reasons, code)}))


@pytest.mark.parametrize("code", sorted(READING_ENTRY_REASONS))
def test_an_unreliable_reading_of_the_reference_writes_nothing(report: Report, code: str) -> None:
    for record, v in _changed(report):
        flagged = _with_entry_reason(record, code)
        assert not [c for c in plan_changes(flagged, v) if c.applied], (code, record.raw_text)


@pytest.mark.parametrize("name", ANCHOR_FIELDS)
@pytest.mark.parametrize("code", sorted(READING_UNRELIABLE_REASONS))
def test_an_unreliable_anchor_field_writes_nothing(report: Report, code: str, name: str) -> None:
    for record, v in _changed(report):
        if name not in record.fields:
            continue
        flagged = _with_field_reason(record, name, code)
        assert not [c for c in plan_changes(flagged, v) if c.applied], (code, name, record.raw_text)
        assert text_basis_unreliable(flagged) is not None


@pytest.mark.parametrize("code", sorted(READING_UNRELIABLE_REASONS))
def test_an_unreliable_detail_is_never_written(report: Report, code: str) -> None:
    for record, v in _changed(report):
        for c in [c for c in plan_changes(record, v) if c.applied]:
            flagged = _with_field_reason(record, c.field, code)
            again = [x for x in plan_changes(flagged, v) if x.applied and x.field == c.field]
            assert not again, (code, c.field, record.raw_text)


@pytest.mark.parametrize(
    "venue",
    ["I. Materials Interfaces Quarterly", "Part II. Mater Interfaces Q", "In Materials Interfaces Quarterly"],
)
def test_a_venue_read_across_a_field_boundary_holds_everything_back(report: Report, venue: str) -> None:
    for record, v in _changed(report):
        name = next((n for n in ("journal", "booktitle") if n in record.fields), None)
        if name is None:
            continue
        flagged = _with_field(record, name, value=venue, raw=venue)
        assert text_basis_unreliable(flagged) is not None
        assert not [c for c in plan_changes(flagged, v) if c.applied], record.raw_text
