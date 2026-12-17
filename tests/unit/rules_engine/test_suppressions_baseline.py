"""Suppressions (inline, external, expiry), baselines (four states, deprecation) and the CI gate."""

from __future__ import annotations

from typing import Any

import pytest

from citeproof.core.rules.baseline import (
    ABSENT_MESSAGE,
    apply_baseline,
    baseline_entries,
    dump_baseline,
    parse_baseline,
)
from citeproof.core.rules.checks import builtin_registry
from citeproof.core.rules.engine import CitationSubject, EngineResult, run_rules
from citeproof.core.rules.fingerprints import identity_fingerprint
from citeproof.core.rules.gating import enforce_gate, evaluate_gate, is_suppressed
from citeproof.core.rules.loader import load_rule_text
from citeproof.core.rules.suppressions import (
    dump_suppression_records,
    parse_suppression_records,
)
from citeproof.errors import ConfigError, GateFailed
from citeproof.model.bibfile import SuppressionDirective
from citeproof.model.enums import (
    BaselineState,
    CitationVia,
    Severity,
    SuppressionKind,
    SuppressionStatus,
)
from citeproof.model.issue import BaselineEntry, Fingerprints, Issue, SuppressionRecord
from citeproof.model.location import SourceLocation
from citeproof.model.rules import Rule
from citeproof.model.rules_context import CitationFacts
from tests.unit.rules_engine.helpers import (
    AS_OF,
    RULES_DIR,
    engine_input,
    entry,
    fields,
    full_registry,
    rule,
)

TITLE_RULE = rule(field="title", message="${key}: ${original}")
DEP_RULE = rule(
    id="TEST-META-002",
    name="old",
    deprecated={"message": "x", "deprecated_since": "1.0.0", "replaced_by": ["TEST-META-001"]},
)


def engine_rules() -> list[Rule]:
    path = RULES_DIR / "engine-diagnostics.yaml"
    return list(load_rule_text(path.read_text(encoding="utf-8"), path.name, builtin_registry(), builtin=True))


def entries() -> tuple[Any, ...]:
    return (
        entry("a", fields=fields(title="Alpha"), line=1, record_id="a" * 16 + ":0"),
        entry("b", fields=fields(title="Beta"), line=9, record_id="a" * 16 + ":1"),
    )


def run(**kw: Any) -> EngineResult:
    rules = kw.pop("rules", [TITLE_RULE, DEP_RULE, *engine_rules()])
    return run_rules(rules, full_registry(), kw.pop("inp", engine_input(entries())), as_of_date=AS_OF, **kw)


def directive(
    ids: tuple[str, ...], target: str | None, justification: str | None = "Reviewed."
) -> SuppressionDirective:
    return SuppressionDirective(
        rule_ids=ids,
        justification=justification,
        target_record_id=target,
        location=SourceLocation(path="refs.bib", line=1),
    )


def issue_of(res: EngineResult, rule_id: str, key: str | None = None) -> Issue:
    return next(i for i in res.issues if i.rule_id == rule_id and (key is None or i.key == key))


def stage(res: EngineResult, code: str) -> list[str]:
    return [sf.message_args["detail"] for sf in res.engine_findings.get(code, ())]


# --------------------------------------------------------------------------- inline directives
def test_inline_directive_suppresses_only_its_entry_and_rules() -> None:
    res = run(directives=[directive(("TEST-META-001",), "a" * 16 + ":0")])
    a, b = issue_of(res, "TEST-META-001", "a"), issue_of(res, "TEST-META-001", "b")
    assert a.suppressions and a.suppressions[0].kind is SuppressionKind.IN_SOURCE
    assert a.suppressions[0].justification == "Reviewed."
    assert b.suppressions == ()
    assert not any(i.rule_id.startswith("CP-ENG") for i in res.issues)


