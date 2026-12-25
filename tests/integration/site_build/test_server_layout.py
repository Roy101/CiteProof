"""The website in its server layout (served by ``citeproof serve --site-dir`` beside the checker)
and the redirect layout of the former address.

The server layout must keep every page at the address it has on a static host, leave out
what the server answers itself (home page, page for a missing address, host files, the paste
hand-off), describe itself in ``site.json`` with the same policies its pages carry, never
count visits, and point search engines at citeproof.usask.ca. The redirect layout must give
every former address a page or a text that names its new address.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = pytest.mark.integration

ORIGIN = "https://citeproof.usask.ca"
BROWSER_CSP = (
    "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; worker-src 'self'; "
    "style-src 'self' 'unsafe-inline'; connect-src 'self' https://api.crossref.org; "
    "object-src 'none'; base-uri 'none'; form-action 'none'"
)


def _browser(folder: Path) -> Path:
    (folder / "index.html").write_text(
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        f'<meta http-equiv="Content-Security-Policy" content="{BROWSER_CSP}">'
        '<title>Browser</title><meta name="description" content="Check in the browser.">'
        '<script type="module" src="app.js"></script></head><body><a href="../">Home</a> '
        '<a href="../faq.html">FAQ</a> <a href="../index.html">Home</a></body></html>\n',
        encoding="utf-8",
    )
    (folder / "app.js").write_text("export const ready = true;\n", encoding="utf-8")
    (folder / "worker.js").write_text("self.onmessage = () => {};\n", encoding="utf-8")
    return folder


@pytest.fixture(scope="module")
def server_settings(site: ModuleType, tmp_path_factory: pytest.TempPathFactory) -> object:
    browser = _browser(tmp_path_factory.mktemp("browser"))
    return site.resolve_settings(
        domain=None,
        repository="https://github.com/Example-Owner/CiteProof",
        browser=str(browser),
        environ={},
        layout=site.LAYOUT_SERVER,
    )


@pytest.fixture(scope="module")
def server_bundle(site: ModuleType, server_settings: object) -> dict[str, bytes]:
    return dict(site.bundle_files(server_settings))


def _pages(bundle: dict[str, bytes]) -> dict[str, str]:
    return {k: v.decode("utf-8") for k, v in bundle.items() if k.endswith(".html")}


def test_server_build_keeps_every_page_but_the_ones_the_server_answers(
    site: ModuleType, server_bundle: dict[str, bytes]
) -> None:
    for page in site.PAGES:
        if page.file == "index.html":
            assert "index.html" not in server_bundle and "index.html.md" not in server_bundle
        else:
            assert page.file in server_bundle and f"{page.file}.md" in server_bundle, page.file
    for absent in ("404.html", "CNAME", ".nojekyll", ".htaccess", site.HANDOFF_SCRIPT, site.COUNT_SCRIPT):
        assert absent not in server_bundle, absent
    assert "browser/index.html" in server_bundle and "browser/worker.js" in server_bundle
    # the links of the pages resolve, the server's own pages counted as targets
    assert site.check_bundle(server_bundle) == []
    # without them (no site.json: not recognised as a server build), "./" points nowhere
    bare = {k: v for k, v in server_bundle.items() if k != "site.json"}
    assert any("./" in problem for problem in site.check_bundle(bare, own_origin=ORIGIN))


def test_no_address_of_the_server_build_is_an_address_of_the_checker(
    server_bundle: dict[str, bytes], tmp_path: Path
) -> None:
    """The server answers the website's files before its own routes; a file at an address of
    the checker would be left out at start-up, so the build must have none."""
    from starlette.routing import Match

    from citeproof.api.app import ApiSettings, create_app

    app = create_app(ApiSettings(workspace=tmp_path / "workspace", private_sessions=True))
    for name in server_bundle:
        scope = {"type": "http", "path": "/" + name, "root_path": "", "method": "GET"}
        taken = [r for r in app.router.routes if r.matches(scope)[0] is not Match.NONE]
        assert taken == [], name


def test_the_browser_edition_policy_allows_no_inline_or_eval_script(
    site: ModuleType, server_bundle: dict[str, bytes]
) -> None:
    """The browser edition shares the checker's origin (and its cookies) on the server: its
    policy may allow WebAssembly, never inline scripts or eval."""
    policy = site.browser_policy(server_bundle)
    (script,) = [d.strip() for d in policy.split(";") if d.strip().startswith("script-src ")]
    assert "'wasm-unsafe-eval'" in script
    assert "'unsafe-inline'" not in script and "'unsafe-eval'" not in script
    assert "default-src 'self'" in policy and "object-src 'none'" in policy


def test_site_json_carries_the_policies_the_pages_carry(
    site: ModuleType, server_bundle: dict[str, bytes]
) -> None:
    data = json.loads(server_bundle["site.json"])
    assert data["format"] == 1 and data["origin"] == ORIGIN
    for name, page in _pages(server_bundle).items():
        (meta,) = re.findall(r'<meta http-equiv="Content-Security-Policy" content="([^"]*)">', page)
        expected = data["browser_csp"] if name.startswith("browser/") else data["page_csp"]
        assert meta.replace("&#39;", "'") == expected, name
    assert "script-src" not in data["page_csp"]  # the documentation pages run no script
    assert data["browser_csp"] == BROWSER_CSP
    graph = data["home_json_ld"]["@graph"]
    assert {node["@type"] for node in graph} >= {"WebSite", "SoftwareApplication", "Person"}
    assert all(node["@id"].startswith(f"{ORIGIN}/#") for node in graph)


def test_canonical_addresses_are_on_the_new_home(server_bundle: dict[str, bytes]) -> None:
    for name, page in _pages(server_bundle).items():
        (canonical,) = re.findall(r'<link rel="canonical" href="([^"]*)">', page)
        expected = f"{ORIGIN}/browser/" if name == "browser/index.html" else f"{ORIGIN}/{name}"
        assert canonical == expected, name
        assert f'<meta property="og:url" content="{expected}">' in page, name
        for block in re.findall(r'<script type="application/ld\+json">(.*?)</script>', page, re.S):
            for node_id in re.findall(r'"@id":"([^"]+)"', block):
                assert node_id.startswith(f"{ORIGIN}/"), (name, node_id)
    # no address of the former site anywhere (the deployment page names it as plain text);
    # the author's own site only in the closing line and his structured data
    for name, data in server_bundle.items():
        text = data.decode("utf-8", "replace")
        assert "://citeproof.palashroy.me" not in text, name
        rest = text.replace("https://palashroy.me", "").replace("<code>citeproof.palashroy.me</code>", "")
        rest = rest.replace("`citeproof.palashroy.me`", "")
        assert "palashroy.me" not in rest, name


def test_server_sitemap_and_robots(site: ModuleType, server_bundle: dict[str, bytes]) -> None:
    locs = re.findall(r"<loc>([^<]+)</loc>", server_bundle["sitemap.xml"].decode())
    expected = [f"{ORIGIN}/", f"{ORIGIN}/about"]
    expected += [f"{ORIGIN}/{p.file}" for p in site.PAGES if p.file != "index.html"]
    expected.append(f"{ORIGIN}/browser/")
    assert locs == expected
    for private in ("/api/", "/projects/", "/runs/", "/evidence/", "/queue/", "/workspace/", "/snapshots"):
        assert not any(private in loc for loc in locs), private
    robots = server_bundle["robots.txt"].decode()
    assert re.findall(r"^User-agent: (\S+)$", robots, re.M) == ["*"]
    assert re.findall(r"^Disallow: (\S+)$", robots, re.M) == list(site.SERVER_DISALLOW)
    assert "Disallow: /rules" not in robots  # it would hide /rules.html
    assert robots.rstrip().endswith(f"Sitemap: {ORIGIN}/sitemap.xml")


def test_server_build_says_what_the_server_does(server_bundle: dict[str, bytes]) -> None:
    pages = _pages(server_bundle)
    privacy = pages["privacy.html"]
    # the cookies the checker sets, by name, and that the website's pages set none
    assert (
        "<code>__Host-citeproof_csrf</code>" in privacy and "<code>__Host-citeproof_private</code>" in privacy
    )
    assert "set no cookies" in privacy
    assert "there is no CiteProof server" not in privacy
    assert "box on the home page" not in privacy  # no paste hand-off on the server
    # every page's header leads to the checker
    for name, page in pages.items():
        if not name.startswith("browser/"):
            assert '<a class="button primary small" href="./">Check references</a>' in page, name
            assert "This website counts nothing and sets no cookies." not in page, name
    assert (
        "when this release of CiteProof was built" in pages["usage.html"]
        or "No numbers" in pages["usage.html"]
    )


def test_server_build_refuses_counting_and_verification(site: ModuleType) -> None:
    for kwargs in (
        {"goatcounter": "citeproof"},
        {"google_verification": "abcdefgh1234"},
        {"bing_verification": "abcdefgh1234"},
    ):
        with pytest.raises(site.SiteError):
            site.resolve_settings(
                domain=None, repository=None, browser=None, environ={}, layout=site.LAYOUT_SERVER, **kwargs
            )
    with pytest.raises(site.SiteError):
        site.resolve_settings(
            domain=None, repository=None, browser=None, environ={"GOATCOUNTER_CODE": "x1"}, layout="server"
        )
    with pytest.raises(site.SiteError):
        site.resolve_settings(domain="none", repository=None, browser=None, environ={}, layout="server")


def test_the_static_layout_is_unchanged_by_default(
    site: ModuleType, default_bundle: dict[str, bytes]
) -> None:
    assert site.Settings().layout == site.LAYOUT_STATIC
    assert (
        "index.html" in default_bundle and "404.html" in default_bundle and "site.json" not in default_bundle
    )


# ----------------------------------------------------------------------------- redirect layout
@pytest.fixture(scope="module")
def redirect_bundle(site: ModuleType) -> dict[str, bytes]:
    settings = site.resolve_settings(
        domain=None,
        repository=None,
        browser=None,
        environ={"SITE_GOOGLE_VERIFICATION": "googlecode123"},
        layout=site.LAYOUT_REDIRECT,
    )
    assert settings.domain == site.OLD_DOMAIN == "citeproof.palashroy.me"
    return dict(site.bundle_files(settings))


def _refresh(page: str) -> str:
    (target,) = re.findall(r'<meta http-equiv="refresh" content="0; url=([^"]+)">', page)
    return target


def test_every_former_page_sends_the_visitor_to_the_same_page(
    site: ModuleType, redirect_bundle: dict[str, bytes], full_bundle: dict[str, bytes]
) -> None:
    former = [
        name
        for name in full_bundle
        if name.endswith(".html") and (not name.startswith("browser/") or name == "browser/index.html")
    ]
    for name in former:
        if name == "404.html":
            continue
        page = redirect_bundle[name].decode()
        target = f"{ORIGIN}/" if name == "index.html" else f"{ORIGIN}/{name}"
        if name == "browser/index.html":
            target = f"{ORIGIN}/browser/"
        assert _refresh(page) == target, name
        assert f'<link rel="canonical" href="{target}">' in page, name
        assert f'<a href="{target}">' in page, name
        assert "noindex" not in page, name
        assert "<script" not in page and "stylesheet" not in page, name
    # the plain-text files name their new address
    for name in full_bundle:
        if name.endswith(".html.md") or name in {"llms.txt", "llms-full.txt", "humans.txt"}:
            text = redirect_bundle[name].decode()
            assert text.startswith("CiteProof has moved.") and site.REDIRECT_ORIGIN in text, name
    assert redirect_bundle["index.html.md"].decode().rstrip().endswith(f"{ORIGIN}/")
    assert redirect_bundle["CNAME"].decode().strip() == "citeproof.palashroy.me"
    assert site.check_bundle(redirect_bundle, redirect_origin=site.REDIRECT_ORIGIN) == []


def test_the_former_missing_page_and_verification(redirect_bundle: dict[str, bytes]) -> None:
    missing = redirect_bundle["404.html"].decode()
    assert _refresh(missing) == f"{ORIGIN}/"
    assert 'rel="canonical"' not in missing
    home = redirect_bundle["index.html"].decode()
    assert '<meta name="google-site-verification" content="googlecode123">' in home
    assert "google-site-verification" not in redirect_bundle["faq.html"].decode()
    robots = redirect_bundle["robots.txt"].decode()
    assert "Disallow" not in robots and "Sitemap: https://citeproof.palashroy.me/sitemap.xml" in robots
    locs = re.findall(r"<loc>([^<]+)</loc>", redirect_bundle["sitemap.xml"].decode())
    assert locs[0] == "https://citeproof.palashroy.me/" and "https://citeproof.palashroy.me/browser/" in locs


# ----------------------------------------------------------------------------- live parts
#: The live parts a counting server fills in, and the fallback each one wraps in the build.
_MARKER = re.compile(r"<!--citeproof:([a-z][a-z0-9-]*)-->(.*?)<!--/citeproof:\1-->", re.S)
_ANY_MARKER = re.compile(r"<!--/?citeproof:")
PRIVACY_FALLBACK = "<p>The server logs no visitor's address and no request, and it counts no visits.</p>"
LIVE_PARTS = {"counting-privacy", "counting-note", "usage-online"}


def test_the_server_build_marks_the_counting_section(server_bundle: dict[str, bytes]) -> None:
    pages = _pages(server_bundle)
    parts = dict(_MARKER.findall(pages["privacy.html"]))
    # the privacy section, and the footer note every page of the server build carries
    assert parts == {"counting-privacy": PRIVACY_FALLBACK, "counting-note": "This server counts nothing."}
    assert 'id="counting-on-this-website"' in pages["privacy.html"]
    for name, page in pages.items():
        found = _MARKER.findall(page)
        # every marker is a whole pair, of a part the server knows
        assert len(_ANY_MARKER.findall(page)) == 2 * len(found), name
        assert {n for n, _ in found} <= LIVE_PARTS, name
        if name.startswith("browser/"):
            assert not found, name  # the browser edition is never changed by the server
    # all three parts are placed: the Usage page's numbers, the footer note, the privacy section
    placed = {n for page in pages.values() for n, _ in _MARKER.findall(page)}
    assert placed == LIVE_PARTS
    assert {n for n, _ in _MARKER.findall(pages["usage.html"])} >= {"usage-online", "counting-note"}
    # the counting script and the counting service are absent from every page
    assert not any("goatcounter.com/count" in page for page in pages.values())


def test_the_other_layouts_have_no_live_parts(
    default_bundle: dict[str, bytes], redirect_bundle: dict[str, bytes]
) -> None:
    for bundle in (default_bundle, redirect_bundle):
        for name, data in bundle.items():
            if name.endswith((".html", ".md", ".txt")):
                assert not _ANY_MARKER.search(data.decode("utf-8", "replace")), name


def test_the_markdown_copies_never_state_a_fallback(
    site: ModuleType, server_bundle: dict[str, bytes]
) -> None:
    """A Markdown copy is a file: it cannot say what the running server does, so in place of a
    live part it points to the page the server answers."""
    copy = server_bundle["privacy.html.md"].decode("utf-8")
    full = server_bundle["llms-full.txt"].decode("utf-8")
    for text in (copy, full):
        assert "counts no visits" not in text
        assert not _ANY_MARKER.search(text)
    sentence = (
        "This part of the page is filled in by the server when it answers the page: see "
        "[what this server counts](https://citeproof.usask.ca/privacy.html#counting-on-this-website)."
    )
    assert sentence in copy and sentence in full
    # a page without live parts is copied as before
    page = '<main id="main" tabindex="-1"><p>One.</p><!--citeproof:x-->two<!--/citeproof:x--></main>'
    assert "two" not in site.page_markdown(page, "a.html", None)
    assert site.page_markdown('<main id="main" tabindex="-1"><p>One.</p></main>', "a.html", None) == "One.\n"


def test_the_build_the_server_and_the_tests_name_the_same_live_parts(site: ModuleType) -> None:
    """Every live part the build places has a fragment on a counting server, and no other."""
    from citeproof.api.app import USAGE_FRAGMENTS

    assert set(site.LIVE_PARTS) == LIVE_PARTS == set(USAGE_FRAGMENTS)


def test_a_live_part_inside_a_sentence_becomes_a_sentence_in_the_markdown_copy(
    server_bundle: dict[str, bytes],
) -> None:
    faq = server_bundle["faq.html.md"].decode("utf-8")
    assert "This server counts nothing." not in faq
    assert (
        "See [what this server counts](https://citeproof.usask.ca/privacy.html#counting-on-this-website)."
        in faq
    )
    # the block sentence is for whole blocks only
    assert "This part of the page is filled in by the server" not in faq


def test_the_structured_data_of_the_faq_never_states_a_fallback(server_bundle: dict[str, bytes]) -> None:
    """The FAQ's answers in its JSON-LD are not rewritten by a counting server either."""
    faq = server_bundle["faq.html"].decode("utf-8")
    data = faq.split('<script type="application/ld+json">', 1)[1].split("</script>", 1)[0]
    assert '"@type":"FAQPage"' in data.replace(" ", "")
    assert "counts nothing" not in data and "citeproof:" not in data
    assert "See what this server counts." in data
