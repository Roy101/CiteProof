"""DataCite against the shared provider conformance suite, golden mappings and fingerprints."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from citeproof.model.base import canonical_dumps
from citeproof.providers.base import ProviderContext
from citeproof.providers.datacite import DataCiteProvider
from citeproof.providers.transport import HttpRequest, Transport
from tests.support.golden import assert_golden
from tests.support.http_fixtures import FixtureCase, load_cases
from tests.support.provider_conformance import ProviderConformanceSuite, invoke

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "http" / "datacite"
GOLDEN = FIXTURES / "_golden"
CASES = load_cases(FIXTURES)


def make(transport: Transport) -> DataCiteProvider:
    return DataCiteProvider(transport, ProviderContext(tool_version="0.1.0"))


class TestDataCiteConformance(ProviderConformanceSuite):
    fixture_dir = FIXTURES

    def make_provider(self, transport: Transport) -> DataCiteProvider:
        return make(transport)


def _summary(case: FixtureCase) -> bytes:
    run = invoke(make, case)
    out: list[dict[str, Any]] = []
    for call in run.calls:
        r = call.result
        out.append(
            {
                "outcome": r.outcome.value,
                "unavailable_reason": r.unavailable_reason.value if r.unavailable_reason else None,
                "not_found_rules": sorted(e.not_found_rule for e in call.evidence if e.not_found_rule),
                "json_paths_used": [list(e.json_paths_used) for e in call.evidence],
                "records": [rec.model_dump(mode="json") for rec in r.records],
            }
        )
    return canonical_dumps(out)


@pytest.mark.parametrize("case", CASES, ids=[c.name for c in CASES])
def test_mapping_matches_golden(case: FixtureCase) -> None:
    assert_golden(_summary(case), GOLDEN / f"{case.name}.json")


def _rebuild(provider: DataCiteProvider, case: FixtureCase) -> HttpRequest:
    query = case.queries[0]
    if case.call == "search":
        return provider.search_request(query)
    assert query.identifier is not None
    request = provider.lookup_request(query.identifier)
    assert request is not None
    return request


@pytest.mark.parametrize("case", CASES, ids=[c.name for c in CASES])
def test_request_rebuilds_recorded_fingerprint(case: FixtureCase) -> None:
    provider = make(case.transport())
    rebuilt = _rebuild(provider, case)
    recorded = case.exchanges[0].recorded
    assert rebuilt.fingerprint() == recorded.request_fingerprint
    assert rebuilt.sanitized_url() == recorded.sanitized_url
    assert rebuilt.queries == recorded.request.queries


def test_extra_fixture_arxiv_only_search_fingerprint() -> None:
    (case,) = load_cases(FIXTURES / "_extra")
    provider = make(case.transport())
    rebuilt = provider.search_request(case.queries[0], arxiv_only=True)
    assert rebuilt.fingerprint() == case.exchanges[0].recorded.request_fingerprint
