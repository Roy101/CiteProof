"""The REST API application: :func:`create_app` builds the FastAPI app served by ``citeproof serve``.

What the factory sets up:

* **Binding.** :class:`ApiSettings` describes where the server listens. The default is
  ``127.0.0.1``. Any address that is not a loopback address is refused unless the user named it
  explicitly (``--host``, :attr:`ApiSettings.host_explicit`); :func:`check_bind` is the single
  check and :func:`create_app` applies it.
* **OpenAPI.** The machine-readable description is served at ``/api/v1/openapi.json``. There
  is no interactive documentation page: it would load scripts from a third-party server.
* **Routers** under ``/api/v1``, registered from the fixed module tuple :data:`ROUTE_MODULES`
  (ARCHITECTURE.md section 18). A module of ``citeproof.api.routes`` is registered when it
  exposes ``register(app)`` (called) or ``router`` (a FastAPI ``APIRouter``, included); a module
  that does neither is skipped. Web UI modules (:data:`WEB_MODULES`) are mounted the same way, without the
  ``/api/v1`` prefix; the list is fixed here so that adding a web page never edits this file.
* **Workspace.** When the app opens its own services and no workspace folder is given, new
  projects (for example those created by the web UI's "New check" form) are kept in
  :func:`default_workspace`, so ``citeproof serve`` works without any configuration.
* **Errors** as RFC 9457 ``application/problem+json`` bodies with
  ``type = "urn:citeproof:error:<code>"`` and the statuses of ARCHITECTURE.md section 16:
  400 for usage and configuration errors, 404 for unknown resources, 422 for input errors,
  409 for snapshot and integrity errors, 503 when a required engine is unavailable and 500
  for internal and storage errors. Request validation errors are usage errors (400).
* **Security.** An optional bearer token protects every ``/api/`` route except
  ``/api/v1/health``. With a token, the web pages ask for it once (``/login``) and keep a
  ``SameSite=Strict`` session cookie derived from it (:func:`web_session_value`); that cookie
  also lets the pages read the API with ``GET``. Errors on web pages are shown as HTML pages
  when the web UI provides a renderer (``app.state.html_error``).
  While the server listens on a loopback address, requests must name a loopback host (no
  DNS rebinding) or one of :attr:`ApiSettings.allowed_hosts` (the name a reverse proxy on the
  same machine passes on); on another address without a token, they must name one of
  :attr:`ApiSettings.allowed_hosts` when that list is given (a container publishing its port on
  127.0.0.1 only). State-changing requests from another origin are refused; ``Origin: null`` is
  accepted only with ``Sec-Fetch-Site: same-origin`` (a form of this server's own pages, which
  browsers send that way under ``Referrer-Policy: no-referrer``).
  Every response carries ``X-Content-Type-Options: nosniff``, ``Referrer-Policy: no-referrer``
  and the content security policy of ARCHITECTURE.md section 14; API responses are not cached.
* **People on a shared server.** With a users file (:attr:`ApiSettings.users_file`) or private
  sessions (:attr:`ApiSettings.private_sessions`), the request guard finds the account or
  browser session of each request (:class:`~citeproof.pipeline.tenancy.Tenancy`) and gives the
  request that person's own services (:func:`get_services`); the app-wide services know no
  project. Someone else's project, run, correction, evidence or snapshot is unknown to those
  services, so every route answers it with ``404``, exactly like an id that does not exist.
  Accounts sign in on ``/login`` (web) or send their access code as a bearer token (API).
  Requests that change data get services without the read-only shared project folders, and
  :data:`ADMIN_ONLY_PATHS` answer ``404`` to everyone but administrators.

Shared plumbing for the route modules lives here as well: :func:`get_services` and
:func:`get_settings` (dependencies), :func:`json_response` (canonical export JSON, never a
PRIVATE field) and :func:`paginate` (sorted lists with opaque cursors).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import copy
import errno
import hashlib
import hmac
import importlib
import ipaddress
import json
import logging
import os
import re
import secrets
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, TypeVar
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import Response
from pydantic import SecretStr
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.routing import Match

from citeproof import __version__
from citeproof.adapters.accounts import form_key
from citeproof.adapters.platform import SystemName, user_data_dir
from citeproof.api.usage_middleware import UsageMiddleware, trusted_ip
from citeproof.branding import SUMMARY
from citeproof.errors import (
    CiteProofError,
    ConfigError,
    GateFailed,
    InputError,
    InternalError,
    SandboxError,
    SnapshotError,
    StorageError,
    UsageError,
)
from citeproof.model.base import canonical_dumps, export_jsonable
from citeproof.pipeline.service_impl import (
    RETRY_AFTER_S,
    VISITOR_ADDRESS,
    VISITOR_COUNTRY,
    VISITOR_VIA_API,
    HostedLimits,
)
from citeproof.pipeline.services import open_services
from citeproof.pipeline.tenancy import (
    ACCOUNT_COOKIE,
    DEFAULT_SESSION_DAYS,
    PRIVATE_COOKIE,
    Tenancy,
    TenancyMode,
    Tenant,
    cookie_name,
)
from citeproof.pipeline.usage import UsageCounter, counted_pages, objects_to_counting

if TYPE_CHECKING:
    from citeproof.pipeline.service_impl import LocalServices
    from citeproof.web.site_files import Site

__all__ = [
    "ADMIN_ONLY_PATHS",
    "API_PREFIX",
    "CONTENT_SECURITY_POLICY",
    "DEFAULT_LIMIT",
    "GRACEFUL_SHUTDOWN_S",
    "HOSTED_MAX_UPLOAD",
    "LOOPBACK_HOST",
    "MAX_LIMIT",
    "MAX_SESSION_HOURS",
    "OPENAPI_DESCRIPTION",
    "PERMISSIONS_POLICY",
    "PROBLEM_MEDIA_TYPE",
    "ROUTE_MODULES",
    "WEB_LOGIN_PATH",
    "WEB_LOGOUT_PATH",
    "WEB_MODULES",
    "WEB_SESSION_COOKIE",
    "WEB_UPLOAD_PATHS",
    "ApiSettings",
    "check_bind",
    "cookie_secure",
    "create_app",
    "default_workspace",
    "get_services",
    "get_settings",
    "get_tenant",
    "is_loopback",
    "json_response",
    "log_server_error",
    "paginate",
    "problem_response",
    "problem_status",
    "request_cookie_name",
    "serve",
    "server_log_config",
    "trusted_client_ip",
    "uvicorn_options",
    "visitor_address",
    "web_session_value",
]

#: Base path of every REST route.
API_PREFIX: Final = "/api/v1"
#: The OpenAPI description: the one-sentence description of CiteProof, then what the API covers.
OPENAPI_DESCRIPTION: Final = (
    f"{SUMMARY} This is its local REST API: projects (the paper's files or a pasted reference "
    "list), runs, records, issues, evidence and exports."
)
#: Default listen address.
LOOPBACK_HOST: Final = "127.0.0.1"
#: Route modules of ``citeproof.api.routes`` in registration order (the 1.0 resource map).
ROUTE_MODULES: Final[tuple[str, ...]] = (
    "system",
    "projects",
    "runs",
    "records",
    "issues",
    "evidence",
    "duplicates",
    "corrections",
    "suppressions",
    "snapshots",
    "exports",
    "citations",
    "render",
    "stats",
    "usage",
    "rules",
)
#: Web UI modules of ``citeproof.web``; each one that exposes ``router`` or ``register(app)`` is mounted.
WEB_MODULES: Final[tuple[str, ...]] = ("views", "views_review", "views_more", "views_workspace")
#: Cookie that carries the web session when the server requires a token.
WEB_SESSION_COOKIE: Final = "citeproof_session"
#: Page that asks for the token (web UI).
WEB_LOGIN_PATH: Final = "/login"
#: Form target that signs out (web UI).
WEB_LOGOUT_PATH: Final = "/logout"
#: Pages only administrators may open on a server with accounts or private sessions: the
#: settings page writes the configuration of the person who runs the server (contact email,
#: API keys), which every run on the server uses.
ADMIN_ONLY_PATHS: Final[frozenset[str]] = frozenset({"/settings"})
#: Web UI form targets that take file uploads (besides ``/projects/{pid}/inputs``).
WEB_UPLOAD_PATHS: Final[frozenset[str]] = frozenset({"/checks"})
#: Paths of the web UI that never need the session (the login page and the static assets).
_WEB_OPEN_PREFIXES: Final[tuple[str, ...]] = ("/static/", WEB_LOGIN_PATH)
#: Pages of the web UI anyone may read without a session (exact paths): the About page says
#: what CiteProof is and where to get it. On a server with private sessions, opening it does
#: not create a session.
_WEB_OPEN_PATHS: Final[frozenset[str]] = frozenset({"/about"})
#: Media type of error bodies (RFC 9457).
PROBLEM_MEDIA_TYPE: Final = "application/problem+json"
#: Content security policy of every response (ARCHITECTURE.md section 14).
CONTENT_SECURITY_POLICY: Final = (
    "default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)
#: Browser features no page of this server uses.
PERMISSIONS_POLICY: Final = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
#: Page size of list endpoints when ``limit`` is not given, and its largest allowed value.
DEFAULT_LIMIT: Final = 100
MAX_LIMIT: Final = 1000
#: Largest accepted upload (one file), in bytes.
DEFAULT_MAX_UPLOAD: Final = 256 * 1024 * 1024
#: Largest upload of one check on a server many people use (reference lists, .docx, .tex and
#: .bib files are small; a long PDF fits).
HOSTED_MAX_UPLOAD: Final = 32 * 1024 * 1024
#: Seconds a stopping server waits for open requests before it closes them.
GRACEFUL_SHUTDOWN_S: Final = 20
#: Default size limit of request bodies other than file uploads (JSON requests; a 1 MiB rule
#: file sent as JSON text fits).
DEFAULT_MAX_BODY: Final = 2 * 1024 * 1024
#: Allowance for multipart boundaries and part headers on top of the upload limit.
_MULTIPART_OVERHEAD: Final = 1024 * 1024
#: Longest private-session lifetime in hours (400 days, the longest cookie browsers keep).
MAX_SESSION_HOURS: Final = 400 * 24
#: Seconds between two sweeps for expired private workspaces while the server runs.
SWEEP_INTERVAL_S: Final = 300.0
#: Routes that never need the bearer token (liveness checks).
_OPEN_PATHS: Final = frozenset({f"{API_PREFIX}/health", f"{API_PREFIX}/usage"})
_UNSAFE_METHODS: Final = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_READ_METHODS: Final = frozenset({"GET", "HEAD"})
_LOOPBACK_NAMES: Final = frozenset({"localhost", "localhost.", "ip6-localhost", "ip6-loopback"})
#: A search-engine verification code (the ``content`` of its meta tag).
_VERIFICATION_RE: Final = re.compile(r"[A-Za-z0-9_-]{8,100}")
#: Pages of the server that search engines may index: the checker and the About page. Every
#: other answer of the server (people's checks, settings, sign-in, errors, the REST API)
#: carries ``X-Robots-Tag: noindex``; the files of the public website carry none.
_INDEXED_PATHS: Final = frozenset({"/", "/about"})

T = TypeVar("T")


# ----------------------------------------------------------------------------- settings
def is_loopback(host: str) -> bool:
    """Whether ``host`` (a name or an IPv4/IPv6 address, optionally in brackets) is loopback."""
    clean = host.strip().lower()
    if clean.startswith("[") and clean.endswith("]"):
        clean = clean[1:-1]
    if clean in _LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(clean).is_loopback
    except ValueError:
        return False


def check_bind(host: str, *, explicit: bool) -> None:
    """Refuse a non-loopback listen address that the user did not name with ``--host``."""
    if not host.strip():
        raise UsageError("the listen address is empty: use --host 127.0.0.1 (the default)")
    if not is_loopback(host) and not explicit:
        raise UsageError(
            f"refusing to listen on {host}: only loopback addresses are used by default. "
            f"Pass --host {host} to make the server reachable from other machines "
            "(and consider --token to require a bearer token)"
        )


@dataclass(frozen=True)
class ApiSettings:
    """How the API server is set up.

    ``roots`` are project directories known from the start; ``workspace`` is the folder in which
    ``POST /projects`` creates new projects (and whose existing projects are listed). ``env``
    replaces ``os.environ`` when the provider listing reads the configuration.
    """

    host: str = LOOPBACK_HOST
    port: int = 8000
    host_explicit: bool = False
    token: SecretStr | None = None
    roots: tuple[Path, ...] = ()
    workspace: Path | None = None
    max_upload_bytes: int = DEFAULT_MAX_UPLOAD
    env: Mapping[str, str] | None = field(default=None, repr=False)
    #: Runs never contact a registry: a run without a mode is offline, mode 'online' is refused.
    offline: bool = False
    #: Largest request body of routes that take no file upload.
    max_body_bytes: int = DEFAULT_MAX_BODY
    #: Host names (without port) that requests may be addressed to when the server listens on a
    #: non-loopback address without a token, for example inside a container whose port is
    #: published on 127.0.0.1 only. Empty: no such check (a token or the loopback check applies).
    #: On a loopback address, requests may name these hosts besides the loopback names (a
    #: reverse proxy on the same machine that passes the visitor's ``Host`` on).
    allowed_hosts: tuple[str, ...] = ()
    #: Users file of a server with accounts: each account gets a private workspace.
    users_file: Path | None = None
    #: Without accounts: each browser session gets a private workspace.
    private_sessions: bool = False
    #: The project folders in ``roots`` are visible, read-only, to every account and session
    #: (otherwise only to administrators). Applies only with accounts or private sessions.
    share_projects: bool = False
    #: Mark the cookies ``Secure`` even on plain HTTP requests (a server behind an HTTPS proxy).
    secure_cookies: bool = False
    #: Days a private-session cookie (and its workspace) lasts after its last use.
    session_days: int = DEFAULT_SESSION_DAYS
    #: Hours instead of days (``citeproof serve --session-hours``); takes precedence when set.
    session_hours: int | None = None
    #: Limits of a server many people use at once (private sessions on a public server):
    #: a cap on the checks waiting on the whole server, a time limit per check, a quota per
    #: workspace and a free-space floor. ``None``: a server of one person or one group.
    hosted: HostedLimits | None = None
    #: Folder of the public website in its server layout (``scripts/build_site.py --layout
    #: server``), answered beside the checker at the same addresses as on a static host
    #: (:mod:`citeproof.web.site_files`). ``None``: no website.
    site_dir: Path | None = None
    #: Codes of the Google Search Console and Bing Webmaster Tools verification tags, written
    #: on the home page when the server serves the website.
    google_site_verification: str | None = None
    bing_site_verification: str | None = None
    #: Folder of the usage totals (``citeproof serve --usage-dir``): the server counts visits
    #: and checks as daily totals there, without keeping any address
    #: (:mod:`citeproof.pipeline.usage`). Only on a public server with private sessions
    #: (``hosted``); ``None``: nothing is counted.
    usage_dir: Path | None = None
    #: Addresses or networks of the reverse proxy besides loopback (``citeproof serve
    #: --trusted-proxy``), whose ``X-Real-IP`` header is believed: the Docker bridge gateway
    #: when nginx on the host reaches the server in a container. No other peer is believed.
    trusted_proxies: tuple[str, ...] = ()

    @property
    def session_lifetime(self) -> timedelta:
        """How long a private workspace and its cookie last after their last use."""
        if self.session_hours is not None:
            return timedelta(hours=self.session_hours)
        return timedelta(days=self.session_days)

    @property
    def tenancy_mode(self) -> TenancyMode:
        """Who shares what: one workspace, accounts, or private browser sessions."""
        if self.users_file is not None:
            return TenancyMode.ACCOUNTS
        if self.private_sessions:
            return TenancyMode.PRIVATE
        return TenancyMode.SINGLE

    def __post_init__(self) -> None:
        if not 0 <= self.port <= 65535:
            raise UsageError(f"port {self.port} is out of range (use 0-65535; 0 picks a free port)")
        if self.max_upload_bytes <= 0 or self.max_body_bytes <= 0:
            raise UsageError("the upload and request size limits must be positive")
        if self.token is not None and not self.token.get_secret_value().strip():
            raise UsageError("the bearer token is empty: give a non-empty --token or none at all")
        object.__setattr__(self, "allowed_hosts", normalize_hosts(self.allowed_hosts))
        if self.users_file is not None and self.token is not None:
            raise UsageError(
                "--users and --token do not go together: with a users file, each person signs in "
                "with their own access code"
            )
        if self.users_file is not None and self.private_sessions:
            raise UsageError("--users and --private-sessions do not go together: choose one of them")
        if not 1 <= self.session_days <= 400:
            raise UsageError("the session lifetime must be between 1 and 400 days")
        if self.session_hours is not None and not 1 <= self.session_hours <= MAX_SESSION_HOURS:
            raise UsageError(f"the session lifetime must be between 1 and {MAX_SESSION_HOURS} hours")
        for name, code in (
            ("CITEPROOF_GOOGLE_SITE_VERIFICATION", self.google_site_verification),
            ("CITEPROOF_BING_SITE_VERIFICATION", self.bing_site_verification),
        ):
            if code is not None and not _VERIFICATION_RE.fullmatch(code):
                raise UsageError(
                    f"{name} must be the code of the verification meta tag "
                    "(8 to 100 letters, digits, - and _)"
                )


def normalize_hosts(names: Sequence[str]) -> tuple[str, ...]:
    """Sorted, unique, lower-case host names as a ``Host`` header names them (IPv6 in brackets)."""
    out: set[str] = set()
    for raw in names:
        name = raw.strip().lower().rstrip(".")
        if not name:
            continue
        if ":" in name and not name.startswith("["):
            name = f"[{name}]"
        if any(c in name for c in "/@?# "):
            raise UsageError(f"allowed host {raw!r} is not a host name or address")
        out.add(name)
    return tuple(sorted(out))


def default_workspace(environ: Mapping[str, str], *, system: SystemName | None = None) -> Path:
    """Folder for projects created through the server when none is configured: ``projects`` in
    the per-user data directory (an absolute ``$XDG_DATA_HOME/citeproof`` on every system,
    else ``~/.local/share/citeproof`` on Linux, ``~/Library/Application Support/citeproof`` on
    macOS, ``%LOCALAPPDATA%\\citeproof`` on Windows)."""
    data = user_data_dir(environ, system=system)
    if data is None:
        raise UsageError("there is no place for the project workspace: no home directory is known")
    return data / "projects"


def web_session_value(token: SecretStr) -> str:
    """The web session cookie of a server with ``token``: an HMAC of the token, so the cookie
    never contains the token itself and changes when the token changes."""
    key = token.get_secret_value().encode("utf-8")
    return hmac.new(key, b"citeproof web session v1", hashlib.sha256).hexdigest()


# ----------------------------------------------------------------------------- errors
_TITLES: Final[Mapping[int, str]] = {
    400: "Bad request",
    401: "Authentication required",
    403: "Forbidden",
    404: "Not found",
    409: "Conflict",
    422: "Input cannot be processed",
    413: "Request too large",
    429: "Too many requests",
    500: "Internal error",
    503: "Engine unavailable",
}


def problem_status(exc: CiteProofError) -> int:
    """HTTP status of a CiteProof error (ARCHITECTURE.md section 16)."""
    if exc.code == "not_found":
        return 404
    if exc.code == "queue_full":
        return 429
    if exc.code in ("workspace_busy", "stale_selection"):
        return 409
    if exc.code == "server_busy":
        return 503
    if isinstance(exc, InputError):
        return 422
    if isinstance(exc, (UsageError, ConfigError)):
        return 400
    if isinstance(exc, SnapshotError):
        return 409
    if isinstance(exc, SandboxError):
        return 503
    if isinstance(exc, GateFailed):
        return 409
    if isinstance(exc, (StorageError, InternalError)):
        return 500
    return 500


def problem_response(
    status: int,
    code: str,
    detail: str,
    *,
    instance: str | None = None,
    headers: Mapping[str, str] | None = None,
    extra: Mapping[str, Any] | None = None,
) -> Response:
    """An RFC 9457 problem document with ``type = urn:citeproof:error:<code>``."""
    body: dict[str, Any] = {
        "type": f"urn:citeproof:error:{code}",
        "title": _TITLES.get(status) or HTTPStatus(status).phrase,
        "status": status,
        "detail": detail,
        "code": code,
    }
    if instance is not None:
        body["instance"] = instance
    if extra:
        body.update(extra)
    return Response(
        canonical_dumps(body), status_code=status, media_type=PROBLEM_MEDIA_TYPE, headers=dict(headers or {})
    )


_INTERNAL_DETAIL: Final = (
    "CiteProof hit an internal error. Nothing was changed by this request; please report the "
    "problem together with the request that caused it."
)
_NO_SPACE_DETAIL: Final = (
    "The server has no room for this upload just now (other uploads are under way). Nothing was "
    "saved: try again in a minute."
)
#: Errors of the server itself: the exception type, the route and an incident number only,
#: never the exception text or the request's data (it may hold a visitor's references).
_log = logging.getLogger("citeproof.server")


def _route_of(request: Request) -> str:
    """The route template of a request (``/runs/{run_id}``), never its own path or data."""
    route = request.scope.get("route")
    return str(getattr(route, "path", "")) or "(no route)"


def log_server_error(request: Request, exc: BaseException) -> str:
    """Log an error of the server itself without any visitor data; returns the incident id."""
    incident = secrets.token_hex(4)
    _log.error(
        "server error %s on %s %s (incident %s)",
        type(exc).__name__,
        request.method,
        _route_of(request),
        incident,
    )
    return incident


def _html_error(request: Request, status: int, code: str, detail: str) -> Response | None:
    """An HTML error page for a web UI path, when the web UI provides a renderer."""
    path = request.url.path
    if path == "/api" or path.startswith("/api/"):
        return None
    renderer = getattr(request.app.state, "html_error", None)
    if renderer is None:
        return None
    response: Response = renderer(request, status, code, detail)
    return response


async def _citeproof_error(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, CiteProofError)
    status = problem_status(exc)
    if status >= 500 and status != 503:
        log_server_error(request, exc)
    detail = _INTERNAL_DETAIL if isinstance(exc, InternalError) else str(exc) or exc.code
    page = _html_error(request, status, exc.code, detail)
    if page is None:
        page = problem_response(status, exc.code, detail, instance=request.url.path)
    if status in (429, 503):
        page.headers["Retry-After"] = str(RETRY_AFTER_S)
    return page


async def _validation_error(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, RequestValidationError)
    errors = []
    for err in exc.errors():
        loc = ".".join(str(part) for part in err.get("loc", ()))
        errors.append({"location": loc, "message": str(err.get("msg", "invalid value"))})
    errors.sort(key=lambda e: (e["location"], e["message"]))
    first = errors[0] if errors else {"location": "request", "message": "invalid request"}
    detail = f"{first['location']}: {first['message']}"
    if len(errors) > 1:
        detail += f" (and {len(errors) - 1} more problem{'s' if len(errors) > 2 else ''})"
    return problem_response(400, "usage", detail, instance=request.url.path, extra={"errors": errors})


_HTTP_CODES: Final[Mapping[int, str]] = {
    400: "usage",
    401: "auth",
    403: "forbidden",
    404: "not_found",
    405: "usage.method",
    413: "input.too_large",
}


async def _http_error(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, StarletteHTTPException)
    status = exc.status_code
    code = _HTTP_CODES.get(status, "http")
    if status == 404 and exc.detail in (None, "Not Found"):
        detail = f"there is no resource at {request.url.path}; the API lives under {API_PREFIX}"
    elif status == 405:
        detail = f"{request.method} is not supported for {request.url.path}"
    else:
        detail = str(exc.detail) if exc.detail else HTTPStatus(status).phrase
    if status == 404 and exc.detail in (None, "Not Found"):
        page = _html_error(request, status, code, "There is no page at this address.")
    else:
        page = _html_error(request, status, code, detail)
    if page is not None:
        return page
    return problem_response(status, code, detail, instance=request.url.path, headers=exc.headers)


async def _unexpected_error(request: Request, exc: Exception) -> Response:
    if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
        # the upload spool or the data volume is full: a busy server, not a fault
        log_server_error(request, exc)
        page = _html_error(request, 503, "server_busy", _NO_SPACE_DETAIL)
        if page is not None:
            return page
        return problem_response(503, "server_busy", _NO_SPACE_DETAIL, instance=request.url.path)
    log_server_error(request, exc)
    page = _html_error(request, 500, "internal", _INTERNAL_DETAIL)
    if page is not None:
        return page
    return problem_response(500, "internal", _INTERNAL_DETAIL, instance=request.url.path)


# ----------------------------------------------------------------------------- responses
def json_response(
    value: Any, *, status_code: int = 200, headers: Mapping[str, str] | None = None
) -> Response:
    """Canonical JSON in export form: models are exported without their PRIVATE fields."""
    return Response(
        canonical_dumps(export_jsonable(value)),
        status_code=status_code,
        media_type="application/json",
        headers=dict(headers or {}),
    )


def _cursor_scope(scope: str) -> str:
    return hashlib.sha256(scope.encode("utf-8", "surrogateescape")).hexdigest()[:16]


def _encode_cursor(scope: str, key: Sequence[str | int]) -> str:
    raw = canonical_dumps({"k": list(key), "s": _cursor_scope(scope)}).rstrip(b"\n")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _decode_cursor(cursor: str, scope: str) -> tuple[str | int, ...]:
    invalid = UsageError("invalid cursor: use the next_cursor value of the previous page unchanged")
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
    except (ValueError, binascii.Error, UnicodeError):
        raise invalid from None
    if not isinstance(data, dict) or not isinstance(data.get("k"), list):
        raise invalid
    if data.get("s") != _cursor_scope(scope):
        raise UsageError("this cursor belongs to another listing or another filter: start again without it")
    key = data["k"]
    if not all(isinstance(part, (str, int)) and not isinstance(part, bool) for part in key):
        raise invalid
    return tuple(key)


def paginate[T](
    items: Sequence[T],
    *,
    key: Callable[[T], tuple[str | int, ...]],
    scope: str,
    cursor: str | None,
    limit: int,
    render: Callable[[T], Any] | None = None,
) -> Response:
    """One page of a sorted list: ``{"items", "next_cursor", "total", "limit"}``.

    ``key`` is a total order of the items (strings and integers only); the list is sorted by it.
    The cursor is opaque: it encodes the key of the last item of the page and the listing it
    belongs to (``scope``: the resource and its filters), so pages stay stable when items are
    added before or after the page. ``render`` turns an item into its JSON form (default: the
    item itself, exported without PRIVATE fields).
    """
    if not 1 <= limit <= MAX_LIMIT:
        raise UsageError(f"limit must be between 1 and {MAX_LIMIT} (got {limit})")
    ordered = sorted(items, key=key)
    keys = [key(item) for item in ordered]
    start = 0
    if cursor:
        after = _decode_cursor(cursor, scope)
        try:
            start = next(i for i, k in enumerate(keys) if k > after)
        except StopIteration:
            start = len(ordered)
        except TypeError:
            raise UsageError(
                "invalid cursor: use the next_cursor value of the previous page unchanged"
            ) from None
    page = ordered[start : start + limit]
    more = start + limit < len(ordered)
    next_cursor = _encode_cursor(scope, keys[start + limit - 1]) if more else None
    out = [render(item) if render is not None else item for item in page]
    return json_response({"items": out, "limit": limit, "next_cursor": next_cursor, "total": len(ordered)})


# ----------------------------------------------------------------------------- dependencies
def get_services(request: Request) -> LocalServices:
    """The application services of this request (a FastAPI dependency): on a server with
    accounts or private sessions, those of the person who sent it; otherwise the app's."""
    services: LocalServices | None = getattr(request.state, "services", None)
    if services is None:
        services = request.app.state.services
    return services


