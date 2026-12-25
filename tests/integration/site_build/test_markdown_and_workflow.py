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
DOCKER_WORKFLOW = ROOT / ".github" / "workflows" / "docker.yml"


def test_headings_get_unique_anchors_and_toc(site: ModuleType) -> None:
    page = site.render_markdown("# Title\n\n## First step\n\n### Sub `code`\n\n## First step\n\nText.\n")
    assert page.title == "Title"
    assert page.toc == (("first-step", "First step"), ("first-step-2", "First step"))
    assert '<h2 id="first-step">' in page.body
    assert '<h2 id="first-step-2">' in page.body
    assert '<h3 id="sub-code">' in page.body


def test_tables_are_wrapped_and_aligned_with_classes(site: ModuleType) -> None:
    page = site.render_markdown("# T\n\n| a | b | c |\n| :-- | --: | :-: |\n| 1 | 2 | 3 |\n")
    # the scrolling wrapper can be reached with the keyboard (WCAG 2.1.1), as a code block can
    assert (
        '<div class="table-wrap" tabindex="0" role="region" aria-label="Scrollable table"><table>'
        in page.body
    )
    code = site.render_markdown("# T\n\n```\nciteproof check refs.bib\n```\n")
    assert '<pre tabindex="0" role="region" aria-label="Code"><code>' in code.body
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


def _workflow(path: Path = WORKFLOW) -> dict[str, Any]:
    data = YAML(typ="safe").load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _triggers(wf: dict[str, Any]) -> Any:
    # PyYAML-style loaders read the "on" key as True
    return wf.get("on", wf.get(True))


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
    assert set(wf["jobs"]) == {"build", "deploy"}  # no IndexNow submission of former addresses


def test_workflow_pins_actions_to_commits() -> None:
    for path in (WORKFLOW, DOCKER_WORKFLOW):
        text = path.read_text(encoding="utf-8")
        uses = re.findall(r"uses:\s*(\S+)(.*)", text)
        assert uses
        for ref, comment in uses:
            name, _, sha = ref.partition("@")
            assert re.fullmatch(r"[0-9a-f]{40}", sha), ref
            assert re.search(r"#\s*v\d", comment), ref
            assert name.split("/")[0] in {"actions", "astral-sh", "docker"}, ref


def test_pages_publishes_only_the_redirect_pages_and_only_by_hand() -> None:
    """GitHub Pages holds the redirect layout for the former address; it is deployed by hand
    only, after a first step has seen the new address serve the website (so the former site
    is never replaced by redirects to pages that do not exist yet). No schedule, no usage
    numbers, no secrets, no counting."""
    wf = _workflow()
    assert set(_triggers(wf)) == {"workflow_dispatch"}
    steps = wf["jobs"]["build"]["steps"]
    first = steps[0]
    assert "https://citeproof.usask.ca" in str(first.get("env", {}))
    assert "sitemap.xml" in first["run"] and "guides.html" in first["run"] and "exit 1" in first["run"]
    by_name = {s.get("name"): s for s in steps}
    build = by_name["Build and check the redirect pages"]
    assert "--layout redirect" in build["run"] and "--check-only" in build["run"]
    assert "--domain citeproof.palashroy.me" in build["run"]
    assert build["env"] == {
        "SITE_GOOGLE_VERIFICATION": "${{ vars.SITE_GOOGLE_VERIFICATION }}",
        "SITE_BING_VERIFICATION": "${{ vars.SITE_BING_VERIFICATION }}",
    }
    text = WORKFLOW.read_text(encoding="utf-8")
    for absent in (
        "secrets.",
        "GOATCOUNTER",
        "SITE_FETCH_USAGE",
        "schedule",
        "indexnow",
        "build_browser_bundle",
    ):
        assert absent not in text, absent
    for step in steps:
        assert "${{" not in step.get("run", ""), step.get("name")
    assert by_name["Check out"]["with"]["persist-credentials"] is False


def test_docker_workflow_builds_the_server_website_into_the_release_image() -> None:
    """The release image carries the website in its server layout: built once by the job
    "site" (browser edition tested in Chrome first, usage numbers read once, no counting and
    no verification codes), handed to the image build as the named context "site", and
    checked in the published image."""
    wf = _workflow(DOCKER_WORKFLOW)
    site_job = wf["jobs"]["site"]
    assert site_job["permissions"] == {"contents": "read"}
    steps = {s.get("name"): s for s in site_job["steps"]}
    assert steps["Check out"]["with"] == {"persist-credentials": False, "fetch-depth": 0}
    tests = steps["Test the browser edition in headless Chrome"]
    assert tests["env"]["CITEPROOF_REQUIRE_BROWSER"] == "1"
    build = steps["Build and check the website (server layout)"]
    assert "--layout server" in build["run"] and "--check-only" in build["run"]
    assert build["env"]["GITHUB_TOKEN"] == "${{ github.token }}"  # noqa: S105
    assert build["env"]["SITE_FETCH_USAGE"] == "1"
    for name in ("GOATCOUNTER_CODE", "GOATCOUNTER_API_TOKEN", "SITE_DOMAIN", "SITE_GOOGLE_VERIFICATION"):
        assert name not in build["env"], name
    for step in site_job["steps"]:
        assert "${{" not in step.get("run", ""), step.get("name")
        assert "secrets." not in str(step), step.get("name")
    publish = wf["jobs"]["publish"]
    assert publish["needs"] == ["test", "site"]
    pushed = next(s for s in publish["steps"] if s.get("name", "").startswith("Build and push"))
    assert pushed["with"]["build-contexts"].strip() == "site=${{ runner.temp }}/site"
    check = next(s for s in publish["steps"] if s.get("name") == "The published image serves the website")
    assert "/opt/citeproof-site/site.json" in check["run"] and "${{" not in check["run"]
    # the Dockerfile's placeholder stage is the one the named context replaces
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM scratch AS site" in dockerfile
    assert "COPY --from=site / /opt/citeproof-site/" in dockerfile
    assert "!docker/site-placeholder/" in (ROOT / ".dockerignore").read_text(encoding="utf-8")


def test_docs_group_pins_the_markdown_library() -> None:
    import tomllib

    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    docs = data["dependency-groups"]["docs"]
    assert docs == ["markdown-it-py==4.3.0"]
    runtime = " ".join(data["project"]["dependencies"])
    assert "markdown-it" not in runtime
