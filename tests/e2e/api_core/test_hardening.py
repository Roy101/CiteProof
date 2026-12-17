"""Limits of what a client of the REST API can do: settings it may override, request sizes,
uploads, YAML aliases, origins, run ids, Windows device names and calendar dates."""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from citeproof.api.app import ApiSettings
from citeproof.api.routes.projects import safe_file_name
from citeproof.errors import UsageError
from citeproof.pipeline.service_impl import (
    NotFoundError,
    check_remote_overrides,
    is_reserved_windows_name,
    parse_run_id,
)
from tests.e2e.api_core.helpers import ApiWorld, isolated_environment, open_world
from tests.golden.verify_bib import scenario as verify_bib

pytestmark = [pytest.mark.e2e, pytest.mark.integration]

API = "/api/v1"
BIB = b"@article{a2020, title={A Title}, author={Doe, Jane}, journal={J}, year={2020}}\n"


@pytest.fixture
def api(tmp_path: Path) -> Iterator[ApiWorld]:
    with isolated_environment(tmp_path / "home"):
        world = open_world(tmp_path)
        try:
            yield world
        finally:
            world.close()


def _project(api: ApiWorld, name: str = "paper") -> str:
    resp = api.client.post(f"{API}/projects", json={"name": name})
    assert resp.status_code == 201, resp.text
    return str(resp.json()["project_id"])


# ----------------------------------------------------------------------------- run overrides
@pytest.mark.parametrize(
    "override",
    [
        "report.output_dir=/tmp/elsewhere",
        "report.project_root=/",
        'report={output_dir="/tmp/x"}',
        "network.mode=online",
        "privacy.allow_identifier_types=[]",
        "sandbox.use_bwrap=false",
        "cache.path=/tmp/cache",
        'rules.paths=["/etc/rules.yaml"]',
        "rules.baseline_file=../b.json",
        "style.file=../x.bst",
        "providers.crossref.api_key=abc",
        "providers.crossref.timeout_s=1",
    ],
)
def test_overrides_of_paths_network_and_sandbox_are_refused(
    api: ApiWorld, tmp_path: Path, override: str
) -> None:
    pid = _project(api)
    api.client.post(f"{API}/projects/{pid}/inputs", files=[("files", ("refs.bib", BIB))])
    resp = api.client.post(f"{API}/projects/{pid}/runs", json={"command": "check", "overrides": [override]})
    assert resp.status_code == 400, resp.text
    assert "cannot be changed for a run started through the API" in resp.json()["detail"]
    assert not (tmp_path / "elsewhere").exists()


def test_allowed_overrides_pass_the_check() -> None:
    check_remote_overrides(
        [
            "ci.fail_on=warning",
            "rules.severity_overrides.CP-SYN-004=off",
            'rules.disabled=["CP-SYN-004"]',
            "style.style=plain",
            'report.formats=["json"]',
            "matching.title_near=0.9",
            "providers.crossref.enabled=false",
        ]
    )
    with pytest.raises(UsageError):
        check_remote_overrides(['rules={paths=["x.yaml"]}'])


# ----------------------------------------------------------------------------- offline server
def test_an_offline_server_runs_offline_and_refuses_online(tmp_path: Path) -> None:
    with isolated_environment(tmp_path / "home"):
        api = open_world(tmp_path, settings=ApiSettings(workspace=tmp_path / "workspace", offline=True))
        try:
            pid = _project(api)
            bib = (verify_bib.GOLDEN_DIR / verify_bib.BIB).read_bytes()
            api.client.post(f"{API}/projects/{pid}/inputs", files=[("files", ("refs.bib", bib))])
            online = api.client.post(
                f"{API}/projects/{pid}/runs", json={"command": "verify", "mode": "online"}
            )
            assert online.status_code == 400 and "--offline" in online.json()["detail"]
            started = api.client.post(f"{API}/projects/{pid}/runs", json={"command": "verify"})
            assert started.status_code == 202, started.text
            rid = started.json()["run_id"]
            api.services.worker.wait(rid, timeout_s=600)
            manifest = api.client.get(f"{API}/runs/{rid}/manifest").json()
            assert manifest["mode"] == "offline"
        finally:
            api.close()


# ----------------------------------------------------------------------------- request sizes
def test_large_json_bodies_are_refused_before_they_are_read(api: ApiWorld) -> None:
    big = b'{"name": "' + b"a" * (3 * 1024 * 1024) + b'"}'
    declared = api.client.post(f"{API}/projects", content=big, headers={"content-type": "application/json"})
    assert declared.status_code == 413
    assert declared.json()["code"] == "input.too_large"

    def chunks() -> Iterator[bytes]:
        yield b'{"name": "'
        for _ in range(48):
            yield b"a" * 65536
        yield b'"}'

    streamed = api.client.post(
        f"{API}/projects", content=chunks(), headers={"content-type": "application/json"}
    )
    assert streamed.status_code == 413
    small = api.client.post(f"{API}/projects", json={"name": "fine"})
    assert small.status_code == 201


def test_uploads_keep_their_larger_limit(api: ApiWorld) -> None:
    pid = _project(api)
    big_bib = b"% " + b"x" * (3 * 1024 * 1024) + b"\n" + BIB
    resp = api.client.post(f"{API}/projects/{pid}/inputs", files=[("files", ("refs.bib", big_bib))])
    assert resp.status_code == 201, resp.text


