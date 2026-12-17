"""Re-apply the user's capitalization brace protection and LaTeX encoding to adopted registry
values (VERIFICATION_PROTOCOL.md section 14.5, ``corrections.protect@1``).

A registry reports a value as plain Unicode text; a ``.bib`` file needs a raw BibTeX value
(delimiters, braces, LaTeX). :func:`format_value` turns one into the other:

* **Titles** (:func:`protect_title`). The user's brace-protected groups of the original title
  (``{BERT}``, ``{ImageNet}``, ``{G}aussian``; :func:`~citeproof.core.normalize.titles.
  protected_tokens`) state the intended capitalization, so each one replaces its first not yet
  used occurrence in the registry title, found by folded comparison (section 8.1, steps 3-6)
  on word boundaries: a group that is a whole word (or several) matches the same folded
  words, a group that is part of a word (``{G}aussian``) matches inside the same folded word
  only. A group without an occurrence is dropped and reported. A double-braced original
  (``{{...}}``) gives a double-braced new title. Font markup of the original (``{\\em X}``,
  ``\\emph{X}``, ``\\textit{X}``, ...) cannot be carried over to registry text: it is reported
  as dropped too, so the correction is never applied without review.
* **Encoding** (:func:`needs_latex`). Non-ASCII characters are written as LaTeX (pylatexenc
  ``UnicodeToLatexEncoder(non_ascii_only=True)``, braces around every encoded character)
  when the original raw value contains LaTeX accent macros or the file is pure ASCII;
  otherwise Unicode is written as is. Unescaped ``&``, ``%`` and ``#`` in registry text are
  escaped (they are LaTeX special characters, never meaningful in a registry title or venue).
  Outside ``$...$`` math spans, ``_``, ``^`` and ``~`` are escaped too (``\\_``,
  ``\\textasciicircum{}``, ``\\textasciitilde{}``), and so is a ``$`` that does not pair
  with another: registry text is plain, and any of these would break the compilation of the
  manuscript. Paired ``$...$`` spans (registries that carry TeX math) are kept as written.
* **Names**: an organisation reported as one comma-less name is braced
  (:func:`protect_names`), so BibTeX does not split it into given and family names.
* **Verbatim fields** (DOI, URL, eprint, ...) are written as reported, without encoding.
* **Delimiters** follow the original value: braces by default, quotes when the original was
  quoted and the new value has no ``"``, a bare number when the original was a bare number.

Every function returns ``None`` instead of a value it cannot write safely (unbalanced braces
in registry text). Nothing is invented: protection only re-uses the user's own braced text,
and every other character comes from the registry value.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final, Literal

from citeproof.core.normalize.latex import VERBATIM_FIELDS, encode_non_ascii, latex_to_text, outer_group_span
from citeproof.core.normalize.titles import fold_key, protected_tokens

__all__ = [
    "NAME_FIELDS",
    "PROTECT_RULE",
    "FormattedValue",
    "ProtectedTitle",
    "Style",
    "balanced",
    "delimit",
    "dropped_markup",
    "encode_text",
    "escape_specials",
    "escape_text_specials",
    "format_value",
    "has_accent_macros",
    "inner_value",
    "needs_latex",
    "protect_names",
    "protect_title",
]

PROTECT_RULE: Final = "corrections.protect@1"

#: LaTeX accent and special-letter macros (``\'e``, ``\"{o}``, ``\v{c}``, ``\ss``, ``\o``).
_ACCENT_RE: Final = re.compile(
    r"\\(?:[`'^\"~=.]|[uvHcdbrkt](?![A-Za-z])|(?:ss|aa|AA|ae|AE|oe|OE|o|O|l|L|i|j)(?![A-Za-z]))"
)
#: LaTeX special characters that registry text may contain literally, unescaped.
_SPECIAL_RE: Final = re.compile(r"(?<!\\)([&%#])")
#: TeX math spans ``$...$`` (no nested dollars) in registry text.
_MATH_RE: Final = re.compile(r"(?<!\\)\$[^$]+(?<!\\)\$")
#: Further characters that are special in LaTeX text mode (escaped outside math).
_TEXT_SPECIALS: Final = {"_": "\\_", "^": "\\textasciicircum{}", "~": "\\textasciitilde{}", "$": "\\$"}
_TEXT_SPECIAL_RE: Final = re.compile(r"(?<!\\)[_^~$]")
#: Font markup in an original title: ``{\em X}`` style switches and ``\emph{X}`` commands.
_MARKUP_RE: Final = re.compile(
    r"\{\\(?:em|it|bf|sl|sc|tt|sf|rm|bfseries|itshape|scshape|slshape|ttfamily)\b[^{}]*\}"
    r"|\\(?:emph|textit|textbf|textsl|textsc|texttt|textsf|textrm|textup|textmd|underline|mathrm|mathit"
    r"|mathbf|mathcal|mathsf|mathtt|textsuperscript|textsubscript)\s*\{(?:[^{}]|\{[^{}]*\})*\}"
)
#: A word of registry text (letters, digits, underscore; Unicode aware).
_WORD_RE: Final = re.compile(r"\w+")

Style = Literal["brace", "quote", "bare"]


def has_accent_macros(raw: str | None) -> bool:
    """True if ``raw`` contains a LaTeX accent or special-letter macro."""
    return bool(raw) and _ACCENT_RE.search(raw or "") is not None


def needs_latex(original_raw: str | None, *, file_ascii: bool) -> bool:
    """Step 5 of section 14.5: encode non-ASCII as LaTeX when the original raw value used
    accent macros or the file is pure ASCII."""
    return file_ascii or has_accent_macros(original_raw)


def escape_specials(text: str) -> str:
    """Escape unescaped ``&``, ``%`` and ``#`` (``Science & Engineering`` -> ``Science \\&
    Engineering``); already escaped characters are kept."""
    return _SPECIAL_RE.sub(r"\\\1", text)


def escape_text_specials(text: str) -> str:
    """Escape ``_``, ``^``, ``~`` and ``$`` outside ``$...$`` math spans (with an odd number of
    dollars there are no math spans); already escaped characters are kept."""
    dollars = len(re.findall(r"(?<!\\)\$", text))
    if dollars % 2:
        # An odd number of dollars cannot be math spans: every dollar is literal.
        return _TEXT_SPECIAL_RE.sub(lambda c: _TEXT_SPECIALS[c.group(0)], text)
    out: list[str] = []
    pos = 0
    for m in _MATH_RE.finditer(text):
        out.append(_TEXT_SPECIAL_RE.sub(lambda c: _TEXT_SPECIALS[c.group(0)], text[pos : m.start()]))
        out.append(m.group(0))
        pos = m.end()
    out.append(_TEXT_SPECIAL_RE.sub(lambda c: _TEXT_SPECIALS[c.group(0)], text[pos:]))
    return "".join(out)


def encode_text(text: str, *, latex: bool) -> str:
    """Registry text as raw LaTeX: specials escaped and, with ``latex``, non-ASCII encoded."""
    escaped = escape_text_specials(escape_specials(text))
    return encode_non_ascii(escaped) if latex else escaped


def dropped_markup(original_inner: str | None, value: str) -> tuple[str, ...]:
    """The font markup groups of the original title that ``value`` no longer contains."""
    if not original_inner:
        return ()
    return tuple(m.group(0) for m in _MARKUP_RE.finditer(original_inner) if m.group(0) not in value)


def balanced(text: str) -> bool:
    """True if the unescaped braces of ``text`` are balanced."""
    depth = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                return False
        i += 1
    return depth == 0


def inner_value(raw: str | None) -> str | None:
    """The text of a delimited raw value without its delimiters (``{X}`` or ``"X"`` -> ``X``);
    ``None`` for bare values, macros and ``#`` concatenations."""
    if raw is None:
        return None
    text = raw.strip()
    if len(text) >= 2 and text[0] == "{" and outer_group_span(text) is not None:
        return text[1:-1]
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"' and '"' not in text[1:-1]:
        return text[1:-1]
    return None


