"""Gold-side comparison predicates written from the verification protocol's text.

These functions implement, independently of CiteProof's code, the normalizations and the
correctable-differences predicate of VERIFICATION_PROTOCOL.md sections 3 and 8 that decide a
gold class: the title key (8.1, without LaTeX decoding, since pool values are plain text),
family keys and compatibility (8.2), venue equivalence rules (a), (c) and (d) of 8.3 with the
record's own short titles for rule (b), page parsing (8.8) and the year-set distance (8.6).

When a difference cannot be decided with these rules alone (a venue abbreviation that only a
packaged abbreviation list could confirm, an entry-type conflict between two registries), the
caller keeps the gold value instead of labelling a guess: :func:`classify_real` reports such
fields as ``undecided``.
"""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass
from typing import Final, Literal

from anyascii import anyascii

from citeproof_bench.pools import PoolAuthor, PoolFields

__all__ = [
    "FieldDiffGold",
    "RealClassification",
    "classify_real",
    "families_equal",
    "family_keys",
    "pages_pair",
    "title_correctable",
    "title_vkey",
    "venue_equivalent",
    "venue_key",
    "year_distance",
]

_TAG: Final = re.compile(r"<[^>]+>")
_HYPHENS: Final = re.compile(r"[‐-―\-/]")  # noqa: RUF001 - Unicode dashes and quotes are matched on purpose
_PUNCT: Final = re.compile(r"[^\w\s]")
_SPACE: Final = re.compile(r"\s+")
_INVISIBLE: Final = re.compile("[­​-‍⁠﻿]")
_STAMP: Final = re.compile(
    r"^(retracted(\s+article)?|withdrawn|notice\s+of\s+retraction)\s*[:.\-–—]?\s*",  # noqa: RUF001
    re.I,
)
_PARTICLES: Final = frozenset(
    {"van", "von", "de", "der", "den", "da", "di", "del", "della", "le", "la", "du", "dos", "ten", "ter"}
)
_GERMAN: Final = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue"})
_BOILERPLATE: Final = frozenset(
    [
        "proceedings",
        "proc",
        "of",
        "the",
        "in",
        "on",
        "annual",
        "conference",
        "conf",
        "international",
        "intl",
        "int",
    ]
)
_ORDINAL_WORDS: Final = frozenset(
    [
        "first",
        "second",
        "third",
        "fourth",
        "fifth",
        "sixth",
        "seventh",
        "eighth",
        "ninth",
        "tenth",
        "eleventh",
        "twelfth",
        "thirteenth",
        "fourteenth",
        "fifteenth",
        "sixteenth",
        "seventeenth",
        "eighteenth",
        "nineteenth",
        "twentieth",
        "thirtieth",
        "fortieth",
        "fiftieth",
    ]
)
_ORDINAL: Final = re.compile(r"^\d+(st|nd|rd|th)$")
_YEAR: Final = re.compile(r"^(19|20)\d\d$")


def title_vkey(text: str) -> str:
    """The title comparison key of protocol section 8.1 (steps 1-6 for plain text)."""
    t = _TAG.sub("", html.unescape(text))
    t = _STAMP.sub("", t.strip())
    t = _INVISIBLE.sub("", t)
    t = "".join(c for c in unicodedata.normalize("NFKD", t) if unicodedata.category(c) != "Mn").casefold()
    t = _HYPHENS.sub(" ", t)
    t = _PUNCT.sub(" ", t)
    return _SPACE.sub(" ", t).strip()


def title_correctable(entry_title: str, record_title: str) -> bool | None:
    """None: no difference; True: correctable (main title of a record with a subtitle); False: identity."""
    ek, rk = title_vkey(entry_title), title_vkey(record_title)
    if ek == rk:
        return None
    if ":" in record_title:
        main, _, sub = record_title.partition(":")
        main_key = title_vkey(main)
        if ek == main_key and len(title_vkey(sub).split()) >= 1 and len(main_key.split()) >= 4:
            return True
    return False


def _fold_family(text: str) -> str:
    folded = anyascii(unicodedata.normalize("NFKC", text)).casefold()
    return re.sub(r"\W", "", folded)


def family_keys(family: str) -> set[str]:
    """Primary and alternate family keys (protocol section 8.2, steps 3 and 5a-5b)."""
    keys = {_fold_family(family), _fold_family(family.translate(_GERMAN))}
    tokens = family.split()
    stripped = [t for t in tokens if t.lower() not in _PARTICLES]
    if stripped and len(stripped) < len(tokens):
        keys.add(_fold_family(" ".join(stripped)))
    keys.discard("")
    return keys


def _compatible(a: PoolAuthor, b: PoolAuthor) -> bool:
    return bool(family_keys(a.family) & family_keys(b.family))


def families_equal(entry: tuple[PoolAuthor, ...], record: tuple[PoolAuthor, ...], truncated: bool) -> bool:
    """Same family names in the same order (a truncated entry list is compared as a prefix)."""
    if truncated:
        if len(entry) > len(record):
            return False
        record = record[: len(entry)]
    if len(entry) != len(record):
        return False
    return all(_compatible(a, b) for a, b in zip(entry, record, strict=True))


