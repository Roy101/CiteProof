# ruff: noqa: RUF001
"""More field-boundary checks of :mod:`citeproof.formats.reflist.caps_fields`, written from the
shapes of house styles the list grammars are not built on: a locator label or a volume run into
the title, an abbreviated journal cut at its first full stop, a group author in the middle of a
list, a translator's note, a part number after the title, a word broken at a line end and
locators that belong to another group of the reference. Each check only lowers a confidence, so
the reference is never read ``readable`` with that title; a near shape that is not ambiguous
stays readable. Names, titles and venues are made up; the cases follow the patterns, not any
real reference."""

from __future__ import annotations

import pytest

from citeproof.formats.reflist import caps_fields, read_reference_list
from citeproof.formats.reflist.caps_fields import FIELD_CAP_RULES
from citeproof.model.enums import ReadTier
from tests.unit.formats_reflist.helpers import words


def _entry(text: str, needle: str, style: str = "detect"):  # type: ignore[no-untyped-def]
    for e in read_reference_list(text, words=words(), style=style).entries:
        if needle in e.raw_text:
            return e
    raise AssertionError(f"no entry holds {needle!r}")


def _readable_title(text: str, needle: str, style: str = "detect") -> str | None:
    e = _entry(text, needle, style)
    if e.tier is not ReadTier.READABLE or e.parsed is None:
        return None
    f = e.parsed.field("title")
    return None if f is None else f.value


def test_the_new_rule_ids_are_listed() -> None:
    for rule in (
        "fields.label_tail@1",
        "fields.locators_without_container@1",
        "fields.abbreviation_cut@1",
        "fields.volume_before_venue@1",
        "fields.initials_tail@1",
        "fields.role_note@1",
        "fields.part_numeral_after@1",
        "fields.broken_word@1",
        "fields.unread_before_year@1",
        "fields.unread_between_locators@1",
        "fields.abbreviation_end@1",
        "fields.name_list_title@1",
        "fields.serial_tail@1",
        "fields.number_after@1",
        "fields.in_venue_tail@1",
        "fields.empty_or_edition@1",
        "fields.given_colon_head@1",
        "fields.inner_names@1",
        "fields.particle_inside_family@1",
    ):
        assert rule in FIELD_CAP_RULES


# -- a locator label after a comma ends the title -------------------------------------------------

_GEO = [
    "Quorvan, T., and Brenhaus, K., 2004, Gravel bars of braided lowland rivers: Zeltic Earth Letters, v. 12, p. 45–67.",
    "Ostlund, A., 2009, Peat growth under floating mats: Annals of the Lowland Survey, v. 3, p. 1–19.",
    "Teague, M., Orvanto, I., and Ekk, P., 2015, Frost heave in fen soils: Lowland Science, v. 8, p. 100–112.",
]


@pytest.mark.parametrize("needle", ["Gravel bars", "Peat growth", "Frost heave"])
def test_a_title_that_ends_with_a_volume_label_is_never_read(needle: str) -> None:
    title = _readable_title("\n".join(_GEO) + "\n", needle)
    assert title is None or not title.rstrip(". ").endswith((", v", ", p"))


def test_the_label_shapes() -> None:
    assert caps_fields._label_tail("Gravel bars: Zeltic Earth Letters, v")
    assert caps_fields._label_tail("A study of fens. Lowland Science, Avalon, n.")
    # a title that ends in a word that is also a label, without a comma before it
    assert not caps_fields._label_tail("The grammar of yes and no")
    assert not caps_fields._label_tail("Vitamin D and bone health")


# -- a volume printed before an abbreviated journal ----------------------------------------------

_LAW = [
    "1. Tessa Quorvan & Kai Brenhaus, Water Rights in Lowland Parishes, 46 Zelt. L. Rev. 871 (1974).",
    "2. Ilse Orvanto, Courts and Clerks of the Fen Towns, 12 Avalon Hist. Q. 101 (1988).",
    "3. Piet Ekk, A Short History of Drainage Boards, 7 Lowl. Stud. 33 (2001).",
]


