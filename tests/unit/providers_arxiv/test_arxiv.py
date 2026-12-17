"""arXiv request building, privacy, Atom mapping, safe XML parsing and failures (no network)."""

from __future__ import annotations

from pathlib import Path

import pytest

from citeproof.errors import PrivacyViolation
from citeproof.model.enums import (
    IdentifierType,
    Outcome,
    ProviderRole,
    QueryField,
    RetrievalMode,
    UnavailableReason,
    WorkKind,
)
from citeproof.model.identifiers import Identifier
from citeproof.model.provider import PrivacyPolicy
from citeproof.providers.arxiv import DOI_RELATION, JOURNAL_REF_RELATION, NOT_FOUND_RULE, ArxivProvider
from citeproof.providers.base import ProviderCall, ProviderContext
from citeproof.providers.transport import (
    FIXTURE_TIME,
    FixtureTransport,
    HttpResponse,
    MemoTransport,
    PrivacyGuardTransport,
)
from citeproof.snapshot.recorder import RecordingTransport, SnapshotBuilder
from tests.support.http_fixtures import load_case, load_cases

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "http" / "arxiv"
CTX = ProviderContext(tool_version="0.1.0")
ATOM = (("content-type", "application/atom+xml; charset=utf-8"),)
ID = Identifier(type=IdentifierType.ARXIV, value="1706.03762")

_FEED = """<?xml version='1.0' encoding='UTF-8'?>
<feed xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/" xmlns:arxiv="http://arxiv.org/schemas/atom"
      xmlns="http://www.w3.org/2005/Atom">
  <opensearch:totalResults>{total}</opensearch:totalResults>
  {entries}
</feed>"""


def _entry(eid: str = "http://arxiv.org/abs/1706.03762v7", extra: str = "") -> str:
    return (
        f"<entry><id>{eid}</id><title>Attention\n   Is All You Need</title>"
        "<published>2017-06-12T17:57:34Z</published><updated>2023-08-02T00:41:18Z</updated>"
        f"<author><name>Ashish Vaswani</name></author>{extra}</entry>"
    )


def _call(body: bytes | str, status: int = 200, headers: tuple[tuple[str, str], ...] = ATOM) -> ProviderCall:
    req = ArxivProvider(FixtureTransport({}), CTX).lookup_request(ID)
    assert req is not None
    resp = HttpResponse(
        request_fingerprint=req.fingerprint(),
        status=status,
        headers=headers,
        body=body.encode() if isinstance(body, str) else body,
        retrieved_at=FIXTURE_TIME,
    )
    return ArxivProvider(FixtureTransport({req.fingerprint(): resp}), CTX).lookup_by_id(ID)


def _case(name: str) -> ProviderCall:
    case = load_case(FIXTURES / name)
    q = case.queries[0]
    assert q.identifier is not None
    return ArxivProvider(case.transport(), CTX).lookup_by_id(q.identifier)


# ----------------------------------------------------------------------------- capabilities
def test_capabilities_follow_the_terms_of_use() -> None:
    caps = ArxivProvider(FixtureTransport({}), CTX).capabilities()
    assert caps.role is ProviderRole.ID_REGISTRY and not caps.supports_search
    assert caps.lookup_id_types == (IdentifierType.ARXIV,)
    assert caps.rate_limit.min_interval_ms == 3000  # one request every three seconds
    assert caps.rate_limit.max_concurrency == 1  # a single connection
    assert caps.rate_limit.backoff_base_ms >= 10000  # arXiv 429s last minutes
    assert caps.max_batch == 1 and caps.attribution_required


# ----------------------------------------------------------------------------- requests
def test_lookup_request_sends_one_unversioned_id() -> None:
    req = ArxivProvider(FixtureTransport({}), CTX).lookup_request(ID)
    assert req is not None
    assert req.url == "https://export.arxiv.org/api/query"
    assert req.params == (("id_list", "1706.03762"),)
    assert req.queries[0].identifier == ID
    assert req.queries[0].fields_sent == (QueryField.IDENTIFIER,)


def test_relation_mode() -> None:
    req = ArxivProvider(FixtureTransport({}), CTX).lookup_request(ID, mode=RetrievalMode.RELATION)
    assert req is not None and req.queries[0].mode is RetrievalMode.RELATION


