"""The country table: ISO 3166-1 alpha-2 codes with a short English name and a continent.

One committed file, ``countries.csv`` beside this module, read by the website build (the
Usage page of a static build) and by the server's usage summary
(:mod:`citeproof.pipeline.usage`). It lives here, not in ``citeproof.data``: that package
holds the data that checking results depend on (its hashes are recorded in every run), and
the country names have nothing to do with checking.

Continents follow the usual seven-continent convention; a country that spans two is listed
once (see the comment at the top of the file).
"""

from __future__ import annotations

import csv
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from importlib import resources
from typing import Final, Protocol

__all__ = [
    "CONTINENTS",
    "COUNTRY_FILE",
    "ContinentGroup",
    "ContinentRow",
    "Country",
    "CountryRow",
    "continent_groups",
    "continent_rows",
    "load_countries",
    "parse_countries",
]

#: The file of the table, beside this module.
COUNTRY_FILE: Final = "countries.csv"
#: The seven continents, in alphabetical order.
CONTINENTS: Final = ("Africa", "Antarctica", "Asia", "Europe", "North America", "Oceania", "South America")
_CODE_RE: Final = re.compile(r"[A-Z]{2}")


@dataclass(frozen=True, slots=True)
class Country:
    code: str
    name: str
    continent: str


def parse_countries(text: str) -> dict[str, Country]:
    """The table in ``text`` (the CSV with ``#`` comment lines): code -> country. A row with a
    malformed code, an unknown continent or a repeated code raises :class:`ValueError`."""
    lines = [line for line in text.splitlines() if line and not line.startswith("#")]
    out: dict[str, Country] = {}
    for row in csv.DictReader(lines):
        code, name, continent = row.get("code") or "", row.get("name") or "", row.get("continent") or ""
        if not _CODE_RE.fullmatch(code) or not name or continent not in CONTINENTS or code in out:
            raise ValueError(f"{COUNTRY_FILE}: bad row {row!r}")
        out[code] = Country(code=code, name=name, continent=continent)
    return out


@cache
def _packaged() -> Mapping[str, Country]:
    text = resources.files(__package__ or "citeproof.pipeline").joinpath(COUNTRY_FILE).read_text("utf-8")
    return parse_countries(text)


def load_countries() -> dict[str, Country]:
    """The committed country table: code -> name and continent (a fresh copy)."""
    return dict(_packaged())


class _Counted(Protocol):
    @property
    def code(self) -> str: ...

    @property
    def count(self) -> int: ...


@dataclass(frozen=True, slots=True)
class ContinentRow:
    """One continent of the static Usage page: its countries by name, most first."""

    continent: str
    countries: tuple[tuple[str, int], ...]  # (name, visitors), most first

    @property
    def total(self) -> int:
        return sum(n for _, n in self.countries)


def continent_rows(counts: Sequence[_Counted], known: Mapping[str, Country]) -> tuple[ContinentRow, ...]:
    """Countries grouped by continent: continents by visitors (most first, then by name),
    countries likewise. Unknown codes and counts of zero are left out."""
    groups: dict[str, list[tuple[str, int]]] = {}
    for item in counts:
        country = known.get(item.code)
        if country is None or item.count <= 0:
            continue
        groups.setdefault(country.continent, []).append((country.name, item.count))
    rows = [
        ContinentRow(continent=c, countries=tuple(sorted(v, key=lambda x: (-x[1], x[0]))))
        for c, v in groups.items()
    ]
    return tuple(sorted(rows, key=lambda r: (-r.total, r.continent)))


@dataclass(frozen=True, slots=True)
class CountryRow:
    code: str
    name: str
    count: int


@dataclass(frozen=True, slots=True)
class ContinentGroup:
    """One continent of the server's usage summary, with the codes of its countries."""

    continent: str
    total: int
    countries: tuple[CountryRow, ...]


def continent_groups(counts: Mapping[str, int], known: Mapping[str, Country]) -> tuple[ContinentGroup, ...]:
    """``{code: count}`` grouped by continent, as :func:`continent_rows` sorts them: continents
    by total (most first, then by name), countries by count (most first, then by name). Codes
    not in the table (``ZZ``, unknown) and counts of zero are left out."""
    groups: dict[str, list[CountryRow]] = {}
    for code in sorted(counts):
        count = counts[code]
        country = known.get(code)
        if country is None or count <= 0:
            continue
        groups.setdefault(country.continent, []).append(CountryRow(code, country.name, count))
    out = [
        ContinentGroup(
            continent=name,
            total=sum(r.count for r in rows),
            countries=tuple(sorted(rows, key=lambda r: (-r.count, r.name))),
        )
        for name, rows in groups.items()
    ]
    return tuple(sorted(out, key=lambda g: (-g.total, g.continent)))
