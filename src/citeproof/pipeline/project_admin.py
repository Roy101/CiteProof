"""Project administration services: rule configuration, suppressions, baselines, snapshots and
the user settings.

The web pages for these tasks call only this module and :mod:`citeproof.pipeline.service_impl`
(through :class:`AdminServices`), so they never touch the stores, the snapshot bundles or the
configuration files directly. The behaviour matches the REST API routes of the same name:

* **Rule configuration.** :meth:`AdminServices.set_rule_config` replaces a project's severity
  overrides and disabled rules, kept in ``.citeproof/project.sqlite`` and applied to every later
  run of the project (:func:`~citeproof.pipeline.service_impl.apply_rule_config`). Every entry
  is validated first; a refused update changes nothing and names each offending rule.
* **Suppressions** accept one finding each with a mandatory justification. They go to the
  project's suppression file (``rules.suppressions_file``) when it has one, otherwise to the
  project state. A suppression id is the first 16 hex digits of the SHA-256 of rule id,
  identity and value, as in the REST API, so ids do not depend on where a suppression is kept.
* **Baselines.** A baseline is taken from a finished run: the canonical baseline file is
  written to ``rules.baseline_file`` (default ``.citeproof/baseline.json``), recorded in the
  project state, made active, and the run's snapshot is pinned. :meth:`AdminServices.compare`
  sorts the findings of a run into new, unchanged, updated and absent ones.
* **Snapshots** of the local evidence store are listed, exported as deterministic ``.cpsnap``
  bundles and imported after every name, size and hash is verified.
* **User settings** live in the user configuration file
  (``$XDG_CONFIG_HOME/citeproof/config.toml``), the one file the configuration loader reads
  secrets from besides environment variables. :meth:`AdminServices.save_user_settings` edits
  only the keys it changes and keeps every other byte of the file (comments, order, other
  settings). The edited text is parsed again and must give exactly the intended values, and
  the whole configuration is validated, before the file is replaced atomically; otherwise
  nothing is written. Secret values are never returned: the views say only whether one is set.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import stat
import tempfile
import tomllib
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Final, Literal

from pydantic import SecretStr, ValidationError

from citeproof.adapters.clock import SystemClock, today_utc
from citeproof.adapters.fs.inputs import read_input
from citeproof.adapters.fs.outputs import OutputDir
from citeproof.adapters.http.cache import OfflineTerminal
from citeproof.adapters.storage.dataset_index import SqliteDatasetIndex
from citeproof.adapters.storage.evidence_store import EvidenceStore, SnapshotInfo
from citeproof.adapters.storage.project_store import BaselineRecord, ProjectStore, RuleConfigEntry
from citeproof.adapters.storage.sqlite import (
    PROJECT_STORE_SCHEMA,
    USER_STORE_SCHEMA,
    open_database,
    project_store_path,
)
from citeproof.config.loader import (
    SECRET_ENV_EMAIL,
    default_user_config_path,
    load_config,
    provider_env_var,
)
from citeproof.config.models import CiteProofConfig, NetworkConfig
from citeproof.errors import ConfigError, InputError, IntegrityError, UsageError
from citeproof.model.base import export_jsonable
from citeproof.model.enums import (
    BaselineState,
    IdentifierType,
    ProviderRole,
    RunMode,
    Severity,
    SuppressionStatus,
)
from citeproof.model.issue import Issue, SuppressionRecord, issue_sort_key
from citeproof.model.metrics import MetricDefinition
from citeproof.model.snapshot import SnapshotManifest
from citeproof.pipeline.admin import (
    MIN_SNAPSHOT_PREFIX,
    BaselineFile,
    RuleCatalogue,
    RuleFileCheck,
    baseline_from_report,
    compare_with_baseline,
    dump_suppressions,
    read_baseline,
    read_suppressions,
    rule_catalogue,
    validate_rule_texts,
)
from citeproof.pipeline.service_impl import (
    DEFAULT_BASELINE_FILE,
    SNAPSHOT_SUFFIX,
    LocalServices,
    NotFoundError,
    format_run_id,
    known_provider_names,
    load_project_config,
    parse_run_id,
    project_rule_config,
    provider_roles,
)
from citeproof.pipeline.stages.stats import load_metric_definitions
from citeproof.pipeline.wiring import NullDatasetIndex, provider_classes, provider_context
from citeproof.snapshot.bundle import export_snapshot, import_bundle, read_bundle

__all__ = [
    "BASELINE_STATES",
    "CONTACT_EMAIL_PROVIDERS",
    "MAX_API_KEY_CHARS",
    "MAX_RULE_PACK_BYTES",
    "AdminServices",
    "BaselineInfo",
    "BaselineOverview",
    "Comparison",
    "ProviderSetting",
    "ProviderUpdate",
    "RuleConfigChange",
    "RuleConfigError",
    "RuleConfigState",
    "SettingsError",
    "SettingsUpdate",
    "SnapshotSummary",
    "SuppressionEntry",
    "TomlEdit",
    "UserSettings",
    "apply_toml_edits",
    "suppression_id",
]

#: Providers that send the configured contact email with their requests (as ``mailto`` or
#: ``email``), and only when one is configured.
CONTACT_EMAIL_PROVIDERS: Final = frozenset({"crossref", "datacite", "europepmc", "pubmed"})
#: Longest API key accepted by the settings form.
MAX_API_KEY_CHARS: Final = 512
#: Largest rule pack accepted by :meth:`AdminServices.validate_rule_pack`.
MAX_RULE_PACK_BYTES: Final = 1024 * 1024
#: Baseline states in display order.
BASELINE_STATES: Final = (
    BaselineState.NEW,
    BaselineState.UPDATED,
    BaselineState.UNCHANGED,
    BaselineState.ABSENT,
)

_IDENTITY: Final = re.compile(r"^[0-9a-f]{32}$")
_RULE_ID: Final = re.compile(r"^[A-Z][A-Z0-9]*-[A-Z0-9]+-[0-9]{3}$")
_HEX_PREFIX: Final = re.compile(r"^[0-9a-f]{8,64}$")
_DATE: Final = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_PACK_NAME: Final = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
_STATUS_NAMES: Final = {
    "accepted": SuppressionStatus.ACCEPTED,
    "under-review": SuppressionStatus.UNDER_REVIEW,
    "underreview": SuppressionStatus.UNDER_REVIEW,
    "rejected": SuppressionStatus.REJECTED,
}
_REGISTRY_ROLES: Final = (ProviderRole.SEARCH_REGISTRY, ProviderRole.ID_REGISTRY)
_USER_FILE_MODE: Final = 0o600


# ----------------------------------------------------------------------------- errors
class RuleConfigError(UsageError):
    """A refused rule configuration: ``problems`` maps each offending rule id to its message."""

    def __init__(self, problems: Sequence[tuple[str, str]]) -> None:
        self.problems: tuple[tuple[str, str], ...] = tuple(problems)
        count = len(self.problems)
        super().__init__(
            "the rule configuration was not saved: "
            + ("one entry is not valid" if count == 1 else f"{count} entries are not valid")
        )


class SettingsError(UsageError):
    """Refused settings: ``problems`` maps each offending form field to its message."""

    def __init__(self, message: str, problems: Sequence[tuple[str, str]] = ()) -> None:
        self.problems: tuple[tuple[str, str], ...] = tuple(problems)
        super().__init__(message)


# ----------------------------------------------------------------------------- views
@dataclass(frozen=True, slots=True)
class RuleConfigChange:
    """The wanted configuration of one rule: a severity override (``None``: the rule's own or
    the configuration files' severity) and whether the rule runs."""

    rule_id: str
    severity: str | None
    enabled: bool


@dataclass(frozen=True, slots=True)
class RuleConfigState:
    """A project's stored rule configuration and what the configuration files say without it."""

    entries: tuple[RuleConfigEntry, ...]
    file_overrides: Mapping[str, Severity]
    file_disabled: frozenset[str]

    def entry(self, rule_id: str) -> RuleConfigEntry | None:
        for e in self.entries:
            if e.rule_id == rule_id:
                return e
        return None


@dataclass(frozen=True, slots=True)
class SuppressionEntry:
    """One suppression and where it is kept."""

    suppression_id: str
    source: Literal["file", "project"]
    file: str | None
    expired: bool
    record: SuppressionRecord


@dataclass(frozen=True, slots=True)
class BaselineInfo:
    baseline_id: str
    run_id: str | None
    created_at: str
    active: bool
    tool: str
    entries: int
    by_severity: tuple[tuple[str, int], ...]


@dataclass(frozen=True, slots=True)
class BaselineOverview:
    """A project's baselines (oldest first) and the baseline file."""

    active: BaselineInfo | None
    baselines: tuple[BaselineInfo, ...]
    file: str
    file_exists: bool
    file_matches_active: bool


@dataclass(frozen=True, slots=True)
class Comparison:
    """The findings of a run against a baseline."""

    run_id: str
    baseline_source: Literal["active", "stored", "run"]
    baseline_id: str
    baseline_run_id: str | None
    by_state: Mapping[BaselineState, tuple[Issue, ...]]
    regressions: tuple[tuple[str, str, Severity, Severity], ...]

    def count(self, state: BaselineState) -> int:
        return len(self.by_state.get(state, ()))


@dataclass(frozen=True, slots=True)
class SnapshotSummary:
    snapshot_id: str
    as_of_date: str
    created_at: str
    pinned: bool
    entries: int
    entries_by_kind: tuple[tuple[str, int], ...]
    #: The stored record fails its integrity checks (it cannot be exported or replayed).
    damaged: bool = False


@dataclass(frozen=True, slots=True)
class ProviderSetting:
    """One provider as the settings page shows it (never a secret value)."""

    name: str
    role: ProviderRole
    enabled: bool
    configurable: bool
    key_requirement: str
    key_in_file: bool
    key_from_env: str | None
    lookup_id_types: tuple[str, ...]
    search_fields: tuple[str, ...]
    sends_contact_email: bool
    terms_url: str | None
    data_license: str | None
    capabilities_unavailable: str | None
    #: for a dataset: whether it has been downloaded and indexed (``None`` for a registry)
    dataset_installed: bool | None = None

    @property
    def counts_as_registry(self) -> bool:
        return self.role in _REGISTRY_ROLES

    @property
    def key_set(self) -> bool:
        return self.key_in_file or self.key_from_env is not None

    @property
    def accepts_key(self) -> bool:
        return self.key_requirement != "none"


@dataclass(frozen=True, slots=True)
class UserSettings:
    """The user configuration as the settings page shows it."""

    path: str | None
    exists: bool
    error: str | None
    contact_email_in_file: bool
    contact_email_from_env: bool
    offline_default: bool
    identifier_types: tuple[str, ...]
    allow_search: bool
    providers: tuple[ProviderSetting, ...]

    @property
    def contact_email_set(self) -> bool:
        return self.contact_email_in_file or self.contact_email_from_env


@dataclass(frozen=True, slots=True)
class ProviderUpdate:
    """Wanted state of one provider: ``api_key`` replaces the stored key when given;
    ``clear_key`` removes it."""

    enabled: bool
    api_key: SecretStr | None = None
    clear_key: bool = False


@dataclass(frozen=True, slots=True)
class SettingsUpdate:
    """Everything the settings form submits. ``contact_email`` replaces the stored address
    when given; ``clear_contact_email`` removes it. ``providers`` lists the providers the form
    showed; others are left as they are."""

    offline_default: bool
    identifier_types: tuple[str, ...]
    allow_search: bool
    contact_email: SecretStr | None = None
    clear_contact_email: bool = False
    providers: Mapping[str, ProviderUpdate] = field(default_factory=dict)


# ----------------------------------------------------------------------------- helpers
def suppression_id(record: SuppressionRecord) -> str:
    """Storage-independent id of a suppression: rule id, identity and value."""
    raw = f"{record.rule_id}\x00{record.identity}\x00{record.value or ''}".encode()
    return hashlib.sha256(raw).hexdigest()[:16]


def _project_path(root: Path, configured: str) -> tuple[Path, str]:
    """``(base directory, relative POSIX path)`` of a file named in the configuration."""
    path = Path(configured)
    if path.is_absolute():
        return path.parent, path.name
    return root, PurePosixPath(configured.replace("\\", "/")).as_posix()


def _write_project_file(root: Path, configured: str, data: bytes) -> Path:
    base, rel = _project_path(root, configured)
    return OutputDir(base).write_bytes(rel, data)


def _when(value: Any) -> str:
    text = value.isoformat() if hasattr(value, "isoformat") else str(value)
    return str(text)


# ----------------------------------------------------------------------------- service
class AdminServices:
    """Rule configuration, suppressions, baselines, snapshots and user settings over the
    application services ``services``. ``env`` replaces ``os.environ`` when configuration
    files and secrets are looked up (it must match what the runs use)."""

    def __init__(self, services: LocalServices, env: Mapping[str, str] | None = None) -> None:
        self.services = services
        self.env = env

    # ------------------------------------------------------------------ shared
    @property
    def _environ(self) -> Mapping[str, str]:
        return os.environ if self.env is None else self.env

    @contextmanager
    def _project_store(self, project_id: str) -> Iterator[ProjectStore]:
        root = self.services.registry.root(project_id)
        conn = open_database(project_store_path(root), PROJECT_STORE_SCHEMA)
        try:
            yield ProjectStore(conn, clock=self.services.env.clock)
        finally:
            conn.close()

    def project_config(self, project_id: str, *, rule_overlay: bool = True) -> CiteProofConfig:
        """The configuration a run of ``project_id`` would use."""
        root = self.services.registry.root(project_id)
        return load_project_config(
            root, plugins=self.services.env.plugins, env=self.env, rule_overlay=rule_overlay
        ).config

    # ------------------------------------------------------------------ metrics
    @staticmethod
    def metric_definitions() -> tuple[MetricDefinition, ...]:
        """The formal definitions of every metric (docs/STATISTICS.md), sorted by key."""
        return load_metric_definitions()

    # ------------------------------------------------------------------ rules
    def rule_catalogue(self, project_id: str | None = None) -> RuleCatalogue:
        """Every rule a run loads, with the project's configuration applied (or the defaults)."""
        if project_id is None:
            return rule_catalogue(CiteProofConfig(), project_root=".", plugins=self.services.env.plugins)
        root = self.services.registry.root(project_id)
        return rule_catalogue(
            self.project_config(project_id), project_root=str(root), plugins=self.services.env.plugins
        )

    def rule_config(self, project_id: str) -> RuleConfigState:
        """The project's stored rule configuration and the values of its configuration files."""
        root = self.services.registry.root(project_id)
        base = self.project_config(project_id, rule_overlay=False)
        return RuleConfigState(
            entries=project_rule_config(root),
            file_overrides=dict(sorted(base.rules.severity_overrides.items())),
            file_disabled=frozenset(base.rules.disabled),
        )

    def set_rule_config(self, project_id: str, changes: Sequence[RuleConfigChange]) -> int:
        """Replace the project's rule configuration with ``changes`` (rules not named keep no
        stored entry). Returns the number of stored entries. Raises :class:`RuleConfigError`
        naming every invalid entry; nothing is stored then."""
        root = self.services.registry.root(project_id)
        base = self.project_config(project_id, rule_overlay=False)
        catalogue = rule_catalogue(base, project_root=str(root), plugins=self.services.env.plugins)
        problems: list[tuple[str, str]] = []
        wanted: dict[str, tuple[Severity | None, bool]] = {}
        for change in changes:
            found = catalogue.get(change.rule_id)
            if found is None:
                problems.append((change.rule_id, "there is no rule with this id"))
                continue
            rule_id = found.rule.id
            if rule_id in wanted:
                problems.append((rule_id, "the rule is listed twice"))
                continue
            severity: Severity | None = None
            if change.severity is not None and change.severity.strip():
                try:
                    severity = Severity(change.severity.strip().lower())
                except ValueError:
                    problems.append(
                        (rule_id, "choose a severity of error, warning, info or off, or the default")
                    )
                    continue
            wanted[rule_id] = (severity, not change.enabled)
        if problems:
            raise RuleConfigError(sorted(problems))
        kept = 0
        with self._project_store(project_id) as store:
            for existing in store.rule_config():
                if existing.rule_id not in wanted:
                    store.delete_rule_config(existing.rule_id)
            for rule_id, (severity, disabled) in sorted(wanted.items()):
                if severity is None and disabled == (rule_id in base.rules.disabled):
                    store.delete_rule_config(rule_id)  # the files say the same: nothing to keep
                else:
                    store.set_rule_config(rule_id, severity=severity, disabled=disabled)
                    kept += 1
        return kept

    def validate_rule_pack(self, name: str, text: str) -> RuleFileCheck:
        """Validate a rule pack (YAML text) together with the built-in packs, as a run would
        load it; errors carry ``file:line:col``."""
        file_name = (name or "rules.yaml").strip()
        if not _PACK_NAME.fullmatch(file_name):
            raise UsageError("the file name must be a plain name such as my-rules.yaml")
        if len(text.encode("utf-8", "surrogatepass")) > MAX_RULE_PACK_BYTES:
            raise InputError(f"the rule file is larger than {MAX_RULE_PACK_BYTES // 1024} KiB")
        if not text.strip():
            raise UsageError("the rule file is empty: paste the YAML text of a rule pack")
        return validate_rule_texts(
            [(file_name, text.replace("\r\n", "\n"))], plugins=self.services.env.plugins
        )

    # ------------------------------------------------------------------ suppressions
    def suppression_file(self, project_id: str) -> str | None:
        """The project's suppression file (``rules.suppressions_file``), if it has one."""
        return self.project_config(project_id).rules.suppressions_file

    def _file_records(self, root: Path, configured: str) -> tuple[SuppressionRecord, ...]:
        base, rel = _project_path(root, configured)
        if not (base / rel).exists():
            return ()
        raw = read_input(base, rel, self.services.env.input_limits)
        try:
            text = raw.data.decode("utf-8")
        except UnicodeDecodeError:
            raise InputError(f"suppression file {configured} is not UTF-8 text") from None
        return read_suppressions(text.replace("\r\n", "\n"), source=rel)

    def _write_file_records(self, root: Path, configured: str, records: Sequence[SuppressionRecord]) -> None:
        ordered = tuple(sorted(records, key=lambda r: (r.rule_id, r.identity, r.value or "")))
        _write_project_file(root, configured, dump_suppressions(ordered).encode("utf-8"))

    def suppressions(self, project_id: str) -> tuple[SuppressionEntry, ...]:
        """The project's suppressions (suppression file and project state), sorted by rule id,
        identity, value and where they are kept."""
        root = self.services.registry.root(project_id)
        configured = self.suppression_file(project_id)
        today = today_utc(self.services.env.clock)
        out: dict[tuple[str, str], SuppressionEntry] = {}

        def add(record: SuppressionRecord, source: Literal["file", "project"]) -> None:
            sid = suppression_id(record)
            out.setdefault(
                (sid, source),
                SuppressionEntry(
                    suppression_id=sid,
                    source=source,
                    file=configured if source == "file" else None,
                    expired=record.expires is not None and record.expires < today,
                    record=record,
                ),
            )

        if configured is not None:
            for record in self._file_records(root, configured):
                add(record, "file")
        for record in self.services.suppressions.list(project_id):
            add(record, "project")
        return tuple(
            sorted(
                out.values(),
                key=lambda e: (e.record.rule_id, e.record.identity, e.record.value or "", e.source),
            )
        )

    def _identities(self, project_id: str, rule_id: str, identity: str, key: str) -> list[str]:
        if identity and key:
            raise UsageError("give either the identity fingerprint or the entry key, not both")
        if identity:
            ident = identity.strip().lower()
            if not _IDENTITY.fullmatch(ident):
                raise UsageError(
                    "the identity must be the 32 hex digit identity fingerprint of a finding, "
                    "as shown on the issue"
                )
            return [ident]
        if not key:
            raise UsageError("name the finding: give the entry key, or the identity fingerprint")
        run_id = self.services.runs.latest_run(project_id)
        if run_id is None:
            raise NotFoundError(
                "the project has no finished run to look the key up in: run the check first, "
                "or give the identity fingerprint"
            )
        wanted = key.casefold()
        report = self.services.runs.report(run_id)
        found = sorted(
            {
                i.fingerprints.identity
                for i in report.result.issues
                if i.rule_id == rule_id and i.key is not None and i.key.casefold() == wanted
            }
        )
        if not found:
            raise NotFoundError(
                f"the latest run has no {rule_id} finding for the entry {key!r}: check the rule id and "
                "the key, or give the identity fingerprint"
            )
        return found

    def add_suppression(
        self,
        project_id: str,
        *,
        rule_id: str,
        justification: str,
        identity: str = "",
        key: str = "",
        status: str = "accepted",
        author: str = "",
        expires: str = "",
    ) -> tuple[SuppressionEntry, ...]:
        """Suppress the findings named by ``identity`` (or every finding of the rule for the
        entry ``key`` in the latest finished run). A justification is required."""
        if not justification.strip():
            raise UsageError("a justification is required: say why this finding is acceptable")
        rid = rule_id.strip().upper()
        if not _RULE_ID.fullmatch(rid):
            raise UsageError(f"{rule_id.strip()!r} is not a rule id (rule ids look like CP-SYN-004)")
        state = _STATUS_NAMES.get(status.strip().lower().replace("_", "-"))
        if state is None:
            raise UsageError("choose a status of accepted, under review or rejected")
        expiry = expires.strip() or None
        if expiry is not None and not _DATE.fullmatch(expiry):
            raise UsageError("the expiry date must be a date like 2027-06-30")
        self.services.registry.root(project_id)
        identities = self._identities(project_id, rid, identity.strip(), key.strip())
        try:
            records = [
                SuppressionRecord(
                    rule_id=rid,
                    identity=ident,
                    justification=justification.strip(),
                    status=state,
                    author=author.strip() or None,
                    created=self.services.env.clock.now(),
                    expires=expiry,
                )
                for ident in identities
            ]
        except ValidationError as exc:
            raise UsageError("; ".join(str(e["msg"]) for e in exc.errors(include_url=False))) from None
        configured = self.suppression_file(project_id)
        if configured is not None:
            root = self.services.registry.root(project_id)
            replaced = {suppression_id(r) for r in records}
            kept = tuple(r for r in self._file_records(root, configured) if suppression_id(r) not in replaced)
            self._write_file_records(root, configured, (*kept, *records))
        else:
            for record in records:
                self.services.suppressions.add(project_id, record)
        today = today_utc(self.services.env.clock)
        return tuple(
            SuppressionEntry(
                suppression_id=suppression_id(r),
                source="file" if configured is not None else "project",
                file=configured,
                expired=r.expires is not None and r.expires < today,
                record=r,
            )
            for r in records
        )

    def remove_suppression(self, project_id: str, sid: str) -> None:
        """Remove a suppression from the suppression file and the project state."""
        wanted = sid.strip().lower()
        root = self.services.registry.root(project_id)
        removed = False
        configured = self.suppression_file(project_id)
        if configured is not None:
            records = self._file_records(root, configured)
            kept = tuple(r for r in records if suppression_id(r) != wanted)
            if len(kept) != len(records):
                self._write_file_records(root, configured, kept)
                removed = True
        with self._project_store(project_id) as store:
            for stored in store.suppressions():
                if suppression_id(stored.record) == wanted:
                    store.delete_suppression(stored.id)
                    removed = True
        if not removed:
            raise NotFoundError(f"there is no suppression {sid} in this project")

    # ------------------------------------------------------------------ baselines
    def _baseline_info(self, project_id: str, rec: BaselineRecord) -> BaselineInfo:
        parsed = read_baseline(rec.data, source=f"baseline {rec.baseline_id[:16]}")
        counts = Counter(e.severity.value for e in parsed.entries)
        return BaselineInfo(
            baseline_id=rec.baseline_id,
            run_id=format_run_id(project_id, rec.run_id) if rec.run_id is not None else None,
            created_at=_when(rec.created_at),
            active=rec.active,
            tool=parsed.tool,
            entries=len(parsed.entries),
            by_severity=tuple(sorted(counts.items())),
        )

    def _baseline_file(self, project_id: str) -> str:
        return self.project_config(project_id).rules.baseline_file or DEFAULT_BASELINE_FILE

    def baselines(self, project_id: str) -> BaselineOverview:
        """The project's baselines (oldest first), the active one and the baseline file."""
        root = self.services.registry.root(project_id)
        configured = self._baseline_file(project_id)
        with self._project_store(project_id) as store:
            records = store.baselines()
        infos = tuple(self._baseline_info(project_id, r) for r in records)
        active = next((r for r in records if r.active), None)
        base, rel = _project_path(root, configured)
        target = base / rel
        exists = target.is_file()
        matches = False
        if exists and active is not None:
            matches = hashlib.sha256(target.read_bytes()).hexdigest() == active.baseline_id
        return BaselineOverview(
            active=next((i for i in infos if i.active), None),
            baselines=infos,
            file=configured,
            file_exists=exists,
            file_matches_active=matches,
        )

    def set_baseline(self, project_id: str, run_id: str | None) -> None:
        """Take the baseline from a finished run of the project (``None`` deactivates it)."""
        root = self.services.registry.root(project_id)
        if run_id is None:
            with self._project_store(project_id) as store:
                store.set_active_baseline(None)
            return
        run_project, number = parse_run_id(run_id)
        if run_project != project_id:
            raise UsageError("the run belongs to another project: choose a run of this project")
        report = self.services.runs.report(run_id)
        data = baseline_from_report(report)
        _write_project_file(root, self._baseline_file(project_id), data)
        with self._project_store(project_id) as store:
            store.save_baseline(data, run_id=number)
        self._pin(report.manifest.snapshot_id)

    def _pin(self, snapshot_id: str) -> None:
        path = self.services.env.user_store
        if path is None or not path.is_file():
            return
        conn = open_database(path, USER_STORE_SCHEMA)
        try:
            with contextlib.suppress(IntegrityError):  # a replayed bundle's snapshot is not stored
                EvidenceStore(conn, clock=self.services.env.clock).set_pinned(snapshot_id)
        finally:
            conn.close()

    def _stored_baseline(self, project_id: str, ref: str | None) -> tuple[BaselineRecord, str]:
        with self._project_store(project_id) as store:
            if ref is None:
                active = store.active_baseline()
                if active is None:
                    raise NotFoundError(
                        "the project has no active baseline: take one from a run first, or choose a run "
                        "to compare with"
                    )
                return active, "active"
            matches = [b for b in store.baselines() if b.baseline_id.startswith(ref)]
        if not matches:
            raise NotFoundError(f"the project has no baseline {ref}")
        if len(matches) > 1:
            raise UsageError(f"baseline id prefix {ref} is ambiguous ({len(matches)} baselines match)")
        return matches[0], "stored"

    def _resolve_baseline(
        self, project_id: str, run_id: str, ref: str | None
    ) -> tuple[BaselineFile, Literal["active", "stored", "run"], str, str | None]:
        raw = ref.strip() if ref is not None else ""
        if raw and not _HEX_PREFIX.fullmatch(raw.lower()):
            other_project, _ = parse_run_id(raw)
            if other_project != project_id:
                raise UsageError(f"run {raw} belongs to another project than run {run_id}")
            data = baseline_from_report(self.services.runs.report(raw))
            return read_baseline(data, source=f"run {raw}"), "run", hashlib.sha256(data).hexdigest(), raw
        record, source = self._stored_baseline(project_id, raw.lower() or None)
        parsed = read_baseline(record.data, source=f"baseline {record.baseline_id[:16]}")
        origin = format_run_id(project_id, record.run_id) if record.run_id is not None else None
        kind: Literal["active", "stored"] = "active" if source == "active" else "stored"
        return parsed, kind, record.baseline_id, origin

    def compare(self, run_id: str, baseline: str | None = None) -> Comparison:
        """The findings of ``run_id`` against a baseline: a baseline id (or a unique prefix of
        at least 8 hex digits), another finished run of the project, or (``None``) the active
        baseline."""
        project_id = self.services.runs.status(run_id).project_id
        report = self.services.runs.report(run_id)
        parsed, source, bid, origin = self._resolve_baseline(project_id, run_id, baseline)
        catalogue = self.rule_catalogue(project_id)
        result = compare_with_baseline(report.result.issues, parsed, (r.rule for r in catalogue.rules))
        lists: dict[BaselineState, list[Issue]] = {s: [] for s in BASELINE_STATES}
        for issue in result.issues:
            if issue.baseline_state is not None:
                lists[issue.baseline_state].append(issue)
        lists[BaselineState.ABSENT].extend(result.absent)
        return Comparison(
            run_id=run_id,
            baseline_source=source,
            baseline_id=bid,
            baseline_run_id=origin,
            by_state={s: tuple(sorted(lists[s], key=issue_sort_key)) for s in BASELINE_STATES},
            regressions=tuple(
                (r.rule_id, r.identity, r.baseline_severity, r.severity) for r in result.regressions
            ),
        )

    # ------------------------------------------------------------------ snapshots
    @contextmanager
    def _user_store(self, *, create: bool = False) -> Iterator[EvidenceStore]:
        path = self.services.env.user_store
        if path is None:
            raise NotFoundError("this server keeps no local evidence store")
        if not path.is_file():
            if not create:
                raise NotFoundError("there is no local evidence store yet: run a check or import a bundle")
            path.parent.mkdir(parents=True, exist_ok=True)
        conn = open_database(path, USER_STORE_SCHEMA)
        try:
            yield EvidenceStore(conn, clock=self.services.env.clock)
        finally:
            conn.close()

    def installed_datasets(self) -> frozenset[str]:
        """Names of the datasets downloaded and indexed into the user store."""
        path = self.services.env.user_store
        if path is None or not path.is_file():
            return frozenset()
        conn = open_database(path, USER_STORE_SCHEMA)
        try:
            return frozenset(i.name for i in SqliteDatasetIndex(conn).installed())
        finally:
            conn.close()

    @property
    def has_user_store(self) -> bool:
        return self.services.env.user_store is not None

    @staticmethod
    def _summary(
        info: SnapshotInfo, manifest: SnapshotManifest | None, *, damaged: bool = False
    ) -> SnapshotSummary:
        kinds = Counter(e.kind.value for e in manifest.entries) if manifest is not None else Counter()
        return SnapshotSummary(
            snapshot_id=info.snapshot_id,
            as_of_date=info.as_of_date,
            created_at=info.created_at,
            pinned=info.pinned,
            entries=info.entry_count,
            entries_by_kind=tuple(sorted(kinds.items())),
            damaged=damaged,
        )

    @staticmethod
    def _checked_summary(store: EvidenceStore, info: SnapshotInfo) -> SnapshotSummary:
        """The summary of one stored snapshot; a record that fails its integrity checks is
        still listed (marked damaged) so that one bad row never hides the others."""
        try:
            manifest = store.snapshot(info.snapshot_id)
        except IntegrityError:
            return AdminServices._summary(info, None, damaged=True)
        return AdminServices._summary(info, manifest)

    def snapshots(self) -> tuple[SnapshotSummary, ...]:
        """The stored snapshots, newest first (damaged records included and marked)."""
        path = self.services.env.user_store
        if path is None or not path.is_file():
            return ()
        with self._user_store() as store:
            out = [self._checked_summary(store, i) for i in store.list_snapshots()]
        return tuple(sorted(out, key=lambda s: (s.created_at, s.snapshot_id), reverse=True))

    def remove_damaged_snapshot(self, ref: str) -> str:
        """Remove a stored snapshot whose record fails its integrity checks; the id removed.
        A snapshot that is intact is refused: this only clears records that cannot be used."""
        with self._user_store() as store:
            sid = self._resolve(store, ref)
            try:
                store.snapshot(sid)
            except IntegrityError:
                store.delete_snapshot(sid)
                return sid
        raise UsageError(f"snapshot {sid[:16]} is intact: only a damaged snapshot record can be removed here")

    @staticmethod
    def _resolve(store: EvidenceStore, ref: str) -> str:
        wanted = ref.strip().lower()
        if len(wanted) < MIN_SNAPSHOT_PREFIX or any(c not in "0123456789abcdef" for c in wanted):
            raise UsageError(f"give the snapshot id or at least {MIN_SNAPSHOT_PREFIX} of its hex digits")
        matches = [s.snapshot_id for s in store.list_snapshots() if s.snapshot_id.startswith(wanted)]
        if not matches:
            raise NotFoundError(f"there is no snapshot {ref} in the local evidence store")
        if len(matches) > 1:
            raise UsageError(f"snapshot id prefix {ref} is ambiguous ({len(matches)} snapshots match)")
        return matches[0]

    def export_snapshot(self, ref: str) -> tuple[str, str, bytes]:
        """``(snapshot id, file name, bundle bytes)``: the same snapshot always gives the same bytes."""
        with self._user_store() as store:
            sid = self._resolve(store, ref)
            data = export_snapshot(store, sid)
        return sid, f"{sid[:16]}{SNAPSHOT_SUFFIX}", data

    def import_snapshot(self, data: bytes, *, pin: bool = False) -> SnapshotSummary:
        """Verify a ``.cpsnap`` bundle and add it to the local evidence store. A bundle with
        unexpected member names, a corrupt member or a hash mismatch is refused before anything
        is stored."""
        if not data:
            raise UsageError("choose a .cpsnap bundle to import")
        bundle = read_bundle(data)
        with self._user_store(create=True) as store:
            manifest = import_bundle(store, bundle, pinned=pin)
            info = next(i for i in store.list_snapshots() if i.snapshot_id == manifest.snapshot_id)
        return self._summary(info, manifest)

    # ------------------------------------------------------------------ user settings
    def user_config_path(self) -> Path | None:
        """The user configuration file (it need not exist yet)."""
        return default_user_config_path(self._environ)

    def _load_user(self, path: Path | None, *, with_env: bool) -> CiteProofConfig:
        user_file: str | None = str(path) if path is not None and path.is_file() else None
        return load_config(
            project_root=Path.cwd() if path is None else path.parent,
            known_providers=known_provider_names(self.services.env.plugins),
            user_file=user_file,
            project_file=None,
            env=self._environ if with_env else {},
        ).config

    def user_settings(self) -> UserSettings:
        """The user configuration: secrets only as "set" or "not set"."""
        path = self.user_config_path()
        exists = path is not None and path.is_file()
        error: str | None = None
        try:
            config = self._load_user(path, with_env=False)
        except (ConfigError, InputError, OSError) as exc:
            error = str(exc) if isinstance(exc, (ConfigError, InputError)) else "the file cannot be read"
            config = CiteProofConfig()
        environ = self._environ
        plugins = self.services.env.plugins
        classes = provider_classes(plugins)
        roles = provider_roles(plugins)
        providers: list[ProviderSetting] = []
        installed = self.installed_datasets()
        for name in known_provider_names(plugins):
            pc = config.providers.get(name)
            caps, why = _capabilities(classes.get(name), config, name)
            role = roles.get(name, ProviderRole.SEARCH_REGISTRY)
            if caps is not None and isinstance(caps.get("role"), str):
                role = ProviderRole(caps["role"])
            env_var = provider_env_var(name)
            providers.append(
                ProviderSetting(
                    name=name,
                    role=role,
                    enabled=pc is not None and pc.enabled,
                    configurable=role is not ProviderRole.DATASET,
                    key_requirement=str(caps.get("key_requirement", "none")) if caps else "none",
                    key_in_file=pc is not None and pc.api_key is not None,
                    key_from_env=env_var if pc is not None and environ.get(env_var, "") else None,
                    lookup_id_types=tuple(str(t) for t in caps.get("lookup_id_types", ())) if caps else (),
                    search_fields=tuple(str(f) for f in caps.get("search_fields", ())) if caps else (),
                    sends_contact_email=name in CONTACT_EMAIL_PROVIDERS,
                    terms_url=str(caps["terms_url"]) if caps and caps.get("terms_url") else None,
                    data_license=str(caps["data_license"]) if caps and caps.get("data_license") else None,
                    capabilities_unavailable=why,
                    dataset_installed=(name in installed) if role is ProviderRole.DATASET else None,
                )
            )
        return UserSettings(
            path=None if path is None else str(path),
            exists=exists,
            error=error,
            contact_email_in_file=config.network.contact_email is not None,
            contact_email_from_env=bool(environ.get(SECRET_ENV_EMAIL, "")),
            offline_default=config.network.mode is RunMode.OFFLINE,
            identifier_types=tuple(t.value for t in config.privacy.allowed_identifier_types),
            allow_search=config.privacy.allow_search,
            providers=tuple(providers),
        )

    def offline_by_default(self) -> bool:
        """True when the user configuration makes checks offline unless chosen otherwise."""
        try:
            return self._load_user(self.user_config_path(), with_env=False).network.mode is RunMode.OFFLINE
        except (ConfigError, InputError, OSError):
            return False

    def save_user_settings(self, update: SettingsUpdate) -> Path:
        """Write ``update`` into the user configuration file, changing only the keys that
        differ. Raises :class:`SettingsError` (nothing written) for invalid values or a file
        layout that cannot be edited safely."""
        path = self.user_config_path()
        if path is None:
            raise SettingsError(
                "there is no place for a user configuration file: set HOME or XDG_CONFIG_HOME"
            )
        target = path.resolve() if path.is_symlink() else path
        problems = _check_update(update, self.services.env.plugins)
        if problems:
            raise SettingsError("the settings were not saved", problems)
        original = b""
        if target.exists():
            if not target.is_file():
                raise SettingsError(f"{path} is not a regular file")
            original = target.read_bytes()
        try:
            text = original.decode("utf-8")
            current = tomllib.loads(text)
        except (UnicodeDecodeError, tomllib.TOMLDecodeError):
            raise SettingsError(
                f"the configuration file {path} is not valid TOML: correct it by hand first"
            ) from None
        edits = _settings_edits(current, update)
        if not edits:
            return target
        new_text = apply_toml_edits(text, edits)
        if new_text is None:
            raise SettingsError(
                f"the configuration file {path} is laid out in a way this page cannot change safely: "
                "edit it by hand"
            )
        self._validate_candidate(target, new_text, path)
        _write_private(target, new_text.encode("utf-8"), has_secret=_has_secret(tomllib.loads(new_text)))
        return target

    def _validate_candidate(self, target: Path, text: str, shown: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".config.", suffix=".check.toml")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(text.encode("utf-8"))
            try:
                load_config(
                    project_root=target.parent,
                    known_providers=known_provider_names(self.services.env.plugins),
                    user_file=tmp,
                    project_file=None,
                    env={},
                )
            except ConfigError as exc:
                raise SettingsError(str(exc).replace(tmp, str(shown))) from None
        finally:
            with contextlib.suppress(OSError):
                os.unlink(tmp)


# ----------------------------------------------------------------------------- providers
def _capabilities(cls: Any, config: CiteProofConfig, name: str) -> tuple[dict[str, Any] | None, str | None]:
    """The provider's declared capabilities (no request is sent: the transport is offline)."""
    if cls is None:
        return None, "no implementation is installed for this provider"
    ctx = provider_context(config, name)
    try:
        if hasattr(cls, "dataset"):
            instance = cls(NullDatasetIndex(), ctx)
        else:
            instance = cls(OfflineTerminal(clock=SystemClock()), ctx)
        caps = instance.capabilities()
    except Exception as exc:  # a plugin that cannot describe itself is reported, not fatal
        return None, f"the provider could not describe its capabilities ({type(exc).__name__})"
    data = export_jsonable(caps)
    return (data if isinstance(data, dict) else None), None


# ----------------------------------------------------------------------------- settings edits
_IDENTIFIER_ORDER: Final = tuple(t.value for t in IdentifierType)


def _check_update(update: SettingsUpdate, plugins: Any) -> list[tuple[str, str]]:
    problems: list[tuple[str, str]] = []
    if update.contact_email is not None and not update.clear_contact_email:
        try:
            NetworkConfig(contact_email=update.contact_email)
        except ValidationError:
            problems.append(("contact_email", "is not an email address like you@example.org"))
    unknown = [t for t in update.identifier_types if t not in _IDENTIFIER_ORDER]
    if unknown:
        problems.append(("identifier_types", "contains an identifier type CiteProof does not know"))
    known = set(known_provider_names(plugins))
    for name, p in sorted(update.providers.items()):
        if name not in known:
            problems.append((f"provider-{name}", "is not a known provider"))
            continue
        if p.api_key is not None and not p.clear_key:
            value = p.api_key.get_secret_value()
            if len(value) > MAX_API_KEY_CHARS:
                problems.append((f"key-{name}", f"is longer than {MAX_API_KEY_CHARS} characters"))
            elif any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value):
                problems.append((f"key-{name}", "contains spaces or control characters"))
    return problems


