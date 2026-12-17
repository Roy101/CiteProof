"""Shared provider conformance suite (the common provider acceptance).

Every provider's tests instantiate it with its recorded fixture directory::

    # tests/unit/providers_crossref/test_conformance.py
    from tests.support.provider_conformance import ProviderConformanceSuite

    class TestCrossrefConformance(ProviderConformanceSuite):
        fixture_dir = FIXTURES / "http" / "crossref"

        def make_provider(self, transport: Transport) -> Provider:
            return CrossrefProvider(transport, ProviderContext(tool_version="0.1.0"))

The suite runs each case (``tests/support/http_fixtures.py`` format) through the provider
over a :class:`~tests.support.http_fixtures.StrictFixtureTransport` and asserts:

* the provider rebuilds exactly the recorded requests (fingerprints; nothing unused);
* the outcome, unavailable reason and ``not_found_rule`` the case's ``NOTE.md`` expects;
* 429, 5xx, 401, 403, 3xx, 202, timeouts and network errors never give NOT_FOUND (the
  recorded failure fixtures, plus every single-request FOUND/NOT_FOUND case re-answered
  with each of those statuses);
* every ``LookupResult`` is backed by evidence, except disabled/unsupported/privacy_blocked;
* ``ProviderCall`` evidence ids match, evidence ids are content hashes and every HTTP
  evidence points at the exchange of a recorded answer;
* FOUND records cite evidence of the same call, with non-empty ``json_paths``;
* relations and updates are sorted;
* capabilities are valid and ``response_headers_read`` is on the allow-list;
* the provider never reads the clock (``retrieved_at`` comes from the response);
* two invocations give byte-identical output;
* the fixture set covers :data:`~tests.support.http_fixtures.REQUIRED_KINDS`.

The checks are plain functions raising ``AssertionError`` so they can be reused (and are
self-tested) outside the class. The suite covers HTTP providers (:class:`Provider`) and
the doi.org/ra resolver (:class:`RegistrationAgencyResolver`); dataset providers have
their own integration tests .
"""

from __future__ import annotations

import abc
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar

import pytest

from citeproof.model.base import canonical_dumps
from citeproof.model.enums import EvidenceKind, Outcome, UnavailableReason
from citeproof.model.evidence import Evidence
from citeproof.model.provider import NO_EVIDENCE_REASONS, LookupResult, relation_sort_key, update_sort_key
from citeproof.model.snapshot import is_allowed_response_header
from citeproof.providers.base import (
    Provider,
    ProviderCall,
    ProviderCapabilities,
    RaResult,
    RegistrationAgencyResolver,
)
from citeproof.providers.transport import (
    FIXTURE_TIME,
    HttpResponse,
    Transport,
    TransportError,
    exchange_for_error,
    exchange_for_response,
)
from tests.support.http_fixtures import (
    REQUIRED_KINDS,
    FixtureCase,
    RecordedExchange,
    StrictFixtureTransport,
    load_cases,
)

__all__ = [
    "FORCED_UNAVAILABLE",
    "SENTINEL_TIME",
    "CaseRun",
    "ProviderConformanceSuite",
    "ProviderFactory",
    "ProviderLike",
    "check_capabilities",
    "check_case",
    "check_forced_unavailable",
    "check_html_challenge",
    "check_required_kinds",
    "invoke",
    "mutate_case",
]

ProviderLike = Provider | RegistrationAgencyResolver
ProviderFactory = Callable[[Transport], ProviderLike]

#: Every response the suite serves carries this ``retrieved_at``; evidence must echo it.
SENTINEL_TIME = datetime(2001, 2, 3, 4, 5, 6, tzinfo=UTC)

#: Answers that must map to UNAVAILABLE with this reason (providers/base.py table).
FORCED_UNAVAILABLE: tuple[tuple[str, int | UnavailableReason, UnavailableReason], ...] = (
    ("429", 429, UnavailableReason.RATE_LIMITED),
    ("500", 500, UnavailableReason.SERVER_ERROR),
    ("502", 502, UnavailableReason.SERVER_ERROR),
    ("503", 503, UnavailableReason.SERVER_ERROR),
    ("401", 401, UnavailableReason.AUTH_REQUIRED),
    ("403", 403, UnavailableReason.BLOCKED),
    ("301", 301, UnavailableReason.UNEXPECTED_RESPONSE),
    ("202", 202, UnavailableReason.ANTI_BOT),
    ("timeout", UnavailableReason.TIMEOUT, UnavailableReason.TIMEOUT),
    ("network_error", UnavailableReason.NETWORK_ERROR, UnavailableReason.NETWORK_ERROR),
)


