"""Crossref and DataCite registry records as gold fields (EVALUATION.md section 2.4, step 4).

Crossref metadata are bibliographic facts; abstracts and reference lists are never copied
into a pool (only the fields below). DataCite metadata are CC0.
"""

from __future__ import annotations

import html
import json
import re
from typing import Any, Final
from urllib.parse import quote

from citeproof_bench.generators.sources.fetch import Fetcher
from citeproof_bench.generators.text import clean_markup, normalize_space
from citeproof_bench.pools import PoolAuthor, PoolFields

__all__ = [
    "CROSSREF_KINDS",
    "DATACITE_KINDS",
    "crossref_record",
    "datacite_fields",
    "fetch_crossref",
    "fetch_datacite",
    "registration_agencies",
]

#: Crossref ``type`` -> (work kind, BibTeX entry type).
CROSSREF_KINDS: Final[dict[str, tuple[str, str]]] = {
    "journal-article": ("journal_article", "article"),
    "proceedings-article": ("proceedings_article", "inproceedings"),
    "posted-content": ("preprint", "misc"),
    "book": ("book", "book"),
    "monograph": ("book", "book"),
    "edited-book": ("edited_book", "book"),
    "reference-book": ("book", "book"),
    "book-chapter": ("book_chapter", "incollection"),
    "book-section": ("book_chapter", "incollection"),
    "book-part": ("book_chapter", "incollection"),
    "reference-entry": ("book_chapter", "incollection"),
    "dissertation": ("thesis", "phdthesis"),
    "report": ("report", "techreport"),
    "standard": ("standard", "misc"),
    "dataset": ("dataset", "misc"),
}

#: DataCite ``resourceTypeGeneral`` -> (work kind, BibTeX entry type).
DATACITE_KINDS: Final[dict[str, tuple[str, str]]] = {
    "Dissertation": ("thesis", "phdthesis"),
    "Software": ("software", "misc"),
    "Dataset": ("dataset", "misc"),
    "Report": ("report", "techreport"),
    "Book": ("book", "book"),
    "Preprint": ("preprint", "misc"),
    "Standard": ("standard", "misc"),
}


def _text(value: Any) -> str | None:
    if isinstance(value, list):
        value = value[0] if value else None
    if not isinstance(value, str):
        return None
    out = clean_markup(html.unescape(value))
    return out or None


def _year(message: dict[str, Any]) -> int | None:
    for key in ("issued", "published-print", "published-online", "published"):
        parts = message.get(key, {}).get("date-parts") or []
        if parts and parts[0] and isinstance(parts[0][0], int):
            return int(parts[0][0])
    return None


def _years(message: dict[str, Any]) -> tuple[int, ...]:
    out: set[int] = set()
    for key in ("issued", "published-print", "published-online", "published", "posted"):
        parts = message.get(key, {}).get("date-parts") or []
        if parts and parts[0] and isinstance(parts[0][0], int):
            out.add(int(parts[0][0]))
    return tuple(sorted(out))


def _person(raw: dict[str, Any]) -> PoolAuthor | None:
    family = _text(raw.get("family"))
    given = _text(raw.get("given")) or ""
    if family:
        return PoolAuthor(family=family, given=given)
    name = _text(raw.get("name"))
    if name:
        return PoolAuthor(family=name, literal=True)
    return None


def crossref_record(message: dict[str, Any]) -> tuple[PoolFields, str] | None:
    """Gold fields and work kind of a Crossref ``message``; None for unsupported types."""
    kind = CROSSREF_KINDS.get(str(message.get("type", "")))
    doi = message.get("DOI")
    title = _text(message.get("title"))
    if kind is None or not isinstance(doi, str) or not title:
        return None
    subtitle = _text(message.get("subtitle"))
    if subtitle and subtitle.lower() not in title.lower():
        title = f"{title}: {subtitle}"
    authors = tuple(a for a in (_person(r) for r in message.get("author", []) or []) if a is not None)
    editors = tuple(a for a in (_person(r) for r in message.get("editor", []) or []) if a is not None)
    work_kind, entry_type = kind
    isbns = message.get("ISBN") or []
    issns = message.get("ISSN") or []
    container = _text(message.get("container-title"))
    if work_kind in ("book", "edited_book", "thesis", "report", "standard"):
        container = None
    fields = PoolFields(
        entry_type=entry_type,
        title=title,
        authors=authors,
        editors=editors,
        year=_year(message),
        years=_years(message),
        container=container,
        container_short=_text(message.get("short-container-title")),
        volume=_text(message.get("volume")),
        issue=_text(message.get("issue")),
        pages=_text(message.get("page")) or _text(message.get("article-number")),
        publisher=_text(message.get("publisher")),
        isbn=isbns[0] if isbns and isinstance(isbns[0], str) else None,
        issn=issns[0] if issns and isinstance(issns[0], str) else None,
        doi=doi.lower(),
        language=_text(message.get("language")),
    )
    return fields, work_kind


