"""The rule engine: one pass over every scope, then suppressions, engine rules and baselines.

Order of work (RULE_SPECIFICATION.md sections 3.6, 4.1, 11, 12; ADR-024):

1. The rules are re-validated against the run's check registry and the configuration is
   applied (:func:`citeproof.core.rules.gating.effective_rules`).
2. **Main pass.** Every enabled non-engine rule, in id order, is applied to every subject
   of its scope (entries, citations, groups, the document), in canonical subject order:
   format filter -> style filter (counted as *evaluated*) -> preconditions (*not
   applicable* unless true) -> required evidence (*not evaluable*) -> conditions (*finding*,
   *passed* or *unknown*). A finding emits one issue per check ``SubFinding`` (document
   order, de-duplicated by discriminator) or one issue with discriminator ``""``.
3. **Suppressions** (inline directives, external records) are attached to the main-pass
   issues; their bookkeeping becomes ``engine.*`` stage findings.
4. **Engine pass.** ``engine``-category rules (CP-ENG-*) are evaluated on the document with
   the stage findings of step 3 (and of earlier stages) merged in. Engine issues are never
   suppressed.
5. **Baseline** states (and absent results) are applied to every issue when a baseline is
   given; regressions are reported for the CI gate.

Issues are sorted with :func:`citeproof.model.issue.issue_sort_key`; ``RuleApplicability``
holds the per-rule counts (``evaluated = not_applicable + not_evaluable + passed + findings
+ unknown``). The engine is pure: it never reads files, calls providers or reads the clock.
"""

from __future__ import annotations

import hashlib
import string
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from citeproof.config.models import RulesConfig
from citeproof.core.rules.baseline import apply_baseline
from citeproof.core.rules.evaluator import NULL, UNRESOLVABLE, Evaluation, Evaluator, resolve, safe_text, tri
from citeproof.core.rules.fingerprints import fingerprints
from citeproof.core.rules.gating import Regression, deprecation_finding, effective_rules
from citeproof.core.rules.loader import validate_rule_set
from citeproof.core.rules.registry import CheckRegistry
from citeproof.core.rules.suppressions import Suppressible, apply_suppressions
from citeproof.model.bibfile import SuppressionDirective
from citeproof.model.correction import lineage_of
from citeproof.model.enums import CitationVia, Outcome, RecordSourceFormat, RuleCategory, Severity
from citeproof.model.evidence import EvidenceRef
from citeproof.model.issue import BaselineEntry, Issue, SuppressionRecord, issue_sort_key
from citeproof.model.location import SourceLocation
from citeproof.model.matching import TraceStep
from citeproof.model.metrics import RuleApplicability
from citeproof.model.rules import (
    Equals,
    Exists,
    InList,
    Matches,
    RequiredEvidence,
    Rule,
    RuleDescriptor,
    iter_condition_nodes,
)
from citeproof.model.rules_context import (
    CheckInput,
    CitationFacts,
    CtxFacts,
    DocumentFacts,
    EntryFacts,
    GroupFacts,
    ProviderFacts,
    SubFinding,
)

__all__ = [
    "CITATION_FORMAT",
    "SOURCE_FORMAT",
    "CitationSubject",
    "EngineInput",
    "EngineResult",
    "EntrySubject",
    "GroupSubject",
    "requirement_met",
    "run_rules",
]

#: Subject input format per record source (RULE_SPECIFICATION.md section 3.6, step 1).
SOURCE_FORMAT: Final[dict[RecordSourceFormat, str]] = {
    RecordSourceFormat.BIBTEX_ENTRY: "bibtex",
    RecordSourceFormat.BIBLATEX_ENTRY: "biblatex",
    RecordSourceFormat.BBL_BIBITEM: "bbl",
    RecordSourceFormat.BIBLATEX_BBL_ENTRY: "bbl",
    RecordSourceFormat.LATEX_THEBIBLIOGRAPHY: "latex",
    RecordSourceFormat.PDF_REFERENCE: "pdf",
    RecordSourceFormat.TEXT_REFERENCE: "text",
}
#: Rule format of an input format where the two names differ (group and document subjects
#: take the formats of the run's inputs).
_RULE_FORMAT_OF_INPUT: Final[dict[str, str]] = {"reflist": "text"}
CITATION_FORMAT: Final[dict[CitationVia, str]] = {
    CitationVia.LATEX_COMMAND: "latex",
    CitationVia.AUX: "latex",
    CitationVia.BCF: "latex",
    CitationVia.HYPERREF_LINK: "pdf",
    CitationVia.PDF_TEXT: "pdf",
}
UNKNOWN_VALUE: Final[str] = "(unknown)"
#: Entry refs whose rules carry the verification result's evidence (RULE_SPECIFICATION.md 7).
_VERDICT_REFS: Final[tuple[str, ...]] = ("entry.verdict", "entry.signals", "entry.retraction_status")


