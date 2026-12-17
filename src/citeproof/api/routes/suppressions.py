"""/projects/{pid}/suppressions, /projects/{pid}/baseline and /runs/{rid}/compare.

**Suppressions** accept individual findings, each with a mandatory justification.

* ``GET /projects/{pid}/suppressions`` lists them: those of the suppression file
  (``rules.suppressions_file`` in ``citeproof.toml``; commit it so CI sees the same set) and
  those kept in the project state (``.citeproof/project.sqlite``). A run applies both.
* ``POST /projects/{pid}/suppressions`` with ``{rule_id, identity | key, justification, status,
  author, expires, value}`` adds one. ``identity`` is the identity fingerprint of a finding (see
  the reports); instead, ``key`` names an entry, and every finding of the rule for that key in
  the project's latest finished run is suppressed. A request without a justification is a
  ``400``. New suppressions go to the suppression file when the project has one, otherwise to
  the project state.
* ``DELETE /projects/{pid}/suppressions/{sid}`` removes one, wherever it is stored.

A suppression id (``sid``) is the first 16 hex digits of the SHA-256 of rule id, identity and
value, so it does not depend on where the suppression is stored. Expiry dates are compared
with each run's ``as_of`` date; ``expired`` in the listing uses today's date for orientation.

**Baseline.** ``GET /projects/{pid}/baseline`` shows the project's active baseline (the
accepted findings; CI then fails only on new ones), earlier baselines and the baseline file.
``PUT /projects/{pid}/baseline`` with ``{"run_id": ...}`` takes a new baseline from a finished
run: the canonical baseline file is written to ``rules.baseline_file`` (default
``.citeproof/baseline.json``), recorded in the project state and made active, and the run's
snapshot is pinned so that ``cache prune`` keeps it. Runs started through the API or the web UI
compare with the active baseline. ``{"run_id": null}`` deactivates it.

**Comparison.** ``GET /runs/{rid}/compare?baseline=`` sorts the findings of a run into
``new``, ``unchanged``, ``updated`` and ``absent`` ones, exactly as a run with that baseline
would, and lists the regressions (findings that became more severe). ``baseline`` is a
baseline id of the project (or a unique prefix of at least 8 hex digits) or the id of another
finished run of the same project; without it the project's active baseline is used.
"""

from __future__ import annotations

import contextlib
import hashlib
import re
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import Annotated, Final, Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from pydantic import Field, ValidationError

from citeproof.adapters.clock import today_utc
from citeproof.adapters.fs.inputs import read_input
from citeproof.adapters.fs.outputs import OutputDir
from citeproof.adapters.storage.evidence_store import EvidenceStore
from citeproof.adapters.storage.project_store import BaselineRecord, ProjectStore
from citeproof.adapters.storage.sqlite import (
    PROJECT_STORE_SCHEMA,
    USER_STORE_SCHEMA,
    open_database,
    project_store_path,
)
from citeproof.api.app import (
    API_PREFIX,
    DEFAULT_LIMIT,
    ApiSettings,
    get_services,
    get_settings,
    json_response,
    paginate,
)
from citeproof.config.models import CiteProofConfig
from citeproof.errors import InputError, IntegrityError, UsageError
from citeproof.model.base import CPModel, IsoDate, UtcDatetime
from citeproof.model.enums import BaselineState, Severity, SuppressionStatus
from citeproof.model.issue import Issue, SuppressionRecord, issue_sort_key
from citeproof.model.manifest import Report
from citeproof.pipeline.admin import (
    BaselineFile,
    baseline_from_report,
    compare_with_baseline,
    dump_suppressions,
    read_baseline,
    read_suppressions,
)
from citeproof.pipeline.admin import rule_catalogue as load_rule_catalogue
from citeproof.pipeline.service_impl import (
    DEFAULT_BASELINE_FILE,
    LocalServices,
    NotFoundError,
    format_run_id,
    load_project_config,
    parse_run_id,
)

__all__ = [
    "BaselineInfo",
    "BaselineSet",
    "BaselineView",
    "CompareView",
    "RegressionView",
    "SuppressionCreate",
    "SuppressionView",
    "project_config",
    "project_of_run",
    "project_store",
    "router",
    "suppression_id",
]

