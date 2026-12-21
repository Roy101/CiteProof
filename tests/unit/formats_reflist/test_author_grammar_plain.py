# The typographic quotes and dashes of the styles are part of the fixtures.
# ruff: noqa: RUF001
"""Author-grammar and field rules that only a pasted reference uses (:class:`PlainText`).

Each rule reads one printed shape that the grammars left in doubt before, and has a fixture it
reads (title, first author and year at HIGH) and one it must keep doubting. Without the option
(a PDF or a ``.bbl``) every reading is what it was."""

from __future__ import annotations

import pytest

from citeproof.core.refparse.detect import parse_reference
from citeproof.core.refparse.numeric import PlainText
from citeproof.formats.reflist import read_reference_list
from citeproof.model.enums import Confidence, ReadTier
from tests.unit.formats_reflist.helpers import words

_HIGH = Confidence.HIGH


_PLAIN = PlainText()


def _core(text: str, style: str, plain: PlainText | None = _PLAIN) -> tuple[object, ...]:
    p = parse_reference(text, style, plain=plain)

    def read(name: str) -> tuple[str | None, bool]:
        f = p.field(name)
        if f is None:
            return None, False
        return f.value, f.uncertainty.confidence is _HIGH

    family = p.authors.persons[0].person.family if p.authors and p.authors.persons else None
    return read("title"), family, read("author")[1], read("year")


def _settled(text: str, style: str, title: str, family: str, year: str, *, fso: bool = False) -> None:
    got = _core(text, style, PlainText(final_stop_optional=fso))
    assert got == ((title, True), family, True, (year, True)), got


def _doubtful(text: str, style: str) -> None:
    (title, t_high), _family, a_high, (year, y_high) = _core(text, style)
    assert not (t_high and a_high and y_high), (title, year)


# -- one name word as the author ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "style"),
    [
        ("Nornes. (2007). Cinema Babel: Translating global cinema. University of Minnesota Press.", "apa"),
        ("Nornes (2007) Cinema Babel: Translating global cinema. University of Minnesota Press.", "harvard"),
        (
            "Nornes, 2007. Cinema Babel: Translating global cinema. University of Minnesota Press.",
            "elsevier-harv",
        ),
        ("[3] Nornes. 2007. Cinema Babel: Translating global cinema. University of Minnesota Press.", "acm"),
        ("17. Nornes. Cinema Babel: Translating global cinema. 2007.", "vancouver"),
        ("Nornes. Cinema Babel: Translating Global Cinema. 2007.", "mla"),
        ("[4] Nornes, Cinema babel and global cinema in translation. 2007.", "ieee"),
    ],
)
def test_one_name_word_before_the_date_or_the_title_is_the_author(text: str, style: str) -> None:
    title = "Cinema Babel: Translating global cinema"
    if style == "mla":
        title = "Cinema Babel: Translating Global Cinema"
    if style == "ieee":
        title = "Cinema babel and global cinema in translation"
    _settled(text, style, title, "Nornes", "2007")
    # a PDF or a .bbl reads no author there
    assert (
        parse_reference(text, style).authors is None or parse_reference(text, style).field("author") is None
    )


@pytest.mark.parametrize(
    ("text", "style"),
    [
        # an acronym is no name
        ("UNESCO (2019) Global education monitoring report. UNESCO Publishing.", "harvard"),
        # a heading of an unsigned item is no name
        ("Editorial. (2019). The year in review. Nature, 576(7787), 335.", "apa"),
        # a name cut by a stray full stop: "Corinne" and "Kessel" are one name
        ("Corinne. Kessel. 2000. Human oddities. University of Alberta Library.", "mla"),
    ],
)
def test_words_that_only_look_like_one_name_are_not_an_author(text: str, style: str) -> None:
    p = parse_reference(text, style, plain=PlainText())
    assert p.authors is None or p.authors.rule_id != "refparse.authors.mononym@1" or not _all_high(p)


def _all_high(p: object) -> bool:
    from citeproof.core.refparse.authors import ParsedReference

    assert isinstance(p, ParsedReference)
    return all(
        (f := p.field(n)) is not None and f.uncertainty.confidence is _HIGH
        for n in ("title", "author", "year")
    )


