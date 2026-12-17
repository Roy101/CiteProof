"""Golden ``extract_pdf_tex``: replaying the committed snapshot over a PDF + ``.tex`` + ``.bib``
project reproduces the committed ``AnalysisResult`` bytes, in this process and in fresh
interpreters with different hash seeds."""

from __future__ import annotations

import pytest

from citeproof.model.enums import LinkMethod, RecordSourceFormat
from citeproof.pipeline.orchestrator import RunOutcome
from tests.golden.extract_pdf_tex.scenario import AS_OF, EXPECTED, PATHS, STAGES, load_bundle, run_replay
from tests.support.golden import assert_golden
from tests.support.processes import DEFAULT_SEEDS, assert_seed_independent, run_callable

pytestmark = [pytest.mark.golden, pytest.mark.integration]

#: Printed label of each PDF reference -> the .bib entry it renders (plain.bst sorts by author).
PRINTED = {
    "[1]": "he2016deep",
    "[2]": "lecun2015deep",
    "[3]": "shannon1948mathematical",
    "[4]": "vaswani2017attention",
}


@pytest.fixture(scope="module")
def outcome() -> RunOutcome:
    return run_replay()


def test_result_is_byte_identical_to_golden(outcome: RunOutcome) -> None:
    assert_golden(outcome.result.canonical_json(), EXPECTED)


def test_every_pdf_reference_links_to_its_bib_entry(outcome: RunOutcome) -> None:
    result = outcome.result
    by_id = {r.record_id: r for r in result.records}
    got = {
        by_id[link.right_record_id].label: by_id[link.left_record_id].key
        for link in result.record_links
        if by_id[link.right_record_id].source_format is RecordSourceFormat.PDF_REFERENCE
    }
    assert got == PRINTED
    assert {link.method for link in result.record_links} == {LinkMethod.METADATA}


def test_latex_citations_resolve_to_entry_and_printed_reference(outcome: RunOutcome) -> None:
    result = outcome.result
    by_id = {r.record_id: r for r in result.records}
    label_of = {v: k for k, v in PRINTED.items()}
    assert len(result.citations) == 5
    for occ in result.citations:
        resolved = [by_id[r] for r in occ.resolved_record_ids]
        assert sorted(r.key for r in resolved if r.key) == sorted(occ.keys)
        assert sorted(r.label or "" for r in resolved if r.key is None) == sorted(
            label_of[k] for k in occ.keys
        )


def test_only_the_uncited_entry_is_reported_uncited(outcome: RunOutcome) -> None:
    by_id = {r.record_id: r for r in outcome.result.records}
    uncited = [i for i in outcome.result.issues if i.rule_id == "CP-COV-002"]
    assert [by_id[i.record_id or ""].key for i in uncited] == ["hochreiter1997long"]
    assert len(outcome.result.verifications) == 9


def test_manifest_records_the_replay(outcome: RunOutcome) -> None:
    bundle = load_bundle()
    assert outcome.manifest.stages_run == STAGES
    assert outcome.manifest.as_of_date == AS_OF
    assert outcome.manifest.snapshot_id == bundle.manifest.snapshot_id
    assert sorted(a.path for a in outcome.manifest.inputs) == sorted(PATHS)


def test_snapshot_carries_no_credentials() -> None:
    bundle = load_bundle()
    for exchange in bundle.exchanges.values():
        url = exchange.sanitized_url.lower()
        for marker in ("mailto=", "email=", "api_key=", "api-key", "token="):
            assert marker not in url, exchange.sanitized_url


@pytest.mark.slow
def test_replay_is_identical_across_processes_and_hash_seeds() -> None:
    runs = run_callable("tests.golden.extract_pdf_tex.scenario:replay_result_json", DEFAULT_SEEDS)
    assert len(runs) == len(DEFAULT_SEEDS)
    assert_seed_independent(runs)
    assert runs[0].stdout == EXPECTED.read_bytes()
