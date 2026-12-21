"""The page's ``canonical.js`` and :mod:`citeproof.formats.reflist.canonical` store the same
paste as the same bytes (one final line end, no byte-order mark, LF only).

The recorded fixture pins the Python side on every machine; with a Chrome binary the same
30 strings run through ``canonical.js`` in headless Chrome and must give the recorded bytes.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from citeproof.formats.reflist.canonical import PASTED_FILE_NAME, canonical_bytes, canonical_text
from tests.browser.canonical_cases import CASES
from tests.browser.cdp import Chrome, find_chrome, serve
from tests.browser.support import skip_or_fail

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "site" / "browser" / "canonical.js"
RECORDED = REPO / "tests" / "fixtures" / "reflist" / "canonical_parity.json"


def _recorded() -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = json.loads(RECORDED.read_text(encoding="utf-8"))["cases"]
    return cases


def test_the_recorded_cases_are_the_case_list() -> None:
    assert [c["input"] for c in _recorded()] == list(CASES)
    assert len(CASES) == 30


@pytest.mark.parametrize("index", range(len(CASES)))
def test_python_gives_the_recorded_bytes(index: int) -> None:
    case = _recorded()[index]
    assert canonical_bytes(case["input"]).hex() == case["bytes"]


def test_every_non_empty_canonical_form_ends_with_exactly_one_line_end() -> None:
    for case in _recorded():
        data = bytes.fromhex(case["bytes"])
        assert data == b"" or (data.endswith(b"\n") and not data.endswith(b"\n\n"))
        assert b"\r" not in data and not data.startswith(b"\xef\xbb\xbf")


def test_canonical_bytes_are_idempotent() -> None:
    for text in CASES:
        once = canonical_bytes(text)
        assert canonical_bytes(once.decode("utf-8")) == once
        assert canonical_text(canonical_text(text)) == canonical_text(text)


def test_the_script_names_the_same_file() -> None:
    assert f'PASTED_FILE_NAME = "{PASTED_FILE_NAME}"' in SCRIPT.read_text(encoding="utf-8")


@pytest.mark.browser
def test_canonical_js_gives_the_recorded_bytes(tmp_path: Path) -> None:
    binary = find_chrome()
    if binary is None:
        skip_or_fail("no Chrome or Chromium binary (set CITEPROOF_CHROME)")
    shutil.copyfile(SCRIPT, tmp_path / "canonical.js")
    (tmp_path / "index.html").write_text("<!DOCTYPE html><title>canonical</title>\n", encoding="utf-8")
    inputs = json.dumps([c["input"] for c in _recorded()], ensure_ascii=True)
    expression = (
        "(async () => { const m = await import('./canonical.js');"
        f" const inputs = JSON.parse({json.dumps(inputs)});"
        " return inputs.map((t) => Array.from(m.canonicalBytes(t),"
        " (b) => b.toString(16).padStart(2, '0')).join('')); })()"
    )
    with serve(tmp_path) as server, Chrome(binary) as chrome:
        chrome.open_page()
        chrome.navigate(server.url + "index.html")
        got = chrome.evaluate(expression)
    assert got == [c["bytes"] for c in _recorded()]
