"""Measure the plain-text reference-list reader on rendered lists (development split only).

Usage::

    python -m citeproof_bench.devtools.paste_measure [--mla PATH] [--size N] [--lists N]

What it does, deterministically (no randomness, no network):

1. **Records.** The entries of the ``refs.bib`` files of the corpus-v1 cases whose id names the
   development split (``*-dev*``) under ``bench/data/corpus/cases``, with a title, an author and
   a year, de-duplicated by (title, DOI) and ordered by the SHA-256 of their key. Given names are
   taken from the v1 genuine pools (``bench/data/pools/genuine``) when the DOI and every family
   name agree. Nothing of the held-out corpus is read.
2. **Renderings.** Each list of ``--size`` records is rendered with citeproc-py and the CSL
   styles packaged with CiteProof (APA 7, IEEE, Harvard, Chicago author-date and
   notes-bibliography, Vancouver, ACM, Springer, Elsevier Harvard; MLA 9 when ``--mla`` names a
   CSL file).
3. **Pastes.** Every list is pasted in these variants: ``base`` (one reference per line, printed
   labels kept), ``blank`` (a blank line between references), ``relabel-bracket`` (``[n] ``),
   ``relabel-dot-tab`` (``n.<TAB>``), ``wrapped`` (hard-wrapped at 88 characters),
   ``wrapped-indent`` (continuation lines indented), ``nodoi`` (DOIs removed) and ``cutdoi``
   (``[n]`` labels, each DOI broken across two lines after its first dot past the prefix),
   ``nolabel`` and ``nolabel-wrapped`` (printed numbers removed, one per line or hard-wrapped:
   tracked for the numbered styles, not an acceptance target).
4. **Reading.** :func:`citeproof.formats.reflist.read_reference_list` reads every paste; the
   gold reference boundaries are the rendered lines.

The table printed at the end is the paste-reading acceptance table: segmentation exact match,
merged entries that reached tier ``readable`` (must be 0), the tier shares, core correctness
(title, first author, year) of readable entries and readable entries with a wrong core field,
DOI reading, Vancouver core correctness and the style detected for APA pasted with ``n.<TAB>``
labels. The first author is correct when its family name matches, also with a name particle
read into the family (``den Dikken`` for ``Dikken``: the same person); a DOI counts as printed
only when it is syntactically valid (``10.<digits>/...``). citeproc-py must be installed
(``pip install citeproc-py``).

Label handling of numbered lists, measured on this harness (250 records, 10 styles,
base / ``[n]`` / ``n.<TAB>`` pastes) and recorded here: (a) detect without labels; (b) detect
with the labels as printed; (c) detect without labels and with the printed labels, keep the
labeled reading unless an author-year style wins by one point per reference; (d) as (c), but
the labeled reading is also tried with the labels rewritten as ``[n]`` and ``n.`` and the
best-scoring form is kept. (a) reads Vancouver at 67.6% core correct and IEEE as an
author-year list (nothing readable); (b) reads every author-date style pasted with ``[n]`` or
``n.<TAB>`` as a numeric style (APA ``n.<TAB>`` as lncs) and leaves nothing readable for most;
(c) leaves IEEE pasted with ``n.<TAB>`` with no detected style (0% readable) and Vancouver
with ``[n]`` at 67.6%; (d) matches or beats (c) in every cell (IEEE ``n.<TAB>`` 77.6%
readable, Vancouver ``[n]`` 78.4% core correct, APA ``n.<TAB>`` read as APA). Chosen: (d).
"""

from __future__ import annotations

import argparse
import glob
import hashlib
import json
import re
import sys
import unicodedata
import warnings
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from citeproof.adapters.data import read_bytes
from citeproof.core.refparse.join import DEFAULT_WORDLIST, WordList
from citeproof.core.verdict.policy import identity_fields_high
from citeproof.formats.reflist import ReflistEntry, read_reference_list
from citeproof.formats.reflist.records import text_records
from citeproof.model.enums import ReadTier

