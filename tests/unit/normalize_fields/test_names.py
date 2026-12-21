"""Person names (VERIFICATION_PROTOCOL.md section 8.2, docs/research/11 section 1.4, ADR-021)."""

from __future__ import annotations

import pytest

from citeproof.core.normalize import names
from citeproof.core.normalize.names import KeyKind
from citeproof.model.person import Person


def _one(raw: str) -> Person:
    parsed = names.parse_name_list(raw)
    assert len(parsed.persons) == 1, parsed
    return parsed.persons[0]


# -- splitting (pybtex parity, verified against bibtex format.name$ in docs/research/11 section 1.4) ---


@pytest.mark.parametrize(
    ("raw", "given", "von", "family", "suffix"),
    [
        ("King, Jr., Martin Luther", "Martin Luther", None, "King", "Jr."),
        (
            "Martin Luther King, Jr.",
            "Jr.",
            None,
            "Martin Luther King",
            None,
        ),  # malformed: bibtex does this too
        ("Jean de La Fontaine", "Jean", "de", "La Fontaine", None),
        ("Zhang Wei", "Zhang", None, "Wei", None),
        ("{van Gogh}, Vincent", "Vincent", None, "van Gogh", None),
        (
            "Charles Louis Xavier Joseph de la Vall{\\'e}e Poussin",
            "Charles Louis Xavier Joseph",
            "de la",
            "Vallée Poussin",
            None,
        ),
        ("J.-P. Sartre", "J.-P.", None, "Sartre", None),
        ("Ludwig van Beethoven", "Ludwig", "van", "Beethoven", None),
        ("Beethoven, L. van", "L. van", None, "Beethoven", None),
        ('M{\\"u}ller, J.-P.', "J.-P.", None, "Müller", None),
        ("Erd{\\H{o}}s, Paul", "Paul", None, "Erdős", None),
        ("Smith", None, None, "Smith", None),
        ("  Doe ,  Jane  ", "Jane", None, "Doe", None),
    ],
)
def test_name_parts(
    raw: str, given: str | None, von: str | None, family: str | None, suffix: str | None
) -> None:
    person = _one(raw)
    assert (person.given, person.von, person.family, person.suffix) == (given, von, family, suffix)
    assert person.literal is None


def test_raw_keeps_the_source() -> None:
    assert _one('M{\\"u}ller, J.').raw == 'M{\\"u}ller, J.'


def test_name_list_split_and_others() -> None:
    parsed = names.parse_name_list("A. Smith and B. Jones and {Johnson and Johnson} and others")
    assert [p.family or p.literal for p in parsed.persons] == ["Smith", "Jones", "Johnson and Johnson"]
    assert parsed.persons[2].literal == "Johnson and Johnson"
    assert parsed.truncated
    assert parsed.reasons == ("author_list_truncated",)
    marker = parsed.with_marker()
    assert len(marker) == 4 and marker[-1].is_others


@pytest.mark.parametrize("tail", ["others", "Others", "et al.", "et al"])
def test_truncation_markers(tail: str) -> None:
    parsed = names.parse_name_list(f"Smith, J. and {tail}")
    assert parsed.truncated and len(parsed.persons) == 1


def test_corporate_names_are_literals() -> None:
    person = _one("{ATLAS Collaboration}")
    assert person.literal == "ATLAS Collaboration"
    assert person.family is None
    assert names.family_key(person) == "atlascollaboration"
    assert names.initials(person) == ""


def test_and_is_split_only_at_top_level_and_case_insensitively_by_bibtex_rules() -> None:
    parsed = names.parse_name_list("Smith, J. AND Doe, J.")
    assert [p.family for p in parsed.persons] == ["Smith", "Doe"]
    assert names.parse_name_list("{Barnes and Noble}").persons[0].literal == "Barnes and Noble"


def test_unparseable_name_is_kept_whole() -> None:
    parsed = names.parse_name_list("Smith, J., Jr., X")
    assert parsed.persons[0].literal == "Smith, J., Jr., X"
    assert parsed.reasons == ("name_unparseable",)


def test_empty_values() -> None:
    assert names.parse_name_list("").persons == ()
    assert names.parse_name_list("   ").persons == ()
    empty_brace = names.parse_name_list("{}")
    assert empty_brace.persons == () and empty_brace.reasons == ("name_unparseable",)
    person, why = names.parse_name("")
    assert person is None and why == ()


