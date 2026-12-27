"""Nobody on a shared server can see or change the projects, runs, evidence or snapshots of
someone else, on any web page or REST API route.

The checks walk the app's route table, so a new route is covered without editing this file
(a route with a path parameter the tests do not know fails until a value is added). For each
route, a request by one person for the other person's ids must be answered exactly like a
request for ids that do not exist at all: ``404`` (or the same validation error), with the
same body once the ids are swapped, so not even the existence of the other person's data leaks.
A second pass sends the other person's ids inside the form or JSON body of a request on one's
own project or run; every route that changes data must have a known body (or be listed as one
whose body names no project, run or other per-person id), so a new route cannot be skipped.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import Future
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import Response

from citeproof.adapters.accounts import Account, UsersFile, load_users, new_account, save_users
from citeproof.api.app import ApiSettings
from citeproof.pipeline.service_impl import QueuedRun, RunWorker
from citeproof.pipeline.tenancy import MAX_PENDING_RUNS, PRIVATE_COOKIE
from tests.e2e.api_core.helpers import BASE_URL, isolated_environment, open_world
from tests.e2e.multiuser.helpers import (
    API,
    BIB,
    Person,
    Route,
    Server,
    accounts_world,
    fill,
    half_bib,
    login,
    pick_ids,
    route_table,
    start_check,
)
from tests.e2e.web_core.helpers import run_id_of
from tests.e2e.web_core.helpers import start_check as web_start_check
from tests.golden.verify_bib import scenario as verify_bib

#: Routes whose parameters name shared, built-in things (rules and metric definitions).
_GLOBAL_PARAMS = frozenset({"rule_id", "key"})
_GLOBAL_VALUES = {"rule_id": "CP-COV-002", "key": "precision", "export_format": "json"}


def _bogus(value: str) -> str:
    """An id of the same shape that names nothing (a run id keeps its run number)."""
    head, sep, number = value.rpartition("-")
    if sep and number.isdigit():
        return re.sub(r"[0-9a-f]", "0", head) + sep + number
    return re.sub(r"[0-9a-f]", "0", value)


def _swap(text: str, ids: Mapping[str, str]) -> str:
    """``text`` with every id (and its 16-character prefix) replaced by its bogus twin."""
    pairs: dict[str, str] = {}
    for value in ids.values():
        pairs[value] = _bogus(value)
        if len(value) > 16:
            pairs[value[:16]] = _bogus(value[:16])
    for value in sorted(pairs, key=len, reverse=True):
        text = text.replace(value, pairs[value])
    return text


Body = Callable[[Mapping[str, str]], dict[str, Any]]


def _bodies(as_of: str) -> dict[tuple[str, str], Body]:
    """Valid request bodies of the routes that change data, as functions of an id map."""
    return {
        ("POST", f"{API}/projects/{{project_id}}/inputs"): lambda _i: {
            "files": [("files", ("more.bib", BIB, "text/x-bibtex"))]
        },
        ("POST", f"{API}/projects/{{project_id}}/runs"): lambda _i: {
            "json": {"command": "check", "as_of": as_of}
        },
        ("PATCH", f"{API}/corrections/{{correction_id}}"): lambda _i: {
            "json": {"state": "approved", "note": ""}
        },
        ("POST", f"{API}/runs/{{run_id}}/corrections/accept-safe"): lambda _i: {"json": {"digest": "0" * 64}},
        ("POST", f"{API}/projects/{{project_id}}/suppressions"): lambda _i: {
            "json": {"rule_id": "CP-COV-002", "key": "x", "justification": "x"}
        },
        ("PUT", f"{API}/projects/{{project_id}}/baseline"): lambda i: {"json": {"run_id": i["run_id"]}},
        ("PUT", f"{API}/projects/{{project_id}}/rule-config"): lambda _i: {"json": {"entries": []}},
        ("POST", "/projects/{project_id}/runs"): lambda _i: {"data": {"offline": "1"}},
        ("POST", "/projects/{project_id}/inputs"): lambda _i: {
            "files": [("files", ("more.bib", BIB, "application/octet-stream"))]
        },
        ("POST", "/corrections/{correction_id}/decision"): lambda i: {
            "data": {"state": "approved", "project_id": i["project_id"], "next": "/"}
        },
        ("POST", "/runs/{run_id}/corrections/decisions"): lambda i: {
            "data": {"state": "approved", "correction": i["correction_id"]}
        },
        ("POST", "/runs/{run_id}/corrections/accept-safe"): lambda _i: {
            "data": {"digest": "0" * 64, "next": "/"}
        },
        ("POST", "/projects/{project_id}/suppressions"): lambda _i: {
            "data": {"rule_id": "CP-COV-002", "key": "x", "justification": "x"}
        },
        ("POST", "/projects/{project_id}/baseline"): lambda i: {"data": {"run_id": i["run_id"]}},
    }


#: Routes that change data whose request body names no project, run or other per-person id
#: (the path names everything, or the body is a file, a name or a rule text).
_NO_ID_BODY = frozenset(
    {
        ("POST", f"{API}/projects"),
        ("DELETE", f"{API}/workspace"),
        ("DELETE", f"{API}/projects/{{project_id}}/suppressions/{{sid}}"),
        ("POST", f"{API}/rules/validate"),
        ("POST", f"{API}/snapshots/import"),
        ("POST", "/checks"),
        ("POST", "/login"),
        ("POST", "/logout"),
        ("POST", "/projects/{project_id}/rule-config"),
        ("POST", "/projects/{project_id}/suppressions/{sid}/remove"),
        ("POST", "/rules/validate"),
        ("POST", "/settings"),
        ("POST", "/snapshots/import"),
        ("POST", "/snapshots/{snapshot_id}/remove"),
        ("POST", "/workspace/delete"),
    }
)

#: Query parameters a read route needs, as functions of an id map.
_QUERIES: dict[str, Body] = {f"{API}/runs/{{run_id}}/compare": lambda i: {"baseline": i["run_id"]}}


def _send(
    person: Person,
    route: Route,
    ids: Mapping[str, str],
    body: Body | None,
    body_ids: Mapping[str, str] | None = None,
) -> Response:
    """Send ``route`` with its path filled from ``ids`` and its body from ``body_ids`` (default
    ``ids``)."""
    url = fill(route, {**_GLOBAL_VALUES, **ids})
    kwargs: dict[str, Any] = body(ids if body_ids is None else body_ids) if body is not None else {}
    query = _QUERIES.get(route.path)
    if query is not None and route.method == "GET":
        kwargs["params"] = query(ids)
    if not route.api and route.method != "GET":
        data = dict(kwargs.pop("data", {}))
        data["csrf_token"] = person.csrf("/")
        kwargs["data"] = data
    return person.api(route.method, url, follow_redirects=False, **kwargs)


def _assert_isolated(intruder: Person, owner: Person, routes: tuple[Route, ...]) -> list[str]:
    """Every route with a person-specific parameter answers the owner's ids to the intruder
    exactly as it answers ids that do not exist. Returns the routes checked."""
    bodies = _bodies(verify_bib.AS_OF)
    bogus = {name: _bogus(value) for name, value in owner.ids.items()}
    checked: list[str] = []
    for route in routes:
        own = set(route.params) - _GLOBAL_PARAMS
        if not own:
            continue
        body = bodies.get((route.method, route.path))
        seen = _send(intruder, route, owner.ids, body)
        missing = _send(intruder, route, bogus, body)
        label = f"{route.method} {route.path}"
        assert seen.status_code == missing.status_code, (label, seen.status_code, seen.text[:300])
        assert seen.status_code == 404 or (route.method != "GET" and seen.status_code in (400, 422)), (
            label,
            seen.status_code,
            seen.text[:300],
        )
        assert _swap(seen.text, owner.ids) == missing.text, label
        checked.append(label)
    return checked


def _assert_bodies_isolated(intruder: Person, owner: Person, routes: tuple[Route, ...]) -> list[str]:
    """A request on the intruder's own project or run that names the owner's ids in its body is
    answered exactly as one that names ids that do not exist. Returns the routes checked."""
    bodies = _bodies(verify_bib.AS_OF)
    bogus = {name: _bogus(value) for name, value in owner.ids.items()}
    checked: list[str] = []
    for route in routes:
        if route.method == "GET":
            continue
        key = (route.method, route.path)
        body = bodies.get(key)
        assert body is not None or key in _NO_ID_BODY, (
            f"{route.method} {route.path}: no request body is known; add one to _bodies, or to "
            "_NO_ID_BODY when its body names no per-person id"
        )
        if body is None or body(owner.ids) == body(bogus):
            continue  # the body does not name any id
        seen = _send(intruder, route, intruder.ids, body, owner.ids)
        missing = _send(intruder, route, intruder.ids, body, bogus)
        label = f"{route.method} {route.path}"
        assert seen.status_code == missing.status_code, (label, seen.status_code, seen.text[:300])
        assert _swap(seen.text, owner.ids) == missing.text, label
        assert seen.headers.get("location") == missing.headers.get("location"), label
        checked.append(label)
    return checked


def _assert_lists_hide(intruder: Person, owner: Person, routes: tuple[Route, ...]) -> None:
    """Pages and listings without a path parameter never name the owner's ids."""
    secrets = [v for k, v in owner.ids.items() if k not in owner.absent]
    for route in routes:
        if route.method != "GET" or route.params or route.path in ("/login",):
            continue
        resp = intruder.api("GET", route.path, follow_redirects=False)
        assert resp.status_code < 500, route.path
        for value in secrets:
            assert value not in resp.text, (route.path, value)


