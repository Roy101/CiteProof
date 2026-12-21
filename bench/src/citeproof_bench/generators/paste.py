"""``paste@1.0``: pasted reference lists rendered from the corpus cases (EVALUATION.md 2.17).

The paste track asks what a person sees who pastes a reference list into CiteProof (or names a
``.txt`` or ``.docx`` file). Its inputs are rendered here, deterministically and offline, from
the ``refs.bib`` of the reference cases (``R-*``), so every class keeps its corruption: a
``wrong_doi`` reference still prints the wrong DOI, a fabricated one its invented title.

**Mapping.** :func:`parse_bib` reads the generator's own ``.bib`` format (one field per line);
:func:`csl_item` maps an entry to CSL-JSON with care: braced literal names stay literal,
initials written without dots (``MK``) become ``M. K.`` so the engine abbreviates them as
printed, a book's page count is ``number-of-pages`` (never a range), a report's number is
``number``, an arXiv e-print gets ``arXiv`` as its container and ``arXiv:<id>`` as its number,
and LaTeX escapes of the corpus writer are undone. The entry's class is never read: the
renderer sees entries only (no label leakage).

**Rendering.** citeproc-py (the version pinned by CiteProof) with the CSL styles packaged with
CiteProof and the MLA style pinned in ``bench/data/csl`` (sha256 checked). Ten styles:
:data:`STYLES`. The plain formatter's raw output is cleaned the way a word processor shows it:
white space collapsed, the label separated from the text (citeproc-py glues ``[1]R. Appan``),
and in styles with US quotation rules the period or comma moved inside the closing quote.

**Noise profiles** (:data:`PROFILES`), pure functions of the rendered entries and a seeded
``random.Random``; every class gets the same treatment:

* ``clean``: one reference per paragraph, a blank line between references, labels as printed;
* ``word``: a word-processor copy: a ``References`` heading, one reference per line, curly
  quotes, en dashes in number ranges, no-break spaces after initials, a soft hyphen inside a
  long word, and for numbered styles either a tab after the label or the numbers lost;
* ``pdfcopy``: a copy from a PDF viewer: lines broken at 60 to 95 characters, end-of-line
  hyphenation of long words, half of the DOIs cut across two lines, ``fi``/``fl`` ligatures,
  a page number line between references every five to nine references;
* ``indent``: hard-wrapped at 72 to 88 characters with continuation lines indented (a
  hanging indent typed as spaces);
* ``web``: a copy from a journal web page: ``https://dx.doi.org/`` links, ``[Google
  Scholar]``, ``[CrossRef]``, ``[PubMed]`` and ``View Article`` tokens, two blank lines
  between references;
* ``nodoi``: rendered without DOIs and URLs (a student list);
* ``doiforms``: each DOI written in one of seven forms (``doi:``, ``DOI:``, resolver URL,
  ``%2F``-encoded, trailing period, parentheses, upper case);
* ``glued``: the label glued to the text (``[1]R. Appan``, ``1.Appan R``; author-date lists
  get glued ``n.`` numbers, as a numbered list loses its tab);
* ``mixed``: half of the references in a second style of another family, no labels;
* ``damaged``: one reference cut inside its title and two neighbours merged on one line;
* ``enc``: the clean text written as UTF-8 with a byte-order mark, UTF-16 (with BOM),
  Windows-1252 (when every character fits, else CRLF) or with CRLF line ends.

**Layouts**: ``list`` (the references), ``essay`` (three paragraphs of prose with in-text
citations, a ``References`` heading, then the list) and ``single`` (one reference alone,
without its label). The ``docx`` track writes the clean list as an Office Open XML document
(:func:`docx_bytes`): one paragraph per reference, Word automatic numbering for numbered
styles, italic runs where the style sets italics, DOI links as hyperlinks; every zip member is
stored (no compression, so no zlib version enters the bytes) with a fixed timestamp.

Every reference's code-point span, lines and printed fields are recorded
(:class:`citeproof_bench.gold.GoldPasteEntry`) in the text as the reader reads it (byte-order
mark removed, line ends LF; for ``.docx`` the paragraphs joined by LF, with the label Word
prints and its tab). Two builds give identical bytes.
"""

from __future__ import annotations

import hashlib
import html
import io
import random
import re
import tomllib
import unicodedata
import warnings
import zipfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cache
from itertools import pairwise
from pathlib import Path
from typing import Any, Final, Literal
from xml.sax.saxutils import escape as xml_escape

from citeproof_bench.gold import GoldAuthor, GoldFields, GoldPasteDocument, GoldPasteEntry
from citeproof_bench.pools import initials_of
from citeproof_bench.seeds import SEED_PREFIX, derive, digest, pick, shuffled

__all__ = [
    "GENERATOR",
    "GENERATOR_ID",
    "GOLD_RULES",
    "LAYOUTS",
    "PROFILES",
    "STYLES",
    "VERSION",
    "BibEntry",
    "CaseItems",
    "Name",
    "PasteFile",
    "Rendered",
    "StyleSpec",
    "bare_doi",
    "build_case_files",
    "csl_item",
    "docx_bytes",
    "gold_doi",
    "parse_bib",
    "plan_items",
    "printed_fields",
    "render",
]