#: One edit of the configuration file: ``(table path, key, new value or None to delete)``.
TomlEdit = tuple[tuple[str, ...], str, Any]


def _table(data: Mapping[str, Any], path: Sequence[str]) -> Mapping[str, Any] | None:
    node: Any = data
    for part in path:
        if not isinstance(node, Mapping):
            return None
        node = node.get(part)
        if node is None:
            return None
    return node if isinstance(node, Mapping) else None


def _settings_edits(current: Mapping[str, Any], update: SettingsUpdate) -> list[TomlEdit]:
    """The edits that make the file say what ``update`` wants; a key that already says it, or
    that is absent and whose default says it, is left alone."""
    defaults = CiteProofConfig()
    edits: list[TomlEdit] = []

    def want(path: tuple[str, ...], key: str, value: Any, default: Any) -> None:
        table = _table(current, path)
        present = table is not None and key in table
        if present and table is not None and table[key] == value:
            return
        if not present and value == default:
            return
        edits.append((path, key, value))

    mode = RunMode.OFFLINE.value if update.offline_default else RunMode.ONLINE.value
    want(("network",), "mode", mode, defaults.network.mode.value)
    chosen = set(update.identifier_types)
    types = [t for t in _IDENTIFIER_ORDER if t in chosen]
    want(
        ("privacy",),
        "allowed_identifier_types",
        types,
        [t.value for t in defaults.privacy.allowed_identifier_types],
    )
    want(("privacy",), "allow_search", update.allow_search, defaults.privacy.allow_search)
    network = _table(current, ("network",))
    if update.clear_contact_email:
        if network is not None and "contact_email" in network:
            edits.append((("network",), "contact_email", None))
    elif update.contact_email is not None:
        edits.append((("network",), "contact_email", update.contact_email.get_secret_value()))
    for name, p in sorted(update.providers.items()):
        path = ("providers", name)
        default_enabled = defaults.providers[name].enabled if name in defaults.providers else True
        want(path, "enabled", p.enabled, default_enabled)
        table = _table(current, path)
        if p.clear_key:
            if table is not None and "api_key" in table:
                edits.append((path, "api_key", None))
        elif p.api_key is not None:
            edits.append((path, "api_key", p.api_key.get_secret_value()))
    return edits


