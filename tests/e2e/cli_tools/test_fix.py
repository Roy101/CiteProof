"""``citeproof fix``: the diff by default, corrected and review-required copies with ``--write``,
approved corrections from the project state, and never a change to the inputs.

Every run replays the committed ``verify_bib`` snapshot (40 entries, strict, no network)."""

from __future__ import annotations

from pathlib import Path

import pytest

from citeproof.adapters.clock import SystemClock
from citeproof.adapters.storage.project_store import ProjectStore
from citeproof.adapters.storage.sqlite import PROJECT_STORE_SCHEMA, open_database, project_store_path
from citeproof.model.enums import ApprovalState, CorrectionMode
from citeproof.pipeline.stages.corrections import apply_corrections
from tests.e2e.cli_tools.helpers import (
    EXPECTED,
    apply_diff,
    copy_project,
    diff_body,
    isolated_env,
    outputs,
    run_cli,
    split_diff,
    tree,
)
from tests.golden.corrections.test_corrections_golden import fix_run
from tests.golden.verify_bib import scenario as verify_bib
from tests.support.golden import assert_golden

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

SNAPSHOT = str(verify_bib.SNAPSHOT)
REPLAY = ["--replay", SNAPSHOT, "--strict"]


def _project(tmp: Path) -> Path:
    return copy_project(verify_bib.GOLDEN_DIR, tmp / "project", [verify_bib.BIB])


@pytest.fixture(scope="module")
def autofix(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str, bytes]:
    """``fix --approve-autofix`` (default mode): the printed diff and the untouched project."""
    tmp = tmp_path_factory.mktemp("autofix")
    project = _project(tmp)
    done = run_cli(
        ["fix", "refs.bib", "--approve-autofix", *REPLAY], cwd=project, env=isolated_env(tmp / "home")
    )
    assert done.code == 0, done.stderr
    return project, done.stderr, done.stdout.encode("utf-8")


def test_default_prints_the_diff_and_writes_no_file(autofix: tuple[Path, str, bytes]) -> None:
    project, stderr, diff = autofix
    assert (project / "refs.bib").read_bytes() == (verify_bib.GOLDEN_DIR / verify_bib.BIB).read_bytes()
    assert not (project / "citeproof-out").exists()
    assert diff.startswith(b"# citeproof unified diff\n# citeproof: ")
    assert b"\n# command: fix\n" in diff
    assert "6 correction(s) written into 1 corrected copy." in stderr
    assert "14 suggested correction(s) wait for a decision" in stderr
    assert "add --write" in stderr


def test_printed_diff_matches_the_golden_and_applies(autofix: tuple[Path, str, bytes]) -> None:
    _, _, diff = autofix
    assert_golden(diff_body(diff), EXPECTED / "fix" / "changes.diff")
    parts = split_diff(diff)
    assert sorted(parts) == ["refs.bib"]
    original = (verify_bib.GOLDEN_DIR / verify_bib.BIB).read_bytes()
    outcome = fix_run(verify_bib.load_bundle())
    artifact_id = next(a.artifact_id for a in outcome.manifest.inputs if a.path == verify_bib.BIB)
    expected = apply_corrections(
        original, outcome.result.corrections, artifact_id=artifact_id, approve_autofix=True
    )
    assert len(expected.applied) == 6
    assert apply_diff(original, parts["refs.bib"]) == expected.data


def test_without_approval_nothing_changes(tmp_path: Path) -> None:
    project = _project(tmp_path)
    done = run_cli(["fix", "refs.bib", *REPLAY], cwd=project, env=isolated_env(tmp_path / "home"))
    assert done.code == 0, done.stderr
    assert done.stdout == ""
    assert "Nothing to change" in done.stderr
    assert "6 autofix correction(s) are not included: add --approve-autofix" in done.stderr


