"""``citeproof baseline create | show | compare`` and ``citeproof suppress add | list | remove``."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from citeproof.adapters.storage.evidence_store import EvidenceStore
from citeproof.adapters.storage.project_store import ProjectStore
from citeproof.adapters.storage.sqlite import (
    PROJECT_STORE_SCHEMA,
    USER_STORE_SCHEMA,
    open_database,
    project_store_path,
)
from citeproof.pipeline.admin import read_baseline, read_suppressions
from tests.e2e.cli_admin.helpers import AS_OF, checked_project, invoke, isolated_env, write_project
from tests.e2e.cli_core.helpers import BROKEN_ENTRY

pytestmark = pytest.mark.e2e

CHECK = ["--offline", "--as-of", AS_OF]


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return isolated_env(tmp_path / "home")


# ----------------------------------------------------------------------------- baseline
def test_baseline_create_show_compare(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = write_project(tmp_path / "p")
    monkeypatch.chdir(project)
    created = invoke(["baseline", "create", "refs.bib", "main.tex", *CHECK], env)
    assert created.exit_code == 0, created.output
    path = project / ".citeproof" / "baseline.json"
    assert path.is_file()
    assert "Baseline written to" in created.stdout and "--baseline .citeproof/baseline.json" in created.stdout
    assert not (project / "citeproof-out").exists()  # no report files unless --format asks for them
    baseline = read_baseline(path.read_bytes())
    assert any(e.rule_id == "CP-SYN-004" and e.key == "broken2019" for e in baseline.entries)
    # canonical: creating it again gives the same bytes
    first = path.read_bytes()
    assert invoke(["baseline", "create", "refs.bib", "main.tex", *CHECK], env).exit_code == 0
    assert path.read_bytes() == first
    # mirrored into the project state, and the run's snapshot is pinned
    conn = open_database(project_store_path(project), PROJECT_STORE_SCHEMA)
    try:
        stored = ProjectStore(conn).active_baseline()
        assert stored is not None and stored.data == first
        snapshots = ProjectStore(conn).baseline_snapshot_ids()
    finally:
        conn.close()
    user = open_database(tmp_path / "home" / "cache" / "citeproof" / "store.sqlite", USER_STORE_SCHEMA)
    try:
        assert snapshots and all(EvidenceStore(user).is_pinned(s) for s in snapshots)
    finally:
        user.close()

    shown = invoke(["baseline", "show"], env)
    assert shown.exit_code == 0, shown.output
    assert f"{len(baseline.entries)} accepted findings" in shown.stdout
    assert "CP-SYN-004" in shown.stdout
    verbose = invoke(["baseline", "show", "--verbose"], env)
    assert "broken2019" in verbose.stdout

    same = invoke(["baseline", "compare", "refs.bib", "main.tex", *CHECK], env)
    assert same.exit_code == 0, same.output
    assert "Passed" in same.stdout
    assert re.search(rf"unchanged\s+{len(baseline.entries)}\n", same.stdout)
    assert re.search(r"new\s+0\n", same.stdout)

    with (project / "refs.bib").open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(BROKEN_ENTRY)
    worse = invoke(["baseline", "compare", "refs.bib", "main.tex", *CHECK], env)
    assert worse.exit_code == 1, worse.output
    assert "New findings" in worse.stdout and "another2021" in worse.stdout
    assert "Failed: 1 new finding at or above 'error'" in worse.stdout
    # the same with check --baseline (the CI form)
    ci = invoke(
        [
            "check",
            "refs.bib",
            "main.tex",
            *CHECK,
            "--fail-on",
            "error",
            "--baseline",
            ".citeproof/baseline.json",
        ],
        env,
    )
    assert ci.exit_code == 1
    lenient = invoke(["baseline", "compare", "refs.bib", "main.tex", *CHECK, "--fail-on", "off"], env)
    assert lenient.exit_code == 0


def test_baseline_errors_say_what_to_do(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = write_project(tmp_path / "p")
    monkeypatch.chdir(project)
    missing = invoke(["baseline", "show"], env)
    assert missing.exit_code == 3 and "citeproof baseline create" in missing.stderr
    no_file = invoke(["baseline", "compare", "refs.bib", *CHECK], env)
    assert no_file.exit_code == 3 and "citeproof baseline create" in no_file.stderr
    dry = invoke(["baseline", "create", "refs.bib", *CHECK, "--dry-run"], env)
    assert dry.exit_code == 2 and "--dry-run" in dry.stderr
    (project / "broken.json").write_text("{not json", encoding="utf-8")
    bad = invoke(["baseline", "show", "broken.json"], env)
    assert bad.exit_code == 2 and "not valid JSON" in bad.stderr


def test_baseline_create_to_a_named_file_with_reports(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = write_project(tmp_path / "p")
    monkeypatch.chdir(project)
    result = invoke(["baseline", "create", ".", *CHECK, "--file", "ci/base.json", "--format", "json"], env)
    assert result.exit_code == 0, result.output
    assert (project / "ci" / "base.json").is_file()
    assert (project / "citeproof-out" / "report.json").is_file()
    shown = invoke(["baseline", "show", "ci/base.json"], env)
    assert shown.exit_code == 0 and "ci/base.json" in shown.stdout.replace("\\", "/")


# ----------------------------------------------------------------------------- suppress
def _issue(project: Path, rule: str, key: str) -> dict[str, object]:
    report = json.loads((project / "citeproof-out" / "report.json").read_text(encoding="utf-8"))
    for issue in report["result"]["issues"]:
        if issue["rule_id"] == rule and issue.get("key") == key:
            return dict(issue)
    raise AssertionError(f"no {rule} issue for {key}")


def _suppressed(project: Path, rule: str, key: str) -> bool:
    issue = _issue(project, rule, key)
    return any(s["status"] == "accepted" for s in issue.get("suppressions") or [])  # type: ignore[union-attr]


def test_suppress_needs_a_justification(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = checked_project(tmp_path / "p", env, extra=["--format", "json"])
    monkeypatch.chdir(project)
    result = invoke(["suppress", "add", "CP-SYN-004", "broken2019"], env)
    assert result.exit_code == 2
    assert "justification is required" in result.stderr
    blank = invoke(["suppress", "add", "CP-SYN-004", "broken2019", "--justification", "   "], env)
    assert blank.exit_code == 2
    bad_rule = invoke(["suppress", "add", "syn4", "broken2019", "-j", "x"], env)
    assert bad_rule.exit_code == 2 and "not a rule id" in bad_rule.stderr
    bad_date = invoke(["suppress", "add", "CP-SYN-004", "broken2019", "-j", "x", "--expires", "soon"], env)
    assert bad_date.exit_code == 2 and "2027-06-30" in bad_date.stderr


def test_suppress_by_key_in_the_project_state(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = checked_project(tmp_path / "p", env, extra=["--format", "json"])
    monkeypatch.chdir(project)
    assert not _suppressed(project, "CP-SYN-004", "broken2019")
    added = invoke(
        ["suppress", "add", "CP-SYN-004", "broken2019", "-j", "Preprint without a journal yet"], env
    )
    assert added.exit_code == 0, added.output
    identity = str(_issue(project, "CP-SYN-004", "broken2019")["fingerprints"]["citeproofIdentity/v1"])  # type: ignore[index]
    assert identity[:12] in added.stdout
    assert "rules.suppressions_file" in added.stderr  # how to share it with CI
    listing = invoke(["suppress", "list"], env)
    assert "Preprint without a journal yet" in listing.stdout and identity[:12] in listing.stdout
    run = invoke(["check", "refs.bib", "main.tex", *CHECK, "--format", "json", "--fail-on", "error"], env)
    assert run.exit_code == 0, run.output  # the only error is suppressed now
    assert _suppressed(project, "CP-SYN-004", "broken2019")
    removed = invoke(["suppress", "remove", "CP-SYN-004", identity[:10]], env)
    assert removed.exit_code == 0, removed.output
    assert "No suppressions" in invoke(["suppress", "list"], env).stdout
    again = invoke(["suppress", "remove", "CP-SYN-004", identity], env)
    assert again.exit_code == 2 and "citeproof suppress list" in again.stderr


def test_suppress_into_the_suppression_file(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = checked_project(tmp_path / "p", env, extra=["--format", "json"])
    (project / "citeproof.toml").write_text(
        '[rules]\nsuppressions_file = ".citeproof/suppressions.yaml"\n', encoding="utf-8"
    )
    monkeypatch.chdir(project)
    identity = str(_issue(project, "CP-SYN-004", "broken2019")["fingerprints"]["citeproofIdentity/v1"])  # type: ignore[index]
    added = invoke(
        [
            "suppress",
            "add",
            "CP-SYN-004",
            identity,
            "-j",
            "Accepted",
            "--expires",
            "2027-06-30",
            "--author",
            "PR",
        ],
        env,
    )
    assert added.exit_code == 0, added.output
    file = project / ".citeproof" / "suppressions.yaml"
    records = read_suppressions(file.read_text(encoding="utf-8"))
    assert [(r.rule_id, r.identity, r.expires, r.author) for r in records] == [
        ("CP-SYN-004", identity, "2027-06-30", "PR")
    ]
    # adding the same finding again replaces the record instead of duplicating it
    assert (
        invoke(
            ["suppress", "add", "CP-SYN-004", identity, "-j", "Still accepted", "--expires", "2027-06-30"],
            env,
        ).exit_code
        == 0
    )
    records = read_suppressions(file.read_text(encoding="utf-8"))
    assert len(records) == 1 and records[0].justification == "Still accepted"
    run = invoke(
        ["check", "refs.bib", "main.tex", *CHECK, "--format", "json", "--dry-run", "--fail-on", "off"], env
    )
    assert run.exit_code == 0
    # expired on the run's date: not applied
    late = invoke(["suppress", "list", "--as-of", "2030-01-01"], env)
    assert late.exit_code == 0 and "accepted (expired)" in late.stdout
    dry = invoke(["suppress", "remove", "CP-SYN-004", "broken2019", "--dry-run"], env)
    assert dry.exit_code == 0 and "Would remove" in dry.stdout
    assert len(read_suppressions(file.read_text(encoding="utf-8"))) == 1
    removed = invoke(["suppress", "remove", "CP-SYN-004", "broken2019"], env)
    assert removed.exit_code == 0, removed.output
    assert read_suppressions(file.read_text(encoding="utf-8")) == ()


def test_suppress_key_lookup_needs_a_run(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = write_project(tmp_path / "p")
    monkeypatch.chdir(project)
    result = invoke(["suppress", "add", "CP-SYN-004", "broken2019", "-j", "x"], env)
    assert result.exit_code == 2
    assert "citeproof check" in result.stderr
    dry = invoke(["suppress", "add", "CP-SYN-004", "0" * 32, "-j", "x", "--dry-run"], env)
    assert dry.exit_code == 0 and "Would add" in dry.stdout
    assert not (project / ".citeproof").exists()
