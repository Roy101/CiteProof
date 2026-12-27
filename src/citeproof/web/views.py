"""The web UI shell and its core pages (ARCHITECTURE.md section 19).

Pages (every one is a plain ``GET`` that works without JavaScript):

* ``/``: the projects, each with its latest run, and the **New check** form: drop or choose
  ``.bib``, ``.tex``, ``.bbl``, ``.aux`` or PDF files, or a zipped LaTeX project, pick a
  style and whether registries may be contacted, and start. The check runs in a new project.
* ``/projects/{pid}``: one project: its inputs, its runs, and forms to add files and run again.
* ``/runs/{rid}/progress``: the progress of a run. Without JavaScript the page reloads itself
  every two seconds; with it, ``progress.js`` polls ``/runs/{rid}/progress.json``. Both land
  on the run overview once the run has finished.
* ``/runs/{rid}``: run overview: findings, verdict table, issue counts, baseline delta and
  the manifest.
* ``/runs/{rid}/references``: a dense, filterable table of the references.
* ``/runs/{rid}/references/{record_id}``: one reference: field-by-field comparison with the
  registry records, provider coverage, signals, the match trace, its issues and the proposed
  corrections with approve and reject buttons.

The pages read and change data only through the application services
(:func:`services_of`, :mod:`citeproof.pipeline.services`), exactly like the REST
API, and render the shared templates with the filters of :mod:`citeproof.web.filters`.

Security: every state-changing form carries a CSRF token (an HMAC of a per-browser cookie
under a per-server secret, checked on submit); cookies are ``HttpOnly`` and
``SameSite=Strict`` (``SameSite=Lax`` for the account and private-session cookies of a shared
server); the content security policy set by the app forbids inline scripts and styles, so
templates use neither. A server started with a token asks for it once on ``/login`` (see
:func:`citeproof.api.app.web_session_value`); a server with accounts asks there for the
person's own access code. On such a server, :func:`services_of` returns the services of the
person who sent the request, so every page shows only their own projects and runs.

Other web modules (the review pages and the further pages) build on the helpers here:
:func:`render_page`, :func:`load_run`, :func:`require_csrf`, :func:`services_of`,
:data:`TEMPLATES` and :class:`Shell`.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import mimetypes
import re
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import quote, urlencode

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, PackageLoader, StrictUndefined
from markupsafe import Markup
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData, UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from citeproof import __version__
from citeproof.branding import (
    ACCURACY_LINE,
    CHECK_BUTTON,
    CONTAINER_IMAGE,
    DOCS_URL,
    FULL_CHECK_HINT,
    HOME_DESCRIPTION,
    HOME_H1,
    HOME_HEADLINE,
    HOME_LEAD,
    HOME_TITLE,
    IDENTITY,
    LOCAL_ADDRESS,
    PACKAGE_URL,
    PASTE_FULL_STYLES,
    PASTE_HINT,
    PASTE_SCOPE,
    REPOSITORY_URL,
    SERVER_BAR,
    SITE_FOOTER,
    SUMMARY,
    tagline_html,
)
from citeproof.config.models import InputConfig, RunOptions
from citeproof.errors import CiteProofError, InputError, UsageError
from citeproof.model.enums import ApprovalState, InputFormat, RecordSourceFormat, RunMode, Severity, Verdict
from citeproof.model.manifest import Report
from citeproof.pipeline.project_admin import AdminServices
from citeproof.pipeline.service_impl import (
    INTERNAL_RUN_ERROR,
    MAX_PASTED_BYTES,
    RETRY_AFTER_S,
    NotFoundError,
    parse_run_id,
)
from citeproof.pipeline.tenancy import (
    ACCOUNT_COOKIE,
    MAX_PENDING_RUNS,
    Tenancy,
    TenancyMode,
    Tenant,
    cookie_name,
    lifetime_text,
)
from citeproof.pipeline.usage import GEO_SOURCE_URL
from citeproof.report.html_report import (
    GENERATOR_ID,
    NOT_CHECKED_WITH_NO_DOI,
    NOT_CHECKED_WITH_UNREADABLE,
    VERDICT_LABEL,
    VERDICT_MEANING,
    VERDICT_ORDER,
    PublicationRow,
    RecordRow,
    ReportView,
    build_view,
    record_label,
)
from citeproof.report.reflist_exports import list_file_names
from citeproof.web.about import citation_bibtex, release_links
from citeproof.web.filters import WEB_FILTERS, record_url, run_url, safe_output
from citeproof.web.overview import build_overview, fold_findings
from citeproof.web.samples import SAMPLE_LIST, SAMPLE_PLACEHOLDER
from citeproof.web.site_files import Site, usage_of
from citeproof.web.uploads import UploadBatch, UploadLimits, collect_uploads, project_name_for

if TYPE_CHECKING:
    from citeproof.pipeline.service_impl import LocalServices, QueueState, RunStatus

__all__ = [
    "CSRF_COOKIE",
    "CSRF_FIELD",
    "NOTICES",
    "READ_AS_CHOICES",
    "STYLE_CHOICES",
    "TEMPLATES",
    "LoadedRun",
    "NavItem",
    "Shell",
    "cookie_secure_flag",
    "csrf_token",
    "load_run",
    "paste_limit_text",
    "read_form",
    "register",
    "render_error",
    "render_page",
    "require_csrf",
    "require_form_cookie",
    "router",
    "run_nav",
    "services_of",
    "tenant_of",
    "workspace_note",
]

router = APIRouter(include_in_schema=False)

#: Cookie that identifies a browser for the CSRF tokens.
CSRF_COOKIE: Final = "citeproof_csrf"
#: Form field that carries the CSRF token.
CSRF_FIELD: Final = "csrf_token"
_SESSION_COOKIE: Final = "citeproof_session"
_MIB: Final = 1024 * 1024
_STATIC_PACKAGE: Final = ("citeproof.web", "static")
#: Seconds between reloads of the progress page without JavaScript.
PROGRESS_REFRESH_S: Final = 2

#: Styles offered by the check forms: ``(style.style value, label)``; "" uses the style the
#: manuscript names (``\\bibliographystyle``). Any other name can be typed in.
STYLE_CHOICES: Final[tuple[tuple[str, str], ...]] = (
    ("", "From the manuscript"),
    ("plain", "plain (BibTeX)"),
    ("unsrt", "unsrt (BibTeX)"),
    ("alpha", "alpha (BibTeX)"),
    ("abbrv", "abbrv (BibTeX)"),
    ("IEEEtran", "IEEEtran (BibTeX, IEEE)"),
    ("ACM-Reference-Format", "ACM-Reference-Format (BibTeX, ACM)"),
    ("splncs04", "splncs04 (BibTeX, Springer LNCS)"),
    ("elsarticle-num", "elsarticle-num (BibTeX, Elsevier)"),
    ("csl:apa", "APA (CSL)"),
    ("csl:ieee", "IEEE (CSL)"),
    ("csl:chicago-author-date", "Chicago author-date (CSL)"),
    ("csl:harvard-cite-them-right", "Harvard (CSL)"),
    ("csl:nlm-citation-sequence", "Vancouver (CSL)"),
)
_STYLE_NAME: Final = re.compile(r"^(csl:)?[A-Za-z0-9_][A-Za-z0-9_.\-]{0,127}$")
#: How a reference list (pasted, .txt, .docx, .odt) is read: ``(input.reflist_style, label)``.
READ_AS_CHOICES: Final[tuple[tuple[str, str], ...]] = (
    ("detect", "Detect the style"),
    ("apa", "APA"),
    ("harvard", "Harvard"),
    ("chicago", "Chicago author-date"),
    ("mla", "MLA"),
    ("ieee", "IEEE"),
    ("vancouver", "Vancouver"),
)
#: Form field of the paste box.
PASTE_FIELD: Final = "pasted"
#: Name of a new project made from a pasted list alone.
PASTED_PROJECT_NAME: Final = "pasted-references"

#: Fixed messages shown after a redirect (``?notice=<code>``); nothing else is ever echoed.
NOTICES: Final[Mapping[str, tuple[str, str]]] = {
    "approved": ("verified", "Correction approved. The corrected .bib download includes it."),
    "rejected": ("neutral", "Correction rejected. It is not written into the corrected .bib."),
    "proposed": ("neutral", "Decision withdrawn. The correction is proposed again."),
    "added": ("verified", "Files added. Run the check again to include them."),
}


# ----------------------------------------------------------------------------- templates
def _environment() -> Environment:
    env = Environment(
        loader=PackageLoader("citeproof.web", "templates"),
        autoescape=True,
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
        auto_reload=False,
    )
    env.filters.update(WEB_FILTERS)
    env.globals["generator_id"] = GENERATOR_ID
    env.globals["tagline_html"] = Markup(tagline_html())  # noqa: S704 - built from constants
    env.globals["paste_sample"] = SAMPLE_LIST
    env.globals["paste_placeholder"] = SAMPLE_PLACEHOLDER
    env.globals["paste_hint"] = PASTE_HINT
    env.globals["paste_scope"] = PASTE_SCOPE
    env.globals["paste_full_styles"] = PASTE_FULL_STYLES
    env.globals["geo_source_url"] = GEO_SOURCE_URL
    env.globals["full_check_hint"] = FULL_CHECK_HINT
    env.globals["check_button"] = CHECK_BUTTON
    env.globals["accuracy_line"] = ACCURACY_LINE
    # the public summary of this server's counts (``citeproof.pipeline.usage``): a page that
    # shows it gets it in its context; everywhere else it is None (counting off)
    env.globals["usage"] = None
    # the footer's links to the source code and the documentation (render_page replaces
    # docs_url with "" on a server that serves the website itself)
    env.globals["repository_url"] = REPOSITORY_URL
    env.globals["docs_url"] = DOCS_URL
    env.finalize = safe_output
    return env


#: The template environment of every web page (autoescaping, strict undefined variables).
TEMPLATES: Final[Environment] = _environment()


@dataclass(frozen=True)
class NavItem:
    title: str
    href: str
    current: bool = False
    count: int | None = None


@dataclass(frozen=True)
class Shell:
    """What the page layout (``pages/_layout.html.j2``) reads besides the page's own data."""

    nav: tuple[NavItem, ...]
    run_nav: tuple[NavItem, ...] = ()
    #: On a server that serves the website: the bar is the website's, with the checker as its
    #: button, and the app's other pages are in the footer.
    public: bool = False
    footer_nav: tuple[NavItem, ...] = ()
    #: On a server that serves the website: the website's footer links (guides and project
    #: pages, :data:`citeproof.branding.SITE_FOOTER`), and whether the server counts its use.
    site_footer: tuple[NavItem, ...] = ()
    counting: bool = False
    #: The page is the checker's start page (``/``), which the bar's button opens.
    at_home: bool = False
    breadcrumbs: tuple[NavItem, ...] = ()
    notices: tuple[tuple[str, str], ...] = ()
    scripts: tuple[str, ...] = ()
    offline: bool = False
    version: str = __version__
    signed_in: bool = False
    #: Who the server shows the pages to: "Local server", "Signed in as NAME" or "Private session".
    server_label: str = "Local server"
    #: The signed-in account (shown on its own on narrow screens), and whether it administers.
    account_name: str | None = None
    account_admin: bool = False
    #: Where checks run, as the pages say it: "this computer", or "this server" when people on
    #: other computers use it (accounts, private sessions or a bearer token).
    where: str = "this computer"
    #: Whether this person has a private workspace they can delete at once (accounts and private
    #: sessions), and how long the server keeps it (shown in the footer).
    can_delete_workspace: bool = False
    workspace_note: str | None = None


