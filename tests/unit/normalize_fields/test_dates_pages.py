# Unicode dashes and full-width digits are the subject matter of these tests.
# ruff: noqa: RUF001
"""Dates (VERIFICATION_PROTOCOL.md section 8.6) and pages (section 8.8)."""

from __future__ import annotations

import datetime as dt

import pytest

from citeproof.core.normalize import dates, pages
from citeproof.core.refparse.reasons import REASONS
from citeproof.model.record import DateParts

AS_OF = dt.date(2026, 12, 12)

# -- years ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "year", "alternatives", "reasons"),
    [
        ("2019", 2019, (), ()),
        ("{2019}", 2019, (), ()),
        ("2019a", 2019, (), ("year_suffix_letter",)),
        ("2019b.", 2019, (), ("year_suffix_letter",)),
        ("2019/2020", 2019, (2020,), ("year_ambiguous",)),
        ("2019--2020", 2019, (2020,), ("year_ambiguous",)),
        ("2019–2020", 2019, (2020,), ("year_ambiguous",)),
        ("2019-20", 2019, (2020,), ("year_ambiguous",)),
        ("1999 or 2000", 1999, (2000,), ("year_ambiguous",)),
        ("2020-05-03", 2020, (), ()),  # ISO date: "05" is a month, not a year
        ("2019, 15", 2019, (), ()),
        ("c. 1850", 1850, (), ()),
        ("Published 2021 (online 2020)", 2021, (), ()),
        ("in press", None, (), ("year_not_numeric",)),
        ("forthcoming", None, (), ("year_not_numeric",)),
        ("n.d.", None, (), ("year_not_numeric",)),
        ("1499", None, (), ("year_not_numeric",)),
        ("22019", None, (), ("year_not_numeric",)),
        ("", None, (), ()),
    ],
)
def test_parse_year(
    raw: str, year: int | None, alternatives: tuple[int, ...], reasons: tuple[str, ...]
) -> None:
    result = dates.parse_year(raw)
    assert (result.year, result.alternatives, result.reasons) == (year, alternatives, reasons)
    assert all(code in REASONS for code in result.reasons)
    assert result.transforms == (dates.DATES,)


# -- months ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "month", "form", "macro"),
    [
        ("jan", 1, "macro", "jan"),
        ("dec", 12, "macro", "dec"),
        ("Jan", 1, "abbreviation", "jan"),
        ("Jan.", 1, "abbreviation", "jan"),
        ("Sept.", 9, "abbreviation", "sep"),
        ("January", 1, "name", "jan"),
        ("MARCH", 3, "name", "mar"),
        ("May", 5, "name", "may"),
        ("3", 3, "integer", "mar"),
        ("03", 3, "integer", "mar"),
        ("12", 12, "integer", "dec"),
        ("{June}", 6, "name", "jun"),
        ("May/June", 5, "name", None),  # a range: no unambiguous macro
        ("jan--feb", 1, "macro", None),
        ("13", None, None, None),
        ("0", None, None, None),
        ("Spring", None, None, None),
        ("", None, None, None),
    ],
)
def test_parse_month(raw: str, month: int | None, form: str | None, macro: str | None) -> None:
    result = dates.parse_month(raw)
    assert (result.month, result.form) == (month, form)
    assert dates.month_macro(raw) == macro
    if raw and month is None:
        assert result.reasons == ("date_unparseable",)


def test_month_tables() -> None:
    assert len(dates.MONTH_MACROS) == 12 and len(dates.MONTH_NAMES) == 12
    assert dates.MONTH_NAMES[8] == "september"


# -- biblatex dates -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "start", "end", "is_range", "qualifiers"),
    [
        ("2020", DateParts(year=2020), None, False, ()),
        ("2020-02", DateParts(year=2020, month=2), None, False, ()),
        ("2020-02-29", DateParts(year=2020, month=2, day=29), None, False, ()),
        ("2019/2020-01", DateParts(year=2019), DateParts(year=2020, month=1), True, ()),
        ("2020/", DateParts(year=2020), None, True, ()),
        ("2020/..", DateParts(year=2020), None, True, ()),
        ("/2020", None, DateParts(year=2020), True, ()),
        ("2020~", DateParts(year=2020), None, False, ("circa",)),
        ("2020?", DateParts(year=2020), None, False, ("uncertain",)),
        ("2020-06%", DateParts(year=2020, month=6), None, False, ("uncertain_circa",)),
        ("2020-21", DateParts(year=2020), None, False, ()),  # EDTF season: year only
        ("1999-12-31T10:00:00Z", DateParts(year=1999, month=12, day=31), None, False, ()),
    ],
)
def test_parse_date(
    raw: str, start: DateParts | None, end: DateParts | None, is_range: bool, qualifiers: tuple[str, ...]
) -> None:
    result = dates.parse_date(raw)
    assert (result.start, result.end, result.is_range, result.qualifiers) == (
        start,
        end,
        is_range,
        qualifiers,
    )
    assert result.reasons == ()


