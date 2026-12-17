"""Frozen, sorted pools that every generator draws from (EVALUATION.md section 3).

Pools are JSON Lines files under ``bench/data/pools/``, one canonical JSON object per line,
sorted by their id. The pool-set hash (SHA-256 over the sorted ``(path, sha256)`` pairs) enters
the corpus manifest. Pools are written only by the sourcing commands; ``build`` reads them.

* ``genuine/*.jsonl``: :class:`PoolWork`, real works with their registry fields, the citing
  source's fields when there is one (organic ``REAL`` differences), identifiers, relations
  and hard-case tags.
* ``names/surnames.jsonl``: public-domain census surnames for synthetic person names.
* ``vocab/*.json``: title templates and word lists written by the maintainers (CC0).
"""

from __future__ import annotations

import hashlib
import json
import pathlib
from collections.abc import Iterable, Sequence
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

__all__ = [
    "DOMAINS",
    "CitingRecord",
    "Domain",
    "PoolAuthor",
    "PoolFields",
    "PoolRelation",
    "PoolWork",
    "Surname",
    "canonical_line",
    "initials_of",
    "load_jsonl",
    "load_surnames",
    "load_works",
    "pool_set_hash",
    "write_jsonl",
]

Domain = Literal["cs", "biomed", "physics", "humanities"]
DOMAINS: Final[tuple[Domain, ...]] = ("cs", "biomed", "physics", "humanities")

WORK_KINDS: Final = frozenset(
    {
        "journal_article",
        "proceedings_article",
        "preprint",
        "book",
        "book_chapter",
        "edited_book",
        "thesis",
        "report",
        "dataset",
        "software",
        "standard",
        "webpage",
        "notice",
        "other",
    }
)
RELATION_KINDS: Final = frozenset(
    {"preprint_of", "has_preprint", "extended_version", "erratum_of", "same_title"}
)


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class PoolAuthor(_Frozen):
    """One person (or a corporate ``literal``) in registry order."""

    family: str = Field(min_length=1)
    given: str = ""
    suffix: str = ""
    literal: bool = False

    @property
    def initials(self) -> str:
        """Initials of the given names (``"J. R."``), hyphenated names kept (``"J.-P."``)."""
        return initials_of(self.given)


