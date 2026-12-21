r"""Comment- and verbatim-aware scanner for LaTeX sources (``.tex``).

The scanner finds every citation command of the natbib, biblatex and core LaTeX families
(docs/research/05 section 4.1), user-defined wrappers of them, ``\bibliography`` /
``\addbibresource`` / ``\bibliographystyle``, ``\usepackage`` options (backend detection),
``\author`` (the manuscript's own authors), ``\input``-style includes, hand-written
``thebibliography`` items and inline ``% citeproof-disable-next-entry`` directives.

Two independent front ends locate the commands:

* **pylatexenc 2.11** (``LatexWalker`` in tolerant mode) with a context database that makes
  the verbatim-like environments and macros opaque and declares every cite command without
  arguments, so the arguments are read by the hand-written scanner below (multicite
  argument lists cannot be expressed as a pylatexenc argspec; docs/research/11 section 6.1).
* **A fallback lexer** written here: it masks ``%`` comments (respecting ``\%``),
  ``\verb``-like macros, verbatim environments, ``\iffalse ... \fi`` blocks and URL
  arguments, tracks braces and environments, and lists every control word.

Both feed the same argument scanner. Their command positions are compared: a command seen
by only one of them is kept (no silent loss) and reported as ``tex.scanner_disagreement``.
Semantic exclusions that pylatexenc does not know (``\iffalse`` blocks, bodies of
``\newcommand``/``\def`` definitions) are applied to both.

Offsets in this module are code-point offsets into the decoded text; locations carry
1-based lines, 1-based code-point columns (end exclusive) and byte offsets into the
original bytes (:class:`~citeproof.model.location.SourceLocation`). Decoding is strict
UTF-8, falling back to Latin-1 (lossless, one byte per code point) with a
``tex.encoding_fallback`` diagnostic.

Nothing here raises on malformed input: unbalanced braces, unterminated environments and
malformed citation commands become diagnostics. Pure: text in, values out.
"""

from __future__ import annotations

import posixpath
import re
from bisect import bisect_left, bisect_right
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from itertools import accumulate
from typing import Any, Final, Literal

from pylatexenc import latexwalker as _lw
from pylatexenc.latexwalker import (
    LatexEnvironmentNode,
    LatexGroupNode,
    LatexMacroNode,
    LatexMathNode,
    LatexWalker,
    get_default_latex_context_db,
)
from pylatexenc.macrospec import EnvironmentSpec, MacroSpec, MacroStandardArgsParser, ParsedVerbatimArgs

from citeproof.core.diagnostics import diagnostic
from citeproof.core.normalize.latex import latex_to_text
from citeproof.core.normalize.names import person_from_display
from citeproof.formats.bibtex.directives import scan_directives
from citeproof.model.base import check_deterministic_text, sha256_hex
from citeproof.model.bibfile import SuppressionDirective
from citeproof.model.citation import CitationOccurrence
from citeproof.model.enums import CitationVia, ProvenanceKind
from citeproof.model.fields import Diagnostic, Provenance
from citeproof.model.location import SourceLocation
from citeproof.model.person import Person

__all__ = [
    "BIBLATEX_COMMANDS",
    "CITE_SIGNATURES",
    "MULTICITE_COMMANDS",
    "NATBIB_COMMANDS",
    "VERBATIM_ENVIRONMENTS",
    "VERBATIM_MACROS",
    "VOLCITE_COMMANDS",
    "WITHHELD_ARG",
    "BibResource",
    "CiteCommand",
    "CiteKind",
    "CiteSignature",
    "CiteWrapper",
    "IncludeRef",
    "KeyRef",
    "PackageUse",
    "ScanError",
    "TexBibItem",
    "TexDirective",
    "TexProject",
    "TexScan",
    "TextIndex",
    "decode_source",
    "match_delimited",
    "safe_arg",
    "scan_project",
    "scan_tex",
    "skip_space",
    "split_keys",
]

# ---------------------------------------------------------------------------------------------
# command tables (docs/research/05 section 4.1; TeX Live 2026: natbib 8.31b, biblatex 3.22a)
# ---------------------------------------------------------------------------------------------

#: ``std``: ``[*][opt][opt]{keys}``; ``multi``: ``[*](pre)(post)`` then repeated
#: ``[opt][opt]{keys}``; ``vol``: ``[pre]{volume}[pages]{key}``; ``field``:
#: ``[pre][post]{key}[format]{field}``; ``alias``: ``{key}{text}`` (``\defcitealias``);
#: ``wrapper``: a user macro defined around one of the others.
CiteKind = Literal["std", "multi", "vol", "field", "alias", "wrapper"]


@dataclass(frozen=True, slots=True)
class CiteSignature:
    """How the arguments of a citation command are read.

    ``writes_citation`` is False for commands that name a key without citing it
    (``\\defcitealias``): LaTeX writes nothing to the ``.aux`` for them.
    """

    kind: CiteKind
    writes_citation: bool = True


NATBIB_COMMANDS: Final[tuple[str, ...]] = (
    "Citealp",
    "Citealt",
    "Citeauthor",
    "Citep",
    "Citet",
    "cite",
    "citealp",
    "citealt",
    "citeauthor",
    "citefullauthor",
    "citenum",
    "citep",
    "citepalias",
    "citet",
    "citetalias",
    "citeyear",
    "citeyearpar",
    "nocite",
)
BIBLATEX_COMMANDS: Final[tuple[str, ...]] = (
    "Autocite",
    "Cite",
    "Citeauthor",
    "Citetitle",
    "Footcite",
    "Notecite",
    "Parencite",
    "Pnotecite",
    "Smartcite",
    "Textcite",
    "autocite",
    "citeauthor",
    "citedate",
    "citetitle",
    "citeurl",
    "citeyear",
    "fnotecite",
    "footcite",
    "footcitetext",
    "footfullcite",
    "fullcite",
    "notecite",
    "parencite",
    "pnotecite",
    "smartcite",
    "supercite",
    "textcite",
)
MULTICITE_COMMANDS: Final[tuple[str, ...]] = (
    "Autocites",
    "Cites",
    "Parencites",
    "Smartcites",
    "Textcites",
    "autocites",
    "cites",
    "footcites",
    "footcitetexts",
    "parencites",
    "smartcites",
    "supercites",
    "textcites",
)
VOLCITE_COMMANDS: Final[tuple[str, ...]] = (
    "Avolcite",
    "Pvolcite",
    "Svolcite",
    "Tvolcite",
    "Volcite",
    "avolcite",
    "ftvolcite",
    "fvolcite",
    "pvolcite",
    "svolcite",
    "tvolcite",
    "volcite",
)
_FIELD_COMMANDS: Final[tuple[str, ...]] = ("citefield", "citelist", "citename")
#: apacite 6.03 and biblatex-apa 9.17 author-year commands (``[pre][post]{keys}``, optional
#: ``<pre>`` prefixes of apacite are rarely used and read as text).
APA_COMMANDS: Final[tuple[str, ...]] = (
    "citeA",
    "citeANP",
    "citeNP",
    "citeauthorNP",
    "citeyearNP",
    "fullciteA",
    "fullciteNP",
    "fullciteauthor",
    "fullciteauthorNP",
    "nptextcite",
    "shortcite",
    "shortciteA",
    "shortciteNP",
    "shortciteauthor",
    "shortciteauthorNP",
)
#: bibentry 1.5: ``\bibentry{key}`` prints an entry in the text; it writes no ``\citation``.
BIBENTRY_COMMANDS: Final[tuple[str, ...]] = ("bibentry",)

CITE_SIGNATURES: Final[Mapping[str, CiteSignature]] = {
    **{m: CiteSignature("std") for m in sorted({*NATBIB_COMMANDS, *BIBLATEX_COMMANDS})},
    **{m: CiteSignature("multi") for m in MULTICITE_COMMANDS},
    **{m: CiteSignature("vol") for m in VOLCITE_COMMANDS},
    **{m: CiteSignature("field") for m in _FIELD_COMMANDS},
    **{m: CiteSignature("std") for m in APA_COMMANDS},
    **{m: CiteSignature("std", writes_citation=False) for m in BIBENTRY_COMMANDS},
    "defcitealias": CiteSignature("alias", writes_citation=False),
}

#: Commands whose name contains "cite" but which take no citation keys; they never trigger
#: ``tex.unknown_cite_command``.
_NON_KEY_CITE_MACROS: Final[frozenset[str]] = frozenset(
    {
        "DeclareCiteCommand",
        "DeclareMultiCiteCommand",
        "DeclareAutoCiteCommand",
        "DeclareCiteCommandAlias",
        "citeindexfalse",
        "citeindextrue",
        "citeindextype",
        "citename",
        "citenumfont",
        "citepunct",
        "citereset",
        "citeresetall",
        "citesetup",
        "citestyle",
        "citetext",
        "citealiascomma",
        "citeleft",
        "citeright",
        "citefont",
        "citeauthoryear",
        "setcitestyle",
        "bibpunct",
        "multicitedelim",
        "postnotedelim",
        "prenotedelim",
        "citeyearstyle",
        "nocitecategory",
        "citesort",
        "citebrackets",
        "citeform",
        "citeformat",
        "citeinfo",
        "citerefinfo",
        "citesinfo",
    }
)

