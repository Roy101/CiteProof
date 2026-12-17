"""Paths and loaders for the ``.bbl`` fixtures (``tests/fixtures/bbl``, ``tests/fixtures/pdf``)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2] / "fixtures"
BBL = ROOT / "bbl"
BIBTEX = BBL / "bibtex"
BIBLATEX = BBL / "biblatex"
HANDWRITTEN = BBL / "handwritten"
PDF_CORPUS = ROOT / "pdf"

#: The styles of research note 09 section 4.4 (reference outputs in ``note09_expected.json``).
NOTE09_STYLES: tuple[str, ...] = (
    "IEEEtran",
    "ACM-Reference-Format",
    "splncs04",
    "elsarticle-num",
    "elsarticle-harv",
    "apalike",
    "apacite",
    "plainnat",
    "vancouver",
)

#: Every style rendered for ``bibtex/sample.bib``.
ALL_STYLES: tuple[str, ...] = (*NOTE09_STYLES, "elsarticle-num-names", "unsrt", "plain")

#: Keys cited by the job ``.aux`` used to render the style fixtures, in citation order.
CITED: tuple[str, ...] = ("vaswani2017", "goedel2020", "knuth1984")


def style_bbl(style: str) -> bytes:
    return (BIBTEX / f"{style}.bbl").read_bytes()


def note09_expected() -> dict[str, list[dict[str, Any]]]:
    data: dict[str, list[dict[str, Any]]] = json.loads((BIBTEX / "note09_expected.json").read_text("utf-8"))
    return data
