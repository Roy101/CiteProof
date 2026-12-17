"""Computer-science works from the DBLP XML dump (CC0; https://dblp.org/xml/).

The DBLP search API answers automated clients with an anti-bot challenge, so sourcing reads
the official monthly dump instead. Selection is deterministic for a given dump: every record
gets a SHA-256 rank (:func:`citeproof_bench.seeds.rank`), each stratum keeps the records whose
rank falls below a fixed fraction, and the final pool takes the lowest ranks per stratum.

Pass 1 selects candidates per stratum. Pass 2 finds, for the selected works, the arXiv (CoRR)
versions with the same title and a shared author (``preprint`` relations), journal versions of
conference papers (``extended_version``), different works with the same title (hard case
``common_title``) and the full titles of the proceedings that the selected conference papers
belong to.

Works with a DOI take their gold fields from the DOI's registry record (Crossref or DataCite,
fetched in the enrichment step); works without a DOI take them from the DBLP record, the
registry that indexes them.
"""

from __future__ import annotations

import gzip
import json
import pathlib
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any, Final

from lxml import etree

from citeproof_bench.generators.sources.generation import (
    GENERATION_1,
    MIN_TITLE_TOKENS,
    Exclusion,
    Generation,
)
from citeproof_bench.generators.text import normalize_space, strip_dblp_homonym, title_key
from citeproof_bench.pools import PoolAuthor, PoolFields
from citeproof_bench.seeds import rank

__all__ = [
    "RECORD_TAGS",
    "STRATA",
    "DblpRecord",
    "Stratum",
    "dblp_author",
    "iter_records",
    "pass_one",
    "pass_two",
    "record_fields",
    "record_identity",
    "select",
]

RECORD_TAGS: Final = frozenset(
    {"article", "inproceedings", "proceedings", "book", "incollection", "phdthesis", "mastersthesis"}
)
_DOI_EE: Final = re.compile(r"^https?://(?:dx\.)?doi\.org/(10\.\d{4,9}/\S+)$", re.IGNORECASE)
_ARXIV_EE: Final = re.compile(
    r"^https?://arxiv\.org/abs/(\d{4}\.\d{4,5}|[a-z\-]+(?:\.[A-Z]{2})?/\d{7})", re.I
)
_PART: Final = re.compile(r"\bpart (i|ii|iii|iv|1|2|3|4)\b")
_PARTICLES: Final = frozenset(
    {"van", "von", "de", "der", "den", "da", "di", "del", "della", "le", "la", "du", "dos"}
)
_SUFFIXES: Final = frozenset({"Jr.", "Sr.", "II", "III", "IV"})
_GENERIC: Final = frozenset(
    {
        "introduction",
        "editorial",
        "preface",
        "foreword",
        "guest editorial",
        "editorial introduction",
        "editor s introduction",
        "in memoriam",
        "conclusion",
        "overview",
    }
)
#: DBLP key prefixes of venues whose papers carry no DOI (NeurIPS/NIPS, ICLR, ICML/PMLR,
#: USENIX, older ACL).
NODOI_VENUES: Final = (
    "conf/nips/",
    "conf/iclr/",
    "conf/icml/",
    "conf/uss/",
    "conf/usenix/",
    "conf/osdi/",
    "conf/nsdi/",
    "conf/fast/",
    "conf/acl/",
    "conf/colt/",
    "conf/aistats/",
)


@dataclass
class DblpRecord:
    """The parts of one DBLP record the sourcing needs."""

    tag: str
    key: str
    publtype: str | None
    fields: dict[str, list[str]] = field(default_factory=dict)

    def first(self, name: str) -> str | None:
        values = self.fields.get(name)
        return values[0] if values else None

    @property
    def doi(self) -> str | None:
        for ee in self.fields.get("ee", []):
            m = _DOI_EE.match(ee.strip())
            if m:
                return m.group(1).lower()
        return None

    @property
    def arxiv(self) -> str | None:
        for ee in self.fields.get("ee", []):
            m = _ARXIV_EE.match(ee.strip())
            if m:
                return m.group(1)
        return None

    @property
    def year(self) -> int | None:
        y = self.first("year")
        return int(y) if y and y.isdigit() else None

    @property
    def title(self) -> str:
        return (self.first("title") or "").rstrip(".").strip()

    def to_json(self) -> dict[str, Any]:
        return {"tag": self.tag, "key": self.key, "publtype": self.publtype, "fields": self.fields}

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> DblpRecord:
        return cls(
            data["tag"], data["key"], data.get("publtype"), {k: list(v) for k, v in data["fields"].items()}
        )


