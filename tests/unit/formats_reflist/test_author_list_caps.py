# ruff: noqa: RUF001
"""Author-list checks of :mod:`citeproof.formats.reflist.caps_authors`, every grammar.

The rest of an author list read as the title (names glued together without separators, the
initials of a name printed without full stops, a name of the list form inside the title, a
group author, a quoted nickname) and a translator's note left in the title lower the title, so
the reference is never read ``readable``. Every rule has a list it applies to and one it leaves
alone. The names and titles here are made up."""

from __future__ import annotations

import dataclasses

import pytest

from citeproof.core.refparse.authors import ParsedReference
from citeproof.core.refparse.detect import parse_reference
from citeproof.core.refparse.numeric import PlainText
from citeproof.formats.reflist import ReflistReading, read_reference_list
from citeproof.formats.reflist.caps_authors import AUTHOR_CAP_RULES, _glued, author_list_checks
from citeproof.model.enums import ReadTier
from tests.unit.formats_reflist.helpers import words


def _read(*lines: str) -> ReflistReading:
    return read_reference_list("\n".join(lines) + "\n", words=words())


def _entry_of(reading: ReflistReading, needle: str) -> tuple[ReadTier, tuple[str, ...]]:
    for e in reading.entries:
        if needle in e.raw_text:
            return e.tier, e.reasons
    raise AssertionError(f"no entry holds {needle!r}")


def test_rule_ids() -> None:
    assert len(AUTHOR_CAP_RULES) == len(set(AUTHOR_CAP_RULES))
    assert all(r.startswith("authors.") and r.endswith("@1") for r in AUTHOR_CAP_RULES)


@pytest.mark.parametrize(
    "word", ["AnnaBeatrix", "MüllerCarlos", "Ortega-RuizLena", "TomasOkafor", "ÉmileBrun"]
)
def test_glued_name_parts(word: str) -> None:
    assert _glued(word)


@pytest.mark.parametrize(
    "word",
    [
        *("MacDonald", "McKenzie", "DeAngelis", "VanDyke", "BouJaoude", "DiNapoli", "LeBlanc", "FitzGerald"),
        *("Smith", "O'Neill", "iPhone", "GaN", "DNA", "Ortega-Ruiz", "McDonald-Hart"),
    ],
)
def test_not_glued(word: str) -> None:
    assert not _glued(word)


_ACM_CONTEXT = (
    "[1] Rhea Lindqvist and Tomas Okafor. 2015. Fish oil intake and memory in older adults. "
    "Journal of Aging Research 12, 3 (2015), 45–50.",
    "[3] Petra Brandt. 2019. Seasonal flooding of northern lakes. Hydrology Letters 3, 1 (2019), 1–9.",
    "[4] Kenji Ito and Rhea Lindqvist. 2020. Small boats on large rivers. River Studies 8, 2 (2020), 10–19.",
)


def test_glued_names_after_a_family_name_are_not_read() -> None:
    reading = _read(
        _ACM_CONTEXT[0],
        "[2] Kowalski, AnnaBeatrix MüllerCarlos van der Berg. 2011. Harbour towns of the Baltic.",
        *_ACM_CONTEXT[1:],
    )
    tier, reasons = _entry_of(reading, "Kowalski")
    assert tier is not ReadTier.READABLE
    assert "author_list_shape_irregular" in reasons
    assert _entry_of(reading, "Petra Brandt")[0] is ReadTier.READABLE


def test_glued_names_before_a_comma_title_are_not_read() -> None:
    reading = _read(
        "[1] R. Lindqvist and T. Okafor, Fish oil intake and memory in older adults. 2015.",
        "[2] Kowalski, AnnaBeatrix MüllerCarlos van der Berg, Harbour towns of the Baltic. 2011.",
        "[3] P. Brandt, Seasonal flooding of northern lakes. 2019.",
        "[4] K. Ito and R. Lindqvist, Small boats on large rivers. 2020.",
    )
    assert _entry_of(reading, "Kowalski")[0] is not ReadTier.READABLE


def test_capitalised_compound_in_a_title_after_a_full_name_is_read() -> None:
    reading = _read(
        _ACM_CONTEXT[0],
        "[2] Anna Kowalski. 2011. JavaScript Patterns for small teams. Software Letters 4, 2 (2011), 1–9.",
        *_ACM_CONTEXT[1:],
    )
    assert _entry_of(reading, "Kowalski")[0] is ReadTier.READABLE


