"""The public website served beside the checker (``citeproof serve --site-dir DIR``).

The official container image carries the website built in its server layout
(``scripts/build_site.py --layout server``): the guides, the accuracy and privacy pages, the
rule reference, the browser edition and the files for search engines. The server answers
those files at the same addresses they had on a static host, so one server is the whole
public face of CiteProof. Its own pages keep their addresses: the checker stays at ``/``.

How the files are answered (:func:`load_site` reads the folder once, at start-up):

* Only a ``GET`` (or ``HEAD``) of an address that is a file of the folder is answered from
  it, before the request reaches the pages of the server: no token, account or session is
  needed, no private session is created and no cookie is set. Every other request goes on
  as before; a missing address gets the server's own "not found" page.
* Each file carries an ``ETag`` (a digest of its bytes, computed at start-up) and
  ``Cache-Control: no-cache``: browsers keep the files and ask once per visit whether they
  changed (``304 Not Modified``).
* The Content-Security-Policy of the files below ``/browser/`` is the browser edition's own
  (it runs WebAssembly in a worker and asks the registries itself); every other file gets
  the stricter policy of the documentation pages (no script at all). Both come from
  ``site.json``, written by the same build as the pages, with ``frame-ancestors 'none'``
  added. The server's own pages keep the server's policy.
* ``/index.html`` and ``/index.html.md`` (the static website's home page) redirect to ``/``,
  and a folder without its slash (``/browser``) to the folder.
* Hidden files, ``site.json`` and the files of static hosts (``404.html``, ``CNAME``, the root
  ``index.html``) are never served, and symbolic links are refused.

A missing or invalid ``site.json`` makes :func:`load_site` raise :class:`SiteUnavailable`;
the server then logs one warning and runs without the website (the checker is unaffected).

Live parts (:meth:`Site.with_fragments`). A page of the server build may hold a part that the
server fills in when it answers, between two HTML comments,
``<!--citeproof:NAME-->fallback<!--/citeproof:NAME-->``. The fallback is what is true when
the server does not fill it in. :func:`load_site` notes, for each page, the names it holds
and keeps such pages in memory (they are small). With a fragment for a name, the page is
answered from memory with the fragment's HTML in place of the fallback (the comments stay),
an ``ETag`` of the answered bytes, and the result kept for a minute. A fragment that fails,
or a name without a fragment, keeps the fallback: a page never fails because of a live part.
The pages of the browser edition (below ``/browser/``) are never changed: ``bundle.json``
pins their bytes. Without fragments every file is answered exactly as before.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Final

from starlette.requests import Request
from starlette.responses import FileResponse, Response

__all__ = [
    "BROWSER_PREFIX",
    "FRAGMENT_SECONDS",
    "MARKER_RE",
    "MEDIA_TYPES",
    "SITE_FORMAT",
    "SITE_JSON",
    "Site",
    "SiteFile",
    "SiteUnavailable",
    "load_site",
    "render_fragment",
    "usage_of",
]

#: The file of a server build that describes it.
SITE_JSON: Final = "site.json"
#: The version of ``site.json`` this server reads.
SITE_FORMAT: Final = 1
#: Addresses of the browser edition: they get its own Content-Security-Policy.
BROWSER_PREFIX: Final = "/browser/"
#: Added to both policies of the website: no other site may show these pages in a frame.
_FRAME_ANCESTORS: Final = "frame-ancestors 'none'"

_log = logging.getLogger(__name__)

#: A live part of a page: ``<!--citeproof:NAME-->fallback<!--/citeproof:NAME-->``.
MARKER_RE: Final = re.compile(rb"<!--citeproof:([a-z][a-z0-9-]{0,40})-->(.*?)<!--/citeproof:\1-->", re.DOTALL)
#: How long a page with live parts is kept once filled in (seconds).
FRAGMENT_SECONDS: Final = 60.0
#: The media type of each file extension of the website, fixed here (the system's table
#: differs between machines and lacks some of these types).
MEDIA_TYPES: Final[Mapping[str, str]] = {
    ".html": "text/html; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".bst": "text/plain; charset=utf-8",
    ".xml": "application/xml",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".json": "application/json",
    ".webmanifest": "application/manifest+json",
    ".wasm": "application/wasm",
    ".woff2": "font/woff2",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".whl": "application/zip",
    ".zip": "application/zip",
}
_DEFAULT_TYPE: Final = "application/octet-stream"

#: Files of static hosts that the server never answers (it has pages of its own for them).
_NOT_SERVED: Final = frozenset({SITE_JSON, "404.html", "CNAME", "index.html"})
#: Addresses of the static website that are the server's home page here.
_HOME_ALIASES: Final = frozenset({"/index.html", "/index.html.md"})
#: A policy is one header line of printable ASCII.
_POLICY_RE: Final = re.compile(r"^[\x20-\x7e]{1,4096}$")


class SiteUnavailable(Exception):
    """The folder holds no usable server build of the website."""


@dataclass(frozen=True)
class SiteFile:
    """One file of the website: where it is, its media type and its ``ETag``."""

    path: Path
    media_type: str
    etag: str


@dataclass(frozen=True)
class Site:
    """A server build of the website, read once at start-up."""

    root: Path
    #: ``https://<domain>``: the address the website was built for.
    origin: str
    #: The policies of the documentation pages and of the browser edition (with
    #: ``frame-ancestors 'none'``); the second is ``None`` without a browser edition.
    page_policy: str
    browser_policy: str | None
    #: The structured data of the home page (a JSON-LD document).
    home_json_ld: Mapping[str, Any]
    #: ``{address: file}``, the addresses as the browser asks for them (``/faq.html``).
    files: Mapping[str, SiteFile]
    #: ``{address: target}`` of the redirects (``/browser`` -> ``/browser/``).
    redirects: Mapping[str, str]
    #: ``{address: (bytes, names)}`` of the pages with live parts (never the browser edition).
    marked: Mapping[str, tuple[bytes, tuple[str, ...]]] = field(default_factory=dict)
    #: ``{name: fragment}``: the HTML of each live part this server fills in.
    fragments: Mapping[str, Callable[[], str]] = field(default_factory=dict)
    fragment_seconds: float = FRAGMENT_SECONDS
    _cache: dict[str, tuple[float, bytes, str]] = field(default_factory=dict, compare=False, repr=False)
    _cache_lock: threading.Lock = field(default_factory=threading.Lock, compare=False, repr=False)
    _failed: set[str] = field(default_factory=set, compare=False, repr=False)

    def answers(self, path: str) -> bool:
        """Whether ``path`` is an address of the website (a file or a redirect)."""
        return path in self.files or path in self.redirects

    def without(self, addresses: Iterable[str]) -> Site:
        """This website without ``addresses`` (files and redirects)."""
        gone = frozenset(addresses)
        return replace(
            self,
            files={k: v for k, v in self.files.items() if k not in gone},
            redirects={k: v for k, v in self.redirects.items() if k not in gone},
        )

    def with_fragments(
        self, fragments: Mapping[str, Callable[[], str]], *, seconds: float = FRAGMENT_SECONDS
    ) -> Site:
        """This website with ``fragments`` filling in the live parts of its pages (see the
        module documentation)."""
        return replace(
            self,
            fragments=dict(fragments),
            fragment_seconds=seconds,
            _cache={},
            _cache_lock=threading.Lock(),
            _failed=set(),
        )

    def _fragment(self, name: str) -> bytes | None:
        make = self.fragments.get(name)
        if make is None:
            return None
        try:
            text = make()
            if not isinstance(text, str):
                raise TypeError("a fragment must be text")
            return text.encode("utf-8")
        except Exception as exc:  # the fallback stays: a page never fails because of a live part
            key = f"{name}:{type(exc).__name__}"
            if key not in self._failed:
                self._failed.add(key)
                _log.error("the live part %s of the website is not filled in: %s", name, type(exc).__name__)
            return None

    def _filled(self, path: str) -> tuple[bytes, str] | None:
        """The page at ``path`` with its live parts filled in (``None``: answer the file)."""
        if not self.fragments or path.startswith(BROWSER_PREFIX):
            return None
        page = self.marked.get(path)
        if page is None or not any(n in self.fragments for n in page[1]):
            return None
        now = time.monotonic()
        with self._cache_lock:
            kept = self._cache.get(path)
        if kept is not None and kept[0] > now:
            return kept[1], kept[2]
        parts: dict[str, bytes | None] = {name: self._fragment(name) for name in sorted(set(page[1]))}

        def fill(match: re.Match[bytes]) -> bytes:
            name = match.group(1).decode("ascii")
            inner = parts.get(name)
            if inner is None:
                return match.group(0)
            return (
                b"<!--citeproof:"
                + match.group(1)
                + b"-->"
                + inner
                + b"<!--/citeproof:"
                + match.group(1)
                + b"-->"
            )

        body = MARKER_RE.sub(fill, page[0])
        etag = f'"{hashlib.sha256(body).hexdigest()[:32]}"'
        with self._cache_lock:
            self._cache[path] = (now + self.fragment_seconds, body, etag)
        return body, etag

    def policy(self, path: str) -> str:
        """The Content-Security-Policy of the website's file at ``path``."""
        if path.startswith(BROWSER_PREFIX) and self.browser_policy is not None:
            return self.browser_policy
        return self.page_policy

    def response(self, request: Request) -> Response:
        """The answer to a ``GET`` of an address of the website (see :meth:`answers`)."""
        path = request.url.path
        target = self.redirects.get(path)
        if target is not None:
            return Response(status_code=301, headers={"Location": target, "Cache-Control": "no-cache"})
        found = self.files[path]
        filled = self._filled(path)
        etag = found.etag if filled is None else filled[1]
        headers = {
            "ETag": etag,
            "Cache-Control": "no-cache",
            "Content-Security-Policy": self.policy(path),
        }
        if _etag_matches(request.headers.get("if-none-match", ""), etag):
            return Response(status_code=304, headers=headers)
        if filled is not None:
            return Response(filled[0], media_type=found.media_type, headers=headers)
        return FileResponse(found.path, media_type=found.media_type, headers=headers)


