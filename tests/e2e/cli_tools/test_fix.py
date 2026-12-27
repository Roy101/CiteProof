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
    # 9 autofix corrections: the page ranges of lecun2015nopages, silver2016pages and
    # wakefield1998noauthors are automatic since 0.2.4 (their conflict check compares canonical ranges)
    assert "9 correction(s) written into 1 corrected copy." in stderr
    assert "3 safe fix(es) available: add --accept-safe to write them." in stderr
    assert "13 suggested correction(s) wait for a decision" in stderr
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
    assert len(expected.applied) == 9
    assert apply_diff(original, parts["refs.bib"]) == expected.data


def test_without_approval_nothing_changes(tmp_path: Path) -> None:
    project = _project(tmp_path)
    done = run_cli(["fix", "refs.bib", *REPLAY], cwd=project, env=isolated_env(tmp_path / "home"))
    assert done.code == 0, done.stderr
    assert done.stdout == ""
    assert "Nothing to change" in done.stderr
    assert "9 autofix correction(s) are not included: add --approve-autofix" in done.stderr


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


# -- --accept-safe ------------------------------------------------------------------------------
#: The safe set of the scenario: the arXiv DOIs of three preprint entries, each looked up by the
#: entry's own arXiv id in DataCite (the autofix corrections are on entries that need review for
#: another reason: confirmed duplicates and a retracted paper).
SAFE_DOIS = {
    "he2016arxivform": "10.48550/arxiv.1512.03385",
    "kingma2014adam": "10.48550/arxiv.1412.6980",
    "vaswani2017arxiv": "10.48550/arxiv.1706.03762",
}


@pytest.fixture(scope="module")
def accepted(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str, dict[str, bytes]]:
    """``fix --accept-safe --write``: the project, the notes and the written files."""
    tmp = tmp_path_factory.mktemp("accept_safe")
    project = _project(tmp)
    done = run_cli(
        ["fix", "refs.bib", "--accept-safe", "--write", *REPLAY], cwd=project, env=isolated_env(tmp / "home")
    )
    assert done.code == 0, done.stderr
    return project, done.stderr, outputs(project / "citeproof-out")


def test_accept_safe_writes_the_safe_fixes_only(
    accepted: tuple[Path, str, dict[str, bytes]],
) -> None:
    project, stderr, written = accepted
    assert (project / "refs.bib").read_bytes() == (verify_bib.GOLDEN_DIR / verify_bib.BIB).read_bytes()
    # the 3 safe DOI fills; the 9 autofix corrections on duplicates and a retracted paper are not
    # safe and need --approve-autofix as well
    assert "3 correction(s) written into 1 corrected copy." in stderr
    assert (
        "3 safe fix(es) written: 0 correction(s), 3 field(s) added from registries (listed in the diff "
        "header and review-required.bib; check them)." in stderr
    )
    assert "9 autofix correction(s) are not included (they are not safe fixes)" in stderr
    corrected = written["refs.corrected.bib"].decode("utf-8")
    wakefield = corrected.split("wakefield1998noauthors", 1)[1].split("\n}", 1)[0]
    assert "pages" not in wakefield  # a retracted paper gets nothing from --accept-safe
    corrected = written["refs.corrected.bib"].decode("utf-8")
    for doi in SAFE_DOIS.values():
        assert corrected.count(f"{{{doi}}}") == 1
    original = (verify_bib.GOLDEN_DIR / verify_bib.BIB).read_bytes()
    assert (
        apply_diff(original, split_diff(written["changes.diff"])["refs.bib"]) == written["refs.corrected.bib"]
    )


def test_accept_safe_lists_every_added_field_in_the_diff_header_and_review_list(
    accepted: tuple[Path, str, dict[str, bytes]],
) -> None:
    _, _, written = accepted
    header = [line for line in written["changes.diff"].decode("utf-8").splitlines() if line.startswith("#")]
    title = header.index("# added fields (from the registry record; check them):")
    listed = header[title + 1 :]
    for key, doi in SAFE_DOIS.items():
        assert any(
            line.startswith(f"#   {key}.doi = {{{doi}}}  (from datacite, evidence ") for line in listed
        )
    review = written["review-required.bib"].decode("utf-8")
    for key, doi in SAFE_DOIS.items():
        block = review.split(f"@comment{{review {key}\n", 1)[1].split("}\n@", 1)[0]
        assert "fill:added" in block and "fill:pending" not in block
        assert f"added field doi = ({doi}) (from datacite, evidence " in block


def test_accept_safe_never_writes_a_rejected_fix(tmp_path: Path) -> None:
    project = _project(tmp_path)
    env = isolated_env(tmp_path / "home")
    first = run_cli(["fix", "refs.bib", *REPLAY], cwd=project, env=env)
    assert first.code == 0, first.stderr
    outcome = fix_run(verify_bib.load_bundle())
    target = next(c for c in outcome.result.corrections if c.safe and c.key == "kingma2014adam")
    conn = open_database(project_store_path(project), PROJECT_STORE_SCHEMA)
    try:
        ProjectStore(conn, clock=SystemClock()).set_approval(target, ApprovalState.REJECTED, note="no")
    finally:
        conn.close()
    done = run_cli(["fix", "refs.bib", "--accept-safe", *REPLAY], cwd=project, env=env)
    assert done.code == 0, done.stderr
    assert "2 safe fix(es) written" in done.stderr
    assert SAFE_DOIS["kingma2014adam"] not in done.stdout.split("\n--- a/", 1)[1]
    assert SAFE_DOIS["he2016arxivform"] in done.stdout


def test_accept_safe_with_approve_autofix_says_which_written_ones_are_not_safe(tmp_path: Path) -> None:
    project = _project(tmp_path)
    done = run_cli(
        ["fix", "refs.bib", "--accept-safe", "--approve-autofix", *REPLAY],
        cwd=project,
        env=isolated_env(tmp_path / "home"),
    )
    assert done.code == 0, done.stderr
    assert "12 correction(s) written into 1 corrected copy." in done.stderr
    assert "3 safe fix(es) written" in done.stderr
    assert "9 of the corrections written are autofix corrections that are not safe fixes" in done.stderr
    assert "autofix correction(s) are not included" not in done.stderr


def test_approve_autofix_alone_leaves_the_safe_fills_out(autofix: tuple[Path, str, bytes]) -> None:
    _, _, diff = autofix
    body = diff.decode("utf-8").split("\n--- a/", 1)[1]
    assert all(doi not in body for doi in SAFE_DOIS.values())
