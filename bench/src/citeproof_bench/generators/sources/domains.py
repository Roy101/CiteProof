"""Per-domain pool builders (EVALUATION.md section 2.4).

Each builder returns :class:`~citeproof_bench.pools.PoolWork` items and a list of skipped items
with reasons. Selection inside a builder is by SHA-256 rank (:func:`citeproof_bench.seeds.rank`)
over the candidates the source returned, so the choice does not depend on response order.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Final
from urllib.parse import quote

from citeproof_bench.generators.sources import dblp, pmc
from citeproof_bench.generators.sources.crossref import (
    crossref_record,
    datacite_fields,
    registration_agencies,
)
from citeproof_bench.generators.sources.fetch import Fetcher
from citeproof_bench.generators.sources.generation import GENERATION_1, Exclusion, Generation
from citeproof_bench.generators.sources.registry import RegistryRecord, lookup
from citeproof_bench.generators.text import clean_markup, normalize_space, title_key
from citeproof_bench.pools import CitingRecord, PoolAuthor, PoolFields, PoolRelation, PoolWork, Surname
from citeproof_bench.seeds import rank

__all__ = [
    "Harvest",
    "biomed_works",
    "cs_works",
    "datacite_works",
    "humanities_works",
    "physics_works",
    "standards_works",
    "surnames",
]

#: The licence allow-list of ``bench/data/SOURCES.toml`` (``meta.allowed_licences``).
ALLOWED_LICENCES: Final = frozenset({"CC0-1.0", "CC-BY-3.0", "CC-BY-4.0", "facts", "public-domain"})
_ATOM: Final = "{http://www.w3.org/2005/Atom}"
_ARXIV: Final = "{http://arxiv.org/schemas/atom}"
_ARXIV_ID: Final = re.compile(r"arxiv\.org/abs/(.+?)(v\d+)?$")


@dataclass
class Harvest:
    """The works a builder produced and the candidates it skipped (with reasons)."""

    works: list[PoolWork] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)
    #: Identities of earlier pool generations; a work that touches one is skipped.
    exclusion: Exclusion | None = None

    def add(self, work: PoolWork, seen: set[str]) -> bool:
        if work.work_id in seen:
            self.skipped.append((work.work_id, "duplicate work"))
            return False
        if self.exclusion is not None and self.exclusion.hits(work):
            self.skipped.append((work.work_id, self.exclusion.label))
            return False
        seen.add(work.work_id)
        self.works.append(work)
        return True


def _agency_tags(agency: str) -> tuple[str, ...]:
    return () if agency == "Crossref" else (f"ra_{agency.lower().replace(' ', '_')}",)


def _doi_work(
    record: RegistryRecord,
    *,
    domain: str,
    source_id: str,
    source_record: str,
    licence: str,
    identifiers: dict[str, str] | None = None,
    citing: CitingRecord | None = None,
    hard_cases: Iterable[str] = (),
    relations: Iterable[PoolRelation] = (),
    issue_group: str | None = None,
    work_kind: str | None = None,
) -> PoolWork:
    doi = record.fields.doi
    assert doi is not None
    ids = dict(identifiers or {})
    ids["doi"] = doi
    if record.fields.isbn and "isbn" not in ids:
        ids["isbn"] = record.fields.isbn
    tags = set(hard_cases) | set(_agency_tags(record.agency))
    if len(record.fields.authors) >= 1000:
        tags.add("collaboration_1000_authors")
    if record.fields.language and not record.fields.language.lower().startswith("en"):
        tags.add("non_english")
    return PoolWork(
        work_id=f"doi:{doi}",
        domain=domain,
        work_kind=work_kind or record.work_kind,
        identifiers=ids,
        registry=record.registry,
        fields=record.fields,
        citing=citing,
        source_id=source_id,
        source_record=source_record,
        licence=licence,
        verifying_url=f"https://doi.org/{doi}",
        hard_cases=tuple(sorted(tags)),
        relations=tuple(sorted(relations, key=lambda r: (r.kind, r.work_id))),
        issue_group=issue_group,
    )


# -- computer science (DBLP dump) -------------------------------------------------------------


def cs_works(
    fetcher: Fetcher,
    selected: dict[str, list[dblp.DblpRecord]],
    extra: dict[str, Any],
    exclusion: Exclusion | None = None,
) -> Harvest:
    """DBLP-selected works; DOI works take their fields from the DOI's registry record."""
    out = Harvest(exclusion=exclusion)
    proceedings: dict[str, str] = extra.get("proceedings", {})
    rels: dict[str, list[dict[str, Any]]] = {}
    for rel in extra.get("relations", []):
        rels.setdefault(rel["selected"], []).append(rel)
    strata = {s.name: s for s in dblp.STRATA}
    all_dois = sorted({r.doi for recs in selected.values() for r in recs if r.doi})
    related_dois = sorted(
        {
            dblp.DblpRecord.from_json(rel["other"]).doi or ""
            for lst in rels.values()
            for rel in lst
            if rel["kind"] in ("has_preprint", "extended_version")
        }
        - {""}
    )
    agencies = registration_agencies(fetcher, sorted(set(all_dois) | set(related_dois)))
    seen: set[str] = set()
    for name in sorted(selected):
        stratum = strata[name]
        for rec in selected[name]:
            hard = [stratum.hard_case] if stratum.hard_case else []
            relations: list[PoolRelation] = []
            related_works: list[PoolWork] = []
            for rel in rels.get(rec.key, []):
                other = dblp.DblpRecord.from_json(rel["other"])
                if rel["kind"] == "same_title":
                    hard.append("common_title")
                    continue
                other_work = _dblp_work(fetcher, other, proceedings, agencies, out, stratum.work_kind)
                if other_work is None:
                    continue
                if rel["kind"] == "has_preprint":
                    other_work = other_work.model_copy(
                        update={"relations": (PoolRelation(kind="preprint_of", work_id="__SELF__"),)}
                    )
                    hard.append("has_preprint")
                else:
                    hard.append("conference_journal_versions")
                related_works.append(other_work)
                relations.append(PoolRelation(kind=rel["kind"], work_id=other_work.work_id))
            issue_group = stratum.group(rec) if stratum.group is not None else None
            work = _dblp_work(
                fetcher,
                rec,
                proceedings,
                agencies,
                out,
                stratum.work_kind,
                hard_cases=hard,
                relations=relations,
                issue_group=issue_group,
            )
            if work is None:
                continue
            if not out.add(work, seen):
                continue
            for rw in related_works:
                fixed = tuple(
                    PoolRelation(kind=r.kind, work_id=work.work_id) if r.work_id == "__SELF__" else r
                    for r in rw.relations
                )
                if rw.work_kind != "preprint" and not fixed:
                    fixed = (PoolRelation(kind="extended_version", work_id=work.work_id),)
                out.add(rw.model_copy(update={"relations": fixed, "hard_cases": ("related_version",)}), seen)
    return out