def delimit(inner: str, style: Style = "brace") -> str | None:
    """A raw BibTeX value for ``inner``: a bare number, a quoted or a braced value following
    ``style`` where that is possible; ``None`` if the braces of ``inner`` are unbalanced."""
    if not balanced(inner):
        return None
    if style == "bare" and inner.isdigit():
        return inner
    if style == "quote" and '"' not in inner:
        return f'"{inner}"'
    return "{" + inner + "}"


@dataclass(frozen=True, slots=True)
class ProtectedTitle:
    """A registry title written as raw LaTeX (without field delimiters) with the user's
    protection re-applied; ``dropped`` are the user's groups that no longer occur."""

    value: str
    dropped: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _Word:
    start: int
    end: int
    key: str


def _words(text: str) -> list[_Word]:
    return [_Word(m.start(), m.end(), fold_key(m.group(0))) for m in _WORD_RE.finditer(text)]


def _word_extent(raw: str, start: int, end: int) -> tuple[int, int]:
    """The extent of the source word around ``raw[start:end]``: letters, digits, braces and
    backslash sequences on both sides, up to whitespace or punctuation."""
    left = start
    while left > 0:
        ch = raw[left - 1]
        if ch.isalnum() or ch in "{}" or (left >= 2 and raw[left - 2] == "\\"):
            left -= 1
            continue
        if ch == "\\":
            left -= 1
            continue
        break
    right = end
    while right < len(raw):
        ch = raw[right]
        if ch.isalnum() or ch in "{}":
            right += 1
            continue
        if ch == "\\" and right + 1 < len(raw):
            right += 2
            continue
        break
    return left, right


