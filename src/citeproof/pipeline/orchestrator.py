"""Run the pipeline (full or partial for verify/dedupe/stats/render), collect sorted results,
compute result hash, write the manifest and project state.

* **Command -> stages** (:data:`COMMAND_STAGES`). Every 1.0 command runs a subset of
  :data:`~citeproof.pipeline.stages.STAGE_ORDER`, always in that order. :data:`STAGE_REQUIRES`
  lists each stage's hard prerequisites; :func:`plan_stages` checks that a command's set is
  closed under them. A stage that does not run contributes empty tuples, and
  ``RunManifest.stages_run`` records exactly the stages that ran.
* **Reference date.** ``as_of_date`` is ``RunOptions.as_of`` or today's UTC date from the
  injected clock; a replay takes it from the snapshot and refuses a different ``--as-of``.
* **Snapshot.** Every run produces a snapshot (possibly empty), so ``snapshot_id`` is never
  null. A replay reports the replayed snapshot.
* **Result.** :meth:`AnalysisResult.canonical` sorts every collection by its total key;
  ``result_hash`` is its content hash. The :class:`~citeproof.model.manifest.Report` combines
  the manifest, the result and the descriptors of every loaded rule.
* **Self-check** (``--self-check``): the run's own snapshot is replayed at once, strictly; a
  different ``result_hash`` raises :class:`~citeproof.errors.DeterminismViolation` (exit 70).
* **Project state.** With a project store and without ``--dry-run`` the run and its manifest
  and report are recorded (:class:`~citeproof.adapters.storage.project_store.ProjectStore`).
* **Report files.** The report stage returns the files of ``report.formats``
  (``RunOutcome.outputs``); without ``--dry-run`` they are written atomically below
  ``report.output_dir`` (relative to the project root) before the run is recorded.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Final

from ruamel.yaml import YAML

from citeproof.adapters import data as packaged
from citeproof.adapters.clock import Clock, Sleeper, today_utc
from citeproof.adapters.fs.inputs import DEFAULT_LIMITS, InputLimits, read_input
from citeproof.adapters.storage.project_store import ProjectStore
from citeproof.config.models import CiteProofConfig, RunOptions
from citeproof.core.hashing import state_hashes
from citeproof.core.rules.baseline import parse_baseline
from citeproof.core.rules.checks import builtin_registry
from citeproof.core.rules.context import build_engine_input, ctx_facts
from citeproof.core.rules.gating import Regression, effective_rules
from citeproof.core.rules.loader import RuleSet, RuleSource, load_rules
from citeproof.core.rules.registry import CheckRegistry, CheckSpec
from citeproof.core.rules.suppressions import parse_suppression_records
from citeproof.errors import DeterminismViolation, UsageError
from citeproof.model.base import CPModel
from citeproof.model.correction import Correction
from citeproof.model.document import Document
from citeproof.model.duplicates import DuplicateGroup, KeyMigrationMap, KeyRename, PairDecision, RelatedLink
from citeproof.model.enums import InputRole, RunMode
from citeproof.model.evidence import Evidence
from citeproof.model.fields import Diagnostic
from citeproof.model.issue import BaselineEntry, Issue, SuppressionRecord
from citeproof.model.links import RecordLink
from citeproof.model.manifest import AnalysisResult, Report, RunManifest
from citeproof.model.metrics import RuleApplicability
from citeproof.model.render import RenderResult, StyleComparison
from citeproof.model.rules import RuleDescriptor
from citeproof.model.rules_context import DocumentFacts, SubFinding
from citeproof.model.snapshot import SnapshotManifest
from citeproof.model.suggestion import ReviewRequired
from citeproof.model.verdict import VerificationResult
from citeproof.pipeline.context import RunContext
from citeproof.pipeline.engines import (
    build_engines,
    recorded_bst_styles,
    recorded_missing_bst_styles,
    style_resolver,
)
from citeproof.pipeline.stages import STAGE_ORDER
from citeproof.pipeline.stages import align as align_stage
from citeproof.pipeline.stages import consistency as consistency_stage
from citeproof.pipeline.stages import corrections as corrections_stage
from citeproof.pipeline.stages import duplicates as duplicates_stage
from citeproof.pipeline.stages import ingest as ingest_stage
from citeproof.pipeline.stages import normalize as normalize_stage
from citeproof.pipeline.stages import parse as parse_stage
from citeproof.pipeline.stages import render as render_stage
from citeproof.pipeline.stages import report as report_stage
from citeproof.pipeline.stages import resolve as resolve_stage
from citeproof.pipeline.stages import retrieve as retrieve_stage
from citeproof.pipeline.stages import rules as rules_stage
from citeproof.pipeline.stages import stats as stats_stage
from citeproof.pipeline.stages import verdict as verdict_stage
from citeproof.pipeline.wiring import (
    ReplayInput,
    RunWiring,
    build_wiring,
    load_relevance_table,
    load_venue_index,
    software_versions,
)
from citeproof.plugins import PluginSet
from citeproof.render.styles import BstLocator, StyleResolver
from citeproof.report.suggestions import build_suggestions

__all__ = [
    "COMMAND_STAGES",
    "STAGE_REQUIRES",
    "LoadedRules",
    "RunOutcome",
    "Runtime",
    "load_run_rules",
    "plan_stages",
    "referenced_checks",
    "resolve_as_of",
    "run_pipeline",
]

#: Hard prerequisites of each stage (a stage needs the outputs of these).
STAGE_REQUIRES: Final[Mapping[str, tuple[str, ...]]] = {
    "ingest": (),
    "parse": ("ingest",),
    "normalize": ("parse",),
    "align": ("normalize",),
    "retrieve": ("normalize",),
    "resolve": ("retrieve",),
    "verdict": ("resolve",),
    "duplicates": ("normalize",),
    "consistency": ("normalize",),
    "render": ("normalize",),
    "rules": ("normalize",),
    "corrections": ("rules",),
    "stats": ("normalize",),
    "report": ("normalize",),
}

_VERIFY: Final = ("ingest", "parse", "normalize", "retrieve", "resolve", "verdict", "rules")
_FULL: Final = STAGE_ORDER

#: Stages per 1.0 command (ARCHITECTURE.md section 20), in STAGE_ORDER.
COMMAND_STAGES: Final[Mapping[str, tuple[str, ...]]] = {
    "check": _FULL,
    "replay": _FULL,
    "verify": _VERIFY,
    "extract": ("ingest", "parse", "normalize"),
    "fix": tuple(s for s in _FULL if s not in ("stats", "report")),
    "dedupe": ("ingest", "parse", "normalize", "duplicates", "rules"),
    "render": ("ingest", "parse", "normalize", "align", "render", "rules"),
    "stats": tuple(s for s in _FULL if s != "report"),
    "migrate-keys": ("ingest", "parse", "normalize", "duplicates"),
}


def plan_stages(command: str) -> tuple[str, ...]:
    """The stages of ``command`` in pipeline order (closed under :data:`STAGE_REQUIRES`)."""
    stages = COMMAND_STAGES.get(command)
    if stages is None:
        raise UsageError(f"command {command!r} does not run the analysis pipeline")
    for s in stages:
        missing = [r for r in STAGE_REQUIRES[s] if r not in stages]
        if missing:  # pragma: no cover - guarded by a unit test over the whole table
            raise AssertionError(f"{command}: stage {s} needs {missing}")
    return tuple(s for s in STAGE_ORDER if s in stages)


def resolve_as_of(options: RunOptions, clock: Clock, replay: ReplayInput | None) -> str:
    """The run's reference date (ARCHITECTURE.md section 10)."""
    if replay is not None:
        recorded = replay.manifest.as_of_date
        if options.as_of is not None and options.as_of != recorded:
            raise UsageError(f"--as-of {options.as_of} conflicts with the snapshot's as_of_date {recorded}")
        return recorded
    return options.as_of if options.as_of is not None else today_utc(clock)


