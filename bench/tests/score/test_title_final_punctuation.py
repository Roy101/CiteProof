"""Scoring rule ``title-final-punctuation@1`` (EVALUATION.md section 13.31): a full stop, comma,
semicolon or colon at the end of a title, read or gold, is the style's separator, not part of
the title. Fixed before corpus-v4 is scored."""

from __future__ import annotations

import pytest
from citeproof_bench.score.extraction import fields_equal, paste_field_equal


@pytest.mark.parametrize(
    ("read", "gold"),
    [
        ("Reference values for the zeltic formula I.", "Reference values for the zeltic formula I"),
        ("Spectral drift in braided lattices. I", "Spectral drift in braided lattices. I."),
        ("Gradual drift in reduplicated forms,", "Gradual drift in reduplicated forms"),
        ("Gradual drift in reduplicated forms;", "Gradual drift in reduplicated forms."),
    ],
)
def test_a_final_separator_is_not_part_of_the_title(read: str, gold: str) -> None:
    assert fields_equal("title", read, gold)
    assert paste_field_equal("title", read, gold)


@pytest.mark.parametrize(
    ("read", "gold"),
    [
        ("Spectral drift in braided lattices", "Spectral drift in braided lattices. I"),
        ("Spectral drift in braided lattices. I", "Spectral drift in braided lattices"),
        ("Online law (2", "Online law (2. ed.)"),
    ],
)
def test_other_differences_still_count(read: str, gold: str) -> None:
    assert not paste_field_equal("title", read, gold)
