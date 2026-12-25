"""``citeproof-bench build``: the whole corpus from the frozen pools and the suite seed.

The build is offline and deterministic. It reads ``bench/data/pools`` and writes the corpus
tree (``bench/data/corpus`` by default)::

    manifest.json                 versions, seed, as-of date, pool-set hash, SHA-256 of every file
    schema/*.schema.json          JSON Schema of every gold file kind
    gold/{references,issues,duplicates,extraction,cases}.jsonl
    cases/<case_id>/...           .bib, rendered .bbl, .tex inputs
    derived/venues.jsonl          the pool-derived venue table
    review/genuine-double-check.csv   the 20% sample for a second, human check
    build-log.json                generator collisions, skipped items, sizes
    probe-requests.txt            DOI candidates still lacking a doi.org/ra answer (if any)

Compiled PDFs (``pdf`` track) are written only to ``--deposit`` with their own manifest; they
are never part of the committed tree. A rebuild with the same pools, seed, Python minor version
and TeX Live version reproduces every committed byte (:mod:`citeproof_bench.generators.verify`).
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import pathlib
import platform
import re
import shutil
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any, Final

from citeproof_bench import __version__
from citeproof_bench.generators import (
    compile as tex,
)
from citeproof_bench.generators import (
    corrupt,
    duplicates,
    fabricated,
    genuine,
    hybrid,
    manuscript,
    style,
    syntax,
    wrongdoi,
)
from citeproof_bench.generators.common import FIELD_ORDER, Entry, format_bib, make_key
from citeproof_bench.generators.items import Item
from citeproof_bench.generators.venues import DoiProbes, venue_table, write_venues
from citeproof_bench.gold import (
    GoldAuthor,
    GoldCase,
    GoldExtractedEntry,
    GoldExtraction,
    GoldFields,
    GoldIssue,
    GoldPasteDocument,
    GoldPasteEntry,
    GoldReference,
    Provenance,
    acceptability,
    dumps_lines,
    json_schemas,
    load_gold,
    paste_json_schemas,
)
from citeproof_bench.pools import PoolWork, initials_of, load_surnames, load_works, pool_set_hash
from citeproof_bench.seeds import SUITE_SEED_V1, derive, item_rng, item_seed, rank, shuffled
from citeproof_bench.splits import SPLITS, SplitScheme

__all__ = [
    "AS_OF_BY_MAJOR",
    "AS_OF_DEFAULT",
    "CORPUS_BY_MAJOR",
    "SIZES",
    "SUITE_SEED_BY_MAJOR",
    "BuildOptions",
    "BuildSummary",
    "PasteBuildOptions",
    "PasteBuildRefused",
    "build_corpus",
    "build_paste_track",
    "paste_leakage_table",
    "tree_files",
]

#: The reference date of benchmark v1 for generated years (F-FUTURE, Y-FUTURE, F-TOTAL years).
AS_OF_DEFAULT: Final = "2026-12-11"
BENCHMARK_VERSION: Final = "1.0.0-pilot"
#: Benchmark v2: the held-out test release (new pools, split v2, realistic fake DOIs).
BENCHMARK_VERSION_V2: Final = "2.0.0-test"
#: The suite seed of benchmark v2.
SUITE_SEED_V2: Final = 20261216
#: The reference date of benchmark v2.
AS_OF_V2: Final = "2026-12-16"
#: Benchmark v3: the second held-out test release (pool generation 3, built like v2).
BENCHMARK_VERSION_V3: Final = "3.0.0-test"
#: The suite seed of benchmark v3.
SUITE_SEED_V3: Final = 20261219
#: The reference date of benchmark v3.
AS_OF_V3: Final = "2026-12-19"
#: Benchmark v4: the third held-out test release (pool generation 4, built like v2 and v3).
BENCHMARK_VERSION_V4: Final = "4.0.0-test"
#: The suite seed of benchmark v4.
SUITE_SEED_V4: Final = 20261221
#: The reference date of benchmark v4.
AS_OF_V4: Final = "2026-12-21"

#: Requested sizes of the synthetic suites (items; the built sizes are in the manifest).
SIZES: Final[dict[str, int]] = {
    "C": 230,
    "F": 220,
    "W": 115,
    "H": 115,
    "SYN": 100,
    "D_FILES": 11,
    "K": 24,
    "S_PER_STYLE_SPLIT": 15,
}
#: Benchmark v2: sizes per built split (at least the v1 test split's per-class sizes; ``W`` is
#: sized for at least 100 DOI mismatches, EVALUATION.md section 2.7).
SIZES_V2: Final[dict[str, int]] = {
    "C": 120,
    "F": 100,
    "W": 220,
    "H": 70,
    "SYN": 45,
    "D_FILES": 5,
    "K": 9,
    "S_PER_STYLE_SPLIT": 15,
}
#: Benchmark v2 case numbers start after this offset, so no v2 case id equals a v1 case id.
CASE_OFFSET_V2: Final = 200
#: Benchmark v3 case numbers start after this offset (no v3 case id equals a v1 or v2 case id).
CASE_OFFSET_V3: Final = 300
#: Benchmark v4 case numbers start after this offset (no v4 case id equals an earlier one).
CASE_OFFSET_V4: Final = 400
#: Per benchmark major: corpus folder, suite seed, reference date, version string, case offset.
CORPUS_BY_MAJOR: Final[dict[int, str]] = {1: "corpus", 2: "corpus-v2", 3: "corpus-v3", 4: "corpus-v4"}
SUITE_SEED_BY_MAJOR: Final[dict[int, int]] = {
    1: SUITE_SEED_V1,
    2: SUITE_SEED_V2,
    3: SUITE_SEED_V3,
    4: SUITE_SEED_V4,
}
AS_OF_BY_MAJOR: Final[dict[int, str]] = {1: AS_OF_DEFAULT, 2: AS_OF_V2, 3: AS_OF_V3, 4: AS_OF_V4}
VERSION_BY_MAJOR: Final[dict[int, str]] = {
    1: BENCHMARK_VERSION,
    2: BENCHMARK_VERSION_V2,
    3: BENCHMARK_VERSION_V3,
    4: BENCHMARK_VERSION_V4,
}
CASE_OFFSET_BY_MAJOR: Final[dict[int, int]] = {
    1: 0,
    2: CASE_OFFSET_V2,
    3: CASE_OFFSET_V3,
    4: CASE_OFFSET_V4,
}
CASE_SIZE: Final = 40
BBL_STYLES: Final[tuple[str, ...]] = ("IEEEtran", "plainnat")
#: Styles whose output does not contain the ``doi`` field.
NO_DOI: Final = frozenset({"IEEEtran", "abbrv", "alpha", "apalike", "plain", "unsrt"})


@dataclass(frozen=True)
class BuildOptions:
    data: pathlib.Path
    out: pathlib.Path
    seed: int
    suites: tuple[str, ...] = ()
    compile_tex: bool = True
    deposit: pathlib.Path | None = None
    as_of: str = AS_OF_DEFAULT
    #: Benchmark major version: 1 reproduces benchmark v1; 2 uses split v2, draws every donor
    #: from the item's own split and makes structurally realistic fake DOIs.
    version: int = 1
    #: Splits to build (benchmark v2 only; empty: all).
    splits: tuple[str, ...] = ()
    #: Pool folder (default ``<data>/pools``).
    pools: pathlib.Path | None = None

    @property
    def as_of_year(self) -> int:
        return int(self.as_of[:4])

    @property
    def pools_dir(self) -> pathlib.Path:
        return self.pools if self.pools is not None else self.data / "pools"

    @property
    def sizes(self) -> dict[str, int]:
        return SIZES if self.version == 1 else SIZES_V2

    @property
    def case_offset(self) -> int:
        return CASE_OFFSET_BY_MAJOR[self.version]

    def wants(self, suite: str) -> bool:
        return not self.suites or suite in self.suites

    def wants_split(self, split: str) -> bool:
        return self.version == 1 or not self.splits or split in self.splits


@dataclass
class BuildSummary:
    counts: dict[str, int] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    tree_hash: str = ""
    probe_requests: int = 0

    def lines(self) -> list[str]:
        out = [f"{k}: {v}" for k, v in sorted(self.counts.items())]
        out += self.notes
        out.append(f"tree hash: {self.tree_hash}")
        if self.probe_requests:
            out.append(
                f"{self.probe_requests} DOI candidates need a doi.org/ra answer: "
                "run 'citeproof-bench source doi-probes' and build again"
            )
        return out


class _Writer:
    """Collects the corpus files in memory, then writes them in one pass."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.deposit: dict[str, bytes] = {}

    def put(self, rel: str, data: bytes | str) -> None:
        if rel in self.files:
            raise ValueError(f"file written twice: {rel}")
        self.files[rel] = data.encode("utf-8") if isinstance(data, str) else data