#: Environments whose content LaTeX reads verbatim (or skips): never scanned.
VERBATIM_ENVIRONMENTS: Final[tuple[str, ...]] = (
    "BVerbatim",
    "BVerbatim*",
    "LVerbatim",
    "LVerbatim*",
    "Verbatim",
    "Verbatim*",
    "comment",
    "filecontents",
    "filecontents*",
    "lstlisting",
    "minted",
    "verbatim",
    "verbatim*",
)
#: Macros with a verbatim argument (``\verb|..|``, ``\lstinline{..}``, ``\url{..}``).
VERBATIM_MACROS: Final[tuple[str, ...]] = (
    "Verb",
    "lstinline",
    "mintinline",
    "nolinkurl",
    "path",
    "url",
    "verb",
)
# \href{url}{text}: only the first argument is verbatim.
_HREF: Final = "href"

#: Primitive and e-TeX/pdfTeX conditionals (plus names declared with ``\newif``) that nest
#: inside ``\iffalse ... \fi`` when TeX skips a conditional branch.
_PRIMITIVE_IFS: Final[frozenset[str]] = frozenset(
    {
        "if",
        "ifabsdim",
        "ifabsnum",
        "ifcase",
        "ifcat",
        "ifcsname",
        "ifdefined",
        "ifdim",
        "ifeof",
        "iffalse",
        "iffontchar",
        "ifhbox",
        "ifhmode",
        "ifincsname",
        "ifinner",
        "ifmmode",
        "ifnum",
        "ifodd",
        "ifpdfabsdim",
        "ifpdfabsnum",
        "ifpdfprimitive",
        "ifprimitive",
        "iftrue",
        "ifvbox",
        "ifvmode",
        "ifvoid",
        "ifx",
    }
)

_FOOTNOTE_MACROS: Final[frozenset[str]] = frozenset(
    {"footnote", "footnotetext", "mpfootnote", "tablefootnote", "thanks"}
)
_CAPTION_MACROS: Final[frozenset[str]] = frozenset({"caption", "subcaption"})
_HEADING_MACROS: Final[frozenset[str]] = frozenset(
    {
        "addchap",
        "addpart",
        "addsec",
        "chapter",
        "paragraph",
        "part",
        "section",
        "subparagraph",
        "subsection",
        "subsubsection",
    }
)
_TABLE_ENVS: Final[frozenset[str]] = frozenset(
    {
        "longtable",
        "supertabular",
        "table",
        "table*",
        "tabu",
        "tabular",
        "tabular*",
        "tabularx",
        "tabulary",
        "xtabular",
    }
)
_FOOT_CITES: Final[frozenset[str]] = frozenset(
    {
        "Footcite",
        "footcite",
        "footcites",
        "footcitetext",
        "footcitetexts",
        "footfullcite",
        "ftvolcite",
        "fvolcite",
    }
)
_DEF_NEWCOMMAND: Final[frozenset[str]] = frozenset(
    {"DeclareRobustCommand", "newcommand", "providecommand", "renewcommand"}
)
_DEF_TEX: Final[frozenset[str]] = frozenset({"def", "edef", "gdef", "xdef"})
_DEF_XPARSE: Final[frozenset[str]] = frozenset(
    {"DeclareDocumentCommand", "NewDocumentCommand", "ProvideDocumentCommand", "RenewDocumentCommand"}
)
_DEF_OTHER: Final[Mapping[str, int]] = {
    # macro -> number of mandatory brace groups that form the definition (name group included)
    "DeclareAutoCiteCommand": 3,
    "DeclareCiteCommand": 5,
    "DeclareMultiCiteCommand": 4,
    "newenvironment": 3,
    "renewenvironment": 3,
}
_INCLUDE_MACROS: Final[frozenset[str]] = frozenset(
    {
        "import",
        "include",
        "input",
        "InputIfFileExists",
        "subfile",
        "subimport",
        "subinputfrom",
        "inputfrom",
        "subincludefrom",
        "includefrom",
    }
)
_DIRECTORY_INCLUDES: Final[frozenset[str]] = frozenset(
    {"import", "includefrom", "inputfrom", "subimport", "subincludefrom", "subinputfrom"}
)
_BIB_RESOURCE_MACROS: Final[frozenset[str]] = frozenset(
    {"addbibresource", "addglobalbib", "addsectionbib", "bibliography"}
)
_AUTHOR_DROP_MACROS: Final[frozenset[str]] = frozenset(
    {
        "IEEEauthorblockA",
        "IEEEauthorrefmark",
        "affiliation",
        "affil",
        "corref",
        "email",
        "fnref",
        "footnote",
        "footnotemark",
        "inst",
        "institute",
        "orcid",
        "orcidID",
        "orcidlink",
        "textsuperscript",
        "thanks",
    }
)
#: Commands whose argument lists the manuscript's authors (``\\author`` and class variants).
_AUTHOR_MACROS: Final[frozenset[str]] = frozenset({"aistatsauthor", "author", "icmlauthor"})
#: Author commands that name exactly one person (their other arguments are affiliations).
_SINGLE_AUTHOR_MACROS: Final[frozenset[str]] = frozenset({"icmlauthor"})
_AUTHOR_SEPARATORS: Final[frozenset[str]] = frozenset({"AND", "And", "and"})

ContextKind = Literal["body", "footnote", "caption", "table", "heading"]
CommandStatus = Literal["active", "definition", "disabled", "after_end"]
IncludeKind = Literal[
    "input",
    "include",
    "subfile",
    "import",
    "subimport",
    "InputIfFileExists",
    "inputfrom",
    "subinputfrom",
    "includefrom",
    "subincludefrom",
]

_LETTER: Final = re.compile(r"[A-Za-z]+")
_KEY_SEGMENT: Final = re.compile(r"[^\s,%{}]+")
_NEWIF: Final = re.compile(r"\\newif\s*\\(if[A-Za-z]+)")
_LINE_LIMIT_DIAGS: Final = 50  # at most this many unbalanced-brace diagnostics per file


# ---------------------------------------------------------------------------------------------
# text and offsets
# ---------------------------------------------------------------------------------------------


def decode_source(data: bytes | str) -> tuple[str, str, bool]:
    """``(text, encoding, fallback)``: strict UTF-8, else Latin-1 (lossless) with ``fallback``."""
    if isinstance(data, str):
        return data, "utf-8", False
    try:
        return data.decode("utf-8"), "utf-8", False
    except UnicodeDecodeError:
        return data.decode("latin-1"), "latin-1", True


def _utf8_len(c: str) -> int:
    o = ord(c)
    if o < 0x80:
        return 1
    if o < 0x800:
        return 2
    if 0xDC80 <= o <= 0xDCFF:  # a surrogateescape'd byte
        return 1
    if o < 0x10000:
        return 3
    return 4


class TextIndex:
    """Code-point offset -> byte offset and -> 1-based (line, column) for one decoded text."""

    def __init__(self, text: str, encoding: str) -> None:
        self._identity = encoding != "utf-8" or text.isascii()
        self._bytes: list[int] = [] if self._identity else [0, *accumulate(_utf8_len(c) for c in text)]
        starts = [0]
        pos = text.find("\n")
        while pos >= 0:
            starts.append(pos + 1)
            pos = text.find("\n", pos + 1)
        self._line_starts = starts

    def byte(self, i: int) -> int:
        return i if self._identity else self._bytes[i]

    def line_col(self, i: int) -> tuple[int, int]:
        line = bisect_right(self._line_starts, i)
        return line, i - self._line_starts[line - 1] + 1

    def line(self, i: int) -> int:
        return bisect_right(self._line_starts, i)

    def location(
        self, start: int, end: int, *, artifact_id: str | None, path: str | None, logical: str | None = None
    ) -> SourceLocation:
        line, col = self.line_col(start)
        end_line, end_col = self.line_col(end)
        return SourceLocation(
            artifact_id=artifact_id,
            path=path,
            line=line,
            column=col,
            end_line=end_line,
            end_column=end_col,
            byte_start=self.byte(start),
            byte_end=self.byte(end),
            logical=logical,
        )


#: Longest file text copied into a diagnostic argument.
_ARG_LIMIT: Final = 120
#: Stands in for file text a diagnostic must not carry (absolute paths, object addresses).
WITHHELD_ARG: Final = "(withheld)"


def safe_arg(text: str) -> str:
    """File text for a diagnostic argument: shortened, and replaced by :data:`WITHHELD_ARG`
    when it looks like an absolute host path or an object address (which diagnostics refuse)."""
    t = text if len(text) <= _ARG_LIMIT else text[: _ARG_LIMIT - 3] + "..."
    try:
        return check_deterministic_text(t)
    except ValueError:
        return WITHHELD_ARG


# ---------------------------------------------------------------------------------------------
# low-level argument scanner (shared by both front ends, by .aux reading and key migration)
# ---------------------------------------------------------------------------------------------


class ScanError(ValueError):
    """A malformed argument list; ``reason`` is a fixed phrase, ``pos`` a code-point offset."""

    def __init__(self, reason: str, pos: int) -> None:
        super().__init__(reason)
        self.reason = reason
        self.pos = pos


def skip_space(s: str, i: int, end: int | None = None) -> int:
    """Skip blanks, one line break and ``%`` comments; a blank line (``\\par``) stops."""
    stop = len(s) if end is None else end
    newlines = 0
    while i < stop:
        c = s[i]
        if c in " \t":
            i += 1
        elif c in "\r\n":
            newlines += 1
            if newlines > 1:
                break
            i += 2 if s.startswith("\r\n", i) else 1
        elif c == "%":
            j = s.find("\n", i, stop)
            i = stop if j < 0 else j + 1
            newlines = 0
        else:
            break
    return i


