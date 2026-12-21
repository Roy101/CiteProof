"""Behaviour of the DBLP provider beyond the conformance suite.

The recorded fixtures carry the real shapes (XML export, search JSON, the Anubis page,
DBLP's 404 page); hand-made bodies cover the documented quirks one by one.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from ruamel.yaml import YAML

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
from citeproof.providers.base import ProviderContext
from citeproof.providers.dblp import (
    NOT_FOUND_KEY,
    SEARCH_NO_HITS,
    DblpProvider,
    app_value,
    dblp_search_q,
    dblp_title,
    dblp_work_kind,
    is_anti_bot_page,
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
from tests.support.provider_conformance import invoke

REPO = Path(__file__).resolve().parents[3]
FIXTURES = REPO / "tests" / "fixtures" / "http" / "dblp"
ANUBIS = (FIXTURES / "_captured" / "anubis_202.html").read_bytes()
CTX = ProviderContext(tool_version="0.1.0.dev0")
JSON = (("content-type", "application/json; charset=utf-8"),)
XML = (("content-type", "application/xml; charset=us-ascii"),)
HTML = (("content-type", "text/html; charset=utf-8"),)


def key(value: str) -> Identifier:
    return Identifier(type=IdentifierType.DBLP, value=value)


def lookup_query(identifier: Identifier) -> OutboundQuery:
    return OutboundQuery(provider="dblp", mode=RetrievalMode.IDENTIFIER_LOOKUP, identifier=identifier)


def search_query(title: str, surnames: tuple[str, ...] = (), year: int | None = None) -> OutboundQuery:
    return OutboundQuery(
        provider="dblp",
        mode=RetrievalMode.SEARCH,
        title=title,
        title_confidence=Confidence.HIGH,
        author_surnames=surnames,
        year=year,
    )


def builder(ctx: ProviderContext = CTX) -> DblpProvider:
    return DblpProvider(FixtureTransport({}), ctx)


def response(
    request: HttpRequest, status: int, body: bytes, headers: tuple[tuple[str, str], ...]
) -> HttpResponse:
    return HttpResponse(
        request_fingerprint=request.fingerprint(),
        status=status,
        headers=tuple(sorted(headers)),
        body=body,
        retrieved_at=FIXTURE_TIME,
    )


def lookup(value: str, status: int, body: bytes, headers: tuple[tuple[str, str], ...] = XML) -> Any:
    identifier = key(value)
    request = builder().lookup_request(lookup_query(identifier))
    answers: dict[str, FixtureAnswer] = {request.fingerprint(): response(request, status, body, headers)}
    return DblpProvider(FixtureTransport(answers), CTX).lookup_by_id(identifier)


def search(body: Any, status: int = 200, headers: tuple[tuple[str, str], ...] = JSON) -> Any:
    query = search_query("Some Title", ("Doe",))
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    request = builder().search_request(query)
    answers: dict[str, FixtureAnswer] = {request.fingerprint(): response(request, status, raw, headers)}
    return DblpProvider(FixtureTransport(answers), CTX).search(query)


def hits(*items: dict[str, Any], total: str | None = None) -> dict[str, Any]:
    hit: Any = list(items) if len(items) != 1 else items[0]
    block: dict[str, Any] = {
        "@total": total or str(len(items)),
        "@computed": str(len(items)),
        "@sent": str(len(items)),
    }
    if items:
        block["hit"] = hit
    return {"result": {"query": "x", "status": {"@code": "200", "text": "OK"}, "hits": block}}


def info(**fields: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "authors": {"author": [{"@pid": "1/1", "text": "Ada Lovelace"}]},
        "title": "On Engines.",
        "venue": "J. Eng.",
        "year": "1843",
        "type": "Journal Articles",
        "key": "journals/eng/Lovelace43",
    }
    base.update(fields)
    return {"@score": "1", "@id": "1", "info": base}


# ----------------------------------------------------------------------------- helpers
@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("0.1.0.dev0", "CiteProof_0.1"),
        ("1.12.3", "CiteProof_1.12"),
        ("weird version!", "CiteProof_weirdversion"),
    ],
)
def test_app_value(version: str, expected: str) -> None:
    assert app_value("CiteProof", version) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Attention is All you Need.", "Attention is All you Need"),
        ("Why?", "Why?"),
        ("Wow!", "Wow!"),
        ("And so on...", "And so on..."),
        ("But You Don&apos;t Need All Of It.", "But You Don't Need All Of It"),
        ("  Spaced \n title. ", "Spaced title"),
        (".", None),
    ],
)
def test_dblp_title(raw: str, expected: str | None) -> None:
    assert dblp_title(raw) == expected


def test_search_q_replaces_punctuation_and_appends_one_surname() -> None:
    assert (
        dblp_search_q("Attention is All you Need: k-SAT | $x", "O'Neil")
        == "Attention is All you Need k SAT x O Neil"
    )
    assert dblp_search_q("Title", None) == "Title"


@pytest.mark.parametrize(
    ("dblp_type", "venue", "record_key", "kind"),
    [
        ("Journal Articles", "Algorithmica", "journals/x/a", WorkKind.JOURNAL_ARTICLE),
        ("Journal Articles", "CoRR", "journals/corr/a", WorkKind.PREPRINT),
        ("Conference and Workshop Papers", "NIPS", "conf/nips/a", WorkKind.PROCEEDINGS_ARTICLE),
        ("Informal and Other Publications", "CoRR", "journals/corr/a", WorkKind.PREPRINT),
        ("Informal and Other Publications", "ICLR", "conf/iclr/a", WorkKind.OTHER),
        ("Parts in Books or Collections", None, "series/x/a", WorkKind.BOOK_CHAPTER),
        ("Editorship", None, "conf/x/2017", WorkKind.EDITED_BOOK),
        ("Books and Theses", None, "phd/de/X2020", WorkKind.THESIS),
        ("Books and Theses", None, "books/x/a", WorkKind.BOOK),
        ("Data and Artifacts", None, "data/x/a", WorkKind.DATASET),
        ("Reference Works", None, "reference/x/a", WorkKind.OTHER),
        (None, None, "x/y", WorkKind.OTHER),
    ],
)
def test_work_kind_table(dblp_type: str | None, venue: str | None, record_key: str, kind: WorkKind) -> None:
    assert dblp_work_kind(dblp_type, venue, record_key) is kind


def test_anti_bot_detection_uses_the_real_page() -> None:
    request = builder().lookup_request(lookup_query(key("conf/dac/ZhangYY21")))
    assert is_anti_bot_page(response(request, 202, ANUBIS, HTML))
    assert is_anti_bot_page(response(request, 200, ANUBIS, ()))
    assert not is_anti_bot_page(response(request, 200, ANUBIS, XML))
    assert not is_anti_bot_page(response(request, 404, b"<html>dblp: error 404</html>", HTML))


# ----------------------------------------------------------------------------- capabilities / requests
def test_capabilities() -> None:
    caps = builder().capabilities()
    assert caps.role is ProviderRole.SEARCH_REGISTRY
    assert caps.search_fields == (QueryField.TITLE, QueryField.AUTHOR_SURNAMES)
    assert caps.lookup_id_types == (IdentifierType.DBLP,)
    assert caps.rate_limit.min_interval_ms == 1500 and caps.rate_limit.max_concurrency == 1
    assert caps.key_requirement == "none" and caps.data_license == "CC0"


def test_lookup_request_carries_app() -> None:
    request = builder().lookup_request(lookup_query(key("conf/nips/VaswaniSPUJGKP17")))
    assert request.url == "https://dblp.org/rec/conf/nips/VaswaniSPUJGKP17.xml"
    assert request.params == (("app", "CiteProof_0.1"),)
    assert request.sanitized_url() == "https://dblp.org/rec/conf/nips/VaswaniSPUJGKP17.xml?app=CiteProof_0.1"


def test_app_name_comes_from_the_context() -> None:
    provider = builder(ProviderContext(tool_version="2.3.4", app_name="MyLab"))
    request = provider.lookup_request(lookup_query(key("conf/x/Y20")))
    assert dict(request.params)["app"] == "MyLab_2.3"


def test_search_sends_title_and_first_surname_only() -> None:
    seen: list[HttpRequest] = []

    class Capture:
        def send(self, request: HttpRequest) -> HttpResponse:
            seen.append(request)
            return response(request, 200, json.dumps(hits()).encode(), JSON)

    query = search_query("Attention is All you Need", ("Vaswani", "Shazeer"), 2017)
    call = DblpProvider(Capture(), CTX).search(query)
    (request,) = seen
    assert dict(request.params) == {
        "q": "Attention is All you Need Vaswani",
        "format": "json",
        "h": "10",
        "c": "0",
        "app": "CiteProof_0.1",
    }
    (sent,) = request.queries
    assert sent.author_surnames == ("Vaswani",) and sent.year is None
    assert call.result.query == sent
    assert call.result.outcome is Outcome.NOT_FOUND


def test_search_rows_from_context() -> None:
    provider = builder(ProviderContext(tool_version="0.1.0", search_rows=5))
    assert dict(provider.search_request(search_query("x")).params)["h"] == "5"


def test_unsupported_identifier_and_empty_title_send_nothing() -> None:
    transport = FixtureTransport({})
    provider = DblpProvider(transport, CTX)
    call = provider.lookup_by_id(Identifier(type=IdentifierType.DOI, value="10.1000/x"))
    assert call.result.unavailable_reason is UnavailableReason.UNSUPPORTED and call.evidence == ()
    call = provider.search(search_query("?!"))
    assert call.result.unavailable_reason is UnavailableReason.UNSUPPORTED
    assert transport.calls == []


def test_privacy_guard_accepts_every_request() -> None:
    provider = DblpProvider(PrivacyGuardTransport(FixtureTransport({}), PrivacyPolicy()), CTX)
    for call in (
        provider.lookup_by_id(key("conf/x/Y20")),
        provider.search(search_query("A title", ("Doe",))),
    ):
        assert call.result.unavailable_reason is UnavailableReason.NOT_IN_SNAPSHOT


# ----------------------------------------------------------------------------- recorded cases
def test_recorded_lookup_strips_homonym_suffix_and_period() -> None:
    run = invoke(lambda t: DblpProvider(t, CTX), load_case(FIXTURES / "found"))
    (rec,) = run.calls[0].result.records
    assert rec.title == "Attentional Transfer is All You Need: Technology-aware Layout Pattern Generation"
    first = rec.authors[0]
    assert first.raw == "Xiaopeng Zhang 0009"
    assert (first.given, first.family, first.dblp_homonym_suffix) == ("Xiaopeng", "Zhang", "0009")
    assert rec.identifiers.doi == "10.1109/dac18074.2021.9586227"
    assert rec.identifiers.dblp == "conf/dac/ZhangYY21"
    assert rec.work_kind is WorkKind.PROCEEDINGS_ARTICLE
    assert (rec.container_title, rec.pages, rec.year_set) == ("DAC", "169-174", (2021,))
    assert rec.provider_type == "inproceedings"
    assert "/dblp/inproceedings/title" in run.calls[0].evidence[0].json_paths_used


def test_recorded_corr_record_is_a_preprint_with_arxiv() -> None:
    run = invoke(lambda t: DblpProvider(t, CTX), load_case(FIXTURES / "found_corr"))
    (rec,) = run.calls[0].result.records
    assert rec.work_kind is WorkKind.PREPRINT
    assert rec.identifiers.arxiv == "1706.03762"
    assert rec.identifiers.doi == "10.48550/arxiv.1706.03762"
    assert rec.provider_type == "article/informal"
    kaiser = next(a for a in rec.authors if a.family == "Kaiser")
    assert kaiser.orcid == "0000-0003-1092-6010"


def test_recorded_search_single_author_object_and_string_numbers() -> None:
    run = invoke(lambda t: DblpProvider(t, CTX), load_case(FIXTURES / "search_found"))
    (rec,) = run.calls[0].result.records
    assert [a.family for a in rec.authors] == ["Schöning"]
    assert rec.issued is not None and rec.issued.year == 2002
    assert (rec.volume, rec.issue, rec.pages) == ("32", "4", "615-623")
    assert rec.identifiers.doi == "10.1007/s00453-001-0094-7"  # DBLP upper-cases DOIs
    assert rec.work_kind is WorkKind.JOURNAL_ARTICLE
    assert not rec.title or not rec.title.endswith(".")


def test_recorded_search_suffix() -> None:
    run = invoke(lambda t: DblpProvider(t, CTX), load_case(FIXTURES / "search_found_suffix"))
    (rec,) = run.calls[0].result.records
    assert rec.authors[0].dblp_homonym_suffix == "0009" and rec.authors[0].family == "Zhang"
    (sent,) = run.calls[0].result.query.author_surnames
    assert sent == "Zhang"


def test_recorded_not_found_rules() -> None:
    run = invoke(lambda t: DblpProvider(t, CTX), load_case(FIXTURES / "not_found"))
    assert run.calls[0].evidence[0].not_found_rule == NOT_FOUND_KEY
    run = invoke(lambda t: DblpProvider(t, CTX), load_case(FIXTURES / "search_not_found"))
    assert run.calls[0].evidence[0].not_found_rule == SEARCH_NO_HITS


# ----------------------------------------------------------------------------- lookup quirks
def test_xml_with_markup_entities_and_isbn() -> None:
    body = (
        b'<?xml version="1.0" encoding="US-ASCII"?>\n<dblp><book key="books/x/Sch08" mdate="2020-01-01">'
        b"<author>Uwe Sch&#246;ning 0001</author><title>The <i>Book</i> of K.</title>"
        b"<year>2008</year><publisher>Springer</publisher><isbn>3-540-00000-2</isbn>"
        b"<isbn>978-3-16-148410-0</isbn></book></dblp>"
    )
    (rec,) = lookup("books/x/Sch08", 200, body).result.records
    assert rec.title == "The Book of K"
    assert rec.authors[0].family == "Schöning" and rec.authors[0].dblp_homonym_suffix == "0001"
    assert rec.publisher == "Springer" and rec.work_kind is WorkKind.BOOK
    assert rec.identifiers.isbn == ("9783161484100",)  # the invalid ISBN-10 is dropped


def test_xml_thesis_and_unparseable_year() -> None:
    body = b'<dblp><phdthesis key="phd/de/Doe20"><author>Jane Doe</author><title>T.</title><year>20xx</year></phdthesis></dblp>'
    (rec,) = lookup("phd/de/Doe20", 200, body).result.records
    assert rec.work_kind is WorkKind.THESIS
    assert rec.issued is None and rec.year_set == ()  # A9: missing, never a difference


@pytest.mark.parametrize(
    "body",
    [
        b"not xml",
        b"<dblp></dblp>",
        b'<dblp><article key="journals/a/B1"/><article key="journals/a/B2"/></dblp>',
        b'<dblp><article key="no key here"/></dblp>',
        b'<html><article key="journals/a/B1"/></html>',
        b'<!DOCTYPE dblp SYSTEM "dblp.dtd"><dblp><article key="journals/a/B1"><author>M&uuml;ller</author></article></dblp>',
    ],
)
def test_xml_drift(body: bytes) -> None:
    call = lookup("journals/a/B1", 200, body)
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


def test_xml_external_entities_are_never_resolved() -> None:
    body = (
        b'<?xml version="1.0"?><!DOCTYPE dblp [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        b'<dblp><article key="journals/a/B1"><title>&xxe;</title><year>2000</year></article></dblp>'
    )
    call = lookup("journals/a/B1", 200, body)
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


def test_lookup_with_json_content_type_is_drift() -> None:
    call = lookup("journals/a/B1", 200, b"{}", JSON)
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


@pytest.mark.parametrize(
    ("status", "body", "headers", "outcome", "reason"),
    [
        (404, b"<title>dblp: error 404</title>", HTML, Outcome.NOT_FOUND, None),
        (404, b"<html>Not Found</html>", HTML, Outcome.UNAVAILABLE, UnavailableReason.UNEXPECTED_RESPONSE),
        (404, ANUBIS, HTML, Outcome.UNAVAILABLE, UnavailableReason.ANTI_BOT),
        (202, ANUBIS, HTML, Outcome.UNAVAILABLE, UnavailableReason.ANTI_BOT),
        (200, ANUBIS, HTML, Outcome.UNAVAILABLE, UnavailableReason.ANTI_BOT),
        (429, ANUBIS, HTML, Outcome.UNAVAILABLE, UnavailableReason.ANTI_BOT),
        (429, b"", (), Outcome.UNAVAILABLE, UnavailableReason.RATE_LIMITED),
        (503, ANUBIS, HTML, Outcome.UNAVAILABLE, UnavailableReason.SERVER_ERROR),
        (410, b"<html>dblp gone</html>", HTML, Outcome.UNAVAILABLE, UnavailableReason.UNEXPECTED_RESPONSE),
    ],
)
def test_lookup_status_table(
    status: int,
    body: bytes,
    headers: tuple[tuple[str, str], ...],
    outcome: Outcome,
    reason: UnavailableReason | None,
) -> None:
    call = lookup("journals/a/B1", status, body, headers)
    assert call.result.outcome is outcome
    assert call.result.unavailable_reason is reason


# ----------------------------------------------------------------------------- search quirks
def test_search_lists_and_objects_are_both_accepted() -> None:
    body = hits(
        info(
            authors={"author": {"@pid": "k/DonaldEKnuth", "text": "Donald Ervin Knuth"}},
            venue=["ICML", "PMLR"],
            ee=["https://arxiv.org/abs/2101.00001v2", "https://doi.org/10.1000/ABC"],
        ),
        info(key="conf/x/B20", authors={"author": "Plain Name"}, ee="https://example.org/x"),
    )
    first, second = search(body).result.records
    assert [a.family for a in first.authors] == ["Knuth"]
    assert first.container_title == "ICML" and first.short_container_titles == ("ICML", "PMLR")
    assert first.identifiers.doi == "10.1000/abc"
    assert first.identifiers.arxiv == "2101.00001" and first.identifiers.arxiv_version == 2
    assert [a.raw for a in second.authors] == ["Plain Name"]


def test_search_html_entities_in_titles_and_names() -> None:
    body = hits(
        info(title="But You Don&apos;t Need All Of It.", authors={"author": {"text": "Fran&ccedil;ois X"}})
    )
    (rec,) = search(body).result.records
    assert rec.title == "But You Don't Need All Of It"
    assert rec.authors[0].given == "François"


def test_search_unparseable_numbers_are_missing() -> None:
    (rec,) = search(hits(info(year="n.d."))).result.records
    assert rec.issued is None


def test_search_zero_hits_is_not_found_with_rule() -> None:
    call = search(hits(total="0"))
    assert call.result.outcome is Outcome.NOT_FOUND
    assert call.evidence[0].not_found_rule == SEARCH_NO_HITS
    assert call.evidence[0].json_paths_used == ("$.result.hits.@total",)


@pytest.mark.parametrize(
    "body",
    [
        {"result": {"hits": {"@total": 2}}},
        {"result": {"hits": {"@total": "3"}}},
        {"result": {"status": {"@code": "500"}, "hits": {"@total": "0"}}},
        {"result": {"hits": {"@total": "1", "hit": {"info": {"title": "x"}}}}},
        {"result": {"hits": {"@total": "1", "hit": "none"}}},
        {"result": {"hits": {"@total": "1", "hit": {"info": {"key": "conf/a/B", "authors": ["x"]}}}}},
        {"result": {"hits": {"@total": "1", "hit": {"info": {"key": "conf/a/B", "title": 5}}}}},
        {"hits": {}},
        [],
    ],
)
def test_search_drift(body: Any) -> None:
    assert search(body).result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


def test_search_non_json_is_drift_and_anubis_is_anti_bot() -> None:
    assert search(b"{", 200).result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE
    assert search(ANUBIS, 200, HTML).result.unavailable_reason is UnavailableReason.ANTI_BOT
    assert search(b"<html/>", 200, HTML).result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


# ----------------------------------------------------------------------------- relevance
def test_dblp_is_never_relevant_for_fabrication_coverage() -> None:
    path = REPO / "src" / "citeproof" / "data" / "verification" / "provider_relevance.yaml"
    table = YAML(typ="safe").load(path.read_text("utf-8"))
    assert set(table["relevant"]) == {k.value for k in WorkKind}
    assert all("dblp" not in providers for providers in table["relevant"].values())


def test_a_replay_sends_the_app_value_of_the_version_that_recorded_it() -> None:
    """DBLP's ``app=`` names the version, so a snapshot recorded by 0.1 is replayed with the
    requests 0.1 sent (pipeline.wiring.provider_context), not with this version's."""
    from citeproof import __version__
    from citeproof.config.models import CiteProofConfig
    from citeproof.pipeline.wiring import provider_context
    from citeproof.providers.dblp import app_value

    config = CiteProofConfig()
    assert provider_context(config, "dblp").tool_version == __version__
    recorded = provider_context(config, "dblp", tool_version="0.1.0")
    assert app_value(recorded.app_name, recorded.tool_version) == "CiteProof_0.1"
