"""Project state: projects, inputs, runs (manifest + result JSON), corrections approvals,
suppressions, baselines.

:class:`ProjectStore` persists ``<project>/.citeproof/project.sqlite`` (ARCHITECTURE.md
section 21). It is written only when the user asked for project state (never under
``--dry-run``; the caller simply does not open it).

Tables: ``projects``, ``inputs`` (:class:`~citeproof.model.document.InputArtifact`), ``runs``
(autoincrement ``run_id``, which is never part of results; the finished
:class:`~citeproof.model.manifest.RunManifest` and the report blob), ``approvals`` (keyed by
the content identity ``correction_id``), ``suppressions``
(:class:`~citeproof.model.issue.SuppressionRecord`, mirror of ``.citeproof/suppressions.yaml``),
``baselines`` (canonical baseline JSON, at most one active), ``rule_config`` and a local
content-addressed ``blobs`` table for report bytes.

Reads re-validate stored JSON and every content id (approvals: ``Correction.compute_id`` of
the stored diffs; baselines: SHA-256 of the JSON; reports: blob hash); a mismatch is an
:class:`~citeproof.errors.IntegrityError`. SQLite failures are
:class:`~citeproof.errors.StorageError` (exit 6). Every list is returned in a total order.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime

from pydantic import TypeAdapter, ValidationError

from citeproof.adapters.clock import Clock, SystemClock
from citeproof.adapters.storage.sqlite import (
    format_ts,
    get_blob,
    parse_ts,
    put_blob,
    storage_errors,
    write_transaction,
)
from citeproof.errors import IntegrityError
from citeproof.model.base import canonical_dumps, sha256_hex
from citeproof.model.correction import Correction, FieldDiff
from citeproof.model.document import InputArtifact
from citeproof.model.enums import ApprovalState, RunMode, Severity
from citeproof.model.issue import SuppressionRecord
from citeproof.model.manifest import RunManifest, StateHashes

__all__ = [
    "ApprovalRecord",
    "BaselineRecord",
    "ProjectInfo",
    "ProjectStore",
    "RuleConfigEntry",
    "RunRecord",
    "StoredSuppression",
]

_DIFFS = TypeAdapter(tuple[FieldDiff, ...])

_RUN_SELECT = (
    "SELECT run_id, command, mode, config_hash, rules_hash, as_of_date, status, started_at, finished_at, "
    "state_json, snapshot_id, result_hash, manifest_json, report_blob_sha256 FROM runs "
)
_APPROVAL_SELECT = (
    "SELECT correction_id, logical_key, diffs_json, state, note, decided_by, decided_at, evidence_id "
    "FROM approvals "
)


@dataclass(frozen=True)
class ProjectInfo:
    project_id: str
    name: str
    root: str


@dataclass(frozen=True)
class RunRecord:
    run_id: int
    command: str
    mode: RunMode
    config_hash: str
    rules_hash: str
    as_of_date: str
    status: str
    started_at: datetime
    finished_at: datetime | None
    state: StateHashes | None
    snapshot_id: str | None
    result_hash: str | None
    manifest: RunManifest | None
    report_blob_sha256: str | None


@dataclass(frozen=True)
class ApprovalRecord:
    correction_id: str
    logical_key: str
    diffs: tuple[FieldDiff, ...]
    state: ApprovalState
    note: str | None
    decided_by: str | None
    decided_at: datetime
    evidence_id: str | None


@dataclass(frozen=True)
class StoredSuppression:
    id: int
    record: SuppressionRecord


@dataclass(frozen=True)
class BaselineRecord:
    baseline_id: str
    run_id: int | None
    data: bytes
    active: bool
    created_at: datetime


@dataclass(frozen=True)
class RuleConfigEntry:
    rule_id: str
    severity: Severity | None
    disabled: bool


def _integrity(what: str, err: Exception) -> IntegrityError:
    return IntegrityError(f"stored {what} is not valid: {type(err).__name__}")


class ProjectStore:
    """Project state over one connection to ``project.sqlite``."""

    def __init__(self, conn: sqlite3.Connection, *, clock: Clock | None = None) -> None:
        self.conn = conn
        self._clock: Clock = clock if clock is not None else SystemClock()

    # ------------------------------------------------------------------ projects
    def set_project(self, project_id: str, name: str, root: str) -> None:
        with write_transaction(self.conn), storage_errors("store project"):
            self.conn.execute(
                "INSERT INTO projects(project_id, name, root) VALUES (?, ?, ?) "
                "ON CONFLICT(project_id) DO UPDATE SET name = excluded.name, root = excluded.root",
                (project_id, name, root),
            )

    def project(self, project_id: str) -> ProjectInfo | None:
        with storage_errors("read project"):
            row = self.conn.execute(
                "SELECT project_id, name, root FROM projects WHERE project_id = ?", (project_id,)
            ).fetchone()
        return None if row is None else ProjectInfo(str(row[0]), str(row[1]), str(row[2]))

    def projects(self) -> tuple[ProjectInfo, ...]:
        with storage_errors("list projects"):
            rows = self.conn.execute(
                "SELECT project_id, name, root FROM projects ORDER BY project_id"
            ).fetchall()
        return tuple(ProjectInfo(str(a), str(b), str(c)) for a, b, c in rows)

    # ------------------------------------------------------------------ inputs
    def add_input(self, artifact: InputArtifact) -> None:
        """Register an input (idempotent: the first registration's ``added_at`` is kept)."""
        with write_transaction(self.conn), storage_errors("store input"):
            self.conn.execute(
                "INSERT INTO inputs(artifact_id, path, format, role, size, encoding, added_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(artifact_id) DO UPDATE SET path = excluded.path, "
                "format = excluded.format, role = excluded.role, encoding = excluded.encoding",
                (
                    artifact.artifact_id,
                    artifact.path,
                    artifact.format.value,
                    artifact.role.value,
                    artifact.size,
                    artifact.encoding,
                    format_ts(self._clock.now()),
                ),
            )

    def inputs(self) -> tuple[InputArtifact, ...]:
        with storage_errors("list inputs"):
            rows = self.conn.execute(
                "SELECT artifact_id, path, format, role, size, encoding FROM inputs ORDER BY artifact_id"
            ).fetchall()
        out = []
        for a, p, f, r, s, e in rows:
            try:
                out.append(InputArtifact(artifact_id=a, path=p, format=f, role=r, size=s, encoding=e))
            except ValidationError as err:
                raise _integrity(f"input {a}", err) from err
        return tuple(out)

    # ------------------------------------------------------------------ runs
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
        """Insert a ``running`` run; returns its (local, non-result) ``run_id``."""
        with write_transaction(self.conn), storage_errors("start run"):
            cur = self.conn.execute(
                "INSERT INTO runs(command, mode, config_hash, rules_hash, "
                "state_json, snapshot_id, as_of_date, "
                "status, started_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'running', ?)",
                (
                    command,
                    mode.value,
                    config_hash,
                    rules_hash,
                    None if state is None else state.canonical_json().decode("utf-8"),
                    snapshot_id,
                    as_of_date,
                    format_ts(started_at or self._clock.now()),
                ),
            )
            run_id = cur.lastrowid
        assert run_id is not None
        return int(run_id)

    def finish_run(
        self,
        run_id: int,
        manifest: RunManifest,
        *,
        report: bytes | None = None,
        report_media_type: str = "application/json",
        finished_at: datetime | None = None,
    ) -> None:
        """Record the manifest (and the report bytes as a blob) of a finished run."""
        with write_transaction(self.conn), storage_errors("finish run"):
            row = self.conn.execute("SELECT command, status FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:
                raise IntegrityError(f"run {run_id} is not in the project store")
            if row[0] != manifest.command:
                raise IntegrityError(
                    f"run {run_id} was started as {row[0]!r}, manifest says {manifest.command!r}"
                )
            sha = None
            if report is not None:
                sha = put_blob(self.conn, report, stored_at=self._clock.now(), media_type=report_media_type)
            self.conn.execute(
                "UPDATE runs SET mode = ?, config_hash = ?, rules_hash = ?, state_json = ?, snapshot_id = ?, "
                "as_of_date = ?, result_hash = ?, manifest_json = ?, "
                "report_blob_sha256 = ?, status = 'finished', "
                "finished_at = ? WHERE run_id = ?",
                (
                    manifest.mode.value,
                    manifest.config_hash,
                    manifest.rules_hash,
                    manifest.state.canonical_json().decode("utf-8"),
                    manifest.snapshot_id,
                    manifest.as_of_date,
                    manifest.result_hash,
                    manifest.canonical_json().decode("utf-8"),
                    sha,
                    format_ts(finished_at or self._clock.now()),
                    run_id,
                ),
            )

    def fail_run(self, run_id: int, *, finished_at: datetime | None = None) -> None:
        with write_transaction(self.conn), storage_errors("fail run"):
            cur = self.conn.execute(
                "UPDATE runs SET status = 'failed', finished_at = ? WHERE run_id = ? AND status = 'running'",
                (format_ts(finished_at or self._clock.now()), run_id),
            )
        if not cur.rowcount:
            raise IntegrityError(f"run {run_id} is not a running run in the project store")

    def _run_from_row(self, row: tuple[object, ...]) -> RunRecord:
        (
            rid,
            command,
            mode,
            ch,
            rh,
            aod,
            status,
            started,
            finished,
            state_json,
            snap,
            result,
            man_json,
            rep,
        ) = row
        try:
            state = None if state_json is None else StateHashes.model_validate_json(str(state_json))
            manifest = None if man_json is None else RunManifest.model_validate_json(str(man_json))
            run_mode = RunMode(str(mode))
        except (ValidationError, ValueError) as err:
            raise _integrity(f"run {rid}", err) from err
        if manifest is not None and (
            manifest.result_hash != result
            or manifest.snapshot_id != snap
            or manifest.config_hash != ch
            or manifest.state != state
        ):
            raise IntegrityError(f"stored run {rid}: columns disagree with its manifest (tampered)")
        return RunRecord(
            run_id=int(str(rid)),
            command=str(command),
            mode=run_mode,
            config_hash=str(ch),
            rules_hash=str(rh),
            as_of_date=str(aod),
            status=str(status),
            started_at=parse_ts(str(started)),
            finished_at=None if finished is None else parse_ts(str(finished)),
            state=state,
            snapshot_id=None if snap is None else str(snap),
            result_hash=None if result is None else str(result),
            manifest=manifest,
            report_blob_sha256=None if rep is None else str(rep),
        )

    def run(self, run_id: int) -> RunRecord | None:
        with storage_errors("read run"):
            row = self.conn.execute(
                _RUN_SELECT + "WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        return None if row is None else self._run_from_row(tuple(row))

    def runs(self) -> tuple[RunRecord, ...]:
        with storage_errors("list runs"):
            rows = self.conn.execute(_RUN_SELECT + "ORDER BY run_id").fetchall()
        return tuple(self._run_from_row(tuple(r)) for r in rows)

    def latest_finished_run(self, command: str | None = None) -> RunRecord | None:
        with storage_errors("read run"):
            if command is None:
                row = self.conn.execute(
                    _RUN_SELECT + "WHERE status = 'finished' ORDER BY run_id DESC LIMIT 1"
                ).fetchone()
            else:
                row = self.conn.execute(
                    _RUN_SELECT + "WHERE status = 'finished' AND command = ? ORDER BY run_id DESC LIMIT 1",
                    (command,),
                ).fetchone()
        return None if row is None else self._run_from_row(tuple(row))

    def report(self, run_id: int) -> bytes | None:
        """The stored report bytes of a run (verified against the blob id)."""
        rec = self.run(run_id)
        if rec is None or rec.report_blob_sha256 is None:
            return None
        return get_blob(self.conn, rec.report_blob_sha256)

    def referenced_snapshot_ids(self) -> tuple[str, ...]:
        """Snapshot ids used by runs of this project (to pin them in the user store)."""
        with storage_errors("list run snapshots"):
            rows = self.conn.execute(
                "SELECT DISTINCT snapshot_id FROM runs WHERE snapshot_id IS NOT NULL ORDER BY snapshot_id"
            ).fetchall()
        return tuple(str(r[0]) for r in rows)

    # ------------------------------------------------------------------ approvals
    def set_approval(
        self,
        correction: Correction,
        state: ApprovalState,
        *,
        note: str | None = None,
        decided_by: str | None = None,
        decided_at: datetime | None = None,
        evidence_id: str | None = None,
    ) -> ApprovalRecord:
        """Record a decision for ``correction`` (upsert by ``correction_id``)."""
        if correction.correction_id != Correction.compute_id(correction.diffs):
            raise IntegrityError("correction_id does not match its diffs")
        logical_key = " ".join(sorted({d.logical_key for d in correction.diffs}))
        diffs_json = canonical_dumps(
            [d.model_dump(mode="json", by_alias=True) for d in correction.diffs]
        ).decode("utf-8")
        when = decided_at or self._clock.now()
        with write_transaction(self.conn), storage_errors("store approval"):
            self.conn.execute(
                "INSERT INTO approvals(correction_id, logical_key, diffs_json, state, "
                "note, decided_by, decided_at, "
                "evidence_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(correction_id) DO UPDATE SET "
                "state = excluded.state, note = excluded.note, decided_by = excluded.decided_by, "
                "decided_at = excluded.decided_at, evidence_id = excluded.evidence_id",
                (
                    correction.correction_id,
                    logical_key,
                    diffs_json,
                    state.value,
                    note,
                    decided_by,
                    format_ts(when),
                    evidence_id,
                ),
            )
        rec = self.approval(correction.correction_id)
        assert rec is not None
        return rec

    def _approval_from_row(self, row: tuple[object, ...]) -> ApprovalRecord:
        cid, lk, diffs_json, state, note, by, at, ev = row
        try:
            diffs = _DIFFS.validate_json(str(diffs_json))
            st = ApprovalState(str(state))
        except (ValidationError, ValueError) as err:
            raise _integrity(f"approval {cid}", err) from err
        if not diffs or Correction.compute_id(diffs) != cid:
            raise IntegrityError(f"stored approval {cid} does not match its diffs (tampered)")
        return ApprovalRecord(
            correction_id=str(cid),
            logical_key=str(lk),
            diffs=diffs,
            state=st,
            note=None if note is None else str(note),
            decided_by=None if by is None else str(by),
            decided_at=parse_ts(str(at)),
            evidence_id=None if ev is None else str(ev),
        )

    def approval(self, correction_id: str) -> ApprovalRecord | None:
        with storage_errors("read approval"):
            row = self.conn.execute(
                _APPROVAL_SELECT + "WHERE correction_id = ?",
                (correction_id,),
            ).fetchone()
        return None if row is None else self._approval_from_row(tuple(row))

    def approvals(self) -> tuple[ApprovalRecord, ...]:
        with storage_errors("list approvals"):
            rows = self.conn.execute(_APPROVAL_SELECT + "ORDER BY correction_id").fetchall()
        return tuple(self._approval_from_row(tuple(r)) for r in rows)

    def delete_approval(self, correction_id: str) -> bool:
        with write_transaction(self.conn), storage_errors("delete approval"):
            cur = self.conn.execute("DELETE FROM approvals WHERE correction_id = ?", (correction_id,))
        return bool(cur.rowcount)

    # ------------------------------------------------------------------ suppressions
    def add_suppression(self, record: SuppressionRecord) -> int:
        """Insert or update (same rule, identity and value) a suppression; returns its id."""
        with write_transaction(self.conn), storage_errors("store suppression"):
            self.conn.execute(
                "INSERT INTO suppressions(rule_id, identity, value, justification, "
                "status, author, created, expires, "
                "record_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(rule_id, identity, ifnull(value, '')) DO UPDATE SET "
                "justification = excluded.justification, "
                "status = excluded.status, author = excluded.author, created = excluded.created, "
                "expires = excluded.expires, record_json = excluded.record_json",
                (
                    record.rule_id,
                    record.identity,
                    record.value,
                    record.justification,
                    record.status.value,
                    record.author,
                    None if record.created is None else format_ts(record.created),
                    record.expires,
                    record.canonical_json().decode("utf-8"),
                ),
            )
            row = self.conn.execute(
                "SELECT id FROM suppressions WHERE rule_id = ? AND identity = ? AND ifnull(value, '') = ?",
                (record.rule_id, record.identity, record.value or ""),
            ).fetchone()
        return int(row[0])

    def replace_suppressions(self, records: tuple[SuppressionRecord, ...]) -> None:
        """Mirror the suppression file: the stored set becomes exactly ``records`` (atomically)."""
        with write_transaction(self.conn), storage_errors("replace suppressions"):
            self.conn.execute("DELETE FROM suppressions")
            for r in sorted(records, key=lambda x: (x.rule_id, x.identity, x.value or "")):
                self.add_suppression(r)

    def suppressions(self) -> tuple[StoredSuppression, ...]:
        with storage_errors("list suppressions"):
            rows = self.conn.execute(
                "SELECT id, rule_id, identity, value, justification, status, expires, "
                "record_json FROM suppressions "
                "ORDER BY rule_id, identity, ifnull(value, ''), id"
            ).fetchall()
        out = []
        for sid, rule_id, identity, value, justification, status, expires, record_json in rows:
            try:
                rec = SuppressionRecord.model_validate_json(str(record_json))
            except ValidationError as err:
                raise _integrity(f"suppression {sid}", err) from err
            cols = (rule_id, identity, value, justification, status, expires)
            if cols != (
                rec.rule_id,
                rec.identity,
                rec.value,
                rec.justification,
                rec.status.value,
                rec.expires,
            ):
                raise IntegrityError(f"stored suppression {sid}: columns disagree with its record (tampered)")
            out.append(StoredSuppression(id=int(sid), record=rec))
        return tuple(out)

    def delete_suppression(self, suppression_id: int) -> bool:
        with write_transaction(self.conn), storage_errors("delete suppression"):
            cur = self.conn.execute("DELETE FROM suppressions WHERE id = ?", (suppression_id,))
        return bool(cur.rowcount)

    # ------------------------------------------------------------------ baselines
    def save_baseline(self, data: bytes, *, run_id: int | None = None, activate: bool = True) -> str:
        """Store a canonical baseline file; returns ``baseline_id`` (SHA-256 of the bytes)."""
        try:
            json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as err:
            raise ValueError("a baseline must be UTF-8 JSON") from err
        bid = sha256_hex(data)
        with write_transaction(self.conn), storage_errors("store baseline"):
            if (
                run_id is not None
                and self.conn.execute("SELECT 1 FROM runs WHERE run_id = ?", (run_id,)).fetchone() is None
            ):
                raise IntegrityError(f"baseline names unknown run {run_id}")
            self.conn.execute(
                "INSERT INTO baselines(baseline_id, run_id, json, active, created_at) VALUES (?, ?, ?, 0, ?) "
                "ON CONFLICT(baseline_id) DO UPDATE SET run_id = ifnull(excluded.run_id, baselines.run_id)",
                (bid, run_id, data.decode("utf-8"), format_ts(self._clock.now())),
            )
            if activate:
                self.set_active_baseline(bid)
        return bid

    def set_active_baseline(self, baseline_id: str | None) -> None:
        """Make ``baseline_id`` the active baseline (``None``: no active baseline)."""
        with write_transaction(self.conn), storage_errors("activate baseline"):
            self.conn.execute("UPDATE baselines SET active = 0 WHERE active = 1")
            if baseline_id is not None:
                cur = self.conn.execute(
                    "UPDATE baselines SET active = 1 WHERE baseline_id = ?", (baseline_id,)
                )
                if not cur.rowcount:
                    raise IntegrityError(f"baseline {baseline_id} is not in the project store")

    def _baseline_from_row(self, row: tuple[object, ...]) -> BaselineRecord:
        bid, run_id, text, active, created = row
        data = str(text).encode("utf-8")
        if sha256_hex(data) != bid:
            raise IntegrityError(f"stored baseline {bid} does not match its hash (tampered)")
        return BaselineRecord(
            baseline_id=str(bid),
            run_id=None if run_id is None else int(str(run_id)),
            data=data,
            active=bool(active),
            created_at=parse_ts(str(created)),
        )

    def baseline(self, baseline_id: str) -> BaselineRecord | None:
        with storage_errors("read baseline"):
            row = self.conn.execute(
                "SELECT baseline_id, run_id, json, active, created_at FROM baselines WHERE baseline_id = ?",
                (baseline_id,),
            ).fetchone()
        return None if row is None else self._baseline_from_row(tuple(row))

    def active_baseline(self) -> BaselineRecord | None:
        with storage_errors("read baseline"):
            row = self.conn.execute(
                "SELECT baseline_id, run_id, json, active, created_at FROM baselines WHERE active = 1"
            ).fetchone()
        return None if row is None else self._baseline_from_row(tuple(row))

    def baselines(self) -> tuple[BaselineRecord, ...]:
        with storage_errors("list baselines"):
            rows = self.conn.execute(
                "SELECT baseline_id, run_id, json, active, created_at FROM baselines "
                "ORDER BY created_at, baseline_id"
            ).fetchall()
        return tuple(self._baseline_from_row(tuple(r)) for r in rows)

    def baseline_snapshot_ids(self) -> tuple[str, ...]:
        """Snapshot ids of the runs baselines were taken from (to pin them)."""
        with storage_errors("list baseline snapshots"):
            rows = self.conn.execute(
                "SELECT DISTINCT r.snapshot_id FROM baselines b JOIN runs r ON r.run_id = b.run_id "
                "WHERE r.snapshot_id IS NOT NULL ORDER BY r.snapshot_id"
            ).fetchall()
        return tuple(str(r[0]) for r in rows)

    # ------------------------------------------------------------------ rule configuration
    def set_rule_config(
        self, rule_id: str, *, severity: Severity | None = None, disabled: bool = False
    ) -> None:
        with write_transaction(self.conn), storage_errors("store rule configuration"):
            self.conn.execute(
                "INSERT INTO rule_config(rule_id, severity, disabled) VALUES (?, ?, "
                "?) ON CONFLICT(rule_id) DO "
                "UPDATE SET severity = excluded.severity, disabled = excluded.disabled",
                (rule_id, None if severity is None else severity.value, int(disabled)),
            )

    def rule_config(self) -> tuple[RuleConfigEntry, ...]:
        with storage_errors("read rule configuration"):
            rows = self.conn.execute(
                "SELECT rule_id, severity, disabled FROM rule_config ORDER BY rule_id"
            ).fetchall()
        out = []
        for rid, sev, dis in rows:
            try:
                severity = None if sev is None else Severity(str(sev))
            except ValueError as err:
                raise _integrity(f"rule configuration {rid}", err) from err
            out.append(RuleConfigEntry(rule_id=str(rid), severity=severity, disabled=bool(dis)))
        return tuple(out)

    def delete_rule_config(self, rule_id: str) -> bool:
        with write_transaction(self.conn), storage_errors("delete rule configuration"):
            cur = self.conn.execute("DELETE FROM rule_config WHERE rule_id = ?", (rule_id,))
        return bool(cur.rowcount)