def match_delimited(s: str, i: int, open_: str, close: str, end: int | None = None) -> int:
    """``s[i] == open_``; the offset just after the matching ``close``.

    Braces nest; for ``[``/``(`` delimiters the first ``close`` at brace depth 0 ends the
    argument (TeX semantics: ``]`` inside ``{}`` does not close an optional argument).
    ``\\x`` escapes are skipped and ``%`` comments are ignored.
    """
    stop = len(s) if end is None else end
    depth = 0
    j = i + 1
    while j < stop:
        c = s[j]
        if c == "\\":
            j += 2
            continue
        if c == "%":
            k = s.find("\n", j, stop)
            j = stop if k < 0 else k + 1
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            if depth == 0:
                if open_ == "{":
                    return j + 1
                raise ScanError("unbalanced closing brace in an optional argument", j)
            depth -= 1
        elif c == close and depth == 0 and open_ != "{":
            return j + 1
        j += 1
    raise ScanError("unterminated argument", i)


def _optional(s: str, i: int, open_: str = "[", close: str = "]") -> tuple[tuple[int, int] | None, int]:
    """An optional argument at ``i`` (after spaces): ``((start, end), next)`` or ``(None, i)``."""
    j = skip_space(s, i)
    if j < len(s) and s[j] == open_:
        k = match_delimited(s, j, open_, close)
        return (j, k), k
    return None, i


def _mandatory(s: str, i: int) -> tuple[int, int]:
    """A braced mandatory argument after spaces: ``(open_brace_offset, end_offset)``."""
    j = skip_space(s, i)
    if j >= len(s) or s[j] != "{":
        raise ScanError("missing braced argument", j)
    return j, match_delimited(s, j, "{", "}")


def split_keys(s: str, lb: int, rb: int) -> tuple[KeyRef, ...]:
    """The keys of the key list ``s[lb:rb]`` (``s[lb] == '{'``, ``s[rb-1] == '}'``).

    Splits on commas, skipping white space and ``%`` comments; each :class:`KeyRef` spans
    exactly the key's characters, so surrounding spacing and comments are never part of it.
    """
    keys: list[KeyRef] = []
    j, end = lb + 1, rb - 1
    while j < end:
        j = skip_space(s, j, end)
        if j >= end:
            break
        if s[j] in "\r\n":  # a second line break inside a key list is just white space here
            j += 1
            continue
        if s[j] == ",":
            j += 1
            continue
        m = _KEY_SEGMENT.match(s, j, end)
        if m is None:
            raise ScanError("unexpected character in the key list", j)
        keys.append(KeyRef(m.group(), m.start(), m.end()))
        j = m.end()
    return tuple(keys)


def _inner(s: str, span: tuple[int, int] | None) -> str | None:
    return None if span is None else s[span[0] + 1 : span[1] - 1]


# ---------------------------------------------------------------------------------------------
# result types
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class KeyRef:
    """One citation key and its code-point span ``[start, end)`` in the decoded text."""

    key: str
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class CiteCommand:
    """One citation command as written.

    ``status``: ``active`` (typeset), ``definition`` (inside a ``\\newcommand``/``\\def``
    body), ``disabled`` (inside ``\\iffalse ... \\fi``) or ``after_end`` (after
    ``\\end{document}``, or after the line holding ``\\endinput``: LaTeX never reads it).
    Only active commands with ``writes_citation`` become citation occurrences; key migration
    may rewrite all of them.
    ``prenote``/``postnote`` are the raw LaTeX notes (for multicite commands the global
    ``(pre)(post)`` notes). ``key_groups`` holds one tuple per braced key list (several for
    multicite commands).
    """

    name: str
    star: bool
    kind: CiteKind
    target: str | None
    keys: tuple[KeyRef, ...]
    key_groups: tuple[tuple[KeyRef, ...], ...]
    prenote: str | None
    postnote: str | None
    start: int
    end: int
    status: CommandStatus
    writes_citation: bool
    context: ContextKind

    @property
    def key_names(self) -> tuple[str, ...]:
        return tuple(k.key for k in self.keys)


@dataclass(frozen=True, slots=True)
class CiteWrapper:
    """A user macro that wraps a citation command (``\\newcommand{\\mycite}[1]{\\cite{#1}}``).

    ``argspec`` lists the wrapper's arguments (``o`` optional, ``m`` mandatory, ``s`` star);
    ``key_arg`` is the 1-based argument holding the keys, or None when the keys are fixed
    in the body (``fixed_keys``).
    """

    name: str
    target: str
    argspec: tuple[Literal["o", "m", "s"], ...]
    key_arg: int | None
    fixed_keys: tuple[str, ...]
    start: int


@dataclass(frozen=True, slots=True)
class IncludeRef:
    """``\\input``/``\\include``/``\\subfile``/``\\import`` with the target as written."""

    kind: IncludeKind
    target: str
    directory: str | None
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class BibResource:
    """One database named by ``\\bibliography{a,b}`` (one per name) or ``\\addbibresource``."""

    command: str
    name: str
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class PackageUse:
    """``\\usepackage[options]{name}`` (one per package name); options split at commas."""

    name: str
    options: tuple[str, ...]
    start: int

    def option(self, key: str) -> str | None:
        """The value of ``key=value`` (last one wins), or None."""
        value: str | None = None
        for opt in self.options:
            k, sep, v = opt.partition("=")
            if sep and k.strip() == key:
                value = v.strip()
        return value


@dataclass(frozen=True, slots=True)
class TexBibItem:
    """A ``\\bibitem[label]{key}`` of a hand-written ``thebibliography``; ``raw`` is its text."""

    key: str
    label: str | None
    raw: str
    start: int
    end: int
    key_start: int
    key_end: int


@dataclass(frozen=True, slots=True)
class TexDirective:
    """An inline suppression directive with the key of the ``\\bibitem`` that follows it."""

    directive: SuppressionDirective
    target_key: str | None


@dataclass(frozen=True, slots=True)
class _Region:
    start: int
    end: int
    kind: str


@dataclass(slots=True)
class _Lex:
    """Output of the fallback lexer."""

    controls: list[tuple[int, str]] = field(default_factory=list)  # (offset of '\', name)
    comments: list[_Region] = field(default_factory=list)
    opaque: list[_Region] = field(default_factory=list)  # verbatim envs and verbatim macro args
    disabled: list[_Region] = field(default_factory=list)  # \iffalse ... \fi
    envs: list[_Region] = field(default_factory=list)  # environment spans (begin .. end)
    unmatched_braces: list[int] = field(default_factory=list)
    unterminated_envs: list[tuple[str, int]] = field(default_factory=list)


# ---------------------------------------------------------------------------------------------
# verbatim extents (shared by the lexer and the pylatexenc database)
# ---------------------------------------------------------------------------------------------


def _verb_macro_end(s: str, i: int, name: str) -> int:
    """``i`` is just after the macro name; the offset after its verbatim argument.

    ``\\verb*|x|``, ``\\Verb[opts]|x|``, ``\\lstinline[opts]{x}`` or ``|x|``,
    ``\\mintinline[opts]{lang}{x}`` or ``{lang}|x|``, ``\\url{x}``/``\\url|x|``. A missing
    closing delimiter ends at the line end (LaTeX reports an error there).
    """
    n = len(s)
    j = i
    if name == "verb" and j < n and s[j] == "*":
        j += 1
    if name in ("Verb", "lstinline", "mintinline"):
        k = j
        while k < n and s[k] in " \t":
            k += 1
        if k < n and s[k] == "[":
            close = s.find("]", k)
            j = n if close < 0 else close + 1
    if name == "mintinline":
        k = j
        while k < n and s[k] in " \t":
            k += 1
        if k < n and s[k] == "{":
            close = s.find("}", k)
            j = n if close < 0 else close + 1
    if name in ("url", "path", "nolinkurl", "lstinline", "mintinline"):
        k = j
        while k < n and s[k] in " \t":
            k += 1
        j = k
    if j >= n:
        return n
    delim = s[j]
    if delim in "\r\n":
        return j
    line_end = s.find("\n", j)
    line_end = n if line_end < 0 else line_end
    if delim == "{":
        depth = 0
        k = j
        while k < n:
            c = s[k]
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    return k + 1
            k += 1
        return n
    close = s.find(delim, j + 1, line_end)
    return line_end if close < 0 else close + 1


def _href_end(s: str, i: int) -> int:
    """``\\href{url}{text}``: the offset after the (verbatim) url argument."""
    j = i
    n = len(s)
    while j < n and s[j] in " \t":
        j += 1
    if j >= n or s[j] != "{":
        return i
    depth = 0
    k = j
    while k < n:
        c = s[k]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return k + 1
        k += 1
    return n


def _env_end(s: str, i: int, env: str) -> tuple[int, int] | None:
    """``(offset of '\\end{env}', offset after it)`` searching from ``i``, or None."""
    marker = "\\end{" + env + "}"
    k = s.find(marker, i)
    if k < 0:
        return None
    return k, k + len(marker)


# ---------------------------------------------------------------------------------------------
# fallback lexer
# ---------------------------------------------------------------------------------------------


