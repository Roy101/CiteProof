"""Every registered reason code is classified for readings of plain text: it either puts a reading
in doubt (``READING_UNRELIABLE_REASONS``) or it does not (``READING_NEUTRAL_REASONS``). A new code
counts as unreliable until it is listed as neutral, so a reader flag that the verdict and the
corrected list do not know of cannot let a reading through."""

from __future__ import annotations

import pytest

from citeproof.core.refparse.reasons import (
    IDENTITY_UNRELIABLE_REASONS,
    READING_ENTRY_REASONS,
    READING_FIELD_REASONS,
    READING_NEUTRAL_REASONS,
    READING_UNRELIABLE_REASONS,
    REASONS,
)


def test_every_code_is_classified_once() -> None:
    assert READING_NEUTRAL_REASONS.isdisjoint(READING_UNRELIABLE_REASONS)
    assert frozenset(REASONS) == READING_NEUTRAL_REASONS | READING_UNRELIABLE_REASONS


def test_neutral_codes_are_registered() -> None:
    assert frozenset(REASONS) >= READING_NEUTRAL_REASONS


@pytest.mark.parametrize("code", sorted(IDENTITY_UNRELIABLE_REASONS | READING_FIELD_REASONS))
def test_identity_and_field_reasons_are_unreliable(code: str) -> None:
    assert code in READING_UNRELIABLE_REASONS
    assert code not in READING_NEUTRAL_REASONS


def test_entry_reasons_are_the_unreliable_codes_that_are_not_field_codes() -> None:
    assert READING_ENTRY_REASONS == READING_UNRELIABLE_REASONS - READING_FIELD_REASONS
    assert IDENTITY_UNRELIABLE_REASONS <= READING_ENTRY_REASONS


@pytest.mark.parametrize(
    "code",
    [
        "entry_merged_suspected",
        "title_boundary_guessed",
        "title_internal_abbreviation",
        "title_contains_venue",
        "author_list_shape_irregular",
        "corporate_author_suspected",
        "container_role_uncertain",
        "numbers_inside_title",
        "glued_label",
        "entry_too_long",
    ],
)
def test_the_shapes_of_a_misread_reference_are_unreliable(code: str) -> None:
    # a glued author list, a part numeral read as the venue, a comma title, book details in the
    # title and a group author amid persons are all reported with one of these codes
    assert code in READING_UNRELIABLE_REASONS


def test_a_code_added_later_counts_as_unreliable_until_listed_as_neutral() -> None:
    # the unreliable set is defined as everything registered that is not neutral, so it cannot
    # lag behind the registry
    assert frozenset(REASONS) - READING_NEUTRAL_REASONS == READING_UNRELIABLE_REASONS