def test_unicode_names_and_cjk() -> None:
    person = _one("张伟")
    assert person.family == "张伟"
    assert names.family_key(person) == "张伟"  # never romanized
    assert names.is_cjk("张伟") and names.is_cjk("山田 太郎") and names.is_cjk("김민준")
    assert not names.is_cjk("Zhang") and not names.is_cjk("123")


# -- keys -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "family", "initials"),
    [
        ('M{\\"u}ller, J.-P.', "muller", "jp"),
        ("Jean-Pierre Müller", "muller", "jp"),
        ("van Beethoven, Ludwig", "vanbeethoven", "l"),
        ("Ludwig van Beethoven", "vanbeethoven", "l"),
        ("Beethoven, L. van", "beethoven", "lv"),
        ("Doe, J. M.", "doe", "jm"),
        ("King, Jr., Martin Luther", "king", "ml"),
        ("O'Neil, Cathy", "oneil", "c"),
        ("García-López, José", "garcialopez", "j"),
        ("Łukasiewicz, Jan", "lukasiewicz", "j"),
        ("Erdős, Pál", "erdos", "p"),
        ("Øksendal, Bernt", "oksendal", "b"),
        ("Stra{\\ss}e, Hans", "strasse", "h"),
    ],
)
def test_primary_keys(raw: str, family: str, initials: str) -> None:
    keys = names.name_keys(_one(raw))
    assert (keys.primary.family, keys.primary.initials) == (family, initials)


def test_alternate_keys() -> None:
    muller = names.name_keys(_one("Müller, J."))
    assert NameKeyView(muller) == [("muller", "j", "primary"), ("mueller", "j", "german")]
    beethoven = names.name_keys(_one("Ludwig van Beethoven"))
    assert NameKeyView(beethoven) == [("vanbeethoven", "l", "primary"), ("beethoven", "l", "no_particle")]
    zhang = names.name_keys(_one("Zhang Wei"))
    assert NameKeyView(zhang) == [("wei", "z", "primary"), ("zhang", "w", "swapped")]
    # a comma means the order is explicit: no swapped key
    assert NameKeyView(names.name_keys(_one("Zhang, Wei"))) == [("zhang", "w", "primary")]
    # three tokens: not an unsplit two-token name
    assert len(names.name_keys(_one("Anna Maria Smith")).alternates) == 0


def NameKeyView(keys: names.NameKeys) -> list[tuple[str, str, str]]:
    return [(k.family, k.initials, k.kind.value) for k in keys.all]


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        ('M{\\"u}ller, J.-P.', "Jean-Pierre Müller", True),
        ("Müller, J.", "Mueller, J.", True),  # German transliteration alternate
        ("van Beethoven, Ludwig", "Ludwig van Beethoven", True),
        ("Beethoven, L. van", "Ludwig van Beethoven", True),  # particle alternate
        ("Doe, J. M.", "Doe, Jane", True),
        ("Doe, J. M.", "Doe, J. K.", False),
        ("King, Jr., Martin Luther", "M. L. King", True),
        ("张伟", "张伟", True),
        ("Zhang, Wei", "Wei Zhang", True),
        ("Zhang Wei", "Zhang, Wei", True),  # swapped order alternate
        ("O'Neil, Cathy", "Cathy ONeil", True),
        ("Smith, John", "Smyth, John", False),
        ("Smith", "Smith, John", True),  # empty initials are compatible with anything
        ("{ATLAS Collaboration}", "{ATLAS collaboration}", True),
        # unbraced, a corporate name is split like a personal name (family "Collaboration")
        ("{ATLAS Collaboration}", "ATLAS Collaboration", False),
    ],
)
def test_compatibility(a: str, b: str, expected: bool) -> None:
    pa, pb = _one(a), _one(b)
    assert names.compatible(pa, pb) is expected
    assert names.compatible(pb, pa) is expected


def test_match_levels() -> None:
    exact = names.match_persons(_one("Doe, Jane"), _one("Jane Doe"))
    assert exact is not None and exact.exact and not exact.swapped
    swapped = names.match_persons(_one("Zhang Wei"), _one("Zhang, Wei"))
    assert swapped is not None and swapped.swapped and not swapped.exact
    german = names.match_persons(_one("Müller, J."), _one("Mueller, J."))
    assert german is not None and german.left.kind is KeyKind.GERMAN


