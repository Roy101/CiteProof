"""Administration services shared by the command line, the REST API and the web UI.

The delivery layers may not import the pure core directly, so everything the administration
commands need from it is offered here, next to the run services of
:mod:`citeproof.pipeline.service_impl`:

* **Rules.** :func:`check_registry` (built-in checks plus ``citeproof.checks`` plugins),
  :func:`rule_catalogue` (every rule the configuration loads, its pack, and its effective
  severity), :func:`validate_rule_texts` (``rules validate``: the exact ``file:line:col``
  messages of the rule loader) and :func:`rule_schema` (the reference path catalogue per scope
  plus the JSON Schema of a rule file).
* **Baselines.** :func:`read_baseline` parses a baseline file, :func:`baseline_from_report`
  produces the canonical baseline of a finished run and :func:`compare_with_baseline` sorts the
  findings of a run into new, unchanged, updated and absent ones.
* **Suppressions.** :func:`read_suppressions` and :func:`dump_suppressions` are the codec of
  the external suppression file (``.citeproof/suppressions.yaml``).
* **Snapshots.** :func:`resolve_snapshot_id` finds a stored snapshot by id or unique prefix.
* **Datasets.** :func:`ltwa_word_count` checks that a downloaded file is the ISSN List of
  Title Word Abbreviations.

Nothing here contacts the network or writes files; callers pass texts and stores in.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from citeproof import __version__
from citeproof.adapters import data as packaged
from citeproof.adapters.storage.evidence_store import EvidenceStore
from citeproof.config.models import CiteProofConfig
from citeproof.core.normalize.venues import parse_ltwa
from citeproof.core.rules.baseline import BaselineFile, apply_baseline, dump_baseline, parse_baseline
from citeproof.core.rules.checks import builtin_registry
from citeproof.core.rules.loader import RuleSource, load_rule_text, load_rules
from citeproof.core.rules.registry import CheckRegistry, CheckSpec
from citeproof.core.rules.suppressions import dump_suppression_records, parse_suppression_records
from citeproof.errors import RuleLoadError, SnapshotError
from citeproof.model.enums import BaselineState, Severity
from citeproof.model.issue import Issue, SuppressionRecord
from citeproof.model.manifest import Report
from citeproof.model.rules import Rule, RuleFileAdapter
from citeproof.model.rules_context import SCOPE_ROOTS, ref_catalogue
from citeproof.pipeline.orchestrator import referenced_checks
from citeproof.plugins import PluginSet

__all__ = [
    "MIN_SNAPSHOT_PREFIX",
    "BaselineComparison",
    "BaselineFile",
    "CatalogueRule",
    "RegressionInfo",
    "RuleCatalogue",
    "RuleFileCheck",
    "baseline_from_report",
    "check_registry",
    "compare_with_baseline",
    "dump_suppressions",
    "ltwa_word_count",
    "read_baseline",
    "read_suppressions",
    "resolve_snapshot_id",
    "rule_catalogue",
    "rule_schema",
    "validate_rule_texts",
]

#: Shortest snapshot id prefix accepted in place of a full id.
MIN_SNAPSHOT_PREFIX: Final = 8
_CHECK_GROUP: Final = "citeproof.checks"


# ----------------------------------------------------------------------------- rules
def check_registry(plugins: PluginSet | None = None) -> CheckRegistry:
    """The built-in named checks plus the checks of ``citeproof.checks`` plugins."""
    extra = [p.obj for p in (plugins or PluginSet()).group(_CHECK_GROUP) if isinstance(p.obj, CheckSpec)]
    return builtin_registry(extra)


@dataclass(frozen=True, slots=True)
class CatalogueRule:
    """One loaded rule with where it comes from and how the configuration treats it."""

    rule: Rule
    pack: str
    builtin: bool
    effective_severity: Severity
    disabled: bool

    @property
    def active(self) -> bool:
        return not self.disabled and self.effective_severity is not Severity.OFF and not self.rule.deprecated


@dataclass(frozen=True, slots=True)
class RuleCatalogue:
    """Every rule the configuration loads (sorted by id), the rules hash, and the built-in packs
    left out because a check they name is not available in this installation."""

    rules: tuple[CatalogueRule, ...]
    rules_hash: str
    unavailable_packs: tuple[tuple[str, tuple[str, ...]], ...]

    def get(self, rule_id: str) -> CatalogueRule | None:
        wanted = rule_id.strip().upper()
        for r in self.rules:
            if r.rule.id.upper() == wanted:
                return r
        return None


def _builtin_sources(
    registry: CheckRegistry,
) -> tuple[list[RuleSource], list[tuple[str, tuple[str, ...]]]]:
    sources: list[RuleSource] = []
    unavailable: list[tuple[str, tuple[str, ...]]] = []
    known = set(registry.names())
    for name, data in packaged.builtin_rule_files():
        text = data.decode("utf-8")
        missing = tuple(n for n in referenced_checks(text) if n not in known)
        if missing:
            unavailable.append((name, missing))
            continue
        sources.append(RuleSource(name=name, text=text, builtin=True))
    return sources, unavailable


def rule_catalogue(
    config: CiteProofConfig, *, project_root: str, plugins: PluginSet | None = None
) -> RuleCatalogue:
    """The rules a run with ``config`` loads: the built-in packs (when ``rules.builtin``) and the
    user packs of ``rules.paths``, validated together exactly as a run validates them."""
    registry = check_registry(plugins)
    sources: list[RuleSource] = []
    unavailable: list[tuple[str, tuple[str, ...]]] = []
    if config.rules.builtin:
        sources, unavailable = _builtin_sources(registry)
    if config.rules.paths:
        for name, data in packaged.user_rule_files(project_root, config.rules.paths):
            sources.append(RuleSource(name=name, text=data.decode("utf-8"), builtin=False))
    rule_set = load_rules(sources, registry)
    pack_of: dict[str, tuple[str, bool]] = {}
    for src in sources:
        for rule in load_rule_text(src.text, src.name, registry, builtin=src.builtin):
            pack_of[rule.id] = (src.name, src.builtin)
    overrides = config.rules.severity_overrides
    disabled = set(config.rules.disabled)
    out = []
    for rule in rule_set.rules:
        pack, builtin = pack_of[rule.id]
        out.append(
            CatalogueRule(
                rule=rule,
                pack=pack,
                builtin=builtin,
                effective_severity=overrides.get(rule.id, rule.severity),
                disabled=rule.id in disabled,
            )
        )
    return RuleCatalogue(
        rules=tuple(out), rules_hash=rule_set.rules_hash, unavailable_packs=tuple(unavailable)
    )


@dataclass(frozen=True, slots=True)
class RuleFileCheck:
    """The outcome of ``rules validate``: the loader's error lines, or the rules per file."""

    errors: tuple[str, ...]
    rule_counts: tuple[tuple[str, int], ...]

    @property
    def ok(self) -> bool:
        return not self.errors