def test_inline_directive_reaches_citations_of_the_entry() -> None:
    cit_rule = rule(
        id="TEST-COV-001",
        name="cit",
        category="coverage",
        scope="citation",
        message="${keys}",
        conditions={"exists": "citation.keys"},
        applicable_formats=["latex"],
    )
    cit = CitationSubject(
        occurrence_id="c1",
        facts=CitationFacts(via=CitationVia.LATEX_COMMAND, keys=("a",)),
        record_ids=("a" * 16 + ":0",),
        logical_keys=("key:a",),
        citing_context="ctx",
    )
    from tests.unit.rules_engine.helpers import ctx

    res = run(
        rules=[cit_rule],
        inp=engine_input(entries(), citations=(cit,), ctx=ctx(input_formats=("bibtex", "latex"))),
        directives=[directive(("TEST-COV-001",), "a" * 16 + ":0")],
    )
    assert issue_of(res, "TEST-COV-001").suppressions


def test_unjustified_and_unused_directives_become_engine_issues() -> None:
    res = run(
        directives=[
            directive(("TEST-META-001",), "a" * 16 + ":0", justification="  "),
            directive(("TEST-META-001",), None),
            directive(("ACME-X-001",), "a" * 16 + ":1"),
        ]
    )
    assert issue_of(res, "TEST-META-001", "a").suppressions == ()  # unjustified: ignored
    assert issue_of(res, "CP-ENG-001").message == (
        "Suppression without justification is ignored: directive for TEST-META-001 before entry 'a'."
    )
    unused = sorted(stage(res, "engine.suppression_unused"))
    assert unused == [
        "directive for ACME-X-001 before entry 'b' (unknown rule id ACME-X-001)",
        "directive for TEST-META-001 with no following entry",
    ]
    assert len([i for i in res.issues if i.rule_id == "CP-ENG-002"]) == 2
    assert all(i.suppressions == () for i in res.issues if i.rule_id.startswith("CP-ENG"))


def test_deprecated_ids_in_directives_apply_to_the_replacement() -> None:
    res = run(directives=[directive(("TEST-META-002",), "a" * 16 + ":0")])
    assert issue_of(res, "TEST-META-001", "a").suppressions
    assert stage(res, "engine.deprecated_rule") == [
        "TEST-META-002 in directive is deprecated (replaced by TEST-META-001)"
    ]
    assert issue_of(res, "CP-ENG-006")


# --------------------------------------------------------------------------- external records
def test_external_record_matching_value_status_and_expiry() -> None:
    base = run(compute_suppressions=False)
    a = issue_of(base, "TEST-META-001", "a")
    assert a.suppressions is None  # suppressions not computed: none on any issue
    ident, value = a.fingerprints.identity, a.fingerprints.value

    def rec(**kw: Any) -> SuppressionRecord:
        data: dict[str, Any] = {"rule_id": "TEST-META-001", "identity": ident, "justification": "ok"}
        data.update(kw)
        return SuppressionRecord(**data)

    res = run(suppression_records=[rec(value=value, expires=AS_OF)])  # expiry is inclusive
    assert is_suppressed(issue_of(res, "TEST-META-001", "a"))
    assert issue_of(res, "TEST-META-001", "a").suppressions[0].kind is SuppressionKind.EXTERNAL

    changed = run(suppression_records=[rec(value="0" * 32)])  # the offending value changed
    assert not is_suppressed(issue_of(changed, "TEST-META-001", "a"))
    assert stage(changed, "engine.suppression_unused")

    expired = run(suppression_records=[rec(expires="2026-12-10")])
    assert not is_suppressed(issue_of(expired, "TEST-META-001", "a"))
    assert issue_of(expired, "CP-ENG-005").message.startswith("Suppression expired: external suppression of")

    review = run(suppression_records=[rec(status=SuppressionStatus.UNDER_REVIEW)])
    a2 = issue_of(review, "TEST-META-001", "a")
    assert a2.suppressions and a2.suppressions[0].status is SuppressionStatus.UNDER_REVIEW
    assert not is_suppressed(a2)

    dep = run(
        suppression_records=[
            rec(rule_id="TEST-META-002", identity=identity_fingerprint("TEST-META-002", "key:a", "title", ""))
        ]
    )
    assert is_suppressed(issue_of(dep, "TEST-META-001", "a"))
    assert stage(dep, "engine.deprecated_rule") == [
        "TEST-META-002 in suppression is deprecated (replaced by TEST-META-001)"
    ]