def _etag_matches(header: str, etag: str) -> bool:
    if not header:
        return False
    given = {part.strip().removeprefix("W/") for part in header.split(",")}
    return etag in given or "*" in given


def _with_frame_ancestors(policy: object, what: str) -> str:
    if not isinstance(policy, str) or not _POLICY_RE.match(policy):
        raise SiteUnavailable(f"{SITE_JSON}: {what} is not a Content-Security-Policy")
    directives = [d.strip() for d in policy.split(";") if d.strip()]
    if not any(d.split()[0] == "default-src" for d in directives):
        raise SiteUnavailable(f"{SITE_JSON}: {what} has no default-src directive")
    directives = [d for d in directives if d.split()[0] != "frame-ancestors"]
    return "; ".join([*directives, _FRAME_ANCESTORS])


def _read_description(root: Path) -> dict[str, Any]:
    try:
        data = json.loads((root / SITE_JSON).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SiteUnavailable(f"{root} has no {SITE_JSON}: it is not a server build of the website") from None
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise SiteUnavailable(f"{SITE_JSON} cannot be read ({type(exc).__name__})") from None
    if not isinstance(data, dict) or data.get("format") != SITE_FORMAT:
        raise SiteUnavailable(f"{SITE_JSON} is not of format {SITE_FORMAT}")
    return data


def _etag(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return f'"{digest.hexdigest()[:32]}"'


def load_site(folder: Path) -> Site:
    """Read the server build of the website in ``folder`` (see the module documentation)."""
    root = folder.resolve()
    if not root.is_dir():
        raise SiteUnavailable(f"{folder} is not a folder")
    data = _read_description(root)
    origin = data.get("origin")
    if not isinstance(origin, str) or not re.fullmatch(r"https://[a-z0-9.-]+", origin):
        raise SiteUnavailable(f"{SITE_JSON}: origin must be https://<domain>")
    page_policy = _with_frame_ancestors(data.get("page_csp"), "page_csp")
    raw_browser = data.get("browser_csp")
    browser_policy = None if raw_browser is None else _with_frame_ancestors(raw_browser, "browser_csp")
    home = data.get("home_json_ld")
    if not isinstance(home, dict):
        raise SiteUnavailable(f"{SITE_JSON}: home_json_ld must be a JSON object")
    files: dict[str, SiteFile] = {}
    folders: set[str] = set()
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if path.is_symlink():
            raise SiteUnavailable(f"the website contains a symbolic link: {rel.as_posix()}")
        if not path.is_file() or any(part.startswith(".") for part in rel.parts):
            continue
        name = rel.as_posix()
        if name in _NOT_SERVED:
            continue
        files["/" + name] = SiteFile(path, MEDIA_TYPES.get(path.suffix.lower(), _DEFAULT_TYPE), _etag(path))
        if len(rel.parts) > 1 and rel.name == "index.html":
            folders.add("/" + rel.parent.as_posix())
    redirects = {alias: "/" for alias in _HOME_ALIASES}
    for name in sorted(folders):
        files[name + "/"] = files[name + "/index.html"]
        redirects[name] = name + "/"
    if browser_policy is None and any(p.startswith(BROWSER_PREFIX) for p in files):
        raise SiteUnavailable(f"{SITE_JSON} has no browser_csp, but the website has a browser edition")
    marked: dict[str, tuple[bytes, tuple[str, ...]]] = {}
    for address, found in files.items():
        if not address.endswith(".html") or address.startswith(BROWSER_PREFIX):
            continue
        raw = found.path.read_bytes()
        names = tuple(m.group(1).decode("ascii") for m in MARKER_RE.finditer(raw))
        if names:
            marked[address] = (raw, names)
    return Site(
        root=root,
        origin=origin,
        page_policy=page_policy,
        browser_policy=browser_policy,
        home_json_ld=home,
        files=files,
        redirects=redirects,
        marked=marked,
    )


def render_fragment(template: str, **context: Any) -> str:
    """The HTML of the template ``template`` of the web pages (``site/...``) with
    ``context``: a live part of the website. Raises when the template is missing or fails;
    :meth:`Site.with_fragments` then keeps the page's fallback."""
    from citeproof.web.views import TEMPLATES

    return TEMPLATES.get_template(template).render(**context).strip()


def usage_of(request: Request) -> dict[str, object] | None:
    """The public usage numbers of this server for the context of its pages (``usage``):
    the object of ``GET /api/v1/usage``, or ``None`` when the server does not count."""
    state = request.app.state
    if getattr(state, "usage", None) is None:
        return None
    summary = getattr(state, "usage_summary", None)
    if not callable(summary):
        return None
    result = summary()
    return result if isinstance(result, dict) else None
