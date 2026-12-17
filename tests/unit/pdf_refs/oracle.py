"""Exact ground truth for the PDF fixture corpus, taken from each fixture's own sources.

* Entries: the ``.bbl`` items in order (keys and LaTeX text), and the ``.bib`` record of every
  key (title, first-author family name, year).
* Citations: every active citation command of the fixture's ``.tex`` source (scanned with
  :func:`citeproof.formats.latex.scanner.scan_tex`), one instance per key, mapped to the
  entry position of the key in the ``.bbl``.

Nothing here uses the extractor under test.
"""

from __future__ import annotations

import functools
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass

from pybtex.database import parse_string

from citeproof.adapters.data import read_bytes
from citeproof.core.normalize.latex import LatexProfile, decode_latex
from citeproof.core.normalize.names import parse_name_list
from citeproof.extract.pdf.joiner import DEFAULT_WORDLIST, WordList
from citeproof.extract.pdf.selfcheck import ExtractedEntry, PdfExtraction, extract_pdf
from citeproof.formats.latex.scanner import CiteKind, scan_tex
from tests.integration.pdf_adapters.corpus_support import FIXTURES, meta, read_fixture

SRC = FIXTURES / "src"


@functools.cache
def wordlist() -> WordList:
    return WordList.from_bytes(read_bytes(DEFAULT_WORDLIST), DEFAULT_WORDLIST)


@functools.cache
def extraction(name: str) -> PdfExtraction:
    return extract_pdf(read_fixture(name), wordlist())


def fold(text: str) -> str:
    """Comparison form: NFKC, case-folded, braces dropped, whitespace collapsed, end punctuation off."""
    t = unicodedata.normalize("NFKC", text).replace("{", "").replace("}", "")
    t = re.sub(r"\s+", " ", t).strip().casefold()
    return t.strip(" .,;:")


def alnum(text: str) -> str:
    """Letters and digits only, accents removed, case-folded (boundary comparison)."""
    d = unicodedata.normalize("NFKD", text)
    return "".join(c for c in d if c.isalnum() and not unicodedata.combining(c)).casefold()


# -- .bbl ------------------------------------------------------------------------------------------


def _braced(text: str, i: int) -> tuple[str, int]:
    assert text[i] == "{", text[i : i + 20]
    depth = 0
    for j in range(i, len(text)):
        if text[j] == "{":
            depth += 1
        elif text[j] == "}":
            depth -= 1
            if depth == 0:
                return text[i + 1 : j], j + 1
    raise AssertionError("unbalanced braces")


def _skip(text: str, i: int) -> int:
    while i < len(text) and (text[i].isspace() or text[i] == "%"):
        if text[i] == "%":
            while i < len(text) and text[i] != "\n":
                i += 1
        else:
            i += 1
    return i


def _skip_optional(text: str, i: int) -> int:
    depth_sq = depth_br = 0
    while i < len(text):
        ch = text[i]
        if ch == "{":
            depth_br += 1
        elif ch == "}":
            depth_br -= 1
        elif ch == "[" and depth_br == 0:
            depth_sq += 1
        elif ch == "]" and depth_br == 0:
            depth_sq -= 1
            if depth_sq == 0:
                return i + 1
        i += 1
    raise AssertionError("unbalanced optional argument")


@functools.cache
def bbl_items(name: str) -> tuple[tuple[str, str], ...]:
    """``(key, item LaTeX)`` for every item of ``<name>.bbl``, in order (biblatex: empty text)."""
    text = (FIXTURES / f"{name}.bbl").read_text(encoding="utf-8")
    if "\\entry{" in text:
        return tuple((m.group(1), "") for m in re.finditer(r"\\entry\{([^}]*)\}", text))
    items: list[tuple[str, str]] = []
    stop = re.compile(r"\\(?:bibitem|harvarditem)|\\end\{thebibliography\}")
    for m in re.finditer(r"\\(bibitem|harvarditem)", text):
        i = _skip(text, m.end())
        if i < len(text) and text[i] == "[":
            i = _skip_optional(text, i)
        i = _skip(text, i)
        arg, i = _braced(text, i)
        if m.group(1) == "harvarditem":
            i = _skip(text, i)
            _, i = _braced(text, i)
            i = _skip(text, i)
            arg, i = _braced(text, i)
        nxt = stop.search(text, i)
        items.append((arg, text[i : nxt.start() if nxt else len(text)]))
    return tuple(items)


