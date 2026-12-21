"""Behaviour of the Semantic Scholar provider beyond the conformance suite.

Live-recorded fixtures cover the real shapes; hand-made bodies below cover the rules the
recordings cannot show on their own (id forms, the title-only match query, batch chunking
and re-tries, identifier contradictions, kind mapping, the API-key slot, drift).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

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
from citeproof.providers.semanticscholar import (
    API_BASE,
    FIELDS,
    LOOKUP_ID_TYPES,
    LOOKUP_NOT_FOUND_RULE,
    MAX_BATCH,
    SEARCH_NOT_FOUND_RULE,
    SemanticScholarProvider,
    match_query,
    paper_id,
    s2_work_kind,
)
from citeproof.providers.transport import (
    FIXTURE_TIME,
    FixtureTransport,
    HttpRequest,
    HttpResponse,
    PrivacyGuardTransport,
    TransportError,
)
from tests.support.http_fixtures import load_cases
from tests.support.provider_conformance import invoke

REPO = Path(__file__).resolve().parents[3]
FIXTURES = REPO / "tests" / "fixtures" / "http" / "semanticscholar"
CASES = {c.name: c for c in load_cases(FIXTURES)}
CTX = ProviderContext(tool_version="0.1.0")
KEYED = ProviderContext(tool_version="0.1.0", has_api_key=True)
JSON = (("content-type", "application/json"),)
SHA_A = "a" * 40
SHA_B = "b" * 40


def ident(kind: IdentifierType, value: str) -> Identifier:
    return Identifier(type=kind, value=value)


def doi(value: str) -> Identifier:
    return ident(IdentifierType.DOI, value)


def lookup_query(identifier: Identifier) -> OutboundQuery:
    return OutboundQuery(
        provider="semanticscholar", mode=RetrievalMode.IDENTIFIER_LOOKUP, identifier=identifier
    )


def search_query(title: str, surnames: tuple[str, ...] = (), year: int | None = None) -> OutboundQuery:
    return OutboundQuery(
        provider="semanticscholar",
        mode=RetrievalMode.SEARCH,
        title=title,
        title_confidence=Confidence.EXACT,
        author_surnames=surnames,
        year=year,
    )


def provider(transport: Any = None, ctx: ProviderContext = CTX) -> SemanticScholarProvider:
    return SemanticScholarProvider(transport if transport is not None else FixtureTransport({}), ctx)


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


def paper(pid: str = SHA_A, **fields: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"paperId": pid, "title": "A title"}
    out.update(fields)
    return out


def lookup_with(
    identifier: Identifier, status: int, body: Any, headers: tuple[tuple[str, str], ...] = JSON
) -> ProviderCall:
    req = provider().lookup_request(lookup_query(identifier))
    transport = FixtureTransport({req.fingerprint(): response(req, status, body, headers)})
    return provider(transport).lookup_by_id(identifier)


def search_with(
    title: str, status: int, body: Any, headers: tuple[tuple[str, str], ...] = JSON
) -> ProviderCall:
    q = search_query(title)
    req = provider().search_request(q)
    transport = FixtureTransport({req.fingerprint(): response(req, status, body, headers)})
    return provider(transport).search(q)


class FnTransport:
    """Answers each request with ``fn(request)`` and keeps the requests sent."""

    def __init__(self, fn: Callable[[HttpRequest], HttpResponse | TransportError]) -> None:
        self.fn = fn
        self.sent: list[HttpRequest] = []

    def send(self, request: HttpRequest) -> HttpResponse:
        self.sent.append(request)
        out = self.fn(request)
        if isinstance(out, TransportError):
            raise out
        return out


def _batch_ids(request: HttpRequest) -> list[str]:
    assert request.body is not None
    ids = json.loads(request.body)["ids"]
    assert isinstance(ids, list)
    return [str(i) for i in ids]


# ----------------------------------------------------------------------------- requests
@pytest.mark.parametrize(
    ("identifier", "expected"),
    [
        (doi("10.1109/cvpr.2016.90"), "DOI:10.1109/cvpr.2016.90"),
        (ident(IdentifierType.ARXIV, "1706.03762"), "ARXIV:1706.03762"),
        (ident(IdentifierType.ARXIV, "hep-th/9901001"), "ARXIV:hep-th/9901001"),
        (ident(IdentifierType.PMID, "19871971"), "PMID:19871971"),
        (ident(IdentifierType.PMCID, "PMC2140546"), "PMCID:2140546"),
        (ident(IdentifierType.S2_CORPUS, "13756489"), "CorpusId:13756489"),
        (ident(IdentifierType.S2, SHA_A), SHA_A),
    ],
)
def test_paper_id_forms(identifier: Identifier, expected: str) -> None:
    assert paper_id(identifier) == expected


@pytest.mark.parametrize(
    "identifier",
    [
        ident(IdentifierType.ISBN, "9780262035613"),
        ident(IdentifierType.ISSN, "0028-0836"),
        ident(IdentifierType.DBLP, "conf/nips/VaswaniSPUJGKP17"),
        ident(IdentifierType.OPENALEX, "W2963403868"),
    ],
)
def test_unsupported_identifier_types_send_nothing(identifier: Identifier) -> None:
    with pytest.raises(ValueError, match="does not resolve"):
        paper_id(identifier)
    transport = FixtureTransport({})
    call = provider(transport).lookup_by_id(identifier)
    assert call.result.outcome is Outcome.UNAVAILABLE
    assert call.result.unavailable_reason is UnavailableReason.UNSUPPORTED
    assert call.evidence == () and transport.calls == []


def test_lookup_request_shape() -> None:
    req = provider().lookup_request(lookup_query(doi("10.1109/cvpr.2016.90")))
    assert req.method == "GET"
    assert req.url == f"{API_BASE}/paper/DOI:10.1109/cvpr.2016.90"
    assert dict(req.params) == {"fields": ",".join(FIELDS)}
    assert req.headers == (("accept", "application/json"),)
    assert req.credentials == () and req.body is None


@pytest.mark.parametrize(
    ("value", "path"),
    [
        ("10.1016/s0140-6736(97)11096-0", "DOI:10.1016/s0140-6736(97)11096-0"),
        ("10.1002/x;2-k", "DOI:10.1002/x%3B2-k"),
        ("10.1000/a#b?c", "DOI:10.1000/a%23b%3Fc"),
        ("10.1000/a%b", "DOI:10.1000/a%25b"),
        ("10.1000/café", "DOI:10.1000/caf%C3%A9"),
    ],
)
def test_id_path_encoding(value: str, path: str) -> None:
    req = provider().lookup_request(lookup_query(doi(value)))
    assert req.url == f"{API_BASE}/paper/{path}"


def test_fields_cover_the_mapping_and_nothing_textual() -> None:
    assert list(FIELDS) == sorted(set(FIELDS))
    for needed in ("paperId", "externalIds", "title", "authors", "year", "publicationDate", "journal"):
        assert needed in FIELDS
    for excluded in ("abstract", "tldr", "citations", "references", "embedding"):
        assert excluded not in FIELDS


def test_api_key_is_a_slot_outside_the_fingerprint() -> None:
    q = lookup_query(doi("10.1109/cvpr.2016.90"))
    plain = provider().lookup_request(q)
    keyed = provider(ctx=KEYED).lookup_request(q)
    assert plain.credentials == ()
    assert [(c.slot, c.placement, c.name, c.template) for c in keyed.credentials] == [
        ("api_key", "header", "x-api-key", "{value}")
    ]
    assert plain.fingerprint() == keyed.fingerprint()
    assert plain.sanitized_url() == keyed.sanitized_url()
    # a contact email is never used by S2
    email = provider(ctx=ProviderContext(tool_version="0.1.0", has_contact_email=True)).lookup_request(q)
    assert email.credentials == ()


def test_capabilities_keyless_is_slow_and_keyed_is_one_per_second() -> None:
    keyless = provider().capabilities()
    keyed = provider(ctx=KEYED).capabilities()
    assert keyless.role is ProviderRole.SEARCH_REGISTRY and keyless.supports_search
    assert keyless.search_fields == (QueryField.TITLE,)
    assert keyless.lookup_id_types == LOOKUP_ID_TYPES
    assert set(LOOKUP_ID_TYPES) == {
        IdentifierType.DOI,
        IdentifierType.ARXIV,
        IdentifierType.PMID,
        IdentifierType.PMCID,
        IdentifierType.S2,
        IdentifierType.S2_CORPUS,
    }
    assert keyless.max_batch == MAX_BATCH == 500
    assert keyless.batch_absence_means == "unknown"
    assert keyless.key_requirement == "optional"
    assert keyless.attribution_required and "Semantic Scholar" in keyless.data_license
    assert not keyless.provides_retractions and not keyless.provides_relations
    assert keyless.response_headers_read == ("content-type",)
    assert keyless.rate_limit.min_interval_ms >= 3000
    assert keyless.rate_limit.max_retries <= 2
    assert keyless.rate_limit.max_concurrency == keyed.rate_limit.max_concurrency == 1
    assert 1000 <= keyed.rate_limit.min_interval_ms < keyless.rate_limit.min_interval_ms


def test_match_query_replaces_dashes_and_collapses_space() -> None:
    assert (
        match_query("Self-supervised  learning \u2013 a\u2010survey") == "Self supervised learning a survey"
    )
    assert match_query(" BERT:  Pre-training ") == "BERT: Pre training"
    assert match_query("---") == ""


def test_search_request_sends_the_title_only() -> None:
    q = search_query("Attention Is All You Need", ("Vaswani",), 2017)
    transport = FnTransport(lambda r: response(r, 404, {"error": "Title match not found"}))
    call = provider(transport).search(q)
    (req,) = transport.sent
    assert req.url == f"{API_BASE}/paper/search/match"
    assert dict(req.params) == {"fields": ",".join(FIELDS), "query": "Attention Is All You Need"}
    assert not any(k in ("year", "venue", "publicationDateOrYear") for k, _ in req.params)
    (sent,) = req.queries
    assert sent.fields_sent == (QueryField.TITLE,)
    assert sent.author_surnames == () and sent.year is None
    assert sent.title == q.title and sent.title_confidence == q.title_confidence
    assert call.result.query == sent
    assert call.result.outcome is Outcome.NOT_FOUND


def test_search_without_searchable_words_is_unsupported() -> None:
    transport = FixtureTransport({})
    call = provider(transport).search(search_query("--"))
    assert call.result.unavailable_reason is UnavailableReason.UNSUPPORTED
    assert transport.calls == []


def test_search_with_lookup_query_is_unsupported() -> None:
    transport = FixtureTransport({})
    call = provider(transport).search(lookup_query(doi("10.1234/abc")))
    assert call.result.unavailable_reason is UnavailableReason.UNSUPPORTED
    assert transport.calls == []


def test_search_for_another_provider_is_a_programming_error() -> None:
    q = OutboundQuery(
        provider="openalex", mode=RetrievalMode.SEARCH, title="x", title_confidence=Confidence.EXACT
    )
    with pytest.raises(ValueError, match="openalex"):
        provider().search(q)


def test_privacy_guard_accepts_every_recorded_request_under_the_default_policy() -> None:
    for case in CASES.values():
        for exchange in case.exchanges:
            for q in exchange.recorded.request.queries:
                assert PrivacyPolicy().violations(q) == ()
    guard = PrivacyGuardTransport(CASES["found"].transport(), PrivacyPolicy())
    call = provider(guard).lookup_by_id(doi("10.1109/cvpr.2016.90"))
    assert call.result.outcome is Outcome.FOUND


# ----------------------------------------------------------------------------- recorded mapping
def _records(case: str) -> Any:
    run = invoke(lambda t: provider(t), CASES[case])
    return run.calls


def test_found_doi_record() -> None:
    (call,) = _records("found")
    (rec,) = call.result.records
    assert rec.provider == "semanticscholar"
    assert rec.identifiers.doi == "10.1109/cvpr.2016.90"
    assert rec.identifiers.s2 == rec.provider_record_id
    assert rec.identifiers.s2_corpus is not None
    assert rec.identifiers.arxiv == "1512.03385"
    assert rec.identifiers.dblp == "conf/cvpr/HeZRS16"
    assert rec.title == "Deep Residual Learning for Image Recognition"
    assert [a.family for a in rec.authors][:2] == ["He", "Zhang"]
    assert rec.work_kind is WorkKind.PROCEEDINGS_ARTICLE  # both types, venue type conference
    assert rec.provider_type == "JournalArticle,Conference"
    assert "CVPR" in rec.short_container_titles
    assert rec.year_set and rec.issued is not None
    paths = set(call.evidence[0].json_paths_used)
    assert {"$.paperId", "$.title", "$.authors", "$.externalIds", "$.year"} <= paths
    assert set(rec.evidence.json_paths) == paths


def test_found_arxiv_keeps_reported_casing() -> None:
    (call,) = _records("found_arxiv")
    (rec,) = call.result.records
    assert rec.identifiers.arxiv == "1706.03762"
    # case-mangled, as reported (docs/research/03 section 2.3)
    assert rec.title == "Attention is All you Need"
    assert len(rec.authors) == 8


def test_found_pmid_and_corpus_id() -> None:
    (rec,) = _records("found_pmid")[0].result.records
    assert rec.identifiers.pmid == "19871971"
    assert rec.identifiers.pmcid == "PMC2140546"
    assert rec.identifiers.doi == "10.1085/jgp.4.6.733"
    (rec2,) = _records("found_corpus_id")[0].result.records
    assert rec2.identifiers.s2_corpus == "13756489"


def test_pmcid_answered_with_another_work_is_unavailable() -> None:
    (call,) = _records("pmcid_mismatch")
    assert call.result.outcome is Outcome.UNAVAILABLE
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE
    assert call.result.records == ()
    assert "$.externalIds" in call.evidence[0].json_paths_used


def test_not_found_rules_recorded() -> None:
    (call,) = _records("not_found")
    assert call.result.outcome is Outcome.NOT_FOUND
    assert call.evidence[0].not_found_rule == LOOKUP_NOT_FOUND_RULE
    assert call.evidence[0].json_paths_used == ("$.error",)
    (search,) = _records("search_not_found")
    assert search.result.outcome is Outcome.NOT_FOUND
    assert search.evidence[0].not_found_rule == SEARCH_NOT_FOUND_RULE


def test_search_found_record_paths_are_generalized() -> None:
    (call,) = _records("search_found")
    (rec,) = call.result.records
    assert rec.identifiers.arxiv == "1706.03762"
    assert "$.data[*].paperId" in call.evidence[0].json_paths_used
    assert all(p.startswith("$.data[*].") for p in rec.evidence.json_paths)


def test_batch_null_is_retried_singly() -> None:
    calls = _records("batch_found_and_null")
    assert [c.result.outcome for c in calls] == [Outcome.FOUND, Outcome.NOT_FOUND, Outcome.FOUND]
    arxiv, nature, cvpr = calls  # the recorded queries are in sorted S2-id order
    assert cvpr.result.records[0].identifiers.doi == "10.1109/cvpr.2016.90"
    assert arxiv.result.records[0].identifiers.arxiv == "1706.03762"
    # the NOT_FOUND comes from the singleton 404, never from the batch null
    assert nature.evidence[0].method == "GET"
    assert nature.evidence[0].not_found_rule == LOOKUP_NOT_FOUND_RULE
    assert cvpr.evidence[0].method == arxiv.evidence[0].method == "POST"
    assert cvpr.evidence[0].exchange_id == arxiv.evidence[0].exchange_id
    assert cvpr.evidence[0].evidence_id != arxiv.evidence[0].evidence_id
    assert cvpr.evidence[0].query_interpretation == "DOI:10.1109/cvpr.2016.90"
    assert all(p.startswith("$[2]") for p in cvpr.evidence[0].json_paths_used)
    assert all(p.startswith("$[0]") for p in arxiv.evidence[0].json_paths_used)


# ----------------------------------------------------------------------------- tri-state edge cases
def test_documented_lookup_404_is_not_found() -> None:
    call = lookup_with(doi("10.1234/x"), 404, {"error": "Paper with id DOI:10.1234/x not found"})
    assert call.result.outcome is Outcome.NOT_FOUND
    assert call.evidence[0].not_found_rule == LOOKUP_NOT_FOUND_RULE
    assert call.evidence[0].http_status == 404


@pytest.mark.parametrize(
    ("body", "headers"),
    [
        ({"error": "Title match not found"}, JSON),  # the search answer on a lookup
        ({"error": "Paper with id DOI:10.1234/x not found", "code": "404"}, JSON),  # extra keys
        ({"message": "Not Found"}, JSON),  # API Gateway route miss
        (b"<html>404</html>", (("content-type", "text/html"),)),
        (b'{"error":"Paper with id DOI:10.1234/x not found"}', (("content-type", "text/plain"),)),
        (b"not json", JSON),
        (b"", ()),
    ],
)
def test_other_404_answers_are_unavailable(body: Any, headers: tuple[tuple[str, str], ...]) -> None:
    call = lookup_with(doi("10.1234/x"), 404, body, headers)
    assert call.result.outcome is Outcome.UNAVAILABLE
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


def test_search_404_needs_the_title_match_message() -> None:
    ok = search_with("A title", 404, {"error": "Title match not found"})
    assert ok.result.outcome is Outcome.NOT_FOUND
    other = search_with("A title", 404, {"error": "Paper with id x not found"})
    assert other.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (429, UnavailableReason.RATE_LIMITED),
        (500, UnavailableReason.SERVER_ERROR),
        (504, UnavailableReason.SERVER_ERROR),
        (401, UnavailableReason.AUTH_REQUIRED),
        (403, UnavailableReason.BLOCKED),
        (202, UnavailableReason.ANTI_BOT),
        (302, UnavailableReason.UNEXPECTED_RESPONSE),
        (400, UnavailableReason.UNEXPECTED_RESPONSE),
        (410, UnavailableReason.UNEXPECTED_RESPONSE),
    ],
)
def test_status_mapping(status: int, reason: UnavailableReason) -> None:
    for call in (
        lookup_with(doi("10.1234/x"), status, {"error": "Paper with id DOI:10.1234/x not found"}),
        search_with("A title", status, {"error": "Title match not found"}),
    ):
        assert call.result.outcome is Outcome.UNAVAILABLE
        assert call.result.unavailable_reason is reason
        assert call.evidence and call.evidence[0].http_status == status


@pytest.mark.parametrize(
    "body",
    [
        [paper()],  # an array is not a paper object
        {"title": "no id"},
        paper(pid="not-a-sha"),
        paper(authors="Somebody"),
        paper(authors=["Somebody"]),
        paper(externalIds=["DOI", "10.1000/x"]),
        paper(year="2017"),
        paper(journal="Nature"),
        paper(publicationVenue="NeurIPS"),
        paper(publicationTypes="JournalArticle"),
    ],
)
def test_schema_drift_is_unexpected_response(body: Any) -> None:
    call = lookup_with(ident(IdentifierType.S2, SHA_A), 200, body)
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE
    assert call.result.records == ()


@pytest.mark.parametrize(
    "body",
    [{"data": []}, {"data": None}, {"total": 0}, [paper()], {"data": [{"title": "x"}]}],
)
def test_search_drift_is_unexpected_response(body: Any) -> None:
    call = search_with("A title", 200, body)
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


def test_html_on_2xx_is_anti_bot_and_non_json_is_unexpected() -> None:
    html = lookup_with(doi("10.1234/x"), 200, b"<html>challenge</html>", (("content-type", "text/html"),))
    assert html.result.unavailable_reason is UnavailableReason.ANTI_BOT
    text = lookup_with(doi("10.1234/x"), 200, json.dumps(paper()).encode(), (("content-type", "text/plain"),))
    assert text.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


def test_transport_error_is_recorded_unavailable() -> None:
    transport = FnTransport(lambda r: TransportError(UnavailableReason.TIMEOUT))
    call = provider(transport).lookup_by_id(doi("10.1234/x"))
    assert call.result.unavailable_reason is UnavailableReason.TIMEOUT
    assert len(call.evidence) == 1 and call.evidence[0].http_status is None


# ----------------------------------------------------------------------------- mapping
def test_minimal_paper_mapping() -> None:
    call = lookup_with(ident(IdentifierType.S2, SHA_A), 200, {"paperId": SHA_A})
    (rec,) = call.result.records
    assert rec.provider_record_id == SHA_A and rec.identifiers.s2 == SHA_A
    assert rec.title is None and rec.authors == () and rec.year_set == ()
    assert rec.work_kind is WorkKind.UNKNOWN and rec.provider_type is None
    assert rec.evidence.json_paths == ("$.paperId",)


def test_rich_paper_mapping() -> None:
    body = paper(
        title="  Deep   learning ",
        corpusId=3074096,
        externalIds={
            "DOI": "10.1038/NATURE14539",
            "ArXiv": "1706.03762v2",
            "PubMed": "26017442",
            "PubMedCentral": "4567",
            "DBLP": "journals/nature/LeCunBH15",
            "MAG": "1234",
            "CorpusId": 3074096,
        },
        authors=[
            {"authorId": "1", "name": "Yann LeCun"},
            {"authorId": "2", "name": "Yoshua Bengio"},
            {"authorId": None, "name": None},
            {"authorId": "3", "name": "Geoffrey E. Hinton"},
        ],
        year=2015,
        publicationDate="2015-05-27",
        venue="Nature",
        publicationVenue={"name": "Nature", "type": "journal", "alternate_names": ["Nat", "Nature"]},
        journal={"name": "Nature", "volume": " 521 ", "pages": " 436-444"},
        publicationTypes=["JournalArticle", "Review"],
    )
    call = lookup_with(ident(IdentifierType.S2, SHA_A), 200, body)
    (rec,) = call.result.records
    ids = rec.identifiers
    assert ids.doi == "10.1038/nature14539"
    assert (ids.arxiv, ids.arxiv_version) == ("1706.03762", 2)
    assert (ids.pmid, ids.pmcid, ids.s2_corpus) == ("26017442", "PMC4567", "3074096")
    assert ids.dblp == "journals/nature/LeCunBH15"
    assert rec.title == "Deep learning"
    assert [(a.given, a.family) for a in rec.authors] == [
        ("Yann", "LeCun"),
        ("Yoshua", "Bengio"),
        ("Geoffrey E.", "Hinton"),
    ]
    assert rec.issued is not None and (rec.issued.year, rec.issued.month, rec.issued.day) == (2015, 5, 27)
    assert rec.year_set == (2015,)
    assert rec.container_title == "Nature"
    assert rec.short_container_titles == ("Nat", "Nature")
    assert (rec.volume, rec.pages) == ("521", "436-444")
    assert rec.work_kind is WorkKind.JOURNAL_ARTICLE
    assert rec.provider_type == "JournalArticle,Review"
    assert rec.relations == () and rec.updates == ()


def test_invalid_external_ids_are_dropped() -> None:
    body = paper(
        externalIds={"DOI": "not a doi", "ArXiv": "nonsense", "PubMed": "0", "DBLP": "", "CorpusId": True}
    )
    (rec,) = lookup_with(ident(IdentifierType.S2, SHA_A), 200, body).result.records
    assert rec.identifiers.doi is None and rec.identifiers.arxiv is None
    assert rec.identifiers.pmid is None and rec.identifiers.dblp is None
    assert rec.identifiers.s2_corpus is None


def test_dates_year_set_and_issued() -> None:
    def rec_of(**fields: Any) -> Any:
        return lookup_with(ident(IdentifierType.S2, SHA_A), 200, paper(**fields)).result.records[0]

    differing = rec_of(year=2016, publicationDate="2015-12-10")
    assert differing.year_set == (2015, 2016)
    assert differing.issued is not None and differing.issued.year == 2016 and differing.issued.month is None
    partial = rec_of(publicationDate="2019-13-40")
    assert partial.issued is not None and (partial.issued.year, partial.issued.month) == (2019, None)
    month = rec_of(publicationDate="2019-07")
    assert month.issued is not None and (month.issued.year, month.issued.month) == (2019, 7)
    garbage = rec_of(publicationDate="July 2019")
    assert garbage.issued is None and garbage.year_set == ()


def test_container_title_preference() -> None:
    def rec_of(**fields: Any) -> Any:
        return lookup_with(ident(IdentifierType.S2, SHA_A), 200, paper(**fields)).result.records[0]

    assert rec_of(journal={"name": "J"}, publicationVenue={"name": "V"}, venue="v").container_title == "J"
    assert rec_of(journal={"pages": "1-2"}, publicationVenue={"name": "V"}, venue="v").container_title == "V"
    assert rec_of(venue="v").container_title == "v"
    assert rec_of(venue="").container_title is None


def test_json_key_order_does_not_change_the_record() -> None:
    body = paper(
        externalIds={"DOI": "10.1000/x", "ArXiv": "1706.03762"},
        authors=[{"name": "A B"}],
        year=2017,
        publicationVenue={"name": "V", "alternate_names": ["Z", "A"]},
    )
    reordered = dict(reversed(list(body.items())))
    reordered["externalIds"] = dict(reversed(list(body["externalIds"].items())))
    a = lookup_with(ident(IdentifierType.S2, SHA_A), 200, body).result.records[0]
    b = lookup_with(ident(IdentifierType.S2, SHA_A), 200, reordered).result.records[0]
    assert a.model_dump(exclude={"evidence"}) == b.model_dump(exclude={"evidence"})
    assert a.evidence.json_paths == b.evidence.json_paths


@pytest.mark.parametrize(
    ("requested", "external", "outcome"),
    [
        (doi("10.1000/x"), {"DOI": "10.1000/X"}, Outcome.FOUND),  # same DOI, other case
        (doi("10.1000/x"), {"DOI": "10.1000/y"}, Outcome.UNAVAILABLE),
        (doi("10.1000/x"), {}, Outcome.FOUND),  # S2 resolved an alias and reports no DOI
        (ident(IdentifierType.ARXIV, "1706.03762"), {"ArXiv": "1706.03762v5"}, Outcome.FOUND),
        (ident(IdentifierType.ARXIV, "1706.03762"), {"ArXiv": "1512.03385"}, Outcome.UNAVAILABLE),
        (ident(IdentifierType.PMID, "1"), {"PubMed": "2"}, Outcome.UNAVAILABLE),
        (ident(IdentifierType.PMCID, "PMC1"), {"PubMedCentral": "1"}, Outcome.FOUND),
        (ident(IdentifierType.S2_CORPUS, "5"), {"CorpusId": 6}, Outcome.UNAVAILABLE),
    ],
)
def test_record_reporting_another_identifier_is_unavailable(
    requested: Identifier, external: dict[str, Any], outcome: Outcome
) -> None:
    call = lookup_with(requested, 200, paper(externalIds=external))
    assert call.result.outcome is outcome
    if outcome is Outcome.UNAVAILABLE:
        assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


def test_s2_sha_lookup_contradiction() -> None:
    call = lookup_with(ident(IdentifierType.S2, SHA_A), 200, paper(pid=SHA_B))
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


@pytest.mark.parametrize(
    ("types", "venue_type", "venue", "kind"),
    [
        (["JournalArticle"], None, "arXiv.org", WorkKind.PREPRINT),
        (["JournalArticle", "Conference"], "conference", "ArXiv", WorkKind.PREPRINT),
        (["Book"], None, None, WorkKind.BOOK),
        (["BookSection", "JournalArticle"], None, None, WorkKind.BOOK_CHAPTER),
        (["Dataset"], None, None, WorkKind.DATASET),
        (["Conference"], None, None, WorkKind.PROCEEDINGS_ARTICLE),
        (["JournalArticle"], "conference", None, WorkKind.JOURNAL_ARTICLE),
        (["Review"], None, None, WorkKind.JOURNAL_ARTICLE),
        (["JournalArticle", "Conference"], "conference", "CVPR", WorkKind.PROCEEDINGS_ARTICLE),
        (["JournalArticle", "Conference"], "journal", "TPAMI", WorkKind.JOURNAL_ARTICLE),
        (["JournalArticle", "Conference"], None, "X", WorkKind.UNKNOWN),
        (["Editorial"], None, None, WorkKind.OTHER),
        (["SomethingNew"], None, None, WorkKind.OTHER),
        ([], None, None, WorkKind.UNKNOWN),
        ([], None, "arXiv.org", WorkKind.PREPRINT),
    ],
)
def test_work_kind_table(types: list[str], venue_type: str | None, venue: str | None, kind: WorkKind) -> None:
    assert s2_work_kind(types, venue_type, venue) is kind


# ----------------------------------------------------------------------------- batches
def _batch_answer(
    papers_for: Callable[[str], dict[str, Any] | None],
) -> Callable[[HttpRequest], HttpResponse]:
    def fn(request: HttpRequest) -> HttpResponse:
        if request.method == "POST":
            return response(request, 200, [papers_for(i) for i in _batch_ids(request)])
        pid = request.url.rsplit("/paper/", 1)[1]
        return response(request, 404, {"error": f"Paper with id {pid} not found"})

    return fn


def _paper_for(pid: str) -> dict[str, Any] | None:
    if pid.startswith("DOI:10.4040/"):
        return None
    if pid.startswith("DOI:"):
        return paper(pid=SHA_A, externalIds={"DOI": pid[4:]})
    if pid.startswith("ARXIV:"):
        return paper(pid=SHA_B, externalIds={"ArXiv": pid[6:]})
    return paper()


def test_batch_request_body_is_sorted_deterministic_json() -> None:
    queries = tuple(lookup_query(i) for i in (doi("10.1000/b"), ident(IdentifierType.ARXIV, "1706.03762")))
    req = provider().batch_request(queries)
    assert req.method == "POST" and req.url == f"{API_BASE}/paper/batch"
    assert dict(req.params) == {"fields": ",".join(FIELDS)}
    assert ("content-type", "application/json") in req.headers
    assert req.body == b'{"ids":["DOI:10.1000/b","ARXIV:1706.03762"]}'
    assert req.queries == queries


def test_lookup_batch_order_dedup_and_singleton_retry() -> None:
    ids = (
        doi("10.1000/b"),
        ident(IdentifierType.ARXIV, "1706.03762"),
        doi("10.4040/missing"),
        doi("10.1000/a"),
        doi("10.1000/b"),
        ident(IdentifierType.ISBN, "9780262035613"),
    )
    transport = FnTransport(_batch_answer(_paper_for))
    calls = provider(transport).lookup_batch(ids)
    assert len(calls) == len(ids)
    posts = [r for r in transport.sent if r.method == "POST"]
    gets = [r for r in transport.sent if r.method == "GET"]
    assert len(posts) == 1
    assert _batch_ids(posts[0]) == [
        "ARXIV:1706.03762",
        "DOI:10.1000/a",
        "DOI:10.1000/b",
        "DOI:10.4040/missing",
    ]
    assert [g.url for g in gets] == [f"{API_BASE}/paper/DOI:10.4040/missing"]
    outcomes = [c.result.outcome for c in calls]
    assert outcomes == [
        Outcome.FOUND,
        Outcome.FOUND,
        Outcome.NOT_FOUND,
        Outcome.FOUND,
        Outcome.FOUND,
        Outcome.UNAVAILABLE,
    ]
    assert calls[0] is calls[4]  # a duplicate repeats its answer
    assert calls[5].result.unavailable_reason is UnavailableReason.UNSUPPORTED
    for c, i in zip(calls, ids, strict=True):
        assert c.result.query.identifier == i
    assert calls[0].result.records[0].identifiers.doi == "10.1000/b"


def test_lookup_batch_single_id_is_a_singleton_lookup() -> None:
    transport = FnTransport(_batch_answer(_paper_for))
    (call,) = provider(transport).lookup_batch((doi("10.4040/x"),))
    assert [r.method for r in transport.sent] == ["GET"]
    assert call.result.outcome is Outcome.NOT_FOUND


def test_lookup_batch_chunks_by_max_batch() -> None:
    ids = tuple(doi(f"10.1000/{n:04d}") for n in range(MAX_BATCH + 2))
    transport = FnTransport(_batch_answer(_paper_for))
    calls = provider(transport).lookup_batch(ids)
    sizes = [len(_batch_ids(r)) for r in transport.sent if r.method == "POST"]
    assert sizes == [MAX_BATCH, 2]
    assert all(c.result.outcome is Outcome.FOUND for c in calls)


def test_lookup_batch_trailing_single_id_is_a_singleton() -> None:
    ids = tuple(doi(f"10.1000/{n:04d}") for n in range(MAX_BATCH + 1))
    transport = FnTransport(_batch_answer(lambda pid: paper(externalIds={"DOI": pid[4:]})))
    calls = provider(transport).lookup_batch(ids)
    assert [r.method for r in transport.sent] == ["POST", "GET"]
    assert calls[-1].result.outcome is Outcome.NOT_FOUND  # the singleton answer of _batch_answer


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (lambda r: TransportError(UnavailableReason.TIMEOUT), UnavailableReason.TIMEOUT),
        (
            lambda r: response(r, 429, {"message": "Too Many Requests.", "code": "429"}),
            UnavailableReason.RATE_LIMITED,
        ),
        (
            lambda r: response(r, 503, b"down", (("content-type", "text/html"),)),
            UnavailableReason.SERVER_ERROR,
        ),
        (lambda r: response(r, 200, [paper()]), UnavailableReason.UNEXPECTED_RESPONSE),  # misaligned
        (lambda r: response(r, 200, {"data": []}), UnavailableReason.UNEXPECTED_RESPONSE),
        (lambda r: response(r, 200, [{"x": 1}, None]), UnavailableReason.UNEXPECTED_RESPONSE),
        (
            lambda r: response(r, 200, b"<html/>", (("content-type", "text/html"),)),
            UnavailableReason.ANTI_BOT,
        ),
        (lambda r: response(r, 400, {"error": "bad"}), UnavailableReason.UNEXPECTED_RESPONSE),
    ],
)
def test_failed_batch_is_unavailable_for_every_id_without_retry(
    answer: Callable[[HttpRequest], HttpResponse | TransportError], reason: UnavailableReason
) -> None:
    ids = (doi("10.1000/a"), doi("10.1000/b"))
    transport = FnTransport(answer)
    calls = provider(transport).lookup_batch(ids)
    assert len(transport.sent) == 1
    for c, i in zip(calls, ids, strict=True):
        assert c.result.outcome is Outcome.UNAVAILABLE
        assert c.result.unavailable_reason is reason
        assert c.result.query.identifier == i
        assert len(c.evidence) == 1
    assert calls[0].evidence == calls[1].evidence


def test_batch_entry_for_another_work_is_unavailable_without_retry() -> None:
    def fn(request: HttpRequest) -> HttpResponse:
        return response(
            request,
            200,
            [paper(externalIds={"DOI": "10.1000/other"}), paper(externalIds={"DOI": "10.1000/b"})],
        )

    transport = FnTransport(fn)
    a, b = provider(transport).lookup_batch((doi("10.1000/a"), doi("10.1000/b")))
    assert len(transport.sent) == 1
    assert a.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE
    assert a.evidence[0].query_interpretation == "DOI:10.1000/a"
    assert b.result.outcome is Outcome.FOUND


def test_evidence_echoes_response_time_and_volatile_metadata() -> None:
    when = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)

    def fn(request: HttpRequest) -> HttpResponse:
        return HttpResponse(
            request_fingerprint=request.fingerprint(),
            status=200,
            headers=JSON,
            body=json.dumps(paper()).encode(),
            retrieved_at=when,
            attempts=3,
            elapsed_ms=12,
            from_cache=True,
        )

    call = provider(FnTransport(fn)).lookup_by_id(ident(IdentifierType.S2, SHA_A))
    (ev,) = call.evidence
    assert ev.retrieved_at == when and ev.attempts == 3 and ev.elapsed_ms == 12 and ev.from_cache
    assert ev.response_media_type == "application/json"
    assert ev.provider == "semanticscholar" and ev.adapter_version == SemanticScholarProvider.adapter_version
