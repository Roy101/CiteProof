"""``stress@1.0``: the reader stress set of the paste path (EVALUATION.md section 2.18).

The paste track (:mod:`citeproof_bench.generators.paste`) renders every reference case in ten
styles. The held-out scoring of corpus-v2 showed that a reader tuned on those ten renderings
generalises badly (EVALUATION.md section 13.29). The stress set measures the reader, offline and
without any registry, on many more renderings of the same genuine works:

* **Works.** Every genuine reference (gold classes ``genuine_*``) of the reference cases of
  corpus-v1 dev and validation and of corpus-v2 (all of its splits; corpus-v2 is development
  data for the paste path from 0.2.0 on), one per work (``work_anchor``; the first in corpus,
  case and key order). The printed fields of the case's ``refs.bib`` entry are the gold
  (:func:`citeproof_bench.generators.paste.printed_fields`, gold rules
  :data:`~citeproof_bench.generators.paste.GOLD_RULES`); the corpus gold of those works comes
  from the frozen pools.
* **Parts.** ``stress-tune`` (70%) and ``stress-check`` (30%) by the SHA-256 of the work id
  (:func:`part_of`): tune on the first, check on the second, never the other way round.
* **Styles** (:func:`stress_styles`): the ten paste-track styles and the stress styles of
  ``bench/data/csl/SOURCES.toml`` (``use = "stress"``): real journal and publisher CSL styles
  (Nature, Science, Cell, PLOS, BMC, IEEE and ACM variants, Springer and Elsevier variants,
  APA 6, Chicago 16 and 17, MLA, Harvard variants, AMA, NLM variants, ACS, APS, RSC, Taylor &
  Francis, SAGE, Frontiers, MDPI, eLife, PNAS, ...), each mapped to the reference grammar that
  should read it and to the paste-track style it varies. Rendered with citeproc-py; the label of
  a numbered style is kept only when it carries the entry's number, written as printed with a
  space (``[3] ``, ``3. ``, ``(3) ``, ``3 ``).
* **Lists.** Per style and part, the works in the order of their SHA-256 rank under the style,
  in lists of :data:`LIST_SIZE` (the last list takes the remainder). Every list is read clean
  and in two noisy forms: profile ``k`` and ``k + 1`` of :data:`STRESS_NOISES` with
  ``k = (2 * list + style) mod n``, so every (style, noise) pair is used.
* **Noise.** The paste-track profiles (``word``, ``pdfcopy``, ``indent``, ``web``, ``nodoi``,
  ``doiforms``, ``glued``, ``mixed``, ``damaged``, ``enc``) and eight more: ``noperiod`` (no
  final full stop, and in every other reference no full stop after initials), ``dashes`` (each
  number range with one of nine dash forms), ``nbsp`` (a third of the spaces typographic: no-break,
  narrow no-break, thin, figure), ``ligatures`` (``ff``/``fi``/``fl``/``ffi``/``ffl`` as single
  code points), ``quotes`` (all quotation marks straight, curly or single), ``softhyphen``
  (lines broken at 60 to 90 characters, long words split with a soft hyphen at the line end),
  ``pdfheader`` (lines broken at 60 to 95 characters with a running header or page line every 12
  to 25 lines, also inside a reference) and ``relabel`` (the list numbered by the user as
  ``[n]``, ``n.`` or ``n)``, with a space or a tab, whatever the style). Every profile is a pure
  function of the rendered list and a seeded ``random.Random``.
* **Reading** (no network): :func:`citeproof.formats.reflist.read_reference_list` with the cap
  "checked by DOI only" emptied (:func:`citeproof_bench.devtools.full_reading.empty_cap`), the
  records of :func:`citeproof.formats.reflist.records.text_records`, aligned with the gold by
  :func:`citeproof_bench.score.common.align_paste_records` and scored by
  :func:`citeproof_bench.score.extraction.paste_document_scores` (the T-P4 definition of the
  paste track).

**Metrics** per part, style and noise profile (exact integer counts; rates are derived):
``entries``; read tiers ``readable`` / ``identifier_only`` / ``unreadable`` (an entry no record
aligned with is ``unreadable``, as in T-P7); ``core_wrong``: read ``readable`` with title,
authors, year or DOI asserted (``exact``/``high``) and wrong (T-P4); the wrong asserted fields of
readable entries one by one (``title``, ``authors`` with the scorer's rule, ``first_author``,
``year``, ``doi``, ``container``; a field the entry does not print is not scored, except the DOI)
and ``core5_wrong`` (any of them but ``first_author``); ``silent_doi`` (a DOI asserted that is
not the printed one, any tier); segmentation strict (T-P6); merged records read ``readable``
(T-P5); the grammar the list was read with and whether it is the mapped one.

The output (``citeproof-bench stress --out DIR``) is byte-identical from run to run:
``manifest.json``, ``cells.json``, ``tables.md`` and ``failures-<part>.jsonl`` (one line per
reference read wrong or not read, with the field-level difference).
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import tomllib
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from functools import cache
from pathlib import Path
from typing import Annotated, Any, Final

import typer

from citeproof_bench.generators import paste
from citeproof_bench.generators.paste import BibEntry, Rendered, StyleSpec
from citeproof_bench.seeds import derive, pick

__all__ = [
    "LIST_SIZE",
    "PARTS",
    "STRESS_ID",
    "STRESS_NOISES",
    "StressStyle",
    "StressWork",
    "assemble",
    "build_lists",
    "load_works",
    "main_stress",
    "part_of",
    "read_list",
    "register",
    "run_stress",
    "stress_styles",
]

STRESS_ID: Final = "stress@1.0"
#: References per list.
LIST_SIZE: Final = 20
PARTS: Final[tuple[str, str]] = ("stress-tune", "stress-check")
#: Share of the works in ``stress-tune`` (percent, by the SHA-256 of the work id).
TUNE_PERCENT: Final = 70
#: The noise profiles of the stress set: the paste-track ones and the eight of the stress set.
EXTRA_NOISES: Final[tuple[str, ...]] = (
    "noperiod",
    "dashes",
    "nbsp",
    "ligatures",
    "quotes",
    "softhyphen",
    "pdfheader",
    "relabel",
)
STRESS_NOISES: Final[tuple[str, ...]] = (*paste.NOISY, *EXTRA_NOISES)
ALL_NOISES: Final[tuple[str, ...]] = ("clean", *STRESS_NOISES)

_BENCH: Final = Path(__file__).resolve().parents[2]
DATA_DIR: Final = _BENCH / "data"
CSL_SOURCES: Final = DATA_DIR / "csl" / "SOURCES.toml"
#: The corpora whose genuine works are rendered, with the splits used (development data only).
CORPORA: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("corpus", ("dev", "validation")),
    ("corpus-v2", ("dev", "validation", "test")),
)
#: The grammar that reads each paste-track style on the development replays (cap-rule mapping
#: of EVALUATION.md section 13.29).
BASE_GRAMMAR: Final[Mapping[str, str]] = {
    "acm": "acm",
    "apa7": "apa",
    "chicago-ad": "chicago",
    "chicago-nb": "mla",
    "elsevier-harv": "elsevier-harv",
    "harvard": "harvard",
    "ieee": "ieee",
    "mla9": "mla",
    "springer": "vancouver",
    "vancouver": "vancouver",
}


# ============================================================================ styles


@dataclass(frozen=True)
class StressStyle:
    """One style of the stress set: the rendering spec, the grammar that should read it and the
    paste-track style it varies (itself for the ten paste-track styles)."""

    spec: StyleSpec
    grammar: str
    base: str
    source: str  # "paste" (one of the ten) or "stress" (bench/data/csl, use = "stress")

    @property
    def style_id(self) -> str:
        return self.spec.style_id


def _us_locale(path: Path) -> bool:
    """Whether the style's default locale is US English (period and comma inside quotes)."""
    m = re.search(rb'default-locale="([^"]+)"', path.read_bytes()[:4000])
    return m is None or m.group(1).decode("ascii", "replace").lower() in ("en-us", "en")