def validate_rule_texts(
    files: Sequence[tuple[str, str]], *, plugins: PluginSet | None = None, with_builtin: bool = True
) -> RuleFileCheck:
    """Validate rule packs given as ``(display name, YAML text)``.

    The packs are loaded together with the built-in packs (``with_builtin``), as a run would
    load them, so clashes with built-in ids and names are found too. Error lines are the rule
    loader's exact ``file:line:col: location: message`` texts.
    """
    registry = check_registry(plugins)
    sources = _builtin_sources(registry)[0] if with_builtin else []
    sources.extend(RuleSource(name=name, text=text, builtin=False) for name, text in files)
    try:
        load_rules(sources, registry)
    except RuleLoadError as exc:
        return RuleFileCheck(errors=tuple(str(exc).splitlines()), rule_counts=())
    counts = tuple((name, len(load_rule_text(text, name, registry))) for name, text in files)
    return RuleFileCheck(errors=(), rule_counts=counts)


def rule_schema() -> dict[str, Any]:
    """``rules schema``: the legal reference paths per scope (``ref_catalogue``) and the JSON
    Schema of a rule file's ``rules`` list."""
    return {
        "ref_catalogue": {scope: list(ref_catalogue(scope)) for scope in sorted(SCOPE_ROOTS)},
        "rule_file_schema": {
            "type": "object",
            "required": ["rules"],
            "additionalProperties": False,
            "properties": {"rules": RuleFileAdapter.json_schema()},
        },
    }