router = APIRouter(tags=["suppressions", "baseline"])

_IDENTITY: Final = re.compile(r"^[0-9a-f]{32}$")
_RULE_ID: Final = re.compile(r"^[A-Z][A-Z0-9]*-[A-Z0-9]+-[0-9]{3}$")
_HEX_PREFIX: Final = re.compile(r"^[0-9a-f]{8,64}$")
_STATUS_NAMES: Final = {
    "accepted": SuppressionStatus.ACCEPTED,
    "under-review": SuppressionStatus.UNDER_REVIEW,
    "underreview": SuppressionStatus.UNDER_REVIEW,
    "rejected": SuppressionStatus.REJECTED,
}
_STATES: Final = (BaselineState.NEW, BaselineState.UNCHANGED, BaselineState.UPDATED, BaselineState.ABSENT)


# ----------------------------------------------------------------------------- shared helpers
@contextmanager
def project_store(services: LocalServices, project_id: str) -> Iterator[ProjectStore]:
    """The project store of ``project_id`` (created when missing)."""
    root = services.registry.root(project_id)
    conn = open_database(project_store_path(root), PROJECT_STORE_SCHEMA)
    try:
        yield ProjectStore(conn, clock=services.env.clock)
    finally:
        conn.close()


def project_config(services: LocalServices, settings: ApiSettings, project_id: str) -> CiteProofConfig:
    """The configuration a run of ``project_id`` would use (rule configuration included)."""
    root = services.registry.root(project_id)
    return load_project_config(root, plugins=services.env.plugins, env=settings.env).config


def project_of_run(services: LocalServices, run_id: str) -> str:
    """The project id of an existing run (``404`` for an unknown run)."""
    status = services.runs.status(run_id)
    return status.project_id


def suppression_id(record: SuppressionRecord) -> str:
    """Storage-independent id of a suppression: rule id, identity and value."""
    raw = f"{record.rule_id}\x00{record.identity}\x00{record.value or ''}".encode()
    return hashlib.sha256(raw).hexdigest()[:16]


def _project_path(root: Path, configured: str) -> tuple[Path, str]:
    """``(base directory, relative POSIX path)`` of a file named in the configuration."""
    path = Path(configured)
    if path.is_absolute():
        return path.parent, path.name
    rel = PurePosixPath(configured.replace("\\", "/")).as_posix()
    return root, rel


def _write_project_file(root: Path, configured: str, data: bytes) -> Path:
    base, rel = _project_path(root, configured)
    return OutputDir(base).write_bytes(rel, data)


# ----------------------------------------------------------------------------- suppressions
class SuppressionCreate(CPModel):
    """Body of ``POST /projects/{pid}/suppressions``."""

    rule_id: str = Field(min_length=1, max_length=40, description="Rule id, e.g. CP-SYN-004.")
    identity: str | None = Field(default=None, description="Identity fingerprint of the finding.")
    key: str | None = Field(
        default=None, max_length=300, description="Entry key: its findings of the rule in the latest run."
    )
    justification: str | None = Field(default=None, max_length=4000, description="Why it is acceptable.")
    status: str = Field(default="accepted", description="accepted, under-review or rejected.")
    author: str | None = Field(default=None, max_length=200)
    expires: IsoDate | None = Field(default=None, description="Last day the suppression applies.")
    value: str | None = Field(default=None, description="Suppress only this exact value fingerprint.")


class SuppressionView(CPModel):
    suppression_id: str
    source: Literal["file", "project"]
    file: str | None = None
    expired: bool
    record: SuppressionRecord


def _suppression_file(config: CiteProofConfig) -> str | None:
    return config.rules.suppressions_file


def _read_file_records(services: LocalServices, root: Path, configured: str) -> tuple[SuppressionRecord, ...]:
    base, rel = _project_path(root, configured)
    if not (base / rel).exists():
        return ()
    raw = read_input(base, rel, services.env.input_limits)
    try:
        text = raw.data.decode("utf-8")
    except UnicodeDecodeError:
        raise InputError(f"suppression file {configured} is not UTF-8 text") from None
    return read_suppressions(text.replace("\r\n", "\n"), source=rel)


