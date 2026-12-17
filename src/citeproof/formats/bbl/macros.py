# The macro table maps LaTeX to typographic Unicode (dashes, ellipses) on purpose.
# ruff: noqa: RUF001
r"""Macro tables for compiled bibliographies (``.bbl``), used by both ``.bbl`` decoders.

Bibliography styles emit macros that pylatexenc does not know: tagging wrappers such as
``\bibinfo{title}{...}`` and ``\bibfield``, ACM's ``\showarticletitle``, natbib's
``\natexlab``, IEEEtran's ``\BIBentryALTinterwordspacing``, the apacite family
(``\APACrefatitle``, ``\BBA``, ``\BPGS``, ...) and the delimiter macros of biber output
(``\bibnamedelima``, ``\bibinitperiod``, ``\bibrangedash``). Without rules for them pylatexenc
drops the macro and keeps or loses its arguments arbitrarily (research note 09 section 4.2).

This module holds:

* :data:`BST_MACROS`: argument specification and text rule for every macro of the styles in
  research note 09 section 4.4 (IEEEtran, ACM-Reference-Format, splncs04, elsarticle,
  apalike, apacite, plainnat, vancouver, plain, unsrt), the harvard package (agsm) and the
  common natbib-compatible ones.
  Used with the ``rendered`` decoding profile for typeset bibliography text.
* :data:`BIBLATEX_MACROS`: the delimiter macros biber writes into field values and name
  parts. Used with the ``field`` decoding profile, so a value decodes exactly like the same
  value in a ``.bib`` file.
* :func:`expand_conditional_macros`: a source-level rewrite of the apacite macros whose
  output depends on which arguments are empty (``\APACjournalVolNumPages``,
  ``\APACaddressPublisher``, ``\APACrefYearMonthDay``). Their separators follow the
  definitions in ``apacite.sty``; a template cannot express them.
* :func:`decode_bbl_text`: conditional rewrite plus decoding with :data:`BST_MACROS`.
* Source handling shared by both readers: :class:`BblSource` (bytes -> text with line and
  byte offsets), :func:`source_directives` (inline suppression directives attached to the
  following record) and the common result type :class:`BblReadResult`.

Macros without a rule are never guessed: the decoder lists them
(:attr:`~citeproof.core.normalize.latex.DecodedLatex.unknown_macros`) and the readers turn
them into ``bbl.unknown_macro`` diagnostics.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import accumulate
from typing import TYPE_CHECKING, Final, Literal

from citeproof.core.diagnostics import diagnostic
from citeproof.core.normalize.latex import DecodedLatex, LatexMacro, LatexProfile, decode_latex
from citeproof.formats.bibtex.directives import scan_directives
from citeproof.model.base import sha256_hex
from citeproof.model.bibfile import SuppressionDirective
from citeproof.model.fields import Diagnostic
from citeproof.model.location import SourceLocation
from citeproof.model.record import BibRecord

if TYPE_CHECKING:
    from citeproof.formats.bbl.thebibliography import BblItem

__all__ = [
    "BIBLATEX_MACROS",
    "BST_MACROS",
    "CONDITIONAL_EXPAND",
    "MACRO_NAMES",
    "BblReadResult",
    "BblSource",
    "decode_bbl_text",
    "decode_biblatex_value",
    "expand_conditional_macros",
    "read_group",
    "source_directives",
    "strip_comments",
]

#: Transform id recorded when apacite's conditional macros were rewritten.
CONDITIONAL_EXPAND: Final = "bbl.conditional_macros@1"


def _m(name: str, argspec: str = "", replacement: str = "") -> LatexMacro:
    return LatexMacro(name, argspec, replacement)


# Language-dependent apacite words (english.apc). ``\hbox{}`` after an abbreviation only
# suppresses the end-of-sentence space factor.
_APACITE_WORDS: Final[tuple[tuple[str, str], ...]] = (
    ("BAnd", "&"),
    ("BAP", " "),
    ("BAuthor", "Author"),
    ("BAvailFrom", "Available from "),
    ("BBA", "&"),
    ("BBAA", "&"),
    ("BBAB", "and"),
    ("BBAY", ", "),
    ("BBC", "; "),
    ("BBCP", ")"),
    ("BBCQ", ""),
    ("BBN", ", "),
    ("BBOP", "("),
    ("BBOQ", ""),
    ("BBYY", ", "),
    ("BCBL", ","),
    ("BCBT", ","),
    ("BCHAIR", "Chair"),
    ("BCHAIRS", "Chairs"),
    ("BCHAP", "chap."),
    ("BCHAPS", "chap."),
    ("BDBL", ", … "),
    ("BED", "Ed."),
    ("BEDS", "Eds."),
    ("BEd", "ed."),
    ("BHBI", ""),
    ("BIP", "in press"),
    ("BIn", "In"),
    ("BMTh", "Master's thesis"),
    ("BMsgPostedTo", "Message posted to "),
    ("BNUM", "No."),
    ("BNUMS", "Nos."),
    ("BOWP", "Original work published"),
    ("BPBI", ". "),
    ("BPG", "p."),
    ("BPGS", "pp."),
    ("BPhD", "Doctoral dissertation"),
    ("BREPR", "Reprinted from"),
    ("BRetrievedFrom", "Retrieved from "),
    ("BTR", "Tech. Rep."),
    ("BTRANS", "Trans."),
    ("BTRANSL", "trans."),
    ("BTRANSS", "Trans."),
    ("BUMTh", "Unpublished master's thesis"),
    ("BUPhD", "Unpublished doctoral dissertation"),
    ("BVOL", "Vol."),
    ("BVOLS", "Vols."),
    ("Bby", "by"),
)

#: Delimiter macros of biber output (biblatex manual 3.12.2 and 4.11.4).
_BIBLATEX_DELIMS: Final[tuple[LatexMacro, ...]] = (
    _m("bibdatedash", "", "–"),
    _m("bibinitdelim", "", " "),
    _m("bibinithyphendelim", "", ".-"),
    _m("bibinitperiod", "", "."),
    _m("bibnamedelima", "", " "),
    _m("bibnamedelimb", "", " "),
    _m("bibnamedelimc", "", " "),
    _m("bibnamedelimd", "", " "),
    _m("bibnamedelimi", "", " "),
    _m("bibrangedash", "", "–"),
    _m("bibrangessep", "", ", "),
)

#: Text rules for macros emitted by bibliography styles (``rendered`` profile).
BST_MACROS: Final[tuple[LatexMacro, ...]] = (
    # tagging wrappers: keep the value
    _m("bibinfo", "{{", "%(2)s"),
    _m("bibfield", "{{", "%(2)s"),
    _m("showarticletitle", "{", "%(1)s"),
    _m("showDOI", "{", "%(1)s"),
    _m("showURL", "{", "%(1)s"),
    _m("shownote", "{", "%(1)s"),
    _m("showeprint", "[{", "arXiv:%(2)s"),
    # fields ACM-Reference-Format suppresses by default (\def\showISBNx#1{\unskip})
    _m("showCODEN", "{", ""),
    _m("showISBNx", "{", ""),
    _m("showISBNxiii", "{", ""),
    _m("showISSN", "{", ""),
    _m("showLCCN", "{", ""),
    _m("natexlab", "{", "%(1)s"),
    _m("BIBforeignlanguage", "{{", "%(2)s"),
    _m("BIBentryALTinterwordspacing", "", ""),
    _m("BIBentrySTDinterwordspacing", "", ""),
    _m("BIBentryALTinterwordstretchfactor", "", ""),
    _m("BIBdecl", "", ""),
    _m("BIBand", "", " and "),
    _m("bibAnnoteFile", "{", ""),
    _m("bibAnnote", "{{", ""),
    _m("Pubmed", "{", "%(1)s"),
    # prefixes
    _m("urlprefix", "", "URL "),
    _m("URLprefix", "", "URL: "),
    _m("DOIprefix", "", ""),
    _m("ArXivprefix", "", "arXiv:"),
    _m("Pubmedprefix", "", "pmid:"),
    # apacite
    _m("APACrefatitle", "{{", "%(2)s"),
    _m("APACrefbtitle", "{{", "%(2)s"),
    _m("APACrefaetitle", "{{", "%(2)s"),
    _m("APACrefbetitle", "{{", "%(2)s"),
    _m("APACrefYear", "{", "(%(1)s)"),
    _m("APACyear", "{", "%(1)s"),
    _m("APACinsertmetastar", "{", ""),
    _m("PrintBackRefs", "{", ""),
    _m("CurrentBib", "", ""),
    _m("citeauthoryear", "{{{", ""),
    _m("BOthers", "{", "et al."),
    _m("BOthersPeriod", "{", "et al."),
    _m("Bem", "{", "%(1)s"),
    # harvard package (agsm, dcu, ...) with its default "agsm" settings
    _m("harvardand", "", "&"),
    _m("harvardleft", "", "("),
    _m("harvardright", "", ")"),
    _m("harvardyearleft", "", "("),
    _m("harvardyearright", "", ")"),
    _m("harvardurl", "{", "URL: %(1)s"),
    *(_m(name, "", text) for name, text in _APACITE_WORDS),
    # name-part delimiters occasionally reach typeset text too
    *_BIBLATEX_DELIMS,
)

#: Text rules for the delimiter macros inside biber field values (``field`` profile).
BIBLATEX_MACROS: Final[tuple[LatexMacro, ...]] = _BIBLATEX_DELIMS

#: Every macro name with a rule in this module, sorted.
MACRO_NAMES: Final[tuple[str, ...]] = tuple(sorted({m.name for m in BST_MACROS + BIBLATEX_MACROS}))


# -- brace-aware helpers -----------------------------------------------------------------------


def read_group(text: str, i: int, *, comments: bool = False) -> tuple[str, int] | None:
    """Read one balanced ``{...}`` group at ``i`` (after optional spaces).

    Returns ``(inner text, index after the closing brace)``, or ``None`` when there is no
    group at ``i`` or it is not closed. ``\\{`` and ``\\}`` do not count. With
    ``comments=True`` an unescaped ``%`` starts a TeX comment up to the end of the line
    (braces in it do not count, and blanks and comments before the group are skipped);
    otherwise ``%`` is an ordinary character (verbatim URLs in typeset text)."""
    n = len(text)
    while i < n and (text[i] in " \t\r\n" or (comments and text[i] == "%")):
        if text[i] == "%":
            nl = text.find("\n", i)
            i = n if nl < 0 else nl + 1
        else:
            i += 1
    if i >= n or text[i] != "{":
        return None
    depth = 0
    j = i
    while j < n:
        ch = text[j]
        if ch == "\\":
            j += 2
            continue
        if ch == "%" and comments:
            nl = text.find("\n", j)
            if nl < 0:
                return None
            j = nl + 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[i + 1 : j], j + 1
        j += 1
    return None


def strip_comments(text: str) -> str:
    """Remove TeX comments (unescaped ``%`` to the end of the line, with the line break and
    the next line's indentation). For structured biber data, which has no verbatim text."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            out.append(text[i : i + 2])
            i += 2
            continue
        if ch == "%":
            nl = text.find("\n", i)
            if nl < 0:
                break
            i = nl + 1
            while i < n and text[i] in " \t":
                i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _is_empty(arg: str) -> bool:
    return arg.strip() == ""


def _journal_vol_num_pages(args: list[str]) -> str:
    journal, volume, number, pages = args
    out = "\\emph{" + journal + "}"
    if not _is_empty(volume):
        out += ", \\emph{" + volume + "}"
    if not _is_empty(number):
        out += "(" + number + ")"
    if not _is_empty(pages):
        out += ", " + pages
    return out


def _address_publisher(args: list[str]) -> str:
    address, publisher = args
    if _is_empty(address):
        return "" if _is_empty(publisher) else "{" + publisher + "}"
    if _is_empty(publisher):
        return "{" + address + "}"
    return "{" + address + "}: {" + publisher + "}"


def _year_month_day(args: list[str]) -> str:
    year, month, day = args
    out = year
    if not _is_empty(month):
        out += ", " + month
        if not _is_empty(day):
            out += " " + day
    return "(" + out + ")"


_CONDITIONAL: Final = {
    "APACjournalVolNumPages": (4, _journal_vol_num_pages),
    "APACaddressPublisher": (2, _address_publisher),
    "APACaddressInstitution": (2, _address_publisher),
    "APACrefYearMonthDay": (3, _year_month_day),
}


def expand_conditional_macros(latex: str) -> tuple[str, bool]:
    """Rewrite apacite's conditional macros into plain LaTeX (``apacite.sty`` semantics).

    Returns the rewritten text and whether anything was rewritten. A use whose arguments are
    incomplete is left alone (the decoder then reports nothing special: the macro has a
    plain rule or is listed as unknown). Arguments are rewritten recursively, so nested
    uses are expanded too."""
    out: list[str] = []
    changed = False
    i = 0
    n = len(latex)
    while i < n:
        ch = latex[i]
        if ch != "\\":
            out.append(ch)
            i += 1
            continue
        j = i + 1
        while j < n and latex[j].isalpha():
            j += 1
        name = latex[i + 1 : j]
        spec = _CONDITIONAL.get(name)
        if spec is None or j == i + 1:
            out.append(latex[i : max(j, i + 2)])
            i = max(j, i + 2)
            continue
        count, expand = spec
        args: list[str] = []
        k = j
        for _ in range(count):
            group = read_group(latex, k)
            if group is None:
                break
            args.append(group[0])
            k = group[1]
        if len(args) != count:
            out.append(latex[i:j])
            i = j
            continue
        expanded_args = [expand_conditional_macros(a)[0] for a in args]
        out.append(expand(expanded_args))
        changed = True
        i = k
    return "".join(out), changed


def decode_bbl_text(latex: str) -> DecodedLatex:
    """Decode typeset bibliography LaTeX (a ``\\bibitem`` body or label) to Unicode text.

    Conditional apacite macros are rewritten first (transform :data:`CONDITIONAL_EXPAND`),
    then the text is decoded with the ``rendered`` profile and :data:`BST_MACROS`."""
    rewritten, changed = expand_conditional_macros(latex)
    decoded = decode_latex(rewritten, profile=LatexProfile.RENDERED, extra_macros=BST_MACROS)
    if not changed:
        return decoded
    return DecodedLatex(
        text=decoded.text,
        unknown_macros=decoded.unknown_macros,
        reasons=decoded.reasons,
        transforms=(CONDITIONAL_EXPAND, *decoded.transforms),
        fallback=decoded.fallback,
    )


def decode_biblatex_value(latex: str) -> DecodedLatex:
    """Decode one biber field value or name part with the ``field`` profile (the profile of
    ``.bib`` values) plus :data:`BIBLATEX_MACROS`."""
    return decode_latex(latex, profile=LatexProfile.FIELD, extra_macros=BIBLATEX_MACROS)


# -- source handling shared by the readers ------------------------------------------------------


class BblSource:
    """A ``.bbl`` file as text, with code-point -> line/column/byte offset maps.

    Bytes are decoded as strict UTF-8; bytes that are not valid UTF-8 are decoded as Latin-1
    (lossless, one byte per code point) and :attr:`diagnostics` holds a
    ``bbl.encoding_fallback`` diagnostic. A leading byte-order mark is kept in :attr:`text`
    (it is ignored by the parsers like any other character outside the bibliography)."""

    __slots__ = ("_byte_starts", "_line_starts", "artifact_id", "diagnostics", "encoding", "path", "text")

    def __init__(self, data: bytes, *, artifact_id: str | None = None, path: str | None = None) -> None:
        self.artifact_id: str = artifact_id if artifact_id is not None else sha256_hex(data)
        self.path = path
        diagnostics: list[Diagnostic] = []
        try:
            self.text = data.decode("utf-8")
            self.encoding = "utf-8"
        except UnicodeDecodeError:
            self.text = data.decode("latin-1")
            self.encoding = "latin-1"
            diagnostics.append(
                diagnostic(
                    "bbl.encoding_fallback",
                    {"encoding": "latin-1"},
                    SourceLocation(artifact_id=self.artifact_id, path=path),
                )
            )
        self.diagnostics: tuple[Diagnostic, ...] = tuple(diagnostics)
        width = 1 if self.encoding == "latin-1" else 0
        sizes = (width or len(ch.encode("utf-8", "surrogatepass")) for ch in self.text)
        self._byte_starts: list[int] = [0, *accumulate(sizes)]
        self._line_starts: list[int] = [0] + [i + 1 for i, ch in enumerate(self.text) if ch == "\n"]

    def line(self, offset: int) -> int:
        """1-based line of a code-point offset."""
        return bisect_right(self._line_starts, offset)

    def column(self, offset: int) -> int:
        """1-based column (code points) of a code-point offset."""
        return offset - self._line_starts[self.line(offset) - 1] + 1

    def byte(self, offset: int) -> int:
        """Byte offset in the original bytes of a code-point offset."""
        return self._byte_starts[max(0, min(offset, len(self.text)))]

    def location(self, start: int, end: int, logical: str | None = None) -> SourceLocation:
        """Location of the code-point range ``[start, end)``."""
        end = max(start, end)
        return SourceLocation(
            artifact_id=self.artifact_id,
            path=self.path,
            line=self.line(start),
            column=self.column(start),
            end_line=self.line(end),
            end_column=self.column(end),
            byte_start=self.byte(start),
            byte_end=self.byte(end),
            logical=logical,
        )

    def file_location(self) -> SourceLocation:
        return SourceLocation(artifact_id=self.artifact_id, path=self.path)


def source_directives(
    source: BblSource, record_starts: Sequence[tuple[int, str]]
) -> tuple[SuppressionDirective, ...]:
    """Inline ``% citeproof-disable-next-entry`` directives of a ``.bbl`` file.

    ``record_starts`` are ``(code-point offset, record_id)`` pairs in file order; each
    directive targets the first record starting after it (``None`` if there is none)."""
    out: list[SuppressionDirective] = []
    starts = sorted(record_starts)
    for match in scan_directives(source.text, require_percent=True):
        target = next((rid for pos, rid in starts if pos >= match.end), None)
        out.append(
            SuppressionDirective(
                rule_ids=match.rule_ids,
                justification=match.justification,
                target_record_id=target,
                location=source.location(match.start, match.end),
            )
        )
    return tuple(out)


@dataclass(frozen=True, slots=True)
class BblReadResult:
    """Output of the ``.bbl`` readers.

    ``backend`` is ``bibtex`` for a ``thebibliography`` file and ``biber`` for a biblatex
    data file. ``records`` are raw :class:`BibRecord`s in file order (decoded values, no
    logical keys yet; :mod:`citeproof.core.normalize.records` completes them).
    ``diagnostics`` are file-level; item-level ones are in ``BibRecord.diagnostics``.
    ``items`` is the decoded item list of a ``thebibliography`` file (empty for biber
    output), ``missing_keys`` the keys biber reported as missing (``\\missing{key}``).
    """

    backend: Literal["bibtex", "biber"] | None
    records: tuple[BibRecord, ...]
    diagnostics: tuple[Diagnostic, ...]
    directives: tuple[SuppressionDirective, ...]
    encoding: str
    text: str
    format_version: str | None = None
    items: tuple[BblItem, ...] = ()
    missing_keys: tuple[str, ...] = ()
