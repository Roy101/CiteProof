"""Author lists whose given names are right and whose family names are wrong are never verified
(``authors.family_sequence@2``).

Under ``authors.family_sequence@1`` the swapped-order key of a ``Given Family`` name (its given
name, section 8.2 step 5 (c)) agreed with the other side's swapped-order key, so equal given
names counted as equal families. Every reference below that names other people was VERIFIED
with no difference against OpenAlex's ``raw_author_name`` display names of W2626778328. The
names written in another legitimate form stay VERIFIED, and a family-first name written without
a comma is never taken for another person's (``HYBRID_SUSPECTED``).
"""

from __future__ import annotations

import pytest

from citeproof.model import Outcome, Verdict, WorkKind
from citeproof.model.person import Person
from citeproof.model.verdict import VerificationResult
from tests.unit.verdict.builders import Run, entry, provider_record

TITLE = "Attention Is All You Need"
NIPS = "Advances in Neural Information Processing Systems"
OPENALEX = (
    "Ashish Vaswani; Noam Shazeer; Niki Parmar; Jakob Uszkoreit; Llion Jones; Aidan N.Gomez; "
    "Lukasz Kaiser; Illia Polosukhin"
)
INITIALS = "A. Vaswani; N. Shazeer; N. Parmar; J. Uszkoreit; L. Jones; A. N. Gomez; L. Kaiser; I. Polosukhin"
CERTIFIED = (Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS)


def decide(
    author: str,
    authors: str | tuple[Person, ...] = OPENALEX,
    *,
    provider: str = "openalex",
    title: str = TITLE,
) -> VerificationResult:
    """The entry's verdict when the only search hit is one record of ``title`` (NeurIPS 2017)."""
    rec = entry(
        {"author": author, "title": title, "year": "2017", "booktitle": NIPS}, entry_type="inproceedings"
    )
    hit = provider_record(
        provider,
        "W2626778328" if provider == "openalex" else "10.5555/3295222.3295349",
        title=title,
        authors=authors,
        year=2017,
        kind=WorkKind.PROCEEDINGS_ARTICLE,
        container=NIPS,
    )
    run = Run(rec, WorkKind.PROCEEDINGS_ARTICLE)
    run.search(provider, Outcome.FOUND, hit)
    return run.decide()


# -- wrong families, right given names ----------------------------------------------------------


@pytest.mark.parametrize(
    "author",
    [
        "Ashish Smith and Noam Shazeer and Niki Parmar and Jakob Uszkoreit and Llion Jones and "
        "Aidan N. Gomez and Lukasz Kaiser and Illia Polosukhin",
        "Ashish Smith and Noam Brown and Niki Taylor and Jakob Uszkoreit and Llion Jones and "
        "Aidan N. Gomez and Lukasz Kaiser and Illia Polosukhin",
        "Ashish Smith and Noam Brown and Niki Taylor and Jakob Miller and Llion Wilson and "
        "Aidan N. Gomez and Lukasz Clark and Illia Lewis",
    ],
    ids=["first_author_wrong", "three_wrong", "seven_wrong"],
)
def test_wrong_families_with_the_right_given_names_are_not_verified(author: str) -> None:
    assert decide(author).verdict not in CERTIFIED


@pytest.mark.parametrize(
    "author",
    [
        "A. Smith and N. Shazeer and N. Parmar and J. Uszkoreit and L. Jones and A. N. Gomez and "
        "L. Kaiser and I. Polosukhin",
        "A. Smith and N. Brown and N. Taylor and J. Uszkoreit and L. Jones and A. N. Gomez and "
        "L. Kaiser and I. Polosukhin",
    ],
    ids=["first_author_wrong", "three_wrong"],
)
def test_wrong_families_with_the_right_initials_are_not_verified(author: str) -> None:
    assert decide(author, INITIALS).verdict not in CERTIFIED


def test_other_people_with_the_same_given_names_are_not_verified() -> None:
    """Common given names (here Chinese ones) shared by two different author lists."""
    title = "Graph Contrastive Learning for Sparse Traffic Forecasting"
    v = decide("Wei Wang and Ming Liu and Hao Yang", "Wei Zhang; Ming Li; Hao Chen", title=title)
    assert v.verdict not in CERTIFIED


