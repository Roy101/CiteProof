# Unicode dashes are the subject matter here.
# ruff: noqa: RUF001
"""Year/month/date parsing from BibTeX fields (month macros, biblatex date ranges) into DateParts.

Implements VERIFICATION_PROTOCOL.md section 8.6 (``normalize.dates@1``):

* :func:`parse_year`: the first year ``1500``-``2199`` in a value; a single trailing letter
  (``2019a``) is dropped with the reason ``year_suffix_letter``; a range or alternative
  (``2019/2020``, ``2019--2020``) gives the first year and the second as an alternative;
  values without a year (``in press``, ``n.d.``) give ``None`` with ``year_not_numeric``.
* :func:`parse_month`: BibTeX month macros (``jan``..``dec``), biblatex integers ``1``-``12``
  and English month names and abbreviations. :func:`month_macro` gives the macro a value
  maps to unambiguously (rule ``bibtex.month_format``, CP-SYN-008).
* :func:`parse_date`: biblatex ``date`` values (ISO 8601 ``YYYY``, ``YYYY-MM``,
  ``YYYY-MM-DD``, EDTF ranges ``start/end`` with open ends, and the ``~``/``?``/``%``
  qualifiers, which are recorded but do not change the parts).
* :func:`entry_issued`: the entry date (``date`` if present, else ``year`` + ``month``).
* Year helpers for the verdict and rules: :func:`year_distance` (the distance to a record's
  year *set*), :func:`is_after_as_of` (``internal.year_after_as_of_date``) and
  :func:`year_plausible`. "Today" is always the caller's ``as_of_date``; the clock is never
  read.
"""

from __future__ import annotations

import calendar
import datetime as dt
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Final, Literal

from citeproof.core.normalize.text import clean, scrub_surrogates
from citeproof.model.record import DateParts

__all__ = [
    "DATES",
    "MAX_YEAR",
    "MIN_YEAR",
    "MONTH_MACROS",
    "MONTH_NAMES",
    "TRANSFORM_IDS",
    "YEAR_NOT_NUMERIC",
    "YEAR_RE",
    "YEAR_SUFFIX_LETTER",
    "DateResult",
    "IssuedResult",
    "MonthResult",
    "YearResult",
    "entry_issued",
    "is_after_as_of",
    "month_macro",
    "parse_date",
    "parse_month",
    "parse_year",
    "year_distance",
    "year_plausible",
]

DATES: Final = "normalize.dates@1"
TRANSFORM_IDS: Final[tuple[str, ...]] = (DATES,)

#: Section 8.6 step 2: the year pattern (1500-2199, not inside a longer number).
YEAR_RE: Final = re.compile(r"(?<!\d)(1[5-9]\d\d|20\d\d|21\d\d)(?!\d)")
MIN_YEAR: Final = 1500
MAX_YEAR: Final = 2199

YEAR_SUFFIX_LETTER: Final = "year_suffix_letter"
YEAR_NOT_NUMERIC: Final = "year_not_numeric"
_YEAR_AMBIGUOUS: Final = "year_ambiguous"
_DATE_UNPARSEABLE: Final = "date_unparseable"

#: BibTeX's predefined month macros (plain.bst ``MACRO {jan}`` ...).
MONTH_MACROS: Final[tuple[str, ...]] = (
    "jan",
    "feb",
    "mar",
    "apr",
    "may",
    "jun",
    "jul",
    "aug",
    "sep",
    "oct",
    "nov",
    "dec",
)
#: English month names (fixed; ``calendar.month_name`` depends on the process locale).
MONTH_NAMES: Final[tuple[str, ...]] = (
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
)
_MONTH_NAMES: Final[dict[str, int]] = {name: i + 1 for i, name in enumerate(MONTH_NAMES)}
_EXTRA_ABBREVS: Final[dict[str, int]] = {"sept": 9}
_MONTH_ABBREVS: Final[dict[str, int]] = {m: i + 1 for i, m in enumerate(MONTH_MACROS)}

_YEAR_RANGE_RE: Final = re.compile(
    r"(?<!\d)(1[5-9]\d\d|20\d\d|21\d\d)[a-z]?\s*"
    r"(?:(?:/|--?|–|—|‐)\s*(1[5-9]\d\d|20\d\d|21\d\d|\d\d)|or\s+(1[5-9]\d\d|20\d\d|21\d\d))(?![\d])",
    re.IGNORECASE,
)


# -- years -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class YearResult:
    """A parsed year. ``alternatives`` holds the second year of a range or alternative."""

    raw: str
    year: int | None
    alternatives: tuple[int, ...] = ()
    reasons: tuple[str, ...] = ()
    transforms: tuple[str, ...] = (DATES,)


