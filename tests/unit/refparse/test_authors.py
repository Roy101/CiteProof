# Typographic quotes and dashes are test data here.
# ruff: noqa: RUF001
"""The finite-state author-list parser: the four list grammars, particles, suffixes,
truncation, editors, the repeat dash, ambiguity reporting and the BibTeX name form."""

from __future__ import annotations

import pytest

from citeproof.core.refparse.authors import (
    MAX_AUTHOR_TEXT,
    RULE_DIRECT,
    RULE_INVERTED,
    RULE_REPEAT,
    RULE_VANCOUVER,
    bibtex_name,
    bibtex_name_list,
    parse_authors,
    repeat_marker,
)
from citeproof.model.enums import Confidence, ProvenanceKind
from citeproof.model.person import Person

# (text, grammar, families, truncated, text after the list)
CASES: list[tuple[str, str, tuple[str, ...], bool, str]] = [
    (
        "A. Vaswani, N. Shazeer, and I. Polosukhin, “Attention is all you need,”",
        "direct",
        ("Vaswani", "Shazeer", "Polosukhin"),
        False,
        ", “Attention",
    ),
    (
        "Ashish Vaswani, Noam Shazeer, and Illia Polosukhin. 2017. Attention",
        "direct",
        ("Vaswani", "Shazeer", "Polosukhin"),
        False,
        ". 2017.",
    ),
    (
        "Vaswani, A., Shazeer, N., Gomez, A.N., Kaiser, Ł., Polosukhin, I.: Attention",
        "inverted",
        ("Vaswani", "Shazeer", "Gomez", "Kaiser", "Polosukhin"),
        False,
        ": Attention",
    ),
    (
        "Vaswani A, Shazeer N, Parmar N, Gomez AN, et al. Attention",
        "vancouver",
        ("Vaswani", "Shazeer", "Parmar", "Gomez"),
        True,
        " Attention",
    ),
    (
        "Gödel, Kurt, José Müller, and Seán O’Brien (2020). “On",
        "first_inverted",
        ("Gödel", "Müller", "O’Brien"),
        False,
        " (2020)",
    ),
    (
        "Hinton, G.E. and Salakhutdinov, R.R. (2006)",
        "inverted",
        ("Hinton", "Salakhutdinov"),
        False,
        " (2006)",
    ),
    ("Forcada, M. L. and Ñeco, R. P. (1997)", "inverted", ("Forcada", "Ñeco"), False, " (1997)"),
    (
        "Tjong Kim Sang, E. F. and De Meulder, F. (2003)",
        "inverted",
        ("Tjong Kim Sang", "De Meulder"),
        False,
        " (2003)",
    ),
    ("Zeiler, Matthew D. Adadelta: an adaptive", "inverted", ("Zeiler",), False, " Adadelta"),
    ("Smith J, Doe AB, Lee C. Title", "vancouver", ("Smith", "Doe", "Lee"), False, " Title"),
    (
        "Bowman SR, Angeli G. Recursive Neural Networks",
        "vancouver",
        ("Bowman", "Angeli"),
        False,
        " Recursive",
    ),
    ("Knuth DE. The TeXbook.", "vancouver", ("Knuth",), False, ". The"),
    ("Knuth, D.E.: The TeXbook.", "inverted", ("Knuth",), False, ": The"),
    ("Donald E. Knuth. 1984. The TeXbook.", "direct", ("Knuth",), False, ". 1984"),
    ("J. R. R. Tolkien, The Fellowship of the Ring.", "direct", ("Tolkien",), False, ", The"),
    (
        "Samuel R. Bowman, Gabor Angeli, Christopher Potts, and Christopher D. Manning. 2015. A large",
        "direct",
        ("Bowman", "Angeli", "Potts", "Manning"),
        False,
        ". 2015",
    ),
    (
        "Vaswani, A., Shazeer, N., … Polosukhin, I. (2017). Attention",
        "inverted",
        ("Vaswani", "Shazeer", "Polosukhin"),
        True,
        " (2017)",
    ),
    (
        "van den Oord, A., Dieleman, S., Zen, H. & Kavukcuoglu, K. (2016), ‘WaveNet",
        "inverted",
        ("Oord", "Dieleman", "Zen", "Kavukcuoglu"),
        False,
        " (2016)",
    ),
]


@pytest.mark.parametrize(("text", "grammar", "families", "truncated", "after"), CASES)
def test_author_lists(
    text: str, grammar: str, families: tuple[str, ...], truncated: bool, after: str
) -> None:
    r = parse_authors(text)
    assert r is not None
    assert r.grammar == grammar
    assert r.families == families
    assert r.truncated is truncated
    assert text[r.end :].startswith(after)
    assert r.uncertainty.confidence is Confidence.HIGH
    assert ("author_list_truncated" in r.uncertainty.reasons) is truncated
    for pp in r.persons:
        s, e = pp.span
        assert 0 <= s < e <= len(text)
        assert pp.person.raw == text[s:e]


