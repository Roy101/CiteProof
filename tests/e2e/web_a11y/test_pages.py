"""The accessibility audit over every page the web UI serves, in the states a user meets.

One app holds four finished runs: ``paper`` (a strict replay of the full check: PDF, LaTeX and
BibTeX with style rendering and statistics), ``dedupe`` (planted duplicates), ``refs`` (an online
check answered by recorded registry exchanges, so it has evidence and corrections) and ``new``
(a check started through the New check form, as a first-time user does). The ``dedupe`` project
also gets a suppression, a baseline and a second run, so the populated states of those pages are
audited too. Every HTML GET route of the web modules must be reached by at least one audited
page; a new page fails ``test_every_web_page_is_audited`` until it is listed here.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import SecretStr

from citeproof.api.app import ApiSettings
from citeproof.branding import TAGLINE_LINKS
from citeproof.model.enums import RunMode
from citeproof.pipeline.service_impl import RunStatus
from citeproof.web import views, views_more, views_review
from tests.e2e.api_review.helpers import DEDUPE_BODY, start_run
from tests.e2e.web_a11y.audit import audit_page
from tests.e2e.web_core.helpers import BIB_BYTES, csrf_of, run_id_of, start_check, web_world
from tests.e2e.web_more.helpers import form_values, post_form, replace
from tests.e2e.web_review.helpers import Worlds, open_worlds

UNCITED = "CP-COV-002"

#: Pages of one run: name -> path below ``/runs/{rid}``.
RUN_PAGES: dict[str, str] = {
    "overview": "",
    "references": "/references",
    "reference-detail": "/references/{record}",
    "issues": "/issues",
    "issues-empty-filter": "/issues?q=no-such-finding-anywhere",
    "duplicates": "/duplicates",
    "corrections": "/corrections",
    "accept-safe": "/corrections/accept-safe",
    "citations": "/citations",
    "style": "/style",
    "statistics": "/stats",
    "diagnostics": "/diagnostics",
}
RUNS = ("paper", "dedupe", "refs", "new")

#: Pages that do not belong to one run: name -> path (placeholders filled from the site).
OTHER_PAGES: dict[str, str] = {
    "projects-and-new-check": "/",
    "project-paper": "/projects/{paper}",
    "project-dedupe": "/projects/{dedupe}",
    "project-new": "/projects/{new_project}",
    "evidence": "/evidence/{evidence}?run={refs_run}",
    "rules": "/rules",
    "rules-for-project": "/rules?project={dedupe}",
    "rules-filtered-empty": "/rules?q=no-such-rule-anywhere",
    "rule-detail": "/rules/" + UNCITED,
    "rule-detail-for-project": "/rules/" + UNCITED + "?project={dedupe}",
    "rules-saved-notice": "/rules?project={dedupe}&done=rule-config",
    "suppressions-empty": "/projects/{paper}/suppressions",
    "suppressions-with-entries": "/projects/{dedupe}/suppressions",
    "suppressions-prefilled": "/projects/{paper}/suppressions?rule_id=" + UNCITED + "&key=x",
    "snapshots": "/snapshots",
    "snapshots-imported-notice": "/snapshots?done=snapshot-imported",
    "settings": "/settings",
    "settings-saved-notice": "/settings?done=settings-saved",
    "dedupe-second-run": "/runs/{dedupe_run2}",
    "dedupe-second-run-issues": "/runs/{dedupe_run2}/issues",
    "not-found-run": "/runs/no-such-run-1",
    "not-found-rule": "/rules/CP-XYZ-999",
    "not-found-project": "/projects/no-such-project",
    "about": "/about",
}


@dataclass
class Site:
    worlds: Worlds
    ids: dict[str, str] = field(default_factory=dict)

    @property
    def client(self) -> TestClient:
        return self.worlds.client

    def run_id(self, which: str) -> str:
        return self.ids[f"{which}_run"]


def html_of(client: TestClient, path: str) -> str:
    response = client.get(path, follow_redirects=False)
    assert response.status_code in (200, 400, 404), (path, response.status_code)
    assert response.headers["content-type"].startswith("text/html"), path
    return str(response.text)


def assert_passes(path: str, html: str) -> None:
    problems = audit_page(html)
    assert problems == [], f"{path}:\n  " + "\n  ".join(problems)


def _first(pattern: str, text: str) -> str:
    match = re.search(pattern, text)
    assert match is not None, pattern
    return match.group(1)


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Site]:
    with open_worlds(tmp_path_factory.mktemp("web-a11y")) as worlds:
        review = worlds.review
        client = worlds.client
        s = Site(worlds)
        s.ids.update(
            paper=review.paper,
            dedupe=review.dedupe,
            paper_run=review.paper_run,
            dedupe_run=review.dedupe_run,
            refs_run=worlds.refs_run,
        )
        # the New check flow: the form on the projects page, offline, one .bib file
        new_run = run_id_of(start_check(client, [("library.bib", BIB_BYTES)], offline="1"))
        review.api.services.worker.wait(new_run, timeout_s=600)
        s.ids["new_run"] = new_run
        s.ids["new_project"] = review.api.services.runs.status(new_run).project_id
        # a suppression and a baseline on the dedupe project, then a second run
        dedupe = review.dedupe
        report = worlds.report(review.dedupe_run)
        key = sorted(i.key for i in report.result.issues if i.rule_id == UNCITED and i.key)[0]
        action = f"/projects/{dedupe}/suppressions"
        values = form_values(html_of(client, f"{action}?rule_id={UNCITED}&key={key}"), action)
        values = replace(values, "justification", "Kept for the reading list.")
        assert post_form(client, action, values).status_code == 303
        baseline = [
            ("csrf_token", csrf_of(client, action)),
            ("run_id", review.dedupe_run),
        ]
        assert post_form(client, f"/projects/{dedupe}/baseline", baseline).status_code == 303
        s.ids["dedupe_run2"] = start_run(review.api, dedupe, DEDUPE_BODY)
        # a record of each run and an evidence record of the online run
        for which in RUNS:
            rid = s.run_id(which)
            refs = html_of(client, f"/runs/{rid}/references")
            s.ids[f"{which}_record"] = _first(rf'href="/runs/{re.escape(rid)}/references/([^"?#]+)"', refs)
        issues = html_of(client, f"/runs/{worlds.refs_run}/issues")
        s.ids["evidence"] = _first(r'href="/evidence/([0-9a-f]{64})\?run=', issues)
        yield s


# ----------------------------------------------------------------------------- every page
@pytest.mark.parametrize("which", RUNS)
@pytest.mark.parametrize("name", sorted(RUN_PAGES))
def test_run_page_passes_the_audit(site: Site, which: str, name: str) -> None:
    rid = site.run_id(which)
    path = f"/runs/{rid}" + RUN_PAGES[name].format(record=site.ids[f"{which}_record"])
    assert_passes(path, html_of(site.client, path))


@pytest.mark.parametrize("name", sorted(OTHER_PAGES))
def test_page_passes_the_audit(site: Site, name: str) -> None:
    path = OTHER_PAGES[name].format(**site.ids)
    html = html_of(site.client, path)
    assert_passes(path, html)
    if name.endswith("-notice"):
        assert 'role="status"' in html or 'role="alert"' in html, path


@pytest.mark.parametrize("which", RUNS)
def test_the_html_report_passes_the_audit(site: Site, which: str) -> None:
    response = site.client.get(f"/api/v1/runs/{site.run_id(which)}/exports/html")
    assert response.status_code == 200
    html = response.text
    assert_passes(f"report of {which}", html)
    # a single self-contained file: no external resources, no script, no form controls; the
    # only links out are the three names of the closing line (plain <a> links, never loaded)
    for link in TAGLINE_LINKS:
        html = html.replace(f'<a href="{link.url}" rel="noopener">', "<a>")
    assert re.search(r'(?:src|href)="(?:https?:)?//', html) is None
    assert "<link" not in html and "<script" not in html
    assert re.search(r"<(?:input|select|textarea|button)\b", html) is None


# ----------------------------------------------------------------------------- states of the New check flow
def test_new_check_refusals_pass_the_audit(site: Site) -> None:
    for files in ([("notes.doc", b"\xd0\xcf\x11\xe0")], [("paper.bst", b"ENTRY{}{}{}")]):
        response = start_check(site.client, files)
        assert response.status_code in (400, 413, 415, 422), response.status_code
        assert_passes("/checks (refused)", response.text)
        assert 'role="alert"' in response.text
    # an empty form
    token = csrf_of(site.client)
    response = site.client.post("/checks", data={"csrf_token": token}, follow_redirects=False)
    assert response.status_code in (400, 422)
    assert_passes("/checks (empty)", response.text)


def test_progress_states_pass_the_audit(site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    services = site.worlds.review.api.services
    rid = site.run_id("new")
    finished = services.runs.status(rid)
    # a finished run's progress page opens the results
    response = site.client.get(f"/runs/{rid}/progress", follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == f"/runs/{rid}"
    running = RunStatus(
        run_id=rid,
        project_id=finished.project_id,
        command="check",
        mode=RunMode.ONLINE,
        status="running",
        as_of_date=finished.as_of_date,
        started_at=datetime(2026, 12, 11, 9, 0, tzinfo=UTC),
        finished_at=None,
        result_hash=None,
        error_code=None,
        error_message=None,
    )
    monkeypatch.setattr(services.runs, "status", lambda run_id: running)
    monkeypatch.setattr(services.worker, "progress", lambda run_id: (12, 40))
    html = html_of(site.client, f"/runs/{rid}/progress")
    assert_passes(f"/runs/{rid}/progress", html)
    # the progress is announced politely and the bar is named
    assert re.search(r'role="status" aria-live="polite"', html)
    assert re.search(r"<progress [^>]*aria-labelledby=", html)
    failed = RunStatus(
        **{**running.__dict__, "status": "failed", "error_code": "input", "error_message": "x"}
    )
    monkeypatch.setattr(services.runs, "status", lambda run_id: failed)
    html = html_of(site.client, f"/runs/{rid}/progress")
    assert_passes(f"/runs/{rid}/progress (failed)", html)
    assert 'role="alert"' in html


def test_queue_states_pass_the_audit(site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    from citeproof.errors import InputError
    from citeproof.pipeline.service_impl import QueueState

    services = site.worlds.review.api.services
    rid = site.run_id("new")
    project_id = services.runs.status(rid).project_id
    queued = QueueState(
        ticket="000001abcdef",
        project_id=project_id,
        status="queued",
        run_id=None,
        ahead=1,
        running=rid,
        error=None,
    )
    monkeypatch.setattr(services.worker, "queue_state", lambda ticket: queued)
    html = html_of(site.client, "/queue/000001abcdef")
    assert_passes("/queue/000001abcdef", html)
    assert re.search(r'role="status" aria-live="polite"', html)
    assert f'href="/runs/{rid}/progress"' in html
    failed = QueueState(**{**queued.__dict__, "status": "failed", "error": InputError("no inputs")})
    monkeypatch.setattr(services.worker, "queue_state", lambda ticket: failed)
    html = html_of(site.client, "/queue/000001abcdef")
    assert_passes("/queue/000001abcdef (failed)", html)
    assert 'role="alert"' in html and "no inputs" in html


def test_form_errors_pass_the_audit(site: Site) -> None:
    pid = site.ids["paper"]
    action = f"/projects/{pid}/suppressions"
    values = replace(form_values(html_of(site.client, action), action), "rule_id", UNCITED)
    values = replace(values, "justification", " ")
    response = post_form(site.client, action, values)
    assert response.status_code == 400
    assert_passes(f"{action} (error)", response.text)
    assert 'role="alert"' in response.text


def test_the_sign_in_page_passes_the_audit(tmp_path: Path) -> None:
    settings = ApiSettings(workspace=tmp_path / "workspace", token=SecretStr("s3cret-token"))
    with web_world(tmp_path, settings=settings) as world:
        html = html_of(world.client, "/login")
        assert_passes("/login", html)
        token = csrf_of(world.client, "/login")
        wrong = world.client.post(
            "/login", data={"csrf_token": token, "token": "nope", "next": "/"}, follow_redirects=False
        )
        assert wrong.status_code == 401
        assert_passes("/login (wrong token)", wrong.text)


# ----------------------------------------------------------------------------- coverage
def _html_get_routes() -> list[str]:
    paths = []
    for module in (views, views_review, views_more):
        for route in module.router.routes:
            if isinstance(route, APIRoute) and "GET" in (route.methods or set()):
                if route.path.endswith(".json") or route.path.endswith("/export"):
                    continue  # JSON for progress.js and file downloads, not pages
                paths.append(route.path)
    return sorted(paths)


def _route_regex(template: str) -> re.Pattern[str]:
    parts = re.split(r"(\{[^}]+\})", template)
    return re.compile("".join("[^/]+" if p.startswith("{") else re.escape(p) for p in parts) + "$")


def audited_paths(site: Site) -> list[str]:
    """Every path the audits of this module fetch (the POST outcomes and the sign-in page apart)."""
    paths = [OTHER_PAGES[name].format(**site.ids) for name in OTHER_PAGES]
    for which in RUNS:
        for template in RUN_PAGES.values():
            paths.append(f"/runs/{site.run_id(which)}" + template.format(record=site.ids[f"{which}_record"]))
    paths.append(f"/runs/{site.run_id('new')}/progress")
    return paths


def test_every_web_page_is_audited(site: Site) -> None:
    audited = {urlsplit(p).path for p in audited_paths(site)} | {"/login", "/queue/000001abcdef"}
    routes = _html_get_routes()
    assert len(routes) >= 19
    missing = [r for r in routes if not any(_route_regex(r).match(p) for p in audited)]
    assert missing == [], f"pages without an audit: {missing}"
