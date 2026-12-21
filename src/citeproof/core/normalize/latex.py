# Unicode look-alike characters (dashes, quotes, full-width forms) are the subject matter here.
# ruff: noqa: RUF002
"""LaTeX <-> Unicode for field values using pylatexenc 2.11 with CiteProof macro tables: decode
(keeps DOIs/URLs verbatim, docs/research/06 1.1.6), encode non-ASCII for bibtex
(UnicodeToLatexEncoder non_ascii_only, braces-all), brace-protection token map.

Decoding (:func:`decode_latex`) wraps pylatexenc's ``LatexWalker`` + ``LatexNodes2Text`` with
the local workarounds measured in docs/research/06, 09 and 11:

* **Verbatim arguments.** The arguments of ``\\url``, ``\\nolinkurl``, ``\\path``, ``\\doi``,
  ``\\verb`` and the first argument of ``\\href`` are cut out before parsing and pasted back
  unchanged, so ``%``, ``_`` and ``~`` in URLs and DOIs survive (bibtexparser's
  ``LatexDecodingMiddleware`` cuts ``https://x.org/a_b%20c`` at the ``%``, docs/research/06 1.1.6).
  Fields that are verbatim as a whole (``doi``, ``url``, ``eprint``, ``file``, ...) are never
  decoded at all (:func:`decode_field`).
* **Percent signs.** In a ``.bib`` value a bare ``%`` is not a TeX comment for BibTeX, so the
  ``field`` profile reads it as a literal percent sign instead of dropping the rest of the
  value. The ``rendered`` profile (``.bbl`` text) keeps TeX comment semantics.
* **Macro tables.** pylatexenc drops ``\\TeX`` (``{\\TeX}book`` -> ``book``), ``\\mbox``, the
  old font switches and ``\\noopsort``; it renders a bare ``&`` as three spaces. The
  :data:`BASE_MACROS` table fixes these. Callers (for example the ``.bbl`` reader) add their
  own macros with ``extra_macros``; unknown macros are listed in
  :attr:`DecodedLatex.unknown_macros` instead of being dropped silently (docs/research/09 4.2).
* **TeX glue.** ``\\hskip 1em plus 0.5em minus 0.4em`` and ``\\penalty0`` are removed before
  parsing in the ``rendered`` profile (pylatexenc would print them, docs/research/09 4.1).
* **Deep nesting.** pylatexenc recurses per brace level and fails near 400 levels. Input
  nested deeper than :data:`MAX_NESTING` (or any parser failure) uses a small deterministic
  fallback decoder, recorded as the transform ``latex.decode_fallback@1``. The threshold is
  a property of the input, so the choice never depends on the caller's stack depth.

Profiles (:class:`LatexProfile`):

* ``field``: ``math_mode='verbatim'``, ``strict_latex_spaces=True``; the setting of
  VERIFICATION_PROTOCOL.md section 8.1 and docs/research/11 section 1.2 for ``.bib`` values
  (``$\\alpha$`` stays ``$\\alpha$``; different math means different papers).
* ``rendered``: ``math_mode='text'``, ``strict_latex_spaces='except-in-equations'``; the
  setting of docs/research/09 section 4.2 for rendered ``.bbl`` text (``$\\alpha$`` -> ``α``).

Decoded text is NFC with whitespace collapsed. Decoding is a codec, not a normalizer: the
output is Unicode text, not LaTeX, so it is not re-decoded (a decoded ``{`` or ``$`` would be
read as LaTeX again). The raw value stays the source of truth; decoded text is a view for
matching and display and is never written back (docs/research/06 1.1.6).
"""

from __future__ import annotations

import functools
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Final

from pylatexenc.latex2text import LatexNodes2Text, MacroTextSpec, SpecialsTextSpec
from pylatexenc.latex2text import get_default_latex_context_db as _l2t_default_db
from pylatexenc.latexencode import UnicodeToLatexEncoder
from pylatexenc.latexwalker import (
    LatexEnvironmentNode,
    LatexGroupNode,
    LatexMacroNode,
    LatexMathNode,
    LatexWalker,
)
from pylatexenc.latexwalker import get_default_latex_context_db as _walker_default_db
from pylatexenc.macrospec import MacroSpec