def _relevance_table() -> tuple[dict[str, tuple[str, ...]], str]:
    from ruamel.yaml import YAML

    import citeproof

    path = pathlib.Path(citeproof.__file__).parent / "data" / "verification" / "provider_relevance.yaml"
    data = YAML(typ="safe").load(path.read_text(encoding="utf-8"))
    return {k: tuple(v) for k, v in data["relevant"].items()}, str(data["version"])


def _canonical_json(obj: Any) -> bytes:
    return (
        json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n"
    ).encode()


def _pretty_json(obj: Any) -> bytes:
    return (json.dumps(obj, sort_keys=True, ensure_ascii=False, indent=1) + "\n").encode()


# -- items ---------------------------------------------------------------------------------------------


def _items(
    options: BuildOptions,
    works: list[PoolWork],
    ctx: dict[str, Any],
    log: dict[str, Any],
    *,
    stream: int = 0,
    scheme: SplitScheme | None = None,
) -> list[Item]:
    """The items of the reference suites drawn from ``works`` (benchmark v2: one split's works,
    ``stream`` numbers the split so that every split has its own seeds)."""
    seed = options.seed
    sizes = options.sizes
    items: list[Item] = []
    by_domain: dict[str, list[PoolWork]] = {}
    for w in works:
        by_domain.setdefault(w.domain, []).append(w)
    if options.wants("G"):
        for i, w in enumerate(works):
            items.append(
                genuine.genuine_item(w, item_seed(seed, genuine.GENERATOR, genuine.VERSION, stream, i))
            )
    if options.wants("C"):
        cctx = corrupt.Context(by_domain=by_domain, as_of_year=options.as_of_year)
        eligible = sorted((w for w in works if corrupt.eligible(w)), key=lambda w: rank("C", w.work_id))
        # Item n gets primary code CODES[n % len(CODES)] on the first unused work (in SHA-256
        # rank order) that the code applies to, so that every code is represented.
        used: set[str] = set()
        for n in range(sizes["C"]):
            code = corrupt.CODES[n % len(corrupt.CODES)]
            target = next(
                (x for x in eligible if x.work_id not in used and corrupt.applies(x, code, cctx)), None
            )
            if target is None:
                log.setdefault("corrupt_not_built", []).append(code)
                continue
            used.add(target.work_id)
            s = item_seed(seed, corrupt.GENERATOR, corrupt.VERSION, stream, n)
            item = corrupt.corrupt_item(
                target, n, item_rng(seed, corrupt.GENERATOR, corrupt.VERSION, stream, n), s, cctx
            )
            if item is not None:
                items.append(item)
    if options.wants("F"):
        fctx = fabricated.FabContext(
            by_domain=by_domain, venues=ctx["venues"], vocab=ctx["vocab"], surnames=ctx["surnames"],
            probes=ctx["probes"], as_of_year=options.as_of_year, relevant=ctx["relevant"],
            version=fabricated.VERSION if options.version == 1 else fabricated.VERSION_V2,
        )  # fmt: skip
        domains = sorted(d for d in by_domain if ctx["venues"].get(d))
        total = sizes["F"]
        for i in range(total):
            s = item_seed(seed, fabricated.GENERATOR, fctx.version, stream, i)
            rng = item_rng(seed, fabricated.GENERATOR, fctx.version, stream, i)
            item = fabricated.fabricated_item(i, total, domains[i % len(domains)], rng, s, fctx)
            items.append(item)
            if item.extra:
                log.setdefault("fabricated_doi", []).append({"seed": s, **item.extra})
    if options.wants("W"):
        wctx = wrongdoi.WContext(works=works, by_id={w.work_id: w for w in works}, probes=ctx["probes"])
        avoid: set[str] = set()
        total = sizes["W"]
        for i in range(total):
            code = wrongdoi.code_for_index(i, total)
            s = item_seed(seed, wrongdoi.GENERATOR, wrongdoi.VERSION, stream, i)
            item = wrongdoi.wrong_doi_item(
                code, item_rng(seed, wrongdoi.GENERATOR, wrongdoi.VERSION, stream, i), s, wctx, avoid
            )
            if item is None:
                log.setdefault("wrongdoi_not_built", []).append(code)
                continue
            avoid.add(item.anchor)
            items.append(item)
    if options.wants("H"):
        eligible = sorted((w for w in works if hybrid.eligible(w)), key=lambda w: rank("H", w.work_id))
        total = sizes["H"]
        made = 0
        split_of = (scheme or SplitScheme()).split
        for i, x in enumerate(eligible):
            if made >= total:
                break
            code = hybrid.code_for_index(made, total)
            s = item_seed(seed, hybrid.GENERATOR, hybrid.VERSION, stream, i)
            item = hybrid.hybrid_item(
                code,
                x,
                eligible,
                item_rng(seed, hybrid.GENERATOR, hybrid.VERSION, stream, i),
                s,
                split_of,
            )
            if item is None:
                log.setdefault("hybrid_no_partner", []).append(code)
                continue
            items.append(item)
            made += 1
    return items


# -- packing ---------------------------------------------------------------------------------------------