def _dblp_work(
    fetcher: Fetcher,
    rec: dblp.DblpRecord,
    proceedings: dict[str, str],
    agencies: dict[str, str],
    out: Harvest,
    default_kind: str,
    *,
    hard_cases: Iterable[str] = (),
    relations: Iterable[PoolRelation] = (),
    issue_group: str | None = None,
) -> PoolWork | None:
    ids = {"dblp": rec.key}
    if rec.arxiv:
        ids["arxiv"] = rec.arxiv
    kind = default_kind
    if rec.tag == "inproceedings":
        kind = "proceedings_article"
    elif rec.tag == "article":
        kind = (
            "preprint"
            if (rec.first("journal") or "") == "CoRR"
            else ("notice" if default_kind == "notice" else "journal_article")
        )
    if rec.doi:
        agency = agencies.get(rec.doi)
        if agency is None:
            out.skipped.append((f"dblp:{rec.key}", "doi.org/ra unavailable"))
            return None
        if agency == "DOI does not exist":
            out.skipped.append((f"dblp:{rec.key}", "DOI in DBLP is not registered"))
            return None
        record = lookup(fetcher, rec.doi, agency)
        if record is None:
            out.skipped.append((f"dblp:{rec.key}", f"no open registry record ({agency})"))
            return None
        return _doi_work(
            record,
            domain="cs",
            source_id="dblp-dump",
            source_record=rec.key,
            licence="CC0-1.0",
            identifiers=ids,
            hard_cases=hard_cases,
            relations=relations,
            issue_group=issue_group,
            work_kind=kind if kind in ("preprint", "notice") else None,
        )
    fields = dblp.record_fields(rec, proceedings)
    if fields.isbn:
        ids["isbn"] = fields.isbn
    return PoolWork(
        work_id=f"dblp:{rec.key}",
        domain="cs",
        work_kind=kind,
        identifiers=ids,
        registry="dblp",
        fields=fields,
        source_id="dblp-dump",
        source_record=rec.key,
        licence="CC0-1.0",
        verifying_url=f"https://dblp.org/rec/{rec.key}.html",
        hard_cases=tuple(sorted(set(hard_cases))),
        relations=tuple(sorted(relations, key=lambda r: (r.kind, r.work_id))),
        issue_group=issue_group,
    )


# -- biomedicine (PMC OA reference lists) ----------------------------------------------------------