def test_lookup_related_sends_the_lookup_url_in_relation_mode() -> None:
    plain = ArxivProvider(FixtureTransport({}), CTX)
    lookup = plain.lookup_request(ID)
    related = plain.lookup_request(ID, mode=RetrievalMode.RELATION)
    assert lookup is not None and related is not None
    assert related.url == lookup.url
    resp = HttpResponse(
        request_fingerprint=related.fingerprint(),
        status=200,
        headers=ATOM,
        body=_FEED.format(total=1, entries=_entry()).encode(),
        retrieved_at=FIXTURE_TIME,
    )
    call = ArxivProvider(FixtureTransport({related.fingerprint(): resp}), CTX).lookup_related(ID)
    assert call.result.outcome is Outcome.FOUND
    assert call.result.query.mode is RetrievalMode.RELATION
    (rec,) = call.result.records
    assert rec.identifiers.arxiv == "1706.03762"


def test_unsupported_identifier_sends_nothing() -> None:
    inner = FixtureTransport({})
    call = ArxivProvider(inner, CTX).lookup_by_id(Identifier(type=IdentifierType.DOI, value="10.1234/x"))
    assert call.result.unavailable_reason is UnavailableReason.UNSUPPORTED
    assert call.evidence == () and inner.calls == []


def test_search_is_unsupported() -> None:
    from citeproof.model.enums import Confidence
    from citeproof.model.provider import OutboundQuery

    q = OutboundQuery(
        provider="arxiv", mode=RetrievalMode.SEARCH, title="T", title_confidence=Confidence.HIGH
    )
    call = ArxivProvider(FixtureTransport({}), CTX).search(q)
    assert call.result.unavailable_reason is UnavailableReason.UNSUPPORTED


# ----------------------------------------------------------------------------- privacy (ADR-019)
def test_arxiv_ids_are_not_sent_when_privacy_excludes_them() -> None:
    inner = FixtureTransport({})
    policy = PrivacyPolicy(allowed_identifier_types=(IdentifierType.DOI,))
    with pytest.raises(PrivacyViolation):
        ArxivProvider(PrivacyGuardTransport(inner, policy), CTX).lookup_by_id(ID)
    assert inner.calls == []


def test_arxiv_ids_are_sent_under_the_default_policy() -> None:
    case = load_case(FIXTURES / "found")
    call = ArxivProvider(PrivacyGuardTransport(case.transport(), PrivacyPolicy()), CTX).lookup_by_id(ID)
    assert call.result.outcome is Outcome.FOUND


# ----------------------------------------------------------------------------- recorded cases
def test_found_mapping() -> None:
    call = _case("found")
    (rec,) = call.result.records
    assert rec.provider_record_id == "1706.03762"
    assert rec.identifiers.arxiv == "1706.03762" and rec.identifiers.arxiv_version == 7
    assert rec.identifiers.doi is None
    assert rec.title == "Attention Is All You Need"
    assert rec.authors[0].family == "Vaswani" and rec.authors[0].given == "Ashish"
    assert len(rec.authors) == 8
    assert rec.issued is not None and (rec.issued.year, rec.issued.month, rec.issued.day) == (2017, 6, 12)
    assert rec.year_set == (2017, 2023)
    assert rec.work_kind is WorkKind.PREPRINT
    assert rec.relations == ()
    (ev,) = call.evidence
    assert ev.response_media_type == "application/atom+xml"
    assert "/atom:feed/atom:entry[1]/atom:title" in ev.json_paths_used
    assert rec.evidence.json_paths == ev.json_paths_used


def test_published_doi_becomes_a_version_relation_not_the_records_doi() -> None:
    call = _case("found_with_doi")
    (rec,) = call.result.records
    assert rec.identifiers.arxiv == "hep-th/9711200" and rec.identifiers.arxiv_version == 3
    assert rec.identifiers.doi is None
    (rel,) = rec.relations
    assert rel.type == DOI_RELATION
    assert rel.target == Identifier(type=IdentifierType.DOI, value="10.1023/a:1026654312961")
    assert rel.evidence.json_paths == ("/atom:feed/atom:entry[1]/arxiv:doi",)
    assert rel.evidence.evidence_id == call.evidence[0].evidence_id


def test_total_results_zero_is_not_found() -> None:
    call = _case("not_found")
    assert call.result.outcome is Outcome.NOT_FOUND
    assert call.evidence[0].not_found_rule == NOT_FOUND_RULE
    assert call.evidence[0].json_paths_used == ("/atom:feed/opensearch:totalResults",)


@pytest.mark.parametrize("name", ["server_error", "error_entry"])
def test_error_entries_are_server_errors(name: str) -> None:
    call = _case(name)
    assert call.result.outcome is Outcome.UNAVAILABLE
    assert call.result.unavailable_reason is UnavailableReason.SERVER_ERROR