def _read_env_name(s: str, i: int) -> tuple[str, int] | None:
    """``{name}`` after optional spaces at ``i``: ``(name, offset after '}')``."""
    j = i
    while j < len(s) and s[j] in " \t":
        j += 1
    if j >= len(s) or s[j] != "{":
        return None
    k = s.find("}", j + 1)
    if k < 0:
        return None
    name = s[j + 1 : k].strip()
    if not name or "\n" in name or "{" in name:
        return None
    return name, k + 1


def _find_fi(s: str, i: int, conditionals: frozenset[str]) -> int | None:
    """The offset after the ``\\fi`` matching an ``\\iffalse`` whose name ends at ``i``."""
    depth = 1
    n = len(s)
    j = i
    while j < n:
        c = s[j]
        if c == "%":
            k = s.find("\n", j)
            j = n if k < 0 else k + 1
            continue
        if c == "\\":
            m = _LETTER.match(s, j + 1)
            if m is None:
                j += 2
                continue
            name = m.group()
            if name in conditionals:
                depth += 1
            elif name == "fi":
                depth -= 1
                if depth == 0:
                    return m.end()
            j = m.end()
            continue
        j += 1
    return None


def _lex(s: str, verbatim_envs: frozenset[str], conditionals: frozenset[str]) -> _Lex:
    out = _Lex()
    n = len(s)
    braces: list[int] = []
    env_stack: list[tuple[str, int]] = []
    i = 0
    while i < n:
        c = s[i]
        if c == "%":
            k = s.find("\n", i)
            end = n if k < 0 else k
            out.comments.append(_Region(i, end, "comment"))
            i = end
            continue
        if c == "{":
            braces.append(i)
            i += 1
            continue
        if c == "}":
            if braces:
                braces.pop()
            else:
                out.unmatched_braces.append(i)
            i += 1
            continue
        if c != "\\":
            i += 1
            continue
        m = _LETTER.match(s, i + 1)
        if m is None:  # control symbol: \%, \{, \\ ...
            i += 2
            continue
        name = m.group()
        after = m.end()
        if name in VERBATIM_MACROS:
            end = _verb_macro_end(s, after, name)
            out.opaque.append(_Region(i, end, name))
            i = end
            continue
        if name == _HREF:
            end = _href_end(s, after)
            out.controls.append((i, name))
            if end > after:
                out.opaque.append(_Region(after, end, name))
            i = end
            continue
        if name == "iffalse":
            fi = _find_fi(s, after, conditionals)
            if fi is not None:  # lexed as usual; commands inside are marked disabled
                out.disabled.append(_Region(i, fi, "iffalse"))
        if name == "begin":
            env = _read_env_name(s, after)
            if env is not None:
                env_name, env_after = env
                if env_name in verbatim_envs:
                    found = _env_end(s, env_after, env_name)
                    if found is None:
                        out.unterminated_envs.append((env_name, i))
                        out.opaque.append(_Region(i, n, env_name))
                        i = n
                    else:
                        out.opaque.append(_Region(i, found[1], env_name))
                        out.envs.append(_Region(i, found[1], env_name))
                        i = found[1]
                    continue
                env_stack.append((env_name, i))
                out.controls.append((i, name))
                i = env_after
                continue
        if name == "end":
            env = _read_env_name(s, after)
            if env is not None:
                env_name, env_after = env
                for depth in range(len(env_stack) - 1, -1, -1):
                    if env_stack[depth][0] == env_name:
                        out.envs.append(_Region(env_stack[depth][1], env_after, env_name))
                        del env_stack[depth:]
                        break
                out.controls.append((i, name))
                i = env_after
                continue
        out.controls.append((i, name))
        i = after
    out.unmatched_braces.extend(braces)
    out.unmatched_braces.sort()
    return out


class _Regions:
    """Sorted, possibly nested regions with containment queries."""

    def __init__(self, regions: list[_Region]) -> None:
        self._regions = sorted(regions, key=lambda r: (r.start, -r.end))
        self._starts = [r.start for r in self._regions]

    def containing(self, pos: int) -> list[_Region]:
        hi = bisect_right(self._starts, pos)
        return [r for r in self._regions[:hi] if r.start <= pos < r.end]

    def contains(self, pos: int) -> bool:
        return bool(self.containing(pos))

    def innermost(self, pos: int) -> _Region | None:
        found = self.containing(pos)
        if not found:
            return None
        return min(found, key=lambda r: (r.end - r.start, r.start))


# ---------------------------------------------------------------------------------------------
# pylatexenc front end
# ---------------------------------------------------------------------------------------------


class _OpaqueArgs(MacroStandardArgsParser):  # type: ignore[misc]
    """Verbatim content for pylatexenc, using the same extents as the fallback lexer.

    pylatexenc 2.11's ``VerbatimArgsParser('verbatim-environment')`` searches for a
    hard-coded ``\\end{verbatim}`` (docs/research/11 section 6.1); this parser searches for the
    environment's own ``\\end{name}`` and reads verbatim macro arguments like the lexer.
    """

    def __init__(self, kind: Literal["env", "macro", "href"], name: str) -> None:
        super().__init__(argspec="")
        self._kind = kind
        self._name = name

    def parse_args(self, w: Any, pos: int, parsing_state: Any = None) -> tuple[Any, int, int]:
        s: str = w.s
        if self._kind == "env":
            found = _env_end(s, pos, self._name)
            if found is None:
                raise _lw.LatexWalkerParseError(s=s, pos=pos, msg="unterminated verbatim environment")
            end = found[0]
        elif self._kind == "href":
            end = _href_end(s, pos)
        else:
            end = _verb_macro_end(s, pos, self._name)
        node = w.make_node(
            _lw.LatexCharsNode, parsing_state=parsing_state, chars=s[pos:end], pos=pos, len=end - pos
        )
        return ParsedVerbatimArgs(verbatim_chars_node=node), pos, end - pos


def _walker_db(cite_names: tuple[str, ...], verbatim_envs: tuple[str, ...]) -> Any:
    db = get_default_latex_context_db()
    db.add_context_category(
        "citeproof-verbatim",
        prepend=True,
        environments=[EnvironmentSpec(e, args_parser=_OpaqueArgs("env", e)) for e in verbatim_envs],
        macros=[
            *(MacroSpec(m, args_parser=_OpaqueArgs("macro", m)) for m in VERBATIM_MACROS),
            MacroSpec(_HREF, args_parser=_OpaqueArgs("href", _HREF)),
        ],
    )
    db.add_context_category("citeproof-cite", prepend=True, macros=[MacroSpec(m, "") for m in cite_names])
    return db


def _walk_macros(nodes: Any) -> Iterator[Any]:
    """Every macro node, depth first in source order, without recursion."""
    stack: list[Iterator[Any]] = [iter(nodes or [])]
    while stack:
        node = next(stack[-1], StopIteration)
        if node is StopIteration:
            stack.pop()
            continue
        if node is None:
            continue
        children: list[Any] = []
        if isinstance(node, LatexMacroNode):
            yield node
            if node.nodeargd is not None and node.nodeargd.argnlist:
                children = list(node.nodeargd.argnlist)
        elif isinstance(node, LatexEnvironmentNode):
            if node.nodeargd is not None and node.nodeargd.argnlist:
                children.extend(node.nodeargd.argnlist)
            children.extend(node.nodelist or [])
        elif isinstance(node, (LatexGroupNode, LatexMathNode)):
            children = list(node.nodelist or [])
        if children:
            stack.append(iter(children))


def _parser_positions(
    s: str, names: frozenset[str], verbatim_envs: tuple[str, ...]
) -> tuple[int, ...] | None:
    """Offsets of cite-family macros found by pylatexenc; None when the parser fails."""
    try:
        walker = LatexWalker(
            s, latex_context=_walker_db(tuple(sorted(names)), verbatim_envs), tolerant_parsing=True
        )
        nodes = walker.get_latex_nodes()[0]
        return tuple(sorted({n.pos for n in _walk_macros(nodes) if n.macroname in names}))
    except Exception:  # any parser failure falls back to the lexer and is reported
        return None