GENERATOR: Final = "paste"
VERSION: Final = "1.0"
GENERATOR_ID: Final = f"{GENERATOR}@{VERSION}"
#: Version of the rule that decides which DOI an entry prints (the gold of T-P3 and of E4/E7 on
#: the DOI). ``printed-doi@2``: the DOI of the ``doi`` field, else of a ``https://doi.org/`` URL
#: in the ``url`` field (the renderer prints that URL), without the sentence punctuation a
#: ``doi`` field may carry at its end (``10.3847/...l14.``). The texts do not depend on it (the
#: generator id above seeds every random choice and is unchanged).
#: ``printed-doi@3`` (found on the corpus-v2 paste scoring, written before corpus-v3): a ``doi``
#: field that holds a resolver URL (``https://doi.org/10.1109/...``, also ``dx.doi.org`` and
#: ``doi:``) prints the DOI ``10.1109/...``; the gold is that bare DOI, never the URL. Rule 2 kept
#: the URL, so a reader that read the DOI right counted a silent DOI error.
#: ``printed-doi@4`` (pre-registered 2026-12-20 before any corpus-v3 scoring): the
#: resolver prefix may also be ``https://www.doi.org/`` or have no scheme (``doi.org/10...``),
#: and a percent-encoded slash (``10.1234%2Fabc``, which the reader decodes) is the slash. No
#: entry of the corpus-v1 or corpus-v2 builds has such a form, so their gold is unchanged.
#: ``authors-omitted@1``: an entry whose ``.bib`` author list ends in ``and others`` and whose
#: rendering prints no "et al." (or "and others", an ellipsis) omits authors without a marker
#: (``GoldPasteEntry.authors_omitted``); the texts are the same.
GOLD_RULES: Final = "printed-doi@4,authors-omitted@1"
_ET_AL_RE: Final = re.compile(r"\bet\s*al\b|\band\s+others\b|\.\.\.|\u2026", re.IGNORECASE)
_DOI_URL_RE: Final = re.compile(
    r"^(?:https?://)?(?:www\.|dx\.)?doi\.org/(10\.[0-9]{4,9}(?:/|%2[fF])\S+)$", re.IGNORECASE
)
#: A resolver prefix written in front of a DOI in a ``doi`` field (``printed-doi@4``).
_DOI_RESOLVER_RE: Final = re.compile(
    r"^(?:(?:https?://)?(?:www\.|dx\.)?doi\.org/|doi:\s*)(?=10\.)", re.IGNORECASE
)
_PCT_SLASH_RE: Final = re.compile(r"%2f", re.IGNORECASE)

_HERE: Final = Path(__file__).resolve()
BENCH_DATA: Final = _HERE.parents[3] / "data"
BENCH_CSL: Final = BENCH_DATA / "csl"
CITEPROOF_CSL: Final = _HERE.parents[4] / "src" / "citeproof" / "data" / "csl" / "styles"

Family = Literal["author-date", "numeric", "author-first"]


@dataclass(frozen=True)
class StyleSpec:
    """One rendering style: its id in the benchmark, its CSL file and how its lists look."""

    style_id: str
    csl: str
    numbered: bool
    family: Family
    us_quotes: bool = False

    @property
    def path(self) -> Path:
        if self.csl.startswith("bench:"):
            return BENCH_CSL / self.csl.removeprefix("bench:")
        return CITEPROOF_CSL / self.csl


#: The ten styles of the paste track, in id order.
STYLES: Final[tuple[StyleSpec, ...]] = (
    StyleSpec("acm", "association-for-computing-machinery.csl", True, "numeric", us_quotes=True),
    StyleSpec("apa7", "apa.csl", False, "author-date"),
    StyleSpec("chicago-ad", "chicago-author-date.csl", False, "author-date", us_quotes=True),
    StyleSpec("chicago-nb", "chicago-notes-bibliography.csl", False, "author-first", us_quotes=True),
    StyleSpec("elsevier-harv", "elsevier-harvard.csl", False, "author-date"),
    StyleSpec("harvard", "harvard-cite-them-right.csl", False, "author-date"),
    StyleSpec("ieee", "ieee.csl", True, "numeric", us_quotes=True),
    StyleSpec("mla9", "bench:modern-language-association.csl", False, "author-first", us_quotes=True),
    StyleSpec("springer", "springer-basic-brackets.csl", True, "numeric"),
    StyleSpec("vancouver", "nlm-citation-sequence.csl", True, "numeric"),
)
STYLE_BY_ID: Final[dict[str, StyleSpec]] = {s.style_id: s for s in STYLES}
#: The noise profiles besides ``clean`` (EVALUATION.md 2.17); ``enc`` picks one encoding.
NOISY: Final[tuple[str, ...]] = (
    "word",
    "pdfcopy",
    "indent",
    "web",
    "nodoi",
    "doiforms",
    "glued",
    "mixed",
    "damaged",
    "enc",
)
PROFILES: Final[tuple[str, ...]] = ("clean", *NOISY)
LAYOUTS: Final[tuple[str, ...]] = ("list", "essay", "single")
ENCODINGS: Final[tuple[str, ...]] = ("utf-8-sig", "utf-16", "cp1252", "utf-8-crlf")


# ============================================================================ the .bib entries


@dataclass(frozen=True)
class Name:
    family: str
    given: str = ""
    literal: bool = False


@dataclass(frozen=True)
class BibEntry:
    """One entry of a generated ``refs.bib``: printed values with LaTeX escapes undone."""

    key: str
    entry_type: str
    authors: tuple[Name, ...] = ()
    truncated: bool = False
    editors: tuple[Name, ...] = ()
    values: Mapping[str, str] = field(default_factory=dict)


_ENTRY_RE: Final = re.compile(r"@(\w+)\{([^,\n]+),\n(.*?)\n\}", re.S)
_FIELD_RE: Final = re.compile(r"^\s+(\w+) = \{(.*)\},$")
_ESCAPES: Final = (
    ("\\textasciitilde{}", "~"),
    ("\\textasciicircum{}", "^"),
    ("\\&", "&"),
    ("\\%", "%"),
    ("\\$", "$"),
    ("\\#", "#"),
    ("\\_", "_"),
)


def unlatex(value: str) -> str:
    """A field value of the corpus writer as printed text (escapes undone, braces removed, the
    LaTeX dashes ``---`` and ``--`` written as the em and en dash they typeset as)."""
    for a, b in _ESCAPES:
        value = value.replace(a, b)
    value = value.replace("---", "\u2014").replace("--", "\u2013")
    return value.replace("{", "").replace("}", "")


def _split_top(text: str, sep: str) -> list[str]:
    """``text`` split at ``sep`` outside braces."""
    out: list[str] = []
    depth = 0
    start = 0
    i = 0
    while i < len(text):
        c = text[i]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        elif depth == 0 and text.startswith(sep, i):
            out.append(text[start:i])
            i += len(sep)
            start = i
            continue
        i += 1
    out.append(text[start:])
    return out


