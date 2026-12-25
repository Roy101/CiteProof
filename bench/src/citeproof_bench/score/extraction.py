"""Suite ``E``: PDF extraction gold, isolated ``citeproof extract`` runs and per-stage scores.

EVALUATION.md sections 2.10 and 6.8. Every document of ``bench/data/sources_e.toml`` is run
through ``citeproof extract`` in a fresh process, once per condition:

* ``blind``: ``--set pdf.use_hyperref_anchors=false``. Scored against the hyperref oracle
  (entry starts and in-text citations) and against the source gold.
* ``assisted``: the default configuration. The anchors are a runtime signal in this
  condition, so it is scored against the source gold only, never against the anchors.

Gold is derived mechanically, never typed by hand:

* **Hyperref oracle**. Every ``cite.<key>`` named destination
  marks the start of one reference entry; every link annotation to such a destination is one
  printed citation, after merging the pieces of one citation (natbib ``\\citet`` name and
  year, a link broken across lines). Read with PDFium (destinations) and pdfplumber
  (annotations), independently of CiteProof's extraction code.
* **arXiv e-print**: the ``\\bibitem`` items of the source ``.bbl`` (or of an inline
  ``thebibliography``) give the entry order, keys and text. Fields come from ``\\bibinfo``
  markup where the style writes it, else from the ``\\newblock`` structure (block 1 authors,
  block 2 title), the natbib label year, and DOI and arXiv patterns. Fields that cannot be
  read unambiguously stay unknown and are excluded (``gold_provenance`` records the method).
* **JATS** (publisher and humanities PDFs): the ``ref-list`` gives the entries and their
  structured fields; ``xref ref-type="bibr"`` elements give the in-text citations, without
  page numbers (scored per document).
* **Fixtures** (the repository's synthetic PDF corpus): the ``.bbl`` items, the ``.bib``
  records and the ``\\citation`` lines of the ``.aux`` (exact).

Measured per document and condition (all counts are exact integers):

* ``E1`` reference counts: predicted and gold entry counts; the document is count-exact when
  they are equal.
* ``E2`` entry boundaries. *Strict* (hyperref oracle only): a predicted entry whose start is
  placed at gold entry ``j``'s anchor and whose successor starts at entry ``j+1``'s anchor (or
  both are last). *Lenient*: the predicted entry text (label removed) equals a gold entry's
  text after alphanumeric case-folding, or their token Jaccard similarity is at least 0.9;
  one-to-one, greedy by similarity.
* ``E4`` fields (title, authors as the family-name sequence, year, container, volume,
  issue, pages, doi, arxiv): P = correct / predicted non-null and R = correct / gold
  non-null, *conditional* over matched entries and *end-to-end* over all entries.
* ``E5`` in-text citations: multiset intersection of (page, gold entry) instances (or of gold
  entries alone where the gold has no pages); P, R. A citation that CiteProof reports without a
  target (``citation_target_unresolved``) names no entry: it is an abstention, never a false
  link, so it is not a predicted instance (the gold citation it stands for stays a miss) and is
  counted separately (``E5.<source>.unresolved``). A predicted entry that the strict alignment
  leaves unmapped is mapped for E5 by the lenient alignment when its gold entry is free
  (``e5-lenient-fallback@1``).
* ``E7`` silent error rate: wrong fields reported at ``exact``/``high`` confidence divided by
  all fields reported at ``exact``/``high`` (fields with a gold value), plus the accuracy per
  confidence level.
* paste track (EVALUATION.md section 2.17, :func:`paste_document_scores`): E1, E2 strict and
  lenient over the generator's line spans, E4 and E7 against the *printed* fields of every
  pasted entry, silent DOI errors, merged entries read as ``readable``.
* run time: wall-clock and child CPU time of the ``citeproof`` process (volatile).

Run as ``python -m citeproof_bench.score.extraction`` (``gold``, ``run``, ``score`` or
``all``).
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import ctypes
import gzip
import hashlib
import io
import json
import os
import re
import resource
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_EVEN, Decimal
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Literal

from citeproof_bench.pdf_fetch import DEFAULT_SOURCES, DocumentSource, load_sources
from citeproof_bench.splits import split_for

if TYPE_CHECKING:
    from citeproof_bench.gold import GoldExtraction
from lxml import etree
from pydantic import BaseModel, ConfigDict

__all__ = [
    "CONDITIONS",
    "FIELDS",
    "PRINTED_DOI_RULE",
    "Condition",
    "DocGold",
    "DocScore",
    "GoldAnchor",
    "GoldCitation",
    "GoldEntry",
    "GoldFields",
    "LinkCitation",
    "PredEntry",
    "Prediction",
    "aggregate",
    "alnum_fold",
    "bbl_items",
    "collapse_links",
    "derive_gold",
    "fields_equal",
    "gold_from_bbl",
    "gold_from_generator",
    "gold_from_jats",
    "hyperref_oracle",
    "item_fields",
    "jaccard",
    "main",
    "parse_prediction",
    "paste_document_scores",
    "paste_reading",
    "printed_doi_gold",
    "run_extract",
    "score_document",
    "summary_markdown",
]

Condition = Literal["blind", "assisted"]
CONDITIONS: Final[tuple[Condition, ...]] = ("blind", "assisted")

#: Fields scored in E4, in report order.
FIELDS: Final[tuple[str, ...]] = (
    "title",
    "authors",
    "year",
    "container",
    "volume",
    "issue",
    "pages",
    "doi",
    "arxiv",
)

#: Confidence levels counted as asserted (the silent-error denominator).
ASSERTED: Final[frozenset[str]] = frozenset({"exact", "high"})
LEVELS: Final[tuple[str, ...]] = ("exact", "high", "medium", "low", "unknown")

#: Lenient boundary threshold (EVALUATION.md section 6.8).
LENIENT_JACCARD: Final = Fraction(9, 10)

#: Anchor geometry: hyperref raises the anchor above the item's first line. A predicted entry
#: starts at an anchor when its top lies between 1 pt above and 16 pt below the anchor on the
#: same page, and its left edge is within 45 pt of the anchor's x position.
ANCHOR_ABOVE: Final = 1.0
ANCHOR_BELOW: Final = 16.0
ANCHOR_REACH: Final = 45.0

#: Link merge geometry (see :func:`collapse_links`), in points.
MERGE_SAME_LINE: Final = 3.0
MERGE_GAP: Final = 40.0
MERGE_NEXT_LINE: Final = 16.0
MERGE_EDGE: Final = 12.0

#: Reasons that only say how an entry was found; they do not flag a value as doubtful.
INFORMATIONAL_REASONS: Final[frozenset[str]] = frozenset(
    {
        "author_list_truncated",
        "entry_split_by_indent",
        "entry_split_by_spacing",
        "split_by_hyperref_anchor",
        "page_label_unavailable",
    }
)


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# -- text helpers ---------------------------------------------------------------------------------


def _strip_accents(text: str) -> str:
    d = unicodedata.normalize("NFKD", text)
    return "".join(c for c in d if not unicodedata.combining(c))


def alnum_fold(text: str) -> str:
    """Letters and digits only, accents removed, case-folded."""
    return "".join(c for c in _strip_accents(text) if c.isalnum()).casefold()


#: Link scaffolding that styles print around DOIs and URLs through macros a ``.bbl`` does not
#: expand (``\\doi{...}`` may print as ``https://doi.org/...``), and identifier labels that
#: JATS-based layouts print but the XML keeps as attributes (``PMID:``); ignored on both sides.
_SCAFFOLD: Final[frozenset[str]] = frozenset(
    {"https", "http", "doi", "org", "dx", "www", "url", "urlhttps", "pmid", "pmcid"}
)


def _tokens(text: str) -> frozenset[str]:
    words = re.findall(r"\w+", _strip_accents(text).casefold())
    return frozenset(w for w in words if w and w not in _SCAFFOLD)


def jaccard(a: str, b: str) -> Fraction:
    """Token Jaccard similarity of two texts (0 when both are empty)."""
    ta, tb = _tokens(a), _tokens(b)
    union = ta | tb
    if not union:
        return Fraction(0)
    return Fraction(len(ta & tb), len(union))


_LABEL_RE: Final = re.compile(r"^\s*(?:\[[^\]]{1,24}\]|\(\d{1,4}\)|\d{1,4}\.(?!\d)|\d{1,4}\s)\s*")


def strip_label(text: str) -> str:
    """The entry text without a leading printed label (``[12]``, ``12.``, ``[Abc12]``)."""
    return _LABEL_RE.sub("", text, count=1)


#: Generational suffixes that follow a family name (``de Alecrim Jr.``); never the family name.
NAME_SUFFIXES: Final = frozenset({"jr", "sr", "ii", "iii", "iv"})


def fold_family(name: str) -> str:
    """Comparison form of a family name: its last word, ASCII-folded, letters only.

    A name written ``Family, Given`` (one literal name in the source) is compared on the part
    before the comma, and a trailing generational suffix (``Jr.``, ``III``) is skipped.
    """
    text = name.strip()
    if "," in text:
        text = text.split(",", 1)[0]
    words = [w for w in re.split(r"[\s~]+", text.strip()) if w]
    folded = ["".join(c for c in _strip_accents(w) if c.isalpha()).casefold() for w in words]
    while len(folded) > 1 and folded[-1] in NAME_SUFFIXES:
        folded.pop()
    return folded[-1] if folded else ""


def _norm(text: str) -> str:
    return " ".join(re.findall(r"\w+", _strip_accents(text).casefold()))


def _pages_key(text: str) -> tuple[str, str]:
    """First and last page after dash normalisation."""
    parts = [
        p for p in re.split(r"\s*(?:-+|\u2010|\u2011|\u2012|\u2013|\u2014|\u2212)\s*", text.strip()) if p
    ]
    first = re.sub(r"\W", "", parts[0]).casefold() if parts else ""
    last = re.sub(r"\W", "", parts[-1]).casefold() if len(parts) > 1 else first
    head = re.fullmatch(r"([a-z]*)(\d+)", first)
    if head is not None and last.isdigit() and len(last) < len(head.group(2)):
        # an abbreviated range: 583-9 is 583-589, D712-22 is D712-D722
        digits = head.group(2)
        last = head.group(1) + digits[: len(digits) - len(last)] + last
    elif head is not None and head.group(1) and last.isdigit() and len(last) == len(head.group(2)):
        last = head.group(1) + last  # D712-722 is D712-D722
    return first, last


def _title_norm(text: str) -> str:
    """``textnorm.strict``, case-folded, without the separator after the title.

    Bibliography styles change the title case and end the title with a separator when
    printing, so neither is evidence of a wrong extraction.
    """
    from citeproof.core.compare import textnorm

    t = text.strip().rstrip(".,;:").strip()
    for a, b in _ENCLOSING_QUOTES:
        if len(t) > 2 and t.startswith(a) and t.endswith(b) and a not in t[1:-1]:
            # a title printed inside its own quotation marks (a single or double pair): the marks are
            # the style's, not the title's (scoring rule ``title-quotes@1``)
            t = t[1:-1].strip().rstrip(".,;:").strip()
            break
    return textnorm.strict(t).casefold()


#: Quotation mark pairs a style may print around a whole title.
_ENCLOSING_QUOTES: Final = (
    ("\u201c", "\u201d"),
    ('"', '"'),
    ("\u00ab", "\u00bb"),
    ("\u2018", "\u2019"),
    ("'", "'"),
)


def fields_equal(name: str, predicted: Any, gold: Any) -> bool:
    """Gold equality of EVALUATION.md section 6.6 for one E4 field."""
    if predicted is None or gold is None:
        return False
    if name == "title":
        return _title_norm(str(predicted)) == _title_norm(str(gold))
    if name == "authors":
        p = tuple(fold_family(x) for x in predicted)
        g = tuple(fold_family(x) for x in gold)
        return p == g and bool(g)
    if name == "year":
        return int(predicted) == int(gold)
    if name == "pages":
        return _pages_key(str(predicted)) == _pages_key(str(gold))
    if name == "doi":
        return str(predicted).strip().casefold() == str(gold).strip().casefold()
    if name == "arxiv":
        return re.sub(r"v\d+$", "", str(predicted).strip().casefold()) == re.sub(
            r"v\d+$", "", str(gold).strip().casefold()
        )
    return _norm(str(predicted)) == _norm(str(gold))


# -- paste track (EVALUATION.md section 2.17) -----------------------------------------------------

#: Plain-text record field -> E4 field.
PASTE_FIELDS: Final[dict[str, str]] = {
    "title": "title",
    "author": "authors",
    "year": "year",
    "journal": "container",
    "booktitle": "container",
    "volume": "volume",
    "number": "issue",
    "pages": "pages",
    "doi": "doi",
}
#: E4 fields of the paste track (a pasted list prints no arXiv identifier field of its own).
PASTE_E4: Final[tuple[str, ...]] = (
    "title",
    "authors",
    "year",
    "container",
    "volume",
    "issue",
    "pages",
    "doi",
)
#: The fields whose silent error can change a verdict (T-P4: HIGH but core wrong).
PASTE_CORE: Final[tuple[str, ...]] = ("title", "authors", "year", "doi")
#: The venue and locator fields an accusing verdict, ``METADATA_MISMATCH`` or a corrected-list
#: change may also rest on (the text-basis fields beyond :data:`PASTE_CORE`): a second count,
#: "readable with a text-basis field wrong" (development measurements, ``basis_wrong``).
PASTE_BASIS: Final[tuple[str, ...]] = ("container", "volume", "issue", "pages")


def fold_family_full(name: str) -> str:
    """Strict comparison form of a family name: every word kept (particles included:
    ``Van Damme`` is ``vandamme``, not ``damme``), ASCII-folded, letters only; the part before a
    comma, a trailing generational suffix skipped. The secondary strict author metric."""
    text = name.strip()
    if "," in text:
        text = text.split(",", 1)[0]
    words = [w for w in re.split(r"[\s~]+", text.strip()) if w]
    folded = ["".join(c for c in _strip_accents(w) if c.isalpha()).casefold() for w in words]
    while len(folded) > 1 and folded[-1] in NAME_SUFFIXES:
        folded.pop()
    return "".join(folded)


def _name_words(text: str) -> list[str]:
    parts = re.split(r"[\s~,.\-]+", text)
    words = ("".join(c for c in _strip_accents(x) if c.isalpha()).casefold() for x in parts)
    return [w for w in words if w]


def _strict_name_ok(read: str, gold: Mapping[str, Any]) -> bool:
    """One family name read against one gold author under rule ``strict-authors@2``.

    The strict family comparison (:func:`fold_family_full`) is the default. Two gold forms
    cannot be compared that way, because the gold itself does not keep the boundary the printed
    text shows: a literal one-part gold name (``{Kayne Richard}``) printed in direct order is
    compared as the set of its words (the reading ``Richard, Kayne`` holds the same words); and
    a gold name whose particle or first family word was stored among the initials (``Silva``
    with initials ``M. C. d.`` for a printed ``da Silva``) accepts a read family that adds
    words before the gold family whose first letters are the last gold initials. Rule
    ``strict-authors@2`` adds the reverse case: a gold family that opens with initials (``L.
    Lundstrom``, a registry's middle initial stored in the family slot) accepts the read family
    without them when the read given names end with those initials (``Lundstrom, S. L.``)."""
    family = fold_family_full(read)
    want = fold_family_full(str(gold.get("family") or ""))
    if family == want:
        return True
    lead: list[str] = []
    gold_family_words = str(gold.get("family") or "").split()
    while len(gold_family_words) > 1 and re.fullmatch(r"[^\W\d_]\.", gold_family_words[0]):
        lead.append(gold_family_words.pop(0)[0].casefold())
    if lead and family == fold_family_full(" ".join(gold_family_words)) and "," in read:
        given = [w[0] for w in _name_words(read.split(",", 1)[1])]
        if given[len(given) - len(lead) :] == lead:
            return True
    if gold.get("literal"):
        return sorted(_name_words(read)) == sorted(_name_words(str(gold.get("family") or "")))
    words = _name_words(read.split(",", 1)[0])
    gold_words = _name_words(str(gold.get("family") or ""))
    extra = len(words) - len(gold_words)
    if extra < 1 or words[extra:] != gold_words:
        return False
    initials = [w[0] for w in _name_words(str(gold.get("initials") or ""))]
    return [w[0] for w in words[:extra]] == initials[len(initials) - extra :]


def _strict_authors_wrong(predicted: Any, gold: Any) -> bool:
    """The family names read (the first ``len(read)`` of them, as :func:`paste_field_equal`
    allows) differ from the printed ones under :func:`_strict_name_ok` (``gold`` is the gold
    author list: ``family``, ``initials``, ``literal``)."""
    if predicted is None or not gold:
        return False
    names = [str(x) for x in predicted]
    if names and names[-1].strip().casefold() in ("others", "et al.", "et al"):
        names = names[:-1]
    if not names or len(names) > len(gold):
        return bool(names)
    return not all(_strict_name_ok(n, g) for n, g in zip(names, gold, strict=False))


def paste_reading(fields: Mapping[str, Sequence[Any]]) -> dict[str, tuple[Any, str | None]]:
    """E4 field -> (value, confidence) of one plain-text record (projection ``text.fields``).
    Authors become the sequence of names (BibTeX ``and`` separated), the year an integer."""
    out: dict[str, tuple[Any, str | None]] = {}
    for name, pair in sorted(fields.items()):
        target = PASTE_FIELDS.get(name)
        if target is None or target in out or not pair or pair[0] is None:
            continue
        value: Any = str(pair[0])
        conf = None if len(pair) < 2 or pair[1] is None else str(pair[1])
        if target == "authors":
            value = tuple(x.strip() for x in re.split(r"\s+and\s+", value) if x.strip())
        elif target == "year":
            m = re.search(r"\d{4}", value)
            if m is None:
                continue
            value = int(m.group(0))
        out[target] = (value, conf)
    return out


#: Gold rule of the printed DOI the scorer applies (EVALUATION.md section 2.17).
PRINTED_DOI_RULE: Final = "printed-doi@4"
_GOLD_RESOLVER: Final = re.compile(
    r"^(?:(?:https?://)?(?:www\.|dx\.)?doi\.org/|doi:\s*)(?=10\.)", re.IGNORECASE
)
_GOLD_PCT_SLASH: Final = re.compile(r"%2f", re.IGNORECASE)


def printed_doi_gold(value: Any) -> str | None:
    """The gold DOI of a pasted entry under :data:`PRINTED_DOI_RULE`: a resolver prefix
    (``https://doi.org/``, ``http://dx.doi.org/``, ``doi:``) in front of the DOI is not part of
    it. Builds written under ``printed-doi@2`` kept the prefix when the ``.bib`` ``doi`` field
    held a resolver URL; applied here, they are scored as a build written under rule 3 (whose
    gold has no prefix, so the function changes nothing there). ``printed-doi@4``
    (pre-registered before any corpus-v3 scoring) also removes ``https://www.doi.org/`` and a
    scheme-less ``doi.org/`` and decodes a percent-encoded slash (``10.1234%2Fabc``), as the
    reader does; no corpus-v1 or corpus-v2 gold entry has such a form."""
    if value in (None, ""):
        return None
    v = _GOLD_RESOLVER.sub("", str(value).strip(), count=1)
    return _GOLD_PCT_SLASH.sub("/", v) if v.startswith("10.") else v


def _paste_gold_value(fields: Mapping[str, Any], name: str) -> Any:
    if name == "authors":
        names = tuple(str(a.get("family") or "") for a in fields.get("authors") or ())
        return names or None
    value = fields.get(name)
    if name == "doi":
        return printed_doi_gold(value)
    return None if value in (None, "") else value


def paste_field_equal(name: str, predicted: Any, gold: Any) -> bool:
    """:func:`fields_equal` for a pasted entry. Authors: the predicted family-name sequence
    is a non-empty prefix of the printed one; it must be complete unless the reading ends with
    "et al." (``others``) or has at least three names (styles print the first names of a long
    list and "et al.")."""
    if name == "authors":
        if predicted is None or gold is None:
            return False
        names = [str(x) for x in predicted]
        etal = bool(names) and names[-1].strip().casefold() in ("others", "et al.", "et al")
        if etal:
            names = names[:-1]
        p = tuple(fold_family(x) for x in names)
        g = tuple(fold_family(x) for x in gold)
        if not p or p != g[: len(p)]:
            return False
        return len(p) == len(g) or etal or len(p) >= 3
    if name in ("volume", "issue") and predicted is not None and gold is not None:
        return _locator_key(str(predicted)) == _locator_key(str(gold))
    if name == "pages" and gold is not None:
        gold = _PAGES_VOLUME_TAIL_RE.sub("", str(gold))
    return fields_equal(name, predicted, gold)


#: A volume label after the pages in a registry value: ``823-832 Vol. 2``.
_PAGES_VOLUME_TAIL_RE: Final = re.compile(r"\s+Vol(?:ume)?\.?\s*\w+\s*$", re.IGNORECASE)


def _locator_key(text: str) -> str:
    """A volume or an issue without its label and leading zeros (scoring rule ``locator-form@1``):
    ``Volume 13`` is ``13`` and ``08`` is ``8``; a list prints the number in its own form."""
    t = re.sub(r"^(?:vol(?:ume)?|no|num(?:ber)?|issue)\.?\s*", "", text.strip(), flags=re.IGNORECASE)
    t = re.sub(r"(?<!\d)0+(?=\d)", "", t)
    return _norm(t)


def _span(record: Mapping[str, Any]) -> tuple[int, int] | None:
    t = record.get("text") or {}
    if t.get("line") is None:
        return None
    return int(t["line"]), int(t.get("end_line") or t["line"])


def paste_document_scores(
    document: Mapping[str, Any], records: Sequence[Mapping[str, Any]], keymap: Mapping[str, str]
) -> dict[str, Any]:
    """E1, E2, E4 and E7 counts of one pasted document (EVALUATION.md section 2.17).

    ``records`` are the projection's records, ``keymap`` the alignment ``record_id -> key``
    (:func:`citeproof_bench.score.common.align_paste_records`). Gold values are the fields the
    entry *prints* (a DOI only when the rendering carries it); entries the ``damaged`` profile
    broke are left out of E4/E7. Returned keys:

    * ``entries``, ``records``, ``count_exact`` (E1);
    * ``strict`` (aligned records whose line span equals the entry's), ``lenient`` (aligned
      records), ``merged`` (records whose span overlaps two or more entries; ``merged_readable``
      those read as ``readable``), ``fragments`` (unaligned records inside one entry) (E2);
    * ``fields``: E4 field -> ``[correct, predicted, gold]`` over aligned entries;
    * ``asserted``: E4 field -> ``[wrong, asserted]`` at ``exact``/``high`` (E7);
    * ``silent_doi``: keys whose DOI was read at ``exact``/``high`` and differs from the
      printed DOI (or no DOI is printed);
    * ``core_wrong``: keys read ``readable`` with a core field (title, authors, year, DOI)
      asserted and wrong; ``readable``: keys read ``readable``."""
    entries = sorted(document["entries"], key=lambda e: int(e["order"]))
    by_key = {str(e["key"]): e for e in entries}
    out: dict[str, Any] = {
        "entries": len(entries),
        "records": len(records),
        "strict": 0,
        "lenient": 0,
        "merged": 0,
        "merged_readable": 0,
        "fragments": 0,
        "fields": {f: [0, 0, 0] for f in PASTE_E4},
        "asserted": {f: [0, 0] for f in PASTE_E4},
        "silent_doi": [],
        "core_wrong": [],
        "basis_wrong": [],
        "authors_strict_wrong": [],
        "readable": [],
        "damaged_readable": [],
        "merged_keys": {},
    }
    out["count_exact"] = out["entries"] == out["records"]
    for rec in records:
        span = _span(rec)
        tier = (rec.get("text") or {}).get("read_tier")
        if span is None:
            continue
        hit = [e for e in entries if not (span[1] < int(e["line"]) or int(e["end_line"]) < span[0])]
        rid = str(rec["record_id"])
        if len(hit) >= 2:
            # two entries under one record: a merge (the damaged profile prints two on one line)
            out["merged"] += 1
            out["merged_readable"] += int(tier == "readable")
            out["merged_keys"][rid] = sorted(str(e["key"]) for e in hit)
        if rid not in keymap:
            if len(hit) == 1:
                out["fragments"] += 1
            continue
        matched = by_key.get(keymap[rid])
        if matched is None:
            continue
        out["lenient"] += 1
        out["strict"] += int(span == (int(matched["line"]), int(matched["end_line"])))
    recs = {str(r["record_id"]): r for r in records}
    for rid, key in sorted(keymap.items()):
        e = by_key.get(key)
        aligned = recs.get(rid)
        if e is None or aligned is None:
            continue
        rec = aligned
        reading = paste_reading((rec.get("text") or {}).get("fields") or {})
        gold = e.get("fields") or {}
        readable = (rec.get("text") or {}).get("read_tier") == "readable"
        doi = reading.get("doi")
        printed_doi = printed_doi_gold(gold.get("doi")) if e.get("doi_input") else None
        if doi is not None and doi[1] in ASSERTED and not fields_equal("doi", doi[0], printed_doi):
            out["silent_doi"].append(key)
        if e.get("damaged"):
            # the damaged profile broke the printed text, so its fields are not checked: such an
            # entry is not in the T-P4 denominator, and one read ``readable`` is counted apart
            if readable:
                out["damaged_readable"].append(key)
            continue
        if readable:
            out["readable"].append(key)
        core_bad = False
        basis_bad = False
        for name in PASTE_E4:
            want = _paste_gold_value(gold, name)
            got = reading.get(name)
            ok = got is not None and want is not None and paste_field_equal(name, got[0], want)
            cell = out["fields"][name]
            cell[0] += int(ok)
            cell[1] += int(got is not None)
            cell[2] += int(want is not None)
            if got is not None and got[1] in ASSERTED and (want is not None or name == "doi"):
                out["asserted"][name][1] += 1
                if not ok:
                    out["asserted"][name][0] += 1
                    core_bad = core_bad or name in PASTE_CORE
                    basis_bad = basis_bad or (name in PASTE_BASIS and want is not None)
        if readable and core_bad:
            out["core_wrong"].append(key)
        if readable and basis_bad:
            out["basis_wrong"].append(key)
        authors = reading.get("authors")
        if (
            readable
            and authors is not None
            and authors[1] in ASSERTED
            and _strict_authors_wrong(authors[0], gold.get("authors"))
        ):
            out["authors_strict_wrong"].append(key)
    for name in PASTE_E4:
        # entries no record aligned with still count in the end-to-end denominator
        missing = [e for e in entries if not e.get("damaged") and str(e["key"]) not in set(keymap.values())]
        out["fields"][name][2] += sum(
            1 for e in missing if _paste_gold_value(e.get("fields") or {}, name) is not None
        )
    return out


# -- gold model -----------------------------------------------------------------------------------


class GoldFields(_Frozen):
    title: str | None = None
    authors: tuple[str, ...] | None = None
    year: int | None = None
    container: str | None = None
    volume: str | None = None
    issue: str | None = None
    pages: str | None = None
    doi: str | None = None
    arxiv: str | None = None


class PageFrame(_Frozen):
    """Page geometry: ``/Rotate`` and the MediaBox and CropBox in PDF user space."""

    page: int
    rotation: int
    mediabox: tuple[float, float, float, float]
    cropbox: tuple[float, float, float, float]

    def _forward(self, x: float, y: float) -> tuple[float, float]:
        """User space -> pdfminer device space with a top-left origin (before the crop offset)."""
        x0, y0, x1, y1 = self.mediabox
        if self.rotation == 90:
            xd, yd, height = y - y0, x1 - x, x1 - x0
        elif self.rotation == 180:
            xd, yd, height = x1 - x, y1 - y, y1 - y0
        elif self.rotation == 270:
            xd, yd, height = y1 - y, x - x0, x1 - x0
        else:
            xd, yd, height = x - x0, y - y0, y1 - y0
        return xd, height - yd

    def _offset(self) -> tuple[float, float]:
        cx0, cy0, cx1, cy1 = self.cropbox
        corners = [self._forward(cx, cy) for cx, cy in ((cx0, cy0), (cx0, cy1), (cx1, cy0), (cx1, cy1))]
        return min(c[0] for c in corners), min(c[1] for c in corners)

    def visible_to_text(self, x0: float, top: float, x1: float, bottom: float) -> tuple[float, float]:
        """Top-left corner, in the unrotated text frame, of a rectangle given in the visible frame.

        The visible frame is the rotated page with its origin at the top-left corner of the
        CropBox (where ``citeproof`` reports regions); the text frame is unrotated user space
        with a top-left origin at the CropBox corner (where the anchors are).
        """
        ox, ot = self._offset()
        mx0, my0, mx1, my1 = self.mediabox
        cx0, _cy0, _cx1, cy1 = self.cropbox
        xs: list[float] = []
        tops: list[float] = []
        for vx, vt in ((x0, top), (x1, top), (x0, bottom), (x1, bottom)):
            px, ptop = vx + ox, vt + ot
            height = (mx1 - mx0) if self.rotation in (90, 270) else (my1 - my0)
            xd, yd = px, height - ptop
            if self.rotation == 90:
                ux, uy = mx1 - yd, xd + my0
            elif self.rotation == 180:
                ux, uy = mx1 - xd, my1 - yd
            elif self.rotation == 270:
                ux, uy = yd + mx0, my1 - xd
            else:
                ux, uy = xd + mx0, yd + my0
            xs.append(ux - cx0)
            tops.append(cy1 - uy)
        return round(min(xs), 2), round(min(tops), 2)


class GoldAnchor(_Frozen):
    """A ``cite.*`` destination in the unrotated text frame (points, top-left CropBox origin)."""

    name: str
    key: str
    page: int
    x: float
    top: float


class GoldEntry(_Frozen):
    index: int
    key: str | None
    text: str | None
    fields: GoldFields
    field_method: str
    anchor: GoldAnchor | None = None


class GoldCitation(_Frozen):
    page: int | None
    index: int


class DocGold(_Frozen):
    """The gold of one document (``entries`` in gold order, 1-based ``index``)."""

    doc_id: str
    group: str
    split: str
    entries_source: str
    entries: tuple[GoldEntry, ...]
    anchors_valid: bool
    anchor_problems: tuple[str, ...] = ()
    link_citations: tuple[GoldCitation, ...] = ()
    source_citations: tuple[GoldCitation, ...] = ()
    source_citation_kind: str | None = None
    expect_no_references: bool = False
    notes: tuple[str, ...] = ()
    pages: tuple[PageFrame, ...] = ()

    @property
    def has_entries(self) -> bool:
        return self.entries_source not in ("none", "none-expected")

    def frame(self, page: int) -> PageFrame | None:
        return next((f for f in self.pages if f.page == page), None)


def page_frames(pdf: bytes) -> tuple[PageFrame, ...]:
    """The rotation, MediaBox and CropBox of every page."""
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(pdf)
    out: list[PageFrame] = []
    try:
        for i in range(len(doc)):
            page = doc[i]
            out.append(
                PageFrame(
                    page=i + 1,
                    rotation=int(page.get_rotation()) % 360,
                    mediabox=tuple(round(float(v), 2) for v in page.get_mediabox()),
                    cropbox=tuple(round(float(v), 2) for v in page.get_cropbox()),
                )
            )
            page.close()
    finally:
        doc.close()
    return tuple(out)


# -- hyperref oracle ------------------------------------------------------------------------------


def _anchor_key(name: str) -> str:
    rest = name[5:] if name.startswith("cite.") else name
    return re.sub(r"^[0-9]+@", "", rest, count=1)


def cite_destinations(pdf: bytes) -> tuple[GoldAnchor, ...]:
    """Every ``cite.*`` named destination, sorted by (page, column, top, name)."""
    import pypdfium2 as pdfium
    import pypdfium2.raw as pr

    doc = pdfium.PdfDocument(pdf)
    out: list[GoldAnchor] = []
    try:
        count = pr.FPDF_CountNamedDests(doc.raw)
        for i in range(count):
            size = ctypes.c_long(0)
            pr.FPDF_GetNamedDest(doc.raw, i, None, ctypes.byref(size))
            if size.value <= 0:
                continue
            buf = ctypes.create_string_buffer(size.value)
            dest = pr.FPDF_GetNamedDest(doc.raw, i, buf, ctypes.byref(size))
            name = buf.raw[: size.value].decode("utf-16-le", "replace").rstrip("\x00")
            if not name.startswith("cite.") or not dest:
                continue
            has_x, has_y, has_z = ctypes.c_int(), ctypes.c_int(), ctypes.c_int()
            x, y, z = ctypes.c_float(), ctypes.c_float(), ctypes.c_float()
            pr.FPDFDest_GetLocationInPage(
                dest,
                ctypes.byref(has_x),
                ctypes.byref(has_y),
                ctypes.byref(has_z),
                ctypes.byref(x),
                ctypes.byref(y),
                ctypes.byref(z),
            )
            page_index = pr.FPDFDest_GetDestPageIndex(doc.raw, dest)
            if page_index < 0 or not has_y.value:
                continue
            page = doc[page_index]
            left, _bottom, _right, top = page.get_cropbox()
            page.close()
            out.append(
                GoldAnchor(
                    name=name,
                    key=_anchor_key(name),
                    page=page_index + 1,
                    x=round(float(x.value) - left, 2) if has_x.value else 0.0,
                    top=round(top - float(y.value), 2),
                )
            )
    finally:
        doc.close()
    return tuple(sorted(out, key=lambda a: (a.page, a.top, a.x, a.name)))


@dataclass(frozen=True)
class LinkCitation:
    """One link annotation to a ``cite.*`` destination (points, top-down)."""

    page: int
    dest: str
    x0: float
    x1: float
    top: float
    right_edge: float
    gap_text: str = ""


_DASHES: Final[frozenset[str]] = frozenset({"-", "\u2010", "\u2011", "\u2012", "\u2013", "\u2014", "\u2212"})


def link_annotations(pdf_path: Path) -> tuple[LinkCitation, ...]:
    """The ``cite.*`` link annotations of every page, in the page's annotation order."""
    import pdfplumber

    out: list[LinkCitation] = []
    with pdfplumber.open(str(pdf_path)) as pdf:
        for page in pdf.pages:
            width = float(page.width)
            chars = page.chars
            right_left = max((float(c["x1"]) for c in chars if float(c["x1"]) < width / 2), default=width)
            right_all = max((float(c["x1"]) for c in chars), default=width)
            for annot in page.annots:
                data = annot.get("data") or {}
                dest: Any = data.get("Dest")
                if dest is None:
                    action = data.get("A") or {}
                    dest = action.get("D") if isinstance(action, Mapping) else None
                if isinstance(dest, bytes):
                    dest = dest.decode("latin-1")
                if not isinstance(dest, str):
                    dest = getattr(dest, "name", None)
                if isinstance(dest, str):
                    # some producers end the destination string with a NUL byte; the named
                    # destinations are read without it (see ``cite_destinations``)
                    dest = dest.rstrip("\x00")
                if not isinstance(dest, str) or not dest.startswith("cite."):
                    continue
                x0, x1, top = float(annot["x0"]), float(annot["x1"]), float(annot["top"])
                gap = ""
                prev = out[-1] if out and out[-1].page == int(page.page_number) else None
                if prev is not None and abs(prev.top - top) < MERGE_SAME_LINE and prev.x1 <= x0:
                    bottom = float(annot["bottom"])
                    gap = "".join(
                        str(c["text"])
                        for c in sorted(chars, key=lambda c: float(c["x0"]))
                        if prev.x1 - 1.0 <= (float(c["x0"]) + float(c["x1"])) / 2 <= x0 + 1.0
                        and float(c["top"]) < bottom
                        and float(c["bottom"]) > top
                    )
                out.append(
                    LinkCitation(
                        page=int(page.page_number),
                        dest=dest,
                        x0=x0,
                        x1=x1,
                        top=top,
                        right_edge=right_left if x1 < width / 2 else right_all,
                        gap_text=gap,
                    )
                )
    return tuple(out)


def collapse_links(links: Sequence[LinkCitation]) -> tuple[LinkCitation, ...]:
    """Merge consecutive annotations of one printed citation.

    Two consecutive annotations to the same destination are one citation when they sit on
    the same line within 40 pt, or when the first ends at the right edge of its column and
    the next starts on the following line. Other repeats stay separate citations.
    """
    out: list[LinkCitation] = []
    prev: LinkCitation | None = None
    for a in links:
        if prev is not None and prev.page == a.page and prev.dest == a.dest:
            same_line = abs(prev.top - a.top) < MERGE_SAME_LINE and a.x0 - prev.x1 < MERGE_GAP
            wrapped = 0 < a.top - prev.top < MERGE_NEXT_LINE and prev.x1 > prev.right_edge - MERGE_EDGE
            if same_line or wrapped:
                prev = a
                continue
        prev = a
        out.append(a)
    return tuple(out)


def hyperref_oracle(pdf_path: Path) -> tuple[tuple[GoldAnchor, ...], tuple[LinkCitation, ...]]:
    """The ``cite.*`` destinations and the collapsed citation links of a PDF."""
    anchors = cite_destinations(pdf_path.read_bytes())
    links = collapse_links(link_annotations(pdf_path)) if anchors else ()
    return anchors, links


# -- LaTeX sources --------------------------------------------------------------------------------


def _strip_comments(tex: str) -> str:
    return re.sub(r"(?<!\\)%[^\n]*", "", tex)


def _braced(text: str, i: int) -> tuple[str, int] | None:
    if i >= len(text) or text[i] != "{":
        return None
    depth = 0
    for j in range(i, len(text)):
        ch = text[j]
        if ch == "\\":
            continue
        if ch == "{" and (j == 0 or text[j - 1] != "\\"):
            depth += 1
        elif ch == "}" and (j == 0 or text[j - 1] != "\\"):
            depth -= 1
            if depth == 0:
                return text[i + 1 : j], j + 1
    return None


def _skip_ws(text: str, i: int) -> int:
    while i < len(text) and text[i].isspace():
        i += 1
    return i


def _bracketed(text: str, i: int) -> tuple[str, int] | None:
    if i >= len(text) or text[i] != "[":
        return None
    depth_sq = depth_br = 0
    for j in range(i, len(text)):
        ch = text[j]
        if ch == "{":
            depth_br += 1
        elif ch == "}":
            depth_br -= 1
        elif ch == "[" and depth_br == 0:
            depth_sq += 1
        elif ch == "]" and depth_br == 0:
            depth_sq -= 1
            if depth_sq == 0:
                return text[i + 1 : j], j + 1
    return None


@dataclass(frozen=True)
class BblItem:
    key: str
    label: str | None
    latex: str


_ITEM_START: Final = re.compile(r"\\(?:bibitem|harvarditem)\b|\\end\{thebibliography\}")
_ITEM: Final = re.compile(r"\\(bibitem|harvarditem)\b")


def bbl_items(text: str) -> tuple[BblItem, ...]:
    """The items of a ``thebibliography`` text, in order (comments removed).

    ``\\bibitem[label]{key}`` and harvard's ``\\harvarditem[short]{long}{year}{key}``.
    """
    text = _strip_comments(text)
    items: list[BblItem] = []
    pos = 0
    while True:
        m = _ITEM.search(text, pos)
        if m is None:
            break
        i = _skip_ws(text, m.end())
        label: str | None = None
        opt = _bracketed(text, i)
        if opt is not None:
            label, i = opt
            i = _skip_ws(text, i)
        args: list[str] = []
        for _ in range(3 if m.group(1) == "harvarditem" else 1):
            arg = _braced(text, _skip_ws(text, i))
            if arg is None:
                break
            args.append(arg[0])
            i = arg[1]
        if len(args) != (3 if m.group(1) == "harvarditem" else 1):
            pos = m.end()
            continue
        if m.group(1) == "harvarditem":
            label = f"{args[0]} ({args[1]})"
        key = args[-1]
        nxt = _ITEM_START.search(text, i)
        end = nxt.start() if nxt else len(text)
        items.append(BblItem(key=key.strip(), label=label, latex=text[i:end].strip()))
        pos = end
    return tuple(items)


_DROP_MACROS: Final = re.compile(
    r"\\(?:newblock|BIBentryALTinterwordspacing|BIBentrySTDinterwordspacing|BIBforeignlanguage\{[^}]*\}"
    r"|penalty-?\d+|allowbreak|providecommand|showarticletitle|showDOI|showURL|urlprefix|doiprefix"
    r"|bibitemdeclare\{[^}]*\}\{[^}]*\}|hskip\s*[-+0-9.]+\s*\w+(?:\s*plus\s*[-+0-9.]+\s*\w+)?(?:\s*minus\s*[-+0-9.]+\s*\w+)?"
    r"|relax|unskip|bibitemstart|bibitemend|natexlab|mbox|protect|bibfnamefont|bibnamefont)\b\s*"
    # ISBN and ISSN macros print according to the style's definition (often nothing)
    r"|\\(?:showISBNx|showISBNxiii|showISSN)\s*\{[^{}]*\}"
)
_UNWRAP_ONE: Final = re.compile(
    r"\\(?:bibinfo|bibfield)\s*\{[^{}]*\}\s*|\\(?:enquote|emph|em|it|textit|textbf|bf|textsc|sc|url|nolinkurl|path"
    r"|doi|showISBNx|showISSN|showeprint(?:\[[^\]]*\])?|bibliofont|bibinfoperson|textrm|textsf|texttt)\b\s*"
)


_LOGOS: Final[dict[str, str]] = {"BibTeX": "BibTeX", "LaTeXe": "LaTeX2e", "LaTeX": "LaTeX", "TeX": "TeX"}


def _logos(latex: str) -> str:
    """Spell out the TeX logo macros, which pylatexenc renders as nothing."""
    return re.sub(r"\\(BibTeX|LaTeXe|LaTeX|TeX)\b\s*(?:\{\})?", lambda m: _LOGOS[m.group(1)], latex)


def latex_to_text(latex: str) -> str:
    """Plain text of a ``.bbl`` fragment (pylatexenc, after removing bibliography markup)."""
    from pylatexenc.latex2text import LatexNodes2Text

    t = _logos(re.sub(r"\\href\s*\{[^{}]*\}\s*", "", latex))
    t = _DROP_MACROS.sub(" ", t)
    t = _UNWRAP_ONE.sub("", t)
    t = t.replace("~", " ").replace("\\&", "&")
    try:
        text = LatexNodes2Text(math_mode="text", strict_latex_spaces=False).latex_to_text(t)
    except Exception:  # pylatexenc reports malformed input with several exception types
        text = re.sub(r"\\[A-Za-z]+\*?|[{}]", "", t)
    text = text.replace("``", "\u201c").replace("''", "\u201d")
    return " ".join(text.split())


def _bibinfo(latex: str, name: str) -> list[str]:
    out = []
    for m in re.finditer(r"\\bibinfo\s*\{" + re.escape(name) + r"\}\s*", latex):
        got = _braced(latex, m.end())
        if got is not None:
            out.append(got[0])
    return out


_INITIALS: Final = re.compile(r"^(?=[A-Z])(?:(?:[A-Z]|[A-Z][a-z]|[a-z])\.[\s\-~]*|[A-Z](?:[\s\-~]+|$))+$")
_YEAR: Final = re.compile(r"(?<!\d)(1[5-9]\d\d|20\d\d)(?:[a-z])?(?!\d)")
_DOI: Final = re.compile(r"10\.\d{4,9}/[^\s{}\"<>]+")
_ARXIV_NEW: Final = re.compile(r"(?:arXiv\s*:?\s*|arxiv\.org/abs/)(\d{4}\.\d{4,5})(?:v\d+)?", re.I)
_ARXIV_OLD: Final = re.compile(
    r"(?:arXiv\s*:?\s*|arxiv\.org/abs/)([a-z\-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?", re.I
)


def split_authors(text: str) -> tuple[str, ...] | None:
    """Family names of a printed author list, or ``None`` when the list is not unambiguous.

    Handles ``A. Vaswani, N. Shazeer, and I. Polosukhin``, ``Vaswani, A., Shazeer, N., and
    Polosukhin, I.`` (inverted, initials) and ``Vaswani A, Shazeer N`` (family first, initials
    last). ``et al.`` and ``others`` end the list.
    """
    t = re.sub(r"\s+", " ", text).strip().rstrip(".").strip()
    t = re.sub(r"[\s.,]*\(?(?:1[5-9]|20)\d\d[a-z]?\)?\s*$", "", t).rstrip(".").strip()
    t = re.sub(r",?\s*(?:et\.?\s*al\.?|and others)\s*$", "", t)
    if not t or re.search(r"\d|\(|\)|:|\bIn\b", t):
        return None
    parts = [p.strip() for p in re.split(r"\s*[,;]\s*(?:and\s+|&\s*)?|\s+and\s+|\s*&\s*", t) if p.strip()]
    if not parts:
        return None
    inverted = (
        len(parts) >= 2
        and len(parts) % 2 == 0
        and all(_INITIALS.match(parts[k]) for k in range(1, len(parts), 2))
    )
    families: list[str] = []
    if inverted:
        families = [parts[k] for k in range(0, len(parts), 2)]
    else:
        for p in parts:
            words = p.split(" ")
            if len(words) > 5:
                return None
            if (
                len(words) >= 2
                and _INITIALS.match(words[-1])
                and words[-1].replace(".", "").isupper()
                and len(words[-1].replace(".", "")) <= 3
            ):
                families.append(" ".join(words[:-1]))
            else:
                if words[-1].rstrip(".").casefold() in {"jr", "sr", "ii", "iii", "iv"} and len(words) >= 2:
                    words = words[:-1]
                families.append(words[-1].rstrip(","))
    if any(not fold_family(f) or _INITIALS.match(f) for f in families):
        return None
    return tuple(families)


def item_fields(item: BblItem) -> tuple[GoldFields, str]:
    """Gold fields of one ``.bbl`` item and the method that produced them."""
    latex = item.latex
    text = latex_to_text(latex)
    method = "bbl-blocks"
    title: str | None = None
    authors: tuple[str, ...] | None = None
    container = volume = issue = pages = None
    year: int | None = None
    info_title = _bibinfo(latex, "title")
    persons = _bibinfo(latex, "person") or _bibinfo(latex, "author")
    if info_title:
        method = "bbl-bibinfo"
        title = latex_to_text(info_title[0]).strip(" .,")
        if persons:
            if len(persons) == 1:
                authors = split_authors(latex_to_text(persons[0]))
            else:
                # One person per ``\\bibinfo``: printed ``Ban, X.J.`` (inverted) or ``X. J. Ban``.
                each = [split_authors(latex_to_text(p)) for p in persons]
                authors = tuple(f[0] for f in each if f) if all(f and len(f) == 1 for f in each) else None
        for name, target in (
            ("journal", "container"),
            ("booktitle", "container"),
            ("volume", "volume"),
            ("number", "issue"),
            ("pages", "pages"),
            ("year", "year"),
        ):
            got = _bibinfo(latex, name)
            if not got:
                continue
            value = latex_to_text(got[0]).strip(" .,")
            if target == "container" and container is None:
                container = value
            elif target == "volume":
                volume = value
            elif target == "issue":
                issue = value
            elif target == "pages":
                pages = value
            elif target == "year":
                m = _YEAR.search(value)
                year = int(m.group(1)) if m else None
    else:
        blocks = [b for b in re.split(r"\\newblock\b", latex)]
        quoted = re.search(r"``(.+?)(?:,|\.)?''", latex, re.S)
        if quoted:
            method = "bbl-quoted"
            title = latex_to_text(quoted.group(1)).strip(" .,")
            head = latex[: quoted.start()]
            authors = split_authors(latex_to_text(head).rstrip(" ,"))
        elif len(blocks) >= 3:
            title = latex_to_text(blocks[1]).strip(" .,") or None
            authors = split_authors(latex_to_text(blocks[0]))
        elif len(blocks) == 2:
            authors = split_authors(latex_to_text(blocks[0]))
    if year is None and item.label:
        m = _YEAR.search(item.label)
        if m:
            year = int(m.group(1))
    if year is None:
        years = sorted({int(m.group(1)) for m in _YEAR.finditer(text)})
        if len(years) == 1:
            year = years[0]
    doi_m = _DOI.search(latex.replace("\\_", "_"))
    doi = doi_m.group(0).rstrip(".,;}") if doi_m else None
    ax = _ARXIV_NEW.search(text) or _ARXIV_OLD.search(text)
    arxiv = ax.group(1) if ax else None
    if authors is not None and not authors:
        authors = None
    return (
        GoldFields(
            title=title or None,
            authors=authors,
            year=year,
            container=container or None,
            volume=volume or None,
            issue=issue or None,
            pages=pages or None,
            doi=doi.casefold() if doi else None,
            arxiv=arxiv,
        ),
        method,
    )


def _eprint_files(data: bytes) -> dict[str, str]:
    """The ``.tex`` and ``.bbl`` files of an arXiv e-print (a tar archive or one gzip'd file)."""
    files: dict[str, str] = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tf:
            for member in tf.getmembers():
                if not member.isfile() or not member.name.endswith((".tex", ".bbl")):
                    continue
                if member.size > 8 * 1024 * 1024:
                    continue
                fh = tf.extractfile(member)
                if fh is None:
                    continue
                files[member.name] = fh.read().decode("utf-8", "replace")
    except tarfile.TarError:
        try:
            body = gzip.decompress(data)
        except (OSError, EOFError):
            body = data
        files["main.tex"] = body.decode("utf-8", "replace")
    return files


def bibliography_text(files: Mapping[str, str]) -> tuple[str, str] | None:
    """``(source name, text)`` of the bibliography of an e-print.

    The ``.bbl`` named after the main file (the ``.tex`` with ``\\documentclass`` and
    ``\\begin{document}``) is preferred, then a single ``.bbl``, then an inline
    ``thebibliography`` environment in the main file or, failing that, in exactly one file.
    """
    mains = sorted(
        n
        for n, t in files.items()
        if n.endswith(".tex") and re.search(r"^[^%\n]*\\documentclass", t, re.M) and "\\begin{document}" in t
    )
    bbls = sorted(n for n in files if n.endswith(".bbl") and "\\bibitem" in files[n])
    for main in mains:
        stem = main[: -len(".tex")]
        if f"{stem}.bbl" in bbls:
            return f"{stem}.bbl", files[f"{stem}.bbl"]
    if len(bbls) == 1:
        return bbls[0], files[bbls[0]]
    for main in mains:
        if "\\begin{thebibliography}" in _strip_comments(files[main]):
            return main, files[main]
    inline = sorted(
        n for n, t in files.items() if n.endswith(".tex") and "\\begin{thebibliography}" in _strip_comments(t)
    )
    if len(inline) == 1:
        return inline[0], files[inline[0]]
    return None


def gold_from_bbl(text: str) -> tuple[GoldEntry, ...]:
    """Gold entries of a ``thebibliography`` text."""
    entries = []
    for k, item in enumerate(bbl_items(text), 1):
        fields, method = item_fields(item)
        entries.append(
            GoldEntry(
                index=k, key=item.key, text=latex_to_text(item.latex), fields=fields, field_method=method
            )
        )
    return tuple(entries)


# -- JATS -----------------------------------------------------------------------------------------


def _local(tag: Any) -> str:
    return etree.QName(tag).localname if isinstance(tag, str) else ""


def _text(el: Any) -> str:
    return " ".join("".join(el.itertext()).split()) if el is not None else ""


#: JATS elements that format text inside a word; every other element is a field boundary.
_JATS_INLINE: Final[frozenset[str]] = frozenset(
    {"italic", "bold", "sub", "sup", "sc", "underline", "monospace", "roman", "sans-serif", "overline"}
)


def _entry_text(el: Any) -> str:
    """Text of a citation element with a space at every field boundary.

    ``element-citation`` records carry no printed punctuation, so plain concatenation would glue
    fields together (``Bajon ELaterreur N``); inline formatting elements stay unseparated.
    """
    parts: list[str] = []

    def walk(node: Any) -> None:
        boundary = _local(node.tag) not in _JATS_INLINE
        if boundary:
            parts.append(" ")
        if node.text:
            parts.append(node.text)
        for child in node:
            if isinstance(child.tag, str):
                walk(child)
            if child.tail:
                parts.append(child.tail)
        if boundary:
            parts.append(" ")

    walk(el)
    return " ".join("".join(parts).split())


def _first(el: Any, *names: str) -> Any:
    for name in names:
        for child in el.iter():
            if _local(child.tag) == name:
                return child
    return None


def gold_from_jats(xml: bytes) -> tuple[tuple[GoldEntry, ...], tuple[GoldCitation, ...]]:
    """Gold entries and document-level citations of a JATS article."""
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)
    root = etree.fromstring(xml, parser)
    refs = [el for el in root.iter() if _local(el.tag) == "ref" and _local(el.getparent().tag) == "ref-list"]
    entries: list[GoldEntry] = []
    index_of: dict[str, int] = {}
    for k, ref in enumerate(refs, 1):
        rid = ref.get("id") or ""
        index_of[rid] = k
        cit = _first(ref, "element-citation", "mixed-citation", "citation", "nlm-citation")
        if cit is None:
            entries.append(
                GoldEntry(index=k, key=rid or None, text=None, fields=GoldFields(), field_method="jats")
            )
            continue
        pub_type = cit.get("publication-type") or ""
        article_title = _first(cit, "article-title")
        chapter_title = _first(cit, "chapter-title")
        source = _first(cit, "source")
        if article_title is not None:
            title, container = _text(article_title), (_text(source) if source is not None else None)
        elif chapter_title is not None:
            title, container = _text(chapter_title), (_text(source) if source is not None else None)
        elif (
            pub_type in ("book", "thesis", "report", "software", "web", "webpage", "data")
            and source is not None
        ):
            title, container = _text(source), None
        else:
            title, container = None, (_text(source) if source is not None else None)
        groups = [g for g in cit.iter() if _local(g.tag) == "person-group"]
        author_group = next((g for g in groups if (g.get("person-group-type") or "author") == "author"), None)
        names: list[str] = []
        scope = author_group if author_group is not None else (cit if not groups else None)
        if scope is not None:
            for child in scope.iter():
                tag = _local(child.tag)
                if tag in ("name", "string-name"):
                    surname = _first(child, "surname")
                    if surname is not None:
                        names.append(_text(surname))
                elif tag == "collab":
                    names.append(_text(child))
        year_el = _first(cit, "year")
        ym = _YEAR.search(_text(year_el)) if year_el is not None else None
        fpage, lpage, eloc = _first(cit, "fpage"), _first(cit, "lpage"), _first(cit, "elocation-id")
        pages = None
        if fpage is not None:
            pages = _text(fpage) + (f"-{_text(lpage)}" if lpage is not None else "")
        elif eloc is not None:
            pages = _text(eloc)
        doi = None
        arxiv = None
        for pid in cit.iter():
            if _local(pid.tag) == "pub-id":
                kind = (pid.get("pub-id-type") or "").casefold()
                if kind == "doi":
                    doi = _text(pid).casefold()
                elif kind == "arxiv":
                    arxiv = _text(pid)
        vol, iss = _first(cit, "volume"), _first(cit, "issue")
        entries.append(
            GoldEntry(
                index=k,
                key=rid or None,
                text=_entry_text(cit),
                fields=GoldFields(
                    title=title or None,
                    authors=tuple(names) if names else None,
                    year=int(ym.group(1)) if ym else None,
                    container=container or None,
                    volume=_text(vol) or None if vol is not None else None,
                    issue=_text(iss) or None if iss is not None else None,
                    pages=pages or None,
                    doi=doi or None,
                    arxiv=arxiv or None,
                ),
                field_method="jats",
            )
        )
    order = {rid: k for rid, k in index_of.items()}
    citations: list[GoldCitation] = []
    body_xrefs = [
        x
        for x in root.iter()
        if _local(x.tag) == "xref"
        and x.get("ref-type") == "bibr"
        and not any(_local(a.tag) == "ref-list" for a in x.iterancestors())
    ]
    for pos, x in enumerate(body_xrefs):
        ids = [r for r in (x.get("rid") or "").split() if r in order]
        for r in ids:
            citations.append(GoldCitation(page=None, index=order[r]))
        # A printed range "[3]-[6]" is two xrefs joined by a dash: add the entries between.
        tail = (x.tail or "").strip()
        if (
            ids
            and pos + 1 < len(body_xrefs)
            and tail in ("-", "\u2013", "\u2014", "\u2010", "\u2011", "\u2012")
        ):
            nxt = body_xrefs[pos + 1]
            if nxt.getprevious() is x:
                nxt_ids = [r for r in (nxt.get("rid") or "").split() if r in order]
                if nxt_ids:
                    lo, hi = order[ids[-1]], order[nxt_ids[0]]
                    for k in range(lo + 1, hi):
                        citations.append(GoldCitation(page=None, index=k))
    return tuple(entries), tuple(sorted(citations, key=lambda c: c.index))


# -- fixtures -------------------------------------------------------------------------------------


def _bib_fields(bib_text: str) -> dict[str, GoldFields]:
    from pybtex.database import parse_string
    from pylatexenc.latex2text import LatexNodes2Text

    def dec(value: str) -> str:
        return " ".join(LatexNodes2Text().latex_to_text(_logos(value)).split())

    db = parse_string(bib_text, "bibtex")
    out: dict[str, GoldFields] = {}
    for key, entry in db.entries.items():
        f = entry.fields
        persons = entry.persons.get("author") or entry.persons.get("editor") or []
        families = tuple(
            dec(" ".join(p.prelast_names + p.last_names))
            for p in persons
            if " ".join(p.last_names).strip().casefold() != "others"
        )
        ym = _YEAR.search(f.get("year", ""))
        container = f.get("journal") or f.get("booktitle")
        arxiv = None
        if (f.get("archiveprefix") or f.get("eprinttype") or "").casefold() == "arxiv" and f.get("eprint"):
            arxiv = f["eprint"]
        out[key] = GoldFields(
            title=dec(f["title"]) if "title" in f else None,
            authors=families or None,
            year=int(ym.group(1)) if ym else None,
            container=dec(container) if container else None,
            volume=f.get("volume") or None,
            issue=f.get("number") or None,
            pages=dec(f["pages"]) if "pages" in f else None,
            doi=f["doi"].casefold() if "doi" in f else None,
            arxiv=arxiv,
        )
    return out


def _aux_citations(aux: str, order: Mapping[str, int]) -> tuple[GoldCitation, ...]:
    out = []
    for m in re.finditer(r"\\citation\{([^}]*)\}", aux):
        for key in m.group(1).split(","):
            key = key.strip()
            if key in order:
                out.append(GoldCitation(page=None, index=order[key]))
    return tuple(sorted(out, key=lambda c: c.index))


def _biblatex_keys(bbl: str) -> tuple[str, ...]:
    return tuple(m.group(1) for m in re.finditer(r"\\entry\{([^}]*)\}", bbl))


# -- gold derivation ------------------------------------------------------------------------------


def _attach_anchors(
    entries: tuple[GoldEntry, ...], anchors: Sequence[GoldAnchor]
) -> tuple[tuple[GoldEntry, ...], bool, tuple[str, ...]]:
    """Attach each anchor to the entry with its key; anchors are valid when the keys agree 1:1."""
    problems: list[str] = []
    by_key: dict[str, list[GoldAnchor]] = {}
    for a in anchors:
        by_key.setdefault(a.key, []).append(a)
    keys = [e.key for e in entries]
    for k in sorted(by_key):
        if len(by_key[k]) > 1:
            problems.append(f"destination {k} occurs {len(by_key[k])} times")
    missing = sorted(k for k in keys if k is not None and k not in by_key)
    extra = sorted(k for k in by_key if k not in set(keys))
    if missing:
        problems.append(f"{len(missing)} bibliography keys have no destination")
    if extra:
        problems.append(f"{len(extra)} destinations have no bibliography item")
    out = tuple(
        e.model_copy(update={"anchor": by_key[e.key][0]})
        if e.key in by_key and len(by_key[e.key]) == 1
        else e
        for e in entries
    )
    valid = bool(anchors) and not problems
    return out, valid, tuple(problems)


def _link_citations(
    links: Sequence[LinkCitation], entries: Sequence[GoldEntry], anchors: Sequence[GoldAnchor]
) -> tuple[GoldCitation, ...]:
    """Gold citation instances of the collapsed links.

    A compressed range printed as ``[3-6]`` links only its end points; when the text between two
    links on one line is a single dash, the entries strictly between the two are added.
    """
    index_by_name = {e.anchor.name: e.index for e in entries if e.anchor is not None}
    out: list[GoldCitation] = []
    prev: LinkCitation | None = None
    for a in links:
        if a.dest not in index_by_name:
            prev = None
            continue
        index = index_by_name[a.dest]
        out.append(GoldCitation(page=a.page, index=index))
        gap = a.gap_text.strip().strip("[]()").strip()
        if prev is not None and prev.page == a.page and gap in _DASHES:
            lo = index_by_name[prev.dest]
            out.extend(GoldCitation(page=a.page, index=k) for k in range(lo + 1, index))
        prev = a
    return tuple(sorted(out, key=lambda c: (c.page or 0, c.index)))


def derive_gold(doc: DocumentSource, pdf_dir: Path, repo_root: Path) -> DocGold:
    """The gold of ``doc`` from its pinned files in ``pdf_dir`` (fixtures from ``repo_root``)."""
    split = split_for(f"pdf:{doc.id}")
    pdf_path = (repo_root / doc.pdf_path) if doc.pdf_path else pdf_dir / doc.pdf_name
    base: dict[str, Any] = {
        "doc_id": doc.id,
        "group": doc.group,
        "split": split,
        "expect_no_references": doc.expect_no_references,
    }
    if doc.expect_no_references:
        return DocGold(**base, entries_source="none-expected", entries=(), anchors_valid=False)
    anchors, links = hyperref_oracle(pdf_path)
    frames = page_frames(pdf_path.read_bytes())
    notes: list[str] = []
    entries: tuple[GoldEntry, ...] = ()
    source = "none"
    source_cits: tuple[GoldCitation, ...] = ()
    source_kind: str | None = None
    if doc.gold_kind == "arxiv-eprint":
        files = _eprint_files((pdf_dir / doc.gold_name).read_bytes())
        found = bibliography_text(files)
        if found is None:
            notes.append("the e-print has no LaTeX bibliography")
        else:
            name, text = found
            entries = gold_from_bbl(text)
            source = f"arxiv-eprint:{name}"
    elif doc.gold_kind == "jats":
        entries, source_cits = gold_from_jats((pdf_dir / doc.gold_name).read_bytes())
        source, source_kind = "jats", "jats-xref"
    elif doc.gold_kind == "fixture":
        stem = repo_root / doc.gold_path
        bbl = stem.with_suffix(".bbl").read_text(encoding="utf-8")
        fixture_meta = _fixture_meta(repo_root, stem.name)
        bib = (stem.parent / "src" / str(fixture_meta.get("bib", "refs.bib"))).read_text(encoding="utf-8")
        bib_fields = _bib_fields(bib)
        if "\\entry{" in bbl:
            keys = _biblatex_keys(bbl)
            entries = tuple(
                GoldEntry(
                    index=k, key=key, text=None, fields=bib_fields.get(key, GoldFields()), field_method="bib"
                )
                for k, key in enumerate(keys, 1)
            )
        else:
            entries = tuple(
                GoldEntry(
                    index=k,
                    key=item.key,
                    text=latex_to_text(item.latex),
                    fields=bib_fields.get(item.key, GoldFields()),
                    field_method="bib",
                )
                for k, item in enumerate(bbl_items(bbl), 1)
            )
        source = "fixture:bbl+bib"
        if "\\entry{" not in bbl:
            # BibTeX writes one \citation line per citation command; biblatex's .aux lists each
            # key once, so it is no citation gold.
            order = {e.key: e.index for e in entries if e.key}
            source_cits = _aux_citations(stem.with_suffix(".aux").read_text(encoding="utf-8"), order)
            source_kind = "aux"
    elif doc.notes:
        notes.append(doc.notes)
    anchors_valid = False
    problems: tuple[str, ...] = ()
    link_cits: tuple[GoldCitation, ...] = ()
    if entries and anchors:
        entries, anchors_valid, problems = _attach_anchors(entries, anchors)
        if anchors_valid:
            link_cits = _link_citations(links, entries, anchors)
    elif anchors and not entries:
        problems = ("no source bibliography to attach the destinations to",)
    return DocGold(
        **base,
        entries_source=source,
        entries=entries,
        anchors_valid=anchors_valid,
        anchor_problems=problems,
        link_citations=link_cits,
        source_citations=source_cits,
        source_citation_kind=source_kind,
        notes=tuple(notes),
        pages=frames,
    )


def gold_from_generator(
    extraction: GoldExtraction, pdf_path: Path, *, group: str = "synthetic", bbl: str | None = None
) -> DocGold:
    """The scoring gold of a generated synthetic document (``citeproof_bench.gold.GoldExtraction``).

    Entries and fields are exact (from the generator); citations are one instance per key of
    every printing citation command (``\\nocite`` excluded), without pages. ``bbl`` is the
    bibliography file compiled into the PDF; when given, each entry's text (for lenient
    boundary matching) is that of the ``\\bibitem`` with the entry's key. When the compiled
    PDF carries hyperref anchors whose keys match the entries, the anchor oracle is attached
    as for every other document.
    """
    texts = {i.key: latex_to_text(i.latex) for i in bbl_items(bbl)} if bbl is not None else {}
    entries = tuple(
        GoldEntry(
            index=e.order,
            key=e.key,
            text=texts.get(e.key) or None,
            fields=GoldFields(
                title=e.fields.title,
                authors=tuple(a.family for a in e.fields.authors) or None,
                year=e.fields.year,
                container=e.fields.container,
                volume=e.fields.volume,
                issue=e.fields.issue,
                pages=e.fields.pages,
                doi=e.fields.doi,
            ),
            field_method="generator",
        )
        for e in sorted(extraction.entries, key=lambda e: e.order)
    )
    order = {e.key: e.index for e in entries if e.key}
    cits = tuple(
        sorted(
            (
                GoldCitation(page=None, index=order[k])
                for c in extraction.citations
                if not c.command.startswith("nocite")
                for k in c.keys
                if k in order
            ),
            key=lambda c: c.index,
        )
    )
    anchors, links = hyperref_oracle(pdf_path)
    anchors_valid = False
    problems: tuple[str, ...] = ()
    link_cits: tuple[GoldCitation, ...] = ()
    if anchors:
        entries, anchors_valid, problems = _attach_anchors(entries, anchors)
        if anchors_valid:
            link_cits = _link_citations(links, entries, anchors)
    return DocGold(
        doc_id=extraction.document_id,
        group=group,
        split=extraction.split,
        entries_source=f"generator:{extraction.generator}",
        entries=entries,
        anchors_valid=anchors_valid,
        anchor_problems=problems,
        link_citations=link_cits,
        source_citations=cits,
        source_citation_kind="generator",
        pages=page_frames(pdf_path.read_bytes()),
    )


def _fixture_meta(repo_root: Path, name: str) -> dict[str, Any]:
    corpus = json.loads(
        (repo_root / "tests" / "fixtures" / "pdf" / "corpus.json").read_text(encoding="utf-8")
    )
    for f in corpus["fixtures"]:
        if f["name"] == name:
            return dict(f)
    return {}


# -- predictions ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class PredEntry:
    ordinal: int
    record_id: str
    text: str
    page: int | None
    x0: float | None
    top: float | None
    values: dict[str, Any]
    confidence: dict[str, str]
    reasons: tuple[str, ...]
    field_reasons: dict[str, tuple[str, ...]]
    x1: float | None = None
    bottom: float | None = None


@dataclass(frozen=True)
class PredCitation:
    page: int | None
    ordinals: tuple[int, ...]
    unresolved: int
    via_link: bool


@dataclass(frozen=True)
class Prediction:
    entries: tuple[PredEntry, ...]
    citations: tuple[PredCitation, ...]
    diagnostics: tuple[str, ...]
    result_hash: str | None
    exit_code: int


_FIELD_SOURCES: Final[dict[str, tuple[str, ...]]] = {
    "title": ("title",),
    "container": ("journal", "booktitle"),
    "volume": ("volume",),
    "issue": ("number", "issue"),
    "pages": ("pages",),
    "doi": ("doi",),
    "arxiv": ("eprint",),
    "authors": ("author", "editor"),
    "year": ("year", "date"),
}


def _field_info(fields: Mapping[str, Any], names: Sequence[str]) -> tuple[Any, str | None, tuple[str, ...]]:
    for n in names:
        f = fields.get(n)
        if isinstance(f, Mapping):
            u = f.get("uncertainty") or {}
            return f.get("value"), u.get("confidence"), tuple(u.get("reasons") or ())
    return None, None, ()


def parse_prediction(report: Mapping[str, Any] | None, exit_code: int) -> Prediction:
    """The entries, citations and diagnostics of a ``citeproof extract`` JSON report."""
    if report is None:
        return Prediction((), (), (), None, exit_code)
    result = report.get("result") or {}
    records = [r for r in result.get("records") or [] if r.get("source_format") == "pdf_reference"]
    records.sort(key=lambda r: int(r.get("ordinal") or 0))
    entries: list[PredEntry] = []
    ordinal_of: dict[str, int] = {}
    for r in records:
        fields = r.get("fields") or {}
        values: dict[str, Any] = {}
        conf: dict[str, str] = {}
        freasons: dict[str, tuple[str, ...]] = {}
        for name in FIELDS:
            value, c, reasons = _field_info(fields, _FIELD_SOURCES[name])
            if name == "authors":
                fams = tuple(
                    a.get("family") or a.get("literal") or ""
                    for a in r.get("authors") or []
                    if not a.get("is_others")
                )
                value = fams or None
            elif name == "year":
                value = (r.get("issued") or {}).get("year")
            elif name == "doi":
                value = (r.get("identifiers") or {}).get("doi") or value
            elif name == "arxiv":
                value = (r.get("identifiers") or {}).get("arxiv") or value
            if value in ("", ()):
                value = None
            values[name] = value
            if c is None and name in ("authors", "year", "doi", "arxiv"):
                view = (r.get("view_uncertainty") or {}).get(
                    {"authors": "authors", "year": "issued"}.get(name, name)
                )
                if isinstance(view, Mapping):
                    c = view.get("confidence")
                    reasons = tuple(view.get("reasons") or ())
            conf[name] = c or "unknown"
            freasons[name] = reasons
        loc = r.get("location") or {}
        regions = loc.get("regions") or []
        first = regions[0] if regions else None
        bbox = (first or {}).get("bbox") or {}
        ordinal = int(r.get("ordinal") or 0)
        ordinal_of[str(r.get("record_id"))] = ordinal
        entries.append(
            PredEntry(
                ordinal=ordinal,
                record_id=str(r.get("record_id")),
                text=str(r.get("raw_text") or ""),
                page=int(first["page"]) if first else loc.get("pdf_page"),
                x0=bbox["x0"] / 100 if "x0" in bbox else None,
                top=bbox["top"] / 100 if "top" in bbox else None,
                x1=bbox["x1"] / 100 if "x1" in bbox else None,
                bottom=bbox["bottom"] / 100 if "bottom" in bbox else None,
                values=values,
                confidence=conf,
                reasons=tuple((r.get("uncertainty") or {}).get("reasons") or ()),
                field_reasons=freasons,
            )
        )
    citations = []
    for c in result.get("citations") or []:
        loc = c.get("location") or {}
        if loc.get("pdf_page") is None and not loc.get("regions"):
            continue
        resolved = tuple(sorted(ordinal_of[i] for i in c.get("resolved_record_ids") or [] if i in ordinal_of))
        labels = c.get("labels") or []
        keys = c.get("keys") or []
        unresolved = 0 if resolved else max(1, len(labels) or len(keys))
        citations.append(
            PredCitation(
                page=loc.get("pdf_page"),
                ordinals=resolved,
                unresolved=unresolved,
                via_link=c.get("via") == "pdf_link",
            )
        )
    diagnostics = tuple(sorted({str(d.get("code")) for d in result.get("diagnostics") or []}))
    manifest = report.get("manifest") or {}
    return Prediction(tuple(entries), tuple(citations), diagnostics, manifest.get("result_hash"), exit_code)


# -- scoring --------------------------------------------------------------------------------------


@dataclass
class FieldCounts:
    correct: int = 0
    predicted: int = 0
    gold: int = 0

    def add(self, other: FieldCounts) -> None:
        self.correct += other.correct
        self.predicted += other.predicted
        self.gold += other.gold


@dataclass
class DocScore:
    """Exact counts for one document and condition."""

    doc_id: str
    group: str
    split: str
    condition: str
    gold_available: bool
    n_gold: int
    n_pred: int
    strict_available: bool = False
    strict_tp: int = 0
    lenient_available: bool = False
    lenient_tp: int = 0
    fields_cond: dict[str, FieldCounts] = field(default_factory=dict)
    fields_e2e: dict[str, FieldCounts] = field(default_factory=dict)
    by_level: dict[str, list[int]] = field(default_factory=dict)  # level -> [correct, total]
    silent_wrong: int = 0
    asserted: int = 0
    e5_source: str | None = None
    e5_page_level: bool = False
    e5_tp: int = 0
    e5_fp: int = 0
    e5_fn: int = 0
    e5_unresolved: int = 0
    exit_code: int = 0
    diagnostics: tuple[str, ...] = ()
    unexplained_boundary: list[int] = field(default_factory=list)
    unexplained_silent: int = 0
    silent_errors: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def count_exact(self) -> bool:
        return self.n_pred == self.n_gold

    @property
    def explicit_outcome(self) -> bool:
        """A document without references was reported explicitly (an error exit or a diagnostic)."""
        return self.exit_code != 0 or bool(self.diagnostics)

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, v in self.__dict__.items():
            if isinstance(v, dict):
                out[k] = {
                    kk: (vv.__dict__ if isinstance(vv, FieldCounts) else vv) for kk, vv in sorted(v.items())
                }
            elif isinstance(v, tuple):
                out[k] = list(v)
            else:
                out[k] = v
        out["count_exact"] = self.count_exact
        out["explicit_outcome"] = self.explicit_outcome
        return out


def _start_anchor(
    p: PredEntry, anchors: Sequence[tuple[int, GoldAnchor]], frame: PageFrame | None = None
) -> int | None:
    """The gold index whose anchor the predicted entry starts at (``None``: none).

    The entry's first region is mapped from the visible frame into the anchors' text frame
    when the page geometry is known (a rotated page or an offset CropBox).
    """
    if p.page is None or p.top is None or p.x0 is None:
        return None
    x0, top = p.x0, p.top
    if frame is not None and p.x1 is not None and p.bottom is not None:
        x0, top = frame.visible_to_text(p.x0, p.top, p.x1, p.bottom)
    best: tuple[float, int] | None = None
    for index, a in anchors:
        if a.page != p.page or abs(x0 - a.x) > ANCHOR_REACH:
            continue
        drop = top - a.top
        if -ANCHOR_ABOVE <= drop <= ANCHOR_BELOW and (best is None or a.top > best[0]):
            best = (a.top, index)
    return best[1] if best else None


def strict_matches(pred: Sequence[PredEntry], gold: DocGold) -> dict[int, int]:
    """Predicted ordinal -> gold index for entries whose start and end both agree with the anchors."""
    anchors = [(e.index, e.anchor) for e in gold.entries if e.anchor is not None]
    starts = [_start_anchor(p, anchors, gold.frame(p.page) if p.page is not None else None) for p in pred]
    counts = Counter(s for s in starts if s is not None)
    n = len(gold.entries)
    out: dict[int, int] = {}
    for i, (p, j) in enumerate(zip(pred, starts, strict=True)):
        if j is None or counts[j] != 1:
            continue
        end_ok = (j < n and starts[i + 1] == j + 1) if i + 1 < len(pred) else j == n
        if end_ok:
            out[p.ordinal] = j
    return out


def lenient_matches(pred: Sequence[PredEntry], gold: DocGold) -> dict[int, int]:
    """Predicted ordinal -> gold index by text: equal after folding, or token Jaccard >= 0.9."""
    pairs: list[tuple[int, Fraction, int, int]] = []
    for p in pred:
        ptext = strip_label(p.text)
        pf = alnum_fold(ptext)
        for g in gold.entries:
            if g.text is None:
                continue
            if pf and pf == alnum_fold(g.text):
                pairs.append((0, Fraction(1), p.ordinal, g.index))
                continue
            s = jaccard(ptext, g.text)
            if s >= LENIENT_JACCARD:
                pairs.append((1, s, p.ordinal, g.index))
    pairs.sort(key=lambda t: (t[0], -t[1], t[2], t[3]))
    out: dict[int, int] = {}
    used: set[int] = set()
    for _rank, _s, po, gi in pairs:
        if po in out or gi in used:
            continue
        out[po] = gi
        used.add(gi)
    return out


def _field_scores(
    pred: Sequence[PredEntry], gold: DocGold, matches: Mapping[int, int], score: DocScore
) -> None:
    by_index = {g.index: g for g in gold.entries}
    matched_gold = set(matches.values())
    for name in FIELDS:
        cond = FieldCounts()
        e2e = FieldCounts()
        for p in pred:
            pv = p.values.get(name)
            gi = matches.get(p.ordinal)
            if gi is None:
                if pv is not None:
                    e2e.predicted += 1
                continue
            gv = getattr(by_index[gi].fields, name)
            if gv is None:
                continue  # gold unknown: excluded
            cond.gold += 1
            e2e.gold += 1
            if pv is None:
                continue
            cond.predicted += 1
            e2e.predicted += 1
            ok = fields_equal(name, pv, gv)
            if ok:
                cond.correct += 1
                e2e.correct += 1
            level = p.confidence.get(name, "unknown")
            cell = score.by_level.setdefault(level, [0, 0])
            cell[1] += 1
            cell[0] += int(ok)
            if level in ASSERTED:
                score.asserted += 1
                if not ok:
                    score.silent_wrong += 1
                    if not (set(p.reasons) | set(p.field_reasons.get(name, ()))) - INFORMATIONAL_REASONS:
                        score.unexplained_silent += 1
                    score.silent_errors.append(
                        {
                            "ordinal": p.ordinal,
                            "gold_index": gi,
                            "field": name,
                            "predicted": list(pv) if isinstance(pv, tuple) else pv,
                            "gold": list(gv) if isinstance(gv, tuple) else gv,
                            "confidence": level,
                            "entry_reasons": list(p.reasons),
                            "field_reasons": list(p.field_reasons.get(name, ())),
                            "gold_method": by_index[gi].field_method,
                        }
                    )
        for g in gold.entries:
            if g.index in matched_gold:
                continue
            if getattr(g.fields, name) is not None:
                e2e.gold += 1
        score.fields_cond[name] = cond
        score.fields_e2e[name] = e2e


def _citation_mapping(mapping: Mapping[int, int], lenient: Mapping[int, int]) -> dict[int, int]:
    """The entry mapping used by E5 (``e5-lenient-fallback@1``): the field mapping, plus, for a
    predicted entry it leaves unmapped, the lenient text alignment when that gold entry is not
    already taken. A strict (anchor) alignment can miss an entry whose text equals its gold
    entry (the hyperref anchor sits one line before a page or column break); the citations to
    that entry then name a known gold entry and are scored against it. Entries without a text
    match stay unmapped, so this never turns a false link into a true one."""
    out = dict(mapping)
    taken = set(out.values())
    for ordinal in sorted(lenient):
        target = lenient[ordinal]
        if ordinal not in out and target not in taken:
            out[ordinal] = target
            taken.add(target)
    return out


def _instances(cits: Iterable[GoldCitation], page_level: bool) -> Counter[tuple[int, int]]:
    return Counter(((c.page or 0) if page_level else 0, c.index) for c in cits)


#: The target of a citation reported without a resolved entry (an abstention).
UNRESOLVED_TARGET: Final = -100000


def _pred_instances(
    pred: Prediction, mapping: Mapping[int, int], page_level: bool, *, text_only: bool
) -> Counter[tuple[int, int]]:
    out: Counter[tuple[int, int]] = Counter()
    for c in pred.citations:
        if text_only and c.via_link:
            continue
        page = (c.page or 0) if page_level else 0
        for o in c.ordinals:
            out[(page, mapping.get(o, -1 - o))] += 1
        if c.unresolved:
            out[(page, UNRESOLVED_TARGET)] += c.unresolved
    return out


def score_document(gold: DocGold, pred: Prediction, condition: Condition) -> DocScore:
    """Exact E1/E2/E4/E5/E7 counts of one run against the document gold."""
    score = DocScore(
        doc_id=gold.doc_id,
        group=gold.group,
        split=gold.split,
        condition=condition,
        gold_available=gold.has_entries,
        n_gold=len(gold.entries),
        n_pred=len(pred.entries),
        exit_code=pred.exit_code,
        diagnostics=pred.diagnostics,
    )
    if not gold.has_entries and not gold.expect_no_references:
        score.notes.append("no gold: " + "; ".join(gold.notes or ("no mechanical gold source",)))
        return score
    entries = list(pred.entries)
    strict: dict[int, int] = {}
    if condition == "blind" and gold.anchors_valid:
        score.strict_available = True
        strict = strict_matches(entries, gold)
        score.strict_tp = len(strict)
    lenient: dict[int, int] = {}
    if gold.entries and all(g.text is not None for g in gold.entries):
        score.lenient_available = True
        lenient = lenient_matches(entries, gold)
        score.lenient_tp = len(lenient)
    # Field scoring and citation mapping use the strict alignment where it exists (blind,
    # hyperref documents); otherwise the lenient text alignment.
    mapping = strict if score.strict_available else lenient
    if score.strict_available or score.lenient_available:
        for p in entries:
            if p.ordinal not in mapping and not (set(p.reasons) - INFORMATIONAL_REASONS):
                score.unexplained_boundary.append(p.ordinal)
    _field_scores(entries, gold, mapping, score)
    # E5
    if condition == "blind" and gold.anchors_valid:
        source, gold_cits, page_level = "hyperref-links", gold.link_citations, True
    elif gold.source_citation_kind is not None:
        source, gold_cits, page_level = gold.source_citation_kind, gold.source_citations, False
    else:
        source, gold_cits, page_level = None, (), False
    if source is not None:
        g = _instances(gold_cits, page_level)
        f = _pred_instances(pred, _citation_mapping(mapping, lenient), page_level, text_only=False)
        unresolved = Counter({k: v for k, v in f.items() if k[1] == UNRESOLVED_TARGET})
        f = f - unresolved
        score.e5_unresolved = sum(unresolved.values())
        score.e5_source = source
        score.e5_page_level = page_level
        score.e5_tp = sum((g & f).values())
        score.e5_fp = sum((f - g).values())
        score.e5_fn = sum((g - f).values())
    return score


# -- aggregation ----------------------------------------------------------------------------------


def _value(num: int, den: int) -> str | None:
    if den == 0:
        return None
    q = Decimal(num) / Decimal(den)
    return str(q.quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN))