def biomed_works(
    fetcher: Fetcher,
    *,
    articles: int = 12,
    with_doi: int = 200,
    pmid_only: int = 40,
    unindexed: int = 45,
    gen: Generation = GENERATION_1,
    exclusion: Exclusion | None = None,
) -> Harvest:
    out = Harvest(exclusion=exclusion)
    articles, with_doi = gen.quota(articles), gen.quota(with_doi)
    pmid_only, unindexed = gen.quota(pmid_only), gen.quota(unindexed)
    candidates: set[str] = set()
    for q in gen.pmc_queries:
        out.queries.append(f"pmc esearch: {q}")
        candidates.update(pmc.esearch(fetcher, q))
    refs: list[tuple[str, str, pmc.JatsRef]] = []
    accepted = 0
    for pmcid in sorted(candidates, key=lambda p: rank(gen.salt("pmc/article"), p)):
        if accepted >= articles:
            break
        root = pmc.efetch_article(fetcher, pmcid)
        if root is None:
            out.skipped.append((f"pmc:PMC{pmcid}", "efetch failed"))
            continue
        licence = pmc.jats_licence(root)
        if licence is None:
            out.skipped.append((f"pmc:PMC{pmcid}", "licence is not CC BY or CC0"))
            continue
        if gen.number > 1 and licence not in ALLOWED_LICENCES:
            # generation 2 keeps to the licence allow-list of SOURCES.toml (CC BY 2.0 is not on it)
            out.skipped.append((f"pmc:PMC{pmcid}", f"licence {licence} is not on the allow-list"))
            continue
        article_refs = pmc.jats_refs(root)
        if len(article_refs) < 20:
            out.skipped.append((f"pmc:PMC{pmcid}", "fewer than 20 structured references"))
            continue
        accepted += 1
        refs.extend((f"PMC{pmcid}", licence, r) for r in article_refs)
    pmids = sorted({r.pmid for _, _, r in refs if r.pmid and not r.doi})
    summaries = pmc.pubmed_summaries(fetcher, pmids)
    doi_refs: list[tuple[str, str, pmc.JatsRef, str]] = []
    pmid_refs: list[tuple[str, str, pmc.JatsRef]] = []
    bare_refs: list[tuple[str, str, pmc.JatsRef]] = []
    for citing, licence, r in refs:
        doi = r.doi or (pmc.pubmed_doi(summaries[r.pmid]) if r.pmid and r.pmid in summaries else None)
        if doi:
            doi_refs.append((citing, licence, r, doi))
        elif r.pmid and r.pmid in summaries:
            pmid_refs.append((citing, licence, r))
        elif r.publication_type in ("book", "report", "web", "webpage", "thesis", "other"):
            bare_refs.append((citing, licence, r))
    seen: set[str] = set()
    doi_refs.sort(key=lambda t: rank(gen.salt("pmc/doi"), f"{t[3]}|{t[0]}|{t[2].ref_id}"))
    chosen: list[tuple[str, str, pmc.JatsRef, str]] = []
    chosen_dois: set[str] = set()
    for t in doi_refs:
        if t[3] in chosen_dois:
            continue
        chosen_dois.add(t[3])
        chosen.append(t)
        if len(chosen) >= int(with_doi * 1.25):
            break
    agencies = registration_agencies(fetcher, sorted(chosen_dois))
    n = 0
    for citing, licence, r, doi in chosen:
        if n >= with_doi:
            break
        agency = agencies.get(doi)
        record = lookup(fetcher, doi, agency) if agency not in (None, "DOI does not exist") else None
        if record is None:
            out.skipped.append((f"doi:{doi}", f"no open registry record ({agency})"))
            continue
        cit = CitingRecord(
            source_id="pmc-oa", citing_work=citing, ref_id=r.ref_id, licence=licence, fields=r.fields
        )
        ids = {"pmid": r.pmid} if r.pmid else {}
        if out.add(
            _doi_work(
                record,
                domain="biomed",
                source_id="pmc-oa",
                source_record=f"{citing}#{r.ref_id}",
                licence=licence,
                identifiers=ids,
                citing=cit,
            ),
            seen,
        ):
            n += 1
    n = 0
    for citing, licence, r in sorted(
        pmid_refs, key=lambda t: rank(gen.salt("pmc/pmid"), f"{t[2].pmid}|{t[0]}")
    ):
        if n >= pmid_only:
            break
        assert r.pmid is not None
        fields = pmc.pubmed_fields(summaries[r.pmid])
        if fields is None:
            continue
        cit = CitingRecord(
            source_id="pmc-oa", citing_work=citing, ref_id=r.ref_id, licence=licence, fields=r.fields
        )
        work = PoolWork(
            work_id=f"pmid:{r.pmid}",
            domain="biomed",
            work_kind="journal_article",
            identifiers={"pmid": r.pmid},
            registry="pubmed",
            fields=fields,
            citing=cit,
            source_id="pmc-oa",
            source_record=f"{citing}#{r.ref_id}",
            licence=licence,
            verifying_url=f"https://pubmed.ncbi.nlm.nih.gov/{r.pmid}/",
        )
        if out.add(work, seen):
            n += 1
    n = 0
    for citing, licence, r in sorted(
        bare_refs, key=lambda t: rank(gen.salt("pmc/bare"), f"{t[0]}|{t[2].ref_id}")
    ):
        if n >= unindexed:
            break
        if out.add(_unindexed(r.fields, "biomed", "pmc-oa", f"{citing}#{r.ref_id}", licence), seen):
            n += 1
    return out