# ---------------------------------------------------------------------------------------------
# the scanner
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TexScan:
    """Everything extracted from one LaTeX source file."""

    artifact_id: str
    path: str | None
    text: str
    encoding: str
    commands: tuple[CiteCommand, ...]
    wrappers: tuple[CiteWrapper, ...]
    includes: tuple[IncludeRef, ...]
    bib_resources: tuple[BibResource, ...]
    bibliography_styles: tuple[tuple[str, int], ...]
    packages: tuple[PackageUse, ...]
    authors: tuple[Person, ...]
    author_start: int | None
    bibitems: tuple[TexBibItem, ...]
    directives: tuple[TexDirective, ...]
    diagnostics: tuple[Diagnostic, ...]
    index: TextIndex = field(repr=False, compare=False)
    #: Offset where LaTeX stops reading this file (``\\end{document}`` or the line end after
    #: ``\\endinput``), or None when the whole file is read.
    read_end: int | None = None
    #: True when ``read_end`` comes from ``\\end{document}``: the whole document ends here.
    ends_document: bool = False

    # -- derived views ------------------------------------------------------------------------

    @property
    def citations(self) -> tuple[CiteCommand, ...]:
        """Active commands that write citations, in source order."""
        return tuple(c for c in self.commands if c.status == "active" and c.writes_citation and c.keys)

    def cited_keys(self) -> tuple[str, ...]:
        """Every cited key in source order (``*`` for ``\\nocite{*}``), repeats included."""
        return tuple(k.key for c in self.citations for k in c.keys)

    def location(self, start: int, end: int, logical: str | None = None) -> SourceLocation:
        return self.index.location(start, end, artifact_id=self.artifact_id, path=self.path, logical=logical)

    def occurrences(self, first_ordinal: int = 0) -> tuple[CitationOccurrence, ...]:
        """One :class:`CitationOccurrence` per citing command (``via = latex_command``).

        Ordinals are consecutive from ``first_ordinal`` in source order; ``keys`` keep the
        written order (``*`` stands for ``\\nocite{*}``).
        """
        prefix = self.artifact_id[:16]
        return tuple(
            CitationOccurrence(
                occurrence_id=f"{prefix}:c{first_ordinal + n}",
                via=CitationVia.LATEX_COMMAND,
                command=c.name,
                keys=c.key_names,
                prenote=c.prenote.strip() or None if c.prenote is not None else None,
                postnote=c.postnote.strip() or None if c.postnote is not None else None,
                context=c.context,
                location=self.location(c.start, c.end),
            )
            for n, c in enumerate(self.citations)
        )

    def author_provenance(self) -> Provenance | None:
        """Provenance of :attr:`authors` (``input``, located at the first ``\\author``)."""
        if not self.authors or self.author_start is None:
            return None
        return Provenance(
            kind=ProvenanceKind.INPUT,
            location=self.location(self.author_start, self.author_start + len("\\author")),
        )

    @property
    def bibliography_style(self) -> str | None:
        """The style of the last ``\\bibliographystyle`` (the one bibtex reads)."""
        return self.bibliography_styles[-1][0] if self.bibliography_styles else None

    def package(self, name: str) -> PackageUse | None:
        for p in self.packages:
            if p.name == name:
                return p
        return None