def _write_file_records(root: Path, configured: str, records: tuple[SuppressionRecord, ...]) -> None:
    ordered = tuple(sorted(records, key=lambda r: (r.rule_id, r.identity, r.value or "")))
    _write_project_file(root, configured, dump_suppressions(ordered).encode("utf-8"))


def _views(services: LocalServices, settings: ApiSettings, project_id: str) -> list[SuppressionView]:
    root = services.registry.root(project_id)
    configured = _suppression_file(project_config(services, settings, project_id))
    today = today_utc(services.env.clock)
    views: dict[tuple[str, str], SuppressionView] = {}

    def add(record: SuppressionRecord, source: Literal["file", "project"]) -> None:
        sid = suppression_id(record)
        expired = record.expires is not None and record.expires < today
        views.setdefault(
            (sid, source),
            SuppressionView(
                suppression_id=sid,
                source=source,
                file=configured if source == "file" else None,
                expired=expired,
                record=record,
            ),
        )

    if configured is not None:
        for record in _read_file_records(services, root, configured):
            add(record, "file")
    for record in services.suppressions.list(project_id):
        add(record, "project")
    return list(views.values())


def _view_key(view: SuppressionView) -> tuple[str, str, str, str]:
    r = view.record
    return (r.rule_id, r.identity, r.value or "", view.source)


@router.get("/projects/{project_id}/suppressions")
def list_suppressions(
    project_id: str,
    services: Annotated[LocalServices, Depends(get_services)],
    settings: Annotated[ApiSettings, Depends(get_settings)],
    rule: Annotated[str | None, Query(max_length=40)] = None,
    cursor: str | None = None,
    limit: Annotated[int, Query()] = DEFAULT_LIMIT,
) -> Response:
    """The project's suppressions (suppression file and project state)."""
    wanted = rule.strip().upper() if rule and rule.strip() else None
    views = [
        v for v in _views(services, settings, project_id) if wanted is None or v.record.rule_id == wanted
    ]
    scope = f"suppressions:{project_id}:{wanted or ''}"
    return paginate(views, key=_view_key, scope=scope, cursor=cursor, limit=limit)


def _latest_report(services: LocalServices, project_id: str) -> Report:
    run_id = services.runs.latest_run(project_id)
    if run_id is None:
        raise NotFoundError(
            f"project {project_id} has no finished run to look the key up in: start a run first, "
            "or give the identity fingerprint shown in the report"
        )
    return services.runs.report(run_id)


def _identities(services: LocalServices, project_id: str, body: SuppressionCreate, rule_id: str) -> list[str]:
    if body.identity is not None and body.key is not None:
        raise UsageError("give either identity or key, not both")
    if body.identity is not None:
        ident = body.identity.strip().lower()
        if not _IDENTITY.fullmatch(ident):
            raise UsageError(
                "identity must be the 32 hex digit identity fingerprint of a finding "
                "(fingerprints.citeproofIdentity/v1 in the JSON report)"
            )
        return [ident]
    if body.key is None or not body.key.strip():
        raise UsageError("name the finding: give its identity fingerprint, or the entry key")
    wanted = body.key.strip().casefold()
    report = _latest_report(services, project_id)
    found = sorted(
        {
            i.fingerprints.identity
            for i in report.result.issues
            if i.rule_id == rule_id and i.key is not None and i.key.casefold() == wanted
        }
    )
    if not found:
        raise NotFoundError(
            f"the latest run has no {rule_id} finding for key {body.key.strip()!r}; check the rule id "
            "and the key, or give the identity fingerprint shown in the report"
        )
    return found


