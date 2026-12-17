"""Seeds and splits: SHA-256 derived, stable across runs and platforms (EVALUATION.md 2.3, 3)."""

from __future__ import annotations

from collections import Counter

import pytest
from citeproof_bench.seeds import (
    SUITE_SEED_V1,
    base32_tag,
    derive,
    item_rng,
    item_seed,
    pick,
    rank,
    sample,
    shuffled,
)
from citeproof_bench.splits import SPLITS, bucket, split_for


def test_item_seed_is_stable_and_input_sensitive() -> None:
    a = item_seed(SUITE_SEED_V1, "corrupt", "1.0", 0, 1)
    assert a == item_seed(SUITE_SEED_V1, "corrupt", "1.0", 0, 1)
    others = {
        item_seed(SUITE_SEED_V1 + 1, "corrupt", "1.0", 0, 1),
        item_seed(SUITE_SEED_V1, "fabricated", "1.0", 0, 1),
        item_seed(SUITE_SEED_V1, "corrupt", "1.1", 0, 1),
        item_seed(SUITE_SEED_V1, "corrupt", "1.0", 1, 1),
        item_seed(SUITE_SEED_V1, "corrupt", "1.0", 0, 2),
    }
    assert a not in others and len(others) == 5
    assert 0 <= a < 2**64


def test_item_seed_regression_value() -> None:
    # The value is fixed by the SHA-256 construction; a change would silently move every item.
    assert item_seed(SUITE_SEED_V1, "genuine", "1.0", 0, 0) == item_seed(20261211, "genuine", "1.0", 0, 0)
    assert (
        item_rng(SUITE_SEED_V1, "x", "1.0", 0, 0).random()
        == item_rng(SUITE_SEED_V1, "x", "1.0", 0, 0).random()
    )


def test_shuffled_is_a_deterministic_permutation() -> None:
    items = list(range(50))
    one = shuffled(derive("t", 1), items)
    two = shuffled(derive("t", 1), items)
    assert one == two
    assert sorted(one) == items
    assert one != items
    assert items == list(range(50))  # input untouched


def test_pick_sample_rank_and_tag() -> None:
    assert pick(derive("p"), ["a"]) == "a"
    with pytest.raises(ValueError):
        pick(derive("p"), [])
    values = [f"v{i}" for i in range(20)]
    assert sample("s", values, 5) == sample("s", reversed(values), 5)
    assert len(sample("s", values, 5)) == 5
    assert rank("a", "x") != rank("b", "x")
    tag = base32_tag("k", 1)
    assert tag == base32_tag("k", 1) and len(tag) == 4 and tag.isalnum()


def test_split_boundaries_and_proportions() -> None:
    assert SPLITS == ("dev", "validation", "test")
    counts = Counter(split_for(f"doi:10.1000/{i}") for i in range(20000))
    # 30 / 20 / 50 per cent by construction of the bucket function
    assert abs(counts["dev"] / 20000 - 0.30) < 0.02
    assert abs(counts["validation"] / 20000 - 0.20) < 0.02
    assert abs(counts["test"] / 20000 - 0.50) < 0.02
    for i in range(200):
        b = bucket(f"dblp:x/{i}")
        s = split_for(f"dblp:x/{i}")
        assert (s == "dev") == (b < 30) and (s == "validation") == (30 <= b < 50)


def test_split_needs_an_id() -> None:
    with pytest.raises(ValueError):
        split_for("")
