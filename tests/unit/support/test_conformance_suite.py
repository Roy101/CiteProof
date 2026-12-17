"""Self-tests of the provider conformance suite (tests/support/provider_conformance.py).

A conforming mini provider passes the whole suite over real recorded Crossref answers
(plus synthetic failure cases); providers that each break one rule are caught.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from citeproof.model import Outcome, UnavailableReason
from citeproof.providers.base import ProviderContext
from citeproof.providers.transport import Transport
from tests.support.http_fixtures import FixtureCase, FixtureMismatch, load_case, load_cases
from tests.support.provider_conformance import (
    FORCED_UNAVAILABLE,
    ProviderConformanceSuite,
    ProviderLike,
    check_capabilities,
    check_case,
    check_forced_unavailable,
    check_required_kinds,
    invoke,
    mutate_case,
)
from tests.unit.support.mini_provider import (
    BrokenAntiBotReason,
    BrokenClockReader,
    BrokenNoJsonPaths,
    BrokenNondeterministic,
    BrokenNotFoundOnErrorPage,
    BrokenRequestShape,
    MiniCrossref,
    MiniRa,
)

FIXTURES = Path(__file__).parent / "fixtures" / "http" / "crossref"
CTX = ProviderContext(tool_version="0.1.0")


def _case(name: str) -> FixtureCase:
    return load_case(FIXTURES / name)


class TestMiniCrossrefConformance(ProviderConformanceSuite):
    """The suite exactly as a provider WP instantiates it."""

    fixture_dir = FIXTURES

    def make_provider(self, transport: Transport) -> ProviderLike:
        return MiniCrossref(transport, CTX)


def test_suite_generates_one_test_per_case_and_status(pytester: pytest.Pytester) -> None:
    pytester.makeconftest("pytest_plugins = ('tests.support.pytest_plugin',)")
    pytester.makepyfile(
        f"""
        from pathlib import Path
        from citeproof.providers.base import ProviderContext
        from tests.support.provider_conformance import ProviderConformanceSuite
        from tests.unit.support.mini_provider import MiniCrossref

        class TestX(ProviderConformanceSuite):
            fixture_dir = Path({str(FIXTURES)!r})

            def make_provider(self, transport):
                return MiniCrossref(transport, ProviderContext(tool_version="0.1.0"))
        """
    )
    result = pytester.runpytest("-q", "-p", "no:cacheprovider")
    n_cases = len(load_cases(FIXTURES))
    # required kinds, capabilities, the HTML challenge check, one per case, one per forced failure
    result.assert_outcomes(passed=3 + n_cases + len(FORCED_UNAVAILABLE))


def test_fixture_set_is_complete_and_real() -> None:
    cases = load_cases(FIXTURES)
    check_required_kinds(cases)
    live = {c.name for c in cases if not c.note.synthetic}
    assert live == {"found", "not_found"}
    with pytest.raises(AssertionError, match="missing"):
        check_required_kinds([c for c in cases if c.note.kind != "timeout"])


def test_found_case_maps_real_record() -> None:
    run = check_case(lambda t: MiniCrossref(t, CTX), _case("found"))
    (call,) = run.calls
    assert call.result.outcome is Outcome.FOUND
    (rec,) = call.result.records
    assert rec.provider_record_id == "10.1145/362384.362685"
    assert rec.title and rec.authors


def test_sequence_case_sees_first_answer_only() -> None:
    run = invoke(lambda t: MiniCrossref(t, CTX), _case("server_error_then_ok"))
    assert run.calls[0].result.unavailable_reason is UnavailableReason.SERVER_ERROR
    assert len(run.transport.calls) == 1


def test_mutate_case_keeps_request_and_replaces_answers() -> None:
    case = _case("found")
    (ex,) = mutate_case(case, 503)
    assert ex.fingerprint == case.exchanges[0].fingerprint
    (ans,) = ex.answers
    assert not isinstance(ans, UnavailableReason) and ans.status == 503
    (ex2,) = mutate_case(case, UnavailableReason.TIMEOUT)
    assert ex2.answers == (UnavailableReason.TIMEOUT,)


@pytest.mark.parametrize(
    ("broken", "case", "message"),
    [
        (BrokenClockReader, "found", "must not read the clock"),
        (BrokenRequestShape, "found", "no recorded fixture"),
        (BrokenNoJsonPaths, "found", "json_paths"),
        (BrokenNondeterministic, "found", "two invocations"),
        (BrokenAntiBotReason, "anti_bot", "reason"),
    ],
)
def test_broken_providers_are_caught(broken: type[MiniCrossref], case: str, message: str) -> None:
    with pytest.raises(AssertionError, match=message):
        check_case(lambda t: broken(t, CTX), _case(case))


def test_request_shape_regression_explains_the_difference() -> None:
    with pytest.raises(FixtureMismatch) as info:
        invoke(lambda t: BrokenRequestShape(t, CTX), _case("found"))
    text = str(info.value)
    assert "params: sent [('rows', '5')] != recorded []" in text
    assert "re-record" in text


def test_forced_status_reason_is_checked() -> None:
    with pytest.raises(AssertionError, match="anti_bot"):
        check_forced_unavailable(lambda t: BrokenAntiBotReason(t, CTX), _case("found"), 202)
    for _, answer, _ in FORCED_UNAVAILABLE:
        check_forced_unavailable(lambda t: MiniCrossref(t, CTX), _case("not_found"), answer)


def test_not_found_expectation_needs_the_documented_rule() -> None:
    # Re-answer the found request with an HTML 404 page: a correct provider says
    # UNAVAILABLE(unexpected_response); one that calls every 404 "not found" is wrong.
    case = _case("found")
    good = invoke(lambda t: MiniCrossref(t, CTX), case, exchanges=mutate_case(case, 404))
    assert good.calls[0].result.unavailable_reason is UnavailableReason.UNEXPECTED_RESPONSE
    with pytest.raises(AssertionError, match="not_found_rule"):
        check_case(lambda t: BrokenNotFoundOnErrorPage(t, CTX), _case("not_found"))


def test_capabilities_check() -> None:
    check_capabilities(MiniCrossref(_case("found").transport(), CTX))


RA_FIXTURES = Path(__file__).parent / "fixtures" / "http" / "doi_ra"


@pytest.mark.parametrize("name", ["batch", "server_error"])
def test_registration_agency_path(name: str) -> None:
    case = load_case(RA_FIXTURES / name)
    assert case.call == "resolve"
    run = check_case(lambda t: MiniRa(t, CTX), case)
    assert [r.doi for r in run.ra_results] == [q.identifier.value for q in case.queries if q.identifier]
    check_capabilities(run.provider)


def test_registration_agency_forced_failures() -> None:
    case = load_case(RA_FIXTURES / "batch")
    for _, answer, _ in FORCED_UNAVAILABLE:
        check_forced_unavailable(lambda t: MiniRa(t, CTX), case, answer)


def test_registration_agency_batch_outcomes() -> None:
    run = invoke(lambda t: MiniRa(t, CTX), load_case(RA_FIXTURES / "batch"))
    found, missing = run.ra_results
    assert found.outcome is Outcome.FOUND and found.agency == "Crossref"
    assert missing.outcome is Outcome.NOT_FOUND