def _names(value: str) -> tuple[tuple[Name, ...], bool]:
    parts = [p.strip() for p in _split_top(value, " and ")]
    truncated = bool(parts) and parts[-1] == "others"
    if truncated:
        parts = parts[:-1]
    names: list[Name] = []
    for p in parts:
        if p.startswith("{") and p.endswith("}") and _split_top(p[1:-1], ",") == [p[1:-1]]:
            names.append(Name(family=unlatex(p[1:-1]), literal=True))
            continue
        pieces = [x.strip() for x in _split_top(p, ",")]
        if len(pieces) == 1:
            names.append(Name(family=unlatex(pieces[0])))
        elif len(pieces) == 2:
            names.append(Name(family=unlatex(pieces[0]), given=unlatex(pieces[1])))
        else:  # family, suffix, given: the suffix is printed after the given names
            names.append(Name(family=unlatex(pieces[0]), given=unlatex(f"{pieces[2]}, {pieces[1]}")))
    return tuple(names), truncated


def parse_bib(text: str) -> list[BibEntry]:
    """The entries of a generated ``.bib`` file, in file order."""
    out: list[BibEntry] = []
    for m in _ENTRY_RE.finditer(text):
        values: dict[str, str] = {}
        authors: tuple[Name, ...] = ()
        editors: tuple[Name, ...] = ()
        truncated = False
        for line in m.group(3).splitlines():
            fm = _FIELD_RE.match(line)
            if not fm:
                continue
            name, raw = fm.group(1), fm.group(2)
            if name == "author":
                authors, truncated = _names(raw)
            elif name == "editor":
                editors, _ = _names(raw)
            else:
                values[name] = unlatex(raw)
        out.append(
            BibEntry(
                key=m.group(2).strip(),
                entry_type=m.group(1).lower(),
                authors=authors,
                truncated=truncated,
                editors=editors,
                values=values,
            )
        )
    return out


# ============================================================================ gold -> CSL

_CSL_TYPES: Final[dict[str, str]] = {
    "article": "article-journal",
    "inproceedings": "paper-conference",
    "incollection": "chapter",
    "book": "book",
    "phdthesis": "thesis",
    "mastersthesis": "thesis",
    "techreport": "report",
    "misc": "article",
}
_RUN_OF_CAPS: Final = re.compile(r"^[A-Z]{2,3}$")
_PAGE_RANGE: Final = re.compile(r"[-\u2013\u2014]")


def _given(given: str) -> str:
    """Given names as the engine should abbreviate them: ``MK`` -> ``M. K.``, ``J`` -> ``J.``."""
    words: list[str] = []
    for w in given.split():
        if _RUN_OF_CAPS.match(w):
            words.append(" ".join(f"{c}." for c in w))
        elif len(w) == 1 and w.isalpha() and w.isupper():
            words.append(f"{w}.")
        else:
            words.append(w)
    return " ".join(words)


def _person(n: Name) -> dict[str, str]:
    if n.literal or not n.given:
        return {"literal": n.family} if n.literal else {"family": n.family}
    return {"family": n.family, "given": _given(n.given)}


def csl_item(e: BibEntry, *, with_doi: bool = True) -> dict[str, Any]:
    """CSL-JSON of one entry (module docstring); ``with_doi`` False drops DOI and URL."""
    v = e.values
    t = e.entry_type
    item: dict[str, Any] = {"id": e.key, "type": _CSL_TYPES.get(t, "document")}
    if v.get("title"):
        item["title"] = v["title"]
    if e.authors:
        item["author"] = [_person(n) for n in e.authors]
    if e.editors:
        item["editor"] = [_person(n) for n in e.editors]
    year = re.sub(r"\D", "", v.get("year", ""))[:4]
    if year:
        item["issued"] = {"date-parts": [[int(year)]]}
    container = v.get("journal") or v.get("booktitle")
    if container:
        item["container-title"] = container
    if v.get("volume"):
        item["volume"] = v["volume"]
    if v.get("number"):
        item["number" if t == "techreport" else "issue"] = v["number"]
    pages = v.get("pages")
    if pages:
        if t in ("book", "phdthesis", "mastersthesis", "techreport") and not _PAGE_RANGE.search(pages):
            item["number-of-pages"] = pages
        else:
            item["page"] = pages
    publisher = v.get("publisher") or v.get("school") or v.get("institution")
    if publisher:
        item["publisher"] = publisher
    if v.get("address"):
        item["publisher-place"] = v["address"]
    if v.get("edition"):
        item["edition"] = v["edition"]
    if v.get("series"):
        item["collection-title"] = v["series"]
    if v.get("isbn"):
        item["ISBN"] = v["isbn"]
    if t in ("phdthesis", "mastersthesis"):
        item["genre"] = "PhD thesis" if t == "phdthesis" else "Master's thesis"
    if v.get("eprint") and v.get("archiveprefix", "").lower() == "arxiv":
        if "container-title" not in item:
            item["publisher"] = "arXiv"
        item["number"] = f"arXiv:{v['eprint']}"
    if with_doi:
        if v.get("doi"):
            item["DOI"] = v["doi"]
        elif v.get("url"):
            item["URL"] = v["url"]
    return item


def bare_doi(value: str) -> str:
    """``value`` without a resolver prefix (``https://doi.org/``, ``http://dx.doi.org/``,
    ``https://www.doi.org/``, ``doi.org/``, ``doi:``) in front of a DOI, with a percent-encoded
    slash decoded (gold rule ``printed-doi@4``); anything else unchanged."""
    v = _DOI_RESOLVER_RE.sub("", value.strip(), count=1)
    return _PCT_SLASH_RE.sub("/", v) if v.startswith("10.") else v


def gold_doi(e: BibEntry) -> str | None:
    """The DOI ``e`` prints (:data:`GOLD_RULES`), lower case, or ``None``."""
    value = bare_doi(e.values.get("doi") or "")
    if not value:
        m = _DOI_URL_RE.match((e.values.get("url") or "").strip())
        value = _PCT_SLASH_RE.sub("/", m.group(1)) if m else ""
    value = value.rstrip(".,;").lower()
    return value or None