#: Global navigation: ``(title, path)``; an entry is shown only when the app serves its path.
_GLOBAL_NAV: Final[tuple[tuple[str, str], ...]] = (
    ("Checks", "/"),
    ("Rules", "/rules"),
    ("Snapshots", "/snapshots"),
    ("Settings", "/settings"),
    ("About", "/about"),
)

#: Run navigation: ``(title, path below /runs/{rid}, count key)``.
_RUN_NAV: Final[tuple[tuple[str, str, str | None], ...]] = (
    ("Overview", "", None),
    ("References", "/references", "references"),
    ("Issues", "/issues", "issues"),
    ("Duplicates", "/duplicates", "duplicates"),
    ("Corrections", "/corrections", "corrections"),
    ("Citations", "/citations", "citations"),
    ("Style", "/style", None),
    ("Statistics", "/stats", None),
    ("Diagnostics", "/diagnostics", "diagnostics"),
)

#: Count key set when every reference of a run comes from a plain-text list (pasted, .txt,
#: .docx, .odt): the run has no citations and no rendered style to show.
LIST_ONLY: Final = "list_only"
_NOT_FOR_LISTS: Final = frozenset({"/citations", "/style"})

_PARAM: Final = re.compile(r"\{[^}]+\}")


def _route_paths(routes: Sequence[Any], prefix: str = "") -> list[str]:
    """Full path templates of ``routes``, following included routers.

    FastAPI keeps an included router either as copied routes (each with ``path``) or as a
    wrapper with ``original_router`` and an ``include_context`` that carries the prefix;
    both forms are walked.
    """
    paths: list[str] = []
    for route in routes:
        path = getattr(route, "path", None)
        if isinstance(path, str):
            paths.append(prefix + path)
            continue
        inner = getattr(route, "original_router", None)
        if inner is None:
            continue
        context = getattr(route, "include_context", None)
        extra = getattr(context, "prefix", "") or ""
        paths.extend(_route_paths(getattr(inner, "routes", ()), prefix + str(extra)))
    return paths


def _route_shapes(app: Any) -> frozenset[str]:
    """Path templates of the app's routes with every parameter written as ``{}``."""
    cached: frozenset[str] | None = getattr(app.state, "web_route_shapes", None)
    if cached is not None:
        return cached
    shapes = frozenset(_PARAM.sub("{}", p) for p in _route_paths(app.routes))
    app.state.web_route_shapes = shapes
    return shapes


def has_page(request: Request, shape: str) -> bool:
    """True when the app serves a ``GET`` page of this path shape (``/runs/{}/issues``)."""
    return shape in _route_shapes(request.app)


def services_of(request: Request) -> LocalServices:
    """The application services of ``request``: on a server with accounts or private sessions,
    those of the person who sent it (set by the app's request guard); otherwise the app's."""
    services: LocalServices | None = getattr(request.state, "services", None)
    if services is None:
        services = request.app.state.services
    return services


def tenant_of(request: Request) -> Tenant | None:
    """The account or private session of ``request`` (``None`` on a single-user server)."""
    tenant: Tenant | None = getattr(request.state, "tenant", None)
    return tenant


def _tenancy(request: Request) -> Tenancy | None:
    tenancy: Tenancy | None = getattr(request.app.state, "tenancy", None)
    return tenancy


def _signed_in_account(request: Request) -> bool:
    tenant = tenant_of(request)
    return tenant is not None and tenant.kind == "account"


def _signed_in_with_token(request: Request) -> bool:
    """True when the request carries this token server's web session cookie (an anonymous
    visitor of an open page such as /about is not signed in)."""
    expected: str | None = getattr(request.app.state, "web_session", None)
    if expected is None:
        return False
    given = request.cookies.get(_cookie(request, _SESSION_COOKIE), "")
    return hmac.compare_digest(given.encode("utf-8", "replace"), expected.encode("ascii"))


def _server_label(request: Request) -> str:
    if _tenancy(request) is None:
        return "Local server"
    tenant = tenant_of(request)
    if tenant is None:
        # a visitor of a private-session server before their session exists (the About page)
        tenancy = _tenancy(request)
        if tenancy is not None and tenancy.mode is TenancyMode.PRIVATE:
            return "Private session"
        return "Shared server"
    if tenant.kind == "account" and tenant.name is not None:
        return f"Signed in as {tenant.name}" + (" (administrator)" if tenant.admin else "")
    return "Private session"


def _account(request: Request) -> tuple[str | None, bool]:
    tenant = tenant_of(request)
    if tenant is None or tenant.kind != "account" or tenant.name is None:
        return (None, False)
    return (tenant.name, tenant.admin)


def paste_limit_text(limits: InputConfig) -> str:
    """The one sentence every surface gives for the size of a pasted list:
    ``Up to 500 references or 200,000 characters.`` (from the configured limits)."""
    return f"Up to {limits.max_reflist_references:,} references or {limits.max_reflist_chars:,} characters."


def workspace_note(request: Request) -> str | None:
    """How long the server keeps the work of this person, as the footer says it (``None`` on a
    server with one shared workspace)."""
    tenancy, tenant = _tenancy(request), tenant_of(request)
    if tenancy is None or tenant is None:
        return None
    if tenant.kind == "account":
        return "Your checks are kept until you delete them."
    return f"Your checks are deleted about {lifetime_text(tenancy.lifetime)} after your last visit."


def _where(request: Request) -> str:
    """Where the checks of this server run, as the pages name it."""
    shared = _tenancy(request) is not None or getattr(_settings(request), "token", None) is not None
    return "this server" if shared else "this computer"


def _settings(request: Request) -> Any:
    return request.app.state.settings


def _app_pages(request: Request, current: str) -> tuple[NavItem, ...]:
    """The app's own pages this person may open (:data:`_GLOBAL_NAV`)."""
    shapes = _route_shapes(request.app)
    tenant = tenant_of(request)
    # on a shared server, the settings (of the person who runs it) are for administrators only
    hidden = {"/settings"} if _tenancy(request) is not None and not (tenant and tenant.admin) else set()
    return tuple(NavItem(t, p, p == current) for t, p in _GLOBAL_NAV if p in shapes and p not in hidden)


def _global_nav(request: Request, current: str) -> tuple[NavItem, ...]:
    """The bar's pages. On a server that serves the website, the website's own bar
    (:data:`citeproof.branding.SERVER_BAR`, the same labels in the same order as its pages), and
    the checker is the bar's button; elsewhere the app's pages."""
    if site_of(request) is not None:
        return tuple(NavItem(label, f"/{page}", f"/{page}" == current) for label, page in SERVER_BAR)
    return _app_pages(request, current)


def _footer_pages(request: Request) -> tuple[NavItem, ...]:
    """On a server that serves the website, the app's pages the bar leaves out (the rules,
    snapshots, settings), linked from the footer instead. The rule catalogue of this server
    is "Rules on this server", apart from the website's rule reference ("Rules")."""
    if site_of(request) is None:
        return ()
    return tuple(
        NavItem("Rules on this server", item.href) if item.href == "/rules" else item
        for item in _app_pages(request, "")
        if item.href not in {"/", "/about"}
    )


def _site_footer(request: Request) -> tuple[NavItem, ...]:
    """The website's footer links, for the checker's pages of a server that serves it."""
    site = site_of(request)
    if site is None:
        return ()
    return tuple(NavItem(label, f"/{page}") for label, page in SITE_FOOTER if site.answers(f"/{page}"))