_KIND_OF_TYPE: Final = {
    "article": "journal_article",
    "inproceedings": "proceedings_article",
    "book": "book",
    "incollection": "book_chapter",
    "phdthesis": "thesis",
    "techreport": "report",
    "misc": "webpage",
}


def _unindexed(fields: PoolFields, domain: str, source_id: str, source_record: str, licence: str) -> PoolWork:
    """A reference without any persistent identifier: gold fields are the citing source's."""
    ids: dict[str, str] = {}
    if fields.isbn:
        ids["isbn"] = re.sub(r"[^0-9Xx]", "", fields.isbn)
    work_id = f"isbn:{ids['isbn']}" if "isbn" in ids else f"ref:{source_id}/{source_record}"
    url = fields.url or "https://search.worldcat.org/search?q=" + quote(fields.title or "")
    return PoolWork(
        work_id=work_id,
        domain=domain,
        work_kind=_KIND_OF_TYPE.get(fields.entry_type, "other"),
        identifiers=ids,
        registry=None,
        fields=fields,
        source_id=source_id,
        source_record=source_record,
        licence=licence,
        verifying_url=url,
        hard_cases=("no_registry_record",),
    )


# -- physics and mathematics (arXiv API metadata + Crossref) -----------------------------------------


def _arxiv_author(name: str) -> PoolAuthor:
    return dblp.dblp_author(normalize_space(name))


def arxiv_entries(body: bytes) -> list[dict[str, Any]]:
    root = pmc.parse_xml(body)
    if root is None:
        return []
    out: list[dict[str, Any]] = []
    for entry in root.iter(f"{_ATOM}entry"):
        ident = normalize_space(entry.findtext(f"{_ATOM}id") or "")
        m = _ARXIV_ID.search(ident)
        if not m:
            continue
        out.append(
            {
                "arxiv": m.group(1),
                "title": clean_markup(entry.findtext(f"{_ATOM}title") or ""),
                "authors": [
                    normalize_space(a.findtext(f"{_ATOM}name") or "") for a in entry.iter(f"{_ATOM}author")
                ],
                "published": normalize_space(entry.findtext(f"{_ATOM}published") or ""),
                "doi": normalize_space(entry.findtext(f"{_ARXIV}doi") or "").lower() or None,
                "journal_ref": normalize_space(entry.findtext(f"{_ARXIV}journal_ref") or "") or None,
                "category": (
                    entry.find(f"{_ARXIV}primary_category").get("term")
                    if entry.find(f"{_ARXIV}primary_category") is not None
                    else None
                ),
            }
        )
    return out


def _preprint_work(e: dict[str, Any], relations: Iterable[PoolRelation] = ()) -> PoolWork:
    arxiv_id = e["arxiv"]
    doi = f"10.48550/arxiv.{arxiv_id}".lower()
    year = int(e["published"][:4]) if e["published"][:4].isdigit() else None
    fields = PoolFields(
        entry_type="misc",
        title=e["title"],
        authors=tuple(_arxiv_author(a) for a in e["authors"] if a),
        year=year,
        arxiv=arxiv_id,
        doi=doi,
    )
    return PoolWork(
        work_id=f"arxiv:{arxiv_id}",
        domain="physics",
        work_kind="preprint",
        identifiers={"arxiv": arxiv_id, "doi": doi},
        registry="arxiv",
        fields=fields,
        source_id="arxiv-api",
        source_record=arxiv_id,
        licence="CC0-1.0",
        verifying_url=f"https://arxiv.org/abs/{arxiv_id}",
        relations=tuple(relations),
    )


