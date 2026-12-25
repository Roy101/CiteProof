# ruff: noqa: RUF001
"""Field-boundary self-consistency checks of :mod:`citeproof.formats.reflist.caps_fields`.

A title must not begin with what the name grammar reads as a name of the list, and must not end
with what the imprint grammar reads as a place and a publisher; a part number, a locator or an
unread sentence right after the title makes its end a guess. Each shape is checked in several
house styles, next to a near shape that must stay readable. The names, titles and venues are
made up; the cases follow the patterns, not any real reference."""

from __future__ import annotations

import pytest

from citeproof.formats.reflist import caps_fields, read_reference_list
from citeproof.formats.reflist.caps_fields import FIELD_CAP_RULES
from citeproof.model.enums import ReadTier
from tests.unit.formats_reflist.helpers import words


def _tiers(text: str) -> list[ReadTier]:
    return [e.tier for e in read_reference_list(text, words=words()).entries]


def _tier_of(text: str, needle: str) -> ReadTier:
    for e in read_reference_list(text, words=words()).entries:
        if needle in e.raw_text:
            return e.tier
    raise AssertionError(f"no entry holds {needle!r}")


def _readable_title(text: str, needle: str) -> str | None:
    """The title read for the entry holding ``needle`` when it is read ``readable``, else None."""
    for e in read_reference_list(text, words=words()).entries:
        if needle in e.raw_text:
            if e.tier is not ReadTier.READABLE or e.parsed is None:
                return None
            f = e.parsed.field("title")
            return None if f is None else f.value
    raise AssertionError(f"no entry holds {needle!r}")


def test_rule_ids() -> None:
    assert len(FIELD_CAP_RULES) == len(set(FIELD_CAP_RULES))
    assert all(r.startswith("fields.") and r.endswith("@1") for r in FIELD_CAP_RULES)


# a numbered list whose names are printed given-name first with initials without full stops
_BARE = [
    "1. K Quorvan, T Brenhaus, Drift of fine sediment in quiet rivers. Zelt Riv Lett 12, 45–67 (2011).",
    "2. A Ostlund, M Teague, Bank vegetation and lowland flood peaks. Zelt Riv Lett 13, 1–9 (2012).",
    "{line}",
    "4. P Halberd, Spectral drift of marsh lattices. Zelt Riv Lett 15, 10–19 (2014).",
]


@pytest.mark.parametrize(
    "line",
    [
        # a lower-case particle before the family name stopped the names
        "3. B Lindqvist, P von Hagenbeck, H Ostlund, Peat formation beneath floating mats. Zelt Riv Lett 14, 5–9 (2013).",
        "3. K Orvanto, LT van der Ekk, R Ng, Peat formation beneath floating mats. Zelt Riv Lett 14, 5–9 (2013).",
        "3. M Teague, JL von Hagenbeck, Peat formation beneath floating mats. Zelt Riv Lett 14, 5–9 (2013).",
        # a group author between the names and the title
        "3. H Quorvan, Lowland Lichen Consortium, Peat formation beneath floating mats. Zelt Riv Lett 14, 5–9 (2013).",
    ],
)
def test_the_rest_of_a_given_name_first_list_is_never_read_as_the_title(line: str) -> None:
    text = "\n".join(_BARE).format(line=line) + "\n"
    assert _tier_of(text, "Peat formation") is not ReadTier.READABLE
    assert _tier_of(text, "Bank vegetation") is ReadTier.READABLE


def test_a_given_name_first_list_without_particles_stays_readable() -> None:
    line = "3. B Lindqvist, P Hagenbeck, H Ostlund, Peat formation beneath floating mats. Zelt Riv Lett 14, 5–9 (2013)."
    text = "\n".join(_BARE).format(line=line) + "\n"
    assert _tier_of(text, "Peat formation") is ReadTier.READABLE


