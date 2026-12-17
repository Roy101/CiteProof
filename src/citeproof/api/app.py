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
  DNS rebinding); on another address without a token, they must name one of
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

import base64
import binascii
import hashlib
import hmac
import importlib
import ipaddress
import json
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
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

from citeproof import __version__
from citeproof.adapters.platform import SystemName, user_data_dir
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
from citeproof.pipeline.services import open_services
from citeproof.pipeline.tenancy import (
    ACCOUNT_COOKIE,
    DEFAULT_SESSION_DAYS,
    PRIVATE_COOKIE,
    Tenancy,
    TenancyMode,
    Tenant,
)

if TYPE_CHECKING:
    from citeproof.pipeline.service_impl import LocalServices

__all__ = [
    "ADMIN_ONLY_PATHS",
    "API_PREFIX",
    "CONTENT_SECURITY_POLICY",
    "DEFAULT_LIMIT",
    "LOOPBACK_HOST",
    "MAX_LIMIT",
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
    "paginate",
    "problem_response",
    "problem_status",
    "serve",
    "web_session_value",
]

#: Base path of every REST route.
API_PREFIX: Final = "/api/v1"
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
    "rules",
)
#: Web UI modules of ``citeproof.web``; each one that exposes ``router`` or ``register(app)`` is mounted.
WEB_MODULES: Final[tuple[str, ...]] = ("views", "views_review", "views_more")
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
#: Media type of error bodies (RFC 9457).
PROBLEM_MEDIA_TYPE: Final = "application/problem+json"
#: Content security policy of every response (ARCHITECTURE.md section 14).
CONTENT_SECURITY_POLICY: Final = (
    "default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; frame-ancestors 'none'"
)
#: Page size of list endpoints when ``limit`` is not given, and its largest allowed value.
DEFAULT_LIMIT: Final = 100
MAX_LIMIT: Final = 1000
#: Largest accepted upload (one file), in bytes.
DEFAULT_MAX_UPLOAD: Final = 256 * 1024 * 1024
#: Default size limit of request bodies other than file uploads (JSON requests; a 1 MiB rule
#: file sent as JSON text fits).
DEFAULT_MAX_BODY: Final = 2 * 1024 * 1024
#: Allowance for multipart boundaries and part headers on top of the upload limit.
_MULTIPART_OVERHEAD: Final = 1024 * 1024
#: Routes that never need the bearer token (liveness checks).
_OPEN_PATHS: Final = frozenset({f"{API_PREFIX}/health"})
_UNSAFE_METHODS: Final = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_READ_METHODS: Final = frozenset({"GET", "HEAD"})
_LOOPBACK_NAMES: Final = frozenset({"localhost", "localhost.", "ip6-localhost", "ip6-loopback"})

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
    #: Days a private-session cookie lasts after its last use.
    session_days: int = DEFAULT_SESSION_DAYS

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
    detail = _INTERNAL_DETAIL if isinstance(exc, InternalError) else str(exc) or exc.code
    page = _html_error(request, status, exc.code, detail)
    if page is not None:
        return page
    return problem_response(status, exc.code, detail, instance=request.url.path)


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
    """True when ``origin`` has the scheme, host and port of the request itself."""
    parts = urlsplit(origin)
    if not parts.netloc or parts.scheme not in _DEFAULT_PORTS:
        return False
    scheme = request.url.scheme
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
    if api:
        response.headers.setdefault("Cache-Control", "no-store")


def cookie_secure(request: Request) -> bool:
    """Whether cookies set for ``request`` carry the ``Secure`` flag (HTTPS, or a server that
    was told it sits behind an HTTPS proxy)."""
    settings = getattr(request.app.state, "settings", None)
    return request.url.scheme == "https" or bool(getattr(settings, "secure_cookies", False))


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
    open_path = path.startswith(_WEB_OPEN_PREFIXES) or path in _OPEN_PATHS or path == WEB_LOGOUT_PATH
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
            sid = request.cookies.get(ACCOUNT_COOKIE, "")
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
        may_create = not open_path and (fetch_site in ("", "none", "same-origin") or navigate)
        tenant, cookie = tenancy.private_session(request.cookies.get(PRIVATE_COOKIE), may_create=may_create)
    request.state.tenant = tenant
    request.state.services = (
        tenancy.anonymous if tenant is None else tenancy.services_for(tenant, write=not reading)
    )
    if path in ADMIN_ONLY_PATHS and (tenant is None or not tenant.admin):
        return _not_found(request, path), None
    return None, cookie


def _guard(
    settings: ApiSettings,
    tenancy: Tenancy | None = None,
) -> Callable[[Request, Callable[[Request], Awaitable[Response]]], Awaitable[Response]]:
    token = settings.token.get_secret_value().encode("utf-8") if settings.token is not None else None
    session = web_session_value(settings.token) if settings.token is not None else None
    loopback_only = is_loopback(settings.host)
    # Without a token, a server on another address still answers only the named hosts (no DNS
    # rebinding: a web page on another site cannot reach it through a name of its own).
    allowed = frozenset(settings.allowed_hosts) if token is None and not loopback_only else frozenset()

    async def guard(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        path = request.url.path
        api = path == "/api" or path.startswith("/api/")
        response = _check_request(
            request,
            path=path,
            api=api,
            token=token,
            loopback_only=loopback_only,
            session=session,
            allowed_hosts=allowed,
        )
        cookie: str | None = None
        if response is None and tenancy is not None:
            response, cookie = await _enter_tenant(request, tenancy, path=path, api=api)
        if response is None:
            response = await call_next(request)
            if cookie is not None:
                response.set_cookie(
                    PRIVATE_COOKIE,
                    cookie,
                    max_age=settings.session_days * 86400,
                    httponly=True,
                    samesite="lax",
                    secure=cookie_secure(request),
                    path="/",
                )
        _security_headers(response, api=api)
        return response

    return guard


def _has_session(request: Request, session: str | None) -> bool:
    """True when the request carries the web session cookie of this server."""
    if session is None:
        return False
    given = request.cookies.get(WEB_SESSION_COOKIE, "")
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
) -> Response | None:
    host = _host_name(request.headers.get("host", ""))
    if loopback_only and not is_loopback(host):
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
        and token is not None
        and not path.startswith(_WEB_OPEN_PREFIXES)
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


class BodyLimitMiddleware:
    """Refuse request bodies above their limit with ``413 input.too_large``.

    File uploads (multipart ``POST`` of project inputs and the snapshot import, through the API
    or the web pages, and the web UI's new check form) may be as long
    as ``max_upload_bytes`` in all (plus room for the multipart framing); every other body at
    most ``max_body_bytes``. The ``Content-Length``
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
            )
        except BaseException:
            if owned:
                svc.close()
            raise

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            if owned:
                svc.close()

    app = FastAPI(
        title="CiteProof",
        version=__version__,
        description="Local REST API of CiteProof: projects, runs, records, issues and evidence.",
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
    app.middleware("http")(_guard(cfg, tenancy))
    app.add_middleware(BodyLimitMiddleware, settings=cfg)
    app.add_middleware(HeadAsGetMiddleware)
    app.state.api_routes = _register(app, "citeproof.api.routes", ROUTE_MODULES, prefix=API_PREFIX)
    app.state.web_modules = _register(app, "citeproof.web", WEB_MODULES, prefix=None)
    return app


def serve(settings: ApiSettings, *, services: LocalServices | None = None) -> None:
    """Run the server in the foreground (blocks until interrupted)."""
    import uvicorn

    app = create_app(settings, services=services)
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        log_level="warning",
        server_header=False,
        proxy_headers=False,
        access_log=False,
    )