def _assert_owner_reads(owner: Person, routes: tuple[Route, ...]) -> None:
    """The owner can read every one of those routes (so the id maps above are meaningful)."""
    for route in routes:
        if route.method != "GET" or not (set(route.params) - _GLOBAL_PARAMS):
            continue
        if set(route.params) & owner.absent:
            continue
        resp = _send(owner, route, owner.ids, None)
        assert resp.status_code in (200, 303), (route.path, resp.status_code, resp.text[:300])


def _ticket_of(server_services: Any, project_id: str) -> str:
    worker = server_services.worker
    tickets = [t for t in sorted(worker._tickets) if worker.queue_state(t).project_id == project_id]
    assert tickets
    return tickets[0]


# ----------------------------------------------------------------------------- accounts
@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Server]:
    base = tmp_path_factory.mktemp("accounts")
    with isolated_environment(base / "home"):
        srv = accounts_world(base)
        try:
            alice, bob = srv.people["alice"], srv.people["bob"]
            start_check(alice, srv.services_of(alice))
            start_check(bob, srv.services_of(bob), bib=half_bib())
            pick_ids(alice, srv.services_of(alice), bob, srv.services_of(bob))
            pick_ids(bob, srv.services_of(bob), alice, srv.services_of(alice))
            for person in (alice, bob):
                person.ids["ticket"] = _ticket_of(srv.world.services, person.ids["project_id"])
                login(person)
            login(srv.people["root"])
            yield srv
        finally:
            srv.close()