def test_xxe_entities_are_never_resolved() -> None:
    call = _case("xxe")
    (rec,) = call.result.records
    assert rec.title == "Attention Is All You Need"  # the &xxe; and &remote; references add nothing
    assert "root:" not in (rec.title or "")


# ----------------------------------------------------------------------------- synthetic bodies
def test_error_entry_with_400_is_a_server_error_never_not_found() -> None:
    body = _FEED.format(
        total=1,
        entries="<entry><id>https://arxiv.org/api/errors#incorrect_id_format_for_1706.03762</id>"
        "<title>Error</title><summary>incorrect id format for 1706.03762</summary></entry>",
    )
    call = _call(body, status=400)
    assert call.result.unavailable_reason is UnavailableReason.SERVER_ERROR


def test_400_without_error_entry_is_unexpected() -> None:
    call = _call(_FEED.format(total=0, entries=""), status=400)
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


def test_404_is_unexpected_never_not_found() -> None:
    call = _call(b"Not Found", status=404, headers=(("content-type", "text/plain"),))
    assert call.result.outcome is Outcome.UNAVAILABLE
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


def test_zero_total_with_entries_is_unexpected() -> None:
    call = _call(_FEED.format(total=0, entries=_entry()))
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


def test_entry_is_matched_by_base_id_among_several() -> None:
    entries = _entry("http://arxiv.org/abs/1512.03385v1") + _entry("http://arxiv.org/abs/1706.03762v2")
    call = _call(_FEED.format(total=2, entries=entries))
    (rec,) = call.result.records
    assert rec.identifiers.arxiv_version == 2
    assert "/atom:feed/atom:entry[2]/atom:id" in rec.evidence.json_paths


def test_invalid_doi_in_arxiv_doi_is_ignored() -> None:
    call = _call(_FEED.format(total=1, entries=_entry(extra="<arxiv:doi>not a doi</arxiv:doi>")))
    (rec,) = call.result.records
    assert rec.relations == ()


_JOURNAL_REF_PATH = "/atom:feed/atom:entry[1]/arxiv:journal_ref"


@pytest.mark.parametrize(
    ("journal_ref", "doi"),
    [
        ("Phys. Rev. D 58, 046004 (1998), doi:10.1103/PhysRevD.58.046004", "10.1103/physrevd.58.046004"),
        ("J. Stat. Mech. (2020) https://doi.org/10.1088/1742-5468/ab3a2b", "10.1088/1742-5468/ab3a2b"),
        # arXiv's own DataCite DOI is never the published version; the next DOI is taken
        ("doi:10.48550/arXiv.1706.03762; doi:10.5555/journal.1", "10.5555/journal.1"),
    ],
    ids=["doi-prefix", "resolver-url", "skips-arxiv-doi"],
)
def test_doi_in_journal_ref_is_a_preprint_of_relation(journal_ref: str, doi: str) -> None:
    extra = f"<arxiv:journal_ref>{journal_ref}</arxiv:journal_ref>"
    call = _call(_FEED.format(total=1, entries=_entry(extra=extra)))
    (rec,) = call.result.records
    assert rec.identifiers.doi is None  # never the record's own DOI
    (rel,) = rec.relations
    assert rel.type == JOURNAL_REF_RELATION
    assert rel.target == Identifier(type=IdentifierType.DOI, value=doi)
    assert rel.evidence.json_paths == (_JOURNAL_REF_PATH,)
    assert _JOURNAL_REF_PATH in rec.evidence.json_paths


@pytest.mark.parametrize(
    "journal_ref",
    [
        "Adv.Theor.Math.Phys.2:231-252,1998",  # free text: not read
        "doi:10.48550/arXiv.1706.03762",  # only arXiv's own DOI
        "",
    ],
    ids=["free-text", "only-arxiv-doi", "empty"],
)
def test_journal_ref_without_a_publication_doi_gives_no_relation(journal_ref: str) -> None:
    extra = f"<arxiv:journal_ref>{journal_ref}</arxiv:journal_ref>"
    (rec,) = _call(_FEED.format(total=1, entries=_entry(extra=extra))).result.records
    assert rec.relations == ()
    assert _JOURNAL_REF_PATH not in rec.evidence.json_paths