def _forces_unavailable(status: int) -> bool:
    return status in (202, 401, 403, 429) or 300 <= status < 400 or status >= 500


# ----------------------------------------------------------------------------- running a case
@dataclass(frozen=True)
class CaseRun:
    """What one invocation produced: provider calls, or RA results plus their evidence."""

    case: FixtureCase
    provider: ProviderLike
    transport: StrictFixtureTransport
    calls: tuple[ProviderCall, ...] = ()
    ra_results: tuple[RaResult, ...] = ()
    ra_evidence: tuple[Evidence, ...] = ()

    @property
    def evidence(self) -> tuple[Evidence, ...]:
        if isinstance(self.provider, RegistrationAgencyResolver):
            return self.ra_evidence
        return tuple(e for c in self.calls for e in c.evidence)

    def canonical(self) -> bytes:
        """All output (VOLATILE fields included) as canonical JSON bytes."""
        payload: dict[str, Any] = {
            "calls": [c.model_dump(mode="json") for c in self.calls],
            "ra_results": [r.model_dump(mode="json") for r in self.ra_results],
            "ra_evidence": [e.model_dump(mode="json") for e in self.ra_evidence],
        }
        return canonical_dumps(payload)


def invoke(
    factory: ProviderFactory,
    case: FixtureCase,
    *,
    exchanges: Sequence[RecordedExchange] | None = None,
    retrieved_at: datetime = SENTINEL_TIME,
) -> CaseRun:
    """Run ``case`` through a fresh provider over a fresh strict transport."""
    transport = StrictFixtureTransport(
        exchanges if exchanges is not None else case.exchanges, retrieved_at=retrieved_at
    )
    provider = factory(transport)
    queries = case.queries
    call = case.call
    if isinstance(provider, RegistrationAgencyResolver):
        dois = tuple(q.identifier.value for q in queries if q.identifier is not None)
        results, evidence = provider.resolve(dois)
        return CaseRun(case, provider, transport, ra_results=tuple(results), ra_evidence=tuple(evidence))
    if call == "search":
        calls: tuple[ProviderCall, ...] = (provider.search(queries[0]),)
    elif call == "lookup_batch":
        calls = tuple(provider.lookup_batch(tuple(q.identifier for q in queries if q.identifier is not None)))
    elif call == "lookup_by_id":
        identifier = queries[0].identifier
        assert identifier is not None, f"{case.id}: lookup_by_id needs an identifier query"
        calls = (provider.lookup_by_id(identifier),)
    else:
        raise AssertionError(f"{case.id}: call {call!r} needs a RegistrationAgencyResolver")
    return CaseRun(case, provider, transport, calls=calls)


def mutate_case(case: FixtureCase, answer: int | UnavailableReason) -> tuple[RecordedExchange, ...]:
    """The case's exchanges with every answer replaced by ``answer`` (a status or transport error).

    A replacement status keeps the first recorded response's headers and body, so only
    the status differs (the provider must not read a 503 error page as a record).
    """
    out: list[RecordedExchange] = []
    for e in case.exchanges:
        if isinstance(answer, UnavailableReason):
            out.append(RecordedExchange(e.directory, e.recorded, (answer,)))
            continue
        template = next((a for a in e.answers if isinstance(a, HttpResponse)), None)
        resp = HttpResponse(
            request_fingerprint=e.fingerprint,
            status=answer,
            headers=template.headers if template is not None else (("content-type", "text/html"),),
            body=template.body if template is not None else b"<html>error</html>",
            retrieved_at=FIXTURE_TIME,
        )
        out.append(RecordedExchange(e.directory, e.recorded, (resp,)))
    return tuple(out)