@dataclass
class Runtime:
    """The I/O objects of a run (the composition root fills them; tests inject fakes)."""

    clock: Clock
    sleeper: Sleeper
    project_root: str = "."
    plugins: PluginSet = field(default_factory=PluginSet)
    user_conn: sqlite3.Connection | None = None
    #: Read-only store whose installed datasets the run reads instead of ``user_conn``'s.
    dataset_conn: sqlite3.Connection | None = None
    project_store: ProjectStore | None = None
    network: Any = None  # a Transport replacing the HTTP client (online mode)
    replay: ReplayInput | None = None
    input_limits: InputLimits = DEFAULT_LIMITS
    #: Progress of the registry lookups: (records looked up, records in total).
    on_progress: Callable[[int, int], None] | None = None
    #: Where ``.bst`` styles are found (default: ``kpsewhich`` of the local TeX installation).
    bst_locator: BstLocator | None = None


@dataclass(frozen=True)
class RunOutcome:
    """Everything a delivery layer needs from one run."""

    report: Report
    snapshot: SnapshotManifest
    wiring: RunWiring
    retrieve: retrieve_stage.RetrieveOut | None = None
    regressions: tuple[Regression, ...] = ()
    evidence: tuple[Evidence, ...] = ()
    outputs: dict[str, bytes] = field(default_factory=dict)

    @property
    def manifest(self) -> RunManifest:
        return self.report.manifest

    @property
    def result(self) -> AnalysisResult:
        return self.report.result

    @property
    def result_hash(self) -> str:
        return self.report.manifest.result_hash


