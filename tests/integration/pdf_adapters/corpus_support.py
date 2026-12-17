"""Shared helpers for the PDF adapter tests: fixture paths, corpus metadata and cached reads."""

from __future__ import annotations

import functools
import json
from pathlib import Path
from typing import Any

from citeproof.adapters.pdf.plumber import read_pdf
from citeproof.extract.pdf.raw import RawPdf

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "tests" / "fixtures" / "pdf"


def corpus() -> list[dict[str, Any]]:
    data = json.loads((FIXTURES / "corpus.json").read_text(encoding="utf-8"))
    fixtures: list[dict[str, Any]] = data["fixtures"]
    return fixtures


CORPUS = corpus()
NAMES = [f["name"] for f in CORPUS]
HYPERREF = [f["name"] for f in CORPUS if f["hyperref"]]
NO_HYPERREF = [f["name"] for f in CORPUS if not f["hyperref"] and f["references"] > 0]


def meta(name: str) -> dict[str, Any]:
    for f in CORPUS:
        if f["name"] == name:
            return f
    raise KeyError(name)


@functools.cache
def read_fixture(name: str) -> RawPdf:
    """Read ``<name>.pdf`` once per test session."""
    return read_pdf((FIXTURES / f"{name}.pdf").read_bytes())


def corpus_hash_lines() -> str:
    """``<name> <RawPdf canonical hash>`` for every fixture, one per line, in corpus order.

    Each call reads the PDFs afresh (no cache), so it can be run in a new interpreter by the
    determinism probe.
    """
    lines = []
    for name in NAMES:
        raw = read_pdf((FIXTURES / f"{name}.pdf").read_bytes())
        lines.append(f"{name} {raw.canonical_hash()}\n")
    return "".join(lines)
