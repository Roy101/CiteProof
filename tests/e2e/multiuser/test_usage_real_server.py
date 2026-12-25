"""The real ``citeproof serve --usage-dir`` behind a proxy that sets ``X-Real-IP``: browsers
and automated clients from several countries (a small country database written by the test),
checks through the forms and the REST API, the totals written when the server stops and kept
by the next server, and not one address or user-agent string anywhere in the data folder, the
workspace or the server's output."""

from __future__ import annotations

import ipaddress
import json
import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest

from citeproof.adapters.usage_store import USAGE_FILE, read_totals
from tests.e2e.cli_core.helpers import isolated_env
from tests.e2e.multiuser.helpers import API, BIB
from tests.e2e.web_more.test_site_serving import write_site
from tests.golden.verify_bib import scenario as verify_bib
from tests.support.mmdb_writer import country_database

pytestmark = [pytest.mark.e2e, pytest.mark.slow, pytest.mark.posix]

ROOT = Path(__file__).resolve().parents[3]
HOST = "citeproof.usask.ca"
NETWORKS = {
    "24.64.0.0/16": "CA",
    "85.16.0.0/16": "DE",
    "49.36.0.0/16": "IN",
    "177.10.0.0/16": "BR",
    "2a02:8100::/32": "DE",
}
CHROME = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
FIREFOX = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0"
SAFARI = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) "
    "Version/18.1 Safari/605.1.15"
)
BOTS = (
    "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
    "Mozilla/5.0 (compatible; bingbot/2.0; +http://www.bing.com/bingbot.htm)",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) HeadlessChrome/131.0.0.0 Safari/537.36",
    "python-requests/2.32.3",
    "curl/8.5.0",
)
#: Distinctive parts of every user-agent string sent: none may be stored or printed.
UA_PARTS = (
    "Chrome/131",
    "Firefox/133",
    "Version/18.1",
    "Googlebot",
    "bingbot",
    "HeadlessChrome",
    "python-requests",
    "curl/",
)
PEOPLE = {  # address: (user agent, country)
    "24.64.10.11": (CHROME, "CA"),
    "24.64.99.7": (SAFARI, "CA"),
    "85.16.4.200": (FIREFOX, "DE"),
    "2a02:8100:1234:5678::42": (CHROME, "DE"),
    "49.36.250.3": (FIREFOX, "IN"),
    "177.10.8.9": (CHROME, "BR"),
}
#: Addresses that only automated clients use, and one that only opens files.
CRAWLERS = ("66.249.66.1", "157.55.39.10", "52.167.144.20")


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


@dataclass
class Run:
    proc: subprocess.Popen[bytes]
    port: int
    out: Path
    err: Path

    def client(self, ip: str | None = None, ua: str | None = None, **headers: str) -> httpx.Client:
        sent = {"host": HOST, **headers}
        if ip is not None:
            sent["x-real-ip"] = ip
        if ua is not None:
            sent["user-agent"] = ua
        return httpx.Client(base_url=f"http://127.0.0.1:{self.port}", headers=sent, timeout=60)


@contextmanager
def server(tmp_path: Path) -> Iterator[Run]:
    port = _free_port()
    env = isolated_env(tmp_path / "home")
    env["PYTHONPATH"] = os.pathsep.join(
        [str(ROOT / "src"), str(ROOT / "bench" / "src"), env.get("PYTHONPATH", "")]
    )
    n = len(list(tmp_path.glob("server-*.out")))
    out, err = tmp_path / f"server-{n}.out", tmp_path / f"server-{n}.err"
    args = [
        sys.executable,
        "-m",
        "citeproof",
        "serve",
        "--offline",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--allowed-host",
        HOST,
        "--private-sessions",
        "--session-hours",
        "2",
        "--workspace",
        str(tmp_path / "workspace"),
        "--site-dir",
        str(tmp_path / "site"),
        "--usage-dir",
        str(tmp_path / "data" / "usage"),
    ]
    with out.open("wb") as o, err.open("wb") as e:
        proc = subprocess.Popen(args, cwd=tmp_path, env=env, stdout=o, stderr=e)
    run = Run(proc, port, out, err)
    try:
        deadline = time.monotonic() + 60
        with run.client() as c:
            while True:
                try:
                    if c.get(f"{API}/health").status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                if proc.poll() is not None or time.monotonic() > deadline:
                    raise AssertionError(f"the server did not start: {err.read_text(errors='replace')}")
                time.sleep(0.2)
        yield run
    finally:
        if proc.poll() is None:
            proc.send_signal(signal.SIGINT)  # a graceful stop: the totals are written
            try:
                proc.wait(timeout=60)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def _navigate(run: Run, ip: str, ua: str, paths: tuple[str, ...], **headers: str) -> None:
    nav = {"sec-fetch-dest": "document", "sec-fetch-mode": "navigate", **headers}
    with run.client(ip, ua, **nav) as c:
        for path in paths:
            assert c.get(path).status_code == 200, path