@pytest.mark.parametrize("needle", ["Water Rights", "Courts and Clerks", "Drainage Boards"])
def test_a_volume_before_an_abbreviated_journal_is_never_read_into_the_title(needle: str) -> None:
    title = _readable_title("\n".join(_LAW) + "\n", needle)
    assert title is None or not any(ch.isdigit() for ch in title)


def test_a_container_that_starts_with_a_number_and_a_word_stays_possible() -> None:
    assert caps_fields._VOLUME_VENUE_HEAD_RE.match("56 Ann. Zelt. Hist") is not None
    assert caps_fields._VOLUME_VENUE_HEAD_RE.match("50 Years of Lowland Science") is None
    assert caps_fields._VOLUME_VENUE_HEAD_RE.match("2012 Conference on Fen Hydrology") is None


# -- an abbreviated journal after a comma, cut at its first full stop -----------------------------

_AGU_LIKE = [
    "Quorvan, T., and K. Brenhaus (1999), Sediment budgets of small lowland catchments, Zelt. Riv., 51(2), 1198–1204.",
    "Ostlund, A. (2004), Peat growth beneath floating mats in quiet fens, Lowl. Ecol. Lett., 7(1), 12–30.",
    "Teague, M., I. Orvanto, and P. Ekk (2011), Frost heave in fen soils of the northern plain, Avalon, 3(4), 5–9.",
]


@pytest.mark.parametrize("needle", ["Sediment budgets", "Peat growth", "Frost heave"])
def test_a_journal_after_a_comma_is_never_read_into_the_title(needle: str) -> None:
    title = _readable_title("\n".join(_AGU_LIKE) + "\n", needle)
    assert title is None or "," not in title


def test_a_place_name_after_a_comma_and_a_full_journal_stays_readable() -> None:
    text = (
        "Quorvan, T., & Brenhaus, K. (2015). Flood marks in the parish of Avalon, Northland. "
        "Journal of Lowland Rivers, 12(3), 45–67.\n"
    )
    assert _readable_title(text, "Flood marks") == "Flood marks in the parish of Avalon, Northland"


# -- a group author in the middle of a list -------------------------------------------------------

_GROUP_MID = [
    "Quorvan, T., K. Brenhaus, Lowland Drainage Board, and A.-M. Ostlund. 2004. Peat growth beneath floating mats. "
    "Journal of Fen Studies 12:45–67.",
    "Teague, M., and I. Orvanto. 2009. Frost heave in fen soils. Journal of Fen Studies 13:1–9.",
]


def test_names_after_a_group_in_the_middle_of_a_list_are_never_read_as_the_title() -> None:
    title = _readable_title("\n".join(_GROUP_MID) + "\n", "Peat growth")
    assert title is None or title == "Peat growth beneath floating mats"
    assert _readable_title("\n".join(_GROUP_MID) + "\n", "Frost heave") == "Frost heave in fen soils"


def test_the_initials_tail_shape() -> None:
    assert caps_fields._INITIALS_TAIL_RE.search("Lowland Drainage Board, and A.-M") is not None
    assert caps_fields._INITIALS_TAIL_RE.search("Lowland Drainage Board & C") is not None
    # an acronym is no initial
    assert caps_fields._INITIALS_TAIL_RE.search("Factor models and AIC") is None


# -- a translator's or editor's note after a book title -------------------------------------------


@pytest.mark.parametrize(
    "note",
    [
        "Translated by Kai Brenhaus",
        "Edited by Kai Brenhaus",
        "Trans. Kai Brenhaus",
        "Übers. von Kai Brenhaus",
    ],
)
def test_a_translator_note_is_never_read_as_part_of_the_title(note: str) -> None:
    text = f"Quorvan, Tessa, and Ilse Orvanto. Rivers of the Fen Country. {note}. Avalon: Harbour Lane Books, 1998.\n"
    title = _readable_title(text, "Rivers of the Fen")
    assert title is None or "Brenhaus" not in title


# -- a part number right after the title ----------------------------------------------------------


def test_a_part_number_followed_by_a_comma_leaves_the_title_end_a_guess() -> None:
    text = (
        "Quorvan, T., Brenhaus, K., and Ostlund, A.: Notes on the sedges of the northern fens. II, "
        "Zelt. Riv. Lett., 5, 719–731, 1984.\n"
    )
    title = _readable_title(text, "Notes on the sedges")
    assert title is None or title.endswith("II")


