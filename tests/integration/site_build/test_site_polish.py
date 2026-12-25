"""Details of the website build that a visitor, a search engine or the build itself depends on:
usage sources are read without following redirects and survive malformed answers, the Usage
page promises only what the build can show, the browser edition has link-preview tags, the
404 page is styled on every origin and at every depth, the FAQ's structured data reads as
sentences, development versions are not shown, and the footers wrap cleanly."""

from __future__ import annotations

import base64
import hashlib
import html
import http.client
import http.server
import json
import re
import socket
import threading
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[3]
DOMAIN = "citeproof.usask.ca"


def _meta(page: str, name: str) -> list[str]:
    pattern = rf'<meta (?:name|property)="{re.escape(name)}" content="([^"]*)">'
    return [html.unescape(v) for v in re.findall(pattern, page)]


def _text(data: bytes) -> str:
    text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", data.decode("utf-8"))))
    return re.sub(r" ([,.:;)])", r"\1", text)


# ----------------------------------------------------------------------------- local servers
class _Recorder(http.server.BaseHTTPRequestHandler):
    """Answers every GET with the configured status and ``Location``; records the headers."""

    status = 200
    location = ""
    seen: list[dict[str, str]]

    def do_GET(self) -> None:
        self.seen.append({k.lower(): v for k, v in self.headers.items()})
        self.send_response(self.status)
        if self.location:
            self.send_header("Location", self.location)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, format: str, *args: Any) -> None:
        pass


def _serve(status: int, location: str = "") -> tuple[http.server.HTTPServer, list[dict[str, str]]]:
    seen: list[dict[str, str]] = []
    handler = type("Handler", (_Recorder,), {"status": status, "location": location, "seen": seen})
    server = http.server.HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, seen


@pytest.fixture
def other_host() -> Iterator[tuple[str, list[dict[str, str]]]]:
    server, seen = _serve(200)
    yield f"http://127.0.0.1:{server.server_address[1]}/stolen", seen
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_a_redirect_is_refused_and_the_token_goes_nowhere(
    site: ModuleType, other_host: tuple[str, list[dict[str, str]]], status: int
) -> None:
    target, target_seen = other_host
    server, seen = _serve(status, location=target)
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/api"
        request = urllib.request.Request(url, headers={"Authorization": "Bearer SECRET-TEST"})
        assert site._open(request, timeout=5) == (status, b"")
    finally:
        server.shutdown()
        server.server_close()
    assert seen and seen[0]["authorization"] == "Bearer SECRET-TEST"
    assert target_seen == []  # the redirect was not followed: the token reached no other host


def test_without_a_redirect_the_body_is_read(site: ModuleType) -> None:
    server, _ = _serve(200)
    try:
        request = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}/")
        assert site._open(request, timeout=5) == (200, b"{}")
    finally:
        server.shutdown()
        server.server_close()


def _raw_server(answer: bytes) -> tuple[socket.socket, threading.Thread]:
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)

    def run() -> None:
        conn, _ = listener.accept()
        with conn:
            conn.recv(65536)
            conn.sendall(answer)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return listener, thread


@pytest.mark.parametrize(
    "answer",
    [
        b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nzz\r\n",  # IncompleteRead
        b"HTTP/1.1 200 OK\r\nX-Long: " + b"a" * 70000 + b"\r\n\r\n",  # LineTooLong
        b"NOT-HTTP garbage\r\n\r\n",  # BadStatusLine
    ],
)
def test_a_malformed_answer_becomes_status_zero(site: ModuleType, answer: bytes) -> None:
    listener, thread = _raw_server(answer)
    try:
        request = urllib.request.Request(f"http://127.0.0.1:{listener.getsockname()[1]}/")
        assert site._open(request, timeout=5) == (0, b"")
    finally:
        thread.join(5)
        listener.close()


