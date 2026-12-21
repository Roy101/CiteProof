"""The paste box of the website's home page in a real browser (headless Chrome): the list goes to
the browser edition of the same site in the tab's session storage, lands in its paste box, is
removed from the storage at once, and never appears in an address or a request.

The site is built with the browser edition's own page (``site/browser``); the analysis program
(Pyodide and the wheels) is not needed, because the list is taken over before it starts.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest

from tests.browser.cdp import Chrome, find_chrome, serve
from tests.browser.support import skip_or_fail

pytestmark = pytest.mark.browser

REPO = Path(__file__).resolve().parents[2]
#: Two references with characters a form field or an address would change (quotes, an
#: ampersand, a line break, a non-ASCII letter), and a marker no file of the site contains.
LIST = (
    '[1] A. Müller & B. Smith, "Check-me-7f3a: a title," J. Test, vol. 1, pp. 1-2, 2020.\n'
    '[2] C. Doe, "Another title," Proc. X, 2021. doi:10.1000/xyz?a=1&b=2\n'
)
MARKER = "Check-me-7f3a"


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
def site_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    site = _build_site()
    browser = tmp_path_factory.mktemp("browser")
    for name in ("index.html", "app.js", "canonical.js", "browser.css", "favicon.svg"):
        shutil.copy(REPO / "site" / "browser" / name, browser / name)
    out = tmp_path_factory.mktemp("site") / "site"
    site.write_bundle(site.bundle_files(site.Settings(browser_dir=browser)), out)
    return out


@pytest.fixture
def chrome() -> Iterator[Chrome]:
    binary = find_chrome()
    if binary is None:
        skip_or_fail("no Chrome or Chromium binary (set CITEPROOF_CHROME)")
    with Chrome(binary) as browser:
        browser.open_page()
        yield browser


def test_the_pasted_list_reaches_the_browser_edition_and_nothing_else(
    chrome: Chrome, site_root: Path
) -> None:
    with serve(site_root) as server:
        chrome.navigate(server.url)
        chrome.evaluate(f"document.getElementById('home-pasted').value = {json.dumps(LIST)}")
        chrome.evaluate("document.querySelector('#paste-form button[type=submit]').click()")
        chrome.wait_for("location.pathname.endsWith('/browser/') && document.readyState === 'complete'")
        chrome.wait_for("document.getElementById('pasted').value !== ''")
        assert chrome.evaluate("document.getElementById('pasted').value") == LIST
        assert chrome.evaluate("document.getElementById('source-paste').checked") is True
        # the arrival is said above the box, and focus goes there; the check is not started
        assert chrome.evaluate("document.getElementById('handover-note').hidden") is False
        assert chrome.evaluate("document.activeElement.id") == "handover-note"
        assert "press Start check" in chrome.evaluate("document.getElementById('handover-note').textContent")
        # taken over once: the storage no longer holds it, and a reload leaves the box empty
        assert chrome.evaluate("sessionStorage.getItem('citeproof.pasted')") is None
        # nothing of the list was in the address or sent with the request for the page
        assert MARKER not in chrome.evaluate("location.href")
        entries = chrome.evaluate(
            "performance.getEntriesByType('resource').map(e => e.name)"
            ".concat(performance.getEntriesByType('navigation').map(e => e.name))"
        )
        assert entries and not [e for e in entries if MARKER in e or "Smith" in e]
        chrome.navigate(server.url + "browser/")
        assert chrome.evaluate("document.getElementById('pasted').value") == ""


def test_an_empty_box_opens_the_browser_edition_without_storing_anything(
    chrome: Chrome, site_root: Path
) -> None:
    with serve(site_root) as server:
        chrome.navigate(server.url)
        chrome.evaluate("document.querySelector('#paste-form button[type=submit]').click()")
        chrome.wait_for("location.pathname.endsWith('/browser/') && document.readyState === 'complete'")
        assert chrome.evaluate("sessionStorage.length") == 0
        assert chrome.evaluate("document.getElementById('pasted').value") == ""
        assert chrome.evaluate("document.getElementById('handover-note').hidden") is True


def test_blocked_storage_keeps_the_list_and_says_what_to_do(chrome: Chrome, site_root: Path) -> None:
    with serve(site_root) as server:
        chrome.navigate(server.url)
        chrome.evaluate(
            "Object.defineProperty(window, 'sessionStorage', {get() { throw new DOMException('denied'); }}); 0"
        )
        chrome.evaluate(f"document.getElementById('home-pasted').value = {json.dumps(LIST)}")
        chrome.evaluate("document.querySelector('#paste-form button[type=submit]').click()")
        chrome.wait_for("!document.getElementById('paste-error').hidden")
        assert not chrome.evaluate("location.pathname.endsWith('/browser/')")
        assert chrome.evaluate("document.getElementById('home-pasted').value") == LIST
        assert chrome.evaluate("document.activeElement.id") == "home-pasted"
        assert (
            chrome.evaluate("document.getElementById('home-pasted').getAttribute('aria-invalid')") == "true"
        )
        described = chrome.evaluate("document.getElementById('home-pasted').getAttribute('aria-describedby')")
        assert described.split()[0] == "paste-error"


def test_the_sample_link_fills_the_home_box_and_checks_nothing(chrome: Chrome, site_root: Path) -> None:
    from citeproof.web.samples import SAMPLE_LIST

    with serve(site_root) as server:
        chrome.navigate(server.url)
        chrome.wait_for("!document.getElementById('home-sample').hidden")
        chrome.evaluate("document.getElementById('home-sample').click()")
        assert chrome.evaluate("document.getElementById('home-pasted').value") == SAMPLE_LIST
        assert not chrome.evaluate("location.pathname.endsWith('/browser/')")
        assert chrome.evaluate("sessionStorage.length") == 0
