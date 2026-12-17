"""``citeproof stats`` and ``citeproof metrics list | show``: metric values for both populations,
deterministic JSON, and the metric catalogue."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from citeproof.cli.app import build_app
from citeproof.cli.stats import format_value
from citeproof.model.metrics import MetricValue
from citeproof.pipeline.stages.stats import load_metric_definitions
from tests.e2e.cli_core.helpers import BIB, TEX, isolated_env, run_cli, write_project

pytestmark = pytest.mark.e2e

AS_OF = "2026-12-11"
#: The project with one duplicate entry: the two populations differ.
DUP = """
@article{good2020copy,
  author = {Jane Doe and John Roe},
  title = {A Study of Things},
  journal = {Journal of Studies},
  year = {2020},
  volume = {3},
  pages = {1--10},
  doi = {10.1234/abcd.2020.1}
}
"""


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return isolated_env(tmp_path / "home")


def invoke(args: list[str], env: dict[str, str]) -> Result:
    return CliRunner().invoke(build_app(), args, env=env)


def _project(root: Path) -> Path:
    return write_project(
        root, bib=BIB + DUP, tex=TEX.replace(r"\cite{broken2019}", r"\cite{broken2019,good2020copy}")
    )


def test_stats_prints_both_populations(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path / "p")
    monkeypatch.chdir(project)
    result = invoke(["stats", ".", "--offline", "--as-of", AS_OF], env)
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert lines[0].startswith("Statistics  3 references, as of 2026-12-11, offline")
    header = next(line for line in lines if line.startswith("METRIC"))
    assert header.split() == ["METRIC", "ENTRIES", "PUBLICATIONS"]
    rows = {
        line.split()[0]: line
        for line in lines
        if line and line.split()[0] in {d.key for d in load_metric_definitions()}
    }
    # every metric with a value is listed
    assert {
        "bibliography_size",
        "unique_publications",
        "doi_coverage",
        "year_distribution",
        "duplicate_groups",
    } <= set(rows)
    assert rows["bibliography_size"].split()[1] == "3"
    assert rows["unique_publications"].split()[-1] == "2"  # the duplicate pair is one publication
    assert "2019: 1" in rows["year_distribution"]
    assert "66.7% (2 of 3)" in rows["doi_coverage"]  # entries: two of three carry a DOI
    assert "50.0% (1 of 2)" in rows["doi_coverage"]  # publications: one of two
    assert "Ratios are exact" in result.stdout
    assert not (project / "citeproof-out").exists()  # no report files unless --format asks


def test_stats_json_is_canonical_and_deterministic(tmp_path: Path, env: dict[str, str]) -> None:
    project = _project(tmp_path / "p")
    args = ["stats", "refs.bib", "main.tex", "--offline", "--as-of", AS_OF, "--json"]
    first = run_cli(args, cwd=project, env=env)
    second = run_cli(args, cwd=project, env=env)
    assert first.code == 0, first.stderr
    assert first.stdout == second.stdout
    values = [MetricValue.model_validate(v) for v in json.loads(first.stdout)]
    keys = [(v.key, v.population.value, v.stratum) for v in values]
    assert keys == sorted(keys)
    assert {v.population.value for v in values} == {"original_entries", "unique_publications"}
    # the values equal those of the full check report
    check = run_cli(
        [
            "check",
            "refs.bib",
            "main.tex",
            "--offline",
            "--as-of",
            AS_OF,
            "--format",
            "json",
            "--fail-on",
            "off",
        ],
        cwd=project,
        env=env,
    )
    assert check.code == 0, check.stderr
    report = json.loads((project / "citeproof-out" / "report.json").read_text(encoding="utf-8"))
    assert [MetricValue.model_validate(m) for m in report["result"]["metrics"]] == values


def test_stats_metric_population_and_strata(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(_project(tmp_path / "p"))
    result = invoke(
        [
            "stats",
            ".",
            "--offline",
            "--as-of",
            AS_OF,
            "--metric",
            "field_completeness",
            "--population",
            "entries",
        ],
        env,
    )
    assert result.exit_code == 0, result.output
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    header = next(line for line in lines if line.startswith("METRIC"))
    assert header.split() == ["METRIC", "ENTRIES"]
    assert any(line.startswith("field_completeness") for line in lines)
    assert any(line.startswith("  article/") for line in lines)  # strata of the one metric asked for
    as_json = invoke(
        ["stats", ".", "--offline", "--as-of", AS_OF, "--metric", "year_distribution", "--json"], env
    )
    values = json.loads(as_json.stdout)
    assert {v["key"] for v in values} == {"year_distribution"}


def test_stats_usage_errors(tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(_project(tmp_path / "p"))
    unknown = invoke(["stats", ".", "--offline", "--metric", "verified"], env)
    assert unknown.exit_code == 2
    assert "verified_ratio" in unknown.stderr and "citeproof metrics list" in unknown.stderr
    bad = invoke(["stats", ".", "--offline", "--population", "everyone"], env)
    assert bad.exit_code == 2 and "entries, publications or both" in bad.stderr
    missing = invoke(["stats", "nope.bib", "--offline"], env)
    assert missing.exit_code == 3


def test_stats_writes_reports_when_asked(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path / "p")
    monkeypatch.chdir(project)
    result = invoke(["stats", ".", "--offline", "--as-of", AS_OF, "--format", "json,csv"], env)
    assert result.exit_code == 0, result.output
    assert (project / "citeproof-out" / "report.json").is_file()
    report = json.loads((project / "citeproof-out" / "report.json").read_text(encoding="utf-8"))
    assert report["manifest"]["command"] == "stats" and report["result"]["metrics"]


def test_format_value() -> None:
    ratio = MetricValue(
        key="r",
        version="1.0.0",
        kind="ratio",
        population="original_entries",
        numerator=1,
        denominator=3,
        value="0.333333",
    )
    assert format_value(ratio) == "33.3% (1 of 3)"
    none = MetricValue(
        key="r",
        version="1.0.0",
        kind="ratio",
        population="original_entries",
        numerator=0,
        denominator=0,
        excluded_unknown=2,
    )
    assert format_value(none) == "n/a (none applicable, 2 unknown)"
    count = MetricValue(
        key="c", version="1.0.0", kind="count", population="original_entries", numerator=4, value="4"
    )
    assert format_value(count) == "4"
    dist = MetricValue(
        key="d",
        version="1.0.0",
        kind="distribution",
        population="original_entries",
        numerator=8,
        breakdown={"a": 1, "b": 3, "c": 1, "d": 1, "e": 2},
    )
    assert format_value(dist) == "b: 3, e: 2, a: 1, c: 1 (+1 more)"
    assert format_value(dist, full=True) == "b: 3, e: 2, a: 1, c: 1, d: 1"


# ----------------------------------------------------------------------------- metrics
def test_metrics_list_matches_the_definitions(env: dict[str, str]) -> None:
    result = invoke(["metrics", "list"], env)
    assert result.exit_code == 0, result.output
    keys = [line.split()[0] for line in result.stdout.splitlines()[1:-1]]
    assert keys == [d.key for d in load_metric_definitions()]
    assert len(keys) == 23
    as_json = invoke(["metrics", "list", "--json"], env)
    assert [d["key"] for d in json.loads(as_json.stdout)] == keys


def test_metrics_show(env: dict[str, str]) -> None:
    result = invoke(["metrics", "show", "verified_ratio"], env)
    assert result.exit_code == 0, result.output
    text = result.stdout
    assert text.startswith("verified_ratio  Verified share")
    for label in ("Definition", "Numerator A", "Denominator B", "Applies to", "Missing data", "Populations"):
        assert label in text
    assert "not a fabrication rate" in " ".join(text.split())
    data = json.loads(invoke(["metrics", "show", "year_distribution", "--json"], env).stdout)
    assert data["key"] == "year_distribution" and data["kind"] == "distribution"
    unknown = invoke(["metrics", "show", "nothing"], env)
    assert unknown.exit_code == 2 and "citeproof metrics list" in unknown.stderr
