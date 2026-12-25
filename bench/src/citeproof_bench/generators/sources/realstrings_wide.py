"""Real reference strings, wide sample: the ``real-dev-2`` development set (EVALUATION.md 2.18).

:mod:`citeproof_bench.generators.sources.realstrings` samples one article per publisher prefix
and year, which gave a few hundred strings from a handful of journals. This module samples the
same kind of string (a reference as a published work printed it, deposited with Crossref as
``unstructured`` text together with a DOI the publisher matched to it) widely: across fields,
years, work types and journals, to give the paste reader a large set of real strings to be
developed against.

Only some publishers deposit publisher-matched DOIs together with the printed text; most
deposit structured references, or text whose DOI Crossref matched afterwards (which can be
wrong, so it is not a gold). :data:`DEPOSITING_PREFIXES` lists the prefixes a probe of about 90
publisher prefixes found doing so. Within them the sample is spread by field keyword, year and
work type.

1. **Queries.** :func:`query_plan` lists them in a fixed order:

   * ``journal``: for every row of :data:`FIELD_KEYWORDS` and every year of :data:`YEARS`, the
     journal articles of one month of that year (chosen by SHA-256 rank) whose container title
     matches the keyword (``query.container-title``), from any depositing prefix;
   * ``chapter``: the same for book chapters (edited books, monographs and conference
     proceedings), over the whole year;
   * ``publisher``: for every prefix of :data:`PUBLISHER_ROWS` and every year, the journal
     articles of one month, so the smaller depositing publishers are in the sample too.

2. **Citing works.** The items of a query are ordered by SHA-256 rank; a work is taken when it
   is not excluded, was not taken by an earlier query, its journal or book series has fewer
   than :data:`PER_CONTAINER` lists already, and it keeps at least :data:`MIN_LIST` references;
   at most :data:`WORKS_PER_QUERY` per query.
3. **References kept** (:func:`keep_reference`, the rules of ``real-strings@1.0``): the
   reference has ``unstructured`` text and a ``DOI`` asserted by the publisher; the text has no
   markup, at least 30 characters and a four-digit year, and prints no other DOI. At most
   :data:`MAX_LIST` per work, in the work's order. The text is kept exactly.
4. **Exclusion.** Every citing work and every cited work of an excluded set (earlier corpora,
   pools, real string sets, fixtures) is dropped, by DOI and by registry title.
5. **Gold.** The cited DOI's registry record: Crossref records are fetched 40 DOIs per request
   (``filter=doi:...``); a DOI Crossref does not return is asked at doi.org/ra and, for
   DataCite, at the DataCite API. A reference without an open record is dropped.
6. **Without a DOI.** In every list, the references are ranked by
   ``SHA-256("real-wide/nodoi|" + citing DOI + "|" + cited DOI)`` and the first half (rounded
   down; for an odd list the middle one goes by the parity of the list's own hash) has every
   printed DOI removed (:func:`~citeproof_bench.generators.sources.realstrings.strip_doi`).
7. **Size.** When the lists hold more than :data:`TARGET_REFS` references, lists are taken
   one at a time from each stratum (field and query kind) in turn until the target is reached
   (:func:`select_lists`), so no field crowds out the others.

The output is written by :func:`write_set` in the formats of ``real-strings@1.0`` (a small
corpus plus a paste build), so ``record``, ``run``, ``score`` and ``paste-diagnose`` take it
as they are; ``meta/references.jsonl`` adds the field, year, work type and publisher of each
citing work, and ``real-dev-input/`` holds the strings in the input format of
``citeproof-bench real-dev``.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final
from urllib.parse import quote

from citeproof_bench.generators.common import gold_fields
from citeproof_bench.generators.sources.crossref import crossref_record, registration_agencies
from citeproof_bench.generators.sources.fetch import Fetcher
from citeproof_bench.generators.sources.realstrings import (
    MIN_LIST as _MIN_LIST_V1,
)
from citeproof_bench.generators.sources.realstrings import (
    _keep,
    _printed_dois,
    strip_doi,
)
from citeproof_bench.generators.sources.registry import RegistryRecord, lookup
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
)
from citeproof_bench.seeds import rank

__all__ = [
    "DEPOSITING_PREFIXES",
    "FIELD_KEYWORDS",
    "GENERATOR",
    "GENERATOR_V1_0",
    "Query",
    "WideRef",
    "exclusion_keys",
    "harvest_wide",
    "keep_reference",
    "query_plan",
    "select_lists",
    "stripped_keys",
    "write_set",
]

#: The generator id written into the set. Version 1.1 (0.2.2) also leaves out the pools' citing
#: works (:func:`~citeproof_bench.generators.sources.realstrings.excluded_identities`); the
#: real-dev-2 deposit was built with 1.0, which left out the pool works only, and is rebuilt
#: from the HTTP cache with ``--exclusion 1.0`` (:data:`GENERATOR_V1_0`).
GENERATOR: Final = "real-strings-wide@1.1"
GENERATOR_V1_0: Final = "real-strings-wide@1.0"
SOURCE_ID: Final = "crossref-reference-strings"
MIN_LIST: Final = max(_MIN_LIST_V1, 8)
MAX_LIST: Final = 30
WORKS_PER_QUERY: Final = 1
TARGET_REFS: Final = 10_000
PER_CONTAINER: Final = 3
ROWS: Final = 20
GOLD_BATCH: Final = 40
YEARS: Final[tuple[int, ...]] = tuple(range(2000, 2027))

#: Prefixes whose deposits carry publisher-matched DOIs with the printed reference text.
DEPOSITING_PREFIXES: Final[tuple[str, ...]] = (
    "10.1007",  # Springer
    "10.1186",  # BioMed Central, SpringerOpen
    "10.1038",  # Nature portfolio
    "10.1057",  # Palgrave Macmillan
    "10.1140",  # EPJ
    "10.1557",  # MRS (Springer)
    "10.1208",  # AAPS (Springer)
    "10.1245",  # Annals of Surgical Oncology and others (Springer)
    "10.1365",  # Springer Fachmedien
    "10.1617",  # RILEM and others (Springer)
    "10.3758",  # Psychonomic Society (Springer)
    "10.5194",  # Copernicus
    "10.1134",  # Pleiades
    "10.3103",  # Allerton Press
    "10.1556",  # Akademiai Kiado
    "10.1631",  # Zhejiang University Press
    "10.1360",  # Science China Press
    "10.26599",  # Tsinghua University Press
    "10.3724",  # China Science Publishing
    "10.2174",  # Bentham Science
)

#: (field, keyword): a keyword is matched against container titles (journal, book or
#: proceedings titles).
FIELD_KEYWORDS: Final[tuple[tuple[str, str], ...]] = (
    ("humanities", "history"),
    ("humanities", "philosophy"),
    ("humanities", "literature"),
    ("humanities", "religion"),
    ("humanities", "archaeology"),
    ("humanities", "art"),
    ("linguistics", "linguistics"),
    ("linguistics", "language"),
    ("medicine", "medicine"),
    ("medicine", "cardiology"),
    ("medicine", "cancer"),
    ("medicine", "surgery"),
    ("medicine", "pediatrics"),
    ("medicine", "psychiatry"),
    ("medicine", "neurology"),
    ("medicine", "health"),
    ("physics", "physics"),
    ("physics", "astrophysics"),
    ("physics", "optics"),
    ("engineering", "engineering"),
    ("engineering", "materials"),
    ("engineering", "energy"),
    ("engineering", "robotics"),
    ("cs", "computer"),
    ("cs", "computing"),
    ("cs", "software"),
    ("cs", "intelligence"),
    ("social", "sociology"),
    ("social", "economics"),
    ("social", "psychology"),
    ("social", "political"),
    ("social", "education"),
    ("social", "law"),
    ("social", "management"),
    ("science", "chemistry"),
    ("science", "ecology"),
    ("science", "mathematics"),
    ("science", "geosciences"),
)

#: (prefix, field) queried on their own, so the smaller depositing publishers are sampled too.
PUBLISHER_ROWS: Final[tuple[tuple[str, str], ...]] = (
    ("10.5194", "science"),
    ("10.1134", "science"),
    ("10.3103", "engineering"),
    ("10.1556", "multi"),
    ("10.1631", "engineering"),
    ("10.1360", "science"),
    ("10.26599", "engineering"),
    ("10.3724", "science"),
    ("10.2174", "medicine"),
    ("10.1057", "social"),
    ("10.1140", "physics"),
    ("10.3758", "social"),
)

_SELECT: Final = "DOI,container-title,ISSN,ISBN,type,reference,issued,publisher,member"


@dataclass(frozen=True)
class Query:
    """One Crossref list query of the plan."""

    kind: str  # journal | chapter | publisher
    field: str
    key: str  # keyword or prefix
    year: int
    start: str
    end: str

    @property
    def url(self) -> str:
        filters = [f"from-pub-date:{self.start}", f"until-pub-date:{self.end}", "has-references:true"]
        if self.kind == "publisher":
            filters.insert(0, f"prefix:{self.key}")
        else:
            filters[:0] = [f"prefix:{p}" for p in DEPOSITING_PREFIXES]
        filters.insert(0, "type:book-chapter" if self.kind == "chapter" else "type:journal-article")
        query = "" if self.kind == "publisher" else f"query.container-title={quote(self.key)}&"
        return (
            f"https://api.crossref.org/works?{query}filter={','.join(filters)}"
            f"&rows={ROWS}&sort=published&order=asc&select={_SELECT}"
        )


def _month(salt: str, year: int) -> tuple[str, str]:
    r = rank("real-wide/month", f"{salt}|{year}")
    month = int(r[:4], 16) % 12 + 1
    last = (31, 29 if year % 4 == 0 else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)[month - 1]
    return f"{year}-{month:02d}-01", f"{year}-{month:02d}-{last:02d}"


def query_plan() -> list[Query]:
    """Every query, in the order they are asked (step 1)."""
    out: list[Query] = []
    for fld, kw in FIELD_KEYWORDS:
        for year in YEARS:
            start, end = _month(f"journal|{kw}", year)
            out.append(Query("journal", fld, kw, year, start, end))
    for fld, kw in FIELD_KEYWORDS:
        for year in YEARS:
            out.append(Query("chapter", fld, kw, year, f"{year}-01-01", f"{year}-12-31"))
    for prefix, fld in PUBLISHER_ROWS:
        for year in YEARS:
            start, end = _month(f"publisher|{prefix}", year)
            out.append(Query("publisher", fld, prefix, year, start, end))
    return out


def keep_reference(ref: Mapping[str, Any]) -> tuple[str, str] | str:
    """(text, doi) of a usable deposited reference, or the reason it is not used (step 3)."""
    return _keep(dict(ref))


@dataclass
class WideRef:
    """One kept reference: the citing work, the deposited text and DOI, and the gold."""

    citing_doi: str
    container: str
    container_title: str
    publisher: str
    work_type: str
    year: int | None
    field: str
    query_kind: str
    ref_key: str
    order: int
    text: str
    doi: str
    record: Any = None
    registry: str | None = None
    work_kind: str | None = None


@dataclass
class WideHarvest:
    refs: list[WideRef] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)
    skipped: Counter[str] = field(default_factory=Counter)
    per_query: dict[str, int] = field(default_factory=dict)


def _container(item: Mapping[str, Any]) -> tuple[str, str]:
    titles = item.get("container-title") or []
    title = str(titles[0]) if titles and isinstance(titles[0], str) else ""
    issns = item.get("ISSN") or []
    if issns and isinstance(issns[0], str):
        return f"issn:{issns[0]}", title
    if title:
        return f"title:{title_key(title)}", title
    isbns = item.get("ISBN") or []
    if isbns and isinstance(isbns[0], str):
        return f"isbn:{isbns[0]}", title
    return f"doi:{str(item.get('DOI', '')).lower()}", title


def _issued_year(item: Mapping[str, Any]) -> int | None:
    parts = ((item.get("issued") or {}).get("date-parts") or [[None]])[0]
    y = parts[0] if parts else None
    return y if isinstance(y, int) else None


def _references(
    item: Mapping[str, Any], query: Query, excluded: set[str], container: tuple[str, str]
) -> list[WideRef]:
    citing = str(item["DOI"]).lower()
    kept: list[WideRef] = []
    seen: set[str] = set()
    for n, ref in enumerate(item.get("reference", []) or [], 1):
        if not isinstance(ref, dict):
            continue
        got = keep_reference(ref)
        if isinstance(got, str):
            continue
        text, doi = got
        if doi in seen or f"doi:{doi}" in excluded or doi == citing:
            continue
        seen.add(doi)
        kept.append(
            WideRef(
                citing_doi=citing,
                container=container[0],
                container_title=container[1],
                publisher=str(item.get("publisher") or ""),
                work_type=str(item.get("type") or ""),
                year=_issued_year(item),
                field=query.field,
                query_kind=query.kind,
                ref_key=str(ref.get("key") or n),
                order=n,
                text=text,
                doi=doi,
            )
        )
    return kept[:MAX_LIST]


def _gold_records(fetcher: Fetcher, dois: Sequence[str], skipped: Counter[str]) -> dict[str, RegistryRecord]:
    """Registry records of ``dois`` (step 5)."""
    records: dict[str, RegistryRecord] = {}
    for start in range(0, len(dois), GOLD_BATCH):
        chunk = dois[start : start + GOLD_BATCH]
        url = (
            "https://api.crossref.org/works?filter="
            + ",".join(f"doi:{quote(d, safe='/')}" for d in chunk)
            + f"&rows={len(chunk)}"
        )
        res = fetcher.get(url)
        if not res.ok:
            continue
        try:
            items = json.loads(res.body).get("message", {}).get("items", [])
        except ValueError:
            continue
        for message in items:
            if not isinstance(message, dict):
                continue
            mapped = crossref_record(message)
            if mapped is not None:
                records[mapped[0].doi or ""] = RegistryRecord("crossref", "Crossref", mapped[0], mapped[1])
    rest = [d for d in dois if d not in records]
    agencies = registration_agencies(fetcher, rest)
    for doi in rest:
        agency = agencies.get(doi)
        rec = lookup(fetcher, doi, agency) if agency in ("Crossref", "DataCite") else None
        if rec is None:
            skipped[f"no open registry record ({agency})"] += 1
            continue
        records[doi] = rec
    return records


def harvest_wide(fetcher: Fetcher, excluded: set[str], plan: Sequence[Query] | None = None) -> WideHarvest:
    """Citing works and their usable references with their gold (steps 1-5), in a fixed order."""
    out = WideHarvest()
    taken: set[str] = set()
    per_container: Counter[str] = Counter()
    for query in query_plan() if plan is None else plan:
        url = query.url
        out.queries.append(url)
        res = fetcher.get(url)
        if not res.ok:
            out.skipped["query failed"] += 1
            continue
        try:
            items = json.loads(res.body).get("message", {}).get("items", [])
        except ValueError:
            items = []
        items = [i for i in items if isinstance(i, dict) and isinstance(i.get("DOI"), str)]
        items.sort(key=lambda i: rank("real-wide/work", str(i["DOI"]).lower()))
        got = 0
        for item in items:
            if got >= WORKS_PER_QUERY:
                break
            citing = str(item["DOI"]).lower()
            if citing in taken or f"doi:{citing}" in excluded:
                out.skipped["citing work taken or excluded"] += 1
                continue
            container = _container(item)
            if per_container[container[0]] >= PER_CONTAINER:
                out.skipped["container already has its lists"] += 1
                continue
            kept = _references(item, query, excluded, container)
            if len(kept) < MIN_LIST:
                out.skipped["too few usable references"] += 1
                continue
            taken.add(citing)
            per_container[container[0]] += 1
            out.refs.extend(kept)
            got += 1
        out.per_query[url] = got
    dois = sorted({r.doi for r in out.refs})
    records = _gold_records(fetcher, dois, out.skipped)
    kept_refs: list[WideRef] = []
    for r in out.refs:
        rec = records.get(r.doi)
        if rec is None:
            out.skipped["reference without a gold record"] += 1
            continue
        tk = title_key(rec.fields.title or "")
        if len(tk.split()) >= 3 and f"title:{tk}" in excluded:
            out.skipped["title of an excluded work"] += 1
            continue
        r.record, r.registry, r.work_kind = rec.fields, rec.registry, rec.work_kind
        kept_refs.append(r)
    # a list that lost references to the gold step keeps only when it is still long enough
    by_work: dict[str, list[WideRef]] = {}
    for r in kept_refs:
        by_work.setdefault(r.citing_doi, []).append(r)
    out.skipped["lists below the minimum after the gold step"] += sum(
        1 for lst in by_work.values() if len(lst) < MIN_LIST
    )
    chosen = select_lists([lst for lst in by_work.values() if len(lst) >= MIN_LIST], TARGET_REFS)
    out.skipped["lists left out by the size target"] += sum(
        1 for lst in by_work.values() if len(lst) >= MIN_LIST
    ) - len(chosen)
    out.refs = [r for lst in chosen for r in lst]
    return out


def select_lists(lists: Sequence[Sequence[WideRef]], target_refs: int) -> list[Sequence[WideRef]]:
    """At least ``target_refs`` references (or every list), taken one list at a time from each
    stratum (field and query kind) in turn, each stratum in SHA-256 rank order (step 7)."""
    strata: dict[tuple[str, str], list[Sequence[WideRef]]] = {}
    for lst in lists:
        strata.setdefault((lst[0].field, lst[0].query_kind), []).append(lst)
    queues = [
        sorted(strata[k], key=lambda lst: rank("real-wide/select", lst[0].citing_doi)) for k in sorted(strata)
    ]
    chosen: list[Sequence[WideRef]] = []
    total = 0
    while total < target_refs and any(queues):
        for q in queues:
            if q and total < target_refs:
                lst = q.pop(0)
                chosen.append(lst)
                total += len(lst)
    return chosen


def _h(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def stripped_keys(citing: str, cited: Sequence[str]) -> set[str]:
    """The cited DOIs of one list whose printed DOI is removed (step 6): exactly half of the
    list by SHA-256 rank, the middle reference of an odd list by the parity of the list hash."""
    ranked = sorted(cited, key=lambda d: _h(f"real-wide/nodoi|{citing}|{d}"))
    n = len(ranked) // 2
    if len(ranked) % 2 and int(_h(f"real-wide/nodoi-odd|{citing}"), 16) % 2:
        n += 1
    return set(ranked[:n])


def _publisher_label(r: WideRef) -> str:
    return re.sub(r"[^a-z0-9]+", "-", r.publisher.lower()).strip("-")[:40] or "unknown"


def write_set(
    out: pathlib.Path,
    refs: Iterable[WideRef],
    *,
    case_prefix: str = "RD2",
    split: str = "dev",
    generator: str = GENERATOR,
) -> dict[str, Any]:
    """Write the set (module docstring): corpus, paste build, meta and real-dev input;
    ``generator`` is the id recorded in it (:data:`GENERATOR`)."""
    by_work: dict[str, list[WideRef]] = {}
    for r in refs:
        by_work.setdefault(r.citing_doi, []).append(r)
    lists = [
        sorted(by_work[c], key=lambda r: r.order)
        for c in sorted(by_work, key=lambda c: rank("real-wide/list", c))
    ]
    cases: list[GoldCase] = []
    references: list[GoldReference] = []
    docs: list[GoldPasteDocument] = []
    meta: list[dict[str, Any]] = []
    rd_input: dict[str, list[str]] = {}
    files: dict[str, bytes] = {}
    pa, aa, ua = acceptability("genuine_clean")
    for i, lst in enumerate(lists, 1):
        case_id = f"{case_prefix}-{i:04d}"
        strip = stripped_keys(lst[0].citing_doi, [r.doi for r in lst])
        lines: list[str] = []
        entries: list[GoldPasteEntry] = []
        offset = 0
        label = _publisher_label(lst[0])
        for n, r in enumerate(lst, 1):
            stripped = r.doi in strip
            text = strip_doi(r.text) if stripped else r.text
            text = re.sub(r"[\r\n\t]+", " ", text)
            printed = bool(_printed_dois(text))
            key = f"r{n:02d}"
            gf = gold_fields(r.record)
            entries.append(
                GoldPasteEntry(
                    order=n,
                    key=key,
                    start=offset,
                    end=offset + len(text),
                    line=n,
                    end_line=n,
                    fields=gf.model_copy(update={"doi": r.doi if printed else None}),
                    style=f"real-{label}",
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
                    domain=r.field,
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
                    "citing_type": r.work_type,
                    "citing_year": r.year,
                    "container": r.container,
                    "container_title": r.container_title,
                    "publisher": r.publisher,
                    "publisher_label": label,
                    "field": r.field,
                    "query_kind": r.query_kind,
                    "cited_doi": r.doi,
                    "doi_stripped": stripped,
                    "doi_printed_after": printed,
                    "original_text": r.text,
                }
            )
            rec = r.record
            rd_input.setdefault(label, []).append(
                json.dumps(
                    {
                        "id": f"{case_id}:{key}",
                        "list_id": case_id,
                        "position": n,
                        "text": text,
                        "doi": r.doi,
                        "record": {
                            "title": rec.title,
                            "authors": [{"family": a.family or a.literal} for a in rec.authors],
                            "year": rec.year,
                            "container": rec.container,
                        },
                    },
                    sort_keys=True,
                    ensure_ascii=False,
                )
            )
        data = ("\n".join(lines) + "\n").encode("utf-8")
        name = "refs.real.txt"
        files[f"paste/cases/{case_id}/{name}"] = data
        docs.append(
            GoldPasteDocument(
                document_id=f"{case_id}.paste-real",
                case_id=case_id,
                split=split,
                track="paste",
                style=f"real-{label}",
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
    for label, rows in sorted(rd_input.items()):
        files[f"real-dev-input/{label}.jsonl"] = ("\n".join(rows) + "\n").encode("utf-8")
    counts = set_counts(meta)
    hashes = {k: hashlib.sha256(v).hexdigest() for k, v in sorted(files.items())}
    manifest: dict[str, Any] = {
        "generator": generator,
        "split": split,
        "counts": counts,
        "files": hashes,
        "tree_hash": hashlib.sha256("".join(f"{k}\0{v}\n" for k, v in hashes.items()).encode()).hexdigest(),
    }
    files["corpus/manifest.json"] = (json.dumps(manifest, sort_keys=True, indent=1) + "\n").encode()
    files["paste/manifest.json"] = files["corpus/manifest.json"]
    for rel, blob in sorted(files.items()):
        p = out / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(blob)
    return manifest


def set_counts(meta: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Counts of the set by publisher, field, year, citing work type and DOI handling."""
    lists = {m["case_id"]: m for m in meta}
    out: dict[str, Any] = {
        "lists": len(lists),
        "references": len(meta),
        "doi_stripped": sum(1 for m in meta if m["doi_stripped"]),
        "doi_printed": sum(1 for m in meta if m["doi_printed_after"]),
        "containers": len({m["container"] for m in meta}),
        "publishers": len({m["publisher"] for m in meta}),
    }
    for name, key in (
        ("publisher", "publisher"),
        ("field", "field"),
        ("year", "citing_year"),
        ("type", "citing_type"),
    ):
        refs = Counter(str(m[key]) for m in meta)
        per_list = Counter(str(m[key]) for m in lists.values())
        out[f"by_{name}"] = {k: [per_list[k], refs[k]] for k in sorted(refs)}
    return out