def bbl_keys(name: str) -> tuple[str, ...]:
    return tuple(k for k, _ in bbl_items(name))


def item_text(latex: str) -> str:
    """The rendered text of a ``.bbl`` item (macros decoded, ``\\newblock`` dropped)."""
    t = re.sub(
        r"\\(?:newblock|bibinfo\{[^}]*\}|bibfield\{[^}]*\}|showarticletitle|showDOI|urlprefix)", " ", latex
    )
    t = re.sub(r"\\(?:url|doi|href)\s*\{([^}]*)\}(?:\{[^}]*\})?", r"\1", t)
    t = re.sub(r"\\(?:path|showISBNx|showISSN)\{([^}]*)\}", r"\1", t)
    return decode_latex(t, profile=LatexProfile.RENDERED).text


# -- .bib ------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Truth:
    key: str
    title: str
    first_family: str
    year: str


@functools.cache
def bib_truth(bib: str) -> dict[str, Truth]:
    db = parse_string((SRC / bib).read_text(encoding="utf-8"), "bibtex")
    out: dict[str, Truth] = {}
    for key, entry in db.entries.items():
        title = decode_latex(entry.fields["title"], profile=LatexProfile.FIELD).text
        raw_author = entry.fields.get("author") or entry.fields.get("editor")
        if raw_author is None:
            # pybtex moves names into persons
            persons = entry.persons.get("author") or entry.persons.get("editor") or []
            first = decode_latex(" ".join(persons[0].last_names), profile=LatexProfile.FIELD).text
        else:
            nl = parse_name_list(raw_author)
            first = nl.persons[0].family or ""
        out[key] = Truth(key, title, first, entry.fields["year"])
    return out


def truth_for(name: str) -> list[Truth]:
    t = bib_truth(meta(name)["bib"])
    return [t[k] for k in bbl_keys(name)]


def extracted_first_family(e: ExtractedEntry) -> str | None:
    value = e.value("author") or e.value("editor")
    if not value:
        return None
    nl = parse_name_list(value)
    if not nl.persons:
        return None
    p = nl.persons[0]
    return p.family or p.literal


# -- citations -------------------------------------------------------------------------------------


HARVARD_MACROS: dict[str, CiteKind] = {"citeasnoun": "std", "possessivecite": "std", "citeaffixed": "std"}


@functools.cache
def tex_citations(name: str) -> tuple[tuple[str, ...], ...]:
    """Key tuples of the active, printed citation commands of ``<name>.tex``, in source order."""
    # harvard.sty commands are not part of the scanner's built-in table
    scan = scan_tex((SRC / f"{name}.tex").read_bytes(), extra_cite_macros=HARVARD_MACROS)
    out: list[tuple[str, ...]] = []
    for c in scan.commands:
        if c.status != "active" or not c.writes_citation or c.name.startswith("nocite"):
            continue
        out.append(c.key_names)
    return tuple(out)


def gold_instances(name: str) -> Counter[int]:
    """Multiset of cited entry positions (1-based, ``.bbl`` order), one per key per command."""
    order = {k: i for i, k in enumerate(bbl_keys(name), 1)}
    c: Counter[int] = Counter()
    for keys in tex_citations(name):
        for k in keys:
            c[order[k]] += 1
    return c


def predicted_instances(x: PdfExtraction, *, text_only: bool = False) -> Counter[int]:
    c: Counter[int] = Counter()
    for cit in x.citations:
        if text_only and cit.kind == "link":
            continue
        for t in cit.targets:
            for e in t.entries:
                c[e] += 1
    return c
