"""The concrete application services (:mod:`citeproof.pipeline.services`) and the run worker.

Everything the CLI, the REST API and the web UI do with projects and runs goes through this
module, so the three delivery layers cannot drift apart:

* :func:`load_project_config` loads and validates the configuration of a project (defaults,
  user file, ``citeproof.toml``, environment secrets, ``--set`` overrides and flag values),
  validating provider sections against the built-in providers and the discovered plugins.
  The project's rule configuration (severity overrides and disabled rules set through the
  REST API or the web UI, kept in ``.citeproof/project.sqlite``) is applied on top of the
  configuration files, below ``--set`` overrides and flag values.
* :func:`execute_run` runs one analysis synchronously: it opens the user store (cache,
  evidence, snapshots; skipped with ``--no-store``) and the project store (skipped with
  ``--dry-run``), resolves the replayed snapshot (a ``.cpsnap`` bundle or a snapshot id in the
  user store), runs the pipeline and closes every connection again. Report files are written
  by the pipeline below ``report.output_dir`` unless the run is a dry run.
* :func:`evaluate_run_gate` decides the CI gate of a finished run (``ci.fail_on`` and
  regressions against the baseline); :func:`baseline_bytes` gives the canonical baseline file
  of a run (``--write-baseline``).
* :class:`LocalServices` bundles the four service implementations over a set of project
  directories. Runs started through :class:`LocalProjectService` are executed one at a time by
  a single background :class:`RunWorker`; each run opens its own SQLite connections in the
  worker thread.

Run ids are ``<project_id>-<n>``: the project id (a hash of the project's resolved root
directory) and the local run number of that project's store. They never enter results.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import secrets
import sqlite3
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Final

from citeproof import __version__
from citeproof.adapters.clock import Clock, Sleeper, SystemClock
from citeproof.adapters.fs.inputs import DEFAULT_LIMITS, InputLimits, decode_text, read_inputs
from citeproof.adapters.fs.outputs import OutputDir
from citeproof.adapters.storage.dataset_index import open_dataset_reader
from citeproof.adapters.storage.evidence_store import EvidenceStore
from citeproof.adapters.storage.project_store import ProjectInfo, ProjectStore, RuleConfigEntry, RunRecord
from citeproof.adapters.storage.sqlite import (
    PROJECT_STORE_SCHEMA,
    USER_STORE_SCHEMA,
    default_user_store_path,
    open_database,
    project_store_path,
)
from citeproof.config.loader import ConfigLayer, LoadedConfig, load_config, parse_set_override
from citeproof.config.models import CiteProofConfig, RulesConfig, RunOptions
from citeproof.core.diagnostics import render as render_diagnostic
from citeproof.core.rules.baseline import dump_baseline
from citeproof.core.rules.checks import builtin_registry
from citeproof.core.rules.gating import GateDecision, evaluate_gate
from citeproof.errors import (
    CiteProofError,
    InputError,
    SnapshotError,
    UnsupportedFormatError,
    UsageError,
)
from citeproof.formats.detect import detect_format
from citeproof.formats.latex.scanner import scan_tex
from citeproof.model.base import canonical_dumps
from citeproof.model.correction import Correction
from citeproof.model.document import InputArtifact
from citeproof.model.enums import (
    ApprovalState,
    EvidenceKind,
    InputFormat,
    Outcome,
    ProviderRole,
    RunMode,
    Severity,
)
from citeproof.model.evidence import Evidence
from citeproof.model.fields import Diagnostic
from citeproof.model.issue import Issue, SuppressionRecord
from citeproof.model.manifest import Report, RunManifest, StateHashes
from citeproof.pipeline.context import RunContext
from citeproof.pipeline.orchestrator import RunOutcome, Runtime, run_pipeline
from citeproof.pipeline.stages import report as report_stage
from citeproof.pipeline.stages.ingest import include_candidates
from citeproof.pipeline.stages.report import ALIASES, expand_formats, output_directory
from citeproof.pipeline.wiring import ReplayInput, load_relevance_table, provider_classes
from citeproof.plugins import PluginSet
from citeproof.providers.registry import BUILTIN_PROVIDERS
from citeproof.providers.transport import Transport
from citeproof.snapshot.bundle import read_bundle

__all__ = [
    "DEFAULT_BASELINE_FILE",
    "REMOTE_OVERRIDE_PREFIXES",
    "RULE_CONFIG_LABEL",
    "SNAPSHOT_SUFFIX",
    "SOURCE_FORMATS",
    "UPLOAD_FOLDER",
    "UPLOAD_SUFFIXES",
    "WINDOWS_RESERVED_NAMES",
    "LocalApprovalService",
    "LocalProjectService",
    "LocalRunQueryService",
    "LocalServices",
    "LocalSuppressionService",
    "NotFoundError",
    "ProjectRegistry",
    "QueueFullError",
    "QueueState",
    "QueuedRun",
    "RunEnvironment",
    "RunRequest",
    "RunResult",
    "RunStatus",
    "RunWorker",
    "TexBibliography",
    "apply_rule_config",
    "baseline_bytes",
    "check_input_content",
    "check_remote_overrides",
    "diagnostic_message",
    "evaluate_run_gate",
    "execute_run",
    "format_run_id",
    "is_reserved_windows_name",
    "known_provider_names",
    "load_project_config",
    "parse_run_id",
    "project_id_for",
    "project_rule_config",
    "provider_roles",
    "report_files",
    "restrict_providers",
    "tex_bibliography",
    "user_store_path",
]

#: File suffix of snapshot bundles.
SNAPSHOT_SUFFIX: Final = ".cpsnap"
#: Folder of uploaded inputs inside a project.
UPLOAD_FOLDER: Final = "uploads"
#: File name suffixes that :meth:`LocalProjectService.store_uploads` accepts.
UPLOAD_SUFFIXES: Final[tuple[str, ...]] = (".aux", ".bbl", ".bcf", ".bib", ".pdf", ".tex")
#: Shortest accepted prefix of a snapshot id given on the command line.
_MIN_ID_PREFIX: Final = 8
#: The project's baseline file when the configuration names none (relative to the project root).
DEFAULT_BASELINE_FILE: Final = ".citeproof/baseline.json"
#: Label of the configuration layer that holds the project's stored rule configuration.
RULE_CONFIG_LABEL: Final = ".citeproof/project.sqlite (rule configuration)"


class NotFoundError(UsageError):
    """A project, run, correction or suppression that does not exist."""

    code = "not_found"


class QueueFullError(UsageError):
    """A person already has as many checks waiting or running as a shared server allows."""

    code = "queue_full"


# ----------------------------------------------------------------------------- configuration
def known_provider_names(plugins: PluginSet) -> tuple[str, ...]:
    """Built-in provider names plus the names of discovered plugin providers."""
    return tuple(sorted(set(provider_classes(plugins)) | {p.name for p in BUILTIN_PROVIDERS}))


def provider_roles(plugins: PluginSet) -> dict[str, ProviderRole]:
    """Role of every known provider (plugin providers declare theirs in their capabilities)."""
    roles = {p.name: p.role for p in BUILTIN_PROVIDERS}
    for plugin in plugins.group("citeproof.providers"):
        name = getattr(plugin.obj, "name", None)
        if isinstance(name, str) and name not in roles:
            roles[name] = ProviderRole.SEARCH_REGISTRY
    return dict(sorted(roles.items()))


def restrict_providers(
    config: CiteProofConfig, wanted: Sequence[str], roles: Mapping[str, ProviderRole]
) -> dict[str, bool]:
    """``providers.<name>.enabled`` values that limit the queried registries to ``wanted``.

    Only enabled registries can be named. The DOI registration agency check and local datasets
    are not registries and stay as configured, so a restricted run still checks the agency of
    a DOI before reporting it as unregistered.
    """
    enabled = sorted(name for name, pc in config.providers.items() if pc.enabled)
    registries = [n for n in enabled if roles.get(n, ProviderRole.SEARCH_REGISTRY) in _REGISTRY_ROLES]
    names = sorted({w.strip().lower() for w in wanted if w.strip()})
    if not names:
        raise UsageError("--providers needs at least one provider name")
    unknown = [n for n in names if n not in registries]
    if unknown:
        raise UsageError(
            f"--providers: {', '.join(unknown)} is not an enabled registry "
            f"(enabled registries: {', '.join(registries) or 'none'})"
        )
    return {f"providers.{n}.enabled": n in names for n in registries}


_REGISTRY_ROLES: Final = frozenset({ProviderRole.SEARCH_REGISTRY, ProviderRole.ID_REGISTRY})


def load_project_config(
    project_root: str | os.PathLike[str],
    *,
    plugins: PluginSet,
    config_file: str | os.PathLike[str] | None = None,
    overrides: Sequence[str] = (),
    flag_values: Mapping[str, Any] | None = None,
    env: Mapping[str, str] | None = None,
    rule_overlay: bool = True,
) -> LoadedConfig:
    """The validated configuration of a project.

    ``config_file`` replaces the project file ``<root>/citeproof.toml`` (``--config``); the
    user file and the environment are read as usual. With ``rule_overlay`` the project's
    stored rule configuration is applied (:func:`apply_rule_config`).
    """
    loaded = load_config(
        project_root=project_root,
        known_providers=known_provider_names(plugins),
        project_file="default" if config_file is None else config_file,
        env=env,
        overrides=overrides,
        flag_values=flag_values,
    )
    if not rule_overlay:
        return loaded
    entries = project_rule_config(Path(project_root))
    if not entries:
        return loaded
    return apply_rule_config(loaded, entries, overrides=overrides, flag_values=flag_values)


def project_rule_config(root: Path) -> tuple[RuleConfigEntry, ...]:
    """The rule configuration stored in the project state (empty without a project store)."""
    path = project_store_path(root)
    if not path.is_file():
        return ()
    with _open(path, PROJECT_STORE_SCHEMA) as conn:
        return ProjectStore(conn).rule_config()


def apply_rule_config(
    loaded: LoadedConfig,
    entries: Sequence[RuleConfigEntry],
    *,
    overrides: Sequence[str] = (),
    flag_values: Mapping[str, Any] | None = None,
) -> LoadedConfig:
    """``loaded`` with the project's stored rule configuration applied.

    An entry with a severity overrides the rule's severity (``rules.severity_overrides``); an
    entry without one keeps what the configuration files say. ``disabled`` is explicit: true
    disables the rule, false enables it even when a configuration file disables it. Keys given
    as ``--set`` overrides or flag values win over the stored entries.
    """
    named: set[tuple[str, ...]] = {parse_set_override(arg)[0] for arg in overrides}
    named.update(tuple(k.split(".")) for k in (flag_values or {}))
    rules = loaded.config.rules
    sev_locked = ("rules",) in named or ("rules", "severity_overrides") in named
    dis_locked = ("rules",) in named or ("rules", "disabled") in named
    severity = dict(rules.severity_overrides)
    disabled = set(rules.disabled)
    layer: dict[str, Any] = {}
    for entry in sorted(entries, key=lambda e: e.rule_id):
        if (
            entry.severity is not None
            and not sev_locked
            and ("rules", "severity_overrides", entry.rule_id) not in named
        ):
            severity[entry.rule_id] = entry.severity
            layer.setdefault("severity_overrides", {})[entry.rule_id] = entry.severity.value
        if not dis_locked:
            if entry.disabled:
                disabled.add(entry.rule_id)
            else:
                disabled.discard(entry.rule_id)
    if severity == dict(rules.severity_overrides) and disabled == set(rules.disabled):
        return loaded
    if disabled != set(rules.disabled):
        layer["disabled"] = sorted(disabled)
    new_rules = RulesConfig.model_validate(
        {
            **{name: getattr(rules, name) for name in RulesConfig.model_fields},
            "severity_overrides": dict(sorted(severity.items())),
            "disabled": tuple(sorted(disabled)) if disabled != set(rules.disabled) else rules.disabled,
        }
    )
    config = CiteProofConfig.model_validate(
        {**{name: getattr(loaded.config, name) for name in CiteProofConfig.model_fields}, "rules": new_rules}
    )
    state_layer = ConfigLayer(
        kind="project",
        label=RULE_CONFIG_LABEL,
        data={"rules": layer},
        key_lines={},
        env_names={},
        set_args={},
    )
    files = [i for i, lay in enumerate(loaded.layers) if lay.kind in ("defaults", "user", "project")]
    at = (files[-1] + 1) if files else len(loaded.layers)
    layers = (*loaded.layers[:at], state_layer, *loaded.layers[at:])
    return LoadedConfig(config=config, layers=layers, diagnostics=loaded.diagnostics)


def user_store_path(env: Mapping[str, str] | None = None) -> Path:
    """Location of the user store (cache, evidence, snapshots) for this user."""
    return default_user_store_path(os.environ if env is None else env)


def project_id_for(root: str | os.PathLike[str]) -> str:
    """Stable id of a project directory (a hash of its resolved path; not part of results)."""
    resolved = Path(root).resolve().as_posix()
    return hashlib.sha256(resolved.encode("utf-8", "surrogateescape")).hexdigest()[:16]


#: A local run number: ASCII digits only, no leading zero, small enough for SQLite.
_RUN_NUMBER: Final = re.compile(r"[1-9][0-9]{0,17}")


def format_run_id(project_id: str, number: int) -> str:
    return f"{project_id}-{number}"


def parse_run_id(run_id: str) -> tuple[str, int]:
    """``(project_id, local run number)`` of a run id; malformed ids are not found."""
    project_id, sep, number = run_id.rpartition("-")
    if not sep or not project_id or _RUN_NUMBER.fullmatch(number) is None:
        raise NotFoundError(f"run {run_id!r} does not exist (run ids look like '<project>-<number>')")
    return project_id, int(number)


# ----------------------------------------------------------------------------- bibliography of a .tex
#: Upper bound on the LaTeX files read while looking for the bibliography of a .tex input.
_MAX_TEX_SCAN: Final = 200
#: Upper bound on the size of one LaTeX file read while looking for its bibliography.
_MAX_TEX_BYTES: Final = 32 * 1024 * 1024


@dataclass(frozen=True)
class TexBibliography:
    """What a ``.tex`` input (with the files it includes) says about its bibliography."""

    found: tuple[Path, ...]
    missing: tuple[str, ...]
    cites: bool
    has_bibitems: bool
    #: The files it includes (``\input``, ``\include`` and the like), found on disk.
    includes: tuple[Path, ...] = ()


def _read_small(path: Path) -> bytes | None:
    try:
        if path.stat().st_size > _MAX_TEX_BYTES:
            return None
        return path.read_bytes()
    except OSError:
        return None


def tex_bibliography(tex: Path) -> TexBibliography:
    """The bibliography files a ``.tex`` file names (``\\bibliography``, ``\\addbibresource``,
    also in the files it includes), resolved as LaTeX does from the main file's folder, and its
    ``.bbl`` file when no named database exists."""
    base = tex.parent
    queue: list[tuple[Path, str]] = [(tex, tex.name)]
    seen: set[str] = {tex.name}
    found: list[Path] = []
    missing: list[str] = []
    cites = False
    bibitems = False
    while queue and len(seen) <= _MAX_TEX_SCAN:
        path, rel = queue.pop(0)
        data = _read_small(path)
        if data is None:
            continue
        scan = scan_tex(data, path=rel)
        cites = cites or any(cmd.status == "active" for cmd in scan.commands)
        bibitems = bibitems or bool(scan.bibitems)
        for res in scan.bib_resources:
            name = res.name.replace("\\", "/")
            if res.command == "bibliography" and not name.lower().endswith(".bib"):
                name += ".bib"
            target = Path(name) if Path(name).is_absolute() else base / name
            if target.is_file():
                if target not in found:
                    found.append(target)
            elif name not in missing:
                missing.append(name)
        for inc in scan.includes:
            for cand in include_candidates(rel, "", inc):
                if cand in seen:
                    break
                full = base / cand
                if full.is_file():
                    seen.add(cand)
                    queue.append((full, cand))
                    break
    if not found:
        bbl = tex.with_suffix(".bbl")
        if bbl.is_file():
            found.append(bbl)
    includes = tuple(sorted({base / cand for cand in seen if cand != tex.name}, key=str))
    return TexBibliography(tuple(found), tuple(missing), cites, bibitems, includes)


# ----------------------------------------------------------------------------- one run
@dataclass(frozen=True)
class RunEnvironment:
    """How a run reaches the outside world.

    ``user_store`` is the user store database (``None``: no user store at all, as with
    ``--no-store``); ``network`` replaces the HTTP client of online runs (tests pass recorded
    answers). ``dataset_store`` is another store whose installed datasets the run reads
    (read-only) instead of the user store's: a person on a shared server keeps evidence in their
    own store but reads the datasets the server's owner installed. ``queue_owner`` and
    ``queue_limit`` cap the runs one person has waiting or running on a shared run worker.
    """

    clock: Clock = field(default_factory=SystemClock)
    sleeper: Sleeper = field(default_factory=SystemClock)
    plugins: PluginSet = field(default_factory=PluginSet)
    user_store: Path | None = None
    network: Transport | None = None
    input_limits: InputLimits = DEFAULT_LIMITS
    #: Progress of the registry lookups: (records looked up, records in total).
    on_progress: Callable[[int, int], None] | None = None
    dataset_store: Path | None = None
    queue_owner: str | None = None
    queue_limit: int | None = None


@dataclass(frozen=True)
class RunRequest:
    """One analysis: input paths (relative to ``project_root``), configuration and options.

    In replay mode ``options.snapshot`` is a ``.cpsnap`` bundle path or a snapshot id (or a
    unique prefix of at least 8 characters) of a snapshot in the user store.
    """

    project_root: Path
    paths: tuple[str, ...]
    config: CiteProofConfig
    options: RunOptions


@dataclass(frozen=True)
class RunResult:
    """A finished run: the pipeline outcome and where its state and files went."""

    outcome: RunOutcome
    project_id: str
    run_id: str | None
    output_dir: Path
    written: tuple[str, ...]
    created_user_store: bool


class _RecordingProjectStore(ProjectStore):
    """A project store that reports the local id of the run it starts (run worker)."""

    def __init__(self, conn: sqlite3.Connection, *, clock: Clock, on_start: Callable[[int], None]) -> None:
        super().__init__(conn, clock=clock)
        self._on_start = on_start

    def start_run(
        self,
        *,
        command: str,
        mode: RunMode,
        config_hash: str,
        rules_hash: str,
        as_of_date: str,
        state: StateHashes | None = None,
        snapshot_id: str | None = None,
        started_at: datetime | None = None,
    ) -> int:
        run_id = super().start_run(
            command=command,
            mode=mode,
            config_hash=config_hash,
            rules_hash=rules_hash,
            as_of_date=as_of_date,
            state=state,
            snapshot_id=snapshot_id,
            started_at=started_at,
        )
        self._on_start(run_id)
        return run_id


def _resolve_snapshot(ref: str, user_conn: sqlite3.Connection | None, clock: Clock) -> ReplayInput:
    """The snapshot a replay answers from: a bundle file, or an id (prefix) in the user store."""
    path = Path(ref)
    looks_like_file = ref.endswith(SNAPSHOT_SUFFIX) or os.sep in ref or "/" in ref
    if path.is_file():
        bundle = read_bundle(path)
        return ReplayInput(manifest=bundle.manifest, source=bundle)
    if looks_like_file:
        raise SnapshotError(f"snapshot bundle {ref} does not exist")
    if user_conn is None:
        raise SnapshotError(
            f"snapshot {ref} is not a file, and the user store is not available to look it up"
        )
    store = EvidenceStore(user_conn, clock=clock)
    wanted = ref.strip().lower()
    if len(wanted) < _MIN_ID_PREFIX:
        raise SnapshotError(f"snapshot id {ref!r} is too short (give at least {_MIN_ID_PREFIX} characters)")
    matches = [s.snapshot_id for s in store.list_snapshots() if s.snapshot_id.startswith(wanted)]
    if not matches:
        raise SnapshotError(f"snapshot {ref} is neither a .cpsnap file nor a snapshot in the user store")
    if len(matches) > 1:
        raise SnapshotError(f"snapshot id prefix {ref} is ambiguous ({len(matches)} snapshots match)")
    source = store.snapshot_source(matches[0])
    return ReplayInput(manifest=source.manifest, source=source)


@contextmanager
def _open(path: Path, schema: Any) -> Iterator[sqlite3.Connection]:
    conn = open_database(path, schema)
    try:
        yield conn
    finally:
        conn.close()


def execute_run(
    request: RunRequest,
    env: RunEnvironment,
    *,
    on_started: Callable[[str], None] | None = None,
) -> RunResult:
    """Run one analysis synchronously in the calling thread (see the module docstring)."""
    options = request.options
    root = request.project_root
    project_id = project_id_for(root)
    with ExitStack() as stack:
        user_conn: sqlite3.Connection | None = None
        created = False
        if env.user_store is not None and not options.no_store:
            created = not env.user_store.exists()
            user_conn = stack.enter_context(_open(env.user_store, USER_STORE_SCHEMA))
        dataset_conn: sqlite3.Connection | None = None
        if (
            user_conn is not None
            and env.dataset_store is not None
            and env.dataset_store != env.user_store
            and options.mode is not RunMode.REPLAY
        ):
            dataset_conn = open_dataset_reader(env.dataset_store)
            if dataset_conn is not None:
                stack.callback(dataset_conn.close)
        replay = None
        if options.mode is RunMode.REPLAY:
            assert options.snapshot is not None
            replay = _resolve_snapshot(options.snapshot, user_conn, env.clock)
        project_store: ProjectStore | None = None
        local_run: list[int] = []
        if not options.dry_run:
            conn = stack.enter_context(_open(project_store_path(root), PROJECT_STORE_SCHEMA))

            def started(number: int) -> None:
                local_run.append(number)
                if on_started is not None:
                    on_started(format_run_id(project_id, number))

            project_store = _RecordingProjectStore(conn, clock=env.clock, on_start=started)
            project_store.set_project(project_id, root.name or root.as_posix(), root.as_posix())
        runtime = Runtime(
            clock=env.clock,
            sleeper=env.sleeper,
            project_root=str(root),
            plugins=env.plugins,
            user_conn=user_conn,
            dataset_conn=dataset_conn,
            project_store=project_store,
            network=env.network if options.mode is RunMode.ONLINE else None,
            replay=replay,
            input_limits=env.input_limits,
            on_progress=env.on_progress,
        )
        outcome = run_pipeline(request.paths, config=request.config, options=options, runtime=runtime)
    out_dir = output_directory(request.config, root)
    written = () if options.dry_run else tuple(sorted(outcome.outputs))
    return RunResult(
        outcome=outcome,
        project_id=project_id,
        run_id=format_run_id(project_id, local_run[0]) if local_run else None,
        output_dir=out_dir,
        written=written,
        created_user_store=created,
    )


def evaluate_run_gate(outcome: RunOutcome, config: CiteProofConfig) -> GateDecision:
    """The CI gate of a run: ``ci.fail_on`` over new, unsuppressed results, plus regressions."""
    return evaluate_gate(
        outcome.result.issues,
        fail_on=config.ci.fail_on,
        fail_on_regression=config.ci.fail_on_regression,
        regressions=outcome.regressions,
    )


#: Report formats that need the bytes of the inputs (only a full ``check`` keeps them).
SOURCE_FORMATS: Final[frozenset[str]] = frozenset({"bib-corrected", "diff"})


def report_files(
    result: RunResult,
    config: CiteProofConfig,
    *,
    plugins: PluginSet,
    write: bool,
    explicit_formats: Sequence[str] = (),
) -> RunResult:
    """Report files for a run whose command has no report stage (``verify``).

    The formats of ``report.formats`` are rendered from the finished report, except the ones
    that need the input bytes (corrected ``.bib`` copies and the diff); naming one of those
    explicitly (``explicit_formats``) is a usage error. The files are written below
    ``report.output_dir`` when ``write`` is true.
    """
    named = set(expand_formats(explicit_formats)) & SOURCE_FORMATS
    aliases = {f.strip().lower() for f in explicit_formats} & set(ALIASES)
    direct = {f.strip().lower() for f in explicit_formats} & SOURCE_FORMATS
    if direct or (named and not aliases):
        raise UsageError(
            f"this command does not produce {', '.join(sorted(named | direct))}: "
            "use 'citeproof check' for corrected .bib copies and the diff"
        )
    formats = tuple(f for f in expand_formats(config.report.formats) if f not in SOURCE_FORMATS)
    outcome = result.outcome
    ctx = RunContext(
        config=config,
        options=RunOptions(command=outcome.manifest.command, mode=RunMode.OFFLINE, dry_run=True),
        as_of_date=outcome.manifest.as_of_date,
        checks=builtin_registry(),
        plugins=plugins,
        relevance=load_relevance_table(),
    )
    outputs = report_stage.run(
        ctx,
        report_stage.ReportIn(
            outcome.report,
            formats,
            evidence=outcome.evidence,
            merge_probable=config.duplicates.merge_probable,
        ),
    ).outputs
    written = report_stage.write_outputs(outputs, result.output_dir) if write else ()
    return replace(result, outcome=replace(outcome, outputs=outputs), written=written)


def baseline_bytes(outcome: RunOutcome) -> bytes:
    """The canonical baseline file of a run (every unsuppressed result above ``off``)."""
    return dump_baseline(outcome.result.issues, tool=__version__, rules_sha256=outcome.manifest.rules_hash)


# ----------------------------------------------------------------------------- run worker
@dataclass
class QueuedRun:
    """A run handed to the worker. ``run_id`` is set once the run is recorded in its project
    store; ``future`` ends with the run (or with the error that stopped it before it was
    recorded). Display state only: nothing here enters results."""

    ticket: str
    project_id: str
    position: int
    owner: str | None = None
    future: Future[RunResult] | None = None
    run_id: str | None = None
    started: threading.Event = field(default_factory=threading.Event)
    counts: list[int] = field(default_factory=lambda: [0, 0])


@dataclass(frozen=True)
class QueueState:
    """Where a queued run is: ``queued`` (waiting for ``ahead`` earlier runs, the first of which
    is ``running``), ``started`` (``run_id`` is set) or ``failed`` before it was recorded."""

    ticket: str
    project_id: str
    status: str  # queued | started | failed
    run_id: str | None
    ahead: int
    running: str | None
    error: BaseException | None


class RunWorker:
    """Executes runs one at a time in a single background thread (one SQLite writer).

    :meth:`enqueue` returns at once, so a request never waits for another run; :meth:`submit`
    waits until the run is recorded (the REST API answers with its run id).
    """

    def __init__(self) -> None:
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="citeproof-run")
        self._lock = threading.Lock()
        self._jobs: dict[str, QueuedRun] = {}  # by run id
        self._tickets: dict[str, QueuedRun] = {}
        self._submitted = 0
        self._reserved: dict[str, int] = {}  # places held by :meth:`reserve`, by queue owner

    def _check_room(self, env: RunEnvironment, *, held: int = 0) -> None:
        """Raise :class:`QueueFullError` when the queue owner of ``env`` has no free place; the
        caller holds the lock. ``held`` places reserved by the caller itself are not counted."""
        if env.queue_owner is None or env.queue_limit is None:
            return
        pending = sum(
            1
            for j in self._tickets.values()
            if j.owner == env.queue_owner and (j.future is None or not j.future.done())
        )
        pending += self._reserved.get(env.queue_owner, 0) - held
        if pending >= env.queue_limit:
            raise QueueFullError(
                f"you already have {pending} checks waiting or running on this server "
                f"(at most {env.queue_limit}): start another one when one of them has finished"
            )

    @contextmanager
    def reserve(self, env: RunEnvironment) -> Iterator[None]:
        """Hold one queue place of the owner of ``env`` while a new project is prepared, so that
        a request that would be refused is refused before it writes anything. Inside the block,
        pass ``reserved=True`` to :meth:`enqueue`; the place is released when the block ends."""
        owner = env.queue_owner
        if owner is None or env.queue_limit is None:
            yield
            return
        with self._lock:
            self._check_room(env)
            self._reserved[owner] = self._reserved.get(owner, 0) + 1
        try:
            yield
        finally:
            with self._lock:
                left = self._reserved[owner] - 1
                if left:
                    self._reserved[owner] = left
                else:
                    del self._reserved[owner]

    def enqueue(self, request: RunRequest, env: RunEnvironment, *, reserved: bool = False) -> QueuedRun:
        """Queue a run and return at once; see :meth:`queue_state` for where it is. With
        ``reserved``, the caller holds a place from :meth:`reserve` for this run."""
        if request.options.dry_run:
            raise UsageError("a run started through the service is always recorded: dry-run is not available")
        with self._lock:
            self._check_room(env, held=1 if reserved and env.queue_owner in self._reserved else 0)
            self._submitted += 1
            job = QueuedRun(
                ticket=f"{self._submitted:06d}{secrets.token_hex(6)}",
                project_id=project_id_for(request.project_root),
                position=self._submitted,
                owner=env.queue_owner,
            )
            self._tickets[job.ticket] = job
        outer = env.on_progress

        def on_progress(done: int, total: int) -> None:
            job.counts[0], job.counts[1] = done, total
            if outer is not None:
                outer(done, total)

        def on_started(run_id: str) -> None:
            with self._lock:
                job.run_id = run_id
                self._jobs[run_id] = job
            job.started.set()

        tracked = replace(env, on_progress=on_progress)
        job.future = self._executor.submit(execute_run, request, tracked, on_started=on_started)
        return job

    def submit(self, request: RunRequest, env: RunEnvironment, *, timeout_s: float = 600.0) -> str:
        """Queue a run and return its run id once the run is recorded in the project store.

        Errors raised before the run is recorded (configuration, inputs, snapshot) are raised
        here; later ones are reported by :meth:`error` and the stored run status ``failed``.
        A run that has not started after ``timeout_s`` stays queued (and is still tracked).
        """
        job = self.enqueue(request, env)
        return self.wait_started(job, timeout_s)

    def wait_started(self, job: QueuedRun, timeout_s: float) -> str:
        """The run id of a queued run once it is recorded; raises the error that stopped it
        before that, or :class:`UsageError` when it has not started within ``timeout_s``."""
        assert job.future is not None
        remaining = timeout_s
        while not job.started.wait(min(0.02, max(remaining, 0.0))):
            if job.future.done():
                job.future.result()  # raises the error that stopped the run before it was recorded
                break
            remaining -= 0.02
            if remaining <= 0:
                raise UsageError("the run did not start in time: another run is still in progress")
        if job.run_id is None:  # pragma: no cover - a finished non-dry run always records itself
            raise UsageError("the run finished without being recorded")
        return job.run_id

    def queue_state(self, ticket: str) -> QueueState:
        """Where the queued run ``ticket`` is (``NotFoundError`` for an unknown ticket)."""
        with self._lock:
            job = self._tickets.get(ticket)
            if job is None:
                raise NotFoundError(
                    "this queued check is not known to the server (it may have been restarted)"
                )
            waiting = [
                j
                for j in self._tickets.values()
                if j.position < job.position and j.future is not None and not j.future.done()
            ]
        running = next((j.run_id for j in sorted(waiting, key=lambda j: j.position) if j.run_id), None)
        error: BaseException | None = None
        if job.run_id is not None:
            status = "started"
        elif job.future is not None and job.future.done():
            error = job.future.exception()
            status = "failed" if error is not None else "started"
        else:
            status = "queued"
        return QueueState(
            ticket=job.ticket,
            project_id=job.project_id,
            status=status,
            run_id=job.run_id,
            ahead=len(waiting),
            running=running,
            error=error,
        )

    def queued_projects(self) -> frozenset[str]:
        """Projects with a run that is waiting to start."""
        with self._lock:
            return frozenset(
                j.project_id
                for j in self._tickets.values()
                if j.run_id is None and j.future is not None and not j.future.done()
            )

    def progress(self, run_id: str) -> tuple[int, int] | None:
        """``(records looked up, records to look up)`` of a run started by this worker, as last
        reported by the pipeline (``(0, 0)`` before the lookups begin); ``None`` for other runs.
        Display only: progress never enters results."""
        with self._lock:
            job = self._jobs.get(run_id)
            return None if job is None else (job.counts[0], job.counts[1])

    def future(self, run_id: str) -> Future[RunResult] | None:
        with self._lock:
            job = self._jobs.get(run_id)
            return None if job is None else job.future

    def error(self, run_id: str) -> BaseException | None:
        """The error that ended a failed run started by this worker (``None`` otherwise)."""
        fut = self.future(run_id)
        if fut is None or not fut.done():
            return None
        return fut.exception()

    def wait(self, run_id: str, timeout_s: float | None = None) -> RunResult:
        """Block until a run started by this worker has finished; re-raises its error."""
        fut = self.future(run_id)
        if fut is None:
            raise NotFoundError(f"run {run_id} was not started by this process")
        return fut.result(timeout=timeout_s)

    def shutdown(self) -> None:
        self._executor.shutdown(wait=True)


# ----------------------------------------------------------------------------- projects
@dataclass(frozen=True)
class RunStatus:
    """What a status endpoint shows about one run (no results; see the report for those)."""

    run_id: str
    project_id: str
    command: str
    mode: RunMode
    status: str  # running | finished | failed
    as_of_date: str
    started_at: datetime
    finished_at: datetime | None
    result_hash: str | None
    error_code: str | None
    error_message: str | None


def diagnostic_message(d: Diagnostic) -> str:
    """The message of a parser or extractor diagnostic."""
    return render_diagnostic(d)


def check_input_content(data: bytes, name: str) -> None:
    """Refuse bytes that are not a supported input format (:class:`UnsupportedFormatError`)."""
    detect_format(data, name)


#: File names Windows reserves for devices, with any extension (case-insensitive).
WINDOWS_RESERVED_NAMES: Final[frozenset[str]] = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"COM{i}" for i in (*range(1, 10), "¹", "²", "³")}
    | {f"LPT{i}" for i in (*range(1, 10), "¹", "²", "³")}
)


def is_reserved_windows_name(name: str) -> bool:
    """True for names such as ``CON``, ``nul.txt`` or ``COM1.bib``."""
    stem = name.split(".", 1)[0].rstrip(" ").upper()
    return stem in WINDOWS_RESERVED_NAMES


#: Settings a run started through the services (REST API, web UI) may override. Paths,
#: output folders, the network, privacy, cache and sandbox settings stay with the user's
#: configuration files.
REMOTE_OVERRIDE_PREFIXES: Final[tuple[tuple[str, ...], ...]] = (
    ("ci",),
    ("duplicates",),
    ("manuscript",),
    ("matching",),
    ("pdf",),
    ("report", "formats"),
    ("rules", "builtin"),
    ("rules", "disabled"),
    ("rules", "severity_overrides"),
    ("style", "csl_engine_order"),
    ("style", "locale"),
    ("style", "require_engine"),
    ("style", "style"),
    ("verdict",),
)


def check_remote_overrides(overrides: Sequence[str]) -> None:
    """Refuse overrides of settings that a remote client must not change (paths, output folder,
    network, privacy, cache, sandbox, API keys); ``providers.<name>.enabled`` is allowed."""
    for arg in overrides:
        path, _value = parse_set_override(arg)
        if len(path) == 3 and path[0] == "providers" and path[2] == "enabled":
            continue
        if not any(path[: len(prefix)] == prefix for prefix in REMOTE_OVERRIDE_PREFIXES):
            raise UsageError(
                f"the setting {'.'.join(path)} cannot be changed for a run started through the API; "
                "set it in citeproof.toml or the user configuration instead",
                hint="Allowed: ci.*, duplicates.*, manuscript.*, matching.*, pdf.*, report.formats, "
                "rules.builtin, rules.disabled, rules.severity_overrides, style.style, style.locale, "
                "style.csl_engine_order, style.require_engine, verdict.*, providers.<name>.enabled.",
            )


_UPLOAD_MAX_DEPTH: Final = 16
_UPLOAD_MAX_PART: Final = 120


def _upload_relpath(rel: str) -> str:
    """A checked relative POSIX path of an uploaded file (:meth:`LocalProjectService.store_uploads`).

    Refuses absolute paths, drive letters, ``.``/``..`` segments, control characters, reserved
    Windows device names and suffixes other than :data:`UPLOAD_SUFFIXES`.
    """
    text = rel.replace("\\", "/")
    parts = text.split("/")
    bad = (
        not text
        or text.startswith("/")
        or len(parts) > _UPLOAD_MAX_DEPTH
        or any(
            not part
            or part in (".", "..")
            or len(part) > _UPLOAD_MAX_PART
            or ":" in part
            or any(ord(c) < 32 or c in '*?"<>|' for c in part)
            or part.endswith((".", " "))
            or is_reserved_windows_name(part)
            for part in parts
        )
    )
    if bad:
        raise InputError(f"{rel!r} is not a safe relative file name for an upload")
    if not parts[-1].lower().endswith(UPLOAD_SUFFIXES):
        raise UnsupportedFormatError(f"{rel}: only {', '.join(UPLOAD_SUFFIXES)} files can be added as inputs")
    return "/".join(parts)


def _require_bibliography(root: Path, paths: Sequence[str]) -> None:
    """Refuse ``.tex`` uploads that cite references when nothing in the upload holds them."""
    if any(p.lower().endswith((".bib", ".bbl", ".pdf")) for p in paths):
        return
    for rel in paths:
        if not rel.lower().endswith(".tex"):
            continue
        bib = tex_bibliography(root / rel)
        if bib.found or not bib.cites or bib.has_bibitems:
            continue
        name = rel.rsplit("/", 1)[-1]
        if bib.missing:
            raise InputError(
                f"{name} uses the bibliography {', '.join(bib.missing)}, which was not uploaded",
                hint="Upload the .bib file together with the .tex file, or upload the whole LaTeX "
                "project as a .zip archive.",
            )
        raise InputError(
            f"{name} cites references but names no bibliography and has no .bbl file next to it",
            hint="Upload the .bib file together with the .tex file, or upload the whole LaTeX "
            "project as a .zip archive.",
        )


class ProjectRegistry:
    """The project directories a service instance knows, by project id.

    Projects are the given ``roots`` plus every subdirectory of ``workspace`` that holds a
    project store (``.citeproof/project.sqlite``). :meth:`create` makes a new project directory
    below ``workspace``.
    """

    def __init__(self, roots: Sequence[str | os.PathLike[str]] = (), workspace: Path | None = None) -> None:
        self._lock = threading.Lock()
        self._roots: dict[str, Path] = {}
        self.workspace = workspace
        for root in roots:
            self.register(root)

    def register(self, root: str | os.PathLike[str]) -> str:
        path = Path(root).resolve()
        if not path.is_dir():
            raise InputError(f"project directory {os.fspath(root)} does not exist")
        pid = project_id_for(path)
        with self._lock:
            self._roots[pid] = path
        return pid

    def create(self, name: str) -> str:
        """A new, empty project directory ``<workspace>/<name>``."""
        if self.workspace is None:
            raise UsageError("no workspace directory is configured for new projects")
        clean = name.strip()
        if (
            not clean
            or clean in (".", "..")
            or any(c in clean for c in '/\\:*?"<>|\x00')
            or any(ord(c) < 32 for c in clean)
            or clean.endswith((".", " "))
            or is_reserved_windows_name(clean)
        ):
            raise UsageError(
                f"invalid project name {name!r}: use letters, digits, '-', '_' or '.' (not at the end), "
                "and not a reserved Windows device name such as CON or NUL"
            )
        path = self.workspace / clean
        if path.exists():
            raise UsageError(f"a project named {clean!r} already exists")
        path.mkdir(parents=True)
        pid = self.register(path)
        with _open(project_store_path(path), PROJECT_STORE_SCHEMA) as conn:
            ProjectStore(conn).set_project(pid, clean, path.as_posix())
        return pid

    def forget(self, project_id: str) -> None:
        """Stop serving a project whose folder was removed."""
        with self._lock:
            self._roots.pop(project_id, None)

    def _scan(self) -> None:
        if self.workspace is None or not self.workspace.is_dir():
            return
        for child in sorted(self.workspace.iterdir()):
            if child.is_dir() and project_store_path(child).is_file():
                pid = project_id_for(child)
                with self._lock:
                    self._roots.setdefault(pid, child.resolve())

    def root(self, project_id: str) -> Path:
        with self._lock:
            path = self._roots.get(project_id)
        if path is None:
            self._scan()
            with self._lock:
                path = self._roots.get(project_id)
        if path is None:
            raise NotFoundError(f"project {project_id} does not exist")
        return path

    def ids(self) -> tuple[str, ...]:
        self._scan()
        with self._lock:
            return tuple(sorted(self._roots))


@contextmanager
def _project_store(root: Path, clock: Clock) -> Iterator[ProjectStore]:
    with _open(project_store_path(root), PROJECT_STORE_SCHEMA) as conn:
        yield ProjectStore(conn, clock=clock)


class LocalProjectService:
    """:class:`~citeproof.pipeline.services.ProjectService` over local project directories."""

    def __init__(
        self,
        registry: ProjectRegistry,
        env: RunEnvironment,
        worker: RunWorker,
        *,
        config_loader: Callable[[Path, Sequence[str]], CiteProofConfig] | None = None,
    ) -> None:
        self.registry = registry
        self.env = env
        self.worker = worker
        self._config_loader = config_loader

    def project(self, project_id: str) -> ProjectInfo:
        root = self.registry.root(project_id)
        with _project_store(root, self.env.clock) as store:
            info = store.project(project_id)
        return info if info is not None else ProjectInfo(project_id, root.name, root.as_posix())

    def projects(self) -> tuple[ProjectInfo, ...]:
        return tuple(self.project(pid) for pid in self.registry.ids())

    def create_project(self, name: str) -> ProjectInfo:
        return self.project(self.registry.create(name))

    def inputs(self, project_id: str) -> tuple[InputArtifact, ...]:
        root = self.registry.root(project_id)
        with _project_store(root, self.env.clock) as store:
            return tuple(sorted(store.inputs(), key=lambda a: (a.path, a.artifact_id)))

    def add_inputs(self, project_id: str, paths: tuple[str, ...]) -> tuple[str, ...]:
        """Register files of the project directory as inputs; returns their artifact ids."""
        root = self.registry.root(project_id)
        raws = read_inputs(root, paths, self.env.input_limits)
        artifacts: list[InputArtifact] = []
        for raw in raws:
            detection = detect_format(raw.data, raw.rel_path)
            encoding = None if detection.format is InputFormat.PDF else decode_text(raw.data).encoding
            artifacts.append(
                InputArtifact(
                    artifact_id=raw.artifact_id,
                    path=raw.rel_path,
                    format=detection.format,
                    role=detection.role,
                    size=raw.size,
                    encoding=encoding,
                )
            )
        with _project_store(root, self.env.clock) as store:
            for art in artifacts:
                store.add_input(art)
        return tuple(a.artifact_id for a in artifacts)

    def discard_if_empty(self, project_id: str) -> bool:
        """Remove a project that has neither inputs nor runs (one whose first upload was refused).

        Only what :meth:`ProjectRegistry.create` made is removed: the project store files and the
        then empty ``.citeproof`` and project folders. Returns True when the project is gone.
        """
        root = self.registry.root(project_id)
        with _project_store(root, self.env.clock) as store:
            if store.inputs() or store.runs():
                return False
        db = project_store_path(root)
        for extra in ("", "-wal", "-shm", "-journal"):
            with contextlib.suppress(OSError):
                db.with_name(db.name + extra).unlink()
        for folder in (root / UPLOAD_FOLDER, db.parent, root):
            with contextlib.suppress(OSError):
                folder.rmdir()  # only when empty: nothing else is ever removed
        if root.exists():
            return False
        self.registry.forget(project_id)
        return True

    def store_uploads(self, project_id: str, files: Sequence[tuple[str, bytes]]) -> tuple[str, ...]:
        """Write one batch of uploaded files into the project and register them as inputs.

        ``files`` are ``(relative path, bytes)``: a file name, or the path of a file inside an
        uploaded LaTeX project archive. The batch is stored below
        ``uploads/<16 hex digits of its content hash>/`` with the relative paths kept, so the
        ``\\bibliography`` and ``\\input`` commands of a LaTeX project still find their files.
        Every path and every file's content is checked before anything is written; a batch
        whose ``.tex`` files cite references but whose bibliography is neither in the batch nor
        named by a file in it is refused, and the files it wrote are removed again. Returns the
        project-relative paths of the registered inputs, sorted.
        """
        if not files:
            raise InputError("no files were uploaded: add a .bib, .tex, .bbl, .aux or .pdf file")
        clean: dict[str, bytes] = {}
        for rel, data in files:
            path = _upload_relpath(rel)
            if path.casefold() in {p.casefold() for p in clean}:
                raise InputError(f"{rel}: the upload contains this file twice")
            check_input_content(data, path.rsplit("/", 1)[-1])
            clean[path] = data
        digest = hashlib.sha256()
        for path in sorted(clean):
            digest.update(path.encode("utf-8") + b"\x00" + hashlib.sha256(clean[path]).digest())
        folder = f"{UPLOAD_FOLDER}/{digest.hexdigest()[:16]}"
        root = self.registry.root(project_id)
        out = OutputDir(root)
        created: list[Path] = []
        try:
            for path in sorted(clean):
                target = out.target(f"{folder}/{path}")
                if target.is_file() and target.read_bytes() == clean[path]:
                    continue
                existed = target.exists()
                out.write_bytes(f"{folder}/{path}", clean[path])
                if not existed:
                    created.append(target)
            stored = tuple(f"{folder}/{path}" for path in sorted(clean))
            _require_bibliography(root, stored)
            self.add_inputs(project_id, stored)
        except BaseException:
            for target in created:
                with contextlib.suppress(OSError):
                    target.unlink()
            for parent in sorted({p.parent for p in created}, key=lambda p: -len(p.parts)):
                with contextlib.suppress(OSError):
                    while parent != root and parent.is_relative_to(root / UPLOAD_FOLDER):
                        parent.rmdir()  # only empty folders
                        parent = parent.parent
            raise
        return stored

    def _config(self, root: Path, overrides: Sequence[str]) -> CiteProofConfig:
        """The run configuration. A project with an active baseline in its state and no
        ``rules.baseline_file`` compares its runs with :data:`DEFAULT_BASELINE_FILE`."""
        if self._config_loader is not None:
            return self._config_loader(root, overrides)
        config = load_project_config(root, plugins=self.env.plugins, overrides=overrides).config
        if config.rules.baseline_file is not None or not (root / DEFAULT_BASELINE_FILE).is_file():
            return config
        if not project_store_path(root).is_file():
            return config
        with _project_store(root, self.env.clock) as store:
            active = store.active_baseline()
        if active is None:
            return config
        return load_project_config(
            root,
            plugins=self.env.plugins,
            overrides=overrides,
            flag_values={"rules.baseline_file": DEFAULT_BASELINE_FILE},
        ).config

    def start_run(self, project_id: str, options: RunOptions, *, overrides: Sequence[str] = ()) -> str:
        """Queue a run over the project's registered inputs; returns its run id.

        ``overrides`` come from a client of the service, so only the settings listed in
        :data:`REMOTE_OVERRIDE_PREFIXES` may be changed (:func:`check_remote_overrides`).
        """
        return self.worker.submit(self._run_request(project_id, options, overrides), self.env)

    def queue_run(
        self, project_id: str, options: RunOptions, *, overrides: Sequence[str] = (), reserved: bool = False
    ) -> QueuedRun:
        """Like :meth:`start_run`, but returns at once with the queued run (the web pages use
        it so that a page never waits for another check to finish). With ``reserved``, the
        caller holds a queue place from :meth:`reserve_queue_place`."""
        request = self._run_request(project_id, options, overrides)
        return self.worker.enqueue(request, self.env, reserved=reserved)

    def reserve_queue_place(self) -> contextlib.AbstractContextManager[None]:
        """Hold a place in the run queue while a new project is prepared (see
        :meth:`RunWorker.reserve`); raises :class:`QueueFullError` when there is none."""
        return self.worker.reserve(self.env)

    def _run_request(self, project_id: str, options: RunOptions, overrides: Sequence[str]) -> RunRequest:
        check_remote_overrides(overrides)
        root = self.registry.root(project_id)
        with _project_store(root, self.env.clock) as store:
            paths = tuple(sorted({a.path for a in store.inputs()}))
        if not paths:
            raise InputError(f"project {project_id} has no inputs: add a .bib, .tex, .bbl or .pdf file first")
        return RunRequest(
            project_root=root, paths=paths, config=self._config(root, overrides), options=options
        )


#: What a run status says about an unexpected failure: the exception text of a programming
#: error is not a message for users (it is in the server log).
INTERNAL_RUN_ERROR: Final = (
    "CiteProof hit an internal error and stopped this check. The details are in the server log; "
    "please report the problem together with the input files if you can share them."
)


def _run_error_message(err: BaseException | None) -> str | None:
    if err is None:
        return None
    if isinstance(err, CiteProofError):
        return str(err)
    return INTERNAL_RUN_ERROR


class LocalRunQueryService:
    """:class:`~citeproof.pipeline.services.RunQueryService` over the project stores."""

    def __init__(
        self, registry: ProjectRegistry, env: RunEnvironment, worker: RunWorker | None = None
    ) -> None:
        self.registry = registry
        self.env = env
        self.worker = worker

    def _record(self, run_id: str) -> tuple[str, RunRecord]:
        project_id, number = parse_run_id(run_id)
        try:
            root = self.registry.root(project_id)
        except NotFoundError:
            raise NotFoundError(f"run {run_id} does not exist") from None
        with _project_store(root, self.env.clock) as store:
            rec = store.run(number)
        if rec is None:
            raise NotFoundError(f"run {run_id} does not exist")
        return project_id, rec

    def runs(self, project_id: str) -> tuple[RunStatus, ...]:
        root = self.registry.root(project_id)
        with _project_store(root, self.env.clock) as store:
            records = store.runs()
        return tuple(self._status(project_id, r) for r in records)

    def _status(self, project_id: str, rec: RunRecord) -> RunStatus:
        run_id = format_run_id(project_id, rec.run_id)
        err = self.worker.error(run_id) if self.worker is not None else None
        return RunStatus(
            run_id=run_id,
            project_id=project_id,
            command=rec.command,
            mode=rec.mode,
            status=rec.status,
            as_of_date=rec.as_of_date,
            started_at=rec.started_at,
            finished_at=rec.finished_at,
            result_hash=rec.result_hash,
            error_code=err.code if isinstance(err, CiteProofError) else ("internal" if err else None),
            error_message=_run_error_message(err),
        )

    def status(self, run_id: str) -> RunStatus:
        project_id, rec = self._record(run_id)
        return self._status(project_id, rec)

    def manifest(self, run_id: str) -> RunManifest:
        _, rec = self._record(run_id)
        if rec.manifest is None:
            raise NotFoundError(f"run {run_id} has no manifest (status: {rec.status})")
        return rec.manifest

    def report(self, run_id: str) -> Report:
        project_id, rec = self._record(run_id)
        if rec.report_blob_sha256 is None:
            raise NotFoundError(f"run {run_id} has no report (status: {rec.status})")
        root = self.registry.root(project_id)
        with _project_store(root, self.env.clock) as store:
            data = store.report(rec.run_id)
        if data is None:  # pragma: no cover - guarded by report_blob_sha256 above
            raise NotFoundError(f"run {run_id} has no report")
        return Report.model_validate_json(data)

    def issues(
        self, run_id: str, *, severity: str | None = None, rule: str | None = None
    ) -> tuple[Issue, ...]:
        wanted: Severity | None = None
        if severity is not None:
            try:
                wanted = Severity(severity.strip().lower())
            except ValueError:
                raise UsageError(
                    f"unknown severity {severity!r} (use one of: {', '.join(s.value for s in Severity)})"
                ) from None
        issues = self.report(run_id).result.issues
        return tuple(
            i
            for i in issues
            if (wanted is None or i.severity is wanted) and (rule is None or i.rule_id == rule)
        )

    def latest_run(self, project_id: str, command: str | None = None) -> str | None:
        root = self.registry.root(project_id)
        with _project_store(root, self.env.clock) as store:
            rec = store.latest_finished_run(command)
        return None if rec is None else format_run_id(project_id, rec.run_id)


class LocalApprovalService:
    """:class:`~citeproof.pipeline.services.ApprovalService`: decisions on proposed corrections.

    A decision is stored in the project store of the project whose latest finished run proposed
    the correction, and recorded as USER evidence in the user store (when there is one), so a
    later run applies it and its ``RunManifest.state.approvals_sha256`` changes.
    """

    def __init__(self, registry: ProjectRegistry, env: RunEnvironment, runs: LocalRunQueryService) -> None:
        self.registry = registry
        self.env = env
        self.runs = runs

    def corrections(self, run_id: str) -> tuple[Correction, ...]:
        return self.runs.report(run_id).result.corrections

    def proposing_projects(
        self, correction_id: str, project_id: str | None = None
    ) -> tuple[tuple[str, Correction], ...]:
        """The projects (all, or only ``project_id``) whose latest finished run proposes
        ``correction_id``, in project id order. Correction ids are content hashes, so two
        projects with the same bibliography propose the same ids."""
        ids = (project_id,) if project_id is not None else tuple(sorted(self.registry.ids()))
        found: list[tuple[str, Correction]] = []
        for pid in ids:
            self.registry.root(pid)  # raises NotFoundError for an unknown project
            run_id = self.runs.latest_run(pid)
            if run_id is None:
                continue
            for corr in self.runs.report(run_id).result.corrections:
                if corr.correction_id == correction_id:
                    found.append((pid, corr))
                    break
        return tuple(found)

    def find(self, correction_id: str, project_id: str | None = None) -> tuple[str, Correction]:
        """The one project proposing ``correction_id`` and the correction; a correction that
        several projects propose needs ``project_id``."""
        found = self.proposing_projects(correction_id, project_id)
        if not found:
            where = f"project {project_id}" if project_id is not None else "any project"
            raise NotFoundError(f"correction {correction_id} is not proposed by the latest run of {where}")
        if len(found) > 1:
            raise UsageError(
                f"correction {correction_id} is proposed by several projects "
                f"({', '.join(pid for pid, _ in found)}): name the project with project_id"
            )
        return found[0]

    def _find(self, correction_id: str, project_id: str | None = None) -> tuple[Path, Correction]:
        pid, corr = self.find(correction_id, project_id)
        return self.registry.root(pid), corr

    def _user_evidence(self, decision: Mapping[str, Any]) -> str | None:
        if self.env.user_store is None:
            return None
        body = canonical_dumps(dict(decision))
        with _open(self.env.user_store, USER_STORE_SCHEMA) as conn:
            store = EvidenceStore(conn, clock=self.env.clock)
            sha = store.put_blob(body, media_type="application/json")
            evidence = Evidence.build(
                kind=EvidenceKind.USER,
                provider="user",
                adapter_version=__version__,
                outcome=Outcome.FOUND,
                response_sha256=sha,
                response_media_type="application/json",
                response_size=len(body),
                retrieved_at=self.env.clock.now(),
            )
            store.put_evidence(evidence)
        return evidence.evidence_id

    def decisions(self, project_id: str) -> dict[str, tuple[ApprovalState, str | None]]:
        """The stored decisions of a project: correction id to ``(state, note)``."""
        root = self.registry.root(project_id)
        with _project_store(root, self.env.clock) as store:
            return {a.correction_id: (a.state, a.note) for a in store.approvals()}

    def decide(self, correction_id: str, state: str, note: str, *, project_id: str | None = None) -> None:
        try:
            wanted = ApprovalState(state.strip().lower())
        except ValueError:
            wanted = None
        if wanted not in (ApprovalState.APPROVED, ApprovalState.REJECTED, ApprovalState.PROPOSED):
            raise UsageError(f"unknown decision {state!r} (use 'approved', 'rejected' or 'proposed' to undo)")
        root, correction = self._find(correction_id, project_id)
        with _project_store(root, self.env.clock) as store:
            if wanted is ApprovalState.PROPOSED:
                store.delete_approval(correction_id)
                return
            evidence_id = self._user_evidence(
                {"correction_id": correction_id, "decision": wanted.value, "note": note or ""}
            )
            store.set_approval(correction, wanted, note=note or None, evidence_id=evidence_id)


class LocalSuppressionService:
    """:class:`~citeproof.pipeline.services.SuppressionService` over the project stores."""

    def __init__(self, registry: ProjectRegistry, env: RunEnvironment) -> None:
        self.registry = registry
        self.env = env

    def list(self, project_id: str) -> tuple[SuppressionRecord, ...]:
        root = self.registry.root(project_id)
        with _project_store(root, self.env.clock) as store:
            return tuple(s.record for s in store.suppressions())

    def add(self, project_id: str, record: SuppressionRecord) -> None:
        root = self.registry.root(project_id)
        with _project_store(root, self.env.clock) as store:
            store.add_suppression(record)

    def remove(self, project_id: str, rule_id: str, identity: str) -> None:
        root = self.registry.root(project_id)
        with _project_store(root, self.env.clock) as store:
            matching = [
                s
                for s in store.suppressions()
                if s.record.rule_id == rule_id and s.record.identity == identity
            ]
            if not matching:
                raise NotFoundError(f"no suppression of {rule_id} for {identity}")
            for s in matching:
                store.delete_suppression(s.id)


@dataclass
class LocalServices:
    """The four application services over one set of projects, sharing one run worker."""

    projects: LocalProjectService
    runs: LocalRunQueryService
    approvals: LocalApprovalService
    suppressions: LocalSuppressionService
    worker: RunWorker
    registry: ProjectRegistry
    env: RunEnvironment

    @classmethod
    def open(
        cls,
        *,
        roots: Sequence[str | os.PathLike[str]] = (),
        workspace: Path | None = None,
        env: RunEnvironment | None = None,
    ) -> LocalServices:
        environment = env if env is not None else RunEnvironment(user_store=user_store_path())
        registry = ProjectRegistry(roots, workspace)
        worker = RunWorker()
        runs = LocalRunQueryService(registry, environment, worker)
        return cls(
            projects=LocalProjectService(registry, environment, worker),
            runs=runs,
            approvals=LocalApprovalService(registry, environment, runs),
            suppressions=LocalSuppressionService(registry, environment),
            worker=worker,
            registry=registry,
            env=environment,
        )

    def close(self) -> None:
        self.worker.shutdown()
