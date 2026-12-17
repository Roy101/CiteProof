"""DataCite request building, privacy, mapping details and failure handling (no network)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from citeproof.errors import PrivacyViolation
from citeproof.model.enums import (
    Confidence,
    IdentifierType,
    Outcome,
    ProviderRole,
    QueryField,
    RetrievalMode,
    UnavailableReason,
    WorkKind,
)
from citeproof.model.identifiers import Identifier
from citeproof.model.provider import OutboundQuery, PrivacyPolicy
from citeproof.providers.base import ProviderCall, ProviderContext
from citeproof.providers.datacite import (
    NOT_FOUND_RULE,
    SEARCH_EMPTY_RULE,
    DataCiteProvider,
    map_record,
    work_kind,
)
from citeproof.providers.transport import (
    FIXTURE_TIME,
    FixtureTransport,
    HttpRequest,
    HttpResponse,
    MemoTransport,
    PrivacyGuardTransport,
)
from citeproof.snapshot.recorder import RecordingTransport, SnapshotBuilder
from tests.support.http_fixtures import load_case, load_cases

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "http" / "datacite"
CTX = ProviderContext(tool_version="0.1.0")
JSON_CT = (("content-type", "application/json; charset=utf-8"),)


def _doi(value: str) -> Identifier:
    return Identifier(type=IdentifierType.DOI, value=value)


def _arxiv(value: str) -> Identifier:
    return Identifier(type=IdentifierType.ARXIV, value=value)


def _search_query(title: str, **kw: Any) -> OutboundQuery:
    return OutboundQuery(
        provider="datacite", mode=RetrievalMode.SEARCH, title=title, title_confidence=Confidence.HIGH, **kw
    )


def _answer(request: HttpRequest, status: int, body: bytes, headers: Any = JSON_CT) -> FixtureTransport:
    resp = HttpResponse(
        request_fingerprint=request.fingerprint(),
        status=status,
        headers=headers,
        body=body,
        retrieved_at=FIXTURE_TIME,
    )
    return FixtureTransport({request.fingerprint(): resp})


def _lookup(identifier: Identifier, status: int, body: Any, headers: Any = JSON_CT) -> ProviderCall:
    request = DataCiteProvider(FixtureTransport({}), CTX).lookup_request(identifier)
    assert request is not None
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    return DataCiteProvider(_answer(request, status, raw, headers), CTX).lookup_by_id(identifier)


def _resource(doi: str, **attributes: Any) -> dict[str, Any]:
    return {"data": {"id": doi, "type": "dois", "attributes": {"doi": doi, **attributes}}}


# ----------------------------------------------------------------------------- capabilities
def test_capabilities() -> None:
    caps = DataCiteProvider(FixtureTransport({}), CTX).capabilities()
    assert caps.role is ProviderRole.SEARCH_REGISTRY
    assert caps.supports_search and caps.search_fields == (QueryField.TITLE,)
    assert caps.lookup_id_types == (IdentifierType.DOI, IdentifierType.ARXIV)
    assert caps.rate_limit.min_interval_ms == 1000 and caps.rate_limit.max_concurrency == 1
    assert caps.batch_absence_means == "unknown" and caps.max_batch == 1
    assert caps.search_rows == 10 and caps.max_pages == 1
    assert caps.provides_relations and caps.key_requirement == "none"


# ----------------------------------------------------------------------------- requests
def test_doi_lookup_request() -> None:
    p = DataCiteProvider(FixtureTransport({}), CTX)
    req = p.lookup_request(_doi("10.48550/arxiv.1706.03762"))
    assert req is not None
    assert req.url == "https://api.datacite.org/dois/10.48550/arxiv.1706.03762"
    assert req.params == () and req.credentials == ()
    (q,) = req.queries
    assert q.identifier == _doi("10.48550/arxiv.1706.03762")
    assert q.fields_sent == (QueryField.IDENTIFIER,)


def test_arxiv_id_is_looked_up_through_its_10_48550_doi_but_audited_as_arxiv() -> None:
    p = DataCiteProvider(FixtureTransport({}), CTX)
    req = p.lookup_request(_arxiv("hep-th/9711200"))
    assert req is not None
    assert req.url == "https://api.datacite.org/dois/10.48550/arxiv.hep-th/9711200"
    assert req.queries[0].identifier == _arxiv("hep-th/9711200")


def test_old_style_arxiv_subject_class_is_not_part_of_the_doi() -> None:
    req = DataCiteProvider(FixtureTransport({}), CTX).lookup_request(_arxiv("math.AG/0601001"))
    assert req is not None
    assert req.url.endswith("/dois/10.48550/arxiv.math/0601001")


def test_doi_path_is_percent_encoded() -> None:
    p = DataCiteProvider(FixtureTransport({}), CTX)
    req = p.lookup_request(_doi("10.1002/(sici)1097-4571(199806)49:8?x#y"))
    assert req is not None
    assert req.url == "https://api.datacite.org/dois/10.1002/(sici)1097-4571(199806)49:8%3Fx%23y"


def test_relation_mode_is_recorded_in_the_query() -> None:
    p = DataCiteProvider(FixtureTransport({}), CTX)
    req = p.lookup_request(_doi("10.5281/zenodo.1"), mode=RetrievalMode.RELATION)
    assert req is not None and req.queries[0].mode is RetrievalMode.RELATION


def test_contact_email_is_a_credential_slot_only_when_configured() -> None:
    without = DataCiteProvider(FixtureTransport({}), CTX).lookup_request(_doi("10.5281/zenodo.1"))
    ctx = ProviderContext(tool_version="0.1.0", has_contact_email=True)
    with_email = DataCiteProvider(FixtureTransport({}), ctx).lookup_request(_doi("10.5281/zenodo.1"))
    assert without is not None and with_email is not None
    assert without.credentials == ()
    (cred,) = with_email.credentials
    assert (cred.slot, cred.placement, cred.name) == ("contact_email", "query", "mailto")
    # the slot is outside the fingerprint and the sanitized URL: no secret can reach evidence
    assert with_email.fingerprint() == without.fingerprint()
    assert "mailto" not in with_email.sanitized_url()


def test_search_request_sends_only_the_title() -> None:
    p = DataCiteProvider(FixtureTransport({}), CTX)
    q = _search_query('Say "hi" \\ there', author_surnames=("Smith",), year=2020)
    req = p.search_request(q)
    assert req.url == "https://api.datacite.org/dois"
    assert dict(req.params) == {"query": 'titles.title:"Say \\"hi\\" \\\\ there"', "page[size]": "10"}
    assert "Smith" not in req.sanitized_url() and "2020" not in req.sanitized_url()


def test_search_rows_override_and_arxiv_filter() -> None:
    ctx = ProviderContext(tool_version="0.1.0", search_rows=3)
    req = DataCiteProvider(FixtureTransport({}), ctx).search_request(_search_query("T"), arxiv_only=True)
    assert dict(req.params)["page[size]"] == "3"
    assert dict(req.params)["client-id"] == "arxiv.content"


# ----------------------------------------------------------------------------- privacy
def test_privacy_guard_refuses_arxiv_lookup_when_arxiv_is_not_allowed() -> None:
    inner = FixtureTransport({})
    policy = PrivacyPolicy(allowed_identifier_types=(IdentifierType.DOI,))
    p = DataCiteProvider(PrivacyGuardTransport(inner, policy), CTX)
    with pytest.raises(PrivacyViolation):
        p.lookup_by_id(_arxiv("1706.03762"))
    assert inner.calls == []  # nothing was sent


def test_privacy_guard_allows_arxiv_lookup_by_default() -> None:
    case = load_case(FIXTURES / "found_arxiv_id")
    p = DataCiteProvider(PrivacyGuardTransport(case.transport(), PrivacyPolicy()), CTX)
    assert p.lookup_by_id(_arxiv("hep-th/9711200")).result.outcome is Outcome.FOUND


def test_privacy_guard_refuses_search_when_searches_are_disabled() -> None:
    inner = FixtureTransport({})
    p = DataCiteProvider(PrivacyGuardTransport(inner, PrivacyPolicy(allow_search=False)), CTX)
    with pytest.raises(PrivacyViolation):
        p.search(_search_query("Attention Is All You Need"))
    assert inner.calls == []


# ----------------------------------------------------------------------------- unsupported
def test_unsupported_identifier_sends_nothing() -> None:
    inner = FixtureTransport({})
    call = DataCiteProvider(inner, CTX).lookup_by_id(Identifier(type=IdentifierType.PMID, value="123"))
    assert call.result.outcome is Outcome.UNAVAILABLE
    assert call.result.unavailable_reason is UnavailableReason.UNSUPPORTED
    assert call.evidence == () and inner.calls == []


def test_search_needs_a_search_query() -> None:
    q = OutboundQuery(provider="datacite", mode=RetrievalMode.IDENTIFIER_LOOKUP, identifier=_doi("10.1234/x"))
    call = DataCiteProvider(FixtureTransport({}), CTX).search(q)
    assert call.result.unavailable_reason is UnavailableReason.UNSUPPORTED and call.evidence == ()


# ----------------------------------------------------------------------------- recorded cases
def _run_case(name: str, *, arxiv_only: bool = False, base: Path = FIXTURES) -> ProviderCall:
    case = load_case(base / name)
    p = DataCiteProvider(case.transport(), CTX)
    q = case.queries[0]
    if case.call == "search":
        return p.search(q, arxiv_only=arxiv_only)
    assert q.identifier is not None
    return p.lookup_by_id(q.identifier)


def test_found_arxiv_doi_mapping() -> None:
    call = _run_case("found_arxiv_doi")
    (rec,) = call.result.records
    assert rec.provider_record_id == "10.48550/arxiv.1706.03762"
    assert rec.identifiers.arxiv == "1706.03762" and rec.identifiers.arxiv_version == 7
    assert rec.title == "Attention Is All You Need"
    assert [a.family for a in rec.authors][:3] == ["Vaswani", "Shazeer", "Parmar"]
    assert rec.issued is not None and rec.issued.year == 2017
    assert rec.year_set == (2017, 2023)
    assert rec.work_kind is WorkKind.PREPRINT and rec.provider_type == "Preprint"
    assert rec.publisher == "arXiv"
    (ev,) = call.evidence
    assert ev.http_status == 200 and ev.response_media_type == "application/json"
    assert rec.evidence.evidence_id == ev.evidence_id
    assert set(rec.evidence.json_paths) <= set(ev.json_paths_used)
    assert "$.data.attributes.titles[0].title" in ev.json_paths_used


def test_old_arxiv_text_record_is_a_preprint_with_published_version_relation() -> None:
    call = _run_case("found_arxiv_id")
    (rec,) = call.result.records
    assert rec.provider_type == "Text" and rec.work_kind is WorkKind.PREPRINT
    assert rec.identifiers.arxiv == "hep-th/9711200"
    (rel,) = rec.relations
    assert rel.type == "IsVersionOf"
    assert rel.target == _doi("10.1023/a:1026654312961")
    assert rel.evidence.evidence_id == call.evidence[0].evidence_id


def test_zenodo_version_relation_and_issued_date() -> None:
    (rec,) = _run_case("found_zenodo_version").result.records
    assert [(r.type, r.target.value) for r in rec.relations] == [("IsVersionOf", "10.5281/zenodo.25101381")]
    assert rec.identifiers.arxiv is None
    assert rec.issued is not None and rec.issued.month is not None


def test_not_found_rules() -> None:
    for name in ("not_found", "not_found_arxiv_id"):
        call = _run_case(name)
        assert call.result.outcome is Outcome.NOT_FOUND
        assert call.evidence[0].not_found_rule == NOT_FOUND_RULE
        assert call.evidence[0].http_status == 404


def test_search_found_maps_every_hit_with_its_own_paths() -> None:
    call = _run_case("search_found")
    records = call.result.records
    assert len(records) == 10
    assert len({r.provider_record_id for r in records}) == 10
    for i, rec in enumerate(records):
        assert all(p.startswith(f"$.data[{i}].") for p in rec.evidence.json_paths)
    assert all(r.evidence.evidence_id == call.evidence[0].evidence_id for r in records)


def test_search_empty_is_not_found_under_its_own_rule() -> None:
    call = _run_case("search_empty")
    assert call.result.outcome is Outcome.NOT_FOUND
    assert call.evidence[0].not_found_rule == SEARCH_EMPTY_RULE


def test_arxiv_only_search_fixture() -> None:
    call = _run_case("search_arxiv_only", arxiv_only=True, base=FIXTURES / "_extra")
    assert call.result.outcome is Outcome.FOUND
    dois = [r.identifiers.doi for r in call.result.records]
    assert len(dois) == 10
    assert all(d is not None and d.startswith("10.48550/arxiv.") for d in dois)
    assert all(r.work_kind is WorkKind.PREPRINT for r in call.result.records)
    assert all(r.identifiers.arxiv is not None for r in call.result.records)


# ----------------------------------------------------------------------------- failures
def test_404_without_jsonapi_404_error_is_unexpected() -> None:
    call = _lookup(_doi("10.5281/zenodo.1"), 404, {"errors": [{"status": "500", "title": "x"}]})
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE
    call = _lookup(_doi("10.5281/zenodo.1"), 404, b"Not Found", (("content-type", "text/plain"),))
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


@pytest.mark.parametrize("status", [400, 410, 418])
def test_other_4xx_is_unexpected_never_not_found(status: int) -> None:
    body = {"errors": [{"status": str(status), "title": "x"}]}
    call = _lookup(_doi("10.5281/zenodo.1"), status, body)
    assert call.result.outcome is Outcome.UNAVAILABLE
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


def test_record_for_another_doi_is_unexpected() -> None:
    call = _lookup(_doi("10.5281/zenodo.1"), 200, _resource("10.5281/zenodo.2", titles=[{"title": "T"}]))
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


@pytest.mark.parametrize(
    "body",
    [b"{not json", b"[]", b'{"data": []}', b'{"data": {"attributes": {}}}', b"\xff\xfe"],
    ids=["invalid", "array", "list-data", "no-doi", "bad-utf8"],
)
def test_malformed_bodies_are_unexpected(body: bytes) -> None:
    call = _lookup(_doi("10.5281/zenodo.1"), 200, body)
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE
    assert call.evidence[0].http_status == 200


def test_html_without_challenge_marker_is_unexpected_not_anti_bot() -> None:
    call = _lookup(
        _doi("10.5281/zenodo.1"),
        200,
        b"<html><body>maintenance</body></html>",
        (("content-type", "text/html"),),
    )
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


def test_search_with_a_malformed_hit_is_unexpected() -> None:
    q = _search_query("T")
    req = DataCiteProvider(FixtureTransport({}), CTX).search_request(q)
    body = json.dumps({"data": [{"id": "x", "attributes": {}}], "meta": {"total": 1}}).encode()
    call = DataCiteProvider(_answer(req, 200, body), CTX).search(q)
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


# ----------------------------------------------------------------------------- mapping details
def test_mapping_details() -> None:
    data = _resource(
        "10.5281/zenodo.9",
        titles=[
            {"title": "Alt", "titleType": "AlternativeTitle"},
            {"title": " Main\n title "},
            {"title": "Sub", "titleType": "Subtitle"},
            {"title": "Translated", "titleType": "TranslatedTitle"},
        ],
        creators=[
            {
                "name": "Doe, Jane",
                "nameType": "Personal",
                "givenName": "Jane",
                "familyName": "Doe",
                "nameIdentifiers": [
                    {
                        "nameIdentifier": "https://orcid.org/0000-0002-1825-0097",
                        "nameIdentifierScheme": "ORCID",
                    }
                ],
            },
            {"name": "Smith, John"},
            {"name": "CERN, Geneva", "nameType": "Organizational"},
            {"name": ""},
        ],
        publisher={"name": "Zenodo"},
        publicationYear="2021",
        dates=[{"date": "2020-05", "dateType": "Created"}, {"date": "2021-03-04", "dateType": "Issued"}],
        container={
            "type": "Journal",
            "title": "J. Test",
            "volume": "4",
            "issue": "2",
            "firstPage": "10",
            "lastPage": "20",
        },
        types={"resourceTypeGeneral": "JournalArticle"},
        relatedIdentifiers=[
            {"relationType": "Cites", "relatedIdentifier": "10.1234/cited", "relatedIdentifierType": "DOI"},
            {
                "relationType": "IsVersionOf",
                "relatedIdentifier": "https://doi.org/10.5555/B",
                "relatedIdentifierType": "DOI",
            },
            {"relationType": "HasVersion", "relatedIdentifier": "10.5555/a", "relatedIdentifierType": "DOI"},
            {"relationType": "IsVersionOf", "relatedIdentifier": "10.5555/b", "relatedIdentifierType": "DOI"},
            {
                "relationType": "IsIdenticalTo",
                "relatedIdentifier": "arXiv:1706.03762v2",
                "relatedIdentifierType": "arXiv",
            },
            {"relationType": "IsVersionOf", "relatedIdentifier": "not a doi", "relatedIdentifierType": "DOI"},
            {
                "relationType": "IsVersionOf",
                "relatedIdentifier": "https://x.org",
                "relatedIdentifierType": "URL",
            },
        ],
    )["data"]
    rec, paths = map_record(data, "$.data", "a" * 64)
    assert rec.title == "Main title" and rec.subtitle == "Sub"
    assert rec.alternate_titles == ("Alt", "Translated")
    jane, john, cern = rec.authors
    assert (jane.family, jane.given, jane.orcid) == ("Doe", "Jane", "0000-0002-1825-0097")
    assert (john.family, john.given) == ("Smith", "John")
    assert cern.literal == "CERN, Geneva" and cern.family is None
    assert rec.publisher == "Zenodo"
    assert rec.issued is not None and (rec.issued.year, rec.issued.month, rec.issued.day) == (2021, 3, 4)
    assert rec.year_set == (2020, 2021)
    assert (rec.container_title, rec.volume, rec.issue, rec.pages) == ("J. Test", "4", "2", "10-20")
    assert rec.work_kind is WorkKind.JOURNAL_ARTICLE
    assert [(r.type, r.target.type.value, r.target.value) for r in rec.relations] == [
        ("HasVersion", "doi", "10.5555/a"),
        ("IsIdenticalTo", "arxiv", "1706.03762"),
        ("IsVersionOf", "doi", "10.5555/b"),
    ]
    assert list(paths) == sorted(paths)
    assert "$.data.attributes.relatedIdentifiers[0]" not in paths  # 'Cites' is not read


@pytest.mark.parametrize(
    ("general", "doi", "has_arxiv", "expected"),
    [
        ("Preprint", "10.1234/x", False, WorkKind.PREPRINT),
        ("Text", "10.48550/arxiv.1", False, WorkKind.PREPRINT),
        ("Text", "10.1234/x", True, WorkKind.PREPRINT),
        ("Text", "10.1234/x", False, WorkKind.OTHER),
        ("JournalArticle", "10.1234/x", False, WorkKind.JOURNAL_ARTICLE),
        ("ConferencePaper", "10.1234/x", False, WorkKind.PROCEEDINGS_ARTICLE),
        ("Book", "10.1234/x", False, WorkKind.BOOK),
        ("BookChapter", "10.1234/x", False, WorkKind.BOOK_CHAPTER),
        ("Dissertation", "10.1234/x", False, WorkKind.THESIS),
        ("Report", "10.1234/x", False, WorkKind.REPORT),
        ("Dataset", "10.1234/x", False, WorkKind.DATASET),
        ("Software", "10.1234/x", False, WorkKind.SOFTWARE),
        ("ComputationalNotebook", "10.1234/x", False, WorkKind.SOFTWARE),
        ("Standard", "10.1234/x", False, WorkKind.STANDARD),
        ("Audiovisual", "10.1234/x", False, WorkKind.OTHER),
        (None, "10.1234/x", False, WorkKind.OTHER),
    ],
)
def test_work_kind_table(general: str | None, doi: str, has_arxiv: bool, expected: WorkKind) -> None:
    assert work_kind(general, doi, has_arxiv) is expected


def test_relations_are_deduplicated_and_sorted_whatever_the_server_order() -> None:
    rels = [
        {"relationType": "IsVersionOf", "relatedIdentifier": "10.5555/b", "relatedIdentifierType": "DOI"},
        {"relationType": "HasVersion", "relatedIdentifier": "10.5555/a", "relatedIdentifierType": "DOI"},
    ]
    a, _ = map_record(_resource("10.1234/x", relatedIdentifiers=rels)["data"], "$.data", "a" * 64)
    b, _ = map_record(
        _resource("10.1234/x", relatedIdentifiers=rels[::-1] + rels)["data"], "$.data", "a" * 64
    )
    assert (
        [r.target.value for r in a.relations]
        == [r.target.value for r in b.relations]
        == ["10.5555/a", "10.5555/b"]
    )


# ----------------------------------------------------------------------------- integration
def test_evidence_points_at_the_recorded_exchange_through_the_stack() -> None:
    """Memo(PrivacyGuard(Recording(fixtures))): evidence cites the snapshot's exchange."""
    for case in load_cases(FIXTURES):
        sink = SnapshotBuilder()
        stack = MemoTransport(
            PrivacyGuardTransport(RecordingTransport(case.transport(), sink), PrivacyPolicy())
        )
        p = DataCiteProvider(stack, CTX)
        q = case.queries[0]
        if case.call == "search":
            call = p.search(q)
        else:
            assert q.identifier is not None
            call = p.lookup_by_id(q.identifier)
        for ev in call.evidence:
            assert ev.request_fingerprint is not None
            exchange = sink.exchange(ev.request_fingerprint)
            assert exchange is not None, case.name
            assert ev.exchange_id == exchange.exchange_id, case.name
            if ev.http_status is not None:
                assert sink.blob(exchange.body_sha256 or "") is not None
