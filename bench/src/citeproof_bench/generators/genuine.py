"""Suite ``G``: genuine references (EVALUATION.md section 2.4).

Every pool work becomes one item. Gold fields are the registry record's fields. When the pool
keeps how a citing open-licensed article wrote the reference, the entry uses the citing form
for every field whose difference the protocol's predicate can decide; the organic differences
are labelled ``REAL`` (correctable or identity-relevant), so real-world sloppiness is measured
next to the synthetic corruptions. Undecidable differences (see
:mod:`citeproof_bench.generators.compare`) keep the registry value. A work without any registry
record and without an identifier is ``genuine_unindexed``.
"""

from __future__ import annotations

from typing import Final

from citeproof_bench.generators.common import entry_from_fields, gold_fields, gold_work
from citeproof_bench.generators.compare import classify_real
from citeproof_bench.generators.items import Item, double_check, rules_for
from citeproof_bench.gold import ADJUDICATION_PENDING, ExpectedDiff
from citeproof_bench.pools import PoolFields, PoolWork

__all__ = ["GENERATOR", "VERSION", "genuine_item", "input_fields"]

GENERATOR: Final = "genuine"
VERSION: Final = "1.0"

_CONTAINER_FIELD: Final = {"article": "journal", "inproceedings": "booktitle", "incollection": "booktitle"}


def input_fields(work: PoolWork) -> tuple[PoolFields, list[ExpectedDiff], bool, tuple[str, ...]]:
    """The fields written into the entry, the REAL diffs, identity relevance and undecided fields."""
    record = work.fields
    if work.citing is None or work.registry is None:
        return record, [], False, ()
    citing = work.citing.fields
    cls = classify_real(citing, record)
    updates: dict[str, object] = {}
    for d in cls.diffs:
        if d.field == "title":
            updates["title"] = citing.title
        elif d.field == "author":
            updates["authors"] = citing.authors
            updates["authors_truncated"] = citing.authors_truncated
        elif d.field == "year":
            updates["year"] = citing.year
        elif d.field == "container":
            updates["container"] = None
        elif d.field in ("volume", "issue", "pages"):
            updates[d.field] = getattr(citing, d.field)
        elif d.field == "doi":
            updates["doi"] = None
    if not any(d.field == "author" for d in cls.diffs) and citing.authors_truncated:
        # an "et al." list whose prefix matches is not a difference: keep the citing form
        updates["authors"] = citing.authors
        updates["authors_truncated"] = True
    diffs = [
        ExpectedDiff(field=d.field, gold_value=d.gold_value, expected=d.expected, corruption="REAL")
        for d in cls.diffs
    ]
    return record.model_copy(update=updates), diffs, cls.identity_relevant, cls.undecided


def genuine_item(work: PoolWork, seed: int) -> Item:
    fields, diffs, identity, undecided = input_fields(work)
    gw = gold_work(work)
    if diffs:
        gold_class = "genuine_identity_error" if identity else "genuine_correctable"
    elif gw is None:
        gold_class = "genuine_unindexed"
    else:
        gold_class = "genuine_clean"
    container_field = _CONTAINER_FIELD.get(work.fields.entry_type)
    hard = set(work.hard_cases)
    if undecided:
        hard.add("real_difference_not_decidable")
    return Item(
        suite="G",
        generator=f"{GENERATOR}@{VERSION}",
        seed=seed,
        anchor=work.work_id,
        domain=work.domain,
        work_kind=work.work_kind,
        entry=entry_from_fields(fields),
        gold_class=gold_class,
        gold_work=gw,
        gold_fields=gold_fields(work.fields),
        source=work.source_id,
        licence=work.licence,
        registry=work.registry,
        source_record=work.source_record,
        verifying_url=work.verifying_url,
        adjudication=ADJUDICATION_PENDING,
        corruptions=("REAL",) if diffs else (),
        expected_diffs=tuple(diffs),
        expected_rule_ids=rules_for([d.field for d in diffs], container_field, identity) if diffs else (),
        hard_cases=tuple(sorted(hard)),
        double_check=double_check(work.work_id),
        related_works=tuple(sorted(r.work_id for r in work.relations)),
    )