def run_nav(request: Request, run_id: str, active: str, counts: Mapping[str, int]) -> tuple[NavItem, ...]:
    """The section navigation of a run: the pages the app serves, ``active`` marked current
    (``""`` for the overview, ``"/issues"``, ...), with the counts that apply."""
    shapes = _route_shapes(request.app)
    base = run_url(run_id)
    out: list[NavItem] = []
    list_only = bool(counts.get(LIST_ONLY))
    for title, suffix, count_key in _RUN_NAV:
        if f"/runs/{{}}{suffix}" not in shapes:
            continue
        if list_only and suffix in _NOT_FOR_LISTS:
            continue
        count = counts.get(count_key) if count_key is not None else None
        href = base + suffix
        if list_only and suffix == "/corrections":
            # a reference list's changes are in its corrected list, on the overview; the count
            # of .bib corrections says nothing about it, so the tab shows none
            href, title, count = base + "#reference-list", "Corrected list", None
        out.append(NavItem(title, href, suffix == active, count))
    if "/projects/{}/suppressions" in shapes:
        project_id = run_id.rsplit("-", 1)[0]
        href = f"/projects/{quote(project_id, safe='')}/suppressions"
        out.append(NavItem("Suppressions and baseline", href, False, None))
    return tuple(out)


# ----------------------------------------------------------------------------- CSRF
def _csrf_secret(request: Request) -> bytes:
    secret: bytes = request.app.state.web_csrf_secret
    return secret


def _browser_id(request: Request) -> str:
    sid = request.cookies.get(_cookie(request, CSRF_COOKIE), "")
    if re.fullmatch(r"[0-9a-f]{32}", sid):
        return sid
    new: str | None = getattr(request.state, "new_browser_id", None)
    if new is None:
        new = secrets.token_hex(16)
        request.state.new_browser_id = new
    return new


def csrf_token(request: Request) -> str:
    """The CSRF token for the forms of a page sent to this browser."""
    sid = _browser_id(request)
    return hmac.new(_csrf_secret(request), sid.encode("ascii"), hashlib.sha256).hexdigest()


def require_form_cookie(request: Request) -> None:
    """Refuse a form before its body is read when the browser has no form cookie (``403``): a
    form of this server always comes with one, so a large upload from elsewhere is refused
    before the server stores any of it."""
    sid = request.cookies.get(_cookie(request, CSRF_COOKIE), "")
    if not re.fullmatch(r"[0-9a-f]{32}", sid):
        raise StarletteHTTPException(403, "This form has expired. Reload the page and submit it again.")


def require_csrf(request: Request, form: FormData | Mapping[str, Any]) -> None:
    """Refuse a form whose CSRF token does not belong to this browser (``403``)."""
    sid = request.cookies.get(_cookie(request, CSRF_COOKIE), "")
    given = form.get(CSRF_FIELD)
    if not isinstance(given, str) or not re.fullmatch(r"[0-9a-f]{32}", sid):
        raise StarletteHTTPException(403, "This form has expired. Reload the page and submit it again.")
    expected = hmac.new(_csrf_secret(request), sid.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(given.encode("utf-8", "replace"), expected.encode("ascii")):
        raise StarletteHTTPException(403, "This form has expired. Reload the page and submit it again.")


def _secure(request: Request) -> bool:
    settings = getattr(request.app.state, "settings", None)
    return request.url.scheme == "https" or bool(getattr(settings, "secure_cookies", False))


def _cookie(request: Request, name: str) -> str:
    """The name of cookie ``name`` for ``request`` (``__Host-`` prefixed when ``Secure``)."""
    return cookie_name(name, secure=_secure(request))


def _set_browser_cookie(request: Request, response: Response) -> None:
    new = getattr(request.state, "new_browser_id", None)
    if new is not None:
        response.set_cookie(
            _cookie(request, CSRF_COOKIE),
            new,
            httponly=True,
            samesite="strict",
            secure=_secure(request),
            path="/",
        )


# ----------------------------------------------------------------------------- public pages
#: The link-preview picture of the website (a file of the website served beside the checker).
SOCIAL_IMAGE: Final = "/assets/social-preview.png"


@dataclass(frozen=True)
class PublicHead:
    """What search engines and link previews read in the head of a public page of a server
    that serves the website (``citeproof serve --site-dir``): its description, its canonical
    address, the link-preview picture, and on the home page the structured data and the
    search-engine verification tags."""

    title: str
    description: str
    canonical: str
    image: str
    json_ld: Markup | None = None
    verification: tuple[tuple[str, str], ...] = ()
    #: The page's Markdown copy on this server (``/about.md``), or ``None``.
    markdown: str | None = None


def site_of(request: Request) -> Site | None:
    """The public website this server serves beside the checker, or ``None``."""
    site = getattr(request.app.state, "site", None)
    return site if isinstance(site, Site) else None


def docs_base(request: Request) -> str:
    """The address the pages link to for the guides, the accuracy page and the browser
    edition: ``""`` (this server) when it serves the website, else :data:`DOCS_URL`."""
    return "" if site_of(request) is not None else DOCS_URL


def _json_ld(data: Mapping[str, Any]) -> Markup:
    """Structured data for a ``<script type="application/ld+json">`` block, with ``<``, ``>``
    and ``&`` escaped so the text can never end the element."""
    text = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    safe = text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return Markup(safe)  # noqa: S704 - JSON with every character that could end the element escaped


def public_head(request: Request, path: str) -> PublicHead | None:
    """The :class:`PublicHead` of the home page (``/``) or the About page (``/about``), or
    ``None`` on a server without the website (a local server is no public site)."""
    site = site_of(request)
    if site is None:
        return None
    image = site.origin + SOCIAL_IMAGE if SOCIAL_IMAGE in site.files else ""
    if path == "/":
        settings = _settings(request)
        verification = tuple(
            (name, code)
            for name, code in (
                ("google-site-verification", getattr(settings, "google_site_verification", None)),
                ("msvalidate.01", getattr(settings, "bing_site_verification", None)),
            )
            if code
        )
        return PublicHead(
            title=HOME_TITLE,
            description=HOME_DESCRIPTION,
            canonical=f"{site.origin}/",
            image=image,
            json_ld=_json_ld(site.home_json_ld),
            verification=verification,
        )
    return PublicHead(
        title=ABOUT_TITLE,
        description=ABOUT_DESCRIPTION,
        canonical=f"{site.origin}{path}",
        image=image,
        json_ld=_json_ld(about_json_ld(site.origin, path)),
        markdown="/about.md" if site.answers("/about.md") else None,
    )


#: The ``<title>`` and meta description of the About page (a description of at most 155
#: characters, like every page of the website).
ABOUT_TITLE: Final = "About CiteProof: how it checks references, privacy, downloads"
ABOUT_DESCRIPTION: Final = (
    "Who makes CiteProof and where, how it checks references against scholarly registries, "
    "what this server keeps, downloads and how to cite it."
)


def about_json_ld(origin: str, path: str = "/about") -> dict[str, Any]:
    """Structured data of the About page: an ``AboutPage`` about the program (described in
    full on the home page, referred to here by ``@id``) and its breadcrumbs."""
    url = f"{origin}{path}"
    return {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "AboutPage",
                "@id": f"{url}#page",
                "url": url,
                "name": ABOUT_TITLE,
                "description": ABOUT_DESCRIPTION,
                "inLanguage": "en",
                "about": {"@id": f"{origin}/#software", "name": "CiteProof", "url": f"{origin}/"},
                "isPartOf": {"@id": f"{origin}/#website"},
            },
            {
                "@type": "BreadcrumbList",
                "itemListElement": [
                    {"@type": "ListItem", "position": 1, "name": "Home", "item": f"{origin}/"},
                    {"@type": "ListItem", "position": 2, "name": "About", "item": url},
                ],
            },
        ],
    }


# ----------------------------------------------------------------------------- rendering
def render_page(
    request: Request,
    template: str,
    context: Mapping[str, Any],
    *,
    title: str,
    current: str = "",
    run_items: Sequence[NavItem] = (),
    breadcrumbs: Sequence[NavItem] = (),
    scripts: Sequence[str] = (),
    status_code: int = 200,
    notices: Sequence[tuple[str, str]] = (),
    head: PublicHead | None = None,
) -> HTMLResponse:
    """Render a page of the web UI with the shared layout.

    ``context`` holds the page's own variables; the layout adds ``shell`` (:class:`Shell`),
    ``csrf_token``, ``csrf_field``, ``page_title``, ``docs_url`` (:func:`docs_base`) and
    ``public_head`` (``head``: its title replaces ``page_title``). ``scripts`` are paths below
    ``/static/js/`` loaded with ``defer`` in addition to ``table.js`` and ``keys.js``.
    """
    notice_code = request.query_params.get("notice", "")
    shown = list(notices)
    if notice_code in NOTICES:
        shown.append(NOTICES[notice_code])
    settings = _settings(request)
    account = _account(request)
    shell = Shell(
        nav=_global_nav(request, current),
        public=site_of(request) is not None,
        footer_nav=_footer_pages(request),
        site_footer=_site_footer(request),
        counting=getattr(request.app.state, "usage", None) is not None,
        at_home=request.url.path == "/",
        run_nav=tuple(run_items),
        breadcrumbs=tuple(breadcrumbs),
        notices=tuple(shown),
        scripts=tuple(f"/static/js/{s}" for s in ("keys.js", "table.js", *scripts)),
        offline=bool(getattr(settings, "offline", False)),
        signed_in=_signed_in_with_token(request) or _signed_in_account(request),
        server_label=_server_label(request),
        account_name=account[0],
        account_admin=account[1],
        where=_where(request),
        can_delete_workspace=(
            _tenancy(request) is not None
            and tenant_of(request) is not None
            and "/workspace/delete" in _route_shapes(request.app)
        ),
        workspace_note=workspace_note(request),
    )
    html = TEMPLATES.get_template(template).render(
        {
            **context,
            "shell": shell,
            "csrf_token": csrf_token(request),
            "csrf_field": CSRF_FIELD,
            "page_title": head.title if head is not None else f"{title} - CiteProof",
            "css_href": "/static/css/citeproof.css",
            "header_context": "",
            "docs_url": docs_base(request),
            "public_head": head,
        }
    )
    response = HTMLResponse(html, status_code=status_code, headers={"Cache-Control": "no-store"})
    _set_browser_cookie(request, response)
    return response


