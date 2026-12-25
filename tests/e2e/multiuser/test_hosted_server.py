"""The hosted server (``citeproof serve`` with private sessions on a public name, as deployed
behind nginx): limits that keep many visitors from getting in each other's way, and the
hardening of the deployed edition.

* One visitor cannot hold the shared run worker: waiting checks start in turns by visitor,
  the whole server has a cap on waiting checks, each check has a time limit, and a check is
  stopped at its next check point when its owner deletes their checks or the server stops.
* Memory, disk and uploads are bounded: finished results are not kept in memory, each
  workspace has a quota, the data volume keeps a free-space floor, and zip archives that
  expand far beyond their size are refused while they are read.
* Sessions end with "Delete my checks now"; forms survive a restart; a run that was running
  when the server stopped is recorded as stopped.
* Headers, logs and answers give visitors nothing they do not need (no paths, no versions of
  the style engines, no tracebacks).
"""

from __future__ import annotations

import io
import logging
import threading
import zipfile
from collections.abc import Iterator
from concurrent.futures import Future
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from citeproof.adapters.clock import FakeClock
from citeproof.adapters.http.ratelimit import GateState, share_pacing_across_runs
from citeproof.adapters.run_guard import guarded, pdf_seconds_left, run_stopped
from citeproof.api.app import ApiSettings, log_server_error, visitor_address
from citeproof.config.models import CiteProofConfig, RunOptions
from citeproof.errors import InputError
from citeproof.formats.reflist import ReflistLimits, limit_problem
from citeproof.pipeline.service_impl import (
    STOP_DELETED,
    STOP_RESTART,
    VISITOR_ADDRESS,
    HostedLimits,
    QueuedRun,
    QueueFullError,
    RunEnvironment,
    RunRequest,
    RunStoppedError,
    RunWorker,
    ServerBusyError,
    _checkpoint,
    _StoppableSleeper,
    check_room,
    stop_interrupted_runs,
)
from citeproof.pipeline.tenancy import PRIVATE_COOKIE, Tenancy
from citeproof.web.uploads import UploadLimits, collect_uploads
from tests.e2e.api_core.helpers import BASE_URL, ApiWorld, isolated_environment, open_world
from tests.e2e.multiuser.helpers import API, Person

pytestmark = pytest.mark.e2e

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
HOST = "citeproof.usask.ca"


@pytest.fixture
def hosted(tmp_path: Path) -> Iterator[ApiWorld]:
    """A hosted server: private sessions kept 2 hours, answering its public name, with the
    limits of a server many people use (free-space floor 0 so the test disk never trips it)."""
    with isolated_environment(tmp_path / "home"):
        settings = ApiSettings(
            workspace=tmp_path / "workspace",
            private_sessions=True,
            session_hours=2,
            allowed_hosts=(HOST,),
            hosted=HostedLimits(min_free_bytes=0),
        )
        world = open_world(tmp_path, settings=settings)
        tenancy(world).clock = FakeClock(NOW)
        try:
            yield world
        finally:
            world.close()
            share_pacing_across_runs(False)


def tenancy(world: ApiWorld) -> Tenancy:
    found: Tenancy = world.client.app.state.tenancy  # type: ignore[attr-defined]
    return found


def browser(world: ApiWorld, base_url: str = BASE_URL) -> Person:
    person = Person(TestClient(world.client.app, base_url=base_url))
    person.client.get("/")
    return person


def project(person: Person, name: str = "paper") -> str:
    made = person.api("POST", f"{API}/projects", json={"name": name})
    assert made.status_code == 201, made.text
    pid: str = made.json()["project_id"]
    return pid


def waiting(worker: RunWorker, owner: str | None, position: int) -> QueuedRun:
    """A job that waits in the worker's queue (never handed to the thread)."""
    job = QueuedRun(
        ticket=f"t{position:05d}", project_id="p" * 16, position=position, owner=owner, future=Future()
    )
    with worker._lock:
        worker._tickets[job.ticket] = job
        worker._pending.append(job)
    return job