from citeproof.core.normalize.text import collapse_whitespace, nfc, scrub_surrogates

__all__ = [
    "BASE_MACROS",
    "DECODE",
    "DECODE_FALLBACK",
    "DECODE_RENDERED",
    "ENCODE",
    "MAX_NESTING",
    "STRIP_BRACES",
    "TRANSFORM_IDS",
    "VERBATIM",
    "VERBATIM_FIELDS",
    "BraceGroup",
    "DecodedLatex",
    "LatexMacro",
    "LatexProfile",
    "brace_groups",
    "decode_field",
    "decode_latex",
    "encode_non_ascii",
    "latex_to_text",
    "nesting_depth",
    "outer_group_span",
    "strip_braces",
    "unknown_macros",
]

# -- transform ids ---------------------------------------------------------------------------

DECODE: Final = "latex.decode@1"
DECODE_RENDERED: Final = "latex.decode_rendered@1"
DECODE_FALLBACK: Final = "latex.decode_fallback@1"
VERBATIM: Final = "latex.verbatim@1"
STRIP_BRACES: Final = "latex.strip_braces@1"
ENCODE: Final = "latex.encode@1"

#: Every transform id defined by this module, sorted.
TRANSFORM_IDS: Final[tuple[str, ...]] = tuple(
    sorted((DECODE, DECODE_RENDERED, DECODE_FALLBACK, VERBATIM, STRIP_BRACES, ENCODE))
)

#: Reason code (``core.refparse.reasons``) attached when a macro had no text rule.
_UNKNOWN_MACRO_REASON: Final = "unknown_macro_dropped"

#: Input nested deeper than this (braces plus environments) uses the fallback decoder.
MAX_NESTING: Final = 48

#: Fields whose values are identifiers or paths and are never LaTeX-decoded (docs/research/06 1.1.6).
#: biblatex's verbatim fields are included.
VERBATIM_FIELDS: Final[frozenset[str]] = frozenset(
    {"doi", "eprint", "file", "pdf", "url", "urlraw", "verba", "verbb", "verbc"}
)


class LatexProfile(StrEnum):
    """Decoder settings; see the module docstring."""

    FIELD = "field"
    RENDERED = "rendered"


@dataclass(frozen=True, slots=True)
class LatexMacro:
    """A text rule for one macro.

    ``argspec`` uses pylatexenc's notation (``{`` mandatory argument, ``[`` optional
    argument, ``*`` optional star). ``replacement`` is a ``%``-template over the argument
    texts (``'%(2)s'`` keeps the second argument) or a literal string; an empty string drops
    the macro and its arguments.
    """

    name: str
    argspec: str = ""
    replacement: str = ""


def _m(name: str, argspec: str = "", replacement: str = "") -> LatexMacro:
    return LatexMacro(name, argspec, replacement)


_DECLARATIONS: Final = [
    "em",
    "it",
    "bf",
    "sl",
    "sc",
    "rm",
    "tt",
    "sf",
    "up",
    "md",
    "normalfont",
    "bfseries",
    "itshape",
    "scshape",
    "upshape",
    "slshape",
    "mdseries",
    "rmfamily",
    "sffamily",
    "ttfamily",
    "tiny",
    "scriptsize",
    "footnotesize",
    "small",
    "normalsize",
    "large",
    "Large",
    "LARGE",
    "huge",
    "Huge",
    "relax",
    "protect",
    "allowbreak",
    "nobreak",
    "sloppy",
    "fussy",
    "frenchspacing",
    "nonfrenchspacing",
    "unskip",
    "urlstyle",
]