_ACS_CONTEXT = (
    "(1) Lindqvist, R.; Okafor, T. Fish Oil Intake and Memory in Older Adults. J. Aging Res. 2015, 12, 45–50.",
    "(3) Brandt, P. Seasonal Flooding of Northern Lakes. Hydrol. Lett. 2019, 3, 1–9.",
    "(4) Ito, K.; Lindqvist, R. Small Boats on Large Rivers. River Stud. 2020, 8, 10–19.",
)


@pytest.mark.parametrize(
    "line",
    [
        "(2) Kowalczyk, R Ocean Currents of the North Atlantic. Mar. Lett. 2011, 5, 20–29.",
        "(2) Kowalczyk, R T Ocean Currents of the North Atlantic. Mar. Lett. 2011, 5, 20–29.",
    ],
)
def test_initials_without_full_stops_are_not_read_into_the_title(line: str) -> None:
    reading = _read(_ACS_CONTEXT[0], line, *_ACS_CONTEXT[1:])
    assert _entry_of(reading, "Kowalczyk")[0] is not ReadTier.READABLE


def test_a_title_after_a_one_word_author_and_the_year_is_read() -> None:
    reading = _read(
        "Lindqvist, R. (2015). Fish oil intake and memory. Journal of Aging Research, 12(3), 45–50.",
        "Kowalczyk. (2011). A history of the harbour towns. Baltic Studies, 5(2), 20–29.",
        "Brandt, P. (2019). Seasonal flooding of northern lakes. Hydrology Letters, 3(1), 1–9.",
    )
    tier, reasons = _entry_of(reading, "Kowalczyk")
    assert "title_starts_with_name" not in reasons
    assert tier is ReadTier.READABLE


def test_upper_case_family_name_the_grammar_did_not_take_is_not_the_title() -> None:
    # a short family name in capitals reads like a block of initials, so the list stops there
    line = "(2) KOWALCZYK, R., ÖST, J. and HADDAD, T. Ocean Currents of the North. Mar. Lett. 2011, 5, 20–29."
    reading = _read(_ACS_CONTEXT[0], line, *_ACS_CONTEXT[1:])
    assert _entry_of(reading, "Ocean Currents")[0] is not ReadTier.READABLE


def test_name_after_a_semicolon_the_grammar_did_not_read_is_not_the_title() -> None:
    reading = _read(
        "Lindqvist, R.; Okafor, T. Fish Oil Intake and Memory in Older Adults. J. Aging Res. 2015, 12, 45–50.",
        "Kowalczyk, R.; Moreau, J; Haddad, T.; Novak, J. Ocean Currents of the North. Mar. Lett. 2011, 5, 20–29.",
        "Brandt, P. Seasonal Flooding of Northern Lakes. Hydrol. Lett. 2019, 3, 1–9.",
    )
    tier, reasons = _entry_of(reading, "Ocean Currents")
    assert tier is not ReadTier.READABLE
    assert "title_starts_with_name" in reasons


def test_initials_and_a_family_name_after_and_inside_the_title() -> None:
    reading = _read(
        "[1] R. Lindqvist and T. Okafor, Fish oil intake and memory, J. Aging Res. 12, 45 (2015).",
        "[2] Rhea Lindqvist, T. Okafor, and K. J. Ito, Ocean currents of the north, Mar. Lett. 5, 20 (2011).",
        "[3] P. Brandt, Seasonal flooding of northern lakes, Hydrol. Lett. 3, 1 (2019).",
        "[4] K. Ito and R. Lindqvist, Small boats on large rivers, River Stud. 8, 10 (2020).",
    )
    tier, _ = _entry_of(reading, "Ocean currents")
    assert tier is not ReadTier.READABLE


def test_a_title_with_a_comma_and_a_capital_word_is_read() -> None:
    reading = _read(
        "Lindqvist, R. (2015). Fish oil intake and memory. Journal of Aging Research, 12(3), 45–50.",
        "Kowalczyk, R. (2011). Gdansk, a harbour town in transition. Baltic Studies, 5(2), 20–29.",
        "Brandt, P. (2019). Seasonal flooding of northern lakes. Hydrology Letters, 3(1), 1–9.",
    )
    assert _entry_of(reading, "Gdansk")[0] is ReadTier.READABLE