# ----------------------------------------------------------------------------- checks
def check_capabilities(provider: ProviderLike) -> None:
    """Capabilities validate, name the provider, and only read allow-listed headers."""
    if isinstance(provider, RegistrationAgencyResolver):
        assert provider.name == "doi_ra", provider.name
        assert provider.adapter_version, "adapter_version must be set"
        return
    caps = provider.capabilities()
    assert isinstance(caps, ProviderCapabilities)
    ProviderCapabilities.model_validate(caps.model_dump())
    assert caps.name == provider.name, f"capabilities().name {caps.name!r} != {provider.name!r}"
    assert caps.adapter_version == provider.adapter_version, "capabilities().adapter_version differs"
    bad = [h for h in caps.response_headers_read if not is_allowed_response_header(h) or h != h.lower()]
    assert not bad, f"response_headers_read not on the recorded allow-list: {bad}"


def check_required_kinds(
    cases: Sequence[FixtureCase], required: Sequence[str] = tuple(REQUIRED_KINDS)
) -> None:
    """Every required case kind has at least one fixture."""
    kinds = {c.note.kind for c in cases}
    missing = sorted(set(required) - kinds)
    assert not missing, f"fixture kinds missing: {missing} (have {sorted(kinds)})"


def _possible_exchange_ids(exchanges: Sequence[RecordedExchange], retrieved_at: datetime) -> set[str]:
    ids: set[str] = set()
    for e in exchanges:
        for a in e.answers:
            if isinstance(a, HttpResponse):
                ids.add(exchange_for_response(e.recorded.request, a).exchange_id)
            else:
                ids.add(exchange_for_error(e.recorded.request, TransportError(a)).exchange_id)
    return ids


def _results(run: CaseRun) -> list[tuple[Outcome, UnavailableReason | None, tuple[str, ...]]]:
    if run.ra_results or isinstance(run.provider, RegistrationAgencyResolver):
        return [
            (r.outcome, r.unavailable_reason, (r.evidence_id,) if r.evidence_id else ())
            for r in run.ra_results
        ]
    return [(c.result.outcome, c.result.unavailable_reason, c.result.evidence_ids) for c in run.calls]


def _check_evidence(run: CaseRun, exchanges: Sequence[RecordedExchange], retrieved_at: datetime) -> None:
    cid = run.case.id
    fingerprints = {e.fingerprint for e in exchanges}
    exchange_ids = _possible_exchange_ids(exchanges, retrieved_at)
    for ev in run.evidence:
        assert ev.evidence_id == ev.expected_id(), f"{cid}: evidence_id is not the content hash"
        assert ev.provider == run.provider.name, f"{cid}: evidence names provider {ev.provider!r}"
        assert ev.adapter_version == run.provider.adapter_version, f"{cid}: evidence adapter_version differs"
        if ev.kind is not EvidenceKind.HTTP:
            continue
        assert ev.request_fingerprint in fingerprints, f"{cid}: evidence for an unrecorded request"
        assert ev.exchange_id in exchange_ids, f"{cid}: evidence exchange_id matches no recorded answer"
        if ev.http_status is None or _forces_unavailable(ev.http_status):
            assert ev.outcome is Outcome.UNAVAILABLE, f"{cid}: HTTP {ev.http_status} must be unavailable"
        # never reads the clock: a response's time is echoed, a transport error carries its own
        if ev.http_status is not None:
            assert ev.retrieved_at == retrieved_at, (
                f"{cid}: evidence.retrieved_at {ev.retrieved_at} is not the response's {retrieved_at} "
                "(providers must not read the clock)"
            )
        else:
            assert ev.retrieved_at == FIXTURE_TIME, (
                f"{cid}: transport-error evidence must keep the error's time"
            )


def _check_calls(run: CaseRun) -> None:
    cid = run.case.id
    for call in run.calls:
        ids = tuple(e.evidence_id for e in call.evidence)
        assert call.result.evidence_ids == ids, f"{cid}: result.evidence_ids differ from the evidence"
        _check_result(cid, run.provider.name, call.result, call.evidence)


