"""Inline and external suppressions (RULE_SPECIFICATION.md section 11; ARCHITECTURE.md section 22).

* **Inline directives** (``citeproof-disable-next-entry RULE[,RULE] -- justification``,
  read into ``BibFile.directives``) suppress entry-scope issues of the directive's target
  record and citation-scope issues of citations resolving to it, for the listed rule ids
  only (SARIF ``kind: inSource``). A directive without a justification is ignored and
  reported (``engine.suppression_unjustified``, CP-ENG-001); one that suppresses nothing or
  has no following entry is reported as unused (``engine.suppression_unused``, CP-ENG-002).
* **External records** (``SuppressionRecord``) match on rule id and identity fingerprint
  (and the value fingerprint when set). An ``accepted`` record suppresses only while
  ``active_on(as_of_date)``; expired records are reported (``engine.suppression_expired``,
  CP-ENG-005) and not applied; ``underReview``/``rejected`` records are attached with their
  status but do not suppress. Records that match nothing are reported as unused.
* Engine-category issues are never suppressed. Deprecated rule ids in directives or records
  produce ``engine.deprecated_rule`` (CP-ENG-006) and are applied to the replacing rules
  (the identity is recomputed with the deprecated id, RULE_SPECIFICATION.md section 12).
* When suppressions are computed, every issue carries a (possibly empty) ``suppressions``
  tuple (SARIF all-or-none).

Also: the pure text codec of the external suppressions file (``.citeproof/suppressions.yaml``).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError
from ruamel.yaml import YAML
from ruamel.yaml.error import MarkedYAMLError

from citeproof.core.rules.fingerprints import identity_fingerprint, value_fingerprint
from citeproof.core.rules.gating import deprecation_finding
from citeproof.core.rules.loader import yaml_anchor_position, yaml_depth_position
from citeproof.errors import ConfigError
from citeproof.model.base import canonical_dumps
from citeproof.model.bibfile import SuppressionDirective
from citeproof.model.enums import RuleCategory, SuppressionKind, SuppressionStatus
from citeproof.model.issue import Issue, Suppression, SuppressionRecord
from citeproof.model.rules import Deprecation, Rule
from citeproof.model.rules_context import SubFinding

__all__ = [
    "Suppressible",
    "SuppressionOutcome",
    "apply_suppressions",
    "dump_suppression_records",
    "parse_suppression_records",
    "suppression_sort_key",
]


@dataclass(frozen=True, slots=True)
class Suppressible:
    """An issue plus what inline directives need: its scope and the records it concerns."""

    issue: Issue
    scope: str
    record_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SuppressionOutcome:
    issues: tuple[Issue, ...]  # same order as the input, ``suppressions`` set on every issue
    stage_findings: dict[str, tuple[SubFinding, ...]]  # engine.suppression_* codes
    deprecated_refs: tuple[SubFinding, ...]  # engine.deprecated_rule items


def suppression_sort_key(s: Suppression) -> tuple[str, str, str, str, int]:
    loc = s.location
    return (
        s.kind.value,
        s.status.value,
        s.justification,
        (loc.path or "") if loc else "",
        (loc.line or 0) if loc else 0,
    )


def _targets(rule_id: str, rules: Mapping[str, Rule]) -> tuple[tuple[str, str | None], ...]:
    """(rule id the issues carry, deprecated id to recompute identities with or None)."""
    rule = rules.get(rule_id)
    if rule is not None and isinstance(rule.deprecated, Deprecation):
        return tuple((r, rule_id) for r in rule.deprecated.replaced_by)
    return ((rule_id, None),)


def _identity_as(issue: Issue, rule_id: str | None) -> tuple[str, str]:
    """(identity, value) fingerprints of ``issue`` as if produced by ``rule_id``."""
    if rule_id is None:
        return issue.fingerprints.identity, issue.fingerprints.value
    ident = identity_fingerprint(rule_id, issue.logical_key, issue.field, issue.discriminator)
    return ident, value_fingerprint(ident, issue.original)


def _directive_label(
    d: SuppressionDirective, targets: Mapping[str, tuple[str, str | None]]
) -> tuple[str, str]:
    ids = ",".join(sorted(d.rule_ids))
    target = targets.get(d.target_record_id or "")
    lk = target[0] if target else "<none>"
    where = f"before entry '{target[1]}'" if target and target[1] else "with no following entry"
    return f"directive:{ids}:{lk}", f"directive for {ids} {where}"


def _unique(findings: list[SubFinding]) -> tuple[SubFinding, ...]:
    """Sort by discriminator; repeated discriminators get ``#n`` (content ordinal)."""
    findings.sort(key=lambda s: (s.discriminator, canonical_dumps(s.model_dump(mode="json"))))
    seen: dict[str, int] = {}
    out: list[SubFinding] = []
    for sf in findings:
        n = seen.get(sf.discriminator, 0)
        seen[sf.discriminator] = n + 1
        out.append(sf if n == 0 else sf.model_copy(update={"discriminator": f"{sf.discriminator}#{n}"}))
    return tuple(out)


