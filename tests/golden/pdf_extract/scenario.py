"""The ``pdf_extract`` golden scenario: the extraction of every PDF fixture, as canonical JSON.

The inputs are the committed fixture PDFs (``tests/fixtures/pdf``) and the packaged
de-hyphenation word list; :func:`citeproof.extract.pdf.selfcheck.extract_pdf` is pure, so the
bytes depend on nothing else.
"""

from __future__ import annotations

from pathlib import Path

from citeproof.adapters.data import read_bytes
from citeproof.adapters.pdf.plumber import read_pdf
from citeproof.extract.pdf.joiner import DEFAULT_WORDLIST, WordList
from citeproof.extract.pdf.selfcheck import extract_pdf
from citeproof.model.base import sha256_hex
from tests.integration.pdf_adapters.corpus_support import FIXTURES, NAMES

EXPECTED = Path(__file__).parent / "expected"


def extraction_json(name: str) -> bytes:
    """Read the fixture afresh and return the canonical JSON of its extraction."""
    words = WordList.from_bytes(read_bytes(DEFAULT_WORDLIST), DEFAULT_WORDLIST)
    raw = read_pdf((FIXTURES / f"{name}.pdf").read_bytes())
    return extract_pdf(raw, words).canonical_json()


def corpus_extraction_hashes() -> str:
    """``<name> <sha256 of the extraction JSON>`` per fixture, one per line (for child processes)."""
    return "".join(f"{name} {sha256_hex(extraction_json(name))}\n" for name in NAMES)