@router.post("/projects/{project_id}/suppressions", status_code=201)
def create_suppression(
    project_id: str,
    body: SuppressionCreate,
    services: Annotated[LocalServices, Depends(get_services)],
    settings: Annotated[ApiSettings, Depends(get_settings)],
) -> Response:
    """Suppress a finding; a justification is required."""
    if body.justification is None or not body.justification.strip():
        raise UsageError("a justification is required: say why this finding is acceptable")
    rule_id = body.rule_id.strip().upper()
    if not _RULE_ID.fullmatch(rule_id):
        raise UsageError(f"{body.rule_id!r} is not a rule id (rule ids look like CP-SYN-004)")
    status = _STATUS_NAMES.get(body.status.strip().lower().replace("_", "-"))
    if status is None:
        raise UsageError(f"unknown status {body.status!r} (use accepted, under-review or rejected)")
    services.registry.root(project_id)  # 404 before anything else
    identities = _identities(services, project_id, body, rule_id)
    value = body.value.strip().lower() if body.value and body.value.strip() else None
    try:
        records = [
            SuppressionRecord(
                rule_id=rule_id,
                identity=ident,
                value=value,
                justification=body.justification.strip(),
                status=status,
                author=body.author.strip() if body.author and body.author.strip() else None,
                created=services.env.clock.now(),
                expires=body.expires,
            )
            for ident in identities
        ]
    except ValidationError as exc:
        raise UsageError("; ".join(str(e["msg"]) for e in exc.errors(include_url=False))) from None
    configured = _suppression_file(project_config(services, settings, project_id))
    if configured is not None:
        root = services.registry.root(project_id)
        replaced = {suppression_id(r) for r in records}
        kept = tuple(
            r for r in _read_file_records(services, root, configured) if suppression_id(r) not in replaced
        )
        _write_file_records(root, configured, (*kept, *records))
    else:
        for record in records:
            services.suppressions.add(project_id, record)
    today = today_utc(services.env.clock)
    views = [
        SuppressionView(
            suppression_id=suppression_id(r),
            source="file" if configured is not None else "project",
            file=configured,
            expired=r.expires is not None and r.expires < today,
            record=r,
        )
        for r in records
    ]
    location = f"{API_PREFIX}/projects/{project_id}/suppressions/{views[0].suppression_id}"
    return json_response({"items": views}, status_code=201, headers={"Location": location})


@router.delete("/projects/{project_id}/suppressions/{sid}", status_code=204)
def delete_suppression(
    project_id: str,
    sid: str,
    services: Annotated[LocalServices, Depends(get_services)],
    settings: Annotated[ApiSettings, Depends(get_settings)],
) -> Response:
    """Remove a suppression from the suppression file and the project state."""
    wanted = sid.strip().lower()
    root = services.registry.root(project_id)
    removed = False
    configured = _suppression_file(project_config(services, settings, project_id))
    if configured is not None:
        records = _read_file_records(services, root, configured)
        kept = tuple(r for r in records if suppression_id(r) != wanted)
        if len(kept) != len(records):
            _write_file_records(root, configured, kept)
            removed = True
    with project_store(services, project_id) as store:
        for stored in store.suppressions():
            if suppression_id(stored.record) == wanted:
                store.delete_suppression(stored.id)
                removed = True
    if not removed:
        raise NotFoundError(f"project {project_id} has no suppression {sid}")
    return Response(status_code=204)


# ----------------------------------------------------------------------------- baseline
class BaselineInfo(CPModel):
    baseline_id: str
    run_id: str | None = None
    created_at: UtcDatetime
    active: bool
    tool: str
    rules_sha256: str | None = None
    entries: int
    by_severity: dict[str, int]


class BaselineFileView(CPModel):
    path: str
    exists: bool
    matches_active: bool


class BaselineView(CPModel):
    project_id: str
    active: BaselineInfo | None = None
    baselines: tuple[BaselineInfo, ...] = ()
    file: BaselineFileView


class BaselineSet(CPModel):
    """Body of ``PUT /projects/{pid}/baseline``: the run to take the baseline from (``null``
    deactivates the active baseline)."""

    run_id: str | None = Field(description="A finished run of the project, or null.")


