"""The website's visit counter in a real browser (headless Chrome).

Every request of the page is intercepted with the DevTools ``Fetch`` domain: the site's own
files are answered from a built bundle served as ``https://citeproof.test/``, and any request
to another host is recorded and refused. This shows exactly what leaves the browser: with
counting switched on, one image request per page view and one per finished check, carrying
nothing but the page path and title or the fixed event name; nothing when the browser sends
Global Privacy Control or Do Not Track; and no request to any counter when the site is built
without the setting.
"""

from __future__ import annotations

import base64
import importlib.util
import sys
import time
import urllib.parse
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tests.browser.cdp import Chrome, find_chrome
from tests.browser.support import skip_or_fail

REPO = Path(__file__).resolve().parents[2]
ORIGIN = "https://citeproof.test"
CODE = "citeproof-test"
COUNTER = f"https://{CODE}.goatcounter.com/count"
GIF = base64.b64encode(
    b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!\xf9\x04\x01\x00\x00\x00\x00,"
    b"\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"
).decode()
TYPES = {
    ".html": "text/html",
    ".css": "text/css",
    ".js": "text/javascript",
    ".svg": "image/svg+xml",
    ".png": "image/png",
}
NOT_AUTOMATED = "Object.defineProperty(Navigator.prototype, 'webdriver', {get: () => false});"


def _build_site() -> ModuleType:
    name = "citeproof_build_site"
    if name in sys.modules:
        return sys.modules[name]
    pytest.importorskip("markdown_it")
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / "build_site.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def bundles() -> dict[str, dict[str, bytes]]:
    site = _build_site()
    return {
        "on": dict(site.bundle_files(site.Settings(domain="citeproof.test", goatcounter=CODE))),
        "off": dict(site.bundle_files(site.Settings(domain="citeproof.test"))),
    }


@pytest.fixture
def chrome() -> Iterator[Chrome]:
    binary = find_chrome()
    if binary is None:
        skip_or_fail("no Chrome or Chromium binary (set CITEPROOF_CHROME)")
    with Chrome(binary) as browser:
        browser.open_page()
        browser.call("Fetch.enable", {"patterns": [{"urlPattern": "*", "requestStage": "Request"}]})
        yield browser


