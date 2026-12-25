"""Counting on the hosted server (``citeproof serve --usage-dir``), through the app: which
requests count, the countries of visits and checks from the proxy's ``X-Real-IP``, the live
parts of the website, the totals kept by a new app on the same folder, and a server without
``--usage-dir`` that writes nothing and shows the website as built."""

from __future__ import annotations

import json
import socket
import time
from collections.abc import Iterator
from concurrent.futures import Future
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from citeproof.adapters.usage_store import USAGE_FILE, read_totals
from citeproof.api.app import ApiSettings, create_app
from citeproof.errors import UsageError
from citeproof.pipeline.service_impl import HostedLimits, QueuedRun, RunWorker
from citeproof.pipeline.usage import UsageCounter
from tests.e2e.api_core.helpers import isolated_environment
from tests.e2e.multiuser.helpers import API, BIB
from tests.e2e.web_more.test_site_serving import ORIGIN, write_site
from tests.golden.verify_bib import scenario as verify_bib
from tests.support.mmdb_writer import country_database

# Counting needs POSIX file locks (the public server runs on Linux); on Windows it is off.
pytestmark = [pytest.mark.e2e, pytest.mark.posix]

HOST = "citeproof.usask.ca"
CHROME = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
FIREFOX = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0"
NAVIGATE = {"sec-fetch-dest": "document", "sec-fetch-mode": "navigate", "user-agent": CHROME}
#: Global addresses (the documentation ranges are not global, so they have no country).
NETWORKS = {"24.64.1.0/24": "CA", "85.16.2.0/24": "DE", "49.36.3.0/24": "IN"}
PRIVACY = (
    b'<!DOCTYPE html><title>Privacy</title><main><h2 id="counting-on-this-website">Counting</h2>'
    b"<!--citeproof:counting-privacy--><p>The server logs no visitor's address and no request, "
    b"and it counts no visits.</p><!--/citeproof:counting-privacy--></main>\n"
)


