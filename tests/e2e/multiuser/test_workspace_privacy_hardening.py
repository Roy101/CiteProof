"""Hardening of the private workspaces of a shared server (review of the hosted privacy controls).

* Over HTTPS (or with ``--secure-cookies``) every cookie is named with the ``__Host-`` prefix, so
  another host of the same domain or a plain-HTTP answer cannot plant a session it knows in a
  visitor's browser; such a server never reads the plain names.
* "Delete my checks now" moves the workspace out of view in one step: a folder that cannot be
  removed at once never shows a half-deleted workspace or a server error, and nothing is written
  into it by another request of the same person while it is deleted.
* A busy workspace keeps its cookie; a sweep that keeps a workspace keeps its finished checks.
* ``serve-cleanup`` (cron) uses the lifetime the server was started with, and sees the
  workspaces of running checks as in use.
"""

from __future__ import annotations

import os
import shutil
import time
from collections.abc import Iterator
from concurrent.futures import Future
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from citeproof.adapters.accounts import SESSIONS_DIR, read_session_lifetime
from citeproof.adapters.clock import FakeClock
from citeproof.api.app import ApiSettings
from citeproof.cli import serve as serve_cmd
from citeproof.pipeline.service_impl import QueuedRun
from citeproof.pipeline.tenancy import ACCOUNT_COOKIE, PRIVATE_COOKIE, Tenancy, TenancyMode
from tests.e2e.api_core.helpers import ApiWorld, isolated_environment, open_world
from tests.e2e.cli_admin.helpers import invoke, isolated_env
from tests.e2e.multiuser.helpers import API
from tests.e2e.multiuser.test_workspace_privacy import (
    NOW,
    _browser,
    _last_used,
    _project,
    _projects,
    _tenancy,
    _tenant,
)

pytestmark = pytest.mark.e2e


@pytest.fixture
def private(tmp_path: Path) -> Iterator[ApiWorld]:
    """A server with private sessions kept for 2 hours, its clock fixed at ``NOW``."""
    with isolated_environment(tmp_path / "home"):
        settings = ApiSettings(workspace=tmp_path / "workspace", private_sessions=True, session_hours=2)
        world = open_world(tmp_path, settings=settings)
        _tenancy(world).clock = FakeClock(NOW)
        try:
            yield world
        finally:
            world.close()


HTTPS = "https://127.0.0.1"


@pytest.fixture
def secure(tmp_path: Path) -> Iterator[ApiWorld]:
    """A private-session server that marks its cookies Secure (behind an HTTPS proxy)."""
    with isolated_environment(tmp_path / "home"):
        settings = ApiSettings(
            workspace=tmp_path / "workspace", private_sessions=True, session_hours=2, secure_cookies=True
        )
        world = open_world(tmp_path, settings=settings)
        _tenancy(world).clock = FakeClock(NOW)
        try:
            yield world
        finally:
            world.close()