def physics_works(
    fetcher: Fetcher,
    *,
    published: int = 100,
    preprints: int = 40,
    collab: int = 4,
    gen: Generation = GENERATION_1,
    exclusion: Exclusion | None = None,
) -> Harvest:
    out = Harvest(exclusion=exclusion)
    published, preprints, collab = gen.quota(published), gen.quota(preprints), gen.quota(collab)
    entries: dict[str, dict[str, Any]] = {}
    for q in gen.physics_queries:
        url = (
            "https://export.arxiv.org/api/query?search_query="
            + quote(q)
            + "&start=0&max_results=100&sortBy=submittedDate&sortOrder=ascending"
        )
        out.queries.append(url)
        res = fetcher.get(url)
        if not res.ok:
            out.skipped.append((q, f"arxiv query failed: {res.error}"))
            continue
        for e in arxiv_entries(res.body):
            entries.setdefault(e["arxiv"], e)
    collab_entries: list[dict[str, Any]] = []
    url = (
        "https://export.arxiv.org/api/query?search_query="
        + quote(gen.collaboration_query)
        + "&start=0&max_results=40&sortBy=submittedDate&sortOrder=ascending"
    )
    out.queries.append(url)
    res = fetcher.get(url)
    if res.ok:
        collab_entries = [e for e in arxiv_entries(res.body) if e["doi"]]
    with_doi = sorted(
        (e for e in entries.values() if e["doi"]), key=lambda e: rank(gen.salt("arxiv/pub"), e["arxiv"])
    )
    candidates = (
        with_doi[: int(published * 1.3)]
        + sorted(collab_entries, key=lambda e: rank(gen.salt("arxiv/collab"), e["arxiv"]))[: collab * 2]
    )
    agencies = registration_agencies(fetcher, sorted({e["doi"] for e in candidates}))
    seen: set[str] = set()
    n_pub = n_collab = 0
    paired: list[dict[str, Any]] = []
    for e in candidates:
        is_collab = e in collab_entries
        if (is_collab and n_collab >= collab) or (not is_collab and n_pub >= published):
            continue
        agency = agencies.get(e["doi"])
        record = lookup(fetcher, e["doi"], agency) if agency not in (None, "DOI does not exist") else None
        if record is None:
            out.skipped.append((f"doi:{e['doi']}", f"no open registry record ({agency})"))
            continue
        tags = ["collaboration_paper"] if is_collab else []
        pair = rank(gen.salt("arxiv/pair"), e["arxiv"]) < "4"  # about a quarter keep their preprint twin
        rels = [PoolRelation(kind="has_preprint", work_id=f"arxiv:{e['arxiv']}")] if pair else []
        if pair:
            tags.append("has_preprint")
        work = _doi_work(
            record,
            domain="physics",
            source_id="arxiv-api",
            source_record=e["arxiv"],
            licence="CC0-1.0",
            identifiers={"arxiv": e["arxiv"]},
            hard_cases=tags,
            relations=rels,
        )
        if out.add(work, seen):
            if is_collab:
                n_collab += 1
            else:
                n_pub += 1
            if pair:
                paired.append(e)
    n_pre = 0
    for e in paired:
        if n_pre >= preprints:
            break
        work = _preprint_work(e, [PoolRelation(kind="preprint_of", work_id=f"doi:{e['doi']}")])
        if out.add(work.model_copy(update={"hard_cases": ("related_version",)}), seen):
            n_pre += 1
    for e in sorted(
        (e for e in entries.values() if not e["doi"]), key=lambda e: rank(gen.salt("arxiv/pre"), e["arxiv"])
    ):
        if n_pre >= preprints:
            break
        if out.add(_preprint_work(e), seen):
            n_pre += 1
    return out


# -- humanities (Crossref: CC BY journals, open-access books, non-English journals) ------------------

HUMANITIES_JOURNALS: Final[tuple[tuple[str, str], ...]] = (
    ("2397-1835", "Glossa"),
    ("2056-6700", "Open Library of Humanities"),
)
HUMANITIES_BOOK_PREFIXES: Final[tuple[str, ...]] = ("10.11647", "10.14324")
_SELECT: Final = (
    "DOI,title,subtitle,author,editor,issued,container-title,short-container-title,volume,issue,page,type,"
    "license,publisher,ISBN,ISSN,reference"
)


def _crossref_items(fetcher: Fetcher, url: str, out: Harvest) -> list[dict[str, Any]]:
    out.queries.append(url)
    res = fetcher.get(url)
    if not res.ok:
        out.skipped.append((url, f"crossref query failed: {res.error}"))
        return []
    try:
        data = json.loads(res.body)
    except ValueError:
        return []
    items = data.get("message", {}).get("items", []) if isinstance(data, dict) else []
    return [i for i in items if isinstance(i, dict)]


def _licence_of(item: dict[str, Any]) -> str | None:
    for lic in item.get("license", []) or []:
        url = lic.get("URL") if isinstance(lic, dict) else None
        if isinstance(url, str):
            accepted = pmc.accepted_licence(url)
            if accepted:
                return accepted
    return None


