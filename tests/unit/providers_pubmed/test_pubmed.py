"""Behaviour of the PubMed provider beyond the conformance suite.

Live-recorded fixtures cover the real shapes; hand-made bodies below cover the rules the
recordings cannot show on their own (credential and ``tool`` placement, uid echo, error
texts, author roles, NLM helper functions).
"""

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
    RetrievalMode,
    UnavailableReason,
    UpdateType,
    WorkKind,
)
from citeproof.model.identifiers import Identifier
from citeproof.model.provider import OutboundQuery, PrivacyPolicy
from citeproof.model.record import DateParts
from citeproof.providers.base import ProviderContext
from citeproof.providers.pubmed import (
    ESUMMARY_URL,
    NOT_FOUND_RULE,
    PubMedProvider,
    nlm_backward_relation,
    nlm_title,
    nlm_update_type,
    nlm_work_kind,
    notice_doi,
    parse_nlm_date,
    person_from_medline,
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
FIXTURES = REPO / "tests" / "fixtures" / "http" / "pubmed"
CTX = ProviderContext(tool_version="0.1.0.dev0")
JSON = (("content-type", "application/json; charset=UTF-8"),)


def pmid(value: str) -> Identifier:
    return Identifier(type=IdentifierType.PMID, value=value)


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


def run(value: str, status: int, body: Any, headers: tuple[tuple[str, str], ...] = JSON) -> Any:
    provider = PubMedProvider(FixtureTransport({}), CTX)
    request = provider.lookup_request(pmid(value))
    assert request is not None
    transport = FixtureTransport({request.fingerprint(): response(request, status, body, headers)})
    return PubMedProvider(transport, CTX).lookup_by_id(pmid(value))


def summary(uid: str, **fields: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {"uid": uid, "title": "A title.", "pubdate": "2020 Jun", "doctype": "citation"}
    doc.update(fields)
    return {"header": {"type": "esummary", "version": "0.3"}, "result": {"uids": [uid], uid: doc}}


def fixture_call(name: str) -> Any:
    case = load_case(FIXTURES / name)
    return PubMedProvider(case.transport(), CTX).lookup_by_id(case.queries[0].identifier)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- capabilities
def test_capabilities_identifier_registry_for_pmids_only() -> None:
    caps = PubMedProvider(FixtureTransport({}), CTX).capabilities()
    assert caps.role is ProviderRole.ID_REGISTRY
    assert caps.lookup_id_types == (IdentifierType.PMID,)
    assert not caps.supports_search and caps.max_batch == 1
    assert caps.batch_absence_means == "unknown"
    assert caps.key_requirement == "optional"
    assert caps.rate_limit.min_interval_ms == 400
    assert [r.header for r in caps.rate_limit.header_rules] == ["x-ratelimit-remaining"]
    keyed = PubMedProvider(FixtureTransport({}), CTX.model_copy(update={"has_api_key": True}))
    assert keyed.capabilities().rate_limit.min_interval_ms == 120


# --------------------------------------------------------------------------- requests
def test_default_request_sends_no_tool_email_or_key() -> None:
    request = PubMedProvider(FixtureTransport({}), CTX).lookup_request(pmid("9500320"))
    assert request is not None
    assert request.url == ESUMMARY_URL
    assert dict(request.params) == {"db": "pubmed", "id": "9500320", "retmode": "json"}
    assert request.credentials == ()
    assert request.queries[0].identifier == pmid("9500320")


def test_tool_and_email_only_with_a_configured_contact_email() -> None:
    ctx = CTX.model_copy(update={"has_contact_email": True})
    request = PubMedProvider(FixtureTransport({}), ctx).lookup_request(pmid("9500320"))
    assert request is not None
    assert "tool" not in dict(request.params)
    assert [(c.slot, c.placement, c.name, c.template) for c in request.credentials] == [
        ("contact_email", "query", "email", "{value}"),
        ("contact_email", "query", "tool", "CiteProof"),
    ]
    assert [c.carries_secret for c in request.credentials] == [True, False]
    assert "email" not in request.sanitized_url() and "tool" not in request.sanitized_url()
    # the evidence of a lookup does not depend on a configured email
    plain = PubMedProvider(FixtureTransport({}), CTX).lookup_request(pmid("9500320"))
    assert plain is not None
    assert plain.fingerprint() == request.fingerprint()
    assert plain.sanitized_url() == request.sanitized_url()


def test_api_key_is_a_credential_slot_outside_the_fingerprint() -> None:
    plain = PubMedProvider(FixtureTransport({}), CTX).lookup_request(pmid("1"))
    keyed = PubMedProvider(FixtureTransport({}), CTX.model_copy(update={"has_api_key": True})).lookup_request(
        pmid("1")
    )
    assert plain is not None and keyed is not None
    assert [(c.slot, c.name) for c in keyed.credentials] == [("api_key", "api_key")]
    assert keyed.fingerprint() == plain.fingerprint()
    assert "api_key" not in keyed.sanitized_url()


def test_unsupported_identifiers_and_search_send_nothing() -> None:
    transport = FixtureTransport({})
    provider = PubMedProvider(transport, CTX)
    call = provider.lookup_by_id(Identifier(type=IdentifierType.DOI, value="10.1016/s0140-6736(97)11096-0"))
    assert call.result.outcome is Outcome.UNAVAILABLE
    assert call.result.unavailable_reason is UnavailableReason.UNSUPPORTED
    assert call.evidence == ()
    query = OutboundQuery(
        provider="pubmed", mode=RetrievalMode.SEARCH, title="A title", title_confidence=Confidence.HIGH
    )
    assert provider.search(query).result.unavailable_reason is UnavailableReason.UNSUPPORTED
    assert transport.calls == []


def test_privacy_guard_refuses_pmids_when_the_user_restricts_them() -> None:
    policy = PrivacyPolicy(allowed_identifier_types=(IdentifierType.DOI,))
    guarded = PrivacyGuardTransport(FixtureTransport({}), policy)
    with pytest.raises(PrivacyViolation):
        PubMedProvider(guarded, CTX).lookup_by_id(pmid("9500320"))


def test_relation_mode_is_recorded_in_the_query() -> None:
    request = PubMedProvider(FixtureTransport({}), CTX).lookup_request(
        pmid("9500320"), mode=RetrievalMode.RELATION
    )
    assert request is not None and request.queries[0].mode is RetrievalMode.RELATION


def test_lookup_batch_is_sequential_in_input_order() -> None:
    provider = PubMedProvider(FixtureTransport({}), CTX)
    calls = provider.lookup_batch((pmid("2"), pmid("1")))
    assert [c.result.query.identifier for c in calls] == [pmid("2"), pmid("1")]
    assert all(c.result.unavailable_reason is UnavailableReason.NOT_IN_SNAPSHOT for c in calls)


# --------------------------------------------------------------------------- recorded mapping
def test_found_maps_the_retracted_article_with_its_notices() -> None:
    call = fixture_call("found")
    assert call.result.outcome is Outcome.FOUND
    (rec,) = call.result.records
    assert rec.provider_record_id == "9500320"
    assert rec.identifiers.pmid == "9500320"
    assert rec.identifiers.doi == "10.1016/s0140-6736(97)11096-0"
    assert rec.identifiers.issn == ("0140-6736",)
    assert rec.title == (
        "Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and pervasive developmental "
        "disorder in children"
    )
    assert len(rec.authors) == 13
    assert (rec.authors[0].family, rec.authors[0].given) == ("Wakefield", "A J")
    assert rec.authors[-1].family == "Walker-Smith"
    assert rec.issued == DateParts(year=1998, month=2, day=28)
    assert (rec.container_title, rec.short_container_titles) == ("Lancet (London, England)", ("Lancet",))
    assert (rec.volume, rec.issue, rec.pages) == ("351", "9103", "637-41")
    assert rec.work_kind is WorkKind.JOURNAL_ARTICLE
    assert rec.flags == ("pubtype:retracted_publication",)
    notices = [(u.type, u.notice_doi, u.record_id, u.source) for u in rec.updates]
    assert notices == [
        (UpdateType.EXPRESSION_OF_CONCERN, "10.1097/meg.0b013e328349d184", "21971344", "pubmed"),
        (UpdateType.RETRACTION, "10.1016/s0140-6736(04)15715-2", "15016483", "pubmed"),
        (UpdateType.RETRACTION, "10.1016/s0140-6736(10)60175-4", "20137807", "pubmed"),
    ]
    assert rec.relations == ()  # "Comment in" links are neither notices nor relations
    (ev,) = call.evidence
    for update in rec.updates:
        assert update.evidence.evidence_id == ev.evidence_id
        (path,) = update.evidence.json_paths
        assert path.startswith("$.result.9500320.references[")
    assert "$.result.9500320.pubtype[*]" in ev.json_paths_used
    assert "$.result.9500320.references[22].reftype" in ev.json_paths_used
    assert not any(p.startswith("$.result.9500320.references[0].") for p in ev.json_paths_used)


def test_found_notice_is_a_notice_with_a_backward_relation() -> None:
    (rec,) = fixture_call("found_notice").result.records
    assert rec.work_kind is WorkKind.NOTICE
    assert rec.flags == ("pubtype:retraction_notice",)
    assert [(r.type, r.target) for r in rec.relations] == [("Retraction of", pmid("9500320"))]
    assert rec.updates == ()
    assert rec.title == "Retraction of an interpretation"


def test_found_pmc_reads_doi_and_pmcid_from_articleids() -> None:
    (rec,) = fixture_call("found_pmc").result.records
    assert rec.identifiers.pmid == "32450107"
    assert rec.identifiers.pmcid == "PMC7255293"
    assert rec.identifiers.doi == "10.1016/s0140-6736(20)31180-6"
    assert {u.type for u in rec.updates} >= {UpdateType.RETRACTION, UpdateType.ERRATUM}


def test_not_found_cites_the_documented_rule_and_paths() -> None:
    call = fixture_call("not_found")
    assert call.result.outcome is Outcome.NOT_FOUND
    (ev,) = call.evidence
    assert ev.not_found_rule == NOT_FOUND_RULE == "pubmed.esummary_uid_error@1"
    assert ev.json_paths_used == ("$.result.99999999.error", "$.result.99999999.uid")


# --------------------------------------------------------------------------- hand-made bodies
@pytest.mark.parametrize(
    ("status", "body", "headers"),
    [
        (200, {"header": {}, "result": {"uids": ["1"], "1": {"uid": "2", "title": "x"}}}, JSON),
        (200, {"header": {}, "result": {"uids": []}}, JSON),
        (200, {"header": {}, "result": {"uids": "1", "1": {"uid": "1", "title": "x"}}}, JSON),
        (
            200,
            {
                "result": {
                    "uids": ["1"],
                    "1": {"uid": "1", "error": "cannot get document summary", "title": "x"},
                }
            },
            JSON,
        ),
        (200, {"result": {"uids": ["1"], "1": {"uid": "1"}}}, JSON),
        (
            200,
            {"result": {"uids": ["1"], "1": {"uid": "1", "title": "x", "articleids": [{"idtype": 3}]}}},
            JSON,
        ),
        (
            200,
            {"result": {"uids": ["1"], "1": {"uid": "1", "title": "x", "references": [{"reftype": 7}]}}},
            JSON,
        ),
        (200, b"{not json", JSON),
        (200, b"<eSummaryResult/>", (("content-type", "text/xml"),)),
        (404, {"error": "not found"}, JSON),
        (400, b"<html><body>Bad Request</body></html>", (("content-type", "text/html"),)),
    ],
)
def test_unexpected_shapes_are_never_found_or_not_found(
    status: int, body: Any, headers: tuple[tuple[str, str], ...]
) -> None:
    call = run("1", status, body, headers)
    assert call.result.outcome is Outcome.UNAVAILABLE
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE
    assert all(e.not_found_rule is None for e in call.evidence)


def test_editors_are_not_authors_and_collective_names_stay_literal() -> None:
    authors = [
        {"name": "Smith JA Jr", "authtype": "Author"},
        {"name": "COVID-19 Study Group", "authtype": "CollectiveName"},
        {"name": "Doe J", "authtype": "Editor"},
    ]
    (rec,) = run("7", 200, summary("7", authors=authors)).result.records
    assert [(p.family, p.given, p.suffix, p.literal) for p in rec.authors] == [
        ("Smith", "J A", "Jr", None),
        (None, None, None, "COVID-19 Study Group"),
    ]


def test_vernacular_title_epub_year_and_book_kind() -> None:
    body = summary(
        "8",
        title="[Diagnosis of measles].",
        vernaculartitle="Diagnose der Masern.",
        pubdate="2019 Winter",
        epubdate="2018 Dec 24",
        doctype="book",
        booktitle="Measles handbook",
        publishername="NLM Press",
        pubtype=["Book"],
        essn="1474-547X",
    )
    (rec,) = run("8", 200, body).result.records
    assert rec.title == "Diagnosis of measles"
    assert rec.alternate_titles == ("Diagnose der Masern",)
    assert rec.issued == DateParts(year=2019)
    assert rec.year_set == (2018, 2019)
    assert rec.work_kind is WorkKind.BOOK
    assert (rec.container_title, rec.publisher) == ("Measles handbook", "NLM Press")
    assert rec.identifiers.issn == ("1474-547X",)


def test_two_calls_are_byte_identical() -> None:
    body = summary("9", references=[{"refsource": "J. doi: 10.1234/x.", "reftype": "Erratum in", "pmid": 10}])
    a, b = run("9", 200, body), run("9", 200, body)
    assert a.model_dump_json() == b.model_dump_json()
    (rec,) = a.result.records
    assert [(u.type, u.notice_doi, u.record_id) for u in rec.updates] == [
        (UpdateType.ERRATUM, "10.1234/x", "10")
    ]


# --------------------------------------------------------------------------- NLM helpers
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1998 Feb 28", DateParts(year=1998, month=2, day=28)),
        ("2020 Jun", DateParts(year=2020, month=6)),
        ("2020", DateParts(year=2020)),
        ("2019 Winter", DateParts(year=2019)),
        ("2020 Jan-Feb", DateParts(year=2020)),
        ("2020 Jun 1-15", DateParts(year=2020)),
        ("2020-05-22", DateParts(year=2020, month=5, day=22)),
        ("2020 Foo 3", DateParts(year=2020)),
        ("2020-13", DateParts(year=2020)),
        ("", None),
        (None, None),
        ("Spring 2020", None),
        ("20201", None),
    ],
)
def test_parse_nlm_date(text: str | None, expected: DateParts | None) -> None:
    assert parse_nlm_date(text) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("A title.", "A title"),
        ("A question?", "A question?"),
        ("Wait for it...", "Wait for it..."),
        ("[Translated title].", "Translated title"),
        ("[Part] of a title.", "[Part] of a title"),
        ("  spaced   title. ", "spaced title"),
        ("", None),
        (None, None),
        (".", None),
    ],
)
def test_nlm_title(raw: str | None, expected: str | None) -> None:
    assert nlm_title(raw) == expected


