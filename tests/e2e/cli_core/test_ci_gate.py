"""The documented CI invocation (ARCHITECTURE.md section 20) in a subprocess:

``citeproof check refs.bib main.tex --format sarif --fail-on error --baseline
.citeproof/baseline.json`` exits 1 on a new error and on a regression, and 0 otherwise.
The runs are offline, so no registry is contacted.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.e2e.cli_core.helpers import BIB, BROKEN_ENTRY, isolated_env, run_cli, write_project

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

CI = ["check", "refs.bib", "main.tex", "--format", "sarif", "--fail-on", "error"]
BASELINE = ".citeproof/baseline.json"


@pytest.fixture(scope="module")
def project(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, str]]:
    base = tmp_path_factory.mktemp("ci")
    root = write_project(base / "paper")
    env = isolated_env(base / "home")
    first = run_cli([*CI, "--offline", "--write-baseline", BASELINE], cwd=root, env=env)
    # writing the baseline accepts the existing error, so the bootstrap run passes
    assert first.code == 0, first.stdout + first.stderr
    assert "CP-SYN-004" in first.stdout
    assert "Passed: the baseline now accepts this run's findings (1 at or above 'error')" in first.stdout
    assert (root / BASELINE).is_file()
    assert (root / "citeproof-out" / "report.sarif").is_file()
    return root, env


def test_baselined_error_passes(project: tuple[Path, dict[str, str]]) -> None:
    root, env = project
    done = run_cli([*CI, "--baseline", BASELINE, "--offline"], cwd=root, env=env)
    assert done.code == 0, done.stdout + done.stderr
    assert "Passed: no new finding at or above 'error'" in done.stdout
    sarif = json.loads((root / "citeproof-out" / "report.sarif").read_text(encoding="utf-8"))
    states = {r.get("baselineState") for r in sarif["runs"][0]["results"]}
    assert "unchanged" in states and "new" not in states


def test_new_error_fails(project: tuple[Path, dict[str, str]], tmp_path: Path) -> None:
    root, env = project
    bib = root / "refs.bib"
    try:
        bib.write_text(BIB + BROKEN_ENTRY, encoding="utf-8", newline="\n")
        done = run_cli([*CI, "--baseline", BASELINE, "--offline", "--dry-run"], cwd=root, env=env)
    finally:
        bib.write_text(BIB, encoding="utf-8", newline="\n")
    assert done.code == 1, done.stdout + done.stderr
    assert "another2021" in done.stdout


def test_regression_fails(project: tuple[Path, dict[str, str]]) -> None:
    root, env = project
    original = (root / BASELINE).read_bytes()
    doc = json.loads(original)
    # The baseline knew the finding at a lower severity and with another value: the current
    # finding is 'updated' and more severe, which is a regression.
    for entry in doc["results"]:
        if entry["rule_id"] == "CP-SYN-004":
            entry["severity"] = "warning"
            entry["fingerprints"]["citeproofValue/v1"] = "0" * 32
    regressed = root / ".citeproof" / "regressed.json"
    regressed.write_text(json.dumps(doc), encoding="utf-8")
    args = [*CI, "--baseline", ".citeproof/regressed.json", "--offline", "--dry-run"]
    done = run_cli(args, cwd=root, env=env)
    assert done.code == 1, done.stdout + done.stderr
    assert "more severe than in the baseline" in done.stdout
    # an 'updated' finding is not new: without the regression check the gate passes
    off = run_cli([*args, "--set", "ci.fail_on_regression=false"], cwd=root, env=env)
    assert off.code == 0, off.stdout + off.stderr
