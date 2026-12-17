# Unicode look-alike characters (dashes, quotes, full-width forms) are the subject matter here.
# ruff: noqa: RUF001
"""Property tests (acceptance criteria) for strict/loose normalization and the token diff."""

from __future__ import annotations

import itertools
import unicodedata

import pytest
from hypothesis import given
from hypothesis import strategies as st

from citeproof.core.compare import textnorm
from citeproof.core.compare.textnorm import TextLevel
from citeproof.core.compare.tokendiff import align, token_diff

pytestmark = pytest.mark.property

any_unicode = st.text(st.characters(exclude_categories=()), max_size=80)
surrogate_escaped = st.binary(max_size=60).map(lambda b: b.decode("utf-8", "surrogateescape"))
refish = st.lists(
    st.sampled_from(
        [
            "a",
            "b",
            "x",
            "A",
            ",",
            ".",
            "-",
            "-\n",
            "\xad\n",
            "\n",
            " ",
            "  ",
            "–",
            "“",
            "''",
            "``",
            "https://doi.org/",
            "doi:",
            "DOI: ",
            "10.1000/",
            "10.1/",
            "x",
            "İ",
            "ǰ",
            "ß",
            "ﬁ",
            "Gödel",
            "Ł",
            "한",
            "é",
            "\u200b",
            "\x00",
            "�",
        ]
    ),
    max_size=40,
).map("".join)
inputs = st.one_of(any_unicode, surrogate_escaped, refish)
small_tokens = st.lists(st.sampled_from(["a", "b", "c", ",", "."]), max_size=25).map(tuple)


@pytest.mark.parametrize("level", list(TextLevel))
@pytest.mark.parametrize("join", [True, False])
@given(value=inputs)
def test_textnorm_idempotent_nfc_total(level: TextLevel, join: bool, value: str) -> None:
    once = textnorm.normalize(value, level, join_hyphens=join)
    assert textnorm.normalize(once, level, join_hyphens=join) == once
    assert unicodedata.is_normalized("NFC", once)
    once.encode("utf-8")


@given(value=inputs)
def test_loose_is_coarser_than_strict(value: str) -> None:
    assert textnorm.loose(textnorm.strict(value)) == textnorm.loose(value)


@given(value=inputs)
def test_self_diff_is_empty(value: str) -> None:
    for level in (TextLevel.STRICT, TextLevel.LOOSE, None):
        diff = token_diff(value, value, level=level)
        assert diff.changes == ()
        assert diff.ratio == 1.0


@given(a=inputs, b=inputs)
def test_diff_symmetric_counts(a: str, b: str) -> None:
    forward = token_diff(a, b)
    backward = token_diff(b, a)
    assert forward.matched == backward.matched
    assert forward.inserted_tokens == backward.deleted_tokens
    assert forward.deleted_tokens == backward.inserted_tokens
    assert forward.ratio == backward.ratio


@given(a=small_tokens, b=small_tokens)
def test_alignment_reconstructs_both_sides(a: tuple[str, ...], b: tuple[str, ...]) -> None:
    ops, matched = align(a, b)
    rebuilt_a: list[str] = []
    rebuilt_b: list[str] = []
    for op in ops:
        rebuilt_a.extend(a[op.expected_span[0] : op.expected_span[1]])
        rebuilt_b.extend(b[op.actual_span[0] : op.actual_span[1]])
        if op.tag == "equal":
            assert a[op.expected_span[0] : op.expected_span[1]] == b[op.actual_span[0] : op.actual_span[1]]
    assert tuple(rebuilt_a) == a
    assert tuple(rebuilt_b) == b
    # symmetric insert/delete token counts and a maximal (LCS) number of matches
    ops_back, matched_back = align(b, a)
    assert matched == matched_back
    assert matched == _lcs_length(a, b)
    deleted = sum(op.expected_span[1] - op.expected_span[0] for op in ops if op.tag in ("delete", "replace"))
    inserted_back = sum(
        op.actual_span[1] - op.actual_span[0] for op in ops_back if op.tag in ("insert", "replace")
    )
    assert deleted == inserted_back
    # no two adjacent ops share a tag (runs are merged)
    assert all(x.tag != y.tag for x, y in itertools.pairwise(ops))


def _lcs_length(a: tuple[str, ...], b: tuple[str, ...]) -> int:
    prev = [0] * (len(b) + 1)
    for x in a:
        cur = [0]
        for j, y in enumerate(b, 1):
            cur.append(prev[j - 1] + 1 if x == y else max(prev[j], cur[j - 1]))
        prev = cur
    return prev[-1]
