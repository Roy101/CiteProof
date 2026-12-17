"""Title capitalization: tokens a sentence-casing style damages, the protected expected title,
whole-title over-protection and the bibliography-wide Title Case / sentence case mix."""

from __future__ import annotations

from pathlib import Path

import pytest

from citeproof.core.consistency.capitalization import (
    TITLE_CASE_MIX,
    classify_title_case,
    overprotected_inner,
    protect,
    title_case_mix,
    unprotected_tokens,
)
from tests.unit.consistency.helpers import project


def _tokens(raw: str, *, keeps_after_colon: bool = True) -> list[tuple[str, str]]:
    return [(t.text, t.reason) for t in unprotected_tokens(raw, keeps_after_colon=keeps_after_colon)]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Pre-training of Deep Bidirectional Transformers", []),
        ("BERT: Pre-training of deep bidirectional transformers", [("BERT", "mixed_case")]),
        ("A study of GPUs and ResNet models", [("GPUs", "mixed_case"), ("ResNet", "mixed_case")]),
        (
            "Fast Bayesian inference with Gaussian processes",
            [("Bayesian", "proper_noun"), ("Gaussian", "proper_noun")],
        ),
        (
            "Learning in 3D with CO2 and NaCl",
            [("3D", "mixed_case"), ("CO2", "mixed_case"), ("NaCl", "mixed_case")],
        ),
        ("Fe-based superconductors", []),  # the first word keeps its capital
        ("Doped Fe-based superconductors", [("Fe", "element")]),
        ("As a rule, In and No are words", []),
        ("Vitamin D and the C language", [("D", "single_letter"), ("C", "single_letter")]),
        ("Complexity in $O(n \\log n)$ time", [("$O(n \\log n)$", "math")]),
        ("Self-Attention for COVID-19 forecasting", [("COVID", "mixed_case")]),
        ("An analysis of {BERT} and {G}aussian processes", []),
        ("{B}ERT models", [("ERT", "mixed_case")]),
        ("Text in \\emph{English}", []),  # macro arguments are brace-protected for bibtex
        ('{\\"O}sterreich and {\\"U}berlingen', []),
        ("Parkinson's disease in Europe", [("Europe", "proper_noun")]),
        ("Part II of the analysis", [("II", "mixed_case")]),
        # prefixes that are also element symbols (S-IEEEtran-dev, 'Bi-directionally')
        ("A systematic approach to Bi-directionally coupled systems", []),
        ("Re-evaluation of Co-operative games", []),
        ("Doped Bi films", [("Bi", "element")]),
        ("Rat serum after Wang-Bi tablet", [("Bi", "element")]),
        ("{{Whole Title With BERT}}", []),
    ],
)
def test_unprotected_tokens(raw: str, expected: list[tuple[str, str]]) -> None:
    assert _tokens(raw) == expected


def test_first_word_after_colon() -> None:
    raw = "Deep learning: Methods and applications"
    assert _tokens(raw) == []  # bibtex keeps the case after ': '
    assert _tokens(raw, keeps_after_colon=False) == [("Methods", "after_colon")]


def test_protect_wraps_exactly_the_tokens() -> None:
    raw = "Fast Bayesian inference for BERT-based models: A GPU study"
    tokens = unprotected_tokens(raw)
    assert protect(raw, tokens) == "Fast {Bayesian} inference for {BERT}-based models: A {GPU} study"
    # the protected title has nothing left to protect, and decodes to the same text
    assert unprotected_tokens(protect(raw, tokens)) == ()


def test_overprotected() -> None:
    assert overprotected_inner("{Whole Title}") == "Whole Title"
    assert overprotected_inner("  {Whole Title} ") == "Whole Title"
    assert overprotected_inner("{BERT} and {GPT}") is None
    assert overprotected_inner("Plain title") is None
    assert overprotected_inner("{ }") is None


@pytest.mark.parametrize(
    ("raw", "form"),
    [
        ("Deep Residual Learning for Image Recognition", "title"),
        ("Deep residual learning for image recognition", "sentence"),
        ("Attention Is All You Need", "title"),
        ("Highly accurate protein structure prediction with {AlphaFold}", "sentence"),
        ("Deep Learning", None),  # too few content words
        ("Deep residual Learning for Image recognition", None),  # mixed
        ("A Bayesian view of BERT models", "sentence"),  # proper nouns and acronyms are not evidence
        ("A Bayesian Model of BERT", None),  # one content word left after exclusions
    ],
)
def test_classify_title_case(raw: str, form: str | None) -> None:
    assert classify_title_case(raw) == form


BIB = r"""
@article{a, title = {Deep Residual Learning for Image Recognition}, author = {A, B}, journal = {J}, year = {2016}}
@article{b, title = {Attention Is All You Need in Modern Networks}, author = {A, B}, journal = {J}, year = {2017}}
@article{c, title = {Highly accurate protein structure prediction with deep models}, author = {A, B}, journal = {J}, year = {2021}}
@article{d, title = {Deep Learning}, author = {A, B}, journal = {J}, year = {2015}}
"""


def test_title_case_mix(tmp_path: Path) -> None:
    p = project(tmp_path, {"refs.bib": BIB})
    found = p.out.document_facts.stage_findings[TITLE_CASE_MIX]
    assert [f.discriminator for f in found] == ["key:c"]
    assert found[0].message_args["detail"] == (
        "the title of 'c' is in sentence case, while 2 of 3 titles are in Title Case"
    )
    assert found[0].field == "title"


def test_title_case_tie_reports_nothing(tmp_path: Path) -> None:
    # On a tie no form prevails, so neither title is the inconsistent one (a benchmark .bbl with
    # 6 of 12 titles in each form reported six entries "while 6 of 12 titles are in sentence case").
    bib = r"""
@article{x, title = {Highly accurate protein structure prediction}, author = {A, B}, journal = {J}, year = {2021}}
@article{y, title = {Deep Residual Learning for Image Recognition}, author = {A, B}, journal = {J}, year = {2016}}
"""
    p = project(tmp_path, {"refs.bib": bib})
    assert TITLE_CASE_MIX not in p.out.document_facts.stage_findings


def test_consistent_titles_have_no_mix(tmp_path: Path) -> None:
    bib = BIB.replace(
        "Highly accurate protein structure prediction with deep models",
        "Highly Accurate Structure Prediction",
    )
    p = project(tmp_path, {"refs.bib": bib})
    assert TITLE_CASE_MIX not in p.out.document_facts.stage_findings
    assert title_case_mix(()) == ()