def _find_whole(words: list[_Word], used: set[int], key: str) -> tuple[int, int] | None:
    """Indices ``[i, j)`` of the first unused run of words whose folded keys spell ``key``."""
    target = key.split()
    if not target:
        return None
    for i in range(len(words)):
        if i in used:
            continue
        joined: list[str] = []
        for j in range(i, len(words)):
            if j in used:
                break
            joined.extend(words[j].key.split())
            if joined == target:
                return i, j + 1
            if len(joined) >= len(target) or target[: len(joined)] != joined:
                break
    return None


def _find_partial(
    text: str, words: list[_Word], used: set[int], pre: str, token: str, post: str
) -> tuple[int, int, int] | None:
    """``(word index, start, end)`` of ``token`` inside the first unused word whose folded
    form is ``pre + token + post`` and splits accordingly."""
    whole = fold_key(pre + token + post)
    pk, tk, sk = fold_key(pre), fold_key(token), fold_key(post)
    if not tk:
        return None
    for i, w in enumerate(words):
        if i in used or w.key != whole:
            continue
        word = text[w.start : w.end]
        for a in range(len(word) + 1):
            if fold_key(word[:a]) != pk:
                continue
            for b in range(a + 1, len(word) + 1):
                if fold_key(word[a:b]) == tk and fold_key(word[b:]) == sk:
                    return i, w.start + a, w.start + b
    return None


