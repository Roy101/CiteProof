"""The live parts of the website's pages (``Site.with_fragments``): filled in from memory with
an ``ETag`` of the answered bytes, the fallback kept when a part fails, the browser edition
never changed, and the website unchanged without fragments."""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

import pytest
from starlette.requests import Request

from citeproof.web.site_files import MARKER_RE, Site, load_site, render_fragment

PAGE_CSP = "default-src 'none'; style-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'"
BROWSER_CSP = "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; worker-src 'self'"
PRIVACY = (
    b"<!DOCTYPE html><title>Privacy</title><main><p>Intro.</p>"
    b"<!--citeproof:counting-privacy--><p>The server counts no visits.</p><!--/citeproof:counting-privacy-->"
    b"<p>End.</p></main>\n"
)
FAQ = (
    b"<!DOCTYPE html><title>FAQ</title>"
    b"<!--citeproof:usage-online--><p>Not counted.</p><!--/citeproof:usage-online-->"
    b"<footer><!--citeproof:counting-note--><!--/citeproof:counting-note--></footer>\n"
)
BROWSER = b"<!DOCTYPE html><!--citeproof:counting-privacy--><p>kept</p><!--/citeproof:counting-privacy-->\n"


def _site(tmp_path: Path) -> Site:
    files = {
        "privacy.html": PRIVACY,
        "faq.html": FAQ,
        "plain.html": b"<!DOCTYPE html><title>Plain</title>\n",
        "browser/index.html": BROWSER,
        "assets/site.css": b"body{}\n",
    }
    for name, data in files.items():
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    (tmp_path / "site.json").write_text(
        json.dumps(
            {
                "format": 1,
                "origin": "https://citeproof.usask.ca",
                "version": None,
                "usage_as_of": None,
                "page_csp": PAGE_CSP,
                "browser_csp": BROWSER_CSP,
                "home_json_ld": {"@context": "https://schema.org", "@graph": []},
            }
        ),
        encoding="utf-8",
    )
    return load_site(tmp_path)


def _get(site: Site, path: str, etag: str = "") -> tuple[int, bytes, dict[str, str]]:
    headers = [(b"if-none-match", etag.encode())] if etag else []
    request = Request(
        {"type": "http", "method": "GET", "path": path, "headers": headers, "query_string": b""}
    )
    response = site.response(request)
    # a FileResponse names its file; the others hold their bytes
    body = Path(response.path).read_bytes() if hasattr(response, "path") else bytes(response.body)
    return response.status_code, body, dict(response.headers)


def test_the_pages_with_live_parts_are_noted(tmp_path: Path) -> None:
    site = _site(tmp_path)
    assert site.marked["/privacy.html"][1] == ("counting-privacy",)
    assert site.marked["/faq.html"][1] == ("usage-online", "counting-note")
    assert "/plain.html" not in site.marked
    assert "/browser/index.html" not in site.marked


def test_without_fragments_every_file_is_answered_as_it_is(tmp_path: Path) -> None:
    site = _site(tmp_path)
    for path, data in (("/privacy.html", PRIVACY), ("/faq.html", FAQ), ("/browser/index.html", BROWSER)):
        status, body, headers = _get(site, path)
        assert status == 200 and body == data
        assert headers["etag"] == site.files[path].etag


def test_a_live_part_is_filled_in(tmp_path: Path) -> None:
    text = {"value": "<p>Counted: 3 visits.</p>"}
    site = _site(tmp_path).with_fragments({"counting-privacy": lambda: text["value"]}, seconds=0)
    status, body, headers = _get(site, "/privacy.html")
    assert status == 200
    assert body == PRIVACY.replace(b"<p>The server counts no visits.</p>", b"<p>Counted: 3 visits.</p>")
    assert headers["etag"] == f'"{hashlib.sha256(body).hexdigest()[:32]}"'
    assert headers["etag"] != site.files["/privacy.html"].etag
    assert headers["content-security-policy"] == site.policy("/privacy.html")
    assert headers["content-type"].startswith("text/html")
    assert b"<script" not in body
    # the same bytes give a 304 on the new ETag
    status, body304, _ = _get(site, "/privacy.html", headers["etag"])
    assert status == 304 and body304 == b""
    # the old ETag no longer matches
    assert _get(site, "/privacy.html", site.files["/privacy.html"].etag)[0] == 200
    # new content: a new ETag
    text["value"] = "<p>Counted: 4 visits.</p>"
    status, body2, headers2 = _get(site, "/privacy.html")
    assert b"4 visits" in body2 and headers2["etag"] != headers["etag"]


