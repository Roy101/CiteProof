# Typographic quotes and dashes are the subject matter of this module.
# ruff: noqa: RUF001, RUF002
"""Grammars for author-year styles (APA, Chicago author-date, Harvard, Elsevier Harvard,
ACL/natbib, MLA).

Shared by extract.pdf (PDF references) and formats.bbl (hand-written thebibliography /
\\bibitem); input is the reference text, output is fields with code-point spans, rule ids
and confidence.

An author-year grammar is a :class:`~citeproof.core.refparse.numeric.StyleGrammar` without a
label. The reference body is read by the shared :func:`~citeproof.core.refparse.numeric.
parse_with`: author block, the date right after it (``(2019a).``, ``(2019),``, ``. 2019.``,
``, 2019.``, ``(n.d.)``) or, for natbib-like styles, the date late in the entry, then title,
container, locators and publisher. The grammars differ in the preferred author-list grammar
(which breaks ties between equally good readings) and in how an unquoted title ends:

* ``sentence``: the title ends at ``. `` / ``? `` / ``! `` (APA, Chicago, Elsevier Harvard,
  natbib, ACL);
* ``comma``: it may also end at ``, `` (Harvard ``agsm``/``dcu``, which print
  ``Title, Journal 5(2): 1–10``). A comma inside a title gives competing readings, which are
  reported, never guessed.

Rule ids are ``refparse.author_year.<rule>@1``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from citeproof.core.refparse.authors import AUTHOR_GRAMMARS, ParsedReference
from citeproof.core.refparse.numeric import StyleGrammar, parse_with

__all__ = ["AUTHOR_YEAR_GRAMMARS", "GENERIC_AUTHOR_YEAR", "parse_author_year"]

#: Grammars of author-year styles, keyed by style id.
AUTHOR_YEAR_GRAMMARS: Final[Mapping[str, StyleGrammar]] = {
    g.style: g
    for g in (
        StyleGrammar(
            "apa",
            "author-year",
            "none",
            ("inverted", "first_inverted", "direct"),
            "sentence",
            "APA / apalike: Family, G. G., & Family, G. (2019). Title. Container, 5(2), 1–10.",
        ),
        StyleGrammar(
            "chicago",
            "author-year",
            "none",
            ("first_inverted", "inverted", "direct"),
            "sentence",
            "Chicago author-date: Family, G., G. Family, and G. Family (2019). Title. Container 5(2), 1–10.",
        ),
        StyleGrammar(
            "harvard",
            "author-year",
            "none",
            ("inverted", "first_inverted", "direct"),
            "comma",
            "Harvard (agsm, dcu): Family, G. & Family, G. (2019), ‘Title’, Container 5(2), 1–10.",
        ),
        StyleGrammar(
            "elsevier-harv",
            "author-year",
            "none",
            ("inverted", "first_inverted", "direct"),
            "sentence",
            "Elsevier Harvard: Family, G., Family, G., 2019. Title. Container 5, 1–10.",
        ),
        StyleGrammar(
            "natbib",
            "author-year",
            "none",
            ("direct", "inverted"),
            "sentence",
            "natbib (plainnat, abbrvnat, unsrtnat): Given Family and Given Family. Title. Container,"
            " 5(2):1–10, 2019.",
        ),
        StyleGrammar(
            "acl",
            "author-year",
            "none",
            ("direct", "inverted"),
            "sentence",
            "ACL / ACM author-year: Given Family and Given Family. 2019. Title. In Container, pages 1–10.",
        ),
        StyleGrammar(
            "mla",
            "author-year",
            "none",
            ("first_inverted", "inverted", "direct"),
            "sentence",
            "MLA: Family, Given, and Given Family. “Title.” Container, vol. 5, no. 2, 2019, pp. 1–10.",
        ),
    )
}

#: The grammar used when an unlabelled list matches no specific style.
GENERIC_AUTHOR_YEAR: Final = StyleGrammar(
    "generic-author-year",
    "author-year",
    "none",
    AUTHOR_GRAMMARS,
    "sentence",
    "Any unlabelled style: authors, date, title, rest.",
)


def parse_author_year(text: str, style: str = GENERIC_AUTHOR_YEAR.style) -> ParsedReference:
    """Parse one author-year reference with the grammar of ``style`` (a key of
    :data:`AUTHOR_YEAR_GRAMMARS`, or ``generic-author-year``). Never raises."""
    grammar = AUTHOR_YEAR_GRAMMARS.get(style, GENERIC_AUTHOR_YEAR)
    return parse_with(text, grammar)