def _crawl(run: Run) -> None:
    pages = ("/", "/about", "/faq.html", "/guides.html", "/robots.txt", "/sitemap.xml")
    for ip, ua in zip(CRAWLERS * 2, BOTS, strict=False):
        with run.client(ip, ua) as c:  # no navigation headers, as crawlers send
            for path in pages:
                c.get(path)
        with run.client(ip, ua, **{"sec-fetch-dest": "document", "sec-fetch-mode": "navigate"}) as c:
            for path in pages:
                c.get(path)
    # a browser that only loads files and asks HEAD
    with run.client(
        "85.16.4.200", FIREFOX, **{"sec-fetch-dest": "document", "sec-fetch-mode": "navigate"}
    ) as c:
        for path in ("/assets/site.css", "/browser/", "/faq.html.md", "/no-such-page.html"):
            c.get(path)
        c.head("/guides.html")
    # a browser that asks not to be counted
    _navigate(run, "177.10.8.10", CHROME, ("/", "/faq.html"), **{"sec-gpc": "1"})


def _api_check(run: Run, ip: str, ua: str) -> tuple[httpx.Client, str]:
    c = run.client(ip, ua)
    c.get("/")  # the private session's cookie
    made = c.post(f"{API}/projects", json={"name": "paper"})
    assert made.status_code == 201, made.text
    pid = made.json()["project_id"]
    up = c.post(f"{API}/projects/{pid}/inputs", files=[("files", ("refs.bib", BIB, "text/x-bibtex"))])
    assert up.status_code == 201, up.text
    started = c.post(f"{API}/projects/{pid}/runs", json={"command": "check", "as_of": verify_bib.AS_OF})
    assert started.status_code == 202, started.text
    rid: str = started.json()["run_id"]
    return c, rid


def _wait(runs: list[tuple[httpx.Client, str]]) -> None:
    deadline = time.monotonic() + 600
    for c, rid in runs:
        while True:
            status = c.get(f"{API}/runs/{rid}").json()["status"]
            if status != "running":
                assert status == "finished", status
                break
            assert time.monotonic() < deadline, "the check did not end"
            time.sleep(0.1)
        c.close()
    time.sleep(1.0)  # the count of a finished check follows its record


def _ip_forms(text: str) -> set[bytes]:
    ip = ipaddress.ip_address(text)
    forms = {str(ip), ip.exploded, ip.packed.hex(), str(int(ip))}
    if ip.version == 6:
        net = ipaddress.ip_network(f"{ip}/64", strict=False)
        forms |= {str(net), str(net.network_address).rstrip(":"), ip.exploded[:19]}
    else:
        forms |= {".".join(text.split(".")[:3]) + ".", f"::ffff:{ip}"}
    return {f.encode() for f in forms}


def _scan(folders: list[Path]) -> list[str]:
    found: list[str] = []
    needles = {f: ip for ip in (*PEOPLE, *CRAWLERS, "177.10.8.10") for f in _ip_forms(ip)}
    needles.update({part.encode(): part for part in UA_PARTS})
    for folder in folders:
        for path in folder.rglob("*"):
            if not path.is_file():
                continue
            data = path.read_bytes()
            low = data.lower()
            for needle, what in needles.items():
                if needle.lower() in low:
                    found.append(f"{path.relative_to(folder.parent)}: {what} ({needle!r})")
            if path.suffix != ".mmdb":  # the country database holds networks, written by this test
                for ip in (*PEOPLE, *CRAWLERS):
                    if ipaddress.ip_address(ip).packed in data:
                        found.append(f"{path.name}: {ip} (packed)")
    return found