def iter_records(dump: pathlib.Path, dtd: pathlib.Path) -> Iterator[DblpRecord]:
    """Stream the records of a ``dblp.xml.gz`` dump (entities resolved with ``dtd``)."""

    class _Resolver(etree.Resolver):  # type: ignore[misc]
        def resolve(self, system_url: str, public_id: str | None, context: Any) -> Any:
            if system_url.endswith("dblp.dtd"):
                return self.resolve_filename(str(dtd), context)
            return None

    with gzip.open(dump, "rb") as stream:
        parser = etree.iterparse(
            stream,
            events=("end",),
            load_dtd=True,
            resolve_entities=True,
            no_network=True,
            huge_tree=True,
            recover=False,
        )
        parser.resolvers.add(_Resolver())
        for _event, elem in parser:
            if elem.tag not in RECORD_TAGS:
                continue
            rec = DblpRecord(elem.tag, elem.get("key", ""), elem.get("publtype"))
            for child in elem:
                if not isinstance(child.tag, str):
                    continue
                text = normalize_space("".join(child.itertext()))
                if text:
                    rec.fields.setdefault(child.tag, []).append(text)
            elem.clear()
            parent = elem.getparent()
            if parent is not None:
                while elem.getprevious() is not None:
                    del parent[0]
            yield rec


def dblp_author(name: str) -> PoolAuthor:
    """Split a DBLP display name (``Given [particles] Family [Jr.]``) into a :class:`PoolAuthor`."""
    tokens = strip_dblp_homonym(name).split()
    suffix = ""
    if len(tokens) > 2 and tokens[-1] in _SUFFIXES:
        suffix = tokens.pop()
    if len(tokens) == 1:
        return PoolAuthor(family=tokens[0], suffix=suffix)
    i = len(tokens) - 1
    while i > 1 and tokens[i - 1].lower() in _PARTICLES:
        i -= 1
    return PoolAuthor(family=" ".join(tokens[i:]), given=" ".join(tokens[:i]), suffix=suffix)


def _fraction(salt: str, key: str) -> float:
    return int(rank(salt, key)[:8], 16) / 2**32


@dataclass(frozen=True)
class Stratum:
    """One sampling stratum: a predicate, the keep fraction of pass 1 and the final quota."""

    name: str
    fraction: float
    quota: int
    accept: Callable[[DblpRecord], bool]
    work_kind: str
    hard_case: str | None = None
    group: Callable[[DblpRecord], str] | None = None


def _is_corr(r: DblpRecord) -> bool:
    return r.tag == "article" and (r.first("journal") or "") == "CoRR"


def _plain(r: DblpRecord) -> bool:
    return r.publtype is None and bool(r.fields.get("author")) and bool(r.title) and r.year is not None


def _journal_doi(r: DblpRecord) -> bool:
    year = r.year or 0
    return (
        r.tag == "article"
        and _plain(r)
        and not _is_corr(r)
        and r.doi is not None
        and 1995 <= year <= 2025
        and (r.first("volume") is not None)
    )


def _issue_group(r: DblpRecord) -> str:
    return "|".join((r.first("journal") or "", r.first("volume") or "", r.first("number") or ""))


def _proc_doi(r: DblpRecord) -> bool:
    year = r.year or 0
    return r.tag == "inproceedings" and _plain(r) and r.doi is not None and 2000 <= year <= 2025


def _proc_nodoi(r: DblpRecord) -> bool:
    year = r.year or 0
    if r.tag != "inproceedings" or not _plain(r) or r.doi is not None or year < 1990 or year > 2025:
        return False
    if r.key.startswith("conf/acl/") and year >= 2000:
        return False
    return r.key.startswith(NODOI_VENUES)


def _corr(r: DblpRecord) -> bool:
    year = r.year or 0
    return _is_corr(r) and _plain(r) and r.arxiv is not None and 2015 <= year <= 2024


def _book(r: DblpRecord) -> bool:
    return r.tag == "book" and _plain(r) and bool(r.fields.get("isbn")) and r.first("publisher") is not None


def _chapter(r: DblpRecord) -> bool:
    return r.tag == "incollection" and _plain(r) and r.doi is not None and r.first("booktitle") is not None


def _thesis(r: DblpRecord) -> bool:
    year = r.year or 0
    return r.tag == "phdthesis" and _plain(r) and r.first("school") is not None and year >= 1985


def _old(r: DblpRecord) -> bool:
    year = r.year or 9999
    return (
        r.tag == "article"
        and _plain(r)
        and not _is_corr(r)
        and r.doi is None
        and year < 1990
        and (r.first("volume") is not None)
    )


def _hard_part(r: DblpRecord) -> bool:
    return (
        r.tag in ("article", "inproceedings")
        and _plain(r)
        and r.doi is not None
        and bool(_PART.search(title_key(r.title)))
    )


