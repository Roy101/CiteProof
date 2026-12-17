"""Baselines: new/unchanged/updated/absent states and regressions (RULE_SPECIFICATION.md section 12).

File format (canonical JSON, no timestamps)::

    {"citeproofBaseline": 1, "tool": <version>, "rules_sha256": <hex>,
     "results": [BaselineEntry...]}   # sorted by (rule_id, identity, value)

Only unsuppressed issues with a severity above ``off`` are written. Matching, per current
issue: ``unchanged`` if a baseline entry has the same value fingerprint, else ``updated``
if one has the same identity fingerprint, else ``new``. Exact (value) matches are made
first, so an ``updated`` match never takes an entry another issue matches exactly.
Baseline entries matched by nothing become ``absent`` results (severity ``off``, SARIF
``kind: pass``). For a rule that replaces deprecated rules, identities are also computed
with each deprecated id, so a deprecation never turns baselined findings into ``new``
ones. A regression is an ``updated`` result whose severity rose.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from pydantic import ValidationError

from citeproof.core.rules.fingerprints import identity_fingerprint, value_fingerprint
from citeproof.core.rules.gating import Regression, is_suppressed
from citeproof.errors import ConfigError
from citeproof.model.base import canonical_dumps
from citeproof.model.enums import BaselineState, RuleCategory, Severity
from citeproof.model.issue import BaselineEntry, Issue
from citeproof.model.rules import CATEGORY_AREA, Deprecation, Rule

__all__ = [
    "BASELINE_FORMAT",
    "BaselineFile",
    "BaselineOutcome",
    "apply_baseline",
    "baseline_entries",
    "dump_baseline",
    "parse_baseline",
]

BASELINE_FORMAT: Final[int] = 1
_AREA_CATEGORY: Final[dict[str, RuleCategory]] = {v: k for k, v in CATEGORY_AREA.items()}
ABSENT_MESSAGE: Final[str] = "Previously reported finding is no longer present."


@dataclass(frozen=True, slots=True)
class BaselineFile:
    tool: str
    rules_sha256: str | None
    entries: tuple[BaselineEntry, ...]


@dataclass(frozen=True, slots=True)
class BaselineOutcome:
    issues: tuple[Issue, ...]  # input order, baseline_state set
    absent: tuple[Issue, ...]  # one per unmatched baseline entry
    regressions: tuple[Regression, ...]


def _entry_key(e: BaselineEntry) -> tuple[str, str, str]:
    return (e.rule_id, e.fingerprints.identity, e.fingerprints.value)


def baseline_entries(issues: Iterable[Issue]) -> tuple[BaselineEntry, ...]:
    """Entries for every unsuppressed issue with severity above ``off`` (absent results excluded)."""
    out: dict[tuple[str, str, str], BaselineEntry] = {}
    for i in issues:
        if i.severity is Severity.OFF or i.baseline_state is BaselineState.ABSENT or is_suppressed(i):
            continue
        e = BaselineEntry(
            rule_id=i.rule_id, key=i.key, field=i.field, severity=i.severity, fingerprints=i.fingerprints
        )
        out.setdefault(_entry_key(e), e)
    return tuple(out[k] for k in sorted(out))


def dump_baseline(issues: Iterable[Issue], *, tool: str, rules_sha256: str | None) -> bytes:
    entries = baseline_entries(issues)
    payload = {
        "citeproofBaseline": BASELINE_FORMAT,
        "tool": tool,
        "rules_sha256": rules_sha256,
        "results": [e.model_dump(mode="json", by_alias=True) for e in entries],
    }
    return canonical_dumps(payload)


def parse_baseline(data: bytes | str, source: str = "baseline") -> BaselineFile:
    """Parse a baseline file; malformed content is a configuration error (exit 2)."""
    try:
        doc: Any = json.loads(data)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ConfigError(f"{source}: not valid JSON ({type(exc).__name__})") from None
    if not isinstance(doc, dict) or doc.get("citeproofBaseline") != BASELINE_FORMAT:
        raise ConfigError(
            f"{source}: not a CiteProof baseline (citeproofBaseline: {BASELINE_FORMAT} expected)"
        )
    results = doc.get("results")
    if not isinstance(results, list):
        raise ConfigError(f"{source}: 'results' must be a list")
    entries: list[BaselineEntry] = []
    for i, item in enumerate(results):
        try:
            entries.append(BaselineEntry.model_validate(item))
        except ValidationError as exc:
            msg = "; ".join(f"{'/'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
            raise ConfigError(f"{source}: results/{i}: {msg}") from None
    tool = doc.get("tool")
    rules_sha = doc.get("rules_sha256")
    return BaselineFile(
        tool=str(tool) if tool is not None else "",
        rules_sha256=str(rules_sha) if rules_sha is not None else None,
        entries=tuple(sorted(entries, key=_entry_key)),
    )


def _deprecated_for(rules: Mapping[str, Rule]) -> dict[str, tuple[str, ...]]:
    """replacing rule id -> deprecated ids it replaces (sorted)."""
    out: dict[str, list[str]] = {}
    for r in rules.values():
        if isinstance(r.deprecated, Deprecation):
            for rep in r.deprecated.replaced_by:
                out.setdefault(rep, []).append(r.id)
    return {k: tuple(sorted(v)) for k, v in out.items()}


def _candidates(issue: Issue, deprecated_for: Mapping[str, tuple[str, ...]]) -> list[tuple[str, str]]:
    """(identity, value) pairs under the issue's own id and every id it replaces."""
    out = [(issue.fingerprints.identity, issue.fingerprints.value)]
    for dep in deprecated_for.get(issue.rule_id, ()):
        ident = identity_fingerprint(dep, issue.logical_key, issue.field, issue.discriminator)
        out.append((ident, value_fingerprint(ident, issue.original)))
    return out


