"""The app factory: loopback binding, router registration, RFC 9457 error mapping per exception
class, bearer token, host and origin checks, and security headers."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from citeproof.api import app as api_app
from citeproof.api.app import (
    API_PREFIX,
    CONTENT_SECURITY_POLICY,
    PROBLEM_MEDIA_TYPE,
    ROUTE_MODULES,
    ApiSettings,
    check_bind,
    create_app,
    is_loopback,
    problem_status,
)
from citeproof.errors import (
    CiteProofError,
    ConfigError,
    DeterminismViolation,
    EngineUnavailableError,
    ExtractionError,
    GateFailed,
    InputError,
    IntegrityError,
    InternalError,
    ParseError,
    PrivacyViolation,
    RuleLoadError,
    SandboxError,
    SnapshotError,
    SnapshotMissError,
    StorageError,
    UnsupportedFormatError,
    UsageError,
)
from citeproof.pipeline.service_impl import LocalServices, NotFoundError, RunEnvironment
from tests.e2e.api_core.helpers import BASE_URL, isolated_environment

pytestmark = [pytest.mark.e2e]

#: Every error class and the status of ARCHITECTURE.md section 16.
STATUS_BY_CLASS: dict[type[CiteProofError], int] = {
    UsageError: 400,
    ConfigError: 400,
    RuleLoadError: 400,
    NotFoundError: 404,
    InputError: 422,
    UnsupportedFormatError: 422,
    ParseError: 422,
    ExtractionError: 422,
    SnapshotError: 409,
    SnapshotMissError: 409,
    IntegrityError: 409,
    SandboxError: 503,
    EngineUnavailableError: 503,
    StorageError: 500,
    GateFailed: 409,
    InternalError: 500,
    PrivacyViolation: 500,
    DeterminismViolation: 500,
}


@pytest.fixture
def services(tmp_path: Path) -> Iterator[LocalServices]:
    with isolated_environment(tmp_path / "home"):
        svc = LocalServices.open(
            workspace=tmp_path / "workspace", env=RunEnvironment(user_store=tmp_path / "store.sqlite")
        )
        try:
            yield svc
        finally:
            svc.close()


def _client(app: FastAPI, base_url: str = BASE_URL) -> TestClient:
    return TestClient(app, base_url=base_url, raise_server_exceptions=False)


# ----------------------------------------------------------------------------- binding
@pytest.mark.parametrize("host", ["127.0.0.1", "127.0.0.2", "localhost", "::1", "[::1]"])
def test_loopback_addresses_are_accepted(host: str) -> None:
    assert is_loopback(host)
    check_bind(host, explicit=False)


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.10", "example.org"])  # noqa: S104
def test_a_non_loopback_bind_without_host_is_refused(host: str, services: LocalServices) -> None:
    assert not is_loopback(host)
    with pytest.raises(UsageError, match="--host"):
        check_bind(host, explicit=False)
    with pytest.raises(UsageError, match="refusing to listen"):
        create_app(ApiSettings(host=host), services=services)
    check_bind(host, explicit=True)
    assert isinstance(create_app(ApiSettings(host=host, host_explicit=True), services=services), FastAPI)


def test_serve_refuses_before_starting_the_server(
    services: LocalServices, monkeypatch: pytest.MonkeyPatch
) -> None:
    import uvicorn

    started: list[object] = []
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: started.append((a, k)))
    with pytest.raises(UsageError):
        api_app.serve(ApiSettings(host="0.0.0.0"), services=services)  # noqa: S104
    assert started == []
    api_app.serve(ApiSettings(port=8123), services=services)
    (_args, kwargs) = started[0]  # type: ignore[misc]
    assert kwargs["host"] == "127.0.0.1" and kwargs["port"] == 8123


def test_settings_are_validated() -> None:
    with pytest.raises(UsageError):
        ApiSettings(port=70000)
    with pytest.raises(UsageError):
        ApiSettings(token=SecretStr("  "))
    with pytest.raises(UsageError):
        ApiSettings(max_upload_bytes=0)
    with pytest.raises(UsageError, match="empty"):
        check_bind(" ", explicit=True)


def test_every_core_router_is_registered(services: LocalServices) -> None:
    app = create_app(services=services)
    for name in ("system", "projects", "runs", "records", "issues", "evidence"):
        assert name in app.state.api_routes
    assert set(app.state.api_routes) <= set(ROUTE_MODULES)
    paths = set(app.openapi()["paths"])
    for path in (
        "/health",
        "/version",
        "/engines",
        "/providers",
        "/projects",
        "/projects/{project_id}",
        "/projects/{project_id}/inputs",
        "/projects/{project_id}/runs",
        "/runs/{run_id}",
        "/runs/{run_id}/manifest",
        "/runs/{run_id}/records",
        "/runs/{run_id}/records/{record_id}",
        "/runs/{run_id}/issues",
        "/evidence/{evidence_id}",
        "/evidence/{evidence_id}/body",
    ):
        assert f"{API_PREFIX}{path}" in paths, path


def test_modules_without_a_router_are_skipped(
    services: LocalServices, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api_app, "ROUTE_MODULES", ("system", "no_such_module"))
    app = create_app(services=services)
    assert app.state.api_routes == ("system",)


# ----------------------------------------------------------------------------- errors
def _error_app(services: LocalServices) -> FastAPI:
    app = create_app(services=services)
    router = APIRouter()
    for cls in STATUS_BY_CLASS:

        def raise_it(cls: type[CiteProofError] = cls) -> None:
            raise cls(f"{cls.__name__} happened")

        router.add_api_route(f"/raise/{cls.__name__}", raise_it, methods=["GET"])

    def boom() -> None:
        raise RuntimeError("secret detail that must not leak")

    router.add_api_route("/raise/unexpected", boom, methods=["GET"])
    app.include_router(router, prefix=API_PREFIX)
    return app


@pytest.mark.parametrize("cls", list(STATUS_BY_CLASS), ids=lambda c: c.__name__)
def test_error_mapping_per_exception_class(cls: type[CiteProofError], services: LocalServices) -> None:
    expected = STATUS_BY_CLASS[cls]
    assert problem_status(cls("x")) == expected
    client = _client(_error_app(services))
    resp = client.get(f"{API_PREFIX}/raise/{cls.__name__}")
    assert resp.status_code == expected
    assert resp.headers["content-type"] == PROBLEM_MEDIA_TYPE
    body = resp.json()
    assert body["type"] == f"urn:citeproof:error:{cls.code}"
    assert body["status"] == expected and body["code"] == cls.code
    assert body["title"] and body["instance"] == f"{API_PREFIX}/raise/{cls.__name__}"
    if issubclass(cls, InternalError):
        assert "happened" not in body["detail"] and "report" in body["detail"]
    else:
        assert body["detail"] == f"{cls.__name__} happened"


def test_unexpected_exceptions_are_internal_errors_without_details(services: LocalServices) -> None:
    resp = _client(_error_app(services)).get(f"{API_PREFIX}/raise/unexpected")
    assert resp.status_code == 500
    body = resp.json()
    assert body["type"] == "urn:citeproof:error:internal"
    assert "secret" not in resp.text


def test_validation_unknown_routes_and_methods_are_problems(services: LocalServices) -> None:
    client = _client(create_app(services=services))
    bad = client.post(f"{API_PREFIX}/projects", json={"name": ""})
    assert bad.status_code == 400 and bad.headers["content-type"] == PROBLEM_MEDIA_TYPE
    assert bad.json()["type"] == "urn:citeproof:error:usage"
    assert bad.json()["errors"][0]["location"].startswith("body")
    wrong = client.post(f"{API_PREFIX}/projects", json={"name": "x", "extra": 1})
    assert wrong.status_code == 400
    missing = client.get(f"{API_PREFIX}/nothing-here")
    assert missing.status_code == 404 and missing.json()["type"] == "urn:citeproof:error:not_found"
    method = client.delete(f"{API_PREFIX}/health")
    assert method.status_code == 405 and method.json()["code"] == "usage.method"
    limit = client.get(f"{API_PREFIX}/projects", params={"limit": "many"})
    assert limit.status_code == 400


# ----------------------------------------------------------------------------- security
def test_security_headers_on_every_response(services: LocalServices) -> None:
    client = _client(create_app(services=services))
    for resp in (client.get(f"{API_PREFIX}/health"), client.get(f"{API_PREFIX}/nothing")):
        assert resp.headers["x-content-type-options"] == "nosniff"
        assert resp.headers["content-security-policy"] == CONTENT_SECURITY_POLICY
        assert resp.headers["referrer-policy"] == "no-referrer"
        assert resp.headers["cache-control"] == "no-store"
        assert resp.headers["x-frame-options"] == "DENY"
        assert "server" not in resp.headers


def test_bearer_token(services: LocalServices) -> None:
    app = create_app(ApiSettings(token=SecretStr("s3cret-token")), services=services)
    client = _client(app)
    assert client.get(f"{API_PREFIX}/health").status_code == 200  # liveness stays open
    denied = client.get(f"{API_PREFIX}/projects")
    assert denied.status_code == 401
    assert denied.headers["www-authenticate"].startswith("Bearer")
    assert denied.json()["type"] == "urn:citeproof:error:auth"
    assert "s3cret" not in denied.text
    wrong = client.get(f"{API_PREFIX}/projects", headers={"Authorization": "Bearer nope"})
    assert wrong.status_code == 401
    basic = client.get(f"{API_PREFIX}/projects", headers={"Authorization": "Basic s3cret-token"})
    assert basic.status_code == 401
    ok = client.get(f"{API_PREFIX}/projects", headers={"Authorization": "Bearer s3cret-token"})
    assert ok.status_code == 200


def test_loopback_server_refuses_foreign_host_names(services: LocalServices) -> None:
    app = create_app(services=services)
    assert _client(app, "http://localhost:8000").get(f"{API_PREFIX}/health").status_code == 200
    assert _client(app, "http://[::1]:8000").get(f"{API_PREFIX}/health").status_code == 200
    rebinding = _client(app, "http://attacker.example").get(f"{API_PREFIX}/health")
    assert rebinding.status_code == 400 and rebinding.json()["code"] == "usage.host"
    exposed = create_app(ApiSettings(host="0.0.0.0", host_explicit=True), services=services)  # noqa: S104
    assert _client(exposed, "http://paper-box.lan").get(f"{API_PREFIX}/health").status_code == 200


def test_a_container_server_without_a_token_refuses_dns_rebinding(services: LocalServices) -> None:
    """Bound to 0.0.0.0 (inside a container) without a token: only the allowed host names."""
    settings = ApiSettings(
        host="0.0.0.0",  # noqa: S104
        host_explicit=True,
        allowed_hosts=("localhost", "127.0.0.1", "::1", "Paper-Box.lan."),
    )
    assert settings.allowed_hosts == ("127.0.0.1", "[::1]", "localhost", "paper-box.lan")
    app = create_app(settings, services=services)
    for base in (
        "http://127.0.0.1:9081",
        "http://localhost:8000",
        "http://[::1]:8000",
        "http://paper-box.lan",
    ):
        assert _client(app, base).get(f"{API_PREFIX}/projects").status_code == 200, base
    # a rebinding page: its own name resolves to this computer, Origin matches Host
    evil = _client(app, "http://evil.example:8000")
    headers = {"Origin": "http://evil.example:8000"}
    read = evil.get(f"{API_PREFIX}/projects", headers=headers)
    assert read.status_code == 400 and read.json()["code"] == "usage.host"
    write = evil.post(f"{API_PREFIX}/projects", json={"name": "x"}, headers=headers)
    assert write.status_code == 400 and "CITEPROOF_ALLOWED_HOSTS" in write.json()["detail"]
    # with a token the token protects the server, so any name is accepted (and needs the token)
    tokened = create_app(
        ApiSettings(
            host="0.0.0.0",  # noqa: S104
            host_explicit=True,
            token=SecretStr("t0ken-value"),
            allowed_hosts=("localhost",),
        ),
        services=services,
    )
    other = _client(tokened, "http://paper-box.lan")
    assert other.get(f"{API_PREFIX}/projects").status_code == 401
    ok = other.get(f"{API_PREFIX}/projects", headers={"Authorization": "Bearer t0ken-value"})
    assert ok.status_code == 200


@pytest.mark.parametrize("bad", ["a/b", "user@host", "x y"])
def test_allowed_hosts_must_be_host_names(bad: str) -> None:
    with pytest.raises(UsageError):
        ApiSettings(allowed_hosts=(bad,))


def test_cross_origin_state_changes_are_refused(services: LocalServices) -> None:
    client = _client(create_app(services=services))
    url = f"{API_PREFIX}/projects"
    foreign = client.post(url, json={"name": "a"}, headers={"Origin": "https://evil.example"})
    assert foreign.status_code == 403 and foreign.json()["code"] == "forbidden.origin"
    opaque = client.post(url, json={"name": "a"}, headers={"Origin": "null"})
    assert opaque.status_code == 403
    for site in ("cross-site", "same-site", "none"):
        sandboxed = client.post(url, json={"name": "a"}, headers={"Origin": "null", "Sec-Fetch-Site": site})
        assert sandboxed.status_code == 403, site
    # A form of the server's own page: browsers send "Origin: null" under Referrer-Policy:
    # no-referrer, with "Sec-Fetch-Site: same-origin".
    own_form = client.post(
        url, json={"name": "b"}, headers={"Origin": "null", "Sec-Fetch-Site": "same-origin"}
    )
    assert own_form.status_code == 201
    fetch = client.post(url, json={"name": "a"}, headers={"Sec-Fetch-Site": "cross-site"})
    assert fetch.status_code == 403
    same = client.post(url, json={"name": "a"}, headers={"Origin": "http://127.0.0.1"})
    assert same.status_code == 201
    # Reading is allowed from anywhere the host check lets through.
    assert client.get(url, headers={"Origin": "https://evil.example"}).status_code == 200


def test_json_responses_never_contain_private_fields() -> None:
    """The run manifest's host name is PRIVATE: kept in storage, never in an API body."""
    from tests.golden.verify_bib import scenario as verify_bib

    manifest = verify_bib.run_replay().manifest.model_copy(update={"host": "lab-pc.example"})
    resp = api_app.json_response({"manifest": manifest, "items": [manifest]})
    assert b"lab-pc" not in resp.body and b'"host"' not in resp.body
    assert resp.body.endswith(b"\n") and resp.media_type == "application/json"
