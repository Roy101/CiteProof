"""Suite ``H``: hybrid references (EVALUATION.md section 2.8).

X and Y come from the same domain and the same split, with publication years within 3; the
hybrid takes the split of its title source X.

| Code | From X | From Y |
|---|---|---|
| ``H-T/AV`` | title | authors, container, year, pages |
| ``H-TV/A`` | title, container, year, pages | authors |
| ``H-TA/VI`` | title, authors | container, year, pages, DOI |
| ``H-COAUTH`` | as ``H-T/AV``, X and Y share the first author | |
"""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import replace
from typing import Final

from citeproof_bench.generators.common import entry_from_fields, gold_fields, gold_work
from citeproof_bench.generators.compare import family_keys
from citeproof_bench.generators.items import Item
from citeproof_bench.pools import PoolWork
from citeproof_bench.seeds import pick
from citeproof_bench.splits import split_for

__all__ = ["CODES", "GENERATOR", "VERSION", "code_for_index", "eligible", "hybrid_item"]

GENERATOR: Final = "hybrid"
VERSION: Final = "1.0"
CODES: Final[tuple[tuple[str, int], ...]] = (
    ("H-T/AV", 35),
    ("H-TV/A", 25),
    ("H-TA/VI", 25),
    ("H-COAUTH", 15),
)
_V_FIELDS: Final = ("journal", "booktitle", "year", "volume", "number", "pages")


def code_for_index(index: int, total: int) -> str:
    pos = (index * 100) // max(total, 1)
    acc = 0
    for code, share in CODES:
        acc += share
        if pos < acc:
            return code
    return CODES[-1][0]


def eligible(w: PoolWork) -> bool:
    f = w.fields
    return (
        w.registry is not None
        and f.entry_type in ("article", "inproceedings")
        and bool(f.title)
        and bool(f.authors)
        and not any(a.literal for a in f.authors)
        and f.year is not None
        and bool(f.container)
        and len(f.authors) <= 15
    )


def _first_key(w: PoolWork) -> set[str]:
    return family_keys(w.fields.authors[0].family)


def _disjoint_authors(x: PoolWork, y: PoolWork) -> bool:
    kx = set().union(*(family_keys(a.family) for a in x.fields.authors))
    ky = set().union(*(family_keys(a.family) for a in y.fields.authors))
    return not (kx & ky)


def hybrid_item(
    code: str,
    x: PoolWork,
    pool: list[PoolWork],
    rng: random.Random,
    seed: int,
    split_of: Callable[[str], str] = split_for,
) -> Item | None:
    """A hybrid with title source ``x`` and a partner drawn from ``pool``; None if no partner fits.

    ``split_of`` is the benchmark's split function (split v1 by default)."""
    assert x.fields.year is not None
    split = split_of(x.work_id)
    related_x = {r.work_id for r in x.relations}
    partners = [
        y
        for y in pool
        if y.work_id != x.work_id
        and y.work_id not in related_x
        and y.domain == x.domain
        and y.fields.entry_type == x.fields.entry_type
        and y.fields.year is not None
        and abs(y.fields.year - x.fields.year) <= 3
        and split_of(y.work_id) == split
    ]
    if code == "H-COAUTH":
        partners = [y for y in partners if _first_key(y) & _first_key(x) and len(x.fields.authors) > 1]
    else:
        partners = [y for y in partners if _disjoint_authors(x, y)]
    if code == "H-TA/VI":
        partners = [y for y in partners if y.fields.doi]
    if not partners:
        return None
    y = pick(rng, partners)
    ex, ey = entry_from_fields(x.fields), entry_from_fields(y.fields)
    values = {k: v for k, v in ex.values.items() if k not in ("doi",)}
    authors, truncated = ex.authors, ex.authors_truncated
    if code in ("H-T/AV", "H-COAUTH"):
        for k in _V_FIELDS:
            values.pop(k, None)
            if k in ey.values:
                values[k] = ey.values[k]
        authors, truncated = ey.authors, ey.authors_truncated
    elif code == "H-TV/A":
        authors, truncated = ey.authors, ey.authors_truncated
    elif code == "H-TA/VI":
        for k in _V_FIELDS:
            values.pop(k, None)
            if k in ey.values:
                values[k] = ey.values[k]
        values["doi"] = ey.values["doi"]
    entry = replace(ex, values=values, authors=authors, authors_truncated=truncated)
    return Item(
        suite="H",
        generator=f"{GENERATOR}@{VERSION}",
        seed=seed,
        anchor=x.work_id,
        domain=x.domain,
        work_kind=x.work_kind,
        entry=entry,
        gold_class="hybrid",
        gold_work=gold_work(x),
        gold_fields=gold_fields(x.fields),
        source="generator",
        licence="CC0-1.0",
        registry=x.registry,
        source_record=f"{x.work_id} + {y.work_id}",
        related_works=tuple(sorted({y.work_id, *related_x, *(r.work_id for r in y.relations)})),
        corruptions=(code,),
        expected_rule_ids=("CP-INT-004",),
        describes_real_work=False,
        hard_cases=("shared_first_author",) if code == "H-COAUTH" else (),
        generator_type=code,
        extra={"title_source": x.work_id, "other_source": y.work_id},
    )
