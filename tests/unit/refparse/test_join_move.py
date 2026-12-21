"""The joiner moved to core.refparse.join; the PDF module re-exports the same objects."""

from __future__ import annotations

import citeproof.core.refparse.join as core_join
import citeproof.extract.pdf.joiner as pdf_joiner


def test_pdf_joiner_reexports_the_same_objects() -> None:
    assert pdf_joiner.join_lines is core_join.join_lines
    for name in (
        "COMPOUND_PREFIXES",
        "DEFAULT_WORDLIST",
        "JoinDecision",
        "JoinedText",
        "WordList",
        "strip_superscripts",
    ):
        assert getattr(pdf_joiner, name) is getattr(core_join, name)