@cache
def stress_styles() -> tuple[StressStyle, ...]:
    """The ten paste-track styles, then the stress styles of ``SOURCES.toml`` in id order."""
    out = [StressStyle(s, BASE_GRAMMAR[s.style_id], s.style_id, "paste") for s in paste.STYLES]
    manifest = tomllib.loads(CSL_SOURCES.read_text(encoding="utf-8"))
    for f in sorted((f for f in manifest["file"] if f.get("use") == "stress"), key=lambda f: f["style"]):
        csl = f"bench:{f['path']}"
        path = paste.BENCH_CSL / f["path"]
        spec = StyleSpec(str(f["style"]), csl, bool(f["numbered"]), f["family"], us_quotes=_us_locale(path))
        out.append(StressStyle(spec, str(f["grammar"]), str(f["base_style"]), "stress"))
    return tuple(out)


_NUM_LABEL: Final = re.compile(r"^(\[(\d+)\]|\((\d+)\)|(\d+)\.(?!\d)|(\d+))\s*")


def _clean_numbered(text: str, number: int, *, us_quotes: bool) -> tuple[str | None, str]:
    """(label, body) of a numbered style's plain rendering: the label only when it carries
    ``number`` (citeproc-py glues it to the text), written as printed with brackets, parentheses
    or a full stop, a bare number as ``n``."""
    text = " ".join(text.split())
    label: str | None = None
    m = _NUM_LABEL.match(text)
    if m is not None:
        digits = next(g for g in m.groups()[1:] if g is not None)
        if int(digits) == number:
            label = m.group(1)
            text = text[m.end() :]
    if us_quotes:
        text = re.sub(r"([\u201d\u2019])([.,])", r"\2\1", text)
    return label, text


def render_style(style: StressStyle, entries: Sequence[BibEntry], *, with_doi: bool = True) -> list[Rendered]:
    """The entries rendered in ``style`` (a paste-track style exactly as the paste track does)."""
    if style.source == "paste":
        return paste.render(style.spec, entries, with_doi=with_doi)
    import warnings

    from citeproc import formatter

    items = [paste.csl_item(e, with_doi=with_doi) for e in entries]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        csl = paste._style(style.spec.path)
        plain = paste._bibliography(csl, items, formatter.plain)
    out: list[Rendered] = []
    for i, (key, text) in enumerate(plain, 1):
        if style.spec.numbered:
            label, body = _clean_numbered(text, i, us_quotes=style.spec.us_quotes)
        else:
            label, body = None, " ".join(text.split())
            if style.spec.us_quotes:
                body = re.sub(r"([\u201d\u2019])([.,])", r"\2\1", body)
        out.append(Rendered(key, label, body))
    return out