class PoolFields(_Frozen):
    """Bibliographic fields of one record (registry or citing source)."""

    entry_type: str = Field(min_length=1)
    title: str | None = None
    authors: tuple[PoolAuthor, ...] = ()
    authors_truncated: bool = False
    editors: tuple[PoolAuthor, ...] = ()
    year: int | None = None
    years: tuple[int, ...] = Field(default=(), description="every year the registry reports (year set)")
    container: str | None = None
    container_short: str | None = None
    volume: str | None = None
    issue: str | None = None
    pages: str | None = None
    publisher: str | None = None
    address: str | None = None
    school: str | None = None
    institution: str | None = None
    number: str | None = None
    series: str | None = None
    edition: str | None = None
    howpublished: str | None = None
    version: str | None = None
    isbn: str | None = None
    issn: str | None = None
    doi: str | None = None
    arxiv: str | None = None
    pmid: str | None = None
    url: str | None = None
    language: str | None = None

    @field_validator("doi")
    @classmethod
    def _doi_lower(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        if not v.startswith("10."):
            raise ValueError(f"not a bare DOI: {v!r}")
        return v.lower()


class CitingRecord(_Frozen):
    """How a citing open-licensed article wrote the reference (organic sloppiness source)."""

    source_id: str = Field(min_length=1)
    citing_work: str = Field(min_length=1)
    ref_id: str = Field(min_length=1)
    licence: str = Field(min_length=1)
    fields: PoolFields


class PoolRelation(_Frozen):
    kind: str
    work_id: str

    @field_validator("kind")
    @classmethod
    def _kind(cls, v: str) -> str:
        if v not in RELATION_KINDS:
            raise ValueError(f"unknown relation kind {v!r}")
        return v


class PoolWork(_Frozen):
    """One real work of the genuine pool."""

    work_id: str = Field(pattern=r"^(doi|dblp|pmid|isbn|arxiv|rfc|ref):\S+$")
    domain: Domain
    work_kind: str
    identifiers: dict[str, str] = Field(default_factory=dict)
    registry: str | None = Field(
        description="registry whose record supplies the gold fields (crossref, datacite, dblp, ...), "
        "or None when no registry record exists (fields from the citing source)"
    )
    fields: PoolFields
    citing: CitingRecord | None = None
    source_id: str = Field(min_length=1)
    source_record: str = Field(min_length=1)
    licence: str = Field(min_length=1)
    verifying_url: str = Field(min_length=1)
    hard_cases: tuple[str, ...] = ()
    relations: tuple[PoolRelation, ...] = ()
    issue_group: str | None = None

    @field_validator("work_kind")
    @classmethod
    def _work_kind(cls, v: str) -> str:
        if v not in WORK_KINDS:
            raise ValueError(f"unknown work kind {v!r}")
        return v

    @field_validator("identifiers")
    @classmethod
    def _ids(cls, v: dict[str, str]) -> dict[str, str]:
        allowed = {"doi", "arxiv", "pmid", "pmcid", "dblp", "isbn", "openalex", "rfc"}
        bad = set(v) - allowed
        if bad:
            raise ValueError(f"unknown identifier types {sorted(bad)}")
        return dict(sorted(v.items()))

    @field_validator("hard_cases")
    @classmethod
    def _sorted_tags(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(sorted(set(v)))

    @model_validator(mode="after")
    def _consistent(self) -> PoolWork:
        doi = self.identifiers.get("doi")
        if doi is not None and doi != doi.lower():
            raise ValueError("identifier DOIs are lower case")
        if self.registry is None and doi is not None:
            raise ValueError("a work with a DOI has a registry record")
        if self.fields.doi is not None and doi is not None and self.fields.doi != doi:
            raise ValueError("fields.doi and identifiers.doi disagree")
        return self


class Surname(_Frozen):
    """One census surname with its rank (public-domain source)."""

    name: str = Field(min_length=2)
    rank: int = Field(ge=1)


def initials_of(given: str) -> str:
    """Initials of given names (``"John Ronald"`` -> ``"J. R."``, ``"Jean-Paul"`` -> ``"J.-P."``)."""
    parts: list[str] = []
    for word in given.replace(".", " ").split():
        pieces = [p for p in word.split("-") if p]
        parts.append("-".join(f"{p[0]}." for p in pieces))
    return " ".join(parts)


def canonical_line(obj: BaseModel | dict[str, object]) -> str:
    """One canonical JSON line (sorted keys, compact, UTF-8, no trailing newline)."""
    data = obj.model_dump(mode="json") if isinstance(obj, BaseModel) else obj
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def write_jsonl(path: pathlib.Path, rows: Sequence[BaseModel | dict[str, object]]) -> bytes:
    """Write canonical JSON lines (the caller sorts); returns the bytes written."""
    data = "".join(canonical_line(r) + "\n" for r in rows).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return data


def load_jsonl(path: pathlib.Path) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        row = json.loads(line)
        if not isinstance(row, dict):
            raise ValueError(f"{path}:{n}: not a JSON object")
        out.append(row)
    return out


def load_works(paths: Iterable[pathlib.Path]) -> list[PoolWork]:
    """All pool works of the files, validated, sorted by ``work_id``; duplicates are an error."""
    works: dict[str, PoolWork] = {}
    for path in sorted(paths):
        for row in load_jsonl(path):
            work = PoolWork.model_validate(row)
            if work.work_id in works:
                raise ValueError(f"duplicate pool work {work.work_id} in {path}")
            works[work.work_id] = work
    return [works[k] for k in sorted(works)]


def load_surnames(path: pathlib.Path) -> list[Surname]:
    rows = [Surname.model_validate(r) for r in load_jsonl(path)]
    return sorted(rows, key=lambda s: (s.rank, s.name))


def pool_set_hash(files: Iterable[tuple[str, bytes]]) -> str:
    """SHA-256 over the sorted ``(relative path, sha256)`` pairs of the pool files."""
    pairs = sorted((name, hashlib.sha256(data).hexdigest()) for name, data in files)
    text = "".join(f"{name}\x1f{sha}\n" for name, sha in pairs)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
