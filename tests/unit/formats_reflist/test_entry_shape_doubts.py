# ruff: noqa: RUF001
"""Shapes of a reference whose first words, author list or title end cannot be told apart from
another reading, written from the patterns, not from any real reference:

* a reference with no author that opens with its title (``Word X: subtitle. (Year).``, the APA
  form for a work with no author, or a title-first list): the first words are not a name
  (``authors.title_head_name@1``);
* a group author after the persons, set off by a semicolon (``Name A, Name B; Group. Title.``,
  the Vancouver/ICMJE form) (``authors.semicolon_segment@1``);
* the ISO 690 list ``FAMILY, Given, Given FAMILY <joiner> Given FAMILY.`` with a joiner in any
  language (``authors.caps_family_run@1``);
* a unit after a number (``45 °C.``) or a part numeral after a comma (``..., I.``) followed by a
  capitalised run: the title ends there (``fields.unit_stop@1``);
* names printed family-first without a comma (``Zhang Wei, Li Na``): the order of the name
  parts is not shown (``caps.name_order_unknown@1``);
* a title read from between single quotation marks that keeps an inner one of the same kind at
  its start (``caps.quote_left@1``).

Each check only lowers a confidence; a near shape that is not ambiguous stays readable. Names,
titles and venues are made up."""

from __future__ import annotations

import pytest

from citeproof.formats.reflist import read_reference_list
from citeproof.formats.reflist.caps_authors import AUTHOR_CAP_RULES
from citeproof.formats.reflist.caps_fields import FIELD_CAP_RULES
from citeproof.model.enums import ReadTier
from tests.unit.formats_reflist.helpers import words


def _entry(text: str, needle: str):  # type: ignore[no-untyped-def]
    for e in read_reference_list(text, words=words()).entries:
        if needle in e.raw_text:
            return e
    raise AssertionError(f"no entry holds {needle!r}")


def _readable(text: str, needle: str) -> bool:
    return _entry(text, needle).tier is ReadTier.READABLE


def test_the_rule_ids_are_listed() -> None:
    for rule in (
        "authors.title_head_name@1",
        "authors.semicolon_segment@1",
        "authors.caps_family_run@1",
    ):
        assert rule in AUTHOR_CAP_RULES


# -- a reference with no author opens with its title ---------------------------------------------

_APA_COMPANIONS = (
    "Quorvan, T., & Brenhaus, K. (2015). Willow roots in drained fens. Lowland Science, 13(1), 1–9.\n"
    "Ostlund, A. (2016). Moss cover after a summer fire. Zeltic Mire Letters, 4(2), 10–19.\n"
)


@pytest.mark.parametrize(
    "head",
    [
        "Vitamin K: A review of field trials",
        "Formula Q: On the first-order theory of meadows",
        "Peatland X: notes on a drained fen",
    ],
)
def test_an_apa_reference_with_no_author_is_never_read_with_its_title_head_as_a_name(head: str) -> None:
    text = _APA_COMPANIONS + f"{head}. (1932). Lowland Science, 64(2), 732–754.\n"
    e = _entry(text, head.split(":")[0])
    assert e.tier is not ReadTier.READABLE


def test_an_apa_reference_with_no_author_and_an_abbreviation_first_is_never_read() -> None:
    text = _APA_COMPANIONS + "Dr. Orvanto's dictionary revisited. (1980). Lowland Science, 83(1), 39–71.\n"
    assert not _readable(text, "Orvanto's")


@pytest.mark.parametrize("head", ["Vitamin K: a review of field trials", "Formula Q: on meadows of the fen"])
def test_a_title_first_reference_is_never_read_with_its_title_head_as_a_name(head: str) -> None:
    text = (
        f"{head}. Lowland Science 64 (1932): 732-754.\n"
        "Quorvan T, Brenhaus K (2015) Willow roots in drained fens. Lowland Science 13: 1-9.\n"
        "Ostlund A (2016) Moss cover after a summer fire. Zeltic Mire Letters 4: 10-19.\n"
    )
    assert not _readable(text, head.split(":")[0])