# ----------------------------------------------------------------------------- rules and state
def _registry(plugins: PluginSet) -> CheckRegistry:
    extra = [p.obj for p in plugins.group("citeproof.checks") if isinstance(p.obj, CheckSpec)]
    return builtin_registry(extra)


def referenced_checks(text: str) -> tuple[str, ...]:
    """Names of every named check a rule pack references (``check: {name: ...}``)."""
    names: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "check":
                    if isinstance(value, str):
                        names.add(value)
                    elif isinstance(value, dict) and isinstance(value.get("name"), str):
                        names.add(value["name"])
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(YAML(typ="safe").load(text))
    return tuple(sorted(names))


@dataclass(frozen=True, slots=True)
class LoadedRules:
    """The run's rules, plus the built-in packs left out because their checks do not exist yet."""

    rule_set: RuleSet
    unavailable_packs: tuple[tuple[str, tuple[str, ...]], ...] = ()


def load_run_rules(config: CiteProofConfig, registry: CheckRegistry, project_root: str) -> LoadedRules:
    """Built-in packs (when enabled) and the user's rule files, validated together.

    A built-in pack whose named checks are not all in ``registry`` belongs to an analysis this
    version does not ship yet (for example style comparison); it is left out as a whole and
    listed in ``unavailable_packs`` instead of failing every run. User packs must load fully.
    """
    sources: list[RuleSource] = []
    unavailable: list[tuple[str, tuple[str, ...]]] = []
    known = set(registry.names())
    if config.rules.builtin:
        for name, data in packaged.builtin_rule_files():
            text = data.decode("utf-8")
            missing = tuple(n for n in referenced_checks(text) if n not in known)
            if missing:
                unavailable.append((name, missing))
                continue
            sources.append(RuleSource(name=name, text=text, builtin=True))
    if config.rules.paths:
        for name, data in packaged.user_rule_files(project_root, config.rules.paths):
            sources.append(RuleSource(name=name, text=data.decode("utf-8"), builtin=False))
    return LoadedRules(rule_set=load_rules(sources, registry), unavailable_packs=tuple(unavailable))


def _suppressions(config: CiteProofConfig, runtime: Runtime) -> tuple[SuppressionRecord, ...]:
    records: dict[bytes, SuppressionRecord] = {}
    path = config.rules.suppressions_file
    if path is not None:
        raw = read_input(runtime.project_root, path, runtime.input_limits)
        for r in parse_suppression_records(raw.data.decode("utf-8"), source=raw.rel_path):
            records.setdefault(r.stable_json(), r)
    if runtime.project_store is not None:
        for stored in runtime.project_store.suppressions():
            records.setdefault(stored.record.stable_json(), stored.record)
    return tuple(records[k] for k in sorted(records))