def _f1(tp: int, n_pred: int, n_gold: int) -> tuple[int, int]:
    """F1 as an exact ratio: 2 TP / (|pred| + |gold|)."""
    return 2 * tp, n_pred + n_gold


def _row(
    stratum: str, split: str, variant: str, metric: str, unit: str, num: int, den: int, method: str = "micro"
) -> dict[str, Any]:
    return {
        "suite": "E",
        "split": split,
        "stratum": stratum,
        "variant": variant,
        "metric": metric,
        "unit": unit,
        "numerator": num,
        "denominator": den,
        "value": _value(num, den),
        "method": method,
    }


def _macro(rows: Sequence[tuple[int, int]]) -> tuple[int, int] | None:
    """Macro average of per-document ratios as an exact fraction (documents with den 0 skipped)."""
    vals = [Fraction(n, d) for n, d in rows if d]
    if not vals:
        return None
    total = sum(vals, Fraction(0)) / len(vals)
    return total.numerator, total.denominator


#: The arXiv documents the PDF extractor was developed on: three were tuned on
#: directly and three were held out but looked at while fixing issues. The ``*-heldout`` strata
#: leave them out, so the gates are not scored on development data.
DEVELOPMENT_DOCUMENTS: Final = frozenset(
    {
        "arxiv-1311.2524",
        "arxiv-1409.0473",
        "arxiv-1412.6980",
        "arxiv-1512.03385",
        "arxiv-1706.03762",
        "arxiv-1810.04805",
    }
)