class _Scanner:
    def __init__(
        self,
        data: bytes | str,
        artifact_id: str | None,
        path: str | None,
        extra_cite_macros: Mapping[str, CiteKind],
    ) -> None:
        self.text, self.encoding, fallback = decode_source(data)
        raw = data if isinstance(data, bytes) else data.encode("utf-8", errors="surrogateescape")
        self.artifact_id = artifact_id or sha256_hex(raw)
        self.path = path
        self.index = TextIndex(self.text, self.encoding)
        self.diagnostics: list[Diagnostic] = []
        if fallback:
            self.diag("tex.encoding_fallback", {"encoding": "latin-1"}, 0, 0)
        self.signatures: dict[str, CiteSignature] = dict(CITE_SIGNATURES)
        for name, kind in sorted(extra_cite_macros.items()):
            self.signatures[name] = CiteSignature(kind, writes_citation=kind != "alias")
        self.wrappers: dict[str, CiteWrapper] = {}
        self.read_end: int | None = None
        self.ends_document = False

    # -- helpers ------------------------------------------------------------------------------

    def loc(self, start: int, end: int) -> SourceLocation:
        return self.index.location(start, end, artifact_id=self.artifact_id, path=self.path)

    def diag(self, code: str, args: Mapping[str, str], start: int, end: int) -> None:
        self.diagnostics.append(diagnostic(code, args, self.loc(start, end)))

    def line(self, pos: int) -> str:
        return str(self.index.line(pos))

    # -- main ---------------------------------------------------------------------------------

    def run(self) -> TexScan:
        s = self.text
        conditionals = frozenset({*_PRIMITIVE_IFS, *_NEWIF.findall(s)})
        verbatim_envs = frozenset(VERBATIM_ENVIRONMENTS)
        lex = _lex(s, verbatim_envs, conditionals)
        extra_envs = self._declared_verbatim_envs(lex)
        if extra_envs - verbatim_envs:
            verbatim_envs = verbatim_envs | extra_envs
            lex = _lex(s, verbatim_envs, conditionals)
        self.lex = lex
        self.disabled = _Regions(lex.disabled)
        self.comment_regions = _Regions(lex.comments)
        definitions = self._definitions(lex)
        self.definition_regions = _Regions(definitions)
        self.contexts = _Regions(self._context_regions(lex))
        self.read_end, self.ends_document = self._read_end(lex)

        for pos in lex.unmatched_braces[:_LINE_LIMIT_DIAGS]:
            self.diag("tex.unbalanced_braces", {"line": self.line(pos)}, pos, pos + 1)
        for env_name, pos in lex.unterminated_envs:
            self.diag(
                "tex.unterminated_environment",
                {"environment": safe_arg(env_name), "line": self.line(pos)},
                pos,
                len(s),
            )

        commands = self._commands(lex, verbatim_envs)
        self._unknown_cite_commands(lex)
        bibitems = self._bibitems(lex)
        authors, author_start = self._authors(lex)
        return TexScan(
            artifact_id=self.artifact_id,
            path=self.path,
            text=s,
            encoding=self.encoding,
            commands=commands,
            wrappers=tuple(sorted(self.wrappers.values(), key=lambda w: (w.start, w.name))),
            includes=self._includes(lex),
            bib_resources=self._bib_resources(lex),
            bibliography_styles=self._bibliography_styles(lex),
            packages=self._packages(lex),
            authors=authors,
            author_start=author_start,
            bibitems=bibitems,
            directives=self._directives(bibitems),
            diagnostics=tuple(self.diagnostics),
            index=self.index,
            read_end=self.read_end,
            ends_document=self.ends_document,
        )

    def _read_end(self, lex: _Lex) -> tuple[int | None, bool]:
        """Where LaTeX stops reading: ``\\end{document}`` ends the document at once;
        ``\\endinput`` ends the file after the rest of its line."""
        s = self.text
        for pos, name in lex.controls:
            if name not in ("end", "endinput"):
                continue
            if self.disabled.contains(pos) or self.definition_regions.contains(pos):
                continue
            if name == "end":
                env = _read_env_name(s, pos + len("\\end"))
                if env is not None and env[0] == "document":
                    return pos, True
                continue
            eol = s.find("\n", pos)
            return (len(s) if eol < 0 else eol), False
        return None, False

    def _after_end(self, pos: int) -> bool:
        return self.read_end is not None and pos >= self.read_end

    def _active(self, pos: int) -> bool:
        return (
            not self.disabled.contains(pos)
            and not self.definition_regions.contains(pos)
            and not self._after_end(pos)
        )

    def _controls(self, lex: _Lex, names: frozenset[str]) -> Iterator[tuple[int, str]]:
        for pos, name in lex.controls:
            if name in names and self._active(pos):
                yield pos, name

    # -- verbatim environment declarations ----------------------------------------------------

    def _declared_verbatim_envs(self, lex: _Lex) -> frozenset[str]:
        """``\\excludecomment{x}``, ``\\DefineVerbatimEnvironment{x}``, ``\\lstnewenvironment{x}``,
        ``\\newminted``-style declarations add verbatim-like environments."""
        s = self.text
        found: set[str] = set()
        for pos, name in lex.controls:
            if name in ("excludecomment", "DefineVerbatimEnvironment", "lstnewenvironment", "newtcblisting"):
                try:
                    lb, rb = _mandatory(s, pos + 1 + len(name))
                except ScanError:
                    continue
                env = s[lb + 1 : rb - 1].strip()
                if env and _LETTER.fullmatch(env.rstrip("*")):
                    found.add(env)
        return frozenset(sorted(found))

    # -- definitions and wrappers -------------------------------------------------------------

    def _definitions(self, lex: _Lex) -> list[_Region]:
        """Regions of macro definitions; registers cite wrappers found in their bodies."""
        regions: list[_Region] = []
        for pos, name in lex.controls:
            if self.disabled.contains(pos) or any(r.start < pos < r.end for r in regions):
                continue
            after = pos + 1 + len(name)
            try:
                if name in _DEF_NEWCOMMAND:
                    region = self._newcommand(pos, after)
                elif name in _DEF_TEX:
                    region = self._texdef(pos, after)
                elif name in _DEF_XPARSE:
                    region = self._xparse(pos, after)
                elif name in _DEF_OTHER:
                    region = self._groups_definition(pos, after, _DEF_OTHER[name])
                else:
                    continue
            except ScanError:
                continue
            if region is not None:
                regions.append(region)
        return regions

    def _macro_name_arg(self, i: int) -> tuple[str, int] | None:
        """``{\\name}`` or ``\\name`` after spaces: ``(name, next offset)``."""
        s = self.text
        j = skip_space(s, i)
        if j < len(s) and s[j] == "{":
            k = match_delimited(s, j, "{", "}")
            inner = s[j + 1 : k - 1].strip()
            m = re.fullmatch(r"\\([A-Za-z@]+)", inner)
            return (m.group(1), k) if m else None
        m = re.compile(r"\\([A-Za-z@]+)").match(s, j)
        return (m.group(1), m.end()) if m else None

    def _newcommand(self, pos: int, after: int) -> _Region | None:
        s = self.text
        i = after
        if i < len(s) and s[i] == "*":
            i += 1
        named = self._macro_name_arg(i)
        if named is None:
            return None
        wname, i = named
        nargs_span, i = _optional(s, i)
        nargs = 0
        if nargs_span is not None:
            text = s[nargs_span[0] + 1 : nargs_span[1] - 1].strip()
            if not text.isdigit():
                return None
            nargs = int(text)
        default_span, i = _optional(s, i)
        lb, rb = _mandatory(s, i)
        spec: list[Literal["o", "m", "s"]] = ["m"] * nargs
        if default_span is not None and nargs:
            spec[0] = "o"
        self._register_wrapper(wname, tuple(spec), lb, rb, pos)
        return _Region(pos, rb, "definition")

    def _texdef(self, pos: int, after: int) -> _Region | None:
        s = self.text
        m = re.compile(r"\s*\\([A-Za-z@]+)").match(s, after)
        if m is None:
            return None
        wname = m.group(1)
        brace = s.find("{", m.end())
        if brace < 0:
            return None
        params = s[m.end() : brace]
        rb = match_delimited(s, brace, "{", "}")
        if re.fullmatch(r"(?:#[1-9])*", params.strip()) and "\n" not in params:
            count = len(re.findall(r"#[1-9]", params))
            spec: tuple[Literal["o", "m", "s"], ...] = tuple("m" for _ in range(count))
            self._register_wrapper(wname, spec, brace, rb, pos)
        return _Region(pos, rb, "definition")

    def _xparse(self, pos: int, after: int) -> _Region | None:
        s = self.text
        named = self._macro_name_arg(after)
        if named is None:
            return None
        wname, i = named
        slb, srb = _mandatory(s, i)
        lb, rb = _mandatory(s, srb)
        tokens = s[slb + 1 : srb - 1].split()
        spec: list[Literal["o", "m", "s"]] = []
        simple = True
        for t in tokens:
            if t in ("m", "o", "s"):
                spec.append(t)  # type: ignore[arg-type]
            else:
                simple = False
        if simple:
            self._register_wrapper(wname, tuple(spec), lb, rb, pos)
        return _Region(pos, rb, "definition")

    def _groups_definition(self, pos: int, after: int, groups: int) -> _Region | None:
        s = self.text
        i = after
        if i < len(s) and s[i] == "*":
            i += 1
        end = i
        for _ in range(groups):
            while True:
                span, nxt = _optional(s, end)
                if span is None:
                    break
                end = nxt
            j = skip_space(s, end)
            if j >= len(s) or s[j] != "{":
                break
            end = match_delimited(s, j, "{", "}")
        return _Region(pos, end, "definition") if end > i else None

    def _register_wrapper(
        self, wname: str, spec: tuple[Literal["o", "m", "s"], ...], lb: int, rb: int, pos: int
    ) -> None:
        """Register ``wname`` when the body ``text[lb:rb]`` contains a citation command."""
        if wname in self.signatures:
            return
        for cpos, cname in self.lex.controls:
            if not lb < cpos < rb:
                continue
            known = cname in self.signatures or cname in self.wrappers
            if not known:
                continue
            try:
                cmd = self._scan_command(cpos, cname, "definition", "body")
            except ScanError:
                return
            keys = cmd.key_names
            if not keys or not cmd.writes_citation:
                return
            key_arg: int | None = None
            fixed: tuple[str, ...] = ()
            if len(keys) == 1 and re.fullmatch(r"#[1-9]", keys[0]):
                key_arg = int(keys[0][1])
                if key_arg > len(spec):
                    return
            elif any("#" in k for k in keys):
                return
            else:
                fixed = keys
            target = cmd.target or cmd.name
            self.wrappers[wname] = CiteWrapper(wname, target, spec, key_arg, fixed, pos)
            self.diag(
                "tex.macro_cite_command",
                {"command": "\\" + wname, "target": "\\" + target, "line": self.line(pos)},
                pos,
                rb,
            )
            return

    # -- contexts -----------------------------------------------------------------------------

    def _context_regions(self, lex: _Lex) -> list[_Region]:
        s = self.text
        regions: list[_Region] = [_Region(r.start, r.end, "table") for r in lex.envs if r.kind in _TABLE_ENVS]
        for pos, name in lex.controls:
            kind: str | None = None
            skip_first = False
            if name in _FOOTNOTE_MACROS:
                kind = "footnote"
            elif name in _CAPTION_MACROS:
                kind = "caption"
            elif name == "captionof":
                kind, skip_first = "caption", True
            elif name in _HEADING_MACROS:
                kind = "heading"
            if kind is None:
                continue
            i = pos + 1 + len(name)
            try:
                if i < len(s) and s[i] == "*":
                    i += 1
                if skip_first:
                    _, i = _mandatory(s, i)
                while True:
                    span, nxt = _optional(s, i)
                    if span is None:
                        break
                    regions.append(_Region(span[0], span[1], kind))
                    i = nxt
                lb, rb = _mandatory(s, i)
            except ScanError:
                continue
            regions.append(_Region(lb, rb, kind))
        return regions

    def _context(self, pos: int, name: str) -> ContextKind:
        if name in _FOOT_CITES:
            return "footnote"
        region = self.contexts.innermost(pos)
        if region is None:
            return "body"
        kind = region.kind
        if kind == "footnote":
            return "footnote"
        if kind == "caption":
            return "caption"
        if kind == "table":
            return "table"
        return "heading"

    # -- citation commands --------------------------------------------------------------------

    def _commands(self, lex: _Lex, verbatim_envs: frozenset[str]) -> tuple[CiteCommand, ...]:
        s = self.text
        names = frozenset({*self.signatures, *self.wrappers})
        lexer_all = {pos: name for pos, name in lex.controls if name in names}
        parser = _parser_positions(s, names, tuple(sorted(verbatim_envs)))
        positions = set(lexer_all)
        if parser is None:
            self.diag(
                "tex.scanner_disagreement",
                {"line": "1", "detail": "the LaTeX parser failed; the fallback scanner result was used"},
                0,
                0,
            )
        else:
            semantic = [p for p in parser if self._active(p)]
            lexer_active = {p for p in lexer_all if self._active(p)}
            for p in sorted(set(semantic) ^ lexer_active):
                m = _LETTER.match(s, p + 1)
                if m is None or m.group() not in names:
                    continue
                only = "parser" if p in semantic else "fallback scanner"
                self.diag(
                    "tex.scanner_disagreement",
                    {"line": self.line(p), "detail": f"\\{m.group()} found only by the {only}"},
                    p,
                    m.end(),
                )
                positions.add(p)
        commands: list[CiteCommand] = []
        for pos in sorted(positions):
            m = _LETTER.match(s, pos + 1)
            if m is None:
                continue
            name = m.group()
            if self._after_end(pos):
                status: CommandStatus = "after_end"
            elif self.disabled.contains(pos):
                status = "disabled"
            elif self.definition_regions.contains(pos):
                status = "definition"
            else:
                status = "active"
            try:
                cmd = self._scan_command(pos, name, status, self._context(pos, name))
            except ScanError as err:
                if status == "active":
                    self.diag(
                        "tex.malformed_cite_command",
                        {"command": "\\" + name, "line": self.line(pos), "reason": err.reason},
                        pos,
                        m.end(),
                    )
                continue
            if status != "active":
                keys = tuple(k for k in cmd.keys if "#" not in k.key)
                groups = tuple(tuple(k for k in g if "#" not in k.key) for g in cmd.key_groups)
                cmd = _replace_keys(cmd, keys, groups)
            elif not cmd.keys:
                self.diag(
                    "tex.malformed_cite_command",
                    {"command": "\\" + name, "line": self.line(pos), "reason": "empty key list"},
                    pos,
                    cmd.end,
                )
            commands.append(cmd)
        return tuple(commands)

    def _scan_command(self, pos: int, name: str, status: CommandStatus, context: ContextKind) -> CiteCommand:
        s = self.text
        i = pos + 1 + len(name)
        wrapper = self.wrappers.get(name)
        if wrapper is not None and name not in self.signatures:
            return self._scan_wrapper(pos, wrapper, status, context)
        sig = self.signatures[name]
        star = False
        j = skip_space(s, i)
        if j < len(s) and s[j] == "*":
            star, i = True, j + 1
        notes: list[tuple[int, int]] = []
        groups: list[tuple[KeyRef, ...]] = []
        if sig.kind == "std":
            for _ in range(2):
                span, i = _optional(s, i)
                if span is None:
                    break
                notes.append(span)
            lb, i = _mandatory(s, i)
            groups.append(split_keys(s, lb, i))
        elif sig.kind == "multi":
            for _ in range(2):
                span, i = _optional(s, i, "(", ")")
                if span is None:
                    break
                notes.append(span)
            while True:
                k = i
                for _ in range(2):
                    span, k = _optional(s, k)
                    if span is None:
                        break
                j = skip_space(s, k)
                if j < len(s) and s[j] == "{":
                    lb, i = _mandatory(s, k)
                    groups.append(split_keys(s, lb, i))
                else:
                    break
            if not groups:
                raise ScanError("missing braced argument", i)
        elif sig.kind == "vol":
            span, i = _optional(s, i)
            if span is not None:
                notes.append(span)
            _, i = _mandatory(s, i)  # volume
            span, i = _optional(s, i)  # pages: the postnote
            if span is not None:
                notes.append(span)
            lb, i = _mandatory(s, i)
            groups.append(split_keys(s, lb, i))
        elif sig.kind == "field":
            for _ in range(2):
                span, i = _optional(s, i)
                if span is None:
                    break
                notes.append(span)
            lb, i = _mandatory(s, i)
            groups.append(split_keys(s, lb, i))
            _, i = _optional(s, i)
            _, i = _mandatory(s, i)
        else:  # alias: \defcitealias{key}{text}
            lb, i = _mandatory(s, i)
            groups.append(split_keys(s, lb, i))
            _, i = _mandatory(s, i)
        prenote: str | None = None
        postnote: str | None = None
        if len(notes) == 1:
            postnote = _inner(s, notes[0])
        elif len(notes) == 2:
            prenote, postnote = _inner(s, notes[0]), _inner(s, notes[1])
        keys = tuple(k for g in groups for k in g)
        return CiteCommand(
            name=name,
            star=star,
            kind=sig.kind,
            target=None,
            keys=keys,
            key_groups=tuple(groups),
            prenote=prenote,
            postnote=postnote,
            start=pos,
            end=i,
            status=status,
            writes_citation=sig.writes_citation,
            context=context,
        )

    def _scan_wrapper(
        self, pos: int, w: CiteWrapper, status: CommandStatus, context: ContextKind
    ) -> CiteCommand:
        s = self.text
        i = pos + 1 + len(w.name)
        star = False
        keys: tuple[KeyRef, ...] = ()
        for n, kind in enumerate(w.argspec, start=1):
            span: tuple[int, int] | None
            if kind == "s":
                j = skip_space(s, i)
                if j < len(s) and s[j] == "*":
                    star, i = True, j + 1
                continue
            if kind == "o":
                span, i = _optional(s, i)
            else:
                lb, i = _mandatory(s, i)
                span = (lb, i)
            if n == w.key_arg and span is not None:
                keys = split_keys(s, span[0], span[1])
        if w.key_arg is None:
            keys = tuple(KeyRef(k, pos, i) for k in w.fixed_keys)
        if w.key_arg is not None and w.argspec[w.key_arg - 1] == "m" and not keys:
            keys = ()
        return CiteCommand(
            name=w.name,
            star=star,
            kind="wrapper",
            target=w.target,
            keys=keys,
            key_groups=(keys,),
            prenote=None,
            postnote=None,
            start=pos,
            end=i,
            status=status,
            writes_citation=True,
            context=context if w.target not in _FOOT_CITES else "footnote",
        )

    def _unknown_cite_commands(self, lex: _Lex) -> None:
        seen: set[str] = set()
        known = {*self.signatures, *self.wrappers}
        for pos, name in lex.controls:
            if (
                name in seen
                or name in known
                or name in _NON_KEY_CITE_MACROS
                or "cite" not in name.lower()
                or not self._active(pos)
            ):
                continue
            seen.add(name)
            self.diag(
                "tex.unknown_cite_command",
                {"command": "\\" + name, "line": self.line(pos)},
                pos,
                pos + 1 + len(name),
            )

    # -- includes, resources, styles, packages ------------------------------------------------

    def _includes(self, lex: _Lex) -> tuple[IncludeRef, ...]:
        s = self.text
        out: list[IncludeRef] = []
        for pos, name in self._controls(lex, _INCLUDE_MACROS):
            i = pos + 1 + len(name)
            try:
                directory: str | None = None
                if name in _DIRECTORY_INCLUDES:
                    if i < len(s) and s[i] == "*":
                        i += 1
                    dlb, i = _mandatory(s, i)
                    directory = s[dlb + 1 : i - 1].strip()
                j = skip_space(s, i)
                if j < len(s) and s[j] == "{":
                    lb, i = _mandatory(s, i)
                    target = s[lb + 1 : i - 1].strip()
                elif name == "input":  # TeX primitive syntax: \input file
                    m = re.compile(r"[^\s{}%\\]+").match(s, j)
                    if m is None:
                        continue
                    target, i = m.group(), m.end()
                else:
                    continue
            except ScanError:
                continue
            if target:
                out.append(IncludeRef(name, target, directory, pos, i))  # type: ignore[arg-type]
        return tuple(out)

    def _bib_resources(self, lex: _Lex) -> tuple[BibResource, ...]:
        s = self.text
        out: list[BibResource] = []
        for pos, name in self._controls(lex, _BIB_RESOURCE_MACROS):
            i = pos + 1 + len(name)
            try:
                _, i = _optional(s, i)
                lb, i = _mandatory(s, i)
            except ScanError:
                continue
            inner = s[lb + 1 : i - 1]
            names = [p.strip() for p in inner.split(",")] if name == "bibliography" else [inner.strip()]
            out.extend(BibResource(name, n, pos, i) for n in names if n)
        return tuple(out)

    def _bibliography_styles(self, lex: _Lex) -> tuple[tuple[str, int], ...]:
        s = self.text
        out: list[tuple[str, int]] = []
        for pos, _name in self._controls(lex, frozenset({"bibliographystyle"})):
            try:
                lb, rb = _mandatory(s, pos + len("\\bibliographystyle"))
            except ScanError:
                continue
            style = s[lb + 1 : rb - 1].strip()
            if style:
                out.append((style, pos))
        return tuple(out)

    def _packages(self, lex: _Lex) -> tuple[PackageUse, ...]:
        s = self.text
        out: list[PackageUse] = []
        for pos, name in self._controls(lex, frozenset({"usepackage", "RequirePackage"})):
            i = pos + 1 + len(name)
            try:
                span, i = _optional(s, i)
                lb, i = _mandatory(s, i)
            except ScanError:
                continue
            options: tuple[str, ...] = ()
            if span is not None:
                raw = _strip_comments(s[span[0] + 1 : span[1] - 1])
                options = tuple(o.strip() for o in raw.split(",") if o.strip())
            for pkg in _strip_comments(s[lb + 1 : i - 1]).split(","):
                if pkg.strip():
                    out.append(PackageUse(pkg.strip(), options, pos))
        return tuple(out)

    # -- thebibliography ----------------------------------------------------------------------

    def _bibitems(self, lex: _Lex) -> tuple[TexBibItem, ...]:
        s = self.text
        envs = [r for r in lex.envs if r.kind == "thebibliography" and self._active(r.start)]
        out: list[TexBibItem] = []
        for env in envs:
            end_marker = s.rfind("\\end", env.start, env.end)
            items = [
                p for p, n in lex.controls if n == "bibitem" and env.start < p < env.end and self._active(p)
            ]
            for idx, pos in enumerate(items):
                i = pos + len("\\bibitem")
                try:
                    label_span, i = _optional(s, i)
                    lb, i = _mandatory(s, i)
                except ScanError:
                    self.diag(
                        "tex.malformed_cite_command",
                        {"command": "\\bibitem", "line": self.line(pos), "reason": "missing braced argument"},
                        pos,
                        pos + len("\\bibitem"),
                    )
                    continue
                key = s[lb + 1 : i - 1].strip()
                stop = items[idx + 1] if idx + 1 < len(items) else end_marker
                raw = _strip_comments(s[i:stop]).strip()
                key_start = lb + 1 + (len(s[lb + 1 : i - 1]) - len(s[lb + 1 : i - 1].lstrip()))
                out.append(
                    TexBibItem(
                        key=key,
                        label=_inner(s, label_span),
                        raw=raw,
                        start=pos,
                        end=max(stop, i),
                        key_start=key_start,
                        key_end=key_start + len(key),
                    )
                )
        return tuple(out)

    # -- \author -------------------------------------------------------------------------------

    def _authors(self, lex: _Lex) -> tuple[tuple[Person, ...], int | None]:
        s = self.text
        persons: list[Person] = []
        first: int | None = None
        for pos, name in self._controls(lex, _AUTHOR_MACROS):
            i = pos + 1 + len(name)
            try:
                _, i = _optional(s, i)
                lb, rb = _mandatory(s, i)
            except ScanError:
                continue
            names = _author_names(s[lb + 1 : rb - 1], single=name in _SINGLE_AUTHOR_MACROS)
            if names and first is None:
                first = pos
            persons.extend(names)
        return tuple(persons), first

    # -- suppression directives ---------------------------------------------------------------

    def _directives(self, bibitems: tuple[TexBibItem, ...]) -> tuple[TexDirective, ...]:
        s = self.text
        out: list[TexDirective] = []
        starts = [b.start for b in bibitems]
        for d in scan_directives(s, require_percent=True):
            pct = s.find("%", d.start, d.end)
            if pct < 0 or not any(r.start == pct for r in self.comment_regions.containing(pct)):
                continue
            nxt = bisect_left(starts, d.end)
            target = bibitems[nxt].key if nxt < len(bibitems) else None
            directive = SuppressionDirective(
                rule_ids=d.rule_ids,
                justification=d.justification,
                location=self.loc(d.start, d.end),
            )
            out.append(TexDirective(directive, target))
        return tuple(out)


