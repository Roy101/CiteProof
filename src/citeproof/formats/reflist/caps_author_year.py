# ruff: noqa: RUF001
"""Cross-checks for author-year references read from plain text (lower only).

The checks of :mod:`.caps` apply to every style. The ones here look at shapes that only an
author-year or author-first reading (APA, Chicago, Harvard, Elsevier Harvard, MLA and their
variants) produces when the printed text was not what the grammar expects: names glued
together by a reference manager, the rest of an author list read as the title, or a title that
still ends with an edition or editor note. Each check returns a reason code and the highest
confidence each named field may keep; :func:`~citeproof.formats.reflist.caps.find_caps` turns
them into caps. A check **never changes a value** and never raises a confidence.

* ``author_list_shape_irregular``: a name holds two names glued together (``EdwardCorbett``,
  ``PalomaTetreault``: a lower-case run of four or more letters, then a capital and lower-case
  letters), an initial glued to a name (``A.Keith-Lucas``) or a given name that is a capital
  glued to a name (``GHarlow``; not the Dutch ``IJ`` of ``IJsbrand``). Prefixes that are
  spelled so (``MacArthur``, ``FitzGerald``, ``VanderPlas``) are not glued names. Also words
  left unread between the end of the author list and the title (``Saeed, Ali Q., Siti Norul
  Huda Sheikh Abdullah, ... 2023. Title``): the list was cut short. Authors.
* ``title_starts_with_name``: the title opens with initials (``K J. Playing ...``, ``S
  DSrodecki, P. Unions ...``), is a name alone (``Oh M-hwan``, ``John, Elke``) or a list of
  names (``Ka -Lun Ho, Mei-Ling Tse & Wai-Kit Lam``), holds a name inverted after
  ``and`` in capitals (``... and AYRAL, Hakan``), or is a fragment no title is (one short word
  in lower case, ``yon``, or fewer than two letters). Title LOW, authors.
* ``running_header_suspected``: a line inside the reference looks like a page header or footer
  copied with the text (:func:`running_header_line`; the reader adds the reason to the
  reference of an author-year list): its words may sit inside the title. Title LOW.
* ``name_form_differs``: most references of the list open with a name in the compact form
  ``Family INITIALS`` (``Grano T.``, ``van Puffelen E,``), and this one was read with a first
  family name other than the compact name it opens with (``Grano T. Control, temporal ...`` read as
  the name ``Control, Grano T.``): :func:`name_form_outliers`; the reader adds the reason.
  Title LOW, authors.
* ``title_tail_ambiguous``: the title ends with an edition (``2nd ed.``), an editor note
  (``M. T, eds.``), a series (``(Electronic Systems Engineering Series)``) or the reference's
  own year after a comma (``..., 2015``). Title.

Pure and deterministic.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Final

from citeproof.core.refparse.authors import ParsedReference
from citeproof.model.enums import Confidence

__all__ = [
    "NAME_FORM_REASON",
    "RUNNING_HEADER_REASON",
    "author_year_checks",
    "name_form_outliers",
    "page_furniture_line",
    "running_header_line",
]

#: Reason of a reference with a line that looks like a page header or footer inside it.
RUNNING_HEADER_REASON: Final = "running_header_suspected"
#: Reason of a reference whose first name differs from the compact name form of its list.
NAME_FORM_REASON: Final = "name_form_differs"

_M: Final = Confidence.MEDIUM
_L: Final = Confidence.LOW
_NAME_FIELDS: Final = ("author", "editor")

#: Two names glued together: a capitalised word with a lower-case run of three or more letters,
#: then a capital and a lower-case letter (``EdwardCorbett``, ``CélineVan``; accented letters
#: count as letters). A name prefix with an inner capital (``VanderPlas``) is a prefix only at
#: the start of the word, where the match starts.
_GLUED_NAMES_RE: Final = re.compile(
    r"(?<![^\W\d_])(?P<head>[A-ZÀ-ÖØ-Þ][a-zß-öø-ÿ]{3,})[A-ZÀ-ÖØ-Þ][a-zß-öø-ÿ]"
)
#: Name prefixes printed with an inner capital (``VanderPlas``, ``DellaPietra``).
_INNER_CAPITAL_PREFIXES: Final = frozenset(
    {"vander", "vanden", "vande", "vonder", "della", "delle", "dalla", "dela", "fitz", "abou"}
)
#: An initial glued to a name (``A.Keith-Lucas``) or a capital glued to a name (``GHarlow``).
_GLUED_INITIAL_RE: Final = re.compile(
    r"(?<![^\W\d_])[A-Z]\.[A-Z][a-z]{2,}"  # "A.Keith-Lucas"
    r"|(?<![^\W\d_.])(?!IJ)[A-Z]{2}[a-z]{3,}"  # "GHarlow", not "IJsbrand"
)

#: A title that opens with initials or with the rest of an inverted name list.
_TITLE_INITIALS_RE: Final = re.compile(
    r"^(?:[A-Z]\.?\s+[A-Z]\.?\s"  # "K J. Playing"
    r"|[A-Z]{1,3}\s+[A-Z][\w'’-]+,\s+[A-Z]\b"  # "S DSrodecki, P"
    r")"
)
#: A title that is a name alone: a family name and initials (``Oh M-hwan``, ``Lee JH``).
_TITLE_NAME_ONLY_RE: Final = re.compile(r"^[A-Z][\w'’-]+\s+[A-Z]{1,3}(?:-[a-z]{1,6})?\.?$")
#: A name inverted after ``and`` with the family name in capitals (ISO 690: ``... and AYRAL,
#: Hakan``).
_CAPS_NAME_RE: Final = re.compile(r"\b(?:and|&)\s+[A-Z]{2,}[A-Z'’-]*,\s+[A-Z]")
#: The end of a title that is an edition or an editor note.
_EDITION_TAIL_RE: Final = re.compile(
    r"(?:\b\d{1,3}(?:st|nd|rd|th)\s+(?:ed|edn|edition)\.?|,\s*[Ee]ds?\.)\s*[.)]*$"
)
_YEAR_TAIL_RE: Final = re.compile(r",\s+(?P<y>(?:1[5-9]|20)\d\d)[a-z]?\.?$")
#: A series named at the end of the title, in brackets or after a comma (``(Electronic Systems
#: Engineering Series)``, ``, ACL-MIT Press series in natural language processing``).
_SERIES_TAIL_RE: Final = re.compile(r"(?:\([^()]*\b[Ss]eries\b[^()]*\)|,[^,]*\b[Ss]eries\b[^,]*)\s*\.?$")


def _glued(name: str) -> bool:
    for m in _GLUED_NAMES_RE.finditer(name):
        if m.group("head").casefold() not in _INNER_CAPITAL_PREFIXES:
            return True
    return _GLUED_INITIAL_RE.search(name) is not None


def _authors_glued(p: ParsedReference) -> bool:
    if p.authors is None:
        return False
    for pp in p.authors.persons:
        person = pp.person
        for part in (person.given, person.family, person.literal):
            if part and _glued(part):
                return True
    return False


def _title_fragment(title: str) -> bool:
    letters = sum(ch.isalpha() for ch in title)
    if letters < 2:
        return True
    words = title.split()
    return len(words) == 1 and len(title) <= 5 and title.islower()


#: Words that may stand inside a printed name (particles).
_PARTICLES: Final = frozenset(
    {
        *("van", "von", "de", "da", "das", "del", "della", "der", "den", "des", "di", "do"),
        *("dos", "du", "la", "le", "ten", "ter", "zu", "y", "bin", "ibn", "al", "el"),
    }
)
_NAME_WORD_RE: Final = re.compile(r"[A-Z][\w'’.-]*|[A-Z]{1,4}")
_INVERTED_NAME_RE: Final = re.compile(r"^[A-Z][\w'’-]+,\s+[A-Z][\w'’-]+\.?$")


def _name_list(title: str) -> bool:
    """Is the title a list of names (``Ka -Lun Ho, Mei-Ling Tse & Wai-Kit Lam``, ``Nadir,
    and Okan Teral``, ``Van den Brande G, Velsmeer SCAT``, ``John, Elke``): two or more
    parts joined by commas, ``and`` or ``&``, every word a capitalised word, an initial or a
    particle, no digit, a part of two or more words, and initials in it, a comma before ``and``
    or ``&`` (``X, and Y``), or three or more parts joined by commas and a final ``and``/``&``?
    A title in title case (``Sparse Lattice Embeddings and Their Calibration``) has none
    of these."""
    t = title.rstrip(" .")
    if _INVERTED_NAME_RE.match(t) is not None:
        return True
    if any(ch.isdigit() for ch in t) or ":" in t:
        return False
    joined = re.search(r"(?:,\s*|\s)(?:and|&)\s+\S+\s*\S*$", t) is not None
    parts = [p.strip() for p in re.split(r",|\s&\s|\sand\s", t) if p.strip()]
    if len(parts) < 2:
        return False
    initials = False
    multi = False
    for part in parts:
        words = part.replace("-", " - ").split()
        words = [w for w in words if w != "-"]
        if not 1 <= len(words) <= 6:
            return False
        if len(words) >= 2:
            multi = True
        for w in words:
            if w.casefold() in _PARTICLES:
                continue
            if _NAME_WORD_RE.fullmatch(w) is None:
                return False
        tokens = part.split()
        if len(tokens) >= 2 and any(re.fullmatch(r"[A-Z]{1,4}\.?|(?:[A-Z]\.){1,4}", w) for w in tokens[1:]):
            initials = True  # "Shen XS", "Van den Brande G": initials after a family name
    serial = re.search(r",\s+(?:and|&)\s", t) is not None
    return multi and (initials or serial or (joined and "," in t and len(parts) >= 3))


#: A title that is two names joined by an ampersand (``Nadir & Okan Teral``, ``Lo & Yu-lan
#: Ren``): every word capitalised, at most six words.
_AMPERSAND_NAMES_RE: Final = re.compile(
    r"[A-Z][\w'’-]*(?:\s[A-Z][\w'’-]*){0,2}\s&\s[A-Z][\w'’-]*(?:\s[A-Z][\w'’-]*){0,2}\.?"
)
#: A title that opens with a volume number and a capitalised run (``72 Journal of Qorvic
#: Studies ...``, ``10 IEEE Zelt ...``): a number, then two or more capitalised words (short
#: lower-case joining words between them), up to punctuation or the end; or a number before the
#: head word of a venue name within four capitalised words (``caps.volume_venue@2``).
_VOLUME_VENUE_RE: Final = re.compile(
    r"\d{1,4}\s+[A-Z][\w.&'’-]*(?:\s+(?:[a-z]{1,4}\s+)?[A-Z][\w.&'’-]*)+\s*(?:[,.:;(]|$)"
    r"|\d{1,4}\s+(?:[A-Z][\w.]*\s+){0,3}?(?:Journal|Proceedings|Transactions|Annals|Bulletin|Review|Letters|Quarterly|IEEE|ACM)\b"
)
#: Inside a title: a container cue ``In:`` or another year in brackets before a capitalised word
#: (``... Event-B In: Lecture Notes``, ``... clause structure (2016) The ...``).
_INNER_FIELD_RE: Final = re.compile(r"\sIn:\s|\(\d{4}[a-z]?\)\s+[A-Z]")


#: Inside a title: a quoted sentence closed, then a capitalised word (``... Model.” Security
#: and Communication Networks``): the title ran on past its closing quote.
_PAST_QUOTE_RE: Final = re.compile(r"[.?!][”’\"]\s+[A-Z]")
#: Words no title ends with: the title was cut before its last words (``... uralensis by``).
_OPEN_END_WORDS: Final = frozenset(
    {"a", "an", "the", "of", "by", "for", "with", "and", "in", "on", "to", "from", "at", "into", "via"}
)
_LAST_WORD_RE: Final = re.compile(r"([^\W\d_]+)\W*$")
_QUOTES: Final = "“”‘’\"'«»"


def _open_end(title: str) -> bool:
    m = _LAST_WORD_RE.search(title)
    return m is not None and m.group(1) in _OPEN_END_WORDS


def _quoted_nickname(p: ParsedReference, text: str) -> bool:
    """A one-word title in quotes printed right after the author list (``Oru, Talia
    “Danny.” 2018.``, ``Oru T “Danny.”``), the names not closed by a stop: a nickname, not
    the title."""
    title = p.field("title")
    if p.authors is None or title is None or title.span is None or not text:
        return False
    value = (title.value or "").strip(" .,")
    if not value or any(ch.isspace() for ch in value):
        return False
    gap = text[p.authors.end : title.span[0]]
    # the names are not closed by a stop before the quote (``Smith, John. “Preface.”`` is a
    # title of one word)
    return (
        bool(gap.strip())
        and all(ch.isspace() or ch in _QUOTES for ch in gap)
        and not text[: p.authors.end].rstrip().endswith((".", ","))
    )


#: The end of a title that may be the start of an abbreviated journal after a comma (``...,
#: Hydrol``, ``..., Water Resour``).
_ABBREVIATION_START_RE: Final = re.compile(r",\s+(?:[A-Z][a-z]+\s+){0,2}[A-Z][a-z]{1,8}$")
#: The rest of an abbreviated journal after the title, then its volume (``. Earth Syst. Sci., 21``).
_ABBREVIATION_REST_RE: Final = re.compile(r"\.\s*(?:[A-Z][\w’'-]*\.?\s+){0,5}[A-Z][\w’'-]*\.,\s*\d")


def _journal_split(p: ParsedReference, text: str) -> bool:
    """The title ends with the first word of an abbreviated journal printed after a comma, and
    the text goes on with the rest of the abbreviation and a volume (Copernicus: ``Title,
    Hydrol. Earth Syst. Sci., 21, 5293-5313, 2017.``)."""
    title = p.field("title")
    if title is None or title.span is None or not text:
        return False
    value = text[title.span[0] : title.span[1]].rstrip()
    if _ABBREVIATION_START_RE.search(value) is None:
        return False
    return _ABBREVIATION_REST_RE.match(text, title.span[0] + len(value)) is not None


def _unbalanced(title: str) -> bool:
    """A bracket opened in the title and not closed (``... nanoplasma (ArXiv``, ``(Panel: 2``):
    the title was cut inside a note."""
    return title.count("(") > title.count(")") or title.count("[") > title.count("]")


def _title_name(title: str) -> bool:
    return (
        _AMPERSAND_NAMES_RE.fullmatch(title) is not None
        or _TITLE_INITIALS_RE.match(title) is not None
        or _TITLE_NAME_ONLY_RE.match(title) is not None
        or _CAPS_NAME_RE.search(title) is not None
        or _title_fragment(title)
        or _name_list(title)
    )


def _title_tail(p: ParsedReference, title: str) -> bool:
    if _EDITION_TAIL_RE.search(title) is not None or _SERIES_TAIL_RE.search(title) is not None:
        return True
    if _unbalanced(title) or _INNER_FIELD_RE.search(title) is not None or _open_end(title):
        return True
    if _PAST_QUOTE_RE.search(title) is not None:
        return True
    m = _YEAR_TAIL_RE.search(title)
    year = (p.value("year") or "")[:4]
    return m is not None and bool(year) and m.group("y") == year


#: Words that may stand between the author list and the title (``(Ed.)``, ``et al.``, ``n.d.``).
_GAP_WORDS: Final = frozenset({"ed", "eds", "editor", "editors", "et", "al", "and", "n", "d", "in", "press"})
_GAP_WORD_RE: Final = re.compile(r"[^\W\d_]{2,}")


def _words_after_names(p: ParsedReference, text: str) -> bool:
    """Words left unread between the end of the author list and the title (``Saeed, Ali Q.,
    Siti Norul Huda Sheikh Abdullah, ... 2023. Title``): the list was cut short."""
    title = p.field("title")
    if p.authors is None or title is None or title.span is None:
        return False
    gap = text[p.authors.end : title.span[0]]
    year = p.field("year")
    if year is not None and year.span is not None and p.authors.end <= year.span[0] < title.span[0]:
        gap = text[p.authors.end : year.span[0]] + " " + text[year.span[1] : title.span[0]]
    return any(w.casefold() not in _GAP_WORDS for w in _GAP_WORD_RE.findall(gap))


#: A line that looks like a page header or footer: a page number alone, ``Page 5 of 23``, or a
#: short line that opens or ends with a page number (``REFERENCES 17``, ``18 Journal of Example
#: Studies``, ``A. Author et al. / Example Review 10``).
_PAGE_LINE_RE: Final = re.compile(
    r"\d{1,4}|(?:[Pp]age|p\.)\s*\d{1,4}(?:\s+(?:of|/)\s+\d{1,4})?"
    r"|\d{1,4}\s+[A-Z][^\d]{2,60}|[^\d]{2,60}[A-Za-z.]\s+\d{1,4}"
)
_HEADER_MAX_WORDS: Final = 8
_HEADER_SHARE: Final = 0.6


def running_header_line(lines: Sequence[str]) -> bool:
    """Does a line inside a reference of several lines (not its first or last line) look like a
    page header or footer copied with the text (:data:`_PAGE_LINE_RE`), and is it clearly
    shorter than the longest line of the reference? Then words of the header may have been read
    as part of the title (``A Review on REFERENCES 17 Polymeric Hydrogel ...``)."""
    if len(lines) < 3:
        return False
    longest = max(len(x.strip()) for x in lines)
    for line in lines[1:-1]:
        t = line.strip()
        if not t or len(t.split()) > _HEADER_MAX_WORDS or len(t) > _HEADER_SHARE * longest:
            continue
        if any(ch in t for ch in ',;:()[]"“”') or "http" in t:
            continue
        if _PAGE_LINE_RE.fullmatch(t) is not None:
            return True
    return False


#: A line a PDF viewer copies with the text of a page: a download banner (``Downloaded from
#: <address> by guest on 12 May 2021``, ``... Terms and Conditions ...``).
_BANNER_LINE_RE: Final = re.compile(
    r"\s*(?:Downloaded\s+from\b|.*\bby\s+guest\s+on\b|.*\bTerms\s+and\s+Conditions\b)", re.IGNORECASE
)
#: A line that holds only a DOI or a DOI link.
_LONE_DOI_LINE_RE: Final = re.compile(
    r"\s*(?:https?://(?:dx\.)?doi\.org/|doi:\s*|DOI:?\s*)?10\.[0-9]{4,9}/\S+\s*", re.IGNORECASE
)


#: A running head or a page number line of a PDF page: ``REFERENCES 33``, ``Page 25 of 35``, a
#: bare page number, ``40 Journal of Example Studies`` (a number and words with no punctuation),
#: ``A. Author et al. / Example Review 12``.
_RUNNING_HEAD_RE: Final = re.compile(
    r"\s*(?:(?:REFERENCES|References|Bibliography|BIBLIOGRAPHY)\s+[0-9]{1,4}"
    r"|Page\s+[0-9]{1,4}\s+of\s+[0-9]{1,4}"
    r"|[0-9]{1,4}"
    r"|[0-9]{1,4}\s+[A-Z][A-Za-z]+(?:\s+[A-Za-z]+){1,6}"
    r"|[^/]{2,60}\s/\s[A-Z][A-Za-z ]{2,40}\s[0-9]{1,4})\s*"
)


def page_furniture_line(lines: Sequence[str]) -> bool:
    """Does a reference hold a line of page furniture copied from a PDF: a download banner on
    any of its lines, a line holding only a DOI with more of the reference after it (a page
    footer printed between two lines of the reference), or a running head or page number line
    after its first line (:data:`_RUNNING_HEAD_RE`)? The DOI of such a line is the citing
    article's, not the reference's (any style)."""
    for i, line in enumerate(lines):
        if _BANNER_LINE_RE.match(line) is not None:
            return True
        if 0 < i < len(lines) - 1 and _LONE_DOI_LINE_RE.fullmatch(line) is not None:
            return True
        if i > 0 and len(lines) > 1 and _RUNNING_HEAD_RE.fullmatch(line) is not None:
            # ``caps.running_head@1``: a running head or page number copied between two lines of
            # the reference (or after its last line)
            return True
    return False


#: A reference opening with a name in the compact form ``Family INITIALS`` then a comma, a
#: stop or a space (``Grano T.``, ``van Puffelen E,``, ``Cassidy J (1994)``).
_COMPACT_NAME_RE: Final = re.compile(
    r"(?P<family>(?:[a-z]{1,4}\s){0,2}[A-Z][\w'’-]*(?:\s[A-Z][\w'’-]*){0,2})\s[A-Z]{1,3}(?:-[A-Z]{1,2})?(?:[,.](?:\s|$)|\s)"
)
#: A title that opens with a compact name, then a comma or a stop.
_COMPACT_TITLE_RE: Final = re.compile(
    r"(?:[a-z]{1,4}\s){0,2}[A-Z][\w'’-]*(?:\s(?:[a-z]{1,4}\s)?[A-Z][\w'’-]*){0,2}\s[A-Z]{1,3}(?:-[A-Z]{1,2})?[,.]\s"
)
#: Share of the references that must open with a compact name for the list to have that form.
_COMPACT_SHARE: Final = 0.6
_COMPACT_MIN_REFERENCES: Final = 5


def _fold(text: str) -> str:
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def name_form_outliers(texts: Sequence[str], parsed: Sequence[ParsedReference]) -> list[bool]:
    """For a list in which most references (:data:`_COMPACT_SHARE`, at least
    :data:`_COMPACT_MIN_REFERENCES`) open with a compact name ``Family INITIALS`` and are read
    with that family name first: which references open with such a name too but are read with
    another first family name (``Grano T. Control, temporal ...`` read as the name ``Control,
    Grano T.``)? Their author list and title boundary are a guess of the grammar.
    All ``False`` for a list without that form."""
    compact: list[bool] = []
    opens: list[bool] = []
    for text, p in zip(texts, parsed, strict=True):
        family = ""
        if p.authors is not None and p.authors.persons:
            person = p.authors.persons[0].person
            family = _fold(" ".join(x for x in (person.von, person.family) if x))
        m = _COMPACT_NAME_RE.match(text)
        printed = _fold(m.group("family")) if m is not None else ""
        compact.append(bool(printed) and family == printed)
        # a particle printed after the initials (``Silva MC da``) is read into the family name
        same = not printed or not family or printed in family or family in printed
        # the title opens with a compact name and a comma or a stop: the author list was cut
        # short (``Van den Brande G, Velsmeer SCAT. Early versus late ...``)
        title = p.value("title") or ""
        named = _COMPACT_TITLE_RE.match(title) is not None
        opens.append(same and not named)
    if len(compact) < _COMPACT_MIN_REFERENCES or sum(compact) < _COMPACT_SHARE * len(compact):
        return [False] * len(compact)
    return [not o for o in opens]


def author_year_checks(
    parsed: ParsedReference, text: str = "", split_reasons: Iterable[str] = ()
) -> list[tuple[str, Mapping[str, Confidence]]]:
    """The checks of the module docstring that apply to ``parsed`` (an author-year reading):
    ``(reason, {field: highest confidence})`` pairs."""
    if parsed.family != "author-year":
        return []
    out: list[tuple[str, Mapping[str, Confidence]]] = []
    names = dict.fromkeys(_NAME_FIELDS, _M)
    if _authors_glued(parsed) or (text and _words_after_names(parsed, text)):
        out.append(("author_list_shape_irregular", names))
    title = (parsed.value("title") or "").strip()
    reasons = set(split_reasons)
    if title and RUNNING_HEADER_REASON in reasons:
        out.append((RUNNING_HEADER_REASON, {"title": _L}))
    if NAME_FORM_REASON in reasons:
        out.append((NAME_FORM_REASON, {"title": _L, **names}))
    if title:
        if _title_name(title) or _quoted_nickname(parsed, text):
            out.append(("title_starts_with_name", {"title": _L, **names}))
        if _VOLUME_VENUE_RE.match(title) is not None:
            out.append(("title_contains_venue", {"title": _L}))
        if _title_tail(parsed, title) or _journal_split(parsed, text):
            out.append(("title_tail_ambiguous", {"title": _M}))
    return out