def test_a_stray_full_stop_inside_a_name_is_never_accusable() -> None:
    text = (
        "Corinne. Kessel. 2000. Human oddities, Rain dogs, and other wanderers. University of Alberta Library.\n"
        "Bowlby, John. Attachment and Loss. Hogarth Press, 1969.\n"
    )
    first = read_reference_list(text, words=words(), style="mla").entries[0]
    assert not first.identity_fields_high


# -- initials without periods, particles -----------------------------------------------------------


def test_initials_without_periods_open_a_direct_name() -> None:
    _settled(
        "[2] J Bowlby. 1973. Separation: Anxiety and anger. Hogarth, London.",
        "acm",
        "Separation: Anxiety and anger",
        "Bowlby",
        "1973",
    )
    p = parse_reference(
        "[21] S A Malek-Hosseini, A Jafarian, K B Lankarani, M Nasiri Toosi, and M Sharafkhah. 2018. "
        "Role of troponin T in subclinical asthma. Archives of Iranian Medicine 21, 7 (2018), 275–282.",
        "acm",
        plain=PlainText(),
    )
    assert p.authors is not None and len(p.authors.persons) == 5
    assert p.authors.persons[0].person.family == "Malek-Hosseini"
    assert p.value("title") == "Role of troponin T in subclinical asthma"
    # a PDF or a .bbl keeps its reading: no name opens with a bare capital there
    assert (
        parse_reference("[2] J Bowlby. 1973. Separation: Anxiety and anger. Hogarth, London.", "acm").authors
        is None
    )


def test_an_acronym_before_an_organisation_word_is_never_accusable() -> None:
    text = (
        "[1] IT Governance Institute. 2019. Control objectives for information technology. ISACA, Rolling Meadows.\n"
        "[2] J Bowlby. 1973. Separation: Anxiety and anger. Hogarth, London.\n"
    )
    first = read_reference_list(text, words=words(), style="acm").entries[0]
    assert not first.identity_fields_high


def test_a_capitalised_particle_before_the_family_name_ends_a_direct_name() -> None:
    p = parse_reference(
        "[16] Kirill V. Nourski and Barry D. Van Veen. 2021. Fast topological clustering with "
        "Wasserstein distance. In International Conference on Learning Representations.",
        "acm",
        plain=PlainText(),
    )
    assert p.authors is not None and [x.person.family for x in p.authors.persons] == ["Nourski", "Veen"]
    assert p.value("title") == "Fast topological clustering with Wasserstein distance"
    # a full name, an initial and then a title word still ends the name
    q = parse_reference(
        "1. Barrault L. Statistical machine translation. Springer; 2010.", "vancouver", plain=PlainText()
    )
    assert q.authors is None or q.authors.persons[0].person.family == "Barrault"


def test_a_particle_after_the_initials_belongs_to_a_vancouver_name() -> None:
    p = parse_reference(
        "22. Ward CA, Cancel R, Silva MC da. The illimitable dominion of Charles Dickens. "
        "Open Library of Humanities. 2013;3(7):3-23.",
        "vancouver",
        plain=PlainText(),
    )
    assert p.authors is not None and p.authors.persons[2].person.von == "da"
    assert p.field("author") is not None and p.field("author").uncertainty.confidence is _HIGH  # type: ignore[union-attr]
    # a particle before a family name stays the next name's: "da Silva CT"
    q = parse_reference(
        "4. Smythe K, da Silva CT. Including users in evaluation. Springer; 2019.",
        "vancouver",
        plain=PlainText(),
    )
    assert q.authors is not None and q.authors.persons[1].person.family == "Silva"


def test_four_initials_among_shorter_ones_are_initials() -> None:
    _settled(
        "6. Kihlstrom JFJF, Mulvaney S, Tobias BA, Tobis IP, Eich E. The emotional unconscious. "
        "Oxford: Oxford University Press; 2000.",
        "vancouver",
        "The emotional unconscious",
        "Kihlstrom",
        "2000",
    )
    # a single name with four capitals may be a family name set in capitals
    _doubtful("[1] Takao KUKI, “Foreword,” Journal of Plasma Physics, vol. 3, pp. 1-2, 2001.", "ieee")


# -- titles and dates ----------------------------------------------------------------------------