def aggregate(scores: Sequence[DocScore]) -> list[dict[str, Any]]:
    """Metric rows: micro sums per (stratum, split, condition), plus macro E2 F1 over documents.

    Strata are the document group, ``all-real`` (arXiv, publisher and humanities documents),
    ``all``, and ``arxiv-heldout`` / ``all-real-heldout`` (the same without
    :data:`DEVELOPMENT_DOCUMENTS`); splits are the document's split and ``all``. Documents
    without gold are left out; negative controls only give the ``negative.*`` rows.
    """
    groups: dict[tuple[str, str, str], dict[str, DocScore]] = {}
    for s in scores:
        if not s.gold_available and s.group != "negative":
            continue
        real = s.group in ("arxiv", "publisher", "humanities")
        strata = {s.group, "all"} | ({"all-real"} if real else set())
        if s.doc_id not in DEVELOPMENT_DOCUMENTS:
            strata |= {"all-real-heldout"} if real else set()
            strata |= {"arxiv-heldout"} if s.group == "arxiv" else set()
        for stratum in strata:
            for split in {s.split, "all"}:
                groups.setdefault((stratum, split, s.condition), {})[s.doc_id] = s
    rows: list[dict[str, Any]] = []
    for (stratum, split, cond), by_doc in sorted(groups.items()):
        ss = [by_doc[k] for k in sorted(by_doc)]

        def add(metric: str, unit: str, num: int, den: int, method: str = "micro") -> None:
            rows.append(_row(stratum, split, cond, metric, unit, num, den, method))  # noqa: B023

        docs = [s for s in ss if s.gold_available]
        neg = [s for s in ss if s.group == "negative"]
        if docs:
            add("E1.count_exact", "document", sum(s.count_exact for s in docs), len(docs))
            add(
                "E1.entries_predicted_over_gold",
                "entry",
                sum(s.n_pred for s in docs),
                sum(s.n_gold for s in docs),
            )
            for kind in ("strict", "lenient"):
                part = [s for s in docs if getattr(s, f"{kind}_available")]
                if not part:
                    continue
                tp = sum(getattr(s, f"{kind}_tp") for s in part)
                p_n, g_n = sum(s.n_pred for s in part), sum(s.n_gold for s in part)
                add(f"E2.{kind}.precision", "entry", tp, p_n)
                add(f"E2.{kind}.recall", "entry", tp, g_n)
                add(f"E2.{kind}.f1", "entry", *_f1(tp, p_n, g_n))
                macro = _macro([_f1(getattr(s, f"{kind}_tp"), s.n_pred, s.n_gold) for s in part])
                if macro:
                    add(f"E2.{kind}.f1", "entry", *macro, method="macro")
                add(f"E2.{kind}.documents", "document", len(part), len(docs))
            add(
                "E2.unmatched_entries_without_reason", "entry",
                sum(len(s.unexplained_boundary) for s in docs), sum(s.n_pred for s in docs),
            )  # fmt: skip
            for scope, attr in (("conditional", "fields_cond"), ("end_to_end", "fields_e2e")):
                for name in FIELDS:
                    fc = FieldCounts()
                    for s in docs:
                        if name in getattr(s, attr):
                            fc.add(getattr(s, attr)[name])
                    if fc.gold or fc.predicted:
                        add(f"E4.{scope}.{name}.precision", "field", fc.correct, fc.predicted)
                        add(f"E4.{scope}.{name}.recall", "field", fc.correct, fc.gold)
            add(
                "E7.silent_error_rate",
                "field",
                sum(s.silent_wrong for s in docs),
                sum(s.asserted for s in docs),
            )
            add(
                "E7.silent_errors_without_reason", "field",
                sum(s.unexplained_silent for s in docs), sum(s.silent_wrong for s in docs),
            )  # fmt: skip
            for level in LEVELS:
                total = sum(s.by_level.get(level, [0, 0])[1] for s in docs)
                if total:
                    add(
                        f"E7.accuracy.{level}",
                        "field",
                        sum(s.by_level.get(level, [0, 0])[0] for s in docs),
                        total,
                    )
            for source in ("hyperref-links", "jats-xref", "aux", "generator"):
                e5 = [s for s in docs if s.e5_source == source]
                if not e5:
                    continue
                tp, fp, fn = (sum(getattr(s, f"e5_{k}") for s in e5) for k in ("tp", "fp", "fn"))
                add(f"E5.{source}.precision", "citation", tp, tp + fp)
                add(f"E5.{source}.recall", "citation", tp, tp + fn)
                add(f"E5.{source}.f1", "citation", 2 * tp, 2 * tp + fp + fn)
                add(f"E5.{source}.unresolved", "citation", sum(s.e5_unresolved for s in e5), 0)
        if neg:
            add("negative.no_invented_entries", "document", sum(1 for s in neg if s.n_pred == 0), len(neg))
            add("negative.invented_entries", "entry", sum(s.n_pred for s in neg), 0)
            add("negative.explicit_outcome", "document", sum(s.explicit_outcome for s in neg), len(neg))
    return sorted(rows, key=lambda r: (r["stratum"], r["split"], r["variant"], r["metric"], r["method"]))