# ============================================================================ works


@dataclass(frozen=True)
class StressWork:
    """One genuine work: its id (``work_anchor``), where its entry comes from and the entry."""

    work_id: str
    corpus: str
    case_id: str
    key: str
    gold_class: str
    entry: BibEntry


def part_of(work_id: str) -> str:
    """``stress-tune`` or ``stress-check`` by the SHA-256 of the work id (70/30)."""
    n = int.from_bytes(hashlib.sha256(work_id.encode("utf-8")).digest()[:8], "big") % 100
    return PARTS[0] if n < TUNE_PERCENT else PARTS[1]


def load_works(
    data_dir: Path = DATA_DIR, corpora: Sequence[tuple[str, Sequence[str]]] = CORPORA
) -> list[StressWork]:
    """Every genuine work of the reference cases of ``corpora`` (module docstring), by work id."""
    seen: dict[str, StressWork] = {}
    for corpus, splits in corpora:
        root = data_dir / corpus
        refs_path = root / "gold" / "references.jsonl"
        if not refs_path.is_file():
            continue
        rows: list[dict[str, Any]] = []
        for line in refs_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            if not str(r["case_id"]).startswith("R-") or r.get("track", "bib") != "bib":
                continue
            if r["split"] not in splits or not str(r["gold_class"]).startswith("genuine"):
                continue
            rows.append(r)
        rows.sort(key=lambda r: (str(r["case_id"]), str(r["key"])))
        bibs: dict[str, dict[str, BibEntry]] = {}
        for r in rows:
            case = str(r["case_id"])
            if case not in bibs:
                text = (root / "cases" / case / "refs.bib").read_text(encoding="utf-8")
                bibs[case] = {e.key: e for e in paste.parse_bib(text)}
            entry = bibs[case].get(str(r["key"]))
            wid = str(r["work_anchor"])
            if entry is None or wid in seen:
                continue
            seen[wid] = StressWork(wid, corpus, case, str(r["key"]), str(r["gold_class"]), entry)
    return [seen[k] for k in sorted(seen)]


# ============================================================================ lists


@dataclass(frozen=True)
class StressList:
    """One list of one style and part: its index and works (in rank order)."""

    style: StressStyle
    part: str
    index: int
    works: tuple[StressWork, ...]

    @property
    def list_id(self) -> str:
        return f"{self.part}/{self.style.style_id}/{self.index:03d}"

    def noises(self) -> tuple[str, ...]:
        """``clean`` and the two noisy profiles of this list (module docstring)."""
        n = len(STRESS_NOISES)
        k = (2 * self.index + style_index(self.style.style_id)) % n
        return ("clean", STRESS_NOISES[k], STRESS_NOISES[(k + 1) % n])


@cache
def style_index(style_id: str) -> int:
    return [s.style_id for s in stress_styles()].index(style_id)


def _rank(style_id: str, work_id: str) -> str:
    return hashlib.sha256(f"{STRESS_ID}\x1f{style_id}\x1f{work_id}".encode()).hexdigest()


def build_lists(style: StressStyle, works: Sequence[StressWork], size: int = LIST_SIZE) -> list[StressList]:
    """The lists of ``style`` over ``works`` (module docstring), part by part."""
    out: list[StressList] = []
    for part in PARTS:
        mine = sorted(
            (w for w in works if part_of(w.work_id) == part), key=lambda w: _rank(style.style_id, w.work_id)
        )
        chunks = [mine[i : i + size] for i in range(0, len(mine), size)]
        if len(chunks) >= 2 and len(chunks[-1]) < size // 2:
            chunks[-2] = chunks[-2] + chunks.pop()
        out += [StressList(style, part, i, tuple(c)) for i, c in enumerate(chunks)]
    return out


# ============================================================================ noise


_SPACES: Final[tuple[str, ...]] = ("\u00a0", "\u202f", "\u2009", "\u2007")
_DASHES: Final[tuple[str, ...]] = (
    "-",
    "\u2010",
    "\u2011",
    "\u2012",
    "\u2013",
    "\u2014",
    "\u2212",
    " - ",
    " \u2013 ",
)
_LIGS: Final[tuple[tuple[str, str], ...]] = (
    ("ffi", "ﬃ"),
    ("ffl", "ﬄ"),
    ("ff", "ﬀ"),
    ("fi", "ﬁ"),
    ("fl", "ﬂ"),
)
_HEADS: Final[tuple[str, ...]] = (
    "{p}",
    "Page {p} of {n}",
    "{p} Journal of Example Studies",
    "REFERENCES {p}",
    "A. Author et al. / Example Review {p}",
)


def _no_period(body: str, initials: bool) -> str:
    out = body[:-1] if body.endswith(".") and not re.search(r"10\.\d{4,9}/\S+\.$", body) else body
    if initials:
        out = paste._outside_links(out, lambda t: re.sub(r"(?<=\b[A-Z])\.(?=[\s,;])", "", t))
    return out