def get_tenant(request: Request) -> Tenant | None:
    """The account or private session of this request (``None`` on a single-user server)."""
    tenant: Tenant | None = getattr(request.state, "tenant", None)
    return tenant


def get_settings(request: Request) -> ApiSettings:
    """The :class:`ApiSettings` of this app (a FastAPI dependency)."""
    settings: ApiSettings = request.app.state.settings
    return settings


# ----------------------------------------------------------------------------- middleware
def _host_name(value: str) -> str:
    """The host part of a ``Host`` header or an origin's netloc (no port)."""
    value = value.strip()
    if value.startswith("["):
        end = value.find("]")
        return value[: end + 1] if end != -1 else value
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


_DEFAULT_PORTS: Final[Mapping[str, int]] = {"http": 80, "https": 443}


def _split_host_port(netloc: str, scheme: str) -> tuple[str, int | None]:
    """``(host, port)`` of a ``Host`` header or an origin's netloc; the scheme's default port
    when none is written, ``None`` when the port is not a number."""
    netloc = netloc.strip().lower()
    if netloc.startswith("["):
        end = netloc.find("]")
        host, rest = (netloc[: end + 1], netloc[end + 1 :]) if end != -1 else (netloc, "")
        port_text = rest[1:] if rest.startswith(":") else ""
    elif netloc.count(":") == 1:
        host, port_text = netloc.split(":", 1)
    else:
        host, port_text = netloc, ""
    if not port_text:
        return host, _DEFAULT_PORTS.get(scheme)
    if not (port_text.isascii() and port_text.isdigit()):
        return host, None
    return host, int(port_text)