def _site(folder: Path) -> Path:
    write_site(folder)
    (folder / "privacy.html").write_bytes(PRIVACY)
    return folder


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Counting opens no connection (the checks run offline)."""

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError(f"a network connection was opened: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


@pytest.fixture(autouse=True)
def _fresh_numbers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("citeproof.api.app.USAGE_SUMMARY_S", 0.0)


@contextmanager
def served(
    tmp_path: Path,
    *,
    usage: bool = True,
    database: bool = True,
    peer: str = "127.0.0.1",
    proxies: tuple[str, ...] = (),
) -> Iterator[TestClient]:
    folder = tmp_path / "usage"
    if usage:
        folder.mkdir(parents=True, exist_ok=True)
        if database:
            country_database(folder / "dbip-country-lite.mmdb", NETWORKS)
    with isolated_environment(tmp_path / "home"):
        settings = ApiSettings(
            workspace=tmp_path / "workspace",
            private_sessions=True,
            session_hours=2,
            allowed_hosts=(HOST,),
            secure_cookies=True,
            hosted=HostedLimits(min_free_bytes=0),
            site_dir=_site(tmp_path / "site"),
            usage_dir=folder if usage else None,
            offline=True,
            trusted_proxies=proxies,
        )
        app = create_app(settings)
        # the proxy in front of the server: a loopback peer that sets X-Real-IP
        with TestClient(app, base_url=ORIGIN, client=(peer, 5000)) as client:
            yield client


def counter_of(client: TestClient) -> UsageCounter:
    counter = client.app.state.usage  # type: ignore[attr-defined]
    assert isinstance(counter, UsageCounter)
    return counter


def visit(client: TestClient, path: str, ip: str, **headers: str) -> int:
    status: int = client.get(path, headers={**NAVIGATE, "x-real-ip": ip, **headers}).status_code
    return status


def wait_finished(counter: UsageCounter, finished: int) -> None:
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        snap = counter.snapshot()
        if (
            snap is not None
            and sum(d.checks_finished + d.checks_failed for d in snap.days.values()) >= finished
        ):
            return
        time.sleep(0.05)
    raise AssertionError("the checks did not end")


def web_check(client: TestClient, ip: str, **headers: str) -> None:
    page = client.get("/", headers={"x-real-ip": ip})
    token = page.text.split('name="csrf_token" value="', 1)[1][:64]
    sent = client.post(
        "/checks",
        data={"csrf_token": token, "offline": "1"},
        files=[("files", ("refs.bib", BIB, "application/octet-stream"))],
        headers={"x-real-ip": ip, **headers},
        follow_redirects=False,
    )
    assert sent.status_code == 303, sent.text


def api_check(client: TestClient, ip: str) -> None:
    headers = {"x-real-ip": ip}
    made = client.post(f"{API}/projects", json={"name": "paper"}, headers=headers)
    assert made.status_code == 201, made.text
    pid = made.json()["project_id"]
    up = client.post(
        f"{API}/projects/{pid}/inputs", files=[("files", ("refs.bib", BIB, "text/x-bibtex"))], headers=headers
    )
    assert up.status_code == 201, up.text
    run = client.post(
        f"{API}/projects/{pid}/runs", json={"command": "check", "as_of": verify_bib.AS_OF}, headers=headers
    )
    assert run.status_code == 202, run.text


def test_what_counts_and_what_does_not(tmp_path: Path) -> None:
    with served(tmp_path) as client:
        counter = counter_of(client)
        assert counter.enabled and counter.countries is not None
        # counted: a browser opening the checker, the About page and a website page
        assert visit(client, "/", "24.64.1.7") == 200
        assert visit(client, "/about", "24.64.1.7") == 200
        assert visit(client, "/faq.html", "24.64.1.7") == 200
        assert visit(client, "/faq.html", "24.64.1.7") == 200  # the same visitor, again
        assert visit(client, "/faq.html", "85.16.2.9", **{"user-agent": FIREFOX}) == 200
        assert visit(client, "/guides.html", "2001:db8:1:2::1") == 200  # no country: ZZ
        # not counted
        assert client.head("/faq.html", headers={**NAVIGATE, "x-real-ip": "49.36.3.1"}).status_code == 200
        assert visit(client, "/faq.html", "49.36.3.1", **{"user-agent": "curl/8.5.0"}) == 200
        bot = "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"
        assert visit(client, "/faq.html", "49.36.3.1", **{"user-agent": bot}) == 200
        assert visit(client, "/faq.html", "49.36.3.1", **{"sec-purpose": "prefetch"}) == 200
        assert visit(client, "/faq.html", "49.36.3.1", **{"sec-gpc": "1"}) == 200
        assert visit(client, "/faq.html", "49.36.3.1", **{"sec-fetch-dest": "iframe"}) == 200
        assert (
            client.get("/faq.html", headers={"user-agent": CHROME, "x-real-ip": "49.36.3.1"}).status_code
            == 200
        )
        for path in (
            "/health",
            "/robots.txt",
            "/sitemap.xml",
            "/assets/site.css",
            "/browser/",
            "/faq.html.md",
        ):
            assert visit(client, path, "49.36.3.1") in (200, 404), path
        assert visit(client, "/no-such-page.html", "49.36.3.1") == 404
        assert client.get("/api/v1/usage", headers={**NAVIGATE, "x-real-ip": "49.36.3.1"}).status_code == 200
        snap = counter.snapshot()
        assert snap is not None and len(snap.days) == 1
        (day,) = snap.days.values()
        assert day.page_views == 5
        assert day.visits == 3
        assert day.visit_countries == {"CA": 1, "DE": 1, "ZZ": 1}
        assert day.pages == {"/": 1, "/about": 1, "/faq.html": 2, "/guides.html": 1}
        assert day.geo == "2025-12"


def test_checks_count_with_the_country_of_the_request(tmp_path: Path, next_day: None) -> None:
    with served(tmp_path) as client:
        counter = counter_of(client)
        web_check(client, "24.64.1.20")
        web_check(client, "49.36.3.20", **{"sec-gpc": "1"})  # counted without a country
        api_check(client, "85.16.2.20")
        wait_finished(counter, 3)
        counter.flush()
        totals = read_totals(tmp_path / "usage")
        assert totals is not None
        (day,) = totals.days.values()
        assert day.checks_started == 3 and day.checks_api == 1
        assert day.checks_finished + day.checks_failed == 3 and day.checks_finished == 3
        assert day.check_countries == {"CA": 1, "DE": 1, "ZZ": 1}
        assert day.visits == 0  # forms and the API are not page visits
        body = client.get("/api/v1/usage").json()
        assert body["totals"]["checks_started"] == 3 and body["totals"]["checks_finished"] == 3
        assert body["countries"] == {"visits": 0, "checks": 2}
        assert body["unknown"]["checks"] == 1
        assert body["geo_source"] == "IP to Country Lite by DB-IP, 2025-12"


def test_the_privacy_page_says_what_is_counted(tmp_path: Path) -> None:
    with served(tmp_path) as client:
        first = client.get("/privacy.html")
        assert first.status_code == 200
        text = first.text
        assert "counts no visits" not in text
        assert "<!--citeproof:counting-privacy-->" in text and "<!--/citeproof:counting-privacy-->" in text
        assert "This server counts how much it is used, as daily totals" in text
        # checks are counted however they are started; REST API requests are not page views
        assert "Checks are counted however they are started: the web form, the REST API or a script." in text
        assert "the REST API, error pages" not in text
        assert "checks started (also how many through the REST API)" in text
        assert "month of the country database used" in text
        assert "up to the end of the previous UTC day, never the current day" in text
        assert 'href="https://db-ip.com"' in text and "CC BY 4.0" in text
        assert "<script" not in text and "set-cookie" not in {k.lower() for k in first.headers}
        built = client.app.state.site.files["/privacy.html"].etag  # type: ignore[attr-defined]
        assert first.headers["etag"] != built  # the ETag of what was answered
        assert client.get("/privacy.html", headers={"if-none-match": built}).status_code == 200
        assert (
            client.get("/privacy.html", headers={"if-none-match": first.headers["etag"]}).status_code == 304
        )


def test_without_a_country_database_there_is_no_attribution(tmp_path: Path) -> None:
    with served(tmp_path, database=False) as client:
        counter = counter_of(client)
        assert counter.countries is None
        visit(client, "/faq.html", "24.64.1.7")
        text = client.get("/privacy.html").text
        assert "This server counts how much it is used" in text
        assert "db-ip.com" not in text
        snap = counter.snapshot()
        assert snap is not None
        (day,) = snap.days.values()
        assert day.visit_countries == {"ZZ": 1} and day.geo is None


def test_the_country_is_looked_up_only_for_an_accepted_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deleting checks, creating a project or uploading a file never has the address looked
    up: only a check the run queue accepts does."""
    with served(tmp_path) as client:
        counter = counter_of(client)
        looked: list[object] = []
        real = counter.country_of

        def country_of(address: object) -> str:
            looked.append(address)
            return real(address)  # type: ignore[arg-type]

        monkeypatch.setattr(counter, "country_of", country_of)
        headers = {"x-real-ip": "24.64.1.30"}
        made = client.post(f"{API}/projects", json={"name": "paper"}, headers=headers)
        assert made.status_code == 201
        pid = made.json()["project_id"]
        up = client.post(
            f"{API}/projects/{pid}/inputs",
            files=[("files", ("refs.bib", BIB, "text/x-bibtex"))],
            headers=headers,
        )
        assert up.status_code == 201
        assert looked == []
        run = client.post(
            f"{API}/projects/{pid}/runs",
            json={"command": "check", "as_of": verify_bib.AS_OF},
            headers=headers,
        )
        assert run.status_code == 202
        wait_finished(counter, 1)
        assert len(looked) == 1
        assert client.delete(f"{API}/workspace", headers=headers).status_code in (200, 204)
        assert len(looked) == 1