def _replace_keys(
    cmd: CiteCommand, keys: tuple[KeyRef, ...], groups: tuple[tuple[KeyRef, ...], ...]
) -> CiteCommand:
    return CiteCommand(
        name=cmd.name,
        star=cmd.star,
        kind=cmd.kind,
        target=cmd.target,
        keys=keys,
        key_groups=groups,
        prenote=cmd.prenote,
        postnote=cmd.postnote,
        start=cmd.start,
        end=cmd.end,
        status=cmd.status,
        writes_citation=cmd.writes_citation,
        context=cmd.context,
    )


def _strip_comments(text: str) -> str:
    """Remove ``%`` comments (not ``\\%``) up to the line end."""
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == "\\" and i + 1 < n:
            out.append(text[i : i + 2])
            i += 2
            continue
        if c == "%":
            k = text.find("\n", i)
            i = n if k < 0 else k
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _drop_macros(text: str, names: frozenset[str]) -> str:
    """Remove ``\\name`` with its optional and braced arguments for every name in ``names``."""
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == "\\":
            m = _LETTER.match(text, i + 1)
            if m is not None and m.group() in names:
                j = m.end()
                if j < n and text[j] == "*":
                    j += 1
                try:
                    while True:
                        span, nxt = _optional(text, j)
                        if span is None:
                            break
                        j = nxt
                    k = skip_space(text, j)
                    if k < n and text[k] == "{":
                        j = match_delimited(text, k, "{", "}")
                except ScanError:
                    j = n
                out.append(" ")
                i = j
                continue
            if m is None:
                out.append(text[i : i + 2])
                i += 2
                continue
            out.append(text[i : m.end()])
            i = m.end()
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _split_top_level(text: str, separators: frozenset[str]) -> list[str]:
    """Split at ``\\and``-like control words and ``\\\\`` line breaks at brace depth 0.

    A line break starts the affiliation part of an author block, so the text after it up
    to the next separator is dropped.
    """
    blocks: list[str] = []
    cur: list[str] = []
    in_affiliation = False
    depth = 0
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        if c == "\\" and depth == 0:
            if text.startswith("\\\\", i):
                in_affiliation = True
                i += 2
                continue
            m = _LETTER.match(text, i + 1)
            if m is not None and m.group() in separators:
                blocks.append("".join(cur))
                cur = []
                in_affiliation = False
                i = m.end()
                continue
        if not in_affiliation:
            cur.append(c)
        i += 1
    blocks.append("".join(cur))
    return blocks


