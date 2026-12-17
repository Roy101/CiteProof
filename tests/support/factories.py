"""Small builders for valid model instances. TEST USE ONLY (never imported by src/).

Every builder returns a fully validated, frozen model with deterministic content (fixed
times, fixed hashes), and accepts keyword overrides for the fields a test cares about.
Ids that are content hashes (``evidence_id``, ``exchange_id``) are always recomputed via
the model's ``build`` classmethod, so overrides never produce inconsistent ids.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from citeproof.model import (
    BibRecord,
    Candidate,
    Confidence,
    DateParts,
    Evidence,
    EvidenceKind,
    EvidenceRef,
    FieldValue,
    Identifier,
    IdentifierSet,
    IdentifierType,
    LookupResult,
    OutboundQuery,
    Outcome,
    Person,
    Provenance,
    ProvenanceKind,
    ProviderRecord,
    RecordSourceFormat,
    RetrievalMode,
    SourceLocation,
    WorkKind,
    sha256_hex,
)
from citeproof.model.snapshot import Exchange
from citeproof.providers.base import ProviderCall
from citeproof.providers.transport import HttpRequest, HttpResponse, exchange_for_response

__all__ = [
    "ARTIFACT_ID",
    "DOI",
    "T0",
    "make_bib_record",
    "make_candidate",
    "make_doi_query",
    "make_evidence",
    "make_evidence_ref",
    "make_exchange",
    "make_field",
    "make_location",
    "make_lookup_result",
    "make_person",
    "make_provider_call",
    "make_provider_record",
    "make_request",
    "make_response",
    "make_search_query",
]

#: Fixed instant used by every builder (VOLATILE fields only).
T0 = datetime(2026, 12, 11, 9, 30, tzinfo=UTC)
DOI = "10.1109/cvpr.2016.90"
ARTIFACT_ID = sha256_hex(b"@article{he2016deep, ...}")


def make_doi_query(provider: str = "crossref", doi: str = DOI) -> OutboundQuery:
    return OutboundQuery(
        provider=provider,
        mode=RetrievalMode.IDENTIFIER_LOOKUP,
        identifier=Identifier(type=IdentifierType.DOI, value=doi),
    )


def make_search_query(
    provider: str = "crossref",
    title: str = "Deep residual learning for image recognition",
    surnames: tuple[str, ...] = ("He",),
    year: int | None = 2016,
) -> OutboundQuery:
    return OutboundQuery(
        provider=provider,
        mode=RetrievalMode.SEARCH,
        title=title,
        title_confidence=Confidence.EXACT,
        author_surnames=surnames,
        year=year,
    )


def make_request(provider: str = "crossref", doi: str = DOI, **overrides: Any) -> HttpRequest:
    """A GET identifier lookup ``https://<provider>.example.org/works/<doi>`` unless overridden."""
    fields: dict[str, Any] = {
        "provider": provider,
        "url": f"https://api.{provider}.example.org/works/{doi}",
        "headers": (("accept", "application/json"),),
        "queries": (make_doi_query(provider, doi),),
    }
    fields.update(overrides)
    return HttpRequest(**fields)


def make_response(
    request: HttpRequest | None = None,
    status: int = 200,
    body: bytes = b'{"message":{}}',
    content_type: str = "application/json",
    **overrides: Any,
) -> HttpResponse:
    req = request if request is not None else make_request()
    fields: dict[str, Any] = {
        "request_fingerprint": req.fingerprint(),
        "status": status,
        "headers": (("content-type", content_type),),
        "body": body,
        "retrieved_at": T0,
    }
    fields.update(overrides)
    return HttpResponse(**fields)


def make_exchange(request: HttpRequest | None = None, response: HttpResponse | None = None) -> Exchange:
    req = request if request is not None else make_request()
    return exchange_for_response(req, response if response is not None else make_response(req))


def make_evidence(
    status: int = 200,
    outcome: Outcome = Outcome.FOUND,
    *,
    request: HttpRequest | None = None,
    body: bytes = b'{"message":{}}',
    **overrides: Any,
) -> Evidence:
    """HTTP evidence for ``request`` answered with ``status``/``body``; ids are consistent."""
    req = request if request is not None else make_request()
    resp = make_response(req, status, body)
    ex = exchange_for_response(req, resp)
    fields: dict[str, Any] = {
        "kind": EvidenceKind.HTTP,
        "provider": req.provider,
        "adapter_version": "1.0.0",
        "request_fingerprint": req.fingerprint(),
        "exchange_id": ex.exchange_id,
        "method": req.method,
        "sanitized_url": req.sanitized_url(),
        "http_status": status,
        "outcome": outcome,
        "response_sha256": sha256_hex(body),
        "response_media_type": "application/json",
        "response_size": len(body),
        "json_paths_used": ("$.message.DOI", "$.message.title[0]") if outcome is Outcome.FOUND else (),
        "retrieved_at": T0,
    }
    fields.update(overrides)
    return Evidence.build(**fields)


