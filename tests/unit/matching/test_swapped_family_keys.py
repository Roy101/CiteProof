"""``authors.family_sequence@2``: the swapped-order key of an unsplit two-token name (section 8.2
step 5 (c)) is the person's *given* name read as a family name. It lets ``Zhang Wei`` and
``Wei Zhang`` agree, but two swapped keys are two given names: ``Ashish Smith`` is not ``Ashish
Vaswani``. Under ``@1`` the keys were flattened into one set and any shared key counted, so a
reference with the right given names and wrong family names was ``all_family``.

The OpenAlex names are the ``raw_author_name`` values of W2626778328 ("Attention Is All You
Need"), mapped as the adapter maps them (``Given Family`` display names, one without a space
after the initial).
"""

from __future__ import annotations

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from citeproof.core.matching.comparators import (
    FamilyKeys,
    WorkView,
    compare_all,
    compare_authors,
    families_compatible,
    family_overlap,
    first_author_similarity,
    person_family_keys,
    record_view,
)
from citeproof.core.matching.constraints import AUTHORS_OVERLAP, evaluate_constraints
from citeproof.core.matching.scoring import SBMV_FIRST_AUTHOR_SUPPORT
from citeproof.core.normalize.names import person_from_display
from citeproof.model import WorkKind
from citeproof.model.enums import TriState
from citeproof.model.person import Person
from tests.unit.matching.builders import CFG, entry, provider_record, view

TITLE = "Attention Is All You Need"
OPENALEX = (
    "Ashish Vaswani; Noam Shazeer; Niki Parmar; Jakob Uszkoreit; Llion Jones; Aidan N.Gomez; "
    "Lukasz Kaiser; Illia Polosukhin"
)
FAMILIES = "vaswani; shazeer; parmar; uszkoreit; jones; gomez; kaiser; polosukhin"


def keys(name: str) -> FamilyKeys:
    """The family keys of one display name, as a registry's ``Given Family`` name is read."""
    person = person_from_display(name)
    assert person is not None
    return person_family_keys(person)


def entry_view(author: str, kind: WorkKind = WorkKind.PROCEEDINGS_ARTICLE) -> WorkView:
    return view(entry({"author": author, "title": TITLE, "year": "2017"}), kind)


def record(authors: str) -> WorkView:
    return record_view(
        provider_record(
            "openalex",
            "W2626778328",
            title=TITLE,
            authors=authors,
            year=2017,
            kind=WorkKind.PROCEEDINGS_ARTICLE,
        )
    )


# -- the keys ------------------------------------------------------------------------------------


def test_the_swapped_key_is_kept_apart_from_the_family_key() -> None:
    assert keys("Ashish Vaswani") == FamilyKeys(("vaswani",), ("ashish",))
    assert keys("A. Vaswani") == FamilyKeys(("vaswani",), ("a",))
    # a comma, three words or a particle: no swapped order
    assert keys("Aidan N.Gomez") == FamilyKeys(("gomez",))
    assert keys("Ludwig van Beethoven") == FamilyKeys(("vanbeethoven", "beethoven"))
    assert keys("Ashish Vaswani").primary == "vaswani"


def test_a_key_known_as_a_family_key_is_no_longer_swapped() -> None:
    assert FamilyKeys(("wei",), ("zhang",)).with_family("zhang") == FamilyKeys(("wei", "zhang"))
    same = FamilyKeys(("li",))
    assert same.with_family("li", "") is same


# -- families_compatible -------------------------------------------------------------------------


def test_an_equal_given_name_is_not_an_equal_family() -> None:
    assert not families_compatible(keys("Ashish Smith"), keys("Ashish Vaswani"))
    assert compare_authors(entry_view("Ashish Smith"), record("Ashish Vaswani"))[0] == "none"


def test_equal_initials_are_not_an_equal_family() -> None:
    assert not families_compatible(keys("A. Smith"), keys("A. Vaswani"))
    assert families_compatible(keys("A. Vaswani"), keys("Ashish Vaswani"))


