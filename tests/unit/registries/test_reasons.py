"""Uncertainty reason registry (``core.refparse.reasons.REASONS``)."""

from __future__ import annotations

import re

import pytest

from citeproof.core.refparse.reasons import REASONS, checked_reasons
from citeproof.model.enums import Confidence
from citeproof.model.fields import Uncertainty
from citeproof.model.provider import PrivacyPolicy

SNAKE_RE = re.compile(r"^[a-z][a-z0-9]*(_[a-z0-9]+)*$")

# Codes named by the specifications (ARCHITECTURE.md sections 5 and 13-14,
# model.fields.Uncertainty docstring, research note 08 section 2).
SPEC_NAMED = [
    "author_list_truncated",
    "cid_glyph_unmapped",
    "column_order_uncertain",
    "dehyphenation_ambiguous",
    "doi_reading_alternatives",
    "entry_split_by_indent",
    "field_boundary_ambiguous",
    "label_only_identity",
    "ligature_unmapped",
    "math_font_line_skipped",
    "numbering_gap",
    "outside_page_box",
    "page_label_unavailable",
    "split_by_hyperref_anchor",
    "superscript_citation_gated",
    "superscript_footnote_ambiguous",
    "title_boundary_guessed",
    "year_ambiguous",
]


def test_descriptions_are_distinct() -> None:
    assert len(set(REASONS.values())) == len(REASONS)


@pytest.mark.parametrize("code", SPEC_NAMED)
def test_spec_named_reason_is_registered(code: str) -> None:
    assert code in REASONS


@pytest.mark.parametrize("code", sorted(REASONS))
def test_reason_shape_and_description(code: str) -> None:
    assert SNAKE_RE.match(code), code
    desc = REASONS[code]
    assert desc and desc == desc.strip()
    assert not desc.endswith("."), "descriptions are fragments, joined by the report layer"


def test_privacy_blocking_reasons_are_registered() -> None:
    for code in PrivacyPolicy().blocked_title_reasons:
        assert code in REASONS


@pytest.mark.parametrize("code", sorted(REASONS))
def test_reason_is_usable_in_uncertainty(code: str) -> None:
    u = Uncertainty(confidence=Confidence.LOW, reasons=(code,))
    assert u.reasons == (code,)


def test_checked_reasons_sorts_and_dedups() -> None:
    assert checked_reasons(["year_ambiguous", "numbering_gap", "year_ambiguous"]) == (
        "numbering_gap",
        "year_ambiguous",
    )
    assert checked_reasons(()) == ()


def test_checked_reasons_rejects_unknown() -> None:
    with pytest.raises(KeyError, match="made_up_reason"):
        checked_reasons(["numbering_gap", "made_up_reason"])
