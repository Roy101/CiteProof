"""The public website served beside the checker (``citeproof serve --site-dir``).

On the hosted server (private sessions behind the HTTPS proxy, as ``deploy/docker-run.sh``
starts it) the website's files must be answered to everyone, without a session or a cookie,
with the documentation pages' policy or, below ``/browser/``, the browser edition's; the
server's own pages keep the server's policy, and only ``/`` and ``/about`` may be indexed.
The home page then carries what search engines read on a home page, and the pages link to
the website on the same host. A server without the website is unchanged.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from citeproof import branding
from citeproof.api.app import CONTENT_SECURITY_POLICY, ApiSettings, create_app
from citeproof.errors import UsageError
from citeproof.pipeline.service_impl import HostedLimits
from citeproof.web.site_files import MEDIA_TYPES, SiteUnavailable, load_site
from tests.e2e.api_core.helpers import isolated_environment

pytestmark = pytest.mark.e2e

ROOT = Path(__file__).resolve().parents[3]
HOST = "citeproof.usask.ca"
ORIGIN = f"https://{HOST}"
PAGE_CSP = "default-src 'none'; style-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'"
BROWSER_CSP = "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; worker-src 'self'"
#: A small server build: the pages and files the tests ask for.
FILES = {
    "faq.html": b"<!DOCTYPE html><title>FAQ</title>\n",
    "faq.html.md": b"# FAQ\n",
    "guides.html": b"<!DOCTYPE html><title>Guides</title>\n",
    "robots.txt": b"User-agent: *\nAllow: /\n",
    "sitemap.xml": b'<?xml version="1.0"?><urlset></urlset>\n',
    "assets/site.css": b"body{}\n",
    "assets/social-preview.png": b"\x89PNG\r\n",
    "browser/index.html": b"<!DOCTYPE html><title>Browser</title>\n",
    "browser/worker.js": b"self.onmessage = () => {};\n",
    "browser/pyodide/pyodide.asm.wasm": b"\x00asm\x01\x00\x00\x00",
    "browser/.nojekyll": b"",
    "404.html": b"static host page\n",
    "CNAME": b"citeproof.usask.ca\n",
}
PUBLIC = [f"/{name}" for name in FILES if not name.startswith(("404", "CNAME")) and "/." not in name]
HOME_GRAPH = {"@context": "https://schema.org", "@graph": [{"@type": "WebSite", "@id": f"{ORIGIN}/#website"}]}


def write_site(folder: Path) -> Path:
    for name, data in FILES.items():
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    (folder / "site.json").write_text(
        json.dumps(
            {
                "format": 1,
                "origin": ORIGIN,
                "version": None,
                "usage_as_of": None,
                "page_csp": PAGE_CSP,
                "browser_csp": BROWSER_CSP,
                "home_json_ld": HOME_GRAPH,
            }
        ),
        encoding="utf-8",
    )
    return folder


@contextmanager
def served(tmp_path: Path, **overrides: object) -> Iterator[TestClient]:
    """The hosted server as deploy/docker-run.sh starts it, with the website."""
    with isolated_environment(tmp_path / "home"):
        values: dict[str, object] = {
            "workspace": tmp_path / "workspace",
            "private_sessions": True,
            "session_hours": 2,
            "allowed_hosts": (HOST,),
            "secure_cookies": True,
            "hosted": HostedLimits(min_free_bytes=0),
            "site_dir": write_site(tmp_path / "site"),
        }
        values.update(overrides)
        app = create_app(ApiSettings(**values))  # type: ignore[arg-type]
        with TestClient(app, base_url=ORIGIN) as client:
            yield client


def _sessions(tmp_path: Path) -> list[Path]:
    folder = tmp_path / "workspace" / ".sessions"
    return [p for p in folder.iterdir() if p.is_dir()] if folder.is_dir() else []


def test_website_files_need_no_session_and_set_no_cookie(tmp_path: Path) -> None:
    with served(tmp_path) as client:
        for path in PUBLIC:
            response = client.get(path)
            assert response.status_code == 200, path
            assert "set-cookie" not in response.headers, path
            assert "x-robots-tag" not in response.headers, path
            assert response.headers["cache-control"] == "no-cache", path
            assert response.content == FILES[path[1:]], path
        assert client.cookies == {} or not dict(client.cookies)
        assert _sessions(tmp_path) == []
        assert client.get("/browser/").content == FILES["browser/index.html"]
        assert client.get("/faq.html").headers["content-type"] == "text/html; charset=utf-8"
        assert client.get("/browser/pyodide/pyodide.asm.wasm").headers["content-type"] == "application/wasm"
        assert client.get("/faq.html.md").headers["content-type"] == "text/markdown; charset=utf-8"


def test_revalidation_head_and_what_is_not_served(tmp_path: Path) -> None:
    with served(tmp_path) as client:
        first = client.get("/guides.html")
        etag = first.headers["etag"]
        again = client.get("/guides.html", headers={"If-None-Match": etag})
        assert again.status_code == 304 and again.content == b"" and again.headers["etag"] == etag
        head = client.head("/guides.html")
        assert head.status_code == 200 and head.content == b""
        for path, target in (("/browser", "/browser/"), ("/index.html", "/"), ("/index.html.md", "/")):
            moved = client.get(path, follow_redirects=False)
            assert (moved.status_code, moved.headers["location"]) == (301, target), path
        # hidden files, the build's description and the static host's files are not answered
        for path in ("/site.json", "/404.html", "/CNAME", "/browser/.nojekyll", "/browser/../site.json"):
            response = client.get(path)
            assert response.status_code == 404, path
            assert "text/html" in response.headers["content-type"], path  # the server's own page
        # a form sent to a page of the website is not taken as a file request
        assert client.post("/faq.html").status_code in (403, 404, 405)
        # the REST API still answers in its own way
        missing = client.get("/api/v1/nope")
        assert missing.status_code == 404 and missing.headers["content-type"].startswith(
            "application/problem+json"
        )


def test_policies_per_path(tmp_path: Path) -> None:
    with served(tmp_path) as client:
        for path in ("/browser/", "/browser/worker.js", "/browser/pyodide/pyodide.asm.wasm"):
            assert (
                client.get(path).headers["content-security-policy"]
                == BROWSER_CSP + "; frame-ancestors 'none'"
            )
        for path in ("/faq.html", "/robots.txt", "/assets/site.css"):
            assert (
                client.get(path).headers["content-security-policy"] == PAGE_CSP + "; frame-ancestors 'none'"
            )
        for path in ("/", "/about", "/rules", "/no-such-page"):
            response = client.get(path)
            assert response.headers["content-security-policy"] == CONTENT_SECURITY_POLICY, path
        # every answer keeps the other protections
        for path in ("/faq.html", "/browser/", "/"):
            headers = client.get(path).headers
            assert headers["x-content-type-options"] == "nosniff", path
            assert headers["x-frame-options"] == "DENY", path
            assert headers["referrer-policy"] == "no-referrer", path


def test_only_the_public_pages_may_be_indexed(tmp_path: Path) -> None:
    with served(tmp_path) as client:
        for path in ("/", "/about"):
            assert "x-robots-tag" not in client.get(path).headers, path
        for path in ("/rules", "/snapshots", "/no-such-page", "/api/v1/health", "/workspace/delete"):
            assert client.get(path).headers.get("x-robots-tag") == "noindex", path


@pytest.mark.parametrize("mode", ["token", "users"])
def test_the_website_is_open_on_a_server_that_asks_for_a_sign_in(tmp_path: Path, mode: str) -> None:
    if mode == "token":
        overrides: dict[str, object] = {
            "private_sessions": False,
            "hosted": None,
            "token": SecretStr("s3cret-token"),
        }
    else:
        users = tmp_path / "users.toml"
        users.write_text("", encoding="utf-8")
        overrides = {"private_sessions": False, "hosted": None, "users_file": users}
    with served(tmp_path, **overrides) as client:
        for path in PUBLIC:
            response = client.get(path)
            assert response.status_code == 200, (mode, path)
            assert "set-cookie" not in response.headers, (mode, path)
        # the checker still asks for the sign-in
        home = client.get("/", follow_redirects=False)
        assert home.status_code in (303, 307) and home.headers["location"].startswith("/login"), mode


def _head(text: str) -> str:
    return text.split("</head>", 1)[0]


def test_the_home_page_is_the_public_home_page(tmp_path: Path) -> None:
    with served(tmp_path, google_site_verification="Google_code-123") as client:
        text = client.get("/").text
        head = _head(text)
        assert f"<title>{branding.HOME_TITLE}</title>" in head
        assert f'<meta name="description" content="{branding.HOME_DESCRIPTION}">' in head
        assert f'<link rel="canonical" href="{ORIGIN}/">' in head
        assert f'<meta property="og:image" content="{ORIGIN}/assets/social-preview.png">' in head
        assert '<meta name="google-site-verification" content="Google_code-123">' in head
        assert "msvalidate.01" not in head
        (block,) = re.findall(r'<script type="application/ld\+json">(.*?)</script>', head, re.S)
        assert json.loads(block) == HOME_GRAPH
        # what CiteProof is, beside the form, for a visitor without checks (and every crawler)
        assert 'class="section home-intro"' in text and branding.HOME_HEADLINE in text
        assert f'<p class="lead">{branding.HOME_LEAD}</p>' in text
        assert branding.ACCURACY_LINE in text
        for link in ("/accuracy.html", "/rules.html", "/privacy.html", "/browser/", "/about#download"):
            assert f'href="{link}"' in text, link
        # the h1 says what the page does, and comes (with its line) before the form
        assert re.findall(r"<h1[^>]*>(.*?)</h1>", text) == [branding.HOME_H1]
        assert '<h2 id="new-check-title">New check</h2>' in text
        assert text.index(branding.HOME_LEAD) < text.index('<form class="check-form"')
        about_head = _head(client.get("/about").text)
        assert f'<link rel="canonical" href="{ORIGIN}/about">' in about_head
        assert "google-site-verification" not in about_head
        (about_block,) = re.findall(r'<script type="application/ld\+json">(.*?)</script>', about_head, re.S)
        about_nodes = json.loads(about_block)["@graph"]
        assert [n["@type"] for n in about_nodes] == ["AboutPage", "BreadcrumbList"]
        assert about_nodes[0]["url"] == f"{ORIGIN}/about"
        assert about_nodes[0]["about"]["@id"] == f"{ORIGIN}/#software"
        assert [i["item"] for i in about_nodes[1]["itemListElement"]] == [f"{ORIGIN}/", f"{ORIGIN}/about"]
        # nothing is loaded from another site: only addresses of pages, never resources
        for page_text in (text, client.get("/about").text):
            for tag in re.findall(r"<(?:script|img|iframe|link)\b[^>]*>", page_text):
                if 'rel="canonical"' in tag:
                    continue
                assert not re.search(r'(?:src|href)="(?:https?:)?//', tag), tag


def test_pages_link_to_the_website_on_the_same_host(tmp_path: Path) -> None:
    with served(tmp_path) as client:
        about = client.get("/about").text
        for link in (
            "/browser/",
            "/accuracy.html",
            "/quick-start.html",
            "/guides.html",
            "/faq.html",
            "/privacy.html",
        ):
            assert f'href="{link}' in about, link
        assert f'href="{branding.DOCS_URL}/' not in about.split("</head>", 1)[1]
        footer = client.get("/rules").text.split('<footer class="site-footer">', 1)[1]
        assert '<li><a href="/quick-start.html">Documentation</a></li>' in footer
        # the author's page stays linked from the closing line
        assert '<a href="https://palashroy.me/" rel="noopener">Palash Roy</a>' in footer


def test_a_visitor_with_checks_sees_the_project_list_instead(tmp_path: Path) -> None:
    from tests.e2e.web_core.helpers import BIB_BYTES, csrf_of

    with served(tmp_path, offline=True) as client:
        token = csrf_of(client)
        started = client.post(
            "/checks",
            data={"csrf_token": token},
            files=[("files", ("refs.bib", BIB_BYTES, "application/octet-stream"))],
            follow_redirects=False,
            headers={"Origin": ORIGIN},
        )
        assert started.status_code == 303, started.text
        text = client.get("/").text
        assert "home-intro" not in text and 'id="projects-title"' in text


def test_a_server_without_the_website_is_unchanged(tmp_path: Path) -> None:
    with served(tmp_path, site_dir=None) as client:
        text = client.get("/").text
        assert "home-intro" not in text and 'rel="canonical"' not in text and "ld+json" not in text
        assert client.get("/faq.html").status_code == 404
        assert f'<li><a href="{branding.DOCS_URL}/quick-start.html">Documentation</a></li>' in text


def test_a_folder_without_a_server_build_is_not_served(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    (empty / "faq.html").write_text("x", encoding="utf-8")
    with pytest.raises(SiteUnavailable):
        load_site(empty)
    with served(tmp_path, site_dir=empty) as client:
        assert client.get("/faq.html").status_code == 404
        assert client.get("/").status_code == 200
    assert any("website is not served" in r.getMessage() for r in caplog.records)
    bad = write_site(tmp_path / "bad")
    data = json.loads((bad / "site.json").read_text(encoding="utf-8"))
    data["page_csp"] = "script-src *\n"
    (bad / "site.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(SiteUnavailable):
        load_site(bad)
    link = write_site(tmp_path / "linked")
    (link / "evil.html").symlink_to(tmp_path / "bad" / "site.json")
    with pytest.raises(SiteUnavailable):
        load_site(link)


def test_verification_codes_are_checked() -> None:
    with pytest.raises(UsageError):
        ApiSettings(google_site_verification='x" onload="1')
    ApiSettings(bing_site_verification="ABCDEF0123456789")


def _build_site() -> ModuleType:
    name = "citeproof_build_site"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / "build_site.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


def test_media_types_cover_every_file_of_a_server_build() -> None:
    pytest.importorskip("markdown_it")
    site = _build_site()
    settings = site.Settings(domain=HOST, layout=site.LAYOUT_SERVER)
    names = set(site.bundle_files(settings))
    # the browser edition's files (scripts/build_browser_bundle.py and site/browser)
    names |= {f"browser/x{ext}" for ext in (".html", ".js", ".mjs", ".css", ".wasm", ".whl", ".zip")}
    names |= {f"browser/x{ext}" for ext in (".json", ".txt", ".md", ".bst", ".svg", ".woff2")}
    names |= {p.name for p in (ROOT / "site" / "browser").iterdir() if p.is_file()}
    for name in names:
        suffix = Path(name).suffix.lower()
        assert suffix in MEDIA_TYPES, name


def test_a_real_server_build_is_served(tmp_path: Path) -> None:
    """The site.json of the build is one the server reads, and the pages' own policy is the
    header the server sends."""
    pytest.importorskip("markdown_it")
    site = _build_site()
    settings = site.Settings(domain=HOST, layout=site.LAYOUT_SERVER)
    folder = tmp_path / "built"
    site.write_bundle(site.bundle_files(settings), folder)
    loaded = load_site(folder)
    assert loaded.origin == ORIGIN and loaded.browser_policy is None
    page = (folder / "faq.html").read_text(encoding="utf-8")
    (meta,) = re.findall(r'<meta http-equiv="Content-Security-Policy" content="([^"]*)">', page)
    assert loaded.policy("/faq.html") == meta.replace("&#39;", "'") + "; frame-ancestors 'none'"
    assert "/" not in loaded.files and "/faq.html" in loaded.files and "/robots.txt" in loaded.files


def test_a_website_file_never_replaces_a_page_of_the_checker(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    folder = write_site(tmp_path / "site")
    for name in ("about", "rules", "static/web.css", "api/v1/health"):
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text("shadowed\n", encoding="utf-8")
    with caplog.at_level("WARNING"), served(tmp_path, site_dir=folder) as client:
        about = client.get("/about")
        assert about.status_code == 200 and "text/html" in about.headers["content-type"]
        assert b"shadowed" not in about.content
        assert client.get("/api/v1/health").json()["status"] == "ok"
        assert b"shadowed" not in client.get("/static/web.css").content
        # the website's own files are still answered
        assert client.get("/faq.html").content == FILES["faq.html"]
    assert "the website's /about is not served" in caplog.text


def test_the_privacy_page_names_the_cookies_the_server_sets(tmp_path: Path) -> None:
    """The server build's privacy page names the checker's two cookies; this is what the
    hosted server really sets: the form cookie on its pages (a session cookie), the
    private-session cookie on the checker only, with the server's lifetime."""
    with served(tmp_path) as client:
        about = client.get("/about")
        names = {c.split("=", 1)[0] for c in about.headers.get_list("set-cookie")}
        assert names == {"__Host-citeproof_csrf"}
        (csrf,) = about.headers.get_list("set-cookie")
        assert "max-age" not in csrf.lower() and "httponly" in csrf.lower() and "secure" in csrf.lower()
    with served(tmp_path / "again") as client:
        home = client.get("/", headers={"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "none"})
        cookies = {c.split("=", 1)[0]: c.lower() for c in home.headers.get_list("set-cookie")}
        assert set(cookies) == {"__Host-citeproof_csrf", "__Host-citeproof_private"}
        assert "max-age=7200" in cookies["__Host-citeproof_private"]
        assert all("httponly" in c and "secure" in c for c in cookies.values())
        # opening the checker stores nothing for the session yet ("only when you start a check")
        assert _sessions(tmp_path / "again") == []
    with served(tmp_path / "missing") as client:
        # a mistyped or former address: the not-found page, without a private session
        for address in ("/nope.html", "/404.html", "/CNAME", "/old/page"):
            gone = client.get(address, headers={"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "none"})
            assert gone.status_code == 404
            names = {c.split("=", 1)[0] for c in gone.headers.get_list("set-cookie")}
            assert "__Host-citeproof_private" not in names, address
            assert names <= {"__Host-citeproof_csrf"}
        assert _sessions(tmp_path / "missing") == []
    privacy = (ROOT / "docs" / "site" / "pages" / "privacy.md").read_text(encoding="utf-8")
    assert "`__Host-citeproof_csrf`" in privacy and "`__Host-citeproof_private`" in privacy
    assert (
        "| `__Host-citeproof_private` | The checker's pages only (not the About page, the website's pages or a \"page not found\" page) |"
        in privacy
    )
