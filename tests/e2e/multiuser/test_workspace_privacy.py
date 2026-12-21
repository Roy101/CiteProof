"""How long a shared server keeps each person's work, and "Delete my checks now".

* Private workspaces expire a set time after their last use: the server deletes them itself
  (on requests and on a timer), never while one of their checks is waiting or running, and the
  session cookie lasts exactly as long. Time is injected (a fake clock and fixed file times), so
  the tests never wait and never depend on the wall clock.
* Everyone can erase their own workspace at once, on the web pages (one confirmation step,
  CSRF-checked) or with ``DELETE /api/v1/workspace``. It never touches another person's work
  or the project folders the server shares.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from concurrent.futures import Future
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from citeproof.adapters.clock import FakeClock
from citeproof.api.app import ApiSettings
from citeproof.pipeline.service_impl import QueuedRun, RunWorker
from citeproof.pipeline.tenancy import (
    PRIVATE_COOKIE,
    Tenancy,
    Tenant,
    lifetime_text,
    session_touch_interval,
)
from tests.e2e.api_core.helpers import BASE_URL, ApiWorld, isolated_environment, open_world
from tests.e2e.multiuser.helpers import API, BIB, Person, accounts_world, login, start_check
from tests.e2e.web_a11y.audit import audit_page

pytestmark = pytest.mark.e2e

#: The injected "now" of the expiry tests.
NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
_MAX_AGE = re.compile(r"max-age=(\d+)", re.IGNORECASE)


# ----------------------------------------------------------------------------- helpers
@pytest.fixture
def private(tmp_path: Path) -> Iterator[ApiWorld]:
    """A server with private sessions kept for 2 hours, its clock fixed at :data:`NOW`."""
    with isolated_environment(tmp_path / "home"):
        settings = ApiSettings(workspace=tmp_path / "workspace", private_sessions=True, session_hours=2)
        world = open_world(tmp_path, settings=settings)
        _tenancy(world).clock = FakeClock(NOW)
        try:
            yield world
        finally:
            world.close()


def _tenancy(world: ApiWorld) -> Tenancy:
    tenancy: Tenancy = world.client.app.state.tenancy  # type: ignore[attr-defined]
    return tenancy


def _browser(world: ApiWorld, **kwargs: Any) -> Person:
    person = Person(TestClient(world.client.app, base_url=BASE_URL, **kwargs))
    person.client.get("/")  # the browser gets its session cookie
    return person


def _tenant(world: ApiWorld, person: Person) -> Tenant:
    tenant, _ = _tenancy(world).private_session(person.client.cookies[PRIVATE_COOKIE], may_create=False)
    assert tenant is not None
    return tenant


def _project(person: Person, name: str = "paper") -> str:
    made = person.api("POST", f"{API}/projects", json={"name": name})
    assert made.status_code == 201, made.text
    pid: str = made.json()["project_id"]
    return pid


def _last_used(folder: Path, when: datetime) -> None:
    marker = folder / "last-used"
    marker.touch()
    os.utime(marker, (when.timestamp(), when.timestamp()))


def _projects(person: Person) -> list[str]:
    listed = person.api("GET", f"{API}/projects")
    assert listed.status_code == 200, listed.text
    return [p["name"] for p in listed.json()["items"]]


def _busy(worker: RunWorker, owner: str, ticket: str = "busy00000001") -> QueuedRun:
    """A check of ``owner`` that looks waiting to the queue bookkeeping."""
    job = QueuedRun(ticket=ticket, project_id="p" * 16, position=10_000, owner=owner, future=Future())
    worker._tickets[ticket] = job
    return job


def _csrf(person: Person, path: str) -> str:
    return person.csrf(path)


# ----------------------------------------------------------------------------- expiry
def test_expired_private_workspaces_are_deleted_by_the_server(private: ApiWorld) -> None:
    old, recent = _browser(private), _browser(private)
    _project(old, "old-paper")
    _project(recent, "recent-paper")
    old_folder, recent_folder = _tenant(private, old).folder, _tenant(private, recent).folder
    _last_used(old_folder, NOW - timedelta(hours=2, seconds=1))
    _last_used(recent_folder, NOW - timedelta(hours=1, minutes=59))
    assert _tenancy(private).sweep(now=NOW) == (old_folder.name,)
    assert not old_folder.exists() and recent_folder.is_dir()
    # the old cookie still names a session, but its workspace is gone: it starts empty
    assert _projects(old) == [] and _projects(recent) == ["recent-paper"]
    for person in (old, recent):
        person.client.close()


def test_requests_start_the_sweep_at_most_once_a_minute(private: ApiWorld) -> None:
    tenancy = _tenancy(private)
    clock = tenancy.clock
    assert isinstance(clock, FakeClock)
    first, second, visitor = _browser(private), _browser(private), _browser(private)
    _project(first)
    _project(second)
    one, two = _tenant(private, first).folder, _tenant(private, second).folder
    _last_used(one, NOW - timedelta(hours=3))
    tenancy._last_sweep = None
    visitor.client.get("/")  # any request of anyone
    assert not one.exists() and two.is_dir()
    _last_used(two, NOW - timedelta(hours=3))
    visitor.client.get("/")  # too soon after the last sweep
    assert two.is_dir()
    clock.sleep(61)
    visitor.client.get("/")
    assert not two.exists()
    for person in (first, second, visitor):
        person.client.close()


def test_a_workspace_with_a_waiting_or_running_check_is_kept(private: ApiWorld) -> None:
    tenancy = _tenancy(private)
    person = _browser(private)
    _project(person)
    tenant = _tenant(private, person)
    _last_used(tenant.folder, NOW - timedelta(days=3))
    job = _busy(private.services.worker, tenant.tenant_id)
    try:
        assert tenancy.sweep(now=NOW) == ()
        assert tenant.folder.is_dir()
        # its use is recorded, so the time counts from the end of the check (for serve-cleanup too)
        assert (tenant.folder / "last-used").stat().st_mtime == NOW.timestamp()
        assert job.future is not None
        job.future.set_result(None)  # the check finished
        assert tenancy.sweep(now=NOW + timedelta(hours=1)) == ()
        assert tenancy.sweep(now=NOW + timedelta(hours=2, seconds=1)) == (tenant.folder.name,)
        assert not tenant.folder.exists()
        # the finished check is forgotten with the workspace
        assert job.ticket not in private.services.worker._tickets
    finally:
        private.services.worker._tickets.pop(job.ticket, None)
    person.client.close()


def test_the_cookie_lasts_as_long_as_the_workspace(private: ApiWorld, tmp_path: Path) -> None:
    clock = _tenancy(private).clock
    assert isinstance(clock, FakeClock)
    browser = TestClient(private.client.app, base_url=BASE_URL)
    first = browser.get("/")
    max_age = _MAX_AGE.search(first.headers["set-cookie"])
    assert max_age is not None and int(max_age.group(1)) == 2 * 3600
    person = Person(browser)
    _project(person)
    # use is recorded every 5 minutes for a 2-hour lifetime, and each record renews the cookie
    assert session_touch_interval(timedelta(hours=2)) == timedelta(minutes=5)
    clock.sleep(1)
    renewed = browser.get("/")
    assert PRIVATE_COOKIE in renewed.headers.get("set-cookie", "")  # first record of the folder
    clock.sleep(4 * 60)
    assert PRIVATE_COOKIE not in browser.get("/").headers.get("set-cookie", "")
    clock.sleep(61)
    again = browser.get("/")
    assert PRIVATE_COOKIE in again.headers.get("set-cookie", "")
    marker = _tenant(private, person).folder / "last-used"
    assert marker.stat().st_mtime == clock.now().timestamp()
    browser.close()
    # without --session-hours, the lifetime stays the day-based default of a local server
    assert ApiSettings().session_lifetime == timedelta(days=90)
    assert lifetime_text(timedelta(hours=2)) == "2 hours" and lifetime_text(timedelta(days=90)) == "90 days"
    assert lifetime_text(timedelta(hours=1)) == "1 hour"
    with pytest.raises(Exception, match="between 1 and"):
        ApiSettings(private_sessions=True, session_hours=0)


# ----------------------------------------------------------------------------- delete now (web)
def test_delete_my_checks_now_in_a_private_session(private: ApiWorld) -> None:
    tenancy = _tenancy(private)
    mine, theirs = _browser(private), _browser(private)
    tenant = _tenant(private, mine)
    start_check(mine, tenancy.services_for(tenant, write=False))
    _project(theirs, "their-paper")
    their_folder = _tenant(private, theirs).folder
    folder = tenant.folder
    assert (folder / "projects" / "paper").is_dir() and (folder / "user.sqlite").is_file()

    home = mine.client.get("/").text
    assert "Your checks are deleted about 2 hours after your last visit." in home
    assert home.count('href="/workspace/delete"') == 2  # footer and the projects heading
    confirm = mine.client.get("/workspace/delete")
    assert confirm.status_code == 200
    assert "<strong>1 project</strong>" in confirm.text and "<strong>1 check</strong>" in confirm.text
    assert 'action="/workspace/delete"' in confirm.text and "Delete everything now" in confirm.text
    assert "Your private session ends as well." in confirm.text

    # without the CSRF token of this browser, or from another site: nothing happens
    assert mine.client.post("/workspace/delete", data={"x": "1"}, follow_redirects=False).status_code == 403
    forged = mine.client.post(
        "/workspace/delete",
        data={"csrf_token": _csrf(mine, "/workspace/delete")},
        headers={"Origin": "https://elsewhere.example", "Sec-Fetch-Site": "cross-site"},
        follow_redirects=False,
    )
    assert forged.status_code == 403
    theirs_token = _csrf(theirs, "/")
    other = mine.client.post("/workspace/delete", data={"csrf_token": theirs_token}, follow_redirects=False)
    assert other.status_code == 403
    assert folder.is_dir()

    old_cookie = mine.client.cookies[PRIVATE_COOKIE]
    done = mine.client.post(
        "/workspace/delete", data={"csrf_token": _csrf(mine, "/workspace/delete")}, follow_redirects=False
    )
    assert done.status_code == 303 and done.headers["location"] == "/workspace/deleted"
    cleared = [h for h in done.headers.get_list("set-cookie") if h.startswith(f"{PRIVATE_COOKIE}=")]
    assert len(cleared) == 1 and re.search(r"max-age=0", cleared[0], re.IGNORECASE)
    assert not folder.exists()
    assert tenant.tenant_id not in {j.owner for j in private.services.worker._tickets.values()}
    # the other visitor keeps everything
    assert their_folder.is_dir() and _projects(theirs) == ["their-paper"]
    page = mine.client.get("/workspace/deleted")
    assert page.status_code == 200 and "Your checks were deleted" in page.text
    # the old session, replayed, has nothing left
    replay = TestClient(private.client.app, base_url=BASE_URL, cookies={PRIVATE_COOKIE: old_cookie})
    assert replay.get(f"{API}/projects").json()["items"] == []
    assert replay.get(f"/runs/{mine.ids['run_id']}").status_code == 404
    replay.close()
    for person in (mine, theirs):
        person.client.close()


def test_nothing_is_deleted_while_a_check_does_not_stop(private: ApiWorld) -> None:
    """Delete my checks now stops the person's checks first; a check that has not stopped
    within the wait keeps the workspace (nothing is deleted under a running check)."""
    person = _browser(private)
    _project(person)
    tenant = _tenant(private, person)
    private.services.worker.stop_wait_s = 0.05
    job = _busy(private.services.worker, tenant.tenant_id)
    try:
        page = person.client.post(
            "/workspace/delete",
            data={"csrf_token": _csrf(person, "/workspace/delete")},
            follow_redirects=False,
        )
        assert page.status_code == 409
        assert "Nothing was deleted." in page.text and "Your running check is still stopping." in page.text
        api = person.api("DELETE", f"{API}/workspace")
        assert api.status_code == 409 and api.json()["type"] == "urn:citeproof:error:workspace_busy"
        assert tenant.folder.is_dir() and _projects(person) == ["paper"]
    finally:
        private.services.worker._tickets.pop(job.ticket, None)
    assert person.api("DELETE", f"{API}/workspace").status_code == 200
    person.client.close()


def test_an_empty_workspace_has_nothing_to_delete(private: ApiWorld) -> None:
    person = _browser(private)
    page = person.client.get("/workspace/delete")
    assert page.status_code == 200 and "There is nothing to delete." in page.text
    assert "Delete everything now" not in page.text
    assert 'class="delete-link"' not in person.client.get("/").text  # no projects: footer only
    person.client.close()


# ----------------------------------------------------------------------------- delete now (REST)
def test_rest_delete_in_a_private_session(private: ApiWorld) -> None:
    person = _browser(private)
    _project(person, "one")
    _project(person, "two")
    folder = _tenant(private, person).folder
    done = person.api("DELETE", f"{API}/workspace")
    assert done.status_code == 200, done.text
    assert done.json() == {"deleted": True, "kind": "session", "projects": 2, "runs": 0}
    cleared = [h for h in done.headers.get_list("set-cookie") if h.startswith(f"{PRIVATE_COOKIE}=")]
    assert len(cleared) == 1 and re.search(r"max-age=0", cleared[0], re.IGNORECASE)
    assert not folder.exists()
    # another site cannot make a browser delete its workspace
    victim = _browser(private)
    _project(victim)
    refused = victim.api("DELETE", f"{API}/workspace", headers={"Origin": "https://elsewhere.example"})
    assert refused.status_code == 403 and _projects(victim) == ["paper"]
    for p in (person, victim):
        p.client.close()


def test_accounts_delete_their_own_workspace_and_never_a_shared_folder(tmp_path: Path) -> None:
    shared = tmp_path / "lab-paper"
    shared.mkdir()
    (shared / "refs.bib").write_bytes(BIB)
    with isolated_environment(tmp_path / "home"):
        srv = accounts_world(tmp_path, roots=(shared,))
        try:
            alice, bob, root = srv.people["alice"], srv.people["bob"], srv.people["root"]
            for person, name in ((alice, "alice-paper"), (bob, "bob-paper"), (root, "root-paper")):
                _project(person, name)
                login(person)
            alice_folder = srv.tenancy.bearer(alice.code or "")
            assert alice_folder is not None
            home = alice.client.get("/").text
            assert "Your checks are kept until you delete them." in home
            confirm = alice.client.get("/workspace/delete").text
            assert "You stay signed in. Your account is not removed." in confirm
            done = alice.client.post(
                "/workspace/delete",
                data={"csrf_token": _csrf(alice, "/workspace/delete")},
                follow_redirects=False,
            )
            assert done.status_code == 303
            assert PRIVATE_COOKIE not in done.headers.get("set-cookie", "")
            assert not alice_folder.folder.exists()
            # still signed in, with an empty workspace; bob keeps his
            assert "Signed in as" in alice.client.get("/").text
            assert _projects(alice) == [] and _projects(bob) == ["bob-paper"]
            # an administrator sees the shared folder; deleting their workspace leaves it alone
            listed = {p["name"] for p in root.api("GET", f"{API}/projects").json()["items"]}
            assert listed == {"lab-paper", "root-paper"}
            assert "Project folders this server shares" in root.client.get("/workspace/delete").text
            gone = root.api("DELETE", f"{API}/workspace")
            assert gone.status_code == 200, gone.text
            assert gone.json() == {"deleted": True, "kind": "account", "projects": 1, "runs": 0}
            assert (shared / "refs.bib").read_bytes() == BIB
            assert [p["name"] for p in root.api("GET", f"{API}/projects").json()["items"]] == ["lab-paper"]
            # changes need the access code: the web session cookie alone cannot delete through the API
            web_only = TestClient(srv.app, base_url=BASE_URL, cookies=dict(bob.client.cookies))
            assert web_only.delete(f"{API}/workspace").status_code == 401
            web_only.close()
            assert _projects(bob) == ["bob-paper"]
        finally:
            srv.close()


def test_a_server_with_one_shared_workspace_has_no_delete(tmp_path: Path) -> None:
    with isolated_environment(tmp_path / "home"):
        world = open_world(tmp_path)
        try:
            assert world.client.get("/workspace/delete").status_code == 404
            assert world.client.get("/workspace/deleted").status_code == 404
            assert world.client.delete(f"{API}/workspace").status_code == 404
            home = world.client.get("/").text
            assert "/workspace/delete" not in home and "Delete my checks" not in home
        finally:
            world.close()


def test_the_openapi_document_describes_the_delete(private: ApiWorld) -> None:
    spec = private.client.get(f"{API}/openapi.json").json()
    operation = spec["paths"][f"{API}/workspace"]["delete"]
    assert operation["summary"] == "Delete my checks now"
    assert {"200", "401", "404", "409"} <= set(operation["responses"])
    assert "cannot be undone" in operation["description"]
    schema = operation["responses"]["200"]["content"]["application/json"]["schema"]
    assert schema["$ref"].endswith("/WorkspaceDeletedView")
    assert set(spec["components"]["schemas"]["WorkspaceDeletedView"]["properties"]) == {
        "deleted",
        "kind",
        "projects",
        "runs",
    }


# ----------------------------------------------------------------------------- behind a proxy
def test_a_loopback_server_answers_the_name_its_proxy_passes_on(tmp_path: Path) -> None:
    with isolated_environment(tmp_path / "home"):
        settings = ApiSettings(
            workspace=tmp_path / "workspace",
            private_sessions=True,
            session_hours=2,
            allowed_hosts=("citeproof.example.org",),
            secure_cookies=True,
        )
        world = open_world(tmp_path, settings=settings)
        try:
            proxied = TestClient(world.client.app, base_url="http://citeproof.example.org")
            first = proxied.get("/")
            assert first.status_code == 200
            assert "secure" in first.headers["set-cookie"].lower()
            # a browser's own request to the HTTPS proxy names the HTTPS origin
            made = proxied.post(
                f"{API}/projects",
                json={"name": "behind-proxy"},
                headers={"Origin": "https://citeproof.example.org", "Sec-Fetch-Site": "same-origin"},
            )
            assert made.status_code == 201, made.text
            other = TestClient(world.client.app, base_url="http://elsewhere.example")
            assert other.get("/").status_code == 400
            assert world.client.get(f"{API}/health").status_code == 200  # 127.0.0.1 still works
            proxied.close()
            other.close()
        finally:
            world.close()


# ----------------------------------------------------------------------------- accessibility
def test_the_delete_pages_pass_the_accessibility_audit(private: ApiWorld) -> None:
    person = _browser(private)
    empty = person.client.get("/workspace/delete").text
    _project(person)
    pages = {
        "projects": person.client.get("/").text,
        "confirm-empty": empty,
        "confirm": person.client.get("/workspace/delete").text,
    }
    private.services.worker.stop_wait_s = 0.05
    job = _busy(private.services.worker, _tenant(private, person).tenant_id)
    try:
        pages["confirm-busy"] = person.client.post(
            "/workspace/delete", data={"csrf_token": _csrf(person, "/workspace/delete")}
        ).text
    finally:
        private.services.worker._tickets.pop(job.ticket, None)
    done = person.client.post("/workspace/delete", data={"csrf_token": _csrf(person, "/workspace/delete")})
    assert done.status_code == 200 and done.url.path == "/workspace/deleted"
    pages["deleted"] = done.text
    for name, html in pages.items():
        assert audit_page(html) == [], name
    person.client.close()