def parse_year(raw: str) -> YearResult:
    """Section 8.6 steps 2-4 on one ``year`` (or ``date``) value."""
    text = clean(scrub_surrogates(raw))
    match = YEAR_RE.search(text)
    if match is None:
        return YearResult(raw, None, reasons=(YEAR_NOT_NUMERIC,) if text else ())
    year = int(match.group(1))
    reasons: set[str] = set()
    tail = text[match.end(1) :]
    if re.match(r"[a-z](?![a-z])", tail, re.IGNORECASE):
        reasons.add(YEAR_SUFFIX_LETTER)
    alternatives: tuple[int, ...] = ()
    span = _YEAR_RANGE_RE.match(text, match.start(1))
    if span is not None:
        second_text = span.group(2) or span.group(3)
        second = int(second_text) if len(second_text) == 4 else int(str(year)[:2] + second_text)
        if second > year or (len(second_text) == 4 and second != year):
            alternatives = (second,)
            reasons.add(_YEAR_AMBIGUOUS)
    return YearResult(raw, year, alternatives, tuple(sorted(reasons)))


# -- months ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MonthResult:
    """A parsed month. ``form`` says how it was written: ``macro`` (``jan``, the BibTeX
    macro or its lower-case abbreviation), ``integer`` (biblatex ``1``-``12``), ``name``
    (``January``), ``abbreviation`` (``Jan.``, ``Sept``) or ``None`` (unparseable)."""

    raw: str
    month: int | None
    form: Literal["macro", "integer", "name", "abbreviation"] | None
    reasons: tuple[str, ...] = ()


def parse_month(raw: str) -> MonthResult:
    """Parse one ``month`` value (decoded text). A range (``jan--feb``, ``May/June``) gives
    the first month; anything else that is not a month gives ``None`` with
    ``date_unparseable``."""
    text = clean(scrub_surrogates(raw)).strip("{}").strip()
    if not text:
        return MonthResult(raw, None, None)
    first = re.split(r"\s*(?:--?|–|—|/)\s*", text, maxsplit=1)[0].strip()
    if re.fullmatch(r"[0-9]+", first):
        value = int(first)
        if 1 <= value <= 12:
            return MonthResult(raw, value, "integer")
        return MonthResult(raw, None, None, (_DATE_UNPARSEABLE,))
    if first in MONTH_MACROS:
        return MonthResult(raw, _MONTH_ABBREVS[first], "macro")
    folded = first.casefold().rstrip(".")
    if folded in _MONTH_NAMES and not first.endswith("."):
        return MonthResult(raw, _MONTH_NAMES[folded], "name")
    abbreviations = _MONTH_ABBREVS | _EXTRA_ABBREVS | _MONTH_NAMES
    if folded in abbreviations:
        return MonthResult(raw, abbreviations[folded], "abbreviation")
    return MonthResult(raw, None, None, (_DATE_UNPARSEABLE,))


def month_macro(raw: str) -> str | None:
    """The BibTeX month macro a value maps to unambiguously (``January`` -> ``jan``,
    ``3`` -> ``mar``); ``None`` for a range or a value that is not a single month."""
    text = clean(scrub_surrogates(raw)).strip("{}").strip()
    if re.search(r"--?|–|—|/", text):
        return None
    parsed = parse_month(text)
    return None if parsed.month is None else MONTH_MACROS[parsed.month - 1]


# -- biblatex dates --------------------------------------------------------------------------

_ISO_DATE_RE: Final = re.compile(
    r"^(-?\d{4})(?:-(\d{2})(?:-(\d{2}))?)?(?:T[\d:.]+(?:Z|[+-]\d{2}:?\d{2})?)?([~?%]?)$"
)


@dataclass(frozen=True, slots=True)
class DateResult:
    """A parsed biblatex date. ``start``/``end`` are ``None`` for an open or unknown end;
    ``is_range`` is set for ``start/end`` values; ``qualifiers`` collects ``circa`` (``~``),
    ``uncertain`` (``?``) and ``uncertain_circa`` (``%``)."""

    raw: str
    start: DateParts | None
    end: DateParts | None = None
    is_range: bool = False
    qualifiers: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()
    transforms: tuple[str, ...] = (DATES,)


_QUALIFIERS: Final = {"~": "circa", "?": "uncertain", "%": "uncertain_circa"}


def _iso_part(text: str) -> tuple[DateParts | None, str | None, bool]:
    """Parse one side of a date. Returns (parts, qualifier, ok)."""
    text = text.strip()
    if text in ("", ".."):
        return None, None, True
    match = _ISO_DATE_RE.fullmatch(text)
    if match is None:
        return None, None, False
    year = int(match.group(1))
    if not 1 <= year <= 9999:
        return None, None, False
    month = int(match.group(2)) if match.group(2) else None
    day = int(match.group(3)) if match.group(3) else None
    if month is not None and not 1 <= month <= 12:
        # EDTF seasons (21-24) and invalid months: keep the year only
        if 21 <= month <= 41 and day is None:
            return DateParts(year=year), _QUALIFIERS.get(match.group(4)), True
        return None, None, False
    if day is not None:
        assert month is not None
        try:
            dt.date(year, month, day)
        except ValueError:
            return None, None, False
    return DateParts(year=year, month=month, day=day), _QUALIFIERS.get(match.group(4)), True