_ONE_ARG_KEEP: Final = [
    "mbox",
    "hbox",
    "fbox",
    "textup",
    "textnormal",
    "textsf",
    "texttt",
    "textmd",
    "textsuperscript",
    "textsubscript",
    "uppercase",
    "lowercase",
    "MakeUppercase",
    "MakeLowercase",
    "MakeTextUppercase",
    "MakeTextLowercase",
    "NoCaseChange",
    "nocase",
    "ensuremath",
]

#: The CiteProof base macro table, used by every profile.
BASE_MACROS: Final[tuple[LatexMacro, ...]] = (
    _m("TeX", "", "TeX"),
    _m("LaTeX", "", "LaTeX"),
    _m("LaTeXe", "", "LaTeX2e"),
    _m("BibTeX", "", "BibTeX"),
    _m("XeTeX", "", "XeTeX"),
    _m("XeLaTeX", "", "XeLaTeX"),
    _m("LuaTeX", "", "LuaTeX"),
    _m("LuaLaTeX", "", "LuaLaTeX"),
    _m("pdfTeX", "", "pdfTeX"),
    _m("pdfLaTeX", "", "pdfLaTeX"),
    _m("AmS", "", "AMS"),
    _m("noopsort", "{", ""),
    _m("index", "{", ""),
    _m("label", "{", ""),
    _m("hyphenation", "{", ""),
    _m("href", "{{", "%(2)s"),
    # Normally cut out verbatim before parsing; these rules only apply to malformed
    # (unbalanced) uses, which pylatexenc would otherwise print as "<...>".
    _m("url", "{", "%(1)s"),
    _m("nolinkurl", "{", "%(1)s"),
    _m("path", "{", "%(1)s"),
    _m("doi", "{", "doi:%(1)s"),
    _m("S", "", "\u00a7"),
    _m("P", "", "\u00b6"),
    _m("copyright", "", "\u00a9"),
    _m("pounds", "", "\u00a3"),
    _m("textunderscore", "", "_"),
    _m("newline", "", " "),
    _m("linebreak", "", " "),
    _m("enspace", "", " "),
    _m("thinspace", "", " "),
    _m("space", "", " "),
    _m("nobreakspace", "", " "),
    _m("/", "", ""),
    *(_m(name, "", "") for name in _DECLARATIONS),
    *(_m(name, "{", "%(1)s") for name in _ONE_ARG_KEEP),
)

#: Extra rules of the ``rendered`` profile (thebibliography structure).
_RENDERED_MACROS: Final[tuple[LatexMacro, ...]] = (
    _m("newblock", "", " "),
    _m("penalty", "", ""),
    _m("hskip", "", ""),
)

#: Macros whose (first) argument is verbatim: name -> output template over the argument.
_VERBATIM_MACROS: Final[Mapping[str, str]] = MappingProxyType(
    {"url": "{0}", "nolinkurl": "{0}", "path": "{0}", "doi": "doi:{0}", "verb": "{0}", "href": ""}
)

_GLUE_RE: Final = re.compile(
    r"\\hskip\s*[-+]?[\d.]+\s*[a-z]{2}(?:\s*plus\s*[-+]?[\d.]+\s*[a-z]+)?"
    r"(?:\s*minus\s*[-+]?[\d.]+\s*[a-z]+)?|\\penalty\s*-?\d+"
)
_PLACEHOLDER_OPEN: Final = "\ue000"
_PLACEHOLDER_CLOSE: Final = "\ue001"
_PLACEHOLDER_RE: Final = re.compile("\ue000(\\d+)\ue001")
_CONTROL_WORD_RE: Final = re.compile(r"[A-Za-z@]+")
_ESCAPABLE: Final = "&%$#_{}"


@dataclass(frozen=True, slots=True)
class DecodedLatex:
    """Result of :func:`decode_latex`.

    ``text`` is NFC with whitespace collapsed. ``unknown_macros`` lists, sorted, the macros
    that had no text rule and were dropped (their braced arguments are kept as text);
    ``reasons`` then contains ``unknown_macro_dropped``. ``transforms`` is the ordered list
    of transform ids for ``Provenance.transforms``.
    """

    text: str
    unknown_macros: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()
    transforms: tuple[str, ...] = ()
    fallback: bool = False


