"""The built-in rule catalogue (src/citeproof/data/rules/*.yaml) against the rule models and
RULE_SPECIFICATION.md.

Every packaged rule file must load as YAML 1.2 without duplicate keys, validate against
:mod:`citeproof.model.rules`, live in the file named after its category slug, and agree
with the specification's catalogue table, named-check registry, stage-finding codes and
message-name sets. The rule loader (core.rules.loader) is not implemented yet, so the
load-time checks it will perform on check names, check scopes and message names are
verified here against the normative tables in RULE_SPECIFICATION.md.
"""

from __future__ import annotations

import re
import string
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from ruamel.yaml import YAML

from citeproof.model.enums import RuleCategory
from citeproof.model.rules import (
    CATEGORY_AREA,
    CATEGORY_SLUG,
    CORRECTION_KINDS,
    Check,
    Deprecation,
    Rule,
    RuleFileAdapter,
    iter_condition_nodes,
)

ROOT = Path(__file__).resolve().parents[1]
RULES_DIR = ROOT / "src" / "citeproof" / "data" / "rules"
SPEC = ROOT / "RULE_SPECIFICATION.md"


def _load(path: Path) -> Any:
    yaml = YAML(typ="rt")  # YAML 1.2, no Python object construction
    yaml.allow_duplicate_keys = False
    return yaml.load(path.read_text(encoding="utf-8"))


@cache
def _files() -> dict[str, tuple[Rule, ...]]:
    out: dict[str, tuple[Rule, ...]] = {}
    for path in sorted(RULES_DIR.glob("*.yaml")):
        doc = _load(path)
        assert isinstance(doc, dict) and set(doc) == {"rules"}, f"{path.name}: top level must be 'rules:'"
        out[path.stem] = tuple(RuleFileAdapter.validate_python(doc["rules"]))
    return out


def _all_rules() -> list[Rule]:
    return [r for rules in _files().values() for r in rules]


def _section(marker: str) -> list[list[str]]:
    """Table rows between <!-- marker:begin --> and <!-- marker:end --> in the spec."""
    text = SPEC.read_text(encoding="utf-8")
    m = re.search(rf"<!-- {marker}:begin -->(.*?)<!-- {marker}:end -->", text, re.S)
    assert m, f"RULE_SPECIFICATION.md lacks the '{marker}' table"
    rows = []
    for line in m.group(1).splitlines():
        line = line.strip()
        if not line.startswith("|") or set(line) <= {"|", "-", " ", ":"}:
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        rows.append(cells)
    return rows[1:]  # drop the header row


def _ticked(cell: str) -> list[str]:
    return re.findall(r"`([^`]+)`", cell)


@cache
def _check_table() -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for cells in _section("checks"):
        name = _ticked(cells[0])[0]
        assert name not in out, f"check {name} documented twice"
        out[name] = {"scope": cells[1], "message_args": set(_ticked(cells[4]))}
    return out


@cache
def _stage_codes() -> dict[str, str]:
    return {_ticked(c[0])[0]: c[2] for c in _section("stage-codes")}


@cache
def _message_names() -> dict[str, set[str]]:
    return {c[0]: set(_ticked(c[1])) for c in _section("message-names")}


def _checks(rule: Rule) -> list[Check]:
    nodes: list[Any] = []
    for root in (rule.preconditions, rule.conditions):
        if root is not None:
            nodes.extend(n for n in iter_condition_nodes(root) if isinstance(n, Check))
    return nodes


# --------------------------------------------------------------------------- loading
def test_every_category_has_exactly_one_file() -> None:
    assert set(_files()) == {CATEGORY_SLUG[c] for c in RuleCategory}


def test_rules_live_in_their_category_file_with_matching_ids() -> None:
    for stem, rules in _files().items():
        assert rules, f"{stem}.yaml is empty"
        for r in rules:
            assert CATEGORY_SLUG[r.category] == stem, f"{r.id} is in {stem}.yaml"
            assert r.id.startswith(f"CP-{CATEGORY_AREA[r.category]}-")
        ids = [r.id for r in rules]
        assert ids == sorted(ids), f"{stem}.yaml: rules must be ordered by id"


def test_ids_and_names_are_unique() -> None:
    rules = _all_rules()
    ids = [r.id for r in rules]
    names = [r.name for r in rules]
    assert len(ids) == len(set(ids))
    assert len(names) == len(set(names))


def test_rules_round_trip_through_canonical_json() -> None:
    for r in _all_rules():
        assert Rule.model_validate_json(r.canonical_json()) == r


def test_duplicate_keys_are_rejected(tmp_path: Path) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text("rules:\n  - id: CP-SYN-999\n    id: CP-SYN-998\n", encoding="utf-8")
    with pytest.raises(Exception, match="duplicate"):
        _load(bad)


# --------------------------------------------------------------------------- spec agreement
def test_catalogue_table_matches_the_rule_files() -> None:
    rows = {c[0]: c for c in _section("catalogue")}
    rules = {r.id: r for r in _all_rules()}
    assert set(rows) == set(rules), (
        f"only in spec: {sorted(set(rows) - set(rules))}; only in YAML: {sorted(set(rules) - set(rows))}"
    )
    for rid, r in rules.items():
        _id, title, cat, scope, severity, _inputs, _styles, _evidence, correction = rows[rid]
        assert _ticked(title) == [r.name], rid
        assert cat == CATEGORY_SLUG[r.category], rid
        assert scope == r.scope, rid
        assert severity == r.severity.value, rid
        assert correction == r.correction_kind, rid
        assert correction in CORRECTION_KINDS