def printed_fields(e: BibEntry, *, doi: bool) -> GoldFields:
    """What the entry prints (the extraction gold of a rendering); ``doi`` False when the
    rendered text does not carry the DOI."""
    year = re.sub(r"\D", "", e.values.get("year", ""))[:4]
    return GoldFields(
        title=e.values.get("title"),
        authors=tuple(
            GoldAuthor(family=a.family, initials=initials_of(a.given), literal=a.literal) for a in e.authors
        ),
        authors_truncated=e.truncated,
        year=int(year) if year else None,
        container=e.values.get("journal") or e.values.get("booktitle"),
        volume=e.values.get("volume"),
        issue=e.values.get("number"),
        pages=e.values.get("pages"),
        doi=gold_doi(e) if doi else None,
        entry_type=e.entry_type,
    )


# ============================================================================ rendering


@dataclass(frozen=True)
class Rendered:
    """One rendered reference: the printed label (``None`` when the style prints none), the
    text without the label, and the italic spans of that text."""

    key: str
    label: str | None
    body: str
    italic: tuple[tuple[int, int], ...] = ()


_LABEL_RE: Final = re.compile(r"^(\[\d+\]|\d+\.)\s*")
_TAG_RE: Final = re.compile(r"<(/?)(i|b|span)[^>]*>")


@cache
def _sha256_ok(path: Path) -> bool:
    if path.parent == BENCH_CSL:
        manifest = tomllib.loads((BENCH_CSL / "SOURCES.toml").read_text(encoding="utf-8"))
        want = {f["path"]: f["sha256"] for f in manifest["file"]}
        return want.get(path.name) == hashlib.sha256(path.read_bytes()).hexdigest()
    return path.is_file()


@cache
def _style(path: Path) -> Any:
    from citeproc import CitationStylesStyle

    if not _sha256_ok(path):
        raise ValueError(f"{path.name}: the CSL file differs from its pinned sha256")
    return CitationStylesStyle(str(path), locale="en-US", validate=False)


def _bibliography(style: Any, items: Sequence[Mapping[str, Any]], fmt: Any) -> list[tuple[str, str]]:
    from citeproc import Citation, CitationItem, CitationStylesBibliography
    from citeproc.source.json import CiteProcJSON

    bib = CitationStylesBibliography(style, CiteProcJSON([dict(i) for i in items]), fmt)
    cites = [Citation([CitationItem(i["id"])]) for i in items]
    for c in cites:
        bib.register(c)
    for c in cites:
        bib.cite(c, lambda _item: None)
    bib.sort()
    entries = [str(e) for e in bib.bibliography()]
    keys = [str(k) for k in bib.keys]
    if len(entries) != len(keys):
        raise ValueError("citeproc-py returned a bibliography of another length")
    return list(zip(keys, entries, strict=True))


def _clean(spec: StyleSpec, text: str) -> tuple[str | None, str]:
    text = " ".join(text.split())
    m = _LABEL_RE.match(text)
    label = None
    if m:
        label, text = m.group(1), text[m.end() :]
    if spec.us_quotes:
        text = re.sub(r"([\u201d\u2019])([.,])", r"\2\1", text)
    return label, text


def _italic_spans(body: str, html_text: str) -> tuple[tuple[int, int], ...]:
    """Spans of ``body`` that the HTML rendering sets in ``<i>`` (located by their text)."""
    spans: list[tuple[int, int]] = []
    pos = 0
    for m in re.finditer(r"<i>(.*?)</i>", html_text, re.S):
        piece = " ".join(html.unescape(_TAG_RE.sub("", m.group(1))).split())
        if not piece:
            continue
        i = body.find(piece, pos)
        if i < 0:
            continue
        spans.append((i, i + len(piece)))
        pos = i + len(piece)
    return tuple(spans)


def render(spec: StyleSpec, entries: Sequence[BibEntry], *, with_doi: bool = True) -> list[Rendered]:
    """The entries rendered in ``spec``, in the style's bibliography order."""
    from citeproc import formatter

    items = [csl_item(e, with_doi=with_doi) for e in entries]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        style = _style(spec.path)
        plain = _bibliography(style, items, formatter.plain)
        rich = dict(_bibliography(style, items, formatter.html))
    out: list[Rendered] = []
    for key, text in plain:
        label, body = _clean(spec, text)
        if not spec.numbered:
            label = None
        out.append(Rendered(key, label, body, _italic_spans(body, rich.get(key, ""))))
    return out


# ============================================================================ text assembly


@dataclass
class _Piece:
    key: str
    label: str | None
    style: str
    doi_input: bool
    damaged: Literal["truncated", "merged"] | None = None


class _Text:
    """The list text being assembled, with the code-point span of every reference."""

    def __init__(self) -> None:
        self.parts: list[str] = []
        self.n = 0
        self.spans: list[tuple[_Piece, int, int]] = []

    def add(self, s: str) -> None:
        self.parts.append(s)
        self.n += len(s)

    def entry(self, piece: _Piece, s: str) -> None:
        start = self.n
        self.add(s)
        self.spans.append((piece, start, self.n))

    def text(self) -> str:
        return "".join(self.parts)


_DOI_IN_TEXT: Final = re.compile(r"10\.\d{4,9}/\S+")


def _carries(body: str, doi: str | None) -> bool:
    """Whether ``body`` prints ``doi`` (also upper case or ``%2F``-encoded, or cut across lines)."""
    if not doi:
        return False
    flat = re.sub(r"\s+", "", body).lower().replace("%2f", "/")
    return doi.lower() in flat


def _full(r: Rendered, sep: str = " ") -> str:
    return f"{r.label}{sep}{r.body}" if r.label else r.body


# -- word ------------------------------------------------------------------------------------------

_INITIAL_SPACE: Final = re.compile(r"(?<=\b[A-Z]\.) (?=[A-Z])")
_LONG_WORD: Final = re.compile(r"\b[A-Za-z]{10,}\b")


def _outside_links(body: str, fn: Callable[[str], str]) -> str:
    """``fn`` applied to the text between URLs and DOIs (a word processor leaves links alone)."""
    pieces = re.split(r"(\S*(?:https?://|doi:|10\.\d{4,9}/)\S*)", body)
    return "".join(p if i % 2 else fn(p) for i, p in enumerate(pieces))


