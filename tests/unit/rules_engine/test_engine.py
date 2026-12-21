"""Engine: scopes, filters, applicability, issue construction, engine pass, ReDoS, docs/research/10 examples."""

from __future__ import annotations

import re
import time
from typing import Any

import pytest

from citeproof.config.models import RulesConfig
from citeproof.core.rules.checks import builtin_registry
from citeproof.core.rules.engine import (
    CitationSubject,
    EngineResult,
    EntrySubject,
    GroupSubject,
    requirement_met,
    run_rules,
)
from citeproof.core.rules.loader import load_rule_text
from citeproof.core.rules.registry import CheckRegistry
from citeproof.errors import ConfigError, RuleLoadError
from citeproof.model.base import sha256_hex
from citeproof.model.bibfile import SuppressionDirective
from citeproof.model.enums import (
    BaselineState,
    CitationVia,
    Confidence,
    CorrectionMode,
    DuplicateClass,
    Outcome,
    RecordSourceFormat,
    Severity,
    SuppressionKind,
    UnavailableReason,
    Verdict,
)
from citeproof.model.evidence import EvidenceRef
from citeproof.model.location import SourceLocation
from citeproof.model.manifest import AnalysisResult
from citeproof.model.rules import RequiredEvidence, Rule
from citeproof.model.rules_context import CitationFacts, GroupFacts, ProviderFacts, SubFinding
from tests.unit.rules_engine.helpers import (
    AS_OF,
    FIXTURES,
    RULES_DIR,
    ctx,
    document,
    engine_input,
    entry,
    fields,
    found,
    full_registry,
    make_registry,
    rule,
)

UNAVAILABLE = ProviderFacts(outcome=Outcome.UNAVAILABLE, unavailable_reason=UnavailableReason.TIMEOUT)


def run(rules: list[Rule], inp: Any, **kw: Any) -> EngineResult:
    return run_rules(rules, kw.pop("registry", make_registry()), inp, as_of_date=AS_OF, **kw)


def counts(res: EngineResult, rule_id: str) -> tuple[int, int, int, int, int, int]:
    a = next(x for x in res.applicability if x.rule_id == rule_id)
    return (a.evaluated, a.not_applicable, a.not_evaluable, a.passed, a.findings, a.unknown)


# --------------------------------------------------------------------------- outcomes and counts
def test_outcome_per_subject_and_applicability_counts() -> None:
    r = rule(
        preconditions={"equals": {"ref": "entry.type", "value": "article"}},
        conditions={"not": {"exists": "entry.fields.doi"}},
        required_evidence=[{"source": "crossref", "fields": ["doi"]}],
    )
    entries = (
        entry("a1", evidence={"crossref": found(doi="10.1/a")}, line=1),  # finding
        entry(
            "a2", evidence={"crossref": found(doi="10.1/b")}, fields=fields(doi="10.1/b"), line=2
        ),  # passed
        entry("b1", "book", line=3),  # not applicable
        entry("a3", evidence={"crossref": UNAVAILABLE}, line=4),  # not evaluable (429/timeout)
        entry("a4", evidence={"crossref": ProviderFacts(outcome=Outcome.NOT_FOUND)}, line=5),  # not evaluable
        entry("p1", fmt=RecordSourceFormat.PDF_REFERENCE, line=6),  # no evidence: not evaluable
    )
    res = run([r], engine_input(entries))
    assert counts(res, r.id) == (6, 1, 3, 1, 1, 0)
    ev, na, ne, ps, fi, un = counts(res, r.id)
    assert ev == na + ne + ps + fi + un
    assert [i.key for i in res.issues] == ["a1"]


def test_unknown_conditions_are_counted_not_passed() -> None:
    r = rule(conditions={"compare": {"ref": "entry.year", "op": "gt", "other": "ctx.as_of_year"}})
    res = run([r], engine_input((entry("a", year=2031), entry("b"), entry("c", year=2000))))
    assert counts(res, r.id) == (3, 0, 0, 1, 1, 1)