# -- a word broken at a line end ------------------------------------------------------------------


def test_a_word_broken_at_a_line_end_leaves_the_title_end_a_guess() -> None:
    text = "Quorvan, T., & Brenhaus, K. (2011). Drift of fine sedi- ment in quiet rivers. Zelt Riv Lett, 12(3), 45–67.\n"
    assert _entry(text, "Drift").tier is not ReadTier.READABLE


def test_a_suspended_hyphen_is_no_broken_word() -> None:
    assert not caps_fields._broken_word("Pre- and post-flood sediment budgets")
    assert caps_fields._broken_word("Drift of fine sedi- ment in quiet rivers")
    assert caps_fields._broken_word("Mud of the dee- p-sea plains")


# -- locators of another group of the reference ---------------------------------------------------


def test_a_volume_read_after_the_pages_across_a_journal_is_never_read() -> None:
    text = (
        "1. Tessa Quorvan, Water Rights in Lowland Parishes, Ca. 1600-1900, 4 Avalon 447 (1956).\n"
        "2. Ilse Orvanto, Courts and Clerks of the Fen Towns, 12 Avalon Hist. Q. 101 (1988).\n"
    )
    title = _readable_title(text, "Water Rights")
    assert title is None or "1600" in title


def test_an_abbreviation_with_an_inner_full_stop_does_not_end_the_title() -> None:
    assert caps_fields._ABBREVIATION_END_RE.search("Seasonal moths, e.g") is not None
    assert caps_fields._ABBREVIATION_END_RE.search("Seasonal moths of the fens") is None


# -- the end of an author list read as the title --------------------------------------------------


def test_names_joined_by_and_after_a_comma_are_never_read_as_the_title() -> None:
    text = (
        "Ó Brannagh, Tessa and Kai Van Ekk. Rivers of the Fen Country. Avalon: Harbour Lane Books, 1997.\n"
        "Quorvan, Ilse. A Short History of Drainage Boards. Avalon: Harbour Lane Books, 2001.\n"
    )
    title = _readable_title(text, "Rivers of the Fen")
    assert title is None or title == "Rivers of the Fen Country"


def test_a_title_of_capitalised_words_after_initials_is_no_name_list() -> None:
    assert caps_fields._NAME_LIST_WORD_RE.fullmatch("design") is None
    text = (
        "[1] S. T. Quorvan, Drainage Design and Practice. Avalon: Harbour Lane Books, 1997.\n"
        "[2] I. Orvanto, Fen Towns and Their Clerks. Avalon: Harbour Lane Books, 2001.\n"
    )
    for e in read_reference_list(text, words=words(), style="detect").entries:
        assert e.parsed is not None
        f = e.parsed.field("title")
        assert f is not None and f.span is not None
        assert not caps_fields._name_list_title(e.parsed, e.raw_text, f.value.strip(), f.span[0])


# -- a container whose name holds a comma ---------------------------------------------------------


def test_a_serial_name_after_the_last_comma_of_a_title_is_a_guess() -> None:
    assert (
        caps_fields._SERIAL_TAIL_RE.search("Drift of fen sediments, Zeltic Transactions on Rivers")
        is not None
    )
    assert caps_fields._SERIAL_TAIL_RE.search("Drift of fen sediments, Lowland Journal of Work") is not None
    assert caps_fields._SERIAL_TAIL_RE.search("Letters to a young fen warden, 1820-1840") is None
    text = (
        "[1] T. Quorvan, K. Brenhaus, Drift of fen sediments in quiet rivers, Zeltic Transactions on Rivers, "
        "Lakes, and Fens 12, 345 (2019).\n"
        "[2] I. Orvanto, Ice jams on braided rivers, Lowland Letters 3, 12 (2001).\n"
    )
    title = _readable_title(text, "Drift of fen")
    assert title is None or "Transactions" not in title


def test_a_report_number_after_the_title_is_a_guess() -> None:
    text = (
        "[1] T. Quorvan, Fen Water Bulletin, No. 412, Lowland Survey Office, 2012.\n"
        "[2] I. Orvanto, Ice jams on braided rivers, Lowland Letters 3, 12 (2001).\n"
    )
    assert _entry(text, "Fen Water Bulletin").tier is not ReadTier.READABLE