def test_others_marker_matches_nothing() -> None:
    marker = Person(raw="others", is_others=True)
    assert not names.compatible(marker, marker)
    assert names.family_key(marker) == ""


def test_overlap_count_is_greedy_and_ordered() -> None:
    first = names.parse_name_list("Smith, J. and Smith, A. and Doe, J. and others").with_marker()
    second = names.parse_name_list("Smith, John and Doe, Jane and Roe, R.").persons
    # Smith J pairs with Smith John; Smith A finds no unused compatible Smith; Doe pairs with Doe
    assert names.overlap_count(first, second) == 2
    assert names.overlap_count((), second) == 0
    assert names.overlap_count(second, second) == 3


# -- provider names -------------------------------------------------------------------------


def test_dblp_homonym_suffix() -> None:
    assert names.strip_dblp_homonym("Wei Wang 0001") == ("Wei Wang", "0001")
    assert names.strip_dblp_homonym("Wei Wang") == ("Wei Wang", None)
    person = names.person_from_dblp("Wei Wang 0001")
    assert person is not None
    assert (person.given, person.family, person.dblp_homonym_suffix, person.raw) == (
        "Wei",
        "Wang",
        "0001",
        "Wei Wang 0001",
    )
    assert names.person_from_dblp("   ") is None


def test_display_names_are_plain_text() -> None:
    person = names.person_from_display("Jean de La Fontaine")
    assert person is not None and (person.von, person.family) == ("de", "La Fontaine")
    tex_like = names.person_from_display("A\\'e {B}")
    assert tex_like is not None and (tex_like.given, tex_like.family) == ("A\\'e", "B")  # never LaTeX-decoded
    assert names.person_from_display("") is None
    others = names.person_from_display("et al.")
    assert others is not None and others.is_others


def test_structured_provider_names() -> None:
    crossref = names.person_from_parts("Ashish", "Vaswani", orcid="0000-0002-1825-0097")
    assert crossref is not None and (crossref.given, crossref.family, crossref.raw) == (
        "Ashish",
        "Vaswani",
        "Vaswani, Ashish",
    )
    particle = names.person_from_parts("Ludwig", "van Beethoven")
    assert particle is not None and names.family_key(particle) == "vanbeethoven"
    datacite = names.person_from_parts(None, None, name="Smith, John")
    assert datacite is not None and (datacite.family, datacite.given) == ("Smith", "John")
    org = names.person_from_parts(None, None, name="World Health Organization")
    assert org is not None and org.literal == "World Health Organization"
    assert names.person_from_parts(None, None) is None
    assert names.person_from_parts(None, None, name=", John") is not None
    corporate = names.person_from_parts(None, None, name="ATLAS Collaboration")
    assert corporate is not None and names.compatible(corporate, _one("{ATLAS Collaboration}"))


def test_fold_name_is_idempotent_on_samples() -> None:
    for sample in ("Müller", "Ǆ", "İstanbul", "ǰ", "张伟", "O'Neil-Smith"):
        once = names.fold_name(sample)
        assert names.fold_name(once) == once


@pytest.mark.parametrize(
    ("display", "given", "family"),
    [
        ("Aidan N.Gomez", "Aidan N.", "Gomez"),  # OpenAlex raw_author_name with a glued initial
        ("A.Smith", "A.", "Smith"),
        ("J.R.R. Tolkien", "J.R.R.", "Tolkien"),
        ("St.Clair Smith", "St.Clair", "Smith"),
    ],
)
def test_display_name_with_glued_initial(display: str, given: str, family: str) -> None:
    person = names.person_from_display(display)
    assert person is not None
    assert (person.given, person.family, person.raw) == (given, family, display)


@pytest.mark.parametrize(
    "raw",
    [
        "Smith, John and\n  Doe, Jane",
        "Smith, John\n  and Doe, Jane",
        "Smith, John and\tDoe, Jane",
        "Smith, John and\r\nDoe, Jane",
        "Smith, John\tand Doe, Jane",
    ],
)
def test_name_list_splits_at_and_next_to_any_white_space(raw: str) -> None:
    parsed = names.parse_name_list(raw)
    assert [(p.family, p.given) for p in parsed.persons] == [("Smith", "John"), ("Doe", "Jane")]