def _typography(text: str) -> str:
    text = re.sub(r'"([^"]*)"', "\u201c\\1\u201d", text)
    text = re.sub(r"(?<=\w)'(?=\w)", "\u2019", text)
    return re.sub(r"(?<=\d)-(?=\d)", "\u2013", text)


def _wordify(body: str, rng: random.Random) -> str:
    body = _outside_links(body, _typography)
    body = _INITIAL_SPACE.sub(lambda _m: "\u00a0" if rng.random() < 0.5 else " ", body)
    if rng.random() < 0.3:
        words = [m for m in _LONG_WORD.finditer(body) if not _DOI_IN_TEXT.search(body[: m.end()][-40:])]
        if words:
            m = pick(rng, words)
            cut = m.start() + len(m.group(0)) // 2
            body = body[:cut] + "\u00ad" + body[cut:]
    return body


# -- line breaking ---------------------------------------------------------------------------------

_LIGATURES: Final = (("ffi", "\ufb03"), ("ffl", "\ufb04"), ("fi", "\ufb01"), ("fl", "\ufb02"))


def _ligate(text: str) -> str:
    """``fi``/``fl`` ligatures outside DOIs and URLs."""
    out: list[str] = []
    for tok in re.split(r"(\s+)", text):
        if "/" in tok or "10." in tok:
            out.append(tok)
            continue
        for a, b in _LIGATURES:
            tok = tok.replace(a, b)
        out.append(tok)
    return "".join(out)


def _doi_cut(word: str) -> int | None:
    """Where a typeset DOI breaks: after the first dot past the prefix's slash."""
    m = _DOI_IN_TEXT.search(word)
    if m is None:
        return None
    slash = word.find("/", m.start())
    dot = word.find(".", slash)
    if slash < 0 or dot < 0 or dot >= len(word) - 2:
        return None
    return dot + 1


def _wrap(
    text: str,
    width: int,
    rng: random.Random,
    *,
    hyphenate: bool = False,
    cut_doi: bool = False,
) -> list[str]:
    """Greedy line breaking at spaces; with ``hyphenate`` long words may be split with a hyphen
    at a line end; with ``cut_doi`` the DOI is always cut across two lines."""
    lines: list[str] = []
    cur = ""
    for w in text.split(" "):
        cut = _doi_cut(w) if cut_doi else None
        if cut is not None:
            head, tail = w[:cut], w[cut:]
            if cur and len(cur) + 1 + len(head) > width:
                lines.append(cur)
                cur = ""
            cur = f"{cur} {head}" if cur else head
            lines.append(cur)
            cur = tail
            continue
        cand = f"{cur} {w}" if cur else w
        if len(cand) <= width or not cur:
            cur = cand
            continue
        if hyphenate and re.fullmatch(r"[A-Za-z]{8,}[.,;:]?", w) and rng.random() < 0.4:
            room = width - len(cur) - 2
            k = min(room, len(w.rstrip(".,;:")) - 3)
            if k >= 3:
                lines.append(f"{cur} {w[:k]}-")
                cur = w[k:]
                continue
        lines.append(cur)
        cur = w
    if cur:
        lines.append(cur)
    return lines


# -- DOI forms -------------------------------------------------------------------------------------

_DOI_FORM_RE: Final = r"(?:https?://(?:dx\.)?doi\.org/|doi:\s?|DOI:\s?)?"
DOI_FORMS: Final[tuple[str, ...]] = ("doi:", "DOI: ", "url", "encoded", "period", "parens", "upper")


def _doi_variant(doi: str, form: str) -> str:
    if form == "doi:":
        return f"doi:{doi}"
    if form == "DOI: ":
        return f"DOI: {doi}"
    if form == "encoded":
        return "https://doi.org/" + doi.replace("/", "%2F", 1)
    if form == "period":
        return f"https://doi.org/{doi}."
    if form == "parens":
        return f"(https://doi.org/{doi})"
    if form == "upper":
        return f"https://doi.org/{doi.upper()}"
    return f"https://doi.org/{doi}"


def _replace_doi(body: str, doi: str, new: str) -> str:
    rx = re.compile(_DOI_FORM_RE + re.escape(doi) + r"\.?", re.IGNORECASE)
    m = rx.search(body)
    if m is None:
        return body
    tail = body[m.end() :]
    if m.group(0).endswith(".") and not new.endswith(".") and not tail.strip():
        new += "."
    return body[: m.start()] + new + tail


# -- essay prose -----------------------------------------------------------------------------------

_PROSE: Final[tuple[str, ...]] = (
    "The question has been studied from several directions over the last decades.",
    "Earlier work described the main effects in some detail ({c}).",
    "Later studies extended these observations to new settings ({c}).",
    "Methods differ between the studies, which makes direct comparison difficult.",
    "A common assumption is that the effect is stable across samples ({c}).",
    "This assumption has been questioned in more recent work ({c}).",
    "Here we summarise the evidence and point out open questions.",
    "The data were collected and analysed with standard procedures.",
    "Results were broadly consistent with the literature ({c}).",
    "Some differences remain and are discussed below.",
    "Limitations of the present summary are noted at the end of each section.",
    "Further work could test these ideas with larger samples ({c}).",
)


def _citation(e: BibEntry) -> str:
    first = e.authors[0].family if e.authors else (e.values.get("title") or "Anon").split()[0]
    year = re.sub(r"\D", "", e.values.get("year", ""))[:4] or "n.d."
    return f"{first}, {year}"


def _prose(entries: Sequence[BibEntry], rng: random.Random) -> str:
    paragraphs: list[str] = []
    for _ in range(3):
        sentences = [pick(rng, _PROSE) for _ in range(rng.randint(3, 5))]
        paragraphs.append(" ".join(s.format(c=_citation(pick(rng, entries))) for s in sentences))
    return "\n\n".join(paragraphs)


# ============================================================================ one file


@dataclass(frozen=True)
class PasteFile:
    """One built input: file name, bytes and its gold document (``sha256`` filled in)."""

    name: str
    data: bytes
    gold: GoldPasteDocument


def _lines_of(text: str, start: int, end: int) -> tuple[int, int]:
    first = text.count("\n", 0, start) + 1
    last = text.count("\n", 0, max(start, end - 1)) + 1
    return first, last


