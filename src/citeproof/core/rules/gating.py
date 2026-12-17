"""Severity overrides, disabled rules and the CI gate (RULE_SPECIFICATION.md section 8; no I/O).

* :func:`effective_rules` applies ``rules.severity_overrides`` and ``rules.disabled`` to the
  loaded rule set. An override or disable of an unknown id is a configuration error (exit
  2); one of a deprecated or retired id is reported as an ``engine.deprecated_rule``
  stage finding (CP-ENG-006) naming the replacement.
* :func:`evaluate_gate` decides the exit status: a result *counts* when it is not
  suppressed and (with a baseline) its state is ``new``; the gate fails (exit 1,
  ``gate.failed``) when a counting result has an effective severity rank >= ``fail_on``
  (``off`` disables this part), or, with ``fail_on_regression``, when an ``updated`` result
  rose in severity compared with its baseline entry.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from citeproof.config.models import RulesConfig
from citeproof.errors import ConfigError, GateFailed
from citeproof.model.enums import BaselineState, Severity, SuppressionStatus
from citeproof.model.issue import Issue
from citeproof.model.rules import Deprecation, Rule, RuleDescriptor
from citeproof.model.rules_context import SubFinding

__all__ = [
    "EffectiveRules",
    "GateDecision",
    "Regression",
    "deprecation_finding",
    "effective_rules",
    "enforce_gate",
    "evaluate_gate",
    "is_suppressed",
]


@dataclass(frozen=True, slots=True, order=True)
class Regression:
    """An ``updated`` result whose effective severity is higher than its baseline entry's."""

    rule_id: str
    identity: str
    baseline_severity: Severity
    severity: Severity


@dataclass(frozen=True, slots=True)
class EffectiveRules:
    """The run's rule configuration after overrides.

    ``enabled`` holds ``(rule, effective severity)`` pairs sorted by rule id: severity not
    ``off``, not disabled, not deprecated. ``descriptors`` covers EVERY loaded rule (for
    ``Report.rules``), deprecated ones included.
    """

    enabled: tuple[tuple[Rule, Severity], ...]
    descriptors: tuple[RuleDescriptor, ...]
    deprecated_refs: tuple[SubFinding, ...]


def deprecation_finding(source: str, rule_id: str, rule: Rule | None) -> SubFinding:
    """``engine.deprecated_rule`` sub-finding for a reference to a deprecated/retired id."""
    if rule is not None and isinstance(rule.deprecated, Deprecation) and rule.deprecated.replaced_by:
        replacement = "replaced by " + ", ".join(rule.deprecated.replaced_by)
    elif rule is not None:
        replacement = "no replacement"
    else:
        replacement = "retired"
    return SubFinding(
        discriminator=f"{source}:{rule_id}",
        message_args={"detail": f"{rule_id} in {source} is deprecated ({replacement})"},
    )


def effective_rules(
    rules: Sequence[Rule], config: RulesConfig, *, retired_ids: Iterable[str] = ()
) -> EffectiveRules:
    by_id = {r.id: r for r in rules}
    retired = set(retired_ids)
    refs: list[SubFinding] = []
    for source, ids in (
        ("config.severity_overrides", sorted(config.severity_overrides)),
        ("config.disabled", sorted(set(config.disabled))),
    ):
        unknown = [i for i in ids if i not in by_id and i not in retired]
        if unknown:
            raise ConfigError(
                f"rules.{source.split('.', 1)[1]} names unknown rule id(s): {', '.join(unknown)}"
            )
        for rid in ids:
            rule = by_id.get(rid)
            if rule is None or rule.deprecated:
                refs.append(deprecation_finding(source, rid, rule))
    disabled = set(config.disabled)
    enabled: list[tuple[Rule, Severity]] = []
    descriptors: list[RuleDescriptor] = []
    for rule in sorted(rules, key=lambda r: r.id):
        sev = config.severity_overrides.get(rule.id, rule.severity)
        descriptors.append(rule.descriptor(sev))
        if sev is Severity.OFF or rule.id in disabled or rule.deprecated:
            continue
        enabled.append((rule, sev))
    refs.sort(key=lambda s: s.discriminator)
    return EffectiveRules(enabled=tuple(enabled), descriptors=tuple(descriptors), deprecated_refs=tuple(refs))


def is_suppressed(issue: Issue) -> bool:
    """True if an ACCEPTED suppression is attached (underReview/rejected do not suppress)."""
    return any(s.status is SuppressionStatus.ACCEPTED for s in issue.suppressions or ())


@dataclass(frozen=True, slots=True)
class GateDecision:
    failed: bool
    exit_code: int
    counted: int
    failing: tuple[str, ...]
    regressions: tuple[Regression, ...]

    def summary(self) -> str:
        if not self.failed:
            return "gate passed"
        parts = []
        if self.failing:
            parts.append(f"{len(self.failing)} result(s) at or above the threshold")
        if self.regressions:
            parts.append(f"{len(self.regressions)} regression(s)")
        return "gate failed: " + ", ".join(parts)


def evaluate_gate(
    issues: Sequence[Issue],
    *,
    fail_on: Severity = Severity.ERROR,
    fail_on_regression: bool = True,
    regressions: Sequence[Regression] = (),
    severities: Mapping[str, Severity] | None = None,
) -> GateDecision:
    """Gate decision for a run's issues (``severities`` optionally maps rule id -> effective)."""
    counted: list[Issue] = []
    for issue in issues:
        if issue.baseline_state is BaselineState.ABSENT or issue.severity is Severity.OFF:
            continue
        if is_suppressed(issue):
            continue
        if issue.baseline_state is not None and issue.baseline_state is not BaselineState.NEW:
            continue
        counted.append(issue)
    failing: list[str] = []
    if fail_on is not Severity.OFF:
        for issue in counted:
            sev = (severities or {}).get(issue.rule_id, issue.severity)
            if sev.rank >= fail_on.rank:
                failing.append(f"{issue.rule_id}:{issue.fingerprints.identity}")
    regs = tuple(sorted(regressions)) if fail_on_regression else ()
    failed = bool(failing) or bool(regs)
    return GateDecision(
        failed=failed,
        exit_code=GateFailed.exit_code if failed else 0,
        counted=len(counted),
        failing=tuple(sorted(failing)),
        regressions=regs,
    )


def enforce_gate(decision: GateDecision) -> None:
    """Raise :class:`~citeproof.errors.GateFailed` (exit 1) when the gate failed."""
    if decision.failed:
        raise GateFailed(decision.summary())