# --------------------------------------------------------------------------- subjects
@dataclass(frozen=True, slots=True)
class EntrySubject:
    record_id: str
    facts: EntryFacts
    evidence: Mapping[str, ProviderFacts] = field(default_factory=dict)
    label: str | None = None
    location: SourceLocation | None = None
    evidence_refs: Mapping[str, tuple[EvidenceRef, ...]] = field(default_factory=dict)
    best_provider: str | None = None
    verification_refs: tuple[EvidenceRef, ...] = ()
    #: How messages name a record that has neither a key nor a printed label (a reference read
    #: from a PDF: first author and year); never used for the issue's ``key``.
    display: str | None = None


@dataclass(frozen=True, slots=True)
class CitationSubject:
    occurrence_id: str
    facts: CitationFacts
    record_ids: tuple[str, ...] = ()
    logical_keys: tuple[str, ...] = ()
    citing_context: str = ""
    location: SourceLocation | None = None


@dataclass(frozen=True, slots=True)
class GroupSubject:
    facts: GroupFacts
    member_logical_keys: tuple[str, ...]
    record_ids: tuple[str, ...] = ()
    location: SourceLocation | None = None


@dataclass(frozen=True, slots=True)
class EngineInput:
    ctx: CtxFacts
    document: DocumentFacts
    entries: tuple[EntrySubject, ...] = ()
    citations: tuple[CitationSubject, ...] = ()
    groups: tuple[GroupSubject, ...] = ()


@dataclass(frozen=True, slots=True)
class EngineResult:
    issues: tuple[Issue, ...]
    applicability: tuple[RuleApplicability, ...]
    descriptors: tuple[RuleDescriptor, ...]
    regressions: tuple[Regression, ...]
    engine_findings: dict[str, tuple[SubFinding, ...]]
    severities: dict[str, Severity]


# --------------------------------------------------------------------------- helpers
def requirement_met(
    req: RequiredEvidence, evidence: Mapping[str, ProviderFacts]
) -> tuple[bool, tuple[str, ...]]:
    """Whether ``req`` holds, and the providers that satisfy it (``best`` is never a source)."""

    def ok(pf: ProviderFacts) -> bool:
        if pf.outcome is not Outcome.FOUND:
            return False
        for f in req.fields:
            v = getattr(pf, f)
            if v is None or (isinstance(v, tuple) and not v):
                return False
        return True

    if req.source != "any":
        pf = evidence.get(req.source)
        return (True, (req.source,)) if pf is not None and ok(pf) else (False, ())
    providers = tuple(sorted(p for p, pf in evidence.items() if p != "best" and ok(pf)))
    lineages = {lineage_of(p) for p in providers}
    return len(lineages) >= req.min_sources, providers if len(lineages) >= req.min_sources else ()


def _formats_pass(rule: Rule, fmts: Iterable[str]) -> bool:
    return any(f in rule.applicable_formats for f in fmts)


def _style_pass(rule: Rule, ctx: CtxFacts) -> bool:
    return "*" in rule.applicable_styles or (ctx.style is not None and ctx.style in rule.applicable_styles)


def _str(v: Any) -> str | None:
    if v is None or v is NULL or v is UNRESOLVABLE:
        return None
    if hasattr(v, "value") and not isinstance(v, (str, int, float)):
        v = v.value
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (tuple, list)):
        return ", ".join(str(getattr(x, "value", x)) for x in v)
    return str(v)


