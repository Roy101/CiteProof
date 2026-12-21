"""Crossref REST: /works/{doi}, /works?query.bibliographic (built from title+surnames+year only),
updated-by/update-to, relations; polite pool only when the user configured an email.

Requests (docs/research/02 sections 1-3; VERIFICATION_PROTOCOL.md section 9):

* **Lookup** ``GET https://api.crossref.org/works/{doi}`` for a canonical DOI (percent-encoded
  path segment; ``select`` is not allowed on this route and returns 400).
* **Search** ``GET https://api.crossref.org/works?query.bibliographic=<title> <surnames>
  <year>&rows=<n>&select=<SELECT>``. The bibliographic string is built from the
  :class:`~citeproof.model.provider.OutboundQuery` title, author surnames and year only;
  no filters (the year may be wrong). ``rows`` is ``ProviderContext.search_rows`` or 10.
* **Credentials** are slots, never values: ``mailto`` (query) only when the user configured
  a contact email, ``crossref-api-key: Bearer <key>`` (header) only with a configured Plus
  key. The polite-pool pacing in :meth:`CrossrefProvider.capabilities` applies only then;
  otherwise the public-pool pacing (5/s single, 1/s list, concurrency 1).

Outcomes (tri-state, ``providers/base.py``):

* 200 ``work`` / ``work-list`` JSON with the expected shape: FOUND (records). A search with
  no items is NOT_FOUND under ``crossref.search_no_items@1`` (an answered search without a
  candidate; never a non-existence signal by itself, VERIFICATION_PROTOCOL.md section 9.6).
* 404 ``text/plain`` ``Resource not found.`` on a lookup: NOT_FOUND under
  ``crossref.404_text_plain@1``. Any other 404 (HTML, JSON): UNAVAILABLE(unexpected_response).
* 429, 5xx, 401, 403, 3xx, 202: :func:`~citeproof.providers.base.default_http_outcome`.
* An HTML page on a 2xx (an interception or challenge page): UNAVAILABLE(anti_bot).
* Anything else (400 validation failures, unparseable JSON, an unexpected schema):
  UNAVAILABLE(unexpected_response).

Mapping (``normalize.provider_kind@1``, VERIFICATION_PROTOCOL.md section 8.7): titles and
names are kept as reported (only :func:`~citeproof.core.normalize.text.clean`), markup is
decoded downstream by ``title_key``. The year set holds ``issued``, ``published-print``,
``published-online``, ``published`` and ``posted`` years (section 8.6; ``[[null]]`` is
ignored). ``relation`` entries become :class:`~citeproof.model.provider.Relation`s (DOI,
arXiv, PMID, PMCID, ISBN, ISSN targets); ``updated-by`` entries become
:class:`~citeproof.model.provider.UpdateNotice`s; ``update-to`` entries (the record IS a
notice, or a publisher's self-reference, docs/research/02 section 5.2) become relations of type
``update-to:<type>`` targeting the updated DOI. Collections are sorted by their total keys.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, ClassVar, Final
from urllib.parse import quote

from citeproof.core.normalize.identifiers import (
    clean_doi,
    normalize_arxiv,
    normalize_isbn,
    normalize_issn,
    normalize_pmcid,
    normalize_pmid,
)
from citeproof.core.normalize.names import person_from_parts
from citeproof.core.normalize.text import clean
from citeproof.core.normalize.titles import TitleSource, notice_kind, title_key
from citeproof.model.enums import (
    EvidenceKind,
    IdentifierType,
    Outcome,
    ProviderRole,
    QueryField,
    RetrievalMode,
    UnavailableReason,
    UpdateType,
    WorkKind,
)
from citeproof.model.evidence import Evidence, EvidenceRef
from citeproof.model.identifiers import Identifier, IdentifierSet
from citeproof.model.person import Person
from citeproof.model.provider import (
    LookupResult,
    OutboundQuery,
    ProviderRecord,
    Relation,
    UpdateNotice,
    relation_sort_key,
    update_sort_key,
)
from citeproof.model.record import DateParts
from citeproof.providers.base import (
    Provider,
    ProviderCall,
    ProviderCapabilities,
    RateHeaderRule,
    RateLimitPolicy,
    default_http_outcome,
)
from citeproof.providers.transport import Credential, HttpRequest, HttpResponse, exchange_for_response

__all__ = [
    "API_BASE",
    "FRAGMENT_FLAG",
    "LOOKUP_NOT_FOUND_RULE",
    "SEARCH_NOT_FOUND_RULE",
    "SELECT_FIELDS",
    "SERIES_CONTAINER_FLAG",
    "CrossrefProvider",
    "bibliographic_query",
    "crossref_work_kind",
    "encode_doi_path",
    "update_type",
]

API_BASE: Final = "https://api.crossref.org/works"
LOOKUP_NOT_FOUND_RULE: Final = "crossref.404_text_plain@1"
SEARCH_NOT_FOUND_RULE: Final = "crossref.search_no_items@1"
NOT_FOUND_BODY: Final = b"Resource not found."
FRAGMENT_FLAG: Final = "fragment_or_container"
#: A chapter whose ``container-title`` lists a book series and the volume title ("Lecture Notes
#: in Computer Science", "Medical Image Computing ... MICCAI 2015"). Crossref lists the series
#: first and the volume last; the volume title is kept as the container.
SERIES_CONTAINER_FLAG: Final = "crossref.series_container"
#: Crossref types that are a part of a book or proceedings volume.
_PART_TYPES: Final = frozenset(
    {"book-chapter", "book-section", "book-part", "proceedings-article", "reference-entry"}
)
DEFAULT_SEARCH_ROWS: Final = 10

#: The fixed ``select`` list of a search (every field the mapping reads; ``subtype`` is not
#: selectable on list routes, docs/research/02 section 3.4).
SELECT_FIELDS: Final[tuple[str, ...]] = (
    "DOI",
    "ISBN",
    "ISSN",
    "article-number",
    "author",
    "container-title",
    "issue",
    "issued",
    "page",
    "posted",
    "published",
    "published-online",
    "published-print",
    "publisher",
    "relation",
    "short-container-title",
    "subtitle",
    "title",
    "type",
    "update-to",
    "updated-by",
    "volume",
)

#: Path-segment characters left unencoded in a DOI (``;`` is a Jetty path-parameter
#: delimiter and ``,`` is kept encoded for symmetry with doi.org/ra).
_SAFE: Final = "/()-._~:@!$&'*+="

_ORCID_RE: Final = re.compile(r"[0-9]{4}-[0-9]{4}-[0-9]{4}-[0-9]{3}[0-9X]")

#: Year-set fields (VERIFICATION_PROTOCOL.md section 8.6), in reading order.
_DATE_FIELDS: Final[tuple[str, ...]] = (
    "issued",
    "published",
    "published-online",
    "published-print",
    "posted",
)

_KIND: Final[Mapping[str, WorkKind]] = {
    "journal-article": WorkKind.JOURNAL_ARTICLE,
    "proceedings-article": WorkKind.PROCEEDINGS_ARTICLE,
    "book-chapter": WorkKind.BOOK_CHAPTER,
    "book-section": WorkKind.BOOK_CHAPTER,
    "book-part": WorkKind.BOOK_CHAPTER,
    "reference-entry": WorkKind.BOOK_CHAPTER,
    "book": WorkKind.BOOK,
    "monograph": WorkKind.BOOK,
    "reference-book": WorkKind.BOOK,
    "edited-book": WorkKind.EDITED_BOOK,
    "proceedings": WorkKind.EDITED_BOOK,
    "dissertation": WorkKind.THESIS,
    "report": WorkKind.REPORT,
    "standard": WorkKind.STANDARD,
    "dataset": WorkKind.DATASET,
    "database": WorkKind.DATASET,
}
_FRAGMENT_TYPES: Final[frozenset[str]] = frozenset(
    {
        "component",
        "peer-review",
        "grant",
        "journal",
        "journal-issue",
        "journal-volume",
        "proceedings-series",
        "book-series",
        "book-set",
        "report-series",
    }
)

_UPDATE_TYPES: Final[Mapping[str, UpdateType]] = {
    "retraction": UpdateType.RETRACTION,
    "partial_retraction": UpdateType.PARTIAL_RETRACTION,
    "partial-retraction": UpdateType.PARTIAL_RETRACTION,
    "withdrawal": UpdateType.WITHDRAWAL,
    "removal": UpdateType.REMOVAL,
    "expression_of_concern": UpdateType.EXPRESSION_OF_CONCERN,
    "expression-of-concern": UpdateType.EXPRESSION_OF_CONCERN,
    "correction": UpdateType.CORRECTION,
    "corrigendum": UpdateType.CORRECTION,
    "erratum": UpdateType.ERRATUM,
    "reinstatement": UpdateType.REINSTATEMENT,
    "new_version": UpdateType.NEW_VERSION,
    "new-version": UpdateType.NEW_VERSION,
}


# ----------------------------------------------------------------------------- helpers
def encode_doi_path(doi: str) -> str:
    """The DOI as a percent-encoded path segment of ``/works/{doi}``."""
    return quote(doi, safe=_SAFE)


def bibliographic_query(query: OutboundQuery) -> str:
    """``query.bibliographic`` from the OutboundQuery's title, surnames and year only."""
    parts: list[str] = [query.title or ""]
    parts.extend(query.author_surnames)
    if query.year is not None:
        parts.append(str(query.year))
    return " ".join(" ".join(parts).split())