_VANCOUVER_CONTEXT = (
    "1. Lindqvist R, Okafor T. Fish oil intake and memory in older adults. J Aging Res. 2015;12(3):45-50.",
    "3. Brandt P. Seasonal flooding of northern lakes. Hydrol Lett. 2019;3(1):1-9.",
    "4. Ito K, Lindqvist R. Small boats on large rivers. River Stud. 2020;8(2):10-19.",
)


def _with_title(text: str, title: str) -> ParsedReference:
    """The reading of ``text`` with ``title`` (a part of it) as the title field."""
    p = parse_reference(text, "vancouver", plain=PlainText())
    s = text.index(title)
    fields = tuple(
        dataclasses.replace(f, value=title, span=(s, s + len(title))) if f.name == "title" else f
        for f in p.fields
    )
    return dataclasses.replace(p, fields=fields)


@pytest.mark.parametrize(
    "group", ["Northern Lakes Cohort Study Group", "NOLAKE Investigators", "The Lakes Trial Collaboration"]
)
def test_group_author_read_as_the_title(group: str) -> None:
    text = f"Moreau JP, Haddad T, Novak J, et al. {group}. Fish oil and lake fishermen. J Aging Res. 2016;13(1):5-9."
    reasons = [r for r, _ in author_list_checks(_with_title(text, group), text)]
    assert reasons == ["title_starts_with_name"]


@pytest.mark.parametrize("title", ["The default mode network", "Small groups", "The Peer Group"])
def test_title_ending_in_a_group_word(title: str) -> None:
    text = f"Moreau JP, Haddad T. {title}. Fish oil and lake fishermen. J Aging Res. 2016;13(1):5-9."
    assert author_list_checks(_with_title(text, title), text) == []


@pytest.mark.parametrize(
    "title", ["The default mode network", "Small groups in the classroom", "The peer group"]
)
def test_a_title_ending_in_a_group_word_is_read(title: str) -> None:
    reading = _read(
        _VANCOUVER_CONTEXT[0],
        f"2. Moreau JP, Haddad T. {title}. J Aging Res. 2016;13(1):5-9.",
        *_VANCOUVER_CONTEXT[1:],
    )
    assert _entry_of(reading, "Moreau JP")[0] is ReadTier.READABLE


def test_quoted_nickname_with_its_full_stop_is_not_the_title() -> None:
    reading = _read(
        _VANCOUVER_CONTEXT[0],
        "2. Okafor N “Ike.” Fish oil intake and lake fishermen. J Aging Res. 2016;13(1):5-9.",
        *_VANCOUVER_CONTEXT[1:],
    )
    assert _entry_of(reading, "Ike")[0] is not ReadTier.READABLE


def test_a_short_quoted_title_after_initials_is_read() -> None:
    reading = _read(
        "Lindqvist, R., and T. Okafor. “Fish Oil and Memory.” Journal of Aging Research 12, no. 3 (2015): 45–50.",
        "Kowalczyk, R. “Foreword.” Baltic Studies 5, no. 2 (2011): 20–29.",
        "Brandt, P. “Seasonal Flooding of Northern Lakes.” Hydrology Letters 3, no. 1 (2019): 1–9.",
    )
    assert _entry_of(reading, "Foreword")[0] is ReadTier.READABLE


@pytest.mark.parametrize("note", ["(K. Ito, Trans.)", "(trans. K. Ito)", "(K. Ito, Translator)"])
def test_translator_note_left_in_the_title(note: str) -> None:
    reading = _read(
        "Lindqvist, R. (2015). Fish oil intake and memory. Journal of Aging Research, 12(3), 45–50.",
        f"Kowalczyk, R. (2011). Harbour towns of the Baltic {note}. Northern Press.",
        "Brandt, P. (2019). Seasonal flooding of northern lakes. Hydrology Letters, 3(1), 1–9.",
    )
    assert _entry_of(reading, "Kowalczyk")[0] is not ReadTier.READABLE


def test_edition_note_is_not_a_translator_note() -> None:
    from citeproof.formats.reflist.caps_authors import _TRANSLATOR_NOTE_RE

    assert _TRANSLATOR_NOTE_RE.search("Harbour towns of the Baltic (2nd ed.)") is None
    assert _TRANSLATOR_NOTE_RE.search("Harbour towns (Vol. 2)") is None


