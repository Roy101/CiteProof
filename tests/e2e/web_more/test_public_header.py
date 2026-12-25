"""On a server that serves the website, the checker's pages carry the website's bar: the same
labels in the same order as a page of a real server build, the checker as the bar's button,
and the app's own pages (rules, snapshots) in the footer. On a local server the app keeps its
own bar. The home page's "Used" row and the About page's "Counted by this server" row appear
only with the server's public summary of its counts."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from citeproof import branding
from tests.e2e.web_more.test_site_serving import served
from tests.integration.site_build.conftest import load_build_site

pytestmark = pytest.mark.e2e

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="module")
def server_site(tmp_path_factory: pytest.TempPathFactory) -> Path:
    pytest.importorskip("markdown_it")
    site = load_build_site()
    settings = site.resolve_settings(
        domain=None, repository=branding.REPOSITORY_URL, browser=None, environ={}, layout=site.LAYOUT_SERVER
    )
    out = tmp_path_factory.mktemp("site")
    site.build(settings, out)
    return out


def _bar(text: str, label: str) -> list[str]:
    nav = text.split(f'<nav class="topnav" aria-label="{label}">', 1)[1].split("</nav>", 1)[0]
    return re.findall(r">([^<>]+)</a>", nav)


def _header(text: str) -> str:
    return text.split('<header class="site-header">', 1)[1].split("</header>", 1)[0]


def test_the_checker_and_the_website_show_the_same_bar(tmp_path: Path, server_site: Path) -> None:
    with served(tmp_path, site_dir=server_site) as client:
        website = client.get("/faq.html").text
        expected = [label for label, _ in branding.SERVER_BAR]
        assert _bar(website, "Site") == expected
        for path in ("/", "/about", "/rules"):
            text = client.get(path).text
            assert _bar(text, "Site") == expected, path
            header = _header(text)
            assert f'href="/">{branding.CHECK_BUTTON}</a>' in header, path
            assert f'<a class="repo-link" href="{branding.REPOSITORY_URL}">Source code</a>' in header, path
            assert "Projects" not in header and "Snapshots" not in header, path
        about = client.get("/about").text
        assert '<li><a href="/about" aria-current="page">About</a></li>' in about
        footer = client.get("/").text.split('<footer class="site-footer">', 1)[1]
        assert '<li><a href="/rules">Rules on this server</a></li>' in footer
        assert '<li><a href="/snapshots">Snapshots</a></li>' in footer
        # the private session explains itself and links to what the server keeps
        session = re.search(
            r'<a class="muted account-label session-link" href="/about#privacy" title="([^"]+)">',
            client.get("/").text,
        )
        assert session is not None
        assert session.group(1) == (
            "Your checks are visible only to this browser. Your checks are deleted about 2 hours after your last visit."
        )


def test_a_local_server_keeps_the_app_bar(tmp_path: Path) -> None:
    from tests.e2e.web_core.helpers import web_world

    with web_world(tmp_path) as world:
        text = world.client.get("/").text
        labels = _bar(text, "Site")
        assert labels[0] == "Checks" and "Rules" in labels and "Snapshots" in labels
        assert branding.CHECK_BUTTON not in _header(text)
        # the heading of the page stays the form's own
        assert re.findall(r"<h1[^>]*>(.*?)</h1>", text) == ["New check"]


def _summary(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(
        (ROOT / "tests" / "fixtures" / "usage" / f"{name}.json").read_text("utf-8")
    )
    return data


@pytest.mark.parametrize(
    ("name", "shown"),
    [("public_summary", True), ("public_summary_unavailable", True), ("public_summary_off", False)],
)
def test_the_about_page_says_what_this_server_counts(
    tmp_path: Path, server_site: Path, name: str, shown: bool
) -> None:
    summary = _summary(name)
    with served(tmp_path, site_dir=server_site) as client:
        # what a server started with --usage-dir holds (api/app.py): a counter and the cached
        # public summary, which the pages read through citeproof.web.site_files.usage_of
        client.app.state.usage = object()  # type: ignore[attr-defined]
        client.app.state.usage_summary = lambda: summary  # type: ignore[attr-defined]
        text = client.get("/about").text
    assert "<dt>Sent by the program</dt><dd>Nothing. CiteProof sends no telemetry" in text
    row = "<dt>Counted by this server</dt><dd>Daily totals of visits and checks, without cookies and without keeping any address."
    assert (row in text) is shown
    if shown:
        assert 'href="/usage.html">Usage numbers</a>' in text
        assert 'href="/privacy.html#counting-on-this-website">How</a>' in text


def test_the_about_page_counts_nothing_without_a_summary(tmp_path: Path, server_site: Path) -> None:
    with served(tmp_path, site_dir=server_site) as client:
        text = client.get("/about").text
    assert "Counted by this server" not in text and "<dt>Sent by the program</dt>" in text
    assert '<section class="section" id="cite"' in text and "@software{roy_citeproof_" in text


def test_every_html_answer_has_a_canonical_address_or_is_not_indexed(
    tmp_path: Path, server_site: Path
) -> None:
    pages = sorted(p.name for p in server_site.glob("*.html"))
    assert "faq.html" in pages and "rules.html" in pages
    with served(tmp_path, site_dir=server_site) as client:
        for path in ["/", "/about", "/rules", "/snapshots", "/no-such-page", *(f"/{p}" for p in pages)]:
            response = client.get(path)
            if "text/html" not in response.headers.get("content-type", ""):
                continue
            head = response.text.split("</head>", 1)[0]
            canonical = '<link rel="canonical"' in head
            noindex = (
                response.headers.get("x-robots-tag") == "noindex"
                or '<meta name="robots" content="noindex">' in head
            )
            assert canonical or noindex, path
        # one signal: the rule catalogue of the server is not indexed, with no canonical
        for path in ("/rules", "/rules/CP-CONS-001"):
            answer = client.get(path)
            assert answer.headers.get("x-robots-tag") == "noindex", path
            assert '<link rel="canonical"' not in answer.text.split("</head>", 1)[0], path


def test_the_checker_pages_carry_the_website_footer(tmp_path: Path, server_site: Path) -> None:
    """The footer of the checker's pages lists the website's guides and project pages, in the
    website's order, and names the server's catalogue apart from the public rule reference."""
    import re

    from citeproof.branding import SITE_FOOTER

    with served(tmp_path, site_dir=server_site) as client:
        home = client.get("/").text
        site_page = client.get("/faq.html").text
        about = client.get("/about").text
        copy = client.get("/about.md")
    assert '<link rel="alternate" type="text/markdown" href="/about.md">' in about.split("</head>", 1)[0]
    assert copy.status_code == 200 and copy.text.startswith("# About CiteProof")
    app_nav = home.split('aria-label="Guides and project pages"', 1)[1].split("</nav>", 1)[0]
    site_nav = site_page.split('aria-label="Guides and project pages"', 1)[1].split("</nav>", 1)[0]
    pairs = re.findall(r'<a href="/?([^"]+)"[^>]*>([^<]+)</a>', app_nav)
    assert [(label, page) for page, label in pairs] == list(SITE_FOOTER)
    assert re.findall(r">([^<]+)</a>", app_nav) == re.findall(r">([^<]+)</a>", site_nav)
    footer = home.split("<footer", 1)[1]
    assert '<a href="/rules">Rules on this server</a>' in footer
    assert '<a href="/rules">Rules</a>' not in footer
    assert "This server counts nothing." in footer