def test_compact_names_followed_by_the_year_stay_readable() -> None:
    text = (
        "Quorvan T, Brenhaus K (2015) Willow roots in drained fens. Lowland Science 13: 1-9.\n"
        "Ostlund A (2016) Moss cover after a summer fire. Zeltic Mire Letters 4: 10-19.\n"
        "Teague M (2017) Frost heave in fen soils. Lowland Science 8: 100-112.\n"
    )
    assert _readable(text, "Ostlund A")
    assert _readable(text, "Teague M")


# -- a group author set off by a semicolon --------------------------------------------------------

_VANCOUVER = (
    "2. Quorvan T, Brenhaus K. Willow roots in drained fens. Lowl Sci. 2015;13(1):1–9.\n"
    "3. Ostlund A. Moss cover after a summer fire. Zelt Mire Lett. 2016;4(2):10–19.\n"
)


@pytest.mark.parametrize(
    ("group", "title"),
    [
        ("Lowland Fen Monitoring Network", "Peat respiration at 45 °C"),
        ("Zeltic Peat Trialists", "Wave pumps on fen ditches: Vol. 2, control rules"),
        ("Avalon Wetland Panel", "Peat respiration in small ditches"),
    ],
)
def test_a_group_after_a_semicolon_is_never_read_as_the_title(group: str, title: str) -> None:
    text = f"1. Teague M, Orvanto I; {group}. {title}. Lowl Sci. 2015;70(7):471–476.\n" + _VANCOUVER
    assert not _readable(text, group)


def test_a_vancouver_list_without_a_group_stays_readable() -> None:
    text = (
        "1. Teague M, Orvanto I. Peat respiration in small ditches. Lowl Sci. 2015;70(7):471–476.\n"
        + _VANCOUVER
    )
    assert _readable(text, "Teague M")


# -- ISO 690 names with capital families and a joiner of any language -----------------------------

_ISO = (
    "QUORVAN, Tessa. Willow roots in drained fens. Lowland Science. 2015, 13(1), 1–9.\n"
    "OSTLUND, Anna. Moss cover after a summer fire. Zeltic Mire Letters. 2016, 4(2), 10–19.\n"
)


@pytest.mark.parametrize("joiner", ["a", "och", "y", "e", "i", "ve", "és", "en", "und"])
def test_iso_names_with_a_joiner_are_never_read_as_the_title(joiner: str) -> None:
    text = (
        f"TEAGUE, Mara, Ilse ORVANTO {joiner} Pell DE LA BRENNE. Peat depth along tidal creeks. "
        "Lowland Science. 1976, 131(12), 824–835.\n" + _ISO
    )
    assert not _readable(text, "TEAGUE, Mara")


@pytest.mark.parametrize("joiner", ["a", "och", "y"])
def test_iso_names_with_two_given_names_are_never_read_as_the_title(joiner: str) -> None:
    text = (
        f"TEAGUE, Mara, Ilse Marit ORVANTO {joiner} Pell BRENNE. Peat depth along tidal creeks. "
        "Lowland Science. 1976, 131(12), 824–835.\n" + _ISO
    )
    assert not _readable(text, "TEAGUE, Mara")


def test_a_title_opening_with_two_capitalised_words_and_an_acronym_stays_readable() -> None:
    text = _ISO + "TEAGUE, Mara. Peat Depth QRVN in tidal creeks. Lowland Science. 1976, 131(12), 824–835.\n"
    assert _readable(text, "Peat Depth QRVN in tidal creeks")


def test_iso_names_joined_by_commas_only_are_read_as_names() -> None:
    text = (
        "TEAGUE, Mara, Ilse ORVANTO, Pell BRENNE. Peat depth. Lowland Science. 1976, 131(12), 824–835.\n"
        + _ISO
    )
    e = _entry(text, "TEAGUE, Mara")
    if e.tier is ReadTier.READABLE and e.parsed is not None:
        assert e.parsed.value("title") == "Peat depth"


def test_a_title_with_an_acronym_after_a_word_stays_readable() -> None:
    text = _ISO + "TEAGUE, Mara. Improvements to QRVN. Lowland Science. 1976, 131(12), 824–835.\n"
    assert _readable(text, "Improvements to QRVN")


# -- a unit or a part numeral before the container --------------------------------------------------