def test_a_private_peer_cannot_claim_an_address(tmp_path: Path) -> None:
    """Without --trusted-proxy only loopback passes on X-Real-IP: a host of the same network
    (or another container on the bridge) counts nothing, whatever address it claims."""
    with served(tmp_path, peer="10.20.30.40") as client:
        for n in range(20):
            assert visit(client, "/faq.html", f"24.64.1.{n}") == 200
        assert counter_of(client).snapshot() is None
    with served(tmp_path / "named", peer="10.20.30.40", proxies=("10.20.30.40",)) as client:
        assert visit(client, "/faq.html", "24.64.1.7") == 200
        snap = counter_of(client).snapshot()
        assert snap is not None and sum(d.visits for d in snap.days.values()) == 1


def test_today_is_published_only_after_it_ends(tmp_path: Path) -> None:
    """A visit or a check is never visible in the public numbers on the day it happens."""
    with served(tmp_path) as client:
        counter = counter_of(client)
        visit(client, "/", "24.64.1.7")
        api_check(client, "85.16.2.20")
        wait_finished(counter, 1)
        body = client.get("/api/v1/usage").json()
        assert body["available"] is True and body["days_counted"] == 0
        assert body["totals"] == {"visits": 0, "page_views": 0, "checks_started": 0, "checks_finished": 0}
        assert body["visits_by_continent"] == [] and body["checks_by_continent"] == []
        assert body["read_at"].endswith("T00:00:00Z")