@pytest.mark.parametrize(
    ("title", "guessed"),
    [
        ("Stable fen models: generalisation from one bog in ICML (3)", True),
        ("Contextual models of fen drainage In Lecture Notes in Fen Science", True),
        ("Malaria in SMEs and in villages", False),
        ("Drainage boards in Avalon", False),
    ],
)
def test_a_venue_after_in_at_the_end_of_a_title(title: str, guessed: bool) -> None:
    assert (caps_fields._IN_VENUE_TAIL_RE.search(title) is not None) is guessed


@pytest.mark.parametrize(
    ("title", "guessed"),
    [("The Rivers of the Fen. . 2nd", True), ("The Rivers of the Fen, 3rd", True), ("Rivers of 1860", False)],
)
def test_an_empty_segment_or_an_edition_ends_no_title(title: str, guessed: bool) -> None:
    assert (caps_fields._EMPTY_OR_EDITION_RE.search(title) is not None) is guessed


# -- the rest of a name list read as the title ----------------------------------------------------


def test_a_given_name_and_a_colon_after_a_comma_is_never_the_title() -> None:
    text = (
        "1. Ten Quorvan, Marit: Ice jams: notes on the braided rivers of the fens. Lowland Letters. 33, 1 (2007).\n"
        "2. Orvanto, Ilse: Rivers of the fen. Lowland Letters. 3, 2 (2001).\n"
    )
    title = _readable_title(text, "Ice jams")
    assert title is None or not title.startswith("Marit")


def test_a_given_name_after_initials_and_a_comma_stays_possible() -> None:
    # names printed with initials end before the comma: "J. Quorvan, Separation: ..."
    assert caps_fields._GIVEN_COLON_HEAD_RE.match("Separation: Anxiety and Anger") is not None
    text = (
        "[1] J. Quorvan, Separation: Fens and Rivers. Avalon: Harbour Lane, 1973.\n"
        "[2] I. Orvanto, Ice jams on braided rivers. Avalon: Harbour Lane, 2001.\n"
    )
    e = _entry(text, "Separation")
    assert e.parsed is not None
    f = e.parsed.field("title")
    assert f is not None and f.span is not None
    assert not caps_fields._given_colon_head(e.parsed, e.raw_text, f.value.strip(), f.span[0])


@pytest.mark.parametrize(
    "title",
    [
        "Fen Survey Collaborators; von Ekk, E.; van der Quorvan, D. A note on fen maps",
        "St. Orvanto, H. Mt. Avalon lava flows and their mosses",
        "VON EKK, Dmitri et QUORVAN, Sofía",
    ],
)
def test_more_names_inside_a_title(title: str) -> None:
    assert caps_fields._INNER_NAMES_RE.search(title) is not None


@pytest.mark.parametrize(
    "title",
    ["Rivers, lakes; fens, and bogs", "St. Avalon and the fen: a history", "VON EKK AND THE FENS"],
)
def test_titles_with_commas_and_capitals_are_not_names(title: str) -> None:
    assert caps_fields._INNER_NAMES_RE.search(title) is None


def test_a_particle_inside_the_first_family_lowers_the_names() -> None:
    text = (
        "Ruiz de Quorvan, Marit, Kai Brenhaus, and Ilse Orvanto. Rivers of the Fen. Avalon: Harbour Lane, 2001.\n"
        "Ekk, Piet. Ice Jams on Braided Rivers. Avalon: Harbour Lane, 2004.\n"
    )
    e = _entry(text, "Rivers of the Fen")
    assert e.parsed is not None
    if e.parsed.authors is not None and e.parsed.authors.persons:
        first = e.parsed.authors.persons[0].person
        if not (first.family or "").startswith("Ruiz"):
            assert e.tier is not ReadTier.READABLE


def test_a_name_with_an_inner_capital_is_a_name_word() -> None:
    assert caps_fields._NAME_LIST_WORD_RE.fullmatch("DeQuorvan") is not None
    assert caps_fields._NAME_LIST_WORD_RE.fullmatch("McEkk") is not None
    assert caps_fields._NAME_LIST_WORD_RE.fullmatch("DNA") is None