_DOI_LINE: Final = re.compile(r"^\s*(?:https?://(?:dx\.)?doi\.org/|doi:)?(10\.\d{4,9}/\S+)\s*$", re.I)


def exclusion_keys(path: pathlib.Path) -> set[str]:
    """Identity keys of the works of ``path`` (step 4).

    ``path`` is a corpus folder (``gold/references.jsonl``, read as plain JSON so a row of an
    older schema still counts): the gold DOI, the work anchor, the registry title (three words
    or more) and the citing DOI of ``provenance.source_record`` (``<citing DOI>#<key>``) of
    every row; or a text file of DOIs, one per line."""
    keys: set[str] = set()
    gold = path / "gold" / "references.jsonl" if path.is_dir() else None
    if gold is not None:
        if not gold.is_file():
            return keys
        for line in gold.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            doi = (row.get("gold_work") or {}).get("doi")
            if doi:
                keys.add(f"doi:{str(doi).lower()}")
            anchor = str(row.get("work_anchor") or "")
            if anchor and not anchor.startswith("gen:"):
                keys.add(anchor.lower() if anchor.startswith("doi:") else anchor)
            tk = title_key(str((row.get("gold_fields") or {}).get("title") or ""))
            if len(tk.split()) >= 3:
                keys.add(f"title:{tk}")
            source = str((row.get("provenance") or {}).get("source_record") or "")
            citing = source.split("#", 1)[0]
            if citing.startswith("10."):
                keys.add(f"doi:{citing.lower()}")
        return keys
    for line in path.read_text(encoding="utf-8").splitlines():
        m = _DOI_LINE.match(line)
        if m:
            keys.add(f"doi:{m.group(1).rstrip('.,;').lower()}")
    return keys