def _set_cookies(response: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    for header in response.headers.get_list("set-cookie"):
        name = header.split("=", 1)[0]
        out[name] = header
    return out


# ----------------------------------------------------------------------------- cookie prefix
def test_secure_cookies_carry_the_host_prefix(secure: ApiWorld) -> None:
    browser = TestClient(secure.client.app, base_url=HTTPS)
    first = browser.get("/")
    assert first.status_code == 200
    cookies = _set_cookies(first)
    session = cookies[f"__Host-{PRIVATE_COOKIE}"]
    assert "citeproof_csrf" not in cookies and "__Host-citeproof_csrf" in cookies
    for header in (session, cookies["__Host-citeproof_csrf"]):
        low = header.lower()
        assert "secure" in low and "path=/" in low and "domain=" not in low
    made = browser.post(f"{API}/projects", json={"name": "mine"}, headers={"Origin": HTTPS})
    assert made.status_code == 201, made.text
    value = browser.cookies[f"__Host-{PRIVATE_COOKIE}"]
    # a value planted under the plain name (another host of the domain can set that one) is
    # never read: the request gets a new, empty session
    planted = TestClient(secure.client.app, base_url=HTTPS, cookies={PRIVATE_COOKIE: value})
    seen = planted.get(f"{API}/projects")
    assert seen.status_code == 200 and seen.json()["items"] == []
    assert f"__Host-{PRIVATE_COOKIE}" in _set_cookies(seen)
    planted.post(f"{API}/projects", json={"name": "victim-paper"}, headers={"Origin": HTTPS})
    assert [p["name"] for p in browser.get(f"{API}/projects").json()["items"]] == ["mine"]
    browser.close()
    planted.close()


def test_plain_http_on_this_computer_keeps_the_plain_names(private: ApiWorld) -> None:
    person = _browser(private)
    assert PRIVATE_COOKIE in person.client.cookies
    assert not any(name.startswith("__Host-") for name in person.client.cookies)
    assert ACCOUNT_COOKIE == "citeproof_account"
    person.client.close()


# ----------------------------------------------------------------------------- deletion
def test_a_folder_that_cannot_be_removed_at_once_is_still_gone_from_view(
    private: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    person = _browser(private)
    _project(person, "a")
    _project(person, "b")
    folder = _tenant(private, person).folder
    real = shutil.rmtree

    def flaky(path: Any, *args: Any, **kwargs: Any) -> None:
        # another tab of the same person writes a file while the tree is removed
        real(Path(path) / "projects")
        raise OSError(39, "Directory not empty")

    monkeypatch.setattr("citeproof.pipeline.tenancy.shutil.rmtree", flaky)
    done = person.client.post(
        "/workspace/delete", data={"csrf_token": person.csrf("/workspace/delete")}, follow_redirects=False
    )
    assert done.status_code == 303 and done.headers["location"] == "/workspace/deleted"
    assert not folder.exists()
    sessions = folder.parent
    left = [p.name for p in sessions.iterdir() if p.name.startswith(".trash-")]
    assert len(left) == 1
    monkeypatch.setattr("citeproof.pipeline.tenancy.shutil.rmtree", real)
    _tenancy(private).sweep(now=NOW)  # the next sweep removes what was left
    assert not any(p.name.startswith(".trash-") for p in sessions.iterdir())
    person.client.close()


def test_a_folder_that_cannot_be_moved_is_not_touched_and_the_answer_says_so(
    private: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    person = _browser(private)
    _project(person, "keep")

    def refuse(folder: Path) -> Path:
        raise OSError(16, "Device or resource busy")

    monkeypatch.setattr("citeproof.pipeline.tenancy.move_to_trash", refuse)
    page = person.client.post("/workspace/delete", data={"csrf_token": person.csrf("/workspace/delete")})
    assert page.status_code == 409
    assert "Nothing was deleted" in page.text
    rest = person.api("DELETE", f"{API}/workspace")
    assert rest.status_code == 409 and "nothing was deleted" in rest.json()["detail"]
    assert _projects(person) == ["keep"]
    person.client.close()


def test_no_other_request_of_the_person_writes_during_the_deletion(private: ApiWorld) -> None:
    person = _browser(private)
    _project(person, "a")
    tenancy = _tenancy(private)
    tenant = _tenant(private, person)
    # another tab of the same person is being answered: the deletion waits for it
    assert tenancy.enter_request(tenant)
    try:
        busy = person.api("DELETE", f"{API}/workspace")
        assert busy.status_code == 409, busy.text
        assert _projects(person) == ["a"]
    finally:
        tenancy.leave_request(tenant)
    # while a deletion is under way, the person's other requests are refused
    with tenancy._deleting_workspace(tenant.tenant_id, 0):
        refused = person.api("POST", f"{API}/projects", json={"name": "written-after-delete"})
        assert refused.status_code == 409
    gone = person.api("DELETE", f"{API}/workspace")
    assert gone.status_code == 200 and gone.json()["projects"] == 1
    assert not tenant.folder.exists()
    assert tenancy._active.get(tenant.tenant_id, 0) == 0  # every request was counted out
    person.client.close()


# ----------------------------------------------------------------------------- busy workspaces
def test_a_busy_workspace_keeps_its_cookie(private: ApiWorld) -> None:
    person = _browser(private)
    _project(person, "a")
    tenancy = _tenancy(private)
    tenant = _tenant(private, person)
    _last_used(tenant.folder, NOW - timedelta(hours=1, minutes=55))
    job = QueuedRun(
        ticket="busy00000001", project_id="p" * 16, position=1, owner=tenant.tenant_id, future=Future()
    )
    tenancy.base.worker._tickets["busy00000001"] = job
    try:
        tenancy.sweep(now=NOW)  # the server records the use of the busy workspace
        polled = person.client.get(f"{API}/projects")
        assert polled.status_code == 200
        assert PRIVATE_COOKIE in _set_cookies(polled)  # the cookie is renewed with it
    finally:
        assert job.future is not None
        job.future.set_result(None)
        tenancy.base.worker._tickets.pop("busy00000001", None)
    person.client.close()


def test_a_sweep_that_keeps_a_workspace_keeps_its_finished_checks(
    private: ApiWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    person = _browser(private)
    _project(person, "a")
    tenancy = _tenancy(private)
    tenant = _tenant(private, person)
    failed: Future[None] = Future()
    failed.set_exception(RuntimeError("boom"))
    job = QueuedRun(
        ticket="done00000001", project_id="p" * 16, position=1, owner=tenant.tenant_id, future=failed
    )
    job.run_id = "RUNID"
    worker = tenancy.base.worker
    worker._tickets["done00000001"] = job
    worker._jobs["RUNID"] = job
    _last_used(tenant.folder, NOW - timedelta(hours=3))
    # the visitor comes back between the listing and the re-check
    import citeproof.pipeline.tenancy as module

    real = module.session_folder
    monkeypatch.setattr(module, "session_folder", lambda f: (_last_used(f, NOW), real(f))[1])
    assert tenancy.sweep(now=NOW) == ()
    assert tenant.folder.is_dir()
    assert isinstance(worker.error("RUNID"), RuntimeError)
    worker._tickets.pop("done00000001", None)
    worker._jobs.pop("RUNID", None)
    person.client.close()


# ----------------------------------------------------------------------------- cleanup job
def test_the_cleanup_job_uses_the_lifetime_of_the_server(private: ApiWorld, tmp_path: Path) -> None:
    tenancy = _tenancy(private)
    workspace = tenancy.workspace
    assert read_session_lifetime(workspace) == timedelta(hours=2)
    env = isolated_env(tmp_path / "cli-home")
    stale, fresh = (workspace / SESSIONS_DIR / (c * 32) for c in "ef")
    for folder, age in ((stale, 3 * 3600), (fresh, 3600)):
        folder.mkdir(parents=True)
        (folder / "last-used").write_text("", encoding="utf-8")
        when = time.time() - age
        os.utime(folder / "last-used", (when, when))
    # no age given: the job takes the server's 2 hours, not its own 90-day default
    dry = invoke(["serve-cleanup", "--workspace", str(workspace), "--dry-run"], env)
    assert dry.exit_code == 0, dry.output
    assert "would remove " + "e" * 32 in dry.stdout and "f" * 32 not in dry.stdout


def test_the_cleanup_job_sees_a_running_check_as_in_use(private: ApiWorld) -> None:
    """``serve-cleanup`` runs in another process: it cannot see the server's queue, but the
    server records the use of every busy workspace at each sweep (every few minutes)."""
    person = _browser(private)
    _project(person, "a")
    tenancy = _tenancy(private)
    tenant = _tenant(private, person)
    _last_used(tenant.folder, NOW - timedelta(hours=5))
    job = QueuedRun(
        ticket="busy00000002", project_id="p" * 16, position=1, owner=tenant.tenant_id, future=Future()
    )
    tenancy.base.worker._tickets["busy00000002"] = job
    try:
        tenancy.sweep(now=NOW)
    finally:
        assert job.future is not None
        job.future.set_result(None)
        tenancy.base.worker._tickets.pop("busy00000002", None)
    # a second process with its own (empty) queue, as the cron job is
    other = Tenancy(
        mode=TenancyMode.PRIVATE,
        base=tenancy.base,
        workspace=tenancy.workspace,
        clock=FakeClock(NOW + timedelta(minutes=30)),
        lifetime=timedelta(hours=2),
    )
    assert other.sweep(now=NOW + timedelta(minutes=30)) == ()
    assert tenant.folder.is_dir()
    person.client.close()


# ----------------------------------------------------------------------------- serve defaults
class _Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, str, int]] = []

    def __call__(self, app: Any, host: str, port: int) -> None:
        self.calls.append((app, host, port))


def test_a_server_behind_a_proxy_gets_the_privacy_of_a_public_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = isolated_env(tmp_path / "home")
    rec = _Recorder()
    monkeypatch.setattr(serve_cmd, "run_server", rec)
    monkeypatch.chdir(tmp_path)
    proxied = invoke(["serve", "--allowed-host", "citeproof.example.org"], env)
    assert proxied.exit_code == 0, proxied.output
    settings = rec.calls[-1][0].state.settings
    assert settings.tenancy_mode is TenancyMode.PRIVATE
    assert settings.session_hours == 2
    assert "2 hours after its last visit" in proxied.stderr
    # with --private-sessions and no --session-hours: the 2-hour default too, not 90 days
    explicit = invoke(["serve", "--private-sessions", "--allowed-host", "citeproof.example.org"], env)
    assert explicit.exit_code == 0, explicit.output
    assert rec.calls[-1][0].state.settings.session_hours == 2
    # a token or accounts still decide for themselves
    shared = invoke(["serve", "--token", "t0ken-value", "--allowed-host", "citeproof.example.org"], env)
    assert shared.exit_code == 0
    assert rec.calls[-1][0].state.settings.tenancy_mode is TenancyMode.SINGLE
    # this computer only, no proxy: unchanged
    local = invoke(["serve"], env)
    assert local.exit_code == 0
    assert rec.calls[-1][0].state.settings.tenancy_mode is TenancyMode.SINGLE


def test_the_limit_of_checks_per_network_address_can_be_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = isolated_env(tmp_path / "home")
    rec = _Recorder()
    monkeypatch.setattr(serve_cmd, "run_server", rec)
    monkeypatch.chdir(tmp_path)
    proxied = ["serve", "--allowed-host", "citeproof.example.org", "--private-sessions"]
    default = invoke(proxied, env)
    assert default.exit_code == 0, default.output
    assert rec.calls[-1][0].state.settings.hosted.max_per_address == serve_cmd._PER_ADDRESS == 10
    given = invoke([*proxied, "--checks-per-address", "25"], env)
    assert given.exit_code == 0, given.output
    assert rec.calls[-1][0].state.settings.hosted.max_per_address == 25
    too_many = invoke([*proxied, "--checks-per-address", "31"], env)
    assert too_many.exit_code == 2 and "from 1 to 30" in too_many.output
    local = invoke(["serve", "--checks-per-address", "5"], env)
    assert local.exit_code == 2 and "public server with private sessions" in local.output