def _gold_entries(
    text: str,
    pieces: Sequence[tuple[_Piece, int, int]],
    by_key: Mapping[str, BibEntry],
    noise: str,
) -> tuple[GoldPasteEntry, ...]:
    out: list[GoldPasteEntry] = []
    for order, (p, start, end) in enumerate(pieces, 1):
        line, end_line = _lines_of(text, start, end)
        out.append(
            GoldPasteEntry(
                order=order,
                key=p.key,
                label=p.label,
                start=start,
                end=end,
                line=line,
                end_line=end_line,
                fields=printed_fields(by_key[p.key], doi=p.doi_input),
                style=p.style,
                noise=noise,
                doi_input=p.doi_input,
                damaged=p.damaged,
                authors_omitted=by_key[p.key].truncated and _ET_AL_RE.search(text[start:end]) is None,
            )
        )
    return tuple(out)


Renderer = Callable[[StyleSpec, bool], list[Rendered]]


def _assemble(
    spec: StyleSpec,
    entries: Sequence[BibEntry],
    noise: str,
    layout: str,
    rng: random.Random,
    rendered_of: Renderer | None = None,
) -> tuple[str, list[tuple[_Piece, int, int]], str, bool]:
    """(canonical text, entry spans, encoding, numbered) of one paste file."""
    by_key = {e.key: e for e in entries}
    if rendered_of is None:

        def rendered_of(s: StyleSpec, with_doi: bool) -> list[Rendered]:
            return render(s, entries, with_doi=with_doi)

    rendered = rendered_of(spec, noise != "nodoi")
    doc = _Text()
    numbered = spec.numbered
    encoding = "utf-8"

    def piece(r: Rendered, body: str, label: str | None, *, style: str | None = None) -> _Piece:
        return _Piece(r.key, label, style or spec.style_id, _carries(body, gold_doi(by_key[r.key])))

    if layout == "essay":
        doc.add(_prose(entries, rng) + "\n\nReferences\n\n")
    if layout == "single":
        r = rendered[0]
        doc.entry(piece(r, r.body, None), r.body)
        doc.add("\n")
        return doc.text(), doc.spans, encoding, False

    if noise in ("clean", "nodoi", "enc"):
        for i, r in enumerate(rendered):
            if i:
                doc.add("\n\n")
            doc.entry(piece(r, r.body, r.label), _full(r))
        if noise == "enc":
            encoding = pick(rng, ENCODINGS)
    elif noise == "word":
        doc.add("References\n")
        mode = pick(rng, ("tab", "lost")) if spec.numbered else "none"
        numbered = mode == "tab"
        for i, r in enumerate(rendered):
            if i:
                doc.add("\n")
            body = _wordify(r.body, rng)
            label = r.label if mode == "tab" else None
            doc.entry(piece(r, body, label), f"{label}\t{body}" if label else body)
    elif noise == "pdfcopy":
        width = rng.randint(60, 95)
        every = rng.randint(5, 9)
        page = rng.randint(2, 30)
        for i, r in enumerate(rendered):
            if i:
                doc.add("\n")
                if i % every == 0:
                    doc.add(f"{page}\n")
                    page += 1
            body = _ligate(r.body)
            cut = bool(_doi_cut(body)) and rng.random() < 0.5
            lines = _wrap(_full(replace(r, body=body)), width, rng, hyphenate=True, cut_doi=cut)
            doc.entry(piece(r, body, r.label), "\n".join(lines))
    elif noise == "indent":
        width = rng.randint(72, 88)
        indent = " " * rng.randint(3, 5)
        for i, r in enumerate(rendered):
            if i:
                doc.add("\n")
            lines = _wrap(_full(r), width, rng)
            doc.entry(piece(r, r.body, r.label), "\n".join([lines[0], *(indent + x for x in lines[1:])]))
    elif noise == "web":
        for i, r in enumerate(rendered):
            if i:
                doc.add("\n\n\n")
            body = re.sub(r"https?://doi\.org/", "https://dx.doi.org/", r.body)
            tokens: list[str] = []
            if rng.random() < 0.2:
                tokens.append("View Article")
            tokens.append("[Google Scholar]")
            if _carries(body, by_key[r.key].values.get("doi")):
                tokens.append("[CrossRef]")
            if rng.random() < 0.3:
                tokens.append("[PubMed]")
            doc.entry(piece(r, body, r.label), _full(replace(r, body=body)) + " " + " ".join(tokens))
    elif noise == "doiforms":
        for i, r in enumerate(rendered):
            if i:
                doc.add("\n\n")
            doi = by_key[r.key].values.get("doi")
            body = r.body
            if doi and _carries(body, doi):
                body = _replace_doi(body, doi, _doi_variant(doi, pick(rng, DOI_FORMS)))
            doc.entry(piece(r, body, r.label), _full(replace(r, body=body)))
    elif noise == "glued":
        numbered = True
        for i, r in enumerate(rendered, 1):
            if i > 1:
                doc.add("\n")
            label = r.label or f"{i}."
            doc.entry(piece(r, r.body, label), label + r.body)
    elif noise == "mixed":
        numbered = False
        other = pick(rng, [s for s in STYLES if s.family != spec.family and s.style_id != spec.style_id])
        second = {r.key: r for r in rendered_of(other, True)}
        keys = [r.key for r in rendered]
        swap = set(shuffled(rng, keys)[: len(keys) // 2])
        for i, r in enumerate(rendered):
            if i:
                doc.add("\n\n")
            if r.key in swap:
                s = second[r.key]
                doc.entry(piece(s, s.body, None, style=other.style_id), s.body)
            else:
                doc.entry(piece(r, r.body, None), r.body)
    elif noise == "damaged":
        n = len(rendered)
        cut_at = rng.randrange(n)
        merge_candidates = [i for i in range(n - 1) if cut_at not in (i, i + 1)]
        merge_at = pick(rng, merge_candidates) if merge_candidates else None
        for i, r in enumerate(rendered):
            if i:
                doc.add(" " if merge_at == i - 1 else "\n\n")
            body = r.body
            damaged: Literal["truncated", "merged"] | None = None
            if i == cut_at:
                body = _truncate(body, by_key[r.key].values.get("title") or "")
                damaged = "truncated"
            elif merge_at is not None and i in (merge_at, merge_at + 1):
                damaged = "merged"
            p = piece(r, body, r.label)
            p.damaged = damaged
            doc.entry(p, _full(replace(r, body=body)))
    else:
        raise ValueError(f"unknown noise profile {noise!r}")
    doc.add("\n")
    return doc.text(), doc.spans, encoding, numbered


def _truncate(body: str, title: str) -> str:
    """``body`` cut at a word boundary inside its title (a partial copy)."""
    i = body.lower().find(title[:20].lower()) if title else -1
    if i < 0:
        return body[: max(10, len(body) // 2)].rstrip()
    stop = i + max(4, len(title) // 2)
    space = body.rfind(" ", i + 1, stop)
    return body[: space if space > i else stop].rstrip(" ,.:;")


def _encode(text: str, encoding: str) -> tuple[bytes, str]:
    """File bytes of the canonical ``text`` and the encoding actually written."""
    if encoding == "utf-8-sig":
        return b"\xef\xbb\xbf" + text.encode("utf-8"), encoding
    if encoding == "utf-16":
        return b"\xff\xfe" + text.encode("utf-16-le"), encoding
    if encoding == "cp1252":
        try:
            return text.encode("cp1252"), encoding
        except UnicodeEncodeError:
            encoding = "utf-8-crlf"
    if encoding == "utf-8-crlf":
        return text.replace("\n", "\r\n").encode("utf-8"), encoding
    return text.encode("utf-8"), "utf-8"


# ============================================================================ .docx

_W_NS: Final = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_R_NS: Final = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_ZIP_TIME: Final = (1980, 1, 1, 0, 0, 0)
_URL_RE: Final = re.compile(r"https?://\S+?(?=[.,;)]?(?:\s|$))")


@dataclass(frozen=True)
class DocxParagraph:
    text: str
    italic: tuple[tuple[int, int], ...] = ()
    numbered: bool = False


def _runs(text: str, italic: Sequence[tuple[int, int]], links: list[str]) -> str:
    """The runs of one paragraph: italic spans as italic runs, URLs as hyperlinks."""
    cuts = {0, len(text)}
    for a, b in italic:
        cuts.update((a, b))
    urls = [(m.start(), m.end()) for m in _URL_RE.finditer(text)]
    for a, b in urls:
        cuts.update((a, b))
    points = sorted(c for c in cuts if 0 <= c <= len(text))
    out: list[str] = []
    for a, b in pairwise(points):
        if a == b:
            continue
        piece = text[a:b]
        it = any(x <= a and b <= y for x, y in italic)
        url = next(((x, y) for x, y in urls if x <= a and b <= y), None)
        props = ('<w:rStyle w:val="Hyperlink"/>' if url is not None else "") + ("<w:i/>" if it else "")
        rpr = f"<w:rPr>{props}</w:rPr>" if props else ""
        run = f'<w:r>{rpr}<w:t xml:space="preserve">{xml_escape(piece)}</w:t></w:r>'
        if url is not None:
            target = text[url[0] : url[1]]
            if target not in links:
                links.append(target)
            run = f'<w:hyperlink r:id="rIdLink{links.index(target) + 1}">{run}</w:hyperlink>'
        out.append(run)
    return "".join(out)


def docx_bytes(paragraphs: Sequence[DocxParagraph], *, label_text: str | None = None) -> bytes:
    """A minimal Word document: one ``w:p`` per paragraph; numbered paragraphs use automatic
    numbering whose level text is ``label_text`` (``[%1]`` or ``%1.``) followed by a tab."""
    links: list[str] = []
    body: list[str] = []
    for p in paragraphs:
        ppr = (
            '<w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr>'
            if p.numbered and label_text
            else ""
        )
        body.append(f"<w:p>{ppr}{_runs(p.text, p.italic, links)}</w:p>")
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f'<w:document xmlns:w="{_W_NS}" xmlns:r="{_R_NS}"><w:body>{"".join(body)}'
        '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/></w:sectPr></w:body></w:document>'
    )
    rels = [
        f'<Relationship Id="rIdLink{i}" Type="{_R_NS}/hyperlink" '
        f'Target="{xml_escape(u, {chr(34): "&quot;"})}" '
        'TargetMode="External"/>'
        for i, u in enumerate(links, 1)
    ]
    numbered = any(p.numbered for p in paragraphs) and label_text is not None
    if numbered:
        rels.insert(0, f'<Relationship Id="rIdNumbering" Type="{_R_NS}/numbering" Target="numbering.xml"/>')
    members: list[tuple[str, str]] = [
        (
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" '
            'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/'
            'vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            + (
                '<Override PartName="/word/numbering.xml" ContentType="application/'
                'vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/>'
                if numbered
                else ""
            )
            + "</Types>",
        ),
        (
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="{_R_NS}/officeDocument" Target="word/document.xml"/>'
            "</Relationships>",
        ),
        ("word/document.xml", document),
        (
            "word/_rels/document.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + "".join(rels)
            + "</Relationships>",
        ),
    ]
    if numbered and label_text is not None:
        members.append(
            (
                "word/numbering.xml",
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                f'<w:numbering xmlns:w="{_W_NS}"><w:abstractNum w:abstractNumId="0">'
                '<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/>'
                f'<w:suff w:val="tab"/><w:lvlText w:val="{label_text}"/></w:lvl></w:abstractNum>'
                '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num></w:numbering>',
            )
        )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
        for name, text in members:
            info = zipfile.ZipInfo(name, date_time=_ZIP_TIME)
            info.create_system = 0
            info.external_attr = 0o600 << 16
            info.compress_type = zipfile.ZIP_STORED
            zf.writestr(info, text.encode("utf-8"))
    return buf.getvalue()


def _docx_file(
    spec: StyleSpec, entries: Sequence[BibEntry], rendered: Sequence[Rendered]
) -> tuple[bytes, str, list[tuple[_Piece, int, int]], bool]:
    """(docx bytes, the text the reader reads, entry spans, numbered) of a clean list."""
    by_key = {e.key: e for e in entries}
    paragraphs: list[DocxParagraph] = []
    label_text: str | None = None
    doc = _Text()
    for i, r in enumerate(rendered):
        if i:
            doc.add("\n")
        label = None
        if spec.numbered and r.label:
            label_text = "[%1]" if r.label.startswith("[") else "%1."
            label = r.label
        p = _Piece(r.key, label, spec.style_id, _carries(r.body, gold_doi(by_key[r.key])))
        doc.entry(p, f"{label}\t{r.body}" if label else r.body)
        paragraphs.append(DocxParagraph(r.body, r.italic, numbered=label is not None))
    doc.add("\n")
    return docx_bytes(paragraphs, label_text=label_text), doc.text(), doc.spans, label_text is not None


# ============================================================================ items of a case


@dataclass(frozen=True)
class CaseItems:
    """The paste-track files of one case: ``(track, style, noise, layout)`` each."""

    case_id: str
    items: tuple[tuple[str, str, str, str], ...]


def plan_items(cases_by_split: Mapping[str, Sequence[str]], seed: int) -> dict[str, CaseItems]:
    """Which renderings every case gets (EVALUATION.md 2.17, "Assignment").

    Every case: every style clean (``paste-<style>``); the ``docx`` of two styles; one essay;
    one single-reference file in each of two styles. Noisy renderings: every (style, noise)
    pair is dealt twice over the dev cases and once over the cases of every other split, each
    pair to the case with the fewest noisy files that does not have it yet (ties: case order,
    the deal order is a seeded shuffle), so a case never gets one pair twice."""
    out: dict[str, CaseItems] = {}
    n_styles = len(STYLES)
    for split in sorted(cases_by_split):
        cases = sorted(cases_by_split[split])
        if not cases:
            continue
        reps = 2 if split == "dev" else 1
        pairs = [(s.style_id, n) for s in STYLES for n in NOISY] * reps
        deal = shuffled(derive(GENERATOR_ID, "pairs", seed, split), pairs)
        noisy: dict[str, list[tuple[str, str]]] = {c: [] for c in cases}
        for pair in deal:
            free = [c for c in cases if pair not in noisy[c]]
            if not free:
                continue
            target = min(free, key=lambda c: (len(noisy[c]), cases.index(c)))
            noisy[target].append(pair)
        for idx, case in enumerate(cases):
            items: list[tuple[str, str, str, str]] = []
            for s in STYLES:
                items.append((f"paste-{s.style_id}", s.style_id, "clean", "list"))
            for style, noise in sorted(noisy[case]):
                items.append((f"paste-{style}-{noise}", style, noise, "list"))
            for k in (2 * idx, 2 * idx + 1):
                s = STYLES[k % n_styles]
                items.append((f"docx-{s.style_id}", s.style_id, "clean", "list"))
            essay = STYLES[(3 * idx + 1) % n_styles]
            items.append((f"paste-{essay.style_id}-essay", essay.style_id, "clean", "essay"))
            for k in (7 * idx + 2, 7 * idx + 5):
                s = STYLES[k % n_styles]
                items.append((f"paste-{s.style_id}-single", s.style_id, "clean", "single"))
            out[case] = CaseItems(case, tuple(sorted(items)))
    return out


def build_case_files(
    case_id: str,
    split: str,
    bib_text: str,
    items: CaseItems,
    seed: int,
    *,
    sha256: Callable[[bytes], str] = lambda b: hashlib.sha256(b).hexdigest(),
) -> list[PasteFile]:
    """Every paste-track file of one case (deterministic in ``seed`` and the ``.bib``)."""
    entries = parse_bib(bib_text)
    by_key = {e.key: e for e in entries}
    memo: dict[tuple[str, bool], list[Rendered]] = {}

    def whole_list(s: StyleSpec, with_doi: bool) -> list[Rendered]:
        if (s.style_id, with_doi) not in memo:
            memo[(s.style_id, with_doi)] = render(s, entries, with_doi=with_doi)
        return memo[(s.style_id, with_doi)]

    out: list[PasteFile] = []
    for track, style_id, noise, layout in items.items:
        spec = STYLE_BY_ID[style_id]
        rng = derive(GENERATOR_ID, seed, case_id, track)
        if layout == "single":
            one = [pick(rng, entries)]
            text, spans, encoding, numbered = _assemble(spec, one, noise, layout, rng)
            data, encoding = _encode(text, encoding)
            name = f"{track}.txt"
        elif track.startswith("docx-"):
            data, text, spans, numbered = _docx_file(spec, entries, whole_list(spec, True))
            name, encoding = f"{track}.docx", "docx"
        else:
            text, spans, encoding, numbered = _assemble(spec, entries, noise, layout, rng, whole_list)
            data, encoding = _encode(text, encoding)
            name = f"{track}.txt"
        gold = GoldPasteDocument(
            document_id=f"{case_id}.{track}",
            case_id=case_id,
            split=split,
            track="docx" if track.startswith("docx-") else "paste",
            style=style_id,
            noise=noise,
            layout=layout,
            file=name,
            sha256=sha256(data),
            encoding=encoding,
            numbered=numbered,
            entries=_gold_entries(text, spans, by_key, noise),
            generator=GENERATOR_ID,
            seed=int.from_bytes(digest(SEED_PREFIX, GENERATOR_ID, seed, case_id, track)[:8], "big"),
        )
        out.append(PasteFile(name, data, gold))
    return out


def reader_text(data: bytes, encoding: str) -> str:
    """The text of a built ``.txt`` file as the reader reads it (BOM removed, LF line ends)."""
    if encoding == "utf-16":
        text = data.decode("utf-16")
    elif encoding == "cp1252":
        text = data.decode("cp1252")
    else:
        text = data.decode("utf-8")
    text = text.removeprefix("\ufeff")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def fold(text: str) -> str:
    """Case-folded alphanumerics without accents (used by tests and the leakage table)."""
    text = unicodedata.normalize("NFKD", text)
    return re.sub(r"[^0-9a-z]+", "", "".join(c for c in text if not unicodedata.combining(c)).casefold())