@pytest.mark.parametrize("raw", ["2021-02-29", "2020-13", "2020-00-01", "abc", "0000", "/", "20-01-01"])
def test_parse_date_invalid(raw: str) -> None:
    result = dates.parse_date(raw)
    assert result.start is None and result.end is None
    assert result.reasons == ("date_unparseable",)


def test_entry_issued_prefers_date() -> None:
    result = dates.entry_issued({"date": "2019-03-01", "year": "2018"})
    assert (result.issued, result.source) == (DateParts(year=2019, month=3, day=1), "date")
    ranged = dates.entry_issued({"date": "2019/2020"})
    assert (
        ranged.year == 2019 and ranged.year_alternatives == (2020,) and ranged.reasons == ("year_ambiguous",)
    )
    open_start = dates.entry_issued({"date": "/2020"})
    assert open_start.year == 2020


def test_entry_issued_year_month_day() -> None:
    result = dates.entry_issued({"year": "2020", "month": "feb", "day": "29"})
    assert result.issued == DateParts(year=2020, month=2, day=29)
    bad_day = dates.entry_issued({"year": "2021", "month": "feb", "day": "29"})
    assert bad_day.issued == DateParts(year=2021, month=2) and bad_day.reasons == ("date_unparseable",)
    bad_month = dates.entry_issued({"year": "2021", "month": "Spring"})
    assert bad_month.issued == DateParts(year=2021) and bad_month.reasons == ("date_unparseable",)
    suffix = dates.entry_issued({"year": "2019a"})
    assert suffix.year == 2019 and suffix.reasons == ("year_suffix_letter",)


def test_entry_issued_fallbacks() -> None:
    assert dates.entry_issued({}).issued is None
    press = dates.entry_issued({"year": "in press"})
    assert press.issued is None and press.reasons == ("year_not_numeric",)
    loose = dates.entry_issued({"date": "Spring 2019"})
    assert loose.year == 2019 and "date_unparseable" in loose.reasons


def test_year_helpers() -> None:
    assert dates.year_distance(2020, [2019, 2021, 2024]) == 1
    assert dates.year_distance(2020, []) is None
    assert dates.year_distance(None, [2020]) is None
    assert dates.is_after_as_of(2027, AS_OF)
    assert not dates.is_after_as_of(2026, AS_OF)
    assert not dates.is_after_as_of(None, AS_OF)
    assert dates.year_plausible(2027, AS_OF)
    assert not dates.year_plausible(2028, AS_OF)
    assert not dates.year_plausible(1499, AS_OF)
    assert not dates.year_plausible(None, AS_OF)


# -- pages ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "kind", "first", "last", "bibtex", "ascending", "count"),
    [
        ("123--130", "range", "123", "130", "123--130", True, 8),
        ("123-130", "range", "123", "130", "123--130", True, 8),
        ("123–130", "range", "123", "130", "123--130", True, 8),
        ("123—130", "range", "123", "130", "123--130", True, 8),
        ("123−130", "range", "123", "130", "123--130", True, 8),
        ("123‐130", "range", "123", "130", "123--130", True, 8),
        ("123 to 130", "range", "123", "130", "123--130", True, 8),
        ("pp. 123-130", "range", "123", "130", "123--130", True, 8),
        ("p. 7", "single", "7", "7", "7", None, 1),
        ("{123--130}", "range", "123", "130", "123--130", True, 8),
        ("1425-37", "range", "1425", "1437", "1425--1437", True, 13),  # abbreviated last page
        ("1425-20", "range", "1425", "1420", "1425--1420", False, None),  # still smaller: descending
        ("130-123", "range", "130", "123", "130--123", False, None),
        ("xii–xv", "range", "xii", "xv", "xii--xv", True, 4),
        ("XII-XV", "range", "xii", "xv", "xii--xv", True, 4),
        ("xv-xii", "range", "xv", "xii", "xv--xii", False, None),
        ("S12-19", "range", "S12", "S19", "S12--S19", True, 8),
        ("A1-A10", "range", "A1", "A10", "A1--A10", True, 10),
        ("1:1-1:12", "range", "1:1", "1:12", "1:1--1:12", True, 12),
        ("1-5, 9-12", "range", "1", "12", "1--5,9--12", True, 9),
        ("123+", "single", "123", "123", "123", None, 1),
        ("123ff.", "single", "123", "123", "123", None, 1),
        ("0123", "single", "123", "123", "123", None, 1),
        ("e0123456", "article_number", None, None, "e0123456", None, None),
    ],
)
def test_parse_pages(
    raw: str,
    kind: str,
    first: str | None,
    last: str | None,
    bibtex: str,
    ascending: bool | None,
    count: int | None,
) -> None:
    result = pages.parse_pages(raw)
    assert result.kind == kind
    assert (result.first, result.last) == (first, last)
    assert result.bibtex() == bibtex
    assert result.ascending is ascending
    assert result.page_count == count
    assert result.reasons == ()