def _render(template: str, values: Mapping[str, str | None]) -> str:
    mapping = {k: (UNKNOWN_VALUE if v is None else v) for k, v in values.items()}
    text = string.Template(template).safe_substitute(mapping)
    return safe_text(unicodedata.normalize("NFC", text))


def _ref_key(r: EvidenceRef) -> tuple[str, str, tuple[str, ...]]:
    return (r.evidence_id, r.provider, tuple(r.json_paths))


def _sorted_refs(refs: Iterable[EvidenceRef]) -> tuple[EvidenceRef, ...]:
    unique = {_ref_key(r): r for r in refs}
    return tuple(unique[k] for k in sorted(unique))


def _rule_reads(rule: Rule, prefixes: Sequence[str]) -> bool:
    for root in (rule.preconditions, rule.conditions):
        if root is None:
            continue
        for node in iter_condition_nodes(root):
            refs: list[str] = []
            if isinstance(node, Exists):
                refs.append(node.exists)
            elif isinstance(node, (Equals, Matches, InList)):
                args = getattr(node, next(iter(type(node).model_fields)))
                refs.extend(r for r in (getattr(args, "ref", None), getattr(args, "other", None)) if r)
            if any(r == p or r.startswith(p + ".") for r in refs for p in prefixes):
                return True
    return False