__all__ = ["VARIANTS", "build_records", "main", "measure", "render_lists"]

_REPO: Final = Path(__file__).resolve().parents[4]
BENCH_DATA: Final = _REPO / "bench" / "data"
CSL_DIR: Final = _REPO / "src" / "citeproof" / "data" / "csl" / "styles"
STYLES: Final[dict[str, str]] = {
    "apa7": "apa.csl",
    "ieee": "ieee.csl",
    "harvard": "harvard-cite-them-right.csl",
    "chicago-ad": "chicago-author-date.csl",
    "chicago-nb": "chicago-notes-bibliography.csl",
    "vancouver": "nlm-citation-sequence.csl",
    "acm": "association-for-computing-machinery.csl",
    "springer": "springer-basic-brackets.csl",
    "elsevier-harv": "elsevier-harvard.csl",
}
VARIANTS: Final = (
    "base",
    "blank",
    "relabel-bracket",
    "relabel-dot-tab",
    "wrapped",
    "wrapped-indent",
    "nodoi",
    "cutdoi",
    "nolabel",
    "nolabel-wrapped",
)
_SEGMENT_VARIANTS: Final = (
    "base",
    "blank",
    "relabel-bracket",
    "relabel-dot-tab",
    "wrapped",
    "wrapped-indent",
    "nolabel",
    "nolabel-wrapped",
)
_US_QUOTES: Final = frozenset({"ieee", "mla9", "chicago-ad", "chicago-nb", "acm"})
_LABEL_RE: Final = re.compile(r"^(\[\d+\]|\d+\.)\s*")
_DOI_ANY: Final = re.compile(
    r"(?:https?://(?:dx\.)?doi\.org/|doi:\s?|DOI:\s?)(10\.\d{4,9}/[^\s]+?)(?=[.,;]?(?:\s|$))"
)
#: A syntactically valid DOI (a placeholder such as ``10.xxxx/xxxxx`` in the data is no DOI).
_DOI_SYNTAX: Final = re.compile(r"^10\.[0-9]{4,9}/\S+$")
_FIELD_RE: Final = re.compile(r"^\s+(\w+) = \{(.*)\},?\s*$")
_BIB_TYPES: Final = {
    "article": "article-journal",
    "inproceedings": "paper-conference",
    "misc": "article",
    "book": "book",
    "incollection": "chapter",
    "phdthesis": "thesis",
    "techreport": "report",
}


# -- records ---------------------------------------------------------------------------------------


def _parse_bib(text: str) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for block in re.split(r"\n(?=@)", text):
        m = re.match(r"@(\w+)\{([^,]+),", block)
        if not m:
            continue
        rec = {"type": m.group(1).lower(), "key": m.group(2)}
        for line in block.splitlines()[1:]:
            fm = _FIELD_RE.match(line)
            if fm:
                rec[fm.group(1).lower()] = fm.group(2).replace("{", "").replace("}", "")
        out.append(rec)
    return out


def _names(text: str) -> list[dict[str, str]]:
    names: list[dict[str, str]] = []
    for part in re.split(r"\s+and\s+", text):
        part = part.strip()
        if part == "others":
            continue
        if "," in part:
            family, _, given = part.partition(",")
            names.append({"family": family.strip(), "given": given.strip()})
        else:
            names.append({"literal": part})
    return names


def _dev_case(path: str) -> bool:
    return "-dev" in Path(path).parent.name