def crossref_work_kind(
    crossref_type: str | None, subtype: str | None, title: str | None, has_update_to: bool
) -> tuple[WorkKind, tuple[str, ...]]:
    """``normalize.provider_kind@1`` for Crossref: (work kind, flags).

    ``posted-content`` is a preprint when its subtype is ``preprint``; a search result has no
    subtype (it cannot be selected), so ``posted-content`` without one is also a preprint.
    Any other explicit subtype gives ``other``.
    """
    t = (crossref_type or "").strip()
    if t == "journal-article":
        if has_update_to and title and notice_kind(title_key(title, TitleSource.MARKUP)) is not None:
            return WorkKind.NOTICE, ()
        return WorkKind.JOURNAL_ARTICLE, ()
    if t == "posted-content":
        st = (subtype or "").strip()
        return (WorkKind.PREPRINT if st in ("", "preprint") else WorkKind.OTHER), ()
    if t in _FRAGMENT_TYPES:
        return WorkKind.OTHER, (FRAGMENT_FLAG,)
    if t in _KIND:
        return _KIND[t], ()
    return (WorkKind.UNKNOWN if not t else WorkKind.OTHER), ()


def update_type(value: str) -> UpdateType:
    """Crossref ``updated-by[].type`` to :class:`UpdateType` (unknown values: OTHER)."""
    v = value.strip().lower().replace(" ", "_")
    return _UPDATE_TYPES.get(v, UpdateType.OTHER)