def _crossref_ref_authors(raw: str) -> tuple[PoolAuthor, ...]:
    """Glossa/OLH deposits: ``Family\\nGiven`` blocks separated by blank lines."""
    blocks = [b for b in raw.split("\n\n") if b.strip()]
    out: list[PoolAuthor] = []
    for b in blocks:
        lines = [normalize_space(x) for x in b.split("\n") if x.strip()]
        if not lines:
            continue
        out.append(PoolAuthor(family=lines[0], given=" ".join(lines[1:])))
    return tuple(out)


def humanities_works(
    fetcher: Fetcher,
    *,
    articles: int = 40,
    cited_doi: int = 30,
    cited_books: int = 55,
    books: int = 25,
    non_english: int = 20,
    gen: Generation = GENERATION_1,
    exclusion: Exclusion | None = None,
) -> Harvest:
    out = Harvest(exclusion=exclusion)
    articles, cited_doi, cited_books = gen.quota(articles), gen.quota(cited_doi), gen.quota(cited_books)
    books, non_english = gen.quota(books), gen.quota(non_english)
    hy0, hy1 = gen.humanities_years
    by0, by1 = gen.book_years
    ny0, ny1 = gen.non_english_years
    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    for issn, _name in HUMANITIES_JOURNALS:
        items += _crossref_items(
            fetcher,
            f"https://api.crossref.org/works?filter=issn:{issn},type:journal-article,from-pub-date:{hy0},"
            f"until-pub-date:{hy1},has-references:true&rows=100&sort=published&order=asc&select={_SELECT}",
            out,
        )
    items = [i for i in items if _licence_of(i) is not None]
    items.sort(key=lambda i: rank(gen.salt("hum/article"), str(i.get("DOI", "")).lower()))
    n = 0
    citing_pool: list[tuple[dict[str, Any], str]] = []
    for item in items:
        mapped = crossref_record(item)
        if mapped is None or n >= articles:
            if mapped is not None:
                citing_pool.append((item, _licence_of(item) or ""))
            continue
        rec = RegistryRecord("crossref", "Crossref", mapped[0], mapped[1])
        if out.add(
            _doi_work(
                rec,
                domain="humanities",
                source_id="crossref-humanities",
                source_record=rec.fields.doi or "",
                licence="facts",
            ),
            seen,
        ):
            n += 1
            citing_pool.append((item, _licence_of(item) or ""))
    # references of the CC BY articles: cited DOIs (with the citing form) and cited books without DOI
    ref_dois: list[tuple[str, dict[str, Any], str, str]] = []
    ref_books: list[tuple[dict[str, Any], str, str]] = []
    for item, licence in citing_pool:
        citing_doi = str(item.get("DOI", "")).lower()
        for ref in item.get("reference", []) or []:
            if not isinstance(ref, dict):
                continue
            if isinstance(ref.get("DOI"), str):
                ref_dois.append((ref["DOI"].lower(), ref, citing_doi, licence))
            elif (
                ref.get("volume-title")
                and ref.get("author")
                and ref.get("year")
                and not ref.get("unstructured")
            ):
                ref_books.append((ref, citing_doi, licence))
    chosen: dict[str, tuple[dict[str, Any], str, str]] = {}
    for doi, ref, citing_doi, licence in sorted(
        ref_dois, key=lambda t: rank(gen.salt("hum/refdoi"), f"{t[0]}|{t[2]}")
    ):
        if doi not in chosen and len(chosen) < int(cited_doi * 1.4):
            chosen[doi] = (ref, citing_doi, licence)
    agencies = registration_agencies(fetcher, sorted(chosen))
    n = 0
    for doi in sorted(chosen, key=lambda d: rank(gen.salt("hum/refdoi2"), d)):
        if n >= cited_doi:
            break
        ref, citing_doi, licence = chosen[doi]
        agency = agencies.get(doi)
        record = lookup(fetcher, doi, agency) if agency not in (None, "DOI does not exist") else None
        if record is None:
            out.skipped.append((f"doi:{doi}", f"no open registry record ({agency})"))
            continue
        cit_fields = _crossref_ref_fields(ref, record.fields.entry_type)
        cit = (
            CitingRecord(
                source_id="crossref-humanities",
                citing_work=f"doi:{citing_doi}",
                ref_id=str(ref.get("key", "")),
                licence=licence,
                fields=cit_fields,
            )
            if cit_fields
            else None
        )
        if out.add(
            _doi_work(
                record,
                domain="humanities",
                source_id="crossref-humanities",
                source_record=f"{citing_doi}#{ref.get('key', '')}",
                licence=licence,
                citing=cit,
            ),
            seen,
        ):
            n += 1
    n = 0
    for ref, citing_doi, licence in sorted(
        ref_books, key=lambda t: rank(gen.salt("hum/book"), f"{t[1]}|{t[0].get('key')}")
    ):
        if n >= cited_books:
            break
        fields = _crossref_ref_fields(ref, "book")
        if fields is None or not fields.title:
            continue
        work = _unindexed(
            fields, "humanities", "crossref-humanities", f"{citing_doi}#{ref.get('key', '')}", licence
        )
        if out.add(work, seen):
            n += 1
    # open-access books with DOIs
    book_items: list[dict[str, Any]] = []
    for prefix in HUMANITIES_BOOK_PREFIXES:
        for kind in ("book", "monograph", "edited-book"):
            book_items += _crossref_items(
                fetcher,
                f"https://api.crossref.org/works?filter=prefix:{prefix},type:{kind},from-pub-date:{by0},"
                f"until-pub-date:{by1}&rows=60&sort=published&order=asc&select={_SELECT}",
                out,
            )
    n = 0
    for item in sorted(book_items, key=lambda i: rank(gen.salt("hum/oabook"), str(i.get("DOI", "")).lower())):
        if n >= books:
            break
        mapped = crossref_record(item)
        if mapped is None or (not mapped[0].authors and not mapped[0].editors):
            continue
        rec = RegistryRecord("crossref", "Crossref", mapped[0], mapped[1])
        if out.add(
            _doi_work(
                rec,
                domain="humanities",
                source_id="crossref-humanities",
                source_record=rec.fields.doi or "",
                licence="facts",
            ),
            seen,
        ):
            n += 1
    # non-English journal articles
    for prefix, query, lang in gen.non_english_queries:
        got = _crossref_items(
            fetcher,
            f"https://api.crossref.org/works?filter=prefix:{prefix},type:journal-article,from-pub-date:{ny0},"
            f"until-pub-date:{ny1}&query.bibliographic={quote(query)}&rows=60&select={_SELECT}",
            out,
        )
        n = 0
        for item in sorted(got, key=lambda i: rank(gen.salt(f"hum/{lang}"), str(i.get("DOI", "")).lower())):
            if n >= non_english // len(gen.non_english_queries):
                break
            mapped = crossref_record(item)
            if mapped is None or not mapped[0].authors:
                continue
            rec = RegistryRecord("crossref", "Crossref", mapped[0], mapped[1])
            if out.add(
                _doi_work(
                    rec,
                    domain="humanities",
                    source_id="crossref-humanities",
                    source_record=rec.fields.doi or "",
                    licence="facts",
                    hard_cases=("non_english",),
                ),
                seen,
            ):
                n += 1
    return out