def test_format_and_style_filters_skip_without_counting() -> None:
    r = rule(applicable_formats=["bibtex"], applicable_styles=["IEEEtran"])
    subjects = (entry("a", fields=fields(title="T")), entry("p", fmt=RecordSourceFormat.PDF_REFERENCE))
    assert counts(run([r], engine_input(subjects, ctx=ctx(style="IEEEtran"))), r.id)[0] == 1
    assert counts(run([r], engine_input(subjects, ctx=ctx(style="plain"))), r.id)[0] == 0
    assert counts(run([r], engine_input(subjects, ctx=ctx(style=None))), r.id)[0] == 0


def test_requirement_met_counts_lineages_not_providers() -> None:
    ev = {
        "crossref": found(year=2020),
        "openalex": found(year=2020),  # crossref lineage
        "dblp": found(year=None),
        "arxiv": UNAVAILABLE,
        "best": found(year=2020),  # never a source
    }
    two = RequiredEvidence(source="any", fields=("year",), min_sources=2)
    assert requirement_met(two, ev) == (False, ())
    ev["datacite"] = found(year=2020)
    assert requirement_met(two, ev) == (True, ("crossref", "datacite", "openalex"))
    assert requirement_met(RequiredEvidence(source="arxiv"), ev) == (False, ())
    assert requirement_met(RequiredEvidence(source="dblp", fields=("year",)), ev) == (False, ())
    assert requirement_met(RequiredEvidence(source="dblp"), ev) == (True, ("dblp",))
    assert requirement_met(RequiredEvidence(source="any", fields=("author_families",)), ev) == (False, ())


# --------------------------------------------------------------------------- issue construction
def test_sub_findings_become_issues_with_content_discriminators() -> None:
    r = rule(
        field="title",
        message="Token ${token} of ${key} (${field}: ${original}); expected ${expected}.",
        conditions={"check": {"name": "test.tokens"}},
        correction_policy={"mode": "suggest", "field": "title"},
    )
    res = run([r], engine_input((entry("k1", fields=fields(title="GPU and CPU use")),)))
    assert [i.discriminator for i in res.issues] == ["CPU", "GPU"] or sorted(
        i.discriminator for i in res.issues
    ) == ["CPU", "GPU"]
    first = next(i for i in res.issues if i.discriminator == "CPU")
    assert first.message == "Token CPU of k1 (title: CPU); expected {GPU and CPU use}."
    assert first.original == "CPU" and first.expected == "{GPU and CPU use}"
    assert first.correction_policy is CorrectionMode.SUGGEST and first.fix is None
    assert first.logical_key == "key:k1" and first.record_id == "aaaaaaaaaaaaaaaa:1"
    assert first.location == SourceLocation(path="refs.bib", line=1, column=1)
    assert first.trace and first.trace[-1].step == "condition.check"
    assert counts(res, r.id) == (1, 0, 0, 0, 1, 0)  # one subject, two issues


def test_single_issue_without_sub_findings_and_null_message_values() -> None:
    r = rule(field="doi", message="${key} ${type} ${field} ${original} ${expected} ${verdict} ${provider}")
    res = run([r], engine_input((entry("k", fields=fields(title="T")),)))
    (issue,) = res.issues
    assert issue.discriminator == ""
    assert issue.message == "k article doi (unknown) (unknown) (unknown) (unknown)"