def _check_result(cid: str, name: str, result: LookupResult, evidence: Sequence[Evidence]) -> None:
    assert result.provider == name, f"{cid}: result names provider {result.provider!r}"
    if result.outcome is Outcome.UNAVAILABLE and result.unavailable_reason in NO_EVIDENCE_REASONS:
        pass
    else:
        assert result.evidence_ids, f"{cid}: {result.outcome.value} result without evidence"
    by_id = {e.evidence_id: e for e in evidence}
    if result.outcome is Outcome.NOT_FOUND:
        assert any(e.outcome is Outcome.NOT_FOUND for e in evidence), (
            f"{cid}: NOT_FOUND without NOT_FOUND evidence"
        )
    for rec in result.records:
        assert rec.provider == name, f"{cid}: record names provider {rec.provider!r}"
        ev = by_id.get(rec.evidence.evidence_id)
        assert ev is not None, f"{cid}: record cites evidence outside this call"
        assert rec.evidence.json_paths, f"{cid}: record evidence ref has no json_paths"
        assert ev.json_paths_used, f"{cid}: FOUND evidence has empty json_paths_used"
        assert list(rec.relations) == sorted(rec.relations, key=relation_sort_key), (
            f"{cid}: relations unsorted"
        )
        assert list(rec.updates) == sorted(rec.updates, key=update_sort_key), f"{cid}: updates unsorted"
        cited = [r.evidence.evidence_id for r in rec.relations] + [
            u.evidence.evidence_id for u in rec.updates
        ]
        assert all(x in by_id for x in cited), f"{cid}: relation/update cites foreign evidence"


def check_case(factory: ProviderFactory, case: FixtureCase) -> CaseRun:
    """Run every per-case check; returns the first run for further assertions."""
    run = invoke(factory, case)
    cid = case.id
    assert case.provider == run.provider.name, (
        f"{cid}: fixture provider {case.provider!r} != {run.provider.name!r}"
    )
    check_capabilities(run.provider)
    unused = run.transport.unused()
    assert not unused, f"{cid}: recorded requests never sent by the provider: {list(unused)}"
    _check_evidence(run, case.exchanges, SENTINEL_TIME)
    _check_calls(run)
    results = _results(run)
    note = case.note
    if len(note.expect) > 1:
        assert len(results) == len(note.expect), (
            f"{cid}: {len(results)} results, NOTE expects {len(note.expect)}"
        )
    assert results, f"{cid}: the provider returned no result"
    ev_by_id = {e.evidence_id: e for e in run.evidence}
    all_forced = all(
        (isinstance(a, HttpResponse) and _forces_unavailable(a.status)) or isinstance(a, UnavailableReason)
        for e in case.exchanges
        for a in e.answers
    )
    for i, (outcome, reason, ev_ids) in enumerate(results):
        expected = note.expected_outcome(i)
        assert outcome is expected, f"{cid}[{i}]: outcome {outcome.value}, NOTE expects {expected.value}"
        if all_forced:
            assert outcome is Outcome.UNAVAILABLE, f"{cid}[{i}]: failure answers must give unavailable"
        exp_reason = note.expected_reason(i)
        assert reason is exp_reason, f"{cid}[{i}]: reason {reason}, NOTE expects {exp_reason}"
        if outcome is Outcome.NOT_FOUND:
            rules = {ev_by_id[x].not_found_rule for x in ev_ids if x in ev_by_id}
            assert note.not_found_rule in rules, f"{cid}[{i}]: not_found_rule {sorted(map(str, rules))}"
    again = invoke(factory, case)
    assert again.canonical() == run.canonical(), f"{cid}: two invocations gave different output"
    return run


#: A real anti-bot challenge page (Anubis, captured from DBLP) served as an HTTP 200 HTML answer.
CHALLENGE_PAGE: Path = (
    Path(__file__).parents[1] / "fixtures" / "http" / "dblp" / "_captured" / "anubis_202.html"
)


def check_html_challenge(factory: ProviderFactory, case: FixtureCase) -> None:
    """Re-answer every request of ``case`` with an HTTP 200 ``text/html`` challenge page: the
    result must be UNAVAILABLE (anti_bot, or unexpected_response), never FOUND or NOT_FOUND."""
    body = CHALLENGE_PAGE.read_bytes()
    exchanges = tuple(
        RecordedExchange(
            e.directory,
            e.recorded,
            (
                HttpResponse(
                    request_fingerprint=e.fingerprint,
                    status=200,
                    headers=(("content-type", "text/html; charset=utf-8"),),
                    body=body,
                    retrieved_at=FIXTURE_TIME,
                ),
            ),
        )
        for e in case.exchanges
    )
    run = invoke(factory, case, exchanges=exchanges, retrieved_at=FIXTURE_TIME)
    cid = f"{case.id} answered a 200 challenge page"
    _check_evidence(run, exchanges, FIXTURE_TIME)
    _check_calls(run)
    results = _results(run)
    assert results, f"{cid}: no result"
    allowed = (UnavailableReason.ANTI_BOT, UnavailableReason.UNEXPECTED_RESPONSE)
    for i, (outcome, reason, _) in enumerate(results):
        assert outcome is Outcome.UNAVAILABLE, f"{cid}[{i}]: gave {outcome.value}, must be unavailable"
        assert reason in allowed, f"{cid}[{i}]: reason {reason}"