def make_evidence_ref(
    evidence: Evidence | None = None, json_paths: tuple[str, ...] = ("$.message.title[0]",)
) -> EvidenceRef:
    ev = evidence if evidence is not None else make_evidence()
    return EvidenceRef(evidence_id=ev.evidence_id, provider=ev.provider, json_paths=json_paths)


def make_person(family: str = "He", given: str | None = "Kaiming") -> Person:
    raw = f"{family}, {given}" if given else family
    return Person(raw=raw, given=given, family=family)


def make_provider_record(
    evidence: Evidence | None = None, doi: str = DOI, **overrides: Any
) -> ProviderRecord:
    ev = evidence if evidence is not None else make_evidence()
    fields: dict[str, Any] = {
        "provider": ev.provider,
        "provider_record_id": doi,
        "identifiers": IdentifierSet(doi=doi),
        "title": "Deep Residual Learning for Image Recognition",
        "authors": (make_person(),),
        "issued": DateParts(year=2016),
        "container_title": "2016 IEEE Conference on Computer Vision and Pattern Recognition (CVPR)",
        "work_kind": WorkKind.PROCEEDINGS_ARTICLE,
        "provider_type": "proceedings-article",
        "evidence": make_evidence_ref(ev),
    }
    fields.update(overrides)
    return ProviderRecord(**fields)


def make_lookup_result(evidence: Evidence | None = None, **overrides: Any) -> LookupResult:
    """A FOUND identifier lookup backed by ``evidence``."""
    ev = evidence if evidence is not None else make_evidence()
    fields: dict[str, Any] = {
        "provider": ev.provider,
        "query": make_doi_query(ev.provider),
        "outcome": Outcome.FOUND,
        "records": (make_provider_record(ev),),
        "evidence_ids": (ev.evidence_id,),
    }
    fields.update(overrides)
    return LookupResult(**fields)


def make_provider_call(evidence: Evidence | None = None) -> ProviderCall:
    ev = evidence if evidence is not None else make_evidence()
    return ProviderCall(result=make_lookup_result(ev), evidence=(ev,))


def make_location(key: str = "he2016deep", path: str = "refs.bib", line: int = 3) -> SourceLocation:
    return SourceLocation(
        artifact_id=ARTIFACT_ID,
        path=path,
        line=line,
        column=1,
        end_line=line + 6,
        end_column=2,
        byte_start=40,
        byte_end=260,
        logical=key,
    )


def make_field(
    name: str, value: str, raw: str | None = None, location: SourceLocation | None = None
) -> FieldValue:
    loc = location if location is not None else make_location()
    return FieldValue(
        name=name,
        raw=raw if raw is not None else value,
        value=value,
        provenance=Provenance(kind=ProvenanceKind.INPUT, location=loc),
    )


def make_bib_record(
    ordinal: int = 0,
    key: str = "he2016deep",
    fields: dict[str, str] | None = None,
    **overrides: Any,
) -> BibRecord:
    """A parsed ``@inproceedings`` entry with title and DOI (override any field by keyword)."""
    loc = make_location(key)
    values = (
        fields
        if fields is not None
        else {"title": "Deep Residual Learning for Image Recognition", "doi": DOI}
    )
    model_fields: dict[str, Any] = {
        "record_id": f"{ARTIFACT_ID[:16]}:{ordinal}",
        "artifact_id": ARTIFACT_ID,
        "ordinal": ordinal,
        "source_format": RecordSourceFormat.BIBTEX_ENTRY,
        "key": key,
        "logical_key": f"key:{key.casefold()}",
        "entry_type": "inproceedings",
        "original_entry_type": "InProceedings",
        "fields": {name: make_field(name, value, location=loc) for name, value in sorted(values.items())},
        "authors": (make_person(),),
        "identifiers": IdentifierSet(doi=values["doi"]) if "doi" in values else IdentifierSet(),
        "raw_text": f"@InProceedings{{{key}, ...}}",
        "location": loc,
    }
    model_fields.update(overrides)
    return BibRecord(**model_fields)


def make_candidate(
    record: BibRecord | None = None, provider_record: ProviderRecord | None = None, rank: int = 0
) -> Candidate:
    rec = record if record is not None else make_bib_record()
    prec = provider_record if provider_record is not None else make_provider_record()
    doi = prec.identifiers.doi
    return Candidate(
        candidate_id=f"{prec.provider}:{prec.provider_record_id}",
        record_id=rec.record_id,
        retrieval=RetrievalMode.IDENTIFIER_LOOKUP,
        query=make_doi_query(prec.provider, doi) if doi else make_search_query(prec.provider),
        provider_record=prec,
        rank=rank,
        work_cluster_id=f"doi:{doi}" if doi else f"cand:{prec.provider}:{prec.provider_record_id}",
    )