def test_checks_are_documented_with_matching_scope() -> None:
    table = _check_table()
    used: set[str] = set()
    for r in _all_rules():
        for c in _checks(r):
            name = c.check.name
            used.add(name)
            assert name in table, f"{r.id}: check {name} is not in the registry table"
            assert table[name]["scope"] == r.scope, f"{r.id}: {name} is a {table[name]['scope']} check"
    assert used == set(table), f"documented but unused checks: {sorted(set(table) - used)}"


def test_stage_codes_are_documented() -> None:
    codes = _stage_codes()
    used = {}
    for r in _all_rules():
        for c in _checks(r):
            if c.check.name == "facts.stage_findings":
                code = c.check.params["code"]
                assert code in codes, f"{r.id}: undocumented stage code {code}"
                used[code] = r.id
    assert set(used) == set(codes)
    for code, rid in used.items():
        assert codes[code] == rid, f"stage code {code} feeds {rid}, the spec says {codes[code]}"


def test_message_names_are_known() -> None:
    fixed = _message_names()
    checks = _check_table()
    for r in _all_rules():
        allowed = set(fixed[r.scope])
        for c in _checks(r):
            allowed |= checks[c.check.name]["message_args"]
        names = {
            m.group("named") or m.group("braced")
            for m in string.Template.pattern.finditer(r.message)
            if m.group("named") or m.group("braced")
        }
        assert names <= allowed, f"{r.id}: unknown message name(s) {sorted(names - allowed)}"


# --------------------------------------------------------------------------- policy invariants
def test_status_and_integrity_rules_never_rewrite_or_remove_entries() -> None:
    for r in _all_rules():
        if r.category in (RuleCategory.STATUS, RuleCategory.COVERAGE, RuleCategory.DUPLICATES):
            assert r.correction_kind != "auto-safe", f"{r.id}: never automatic"
    fabricated = {r.id: r for r in _all_rules()}["CP-INT-001"]
    assert fabricated.correction_kind == "none"


def test_autofix_rules_are_evidence_backed() -> None:
    for r in _all_rules():
        if r.correction_kind == "auto-safe":
            pol = r.correction_policy
            assert pol.from_ref is not None and pol.from_ref.startswith("evidence.")
            assert r.required_evidence, f"{r.id}: auto-safe needs required_evidence"


def test_deprecations_point_to_existing_rules() -> None:
    ids = {r.id for r in _all_rules()}
    for r in _all_rules():
        if isinstance(r.deprecated, Deprecation):
            assert set(r.deprecated.replaced_by) <= ids


# --------------------------------------------------------------------------- contract additions
_BASE: dict[str, Any] = {
    "id": "ACME-META-001",
    "name": "x-rule",
    "description": "d",
    "category": "metadata",
    "severity": "warning",
    "message": "m",
    "applicable_formats": ["bibtex"],
    "version": "1.0.0",
}


def _rule(**kw: Any) -> Rule:
    return RuleFileAdapter.validate_python([{**_BASE, **kw}])[0]


def test_compare_operator_and_value_kinds() -> None:
    r = _rule(conditions={"compare": {"ref": "entry.year", "op": "gt", "other": "ctx.as_of_year"}})
    assert r.conditions is not None
    for bad, needle in [
        ({"compare": {"ref": "entry.year", "op": "gt"}}, "exactly one"),
        ({"compare": {"ref": "entry.year", "op": "gt", "value": True}}, "number"),
        ({"equals": {"ref": "entry.verdict"}}, "needs 'value' or 'other'"),
        ({"equals": {"ref": "entry.signals", "value": "x"}}, "value kind"),
        ({"matches": {"ref": "evidence.best", "pattern": "x"}}, "value kind"),
        ({"exists": "entry.related_keys.not_a_kind"}, "unknown ref path"),
    ]:
        with pytest.raises(Exception, match=needle):
            _rule(conditions=bad)
    # collections are fine for exists/in_list; entry.fields.<name> is a scalar shorthand
    _rule(conditions={"in_list": {"ref": "entry.signals", "values": ["doi.not_registered"]}})
    _rule(conditions={"matches": {"ref": "entry.fields.year", "pattern": "^[0-9]{4}$"}})


def test_correction_kinds_and_builtin_area() -> None:
    cond = {"exists": "entry.fields.doi"}
    assert _rule(conditions=cond).correction_kind == "none"
    assert _rule(conditions=cond, correction_policy={"mode": "suggest"}).correction_kind == "suggest"
    assert (
        _rule(conditions=cond, correction_policy={"mode": "suggest", "field": "month"}).correction_kind
        == "requires-approval"
    )
    auto = {"mode": "autofix", "field": "pages", "from_ref": "evidence.best.pages"}
    assert _rule(conditions=cond, correction_policy=auto).correction_kind == "auto-safe"
    group = _rule(
        scope="group",
        conditions={"equals": {"ref": "group.cls", "value": "confirmed"}},
        correction_policy={"mode": "suggest"},
    )
    assert group.correction_kind == "requires-approval"
    with pytest.raises(Exception, match="takes no field"):
        _rule(conditions=cond, correction_policy={"mode": "none", "field": "doi"})
    with pytest.raises(Exception, match="needs 'field'"):
        _rule(conditions=cond, correction_policy={"mode": "suggest", "from_ref": "evidence.best.doi"})
    with pytest.raises(Exception, match="must use area CP-META"):
        _rule(id="CP-SYN-900", conditions=cond)