@pytest.mark.parametrize(
    ("a", "b"),
    [("Zhang Wei", "Wei Zhang"), ("Wei Zhang", "Zhang Wei"), ("Vaswani Ashish", "Ashish Vaswani")],
)
def test_a_name_written_in_the_other_order_still_agrees(a: str, b: str) -> None:
    assert families_compatible(keys(a), keys(b))
    assert families_compatible(keys(b), keys(a))


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Smith Ashish", "Ashish Vaswani"),
        ("Wang Wei", "Wei Zhang"),
        ("Wei Wang", "Zhang Wei"),
        ("Kovacs Laszlo", "Laszlo Szabo"),
        ("Wei", "Wei Zhang"),
    ],
)
def test_a_given_name_read_as_a_family_does_not_agree_in_either_order(a: str, b: str) -> None:
    """One side written family-first without a comma: its given name is parsed as the family
    and meets the other side's swapped-order key (also a given name). The other words
    (``Smith`` and ``Vaswani``) must fit as well (section 8.2 step 6)."""
    assert not families_compatible(keys(a), keys(b))
    assert not families_compatible(keys(b), keys(a))


def test_initials_written_family_first_do_not_make_other_people_agree() -> None:
    smith = Person(raw="Smith A", given="Smith", family="A")
    vaswani = Person(raw="Vaswani A", given="Vaswani", family="A")
    assert not families_compatible(person_family_keys(smith), keys("A. Vaswani"))
    assert not families_compatible(keys("A. Smith"), person_family_keys(vaswani))
    assert families_compatible(person_family_keys(vaswani), keys("Ashish Vaswani"))
    assert families_compatible(person_family_keys(vaswani), keys("A. Vaswani"))


@pytest.mark.parametrize(
    "a",
    ["Zhang W.", "Zhang W", "Zhang Wei", "W. Zhang", "Zhang, Wei", "Zhang Wei-Ming", "Zhang Weiming"],
)
def test_the_written_forms_of_one_name_agree(a: str) -> None:
    other = "Wei-Ming Zhang" if "Ming" in a or "ming" in a else "Wei Zhang"
    assert families_compatible(keys(a), keys(other))
    assert families_compatible(keys(other), keys(a))


def test_people_who_share_only_their_given_names_have_no_family_in_common() -> None:
    mine = entry_view("Wei Wang and Ming Liu and Hao Yang", WorkKind.JOURNAL_ARTICLE)
    theirs = record("Wei Zhang; Ming Li; Hao Chen")
    assert family_overlap(mine.author_families, theirs.author_families) == 0
    assert compare_authors(mine, theirs)[0] == "none"
    comps = compare_all(mine, theirs, CFG)
    applicable, _ = evaluate_constraints(mine, theirs, comps, CFG, id_candidate=True, sbmv_result=None)
    overlap = next(c for c in applicable if c.constraint_id == AUTHORS_OVERLAP)
    assert overlap.outcome.result is TriState.FALSE


# -- authors.family_sequence@2 on "Attention Is All You Need" ------------------------------------


def test_the_reported_reference_still_agrees_and_the_trace_shows_family_names() -> None:
    level, left, right = compare_authors(
        entry_view(
            "Vaswani, Ashish and Shazeer, Noam and Parmar, Niki and Uszkoreit, Jakob and Jones, Llion "
            "and Gomez, Aidan N. and Kaiser, Lukasz and Polosukhin, Illia"
        ),
        record(OPENALEX),
    )
    assert level == "all_family"
    assert left == right == FAMILIES


@pytest.mark.parametrize(
    "author",
    [
        "Ashish Vaswani and Noam Shazeer and Niki Parmar and Jakob Uszkoreit and Llion Jones and "
        "Aidan N. Gomez and Lukasz Kaiser and Illia Polosukhin",
        "A. Vaswani and N. Shazeer and N. Parmar and J. Uszkoreit and L. Jones and A. N. Gomez and "
        "L. Kaiser and I. Polosukhin",
        # family first without a comma (a three-word name needs its comma to be read at all)
        "Vaswani Ashish and Shazeer Noam and Parmar Niki and Uszkoreit Jakob and Jones Llion and "
        "Gomez, Aidan N. and Kaiser Lukasz and Polosukhin Illia",
    ],
    ids=["given_family", "initials", "family_given_no_comma"],
)
def test_every_written_form_of_the_real_authors_agrees(author: str) -> None:
    assert compare_authors(entry_view(author), record(OPENALEX))[0] == "all_family"