def render_error(request: Request, status: int, code: str, detail: str) -> HTMLResponse:
    """The HTML error page of the web UI (installed as ``app.state.html_error``)."""
    titles = {
        400: "The request cannot be handled",
        401: "Sign-in required",
        403: "Not allowed",
        404: "Not found",
        409: "Conflict",
        413: "Upload too large",
        422: "The input cannot be processed",
        503: "An engine is unavailable",
    }
    title = titles.get(status, "Something went wrong")
    return render_page(
        request,
        "pages/error.html.j2",
        {"status": status, "code": code, "detail": detail, "title": title},
        title=title,
        status_code=status,
    )


def _see_other(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303, headers={"Cache-Control": "no-store"})


# ----------------------------------------------------------------------------- runs
@dataclass(frozen=True)
class LoadedRun:
    """A run as the run pages show it."""

    run_id: str
    number: int
    project_id: str
    project_name: str
    status: RunStatus
    report: Report
    is_latest: bool
    _view: list[ReportView] = field(default_factory=list, repr=False, compare=False)

    @property
    def view(self) -> ReportView:
        """The report view model (built once, on first use)."""
        if not self._view:
            self._view.append(build_view(self.report))
        return self._view[0]

    def counts(self) -> dict[str, int]:
        """Counts shown next to the run navigation."""
        result = self.report.result
        listed = sum(rl.counts["changed"] for rl in self.view.reference_lists)
        out = {
            "references": len(self.view.publications),
            "issues": sum(1 for i in result.issues if i.severity is not Severity.OFF),
            "duplicates": len(result.duplicate_groups),
            "corrections": sum(1 for c in result.corrections if c.record_id in self._bib_ids()) + listed,
            "citations": len(result.citations),
            "diagnostics": len(result.diagnostics),
        }
        if result.records and all(
            r.source_format is RecordSourceFormat.TEXT_REFERENCE for r in result.records
        ):
            out[LIST_ONLY] = 1
        return out

    def _bib_ids(self) -> frozenset[str]:
        bib = (RecordSourceFormat.BIBTEX_ENTRY, RecordSourceFormat.BIBLATEX_ENTRY)
        return frozenset(r.record_id for r in self.report.result.records if r.source_format in bib)

    def breadcrumbs(self, *extra: NavItem) -> tuple[NavItem, ...]:
        return (
            NavItem("Checks", "/"),
            NavItem(self.project_name, f"/projects/{quote(self.project_id, safe='')}"),
            NavItem(f"Run {self.number}", run_url(self.run_id)),
            *extra,
        )


def run_number(run_id: str) -> int:
    tail = run_id.rsplit("-", 1)[-1]
    return int(tail) if tail.isdigit() else 0


def load_run(services: LocalServices, run_id: str) -> LoadedRun | RunStatus:
    """A finished run with its report, or the :class:`RunStatus` of a run that has not
    finished (running or failed). Unknown runs raise the services' ``not_found`` error."""
    status = services.runs.status(run_id)
    if status.status != "finished":
        return status
    report = services.runs.report(run_id)
    info = services.projects.project(status.project_id)
    latest = services.runs.latest_run(status.project_id)
    return LoadedRun(
        run_id=run_id,
        number=run_number(run_id),
        project_id=status.project_id,
        project_name=info.name,
        status=status,
        report=report,
        is_latest=latest == run_id,
    )


def _finished_run(request: Request, run_id: str) -> LoadedRun | Response:
    loaded = load_run(services_of(request), run_id)
    if isinstance(loaded, LoadedRun):
        return loaded
    return _see_other(f"{run_url(run_id)}/progress")


# ----------------------------------------------------------------------------- forms
@dataclass(frozen=True)
class CheckOptions:
    """Options of a check started from a form."""

    style: str
    offline: bool
    read_as: str = "detect"

    def run_options(self) -> RunOptions:
        return RunOptions(command="check", mode=RunMode.OFFLINE if self.offline else RunMode.ONLINE)

    def overrides(self) -> tuple[str, ...]:
        out: tuple[str, ...] = (f"style.style={self.style}",) if self.style else ()
        if self.read_as != "detect":
            out += (f"input.reflist_style={self.read_as}",)
        return out


def _form_text(form: FormData, name: str, limit: int = 200) -> str:
    value = form.get(name)
    return value.strip()[:limit] if isinstance(value, str) else ""


def _check_options(request: Request, form: FormData) -> CheckOptions:
    style = _form_text(form, "style_other") or _form_text(form, "style")
    if style and not _STYLE_NAME.fullmatch(style):
        raise UsageError(
            f"{style!r} is not a style name: use a .bst name such as IEEEtran or a CSL name such as csl:apa"
        )
    offline = bool(getattr(_settings(request), "offline", False)) or form.get("offline") == "1"
    read_as = _form_text(form, "read_as") or "detect"
    if read_as not in {value for value, _ in READ_AS_CHOICES}:
        raise UsageError(f"{read_as!r} is not a reference style: choose one from the list")
    return CheckOptions(style=style, offline=offline, read_as=read_as)


def _upload_limits(services: LocalServices, settings: Any) -> UploadLimits:
    limits = services.env.input_limits
    total = int(getattr(settings, "max_upload_bytes", UploadLimits.max_total_bytes))
    return UploadLimits(
        max_text_bytes=min(limits.max_bytes, total),
        max_pdf_bytes=min(limits.max_pdf_bytes, total),
        max_total_bytes=total,
    )


async def read_form(request: Request) -> FormData:
    """The fields of a form the pages send (multipart or URL-encoded; refused otherwise)."""
    return await _read_form(request)


def cookie_secure_flag(request: Request) -> bool:
    """Whether cookies set or cleared for ``request`` carry the ``Secure`` flag."""
    return _secure(request)


async def _read_form(request: Request) -> FormData:
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type not in ("multipart/form-data", "application/x-www-form-urlencoded"):
        raise UsageError("send the form as multipart/form-data")
    require_form_cookie(request)
    return await request.form(max_files=500, max_fields=100, max_part_size=MAX_PASTED_BYTES)


def _pasted(form: FormData) -> str:
    """The text of the paste box ("" when it is empty or holds only white space)."""
    value = form.get(PASTE_FIELD)
    return value if isinstance(value, str) and value.strip() else ""


def _has_files(form: FormData) -> bool:
    return any(
        isinstance(item, UploadFile) and (item.filename or item.size) for item in form.getlist("files")
    )


#: What the forms say when neither a list was pasted nor a file chosen.
NOTHING_GIVEN: Final = "paste a reference list or add at least one file"


async def _form_inputs(form: FormData, limits: UploadLimits) -> tuple[UploadBatch | None, str]:
    """The uploaded files (None when no file was chosen) and the pasted list ("" when none).
    Both may be given: a pasted list and files are checked together."""
    text = _pasted(form)
    if not _has_files(form):
        if not text:
            raise InputError(NOTHING_GIVEN)
        return None, text
    return await _uploaded(form, limits), text


async def _uploaded(form: FormData, limits: UploadLimits) -> UploadBatch:
    parts: list[tuple[str, bytes]] = []
    cap = limits.max_total_bytes
    total = 0
    for item in form.getlist("files"):
        if not isinstance(item, UploadFile):
            continue
        data = await item.read(cap - total + 1)
        total += len(data)
        if total > cap:
            raise InputError(f"the upload is larger than the limit of {cap // _MIB} MiB for one check")
        parts.append((item.filename or "", data))
    return await run_in_threadpool(collect_uploads, parts, limits)


def _offline_by_default(request: Request) -> bool:
    """The "Offline by default" choice of the Settings page (the user configuration)."""
    env = getattr(_settings(request), "env", None)
    return AdminServices(services_of(request), env=env).offline_by_default()


def _style_context(request: Request, options: CheckOptions | None = None) -> dict[str, Any]:
    known = {value for value, _ in STYLE_CHOICES}
    style = options.style if options is not None else ""
    return {
        "style_choices": STYLE_CHOICES,
        "chosen_style": style if style in known else "",
        "other_style": "" if style in known else style,
        "read_as_choices": READ_AS_CHOICES,
        "chosen_read_as": options.read_as if options is not None else "detect",
        # a new form starts from the user's choice; a form shown again keeps what was submitted
        "offline_chosen": options.offline if options is not None else _offline_by_default(request),
    }


# ----------------------------------------------------------------------------- projects
@dataclass(frozen=True)
class ProjectRow:
    project_id: str
    name: str
    root: str
    inputs: int
    runs: int
    latest: RunStatus | None
    queued: bool = False


