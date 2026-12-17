# Unicode dashes and full-width digits are the subject matter of these tests.
# ruff: noqa: RUF001
"""Property tests : identifier normalization is idempotent, DOI readings are sorted
(after the base reading) and unique, and no normalizer raises on arbitrary Unicode."""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from citeproof.core.normalize import dates, names, pages, titles, venues
from citeproof.core.normalize import identifiers as ids
from citeproof.model.enums import IdentifierType
from citeproof.model.identifiers import PATTERNS

pytestmark = pytest.mark.property

any_unicode = st.text(st.characters(exclude_categories=()), max_size=60)

_doi_atoms = st.sampled_from(
    [
        *list("abcXYZ0123456789-._;()/:<>[]{}\"', \n%"),
        "10.",
        "1000",
        "10.1145/",
        "https://doi.org/",
        "doi:",
        "DOI ",
        "%2F",
        "%25",
        "\\_",
        "\\textunderscore ",
        "­",
        "​",
        "–",
        "−",
        "１",
        "-\n",
    ]
)
doi_like = st.lists(_doi_atoms, max_size=25).map("".join)
doi_seeded = st.builds(lambda a, b: f"10.{a}/{b}", st.integers(1000, 999999999), doi_like)

_arxiv_atoms = st.sampled_from(
    [
        *list("0123456789./v-"),
        "arXiv:",
        "https://arxiv.org/abs/",
        "hep-th/",
        "math.AG/",
        "abs/",
        ".pdf",
        "1706.03762",
        "9901001",
        "v12",
    ]
)
arxiv_like = st.lists(_arxiv_atoms, max_size=12).map("".join)
digits_like = st.text(st.sampled_from(list("0123456789Xx- ")), max_size=20)
LINE_BREAK = [ids.LINE_BREAK_IN_IDENTIFIER]
AMBIGUOUS = ["dehyphenation_ambiguous"]


@given(st.one_of(doi_like, doi_seeded, any_unicode), st.booleans())
@settings(max_examples=400)
def test_clean_doi_is_idempotent_and_canonical(raw: str, line_break: bool) -> None:
    value = ids.clean_doi(raw, line_break=line_break)
    if value is None:
        return
    assert ids.clean_doi(value) == value
    assert ids.clean_doi(value, line_break=True) == value
    assert re.fullmatch(PATTERNS[IdentifierType.DOI], value)
    assert ids.DOI_VALID_RE.fullmatch(value)


@given(
    st.one_of(doi_like, doi_seeded),
    st.sampled_from([(), LINE_BREAK, AMBIGUOUS]),
    st.lists(doi_seeded, max_size=4),
)
@settings(max_examples=400)
def test_doi_readings_are_sorted_unique_and_capped(raw: str, reasons: list[str], alts: list[str]) -> None:
    result = ids.normalize_doi(raw, reasons=reasons, alternatives=alts)
    readings = result.readings
    assert len(readings) == len(set(readings))
    assert len(readings) <= ids.MAX_IDENTIFIER_READINGS
    if result.doi is not None:
        assert readings[0] == result.doi
        rest = readings[1:]
    else:
        rest = readings
    assert list(rest) == sorted(rest)
    for reading in readings:
        assert ids.clean_doi(reading) == reading
    assert ("doi_reading_alternatives" in result.reasons) == (len(readings) > 1 or result.readings_truncated)
    # determinism: the same input gives the same result
    assert ids.normalize_doi(raw, reasons=reasons, alternatives=alts) == result


@given(st.one_of(arxiv_like, any_unicode))
@settings(max_examples=300)
def test_arxiv_is_idempotent(raw: str) -> None:
    parsed = ids.normalize_arxiv(raw)
    if parsed is None:
        return
    assert re.fullmatch(PATTERNS[IdentifierType.ARXIV], parsed.base)
    again = ids.normalize_arxiv(parsed.base)
    assert again is not None and again.base == parsed.base and again.version is None
    versioned = ids.normalize_arxiv(parsed.versioned)
    assert versioned == parsed


@given(st.one_of(digits_like, any_unicode))
@settings(max_examples=300)
def test_isbn_issn_are_idempotent(raw: str) -> None:
    isbn = ids.normalize_isbn(raw)
    if isbn.isbn13 is not None:
        assert isbn.checksum_valid is True
        assert ids.normalize_isbn(isbn.isbn13).isbn13 == isbn.isbn13
        assert re.fullmatch(PATTERNS[IdentifierType.ISBN], isbn.isbn13)
    issn = ids.normalize_issn(raw)
    if issn.issn is not None:
        assert ids.normalize_issn(issn.issn).issn == issn.issn
        assert re.fullmatch(PATTERNS[IdentifierType.ISSN], issn.issn)


