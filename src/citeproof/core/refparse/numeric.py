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
    RULE_MONONYM,
    AuthorGrammar,
    AuthorList,
    ParsedField,
    ParsedReference,
    make_uncertainty,
    mononym_author,
    parse_authors,
)
from citeproof.model.enums import Confidence
from citeproof.model.fields import Alternative

__all__ = [
    "GENERIC_NUMERIC",
    "MAX_PARSE_TEXT",
    "NUMERIC_GRAMMARS",
    "PlainText",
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


@dataclass(frozen=True, slots=True)
class PlainText:
    """Reading options for a reference typed or pasted as plain text (a reference list read by
    :mod:`citeproof.formats.reflist`), never set for a PDF or a ``.bbl``.

    With these options the title grammar also reads the shapes a pasted reference has once
    italics and layout are lost:

    * a **closing part** that cannot belong to a title ends it: an imprint (``Hogarth,
      London``, ``London: Hogarth``, ``Guilford``, ``Oxford University Press``), a school
      (``Bielefeld University``, ``University of Girona, Spain``), a repository (``arXiv``) or
      a journal with its volume only (``First Monday 2``, ``The Lancet Global Health 7``)
      printed as the last part of the reference. The title is then the part before it; when
      more than one sentence stands before it, the title stays ambiguous (LOW);
    * a repository name after a full stop starts a field (``... Networks. arXiv; 2013.``);
    * a page note after the title (``Title (pp. 1–150). Publisher.``) ends the title;
    * the dots of an abbreviated journal name before its volume (``J. Inf. Process. Cybern.,
      8``) and of ``Messrs.``, ``Mme.`` and ``Mlle.`` are not sentence ends;
    * a closing journal may print an article number after its volume (``The Astrophysical
      Journal 818, 28``); with commas as field ends (Harvard) a closing imprint or school may
      span several parts (``New York, NY: Guilford``, ``University of Girona, Spain``);
    * a part that opens with the date right after the one part after the authors ends the title
      there (``Oksvik. Harbour Lights. 2007.``, ``Förster, S. Title. 1997, pp. 1–150. School.``),
      when no date was read after the authors; when the author list did not end at a strong
      delimiter or that part reads like more names (``Chan, Li -Hua Zhou, and Dan Lee. 2018.``)
      the title is a guess (``title_boundary_guessed``: never accused, never corrected);
    * a meeting's name that opens with its year or number (``2021 10th Mediterranean
      Conference``, ``26th USENIX Security Symposium``) is a container, not a locator;
    * ``. Part I`` continues a title; a bracket of three or more words at the end of the
      reference that describes nothing (``[Santiago Quechua: An Argentine linguistic
      fortress]``) is a translated title and part of the title;
    * a description in brackets after a quoted title (``“Title” [Preprint]. arXiv``) leaves the
      title settled;
    * a year that is part of a meeting's name or date or of a place note (``USENIX Security
      2017``, ``August 16-18, 2017``, ``(Baltimore, Md. : 1950)``) is not the work's date when
      another year stands on its own;
    * names: one name word as the author (:func:`~citeproof.core.refparse.authors.mononym_author`),
      initials without periods opening a direct name (``J Bowlby``), a capitalised particle
      before the family name (``Barry D. Van Veen``), a particle after Vancouver initials
      (``Silva MC da``), four Vancouver initials among shorter ones (``Kihlstrom JFJF``); a
      single name of written-out words in a style that prints names inverted, read before a
      date that ends the title, stays LOW (``Gallistel Randy Charles.``);
    * ``final_stop_optional``: the list prints no full stop at the end of its references
      (Springer), so a title that runs to the end of the reference is not cut short.
    """

    final_stop_optional: bool = False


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

#: The angle-bracket part of a SICI-style DOI and its ending (``055<0377:TROTTA>2.0.CO;2``,
#: ``55:1<1::AID-JCLP1>3.0.CO;2-X``): AMS and pre-2005 Wiley DOIs hold ``<`` and ``>``. The
#: check character after the last ``-`` is a digit, a capital letter or ``#``.
SICI_PART: Final = r"(?:<[^\s\"<>]{1,60}>[0-9]\.[0-9]\.[A-Z]{2};[0-9](?:-[0-9A-Z#])?)"
#: The slash after a DOI prefix, written plainly or percent-encoded (``10.1000%2Fxyz`` in a link).
DOI_SLASH: Final = r"(?:/|%2[Ff])"
_DOI_RE: Final = re.compile(
    rf"(?:https?://(?:dx\.)?doi\.org/|\bdoi:\s*|\bDOI:?\s*)?(?P<doi>10\.\d{{4,9}}{DOI_SLASH}[^\s\"<>]+{SICI_PART}?)",
    re.IGNORECASE,
)
_URL_RE: Final = re.compile(rf"(?:https?|ftp)://[^\s\"<>]+{SICI_PART}?")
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

#: ``in`` and a capital or a digit after a closing quotation mark: the container follows.
_IN_CAPITAL_RE: Final = re.compile(r"in\s+[A-Z\d“\"‘']")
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
#: ``Journal, 12(3), pp. 145-167`` (Harvard), ``Journal, 518, pp. 14-30``, ``Journal, 50(Suppl. 3),
#: pp. 1-9``, ``Journal 78 (6), S. 648-654``: a volume with an optional issue right after the
#: venue, then a page cue. The volume and issue are not part of the venue.
_VOLUME_BEFORE_PAGE_CUE_RE: Final = re.compile(
    r"(?:(?<=,)|(?<=[^\W\d_])(?=\s))\s*(?P<v>\d{1,5}[A-Za-z]?)"
    r"\s*(?:\(\s*(?P<n>[^()]{1,14}?)\s*\))?\s*,\s*(?:pp?\.|S\.|pages?)\s*"
    rf"(?P<p>{_RANGE})"
)
#: ``Journal 34, 211 (1948).`` (physics, Nature, APS, AIP): a volume, one number and the year
#: with no pages after it. The number is the first page or an article number, never the issue
#: (``numeric.physics_first_page@1``); which one is not certain, so it is read below HIGH.
_PHYSICS_LOCATOR_RE: Final = re.compile(
    rf"(?<![\d.–—-])(?<![\d.][,–—-]\s)(?P<v>\d+)\s*,\s*(?P<p>[A-Za-z]?\d+)"
    rf"\s*\(\s*{_YEAR}[a-z]?\s*\)(?!\s*[:,]?\s*(?:pp?\.\s*)?[A-Za-z]?\d)"
)
_LOCATOR_PATTERNS: Final[tuple[tuple[re.Pattern[str], bool], ...]] = (
    (_VOLUME_RE, True),
    # "21, no. 2" (Chicago): the volume printed before the issue cue is read with it
    # (``numeric.volume_before_issue_cue@1``); a year is never read as the volume
    (
        re.compile(
            r"(?:(?<![\d.])(?!(?:1[5-9]|20)\d\d\b)(?P<v>\d{1,4}),\s*)?"
            r"\b(?:[Nn]o|[Nn]um|[Ii]ssue)\.?\s*(?P<n>\d+(?:[–/-]\d+)?)"
        ),
        True,
    ),
    (_GROUPED_PAGES_RE, True),
    (_VOLUME_BEFORE_PAGE_CUE_RE, True),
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
    (_PHYSICS_LOCATOR_RE, True),
    (
        re.compile(
            # ACM "Container 5, 2 (2019), 1–10", and "Container 166, (2017), 120–131" when the
            # issue is missing (``numeric.acm_no_issue@1``)
            rf"(?<![\d.–—-])(?<![\d.][,–—-]\s)(?P<v>\d+)(?:\s*,\s*(?P<n>\d+))?"
            rf"\s*,?\s*(?:\(\s*(?P<n2>\d+)\s*\)\s*)?\(\s*{_YEAR}[a-z]?\s*\)"
            rf"(?:\s*[:,]?\s*(?:pp?\.\s*)?(?P<p>{_RANGE}))?"
        ),
        True,
    ),
    (re.compile(rf"(?<![\d.])(?P<v>\d+)\.(?P<n>\d+),\s*pp?\.\s*(?P<p>{_RANGE})"), True),
    # "Systems 23: 24th Annual Conference" is a volume and an ordinal, not "23:24"
    # (``numeric.colon_ordinal@1``)
    (re.compile(rf"(?<![\d.:])(?P<v>\d+)\s*:\s*(?P<p>{_RANGE})(?!\w)"), True),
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
#: A title read to the end of a reference that ends in comma-separated capitalised words
#: ("... channels Earth Surface Notes, Springer, Cham"): a series, publisher or place may have
#: run into it, so the end of the title stays a guess even in a list without final stops.
_IMPRINT_TAIL_RE: Final = re.compile(r",\s*[A-Z][\w.'’&-]*(?:\s+[A-Z][\w.'’&-]*){0,3}\s*[.,;]?\s*$")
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
    """The DOI without the punctuation printed after it: trailing stops, quotes and closing
    brackets, and a closing parenthesis it does not open, in any order (``(https://doi.org/
    10.1000/x.).`` gives ``10.1000/x``)."""
    out = raw
    while True:
        before = out
        while out and out[-1] in ".,;:]}>'\"”’":
            out = out[:-1]
        while out.endswith(")") and out.count("(") < out.count(")"):
            out = out[:-1]
        if out == before:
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
        # a percent-encoded slash (``10.1000%2Fxyz`` in a link) is the DOI's own slash
        value = re.sub(r"^(10\.\d{4,9})%2[Ff]", r"\1/", value)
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


def _is_sentence_dot(text: str, i: int, lo: int, *, numeric: bool = False) -> bool:
    """Is the ``.`` at ``i`` the end of a sentence (not an initial or an abbreviation)?

    ``numeric``: a pasted reference read with a numbered grammar (:class:`PlainText`); then a
    capital right after a digit (``AIX 5L.``) or a part number after ``Part``/``Volume``/...
    (``Flows. Part I. SIAM Journal``) is not an initial (``numeric.plain_letter_stop@1``)."""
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
        # an initial, unless a part number or a capital glued to a digit
        return numeric and len(word) == len(last) and _letter_not_initial(text, i - len(word), lo)
    return last.lower() not in _ABBREVIATIONS


#: Words before a single capital that make it a part or volume number, not an initial.
_PART_WORD_BEFORE_RE: Final = re.compile(
    r"(?:^|\s)(?:Part|Volume|Vol\.|Book|Chapter|Section|Phase|Stage|Appendix|Annex|Series)\s+$"
)


def _letter_not_initial(text: str, start: int, lo: int) -> bool:
    """Is the single capital at ``start`` glued to a digit before it (``5L``) or a part number
    (``Part I``)?"""
    if start > lo and text[start - 1].isdigit():
        return True
    return _PART_WORD_BEFORE_RE.search(text, max(lo, start - 12), start) is not None


#: Abbreviations a pasted title holds (``Messrs. Hartley, Pemberton, and Voss``).
_PLAIN_ABBREVIATIONS: Final = frozenset({"messrs", "mme", "mlle", "mmes"})
#: An abbreviated journal name up to its volume: ``Cybern., 8(10)``, ``Inform. 31``.
_ABBREVIATED_VENUE_REST_RE: Final = re.compile(
    r"\s+(?:[A-Z][\w’'-]{0,9}\.\s+){0,4}[A-Z][\w’'-]{0,9}\.,?\s+\d"
)
_SHORT_CAPITALISED_RE: Final = re.compile(r"[A-Z][\w’'-]{0,9}")


def _plain_non_sentence_dot(text: str, i: int, lo: int) -> bool:
    """In plain text (:class:`PlainText`): is the ``.`` at ``i`` inside an abbreviated journal
    name (``J. Inf. Process. Cybern., 8(10)``, ``DTP-Anwendungen. Angew. Inform., 31(7)``: the
    full stop after ``Process`` and after ``Angew``) or after an abbreviation of a title
    (``Messrs.``)? A full stop inside a journal name is one after a short capitalised word that
    follows another full stop and is followed by more abbreviated words and the volume."""
    word = _prev_word(text, i, lo).strip(".-")
    if word.lower() in _PLAIN_ABBREVIATIONS:
        return True
    if _SHORT_CAPITALISED_RE.fullmatch(word) is None:
        return False
    before = text[lo : i - len(word)].rstrip()
    return (
        before.endswith(".")
        and len(before) >= 2
        and before[-2].isalpha()
        and _ABBREVIATED_VENUE_REST_RE.match(text, i + 1) is not None
    )


#: The name of a meeting that opens with its year and/or its ordinal number (``2021 10th
#: Mediterranean Conference``, ``26th USENIX Security Symposium``, ``2006 International
#: Conference of the IEEE ...``).
_MEETING_NAME_RE: Final = re.compile(
    rf"(?:{_YEAR}\s+(?:\d{{1,3}}(?:st|nd|rd|th)\s+)?|\d{{1,3}}(?:st|nd|rd|th)\s+)"
    r"(?:(?:[A-Z][\w’'&-]*|of|on|for|and|the|in)\s+){0,8}?"
    r"(?:Conference|Workshop|Symposium|Congress|Meeting|Colloquium)\b"
)
#: A description of the work in brackets at the start of a container (``[Preprint]``).
_DESCRIPTOR_LEAD_RE: Final = re.compile(r"\[[A-Za-z][A-Za-z ’'-]{1,40}\][.,]?\s*")
#: A part of a pasted reference that opens with its date (``2007.``, ``(2007)``, ``1997, pp.
#: 1–150``), not with a volume (``2019;5(2)``) or a meeting's name (``2021 10th Conference``).
_DATE_LED_SEGMENT_RE: Final = re.compile(rf"\s*\(?{_YEAR}[a-z]?\)?(?:[.,](?:\s|$)|\.?\s*$)")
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

#: Author-year, plain text: a full stop followed by a comma (``Title., in Proceedings``).
_STOP_COMMA_RE: Final = re.compile(r"\.(?=,\s+\S)")
#: Author-year, plain text: ``. n.p.`` / ``. s.l.`` / ``. s.n.`` ("no place", "no publisher")
#: after a sentence: the imprint starts there (group 0 spans the full stop and the spaces).
_NO_PLACE_RE: Final = re.compile(r"\.\s+(?=(?:n\.\s?p\.|s\.\s?l\.|s\.\s?n\.)[\s,:;]|\[s\.\s?l\.)")
#: Author-year, plain text: a note in brackets right after the title that describes the work,
#: not its title: an edition (``(2nd ed.)``, ``(Rev. ed.)``), a volume (``(Vol. 14, ...)``), an
#: editor note (``(J. Cassidy & P. R. Shaver, eds.; ...)``), a publication or report number
#: (``(Publication No. 3304185)``, ``(Publication)``, ``(Report No. 5)``) or a page note.
_AY_NOTE = (
    r"\((?:\d{1,3}(?:st|nd|rd|th)\.?\s+(?:ed|edn|rev)\b|[Rr]ev(?:ised)?\.?\s+ed\b"
    r"|[Vv]ols?\.\s*[\dIVXLC]|[Pp]ublication\b|[Rr]eport\s+[Nn]o\b|[Aa]r[Xx]iv:\s*\d"
    r"|[^()]{0,120}?\b[A-Z]\.\s*[A-Z][^()]{0,120}?\b[Ee]ds?\.\s*[;)]"
    r"|pp?\.\s*[IVXLCivxlc\d]"
    r"|[^()]{1,40},\s*pp?\.\s*[IVXLCivxlc\d][^()]{0,30}\))"
)
_AY_NOTE_BEFORE_RE: Final = re.compile(rf"\s+(?={_AY_NOTE})")
_AY_NOTE_SEGMENT_RE: Final = re.compile(_AY_NOTE)


#: A part number printed as the last sentence of a title (``... Braided Lattices. I. Journal``,
#: ``... Lattices. Part I. Journal``, ``... Theory. Part 2. Journal``): a Roman numeral, or
#: ``Part``/``Pt.`` and a Roman or Arabic number, then a full stop (group ``num``: the numeral).
_PART_NUMERAL_AFTER_RE: Final = re.compile(
    r"\s+(?:(?P<word>Part|Pt\.)\s+(?P<pnum>[IVXL]{1,6}|\d{1,3})|(?P<num>[IVX]{1,5}))\.(?=\s+\S)"
)
#: A valid Roman numeral (one to thirty-nine; I, V and X alone included).
_ROMAN_RE: Final = re.compile(r"X{0,3}(?:IX|IV|V?I{0,3})")
#: What follows a part numeral when the numeral is an initial of a name list or of an editor
#: (``I. Newton, editor``, ``I. J. Smith``, ``V. Smith and ...``): another initial, or a word with
#: a comma or ``and``/``&`` after it.
_NAME_AFTER_INITIAL_RE: Final = re.compile(
    r"[A-Z]\.|[A-Z][\w’'-]*(?:,\s+(?![\d(]|[Vv]ol\b|[Nn]o\b|pp?\.)|\s+(?:and|&)\s|\s+[A-Z]\.)"
)


def _part_numeral_end(text: str, i: int, hi: int) -> int | None:
    """The full stop after a part number that ends the title, when the sentence that ends with
    the ``.`` at ``i`` is followed by one (:data:`_PART_NUMERAL_AFTER_RE`); ``None`` otherwise.
    The number belongs to the title (``title.part_numeral@1``): ``... Braided Lattices. I. The
    Zeltic Journal 770``. A single I, V or X followed by what reads as a name (``I.
    Newton, editor``) is an initial, not a part number."""
    m = _PART_NUMERAL_AFTER_RE.match(text, i + 1, hi)
    if m is None:
        return None
    num = m.group("num")
    if num is not None and not (_ROMAN_RE.fullmatch(num) and num):
        return None
    rest = m.end() + len(text[m.end() : hi]) - len(text[m.end() : hi].lstrip())
    if rest >= hi:
        return None
    if num is not None and _NAME_AFTER_INITIAL_RE.match(text, rest) is not None:
        return None
    nxt = _FIRST_DIGIT_RE.search(text, rest, hi)
    if _COMMA_CAPITAL_RE.search(text, rest, nxt.start() if nxt is not None else hi) is not None:
        # "Drizzle. II. Zoning and Splitting, J. Zelt., 175": a subtitle may
        # follow the number before a comma; where the title ends is not settled here
        return None
    return m.end() - 1


_FIRST_DIGIT_RE: Final = re.compile(r"\d")
_COMMA_CAPITAL_RE: Final = re.compile(r",\s+[A-Z]")


#: The part of a work after its main title, with its own subtitle (``. Part I: Discrete time
#: analysis``): the title goes on. Not ``. Part II, Lecture Notes in ...`` or ``. Part 2 of
#: Collected Works`` (a series or a collection follows: the title ended at the full stop).
_PART_AFTER_RE: Final = re.compile(r"\s+Part\s+(?:[IVXLC]{1,6}|\d{1,3})\s*:\s")
#: A bracket at the end of a pasted reference (only its date may follow): ``Title [Translated
#: title].``, ``Title [Translated title]. 1956.`` (group ``inner``: the bracket's content).
_LAST_BRACKET_RE: Final = re.compile(
    rf"\[(?P<inner>[^\[\]\d]{{1,300}})\]\.?(?:\s+\(?{_YEAR}[a-z]?\)?\.?)?\s*"
)
#: Words of a bracketed description of the work (``[Doctoral dissertation, ...]``,
#: ``[Preprint]``, ``[Computer software]``, ``[In Spanish]``), not of a translated title.
_DESCRIPTION_WORDS: Final = frozenset(
    {
        "abstract",
        "app",
        "audio",
        "blog",
        "brochure",
        "cd-rom",
        "code",
        "comment",
        "computer",
        "conference",
        "corrigendum",
        "data",
        "database",
        "dataset",
        "dissertation",
        "dvd",
        "edition",
        "editorial",
        "electronic",
        "erratum",
        "film",
        "image",
        "infographic",
        "interview",
        "lecture",
        "letter",
        "manuscript",
        "map",
        "material",
        "microform",
        "mobile",
        "motion",
        "note",
        "online",
        "original",
        "paper",
        "photograph",
        "podcast",
        "post",
        "poster",
        "preprint",
        "presentation",
        "press",
        "program",
        "published",
        "release",
        "reply",
        "report",
        "reprinted",
        "retracted",
        "retraction",
        "review",
        "session",
        "sheet",
        "slides",
        "software",
        "special",
        "supplemental",
        "supplementary",
        "technical",
        "television",
        "thesis",
        "transl",
        "translated",
        "translation",
        "tweet",
        "unpublished",
        "version",
        "video",
        "web",
        "webinar",
        "website",
        "working",
        # an institution in brackets (APA 7 prints a thesis's school so)
        "academy",
        "archive",
        "archives",
        "center",
        "centre",
        "college",
        "department",
        "faculty",
        "hochschule",
        "institut",
        "institute",
        "library",
        "polytechnic",
        "school",
        "universidad",
        "universidade",
        "università",
        "universität",
        "universite",
        "université",
        "university",
        "universiteit",
        "uniwersytet",
        # descriptions in other languages and of talks
        "address",
        "diplomarbeit",
        "dissertação",
        "doctoral",
        "doctorado",
        "doktorarbeit",
        "habilitationsschrift",
        "inédita",
        "inedita",
        "inédito",
        "inedito",
        "keynote",
        "maestría",
        "maestria",
        "masterarbeit",
        "mémoire",
        "memoire",
        "mensaje",
        "mestrado",
        "plenary",
        "talk",
        "tesi",
        "tese",
        "tesis",
        "thèse",
        "these",
    }
)
_BRACKET_WORD_RE: Final = re.compile(r"[^\W\d_][\w’'-]*")


def _translated_title_last(text: str, start: int, hi: int) -> bool:
    """Is the bracket at ``start`` the last part of a pasted reference (only the date may follow
    it) and a translated title: three or more words, no digit and no word of a description
    (:data:`_DESCRIPTION_WORDS`)? APA and others print ``Title [Translated title].``; the
    bracket then belongs to the title."""
    m = _LAST_BRACKET_RE.fullmatch(text, start, hi)
    if m is None:
        return False
    inner = m.group("inner").strip()
    words = _BRACKET_WORD_RE.findall(inner)
    # a title starts with a capital and has a subtitle or four words or more; a comma marks a
    # description with its place or institution ("[Keynote address, Lima]")
    return (
        inner[:1].isupper()
        and "," not in inner
        and (":" in inner or len(words) >= 4)
        and not any(w.casefold() in _DESCRIPTION_WORDS for w in words)
    )


def _translation_bracket(segment: str) -> bool:
    """``segment`` is ``[...]`` holding a translated title: it starts with a capital, holds two
    or more words, no digit, no comma and no word of a description (:data:`_DESCRIPTION_WORDS`:
    ``[Doctoral dissertation]``, ``[Keynote address]``)."""
    if not (segment.startswith("[") and segment.endswith("]")):
        return False
    inner = segment[1:-1].strip()
    words = _BRACKET_WORD_RE.findall(inner)
    return (
        inner[:1].isupper()
        and len(words) >= 2
        and "," not in inner
        and not any(ch.isdigit() for ch in inner)
        and not any(w.casefold() in _DESCRIPTION_WORDS for w in words)
    )


def _bracket_title_doubt(segment: str) -> bool:
    """``segment`` is ``[...]`` that may be a translated title but is not read as one by
    :func:`_translation_bracket` (a digit, a comma, a colon or a word of a description inside:
    "[25 years of ...]", "[A note on ...]"): two or more words. Where the title ends is then a
    guess (``numeric.translated_title@2``)."""
    if not (segment.startswith("[") and segment.endswith("]")):
        return False
    inner = segment[1:-1].strip()
    words = _BRACKET_WORD_RE.findall(inner)
    return len(words) >= 2


def _bracket_start(text: str, span: tuple[int, int]) -> int:
    """Where the last bracket of the title at ``span`` opens (``span[1]`` when the title does
    not end with a bracket)."""
    s, e = span
    if not text[s:e].endswith("]"):
        return e
    i = text.rfind("[", s, e)
    return e if i < 0 else i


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


def _starts_field(text: str, i: int, *, comma: bool, plain: bool = False, numeric: bool = False) -> bool:
    """Can a new field plausibly start at ``i`` (after a boundary)? In plain text
    (:class:`PlainText`) a repository name in lower case (``arXiv``) starts one too, and in a
    pasted numbered reference (``numeric``) so does a place or publisher left out (``n.p.``,
    ``s.l.``, ``s.n.``: ``numeric.plain_no_place@1``)."""
    if i >= len(text):
        return False
    if plain and _REPOSITORY_START_RE.match(text, i) is not None:
        return True
    if numeric and _NO_PLACE_START_RE.match(text, i) is not None:
        return True
    ch = text[i]
    if ch.isdigit() or ch in "“\"‘'«„([":
        return True
    if ch.isalpha() and not ch.islower():
        return True
    if comma:
        return _CUE_RE.match(text, i) is not None or text.startswith(("pp.", "p. ", "vol.", "no."), i)
    return _CUE_RE.match(text, i) is not None


#: ``n.p.`` / ``s.l.`` / ``s.n.``: no place or no publisher printed.
_NO_PLACE_START_RE: Final = re.compile(r"(?:n\.\s?p\.|s\.\s?l\.|s\.\s?n\.)")
#: Ordinal words of a meeting's number (``The Tenth International Conference``).
_ORDINAL_WORDS: Final = (
    r"First|Second|Third|Fourth|Fifth|Sixth|Seventh|Eighth|Ninth|Tenth|Eleventh|Twelfth|Thirteenth"
    r"|Fourteenth|Fifteenth|Sixteenth|Seventeenth|Eighteenth|Nineteenth|Twentieth|Thirtieth|Fortieth"
    r"|(?:Twenty|Thirty|Forty|Fifty|Sixty)[- ]?(?:[Ff]irst|[Ss]econd|[Tt]hird|[Ff]ourth|[Ff]ifth"
    r"|[Ss]ixth|[Ss]eventh|[Ee]ighth|[Nn]inth)"
)
#: `` in `` and then the name of proceedings or a meeting (``Title in Advances in Neural
#: Information Processing Systems 35``, ``Title in The Tenth International Conference on ...``,
#: ``Title in Proceedings of ...``): the container starts at ``in`` (PNAS and Science print no
#: delimiter there; ``numeric.plain_in_meeting@1``).
_IN_MEETING_RE: Final = re.compile(
    r"\s+(?=in\s+(?:the\s+)?(?:Proceedings\b|Proc\.\s"
    r"|Advances\s+in\s+(?:[A-Z][\w’'&-]*\s+){2,}"
    rf"|(?:The\s+)?(?:(?:{_YEAR}\s+)?\d{{1,3}}(?:st|nd|rd|th)|{_ORDINAL_WORDS}|{_YEAR})\s+"
    r"(?:[A-Z][\w’'&-]*\s+|(?:on|of|for|and|in)\s+){0,8}?(?:Conference|Workshop|Symposium|Congress|Meeting|Track)\b"
    rf"|[A-Z][A-Za-z]*[A-Z][A-Za-z]*\s+{_YEAR}\s+[-–—]\s+"
    r"|(?:IEEE|ACM|IFIP|USENIX|AAAI|International|Annual)\s+"
    r"(?:[A-Z][\w’'&-]*\s+|(?:on|of|for|and|in)\s+){0,8}?(?:Conference|Workshop|Symposium|Congress)\b))"
)
#: A semicolon before a capital: ACS and MDPI end a book title so (``Title; Publisher, 2010.``).
_SEMI_FIELD_RE: Final = re.compile(r"(?<=\S);(?=\s+[A-Z])")
#: An HTML character reference that ends at the semicolon (``&amp;``, ``&#39;``).
_ENTITY_BEFORE_RE: Final = re.compile(r"&#?[0-9A-Za-z]{1,8}$")


def _boundaries(
    text: str,
    lo: int,
    hi: int,
    mode: TitleMode,
    *,
    plain: bool = False,
    numeric: bool = False,
    author_year: bool = False,
) -> list[_Boundary]:
    """Candidate field boundaries in ``text[lo:hi]``. ``numeric``: a pasted reference read with
    a numbered grammar, where `` in Proceedings ...`` and ``; Capital`` start a field too and a
    part number or a capital after a digit ends a sentence (see :func:`_is_sentence_dot`).
    ``author_year``: a pasted reference read with an author-year grammar (its own boundary
    rules; the two flags never hold together)."""
    found: dict[int, _Boundary] = {}

    def skip_ws(i: int) -> int:
        while i < hi and text[i].isspace():
            i += 1
        return i

    for m in _SENT_RE.finditer(text, lo, hi):
        i = m.start()
        ch = text[i]
        if ch == "." and not _is_sentence_dot(text, i, lo, numeric=numeric):
            if plain and _numeral_after_word(text, i, lo):
                # "... Quorvan Engine I. National Board ...", "World War I. Journal":
                # a Roman numeral after a word may end the title (a candidate only)
                rest = skip_ws(i + 1)
                if _WORD_START_RE.match(text, rest) is not None:
                    found.setdefault(i, _Boundary(i, rest))
                continue
            if plain and author_year and _initial_after_lower_word(text, i, lo):
                # "... microbiome data in R. Briefings in Bioinformatics, 22(4)": a capital
                # letter after a word in lower case may end the title (a candidate only)
                rest = skip_ws(i + 1)
                if _WORD_START_RE.match(text, rest) is not None:
                    found.setdefault(i, _Boundary(i, rest))
            continue
        if ch == "." and plain and _plain_non_sentence_dot(text, i, lo):
            continue
        if ch == "." and plain and _PART_AFTER_RE.match(text, i + 1) is not None:
            continue  # "Stochastic gradient descent ... type. Part I: Discrete time analysis"
        if ch == "." and plain:
            part_end = _part_numeral_end(text, i, hi)
            if part_end is not None:
                # "... Braided Lattices. I. The Zeltic Journal": the part number ends the
                # title; the field starts after its full stop
                rest = skip_ws(part_end + 1)
                if _starts_field(
                    text, rest, comma=mode == "comma" or (plain and author_year), plain=plain, numeric=numeric
                ):
                    found[part_end] = _Boundary(part_end, rest)
                continue

        rest = skip_ws(i + 1)
        if ch == "?" and text.startswith(",", i + 1):
            rest = skip_ws(i + 2)
        if not _starts_field(
            text, rest, comma=mode == "comma" or (plain and author_year), plain=plain, numeric=numeric
        ):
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
    if numeric:
        for m in _SEMI_FIELD_RE.finditer(text, lo, hi):
            if _ENTITY_BEFORE_RE.search(text, max(lo, m.start() - 9), m.start()) is None:
                found.setdefault(m.start(), _Boundary(m.start(), skip_ws(m.end())))
        for m in _IN_MEETING_RE.finditer(text, lo, hi):
            found.setdefault(m.start(), _Boundary(m.start(), m.end()))
    for m in _DESCR_RE.finditer(text, lo, hi):
        if plain and _translated_title_last(text, m.end(), hi):
            continue  # "Reducto idiomático argentino [Santiago Quechua: ...]." (one title)
        found.setdefault(m.start(), _Boundary(m.start(), m.end()))
    if plain:
        for m in _PAGE_NOTE_BEFORE_RE.finditer(text, lo, hi):
            found.setdefault(m.start(), _Boundary(m.start(), m.end()))
    if plain and author_year:
        # "Title., in Proceedings ...", "Title., (IEEE)": a full stop that ends a sentence and
        # is followed by a comma (Frontiers prints the container so) ends the title
        for m in _STOP_COMMA_RE.finditer(text, lo, hi):
            i = m.start()
            if len(_prev_word(text, i, lo).strip(".-")) < 2 or not _is_sentence_dot(text, i, lo):
                continue  # "Jhin, S. yon ., Hyeong": a stray full stop after a name, not a title end
            rest = skip_ws(i + 2)
            if _starts_field(text, rest, comma=True, plain=True):
                found.setdefault(i, _Boundary(i, rest))
        # "Title. n.p., 2007.", "Title. n.p.: Publisher, 1995.": "no place" opens the imprint
        for m in _NO_PLACE_RE.finditer(text, lo, hi):
            found.setdefault(m.start(), _Boundary(m.start(), m.end()))
        # "Title (Publication) [PhD thesis]", "Title (2nd ed.). Publisher.": a note in brackets
        # that describes the work ends the title
        for m in _AY_NOTE_BEFORE_RE.finditer(text, lo, hi):
            found.setdefault(m.start(), _Boundary(m.start(), m.end()))
    if plain:
        # a field never ends inside a bracket: "Gelenkstudie (Panel: 2. Welle 1986)",
        # "Flussrecht im Alltag (2. Aufl.)"
        found = {k: b for k, b in found.items() if not _inside_bracket(text, lo, b.title_end)}
    out = sorted(found.values(), key=lambda b: (b.title_end, b.rest))
    # a later boundary must start after the previous one's rest
    clean: list[_Boundary] = []
    for b in out:
        if b.title_end <= lo or (clean and b.title_end < clean[-1].rest):
            continue
        clean.append(b)
    return clean


#: A note on the work printed as its own part: a thesis or a report in round brackets (``(PhD
#: thesis)``), an edition in brackets or alone (``(2nd ed.)``, ``3rd ed.``,
#: ``Rev. ed.``).
_EDITION_NOTE_RE: Final = re.compile(
    r"\(?\s*(?:\d{1,3}(?:st|nd|rd|th)\.?|[Rr]ev(?:ised)?\.?|[Nn]ew|[Ee]nlarged)\s+(?:ed|edn|edition)\.?\s*\)?\.?"
)


def _work_note_segment(text: str, s: int, e: int) -> bool:
    """Does ``text[s:e]`` open with a note on the work that never belongs to its title (an edition,
    :data:`_EDITION_NOTE_RE`), or is it a round bracket that names a thesis or a report?"""
    s, e = _strip_span(text, s, e)
    if e <= s:
        return False
    m = _EDITION_NOTE_RE.match(text, s, e)
    if m is not None and (
        m.end() == e or (text[m.end() - 1] in ".)" and text[m.end() : m.end() + 1].isspace())
    ):
        return True  # "3rd ed.", "(2nd ed.)", "3rd ed. New York, NY: Guilford"
    seg = text[s:e]
    # a square bracket at the end of a reference may also be a translated title (APA); only a
    # round one is read as a note here
    return seg[:1] == "(" and seg[-1:] == ")" and _degree_or_report(text, s, e)


def _numeral_after_word(text: str, i: int, lo: int) -> bool:
    """Is the ``.`` at ``i`` after a single ``I``, ``V`` or ``X`` that follows a word of three
    letters or more which is not a name's initial or a word in capitals (``Engine I.``,
    ``War I.``, ``Type V.``), or after any single capital that follows a dash or a symbol
    (``A - Z.``)? ``title.part_numeral@1``."""
    if i - 2 < lo or not text[i - 1].isupper():
        return False
    if text[i - 2].isdigit():
        # "... hexagonal Ni0.2Mo0.8N. Appl Catal": a capital glued to a digit is no initial
        return True
    if not text[i - 2].isspace():
        return False
    j = i - 2
    while j > lo and text[j - 1].isspace():
        j -= 1
    k = j
    while k > lo and (text[k - 1].isalpha() or text[k - 1] in "-’'"):
        k -= 1
    word = text[k:j]
    if j - 1 > lo and text[j - 1] in "-–—&/+" and text[j - 2].isspace():
        # "Zeltic - Norse, A - Z. Brenhaus.": a capital after a dash or a symbol is no initial
        return True
    if text[i - 1] not in "IVX":
        return False
    return len(word) >= 3 and word[:1].isalpha() and not word.isupper() and (k == lo or text[k - 1].isspace())


def _initial_after_lower_word(text: str, i: int, lo: int) -> bool:
    """Is the ``.`` at ``i`` after a single capital letter that follows a word in lower case
    (``data in R.``, ``vitamin D.``), not a name's initial (``John F.``)?"""
    if i - 2 < lo or not text[i - 1].isupper() or not text[i - 2].isspace():
        return False
    j = i - 2
    while j > lo and text[j - 1].isspace():
        j -= 1
    k = j
    while k > lo and text[k - 1].isalpha():
        k -= 1
    word = text[k:j]
    return len(word) >= 2 and word.islower()


def _inside_bracket(text: str, lo: int, i: int) -> bool:
    """Is offset ``i`` inside a round or square bracket opened in ``text[lo:i]``?"""
    seg = text[lo:i]
    return seg.count("(") > seg.count(")") or seg.count("[") > seg.count("]")


def body_boundaries(text: str, lo: int, hi: int, mode: TitleMode) -> list[tuple[int, int]]:
    """Field boundaries inside ``text[lo:hi]`` as ``(end of the text before, start of the
    text after)`` pairs, in order; ``mode`` as in :class:`StyleGrammar`. A sentence end
    that is also the end of the text is not a boundary."""
    return [(b.title_end, b.rest) for b in _boundaries(text, lo, hi, mode)]


@dataclass(frozen=True, slots=True)
class _Anchor:
    index: int  # segment index (1-based: segment k starts at boundary k-1)
    kind: Literal["cue", "start", "within", "closing", "date_only"]
    min_between: int
    max_between: int  # -1: unbounded


#: An article number that opens a locator segment: ``A60 (2013)``, ``e1234, 2019``.
_ARTICLE_NUMBER_START_RE: Final = re.compile(r"[A-Za-z]\d{1,7}(?=\s*(?:\(|,|;|\.|$))")
#: A segment that is only a year in brackets: ``(2025)``.
_YEAR_ONLY_SEGMENT_RE: Final = re.compile(rf"\(\s*{_YEAR}[a-z]?\s*\)\.?")
#: A segment that opens with the year and then a page note: ``2022. p. 1–5``.
_YEAR_PAGES_SEGMENT_RE: Final = re.compile(rf"{_YEAR}[a-z]?[.,;:]?\s+(?:pp?\.|S\.)\s*[A-Za-z]?\d")


def _segment_kind(
    text: str, s: int, e: int, *, numeric: bool = False
) -> tuple[Literal["cue", "start", "within"], int, int] | None:
    """How the segment ``text[s:e]`` anchors the title (see :class:`_Anchor`). ``numeric``: a
    pasted reference read with a numbered grammar, where an article number opens a locator
    segment (``A&A 554, A60 (2013)``) and a year alone in brackets (``Title, (2025).``) may
    follow the title directly or a container (``numeric.plain_locator_start@1``)."""
    seg = text[s:e]
    if numeric and _YEAR_ONLY_SEGMENT_RE.fullmatch(seg.strip()) is not None:
        return "start", 0, -1
    if numeric and _YEAR_PAGES_SEGMENT_RE.match(seg) is not None:
        # "Publisher; 2022. p. 1–5": the page note of a chapter or paper after a container and a
        # publisher, not a journal's locator
        return "start", 1, -1
    if _CUE_RE.match(seg) is not None:
        if _LINK_CUE_RE.match(seg) is not None:
            # "DOI:", "URL", "Available at": a link may follow the container and the
            # imprint as well as the title, so any number of segments may sit in between
            return "cue", 0, -1
        return "cue", 0, 0
    starts_locator = seg[:1].isdigit() or seg.startswith(("(", "pp.", "p. ", "vol.", "Vol.", "no."))
    if numeric and _ARTICLE_NUMBER_START_RE.match(seg) is not None:
        starts_locator = True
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


#: A word that opens with digits and goes on with letters (``3Z-QV-2207``, ``3D``): after a
#: closing quotation mark it continues the title, not a locator.
_DIGIT_WORD_RE: Final = re.compile(r"\d+[A-Za-z][\w-]*\s+[a-z]")


def _quoted_title(
    text: str, pos: int, g: StyleGrammar, *, numeric: bool = False, plain: bool = False
) -> _TitleResult | None:
    """A title between quotation marks at ``pos``. ``numeric``: a pasted reference read with a
    numbered grammar, where a closing mark followed by `` in `` and a capital ends the title
    (``“Title” in Advances in ...``: Science; ``numeric.plain_quoted_in@1``). ``plain``: a pasted
    reference, where a word that opens with digits after the closing mark (``“Off-Lattice”
    3Z-QV-2207 binding ...``) continues the title too (``title.quoted_lead@1``)."""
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
            if nxt == ":" or (
                nxt.isspace()
                and text[i - 1] not in ",.?!"
                and (after[:1].islower() or (plain and _DIGIT_WORD_RE.match(after) is not None))
                and not (numeric and _IN_CAPITAL_RE.match(after) is not None)
            ):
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
    text: str,
    pos: int,
    limit: int,
    g: StyleGrammar,
    mode: TitleMode,
    *,
    has_authors: bool,
    plain: PlainText | None = None,
    date_read: bool = False,
    authors_closed: bool = True,
) -> _TitleResult:
    pos = _strip_span(text, pos, limit)[0]
    if pos >= limit:
        return _TitleResult(None, pos, (), None)
    numeric = plain is not None and g.family == "numeric"
    if text[pos] in _OPEN_TO_CLOSE:
        quoted = _quoted_title(text, pos, g, numeric=numeric, plain=plain is not None)
        if quoted is not None:
            return quoted
    author_year = plain is not None and g.family == "author-year"
    bounds = _boundaries(
        text, pos, limit, mode, plain=plain is not None, numeric=numeric, author_year=author_year
    )
    closing_tail = False
    if author_year and plain is not None and not plain.final_stop_optional:
        # (a list without final stops may run a series into the imprint: "... Notes, Springer,
        # Cham")
        tail = _closing_tail(text, bounds[-1].rest if bounds else pos, limit)
        if tail is not None:
            # "Title, UCL Press.", "Title, New York: Springer.", "Title (MIT Press).": the last
            # part ends with an imprint after a comma or in brackets; it starts a field
            bounds = [*bounds, tail]
            closing_tail = True
    m = len(bounds)
    seg_start = [pos] + [b.rest for b in bounds]
    seg_end = [b.title_end for b in bounds] + [limit]
    anchor: _Anchor | None = None
    date_only_guessed = False
    imprint_guess = False
    venue_comma_guess = False
    for k in range(1, m + 1):
        if plain is not None and _PAGE_NOTE_SEGMENT_RE.match(text, seg_start[k], seg_end[k]) is not None:
            # "Title (pp. 1–150). Bielefeld University.": the page note follows the title
            anchor = _Anchor(k, "cue", 0, 0)
            break
        if (
            author_year
            and text[: seg_start[k]].rstrip()[-1:] not in (".", "?", "!")
            and _AY_NOTE_SEGMENT_RE.match(text, seg_start[k], seg_end[k]) is not None
        ):
            # "Title (2nd ed.). Publisher.", "Title (Report No. 12). Office.": a note on the
            # work follows the title directly
            anchor = _Anchor(k, "cue", 0, 0)
            break
        if (
            plain is not None
            and not date_read
            and k == 1
            and text[bounds[0].title_end] == "."
            and len(text[seg_start[0] : seg_end[0]].split()) >= 2
            and _DATE_LED_SEGMENT_RE.match(text, seg_start[k], seg_end[k])
        ):
            # "Oksvik. Harbour Lights: Translating Coastal Cinema. 2007.", "Brandl, S. Lenkbarkeit
            # ... Systeme. 1997, pp. 1–150. Bielefeld University.": after the authors, one part
            # and then a part that opens with the date: that one part is the title
            anchor = _Anchor(k, "date_only", 0, 0)
            # the rule settles the title only after an author list that ended at a strong
            # delimiter and when the one part read as the title holds no more names
            # ("Chan, Li -Hua Zhou, and Dan Lee. 2018.", "Moore, T., PeterWalters, B. Grant,
            # and Qlmnbrown. 2016."): otherwise that part may be the rest of the names, and
            # the boundary is a guess (never accused, never corrected)
            date_only_guessed = not authors_closed or _names_ahead(text, seg_start[0], seg_end[0])
            break
        kind = _segment_kind(text, seg_start[k], seg_end[k], numeric=numeric)
        if (
            kind is not None
            and kind[0] == "start"
            and plain is not None
            and _MEETING_NAME_RE.match(text, seg_start[k], seg_end[k]) is not None
        ):
            # "2021 10th Mediterranean Conference on ... (MECO), 1--21", "26th USENIX Security
            # Symposium, ...": a meeting's name that opens with its year or its number, not a
            # volume or a date: the container, right after the title
            kind = ("within", 0, 0)
        if (
            kind is not None
            and kind == ("cue", 0, -1)
            and plain is not None
            and k >= 2
            and text[bounds[k - 2].title_end] in ".?!"
            and (
                _closing_part(text, seg_start[k - 1], seg_end[k - 1])
                or _ONE_WORD_IMPRINT_RE.fullmatch(text, *_strip_span(text, seg_start[k - 1], seg_end[k - 1]))
                is not None
            )
        ):
            # "Title. Brenhaus Press. Available at: <link>", "Title. Zeltica: A Journal of
            # General Phonology, 3(1). <link>": the part before the link is an imprint or
            # a journal with its volume; the title ends before it (``title.closing_before_link@1``)
            anchor = _Anchor(k - 1, "closing", 0, -1)
            break
        if kind is not None:
            anchor = _Anchor(k, kind[0], kind[1], kind[2])
            break
    if closing_tail and anchor is None:
        anchor = _Anchor(m, "closing", 0, -1)
    if plain is not None and anchor is None and m == 0 and not plain.final_stop_optional:
        venue_tail = _venue_comma_tail(text, seg_start[m], limit)
        if venue_tail is not None:
            # "Title, Zeltica: a journal of general phonology.", "Title, Proceedings of the
            # ... Symposium.": a last part after a comma that names a journal or proceedings
            # and holds no locator is the container (``title.venue_after_comma@2``); only a
            # grammar that prints a comma before the container settles that boundary, in any
            # other the comma may as well be inside a title ("Rivers, Annals of a Wet Decade")
            bounds = [*bounds, venue_tail]
            venue_comma_guess = g.style not in _COMMA_BEFORE_CONTAINER_STYLES
            m = len(bounds)
            seg_start = [pos] + [b.rest for b in bounds]
            seg_end = [b.title_end for b in bounds] + [limit]
            anchor = _Anchor(m, "within", 0, 0)
    if (
        plain is not None
        and anchor is None
        and m >= 1
        and text[bounds[m - 1].title_end] == "."
        and _ONE_WORD_IMPRINT_RE.fullmatch(text, *_strip_span(text, seg_start[m], seg_end[m])) is not None
        and len(text[seg_start[0] : seg_end[0]].split()) >= 2
    ):
        # "Title. Brenhaus.": a last sentence of one capitalised word with no digit is the
        # publisher, not the end of the title (``title.one_word_imprint@1``); a comma and a
        # capital before it may set off a series or a place ("Title, Series Name. Teubner."),
        # and then where the title ends is a guess
        anchor = _Anchor(m, "closing", 0, -1)
        imprint_guess = _COMMA_CAPITAL_RE.search(text, seg_start[0], seg_end[m - 1]) is not None
    if plain is not None and anchor is None and m >= 1 and _closing_part(text, seg_start[m], seg_end[m]):
        # "Title. Hogarth, London.": the last part is an imprint, a school, a repository or a
        # journal with its volume; the title is a part before it, one reading when only one
        # part stands before it
        anchor = _Anchor(m, "closing", 0, -1)
    if plain is not None and anchor is None and mode == "comma":
        # "Title. New York, NY: Guilford.", "Title. University of Girona, Spain.": with commas
        # as field ends the closing part spans several parts; it starts after a full stop
        for j in range(1, m):
            if text[bounds[j - 1].title_end] == "." and _closing_part(text, seg_start[j], seg_end[m]):
                anchor = _Anchor(j, "closing", 0, -1)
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
    if plain is not None and len(choices) > 1:
        note = next((k for k in range(1, m + 1) if _work_note_segment(text, seg_start[k], seg_end[k])), None)
        if note is not None and note - 1 in choices:
            # "Title (PhD thesis). University of Girona.", "Title (2nd ed.). Publisher, City.",
            # "Title. 3rd ed. New York: Guilford.": a note on the work (a thesis, an edition) is
            # never part of the title, which ends right before it (``title.work_note@1``)
            choices = [note - 1]
    if numeric:
        semi = next((k for k in range(min(lo_t, m)) if text[bounds[k].title_end] == ";"), None)
        if semi is not None:
            # "Title; Series; Publisher, 1987" (ACS, MDPI): a semicolon ends the title in a
            # numbered list, but the anchor wants the title to run past it: both readings
            # stay (LOW); ``numeric.plain_semicolon_end@1``
            choices = list(range(semi, hi_t + 1))

    def title_span(t: int) -> tuple[int, int]:
        end = bounds[t].title_end if t < m else limit
        s, e = _strip_span(text, pos, end, " \t\n\r,;:")
        if plain is not None and text[s:e].endswith("]."):
            e -= 1  # "Title [Translated title]." (:func:`_translated_title_last`): not the stop
        return s, e

    spans = [title_span(t) for t in choices]
    spans = [sp for sp in spans if sp[1] > sp[0]]
    if not spans:
        return _TitleResult(None, pos, (), None)
    confidence = Confidence.HIGH
    alternatives: list[Alternative] = []
    t0 = choices[0]
    translated = False
    if plain is not None and len(spans) == 1:
        b = _bracket_start(text, spans[0])
        if (
            spans[0][0] < b < spans[0][1]
            and _translation_bracket(text[b : spans[0][1]])
            and not _translated_title_last(text, b, limit)
        ):
            # "Qualité du sommeil [Sleep quality among nurses]. Journal ...": APA prints the
            # translation of a title in brackets after it; it is not part of the title
            # (``numeric.translated_title@1``), and where the title ends is a guess
            spans = [_strip_span(text, spans[0][0], b)]
            translated = spans[0][1] > spans[0][0]
            if not translated:
                return _TitleResult(None, pos, (), None)
    if translated:
        reasons.append("title_boundary_guessed")
    elif imprint_guess or venue_comma_guess:
        confidence = Confidence.MEDIUM
        reasons.append("title_boundary_guessed")
    elif date_only_guessed and len(spans) == 1:
        reasons.append("title_boundary_guessed")
        if author_year:
            # an author-year reading: the part may be the rest of the names
            # ("Lutz, M.F.M., Yonggoo Heo & Xiao-Yu Guo. 2018."); not read as the title
            confidence = Confidence.MEDIUM
    elif (
        plain is not None
        and len(spans) == 1
        and _translated_title_last(text, _bracket_start(text, spans[0]), limit)
    ):
        # the title holds a bracket read as its translation: a guess, so the reference is
        # never accused or corrected on it (an identity-unreliable reason)
        reasons.append("title_boundary_guessed")
    elif (
        plain is not None
        and len(spans) == 1
        and spans[0][0] < _bracket_start(text, spans[0]) < spans[0][1]
        and _bracket_title_doubt(text[_bracket_start(text, spans[0]) : spans[0][1]])
    ):
        # a bracket at the end of the title that may be its translation: the title is held
        # below HIGH and never compared (``numeric.translated_title@2``)
        confidence = Confidence.MEDIUM
        reasons.append("title_boundary_guessed")
    elif len(spans) > 1:
        confidence = Confidence.LOW
        reasons.append("field_boundary_ambiguous")
        for sp in spans[1:]:
            reading = " ".join(text[sp[0] : sp[1]].split())
            alternatives.append(Alternative(reading=reading, field_assignments={"title": reading}))
    elif fallback:
        confidence = Confidence.MEDIUM
        reasons.append("missing_expected_delimiter")
    elif (
        t0 == m
        and anchor is None
        and not text[:limit].rstrip().endswith((".", "?", "!"))
        and not (
            plain is not None
            and plain.final_stop_optional
            and _IMPRINT_TAIL_RE.search(text, spans[0][0], spans[0][1]) is None
        )
    ):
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
    if (
        author_year
        and confidence == Confidence.HIGH
        and t0 == m
        and anchor is None
        and len(spans) == 1
        and _runs_on(text, spans[0][0], spans[0][1])
    ):
        # the title runs to the end of the reference and holds what a title rarely holds there:
        # an imprint after a comma, a locator, a year, a container cue or a closing bracket
        confidence = Confidence.MEDIUM
        reasons.append("title_boundary_guessed")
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


#: Text before a year that makes it part of a date with a day (``August 16-18, 2017``,
#: ``16-18 August 2017``), of a meeting's name (group ``word``: ``USENIX Security 2017``,
#: ``FUZZ 2003``) or of a place note in brackets (``(Baltimore, Md. : 1950)``).
_YEAR_IN_NAME_BEFORE_RE: Final = re.compile(
    rf"(?:{_MONTH_WORD_RE.pattern}\s*\d{{1,2}}(?:\s*[–-]\s*\d{{1,2}})?,?"
    rf"|\d{{1,2}}(?:\s*[–-]\s*\d{{1,2}})?\s+{_MONTH_WORD_RE.pattern}"
    r"|(?<![\w.])(?P<word>[A-Z][A-Za-z&]*)\s"
    r"|\([^()]{1,60}[A-Za-z][^()]{0,60}:)\s*$"
)
#: Words right before a year that make it the work's own date, not part of a name: a month or
#: a season (``April 2017``, ``Winter 2008``) or a publisher (``MIT Press 2017``).
_OWN_DATE_WORDS: Final = frozenset(
    {
        "autumn",
        "fall",
        "spring",
        "summer",
        "winter",
        "press",
        "publisher",
        "publishers",
        "publishing",
        "publications",
        "books",
        "verlag",
        "editions",
        "edition",
        "ed",
        "copyright",
        "published",
        "reprinted",
        "originally",
        "in",
        "and",
        "the",
        "of",
        "or",
        "from",
        "since",
        "until",
    }
)


def _year_in_name(text: str, start: int, end: int) -> Literal["date", "name", "place"] | None:
    """Is the year at ``text[start:end]`` part of a meeting's date (``"date"``) or name
    (``"name"``) or of a place note (``"place"``) (:data:`_YEAR_IN_NAME_BEFORE_RE`), not printed
    on its own (``None``)? A year in brackets alone (``(2017)``) is on its own; so is a year after
    a month, a season or a publisher (:data:`_OWN_DATE_WORDS`)."""
    if start > 0 and text[start - 1] == "(" and text[end : end + 1] == ")":
        return None
    before = text[max(0, start - 130) : start]
    m = _YEAR_IN_NAME_BEFORE_RE.search(before)
    if m is None or m.end() != len(before):
        return None
    if m.group(0)[:1] == "(":
        return "place" if text[end : end + 1] == ")" else None
    word = m.group("word")
    if word is not None:
        if word.casefold() in _OWN_DATE_WORDS or _MONTH_WORD_RE.fullmatch(word) is not None:
            return None
        return "name"
    return "date"


def _late_year(
    text: str,
    lo: int,
    hi: int,
    protected: Sequence[tuple[int, int]],
    g: StyleGrammar,
    *,
    plain: bool = False,
) -> tuple[ParsedField | None, str | None]:
    strong: list[tuple[int, int, str, str | None]] = []
    name_doubt = False
    start = lo
    if plain:
        # the rest may start right at the year ("Title. 2007."): let the strong form see the
        # space and full stop before it
        while start > 0 and lo - start < 3 and (text[start - 1].isspace() or text[start - 1] == "."):
            start -= 1
    for m in _STRONG_YEAR_RE.finditer(text, start, hi):
        for grp, sgrp in (("a", "sa"), ("b", "sb"), ("c", "sc")):
            if m.group(grp) is not None:
                span = m.span(grp)
                if not _overlaps(span, protected):
                    strong.append((span[0], span[1], m.group(grp), m.group(sgrp)))
    if plain:
        # a year that is part of a meeting's name or date, or of a journal's place note, is
        # not the date of the work when another year is printed on its own
        kinds = [_year_in_name(text, c[0], c[1]) for c in strong]
        own = [c for c, k in zip(strong, kinds, strict=True) if k is None]
        if own and len(own) < len(strong):
            kept = {c[2] for c in own}
            dated = {c[2] for c, k in zip(strong, kinds, strict=True) if k in ("date", "place")}
            # a year dropped only as part of a meeting's name ("Proc. FUZZ 2003, ..., 2004") is a
            # guess: when it differs from the year kept and no meeting date confirms it, the
            # year is not settled
            name_doubt = any(
                k == "name" and c[2] not in kept and c[2] not in dated
                for c, k in zip(strong, kinds, strict=True)
            )
            strong = own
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
    if name_doubt and conf.rank > Confidence.MEDIUM.rank:
        conf = Confidence.MEDIUM
        reasons.append("year_ambiguous")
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
            if (
                rx is _VOLUME_BEFORE_PAGE_CUE_RE
                and m.group("n") is None
                and not text[: m.start("v")].rstrip().endswith(",")
            ):
                # "In Advances in Neural Information Processing Systems 30, pages 1-9": a number
                # after a space with no issue may belong to the venue's name; only "Venue, 12,
                # pp." or "Venue 78 (6), S." splits the volume off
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
                    reasons: tuple[str, ...] = () if structured else ("field_from_fallback_rule",)
                    if rx is _PHYSICS_LOCATOR_RE and name == "pages":
                        conf, reasons = Confidence.MEDIUM, ("locator_role_uncertain",)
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
    for name in ("volume", "number"):
        lf = found.get(name)
        if lf is None or lf.span is None or lf.confidence.rank <= Confidence.MEDIUM.rank:
            continue
        if _JOINT_BEFORE_RE.search(text[max(lo, lf.span[0] - 8) : lf.span[0]]) or _JOINT_AFTER_RE.match(
            text, lf.span[1], hi
        ):
            # "613-614", "187-188:31-51", "7&8": a joint volume or issue of which one number
            # was read; the value is not certain (``numeric.joint_locator@1``)
            found[name] = replace(
                lf,
                uncertainty=make_uncertainty(
                    Confidence.MEDIUM, (*lf.uncertainty.reasons, "field_boundary_ambiguous")
                ),
            )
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
            serial = any(f.name in ("volume", "number") for f in locators)
            if not serial and _SEMI_YEAR_AFTER_RE.match(text, e) is not None:
                # "Title. Northfield Press; 2018. p. 1-18." (Vancouver): a name followed by
                # "; year" with no volume or issue is where a publisher stands
                out.append(
                    _field(
                        name,
                        text,
                        (s, e),
                        g.rule("container_segment"),
                        Confidence.MEDIUM,
                        ("container_role_uncertain",),
                    )
                )
            else:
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
    tail_doubt = False
    dated = _MEETING_DATE_TAIL_RE.search(text, s, e)
    if dated is not None and dated.start() > s:
        # "Proc. ... (ICCS), Kyoto, Japan, Jun. 5-8": the meeting's date (and its place before
        # it) is not part of the proceedings' name; where the place starts is not marked
        e = _strip_span(text, s, dated.start(), " \t\n\r.,;:(")[1]
        tail_doubt = True
    year_tail = _PAREN_YEAR_TAIL_RE.search(text, s, e)
    if year_tail is not None and year_tail.start() > s:
        # "Journal Name (2015)." (ACM for an article with no volume yet), "Biochemia Medica
        # (2016)": a year in brackets ends the venue; it is the date, not part of the name
        # (``numeric.venue_year_tail@1``)
        e = _strip_span(text, s, year_tail.start(), " \t\n\r.,;:(")[1]
    cue_tail = _LOCATOR_CUE_TAIL_RE.search(text, s, e)
    if cue_tail is not None and cue_tail.start() > s:
        # "In: Proc. of ICML. pp 63-72" (Springer), "Journal of X, vol": the page or volume
        # cue of the locator that follows is not part of the venue (``numeric.venue_cue_tail@1``)
        e = _strip_span(text, s, cue_tail.start(), " \t\n\r.,;:(")[1]
    loc_tail = _VENUE_LOCATOR_TAIL_RE.search(text, s, e)
    if loc_tail is not None and not (
        cue is not None and re.fullmatch(r"\s\d{1,5}[A-Za-z]?\s*", loc_tail.group()) is not None
    ):
        # "Physical Review D, 89(9)": a volume and an issue left at the end of the venue; the
        # locator grammar did not take them, so the venue's end is not certain
        tail_doubt = True
    if end == hi:
        conf, reasons = Confidence.MEDIUM, ("field_from_fallback_rule",)
    elif cue is None and not locators:
        # "Title. TPAMI, 2015." / "Title. University College London, 2017.": without a volume,
        # an issue or pages, the name after the title may be a journal, a publisher or a school
        conf, reasons = Confidence.MEDIUM, ("container_role_uncertain",)
    elif cue is None and not serial and _SEMI_YEAR_AFTER_RE.match(text, e) is not None:
        # "Title. Northfield Press; 2018. p. 1-18." (Vancouver): a name followed by "; year"
        # with no volume or issue is where a publisher stands; a journal prints "Name. 2018;5(2)"
        conf, reasons = Confidence.MEDIUM, ("container_role_uncertain",)
    elif cue is not None and _EMPTY_CONTAINER_RE.match(text, cue.end()) is not None:
        # "Title, in: . Northfield Press, pp. 1-18." (Elsevier Harvard with an empty book or
        # proceedings title): what follows the empty slot is the publisher, or a venue
        conf, reasons = Confidence.MEDIUM, ("container_role_uncertain",)
    if tail_doubt and "container_role_uncertain" not in reasons:
        # a field reason: the venue is not the basis of a mismatch or a change, the rest of the
        # reference is judged on its own fields
        conf = Confidence.MEDIUM if conf.rank > Confidence.MEDIUM.rank else conf
        reasons = (*reasons, "container_role_uncertain")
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


#: A back-reference or citation note copied with a reference: ``(cited on pp. 12, 45)``,
#: ``(cited in p. 3)``, ``← p. 18``, ``↑ 12, 45``, ``Cited by 12``.
_BACKREF_TAIL_RE: Final = re.compile(
    r"\(\s*(?:cited|quoted|referred\s+to)\s+(?:on|in)\s+(?:pp?\.|pages?)[^()]{0,60}\)"
    r"|(?:\bcited|\bquoted)\s+on\s+(?:pp?\.|pages?)\s*[0-9][0-9,\s–—-]*"
    r"|[←↩↑]\s*(?:pp?\.\s*)?[0-9][0-9,\s–—-]*"
    r"|\bCited\s+by\s+[0-9]+",
    re.IGNORECASE,
)
#: An access date: ``Accessed 5 May 2024``, ``Retrieved March 3, 2020``, ``(accessed Jan. 5,
#: 2024)``, ``[cited 2024 May 5]``, ``Viewed 12 June 2019``.
_ACCESS_DATE_RE: Final = re.compile(
    rf"(?:\b(?:[Aa]ccessed|[Rr]etrieved|[Vv]iewed|[Cc]onsulted)(?:\s+on)?:?|\[\s*[Cc]ited)"
    rf"[^;()\[\]]{{0,30}}?(?<![0-9]){_YEAR}(?![0-9])(?:\s+[A-Z][a-z]{{2,8}}\.?\s+[0-9]{{1,2}})?\]?"
)
#: ``; 2018`` right after a name (Vancouver prints a publisher this way).
_SEMI_YEAR_AFTER_RE: Final = re.compile(rf"\s*;\s*{_YEAR}\b")
#: An empty container slot after ``in:`` (``in: . Publisher``, ``in: , Publisher``).
_EMPTY_CONTAINER_RE: Final = re.compile(r"\s*[.,;]")
#: A meeting's date at the end of a proceedings name: ``, Jun. 5-8``, ``, 12-14 May``,
#: ``, September 3``.
_MEETING_DATE_TAIL_RE: Final = re.compile(
    rf"(?:,\s*{_MONTH_WORD_RE.pattern}\s*\d{{1,2}}(?:\s*[–—-]{{1,2}}\s*\d{{1,2}})?"
    rf"|,\s*\d{{1,2}}(?:\s*[–—-]{{1,2}}\s*\d{{1,2}})?\s+{_MONTH_WORD_RE.pattern})\s*[.,]?\s*$"
)
#: A volume, with or without an issue, at the end of a venue: ``Journal, 89(9)``, ``Journal 12``.
#: A page or volume cue left at the end of a venue: ``Venue. pp``, ``Journal, vol``.
_LOCATOR_CUE_TAIL_RE: Final = re.compile(r"[.,]?\s+(?:pp|vol)\.?\s*$")
#: A year alone in brackets at the end of a venue (``Journal Name (2015)``).
_PAREN_YEAR_TAIL_RE: Final = re.compile(r"\s\(\s*(?:1[5-9]|20)\d\d[a-z]?\s*\)\s*$")
_VENUE_LOCATOR_TAIL_RE: Final = re.compile(
    # "Physical Review D, 89(9)", "Chemosphere 166, (2017)" (ACM with no issue), "Journal, (49)"
    r"(?:(?:,\s*|\s)\d{1,5}[A-Za-z]?\s*,?\s*(?:\([^()]{1,14}\))?"
    r"|,\s*\(\d{1,5}\)"
    # "Total Environment 613–" (a joint volume cut at its dash), "Letters A 377, nos", "24, no. none"
    r"|\s\d{1,5}\s*[–—-]"
    # "Computation 12, 7&" (a joint issue cut at its joining mark)
    r"|(?:,\s*|\s)\d{1,5}(?:\s*,\s*\d{1,5})?\s*[–—&/-]"
    r"|(?:,\s*|\s)\d{1,5}\s*,\s*nos?\.?(?:\s+\w+)?"
    # "Journal of Studies, s8-I" (a series number)
    r"|,\s*s\d{1,3}-[IVXLC\d]{1,6}"
    r")\s*$"
)


#: A joint volume or issue around the number read: ``613–[614]``, ``[7]&8``, ``[2]/3``.
_JOINT_BEFORE_RE: Final = re.compile(r"(?<![\d.:])\d{1,5}\s*[–—&/-]\s*$")
_JOINT_AFTER_RE: Final = re.compile(r"\s*[–—&/-]\s*\d{1,5}(?![\d.:])(?!\s*[–—-])")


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


# -- plain text: the part that closes a reference (PlainText) -----------------------------------

_REPOSITORY_NAMES: Final = (
    r"arXiv|bioRxiv|medRxiv|chemRxiv|ChemRxiv|PsyArXiv|SocArXiv|TechRxiv|EarthArXiv|engrXiv"
    r"|SSRN|Zenodo|figshare|Figshare|OSF(?:\s+Preprints)?|Research\s+Square|Preprints\.org"
)
#: A repository name that starts a field after a full stop (``... Networks. arXiv; 2013.``).
_REPOSITORY_START_RE: Final = re.compile(rf"(?:{_REPOSITORY_NAMES})(?=[\s.,;:]|$)")
#: A page note printed after a title: ``(pp. 1–150)``, ``(p. 132)``.
_PAGE_NOTE = r"\(\s*pp?\.\s*[A-Za-z]?\d+(?:\s*[–—-]{1,2}\s*[A-Za-z]?\d+)?\s*\)"
_PAGE_NOTE_BEFORE_RE: Final = re.compile(rf"\s+(?={_PAGE_NOTE})")
_PAGE_NOTE_SEGMENT_RE: Final = re.compile(rf"{_PAGE_NOTE}")
#: Publishers printed by a short name alone (``Hogarth``, ``Guilford``), which no other rule
#: knows as a publisher.
_PUBLISHER_SHORT_NAMES: Final = (
    r"Hogarth|Guilford|Guiford|Sage|SAGE|Penguin|Norton|Macmillan|Palgrave(?:\s+Macmillan)?|Blackwell"
    r"|Wiley-Blackwell|Erlbaum|Lawrence\s+Erlbaum(?:\s+Associates)?|Jossey-Bass|Plenum|Freeman|Harper"
    r"|HarperCollins|Knopf|Vintage|Bloomsbury|Polity|Verso|Brill|Benjamins|John\s+Benjamins|Mouton"
    r"|Hogrefe|Thieme|Karger|Lippincott|Mosby|Saunders|Humana|Cengage|Sinauer|Garland|Ashgate"
    r"|Earthscan|Basic\s+Books|Free\s+Press|Edward\s+Elgar|Psychology\s+Press|Little,\s+Brown"
    r"|O[’']Reilly(?:\s+Media)?|Apress|Packt|Manning|No\s+Starch|Pragmatic\s+Bookshelf|RFC\s+Editor"
)
#: An imprint: a publisher, a school or an archive, then up to two places
#: (``Hogarth, London``, ``Guilford, New York, NY``, ``University of Girona, Spain``).
_CLOSING_IMPRINT_RE: Final = re.compile(
    r"(?:"
    rf"(?:{_PUBLISHER_SHORT_NAMES})"
    # a school: "Bielefeld University", "University of Paris-Saclay", "Darmstadt University
    # of Technology", "IMT Atlantique"-like names are not known and stay ambiguous
    r"|(?:[A-Z][\w'’.-]*\s+){0,3}(?:University|Universität|Université|Universidad|Universidade"
    r"|Università|Universiteit|Polytechnic|Institute\s+of\s+Technology)"
    r"(?:\s+(?:of|de|di|del|für|des)(?:\s+[A-Z][\w'’.-]*){1,3})?"
    # an archive or an organisation that publishes ("GESIS Data Archive", "National Institute
    # of Standards and Technology")
    r"|(?:[A-Z][\w'’.-]*\s+){0,3}(?:Data\s+Archive|Archive|Institute|Agency|Office|Foundation)"
    r"(?:\s+(?:of|for)(?:\s+(?:and|&|the)?\s*[A-Z][\w'’.-]*){1,5})?"
    r")"
    r"(?:,\s*(?:[A-Z][\w'’.-]*(?:\s+[A-Z][\w'’.-]*){0,2}|[A-Z]{2,3})){0,2}"
)
#: Places of publication printed before a publisher (``London: Hogarth``, ``New York, NY:
#: Guilford``): a known city, optionally with a state or country code.
_CLOSING_PLACES: Final = (
    r"Amsterdam|Ann\s+Arbor|Baltimore|Barcelona|Basel|Beijing|Berkeley|Berlin|Bern|Bologna|Boston"
    r"|Boca\s+Raton|Bristol|Brussels|Cambridge|Cham|Chicago|Chichester|Cologne|Copenhagen|Dordrecht"
    r"|Edinburgh|Florence|Frankfurt(?:\s+am\s+Main)?|Geneva|Göttingen|Hamburg|Heidelberg|Hillsdale"
    r"|Hoboken|Leiden|Leipzig|Lisbon|London|Los\s+Angeles|Madrid|Mahwah|Malden|Manchester|Milan"
    r"|Milton\s+Park|Montreal|Moscow|Munich|München|New\s+Brunswick|New\s+Delhi|New\s+Haven|New\s+York"
    r"|Newbury\s+Park|Norwood|Oxford|Paris|Philadelphia|Princeton|Rome|San\s+Diego|San\s+Francisco"
    r"|Sebastopol|Singapore|Stanford|Stockholm|Stuttgart|Sydney|Thousand\s+Oaks|Tokyo|Toronto"
    r"|Upper\s+Saddle\s+River|Utrecht|Vienna|Warsaw|Warszawa|Washington(?:,?\s+D\.?C\.?)?|Wiesbaden"
    r"|Zurich|Zürich"
)
#: ``Place: Publisher`` with a known place and a publisher in capitalised words
#: (``London: Hogarth``, ``New York, NY: Guilford Press``); a subtitle such as ``Part I:
#: Discrete time analysis`` is not an imprint.
_CLOSING_PLACE_PUBLISHER_RE: Final = re.compile(
    rf"(?:{_CLOSING_PLACES})(?:,\s*(?:[A-Z]{{2,3}}|[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?))?\s*:\s*"
    r"[A-Z][\w'’.&-]*(?:\s+(?:[A-Z][\w'’.&-]*|&|and|of|for|the)){0,6}"
)
#: A repository alone (``arXiv``, ``arXiv preprint``).
_CLOSING_REPOSITORY_RE: Final = re.compile(rf"(?:{_REPOSITORY_NAMES})(?:\s+preprint)?")
#: A journal printed with its volume only (``First Monday 2``, ``Proceedings of the National
#: Academy of Sciences 110:``, ``The Lancet Global Health 7``, ``First Monday, 2(8)``): two or
#: more words, then a number; not a part of a work (``Part 2``, ``Chapter 3``).
_CLOSING_JOURNAL_RE: Final = re.compile(
    r"(?!(?:Part|Chapter|Volume|Vol|Book|Section|Episode|Series|Edition|No|Number|Phase|Step|Stage|Level)\b)"
    r"[A-Z][\w'’&-]*(?:\s+(?:[A-Z][\w'’&-]*|of|and|the|for|in|on|&)){1,9},?\s+\d{1,4}(?:\s*\(\d{1,4}\))?"
    r"(?::|,\s*[A-Za-z]?\d{1,7})?"
)


#: A journal name of any words (a colon and words in lower case included: ``Zeltica: a journal
#: of general phonology``) and then its volume only; read as a journal only when the name holds
#: a word that names a serial (:data:`_VENUE_EVIDENCE_RE`).
_CLOSING_NAMED_JOURNAL_RE: Final = re.compile(r"[A-Z][^\d.;()\[\]]{2,120}?,?\s+\d{1,4}(?:\s*\(\d{1,4}\))?:?")


def _closing_part(text: str, s: int, e: int) -> bool:
    """Is ``text[s:e]``, the last part of a reference, a part no title ends with: an imprint, a
    school, an archive, a repository or a journal with its volume only (:class:`PlainText`)?"""
    s, e = _strip_span(text, s, e)
    if e <= s:
        return False
    if _imprint_only(text, s, e):
        return True
    if (
        _CLOSING_NAMED_JOURNAL_RE.fullmatch(text, s, e) is not None
        and _VENUE_EVIDENCE_RE.search(text, s, e) is not None
    ):
        return True
    return any(
        rx.fullmatch(text, s, e) is not None
        for rx in (
            _CLOSING_PLACE_PUBLISHER_RE,
            _CLOSING_IMPRINT_RE,
            _CLOSING_REPOSITORY_RE,
            _CLOSING_JOURNAL_RE,
        )
    )


#: Inside a title read to the end of an author-year reference: a comma and an imprint word
#: (``, MIT Press``, ``, Springer``, ``, Cambridge: ...``), a ``Place:`` group, a container cue
#: after a comma (``, in Proceedings``, ``, In: ...``) or a closing bracket of capitalised words.
#: :func:`_runs_on` also counts a cue after any comma (``, PhD thesis``), a last part of
#: capitalised words alone (``, IEEE Expert``), a locator and a year.
_RUN_ON_RE: Final = re.compile(
    r",\s+(?:[A-Z][\w'’.&-]*\s+){0,4}(?i:press|publishers?|publishing|verlag|editor|archive|institute"
    r"|university|universit[äéà]|springer|elsevier|wiley|routledge|pearson|scientific|academic|books)\b"
    r"|,\s+(?:[Ii]n:?\s|[A-Z][\w'’.-]+(?:\s+[A-Z][\w'’.-]+)?\s*:\s+[A-Z])"
    r"|\([A-Z][\w'’.&-]*(?:\s+[\w'’.&-]+)+\)[.\s]*$"
)


#: A last part after a comma of one to four capitalised words and nothing else (``Title, IEEE
#: Expert.``): a venue or a publisher more often than the end of a title.
_CAPITALISED_LAST_PART_RE: Final = re.compile(r",\s+[A-Z][\w'’&.-]*(?:\s+[A-Z][\w'’&.-]*){0,3}\s*[.?!]?\s*$")


#: Words that name a serial or a meeting's proceedings in a container (``Journal``,
#: ``Proceedings``, ``Transactions``, ``Letters``, ``Annals``, ...), or two capitalised words joined by
#: ``&`` (``Astronomy & Astrophysics``, ``Computers & Education``).
_VENUE_EVIDENCE_RE: Final = re.compile(
    r"\b(?:[Jj]ournal|Proceedings|Transactions|Letters|Annals|Bulletin|Acta|Quarterly|Magazine"
    r"|Zeitschrift|Revue|Revista|Rivista|Archives|Advances\s+in|Frontiers\s+in|Progress\s+in)\b"
    r"|[A-Z][\w'’-]+\s+&\s+[A-Z][\w'’-]+"
)
#: The last part of a reference after a comma: a capital, then up to twelve words with no digit,
#: no further comma and no bracket, and only a full stop after it.
_COMMA_LAST_PART_RE: Final = re.compile(r",\s+(?P<v>[A-Z][^\d,()\[\]]{2,160}?)\s*\.?\s*$")
#: One capitalised word (``Brenhaus``, ``Springer-Verlag``, ``Brill``) with no digit.
_ONE_WORD_IMPRINT_RE: Final = re.compile(r"[A-Z][a-zà-ÿ’'&-]{2,24}")


#: Grammars whose references print a comma between the title and the container
#: (``Title, Journal Name 5, 1-10``).
_COMMA_BEFORE_CONTAINER_STYLES: Final = frozenset({"elsevier-harv"})


def _venue_comma_tail(text: str, s: int, e: int) -> _Boundary | None:
    """In the last part ``text[s:e]`` of a reference read as plain text: the boundary before a
    container printed after a comma (``Title, Zeltica: a journal of general phonology.``),
    when the part after the last comma names a journal or proceedings
    (:data:`_VENUE_EVIDENCE_RE`), holds at most twelve words and no locator, and the text before
    it holds three words or more."""
    m = _COMMA_LAST_PART_RE.search(text, s, e)
    if m is None:
        return None
    venue = m.group("v")
    if len(venue.split()) > 12 or _VENUE_EVIDENCE_RE.search(venue) is None:
        return None
    if _CUE_RE.match(venue) is not None:
        return None
    if len(text[s : m.start()].split()) < 3:
        return None
    return _Boundary(m.start(), m.start("v"))


def _runs_on(text: str, s: int, e: int) -> bool:
    """Does the title ``text[s:e]``, read to the end of an author-year reference, hold a sign
    that it ran on into the next field (:data:`_RUN_ON_RE`, a locator or a year)?"""
    seg = text[s:e]
    if _RUN_ON_RE.search(seg) is not None or _CAPITALISED_LAST_PART_RE.search(seg) is not None:
        return True
    if any(_CUE_RE.match(seg, m.end()) is not None for m in re.finditer(r",\s+", seg)):
        return True  # "Title, PhD thesis.", "Title, In: ..."
    return _LOCATOR_RE.search(seg) is not None or _STRONG_YEAR_RE.search(seg) is not None


#: A comma or an opening bracket inside the last part of an author-year reference, then a
#: capital (where an imprint may start).
_TAIL_START_RE: Final = re.compile(r",\s+(?=[A-Z])|\s+\(\s?(?=[A-Z][^()]*\)[.\s]*$)")


#: The end of a title with two or more capitalised words after a lower-case word.
_SERIES_RUN_RE: Final = re.compile(r"\b[a-z][\w'’-]*\s+[A-Z][\w'’-]*(?:\s+[A-Z][\w'’-]*)+\s*$")


def _closing_tail(text: str, s: int, e: int) -> _Boundary | None:
    """In the last part ``text[s:e]`` of an author-year reference read as plain text: the
    boundary before a closing imprint printed after a comma or in brackets (``Title, UCL
    Press.``, ``Title, Cambridge: Cambridge University Press.``, ``Title (MIT Press).``), when
    exactly one place in the part starts one (:func:`_closing_part`). Several such places give
    no boundary (the title would be a guess), and so does a capitalised part right before it."""
    found: list[_Boundary] = []
    stripped = text[s:e].rstrip(" .")
    end = s + len(stripped)
    for m in _TAIL_START_RE.finditer(text, s, end):
        rest = m.end()
        stop = end - 1 if m.group(0).lstrip().startswith("(") else end
        if stop <= rest or rest - s < 3:
            continue
        if _closing_imprint(text, rest, stop):
            found.append(_Boundary(m.start(), m.end() - (1 if m.group(0).lstrip().startswith("(") else 0)))
    if len(found) != 1:
        return None
    # A capitalised part just before it (``Title, Cambridge, Cambridge University Press.``) may
    # be a place printed after a comma: the title would end there or not, so no boundary.
    if _CAPITALISED_LAST_PART_RE.search(text[s : found[0].title_end]) is not None:
        return None
    # capitalised words after a lower-case word at the end (``... river channels Earth Surface
    # Notes, Springer``) may be a series printed without a stop: no boundary either
    if _SERIES_RUN_RE.search(text, max(s, found[0].title_end - 200), found[0].title_end) is not None:
        return None
    return found[0]


def _closing_imprint(text: str, s: int, e: int) -> bool:
    """Is ``text[s:e]`` an imprint, a school, an archive or a repository (:func:`_closing_part`
    without the journal with its volume)?"""
    s, e = _strip_span(text, s, e)
    if e <= s:
        return False
    if _imprint_only(text, s, e):
        return True
    return any(
        rx.fullmatch(text, s, e) is not None
        for rx in (
            _CLOSING_PLACE_PUBLISHER_RE,
            _CLOSING_IMPRINT_RE,
            _CLOSING_REPOSITORY_RE,
            _DATA_REPOSITORY_RE,
        )
    )


#: Data repositories and archives printed as the publisher of a dataset (``PANGAEA``,
#: ``Dryad``, ``Harvard Dataverse``).
_DATA_REPOSITORY_RE: Final = re.compile(
    r"PANGAEA|Dryad(?:\s+Digital\s+Repository)?|(?:Harvard\s+)?Dataverse|Mendeley\s+Data|ICPSR|GitHub"
    r"|Software\s+Heritage|Zenodo|figshare|Figshare|OSF"
)


#: A field label that a reference manager prints before a colon (``Event-place: ...``).
_FIELD_LABEL_RE: Final = re.compile(r"(?i)(?:event[- ]?)?(?:place|location|venue|date)")


def _publisher(
    text: str, lo: int, hi: int, protected: Sequence[tuple[int, int]], g: StyleGrammar
) -> list[ParsedField]:
    if text.find(":", lo, hi) < 0:
        # no "Place: Publisher" without a colon (and the address group would be tried from
        # every capital to the end of the segment: quadratic in the length of a reference)
        return []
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
        tail_from = m.end("s") if m.group("s") else m.end("y")
        if any(ch.isdigit() for ch in text[tail_from : m.end()]):
            # "(1859/2009)", "(2019-2020)": an original and a later year, or a span of years;
            # which one the registry holds is not known
            reasons.append("year_ambiguous")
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
    text: str,
    fields: list[ParsedField],
    authors: AuthorList | None,
    title: _TitleResult,
    mode: TitleMode,
    *,
    plain: bool = False,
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
        # "Oksvik, Harbour Lights: Translating Coastal Cinema", "O’Dwyer, Rhetoric: Method &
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
    if (
        authors is not None
        and any(
            p.person.given is not None and _CAPS_WORD_RE.fullmatch(p.person.given) for p in authors.persons
        )
        and not (plain and _vancouver_initials_list(authors))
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
        and (_abbreviated_tail(tf.value) if plain else _ABBREVIATED_TAIL_RE.search(tf.value) is not None)
        and not (plain and _part_numeral_tail(tf.value))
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
            # (pasted text: '“Title” [Preprint]. arXiv' -- the quotation marks end the title and
            # the bracket is a description of the work, so only the container is unsure)
            lead = _DESCRIPTOR_LEAD_RE.match(f.value) if plain and title.anchor_kind == "quoted" else None
            settled = lead is not None and _ODD_CONTAINER_RE.search(f.value, lead.end()) is None
            lower((f.name,) if settled else (f.name, "title"), Confidence.LOW, "field_boundary_ambiguous")
    if plain and tf is not None and tf.value and _EDITION_END_RE.search(tf.value) is not None:
        # "Quorvan Field Manual, 10th e": the edition after a comma ran into the title
        lower(("title",), Confidence.MEDIUM, "title_boundary_guessed")
    for f in fields:
        if plain and f.name in containers and f.value and _PART_LED_CONTAINER_RE.match(f.value) is not None:
            # "Drizzle" + "I. One-site Fitting and Testing, J. Zelt": a container that
            # opens with a part number holds the end of the title (``title.part_numeral@1``)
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


#: Consonant pairs and triples a family name may start with (``SMITH``, ``CHEN``, ``STRAUSS``).
_ONSET_TEXT: Final = (
    "BL BR CH CL CR DR DZ FL FR GL GN GR KH KL KN KR PF PH PL PR PS SC SH SK SL SM SN SP ST SV "
    "SW SZ TH TR TS TZ WH WR ZH ZW SCH SHR SPR STR THR"
)
_NAME_ONSETS: Final = frozenset(_ONSET_TEXT.split())


def _stacked_initials(given: str) -> bool:
    """Do four or more capitals look like initials (``JFJF``, ``KCAS``, ``MLLR``), not a family
    name set in capitals (``KUKI``, ``SMITH``, ``TANAKA``)? Initials when the block has no vowel,
    repeats one shorter block, or starts with consonants no name starts with."""
    vowels = "AEIOUY"
    if not any(c in vowels for c in given):
        return True
    n = len(given)
    if any(n % k == 0 and given[:k] * (n // k) == given for k in range(1, n // 2 + 1)):
        return True
    first_vowel = next(i for i, c in enumerate(given) if c in vowels)
    return first_vowel >= 2 and given[:first_vowel] not in _NAME_ONSETS


def _vancouver_initials_list(authors: AuthorList) -> bool:
    """A Vancouver list (``Family AB, Family C``) in which a name with four or more initials
    (``Kihlstrom JFJF``) stands among names with one to three, and every such block looks like
    stacked initials (:func:`_stacked_initials`): there the capitals are initials too. Not
    ``Takao KUKI, Smith AB``: ``KUKI`` may be a family name set in capitals."""
    return (
        authors.grammar == "vancouver"
        and len(authors.persons) >= 2
        and any(
            p.person.given is not None and 1 <= len(p.person.given) <= 3 and p.person.given.isupper()
            for p in authors.persons
        )
        and all(
            _stacked_initials(p.person.given)
            for p in authors.persons
            if p.person.given is not None and _CAPS_WORD_RE.fullmatch(p.person.given)
        )
    )


def _full_word(word: str) -> bool:
    """A given name written out (``Randy``, ``Min-jun``), not initials (``J.``, ``AB``)."""
    return (
        sum(1 for c in word if c.isalpha()) >= 2 and any(c.islower() for c in word) and not word.endswith(".")
    )


def _off_style_full_name(authors: AuthorList | None, g: StyleGrammar) -> bool:
    """Names read as ``Given [Given] Family`` with every given name written out, in a style
    that prints names inverted (``Gallistel Randy Charles.``, ``Wang Xiaoming, Li Hua.``,
    ``Kim Min-jun, Park Ji-hoon.`` in a Vancouver, MLA or Chicago list): the family name may be
    the first word as well as the last. Checked for a pasted reference whose title was read
    before a date that ends it, and for any pasted Vancouver list (Vancouver prints initials,
    never written-out given names)."""
    return (
        authors is not None
        and authors.grammar == "direct"
        and authors.rule_id != RULE_MONONYM
        and g.authors[0] != "direct"
        and bool(authors.persons)
        and all(
            p.person.given is not None and all(_full_word(w) for w in p.person.given.split())
            for p in authors.persons
        )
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
#: An edition at the end of a title, after a comma (``Title, 10th e``, ``Title, 2nd ed.``).
_EDITION_END_RE: Final = re.compile(r",\s*\d{1,3}(?:st|nd|rd|th)\.?\s+(?:e|ed|edn|edition)\.?$")
#: A container that opens with a part number (``I. Journal``, ``Part II. Journal``).
_PART_LED_CONTAINER_RE: Final = re.compile(r"(?:(?:Part|Pt\.)\s+(?:[IVXL]{1,6}|\d{1,3})|[IVX]{1,5})\.\s")
#: The end of a title that is a part number after a full stop (``... Models. I``, ``... Lattices.
#: Part II``).
_PART_TAIL_RE: Final = re.compile(r"[.?!]\s+(?:(?:Part|Pt\.)\s+(?:[IVXL]{1,6}|\d{1,3})|(?P<num>[IVX]{1,5}))$")


def _abbreviated_tail(title: str) -> bool:
    """Does ``title`` end like the start of an abbreviated journal name (:data:`_ABBREVIATED_TAIL_RE`),
    after a stop that is not that of an abbreviation in lower case (``Stems vs. Endings``)?"""
    m = _ABBREVIATED_TAIL_RE.search(title)
    if m is None:
        return False
    word = _prev_word(title, m.start(), 0).strip(".-")
    return not (word[:1].islower() and word in _ABBREVIATIONS)


def _part_numeral_tail(title: str) -> bool:
    """Does ``title`` end with a part number after a full stop (:data:`_PART_TAIL_RE`)?"""
    m = _PART_TAIL_RE.search(title)
    return m is not None and (m.group("num") is None or _ROMAN_RE.fullmatch(m.group("num")) is not None)


#: Styles that print a comma, not a full stop, after the author list (``A. B. Family, Title,``).
_COMMA_AFTER_AUTHORS: Final = frozenset({"ieee", "elsevier-num", "siam"})
_COMMA_NEXT_RE: Final = re.compile(r"\s*,")


def _authors_closed(text: str, authors: AuthorList | None, g: StyleGrammar) -> bool:
    """The author list ended at a strong delimiter: a full stop, a colon, a bracket, a quote or
    the date (:func:`~citeproof.core.refparse.authors.parse_authors`), or the comma a style such
    as IEEE prints after its author list."""
    if authors is None or authors.terminator == "strong":
        return True
    return (g.style in _COMMA_AFTER_AUTHORS or g.title_mode == "comma") and _COMMA_NEXT_RE.match(
        text, authors.end
    ) is not None


#: The end of a part that closes a list of names: ``..., and Dan Lee``, ``& Qlmnbrown``,
#: ``, B. Grant``, ``, Li -Hua Zhou`` (a comma or ``and`` and then one to three capitalised
#: name words or initials up to the end of the part).
_NAME_LIST_TAIL_RE: Final = re.compile(
    r"(?:,|\band|&)\s+(?:[A-Z\u00c0-\u024f]\.\s?(?:-?[A-Z]\.\s?)*)?"
    r"-?[A-Z\u00c0-\u024f][\w'’\-]*(?:\s+-?[A-Z\u00c0-\u024f][\w'’\-]*\.?){0,2}\s*$"
)


def _names_ahead(text: str, s: int, e: int) -> bool:
    """True when ``text[s:e]``, the part after an author list, reads like more names: it opens
    like the rest of a name list or ends with ``, and Name`` after a comma
    (:data:`_NAME_LIST_TAIL_RE`)."""
    part = text[s:e].strip()
    if _MORE_NAMES_RE.match(part) is not None or _NAMEY_TITLE_RE.match(part) is not None:
        return True
    if _NAMES_IN_TITLE_RE.match(part + ". ") is not None:
        return True
    return "," in part and _NAME_LIST_TAIL_RE.search(part) is not None


def _unfinished_author_list(text: str, authors: AuthorList | None, title: ParsedField | None) -> bool:
    """True when the text after the author list, or the start of the title, is more names."""
    if authors is None or authors.repeat_previous or not authors.persons:
        return False
    if authors.role == "author" and _MORE_NAMES_RE.match(text, authors.end) is not None:
        return True
    if title is None or title.value is None:
        return False
    return _NAMEY_TITLE_RE.match(title.value) is not None or _NAMES_IN_TITLE_RE.match(title.value) is not None


def parse_with(
    text: str,
    grammar: StyleGrammar,
    *,
    extra_reasons: Sequence[str] = (),
    plain: PlainText | None = None,
) -> ParsedReference:
    """Parse one reference with ``grammar`` (see the module docstring); ``plain``: the
    reference was typed or pasted as plain text (:class:`PlainText`). Never raises."""
    if len(text) > MAX_PARSE_TEXT:
        parsed = parse_with(
            text[:MAX_PARSE_TEXT], grammar, extra_reasons=(*extra_reasons, "entry_too_long"), plain=plain
        )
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
    if plain is not None:
        # a back-reference tail ("(cited on pp. 12, 45)", "← p. 18") and an access date
        # ("Accessed 5 May 2024", "[cited 2024 May 5]") hold numbers that are no locator and a
        # year that is no publication year (``numeric.masked_tails@1``)
        for rx in (_BACKREF_TAIL_RE, _ACCESS_DATE_RE):
            for m in rx.finditer(text, pos):
                if not _overlaps(m.span(), protected):
                    protected.append(m.span())
    limit = min([len(text), *[s for s, _ in protected if s >= pos]])
    authors: AuthorList | None = parse_authors(text, pos, limit, prefer=g.authors, plain=plain is not None)
    if authors is not None and authors.span[0] > pos + 2:
        authors = None
    if authors is None and plain is not None:
        # a pasted reference by one name word ("Oksvik. (2007).", "Oksvik. Harbour Lights ...")
        authors = mononym_author(text, pos, limit, form="date")
        if authors is None and g.title_mode == "sentence":
            authors = mononym_author(text, pos, limit, form="sentence")
        if authors is None and g.authors[0] == "direct":
            authors = mononym_author(text, pos, limit, form="comma")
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
    title = _title(
        text,
        pos,
        limit,
        g,
        mode,
        has_authors=authors is not None,
        plain=plain,
        date_read=year is not None,
        authors_closed=_authors_closed(text, authors, g),
    )
    if year is None:
        title, trailing = _title_year_tail(text, title, limit, g)
        if trailing is not None:
            year, suffix = trailing
            fields.append(year)
    if title.field is not None:
        fields.append(title.field)
    rest = title.rest
    if year is None:
        late, suffix = _late_year(text, rest, len(text), protected, g, plain=plain is not None)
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
    fields = _guard_fields(text, fields, authors, title, mode, plain=plain is not None)
    if (
        plain is not None
        and (title.anchor_kind == "date_only" or g.authors[0] == "vancouver")
        and _off_style_full_name(authors, g)
    ):
        fields = [
            _capped(f, Confidence.LOW, "field_boundary_ambiguous") if f.name == "author" else f
            for f in fields
        ]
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
