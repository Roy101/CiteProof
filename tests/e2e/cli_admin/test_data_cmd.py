"""``citeproof data fetch | list``: explicit dataset downloads with an ETag, indexed into the user
store. The download code runs against recorded answers (an in-memory HTTP transport serving a
small Retraction Watch CSV); a live test only checks the HEAD answer and its ETag."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from citeproof.adapters.storage.dataset_index import RETRACTION_WATCH, RW_COLUMNS, SqliteDatasetIndex
from citeproof.adapters.storage.sqlite import USER_STORE_SCHEMA, open_database
from citeproof.cli import data as data_cmd
from citeproof.cli.data import DATASETS, HttpxDownloader, dataset_dir, fetch_dataset
from citeproof.errors import StorageError
from citeproof.pipeline.service_impl import user_store_path
from tests.e2e.cli_admin.helpers import invoke, isolated_env

pytestmark = pytest.mark.e2e

RW = DATASETS["retraction-watch"]
LTWA = DATASETS["ltwa"]


def _rw_csv(rows: int = 2) -> bytes:
    header = ",".join(f'"{c}"' if " " in c else c for c in RW_COLUMNS) + ","
    lines = [header]
    for i in range(rows):
        values = {c: "" for c in RW_COLUMNS}
        values["Record ID"] = str(1000 + i)
        values["Title"] = f"Retracted study {i}"
        values["OriginalPaperDOI"] = f"10.1234/retracted.{i}"
        values["OriginalPaperPubMedID"] = "0"
        values["RetractionDOI"] = f"10.1234/notice.{i}"
        values["RetractionPubMedID"] = "0"
        values["RetractionNature"] = "Retraction"
        lines.append(",".join(f'"{values[c]}"' for c in RW_COLUMNS) + ",")
    return ("\r\n".join(lines) + "\r\n").encode("utf-8")


LTWA_CSV = '"WORDS";"ABBREVIATIONS";"LANGUAGES"\n"journal";"j.";"eng"\n"abbreviat-";"abbrev.";"eng"\n"of";"n.a.";"eng"\n'


class Server:
    """Recorded HTTP answers by URL, with ETag handling and a request log."""

    def __init__(self, files: dict[str, tuple[bytes, str]], redirects: dict[str, str] | None = None) -> None:
        self.files = files
        self.redirects = redirects or {}
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url)
        if url in self.redirects:
            return httpx.Response(302, headers={"location": self.redirects[url]})
        if url not in self.files:
            return httpx.Response(404, text="not found")
        body, etag = self.files[url]
        if request.headers.get("if-none-match") == etag:
            return httpx.Response(304, headers={"etag": etag})
        return httpx.Response(200, content=body, headers={"etag": etag, "content-type": "text/csv"})

    def downloader(self) -> HttpxDownloader:
        return HttpxDownloader(client=httpx.Client(transport=httpx.MockTransport(self)))


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    values = isolated_env(tmp_path / "home")
    for key in ("XDG_CACHE_HOME", "XDG_CONFIG_HOME", "HOME"):
        monkeypatch.setenv(key, values[key])
    return values


def _use(monkeypatch: pytest.MonkeyPatch, server: Server) -> None:
    factory: Callable[[], HttpxDownloader] = server.downloader
    monkeypatch.setattr(data_cmd, "_downloader_factory", factory)


def _rw_info(env: dict[str, str]) -> object:
    conn = open_database(user_store_path(env), USER_STORE_SCHEMA)
    try:
        index = SqliteDatasetIndex(conn)
        return index.info(RETRACTION_WATCH), index.lookup(RETRACTION_WATCH, "doi:10.1234/retracted.1")
    finally:
        conn.close()


def test_fetch_downloads_indexes_and_honours_the_etag(
    env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    server = Server({RW.url: (_rw_csv(), '"v1"')})
    _use(monkeypatch, server)
    first = invoke(["data", "fetch", "retraction-watch"], env)
    assert first.exit_code == 0, first.output
    assert "Downloaded Retraction Watch database" in first.stdout
    assert "2 retraction records indexed" in first.stdout
    assert "gitlab.com/crossref/retraction-watch-data" in first.stdout  # terms of use
    stored = dataset_dir(env) / "retraction_watch.csv"
    assert stored.read_bytes() == _rw_csv()
    info, answer = _rw_info(env)
    assert info is not None and info.version == '"v1"' and info.row_count == 2  # type: ignore[attr-defined]
    assert info.path == str(stored)  # type: ignore[attr-defined]
    assert answer is not None and len(answer.rows) == 1  # type: ignore[attr-defined]
    # the request is a plain GET with CiteProof's User-Agent and no personal data
    req = server.requests[0]
    assert req.method == "GET" and req.headers["user-agent"].startswith("CiteProof/")
    assert "if-none-match" not in req.headers and "@" not in req.headers["user-agent"]

    again = invoke(["data", "fetch", "retraction-watch"], env)
    assert again.exit_code == 0, again.output
    assert server.requests[-1].headers["if-none-match"] == '"v1"'
    assert "Already up to date" in again.stdout and "current" in again.stdout

    server.files[RW.url] = (_rw_csv(3), '"v2"')
    newer = invoke(["data", "fetch", "retraction-watch"], env)
    assert newer.exit_code == 0 and "3 retraction records indexed" in newer.stdout
    info, _ = _rw_info(env)
    assert info.version == '"v2"' and info.row_count == 3  # type: ignore[attr-defined]
    listing = invoke(["data", "list"], env)
    assert "installed, 3 records" in listing.stdout
    assert not list(dataset_dir(env).glob(".download-*"))  # no temporary files left behind


def test_a_failed_download_keeps_the_previous_copy(
    env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    server = Server({RW.url: (_rw_csv(), '"v1"')})
    _use(monkeypatch, server)
    assert invoke(["data", "fetch", "retraction-watch"], env).exit_code == 0
    server.files[RW.url] = (b"Record ID,Title\r\n1,no doi columns\r\n", '"broken"')
    broken = invoke(["data", "fetch", "retraction-watch"], env)
    assert broken.exit_code == 6, broken.output
    assert "error:" in broken.stderr
    assert (dataset_dir(env) / "retraction_watch.csv").read_bytes() == _rw_csv()
    info, _ = _rw_info(env)
    assert info.version == '"v1"'  # type: ignore[attr-defined]
    server.files.clear()
    gone = invoke(["data", "fetch", "retraction-watch"], env)
    assert gone.exit_code == 6 and "HTTP 404" in gone.stderr


def test_redirects_are_followed_only_to_https(tmp_path: Path) -> None:
    folder = tmp_path / "d"
    ok = Server(
        {"https://mirror.example.org/rw.csv": (b"x", '"e"')}, {RW.url: "https://mirror.example.org/rw.csv"}
    )
    result = ok.downloader().download(RW.url, folder)
    assert result.status == 200 and result.path is not None and result.path.read_bytes() == b"x"
    insecure = Server({}, {RW.url: "http://mirror.example.org/rw.csv"})
    with pytest.raises(StorageError, match="non-https"):
        insecure.downloader().download(RW.url, folder)
    loop = Server({}, {RW.url: RW.url})
    with pytest.raises(StorageError, match="redirected more than"):
        loop.downloader().download(RW.url, folder)


def test_from_file_and_offline(tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    server = Server({})
    _use(monkeypatch, server)
    local = tmp_path / "downloaded.csv"
    local.write_bytes(_rw_csv())
    offline = invoke(["data", "fetch", "retraction-watch", "--offline"], env)
    assert offline.exit_code == 2 and "--from-file" in offline.stderr
    result = invoke(["data", "fetch", "retraction-watch", "--offline", "--from-file", str(local)], env)
    assert result.exit_code == 0, result.output
    assert "Imported Retraction Watch database" in result.stdout
    assert server.requests == []  # nothing was sent
    missing = invoke(["data", "fetch", "retraction-watch", "--from-file", str(tmp_path / "nope.csv")], env)
    assert missing.exit_code == 3


def test_ltwa_fetch_checks_the_table(env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    server = Server(
        {LTWA.url: (LTWA_CSV.encode("utf-8"), '"l1"'), "https://example.org/x.csv": (b"<html>", '"h"')}
    )
    _use(monkeypatch, server)
    result = invoke(["data", "fetch", "ltwa"], env)
    assert result.exit_code == 0, result.output
    assert "2 words, 1 prefixes" in result.stdout
    assert (dataset_dir(env) / "ltwa.csv").is_file()
    assert "installed" in invoke(["data", "list"], env).stdout.split("ltwa", 1)[1].splitlines()[0]
    wrong = invoke(["data", "fetch", "ltwa", "--url", "https://example.org/x.csv"], env)
    assert wrong.exit_code == 6 and "not the LTWA table" in wrong.stderr
    plain = invoke(["data", "fetch", "ltwa", "--url", "http://example.org/x.csv"], env)
    assert plain.exit_code == 2 and "https" in plain.stderr


def test_usage_errors(env: dict[str, str]) -> None:
    unknown = invoke(["data", "fetch", "everything"], env)
    assert unknown.exit_code == 2 and "ltwa or retraction-watch" in unknown.stderr
    dry = invoke(["data", "fetch", "ltwa", "--dry-run"], env)
    assert dry.exit_code == 2
    listing = invoke(["data", "list"], env)
    assert listing.exit_code == 0 and listing.stdout.count("not installed") == 2


def test_fetch_dataset_api_is_usable_without_the_command(tmp_path: Path) -> None:
    env = isolated_env(tmp_path / "home")
    server = Server({RW.url: (_rw_csv(), '"v1"')})
    outcome = fetch_dataset(RW, downloader=server.downloader(), env=env)
    assert outcome.action == "downloaded" and outcome.etag == '"v1"'
    assert outcome.path == dataset_dir(env) / "retraction_watch.csv"


@pytest.mark.network
def test_live_head_and_etag() -> None:
    """The official Retraction Watch file answers a HEAD request with an ETag (no download)."""
    if os.environ.get("CITEPROOF_LIVE") != "1":
        pytest.skip("live test: set CITEPROOF_LIVE=1")
    with httpx.Client(follow_redirects=True, timeout=30.0) as client:
        resp = client.head(RW.url, headers={"user-agent": "CiteProof-test"})
    assert resp.status_code == 200
    assert resp.headers.get("etag")