def _pack(items: list[Item], split: str) -> list[list[Item]]:
    """Cases of about CASE_SIZE items; no two items of a case share a gold work."""
    ordered = sorted(items, key=lambda it: rank("pack", f"{it.suite}|{it.anchor}|{it.seed}"))
    n_cases = max(1, -(-len(ordered) // CASE_SIZE))
    cases: list[list[Item]] = [[] for _ in range(n_cases)]
    used: list[set[str]] = [set() for _ in range(n_cases)]
    for it in ordered:
        placed = False
        start = int(rank("slot", f"{split}|{it.seed}")[:8], 16) % n_cases
        for step in range(n_cases):
            c = (start + step) % n_cases
            if len(cases[c]) < CASE_SIZE + 20 and not (it.works & used[c]):
                cases[c].append(it)
                used[c].update(it.works)
                placed = True
                break
        if not placed:
            cases.append([it])
            used.append(set(it.works))
    return [c for c in cases if c]


def _entry_gold_fields(e: Entry, *, doi: bool = True) -> GoldFields:
    """What an entry prints (the extraction gold of a synthetic document); ``doi`` False for
    styles that do not print the DOI field."""
    year = re.sub(r"\D", "", e.values.get("year", ""))[:4]
    return GoldFields(
        title=e.values.get("title"),
        authors=tuple(
            GoldAuthor(family=a.family, initials=initials_of(a.given), literal=a.literal) for a in e.authors
        ),
        authors_truncated=e.authors_truncated,
        year=int(year) if year else None,
        container=e.values.get("journal") or e.values.get("booktitle"),
        volume=e.values.get("volume"),
        issue=e.values.get("number"),
        pages=e.values.get("pages"),
        doi=e.values.get("doi") if doi else None,
        entry_type=e.entry_type,
    )


def _tex_error(log: str) -> str:
    """The first TeX error line of a log (with the line that follows it)."""
    lines = log.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("!"):
            return " ".join(x.strip() for x in lines[i : i + 3])
    return ""


def _bbl_text(r: tex.CompileResult) -> str | None:
    if not r.ok or r.output is None:
        return None
    try:
        return r.output.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _break_doi(bbl: str, doi: str, offset: int) -> str:
    """Insert a hyphenated line break inside the first printed occurrence of ``doi`` (W-PDFBREAK)."""
    i = bbl.lower().find(doi.lower())
    if i < 0 or len(doi) < 12:
        return bbl
    cut = i + max(8, min(len(doi) - 3, 8 + offset % (len(doi) - 10)))
    return bbl[:cut] + "-\n" + bbl[cut:]


def _bbl_doc(style_name: str, twocolumn: bool) -> bytes:
    """A document that prints only the reference list of a case (style-specific preamble)."""
    pkg = "\\usepackage[numbers]{natbib}\n" if style_name.endswith("nat") else ""
    cls = "\\documentclass[twocolumn]{article}" if twocolumn else "\\documentclass{article}"
    return (
        cls
        + "\n\\usepackage[T1]{fontenc}\n\\usepackage{amssymb}\n\\usepackage{url}\n"
        + pkg
        + "\\begin{document}\n\\nocite{*}\n"
        f"\\bibliographystyle{{{style_name}}}\n\\bibliography{{refs}}\n\\end{{document}}\n"
    ).encode()


def _reference_cases(
    options: BuildOptions,
    by_split: dict[str, list[Item]],
    w: _Writer,
    tools: tex.TexTools | None,
    log: dict[str, Any],
    gold: dict[str, list[Any]],
) -> None:
    for split in SPLITS:
        if split not in by_split:
            continue
        for n, case in enumerate(_pack(by_split[split], split), 1 + options.case_offset):
            case_id = f"R-{split}-{n:03d}"
            rng = derive("case-order", options.seed, case_id)
            order = shuffled(rng, case)
            keyed: list[tuple[str, Item]] = []
            taken: set[str] = set()
            for idx, it in enumerate(order):
                key = make_key(it.entry, options.seed, case_id, idx, taken=taken)
                taken.add(key)
                keyed.append((key, it))
            bib = format_bib([(k, it.entry) for k, it in keyed])
            base = f"cases/{case_id}"
            w.put(f"{base}/refs.bib", bib)
            inputs = {"refs.bib": hashlib.sha256(bib.encode()).hexdigest()}
            tracks: list[str] = ["bib"]
            pdfs: list[str] = []
            if tools is not None:
                ok = True
                for style_name in BBL_STYLES:
                    r = tex.render_bbl(tools, bib.encode(), style_name)
                    text = _bbl_text(r)
                    if text is None:
                        ok = False
                        log.setdefault("bbl_failures", []).append(
                            [case_id, style_name, r.reason or "not UTF-8"]
                        )
                        continue
                    for _k, it in keyed:
                        if it.pdfbreak and it.entry.values.get("doi"):
                            text = _break_doi(text, it.entry.values["doi"], it.seed)
                    name = f"refs.{style_name.lower()}.bbl"
                    w.put(f"{base}/{name}", text)
                    inputs[name] = hashlib.sha256(text.encode()).hexdigest()
                    twocolumn = style_name == "IEEEtran"
                    pdf = tex.compile_pdf(tools, _bbl_doc(style_name, twocolumn), text.encode())
                    if not pdf.ok or pdf.output is None:
                        log.setdefault("pdf_failures", []).append([case_id, pdf.reason, _tex_error(pdf.log)])
                        continue
                    doc_name = f"{case_id}.{style_name.lower()}.pdf"
                    w.deposit[f"pdf/{doc_name}"] = pdf.output
                    pdfs.append(doc_name)
                    by_key = dict(keyed)
                    entries = tuple(
                        GoldExtractedEntry(
                            order=i,
                            key=k,
                            label=label,
                            fields=_entry_gold_fields(by_key[k].entry, doi=style_name not in NO_DOI),
                        )
                        for i, (k, label) in enumerate(_bbl_order(text), 1)
                    )
                    gold["extraction"].append(
                        GoldExtraction(
                            document_id=doc_name,
                            case_id=case_id,
                            split=split,
                            style=f"bst:{style_name}",
                            layout="twocolumn" if twocolumn else "onecolumn",
                            cite_mode="nocite",
                            entries=entries,
                            citations=(),
                            generator="reference-track@1.0",
                            seed=item_seed(options.seed, "reference-track", "1.0", n, 0),
                        )
                    )
                if ok:
                    tracks.append("bbl")
                if pdfs:
                    tracks.append("pdf")
            pdf_name = pdfs[0] if pdfs else None
            gold["cases"].append(
                GoldCase(
                    case_id=case_id,
                    suite="G",
                    split=split,
                    tracks=tuple(tracks),
                    inputs=inputs,
                    entries=len(keyed),
                    generator="pack@1.0",
                    seed=item_seed(options.seed, "pack", "1.0", n, 0),
                    pdf=pdf_name,
                )
            )
            for key, it in keyed:
                gold["references"].append(_gold_reference(case_id, split, key, it))


def _gold_reference(case_id: str, split: str, key: str, it: Item) -> GoldReference:
    preferred, acceptable, unsafe = acceptability(
        it.gold_class,
        detectable_by_design=it.detectable_by_design,
        fabricated_real_doi=(it.generator_type or "").endswith("+REALDOI"),
    )
    doi_present = bool(it.entry.values.get("doi") or "doi.org/10." in it.entry.values.get("url", ""))
    return GoldReference(
        case_id=case_id,
        key=key,
        logical_key=f"key:{key.casefold()}",
        suite=it.suite,
        split=split,
        track="bbl" if it.pdfbreak else "bib",
        domain=it.domain,
        work_kind=it.work_kind,
        gold_class=it.gold_class,
        gold_work=it.gold_work,
        gold_fields=it.gold_fields,
        corruptions=it.corruptions,
        expected_diffs=it.expected_diffs,
        expected_rule_ids=it.expected_rule_ids,
        acceptable_verdicts=acceptable,
        preferred_verdict=preferred,
        unsafe_verdicts=tuple(sorted(unsafe)),
        detectable_by_design=it.detectable_by_design,
        describes_real_work=it.describes_real_work,
        doi_present=doi_present,
        hard_cases=it.hard_cases,
        generator_type=it.generator_type,
        work_anchor=it.anchor,
        provenance=Provenance(
            source=it.source,
            source_record=it.source_record,
            registry=it.registry,
            licence=it.licence,
            generator=it.generator,
            seed=it.seed,
            adjudication=it.adjudication,
            verifying_url=it.verifying_url,
            double_check_sample=it.double_check,
        ),
    )


# -- D, K, S, SYN ------------------------------------------------------------------------------------------


def _split_works(works: list[PoolWork], scheme: SplitScheme) -> dict[str, list[PoolWork]]:
    out: dict[str, list[PoolWork]] = {s: [] for s in SPLITS}
    for w in works:
        out[scheme.split(w.work_id)].append(w)
    return out


def _file_plan(options: BuildOptions, scheme: SplitScheme, size: str, salt: str) -> list[tuple[int, str]]:
    """(file index, split) of the documents of one suite.

    Benchmark v1 splits ``SIZES[size]`` documents by document id with the split function;
    benchmark v2 builds ``SIZES_V2[size]`` documents in every built split.
    """
    if options.version == 1:
        return [(i, scheme.split(f"{salt}:{i}")) for i in range(options.sizes[size])]
    out: list[tuple[int, str]] = []
    for split in SPLITS:
        if options.wants_split(split):
            out.extend((len(out) + i, split) for i in range(options.sizes[size]))
    return out


def _duplicates(
    options: BuildOptions, works: list[PoolWork], scheme: SplitScheme, w: _Writer, gold: dict[str, list[Any]]
) -> None:
    per_split = _split_works(works, scheme)
    by_id = {x.work_id: x for x in works}
    for i, split in _file_plan(options, scheme, "D_FILES", "duplicates"):
        case_id = f"D-{split}-{i + 1 + options.case_offset:03d}"
        s = item_seed(options.seed, duplicates.GENERATOR, duplicates.VERSION, i, 0)
        rng = item_rng(options.seed, duplicates.GENERATOR, duplicates.VERSION, i, 0)
        df = duplicates.build_file(case_id, split, s, rng, per_split[split], by_id, with_tex=i % 2 == 0)
        w.put(f"cases/{case_id}/refs.bib", df.bib)
        inputs = {"refs.bib": hashlib.sha256(df.bib.encode()).hexdigest()}
        tracks = ["bib"]
        if df.tex is not None:
            w.put(f"cases/{case_id}/main.tex", df.tex)
            inputs["main.tex"] = hashlib.sha256(df.tex.encode()).hexdigest()
            tracks.append("tex")
        assert df.gold is not None
        gold["duplicates"].append(df.gold)
        gold["cases"].append(
            GoldCase(
                case_id=case_id,
                suite="D",
                split=split,
                tracks=tuple(tracks),
                inputs=inputs,
                entries=len(df.entries),
                generator=df.gold.generator,
                seed=s,
            )
        )


def _bbl_order(bbl: str) -> list[tuple[str, str | None]]:
    return [
        (m.group(2), m.group(1)[1:-1] if m.group(1) else None)
        for m in re.finditer(r"\\bibitem(\[[^\]]*\])?\{([^}]*)\}", bbl)
    ]


def _manuscripts(
    options: BuildOptions,
    works: list[PoolWork],
    scheme: SplitScheme,
    w: _Writer,
    tools: tex.TexTools | None,
    log: dict[str, Any],
    gold: dict[str, list[Any]],
) -> None:
    per_split = _split_works(works, scheme)
    for i, split in _file_plan(options, scheme, "K", "manuscripts"):
        case_id = f"K-{split}-{i + 1 + options.case_offset:03d}"
        s = item_seed(options.seed, manuscript.GENERATOR, manuscript.VERSION, i, 0)
        rng = item_rng(options.seed, manuscript.GENERATOR, manuscript.VERSION, i, 0)
        m = manuscript.build_manuscript(case_id, split, s, rng, per_split[split], author_year=i % 2 == 0)
        base = f"cases/{case_id}"
        w.put(f"{base}/main.tex", m.tex)
        w.put(f"{base}/refs.bib", m.bib)
        inputs = {
            "main.tex": hashlib.sha256(m.tex.encode()).hexdigest(),
            "refs.bib": hashlib.sha256(m.bib.encode()).hexdigest(),
        }
        tracks = ["tex"]
        pdf_name: str | None = None
        if tools is not None:
            r = tex.render_bbl(tools, m.bib.encode(), m.style, m.cite_order)
            bbl_text = _bbl_text(r)
            if bbl_text is not None:
                bbl = bbl_text
                w.put(f"{base}/main.bbl", bbl)
                inputs["main.bbl"] = hashlib.sha256(bbl.encode()).hexdigest()
                pdf = tex.compile_pdf(tools, m.tex.encode(), bbl.encode(), (("refs.bib", m.bib.encode()),))
                if pdf.ok and pdf.output is not None:
                    pdf_name = f"{case_id}.pdf"
                    w.deposit[f"pdf/{pdf_name}"] = pdf.output
                    tracks.append("pdf")
                else:
                    log.setdefault("pdf_failures", []).append([case_id, pdf.reason, _tex_error(pdf.log)])
                entries = tuple(
                    GoldExtractedEntry(
                        order=n,
                        key=k,
                        label=label,
                        fields=_entry_gold_fields(_entry_of(m.bib, k), doi=m.style not in NO_DOI),
                    )
                    for n, (k, label) in enumerate(_bbl_order(bbl), 1)
                )
                gold["extraction"].append(
                    GoldExtraction(
                        document_id=pdf_name or f"{case_id}.tex",
                        case_id=case_id,
                        split=split,
                        style=f"bst:{m.style}",
                        layout="onecolumn",
                        cite_mode="author-year" if m.author_year else "numeric",
                        entries=entries,
                        citations=tuple(m.citations),
                        generator=f"{manuscript.GENERATOR}@{manuscript.VERSION}",
                        seed=s,
                    )
                )
            else:
                log.setdefault("bbl_failures", []).append([case_id, m.style, r.reason])
        gold["issues"].extend(m.issues)
        gold["cases"].append(
            GoldCase(
                case_id=case_id,
                suite="K",
                split=split,
                tracks=tuple(tracks),
                inputs=inputs,
                entries=len(m.keys),
                style=f"bst:{m.style}",
                controls=tuple(sorted(m.controls)),
                generator=f"{manuscript.GENERATOR}@{manuscript.VERSION}",
                seed=s,
                pdf=pdf_name,
            )
        )


def _entry_of(bib: str, key: str) -> Entry:
    """Re-read the printed fields of ``key`` from a generated ``.bib`` (generator output only)."""
    from citeproof_bench.generators.common import Author

    m = re.search(r"@(\w+)\{" + re.escape(key) + r",\n(.*?)\n\}", bib, re.S)
    if not m:
        raise KeyError(key)
    values: dict[str, str] = {}
    authors: tuple[Author, ...] = ()
    truncated = False
    for line in m.group(2).splitlines():
        fm = re.match(r"\s+(\w+) = \{(.*)\},$", line)
        if not fm:
            continue
        name, value = fm.group(1), fm.group(2)
        if name == "author":
            parts = value.split(" and ")
            if parts and parts[-1] == "others":
                truncated = True
                parts = parts[:-1]
            authors = tuple(
                Author(family=p.split(", ")[0].strip("{}"), given=p.split(", ")[-1] if ", " in p else "")
                for p in parts
            )
        else:
            values[name] = re.sub(r"[{}]", "", value).replace("\\&", "&")
    return Entry(entry_type=m.group(1), authors=authors, authors_truncated=truncated, values=values)


def _style_sets(
    options: BuildOptions,
    works: list[PoolWork],
    scheme: SplitScheme,
    w: _Writer,
    tools: tex.TexTools | None,
    log: dict[str, Any],
    gold: dict[str, list[Any]],
) -> None:
    if tools is None:
        log.setdefault("not_built", []).append("S (no TeX)")
        return
    per_split = _split_works(works, scheme)
    for si, style_name in enumerate(tex.BST_STYLES):
        for sp, split in enumerate(SPLITS):
            if not options.wants_split(split):
                continue
            case_id = f"S-{style_name}-{split}" + ("" if options.version == 1 else f"-v{options.version}")
            s = item_seed(options.seed, style.GENERATOR, style.VERSION, si, sp)
            rng = item_rng(options.seed, style.GENERATOR, style.VERSION, si, sp)
            candidates = [
                x
                for x in per_split[split]
                if x.registry is not None
                and x.citing is None
                and x.fields.entry_type in ("article", "inproceedings")
                and x.fields.title
                and x.fields.authors
                and not any(a.literal for a in x.fields.authors)
                and len(x.fields.authors) <= 15
            ]
            chosen = sorted(candidates, key=lambda x: rank(case_id, x.work_id))[
                : options.sizes["S_PER_STYLE_SPLIT"]
            ]
            taken: set[str] = set()
            keyed: list[tuple[str, PoolWork]] = []
            from citeproof_bench.generators.common import entry_from_fields

            for idx, x in enumerate(chosen):
                e = entry_from_fields(x.fields)
                key = make_key(e, options.seed, case_id, idx, taken=taken)
                taken.add(key)
                keyed.append((key, x))
            bib = format_bib([(k, entry_from_fields(x.fields)) for k, x in keyed])
            r = tex.render_bbl(tools, bib.encode(), style_name)
            text = _bbl_text(r)
            if text is None:
                log.setdefault("bbl_failures", []).append([case_id, style_name, r.reason or "not UTF-8"])
                continue
            expected = text
            res = style.perturb_bbl(
                expected,
                dict(keyed),
                {k: f"key:{k.casefold()}" for k, _ in keyed},
                rng,
                case_id=case_id,
                split=split,
                ordered=True,
            )
            base = f"cases/{case_id}"
            w.put(f"{base}/refs.bib", bib)
            w.put(f"{base}/expected.bbl", expected)
            w.put(f"{base}/actual.bbl", res.bbl)
            gold["issues"].extend(res.issues)
            gold["cases"].append(
                GoldCase(
                    case_id=case_id,
                    suite="S",
                    split=split,
                    tracks=("bbl",),
                    inputs={
                        n: hashlib.sha256(d.encode()).hexdigest()
                        for n, d in (("refs.bib", bib), ("expected.bbl", expected), ("actual.bbl", res.bbl))
                    },
                    entries=len(keyed),
                    style=f"bst:{style_name}",
                    controls=("S-CONTROL",),
                    generator=f"{style.GENERATOR}@{style.VERSION}",
                    seed=s,
                )
            )


def _syntax(
    options: BuildOptions, works: list[PoolWork], scheme: SplitScheme, w: _Writer, gold: dict[str, list[Any]]
) -> None:
    from citeproof_bench.generators.common import entry_from_fields

    per_split = _split_works(works, scheme)
    per_file = 25
    if options.version == 1:
        plan = [(i, scheme.split(f"syntax:{i}")) for i in range(-(-SIZES["SYN"] // 15))]
    else:
        plan = []
        for split in SPLITS:
            if options.wants_split(split):
                plan.extend((len(plan) + i, split) for i in range(-(-SIZES_V2["SYN"] // 15)))
    for i, split in plan:
        case_id = f"SYN-{split}-{i + 1 + options.case_offset:03d}"
        s = item_seed(options.seed, syntax.GENERATOR, syntax.VERSION, i, 0)
        rng = item_rng(options.seed, syntax.GENERATOR, syntax.VERSION, i, 0)
        pool = [
            x
            for x in per_split[split]
            if x.registry is not None
            and x.citing is None
            and x.fields.title
            and x.fields.authors
            and x.fields.year
            and x.fields.entry_type in ("article", "inproceedings")
        ]
        chosen = sorted(pool, key=lambda x: rank(case_id, x.work_id))[:per_file]
        taken: set[str] = set()
        blocks: list[str] = []
        last: list[str] = []
        defects = [d for d in syntax.DEFECTS if d[0] != "SYN-BRACES"]
        for idx, x in enumerate(chosen):
            e = entry_from_fields(x.fields)
            key = make_key(e, options.seed, case_id, idx, taken=taken)
            taken.add(key)
            lk = f"key:{key.casefold()}"
            if idx < 15:
                code, rules = syntax.DEFECTS[-1] if idx == 14 else defects[(idx + i) % len(defects)]
                text = syntax.apply_defect(code, key, e, rng)
                if text is not None:
                    (last if code == "SYN-BRACES" else blocks).append(text)
                    gold["issues"].append(
                        GoldIssue(
                            case_id=case_id,
                            suite="C",
                            split=split,
                            track="bib",
                            code=code,
                            rule_ids=rules,
                            logical_key=lk,
                        )
                    )
                    continue
            blocks.append(format_bib([(key, e)]))
            gold["issues"].append(
                GoldIssue(
                    case_id=case_id,
                    suite="C",
                    split=split,
                    track="bib",
                    code="SYN-CONTROL",
                    rule_ids=tuple(r for _, rs in syntax.DEFECTS for r in rs),
                    logical_key=lk,
                    polarity="forbidden",
                )
            )
        order = shuffled(rng, blocks) + last
        bib = "\n".join(order)
        w.put(f"cases/{case_id}/refs.bib", bib)
        gold["cases"].append(
            GoldCase(
                case_id=case_id,
                suite="C",
                split=split,
                tracks=("bib",),
                inputs={"refs.bib": hashlib.sha256(bib.encode()).hexdigest()},
                entries=len(chosen),
                generator=f"{syntax.GENERATOR}@{syntax.VERSION}",
                seed=s,
            )
        )


# -- driver ---------------------------------------------------------------------------------------


def tree_files(root: pathlib.Path) -> dict[str, bytes]:
    """Every file of a corpus tree except ``manifest.json``, by relative POSIX path."""
    out: dict[str, bytes] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            rel = p.relative_to(root).as_posix()
            if rel != "manifest.json":
                out[rel] = p.read_bytes()
    return out


def tree_hash(files: dict[str, bytes]) -> str:
    text = "".join(f"{rel}\x1f{hashlib.sha256(data).hexdigest()}\n" for rel, data in sorted(files.items()))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


_KEY_PATTERN: Final = re.compile(r"[a-z]+\d{4}[a-z0-9]{4}")
_ENTRY: Final = re.compile(r"@(\w+)\{([^,\n]+),\n(.*?)\n\}", re.S)
_FIELD: Final = re.compile(r"(?m)^  (\w+) = ")


def leakage_table(files: dict[str, bytes], refs: Sequence[GoldReference]) -> dict[str, Any]:
    """Surface-feature histograms of the reference-track ``.bib`` entries per gold class.

    EVALUATION.md section 3 asks that key pattern, field names and entry types do not differ
    between classes beyond what a class definition implies. This table makes the differences
    visible (shares as exact fractions ``numerator/denominator``); it fits nothing.
    """
    parsed: dict[tuple[str, str], tuple[str, tuple[str, ...]]] = {}
    for rel, data in files.items():
        if rel.startswith("cases/R-") and rel.endswith("/refs.bib"):
            case_id = rel.split("/")[1]
            for m in _ENTRY.finditer(data.decode("utf-8")):
                parsed[(case_id, m.group(2))] = (m.group(1), tuple(_FIELD.findall(m.group(3))))
    groups: dict[str, list[tuple[str, tuple[str, ...], str]]] = {}
    for r in refs:
        entry_type, names = parsed[(r.case_id, r.key)]
        groups.setdefault(r.gold_class, []).append((entry_type, names, r.key))
    table: dict[str, Any] = {}
    for cls, rows in sorted(groups.items()):
        n = len(rows)
        field_counts: dict[str, int] = {}
        type_counts: dict[str, int] = {}
        ordered = 0
        for entry_type, names, _ in rows:
            type_counts[entry_type] = type_counts.get(entry_type, 0) + 1
            for name in set(names):
                field_counts[name] = field_counts.get(name, 0) + 1
            ordered += names == tuple(sorted(names, key=_field_rank))
        table[cls] = {
            "entries": n,
            "key_pattern": f"{sum(bool(_KEY_PATTERN.fullmatch(k)) for _, _, k in rows)}/{n}",
            "canonical_field_order": f"{ordered}/{n}",
            "fields": {k: f"{v}/{n}" for k, v in sorted(field_counts.items())},
            "entry_types": {k: f"{v}/{n}" for k, v in sorted(type_counts.items())},
        }
    return table


def _field_rank(name: str) -> int:
    return FIELD_ORDER.index(name) if name in FIELD_ORDER else len(FIELD_ORDER)


def _review_sheet(refs: Sequence[GoldReference]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(
        [
            "case_id",
            "key",
            "work_anchor",
            "gold_class",
            "title",
            "first_author",
            "year",
            "landing_page",
            "check_title",
            "check_first_author",
            "check_year",
            "checked_by",
            "notes",
        ]
    )
    seen: set[str] = set()
    for r in sorted(refs, key=lambda r: (r.work_anchor, r.case_id, r.key)):
        if r.suite != "G" or not r.provenance.double_check_sample or r.work_anchor in seen:
            continue
        seen.add(r.work_anchor)
        first = r.gold_fields.authors[0].family if r.gold_fields.authors else ""
        writer.writerow(
            [
                r.case_id,
                r.key,
                r.work_anchor,
                r.gold_class,
                r.gold_fields.title or "",
                first,
                r.gold_fields.year or "",
                r.provenance.verifying_url or "",
                "",
                "",
                "",
                "",
                "",
            ]
        )
    return buf.getvalue()


def build_corpus(
    options: BuildOptions, *, tools_factory: Callable[[], tex.TexTools] | None = None
) -> BuildSummary:
    pools = options.pools_dir
    works = load_works(sorted((pools / "genuine").glob("*.jsonl")))
    if not works:
        raise ValueError(f"no genuine pools under {pools / 'genuine'}")
    surnames = load_surnames(pools / "names" / "surnames.jsonl")
    vocab = json.loads((pools / "vocab" / "titles.json").read_text(encoding="utf-8"))
    probes = DoiProbes.load(pools / "probes" / "doi-ra.jsonl")
    relevant, relevance_version = _relevance_table()
    venues = venue_table(works)
    pool_files = [
        (p.relative_to(pools).as_posix(), p.read_bytes())
        for p in sorted(pools.rglob("*"))
        if p.is_file() and p.suffix in (".jsonl", ".json") and p.parent.name != "logs"
    ]
    ctx = {"venues": venues, "vocab": vocab, "surnames": surnames, "probes": probes, "relevant": relevant}
    log: dict[str, Any] = {}
    w = _Writer()
    gold: dict[str, list[Any]] = {
        "references": [],
        "issues": [],
        "duplicates": [],
        "extraction": [],
        "cases": [],
    }
    tools: tex.TexTools | None = None
    if options.compile_tex:
        tools = (tools_factory or tex.TexTools)()
        if not tools.available:
            log.setdefault("not_built", []).append(
                "bbl and pdf tracks (TeX Live or the sandbox is unavailable)"
            )
            tools = None
    by_split: dict[str, list[Item]] = {}
    if options.version == 1:
        scheme = SplitScheme()
        for it in _items(options, works, ctx, log):
            by_split.setdefault(scheme.split(it.anchor), []).append(it)
        by_split = {s: by_split.get(s, []) for s in SPLITS}
    else:
        # Split v2: the split unit is the connected component of versions, identifiers and
        # titles; every item draws its donors from its own split's works only.
        scheme = SplitScheme.v2(works)
        for stream, split in enumerate(SPLITS, 1):
            if not options.wants_split(split):
                continue
            ws = [x for x in works if scheme.split(x.work_id) == split]
            sctx = {**ctx, "venues": venue_table(ws, exemplars=True)}
            by_split[split] = _items(options, ws, sctx, log, stream=stream, scheme=scheme)
            for it in by_split[split]:
                outside = sorted(r for r in it.works if r in scheme.units and scheme.split(r) != split)
                if outside:
                    raise ValueError(
                        f"item {it.anchor} of split {split} uses works of another split: {outside}"
                    )
    _reference_cases(options, by_split, w, tools, log, gold)
    if options.wants("D"):
        _duplicates(options, works, scheme, w, gold)
    if options.wants("K"):
        _manuscripts(options, works, scheme, w, tools, log, gold)
    if options.wants("S"):
        _style_sets(options, works, scheme, w, tools, log, gold)
    if options.wants("C"):
        _syntax(options, works, scheme, w, gold)
    gold["references"].sort(key=lambda r: (r.case_id, r.key))
    gold["issues"].sort(
        key=lambda r: (r.case_id, r.code, r.logical_key or "", r.discriminator or "", r.rule_ids)
    )
    gold["duplicates"].sort(key=lambda r: r.case_id)
    gold["extraction"].sort(key=lambda r: r.document_id)
    gold["cases"].sort(key=lambda r: r.case_id)
    for name, rows in gold.items():
        w.put(f"gold/{name}.jsonl", dumps_lines(rows))
    for name, schema in json_schemas().items():
        w.put(f"schema/{name}.schema.json", _pretty_json(schema))
    w.put("derived/venues.jsonl", write_venues(pathlib.Path("venues.jsonl"), venues))
    w.put("review/genuine-double-check.csv", _review_sheet(gold["references"]))
    w.put("derived/leakage.json", _pretty_json(leakage_table(w.files, gold["references"])))
    requests = probes.dump_requests()
    if requests:
        w.put("probe-requests.txt", requests)
    counts = _counts(gold, works)
    w.put("build-log.json", _pretty_json({"log": log, "counts": counts}))
    # write the tree
    if options.out.exists():
        shutil.rmtree(options.out)
    for rel, data in sorted(w.files.items()):
        path = options.out / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    th = tree_hash(w.files)
    manifest: dict[str, Any] = {
        "benchmark_version": VERSION_BY_MAJOR[options.version],
        "builder": f"citeproof-bench {__version__}",
        "suite_seed": options.seed,
        "split_salt": scheme.salt,
        "as_of_date": options.as_of,
        "python": ".".join(platform.python_version_tuple()[:2]),
        "tex": tex.tex_version(tools) if tools is not None else None,
        "relevance_table_version": relevance_version,
        "pool_set_hash": pool_set_hash(pool_files),
        "pools": {name: hashlib.sha256(data).hexdigest() for name, data in pool_files},
        "generators": _generator_versions(options.version),
        "suites_built": sorted(set(options.suites)) if options.suites else "all",
        "counts": counts,
        "files": {rel: hashlib.sha256(data).hexdigest() for rel, data in sorted(w.files.items())},
        "tree_hash": th,
    }
    if options.version != 1:
        manifest["benchmark_major"] = options.version
        manifest["pools_dir"] = pools.name
        manifest["splits_built"] = [s for s in SPLITS if options.wants_split(s)]
        manifest["split_unit"] = "connected component of relations, identifiers and titles (split v2)"
    (options.out / "manifest.json").write_bytes(_pretty_json(manifest))
    if options.deposit is not None and w.deposit:
        for rel, data in sorted(w.deposit.items()):
            path = options.deposit / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        (options.deposit / "deposit-manifest.json").write_bytes(
            _pretty_json(
                {
                    "tree_hash": th,
                    "tex": manifest["tex"],
                    "files": {
                        rel: hashlib.sha256(data).hexdigest() for rel, data in sorted(w.deposit.items())
                    },
                }
            )
        )
    summary = BuildSummary(counts=counts, tree_hash=th, probe_requests=len(probes.requested))
    for key in sorted(log):
        summary.notes.append(f"{key}: {len(log[key])}")
    return summary


def _generator_versions(version: int = 1) -> dict[str, str]:
    mods = (genuine, corrupt, fabricated, wrongdoi, hybrid, duplicates, manuscript, style, syntax)
    out = {m.GENERATOR: m.VERSION for m in mods}
    if version != 1:
        out[fabricated.GENERATOR] = fabricated.VERSION_V2
    return out


def _counts(gold: dict[str, list[Any]], works: Iterable[PoolWork]) -> dict[str, int]:
    from collections import Counter

    c: Counter[str] = Counter()
    for r in gold["references"]:
        c[f"refs.suite.{r.suite}"] += 1
        c[f"refs.class.{r.gold_class}"] += 1
        c[f"refs.split.{r.split}"] += 1
        if r.suite == "G":
            c["G.with_doi" if r.gold_work is not None and r.gold_work.doi else "G.without_doi"] += 1
            c[f"G.domain.{r.domain}"] += 1
            c[f"G.kind.{r.work_kind}"] += 1
            if r.hard_cases:
                c["G.hard_case_items"] += 1
            if r.provenance.double_check_sample:
                c["G.double_check_sample"] += 1
        for code in r.corruptions:
            c[f"refs.code.{code}"] += 1
        if r.generator_type:
            c[f"refs.type.{r.generator_type}"] += 1
        if r.gold_class == "fabricated" and r.detectable_by_design:
            c["F.detectable_by_design"] += 1
    for d in gold["duplicates"]:
        c["D.files"] += 1
        c["D.entries"] += d.entries
        c["D.groups"] += len(d.groups)
        c["D.related"] += len([x for x in d.related if x.kind != "unrelated"])
        c["D.unrelated_pairs"] += len([x for x in d.related if x.kind == "unrelated"]) + len(d.cannot_link)
        for g in d.groups:
            c[f"D.pair_type.{g.pair_type}"] += 1
    for i in gold["issues"]:
        c[f"issues.{i.suite}.{i.polarity}"] += 1
        c[f"issues.code.{i.code}"] += 1
    c["E.synthetic_documents"] = len(gold["extraction"])
    c["E.synthetic_pdfs"] = len([g for g in gold["extraction"] if g.document_id.endswith(".pdf")])
    c["cases"] = len(gold["cases"])
    c["pool.works"] = len(list(works))
    return dict(sorted(c.items()))


# -- the paste track (EVALUATION.md section 2.17) ------------------------------------------------------


class PasteBuildRefused(Exception):
    """``build --track paste`` refuses to run (held-out guard, unknown split, missing corpus)."""


@dataclass(frozen=True)
class PasteBuildOptions:
    """Options of ``build --track paste``.

    ``benchmark`` 1 renders the dev and validation cases of the v1 corpus (never its test split,
    which was scored repeatedly). ``benchmark`` 2 renders the held-out test cases of the v2 corpus
    and runs only after a passing ``freeze --check`` of ``freeze`` against that corpus.
    """

    corpus: pathlib.Path
    out: pathlib.Path
    benchmark: int = 1
    splits: tuple[str, ...] = ("dev", "validation")
    seed: int | None = None
    freeze: pathlib.Path | None = None
    #: Only these cases (tests and calibration runs); empty: every reference case of the splits.
    cases: tuple[str, ...] = ()


#: Features of the leakage table of the paste track, computed from the gold of the built files.
_LABEL_FORMS: Final = (
    ("bracket", re.compile(r"^\[\d+\] ")),
    ("bracket-glued", re.compile(r"^\[\d+\]\S")),
    ("number-tab", re.compile(r"^\d+\.\t")),
    ("number", re.compile(r"^\d+\. ")),
    ("number-glued", re.compile(r"^\d+\.\S")),
)
_DOI_FORMS: Final = (
    ("dx-url", re.compile(r"https?://dx\.doi\.org/", re.I)),
    ("encoded", re.compile(r"doi\.org/10\.\d+%2F", re.I)),
    ("url", re.compile(r"https?://doi\.org/", re.I)),
    ("doi-colon", re.compile(r"\bdoi:\s?10\.", re.I)),
)
#: A feature whose share differs between two classes by more than this is listed as a warning.
LEAKAGE_WARN: Final = Fraction(15, 100)


def _paste_features(text: str, entry: GoldPasteEntry) -> dict[str, str]:
    piece = text[entry.start : entry.end]
    label = next((name for name, rx in _LABEL_FORMS if rx.match(piece)), "none")
    doi = next((name for name, rx in _DOI_FORMS if rx.search(piece)), "none") if entry.doi_input else "none"
    lines = entry.end_line - entry.line + 1
    return {
        "label_form": label,
        "doi_form": doi,
        "lines": str(lines) if lines < 3 else "3+",
        "damaged": entry.damaged or "no",
    }


def paste_leakage_table(
    features: Sequence[tuple[str, dict[str, str]]],
) -> tuple[dict[str, Any], list[str]]:
    """Per gold class, the shares (``numerator/denominator``) of the printed label form, DOI
    form, line count and damage of the built entries, and the warnings: a feature value whose
    share differs by more than :data:`LEAKAGE_WARN` between two classes with at least 50
    entries. The generator never reads a class, so a difference comes from what the class
    itself prints (a fabricated reference without a DOI prints no DOI form)."""
    by_class: dict[str, list[dict[str, str]]] = {}
    for cls, feats in features:
        by_class.setdefault(cls, []).append(feats)
    table: dict[str, Any] = {}
    shares: dict[tuple[str, str], dict[str, Fraction]] = {}
    for cls, rows in sorted(by_class.items()):
        n = len(rows)
        entry: dict[str, Any] = {"entries": n}
        for name in ("label_form", "doi_form", "lines", "damaged"):
            counts: dict[str, int] = {}
            for r in rows:
                counts[r[name]] = counts.get(r[name], 0) + 1
            entry[name] = {k: f"{v}/{n}" for k, v in sorted(counts.items())}
            if n >= 50:
                for k, v in counts.items():
                    shares.setdefault((name, k), {})[cls] = Fraction(v, n)
        table[cls] = entry
    big = sorted(c for c, rows in by_class.items() if len(rows) >= 50)
    warnings: list[str] = []
    for (name, value), per in sorted(shares.items()):
        vals = [per.get(c, Fraction(0)) for c in big]
        if vals and max(vals) - min(vals) > LEAKAGE_WARN:
            warnings.append(
                f"{name}={value}: share differs by {float(max(vals) - min(vals)):.3f} between classes"
            )
    return table, warnings


def _freeze_guard(options: PasteBuildOptions) -> None:
    """The held-out guard: benchmark 2 renders only after a passing ``freeze --check``."""
    from citeproof_bench.freeze import freeze_differences, freeze_record

    if options.freeze is None:
        raise PasteBuildRefused(
            "the held-out paste build needs --freeze FILE: run 'citeproof-bench freeze --corpus "
            "<v2 corpus> --out FILE' first, after the scorer, targets and generator are final"
        )
    if not options.freeze.is_file():
        raise PasteBuildRefused(f"no freeze record at {options.freeze}")
    frozen = json.loads(options.freeze.read_text(encoding="utf-8"))
    if frozen.get("corpus") != options.corpus.name:
        raise PasteBuildRefused(f"the freeze record is for corpus {frozen.get('corpus')!r}")
    diffs = freeze_differences(frozen, freeze_record(options.corpus))
    if diffs:
        raise PasteBuildRefused(
            f"freeze --check fails ({len(diffs)} differences since the freeze, first: {diffs[0]})"
        )


def _check_paste_options(options: PasteBuildOptions) -> None:
    if options.benchmark not in CORPUS_BY_MAJOR:
        raise PasteBuildRefused("--benchmark must be 1, 2, 3 or 4")
    if options.benchmark > 1 and options.freeze is None:
        # refused before any file of the held-out corpus is opened
        _freeze_guard(options)
    if not (options.corpus / "manifest.json").is_file():
        raise PasteBuildRefused(f"no corpus at {options.corpus}")
    major = int(
        json.loads((options.corpus / "manifest.json").read_text(encoding="utf-8")).get("benchmark_major", 1)
    )
    if major != options.benchmark:
        raise PasteBuildRefused(
            f"{options.corpus.name} is a benchmark {major} corpus; give --benchmark {major}"
            + (" (and --freeze, the held-out guard)" if major > 1 else "")
        )
    unknown = [s for s in options.splits if s not in SPLITS]
    if unknown or not options.splits:
        raise PasteBuildRefused(f"unknown splits {unknown}")
    if options.benchmark == 1 and "test" in options.splits:
        raise PasteBuildRefused(
            "the v1 test split is not rendered: it was scored repeatedly (EVALUATION.md 2.17)"
        )
    if options.benchmark > 1:
        if set(options.splits) != {"test"}:
            raise PasteBuildRefused(f"benchmark {options.benchmark} has the test split only")
        if options.seed is not None:
            raise PasteBuildRefused(
                f"the held-out paste build uses the suite seed of benchmark {options.benchmark}; "
                "--seed is refused"
            )
        if options.cases:
            raise PasteBuildRefused("the held-out paste build renders every test case; --case is refused")
        _freeze_guard(options)


def build_paste_track(options: PasteBuildOptions) -> BuildSummary:
    """Render the paste track of a corpus (module :mod:`citeproof_bench.generators.paste`).

    Writes ``<out>/cases/<case>/<file>``, ``gold/paste.jsonl``, ``schema/paste.schema.json``,
    ``derived/leakage.json`` and ``manifest.json`` (generator, citeproc-py version, the sha256
    of every CSL file, the corpus tree hash, every file's sha256). Raises
    :class:`PasteBuildRefused` before reading any gold when the options are refused."""
    from importlib.metadata import version as dist_version

    from citeproof_bench.generators import paste

    _check_paste_options(options)
    corpus_manifest = json.loads((options.corpus / "manifest.json").read_text(encoding="utf-8"))
    seed = options.seed if options.seed is not None else SUITE_SEED_BY_MAJOR[options.benchmark]
    cases = [
        c
        for c in load_gold(options.corpus / "gold" / "cases.jsonl", "case")
        if isinstance(c, GoldCase) and c.case_id.startswith("R-") and c.split in options.splits
    ]
    by_split: dict[str, list[str]] = {}
    for c in cases:
        by_split.setdefault(c.split, []).append(c.case_id)
    # The plan is dealt over every case of the selected splits, so a build restricted to some
    # cases writes exactly the files the full build writes for them.
    plan = paste.plan_items(by_split, seed)
    if options.cases:
        cases = [c for c in cases if c.case_id in options.cases]
    if not cases:
        raise PasteBuildRefused("no reference case in the selected splits")
    classes = {
        (r.case_id, r.key): r.gold_class
        for r in load_gold(options.corpus / "gold" / "references.jsonl", "reference")
        if isinstance(r, GoldReference) and r.case_id in {c.case_id for c in cases}
    }
    w = _Writer()
    docs: list[GoldPasteDocument] = []
    features: list[tuple[str, dict[str, str]]] = []
    for case in sorted(cases, key=lambda c: c.case_id):
        bib = (options.corpus / "cases" / case.case_id / "refs.bib").read_bytes()
        if hashlib.sha256(bib).hexdigest() != case.inputs["refs.bib"]:
            raise PasteBuildRefused(f"{case.case_id}/refs.bib differs from its pinned sha256")
        for f in paste.build_case_files(
            case.case_id, case.split, bib.decode("utf-8"), plan[case.case_id], seed
        ):
            w.put(f"cases/{case.case_id}/{f.name}", f.data)
            docs.append(f.gold)
            text = _paste_reader_text(f)
            for e in f.gold.entries:
                features.append((classes[(case.case_id, e.key)], _paste_features(text, e)))
    docs.sort(key=lambda d: d.document_id)
    w.put("gold/paste.jsonl", dumps_lines(docs))
    for name, schema in paste_json_schemas().items():
        w.put(f"schema/{name}.schema.json", _pretty_json(schema))
    table, warnings = paste_leakage_table(features)
    w.put("derived/leakage.json", _pretty_json({"classes": table, "warnings": warnings}))
    counts: dict[str, int] = {"documents": len(docs), "entries": sum(len(d.entries) for d in docs)}
    for d in docs:
        for k in (f"track.{d.track}", f"noise.{d.noise}", f"layout.{d.layout}", f"split.{d.split}"):
            counts[k] = counts.get(k, 0) + 1
    if options.out.exists():
        shutil.rmtree(options.out)
    for rel, data in sorted(w.files.items()):
        path = options.out / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    th = tree_hash(w.files)
    csl = {s.style_id: hashlib.sha256(s.path.read_bytes()).hexdigest() for s in paste.STYLES}
    manifest: dict[str, Any] = {
        "benchmark_major": options.benchmark,
        "builder": f"citeproof-bench {__version__}",
        "citeproc_py": dist_version("citeproc-py"),
        "corpus": options.corpus.name,
        "corpus_tree_hash": corpus_manifest.get("tree_hash"),
        "counts": dict(sorted(counts.items())),
        "csl_sha256": csl,
        "files": {rel: hashlib.sha256(data).hexdigest() for rel, data in sorted(w.files.items())},
        "generator": paste.GENERATOR_ID,
        "gold_rules": paste.GOLD_RULES,
        "leakage_warnings": len(warnings),
        "python": ".".join(platform.python_version_tuple()[:2]),
        "seed": seed,
        "splits": sorted(options.splits),
        "tree_hash": th,
    }
    (options.out / "manifest.json").write_bytes(_pretty_json(manifest))
    summary = BuildSummary(counts=manifest["counts"], tree_hash=th)
    summary.notes += [f"leakage warning: {x}" for x in warnings]
    if options.benchmark > 1 and options.freeze is not None:
        earlier = _log_heldout_build(options.freeze.parent / HELDOUT_BUILD_LOG, options, th)
        if earlier:
            summary.notes.append(
                f"held-out paste build number {earlier + 1}: an earlier build is logged in "
                f"{HELDOUT_BUILD_LOG}; a scoring of this build is a disclosed later scoring"
            )
    return summary


#: Append-only log of the held-out paste builds, next to the freeze record (in the deposit).
HELDOUT_BUILD_LOG: Final = "heldout-paste-builds.jsonl"


def _log_heldout_build(log: pathlib.Path, options: PasteBuildOptions, tree: str) -> int:
    """Append one line for this held-out build and return how many builds were logged before."""
    from datetime import UTC, datetime

    earlier = 0
    if log.is_file():
        earlier = sum(1 for line in log.read_text(encoding="utf-8").splitlines() if line.strip())
    row = {
        "built_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "corpus": options.corpus.name,
        "freeze_sha256": hashlib.sha256(options.freeze.read_bytes()).hexdigest() if options.freeze else None,
        "number": earlier + 1,
        "out": str(options.out),
        "tree_hash": tree,
    }
    with log.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, sort_keys=True) + "\n")
    return earlier


def _paste_reader_text(f: Any) -> str:
    """The text the reader reads from a built paste file (for the leakage table)."""
    from citeproof_bench.generators import paste

    if f.gold.encoding != "docx":
        return paste.reader_text(f.data, f.gold.encoding)
    from citeproof.adapters.fs.office import read_office_parts
    from citeproof.formats.reflist.docx import office_text

    parts = read_office_parts(f.data, "docx", f.name)
    return "\n".join(p.text for p in office_text(parts.main, "docx", parts.numbering).paragraphs) + "\n"