def _info(project_id: str, rec: BaselineRecord) -> BaselineInfo:
    parsed = read_baseline(rec.data, source=f"baseline {rec.baseline_id[:16]}")
    counts = Counter(e.severity.value for e in parsed.entries)
    return BaselineInfo(
        baseline_id=rec.baseline_id,
        run_id=format_run_id(project_id, rec.run_id) if rec.run_id is not None else None,
        created_at=rec.created_at,
        active=rec.active,
        tool=parsed.tool,
        rules_sha256=parsed.rules_sha256,
        entries=len(parsed.entries),
        by_severity=dict(sorted(counts.items())),
    )


def _baseline_view(services: LocalServices, settings: ApiSettings, project_id: str) -> BaselineView:
    root = services.registry.root(project_id)
    configured = project_config(services, settings, project_id).rules.baseline_file or DEFAULT_BASELINE_FILE
    with project_store(services, project_id) as store:
        records = store.baselines()
    infos = tuple(_info(project_id, r) for r in records)
    active = next((r for r in records if r.active), None)
    base, rel = _project_path(root, configured)
    target = base / rel
    exists = target.is_file()
    matches = False
    if exists and active is not None:
        matches = hashlib.sha256(target.read_bytes()).hexdigest() == active.baseline_id
    return BaselineView(
        project_id=project_id,
        active=next((i for i in infos if i.active), None),
        baselines=infos,
        file=BaselineFileView(path=configured, exists=exists, matches_active=matches),
    )


@router.get("/projects/{project_id}/baseline")
def get_baseline(
    project_id: str,
    services: Annotated[LocalServices, Depends(get_services)],
    settings: Annotated[ApiSettings, Depends(get_settings)],
) -> Response:
    """The project's active baseline, earlier baselines and the baseline file."""
    return json_response(_baseline_view(services, settings, project_id))


def _pin(services: LocalServices, snapshot_id: str) -> None:
    path = services.env.user_store
    if path is None or not path.is_file():
        return
    conn = open_database(path, USER_STORE_SCHEMA)
    try:
        with contextlib.suppress(IntegrityError):  # a replayed bundle's snapshot is not stored
            EvidenceStore(conn, clock=services.env.clock).set_pinned(snapshot_id)
    finally:
        conn.close()


@router.put("/projects/{project_id}/baseline")
def set_baseline(
    project_id: str,
    body: BaselineSet,
    services: Annotated[LocalServices, Depends(get_services)],
    settings: Annotated[ApiSettings, Depends(get_settings)],
) -> Response:
    """Take the baseline from a finished run of the project (or deactivate it)."""
    root = services.registry.root(project_id)
    if body.run_id is None:
        with project_store(services, project_id) as store:
            store.set_active_baseline(None)
        return json_response(_baseline_view(services, settings, project_id))
    run_project, number = parse_run_id(body.run_id)
    if run_project != project_id:
        raise UsageError(f"run {body.run_id} belongs to another project: give a run of project {project_id}")
    report = services.runs.report(body.run_id)
    data = baseline_from_report(report)
    configured = project_config(services, settings, project_id).rules.baseline_file or DEFAULT_BASELINE_FILE
    _write_project_file(root, configured, data)
    with project_store(services, project_id) as store:
        store.save_baseline(data, run_id=number)
    _pin(services, report.manifest.snapshot_id)
    return json_response(_baseline_view(services, settings, project_id))


# ----------------------------------------------------------------------------- compare
class RegressionView(CPModel):
    rule_id: str
    identity: str
    baseline_severity: Severity
    severity: Severity


class BaselineRef(CPModel):
    source: Literal["active", "stored", "run"]
    baseline_id: str
    run_id: str | None = None


class CompareView(CPModel):
    run_id: str
    baseline: BaselineRef
    counts: dict[str, int]
    regressions: tuple[RegressionView, ...] = ()
    new: tuple[Issue, ...] = ()
    unchanged: tuple[Issue, ...] = ()
    updated: tuple[Issue, ...] = ()
    absent: tuple[Issue, ...] = ()