def test_against_a_registry_of_record_the_wrong_families_are_a_stated_difference() -> None:
    structured = tuple(
        Person(raw=f"{family}, {given}", given=given, family=family)
        for given, family in (
            ("Ashish", "Vaswani"),
            ("Noam", "Shazeer"),
            ("Niki", "Parmar"),
            ("Jakob", "Uszkoreit"),
            ("Llion", "Jones"),
            ("Aidan N.", "Gomez"),
            ("Lukasz", "Kaiser"),
            ("Illia", "Polosukhin"),
        )
    )
    v = decide(
        "Ashish Smith and Noam Brown and Niki Taylor and Jakob Uszkoreit and Llion Jones and "
        "Aidan N. Gomez and Lukasz Kaiser and Illia Polosukhin",
        structured,
        provider="crossref",
    )
    assert v.verdict is Verdict.METADATA_MISMATCH
    assert any(d.field == "author" for d in v.field_differences)


# -- the real authors in every written form ------------------------------------------------------


@pytest.mark.parametrize(
    ("author", "authors"),
    [
        (
            "Vaswani, Ashish and Shazeer, Noam and Parmar, Niki and Uszkoreit, Jakob and Jones, Llion and "
            "Gomez, Aidan N. and Kaiser, Lukasz and Polosukhin, Illia",
            OPENALEX,
        ),
        (
            "Ashish Vaswani and Noam Shazeer and Niki Parmar and Jakob Uszkoreit and Llion Jones and "
            "Aidan N. Gomez and Lukasz Kaiser and Illia Polosukhin",
            OPENALEX,
        ),
        (
            "Vaswani, A. and Shazeer, N. and Parmar, N. and Uszkoreit, J. and Jones, L. and Gomez, A. N. and "
            "Kaiser, L. and Polosukhin, I.",
            OPENALEX,
        ),
        (
            "A. Vaswani and N. Shazeer and N. Parmar and J. Uszkoreit and L. Jones and A. N. Gomez and "
            "L. Kaiser and I. Polosukhin",
            INITIALS,
        ),
    ],
    ids=["family_comma_given", "given_family", "family_comma_initials", "initials_family"],
)
def test_the_real_authors_are_verified_in_every_written_form(author: str, authors: str) -> None:
    v = decide(author, authors)
    assert v.verdict is Verdict.VERIFIED
    assert not v.field_differences


@pytest.mark.parametrize(
    "author",
    [
        "Zhang Wei and Li Ming and Chen Hao",
        "Wei Zhang and Ming Li and Hao Chen",
        "Zhang, Wei and Li, Ming and Chen, Hao",
    ],
    ids=["family_first_no_comma", "given_family", "family_comma_given"],
)
def test_family_first_names_without_a_comma_are_the_same_people(author: str) -> None:
    """Dropping the swapped-order key instead would turn these into HYBRID_SUSPECTED."""
    title = "Graph Contrastive Learning for Sparse Traffic Forecasting"
    v = decide(author, "Wei Zhang; Ming Li; Hao Chen", title=title)
    assert v.verdict is Verdict.VERIFIED


# -- one side written family-first without a comma ----------------------------------------------

TRAFFIC = "Graph Contrastive Learning for Sparse Traffic Forecasting"
OPENALEX_FAMILY_FIRST = (
    "Vaswani A; Shazeer N; Parmar N; Uszkoreit J; Jones L; Gomez AN; Kaiser L; Polosukhin I"
)