def _project_rows(services: LocalServices) -> tuple[ProjectRow, ...]:
    rows: list[ProjectRow] = []
    queued = services.worker.queued_projects()
    for info in services.projects.projects():
        runs = services.runs.runs(info.project_id)
        latest = max(runs, key=lambda r: run_number(r.run_id)) if runs else None
        rows.append(
            ProjectRow(
                info.project_id,
                info.name,
                info.root,
                len(services.projects.inputs(info.project_id)),
                len(runs),
                latest,
                info.project_id in queued,
            )
        )
    return tuple(sorted(rows, key=lambda r: (r.name.casefold(), r.name, r.project_id)))


def _projects_page(
    request: Request,
    *,
    error: str | None = None,
    hint: str | None = None,
    options: CheckOptions | None = None,
    name: str = "",
    pasted: str = "",
    status_code: int = 200,
) -> HTMLResponse:
    services = services_of(request)
    rows = _project_rows(services)
    context = {
        "projects": rows,
        "pasted": pasted,
        "workspace": None if services.registry.workspace is None else services.registry.workspace.as_posix(),
        "error": error,
        "hint": hint,
        "name": name,
        "server_offline": bool(getattr(_settings(request), "offline", False)),
        "max_upload": _upload_limits(services, _settings(request)).max_total_bytes,
        "paste_limit": paste_limit_text(services.projects.reflist_limits()),
        # on the public server, a visitor without checks (and every crawler) also reads what
        # CiteProof is: the home page of the website is this page there
        "home_intro": site_of(request) is not None and not rows and services.registry.workspace is not None,
        "home_headline": HOME_HEADLINE,
        "home_h1": HOME_H1,
        "home_lead": HOME_LEAD,
        "home_browser": (site := site_of(request)) is not None and "/browser/" in site.files,
        "usage": usage_of(request),
        **_style_context(request, options),
    }
    return render_page(
        request,
        "pages/projects.html.j2",
        context,
        title="Projects",
        current="/",
        scripts=("upload.js",),
        status_code=status_code,
        head=public_head(request, "/") if status_code == 200 else None,
    )


@router.get("/", response_class=HTMLResponse)
async def projects_page(request: Request) -> Response:
    """The projects and the New check form."""
    return await run_in_threadpool(_projects_page, request)


# ----------------------------------------------------------------------------- about
def _server_kind(request: Request) -> str:
    """How this server keeps people's work, for the About page: ``"private"`` (a private session
    per browser), ``"accounts"``, ``"token"`` (one workspace shared by everyone with the access
    code) or ``"local"`` (one workspace on this computer)."""
    tenancy = _tenancy(request)
    if tenancy is not None:
        return "private" if tenancy.mode is TenancyMode.PRIVATE else "accounts"
    if getattr(_settings(request), "token", None) is not None:
        return "token"
    return "local"


def _about_page(request: Request) -> HTMLResponse:
    services = services_of(request)
    settings = _settings(request)
    tenancy = _tenancy(request)
    kind = _server_kind(request)
    context = {
        "summary": SUMMARY,
        "identity": IDENTITY,
        "citation": citation_bibtex(__version__),
        "server_kind": kind,
        "server_offline": bool(getattr(settings, "offline", False)),
        "lifetime": None if tenancy is None else lifetime_text(tenancy.lifetime),
        "has_workspace": tenant_of(request) is not None,
        "can_delete": tenancy is not None and has_page(request, "/workspace/delete"),
        "max_pending": None if tenancy is None else MAX_PENDING_RUNS,
        # the limits of a hosted server apply to private sessions only
        "hosted": tenancy.hosted if tenancy is not None and kind == "private" else None,
        "max_upload": _upload_limits(services, settings).max_total_bytes,
        "paste_limit": paste_limit_text(services.projects.reflist_limits()),
        # a reference of a list that could not be read is "Not checked" too
        "verdicts": tuple(
            (v, NOT_CHECKED_WITH_UNREADABLE if v is Verdict.NOT_CHECKED else VERDICT_MEANING[v])
            for v in VERDICT_ORDER
        ),
        "exports": tuple(label for fmt, label, _needs in _EXPORTS if fmt not in _BIB_ONLY_EXPORTS),
        "bib_exports": tuple(label for fmt, label, _needs in _EXPORTS if fmt in _BIB_ONLY_EXPORTS),
        "list_exports": (_REFLIST_ANNOTATED, _REFLIST_AS_BIB, _REFLIST_ZIP),
        "release": release_links(__version__),
        "package_url": PACKAGE_URL,
        "container_image": CONTAINER_IMAGE,
        "local_address": LOCAL_ADDRESS,
        "repository_label": REPOSITORY_URL.split("://", 1)[-1],
        "usage": usage_of(request),
    }
    return render_page(
        request,
        "pages/about.html.j2",
        context,
        title="About CiteProof",
        current="/about",
        head=public_head(request, "/about"),
    )


@router.get("/about", response_class=HTMLResponse)
async def about_page(request: Request) -> Response:
    """What CiteProof does and how, what this server keeps, and where to get CiteProof. It needs
    no session: a visitor of a shared server can read it before starting a check."""
    return await run_in_threadpool(_about_page, request)


def _unique_name(services: LocalServices, wanted: str) -> str:
    taken = {p.name.casefold() for p in services.projects.projects()}
    workspace = services.registry.workspace
    for n in range(1, 1000):
        name = wanted if n == 1 else f"{wanted}-{n}"
        if name.casefold() in taken:
            continue
        if workspace is not None and (workspace / name).exists():
            continue
        return name
    raise UsageError("choose another project name: this one and its numbered variants are all taken")


#: Seconds a form waits for its run to start before it shows the queue page instead.
START_WAIT_S: Final = 1.5


def _queue_url(ticket: str) -> str:
    return f"/queue/{quote(ticket, safe='')}"


def _start_check(
    services: LocalServices, project_id: str, options: CheckOptions, *, reserved: bool = False
) -> str:
    """Queue a check of the project and return the page to go to: the progress page once the
    run is recorded (normally within a moment), or the queue page while an earlier check is
    still running. A request never waits for another run. Errors that stop the run before it
    is recorded (configuration, inputs) are raised."""
    job = services.projects.queue_run(
        project_id, options.run_options(), overrides=options.overrides(), reserved=reserved
    )
    job.started.wait(START_WAIT_S)
    if job.run_id is not None:
        return f"{run_url(job.run_id)}/progress"
    assert job.future is not None
    if job.future.done():
        job.future.result()  # raises the error that stopped the run before it was recorded
        if job.run_id is not None:  # pragma: no cover - recorded just after the wait
            return f"{run_url(job.run_id)}/progress"
    return _queue_url(job.ticket)


def _store_inputs(services: LocalServices, project_id: str, batch: UploadBatch | None, pasted: str) -> None:
    """Store a pasted list and the uploaded files of one form in the project."""
    if pasted:
        services.projects.check_paste(project_id, pasted)  # refuse before writing a file
    if batch is not None:
        services.projects.store_uploads(project_id, batch.files, with_list=bool(pasted))
    if pasted:
        services.projects.store_paste(project_id, pasted)


def _new_check(
    services: LocalServices, batch: UploadBatch | None, pasted: str, name: str, options: CheckOptions
) -> str:
    """Create a project for the upload, store the files and the pasted list and start the
    check; the page to go to.

    A place in the person's run queue is held first, so that a full queue refuses the upload
    before a project is created or a file is written."""
    wanted = name or (project_name_for(batch) if batch is not None else PASTED_PROJECT_NAME)
    with services.projects.reserve_queue_place():
        info = services.projects.create_project(_unique_name(services, wanted))
        try:
            _store_inputs(services, info.project_id, batch, pasted)
        except BaseException:
            services.projects.discard_if_empty(info.project_id)
            raise
        return _start_check(services, info.project_id, options, reserved=True)


@router.post("/checks")
async def new_check(request: Request) -> Response:
    """Start a check of uploaded files in a new project; redirects to its progress page."""
    services = services_of(request)
    form = await _read_form(request)
    try:
        require_csrf(request, form)
        name = _form_text(form, "name", 120)
        options: CheckOptions | None = None
        try:
            options = _check_options(request, form)
            if services.registry.workspace is None:
                raise UsageError(
                    "this server has no folder for new projects: start it with --workspace DIR "
                    "(or add files to an existing project)"
                )
            batch, pasted = await _form_inputs(form, _upload_limits(services, _settings(request)))
            target = await run_in_threadpool(_new_check, services, batch, pasted, name, options)
        except (CiteProofError, ValidationError) as exc:
            message, hint = _error_text(exc)
            page = partial(
                _projects_page,
                request,
                error=message,
                hint=hint,
                options=options,
                name=name,
                pasted=_pasted(form),
            )
            return _busy_page(await run_in_threadpool(page, status_code=_status_of(exc)))
    finally:
        await form.close()
    return _see_other(target)


def _error_text(exc: Exception) -> tuple[str, str | None]:
    if isinstance(exc, ValidationError):
        return ("the options are not valid: " + str(exc.errors()[0].get("msg", "invalid value")), None)
    hint = getattr(exc, "hint", None)
    message = str(exc) or str(getattr(exc, "code", "error"))
    if not message.endswith((".", "?", "!")):
        message += "."
    return (message, hint if isinstance(hint, str) else None)


def _status_of(exc: Exception) -> int:
    if isinstance(exc, InputError):
        return 422
    if isinstance(exc, CiteProofError) and exc.code == "not_found":
        return 404
    if isinstance(exc, CiteProofError) and exc.code == "queue_full":
        return 429
    if isinstance(exc, CiteProofError) and exc.code == "server_busy":
        return 503
    return 400


