"""Parity of the browser edition with the command line: the built static bundle, served from
a loopback HTTP server and driven in headless Chrome, must give the command line's
``result_hash`` for the same inputs and evidence snapshot.

The bundle is built by ``scripts/build_browser_bundle.py``; point ``CITEPROOF_BROWSER_BUNDLE``
at the output folder. Without a bundle or a Chrome binary the tests skip. The expected hashes
are computed here by running the real command line (``citeproof check`` / ``citeproof
verify`` with ``--replay``), not copied.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.browser.cdp import Chrome, find_chrome, serve
from tests.browser.support import skip_or_fail

pytestmark = pytest.mark.browser

REPO = Path(__file__).resolve().parents[2]
FULL_CHECK_PROJECT = REPO / "tests" / "golden" / "extract_pdf_tex" / "project"
FULL_CHECK_SNAPSHOT = REPO / "tests" / "golden" / "full_check" / "snapshot.cpsnap"
VERIFY_DIR = REPO / "tests" / "fixtures" / "e2e" / "verify_small"
AS_OF = "2026-12-11"
#: First load downloads and compiles about 36 MB; generous for slow CI machines.
LOAD_TIMEOUT = 300.0
RUN_TIMEOUT = 600.0


def _bundle() -> Path | None:
    value = os.environ.get("CITEPROOF_BROWSER_BUNDLE")
    if not value:
        return None
    path = Path(value)
    return path if (path / "index.html").is_file() and (path / "bundle.json").is_file() else None


@pytest.fixture(scope="module")
def bundle() -> Path:
    path = _bundle()
    if path is None:
        skip_or_fail("set CITEPROOF_BROWSER_BUNDLE to a folder built by scripts/build_browser_bundle.py")
    return path


@pytest.fixture(scope="module")
def chrome_binary() -> str:
    binary = find_chrome()
    if binary is None:
        skip_or_fail("no Chrome or Chromium binary (set CITEPROOF_CHROME)")
    return binary


@pytest.fixture(scope="module")
def page(bundle: Path, chrome_binary: str) -> Iterator[tuple[Chrome, float]]:
    with serve(bundle) as server, Chrome(chrome_binary) as chrome:
        chrome.open_page()
        started = time.monotonic()
        chrome.navigate(server.url + "index.html")
        state = chrome.wait_for(
            "['ready', 'broken'].includes(document.body.dataset.state) && document.body.dataset.state",
            timeout=LOAD_TIMEOUT,
        )
        load_seconds = time.monotonic() - started
        if state != "ready":
            error = chrome.evaluate("document.getElementById('loading-error').textContent")
            pytest.fail(f"the browser edition did not start: {error}")
        yield chrome, load_seconds


def _cli_hash(tmp: Path, args: list[str], cwd: Path) -> str:
    out = tmp / "cli-out"
    exe = Path(sys.executable).with_name("citeproof")
    cmd = [str(exe), *args, "--out", str(out), "--format", "json"]
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=600, check=False)
    report = out / "report.json"
    assert report.is_file(), proc.stdout + proc.stderr
    data = json.loads(report.read_text(encoding="utf-8"))
    value = data["manifest"]["result_hash"] if "manifest" in data else data["result_hash"]
    return str(value)


def _run_in_page(chrome: Chrome, files: list[Path], snapshot: Path, command: str) -> dict[str, object]:
    chrome.evaluate(
        "document.getElementById('clear-files').click();"
        f"document.getElementById('command-{command}').click();"
        "document.getElementById('mode-replay').click(); true"
    )
    chrome.set_files("#files", [str(p) for p in files])
    chrome.set_files("#snapshot", [str(snapshot)])
    chrome.wait_for("!document.getElementById('run-button').disabled", timeout=30)
    chrome.evaluate("document.getElementById('run-button').click(); true")
    chrome.wait_for("document.body.dataset.state === 'running'", timeout=30)
    state = chrome.wait_for(
        "['done', 'error'].includes(document.body.dataset.state) && document.body.dataset.state",
        timeout=RUN_TIMEOUT,
    )
    if state != "done":
        error = chrome.evaluate("document.getElementById('run-error').textContent")
        pytest.fail(f"the browser run failed: {error}")
    result: dict[str, object] = chrome.evaluate(
        "({hash: document.getElementById('result-hash').textContent,"
        " downloads: [...document.querySelectorAll('#downloads a, #downloads-more a')].map(a => a.getAttribute('download')),"
        " report: (document.getElementById('report-frame').getAttribute('srcdoc') || '').includes('CiteProof report')})"
    )
    return result


def test_full_check_replay_matches_cli(page: tuple[Chrome, float], tmp_path: Path) -> None:
    chrome, load_seconds = page
    project = tmp_path / "project"
    shutil.copytree(FULL_CHECK_PROJECT, project)
    expected = _cli_hash(
        tmp_path,
        ["check", ".", "--replay", str(FULL_CHECK_SNAPSHOT), "--strict", "--as-of", AS_OF],
        project,
    )
    files = sorted(p for p in project.iterdir() if p.is_file())
    got = _run_in_page(chrome, files, FULL_CHECK_SNAPSHOT, "check")
    print(f"first load {load_seconds:.1f} s")
    assert got["hash"] == expected
    downloads = got["downloads"]
    assert isinstance(downloads, list)
    for name in ("report.json", "report.sarif", "report.html", "refs.corrected.bib"):
        assert name in downloads
    assert any(str(d).endswith(".csv") for d in downloads)
    assert got["report"] is True


def test_verify_replay_matches_cli(page: tuple[Chrome, float], tmp_path: Path) -> None:
    chrome, _ = page
    project = tmp_path / "project"
    project.mkdir()
    shutil.copyfile(VERIFY_DIR / "refs.bib", project / "refs.bib")
    expected = _cli_hash(
        tmp_path,
        ["verify", "refs.bib", "--replay", str(VERIFY_DIR / "snapshot.cpsnap"), "--strict"],
        project,
    )
    got = _run_in_page(chrome, [project / "refs.bib"], VERIFY_DIR / "snapshot.cpsnap", "verify")
    assert got["hash"] == expected


def test_pasted_list_replay_matches_cli(page: tuple[Chrome, float], tmp_path: Path) -> None:
    """A list pasted into the page (as a browser keeps it: any line ends, a byte-order mark,
    blank lines at the end) gives the result hash of ``citeproof check -`` with that text."""
    from tests.browser.test_runner_reflist import PASTES, _snapshot_of

    chrome, _ = page
    text = PASTES[4]  # CRLF line ends and non-ASCII text
    snapshot = _snapshot_of(tmp_path / "record", text)
    project = tmp_path / "cli"
    project.mkdir()
    out = tmp_path / "cli-out"
    exe = Path(sys.executable).with_name("citeproof")
    proc = subprocess.run(
        [str(exe), "check", "-", "--replay", str(snapshot), "--out", str(out), "--format", "json"],
        cwd=project,
        input=text.encode("utf-8"),
        capture_output=True,
        timeout=600,
        check=False,
    )
    assert (out / "report.json").is_file(), proc.stdout + proc.stderr
    expected = json.loads((out / "report.json").read_text(encoding="utf-8"))["manifest"]["result_hash"]
    chrome.evaluate(
        "document.getElementById('clear-files').click();"
        "document.getElementById('command-check').click();"
        "document.getElementById('mode-replay').click();"
        "document.getElementById('strict').checked = false;"
        f"const box = document.getElementById('pasted'); box.value = {json.dumps(text)};"
        "box.dispatchEvent(new Event('input')); true"
    )
    chrome.set_files("#snapshot", [str(snapshot)])
    chrome.wait_for("!document.getElementById('run-button').disabled", timeout=30)
    chrome.evaluate("document.getElementById('run-button').click(); true")
    chrome.wait_for("document.body.dataset.state === 'running'", timeout=30)
    state = chrome.wait_for(
        "['done', 'error'].includes(document.body.dataset.state) && document.body.dataset.state",
        timeout=RUN_TIMEOUT,
    )
    assert state == "done", chrome.evaluate("document.getElementById('run-error').textContent")
    assert chrome.evaluate("document.getElementById('result-hash').textContent") == expected
    chrome.evaluate("document.getElementById('pasted').value = ''; true")


@pytest.mark.network
def test_online_snapshot_replays_in_cli(page: tuple[Chrome, float], tmp_path: Path) -> None:
    """A live online run in the browser, exported as a snapshot, replays to the same hash in the CLI."""
    if os.environ.get("CITEPROOF_LIVE") != "1":
        pytest.skip("live registry test: set CITEPROOF_LIVE=1")
    chrome, _ = page
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    chrome.allow_downloads(downloads)
    project = tmp_path / "project"
    project.mkdir()
    shutil.copyfile(VERIFY_DIR / "refs.bib", project / "refs.bib")
    chrome.evaluate(
        "document.getElementById('clear-files').click();"
        "document.getElementById('command-verify').click();"
        "document.getElementById('mode-online').click(); true"
    )
    chrome.set_files("#files", [str(project / "refs.bib")])
    chrome.wait_for("!document.getElementById('run-button').disabled", timeout=30)
    chrome.evaluate("document.getElementById('run-button').click(); true")
    chrome.wait_for("document.body.dataset.state === 'running'", timeout=30)
    state = chrome.wait_for(
        "['done', 'error'].includes(document.body.dataset.state) && document.body.dataset.state",
        timeout=RUN_TIMEOUT,
    )
    assert state == "done", chrome.evaluate("document.getElementById('run-error').textContent")
    browser_hash = chrome.evaluate("document.getElementById('result-hash').textContent")
    chrome.evaluate(
        "[...document.querySelectorAll('#downloads a, #downloads-more a')].find(a => a.download.endsWith('.cpsnap')).click()"
    )
    deadline = time.monotonic() + 30
    while not list(downloads.glob("*.cpsnap")) and time.monotonic() < deadline:
        time.sleep(0.2)
    snapshots = list(downloads.glob("*.cpsnap"))
    assert len(snapshots) == 1
    expected = _cli_hash(tmp_path, ["verify", "refs.bib", "--replay", str(snapshots[0]), "--strict"], project)
    assert browser_hash == expected


# ----------------------------------------------------------------------------- the page itself
def _in_frame(chrome: Chrome, expression: str) -> Any:
    """Evaluate ``expression`` in the report frame. The frame is sandboxed with an opaque
    origin, so Chrome runs it out of process: attach to its target over the DevTools protocol
    (its own scripts stay disabled; the evaluation runs in the inspector's context)."""
    deadline = time.monotonic() + 15
    while True:
        targets = chrome.call("Target.getTargets", browser_level=True)["targetInfos"]
        frames = [t for t in targets if t["type"] == "iframe"]
        if frames or time.monotonic() > deadline:
            break
        time.sleep(0.2)
    assert len(frames) == 1, targets
    attached = chrome.call(
        "Target.attachToTarget", {"targetId": frames[0]["targetId"], "flatten": True}, browser_level=True
    )
    saved = chrome.session
    chrome.session = str(attached["sessionId"])
    try:
        return chrome.evaluate(expression)
    finally:
        chrome.session = saved
        chrome.call("Target.detachFromTarget", {"sessionId": attached["sessionId"]}, browser_level=True)


def test_report_links_stay_inside_the_report(page: tuple[Chrome, float], tmp_path: Path) -> None:
    chrome, _ = page
    project = tmp_path / "project"
    shutil.copytree(FULL_CHECK_PROJECT, project)
    _run_in_page(chrome, sorted(p for p in project.iterdir() if p.is_file()), FULL_CHECK_SNAPSHOT, "check")
    before = _in_frame(chrome, "location.href + '|' + document.title")
    assert before.startswith("about:srcdoc|CiteProof report")
    clicked = _in_frame(
        chrome,
        "(() => { const a = document.querySelector('a[href$=\"#references\"]');"
        " a.click(); return a.getAttribute('href'); })()",
    )
    assert clicked == "about:srcdoc#references"
    time.sleep(1.0)
    after = _in_frame(
        chrome, "location.href + '|' + document.title + '|' + !!document.getElementById('references')"
    )
    assert after.startswith("about:srcdoc#references|CiteProof report") and after.endswith("|true"), after


BAD_BIB = """@article{good2020,
  author = {Jane Doe},
  title = {A Study of Things},
  journal = {Journal of Studies},
  year = {2020}
}

@article{broken2021,
  author = {Ann Smith,
  title = {Unclosed Brace},
  year = {2021}

@book{
"""


def test_unreadable_entries_fail_as_on_the_command_line(page: tuple[Chrome, float], tmp_path: Path) -> None:
    chrome, _ = page
    project = tmp_path / "project"
    project.mkdir()
    bib = project / "bad.bib"
    bib.write_text(BAD_BIB, encoding="utf-8", newline="\n")
    chrome.evaluate(
        "document.getElementById('clear-files').click();"
        "document.getElementById('command-check').click();"
        "document.getElementById('mode-offline').click();"
        "document.getElementById('use-store').checked = false; true"
    )
    chrome.set_files("#files", [str(bib)])
    chrome.wait_for("!document.getElementById('run-button').disabled", timeout=30)
    chrome.evaluate("document.getElementById('run-button').click(); true")
    chrome.wait_for("document.body.dataset.state === 'running'", timeout=30)
    state = chrome.wait_for(
        "['done', 'error'].includes(document.body.dataset.state) && document.body.dataset.state",
        timeout=RUN_TIMEOUT,
    )
    assert state == "done", chrome.evaluate("document.getElementById('run-error').textContent")
    shown = chrome.evaluate(
        "({gate: document.getElementById('gate-line').textContent,"
        " exit: document.getElementById('gate-line').dataset.exitStatus,"
        " attention: document.getElementById('attention').innerText})"
    )
    exe = Path(sys.executable).with_name("citeproof")
    env = {k: v for k, v in os.environ.items() if not k.startswith("CITEPROOF_")}
    env.update(
        {
            "HOME": str(tmp_path / "home"),
            "XDG_CONFIG_HOME": str(tmp_path / "home" / "c"),
            "XDG_CACHE_HOME": str(tmp_path / "home" / "k"),
            "NO_COLOR": "1",
        }
    )
    proc = subprocess.run(
        [str(exe), "check", "bad.bib", "--offline", "--no-store", "--dry-run"],
        cwd=project,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
        env=env,
    )
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert shown["exit"] == "1"
    assert shown["gate"].startswith("Failed: ") and shown["gate"] in proc.stdout
    assert "Could not read" in shown["attention"] and "Incomplete" in shown["attention"]
    assert "Needs attention (" in shown["attention"]


def test_an_offline_browser_check_replays_strictly_in_the_cli(
    page: tuple[Chrome, float], tmp_path: Path
) -> None:
    """The other direction: a snapshot made in the browser (no TeX there) replays to the same
    result_hash with the command line, also under --strict and with TeX installed."""
    chrome, _ = page
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    chrome.allow_downloads(downloads)
    project = tmp_path / "project"
    shutil.copytree(FULL_CHECK_PROJECT, project)
    chrome.evaluate(
        "document.getElementById('clear-files').click();"
        "document.getElementById('command-check').click();"
        "document.getElementById('mode-offline').click();"
        f"document.getElementById('as-of').value = '{AS_OF}'; true"
    )
    chrome.set_files("#files", [str(p) for p in sorted(project.iterdir()) if p.is_file()])
    chrome.wait_for("!document.getElementById('run-button').disabled", timeout=30)
    chrome.evaluate("document.getElementById('run-button').click(); true")
    chrome.wait_for("document.body.dataset.state === 'running'", timeout=30)
    state = chrome.wait_for(
        "['done', 'error'].includes(document.body.dataset.state) && document.body.dataset.state",
        timeout=RUN_TIMEOUT,
    )
    assert state == "done", chrome.evaluate("document.getElementById('run-error').textContent")
    browser_hash = chrome.evaluate("document.getElementById('result-hash').textContent")
    chrome.evaluate(
        "[...document.querySelectorAll('#downloads a')].find(a => a.download.endsWith('.cpsnap')).click()"
    )
    deadline = time.monotonic() + 30
    while not list(downloads.glob("*.cpsnap")) and time.monotonic() < deadline:
        time.sleep(0.2)
    (snapshot,) = list(downloads.glob("*.cpsnap"))
    expected = _cli_hash(tmp_path, ["check", ".", "--replay", str(snapshot), "--strict"], project)
    assert browser_hash == expected