def _h16(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


@dataclass(slots=True)
class _Counts:
    evaluated: int = 0
    not_applicable: int = 0
    not_evaluable: int = 0
    passed: int = 0
    findings: int = 0
    unknown: int = 0

    def to_model(self, rule_id: str) -> RuleApplicability:
        return RuleApplicability(
            rule_id=rule_id,
            evaluated=self.evaluated,
            not_applicable=self.not_applicable,
            not_evaluable=self.not_evaluable,
            passed=self.passed,
            findings=self.findings,
            unknown=self.unknown,
        )


@dataclass(frozen=True, slots=True)
class _Subject:
    """One evaluation subject of any scope, with what issue construction needs."""

    scope: str
    check_input: CheckInput
    formats: tuple[str, ...]
    record_id: str | None
    record_ids: tuple[str, ...]
    key: str | None
    location: SourceLocation | None
    names: dict[str, str | None]
    entry: EntrySubject | None = None
    citation: CitationSubject | None = None
    group: GroupSubject | None = None


def _entry_subject(e: EntrySubject, ctx: CtxFacts) -> _Subject:
    f = e.facts
    return _Subject(
        scope="entry",
        check_input=CheckInput(scope="entry", entry=f, evidence=dict(e.evidence), ctx=ctx),
        formats=(SOURCE_FORMAT[f.source_format],),
        record_id=e.record_id,
        record_ids=(e.record_id,),
        key=f.key or e.label,
        location=e.location,
        names={
            "key": f.key or e.label or e.display,
            "type": f.type,
            "provider": e.best_provider,
            "verdict": f.verdict.value if f.verdict is not None else None,
            "style": ctx.style,
            "backend": ctx.backend,
        },
        entry=e,
    )


def _citation_subject(c: CitationSubject, ctx: CtxFacts, doc: DocumentFacts) -> _Subject:
    f = c.facts
    return _Subject(
        scope="citation",
        check_input=CheckInput(scope="citation", citation=f, ctx=ctx, document=doc),
        formats=(CITATION_FORMAT[f.via],),
        record_id=c.record_ids[0] if c.record_ids else None,
        record_ids=c.record_ids,
        key=(f.keys[0] if f.keys else (f.labels[0] if f.labels else None)),
        location=c.location,
        names={
            "keys": ", ".join(f.keys) if f.keys else None,
            "labels": ", ".join(f.labels) if f.labels else None,
            "page": str(f.page) if f.page is not None else None,
            "style": ctx.style,
            "backend": ctx.backend,
        },
        citation=c,
    )


def _run_formats(ctx: CtxFacts) -> tuple[str, ...]:
    """The rule formats of the run's inputs (``applicable_formats`` vocabulary)."""
    return tuple(_RULE_FORMAT_OF_INPUT.get(f, f) for f in ctx.input_formats)


def _group_subject(g: GroupSubject, ctx: CtxFacts) -> _Subject:
    f = g.facts
    return _Subject(
        scope="group",
        check_input=CheckInput(scope="group", group=f, ctx=ctx),
        formats=_run_formats(ctx),
        record_id=None,
        record_ids=g.record_ids,
        key=f.canonical_key,
        location=g.location,
        names={
            "keys": ", ".join(f.keys) if f.keys else None,
            "canonical": f.canonical_key,
            "count": str(f.size),
            "style": ctx.style,
            "backend": ctx.backend,
        },
        group=g,
    )


def _document_subject(doc: DocumentFacts, ctx: CtxFacts) -> _Subject:
    return _Subject(
        scope="document",
        check_input=CheckInput(scope="document", document=doc, ctx=ctx),
        formats=_run_formats(ctx),
        record_id=None,
        record_ids=(),
        key=None,
        location=None,
        names={"style": ctx.style, "backend": ctx.backend},
    )


# --------------------------------------------------------------------------- one rule
class _RuleRunner:
    """Evaluates one rule on subjects and builds its issues."""

    def __init__(self, rule: Rule, severity: Severity, evaluator: Evaluator) -> None:
        self.rule = rule
        self.severity = severity
        self.evaluator = evaluator
        self.label = f"{rule.id}@{rule.version}"
        self.counts = _Counts()
        self.context_ordinals: dict[tuple[str, str], int] = {}
        self.reads_verdict = _rule_reads(rule, _VERDICT_REFS)

    def run(self, s: _Subject) -> list[Suppressible]:
        rule = self.rule
        if not _formats_pass(rule, s.formats) or not _style_pass(rule, s.check_input.ctx):
            return []
        self.counts.evaluated += 1
        trace: list[TraceStep] = []
        if rule.preconditions is not None:
            pre_ev = Evaluation(phase="precondition", rule_label=self.label)
            pre = self.evaluator.evaluate(rule.preconditions, s.check_input, pre_ev)
            trace.extend(pre_ev.trace)
            if pre is not True:
                self.counts.not_applicable += 1
                return []
        providers: list[str] = []
        if rule.required_evidence:
            evidence = s.check_input.evidence or {}
            met_all = True
            for req in rule.required_evidence:
                met, prov = requirement_met(req, evidence)
                met_all = met_all and met
                providers.extend(prov)
                trace.append(
                    TraceStep(
                        step="required_evidence",
                        rule=self.label,
                        result=tri(met),
                        detail=f"source={req.source} fields=[{', '.join(req.fields)}] "
                        f"min_sources={req.min_sources} satisfied_by=[{', '.join(prov)}]",
                    )
                )
            if not met_all:
                self.counts.not_evaluable += 1
                return []
        ev = Evaluation(phase="condition", rule_label=self.label)
        value = self.evaluator.evaluate(rule.conditions, s.check_input, ev)
        trace.extend(ev.trace)
        if value is None:
            self.counts.unknown += 1
            return []
        if value is False:
            self.counts.passed += 1
            return []
        self.counts.findings += 1
        return self._issues(s, ev, tuple(trace), providers)

    def _issues(
        self, s: _Subject, ev: Evaluation, trace: tuple[TraceStep, ...], providers: list[str]
    ) -> list[Suppressible]:
        rule = self.rule
        check_expected: str | None = None
        check_args: dict[str, str] = {}
        subs: dict[str, SubFinding] = {}
        for rec in ev.checks:
            outcome = rec.outcome
            if check_expected is None and outcome.expected is not None:
                check_expected = outcome.expected
            for k, v in outcome.message_args.items():
                check_args.setdefault(k, v)
            for sub in outcome.findings:
                subs.setdefault(sub.discriminator, sub)
        findings: list[SubFinding | None] = list(subs.values()) or [None]

        from_value: str | None = None
        refs: list[EvidenceRef] = []
        if s.entry is not None:
            pol = rule.correction_policy
            if pol.from_ref is not None:
                from_value = _str(resolve(s.check_input, pol.from_ref))
                parts = pol.from_ref.split(".")
                if len(parts) > 1:
                    refs.extend(s.entry.evidence_refs.get(parts[1], ()))
            for p in providers:
                refs.extend(s.entry.evidence_refs.get(p, ()))
            if self.reads_verdict:
                refs.extend(s.entry.verification_refs)
        evidence = _sorted_refs(refs)

        out: list[Suppressible] = []
        for sf in findings:
            out.append(
                Suppressible(
                    issue=self._issue(s, sf, check_expected, check_args, from_value, evidence, trace),
                    scope=s.scope,
                    record_ids=s.record_ids,
                )
            )
        return out

    def _issue(
        self,
        s: _Subject,
        sf: SubFinding | None,
        check_expected: str | None,
        check_args: Mapping[str, str],
        from_value: str | None,
        evidence: tuple[EvidenceRef, ...],
        trace: tuple[TraceStep, ...],
    ) -> Issue:
        rule = self.rule
        fld = (sf.field if sf is not None and sf.field is not None else None) or rule.field
        if s.scope == "document":
            fld = sf.field if sf is not None else None
        original = sf.original if sf is not None and sf.original is not None else None
        if original is None and s.entry is not None and fld is not None:
            facts = s.entry.facts
            if fld == "@type":
                original = facts.original_type
            elif fld in facts.fields:
                original = facts.fields[fld].raw
        expected = (sf.expected if sf is not None else None) or check_expected or from_value
        sub_disc = sf.discriminator if sf is not None else ""

        if s.scope == "entry":
            assert s.entry is not None
            logical_key: str | None = s.entry.facts.logical_key
            discriminator = sub_disc
        elif s.scope == "citation":
            assert s.citation is not None
            c = s.citation
            if c.logical_keys:
                logical_key = "cite:" + c.logical_keys[0]
            else:
                first = (c.facts.keys or c.facts.labels or ("",))[0]
                logical_key = "cite:" + " ".join(first.split()).casefold()
            ctx_hash = _h16(" ".join(c.citing_context.split()))
            slot = (logical_key, ctx_hash + "/" + sub_disc)
            n = self.context_ordinals.get(slot, 0)
            self.context_ordinals[slot] = n + 1
            discriminator = f"{ctx_hash}#{n}" + (f"/{sub_disc}" if sub_disc else "")
        elif s.scope == "group":
            assert s.group is not None
            logical_key = "group:" + ",".join(sorted(s.group.member_logical_keys))
            discriminator = sub_disc
            fld = None if sf is None or sf.field is None else sf.field
        else:
            logical_key = None
            discriminator = sub_disc

        shown = original
        if shown is None and s.entry is not None and fld is not None and fld in s.entry.facts.fields:
            # an extracted record has no source text for the field: messages show its value
            shown = s.entry.facts.fields[fld].value
        names: dict[str, str | None] = dict(s.names)
        names.update({"field": fld, "original": shown, "expected": expected})
        names.update(check_args)
        if sf is not None:
            names.update(sf.message_args)
        location = sf.location if sf is not None and sf.location is not None else s.location
        return Issue(
            rule_id=rule.id,
            rule_version=rule.version,
            severity=self.severity,
            category=rule.category,
            message=_render(rule.message, names),
            logical_key=logical_key,
            discriminator=discriminator,
            record_id=None if sf is not None and sf.key is not None else s.record_id,
            key=sf.key if sf is not None and sf.key is not None else s.key,
            field=fld,
            location=location,
            original=original,
            expected=expected,
            evidence=evidence,
            correction_policy=rule.correction_policy.mode,
            fingerprints=fingerprints(rule.id, logical_key, fld, discriminator, original),
            trace=trace,
        )


def _evaluate(
    enabled: Sequence[tuple[Rule, Severity]],
    evaluator: Evaluator,
    subjects: Mapping[str, Sequence[_Subject]],
) -> tuple[list[Suppressible], list[RuleApplicability]]:
    found: list[Suppressible] = []
    counts: list[RuleApplicability] = []
    for rule, sev in enabled:
        runner = _RuleRunner(rule, sev, evaluator)
        for s in subjects.get(rule.scope, ()):
            found.extend(runner.run(s))
        counts.append(runner.counts.to_model(rule.id))
    return found, counts


def _merge_findings(*sources: Mapping[str, Sequence[SubFinding]]) -> dict[str, tuple[SubFinding, ...]]:
    merged: dict[str, dict[str, SubFinding]] = {}
    for src in sources:
        for code, items in src.items():
            bucket = merged.setdefault(code, {})
            for sf in items:
                bucket.setdefault(sf.discriminator, sf)
    return {
        code: tuple(bucket[d] for d in sorted(bucket)) for code, bucket in sorted(merged.items()) if bucket
    }


# --------------------------------------------------------------------------- entry point
def run_rules(
    rules: Sequence[Rule],
    registry: CheckRegistry,
    inp: EngineInput,
    *,
    as_of_date: str,
    config: RulesConfig | None = None,
    directives: Iterable[SuppressionDirective] = (),
    suppression_records: Iterable[SuppressionRecord] = (),
    compute_suppressions: bool = True,
    baseline: Sequence[BaselineEntry] | None = None,
    retired_ids: Iterable[str] = (),
) -> EngineResult:
    """Run every rule over ``inp``; see the module docstring for the order of work.

    ``rules`` are all loaded rules (deprecated ones included, so references to them
    resolve). ``baseline`` is ``None`` when no baseline is used (then no issue carries a
    ``baseline_state``); with ``compute_suppressions`` every issue carries ``suppressions``.
    """
    cfg = config if config is not None else RulesConfig()
    retired = tuple(sorted(set(retired_ids)))
    validate_rule_set(rules, registry)
    eff = effective_rules(rules, cfg, retired_ids=retired)
    by_id = {r.id: r for r in rules}
    evaluator = Evaluator(registry)
    ctx = inp.ctx

    subjects: dict[str, list[_Subject]] = {
        "entry": [_entry_subject(e, ctx) for e in inp.entries],
        "citation": [_citation_subject(c, ctx, inp.document) for c in inp.citations],
        "group": [_group_subject(g, ctx) for g in inp.groups],
        "document": [_document_subject(inp.document, ctx)],
    }
    main = [(r, s) for r, s in eff.enabled if r.category is not RuleCategory.ENGINE]
    final = [(r, s) for r, s in eff.enabled if r.category is RuleCategory.ENGINE]
    found, counts = _evaluate(main, evaluator, subjects)

    record_keys = {e.record_id: (e.facts.logical_key, e.facts.key or e.label) for e in inp.entries}
    issues: list[Issue]
    supp_findings: dict[str, tuple[SubFinding, ...]] = {}
    deprecated: list[SubFinding] = list(eff.deprecated_refs)
    if compute_suppressions:
        outcome = apply_suppressions(
            found,
            directives=directives,
            records=suppression_records,
            as_of_date=as_of_date,
            rules=by_id,
            record_keys=record_keys,
            retired_ids=retired,
        )
        issues = list(outcome.issues)
        supp_findings = outcome.stage_findings
        deprecated.extend(outcome.deprecated_refs)
    else:
        issues = [f.issue for f in found]
    for entry in baseline or ():
        rule = by_id.get(entry.rule_id)
        if entry.rule_id in retired or (rule is not None and rule.deprecated):
            deprecated.append(deprecation_finding("baseline", entry.rule_id, rule))

    engine_findings = _merge_findings(supp_findings, {"engine.deprecated_rule": deprecated})
    doc = inp.document.model_copy(
        update={"stage_findings": _merge_findings(inp.document.stage_findings, engine_findings)}
    )
    final_found, final_counts = _evaluate(final, evaluator, {"document": [_document_subject(doc, ctx)]})
    for f in final_found:
        issues.append(f.issue.model_copy(update={"suppressions": ()}) if compute_suppressions else f.issue)

    regressions: tuple[Regression, ...] = ()
    if baseline is not None:
        b = apply_baseline(issues, baseline, rules=by_id, suppressions_computed=compute_suppressions)
        issues = [*b.issues, *b.absent]
        regressions = b.regressions

    unique: dict[tuple[str, str, str], Issue] = {}
    for i in issues:
        unique.setdefault((i.rule_id, i.fingerprints.identity, i.fingerprints.value), i)
    ordered = tuple(sorted(unique.values(), key=issue_sort_key))
    applicability = tuple(sorted([*counts, *final_counts], key=lambda a: a.rule_id))
    return EngineResult(
        issues=ordered,
        applicability=applicability,
        descriptors=eff.descriptors,
        regressions=regressions,
        engine_findings=engine_findings,
        severities={r.id: s for r, s in eff.enabled},
    )
