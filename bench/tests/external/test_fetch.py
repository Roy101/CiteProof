"""The Zenodo download: requests, pacing, reuse of verified local files, no retries."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from citeproof_bench.external.pins import PinnedRecord
from citeproof_bench.external.zenodo import PAUSE_SECONDS, USER_AGENT, SourceUnavailable, fetch_record

Synthetic = tuple[PinnedRecord, dict[str, bytes]]


def _client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), headers={"User-Agent": USER_AGENT})


def _serve(
    pin: PinnedRecord, files: dict[str, bytes], record: dict[str, object], seen: list[httpx.Request]
) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        if path == f"/api/records/{pin.record_id}":
            return httpx.Response(200, content=json.dumps(record).encode())
        for name, data in files.items():
            if path == f"/api/records/{pin.record_id}/files/{name}/content":
                return httpx.Response(200, content=data)
        return httpx.Response(404)

    return handler


def test_fetch_downloads_record_and_files(
    tmp_path: Path, synthetic: Synthetic, record_factory: Callable[..., dict[str, object]]
) -> None:
    pin, files = synthetic
    seen: list[httpx.Request] = []
    pauses: list[float] = []
    record = record_factory(pin)
    with _client(_serve(pin, files, record, seen)) as client:
        fetched = fetch_record(pin, tmp_path, client=client, sleep=pauses.append)
    assert fetched.files == files
    assert fetched.record == record
    assert fetched.requests == 3 and fetched.reused == ()
    assert pauses == [PAUSE_SECONDS, PAUSE_SECONDS]
    assert [r.url.path for r in seen] == [
        "/api/records/1",
        "/api/records/1/files/data.csv/content",
        "/api/records/1/files/README.md/content",
    ]
    for r in seen:
        assert r.headers["User-Agent"] == USER_AGENT
        assert "From" not in r.headers and "mailto" not in str(r.url)
        assert r.url.host == "zenodo.org" and r.url.scheme == "https"
    assert (tmp_path / "files" / "data.csv").read_bytes() == files["data.csv"]
    assert json.loads((tmp_path / "record.json").read_bytes()) == record


def test_fetch_reuses_verified_local_files(
    tmp_path: Path, synthetic: Synthetic, record_factory: Callable[..., dict[str, object]]
) -> None:
    pin, files = synthetic
    (tmp_path / "files").mkdir()
    (tmp_path / "files" / "data.csv").write_bytes(files["data.csv"])
    (tmp_path / "files" / "README.md").write_bytes(b"stale copy")
    seen: list[httpx.Request] = []
    with _client(_serve(pin, files, record_factory(pin), seen)) as client:
        fetched = fetch_record(pin, tmp_path, client=client, sleep=lambda _: None)
    assert fetched.reused == ("data.csv",)
    assert fetched.requests == 2
    assert (tmp_path / "files" / "README.md").read_bytes() == files["README.md"]


@pytest.mark.parametrize(
    ("status", "reason"), [(429, "HTTP 429"), (503, "HTTP 503"), (404, "HTTP 404"), (301, "HTTP 301")]
)
def test_fetch_reports_unavailable_without_retrying(
    tmp_path: Path, synthetic: Synthetic, status: int, reason: str
) -> None:
    pin, _ = synthetic
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            status, headers={"Location": "https://zenodo.org/elsewhere"} if status == 301 else {}
        )

    with _client(handler) as client, pytest.raises(SourceUnavailable) as err:
        fetch_record(pin, tmp_path, client=client, sleep=lambda _: None)
    assert err.value.reason == reason
    assert len(seen) == 1


def test_fetch_reports_timeouts_and_non_json(tmp_path: Path, synthetic: Synthetic) -> None:
    pin, _ = synthetic

    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    with _client(timeout) as client, pytest.raises(SourceUnavailable, match="timeout"):
        fetch_record(pin, tmp_path, client=client, sleep=lambda _: None)

    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with _client(broken) as client, pytest.raises(SourceUnavailable, match="ConnectError"):
        fetch_record(pin, tmp_path, client=client, sleep=lambda _: None)

    with (
        _client(lambda r: httpx.Response(200, content=b"<html>challenge</html>")) as client,
        pytest.raises(SourceUnavailable, match="not JSON"),
    ):
        fetch_record(pin, tmp_path, client=client, sleep=lambda _: None)

    with (
        _client(lambda r: httpx.Response(200, content=b"[1, 2]")) as client,
        pytest.raises(SourceUnavailable, match="not a JSON object"),
    ):
        fetch_record(pin, tmp_path, client=client, sleep=lambda _: None)
