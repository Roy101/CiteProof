"""Deterministic token alignment and ops (equal/replace/insert/delete) between expected and actual
text; token ratio.

Tokens follow research note 09 section 4.5: ``\\w+(?:[-'.]\\w+)*`` (words, numbers, page
ranges such as ``5998-6008``, DOIs' dotted parts) or a single non-space punctuation
character.

Alignment. The note's prototype used ``difflib.SequenceMatcher(autojunk=False)``. That
matcher is greedy (longest block first), so its alignment, and therefore its counts, can
differ when the two sides are swapped. CiteProof instead aligns on a longest common
subsequence (LCS) computed by dynamic programming, after trimming the common suffix. The
number of matched tokens ``M`` is then the LCS length, the same in both directions, so:

* ``diff(x, x)`` has no changes and ratio 1.0;
* the tokens deleted by ``diff(a, b)`` are as many as the tokens inserted by
  ``diff(b, a)`` (and vice versa), and the ratio is symmetric.

Ties between equally long alignments are broken by a fixed rule (walking back from the
end, a match is taken when possible, otherwise a deletion before an insertion), so gaps sit
as early as possible and the ops are a pure function of the token sequences. On the note's
injected example this reproduces difflib's ops exactly (``delete ', n . shazeer'``).
Adjacent deletions and insertions are merged into one ``replace`` op, as in difflib.

``ratio = 2 * M / (len(a) + len(b))`` (1.0 when both are empty), rounded to 6 decimals;
the exact integers are kept on :class:`TokenDiff`.
"""

from __future__ import annotations

import re
from array import array
from dataclasses import dataclass
from typing import Final, Literal

from citeproof.core.compare.textnorm import TextLevel, normalize, transform_id

__all__ = [
    "TOKENDIFF",
    "TOKEN_RE",
    "TRANSFORM_IDS",
    "OpTag",
    "TokenDiff",
    "TokenOp",
    "align",
    "token_diff",
    "token_ratio",
    "tokens",
]

TOKENDIFF: Final = "compare.tokendiff@1"

#: Every transform id defined by this module.
TRANSFORM_IDS: Final[tuple[str, ...]] = (TOKENDIFF,)

TOKEN_RE: Final = re.compile(r"\w+(?:[-'.]\w+)*|[^\w\s]")

OpTag = Literal["equal", "replace", "insert", "delete"]


@dataclass(frozen=True, slots=True)
class TokenOp:
    """One alignment op. ``expected``/``actual`` are the tokens joined by single spaces;
    the spans are half-open token index ranges into each side."""

    tag: OpTag
    expected: str
    actual: str
    expected_span: tuple[int, int]
    actual_span: tuple[int, int]


@dataclass(frozen=True, slots=True)
class TokenDiff:
    """Result of :func:`token_diff`. ``ops`` covers both sequences completely, in order."""

    expected_tokens: tuple[str, ...]
    actual_tokens: tuple[str, ...]
    ops: tuple[TokenOp, ...]
    matched: int
    ratio: float
    transforms: tuple[str, ...]

    @property
    def changes(self) -> tuple[TokenOp, ...]:
        """The non-``equal`` ops."""
        return tuple(op for op in self.ops if op.tag != "equal")

    @property
    def deleted_tokens(self) -> int:
        """Expected tokens without a counterpart (in ``delete`` and ``replace`` ops)."""
        return len(self.expected_tokens) - self.matched

    @property
    def inserted_tokens(self) -> int:
        """Actual tokens without a counterpart (in ``insert`` and ``replace`` ops)."""
        return len(self.actual_tokens) - self.matched

    @property
    def is_equal(self) -> bool:
        return not self.changes


def tokens(text: str) -> tuple[str, ...]:
    """Split text into tokens (see the module docstring)."""
    return tuple(TOKEN_RE.findall(text))