# ----------------------------------------------------------------------------- headers
def test_security_headers_of_the_hosted_server(hosted: ApiWorld) -> None:
    page = hosted.client.get("/")
    csp = page.headers["content-security-policy"]
    assert "base-uri 'none'" in csp and "form-action 'self'" in csp and "frame-ancestors 'none'" in csp
    assert page.headers["cross-origin-opener-policy"] == "same-origin"
    assert "camera=()" in page.headers["permissions-policy"]
    assert page.headers["x-content-type-options"] == "nosniff"
    assert page.headers["cache-control"] == "no-store"
    css = hosted.client.get("/static/css/citeproof.css")
    assert css.status_code == 200 and css.headers["cache-control"] == "no-cache"


def test_visitors_see_which_engines_are_available_but_not_their_versions(hosted: ApiWorld) -> None:
    public = browser(hosted, f"https://{HOST}")
    seen = public.api("GET", f"{API}/engines").json()
    for item in (*seen["tools"], *seen["renderers"]):
        assert set(k for k, v in item.items() if v is not None) <= {"name", "available"}
    # the operator, on the server itself (127.0.0.1), sees everything
    local = hosted.client.get(f"{API}/engines").json()
    assert any(t.get("version") or t.get("reason") for t in local["tools"])


def test_health_reports_a_full_disk(hosted: ApiWorld) -> None:
    assert hosted.client.get(f"{API}/health").json()["status"] == "ok"
    tenancy(hosted).hosted = HostedLimits(min_free_bytes=1 << 62)
    answer = hosted.client.get(f"{API}/health")
    assert answer.status_code == 503 and answer.json()["status"] == "degraded"


# ----------------------------------------------------------------------------- queue
def test_waiting_checks_start_in_turns_by_visitor() -> None:
    worker = RunWorker(keep_results=False)
    try:
        heavy = [waiting(worker, "s-heavy", n) for n in (1, 2, 3)]
        light = waiting(worker, "s-light", 4)
        other = waiting(worker, "s-other", 5)
        with worker._lock:
            order = worker._order()
        assert order == [heavy[0], light, other, heavy[1], heavy[2]]
        assert worker.queue_state(light.ticket).ahead == 1
        assert worker.queue_state(heavy[2].ticket).ahead == 4
    finally:
        worker._pending.clear()
        worker.shutdown()


def test_the_whole_server_has_a_cap_on_waiting_checks() -> None:
    worker = RunWorker(keep_results=False, max_pending=2)
    env = RunEnvironment(queue_owner="s-new", queue_limit=3)
    try:
        waiting(worker, "s-a", 1)
        waiting(worker, "s-b", 2)
        with pytest.raises(ServerBusyError, match="the server is busy"), worker.reserve(env):
            pass
    finally:
        worker._pending.clear()
        worker.shutdown()


def _idle_worker(max_pending: int) -> RunWorker:
    """A worker whose queued runs never start (they stay waiting)."""
    worker = RunWorker(keep_results=False, max_pending=max_pending)
    worker._executor.submit = lambda *a, **k: None  # type: ignore[method-assign,assignment]
    return worker


def _request(tmp_path: Path, name: str) -> RunRequest:
    return RunRequest(
        project_root=tmp_path / name, paths=(), config=CiteProofConfig(), options=RunOptions(command="check")
    )