@dataclass(frozen=True, slots=True)
class BraceGroup:
    """A top-level ``{...}`` group of a LaTeX value; offsets index the scanned string.

    ``is_argument``: the group is a macro argument (``\\emph{x}``, ``\\"{u}``), not a
    stand-alone group. ``is_special``: the group starts with a control sequence
    (``{\\"O}``, ``{\\em x}``), which BibTeX treats as a special character, not as case
    protection.
    """

    start: int
    end: int
    raw: str
    inner: str
    is_argument: bool
    is_special: bool


# -- context databases -----------------------------------------------------------------------


def _text_spec(macro: LatexMacro) -> Any:
    if "%(" in macro.replacement:
        return MacroTextSpec(macro.name, simplify_repl=macro.replacement)
    # A literal replacement may contain '%' (e.g. "50%"): escape it for pylatexenc's template.
    return MacroTextSpec(macro.name, simplify_repl=macro.replacement.replace("%", "%%"))


@functools.lru_cache(maxsize=32)
def _converter(profile: LatexProfile, extra: tuple[LatexMacro, ...]) -> tuple[Any, Any]:
    macros = BASE_MACROS + (_RENDERED_MACROS if profile is LatexProfile.RENDERED else ()) + extra
    # Later definitions win: the last rule for a name is the one used.
    by_name = {macro.name: macro for macro in macros}
    ordered = [by_name[name] for name in sorted(by_name)]
    wdb = _walker_default_db()
    wdb.add_context_category(
        "citeproof",
        prepend=True,
        macros=[MacroSpec(macro.name, macro.argspec) for macro in ordered],
    )
    tdb = _l2t_default_db()
    tdb.add_context_category(
        "citeproof",
        prepend=True,
        macros=[_text_spec(macro) for macro in ordered],
        specials=[SpecialsTextSpec("&", simplify_repl="&")],
    )
    if profile is LatexProfile.FIELD:
        l2t = LatexNodes2Text(
            latex_context=tdb, math_mode="verbatim", strict_latex_spaces=True, keep_braced_groups=False
        )
    else:
        l2t = LatexNodes2Text(
            latex_context=tdb,
            math_mode="text",
            strict_latex_spaces="except-in-equations",
            keep_braced_groups=False,
        )
    return wdb, l2t


# -- scanning helpers ------------------------------------------------------------------------


def _read_control(text: str, i: int) -> tuple[str, int]:
    """At ``text[i] == '\\'`` return (control sequence name, index after it)."""
    j = i + 1
    if j >= len(text):
        return "", j
    match = _CONTROL_WORD_RE.match(text, j)
    if match:
        return match.group(0), match.end()
    return text[j], j + 1


def _skip_spaces(text: str, i: int) -> int:
    while i < len(text) and text[i] in " \t\r\n":
        i += 1
    return i


def _match_brace(text: str, i: int) -> int:
    """At ``text[i] == '{'`` return the index after the matching ``}``, or -1 if unbalanced.
    ``\\{`` and ``\\}`` are escaped and do not count."""
    depth = 0
    j = i
    n = len(text)
    while j < n:
        ch = text[j]
        if ch == "\\":
            j += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return j + 1
        j += 1
    return -1


def _read_verbatim_arg(text: str, i: int) -> tuple[str, int] | None:
    """Read a verbatim argument at ``i`` (after optional spaces): ``{...}`` with balanced
    braces, or ``<d>...<d>`` with any other delimiter (``\\verb|x|``)."""
    i = _skip_spaces(text, i)
    if i >= len(text):
        return None
    if text[i] == "{":
        end = _match_brace(text, i)
        if end < 0:
            return None
        return text[i + 1 : end - 1], end
    delim = text[i]
    if delim.isalnum() or delim in "\\}":
        return None
    close = text.find(delim, i + 1)
    if close < 0:
        return None
    return text[i + 1 : close], close + 1


