"""The generated item: one future ``.bib`` entry with everything its gold record needs.

Generators return :class:`Item` objects; the build packs them into cases, assigns citation
keys and splits, and turns them into :class:`~citeproof_bench.gold.GoldReference` rows.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Final

from citeproof_bench.generators.common import Entry
from citeproof_bench.gold import ExpectedDiff, GoldFields, GoldWork
from citeproof_bench.seeds import digest

__all__ = ["RULES_FOR_FIELD", "Item", "double_check", "rules_for"]

#: Expected rule ids for a differing field (EVALUATION.md section 2.6).
RULES_FOR_FIELD: Final[dict[str, tuple[str, ...]]] = {
    "title": ("CP-META-002",),
    "author": ("CP-META-003",),
    "year": ("CP-META-004",),
    "journal": ("CP-META-010",),
    "booktitle": ("CP-META-011",),
    "volume": ("CP-META-006",),
    "issue": ("CP-META-012",),
    "pages": ("CP-META-013",),
    "doi": ("CP-META-007",),
    "entry_type": ("CP-META-008",),
}

#: Fraction of genuine items in the maintainers' double-check sheet (EVALUATION.md section 2.4).
DOUBLE_CHECK_FRACTION: Final = 0.2


def rules_for(fields: list[str], container_field: str | None, identity: bool) -> tuple[str, ...]:
    out: set[str] = set()
    for f in fields:
        key = (container_field or "journal") if f == "container" else f
        out.update(RULES_FOR_FIELD.get(key, ()))
    if identity:
        out.add("CP-META-001")
    return tuple(sorted(out))


def double_check(anchor: str) -> bool:
    """Whether a genuine work is in the 20% double-check sample (SHA-256 rank, fixed)."""
    return (
        int.from_bytes(digest("citeproof-bench", "double-check", anchor)[:8], "big") / 2**64
        < DOUBLE_CHECK_FRACTION
    )


@dataclass(frozen=True)
class Item:
    suite: str
    generator: str
    seed: int
    anchor: str
    domain: str
    work_kind: str
    entry: Entry
    gold_class: str
    gold_work: GoldWork | None
    gold_fields: GoldFields
    source: str
    licence: str
    registry: str | None = None
    source_record: str | None = None
    verifying_url: str | None = None
    adjudication: str = "by construction"
    related_works: tuple[str, ...] = ()
    corruptions: tuple[str, ...] = ()
    expected_diffs: tuple[ExpectedDiff, ...] = ()
    expected_rule_ids: tuple[str, ...] = ()
    detectable_by_design: bool | None = None
    describes_real_work: bool = True
    hard_cases: tuple[str, ...] = ()
    generator_type: str | None = None
    pdfbreak: bool = False
    double_check: bool = False
    extra: dict[str, str] = field(default_factory=dict)

    @property
    def works(self) -> frozenset[str]:
        """Every gold work this item is derived from (no two items of one case may share one)."""
        return frozenset({self.anchor, *self.related_works})
