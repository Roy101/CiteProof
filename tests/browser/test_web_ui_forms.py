"""The web UI's forms work in a real browser (headless Chrome against ``citeproof serve``).

Browsers send ``Origin: null`` with a form of a page served under ``Referrer-Policy:
no-referrer``; a request guard that refused every ``null`` origin made the New check form
answer 403 in every browser, which no test client showed. This test starts the real server,
chooses a file in the New check form as a user would and submits it.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.browser.cdp import Chrome, find_chrome
from tests.browser.support import skip_or_fail

REPO = Path(__file__).resolve().parents[2]
BIB = REPO / "tests" / "golden" / "verify_bib" / "refs.bib"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def chrome_binary() -> str:
    binary = find_chrome()
    if binary is None:
        skip_or_fail("no Chrome or Chromium binary (set CITEPROOF_CHROME)")
    return binary


@pytest.fixture
def server(tmp_path: Path, chrome_binary: str) -> Iterator[str]:
    home = tmp_path / "home"
    env = {k: v for k, v in os.environ.items() if not k.startswith("CITEPROOF_")}
    env.update(
        HOME=str(home),
        XDG_CONFIG_HOME=str(home / "config"),
        XDG_CACHE_HOME=str(home / "cache"),
        XDG_DATA_HOME=str(home / "data"),
    )
    port = _free_port()
    exe = Path(sys.executable).with_name("citeproof")
    if not exe.is_file():
        pytest.skip(f"no citeproof command next to {sys.executable}")
    proc = subprocess.Popen(
        [str(exe), "serve", "--port", str(port)],
        cwd=tmp_path,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    url = f"http://127.0.0.1:{port}/"
    try:
        deadline = time.monotonic() + 60
        while True:
            try:
                with urllib.request.urlopen(url + "api/v1/health", timeout=2) as resp:  # noqa: S310
                    if resp.status == 200:
                        break
            except OSError:
                if time.monotonic() > deadline or proc.poll() is not None:
                    pytest.fail("citeproof serve did not start")
                time.sleep(0.2)
        yield url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=20)


@pytest.mark.browser
@pytest.mark.posix  # the DevTools pipe driver passes file descriptors to Chrome
def test_new_check_form_starts_a_check_in_a_real_browser(server: str, chrome_binary: str) -> None:
    with Chrome(chrome_binary) as chrome:
        chrome.open_page()
        chrome.navigate(server)
        chrome.set_files("form.check-form input[type=file]", [str(BIB)])
        chrome.evaluate(
            "(() => { const f = document.querySelector('form.check-form');"
            " f.querySelector('input[name=offline]').checked = true;"
            " f.querySelector('button[type=submit]').click(); return true; })()"
        )
        chrome.wait_for(
            "location.pathname !== '/' && document.readyState === 'complete' && !!document.body",
            timeout=60,
        )
        text = str(chrome.evaluate("document.body.innerText"))
        path = str(chrome.evaluate("location.pathname"))
    assert "forbidden.origin" not in text
    assert path.startswith(("/runs/", "/projects/")), (path, text[:500])
