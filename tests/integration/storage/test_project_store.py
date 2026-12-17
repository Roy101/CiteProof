"""Project state: projects, inputs, runs, approvals, suppressions, baselines, rule config ."""

from __future__ import annotations

import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.adapters.storage.project_store import ProjectStore
from citeproof.adapters.storage.sqlite import PROJECT_STORE_SCHEMA, open_database
from citeproof.errors import IntegrityError, StorageError
from citeproof.model.base import canonical_dumps, sha256_hex
from citeproof.model.correction import Correction, FieldDiff
from citeproof.model.document import InputArtifact
from citeproof.model.enums import (
    ApprovalState,
    CorrectionMode,
    DiffBasis,
    DiffOp,
    InputFormat,
    InputRole,
    RunMode,
    Severity,
    SuppressionStatus,
)
from citeproof.model.issue import SuppressionRecord
from citeproof.model.manifest import AnalysisResult, RunManifest, SoftwareVersions, StateHashes
from tests.support.factories import T0

pytestmark = pytest.mark.integration

STATE = StateHashes(suppressions_sha256="a" * 64, baseline_sha256="b" * 64, approvals_sha256="c" * 64)
ART = InputArtifact(
    artifact_id=sha256_hex(b"@article{x}"),
    path="refs.bib",
    format=InputFormat.BIBTEX,
    role=InputRole.BIBLIOGRAPHY,
    size=11,
    encoding="utf-8",
)


@pytest.fixture
def store(project_conn: sqlite3.Connection, clock: FakeClock) -> ProjectStore:
    return ProjectStore(project_conn, clock=clock)


def _manifest(command: str = "check", snapshot: str = "1" * 64) -> RunManifest:
    result = AnalysisResult(records=())
    return RunManifest(
        command=command,
        stages_run=("ingest", "parse"),
        mode=RunMode.OFFLINE,
        inputs=(ART,),
        config_hash="d" * 64,
        rules_hash="e" * 64,
        state=STATE,
        versions=SoftwareVersions(citeproof="0.1.0", python="3.12.3", unicodedata="15.1.0", packages={}),
        snapshot_id=snapshot,
        as_of_date="2026-12-11",
        result_hash=result.content_hash(),
        started_at=T0,
        finished_at=T0 + timedelta(seconds=2),
    )


def _correction(after: str = "2016", key: str = "he2016deep") -> Correction:
    diff = FieldDiff(
        record_id="r1",
        logical_key=f"key:{key}",
        key=key,
        field="year",
        op=DiffOp.ADD,
        before=None,
        after=after,
        basis=DiffBasis.RULE,
        rule_id="CP-META-001",
    )
    return Correction(
        correction_id=Correction.compute_id((diff,)),
        record_id="r1",
        key=key,
        diffs=(diff,),
        mode=CorrectionMode.SUGGEST,
    )


def _supp(rule: str = "CP-SYN-001", identity: str = "1" * 32, value: str | None = None) -> SuppressionRecord:
    return SuppressionRecord(
        rule_id=rule,
        identity=identity,
        value=value,
        justification="known false positive",
        expires="2027-01-01",
    )


# --------------------------------------------------------------------------- projects and inputs


def test_projects(store: ProjectStore) -> None:
    assert store.project("p") is None
    store.set_project("p", "Thesis", ".")
    store.set_project("p", "Thesis v2", ".")
    store.set_project("a", "Other", "sub")
    assert store.project("p") is not None and store.project("p").name == "Thesis v2"  # type: ignore[union-attr]
    assert [p.project_id for p in store.projects()] == ["a", "p"]


def test_inputs_are_idempotent(store: ProjectStore, clock: FakeClock) -> None:
    store.add_input(ART)
    clock.sleep(10)
    store.add_input(ART)
    other = ART.model_copy(update={"artifact_id": "0" * 64, "path": "a.bib"})
    store.add_input(other)
    assert store.inputs() == (other, ART)
    added = store.conn.execute(
        "SELECT added_at FROM inputs WHERE artifact_id = ?", (ART.artifact_id,)
    ).fetchone()
    assert added[0].startswith("2026-12-11T09:30:00")


# --------------------------------------------------------------------------- runs