def test_et_al_without_full_stop_ends_the_names_of_a_pasted_reference() -> None:
    from citeproof.core.refparse.authors import parse_authors

    text = "Moreau JP, Haddad T, Novak J, et al Fish oil and lake fishermen. J Aging Res. 2016;13(1):5-9."
    pasted = parse_authors(text, prefer=("vancouver",), plain=True)
    assert pasted is not None
    assert [p.person.family for p in pasted.persons] == ["Moreau", "Haddad", "Novak"]
    assert pasted.truncated
    assert text[pasted.end :].lstrip().startswith("Fish oil")
    # a PDF or a .bbl is read as before: the grammar does not end the list there
    assert (
        parse_authors(text, prefer=("vancouver",)) is None
        or not parse_authors(text, prefer=("vancouver",)).truncated
    )
    # "et al" followed by a lower-case word is not the end of the names
    assert parse_authors("Moreau JP, et al and the rest. Title.", prefer=("vancouver",), plain=True) is None


def test_et_al_without_full_stop_in_a_pasted_list() -> None:
    reading = _read(
        _VANCOUVER_CONTEXT[0],
        "2. Moreau JP, Haddad T, Novak J, et al Fish oil and lake fishermen. J Aging Res. 2016;13(1):5-9.",
        *_VANCOUVER_CONTEXT[1:],
    )
    for e in reading.entries:
        if "Moreau" in e.raw_text:
            assert e.tier is ReadTier.READABLE
            assert e.parsed.value("title") == "Fish oil and lake fishermen"


def _reasons(text: str, grammar: str) -> list[str]:
    return [
        reason for reason, _ in author_list_checks(parse_reference(text, grammar, plain=PlainText()), text)
    ]


def test_a_family_name_initial_and_comma_title_word_is_not_read_as_a_direct_name() -> None:
    # "Okafor C." is a family name with its initial; "Weather," is the first word of the title,
    # not a family name after the given names "Okafor C."
    text = "Okafor C. Weather, maps and the arctic sea. Polar Rev 2010; 4: 3-7."
    assert "title_starts_with_name" in _reasons(text, "natbib")


def test_a_vancouver_list_ending_in_one_initial_before_a_comma_title_is_read() -> None:
    text = "Ito K, Brandt P, Lindqvist S. Weather, Maps and Sea Ice. Polar Rev. 2010;4:3-7."
    assert _reasons(text, "vancouver") == []
    reading = _read(_VANCOUVER_CONTEXT[0], "2. " + text, *_VANCOUVER_CONTEXT[1:])
    assert _entry_of(reading, "Weather, Maps")[0] is ReadTier.READABLE


def test_an_initial_after_a_direct_name_belongs_to_the_next_family_name() -> None:
    text = (
        "[2] Mei Lin, B. Kowalczyk, Modelling capacities of fuzzy relation models, in: The 9th "
        "Conference on Fuzzy Systems, IEEE, 2003: pp. 43–45."
    )
    assert "title_starts_with_name" in _reasons(text, "elsevier-num")


def test_an_inverted_one_word_family_and_initial_before_a_comma_title_is_read() -> None:
    text = "Brandt, P. Weather, Maps and Sea Ice. Polar Press, 2010."
    assert _reasons(text, "mla") == []


def test_names_joined_by_an_ampersand_before_the_year_are_not_the_title() -> None:
    text = "[2] Okafor, Chidi & Mei-ling Tan. 2010. Weather maps and the arctic sea. Polar Review 4. 3–7."
    # the rest of the names (after the mononym "Okafor") taken as the title
    p = parse_reference(text, "acm", plain=PlainText())
    s = text.index("Chidi")
    title = "Chidi & Mei-ling Tan"
    fields = tuple(
        dataclasses.replace(f, value=title, span=(s, s + len(title))) if f.name == "title" else f
        for f in p.fields
    )
    forced = dataclasses.replace(p, fields=fields)
    assert "title_starts_with_name" in [r for r, _ in author_list_checks(forced, text)]


@pytest.mark.parametrize(
    "line",
    [
        "Brandt, Paul. Ice and Water. 1986.",
        "Brandt, P. Rivers, Lakes and Sea Ice. 1990. Polar Press, PhD thesis.",
    ],
)
def test_a_capitalised_title_before_the_year_is_read(line: str) -> None:
    assert "title_starts_with_name" not in _reasons(line, "mla")


def test_inverted_name_with_dotted_initials_before_a_colon_is_not_the_title() -> None:
    text = (
        "1. Kowalski, A.B., Mei-Ling Tan, Ortega, J.K.: Graph sketches: a layered approach for "
        "sparse networks. In: 3rd International Conference on Networks, pp. 12–20. IEEE (2006)"
    )
    assert "title_starts_with_name" in _reasons(text, "lncs")
