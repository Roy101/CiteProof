"""Builders for matching tests: entries (BibRecord) and provider candidates with real-looking
metadata taken from the worked examples of VERIFICATION_PROTOCOL.md section 18 and the research
notes. TEST USE ONLY."""

from __future__ import annotations

from typing import Any

from citeproof.config.models import MatchingConfig
from citeproof.core.matching.comparators import WorkView, entry_view, record_view
from citeproof.core.normalize.identifiers import normalize_doi
from citeproof.core.normalize.names import parse_name_list, person_from_display
from citeproof.model import (
    BibRecord,
    Candidate,
    DateParts,
    Identifier,
    IdentifierSet,
    IdentifierType,
    OutboundQuery,
    Person,
    ProviderRecord,
    RetrievalMode,
    WorkKind,
)
from citeproof.model.enums import Confidence
from citeproof.model.fields import Uncertainty
from tests.support.factories import (
    make_bib_record,
    make_evidence,
    make_evidence_ref,
    make_field,
    make_request,
)

CFG = MatchingConfig()


def persons(names: str) -> tuple[Person, ...]:
    """BibTeX name list -> persons (with an ``others`` marker when truncated)."""
    parsed = parse_name_list(names)
    extra = (Person(raw="others", is_others=True),) if parsed.truncated else ()
    return parsed.persons + extra


def entry(
    fields: dict[str, str],
    *,
    entry_type: str = "article",
    ordinal: int = 0,
    key: str = "ref",
    field_uncertainty: dict[str, Uncertainty] | None = None,
    **overrides: Any,
) -> BibRecord:
    """A BibRecord from plain field values (authors and year views derived like record normalization would)."""
    author_list = persons(fields["author"]) if "author" in fields else ()
    year = fields.get("year")
    issued = DateParts(year=int(year)) if year and year.isdigit() else None
    doi = fields.get("doi")
    rec = make_bib_record(
        ordinal=ordinal,
        key=key,
        fields={k: v for k, v in fields.items() if k != "doi"},
        entry_type=entry_type,
        original_entry_type=entry_type,
        authors=author_list,
        issued=issued,
        **overrides,
    )
    new_fields = dict(rec.fields)
    if doi is not None:
        # the DOI view holds the normalized value, the field the value as written
        new_fields["doi"] = make_field("doi", doi, location=rec.location)
    for name, unc in (field_uncertainty or {}).items():
        new_fields[name] = new_fields[name].model_copy(update={"uncertainty": unc})
    data = dict(rec)
    data["fields"] = dict(sorted(new_fields.items()))
    norm = normalize_doi(doi).doi if doi else None
    data["identifiers"] = IdentifierSet(doi=norm) if norm else rec.identifiers
    return BibRecord(**data)


def view(rec: BibRecord, kind: WorkKind) -> WorkView:
    return entry_view(rec, kind)


def provider_record(
    provider: str,
    record_id: str,
    *,
    title: str | None,
    authors: str | tuple[Person, ...] = (),
    year: int | None = None,
    years: tuple[int, ...] = (),
    kind: WorkKind = WorkKind.JOURNAL_ARTICLE,
    doi: str | None = None,
    arxiv: str | None = None,
    dblp: str | None = None,
    pmid: str | None = None,
    container: str | None = None,
    volume: str | None = None,
    issue: str | None = None,
    pages: str | None = None,
    article_number: str | None = None,
    flags: tuple[str, ...] = (),
    **overrides: Any,
) -> ProviderRecord:
    ev = make_evidence(request=make_request(provider=provider, doi=doi or "10.1000/x"))
    if isinstance(authors, str):
        people = tuple(p for p in (person_from_display(n) for n in authors.split(";") if n.strip()) if p)
    else:
        people = authors
    return ProviderRecord(
        provider=provider,
        provider_record_id=record_id,
        identifiers=IdentifierSet(doi=doi, arxiv=arxiv, dblp=dblp, pmid=pmid),
        title=title,
        authors=people,
        issued=DateParts(year=year) if year is not None else None,
        year_set=tuple(sorted(set(years))),
        container_title=container,
        volume=volume,
        issue=issue,
        pages=pages,
        article_number=article_number,
        work_kind=kind,
        flags=flags,
        evidence=make_evidence_ref(ev),
        **overrides,
    )


def search_query(provider: str) -> OutboundQuery:
    return OutboundQuery(
        provider=provider,
        mode=RetrievalMode.SEARCH,
        title="x",
        title_confidence=Confidence.EXACT,
    )


def candidate(
    record: BibRecord,
    prec: ProviderRecord,
    *,
    retrieval: RetrievalMode = RetrievalMode.SEARCH,
    lookup: Identifier | None = None,
    rank: int = 0,
) -> Candidate:
    """A candidate for ``record``. Identifier lookups need ``lookup`` (the identifier sent)."""
    if retrieval is RetrievalMode.SEARCH:
        query = search_query(prec.provider)
    else:
        assert lookup is not None
        query = OutboundQuery(provider=prec.provider, mode=retrieval, identifier=lookup)
    return Candidate(
        candidate_id=f"{prec.provider}:{prec.provider_record_id}",
        record_id=record.record_id,
        retrieval=retrieval,
        query=query,
        provider_record=prec,
        rank=rank,
        work_cluster_id=f"cand:{prec.provider}:{prec.provider_record_id}",
    )


def doi_id(doi: str) -> Identifier:
    return Identifier(type=IdentifierType.DOI, value=doi)


def rview(prec: ProviderRecord) -> WorkView:
    return record_view(prec)


__all__ = [
    "CFG",
    "candidate",
    "doi_id",
    "entry",
    "make_field",
    "persons",
    "provider_record",
    "rview",
    "search_query",
    "view",
]