def _baseline(config: CiteProofConfig, runtime: Runtime) -> tuple[BaselineEntry, ...] | None:
    path = config.rules.baseline_file
    if path is None:
        return None
    raw = read_input(runtime.project_root, path, runtime.input_limits)
    return parse_baseline(raw.data, source=raw.rel_path).entries


def _unique_sorted(items: tuple[CPModel, ...] | list[Any]) -> tuple[Any, ...]:
    seen: dict[bytes, Any] = {}
    for item in items:
        seen.setdefault(item.stable_json(), item)
    return tuple(seen[k] for k in sorted(seen))


# ----------------------------------------------------------------------------- the run
class _Pipeline:
    def __init__(
        self,
        paths: tuple[str, ...],
        config: CiteProofConfig,
        options: RunOptions,
        runtime: Runtime,
    ) -> None:
        self.paths = paths
        self.config = config
        self.options = options
        self.runtime = runtime
        self.stages = plan_stages(options.command)
        self.as_of = resolve_as_of(options, runtime.clock, runtime.replay)
        self.registry = _registry(runtime.plugins)
        self.loaded_rules = load_run_rules(config, self.registry, runtime.project_root)
        self.rule_set = self.loaded_rules.rule_set
        self.ctx = RunContext(
            config=config,
            options=options,
            as_of_date=self.as_of,
            checks=self.registry,
            plugins=runtime.plugins,
            relevance=load_relevance_table(),
        )
        self.suppressions = _suppressions(config, runtime)
        self.baseline = _baseline(config, runtime)
        self.approvals: tuple[tuple[str, str], ...] = ()
        if runtime.project_store is not None:
            self.approvals = tuple(
                sorted((a.correction_id, a.state.value) for a in runtime.project_store.approvals())
            )

    def run(self) -> RunOutcome:
        wiring = build_wiring(
            self.config,
            self.options,
            clock=self.runtime.clock,
            sleeper=self.runtime.sleeper,
            plugins=self.runtime.plugins,
            user_conn=self.runtime.user_conn,
            dataset_conn=self.runtime.dataset_conn,
            network=self.runtime.network,
            replay=self.runtime.replay,
        )
        try:
            return self._run(wiring)
        except NotImplementedError as exc:
            # A stage this build does not provide yet: refuse the command with a typed error
            # instead of crashing (nothing is faked; the message names the stage).
            raise UsageError(
                f"command {self.options.command!r} is not available in this build ({exc})"
            ) from exc
        finally:
            wiring.close()

    def _style_resolver(self, wiring: RunWiring) -> StyleResolver | None:
        """The run's style resolver; ``None`` means the default (``kpsewhich``, plugins).

        A replay also takes official ``.bst`` styles recorded in its snapshot, and the official
        styles the recorded run could not find.
        """
        if wiring.replay is not None:
            entries = wiring.replay.manifest.entries
            return style_resolver(
                self.runtime.plugins,
                bst_locator=self.runtime.bst_locator,
                recorded_bst=recorded_bst_styles(entries, wiring.replay.source),
                recorded_missing_bst=recorded_missing_bst_styles(entries, wiring.replay.source),
            )
        if self.runtime.bst_locator is None:
            return None
        return style_resolver(self.runtime.plugins, bst_locator=self.runtime.bst_locator)

    def _run(self, wiring: RunWiring) -> RunOutcome:
        ctx = self.ctx
        stages = self.stages
        st = _State()
        needs_venues = any(
            s in stages for s in ("retrieve", "resolve", "verdict", "duplicates", "consistency", "stats")
        )
        venue_index = load_venue_index() if needs_venues else None

        ing = ingest_stage.run(
            ctx,
            ingest_stage.IngestIn(
                paths=self.paths, root=self.runtime.project_root, limits=self.runtime.input_limits
            ),
        )
        document = parse_stage.run(ctx, parse_stage.ParseIn(ing.artifacts, ing.contents)).document
        document = normalize_stage.run(ctx, normalize_stage.NormalizeIn(document)).document
        st.stage_findings = _merge_stage_findings(st.stage_findings, parse_stage.reflist_findings(document))

        if "align" in stages:
            aligned = align_stage.run(ctx, align_stage.AlignIn(document))
            st.links = aligned.links
            if aligned.document is not None:  # citations resolved along the links
                document = aligned.document
            st.stage_findings = _merge_stage_findings(st.stage_findings, aligned.findings)
        if "retrieve" in stages:
            st.retrieved = retrieve_stage.run(
                ctx,
                retrieve_stage.RetrieveIn(
                    document=document,
                    providers=wiring.providers,
                    venue_index=venue_index,
                    on_evidence=wiring.record_evidence,
                    on_record=self.runtime.on_progress,
                ),
            )
            st.evidence = {e.evidence_id: e for e in st.retrieved.evidence}
        if "resolve" in stages and st.retrieved is not None:
            st.resolved = resolve_stage.run(
                ctx,
                resolve_stage.ResolveIn(
                    document=document,
                    candidates=st.retrieved.candidates,
                    identifier_states={r.record_id: r.identifier_states for r in st.retrieved.records},
                    work_kinds={r.record_id: r.work_kind for r in st.retrieved.records},
                    venue_index=venue_index,
                ),
            )
        if "verdict" in stages and st.retrieved is not None and st.resolved is not None:
            st.verifications = verdict_stage.run(
                ctx,
                verdict_stage.VerdictIn(
                    document=document,
                    matches=st.resolved.matches,
                    lookups=st.retrieved.lookups,
                    resolutions=st.resolved.resolutions,
                    candidates=st.retrieved.candidates,
                    calls={
                        r.record_id: verdict_stage.EntryCalls(
                            lookups=r.lookups, ra=r.ra, work_kind=r.work_kind
                        )
                        for r in st.retrieved.records
                    },
                    evidence=st.evidence,
                    roles=wiring.providers.roles,
                    venue_index=venue_index,
                ),
            ).verifications
            st.stage_findings = _merge_stage_findings(
                st.stage_findings, verdict_stage.provider_unavailable_findings(st.verifications)
            )
        if "duplicates" in stages:
            dup = duplicates_stage.run(
                ctx,
                duplicates_stage.DuplicatesIn(
                    document,
                    st.verifications,
                    candidates=st.retrieved.candidates if st.retrieved is not None else (),
                    venue_index=venue_index,
                ),
            )
            st.groups, st.related, st.migration_map, st.renames = (
                dup.groups,
                dup.related,
                dup.migration_map,
                dup.renames,
            )
            st.near_duplicates = dup.near_duplicates
        if "consistency" in stages:
            st.consistency = consistency_stage.run(
                ctx, consistency_stage.ConsistencyIn(document, st.links, st.groups, venue_index=venue_index)
            )
        if "render" in stages:
            engines = build_engines(
                self.config,
                mode=self.options.mode,
                sink=wiring.sink if wiring.replay is None else None,
                source=wiring.replay.source if wiring.replay is not None else None,
                strict=self.options.strict_replay,
                clock=self.runtime.clock,
                plugins=self.runtime.plugins,
                resolver=self._style_resolver(wiring),
            )
            style_inputs = {
                a.artifact_id: (a.path, ing.contents[a.artifact_id])
                for a in ing.artifacts
                if a.role is InputRole.STYLE and a.artifact_id in ing.contents
            }
            rendered = render_stage.run(
                ctx,
                render_stage.RenderIn(
                    document,
                    st.links,
                    engines=engines,
                    style_inputs=style_inputs,
                    project_root=self.runtime.project_root,
                ),
            )
            st.renders, st.comparisons = rendered.renders, rendered.comparisons
            st.stage_findings = _merge_stage_findings(st.stage_findings, rendered.findings)
            for ev in rendered.evidence:
                wiring.record_evidence(ev)
            st.render = rendered

        descriptors: tuple[RuleDescriptor, ...]

        def rule_pass() -> rules_stage.RulesOut:
            consistency = st.consistency
            engine_input = build_engine_input(
                document,
                ctx_facts(
                    self.as_of,
                    input_formats=[a.format.value for a in document.artifacts],
                    **_style_kwargs(st.render),
                ),
                verifications=st.verifications,
                candidates=st.retrieved.candidates if st.retrieved is not None else (),
                groups=st.groups,
                related=st.related,
                near_duplicate_pairs=st.near_duplicates,
                near_duplicate_upper=self.config.duplicates.upper,
                comparisons=st.comparisons,
                render_findings=tuple(f for r in st.renders for f in r.findings),
                citation_facts_override=dict(consistency.citation_facts) if consistency is not None else None,
                document_facts_override=(
                    _with_stage_findings(consistency.document_facts, st.stage_findings)
                    if consistency is not None
                    else None
                ),
                stage_findings=st.stage_findings,
            )
            return rules_stage.run(
                ctx,
                rules_stage.RulesIn(
                    rules=self.rule_set.rules,
                    ctx=engine_input.ctx,
                    entries=(),
                    groups=(),
                    citations=(),
                    document=engine_input.document,
                    engine_input=engine_input,
                    directives=tuple(d for bf in document.bib_files for d in bf.directives),
                    suppression_records=self.suppressions,
                    baseline=self.baseline,
                ),
            )

        if "rules" in stages:
            out = rule_pass()
            st.issues, st.applicability, descriptors, st.regressions = (
                out.issues,
                out.applicability,
                out.descriptors,
                out.regressions,
            )
        else:
            descriptors = effective_rules(self.rule_set.rules, self.config.rules).descriptors
        if "corrections" in stages:
            corr_in = corrections_stage.CorrectionsIn(
                st.issues,
                st.groups,
                dict(self.approvals),
                records=document.records,
                verifications=st.verifications,
                candidates=st.retrieved.candidates if st.retrieved is not None else (),
                rules=self.rule_set.rules,
                migration_map=st.migration_map,
                key_renames=st.renames,
                ascii_artifacts={aid: data.isascii() for aid, data in ing.contents.items()},
            )
            corr = corrections_stage.run(ctx, corr_in)
            if corr.stage_findings and "rules" in stages:
                # Orphaned approvals (CP-ENG-003) are only known after corrections: the rule
                # pass runs once more with them; the planned corrections do not change.
                st.stage_findings = _merge_stage_findings(st.stage_findings, corr.stage_findings)
                out = rule_pass()
                st.issues, st.applicability, st.regressions = out.issues, out.applicability, out.regressions
                corr = corrections_stage.run(ctx, replace(corr_in, issues=st.issues))
            st.corrections = corr.corrections
            st.issues = corr.issues or st.issues
            st.review_required = corr.review_required

        result = AnalysisResult.canonical(
            records=document.records,
            citations=document.citations,
            record_links=st.links,
            verifications=st.verifications,
            issues=st.issues,
            corrections=st.corrections,
            duplicate_groups=st.groups,
            related_links=st.related,
            key_migration_map=st.migration_map,
            key_renames=st.renames,
            renders=st.renders,
            style_comparisons=st.comparisons,
            rule_applicability=st.applicability,
            diagnostics=_diagnostics(document, st.render),
            review_required=st.review_required,
        )
        if "rules" in stages:
            # manuscript suggestions (page, page label or line; original and proposed text) are
            # derived from the issues once, so the JSON and HTML reports list them too
            suggestions = build_suggestions(result, document.artifacts)
            if suggestions != result.suggestions:
                result = AnalysisResult.canonical(
                    **{
                        name: getattr(result, name)
                        for name in AnalysisResult.model_fields
                        if name != "suggestions"
                    },
                    suggestions=suggestions,
                )
        if "stats" in stages:
            facts = st.render.style_facts if st.render is not None else None
            stats = stats_stage.run(
                ctx,
                stats_stage.StatsIn(
                    result,
                    document=document,
                    rules=self.rule_set.rules,
                    backend=facts.backend if facts is not None else None,
                    duplicates_run="duplicates" in stages,
                    venue_index=venue_index,
                ),
            )
            result = AnalysisResult.canonical(
                **{
                    name: getattr(result, name)
                    for name in AnalysisResult.model_fields
                    if name not in ("metrics", "diagnostics")
                },
                metrics=stats.metrics,
                diagnostics=_unique_sorted([*result.diagnostics, *stats.diagnostics]),
            )
        snapshot = wiring.snapshot_manifest(self.as_of)
        if wiring.evidence_store is not None and wiring.replay is None:
            wiring.evidence_store.save_snapshot(snapshot)
        manifest = RunManifest(
            command=self.options.command,
            stages_run=stages,
            mode=self.options.mode,
            inputs=document.artifacts,
            config_hash=self.config.config_hash(),
            rules_hash=self.rule_set.rules_hash,
            state=state_hashes(self.suppressions, self.baseline, self.approvals),
            style=st.render.style if st.render is not None else None,
            versions=software_versions(
                self.runtime.plugins,
                engines=st.render.engines if st.render is not None else (),
                datasets=wiring.dataset_versions,
            ),
            snapshot_id=snapshot.snapshot_id,
            as_of_date=self.as_of,
            providers_enabled=tuple(sorted(n for n, pc in self.config.providers.items() if pc.enabled)),
            result_hash=result.content_hash(),
        )
        report = Report(manifest=manifest, result=result, rules=descriptors)
        outputs: dict[str, bytes] = {}
        if "report" in stages:
            outputs = report_stage.run(
                ctx,
                report_stage.ReportIn(
                    report,
                    self.config.report.formats,
                    sources=ing.contents,
                    evidence=tuple(st.evidence[k] for k in sorted(st.evidence)),
                    merge_probable=self.config.duplicates.merge_probable,
                ),
            ).outputs
        return RunOutcome(
            report=report,
            snapshot=snapshot,
            wiring=wiring,
            retrieve=st.retrieved,
            regressions=st.regressions,
            evidence=tuple(st.evidence[k] for k in sorted(st.evidence)),
            outputs=outputs,
        )