def test_expected_comes_from_from_ref_and_evidence_is_attached() -> None:
    ref = EvidenceRef(evidence_id="1" * 64, provider="crossref", json_paths=("$.message.DOI",))
    vref = EvidenceRef(evidence_id="2" * 64, provider="doi_ra")
    e = EntrySubject(
        record_id="b" * 16 + ":0",
        facts=entry("k").facts,
        evidence={"crossref": found(doi="10.1/X"), "best": found(doi="10.1/X")},
        evidence_refs={"crossref": (ref,)},
        best_provider="crossref",
        verification_refs=(vref,),
    )
    r = rule(
        field="doi",
        message="${provider} suggests ${expected}",
        conditions={"not": {"exists": "entry.fields.doi"}},
        required_evidence=[{"source": "crossref", "fields": ["doi"]}],
        correction_policy={"mode": "suggest", "field": "doi", "from_ref": "evidence.crossref.doi"},
    )
    (issue,) = run([r], engine_input((e,))).issues
    assert issue.expected == "10.1/X" and issue.message == "crossref suggests 10.1/X"
    assert issue.evidence == (ref,)
    verdict_rule = rule(
        id="TEST-INT-001",
        name="v",
        category="integrity",
        conditions={"equals": {"ref": "entry.verdict", "value": "UNRESOLVED"}},
    )
    e2 = EntrySubject(
        record_id=e.record_id,
        facts=entry("k", verdict=Verdict.UNRESOLVED).facts,
        verification_refs=(vref,),
    )
    (vi,) = run([verdict_rule], engine_input((e2,))).issues
    assert vi.evidence == (vref,)


def test_type_field_original_is_the_written_type() -> None:
    r = rule(
        field="@type", message="${original}", conditions={"equals": {"ref": "entry.type", "value": "misc"}}
    )
    (issue,) = run([r], engine_input((entry("k", "misc", original_type="Misc"),))).issues
    assert issue.original == "Misc" and issue.field == "@type"


def test_messages_are_nfc_and_deterministic_text() -> None:
    r = rule(field="title", message="${original}", conditions={"exists": "entry.fields.title"})
    raw = "Café /usr/share/x 0x7fffabcdef"
    (issue,) = run([r], engine_input((entry("k", fields=fields(title=raw)),))).issues
    assert "Café" in issue.message and "./usr/share/x" in issue.message
    assert issue.original == raw  # the value itself is kept verbatim


# --------------------------------------------------------------------------- other scopes
def _citation(
    keys: tuple[str, ...], record_ids: tuple[str, ...], ctx_text: str, line: int, **kw: Any
) -> CitationSubject:
    return CitationSubject(
        occurrence_id=f"c{line}",
        facts=CitationFacts(via=CitationVia.LATEX_COMMAND, command="cite", keys=keys, **kw),
        record_ids=record_ids,
        logical_keys=tuple(f"key:{k}" for k in keys if f"r-{k}" in record_ids),
        citing_context=ctx_text,
        location=SourceLocation(path="paper.tex", line=line),
    )


def test_citation_scope_fingerprints_use_context_and_same_context_ordinals() -> None:
    reg = make_registry()
    r = rule(
        id="TEST-COV-001",
        name="missing",
        category="coverage",
        scope="citation",
        message="${keys}: ${cited_key}",
        conditions={"check": {"name": "coverage.unresolved_keys"}},
        applicable_formats=["latex"],
    )
    cits = (
        _citation(("nokey",), (), "cite|nokey", 10, unresolved_keys=("nokey",)),
        _citation(("nokey",), (), "cite|nokey", 20, unresolved_keys=("nokey",)),
        _citation(("nokey",), (), "other context", 30, unresolved_keys=("nokey",)),
    )
    res = run([r], engine_input(citations=cits, ctx=ctx(input_formats=("latex",))), registry=reg)
    assert len(res.issues) == 3
    discs = sorted(i.discriminator for i in res.issues)
    assert all(re.fullmatch(r"[0-9a-f]{16}#[01]/nokey", d) for d in discs)
    assert {i.logical_key for i in res.issues} == {"cite:nokey"}
    # moving the citations (other lines) keeps identities; inserting one elsewhere too
    moved = tuple(
        CitationSubject(
            occurrence_id=c.occurrence_id,
            facts=c.facts,
            citing_context=c.citing_context,
            location=SourceLocation(path="paper.tex", line=(c.location.line or 0) + 100)
            if c.location
            else None,
        )
        for c in (_citation(("other",), (), "x", 1, unresolved_keys=("other",)), *cits)
    )
    res2 = run([r], engine_input(citations=moved, ctx=ctx(input_formats=("latex",))), registry=reg)
    ids1 = {i.fingerprints.identity for i in res.issues}
    assert ids1 <= {i.fingerprints.identity for i in res2.issues}
    assert res.issues[0].message == "nokey: nokey"


