"""The packaged ``metadata-accuracy.yaml`` and ``publication-status.yaml`` load cleanly."""

from __future__ import annotations

import pytest

from citeproof.core.rules.checks import builtin_registry
from citeproof.core.rules.loader import RuleSource, load_rules
from citeproof.model.enums import RuleCategory
from tests.unit.rulepack_metadata_status.helpers import PACKS, RULES_DIR, rule_set


@pytest.mark.parametrize(
    ("pack", "prefix", "count", "category"),
    [
        ("metadata-accuracy.yaml", "CP-META", 15, RuleCategory.METADATA),
        ("publication-status.yaml", "CP-STAT", 8, RuleCategory.STATUS),
    ],
)
def test_pack_loads_on_its_own(pack: str, prefix: str, count: int, category: RuleCategory) -> None:
    text = (RULES_DIR / pack).read_text(encoding="utf-8")
    rules = load_rules([RuleSource(name=pack, text=text, builtin=True)], builtin_registry()).rules
    assert [r.id for r in rules] == [f"{prefix}-{n:03d}" for n in range(1, count + 1)]
    assert {r.category for r in rules} == {category}
    assert all(r.scope == "entry" for r in rules)


def test_loading_is_deterministic() -> None:
    assert rule_set().rules_hash == rule_set().rules_hash
    assert len(rule_set().rules) == 23
    assert PACKS == ("metadata-accuracy.yaml", "publication-status.yaml")