@pytest.mark.parametrize(
    "line",
    [
        # Elsevier numbered: a group author among dotted initials
        "[3] H. Quorvan, Lowland Lichen Consortium, Peat formation beneath floating mats: Part III, diet, "
        "J. Zelt. Riv. 73 (2024) 360–390.",
        # another group noun, followed by a name of the list
        "[3] A. Ostlund, Northern Marsh Survey Group, and T. Ó Brannagh, Peat formation beneath floating mats, "
        "J. Zelt. Riv. 73 (2024) 360–390.",
    ],
)
def test_a_group_author_before_the_title_is_never_read_as_the_title(line: str) -> None:
    text = (
        "[1] K. Quorvan, T. Brenhaus, Drift of fine sediment in quiet rivers, J. Zelt. Riv. 12 (2011) 45–67.\n"
        "[2] A. Ostlund, M. Teague, Bank vegetation and lowland flood peaks, J. Zelt. Riv. 13 (2012) 1–9.\n"
        f"{line}\n"
    )
    assert _tier_of(text, "Peat formation") is not ReadTier.READABLE


@pytest.mark.parametrize(
    "line",
    [
        # ACS: the last name of a semicolon list is a one-capital family name
        "(3) Brenn, Y.; Lindvik, M.; Ó Brannagh, F. The 1918 flood in quiet parishes. Zelt. Riv. Lett. 1969, 93 (6), 95–122.",
        # LNCS: the same name before a colon
        "3. Brenn, Y., Lindvik, M., Ó Brannagh, F.: The 1918 flood in quiet parishes. Zelt. Riv. Lett. 93(6), 95–122 (1969)",
    ],
)
def test_an_inverted_name_with_a_one_capital_family_is_never_read_as_the_title(line: str) -> None:
    label = "(1)" if line.startswith("(") else "1."
    label2 = "(2)" if line.startswith("(") else "2."
    if line.startswith("("):
        first = f"{label} Quorvan, K.; Brenhaus, T. Drift of fine sediment in quiet rivers. Zelt. Riv. Lett. 2011, 12 (3), 45–67."
        second = f"{label2} Ostlund, A. Bank vegetation and lowland flood peaks. Zelt. Riv. Lett. 2012, 13 (1), 1–9."
    else:
        first = f"{label} Quorvan, K., Brenhaus, T.: Drift of fine sediment in quiet rivers. Zelt. Riv. Lett. 12(3), 45–67 (2011)"
        second = f"{label2} Ostlund, A.: Bank vegetation and lowland flood peaks. Zelt. Riv. Lett. 13(1), 1–9 (2012)"
    text = f"{first}\n{second}\n{line}\n"
    assert _tier_of(text, "1918 flood") is not ReadTier.READABLE


@pytest.mark.parametrize(
    "line",
    [
        "(3) Quorvan, I.; Ekk, P. Sediment Transport in Braided Lattices, North Shore Press: Avalon, 1995.",
        "[3] I. Quorvan and P. Ekk, Sediment Transport in Braided Lattices, Avalon: North Shore Press, 1995.",
    ],
)
def test_a_place_and_a_publisher_after_a_comma_are_never_read_into_the_title(line: str) -> None:
    if line.startswith("("):
        head = (
            "(1) Ostlund, A. Bank vegetation and lowland flood peaks. Zelt. Riv. Lett. 2012, 13 (1), 1–9.\n"
            "(2) Teague, M. Peat formation beneath floating mats. Zelt. Riv. Lett. 2013, 14 (2), 5–9.\n"
        )
    else:
        head = (
            "[1] A. Ostlund, “Bank vegetation and lowland flood peaks,” Zelt. Riv. Lett., vol. 13, pp. 1–9, 2012.\n"
            "[2] M. Teague, “Peat formation beneath floating mats,” Zelt. Riv. Lett., vol. 14, pp. 5–9, 2013.\n"
        )
    assert _tier_of(head + line + "\n", "Braided Lattices") is not ReadTier.READABLE


@pytest.mark.parametrize(
    "line",
    [
        # a part number followed by a subtitle, then an imprint
        "(3) Quorvan, I.; Ekk, P. Grain Growth in Sintered Lattices. II. Temperature Dependence, North Shore Press: "
        "Avalon, 1986.",
        # a part number followed by a sentence-case subtitle and a journal (the full stop left out)
        "Quorvan, I., & Ekk, P. (2021). Grain growth in sintered lattices. II. Temperature dependence Review of "
        "Zeltic Economics, 58(10), 415–431.",
    ],
)
def test_a_part_number_followed_by_a_subtitle_leaves_the_title_end_a_guess(line: str) -> None:
    assert _tier_of(line + "\n", "Grain") is not ReadTier.READABLE