def test_people_get_separate_folders(server: Server) -> None:
    alice, bob = server.people["alice"], server.people["bob"]
    a, b = server.services_of(alice), server.services_of(bob)
    assert a.registry.workspace != b.registry.workspace
    assert a.env.user_store != b.env.user_store
    assert a.registry.ids() == (alice.ids["project_id"],)
    assert b.registry.ids() == (bob.ids["project_id"],)
    # the same project name in two accounts gives two different projects
    assert alice.ids["project_id"] != bob.ids["project_id"]


def test_every_route_refuses_the_runs_of_someone_else(server: Server) -> None:
    alice, bob = server.people["alice"], server.people["bob"]
    routes = route_table(server.app)
    _assert_owner_reads(alice, routes)
    checked = _assert_isolated(bob, alice, routes)
    assert len(checked) > 50
    assert len(_assert_bodies_isolated(bob, alice, routes)) >= 4
    _assert_lists_hide(bob, alice, routes)
    # the other direction as well
    _assert_isolated(alice, bob, routes)
    _assert_bodies_isolated(alice, bob, routes)
    # nothing of alice's changed
    services = server.services_of(alice)
    pid = alice.ids["project_id"]
    assert len(services.projects.inputs(pid)) == 1
    assert [s.run_id for s in services.runs.runs(pid)] == [alice.ids["run_id"]]
    assert len(services.suppressions.list(pid)) == 1
    assert services.approvals.decisions(pid) == {}