@pytest.mark.parametrize(
    ("author", "authors", "title"),
    [
        (
            "Smith Ashish and Brown Noam and Taylor Niki and Miller Jakob and Wilson Llion and "
            "Gomez, Aidan N. and Clark Lukasz and Lewis Illia",
            OPENALEX,
            TITLE,
        ),
        ("Smith Ashish and others", OPENALEX, TITLE),
        (
            "Smith A and Brown N and Taylor N and Miller J and Wilson L and Gomez, A. N. and Clark L "
            "and Lewis I",
            INITIALS,
            TITLE,
        ),
        (
            "A. Smith and N. Brown and N. Taylor and J. Miller and L. Wilson and A. N. Gomez and "
            "L. Clark and I. Lewis",
            OPENALEX_FAMILY_FIRST,
            TITLE,
        ),
        ("Wang Wei and Liu Ming and Yang Hao", "Wei Zhang; Ming Li; Hao Chen", TRAFFIC),
        ("Wei Wang and Ming Liu and Hao Yang", "Zhang Wei; Li Ming; Chen Hao", TRAFFIC),
        ("Wei and Ming", "Wei Zhang; Ming Li", TRAFFIC),
    ],
    ids=[
        "entry_family_first",
        "entry_family_first_truncated",
        "entry_family_initials",
        "record_family_initials",
        "entry_family_first_cjk",
        "record_family_first_cjk",
        "given_names_alone",
    ],
)
def test_a_given_name_read_as_a_family_never_certifies_other_people(
    author: str, authors: str, title: str
) -> None:
    """Written family-first without a comma, a given name lands in the family slot and meets
    the other side's swapped-order key (also a given name)."""
    v = decide(author, authors, title=title)
    assert v.verdict not in (*CERTIFIED, Verdict.HYBRID_SUSPECTED, Verdict.LIKELY_FABRICATED)


@pytest.mark.parametrize(
    ("author", "authors"),
    [
        (
            "Vaswani Ashish and Shazeer Noam and Parmar Niki and Uszkoreit Jakob and Jones Llion and "
            "Gomez, Aidan N. and Kaiser Lukasz and Polosukhin Illia",
            OPENALEX,
        ),
        (
            "Vaswani A and Shazeer N and Parmar N and Uszkoreit J and Jones L and Gomez, A. N. and "
            "Kaiser L and Polosukhin I",
            OPENALEX,
        ),
        (
            "Vaswani A and Shazeer N and Parmar N and Uszkoreit J and Jones L and Gomez, A. N. and "
            "Kaiser L and Polosukhin I",
            INITIALS,
        ),
        (
            "Ashish Vaswani and Noam Shazeer and Niki Parmar and Jakob Uszkoreit and Llion Jones and "
            "Aidan N. Gomez and Lukasz Kaiser and Illia Polosukhin",
            OPENALEX_FAMILY_FIRST,
        ),
    ],
    ids=["entry_family_given", "entry_family_initials", "both_initials", "record_family_initials"],
)
def test_the_real_authors_written_family_first_are_verified(author: str, authors: str) -> None:
    assert decide(author, authors).verdict is Verdict.VERIFIED


@pytest.mark.parametrize(
    "author",
    ["Zhang W. and Li M. and Chen H.", "Zhang W and Li M and Chen H", "W. Zhang and M. Li and H. Chen"],
)
def test_initials_in_either_order_are_the_same_people(author: str) -> None:
    assert decide(author, "Wei Zhang; Ming Li; Hao Chen", title=TRAFFIC).verdict is Verdict.VERIFIED


# -- names that may be one person are never evidence of a hybrid ---------------------------------


@pytest.mark.parametrize(
    ("author", "authors"),
    [
        ("Wei Chang and Ming Li", "Wei Zhang; Ming Lee"),
        ("Jae Lee and Min Park", "Jae Yi; Min Pak"),
        (
            "Sergei Tchaikovsky and Yuri Gagarine and Ivan Petroff",
            "Sergei Chaikovskii; Yuri Gagarin; Ivan Petrov",
        ),
        ("Zhang Wei Ming and Li Xiao Hong", "Wei-Ming Zhang; Xiao-Hong Li"),
        ("Zhang Wei Ming and Li Xiao Hong", "Wei Ming Zhang; Xiao Hong Li"),
    ],
    ids=["chang_zhang", "lee_yi", "russian", "three_words", "three_words_unhyphenated"],
)
def test_romanized_or_family_first_names_abstain_instead_of_a_hybrid(author: str, authors: str) -> None:
    """Family names in another romanization, or a family-first name whose given name has two
    words: the names may be the record's, so the reference is neither certified nor called a
    hybrid of two works."""
    v = decide(author, authors, title=TRAFFIC)
    assert v.verdict not in (*CERTIFIED, Verdict.HYBRID_SUSPECTED, Verdict.LIKELY_FABRICATED)