# ----------------------------------------------------------------------------- uploads
def test_a_refused_upload_leaves_no_file_behind(api: ApiWorld) -> None:
    pid = _project(api)
    root = Path(api.client.get(f"{API}/projects/{pid}").json()["root"])
    resp = api.client.post(
        f"{API}/projects/{pid}/inputs",
        files=[("files", ("good.bib", BIB)), ("files", ("bad.bib", b"\x00\x01\x02binary"))],
    )
    assert resp.status_code == 422, resp.text
    assert not (root / "uploads").exists() or not any((root / "uploads").rglob("*.bib"))
    assert api.client.get(f"{API}/projects/{pid}/inputs").json()["items"] == []


def test_text_uploads_follow_the_input_limit(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from citeproof.adapters.fs.inputs import InputLimits
    from citeproof.api.app import create_app
    from citeproof.pipeline.service_impl import LocalServices, RunEnvironment

    with isolated_environment(tmp_path / "home"):
        services = LocalServices.open(
            workspace=tmp_path / "ws",
            env=RunEnvironment(user_store=tmp_path / "s.sqlite", input_limits=InputLimits(max_bytes=200)),
        )
        try:
            (tmp_path / "ws").mkdir(exist_ok=True)
            client = TestClient(create_app(ApiSettings(workspace=tmp_path / "ws"), services=services))
            client.base_url = "http://127.0.0.1"  # type: ignore[assignment]
            pid = client.post(f"{API}/projects", json={"name": "p"}).json()["project_id"]
            root = Path(client.get(f"{API}/projects/{pid}").json()["root"])
            resp = client.post(f"{API}/projects/{pid}/inputs", files=[("files", ("a.bib", BIB * 4))])
            assert resp.status_code == 422 and "upload limit of 200 bytes" in resp.json()["detail"]
            assert not (root / "uploads").exists()
        finally:
            services.close()


def test_windows_device_names_are_renamed_or_refused(api: ApiWorld) -> None:
    assert safe_file_name("con.bib") == "_con.bib"
    assert safe_file_name("COM1.tex") == "_COM1.tex"
    assert safe_file_name("console.bib") == "console.bib"
    assert is_reserved_windows_name("nul.txt") and is_reserved_windows_name("LPT9")
    assert not is_reserved_windows_name("lpt10") and not is_reserved_windows_name("conference")
    for name in ("CON", "nul.bib", "paper.", "com1"):
        resp = api.client.post(f"{API}/projects", json={"name": name})
        assert resp.status_code == 400, name


# ----------------------------------------------------------------------------- YAML aliases
def test_rule_yaml_with_aliases_is_refused_at_once(api: ApiWorld) -> None:
    levels = ["a0: &a0 [x, x, x, x, x, x, x, x, x]"]
    for i in range(1, 9):
        levels.append(f"a{i}: &a{i} [" + ", ".join([f"*a{i - 1}"] * 9) + "]")
    bomb = "\n".join([*levels, "rules: []"]) + "\n"
    start = time.monotonic()
    resp = api.client.post(
        f"{API}/rules/validate", content=bomb.encode(), headers={"content-type": "text/plain"}
    )
    assert time.monotonic() - start < 5
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is False
    assert any("anchors and aliases are not allowed" in e["text"] for e in body["errors"])


def test_suppression_yaml_with_aliases_is_refused() -> None:
    from citeproof.core.rules.suppressions import parse_suppression_records
    from citeproof.errors import ConfigError

    with pytest.raises(ConfigError, match="anchors and aliases are not allowed"):
        parse_suppression_records("a: &a [1]\nsuppressions: *a\n")


# ----------------------------------------------------------------------------- origins
def test_other_ports_and_same_site_requests_are_cross_origin(api: ApiWorld) -> None:
    url = f"{API}/projects"
    other_port = api.client.post(url, json={"name": "a"}, headers={"Origin": "http://127.0.0.1:8080"})
    assert other_port.status_code == 403
    other_scheme = api.client.post(url, json={"name": "a"}, headers={"Origin": "https://127.0.0.1"})
    assert other_scheme.status_code == 403
    same_site = api.client.post(url, json={"name": "a"}, headers={"Sec-Fetch-Site": "same-site"})
    assert same_site.status_code == 403
    same = api.client.post(url, json={"name": "a"}, headers={"Origin": "http://127.0.0.1:80"})
    assert same.status_code == 201
    user = api.client.post(url, json={"name": "b"}, headers={"Sec-Fetch-Site": "none"})
    assert user.status_code == 201


# ----------------------------------------------------------------------------- run ids and dates
@pytest.mark.parametrize(
    "number",
    ["99999999999999999999999", "\N{SUPERSCRIPT TWO}", "\N{ARABIC-INDIC DIGIT ONE}", "01", "0", "-1", " 1"],
)
def test_malformed_run_numbers_are_not_found(api: ApiWorld, number: str) -> None:
    pid = _project(api)
    if number != "-1":  # '<pid>--1' parses as run 1 of the unknown project '<pid>-'
        with pytest.raises(NotFoundError):
            parse_run_id(f"{pid}-{number}")
    resp = api.client.get(f"{API}/runs/{pid}-{number}")
    assert resp.status_code == 404, resp.text


@pytest.mark.parametrize("as_of", ["2026-02-30", "2026-13-01"])
def test_impossible_dates_are_refused(api: ApiWorld, as_of: str) -> None:
    pid = _project(api)
    api.client.post(f"{API}/projects/{pid}/inputs", files=[("files", ("refs.bib", BIB))])
    resp = api.client.post(f"{API}/projects/{pid}/runs", json={"command": "check", "as_of": as_of})
    assert resp.status_code == 400
    assert "not a calendar date" in resp.text