def test_query_parameters_naming_someone_elses_project_or_run(server: Server) -> None:
    alice, bob = server.people["alice"], server.people["bob"]
    pid, rid = alice.ids["project_id"], alice.ids["run_id"]
    cid = alice.ids["correction_id"]
    cases = [
        f"{API}/providers?project={{pid}}",
        f"{API}/rules?project={{pid}}",
        f"{API}/corrections/{{cid}}?project_id={{pid}}",
        f"{API}/runs/{bob.ids['run_id']}/compare?baseline={{rid}}",
        "/rules?project={pid}",
    ]
    for template in cases:
        seen = bob.api("GET", template.format(pid=pid, rid=rid, cid=cid), follow_redirects=False)
        missing = bob.api(
            "GET", template.format(pid=_bogus(pid), rid=_bogus(rid), cid=_bogus(cid)), follow_redirects=False
        )
        assert seen.status_code == missing.status_code and seen.status_code in (400, 404), template
        assert _swap(seen.text, alice.ids) == missing.text, template


def _fake_job(worker: RunWorker, ticket: str, project_id: str, position: int, **kw: Any) -> QueuedRun:
    """A job that looks waiting (or running, with a run id) to the queue bookkeeping."""
    job = QueuedRun(ticket=ticket, project_id=project_id, position=position, future=Future(), **kw)
    worker._tickets[ticket] = job
    return job


def test_the_queue_page_never_names_the_check_someone_else_is_running(server: Server) -> None:
    alice, bob = server.people["alice"], server.people["bob"]
    worker = server.world.services.worker
    jobs = [
        _fake_job(worker, "000000bobsrun", bob.ids["project_id"], -2, run_id=bob.ids["run_id"]),
        _fake_job(worker, "000000aliceswait", alice.ids["project_id"], -1),
    ]
    try:
        page = alice.client.get("/queue/000000aliceswait")
        assert page.status_code == 200, page.text
        status = alice.client.get("/queue/000000aliceswait/status.json")
        assert status.status_code == 200
        for text in (page.text, status.text):
            assert bob.ids["run_id"] not in text and bob.ids["project_id"] not in text
        assert "See the check that is running now" not in page.text
        assert "Waiting for the check that is running now" in page.text
        # a check of one's own that is running is still linked
        jobs[0].project_id, jobs[0].run_id = alice.ids["project_id"], alice.ids["run_id"]
        own = alice.client.get("/queue/000000aliceswait")
        assert f"/runs/{alice.ids['run_id']}/progress" in own.text
    finally:
        for job in jobs:
            del worker._tickets[job.ticket]


def test_a_check_the_server_does_not_know_says_so_plainly(server: Server) -> None:
    """After a restart a waiting check is gone: its page says to start it again. Someone
    else's waiting check gets the very same answer."""
    alice, bob = server.people["alice"], server.people["bob"]
    worker = server.world.services.worker
    job = _fake_job(worker, "000000aliceswait", alice.ids["project_id"], -1)
    try:
        lost = bob.client.get("/queue/000000restarted")
        theirs = bob.client.get("/queue/000000aliceswait")
        assert lost.status_code == theirs.status_code == 404
        assert lost.text == theirs.text
        assert "The server was restarted before your check started. Nothing was checked." in lost.text
        assert "not_found" not in lost.text and "Status 404" not in lost.text
        status = bob.client.get("/queue/000000restarted/status.json")
        assert status.status_code == 404 and status.headers["content-type"] == "application/json"
        assert status.json()["status"] == "lost" and status.json()["href"] == "/"
        assert status.text == bob.client.get("/queue/000000aliceswait/status.json").text
    finally:
        del worker._tickets[job.ticket]