def test_arxiv_doi_takes_precedence_over_journal_ref() -> None:
    extra = (
        "<arxiv:doi>10.5555/from.doi</arxiv:doi>"
        "<arxiv:journal_ref>J. Foo 1 (2020) doi:10.5555/from.journal.ref</arxiv:journal_ref>"
    )
    (rec,) = _call(_FEED.format(total=1, entries=_entry(extra=extra))).result.records
    (rel,) = rec.relations
    assert (rel.type, rel.target.value) == (DOI_RELATION, "10.5555/from.doi")
    assert _JOURNAL_REF_PATH not in rec.evidence.json_paths


@pytest.mark.parametrize(
    ("published", "updated", "issued", "years"),
    [
        ("2017-06-12T17:57:34Z", "2023-08-02T00:41:18Z", (2017, 6, 12), (2017, 2023)),
        ("not a date", "2023-08-02T00:41:18Z", None, (2023,)),
        ("2017-13-12T00:00:00Z", "2017-02-30T00:00:00Z", None, (2017,)),  # month 13 is no date
        ("0000-01-01T00:00:00Z", "", None, ()),
    ],
    ids=["both", "unparseable-published", "out-of-range-month", "year-zero"],
)
def test_dates_outside_the_calendar_are_dropped(
    published: str, updated: str, issued: tuple[int, int, int] | None, years: tuple[int, ...]
) -> None:
    entry = (
        "<entry><id>http://arxiv.org/abs/1706.03762v7</id><title>Attention Is All You Need</title>"
        f"<published>{published}</published><updated>{updated}</updated>"
        "<author><name>Ashish Vaswani</name></author></entry>"
    )
    (rec,) = _call(_FEED.format(total=1, entries=entry)).result.records
    got = None if rec.issued is None else (rec.issued.year, rec.issued.month, rec.issued.day)
    assert got == issued
    assert rec.year_set == years
    assert ("/atom:feed/atom:entry[1]/atom:published" in rec.evidence.json_paths) is (issued is not None)


def test_comments_and_processing_instructions_add_no_text() -> None:
    entry = (
        "<entry><id>http://arxiv.org/abs/1706.03762v7</id>"
        "<title>Attention <!-- hidden --> Is <?pi skip?>All <b>You</b> Need</title>"
        "<published>2017-06-12T17:57:34Z</published></entry>"
    )
    (rec,) = _call(_FEED.format(total=1, entries=entry)).result.records
    assert rec.title == "Attention Is All You Need"
    assert rec.authors == ()
    assert "/atom:feed/atom:entry[1]/atom:author/atom:name" not in rec.evidence.json_paths


@pytest.mark.parametrize(
    "body",
    [b"", b"<feed", b"<rss version='2.0'><channel/></rss>", b'{"json": true}'],
    ids=["empty", "truncated", "not-atom", "json"],
)
def test_unparseable_or_foreign_bodies_are_unexpected(body: bytes) -> None:
    call = _call(body)
    assert call.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


def test_billion_laughs_is_not_expanded() -> None:
    body = (
        "<?xml version='1.0'?><!DOCTYPE feed ["
        '<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">'
        '<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;"><!ENTITY d "&c;&c;&c;&c;&c;&c;&c;&c;&c;&c;">]>'
        + _FEED.split("?>", 1)[1].format(total=1, entries=_entry(extra=""))
    ).replace("<title>Attention", "<title>&d;Attention")
    call = _call(body)
    (rec,) = call.result.records
    assert rec.title == "Attention Is All You Need"


def test_html_challenge_and_plain_html() -> None:
    html = (("content-type", "text/html; charset=UTF-8"),)
    challenge = _call(b"<html><title>Making sure you're not a bot!</title>anubis</html>", headers=html)
    assert challenge.result.unavailable_reason is UnavailableReason.ANTI_BOT
    plain = _call(b"<html><body>down for maintenance</body></html>", headers=html)
    assert plain.result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE


# ----------------------------------------------------------------------------- integration
def test_evidence_points_at_the_recorded_exchange_through_the_stack() -> None:
    for case in load_cases(FIXTURES):
        sink = SnapshotBuilder()
        stack = MemoTransport(
            PrivacyGuardTransport(RecordingTransport(case.transport(), sink), PrivacyPolicy())
        )
        q = case.queries[0]
        assert q.identifier is not None
        call = ArxivProvider(stack, CTX).lookup_by_id(q.identifier)
        for ev in call.evidence:
            assert ev.request_fingerprint is not None
            exchange = sink.exchange(ev.request_fingerprint)
            assert exchange is not None and ev.exchange_id == exchange.exchange_id, case.name