def apply_suppressions(
    items: Sequence[Suppressible],
    *,
    directives: Iterable[SuppressionDirective] = (),
    records: Iterable[SuppressionRecord] = (),
    as_of_date: str,
    rules: Mapping[str, Rule],
    record_keys: Mapping[str, tuple[str, str | None]] | None = None,
    retired_ids: Iterable[str] = (),
) -> SuppressionOutcome:
    """Attach suppressions to ``items`` and compute the suppression stage findings.

    ``record_keys`` maps record_id -> (logical key, citation key or label) and is used for
    content-based discriminators and messages of directive findings.
    """
    keys = dict(record_keys or {})
    retired = set(retired_ids)
    attached: list[list[Suppression]] = [[] for _ in items]
    unjustified: list[SubFinding] = []
    unused: list[SubFinding] = []
    expired: list[SubFinding] = []
    deprecated: list[SubFinding] = []

    for d in directives:
        disc, detail = _directive_label(d, keys)
        for rid in sorted(set(d.rule_ids)):
            rule = rules.get(rid)
            if rid in retired or (rule is not None and rule.deprecated):
                deprecated.append(deprecation_finding("directive", rid, rule))
        if d.justification is None or not d.justification.strip():
            unjustified.append(
                SubFinding(discriminator=disc, location=d.location, message_args={"detail": detail})
            )
            continue
        hits = 0
        if d.target_record_id is not None:
            sup = Suppression(
                kind=SuppressionKind.IN_SOURCE, justification=d.justification.strip(), location=d.location
            )
            for rid in sorted(set(d.rule_ids)):
                for target_rule, _dep in _targets(rid, rules):
                    for i, it in enumerate(items):
                        iss = it.issue
                        if iss.rule_id != target_rule or iss.category is RuleCategory.ENGINE:
                            continue
                        if it.scope not in ("entry", "citation") or d.target_record_id not in it.record_ids:
                            continue
                        attached[i].append(sup)
                        hits += 1
        if hits == 0:
            unknown = [r for r in sorted(set(d.rule_ids)) if r not in rules and r not in retired]
            extra = f" (unknown rule id {', '.join(unknown)})" if unknown else ""
            unused.append(
                SubFinding(discriminator=disc, location=d.location, message_args={"detail": detail + extra})
            )

    for rec in records:
        disc = f"record:{rec.rule_id}:{rec.identity}" + (f":{rec.value}" if rec.value else "")
        rule = rules.get(rec.rule_id)
        if rec.rule_id in retired or (rule is not None and rule.deprecated):
            deprecated.append(deprecation_finding("suppression", rec.rule_id, rule))
        if rec.status is SuppressionStatus.ACCEPTED and not rec.active_on(as_of_date):
            expired.append(
                SubFinding(
                    discriminator=disc,
                    message_args={
                        "detail": f"external suppression of {rec.rule_id} ({rec.identity[:12]}) "
                        f"expired on {rec.expires}"
                    },
                )
            )
            continue
        sup = Suppression(kind=SuppressionKind.EXTERNAL, status=rec.status, justification=rec.justification)
        hits = 0
        for target_rule, dep in _targets(rec.rule_id, rules):
            for i, it in enumerate(items):
                iss = it.issue
                if iss.rule_id != target_rule or iss.category is RuleCategory.ENGINE:
                    continue
                ident, value = _identity_as(iss, dep)
                if ident != rec.identity or (rec.value is not None and value != rec.value):
                    continue
                attached[i].append(sup)
                hits += 1
        if hits == 0:
            unused.append(
                SubFinding(
                    discriminator=disc,
                    message_args={"detail": f"external suppression of {rec.rule_id} ({rec.identity[:12]})"},
                )
            )

    out: list[Issue] = []
    for it, sups in zip(items, attached, strict=True):
        unique = sorted({suppression_sort_key(s): s for s in sups}.items())
        out.append(it.issue.model_copy(update={"suppressions": tuple(s for _, s in unique)}))
    stage: dict[str, tuple[SubFinding, ...]] = {}
    for code, items_ in (
        ("engine.suppression_unjustified", unjustified),
        ("engine.suppression_unused", unused),
        ("engine.suppression_expired", expired),
    ):
        if items_:
            stage[code] = _unique(items_)
    return SuppressionOutcome(issues=tuple(out), stage_findings=stage, deprecated_refs=_unique(deprecated))