def test_one_person_cannot_fill_the_shared_queue(server: Server) -> None:
    alice, bob = server.people["alice"], server.people["bob"]
    assert alice.code is not None
    tenant = server.tenancy.bearer(alice.code)
    assert tenant is not None
    worker = server.world.services.worker
    pid = alice.ids["project_id"]
    jobs = [
        _fake_job(worker, f"000000full{i}", pid, -10 - i, owner=tenant.tenant_id)
        for i in range(MAX_PENDING_RUNS)
    ]
    try:
        api = alice.api(
            "POST", f"{API}/projects/{pid}/runs", json={"command": "check", "as_of": verify_bib.AS_OF}
        )
        assert api.status_code == 429 and api.json()["code"] == "queue_full", api.text
        form = alice.client.post(
            f"/projects/{pid}/runs",
            data={"offline": "1", "csrf_token": alice.csrf("/")},
            follow_redirects=False,
        )
        assert form.status_code == 429
        # a new check refused by the full queue creates no project and stores no file
        before = [p.project_id for p in server.services_of(alice).projects.projects()]
        folders = sorted(p.name for p in (tenant.folder / "projects").iterdir())
        refused = web_start_check(alice.client, [("refs.bib", half_bib())], offline="1", name="refused")
        assert refused.status_code == 429, refused.text
        assert "The check was not started" in refused.text
        assert [p.project_id for p in server.services_of(alice).projects.projects()] == before
        assert sorted(p.name for p in (tenant.folder / "projects").iterdir()) == folders
        # the waiting checks of one person do not count against another
        assert bob.code is not None
        other = server.tenancy.bearer(bob.code)
        assert other is not None and other.tenant_id != tenant.tenant_id
    finally:
        for job in jobs:
            del worker._tickets[job.ticket]
    assert [r.run_id for r in server.services_of(alice).runs.runs(pid)] == [alice.ids["run_id"]]


def test_people_see_their_own_lists(server: Server) -> None:
    alice, bob = server.people["alice"], server.people["bob"]
    mine = alice.api("GET", f"{API}/projects").json()["items"]
    assert [p["project_id"] for p in mine] == [alice.ids["project_id"]]
    snaps = {s["snapshot_id"] for s in alice.api("GET", f"{API}/snapshots").json()["items"]}
    assert alice.ids["snapshot_id"] in snaps and bob.ids["snapshot_id"] not in snaps
    home = alice.client.get("/")
    assert home.status_code == 200 and "Signed in as alice" in home.text
    # the account keeps its own label (narrow screens hide only the generic server label), and
    # the pages say that checks run on the server, not on the reader's computer
    assert '<span class="muted account-label" title="Signed in as alice">' in home.text
    assert "server-label" not in home.text
    assert "Runs on this server." in home.text and "on this computer" not in home.text
    assert bob.ids["project_id"] not in home.text