def test_particles_suffixes_and_given_names() -> None:
    r = parse_authors("Fuente, María de la and Jean-Pierre Dupont-Martin (2019).")
    assert r is not None
    first, second = (p.person for p in r.persons)
    assert (first.family, first.von, first.given) == ("Fuente", "de la", "María")
    assert (second.family, second.given) == ("Dupont-Martin", "Jean-Pierre")

    r = parse_authors("King, Jr., M. L. and Abernathy, R. (1963). Letters")
    assert r is not None
    king = r.persons[0].person
    assert (king.family, king.suffix, king.given) == ("King", "Jr.", "M. L.")

    r = parse_authors("M. L. King, Jr. and R. Abernathy, “Letters")
    assert r is not None
    assert r.families == ("King", "Abernathy")
    assert r.persons[0].person.suffix == "Jr."

    r = parse_authors("King ML Jr, Abernathy R. Letters from the Field.")
    assert r is not None
    assert r.grammar == "vancouver"
    assert r.persons[0].person.suffix == "Jr"

    r = parse_authors("A. van den Oord, S. Dieleman, and K. Kavukcuoglu, “WaveNet")
    assert r is not None
    assert r.persons[0].person.von == "van den"
    assert r.families == ("Oord", "Dieleman", "Kavukcuoglu")

    r = parse_authors("J.-P. Dupont-Martin and M. de la Fuente, “Hyph")
    assert r is not None
    assert r.persons[0].person.given == "J.-P."
    assert r.families == ("Dupont-Martin", "Fuente")


def test_name_with_initial_then_words_is_not_one_given_block() -> None:
    """``Barrault L. Statistical Machine Translation`` is a Vancouver name and a title."""
    r = parse_authors("Barrault L. Statistical Machine Translation: Methods.", prefer=("vancouver", "direct"))
    assert r is not None
    assert r.families == ("Barrault",)
    assert r.grammar == "vancouver"


def test_vancouver_initials_that_spell_a_suffix() -> None:
    r = parse_authors("Bowman SR, Angeli G. Title", prefer=("vancouver",))
    assert r is not None
    assert [p.person.given for p in r.persons] == ["SR", "G"]
    assert r.persons[0].person.suffix is None


def test_et_al_and_others() -> None:
    for text in (
        "Smith, J., Jones, K., et al. (2019). T",
        "Smith, J., Jones, K. et al. (2019). T",
        "J. Smith, K. Jones, and others. T",
        "Xinrui Chen, Haoli Bai, Tao Yuan, and 1 others. 2026. A simple linear patch",
        "Smith J, Jones K, et al. T",
        "Oord, Aäron van den et al. (2016). WaveNet",
    ):
        r = parse_authors(text)
        assert r is not None, text
        assert r.truncated, text
        assert r.value.endswith(" and others"), text
        assert "author_list_truncated" in r.uncertainty.reasons


def test_editor_lists() -> None:
    r = parse_authors("Smith, A. and Jones, B. (Eds.). (2019). Handbook")
    assert r is not None
    assert r.role == "editor"
    assert r.as_field().name == "editor"
    assert "Handbook".startswith("H")
    r2 = parse_authors("A. Smith and B. Jones, editors, Advances")
    assert r2 is not None
    assert r2.role == "editor"
    assert r2.families == ("Smith", "Jones")


def test_repeat_dash() -> None:
    for dash in ("———", "—", "---", "–––", "______"):
        text = f"{dash} (2019b). Reference errors"
        r = parse_authors(text)
        assert r is not None
        assert r.repeat_previous
        assert r.rule_id == RULE_REPEAT
        assert r.persons == ()
        assert text[r.span[0] : r.span[1]].startswith(dash[0])
        field = r.as_field()
        assert field.value is None
        assert field.uncertainty.confidence is Confidence.UNKNOWN
        assert "name_unparseable" in field.uncertainty.reasons
    assert repeat_marker("Smith, J.") is None
    assert repeat_marker("  ———, T", 0) == (2, 5)


def test_caseless_script_names_are_literal() -> None:
    r = parse_authors("Wang Xiaoming and 张伟. Title")
    assert r is not None
    assert r.persons[1].person.literal == "张伟"
    assert "{张伟}" in r.value


def test_grammar_ambiguity_is_reported_with_alternatives() -> None:
    """``Ann Lee, B. van,`` reads as one inverted name (family ``Ann Lee``, particle after the
    given name) or as one direct name (family ``Lee``); both end at the same comma. Neither
    is guessed: the first grammar's reading is the value, LOW, with the other as an
    alternative."""
    r = parse_authors("Ann Lee, B. van, Title")
    assert r is not None
    assert r.uncertainty.confidence is Confidence.LOW
    assert "author_grammar_ambiguous" in r.uncertainty.reasons
    assert r.value == "van Ann Lee, B."
    assert [a.reading for a in r.uncertainty.alternatives] == ["Lee, Ann"]
    assert r.terminator == "weak"
    assert r.as_field().uncertainty.confidence is Confidence.LOW