def _protect(text: str, *, literal_percent: bool) -> tuple[str, list[str]]:
    """Cut out verbatim arguments and sentinel characters into numbered placeholders and,
    if ``literal_percent``, escape every bare ``%``. Returns the text and the segments."""
    out: list[str] = []
    segments: list[str] = []

    def placeholder(value: str) -> str:
        segments.append(value)
        return f"{_PLACEHOLDER_OPEN}{len(segments) - 1}{_PLACEHOLDER_CLOSE}"

    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in (_PLACEHOLDER_OPEN, _PLACEHOLDER_CLOSE):
            out.append(placeholder(ch))
            i += 1
            continue
        if ch == "%" and literal_percent:
            out.append("\\%")
            i += 1
            continue
        if ch != "\\":
            out.append(ch)
            i += 1
            continue
        name, j = _read_control(text, i)
        template = _VERBATIM_MACROS.get(name)
        if template is None:
            out.append(text[i:j])
            i = j
            continue
        star = j < n and text[j] == "*" and name == "verb"
        arg = _read_verbatim_arg(text, j + 1 if star else j)
        if arg is None:
            out.append(text[i:j])
            i = j
            continue
        value, after = arg
        if name == "href":
            # Keep the macro so its second (text) argument is decoded; the URL is dropped.
            out.append("\\href{" + placeholder("") + "}")
        else:
            out.append(placeholder(template.format(value)))
        i = after
    return "".join(out), segments


def _restore(text: str, segments: list[str]) -> str:
    if not segments:
        return text
    return _PLACEHOLDER_RE.sub(lambda m: segments[int(m.group(1))], text)


def nesting_depth(text: str) -> int:
    """Maximum nesting of unescaped braces plus ``\\begin`` environments (a cheap, stack-free
    over-estimate of pylatexenc's recursion depth)."""
    depth = best = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            name, j = _read_control(text, i)
            if name == "begin":
                depth += 1
            elif name == "end":
                depth = max(depth - 1, 0)
            best = max(best, depth)
            i = j
            continue
        if ch == "{":
            depth += 1
            best = max(best, depth)
        elif ch == "}":
            depth = max(depth - 1, 0)
        i += 1
    return best


def _walk_unknown(nodes: Iterable[Any], tdb: Any) -> list[str]:
    found: set[str] = set()
    stack: list[Any] = list(nodes)
    while stack:
        node = stack.pop()
        if node is None:
            continue
        if isinstance(node, LatexMacroNode):
            name = str(node.macroname)
            if name.strip() and tdb.get_macro_spec(name) is None:
                found.add(name)
            if node.nodeargd is not None:
                stack.extend(arg for arg in node.nodeargd.argnlist if arg is not None)
        elif isinstance(node, LatexEnvironmentNode):
            stack.extend(node.nodelist)
            if node.nodeargd is not None:
                stack.extend(arg for arg in node.nodeargd.argnlist if arg is not None)
        elif isinstance(node, LatexGroupNode | LatexMathNode):
            stack.extend(node.nodelist)
    return sorted(found)


def _fallback_decode(text: str) -> tuple[str, list[str]]:
    """Deterministic minimal decoder: escaped specials become characters, ``~`` a space,
    braces and control words are removed (their names are returned as dropped)."""
    out: list[str] = []
    dropped: set[str] = set()
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            name, j = _read_control(text, i)
            if len(name) == 1 and name in _ESCAPABLE:
                out.append(name)
            elif name == "\\":
                out.append(" ")
            elif name.strip():
                dropped.add(name)
            i = j
            continue
        if ch in "{}":
            i += 1
            continue
        out.append(" " if ch == "~" else ch)
        i += 1
    return "".join(out), sorted(dropped)