def test_sign_in_is_required(server: Server) -> None:
    anonymous = server.browser()
    page = anonymous.get("/", follow_redirects=False)
    assert page.status_code == 303 and page.headers["location"].startswith("/login")
    rid = server.people["alice"].ids["run_id"]
    assert anonymous.get(f"/runs/{rid}", follow_redirects=False).status_code == 303
    api = anonymous.get(f"{API}/runs/{rid}")
    assert api.status_code == 401 and api.headers["www-authenticate"].startswith("Bearer")
    assert anonymous.get(f"{API}/projects", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert anonymous.get(f"{API}/health").status_code == 200
    assert anonymous.get("/login").status_code == 200
    # the About page is for everyone, before signing in too; nothing else opens with it
    about = anonymous.get("/about", follow_redirects=False)
    assert about.status_code == 200 and "<h1>About CiteProof</h1>" in about.text
    assert "Each person signs in with their own access code" in about.text
    # removing an account keeps its projects on disk (citeproof users remove), and the page says so
    assert "Removing an account does not delete its checks." in about.text
    assert "removes your account" not in about.text
    assert anonymous.get("/about/x", follow_redirects=False).status_code == 303
    wrong = anonymous.post(
        "/login",
        data={"csrf_token": Person(anonymous).csrf("/login"), "token": "not-a-code", "next": "/"},
        follow_redirects=False,
    )
    assert wrong.status_code == 401 and "not known" in wrong.text
    anonymous.close()


def test_the_web_session_reads_the_api_but_changes_need_the_access_code(server: Server) -> None:
    alice = server.people["alice"]
    pid = alice.ids["project_id"]
    read = alice.client.get(f"{API}/projects/{pid}")
    assert read.status_code == 200
    change = alice.client.put(f"{API}/projects/{pid}/rule-config", json={"entries": []})
    assert change.status_code == 401


def test_account_cookie_flags_and_sign_out(server: Server, tmp_path: Path) -> None:
    person = Person(server.browser(), server.people["alice"].code)
    token = person.csrf("/login")
    resp = person.client.post(
        "/login", data={"csrf_token": token, "token": person.code, "next": "/"}, follow_redirects=False
    )
    cookie = resp.headers["set-cookie"].lower()
    assert "citeproof_account=" in cookie and "httponly" in cookie and "samesite=lax" in cookie
    assert "path=/" in cookie and "secure" not in cookie
    assert person.client.get("/").status_code == 200
    out = person.client.post("/logout", data={"csrf_token": person.csrf("/")}, follow_redirects=False)
    assert out.status_code == 303 and out.headers["location"] == "/login"
    assert person.client.get("/", follow_redirects=False).status_code == 303
    person.client.close()
    # over HTTPS the cookie is Secure
    secure = Person(server.browser(base_url="https://127.0.0.1"), server.people["bob"].code)
    token = secure.csrf("/login")
    resp = secure.client.post(
        "/login", data={"csrf_token": token, "token": secure.code, "next": "/"}, follow_redirects=False
    )
    assert "secure" in resp.headers["set-cookie"].lower()
    secure.client.close()


def test_forms_need_a_csrf_token_and_the_same_origin(server: Server) -> None:
    alice = server.people["alice"]
    pid = alice.ids["project_id"]
    no_token = alice.client.post(f"/projects/{pid}/runs", data={"offline": "1"}, follow_redirects=False)
    assert no_token.status_code == 403
    other_site = alice.client.post(
        f"/projects/{pid}/runs",
        data={"offline": "1", "csrf_token": alice.csrf("/")},
        headers={"Origin": "https://elsewhere.example"},
        follow_redirects=False,
    )
    assert other_site.status_code == 403
    assert len(server.services_of(alice).runs.runs(pid)) == 1


def test_settings_are_for_administrators(server: Server) -> None:
    alice, root = server.people["alice"], server.people["root"]
    assert alice.client.get("/settings").status_code == 404
    assert alice.client.post("/settings", data={"csrf_token": alice.csrf("/")}).status_code == 404
    assert 'href="/settings"' not in alice.client.get("/").text
    page = root.client.get("/settings")
    assert page.status_code == 200
    assert 'href="/settings"' in root.client.get("/").text


def test_removing_an_account_ends_its_access(server: Server) -> None:
    users = load_users(server.users_file)
    account, code = new_account("carol")
    save_users(server.users_file, users.with_account(account))
    person = Person(server.browser(), code)
    login(person)
    assert person.client.get("/").status_code == 200
    assert person.api("GET", f"{API}/projects").status_code == 200
    save_users(server.users_file, users)
    st = server.users_file.stat()
    os.utime(server.users_file, ns=(st.st_mtime_ns + 10**9, st.st_mtime_ns + 10**9))
    assert person.client.get("/", follow_redirects=False).status_code == 303
    assert person.api("GET", f"{API}/projects").status_code == 401
    person.client.close()


# ----------------------------------------------------------------------------- shared projects
def test_shared_project_folders(tmp_path: Path) -> None:
    folder = tmp_path / "shared-paper"
    folder.mkdir()
    (folder / "refs.bib").write_bytes(BIB)
    for share in (False, True):
        base = tmp_path / f"share-{share}"
        base.mkdir()
        with isolated_environment(base / "home"):
            srv = accounts_world(base, share_projects=share, roots=(folder,))
            try:
                alice, root = srv.people["alice"], srv.people["root"]
                login(alice)
                login(root)
                listed = root.api("GET", f"{API}/projects").json()["items"]
                assert len(listed) == 1
                pid = listed[0]["project_id"]
                seen = alice.api("GET", f"{API}/projects/{pid}")
                page = alice.client.get(f"/projects/{pid}")
                if share:
                    assert seen.status_code == 200 and page.status_code == 200
                else:
                    assert seen.status_code == 404 and page.status_code == 404
                    assert alice.api("GET", f"{API}/projects").json()["items"] == []
                # people who are not administrators never change a shared folder
                run = alice.api("POST", f"{API}/projects/{pid}/runs", json={"command": "check"})
                assert run.status_code == 404
                form = alice.client.post(
                    f"/projects/{pid}/runs",
                    data={"offline": "1", "csrf_token": alice.csrf("/")},
                    follow_redirects=False,
                )
                assert form.status_code == 404
                rules = alice.api("PUT", f"{API}/projects/{pid}/rule-config", json={"entries": []})
                assert rules.status_code == 404
                # administrators can
                assert (
                    root.api("PUT", f"{API}/projects/{pid}/rule-config", json={"entries": []}).status_code
                    == 200
                )
            finally:
                srv.close()


def test_a_demoted_administrator_and_a_reused_name_lose_the_shared_folders(tmp_path: Path) -> None:
    folder = tmp_path / "lab-shared"
    folder.mkdir()
    (folder / "refs.bib").write_bytes(BIB)
    with isolated_environment(tmp_path / "home"):
        srv = accounts_world(tmp_path, roots=(folder,))
        try:
            root = srv.people["root"]
            listed = root.api("GET", f"{API}/projects").json()["items"]
            assert len(listed) == 1
            pid = listed[0]["project_id"]
            users = load_users(srv.users_file)
            admin = users.get("root")
            assert admin is not None and admin.admin

            def rewrite(accounts: UsersFile, step: int) -> None:
                save_users(srv.users_file, accounts)
                st = srv.users_file.stat()
                os.utime(srv.users_file, ns=(st.st_mtime_ns + step * 10**9, st.st_mtime_ns + step * 10**9))

            # the same access code, no longer an administrator
            demoted = Account(admin.name, admin.token_hash, admin.lookup, False, admin.folder_id)
            rewrite(users.with_account(demoted), 1)
            assert root.api("GET", f"{API}/projects").json()["items"] == []
            assert root.api("GET", f"{API}/projects/{pid}/inputs").status_code == 404
            # the name removed and given to a new person who is not an administrator
            newcomer, code = new_account("root")
            rewrite(users.without("root").with_account(newcomer), 2)
            person = Person(srv.browser(), code)
            assert person.api("GET", f"{API}/projects").json()["items"] == []
            assert person.api("GET", f"{API}/projects/{pid}/inputs").status_code == 404
            assert root.api("GET", f"{API}/projects").status_code == 401  # the old code ended
            person.client.close()
        finally:
            srv.close()


# ----------------------------------------------------------------------------- private sessions
@pytest.fixture(scope="module")
def sessions(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Any, dict[str, Person]]]:
    base = tmp_path_factory.mktemp("sessions")
    with isolated_environment(base / "home"):
        world = open_world(base, settings=ApiSettings(workspace=base / "workspace", private_sessions=True))
        app = world.client.app
        people = {name: Person(TestClient(app, base_url=BASE_URL)) for name in ("first", "second")}
        try:
            tenancy = app.state.tenancy
            services: dict[str, Any] = {}
            for name, person in people.items():
                person.client.get("/")  # the browser gets its session cookie
                tenant, _ = tenancy.private_session(person.client.cookies[PRIVATE_COOKIE], may_create=False)
                services[name] = tenancy.services_for(tenant, write=False)
            start_check(people["first"], services["first"])
            start_check(people["second"], services["second"], bib=half_bib())
            pick_ids(people["first"], services["first"], people["second"], services["second"])
            pick_ids(people["second"], services["second"], people["first"], services["first"])
            for person in people.values():
                person.ids["ticket"] = _ticket_of(world.services, person.ids["project_id"])
            yield world, people
        finally:
            for person in people.values():
                person.client.close()
            world.close()