@pytest.mark.parametrize(
    ("author", "level"),
    [
        # every family wrong, given names right
        (
            "Ashish Smith and Noam Brown and Niki Taylor and Jakob Miller and Llion Wilson and "
            "Aidan N. Moore and Lukasz Clark and Illia Lewis",
            "none",
        ),
        # the first three families wrong
        (
            "Ashish Smith and Noam Brown and Niki Taylor and Jakob Uszkoreit and Llion Jones and "
            "Aidan N. Gomez and Lukasz Kaiser and Illia Polosukhin",
            "some_overlap",
        ),
        # the first author's family wrong
        (
            "Ashish Smith and Noam Shazeer and Niki Parmar and Jakob Uszkoreit and Llion Jones and "
            "Aidan N. Gomez and Lukasz Kaiser and Illia Polosukhin",
            "some_overlap",
        ),
    ],
    ids=["all_wrong", "three_wrong", "first_wrong"],
)
def test_wrong_families_with_the_right_given_names_do_not_agree(author: str, level: str) -> None:
    assert compare_authors(entry_view(author), record(OPENALEX))[0] == level


def test_wrong_families_with_the_right_initials_do_not_agree() -> None:
    initials = (
        "A. Vaswani; N. Shazeer; N. Parmar; J. Uszkoreit; L. Jones; A. N. Gomez; L. Kaiser; I. Polosukhin"
    )
    wrong = (
        "A. Smith and N. Brown and N. Taylor and J. Uszkoreit and L. Jones and A. N. Gomez and L. Kaiser "
        "and I. Polosukhin"
    )
    assert compare_authors(entry_view(wrong), record(initials))[0] == "some_overlap"


# -- first_author_similarity ---------------------------------------------------------------------


def test_a_shared_given_name_gives_no_first_author_support() -> None:
    sim = first_author_similarity(entry_view("Ashish Smith"), record("Ashish Vaswani"))
    assert sim is not None and sim < SBMV_FIRST_AUTHOR_SUPPORT
    assert first_author_similarity(entry_view("Zhang Wei"), record("Wei Zhang")) == 1.0
    assert first_author_similarity(entry_view("Vaswani, A."), record("Ashish Vaswani")) == 1.0


# -- property ------------------------------------------------------------------------------------

_WORD = st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=3, max_size=9).map(str.capitalize)


def _written(given_name: str, family: str, family_first: bool) -> Person:
    """A two-word name without a comma as the reader parses it: written family-first, the
    family word lands in the given-name slot."""
    if family_first:
        return Person(raw=f"{family} {given_name}", given=family, family=given_name)
    return Person(raw=f"{given_name} {family}", given=given_name, family=family)


@given(
    given_name=_WORD,
    family_a=_WORD,
    family_b=_WORD,
    orders=st.sampled_from([(False, False), (False, True), (True, False)]),
)
def test_two_people_with_one_given_name_and_two_families_never_agree(
    given_name: str, family_a: str, family_b: str, orders: tuple[bool, bool]
) -> None:
    """Two people with one given name and two families whose initials differ never agree,
    whichever of them is written family-first without a comma. (When both are written
    family-first, both given names are read as families; that is the plain reading, in which
    given names are never compared, section 10.2.)"""
    assume(len({given_name.casefold(), family_a.casefold(), family_b.casefold()}) == 3)
    assume(family_a[0] != family_b[0])
    a = _written(given_name, family_a, orders[0])
    b = _written(given_name, family_b, orders[1])
    assert not families_compatible(person_family_keys(a), person_family_keys(b))
    assert not families_compatible(person_family_keys(b), person_family_keys(a))


@given(given_name=_WORD, family=_WORD, orders=st.sampled_from([(False, True), (True, False), (True, True)]))
def test_one_person_written_in_either_order_agrees(
    given_name: str, family: str, orders: tuple[bool, bool]
) -> None:
    assume(given_name.casefold() != family.casefold())
    a = _written(given_name, family, orders[0])
    b = _written(given_name, family, orders[1])
    assert families_compatible(person_family_keys(a), person_family_keys(b))
    assert families_compatible(person_family_keys(b), person_family_keys(a))
