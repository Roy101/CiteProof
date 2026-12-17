"""Content-based format detection (FR-002): bytes (+ optional file name hint) -> InputFormat.

Detection looks at the content first; the file name is only a tie-breaker for inputs whose
content is inconclusive (for example an empty ``.bib`` file or one holding only comments).
A file with a wrong extension is classified by its content; content that matches no
format raises :class:`~citeproof.errors.UnsupportedFormatError` naming the file.

Order of the checks (first match wins), from the most to the least specific signature:

1. ``%PDF-`` magic within the first 1024 bytes -> ``pdf``.
2. Binary content (NUL bytes) -> unsupported.
3. XML: a ``bcf:controlfile`` root -> ``bcf``; a CSL ``style`` root -> ``csl``.
4. A BibTeX style program (``ENTRY``, ``FUNCTION`` and ``READ``/``EXECUTE``/``ITERATE``
   commands) -> ``bst``.
5. Without a LaTeX document marker (``\\documentclass``, ``\\begin{document}``):
   biblatex ``.bbl`` markers or ``\\begin{thebibliography}`` -> ``bbl``; a file made of
   ``.aux`` commands -> ``aux``.
6. ``@type{`` / ``@type(`` blocks without LaTeX document markers -> ``bibtex`` or
   ``biblatex`` (:func:`detect_bib_dialect`).
7. LaTeX markup -> ``latex``.

:func:`detect_bib_dialect` and :func:`detect_bbl_backend` are also used by the readers. All
functions are pure and deterministic.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final, Literal

from citeproof.errors import UnsupportedFormatError
from citeproof.model.enums import InputFormat, InputRole

__all__ = [
    "BIBLATEX_ONLY_FIELDS",
    "BIBLATEX_ONLY_TYPES",
    "ROLE_BY_FORMAT",
    "BblBackend",
    "BibDialect",
    "Detection",
    "detect_bbl_backend",
    "detect_bib_dialect",
    "detect_format",
    "role_for",
]

BibDialect = Literal["bibtex", "biblatex"]
BblBackend = Literal["bibtex", "biber"]

ROLE_BY_FORMAT: Final[dict[InputFormat, InputRole]] = {
    InputFormat.BIBTEX: InputRole.BIBLIOGRAPHY,
    InputFormat.BIBLATEX: InputRole.BIBLIOGRAPHY,
    InputFormat.LATEX: InputRole.MANUSCRIPT,
    InputFormat.PDF: InputRole.MANUSCRIPT,
    InputFormat.BBL: InputRole.COMPILED_ARTIFACT,
    InputFormat.AUX: InputRole.COMPILED_ARTIFACT,
    InputFormat.BCF: InputRole.COMPILED_ARTIFACT,
    InputFormat.BST: InputRole.STYLE,
    InputFormat.CSL: InputRole.STYLE,
}

#: Entry types that exist in the biblatex data model but not in classic BibTeX
#: (biblatex manual 2.1.1/2.1.2; BibTeX's own types are those of btxdoc).
BIBLATEX_ONLY_TYPES: Final[frozenset[str]] = frozenset(
    {
        "bookinbook",
        "collection",
        "dataset",
        "inreference",
        "mvbook",
        "mvcollection",
        "mvproceedings",
        "mvreference",
        "online",
        "reference",
        "report",
        "set",
        "software",
        "suppbook",
        "suppcollection",
        "suppperiodical",
        "thesis",
        "xdata",
    }
)

#: Fields of the biblatex data model that classic BibTeX styles do not know.
BIBLATEX_ONLY_FIELDS: Final[frozenset[str]] = frozenset(
    {
        "booksubtitle",
        "booktitleaddon",
        "date",
        "entryset",
        "eprintclass",
        "eprinttype",
        "eventdate",
        "eventtitle",
        "ids",
        "journalsubtitle",
        "journaltitle",
        "langid",
        "location",
        "mainsubtitle",
        "maintitle",
        "origdate",
        "pubstate",
        "related",
        "relatedtype",
        "shortjournal",
        "sortname",
        "titleaddon",
        "urldate",
        "xdata",
    }
)

_ENTRY_START: Final = re.compile(r"@([A-Za-z][\w]*)[ \t]*[{(]")
_FIELD_NAME: Final = re.compile(r"[,{(][ \t\r\n]*([A-Za-z][\w\-:.]*)[ \t\r\n]*=")
_LATEX_DOC: Final = re.compile(r"\\documentclass\b|\\documentstyle\b|\\begin\s*\{document\}")
_LATEX_MARKUP: Final = re.compile(
    r"\\(?:section|subsection|chapter|paragraph|cite[a-zA-Z]*|nocite|input|include|usepackage|"
    r"begin|end|title|author|label|ref|emph|textbf|bibliography|bibliographystyle|addbibresource|"
    r"maketitle|item|footnote|caption)\b"
)
_BST_COMMAND: Final = re.compile(
    r"(?im)^[ \t]*(ENTRY|FUNCTION|MACRO|READ|EXECUTE|ITERATE|REVERSE|SORT|STRINGS|INTEGERS)\b"
)
_AUX_COMMAND: Final = re.compile(
    r"^\\(?:relax|citation|bibdata|bibstyle|bibcite|newlabel|@writefile|@input|abx@aux@[\w@]+|"
    r"providecommand|gdef|select@language|babel@aux|HyperFirstAtBeginDocument|AC@reset@newl@bel|"
    r"nocite|@setckpt|setcounter|ttl@[\w@]+|BKM@entry|bibcite|@gobble[\w@]*|zref@newlabel|"
    r"global|csxdef|xdef|ifx|expandafter|catcode|let|def)\b"
)
_AUX_STRONG: Final = re.compile(
    r"^\\(?:citation|bibdata|bibstyle|bibcite|abx@aux@[\w@]+|@writefile|newlabel)\b", re.M
)
_BBL_BIBER: Final = re.compile(
    r"\$ biblatex auxiliary file \$|\\refsection\{|\\datalist\[|\\entry\{[^}]*\}\{[^}]*\}\{|\\endentry\b"
)
_BBL_BIBTEX: Final = re.compile(r"\\begin\s*\{thebibliography\}")
_CSL_ROOT: Final = re.compile(r"<style\b[^>]*xmlns\s*=\s*[\"']http://purl\.org/net/xbiblio/csl[\"']")
_BCF_ROOT: Final = re.compile(r"<bcf:controlfile\b")

_EXTENSION_HINT: Final[dict[str, InputFormat]] = {
    "bib": InputFormat.BIBTEX,
    "tex": InputFormat.LATEX,
    "ltx": InputFormat.LATEX,
    "aux": InputFormat.AUX,
    "bbl": InputFormat.BBL,
    "bst": InputFormat.BST,
}


@dataclass(frozen=True, slots=True)
class Detection:
    """Detected format, its role, and a variant where the format has one.

    ``variant``: for ``bbl`` the generating backend (``"bibtex"`` or ``"biber"``); for
    ``.bib`` files the dialect (also encoded in ``format``); otherwise ``None``.
    """

    format: InputFormat
    role: InputRole
    variant: str | None = None


def role_for(fmt: InputFormat) -> InputRole:
    """The input role of a format."""
    return ROLE_BY_FORMAT[fmt]


def _decode(data: bytes) -> str:
    # Detection only needs ASCII markers; undecodable bytes must not raise (FR-008).
    text = data.decode("utf-8", errors="replace")
    return text[1:] if text.startswith("\ufeff") else text


def detect_bib_dialect(text: str) -> BibDialect:
    """``biblatex`` when the text uses a biblatex-only entry type or field, else ``bibtex``.

    Classic BibTeX styles ignore unknown fields, so a biblatex-only field is a strong signal
    that the database is written for biber/biblatex (biblatex manual 2.1 and 2.2).
    """
    for m in _ENTRY_START.finditer(text):
        if m.group(1).lower() in BIBLATEX_ONLY_TYPES:
            return "biblatex"
    for m in _FIELD_NAME.finditer(text):
        if m.group(1).lower() in BIBLATEX_ONLY_FIELDS:
            return "biblatex"
    return "bibtex"


def detect_bbl_backend(text: str) -> BblBackend | None:
    """``biber`` for a biblatex ``.bbl``, ``bibtex`` for a ``thebibliography`` one, else ``None``."""
    if _BBL_BIBER.search(text):
        return "biber"
    if _BBL_BIBTEX.search(text):
        return "bibtex"
    return None


def _strip_tex_comments(text: str) -> str:
    """Drop ``%`` comments (an unescaped ``%`` to the end of the line)."""
    return re.sub(r"(?<!\\)%[^\n]*", "", text)


def _is_bst(text: str) -> bool:
    commands = {m.group(1).upper() for m in _BST_COMMAND.finditer(text)}
    return "ENTRY" in commands and "FUNCTION" in commands and bool(commands & {"READ", "EXECUTE", "ITERATE"})


def _is_aux(text: str) -> bool:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return False
    aux_lines = sum(1 for ln in lines if _AUX_COMMAND.match(ln))
    if aux_lines * 2 >= len(lines) and _AUX_STRONG.search(text) is not None:
        return True
    return aux_lines == len(lines) and lines[0].startswith("\\relax")


def _hint(name: str | None) -> InputFormat | None:
    if not name or "." not in name:
        return None
    return _EXTENSION_HINT.get(name.rsplit(".", 1)[1].lower())


def _wide_encoding(data: bytes) -> str | None:
    """``UTF-16`` or ``UTF-32`` for text in those encodings (byte-order mark, or ASCII text with
    a NUL byte next to every character), else None."""
    if data.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        return "UTF-32"
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "UTF-16"
    sample = data[:4096]
    if len(sample) >= 8:
        even, odd = sample[0::2], sample[1::2]
        for zeros in (even, odd):
            if zeros.count(0) * 10 >= len(zeros) * 9:
                return "UTF-16"
    return None


def detect_format(data: bytes, name: str | None = None) -> Detection:
    """Detect the format of one input from its bytes; ``name`` is used only as a tie-breaker.

    Raises :class:`UnsupportedFormatError` (exit code 3) when the content matches no format.
    """
    label = name or "<input>"
    if b"%PDF-" in data[:1024]:
        return Detection(InputFormat.PDF, InputRole.MANUSCRIPT)
    if b"\x00" in data:
        wide = _wide_encoding(data)
        if wide is not None:
            raise UnsupportedFormatError(
                f"{label} is {wide} encoded; text inputs must be UTF-8 (or Latin-1/Windows-1252)"
            )
        raise UnsupportedFormatError(f"{label}: binary content is not a supported input format")
    text = _decode(data)
    head = text.lstrip()
    if head.startswith("<"):
        if _BCF_ROOT.search(text):
            return Detection(InputFormat.BCF, InputRole.COMPILED_ARTIFACT)
        if _CSL_ROOT.search(text):
            return Detection(InputFormat.CSL, InputRole.STYLE)
        raise UnsupportedFormatError(f"{label}: XML content is neither a biblatex .bcf nor a CSL style")
    if _is_bst(text):
        return Detection(InputFormat.BST, InputRole.STYLE)
    uncommented = _strip_tex_comments(text)
    is_document = _LATEX_DOC.search(uncommented) is not None
    if not is_document:
        backend = detect_bbl_backend(uncommented)
        if backend is not None:
            return Detection(InputFormat.BBL, InputRole.COMPILED_ARTIFACT, backend)
        if _is_aux(text):
            return Detection(InputFormat.AUX, InputRole.COMPILED_ARTIFACT)
        if _ENTRY_START.search(text):
            dialect = detect_bib_dialect(text)
            fmt = InputFormat.BIBLATEX if dialect == "biblatex" else InputFormat.BIBTEX
            return Detection(fmt, InputRole.BIBLIOGRAPHY, dialect)
    if is_document or _LATEX_MARKUP.search(uncommented):
        return Detection(InputFormat.LATEX, InputRole.MANUSCRIPT)
    hint = _hint(name)
    if hint is not None and hint is not InputFormat.BST:
        if hint is InputFormat.BIBTEX:
            return Detection(hint, InputRole.BIBLIOGRAPHY, "bibtex")
        if hint is InputFormat.BBL:
            return Detection(hint, InputRole.COMPILED_ARTIFACT, None)
        return Detection(hint, role_for(hint))
    raise UnsupportedFormatError(f"{label}: content does not match any supported input format")