# --------------------------------------------------------------------------- file codec
def parse_suppression_records(text: str, source: str = "suppressions.yaml") -> tuple[SuppressionRecord, ...]:
    """Parse the external suppressions file: a YAML list of ``SuppressionRecord`` mappings.

    An empty document means no records. Errors raise :class:`~citeproof.errors.ConfigError`
    with ``file:line:col`` positions; duplicate keys and explicit tags are rejected.
    """
    y = YAML(typ="safe", pure=True)
    y.allow_duplicate_keys = False
    deep = yaml_depth_position(text)
    if deep is not None:
        raise ConfigError(f"{source}:{deep[0]}:{deep[1]}: yaml: too deeply nested")
    try:
        anchor = yaml_anchor_position(text)
        if anchor is not None:
            raise ConfigError(f"{source}:{anchor[0]}:{anchor[1]}: yaml: anchors and aliases are not allowed")
        doc: Any = y.load(text)
    except RecursionError:
        raise ConfigError(f"{source}:1:1: yaml: too deeply nested") from None
    except MarkedYAMLError as exc:
        mark = exc.problem_mark or exc.context_mark
        line, col = (mark.line + 1, mark.column + 1) if mark else (1, 1)
        problem = " ".join(str(exc.problem or exc.context or "invalid YAML").split())
        raise ConfigError(f"{source}:{line}:{col}: yaml: {problem}") from None
    if doc is None:
        return ()
    if isinstance(doc, dict) and set(doc) == {"suppressions"}:
        doc = doc["suppressions"] or []
    if not isinstance(doc, list):
        raise ConfigError(f"{source}: expected a list of suppression records")
    out: list[SuppressionRecord] = []
    for i, item in enumerate(doc):
        if isinstance(item, dict):
            item = {
                k: (v.isoformat() if hasattr(v, "isoformat") and not isinstance(v, str) else v)
                for k, v in item.items()
            }
        try:
            out.append(SuppressionRecord.model_validate(item))
        except ValidationError as exc:
            msg = "; ".join(f"{'/'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
            raise ConfigError(f"{source}: suppressions/{i}: {msg}") from None
    return tuple(sorted(out, key=lambda r: (r.rule_id, r.identity, r.value or "")))


def dump_suppression_records(records: Iterable[SuppressionRecord]) -> str:
    """Deterministic YAML text of ``records`` (sorted by rule id, identity, value)."""
    ordered = sorted(records, key=lambda r: (r.rule_id, r.identity, r.value or ""))
    lines = ["suppressions:"] if ordered else ["suppressions: []"]
    for r in ordered:
        data = r.model_dump(mode="json", exclude_none=True)
        first = True
        for k in sorted(data):
            prefix = "  - " if first else "    "
            first = False
            lines.append(f"{prefix}{k}: {_yaml_scalar(data[k])}")
    return "\n".join(lines) + "\n"


def _yaml_scalar(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    text = str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{text}"'
