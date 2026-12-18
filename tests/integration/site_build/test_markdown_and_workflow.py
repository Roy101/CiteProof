"""Markdown rendering details and the Pages deployment workflow."""

from __future__ import annotations

import re
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from ruamel.yaml import YAML

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = ROOT / ".github" / "workflows" / "pages.yml"


def test_headings_get_unique_anchors_and_toc(site: ModuleType) -> None:
    page = site.render_markdown("# Title\n\n## First step\n\n### Sub `code`\n\n## First step\n\nText.\n")
    assert page.title == "Title"
    assert page.toc == (("first-step", "First step"), ("first-step-2", "First step"))
    assert '<h2 id="first-step">' in page.body
    assert '<h2 id="first-step-2">' in page.body
    assert '<h3 id="sub-code">' in page.body


def test_tables_are_wrapped_and_aligned_with_classes(site: ModuleType) -> None:
    page = site.render_markdown("# T\n\n| a | b | c |\n| :-- | --: | :-: |\n| 1 | 2 | 3 |\n")
    assert '<div class="table-wrap"><table>' in page.body
    assert 'class="num"' in page.body
    assert 'class="center"' in page.body
    assert "style=" not in page.body


def test_markdown_page_needs_a_title(site: ModuleType) -> None:
    with pytest.raises(site.SiteError):
        site.render_markdown("## Only a section\n")


@pytest.mark.parametrize(
    ("text", "slug"),
    [("Why is it so?", "why-is-it-so"), ("  A  B  ", "a-b"), ("???", "section"), ("pipx/uv", "pipxuv")],
)
def test_slugify(site: ModuleType, text: str, slug: str) -> None:
    assert site.slugify(text) == slug


def _workflow() -> dict[str, Any]:
    data = YAML(typ="safe").load(WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def test_workflow_parses_and_has_least_privilege() -> None:
    wf = _workflow()
    assert wf["permissions"] == {"contents": "read"}
    build = wf["jobs"]["build"]
    deploy = wf["jobs"]["deploy"]
    assert build["permissions"] == {"contents": "read"}
    assert deploy["permissions"] == {"pages": "write", "id-token": "write"}
    assert deploy["needs"] == "build"
    assert deploy["environment"]["name"] == "github-pages"
    assert wf["concurrency"]["cancel-in-progress"] is False


def test_workflow_pins_actions_to_commits() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    uses = re.findall(r"uses:\s*(\S+)(.*)", text)
    assert uses
    for ref, comment in uses:
        name, _, sha = ref.partition("@")
        assert re.fullmatch(r"[0-9a-f]{40}", sha), ref
        assert re.search(r"#\s*v\d", comment), ref
        assert name.split("/")[0] in {"actions", "astral-sh"}, ref


def test_workflow_passes_settings_through_the_environment() -> None:
    """Untrusted values reach the shell as environment variables, never interpolated."""
    wf = _workflow()
    steps = {s.get("name"): s for s in wf["jobs"]["build"]["steps"]}
    build = steps["Build and check the site"]
    assert build["env"]["SITE_DOMAIN"] == "${{ vars.SITE_DOMAIN }}"
    for step in wf["jobs"]["build"]["steps"]:
        assert "${{" not in step.get("run", ""), step.get("name")
    assert "scripts/build_site.py" in build["run"]
    assert "--check-only" in build["run"]
    checkout = steps["Check out"]
    assert checkout["with"]["persist-credentials"] is False


def test_docs_group_pins_the_markdown_library() -> None:
    import tomllib

    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    docs = data["dependency-groups"]["docs"]
    assert docs == ["markdown-it-py==4.3.0"]
    runtime = " ".join(data["project"]["dependencies"])
    assert "markdown-it" not in runtime


def test_workflow_refreshes_usage_daily_and_keeps_tokens_in_the_environment() -> None:
    wf = _workflow()
    # PyYAML-style loaders read the "on" key as True
    triggers = wf.get("on", wf.get(True))
    assert isinstance(triggers, dict)
    assert [s["cron"] for s in triggers["schedule"]] == ["17 3 * * *"]
    steps = {s.get("name"): s for s in wf["jobs"]["build"]["steps"]}
    env = steps["Build and check the site"]["env"]
    assert env["GOATCOUNTER_CODE"] == "${{ vars.GOATCOUNTER_CODE }}"
    assert env["GOATCOUNTER_API_TOKEN"] == "${{ secrets.GOATCOUNTER_API_TOKEN }}"  # noqa: S105
    assert env["GITHUB_TOKEN"] == "${{ github.token }}"  # noqa: S105
    assert env["SITE_GOOGLE_VERIFICATION"] == "${{ vars.SITE_GOOGLE_VERIFICATION }}"
    assert env["SITE_BING_VERIFICATION"] == "${{ vars.SITE_BING_VERIFICATION }}"
    assert env["SITE_FETCH_USAGE"] == "1"
    # secrets reach only the step that needs them
    for name, step in steps.items():
        if name != "Build and check the site":
            assert "secrets." not in str(step), name


def test_workflow_dates_pages_from_the_full_history() -> None:
    steps = {s.get("name"): s for s in _workflow()["jobs"]["build"]["steps"]}
    assert steps["Check out"]["with"]["fetch-depth"] == 0


def test_indexnow_job_runs_after_a_deploy_and_never_fails_it() -> None:
    wf = _workflow()
    job = wf["jobs"]["indexnow"]
    assert job["needs"] == "deploy"
    assert job["permissions"] == {}
    assert job["continue-on-error"] is True
    assert "refs/heads/main" in job["if"] and "schedule" in job["if"]
    assert job["env"]["SITE_DOMAIN"] == "${{ vars.SITE_DOMAIN }}"
    (step,) = job["steps"]
    run = step["run"]
    assert "${{" not in run
    assert "https://api.indexnow.org/indexnow" in run
    assert "sitemap.xml" in run and '"keyLocation"' in run
    # every way out of the script ends the step successfully
    assert "exit 1" not in run and "|| true" in run
    assert "uses" not in step
