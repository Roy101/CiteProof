"""Determinism probe: the ``RawPdf`` canonical hash of every fixture is stable across processes.

Every fixture is read in three fresh interpreters for each of three ``PYTHONHASHSEED``
values. All nine runs and the in-process read must give the same canonical hash per
fixture, so the reader depends on neither hash randomization nor object identity.
"""

from __future__ import annotations

import pytest

from tests.integration.pdf_adapters.corpus_support import NAMES, corpus_hash_lines, read_fixture
from tests.support.processes import DEFAULT_SEEDS, assert_seed_independent, run_callable

pytestmark = [pytest.mark.integration, pytest.mark.slow]

PROCESSES_PER_SEED = 3
TARGET = "tests.integration.pdf_adapters.corpus_support:corpus_hash_lines"


def test_seeds_and_processes_cover_the_probe() -> None:
    assert len(DEFAULT_SEEDS) == 3 and len(set(DEFAULT_SEEDS)) == 3


def test_raw_pdf_hash_is_equal_across_processes_and_hash_seeds() -> None:
    seeds = [seed for seed in DEFAULT_SEEDS for _ in range(PROCESSES_PER_SEED)]
    runs = run_callable(TARGET, seeds)
    assert len(runs) == 9
    assert_seed_independent(runs)

    expected = corpus_hash_lines()
    assert runs[0].stdout.decode("utf-8") == expected
    lines = expected.splitlines()
    assert [line.split(" ", 1)[0] for line in lines] == NAMES
    hashes = [line.split(" ", 1)[1] for line in lines]
    assert all(len(h) == 64 for h in hashes)
    # Distinct documents give distinct hashes (the hash covers the content, not just metadata).
    assert len(set(hashes)) == len(hashes)


@pytest.mark.parametrize("name", NAMES)
def test_repeated_reads_in_one_process_agree(name: str) -> None:
    from citeproof.adapters.pdf.plumber import read_pdf
    from tests.integration.pdf_adapters.corpus_support import FIXTURES

    data = (FIXTURES / f"{name}.pdf").read_bytes()
    first = read_pdf(data)
    second = read_pdf(data)
    assert first == second
    assert first.canonical_hash() == second.canonical_hash() == read_fixture(name).canonical_hash()
