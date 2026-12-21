"""Content-based format detection (FR-002): bytes (+ optional file name hint) -> InputFormat.

Detection looks at the content first; the file name is only a tie-breaker for inputs whose
content is inconclusive (for example an empty ``.bib`` file or one holding only comments).
A file with a wrong extension is classified by its content; content that matches no
format raises :class:`~citeproof.errors.UnsupportedFormatError` naming the file.

Order of the checks (first match wins), from the most to the least specific signature:

0. A pasted reference list (stored as ``pasted-references.txt``) is a ``reflist`` without any
   look at its content: the user said it is a reference list, and a reference may hold
   ``\\emph``, ``@handle (`` or ``%PDF-``. In other ``.txt`` files the signatures below are
   strict: ``%PDF-`` only at the start, BibTeX only with a complete entry head
   (``@type{key,`` at the start of a line), LaTeX only with a document marker.
1. ``%PDF-`` magic within the first 1024 bytes -> ``pdf``.
2. A zip container holding ``word/document.xml`` (Word ``.docx``) or the OpenDocument text
   mimetype (``.odt``) -> ``reflist`` with variant ``docx`` / ``odt``.
3. A word-processor format that is not read: a Word 97-2003 compound file (``.doc``), Rich
   Text (``{\\rtf``) or a file named ``.doc``, ``.rtf`` or ``.pages`` -> unsupported, with the
   hint to save it as ``.docx`` or paste the list (:data:`LEGACY_DOCUMENT_HINT`).
4. Binary content (NUL bytes) -> unsupported, except UTF-16 text named ``.txt`` (with a
   byte-order mark, or without one when every other byte is NUL), which is a ``reflist`` with
   variant ``utf-16-le`` / ``utf-16-be``.
5. XML: a ``bcf:controlfile`` root -> ``bcf``; a CSL ``style`` root -> ``csl``.
6. A BibTeX style program (``ENTRY``, ``FUNCTION`` and ``READ``/``EXECUTE``/``ITERATE``
   commands) -> ``bst``.
7. Without a LaTeX document marker (``\\documentclass``, ``\\begin{document}``):
   biblatex ``.bbl`` markers or ``\\begin{thebibliography}`` -> ``bbl``; a file made of
   ``.aux`` commands -> ``aux``.
8. ``@type{`` / ``@type(`` blocks without LaTeX document markers -> ``bibtex`` or
   ``biblatex`` (:func:`detect_bib_dialect`).
9. LaTeX markup -> ``latex``.
10. The file name: an extension hint for inconclusive content (an empty ``.bib``), and plain
   text named ``.txt`` -> ``reflist`` (a reference list in a citation style). Plain text is a
   reference list ONLY by that name (pasted text is stored as ``pasted-references.txt``),
   never by its content: text without the name is still unsupported.

:func:`detect_bib_dialect` and :func:`detect_bbl_backend` are also used by the readers. All
functions are pure and deterministic.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final, Literal

from citeproof.errors import LEGACY_DOCUMENT_HINT, UnsupportedFormatError
from citeproof.model.enums import InputFormat, InputRole

__all__ = [
    "BIBLATEX_ONLY_FIELDS",
    "BIBLATEX_ONLY_TYPES",
    "LEGACY_DOCUMENT_HINT",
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
    InputFormat.REFLIST: InputRole.BIBLIOGRAPHY,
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
#: In a ``.txt`` file only a complete entry head (``@type{key,``) makes it BibTeX: a reference
#: list may hold ``@handle (...)``.
_TXT_ENTRY_START: Final = re.compile(r"(?m)^[ \t]*@([A-Za-z][\w]*)[ \t]*[{(][ \t]*[^\s,{}()]+[ \t]*,")
#: The name a pasted reference list is stored under (formats.reflist.canonical.PASTED_FILE_NAME).
PASTED_NAME: Final = "pasted-references.txt"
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
    "txt": InputFormat.REFLIST,
}

#: Zip local-file-header magic (``.docx`` and ``.odt`` are zip containers).
_ZIP_MAGIC: Final = b"PK\x03\x04"
#: The first member of an OpenDocument text file is this uncompressed ``mimetype``.
_ODT_MIMETYPE: Final = b"mimetypeapplication/vnd.oasis.opendocument.text"
_DOCX_PART: Final = b"word/document.xml"
_OFFICE_SUFFIXES: Final = frozenset({"docx", "odt"})
#: Word-processor formats that are not read, by file name extension.
_LEGACY_DOCUMENTS: Final = {
    "doc": "Word 97-2003 (.doc)",
    "rtf": "Rich Text (.rtf)",
    "pages": "Apple Pages (.pages)",
}
#: OLE2 compound file magic (Word 97-2003 ``.doc``) and the opening of a Rich Text file.
_OLE_MAGIC: Final = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_RTF_MAGIC: Final = b"{\\rtf"


@dataclass(frozen=True, slots=True)
class Detection:
    """Detected format, its role, and a variant where the format has one.

    ``variant``: for ``bbl`` the generating backend (``"bibtex"`` or ``"biber"``); for
    ``.bib`` files the dialect (also encoded in ``format``); for ``reflist`` how the list is
    stored: ``text`` (a text file), ``utf-16-le`` / ``utf-16-be`` (UTF-16 text), ``docx`` or
    ``odt``; otherwise ``None``.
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