def _dashes(body: str, rng: random.Random) -> str:
    return paste._outside_links(
        body, lambda t: re.sub(r"(?<=\d)[-\u2013\u2014](?=\d)", lambda _m: pick(rng, _DASHES), t)
    )


def _spaces(body: str, rng: random.Random) -> str:
    def fn(t: str) -> str:
        return "".join(pick(rng, _SPACES) if c == " " and rng.random() < 1 / 3 else c for c in t)

    return paste._outside_links(body, fn)


def _ligatures(body: str) -> str:
    def fn(t: str) -> str:
        for a, b in _LIGS:
            t = t.replace(a, b)
        return t

    return paste._outside_links(body, fn)


def _quotes(body: str, mode: str) -> str:
    def fn(t: str) -> str:
        if mode == "straight":
            return (
                t.replace("\u201c", '"').replace("\u201d", '"').replace("\u2018", "'").replace("\u2019", "'")
            )
        if mode == "single":
            t = re.sub(r'"([^"]*)"', "\u2018\\1\u2019", t)
            return t.replace("\u201c", "\u2018").replace("\u201d", "\u2019")
        t = re.sub(r'"([^"]*)"', "“\\1”", t)
        return re.sub(r"(?<=\w)'(?=\w)", "\u2019", t)

    return paste._outside_links(body, fn)


def _soft_wrap(text: str, width: int, rng: random.Random) -> list[str]:
    """Greedy line breaking; a long word at a line end is split with a soft hyphen (U+00AD)."""
    lines: list[str] = []
    cur = ""
    for w in text.split(" "):
        cand = f"{cur} {w}" if cur else w
        if len(cand) <= width or not cur:
            cur = cand
            continue
        if re.fullmatch(r"[A-Za-z]{8,}[.,;:]?", w) and rng.random() < 0.6:
            room = width - len(cur) - 2
            k = min(room, len(w.rstrip(".,;:")) - 3)
            if k >= 3:
                lines.append(f"{cur} {w[:k]}­")
                cur = w[k:]
                continue
        lines.append(cur)
        cur = w
    if cur:
        lines.append(cur)
    return lines


def assemble(
    style: StressStyle,
    entries: Sequence[BibEntry],
    noise: str,
    rng: random.Random,
    rendered_of: Callable[[StyleSpec, bool], list[Rendered]],
) -> tuple[str, list[tuple[Any, int, int]], str]:
    """(canonical text, entry spans, encoding) of one list in ``noise`` (module docstring)."""
    if noise in ("clean", *paste.NOISY):
        text, spans, encoding, _ = paste._assemble(style.spec, entries, noise, "list", rng, rendered_of)
        return text, spans, encoding
    by_key = {e.key: e for e in entries}
    rendered = rendered_of(style.spec, True)
    doc = paste._Text()

    def piece(r: Rendered, body: str, label: str | None) -> Any:
        return paste._Piece(r.key, label, style.style_id, paste._carries(body, paste.gold_doi(by_key[r.key])))

    if noise in ("noperiod", "dashes", "nbsp", "ligatures", "quotes"):
        mode = pick(rng, ("straight", "curly", "single"))
        for i, r in enumerate(rendered):
            if i:
                doc.add("\n\n")
            if noise == "noperiod":
                body = _no_period(r.body, initials=i % 2 == 1)
            elif noise == "dashes":
                body = _dashes(r.body, rng)
            elif noise == "nbsp":
                body = _spaces(r.body, rng)
            elif noise == "ligatures":
                body = _ligatures(r.body)
            else:
                body = _quotes(r.body, mode)
            doc.entry(piece(r, body, r.label), paste._full(replace(r, body=body)))
    elif noise == "softhyphen":
        width = rng.randint(60, 90)
        for i, r in enumerate(rendered):
            if i:
                doc.add("\n")
            doc.entry(piece(r, r.body, r.label), "\n".join(_soft_wrap(paste._full(r), width, rng)))
    elif noise == "pdfheader":
        width = rng.randint(60, 95)
        every = rng.randint(12, 25)
        page = rng.randint(2, 40)
        total = page + rng.randint(1, 20)
        head = pick(rng, _HEADS)
        count = 0

        def lines_with_heads(lines: list[str]) -> list[str]:
            nonlocal count, page
            out: list[str] = []
            for j, ln in enumerate(lines):
                if count and count % every == 0:
                    header = head.format(p=page, n=total)
                    page += 1
                    if j == 0:
                        doc.add(header + "\n")
                    else:
                        out.append(header)
                out.append(ln)
                count += 1
            return out

        for i, r in enumerate(rendered):
            if i:
                doc.add("\n")
            lines = paste._wrap(paste._full(r), width, rng)
            body_lines = lines_with_heads(lines)
            doc.entry(piece(r, r.body, r.label), "\n".join(body_lines))
    elif noise == "relabel":
        form = pick(rng, ("[{}]", "{}.", "{})"))
        sep = pick(rng, (" ", "\t"))
        for i, r in enumerate(rendered, 1):
            if i > 1:
                doc.add("\n")
            label = form.format(i)
            doc.entry(piece(r, r.body, label), f"{label}{sep}{r.body}")
    else:
        raise ValueError(f"unknown noise profile {noise!r}")
    doc.add("\n")
    return doc.text(), doc.spans, "utf-8"


