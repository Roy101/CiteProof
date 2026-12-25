# Typographic quotes and dashes are the subject matter of this module.
# ruff: noqa: RUF001
"""Splitting a plain-text reference list into references.

The PDF splitter works on positioned lines; a pasted list has only text, so it has its own
splitter. Strategies are tried in a fixed order and the first one that accepts the WHOLE list
wins; every reference records the strategy as a reason code. A strategy accepts only when the
text leaves no doubt, so an unusual list falls through to the next strategy and finally to
``segmentation_failed`` (every candidate is then unreadable: reported, never looked up, never
accused). Nothing is guessed.

Strategies (accepted when ...; reason code):

* **S1 printed numbers** ``[n]`` ``(n)`` ``n.`` ``n)``: the lines that start with a marker of
  the first marker's form number ``k, k+1, ...`` (at least two), the list starts with one, and
  no other line starts with such a marker numbered inside that range;
  ``entry_split_by_number``.
* **S2 document paragraphs** (``.docx``, ``.odt``): the list comes from a document; one
  paragraph is one reference; ``entry_split_by_paragraph``.
* **S3 blank lines**: three or more blocks separated by blank lines, and every block passes the
  entry shape test; ``entry_split_by_blank_line``.
* **S4 indents**: the lines have two or more indent widths and every reference is one line at
  the smallest indent followed by its indented lines (a hanging indent) or one indented line
  followed by lines at the smallest indent (a first-line indent); no continuation line comes
  after a blank line, and every reference passes the entry shape test;
  ``entry_split_by_indent``. A reference whose indented part is itself a complete one-line
  reference that opens like one (an indent typed by accident) gets a MEDIUM boundary and
  ``entry_boundary_uncertain``.
* **S5 one reference per line**: every line passes the entry shape test, opens like a
  reference (a capital letter, a digit, a quote or bracket, or a lower-case name particle such
  as ``van`` or ``de``) and ends closed (a full stop, a closing bracket or quote, or an
  identifier or URL; never ``,`` ``;`` ``:`` ``&`` ``and`` or a hyphen);
  ``entry_split_by_line``.
* **S6 openings** (a hard-wrapped list, flush left, as copied from a PDF or a web page): the
  list's opening kind is the one most lines after a reference end open with (at least two):
  an inverted name (``Family, X.``, ``Family, Given``, ``van der Berg, A.``), a compact name
  (``Family XY,``, ``Family X-Y (2007)``) or a name with initials first (``X. Family,``); an
  author that is not a person name is also accepted by the year in brackets (author-date) or
  the quoted title (IEEE) after it. A list in which most such lines are names, a full stop and
  the year (``J Bowlby. 1973.``, ``Kaiming He and Jian Sun. 2016.``: ACM) has the kind "names
  then year", whatever the form of the names. A line starts a reference when it opens like
  that and the line before it can end a reference (a full stop, a closing bracket or quote, a
  digit, an identifier or URL; not an open ending and not a lone initial such as ``Ramos,
  L.``) or every line of the list is shaped like a reference (one per line without full
  stops). In a list of compact names, compact names followed by the year in brackets
  (``Kingma DP, Ba J (2015)``: Springer, which prints no final stop) start a reference after
  any line that does not leave the names open (a comma, ``and``, a hyphen or an initial). A
  single name of four or more letters opens a reference only when its line is a whole
  reference on its own (``Oksvik. Harbour Lights: Translating Coastal Cinema. 2007.``). When
  every line of the list is shaped like a reference, a line that starts with a capital after a
  line that ends with a DOI starts a reference (``split.line_after_doi@1``). Accepted when
  at least two references result and at most one in ten fails the entry shape test. Every
  boundary is MEDIUM with ``entry_boundary_uncertain``; ``entry_split_by_opening``. A
  reference is :attr:`Segment.confirmable` when its last line can end a reference and none of
  its later lines opens like any reference (:func:`_opens_any`); the reader raises such a
  boundary to HIGH only when the neighbours confirm it too
  (:func:`citeproof.formats.reflist.read_reference_list`).
* **none of these**: the blocks between blank lines (one per line when there are no blank
  lines) become unreadable candidates; ``segmentation_failed``. A list that is one blob is
  never one reference: the gate's merged-entry detector runs on every reference, whatever
  the strategy (:func:`citeproof.formats.reflist.gate.merged_suspected`).

Doubts on the text of a reference (recorded by the reader): a line break that looks like a
cut inside a word, a number or a link (:func:`break_inside_word`, ``line_break_inside_word``)
and a reference that ends inside its DOI (:func:`cut_short`, ``identifier_cut_short``). Both
make the identity fields unreliable, so the reference is never accused.

**Entry shape test** (:func:`shape_problem`): 25 to 1200 characters, at least four words, and a
year (1500-2100, ``n.d.``, ``in press``, ``forthcoming``) or an identifier (DOI, arXiv id,
PMID, ISBN, URL). A label glued to the text (``[1]R. Smith``, ``1.Appan``) is accepted and
recorded as ``glued_label``.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from citeproof.core.refparse.join import WordList
from citeproof.formats.reflist.normalize import SourceLine
from citeproof.model.enums import Confidence

__all__ = [
    "MAX_ENTRY_CHARS",
    "MIN_ENTRY_CHARS",
    "Segment",
    "Segmentation",
    "break_inside_word",
    "complete_reference",
    "cut_short",
    "has_identifier",
    "has_year",
    "holds_two_references",
    "is_inner_label",
    "opens_like_reference",
    "shape_problem",
    "split_list",
]

MIN_ENTRY_CHARS: Final = 25
MAX_ENTRY_CHARS: Final = 1200
_MIN_WORDS: Final = 4

_YEAR_RE: Final = re.compile(
    r"(?<![0-9])(?:1[5-9][0-9][0-9]|20[0-9][0-9]|2100)(?![0-9])|\bn\.\s?d\.|\bin press\b|\bforthcoming\b",
    re.IGNORECASE,
)
_IDENTIFIER_RE: Final = re.compile(
    r"\b10\.[0-9]{4,9}/\S"
    r"|\barXiv:\s*(?:[0-9]{4}\.[0-9]{4,5}|[a-z\-]+(?:\.[A-Z]{2})?/[0-9]{7})"
    r"|\bPMID:?\s*[0-9]{4,9}\b"
    r"|\bISBN(?:-1[03])?:?\s*[0-9][0-9\- ]{8,16}[0-9Xx]"
    r"|https?://\S|\bwww\.\S",
    re.IGNORECASE,
)
_WORD_RE: Final = re.compile(r"[^\W\d_]{2,}")
#: A line that ends like this continues on the next line.
_OPEN_END_RE: Final = re.compile(r"(?:[,;:&]|\band|[-‐­])$")
#: How a line of a one-per-line list ends: a full stop, a closing bracket or quote, or an
#: identifier (``https://doi.org/...``, a bare DOI, a URL).
_CLOSED_END_RE: Final = re.compile(
    r"(?:[.)\]\"”’'?!]|(?:https?://|doi:\s*|10\.[0-9]{4,9}/)\S{1,300})$", re.IGNORECASE
)
#: End-of-line patterns are matched against the last characters of a line only, so a long run
#: without spaces is never rescanned from every position.
_LINE_END_WINDOW: Final = 400
#: How a reference opens: a capital letter, a digit, a quote or bracket, or a lower-case name
#: particle (``van``, ``de``, ...).
_OPENING_RE: Final = re.compile(
    r"^(?:[^\W\d_](?<=[^a-z])|[0-9\"“‘'\[(]|(?:van|von|de|da|del|della|der|di|du|la|le|ten|ter)\b"
    r"|(?:[—―]{2,}|[–-]{3,}|_{3,})[.,])",
)
#: The repeated-author mark of a sorted bibliography (``———. 2016. Title``, ``---.``, ``___.``):
#: a new reference by the authors of the one before (``split.repeated_authors@1``).
_REPEATED_AUTHORS_RE: Final = re.compile(r"^(?:[—―]{2,}|[–-]{3,}|_{3,})[.,]\s")

#: Printed reference numbers at the start of a line: ``[12]``, ``(12)``, ``12.``, ``12)``.
_MARKER_RE: Final = re.compile(
    r"^(?:\[(?P<bracket>[0-9]{1,4})\]|\((?P<paren>[0-9]{1,4})\)|(?P<dot>[0-9]{1,4})\.|(?P<rparen>[0-9]{1,4})\))"
    r"(?P<glued>(?=[^\s0-9.,;:)\]\-]))?"
)
_FORM_TEMPLATE: Final = {"bracket": "[{}]", "paren": "({})", "dot": "{}.", "rparen": "{})"}


@dataclass(frozen=True, slots=True)
class Segment:
    """One reference candidate: its non-blank ``lines``, its printed ``label`` (S1 only) with
    the label's length in the first line (``label_end``), the boundary confidence and the
    split reasons."""

    lines: tuple[SourceLine, ...]
    boundary: Confidence
    reasons: tuple[str, ...]
    label: str | None = None
    label_end: int = 0
    confirmable: bool = False

    @property
    def body_lines(self) -> tuple[str, ...]:
        """The texts of the lines with the label removed from the first one."""
        first = self.lines[0].text[self.label_end :].lstrip()
        return (first, *(ln.text for ln in self.lines[1:]))


@dataclass(frozen=True, slots=True)
class Segmentation:
    strategy: str
    segments: tuple[Segment, ...]


def has_year(text: str) -> bool:
    """True when ``text`` holds a year (1500-2100), ``n.d.``, ``in press`` or ``forthcoming``."""
    return _YEAR_RE.search(text) is not None


#: Identifiers and URLs, removed before looking for a year (a DOI often holds one).
_IDENTIFIER_TOKEN_RE: Final = re.compile(
    r"(?:https?://|doi:\s*|www\.|10\.[0-9]{4,9}/)\S{0,300}", re.IGNORECASE
)
#: A reference number in front of an opening inside a reference or a line (``[3]``, ``(3)``,
#: ``3.``, a sub-number ``2.1`` or ``2a``, a letter ``a)``).
_INNER_LABEL_RE: Final = re.compile(
    r"^(?:\[[0-9]{1,4}\]|\([0-9]{1,4}\)|[0-9]{1,4}(?:\.[0-9]{1,3})*[.)]?|[0-9]{1,4}[a-z][.)]?|[a-z][.)])$"
)


def is_inner_label(token: str) -> bool:
    """Is ``token`` a reference number (``[3]``, ``3.``, ``2.1``, ``2a``, ``a)``)?"""
    return _INNER_LABEL_RE.match(token) is not None


#: A printed year, ``n.d.`` written in lower case (``N. D.`` are initials), ``in press``.
_COMPLETE_YEAR_RE: Final = re.compile(
    r"(?<![0-9])(?:1[5-9][0-9][0-9]|20[0-9][0-9]|2100)(?![0-9])|\bn\.\s?d\.|\b[Ii]n press\b"
)


def complete_reference(text: str) -> bool:
    """Does ``text`` hold a whole reference: the entry shape and a year outside its identifiers?"""
    return (
        shape_problem(text) is None
        and _COMPLETE_YEAR_RE.search(_IDENTIFIER_TOKEN_RE.sub(" ", text)) is not None
    )


def has_identifier(text: str) -> bool:
    """True when ``text`` holds a DOI, arXiv id, PMID, ISBN or URL."""
    return _IDENTIFIER_RE.search(text) is not None


def shape_problem(text: str) -> str | None:
    """The reason code why ``text`` does not look like one reference, or None (module docstring)."""
    t = " ".join(text.split())
    if len(t) < MIN_ENTRY_CHARS or len(_WORD_RE.findall(t)) < _MIN_WORDS:
        return "entry_too_short"
    if len(t) > MAX_ENTRY_CHARS:
        return "entry_too_long"
    if _YEAR_RE.search(t) is None and not has_identifier(t):
        return "no_year_no_identifier"
    return None


def _blocks(lines: Sequence[SourceLine]) -> list[list[SourceLine]]:
    """Runs of non-blank lines between blank lines."""
    out: list[list[SourceLine]] = []
    current: list[SourceLine] = []
    for ln in lines:
        if ln.blank:
            if current:
                out.append(current)
                current = []
        else:
            current.append(ln)
    if current:
        out.append(current)
    return out


def _marker(text: str) -> tuple[str, int, int, bool] | None:
    """(form, number, label length, glued) of a printed reference number at the start of ``text``."""
    m = _MARKER_RE.match(text)
    if m is None:
        return None
    for form in ("bracket", "paren", "dot", "rparen"):
        value = m.group(form)
        if value is not None:
            glued = m.group("glued") is not None
            nxt = text[m.end() : m.end() + 1]
            if not nxt or (not glued and not nxt.isspace()):
                return None  # a label alone on its line, or "1.5"
            if form in ("dot", "rparen") and glued and not nxt.isupper():
                return None  # "2)x": not a label
            return form, int(value), m.end(), glued
    return None  # pragma: no cover - one group always matches


def _by_number(lines: Sequence[SourceLine]) -> list[Segment] | None:
    """S1 (module docstring)."""
    content = [ln for ln in lines if not ln.blank]
    if not content:
        return None
    head = _marker(content[0].text)
    if head is None:
        return None
    form, first, _, _ = head
    expected = first
    starts: list[tuple[int, int, bool]] = []  # (index in content, label length, glued)
    for i, ln in enumerate(content):
        mk = _marker(ln.text)
        if mk is None or mk[0] != form:
            continue
        if mk[1] == expected:
            starts.append((i, mk[2], mk[3]))
            expected += 1
    count = len(starts)
    if count < 2:
        return None
    started = {i for i, _, _ in starts}
    for i, ln in enumerate(content):
        mk = _marker(ln.text)
        if i not in started and mk is not None and mk[0] == form and first <= mk[1] < first + 2 * count:
            return None  # a number of the sequence where no reference starts: not certain
    segments: list[Segment] = []
    for n, (i, label_len, glued) in enumerate(starts):
        end = starts[n + 1][0] if n + 1 < count else len(content)
        reasons = ("entry_split_by_number", "glued_label") if glued else ("entry_split_by_number",)
        label = _FORM_TEMPLATE[form].format(first + n)
        segment = Segment(tuple(content[i:end]), Confidence.HIGH, reasons, label, label_len)
        if holds_two_references(segment.body_lines):
            segment = dataclasses.replace(
                segment, boundary=Confidence.MEDIUM, reasons=("entry_boundary_uncertain", *reasons)
            )
        segments.append(segment)
    return segments


def holds_two_references(lines: Sequence[str]) -> bool:
    """Does a later line of a reference start another whole reference? True when the line
    (after a reference number such as ``2.1`` or ``a)``, if any) opens like a reference of any
    style, the line before it can end a reference, and the lines before it and the lines from it
    on each hold a whole reference (:func:`complete_reference`): a line that lost its number, or
    a missing blank line. Such a reference is given a MEDIUM boundary with
    ``entry_boundary_uncertain`` (S1, S3), so it is never read as one reference."""
    texts = [ln.strip() for ln in lines]
    for k in range(1, len(texts)):
        head = texts[k]
        first, _, after = head.partition(" ")
        if is_inner_label(first) and after:
            head = after.lstrip()
        if not head or not opens_like_reference(head) or not _ends_reference(texts[k - 1]):
            continue
        if complete_reference(" ".join(texts[:k])) and complete_reference(" ".join(texts[k:])):
            return True
    return False


def _open_ended(text: str) -> bool:
    return _OPEN_END_RE.search(text.rstrip()) is not None


def _one_line_reference(text: str) -> bool:
    """S5: the line passes the shape test, opens like a reference and ends closed."""
    t = text.strip()
    return (
        shape_problem(t) is None
        and not _open_ended(t)
        and _CLOSED_END_RE.search(t[-_LINE_END_WINDOW:]) is not None
        and _OPENING_RE.match(t) is not None
    )


# -- S4 hanging indent ------------------------------------------------------------------------


def _by_indent(lines: Sequence[SourceLine]) -> list[Segment] | None:
    """S4 (module docstring): a hanging indent (openings flush, continuation lines indented) or
    a first-line indent (openings indented, continuation lines flush)."""
    content = [ln for ln in lines if not ln.blank]
    indents = {ln.indent for ln in content}
    if len(indents) < 2:
        return None
    low = min(indents)
    hanging = content[0].indent == low
    groups: list[list[SourceLine]] = []
    previous_blank = True
    for ln in lines:
        if ln.blank:
            previous_blank = True
            continue
        opens = (ln.indent == low) if hanging else (ln.indent > low)
        if opens or previous_blank:
            if not opens:
                return None  # a continuation line after a blank line: no head
            groups.append([ln])
        else:
            groups.append([*groups.pop(), ln])
        previous_blank = False
    if len(groups) < 2 or all(len(g) == 1 for g in groups):
        return None
    if any(shape_problem(" ".join(ln.text for ln in g)) is not None for g in groups):
        return None
    segments: list[Segment] = []
    for g in groups:
        doubt = any(
            _one_line_reference(" ".join(ln.text for ln in g[:k]))
            and _one_line_reference(" ".join(ln.text for ln in g[k:]))
            and _opens_any(g[k].text)
            for k in range(1, len(g))
        )
        if doubt:  # an indented line that could open a reference of its own
            segments.append(
                Segment(tuple(g), Confidence.MEDIUM, ("entry_boundary_uncertain", "entry_split_by_indent"))
            )
        else:
            segments.append(Segment(tuple(g), Confidence.HIGH, ("entry_split_by_indent",)))
    return segments


# -- S6 opening rule ---------------------------------------------------------------------------

#: A capitalised name, hyphenated parts included (``Smith-Jones``). The parts are matched
#: atomically, so a long run such as ``A-A-A-...`` cannot be split among several names in every
#: possible way (no catastrophic backtracking).
_NAME: Final = r"(?:[A-Z\u00c0-\u024f](?=[\w'\u2019\-])(?>[\w'\u2019]*(?:-[\w'\u2019]+)*)(?<=[\w'])|[A-Z]')"
_PARTICLE: Final = r"(?:(?:van|von|de|da|del|della|der|den|di|du|la|le|ten|ter|dos|das|al|el)\s+)"
_INITIAL: Final = r"[A-Z\u00c0-\u024f]\.(?:\s?-?[A-Z\u00c0-\u024f]\.)*"
#: ``Family, X.`` / ``Family, Given`` / ``van der Berg, A.`` (inverted name: APA, Harvard,
#: Chicago, MLA, Elsevier).
_OPEN_INVERTED: Final = re.compile(
    rf"^{_PARTICLE}*{_NAME}(?:[ \-]{_PARTICLE}*{_NAME}){{0,2}},\s"
    rf"(?:{_INITIAL}|[A-Z\u00c0-\u024f][a-z\u00df-\u024f]+\b|et al\.)"
)
#: Initials printed without full stops after a family name (``XY``, ``É``, ``X-Y``), with a
#: name particle printed after them (``Figueiredo VLF de``).
_COMPACT_INITIALS: Final = (
    r"[A-Z\u00c0-\u00de]{1,4}(?:-[A-Za-z]{1,2})?(?: (?:de|da|do|dos|das|van|von|der|den|di|du|la|le))?"
)
#: ``Family XY,`` / ``Family XY.`` / ``Family X-Y (2007)`` (Vancouver, Springer).
_OPEN_COMPACT: Final = re.compile(
    rf"^{_PARTICLE}*{_NAME}(?: {_PARTICLE}*{_NAME}){{0,2}} {_COMPACT_INITIALS}(?:[,.;:]|\s\(|\s[0-9])"
)
#: :data:`_OPEN_COMPACT` as the opening of a list (S6): not a journal name followed by its year
#: or volume (``Physical Review C. 2018;97(3)``, ``Physical Review C 97``), and also after an
#: organisation printed before the persons (``Atlas Collaboration, Aad G, Abbott B``).
_OPEN_COMPACT_LIST: Final = re.compile(
    rf"^(?:{_NAME}(?: {_NAME}){{0,3}},\s(?={_NAME} {_COMPACT_INITIALS},))?"
    rf"{_PARTICLE}*{_NAME}(?: {_PARTICLE}*{_NAME}){{0,2}} {_COMPACT_INITIALS}(?:[,.;:](?!\s*[0-9])|\s\()"
)
#: ``X. Family,`` / ``X. Y. Family and`` (given name first: IEEE, ACM without labels).
_OPEN_GIVEN_FIRST: Final = re.compile(
    rf"^{_INITIAL}\s?{_PARTICLE}*{_NAME}(?: {_NAME})?(?:,|\s(?:and|&)\s|\.)"
)
_YEAR: Final = r"(?:1[5-9][0-9][0-9]|20[0-9][0-9])[a-z]?"
#: Names ended by a full stop and followed by the year and a full stop, on the line that opens
#: the reference (ACM: ``Lisa Beck, Franco Flandoli, and Mario Maurelli. 2014.``, ``J Bowlby.
#: 1973.``, ``Caelen Teger da Silva. 2019.``). The words are bounded, so a long line of
#: capitalised words is scanned in linear time.
_OPEN_ACM_YEAR: Final = re.compile(
    rf"^(?!In\s)(?:{_PARTICLE}?[A-Z\u00c0-\u024f][\w'\u2019\-]*\.?,?\s(?:(?:and|&)\s)?){{2,30}}"
    rf"(?:et al\.,?\s)?(?<=[\w.]\.\s){_YEAR}\.(?:\s|$)"
)
#: Compact names followed by the year in brackets on the line that opens the reference
#: (Springer: ``Vera S, Biggs N, Mcneil O, et al (2017) Bloom filter``).
_OPEN_COMPACT_YEAR: Final = re.compile(
    rf"^(?:{_PARTICLE}*{_NAME}(?: {_PARTICLE}*{_NAME}){{0,2}} {_COMPACT_INITIALS},\s){{0,12}}"
    rf"{_PARTICLE}*{_NAME}(?: {_PARTICLE}*{_NAME}){{0,2}} {_COMPACT_INITIALS}(?:,? et al\.?)?"
    rf"\s\(\s?{_YEAR}\s?\)(?:\s|$)"
)
#: One name alone as the author of a whole one-line reference (``Oksvik. Harbour Lights:
#: Translating Coastal Cinema. 2007.``, ``Adjaye, The Ninth Tide. 2010.``): a word of four or
#: more letters that is not an abbreviation of a venue, then the title.
_OPEN_SINGLE_NAME: Final = re.compile(
    r"^(?P<w>[A-Z\u00c0-\u00de][a-z\u00df-\u024f'\u2019\-]{3,})[.,]\s"
    # then the title (not another abbreviated word: "Bras. Contemp., no. 47") or the year
    r"(?:(?![A-Z][a-z]{0,8}\.)[A-Z\u00c0-\u00de\"\u201c\u2018]"
    rf"|\(?{_YEAR}\)?[.,]\s)"
)
#: Initials printed without full stops before the family name (ACM: ``A L Corwin,``, ``G
#: Dimitri, D Giacco``, ``Ashley M Groh, R M Pasco Fearon``).
_OPEN_BARE_INITIALS: Final = re.compile(
    rf"^(?:{_NAME}\s)?(?:[A-Z\u00c0-\u00de]\s){{1,3}}{_PARTICLE}*{_NAME}(?: {_NAME})?(?:,\s|\s(?:and|&)\s)"
)
#: A given name, initials and the family name (ACM: ``Jeffrey C. Wolf,``, ``Kelli C. A. S.
#: Smythe,``).
_OPEN_GIVEN_INITIALS: Final = re.compile(
    rf"^{_NAME}\s{_INITIAL}\s{_PARTICLE}*{_NAME}(?: {_NAME})?(?:,\s|\s(?:and|&)\s)"
)
#: Venue words printed abbreviated or in full at the start of a wrapped line (``Conf. Machine
#: Learning ...``, ``Comput. Linguist. ...``): never a name alone.
_VENUE_WORDS: Final = frozenset(
    """
    acad adv anal ann annu appl artif assoc autom biol bull chem chim clin commun comput conf
    control curr data dept ecol econ electron eng environ europ exp front gen geophys hist inform
    intell interact internat intl invest journal lett mach manag mater math mech med meth methods
    microbiol model molec natl netw neurosci oper optim pharm phil phys physiol polit proc
    proceedings process psychol publ quart radiol report res resour review rheum robot sociol softw
    stat struct stud surg syst tech technol theor theory trans univ vision zool
    """.split()  # noqa: SIM905
)
#: Openings are matched against the first characters of a line only.
_OPENING_WINDOW: Final = 256
_OPENINGS: Final = (
    ("inverted", _OPEN_INVERTED),
    ("compact", _OPEN_COMPACT_LIST),
    ("given_first", _OPEN_GIVEN_FIRST),
    ("names_year", _OPEN_ACM_YEAR),
)
#: Openings of authors that are not written as person names (``World Health Organization
#: (2020)``, ``Adjaye. (2010)``, ``Atlas Collaboration et al., "Title``), accepted only in a
#: list whose other openings are of the given kind: the year in brackets of an author-date
#: style, the quoted title of IEEE.
_YEAR_HEAD_NAME: Final = (
    r"^(?!In\s)[A-Z\u00c0-\u024f][\w\u00c0-\u024f'\u2019\-]+(?=[\s,.])[^()\u201c\u201d\"0-9;:]{0,150}?"
)
_OPEN_YEAR_HEAD: Final = re.compile(
    rf"{_YEAR_HEAD_NAME}(?:[\s.]\(\s*(?:1[5-9][0-9][0-9]|20[0-9][0-9])[a-z]?\s*\)"
    r"|[.,]\s(?:1[5-9][0-9][0-9]|20[0-9][0-9])[a-z]?\.(?=\s*\S))"
    # a year that ends the line follows a sentence (the title): "Holmberg Anders. The Syntax
    # of Yes and No. 2016."; a place and a year alone end a reference ("University of Girona,
    # Spain, 2008.", the school of a thesis)
    rf"|{_YEAR_HEAD_NAME}\.\s[A-Z\u00c0-\u024f][^()\u201c\u201d\"0-9;:]{{0,150}}?"
    r"[.,]\s(?:1[5-9][0-9][0-9]|20[0-9][0-9])[a-z]?\.\s*$"
)
#: An organisation as the author, then a quoted title (MLA, Chicago notes: ``Deutsche
#: Gesellschaft für Psychiatrie und Psychotherapie. “Respect for``).
_OPEN_ORGANISATION_QUOTE: Final = re.compile(
    r"^(?!In\s)[A-Z\u00c0-\u024f][\w\u00c0-\u024f'\u2019\-]+(?:\s[\w\u00c0-\u024f'\u2019\-]+){1,9}\.\s[\u201c\"]"
)
_OPEN_QUOTE_HEAD: Final = re.compile(r"^[A-Z\u00c0-\u024f][^,\u201c\u201d\"]{0,80},\s[\u201c\"]")
#: A run of name-like words followed by a year (``J Bowlby. 1969.``, ``Smith J and Lee K (2001)``):
#: used only to doubt a boundary, never to make one.
_OPEN_NAMES_YEAR: Final = re.compile(
    r"^(?:[A-Z\u00c0-\u024f][\w'\u2019\-]*\.?,?\s(?:(?:and|&)\s)?){1,8}(?:et al\.,?\s)?"
    r"(?:\(\s?(?:1[5-9][0-9][0-9]|20[0-9][0-9])|(?:1[5-9][0-9][0-9]|20[0-9][0-9])[a-z]?[.,])"
)
_ALSO_OPENS: Final[dict[str, tuple[re.Pattern[str], ...]]] = {
    "inverted": (_OPEN_YEAR_HEAD, _OPEN_ACM_YEAR, _OPEN_ORGANISATION_QUOTE),
    "compact": (_OPEN_YEAR_HEAD, _OPEN_ACM_YEAR),
    "given_first": (_OPEN_QUOTE_HEAD, _OPEN_ACM_YEAR),
    # ACM without numbers: names given first, initials or written out ("Lisa Beck, Franco")
    "names_year": (
        _OPEN_GIVEN_FIRST,
        _OPEN_INVERTED,
        _OPEN_BARE_INITIALS,
        _OPEN_GIVEN_INITIALS,
        _OPEN_YEAR_HEAD,
    ),
}
#: Openings that carry the year of the reference on the line that opens it, so they start a
#: reference after any line that does not leave a name list open (a style without a final full
#: stop, Springer: ``... Hogarth, London`` then ``Vera S, Biggs N, ... (2017) Bloom ...``).
_STRONG_OPENS: Final[dict[str, tuple[re.Pattern[str], ...]]] = {
    "inverted": (),
    "compact": (_OPEN_COMPACT_YEAR,),
    "given_first": (),
    "names_year": (),
}
#: How a line ends when the name list or the sentence goes on on the next line: a comma, a
#: semicolon, ``&``, ``and`` or a hyphen (a colon may end a reference: ``First Monday 2:``).
_NAMES_GO_ON_RE: Final = re.compile(r"(?:[,;&]|\band|[-\u2010\u00ad])$")
#: How a line that ends a reference ends: a full stop, a closing bracket or quote, a page or
#: volume number, or an identifier or URL.
_TERMINAL_END_RE: Final = re.compile(
    r"(?:[.)\]\"\u201d\u2019'?!0-9]|(?:https?://|doi:\s*|10\.[0-9]{4,9}/)\S{1,300})$", re.IGNORECASE
)


#: A line that ends with an initial (``... Ramos, L.``, ``... and M. D.``) is inside a list of
#: names more often than at the end of a reference.
_INITIAL_END_RE: Final = re.compile(r"(?:^|[\s,.])[A-Z\u00c0-\u024f]\.$")


def _ends_reference(text: str) -> bool:
    """Can a reference end with this line (S6)?"""
    tail = text[-_LINE_END_WINDOW:]
    return (
        _TERMINAL_END_RE.search(tail) is not None
        and not _open_ended(tail)
        and _INITIAL_END_RE.search(tail) is None
    )


def _opening_kind(text: str) -> str | None:
    """The kind of reference opening ``text`` starts with (``inverted``, ``compact``,
    ``given_first``), or None."""
    head = text[:_OPENING_WINDOW]
    for kind, rx in _OPENINGS:
        if rx.match(head) is not None:
            return kind
    return None


def _opens_any(text: str) -> bool:
    """Does ``text`` open like a reference of any kind (S6 confirmation)?"""
    head = text[:_OPENING_WINDOW]
    return (
        _opening_kind(head) is not None
        or _REPEATED_AUTHORS_RE.match(head) is not None
        or any(rx.match(head) is not None for rx in (_OPEN_YEAR_HEAD, _OPEN_QUOTE_HEAD, _OPEN_NAMES_YEAR))
    )


#: ``Family XY,`` / ``Family XY.`` / ``Family X-Y (2007)`` without the bare number after the
#: initials that :data:`_OPEN_COMPACT` also accepts (``Physical Review C 97`` is a journal).
_OPEN_COMPACT_STRICT: Final = re.compile(
    rf"^{_PARTICLE}*{_NAME}(?: {_PARTICLE}*{_NAME}){{0,2}} "
    r"[A-Z]{1,4}(?:-[A-Za-z]{1,2})?(?:[,.;:]|\s\()"
)
#: An organisation as author, ended by a full stop and followed by the year in brackets
#: (``World Health Organization. (2020)``).
_OPEN_ORGANISATION_YEAR: Final = re.compile(
    r"^[A-Z\u00c0-\u024f][\w\u00c0-\u024f'\u2019\-]+(?=[\s,.])[^()\u201c\u201d\"0-9;:]{0,150}?"
    r"\.\s\(\s*(?:1[5-9][0-9][0-9]|20[0-9][0-9])[a-z]?\s*\)"
)
#: Names ended by a full stop and followed by the year and a full stop (ACM: ``Kai Albrecht and
#: Paula Moreno. 2019.``); not a single word (``Preprint, 2014.``) nor a publisher followed by a
#: comma (``GESIS Data Archive, 2006``).
_OPEN_NAMES_DOT_YEAR: Final = re.compile(
    r"^(?:[A-Z\u00c0-\u024f][\w'\u2019\-]*\.?,?\s(?:(?:and|&)\s)?){1,9}(?:et al\.,?\s)?"
    r"(?<=[\w.]\.\s)(?:1[5-9][0-9][0-9]|20[0-9][0-9])[a-z]?\."
)
#: The openings a second reference inside a reference is recognised by: names, not a venue
#: or a publisher (``Physical Review C 97``, ``Preprint, 2014.``, ``In Proceedings ..., 2013.``).
_SECOND_OPENINGS: Final = (
    _OPEN_INVERTED,
    _OPEN_COMPACT_STRICT,
    _OPEN_GIVEN_FIRST,
    _OPEN_NAMES_DOT_YEAR,
    _OPEN_ORGANISATION_YEAR,
    _OPEN_QUOTE_HEAD,
)


def opens_like_reference(text: str) -> bool:
    """Does ``text`` open like a reference of any style, by its authors: an inverted, compact or
    given-name-first name, names followed by a year, an organisation followed by a year in
    brackets, or an author followed by a quoted title? Used to find a second reference inside a
    reference or a line (:func:`holds_two_references`,
    :func:`citeproof.formats.reflist.gate.second_reference_opening`)."""
    head = text[:_OPENING_WINDOW]
    return any(rx.match(head) is not None for rx in _SECOND_OPENINGS)


def _single_name_reference(text: str) -> bool:
    """Is ``text`` a whole one-line reference whose author is one name (``Oksvik. Harbour Lights:
    Translating Coastal Cinema. 2007.``)? The name is a word of four or more letters that is not
    a venue word (``Conf. Computer Vision ...`` is the rest of a venue), and the line passes
    the entry shape test, holds a year outside its identifiers and ends closed."""
    m = _OPEN_SINGLE_NAME.match(text[:_OPENING_WINDOW])
    if m is None or m.group("w").casefold().rstrip("'\u2019-") in _VENUE_WORDS:
        return False
    t = text.strip()
    return complete_reference(t) and _CLOSED_END_RE.search(t[-_LINE_END_WINDOW:]) is not None


def _list_opening_kind(content: Sequence[SourceLine]) -> str | None:
    """The opening kind of the list: the kind most lines that follow a line ending a reference
    open with (the first line counts too); ties go to the earlier kind of :data:`_OPENINGS`."""
    counts = dict.fromkeys((k for k, _ in _OPENINGS), 0)
    years = 0
    for i, ln in enumerate(content):
        if i and not _ends_reference(content[i - 1].text):
            continue
        kind = _opening_kind(ln.text)
        if kind is not None:
            counts[kind] += 1
        years += _OPEN_ACM_YEAR.match(ln.text[:_OPENING_WINDOW]) is not None
    best = max(counts.values())
    if years > best:
        # most references open with names, a full stop and the year (ACM), whatever the form
        # of the names
        return "names_year"
    if best < 2:
        return None
    return next(k for k, n in counts.items() if n == best)


#: A line that ends with a DOI or a DOI link (``split.line_after_doi@1``): in a list whose every
#: line is shaped like a reference, the next line that starts with a capital starts the next
#: reference, whatever its opening looks like (a list mixing styles, a typing slip such as an
#: unclosed ``(1910.``).
_ENDS_WITH_DOI_RE: Final = re.compile(
    r"(?:https?://(?:dx\.)?doi\.org/|doi:\s*)?\b10\.[0-9]{4,9}/\S+[^\s.,;:]\.?$", re.IGNORECASE
)


def _by_opening(lines: Sequence[SourceLine]) -> list[Segment] | None:
    """S6 (module docstring)."""
    content = [ln for ln in lines if not ln.blank]
    kind = _list_opening_kind(content)
    if kind is None:
        return None
    patterns = (dict(_OPENINGS)[kind], *_ALSO_OPENS[kind])

    def opens(text: str) -> bool:
        head = text[:_OPENING_WINDOW]
        return any(rx.match(head) is not None for rx in patterns)

    strong = _STRONG_OPENS[kind]

    def opens_strongly(text: str, before: str) -> bool:
        head = text[:_OPENING_WINDOW]
        tail = before[-_LINE_END_WINDOW:].rstrip()
        if _NAMES_GO_ON_RE.search(tail) is not None or _INITIAL_END_RE.search(tail) is not None:
            return False
        return any(rx.match(head) is not None for rx in strong)

    # every line is shaped like a reference: a list with one reference per line whose lines
    # do not end with a full stop (Springer); a line that opens like a reference starts one
    one_per_line = all(shape_problem(ln.text) is None for ln in content)
    groups: list[list[SourceLine]] = []
    previous: SourceLine | None = None
    for ln in lines:
        if ln.blank:
            previous = None
            continue
        starts = (
            previous is None
            or (opens(ln.text) and (one_per_line or _ends_reference(previous.text)))
            or (_REPEATED_AUTHORS_RE.match(ln.text) is not None and _ends_reference(previous.text))
            or opens_strongly(ln.text, previous.text)
            or (_ends_reference(previous.text) and _single_name_reference(ln.text))
            or (
                one_per_line and _ENDS_WITH_DOI_RE.search(previous.text) is not None and ln.text[:1].isupper()
            )
        )
        if starts:
            if previous is None and groups and not (opens(ln.text) or _REPEATED_AUTHORS_RE.match(ln.text)):
                return None  # a block after a blank line that does not open a reference
            groups.append([ln])
        else:
            groups[-1].append(ln)
        previous = ln
    if len(groups) < 2:
        return None
    misshapen = sum(1 for g in groups if shape_problem(" ".join(ln.text for ln in g)) is not None)
    if misshapen * 10 > len(groups):
        return None  # more than one in ten candidates is not shaped like a reference
    return [
        Segment(
            tuple(g),
            Confidence.MEDIUM,
            ("entry_boundary_uncertain", "entry_split_by_opening"),
            confirmable=_ends_reference(g[-1].text) and not any(_opens_any(ln.text) for ln in g[1:]),
        )
        for g in groups
    ]


# -- breaks inside a word ----------------------------------------------------------------------

_LAST_LETTERS_RE: Final = re.compile(r"[^\W\d_]+$")
_FIRST_LETTERS_RE: Final = re.compile(r"^[^\W\d_]+")
_URL_TOKEN_RE: Final = re.compile(r"(?:https?://|www\.|doi:|10\.[0-9]{4,9}/)\S{0,300}$", re.IGNORECASE)
#: Characters that never end a line of a reference (an opening bracket or a slash) or never
#: start one (closing punctuation, a dash): the line was cut next to them.
_CUT_END: Final = frozenset("([{/\u201c\u2018")
_CUT_START: Final = frozenset(".,;:)]}/\u201d-\u2010\u2013\u2014")
#: The first token of a line that is the rest of a link (``tps://doi.org/...``, ``org/10.1/x``).
_URL_REST_RE: Final = re.compile(r"^(?!https?://|www\.|doi:|10\.)\S*(?:://|/)")


def break_inside_word(prev: str, nxt: str, words: WordList) -> bool:
    """Does the break between lines ``prev`` and ``nxt`` look like a cut inside a word, a number
    or a link rather than a line wrapped at a space? Breaks at a hyphen are left to the joiner.

    A cut is assumed when the lines meet digit to digit or digit to bracket, inside a URL or
    identifier (the next line starting with a lower-case letter, a digit or punctuation), next
    to a bracket or a closing punctuation mark, or letter to letter when the two parts make a
    word of the pinned word list, when a part is a single letter other than ``a`` or ``I``,
    when a part in lower case is not a word, or when neither part is a word."""
    prev, nxt = prev.rstrip(), nxt.lstrip()
    if not prev or not nxt or prev[-1] in "-\u2010\u2011\u00ad":
        return False
    if prev[-1] in _CUT_END or nxt[0] in _CUT_START:
        return True
    if prev[-1].isdigit() and (nxt[0].isdigit() or nxt[0] in "(["):
        return True
    if _URL_TOKEN_RE.search(prev[-_LINE_END_WINDOW:]) is not None and not nxt[0].isupper():
        return True
    if _URL_REST_RE.match(nxt) is not None:
        return True
    left = _LAST_LETTERS_RE.search(prev)
    right = _FIRST_LETTERS_RE.match(nxt)
    if left is None or right is None:
        return False
    lw, rw = left.group(0), right.group(0)
    if lw + rw in words:
        return True
    if (len(lw) == 1 and lw not in "aAI") or (len(rw) == 1 and rw not in "aAI"):
        return True
    if (lw[0].islower() and lw not in words) or (rw[0].islower() and rw not in words):
        return True
    return lw not in words and rw not in words


#: A DOI at the very end of a reference with a suffix of at most three characters: registered
#: DOIs have longer suffixes, so the text was most likely cut off inside the DOI.
_SHORT_DOI_END_RE: Final = re.compile(r"\b10\.[0-9]{4,9}/[^\s/]{1,3}$")


def cut_short(text: str) -> bool:
    """Does ``text`` end inside its DOI (a suffix of one to three characters)?"""
    return _SHORT_DOI_END_RE.search(text.rstrip()) is not None


#: A heading inside a list (``Secondary Sources``, ``Primary sources:``, ``B. Archival material``):
#: at most six words of letters, no digit other than a leading letter or numeral label, no
#: sentence punctuation except a final colon.
_HEADING_RE: Final = re.compile(
    r"(?:[A-Z]\.\s|[IVX]{1,4}\.\s)?[A-Z\u00c0-\u00de][^\W\d_]*(?:[ \-–&][^\W\d_]+){0,5}:?"
)


def _heading_lines(lines: Sequence[SourceLine]) -> set[int]:
    """Positions of the headings inside a list (``split.list_heading@1``): a line matching
    :data:`_HEADING_RE` that stands alone between blank lines (or the list's edges), holds no
    year and no identifier, while the list holds references around it."""
    out: set[int] = set()
    for i, ln in enumerate(lines):
        if ln.blank or len(ln.text) > 60 or _HEADING_RE.fullmatch(ln.text.strip()) is None:
            continue
        if has_year(ln.text) or has_identifier(ln.text):
            continue
        before_blank = i == 0 or lines[i - 1].blank
        after_blank = i + 1 == len(lines) or lines[i + 1].blank
        if before_blank and after_blank:
            out.add(i)
    return out


def split_list(lines: Sequence[SourceLine], *, paragraphs: bool = False) -> Segmentation:
    """Split normalized lines into reference candidates (module docstring). ``paragraphs``:
    the lines are the paragraphs of a document (S2). A heading inside the list
    (:func:`_heading_lines`) is set aside before the strategies run and kept as an unreadable
    item of its own at its place."""
    content = [ln for ln in lines if not ln.blank]
    if not content:
        return Segmentation("segmentation_failed", ())
    headings = _heading_lines(lines)
    if headings and 2 * len(headings) < len(content):
        rest = [
            dataclasses.replace(ln, text="", indent=0) if i in headings else ln for i, ln in enumerate(lines)
        ]
        inner = split_list(rest, paragraphs=paragraphs)
        if inner.strategy != "segmentation_failed":
            items = [*inner.segments]
            for i in sorted(headings):
                items.append(Segment((lines[i],), Confidence.LOW, ("entry_too_short",)))
            items.sort(key=lambda seg: seg.lines[0].start)
            return Segmentation(inner.strategy, tuple(items))
    numbered = _by_number(lines)
    if numbered is not None:
        return Segmentation("entry_split_by_number", tuple(numbered))
    if paragraphs:
        return Segmentation(
            "entry_split_by_paragraph",
            tuple(Segment((ln,), Confidence.HIGH, ("entry_split_by_paragraph",)) for ln in content),
        )
    blocks = _blocks(lines)
    if len(blocks) >= 3 and all(shape_problem(" ".join(ln.text for ln in b)) is None for b in blocks):
        return Segmentation(
            "entry_split_by_blank_line",
            tuple(
                Segment(
                    tuple(b), Confidence.MEDIUM, ("entry_boundary_uncertain", "entry_split_by_blank_line")
                )
                if holds_two_references([ln.text for ln in b])
                else Segment(tuple(b), Confidence.HIGH, ("entry_split_by_blank_line",))
                for b in blocks
            ),
        )
    indented = _by_indent(lines)
    if indented is not None:
        return Segmentation("entry_split_by_indent", tuple(indented))
    if all(_one_line_reference(ln.text) for ln in content):
        return Segmentation(
            "entry_split_by_line",
            tuple(Segment((ln,), Confidence.HIGH, ("entry_split_by_line",)) for ln in content),
        )
    opened = _by_opening(lines)
    if opened is not None:
        return Segmentation("entry_split_by_opening", tuple(opened))
    groups = blocks if len(blocks) > 1 else [[ln] for ln in content]
    return Segmentation(
        "segmentation_failed",
        tuple(Segment(tuple(g), Confidence.LOW, ("segmentation_failed",)) for g in groups),
    )