# ----------------------------------------------------------------------------- baselines
def read_baseline(data: bytes | str, source: str = "baseline") -> BaselineFile:
    """Parse a baseline file (a malformed one raises ``ConfigError``, exit code 2)."""
    return parse_baseline(data, source=source)


def baseline_from_report(report: Report) -> bytes:
    """The canonical baseline file of a finished run (every unsuppressed finding above ``off``)."""
    return dump_baseline(report.result.issues, tool=__version__, rules_sha256=report.manifest.rules_hash)


@dataclass(frozen=True, slots=True)
class RegressionInfo:
    """A finding that is still there but became more severe than in the baseline."""

    rule_id: str
    identity: str
    baseline_severity: Severity
    severity: Severity


@dataclass(frozen=True, slots=True)
class BaselineComparison:
    """The findings of a run against a baseline: every current finding with its
    ``baseline_state`` (``new``, ``unchanged`` or ``updated``), one ``absent`` result per
    baseline entry that matched nothing, and the regressions."""

    issues: tuple[Issue, ...]
    absent: tuple[Issue, ...]
    regressions: tuple[RegressionInfo, ...]


def compare_with_baseline(
    issues: Iterable[Issue], baseline: BaselineFile, rules: Iterable[Rule] = ()
) -> BaselineComparison:
    """Match ``issues`` (absent results of an earlier comparison are left out) against
    ``baseline`` exactly as a run does; ``rules`` lets findings of a rule that replaced
    deprecated rules match entries recorded under the old ids."""
    current = [i for i in issues if i.baseline_state is not BaselineState.ABSENT]
    computed = all(i.suppressions is not None for i in current) if current else True
    outcome = apply_baseline(
        current, baseline.entries, rules={r.id: r for r in rules}, suppressions_computed=computed
    )
    return BaselineComparison(
        issues=outcome.issues,
        absent=outcome.absent,
        regressions=tuple(
            RegressionInfo(r.rule_id, r.identity, r.baseline_severity, r.severity)
            for r in outcome.regressions
        ),
    )


# ----------------------------------------------------------------------------- suppressions
def read_suppressions(text: str, source: str = "suppressions.yaml") -> tuple[SuppressionRecord, ...]:
    """Parse the external suppression file (errors name ``file:line:col``)."""
    return parse_suppression_records(text, source=source)


def dump_suppressions(records: Iterable[SuppressionRecord]) -> str:
    """Deterministic YAML text of the external suppression file."""
    return dump_suppression_records(records)


# ----------------------------------------------------------------------------- snapshots
def resolve_snapshot_id(store: EvidenceStore, ref: str) -> str:
    """The id of the stored snapshot named by ``ref`` (a full id or a unique prefix)."""
    wanted = ref.strip().lower()
    if len(wanted) < MIN_SNAPSHOT_PREFIX:
        raise SnapshotError(
            f"snapshot id {ref!r} is too short (give at least {MIN_SNAPSHOT_PREFIX} characters)"
        )
    matches = [s.snapshot_id for s in store.list_snapshots() if s.snapshot_id.startswith(wanted)]
    if not matches:
        raise SnapshotError(f"there is no snapshot {ref} in the user store")
    if len(matches) > 1:
        raise SnapshotError(f"snapshot id prefix {ref} is ambiguous ({len(matches)} snapshots match)")
    return matches[0]


# ----------------------------------------------------------------------------- datasets
def ltwa_word_count(text: str) -> Mapping[str, int]:
    """Counts of whole words, prefixes and suffixes in an LTWA file; an empty table means the
    file is not the List of Title Word Abbreviations."""
    table = parse_ltwa(text)
    return {"words": len(table.words), "prefixes": len(table.prefixes), "suffixes": len(table.suffixes)}