def _media_type(response: HttpResponse) -> str:
    return (response.header("content-type") or "").split(";")[0].strip().lower()


def _text(value: Any) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    out = clean(str(value))
    return out or None


def _first_text(value: Any) -> str | None:
    """First non-empty string of a Crossref array field (``title``, ``container-title``)."""
    if isinstance(value, str):
        return _text(value)
    if isinstance(value, list):
        for v in value:
            t = _text(v) if isinstance(v, str) else None
            if t:
                return t
    return None


def _all_texts(value: Any) -> list[str]:
    """Every distinct non-empty string of a Crossref array field, in order."""
    out: list[str] = []
    for v in value if isinstance(value, list) else [value]:
        t = _text(v) if isinstance(v, str) else None
        if t and t not in out:
            out.append(t)
    return out


def _date_parts(value: Any) -> DateParts | None:
    """``{"date-parts": [[Y, M, D]]}`` to DateParts; ``[[null]]`` and invalid years give None.
    An invalid month drops month and day; an invalid day drops the day."""
    if not isinstance(value, dict):
        return None
    parts = value.get("date-parts")
    if not isinstance(parts, list) or not parts or not isinstance(parts[0], list) or not parts[0]:
        return None
    nums: list[int | None] = []
    for p in parts[0][:3]:
        if isinstance(p, bool):
            nums.append(None)
        elif isinstance(p, int):
            nums.append(p)
        elif isinstance(p, str) and p.strip().isdigit():
            nums.append(int(p.strip()))
        else:
            nums.append(None)
    year = nums[0]
    if year is None or not 1 <= year <= 9999:
        return None
    month = nums[1] if len(nums) > 1 else None
    day = nums[2] if len(nums) > 2 else None
    if month is None or not 1 <= month <= 12:
        return DateParts(year=year)
    if day is None or not 1 <= day <= 31:
        return DateParts(year=year, month=month)
    return DateParts(year=year, month=month, day=day)