# -- running citeproof ----------------------------------------------------------------------------


@dataclass
class RunRecord:
    doc_id: str
    condition: str
    exit_code: int
    wall_ns: list[int]
    cpu_ns: list[int]
    result_hashes: list[str | None]
    report_path: str | None
    stderr_tail: str = ""


def _citeproof_cmd() -> list[str]:
    exe = Path(sys.executable).with_name("citeproof")
    if exe.is_file():
        return [str(exe)]
    found = shutil.which("citeproof")
    if found:
        return [found]
    return [sys.executable, "-m", "citeproof"]


def run_extract(
    pdf: Path,
    out_dir: Path,
    condition: Condition,
    *,
    as_of: str,
    repeat: int = 1,
    warmup: int = 0,
    command: Sequence[str] | None = None,
) -> RunRecord:
    """Run ``citeproof extract`` on ``pdf`` in fresh processes; keep the last report in ``out_dir``.

    Each run gets an empty project folder, an empty home and cache, ``--offline`` and
    ``--no-store``. Wall-clock time (``perf_counter_ns``) and the children's CPU time
    (``RUSAGE_CHILDREN``) are measured around each measured run.
    """
    cmd0 = list(command) if command is not None else _citeproof_cmd()
    out_dir.mkdir(parents=True, exist_ok=True)
    walls: list[int] = []
    cpus: list[int] = []
    hashes: list[str | None] = []
    code = 0
    stderr = ""
    report_path: Path | None = None
    for k in range(warmup + repeat):
        with tempfile.TemporaryDirectory(prefix="cpb-e-") as tmp:
            root = Path(tmp)
            project = root / "project"
            project.mkdir()
            target = project / "document.pdf"
            shutil.copyfile(pdf, target)
            out = root / "out"
            cmd = [
                *cmd0,
                "extract",
                str(target),
                "--format",
                "json",
                "--out",
                str(out),
                "--as-of",
                as_of,
                "--offline",
                "--no-store",
                "--project-root",
                str(project),
                "-q",
            ]
            if condition == "blind":
                cmd += ["--set", "pdf.use_hyperref_anchors=false"]
            env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "HOME": str(root),
                "XDG_CACHE_HOME": str(root / "cache"),
                "XDG_CONFIG_HOME": str(root / "config"),
                "XDG_DATA_HOME": str(root / "data"),
                "LANG": "C.UTF-8",
                "NO_COLOR": "1",
            }
            before = resource.getrusage(resource.RUSAGE_CHILDREN)
            t0 = time.perf_counter_ns()
            proc = subprocess.run(  # noqa: S603 - fixed argv built here, no shell
                cmd, env=env, capture_output=True, timeout=900, check=False, cwd=str(root)
            )
            t1 = time.perf_counter_ns()
            after = resource.getrusage(resource.RUSAGE_CHILDREN)
            code = proc.returncode
            stderr = proc.stderr.decode("utf-8", "replace")[-600:]
            rep = out / "report.json"
            h: str | None = None
            if rep.is_file():
                data = json.loads(rep.read_bytes())
                h = (data.get("manifest") or {}).get("result_hash")
                if k == warmup + repeat - 1:
                    report_path = out_dir / "report.json"
                    shutil.copyfile(rep, report_path)
            if k >= warmup:
                walls.append(t1 - t0)
                cpu = (after.ru_utime + after.ru_stime) - (before.ru_utime + before.ru_stime)
                cpus.append(int(cpu * 1e9))
                hashes.append(h)
    rec = RunRecord(
        doc_id=pdf.stem,
        condition=condition,
        exit_code=code,
        wall_ns=walls,
        cpu_ns=cpus,
        result_hashes=hashes,
        report_path=str(report_path) if report_path else None,
        stderr_tail=stderr,
    )
    (out_dir / "run.json").write_text(
        json.dumps(rec.__dict__, sort_keys=True, indent=1) + "\n", encoding="utf-8"
    )
    return rec