def test_a_part_number_followed_by_a_journal_and_its_volume_stays_readable() -> None:
    text = (
        "Quorvan, T. (2011). Spectral drift in braided lattices. II. Journal of Zeltic Waves, 12(3), 45–67.\n"
    )
    assert _tiers(text) == [ReadTier.READABLE]


@pytest.mark.parametrize(
    "line",
    [
        "[17] T. dos Corvo, O. Ostlund, Measuring trust in lowland councils, vol. 2 of a panel study, "
        "Proc. Zelt. Soc. B 61 (1999) 666–699.",
        "29. T. dos Corvo, O. Ostlund, Measuring trust in lowland councils, no. 3 in a series of reports. "
        "Proc. Zelt. Soc. B 61, 666–699 (1999).",
    ],
)
def test_a_locator_that_goes_on_as_prose_leaves_the_title_end_a_guess(line: str) -> None:
    assert _tier_of(line + "\n", "Measuring trust") is not ReadTier.READABLE


def test_an_unread_sentence_of_prose_after_a_book_title_leaves_the_title_end_a_guess() -> None:
    text = (
        "Quorvan, Tessa, and Ilse Orvanto. 2002. Rethinking Ledgers. Courts and clerks in the lowland towns. "
        "Avalon University Press.\n"
    )
    assert _tiers(text) != [ReadTier.READABLE]


def test_a_book_with_its_publisher_only_stays_readable() -> None:
    text = "Quorvan, Tessa, and Ilse Orvanto. 2002. Rethinking Ledgers in the Lowland Towns. Avalon University Press.\n"
    assert _tiers(text) == [ReadTier.READABLE]


@pytest.mark.parametrize(
    "line",
    [
        "Quorvan, K., & Ekk, P. (2019). Sediment transport in braided lattices, Annals of a Wet Decade.",
        "Quorvan, K., & Ekk, P. (2019). Collected river essays, Transactions of the Delta Club.",
    ],
)
def test_a_comma_inside_a_book_title_is_no_container_boundary_outside_elsevier_harvard(line: str) -> None:
    (entry,) = read_reference_list(line + "\n", words=words(), style="apa").entries
    title = entry.parsed.field("title")
    assert entry.tier is not ReadTier.READABLE or (title is not None and "," in (title.value or ""))


@pytest.mark.parametrize("opening", ["The", "Of"])
def test_a_title_word_read_as_a_family_name_is_never_readable(opening: str) -> None:
    # a one-capital family name, its initial, and a title that opens with an article and a year
    text = (
        "1. Quorvan K, Brenhaus T. Drift of fine sediment in quiet rivers. Zelt Riv Lett 2011;12:45-67.\n"
        f"2. Ó Brannagh A. {opening} 1918 flood in quiet parishes. Zelt Riv Lett 1969;93:95-122.\n"
        "3. Ostlund A. Bank vegetation and lowland flood peaks. Zelt Riv Lett 2012;13:1-9.\n"
    )
    assert _tier_of(text, "1918 flood") is not ReadTier.READABLE
    assert _tier_of(text, "Bank vegetation") is ReadTier.READABLE


def test_a_family_name_broken_at_a_line_end_is_never_read_as_the_title() -> None:
    text = (
        "(1) Quorvan, K.; Brenhaus, T. Drift of fine sediment in quiet rivers. Zelt. Riv. Lett. 2011, 12 (3), 45–67.\n"
        "(2) Ostlund, A.; Teag- ue, M. Bank vegetation and lowland flood peaks. Zelt. Riv. Lett. 2012, 13 (1), 1–9.\n"
        "(3) Mirren, J.; Halvo, P. Gravel bars after spring floods. Zelt. Riv. Lett. 2013, 14 (2), 10–19.\n"
    )
    assert _tier_of(text, "Bank vegetation") is not ReadTier.READABLE
    assert _tier_of(text, "Gravel bars") is ReadTier.READABLE


def test_an_editor_role_word_before_the_title_is_never_read_as_the_title() -> None:
    text = (
        "1. Quorvan, K., Brenhaus, T.: Drift of fine sediment in quiet rivers. Zelt. Riv. Lett. 12(3), 45–67 (2011)\n"
        "2. Ostlund, A., Teague, M. eds: Essays on lowland floods. North Shore Press (2012)\n"
        "3. Mirren, J., Halvo, P.: Gravel bars after spring floods. Zelt. Riv. Lett. 14(2), 10–19 (2013)\n"
    )
    assert _tier_of(text, "Essays on lowland") is not ReadTier.READABLE