def test_private_sessions_cannot_see_each_other(sessions: tuple[Any, dict[str, Person]]) -> None:
    world, people = sessions
    first, second = people["first"], people["second"]
    routes = route_table(world.client.app)
    _assert_owner_reads(first, routes)
    assert len(_assert_isolated(second, first, routes)) > 50
    assert len(_assert_bodies_isolated(second, first, routes)) >= 4
    _assert_lists_hide(second, first, routes)
    _assert_isolated(first, second, routes)
    _assert_bodies_isolated(first, second, routes)
    # a browser without the cookie is a new, empty session
    stranger = Person(TestClient(world.client.app, base_url=BASE_URL))
    assert first.ids["project_id"] not in stranger.client.get(f"{API}/projects").text
    assert stranger.client.get(f"/runs/{first.ids['run_id']}").status_code == 404
    stranger.client.close()


def test_private_session_cookie_flags(sessions: tuple[Any, dict[str, Person]]) -> None:
    world, _people = sessions
    browser = TestClient(world.client.app, base_url=BASE_URL)
    first = browser.get("/")
    cookie = first.headers["set-cookie"].lower()
    assert f"{PRIVATE_COOKIE}=" in cookie and "httponly" in cookie and "samesite=lax" in cookie
    assert "max-age=" in cookie and "path=/" in cookie
    # the same browser keeps its session: no new cookie
    assert PRIVATE_COOKIE not in browser.get("/").headers.get("set-cookie", "")
    browser.close()
    secure = TestClient(world.client.app, base_url="https://127.0.0.1")
    assert "secure" in secure.get("/").headers["set-cookie"].lower()
    secure.close()
    # a request from another site that carries no cookie (an embedded image, say) never gets
    # one: it would replace the session of the browser that made it
    embedded = TestClient(world.client.app, base_url=BASE_URL)
    resp = embedded.get("/", headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "no-cors"})
    assert PRIVATE_COOKIE not in resp.headers.get("set-cookie", "")
    nav = embedded.get("/", headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"})
    assert PRIVATE_COOKIE in nav.headers.get("set-cookie", "")
    embedded.close()


def test_a_session_id_planted_in_a_browser_is_not_accepted(sessions: tuple[Any, dict[str, Person]]) -> None:
    world, _people = sessions
    planted = "attackerchosen" + "A" * 29
    victim = TestClient(world.client.app, base_url=BASE_URL, cookies={PRIVATE_COOKIE: planted})
    made = victim.post(f"{API}/projects", json={"name": "victim-thesis"})
    assert made.status_code == 201, made.text
    # the server replaced the planted value with a session of its own
    issued = re.search(rf"{PRIVATE_COOKIE}=([^;]+)", made.headers.get("set-cookie", ""))
    assert issued is not None and issued.group(1) != planted
    victim.close()
    attacker = TestClient(world.client.app, base_url=BASE_URL, cookies={PRIVATE_COOKIE: planted})
    seen = attacker.get(f"{API}/projects")
    assert seen.status_code == 200 and "victim-thesis" not in seen.text
    attacker.close()
    again = TestClient(world.client.app, base_url=BASE_URL, cookies={PRIVATE_COOKIE: issued.group(1)})
    assert [p["name"] for p in again.get(f"{API}/projects").json()["items"]] == ["victim-thesis"]
    again.close()


def test_private_sessions_hide_the_settings(sessions: tuple[Any, dict[str, Person]]) -> None:
    _world, people = sessions
    first = people["first"]
    assert first.client.get("/settings").status_code == 404
    home = first.client.get("/")
    assert "Private session" in home.text and 'href="/settings"' not in home.text
    # the label says what the session is and links to what is kept (About, privacy), never to settings
    assert (
        '<a class="muted account-label session-link" href="/about#privacy" title="Your checks are visible only to this browser.'
        in home.text
    )
    assert ">Private session</a>" in home.text
    assert "Runs on this server." in home.text and "on this computer" not in home.text


def test_the_new_check_form_works_in_a_private_session(sessions: tuple[Any, dict[str, Person]]) -> None:
    world, _people = sessions
    browser = TestClient(world.client.app, base_url=BASE_URL)
    response = web_start_check(browser, [("refs.bib", half_bib())], offline="1", name="mine")
    rid = run_id_of(response)
    world.services.worker.wait(rid, timeout_s=600)
    assert browser.get(f"/runs/{rid}").status_code == 200
    folder = world.client.app.state.tenancy.private_session(
        browser.cookies[PRIVATE_COOKIE], may_create=False
    )[0].folder
    assert (folder / "projects" / "mine").is_dir()
    other = TestClient(world.client.app, base_url=BASE_URL)
    assert other.get(f"/runs/{rid}").status_code == 404
    assert "mine" not in other.get("/").text
    browser.close()
    other.close()