def _same_origin(origin: str, request: Request) -> bool:
    """True when ``origin`` has the scheme, host and port of the request itself. A server told
    that it sits behind an HTTPS proxy (``--secure-cookies``) takes a plain HTTP request for the
    HTTPS request the browser made to the proxy."""
    parts = urlsplit(origin)
    if not parts.netloc or parts.scheme not in _DEFAULT_PORTS:
        return False
    scheme = request.url.scheme
    if scheme == "http" and cookie_secure(request):
        scheme = "https"
    if parts.scheme != scheme:
        return False
    o_host, o_port = _split_host_port(parts.netloc, parts.scheme)
    r_host, r_port = _split_host_port(request.headers.get("host", ""), scheme)
    return o_port is not None and (o_host, o_port) == (r_host, r_port)


def _security_headers(response: Response, *, api: bool) -> None:
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    response.headers.setdefault("Permissions-Policy", PERMISSIONS_POLICY)
    if api:
        response.headers.setdefault("Cache-Control", "no-store")


def cookie_secure(request: Request) -> bool:
    """Whether cookies set for ``request`` carry the ``Secure`` flag (HTTPS, or a server that
    was told it sits behind an HTTPS proxy)."""
    settings = getattr(request.app.state, "settings", None)
    return request.url.scheme == "https" or bool(getattr(settings, "secure_cookies", False))


