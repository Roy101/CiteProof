"""Stage 'rules': ONE rule-engine pass over all scopes (entry, citation, group, document) after every
fact exists; suppressions (inline + external, expiry vs as_of_date) and baseline states applied.

The orchestrator assembles the subjects with :func:`citeproof.core.rules.context.
build_engine_input` (``RulesIn.engine_input``), which also carries the evidence references
behind every provider fact. Without it, the subjects are built from the declared fact tuples
(entries without evidence references). The engine itself is
:func:`citeproof.core.rules.engine.run_rules` over ``ctx.checks``.
"""

from __future__ import annotations

from dataclasses import dataclass

from citeproof.core.rules.engine import CitationSubject, EngineInput, EntrySubject, run_rules
from citeproof.core.rules.gating import Regression
from citeproof.model.bibfile import SuppressionDirective
from citeproof.model.issue import BaselineEntry, Issue, SuppressionRecord
from citeproof.model.metrics import RuleApplicability
from citeproof.model.rules import Rule, RuleDescriptor
from citeproof.model.rules_context import (
    CitationFacts,
    CtxFacts,
    DocumentFacts,
    EntryFacts,
    GroupFacts,
    ProviderFacts,
)
from citeproof.pipeline.context import RunContext

__all__ = ["RulesIn", "RulesOut", "run"]


@dataclass(frozen=True, slots=True)
class RulesIn:
    rules: tuple[Rule, ...]
    ctx: CtxFacts
    entries: tuple[tuple[str, EntryFacts, dict[str, ProviderFacts]], ...]  # (record_id, ...)
    groups: tuple[GroupFacts, ...]
    citations: tuple[tuple[str, CitationFacts], ...]
    document: DocumentFacts
    engine_input: EngineInput | None = None
    directives: tuple[SuppressionDirective, ...] = ()
    suppression_records: tuple[SuppressionRecord, ...] = ()
    baseline: tuple[BaselineEntry, ...] | None = None
    retired_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RulesOut:
    issues: tuple[Issue, ...]
    applicability: tuple[RuleApplicability, ...]
    descriptors: tuple[RuleDescriptor, ...] = ()
    regressions: tuple[Regression, ...] = ()


def _engine_input(inp: RulesIn) -> EngineInput:
    if inp.engine_input is not None:
        return inp.engine_input
    if inp.groups:
        raise ValueError("group subjects need the member keys: pass RulesIn.engine_input")
    return EngineInput(
        ctx=inp.ctx,
        document=inp.document,
        entries=tuple(EntrySubject(record_id=rid, facts=f, evidence=ev) for rid, f, ev in inp.entries),
        citations=tuple(CitationSubject(occurrence_id=oid, facts=f) for oid, f in inp.citations),
    )


def run(ctx: RunContext, inp: RulesIn) -> RulesOut:
    """Contract: pure given ``ctx`` (I/O objects are passed in by the orchestrator)."""
    result = run_rules(
        inp.rules,
        ctx.checks,
        _engine_input(inp),
        as_of_date=ctx.as_of_date,
        config=ctx.config.rules,
        directives=inp.directives,
        suppression_records=inp.suppression_records,
        compute_suppressions=True,
        baseline=inp.baseline,
        retired_ids=inp.retired_ids,
    )
    return RulesOut(
        issues=result.issues,
        applicability=result.applicability,
        descriptors=result.descriptors,
        regressions=result.regressions,
    )