def _hard_erratum(r: DblpRecord) -> bool:
    t = title_key(r.title)
    return (
        r.tag == "article"
        and r.publtype is None
        and r.doi is not None
        and bool(r.title)
        and (t.startswith(("erratum", "corrigendum", "correction to")))
    )


def _hard_generic(r: DblpRecord) -> bool:
    return r.tag == "article" and r.publtype is None and r.doi is not None and title_key(r.title) in _GENERIC


def _hard_names(r: DblpRecord) -> bool:
    if not (_journal_doi(r) or _proc_doi(r)):
        return False
    for name in r.fields.get("author", []):
        tokens = strip_dblp_homonym(name).split()
        if any(t.lower() in _PARTICLES for t in tokens[1:-1]) or (tokens and tokens[-1] in _SUFFIXES):
            return True
    return False


STRATA: Final[tuple[Stratum, ...]] = (
    Stratum("journal_doi", 0.0012, 120, _journal_doi, "journal_article", group=_issue_group),
    Stratum("proc_doi", 0.0004, 100, _proc_doi, "proceedings_article"),
    Stratum("proc_nodoi", 0.02, 90, _proc_nodoi, "proceedings_article"),
    Stratum("preprint", 0.001, 30, _corr, "preprint"),
    Stratum("book", 0.03, 25, _book, "book"),
    Stratum("chapter", 0.004, 15, _chapter, "book_chapter"),
    Stratum("thesis", 0.03, 30, _thesis, "thesis"),
    Stratum("old_nodoi", 0.004, 30, _old, "journal_article"),
    Stratum("hard_part", 0.1, 12, _hard_part, "journal_article", hard_case="multi_part"),
    Stratum("hard_erratum", 0.05, 10, _hard_erratum, "notice", hard_case="erratum"),
    Stratum("hard_generic", 0.02, 12, _hard_generic, "journal_article", hard_case="generic_title"),
    Stratum("hard_names", 0.002, 15, _hard_names, "journal_article", hard_case="name_particle_suffix"),
)


def pass_one(
    records: Iterator[DblpRecord], gen: Generation = GENERATION_1
) -> dict[str, list[dict[str, Any]]]:
    """Candidates per stratum (ranked records below the stratum's keep fraction)."""
    kept: dict[str, list[dict[str, Any]]] = {s.name: [] for s in STRATA}
    for rec in records:
        for s in STRATA:
            if not s.accept(rec):
                continue
            unit = s.group(rec) if s.group is not None else rec.key
            if _fraction(gen.salt(f"dblp/{s.name}"), unit) < s.fraction * gen.dblp_fraction_factor:
                kept[s.name].append(rec.to_json())
    return kept


def record_identity(r: DblpRecord) -> set[str]:
    """Identity keys of a DBLP record, in the form of :func:`generation.identity_keys`."""
    keys = {f"dblp:{r.key}", f"dblp:{r.key.lower()}"}
    if r.doi:
        keys.add(f"doi:{r.doi.lower()}")
    if r.arxiv:
        keys.add(f"arxiv:{r.arxiv.lower()}")
    tk = title_key(r.title)
    if len(tk.split()) >= MIN_TITLE_TOKENS:
        keys.add(f"title:{tk}")
    return keys


def select(
    candidates: dict[str, list[dict[str, Any]]],
    gen: Generation = GENERATION_1,
    exclusion: Exclusion | None = None,
) -> dict[str, list[DblpRecord]]:
    """The final records per stratum, lowest rank first, each DBLP key used once.

    Records whose identity is in ``exclusion`` (an earlier pool generation) are never chosen.
    """
    used: set[str] = set()
    out: dict[str, list[DblpRecord]] = {}

    def allowed(r: DblpRecord) -> bool:
        return r.key not in used and (exclusion is None or not exclusion.hits_any(record_identity(r)))

    for s in STRATA:
        recs = [DblpRecord.from_json(d) for d in candidates.get(s.name, [])]
        chosen: list[DblpRecord] = []
        quota = gen.quota(s.quota)
        if s.group is not None:
            groups: dict[str, list[DblpRecord]] = {}
            for r in recs:
                groups.setdefault(s.group(r), []).append(r)
            for g in sorted(groups, key=lambda g: rank(gen.salt(f"dblp/{s.name}"), g)):
                members = sorted(
                    (r for r in groups[g] if allowed(r)),
                    key=lambda r: rank(gen.salt(f"dblp/{s.name}/m"), r.key),
                )
                if len(members) < 2:
                    continue
                chosen.extend(members[:2])
                if len(chosen) >= quota:
                    break
        else:
            for r in sorted(recs, key=lambda r: rank(gen.salt(f"dblp/{s.name}"), r.key)):
                if not allowed(r):
                    continue
                chosen.append(r)
                if len(chosen) >= quota:
                    break
        used.update(r.key for r in chosen)
        out[s.name] = chosen
    return out