def test_tie_between_grammars_reading_different_families() -> None:
    # "Anna Bell, Clara Dorn." is direct (Bell, Dorn); "Anna Bell" cannot be inverted.
    # "Bell, Anna, Dorn, Clara." is inverted (Bell, Dorn) or first-inverted + direct
    # ("Bell, Anna" then "Dorn" alone is not a direct name): unique.
    r = parse_authors("Bell, Anna, Dorn, Clara. A title")
    assert r is not None
    assert r.families == ("Bell", "Dorn")
    assert r.rule_id == RULE_INVERTED


def test_rule_ids_and_preference_order() -> None:
    r = parse_authors("Smith J, Doe AB. Title", prefer=("vancouver", "direct"))
    assert r is not None and r.rule_id == RULE_VANCOUVER
    r = parse_authors("John Smith and Jane Doe. Title", prefer=("direct",))
    assert r is not None and r.rule_id == RULE_DIRECT


def test_no_author_list() -> None:
    assert parse_authors("") is None
    assert parse_authors("   ") is None
    assert parse_authors("2019. Some title") is None
    assert parse_authors("the quick brown fox") is None
    assert parse_authors("Smith, J. Title", allow_weak=False) is not None
    assert parse_authors("A. Smith, B. Jones, Title, Journal", allow_weak=False) is None


def test_start_and_end_bounds() -> None:
    text = "[12] A. Smith and B. Jones. Title."
    r = parse_authors(text, 4)
    assert r is not None
    assert r.span == (5, 26)
    assert r.families == ("Smith", "Jones")
    r2 = parse_authors(text, 4, 13)
    assert r2 is not None
    assert r2.families == ("Smith",)


def test_bibtex_name_forms() -> None:
    assert bibtex_name(Person(raw="x", given="Martin Luther", family="King", suffix="Jr.")) == (
        "King, Jr., Martin Luther"
    )
    assert bibtex_name(Person(raw="x", given="A.", von="van den", family="Oord")) == "van den Oord, A."
    assert bibtex_name(Person(raw="x", family="Plato")) == "Plato"
    assert bibtex_name(Person(raw="x", literal="World Health Organization")) == "{World Health Organization}"
    persons = [Person(raw="a", given="A.", family="Smith"), Person(raw="b", given="B.", family="Jones")]
    assert bibtex_name_list(persons) == "Smith, A. and Jones, B."
    assert bibtex_name_list(persons, truncated=True) == "Smith, A. and Jones, B. and others"


def test_as_field_and_field_values() -> None:
    r = parse_authors("Smith, J. and Doe, A. (2020). T")
    assert r is not None
    f = r.as_field()
    assert f.name == "author"
    assert f.value == "Smith, J. and Doe, A."
    assert f.span == r.span
    fv = f.to_field_value()
    assert fv.text_span == r.span
    assert fv.provenance.kind is ProvenanceKind.EXTRACTED
    assert fv.provenance.rule_ids == (RULE_INVERTED,)


def test_long_input_is_bounded() -> None:
    """Only the first ``MAX_AUTHOR_TEXT`` code points are read."""
    r = parse_authors("Smith, J., " * 2000 + "(2019). T")
    assert r is not None
    assert r.end <= MAX_AUTHOR_TEXT
    assert r.terminator == "weak"
    r = parse_authors("Smith, J., " * 300 + "(2019). T")
    assert r is not None
    assert len(r.persons) == 300


def test_comma_after_final_initial_is_a_weak_end() -> None:
    r = parse_authors("Smith, J., Doe, A., ‘A title’, Journal")
    assert r is not None
    assert r.families == ("Smith", "Doe")
    assert r.terminator == "strong"  # a comma followed by an opening quote
    r = parse_authors("Smith, J., Doe, A., A title, Journal")
    assert r is not None
    assert r.families == ("Smith", "Doe")
    assert r.terminator == "weak"


def test_middle_initial_without_a_period() -> None:
    """acl_natbib prints ``Andrew M Dai``: a bare capital between two name words is an initial."""
    cases = {
        "Andrew M Dai and Quoc V Le. 2015. Semi-supervised sequence learning.": ("Dai", "Le"),
        "Adina Williams, Nikita Nangia, and Samuel R Bowman. 2018. A broad-coverage corpus.": (
            "Williams",
            "Nangia",
            "Bowman",
        ),
        "Ryan Kiros, Yukun Zhu, Ruslan R Salakhutdinov, and Sanja Fidler. 2015. Skip-thought vectors.": (
            "Kiros",
            "Zhu",
            "Salakhutdinov",
            "Fidler",
        ),
    }
    for text, families in cases.items():
        r = parse_authors(text)
        assert r is not None, text
        assert r.families == families, text
        assert not r.truncated
    dai = parse_authors("Andrew M Dai and Quoc V Le. 2015. T")
    assert dai is not None
    assert dai.persons[0].person.given == "Andrew M"


def test_vancouver_initials_are_not_taken_for_middle_initials() -> None:
    r = parse_authors("Smith J, Jones K, Brown A. Title of the work. 2019.")
    assert r is not None
    assert r.families == ("Smith", "Jones", "Brown")