@pytest.mark.parametrize("bracket", ["(Cambridge, MA: North Shore Press)", "(Zeltport: Harbour Lane Books)"])
def test_a_place_and_a_publisher_in_brackets_end_the_title(bracket: str) -> None:
    text = (
        "Mirren, J. (2010). Gravel bars after spring floods. Journal of Zeltic Rivers, 14(2), 10–19.\n"
        f"Ostlund, A. (2012). Bank vegetation and lowland floods {bracket}, 1–9.\n"
        "Quorvan, K. (2011). Drift of fine sediment in quiet rivers. Journal of Zeltic Rivers, 12(3), 45–67.\n"
    )
    title = _readable_title(text, "Bank vegetation")
    assert title is None or ":" not in title


@pytest.mark.parametrize("bracket", ["(Amphibia: Anura)", "(Part II: Gravel Bars)", "(Zeltport: Harbour)"])
def test_a_pair_of_terms_in_brackets_stays_in_the_title(bracket: str) -> None:
    text = (
        "Mirren, J. (2010). Gravel bars after spring floods. Journal of Zeltic Rivers, 14(2), 10–19.\n"
        f"Ostlund, A. (2012). Bank vegetation and lowland floods {bracket}. Journal of Zeltic Rivers, 13(1), 1–9.\n"
        "Quorvan, K. (2011). Drift of fine sediment in quiet rivers. Journal of Zeltic Rivers, 12(3), 45–67.\n"
    )
    assert _tier_of(text, "Bank vegetation") is ReadTier.READABLE


def test_a_thesis_note_at_the_end_of_the_title_leaves_the_title_end_a_guess() -> None:
    text = (
        "[1] K. Quorvan, Drift of Fine Sediment in Quiet Rivers, Zelt. Riv. Lett. 12, 45 (2011).\n"
        "[2] A. Ostlund, Bank Vegetation and Lowland Floods, PhD thesis, University of Zeltia, 2012.\n"
        "[3] J. Mirren, Gravel Bars after Spring Floods, Zelt. Riv. Lett. 14, 10 (2013).\n"
        "[4] P. Halvo, Spring Floods in the Zeltic Lowlands, PhD thesis, Zeltport Library, 2014.\n"
    )
    for needle in ("Bank Vegetation", "Spring Floods in"):
        title = _readable_title(text, needle)
        assert title is None or "thesis" not in title


def test_a_quoted_title_followed_by_a_venue_is_never_readable() -> None:
    text = (
        "1. K. Quorvan, “Drift of fine sediment,” Zelt. Riv. Lett. 12, 45–67 (2011).\n"
        "2. A. Ostlund, “Bank vegetation” in Advances in Quiet Rivers 4 (North Shore Press, 2012), pp. 1–9.\n"
        "3. J. Mirren, “Gravel bars after spring floods,” Zelt. Riv. Lett. 14, 10–19 (2013).\n"
    )
    assert _tier_of(text, "Bank vegetation") is not ReadTier.READABLE


@pytest.mark.parametrize(
    ("title", "fires"),
    [
        ("Bank Vegetation and Lowland Floods (Cambridge, MA: North Shore Press)", True),
        ("Bank Vegetation and Lowland Floods (Zeltport: Harbour Lane Books).", True),
        ("Bank Vegetation and Lowland Floods (Amphibia: Anura)", False),
        ("Bank Vegetation and Lowland Floods (Part II: Gravel Bars)", False),
        ("Bank Vegetation and Lowland Floods (Book 2: Gravel Bars)", False),
    ],
)
def test_the_bracket_imprint_shape(title: str, fires: bool) -> None:
    assert caps_fields._imprint_in_brackets(title) is fires


@pytest.mark.parametrize(
    ("title", "fires"),
    [
        ("Bank Vegetation and Lowland Floods, PhD thesis", True),
        ("Bank vegetation and lowland floods. Master's dissertation", True),
        ("A thesis on lowland floods", False),
        ("Doctoral theses in lowland hydrology", False),
    ],
)
def test_the_work_note_shape(title: str, fires: bool) -> None:
    assert (caps_fields._WORK_NOTE_TAIL_RE.search(title) is not None) is fires


