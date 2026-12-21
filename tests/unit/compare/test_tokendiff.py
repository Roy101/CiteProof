# Unicode look-alike characters (dashes, quotes, full-width forms) are the subject matter here.
# ruff: noqa: RUF001
"""Unit tests for ``core.compare.tokendiff`` (docs/research/09 section 4.5)."""

from __future__ import annotations

import difflib

from citeproof.core.compare.textnorm import TextLevel
from citeproof.core.compare.tokendiff import (
    TOKENDIFF,
    align,
    token_diff,
    token_ratio,
    tokens,
)

# IEEEtran rendering of vaswani2017 (docs/research/09 section 4.4)
VASWANI = (
    "A. Vaswani, N. Shazeer, N. Parmar, J. Uszkoreit, L. Jones, A. N. Gomez, Ł. Kaiser, and I. Polosukhin, "
    "“Attention is all you need,” Advances in Neural Information Processing Systems, vol. 30, "
    "pp. 5998–6008, 2017."
)
# The same reference with a dropped author and a transposed page number (docs/research/09 section 4.5)
INJECTED = (
    "A. Vaswani, N. Parmar, J. Uszkoreit, L. Jones, A. N. Gomez, Ł. Kaiser, and I. Polosukhin, "
    "“Attention is all you need,” Advances in Neural Information Processing Systems, vol. 30, "
    "pp. 5989–6008, 2017."
)


def test_tokens_note09_regex() -> None:
    assert tokens("pp. 5998-6008, doi:10.1007/978-3-030-00000-0_7 O'Brien") == (
        "pp",
        ".",
        "5998-6008",
        ",",
        "doi",
        ":",
        "10.1007",
        "/",
        "978-3-030-00000-0_7",
        "O'Brien",
    )


def test_note09_injected_defects_found_exactly() -> None:
    diff = token_diff(VASWANI, INJECTED)
    assert [(op.tag, op.expected, op.actual) for op in diff.changes] == [
        ("delete", ", n . shazeer", ""),
        ("replace", "5998-6008", "5989-6008"),
    ]
    assert round(diff.ratio, 4) == 0.9483  # the note's measured ratio
    assert diff.transforms == ("compare.textnorm_loose@1", TOKENDIFF)


def test_note09_doi_artifact_and_page_furniture() -> None:
    expected = "Proceedings (ICLR). pp. 101–115. Springer (2020). doi:10.1007/978-3-030-00000-0_7"
    actual = "Proceedings (ICLR). pp. 101–115. Springer (2020). doi:10.1007/978-3-030-00000-07"
    diff = token_diff(expected, actual)
    assert [(op.tag, op.expected, op.actual) for op in diff.changes] == [
        ("replace", "978-3-030-00000-0_7", "978-3-030-00000-07")
    ]
    furniture = token_diff("D. E. Knuth, The TeXbook. 1984.", "D. E. Knuth, The TeXbook. 1984. 1")
    assert [(op.tag, op.expected, op.actual) for op in furniture.changes] == [("insert", "", "1")]


def test_identity_and_empty() -> None:
    diff = token_diff(VASWANI, VASWANI)
    assert diff.changes == ()
    assert diff.is_equal
    assert diff.ratio == 1.0
    assert [op.tag for op in diff.ops] == ["equal"]
    empty = token_diff("", "")
    assert empty.ops == ()
    assert empty.ratio == 1.0
    one_sided = token_diff("a b", "")
    assert [(op.tag, op.expected) for op in one_sided.ops] == [("delete", "a b")]
    assert one_sided.ratio == 0.0


def test_ops_cover_both_sides() -> None:
    diff = token_diff("a b c d e", "a x c e f", level=None)
    assert [(op.tag, op.expected_span, op.actual_span) for op in diff.ops] == [
        ("equal", (0, 1), (0, 1)),
        ("replace", (1, 2), (1, 2)),
        ("equal", (2, 3), (2, 3)),
        ("delete", (3, 4), (3, 3)),
        ("equal", (4, 5), (3, 4)),
        ("insert", (5, 5), (4, 5)),
    ]
    assert diff.matched == 3
    assert diff.deleted_tokens == 2
    assert diff.inserted_tokens == 2
    assert diff.ratio == 0.6


def test_levels() -> None:
    assert token_diff("Gödel", "Godel").is_equal
    assert not token_diff("Gödel", "Godel", level=TextLevel.STRICT).is_equal
    assert token_diff("“x”", '"x"', level=TextLevel.STRICT).is_equal
    assert token_diff("X", "x", level=None).transforms == (TOKENDIFF,)
    assert token_ratio("a b", "a c") == 0.5


def test_lcs_alignment_is_symmetric_where_difflib_is_not() -> None:
    # difflib.SequenceMatcher matches 1 token one way and 2 the other way on this pair
    a = ("b", "c", "b")
    b = ("c", "a", "b")
    assert sum(m.size for m in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks()) == 1
    assert sum(m.size for m in difflib.SequenceMatcher(None, b, a, autojunk=False).get_matching_blocks()) == 2
    assert align(a, b)[1] == align(b, a)[1] == 2


def test_long_input() -> None:
    long_a = " ".join(f"w{i}" for i in range(1500))
    long_b = long_a.replace("w700 ", "")
    diff = token_diff(long_a, long_b, level=None)
    assert [(op.tag, op.expected) for op in diff.changes] == [("delete", "w700")]