def _crossref_ref_fields(ref: dict[str, Any], entry_type: str) -> PoolFields | None:
    """The citing form of a deposited structured reference."""
    authors = _crossref_ref_authors(str(ref.get("author", "")))
    if not authors:
        return None
    year = ref.get("year")
    m = re.search(r"\d{4}", str(year or ""))
    title = ref.get("article-title") or ref.get("volume-title")
    container = ref.get("journal-title") if ref.get("article-title") else None
    if entry_type == "incollection" and ref.get("volume-title") and ref.get("article-title"):
        container = ref.get("volume-title")
    pages = ref.get("first-page")
    isbn = ref.get("ISBN")
    return PoolFields(
        entry_type=entry_type,
        title=normalize_space(str(title)) if title else None,
        authors=authors,
        authors_truncated=False,
        year=int(m.group(0)) if m else None,
        container=normalize_space(str(container)) if container else None,
        volume=normalize_space(str(ref["volume"])) if ref.get("volume") else None,
        pages=normalize_space(str(pages)) if pages else None,
        isbn=normalize_space(str(isbn)).replace("http://id.crossref.org/isbn/", "") if isbn else None,
        doi=str(ref["DOI"]).lower() if isinstance(ref.get("DOI"), str) else None,
    )


# -- DataCite: theses, software, datasets, reports ------------------------------------------------------


def datacite_works(
    fetcher: Fetcher, *, gen: Generation = GENERATION_1, exclusion: Exclusion | None = None
) -> Harvest:
    out = Harvest(exclusion=exclusion)
    seen: set[str] = set()
    for query, domain, quota0 in gen.datacite_queries:
        quota = gen.quota(quota0)
        url = f"https://api.datacite.org/dois?query={quote(query)}&page%5Bsize%5D=100&sort=created"
        out.queries.append(url)
        res = fetcher.get(url)
        if not res.ok:
            out.skipped.append((query, f"datacite query failed: {res.error}"))
            continue
        try:
            data = json.loads(res.body)
        except ValueError:
            continue
        rows = [d.get("attributes", {}) for d in data.get("data", []) if isinstance(d, dict)]
        n = 0
        for attrs in sorted(
            rows, key=lambda a: rank(gen.salt(f"datacite/{domain}"), str(a.get("doi", "")).lower())
        ):
            if n >= quota:
                break
            mapped = datacite_fields(attrs)
            if mapped is None:
                continue
            fields, kind = mapped
            persons = [a for a in fields.authors if not a.literal]
            if not persons or len(title_key(fields.title or "").split()) < 3 or fields.year is None:
                continue
            rec = RegistryRecord("datacite", "DataCite", fields, kind)
            if out.add(
                _doi_work(
                    rec,
                    domain=domain,
                    source_id="datacite-api",
                    source_record=fields.doi or "",
                    licence="CC0-1.0",
                    hard_cases=("ra_datacite",),
                ),
                seen,
            ):
                n += 1
    return out