# -- command line ---------------------------------------------------------------------------------


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[4]


def _dump(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, indent=1) + "\n"


@dataclass(frozen=True)
class Job:
    """One document of a run: its id, its PDF and how to derive its gold."""

    doc_id: str
    pdf: Path
    make_gold: Callable[[], DocGold]


def source_jobs(docs: Sequence[DocumentSource], pdfs: Path) -> list[Job]:
    """Jobs for the published and fixture documents of ``sources_e.toml``."""
    root = _repo_root()

    def maker(d: DocumentSource) -> Callable[[], DocGold]:
        return lambda: derive_gold(d, pdfs, root)

    return [Job(d.id, (root / d.pdf_path) if d.pdf_path else pdfs / d.pdf_name, maker(d)) for d in docs]


GENERATED_PREFIX: Final = "gen-"


def _generated_bbl(
    cases_dir: Path, inputs: Mapping[str, str] | None, extraction: GoldExtraction
) -> str | None:
    """The ``.bbl`` compiled into a generated PDF: ``refs.<style>.bbl`` or ``main.bbl``.

    The file must be listed with its SHA-256 among the case inputs and match it; otherwise the
    document has no entry text (fields stay exact, boundaries are then not scored).
    """
    if inputs is None:
        return None
    stem = Path(extraction.document_id).stem
    style = stem.rsplit(".", 1)[1] if "." in stem else None
    for name in ((f"refs.{style}.bbl",) if style else ()) + ("main.bbl",):
        path = cases_dir / extraction.case_id / name
        digest = inputs.get(name)
        if digest is None or not path.is_file():
            continue
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"{extraction.case_id}/{name} does not match its pinned SHA-256")
        return data.decode("utf-8")
    return None


