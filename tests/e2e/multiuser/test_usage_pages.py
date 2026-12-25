"""The counts of a counting server (``citeproof serve --usage-dir``) on its pages, with the
real server build of the website: the home page's "Used" row, the About page's "Counted by
this server" row, the "Online use" part of the Usage page and the footer note, all from the
totals in the usage folder; and the fallbacks of the build on a server that counts nothing."""

from __future__ import annotations

import datetime as dt
import os
import re
import socket
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from citeproof import branding
from citeproof.adapters.usage_store import USAGE_FILE, UsageDay, UsageTotals, render_totals
from citeproof.api.app import ApiSettings, create_app
from citeproof.pipeline.service_impl import HostedLimits
from tests.e2e.api_core.helpers import isolated_environment
from tests.e2e.web_more.test_site_serving import ORIGIN
from tests.integration.site_build.conftest import load_build_site
from tests.support.mmdb_writer import country_database

# Counting needs POSIX file locks (the public server runs on Linux); on Windows it is off.
pytestmark = [pytest.mark.e2e, pytest.mark.posix]

HOST = "citeproof.usask.ca"
NETWORKS = {"24.64.1.0/24": "CA"}
WHO = re.compile(r"\b(people|persons?|users?|researchers?)\b", re.I)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError(f"a network connection was opened: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


@pytest.fixture(scope="module")
def server_site(tmp_path_factory: pytest.TempPathFactory) -> Path:
    pytest.importorskip("markdown_it")
    site = load_build_site()
    settings = site.resolve_settings(
        domain=None, repository=branding.REPOSITORY_URL, browser=None, environ={}, layout=site.LAYOUT_SERVER
    )
    out = tmp_path_factory.mktemp("site")
    site.build(settings, out)
    return out


def seed(folder: Path, *, days: int, finished: int) -> dt.date:
    """Writes totals of ``days`` UTC days up to today into ``folder``; returns the first day."""
    today = dt.datetime.now(dt.UTC).date()
    since = today - dt.timedelta(days=days - 1)
    day = UsageDay(
        visits=40,
        page_views=90,
        checks_started=finished + 1,
        checks_finished=finished,
        checks_failed=1,
        visit_countries={"CA": 20, "BD": 10, "DE": 6, "ZZ": 4},
        check_countries={"CA": finished - 1, "IN": 1} if finished > 1 else {"CA": finished},
        pages={"/": 60, "/faq.html": 30},
        geo=f"{today:%Y-%m}",
    )
    totals = UsageTotals(since=since.isoformat(), days={since.isoformat(): day})
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / USAGE_FILE
    path.write_text(render_totals(totals), encoding="utf-8")
    os.chmod(path, 0o600)
    return since


@contextmanager
def served(tmp_path: Path, site_dir: Path, usage_dir: Path | None) -> Iterator[TestClient]:
    with isolated_environment(tmp_path / "home"):
        settings = ApiSettings(
            workspace=tmp_path / "workspace",
            private_sessions=True,
            session_hours=2,
            allowed_hosts=(HOST,),
            secure_cookies=True,
            hosted=HostedLimits(min_free_bytes=0),
            site_dir=site_dir,
            usage_dir=usage_dir,
            offline=True,
        )
        with TestClient(create_app(settings), base_url=ORIGIN, client=("127.0.0.1", 5000)) as client:
            yield client


def _used_row(text: str) -> str | None:
    found = re.search(r"<dt>Used</dt><dd>(.*?)</dd>", text, re.S)
    return None if found is None else re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", found.group(1))).strip()


def test_a_counting_server_shows_its_counts_on_its_pages(tmp_path: Path, server_site: Path) -> None:
    folder = tmp_path / "usage"
    since = seed(folder, days=20, finished=12)
    country_database(folder / "dbip-country-lite.mmdb", NETWORKS)
    month = since.strftime("%B %Y")
    with served(tmp_path, server_site, folder) as client:
        home = client.get("/").text
        row = _used_row(home)
        # CA and IN are in the country table; the summary counts finished checks by country
        assert row == (
            f"12 checks from 2 countries on 2 continents since {month} · Usage numbers · countries by DB-IP"
        ), row
        assert 'href="https://db-ip.com"' in home.split("<dt>Used</dt>", 1)[1].split("</dd>", 1)[0]
        assert not WHO.search(row)
        about = client.get("/about").text
        assert "<dt>Counted by this server</dt><dd>Daily totals of visits and checks" in about
        # the address is also used for the counts: the About page says so on this server
        assert "Used only to limit" not in about
        assert (
            "its country is looked up, and a keyed hash recognises a repeat visit until midnight UTC" in about
        )
        assert "CiteProof sends no telemetry, no usage statistics and no update check." in about
        usage = client.get("/usage.html").text
        assert "This server counts no visits." not in usage
        part = usage.split("<!--citeproof:usage-online-->", 1)[1].split("<!--/citeproof:usage-online-->", 1)[
            0
        ]
        assert '<span class="figure">40</span><span class="figure-label">Visits</span>' in part
        assert '<span class="figure">12</span><span class="figure-label">Checks finished</span>' in part
        assert "Finished checks by country" in part and "Canada" in part and "India" in part
        assert "Visits by country" in part and "Country not known: 4." in part
        assert 'href="https://db-ip.com"' in usage
        # the footer note of every page is the server's own
        for page in (usage, client.get("/faq.html").text):
            assert "This server counts nothing." not in page
            assert "This server keeps daily totals of visits and checks, never an address" in page
        # the plain-text copies are files: they point to what the server counts
        md = client.get("/usage.html.md").text
        assert "<!--citeproof:" not in md and "This server counts no visits." not in md
        assert "filled in by the server" in md


def test_the_home_page_waits_for_a_week_of_counts(tmp_path: Path, server_site: Path) -> None:
    folder = tmp_path / "usage"
    seed(folder, days=3, finished=5)
    with served(tmp_path, server_site, folder) as client:
        assert _used_row(client.get("/").text) is None
        # the Usage page already shows what was counted
        assert '<span class="figure">5</span>' in client.get("/usage.html").text


def test_a_server_that_counts_nothing_keeps_the_fallbacks(tmp_path: Path, server_site: Path) -> None:
    with served(tmp_path, server_site, None) as client:
        assert _used_row(client.get("/").text) is None
        about = client.get("/about").text
        assert "Counted by this server" not in about
        assert "Used only to limit how many checks one address may have waiting" in about
        usage = client.get("/usage.html").text
        assert '<!--citeproof:usage-online--><p class="notice">This server counts no visits.</p>' in usage
        assert (
            "<!--citeproof:counting-note-->This server counts nothing.<!--/citeproof:counting-note-->"
            in usage
        )