def _families(rec: DblpRecord) -> set[str]:
    return {dblp_author(a).family.lower() for a in rec.fields.get("author", [])}


def pass_two(records: Iterator[DblpRecord], selected: dict[str, list[DblpRecord]]) -> dict[str, Any]:
    """Relations and proceedings titles for the selected records (see the module docstring)."""
    by_title: dict[str, list[DblpRecord]] = {}
    crossrefs: set[str] = set()
    for recs in selected.values():
        for r in recs:
            by_title.setdefault(title_key(r.title), []).append(r)
            xref = r.first("crossref")
            if xref:
                crossrefs.add(xref)
    selected_keys = {r.key for recs in selected.values() for r in recs}
    relations: list[dict[str, Any]] = []
    proceedings: dict[str, str] = {}
    for rec in records:
        if rec.tag == "proceedings" and rec.key in crossrefs and rec.title:
            proceedings[rec.key] = rec.title
            continue
        if rec.key in selected_keys or rec.tag not in ("article", "inproceedings") or not rec.title:
            continue
        tk = title_key(rec.title)
        if tk not in by_title:
            continue
        for sel in by_title[tk]:
            shared = bool(_families(sel) & _families(rec))
            if _is_corr(rec) and shared and not _is_corr(sel):
                kind = "has_preprint"
            elif sel.tag == "inproceedings" and rec.tag == "article" and not _is_corr(rec) and shared:
                if (rec.year or 0) <= (sel.year or 0):
                    continue
                kind = "extended_version"
            elif not shared and len(tk.split()) <= 4:
                kind = "same_title"
            else:
                continue
            relations.append({"selected": sel.key, "kind": kind, "other": rec.to_json()})
    relations.sort(key=lambda d: (d["selected"], d["kind"], d["other"]["key"]))
    return {"relations": relations, "proceedings": dict(sorted(proceedings.items()))}


def record_fields(rec: DblpRecord, proceedings: dict[str, str]) -> PoolFields:
    """Gold fields from a DBLP record (used only for works without a DOI)."""
    entry_type = {
        "article": "article",
        "inproceedings": "inproceedings",
        "book": "book",
        "incollection": "incollection",
        "phdthesis": "phdthesis",
        "mastersthesis": "mastersthesis",
    }[rec.tag]
    authors = tuple(dblp_author(a) for a in rec.fields.get("author", []))
    editors = tuple(dblp_author(a) for a in rec.fields.get("editor", []))
    short = rec.first("journal") or rec.first("booktitle")
    full = None
    if rec.tag == "inproceedings":
        xref = rec.first("crossref")
        full = proceedings.get(xref) if xref else None
    container = None if rec.tag in ("book", "phdthesis", "mastersthesis") else (full or short)
    if _is_corr(rec):
        entry_type, container = "misc", None
    isbn = rec.first("isbn")
    return PoolFields(
        entry_type=entry_type,
        title=rec.title,
        authors=authors,
        editors=editors,
        year=rec.year,
        container=container,
        container_short=short if container and short != container else None,
        volume=rec.first("volume"),
        issue=rec.first("number"),
        pages=rec.first("pages"),
        publisher=rec.first("publisher"),
        school=rec.first("school"),
        series=rec.first("series"),
        isbn=isbn,
        doi=rec.doi,
        arxiv=rec.arxiv,
    )


def save(path: pathlib.Path, data: Any) -> None:
    path.write_text(json.dumps(data, sort_keys=True, ensure_ascii=False), encoding="utf-8")


def load(path: pathlib.Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def run_passes(
    dump: pathlib.Path,
    dtd: pathlib.Path,
    work_dir: pathlib.Path,
    gen: Generation = GENERATION_1,
    exclusion: Exclusion | None = None,
) -> tuple[dict[str, list[DblpRecord]], dict[str, Any]]:
    """Pass 1 and pass 2 over the dump; intermediate results are kept in ``work_dir``
    (one working folder per pool generation)."""
    work_dir.mkdir(parents=True, exist_ok=True)
    cand_path = work_dir / "dblp-pass1.json"
    if cand_path.exists():
        candidates = load(cand_path)
    else:
        candidates = pass_one(iter_records(dump, dtd), gen)
        save(cand_path, candidates)
    selected = select(candidates, gen, exclusion)
    rel_path = work_dir / "dblp-pass2.json"
    if rel_path.exists():
        extra = load(rel_path)
    else:
        extra = pass_two(iter_records(dump, dtd), selected)
        save(rel_path, extra)
    return selected, extra
