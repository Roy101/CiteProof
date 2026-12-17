"""The one entry formatter shared by every class (EVALUATION.md section 3, "No label leakage").

Keys, entry order, field order, whitespace and comments are produced here for genuine,
corrupted, fabricated, wrong-DOI and hybrid items alike, so no class is recognisable from the
form of its entry. Citation keys follow ``<firstauthorfamily><year><4 base32 characters>``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from typing import Final

from citeproof.formats.bibtex.writer import format_entry
from citeproof_bench.generators.text import ascii_key
from citeproof_bench.gold import GoldAuthor, GoldFields, GoldWork
from citeproof_bench.pools import PoolAuthor, PoolFields, PoolWork
from citeproof_bench.seeds import base32_tag

__all__ = [
    "FIELD_ORDER",
    "Entry",
    "entry_from_fields",
    "format_bib",
    "gold_fields",
    "gold_work",
    "latex_text",
    "make_key",
    "names_value",
]

#: Output order of BibTeX fields (the same for every class).
FIELD_ORDER: Final[tuple[str, ...]] = (
    "author",
    "editor",
    "title",
    "journal",
    "booktitle",
    "school",
    "institution",
    "publisher",
    "address",
    "edition",
    "series",
    "volume",
    "number",
    "pages",
    "year",
    "isbn",
    "doi",
    "eprint",
    "archiveprefix",
    "version",
    "howpublished",
    "url",
    "note",
)
_ORDER_INDEX: Final = {name: i for i, name in enumerate(FIELD_ORDER)}
_SPECIAL: Final = re.compile(r"([&%$#_])")
_ACRONYM: Final = re.compile(r"(?<![{\w])([A-Za-z]*[A-Z][A-Za-z]*[A-Z][A-Za-z0-9]*)(?![\w}])")
#: Large author lists are written truncated (``and others``) after this many names, as people do.
MAX_LISTED_AUTHORS: Final = 15


@dataclass(frozen=True)
class Author:
    """A name as written in an entry."""

    family: str
    given: str = ""
    suffix: str = ""
    literal: bool = False


@dataclass(frozen=True)
class Entry:
    """One BibTeX entry before formatting: type, plain-text field values and the author list."""

    entry_type: str
    authors: tuple[Author, ...] = ()
    authors_truncated: bool = False
    editors: tuple[Author, ...] = ()
    values: dict[str, str] = field(default_factory=dict)
    protect_title: bool = True
    raw: dict[str, str] = field(default_factory=dict)

    def with_values(self, **updates: str | None) -> Entry:
        values = dict(self.values)
        for k, v in updates.items():
            if v is None:
                values.pop(k, None)
            else:
                values[k] = v
        return replace(self, values=values)


def latex_text(text: str) -> str:
    """Escape the characters that are special in BibTeX values (``& % $ # _``).

    Braces and backslashes in registry text (rare; stray markup) are dropped, ``~`` and ``^``
    are written as text commands, so every value is balanced and typesets.
    """
    text = text.replace("\\", "").replace("{", "").replace("}", "")
    text = _SPECIAL.sub(r"\\\1", text)
    return text.replace("~", r"\textasciitilde{}").replace("^", r"\textasciicircum{}")


def _protect(title: str) -> str:
    """Brace-protect words with two or more capitals (``{DNA}``, ``{GraphQL}``)."""
    return _ACRONYM.sub(r"{\1}", title)


def _name(a: Author) -> str:
    if a.literal:
        return "{" + latex_text(a.family) + "}"
    family = latex_text(a.family)
    if " " in a.family and not a.family.split()[0].islower():
        family = "{" + family + "}"
    if a.suffix:
        return (
            f"{family}, {latex_text(a.suffix)}, {latex_text(a.given)}" if a.given else f"{family}, {a.suffix}"
        )
    return f"{family}, {latex_text(a.given)}" if a.given else family


def names_value(authors: Sequence[Author], truncated: bool) -> str:
    names = [_name(a) for a in authors]
    if truncated:
        names.append("others")
    return " and ".join(names)


def author_from_pool(a: PoolAuthor) -> Author:
    return Author(family=a.family, given=a.given, suffix=a.suffix, literal=a.literal)


_CONTAINER_FIELD: Final = {"article": "journal", "inproceedings": "booktitle", "incollection": "booktitle"}


def entry_from_fields(f: PoolFields) -> Entry:
    """The clean entry for a record's fields (the same mapping for every class)."""
    authors = tuple(author_from_pool(a) for a in f.authors)
    truncated = f.authors_truncated
    if len(authors) > MAX_LISTED_AUTHORS:
        authors, truncated = authors[:10], True
    values: dict[str, str] = {}
    if f.title:
        values["title"] = f.title
    cf = _CONTAINER_FIELD.get(f.entry_type)
    if cf and f.container:
        values[cf] = f.container
    if f.entry_type in ("phdthesis", "mastersthesis") and (f.school or f.publisher):
        values["school"] = f.school or f.publisher or ""
    elif f.entry_type == "techreport" and (f.institution or f.publisher):
        values["institution"] = f.institution or f.publisher or ""
    elif f.publisher and f.entry_type in ("book", "incollection", "misc", "inproceedings"):
        values["publisher"] = f.publisher
    for name, value in (
        ("address", f.address),
        ("edition", f.edition),
        ("series", f.series),
        ("volume", f.volume),
        ("number", f.issue if f.entry_type != "techreport" else (f.number or f.issue)),
        ("pages", f.pages),
        ("year", str(f.year) if f.year is not None else None),
        ("isbn", f.isbn if f.entry_type in ("book", "incollection") else None),
        ("doi", f.doi),
        ("version", f.version),
    ):
        if value:
            values[name] = value
    if f.arxiv and f.entry_type == "misc":
        values["eprint"] = f.arxiv
        values["archiveprefix"] = "arXiv"
    return Entry(
        entry_type=f.entry_type,
        authors=authors,
        authors_truncated=truncated,
        editors=tuple(author_from_pool(a) for a in f.editors)
        if f.entry_type in ("book", "incollection")
        else (),
        values=values,
    )


def make_key(entry: Entry, *tag_parts: object, taken: Iterable[str] = ()) -> str:
    """``<firstauthorfamily><year><4 base32 chars>``; a further draw resolves a collision."""
    family = ascii_key(entry.authors[0].family) if entry.authors else "anon"
    family = family[:20] or "anon"
    year = re.sub(r"\D", "", entry.values.get("year", ""))[:4] or "nd"
    used = set(taken)
    n = 0
    while True:
        key = f"{family}{year}{base32_tag(*tag_parts, n)}"
        if key not in used:
            return key
        n += 1


def format_bib(entries: Sequence[tuple[str, Entry]]) -> str:
    """The ``.bib`` text of ``(key, entry)`` pairs in the given order."""
    out: list[str] = []
    for key, e in entries:
        pairs: list[tuple[str, str]] = []
        names: dict[str, str] = {}
        if e.authors:
            names["author"] = names_value(e.authors, e.authors_truncated)
        if e.editors:
            names["editor"] = names_value(e.editors, False)
        for name in sorted(
            set(names) | set(e.values) | set(e.raw), key=lambda n: (_ORDER_INDEX.get(n, 999), n)
        ):
            if name in e.raw:
                pairs.append((name, e.raw[name]))
            elif name in names:
                pairs.append((name, "{" + names[name] + "}"))
            else:
                text = e.values[name]
                if name in ("doi", "url", "eprint"):
                    value = text
                else:
                    value = latex_text(text)
                    if name == "title" and e.protect_title:
                        value = _protect(value)
                pairs.append((name, "{" + value + "}"))
        out.append(format_entry(e.entry_type, key, pairs))
    return "\n".join(out)


def gold_author(a: PoolAuthor) -> GoldAuthor:
    return GoldAuthor(family=a.family, initials=a.initials, literal=a.literal)


def gold_fields(f: PoolFields) -> GoldFields:
    return GoldFields(
        title=f.title,
        authors=tuple(gold_author(a) for a in f.authors),
        authors_truncated=f.authors_truncated,
        year=f.year,
        container=f.container,
        volume=f.volume,
        issue=f.issue,
        pages=f.pages,
        doi=f.doi,
        entry_type=f.entry_type,
    )


def gold_work(w: PoolWork) -> GoldWork | None:
    ids = {
        k: v for k, v in w.identifiers.items() if k in ("doi", "arxiv", "pmid", "dblp", "isbn", "openalex")
    }
    if not ids:
        return None
    return GoldWork(**ids)
