"""Crossref provider : request shapes, mapping goldens and tri-state edge cases."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from citeproof.model.base import canonical_dumps
from citeproof.model.enums import (
    Confidence,
    IdentifierType,
    Outcome,
    ProviderRole,
    QueryField,
    RetrievalMode,
    UnavailableReason,
    UpdateType,
    WorkKind,
)
from citeproof.model.identifiers import Identifier
from citeproof.model.provider import OutboundQuery, PrivacyPolicy
from citeproof.model.snapshot import is_allowed_response_header
from citeproof.providers.base import ProviderCall, ProviderContext
from citeproof.providers.crossref import (
    FRAGMENT_FLAG,
    LOOKUP_NOT_FOUND_RULE,
    SEARCH_NOT_FOUND_RULE,
    SELECT_FIELDS,
    SERIES_CONTAINER_FLAG,
    CrossrefProvider,
    bibliographic_query,
    crossref_work_kind,
    encode_doi_path,
    update_type,
)
from citeproof.providers.transport import (
    FIXTURE_TIME,
    FixtureTransport,
    HttpRequest,
    HttpResponse,
    PrivacyGuardTransport,
)
from tests.support.golden import assert_golden
from tests.support.http_fixtures import FixtureCase, StrictFixtureTransport, load_cases
from tests.support.provider_conformance import invoke

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "http" / "crossref"
GOLDEN = Path(__file__).resolve().parent / "golden"
CASES = {c.name: c for c in load_cases(FIXTURES)}
CTX = ProviderContext(tool_version="0.1.0")


def _provider(transport: Any = None, ctx: ProviderContext = CTX) -> CrossrefProvider:
    return CrossrefProvider(transport if transport is not None else StrictFixtureTransport(()), ctx)


def _doi_query(doi: str) -> OutboundQuery:
    return OutboundQuery(
        provider="crossref",
        mode=RetrievalMode.IDENTIFIER_LOOKUP,
        identifier=Identifier(type=IdentifierType.DOI, value=doi),
    )


def _search_query(title: str, surnames: tuple[str, ...] = (), year: int | None = None) -> OutboundQuery:
    return OutboundQuery(
        provider="crossref",
        mode=RetrievalMode.SEARCH,
        title=title,
        title_confidence=Confidence.EXACT,
        author_surnames=surnames,
        year=year,
    )


def _answer(
    request: HttpRequest, status: int, body: bytes | dict[str, Any], ctype: str = "application/json"
) -> FixtureTransport:
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    resp = HttpResponse(
        request_fingerprint=request.fingerprint(),
        status=status,
        headers=(("content-type", ctype),) if ctype else (),
        body=data,
        retrieved_at=FIXTURE_TIME,
    )
    return FixtureTransport({request.fingerprint(): resp})


def _lookup_with(
    doi: str, status: int, body: bytes | dict[str, Any], ctype: str = "application/json"
) -> ProviderCall:
    req = _provider().lookup_request(_doi_query(doi))
    provider = _provider(_answer(req, status, body, ctype))
    return provider.lookup_by_id(Identifier(type=IdentifierType.DOI, value=doi))


def _work(**fields: Any) -> dict[str, Any]:
    msg: dict[str, Any] = {"DOI": "10.1234/abc", "type": "journal-article", "title": ["A title"]}
    msg.update(fields)
    return {"status": "ok", "message-type": "work", "message-version": "1.0.0", "message": msg}


# ----------------------------------------------------------------------------- goldens
@pytest.mark.parametrize("case", sorted(CASES), ids=sorted(CASES))
def test_mapping_golden(case: str) -> None:
    """Each recorded case maps to the committed canonical JSON (records, evidence, outcome)."""
    run = invoke(_provider_factory, CASES[case])
    assert_golden(run.canonical(), GOLDEN / f"{case}.json")


def _provider_factory(transport: Any) -> CrossrefProvider:
    return _provider(transport)


@pytest.mark.parametrize("case", sorted(CASES), ids=sorted(CASES))
def test_rebuilt_request_has_recorded_fingerprint(case: str) -> None:
    fc: FixtureCase = CASES[case]
    recorded = fc.exchanges[0].recorded
    query = fc.queries[0]
    p = _provider()
    rebuilt = p.search_request(query) if query.mode is RetrievalMode.SEARCH else p.lookup_request(query)
    assert rebuilt.fingerprint() == recorded.request_fingerprint
    assert rebuilt.sanitized_url() == recorded.sanitized_url


# ----------------------------------------------------------------------------- requests
def test_bibliographic_query_uses_title_surnames_year_only() -> None:
    q = _search_query("Deep  Residual Learning", ("He", "Zhang"), 2016)
    assert bibliographic_query(q) == "Deep Residual Learning He Zhang 2016"
    assert bibliographic_query(_search_query("Only a title")) == "Only a title"


def test_search_request_shape() -> None:
    q = _search_query("Attention Is All You Need", ("Vaswani",), 2017)
    req = _provider().search_request(q)
    assert req.url == "https://api.crossref.org/works"
    assert dict(req.params) == {
        "query.bibliographic": "Attention Is All You Need Vaswani 2017",
        "rows": "10",
        "select": ",".join(SELECT_FIELDS),
    }
    assert req.queries == (q,)
    assert not req.credentials
    # nothing beyond title, surnames and year leaves the machine
    assert q.fields_sent == (QueryField.TITLE, QueryField.AUTHOR_SURNAMES, QueryField.YEAR)
    assert not any(k.startswith("filter") for k, _ in req.params)


def test_search_rows_from_context() -> None:
    p = _provider(ctx=ProviderContext(tool_version="0.1.0", search_rows=5, timeout_s=7))
    req = p.search_request(_search_query("A title"))
    assert dict(req.params)["rows"] == "5"
    assert req.timeout_s == 7


def test_select_fields_cover_mapping_and_exclude_unselectable() -> None:
    assert "subtype" not in SELECT_FIELDS  # not selectable on list routes (docs/research/02 section 3.4)
    assert len(set(SELECT_FIELDS)) == len(SELECT_FIELDS)
    for needed in ("DOI", "title", "author", "issued", "updated-by", "update-to", "relation", "type"):
        assert needed in SELECT_FIELDS


@pytest.mark.parametrize(
    ("doi", "path"),
    [
        ("10.1016/s0140-6736(97)11096-0", "10.1016/s0140-6736(97)11096-0"),
        ("10.1002/x;2-k", "10.1002/x%3B2-k"),
        ("10.1000/a#b?c", "10.1000/a%23b%3Fc"),
        ("10.1000/a<b>", "10.1000/a%3Cb%3E"),
        ("10.1000/a%b", "10.1000/a%25b"),
        ("10.1000/a,b", "10.1000/a%2Cb"),
        ("10.1000/café", "10.1000/caf%C3%A9"),
    ],
)
def test_doi_path_encoding(doi: str, path: str) -> None:
    assert encode_doi_path(doi) == path
    req = _provider().lookup_request(_doi_query(doi))
    assert req.url == f"https://api.crossref.org/works/{path}"  # valid: no query/fragment


def test_credentials_only_when_configured_and_outside_fingerprint() -> None:
    q = _doi_query("10.1109/cvpr.2016.90")
    plain = _provider().lookup_request(q)
    email = _provider(ctx=ProviderContext(tool_version="0.1.0", has_contact_email=True)).lookup_request(q)
    keyed = _provider(ctx=ProviderContext(tool_version="0.1.0", has_api_key=True)).lookup_request(q)
    assert plain.credentials == ()
    assert [(c.slot, c.placement, c.name) for c in email.credentials] == [
        ("contact_email", "query", "mailto")
    ]
    assert [(c.slot, c.placement, c.name, c.template) for c in keyed.credentials] == [
        ("api_key", "header", "crossref-api-key", "Bearer {value}")
    ]
    assert plain.fingerprint() == email.fingerprint() == keyed.fingerprint()
    assert "mailto" not in email.sanitized_url()


def test_capabilities_public_vs_polite_pacing() -> None:
    public = _provider().capabilities()
    polite = _provider(ctx=ProviderContext(tool_version="0.1.0", has_contact_email=True)).capabilities()
    assert public.role is ProviderRole.SEARCH_REGISTRY and public.supports_search
    assert public.search_fields == (QueryField.TITLE, QueryField.AUTHOR_SURNAMES, QueryField.YEAR)
    assert (public.rate_limit.min_interval_ms, public.rate_limit.search_min_interval_ms) == (200, 1000)
    assert public.rate_limit.max_concurrency == 1
    # polite pool only with a configured email: faster but below 10/s single, 3/s list
    assert polite.rate_limit.min_interval_ms >= 100
    assert (polite.rate_limit.search_min_interval_ms or 0) >= 334
    assert polite.rate_limit.min_interval_ms < public.rate_limit.min_interval_ms
    assert polite.rate_limit.max_concurrency <= 3
    assert public.max_batch == 1 and public.batch_absence_means == "unknown"
    assert public.lookup_id_types == (IdentifierType.DOI,)
    assert public.key_requirement == "optional"
    assert public.provides_relations and public.provides_retractions
    assert all(is_allowed_response_header(r.header) for r in public.rate_limit.header_rules)
    assert {r.header for r in public.rate_limit.header_rules} == {
        "x-concurrency-limit",
        "x-rate-limit-interval",
        "x-rate-limit-limit",
    }


def test_privacy_guard_accepts_default_policy_requests() -> None:
    """Every request the provider builds passes the default privacy policy (DOI, title...)."""
    for case in CASES.values():
        req = case.exchanges[0].recorded.request
        for q in req.queries:
            assert PrivacyPolicy().violations(q) == ()
    guard = PrivacyGuardTransport(CASES["found_retracted"].transport(), PrivacyPolicy())
    call = _provider(guard).lookup_by_id(
        Identifier(type=IdentifierType.DOI, value="10.1016/s0140-6736(97)11096-0")
    )
    assert call.result.outcome is Outcome.FOUND


# ----------------------------------------------------------------------------- unsupported input
def test_non_doi_identifier_is_unsupported_without_request() -> None:
    transport = FixtureTransport({})
    call = _provider(transport).lookup_by_id(Identifier(type=IdentifierType.ARXIV, value="1706.03762"))
    assert call.result.outcome is Outcome.UNAVAILABLE
    assert call.result.unavailable_reason is UnavailableReason.UNSUPPORTED
    assert call.evidence == () and transport.calls == []


def test_search_with_lookup_query_is_unsupported() -> None:
    transport = FixtureTransport({})
    call = _provider(transport).search(_doi_query("10.1234/abc"))
    assert call.result.unavailable_reason is UnavailableReason.UNSUPPORTED
    assert transport.calls == []


def test_search_for_another_provider_is_a_programming_error() -> None:
    q = OutboundQuery(
        provider="openalex", mode=RetrievalMode.SEARCH, title="x", title_confidence=Confidence.EXACT
    )
    with pytest.raises(ValueError, match="openalex"):
        _provider().search(q)


# ----------------------------------------------------------------------------- recorded mapping
def _record(case: str, index: int = 0) -> Any:
    run = invoke(_provider_factory, CASES[case])
    return run.calls[0].result.records[index]


def test_retracted_work_updates() -> None:
    rec = _record("found_retracted")
    assert rec.provider_record_id == "10.1016/s0140-6736(97)11096-0"
    assert rec.title is not None and rec.title.startswith("RETRACTED:")  # kept as reported
    assert rec.work_kind is WorkKind.JOURNAL_ARTICLE
    assert rec.identifiers.issn == ("0140-6736",)
    assert rec.issued is not None and rec.issued.year == 1998
    assert 1998 in rec.year_set
    assert rec.pages == "637-641" and rec.volume == "351" and rec.issue == "9103"
    assert [(u.type, u.notice_doi, u.source, u.record_id) for u in rec.updates] == [
        (UpdateType.CORRECTION, "10.1016/s0140-6736(04)15715-2", "retraction-watch", "17269"),
        (UpdateType.RETRACTION, "10.1016/s0140-6736(10)60175-4", "retraction-watch", "4036"),
    ]
    assert all(u.evidence.json_paths == ("$.message['updated-by']",) for u in rec.updates)
    assert rec.updates[1].date is not None and rec.updates[1].date.year == 2010
    assert rec.authors[0].family == "Wakefield"


def test_notice_record_kind_and_update_to_relation() -> None:
    rec = _record("found_notice")
    assert rec.work_kind is WorkKind.NOTICE
    assert [(r.type, r.target.value) for r in rec.relations] == [
        ("update-to:retraction", "10.1016/s0140-6736(97)11096-0")
    ]
    assert rec.updates == ()


def test_preprint_relation() -> None:
    rec = _record("found_preprint")
    assert rec.work_kind is WorkKind.PREPRINT
    assert rec.provider_type == "posted-content"
    assert [(r.type, r.target.type, r.target.value) for r in rec.relations] == [
        ("is-preprint-of", IdentifierType.DOI, "10.1364/oe.572415")
    ]


def test_proceedings_record() -> None:
    rec = _record("found_proceedings")
    assert rec.work_kind is WorkKind.PROCEEDINGS_ARTICLE
    assert [a.family for a in rec.authors] == ["He", "Zhang", "Ren", "Sun"]
    assert rec.title == "Deep Residual Learning for Image Recognition"


def test_search_records_in_rank_order_with_items_paths() -> None:
    run = invoke(_provider_factory, CASES["search_found"])
    call = run.calls[0]
    assert call.result.outcome is Outcome.FOUND
    assert len(call.result.records) == 10
    assert call.result.records[0].provider_record_id == "10.1109/cvpr.2016.90"
    ev = call.evidence[0]
    assert "$.message.items[*].DOI" in ev.json_paths_used
    assert call.result.records[3].evidence.json_paths[0].startswith("$.message.items[3]")


def test_not_found_rules() -> None:
    for case, rule in (
        ("not_found", LOOKUP_NOT_FOUND_RULE),
        ("not_found_datacite_doi", LOOKUP_NOT_FOUND_RULE),
        ("search_no_items", SEARCH_NOT_FOUND_RULE),
    ):
        call = invoke(_provider_factory, CASES[case]).calls[0]
        assert call.result.outcome is Outcome.NOT_FOUND
        assert call.evidence[0].not_found_rule == rule


# ----------------------------------------------------------------------------- synthetic answers
@pytest.mark.parametrize(
    ("status", "body", "ctype", "reason"),
    [
        (404, b"Resource not found.", "text/html", UnavailableReason.UNEXPECTED_RESPONSE),
        (404, b"Not here", "text/plain", UnavailableReason.UNEXPECTED_RESPONSE),
        (404, b'{"status":"error"}', "application/json", UnavailableReason.UNEXPECTED_RESPONSE),
        (410, b"Resource not found.", "text/plain", UnavailableReason.UNEXPECTED_RESPONSE),
        (400, b"{}", "application/json", UnavailableReason.UNEXPECTED_RESPONSE),
        (200, b"not json", "application/json", UnavailableReason.UNEXPECTED_RESPONSE),
        (200, b"<html></html>", "text/html", UnavailableReason.ANTI_BOT),
        (202, b"<html></html>", "text/html", UnavailableReason.ANTI_BOT),
        (429, b"", "", UnavailableReason.RATE_LIMITED),
        (500, b"", "", UnavailableReason.SERVER_ERROR),
        (401, b"", "", UnavailableReason.AUTH_REQUIRED),
        (403, b"", "", UnavailableReason.BLOCKED),
        (302, b"", "", UnavailableReason.UNEXPECTED_RESPONSE),
    ],
)
def test_lookup_failures_are_unavailable(
    status: int, body: bytes, ctype: str, reason: UnavailableReason
) -> None:
    call = _lookup_with("10.1234/abc", status, body, ctype)
    assert call.result.outcome is Outcome.UNAVAILABLE
    assert call.result.unavailable_reason is reason
    assert call.evidence[0].http_status == status


def test_404_text_plain_with_charset_and_trailing_newline_is_not_found() -> None:
    call = _lookup_with("10.1234/abc", 404, b"Resource not found.\n", "text/plain; charset=utf-8")
    assert call.result.outcome is Outcome.NOT_FOUND
    assert call.evidence[0].not_found_rule == LOOKUP_NOT_FOUND_RULE


def test_search_404_is_never_not_found() -> None:
    q = _search_query("A title")
    req = _provider().search_request(q)
    call = _provider(_answer(req, 404, b"Resource not found.", "text/plain")).search(q)
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


@pytest.mark.parametrize(
    "message",
    [
        {"DOI": 123},
        {"title": ["no doi"]},
        {"DOI": "not a doi"},
        {"DOI": "10.1234/abc", "author": "Smith"},
        {"DOI": "10.1234/abc", "author": ["Smith"]},
        {"DOI": "10.1234/abc", "relation": []},
        {"DOI": "10.1234/abc", "relation": {"has-preprint": {"id": "x"}}},
        {"DOI": "10.1234/abc", "updated-by": {"DOI": "10.1/x"}},
        {"DOI": "10.1234/abc", "updated-by": [{"DOI": "10.1/x"}]},
        {"DOI": "10.1234/abc", "update-to": "10.1/x"},
    ],
)
def test_schema_drift_is_unexpected_response(message: dict[str, Any]) -> None:
    body = {"status": "ok", "message-type": "work", "message": message}
    call = _lookup_with("10.1234/abc", 200, body)
    assert call.result.outcome is Outcome.UNAVAILABLE
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


@pytest.mark.parametrize(
    "body",
    [
        {"status": "ok", "message-type": "work-list", "message": {"items": []}},
        {"status": "failed", "message-type": "work", "message": {"DOI": "10.1234/abc"}},
        ["not", "an", "object"],
    ],
)
def test_wrong_envelope_is_unexpected_response(body: Any) -> None:
    call = _lookup_with("10.1234/abc", 200, json.dumps(body).encode())
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


def test_search_with_malformed_items_is_unexpected_response() -> None:
    q = _search_query("A title")
    req = _provider().search_request(q)
    for message in ({"items": "x"}, {"items": [{"title": ["no doi"]}]}, {"total-results": 0}):
        body = {"status": "ok", "message-type": "work-list", "message": message}
        call = _provider(_answer(req, 200, body)).search(q)
        assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE, message


def test_minimal_and_rich_work_mapping() -> None:
    body = _work(
        DOI="10.1234/ABC",
        title=["  A   <i>title</i> ", "second"],
        subtitle=[],
        author=[
            {"given": "Ada", "family": "Lovelace", "ORCID": "https://orcid.org/0000-0002-1825-0097"},
            {"name": "The ATLAS Collaboration"},
            {"given": "Nobody"},
        ],
        issued={"date-parts": [[None]]},
        **{
            "published-print": {"date-parts": [[2017, 13, 40]]},
            "published-online": {"date-parts": [[2016, 11, 31]]},
            "ISSN": ["0028-0836", "bogus", "1476-4687", "0028-0836"],
            "ISBN": ["978-0-306-40615-7", "0306406152", "123"],
            "short-container-title": ["Nat.", "Nature", "Nat."],
            "container-title": ["", "Nature"],
            "article-number": "e12",
            "relation": {
                "has-preprint": [{"id-type": "arxiv", "id": "arXiv:1706.03762v2", "asserted-by": "object"}],
                "is-identical-to": [{"id-type": "uri", "id": "https://x.org"}],
                "has-review": [
                    {"id-type": "doi", "id": "10.9999/B", "asserted-by": "object"},
                    {"id-type": "doi", "id": "10.9999/a", "asserted-by": "object"},
                    {"id-type": "doi", "id": "10.9999/a", "asserted-by": "subject"},
                ],
            },
            "updated-by": [
                {
                    "DOI": "10.9999/n2",
                    "type": "erratum",
                    "source": "publisher",
                    "updated": {"date-parts": [[2018, 1]]},
                },
                {
                    "DOI": "10.9999/n1",
                    "type": "Expression_of_concern",
                    "source": "retraction-watch",
                    "record-id": 99,
                },
                {"DOI": "10.9999/n3", "type": "addendum"},
            ],
        },
    )
    call = _lookup_with("10.1234/abc", 200, body)
    assert call.result.outcome is Outcome.FOUND
    rec = call.result.records[0]
    assert rec.provider_record_id == "10.1234/abc"
    assert rec.title == "A <i>title</i>"  # markup is decoded downstream (title_key MARKUP)
    assert rec.subtitle is None
    assert rec.container_title == "Nature"
    assert rec.short_container_titles == ("Nat.", "Nature")
    assert rec.identifiers.issn == ("0028-0836", "1476-4687")
    assert rec.identifiers.isbn == ("9780306406157",)
    assert rec.article_number == "e12"
    assert [(a.given, a.family, a.literal, a.orcid) for a in rec.authors] == [
        ("Ada", "Lovelace", None, "0000-0002-1825-0097"),
        (None, None, "The ATLAS Collaboration", None),
    ]
    # [[null]] issued is ignored; invalid month drops month+day; invalid day drops the day
    assert rec.issued is not None and (rec.issued.year, rec.issued.month, rec.issued.day) == (
        2017,
        None,
        None,
    )
    assert rec.year_set == (2016, 2017)
    assert [(r.type, r.target.type.value, r.target.value) for r in rec.relations] == [
        ("has-preprint", "arxiv", "1706.03762"),
        ("has-review", "doi", "10.9999/a"),
        ("has-review", "doi", "10.9999/b"),
    ]
    assert [(u.type, u.notice_doi, u.source, u.record_id) for u in rec.updates] == [
        (UpdateType.ERRATUM, "10.9999/n2", "publisher", None),
        (UpdateType.EXPRESSION_OF_CONCERN, "10.9999/n1", "retraction-watch", "99"),
        (UpdateType.OTHER, "10.9999/n3", "publisher", None),
    ]


def test_json_key_order_does_not_change_the_record() -> None:
    rel = {
        "has-review": [{"id-type": "doi", "id": "10.9999/a"}],
        "has-preprint": [{"id-type": "doi", "id": "10.9999/p"}],
    }
    a = _lookup_with("10.1234/abc", 200, _work(relation=rel, author=[{"family": "X"}]))
    b_msg = dict(
        reversed(list(_work(relation=dict(reversed(list(rel.items()))), author=[{"family": "X"}]).items()))
    )
    b = _lookup_with("10.1234/abc", 200, b_msg)

    def dump(call: ProviderCall) -> bytes:
        # the bodies differ in bytes, hence in evidence ids; everything else must be equal
        return canonical_dumps(call.result.records[0].model_dump(mode="json")).replace(
            call.evidence[0].evidence_id.encode(), b"EVIDENCE"
        )

    assert a.evidence[0].evidence_id != b.evidence[0].evidence_id
    assert dump(a) == dump(b)


def test_evidence_echoes_response_time_and_exchange() -> None:
    call = _lookup_with("10.1234/abc", 200, _work())
    ev = call.evidence[0]
    assert ev.retrieved_at == FIXTURE_TIME
    assert ev.provider == "crossref" and ev.adapter_version == CrossrefProvider.adapter_version
    assert ev.response_media_type == "application/json"
    assert call.result.records[0].evidence.evidence_id == ev.evidence_id


# ----------------------------------------------------------------------------- kind mapping
@pytest.mark.parametrize(
    ("ctype", "subtype", "kind", "flags"),
    [
        ("journal-article", None, WorkKind.JOURNAL_ARTICLE, ()),
        ("proceedings-article", None, WorkKind.PROCEEDINGS_ARTICLE, ()),
        ("posted-content", "preprint", WorkKind.PREPRINT, ()),
        ("posted-content", None, WorkKind.PREPRINT, ()),
        ("posted-content", "working_paper", WorkKind.OTHER, ()),
        ("book-chapter", None, WorkKind.BOOK_CHAPTER, ()),
        ("book-section", None, WorkKind.BOOK_CHAPTER, ()),
        ("book-part", None, WorkKind.BOOK_CHAPTER, ()),
        ("reference-entry", None, WorkKind.BOOK_CHAPTER, ()),
        ("book", None, WorkKind.BOOK, ()),
        ("monograph", None, WorkKind.BOOK, ()),
        ("reference-book", None, WorkKind.BOOK, ()),
        ("edited-book", None, WorkKind.EDITED_BOOK, ()),
        ("proceedings", None, WorkKind.EDITED_BOOK, ()),
        ("dissertation", None, WorkKind.THESIS, ()),
        ("report", None, WorkKind.REPORT, ()),
        ("standard", None, WorkKind.STANDARD, ()),
        ("dataset", None, WorkKind.DATASET, ()),
        ("database", None, WorkKind.DATASET, ()),
        ("component", None, WorkKind.OTHER, (FRAGMENT_FLAG,)),
        ("peer-review", None, WorkKind.OTHER, (FRAGMENT_FLAG,)),
        ("grant", None, WorkKind.OTHER, (FRAGMENT_FLAG,)),
        ("journal", None, WorkKind.OTHER, (FRAGMENT_FLAG,)),
        ("journal-issue", None, WorkKind.OTHER, (FRAGMENT_FLAG,)),
        ("journal-volume", None, WorkKind.OTHER, (FRAGMENT_FLAG,)),
        ("proceedings-series", None, WorkKind.OTHER, (FRAGMENT_FLAG,)),
        ("book-series", None, WorkKind.OTHER, (FRAGMENT_FLAG,)),
        ("book-set", None, WorkKind.OTHER, (FRAGMENT_FLAG,)),
        ("report-series", None, WorkKind.OTHER, (FRAGMENT_FLAG,)),
        ("something-new", None, WorkKind.OTHER, ()),
        (None, None, WorkKind.UNKNOWN, ()),
    ],
)
def test_work_kind_table(
    ctype: str | None, subtype: str | None, kind: WorkKind, flags: tuple[str, ...]
) -> None:
    assert crossref_work_kind(ctype, subtype, "A title", False) == (kind, flags)


def test_notice_needs_notice_title_and_update_to() -> None:
    assert crossref_work_kind("journal-article", None, "Retraction notice to: X", True)[0] is WorkKind.NOTICE
    assert crossref_work_kind("journal-article", None, "Erratum", True)[0] is WorkKind.NOTICE
    # a retracted article carrying publisher update-to entries is not a notice (docs/research/02 section 5.2)
    assert crossref_work_kind("journal-article", None, "RETRACTED: X", True)[0] is WorkKind.JOURNAL_ARTICLE
    assert (
        crossref_work_kind("journal-article", None, "Retraction of X", False)[0] is WorkKind.JOURNAL_ARTICLE
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("retraction", UpdateType.RETRACTION),
        ("partial_retraction", UpdateType.PARTIAL_RETRACTION),
        ("withdrawal", UpdateType.WITHDRAWAL),
        ("removal", UpdateType.REMOVAL),
        ("expression_of_concern", UpdateType.EXPRESSION_OF_CONCERN),
        ("Expression of concern", UpdateType.EXPRESSION_OF_CONCERN),
        ("correction", UpdateType.CORRECTION),
        ("corrigendum", UpdateType.CORRECTION),
        ("erratum", UpdateType.ERRATUM),
        ("reinstatement", UpdateType.REINSTATEMENT),
        ("new_version", UpdateType.NEW_VERSION),
        ("clarification", UpdateType.OTHER),
        ("", UpdateType.OTHER),
    ],
)
def test_update_type(value: str, expected: UpdateType) -> None:
    assert update_type(value) is expected


# ----------------------------------------------------------------------------- series chapters
UNET_DOI = "10.1007/978-3-319-24574-4_28"


def _unet(ctype: str = "book-chapter", containers: tuple[str, ...] = ()) -> Any:
    """The U-Net chapter as Crossref deposits it: the series first, the volume title last."""
    body = _work(
        DOI=UNET_DOI,
        type=ctype,
        title=["U-Net: Convolutional Networks for Biomedical Image Segmentation"],
        page="234-241",
        volume="9351",
        publisher="Springer International Publishing",
        ISSN=["0302-9743", "1611-3349"],
        ISBN=["9783319245737", "9783319245744"],
        **{
            "container-title": list(containers)
            or [
                "Lecture Notes in Computer Science",
                "Medical Image Computing and Computer-Assisted Intervention \u2013 MICCAI 2015",
            ],
            "published-print": {"date-parts": [[2015]]},
        },
    )
    return _lookup_with(UNET_DOI, 200, body).result.records[0]


def test_a_chapter_container_is_the_volume_not_the_series() -> None:
    """Before: the container was "Lecture Notes in Computer Science", and a correct booktitle was
    called a metadata mismatch and proposed for replacement by the series name."""
    rec = _unet()
    assert (
        rec.container_title == "Medical Image Computing and Computer-Assisted Intervention \u2013 MICCAI 2015"
    )
    assert SERIES_CONTAINER_FLAG in rec.flags
    assert "Lecture Notes in Computer Science" in rec.short_container_titles
    proc = _unet("proceedings-article", ("SPIE Proceedings", "Visual Communications and Image Processing IV"))
    assert proc.container_title == "Visual Communications and Image Processing IV"


def test_a_single_container_or_a_journal_is_unchanged() -> None:
    rec = _unet(containers=("Neural Networks: Tricks of the Trade",))
    assert rec.container_title == "Neural Networks: Tricks of the Trade"
    assert SERIES_CONTAINER_FLAG not in rec.flags
    journal = _unet("journal-article", ("Nature", "Nature (London)"))
    assert journal.container_title == "Nature"
    assert SERIES_CONTAINER_FLAG not in journal.flags
