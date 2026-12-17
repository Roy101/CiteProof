"""Biomedical works from the reference lists of CC BY / CC0 articles in PubMed Central.

Steps:

1. ``esearch`` (db=pmc) with the ``cc by license`` / ``cc0 license`` filters for a fixed list
   of topic queries; the candidate articles are ranked by SHA-256 and taken in rank order.
2. ``efetch`` returns the article's JATS XML. The licence is re-checked in the JATS
   ``<license>``/``<ali:license_ref>`` element: only CC BY (any version) and CC0 are accepted;
   non-commercial, no-derivatives and share-alike variants are rejected.
3. Every ``<ref>`` with a structured citation (``element-citation`` or ``mixed-citation``) is
   kept as a :class:`~citeproof_bench.pools.CitingRecord`: how the citing article wrote it.
4. Gold fields come from the registry record of the cited work: Crossref (or DataCite) when
   the reference or PubMed gives a DOI, otherwise the PubMed record of its PMID. References
   with neither identifier keep the citing fields as gold and have no registry record
   (``genuine_unindexed`` candidates; the landing page is to be checked by a person).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Final

from lxml import etree

from citeproof_bench.generators.sources.fetch import Fetcher
from citeproof_bench.generators.text import clean_markup, normalize_space
from citeproof_bench.pools import PoolAuthor, PoolFields

__all__ = [
    "JatsRef",
    "accepted_licence",
    "expand_pages",
    "jats_licence",
    "jats_refs",
    "pubmed_fields",
]

_EUTILS: Final = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
_CC_BY: Final = re.compile(r"creativecommons\.org/licenses/by/\d\.\d", re.IGNORECASE)
_CC0: Final = re.compile(r"creativecommons\.org/publicdomain/zero/", re.IGNORECASE)
_XLINK: Final = "{http://www.w3.org/1999/xlink}href"
_ALI: Final = "{http://www.niso.org/schemas/ali/1.0/}license_ref"


def accepted_licence(url: str) -> str | None:
    """``CC-BY-x.y`` or ``CC0-1.0`` for an accepted licence URL, else None."""
    m = _CC_BY.search(url)
    if m:
        return "CC-BY-" + m.group(0).rsplit("/", 1)[-1]
    if _CC0.search(url):
        return "CC0-1.0"
    return None


def jats_licence(root: etree._Element) -> str | None:
    """The accepted licence id of a JATS article, or None."""
    urls: list[str] = []
    for lic in root.iter("license"):
        href = lic.get(_XLINK)
        if href:
            urls.append(href)
    for ref in root.iter(_ALI):
        if ref.text:
            urls.append(ref.text.strip())
    accepted = {accepted_licence(u) for u in urls}
    accepted.discard(None)
    rejected = [u for u in urls if accepted_licence(u) is None and "creativecommons.org" in u]
    if rejected or len(accepted) != 1:
        return None
    return next(iter(accepted))


def expand_pages(pages: str | None) -> str | None:
    """``974-81`` -> ``974-981`` (abbreviated last page written out); other values unchanged."""
    if not pages:
        return None
    m = re.fullmatch(r"(\d+)\s*[-–]+\s*(\d+)", pages.strip())  # noqa: RUF001 - Unicode dashes and quotes are matched on purpose
    if not m:
        return pages.strip()
    first, last = m.group(1), m.group(2)
    if len(last) < len(first) and int(last) < int(first[-len(last) :]) + 10 ** len(last):
        last = first[: len(first) - len(last)] + last
        if int(last) < int(first):
            return pages.strip()
    return f"{first}-{last}"


def _t(el: etree._Element | None) -> str | None:
    if el is None:
        return None
    text = clean_markup("".join(el.itertext()))
    return text or None


@dataclass(frozen=True)
class JatsRef:
    ref_id: str
    publication_type: str
    fields: PoolFields
    doi: str | None
    pmid: str | None


_JATS_TYPES: Final = {
    "journal": "article",
    "book": "book",
    "report": "techreport",
    "thesis": "phdthesis",
    "web": "misc",
    "webpage": "misc",
    "confproc": "inproceedings",
    "other": "misc",
    "software": "misc",
    "data": "misc",
}


def _ref_fields(cit: etree._Element) -> tuple[PoolFields, str | None, str | None, str]:
    ptype = (cit.get("publication-type") or "other").lower()
    authors: list[PoolAuthor] = []
    truncated = False
    editors: list[PoolAuthor] = []
    groups = cit.findall("person-group") or [cit]
    for group in groups:
        target = editors if group.get("person-group-type") == "editor" else authors
        for child in group:
            if child.tag == "name":
                family = _t(child.find("surname"))
                given = _t(child.find("given-names")) or ""
                if family:
                    target.append(PoolAuthor(family=family, given=given))
            elif child.tag == "collab":
                name = _t(child)
                if name:
                    target.append(PoolAuthor(family=name, literal=True))
            elif child.tag == "etal":
                truncated = True
    doi = pmid = None
    for pid in cit.findall("pub-id"):
        kind = (pid.get("pub-id-type") or "").lower()
        value = normalize_space(pid.text or "")
        if kind == "doi" and value.startswith("10."):
            doi = value.lower()
        elif kind == "pmid" and value.isdigit():
            pmid = value
    title = _t(cit.find("article-title"))
    chapter = _t(cit.find("chapter-title"))
    source = _t(cit.find("source"))
    entry_type = _JATS_TYPES.get(ptype, "misc")
    container = None
    if entry_type == "article":
        container = source
    elif entry_type == "book" and chapter:
        entry_type, title, container = "incollection", chapter, source
    elif entry_type in ("book", "techreport", "phdthesis", "misc") and not title:
        title = source
    elif entry_type == "inproceedings":
        container = _t(cit.find("conf-name")) or source
    fpage, lpage = _t(cit.find("fpage")), _t(cit.find("lpage"))
    pages = f"{fpage}-{lpage}" if fpage and lpage else (fpage or _t(cit.find("elocation-id")))
    year_text = _t(cit.find("year")) or ""
    m = re.search(r"\d{4}", year_text)
    fields = PoolFields(
        entry_type=entry_type,
        title=title.rstrip(".") if title else None,
        authors=tuple(authors),
        authors_truncated=truncated,
        editors=tuple(editors),
        year=int(m.group(0)) if m else None,
        container=container,
        volume=_t(cit.find("volume")),
        issue=_t(cit.find("issue")),
        pages=pages,
        publisher=_t(cit.find("publisher-name")),
        address=_t(cit.find("publisher-loc")),
        edition=_t(cit.find("edition")),
        doi=doi,
        pmid=pmid,
        url=_t(cit.find("uri")) or _t(cit.find("ext-link")),
    )
    return fields, doi, pmid, ptype


def jats_refs(root: etree._Element) -> list[JatsRef]:
    out: list[JatsRef] = []
    for ref in root.iter("ref"):
        cit = ref.find("element-citation")
        if cit is None:
            cit = ref.find("mixed-citation")
        if cit is None:
            continue
        ref_id = ref.get("id") or ""
        try:
            fields, doi, pmid, ptype = _ref_fields(cit)
        except ValueError:
            continue
        if not ref_id or not fields.title or not fields.authors:
            continue
        out.append(JatsRef(ref_id, ptype, fields, doi, pmid))
    return out


def parse_xml(body: bytes) -> etree._Element | None:
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)
    try:
        return etree.fromstring(body, parser)
    except etree.XMLSyntaxError:
        return None


def esearch(fetcher: Fetcher, query: str, retmax: int = 60) -> list[str]:
    term = f'("cc by license"[filter] OR "cc0 license"[filter]) AND {query}[title] AND 2014:2020[pdat]'
    from urllib.parse import quote

    result = fetcher.get(f"{_EUTILS}/esearch.fcgi?db=pmc&retmax={retmax}&term={quote(term)}")
    if not result.ok:
        return []
    root = parse_xml(result.body)
    if root is None:
        return []
    return sorted(normalize_space(e.text or "") for e in root.iter("Id") if (e.text or "").strip().isdigit())


def efetch_article(fetcher: Fetcher, pmcid: str) -> etree._Element | None:
    result = fetcher.get(f"{_EUTILS}/efetch.fcgi?db=pmc&id={pmcid}")
    if not result.ok:
        return None
    return parse_xml(result.body)


def pubmed_summaries(fetcher: Fetcher, pmids: Iterable[str]) -> dict[str, dict[str, Any]]:
    ids = sorted(set(pmids))
    out: dict[str, dict[str, Any]] = {}
    for start in range(0, len(ids), 150):
        chunk = ids[start : start + 150]
        result = fetcher.get(f"{_EUTILS}/esummary.fcgi?db=pubmed&retmode=json&id={','.join(chunk)}")
        if not result.ok:
            continue
        try:
            data = json.loads(result.body)
        except ValueError:
            continue
        res = data.get("result", {}) if isinstance(data, dict) else {}
        for uid in res.get("uids", []):
            if isinstance(res.get(uid), dict) and "error" not in res[uid]:
                out[str(uid)] = res[uid]
    return out


def pubmed_doi(summary: dict[str, Any]) -> str | None:
    for aid in summary.get("articleids", []) or []:
        if isinstance(aid, dict) and aid.get("idtype") == "doi":
            value = str(aid.get("value", "")).strip().lower()
            if value.startswith("10."):
                return value
    return None


def pubmed_fields(summary: dict[str, Any]) -> PoolFields | None:
    """Gold fields from a PubMed ``esummary`` record (journal articles only)."""
    title = clean_markup(str(summary.get("title", ""))).rstrip(".")
    if not title:
        return None
    authors: list[PoolAuthor] = []
    for a in summary.get("authors", []) or []:
        name = normalize_space(str(a.get("name", ""))) if isinstance(a, dict) else ""
        if not name:
            continue
        if a.get("authtype") == "CollectiveName":
            authors.append(PoolAuthor(family=name, literal=True))
            continue
        parts = name.split()
        if len(parts) >= 2 and parts[-1].isupper() and len(parts[-1]) <= 4:
            authors.append(PoolAuthor(family=" ".join(parts[:-1]), given=" ".join(parts[-1])))
        else:
            authors.append(PoolAuthor(family=name))
    m = re.match(r"(\d{4})", str(summary.get("pubdate", "")))
    return PoolFields(
        entry_type="article",
        title=title,
        authors=tuple(authors),
        year=int(m.group(1)) if m else None,
        container=normalize_space(str(summary.get("fulljournalname", ""))) or None,
        container_short=normalize_space(str(summary.get("source", ""))) or None,
        volume=normalize_space(str(summary.get("volume", ""))) or None,
        issue=normalize_space(str(summary.get("issue", ""))) or None,
        pages=expand_pages(normalize_space(str(summary.get("pages", ""))) or None),
        pmid=str(summary.get("uid")) if summary.get("uid") else None,
        doi=pubmed_doi(summary),
    )