@given(st.integers(0, 10**9 - 1))
def test_every_isbn10_with_its_check_digit_is_valid(n: int) -> None:
    first9 = f"{n:09d}"
    isbn10 = first9 + ids.isbn10_check_digit(first9)
    result = ids.normalize_isbn(isbn10)
    assert result.checksum_valid and result.isbn13 == ids.isbn10_to_13(isbn10)
    wrong = first9 + ("0" if isbn10[-1] != "0" else "1")
    assert ids.normalize_isbn(wrong).checksum_valid is False


@given(st.integers(0, 10**7 - 1))
def test_every_issn_with_its_check_digit_is_valid(n: int) -> None:
    first7 = f"{n:07d}"
    issn = first7 + ids.issn_check_digit(first7)
    assert ids.normalize_issn(issn).checksum_valid
    wrong = first7 + ("0" if issn[-1] != "0" else "1")
    assert ids.normalize_issn(wrong).checksum_valid is False


_SIMPLE: list[tuple[Callable[[str], str | None], IdentifierType]] = [
    (ids.normalize_pmid, IdentifierType.PMID),
    (ids.normalize_pmcid, IdentifierType.PMCID),
    (ids.normalize_dblp, IdentifierType.DBLP),
    (ids.normalize_openalex, IdentifierType.OPENALEX),
    (ids.normalize_s2, IdentifierType.S2),
    (ids.normalize_s2_corpus, IdentifierType.S2_CORPUS),
]


@given(st.one_of(any_unicode, st.text(st.sampled_from(list("0123456789PMCWpmcw/abc:DBLP")), max_size=20)))
@settings(max_examples=300)
def test_other_identifiers_are_idempotent(raw: str) -> None:
    for fn, itype in _SIMPLE:
        value = fn(raw)
        if value is not None:
            assert fn(value) == value
            assert re.fullmatch(PATTERNS[itype], value), (itype, value)


@given(
    st.dictionaries(
        st.sampled_from(
            ["doi", "url", "note", "eprint", "archiveprefix", "isbn", "issn", "pmid", "journal", "volume"]
        ),
        any_unicode,
        max_size=6,
    )
)
@settings(max_examples=200)
def test_extract_identifiers_never_raises(fields: dict[str, str]) -> None:
    result = ids.extract_identifiers(fields)
    assert list(result.reasons) == sorted(set(result.reasons))
    assert list(result.transforms) == sorted(set(result.transforms))


@given(any_unicode)
@settings(max_examples=300)
def test_names_never_raise_and_keys_are_stable(raw: str) -> None:
    parsed = names.parse_name_list(raw)
    for person in parsed.persons:
        keys = names.name_keys(person)
        assert names.fold_name(keys.primary.family) == keys.primary.family or names.is_cjk(
            keys.primary.family
        )
        assert names.compatible(person, person) or not keys.primary.family
    names.person_from_display(raw)
    names.person_from_dblp(raw)
    names.person_from_parts(raw, raw, name=raw)


@given(any_unicode)
@settings(max_examples=300)
def test_fold_name_is_idempotent(raw: str) -> None:
    once = names.fold_name(raw)
    assert names.fold_name(once) == once


@given(any_unicode)
@settings(max_examples=300)
def test_dates_never_raise(raw: str) -> None:
    year = dates.parse_year(raw)
    if year.year is not None:
        assert dates.MIN_YEAR <= year.year <= dates.MAX_YEAR
    dates.parse_month(raw)
    dates.month_macro(raw)
    dates.parse_date(raw)
    dates.entry_issued({"date": raw, "year": raw, "month": raw, "day": raw})


@given(st.integers(1500, 2199), st.sampled_from(["", "a", "/2021", "--1999", " or 2030"]))
def test_year_round_trip(year: int, tail: str) -> None:
    assert dates.parse_year(f"{year}{tail}").year == year


@given(st.one_of(any_unicode, st.text(st.sampled_from(list("0123456789-–,; xivlcXIVeSp.+to")), max_size=20)))
@settings(max_examples=300)
def test_pages_never_raise_and_bibtex_form_is_a_fixed_point(raw: str) -> None:
    parsed = pages.parse_pages(raw)
    form = parsed.bibtex()
    if form is not None and parsed.kind != "article_number":
        again = pages.parse_pages(form)
        assert again.bibtex() == form
        assert again.ascending == parsed.ascending
    pages.page_range_valid(raw)
    pages.is_implausible(parsed)


@given(any_unicode)
@settings(max_examples=200)
def test_venue_key_is_idempotent(raw: str) -> None:
    key = venues.venue_key(raw)
    assume("\\" not in key and "{" not in key)
    assert venues.venue_key(key) == key
    result = venues.normalize_venue(raw)
    assert set(result.core) <= set(result.key.split()) | set(titles.fold_key(result.decoded).split())


@given(any_unicode, any_unicode)
@settings(max_examples=200)
def test_venue_equivalence_is_symmetric(a: str, b: str) -> None:
    assert venues.venues_equivalent(a, b).equivalent == venues.venues_equivalent(b, a).equivalent


def test_as_of_date_is_an_argument() -> None:
    assert dates.is_after_as_of(2001, dt.date(2000, 1, 1))