def test_group_scope() -> None:
    r = rule(
        id="TEST-DUP-001",
        name="grp",
        category="duplicates",
        scope="group",
        message="${count} entries (${keys}) duplicate ${canonical}",
        conditions={"equals": {"ref": "group.cls", "value": "confirmed"}},
        correction_policy={"mode": "suggest"},
    )
    g = GroupSubject(
        facts=GroupFacts(
            group_id="g" * 64, cls=DuplicateClass.CONFIRMED, size=2, keys=("a", "b"), canonical_key="a"
        ),
        member_logical_keys=("key:b", "key:a"),
    )
    (issue,) = run([r], engine_input(groups=(g,))).issues
    assert issue.logical_key == "group:key:a,key:b" and issue.field is None
    assert issue.message == "2 entries (a, b) duplicate a"
    assert r.correction_kind == "requires-approval"


def test_document_scope_stage_findings_and_formats() -> None:
    r = rule(
        id="TEST-SYN-001",
        name="blocks",
        category="syntax",
        scope="document",
        message="Failed: ${detail}",
        conditions={"check": {"name": "facts.stage_findings", "params": {"code": "bibtex.failed_block"}}},
        applicable_formats=["bibtex"],
    )
    sf = SubFinding(
        discriminator="h1",
        location=SourceLocation(path="refs.bib", line=7),
        message_args={"detail": "unterminated entry"},
    )
    doc = document(stage_findings={"bibtex.failed_block": (sf,)})
    (issue,) = run([r], engine_input(document=doc)).issues
    assert issue.logical_key is None and issue.discriminator == "h1" and issue.location == sf.location
    assert issue.message == "Failed: unterminated entry"
    none = run([r], engine_input(document=doc, ctx=ctx(input_formats=("pdf",))))
    assert not none.issues and counts(none, r.id)[0] == 0


# --------------------------------------------------------------------------- configuration
def test_severity_overrides_disable_and_unknown_ids() -> None:
    r = rule()
    inp = engine_input((entry("k", fields=fields(title="T")),))
    res = run([r], inp, config=RulesConfig(severity_overrides={r.id: Severity.ERROR}))
    assert res.issues[0].severity is Severity.ERROR
    assert next(d for d in res.descriptors if d.id == r.id).default_severity is Severity.WARNING
    assert not run([r], inp, config=RulesConfig(severity_overrides={r.id: Severity.OFF})).issues
    off = run([r], inp, config=RulesConfig(disabled=(r.id,)))
    assert not off.issues and not off.applicability
    with pytest.raises(ConfigError, match="unknown rule id"):
        run([r], inp, config=RulesConfig(severity_overrides={"TEST-META-999": Severity.INFO}))
    with pytest.raises(ConfigError, match="unknown rule id"):
        run([r], inp, config=RulesConfig(disabled=("TEST-META-999",)))


def test_rules_are_validated_against_the_registry() -> None:
    with pytest.raises(RuleLoadError, match="unknown check"):
        run([rule(conditions={"check": {"name": "acme.nope"}})], engine_input())


def _engine_rules() -> list[Rule]:
    path = RULES_DIR / "engine-diagnostics.yaml"
    return list(load_rule_text(path.read_text(encoding="utf-8"), path.name, builtin_registry(), builtin=True))