def build_records(limit: int) -> list[dict[str, Any]]:
    """CSL-JSON items with their gold fields, from the development cases (module docstring)."""
    pools: dict[str, dict[str, Any]] = {}
    for f in sorted(glob.glob(str(BENCH_DATA / "pools" / "genuine" / "*.jsonl"))):
        with open(f, encoding="utf-8") as fh:
            for line in fh:
                r = json.loads(line)
                doi = (r["fields"].get("doi") or "").lower()
                if doi:
                    pools[doi] = r["fields"]
    seen: set[tuple[str, str]] = set()
    bibs: list[dict[str, str]] = []
    for f in sorted(glob.glob(str(BENCH_DATA / "corpus" / "cases" / "*" / "refs.bib"))):
        if not _dev_case(f):
            continue
        for b in _parse_bib(Path(f).read_text(encoding="utf-8")):
            if not b.get("title") or not b.get("author") or not b.get("year") or b["type"] not in _BIB_TYPES:
                continue
            sig = (b["title"].lower(), b.get("doi", "").lower())
            if sig in seen:
                continue
            seen.add(sig)
            bibs.append(b)
    bibs.sort(key=lambda r: hashlib.sha256(r["key"].encode()).hexdigest())
    items: list[dict[str, Any]] = []
    for i, b in enumerate(bibs[:limit]):
        authors = _names(b["author"])
        doi = b.get("doi", "")
        pf = pools.get(doi.lower()) if doi else None
        if pf and len(pf.get("authors") or []) == len(authors):
            full = [{"family": a["family"], "given": a["given"]} for a in pf["authors"]]
            if all(x.get("family") == y.get("family") for x, y in zip(full, authors, strict=True)):
                authors = full
        csl: dict[str, Any] = {
            "id": f"r{i:04d}",
            "type": _BIB_TYPES[b["type"]],
            "title": b["title"],
            "author": authors,
            "issued": {"date-parts": [[int(b["year"][:4])]]},
        }
        container = b.get("journal") or b.get("booktitle")
        if b["type"] == "misc" and b.get("archiveprefix", "").lower() == "arxiv":
            csl["container-title"] = "arXiv"
            csl["number"] = f"arXiv:{b.get('eprint', '')}"
        if container:
            csl["container-title"] = container
        for src, dst in (
            ("volume", "volume"),
            ("number", "issue"),
            ("pages", "page"),
            ("publisher", "publisher"),
            ("doi", "DOI"),
            ("address", "publisher-place"),
        ):
            if b.get(src):
                csl[dst] = b[src]
        if b["type"] == "phdthesis":
            csl["publisher"] = b.get("school", "")
        if b["type"] == "techreport":
            csl["publisher"] = b.get("institution", "")
        gold = {
            "title": b["title"],
            "year": b["year"][:4],
            "families": [a.get("family") or a.get("literal") or "" for a in authors],
            "doi": doi,
        }
        items.append({"csl": csl, "gold": gold})
    return items


# -- rendering -------------------------------------------------------------------------------------


def _fold(text: str | None) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^0-9a-z]+", "", text.casefold())


def _render(style_path: Path, items: Sequence[dict[str, Any]]) -> list[tuple[str, str]]:
    from citeproc import (  # type: ignore[import-untyped]
        Citation,
        CitationItem,
        CitationStylesBibliography,
        CitationStylesStyle,
        formatter,
    )
    from citeproc.source.json import CiteProcJSON  # type: ignore[import-untyped]

    style = CitationStylesStyle(str(style_path), locale="en-US", validate=False)
    bib = CitationStylesBibliography(style, CiteProcJSON(list(items)), formatter.plain)
    cites = [Citation([CitationItem(i["id"])]) for i in items]
    for c in cites:
        bib.register(c)
    for c in cites:
        bib.cite(c, lambda item: None)
    bib.sort()
    entries = [str(e) for e in bib.bibliography()]
    keys = [str(k) for k in bib.keys]
    if len(entries) == len(keys):
        return list(zip(keys, entries, strict=True))
    titles = {i["id"]: _fold(i["title"])[:40] for i in items}
    out: list[tuple[str, str]] = []
    used: set[str] = set()
    for e in entries:
        fe = _fold(e)
        k = next((k for k in keys if k not in used and titles[k] and titles[k] in fe), None)
        if k is not None:
            used.add(k)
            out.append((k, e))
    return out


