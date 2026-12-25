"""Real reference strings: human-formatted references deposited with Crossref (EVALUATION.md 2.18).

A published article's deposited reference list often carries, per reference, the reference
as the article printed it (``unstructured``) and a DOI the publisher matched to it
(``doi-asserted-by: publisher``). Such a string is a real, human-formatted reference; its
gold is the registry record of that DOI. This module samples them mechanically:

1. **Citing articles.** For every row of :data:`CITING_QUERIES` (publisher prefix, domain,
   label) and every year of :data:`YEARS` (2015-2026) one Crossref list query, on one day of that year
   chosen by SHA-256 rank (``filter=prefix:P,type:journal-article,from-pub-date:D,
   until-pub-date:D,has-references:true``, ``sort=published``, ``rows=20``). Articles are
   ordered by rank (salt ``real/article``); at most :data:`ARTICLES_PER_QUERY` per query
   that keep at least :data:`MIN_LIST` references after the rules below.
2. **References kept.** A deposited reference is kept when it has ``unstructured`` text and
   a ``DOI`` asserted by the publisher, the text has no markup (``<``/``>``), at least 30
   characters and a four-digit year, and every DOI printed in the text equals the deposited
   DOI. At most :data:`MAX_LIST` per article, in the article's order.
3. **Exclusion.** A reference whose DOI or normalized registry title (three tokens or more)
   is an identity of an excluded work (earlier pool generations, earlier corpora, the
   repository's fixtures and goldens; :func:`fixture_identities`) is dropped.
4. **Gold.** The DOI's registration agency (doi.org/ra) and record (Crossref or DataCite
   API). A reference without an open record is dropped.
5. **Halves.** The unit is the citing **journal** (first ISSN, else container title):
   ``SHA-256("citeproof-bench/real-strings/v1|" + journal)`` even -> ``dev``, odd ->
   ``test``. So no journal's house style is in both halves. A cited DOI that occurs in a
   ``dev`` list is dropped from every ``test`` list (no cited work in both halves).
6. **No DOI.** In every list, the references whose ``SHA-256("real/nodoi|" + citing DOI +
   "|" + cited DOI)`` is even have every printed DOI (with its ``doi:``/resolver prefix)
   removed (:func:`strip_doi`), the others are kept exactly as deposited. Both are recorded.

The output of one half is a small corpus (``gold/cases.jsonl``, ``gold/references.jsonl``
and empty ``issues``, ``duplicates``, ``extraction`` files) plus a paste build
(``paste/gold/paste.jsonl`` and ``paste/cases/<case>/refs.real.txt``), the formats of the
synthetic paste track, so ``record``, ``run`` and ``score`` take it as they are
(``CITEPROOF_BENCH_CORPUS``, ``CITEPROOF_BENCH_PASTE``).

**Version 2** (``real-strings@2.0``, :data:`SAMPLING_V2`) samples one held-out set only (no dev
half) with the same rules and these changes: a 31-day window from the ranked day per query, another
publisher table (:data:`CITING_QUERIES_V2`,
chosen for publishers and fields that the version-1 sets hold few of), rank salts prefixed
with ``v2/``, up to :data:`SAMPLING_V2` ``articles_per_query`` articles per query and longer
lists, at most ``lists_per_label`` lists per publisher label and ``lists_per_journal`` per
citing journal, and no citing journal, citing article or cited work of any excluded set
(:func:`excluded_real_strings`). The DOI is removed from exactly half of every list (the
references with the smallest SHA-256 rank of ``v2/real/nodoi|`` + citing DOI + ``|`` + cited
DOI; an odd list rounds by the rank of its citing DOI), not by hash parity.

Gold semantics differ from the synthetic track: the printed fields of a real string are not
known. ``GoldPasteEntry.fields`` holds the registry record (with ``doi`` only when the text
prints it), so a field the citing author wrote differently counts as a reader error in T-P4
and E4. Every reference is ``genuine_clean`` (a registered work with a publisher-matched
DOI): an integrity verdict is a false accusation, but a ``METADATA_MISMATCH`` may be right
when the citing author erred, so ``false_mm_genuine_clean`` is an upper bound on this set.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import pathlib
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Final

from citeproof_bench.generators.common import gold_fields
from citeproof_bench.generators.sources.crossref import registration_agencies
from citeproof_bench.generators.sources.fetch import Fetcher
from citeproof_bench.generators.sources.generation import identity_keys
from citeproof_bench.generators.sources.registry import lookup
from citeproof_bench.generators.text import title_key
from citeproof_bench.gold import (
    ADJUDICATION_PENDING,
    GoldCase,
    GoldPasteDocument,
    GoldPasteEntry,
    GoldReference,
    GoldWork,
    Provenance,
    acceptability,
    dumps_lines,
    load_gold,
)
from citeproof_bench.pools import load_works
from citeproof_bench.seeds import rank

__all__ = [
    "CITING_QUERIES",
    "CITING_QUERIES_V2",
    "GENERATOR",
    "GENERATOR_V2",
    "SAMPLING_V1",
    "SAMPLING_V2",
    "RealRef",
    "Sampling",
    "build_halves",
    "excluded_identities",
    "excluded_real_strings",
    "fixture_identities",
    "harvest",
    "select_lists",
    "strip_doi",
    "write_half",
]

GENERATOR: Final = "real-strings@1.0"
SOURCE_ID: Final = "crossref-reference-strings"
HALF_SALT: Final = "citeproof-bench/real-strings/v1|"
ARTICLES_PER_QUERY: Final = 1
MIN_LIST: Final = 6
MAX_LIST: Final = 20

#: (prefix, domain, label): publisher prefixes of several domains, asked for every year of
#: :data:`YEARS`. Most publishers deposit structured references only; a prefix that yields no
#: usable string simply contributes nothing (the yield per prefix is in the sampling log).
YEARS: Final[tuple[int, ...]] = tuple(range(2015, 2027))
CITING_QUERIES: Final[tuple[tuple[str, str, str], ...]] = (
    ("10.1145", "cs", "acm"),
    ("10.1109", "cs", "ieee"),
    ("10.7717", "cs", "peerj"),
    ("10.1142", "cs", "worldsci"),
    ("10.4018", "cs", "igi"),
    ("10.1186", "biomed", "bmc"),
    ("10.1371", "biomed", "plos"),
    ("10.3389", "biomed", "frontiers"),
    ("10.1097", "biomed", "lww"),
    ("10.1136", "biomed", "bmj"),
    ("10.1155", "biomed", "hindawi"),
    ("10.1103", "physics", "aps"),
    ("10.1088", "physics", "iop"),
    ("10.1140", "physics", "epj"),
    ("10.1063", "physics", "aip"),
    ("10.1209", "physics", "epl"),
    ("10.5194", "physics", "copernicus"),
    ("10.1177", "humanities", "sage"),
    ("10.1080", "humanities", "tandf"),
    ("10.1017", "humanities", "cup"),
    ("10.1515", "humanities", "degruyter"),
    ("10.1108", "humanities", "emerald"),
    ("10.1163", "humanities", "brill"),
    ("10.1590", "humanities", "scielo"),
    ("10.3390", "multi", "mdpi"),
    ("10.1002", "multi", "wiley"),
    ("10.1111", "multi", "wiley-bl"),
    ("10.1007", "multi", "springer"),
    ("10.1016", "multi", "elsevier"),
    ("10.1093", "multi", "oup"),
    ("10.1038", "multi", "nature"),
    ("10.1021", "multi", "acs"),
    ("10.1039", "multi", "rsc"),
    ("10.1073", "multi", "pnas"),
)

#: Version 2: publishers and fields that the version-1 sets (real-dev, test-real) hold few or
#: none of. Springer Nature, BMC, Elsevier, EPJ and Copernicus, which make up most of real-dev,
#: are left out; their other imprints are kept at a few lists each by the label cap.
CITING_QUERIES_V2: Final[tuple[tuple[str, str, str], ...]] = (
    ("10.1007", "multi", "springer"),
    ("10.1057", "humanities", "palgrave"),
    ("10.1365", "multi", "springer-fachmedien"),
    ("10.3758", "biomed", "psychonomic"),
    ("10.1245", "biomed", "springer-aso"),
    ("10.1631", "cs", "fitee"),
    ("10.21105", "cs", "joss"),
    ("10.1134", "physics", "pleiades"),
    ("10.3103", "physics", "allerton"),
    ("10.1557", "physics", "mrs"),
    ("10.1617", "multi", "rilem"),
    ("10.5194", "physics", "copernicus"),
)

GENERATOR_V2: Final = "real-strings@2.0"


@dataclass(frozen=True)
class Sampling:
    """What one version of the sampler asks for and keeps."""

    generator: str
    queries: tuple[tuple[str, str, str], ...]
    years: tuple[int, ...]
    #: Prefix of every rank salt (version 1 keeps the original salts).
    salt_prefix: str
    articles_per_query: int
    min_list: int
    max_list: int
    #: At most this many lists per publisher label and per citing journal (``None``: no cap).
    lists_per_label: int | None = None
    lists_per_journal: int | None = None
    #: ``parity``: a reference loses its DOI when its hash is even (version 1); ``half``: exactly
    #: half of every list, by rank (version 2).
    strip_rule: str = "parity"
    #: Days asked for per query, from the day chosen by rank (version 1: that one day; a
    #: longer window also reaches journals that publish once a month).
    window_days: int = 1

    def salt(self, s: str) -> str:
        return f"{self.salt_prefix}{s}"


SAMPLING_V1: Final = Sampling(
    generator=GENERATOR,
    queries=CITING_QUERIES,
    years=YEARS,
    salt_prefix="",
    articles_per_query=ARTICLES_PER_QUERY,
    min_list=MIN_LIST,
    max_list=MAX_LIST,
)
SAMPLING_V2: Final = Sampling(
    generator=GENERATOR_V2,
    queries=CITING_QUERIES_V2,
    years=YEARS,
    salt_prefix="v2/",
    articles_per_query=2,
    min_list=10,
    max_list=50,
    lists_per_label=8,
    lists_per_journal=2,
    strip_rule="half",
    window_days=31,
)

_SELECT: Final = "DOI,container-title,ISSN,type,reference,issued"
_DOI_TEXT: Final = re.compile(r"10\.\d{4,9}/[^\s\"<>{}']+", re.I)
#: A printed DOI with its prefix: ``doi:``, ``DOI``, ``https://doi.org/``, ``http://dx.doi.org/``.
_DOI_PRINTED: Final = re.compile(
    r"(?:(?:https?://)?(?:dx\.)?doi\.org/|\bdoi\s*:?\s*|\bDOI\s*:?\s*)?10\.\d{4,9}/[^\s\"<>{}']+",
    re.I,
)
_YEAR: Final = re.compile(r"\b(1[5-9]\d\d|20\d\d)\b")
_TRAIL: Final = ".,;)]"


def _bucket(text: str) -> int:
    return hashlib.sha256(text.encode("utf-8")).digest()[0]


def _printed_dois(text: str) -> list[str]:
    out = []
    for m in _DOI_TEXT.finditer(text):
        out.append(m.group(0).rstrip(_TRAIL).lower())
    return out


def strip_doi(text: str) -> str:
    """``text`` without any printed DOI, its ``doi:``/resolver prefix and the separator left
    before it (``,``, ``;`` or ``:``); a reference that then ends without a period gets one."""
    out = text
    while (m := _DOI_PRINTED.search(out)) is not None:
        token = m.group(0)
        core = token.rstrip(_TRAIL)
        before = out[: m.start()].rstrip()
        after = out[m.start() + len(core) :]
        if before.endswith((",", ";", ":")):
            before = before[:-1].rstrip()
        after = after.lstrip(" .")
        if before[-1:] in "([" and after[:1] in ")]":
            # a bracket that held only the DOI goes with it
            before, after = before[:-1].rstrip(), after[1:].lstrip(" .")
        if after[:1] in ",;" and (not before or before[-1:] in ".,;:"):
            after = after[1:].lstrip()
        out = f"{before} {after}" if before and after and after[:1] not in ",;)]" else before + after
    out = out.rstrip(" ,;:")
    if out and not out.endswith((".", "!", "?", ")", "]")):
        out += "."
    return out


@dataclass
class RealRef:
    """One kept reference: the citing article, the deposited text and DOI, and the gold."""

    citing_doi: str
    journal: str
    domain: str
    label: str
    ref_key: str
    order: int
    text: str
    doi: str
    record: Any = None
    registry: str | None = None
    work_kind: str | None = None


@dataclass
class Harvest:
    refs: list[RealRef] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)


def _day(prefix: str, year: int, sampling: Sampling = SAMPLING_V1) -> str:
    """One day of ``year`` chosen by rank (the 1st to the 28th of a month)."""
    r = rank(sampling.salt("real/day"), f"{prefix}|{year}")
    month = int(r[:4], 16) % 12 + 1
    day = int(r[4:8], 16) % 28 + 1
    return f"{year}-{month:02d}-{day:02d}"


def _journal(item: dict[str, Any]) -> str:
    issns = item.get("ISSN") or []
    if issns and isinstance(issns[0], str):
        return f"issn:{issns[0]}"
    titles = item.get("container-title") or []
    return f"title:{title_key(str(titles[0]))}" if titles else f"doi:{item.get('DOI', '')}"


def _keep(ref: dict[str, Any]) -> tuple[str, str] | str:
    """(text, doi) of a usable reference, or the reason it is not used."""
    text = ref.get("unstructured")
    doi = ref.get("DOI")
    if not isinstance(text, str) or not isinstance(doi, str):
        return "no unstructured text or no DOI"
    if ref.get("doi-asserted-by") != "publisher":
        return "DOI not asserted by the publisher"
    if "<" in text or ">" in text:
        return "markup in the text"
    if len(text.strip()) < 30 or not _YEAR.search(text):
        return "too short or no year"
    doi = doi.lower().strip()
    if any(d != doi for d in _printed_dois(text)):
        return "the text prints another DOI"
    return text, doi


def harvest(
    fetcher: Fetcher,
    excluded: set[str],
    sampling: Sampling = SAMPLING_V1,
    excluded_journals: frozenset[str] = frozenset(),
) -> Harvest:
    """Citing articles and their usable references (steps 1-4), in a fixed order.

    A citing article that is itself an excluded work, or whose journal is in
    ``excluded_journals``, is skipped."""
    out = Harvest()
    for prefix, domain, label in sampling.queries:
        for year in sampling.years:
            day = _day(prefix, year, sampling)
            until = (
                datetime.date.fromisoformat(day) + datetime.timedelta(days=sampling.window_days - 1)
            ).isoformat()
            url = (
                f"https://api.crossref.org/works?filter=prefix:{prefix},type:journal-article,"
                f"from-pub-date:{day},until-pub-date:{until},has-references:true"
                f"&rows=20&sort=published&order=asc&select={_SELECT}"
            )
            out.queries.append(url)
            res = fetcher.get(url)
            if not res.ok:
                out.skipped.append((url, f"query failed: {res.error}"))
                continue
            try:
                items = json.loads(res.body).get("message", {}).get("items", [])
            except ValueError:
                items = []
            items = [i for i in items if isinstance(i, dict) and isinstance(i.get("DOI"), str)]
            items.sort(key=lambda i: rank(sampling.salt("real/article"), str(i["DOI"]).lower()))
            taken = 0
            for item in items:
                if taken >= sampling.articles_per_query:
                    break
                citing = str(item["DOI"]).lower()
                if f"doi:{citing}" in excluded:
                    out.skipped.append((citing, "citing article is an excluded work"))
                    continue
                if _journal(item) in excluded_journals:
                    out.skipped.append((citing, "citing journal of an excluded set"))
                    continue
                kept: list[RealRef] = []
                seen: set[str] = set()
                for n, ref in enumerate(item.get("reference", []) or [], 1):
                    if not isinstance(ref, dict):
                        continue
                    got = _keep(ref)
                    if isinstance(got, str):
                        continue
                    text, doi = got
                    if doi in seen or f"doi:{doi}" in excluded:
                        continue
                    seen.add(doi)
                    kept.append(
                        RealRef(
                            citing_doi=citing,
                            journal=_journal(item),
                            domain=domain,
                            label=label,
                            ref_key=str(ref.get("key") or n),
                            order=n,
                            text=text,
                            doi=doi,
                        )
                    )
                if len(kept) < sampling.min_list:
                    out.skipped.append((citing, f"{len(kept)} usable references"))
                    continue
                out.refs.extend(kept[: sampling.max_list])
                taken += 1
    # gold records (step 4)
    dois = sorted({r.doi for r in out.refs})
    agencies = registration_agencies(fetcher, dois)
    records: dict[str, Any] = {}
    for doi in dois:
        agency = agencies.get(doi)
        rec = lookup(fetcher, doi, agency) if agency in ("Crossref", "DataCite") else None
        if rec is None:
            out.skipped.append((f"doi:{doi}", f"no open registry record ({agency})"))
            continue
        tk = title_key(rec.fields.title or "")
        if len(tk.split()) >= 3 and f"title:{tk}" in excluded:
            out.skipped.append((f"doi:{doi}", "title of an excluded work"))
            continue
        records[doi] = rec
    kept_refs = []
    for r in out.refs:
        rec = records.get(r.doi)
        if rec is None:
            continue
        r.record, r.registry, r.work_kind = rec.fields, rec.registry, rec.work_kind
        kept_refs.append(r)
    out.refs = kept_refs
    return out


def build_halves(refs: Iterable[RealRef]) -> dict[str, list[list[RealRef]]]:
    """Step 5: the lists (one per citing article) of each half, ``dev`` and ``test``."""
    by_article: dict[str, list[RealRef]] = {}
    for r in refs:
        by_article.setdefault(r.citing_doi, []).append(r)
    halves: dict[str, list[list[RealRef]]] = {"dev": [], "test": []}
    for citing in sorted(by_article, key=lambda c: rank("real/list", c)):
        lst = sorted(by_article[citing], key=lambda r: r.order)
        half = "dev" if _bucket(HALF_SALT + lst[0].journal) % 2 == 0 else "test"
        halves[half].append(lst)
    dev_dois = {r.doi for lst in halves["dev"] for r in lst}
    halves["test"] = [
        kept for lst in halves["test"] if len(kept := [r for r in lst if r.doi not in dev_dois]) >= MIN_LIST
    ]
    return halves


def select_lists(refs: Iterable[RealRef], sampling: Sampling) -> list[list[RealRef]]:
    """Version 2: the lists of the one held-out set, in rank order (salt ``v2/real/list``),
    keeping at most ``lists_per_label`` lists per publisher label, ``lists_per_journal`` per
    citing journal, and lists that still have ``min_list`` references after their gold step."""
    by_article: dict[str, list[RealRef]] = {}
    for r in refs:
        by_article.setdefault(r.citing_doi, []).append(r)
    per_label: dict[str, int] = {}
    per_journal: dict[str, int] = {}
    out: list[list[RealRef]] = []
    for citing in sorted(by_article, key=lambda c: rank(sampling.salt("real/list"), c)):
        lst = sorted(by_article[citing], key=lambda r: r.order)
        if len(lst) < sampling.min_list:
            continue
        label, journal = lst[0].label, lst[0].journal
        if sampling.lists_per_label is not None and per_label.get(label, 0) >= sampling.lists_per_label:
            continue
        if (
            sampling.lists_per_journal is not None
            and per_journal.get(journal, 0) >= sampling.lists_per_journal
        ):
            continue
        per_label[label] = per_label.get(label, 0) + 1
        per_journal[journal] = per_journal.get(journal, 0) + 1
        out.append(lst)
    return out


def _stripped(r: RealRef) -> bool:
    return _bucket(f"real/nodoi|{r.citing_doi}|{r.doi}") % 2 == 0


def _stripped_half(lst: list[RealRef]) -> set[int]:
    """Version 2: the positions in ``lst`` whose DOI is removed, exactly half of the list."""
    if not lst:
        return set()
    order = sorted(range(len(lst)), key=lambda i: rank("v2/real/nodoi", f"{lst[i].citing_doi}|{lst[i].doi}"))
    n = len(lst) // 2
    if len(lst) % 2 and _bucket(f"v2/real/nodoi-odd|{lst[0].citing_doi}") % 2 == 0:
        n += 1
    return set(order[:n])


def write_half(
    out: pathlib.Path,
    half: str,
    lists: list[list[RealRef]],
    *,
    case_prefix: str,
    split: str,
    sampling: Sampling = SAMPLING_V1,
) -> dict[str, Any]:
    """Write one half as a small corpus plus a paste build (see the module docstring)."""
    generator = sampling.generator
    cases: list[GoldCase] = []
    references: list[GoldReference] = []
    docs: list[GoldPasteDocument] = []
    meta: list[dict[str, Any]] = []
    files: dict[str, bytes] = {}
    pa, aa, ua = acceptability("genuine_clean")
    for i, lst in enumerate(lists, 1):
        case_id = f"{case_prefix}-{i:03d}"
        lines: list[str] = []
        entries: list[GoldPasteEntry] = []
        offset = 0
        half_set = _stripped_half(lst) if sampling.strip_rule == "half" else set()
        for n, r in enumerate(lst, 1):
            stripped = (n - 1) in half_set if sampling.strip_rule == "half" else _stripped(r)
            text = strip_doi(r.text) if stripped else r.text
            text = re.sub(r"[\r\n\t]+", " ", text)
            printed = bool(_printed_dois(text))
            key = f"r{n:02d}"
            gf = gold_fields(r.record)
            printed_fields = gf.model_copy(update={"doi": r.doi if printed else None})
            entries.append(
                GoldPasteEntry(
                    order=n,
                    key=key,
                    start=offset,
                    end=offset + len(text),
                    line=n,
                    end_line=n,
                    fields=printed_fields,
                    style=f"real-{r.label}",
                    noise="nodoi" if stripped else "clean",
                    doi_input=printed,
                )
            )
            offset += len(text) + 1
            lines.append(text)
            references.append(
                GoldReference(
                    case_id=case_id,
                    key=key,
                    logical_key=key,
                    suite="G",
                    split=split,
                    domain=r.domain,
                    work_kind=r.work_kind or "journal_article",
                    gold_class="genuine_clean",
                    gold_work=GoldWork(doi=r.doi),
                    gold_fields=gf,
                    acceptable_verdicts=aa,
                    preferred_verdict=pa,
                    unsafe_verdicts=tuple(sorted(ua)),
                    doi_present=printed,
                    hard_cases=("real_string",),
                    generator_type="REAL-STRING",
                    work_anchor=f"doi:{r.doi}",
                    provenance=Provenance(
                        source=SOURCE_ID,
                        source_record=f"{r.citing_doi}#{r.ref_key}",
                        registry=r.registry,
                        licence="facts",
                        generator=generator,
                        adjudication=ADJUDICATION_PENDING,
                        verifying_url=f"https://doi.org/{r.doi}",
                    ),
                )
            )
            meta.append(
                {
                    "case_id": case_id,
                    "key": key,
                    "citing_doi": r.citing_doi,
                    "citing_ref_key": r.ref_key,
                    "journal": r.journal,
                    "publisher_label": r.label,
                    "domain": r.domain,
                    "cited_doi": r.doi,
                    "doi_stripped": stripped,
                    "doi_printed_after": printed,
                    "original_text": r.text,
                }
            )
        data = ("\n".join(lines) + "\n").encode("utf-8")
        name = "refs.real.txt"
        files[f"paste/cases/{case_id}/{name}"] = data
        style = f"real-{lst[0].label}"
        docs.append(
            GoldPasteDocument(
                document_id=f"{case_id}.paste-real",
                case_id=case_id,
                split=split,
                track="paste",
                style=style,
                noise="clean",
                layout="list",
                file=name,
                sha256=hashlib.sha256(data).hexdigest(),
                encoding="utf-8",
                numbered=False,
                entries=tuple(entries),
                generator=generator,
                seed=0,
            )
        )
        cases.append(
            GoldCase(
                case_id=case_id,
                suite="G",
                split=split,
                tracks=("bib",),
                inputs={},
                entries=len(lst),
                generator=generator,
                seed=0,
            )
        )
    files["corpus/gold/cases.jsonl"] = dumps_lines(cases)
    references.sort(key=lambda r: (r.case_id, r.key))
    docs.sort(key=lambda d: d.document_id)
    files["corpus/gold/references.jsonl"] = dumps_lines(references)
    for empty in ("issues", "duplicates", "extraction"):
        files[f"corpus/gold/{empty}.jsonl"] = b""
    files["paste/gold/paste.jsonl"] = dumps_lines(docs)
    files["meta/references.jsonl"] = (
        "".join(json.dumps(m, sort_keys=True, ensure_ascii=False) + "\n" for m in meta)
    ).encode("utf-8")
    counts = {
        "lists": len(lists),
        "references": len(references),
        "doi_stripped": sum(1 for m in meta if m["doi_stripped"]),
        "doi_printed": sum(1 for m in meta if m["doi_printed_after"]),
        "journals": len({m["journal"] for m in meta}),
    }
    for m in meta:
        for k in (f"domain.{m['domain']}", f"publisher.{m['publisher_label']}"):
            counts[k] = counts.get(k, 0) + 1
    hashes = {k: hashlib.sha256(v).hexdigest() for k, v in sorted(files.items())}
    manifest: dict[str, Any] = {
        "generator": generator,
        "half": half,
        "split": split,
        "counts": dict(sorted(counts.items())),
        "files": hashes,
        "tree_hash": hashlib.sha256("".join(f"{k}\0{v}\n" for k, v in hashes.items()).encode()).hexdigest(),
    }
    files["corpus/manifest.json"] = (json.dumps(manifest, sort_keys=True, indent=1) + "\n").encode()
    files["paste/manifest.json"] = files["corpus/manifest.json"]
    for rel, data in sorted(files.items()):
        p = out / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return manifest


# -- exclusion ---------------------------------------------------------------------------------------------

_ARXIV: Final = re.compile(r"\b(?:arxiv[:/ ]\s*)(\d{4}\.\d{4,5}|[a-z\-]+(?:\.[A-Z]{2})?/\d{7})", re.I)
_PMID: Final = re.compile(r"\bpmid\b[\"']?\s*[:=]?\s*[\"'{]?\s*(\d{5,9})\b", re.I)
_BIB_TITLE: Final = re.compile(r"\btitle\s*=\s*[{\"](.+?)[}\"]\s*,?\s*$", re.I | re.M)


def fixture_identities(roots: Iterable[pathlib.Path]) -> set[str]:
    """DOIs, arXiv ids, PMIDs and ``.bib``/JSON titles in the repository's fixtures and goldens."""
    keys: set[str] = set()
    for root in roots:
        if not root.exists():
            continue
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.stat().st_size > 5_000_000:
                continue
            if path.suffix in (".pyc", ".pdf", ".png", ".zip", ".docx", ".odt", ".gz", ".cpsnap"):
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for d in _printed_dois(text):
                keys.add(f"doi:{d}")
            for m in _ARXIV.finditer(text):
                keys.add(f"arxiv:{m.group(1).lower()}")
            for m in _PMID.finditer(text):
                keys.add(f"pmid:{m.group(1)}")
            if path.suffix in (".bib", ".bbl", ".txt"):
                for m in _BIB_TITLE.finditer(text):
                    tk = title_key(m.group(1))
                    if len(tk.split()) >= 3:
                        keys.add(f"title:{tk}")
            if path.suffix in (".json", ".jsonl"):
                for m in re.finditer(r'"title"\s*:\s*"((?:[^"\\]|\\.)*)"', text):
                    tk = title_key(m.group(1))
                    if len(tk.split()) >= 3:
                        keys.add(f"title:{tk}")
    return keys