def generated_jobs(gold_jsonl: Path, deposit: Path) -> list[Job]:
    """Jobs for the compiled synthetic documents of the generated corpus.

    ``gold_jsonl`` is the corpus ``gold/extraction.jsonl``; ``deposit`` is the build deposit that
    holds ``pdf/<document>`` and ``deposit-manifest.json``. Every PDF is checked against the
    manifest's SHA-256 before use; a missing or altered file is an error, never skipped. Entry
    texts come from the case ``.bbl`` next to the gold (``cases/<case>/``, pinned in
    ``gold/cases.jsonl``).
    """
    from citeproof_bench.gold import GoldExtraction

    manifest = json.loads((deposit / "deposit-manifest.json").read_bytes())
    files: Mapping[str, str] = manifest["files"]
    cases_file = gold_jsonl.parent / "cases.jsonl"
    cases: dict[str, Mapping[str, str]] = {}
    if cases_file.is_file():
        for row in cases_file.read_text(encoding="utf-8").splitlines():
            if row.strip():
                case = json.loads(row)
                cases[case["case_id"]] = case["inputs"]
    jobs: list[Job] = []
    for line in gold_jsonl.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        extraction = GoldExtraction.model_validate_json(line)
        rel = f"pdf/{extraction.document_id}"
        pdf = deposit / rel
        expected = files.get(rel)
        if expected is None:
            raise ValueError(f"{rel} is not listed in the deposit manifest")
        if not pdf.is_file() or hashlib.sha256(pdf.read_bytes()).hexdigest() != expected:
            raise ValueError(f"{rel} is missing or does not match its pinned SHA-256")
        doc_id = GENERATED_PREFIX + Path(extraction.document_id).stem
        bbl = _generated_bbl(gold_jsonl.parent.parent / "cases", cases.get(extraction.case_id), extraction)

        def maker(e: GoldExtraction, path: Path, ident: str, text: str | None) -> Callable[[], DocGold]:
            def make() -> DocGold:
                gold = gold_from_generator(e, path, group="generated", bbl=text)
                return gold.model_copy(update={"doc_id": ident})

            return make

        jobs.append(Job(doc_id, pdf, maker(extraction, pdf, doc_id, bbl)))
    jobs.sort(key=lambda j: j.doc_id)
    return jobs