def request_cookie_name(request: Request, name: str) -> str:
    """The name of cookie ``name`` for ``request``: ``__Host-`` prefixed when cookies are
    ``Secure`` (:func:`citeproof.pipeline.tenancy.cookie_name`)."""
    return cookie_name(name, secure=cookie_secure(request))


def _not_found(request: Request, path: str) -> Response:
    page = _html_error(request, 404, "not_found", "There is no page at this address.")
    if page is not None:
        return page
    return problem_response(404, "not_found", f"there is no resource at {path}", instance=path)


def _auth_required(path: str) -> Response:
    return problem_response(
        401,
        "auth",
        "this server has accounts: send 'Authorization: Bearer <access code>' with the access code "
        "given by 'citeproof users add'",
        instance=path,
        headers={"WWW-Authenticate": 'Bearer realm="citeproof"'},
    )


async def _enter_tenant(
    request: Request, tenancy: Tenancy, *, path: str, api: bool
) -> tuple[Response | None, str | None]:
    """Find the account or private session of a request and give the request its services.

    Returns a response that ends the request (sign-in needed, or a page only administrators
    may open), and a private-session cookie value to set on the response.
    """
    open_path = (
        path.startswith(_WEB_OPEN_PREFIXES)
        or path in _WEB_OPEN_PATHS
        or path in _OPEN_PATHS
        or path == WEB_LOGOUT_PATH
    )
    reading = request.method in _READ_METHODS
    tenant: Tenant | None = None
    cookie: str | None = None
    if tenancy.mode is TenancyMode.ACCOUNTS:
        header = request.headers.get("authorization", "")
        if api and header:
            scheme, _, given = header.partition(" ")
            if scheme.lower() == "bearer" and given.strip():
                tenant = await run_in_threadpool(tenancy.bearer, given.strip())
            if tenant is None and not open_path:
                return _auth_required(path), None
        else:
            sid = request.cookies.get(request_cookie_name(request, ACCOUNT_COOKIE), "")
            tenant = tenancy.account_session(sid) if sid else None
            if tenant is None and not open_path:
                if not api and reading:
                    return _login_redirect(request), None
                if api:
                    return _auth_required(path), None
                return problem_response(
                    401, "auth", "sign in on the web page first: this server has accounts", instance=path
                ), None
            if tenant is not None and api and not reading and not open_path:
                # the web pages change data through their own forms; API clients send the code
                return _auth_required(path), None
    else:
        fetch_site = request.headers.get("sec-fetch-site", "").lower()
        navigate = request.headers.get("sec-fetch-mode", "").lower() == "navigate"
        # a request from another site that carries no cookie (an image, a script) must not
        # replace this browser's session cookie with a new one
        may_create = (
            not open_path and (fetch_site in ("", "none", "same-origin") or navigate) and _has_route(request)
        )
        if tenancy.sweep_due():
            await run_in_threadpool(tenancy.sweep)
        tenant, cookie = tenancy.private_session(
            request.cookies.get(request_cookie_name(request, PRIVATE_COOKIE)), may_create=may_create
        )
    request.state.tenant = tenant
    request.state.services = (
        tenancy.anonymous if tenant is None else tenancy.services_for(tenant, write=not reading)
    )
    if path in ADMIN_ONLY_PATHS and (tenant is None or not tenant.admin):
        return _not_found(request, path), None
    return None, cookie