def protect_title(original_inner: str | None, registry_title: str, *, latex: bool) -> ProtectedTitle | None:
    """The registry title as raw LaTeX with the protection of ``original_inner`` (the user's
    raw title without its field delimiters) re-applied; ``None`` if it cannot be written."""
    if original_inner is None:
        value = encode_text(registry_title, latex=latex)
        return ProtectedTitle(value) if balanced(value) else None
    protection = protected_tokens(original_inner)
    words = _words(registry_title)
    used: set[int] = set()
    replacements: list[tuple[int, int, str]] = []
    dropped: list[str] = []
    for tok in protection.tokens:
        left_partial = tok.start > 0 and original_inner[tok.start - 1].isalnum()
        right_partial = tok.end < len(original_inner) and original_inner[tok.end].isalnum()
        if not left_partial and not right_partial:
            found = _find_whole(words, used, tok.key)
            if found is None:
                dropped.append(tok.raw)
                continue
            i, j = found
            used.update(range(i, j))
            replacements.append((words[i].start, words[j - 1].end, tok.raw))
            continue
        wl, wr = _word_extent(original_inner, tok.start, tok.end)
        pre = latex_to_text(original_inner[wl : tok.start])
        post = latex_to_text(original_inner[tok.end : wr])
        partial = _find_partial(registry_title, words, used, pre, tok.text, post)
        if partial is None:
            dropped.append(tok.raw)
            continue
        idx, a, b = partial
        used.add(idx)
        replacements.append((a, b, tok.raw))
    out: list[str] = []
    pos = 0
    for a, b, raw in sorted(replacements):
        out.append(encode_text(registry_title[pos:a], latex=latex))
        out.append(raw)
        pos = b
    out.append(encode_text(registry_title[pos:], latex=latex))
    value = "".join(out)
    if protection.whole_braced:
        value = "{" + value + "}"
    if not balanced(value):
        return None
    dropped.extend(g for g in dropped_markup(original_inner, value) if g not in dropped)
    return ProtectedTitle(value, tuple(dropped))


#: Name-list fields: ``Family, Given and ...`` (VERIFICATION_PROTOCOL.md section 14.3).
NAME_FIELDS: Final = frozenset({"author", "editor", "translator"})
_AND_RE: Final = re.compile(r"\s+and\s+")


def protect_names(text: str) -> str:
    """A registry name list (``Family, Given and ...``) with every multi-word name written
    without a comma (an organisation reported as one name, ``The Editors of The Lancet``)
    wrapped in braces, so BibTeX keeps it as one name instead of splitting it into given and
    family parts. Names already braced and ``others`` are kept."""
    parts: list[str] = []
    for name in _AND_RE.split(text.strip()):
        bare = name.strip()
        if bare and "," not in bare and not bare.startswith("{") and bare != "others" and " " in bare:
            parts.append("{" + bare + "}")
        else:
            parts.append(bare)
    return " and ".join(parts)


@dataclass(frozen=True, slots=True)
class FormattedValue:
    """A raw value ready for the span writer, and the protected groups it had to drop."""

    raw: str
    dropped: tuple[str, ...] = ()


def _style(original_raw: str | None, delimiter: str | None) -> Style:
    if delimiter == "quote":
        return "quote"
    if delimiter == "bare" and original_raw is not None and original_raw.strip().isdigit():
        return "bare"
    return "brace"


def format_value(
    field: str,
    text: str,
    *,
    original_raw: str | None = None,
    delimiter: str | None = None,
    latex: bool = False,
) -> FormattedValue | None:
    """The registry value ``text`` for ``field`` as a raw BibTeX value (delimiters included;
    the entry type for ``@type``), shaped after the original value ``original_raw`` (with its
    ``delimiter``) when there is one. ``None`` if it cannot be written safely."""
    value = text.strip()
    if not value:
        return None
    if field == "@type":
        return FormattedValue(value) if re.fullmatch(r"[A-Za-z]+", value) else None
    style = _style(original_raw, delimiter)
    dropped: tuple[str, ...] = ()
    if field in VERBATIM_FIELDS:
        inner = value
    elif field in NAME_FIELDS:
        inner = encode_text(protect_names(value), latex=latex)
    elif field == "title":
        protected = protect_title(inner_value(original_raw), value, latex=latex)
        if protected is None:
            return None
        inner, dropped = protected.value, protected.dropped
    else:
        inner = encode_text(value, latex=latex)
    raw = delimit(inner, style)
    return None if raw is None else FormattedValue(raw, dropped)