def _absent_issue(e: BaselineEntry, rules: Mapping[str, Rule], suppressions_computed: bool) -> Issue:
    rule = rules.get(e.rule_id)
    if rule is not None:
        category, version = rule.category, rule.version
    else:
        parts = e.rule_id.split("-")
        category = _AREA_CATEGORY.get(parts[1] if len(parts) == 3 else "", RuleCategory.ENGINE)
        version = "0.0.0"
    return Issue(
        rule_id=e.rule_id,
        rule_version=version,
        severity=Severity.OFF,
        category=category,
        message=ABSENT_MESSAGE,
        key=e.key,
        field=e.field,
        fingerprints=e.fingerprints,
        baseline_state=BaselineState.ABSENT,
        suppressions=() if suppressions_computed else None,
    )


def apply_baseline(
    issues: Sequence[Issue],
    entries: Iterable[BaselineEntry],
    *,
    rules: Mapping[str, Rule],
    suppressions_computed: bool = True,
) -> BaselineOutcome:
    """Set ``baseline_state`` on every issue, produce absent results and regressions."""
    base = sorted(entries, key=_entry_key)
    by_value: dict[str, list[int]] = {}
    by_identity: dict[str, list[int]] = {}
    for idx, e in enumerate(base):
        by_value.setdefault(e.fingerprints.value, []).append(idx)
        by_identity.setdefault(e.fingerprints.identity, []).append(idx)
    used: set[int] = set()
    dep_for = _deprecated_for(rules)
    cands = [_candidates(i, dep_for) for i in issues]
    states: list[BaselineState | None] = [None] * len(issues)
    matched_entry: list[int | None] = [None] * len(issues)

    def take(index: dict[str, list[int]], fp: str) -> int | None:
        for idx in index.get(fp, ()):
            if idx not in used:
                return idx
        return None

    for n, cand in enumerate(cands):  # pass 1: exact value matches
        for _ident, value in cand:
            hit = take(by_value, value)
            if hit is not None:
                used.add(hit)
                states[n] = BaselineState.UNCHANGED
                matched_entry[n] = hit
                break
    for n, cand in enumerate(cands):  # pass 2: identity matches
        if states[n] is not None:
            continue
        for ident, _value in cand:
            hit = take(by_identity, ident)
            if hit is not None:
                used.add(hit)
                states[n] = BaselineState.UPDATED
                matched_entry[n] = hit
                break
        if states[n] is None:
            states[n] = BaselineState.NEW

    out: list[Issue] = []
    regressions: list[Regression] = []
    for n, issue in enumerate(issues):
        state = states[n]
        out.append(issue.model_copy(update={"baseline_state": state}))
        m = matched_entry[n]
        if state is BaselineState.UPDATED and m is not None and issue.severity.rank > base[m].severity.rank:
            regressions.append(
                Regression(
                    rule_id=issue.rule_id,
                    identity=issue.fingerprints.identity,
                    baseline_severity=base[m].severity,
                    severity=issue.severity,
                )
            )
    absent = tuple(
        _absent_issue(base[i], rules, suppressions_computed) for i in range(len(base)) if i not in used
    )
    return BaselineOutcome(issues=tuple(out), absent=absent, regressions=tuple(sorted(regressions)))