def test_write_produces_the_corrected_and_review_files(
    tmp_path: Path, autofix: tuple[Path, str, bytes]
) -> None:
    project = _project(tmp_path)
    original = (project / "refs.bib").read_bytes()
    done = run_cli(
        ["fix", "refs.bib", "--approve-autofix", "--write", *REPLAY],
        cwd=project,
        env=isolated_env(tmp_path / "home"),
    )
    assert done.code == 0, done.stderr
    assert done.stdout == ""
    assert (project / "refs.bib").read_bytes() == original
    written = outputs(project / "citeproof-out")
    assert sorted(written) == ["changes.diff", "refs.corrected.bib", "review-required.bib"]
    assert_golden(written["refs.corrected.bib"], EXPECTED / "fix" / "refs.corrected.bib")
    assert_golden(written["review-required.bib"], EXPECTED / "fix" / "review-required.bib")
    assert diff_body(written["changes.diff"]) == diff_body(autofix[2])
    assert (
        apply_diff(original, split_diff(written["changes.diff"])["refs.bib"]) == written["refs.corrected.bib"]
    )
    assert "git apply citeproof-out" in done.stderr


def test_out_writes_there_and_formats_add_reports(tmp_path: Path) -> None:
    project = _project(tmp_path)
    done = run_cli(
        ["fix", "refs.bib", "--out", "fixed", "--format", "json", *REPLAY],
        cwd=project,
        env=isolated_env(tmp_path / "home"),
    )
    assert done.code == 0, done.stderr
    written = outputs(project / "fixed")
    assert {"refs.corrected.bib", "review-required.bib", "changes.diff", "report.json"} <= set(written)
    # without --approve-autofix and without approvals the copy equals the input
    assert written["refs.corrected.bib"] == (project / "refs.bib").read_bytes()


def test_dry_run_wins_over_write(tmp_path: Path) -> None:
    project = _project(tmp_path)
    before = tree(project)
    done = run_cli(
        ["fix", "refs.bib", "--approve-autofix", "--write", "--dry-run", *REPLAY],
        cwd=project,
        env=isolated_env(tmp_path / "home"),
    )
    assert done.code == 0, done.stderr
    assert tree(project) == before
    assert "--dry-run: nothing is written" in done.stderr
    assert "--- a/refs.bib" in done.stdout


def test_stored_approvals_are_written(tmp_path: Path) -> None:
    project = _project(tmp_path)
    env = isolated_env(tmp_path / "home")
    first = run_cli(["fix", "refs.bib", *REPLAY], cwd=project, env=env)
    assert first.code == 0, first.stderr
    outcome = fix_run(verify_bib.load_bundle())
    target = next(
        c
        for c in outcome.result.corrections
        if c.mode is CorrectionMode.SUGGEST and c.key == "shannon1948year"
    )
    conn = open_database(project_store_path(project), PROJECT_STORE_SCHEMA)
    try:
        ProjectStore(conn, clock=SystemClock()).set_approval(target, ApprovalState.APPROVED, note="checked")
    finally:
        conn.close()
    done = run_cli(["fix", "refs.bib", *REPLAY], cwd=project, env=env)
    assert done.code == 0, done.stderr
    assert "1 correction(s) written" in done.stderr
    original = (project / "refs.bib").read_bytes()
    patched = apply_diff(original, split_diff(done.stdout.encode("utf-8"))["refs.bib"])
    artifact_id = next(a.artifact_id for a in outcome.manifest.inputs if a.path == verify_bib.BIB)
    approved = target.model_copy(update={"state": ApprovalState.APPROVED})
    assert patched == apply_corrections(original, [approved], artifact_id=artifact_id).data
    assert patched != original


def test_fix_needs_a_bibliography(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "paper.tex").write_text("\\documentclass{article}\\begin{document}\\cite{a}\\end{document}\n")
    done = run_cli(
        ["fix", "paper.tex", "--offline", "--dry-run"], cwd=project, env=isolated_env(tmp_path / "home")
    )
    assert done.code == 2
    assert "fix needs a .bib file" in done.stderr