def test_a_date_after_the_one_part_after_the_authors_ends_the_title() -> None:
    _settled(
        "Förster, S. Steuerbarkeit Behaviororientierter Systeme. 1997, pp. 1–150. Bielefeld University.",
        "mla",
        "Steuerbarkeit Behaviororientierter Systeme",
        "Förster",
        "1997",
    )
    # a one-word part before the date may be a name cut by a full stop, not the title
    _doubtful("Förster, S. Steuerbarkeit. 1997.", "mla")
    # a PDF or a .bbl keeps the doubt
    title = parse_reference(
        "Förster, S. Steuerbarkeit Behaviororientierter Systeme. 1997, pp. 1–150. Bielefeld University.",
        "mla",
    ).field("title")
    assert title is not None and title.uncertainty.confidence is not _HIGH


def test_written_out_names_in_an_inverted_style_before_a_date_ending_stay_in_doubt() -> None:
    """``Gallistel Randy Charles.`` in a Vancouver list: the family name may be the first word."""
    _doubtful("25. Gallistel Randy Charles. The organization of learning. 1990.", "vancouver")
    _doubtful("Streitberg Wilhelm. Gotisches Elementarbuch. 1920.", "mla")


def test_a_meeting_name_that_opens_with_its_year_is_the_container() -> None:
    _settled(
        "Vera, S., & Biggs, N. (2017). Bloom filter cascades with verifiable sketches. 2021 10th "
        "Mediterranean Conference on Embedded Computing (MECO), 1--21.",
        "apa",
        "Bloom filter cascades with verifiable sketches",
        "Vera",
        "2017",
    )
    _settled(
        "Hanley, S., & Lockwood, I. (2014). Revisiting type inference. 26th USENIX Security "
        "Symposium, USENIX Security 2017, Vancouver, BC, Canada, August 16-18, 2017, 487--508.",
        "apa",
        "Revisiting type inference",
        "Hanley",
        "2014",
    )
    # a volume after the title is no meeting: the journal name is missing, the title a guess
    _doubtful("Vera, S. (2017). Bloom filter cascades. 2021, 10(3), 1-21.", "apa")
    _doubtful("Vera, S. (2017). Bloom filter cascades. 2021 Annual Review, 10(3), 1-21.", "apa")


def test_a_year_inside_a_meeting_name_or_date_is_not_the_date_of_the_work() -> None:
    _settled(
        "[21] S. Hanley and I. Lockwood, “Revisiting type inference,” in 26th USENIX Security Symposium, "
        "USENIX Security 2017, Vancouver, BC, Canada, August 16-18, 2017, 2014, pp. 487--508.",
        "ieee",
        "Revisiting type inference",
        "Hanley",
        "2014",
    )
    # a year after a comma in the name stays one reading among two
    _doubtful(
        "[1] Y. Chen and D. Shen, “Ethical decision making,” in The 12th IEEE International Conference "
        "on Fuzzy Systems, 2003. FUZZ '03., IEEE, 2020, pp. 430--443.",
        "ieee",
    )
    # a PDF or a .bbl keeps the doubt
    p = parse_reference(
        "[21] S. Hanley and I. Lockwood, “Revisiting type inference,” in 26th USENIX Security Symposium, "
        "USENIX Security 2017, Vancouver, BC, Canada, August 16-18, 2017, 2014, pp. 487--508.",
        "ieee",
    )
    assert p.field("year") is not None and p.field("year").uncertainty.confidence is not _HIGH  # type: ignore[union-attr]


def test_a_year_right_after_a_quoted_title_is_read() -> None:
    _settled(
        "[19] S. Shahrampour and A. Rakhlin, “Online learning of dynamic parameters in social networks,” 2013, arXiv.",
        "ieee",
        "Online learning of dynamic parameters in social networks",
        "Shahrampour",
        "2013",
    )


def test_a_journal_with_volume_and_article_number_closes_the_reference() -> None:
    _settled(
        "Sur, S., Scannapieco, E., 2016. Two-nucleon emitters within a pseudostate method: The case "
        "of Be6 and Be16. The Astrophysical Journal 818, 28.",
        "elsevier-harv",
        "Two-nucleon emitters within a pseudostate method: The case of Be6 and Be16",
        "Sur",
        "2016",
    )
    # "Part 2, 14" is a part of the work, not a journal
    _doubtful("Sur, S., 2016. Two-nucleon emitters. Pseudostate methods. Part 2, 14.", "elsevier-harv")