def _has_secret(data: Mapping[str, Any]) -> bool:
    network = _table(data, ("network",))
    if network is not None and "contact_email" in network:
        return True
    providers = _table(data, ("providers",)) or {}
    return any(isinstance(p, Mapping) and "api_key" in p for p in providers.values())


def _toml_string(value: str) -> str:
    out = ['"']
    for ch in value:
        code = ord(ch)
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif code < 32 or code == 127:
            out.append(f"\\u{code:04X}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return _toml_string(value)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    raise TypeError(f"unsupported value {type(value).__name__}")


def _toml_key(part: str) -> str:
    return part if re.fullmatch(r"[A-Za-z0-9_-]+", part) else _toml_string(part)


_HEADER: Final = re.compile(r"^\s*\[(?P<double>\[)?(?P<name>[^\[\]]*)\](?(double)\])\s*(?:#.*)?$")
_SEGMENT: Final = re.compile(r'\s*(?:(?P<bare>[A-Za-z0-9_-]+)|"(?P<dq>[^"\\]*)"|\'(?P<sq>[^\']*)\')\s*')


def _header_path(name: str) -> tuple[str, ...] | None:
    parts: list[str] = []
    pos = 0
    while True:
        m = _SEGMENT.match(name, pos)
        if m is None:
            return None
        parts.append(m.group("bare") or m.group("dq") or m.group("sq") or "")
        pos = m.end()
        if pos == len(name):
            return tuple(parts)
        if name[pos] != ".":
            return None
        pos += 1


def _key_line(line: str, key: str) -> bool:
    quoted = re.escape(key)
    return re.match(rf"^\s*(?:{quoted}|\"{quoted}\"|'{quoted}')\s*=", line) is not None


def _value_end(lines: Sequence[str], start: int) -> int | None:
    """Index of the last line of the key/value pair that starts at ``start``."""
    for end in range(start, min(len(lines), start + 2000)):
        try:
            tomllib.loads("".join(lines[start : end + 1]))
        except tomllib.TOMLDecodeError:
            continue
        return end
    return None


def _apply(data: dict[str, Any], edit: TomlEdit) -> None:
    path, key, value = edit
    node = data
    for part in path:
        node = node.setdefault(part, {})
    if value is None:
        node.pop(key, None)
    else:
        node[key] = value


def apply_toml_edits(text: str, edits: Sequence[TomlEdit]) -> str | None:
    """``text`` with ``edits`` applied, every other byte kept; ``None`` when the result would
    not parse to exactly the intended values (the file uses a layout such as inline tables or
    dotted keys that is not edited automatically)."""
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith(("\n", "\r")):
        lines[-1] += newline
    try:
        expected = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return None
    appended: dict[tuple[str, ...], list[str]] = {}
    for edit in edits:
        path, key, value = edit
        _apply(expected, edit)
        headers = [
            (i, _header_path(m.group("name")) if not m.group("double") else None)
            for i, line in enumerate(lines)
            if (m := _HEADER.match(line.rstrip("\r\n"))) is not None
        ]
        start = next((i for i, p in headers if p == path), None)
        if start is None:
            if value is not None:
                appended.setdefault(path, []).append(f"{_toml_key(key)} = {_toml_value(value)}{newline}")
            continue
        stop = next((i for i, _ in headers if i > start), len(lines))
        found = next((i for i in range(start + 1, stop) if _key_line(lines[i], key)), None)
        if found is not None:
            end = _value_end(lines, found)
            if end is None or end >= stop:
                return None
            replacement = [] if value is None else [f"{_toml_key(key)} = {_toml_value(value)}{newline}"]
            lines[found : end + 1] = replacement
        elif value is not None:
            last = start
            for i in range(start + 1, stop):
                if lines[i].strip():
                    last = i
            lines.insert(last + 1, f"{_toml_key(key)} = {_toml_value(value)}{newline}")
    for path, entries in appended.items():
        if lines and lines[-1].strip():
            lines.append(newline)
        lines.append(f"[{'.'.join(_toml_key(p) for p in path)}]{newline}")
        lines.extend(entries)
    result = "".join(lines)
    try:
        if tomllib.loads(result) != expected:
            return None
    except tomllib.TOMLDecodeError:
        return None
    return result


def _write_private(target: Path, data: bytes, *, has_secret: bool) -> None:
    """Replace ``target`` atomically; a file holding secrets is readable by its owner only."""
    target.parent.mkdir(parents=True, exist_ok=True)
    mode = _USER_FILE_MODE
    if target.exists() and not has_secret:
        mode = stat.S_IMODE(target.stat().st_mode)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, target)
        tmp = ""
    finally:
        if tmp:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