@pytest.mark.parametrize(
    "title",
    [
        "Peat respiration at 45 °C",
        "Frost heave of fen soils at 300 K",
        "Kinship words in Old Zeltic, I",
    ],
)
@pytest.mark.parametrize(
    "venue",
    ["Review of Lowland Lexicography", "Population Peat Metrics Today", "Annals of the Zeltic Fen Society"],
)
def test_a_title_end_after_a_unit_or_a_numeral_is_never_read_with_the_container(
    title: str, venue: str
) -> None:
    text = _ISO.replace("QUORVAN, Tessa", "Quorvan, Tessa").replace("OSTLUND, Anna", "Ostlund, Anna") + (
        f"Teague, Mara. {title}. {venue}. 2016, vol. 71, no. 8, p. 1042–1060.\n"
    )
    e = _entry(text, "Teague, Mara")
    if e.tier is ReadTier.READABLE and e.parsed is not None:
        f = e.parsed.field("title")
        assert f is not None and venue not in (f.value or "")


def test_a_number_and_a_word_inside_a_title_stay_readable() -> None:
    text = (
        "Quorvan, Tessa. Willow roots in drained fens. Lowland Science. 2015, 13(1), 1–9.\n"
        "Ostlund, Anna. Moss cover after a summer fire. Zeltic Mire Letters. 2016, 4(2), 10–19.\n"
        "Teague, Mara. Peat respiration at 45 °C in drained fens. Lowland Science. 2016, 71(8), 1042–1060.\n"
    )
    assert _readable(text, "Teague, Mara")


# -- names printed family first without a comma ----------------------------------------------------


def test_family_first_names_joined_by_commas_are_never_read_at_high() -> None:
    text = (
        "Teague Mara, Orvanto Ilse. 1936. Peat depth along tidal creeks. Lowland Science, 35(4): 729-740.\n"
        "Quorvan Tessa, Brenhaus Kai, Ostlund Anna. 1913. Willow roots in drained fens. Lowland Science, 50(1): 356-396.\n"
        "Ekk Petra, O'Hallin Brenn. 1953. Moss cover after a summer fire. Zeltic Mire Letters, 26(10): 391-428.\n"
    )
    for needle in ("Teague Mara", "Quorvan Tessa", "Ekk Petra"):
        assert not _readable(text, needle)


def test_given_first_names_joined_by_and_stay_readable() -> None:
    text = (
        "Mara Teague and Ilse Orvanto. 2015. Peat depth along tidal creeks. In Proceedings of the Fen "
        "Workshop, pages 1–9.\n"
        "Tessa Quorvan, Kai Brenhaus, and Anna Ostlund. 2016. Willow roots in drained fens. In Proceedings "
        "of the Fen Workshop, pages 10–19.\n"
        "Petra Ekk and Brenn Hallin. 2017. Moss cover after a summer fire. In Proceedings of the Fen "
        "Workshop, pages 20–29.\n"
    )
    assert _readable(text, "Mara Teague")


# -- an outer quotation mark left in a single-quoted title -----------------------------------------


def test_a_single_quoted_title_with_an_inner_quotation_is_never_read_with_its_opening_mark() -> None:
    text = (
        "Teague, M. and Orvanto, I. (2016) 'Reading Ostlund in translation: 'Fen' and the Zeltic reader', "
        "Lowland Science, 111(12), pp. 274–305.\n"
        "Quorvan, T. and Brenhaus, K. (2015) 'Willow roots in drained fens', Lowland Science, 13(1), pp. 1–9.\n"
        "Ostlund, A. (2016) 'Moss cover after a summer fire', Zeltic Mire Letters, 4(2), pp. 10–19.\n"
    )
    e = _entry(text, "Teague, M.")
    if e.tier is ReadTier.READABLE and e.parsed is not None:
        f = e.parsed.field("title")
        assert f is not None and not (f.value or "").startswith("'")
    assert _readable(text, "Quorvan, T.")


# -- a volume, a supplement or the editors run into the venue; a count note ends the title -------


def test_the_field_rule_ids_are_listed() -> None:
    for rule in ("fields.container_tail@1", "fields.count_note@1"):
        assert rule in FIELD_CAP_RULES