def _has_route(request: Request) -> bool:
    """Whether a route of the server answers the address of ``request``. An address no route
    answers (a mistyped or former address) gets the not-found page without a new session."""
    app = request.scope.get("app")
    routes = getattr(getattr(app, "router", None), "routes", None)
    if routes is None:
        return True
    return any(route.matches(request.scope)[0] is not Match.NONE for route in routes)


#: Key of the visitor-address hashes of this process (new at each start; never stored).
_ADDRESS_KEY: Final = secrets.token_bytes(32)


def trusted_client_ip(
    request: Request, proxies: Collection[str] = ()
) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """The visitor's network address in the ``X-Real-IP`` header that the reverse proxy
    sets (the nginx site file overwrites whatever a client sent). The header is trusted only
    from a loopback address (nginx on this machine) or one of ``proxies``
    (``--trusted-proxy``: the Docker bridge gateway in front of the container); otherwise,
    and without the header, ``None``. Callers keep the address in local variables only: it is
    never stored or logged."""
    client = request.client.host if request.client is not None else ""
    return trusted_ip(client, request.headers.get("x-real-ip", ""), proxies)


def visitor_address(request: Request, proxies: Collection[str] = ()) -> str | None:
    """The opaque key of the visitor's network address on a server many people use: a keyed
    hash of the trusted ``X-Real-IP`` header (:func:`trusted_client_ip`), or ``None``. The
    address itself is neither kept nor logged."""
    if trusted_client_ip(request, proxies) is None:
        return None
    given = request.headers.get("x-real-ip", "").strip()
    return hmac.new(_ADDRESS_KEY, given.encode("ascii"), hashlib.sha256).hexdigest()[:24]