def test_errors_of_http_client_are_caught(site: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    class Response:
        status = 200

        def __enter__(self) -> Response:
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def read(self, limit: int) -> bytes:
            raise http.client.IncompleteRead(b"par", 10)

    class Opener:
        def open(self, request: object, timeout: float) -> Response:
            return Response()

    monkeypatch.setattr(site.urllib.request, "build_opener", lambda *handlers: Opener())
    assert site.urllib_get("https://example.org/", {"Authorization": "Bearer X"}) == (0, b"")
    assert issubclass(http.client.IncompleteRead, http.client.HTTPException)


def test_urllib_get_installs_the_redirect_refusal(site: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    used: list[tuple[object, ...]] = []

    class Opener:
        def open(self, request: object, timeout: float) -> object:
            raise site.urllib.error.URLError("offline")

    def build_opener(*handlers: object) -> Opener:
        used.append(handlers)
        return Opener()

    monkeypatch.setattr(site.urllib.request, "build_opener", build_opener)
    assert site.urllib_get("https://example.org/", {}) == (0, b"")
    assert used == [(site._NoRedirect,)]


# ----------------------------------------------------------------------------- Usage page
def test_usage_page_promises_only_what_the_build_shows(site: ModuleType) -> None:
    off = site.bundle_files(site.Settings(domain=DOMAIN))["usage.html"].decode()
    on = site.bundle_files(site.Settings(domain=DOMAIN, goatcounter="citeproof-test"))["usage.html"].decode()
    (off_desc,) = _meta(off, "description")
    (on_desc,) = _meta(on, "description")
    for word in ("visit", "countr", "finished checks", "browser edition"):
        assert word not in off_desc.lower(), word
    assert "GitHub stars" in off_desc and "PyPI" in off_desc
    assert "visits" in on_desc and "visitors" not in on_desc and "finished checks" in on_desc
    off_title = re.findall(r"<title>([^<]*)</title>", off)[0]
    on_title = re.findall(r"<title>([^<]*)</title>", on)[0]
    assert "visit" not in off_title.lower() and "check" not in off_title.lower()
    assert "visits" in on_title and "visitors" not in on_title
    assert _meta(off, "og:description") == [off_desc] and _meta(on, "og:description") == [on_desc]


def test_titles_and_descriptions_fit_a_search_result(site: ModuleType) -> None:
    for page in (*site.PAGES, site.NOT_FOUND, site.USAGE_WITHOUT_COUNTING):
        assert len(page.title) <= 60, page.title
        assert len(page.description) <= 155, page.file
    browser = (ROOT / "site" / "browser" / "index.html").read_text(encoding="utf-8")
    (title,) = re.findall(r"<title>([^<]*)</title>", browser)
    (desc,) = _meta(browser, "description")
    assert len(html.unescape(title)) <= 60 and "CiteProof" in title and "browser" in title
    assert len(desc) <= 155 and "BibTeX" in desc


# ----------------------------------------------------------------------------- browser edition
def _browser_dir(tmp: Path) -> Path:
    folder = tmp / "browser"
    folder.mkdir()
    page = (ROOT / "site" / "browser" / "index.html").read_bytes()
    for rel in (
        "app.js",
        "browser.css",
        "css/citeproof.css",
        "css/fonts.css",
        "css/app.css",
        "NOTICE.txt",
        "favicon.svg",
    ):
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_text("/* stub */\n", encoding="utf-8")
    (folder / "index.html").write_bytes(page)
    manifest = {"files": {"index.html": hashlib.sha256(page).hexdigest()}}
    (folder / "bundle.json").write_text(json.dumps(manifest) + "\n", encoding="utf-8")
    return folder


def test_browser_edition_has_link_preview_tags_with_a_domain(site: ModuleType, tmp_path: Path) -> None:
    browser = _browser_dir(tmp_path)
    for goatcounter in (None, "citeproof-test"):
        settings = site.Settings(domain=DOMAIN, browser_dir=browser, goatcounter=goatcounter)
        files = site.bundle_files(settings)
        assert site.check_bundle(files) == []
        page = files["browser/index.html"].decode()
        head = page.split("</head>")[0]
        (title,) = re.findall(r"<title>([^<]*)</title>", head)
        (desc,) = _meta(head, "description")
        assert re.findall(r'<link rel="canonical" href="([^"]+)">', head) == [f"https://{DOMAIN}/browser/"]
        assert _meta(head, "og:url") == [f"https://{DOMAIN}/browser/"]
        assert _meta(head, "og:title") == [html.unescape(title)] == _meta(head, "twitter:title")
        assert _meta(head, "og:description") == [desc] == _meta(head, "twitter:description")
        assert _meta(head, "og:image") == [f"https://{DOMAIN}/assets/social-preview.png"]
        assert _meta(head, "twitter:card") == ["summary_large_image"]
        assert '<link rel="icon" href="favicon.svg" type="image/svg+xml">' in head
        manifest = json.loads(files["browser/bundle.json"])
        assert manifest["files"]["index.html"] == hashlib.sha256(files["browser/index.html"]).hexdigest()
        assert f"<loc>https://{DOMAIN}/browser/</loc>" in files["sitemap.xml"].decode()


def test_browser_edition_unchanged_without_a_domain(site: ModuleType, tmp_path: Path) -> None:
    browser = _browser_dir(tmp_path)
    files = site.bundle_files(site.Settings(browser_dir=browser))
    assert files["browser/index.html"] == (browser / "index.html").read_bytes()


def test_browser_metadata_needs_a_head(site: ModuleType) -> None:
    files = {"browser/index.html": b"<html><body>no head</body></html>"}
    with pytest.raises(site.SiteError, match="title"):
        site.add_browser_metadata(files, site.Settings(domain=DOMAIN))


def test_browser_edition_ships_its_icon_and_links_home() -> None:
    folder = ROOT / "site" / "browser"
    assert (folder / "favicon.svg").read_bytes() == (
        ROOT / "docs" / "site" / "assets" / "favicon.svg"
    ).read_bytes()
    page = (folder / "index.html").read_text(encoding="utf-8")
    assert '<a class="product" href="../">CiteProof</a>' in page


def test_browser_footer_has_no_dangling_separators() -> None:
    css = (ROOT / "site" / "browser" / "browser.css").read_text(encoding="utf-8")
    rule = re.search(r"\n\.site-footer \.sep \{([^}]*)\}", css)
    assert rule is not None and "display: none" in rule.group(1)
    narrow = css[css.rindex("@media (max-width: 720px)") :]
    assert "flex-direction: column" in narrow


def test_docs_footer_lines_up_with_the_page_column() -> None:
    css = (ROOT / "docs" / "site" / "assets" / "site.css").read_text(encoding="utf-8")
    assert re.search(r"\.site-footer p \{[^}]*max-width: 880px", css)
    # the bar, the page and the footer keep the app's gutter on every width (16px on a phone,
    # set by citeproof.css), so their left edges line up
    frame = re.search(r"\n\.site-header,\n\.site-footer \{([^}]*)\}", css)
    assert frame is not None
    assert "padding-left: calc(max(0px, (100% - 1920px) / 2) + var(--gutter))" in frame.group(1)
    assert re.search(r"\n\.layout \{[^}]*max-width: 1920px;[^}]*padding: 0 var\(--gutter\);", css)
    narrow = css[
        css.index("/* ---------------------------------------------------------------- narrow windows") :
    ]
    block = narrow[: narrow.index("\n}\n")]
    # a phone changes only the gutter, never the frame's own padding
    assert not re.search(r"\n  (?:\.site-header|\.site-footer|\.layout)(?:,\n  [^{]+)? \{[^}]*padding", block)


# ----------------------------------------------------------------------------- 404 page
def _style_and_csp(page: str) -> tuple[str, str]:
    style = re.search(r"<style>(.*?)</style>", page, re.S)
    csp = re.search(r'Content-Security-Policy" content="([^"]+)"', page)
    assert style is not None and csp is not None
    return style.group(1), html.unescape(csp.group(1))


@pytest.mark.parametrize(
    ("domain", "repository", "root"),
    [
        (DOMAIN, "https://github.com/Example-Owner/CiteProof", f"https://{DOMAIN}/"),
        (None, "https://github.com/Example-Owner/CiteProof", "https://example-owner.github.io/CiteProof/"),
        (
            None,
            "https://github.com/Example-Owner/example-owner.github.io",
            "https://example-owner.github.io/",
        ),
        (None, None, ""),
    ],
)
def test_404_page_is_styled_everywhere(
    site: ModuleType, domain: str | None, repository: str | None, root: str
) -> None:
    settings = site.Settings(domain=domain, repository=site.parse_repository(repository))
    files = site.bundle_files(settings)
    assert site.check_bundle(files, own_origin=settings.origin) == []
    page = files["404.html"].decode()
    style, csp = _style_and_csp(page)
    digest = base64.b64encode(hashlib.sha256(style.encode()).digest()).decode()
    assert f"style-src 'sha256-{digest}'" in csp
    assert "style-src 'self'" not in csp
    assert 'rel="stylesheet"' not in page  # nothing to load, on any origin
    assert ".site-footer" in style and ".skip-link" in style
    assert f'href="{root or "index.html"}"' in page and f'href="{root}quick-start.html"' in page
    assert _meta(page, "robots") == ["noindex"]
    # every other page keeps its stylesheets as files
    assert '<link rel="stylesheet" href="assets/site.css">' in files["index.html"].decode()


# ----------------------------------------------------------------------------- FAQ structured data
def test_faq_structured_data_reads_tables_as_sentences(site: ModuleType) -> None:
    page = site.bundle_files(site.Settings(domain=DOMAIN))["faq.html"].decode()
    block = re.search(r'<script type="application/ld\+json">(.*?)</script>', page, re.S)
    assert block is not None
    data = next(n for n in json.loads(block.group(1))["@graph"] if n["@type"] == "FAQPage")
    answers = [q["acceptedAnswer"]["text"] for q in data["mainEntity"]]
    # the verdicts by the labels the checker shows (the codes are for JSON and the CLI)
    verdicts = next(a for a in answers if "Verified with corrections" in a)
    assert "Verified: a registry record matches the reference, and nothing differs." in verdicts
    assert "Not checked: no registry could be asked at all (offline, or all unavailable)." in verdicts
    assert "VERIFIED_WITH_CORRECTIONS" not in verdicts and "LIKELY_FABRICATED" not in verdicts
    assert "Verdict What it means" not in verdicts
    assert len(data["mainEntity"]) == len(re.findall(r"<h2\b", page.split("<main", 1)[1]))


def test_faq_parser_rows(site: ModuleType) -> None:
    body = (
        "<h2>Q?</h2><p>Intro.</p><table><thead><tr><th>A</th><th>B</th></tr></thead>"
        "<tbody><tr><td><code>X</code></td><td>first.</td></tr><tr><td>Y</td><td>one</td><td>two</td></tr>"
        "</tbody></table><p>End.</p>"
    )
    assert site.faq_items(body) == (("Q?", "Intro. X: first. Y: one, two. End."),)


# ----------------------------------------------------------------------------- version
@pytest.mark.parametrize(
    ("version", "shown"),
    [
        ("0.1.0.dev0", None),
        ("1.0rc1", None),
        ("1.0.0a2", None),
        ("1.2.0", "1.2.0"),
        ("1.2.0.post1", "1.2.0.post1"),
    ],
)
def test_release_version(site: ModuleType, version: str, shown: str | None) -> None:
    assert site.release_version(version) == shown


def _software(block: bytes) -> dict[str, object]:
    """The SoftwareApplication node of the home page's structured data."""
    return next(n for n in json.loads(block)["@graph"] if n["@type"] == "SoftwareApplication")


def test_development_versions_are_not_shown(site: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(site.citeproof, "__version__", "0.1.0.dev0")
    files = site.bundle_files(site.Settings(domain=DOMAIN))
    for name, data in files.items():
        if name.endswith(".html"):
            assert b"dev0" not in data, name
    assert "CiteProof. Deterministic" in _text(files["index.html"])
    block = re.search(rb'<script type="application/ld\+json">(.*?)</script>', files["index.html"], re.S)
    assert block is not None and "softwareVersion" not in _software(block.group(1))
    monkeypatch.setattr(site.citeproof, "__version__", "1.2.0")
    files = site.bundle_files(site.Settings(domain=DOMAIN))
    assert "CiteProof 1.2.0. Deterministic" in _text(files["index.html"])
    block = re.search(rb'<script type="application/ld\+json">(.*?)</script>', files["index.html"], re.S)
    assert block is not None and _software(block.group(1))["softwareVersion"] == "1.2.0"
    assert "ship with CiteProof 1.2.0" in _text(files["rules.html"])


# ----------------------------------------------------------------------------- wording
def test_usage_data_wording_names_what_sends_nothing(site: ModuleType) -> None:
    files = site.bundle_files(site.Settings(domain=DOMAIN, goatcounter="citeproof-test"))
    claim = "The command line, desktop app, Docker image and REST API never send usage data"
    for name, data in files.items():
        if name.endswith(".html"):
            text = _text(data)
            assert "The program never sends usage data" not in text, name
            assert claim in _text(data.split(b'<footer class="site-footer">', 1)[1]), name
    assert claim in _text(files["index.html"].split(b"<main", 1)[1].split(b"<footer", 1)[0])
    privacy = _text(files["privacy.html"])
    assert (
        "sends the fixed event name check-finished with a fixed title, and nothing about the check" in privacy
    )
    assert "sends one fixed event, check-finished, and nothing else" not in privacy
    assert "records the browser and operating system named in the browser's user-agent string" in privacy
    readme = " ".join((ROOT / "README.md").read_text(encoding="utf-8").split())
    assert (
        "keeps daily totals of visits and checks, without cookies and without keeping any address; "
        "the browser edition is not counted" in readme
    )
    assert "in its browser edition, without cookies" not in readme
    assert "The program never sends usage data" not in readme


def test_guides_show_verdicts_as_the_checker_does(site: ModuleType) -> None:
    """The guides name a verdict by the label and chip the checker shows ("Likely fabricated",
    solid red through data-verdict), not by its enum code."""
    files = site.bundle_files(site.Settings(domain=DOMAIN))
    faq = files["faq.html"].decode()
    assert '<span class="badge tone-error" data-verdict="LIKELY_FABRICATED">Likely fabricated</span>' in faq
    for name in ("faq.html", "fake-references.html", "check-dois.html", "latex-pdf-references.html"):
        main = files[name].decode().split("<main", 1)[1].split("</main>", 1)[0]
        visible = re.sub(r'data-verdict="[A-Z_]+"', "", main)
        visible = re.sub(r"<pre.*?</pre>", "", visible, flags=re.S)
        for code in (
            "LIKELY_FABRICATED",
            "ID_POINTS_ELSEWHERE",
            "UNVERIFIED",
            "UNRESOLVED",
            "HYBRID_SUSPECTED",
        ):
            assert code not in visible, (name, code)