def _venue_confidence(text: str, needle: str) -> str | None:
    e = _entry(text, needle)
    if e.tier is not ReadTier.READABLE or e.parsed is None:
        return None
    f = e.parsed.field("journal") or e.parsed.field("booktitle")
    return None if f is None else f.uncertainty.confidence.value


@pytest.mark.parametrize(
    "venue",
    [
        "Zelt Health Perspect 106, Suppl",
        "Zeltic Studies of the Fens s8-I (18)",
    ],
)
def test_a_venue_that_ends_with_a_volume_is_never_read_at_high(venue: str) -> None:
    text = _APA_COMPANIONS + f"Brenhaus, K. (1998). Peat cover after drainage. {venue}: 737–742.\n"
    assert _venue_confidence(text, "Brenhaus, K. (1998)") != "high"


@pytest.mark.parametrize(
    "venue",
    [
        "Proceedings of the Lowland Fen Workshop 2010",
        "Zeltic Mire Letters",
        "Physical Fen Review A",
        "Proceedings of the Fen Workshop - FEN '12",
        "Fifty Years of Fen Studies 1958-2008",
    ],
)
def test_a_venue_ending_in_a_year_or_a_letter_stays_readable(venue: str) -> None:
    text = _APA_COMPANIONS + f"Brenhaus, K. (1998). Peat cover after drainage. {venue}, 4(2), 737–742.\n"
    assert _readable(text, "Brenhaus, K. (1998)")


def test_a_book_title_with_its_editors_is_never_read_at_high() -> None:
    text = (
        "Quorvan, Tessa. 2015. “Willow Roots in Drained Fens.” Lowland Science 13 (1): 1–9.\n"
        "Ostlund, Anna. 2016. “Moss Cover after a Summer Fire.” Zeltic Mire Letters 4 (2): 10–19.\n"
        "Brenhaus, Kai, and Mara Teague. 2015. “Verb Order in Fen Dialects.” In Lowland speech in the "
        "21st century: Practices across small towns, ed. Ilse Orvanto, and Pell Brenne, 35–58. Zeltport: "
        "Fen Press.\n"
    )
    assert _venue_confidence(text, "Brenhaus, Kai") != "high"


def test_a_title_that_ends_with_a_count_note_is_never_read() -> None:
    text = (
        _APA_COMPANIONS
        + "Brenhaus, K., & Teague, M. (1971). Dictionary of the fen dialects (5 volumes.). Fen Press.\n"
    )
    assert not _readable(text, "Brenhaus, K., & Teague")


@pytest.mark.parametrize("venue", ["Fen Management (42)", "Transactions on Fen Theory IT-"])
def test_a_venue_with_a_bracketed_number_or_a_cut_volume_is_never_read_at_high(venue: str) -> None:
    text = _APA_COMPANIONS + f"Brenhaus, K. (1998). Peat cover after drainage. {venue}: 737–742.\n"
    assert _venue_confidence(text, "Brenhaus, K. (1998)") != "high"


_NUMERIC_COMMA = (
    "Arnott, R.D., Holm, K.L., A study of fen soils, J. Fen Res., 2010, vol. 3, no. 2, pp. 1–9.\n"
    "Quorvan, T., Brenhaus, K., Willow roots in drained fens, Lowl. Sci., 2015, vol. 13, no. 1, pp. 1–9.\n"
)


def test_a_journal_abbreviation_cut_at_its_first_stop_is_never_read_at_high() -> None:
    text = _NUMERIC_COMMA + (
        "Teague, M., Orvanto, I., Peat cover after drainage of raised fens, Zeltic. Prog., 2012, vol. 28, "
        "no. 2, pp. 364–371.\n"
    )
    e = _entry(text, "Teague, M.")
    assert e.tier is not ReadTier.READABLE or e.parsed.field("title").uncertainty.confidence.value != "high"


def test_a_venue_after_a_comma_and_in_is_a_guessed_title_end() -> None:
    text = _APA_COMPANIONS + (
        "Brenhaus, K. (2014). Generating fen data by swarm sampling, in Simulated Fen Studies. Zelt "
        "Fen Notes 8886, 1–9.\n"
    )
    e = _entry(text, "Brenhaus, K. (2014)")
    assert e.tier is not ReadTier.READABLE or e.parsed.field("title").uncertainty.confidence.value != "high"