def render_lists(
    records: Sequence[dict[str, Any]], size: int, mla: Path | None
) -> dict[str, list[list[tuple[str, str]]]]:
    """Per style, the rendered lists of ``size`` records: ``(record id, rendered text)``."""
    paths = {name: CSL_DIR / file for name, file in STYLES.items()}
    if mla is not None:
        paths = {"mla9": mla, **paths}
    out: dict[str, list[list[tuple[str, str]]]] = {}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        for name in sorted(paths):
            lists: list[list[tuple[str, str]]] = []
            for start in range(0, len(records), size):
                chunk = [r["csl"] for r in records[start : start + size]]
                try:
                    lists.append(_render(paths[name], chunk))
                except Exception as exc:  # citeproc-py fails on some style constructs
                    print(
                        f"{name}: list {start // size} not rendered ({type(exc).__name__})", file=sys.stderr
                    )
            out[name] = lists
    return out


# -- pastes ----------------------------------------------------------------------------------------


def _clean(style: str, text: str) -> tuple[str | None, str]:
    text = " ".join(text.split())
    m = _LABEL_RE.match(text)
    label = None
    if m:
        label, text = m.group(1), text[m.end() :]
    if style in _US_QUOTES:
        text = re.sub(r"([\u201d\u2019])([.,])", r"\2\1", text)
    return label, text


def _strip_doi(text: str) -> str:
    text = _DOI_ANY.sub("", text)
    text = re.sub(r"[,;]\s*\.?\s*$", ".", text.strip())
    text = re.sub(r"\s+([.,])", r"\1", text)
    return re.sub(r"\.\.$", ".", text).strip()


def _wrap(text: str, width: int) -> list[str]:
    lines: list[str] = []
    cur = ""
    for w in text.split(" "):
        cand = f"{cur} {w}" if cur else w
        if len(cand) <= width or not cur:
            cur = cand
            continue
        lines.append(cur)
        cur = w
    if cur:
        lines.append(cur)
    return lines


def _cut_doi(text: str) -> tuple[list[str], bool]:
    """``text`` broken inside its DOI after the first dot past the prefix (a line break of a
    typeset DOI), and whether a DOI was cut."""
    m = _DOI_ANY.search(text)
    if m is None:
        return [text], False
    doi_start = m.start(1)
    slash = text.find("/", doi_start)
    dot = text.find(".", slash)
    if slash < 0 or dot < 0 or dot >= m.end(1) - 1:
        return [text], False
    return [text[: dot + 1], text[dot + 1 :]], True


@dataclass(frozen=True)
class Paste:
    text: str
    spans: tuple[tuple[int, int], ...]  # gold (first line, last line), 1-based
    golds: tuple[dict[str, Any], ...]
    cut: tuple[bool, ...]


def build_paste(style: str, variant: str, entries: Sequence[tuple[str | None, str, dict[str, Any]]]) -> Paste:
    lines: list[str] = []
    spans: list[tuple[int, int]] = []
    golds: list[dict[str, Any]] = []
    cuts: list[bool] = []
    for n, (label, text, gold) in enumerate(entries, 1):
        g = dict(gold)
        t = text
        if variant == "nodoi":
            t = _strip_doi(t)
            g["doi"] = ""
        if variant in ("relabel-bracket", "cutdoi"):
            prefix = f"[{n}] "
        elif variant == "relabel-dot-tab":
            prefix = f"{n}.\t"
        elif variant.startswith("nolabel"):
            prefix = ""
        else:
            prefix = f"{label} " if label else ""
        full = prefix + t
        cut = False
        if variant in ("wrapped", "wrapped-indent", "nolabel-wrapped"):
            phys = _wrap(full, 88)
            if variant == "wrapped-indent":
                phys = [phys[0], *("    " + p for p in phys[1:])]
        elif variant == "cutdoi":
            phys, cut = _cut_doi(full)
        else:
            phys = [full]
        first = len(lines) + 1
        lines.extend(phys)
        spans.append((first, len(lines)))
        if variant == "blank":
            lines.append("")
        golds.append(g)
        cuts.append(cut)
    return Paste("\n".join(lines) + "\n", tuple(spans), tuple(golds), tuple(cuts))


# -- scoring ---------------------------------------------------------------------------------------