def venue_key(text: str) -> str:
    return title_vkey(text)


def _core(text: str) -> set[str]:
    tokens = venue_key(text).split()
    if tokens and tokens[0] == "the":
        tokens = tokens[1:]
    return {
        t
        for t in tokens
        if t not in _BOILERPLATE and t not in _ORDINAL_WORDS and not _ORDINAL.match(t) and not _YEAR.match(t)
    }


def venue_equivalent(a: str, b: str, shorts: tuple[str, ...] = ()) -> bool:
    """Venue equivalence rules (a), (b) with the record's short titles, (c) and (d)."""
    ka, kb = venue_key(a), venue_key(b)
    if ka == kb:
        return True
    short_keys = {venue_key(s) for s in shorts if s}
    if (ka in short_keys and kb not in short_keys) or (kb in short_keys and ka not in short_keys):
        return True
    ca, cb = _core(a), _core(b)
    small, large = (ca, cb) if len(ca) <= len(cb) else (cb, ca)
    if small and small <= large and (len(small) >= 2 or ca == cb):
        return True
    for x, y in ((a, b), (b, a)):
        m = re.search(r"\(([A-Za-z][A-Za-z0-9&\-]{1,15})\)", x)
        if m and venue_key(y) == venue_key(m.group(1)) and len(venue_key(y).split()) == 1:
            return True
    return False


def pages_pair(pages: str | None) -> tuple[str, str | None] | None:
    """(first, last) of a page value with abbreviated last pages expanded (section 8.8)."""
    if not pages:
        return None
    p = re.sub(r"^(pp?\.)\s*", "", pages.strip(), flags=re.I)
    parts = [x.strip() for x in re.split(r"\s*(?:--|[-–—−‐]|\bto\b)\s*", p) if x.strip()]  # noqa: RUF001 - Unicode dashes and quotes are matched on purpose
    if not parts:
        return None
    first = parts[0]
    last = parts[1] if len(parts) > 1 else None
    if last and first.isdigit() and last.isdigit() and len(last) < len(first) and int(last) < int(first):
        last = first[: len(first) - len(last)] + last
    return first, last


def year_distance(entry_year: int, record: PoolFields) -> int | None:
    years = set(record.years) | ({record.year} if record.year is not None else set())
    if not years:
        return None
    return min(abs(entry_year - y) for y in years)


@dataclass(frozen=True)
class FieldDiffGold:
    field: str
    gold_value: str | None
    correctable: bool
    expected: Literal["required", "optional", "none"]


@dataclass(frozen=True)
class RealClassification:
    """Differences between a citing record and the registry record."""

    diffs: tuple[FieldDiffGold, ...]
    undecided: tuple[str, ...]

    @property
    def identity_relevant(self) -> bool:
        return any(not d.correctable for d in self.diffs)


def classify_real(citing: PoolFields, record: PoolFields, *, year_tolerance: int = 1) -> RealClassification:
    """Field differences of ``citing`` against ``record`` (protocol section 3).

    Only fields the record has are compared. The entry type is not compared (registries and
    citing articles classify works differently); container differences that the venue rules
    cannot decide are ``undecided``.
    """
    diffs: list[FieldDiffGold] = []
    undecided: list[str] = []
    if record.title:
        if not citing.title:
            undecided.append("title")
        else:
            c = title_correctable(citing.title, record.title)
            if c is not None:
                diffs.append(FieldDiffGold("title", record.title, c, "required"))
    if record.authors:
        if not citing.authors:
            diffs.append(FieldDiffGold("author", _names(record), True, "required"))
        elif not families_equal(citing.authors, record.authors, citing.authors_truncated):
            diffs.append(FieldDiffGold("author", _names(record), False, "required"))
    if record.year is not None:
        if citing.year is None:
            diffs.append(FieldDiffGold("year", str(record.year), True, "required"))
        else:
            d = year_distance(citing.year, record)
            if d:
                diffs.append(FieldDiffGold("year", str(record.year), d <= year_tolerance, "required"))
    if record.container:
        if not citing.container:
            diffs.append(FieldDiffGold("container", record.container, True, "required"))
        elif not venue_equivalent(
            citing.container, record.container, tuple(s for s in (record.container_short,) if s)
        ):
            undecided.append("container")
    for name in ("volume", "issue"):
        rv, cv = getattr(record, name), getattr(citing, name)
        if rv and (not cv or cv.strip().lower() != rv.strip().lower()):
            diffs.append(FieldDiffGold(name, rv, True, "required"))
    if record.pages:
        rp, cp = pages_pair(record.pages), pages_pair(citing.pages)
        if rp != cp:
            diffs.append(FieldDiffGold("pages", record.pages, True, "required"))
    if record.doi:
        if not citing.doi:
            diffs.append(FieldDiffGold("doi", record.doi, True, "required"))
        elif citing.doi.lower() != record.doi.lower():
            undecided.append("doi")
    return RealClassification(tuple(diffs), tuple(undecided))


def _names(record: PoolFields) -> str:
    return " and ".join(f"{a.family}, {a.given}".rstrip(", ") for a in record.authors)