@pytest.mark.parametrize(
    ("title", "fires"),
    [
        ("eds: Essays on lowland floods", True),
        ("(Hrsg.) Essays on lowland floods", True),
        ("Editions of lowland songs", False),
        ("Ed Quorvan and the lowland floods", False),
    ],
)
def test_the_role_word_shape(title: str, fires: bool) -> None:
    assert (caps_fields._ROLE_HEAD_RE.match(title) is not None) is fires


@pytest.mark.parametrize(
    ("title", "fires"),
    [
        ("“Bank vegetation” in Advances in Quiet Rivers 4", True),
        ("“Love and floods” in the classroom: planting seeds", False),
        ("“Bank vegetation” and lowland floods", False),
    ],
)
def test_the_quoted_title_and_venue_shape(title: str, fires: bool) -> None:
    assert (caps_fields._QUOTED_THEN_VENUE_RE.match(title) is not None) is fires


def test_a_second_journal_with_a_year_before_the_locators_leaves_the_title_end_a_guess() -> None:
    text = (
        "(1) Quorvan, K.; Brenhaus, T. Drift of Fine Sediment in Quiet Rivers. Journal of Zeltic Rivers 2011, 12 (3), 45–67.\n"
        "(2) Ostlund, A.; Teague, M. Commentary: Bank Vegetation and Floods. A Reply to Mirren (2017). "
        "Journal of Zeltic Rivers 2017, 58 (6), 731–733.\n"
        "(3) Mirren, J.; Halvo, P. Gravel Bars after Spring Floods. Journal of Zeltic Rivers 2013, 14 (2), 10–19.\n"
    )
    assert _tier_of(text, "Bank Vegetation") is not ReadTier.READABLE
    assert _tier_of(text, "Gravel Bars") is ReadTier.READABLE


def test_a_place_and_years_between_the_journal_and_its_volume_leave_the_title_end_a_guess() -> None:
    text = (
        "[1] K. Quorvan, Drift of fine sediment in quiet rivers, Zelt. Riv. Lett. 12, 45 (2011).\n"
        "[2] A. Ostlund and M. Teague, Bank vegetation and lowland floods in the Zeltic Basin, Zeltia, "
        "2014–2017, Rivers 11, E342 (2019).\n"
        "[3] J. Mirren, Gravel bars after spring floods, Zelt. Riv. Lett. 14, 10 (2013).\n"
    )
    assert _tier_of(text, "Bank vegetation") is not ReadTier.READABLE


def test_an_apostrophe_is_not_the_end_of_a_quoted_title() -> None:
    text = (
        "Quorvan, K. 2011. ‘Drift of Fine Sediment in Quiet Rivers.’ Journal of Zeltic Rivers 12(3):45–67.\n"
        "Ostlund, A., and M. Teague. 2014. ‘Farmers’ Bank Vegetation and Lowland Floods: Associations "
        "with Spring Peaks.’ Journal of Zeltic Rivers 40(3). doi:10.9999/a.2.\n"
        "Mirren, J. 2013. ‘Gravel Bars after Spring Floods.’ Journal of Zeltic Rivers 14(2):10–19.\n"
    )
    assert _tier_of(text, "Farmers") is not ReadTier.READABLE
    assert _tier_of(text, "Gravel Bars") is ReadTier.READABLE


@pytest.mark.parametrize(
    ("title", "fires"),
    [
        ("Bank Vegetation and Lowland Floods, PhD thesis, Zeltport Library", True),
        ("Writing a PhD thesis on lowland floods", False),
    ],
)
def test_a_thesis_note_inside_the_title_shape(title: str, fires: bool) -> None:
    assert (caps_fields._WORK_NOTE_TAIL_RE.search(title) is not None) is fires


@pytest.mark.parametrize(
    ("title", "fires"),
    [
        ("Floods in the Zeltic lowlands, 1981-1986. on-line edition of the parish office", True),
        ("Floods in the Zeltic lowlands, 1981-1986. A survey", False),
        ("Lowland floods of 1986 and their memory", False),
    ],
)
def test_a_year_that_ends_a_sentence_shape(title: str, fires: bool) -> None:
    assert (caps_fields._YEAR_SENTENCE_END_RE.search(title) is not None) is fires