@dataclass
class _State:
    """Stage outputs collected during one run; a stage that does not run leaves its defaults."""

    links: tuple[RecordLink, ...] = ()
    retrieved: retrieve_stage.RetrieveOut | None = None
    resolved: resolve_stage.ResolveOut | None = None
    evidence: dict[str, Evidence] = field(default_factory=dict)
    verifications: tuple[VerificationResult, ...] = ()
    groups: tuple[DuplicateGroup, ...] = ()
    related: tuple[RelatedLink, ...] = ()
    migration_map: KeyMigrationMap | None = None
    renames: tuple[KeyRename, ...] = ()
    near_duplicates: tuple[PairDecision, ...] = ()
    consistency: consistency_stage.ConsistencyOut | None = None
    renders: tuple[RenderResult, ...] = ()
    comparisons: tuple[StyleComparison, ...] = ()
    render: render_stage.RenderOut | None = None
    issues: tuple[Issue, ...] = ()
    applicability: tuple[RuleApplicability, ...] = ()
    regressions: tuple[Regression, ...] = ()
    corrections: tuple[Correction, ...] = ()
    review_required: tuple[ReviewRequired, ...] = ()
    stage_findings: dict[str, tuple[SubFinding, ...]] = field(default_factory=dict)


def _merge_stage_findings(
    current: Mapping[str, tuple[SubFinding, ...]], extra: Mapping[str, tuple[SubFinding, ...]]
) -> dict[str, tuple[SubFinding, ...]]:
    """Stage findings of several stages, per code (each code has one producing stage)."""
    merged = dict(current)
    for code, items in extra.items():
        merged[code] = (*merged.get(code, ()), *items)
    return merged