def _lcs_pairs(a: tuple[str, ...], b: tuple[str, ...]) -> list[tuple[int, int]]:
    """Matched index pairs of an LCS of ``a`` and ``b``, in increasing order."""
    n, m = len(a), len(b)
    # Only the common suffix is trimmed: the backtrack below walks from the end and takes
    # every match it can, which places gaps as early as possible; trimming a common prefix
    # would move them later and change the tie-break.
    suffix = 0
    while suffix < n and suffix < m and a[n - 1 - suffix] == b[m - 1 - suffix]:
        suffix += 1
    core_a = a[: n - suffix]
    core_b = b[: m - suffix]
    rows, cols = len(core_a), len(core_b)
    # table[i][j] = LCS length of core_a[:i] and core_b[:j]
    table = [array("I", bytes(4 * (cols + 1))) for _ in range(rows + 1)]
    for i in range(1, rows + 1):
        row, above = table[i], table[i - 1]
        token = core_a[i - 1]
        for j in range(1, cols + 1):
            if token == core_b[j - 1]:
                row[j] = above[j - 1] + 1
            else:
                left, up = row[j - 1], above[j]
                row[j] = left if left > up else up
    middle: list[tuple[int, int]] = []
    i, j = rows, cols
    while i > 0 and j > 0:
        if core_a[i - 1] == core_b[j - 1]:
            middle.append((i - 1, j - 1))
            i -= 1
            j -= 1
        elif table[i - 1][j] >= table[i][j - 1]:
            i -= 1  # delete core_a[i-1]
        else:
            j -= 1  # insert core_b[j-1]
    middle.reverse()
    return middle + [(n - suffix + k, m - suffix + k) for k in range(suffix)]


def _op(tag: OpTag, a: tuple[str, ...], b: tuple[str, ...], i1: int, i2: int, j1: int, j2: int) -> TokenOp:
    return TokenOp(tag, " ".join(a[i1:i2]), " ".join(b[j1:j2]), (i1, i2), (j1, j2))


def align(a: tuple[str, ...], b: tuple[str, ...]) -> tuple[tuple[TokenOp, ...], int]:
    """Align two token sequences; returns ``(ops, matched)``."""
    pairs = _lcs_pairs(a, b)
    ops: list[TokenOp] = []
    i = j = 0

    def gap(i2: int, j2: int) -> None:
        if i < i2 and j < j2:
            ops.append(_op("replace", a, b, i, i2, j, j2))
        elif i < i2:
            ops.append(_op("delete", a, b, i, i2, j, j))
        elif j < j2:
            ops.append(_op("insert", a, b, i, i, j, j2))

    k = 0
    while k < len(pairs):
        pi, pj = pairs[k]
        gap(pi, pj)
        # extend a run of consecutive matches into one equal op
        run = 1
        while k + run < len(pairs) and pairs[k + run] == (pi + run, pj + run):
            run += 1
        ops.append(_op("equal", a, b, pi, pi + run, pj, pj + run))
        i, j = pi + run, pj + run
        k += run
    gap(len(a), len(b))
    return tuple(ops), len(pairs)


def _ratio(matched: int, total: int) -> float:
    return 1.0 if total == 0 else round(2 * matched / total, 6)


def token_diff(expected: str, actual: str, *, level: TextLevel | None = TextLevel.LOOSE) -> TokenDiff:
    """Normalize both texts at ``level`` (``None``: compare as given), tokenize and align."""
    transforms: tuple[str, ...] = (TOKENDIFF,)
    if level is not None:
        expected = normalize(expected, level)
        actual = normalize(actual, level)
        transforms = (transform_id(level), TOKENDIFF)
    a, b = tokens(expected), tokens(actual)
    ops, matched = align(a, b)
    return TokenDiff(
        expected_tokens=a,
        actual_tokens=b,
        ops=ops,
        matched=matched,
        ratio=_ratio(matched, len(a) + len(b)),
        transforms=transforms,
    )


def token_ratio(expected: str, actual: str, *, level: TextLevel | None = TextLevel.LOOSE) -> float:
    """Shorthand for ``token_diff(...).ratio``."""
    return token_diff(expected, actual, level=level).ratio