# -- public API ------------------------------------------------------------------------------


def decode_latex(
    raw: str,
    *,
    profile: LatexProfile = LatexProfile.FIELD,
    extra_macros: tuple[LatexMacro, ...] = (),
) -> DecodedLatex:
    """Decode a LaTeX value to Unicode text (see the module docstring). Never raises."""
    text = scrub_surrogates(raw)
    transform = DECODE if profile is LatexProfile.FIELD else DECODE_RENDERED
    if profile is LatexProfile.RENDERED:
        text = _GLUE_RE.sub(" ", text)
    protected, segments = _protect(text, literal_percent=profile is LatexProfile.FIELD)
    unknown: list[str]
    fallback = False
    decoded: str | None = None
    if nesting_depth(protected) <= MAX_NESTING:
        wdb, l2t = _converter(profile, extra_macros)
        try:
            nodes = LatexWalker(protected, latex_context=wdb, tolerant_parsing=True).get_latex_nodes()[0]
            decoded = str(l2t.nodelist_to_text(nodes))
            unknown = _walk_unknown(nodes, l2t.latex_context)
        except Exception:  # pylatexenc failure: decode with the fallback, deterministically
            decoded = None
    if decoded is None:
        fallback = True
        decoded, unknown = _fallback_decode(protected)
        transform = DECODE_FALLBACK
    result = collapse_whitespace(_restore(decoded, segments))
    return DecodedLatex(
        text=nfc(result),
        unknown_macros=tuple(unknown),
        reasons=(_UNKNOWN_MACRO_REASON,) if unknown else (),
        transforms=(transform,),
        fallback=fallback,
    )


def latex_to_text(
    raw: str,
    *,
    profile: LatexProfile = LatexProfile.FIELD,
    extra_macros: tuple[LatexMacro, ...] = (),
) -> str:
    """Shorthand for ``decode_latex(raw, ...).text``."""
    return decode_latex(raw, profile=profile, extra_macros=extra_macros).text


def unknown_macros(
    raw: str,
    *,
    profile: LatexProfile = LatexProfile.FIELD,
    extra_macros: tuple[LatexMacro, ...] = (),
) -> tuple[str, ...]:
    """Macros without a text rule in ``raw`` (they would be dropped), sorted."""
    return decode_latex(raw, profile=profile, extra_macros=extra_macros).unknown_macros


def decode_field(
    field_name: str,
    raw: str,
    *,
    profile: LatexProfile = LatexProfile.FIELD,
    extra_macros: tuple[LatexMacro, ...] = (),
) -> DecodedLatex:
    """Decode one ``.bib`` field value. Values of :data:`VERBATIM_FIELDS` (DOIs, URLs,
    eprints, file paths) are returned verbatim (only surrogates scrubbed and the value NFC
    normalized, transform ``latex.verbatim@1``); every other field is decoded."""
    if field_name.casefold() in VERBATIM_FIELDS:
        return DecodedLatex(text=nfc(raw).strip(), transforms=(VERBATIM,))
    return decode_latex(raw, profile=profile, extra_macros=extra_macros)


def strip_braces(raw: str) -> str:
    """Remove unescaped grouping braces, keeping everything else (``The {DNA} of {B}ayes`` ->
    ``The DNA of Bayes``; ``\\{`` stays). Idempotent; the result is NFC."""
    text = scrub_surrogates(raw)
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            out.append(text[i : i + 2])
            i += 2
            continue
        if ch not in "{}":
            out.append(ch)
        i += 1
    return nfc("".join(out))


@functools.lru_cache(maxsize=1)
def _default_walker_db() -> Any:
    return _walker_default_db()


def _argspec(name: str, extra: Mapping[str, str]) -> str | None:
    if name in extra:
        return extra[name]
    spec = _default_walker_db().get_macro_spec(name)
    if spec is None:
        return None
    parser = getattr(spec, "args_parser", None)
    argspec = getattr(parser, "argspec", None)
    return argspec if isinstance(argspec, str) else None