def test_a_new_server_on_the_same_folder_keeps_the_totals(tmp_path: Path, next_day: None) -> None:
    with served(tmp_path) as client:
        visit(client, "/", "24.64.1.7")
        visit(client, "/faq.html", "85.16.2.9")
    # the shutdown wrote the totals
    stored = json.loads((tmp_path / "usage" / USAGE_FILE).read_text(encoding="utf-8"))
    (day,) = stored["days"].values()
    assert day["visits"] == 2 and day["page_views"] == 2
    with served(tmp_path) as client:
        assert client.get("/api/v1/usage").json()["totals"]["visits"] == 2
        visit(client, "/", "24.64.1.7")  # the key of the day is new: counted again
    totals = read_totals(tmp_path / "usage")
    assert totals is not None
    (again,) = totals.days.values()
    assert again.visits == 3 and again.visit_countries == {"CA": 2, "DE": 1}


def test_a_server_without_usage_dir_counts_nothing(tmp_path: Path) -> None:
    with served(tmp_path, usage=False) as client:
        assert client.app.state.usage is None  # type: ignore[attr-defined]
        visit(client, "/faq.html", "24.64.1.7")
        privacy = client.get("/privacy.html")
        assert privacy.content == PRIVACY
        assert client.get("/api/v1/usage").json() == {"format": 1, "counting": False}
    assert not (tmp_path / "usage").exists()
    assert not list(tmp_path.rglob(USAGE_FILE))


def test_usage_dir_needs_the_hosted_server(tmp_path: Path) -> None:
    (tmp_path / "usage").mkdir()
    with isolated_environment(tmp_path / "home"), pytest.raises(UsageError):
        create_app(ApiSettings(workspace=tmp_path / "workspace", usage_dir=tmp_path / "usage"))


def test_a_check_stopped_by_a_restart_counts_as_failed_or_stopped(tmp_path: Path, next_day: None) -> None:
    with served(tmp_path) as client:
        worker = client.app.state.services.worker  # type: ignore[attr-defined]
        assert isinstance(worker, RunWorker) and worker.usage is counter_of(client)
        # a check accepted from Canada that still waits when the server stops
        job = QueuedRun(ticket="t00001", project_id="p" * 16, position=1, owner="s-a", future=Future())
        job.country = "CA"
        with worker._lock:
            worker._tickets[job.ticket] = job
            worker._pending.append(job)
    totals = read_totals(tmp_path / "usage")
    assert totals is not None
    (day,) = totals.days.values()
    assert day.checks_failed == 1 and day.checks_finished == 0 and day.check_countries == {}


def test_the_checks_stop_before_the_totals_are_written_at_shutdown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []
    stop, close = RunWorker.shutdown, UsageCounter.close

    def shutdown(self: RunWorker) -> None:
        order.append("checks stopped")
        stop(self)

    def written(self: UsageCounter) -> None:
        order.append("totals written")
        close(self)

    monkeypatch.setattr(RunWorker, "shutdown", shutdown)
    monkeypatch.setattr(UsageCounter, "close", written)
    with served(tmp_path):
        pass
    assert order == ["checks stopped", "totals written"]