def test_an_imprint_over_several_comma_parts_closes_a_harvard_reference() -> None:
    _settled(
        "Cassidy, J. and Shaver, P. (2016) Handbook of Attachment. New York, NY: Guilford.",
        "harvard",
        "Handbook of Attachment",
        "Cassidy",
        "2016",
    )
    _settled(
        "Fàbrega, L. (2008) Admission control schemes for TCP elastic traffic in class-based networks. "
        "University of Girona, Spain.",
        "harvard",
        "Admission control schemes for TCP elastic traffic in class-based networks",
        "Fàbrega",
        "2008",
    )
    # two parts before the imprint: the title is one of them, which one is not known
    _doubtful("Cassidy, J. (2016) Handbook of Attachment. Second edition. New York, NY: Guilford.", "harvard")


def test_a_description_in_brackets_after_a_quoted_title_leaves_the_title_settled() -> None:
    _settled(
        "Shahrampour, S. and Rakhlin, A. (2013) “Online learning of dynamic parameters in social networks” "
        "[Preprint]. arXiv.",
        "harvard",
        "Online learning of dynamic parameters in social networks",
        "Shahrampour",
        "2013",
    )
    # unquoted, the bracket may end the title or belong to it
    _doubtful("Shahrampour, S. (2013) Online learning of dynamic parameters [Preprint]. arXiv.", "harvard")


@pytest.mark.parametrize("style", ["apa", "elsevier-harv", "vancouver", "ieee"])
def test_a_translated_title_in_brackets_at_the_end_belongs_to_the_title(style: str) -> None:
    text = {
        "apa": "Bravo, D. A. (1956). El quichua santiagueño: Reducto idiomático argentino "
        "[Santiago Quechua: An Argentine linguistic fortress].",
        "elsevier-harv": "Bravo, D.A., 1956. El quichua santiagueño: Reducto idiomático argentino "
        "[Santiago Quechua: An Argentine linguistic fortress].",
        "vancouver": "15. Bravo DA. El quichua santiagueño: Reducto idiomático argentino "
        "[Santiago Quechua: An Argentine linguistic fortress]. 1956.",
        "ieee": "[15] D. A. Bravo, El quichua santiagueño: Reducto idiomático argentino "
        "[Santiago Quechua: An Argentine linguistic fortress]. 1956.",
    }[style]
    (title, t_high), family, a_high, (year, y_high) = _core(text, style)
    assert title is not None and title.rstrip(".").endswith(
        "[Santiago Quechua: An Argentine linguistic fortress]"
    )
    assert (t_high, family, a_high, year, y_high) == (True, "Bravo", True, "1956", True)


@pytest.mark.parametrize(
    "bracket",
    [
        "[Doctoral dissertation, University of Alberta]",
        "[Delft University of Technology]",
        "[Computer software and data]",
        "[In Spanish]",
    ],
)
def test_a_description_in_brackets_is_not_a_translated_title(bracket: str) -> None:
    text = f"Bouter, P. A. (2023). Optimal mixing evolutionary algorithms for optimization {bracket}."
    title = parse_reference(text, "apa", plain=PlainText()).value("title") or ""
    assert "[" not in title


def test_a_part_number_after_a_full_stop_continues_the_title() -> None:
    _settled(
        "Wojtowytsch S (2021) Stochastic gradient descent with noise of machine learning type. Part I: "
        "Discrete time analysis",
        "vancouver",
        "Stochastic gradient descent with noise of machine learning type. Part I: Discrete time analysis",
        "Wojtowytsch",
        "2021",
        fso=True,
    )
    # without the option the title ends at the full stop, in doubt
    p = parse_reference(
        "Wojtowytsch, S. (2020). Kolmogorov widths. Part I: Discrete time analysis.", "apa"
    ).field("title")
    assert p is not None and p.uncertainty.confidence is not _HIGH


def test_an_abbreviated_journal_name_with_longer_words_is_no_sentence_break() -> None:
    text = (
        "Dieu, P.D., 1972. On a necessary condition for stochastic languages. J. Inf. Process. Cybern. 8, 575–587.\n"
        "Sur, S., Scannapieco, E., 2016. Two-nucleon emitters within a pseudostate method. The Astrophysical "
        "Journal 818, 28.\n"
    )
    first = read_reference_list(text, words=words(), style="elsevier-harv").entries[0]
    assert first.tier is ReadTier.READABLE
    assert "title_tail_ambiguous" not in first.reasons
    assert first.parsed.value("title") == "On a necessary condition for stochastic languages"
