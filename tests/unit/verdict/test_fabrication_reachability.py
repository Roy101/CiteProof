"""Regression tests for ``search.no_candidate`` on titles with math or markup residue
(``signal.title_markup@1``, VERIFICATION_PROTOCOL.md sections 2.2 and 7.2).

The case is minimised from a genuine ATLAS paper in the development corpus: its DOI carries a
typo (``1126`` for ``4126``), so doi.org/ra says it does not exist, and its title carries
residue of MathML converted to text (``$$sqrts=8$$ s = 8 $${mathrmTeV}$$``). Crossref's search
returned only other ATLAS papers. Had a second registry also answered without a candidate, the
paper would have been called LIKELY_FABRICATED on the strength of a search for a title that no
registry indexes in that form."""

from __future__ import annotations

import pytest

from citeproof.core.verdict.signals import TITLE_MARKUP_RULE, strong_groups, title_markup_residue
from citeproof.model import Outcome, Verdict, WorkKind
from citeproof.model.enums import IndependenceGroup, SignalStrength
from tests.unit.verdict.builders import Run, entry, provider_record
from tests.unit.verdict.test_decision_rows import fabricated

ATLAS_TYPO_DOI = "10.1140/epjc/s10052-016-1126-5"
ATLAS_TITLE_BIB = (
    r"Measurement of the charged-particle multiplicity inside jets from \$\$sqrts=8\$\$ s = 8 "
    r"\$\${mathrmTeV}\$\$ {TeV} pp collisions with the {ATLAS} detector"
)
#: The same title as the .bbl and PDF tracks give it (MathML braces dropped).
ATLAS_TITLE_TEXT = (
    "Measurement of the charged-particle multiplicity inside jets from $$sqrts=8$$ s = 8 "
    "$$mathrmTeV$$ TeV pp collisions with the ATLAS detector"
)


def _atlas_entry(title: str) -> Run:
    rec = entry(
        {
            "author": "{Atlas Collaboration} and Aad, G. and Abbott, B. and Abdallah, J. and others",
            "title": title,
            "journal": "The European Physical Journal C",
            "volume": "76",
            "number": "6",
            "pages": "322",
            "year": "2016",
            "doi": ATLAS_TYPO_DOI,
        }
    )
    other_atlas = provider_record(
        "crossref",
        "10.1140/epjc/s10052-016-4203-9",
        title="Measurement of the inclusive jet cross-sections in proton-proton collisions at 8 TeV",
        authors="M. Aaboud; G. Aad; B. Abbott",
        year=2016,
        doi="10.1140/epjc/s10052-016-4203-9",
        container="The European Physical Journal C",
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.ra(ATLAS_TYPO_DOI, Outcome.NOT_FOUND)
    run.search("crossref", Outcome.FOUND, other_atlas)
    run.search("openalex", Outcome.NOT_FOUND)
    return run


@pytest.mark.parametrize("title", [ATLAS_TITLE_BIB, ATLAS_TITLE_TEXT])
def test_math_residue_title_is_never_likely_fabricated(title: str) -> None:
    res = _atlas_entry(title).decide()
    assert res.verdict is not Verdict.LIKELY_FABRICATED
    assert res.verdict is Verdict.UNVERIFIED
    sig = next(s for s in res.signals if s.code == "search.no_candidate")
    assert sig.strength is SignalStrength.MODERATE
    assert TITLE_MARKUP_RULE in sig.detail
    assert strong_groups(res.signals) == (IndependenceGroup.DOI_RA,)


def test_title_without_residue_keeps_the_strong_signal() -> None:
    """The guard costs nothing on an ordinary title: the protocol case still fires."""
    res = fabricated(openalex=Outcome.NOT_FOUND).decide()
    assert res.verdict is Verdict.LIKELY_FABRICATED
    sig = next(s for s in res.signals if s.code == "search.no_candidate")
    assert sig.strength is SignalStrength.STRONG


@pytest.mark.parametrize(
    ("title", "residue"),
    [
        (ATLAS_TITLE_TEXT, "$"),
        ("Measurement at sqrts 8 mathrmTeV with the ATLAS detector", "sqrt"),
        ("Search for the decay H\\to b b", "\\to"),
        ("Spin x^{2} and y_{i} models", "^{"),
        ("A <mml:math> title", "<mml:"),
        ("Unbalanced {brace in a title", "{"),
        ("Unbalanced brace} in a title", "}"),
    ],
)
def test_title_markup_residue_found(title: str, residue: str) -> None:
    assert title_markup_residue(title) == residue


@pytest.mark.parametrize(
    "title",
    [
        "Deep residual learning for image recognition",
        "Fraction of fractures in fractal media",
        "Textual entailment with BERT",
        "Mathematical foundations of {ATLAS} detector calibration",
        "Under-the-bar pricing: x-y plots",
    ],
)
def test_title_markup_residue_ignores_ordinary_titles(title: str) -> None:
    assert title_markup_residue(title) is None