def _with_stage_findings(
    facts: DocumentFacts, findings: Mapping[str, tuple[SubFinding, ...]]
) -> DocumentFacts:
    """``facts`` with the findings of earlier stages added under codes it does not set itself."""
    if not findings:
        return facts
    merged = dict(facts.stage_findings)
    for code, items in sorted(findings.items()):
        if items and code not in merged:
            merged[code] = tuple(sorted(items, key=lambda s: s.discriminator))
    return DocumentFacts.model_validate({**facts.model_dump(), "stage_findings": merged})


def _diagnostics(document: Document, render: render_stage.RenderOut | None = None) -> tuple[Diagnostic, ...]:
    extra = list(render.diagnostics) if render is not None else []
    return _unique_sorted([*document.diagnostics, *extra])


def _style_kwargs(render: render_stage.RenderOut | None) -> dict[str, Any]:
    """The ``ctx`` style facts of the render stage (none when it did not run or found no style)."""
    facts = render.style_facts if render is not None else None
    if facts is None:
        return {}
    return {
        "style": facts.style,
        "backend": facts.backend,
        "style_class": facts.style_class,
        "reference_order": facts.reference_order,
        "title_case_transform": facts.title_case_transform,
        "style_fields": facts.style_fields,
    }


def _self_check(
    paths: tuple[str, ...], config: CiteProofConfig, options: RunOptions, runtime: Runtime, first: RunOutcome
) -> None:
    replay_options = RunOptions(
        command=options.command,
        mode=RunMode.REPLAY,
        snapshot=first.snapshot.snapshot_id,
        strict_replay=True,
        as_of=first.manifest.as_of_date,
        dry_run=True,
    )
    replay_runtime = Runtime(
        clock=runtime.clock,
        sleeper=runtime.sleeper,
        project_root=runtime.project_root,
        plugins=runtime.plugins,
        replay=ReplayInput(manifest=first.snapshot, source=first.wiring.builder),
        input_limits=runtime.input_limits,
        bst_locator=runtime.bst_locator,
    )
    again = _Pipeline(paths, config, replay_options, replay_runtime).run()
    if again.result_hash != first.result_hash:
        raise DeterminismViolation(
            f"self-check: replaying snapshot {first.snapshot.snapshot_id} gave result_hash "
            f"{again.result_hash}, the run gave {first.result_hash}"
        )