def fetch_crossref(fetcher: Fetcher, doi: str) -> dict[str, Any] | None:
    """The Crossref ``message`` of a DOI, or None (not found or unavailable)."""
    result = fetcher.get(f"https://api.crossref.org/works/{quote(doi, safe='/')}")
    if not result.ok:
        return None
    try:
        data = json.loads(result.body)
    except ValueError:
        return None
    message = data.get("message") if isinstance(data, dict) else None
    return message if isinstance(message, dict) else None


def datacite_fields(attributes: dict[str, Any]) -> tuple[PoolFields, str] | None:
    """Gold fields and work kind of DataCite ``data.attributes``; None for unsupported types."""
    general = (attributes.get("types") or {}).get("resourceTypeGeneral")
    kind = DATACITE_KINDS.get(str(general))
    doi = attributes.get("doi")
    titles = attributes.get("titles") or []
    title = None
    for t in titles:
        if isinstance(t, dict) and not t.get("titleType") and isinstance(t.get("title"), str):
            title = normalize_space(t["title"])
            break
    if kind is None or not isinstance(doi, str) or not title:
        return None
    authors: list[PoolAuthor] = []
    for c in attributes.get("creators") or []:
        if not isinstance(c, dict):
            continue
        family = c.get("familyName")
        given = c.get("givenName") or ""
        name = c.get("name")
        if isinstance(family, str) and family.strip():
            authors.append(PoolAuthor(family=normalize_space(family), given=normalize_space(str(given))))
        elif isinstance(name, str) and name.strip():
            literal = c.get("nameType") == "Organizational" or "," not in name
            if literal:
                authors.append(PoolAuthor(family=normalize_space(name), literal=True))
            else:
                fam, _, giv = name.partition(",")
                if normalize_space(fam):
                    authors.append(PoolAuthor(family=normalize_space(fam), given=normalize_space(giv)))
    work_kind, entry_type = kind
    year = attributes.get("publicationYear")
    publisher = attributes.get("publisher")
    if isinstance(publisher, dict):
        publisher = publisher.get("name")
    version = attributes.get("version")
    years: set[int] = set()
    for d in attributes.get("dates") or []:
        m = re.match(r"(\d{4})", str(d.get("date", ""))) if isinstance(d, dict) else None
        if m:
            years.add(int(m.group(1)))
    if isinstance(year, int | str) and str(year).isdigit():
        years.add(int(year))
    fields = PoolFields(
        entry_type=entry_type,
        title=title,
        authors=tuple(authors),
        year=int(year) if isinstance(year, int | str) and str(year).isdigit() else None,
        years=tuple(sorted(years)),
        publisher=normalize_space(publisher) if isinstance(publisher, str) else None,
        school=normalize_space(publisher) if work_kind == "thesis" and isinstance(publisher, str) else None,
        version=str(version) if isinstance(version, str | int) and work_kind == "software" else None,
        doi=doi.lower(),
        language=attributes.get("language") if isinstance(attributes.get("language"), str) else None,
    )
    return fields, work_kind


def fetch_datacite(fetcher: Fetcher, doi: str) -> dict[str, Any] | None:
    result = fetcher.get(f"https://api.datacite.org/dois/{quote(doi, safe='/')}")
    if not result.ok:
        return None
    try:
        data = json.loads(result.body)
    except ValueError:
        return None
    attributes = (data.get("data") or {}).get("attributes") if isinstance(data, dict) else None
    return attributes if isinstance(attributes, dict) else None


def registration_agencies(fetcher: Fetcher, dois: list[str]) -> dict[str, str]:
    """doi.org/ra answers for up to 20 DOIs per request: DOI -> agency or ``DOI does not exist``."""
    out: dict[str, str] = {}
    for start in range(0, len(dois), 20):
        chunk = dois[start : start + 20]
        result = fetcher.get("https://doi.org/ra/" + ",".join(quote(d, safe="/") for d in chunk))
        if not result.ok:
            continue
        try:
            rows = json.loads(result.body)
        except ValueError:
            continue
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and isinstance(row.get("DOI"), str):
                answer = row.get("RA") or row.get("status") or "unknown"
                out[row["DOI"].lower()] = str(answer)
    return out