def test_run_lifecycle(store: ProjectStore) -> None:
    run_id = store.start_run(
        command="check",
        mode=RunMode.OFFLINE,
        config_hash="d" * 64,
        rules_hash="e" * 64,
        as_of_date="2026-12-11",
    )
    rec = store.run(run_id)
    assert rec is not None and rec.status == "running" and rec.manifest is None and rec.started_at == T0
    man = _manifest()
    report = man.canonical_json()
    store.finish_run(run_id, man, report=report)
    rec = store.run(run_id)
    assert rec is not None
    assert rec.status == "finished" and rec.manifest == man and rec.state == STATE
    assert rec.result_hash == man.result_hash and rec.snapshot_id == man.snapshot_id
    assert store.report(run_id) == report
    assert store.latest_finished_run() == rec
    assert store.latest_finished_run("verify") is None
    second = store.start_run(
        command="verify",
        mode=RunMode.ONLINE,
        config_hash="d" * 64,
        rules_hash="e" * 64,
        as_of_date="2026-12-11",
    )
    store.fail_run(second)
    assert [r.status for r in store.runs()] == ["finished", "failed"]
    assert store.referenced_snapshot_ids() == ("1" * 64,)
    with pytest.raises(IntegrityError):
        store.fail_run(second)  # not running any more
    with pytest.raises(IntegrityError):
        store.finish_run(second, _manifest(command="replay"))
    with pytest.raises(IntegrityError):
        store.finish_run(999, man)


def test_tampered_run_rows(store: ProjectStore) -> None:
    run_id = store.start_run(
        command="check",
        mode=RunMode.OFFLINE,
        config_hash="d" * 64,
        rules_hash="e" * 64,
        as_of_date="2026-12-11",
    )
    store.finish_run(run_id, _manifest(), report=b'{"report":1}\n')
    store.conn.execute("UPDATE runs SET result_hash = ?", ("f" * 64,))
    with pytest.raises(IntegrityError):
        store.run(run_id)
    store.conn.execute(
        "UPDATE runs SET result_hash = ?, manifest_json = '{\"x\":1}'", (_manifest().result_hash,)
    )
    with pytest.raises(IntegrityError):
        store.runs()


def test_tampered_report_blob(store: ProjectStore) -> None:
    run_id = store.start_run(
        command="check",
        mode=RunMode.OFFLINE,
        config_hash="d" * 64,
        rules_hash="e" * 64,
        as_of_date="2026-12-11",
    )
    store.finish_run(run_id, _manifest(), report=b'{"report":1}\n')
    store.conn.execute("UPDATE blobs SET size = 1")
    with pytest.raises(IntegrityError):
        store.report(run_id)


# --------------------------------------------------------------------------- approvals


def test_approvals_keyed_by_content_identity(store: ProjectStore, clock: FakeClock) -> None:
    corr = _correction()
    rec = store.set_approval(corr, ApprovalState.APPROVED, decided_by="alice", note="checked")
    assert rec.correction_id == corr.correction_id and rec.state is ApprovalState.APPROVED
    assert rec.diffs == corr.diffs and rec.logical_key == "key:he2016deep" and rec.decided_at == T0
    # the same proposal (same identity) found again in a later run with another record id
    again = _correction()
    assert again.correction_id == corr.correction_id
    clock.sleep(5)
    rec2 = store.set_approval(again, ApprovalState.APPLIED)
    assert rec2.state is ApprovalState.APPLIED and rec2.decided_at == T0 + timedelta(seconds=5)
    other = _correction(after="2017")
    store.set_approval(other, ApprovalState.REJECTED)
    ids = [a.correction_id for a in store.approvals()]
    assert ids == sorted([corr.correction_id, other.correction_id])
    assert store.delete_approval(other.correction_id) and not store.delete_approval(other.correction_id)
    assert store.approval(other.correction_id) is None


def test_tampered_approval(store: ProjectStore) -> None:
    corr = _correction()
    store.set_approval(corr, ApprovalState.APPROVED)
    forged = canonical_dumps([_correction(after="1999").diffs[0].model_dump(mode="json")]).decode()
    store.conn.execute("UPDATE approvals SET diffs_json = ?", (forged,))
    with pytest.raises(IntegrityError):
        store.approval(corr.correction_id)
    store.conn.execute("UPDATE approvals SET diffs_json = 'garbage'")
    with pytest.raises(IntegrityError):
        store.approvals()


# --------------------------------------------------------------------------- suppressions


