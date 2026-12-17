"""The application services (``pipeline.service_impl``): projects and inputs, runs through the
single run worker, run queries, approvals recorded as USER evidence, and suppressions."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.adapters.storage.evidence_store import EvidenceStore
from citeproof.adapters.storage.sqlite import USER_STORE_SCHEMA, open_database
from citeproof.config.models import CiteProofConfig, ReportConfig, RunOptions
from citeproof.errors import InputError, SnapshotError, UsageError
from citeproof.model.enums import ApprovalState, CorrectionMode, EvidenceKind, RunMode, Severity
from citeproof.model.issue import SuppressionRecord
from citeproof.pipeline import services
from citeproof.pipeline.service_impl import (
    LocalServices,
    NotFoundError,
    RunEnvironment,
    RunRequest,
    execute_run,
    format_run_id,
    parse_run_id,
    project_id_for,
)
from citeproof.snapshot.bundle import import_bundle
from tests.golden.full_check import scenario as full_check
from tests.golden.verify_bib import scenario as verify_bib
from tests.integration.report_stage.helpers import copy_project

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.slow]


def _replay_options() -> RunOptions:
    return RunOptions(
        command="check", mode=RunMode.REPLAY, snapshot=str(full_check.SNAPSHOT), strict_replay=True
    )


@pytest.fixture(scope="module")
def setup(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[LocalServices, str, Path]]:
    base = tmp_path_factory.mktemp("services")
    project = copy_project(full_check.PROJECT, base / "project", full_check.PATHS)
    clock = FakeClock(full_check.START)
    env = RunEnvironment(clock=clock, sleeper=clock, user_store=base / "home" / "store.sqlite")
    svc = LocalServices.open(roots=[project], workspace=base / "workspace", env=env)
    svc.projects._config_loader = lambda _root, _overrides: full_check.config()
    pid = project_id_for(project)
    svc.projects.add_inputs(pid, full_check.PATHS)
    try:
        yield svc, pid, project
    finally:
        svc.close()


def test_projects_and_inputs(setup: tuple[LocalServices, str, Path]) -> None:
    svc, pid, project = setup
    assert [p.project_id for p in svc.projects.projects()] == [pid]
    assert svc.projects.project(pid).root == project.resolve().as_posix()
    assert sorted(a.path for a in svc.projects.inputs(pid)) == sorted(full_check.PATHS)
    again = svc.projects.add_inputs(pid, ("refs.bib",))
    assert len(again) == 1
    with pytest.raises(InputError):
        svc.projects.add_inputs(pid, ("../outside.bib",))
    with pytest.raises(NotFoundError):
        svc.projects.project("0" * 16)


def test_run_through_the_worker_and_query_it(setup: tuple[LocalServices, str, Path]) -> None:
    svc, pid, project = setup
    run_id = svc.projects.start_run(pid, _replay_options())
    assert parse_run_id(run_id)[0] == pid
    result = svc.worker.wait(run_id, timeout_s=300)
    assert result.run_id == run_id
    status = svc.runs.status(run_id)
    assert status.status == "finished" and status.error_code is None
    manifest = svc.runs.manifest(run_id)
    assert manifest.result_hash == full_check.run_replay().result_hash
    assert manifest.mode is RunMode.REPLAY
    report = svc.runs.report(run_id)
    assert report.manifest == manifest
    warnings = svc.runs.issues(run_id, severity="warning")
    assert warnings and all(i.severity is Severity.WARNING for i in warnings)
    cov = svc.runs.issues(run_id, rule="CP-COV-002")
    assert [i.key for i in cov] == ["hochreiter1997long"]
    with pytest.raises(UsageError, match="unknown severity"):
        svc.runs.issues(run_id, severity="fatal")
    assert (project / "citeproof-out" / "report.html").is_file()
    assert [s.run_id for s in svc.runs.runs(pid)][-1] == run_id
    assert svc.runs.latest_run(pid) == run_id


def test_approval_is_user_evidence_and_changes_the_next_run(tmp_path: Path) -> None:
    """``check`` replayed from the ``verify_bib`` snapshot proposes corrections to its .bib."""
    project = tmp_path / "project"
    project.mkdir()
    shutil.copy(verify_bib.GOLDEN_DIR / verify_bib.BIB, project / verify_bib.BIB)
    clock = FakeClock(verify_bib.START)
    env = RunEnvironment(clock=clock, sleeper=clock, user_store=tmp_path / "home" / "store.sqlite")
    svc = LocalServices.open(roots=[project], env=env)
    svc.projects._config_loader = lambda _root, _overrides: CiteProofConfig(
        report=ReportConfig(formats=("bib-corrected",))
    )
    options = RunOptions(
        command="check", mode=RunMode.REPLAY, snapshot=str(verify_bib.SNAPSHOT), strict_replay=True
    )
    try:
        pid = project_id_for(project)
        svc.projects.add_inputs(pid, (verify_bib.BIB,))
        first = svc.projects.start_run(pid, options)
        svc.worker.wait(first)
        corrected = project / "citeproof-out" / "refs.corrected.bib"
        first_copy = corrected.read_bytes()  # autofix corrections only
        suggested = [c for c in svc.approvals.corrections(first) if c.mode is CorrectionMode.SUGGEST]
        assert suggested
        target = suggested[0]
        svc.approvals.decide(target.correction_id, "approved", "checked against the publisher page")
        conn = open_database(tmp_path / "home" / "store.sqlite", USER_STORE_SCHEMA)
        try:
            kinds = conn.execute("SELECT kind FROM evidence").fetchall()
        finally:
            conn.close()
        assert (EvidenceKind.USER.value,) in kinds
        second = svc.projects.start_run(pid, options)
        svc.worker.wait(second)
        before = svc.runs.manifest(first).state.approvals_sha256
        after = svc.runs.manifest(second).state.approvals_sha256
        assert before != after
        decided = [c for c in svc.approvals.corrections(second) if c.correction_id == target.correction_id]
        assert decided and decided[0].state is ApprovalState.APPROVED
        assert corrected.read_bytes() != first_copy  # the approved correction is applied too
        # undo, and refuse unknown decisions and corrections
        svc.approvals.decide(target.correction_id, "proposed", "")
        with pytest.raises(UsageError, match="unknown decision"):
            svc.approvals.decide(target.correction_id, "maybe", "")
        with pytest.raises(NotFoundError):
            svc.approvals.decide("f" * 64, "approved", "")
    finally:
        svc.close()


def test_suppressions(setup: tuple[LocalServices, str, Path]) -> None:
    svc, pid, _ = setup
    record = SuppressionRecord(
        rule_id="CP-COV-002", identity="a" * 32, justification="kept on purpose by the authors"
    )
    svc.suppressions.add(pid, record)
    assert svc.suppressions.list(pid) == (record,)
    svc.suppressions.remove(pid, "CP-COV-002", "a" * 32)
    assert svc.suppressions.list(pid) == ()
    with pytest.raises(NotFoundError):
        svc.suppressions.remove(pid, "CP-COV-002", "a" * 32)


def test_errors_before_the_run_is_recorded(setup: tuple[LocalServices, str, Path]) -> None:
    svc, pid, _ = setup
    bad = RunOptions(command="check", mode=RunMode.REPLAY, snapshot="missing.cpsnap")
    with pytest.raises(SnapshotError, match="does not exist"):
        svc.projects.start_run(pid, bad)
    with pytest.raises(UsageError, match="dry-run"):
        svc.projects.start_run(pid, RunOptions(command="check", mode=RunMode.OFFLINE, dry_run=True))


def test_run_ids() -> None:
    assert parse_run_id(format_run_id("abc123", 7)) == ("abc123", 7)
    for bad in ("", "abc", "abc-", "-3", "abc-x"):
        with pytest.raises(NotFoundError):
            parse_run_id(bad)


def test_unknown_runs_and_projects(setup: tuple[LocalServices, str, Path]) -> None:
    svc, pid, _ = setup
    with pytest.raises(NotFoundError):
        svc.runs.manifest(format_run_id(pid, 9999))
    with pytest.raises(NotFoundError):
        svc.runs.report(format_run_id("0" * 16, 1))


def test_workspace_projects(setup: tuple[LocalServices, str, Path]) -> None:
    svc, _, _ = setup
    info = svc.projects.create_project("thesis")
    assert info.name == "thesis"
    assert info.project_id in svc.registry.ids()
    with pytest.raises(UsageError, match="already exists"):
        svc.projects.create_project("thesis")
    with pytest.raises(UsageError, match="invalid project name"):
        svc.projects.create_project("../escape")
    with pytest.raises(InputError, match="no inputs"):
        svc.projects.start_run(info.project_id, _replay_options())
    # a project directory below the workspace is found again by a new service instance
    other = LocalServices.open(workspace=svc.registry.workspace, env=svc.env)
    try:
        assert info.project_id in other.registry.ids()
    finally:
        other.close()


def test_services_module_opens_the_local_services(tmp_path: Path) -> None:
    svc = services.open_services(roots=[tmp_path], env=RunEnvironment(user_store=None))
    try:
        assert isinstance(svc, LocalServices)
        assert svc.projects.projects()[0].project_id == project_id_for(tmp_path)
    finally:
        svc.close()


def test_user_store_snapshot_by_id_prefix(tmp_path: Path) -> None:
    """A replay can name a snapshot of the user store by an id prefix."""
    store_path = tmp_path / "store.sqlite"
    conn = open_database(store_path, USER_STORE_SCHEMA)
    try:
        import_bundle(EvidenceStore(conn), full_check.SNAPSHOT)
    finally:
        conn.close()
    project = copy_project(full_check.PROJECT, tmp_path / "project", full_check.PATHS)
    sid = full_check.load_bundle().manifest.snapshot_id
    clock = FakeClock(full_check.START)
    request = RunRequest(
        project_root=project,
        paths=full_check.PATHS,
        config=CiteProofConfig(),
        options=RunOptions(
            command="check", mode=RunMode.REPLAY, snapshot=sid[:12], strict_replay=True, dry_run=True
        ),
    )
    result = execute_run(request, RunEnvironment(clock=clock, sleeper=clock, user_store=store_path))
    assert result.outcome.manifest.snapshot_id == sid
    assert result.run_id is None and result.written == ()
    short = request.options.model_copy(update={"snapshot": sid[:4]})
    with pytest.raises(SnapshotError, match="too short"):
        execute_run(
            RunRequest(project_root=project, paths=full_check.PATHS, config=CiteProofConfig(), options=short),
            RunEnvironment(clock=clock, sleeper=clock, user_store=store_path),
        )
