"""API and command line agree: for the same run, the issues and corrections returned by the REST API
equal those of the JSON report the command line writes.

The ``full_check`` golden project is checked twice from the committed snapshot: once by
``citeproof check --replay`` in a fresh interpreter, once through ``POST /projects/{pid}/runs``.
Both runs replay the same evidence, so their ``result_hash`` agrees, and the issue and correction
listings of the API (every page, in API order) equal the ``issues`` and ``corrections`` arrays of
the command line's ``report.json``.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest

from tests.e2e.api_core.helpers import isolated_environment
from tests.e2e.api_review.helpers import API, ReviewWorld, all_pages, open_review_world
from tests.e2e.cli_core.helpers import isolated_env, run_cli
from tests.golden.full_check import scenario as full_check
from tests.integration.report_stage.helpers import copy_project

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.slow]


@pytest.fixture(scope="module")
def cli_report(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    base = tmp_path_factory.mktemp("parity_cli")
    project = copy_project(full_check.PROJECT, base / "project", full_check.PATHS)
    done = run_cli(
        ["check", "--replay", str(full_check.SNAPSHOT), *full_check.PATHS, "--format", "json", "--strict"],
        cwd=project,
        env=isolated_env(base / "home"),
    )
    assert done.code == 0, done.stdout + done.stderr
    report: dict[str, Any] = json.loads((project / "citeproof-out" / "report.json").read_bytes())
    return report


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Iterator[ReviewWorld]:
    base = tmp_path_factory.mktemp("parity_api")
    with isolated_environment(base / "home"):
        w = open_review_world(base)
        try:
            yield w
        finally:
            w.close()


def test_same_result_hash(world: ReviewWorld, cli_report: dict[str, Any]) -> None:
    api_report = world.client.get(f"{API}/runs/{world.paper_run}/manifest").json()
    assert api_report["result_hash"] == cli_report["manifest"]["result_hash"]


def test_issues_equal(world: ReviewWorld, cli_report: dict[str, Any]) -> None:
    api_issues = all_pages(world.client, f"{API}/runs/{world.paper_run}/issues")
    cli_issues = cli_report["result"]["issues"]
    assert cli_issues, "the full_check scenario reports issues"
    assert api_issues == cli_issues


def test_corrections_equal(world: ReviewWorld, cli_report: dict[str, Any]) -> None:
    views = all_pages(world.client, f"{API}/runs/{world.paper_run}/corrections")
    api_corrections = [v["correction"] for v in views]
    cli_corrections = sorted(cli_report["result"]["corrections"], key=lambda c: c["correction_id"])
    assert cli_corrections, "the full_check scenario proposes corrections"
    assert api_corrections == cli_corrections


def test_severity_filtered_issues_equal(world: ReviewWorld, cli_report: dict[str, Any]) -> None:
    severities = sorted({i["severity"] for i in cli_report["result"]["issues"]})
    for severity in severities:
        api = all_pages(world.client, f"{API}/runs/{world.paper_run}/issues", {"severity": severity})
        expected = [i for i in cli_report["result"]["issues"] if i["severity"] == severity]
        assert [json.dumps(i, sort_keys=True) for i in api] == [
            json.dumps(i, sort_keys=True) for i in expected
        ]