# -- standards and agency reports: RFCs (Crossref 10.17487) and NIST publications (10.6028) -------------


def standards_works(
    fetcher: Fetcher,
    *,
    rfcs: int = 15,
    nist: int = 10,
    gen: Generation = GENERATION_1,
    exclusion: Exclusion | None = None,
) -> Harvest:
    out = Harvest(exclusion=exclusion)
    rfcs, nist = gen.quota(rfcs), gen.quota(nist)
    ry0, ry1 = gen.rfc_years
    seen: set[str] = set()
    url = "https://www.rfc-editor.org/rfc-index.xml"
    out.queries.append(url)
    res = fetcher.get(url)
    numbers: list[str] = []
    if res.ok:
        root = pmc.parse_xml(res.body)
        ns = "{https://www.rfc-editor.org/rfc-index}"
        if root is not None:
            for entry in root.iter(f"{ns}rfc-entry"):
                doc = entry.findtext(f"{ns}doc-id") or ""
                status = entry.findtext(f"{ns}current-status") or ""
                year = entry.findtext(f"{ns}date/{ns}year") or "0"
                if (
                    doc.startswith("RFC")
                    and status in ("PROPOSED STANDARD", "INTERNET STANDARD", "INFORMATIONAL")
                    and year.isdigit()
                    and ry0 <= int(year) <= ry1
                ):
                    numbers.append(doc)
    if exclusion is not None:
        numbers = [d for d in numbers if f"doi:10.17487/{d.lower()}" not in exclusion.keys]
    picked = sorted(numbers, key=lambda d: rank(gen.salt("rfc"), d))[: rfcs + 5]
    dois = [f"10.17487/{d.lower()}" for d in picked]
    agencies = registration_agencies(fetcher, dois)
    n = 0
    for doc, doi in zip(picked, dois, strict=True):
        if n >= rfcs:
            break
        record = lookup(fetcher, doi, agencies.get(doi))
        if record is None:
            out.skipped.append((doc, "no Crossref record"))
            continue
        work = _doi_work(
            record,
            domain="cs",
            source_id="rfc-index",
            source_record=doc,
            licence="facts",
            identifiers={"rfc": doc},
            work_kind="standard",
        )
        if out.add(work, seen):
            n += 1
    items = _crossref_items(
        fetcher,
        f"https://api.crossref.org/works?filter=prefix:10.6028,type:report,from-pub-date:{gen.nist_years[0]},"
        f"until-pub-date:{gen.nist_years[1]}&rows=100&sort=published&order=asc&select={_SELECT}",
        out,
    )
    n = 0
    for item in sorted(items, key=lambda i: rank(gen.salt("nist"), str(i.get("DOI", "")).lower())):
        if n >= nist:
            break
        mapped = crossref_record(item)
        if mapped is None or not mapped[0].authors:
            continue
        rec = RegistryRecord("crossref", "Crossref", mapped[0], mapped[1])
        if out.add(
            _doi_work(
                rec,
                domain="physics",
                source_id="nist-crossref",
                source_record=rec.fields.doi or "",
                licence="facts",
            ),
            seen,
        ):
            n += 1
    return out


# -- synthetic name parts --------------------------------------------------------------------------------


def surnames(fetcher: Fetcher, *, top: int = 2000) -> tuple[list[Surname], str]:
    """The ``top`` most frequent surnames of the US Census 2010 surname table (public domain)."""
    url = "https://www2.census.gov/topics/genealogy/2010surnames/names.zip"
    res = fetcher.get(url)
    if not res.ok:
        raise RuntimeError(f"census surname table unavailable: {res.error}")
    with zipfile.ZipFile(io.BytesIO(res.body)) as zf:
        member = next(n for n in sorted(zf.namelist()) if n.lower().endswith(".csv"))
        text = zf.read(member).decode("latin-1")
    out: list[Surname] = []
    for line in text.splitlines()[1:]:
        parts = line.split(",")
        if len(parts) < 2 or not parts[1].isdigit():
            continue
        name = parts[0].strip()
        if not name.isalpha() or name == "ALL OTHER NAMES":
            continue
        out.append(Surname(name=name.capitalize(), rank=int(parts[1])))
        if len(out) >= top:
            break
    return out, url
