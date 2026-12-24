"""Layout of the project, upload and administration pages: one primary action per page, empty
states that name the next step, the folded None line, page headers and no external requests."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from pydantic import SecretStr

from citeproof.adapters.templates import template_environment
from citeproof.api.app import ApiSettings
from citeproof.report.html_report import FILTERS
from tests.e2e.web_core.helpers import BIB_BYTES, page, run_id_of, start_check, web_world

#: A primary action is a submit button or a button link with the ``primary`` class.
_PRIMARY = re.compile(r'<button[^>]*\bclass="primary"|<a class="button primary"')
#: Anything that would make the browser fetch from another host.
_EXTERNAL_FETCH = re.compile(
    r'<(?:script|img|iframe|source|video|audio)\b[^>]*\bsrc="(?:https?:)?//'
    r'|<link\b[^>]*\bhref="(?:https?:)?//'
    r'|url\(\s*["\']?(?:https?:)?//'
    r"|@import",
    re.IGNORECASE,
)


def primaries(html: str) -> int:
    return len(_PRIMARY.findall(html))


def render(source: str, **context: Any) -> str:
    env = template_environment()
    env.filters.update(FILTERS)
    return env.from_string('{% import "_macros/ui.html.j2" as ui %}' + source).render(**context)


def test_empty_next_links_the_next_step() -> None:
    html = render('{{ ui.empty_next("No runs yet.", "Start the first check", "#again-title") }}')
    assert (
        html
        == '<p class="empty">No runs yet. <a class="empty-next" href="#again-title">Start the first check</a></p>'
    )
    # without a target it is a plain empty state
    assert render('{{ ui.empty_next("No runs yet.") }}') == '<p class="empty">No runs yet.</p>'


def test_start_page_empty_state_points_to_the_paste_box(tmp_path: Path) -> None:
    with web_world(tmp_path) as world:
        text, _ = page(world.client, "/")
        assert 'class="page-grid single"' in text
        assert "No projects yet. Start a check to create one." in text
        assert 'href="#new-pasted">Paste a reference list</a>' in text
        assert 'id="new-pasted"' in text
        assert 'id="new-files"' in text
        # the New check section is the one place to act: one primary button
        assert 'class="section new-check"' in text
        assert primaries(text) == 1


def test_project_without_inputs_makes_adding_files_the_primary_action(tmp_path: Path) -> None:
    with web_world(tmp_path) as world:
        info = world.services.projects.create_project("empty")
        text, _ = page(world.client, f"/projects/{info.project_id}")
        assert "0 input files, 0 runs." in text
        assert "No runs yet. Add the paper&#39;s files or a reference list first." in text
        assert 'href="#add-title">Add to the project</a>' in text
        assert 'href="#add-title">Add the paper&#39;s files</a>' in text
        # files already in the folder are not inputs until added or checked once
        assert "Files already in the project folder are not picked up by themselves" in text
        assert "(citeproof check FOLDER)" in text
        assert '<h3 id="add-title">Add to the project</h3>' in text
        # Start check is disabled and is not the primary action; Add files is
        assert re.search(
            r'<button type="submit" disabled aria-describedby="again-needs-files">Start check</button>', text
        )
        assert '<button type="submit" class="primary">Add to project</button>' in text
        assert primaries(text) == 1
        assert 'class="section new-check"' not in text


def test_project_with_a_run_makes_running_again_the_primary_action(tmp_path: Path) -> None:
    with web_world(tmp_path) as world:
        rid = run_id_of(start_check(world.client, [("refs.bib", BIB_BYTES)], offline="1"))
        world.services.worker.wait(rid, timeout_s=600)
        pid = world.services.runs.status(rid).project_id
        text, _ = page(world.client, f"/projects/{pid}")
        assert '<div class="page-title">' in text
        assert "1 input file, 1 run. Latest: " in text and f'href="/runs/{rid}">Run 1</a>, finished.' in text
        assert 'class="section new-check" aria-labelledby="again-title"' in text
        assert (
            '<button type="submit" class="primary" data-busy-text="Starting the check...">Start check</button>'
            in text
        )
        assert '<button type="submit">Add to project</button>' in text
        assert primaries(text) == 1
        # the suppressions page: one primary action (taking a baseline is secondary)
        text, _ = page(world.client, f"/projects/{pid}/suppressions")
        assert "No findings are suppressed in this project." in text
        assert 'href="#add-title">Suppress a finding</a>' in text
        assert primaries(text) == 1
        assert '<button type="submit">Take baseline</button>' in text
        # a comparison with nothing new folds the empty groups into one None line
        text, _ = page(world.client, f"/projects/{pid}/suppressions?run={rid}&baseline={rid}")
        assert re.search(r'<p class="none-line" data-none-count="\d"><strong>None:</strong> ', text)
        assert '<p class="muted">No ' not in text


def test_rules_empty_search_offers_to_show_all(tmp_path: Path) -> None:
    with web_world(tmp_path) as world:
        text, _ = page(world.client, "/rules?q=zzzz-no-such-rule")
        assert "No rule matches the search." in text
        assert 'href="/rules">Show all rules</a>' in text
        assert primaries(text) == 0


def test_snapshots_and_settings_have_one_primary_action(tmp_path: Path) -> None:
    with web_world(tmp_path) as world:
        text, _ = page(world.client, "/snapshots")
        assert primaries(text) <= 1
        if "No snapshots yet." in text:
            assert 'href="#import-title">Import a snapshot</a>' in text
        text, _ = page(world.client, "/settings")
        assert primaries(text) == 1
        assert '<caption class="visually-hidden">Identifier types that may be sent' in text


def test_error_page_offers_a_way_back(tmp_path: Path) -> None:
    with web_world(tmp_path) as world:
        text, _ = page(world.client, "/no-such-page", status=404)
        assert '<div class="page-title">' in text
        assert '<a class="button" href="/">Go to the projects</a>' in text


def test_login_page_has_a_header_and_one_primary_action(tmp_path: Path) -> None:
    settings = ApiSettings(workspace=tmp_path / "workspace", token=SecretStr("s3cret-token"))
    with web_world(tmp_path, settings=settings) as world:
        text, _ = page(world.client, "/login")
        assert '<div class="page-title">' in text and "<h1>Sign in</h1>" in text
        assert primaries(text) == 1


def test_pages_make_no_external_requests(tmp_path: Path) -> None:
    with web_world(tmp_path) as world:
        rid = run_id_of(start_check(world.client, [("refs.bib", BIB_BYTES)], offline="1"))
        world.services.worker.wait(rid, timeout_s=600)
        pid = world.services.runs.status(rid).project_id
        paths = [
            "/",
            f"/projects/{pid}",
            f"/projects/{pid}/suppressions",
            "/rules",
            "/rules/CP-SYN-004",
            "/settings",
            "/snapshots",
            f"/runs/{rid}/stats",
            f"/runs/{rid}/style",
            f"/runs/{rid}/diagnostics",
            "/about",
        ]
        for path in paths:
            text, _ = page(world.client, path)
            assert _EXTERNAL_FETCH.search(text) is None, path
            # the fonts and styles come from this server
            assert '<link rel="stylesheet" href="/static/css/fonts.css">' in text, path