def test_engine_pass_reports_deprecated_config_and_stage_findings() -> None:
    old = rule(
        id="TEST-META-002",
        name="old",
        deprecated={"message": "x", "deprecated_since": "1.1.0", "replaced_by": ["TEST-META-001"]},
    )
    rules = [rule(), old, *_engine_rules()]
    replay = SubFinding(discriminator="bibtex", message_args={"detail": "bibtex 0.99d vs 0.99e"})
    inp = engine_input(
        (entry("k", fields=fields(title="T")),),
        document=document(stage_findings={"engine.replay_differs": (replay,)}),
    )
    res = run_rules(
        rules,
        full_registry(),
        inp,
        as_of_date=AS_OF,
        config=RulesConfig(severity_overrides={"TEST-META-002": Severity.ERROR}),
    )
    by_rule = {i.rule_id: i for i in res.issues}
    assert "TEST-META-002" not in by_rule  # deprecated rules never run
    assert by_rule["CP-ENG-006"].message == (
        "Deprecated rule referenced: TEST-META-002 in config.severity_overrides is deprecated "
        "(replaced by TEST-META-001)."
    )
    assert by_rule["CP-ENG-004"].discriminator == "bibtex"
    assert all(i.suppressions == () for i in res.issues)
    assert {a.rule_id for a in res.applicability} >= {f"CP-ENG-00{n}" for n in range(1, 8)}


def test_engine_issues_are_never_suppressed() -> None:
    rules = [rule(), *_engine_rules()]
    d = SuppressionDirective(
        rule_ids=("CP-ENG-001",),
        justification="no",
        target_record_id=None,
        location=SourceLocation(path="refs.bib", line=1),
    )
    reg = full_registry()
    res = run_rules(
        rules, reg, engine_input((entry("k", fields=fields(title="T")),)), as_of_date=AS_OF, directives=[d]
    )
    eng = [i for i in res.issues if i.rule_id == "CP-ENG-002"]
    assert eng and all(i.suppressions == () for i in eng)


# --------------------------------------------------------------------------- ReDoS
def test_catastrophic_pattern_runs_in_linear_time() -> None:
    text = (FIXTURES / "redos.yaml").read_text(encoding="utf-8")
    rules = list(load_rule_text(text, "redos.yaml", make_registry()))
    timings = []
    for n in (1_000, 100_000):
        inp = engine_input((entry("k", fields=fields(title="a" * n + "b")),))
        start = time.perf_counter()
        res = run_rules(rules, make_registry(), inp, as_of_date=AS_OF)
        timings.append(time.perf_counter() - start)
        assert not res.issues and counts(res, "REDOS-SYN-001") == (1, 0, 0, 1, 0, 0)
    assert timings[1] < 1.0  # Python 're' needs seconds for n = 26 already (docs/research/10 section 7.4)
    hit = run_rules(
        rules, make_registry(), engine_input((entry("k", fields=fields(title="aaaa")),)), as_of_date=AS_OF
    )
    assert [i.rule_id for i in hit.issues] == ["REDOS-SYN-001"]


# ------------------------------------------------------------------ docs/research/10 section 7.1
def _note_registry() -> CheckRegistry:
    return full_registry()


def _note_rules() -> list[Rule]:
    text = (FIXTURES / "note10_examples.yaml").read_text(encoding="utf-8")
    return [*load_rule_text(text, "note10_examples.yaml", _note_registry()), *_engine_rules()]


