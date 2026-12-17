"""doi.org/ra resolver : batching, per-DOI evidence, goldens and tri-state edge cases."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from citeproof.model.enums import IdentifierType, Outcome, ProviderRole, RetrievalMode, UnavailableReason
from citeproof.model.provider import PrivacyPolicy
from citeproof.providers.base import ProviderContext
from citeproof.providers.doi_ra import (
    BASE_URL,
    DOES_NOT_EXIST,
    MAX_BATCH,
    MAX_PATH_CHARS,
    NOT_FOUND_RULE,
    DoiRaResolver,
    batch_slices,
    chunk_dois,
    encode_doi,
)
from citeproof.providers.transport import (
    FIXTURE_TIME,
    FixtureAnswer,
    FixtureTransport,
    HttpResponse,
    PrivacyGuardTransport,
)
from tests.support.golden import assert_golden
from tests.support.http_fixtures import StrictFixtureTransport, load_cases
from tests.support.provider_conformance import invoke

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "http" / "doi_ra"
GOLDEN = Path(__file__).resolve().parent / "golden"
CASES = {c.name: c for c in load_cases(FIXTURES)}
CTX = ProviderContext(tool_version="0.1.0")

NATURE = "10.1038/nature14539"
ARXIV = "10.48550/arxiv.1706.03762"
MISSING = "10.9999/doesnotexist.xyz"


def _resolver(transport: Any = None) -> DoiRaResolver:
    return DoiRaResolver(transport if transport is not None else StrictFixtureTransport(()), CTX)


def _response(
    chunk: tuple[str, ...], status: int, body: Any, ctype: str = "application/json"
) -> HttpResponse:
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    return HttpResponse(
        request_fingerprint=_resolver().build_request(chunk).fingerprint(),
        status=status,
        headers=(("content-type", ctype),) if ctype else (),
        body=data,
        retrieved_at=FIXTURE_TIME,
    )


def _transport(answers: dict[tuple[str, ...], FixtureAnswer]) -> FixtureTransport:
    return FixtureTransport(
        {_resolver().build_request(chunk).fingerprint(): a for chunk, a in answers.items()}
    )


# ----------------------------------------------------------------------------- goldens
@pytest.mark.parametrize("case", sorted(CASES), ids=sorted(CASES))
def test_mapping_golden(case: str) -> None:
    run = invoke(_resolver, CASES[case])
    assert_golden(run.canonical(), GOLDEN / f"{case}.json")


@pytest.mark.parametrize("case", sorted(CASES), ids=sorted(CASES))
def test_rebuilt_request_has_recorded_fingerprint(case: str) -> None:
    recorded = CASES[case].exchanges[0].recorded
    dois = tuple(q.identifier.value for q in recorded.request.queries if q.identifier is not None)
    assert chunk_dois(dois) == (dois,)
    rebuilt = _resolver().build_request(dois)
    assert rebuilt.fingerprint() == recorded.request_fingerprint
    assert rebuilt.sanitized_url() == recorded.sanitized_url


def test_recorded_batch_outcomes() -> None:
    run = invoke(_resolver, CASES["mixed_batch"])
    assert [(r.doi, r.outcome, r.agency) for r in run.ra_results] == [
        (NATURE, Outcome.FOUND, "Crossref"),
        (ARXIV, Outcome.FOUND, "DataCite"),
        (MISSING, Outcome.NOT_FOUND, None),
    ]
    # one evidence record per DOI, all interpreting the same exchange
    assert len(run.ra_evidence) == 3
    assert len({e.exchange_id for e in run.ra_evidence}) == 1
    by_id = {e.evidence_id: e for e in run.ra_evidence}
    nf = by_id[run.ra_results[2].evidence_id or ""]
    assert nf.not_found_rule == NOT_FOUND_RULE and nf.json_paths_used == ("$[2].DOI", "$[2].status")
    assert nf.query_interpretation == f"doi:{MISSING}"
    assert by_id[run.ra_results[0].evidence_id or ""].json_paths_used == ("$[0].DOI", "$[0].RA")


def test_comma_inside_doi_is_encoded() -> None:
    req = _resolver().build_request(("10.1000/a,b", NATURE))
    assert req.url == f"{BASE_URL}10.1000/a%2Cb,{NATURE}"
    run = invoke(_resolver, CASES["comma_in_doi"])
    assert [r.outcome for r in run.ra_results] == [Outcome.NOT_FOUND, Outcome.FOUND]


# ----------------------------------------------------------------------------- batching
def test_chunks_are_sorted_unique_and_bounded() -> None:
    dois = (*(f"10.1234/x{i:03d}" for i in reversed(range(45))), "10.1234/x000")
    chunks = chunk_dois(dois)
    assert [len(c) for c in chunks] == [MAX_BATCH, MAX_BATCH, 5]
    flat = [d for c in chunks for d in c]
    assert flat == sorted(set(dois))


def test_chunks_respect_path_length() -> None:
    long = tuple(f"10.1234/{'a' * 400}{i}" for i in range(10))
    chunks = chunk_dois(long)
    assert len(chunks) > 1
    for c in chunks:
        assert len(",".join(encode_doi(d) for d in c)) <= MAX_PATH_CHARS
    assert [d for c in chunks for d in c] == sorted(long)


def test_ceil_n_over_max_batch_requests() -> None:
    dois = tuple(f"10.1234/x{i}" for i in range(2 * MAX_BATCH + 1))
    answers: dict[tuple[str, ...], FixtureAnswer] = {
        c: _response(c, 200, [{"DOI": d, "RA": "Crossref"} for d in c]) for c in chunk_dois(dois)
    }
    transport = _transport(answers)
    results, evidence = _resolver(transport).resolve(dois)
    assert len(transport.calls) == 3
    assert all(r.outcome is Outcome.FOUND and r.agency == "Crossref" for r in results)
    assert len(evidence) == len(dois)


def test_output_order_equals_input_order_with_duplicates() -> None:
    chunk = (NATURE, MISSING)
    transport = _transport(
        {
            chunk: _response(
                chunk, 200, [{"DOI": NATURE, "RA": "Crossref"}, {"DOI": MISSING, "status": DOES_NOT_EXIST}]
            )
        }
    )
    results, evidence = _resolver(transport).resolve((MISSING, NATURE, MISSING))
    assert [(r.doi, r.outcome) for r in results] == [
        (MISSING, Outcome.NOT_FOUND),
        (NATURE, Outcome.FOUND),
        (MISSING, Outcome.NOT_FOUND),
    ]
    assert results[0] == results[2]
    assert len(transport.calls) == 1 and len(evidence) == 2


def test_non_canonical_values_are_unsupported_and_not_sent() -> None:
    transport = FixtureTransport({})
    results, evidence = _resolver(transport).resolve(("10.1038/NATURE14539", "doi:10.1/x", ""))
    assert all(r.outcome is Outcome.UNAVAILABLE for r in results)
    assert all(
        r.unavailable_reason is UnavailableReason.UNSUPPORTED and r.evidence_id is None for r in results
    )
    assert evidence == () and transport.calls == []


def test_empty_input() -> None:
    assert _resolver(FixtureTransport({})).resolve(()) == ((), ())


def test_one_failing_chunk_does_not_affect_another() -> None:
    dois = tuple(f"10.1234/x{i:02d}" for i in range(MAX_BATCH + 2))
    first, second = chunk_dois(dois)
    transport = _transport(
        {
            first: _response(first, 200, [{"DOI": d, "RA": "DataCite"} for d in first]),
            second: UnavailableReason.TIMEOUT,
        }
    )
    results, evidence = _resolver(transport).resolve(dois)
    assert [r.outcome for r in results[:MAX_BATCH]] == [Outcome.FOUND] * MAX_BATCH
    assert [r.unavailable_reason for r in results[MAX_BATCH:]] == [UnavailableReason.TIMEOUT] * 2
    timeout_ev = [e for e in evidence if e.http_status is None]
    assert len(timeout_ev) == 1 and timeout_ev[0].retrieved_at == FIXTURE_TIME
    assert results[-1].evidence_id == timeout_ev[0].evidence_id


# ----------------------------------------------------------------------------- answer shapes
def _resolve_one(
    body: Any, status: int = 200, ctype: str = "application/json", dois: tuple[str, ...] = (NATURE,)
) -> Any:
    transport = _transport({dois: _response(dois, status, body, ctype)})
    return _resolver(transport).resolve(dois)


def test_echo_is_compared_case_insensitively() -> None:
    results, _ = _resolve_one([{"DOI": "10.1038/NATURE14539", "RA": "Crossref"}])
    assert results[0].outcome is Outcome.FOUND


def test_absent_from_answer_is_unavailable_never_not_found() -> None:
    """doi.org answers every DOI it is sent: an omitted DOI (or an empty list) is an
    inconsistent answer, which must never become a 'DOI does not exist' fact."""
    results, evidence = _resolve_one([{"DOI": NATURE, "RA": "Crossref"}], dois=(NATURE, MISSING))
    assert [r.outcome for r in results] == [Outcome.FOUND, Outcome.UNAVAILABLE]
    assert results[1].unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE
    absent = next(e for e in evidence if e.evidence_id == results[1].evidence_id)
    assert absent.not_found_rule is None and absent.json_paths_used == ("$[*].DOI",)
    results, _ = _resolve_one([])
    assert results[0].outcome is Outcome.UNAVAILABLE


@pytest.mark.parametrize(
    "entries",
    [
        [{"DOI": NATURE, "status": "Invalid DOI"}],
        [{"DOI": NATURE, "status": "DOI does not exist", "RA": "Crossref"}],
        [{"DOI": NATURE}],
        [{"DOI": NATURE, "RA": ""}],
        [{"DOI": NATURE, "RA": "Crossref"}, {"DOI": NATURE, "status": DOES_NOT_EXIST}],
    ],
)
def test_unknown_or_contradictory_entries_are_unexpected(entries: list[dict[str, Any]]) -> None:
    results, evidence = _resolve_one(entries)
    assert results[0].outcome is Outcome.UNAVAILABLE
    assert results[0].unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE
    assert evidence[0].http_status == 200


def test_identical_duplicate_entries_are_accepted() -> None:
    results, _ = _resolve_one([{"DOI": NATURE, "RA": "Crossref"}, {"DOI": NATURE, "RA": "Crossref"}])
    assert results[0].outcome is Outcome.FOUND and results[0].agency == "Crossref"


@pytest.mark.parametrize(
    ("status", "body", "ctype", "reason"),
    [
        (200, {"DOI": NATURE, "RA": "Crossref"}, "application/json", UnavailableReason.UNEXPECTED_RESPONSE),
        (200, [NATURE], "application/json", UnavailableReason.UNEXPECTED_RESPONSE),
        (200, [{"doi": NATURE, "RA": "Crossref"}], "application/json", UnavailableReason.UNEXPECTED_RESPONSE),
        (200, b"\xff\xfe", "application/json", UnavailableReason.UNEXPECTED_RESPONSE),
        (200, b"<html>challenge</html>", "text/html", UnavailableReason.ANTI_BOT),
        (
            404,
            [{"DOI": NATURE, "status": DOES_NOT_EXIST}],
            "application/json",
            UnavailableReason.UNEXPECTED_RESPONSE,
        ),
        (400, b"bad", "text/plain", UnavailableReason.UNEXPECTED_RESPONSE),
        (202, b"", "", UnavailableReason.ANTI_BOT),
        (301, b"", "", UnavailableReason.UNEXPECTED_RESPONSE),
        (401, b"", "", UnavailableReason.AUTH_REQUIRED),
        (403, b"", "", UnavailableReason.BLOCKED),
        (429, b"", "", UnavailableReason.RATE_LIMITED),
        (502, b"", "", UnavailableReason.SERVER_ERROR),
    ],
)
def test_batch_failures_make_every_doi_unavailable(
    status: int, body: Any, ctype: str, reason: UnavailableReason
) -> None:
    results, evidence = _resolve_one(body, status, ctype, dois=(NATURE, MISSING))
    assert [r.unavailable_reason for r in results] == [reason, reason]
    assert len(evidence) == 1 and evidence[0].outcome is Outcome.UNAVAILABLE
    assert all(r.evidence_id == evidence[0].evidence_id for r in results)


# ----------------------------------------------------------------------------- slices
def test_batch_slices_rebuild_singleton_answers() -> None:
    case = CASES["mixed_batch"]
    exchange = case.exchanges[0]
    response = exchange.answers[0]
    assert isinstance(response, HttpResponse)
    slices = batch_slices(exchange.recorded.request, response)
    assert [s.queries[0].identifier.value for s, _ in slices if s.queries[0].identifier] == [
        NATURE,
        ARXIV,
        MISSING,
    ]
    batch_results, _ = _resolver(case.transport()).resolve((NATURE, ARXIV, MISSING))
    for (req, body), expected in zip(slices, batch_results, strict=True):
        doi = req.queries[0].identifier.value if req.queries[0].identifier else ""
        assert req.fingerprint() == _resolver().build_request((doi,)).fingerprint()
        single = HttpResponse(
            request_fingerprint=req.fingerprint(),
            status=200,
            headers=response.headers,
            body=body,
            retrieved_at=FIXTURE_TIME,
        )
        results, _ = _resolver(FixtureTransport({req.fingerprint(): single})).resolve((doi,))
        assert (results[0].outcome, results[0].agency) == (expected.outcome, expected.agency)


def test_batch_slices_of_absent_doi_and_bad_answers() -> None:
    chunk = (NATURE, MISSING)
    req = _resolver().build_request(chunk)
    ok = _response(chunk, 200, [{"DOI": NATURE, "RA": "Crossref"}])
    slices = dict((s.url, b) for s, b in batch_slices(req, ok))
    assert BASE_URL + MISSING not in slices  # nothing is cached for an omitted DOI
    assert json.loads(slices[BASE_URL + NATURE]) == [{"DOI": NATURE, "RA": "Crossref"}]
    assert batch_slices(req, _response(chunk, 503, b"")) == ()
    assert batch_slices(req, _response(chunk, 200, {"not": "a list"})) == ()


# ----------------------------------------------------------------------------- capabilities, privacy
def test_capabilities() -> None:
    caps = _resolver().capabilities()
    assert caps.name == "doi_ra" and caps.adapter_version == DoiRaResolver.adapter_version
    assert caps.role is ProviderRole.REGISTRATION_AGENCY and not caps.supports_search
    assert caps.batch_absence_means == "unknown"
    assert caps.max_batch == MAX_BATCH
    assert caps.lookup_id_types == (IdentifierType.DOI,)
    assert caps.rate_limit.min_interval_ms == 500  # 2 requests per second
    assert caps.key_requirement == "none"


def test_requests_carry_one_doi_query_each_and_pass_the_privacy_guard() -> None:
    req = _resolver().build_request((NATURE, MISSING))
    assert [q.identifier.value for q in req.queries if q.identifier] == [NATURE, MISSING]
    assert all(q.mode is RetrievalMode.IDENTIFIER_LOOKUP and q.provider == "doi_ra" for q in req.queries)
    assert req.credentials == () and req.params == ()
    guard = PrivacyGuardTransport(CASES["found"].transport(), PrivacyPolicy())
    results, _ = _resolver(guard).resolve((NATURE,))
    assert results[0].outcome is Outcome.FOUND