def _busy_page(response: HTMLResponse) -> HTMLResponse:
    """A refused check page: "busy" answers (429, 503) say when to try again."""
    if response.status_code in (429, 503):
        response.headers["Retry-After"] = str(RETRY_AFTER_S)
    return response


def _project_page(
    request: Request,
    project_id: str,
    *,
    error: str | None = None,
    hint: str | None = None,
    options: CheckOptions | None = None,
    error_lead: str = "The check was not started:",
    pasted: str = "",
    status_code: int = 200,
) -> HTMLResponse:
    services = services_of(request)
    info = services.projects.project(project_id)
    inputs = services.projects.inputs(project_id)
    runs = tuple(sorted(services.runs.runs(project_id), key=lambda r: -run_number(r.run_id)))
    has_suppressions = has_page(request, "/projects/{}/suppressions")
    return render_page(
        request,
        "pages/project.html.j2",
        {
            "project": info,
            "inputs": inputs,
            "runs": runs,
            "error": error,
            "hint": hint,
            "error_lead": error_lead,
            "pasted": pasted,
            "lists_only": bool(inputs) and all(a.format is InputFormat.REFLIST for a in inputs),
            "server_offline": bool(getattr(_settings(request), "offline", False)),
            "max_upload": _upload_limits(services, _settings(request)).max_total_bytes,
            "paste_limit": paste_limit_text(services.projects.reflist_limits()),
            "suppressions_href": f"/projects/{quote(project_id, safe='')}/suppressions"
            if has_suppressions
            else None,
            **_style_context(request, options),
        },
        title=info.name,
        current="/",
        breadcrumbs=(NavItem("Checks", "/"), NavItem(info.name, f"/projects/{quote(project_id, safe='')}")),
        scripts=("upload.js",),
        status_code=status_code,
    )


@router.get("/projects/{project_id}", response_class=HTMLResponse)
async def project_page(request: Request, project_id: str) -> Response:
    """One project: inputs, runs, add files, run again."""
    return await run_in_threadpool(_project_page, request, project_id)


@router.post("/projects/{project_id}/runs")
async def run_again(request: Request, project_id: str) -> Response:
    """Start a check of the project's inputs; redirects to its progress page."""
    services = services_of(request)
    form = await _read_form(request)
    try:
        require_csrf(request, form)
        await run_in_threadpool(services.registry.root, project_id)
        options: CheckOptions | None = None
        try:
            options = _check_options(request, form)
            target = await run_in_threadpool(_start_check, services, project_id, options)
        except (CiteProofError, ValidationError) as exc:
            if isinstance(exc, CiteProofError) and exc.code == "not_found":
                raise
            message, hint = _error_text(exc)
            page = partial(_project_page, request, project_id, error=message, hint=hint, options=options)
            return _busy_page(await run_in_threadpool(page, status_code=_status_of(exc)))
    finally:
        await form.close()
    return _see_other(target)


@router.post("/projects/{project_id}/inputs")
async def add_files(request: Request, project_id: str) -> Response:
    """Add uploaded files to a project; redirects back to the project page."""
    services = services_of(request)
    form = await _read_form(request)
    try:
        require_csrf(request, form)
        await run_in_threadpool(services.registry.root, project_id)
        try:
            batch, pasted = await _form_inputs(form, _upload_limits(services, _settings(request)))
            await run_in_threadpool(_store_inputs, services, project_id, batch, pasted)
        except CiteProofError as exc:
            message, hint = _error_text(exc)
            page = partial(
                _project_page,
                request,
                project_id,
                error=message,
                hint=hint,
                error_lead="Nothing was added:",
                pasted=_pasted(form),
            )
            return _busy_page(await run_in_threadpool(page, status_code=_status_of(exc)))
    finally:
        await form.close()
    return _see_other(f"/projects/{quote(project_id, safe='')}?notice=added")


# ----------------------------------------------------------------------------- progress
def _progress_text(status: RunStatus, progress: tuple[int, int] | None) -> str:
    if status.status == "finished":
        return "The check has finished."
    if status.status == "failed":
        return "The check stopped with an error."
    if progress is None or progress[1] == 0:
        return "Reading the inputs and preparing the registry lookups."
    done, total = progress
    if done >= total:
        return f"Looked up all {total} references. Comparing, checking rules and writing the report."
    return f"Looked up {done} of {total} references in the registries."


def _progress_state(services: LocalServices, run_id: str) -> tuple[RunStatus, tuple[int, int] | None]:
    status = services.runs.status(run_id)
    return status, services.worker.progress(run_id)


@router.get("/runs/{run_id}/progress", response_class=HTMLResponse)
async def progress_page(request: Request, run_id: str) -> Response:
    """Progress of a run; once it has finished, a redirect to its overview."""
    services = services_of(request)
    status, progress = await run_in_threadpool(_progress_state, services, run_id)
    if status.status == "finished":
        return _see_other(run_url(run_id))
    info = await run_in_threadpool(services.projects.project, status.project_id)
    return render_page(
        request,
        "pages/run_progress.html.j2",
        {
            "status": status,
            "number": run_number(run_id),
            "project": info,
            "done": progress[0] if progress else 0,
            "total": progress[1] if progress else 0,
            "text": _progress_text(status, progress),
            "refresh": PROGRESS_REFRESH_S if status.status == "running" else None,
            "progress_json": f"{run_url(run_id)}/progress.json",
            "overview_href": run_url(run_id),
        },
        title=f"Run {run_number(run_id)} of {info.name}",
        current="/",
        breadcrumbs=(
            NavItem("Checks", "/"),
            NavItem(info.name, f"/projects/{quote(status.project_id, safe='')}"),
            NavItem(f"Run {run_number(run_id)}", f"{run_url(run_id)}/progress"),
        ),
        scripts=("progress.js",),
    )


@router.get("/runs/{run_id}/progress.json")
async def progress_json(request: Request, run_id: str) -> Response:
    """Progress of a run for ``progress.js``."""
    status, progress = await run_in_threadpool(_progress_state, services_of(request), run_id)
    return JSONResponse(
        {
            "status": status.status,
            "done": progress[0] if progress else 0,
            "total": progress[1] if progress else 0,
            "text": _progress_text(status, progress),
            "href": run_url(run_id),
        },
        headers={"Cache-Control": "no-store"},
    )


# ----------------------------------------------------------------------------- queue
def _queue_text(state: QueueState) -> str:
    if state.ahead == 0:
        return "Starting the check."
    if state.ahead == 1:
        return "Waiting for the check that is running now to finish. This check starts right after it."
    return f"Waiting for {state.ahead} earlier checks to finish. This check starts after them."


def _queue_running_href(state: QueueState) -> str | None:
    return f"{run_url(state.running)}/progress" if state.running else None


#: What the queue page and its status say about a queued check the server does not know.
QUEUE_LOST_TEXT: Final = (
    "The server was restarted before your check started. Nothing was checked. Start it again."
)


def _queue_state(services: LocalServices, ticket: str) -> QueueState:
    """Where a queued check is; unknown to these services when its project is not theirs."""
    state = services.worker.queue_state(ticket)
    # the run worker is shared by every workspace: a check of someone else's project is
    # answered exactly like a ticket that does not exist
    known = services.registry.ids()
    if state.project_id not in known:
        raise NotFoundError("this queued check is not known to the server (it may have been restarted)")
    if state.running is not None and parse_run_id(state.running)[0] not in known:
        # the check running now belongs to someone else: say only that one is running
        state = replace(state, running=None)
    return state


@router.get("/queue/{ticket}", response_class=HTMLResponse)
async def queue_page(request: Request, ticket: str) -> Response:
    """A check that waits for an earlier one; once it has started, a redirect to its progress."""
    services = services_of(request)
    try:
        state = await run_in_threadpool(_queue_state, services, ticket)
    except NotFoundError:
        # waiting checks are not kept across a restart; any unknown ticket (or one of
        # someone else) gets the same page
        return render_page(
            request, "pages/queue_lost.html.j2", {}, title="This check did not start", status_code=404
        )
    if state.status == "started" and state.run_id is not None:
        return _see_other(f"{run_url(state.run_id)}/progress")
    info = await run_in_threadpool(services.projects.project, state.project_id)
    error: tuple[str, str | None] | None = None
    if state.error is not None:
        error = (
            _error_text(state.error)
            if isinstance(state.error, CiteProofError)
            else (INTERNAL_RUN_ERROR, None)
        )
    return render_page(
        request,
        "pages/run_queued.html.j2",
        {
            "state": state,
            "project": info,
            "text": _queue_text(state),
            "running_href": _queue_running_href(state),
            "error": error,
            "refresh": PROGRESS_REFRESH_S if state.status == "queued" else None,
            "progress_json": f"{_queue_url(ticket)}/status.json",
        },
        title=f"Queued check of {info.name}",
        current="/",
        breadcrumbs=(
            NavItem("Checks", "/"),
            NavItem(info.name, f"/projects/{quote(state.project_id, safe='')}"),
        ),
        scripts=("progress.js",),
    )


@router.get("/queue/{ticket}/status.json")
async def queue_json(request: Request, ticket: str) -> Response:
    """Where a queued check is, for ``progress.js`` (``finished`` = it has started; ``lost``
    = not known, the page then shows why)."""
    try:
        state = await run_in_threadpool(_queue_state, services_of(request), ticket)
    except NotFoundError:
        return JSONResponse(
            {"status": "lost", "done": 0, "total": 0, "text": QUEUE_LOST_TEXT, "href": "/"},
            status_code=404,
            headers={"Cache-Control": "no-store"},
        )
    started = state.status == "started" and state.run_id is not None
    return JSONResponse(
        {
            "status": "finished" if started else ("running" if state.status == "queued" else state.status),
            "done": 0,
            "total": 0,
            "text": _queue_text(state),
            "href": f"{run_url(state.run_id)}/progress" if started and state.run_id else _queue_url(ticket),
        },
        headers={"Cache-Control": "no-store"},
    )


