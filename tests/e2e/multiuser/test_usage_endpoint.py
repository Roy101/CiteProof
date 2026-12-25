"""``GET /api/v1/usage``: the three shapes (not counting, nothing readable yet, the numbers),
open to everyone without a session or a cookie, kept out of search engines, and never
counted itself."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from citeproof.api.app import ApiSettings, create_app
from tests.e2e.api_core.helpers import BASE_URL, isolated_environment
from tests.e2e.multiuser.test_usage_counting import NAVIGATE, counter_of, served, visit

pytestmark = pytest.mark.e2e

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "tests" / "fixtures" / "usage"


@pytest.fixture(autouse=True)
def _fresh_numbers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("citeproof.api.app.USAGE_SUMMARY_S", 0.0)


def _headers_ok(answer: object) -> None:
    from httpx import Response

    assert isinstance(answer, Response)
    assert answer.status_code == 200
    assert answer.headers["cache-control"] == "public, max-age=60"
    assert answer.headers["x-robots-tag"] == "noindex"
    assert answer.headers["content-type"] == "application/json"
    assert "set-cookie" not in answer.headers


def test_a_local_server_does_not_count(tmp_path: Path) -> None:
    with isolated_environment(tmp_path / "home"):
        app = create_app(ApiSettings(workspace=tmp_path / "workspace"))
        with TestClient(app, base_url=BASE_URL) as client:
            answer = client.get("/api/v1/usage")
    _headers_ok(answer)
    assert answer.json() == json.loads((FIXTURES / "public_summary_off.json").read_text(encoding="utf-8"))


def test_a_hosted_server_without_usage_dir(tmp_path: Path) -> None:
    with served(tmp_path, usage=False) as client:
        answer = client.get("/api/v1/usage")
    _headers_ok(answer)
    assert answer.json() == {"format": 1, "counting": False}


def test_nothing_counted_yet(tmp_path: Path) -> None:
    with served(tmp_path) as client:
        answer = client.get("/api/v1/usage", headers=NAVIGATE)
        _headers_ok(answer)
        assert answer.json() == json.loads(
            (FIXTURES / "public_summary_unavailable.json").read_text(encoding="utf-8")
        )
        assert counter_of(client).snapshot() is None  # the endpoint itself is not counted


def test_a_corrupt_file_makes_the_numbers_unavailable(tmp_path: Path) -> None:
    folder = tmp_path / "usage"
    folder.mkdir()
    (folder / "usage.json").write_text("{not json", encoding="utf-8")
    with served(tmp_path) as client:
        counter = counter_of(client)
        assert not counter.enabled and counter.problem is not None
        visit(client, "/faq.html", "24.64.1.7")
        assert client.get("/api/v1/usage").json() == {"format": 1, "counting": True, "available": False}
        assert client.get("/faq.html").status_code == 200  # the website is unaffected
    assert (folder / "usage.json").read_text(encoding="utf-8") == "{not json"  # never overwritten


@pytest.mark.posix  # counting needs POSIX file locks
def test_the_numbers(tmp_path: Path, next_day: None) -> None:
    with served(tmp_path) as client:
        visit(client, "/", "24.64.1.7")
        visit(client, "/faq.html", "85.16.2.9")
        answer = client.get("/api/v1/usage")
        _headers_ok(answer)
        body = answer.json()
        fixture = json.loads((FIXTURES / "public_summary.json").read_text(encoding="utf-8"))
        assert set(body) == set(fixture)
        assert body["totals"] == {"visits": 2, "page_views": 2, "checks_started": 0, "checks_finished": 0}
        assert body["home_ready"] is False and body["days_counted"] == 1
        assert [r["continent"] for r in body["visits_by_continent"]] == ["Europe", "North America"]
        assert "24.64" not in answer.text and "85.16" not in answer.text
        # the request for the numbers counted nothing
        again = client.get("/api/v1/usage", headers={**NAVIGATE, "x-real-ip": "49.36.3.1"}).json()
        assert again["totals"] == body["totals"]
