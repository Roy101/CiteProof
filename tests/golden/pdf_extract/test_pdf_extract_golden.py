"""Golden ``pdf_extract``: the extracted records, citations and diagnostics of every PDF
fixture are byte-identical to the committed JSON, in this process and in fresh interpreters
with different hash seeds.

Rewrite with ``CITEPROOF_UPDATE_GOLDEN=1`` and review the diff.
"""

from __future__ import annotations

import json

import pytest

from citeproof.model.base import sha256_hex
from tests.golden.pdf_extract.scenario import EXPECTED, extraction_json
from tests.integration.pdf_adapters.corpus_support import NAMES
from tests.support.golden import assert_golden
from tests.support.processes import DEFAULT_SEEDS, assert_seed_independent, run_callable

pytestmark = [pytest.mark.golden, pytest.mark.integration]


@pytest.mark.parametrize("name", NAMES)
def test_extraction_is_byte_identical_to_golden(name: str) -> None:
    data = extraction_json(name)
    assert data == extraction_json(name)
    assert_golden(data, EXPECTED / f"{name}.json")
    doc = json.loads(data)
    assert doc["format_version"] == 1
    assert len(doc["wordlist"]["sha256"]) == 64


@pytest.mark.slow
def test_extraction_is_identical_across_processes_and_hash_seeds() -> None:
    runs = run_callable("tests.golden.pdf_extract.scenario:corpus_extraction_hashes", DEFAULT_SEEDS)
    assert len(runs) == len(DEFAULT_SEEDS)
    assert_seed_independent(runs)
    expected = "".join(f"{name} {sha256_hex((EXPECTED / f'{name}.json').read_bytes())}\n" for name in NAMES)
    assert runs[0].stdout.decode("utf-8") == expected