def _stored_baseline(services: LocalServices, project_id: str, ref: str | None) -> tuple[BaselineRecord, str]:
    with project_store(services, project_id) as store:
        if ref is None:
            active = store.active_baseline()
            if active is None:
                raise NotFoundError(
                    f"project {project_id} has no active baseline: set one with PUT "
                    f"{API_PREFIX}/projects/{project_id}/baseline, or name one with ?baseline="
                )
            return active, "active"
        matches = [b for b in store.baselines() if b.baseline_id.startswith(ref)]
    if not matches:
        raise NotFoundError(f"project {project_id} has no baseline {ref}")
    if len(matches) > 1:
        raise UsageError(f"baseline id prefix {ref} is ambiguous ({len(matches)} baselines match)")
    return matches[0], "stored"


def _resolve_baseline(
    services: LocalServices, project_id: str, run_id: str, ref: str | None
) -> tuple[BaselineFile, BaselineRef]:
    raw = ref.strip() if ref is not None else ""
    if raw and not _HEX_PREFIX.fullmatch(raw.lower()):
        other_project, _ = parse_run_id(raw)
        if other_project != project_id:
            raise UsageError(f"run {raw} belongs to another project than run {run_id}")
        data = baseline_from_report(services.runs.report(raw))
        parsed = read_baseline(data, source=f"run {raw}")
        sha = hashlib.sha256(data).hexdigest()
        return parsed, BaselineRef(source="run", baseline_id=sha, run_id=raw)
    record, source = _stored_baseline(services, project_id, raw.lower() or None)
    parsed = read_baseline(record.data, source=f"baseline {record.baseline_id[:16]}")
    origin = format_run_id(project_id, record.run_id) if record.run_id is not None else None
    kind: Literal["active", "stored"] = "active" if source == "active" else "stored"
    return parsed, BaselineRef(source=kind, baseline_id=record.baseline_id, run_id=origin)


@router.get("/runs/{run_id}/compare")
def compare_run(
    run_id: str,
    services: Annotated[LocalServices, Depends(get_services)],
    settings: Annotated[ApiSettings, Depends(get_settings)],
    baseline: Annotated[
        str | None, Query(max_length=200, description="Baseline id (or prefix) or another run id.")
    ] = None,
    state: Annotated[str | None, Query(description="Only list findings in this state.")] = None,
) -> Response:
    """The findings of a run against a baseline: new, unchanged, updated and absent."""
    wanted: BaselineState | None = None
    if state is not None and state.strip():
        try:
            wanted = BaselineState(state.strip().lower())
        except ValueError:
            raise UsageError(
                f"unknown baseline state {state!r} (use one of: {', '.join(s.value for s in _STATES)})"
            ) from None
    project_id = project_of_run(services, run_id)
    report = services.runs.report(run_id)
    parsed, ref = _resolve_baseline(services, project_id, run_id, baseline)
    config = project_config(services, settings, project_id)
    root = services.registry.root(project_id)
    catalogue = load_rule_catalogue(config, project_root=str(root), plugins=services.env.plugins)
    comparison = compare_with_baseline(report.result.issues, parsed, (r.rule for r in catalogue.rules))
    by_state: dict[BaselineState, list[Issue]] = {s: [] for s in _STATES}
    for issue in comparison.issues:
        if issue.baseline_state is not None:
            by_state[issue.baseline_state].append(issue)
    by_state[BaselineState.ABSENT].extend(comparison.absent)
    lists = {s: tuple(sorted(by_state[s], key=issue_sort_key)) for s in _STATES}

    def shown(s: BaselineState) -> tuple[Issue, ...]:
        return lists[s] if wanted is None or wanted is s else ()

    return json_response(
        CompareView(
            run_id=run_id,
            baseline=ref,
            counts={s.value: len(lists[s]) for s in _STATES},
            regressions=tuple(
                RegressionView(
                    rule_id=r.rule_id,
                    identity=r.identity,
                    baseline_severity=r.baseline_severity,
                    severity=r.severity,
                )
                for r in comparison.regressions
            ),
            new=shown(BaselineState.NEW),
            unchanged=shown(BaselineState.UNCHANGED),
            updated=shown(BaselineState.UPDATED),
            absent=shown(BaselineState.ABSENT),
        )
    )