def _note_entries(version: int) -> tuple[EntrySubject, ...]:
    """Appendix C of docs/research/10 (v2) and its v1 predecessor, as entry facts and evidence."""
    smith = entry(
        "smith2020deep",
        line=2,
        fields=fields(
            author="Smith, John and Doe, Jane",
            title="Deep Learning for Citation Verification",
            journal="Journal of Testing",
            year="2020",
            pages="110--120" if version == 2 else "120--110",
        ),
        evidence={
            "crossref": found(doi="10.1000/jt.2020.42", title="Deep Learning for Citation Verification")
        },
    )
    vaswani = entry(
        "vaswani2017",
        "inproceedings",
        line=10,
        fields=fields(
            author="Vaswani, Ashish and others",
            title="Attention Is All You Nead Today" if version == 2 else "Attention Is All We Nead Today",
            booktitle="NeurIPS",
            year="2017",
            doi="10.5555/3295222.3295349",
        ),
        evidence={"crossref": found(doi="10.5555/3295222.3295349", title="Attention is All you Need")},
    )
    future = entry(
        "future2031",
        "misc",
        line=19,
        fields=fields(title="A Paper From the Future", year="2031", url="https://doi.org/10.1234/abcd"),
    )
    lee = entry(
        "lee2019",
        line=25,
        fields=fields(
            author="Lee, Kim",
            title="Graph Methods",
            journal="Graphs",
            year="19x9",
            url="https://dx.doi.org/10.9999/g.1",
        ),
        evidence={"crossref": found(doi="10.9999/g.1", title="Graph Methods")},
    )
    return (smith, vaswani, future, lee) if version == 2 else (smith, vaswani, future)


def _note_directives(version: int) -> list[SuppressionDirective]:
    out = [
        SuppressionDirective(
            rule_ids=("NOTE-META-004",),
            justification="Placeholder for an accepted 2031 preprint; confirmed with editor.",
            target_record_id="aaaaaaaaaaaaaaaa:19",
            location=SourceLocation(path="refs.bib", line=18),
        )
    ]
    if version == 2:
        out.append(
            SuppressionDirective(
                rule_ids=("NOTE-STYLE-005",),
                justification=None,
                target_record_id="aaaaaaaaaaaaaaaa:25",
                location=SourceLocation(path="refs.bib", line=24),
            )
        )
    return out


def _note_run(
    version: int, baseline: Any = None, entries: tuple[EntrySubject, ...] | None = None
) -> EngineResult:
    return run_rules(
        _note_rules(),
        _note_registry(),
        engine_input(entries or _note_entries(version)),
        as_of_date=AS_OF,
        directives=_note_directives(version),
        baseline=baseline,
    )


def test_note10_example_rules_load_and_evaluate_as_documented() -> None:
    res = _note_run(2)
    got = sorted((i.rule_id, i.key or "", bool(i.suppressions)) for i in res.issues)
    assert got == [
        ("CP-ENG-001", "", False),  # directive without justification is ignored
        ("NOTE-META-001", "lee2019", False),
        ("NOTE-META-001", "smith2020deep", False),
        ("NOTE-META-002", "vaswani2017", False),
        ("NOTE-META-004", "future2031", True),  # suppressed by the justified directive
        ("NOTE-META-004", "lee2019", False),
        ("NOTE-STYLE-005", "future2031", False),
        ("NOTE-STYLE-005", "lee2019", False),
    ]
    by = {(i.rule_id, i.key): i for i in res.issues}
    smith = by[("NOTE-META-001", "smith2020deep")]
    assert smith.message == (
        "Entry 'smith2020deep' (@article) has no doi field; registry evidence suggests '10.1000/jt.2020.42'."
    )
    assert smith.correction_policy is CorrectionMode.SUGGEST
    assert by[("NOTE-META-004", "lee2019")].message == "year '19x9' of 'lee2019' is implausible."
    vas = by[("NOTE-META-002", "vaswani2017")]
    assert any("score=0.774194" in t.detail for t in vas.trace)
    sup = by[("NOTE-META-004", "future2031")].suppressions
    assert sup and sup[0].kind is SuppressionKind.IN_SOURCE
    assert by[("CP-ENG-001", None)].message == (
        "Suppression without justification is ignored: directive for NOTE-STYLE-005 before entry 'lee2019'."
    )
    assert counts(res, "NOTE-FMT-003") == (4, 3, 0, 1, 0, 0)  # three entries without pages
    assert "NOTE-META-099" not in {a.rule_id for a in res.applicability}  # deprecated never runs