def excluded_identities(
    data: pathlib.Path,
    repo: pathlib.Path,
    pools: Iterable[str],
    corpora: Iterable[str],
    *,
    pool_citing_works: bool = True,
) -> set[str]:
    """Identity keys of the named pool folders and corpora under ``data`` and of the fixtures.
    A pool work counts with the work that cites it (``citing.citing_work``): a string drawn
    from that citing work's list, or a string that cites it, would share its source. With
    ``pool_citing_works`` False the citing works are not added (the exclusion of
    ``real-strings-wide@1.0``, which built the real-dev-2 deposit)."""
    from citeproof_bench.generators.verify import reference_identity

    keys: set[str] = set()
    for name in pools:
        for w in load_works(sorted((data / name / "genuine").glob("*.jsonl"))):
            keys |= identity_keys(w)
            if pool_citing_works and w.citing is not None and w.citing.citing_work:
                keys.add(w.citing.citing_work.lower())
    for name in corpora:
        gold = data / name / "gold" / "references.jsonl"
        if gold.is_file():
            for g in load_gold(gold, "reference"):
                if isinstance(g, GoldReference):
                    keys |= reference_identity(g)
    keys |= fixture_identities([repo / "tests", repo / "bench" / "tests"])
    return keys


def excluded_real_strings(folders: Iterable[pathlib.Path]) -> tuple[set[str], frozenset[str]]:
    """Version 2: the citing articles (as ``doi:`` keys) and citing journals of earlier
    real-string sets. Each folder is a real-string set with ``meta/references.jsonl``; the
    cited works of a set are excluded through its corpus folder (``excluded_identities``)."""
    keys: set[str] = set()
    journals: set[str] = set()
    for folder in folders:
        meta = folder / "meta" / "references.jsonl"
        if not meta.is_file():
            raise FileNotFoundError(f"not a real-string set (no meta/references.jsonl): {folder}")
        for line in meta.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            m = json.loads(line)
            keys.add(f"doi:{str(m['citing_doi']).lower()}")
            keys.add(f"doi:{str(m['cited_doi']).lower()}")
            journals.add(str(m["journal"]))
    return keys, frozenset(journals)
