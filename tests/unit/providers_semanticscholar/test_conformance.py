"""Semantic Scholar against the shared provider conformance suite and the mapping goldens.

Every recorded case (``tests/fixtures/http/semanticscholar``) runs through the suite
(tri-state outcomes, evidence, fingerprints, determinism, forced failures). Each case's
full output (``ProviderCall`` results and evidence, VOLATILE fields excluded) in canonical
JSON must equal ``golden/<case>.json``; ``CITEPROOF_UPDATE_GOLDEN=1`` rewrites them.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from citeproof.model.base import canonical_dumps, stable_jsonable
from citeproof.providers.base import ProviderContext
from citeproof.providers.semanticscholar import SemanticScholarProvider
from citeproof.providers.transport import Transport
from tests.support.golden import assert_golden
from tests.support.http_fixtures import FixtureCase, load_cases
from tests.support.provider_conformance import ProviderConformanceSuite, ProviderLike, check_case, invoke

REPO = Path(__file__).resolve().parents[3]
FIXTURES = REPO / "tests" / "fixtures" / "http" / "semanticscholar"
GOLDEN = Path(__file__).parent / "golden"
CTX = ProviderContext(tool_version="0.1.0")
CASES = load_cases(FIXTURES)


def make(transport: Transport) -> SemanticScholarProvider:
    return SemanticScholarProvider(transport, CTX)


class TestSemanticScholarConformance(ProviderConformanceSuite):
    fixture_dir = FIXTURES

    def make_provider(self, transport: Transport) -> ProviderLike:
        return make(transport)


@pytest.mark.parametrize("case", CASES, ids=[c.name for c in CASES])
def test_mapping_golden(case: FixtureCase) -> None:
    run = check_case(make, case)
    payload = [stable_jsonable(call) for call in run.calls]
    assert_golden(canonical_dumps(payload), GOLDEN / f"{case.name}.json")


@pytest.mark.parametrize("case", CASES, ids=[c.name for c in CASES])
def test_rebuilt_requests_have_the_recorded_fingerprints(case: FixtureCase) -> None:
    run = invoke(make, case)
    recorded = {e.fingerprint for e in case.exchanges}
    assert set(run.transport.calls) == recorded
    for exchange in case.exchanges:
        assert exchange.recorded.request.fingerprint() == exchange.fingerprint


def test_fixture_set_has_live_recordings_for_every_tri_state() -> None:
    live = {c.name for c in CASES if not c.note.synthetic}
    assert {
        "found",
        "found_arxiv",
        "found_pmid",
        "found_corpus_id",
        "pmcid_mismatch",
        "not_found",
        "search_found",
        "search_not_found",
        "batch_found_and_null",
    } <= live
    synthetic = {c.note.kind for c in CASES if c.note.synthetic}
    assert {"rate_limited", "server_error", "timeout", "anti_bot", "schema_drift"} <= synthetic
