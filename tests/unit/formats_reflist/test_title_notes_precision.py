# ruff: noqa: RUF001
"""Titles that ran on into a note or the venue are never read as reliable (synthetic shapes).

Pasted lists print things after a title that the grammars took for part of it: a chapter's
editor and page note in brackets, a thesis designator, a journal name after a comma, and an
author list whose initial is glued to the next name. Each such title is capped below high
confidence, so the reference is never ``readable`` with that title: it cannot be accused or
corrected on a title that was read wrong. Titles of the same styles without those shapes keep
their reading.
"""

from __future__ import annotations

import pytest

from citeproof.formats.reflist import read_reference_list
from citeproof.model.enums import Confidence
from tests.unit.formats_reflist.helpers import words

#: An editor note in brackets right after the title of a pasted author-year reference ends the
#: title (``numeric._AY_NOTE``): the title is read without it.
NOTE_CUT: list[tuple[str, str]] = [
    (
        "Lindgren, P., Okafor, R., & Mehta, S. (2009). The somatosensory pathway (R. Hall, T. Bauer, "
        "& K. Moss, eds.; pp. 112–140). Northfield University Press.",
        "The somatosensory pathway",
    ),
    (
        "Varga, T. D., & Oduya, M. (eds.). (2018). Essays in Comparative Phonology (T. D. Varga & "
        "M. Oduya, eds.). Harbour Academic Press. https://doi.org/10.1234/hap.0042",
        "Essays in Comparative Phonology",
    ),
]

CAPPED: list[tuple[str, str, str]] = [
    (
        "vancouver",
        "12. Brandt K. Regelungsverfahren adaptiver Leichtbauroboter [PhD thesis]. Hamburg University; "
        "2003. p. 1–210.",
        "title_tail_ambiguous",
    ),
    (
        "elsevier-harv",
        "Okonkwo, B.T., Vries, H.L., 2015. Chronic Exposure of Zebrafish Larvae to Two Common "
        "Antibiotics, Journal of Aquatic Toxicology and Pollution, Part B. "
        "https://doi.org/10.1234/abcd.2015.01",
        "title_tail_ambiguous",
    ),
    (
        "ieee",
        "[7] Hollis, Maria T.Jens Larsen, Proceedings of the Workshop on Semantics. 2011.",
        "title_starts_with_name",
    ),
]

KEPT: list[tuple[str, str]] = [
    (
        "apa",
        "Okafor, R., & Mehta, S. (2009). Sensory pathways in early childhood (1850–1900): A history. "
        "Journal of Child Studies, 12(3), 1–20.",
    ),
    ("vancouver", "3. Brandt K, Moss T. Adaptive control of lightweight robots. Robotica. 2003;21(4):1–10."),
    (
        "elsevier-harv",
        "Okonkwo, B.T., Vries, H.L., 2015. Letters, diaries and the history of exposure science. "
        "Journal of Aquatic Toxicology 12, 1–20. https://doi.org/10.1234/abcd.2015.02",
    ),
]


@pytest.mark.parametrize(("text", "title"), NOTE_CUT)
def test_an_editor_note_after_the_title_is_not_read_into_it(text: str, title: str) -> None:
    (entry,) = read_reference_list(text, words=words(), style="apa").entries
    assert entry.parsed.value("title") == title


@pytest.mark.parametrize(("style", "text", "reason"), CAPPED)
def test_a_title_read_past_its_end_is_not_reliable(style: str, text: str, reason: str) -> None:
    (entry,) = read_reference_list(text, words=words(), style=style).entries
    title = entry.parsed.field("title")
    assert title is not None
    assert title.uncertainty.confidence.rank < Confidence.HIGH.rank
    assert reason in entry.reasons
    assert entry.tier != "readable"
    assert entry.identity_fields_high is not True


@pytest.mark.parametrize(("style", "text"), KEPT)
def test_a_regular_title_of_the_same_style_keeps_its_reading(style: str, text: str) -> None:
    (entry,) = read_reference_list(text, words=words(), style=style).entries
    title = entry.parsed.field("title")
    assert title is not None and title.uncertainty.confidence is Confidence.HIGH
    assert "title_tail_ambiguous" not in entry.reasons
    assert "title_starts_with_name" not in entry.reasons
    assert entry.tier == "readable"
