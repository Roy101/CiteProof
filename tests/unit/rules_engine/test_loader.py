"""Rule loader: exact file:line:col messages per error class, built-in packs, rules hash."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from pydantic import ConfigDict

from citeproof.core.rules.checks import FACT_CHECKS, builtin_registry
from citeproof.core.rules.loader import (
    MESSAGE_NAMES,
    RuleSource,
    load_rule_text,
    load_rules,
    message_names,
    rules_hash,
    validate_rule_set,
)
from citeproof.core.rules.registry import CheckRegistry, CheckSpec
from citeproof.errors import RuleLoadError
from citeproof.model.base import CPModel
from citeproof.model.rules_context import CheckOutcome
from tests.unit.rules_engine.helpers import FIXTURES, RULES_DIR, make_registry, rule

LOADER = FIXTURES / "loader"
CASES = sorted(p.stem for p in LOADER.glob("*.yaml"))
SPEC = Path(__file__).resolve().parents[3] / "RULE_SPECIFICATION.md"


def test_every_loader_error_class_has_a_fixture() -> None:
    assert set(CASES) == {
        "check_params",
        "check_scope",
        "correction_policy",
        "duplicate_id",
        "duplicate_key",
        "duplicate_name",
        "explicit_tag",
        "illegal_ref",
        "message_name",
        "re2_invalid",
        "replaced_by_unknown",
        "required_evidence",
        "reserved_prefix",
        "schema_field",
        "top_level",
        "unknown_check",
        "unknown_operator",
        "value_kind",
        "yaml_syntax",
    }


@pytest.mark.parametrize("case", CASES)
def test_loader_error_messages_are_exact(case: str) -> None:
    path = LOADER / f"{case}.yaml"
    expected = (LOADER / f"{case}.expected").read_text(encoding="utf-8").rstrip("\n")
    with pytest.raises(RuleLoadError) as exc:
        load_rule_text(path.read_text(encoding="utf-8"), path.name, make_registry())
    assert str(exc.value) == expected
    assert exc.value.exit_code == 2 and exc.value.code == "rules.load"
    for line in str(exc.value).splitlines():
        assert re.match(rf"^{re.escape(path.name)}:\d+:\d+: ", line), line


def test_loader_points_at_the_offending_line() -> None:
    text = (LOADER / "unknown_operator.yaml").read_text(encoding="utf-8")
    line_no = next(i for i, ln in enumerate(text.splitlines(), 1) if "eval:" in ln)
    with pytest.raises(RuleLoadError, match=rf"unknown_operator.yaml:{line_no}:"):
        load_rule_text(text, "unknown_operator.yaml", make_registry())


def test_yaml_is_1_2_and_builds_no_objects() -> None:
    # 'no' stays a string under YAML 1.2 and is not a valid Rule field value -> rejected by schema
    text = (
        (LOADER / "explicit_tag.yaml")
        .read_text(encoding="utf-8")
        .replace("!!python/object:os.system ", "!foo ")
    )
    with pytest.raises(RuleLoadError, match="explicit tag !foo is not allowed"):
        load_rule_text(text, "x.yaml", make_registry())


def test_rule_level_errors_are_all_reported_sorted() -> None:
    text = (LOADER / "schema_field.yaml").read_text(encoding="utf-8")
    with pytest.raises(RuleLoadError) as exc:
        load_rule_text(text, "s.yaml", make_registry())
    lines = str(exc.value).splitlines()
    positions = [tuple(int(x) for x in ln.split(":")[1:3]) for ln in lines]
    assert positions == sorted(positions) and len(lines) == 3


def test_cp_ids_are_allowed_in_builtin_packs() -> None:
    text = (LOADER / "reserved_prefix.yaml").read_text(encoding="utf-8")
    rules = load_rule_text(text, "builtin.yaml", make_registry(), builtin=True)
    assert [r.id for r in rules] == ["CP-META-901"]


def test_duplicate_ids_across_packs_are_rejected() -> None:
    one = (LOADER / "reserved_prefix.yaml").read_text(encoding="utf-8")
    two = one.replace("name: acme-rule", "name: acme-two")
    with pytest.raises(
        RuleLoadError, match=r"b.yaml:2:5: CP-META-901: duplicate rule id \(also at a.yaml:2:5\)"
    ):
        load_rules(
            [RuleSource("a.yaml", one, builtin=True), RuleSource("b.yaml", two, builtin=True)],
            make_registry(),
        )


def test_message_names_helper() -> None:
    assert message_names("a ${key} $type $$ ${expected}") == ("key", "type", "expected")


def test_message_name_table_matches_the_specification() -> None:
    text = SPEC.read_text(encoding="utf-8")
    table = re.search(r"<!-- message-names:begin -->(.*?)<!-- message-names:end -->", text, re.S)
    assert table
    rows = [ln for ln in table.group(1).splitlines() if ln.startswith("| ") and "Scope" not in ln]
    spec = {r.split("|")[1].strip(): tuple(re.findall(r"`([^`]+)`", r.split("|")[2])) for r in rows}
    assert spec == MESSAGE_NAMES


def test_check_message_args_widen_the_allowed_names() -> None:
    text = (LOADER / "message_name.yaml").read_text(encoding="utf-8").replace("${nonsense}", "${token}")
    text = text.replace("conditions: {exists: entry.fields.doi}", "conditions: {check: {name: test.tokens}}")
    assert load_rule_text(text, "m.yaml", make_registry())[0].message.endswith("${token}.")


# --------------------------------------------------------------------------- built-in packs
def test_packs_with_available_checks_load_with_the_builtin_registry() -> None:
    reg = builtin_registry()
    for stem in ("engine-diagnostics", "duplicates", "extraction-uncertainty", "manuscript-coverage"):
        path = RULES_DIR / f"{stem}.yaml"
        rules = load_rule_text(path.read_text(encoding="utf-8"), path.name, reg, builtin=True)
        assert rules and all(r.id.startswith("CP-") for r in rules)


def test_engine_diagnostics_pack_is_complete() -> None:
    path = RULES_DIR / "engine-diagnostics.yaml"
    rules = load_rule_text(path.read_text(encoding="utf-8"), path.name, builtin_registry(), builtin=True)
    assert [r.id for r in rules] == [f"CP-ENG-00{i}" for i in range(1, 8)]
    for r in rules:
        assert r.scope == "document" and r.category.value == "engine" and r.correction_kind == "none"


class _Loose(CPModel):
    model_config = ConfigDict(extra="allow", frozen=True)


def _documented_checks() -> list[CheckSpec]:
    """Stand-ins for the documented checks of other modules (scope and message args)."""
    text = SPEC.read_text(encoding="utf-8")
    table = re.search(r"<!-- checks:begin -->(.*?)<!-- checks:end -->", text, re.S)
    assert table
    present = {s.name for s in FACT_CHECKS}
    out = []
    for ln in table.group(1).splitlines():
        if not ln.startswith("| `"):
            continue
        cells = [c.strip() for c in ln.strip("|").split("|")]
        name = re.findall(r"`([^`]+)`", cells[0])[0]
        if name in present:
            continue
        args = tuple(re.findall(r"`([^`]+)`", cells[4]))

        def fn(subject: object, params: object) -> CheckOutcome:
            return CheckOutcome(value=None)

        out.append(CheckSpec(name, "0.0.0", cells[1], _Loose, fn, message_args=args))  # type: ignore[arg-type]
    return out


def test_the_whole_builtin_catalogue_loads_against_the_documented_check_table() -> None:
    reg = CheckRegistry([*FACT_CHECKS, *_documented_checks()])
    sources = [
        RuleSource(p.name, p.read_text(encoding="utf-8"), builtin=True)
        for p in sorted(RULES_DIR.glob("*.yaml"))
    ]
    rs = load_rules(sources, reg)
    assert len(rs.rules) == sum(src.text.count("\n  - id: ") for src in sources)
    assert [r.id for r in rs.rules] == sorted(r.id for r in rs.rules)
    assert rs.rules_hash == rules_hash(reversed(rs.rules))
    assert re.fullmatch(r"[0-9a-f]{64}", rs.rules_hash)


def test_rules_hash_changes_with_any_rule_content() -> None:
    a = rule()
    b = rule(severity="error")
    assert rules_hash([a]) != rules_hash([b])
    assert rules_hash([a, rule(id="TEST-META-002", name="x")]) == rules_hash(
        [rule(id="TEST-META-002", name="x"), a]
    )


# --------------------------------------------------------------------------- code-built rules
def test_validate_rule_set_rejects_what_the_loader_rejects() -> None:
    reg = make_registry()
    validate_rule_set([rule()], reg)
    with pytest.raises(RuleLoadError, match=r"unknown check 'acme\.nope'"):
        validate_rule_set([rule(conditions={"check": {"name": "acme.nope"}})], reg)
    with pytest.raises(RuleLoadError, match="has scope 'document'"):
        validate_rule_set(
            [
                rule(
                    conditions={"check": {"name": "facts.stage_findings", "params": {"code": "render.error"}}}
                )
            ],
            reg,
        )
    with pytest.raises(RuleLoadError, match="invalid params"):
        validate_rule_set(
            [rule(conditions={"check": {"name": "extraction.low_confidence", "params": {"below": "x"}}})], reg
        )
    with pytest.raises(RuleLoadError, match="unknown message name"):
        validate_rule_set([rule(message="${bogus}")], reg)
    with pytest.raises(RuleLoadError, match="duplicate rule id"):
        validate_rule_set([rule(), rule(name="other")], reg)