class Interceptor:
    """Answers the paused requests of one page from a bundle; records foreign requests."""

    def __init__(self, chrome: Chrome, files: dict[str, bytes]) -> None:
        self.chrome = chrome
        self.files = files
        self.foreign: list[dict[str, Any]] = []
        self.loaded = False

    def _answer(self, params: dict[str, Any]) -> None:
        request = params["request"]
        url = urllib.parse.urlsplit(request["url"])
        rid = params["requestId"]
        if f"{url.scheme}://{url.netloc}" == ORIGIN:
            path = url.path.lstrip("/") or "index.html"
            body = self.files.get(path)
            if body is None:
                self.chrome._send(
                    "Fetch.fulfillRequest",
                    {"requestId": rid, "responseCode": 404},
                    session=self.chrome.session,
                )
                return
            ctype = TYPES.get(Path(path).suffix, "application/octet-stream")
            self.chrome._send(
                "Fetch.fulfillRequest",
                {
                    "requestId": rid,
                    "responseCode": 200,
                    "responseHeaders": [{"name": "Content-Type", "value": ctype}],
                    "body": base64.b64encode(body).decode(),
                },
                session=self.chrome.session,
            )
            return
        self.foreign.append(request)
        if request["url"].startswith(COUNTER + "?"):
            self.chrome._send(
                "Fetch.fulfillRequest",
                {
                    "requestId": rid,
                    "responseCode": 200,
                    "responseHeaders": [{"name": "Content-Type", "value": "image/gif"}],
                    "body": GIF,
                },
                session=self.chrome.session,
            )
        else:
            self.chrome._send(
                "Fetch.failRequest",
                {"requestId": rid, "errorReason": "BlockedByClient"},
                session=self.chrome.session,
            )

    def pump(self, seconds: float, *, until_reply: int | None = None) -> dict[str, Any] | None:
        """Handle messages for ``seconds`` (or until the reply to ``until_reply``)."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                msg = self.chrome._read_message(min(deadline, time.monotonic() + 0.3))
            except Exception as exc:  # the read timed out: nothing arrived
                if "timed out" in str(exc):
                    continue
                raise
            if msg.get("method") == "Fetch.requestPaused":
                self._answer(msg["params"])
            elif msg.get("method") == "Page.loadEventFired":
                self.loaded = True
            elif until_reply is not None and msg.get("id") == until_reply:
                return msg
        return None

    def open(self, path: str, *, settle: float = 2.0) -> None:
        self.chrome._send("Page.navigate", {"url": f"{ORIGIN}/{path}"}, session=self.chrome.session)
        deadline = time.monotonic() + 30
        while not self.loaded and time.monotonic() < deadline:
            self.pump(0.5)
        assert self.loaded, "the page did not load"
        self.pump(settle)

    def run(self, expression: str) -> None:
        cid = self.chrome._send("Runtime.evaluate", {"expression": expression}, session=self.chrome.session)
        assert self.pump(10, until_reply=cid) is not None


def _counts(requests: list[dict[str, Any]]) -> list[dict[str, str]]:
    out = []
    for request in requests:
        assert request["url"].startswith(COUNTER + "?"), request["url"]
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(request["url"]).query))
        query.pop("rnd")
        out.append(query)
    return out


def _prepare(chrome: Chrome, extra: str = "") -> None:
    chrome.call("Page.addScriptToEvaluateOnNewDocument", {"source": NOT_AUTOMATED + extra})


def test_a_page_view_and_a_finished_check_are_counted_with_nothing_else(
    chrome: Chrome, bundles: dict[str, dict[str, bytes]]
) -> None:
    _prepare(chrome)
    page = Interceptor(chrome, bundles["on"])
    page.open("quick-start.html")
    views = _counts(page.foreign)
    assert views == [
        {"p": "/quick-start.html", "t": "Quick start: browser, desktop, Docker or Python | CiteProof"}
    ]
    headers = {k.lower(): v for k, v in page.foreign[0].get("headers", {}).items()}
    assert "referer" not in headers and "cookie" not in headers
    page.run('document.dispatchEvent(new CustomEvent("citeproof:check-finished"))')
    page.pump(1.0)
    events = _counts(page.foreign)[1:]
    assert events == [{"p": "check-finished", "t": "Check finished in the browser edition", "e": "true"}]


@pytest.mark.parametrize(
    "signal",
    [
        "Object.defineProperty(Navigator.prototype, 'globalPrivacyControl', {get: () => true});",
        "Object.defineProperty(Navigator.prototype, 'doNotTrack', {get: () => '1'});",
        "Object.defineProperty(Navigator.prototype, 'webdriver', {get: () => true});",
    ],
)
def test_privacy_signals_stop_all_counting(
    chrome: Chrome, bundles: dict[str, dict[str, bytes]], signal: str
) -> None:
    _prepare(chrome, signal)
    page = Interceptor(chrome, bundles["on"])
    page.open("index.html")
    page.run('document.dispatchEvent(new CustomEvent("citeproof:check-finished"))')
    page.pump(1.0)
    assert page.foreign == []


def test_without_the_setting_nothing_leaves_the_page(
    chrome: Chrome, bundles: dict[str, dict[str, bytes]]
) -> None:
    _prepare(chrome)
    page = Interceptor(chrome, bundles["off"])
    for path in ("index.html", "usage.html", "privacy.html"):
        page.loaded = False
        page.open(path, settle=1.0)
    page.run('document.dispatchEvent(new CustomEvent("citeproof:check-finished"))')
    page.pump(1.0)
    assert page.foreign == []