def _suffix(name: str | None) -> str | None:
    if not name or "." not in name:
        return None
    return name.rsplit(".", 1)[1].lower()


def _is_pasted(name: str | None) -> bool:
    return name is not None and name.replace("\\", "/").rsplit("/", 1)[-1] == PASTED_NAME


def _hint(name: str | None) -> InputFormat | None:
    suffix = _suffix(name)
    return None if suffix is None else _EXTENSION_HINT.get(suffix)


def _office_document(data: bytes, name: str | None) -> str | None:
    """``docx`` or ``odt`` for a Word or OpenDocument text file, else None.

    A ``.docx`` names its main part ``word/document.xml`` in the zip directory; an ``.odt``
    starts with its uncompressed ``mimetype`` member. Without either, a zip named ``.docx`` /
    ``.odt`` is still taken as that kind, so that the reader reports what is wrong with it
    rather than "binary content"."""
    if not data.startswith(_ZIP_MAGIC):
        return None
    if data[30 : 30 + len(_ODT_MIMETYPE)] == _ODT_MIMETYPE:
        return "odt"
    if _DOCX_PART in data:
        return "docx"
    suffix = _suffix(name)
    return suffix if suffix in _OFFICE_SUFFIXES else None


def _legacy_document(data: bytes, name: str | None) -> str | None:
    """A description of a word-processor format that is not read (``.doc``, ``.rtf``,
    ``.pages``), by its content or its name, else None."""
    if data.startswith(_OLE_MAGIC):
        return _LEGACY_DOCUMENTS["doc"]
    if data.lstrip(b"\xef\xbb\xbf").startswith(_RTF_MAGIC):
        return _LEGACY_DOCUMENTS["rtf"]
    return _LEGACY_DOCUMENTS.get(_suffix(name) or "")


def _utf16_variant(data: bytes) -> str:
    """``utf-16-le`` or ``utf-16-be`` for UTF-16 text (byte-order mark, else the NUL bytes'
    position: ASCII text in UTF-16-LE has its NULs at odd offsets)."""
    if data.startswith(b"\xff\xfe"):
        return "utf-16-le"
    if data.startswith(b"\xfe\xff"):
        return "utf-16-be"
    sample = data[:4096]
    return "utf-16-le" if sample[1::2].count(0) >= sample[0::2].count(0) else "utf-16-be"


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
    if _is_pasted(name) and b"\x00" not in data:
        # text the user gave as a reference list is never sniffed: a reference may hold \emph,
        # an @handle( or "%PDF-" and is still a reference
        return Detection(InputFormat.REFLIST, InputRole.BIBLIOGRAPHY, "text")
    text_name = _suffix(name) == "txt"
    if (data.lstrip()[:5] == b"%PDF-") if text_name else (b"%PDF-" in data[:1024]):
        return Detection(InputFormat.PDF, InputRole.MANUSCRIPT)
    office = _office_document(data, name)
    if office is not None:
        return Detection(InputFormat.REFLIST, InputRole.BIBLIOGRAPHY, office)
    if data.startswith(_OLE_MAGIC) and (_suffix(name) or "") in _OFFICE_SUFFIXES:
        # a password-protected .docx (or .odt saved by Word) is an encrypted OLE container
        raise UnsupportedFormatError(
            f"{label}: it is protected by a password; save it without one", hint=LEGACY_DOCUMENT_HINT
        )
    legacy = _legacy_document(data, name)
    if legacy is not None:
        raise UnsupportedFormatError(f"{label}: {legacy} files cannot be read", hint=LEGACY_DOCUMENT_HINT)
    if b"\x00" in data:
        wide = _wide_encoding(data)
        if wide == "UTF-16" and text_name:
            return Detection(InputFormat.REFLIST, InputRole.BIBLIOGRAPHY, _utf16_variant(data))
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
        if _suffix(name) != "txt":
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
        if (_TXT_ENTRY_START if text_name else _ENTRY_START).search(text):
            dialect = detect_bib_dialect(text)
            fmt = InputFormat.BIBLATEX if dialect == "biblatex" else InputFormat.BIBTEX
            return Detection(fmt, InputRole.BIBLIOGRAPHY, dialect)
    if is_document or (not text_name and _LATEX_MARKUP.search(uncommented)):
        return Detection(InputFormat.LATEX, InputRole.MANUSCRIPT)
    hint = _hint(name)
    if hint is InputFormat.REFLIST:
        return Detection(InputFormat.REFLIST, InputRole.BIBLIOGRAPHY, "text")
    if hint is not None and hint is not InputFormat.BST:
        if hint is InputFormat.BIBTEX:
            return Detection(hint, InputRole.BIBLIOGRAPHY, "bibtex")
        if hint is InputFormat.BBL:
            return Detection(hint, InputRole.COMPILED_ARTIFACT, None)
        return Detection(hint, role_for(hint))
    raise UnsupportedFormatError(f"{label}: content does not match any supported input format")