def _guard(
    settings: ApiSettings,
    tenancy: Tenancy | None = None,
    site: Site | None = None,
    usage: UsageCounter | None = None,
) -> Callable[[Request, Callable[[Request], Awaitable[Response]]], Awaitable[Response]]:
    token = settings.token.get_secret_value().encode("utf-8") if settings.token is not None else None
    session = web_session_value(settings.token) if settings.token is not None else None
    loopback_only = is_loopback(settings.host)
    # Without a token, a server on another address still answers only the named hosts (no DNS
    # rebinding: a web page on another site cannot reach it through a name of its own).
    allowed = frozenset(settings.allowed_hosts) if token is None and not loopback_only else frozenset()
    # names a reverse proxy on this machine passes on to a server on a loopback address
    proxied = frozenset(settings.allowed_hosts) if loopback_only else frozenset()
    proxies = settings.trusted_proxies

    async def guard(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        path = request.url.path
        api = path == "/api" or path.startswith("/api/")
        # a file of the public website: open to everyone, answered before any session
        public = site is not None and not api and request.method in _READ_METHODS and site.answers(path)
        response = _check_request(
            request,
            path=path,
            api=api,
            token=token,
            loopback_only=loopback_only,
            session=session,
            allowed_hosts=allowed,
            proxied_hosts=proxied,
            public=public,
        )
        if public and response is None and site is not None:
            response = site.response(request)
            _security_headers(response, api=False)
            return response
        cookie: str | None = None
        if response is None and tenancy is not None:
            response, cookie = await _enter_tenant(request, tenancy, path=path, api=api)
        counted: Tenant | None = None
        if response is None and tenancy is not None:
            counted = getattr(request.state, "tenant", None)
            if counted is not None and not tenancy.enter_request(counted):
                counted = None
                response = problem_response(
                    409,
                    "workspace_busy",
                    "your checks are being deleted: try again in a moment",
                    instance=path,
                )
        if response is None:
            hosted = tenancy is not None and tenancy.hosted is not None
            address = VISITOR_ADDRESS.set(visitor_address(request, proxies) if hosted else None)
            country = VISITOR_COUNTRY.set(_visitor_country(request, usage, proxies))
            via_api = VISITOR_VIA_API.set(api)
            try:
                response = await call_next(request)
            finally:
                VISITOR_VIA_API.reset(via_api)
                VISITOR_COUNTRY.reset(country)
                VISITOR_ADDRESS.reset(address)
                if counted is not None and tenancy is not None:
                    tenancy.leave_request(counted)
            # a workspace deleted by this request ends its session: its cookie is not renewed
            if cookie is not None and not getattr(request.state, "workspace_deleted", False):
                response.set_cookie(
                    request_cookie_name(request, PRIVATE_COOKIE),
                    cookie,
                    max_age=int(settings.session_lifetime.total_seconds()),
                    httponly=True,
                    samesite="lax",
                    secure=cookie_secure(request),
                    path="/",
                )
        _security_headers(response, api=api)
        if path not in _INDEXED_PATHS:
            # people's checks, settings, sign-in, errors and the REST API stay out of search
            response.headers.setdefault("X-Robots-Tag", "noindex")
        if path.startswith("/static/"):
            # always revalidated (ETag): after an update no browser keeps the old style sheet
            response.headers.setdefault("Cache-Control", "no-cache")
        return response

    return guard


def _visitor_country(
    request: Request, usage: UsageCounter | None, proxies: Collection[str] = ()
) -> Callable[[], str | None] | None:
    """How to find the visitor's country, for a request that may start a check on a server
    that counts its use. The country is looked up only when a check is accepted (the run
    queue calls this), never for other requests. ``None`` (counted as unknown) for a browser
    that objects to counting (GPC, DNT) and for a request that did not come through the
    trusted proxy."""
    if usage is None or request.method not in _UNSAFE_METHODS:
        return None
    if objects_to_counting({k.lower(): v for k, v in request.headers.items()}):
        return None
    ip = trusted_client_ip(request, proxies)
    if ip is None:
        return None
    return lambda: usage.country_of(ip)


def _has_session(request: Request, session: str | None) -> bool:
    """True when the request carries the web session cookie of this server."""
    if session is None:
        return False
    given = request.cookies.get(request_cookie_name(request, WEB_SESSION_COOKIE), "")
    return hmac.compare_digest(given.encode("utf-8", "replace"), session.encode("ascii"))


def _login_redirect(request: Request) -> Response:
    target = request.url.path
    if request.url.query:
        target += "?" + request.url.query
    return Response(
        status_code=303,
        headers={"Location": f"{WEB_LOGIN_PATH}?next={quote(target, safe='/')}", "Cache-Control": "no-store"},
    )


def _check_request(
    request: Request,
    *,
    path: str,
    api: bool,
    token: bytes | None,
    loopback_only: bool,
    session: str | None = None,
    allowed_hosts: frozenset[str] = frozenset(),
    proxied_hosts: frozenset[str] = frozenset(),
    public: bool = False,
) -> Response | None:
    """The answer that ends a request before it reaches its route: a wrong host, a form from
    another site, or a missing token. ``public``: a file of the public website, which needs
    no token."""
    host = _host_name(request.headers.get("host", ""))
    if loopback_only and not is_loopback(host) and host.strip().lower().rstrip(".") not in proxied_hosts:
        return problem_response(
            400,
            "usage.host",
            "this server only answers requests addressed to a loopback host such as 127.0.0.1 or localhost",
            instance=path,
        )
    if allowed_hosts and host.strip().lower().rstrip(".") not in allowed_hosts:
        return problem_response(
            400,
            "usage.host",
            "this server only answers requests addressed to "
            + ", ".join(sorted(allowed_hosts))
            + ": add the name to CITEPROOF_ALLOWED_HOSTS, or protect the server with a token",
            instance=path,
        )
    if request.method in _UNSAFE_METHODS:
        fetch_site = request.headers.get("sec-fetch-site", "").lower()
        if fetch_site not in ("", "same-origin", "none"):
            return _cross_origin(path)  # cross-site and same-site (another port or subdomain)
        origin = request.headers.get("origin")
        if origin is not None and origin != "null":
            if not _same_origin(origin, request):
                return _cross_origin(path)
        elif origin == "null" and fetch_site != "same-origin":
            # Under this server's "Referrer-Policy: no-referrer" a browser sends "Origin: null"
            # with the forms of its own pages; "Sec-Fetch-Site: same-origin" (set by the
            # browser, never by a page) tells them apart from opaque origins elsewhere.
            return _cross_origin(path)
    if (
        not api
        and not public
        and token is not None
        and not path.startswith(_WEB_OPEN_PREFIXES)
        and path not in _WEB_OPEN_PATHS
        and not _has_session(request, session)
    ):
        if request.method in _READ_METHODS:
            return _login_redirect(request)
        return problem_response(
            401, "auth", "sign in on the web page first: this server requires its token", instance=path
        )
    if api and token is not None and path not in _OPEN_PATHS:
        header = request.headers.get("authorization", "")
        scheme, _, given = header.partition(" ")
        if not header and request.method in _READ_METHODS and _has_session(request, session):
            return None  # the web pages read the API with their session cookie
        if scheme.lower() != "bearer" or not hmac.compare_digest(given.strip().encode("utf-8"), token):
            return problem_response(
                401,
                "auth",
                "this server requires a bearer token: send 'Authorization: Bearer <token>' with the "
                "token given to 'citeproof serve --token'",
                instance=path,
                headers={"WWW-Authenticate": 'Bearer realm="citeproof"'},
            )
    return None


class _BodyTooLarge(HTTPException):
    """A request body passed its size limit while it was being read (an HTTP error, so that
    the body parsers pass it on as ``413`` instead of a generic parse error)."""

    def __init__(self, limit: int) -> None:
        super().__init__(413, f"the request body is larger than the limit of {limit} bytes for this route")


def _replay(body: bytes, receive: Any) -> Any:
    """An ASGI ``receive`` that hands out ``body`` once, then defers to the real one."""
    sent = False

    async def replay() -> Any:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()

    return replay


#: Largest body of a JSON or url-encoded request carrying a pasted reference list: the longest
#: list a server accepts (``input.max_reflist_chars`` at most 1,000,000 characters) written
#: with ``\\uXXXX\\uXXXX`` escapes (12 bytes a character), plus room for the rest of the body.
PASTE_BODY_BYTES: Final = 12 * 1_000_000 + 64 * 1024


def _pasted_list_body(path: str, content_type: str) -> bool:
    if not (
        content_type.startswith("application/json")
        or content_type.startswith("application/x-www-form-urlencoded")
    ):
        return False
    api_inputs = path.startswith(f"{API_PREFIX}/projects/") and path.endswith("/inputs")
    web_inputs = path in WEB_UPLOAD_PATHS or (path.startswith("/projects/") and path.endswith("/inputs"))
    return api_inputs or (web_inputs and content_type.startswith("application/x-www-form-urlencoded"))


class BodyLimitMiddleware:
    """Refuse request bodies above their limit with ``413 input.too_large``.

    File uploads (multipart ``POST`` of project inputs and the snapshot import, through the API
    or the web pages, and the web UI's new check form) may be as long
    as ``max_upload_bytes`` in all (plus room for the multipart framing); every other body at
    most ``max_body_bytes``, except a pasted reference list sent as JSON or a url-encoded form
    (:data:`PASTE_BODY_BYTES`). The ``Content-Length``
    header is checked first, and the bytes actually received are counted, so a chunked body
    cannot pass the limit either; small bodies are read whole before the route sees them.
    """

    def __init__(self, app: Any, settings: ApiSettings) -> None:
        self.app = app
        self.settings = settings

    def limit(self, method: str, path: str, content_type: str) -> int:
        multipart = content_type.startswith("multipart/form-data")
        if method == "POST" and (
            path == f"{API_PREFIX}/snapshots/import"
            or (path.startswith(f"{API_PREFIX}/projects/") and path.endswith("/inputs") and multipart)
            or (multipart and path in WEB_UPLOAD_PATHS)
            or (multipart and path.startswith("/projects/") and path.endswith("/inputs"))
            or (multipart and path == "/snapshots/import")
        ):
            return self.settings.max_upload_bytes + _MULTIPART_OVERHEAD
        if method == "POST" and _pasted_list_body(path, content_type):
            # a pasted reference list in JSON or a url-encoded form: as long as the longest list a
            # server may accept, so the list limits answer, not the body limit
            return max(self.settings.max_body_bytes, PASTE_BODY_BYTES)
        return self.settings.max_body_bytes

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", ())}
        path = str(scope.get("path", ""))
        limit = self.limit(str(scope.get("method", "")), path, headers.get("content-type", "").lower())
        declared = headers.get("content-length", "").strip()
        if declared.isascii() and declared.isdigit() and int(declared) > limit:
            await self._refuse(scope, receive, send, limit, path)
            return
        if limit == self.settings.max_body_bytes:
            # small bodies: read them whole (bounded) before the app sees the request
            body = bytearray()
            while True:
                message = await receive()
                if message.get("type") != "http.request":
                    break
                body.extend(message.get("body", b""))
                if len(body) > limit:
                    await self._refuse(scope, receive, send, limit, path)
                    return
                if not message.get("more_body", False):
                    break
            await self.app(scope, _replay(bytes(body), receive), send)
            return
        received = 0
        started = False

        async def limited_receive() -> Any:
            nonlocal received
            message = await receive()
            if message.get("type") == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise _BodyTooLarge(limit)
            return message

        async def tracking_send(message: Any) -> None:
            nonlocal started
            if message.get("type") == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except _BodyTooLarge:
            if started:
                raise
            await self._refuse(scope, receive, send, limit, path)
        except BaseExceptionGroup as group:
            # the multipart parser reads the body inside a task group, which wraps the error
            if started or group.subgroup(_BodyTooLarge) is None:
                raise
            await self._refuse(scope, receive, send, limit, path)

    @staticmethod
    async def _refuse(scope: Any, receive: Any, send: Any, limit: int, path: str) -> None:
        response = problem_response(
            413,
            "input.too_large",
            f"the request body is larger than the limit of {limit} bytes for this route",
            instance=path,
            headers={"Connection": "close"},
        )
        _security_headers(response, api=True)
        await response(scope, receive, send)


class HeadAsGetMiddleware:
    """Answer ``HEAD`` like ``GET`` with the same status and headers and no body.

    Link checkers, uptime probes and browser prefetches send ``HEAD``; the routes declare
    only ``GET``, so without this they would see ``405``.
    """

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") != "http" or scope.get("method") != "HEAD":
            await self.app(scope, receive, send)
            return

        async def headless_send(message: Any) -> None:
            if message.get("type") == "http.response.body":
                if message.get("more_body", False):
                    return
                message = {"type": "http.response.body", "body": b"", "more_body": False}
            await send(message)

        await self.app({**scope, "method": "GET"}, receive, headless_send)


def _cross_origin(path: str) -> Response:
    return problem_response(
        403,
        "forbidden.origin",
        "requests that change data must come from this server's own pages or from a non-browser client",
        instance=path,
    )


# ----------------------------------------------------------------------------- factory
def _register(app: FastAPI, package: str, names: Sequence[str], *, prefix: str | None) -> tuple[str, ...]:
    registered: list[str] = []
    for name in names:
        try:
            module = importlib.import_module(f"{package}.{name}")
        except ModuleNotFoundError as exc:
            if exc.name == f"{package}.{name}":
                continue
            raise
        router = getattr(module, "router", None)
        register = getattr(module, "register", None)
        if callable(register):
            register(app)  # a module that mounts more than one router (pages plus static files)
        elif router is not None:
            app.include_router(router, prefix=prefix or "")
        else:
            continue
        registered.append(name)
    return tuple(registered)


async def _sweep_forever(tenancy: Tenancy) -> None:
    """Delete expired private workspaces every :data:`SWEEP_INTERVAL_S` while the server runs
    (also when no request comes in). An error never ends the sweeper: it is logged (its type
    only) and the next sweep tries again."""
    while True:
        try:
            await run_in_threadpool(tenancy.sweep)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _log.error("sweep of expired workspaces failed: %s", type(exc).__name__)
        await asyncio.sleep(SWEEP_INTERVAL_S)


def create_app(settings: ApiSettings | None = None, *, services: LocalServices | None = None) -> FastAPI:
    """The FastAPI application.

    ``services`` are the application services to use; without them the app opens the local
    services over ``settings.roots`` and ``settings.workspace`` and closes them on shutdown.
    A non-loopback ``settings.host`` without ``settings.host_explicit`` is refused
    (:class:`~citeproof.errors.UsageError`).
    """
    cfg = settings if settings is not None else ApiSettings()
    check_bind(cfg.host, explicit=cfg.host_explicit)
    owned = services is None
    mode = cfg.tenancy_mode
    workspace = cfg.workspace if cfg.workspace is not None else default_workspace(cfg.env or os.environ)
    if services is not None:
        svc = services
    elif mode is TenancyMode.SINGLE:
        svc = open_services(roots=cfg.roots, workspace=workspace)
    else:
        # the projects of each person live in their own folder below the workspace
        svc = open_services(roots=(), workspace=None)
    tenancy: Tenancy | None = None
    if mode is not TenancyMode.SINGLE:
        try:
            tenancy = Tenancy(
                mode=mode,
                base=svc,
                workspace=workspace,
                shared_roots=cfg.roots,
                share_projects=cfg.share_projects,
                users_file=cfg.users_file,
                lifetime=cfg.session_lifetime,
                hosted=cfg.hosted if mode is TenancyMode.PRIVATE else None,
            )
        except BaseException:
            if owned:
                svc.close()
            raise

    counter: UsageCounter | None = None
    if cfg.usage_dir is not None:
        if tenancy is None or tenancy.hosted is None:
            if owned:
                svc.close()
            raise UsageError(
                "usage counting applies to a public server with private sessions only "
                "(--private-sessions with --host or --allowed-host)"
            )
        counter = _open_counter(cfg.usage_dir)
        svc.worker.usage = counter

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        sweeper = (
            asyncio.create_task(_sweep_forever(tenancy))
            if tenancy is not None and tenancy.mode is TenancyMode.PRIVATE
            else None
        )
        flusher = asyncio.create_task(_flush_forever(counter)) if counter is not None else None
        try:
            yield
        finally:
            for task in (sweeper, flusher):
                if task is not None:
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task
            # the checks stop first (a running one is asked to stop, the waiting ones are
            # dropped), so that the totals written last count them as stopped
            try:
                if owned:
                    svc.close()
            finally:
                if counter is not None:
                    svc.worker.usage = None
                    await run_in_threadpool(_close_counter, counter)

    app = FastAPI(
        title="CiteProof",
        version=__version__,
        description=OPENAPI_DESCRIPTION,
        docs_url=None,
        redoc_url=None,
        swagger_ui_oauth2_redirect_url=None,
        openapi_url=f"{API_PREFIX}/openapi.json",
        lifespan=lifespan,
    )
    app.state.settings = cfg
    # with accounts or private sessions, a request sees only the services of its own person;
    # the app-wide services know no project at all
    app.state.services = svc if tenancy is None else tenancy.anonymous
    app.state.tenancy = tenancy
    app.state.web_session = web_session_value(cfg.token) if cfg.token is not None else None
    app.add_exception_handler(CiteProofError, _citeproof_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(StarletteHTTPException, _http_error)
    app.add_exception_handler(Exception, _unexpected_error)
    app.state.api_routes = _register(app, "citeproof.api.routes", ROUTE_MODULES, prefix=API_PREFIX)
    app.state.web_modules = _register(app, "citeproof.web", WEB_MODULES, prefix=None)
    site = _without_routes(_load_site(cfg.site_dir), app)
    # the public numbers of this server (GET /api/v1/usage, the website's live parts and the
    # pages of the checker): computed at most once a minute
    app.state.usage = counter
    app.state.usage_summary = _summary_cache(counter)
    if site is not None and counter is not None:
        site = site.with_fragments(
            _usage_fragments(app.state.usage_summary, counter), seconds=USAGE_SUMMARY_S
        )
    # the public website beside the checker (None: none); read by the pages of the web UI
    app.state.site = site
    app.middleware("http")(_guard(cfg, tenancy, site, counter))
    app.add_middleware(BodyLimitMiddleware, settings=cfg)
    app.add_middleware(HeadAsGetMiddleware)
    if counter is not None:
        # outermost: it sees HEAD as HEAD and the answer as it leaves
        pages = counted_pages(site.files if site is not None else ())
        app.add_middleware(UsageMiddleware, counter=counter, pages=pages, proxies=cfg.trusted_proxies)
    if tenancy is not None and tenancy.mode is TenancyMode.PRIVATE and app.state.web_modules:
        # forms a visitor has open stay valid when the server restarts (an update)
        app.state.web_csrf_secret = form_key(workspace)
    return app


#: Seconds between two writes of the usage totals, and between two looks at the country
#: database file (a monthly replacement is picked up without a restart).
USAGE_FLUSH_S: Final = 60.0
USAGE_RELOAD_S: Final = 600.0
#: Seconds the public usage numbers are kept once computed.
USAGE_SUMMARY_S: Final = 60.0


def _open_counter(folder: Path) -> UsageCounter:
    """The usage counter of ``--usage-dir`` (its country database, when there is one)."""
    from citeproof.adapters.ip_country import DATABASE_FILE, IpCountry

    database = folder / DATABASE_FILE
    countries = IpCountry.open(database) if database.exists() else None
    return UsageCounter(folder, countries).open()


def _close_counter(counter: UsageCounter) -> None:
    try:
        counter.close()
    except Exception as exc:
        _log.error("writing the usage totals at shutdown failed: %s", type(exc).__name__)


async def _flush_forever(counter: UsageCounter) -> None:
    """Write the usage totals every :data:`USAGE_FLUSH_S` (which also starts a new day at
    midnight UTC, dropping the day's key) and look for a new country database every
    :data:`USAGE_RELOAD_S`. An error never ends the task."""
    loop = asyncio.get_running_loop()
    last_reload = loop.time()
    while True:
        await asyncio.sleep(USAGE_FLUSH_S)
        try:
            await run_in_threadpool(counter.flush)
            countries = counter.countries
            if countries is not None and loop.time() - last_reload >= USAGE_RELOAD_S:
                last_reload = loop.time()
                await run_in_threadpool(countries.maybe_reload, today=datetime.now(UTC).date())
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _log.error("writing the usage totals failed: %s", type(exc).__name__)


def _summary_now() -> datetime:
    """The time the public numbers are computed at (they end at the midnight UTC before it)."""
    return datetime.now(UTC)


def _summary_cache(counter: UsageCounter | None) -> Callable[[], dict[str, object]]:
    """``app.state.usage_summary``: the public object of :func:`public_summary`, kept for
    :data:`USAGE_SUMMARY_S`."""
    from citeproof.pipeline.countries import load_countries
    from citeproof.pipeline.usage import public_summary, summary_off, summary_unavailable

    if counter is None:
        return summary_off
    countries = load_countries()
    lock = threading.Lock()
    kept: list[tuple[float, dict[str, object]]] = []

    def summary() -> dict[str, object]:
        now = time.monotonic()
        with lock:
            if kept and kept[0][0] > now:
                return copy.deepcopy(kept[0][1])
        totals = counter.snapshot()
        body = (
            summary_unavailable()
            if totals is None
            else public_summary(totals, now=_summary_now(), countries=countries)
        )
        with lock:
            kept[:] = [(now + USAGE_SUMMARY_S, body)]
        return copy.deepcopy(body)

    return summary


#: The live parts of the website's pages that a counting server fills in, and the templates
#: (``citeproof/web/templates/site/``) that make them.
USAGE_FRAGMENTS: Final[Mapping[str, str]] = {
    "usage-online": "site/_usage_online.html.j2",
    "counting-note": "site/_counting_note.html.j2",
    "counting-privacy": "site/_counting_privacy.html.j2",
}


def _usage_fragments(
    summary: Callable[[], dict[str, object]], counter: UsageCounter
) -> dict[str, Callable[[], str]]:
    """The fragments of :data:`USAGE_FRAGMENTS`, each rendered with ``usage`` (the public
    object) and ``country_database`` (whether countries are looked up). A missing template
    raises, and the page keeps its fallback."""
    from citeproof.web.site_files import render_fragment

    def fragment(template: str) -> Callable[[], str]:
        return lambda: render_fragment(
            template, usage=summary(), country_database=counter.countries is not None
        )

    return {name: fragment(template) for name, template in USAGE_FRAGMENTS.items()}


def _load_site(folder: Path | None) -> Site | None:
    """The public website of ``folder`` (``--site-dir``), or ``None``. A folder without a
    usable server build logs one warning and the server runs without the website: the
    checker never depends on it."""
    if folder is None:
        return None
    from citeproof.web.site_files import SiteUnavailable, load_site

    try:
        return load_site(folder)
    except SiteUnavailable as exc:
        _log.warning("the public website is not served: %s", exc)
        return None


def _without_routes(site: Site | None, app: FastAPI) -> Site | None:
    """``site`` without the addresses a route of the server answers: a file of the website
    never takes the place of a page of the checker (it would be answered first). Each such
    file is logged once and left out."""
    if site is None:
        return None
    taken = [
        address
        for address in (*site.files, *site.redirects)
        if any(
            route.matches({"type": "http", "path": address, "root_path": "", "method": "GET"})[0]
            is not Match.NONE
            for route in app.router.routes
        )
    ]
    for address in sorted(set(taken)):
        _log.warning("the website's %s is not served: it is an address of the checker", address)
    return site.without(taken) if taken else site


class _QuietTracebacks(logging.Filter):
    """Drop the traceback uvicorn logs for an error a request raised: its text can hold a
    visitor's data. The server logs such errors itself, without it (:func:`log_server_error`)."""

    def filter(self, record: logging.LogRecord) -> bool:
        return not str(record.msg).startswith("Exception in ASGI application")


def server_log_config() -> dict[str, Any]:
    """Logging of ``citeproof serve``: warnings and errors only, one line each, no request data."""
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "filters": {"quiet": {"()": _QuietTracebacks}},
        "formatters": {"plain": {"format": "%(asctime)s %(levelname)s %(name)s: %(message)s"}},
        "handlers": {
            "stderr": {
                "class": "logging.StreamHandler",
                "formatter": "plain",
                "filters": ["quiet"],
                "stream": "ext://sys.stderr",
            }
        },
        "loggers": {
            "uvicorn": {"handlers": ["stderr"], "level": "WARNING", "propagate": False},
            "uvicorn.error": {"handlers": ["stderr"], "level": "WARNING", "propagate": False},
            "uvicorn.access": {"handlers": [], "level": "CRITICAL", "propagate": False},
            "citeproof": {"handlers": ["stderr"], "level": "WARNING", "propagate": False},
        },
    }


def uvicorn_options() -> dict[str, Any]:
    """The uvicorn settings of ``citeproof serve`` (no access log, no server header, proxy
    headers ignored, a bounded graceful stop)."""
    return {
        "log_level": "warning",
        "log_config": server_log_config(),
        "access_log": False,
        "server_header": False,
        "proxy_headers": False,
        "timeout_graceful_shutdown": GRACEFUL_SHUTDOWN_S,
    }


def serve(settings: ApiSettings, *, services: LocalServices | None = None) -> None:
    """Run the server in the foreground (blocks until interrupted)."""
    import uvicorn

    app = create_app(settings, services=services)
    uvicorn.run(app, host=settings.host, port=settings.port, **uvicorn_options())