def test_suppressions_file_roundtrip_and_errors() -> None:
    recs = (
        SuppressionRecord(
            rule_id="CP-META-003", identity="f" * 32, justification='Title "erratum"', expires="2027-01-31"
        ),
        SuppressionRecord(rule_id="CP-META-001", identity="a" * 32, value="b" * 32, justification="x"),
    )
    text = dump_suppression_records(recs)
    assert text.startswith("suppressions:\n  - ")
    back = parse_suppression_records(text)
    assert back == tuple(sorted(recs, key=lambda r: r.rule_id))
    assert dump_suppression_records(back) == text
    assert dump_suppression_records([]) == "suppressions: []\n"
    assert parse_suppression_records("") == ()
    with pytest.raises(ConfigError, match=r"suppressions\.yaml:2:3: yaml: found duplicate key"):
        parse_suppression_records("- rule_id: A\n  rule_id: B\n")
    with pytest.raises(ConfigError, match=r"suppressions/0: .*justification: Field required"):
        parse_suppression_records("- {rule_id: CP-META-001, identity: aaaa}\n")
    with pytest.raises(ConfigError, match="expected a list"):
        parse_suppression_records("x: 1\n")
    with pytest.raises(ConfigError, match="yaml"):
        parse_suppression_records("- !!python/object:os.system {}\n")


# --------------------------------------------------------------------------- baselines
def test_baseline_file_roundtrip_is_canonical() -> None:
    res = run()
    data = dump_baseline(res.issues, tool="0.1.0", rules_sha256="c" * 64)
    assert data.endswith(b"\n") and b"retrieved" not in data and b"created" not in data
    parsed = parse_baseline(data)
    assert parsed.tool == "0.1.0" and parsed.rules_sha256 == "c" * 64
    assert parsed.entries == baseline_entries(res.issues)
    assert dump_baseline(res.issues, tool="0.1.0", rules_sha256="c" * 64) == data
    assert {e.rule_id for e in parsed.entries} == {"TEST-META-001"}
    for bad, msg in (
        (b"{", "not valid JSON"),
        (b"{}", "not a CiteProof baseline"),
        (b'{"citeproofBaseline": 1}', "must be a list"),
    ):
        with pytest.raises(ConfigError, match=msg):
            parse_baseline(bad)


def test_baseline_skips_suppressed_and_off_issues() -> None:
    res = run(directives=[directive(("TEST-META-001",), "a" * 16 + ":0")])
    assert [e.key for e in baseline_entries(res.issues)] == ["b"]


def test_four_baseline_states_and_regressions() -> None:
    first = run()
    base = baseline_entries(first.issues)
    changed = (
        entry("a", fields=fields(title="Alpha"), line=3, record_id="a" * 16 + ":0"),  # unchanged (moved)
        entry("b", fields=fields(title="Beta v2"), line=9, record_id="a" * 16 + ":1"),  # updated
        entry("c", fields=fields(title="Gamma"), line=20, record_id="a" * 16 + ":2"),  # new
    )
    res = run(inp=engine_input(changed), baseline=base, config=None)
    states = {(i.key, i.baseline_state) for i in res.issues if i.rule_id == "TEST-META-001"}
    assert states == {("a", BaselineState.UNCHANGED), ("b", BaselineState.UPDATED), ("c", BaselineState.NEW)}
    assert not res.regressions
    gone = run(inp=engine_input(changed[:1]), baseline=base)
    absent = [i for i in gone.issues if i.baseline_state is BaselineState.ABSENT]
    assert [(i.key, i.severity, i.message) for i in absent] == [("b", Severity.OFF, ABSENT_MESSAGE)]
    assert absent[0].suppressions == ()  # SARIF all-or-none
    from citeproof.config.models import RulesConfig

    raised = run(
        inp=engine_input(changed),
        baseline=base,
        config=RulesConfig(severity_overrides={"TEST-META-001": Severity.ERROR}),
    )
    assert [(r.rule_id, r.baseline_severity, r.severity) for r in raised.regressions] == [
        ("TEST-META-001", Severity.WARNING, Severity.ERROR)
    ]


