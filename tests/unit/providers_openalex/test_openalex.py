"""Behaviour of the OpenAlex provider beyond the conformance suite.

Live-recorded fixtures cover the real shapes; hand-made bodies below cover the rules the
recordings cannot show on their own (budget answers, batch chunking and re-tries, location
relations, operator lower-casing, kind mapping, API-key slots, drift).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from citeproof.core.verdict.policy import PLATFORM_VENUE_FLAG as POLICY_PLATFORM_FLAG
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
from citeproof.providers.base import ProviderContext
from citeproof.providers.openalex import (
    BUDGET_HEADER,
    MAX_BATCH,
    NOT_FOUND_SINGLETON,
    PLATFORM_VENUE_FLAG,
    SEARCH_NO_RESULTS,
    SELECT_FIELDS,
    OpenAlexProvider,
    mixed_versions,
    openalex_title_filter,
    openalex_work_kind,
)
from citeproof.providers.transport import (
    FIXTURE_TIME,
    FixtureAnswer,
    FixtureTransport,
    HttpRequest,
    HttpResponse,
    PrivacyGuardTransport,
)
from tests.support.http_fixtures import load_case

REPO = Path(__file__).resolve().parents[3]
FIXTURES = REPO / "tests" / "fixtures" / "http" / "openalex"
CTX = ProviderContext(tool_version="0.1.0.dev0")
JSON = (("content-type", "application/json"),)


def doi(value: str) -> Identifier:
    return Identifier(type=IdentifierType.DOI, value=value)


def search_query(title: str, **extra: Any) -> OutboundQuery:
    return OutboundQuery(
        provider="openalex", mode=RetrievalMode.SEARCH, title=title, title_confidence=Confidence.HIGH, **extra
    )


def lookup_query(identifier: Identifier) -> OutboundQuery:
    return OutboundQuery(provider="openalex", mode=RetrievalMode.IDENTIFIER_LOOKUP, identifier=identifier)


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


def provider_with(answers: dict[str, FixtureAnswer], ctx: ProviderContext = CTX) -> OpenAlexProvider:
    return OpenAlexProvider(FixtureTransport(answers), ctx)


def builder(ctx: ProviderContext = CTX) -> OpenAlexProvider:
    return OpenAlexProvider(FixtureTransport({}), ctx)


def work(work_id: str = "W1", **fields: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": f"https://openalex.org/{work_id}",
        "doi": "https://doi.org/10.1234/abc",
        "title": "A Title",
        "publication_year": 2020,
        "type": "article",
        "authorships": [{"raw_author_name": "Ada Lovelace", "author": {"display_name": "Ada King"}}],
        "primary_location": {"source": {"display_name": "Journal X", "type": "journal"}},
    }
    base.update(fields)
    return base


def singleton(
    identifier: Identifier, status: int, body: Any, headers: tuple[tuple[str, str], ...] = JSON
) -> Any:
    request = builder().singleton_request(lookup_query(identifier))
    provider = provider_with({request.fingerprint(): response(request, status, body, headers)})
    return provider.lookup_by_id(identifier)


# ----------------------------------------------------------------------------- capabilities
def test_capabilities() -> None:
    caps = builder().capabilities()
    assert caps.role is ProviderRole.SEARCH_REGISTRY
    assert caps.search_fields == (QueryField.TITLE,)
    assert caps.lookup_id_types == (IdentifierType.DOI, IdentifierType.OPENALEX)
    assert caps.max_batch == MAX_BATCH == 100
    assert caps.batch_absence_means == "unknown"
    assert caps.provides_retractions and caps.data_license == "CC0"
    rules = [(r.header, r.meaning, r.action, r.threshold) for r in caps.rate_limit.header_rules]
    assert rules == [
        (BUDGET_HEADER, "remaining", "budget_exhausted", 0),
        ("x-ratelimit-cost-usd", "cost", "budget_exhausted", None),
        ("x-ratelimit-cost-required-usd", "cost", "budget_exhausted", None),
    ]
    # the budget pays only for list requests: DOI and OpenAlex-id singletons are free
    assert caps.rate_limit.budget_scope == "list"
    assert BUDGET_HEADER in caps.response_headers_read


def test_rate_limit_policy_is_accepted_by_the_gate() -> None:
    from citeproof.adapters.http.ratelimit import GateState

    GateState("openalex", builder().capabilities().rate_limit)


# ----------------------------------------------------------------------------- requests
def test_singleton_request_shape() -> None:
    request = builder().singleton_request(lookup_query(doi("10.1016/s0140-6736(97)11096-0")))
    assert request.url == "https://api.openalex.org/works/doi:10.1016/s0140-6736(97)11096-0"
    assert dict(request.params) == {"select": ",".join(SELECT_FIELDS)}
    assert "include_pulled" not in dict(request.params)  # an id lookup always shows pulled works
    assert request.credentials == ()
    assert request.timeout_s == CTX.timeout_s


def test_singleton_path_quotes_reserved_characters() -> None:
    request = builder().singleton_request(lookup_query(doi("10.1000/a?b#c")))
    assert request.url == "https://api.openalex.org/works/doi:10.1000/a%3Fb%23c"


def test_openalex_id_request() -> None:
    request = builder().singleton_request(
        lookup_query(Identifier(type=IdentifierType.OPENALEX, value="W2626778328"))
    )
    assert request.url == "https://api.openalex.org/works/W2626778328"


def test_api_key_is_a_bearer_slot_only_when_configured() -> None:
    keyed = builder(ProviderContext(tool_version="0.1.0", has_api_key=True))
    request = keyed.singleton_request(lookup_query(doi("10.1234/abc")))
    (cred,) = request.credentials
    assert (cred.slot, cred.placement, cred.name, cred.template) == (
        "api_key",
        "header",
        "authorization",
        "Bearer {value}",
    )
    plain = builder().singleton_request(lookup_query(doi("10.1234/abc")))
    assert request.fingerprint() == plain.fingerprint()  # credentials never enter fingerprints


def test_search_sends_only_the_title_with_include_pulled() -> None:
    provider = builder()
    request = provider.search_request(search_query("Deep learning"))
    params = dict(request.params)
    assert params["filter"] == "title.search:Deep learning"
    assert params["include_pulled"] == "true"
    assert params["per_page"] == "10"
    assert params["select"] == ",".join(SELECT_FIELDS)


def test_search_drops_surnames_and_year_from_what_is_sent() -> None:
    query = search_query("Deep learning", author_surnames=("LeCun",), year=2015)
    seen: list[HttpRequest] = []

    class Capture:
        def send(self, request: HttpRequest) -> HttpResponse:
            seen.append(request)
            return response(request, 200, {"meta": {"count": 0}, "results": []})

    call = OpenAlexProvider(Capture(), CTX).search(query)
    (request,) = seen
    (sent,) = request.queries
    assert sent.fields_sent == (QueryField.TITLE,)
    assert call.result.query == sent
    assert "LeCun" not in request.sanitized_url() and "2015" not in request.sanitized_url()


def test_search_rows_from_context() -> None:
    provider = builder(ProviderContext(tool_version="0.1.0", search_rows=3))
    assert dict(provider.search_request(search_query("x y")).params)["per_page"] == "3"


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Cats AND Dogs", "Cats and Dogs"),
        ("NOT OR AND", "not or and"),
        ("ANDROID ORBIT NOTE", "ANDROID ORBIT NOTE"),
        ("Hyperplasia, colitis, and disorder", "Hyperplasia colitis and disorder"),
        ("Title: a subtitle | other", "Title a subtitle other"),
        ("!Bang title", "Bang title"),
        ("  spaced   out  ", "spaced out"),
    ],
)
def test_title_filter(title: str, expected: str) -> None:
    assert openalex_title_filter(title) == expected


def test_search_with_only_punctuation_sends_nothing() -> None:
    transport = FixtureTransport({})
    call = OpenAlexProvider(transport, CTX).search(search_query(",|:"))
    assert call.result.unavailable_reason is UnavailableReason.UNSUPPORTED
    assert transport.calls == [] and call.evidence == ()


def test_privacy_guard_accepts_every_request() -> None:
    policy = PrivacyPolicy()
    provider = OpenAlexProvider(PrivacyGuardTransport(FixtureTransport({}), policy), CTX)
    for call in (
        provider.lookup_by_id(doi("10.1234/abc")),
        provider.search(search_query("A title")),
        *provider.lookup_batch((doi("10.1000/a"), doi("10.1000/b"))),
    ):
        assert call.result.unavailable_reason is UnavailableReason.NOT_IN_SNAPSHOT


# ----------------------------------------------------------------------------- lookups
def test_unsupported_identifier_sends_nothing() -> None:
    transport = FixtureTransport({})
    call = OpenAlexProvider(transport, CTX).lookup_by_id(Identifier(type=IdentifierType.PMID, value="123"))
    assert call.result.outcome is Outcome.UNAVAILABLE
    assert call.result.unavailable_reason is UnavailableReason.UNSUPPORTED
    assert call.evidence == () and transport.calls == []


def test_recorded_retracted_work_maps_flags_and_notice() -> None:
    from tests.support.provider_conformance import invoke

    run = invoke(lambda t: OpenAlexProvider(t, CTX), load_case(FIXTURES / "found"))
    (rec,) = run.calls[0].result.records
    assert rec.provider_record_id == "W2117847125"
    assert rec.flags == ("is_pulled", "is_retracted")
    (notice,) = rec.updates
    assert notice.type is UpdateType.RETRACTION
    assert notice.source == "openalex" and notice.record_id == "W4245876183"
    assert rec.identifiers.doi == "10.1016/s0140-6736(97)11096-0"
    assert rec.identifiers.pmid == "9500320"
    assert rec.work_kind is WorkKind.JOURNAL_ARTICLE
    assert rec.container_title == "The Lancet" and rec.publisher == "Elsevier BV"
    assert (rec.volume, rec.issue, rec.pages) == ("351", "9103", "637-641")
    assert rec.issued is not None and rec.issued.year == 1998 and rec.year_set == (1998,)
    assert rec.authors[0].raw == "AJ Wakefield" and rec.authors[0].family == "Wakefield"
    ev = run.calls[0].evidence[0]
    assert "$.is_retracted" in ev.json_paths_used and "$.pull_notice_works[0].link_type" in ev.json_paths_used


def test_recorded_merged_work_maps_arxiv() -> None:
    from tests.support.provider_conformance import invoke

    run = invoke(lambda t: OpenAlexProvider(t, CTX), load_case(FIXTURES / "found_openalex_id"))
    (rec,) = run.calls[0].result.records
    # the work's DOI is the arXiv DOI while its primary location is NeurIPS: the arXiv DOI and
    # id are location relations (openalex.mixed_versions@1), not the record's own identifiers
    assert rec.identifiers.arxiv is None and rec.identifiers.doi is None
    assert "openalex.preprint_doi_moved" in rec.flags
    moved = {(str(r.type), str(r.target.type), r.target.value) for r in rec.relations}
    assert ("location", "arxiv", "1706.03762") in moved
    assert ("location", "doi", "10.48550/arxiv.1706.03762") in moved
    # the 10.65215 locations have no source: never turned into version links
    assert all(not r.target.value.startswith("10.65215") for r in rec.relations)
    assert rec.provider_type == "conference-paper"


def test_raw_author_name_preferred_and_display_name_fallback() -> None:
    body = work(
        authorships=[
            {"raw_author_name": "Aidan N.Gomez", "author": {"display_name": "Aidan N. Gomez"}},
            {"author": {"display_name": "Łukasz Kaiser", "orcid": "https://orcid.org/0000-0003-1092-6010"}},
            {"author": {}},
        ]
    )
    call = singleton(doi("10.1234/abc"), 200, body)
    (rec,) = call.result.records
    assert [a.raw for a in rec.authors] == ["Aidan N.Gomez", "Łukasz Kaiser"]
    assert rec.authors[1].orcid == "0000-0003-1092-6010"


def test_locations_with_a_source_become_sorted_relations() -> None:
    body = work(
        doi="https://doi.org/10.1234/abc",
        locations=[
            {"id": "doi:10.1234/abc", "doi": "https://doi.org/10.1234/abc", "source": {"display_name": "X"}},
            {"id": "pmh:oai:arXiv.org:2101.00001", "doi": None, "source": {"display_name": "arXiv"}},
            {"id": "doi:10.9999/zzz", "doi": "https://doi.org/10.9999/zzz", "source": {"display_name": "Y"}},
            {"id": "doi:10.65215/spurious", "doi": "https://doi.org/10.65215/spurious", "source": None},
        ],
    )
    (rec,) = singleton(doi("10.1234/abc"), 200, body).result.records
    assert [(r.type, r.target.type.value, r.target.value) for r in rec.relations] == [
        ("location", "arxiv", "2101.00001"),
        ("location", "doi", "10.9999/zzz"),
    ]
    assert rec.relations[0].evidence.json_paths == ("$.locations[1].id",)


def test_singleton_may_answer_through_a_location_doi() -> None:
    body = work(
        doi="https://doi.org/10.1234/main",
        locations=[{"doi": "https://doi.org/10.1234/abc", "source": None}],
    )
    assert singleton(doi("10.1234/abc"), 200, body).result.outcome is Outcome.FOUND


def test_singleton_for_another_work_is_drift() -> None:
    body = work(doi="https://doi.org/10.1234/other")
    call = singleton(doi("10.1234/abc"), 200, body)
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


def test_alternate_titles_and_year_set() -> None:
    body = work(
        title="Main",
        alternate_titles=["Main", "Haupttitel", "Haupttitel"],
        publication_year=2017,
        publication_date="2016-12-30",
    )
    (rec,) = singleton(doi("10.1234/abc"), 200, body).result.records
    assert rec.alternate_titles == ("Haupttitel",)
    assert rec.year_set == (2016, 2017)
    assert rec.issued is not None and (rec.issued.year, rec.issued.month) == (2017, None)


def test_display_name_is_the_title_fallback() -> None:
    (rec,) = singleton(doi("10.1234/abc"), 200, work(title=None, display_name="Shown")).result.records
    assert rec.title == "Shown"


def test_unknown_pull_link_type_is_kept_as_other() -> None:
    body = work(
        is_pulled=True,
        pull_notice_works=[
            {"id": "https://openalex.org/W9", "link_type": "withdrawal"},
            {"id": "https://openalex.org/W8", "link_type": "expression-of-concern"},
            {"id": "https://openalex.org/W9", "link_type": "withdrawal"},
        ],
    )
    (rec,) = singleton(doi("10.1234/abc"), 200, body).result.records
    assert [(u.type, u.record_id) for u in rec.updates] == [
        (UpdateType.OTHER, "W8"),
        (UpdateType.WITHDRAWAL, "W9"),
    ]
    assert rec.flags == ("is_pulled",)


def test_biblio_article_number_and_single_page() -> None:
    body = work(biblio={"volume": "9", "issue": None, "first_page": "e0123456", "last_page": "e0123456"})
    (rec,) = singleton(doi("10.1234/abc"), 200, body).result.records
    assert rec.pages == "e0123456" and rec.volume == "9" and rec.issue is None


@pytest.mark.parametrize(
    ("work_type", "source_type", "kind", "flags"),
    [
        ("preprint", None, WorkKind.PREPRINT, ()),
        ("article", "journal", WorkKind.JOURNAL_ARTICLE, ()),
        ("article", "conference", WorkKind.PROCEEDINGS_ARTICLE, ()),
        ("article", "repository", WorkKind.PREPRINT, ()),
        ("article", "ebook platform", WorkKind.OTHER, ()),
        ("article", None, WorkKind.OTHER, ()),
        ("book-chapter", "book series", WorkKind.BOOK_CHAPTER, ()),
        ("book", None, WorkKind.BOOK, ()),
        ("dissertation", None, WorkKind.THESIS, ()),
        ("report", None, WorkKind.REPORT, ()),
        ("dataset", None, WorkKind.DATASET, ()),
        ("standard", None, WorkKind.STANDARD, ()),
        ("retraction", "journal", WorkKind.NOTICE, ()),
        ("erratum", "journal", WorkKind.NOTICE, ()),
        ("paratext", "journal", WorkKind.OTHER, ("fragment_or_container",)),
        ("peer-review", None, WorkKind.OTHER, ("fragment_or_container",)),
        ("supplementary-materials", None, WorkKind.OTHER, ("fragment_or_container",)),
        ("review", "journal", WorkKind.OTHER, ()),
        ("conference-paper", "conference", WorkKind.OTHER, ()),
        (None, None, WorkKind.OTHER, ()),
    ],
)
def test_work_kind_table(
    work_type: str | None, source_type: str | None, kind: WorkKind, flags: tuple[str, ...]
) -> None:
    assert openalex_work_kind(work_type, source_type) == (kind, flags)


@pytest.mark.parametrize(
    "body",
    [
        [],
        work(id="W123"),
        work(id="https://openalex.org/A123"),
        work(title=7),
        work(authorships={"a": 1}),
        work(publication_year="2020"),
        work(is_retracted="yes"),
        work(primary_location=[]),
        work(locations=[1]),
        work(alternate_titles=[None]),
    ],
)
def test_schema_drift_is_unexpected_response(body: Any) -> None:
    call = singleton(doi("10.1234/abc"), 200, body)
    assert call.result.outcome is Outcome.UNAVAILABLE
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


def test_non_json_200_is_unexpected_response() -> None:
    call = singleton(doi("10.1234/abc"), 200, b"<html></html>", (("content-type", "text/html"),))
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (404, {"error": "Something else"}),
        (404, b"not json"),
        (400, {"error": "Invalid query parameters"}),
        (410, {"error": "Not Found"}),
    ],
)
def test_only_the_documented_404_is_not_found(status: int, body: Any) -> None:
    call = singleton(doi("10.1234/abc"), status, body)
    assert call.result.outcome is Outcome.UNAVAILABLE
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


def test_documented_404_rule() -> None:
    call = singleton(
        doi("10.1234/abc"), 404, {"error": "Not Found", "message": "Work doi:10.1234/abc not found"}
    )
    assert call.result.outcome is Outcome.NOT_FOUND
    assert call.evidence[0].not_found_rule == NOT_FOUND_SINGLETON


# ----------------------------------------------------------------------------- budget
@pytest.mark.parametrize(
    ("headers", "body", "reason"),
    [
        (
            (*JSON, (BUDGET_HEADER, "0.05")),
            {"reason": "requests_per_second"},
            UnavailableReason.RATE_LIMITED,
        ),
        (
            (*JSON, (BUDGET_HEADER, "0")),
            {"reason": "requests_per_second"},
            UnavailableReason.BUDGET_EXHAUSTED,
        ),
        ((*JSON, (BUDGET_HEADER, "-0.0001")), b"", UnavailableReason.BUDGET_EXHAUSTED),
        (JSON, {"reason": "daily_budget"}, UnavailableReason.BUDGET_EXHAUSTED),
        ((*JSON, (BUDGET_HEADER, "n/a")), {"reason": "wide_or_filter"}, UnavailableReason.RATE_LIMITED),
        # the recorded refusal: 0.0008 USD left, the search needs 0.001 USD
        (
            (*JSON, (BUDGET_HEADER, "0.0008"), ("x-ratelimit-cost-required-usd", "0.001")),
            {"error": "Rate limit exceeded"},
            UnavailableReason.BUDGET_EXHAUSTED,
        ),
        (
            (*JSON, (BUDGET_HEADER, "0.05"), ("x-ratelimit-cost-required-usd", "0.001")),
            {"error": "Rate limit exceeded"},
            UnavailableReason.RATE_LIMITED,
        ),
        ((), b"", UnavailableReason.RATE_LIMITED),
    ],
)
def test_429_budget_rule(headers: tuple[tuple[str, str], ...], body: Any, reason: UnavailableReason) -> None:
    call = singleton(doi("10.1234/abc"), 429, body, headers)
    assert call.result.unavailable_reason is reason


def test_spent_budget_on_a_200_still_returns_the_record() -> None:
    call = singleton(doi("10.1234/abc"), 200, work(), (*JSON, (BUDGET_HEADER, "0")))
    assert call.result.outcome is Outcome.FOUND  # the gate stops the NEXT request


# ----------------------------------------------------------------------------- search
def _search(body: Any, status: int = 200, title: str = "A Title") -> Any:
    query = search_query(title)
    request = builder().search_request(query)
    return provider_with({request.fingerprint(): response(request, status, body)}).search(query)


def test_empty_search_is_not_found_with_rule_and_oql() -> None:
    call = _search(
        {"meta": {"count": 0, "x_query": {"oql": "get works with (A Title) in the title"}}, "results": []}
    )
    assert call.result.outcome is Outcome.NOT_FOUND
    (ev,) = call.evidence
    assert ev.not_found_rule == SEARCH_NO_RESULTS
    assert ev.query_interpretation == "get works with (A Title) in the title"


def test_timed_out_empty_search_is_unavailable() -> None:
    call = _search({"meta": {"count": 0, "timed_out": True}, "results": []})
    assert call.result.unavailable_reason is UnavailableReason.TIMEOUT


def test_empty_results_with_a_positive_count_is_drift() -> None:
    call = _search({"meta": {"count": 5}, "results": []})
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


def test_search_hits_keep_response_order_and_per_record_paths() -> None:
    body = {"meta": {"count": 2}, "results": [work("W2", title="B"), work("W1", title="A", doi=None)]}
    call = _search(body)
    assert [r.provider_record_id for r in call.result.records] == ["W2", "W1"]
    second = call.result.records[1]
    assert all(p.startswith("$.results[1].") for p in second.evidence.json_paths)
    assert second.identifiers.doi is None


def test_search_with_a_bad_hit_is_drift() -> None:
    call = _search({"meta": {"count": 2}, "results": [work("W2"), {"id": None}]})
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


# ----------------------------------------------------------------------------- batch
def _batch_request(dois: list[str]) -> HttpRequest:
    queries = tuple(lookup_query(doi(d)) for d in dois)
    return builder().batch_request(queries)


def test_batch_request_is_sorted_and_distinct() -> None:
    sent: list[HttpRequest] = []

    class Capture:
        def send(self, request: HttpRequest) -> HttpResponse:
            sent.append(request)
            return response(request, 503, b"", ())

    ids = (doi("10.2000/b"), doi("10.1000/a"), doi("10.2000/b"))
    calls = OpenAlexProvider(Capture(), CTX).lookup_batch(ids)
    (request,) = sent
    params = dict(request.params)
    assert params["filter"] == "doi:10.1000/a|10.2000/b"
    assert params["include_pulled"] == "true" and params["per_page"] == "100"
    assert [q.identifier.value for q in request.queries if q.identifier] == ["10.1000/a", "10.2000/b"]
    assert [c.result.query.identifier for c in calls] == list(ids)
    assert all(c.result.unavailable_reason is UnavailableReason.SERVER_ERROR for c in calls)
    assert calls[0] == calls[2]


def test_batch_chunks_by_max_batch() -> None:
    sent: list[HttpRequest] = []

    class Capture:
        def send(self, request: HttpRequest) -> HttpResponse:
            sent.append(request)
            return response(request, 500, b"", ())

    ids = tuple(doi(f"10.1000/{i:04d}") for i in range(MAX_BATCH + 2))
    calls = OpenAlexProvider(Capture(), CTX).lookup_batch(ids)
    assert len(calls) == len(ids)
    sizes = [len(r.queries) for r in sent]
    assert sizes == [MAX_BATCH, 2]


def test_batch_absence_is_retried_singly_and_never_not_found_by_itself() -> None:
    request = _batch_request(["10.1000/a", "10.1000/b"])
    body = {"meta": {"count": 1}, "results": [work("W1", doi="https://doi.org/10.1000/a")]}
    single = builder().singleton_request(lookup_query(doi("10.1000/b")))
    provider = provider_with(
        {
            request.fingerprint(): response(request, 200, body),
            single.fingerprint(): response(single, 503, b"", ()),
        }
    )
    found, absent = provider.lookup_batch((doi("10.1000/a"), doi("10.1000/b")))
    assert found.result.outcome is Outcome.FOUND
    assert absent.result.outcome is Outcome.UNAVAILABLE  # the singleton failed: still not NOT_FOUND
    assert absent.result.unavailable_reason is UnavailableReason.SERVER_ERROR


def test_batch_matches_location_dois_and_per_id_evidence() -> None:
    request = _batch_request(["10.1000/a", "10.1000/b"])
    body = {
        "meta": {"count": 1},
        "results": [
            work(
                "W1",
                doi="https://doi.org/10.1000/a",
                locations=[{"doi": "https://doi.org/10.1000/B", "source": None}],
            )
        ],
    }
    provider = provider_with({request.fingerprint(): response(request, 200, body)})
    a, b = provider.lookup_batch((doi("10.1000/a"), doi("10.1000/b")))
    assert a.result.records[0].provider_record_id == b.result.records[0].provider_record_id == "W1"
    assert a.evidence[0].request_fingerprint == b.evidence[0].request_fingerprint
    assert a.result.query.identifier == doi("10.1000/a") and b.result.query.identifier == doi("10.1000/b")


def test_unbatchable_and_non_doi_identifiers_are_singletons() -> None:
    sent: list[HttpRequest] = []

    class Capture:
        def send(self, request: HttpRequest) -> HttpResponse:
            sent.append(request)
            return response(request, 500, b"", ())

    ids = (doi("10.1000/a,b"), Identifier(type=IdentifierType.OPENALEX, value="W1"), doi("10.1000/c"))
    calls = OpenAlexProvider(Capture(), CTX).lookup_batch(ids)
    assert [r.url for r in sent] == [
        "https://api.openalex.org/works/doi:10.1000/a,b",
        "https://api.openalex.org/works/W1",
        "https://api.openalex.org/works/doi:10.1000/c",
    ]
    assert len(calls) == 3


def test_batch_drift_marks_every_id_unavailable() -> None:
    request = _batch_request(["10.1000/a", "10.1000/b"])
    provider = provider_with({request.fingerprint(): response(request, 200, {"meta": {}, "works": []})})
    calls = provider.lookup_batch((doi("10.1000/a"), doi("10.1000/b")))
    assert [c.result.unavailable_reason for c in calls] == [UnavailableReason.UNEXPECTED_RESPONSE] * 2
    assert calls[0].evidence == calls[1].evidence


def test_batch_transport_error_marks_every_id_unavailable() -> None:
    request = _batch_request(["10.1000/a", "10.1000/b"])
    provider = provider_with({request.fingerprint(): UnavailableReason.TIMEOUT})
    calls = provider.lookup_batch((doi("10.1000/a"), doi("10.1000/b")))
    assert [c.result.unavailable_reason for c in calls] == [UnavailableReason.TIMEOUT] * 2
    assert [c.result.query.identifier for c in calls] == [doi("10.1000/a"), doi("10.1000/b")]
    assert calls[0].evidence[0].http_status is None


def test_recorded_batch_case_end_to_end() -> None:
    from tests.support.provider_conformance import invoke

    run = invoke(lambda t: OpenAlexProvider(t, CTX), load_case(FIXTURES / "batch_found_and_absent"))
    found, absent = run.calls
    assert found.result.records[0].identifiers.doi == "10.1038/nature14539"
    assert absent.result.outcome is Outcome.NOT_FOUND
    assert absent.evidence[0].not_found_rule == NOT_FOUND_SINGLETON
    assert len(run.transport.calls) == 2


@pytest.mark.parametrize(
    ("doi", "container", "source_type", "expected"),
    [
        (
            "10.48550/arxiv.2210.09461",
            "International Conference on Learning Representations",
            "conference",
            True,
        ),
        ("10.48550/arxiv.2210.09461", "arXiv (Cornell University)", "repository", False),
        ("10.48550/arxiv.2210.09461", "arXiv", None, False),
        ("10.48550/arxiv.2210.09461", None, None, False),
        ("10.1109/cvpr.2016.90", "CVPR", "conference", False),
    ],
)
def test_mixed_versions(doi: str, container: str | None, source_type: str | None, expected: bool) -> None:
    # bolya2022 (Token Merging): OpenAlex's work carries the arXiv DOI with ICLR as its primary
    # location; the record must not stand for the preprint
    assert mixed_versions(doi, container, source_type) is expected


# -------------------------------------------------------- openalex.repository_location@1
def _vesely_work(locations: list[dict[str, Any]]) -> dict[str, Any]:
    # vesely1977 (dev): a Kybernetika article whose OpenAlex primary location is the Czech
    # Digital Mathematics Library's deposit; the journal is a second location
    return work(
        "W2186271849",
        doi=None,
        title="On the existence of weakly solvable systems",
        publication_year=1977,
        primary_location={
            "source": {"display_name": "Czech digital mathematics library", "type": "repository"},
            "version": "submittedVersion",
        },
        locations=locations,
    )


def test_repository_primary_location_takes_the_journal_location() -> None:
    body = _vesely_work(
        [
            {"source": {"display_name": "Czech digital mathematics library", "type": "repository"}},
            {
                "source": {
                    "display_name": "Kybernetika",
                    "type": "journal",
                    "host_organization_name": "Institute of Information Theory and Automation",
                }
            },
        ]
    )
    (rec,) = singleton(
        Identifier(type=IdentifierType.OPENALEX, value="W2186271849"), 200, body
    ).result.records
    assert rec.container_title == "Kybernetika"
    assert rec.publisher == "Institute of Information Theory and Automation"
    assert rec.work_kind is WorkKind.JOURNAL_ARTICLE


def test_repository_without_published_location_has_no_venue() -> None:
    # koppitz2015 (dev): a thesis deposited in Infoscience; the archive is not a venue and its
    # host is not the publisher
    body = _vesely_work(
        [{"source": {"display_name": "Czech digital mathematics library", "type": "repository"}}]
    )
    (rec,) = singleton(
        Identifier(type=IdentifierType.OPENALEX, value="W2186271849"), 200, body
    ).result.records
    assert rec.container_title is None and rec.publisher is None


def test_preprint_server_primary_location_is_kept() -> None:
    body = work(
        doi="https://doi.org/10.48550/arxiv.1706.03762",
        primary_location={"source": {"display_name": "arXiv (Cornell University)", "type": "repository"}},
        locations=[
            {"source": {"display_name": "Neural Information Processing Systems", "type": "conference"}}
        ],
    )
    (rec,) = singleton(doi("10.48550/arxiv.1706.03762"), 200, body).result.records
    assert rec.container_title == "arXiv (Cornell University)"
    assert rec.work_kind is WorkKind.PREPRINT


def test_ebook_platform_is_flagged_as_no_venue() -> None:
    # okeefe2002 (validation): "Sage eBooks" is SAGE's catalogue, not the book's venue
    body = work(
        type="book",
        primary_location={
            "source": {
                "display_name": "Sage eBooks",
                "type": "ebook platform",
                "host_organization_name": "SAGE",
            }
        },
    )
    (rec,) = singleton(doi("10.1234/abc"), 200, body).result.records
    assert rec.container_title == "Sage eBooks"
    assert PLATFORM_VENUE_FLAG in rec.flags
    assert PLATFORM_VENUE_FLAG == POLICY_PLATFORM_FLAG
