"""Synthetic Retraction Watch rows in the REAL column layout, and an in-memory DatasetIndex.

The real CSV is not redistributable (research note 07 section A.2), so every row here is
invented. The layout mirrors the live file: the 20 columns of ``RW_COLUMNS`` plus a trailing
comma, ``;``-separated lists with a trailing ``;``, upper-case DOIs as published
(``10.1038/S41598-...``), ``unavailable``/``Unavailable`` for missing DOIs, ``0`` for a missing
PMID and dates as ``M/D/YYYY H:MM``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime

from citeproof.adapters.storage.dataset_index import RW_COLUMNS
from citeproof.model.base import canonical_dumps, sha256_hex
from citeproof.model.snapshot import DatasetLookup, dataset_fingerprint
from citeproof.providers.base import DatasetAnswer
from tests.support.factories import T0

__all__ = [
    "DATASET_SHA",
    "DATASET_VERSION",
    "HEADER",
    "MemoryIndex",
    "csv_bytes",
    "csv_line",
    "row",
]

DATASET_VERSION = '"0123456789abcdef0123456789abcdef"'  # etag-shaped, like GitLab's
DATASET_SHA = "a" * 64

HEADER = ",".join(RW_COLUMNS) + ","


def row(**kw: str) -> dict[str, str]:
    """One synthetic row: every column present, sensible defaults, ``kw`` overrides by column."""
    values = {c: "" for c in RW_COLUMNS}
    values.update(
        {
            "Record ID": "9001",
            "Title": "Synthetic effects of an invented compound on imaginary cells",
            "Subject": "(BLS) Biology - Cellular;(BLS) Biology - Molecular;",
            "Institution": "Department of Examples, Example University, Exampletown, Nowhere;",
            "Journal": "Journal of Synthetic Results",
            "Publisher": "Example Press",
            "Country": "Nowhere",
            "Author": "Jane Q Doe;Richard Roe;Ana van der Berg",
            "URLS": "",
            "ArticleType": "Research Article;",
            "RetractionDate": "10/9/2025 0:00",
            "RetractionDOI": "10.5555/RETR.9001",
            "RetractionPubMedID": "0",
            "OriginalPaperDate": "3/14/2020 0:00",
            "OriginalPaperDOI": "10.5555/ORIG.9001",
            "OriginalPaperPubMedID": "31000001",
            "RetractionNature": "Retraction",
            "Reason": "Concerns/Issues About Data;Investigation by Journal/Publisher;",
            "Paywalled": "No",
            "Notes": "",
        }
    )
    values.update(kw)
    return values


def _quote(v: str) -> str:
    return '"' + v.replace('"', '""') + '"' if any(c in v for c in ',"\n') else v


def csv_line(values: Mapping[str, str]) -> str:
    return ",".join(_quote(values[c]) for c in RW_COLUMNS) + ","


def csv_bytes(rows: Iterable[Mapping[str, str]]) -> bytes:
    return ("\n".join([HEADER, *(csv_line(r) for r in rows)]) + "\n").encode("utf-8")


class MemoryIndex:
    """A ``DatasetIndex`` answering fixed keys from in-memory rows (unit tests only).

    ``answers`` maps a key to its rows (dicts, any column set). Unknown keys answer with no
    rows; ``installed=False`` answers ``None`` (dataset not installed). Every call is logged.
    """

    def __init__(
        self,
        answers: Mapping[str, Iterable[Mapping[str, str]]] | None = None,
        *,
        installed: bool = True,
        version: str = DATASET_VERSION,
        retrieved_at: datetime = T0,
    ) -> None:
        self.answers = {k: [dict(r) for r in v] for k, v in (answers or {}).items()}
        self.installed = installed
        self.version = version
        self.retrieved_at = retrieved_at
        self.calls: list[tuple[str, str]] = []

    def lookup(self, dataset: str, key: str) -> DatasetAnswer | None:
        self.calls.append((dataset, key))
        if not self.installed:
            return None
        return answer_for(dataset, key, self.answers.get(key, []), self.version, self.retrieved_at)


def answer_for(
    dataset: str,
    key: str,
    rows: Iterable[Mapping[str, str]],
    version: str = DATASET_VERSION,
    retrieved_at: datetime = T0,
) -> DatasetAnswer:
    """The ``DatasetAnswer`` ``SqliteDatasetIndex`` would build for these rows."""
    pairs = sorted(tuple(sorted(r.items())) for r in rows)
    blob = canonical_dumps([[list(p) for p in r] for r in pairs])
    lookup = DatasetLookup.build(
        fingerprint=dataset_fingerprint(dataset, version, key),
        dataset=dataset,
        dataset_version=version,
        dataset_sha256=DATASET_SHA,
        key=key,
        row_count=len(pairs),
        rows_sha256=sha256_hex(blob),
        retrieved_at=retrieved_at,
    )
    return DatasetAnswer(lookup=lookup, rows=tuple(pairs))
