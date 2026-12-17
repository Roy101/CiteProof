"""One finding may propose several values for the same printed reference; the result must
accept them as distinct suggestions (they used to collide on the result's unique key)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from citeproof.model.location import SourceLocation
from citeproof.model.manifest import AnalysisResult
from citeproof.model.suggestion import ManuscriptSuggestion
from citeproof.report.suggestions import _merge

TEXT = "[4] B. Mnassri, E. M. El Adel, M. Ouladsine, and B. Ananou. Selection of the number ..."


def _suggestion(proposed: str | None, column: int | None = None) -> ManuscriptSuggestion:
    return ManuscriptSuggestion(
        location=SourceLocation(path="paper.pdf", pdf_page=1, column=column),
        record_id="abc:3",
        key="[4]",
        rule_ids=("CP-META-003",),
        original_text=TEXT,
        proposed_text=proposed,
    )


def test_suggestions_differing_only_in_the_proposal_are_accepted() -> None:
    merged = _merge(
        [_suggestion("Ouladsine"), _suggestion("Ananou"), _suggestion("El Adel"), _suggestion(None)]
    )
    assert [s.proposed_text for s in merged] == ["Ananou", "El Adel", "Ouladsine", None]
    result = AnalysisResult.canonical(records=(), suggestions=merged)
    assert result.suggestions == merged
    assert AnalysisResult(records=(), suggestions=merged).suggestions == merged


def test_suggestions_differing_only_in_the_location_detail_are_accepted() -> None:
    merged = _merge([_suggestion("x", column=3), _suggestion("x", column=1)])
    assert len(merged) == 2
    AnalysisResult(records=(), suggestions=merged)


def test_identical_suggestions_are_still_rejected() -> None:
    s = _suggestion("Ananou")
    with pytest.raises(ValidationError, match="suggestions must be sorted"):
        AnalysisResult(records=(), suggestions=(s, s))