def parse_date(raw: str) -> DateResult:
    """Parse a biblatex ``date`` (or ``urldate``/``eventdate``) value. An unparseable value
    gives ``start=None`` with ``date_unparseable``."""
    text = clean(scrub_surrogates(raw))
    if not text:
        return DateResult(raw, None)
    is_range = "/" in text
    left, _, right = text.partition("/")
    start, q1, ok1 = _iso_part(left)
    end, q2, ok2 = _iso_part(right) if is_range else (None, None, True)
    if not (ok1 and ok2) or (start is None and end is None):
        return DateResult(raw, None, reasons=(_DATE_UNPARSEABLE,))
    qualifiers = tuple(sorted({q for q in (q1, q2) if q is not None}))
    return DateResult(raw, start, end, is_range, qualifiers)


# -- the entry date --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class IssuedResult:
    """The entry's publication date (section 8.6 "Entry year"): ``issued`` is ``None`` when no
    year could be found; ``year_alternatives`` are second years of ranges; ``source`` names
    the field the year came from."""

    issued: DateParts | None
    year_alternatives: tuple[int, ...] = ()
    source: Literal["date", "year"] | None = None
    reasons: tuple[str, ...] = ()
    transforms: tuple[str, ...] = (DATES,)

    @property
    def year(self) -> int | None:
        return None if self.issued is None else self.issued.year


def entry_issued(fields: Mapping[str, str]) -> IssuedResult:
    """The entry date from decoded field values: biblatex ``date`` if present, else ``year``
    plus ``month`` and ``day``. A ``date`` that does not parse falls back to the year pattern
    on its text (step 2)."""
    reasons: set[str] = set()
    date_value = (fields.get("date") or "").strip()
    if date_value:
        parsed = parse_date(date_value)
        if parsed.start is not None:
            alternatives: tuple[int, ...] = ()
            if parsed.end is not None and parsed.end.year != parsed.start.year:
                alternatives = (parsed.end.year,)
                reasons.add(_YEAR_AMBIGUOUS)
            return IssuedResult(parsed.start, alternatives, "date", tuple(sorted(reasons)))
        if parsed.end is not None:
            return IssuedResult(DateParts(year=parsed.end.year), (), "date", ())
        reasons.update(parsed.reasons)
        fallback = parse_year(date_value)
        if fallback.year is not None:
            reasons.update(fallback.reasons)
            return IssuedResult(
                DateParts(year=fallback.year), fallback.alternatives, "date", tuple(sorted(reasons))
            )
    year_value = (fields.get("year") or "").strip()
    if not year_value:
        return IssuedResult(None, reasons=tuple(sorted(reasons)))
    year = parse_year(year_value)
    reasons.update(year.reasons)
    if year.year is None:
        return IssuedResult(None, source="year", reasons=tuple(sorted(reasons)))
    month: int | None = None
    day: int | None = None
    month_value = (fields.get("month") or "").strip()
    if month_value:
        parsed_month = parse_month(month_value)
        month = parsed_month.month
        reasons.update(parsed_month.reasons)
    day_value = (fields.get("day") or "").strip()
    if month is not None and re.fullmatch(r"[0-9]+", day_value):
        candidate = int(day_value)
        if 1 <= candidate <= calendar.monthrange(year.year, month)[1]:
            day = candidate
        else:
            reasons.add(_DATE_UNPARSEABLE)
    issued = DateParts(year=year.year, month=month, day=day)
    return IssuedResult(issued, year.alternatives, "year", tuple(sorted(reasons)))


# -- year helpers ----------------------------------------------------------------------------


def year_distance(entry_year: int | None, year_set: Iterable[int]) -> int | None:
    """Section 8.6 "Distance": ``min |entry_year - y|`` over the record's year set; ``None``
    when either side has no year."""
    years = list(year_set)
    if entry_year is None or not years:
        return None
    return min(abs(entry_year - y) for y in years)


def is_after_as_of(year: int | None, as_of_date: dt.date) -> bool:
    """``internal.year_after_as_of_date`` / CP-META-009: the year is later than the year of
    the run's ``as_of_date``."""
    return year is not None and year > as_of_date.year


def year_plausible(year: int | None, as_of_date: dt.date, *, min_year: int = MIN_YEAR) -> bool:
    """True when ``min_year <= year <= as_of_date.year + 1`` (a forthcoming work may carry next
    year's date). ``None`` is not plausible."""
    return year is not None and min_year <= year <= as_of_date.year + 1