def test_suppressions_upsert_list_and_mirror(store: ProjectStore) -> None:
    a = _supp()
    sid = store.add_suppression(a)
    assert store.add_suppression(a.model_copy(update={"justification": "updated"})) == sid
    store.add_suppression(_supp(value="2" * 32))
    store.add_suppression(_supp(rule="CP-AAA-001"))
    rules = [(s.record.rule_id, s.record.value) for s in store.suppressions()]
    assert rules == [("CP-AAA-001", None), ("CP-SYN-001", None), ("CP-SYN-001", "2" * 32)]
    assert store.suppressions()[1].record.justification == "updated"
    store.replace_suppressions((_supp(rule="CP-ZZZ-009", identity="3" * 32),))
    assert [s.record.rule_id for s in store.suppressions()] == ["CP-ZZZ-009"]
    only = store.suppressions()[0]
    assert store.delete_suppression(only.id) and store.suppressions() == ()


def test_suppression_status_and_expiry_round_trip(store: ProjectStore) -> None:
    rec = _supp().model_copy(
        update={"status": SuppressionStatus.UNDER_REVIEW, "author": "bob", "created": T0}
    )
    store.add_suppression(rec)
    assert store.suppressions()[0].record == rec


def test_suppression_justification_is_mandatory_in_sql(store: ProjectStore) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        store.conn.execute(
            "INSERT INTO suppressions(rule_id, identity, justification, status, record_json) VALUES "
            "('r', 'i', '', 'accepted', '{}')"
        )


def test_tampered_suppression(store: ProjectStore) -> None:
    store.add_suppression(_supp())
    store.conn.execute("UPDATE suppressions SET expires = '2099-01-01'")
    with pytest.raises(IntegrityError):
        store.suppressions()


# --------------------------------------------------------------------------- baselines


def test_baselines_one_active(store: ProjectStore, clock: FakeClock) -> None:
    run_id = store.start_run(
        command="check",
        mode=RunMode.OFFLINE,
        config_hash="d" * 64,
        rules_hash="e" * 64,
        as_of_date="2026-12-11",
    )
    store.finish_run(run_id, _manifest(snapshot="5" * 64))
    b1 = store.save_baseline(b'{"entries":[]}\n', run_id=run_id)
    assert b1 == sha256_hex(b'{"entries":[]}\n')
    assert store.save_baseline(b'{"entries":[]}\n') == b1  # idempotent, run_id kept
    active = store.active_baseline()
    assert active is not None and active.baseline_id == b1 and active.run_id == run_id
    clock.sleep(1)
    b2 = store.save_baseline(b'{"entries":[1]}\n')
    assert store.active_baseline().baseline_id == b2  # type: ignore[union-attr]
    assert [b.active for b in store.baselines()] == [False, True]
    store.set_active_baseline(b1)
    assert store.active_baseline().baseline_id == b1  # type: ignore[union-attr]
    store.set_active_baseline(None)
    assert store.active_baseline() is None
    assert store.baseline_snapshot_ids() == ("5" * 64,)
    with pytest.raises(IntegrityError):
        store.set_active_baseline("0" * 64)
    with pytest.raises(ValueError):
        store.save_baseline(b"not json")
    with pytest.raises(IntegrityError):
        store.save_baseline(b"{}", run_id=42)


def test_tampered_baseline(store: ProjectStore) -> None:
    bid = store.save_baseline(b'{"entries":[]}\n')
    store.conn.execute("UPDATE baselines SET json = '{\"entries\":[2]}'")
    with pytest.raises(IntegrityError):
        store.baseline(bid)


# --------------------------------------------------------------------------- rule configuration


def test_rule_config(store: ProjectStore) -> None:
    store.set_rule_config("CP-SYN-002", severity=Severity.ERROR)
    store.set_rule_config("CP-INT-001", disabled=True)
    store.set_rule_config("CP-SYN-002", severity=Severity.INFO)
    assert [(r.rule_id, r.severity, r.disabled) for r in store.rule_config()] == [
        ("CP-INT-001", None, True),
        ("CP-SYN-002", Severity.INFO, False),
    ]
    assert store.delete_rule_config("CP-INT-001") and not store.delete_rule_config("CP-INT-001")
    store.conn.execute("UPDATE rule_config SET severity = 'fatal'")
    with pytest.raises(IntegrityError):
        store.rule_config()


# --------------------------------------------------------------------------- files


def test_project_store_file_and_errors(tmp_path: Path, clock: FakeClock) -> None:
    path = tmp_path / ".citeproof" / "project.sqlite"
    conn = open_database(path, PROJECT_STORE_SCHEMA)
    ProjectStore(conn, clock=clock).add_input(ART)
    conn.close()
    conn = open_database(path, PROJECT_STORE_SCHEMA)
    store = ProjectStore(conn, clock=clock)
    assert store.inputs() == (ART,)
    conn.close()
    with pytest.raises(StorageError) as info:
        store.inputs()  # closed connection
    assert info.value.exit_code == 6