def _cmd_gold(jobs: Sequence[Job], out: Path) -> dict[str, DocGold]:
    gold_dir = out / "gold"
    gold_dir.mkdir(parents=True, exist_ok=True)
    golds: dict[str, DocGold] = {}
    for j in jobs:
        g = j.make_gold()
        golds[j.doc_id] = g
        (gold_dir / f"{j.doc_id}.json").write_text(_dump(g.model_dump(mode="json")), encoding="utf-8")
        print(
            f"gold {j.doc_id:30} {g.entries_source:34} entries {len(g.entries):3}"
            f" anchors_valid {g.anchors_valid}"
        )
    return golds


def _cmd_run(jobs: Sequence[Job], out: Path, as_of: str, repeat: int, warmup: int) -> None:
    for j in jobs:
        for cond in CONDITIONS:
            # Run time follows EVALUATION.md section 6.12 for the default (assisted) condition.
            rep, warm = (repeat, warmup) if cond == "assisted" else (1, 0)
            rec = run_extract(
                j.pdf, out / "runs" / cond / j.doc_id, cond, as_of=as_of, repeat=rep, warmup=warm
            )
            med = sorted(rec.wall_ns)[len(rec.wall_ns) // 2] / 1e9 if rec.wall_ns else 0.0
            distinct = len(set(rec.result_hashes))
            print(f"run {j.doc_id:30} {cond:8} exit {rec.exit_code} median {med:.2f}s hashes {distinct}")


#: Post-hoc corrections of the derived extraction gold (one JSON object per line).
EXTRACTION_ADJUDICATION_DIR: Final = (
    Path(__file__).resolve().parents[3] / "data" / "adjudications" / "extraction"
)


def load_extraction_adjudications(directory: Path = EXTRACTION_ADJUDICATION_DIR) -> list[dict[str, Any]]:
    """Every entry of every ``*.jsonl`` log in ``directory`` (file order, then line order)."""
    out: list[dict[str, Any]] = []
    if directory.is_dir():
        for path in sorted(directory.glob("*.jsonl")):
            out += [
                json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
            ]
    return out


def _gold_value(value: Any) -> Any:
    return list(value) if isinstance(value, tuple) else value


def apply_extraction_adjudications(
    gold: DocGold, entries: Iterable[Mapping[str, Any]]
) -> tuple[DocGold, int, int]:
    """Apply the entries of ``gold.doc_id`` to its fields (``field = "text"``: the entry's gold
    text; ``field = "citations"``: a printed citation missing from the citation gold, see
    :func:`_add_citation`): ``(gold_index, field)`` gets ``value``
    (``None``: the field is not scored) when its current value equals ``previous``; an entry
    whose value no longer matches is stale. Returns the gold, applied and stale counts."""
    entries_by_index = {e.index: e for e in gold.entries}
    applied = stale = 0
    for a in entries:
        if a["doc_id"] != gold.doc_id:
            continue
        name = str(a["field"])
        if name == "citations":
            gold, ok = _add_citation(gold, a)
            applied += ok
            stale += not ok
            continue
        entry = entries_by_index.get(int(a["gold_index"]))
        if name == "text":
            # the entry's gold text (the lenient alignment compares it with the extracted entry)
            if entry is None or entry.text != a["previous"]:
                stale += 1
                continue
            entries_by_index[entry.index] = entry.model_copy(update={"text": a["value"]})
            applied += 1
            continue
        if entry is None or name not in GoldFields.model_fields:
            stale += 1
            continue
        if _gold_value(getattr(entry.fields, name)) != a["previous"]:
            stale += 1
            continue
        value = a["value"]
        if isinstance(value, list):
            value = tuple(value)
        entry = entry.model_copy(update={"fields": entry.fields.model_copy(update={name: value})})
        entries_by_index[entry.index] = entry
        applied += 1
    new = gold.model_copy(update={"entries": tuple(entries_by_index[e.index] for e in gold.entries)})
    return new, applied, stale


def _add_citation(gold: DocGold, a: Mapping[str, Any]) -> tuple[DocGold, bool]:
    """``field = "citations"``: one printed citation of gold entry ``gold_index`` (on ``page``,
    or ``None`` for a gold without pages) that the citation gold of ``source`` misses. Applies
    when the gold holds exactly ``previous`` such instances."""
    index, page, source = int(a["gold_index"]), a.get("page"), str(a["source"])
    if source == "hyperref-links":
        name, cits = "link_citations", gold.link_citations
    elif source == gold.source_citation_kind:
        name, cits = "source_citations", gold.source_citations
    else:
        return gold, False
    if not any(e.index == index for e in gold.entries):
        return gold, False
    have = sum(1 for c in cits if c.index == index and (page is None or c.page == page))
    if have != int(a["previous"]):
        return gold, False
    added = (*cits, GoldCitation(page=page, index=index))
    return gold.model_copy(update={name: added}), True


def _load_gold(out: Path, doc_id: str, *, adjudicate: bool = True) -> DocGold:
    gold = DocGold.model_validate_json((out / "gold" / f"{doc_id}.json").read_bytes())
    if adjudicate:
        gold, _applied, _stale = apply_extraction_adjudications(gold, load_extraction_adjudications())
    return gold


def _cmd_score(doc_ids: Sequence[str], out: Path) -> list[DocScore]:
    scores: list[DocScore] = []
    runtime: list[dict[str, Any]] = []
    for doc_id in doc_ids:
        gold = _load_gold(out, doc_id)
        for cond in CONDITIONS:
            run_dir = out / "runs" / cond / doc_id
            run = json.loads((run_dir / "run.json").read_bytes())
            report = (
                json.loads((run_dir / "report.json").read_bytes())
                if (run_dir / "report.json").is_file()
                else None
            )
            pred = parse_prediction(report, int(run["exit_code"]))
            s = score_document(gold, pred, cond)
            scores.append(s)
            runtime.append(
                {
                    "doc_id": doc_id,
                    "condition": cond,
                    "wall_ns": run["wall_ns"],
                    "cpu_ns": run["cpu_ns"],
                    "result_hashes_distinct": len(set(run["result_hashes"])),
                }
            )
    rows = aggregate(scores)
    (out / "scores.json").write_text(_dump([s.to_json() for s in scores]), encoding="utf-8")
    (out / "metrics.json").write_text(_dump(rows), encoding="utf-8")
    with (out / "metrics.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        cols = [
            "suite",
            "split",
            "stratum",
            "variant",
            "metric",
            "unit",
            "numerator",
            "denominator",
            "value",
            "method",
        ]
        w.writerow(cols)
        for r in rows:
            w.writerow(["" if r[c] is None else r[c] for c in cols])
    (out / "volatile-runtime.json").write_text(_dump(runtime), encoding="utf-8")
    golds = {doc_id: _load_gold(out, doc_id) for doc_id in doc_ids}
    (out / "summary.md").write_text(summary_markdown(rows, scores, runtime, golds), encoding="utf-8")
    return scores


HEADLINE_METRICS: Final[tuple[str, ...]] = (
    "E1.count_exact",
    "E1.entries_predicted_over_gold",
    "E2.strict.f1",
    "E2.lenient.f1",
    "E2.unmatched_entries_without_reason",
    "E4.conditional.title.precision",
    "E4.conditional.title.recall",
    "E4.conditional.authors.precision",
    "E4.conditional.authors.recall",
    "E4.conditional.year.precision",
    "E4.conditional.year.recall",
    "E4.end_to_end.title.recall",
    "E5.hyperref-links.precision",
    "E5.hyperref-links.recall",
    "E5.jats-xref.precision",
    "E5.jats-xref.recall",
    "E5.aux.precision",
    "E5.aux.recall",
    "E5.generator.precision",
    "E5.generator.recall",
    "E7.silent_error_rate",
    "E7.silent_errors_without_reason",
    "negative.no_invented_entries",
    "negative.explicit_outcome",
)


def _cell(row: Mapping[str, Any] | None) -> str:
    if row is None:
        return "-"
    value = row["value"] if row["value"] is not None else "n/a"
    return f"{row['numerator']}/{row['denominator']} = {value}"


def _percentile(values: Sequence[int], pct: int) -> int:
    """Nearest-rank percentile of integer nanoseconds (deterministic, no interpolation)."""
    ordered = sorted(values)
    rank = max(1, -(-pct * len(ordered) // 100))
    return ordered[rank - 1]


def summary_markdown(
    rows: Sequence[Mapping[str, Any]],
    scores: Sequence[DocScore],
    runtime: Sequence[Mapping[str, Any]],
    golds: Mapping[str, DocGold],
) -> str:
    """The human summary of one suite E scoring (every number with its numerator and denominator)."""
    lines = ["# Suite E: PDF extraction", ""]
    index = {(r["stratum"], r["split"], r["variant"], r["metric"], r["method"]): r for r in rows}
    strata = sorted({r["stratum"] for r in rows})
    for split in ("all", "test"):
        for cond in CONDITIONS:
            lines += [f"## {cond}, split {split}", "", "| metric | " + " | ".join(strata) + " |"]
            lines.append("|---|" + "---|" * len(strata))
            for metric in HEADLINE_METRICS:
                cells = [_cell(index.get((st, split, cond, metric, "micro"))) for st in strata]
                if any(c != "-" for c in cells):
                    lines.append(f"| {metric} | " + " | ".join(cells) + " |")
            lines.append("")
    lines += ["## Documents", ""]
    lines.append(
        "| document | group | split | pages | gold | anchors | gold entries | condition | predicted | "
        "strict | lenient | E5 tp/fp/fn | silent | exit |"
    )
    lines.append("|---|---|---|---:|---|---|---:|---|---:|---:|---:|---|---:|---:|")
    for s in sorted(scores, key=lambda x: (x.doc_id, x.condition)):
        g = golds.get(s.doc_id)
        lines.append(
            f"| {s.doc_id} | {s.group} | {s.split} | {len(g.pages) if g else '-'} | "
            f"{g.entries_source if g else '-'} | {'yes' if g and g.anchors_valid else 'no'} | {s.n_gold} | "
            f"{s.condition} | {s.n_pred} | {s.strict_tp if s.strict_available else '-'} | "
            f"{s.lenient_tp if s.lenient_available else '-'} | "
            f"{f'{s.e5_tp}/{s.e5_fp}/{s.e5_fn} ({s.e5_source})' if s.e5_source else '-'} | "
            f"{s.silent_wrong}/{s.asserted} | {s.exit_code} |"
        )
    lines += ["", "## Run time (volatile)", ""]
    lines.append(
        "Wall-clock seconds of `citeproof extract` per PDF (one warm-up run, then the measured runs)."
    )
    lines.append("")
    lines.append(
        "| document | condition | runs | median s | p95 s | median s per page | distinct result hashes |"
    )
    lines.append("|---|---|---:|---:|---:|---:|---:|")
    medians: dict[str, list[int]] = {c: [] for c in CONDITIONS}
    for r in sorted(runtime, key=lambda x: (x["doc_id"], x["condition"])):
        walls = list(r["wall_ns"])
        if not walls:
            continue
        med = _percentile(walls, 50)
        medians[r["condition"]].append(med)
        g = golds.get(r["doc_id"])
        pages = len(g.pages) if g and g.pages else 0
        per_page = f"{med / 1e9 / pages:.3f}" if pages else "-"
        lines.append(
            f"| {r['doc_id']} | {r['condition']} | {len(walls)} | {med / 1e9:.2f} | "
            f"{_percentile(walls, 95) / 1e9:.2f} | {per_page} | {r['result_hashes_distinct']} |"
        )
    lines.append("")
    for label, meds in sorted(medians.items()):
        if meds:
            lines.append(
                f"- {label}: median over documents {_percentile(meds, 50) / 1e9:.2f} s, "
                f"p95 over documents {_percentile(meds, 95) / 1e9:.2f} s ({len(meds)} documents)"
            )
    lines += ["", "## Silent errors (wrong values reported at exact or high confidence)", ""]
    lines.append("| document | condition | entry | field | predicted | gold | gold method | reasons |")
    lines.append("|---|---|---:|---|---|---|---|---|")
    for s in sorted(scores, key=lambda x: (x.doc_id, x.condition)):
        for e in s.silent_errors:
            reasons = ", ".join(sorted(set(e["entry_reasons"]) | set(e["field_reasons"]))) or "none"
            pv = str(e["predicted"]).replace("|", "/")
            gv = str(e["gold"]).replace("|", "/")
            lines.append(
                f"| {s.doc_id} | {s.condition} | {e['ordinal']} | {e['field']} | {pv} | {gv} | "
                f"{e['gold_method']} | {reasons} |"
            )
    missing = sorted({s.doc_id: s for s in scores if s.notes}.items())
    if missing:
        lines += ["", "## Documents without gold", ""]
        lines += [f"- {doc_id}: {'; '.join(s.notes)}" for doc_id, s in missing]
    return "\n".join(lines) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m citeproof_bench.score.extraction", description=__doc__.split("\n")[0]
    )
    parser.add_argument("step", choices=("gold", "run", "score", "all"))
    parser.add_argument("--sources", type=Path, default=DEFAULT_SOURCES)
    parser.add_argument("--pdfs", type=Path, default=Path("."), help="folder filled by 'fetch oa-pdfs'")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--only", action="append", default=[])
    parser.add_argument("--as-of", default="2026-12-15")
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument(
        "--generated-gold", type=Path, help="gold/extraction.jsonl of a generated corpus (adds its PDFs)"
    )
    parser.add_argument("--generated-deposit", type=Path, help="build deposit holding the generated PDFs")
    parser.add_argument("--no-sources", action="store_true", help="leave out the documents of --sources")
    args = parser.parse_args(argv)
    if (args.generated_gold is None) != (args.generated_deposit is None):
        parser.error("--generated-gold and --generated-deposit go together")
    jobs: list[Job] = [] if args.no_sources else source_jobs(load_sources(args.sources), args.pdfs)
    if args.generated_gold is not None:
        jobs += generated_jobs(args.generated_gold, args.generated_deposit)
    if args.only:
        jobs = [j for j in jobs if j.doc_id in args.only]
    args.out.mkdir(parents=True, exist_ok=True)
    if args.step in ("gold", "all"):
        _cmd_gold(jobs, args.out)
    if args.step in ("run", "all"):
        _cmd_run(jobs, args.out, args.as_of, args.repeat, args.warmup)
    if args.step in ("score", "all"):
        _cmd_score([j.doc_id for j in jobs], args.out)
    return 0


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        raise SystemExit(main())