def _orcid(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    tail = value.strip().rstrip("/").rsplit("/", 1)[-1].upper()
    return tail if _ORCID_RE.fullmatch(tail) else None


def _identifier(id_type: Any, value: Any) -> Identifier | None:
    """A relation target as a canonical identifier, or None for unsupported/invalid ones."""
    if not isinstance(id_type, str) or not isinstance(value, str):
        return None
    t = id_type.strip().lower()
    v: str | None = None
    kind: IdentifierType | None = None
    if t == "doi":
        v, kind = clean_doi(value), IdentifierType.DOI
    elif t == "arxiv":
        ax = normalize_arxiv(value)
        v, kind = (ax.base if ax is not None else None), IdentifierType.ARXIV
    elif t == "pmid":
        v, kind = normalize_pmid(value), IdentifierType.PMID
    elif t == "pmcid":
        v, kind = normalize_pmcid(value), IdentifierType.PMCID
    elif t == "isbn":
        v, kind = normalize_isbn(value).isbn13, IdentifierType.ISBN
    elif t == "issn":
        v, kind = normalize_issn(value).issn, IdentifierType.ISSN
    if v is None or kind is None:
        return None
    try:
        return Identifier(type=kind, value=v)
    except ValueError:
        return None


# ----------------------------------------------------------------------------- parsed work
class _Drift(ValueError):
    """The answer does not have the documented shape (schema drift)."""


@dataclass
class _Work:
    """One Crossref work parsed from JSON, before its evidence id is known."""

    doi: str
    fields: dict[str, Any] = field(default_factory=dict)
    relations: list[tuple[str, Identifier, str]] = field(default_factory=list)
    updates: list[tuple[UpdateType, str | None, str, str | None, DateParts | None, str]] = field(
        default_factory=list
    )
    paths: set[str] = field(default_factory=set)

    def record(self, provider: str, evidence_id: str) -> ProviderRecord:
        def ref(paths: Iterable[str]) -> EvidenceRef:
            return EvidenceRef(
                evidence_id=evidence_id, provider=provider, json_paths=tuple(sorted(set(paths)))
            )

        relations = sorted(
            {(t, ident.type.value, ident.value): Relation(type=t, target=ident, evidence=ref([p]))
             for t, ident, p in self.relations}.values(),
            key=relation_sort_key,
        )  # fmt: skip
        updates = sorted(
            {
                (u[0].value, u[1] or "", u[2], u[3] or ""): UpdateNotice(
                    type=u[0], notice_doi=u[1], source=u[2], record_id=u[3], date=u[4], evidence=ref([u[5]])
                )
                for u in self.updates
            }.values(),
            key=update_sort_key,
        )
        return ProviderRecord(
            provider=provider,
            provider_record_id=self.doi,
            relations=tuple(relations),
            updates=tuple(updates),
            evidence=ref(self.paths),
            **self.fields,
        )


def _parse_work(msg: Any, base: str) -> _Work:
    """Parse one work object. Raises :class:`_Drift` when it lacks a usable DOI."""
    if not isinstance(msg, dict):
        raise _Drift(f"{base} is not an object")
    raw_doi = msg.get("DOI")
    doi = clean_doi(raw_doi) if isinstance(raw_doi, str) else None
    if doi is None:
        raise _Drift(f"{base}.DOI missing or invalid")
    w = _Work(doi=doi)
    w.paths.add(f"{base}.DOI")

    def take(key: str) -> Any:
        if key in msg and msg[key] is not None:
            w.paths.add(f"{base}.{key}" if "-" not in key and key.isidentifier() else f"{base}['{key}']")
            return msg[key]
        return None

    title = _first_text(take("title"))
    subtitle = _first_text(take("subtitle"))
    raw_container = take("container-title")
    container = _first_text(raw_container)
    containers = _all_texts(raw_container)
    short = take("short-container-title")
    shorts = sorted({t for t in (_text(s) for s in short) if t}) if isinstance(short, list) else []

    authors: list[Person] = []
    raw_authors = take("author")
    if raw_authors is not None and not isinstance(raw_authors, list):
        raise _Drift(f"{base}.author is not a list")
    for a in raw_authors or ():
        if not isinstance(a, dict):
            raise _Drift(f"{base}.author[] is not an object")
        p = person_from_parts(
            a.get("given") if isinstance(a.get("given"), str) else None,
            a.get("family") if isinstance(a.get("family"), str) else None,
            name=a.get("name") if isinstance(a.get("name"), str) else None,
            orcid=_orcid(a.get("ORCID")),
            suffix=a.get("suffix") if isinstance(a.get("suffix"), str) else None,
        )
        if p is not None:
            authors.append(p)

    dates: dict[str, DateParts] = {}
    for key in _DATE_FIELDS:
        d = _date_parts(take(key))
        if d is not None:
            dates[key] = d
    issued = dates.get("issued") or dates.get("published") or dates.get("published-print")
    issued = issued or dates.get("published-online") or dates.get("posted")
    years = sorted({d.year for d in dates.values()})

    issn: set[str] = set()
    raw_issn = take("ISSN")
    for s in raw_issn if isinstance(raw_issn, list) else ():
        n = normalize_issn(s).issn if isinstance(s, str) else None
        if n:
            issn.add(n)
    isbn: set[str] = set()
    raw_isbn = take("ISBN")
    for s in raw_isbn if isinstance(raw_isbn, list) else ():
        n = normalize_isbn(s).isbn13 if isinstance(s, str) else None
        if n:
            isbn.add(n)

    ctype = _text(take("type"))
    subtype = _text(take("subtype"))

    # relations
    rel = take("relation")
    if rel is not None and not isinstance(rel, dict):
        raise _Drift(f"{base}.relation is not an object")
    for rtype in sorted(rel or {}):
        targets = (rel or {})[rtype]
        if not isinstance(targets, list):
            raise _Drift(f"{base}.relation.{rtype} is not a list")
        for t in targets:
            if not isinstance(t, dict):
                raise _Drift(f"{base}.relation.{rtype}[] is not an object")
            ident = _identifier(t.get("id-type"), t.get("id"))
            if ident is not None and isinstance(rtype, str) and rtype.strip():
                w.relations.append((rtype.strip(), ident, f"{base}.relation['{rtype}']"))

    # update-to: this record updates other works (it is a notice, or a publisher self-reference)
    update_to = take("update-to")
    if update_to is not None and not isinstance(update_to, list):
        raise _Drift(f"{base}['update-to'] is not a list")
    has_update_to = False
    for u in update_to or ():
        if not isinstance(u, dict):
            raise _Drift(f"{base}['update-to'][] is not an object")
        target = _identifier("doi", u.get("DOI"))
        raw_type = u.get("type")
        utype = raw_type if isinstance(raw_type, str) else ""
        if target is not None:
            has_update_to = True
            w.relations.append((f"update-to:{update_type(utype).value}", target, f"{base}['update-to']"))

    # updated-by: notices about this record (retractions, corrections, EoCs)
    updated_by = take("updated-by")
    if updated_by is not None and not isinstance(updated_by, list):
        raise _Drift(f"{base}['updated-by'] is not a list")
    for u in updated_by or ():
        if not isinstance(u, dict) or not isinstance(u.get("type"), str):
            raise _Drift(f"{base}['updated-by'][] is not an object with a type")
        notice = clean_doi(u["DOI"]) if isinstance(u.get("DOI"), str) else None
        source = _text(u.get("source")) or "publisher"
        record_id = _text(u.get("record-id"))
        w.updates.append(
            (
                update_type(u["type"]),
                notice,
                source,
                record_id,
                _date_parts(u.get("updated")),
                f"{base}['updated-by']",
            )
        )

    kind, flags = crossref_work_kind(ctype, subtype, title, has_update_to)
    if ctype in _PART_TYPES and len(containers) >= 2:
        # series first, volume title last: the volume is the chapter's container, and the
        # series is another name under which the volume is cited (kept with the short titles,
        # so a booktitle that names the series is no difference and another series is one)
        container = containers[-1]
        shorts = sorted({*shorts, *containers[:-1]})
        flags = tuple(sorted({*flags, SERIES_CONTAINER_FLAG}))
    w.fields = {
        "identifiers": IdentifierSet(doi=doi, issn=tuple(sorted(issn)), isbn=tuple(sorted(isbn))),
        "title": title,
        "subtitle": subtitle,
        "authors": tuple(authors),
        "issued": issued,
        "year_set": tuple(years),
        "container_title": container,
        "short_container_titles": tuple(shorts),
        "volume": _text(take("volume")),
        "issue": _text(take("issue")),
        "pages": _text(take("page")),
        "article_number": _text(take("article-number")),
        "publisher": _text(take("publisher")),
        "work_kind": kind,
        "provider_type": ctype,
        "flags": flags,
    }
    return w


def _envelope(body: bytes, message_type: str) -> Any:
    """``message`` of a ``{"status": "ok", "message-type": ...}`` answer, or raise _Drift."""
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise _Drift("body is not JSON") from None
    if not isinstance(data, dict) or data.get("status") != "ok" or data.get("message-type") != message_type:
        raise _Drift(f"not a {message_type} answer")
    return data.get("message")


# ----------------------------------------------------------------------------- provider
class CrossrefProvider(Provider):
    """Crossref REST API: DOI lookup and bibliographic search."""

    name: ClassVar[str] = "crossref"
    adapter_version: ClassVar[str] = "1"

    @property
    def polite(self) -> bool:
        """Polite (or Plus) pool: only when the user configured an email or a Plus key."""
        return self.context.has_contact_email or self.context.has_api_key

    def capabilities(self) -> ProviderCapabilities:
        if self.polite:
            # polite pool: 10/s single, 3/s list, concurrency 3 (docs/research/02 section 2.1), kept below
            pacing = RateLimitPolicy(
                min_interval_ms=110,
                search_min_interval_ms=350,
                max_concurrency=3,
                header_rules=_HEADER_RULES,
            )
        else:
            # public pool: 5/s single, 1/s list, concurrency 1
            pacing = RateLimitPolicy(
                min_interval_ms=200,
                search_min_interval_ms=1000,
                max_concurrency=1,
                header_rules=_HEADER_RULES,
            )
        return ProviderCapabilities(
            name=self.name,
            adapter_version=self.adapter_version,
            role=ProviderRole.SEARCH_REGISTRY,
            lookup_id_types=(IdentifierType.DOI,),
            supports_search=True,
            search_fields=(QueryField.TITLE, QueryField.AUTHOR_SURNAMES, QueryField.YEAR),
            search_rows=DEFAULT_SEARCH_ROWS,
            max_pages=1,
            max_batch=1,
            batch_absence_means="unknown",
            response_headers_read=("content-type",),
            key_requirement="optional",
            rate_limit=pacing,
            provides_relations=True,
            provides_retractions=True,
            data_license="facts-not-copyrightable (Crossref metadata; abstracts and references may "
            "carry publisher rights)",
            terms_url="https://www.crossref.org/documentation/retrieve-metadata/rest-api/access-and-authentication/",
        )

    def _credentials(self) -> tuple[Credential, ...]:
        creds: list[Credential] = []
        if self.context.has_contact_email:
            creds.append(Credential(slot="contact_email", placement="query", name="mailto"))
        if self.context.has_api_key:
            creds.append(
                Credential(
                    slot="api_key", placement="header", name="crossref-api-key", template="Bearer {value}"
                )
            )
        return tuple(creds)

    # ------------------------------------------------------------------ requests
    def lookup_request(self, query: OutboundQuery) -> HttpRequest:
        assert query.identifier is not None
        return HttpRequest(
            provider=self.name,
            url=f"{API_BASE}/{encode_doi_path(query.identifier.value)}",
            headers=(("accept", "application/json"),),
            credentials=self._credentials(),
            timeout_s=self.context.timeout_s,
            queries=(query,),
        )

    def search_request(self, query: OutboundQuery) -> HttpRequest:
        rows = self.context.search_rows or DEFAULT_SEARCH_ROWS
        return HttpRequest(
            provider=self.name,
            url=API_BASE,
            params=(
                ("query.bibliographic", bibliographic_query(query)),
                ("rows", str(rows)),
                ("select", ",".join(SELECT_FIELDS)),
            ),
            headers=(("accept", "application/json"),),
            credentials=self._credentials(),
            timeout_s=self.context.timeout_s,
            queries=(query,),
        )

    # ------------------------------------------------------------------ calls
    def lookup_by_id(self, identifier: Identifier) -> ProviderCall:
        if identifier.type is not IdentifierType.DOI:
            query = OutboundQuery(
                provider=self.name, mode=RetrievalMode.IDENTIFIER_LOOKUP, identifier=identifier
            )
            return self._unsupported(query, f"crossref looks up DOIs only, not {identifier.type.value}")
        query = OutboundQuery(provider=self.name, mode=RetrievalMode.IDENTIFIER_LOOKUP, identifier=identifier)
        request = self.lookup_request(query)
        sent = self.send_or_unavailable(query, request)
        if isinstance(sent, ProviderCall):
            return sent
        return self._map(query, request, sent, search=False)

    def search(self, query: OutboundQuery) -> ProviderCall:
        if query.provider != self.name:
            raise ValueError(f"query for provider {query.provider!r} sent to {self.name!r}")
        if query.mode is not RetrievalMode.SEARCH:
            return self._unsupported(query, "search() needs a search query")
        request = self.search_request(query)
        sent = self.send_or_unavailable(query, request)
        if isinstance(sent, ProviderCall):
            return sent
        return self._map(query, request, sent, search=True)

    def _unsupported(self, query: OutboundQuery, message: str) -> ProviderCall:
        return ProviderCall(
            result=LookupResult(
                provider=self.name,
                query=query,
                outcome=Outcome.UNAVAILABLE,
                unavailable_reason=UnavailableReason.UNSUPPORTED,
                message=message,
            )
        )

    # ------------------------------------------------------------------ mapping
    def _map(
        self, query: OutboundQuery, request: HttpRequest, response: HttpResponse, *, search: bool
    ) -> ProviderCall:
        outcome, reason = default_http_outcome(response)
        works: list[_Work] = []
        paths: tuple[str, ...] = ()
        rule: str | None = None
        if outcome is None:
            media = _media_type(response)
            if 200 <= response.status < 300 and media in ("text/html", "application/xhtml+xml"):
                outcome, reason = Outcome.UNAVAILABLE, UnavailableReason.ANTI_BOT
            elif (
                not search
                and response.status == 404
                and media == "text/plain"
                and response.body.strip() == NOT_FOUND_BODY
            ):
                outcome, rule = Outcome.NOT_FOUND, LOOKUP_NOT_FOUND_RULE
            elif response.status != 200:
                outcome, reason = Outcome.UNAVAILABLE, UnavailableReason.UNEXPECTED_RESPONSE
            else:
                try:
                    works, paths = self._parse_body(response.body, search=search)
                except _Drift:
                    outcome, reason = Outcome.UNAVAILABLE, UnavailableReason.UNEXPECTED_RESPONSE
                else:
                    if works:
                        outcome = Outcome.FOUND
                    else:
                        outcome, rule = Outcome.NOT_FOUND, SEARCH_NOT_FOUND_RULE
        assert outcome is not None
        exchange = exchange_for_response(request, response)
        ev = Evidence.build(
            kind=EvidenceKind.HTTP,
            provider=self.name,
            adapter_version=self.adapter_version,
            request_fingerprint=exchange.request_fingerprint,
            exchange_id=exchange.exchange_id,
            method=request.method,
            sanitized_url=exchange.sanitized_url,
            http_status=response.status,
            outcome=outcome,
            unavailable_reason=reason,
            not_found_rule=rule,
            response_sha256=response.body_sha256(),
            response_media_type=_media_type(response) or None,
            response_size=len(response.body),
            json_paths_used=paths,
            retrieved_at=response.retrieved_at,
            attempts=response.attempts,
            elapsed_ms=response.elapsed_ms,
            from_cache=response.from_cache,
        )
        records = tuple(w.record(self.name, ev.evidence_id) for w in works)
        return ProviderCall(
            result=LookupResult(
                provider=self.name,
                query=query,
                outcome=outcome,
                unavailable_reason=reason,
                records=records,
                evidence_ids=(ev.evidence_id,),
                message=None if reason is None else reason.value,
            ),
            evidence=(ev,),
        )

    @staticmethod
    def _parse_body(body: bytes, *, search: bool) -> tuple[list[_Work], tuple[str, ...]]:
        """Works and the JSON paths read (search: ``items[*]`` generalized). Raises _Drift."""
        if not search:
            work = _parse_work(_envelope(body, "work"), "$.message")
            return [work], tuple(sorted(work.paths | {"$.status", "$['message-type']"}))
        msg = _envelope(body, "work-list")
        if not isinstance(msg, dict) or not isinstance(msg.get("items"), list):
            raise _Drift("$.message.items is not a list")
        works = [_parse_work(item, f"$.message.items[{i}]") for i, item in enumerate(msg["items"])]
        paths = {"$.status", "$['message-type']", "$.message.items"}
        if not works:
            # An empty page is an answered empty search only when the total says so; a positive
            # (or missing) total with no items is a truncated or inconsistent answer.
            total = msg.get("total-results")
            if type(total) is not int or total != 0:
                raise _Drift("$.message.items is empty but total-results is not 0")
            paths.add("$.message['total-results']")
        for i, w in enumerate(works):
            prefix = f"$.message.items[{i}]"
            paths.update("$.message.items[*]" + p[len(prefix) :] for p in w.paths)
        return works, tuple(sorted(paths))


_HEADER_RULES: Final[tuple[RateHeaderRule, ...]] = (
    RateHeaderRule(header="x-concurrency-limit", meaning="concurrency", action="set_concurrency"),
    RateHeaderRule(header="x-rate-limit-interval", meaning="interval", action="tighten_interval"),
    RateHeaderRule(header="x-rate-limit-limit", meaning="limit", action="tighten_interval"),
)