def _author_names(raw: str, *, single: bool = False) -> list[Person]:
    """Persons named in one ``\\author{...}`` argument (affiliations and notes dropped).

    ``single``: the argument is one name (no splitting at commas or ``and``)."""
    text = _strip_comments(raw)
    if "\\IEEEauthorblockN" in text:
        parts: list[str] = []
        for m in re.finditer(r"\\IEEEauthorblockN\s*\{", text):
            try:
                end = match_delimited(text, m.end() - 1, "{", "}")
            except ScanError:
                continue
            parts.append(text[m.end() : end - 1])
        text = "\\and ".join(parts)
    text = _drop_macros(text, _AUTHOR_DROP_MACROS)
    text = re.sub(r"\$[^$]*\$", " ", text)
    persons: list[Person] = []
    for block in _split_top_level(text, _AUTHOR_SEPARATORS):
        pieces = [block] if single else re.split(r",|\band\b|&", block)
        for piece in pieces:
            plain = latex_to_text(piece).strip(" .;:")
            if not plain or not any(ch.isalpha() for ch in plain):
                continue
            person = person_from_display(plain)
            if person is not None:
                persons.append(person)
    return persons


def scan_tex(
    data: bytes | str,
    *,
    artifact_id: str | None = None,
    path: str | None = None,
    extra_cite_macros: Mapping[str, CiteKind] | None = None,
) -> TexScan:
    """Scan one LaTeX source. ``artifact_id`` defaults to the SHA-256 of the bytes.

    ``extra_cite_macros`` declares further citation commands by signature kind
    (``{"mycite": "std"}``). Never raises on malformed LaTeX.
    """
    return _Scanner(data, artifact_id, path, extra_cite_macros or {}).run()


# ---------------------------------------------------------------------------------------------
# multi-file projects
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TexProject:
    """A main file and the files it includes, scanned once each.

    ``order`` lists ``(path, command index)`` for every citing command in document order:
    an included file's commands are spliced in at the include command (a file included
    twice contributes twice). ``scans`` are sorted by path.
    """

    main: str
    scans: tuple[TexScan, ...]
    order: tuple[tuple[str, int], ...]
    diagnostics: tuple[Diagnostic, ...]

    def scan(self, path: str) -> TexScan | None:
        for sc in self.scans:
            if sc.path == path:
                return sc
        return None

    def cited_keys(self) -> tuple[str, ...]:
        """Every cited key in document order, repeats included (``*`` for ``\\nocite{*}``)."""
        by_path = {sc.path: sc.citations for sc in self.scans}
        return tuple(k.key for p, n in self.order for k in by_path[p][n].keys)


def _normalize_rel(path: str) -> str | None:
    """A normalized project-relative POSIX path, or None if it leaves the project or is absolute."""
    if not path or path.startswith("/") or re.match(r"^[A-Za-z]:", path):
        return None
    norm = posixpath.normpath(path.replace("\\", "/"))
    if norm == ".." or norm.startswith("../") or norm == ".":
        return None
    return norm


def _candidates(base: str, target: str, kind: str) -> list[str]:
    joined = posixpath.join(base, target) if base else target
    if kind in ("include", "subincludefrom", "includefrom"):
        return [joined + ".tex"]
    if joined.endswith(".tex"):
        return [joined]
    return [joined + ".tex", joined]


def scan_project(
    main: str,
    files: Mapping[str, bytes | str],
    *,
    artifact_ids: Mapping[str, str] | None = None,
    extra_cite_macros: Mapping[str, CiteKind] | None = None,
    max_depth: int = 32,
    max_includes: int = 10_000,
    max_order: int = 1_000_000,
) -> TexProject:
    """Scan ``main`` and follow its includes among ``files`` (project-relative POSIX paths).

    Includes resolve like LaTeX run from the main file's directory: ``\\input{x}`` tries
    ``x.tex`` then ``x``; ``\\include{x}`` reads ``x.tex``; ``\\import{dir}{x}`` and
    ``\\subimport`` change the base directory for the imported file; ``\\subfile`` is tried
    relative to the including file first. A missing file gives ``tex.unreadable_include``,
    a cycle (or nesting deeper than ``max_depth``) ``tex.include_cycle``.

    Reading stops where LaTeX stops: at ``\\end{document}`` in any file, and at the end of the
    line holding ``\\endinput`` for the current file. Expansion is bounded: after
    ``max_includes`` include expansions or ``max_order`` citing commands the scan stops with
    ``tex.include_limit`` (an include graph that re-reads files can otherwise grow
    exponentially).
    """
    ids = artifact_ids or {}
    scans: dict[str, TexScan] = {}
    order: list[tuple[str, int]] = []
    diagnostics: list[Diagnostic] = []
    main_dir = posixpath.dirname(main)
    state = {"includes": 0, "stopped": 0}

    def get(path: str) -> TexScan:
        if path not in scans:
            scans[path] = scan_tex(
                files[path], artifact_id=ids.get(path), path=path, extra_cite_macros=extra_cite_macros
            )
        return scans[path]

    def limit(sc: TexScan, start: int, end: int, what: str, value: int) -> None:
        state["stopped"] = 1
        diagnostics.append(
            diagnostic("tex.include_limit", {"limit": what, "value": str(value)}, sc.location(start, end))
        )

    def visit(path: str, base: str, stack: tuple[str, ...]) -> None:
        sc = get(path)
        cites = sc.citations
        events: list[tuple[int, int, int | IncludeRef]] = [(c.start, 1, n) for n, c in enumerate(cites)]
        events.extend((inc.start, 0, inc) for inc in sc.includes)
        for _pos, _kind, item in sorted(events, key=lambda e: (e[0], e[1])):
            if state["stopped"]:
                return
            if isinstance(item, int):
                if len(order) >= max_order:
                    c = cites[item]
                    limit(sc, c.start, c.end, "citing commands", max_order)
                    return
                order.append((path, item))
                continue
            inc = item
            if inc.kind in ("import", "inputfrom", "includefrom"):
                new_base = posixpath.normpath(posixpath.join(base, inc.directory or ""))
            elif inc.kind in ("subimport", "subinputfrom", "subincludefrom"):
                new_base = posixpath.normpath(posixpath.join(posixpath.dirname(path), inc.directory or ""))
            else:
                new_base = base
            new_base = "" if new_base == "." else new_base
            bases = [posixpath.dirname(path), new_base] if inc.kind == "subfile" else [new_base]
            target: str | None = None
            for b in bases:
                for cand in _candidates(b, inc.target, inc.kind):
                    norm = _normalize_rel(cand)
                    if norm is not None and norm in files:
                        target = norm
                        break
                if target is not None:
                    break
            loc = sc.location(inc.start, inc.end)
            if target is None:
                diagnostics.append(diagnostic("tex.unreadable_include", {"path": safe_arg(inc.target)}, loc))
                continue
            if target in stack or len(stack) >= max_depth:
                diagnostics.append(diagnostic("tex.include_cycle", {"path": safe_arg(target)}, loc))
                continue
            if state["includes"] >= max_includes:
                limit(sc, inc.start, inc.end, "include expansions", max_includes)
                return
            state["includes"] += 1
            visit(target, new_base if inc.kind != "subfile" else posixpath.dirname(target), (*stack, target))
        if sc.ends_document:
            state["stopped"] = 1

    start = _normalize_rel(main)
    if start is None or start not in files:
        raise KeyError(main)
    visit(start, "" if main_dir in ("", ".") else main_dir, (start,))
    return TexProject(
        main=start,
        scans=tuple(scans[p] for p in sorted(scans)),
        order=tuple(order),
        diagnostics=tuple(diagnostics),
    )