def _family_ok(entry: ReflistEntry, gold: dict[str, Any]) -> bool:
    authors = entry.parsed.authors
    if authors is None or not authors.persons or not gold["families"]:
        return False
    p = authors.persons[0].person
    got = _fold(" ".join(x for x in (p.von, p.family, p.literal) if x))
    want = gold["families"][0]
    if got == _fold(want):
        return True
    if p.von and _fold(p.family) == _fold(want):
        return True  # "de Figueiredo" for "Figueiredo": the same person, the particle kept
    toks = want.split()
    if len(toks) > 1 and _fold(p.family) == _fold(toks[-1]):
        everything = _fold(" ".join(x for x in (p.given, p.von, p.family) if x))
        return all(_fold(t) in everything for t in toks)
    return False


def core_ok(entry: ReflistEntry, gold: dict[str, Any]) -> bool:
    """Title, first author and year all read correctly."""
    return (
        _fold(entry.parsed.value("title")) == _fold(gold["title"])
        and (entry.parsed.value("year") or "")[:4] == gold["year"]
        and _family_ok(entry, gold)
    )


@dataclass
class Cell:
    counts: Counter[str] = field(default_factory=Counter)
    detected: Counter[str] = field(default_factory=Counter)


def _words() -> WordList:
    return WordList.from_bytes(read_bytes(DEFAULT_WORDLIST), DEFAULT_WORDLIST)


def measure(
    rendered: dict[str, list[list[tuple[str, str]]]], gold_by_id: dict[str, dict[str, Any]]
) -> dict[str, Cell]:
    """Counts per ``style|variant`` (module docstring)."""
    words = _words()
    out: dict[str, Cell] = {}
    for style in sorted(rendered):
        for variant in VARIANTS:
            cell = Cell()
            c = cell.counts
            for lst in rendered[style]:
                if not lst:
                    continue
                entries = []
                for key, raw in lst:
                    label, text = _clean(style, raw)
                    entries.append((label, text, gold_by_id[key]))
                paste = build_paste(style, variant, entries)
                reading = read_reference_list(paste.text, words=words)
                cell.detected[reading.style or "-"] += 1
                records = text_records(reading, "0" * 64, "refs.txt")
                gold_at = {span: i for i, span in enumerate(paste.spans)}
                c["gold"] += len(paste.spans)
                c["pred"] += len(reading.entries)
                for entry, record in zip(reading.entries, records, strict=True):
                    span = (entry.line, entry.end_line)
                    covered = [
                        i for i, (a, b) in enumerate(paste.spans) if a >= entry.line and b <= entry.end_line
                    ]
                    c[f"tier:{entry.tier.value}"] += 1
                    if len(covered) >= 2 and entry.tier is ReadTier.READABLE:
                        c["merged_readable"] += 1
                    if span not in gold_at:
                        continue
                    c["exact"] += 1
                    gold = paste.golds[gold_at[span]]
                    ok = core_ok(entry, gold)
                    c["core_ok_all"] += ok
                    if entry.tier is ReadTier.READABLE:
                        c["readable_exact"] += 1
                        c["readable_core_ok"] += ok
                        c["readable_core_wrong"] += not ok
                        if identity_fields_high(record):
                            c["accusable"] += 1
                            c["accusable_core_wrong"] += not ok
                    doi = (entry.parsed.value("doi") or "").lower().rstrip(".")
                    want = gold["doi"].lower()
                    printed = _DOI_SYNTAX.match(want) is not None and _fold(want) in _fold(entry.raw_text)
                    if printed:
                        c["doi_printed"] += 1
                        c["doi_read"] += doi == want
                    elif doi and not want:
                        c["doi_spurious"] += 1
                    if paste.cut[gold_at[span]] and printed:
                        c["doi_cut"] += 1
                        f = entry.parsed.field("doi")
                        c["doi_cut_alternatives"] += bool(f is not None and f.uncertainty.alternatives)
            out[f"{style}|{variant}"] = cell
    return out


# -- report ----------------------------------------------------------------------------------------