def test_checks_sent_at_the_same_moment_are_counted_once(tmp_path: Path) -> None:
    worker = _idle_worker(30)
    hosted_limits = HostedLimits(min_free_bytes=0)
    visitors = 20
    ready = threading.Barrier(visitors)
    queued = threading.Barrier(visitors)
    refused: list[BaseException] = []

    def visit(n: int) -> None:
        env = RunEnvironment(queue_owner=f"s-{n}", queue_limit=3, hosted=hosted_limits)
        try:
            with worker.reserve(env):
                ready.wait(10)
                worker.enqueue(_request(tmp_path, f"p{n}"), env, reserved=True)
                queued.wait(10)  # every place is still held after its run was queued
        except BaseException as exc:
            refused.append(exc)
            queued.abort()

    try:
        threads = [threading.Thread(target=visit, args=(n,)) for n in range(visitors)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        assert refused == []
        assert len(worker._pending) == visitors and worker._reserved == {}
        # sequential sends still stop at the cap: 10 more fit, the next is refused
        for n in range(visitors, 30):
            env = RunEnvironment(queue_owner=f"s-{n}", queue_limit=3, hosted=hosted_limits)
            with worker.reserve(env):
                worker.enqueue(_request(tmp_path, f"p{n}"), env, reserved=True)
        env = RunEnvironment(queue_owner="s-late", queue_limit=3, hosted=hosted_limits)
        with pytest.raises(ServerBusyError, match="30 checks"), worker.reserve(env):
            pass
    finally:
        worker._pending.clear()
        worker.shutdown()


def test_one_network_address_cannot_fill_the_whole_queue(tmp_path: Path) -> None:
    worker = _idle_worker(30)
    limits = HostedLimits(min_free_bytes=0, max_per_address=2)

    def send(owner: str, address: str | None) -> None:
        env = RunEnvironment(queue_owner=owner, queue_limit=3, hosted=limits)
        token = VISITOR_ADDRESS.set(address)
        try:
            with worker.reserve(env):
                worker.enqueue(_request(tmp_path, owner), env, reserved=True)
        finally:
            VISITOR_ADDRESS.reset(token)

    try:
        send("s-1", "addr-a")
        send("s-2", "addr-a")  # a fresh session from the same address
        with pytest.raises(QueueFullError, match="from your network"):
            send("s-3", "addr-a")
        send("s-4", "addr-b")  # another address is not held up
        send("s-5", None)  # no address passed on (no proxy): no per-address limit
        send("s-6", None)
        send("s-7", None)
        assert worker._reserved_addresses == {}
    finally:
        worker._pending.clear()
        worker.shutdown()


def _scope_request(client: str, header: str | None) -> Any:
    from starlette.requests import Request

    headers = [] if header is None else [(b"x-real-ip", header.encode())]
    return Request({"type": "http", "headers": headers, "client": (client, 5000)})


def test_the_visitor_address_is_trusted_only_from_the_proxy() -> None:
    from_proxy = visitor_address(_scope_request("127.0.0.1", "203.0.113.7"))
    assert from_proxy is not None and "203.0.113.7" not in from_proxy
    # the Docker bridge gateway in front of the container only when named (--trusted-proxy)
    assert visitor_address(_scope_request("172.17.0.1", "203.0.113.7"), ("172.17.0.1",)) == from_proxy
    assert visitor_address(_scope_request("172.17.0.1", "203.0.113.7")) is None
    assert visitor_address(_scope_request("172.17.0.5", "203.0.113.7"), ("172.17.0.1",)) is None
    assert visitor_address(_scope_request("127.0.0.1", "198.51.100.1")) != from_proxy
    assert visitor_address(_scope_request("8.8.8.8", "203.0.113.7")) is None  # not the proxy
    assert visitor_address(_scope_request("127.0.0.1", None)) is None
    assert visitor_address(_scope_request("127.0.0.1", "not an address")) is None


def test_a_busy_server_answers_503_with_retry_after(hosted: ApiWorld) -> None:
    person = browser(hosted)
    hosted.services.worker.max_pending = 0
    try:
        sent = person.client.post(
            "/checks",
            data={"csrf_token": person.csrf("/"), "pasted": "Doe J. A title. 2020."},
            follow_redirects=False,
        )
    finally:
        hosted.services.worker.max_pending = 30
    assert sent.status_code == 503, sent.text
    assert sent.headers["retry-after"] == "120"
    assert "the server is busy" in sent.text


def test_all_pdf_files_of_a_check_share_one_time_budget() -> None:
    assert pdf_seconds_left() is None
    with guarded(lambda: False, pdf_seconds=90.0):
        left = pdf_seconds_left()
        assert left is not None and 0 < left <= 90.0
    assert pdf_seconds_left() is None


def test_a_check_stops_at_its_next_check_point() -> None:
    job = QueuedRun(ticket="t", project_id="p", position=1)
    _checkpoint(job, None)  # nothing asked: it runs on
    sleeper = _StoppableSleeper(FakeClock(NOW), job, None)
    sleeper.sleep(3.0)
    job.stop_reason, _ = STOP_RESTART, job.stop.set()
    with pytest.raises(RunStoppedError, match="restarted"):
        sleeper.sleep(120.0)
    timed = QueuedRun(ticket="u", project_id="p", position=2, deadline=0.0)
    with pytest.raises(RunStoppedError, match="longer than this server allows"):
        _checkpoint(timed, None)


def test_a_check_whose_workspace_is_gone_stops(tmp_path: Path) -> None:
    job = QueuedRun(ticket="t", project_id="p", position=1)
    with pytest.raises(RunStoppedError, match=STOP_DELETED):
        _checkpoint(job, tmp_path / "gone")


def test_the_pdf_reader_sees_the_guard_of_its_thread() -> None:
    assert not run_stopped()
    flag = threading.Event()
    with guarded(flag.is_set):
        assert not run_stopped()
        flag.set()
        assert run_stopped()
    assert not run_stopped()


def test_delete_drops_the_waiting_checks_of_its_owner(hosted: ApiWorld) -> None:
    person = browser(hosted)
    project(person)
    tenant, _ = tenancy(hosted).private_session(person.client.cookies[PRIVATE_COOKIE], may_create=False)
    assert tenant is not None
    worker = hosted.services.worker
    mine = waiting(worker, tenant.tenant_id, 90_001)
    theirs = waiting(worker, "s-someone-else", 90_002)
    try:
        done = person.client.post(
            "/workspace/delete", data={"csrf_token": person.csrf("/workspace/delete")}, follow_redirects=False
        )
        assert done.status_code == 303, done.text
        assert isinstance(mine.future.exception(timeout=1), RunStoppedError)  # type: ignore[union-attr]
        assert not theirs.future.done()  # type: ignore[union-attr]
        assert done.headers["clear-site-data"] == '"cache", "cookies", "storage"'
    finally:
        with worker._lock:
            worker._pending.clear()


def test_finished_results_are_not_kept_in_memory(hosted: ApiWorld) -> None:
    worker = hosted.services.worker
    assert worker.keep_results is False and worker.max_pending == HostedLimits().max_pending


# ----------------------------------------------------------------------------- sessions
def test_a_deleted_session_is_never_accepted_again(hosted: ApiWorld) -> None:
    person = browser(hosted)
    project(person)
    old = person.client.cookies[PRIVATE_COOKIE]
    done = person.client.post(
        "/workspace/delete", data={"csrf_token": person.csrf("/workspace/delete")}, follow_redirects=False
    )
    assert done.status_code == 303
    replay = TestClient(hosted.client.app, base_url=BASE_URL, cookies={PRIVATE_COOKIE: old})
    first = replay.get("/")
    new = [h for h in first.headers.get_list("set-cookie") if h.startswith(f"{PRIVATE_COOKIE}=")]
    assert len(new) == 1 and old not in new[0]  # a new, empty session instead
    stale = TestClient(hosted.client.app, base_url=BASE_URL, cookies={PRIVATE_COOKIE: old})
    assert stale.get(f"{API}/projects").json()["items"] == []
    for client in (replay, stale, person.client):
        client.close()


def test_forms_survive_a_restart(tmp_path: Path) -> None:
    with isolated_environment(tmp_path / "home"):
        settings = ApiSettings(workspace=tmp_path / "workspace", private_sessions=True, session_hours=2)
        first = open_world(tmp_path, settings=settings)
        key = first.client.app.state.web_csrf_secret  # type: ignore[attr-defined]
        first.close()
        second = open_world(tmp_path, settings=settings)
        try:
            assert second.client.app.state.web_csrf_secret == key  # type: ignore[attr-defined]
        finally:
            second.close()


def test_a_check_running_when_the_server_stopped_is_recorded_as_stopped(hosted: ApiWorld) -> None:
    person = browser(hosted)
    pid = project(person)
    tenant, _ = tenancy(hosted).private_session(person.client.cookies[PRIVATE_COOKIE], may_create=False)
    assert tenant is not None
    services = tenancy(hosted).services_for(tenant, write=True)
    root = services.registry.root(pid)
    from citeproof.pipeline.service_impl import _project_store

    with _project_store(root, FakeClock(NOW)) as store:
        store.set_project(pid, "paper", root.as_posix())
        run = store.start_run(
            command="check",
            mode=_mode(),
            config_hash="0" * 64,
            rules_hash="0" * 64,
            as_of_date="2026-12-20",
        )
    assert stop_interrupted_runs(root.parent, FakeClock(NOW)) == 1
    status = services.runs.runs(pid)[0]
    assert status.status == "failed" and status.error_message is not None
    assert "restarted" in status.error_message
    assert run


def _mode() -> Any:
    from citeproof.model.enums import RunMode

    return RunMode.OFFLINE


# ----------------------------------------------------------------------------- limits
def test_quota_and_free_space_floor(tmp_path: Path) -> None:
    folder = tmp_path / "s"
    (folder / "projects" / "a").mkdir(parents=True)
    (folder / "projects" / "a" / "big.bin").write_bytes(b"x" * 4096)
    env = RunEnvironment(
        hosted=HostedLimits(min_free_bytes=0, max_workspace_bytes=5000), workspace_folder=folder
    )
    check_room(env, adding=100)
    with pytest.raises(InputError, match="would hold more than"):
        check_room(env, adding=2000)
    with pytest.raises(InputError, match="at most 1"):
        check_room(replace(env, hosted=HostedLimits(min_free_bytes=0, max_projects=1)), new_project=True)
    with pytest.raises(ServerBusyError, match="storage is nearly full"):
        check_room(replace(env, hosted=HostedLimits(min_free_bytes=1 << 62)))


def test_a_zip_that_expands_far_beyond_its_size_is_refused() -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("paper/refs.bib", "%" * (8 * 1024 * 1024))
    with pytest.raises(InputError, match="times its compressed size"):
        collect_uploads([("bomb.zip", buf.getvalue())])


def test_the_upload_limit_message_names_the_real_limit() -> None:
    limits = UploadLimits(max_total_bytes=10 * 1024 * 1024)
    files = [
        ("a.bib", b"@misc{a,}" + b" " * (6 * 1024 * 1024)),
        ("b.bib", b"@misc{b,}" + b" " * (6 * 1024 * 1024)),
    ]
    with pytest.raises(InputError, match="limit of 10 MiB for one check"):
        collect_uploads(files, limits)


def test_the_list_limit_counts_what_was_sent() -> None:
    limits = ReflistLimits(max_references=500, max_chars=100)
    assert limit_problem("x" * 100 + "\n", limits) is None
    problem = limit_problem("x" * 101 + "\n", limits)
    assert problem is not None and "The list has 101 characters" in problem


def test_deeply_nested_rules_are_refused_cleanly(hosted: ApiWorld) -> None:
    body = "a: " + "[" * 5000 + "]" * 5000
    answer = hosted.client.post(f"{API}/rules/validate", json={"text": body})
    assert answer.status_code in (200, 400, 422), answer.text
    assert "too deeply nested" in answer.text


def test_a_form_without_its_cookie_is_refused_before_its_body_is_read(hosted: ApiWorld) -> None:
    fresh = TestClient(hosted.client.app, base_url=BASE_URL)
    answer = fresh.post("/checks", files={"files": ("refs.bib", b"@misc{a,}")}, data={"csrf_token": "0" * 64})
    assert answer.status_code == 403 and "This form has expired" in answer.text
    fresh.close()


def test_project_folders_are_shown_without_server_paths(hosted: ApiWorld) -> None:
    person = browser(hosted)
    pid = project(person)
    listed = person.api("GET", f"{API}/projects").json()["items"]
    assert listed[0]["root"] == "projects/paper"
    page = person.client.get(f"/projects/{pid}")
    assert ".sessions" not in page.text and "<dt>Folder</dt>" not in page.text


def test_registry_pacing_is_shared_by_the_runs_of_a_hosted_server(hosted: ApiWorld) -> None:
    from citeproof.providers.base import RateLimitPolicy

    policy = RateLimitPolicy(min_interval_ms=200)
    one, two = GateState("crossref", policy), GateState("crossref", policy)
    one.blocked_until = 1234.0
    assert two.blocked_until == 1234.0
    share_pacing_across_runs(False)
    alone = GateState("crossref", policy)
    assert alone.blocked_until != 1234.0


# ----------------------------------------------------------------------------- logs
def test_server_errors_are_logged_without_the_visitors_data(
    hosted: ApiWorld, caplog: pytest.LogCaptureFixture
) -> None:
    from starlette.requests import Request

    request = Request(
        {"type": "http", "method": "POST", "path": "/checks", "headers": [], "query_string": b""}
    )
    with caplog.at_level(logging.ERROR, logger="citeproof.server"):
        incident = log_server_error(request, ValueError("cannot parse 'LOGPROBE zebra stripes'"))
    assert incident in caplog.text and "ValueError" in caplog.text
    assert "LOGPROBE" not in caplog.text


def test_the_documented_key_check_prints_every_registry(hosted: ApiWorld) -> None:
    """deploy/README.md and citeproof.env.example tell the operator to pipe the providers list
    into one python3 command; it must print a line per registry from a real answer."""
    import shlex
    import subprocess
    import sys

    deploy = Path(__file__).resolve().parents[3] / "deploy"
    answer = hosted.client.get(f"{API}/providers")
    assert answer.status_code == 200
    for doc in (deploy / "README.md", deploy / "citeproof.env.example"):
        found = [
            line.split("/api/v1/providers | ", 1)[1]
            for line in doc.read_text(encoding="utf-8").splitlines()
            if "/api/v1/providers | " in line
        ]
        assert len(found) == 1, doc
        argv = shlex.split(found[0])
        assert argv[:2] == ["python3", "-c"]
        out = subprocess.run(
            [sys.executable, "-I", "-c", argv[2]], input=answer.content, capture_output=True, check=True
        ).stdout.decode()
        lines = out.splitlines()
        assert lines and len(lines) == len(answer.json()["items"])
        assert any(line.startswith("openalex key: ") and " email: " in line for line in lines), out


def test_the_delete_page_counts_waiting_checks(hosted: ApiWorld) -> None:
    person = browser(hosted)
    project(person)
    tenant, _ = tenancy(hosted).private_session(person.client.cookies[PRIVATE_COOKIE], may_create=False)
    assert tenant is not None
    worker = hosted.services.worker
    jobs = [waiting(worker, tenant.tenant_id, 90_101), waiting(worker, tenant.tenant_id, 90_102)]
    try:
        page = person.client.get("/workspace/delete").text
        assert "<strong>2 checks</strong>" in page
        assert "2 of your checks are still waiting or running. They are stopped first" in page
        with worker._lock:
            worker._pending.remove(jobs[1])
        jobs[1].future.set_result(None)  # type: ignore[union-attr,arg-type]
        page = person.client.get("/workspace/delete").text
        assert "One of your checks is still waiting or running." in page
    finally:
        with worker._lock:
            worker._pending.clear()