def _gold_entries(
    text: str, spans: Sequence[tuple[Any, int, int]], by_key: Mapping[str, BibEntry], noise: str
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for order, (p, start, end) in enumerate(spans, 1):
        line, end_line = paste._lines_of(text, start, end)
        e = by_key[p.key]
        out.append(
            {
                "order": order,
                "key": p.key,
                "label": p.label,
                "start": start,
                "end": end,
                "line": line,
                "end_line": end_line,
                "fields": paste.printed_fields(e, doi=p.doi_input).model_dump(mode="json"),
                "style": p.style,
                "noise": noise,
                "doi_input": p.doi_input,
                "damaged": p.damaged,
                "authors_omitted": e.truncated and paste._ET_AL_RE.search(text[start:end]) is None,
            }
        )
    return out


def _decoded(text: str, encoding: str) -> str:
    """The text a person's file of ``encoding`` holds, decoded but not canonicalised (a
    byte-order mark and CR line ends stay for the reader to remove)."""
    data, written = paste._encode(text, encoding)
    if written == "utf-16":
        return data.decode("utf-16")
    if written == "cp1252":
        return data.decode("cp1252")
    return data.decode("utf-8")


# ============================================================================ reading


_WORDS: Any = None


def _words() -> Any:
    global _WORDS
    if _WORDS is None:
        from citeproof.adapters.data import read_bytes
        from citeproof.core.refparse.join import DEFAULT_WORDLIST, WordList

        _WORDS = WordList.from_bytes(read_bytes(DEFAULT_WORDLIST), DEFAULT_WORDLIST)
    return _WORDS


def _projection_records(reading: Any) -> list[dict[str, Any]]:
    """The records of a reading as the paste projection shows them (score/common.py)."""
    from citeproof.formats.reflist.records import text_records
    from citeproof_bench.score.common import TEXT_FIELDS

    out: list[dict[str, Any]] = []
    entries = {e.ordinal: e for e in reading.entries}
    for rec in text_records(reading, "0" * 64, None):
        fields = {
            name: [None if fv.value is None else str(fv.value), fv.uncertainty.confidence.value]
            for name in TEXT_FIELDS
            if (fv := rec.fields.get(name)) is not None
        }
        title = rec.fields.get("title")
        entry = entries.get(rec.ordinal)
        out.append(
            {
                "record_id": rec.record_id,
                "ordinal": rec.ordinal,
                "title": None if title is None or title.value is None else str(title.value),
                "raw": (rec.raw_text or "")[:400],
                "reasons": list(entry.reasons) if entry is not None else [],
                "text": {
                    "line": rec.location.line if rec.location else None,
                    "end_line": rec.location.end_line if rec.location else None,
                    "read_tier": None if rec.read_tier is None else rec.read_tier.value,
                    "fields": fields,
                    "label": rec.label,
                },
            }
        )
    return out


def read_list(text: str) -> tuple[Any, list[dict[str, Any]]]:
    """(reading, projection records) of one list text, with the cap emptied."""
    from citeproof.formats.reflist import read_reference_list
    from citeproof_bench.devtools.full_reading import empty_cap

    empty_cap()
    reading = read_reference_list(text, words=_words())
    return reading, _projection_records(reading)


_FIELD_OF: Final[Mapping[str, str]] = {
    "title": "title",
    "authors": "authors",
    "first_author": "authors",
    "year": "year",
    "doi": "doi",
    "container": "container",
}
#: The fields whose wrong reading on a ``readable`` reference is counted one by one
#: (``authors`` with the scorer's rule, ``first_author`` the first family name alone).
WRONG_FIELDS: Final[tuple[str, ...]] = ("title", "authors", "first_author", "year", "doi", "container")


def _first_author_ok(got: Sequence[Any], gold: Sequence[Any]) -> bool:
    from citeproof_bench.score.extraction import fold_family

    names = [str(x) for x in got if str(x).strip().casefold() not in ("others", "et al.", "et al")]
    return bool(names) and bool(gold) and fold_family(names[0]) == fold_family(str(gold[0]))


def score_list(
    gold_entries: Sequence[Mapping[str, Any]], records: Sequence[Mapping[str, Any]]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Counts and per-entry findings of one read list (module docstring)."""
    from citeproof_bench.score.common import align_paste_records
    from citeproof_bench.score.extraction import (
        ASSERTED,
        _paste_gold_value,
        paste_document_scores,
        paste_field_equal,
        paste_reading,
    )

    keymap = align_paste_records(records, gold_entries)
    doc = {"entries": list(gold_entries)}
    sc = paste_document_scores(doc, records, keymap)
    by_key_rec = {key: rid for rid, key in keymap.items()}
    recs = {str(r["record_id"]): r for r in records}
    c: Counter[str] = Counter()
    c["entries"] = len(gold_entries)
    c["strict"] = sc["strict"]
    c["merged"] = sc["merged"]
    c["merged_readable"] = sc["merged_readable"]
    c["core_wrong"] = len(sc["core_wrong"])
    c["silent_doi"] = len(sc["silent_doi"])
    core_wrong = set(sc["core_wrong"])
    silent = set(sc["silent_doi"])
    findings: list[dict[str, Any]] = []
    for e in gold_entries:
        key = str(e["key"])
        rid = by_key_rec.get(key)
        rec = recs.get(rid) if rid is not None else None
        tier = ((rec or {}).get("text") or {}).get("read_tier") if rec is not None else None
        c[tier or "missing"] += 1
        if tier in (None, "unreadable"):
            c["unreadable_all"] += 1
        reading = paste_reading(((rec or {}).get("text") or {}).get("fields") or {})
        gold = e.get("fields") or {}
        wrong: list[dict[str, Any]] = []
        if tier == "readable" and not e.get("damaged"):
            c["readable_scored"] += 1
            for name in WRONG_FIELDS:
                target = _FIELD_OF[name]
                got = reading.get(target)
                if got is None or got[1] not in ASSERTED:
                    continue
                want = _paste_gold_value(gold, target)
                if want is None and name != "doi":
                    continue  # not printed: not scored (the scorer's E7 rule)
                if name == "first_author":
                    ok = want is not None and _first_author_ok(got[0], want)
                else:
                    ok = want is not None and paste_field_equal(target, got[0], want)
                if not ok:
                    c[f"wrong_{name}"] += 1
                    wrong.append({"field": name, "read": got[0], "confidence": got[1], "gold": want})
            if any(w["field"] != "first_author" for w in wrong):
                c["core5_wrong"] += 1
        kind: list[str] = []
        if key in core_wrong:
            kind.append("core_wrong")
        elif wrong:
            kind.append("container_or_first_author_wrong")
        if key in silent:
            kind.append("silent_doi")
        if tier is None:
            kind.append("missing")
        elif tier == "unreadable":
            kind.append("unreadable")
        if kind:
            findings.append(
                {
                    "key": key,
                    "kind": kind,
                    "tier": tier,
                    "damaged": e.get("damaged"),
                    "reasons": (rec or {}).get("reasons") or [],
                    "wrong": [
                        {k: (list(v) if isinstance(v, tuple) else v) for k, v in w.items()} for w in wrong
                    ],
                    "raw": (rec or {}).get("raw"),
                }
            )
    for rid, keys in sorted((sc.get("merged_keys") or {}).items()):
        rec = recs[rid]
        if (rec.get("text") or {}).get("read_tier") == "readable":
            findings.append(
                {
                    "key": "+".join(keys),
                    "kind": ["merged_readable"],
                    "tier": "readable",
                    "raw": rec.get("raw"),
                }
            )
    return dict(c), findings


# ============================================================================ one style


def _style_job(args: tuple[str, int, int | None]) -> dict[str, Any]:
    """Every list of one style: counts per (part, noise) and the findings."""
    style_id, size, max_works = args
    style = next(s for s in stress_styles() if s.style_id == style_id)
    works = load_works()[:max_works] if max_works else load_works()
    cells: dict[tuple[str, str], Counter[str]] = {}
    grammar: dict[tuple[str, str], Counter[str]] = {}
    findings: list[dict[str, Any]] = []
    for lst in build_lists(style, works, size):
        entries = [w.entry for w in lst.works]
        by_key = {e.key: e for e in entries}
        work_of = {w.key: w for w in lst.works}
        memo: dict[tuple[str, bool], list[Rendered]] = {}

        def rendered_of(
            spec: StyleSpec,
            with_doi: bool,
            entries: Sequence[BibEntry] = entries,
            memo: dict[tuple[str, bool], list[Rendered]] = memo,
        ) -> list[Rendered]:
            k = (spec.style_id, with_doi)
            if k not in memo:
                st = next((s for s in stress_styles() if s.style_id == spec.style_id), None)
                memo[k] = (
                    render_style(st, entries, with_doi=with_doi)
                    if st is not None
                    else paste.render(spec, entries, with_doi=with_doi)
                )
            return memo[k]

        for noise in lst.noises():
            rng = derive(STRESS_ID, style_id, lst.part, lst.index, noise)
            text, spans, encoding = assemble(style, entries, noise, rng, rendered_of)
            gold = _gold_entries(text, spans, by_key, noise)
            reading, records = read_list(_decoded(text, encoding) if noise == "enc" else text)
            counts, found = score_list(gold, records)
            counts["lists"] = 1
            cell = cells.setdefault((lst.part, noise), Counter())
            cell.update(counts)
            g = reading.style or "none"
            grammar.setdefault((lst.part, noise), Counter())[g] += 1
            cell["grammar_expected"] += int(g == style.grammar)
            for f in found:
                w = work_of.get(f["key"])
                findings.append(
                    {
                        **f,
                        "part": lst.part,
                        "style": style_id,
                        "noise": noise,
                        "list": lst.list_id,
                        "grammar": g,
                        "work": w.work_id if w is not None else None,
                        "source": f"{w.corpus}/{w.case_id}/{w.key}" if w is not None else None,
                    }
                )
    return {
        "style": style_id,
        "cells": [
            {
                "part": p,
                "style": style_id,
                "noise": n,
                **dict(sorted(cells[(p, n)].items())),
                "grammars": dict(sorted(grammar[(p, n)].items())),
            }
            for (p, n) in sorted(cells)
        ],
        "findings": findings,
    }


def _jobs_init() -> None:
    from citeproof_bench.devtools.full_reading import empty_cap

    empty_cap()


def run_stress(
    out: Path,
    *,
    jobs: int = 1,
    styles: Sequence[str] | None = None,
    size: int = LIST_SIZE,
    max_works: int | None = None,
    echo: Callable[[str], None] = lambda _m: None,
) -> dict[str, Any]:
    """Build, read and score the stress set into ``out`` (module docstring); return the
    summary. Deterministic: the files are byte-identical from run to run. ``max_works``: only
    the first works by id (a quick subset; the full set when ``None``)."""
    every = stress_styles()
    chosen = [s for s in every if styles is None or s.style_id in styles]
    unknown = sorted(set(styles or ()) - {s.style_id for s in every})
    if unknown:
        raise ValueError(f"unknown stress styles: {', '.join(unknown)}")
    works = load_works()[:max_works] if max_works else load_works()
    args = [(s.style_id, size, max_works) for s in chosen]
    results: list[dict[str, Any]] = []
    if jobs > 1 and len(args) > 1:
        with ProcessPoolExecutor(max_workers=jobs, initializer=_jobs_init) as pool:
            for r in pool.map(_style_job, args):
                echo(f"{r['style']}: {sum(c['entries'] for c in r['cells'])} references read")
                results.append(r)
    else:
        _jobs_init()
        for a in args:
            r = _style_job(a)
            echo(f"{r['style']}: {sum(c['entries'] for c in r['cells'])} references read")
            results.append(r)
    results.sort(key=lambda r: r["style"])
    cells = sorted(
        (c for r in results for c in r["cells"]), key=lambda c: (c["part"], c["style"], c["noise"])
    )
    out.mkdir(parents=True, exist_ok=True)
    manifest = _manifest(chosen, works, size)
    _write_json(out / "manifest.json", manifest)
    _write_json(out / "cells.json", cells)
    for part in PARTS:
        rows = sorted(
            (f for r in results for f in r["findings"] if f["part"] == part),
            key=lambda f: (f["style"], f["noise"], f["list"], f["key"]),
        )
        (out / f"failures-{part}.jsonl").write_text(
            "".join(json.dumps(f, sort_keys=True, ensure_ascii=False) + "\n" for f in rows), encoding="utf-8"
        )
    (out / "tables.md").write_text(tables_md(cells, chosen), encoding="utf-8")
    return {"cells": len(cells), "styles": len(chosen), "works": len(works)}


def _manifest(styles: Sequence[StressStyle], works: Sequence[StressWork], size: int) -> dict[str, Any]:
    from importlib.metadata import version as dist_version

    parts = Counter(part_of(w.work_id) for w in works)
    by_corpus = Counter(f"{w.corpus}" for w in works)
    return {
        "generator": STRESS_ID,
        "paste_generator": paste.GENERATOR_ID,
        "gold_rules": paste.GOLD_RULES,
        "citeproc_py": dist_version("citeproc-py"),
        "list_size": size,
        "noises": list(ALL_NOISES),
        "parts": {p: parts.get(p, 0) for p in PARTS},
        "works": {"total": len(works), **dict(sorted(by_corpus.items()))},
        "styles": [
            {
                "style": s.style_id,
                "source": s.source,
                "csl": s.spec.csl,
                "csl_sha256": hashlib.sha256(s.spec.path.read_bytes()).hexdigest(),
                "family": s.spec.family,
                "numbered": s.spec.numbered,
                "grammar": s.grammar,
                "base_style": s.base,
            }
            for s in styles
        ],
    }


def _write_json(path: Path, obj: Any) -> None:
    path.write_text(json.dumps(obj, sort_keys=True, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


# ============================================================================ tables


def _pct(a: int, b: int) -> str:
    if not b:
        return "n/a"
    whole = 10000 * a // b  # truncated, never rounded up
    return f"{whole // 100}.{whole % 100:02d}%"


def merge(cells: Iterable[Mapping[str, Any]]) -> Counter[str]:
    """The sum of the integer counts of ``cells``."""
    total: Counter[str] = Counter()
    for c in cells:
        for k, v in c.items():
            if isinstance(v, int) and not isinstance(v, bool):
                total[k] += v
    return total


def readable_n(c: Mapping[str, int]) -> int:
    return int(c.get("readable", 0))


def row_metrics(c: Mapping[str, int]) -> dict[str, Any]:
    """Rates of one merged cell (T-P4: core wrong over readable; T-P7: unreadable or missing over
    entries)."""
    n = int(c.get("entries", 0))
    r = readable_n(c)
    return {
        "entries": n,
        "readable": _pct(r, n),
        "identifier_only": _pct(int(c.get("identifier_only", 0)), n),
        "unreadable": _pct(int(c.get("unreadable_all", 0)), n),
        "core_wrong": f"{c.get('core_wrong', 0)}/{r}",
        "core_wrong_rate": _pct(int(c.get("core_wrong", 0)), r),
        "core5_wrong": f"{c.get('core5_wrong', 0)}/{c.get('readable_scored', 0)}",
        "seg_strict": _pct(int(c.get("strict", 0)), n),
        "merged_readable": int(c.get("merged_readable", 0)),
        "silent_doi": int(c.get("silent_doi", 0)),
        "grammar": _pct(int(c.get("grammar_expected", 0)), int(c.get("lists", 0))),
    }


_COLS: Final[tuple[tuple[str, str], ...]] = (
    ("entries", "refs"),
    ("readable", "readable"),
    ("identifier_only", "id only"),
    ("unreadable", "unreadable"),
    ("core_wrong", "core wrong (T-P4)"),
    ("core_wrong_rate", "T-P4 rate"),
    ("core5_wrong", "core+container wrong"),
    ("silent_doi", "silent DOI"),
    ("merged_readable", "merged readable"),
    ("seg_strict", "seg strict"),
    ("grammar", "mapped grammar"),
)


def _table(title: str, rows: Sequence[tuple[str, Mapping[str, Any]]]) -> str:
    head = "| " + title + " | " + " | ".join(h for _, h in _COLS) + " |"
    sep = "|" + "---|" * (len(_COLS) + 1)
    lines = [head, sep]
    for name, m in rows:
        lines.append("| " + name + " | " + " | ".join(str(m[k]) for k, _ in _COLS) + " |")
    return "\n".join(lines) + "\n"


def tables_md(cells: Sequence[Mapping[str, Any]], styles: Sequence[StressStyle]) -> str:
    """Per part: by style (every noise; clean only), by noise and the wrong fields one by one."""
    out = [
        "# Stress set (reader only, offline)\n",
        f"Generator `{STRESS_ID}`; rates truncated. T-P4 = readable references with a wrong title, "
        "author list, year or DOI read at high confidence, over the references read `readable`; "
        "unreadable = read `unreadable` or not produced (T-P7).\n",
    ]
    grammar_of = {s.style_id: s.grammar for s in styles}
    for part in PARTS:
        mine = [c for c in cells if c["part"] == part]
        if not mine:
            continue
        out.append(f"\n## {part}\n")
        total = merge(mine)
        out.append(_table("all", [("all", row_metrics(total))]))
        out.append("\n### By style, every noise profile\n")
        out.append(
            _table(
                "style (grammar)",
                [
                    (
                        f"{s} ({grammar_of.get(s, '?')})",
                        row_metrics(merge(c for c in mine if c["style"] == s)),
                    )
                    for s in sorted({c["style"] for c in mine})
                ],
            )
        )
        out.append("\n### By style, clean text\n")
        out.append(
            _table(
                "style",
                [
                    (s, row_metrics(merge(c for c in mine if c["style"] == s and c["noise"] == "clean")))
                    for s in sorted({c["style"] for c in mine})
                ],
            )
        )
        out.append("\n### By noise profile, every style\n")
        out.append(
            _table(
                "noise",
                [
                    (n, row_metrics(merge(c for c in mine if c["noise"] == n)))
                    for n in ALL_NOISES
                    if any(c["noise"] == n for c in mine)
                ],
            )
        )
        out.append("\n### Wrong fields of readable references (asserted at high confidence)\n")
        out.append("| field | wrong | of readable scored |\n|---|---|---|\n")
        for f in WRONG_FIELDS:
            out.append(f"| {f} | {total.get(f'wrong_{f}', 0)} | {total.get('readable_scored', 0)} |\n")
        out.append("\n### Grammar the lists were read with (lists)\n")
        out.append("| style | mapped | read with |\n|---|---|---|\n")
        for s in sorted({c["style"] for c in mine}):
            g: Counter[str] = Counter()
            for c in mine:
                if c["style"] == s:
                    g.update(c.get("grammars") or {})
            top = ", ".join(f"{k} {v}" for k, v in sorted(g.items(), key=lambda kv: (-kv[1], kv[0])))
            out.append(f"| {s} | {grammar_of.get(s, '?')} | {top} |\n")
    return "".join(out)


# ============================================================================ command


def main_stress(
    out: Annotated[Path, typer.Option("--out", help="Folder to write (manifest, cells, tables, failures).")],
    jobs: Annotated[int, typer.Option("--jobs", min=1, help="Parallel styles.")] = 1,
    style: Annotated[
        list[str] | None, typer.Option("--style", help="Only these styles (comma-separated or repeated).")
    ] = None,
    size: Annotated[int, typer.Option("--list-size", min=2, help="References per list.")] = LIST_SIZE,
    max_works: Annotated[
        int | None, typer.Option("--max-works", min=1, help="Only the first N works by id (a quick subset).")
    ] = None,
) -> None:
    """Render the genuine works of the development corpora in many CSL styles and noise
    profiles and measure the reader on them, offline (EVALUATION.md section 2.18)."""
    chosen = [x.strip() for v in style or [] for x in v.split(",") if x.strip()] or None
    try:
        summary = run_stress(
            out.resolve(), jobs=jobs, styles=chosen, size=size, max_works=max_works, echo=typer.echo
        )
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    typer.echo(
        f"stress: {summary['works']} works, {summary['styles']} styles, {summary['cells']} cells -> {out}"
    )


def register(app: typer.Typer) -> None:
    app.command("stress")(main_stress)
    from citeproof_bench.real_dev import main_real_dev

    app.command("real-dev")(main_real_dev)