def _pct(a: int, n: int) -> str:
    return "-" if not n else f"{100 * a / n:.1f}"


def table(cells: dict[str, Cell], styles: Iterable[str]) -> str:
    """The paste-reading acceptance table (markdown)."""
    rows = [
        "| style | seg exact % (base/blank/[n]/n.TAB/wrap/wrap-ind/nolabel/nolabel-wrap) | "
        "merged readable | readable % | identifier only % | unreadable % | core ok among readable % | "
        "readable core wrong % | "
        "accusable % | accusable core wrong % | DOI read | spurious DOI (nodoi) |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    total: Counter[str] = Counter()
    for s in styles:
        seg = "/".join(
            _pct(cells[f"{s}|{v}"].counts["exact"], cells[f"{s}|{v}"].counts["gold"])
            for v in _SEGMENT_VARIANTS
        )
        merged = sum(cells[f"{s}|{v}"].counts["merged_readable"] for v in VARIANTS)
        b = cells[f"{s}|base"].counts
        n = b["pred"]
        total.update(b)
        total["merged_all"] += merged
        rows.append(
            f"| {s} | {seg} | {merged} | {_pct(b['tier:readable'], n)} | "
            f"{_pct(b['tier:identifier_only'], n)} | "
            f"{_pct(b['tier:unreadable'], n)} | {_pct(b['readable_core_ok'], b['readable_exact'])} | "
            f"{_pct(b['readable_core_wrong'], b['readable_exact'])} | {_pct(b['accusable'], n)} | "
            f"{_pct(b['accusable_core_wrong'], b['accusable'])} | {b['doi_read']}/{b['doi_printed']} | "
            f"{cells[f'{s}|nodoi'].counts['doi_spurious']} |"
        )
    n = total["pred"]
    rows.append(
        f"| **all** | | {total['merged_all']} | {_pct(total['tier:readable'], n)} | "
        f"{_pct(total['tier:identifier_only'], n)} | {_pct(total['tier:unreadable'], n)} | "
        f"{_pct(total['readable_core_ok'], total['readable_exact'])} | "
        f"{_pct(total['readable_core_wrong'], total['readable_exact'])} | {_pct(total['accusable'], n)} | "
        f"{_pct(total['accusable_core_wrong'], total['accusable'])} | "
        f"{total['doi_read']}/{total['doi_printed']} | |"
    )
    lines = ["\n".join(rows), ""]
    if "vancouver|base" in cells:
        v = cells["vancouver|base"].counts
        lines.append(f"Vancouver (numbered) core correct, all entries: {_pct(v['core_ok_all'], v['exact'])}%")
    if "apa7|relabel-dot-tab" in cells:
        det = cells["apa7|relabel-dot-tab"].detected
        lines.append(
            f"APA pasted with n.<TAB> labels, style detected: {dict(sorted(det.items()))} "
            f"(lncs: {det.get('lncs', 0)})"
        )
    cut = Counter[str]()
    for s in styles:
        cut.update(cells[f"{s}|cutdoi"].counts)
    lines.append(
        f"Line-cut DOIs carrying alternative readings: {cut['doi_cut_alternatives']}/{cut['doi_cut']}"
    )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mla", type=Path, default=None, help="CSL file of MLA 9 (not packaged).")
    parser.add_argument("--size", type=int, default=25, help="References per pasted list.")
    parser.add_argument("--lists", type=int, default=10, help="Lists per style.")
    args = parser.parse_args(argv)
    try:
        import citeproc  # type: ignore[import-untyped]  # noqa: F401
    except ImportError:
        print("citeproc-py is needed: pip install citeproc-py", file=sys.stderr)
        return 2
    records = build_records(args.size * args.lists)
    gold_by_id = {r["csl"]["id"]: r["gold"] for r in records}
    rendered = render_lists(records, args.size, args.mla)
    print(f"{len(records)} records from the development cases; {len(rendered)} styles", file=sys.stderr)
    cells = measure(rendered, gold_by_id)
    print(table(cells, sorted(rendered)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