def test_expansion_is_recorded() -> None:
    assert pages.parse_pages("1425-37").segments[0].expanded
    assert not pages.parse_pages("1425-1437").segments[0].expanded


@pytest.mark.parametrize("raw", ["abc", "12-34-56", "—", "see text", "1 2"])
def test_unparseable_pages(raw: str) -> None:
    result = pages.parse_pages(raw)
    assert result.kind is None and result.reasons == ("pages_unparseable",)
    assert "pages_unparseable" in REASONS
    assert not pages.page_range_valid(raw)


def test_article_numbers() -> None:
    eid = pages.parse_pages("", article_number="102345")
    assert eid.kind == "article_number" and eid.article_number == "102345" and eid.bibtex() == "102345"
    both = pages.parse_pages("1--12", article_number="e17")
    assert both.kind == "range" and both.article_number == "e17"
    assert pages.parse_pages(None).kind is None and pages.parse_pages(None).reasons == ()
    # a short letter-prefixed token is a supplement page, not an article number
    assert pages.parse_pages("S12").kind == "single"


def test_from_first_last() -> None:
    assert pages.from_first_last("1", "15").bibtex() == "1--15"
    assert pages.from_first_last("7", "7").bibtex() == "7"
    assert pages.from_first_last("7", None).bibtex() == "7"
    assert pages.from_first_last(None, None).kind is None


def test_page_range_valid_predicate() -> None:
    assert pages.page_range_valid("123--130")
    assert pages.page_range_valid("e0123456")
    assert pages.page_range_valid("123")
    assert pages.page_range_valid("")
    assert pages.page_range_valid(None)
    assert not pages.page_range_valid("130--123")
    assert not pages.page_range_valid("xv--xii")


def test_implausible_ranges() -> None:
    assert pages.is_implausible(pages.parse_pages("130-123"))
    assert pages.is_implausible(pages.parse_pages("1-501"))
    assert not pages.is_implausible(pages.parse_pages("1-500"))
    assert not pages.is_implausible(pages.parse_pages("e0123456"))
    assert pages.is_implausible(pages.parse_pages("1-50"), max_pages=10)
    assert pages.PAGE_RANGE_MAX == 500


def test_pages_equal() -> None:
    p = pages.parse_pages
    assert pages.pages_equal(p("123--130"), p("pp. 123–130"))
    assert pages.pages_equal(p("1425-37"), p("1425--1437"))
    assert pages.pages_equal(p("XII-XV"), p("xii–xv"))
    assert not pages.pages_equal(p("123--130"), p("123--131"))
    assert pages.pages_equal(p("e0123456"), p("E0123456"))
    assert pages.pages_equal(p(""), p("1-2")) is None
    assert pages.pages_equal(p("", article_number="e5"), p("e5"))


def test_roman_value() -> None:
    assert pages.roman_value("xii") == 12
    assert pages.roman_value("MCMXCIV") == 1994
    assert pages.roman_value("iiii") is None
    assert pages.roman_value("") is None
    assert pages.roman_value("abc") is None


@pytest.mark.parametrize(
    ("raw", "segments"),
    [
        ("1,234--1,240", [("1234", "1240")]),
        ("12,345-12,350", [("12345", "12350")]),
        ("1,234-1240", [("1234", "1240")]),
        ("1,000,001--1,000,010", [("1000001", "1000010")]),
        # a lone grouped number or a short list stays a list: it may well be one
        ("1,234", [("1", None), ("234", None)]),
        ("100,200", [("100", None), ("200", None)]),
        ("100-200, 300-310", [("100", "200"), ("300", "310")]),
    ],
)
def test_thousands_separators_in_a_page_range(raw: str, segments: list[tuple[str, str | None]]) -> None:
    parsed = pages.parse_pages(raw)
    assert [(s.first, s.last) for s in parsed.segments] == segments
    assert all(s.ascending is not False for s in parsed.segments)
