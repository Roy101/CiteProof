"""The bundle checker: broken links and anchors, resources from other sites, root-relative
URLs and inline code are reported; ordinary outbound hyperlinks are allowed."""

from __future__ import annotations

from types import ModuleType

import pytest

pytestmark = pytest.mark.integration

PAGE = '<!DOCTYPE html><html><head>{head}</head><body><h2 id="top">T</h2>{body}</body></html>'


def _bundle(head: str = "", body: str = "", **extra: bytes) -> dict[str, bytes]:
    files = {
        "index.html": PAGE.format(head=head, body=body).encode(),
        "other.html": PAGE.format(head="", body='<p id="here">x</p>').encode(),
        "assets/a.css": b"body{}",
        "docs/sub/page.html": PAGE.format(head="", body='<a href="../../index.html#top">up</a>').encode(),
    }
    files.update({k.replace("__", "/"): v for k, v in extra.items()})
    return files


def test_clean_bundle(site: ModuleType) -> None:
    body = (
        '<a href="other.html#here">a</a><a href="#top">b</a><a href="https://example.org/x">c</a>'
        '<a href="mailto:a@example.org">d</a><a href="docs/sub/page.html">e</a><a href="docs/sub/">f</a>'
    )
    files = _bundle(head='<link rel="stylesheet" href="assets/a.css">', body=body)
    files["docs/sub/index.html"] = PAGE.format(head="", body="").encode()
    assert site.check_bundle(files) == []


@pytest.mark.parametrize(
    ("head", "body", "message"),
    [
        ("", '<a href="missing.html">x</a>', "missing file"),
        ("", '<a href="other.html#nowhere">x</a>', "missing anchor"),
        ("", '<a href="#nowhere">x</a>', "missing anchor"),
        ("", '<a href="/other.html">x</a>', "root-relative"),
        ("", '<a href="../outside.html">x</a>', "outside the bundle"),
        ('<script src="https://cdn.example.com/x.js"></script>', "", "another site"),
        ('<link rel="stylesheet" href="https://fonts.example.com/css">', "", "another site"),
        ('<link rel="icon" href="//cdn.example.com/i.png">', "", "another site"),
        ("", '<img src="https://example.org/i.png" alt="">', "another site"),
        ("", '<img srcset="a.png 1x, https://example.org/b.png 2x" alt="">', "another site"),
        ("", '<iframe src="https://example.org/"></iframe>', "another site"),
        ("<script>alert(1)</script>", "", "inline script"),
        ("", '<p style="color:red">x</p>', "style attribute"),
        ("", '<a href="javascript:alert(1)">x</a>', "javascript"),
        ("", '<a href="ftp://example.org/x">x</a>', "unsupported URL scheme"),
        ('<meta http-equiv="refresh" content="0; url=https://example.org/">', "", "another site"),
        ("<style>body{background:url(https://example.org/bg.png)}</style>", "", "another site"),
    ],
)
def test_problems_are_reported(site: ModuleType, head: str, body: str, message: str) -> None:
    problems = site.check_bundle(_bundle(head=head, body=body))
    assert any(message in p for p in problems), problems
    assert all(p.startswith("index.html:") for p in problems), problems


@pytest.mark.parametrize(
    ("css", "message"),
    [
        (b"@import 'https://fonts.example.com/x.css';", "another site"),
        (b"body{background:url('https://example.org/x.png')}", "another site"),
        (b"body{background:url(/abs.png)}", "root-relative"),
        (b"body{background:url(missing.png)}", "missing file"),
    ],
)
def test_stylesheet_problems(site: ModuleType, css: bytes, message: str) -> None:
    files = _bundle()
    files["assets/a.css"] = css
    problems = site.check_bundle(files)
    assert any(message in p and p.startswith("assets/a.css") for p in problems), problems


def test_stylesheet_data_and_relative_urls_are_fine(site: ModuleType) -> None:
    files = _bundle()
    files["assets/i.svg"] = b"<svg/>"
    files["assets/a.css"] = b"a{background:url(i.svg)} b{background:url('data:image/png;base64,AA==')}"
    assert site.check_bundle(files) == []


def test_foreign_pages_get_link_checks_only(site: ModuleType) -> None:
    files = _bundle()
    files["browser/index.html"] = b'<html><body><p style="x">a</p><script>start()</script></body></html>'
    assert site.check_bundle(files) == []
    files["browser/index.html"] = (
        b'<html><head><script src="https://cdn.example.com/p.js"></script></head></html>'
    )
    assert any("another site" in p for p in site.check_bundle(files))


def test_skipped_prefixes_are_targets_only(site: ModuleType) -> None:
    files = _bundle(body='<a href="vendor/x.html">v</a>')
    files["vendor/x.html"] = b'<script src="https://cdn.example.com/p.js"></script>'
    assert site.check_bundle(files, skip_prefixes=("vendor/",)) == []


def test_directory_links_resolve_to_their_index_page(site: ModuleType) -> None:
    home = b'<html><head><title>t</title></head><body><a href="./">home</a> <a href="browser/">b</a></body></html>'
    up = b'<html><head><title>t</title></head><body><a href="../">up</a></body></html>'
    files = {"index.html": home, "faq.html": home, "browser/index.html": up}
    assert site.check_bundle(files) == []
    assert site.check_bundle({"faq.html": home}) != []  # no index.html, no browser/index.html
