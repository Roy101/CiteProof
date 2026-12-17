# Typographic quotes and dashes are the subject matter of this module.
# ruff: noqa: RUF001, RUF002, RUF003
"""Grammars for numbered styles (IEEE, ACM, Vancouver, Springer LNCS numbered).

Shared by extract.pdf (PDF references) and formats.bbl (hand-written thebibliography /
\\bibitem); input is text plus a span map, output is fields with spans, rule ids and
confidence.

A grammar is a :class:`StyleGrammar`: the label form, the preferred author-list grammar
(:mod:`citeproof.core.refparse.authors`) and how an unquoted title ends (``sentence``: at
``. ``/``? ``/``! ``; ``comma``: also at ``, ``). The reference body after the author block
is read by :func:`parse_with`, which this module shares with
:mod:`citeproof.core.refparse.author_year`, because numbered and author-date lists differ
only in the label and in where the date sits:

1. **Label** (``[12]``, ``12.``, ``(12)``, ``[Knu84]``) at the start of the text.
2. **Identifiers** anywhere: DOI (bare, ``doi:``, ``https://doi.org/``), URL and arXiv id.
3. **Authors** by the author FSM, including ``(Eds.)`` lists and the repeat dash.
4. **Date after the authors** (``(2019a).``, ``. 2019.``, ``, 2019.``, ``(n.d.)``) when
   present: the author-date layout. Otherwise the year is read late, from the rest.
5. **Title.** A quoted title (``“…”``, ``‘…’``, ``"…"``) is delimited exactly. Otherwise the
   text after the authors is cut at candidate boundaries into segments, and the first
   *anchor* segment is found: one that starts with a cue (``In:``, ``Tech. Rep.``,
   ``PhD thesis``, ``arXiv preprint``, ``URL``, ...), contains a volume/page locator or a
   year (``Journal 30(2), 1–10``), or starts with one (``2017;30:5998``: the container is the
   segment before it). The anchor fixes how many segments may sit between the title and it,
   which leaves either exactly one title reading (HIGH) or several. Several readings give
   the shortest title as the value, confidence LOW, ``field_boundary_ambiguous`` and the
   other readings as alternatives, in order. A title that is not ended by any delimiter is
   MEDIUM with ``title_boundary_guessed``.
6. **Rest.** Container (``journal`` or ``booktitle``, skipping an ``In`` editor list),
   ``volume``, ``number``, ``pages`` (ordered locator patterns), the late ``year`` (strong
   positions only: ``(2017)``, ``2017;``, ``, 2017.``; distinct competing values give
   ``year_ambiguous``), and ``address``/``publisher`` written as ``Place: Publisher``.

Rule ids are ``refparse.numeric.<rule>@1`` for numbered grammars and
``refparse.author_year.<rule>@1`` for author-date grammars. Nothing is inferred beyond the
printed text, and the parse never raises on any input string.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Final, Literal

from citeproof.core.refparse.authors import (
    AUTHOR_GRAMMARS,
    AuthorGrammar,
    AuthorList,
    ParsedField,
    ParsedReference,
    make_uncertainty,
    parse_authors,
)
from citeproof.model.enums import Confidence
from citeproof.model.fields import Alternative

__all__ = [
    "GENERIC_NUMERIC",
    "MAX_PARSE_TEXT",
    "NUMERIC_GRAMMARS",
    "StyleGrammar",
    "body_boundaries",
    "parse_numeric",
    "parse_with",
]

LabelForm = Literal["bracket", "dot", "paren", "alpha", "none", "any"]
TitleMode = Literal["sentence", "comma"]


@dataclass(frozen=True, slots=True)
class StyleGrammar:
    """One reference-list grammar (see the module docstring)."""

    style: str
    family: Literal["numeric", "author-year"]
    label: LabelForm
    authors: tuple[AuthorGrammar, ...]
    title_mode: TitleMode
    description: str

    @property
    def module(self) -> str:
        return "numeric" if self.family == "numeric" else "author_year"

    def rule(self, name: str) -> str:
        return f"refparse.{self.module}.{name}@1"


#: Grammars of numbered styles, keyed by style id.
NUMERIC_GRAMMARS: Final[Mapping[str, StyleGrammar]] = {
    g.style: g
    for g in (
        StyleGrammar(
            "ieee",
            "numeric",
            "bracket",
            ("direct", "inverted"),
            "sentence",
            "IEEE: A. B. Family, “Title,” Container, vol. 5, no. 2, pp. 1–10, 2019.",
        ),
        StyleGrammar(
            "acm",
            "numeric",
            "bracket",
            ("direct", "inverted"),
            "sentence",
            "ACM: Given Family and Given Family. 2019. Title. Container 5, 2 (2019), 1–10.",
        ),
        StyleGrammar(
            "lncs",
            "numeric",
            "dot",
            ("inverted", "direct"),
            "sentence",
            "Springer LNCS: Family, G., Family, G.: Title. Container 5(2), 1–10 (2019)",
        ),
        StyleGrammar(
            "vancouver",
            "numeric",
            "dot",
            ("vancouver", "direct"),
            "sentence",
            "Vancouver/NLM: Family AB, Family C. Title. Container. 2019;5(2):1-10.",
        ),
        StyleGrammar(
            "elsevier-num",
            "numeric",
            "bracket",
            ("direct", "inverted"),
            "comma",
            "Elsevier numbered: A. B. Family, Title, Container 5 (2) (2019) 1–10.",
        ),
        StyleGrammar(
            "siam",
            "numeric",
            "bracket",
            ("direct", "inverted"),
            "comma",
            "SIAM: A. B. Family, Title, Container, 5 (2019), pp. 1–10.",
        ),
        StyleGrammar(
            "plain",
            "numeric",
            "bracket",
            ("direct", "inverted"),
            "sentence",
            "BibTeX plain/unsrt/abbrv: Given Family and Given Family. Title. Container, 5(2):1–10, 2019.",
        ),
        StyleGrammar(
            "biblatex-numeric",
            "numeric",
            "bracket",
            ("direct", "inverted"),
            "sentence",
            "biblatex numeric: Given Family. “Title.” In: Container 5.2 (2019), pp. 1–10.",
        ),
        StyleGrammar(
            "alpha",
            "numeric",
            "alpha",
            ("direct", "inverted"),
            "sentence",
            "BibTeX alpha: [Fam19] Given Family. Title. Container, 5(2):1–10, 2019.",
        ),
    )
}

#: The grammar used when a numbered list matches no specific style.
GENERIC_NUMERIC: Final = StyleGrammar(
    "generic-numeric",
    "numeric",
    "any",
    AUTHOR_GRAMMARS,
    "sentence",
    "Any numbered style: label, authors, title, rest.",
)

# -- patterns ------------------------------------------------------------------------------------

_YEAR: Final = r"(?:1[5-9]\d\d|20\d\d)"
_RANGE: Final = r"[A-Za-z]?\d+(?:\s*[–—-]{1,2}\s*[A-Za-z]?\d+(?:\.e\d+)?)?"

_LABEL_BRACKET_RE: Final = re.compile(r"\s*\[\s*(\d{1,4})\s*\]\s*")
_LABEL_DOT_RE: Final = re.compile(r"\s*(\d{1,4})\.\s+")
_LABEL_PAREN_RE: Final = re.compile(r"\s*\(\s*(\d{1,4})\s*\)\s+")
_LABEL_ALPHA_RE: Final = re.compile(
    r"\s*\[([^\[\]\s\d][^\[\]\s]{0,23}|[^\[\]\s]{1,12}\s[^\[\]\s]{1,12})\]\s*"
)

_DOI_RE: Final = re.compile(
    r"(?:https?://(?:dx\.)?doi\.org/|\bdoi:\s*|\bDOI:?\s*)?(?P<doi>10\.\d{4,9}/[^\s\"<>]+)", re.IGNORECASE
)
_URL_RE: Final = re.compile(r"(?:https?|ftp)://[^\s\"<>]+")
_ARXIV_RE: Final = re.compile(
    r"\barXiv:\s*(?P<id>\d{4}\.\d{4,5}(?:v\d+)?|[a-z][a-z.\-]*/\d{7}(?:v\d+)?)", re.IGNORECASE
)
_TRAILING_PUNCT: Final = ".,;:"

_YEAR_PAREN_RE: Final = re.compile(
    rf"\s*[,.]?\s*\(\s*(?P<y>{_YEAR})(?P<s>[a-z])?(?:\s*[,/–-]\s*\d{{1,4}})?"
    r"(?:\s*,\s*[A-Z][a-z]+\.?(?:\s+\d{1,2}(?:\s*[–-]\s*\d{1,2})?)?)?\s*\)"
)
#: A month before the year in a date slot: ``Webster, D. R., Dec. 2016. Title`` (Elsevier Harvard).
_MONTH_BEFORE: Final = (
    r"(?:(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|"
    r"Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?\s+(?:\d{1,2},?\s+)?)?"
)
_YEAR_BARE_RE: Final = re.compile(rf"\s*[.,]\s*{_MONTH_BEFORE}(?P<y>{_YEAR})(?P<s>[a-z])?\s*(?=[.,]\s|[.,]$)")
#: ``Kuhn, Thomas S. 1962. Title``: the initial's period doubles as the separator.
_YEAR_AFTER_INITIAL_RE: Final = re.compile(
    rf"\s+{_MONTH_BEFORE}(?P<y>{_YEAR})(?P<s>[a-z])?\s*(?=[.,]\s|[.,]$)"
)
_YEAR_ND_RE: Final = re.compile(
    r"\s*[,.]?\s*\(?\s*(?P<nd>n\.\s?d\.|in press|In press|forthcoming|Forthcoming|no date|s\.\s?d\.)\s*\)?"
)
_YEAR_ANY_RE: Final = re.compile(rf"(?<![\w/.\-]){_YEAR}(?P<s>[a-z])?(?![\w/\-]|\.\d)")

_OPEN_TO_CLOSE: Final[Mapping[str, str]] = {
    "“": '”"',
    '"': '"”',
    "‘": "’'",
    "'": "'’",
    "«": "»",
    "„": '“”"',
}

_ABBREVIATIONS: Final[frozenset[str]] = frozenset(
    """
    acad acta adv al am ann appl approx apr assoc aug av bd bull ca cf ch chem co col comm
    commun comput conf corp dec dept diss dr ed eds edn eng eq et etc eur feb fig figs hrsg ibid
    inc ind inf info inst int intl j jan jour jpn jr jul jun lett ltd mag mar math mech med mr
    mrs ms mt nat natl no nos nov nr oct op p ph phil phys pp pr proc prof pt publ q rep repr
    res rev s sci sec sep sept ser soc sr st stat suppl symp syst tech theor trans transl univ
    vol vols vs yr
    anal artif autom electron inform intell lang mach netw optim softw technol
    """.split()  # noqa: SIM905
)

_CUE_RE: Final = re.compile(
    r"(?:In:|In\s|in:|in\s(?=[A-Z\d“\"‘'])|Tech(?:nical)?\.?\s+[Rr]ep|Technical\s+[Rr]eport|Tech\.\s+rep"
    r"|Ph\.?\s?D\.?\s+(?:[Tt]hesis|[Dd]issertation)|PhD\s+[Tt]hesis|Doctoral\s+[Dd]issertation"
    r"|Master'?s\s+[Tt]hesis|M\.?\s?Sc\.?\s+[Tt]hesis|[Dd]iploma\s+[Tt]hesis|[Hh]abilitation"
    r"|arXiv(?:\s+preprint|:)|CoRR\b|[Pp]reprint\b|Available(?:\s+(?:at|from|online))?:?|URL\b"
    r"|\[Online\]|https?://|doi:|DOI\b|Accessed\b|Retrieved\b|Ed\.\s+by|[Ee]dited\s+by"
    r"|[Ii]n\s+[Pp]ress\b|[Ff]orthcoming\b|[Uu]npublished\b|[Ss]ubmitted\b|Report\s+No|Patent\b"
    r"|Technical\s+[Nn]ote|Working\s+[Pp]aper|ISBN\b|ISSN\b|PMID\b|[Vv]ol\.\s*\d)"
)
#: Cues that introduce a link or an identifier rather than the container.
_LINK_CUE_RE: Final = re.compile(
    r"(?:Available(?:\s+(?:at|from|online))?:?|URL\b|\[Online\]|https?://|doi:|DOI\b|Accessed\b|Retrieved\b"
    r"|ISBN\b|ISSN\b|PMID\b)"
)
_IN_CUE_RE: Final = re.compile(r"\s*(?:In:|In\s|in:|in\s)\s*")
_THESIS_PHD_RE: Final = re.compile(r"Ph\.?\s?D\.?|PhD|Doctoral|[Dd]issertation|Habilitation|habilitation")
_THESIS_MASTER_RE: Final = re.compile(r"Master|M\.?\s?Sc\.?|[Dd]iploma")
_TECHREP_RE: Final = re.compile(
    r"Tech(?:nical)?\.?\s+[Rr]ep|Technical\s+[Rr]eport|Report\s+No|Working\s+[Pp]aper"
)
_PROC_RE: Final = re.compile(r"Proc\.|Proceedings|Conference|Conf\.|Workshop|Symposium|Congress|Meeting")

_LOCATOR_RE: Final = re.compile(
    r"\b[Vv]ol(?:ume)?\.?\s*\d|\b[Nn]o\.\s*\d|\bpp?\.\s*[A-Za-z]?\d|\bpages?\s+\d"
    rf"|\b\d+\s*\(\s*[\w–/-]+\s*\)\s*[:,]\s*[A-Za-z]?\d"
    rf"|\b\d+\s*(?:\(\s*\d+\s*\)\s*)?\(\s*{_YEAR}[a-z]?\s*\)"
    rf"|\b{_YEAR}[a-z]?(?:\s+[A-Z][a-z]{{2}}(?:\s+\d{{1,2}})?)?\s*;\s*\d"
    r"|\b\d+\s*:\s*[A-Za-z]?\d"
    r"|\b\d+\.\d+,\s*pp?\."
    r"|(?<=[^\W\d_])\s\d{1,4}(?:\(\s*[\w–/-]+\s*\))?\.\s+[a-z]?\d+(?![\d.]*\.\d)"
    r"|(?<![\w/.\-])\d+\s*[–—-]{1,2}\s*\d+(?![\w/\-])"
)
_JOURNAL_LOCATOR_RE: Final = re.compile(
    r"\b[Vv]ol(?:ume)?\.?\s*\d|\bpp?\.\s*[A-Za-z]?\d|\bpages\s+\d|:\s*[A-Za-z]?\d|\(\s*\d+\s*\)|;\s*\d"
    r"|(?<![\w/.\-])\d+\s*[–—-]{1,2}\s*\d+(?![\w/\-])"
)
_STRONG_YEAR_RE: Final = re.compile(
    rf"\(\s*(?P<a>{_YEAR})(?P<sa>[a-z])?\s*\)"
    rf"|(?<![\w/.\-])(?P<b>{_YEAR})(?P<sb>[a-z])?(?:\s+[A-Z][a-z]{{2}}(?:\s+\d{{1,2}})?)?\s*;"
    rf"|(?:^|[,;:]\s*|\.\s+|\s)(?P<c>{_YEAR})(?P<sc>[a-z])?(?=\s*(?:[.,;)]\s|[.,;)]?\s*$|,\s*pp?\.|\.\s*\[))"
)

#: ``Journal, 613-614:538-547``, ``Journal, 2012(6):41``, ``Journal, 76 Suppl 2(Suppl 2):22-25``,
#: ``Journal, E100.C (10):789-789``, ``Journal, 22(4): bbaa290``: a comma, a volume that may
#: be a range, a year, carry letters or a supplement, an optional issue, a colon and the pages
#: (natbib and BibTeX ``plain`` print ``volume(number):pages`` after the journal).
_SERIAL_LOCATOR_RE: Final = re.compile(
    r"(?<=,)\s*(?P<v>[A-Za-z]{0,2}\d[\w.]*(?:[–-][\w.]+)?(?:\s+Suppl\.?(?:\s*\d+)?)?)"
    r"\s*(?:\(\s*(?P<n>[^()]{1,12}?)\s*\))?\s*:\s*(?P<p>[A-Za-z]{0,8}\d+(?:\s*[–—-]{1,2}\s*[A-Za-z]?\d+(?:\.e\d+)?)?)"
)
#: ``Journal, (47):11-17``: an issue without a volume.
_ISSUE_ONLY_LOCATOR_RE: Final = re.compile(rf"(?<=,)\s*\(\s*(?P<n>\d+)\s*\)\s*:\s*(?P<p>{_RANGE})")
_MONTH_WORD_RE: Final = re.compile(
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|"
    r"Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?"
)
_MONTH_BEFORE_RE: Final = re.compile(rf"(?<![\w]){_MONTH_WORD_RE.pattern}\s*$")
_MONTH_AFTER_RE: Final = re.compile(rf"\s*{_MONTH_WORD_RE.pattern}(?!\w)")


def _in_date(text: str, start: int, end: int) -> bool:
    """Is ``text[start:end]`` a day or day range of a date (``December 10 - 16``,
    ``26-28 August 2020``) rather than a locator?"""
    return (
        _MONTH_BEFORE_RE.search(text, max(0, start - 12), start) is not None
        or _MONTH_AFTER_RE.match(text, end) is not None
    )


# volume / number / pages, in priority order: (pattern, structured?)
_VOLUME_RE: Final = re.compile(r"\b[Vv]ol(?:ume)?\.?\s*(?P<v>\d+[A-Za-z]?(?:[–-]\d+(?![\d(]))?)")
#: Page numbers printed with thousands grouped by a (thin) space, as IEEEtran sets them:
#: ``pp. 12 979–12 985`` is 12979–12985, never page 12.
_GROUPED = r"\d{1,3}(?:[ \u2009\u202f]\d{3})+(?!\d)"
_GROUPED_PAGES_RE: Final = re.compile(rf"\b(?:pp?\.|pages?)\s*(?P<p>{_GROUPED}\s*[–—-]{{1,2}}\s*{_GROUPED})")
_GROUP_SPACE_RE: Final = re.compile(r"(?<=\d)[ \u2009\u202f](?=\d{3}(?!\d))")
_LOCATOR_PATTERNS: Final[tuple[tuple[re.Pattern[str], bool], ...]] = (
    (_VOLUME_RE, True),
    (re.compile(r"\b(?:[Nn]o|[Nn]um|[Ii]ssue)\.?\s*(?P<n>\d+(?:[–/-]\d+)?)"), True),
    (_GROUPED_PAGES_RE, True),
    (re.compile(rf"\b(?:pp?\.|pages?|S\.)\s*(?P<p>{_RANGE})"), True),
    (_SERIAL_LOCATOR_RE, True),
    (_ISSUE_ONLY_LOCATOR_RE, True),
    # "Glossa 3(1): 26. 1–22.": an article number, then the page range
    (
        re.compile(
            r"(?<![\d.])(?P<v>\d+)\s*\(\s*(?P<n>\d+)\s*\)\s*:\s*\d+\.\s+(?P<p>\d+\s*[–—-]{1,2}\s*\d+)(?=\s*[.,;]|\s*$)"
        ),
        True,
    ),
    (
        re.compile(
            rf"\b{_YEAR}[a-z]?(?:\s+[A-Z][a-z]{{2}}(?:\s+\d{{1,2}})?)?\s*;\s*(?P<v>\d+)"
            rf"(?:\s*\(\s*(?P<n>[\w–/-]+)\s*\))?\s*:\s*(?P<p>{_RANGE})"
        ),
        True,
    ),
    (
        re.compile(
            rf"(?<![\d.])(?P<v>\d+)\s*\(\s*(?P<n>(?!{_YEAR}[a-z]?\s*\))[\w–/-]+)\s*\)\s*[:,]\s*(?P<p>{_RANGE})"
        ),
        True,
    ),
    (
        re.compile(
            rf"(?<![\d.–—-])(?<![\d.][,–—-]\s)(?P<v>\d+)(?:\s*,\s*(?P<n>\d+))?"
            rf"\s*(?:\(\s*(?P<n2>\d+)\s*\)\s*)?\(\s*{_YEAR}[a-z]?\s*\)"
            rf"(?:\s*[:,]?\s*(?:pp?\.\s*)?(?P<p>{_RANGE}))?"
        ),
        True,
    ),
    (re.compile(rf"(?<![\d.])(?P<v>\d+)\.(?P<n>\d+),\s*pp?\.\s*(?P<p>{_RANGE})"), True),
    (re.compile(rf"(?<![\d.:])(?P<v>\d+)\s*:\s*(?P<p>{_RANGE})"), True),
    (re.compile(rf"(?<![\d.])(?P<v>\d+)\.(?P<n>\d+)\s*\(\s*{_YEAR}[a-z]?\s*\)"), True),
    (
        # Unified Style Sheet for Linguistics: "Journal of Linguistics 49(3). 515-565.",
        # "Scientific Reports 11. 20001. DOI: ..." (an article number before the DOI)
        re.compile(
            r"(?<=[^\W\d_])\s+(?P<v>\d{1,4})(?:\(\s*(?P<n>[\w–/-]{1,10})\s*\))?\.\s+"
            r"(?P<p>[a-z]?\d+\s*[–—-]{1,2}\s*[a-z]?\d+(?=\.|\s|$)|\d+(?=\.?\s*(?:DOI\b|doi:|https?://|$)))"
        ),
        True,
    ),
    (re.compile(rf"(?<=[^\W\d_])\s+(?P<v>\d{{1,4}}),\s*(?P<p>{_RANGE})(?=\s*[.(]|\s*$)"), False),
    (
        re.compile(rf"(?<=[^\W\d_]),\s*(?P<v>\d{{1,4}}),\s*(?P<p>{_RANGE})(?=\s*[.(]|\s*$|\.?\s+https?:)"),
        False,
    ),
    (re.compile(r"(?<![\w/.\-])(?P<p>\d+\s*[–—-]{1,2}\s*\d+)(?![\w/\-])"), False),
)

_PLACE_PUBLISHER_RE: Final = re.compile(r"[A-Z][\w.'’ -]*(?:,\s*[A-Z][\w.'’ -]*)?\s*:\s*[A-Z][^:;()]*")
_PUBLISHER_RE: Final = re.compile(
    r"(?P<addr>[A-Z][\w.'’ -]*?(?:,\s*[A-Z][\w.'’ -]*?)?)\s*:\s*(?P<pub>[A-Z][^:;()]*?)"
    rf"(?=\s*[;,]\s*{_YEAR}|\s*\(\s*{_YEAR}|\.\s*$|\s*$|\.\s+[A-Z])"
)


# -- small helpers -------------------------------------------------------------------------------


def _strip_span(text: str, s: int, e: int, chars: str = " \t\n\r.,;:") -> tuple[int, int]:
    while s < e and text[s] in chars:
        s += 1
    while e > s and text[e - 1] in chars:
        e -= 1
    return s, e


def _overlaps(span: tuple[int, int], spans: Iterable[tuple[int, int]]) -> bool:
    return any(span[0] < b and a < span[1] for a, b in spans)


def _field(
    name: str,
    text: str,
    span: tuple[int, int],
    rule: str,
    confidence: Confidence = Confidence.HIGH,
    reasons: Sequence[str] = (),
    alternatives: Sequence[Alternative] = (),
    value: str | None = None,
) -> ParsedField:
    return ParsedField(
        name=name,
        value=" ".join(text[span[0] : span[1]].split()) if value is None else value,
        span=span,
        rule_id=rule,
        uncertainty=make_uncertainty(confidence, reasons, alternatives),
    )


def _strip_doi(raw: str) -> str:
    out = raw
    while out and out[-1] in ".,;:]}>'\"”’":
        out = out[:-1]
    while out.endswith(")") and out.count("(") < out.count(")"):
        out = out[:-1]
    return out


# -- stages ----------------------------------------------------------------------------------------


def _label(text: str, pos: int, g: StyleGrammar) -> tuple[ParsedField | None, int]:
    forms: tuple[tuple[str, re.Pattern[str]], ...] = (
        ("bracket", _LABEL_BRACKET_RE),
        ("dot", _LABEL_DOT_RE),
        ("paren", _LABEL_PAREN_RE),
        ("alpha", _LABEL_ALPHA_RE),
    )
    if g.label == "none":
        return None, pos
    for form, rx in forms:
        if g.label not in ("any", form) and not (g.label == "bracket" and form == "alpha"):
            continue
        m = rx.match(text, pos)
        if m is not None:
            return _field("label", text, m.span(1), g.rule(f"label_{form}")), m.end()
    return None, pos


def _identifiers(text: str, g: StyleGrammar) -> list[ParsedField]:
    out: list[ParsedField] = []
    doi_spans: list[tuple[int, int]] = []
    for m in _DOI_RE.finditer(text):
        value = _strip_doi(m.group("doi"))
        s = m.start("doi")
        span = (s, s + len(value))
        doi_spans.append((m.start(), span[1]))
        out.append(_field("doi", text, span, g.rule("doi"), value=value))
        break  # the first DOI is the reference's own; later ones are rare and listed by URL
    for m in _URL_RE.finditer(text):
        if _overlaps(m.span(), doi_spans):
            continue
        value = _strip_doi(m.group(0))
        span = (m.start(), m.start() + len(value))
        out.append(_field("url", text, span, g.rule("url"), value=value))
        break
    for m in _ARXIV_RE.finditer(text):
        out.append(_field("eprint", text, m.span("id"), g.rule("arxiv_id")))
        break
    return out


@dataclass(frozen=True, slots=True)
class _Boundary:
    title_end: int  # end of the text before the boundary (exclusive)
    rest: int  # start of the text after it


def _prev_word(text: str, i: int, lo: int) -> str:
    j = i
    while j > lo and (text[j - 1].isalpha() or text[j - 1] in ".-"):
        j -= 1
    return text[j:i]


def _is_sentence_dot(text: str, i: int, lo: int) -> bool:
    """Is the ``.`` at ``i`` the end of a sentence (not an initial or an abbreviation)?"""
    word = _prev_word(text, i, lo)
    core = word.strip(".-")
    if not core:
        if i > lo and text[i - 1].isdigit():
            nxt = re.match(r"\s*[a-z]?(\d+)\b", text[i + 1 :])
            if nxt is not None and re.fullmatch(_YEAR, nxt.group(1)) is None:
                # "Scientific Reports 11. 20001" / "33(1). 103-127": volume, then pages
                return False
        return True
    last = core.split(".")[-1]
    if len(last) == 1 and last.isupper():
        return False  # initial
    return last.lower() not in _ABBREVIATIONS


#: A capitalised abbreviation (``Conf.``, ``Comput.``, ``Vis.``) at the end of a string.
_VENUE_ABBREV_RE: Final = re.compile(r"(?<![\w.])[A-Z][a-z]{1,8}\.$")
#: The same, anywhere.
_ANY_ABBREV_RE: Final = re.compile(r"(?<![\w.])[A-Z][a-z]{1,8}\.(?=\s)")
_WORD_START_RE: Final = re.compile(r"[A-Z][a-z]")
_SENT_RE: Final = re.compile(r"[.?!](?=\s+\S)|\?(?=,)")
_COMMA_RE: Final = re.compile(r",(?=\s+\S)")
_SEMI_YEAR_RE: Final = re.compile(rf";(?=\s*{_YEAR}\b)")
_COMMA_IN_RE: Final = re.compile(r",(?=\s+(?:[Ii]n:\s|In\s+(?=[A-Z\d“\"‘']))\S)")
_DESCR_RE: Final = re.compile(
    r"\s+(?=\[[^\]]{2,80}\]|\((?:[Tt]ech|Technical|Report|Rep\.|Doctoral|Master|PhD|Ph\.|[Vv]ol|No\.|"
    r"\d+(?:st|nd|rd|th)\s+ed|Eds?\.|eds?\.|pp\.|Unpublished|[Pp]reprint|[Ii]n press)\b)"
)


def _abbreviated_venue_dot(text: str, pos: int, b: _Boundary) -> bool:
    """Is the period before boundary ``b`` part of an abbreviated venue name that started
    at ``pos`` (``Proc. IEEE Conf. Comput. Vis. Pattern Recognit.``)?"""
    end = b.title_end + 1
    if _VENUE_ABBREV_RE.search(text, pos, end) is None:
        return False
    word_start = text.rfind(" ", pos, b.title_end) + 1
    if not any(m.end() <= word_start for m in _ANY_ABBREV_RE.finditer(text, pos, end)):
        return False  # one abbreviation alone may end a sentence
    if _CUE_RE.match(text, b.rest) is not None:
        return False
    return _WORD_START_RE.match(text, b.rest) is not None


def _starts_field(text: str, i: int, *, comma: bool) -> bool:
    """Can a new field plausibly start at ``i`` (after a boundary)?"""
    if i >= len(text):
        return False
    ch = text[i]
    if ch.isdigit() or ch in "“\"‘'«„([":
        return True
    if ch.isalpha() and not ch.islower():
        return True
    if comma:
        return _CUE_RE.match(text, i) is not None or text.startswith(("pp.", "p. ", "vol.", "no."), i)
    return _CUE_RE.match(text, i) is not None


def _boundaries(text: str, lo: int, hi: int, mode: TitleMode) -> list[_Boundary]:
    found: dict[int, _Boundary] = {}

    def skip_ws(i: int) -> int:
        while i < hi and text[i].isspace():
            i += 1
        return i

    for m in _SENT_RE.finditer(text, lo, hi):
        i = m.start()
        ch = text[i]
        if ch == "." and not _is_sentence_dot(text, i, lo):
            continue
        rest = skip_ws(i + 1)
        if ch == "?" and text.startswith(",", i + 1):
            rest = skip_ws(i + 2)
        if not _starts_field(text, rest, comma=mode == "comma"):
            continue
        end = i + 1 if ch in "?!" else i
        found.setdefault(end, _Boundary(end, rest))
    if mode == "comma":
        for m in _COMMA_RE.finditer(text, lo, hi):
            rest = skip_ws(m.end())
            if _starts_field(text, rest, comma=True):
                found.setdefault(m.start(), _Boundary(m.start(), rest))
    else:
        # ", in: Proceedings" / ", In Proceedings" opens the container in sentence styles too
        for m in _COMMA_IN_RE.finditer(text, lo, hi):
            found.setdefault(m.start(), _Boundary(m.start(), skip_ws(m.end())))
    for m in _SEMI_YEAR_RE.finditer(text, lo, hi):
        found.setdefault(m.start(), _Boundary(m.start(), skip_ws(m.end())))
    for m in _DESCR_RE.finditer(text, lo, hi):
        found.setdefault(m.start(), _Boundary(m.start(), m.end()))
    out = sorted(found.values(), key=lambda b: (b.title_end, b.rest))
    # a later boundary must start after the previous one's rest
    clean: list[_Boundary] = []
    for b in out:
        if b.title_end <= lo or (clean and b.title_end < clean[-1].rest):
            continue
        clean.append(b)
    return clean


def body_boundaries(text: str, lo: int, hi: int, mode: TitleMode) -> list[tuple[int, int]]:
    """Field boundaries inside ``text[lo:hi]`` as ``(end of the text before, start of the
    text after)`` pairs, in order; ``mode`` as in :class:`StyleGrammar`. A sentence end
    that is also the end of the text is not a boundary."""
    return [(b.title_end, b.rest) for b in _boundaries(text, lo, hi, mode)]


@dataclass(frozen=True, slots=True)
class _Anchor:
    index: int  # segment index (1-based: segment k starts at boundary k-1)
    kind: Literal["cue", "start", "within"]
    min_between: int
    max_between: int  # -1: unbounded


def _segment_kind(text: str, s: int, e: int) -> tuple[Literal["cue", "start", "within"], int, int] | None:
    seg = text[s:e]
    if _CUE_RE.match(seg) is not None:
        if _LINK_CUE_RE.match(seg) is not None:
            # "DOI:", "URL", "Available at": a link may follow the container and the
            # imprint as well as the title, so any number of segments may sit in between
            return "cue", 0, -1
        return "cue", 0, 0
    starts_locator = seg[:1].isdigit() or seg.startswith(("(", "pp.", "p. ", "vol.", "Vol.", "no."))
    has_locator = _LOCATOR_RE.search(seg) is not None
    has_year = _STRONG_YEAR_RE.search(seg) is not None
    if starts_locator and (has_locator or has_year):
        # "30(2): 1-10" follows its journal directly; "pp. 1-10" may follow a container,
        # a publisher and a place
        if not seg.startswith(("pp.", "p. ")) and _JOURNAL_LOCATOR_RE.search(seg) is not None:
            return "start", 1, 1
        return "start", 1, -1
    if has_locator or has_year:
        return "within", 0, 0
    return None


@dataclass(frozen=True, slots=True)
class _TitleResult:
    field: ParsedField | None
    rest: int  # where the rest of the reference starts
    between: tuple[tuple[int, int], ...]  # spans of segments between title and anchor
    anchor_kind: str | None


def _quoted_title(text: str, pos: int, g: StyleGrammar) -> _TitleResult | None:
    opener = text[pos]
    closers = _OPEN_TO_CLOSE.get(opener)
    if closers is None:
        return None
    if opener in "“‘" and closers[0] in text[pos + 1 :]:
        # a typographic opener closes with its own typographic mark when there is one; a
        # straight quote inside is a quotation within the title
        closers = closers[0]
    i = pos + 1
    inner = False  # the opening mark began a quotation inside the title
    depth = 0  # nested quotations opened with the same typographic mark
    while i < len(text):
        ch = text[i]
        if ch == opener and opener not in closers:
            depth += 1
            i += 1
            continue
        if ch in closers and depth > 0:
            depth -= 1
            i += 1
            continue
        if ch in closers:
            nxt = text[i + 1] if i + 1 < len(text) else ""
            after = text[i + 1 :].lstrip()
            if nxt == ":" or (nxt.isspace() and text[i - 1] not in ",.?!" and after[:1].islower()):
                # '"Hardly there": Orthodox daughters ...' and '“Losers” and “winners”: ...':
                # a quotation inside the title, which goes on after the closing mark
                inner = True
                i += 1
                continue
            if not nxt or nxt.isspace() or nxt in ",.;)!?]":  # a closing mark, not an apostrophe
                s, e = _strip_span(text, pos if inner else pos + 1, i, " \t\n\r,;:")
                if e > s and text[e - 1] == "." and _is_sentence_dot(text, e - 1, s):
                    e -= 1
                if e <= s:
                    return None
                rest = i + 1
                while rest < len(text) and (text[rest].isspace() or text[rest] in ",.;:"):
                    rest += 1
                fld = _field("title", text, (s, e), g.rule("title_quoted"))
                return _TitleResult(fld, rest, (), "quoted")
        i += 1
    return None


def _title(
    text: str, pos: int, limit: int, g: StyleGrammar, mode: TitleMode, *, has_authors: bool
) -> _TitleResult:
    pos = _strip_span(text, pos, limit)[0]
    if pos >= limit:
        return _TitleResult(None, pos, (), None)
    if text[pos] in _OPEN_TO_CLOSE:
        quoted = _quoted_title(text, pos, g)
        if quoted is not None:
            return quoted
    bounds = _boundaries(text, pos, limit, mode)
    m = len(bounds)
    seg_start = [pos] + [b.rest for b in bounds]
    seg_end = [b.title_end for b in bounds] + [limit]
    anchor: _Anchor | None = None
    for k in range(1, m + 1):
        kind = _segment_kind(text, seg_start[k], seg_end[k])
        if kind is not None:
            anchor = _Anchor(k, kind[0], kind[1], kind[2])
            break
    if anchor is None:
        a, lo_b, hi_b = m + 1, 0, -1
    else:
        a, lo_b, hi_b = anchor.index, anchor.min_between, anchor.max_between
    # title = segments 0..t; t ranges over boundary indices; t == m: title runs to the limit
    hi_t = a - 1 - lo_b
    lo_t = 0 if hi_b < 0 else a - 1 - hi_b
    lo_t = max(lo_t, 0)
    hi_t = min(hi_t, m)
    reasons: list[str] = []
    fallback = False
    if lo_t > hi_t:
        lo_t = hi_t = max(0, min(a - 1, m))
        fallback = True
    choices = list(range(lo_t, hi_t + 1))

    def title_span(t: int) -> tuple[int, int]:
        end = bounds[t].title_end if t < m else limit
        return _strip_span(text, pos, end, " \t\n\r,;:")

    spans = [title_span(t) for t in choices]
    spans = [sp for sp in spans if sp[1] > sp[0]]
    if not spans:
        return _TitleResult(None, pos, (), None)
    confidence = Confidence.HIGH
    alternatives: list[Alternative] = []
    t0 = choices[0]
    if len(spans) > 1:
        confidence = Confidence.LOW
        reasons.append("field_boundary_ambiguous")
        for sp in spans[1:]:
            reading = " ".join(text[sp[0] : sp[1]].split())
            alternatives.append(Alternative(reading=reading, field_assignments={"title": reading}))
    elif fallback:
        confidence = Confidence.MEDIUM
        reasons.append("missing_expected_delimiter")
    elif t0 == m and anchor is None and not text[:limit].rstrip().endswith((".", "?", "!")):
        confidence = Confidence.MEDIUM
        reasons.append("title_boundary_guessed")
    elif anchor is not None and any(
        text[bounds[k].title_end] == "." and _SERIES_HINT_RE.search(text, seg_start[k + 1], seg_end[k + 1])
        for k in range(min(t0, m))
    ):
        # "Title. Monographs in Geometry and Topology, II. International Press, 1994.": the
        # title was read through a full stop up to the segment that holds the year or the
        # locators, and the sentence after the stop reads like a series or an edition; a
        # sentence without such words ("Title. (Translated title)") stays in the title
        confidence = Confidence.MEDIUM
        reasons.append("title_boundary_guessed")
        first = title_span(0)
        if first[1] > first[0]:
            reading = " ".join(text[first[0] : first[1]].split())
            alternatives.append(Alternative(reading=reading, field_assignments={"title": reading}))
    if not has_authors and m >= 1:
        # without an author block the first segment may be a corporate author and the
        # second one the title
        confidence = Confidence.LOW
        if "field_boundary_ambiguous" not in reasons:
            reasons.append("field_boundary_ambiguous")
        nxt = _strip_span(text, seg_start[1], seg_end[1])
        reading = " ".join(text[nxt[0] : nxt[1]].split())
        if reading and all(a.reading != reading for a in alternatives):
            alternatives.append(Alternative(reading=reading, field_assignments={"title": reading}))
    span = spans[0]
    rule = "title_unquoted" if not fallback else "title_before_anchor"
    if t0 == m:
        rule = "title_to_end"
    if len(spans) > 1 or (not has_authors and m >= 1):
        rule = "title_first_reading"
    fld = _field("title", text, span, g.rule(rule), confidence, reasons, alternatives)
    rest = bounds[t0].rest if t0 < m else limit
    between = tuple(_strip_span(text, seg_start[k], seg_end[k]) for k in range(t0 + 1, a) if 0 < k <= m)
    return _TitleResult(fld, rest, between, anchor.kind if anchor is not None else None)


def _late_year(
    text: str, lo: int, hi: int, protected: Sequence[tuple[int, int]], g: StyleGrammar
) -> tuple[ParsedField | None, str | None]:
    strong: list[tuple[int, int, str, str | None]] = []
    for m in _STRONG_YEAR_RE.finditer(text, lo, hi):
        for grp, sgrp in (("a", "sa"), ("b", "sb"), ("c", "sc")):
            if m.group(grp) is not None:
                span = m.span(grp)
                if not _overlaps(span, protected):
                    strong.append((span[0], span[1], m.group(grp), m.group(sgrp)))
    weak: list[tuple[int, int, str, str | None]] = []
    if not strong:
        for m in _YEAR_ANY_RE.finditer(text, lo, hi):
            span = (m.start(), m.start() + 4)
            if not _overlaps(span, protected):
                weak.append((span[0], span[1], text[span[0] : span[1]], m.group("s")))
    cands = strong or weak
    if not cands:
        return None, None
    values = list(dict.fromkeys(c[2] for c in reversed(cands)))  # latest first
    chosen = cands[-1]
    if strong:
        rule, conf, reasons = "year_late", Confidence.HIGH, []
    else:
        rule, conf, reasons = "year_bare", Confidence.MEDIUM, ["field_from_fallback_rule"]
    alternatives: list[Alternative] = []
    if len(values) > 1:
        conf = Confidence.LOW
        reasons.append("year_ambiguous")
        alternatives = [Alternative(reading=v) for v in values[1:]]
    if chosen[3]:
        reasons.append("year_suffix_letter")
    fld = _field("year", text, (chosen[0], chosen[1]), g.rule(rule), conf, reasons, alternatives)
    return fld, chosen[3]


def _locators(
    text: str,
    lo: int,
    hi: int,
    protected: Sequence[tuple[int, int]],
    year_spans: Sequence[tuple[int, int]],
    g: StyleGrammar,
) -> list[ParsedField]:
    """Volume, number and pages. A pattern may contain the year (``30 (2017) 5998``) but
    none of its captured values may overlap it or an identifier."""
    found: dict[str, ParsedField] = {}
    used: list[tuple[int, int]] = list(protected)
    for rx, structured in _LOCATOR_PATTERNS:
        for m in rx.finditer(text, lo, hi):
            if _overlaps(m.span(), protected):
                continue
            groups = {
                k: v
                for k, v in m.groupdict().items()
                if v is not None
                and not _overlaps(m.span(k), [*used, *year_spans])
                and not _in_date(text, *m.span(k))
            }
            if not groups:
                continue
            new: list[ParsedField] = []
            for grp, name in (("v", "volume"), ("n", "number"), ("n2", "number"), ("p", "pages")):
                if grp in groups and name not in found and all(f.name != name for f in new):
                    span = m.span(grp)
                    if (
                        name == "volume"
                        and re.fullmatch(_YEAR, groups[grp])
                        and rx is not _VOLUME_RE
                        and rx is not _SERIAL_LOCATOR_RE
                    ):
                        # "ICLR 2015 (2015)": a year-like number is a volume only after "vol."
                        # or in "Journal, 2012(6):41"
                        continue
                    conf = Confidence.HIGH if structured else Confidence.MEDIUM
                    reasons = () if structured else ("field_from_fallback_rule",)
                    rule = "locator" if structured else "locator_bare"
                    value = None
                    if rx is _GROUPED_PAGES_RE:
                        value = _GROUP_SPACE_RE.sub("", " ".join(groups[grp].split()))
                    new.append(_field(name, text, span, g.rule(rule), conf, reasons, value=value))
            if new:
                for f in new:
                    found[f.name] = f
                    if f.span is not None:
                        used.append(f.span)
                break
    pages = found.get("pages")
    if pages is not None and pages.span is not None:
        tail = _ARTICLE_PAGES_RE.match(text, pages.span[1], hi)
        if tail is not None and text[pages.span[0] : pages.span[1]].isdigit():
            # "16(2):19:1–19:21", "pages 4:1–4:15": an article number with its own page
            # range; the pages are the whole "19:1–19:21", not the article number alone
            span = (pages.span[0], tail.end())
            found["pages"] = replace(pages, value=text[span[0] : span[1]], span=span)
    return [found[k] for k in sorted(found)]


def _container(
    text: str,
    rest: int,
    hi: int,
    title: _TitleResult,
    locators: Sequence[ParsedField],
    year: ParsedField | None,
    g: StyleGrammar,
    mode: TitleMode,
) -> list[ParsedField]:
    """Journal or book title (and an ``In`` editor list) after the title."""
    out: list[ParsedField] = []
    has_volume = any(f.name == "volume" for f in locators)
    if title.between and title.anchor_kind == "start":
        s, e = title.between[0]
        inside = [f.span[0] for f in locators if f.span is not None and s <= f.span[0] < e]
        if inside:
            # "The Linguistic Review 33(1). 103-127": the volume is printed in the segment
            # of the journal name
            s, e = _strip_span(text, s, min(inside), " \t\n\r.,;:(")
        if e > s:
            name = "journal" if has_volume or len(title.between) == 1 else "booktitle"
            out.append(_field(name, text, (s, e), g.rule("container_segment")))
        return out
    if title.anchor_kind not in ("cue", "within", "quoted"):
        return out
    pos = rest
    cue = _IN_CUE_RE.match(text, pos, hi)
    if title.anchor_kind == "cue" and cue is None:
        return out
    if cue is not None:
        pos = cue.end()
        eds = parse_authors(text, pos, hi)
        if eds is not None and eds.role == "editor" and not eds.repeat_previous:
            out.append(eds.as_field())
            pos = eds.end
            while pos < hi and (text[pos].isspace() or text[pos] in ",.:;"):
                pos += 1
    # the container ends at the first locator, date, sentence end or editor block
    stops = [hi]
    stops.extend(f.span[0] for f in locators if f.span is not None and f.span[0] >= pos)
    if year is not None and year.span is not None and year.span[0] >= pos:
        stops.append(year.span[0])
    first_stop = min(stops)
    for b in _boundaries(text, pos, hi, "sentence"):
        if _abbreviated_venue_dot(text, pos, b) or _ABBREV_CHAIN_RE.fullmatch(text, b.rest, first_stop):
            # "Angew. Inform., vol. 31": the full stop is inside an abbreviated journal name
            # that runs up to the locators
            continue
        stops.append(b.title_end)
        break
    end = min(stops)
    # drop a trailing ", A. Smith and B. Jones, Eds." / "(Eds.)" editor block
    for m in re.finditer(r",\s+", text[pos:end]):
        at = pos + m.end()
        eds = parse_authors(text, at, end + 8)
        if eds is not None and eds.role == "editor" and not eds.repeat_previous:
            out.append(eds.as_field())
            end = pos + m.start()
            break
    # a page or volume prefix left at the end ("..., vol." / "..., volume" / "..., pp.") is
    # not part of it
    m2 = re.search(
        r"(?:,\s*|\s+)(?:[Vv]ol\.?|[Vv]olume|[Nn]o\.?|[Nn]umber|pp?\.|pages?|[Ii]ssue)?\s*[(\[]?\s*$",
        text[pos:end],
    )
    if m2 is not None:
        end = pos + m2.start() if m2.start() > 0 else end
    m3 = re.search(r",\s*(?:[Vv]ol\.|[Vv]olume)\s*[A-Za-z]*\d[\w-]*\s*$", text[pos:end])
    if m3 is not None and m3.start() > 0:
        # "Shofar: ..., vol. s8-I, no. 18": a volume the locator grammar does not read
        # ("s8-I") is still not part of the journal name
        end = pos + m3.start()
    s, e = _strip_span(text, pos, end, " \t\n\r.,;:(")
    if e > s and text[s] in "“\"‘'«" and text[e - 1] in "”\"’'»":
        s, e = s + 1, e - 1
    if e <= s or re.fullmatch(r"(?:pp?|[Vv]ol|[Nn]o|pages?|[Ii]ssue)\.?", text[s:e]) is not None:
        return out  # nothing but a locator word: '“Book reviews,” pp. 15-16' has no container
    serial = any(f.name in ("volume", "number") for f in locators)
    if cue is None and not serial and _PLACE_PUBLISHER_RE.fullmatch(text, s, e) is not None:
        # "Reading, MA: Addison-Wesley" and "Berlin, Heidelberg: Springer, 2007, pp. 330-353"
        # are imprints, read by _publisher; with a volume or an issue number the colon is
        # part of a journal name ("Shofar: An Interdisciplinary Journal of Jewish Studies")
        return out
    if cue is None and not serial and (_degree_or_report(text, s, e) or _imprint_only(text, s, e)):
        # "Ph.D. dissertation, Lausanne, EPFL", "RFC Editor, Tech. Rep.", "Cambridge University
        # Press, Cambridge", "Springer, 2011": a school, an institution or a publisher, which a
        # style prints where a journal would stand; none of them is a journal
        return out
    in_journal = has_volume and (cue is None or _PROC_RE.search(text, s, e) is None)
    name = "journal" if cue is None or in_journal else "booktitle"
    conf = Confidence.HIGH if end != hi or e - s > 0 else Confidence.MEDIUM
    reasons: tuple[str, ...] = ()
    if end == hi:
        conf, reasons = Confidence.MEDIUM, ("field_from_fallback_rule",)
    elif cue is None and not locators:
        # "Title. TPAMI, 2015." / "Title. University College London, 2017.": without a volume,
        # an issue or pages, the name after the title may be a journal, a publisher or a school
        conf, reasons = Confidence.MEDIUM, ("container_role_uncertain",)
    if cue is not None:
        cut = _imprint_tail(text, s, e)
        if cut is not None:
            # "in: Advances in AI, Springer, Berlin, Heidelberg. pp. 63-72": the publisher and
            # place follow the book title after a comma; the cut rests on a word list of
            # publisher names, so the value is not certain
            e = cut
            conf = Confidence.MEDIUM if conf.rank > Confidence.MEDIUM.rank else conf
            reasons = (*reasons, "field_boundary_ambiguous")
    out.append(
        _field(name, text, (s, e), g.rule("container_in" if cue else "container_locator"), conf, reasons)
    )
    return out


#: The rest of an ``article:page–article:page`` range after its first article number.
_ARTICLE_PAGES_RE: Final = re.compile(r":\d+\s*[–—-]{1,2}\s*(?P<a>\d+):\d+(?![\d:])")


#: Publisher names and corporate words that end a book title printed as
#: ``Book title, Publisher, Place`` (Elsevier Harvard and similar).
_PUBLISHER_WORD_RE: Final = re.compile(
    r"(?:Springer(?:\s+[A-Z][a-z]+)*|ACM|IEEE(?:\s+Computer\s+Society)?(?:\s+Press)?|PMLR|AAAI(?:\s+Press)?|"
    r"USENIX(?:\s+Association)?|Elsevier|Wiley|Curran\s+Associates(?:,?\s+Inc\.?)?|MIT\s+Press|"
    r"Morgan\s+Kaufmann(?:\s+Publishers)?(?:\s+Inc\.?)?|"
    r"[A-Z][\w&.' -]*?\s+(?:Press|Publishers|Publishing|Verlag)"
    r"(?:,?\s+(?:Inc|Ltd|LLC|GmbH)\.?)?|Association\s+for\s+Computational\s+Linguistics|"
    r"OpenReview(?:\.net)?|IOS\s+Press|SIAM|Kluwer|Birkh[aä]user|De\s+Gruyter|CRC\s+Press|Taylor\s+(?:&|and)\s+Francis)"
)


def _imprint_tail(text: str, s: int, e: int) -> int | None:
    """End of the book title when ``text[s:e]`` ends with ``, Publisher[, Place...]``.

    The first comma-separated segment (after the first one) that is exactly a publisher
    name starts the imprint; every segment after it must be a short place name (capitalised
    words or a two-letter code, no digits). Returns ``None`` when there is no such tail.
    """
    parts = [m.start() for m in re.finditer(r",\s+", text[s:e])]
    for k, at in enumerate(parts):
        seg_start = s + at
        nxt = re.match(r",\s+", text[seg_start:e])
        assert nxt is not None
        body_start = seg_start + nxt.end()
        body_end = s + parts[k + 1] if k + 1 < len(parts) else e
        if _PUBLISHER_WORD_RE.fullmatch(text, body_start, body_end) is None:
            continue
        tail = text[body_end:e]
        places = [p.strip() for p in tail.split(",") if p.strip()]
        if all(re.fullmatch(r"(?:[A-Z][\w'’.-]*)(?:\s+[A-Z][\w'’.-]*){0,2}|[A-Z]{2,3}", p) for p in places):
            return seg_start
    return None


#: A publisher's name as printed in an imprint, in any letter case (``Oxford university press``,
#: ``WORLD SCIENTIFIC``, ``John Wiley & Sons``, ``O’Reilly Media, Inc.``).
# A sentence after a full stop inside a title read up to the anchor that names a series
# or an edition rather than continuing the title.
_SERIES_HINT_RE: Final = re.compile(
    r"\b(?:[Ss]eries|Monographs?|Lecture\s+Notes|Notes\s+in|Studies\s+in|Texts\s+in|Surveys\s+in"
    r"|Advances\s+in|Handbooks?\s+(?:of|in)|Vol\.|Volume|No\.)(?=\W|$)"
    r"|,\s*(?:[IVXL]+|\d+)\s*$"
    r"|\b\d+(?:st|nd|rd|th)\s+(?:edn\.?|ed\.|edition)"
)

_PUBLISHER_NAME_RE: Final = re.compile(
    r"(?i:[\w&.'’ -]*?\b(?:press|publishers?|publishing(?:\s+(?:company|group|house|limited|ltd\.?))?"
    r"|verlag|sons|associates(?:,?\s+inc\.?)?|media)"
    r"|(?:[\w&.'’-]+\s+){0,3}(?:publishing|publishers)\s+(?:company|group|house|limited|ltd\.?)"
    r"|springer(?:[\s-]+(?:[a-z]+|&))*|elsevier(?:\s+science)?|wiley(?:[\s-]+[a-z]+)?|siam|world\s+scientific"
    r"|addison[\s-]+wesley(?:\s+longman)?|routledge|pearson(?:\s+education)?|prentice[\s-]+hall"
    r"|mcgraw[\s-]+hill|kluwer(?:\s+academic)?|birkh[aä]user|de\s+gruyter|crc|taylor\s+(?:&|and)\s+francis"
    r"|north[\s-]+holland|academic\s+press|morgan\s+kaufmann|curran\s+associates)"
)
#: One segment after the publisher in an imprint: a place (capitalised words or a two- or
#: three-letter code, no digits), a company suffix or an edition (``2nd edn.``).
_PLACE_RE: Final = re.compile(
    r"(?:[A-Z][\w'’.-]*)(?:\s+[A-Z][\w'’.-]*){0,2}|[A-Z]{2,3}|Inc\.?|Ltd\.?"
    r"|\d+(?:st|nd|rd|th)\s+(?:edn\.?|ed\.|edition)"
)


def _imprint_only(text: str, s: int, e: int) -> bool:
    """Is ``text[s:e]`` an imprint only: ``Publisher[, Place...]`` (``Springer, Berlin``)?"""
    parts = [p.strip() for p in text[s:e].split(",")]
    if not parts or _PUBLISHER_NAME_RE.fullmatch(parts[0]) is None:
        return False
    return all(_PLACE_RE.fullmatch(p) is not None for p in parts[1:] if p)


def _degree_or_report(text: str, s: int, e: int) -> bool:
    """Does ``text[s:e]`` name a thesis or a report (``Ph.D. dissertation, EPFL``)?"""
    seg = text[s:e]
    if _THESIS_PHD_RE.search(seg) and re.search(r"[Tt]hesis|[Dd]issertation|Habilitation", seg):
        return True
    if _THESIS_MASTER_RE.search(seg) and re.search(r"[Tt]hesis", seg):
        return True
    return _TECHREP_RE.search(seg) is not None


#: A field label that a reference manager prints before a colon (``Event-place: ...``).
_FIELD_LABEL_RE: Final = re.compile(r"(?i)(?:event[- ]?)?(?:place|location|venue|date)")


def _publisher(
    text: str, lo: int, hi: int, protected: Sequence[tuple[int, int]], g: StyleGrammar
) -> list[ParsedField]:
    for m in _PUBLISHER_RE.finditer(text, lo, hi):
        if _overlaps(m.span(), protected):
            continue
        a0, a1 = m.span("addr")
        cut = text.rfind(". ", a0, a1)
        if cut >= 0:
            a0 = cut + 2
        addr = _strip_span(text, a0, a1)
        pub = _strip_span(text, *m.span("pub"))
        if addr[1] <= addr[0] or pub[1] <= pub[0]:
            continue
        if any(ch.isdigit() for ch in text[pub[0] : pub[1]]):
            continue
        if _FIELD_LABEL_RE.fullmatch(text, *addr) is not None:
            # "Event-place: San Francisco, CA, USA" is a labelled note, not Place: Publisher
            continue
        return [
            _field("address", text, addr, g.rule("place_publisher")),
            _field("publisher", text, pub, g.rule("place_publisher")),
        ]
    return []


def _entry_type(text: str, title: _TitleResult, fields: Sequence[ParsedField]) -> str | None:
    names = {f.name for f in fields}
    rest = text[title.rest :] if title.field is not None else text
    if _THESIS_PHD_RE.search(rest) and re.search(r"[Tt]hesis|[Dd]issertation|Habilitation", rest):
        return "phdthesis"
    if _THESIS_MASTER_RE.search(rest) and re.search(r"[Tt]hesis", rest):
        return "mastersthesis"
    if _TECHREP_RE.search(rest):
        return "techreport"
    if "booktitle" in names:
        bt = next(f for f in fields if f.name == "booktitle")
        if bt.value and _PROC_RE.search(bt.value):
            return "inproceedings"
        return "incollection"
    if "journal" in names and ({"volume", "pages", "number"} & names):
        return "article"
    if "eprint" in names or re.search(r"arXiv|[Pp]reprint", rest):
        return "misc"
    if "publisher" in names:
        return "book"
    return None


def _after_authors_date(
    text: str, pos: int, g: StyleGrammar
) -> tuple[ParsedField | None, str | None, int, str | None]:
    """Date right after the author block: (year field, suffix, new position, separator)."""
    forms: list[tuple[re.Pattern[str], str]] = [
        (_YEAR_PAREN_RE, "year_after_authors_paren"),
        (_YEAR_BARE_RE, "year_after_authors"),
    ]
    if pos > 0 and text[pos - 1] == ".":
        forms.append((_YEAR_AFTER_INITIAL_RE, "year_after_authors"))
    for rx, rule in forms:
        m = rx.match(text, pos)
        if m is None:
            continue
        reasons = ["year_suffix_letter"] if m.group("s") else []
        fld = _field("year", text, m.span("y"), g.rule(rule), Confidence.HIGH, reasons)
        end = m.end()
        sep = None
        j = end
        while j < len(text) and text[j].isspace():
            j += 1
        if j < len(text) and text[j] in ".,:":
            sep = text[j]
            end = j + 1
        return fld, m.group("s"), end, sep
    m = _YEAR_ND_RE.match(text, pos)
    if m is not None and m.group("nd"):
        fld = ParsedField(
            name="year",
            value=None,
            span=m.span("nd"),
            rule_id=g.rule("year_not_numeric"),
            uncertainty=make_uncertainty(Confidence.UNKNOWN, ("year_not_numeric",)),
        )
        end = m.end()
        j = end
        while j < len(text) and text[j].isspace():
            j += 1
        sep = None
        if j < len(text) and text[j] in ".,:":
            sep = text[j]
            end = j + 1
        return fld, None, end, sep
    return None, None, pos, None


_CORE: Final = ("author", "editor", "title", "year")
#: A title that begins like an author list ("Deng, Li, Yu, Dong, ...") or a date ("Dec. 2016.").
_LEAKED_TITLE_RE: Final = re.compile(
    r"^(?:[A-Z][\w'’\-]+,\s+[A-Z][\w'’\-]*\.?(?:\s+[A-Z]\.?)*,\s"
    r"|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+\d{4}\b"
    r"|(?:1[5-9]|20)\d\d[a-z]?[.,]\s)"
)


#: Longest prefix of a reference that is parsed (code points). A longer entry almost always
#: has body text attached by a failed split; it is parsed up to here and flagged
#: ``entry_too_long``.
MAX_PARSE_TEXT: Final = 6000


#: A title that is the last field and carries the year: ``Title of a preprint, 2018.``
_TITLE_YEAR_TAIL_RE: Final = re.compile(rf",\s+(?P<y>{_YEAR})(?P<s>[a-z])?\.?\s*$")


def _title_year_tail(
    text: str, title: _TitleResult, limit: int, g: StyleGrammar
) -> tuple[_TitleResult, tuple[ParsedField, str | None] | None]:
    """Split ``, <year>.`` off a title that runs to the end of the reference (a misc entry
    with nothing between title and year, as plainnat prints it)."""
    fld = title.field
    if fld is None or fld.span is None or text[fld.span[1] : limit].strip(" .") != "":
        return title, None
    m = _TITLE_YEAR_TAIL_RE.search(text, fld.span[0], limit)
    if m is None or m.start() <= fld.span[0]:
        return title, None
    year = _field("year", text, m.span("y"), g.rule("year_late"))
    trimmed = _field(
        "title",
        text,
        (fld.span[0], m.start()),
        fld.rule_id,
        fld.uncertainty.confidence,
        fld.uncertainty.reasons,
        fld.uncertainty.alternatives,
    )
    return replace(title, field=trimmed, rest=m.start()), (year, m.group("s"))


def _guard_fields(
    text: str, fields: list[ParsedField], authors: AuthorList | None, title: _TitleResult, mode: TitleMode
) -> list[ParsedField]:
    """Lower the confidence of fields whose reading the printed text does not settle.

    A wrong value at HIGH confidence is worse than an honest LOW one: later stages only
    use HIGH fields as evidence for a verdict or a correction. Each check names the
    reason it adds.
    """
    tf = title.field
    lowered: dict[str, tuple[Confidence, str]] = {}

    def lower(names: Iterable[str], conf: Confidence, reason: str) -> None:
        for n in names:
            old = lowered.get(n)
            if old is None or old[0].rank > conf.rank:
                lowered[n] = (conf, reason)

    containers = ("journal", "booktitle")
    if _unfinished_author_list(text, authors, tf):
        lower(("author", "editor", "title"), Confidence.LOW, "field_boundary_ambiguous")
    if (
        mode == "sentence"
        and authors is not None
        and authors.persons
        and authors.role == "author"
        and authors.terminator == "weak"
        and not authors.truncated
        and _NAME_AFTER_COMMA_RE.match(text, authors.end) is not None
    ):
        # in a style whose author block ends with a full stop, a date or a quoted title, a
        # list that stops at a plain comma before something name-like stopped before its
        # end ("Shen J, ..., Chan L, Kohler JR. The Candida ...", "Den Dikken, Marcel,
        # “Phase extension ...”"); an IEEE book title after a comma is not name-like
        lower(("author", "title"), Confidence.LOW, "field_boundary_ambiguous")
    if (
        authors is not None
        and _GIVEN_OR_TITLE_RE.match(text, authors.span[0]) is not None
        and len(authors.persons) == 1
    ):
        # "Nornes, Cinema Babel: Translating Global Cinema", "O’Keefe, Persuasion: Theory &
        # Research": a family name alone, then words that may be given names or the start of
        # the title
        lower(("author", "title"), Confidence.LOW, "field_boundary_ambiguous")
    if (
        authors is not None
        and authors.persons
        and authors.role == "author"
        and _COLON_AFTER_RE.match(text, authors.end) is not None
        and any(_written_out_given(p.person.given) for p in authors.persons)
    ):
        # "AlSayyad, Consuming Tradition, Manufacturing Heritage: Global Norms ...": written-out
        # "names" that stop at a colon may be the main title before its subtitle
        lower(("author", "title"), Confidence.LOW, "field_boundary_ambiguous")
    if (
        tf is None
        and authors is not None
        and authors.role == "author"
        and len(authors.persons) >= 2
        and any(_written_out_given(p.person.given) for p in authors.persons)
    ):
        # "Streitberg Wilhelm, Gotisches Elementarbuch, 1920.": no title was found after a
        # list of written-out names, so the list may hold the title as one more "name"
        lower(("author", "editor"), Confidence.LOW, "field_boundary_ambiguous")
    if authors is not None and any(
        p.person.given is not None and _CAPS_WORD_RE.fullmatch(p.person.given) for p in authors.persons
    ):
        # "Takao KUKI": four or more capitals read as initials are more likely a family name
        # set in capitals; which word is the family name is not settled
        lower(("author",), Confidence.LOW, "field_boundary_ambiguous")
    if tf is not None and tf.value and _PUBLISHER_WORD_RE.fullmatch(tf.value.strip(" .,;:")) is not None:
        # "C. M. Bishop, Pattern Recognition and Machine Learning. Springer, 2006.": a title
        # that is only a publisher's name means the real title went elsewhere (read as names)
        lower(("author", "editor", "title"), Confidence.LOW, "field_boundary_ambiguous")
    if tf is not None and tf.value and _LEAKED_NAMES_RE.match(tf.value):
        # "Ramos, G.d.O., Bazzan, A.L.C., 2014. Individual versus ...": names read as title
        lower(("author", "editor", "title"), Confidence.LOW, "field_boundary_ambiguous")
    if (
        tf is not None
        and tf.value
        and (
            _TITLE_HOLDS_FIELDS_RE.search(tf.value) is not None
            or _TITLE_DATE_START_RE.match(tf.value) is not None
        )
    ):
        # "... LC/MS/MS. Journal of ..., 41(5):1642-1647", "T. KUKI, “FOREWORD,” ...",
        # "1857c The Ottoman Railway, 27 November": the title holds a locator, a name list, a
        # date; where it really starts and ends is not known
        lower(("title", *containers), Confidence.LOW, "field_boundary_ambiguous")
    if (
        tf is not None
        and tf.value
        and not any(f.name == "year" for f in fields)
        and _TITLE_YEAR_SEGMENT_RE.search(tf.value) is not None
    ):
        # "Rational equivalence for 0-cycles on surfaces., J.Math Kyoto Univ. 9, 1968,
        # 195-204.": no year was found outside the title, and the title holds a year set off
        # by commas; the journal, the year and the pages were read into the title
        lower(("title", *containers), Confidence.LOW, "field_boundary_ambiguous")
    if (
        tf is not None
        and tf.value
        and title.anchor_kind != "quoted"
        and _ABBREVIATED_TAIL_RE.search(tf.value) is not None
    ):
        # "On stochastic languages. J. Inf. Process" + "Cybern.": the title ends in a short
        # run of capitalised words after a full stop, which may as well be the start of an
        # abbreviated journal name ("J. Inf. Process. Cybern.")
        lower(("title",), Confidence.LOW, "field_boundary_ambiguous")
    if tf is not None and tf.span is not None and _BRACKET_AFTER_TITLE_RE.match(text, tf.span[1]):
        # 'Corrigendum to "..." [NeuroImage 38 (2007) 43-56]': the bracket names the
        # corrected work and may belong to the title; title and container are both unsure
        lower(("title", *containers), Confidence.LOW, "field_boundary_ambiguous")
    for f in fields:
        if f.name in containers and f.value and _ODD_CONTAINER_RE.search(f.value):
            # a container holding quotation marks, a bracket, an editor marker or starting in
            # lower case holds part of the title or of an editor list: a boundary was misread
            lower((f.name, "title"), Confidence.LOW, "field_boundary_ambiguous")
    has_volume = any(f.name == "volume" for f in fields)
    for f in fields:
        if f.name not in containers or not f.value or f.span is None:
            continue
        if (
            (" " not in f.value and _CONTAINER_GOES_ON_RE.match(text, f.span[1]) is not None)
            or _CONTAINER_CONTINUES_RE.match(text, f.span[1]) is not None
            or f.value.count("(") != f.value.count(")")
            or (f.name == "booktitle" and _SERIES_PAREN_RE.search(f.value) is not None)
            or (f.name == "journal" and not has_volume and _TRAILING_VOLUME_RE.search(f.value) is not None)
        ):
            # the container was cut where its name goes on ("Fundam." + "Informaticae",
            # "IGARSS" + "- 2023 IEEE ...", "... Systems" + "23: 24th Annual ...") or holds a
            # volume number or half a bracket: its end is not known
            lower((f.name,), Confidence.LOW, "field_boundary_ambiguous")
    if (tf is not None and tf.uncertainty.confidence.rank <= Confidence.LOW.rank) or "title" in lowered:
        # the container starts where the title ends; that place is not known (unless an
        # "In"/"In:" cue right before the container marks its start)
        lower(
            [
                f.name
                for f in fields
                if f.name in containers
                and (f.span is None or _IN_BEFORE_RE.search(text, 0, f.span[0]) is None)
            ],
            Confidence.LOW,
            "field_boundary_ambiguous",
        )
    if tf is not None and tf.span is not None and _GAP_BEFORE_STOP_RE.match(text, tf.span[1]) is not None:
        # "filling in the . arXiv preprint": a space before the full stop that ends the
        # title stands for something the text layer does not hold (a drawn blank, a
        # symbol); the title read is not the whole title
        lower(("title",), Confidence.MEDIUM, "title_boundary_guessed")
    if tf is not None and tf.value and "$$" in tf.value:
        # TeX math in a title ("$$\\sqrt{s}=8$$") is not readable text: the value is unsure,
        # its end is not (so the container keeps its confidence)
        lower(("title",), Confidence.MEDIUM, "field_boundary_ambiguous")
    if not lowered:
        return fields
    if "title" in lowered:
        # a LOW title lists its other readings (alternatives); these checks know that the
        # reading is unsure, not what the other reading is, so the title stays MEDIUM
        lowered["title"] = (Confidence.MEDIUM, lowered["title"][1])
    return [_capped(f, *lowered[f.name]) if f.name in lowered else f for f in fields]


def _capped(f: ParsedField, confidence: Confidence, reason: str) -> ParsedField:
    """``f`` with its confidence lowered to at most ``confidence`` and ``reason`` added."""
    unc = f.uncertainty
    if unc.confidence.rank <= confidence.rank and reason in unc.reasons:
        return f
    conf = confidence if unc.confidence.rank > confidence.rank else unc.confidence
    return replace(f, uncertainty=make_uncertainty(conf, (*unc.reasons, reason), unc.alternatives))


#: Text right after an author list that is itself the start of another name: the list was
#: not read to its end (``..., and Quoc VV Le.``, ``..., L. Van Gool, ...``, ``, Kayne Richard,``).
_MORE_NAMES_RE: Final = re.compile(
    r"\s*,?\s*(?:(?:and|&)\s+[A-Z\u00c0-\u024f]"
    r"|(?:[A-Z]\.\s?(?:-?[A-Z]\.\s?)*)[A-Z\u00c0-\u024f][\w'’\-]+(?:\s+[A-Za-z\u00c0-\u024f][\w'’\-]+){0,3}\s*(?:,|\band\b|&)"
    r"|[A-Z][\w'’\-]+(?:\s+[A-Z][\w'’\-]+){1,2}\s*,\s*(?:and\s+|&\s*)[A-Z])"
)
#: A title that starts like the rest of a name list: "and H. C. Silva de Assis. Effects ...",
#: "E. M. El Adel, M. Ouladsine, ...".
_NAMEY_TITLE_RE: Final = re.compile(
    r"^(?:and\s|&\s|[A-Z]\.\s?(?:-?[A-Z]\.\s?)*[A-Z][\w'’\-]+(?:\s+[\w'’\-]+){0,3}\s*(?:,|\band\b))"
)


#: A title that holds the rest of a name list: "Moshkov, Marcin Piliszczuk, and Beata Zielosko.
#: On partial covers ..." or "Krause, Matthew I. Banks, Kirill V. Nourski, ...".
_NAMES_IN_TITLE_RE: Final = re.compile(
    r"^(?:[^.]*,\s+(?:and|&)\s+[A-Z][\w'’\-]+(?:\s+[A-Z]\.)*\s+[A-Z][\w'’\-]+\.\s"
    r"|[A-Z][\w'’\-]+,\s+[A-Z][\w'’\-]+\s+(?:[A-Z]\.\s+)+[A-Z][\w'’\-]+,)"
)
#: Abbreviated words up to the locators: ``Inform., `` / ``Meas. Mag., `` (see :func:`_container`).
_ABBREV_CHAIN_RE: Final = re.compile(
    r"(?:[A-Z][\w’'-]{0,9}\.\s+)*[A-Z][\w’'-]{0,9}\.[\s,;:]*(?:(?:[Vv]ol|[Nn]o|pp|pages?)\.?\s*)?"
)
#: A title that starts with an inverted name with initials (``Ramos, G.d.O., ...``) or a date.
_LEAKED_NAMES_RE: Final = re.compile(
    r"^(?:[A-Z][\w'’\-]+,\s+(?:[A-Z]\.\s?)+(?:[a-z]{1,3}\.?\s?[A-Z]\.?)?,\s"
    r"|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+\d{4}\b"
    r"|(?:1[5-9]|20)\d\d[a-z]?[.,]\s)"
)
#: After a comma: an initial, a Vancouver name (``Kohler JR``) or a lone word and a comma.
#: A date (``, Dec. 2016.``) is not a name.
_NAME_AFTER_COMMA_RE: Final = re.compile(
    r"\s*,\s*(?!(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+\d)(?:[A-Z]\."
    r"|[A-Z][\w'’\-]+\s+[A-Z]{1,3}\b\.?(?:\s|,|$)"  # Kohler JR
    r"|[A-Z][\w'’\-]+\s*,\s|[A-Z][\w'’\-]+\.\s"  # Marcel, / Marcel.
    r"|[A-Z](?:\s[A-Z])*\s[A-Z][\w'’\-]+(?:\s[A-Z][\w'’\-]+)?\s*(?:,|and\b)"  # R M Pasco Fearon, J Bowlby
    r"|[A-Z][\w'’\-]+\s+\("  # Dong (Kevin) Jin
    r"|(?:[A-Z][\w'’\-]+\s+){1,5}[A-Z][\w'’\-]+\s*,\s*(?:and\s+)?[A-Z][\w'’\-]+\s+[A-Z]\.)"
)
#: A word of four or more capitals with no period: not a run of initials.
_CAPS_WORD_RE: Final = re.compile(r"[A-Z]{4,}")
#: One inverted name with written-out given names that ends at a colon (no initial anywhere).
_GIVEN_OR_TITLE_RE: Final = re.compile(r"[A-Z][\w'’\-]+,\s+[A-Z][a-z]+(?:\s+[A-Z][a-z]+)*\s*:\s")


def _written_out_given(given: str | None) -> bool:
    """True when a given-name part holds a written-out word (``Streitberg``), not only initials."""
    return given is not None and any(
        sum(1 for c in w if c.isalpha()) >= 2 and not w.endswith(".") for w in given.split()
    )


#: A colon right after an author list.
_COLON_AFTER_RE: Final = re.compile(r"\s*:")
#: White space and then the full stop that ends a field: ``filling in the . arXiv``.
_GAP_BEFORE_STOP_RE: Final = re.compile(r"[ \t\u00a0]+\.(?:\s|$)")
#: A bracketed reference right after the title: ``... problem” [Commun Nonlinear Sci 82 (2020)]``.
_BRACKET_AFTER_TITLE_RE: Final = re.compile(r"[\s,.;:”\"’']*\[[^\]]*\d[^\]]*\]")
#: Signs that a container holds title or editor text: quotation marks, brackets, a start with a
#: lower-case function word, an editor marker. (Lower-case journal names such as ``arXiv`` or
#: ``eLife`` are fine.)
_ODD_CONTAINER_RE: Final = re.compile(
    r"[“”\"\[\]«»]|^(?:and|or|of|in|on|for|with|by|to|the|from|via)\s|\((?:[Ee]ds?|[Hh]rsg)\.?\)|\b[Ee]ds\.,"
)
#: Other fields inside a title: a ``volume(issue):pages`` locator, ``vol. N,``, a quoted
#: title after a comma (the title holds the author list), "in preparation", or a trailing
#: ``Journal 161. 1-33`` locator.
_TITLE_HOLDS_FIELDS_RE: Final = re.compile(
    r"\d+\(\d+\):\s*\d|\b[Vv]ol\.\s*\S+,\s*(?:no\.|pp\.)|,\s*[“\"]|\.\s+in\s+preparation\.?$"
    r"|\s\d+\.\s+\d+\s*[–—-]\s*\d+\.?$"
)
#: A year set off as a segment of its own inside a title (``..., 1968, 195-204``).
_TITLE_YEAR_SEGMENT_RE: Final = re.compile(r"(?:^|[,.;:]\s+)(?:1[5-9]|20)\d\d[a-z]?(?=\s*[,.;]|\s*$)")
#: A title that starts with a year after at most three words: an author-date entry without
#: punctuation (``1857c The Ottoman Railway``, ``Maas, R 2021 Email to ...``).
_TITLE_DATE_START_RE: Final = re.compile(
    r"(?:[^\s\d]+\s+){0,3}(?:1[5-9]|20)\d\d[a-z]?\.?\s+(?:\[(?:1[5-9]|20)\d\d\]\.?\s+)?[A-Z]"
)
#: An "In" cue that ends right where a container starts.
_IN_BEFORE_RE: Final = re.compile(r"(?:^|[\s.,;])[Ii]n:?\s*$")
#: After a one-word container: a full stop and a capitalised word, or a spaced dash.
_CONTAINER_GOES_ON_RE: Final = re.compile(r"\.\s+[A-Z][\w’'-]*[\s,.]|\s+[-–]\s+\S")
#: After a container: text that is still part of a proceedings name: "23: 24th Annual ...",
#: ", AISTATS 2020, ...", ", 2003. FUZZ ’03".
_CONTAINER_CONTINUES_RE: Final = re.compile(
    r"(?:\s+\d+:\s+(?:\d+(?:st|nd|rd|th)\s+)?[A-Z][a-z]"
    r"|,\s+[A-Z]{3,}\s+(?:19|20)\d\d\b"
    r"|(?:,\s+(?:19|20)\d\d)?\.\s+[A-Z]{3,}\s+[’'‘]\d\d"
    r"|\s+(?:19|20)\d\d\s+[-–]\s"
    r"|\s*\[(?![Oo]nline\])|\s+\([Vv]ol\.?\s"
    r"|(?<=\?)\s+[A-Z]"
    r"|(?<=\s\d)\s*,\s*pp?\.|(?<=\s\d\d)\s*,\s*pp?\.)"
)
#: A container ending in a parenthesis of three or more words: a series note such as
#: ``(MIT Working Papers in Linguistics 54)`` that may or may not belong to a book title.
#: (A journal's place note, ``Journal of immunology (Baltimore, Md. : 1950)``, is its name.)
_SERIES_PAREN_RE: Final = re.compile(r"\([^()\s]+\s+[^()\s]+\s+[^()]+\)$")
#: A container ending in a volume (``Journal of X 3``, ``Compass 6/3``) or that is a locator.
_TRAILING_VOLUME_RE: Final = re.compile(r"(?:[^\W\d_]\s\d{1,3}(?:/\d+)?|^\d+\(\d+\))$")
#: The end of an unquoted title: a full stop, then one to three capitalised words, the last
#: one short (``... languages. J. Inf. Process``, ``... sepsis. BJPsych``).
_ABBREVIATED_TAIL_RE: Final = re.compile(r"[.?!]\s+(?:[A-Z][\w’'-]{0,9}\.?\s+){0,2}[A-Z][\w’'-]{0,9}$")


def _unfinished_author_list(text: str, authors: AuthorList | None, title: ParsedField | None) -> bool:
    """True when the text after the author list, or the start of the title, is more names."""
    if authors is None or authors.repeat_previous or not authors.persons:
        return False
    if authors.role == "author" and _MORE_NAMES_RE.match(text, authors.end) is not None:
        return True
    if title is None or title.value is None:
        return False
    return _NAMEY_TITLE_RE.match(title.value) is not None or _NAMES_IN_TITLE_RE.match(title.value) is not None


def parse_with(text: str, grammar: StyleGrammar, *, extra_reasons: Sequence[str] = ()) -> ParsedReference:
    """Parse one reference with ``grammar`` (see the module docstring). Never raises."""
    if len(text) > MAX_PARSE_TEXT:
        parsed = parse_with(text[:MAX_PARSE_TEXT], grammar, extra_reasons=(*extra_reasons, "entry_too_long"))
        return replace(parsed, raw_text=text)
    g = grammar
    fields: list[ParsedField] = []
    label, pos = _label(text, 0, g)
    if label is not None:
        fields.append(label)
    idents = _identifiers(text, g)
    fields.extend(idents)
    protected = [f.span for f in idents if f.span is not None]
    # include the "doi:"/"https://doi.org/" prefixes and URLs in the protected spans
    for m in _DOI_RE.finditer(text):
        protected.append(m.span())
    for m in _URL_RE.finditer(text):
        protected.append(m.span())
    limit = min([len(text), *[s for s, _ in protected if s >= pos]])
    authors: AuthorList | None = parse_authors(text, pos, limit, prefer=g.authors)
    if authors is not None and authors.span[0] > pos + 2:
        authors = None
    if authors is not None:
        fields.append(authors.as_field())
        pos = authors.end
    year, suffix, pos2, sep = _after_authors_date(text, pos, g)
    mode = g.title_mode
    if year is not None:
        fields.append(year)
        pos = pos2
        if sep == ",":
            mode = "comma"
    title = _title(text, pos, limit, g, mode, has_authors=authors is not None)
    if year is None:
        title, trailing = _title_year_tail(text, title, limit, g)
        if trailing is not None:
            year, suffix = trailing
            fields.append(year)
    if title.field is not None:
        fields.append(title.field)
    rest = title.rest
    if year is None:
        late, suffix = _late_year(text, rest, len(text), protected, g)
        if late is not None:
            year = late
            fields.append(late)
    year_spans = [year.span] if year is not None and year.span is not None else []
    locs = _locators(text, rest, len(text), protected, year_spans, g)
    fields.extend(locs)
    fields.extend(_container(text, rest, limit, title, locs, year, g, mode))
    container_end = max([rest, *[f.span[1] for f in fields if f.name in ("journal", "booktitle") and f.span]])
    taken = [f.span for f in fields if f.span is not None]
    if not any(f.name == "journal" for f in fields):
        fields.extend(_publisher(text, container_end, limit, taken, g))
    fields = _guard_fields(text, fields, authors, title, mode)
    fields.sort(key=lambda f: (f.span[0] if f.span else -1, f.name))
    entry_type = _entry_type(text, title, fields)
    # entry-level summary
    core = [f for f in fields if f.name in _CORE]
    reasons: set[str] = set(extra_reasons)
    for f in fields:
        reasons.update(f.uncertainty.reasons)
    ranks = [f.uncertainty.confidence for f in core]
    confidence = min(ranks, key=lambda c: c.rank) if ranks else Confidence.LOW
    if title.field is None:
        confidence = Confidence.LOW if confidence.rank > Confidence.LOW.rank else confidence
        reasons.add("missing_expected_delimiter")
    elif title.field.value and _LEAKED_TITLE_RE.match(title.field.value):
        # the title starts with "Name, Name," (authors leaked) or a date: the author block
        # or the date slot was not read correctly
        confidence = Confidence.LOW if confidence.rank > Confidence.LOW.rank else confidence
        reasons.add("title_boundary_guessed")
    if g.family == "author-year" and year is None:
        confidence = Confidence.LOW if confidence.rank > Confidence.LOW.rank else confidence
        reasons.add("missing_expected_delimiter")
    if extra_reasons and confidence.rank > Confidence.MEDIUM.rank:
        confidence = Confidence.MEDIUM
    if confidence.rank < Confidence.HIGH.rank and not reasons:  # pragma: no cover - defensive
        reasons.add("field_from_fallback_rule")
    return ParsedReference(
        raw_text=text,
        style=g.style,
        family=g.family,
        fields=tuple(fields),
        authors=authors,
        uncertainty=make_uncertainty(confidence, sorted(reasons)),
        year_suffix=suffix,
        entry_type=entry_type,
    )


def parse_numeric(text: str, style: str = GENERIC_NUMERIC.style) -> ParsedReference:
    """Parse one numbered reference with the grammar of ``style`` (a key of
    :data:`NUMERIC_GRAMMARS`, or ``generic-numeric``)."""
    grammar = NUMERIC_GRAMMARS.get(style, GENERIC_NUMERIC)
    return parse_with(text, grammar)
