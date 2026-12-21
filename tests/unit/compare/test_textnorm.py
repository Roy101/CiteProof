# Unicode look-alike characters (dashes, quotes, full-width forms) are the subject matter here.
# ruff: noqa: RUF001
"""Unit tests for ``core.compare.textnorm`` (docs/research/09 section 4.5)."""

from __future__ import annotations

from citeproof.core.compare.textnorm import (
    LOOSE,
    STRICT,
    TRANSFORM_IDS,
    TextLevel,
    canonicalize_dois,
    join_hyphenation,
    loose,
    normalize,
    strict,
    transform_id,
)

NOTE09_INPUT = (
    "Proceedings of the ﬁrst “Workshop” – Łódź, Gödel & Erdős,  pp. 12—15, https://doi.org/10.1/ABC"
)


def test_note09_normalize_example() -> None:
    # docs/research/09 section 4.5, verified output
    assert loose(NOTE09_INPUT) == (
        'proceedings of the first "workshop" - lodz, godel & erdos, pp. 12-15, https://doi.org/10.1/abc'
    )


def test_strict_keeps_case_diacritics_and_doi_form() -> None:
    assert strict(NOTE09_INPUT) == (
        'Proceedings of the first "Workshop" - Łódź, Gödel & Erdős, pp. 12-15, https://doi.org/10.1/ABC'
    )
    assert strict("https://doi.org/10.1145/X") == "https://doi.org/10.1145/X"


def test_loose_doi_canonicalization() -> None:
    assert loose("See https://doi.org/10.1145/3292500.3330701.") == "see doi:10.1145/3292500.3330701."
    assert loose("http://dx.doi.org/10.1000/XYZ") == "doi:10.1000/xyz"
    assert loose("DOI: 10.1000/x") == "doi:10.1000/x"
    assert loose("doi:doi:10.1000/x") == "doi:10.1000/x"
    # elsarticle-harv emits \DOIprefix\doi{...} -> "doi:doi:..." (docs/research/09 section 4.4)
    assert loose("DOI: doi: 10.1000/x") == "doi:10.1000/x"
    assert canonicalize_dois("https://doi.org/10.1/x") == "https://doi.org/10.1/x"  # needs 10.NNNN/


def test_hyphenation_join_only_across_line_breaks() -> None:
    assert join_hyphenation("exam-\n  ple 5998-6008") == "example 5998-6008"
    assert strict("Uszko-\nreit, pp. 5998-6008") == "Uszkoreit, pp. 5998-6008"
    assert strict("Uszko-\nreit", join_hyphens=False) == "Uszko- reit"
    assert strict("exam­\nple") == "example"  # soft hyphen at a line end
    assert strict("exam­ple") == "example"  # invisible elsewhere
    assert loose("Self-\nAttention") == "selfattention"
    assert loose("Self-\nAttention", join_hyphens=False) == "self- attention"


def test_tex_quotes_and_ligatures() -> None:
    assert strict("``Attention'' is ‘all’") == "\"Attention\" is 'all'"
    assert strict("eﬃcient") == "efficient"


def test_whitespace_and_invisible() -> None:
    assert strict(" a  b​\tc\n") == "a b c"


def test_levels_and_transform_ids() -> None:
    assert normalize("X", TextLevel.STRICT) == "X"
    assert normalize("X") == "x"
    assert transform_id(TextLevel.STRICT) == STRICT == "compare.textnorm_strict@1"
    assert transform_id(TextLevel.LOOSE) == LOOSE == "compare.textnorm_loose@1"
    assert transform_id(TextLevel.LOOSE, join_hyphens=False) == "compare.textnorm_loose_unjoined@1"
    assert tuple(sorted(TRANSFORM_IDS)) == TRANSFORM_IDS
    assert len(set(TRANSFORM_IDS)) == 4