def test_a_page_is_kept_for_the_given_time(tmp_path: Path) -> None:
    calls: list[int] = []

    def part() -> str:
        calls.append(1)
        return f"<p>{len(calls)}</p>"

    site = _site(tmp_path).with_fragments({"counting-privacy": part}, seconds=3600)
    first = _get(site, "/privacy.html")[1]
    assert _get(site, "/privacy.html")[1] == first and len(calls) == 1


def test_names_without_fragments_keep_their_fallback(tmp_path: Path) -> None:
    site = _site(tmp_path).with_fragments(
        {"counting-note": lambda: "<a href='/privacy.html'>note</a>"}, seconds=0
    )
    body = _get(site, "/faq.html")[1]
    assert b"<p>Not counted.</p>" in body
    assert (
        b"<!--citeproof:counting-note--><a href='/privacy.html'>note</a><!--/citeproof:counting-note-->"
        in body
    )
    # the plain page and the stylesheet are untouched
    assert _get(site, "/plain.html")[2]["etag"] == site.files["/plain.html"].etag
    assert _get(site, "/assets/site.css")[1] == b"body{}\n"


def test_the_browser_edition_is_never_changed(tmp_path: Path) -> None:
    site = _site(tmp_path).with_fragments({"counting-privacy": lambda: "<p>changed</p>"}, seconds=0)
    status, body, headers = _get(site, "/browser/index.html")
    assert status == 200 and body == BROWSER
    assert headers["etag"] == site.files["/browser/index.html"].etag
    assert headers["content-security-policy"] == site.policy("/browser/index.html")


def _fails() -> str:
    raise RuntimeError("secret detail 10.1.2.3")


def test_a_failing_part_keeps_the_fallback_and_is_logged_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    site = _site(tmp_path).with_fragments({"counting-privacy": _fails}, seconds=0)
    with caplog.at_level(logging.ERROR, logger="citeproof.web.site_files"):
        for _ in range(3):
            status, body, _headers = _get(site, "/privacy.html")
            assert status == 200 and body == PRIVACY
    records = [r for r in caplog.records if "counting-privacy" in r.getMessage()]
    assert len(records) == 1
    assert "RuntimeError" in records[0].getMessage() and "10.1.2.3" not in caplog.text


def test_a_part_that_is_not_text_keeps_the_fallback(tmp_path: Path) -> None:
    def number() -> str:
        return 3  # type: ignore[return-value]

    site = _site(tmp_path).with_fragments({"counting-privacy": number}, seconds=0)
    assert _get(site, "/privacy.html")[1] == PRIVACY


def test_a_missing_template_keeps_the_fallback(tmp_path: Path) -> None:
    site = _site(tmp_path).with_fragments(
        {"counting-privacy": lambda: render_fragment("site/_no_such_part.html.j2")}, seconds=0
    )
    assert _get(site, "/privacy.html")[1] == PRIVACY


def test_the_marker_pattern() -> None:
    assert [m.group(1) for m in MARKER_RE.finditer(PRIVACY + FAQ)] == [
        b"counting-privacy",
        b"usage-online",
        b"counting-note",
    ]
    # a closing comment of another name does not end a part
    assert MARKER_RE.search(b"<!--citeproof:a-->x<!--/citeproof:b-->") is None
    assert MARKER_RE.search(b"<!--citeproof:A-->x<!--/citeproof:A-->") is None