def test_baseline_entries_of_deprecated_rules_still_match_the_replacement() -> None:
    issue = issue_of(run(), "TEST-META-001", "a")
    old_ident = identity_fingerprint("TEST-META-002", issue.logical_key, issue.field, issue.discriminator)
    from citeproof.core.rules.fingerprints import value_fingerprint

    old = BaselineEntry(
        rule_id="TEST-META-002",
        key="a",
        field="title",
        severity=Severity.WARNING,
        fingerprints=Fingerprints(identity=old_ident, value=value_fingerprint(old_ident, issue.original)),
    )
    res = run(baseline=[old])
    assert issue_of(res, "TEST-META-001", "a").baseline_state is BaselineState.UNCHANGED
    assert issue_of(res, "TEST-META-001", "b").baseline_state is BaselineState.NEW
    assert "TEST-META-002 in baseline is deprecated (replaced by TEST-META-001)" in stage(
        res, "engine.deprecated_rule"
    )


def test_apply_baseline_prefers_exact_matches() -> None:
    res = run()
    a = issue_of(res, "TEST-META-001", "a")
    twin = a.model_copy(
        update={
            "original": "Other",
            "fingerprints": Fingerprints(identity=a.fingerprints.identity, value="1" * 32),
        }
    )
    entry_ = BaselineEntry(
        rule_id=a.rule_id, key="a", field="title", severity=a.severity, fingerprints=a.fingerprints
    )
    out = apply_baseline([twin, a], [entry_], rules={})
    assert [i.baseline_state for i in out.issues] == [BaselineState.NEW, BaselineState.UNCHANGED]
    assert out.absent == ()


# --------------------------------------------------------------------------- gate
def test_gate_counts_only_unsuppressed_new_results() -> None:
    res = run(directives=[directive(("TEST-META-001",), "a" * 16 + ":0")])
    warn = evaluate_gate(res.issues, fail_on=Severity.WARNING)
    assert warn.failed and warn.exit_code == 1 and warn.counted == 1 and len(warn.failing) == 1
    assert not evaluate_gate(res.issues, fail_on=Severity.ERROR).failed
    assert not evaluate_gate(res.issues, fail_on=Severity.OFF).failed
    assert evaluate_gate(
        res.issues, fail_on=Severity.ERROR, severities={"TEST-META-001": Severity.ERROR}
    ).failed
    with pytest.raises(GateFailed, match="1 result"):
        enforce_gate(warn)
    enforce_gate(evaluate_gate(res.issues, fail_on=Severity.ERROR))
    base = baseline_entries(res.issues)
    again = run(directives=[directive(("TEST-META-001",), "a" * 16 + ":0")], baseline=base)
    assert not evaluate_gate(again.issues, fail_on=Severity.INFO).failed  # unchanged results never count


def test_gate_fails_on_regressions_unless_disabled() -> None:
    from citeproof.config.models import RulesConfig

    base = baseline_entries(run().issues)
    changed = (entry("a", fields=fields(title="Alpha 2"), line=1, record_id="a" * 16 + ":0"),)
    res = run(
        inp=engine_input(changed),
        baseline=base,
        config=RulesConfig(severity_overrides={"TEST-META-001": Severity.ERROR}),
    )
    d = evaluate_gate(res.issues, fail_on=Severity.OFF, regressions=res.regressions)
    assert d.failed and d.regressions and d.summary() == "gate failed: 1 regression(s)"
    assert not evaluate_gate(
        res.issues, fail_on=Severity.OFF, regressions=res.regressions, fail_on_regression=False
    ).failed
    assert evaluate_gate((), fail_on=Severity.INFO).summary() == "gate passed"
