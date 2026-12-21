"""Line joining and de-hyphenation for PDF references: re-exported from
:mod:`citeproof.core.refparse.join`, where the joiner lives so that plain-text reference lists
(:mod:`citeproof.formats.reflist`) use the very same rules. The names below are the same
objects, so PDF extraction is unchanged by the move."""

from __future__ import annotations

from citeproof.core.refparse.join import (
    COMPOUND_PREFIXES,
    DEFAULT_WORDLIST,
    JoinDecision,
    JoinedText,
    JoinKind,
    Segment,
    WordList,
    WordListRef,
    join_lines,
    strip_superscripts,
)

__all__ = [
    "COMPOUND_PREFIXES",
    "DEFAULT_WORDLIST",
    "JoinDecision",
    "JoinKind",
    "JoinedText",
    "Segment",
    "WordList",
    "WordListRef",
    "join_lines",
    "strip_superscripts",
]