@functools.lru_cache(maxsize=1)
def _base_argspecs() -> Mapping[str, str]:
    specs = {macro.name: macro.argspec for macro in BASE_MACROS}
    specs.update({name: "{" for name in _VERBATIM_MACROS})
    specs["href"] = "{{"
    return MappingProxyType(specs)


def _skip_math(text: str, i: int) -> int:
    """At an unescaped ``$`` return the index after the closing delimiter (or the end)."""
    delim = "$$" if text.startswith("$$", i) else "$"
    j = i + len(delim)
    n = len(text)
    while j < n:
        if text[j] == "\\":
            j += 2
            continue
        if text.startswith(delim, j):
            return j + len(delim)
        j += 1
    return n


def brace_groups(raw: str, start: int = 0, end: int | None = None) -> tuple[BraceGroup, ...]:
    """Top-level brace groups of ``raw[start:end]`` in source order (offsets index ``raw``).

    Math (``$...$``) is skipped. A group that follows a control sequence (after optional
    spaces) is that macro's argument; known macros consume as many arguments as their
    pylatexenc argspec says (``\\href{a}{b}`` has two), an unknown macro is assumed to take
    one braced argument. An unbalanced ``{`` ends the scan. Never raises.
    """
    text = raw
    stop = len(text) if end is None else min(end, len(text))
    groups: list[BraceGroup] = []
    specs = _base_argspecs()
    pending = 0  # number of mandatory/optional args still expected by the last macro
    i = start
    while i < stop:
        ch = text[i]
        if ch == "\\":
            name, j = _read_control(text, i)
            argspec = _argspec(name, specs)
            if argspec is None:
                pending = 1 if name.isalpha() or name == "@" else 0
            else:
                pending = sum(1 for c in argspec if c in "{[")
            i = j
            if pending:
                i = _skip_spaces(text, i)
            continue
        if ch == "$":
            pending = 0
            i = _skip_math(text, i)
            continue
        if ch == "[" and pending:
            close = text.find("]", i)
            if close < 0 or close >= stop:
                pending = 0
                i += 1
                continue
            pending -= 1
            i = close + 1
            continue
        if ch == "{":
            close = _match_brace(text, i)
            if close < 0 or close > stop:
                break
            inner = text[i + 1 : close - 1]
            groups.append(
                BraceGroup(
                    start=i,
                    end=close,
                    raw=text[i:close],
                    inner=inner,
                    is_argument=pending > 0,
                    is_special=inner.startswith("\\"),
                )
            )
            pending = max(pending - 1, 0)
            i = close
            continue
        if not ch.isspace():
            pending = 0
        i += 1
    return tuple(groups)


def outer_group_span(raw: str) -> tuple[int, int] | None:
    """If the whole (stripped) value is one brace group (``{{...}}`` in the ``.bib`` file),
    return the ``(start, end)`` offsets of the inner text; otherwise ``None``."""
    left = len(raw) - len(raw.lstrip())
    right = len(raw.rstrip())
    if left >= right or raw[left] != "{":
        return None
    close = _match_brace(raw, left)
    if close != right:
        return None
    return left + 1, right - 1


@functools.lru_cache(maxsize=1)
def _encoder() -> Any:
    return UnicodeToLatexEncoder(
        non_ascii_only=True,
        replacement_latex_protection="braces-all",
        unknown_char_policy="keep",
        unknown_char_warning=False,
    )


def encode_non_ascii(text: str) -> str:
    """Encode non-ASCII characters as LaTeX for a ``.bib`` value, each wrapped in braces
    (``Müller`` -> ``M{\\"u}ller``, ``Erdős`` -> ``Erd{\\H{o}}s``). ASCII is kept as is;
    characters without a LaTeX form (CJK) are kept unchanged (VERIFICATION_PROTOCOL.md
    section 14.5, step 5)."""
    return str(_encoder().unicode_to_latex(nfc(text)))