def test_person_from_medline() -> None:
    p = person_from_medline("van der Berg JH")
    assert p is not None and (p.family, p.given) == ("van der Berg", "J H")
    single = person_from_medline("Aristotle")
    assert single is not None and single.family == "Aristotle"
    odd = person_from_medline("Mehra Mandeep")
    assert odd is not None and odd.literal == "Mehra Mandeep"
    assert person_from_medline("  ") is None
    assert person_from_medline(None) is None


@pytest.mark.parametrize(
    ("pubtypes", "doctype", "kind", "flags"),
    [
        (
            ["Journal Article", "Retracted Publication"],
            "citation",
            WorkKind.JOURNAL_ARTICLE,
            ("pubtype:retracted_publication",),
        ),
        (
            ["Journal Article", "Retraction Notice"],
            "citation",
            WorkKind.NOTICE,
            ("pubtype:retraction_notice",),
        ),
        (["Retraction of Publication"], None, WorkKind.NOTICE, ("pubtype:retraction_notice",)),
        (["Published Erratum"], "citation", WorkKind.NOTICE, ("pubtype:published_erratum",)),
        (["Expression of Concern"], "citation", WorkKind.NOTICE, ("pubtype:expression_of_concern",)),
        (["Preprint"], "citation", WorkKind.PREPRINT, ()),
        (["Book"], "book", WorkKind.BOOK, ()),
        ([], "chapter", WorkKind.BOOK_CHAPTER, ()),
        (["Dataset"], None, WorkKind.DATASET, ()),
        (["research-article"], None, WorkKind.JOURNAL_ARTICLE, ()),
        (["Editorial"], None, WorkKind.UNKNOWN, ()),
        ([], None, WorkKind.UNKNOWN, ()),
    ],
)
def test_nlm_work_kind(
    pubtypes: list[str], doctype: str | None, kind: WorkKind, flags: tuple[str, ...]
) -> None:
    assert nlm_work_kind(pubtypes, doctype) == (kind, flags)


def test_link_vocabulary() -> None:
    assert nlm_update_type("Retraction in") is UpdateType.RETRACTION
    assert nlm_update_type("Partial  retraction in") is UpdateType.PARTIAL_RETRACTION
    assert nlm_update_type("Expression of concern in") is UpdateType.EXPRESSION_OF_CONCERN
    assert nlm_update_type("Erratum in") is UpdateType.ERRATUM
    assert nlm_update_type("Corrected and republished in") is UpdateType.CORRECTION
    assert nlm_update_type("Comment in") is None
    assert nlm_update_type("Retraction of") is None
    assert nlm_update_type(None) is None
    assert nlm_backward_relation("Retraction of")
    assert nlm_backward_relation("Erratum for")
    assert not nlm_backward_relation("Comment on")
    assert not nlm_backward_relation(None)


def test_notice_doi_needs_exactly_one_doi() -> None:
    assert notice_doi("Lancet. 2010;375:445. doi: 10.1016/S0140-6736(10)60175-4.") == (
        "10.1016/s0140-6736(10)60175-4"
    )
    assert notice_doi("Lancet. 1998;351:905; author reply 908-9.") is None
    assert notice_doi("doi: 10.1234/a. doi: 10.1234/b.") is None
    assert notice_doi(None) is None