def test_counting_on_the_real_server(tmp_path: Path) -> None:
    pytest.importorskip("uvicorn")
    pytest.importorskip("maxminddb")
    site = write_site(tmp_path / "site")
    assert site.is_dir()
    usage = tmp_path / "data" / "usage"
    usage.mkdir(parents=True)
    (tmp_path / "workspace").mkdir()
    country_database(usage / "dbip-country-lite.mmdb", NETWORKS)

    with server(tmp_path) as run:
        with run.client() as c:
            first = c.get(f"{API}/usage")
        # nothing counted or written yet (the public numbers are then kept for a minute)
        assert first.json() == {"format": 1, "counting": True, "available": False}
        assert first.headers["x-robots-tag"] == "noindex" and "set-cookie" not in first.headers
        for ip, (ua, _country) in PEOPLE.items():
            _navigate(run, ip, ua, ("/", "/about", "/faq.html"))
            _navigate(run, ip, ua, ("/faq.html",))  # again on the same day: one visit
        _crawl(run)
        checks = [_api_check(run, ip, ua) for ip, (ua, _c) in list(PEOPLE.items())[:3]]
        _wait(checks)

    assert run.proc.returncode is not None
    stored = json.loads((usage / USAGE_FILE).read_text(encoding="utf-8"))
    (day,) = stored["days"].values()
    assert day["visits"] == 6
    assert day["page_views"] == 6 * 3
    assert day["visit_countries"] == {"BR": 1, "CA": 2, "DE": 2, "IN": 1}
    assert day["pages"] == {"/": 6, "/about": 6, "/faq.html": 6}
    assert day["checks_started"] == 3 and day["checks_finished"] == 3 and day["checks_failed"] == 0
    assert day["checks_api"] == 3
    assert day["check_countries"] == {"CA": 2, "DE": 1}
    assert day["geo"] == "2025-12" and day["capped"] is False
    assert (usage / USAGE_FILE).stat().st_mode & 0o777 == 0o600

    # a new server on the same folder: the totals are kept and added to
    with server(tmp_path) as run:
        with run.client() as c:
            kept = c.get(f"{API}/usage").json()
        # the totals were read back, but today is published only after it ends (the file
        # below shows they are kept and added to)
        assert kept["available"] is True and kept["days_counted"] == 0
        assert kept["totals"] == {"visits": 0, "page_views": 0, "checks_started": 0, "checks_finished": 0}
        assert kept["countries"] == {"visits": 0, "checks": 0}
        assert kept["visits_by_continent"] == [] and kept["geo_source"] is None
        _navigate(run, "49.36.250.3", FIREFOX, ("/guides.html",))
        _navigate(run, "85.16.77.1", SAFARI, ("/",))
        _crawl(run)
        _wait([_api_check(run, "177.10.8.9", CHROME)])

    totals = read_totals(usage)
    assert totals is not None
    (again,) = totals.days.values()
    assert again.visits == 8 and again.page_views == 20
    assert again.visit_countries == {"BR": 1, "CA": 2, "DE": 3, "IN": 2}
    assert again.checks_started == 4 and again.checks_finished == 4
    assert again.check_countries == {"BR": 1, "CA": 2, "DE": 1}

    # not one address or user-agent string: the data folder, the workspace, the server output
    assert sorted(p.name for p in usage.iterdir()) == [
        "dbip-country-lite.mmdb",
        "usage.json",
        "usage.lock",
        "usage.server.lock",
    ]
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    for log in tmp_path.glob("server-*.*"):
        log.rename(outputs / log.name)
    leaks = _scan([tmp_path / "data", tmp_path / "workspace", outputs])
    assert not leaks, leaks


@pytest.mark.parametrize(
    "leak",
    [
        b"24.64.10.11",
        b"2a02:8100:1234:5678::42",
        b"2a02:8100:1234:5678::/64",
        b"2a02:8100:1234:5678",
        ipaddress.ip_address("85.16.4.200").packed,
        str(int(ipaddress.ip_address("49.36.250.3"))).encode(),
        b"ua: Mozilla/5.0 (X11; Linux x86_64) Chrome/131.0.0.0",
        b"CURL/8.5.0",
    ],
)
def test_the_scan_finds_every_form(tmp_path: Path, leak: bytes) -> None:
    folder = tmp_path / "data"
    folder.mkdir()
    (folder / "usage.json").write_bytes(b'{"x": "' + leak + b'"}')
    assert _scan([folder])
    (folder / "usage.json").write_bytes(b'{"x": 1}')
    assert not _scan([folder])