# ----------------------------------------------------------------------------- run overview
#: Downloads offered on the run overview: ``(export format, label, needs the check command)``.
_EXPORTS: Final[tuple[tuple[str, str, bool], ...]] = (
    ("html", "HTML report (print or share)", False),
    ("json", "JSON report", False),
    ("sarif", "SARIF", False),
    ("csv", "CSV tables (zip)", False),
    ("bib-corrected", "Corrected .bib", True),
    ("bib-review", "Entries to review (.bib)", True),
    ("diff", "Changes (diff)", True),
)
#: Downloads about .bib entries, empty for a run that read only plain-text lists.
_BIB_ONLY_EXPORTS: Final = frozenset({"bib-corrected", "bib-review", "diff"})
#: Downloads of a run that checked a reference list: the annotated list and the list as .bib
#: (when the run read one list), and all its files as one zip.
_REFLIST_ANNOTATED: Final = "Annotated reference list (.txt)"
_REFLIST_AS_BIB: Final = "Reference list as .bib"
_REFLIST_ZIP: Final = "Reference list files (zip)"


def _overview(request: Request, run_id: str) -> Response:
    loaded = _finished_run(request, run_id)
    if isinstance(loaded, Response):
        return loaded
    report = loaded.report
    view = loaded.view
    exports: tuple[tuple[str, str], ...] = ()
    reflist_base: str | None = None
    if has_page(request, "/api/v1/runs/{}/exports/{}"):
        base = f"/api/v1/runs/{quote(run_id, safe='')}/exports/"
        check = report.manifest.command == "check"
        list_only = bool(loaded.counts().get(LIST_ONLY))
        exports = tuple(
            (base + fmt + ("?decisions=current" if fmt in _BIB_ONLY_EXPORTS else ""), label)
            for fmt, label, needs_check in _EXPORTS
            if (check or not needs_check) and not (list_only and fmt in _BIB_ONLY_EXPORTS)
        )
        if view.reference_lists:
            reflist_base = base + "reflist"
            names = list_file_names(view.reference_lists)
            if len(names) == 1:
                _corrected, annotated, bib = names[0]
                exports = (
                    *exports,
                    (f"{reflist_base}?file={quote(annotated, safe='')}", _REFLIST_ANNOTATED),
                    (f"{reflist_base}?file={quote(bib, safe='')}", _REFLIST_AS_BIB),
                )
            exports = (*exports, (reflist_base + "?archive=true", _REFLIST_ZIP))
    safe = None
    if report.manifest.command == "check" and any(c.safe for c in report.result.corrections):
        view_safe = services_of(request).approvals.safe_set(run_id)
        if view_safe.latest and view_safe.safe.count:
            safe = (view_safe.safe.count, f"{run_url(run_id)}/corrections/accept-safe")
    return render_page(
        request,
        "pages/run_overview.html.j2",
        {
            "run": loaded,
            "safe": safe,
            "view": view,
            "overview": build_overview(view, run_url(run_id)),
            "key_fold": fold_findings(view.key_findings, view.stages),
            "other_fold": fold_findings(view.other_findings, view.stages),
            "manifest": report.manifest,
            "exports": exports,
            "exports_base": reflist_base,
            "reflist_files": list_file_names(view.reference_lists),
            "not_checked_with_unreadable": NOT_CHECKED_WITH_NO_DOI
            if view.no_doi
            else NOT_CHECKED_WITH_UNREADABLE,
            "check_label": _check_label(report.manifest.command, view),
            "evidence_base": "/evidence/" if has_page(request, "/evidence/{}") else None,
        },
        title=f"Run {loaded.number} of {loaded.project_name}",
        scripts=("reflist.js",) if view.reference_lists else (),
        current="/",
        run_items=run_nav(request, run_id, "", loaded.counts()),
        breadcrumbs=loaded.breadcrumbs(),
    )


def _check_label(command: str, view: ReportView) -> str:
    """What the run's status line calls the run: "DOI-only check" when every reference comes
    from a list checked by DOI only, "Full check" for another check, else the command."""
    if command != "check":
        return command
    lists = view.reference_lists
    listed = sum(len(rl.items) for rl in lists)
    if lists and all(rl.doi_only for rl in lists) and listed == len(view.records):
        return "DOI-only check"
    return "Full check"


@router.get("/runs/{run_id}", response_class=HTMLResponse)
async def run_overview(request: Request, run_id: str) -> Response:
    """Overview of a finished run (a running run redirects to its progress page)."""
    return await run_in_threadpool(_overview, request, run_id)


# ----------------------------------------------------------------------------- diagnostics
def _diagnostics(request: Request, run_id: str) -> Response:
    loaded = _finished_run(request, run_id)
    if isinstance(loaded, Response):
        return loaded
    return render_page(
        request,
        "pages/diagnostics.html.j2",
        {"run": loaded, "view": loaded.view},
        title=f"Diagnostics of run {loaded.number}",
        current="/",
        run_items=run_nav(request, run_id, "/diagnostics", loaded.counts()),
        breadcrumbs=loaded.breadcrumbs(NavItem("Diagnostics", f"{run_url(run_id)}/diagnostics")),
    )


@router.get("/runs/{run_id}/diagnostics", response_class=HTMLResponse)
async def diagnostics_page(request: Request, run_id: str) -> Response:
    """Messages of the readers, extractors and engines: what could not be read, and why."""
    return await run_in_threadpool(_diagnostics, request, run_id)


# ----------------------------------------------------------------------------- references
@dataclass(frozen=True)
class ReferenceFilter:
    q: str = ""
    verdict: str = ""
    severity: str = ""
    source: str = ""

    @property
    def active(self) -> bool:
        return bool(self.q or self.verdict or self.severity or self.source)

    def matches(self, pub: PublicationRow) -> bool:
        """True when the publication passes the filter (the text and the source may match any
        of its records; the verdict is the publication's most serious one)."""
        rows = [m.row for m in pub.members]
        if self.q:
            needle = self.q.casefold()
            hay = " ".join(
                " ".join(
                    (r.ref.label, r.ref.secondary or "", r.record.field_value("title") or "", r.location)
                )
                for r in rows
            ).casefold()
            if needle not in hay:
                return False
        if self.verdict:
            code = pub.verdict.value if pub.verdict is not None else "NONE"
            if code != self.verdict:
                return False
        if self.severity:
            wanted = {"error": 0, "warning": 1, "info": 2}.get(self.severity)
            if wanted is None or pub.severity_counts[wanted] == 0:
                return False
        return not (self.source and all(r.source != self.source for r in rows))


def _filter_of(request: Request) -> ReferenceFilter:
    p = request.query_params
    return ReferenceFilter(
        q=p.get("q", "").strip()[:200],
        verdict=p.get("verdict", "").strip()[:40],
        severity=p.get("severity", "").strip().lower()[:10],
        source=p.get("source", "").strip()[:40],
    )


def _references(request: Request, run_id: str) -> Response:
    loaded = _finished_run(request, run_id)
    if isinstance(loaded, Response):
        return loaded
    view = loaded.view
    flt = _filter_of(request)
    rows = tuple(p for p in view.publications if flt.matches(p))
    sources = tuple(sorted({r.source for r in view.records}))
    present = {p.verdict for p in view.publications if p.verdict is not None}
    verdict_options = tuple((v.value, VERDICT_LABEL[v]) for v in VERDICT_ORDER if v in present)
    return render_page(
        request,
        "pages/references.html.j2",
        {
            "run": loaded,
            "view": view,
            "rows": rows,
            "total": len(view.publications),
            "flt": flt,
            "sources": sources,
            "verdict_options": verdict_options,
            "has_unverified": any(p.verdict is None for p in view.publications),
        },
        title=f"References of run {loaded.number}",
        current="/",
        run_items=run_nav(request, run_id, "/references", loaded.counts()),
        breadcrumbs=loaded.breadcrumbs(NavItem("References", f"{run_url(run_id)}/references")),
    )


@router.get("/runs/{run_id}/references", response_class=HTMLResponse)
async def references_page(request: Request, run_id: str) -> Response:
    """The references of a run, filterable by text, verdict, severity and source."""
    return await run_in_threadpool(_references, request, run_id)


@dataclass(frozen=True)
class DecisionView:
    state: ApprovalState
    note: str | None


#: What each verdict signal means, as a sentence for the reference page.
SIGNAL_TEXT: Final[Mapping[str, str]] = {
    "doi.not_registered": "No DOI registration agency knows this DOI.",
    "id.not_registered": "The identifier does not exist according to the registry that issues it.",
    "id.resolves_to_other_work": "The identifier exists, but it belongs to a different work.",
    "search.no_candidate": "No registry search found a work close to this reference.",
    "hybrid.fields_from_two_works": "Its fields match two different works.",
    "hybrid.authors_disjoint_on_exact_title": "A work with this exact title exists, but by other authors.",
    "venue.not_publishing_in_year": "The registries list no works of this venue in the cited year.",
    "venue.issn_unregistered": "The cited ISSN is unknown to the registries.",
    "internal.doi_prefix_venue_mismatch": "The DOI prefix belongs to another publisher than the venue's.",
    "internal.year_after_as_of_date": "The year is later than the date of the check.",
    "internal.page_range_implausible": "The page range is descending or implausibly long.",
}


