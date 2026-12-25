"""``citeproof data fetch ip-country``: the month's file with a fallback to the previous
month, the unpacking cap, ``--from-file``, the atomic replacement and the sidecar. A recorded
HTTP transport stands in for DB-IP: nothing is downloaded."""

from __future__ import annotations

import datetime as dt
import gzip
import json
from pathlib import Path

import httpx
import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.adapters.ip_country import inspect_database
from citeproof.cli import data as data_cmd
from citeproof.cli.data import DATASETS, HttpxDownloader, fetch_ip_country, ip_country_urls
from citeproof.errors import StorageError
from tests.e2e.cli_admin.helpers import invoke, isolated_env
from tests.integration.site_build.test_program_counts_nothing import REQUEST_HOSTS
from tests.support.mmdb_writer import country_database

pytestmark = pytest.mark.posix

TODAY = dt.datetime(2027, 1, 1, 7, 0, tzinfo=dt.UTC)
THIS = "https://download.db-ip.com/free/dbip-country-lite-2027-01.mmdb.gz"
LAST = "https://download.db-ip.com/free/dbip-country-lite-2026-12.mmdb.gz"


class Server:
    def __init__(self, files: dict[str, bytes]) -> None:
        self.files = files
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        body = self.files.get(str(request.url))
        if body is None:
            return httpx.Response(404, text="not found")
        etag = f'"{len(body)}"'
        if request.headers.get("if-none-match") == etag:
            return httpx.Response(304, headers={"etag": etag})
        return httpx.Response(200, content=body, headers={"etag": etag})

    def downloader(self) -> HttpxDownloader:
        return HttpxDownloader(client=httpx.Client(transport=httpx.MockTransport(self)))


def _packed(tmp_path: Path, countries: dict[str, str], **options: object) -> bytes:
    path = country_database(tmp_path / "source.mmdb", countries, **options)
    return gzip.compress(path.read_bytes(), mtime=0)


def test_the_urls_of_this_and_last_month() -> None:
    assert ip_country_urls(dt.date(2027, 1, 1)) == (THIS, LAST)
    assert ip_country_urls(dt.date(2026, 3, 31))[1].endswith("-2026-02.mmdb.gz")
    assert DATASETS["ip-country"].url.split("/")[2] in REQUEST_HOSTS


def test_before_the_new_file_appears_the_previous_month_is_used(tmp_path: Path) -> None:
    server = Server({LAST: _packed(tmp_path, {"1.2.3.0/24": "CA"})})
    folder = tmp_path / "usage"
    outcome = fetch_ip_country(folder, downloader=server.downloader(), clock=FakeClock(TODAY))
    assert [str(r.url) for r in server.requests] == [THIS, LAST]
    assert all(r.method == "GET" for r in server.requests)
    assert set(server.requests[0].headers) >= {"user-agent"}
    assert "cookie" not in server.requests[0].headers
    target = folder / "dbip-country-lite.mmdb"
    assert outcome.action == "downloaded" and outcome.path == target
    assert inspect_database(target).month == "2025-12"
    side = json.loads((folder / "dbip-country-lite.mmdb.json").read_text(encoding="utf-8"))
    assert side["source"] == LAST and side["month"] == "2025-12" and side["sha256"] == outcome.sha256
    assert side["etag"] and side["fetched_at"] == "2027-01-01T07:00:00Z"
    assert "CC BY 4.0" in side["licence"] and "db-ip.com" in side["licence"]
    assert sorted(p.name for p in folder.iterdir()) == [
        "dbip-country-lite.mmdb",
        "dbip-country-lite.mmdb.json",
    ]
    # the next fetch sends the ETag and keeps the file
    again = fetch_ip_country(folder, downloader=server.downloader(), clock=FakeClock(TODAY))
    assert again.action == "unchanged" and server.requests[-1].headers["if-none-match"] == side["etag"]


def test_no_file_for_either_month(tmp_path: Path) -> None:
    with pytest.raises(StorageError, match="no IP to Country Lite database"):
        fetch_ip_country(tmp_path, downloader=Server({}).downloader(), clock=FakeClock(TODAY))
    assert list(tmp_path.iterdir()) == []


def test_a_bad_download_keeps_the_former_database(tmp_path: Path) -> None:
    folder = tmp_path / "usage"
    good = Server({THIS: _packed(tmp_path, {"1.2.3.0/24": "CA"})})
    fetch_ip_country(folder, downloader=good.downloader(), clock=FakeClock(TODAY))
    before = (folder / "dbip-country-lite.mmdb").read_bytes()
    for body in (
        gzip.compress(b"not a database"),
        b"\x1f\x8bbroken gzip",
        _packed(tmp_path, {"1.2.3.0/24": "CA"}, database_type="City"),
    ):
        with pytest.raises(StorageError):
            fetch_ip_country(folder, downloader=Server({THIS: body}).downloader(), clock=FakeClock(TODAY))
        assert (folder / "dbip-country-lite.mmdb").read_bytes() == before
        assert sorted(p.name for p in folder.iterdir()) == [
            "dbip-country-lite.mmdb",
            "dbip-country-lite.mmdb.json",
        ]


def test_the_unpacked_size_is_capped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(data_cmd, "MAX_IP_COUNTRY_BYTES", 1000)
    bomb = gzip.compress(b"\x00" * 100_000)
    with pytest.raises(StorageError, match="larger than"):
        fetch_ip_country(tmp_path, downloader=Server({THIS: bomb}).downloader(), clock=FakeClock(TODAY))
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("packed", [True, False])
def test_from_a_file(tmp_path: Path, packed: bool) -> None:
    source = tmp_path / ("given.mmdb.gz" if packed else "given.mmdb")
    raw = country_database(tmp_path / "raw.mmdb", {"1.2.3.0/24": "CA"}).read_bytes()
    source.write_bytes(gzip.compress(raw) if packed else raw)
    server = Server({})
    outcome = fetch_ip_country(tmp_path / "usage", downloader=server.downloader(), from_file=source)
    assert outcome.action == "imported" and server.requests == []
    assert (tmp_path / "usage" / "dbip-country-lite.mmdb").read_bytes() == raw


def test_the_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    now, _before = ip_country_urls(dt.datetime.now(dt.UTC).date())  # the command uses the real clock
    server = Server({now: _packed(tmp_path, {"1.2.3.0/24": "CA"})})
    monkeypatch.setattr(data_cmd, "_downloader_factory", server.downloader)
    folder = tmp_path / "usage"
    env = isolated_env(tmp_path / "home")
    result = invoke(["data", "fetch", "ip-country", "--dir", str(folder)], env)
    assert result.exit_code == 0, result.output
    assert "DB-IP IP to Country Lite database" in result.output
    assert (folder / "dbip-country-lite.mmdb").is_file()
    refused = invoke(["data", "fetch", "ltwa", "--dir", str(folder)], env)
    assert refused.exit_code == 2 and "--dir applies to the ip-country dataset only" in refused.output
    refused = invoke(
        ["data", "fetch", "ip-country", "--url", "https://example.org/x.gz", "--dir", str(folder)], env
    )
    assert refused.exit_code == 2