def test_note10_baseline_states_between_versions() -> None:
    from citeproof.core.rules.baseline import baseline_entries
    from citeproof.core.rules.gating import evaluate_gate, is_suppressed

    v1 = _note_run(1)
    assert {(i.rule_id, i.key) for i in v1.issues} >= {("NOTE-FMT-003", "smith2020deep")}
    base = baseline_entries(v1.issues)
    res = _note_run(2, baseline=base)
    states = sorted(
        (i.rule_id, i.key or "", i.baseline_state.value if i.baseline_state else "") for i in res.issues
    )
    assert states == [
        ("CP-ENG-001", "", "new"),
        ("NOTE-FMT-003", "smith2020deep", "absent"),
        ("NOTE-META-001", "lee2019", "new"),
        ("NOTE-META-001", "smith2020deep", "unchanged"),
        ("NOTE-META-002", "vaswani2017", "updated"),
        ("NOTE-META-004", "future2031", "new"),  # suppressed: never baselined (section 12)
        ("NOTE-META-004", "lee2019", "new"),
        ("NOTE-STYLE-005", "future2031", "unchanged"),
        ("NOTE-STYLE-005", "lee2019", "new"),
    ]
    # moving every entry (other lines, other order) keeps all identities: nothing new
    moved = tuple(
        EntrySubject(
            record_id=e.record_id,
            facts=e.facts,
            evidence=e.evidence,
            location=SourceLocation(path="refs.bib", line=(e.location.line or 0) + 40)
            if e.location
            else None,
        )
        for e in reversed(_note_entries(2))
    )
    again = _note_run(2, baseline=baseline_entries(res.issues), entries=moved)
    assert {i.baseline_state for i in again.issues if not is_suppressed(i)} == {BaselineState.UNCHANGED}
    assert not again.regressions
    assert not evaluate_gate(again.issues, fail_on=Severity.INFO).failed  # suppressed "new" never counts
    gate = evaluate_gate(res.issues, fail_on=Severity.ERROR, regressions=res.regressions)
    assert gate.failed and gate.exit_code == 1  # new error-level NOTE-META-004 for lee2019


def test_note10_results_assemble_into_a_valid_analysis_result_shape() -> None:
    res = _note_run(2, baseline=())
    keys = [(i.rule_id, i.fingerprints.identity, i.fingerprints.value) for i in res.issues]
    assert len(keys) == len(set(keys))
    assert all(i.baseline_state is BaselineState.NEW for i in res.issues)
    assert all(i.suppressions is not None for i in res.issues)
    assert AnalysisResult.model_fields["issues"] is not None
    digest = sha256_hex(b"".join(i.canonical_json() for i in res.issues))
    assert digest == sha256_hex(b"".join(i.canonical_json() for i in _note_run(2, baseline=()).issues))


def test_low_confidence_extraction_rule_from_the_builtin_pack() -> None:
    path = RULES_DIR / "extraction-uncertainty.yaml"
    rules = list(
        load_rule_text(path.read_text(encoding="utf-8"), path.name, builtin_registry(), builtin=True)
    )

    def pdf_ref(n: str, lk: str, **kw: Any) -> EntrySubject:
        e = entry(n, fmt=RecordSourceFormat.PDF_REFERENCE, logical_key=lk, **kw)
        return EntrySubject(
            record_id=f"{n * 16}:0", facts=e.facts.model_copy(update={"key": None}), label=f"[{n}]"
        )

    low = pdf_ref(
        "x",
        "pdf:0123456789abcdef",
        extraction_confidence=Confidence.MEDIUM,
        extraction_reasons=("field_boundary_ambiguous",),
    )
    ok = pdf_ref("y", "pdf:fedcba9876543210")
    res = run_rules(
        rules, builtin_registry(), engine_input((low, ok), ctx=ctx(input_formats=("pdf",))), as_of_date=AS_OF
    )
    hits = [i for i in res.issues if i.rule_id == "CP-EXT-001"]
    assert len(hits) == 1 and hits[0].logical_key == "pdf:0123456789abcdef"
    assert hits[0].key == "[x]" and "medium confidence (field_boundary_ambiguous)" in hits[0].message
