"""Behaviour of the Europe PMC provider beyond the conformance suite.

Live-recorded fixtures cover the real shapes; hand-made bodies below cover the rules the
recordings cannot show on their own (query escaping, identifier matching across hits,
ORCID and collective names, the query echo of the not-found rule, drift).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from citeproof.errors import PrivacyViolation
from citeproof.model.enums import (
    IdentifierType,
    Outcome,
    ProviderRole,
    UnavailableReason,
    UpdateType,
    WorkKind,
)
from citeproof.model.identifiers import Identifier
from citeproof.model.provider import PrivacyPolicy
from citeproof.model.record import DateParts
from citeproof.providers.base import ProviderContext
from citeproof.providers.europepmc import (
    NOT_FOUND_RULE,
    PAGE_SIZE,
    SEARCH_URL,
    EuropePmcProvider,
    identifier_query,
)
from citeproof.providers.transport import (
    FIXTURE_TIME,
    FixtureTransport,
    HttpRequest,
    HttpResponse,
    PrivacyGuardTransport,
)
from tests.support.http_fixtures import load_case

REPO = Path(__file__).resolve().parents[3]
FIXTURES = REPO / "tests" / "fixtures" / "http" / "europepmc"
CTX = ProviderContext(tool_version="0.1.0.dev0")
JSON = (("content-type", "application/json;charset=UTF-8"),)
DOI = Identifier(type=IdentifierType.DOI, value="10.1234/abc")


def response(
    request: HttpRequest, status: int, body: Any, headers: tuple[tuple[str, str], ...] = JSON
) -> HttpResponse:
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    return HttpResponse(
        request_fingerprint=request.fingerprint(),
        status=status,
        headers=tuple(sorted(headers)),
        body=raw,
        retrieved_at=FIXTURE_TIME,
    )


def run(identifier: Identifier, status: int, body: Any, headers: tuple[tuple[str, str], ...] = JSON) -> Any:
    request = EuropePmcProvider(FixtureTransport({}), CTX).lookup_request(identifier)
    assert request is not None
    transport = FixtureTransport({request.fingerprint(): response(request, status, body, headers)})
    return EuropePmcProvider(transport, CTX).lookup_by_id(identifier)


def hit(**fields: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "id": "123",
        "source": "MED",
        "pmid": "123",
        "doi": "10.1234/abc",
        "title": "A title.",
        "pubYear": "2020",
        "pubTypeList": {"pubType": ["Journal Article"]},
    }
    doc.update(fields)
    return doc


def body_of(*results: dict[str, Any], query: str = 'DOI:"10.1234/abc"') -> dict[str, Any]:
    return {
        "version": "6.9",
        "hitCount": len(results),
        "request": {"queryString": query, "resultType": "core"},
        "resultList": {"result": list(results)},
    }


def fixture_call(name: str) -> Any:
    case = load_case(FIXTURES / name)
    return EuropePmcProvider(case.transport(), CTX).lookup_by_id(case.queries[0].identifier)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- capabilities
def test_capabilities_identifier_registry_for_doi_pmid_pmcid() -> None:
    caps = EuropePmcProvider(FixtureTransport({}), CTX).capabilities()
    assert caps.role is ProviderRole.ID_REGISTRY
    assert caps.lookup_id_types == (IdentifierType.DOI, IdentifierType.PMID, IdentifierType.PMCID)
    assert not caps.supports_search and caps.max_batch == 1
    assert caps.key_requirement == "none"
    assert caps.provides_retractions and caps.provides_relations


# --------------------------------------------------------------------------- requests
def test_identifier_queries_and_escaping() -> None:
    assert identifier_query(DOI) == 'DOI:"10.1234/abc"'
    tricky = Identifier(type=IdentifierType.DOI, value='10.1234/a"b\\c')
    assert identifier_query(tricky) == 'DOI:"10.1234/a\\"b\\\\c"'
    assert identifier_query(Identifier(type=IdentifierType.PMID, value="9500320")) == (
        "EXT_ID:9500320 AND SRC:MED"
    )
    assert identifier_query(Identifier(type=IdentifierType.PMCID, value="PMC7255293")) == "PMCID:PMC7255293"
    assert identifier_query(Identifier(type=IdentifierType.ARXIV, value="1706.03762")) is None


def test_request_shape_and_email_only_when_configured() -> None:
    request = EuropePmcProvider(FixtureTransport({}), CTX).lookup_request(DOI)
    assert request is not None
    assert request.url == SEARCH_URL
    assert dict(request.params) == {
        "format": "json",
        "pageSize": str(PAGE_SIZE),
        "query": 'DOI:"10.1234/abc"',
        "resultType": "core",
    }
    assert request.credentials == ()
    with_email = EuropePmcProvider(
        FixtureTransport({}), CTX.model_copy(update={"has_contact_email": True})
    ).lookup_request(DOI)
    assert with_email is not None
    assert [(c.slot, c.placement, c.name) for c in with_email.credentials] == [
        ("contact_email", "query", "email")
    ]
    assert with_email.fingerprint() == request.fingerprint()
    assert "email" not in with_email.sanitized_url()


def test_unsupported_identifier_sends_nothing() -> None:
    transport = FixtureTransport({})
    call = EuropePmcProvider(transport, CTX).lookup_by_id(
        Identifier(type=IdentifierType.ARXIV, value="1706.03762")
    )
    assert call.result.unavailable_reason is UnavailableReason.UNSUPPORTED
    assert call.evidence == () and transport.calls == []


def test_privacy_guard_sees_the_identifier_type() -> None:
    guarded = PrivacyGuardTransport(
        FixtureTransport({}), PrivacyPolicy(allowed_identifier_types=(IdentifierType.DOI,))
    )
    with pytest.raises(PrivacyViolation):
        EuropePmcProvider(guarded, CTX).lookup_by_id(Identifier(type=IdentifierType.PMCID, value="PMC1"))


# --------------------------------------------------------------------------- recorded mapping
def test_found_by_doi_maps_the_med_record_and_its_notices() -> None:
    call = fixture_call("found")
    assert call.result.outcome is Outcome.FOUND
    (rec,) = call.result.records
    assert rec.provider_record_id == "MED:9500320"
    assert rec.identifiers.doi == "10.1016/s0140-6736(97)11096-0"
    assert rec.identifiers.pmid == "9500320"
    assert rec.identifiers.issn == ("0140-6736", "1474-547X")
    assert len(rec.authors) == 13
    assert (rec.authors[0].family, rec.authors[0].given) == ("Wakefield", "A J")
    assert rec.issued == DateParts(year=1998, month=2)
    assert rec.year_set == (1998,)
    assert (rec.volume, rec.issue, rec.pages) == ("351", "9103", "637-641")
    assert rec.container_title == "Lancet (London, England)"
    assert rec.short_container_titles == ("Lancet",)
    assert rec.work_kind is WorkKind.JOURNAL_ARTICLE
    assert rec.flags == ("pubtype:retracted_publication",)
    assert [(u.type, u.record_id, u.source) for u in rec.updates] == [
        (UpdateType.EXPRESSION_OF_CONCERN, "21971344", "europepmc"),
        (UpdateType.RETRACTION, "15016483", "europepmc"),
        (UpdateType.RETRACTION, "20137807", "europepmc"),
    ]
    paths = set(call.evidence[0].json_paths_used)
    assert {
        "$.hitCount",
        "$.resultList.result[0].doi",
        "$.resultList.result[0].pubTypeList.pubType[*]",
    } <= paths


def test_doi_and_pmid_lookups_agree() -> None:
    (by_doi,) = fixture_call("found").result.records
    (by_pmid,) = fixture_call("found_pmid").result.records
    assert by_doi.model_dump(exclude={"evidence", "updates"}) == by_pmid.model_dump(
        exclude={"evidence", "updates"}
    )


def test_found_by_pmcid() -> None:
    (rec,) = fixture_call("found_pmcid").result.records
    assert rec.identifiers.pmcid == "PMC7255293"
    assert rec.identifiers.pmid == "32450107"
    assert rec.identifiers.doi == "10.1016/s0140-6736(20)31180-6"
    assert rec.year_set == (2020,)
    assert {u.type for u in rec.updates} == {
        UpdateType.ERRATUM,
        UpdateType.EXPRESSION_OF_CONCERN,
        UpdateType.RETRACTION,
    }


@pytest.mark.parametrize("name", ["not_found", "not_found_pmid"])
def test_not_found_cites_the_rule_and_the_echo(name: str) -> None:
    call = fixture_call(name)
    assert call.result.outcome is Outcome.NOT_FOUND
    (ev,) = call.evidence
    assert ev.not_found_rule == NOT_FOUND_RULE == "europepmc.hit_count_zero@1"
    assert ev.json_paths_used == ("$.hitCount", "$.request.queryString", "$.resultList.result")


# --------------------------------------------------------------------------- hand-made bodies
def test_only_hits_carrying_the_identifier_become_records() -> None:
    other = hit(id="999", pmid="999", doi="10.1234/other", title="Another work.")
    call = run(DOI, 200, body_of(other, hit()))
    assert call.result.outcome is Outcome.FOUND
    (rec,) = call.result.records
    assert rec.provider_record_id == "MED:123"
    assert not any("result[0]" in p for p in call.evidence[0].json_paths_used)


def test_pmid_lookup_ignores_non_med_sources() -> None:
    pmid = Identifier(type=IdentifierType.PMID, value="123")
    preprint = hit(id="PPR1", source="PPR", pmid=None, pubTypeList={"pubType": "Preprint"})
    call = run(pmid, 200, body_of(preprint, hit(), query="EXT_ID:123 AND SRC:MED"))
    (rec,) = call.result.records
    assert rec.provider_record_id == "MED:123"


def test_preprint_kind_and_string_pub_type() -> None:
    preprint = hit(id="PPR1", source="PPR", pmid=None, pubTypeList={"pubType": "Preprint"})
    (rec,) = run(DOI, 200, body_of(preprint)).result.records
    assert rec.work_kind is WorkKind.PREPRINT
    assert rec.identifiers.pmid is None
    assert rec.provider_type == "Preprint"


def test_authors_orcid_collective_and_author_string() -> None:
    authors = {
        "author": [
            {
                "fullName": "Mehra MR",
                "firstName": "Mandeep R",
                "lastName": "Mehra",
                "authorId": {"type": "ORCID", "value": "0000-0002-1825-0097"},
            },
            {"fullName": "Doe J", "lastName": "Doe", "authorId": {"type": "ORCID", "value": "bad"}},
            {"collectiveName": "Surgical Outcomes Collaborative"},
        ]
    }
    (rec,) = run(DOI, 200, body_of(hit(authorList=authors))).result.records
    assert [(p.family, p.given, p.orcid, p.literal) for p in rec.authors] == [
        ("Mehra", "Mandeep R", "0000-0002-1825-0097", None),
        ("Doe", None, None, None),
        (None, None, None, "Surgical Outcomes Collaborative"),
    ]
    (rec2,) = run(DOI, 200, body_of(hit(authorString="Smith JA, Doe J."))).result.records
    assert [(p.family, p.given) for p in rec2.authors] == [("Smith", "J A"), ("Doe", "J")]


def test_dates_book_publisher_and_links() -> None:
    doc = hit(
        journalInfo={"dateOfPublication": "2020 Jan-Feb", "volume": "5"},
        electronicPublicationDate="2019-12-20",
        bookOrReportDetails={"publisher": "EBI Press"},
        commentCorrectionList={
            "commentCorrection": [
                {"source": "MED", "id": "77", "reference": "J. doi: 10.1234/n1.", "type": "Erratum in"},
                {"source": "PPR", "id": "PPR9", "reference": "Preprint.", "type": "Retraction of"},
                {"source": "MED", "id": "88", "reference": "J.", "type": "Retraction of"},
                {"source": "MED", "id": "99", "reference": "J.", "type": "Comment in"},
            ]
        },
    )
    (rec,) = run(DOI, 200, body_of(doc)).result.records
    assert rec.issued == DateParts(year=2020)
    assert rec.year_set == (2019, 2020)
    assert rec.publisher == "EBI Press"
    assert rec.volume == "5"
    assert [(u.type, u.notice_doi, u.record_id) for u in rec.updates] == [
        (UpdateType.ERRATUM, "10.1234/n1", "77")
    ]
    assert [(r.type, r.target.value) for r in rec.relations] == [("Retraction of", "88")]


@pytest.mark.parametrize(
    ("status", "body", "headers"),
    [
        (200, body_of(hit(doi="10.1234/other")), JSON),
        (200, body_of(hit(title=None)), JSON),
        (200, {**body_of(), "hitCount": 0, "resultList": {"result": [hit()]}}, JSON),
        (200, {**body_of(), "hitCount": 2, "resultList": {"result": []}}, JSON),
        (200, {**body_of(), "hitCount": True}, JSON),
        (200, {**body_of(), "hitCount": "1"}, JSON),
        (200, {**body_of(), "errCode": 400, "errMsg": "bad query"}, JSON),
        (200, {"version": "6.9", "hitCount": 0, "resultList": {"result": []}}, JSON),
        (200, body_of(query='DOI:"10.1234/ab"'), JSON),
        (200, body_of(hit(source=None)), JSON),
        (200, body_of(hit(commentCorrectionList={"commentCorrection": [{"type": 3}]})), JSON),
        (200, b"{oops", JSON),
        (200, b"<responseWrapper/>", (("content-type", "application/xml"),)),
        (404, b"<html><body>Not Found</body></html>", (("content-type", "text/html"),)),
    ],
)
def test_unexpected_shapes_are_never_found_or_not_found(
    status: int, body: Any, headers: tuple[tuple[str, str], ...]
) -> None:
    call = run(DOI, status, body, headers)
    assert call.result.outcome is Outcome.UNAVAILABLE
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE
    assert all(e.not_found_rule is None for e in call.evidence)


def test_two_calls_are_byte_identical() -> None:
    body = body_of(hit(), hit(id="124", pmid="124"))
    a, b = run(DOI, 200, body), run(DOI, 200, body)
    assert a.model_dump_json() == b.model_dump_json()
    assert [r.provider_record_id for r in a.result.records] == ["MED:123", "MED:124"]
