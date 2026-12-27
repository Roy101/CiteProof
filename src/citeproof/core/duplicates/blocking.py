"""Deterministic blocking keys and candidate pairs (docs/research/11 section 2.3).

Two records become a candidate pair when they share any blocking key:

* ``doi:<doi>`` for every DOI reading and ``arxiv:<base id>`` (version stripped; arXiv
  DataCite DOIs count as arXiv ids);
* ``t3:<tokens>``: the three alphabetically first tokens longer than three characters of the
  title key (robust to word order and stopwords);
* ``tp:<prefix>``: the first 12 characters of the title key;
* ``a1y:<family>:<year>``: the first author's primary family key with the record's year and
  the year after it, so records one year apart (preprint and published) share a key;
* ``key:<casefold key>``: the citation key, so identical keys are always compared.

For titles with a notice or extended-version marker (``Erratum: X``, ``X (extended
version)``) the ``t3`` and ``tp`` keys of the unmarked rest are added too, so a notice meets the
article it concerns. On top of the keys, a Hernandez-Stolfo sorted-neighbourhood pass over the
records sorted by ``(title key, record id)`` pairs each record with the next ``window - 1``
records.

Blocking only limits which pairs are *classified*; the cannot-link constraints of clustering
are evaluated for every member pair whatever their blocks.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from citeproof.core.duplicates.linkage import DupRecord, marker_of
from citeproof.core.normalize.names import name_keys

__all__ = ["DEFAULT_WINDOW", "blocking_keys", "candidate_pairs"]

#: Sorted-neighbourhood window (docs/research/11 section 2.3).
DEFAULT_WINDOW: Final = 3
_PREFIX_LEN: Final = 12


def _title_keys(title: str) -> list[str]:
    if not title:
        return []
    keys: list[str] = []
    tokens = sorted({t for t in title.split() if len(t) > 3})
    if tokens:
        keys.append("t3:" + " ".join(tokens[:3]))
    keys.append("tp:" + title[:_PREFIX_LEN])
    return keys


def blocking_keys(record: DupRecord) -> tuple[str, ...]:
    """The blocking keys of one record, sorted and unique."""
    keys: set[str] = {f"doi:{d}" for d in record.dois}
    if record.arxiv:
        keys.add(f"arxiv:{record.arxiv}")
    keys.update(_title_keys(record.title))
    marker = marker_of(record.title)
    if marker is not None:
        keys.update(_title_keys(marker.rest))
    first = _first_author_key(record)
    if first is not None and record.view.years:
        for year in record.view.years:
            keys.add(f"a1y:{first}:{year}")
            keys.add(f"a1y:{first}:{year + 1}")
    if record.key:
        keys.add(f"key:{record.key.casefold()}")
    return tuple(sorted(keys))


def _first_author_key(record: DupRecord) -> str | None:
    """The first author's blocking key: the alphabetically first of its name keys (section 8.2),
    the swapped-order key included, so that ``Zhang Wei`` and ``Wei Zhang`` block together.
    Blocking only proposes pairs; whether two names agree is decided by the linkage rules."""
    if not record.view.authors:
        return None
    keys = [k.family for k in name_keys(record.view.authors[0]).all if k.family]
    return min(keys) if keys else None


def candidate_pairs(
    records: Sequence[DupRecord], window: int = DEFAULT_WINDOW
) -> tuple[tuple[int, int], ...]:
    """Candidate pairs as index pairs ``(i, j)`` with ``i < j`` into ``records``, sorted.

    The result depends only on the records, not on dictionary or set iteration order.
    """
    index: dict[str, list[int]] = {}
    for i, r in enumerate(records):
        for k in blocking_keys(r):
            index.setdefault(k, []).append(i)
    pairs: set[tuple[int, int]] = set()
    for k in sorted(index):
        ids = index[k]
        for x in range(len(ids)):
            for y in range(x + 1, len(ids)):
                i, j = ids[x], ids[y]
                pairs.add((i, j) if i < j else (j, i))
    order = sorted(range(len(records)), key=lambda i: (records[i].title, records[i].record_id))
    for p in range(len(order)):
        for q in range(p + 1, min(p + window, len(order))):
            i, j = order[p], order[q]
            pairs.add((i, j) if i < j else (j, i))
    return tuple(sorted(pairs))