def verdict_reasons(row: RecordRow) -> tuple[str, ...]:
    """Short sentences that explain the verdict of a record: its signals, strongest first."""
    v = row.verification
    if v is None:
        return ()
    order = {"strong": 0, "moderate": 1, "weak": 2}
    out: list[str] = []
    for sig in sorted(v.signals, key=lambda s: (order.get(s.strength.value, 3), s.code)):
        text = SIGNAL_TEXT.get(sig.code, sig.code)
        if text not in out:
            out.append(text)
    return tuple(out)


def printed_copy_ids(view: ReportView) -> frozenset[str]:
    """Records that are the printed copy (.bbl item, PDF reference) of a publication whose
    primary record is a .bib entry: their findings and corrections belong to the entry."""
    bib = (RecordSourceFormat.BIBTEX_ENTRY, RecordSourceFormat.BIBLATEX_ENTRY)
    out: set[str] = set()
    for pub in view.publications:
        if pub.primary.record.source_format not in bib:
            continue
        out.update(
            m.row.record.record_id
            for m in pub.members
            if m.row.record.record_id != pub.primary.record.record_id
        )
    return frozenset(out)


#: Verdicts whose reference page shows "What to do" with title searches on DBLP and Crossref.
_SEARCH_VERDICTS: Final = frozenset({Verdict.LIKELY_FABRICATED, Verdict.ID_POINTS_ELSEWHERE})
_TITLE_NOISE: Final = re.compile(r"[{}\\]+")


def title_searches(record: Any, verdict: Verdict | None) -> tuple[tuple[str, str], ...]:
    """``(site, URL)`` searches for the reference's title, for a reference that was not found
    or whose identifier points elsewhere; empty for every other verdict or without a title.
    The page only links them: nothing is sent until the user opens one."""
    if verdict not in _SEARCH_VERDICTS:
        return ()
    title = " ".join(_TITLE_NOISE.sub("", record.field_value("title") or "").split())[:300]
    if not title:
        return ()
    q = quote(title, safe="")
    return (
        ("DBLP", f"https://dblp.org/search?q={q}"),
        ("Crossref", f"https://search.crossref.org/search/works?q={q}&from_ui=yes"),
    )


def _reference_detail(request: Request, run_id: str, record_id: str) -> Response:
    loaded = _finished_run(request, run_id)
    if isinstance(loaded, Response):
        return loaded
    row = next((r for r in loaded.view.records if r.record.record_id == record_id), None)
    if row is None:
        raise StarletteHTTPException(404, f"run {run_id} has no reference {record_id}")
    services = services_of(request)
    decisions: dict[str, DecisionView] = {}
    if row.corrections:
        stored = services.approvals.decisions(loaded.project_id)
        decisions = {cid: DecisionView(state, note) for cid, (state, note) in stored.items()}
    citations = tuple(c for c in loaded.report.result.citations if record_id in c.resolved_record_ids)
    label = record_label(row.record)
    printed = record_id in printed_copy_ids(loaded.view)
    evidence_base = "/evidence/" if has_page(request, "/evidence/{}") else None
    return render_page(
        request,
        "pages/reference_detail.html.j2",
        {
            "run": loaded,
            "row": row,
            "label": label,
            "v": row.verification,
            "decisions": decisions,
            "citations": citations,
            # a check of a .bib or a list alone reads no citations: "cited 0 times" would mislead
            "citations_read": bool(loaded.report.result.citations),
            "reasons": verdict_reasons(row),
            "points_elsewhere": row.verification is not None
            and row.verification.verdict is Verdict.ID_POINTS_ELSEWHERE,
            "searches": title_searches(row.record, row.verification.verdict if row.verification else None),
            "is_printed_copy": printed,
            "evidence_base": evidence_base,
            "self_href": record_url(record_id, run_id),
        },
        title=f"{label.label} in run {loaded.number}",
        current="/",
        run_items=run_nav(request, run_id, "/references", loaded.counts()),
        breadcrumbs=loaded.breadcrumbs(
            NavItem("References", f"{run_url(run_id)}/references"),
            NavItem(label.label, record_url(record_id, run_id)),
        ),
    )


@router.get("/runs/{run_id}/references/{record_id}", response_class=HTMLResponse)
async def reference_detail(request: Request, run_id: str, record_id: str) -> Response:
    """One reference of a run: comparison, evidence, trace, issues and corrections."""
    return await run_in_threadpool(_reference_detail, request, run_id, record_id)


def _local_target(value: str, fallback: str) -> str:
    """A same-site path to return to (never another host or scheme)."""
    if value.startswith("/") and not value.startswith("//") and "\\" not in value and "\n" not in value:
        return value
    return fallback


@router.post("/corrections/{correction_id}/decision")
async def decide(request: Request, correction_id: str) -> Response:
    """Approve or reject a correction (or withdraw the decision); redirects back."""
    services = services_of(request)
    form = await _read_form(request)
    try:
        require_csrf(request, form)
        state = _form_text(form, "state", 20).lower()
        note = _form_text(form, "note", 2000)
        project_id = _form_text(form, "project_id", 64) or None
        back = _local_target(_form_text(form, "next", 2000), "/")
    finally:
        await form.close()
    if state not in ("approved", "rejected", "proposed"):
        raise UsageError("choose approve or reject")
    cid = correction_id.strip().lower()
    await run_in_threadpool(lambda: services.approvals.decide(cid, state, note, project_id=project_id))
    sep = "&" if "?" in back else "?"
    return _see_other(f"{back}{sep}{urlencode({'notice': state})}#corr-{cid[:16]}")


# ----------------------------------------------------------------------------- sign-in
def _accounts(request: Request) -> Tenancy | None:
    """The tenancy of a server with accounts (``None`` otherwise)."""
    tenancy = _tenancy(request)
    return tenancy if tenancy is not None and tenancy.mode is TenancyMode.ACCOUNTS else None


def _login_page(request: Request, *, error: str | None = None, status_code: int = 200) -> HTMLResponse:
    return render_page(
        request,
        "pages/login.html.j2",
        {
            "error": error,
            "next": _local_target(request.query_params.get("next", "/"), "/"),
            "accounts": _accounts(request) is not None,
        },
        title="Sign in",
        status_code=status_code,
    )


@router.get("/login", response_class=HTMLResponse)
async def login_form(request: Request) -> Response:
    """Ask for the server's token or a personal access code (only when the server needs one)."""
    if _settings(request).token is None and _accounts(request) is None:
        return _see_other("/")
    return _login_page(request)


@router.post("/login")
async def login(request: Request) -> Response:
    """Check the token (or the access code of an account) and keep a session cookie."""
    settings = _settings(request)
    form = await _read_form(request)
    try:
        require_csrf(request, form)
        given = form.get("token")
        target = _local_target(_form_text(form, "next", 2000), "/")
    finally:
        await form.close()
    accounts = _accounts(request)
    if accounts is not None:
        code = given.strip()[:200] if isinstance(given, str) else ""
        sid = await run_in_threadpool(accounts.login, code) if code else None
        if sid is None:
            return _login_page(
                request, error="That access code is not known to this server.", status_code=401
            )
        response = _see_other(target)
        response.set_cookie(
            _cookie(request, ACCOUNT_COOKIE),
            sid,
            httponly=True,
            samesite="lax",
            secure=_secure(request),
            path="/",
        )
        return response
    expected: str | None = getattr(request.app.state, "web_session", None)
    if settings.token is None or expected is None:
        return _see_other("/")
    token = given.strip().encode("utf-8") if isinstance(given, str) else b""
    if not token or not hmac.compare_digest(token, settings.token.get_secret_value().encode("utf-8")):
        return _login_page(
            request, error="That token is not the one this server was started with.", status_code=401
        )
    response = _see_other(target)
    response.set_cookie(
        _cookie(request, _SESSION_COOKIE),
        expected,
        httponly=True,
        samesite="strict",
        secure=_secure(request),
        path="/",
    )
    return response


@router.post("/logout")
async def logout(request: Request) -> Response:
    """Forget the session cookie in this browser and go back to the sign-in page."""
    form = await _read_form(request)
    try:
        require_csrf(request, form)
    finally:
        await form.close()
    accounts = _accounts(request)
    if accounts is not None:
        accounts.logout(request.cookies.get(_cookie(request, ACCOUNT_COOKIE), ""))
        response = _see_other("/login")
        response.delete_cookie(
            _cookie(request, ACCOUNT_COOKIE), path="/", httponly=True, samesite="lax", secure=_secure(request)
        )
        return response
    if _settings(request).token is None:
        return _see_other("/")
    response = _see_other("/login")
    response.delete_cookie(
        _cookie(request, _SESSION_COOKIE), path="/", httponly=True, samesite="strict", secure=_secure(request)
    )
    return response


# ----------------------------------------------------------------------------- mounting
def register(app: FastAPI) -> None:
    """Mount the pages, the static assets and the HTML error pages on ``app``."""
    app.state.web_csrf_secret = secrets.token_bytes(32)
    app.state.html_error = render_error
    app.include_router(router)
    # The static files are typed from the system's MIME table, which minimal Linux images and
    # some macOS setups lack for web fonts; register the types the pages use.
    for mime, ext in (("font/woff2", ".woff2"), ("font/woff", ".woff"), ("image/svg+xml", ".svg")):
        mimetypes.add_type(mime, ext)
    app.mount("/static", StaticFiles(packages=[_STATIC_PACKAGE]), name="static")