def check_forced_unavailable(
    factory: ProviderFactory, case: FixtureCase, answer: int | UnavailableReason
) -> None:
    """Re-answer every request of ``case`` with ``answer``: the result must be UNAVAILABLE(reason)."""
    expected = next(r for _, a, r in FORCED_UNAVAILABLE if a == answer)
    exchanges = mutate_case(case, answer)
    run = invoke(factory, case, exchanges=exchanges, retrieved_at=FIXTURE_TIME)
    cid = f"{case.id} answered {answer}"
    _check_evidence(run, exchanges, FIXTURE_TIME)
    _check_calls(run)
    results = _results(run)
    assert results, f"{cid}: no result"
    for i, (outcome, reason, _) in enumerate(results):
        assert outcome is Outcome.UNAVAILABLE, f"{cid}[{i}]: gave {outcome.value}, must be unavailable"
        assert reason is expected, f"{cid}[{i}]: reason {reason}, expected {expected.value}"


# ----------------------------------------------------------------------------- the suite
class ProviderConformanceSuite(abc.ABC):
    """Subclass as ``Test<Name>Conformance`` with ``fixture_dir`` and ``make_provider``."""

    #: ``tests/fixtures/http/<provider>`` of the provider under test.
    fixture_dir: ClassVar[Path]
    #: Case kinds that must exist (default: the common provider acceptance list).
    required_kinds: ClassVar[tuple[str, ...]] = tuple(REQUIRED_KINDS)

    @abc.abstractmethod
    def make_provider(self, transport: Transport) -> ProviderLike:
        """A provider instance over ``transport`` (fixed, non-secret ProviderContext)."""

    # pytest calls this per test function of the subclass (class-level hook).
    def pytest_generate_tests(self, metafunc: pytest.Metafunc) -> None:
        if "conformance_case" in metafunc.fixturenames:
            cases = load_cases(self.fixture_dir)
            metafunc.parametrize("conformance_case", cases, ids=[c.name for c in cases])
        if "forced_answer" in metafunc.fixturenames:
            metafunc.parametrize(
                "forced_answer",
                [a for _, a, _ in FORCED_UNAVAILABLE],
                ids=[n for n, _, _ in FORCED_UNAVAILABLE],
            )

    def test_required_kinds_present(self) -> None:
        check_required_kinds(load_cases(self.fixture_dir), self.required_kinds)

    def test_capabilities(self) -> None:
        provider = self.make_provider(StrictFixtureTransport(()))
        check_capabilities(provider)

    def test_case_conforms(self, conformance_case: FixtureCase) -> None:
        check_case(self.make_provider, conformance_case)

    def _failure_cases(self) -> list[FixtureCase]:
        """Single-request found/not_found cases, plus one answered search case for a provider
        that searches (a failed search must never look like an answered empty search: that
        feeds ``search.no_candidate``)."""
        loaded = load_cases(self.fixture_dir)
        single = [c for c in loaded if len(c.exchanges) == 1]
        cases = [c for c in single if c.note.kind in ("found", "not_found")]
        assert cases, "no single-request found/not_found case to re-answer"
        if self.make_provider(StrictFixtureTransport(())).capabilities().supports_search:
            searches = [
                c
                for c in single
                if c.call == "search" and all(o is not Outcome.UNAVAILABLE for o in c.note.expect)
            ]
            assert searches, "a searching provider needs a single-request search case to re-answer"
            cases.append(searches[0])
        return cases

    def test_failures_never_not_found(self, forced_answer: int | UnavailableReason) -> None:
        """Every forced failure is UNAVAILABLE, on the identifier and the search path."""
        for case in self._failure_cases():
            check_forced_unavailable(self.make_provider, case, forced_answer)

    def test_html_challenge_never_not_found(self) -> None:
        for case in self._failure_cases():
            check_html_challenge(self.make_provider, case)