def run_pipeline(
    paths: tuple[str, ...] | list[str],
    *,
    config: CiteProofConfig,
    options: RunOptions,
    runtime: Runtime,
) -> RunOutcome:
    """Run ``options.command`` over ``paths`` (relative to ``runtime.project_root``)."""
    if (options.mode is RunMode.REPLAY) != (runtime.replay is not None):
        raise UsageError("a replay run needs its snapshot (and only a replay run takes one)")
    path_tuple = tuple(paths)
    store = runtime.project_store if not options.dry_run else None
    pipeline = _Pipeline(path_tuple, config, options, runtime)
    run_id: int | None = None
    if store is not None:
        run_id = store.start_run(
            command=options.command,
            mode=options.mode,
            config_hash=config.config_hash(),
            rules_hash=pipeline.rule_set.rules_hash,
            as_of_date=pipeline.as_of,
            started_at=runtime.clock.now(),
        )
    try:
        outcome = pipeline.run()
        if options.self_check and options.mode is not RunMode.REPLAY:
            _self_check(path_tuple, config, options, runtime, outcome)
        if not options.dry_run and outcome.outputs:
            report_stage.write_outputs(
                outcome.outputs, report_stage.output_directory(config, runtime.project_root)
            )
    except BaseException:
        if store is not None and run_id is not None:
            store.fail_run(run_id, finished_at=runtime.clock.now())
        raise
    if store is not None and run_id is not None:
        for artifact in outcome.manifest.inputs:
            store.add_input(artifact)
        store.finish_run(
            run_id,
            outcome.manifest,
            report=outcome.report.canonical_json(),
            finished_at=runtime.clock.now(),
        )
    return outcome
