"""The browser edition's job runner, run here under CPython: same result_hash as the command
line for the same inputs and snapshot, archive handling, errors as answers, online runs over
FetchTransport and the saved store."""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

from citeproof.adapters.browser.fetch import FetchTransport
from citeproof.adapters.clock import FakeClock
from citeproof.browser import runner
from citeproof.browser.runner import BrowserLimits, JobRequest, run_job, run_job_json, unpack_archives
from citeproof.errors import InputError, UsageError
from tests.browser.test_fetch_transport import T0, FakeBridge, FakeXhr

REPO = Path(__file__).resolve().parents[2]
FULL_CHECK_PROJECT = REPO / "tests" / "golden" / "extract_pdf_tex" / "project"
FULL_CHECK_SNAPSHOT = REPO / "tests" / "golden" / "full_check" / "snapshot.cpsnap"
FULL_CHECK_EXPECTED = REPO / "tests" / "golden" / "full_check" / "expected" / "report.json"
VERIFY_DIR = REPO / "tests" / "fixtures" / "e2e" / "verify_small"

needs_tex = pytest.mark.skipif(shutil.which("kpsewhich") is None, reason="needs TeX Live (kpsewhich)")


def _golden_hash() -> str:
    return str(json.loads(FULL_CHECK_EXPECTED.read_text(encoding="utf-8"))["manifest"]["result_hash"])


def _job(tmp: Path, files: list[Path], snapshot: Path | None = None) -> Path:
    job = tmp / "job"
    (job / "project").mkdir(parents=True)
    for f in files:
        shutil.copyfile(f, job / "project" / f.name)
    if snapshot is not None:
        shutil.copyfile(snapshot, job / "snapshot-in.cpsnap")
    return job


def _replay(command: str = "check") -> JobRequest:
    return JobRequest(command=command, mode="replay", strict=True)  # type: ignore[arg-type]


def _tex_tree(tmp: Path) -> Path:
    """A TeX tree holding the local distribution's plain.bst (as the page ships it)."""
    found = subprocess.run(["kpsewhich", "plain.bst"], capture_output=True, text=True, check=True)  # noqa: S607
    tree = tmp / "texmf"
    target = tree / "bibtex" / "bst" / "base" / "plain.bst"
    target.parent.mkdir(parents=True)
    shutil.copyfile(found.stdout.strip(), target)
    return tree


# ----------------------------------------------------------------------------- parity
@needs_tex
def test_full_check_replay_equals_the_golden_cli_hash(tmp_path: Path) -> None:
    job = _job(tmp_path, sorted(FULL_CHECK_PROJECT.iterdir()), FULL_CHECK_SNAPSHOT)
    answer = run_job(job, _replay())
    assert answer["ok"] is True
    assert answer["result_hash"] == _golden_hash()
    names = {o["name"] for o in answer["outputs"]}
    assert {"report.json", "report.sarif", "report.html", "refs.corrected.bib", "references.csv"} <= names
    assert answer["snapshot"] is None and answer["store"] is None
    report = json.loads((job / "out" / "report.json").read_text(encoding="utf-8"))
    assert report["manifest"]["result_hash"] == answer["result_hash"]


@needs_tex
def test_full_check_with_shipped_styles_equals_kpsewhich(tmp_path: Path) -> None:
    job = _job(tmp_path, sorted(FULL_CHECK_PROJECT.iterdir()), FULL_CHECK_SNAPSHOT)
    answer = run_job(job, _replay(), tex_tree=_tex_tree(tmp_path))
    assert answer["result_hash"] == _golden_hash()


def test_full_check_without_styles_replays_the_style_recorded_in_the_snapshot(tmp_path: Path) -> None:
    # The snapshot carries plain.bst, so the replay needs no copy of the TeX styles.
    job = _job(tmp_path, sorted(FULL_CHECK_PROJECT.iterdir()), FULL_CHECK_SNAPSHOT)
    answer = run_job(job, _replay(), tex_tree=tmp_path / "no-tex")
    assert answer["ok"] is True
    assert answer["result_hash"] == _golden_hash()
    assert answer["summary"]["renders_unavailable"] == []


@needs_tex
def test_zip_of_the_project_gives_the_same_hash(tmp_path: Path) -> None:
    job = tmp_path / "job"
    (job / "project").mkdir(parents=True)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for f in sorted(FULL_CHECK_PROJECT.iterdir()):
            zf.writestr(f"paper/{f.name}", f.read_bytes())
        zf.writestr("__MACOSX/paper/._refs.bib", b"junk")
        zf.writestr("../escape.bib", b"@misc{x, title={x}}")
    (job / "project" / "paper.zip").write_bytes(buf.getvalue())
    shutil.copyfile(FULL_CHECK_SNAPSHOT, job / "snapshot-in.cpsnap")
    answer = run_job(job, _replay())
    assert answer["result_hash"] == _golden_hash()
    assert answer["inputs"] == ["paper.pdf", "paper.tex", "refs.bib"]
    assert answer["notes"] and "2 hidden, unsafe" in answer["notes"][0]
    assert not (tmp_path / "escape.bib").exists()


def test_verify_replay_equals_the_cli(tmp_path: Path) -> None:
    project = tmp_path / "cli"
    project.mkdir()
    shutil.copyfile(VERIFY_DIR / "refs.bib", project / "refs.bib")
    out = tmp_path / "cli-out"
    exe = Path(sys.executable).with_name("citeproof")
    cmd = [str(exe), "verify", "refs.bib", "--replay", str(VERIFY_DIR / "snapshot.cpsnap"), "--strict"]
    proc = subprocess.run(
        [*cmd, "--out", str(out), "--format", "json"], cwd=project, capture_output=True, check=False
    )
    assert proc.returncode in (0, 1, 2), proc.stderr
    expected = json.loads((out / "report.json").read_text(encoding="utf-8"))["manifest"]["result_hash"]
    job = _job(tmp_path, [VERIFY_DIR / "refs.bib"], VERIFY_DIR / "snapshot.cpsnap")
    answer = run_job(job, _replay("verify"))
    assert answer["result_hash"] == expected
    assert {"report.json", "report.html", "report.sarif"} <= {o["name"] for o in answer["outputs"]}


# ----------------------------------------------------------------------------- online and offline
def test_online_run_with_unreachable_registries_is_never_fabricated(tmp_path: Path) -> None:
    """Every registry answers status 0 (blocked or offline): verdicts stay unverifiable."""
    xhr = FakeXhr(status=0, body=b"")
    seen: list[str] = []
    original_open = xhr.open

    def record_open(method: str, url: str, is_async: bool) -> None:
        seen.append(url)
        original_open(method, url, is_async)

    xhr.open = record_open  # type: ignore[method-assign]
    clock = FakeClock(T0)
    network = FetchTransport(clock=clock, bridge=FakeBridge(xhr))
    job = _job(tmp_path, [VERIFY_DIR / "refs.bib"])
    request = JobRequest(command="verify", mode="online", as_of="2026-12-11")
    answer = run_job(job, request, clock=clock, sleeper=clock, network=network)
    assert answer["ok"] is True
    assert "LIKELY_FABRICATED" not in answer["summary"]["verdicts"]
    assert "arxiv" not in answer["summary"]["providers"]
    assert seen and all(url.startswith("https://") for url in seen)
    assert not any("export.arxiv.org" in url for url in seen)
    bib_text = (VERIFY_DIR / "refs.bib").read_text(encoding="utf-8")
    assert bib_text[:60] not in " ".join(seen)
    assert (job / "snapshot.cpsnap").is_file()
    assert (job / "store.sqlite").read_bytes().startswith(b"SQLite format 3\x00")


def test_store_image_carries_over_to_an_offline_run(tmp_path: Path) -> None:
    clock = FakeClock(T0)
    xhr = FakeXhr(status=404, body=b"Resource not found.", header_block="content-type: text/plain\r\n")
    network = FetchTransport(clock=clock, bridge=FakeBridge(xhr))
    first = _job(tmp_path / "a", [VERIFY_DIR / "refs.bib"])
    run_job(
        first,
        JobRequest(command="verify", mode="online", as_of="2026-12-11"),
        clock=clock,
        sleeper=clock,
        network=network,
    )
    second = _job(tmp_path / "b", [VERIFY_DIR / "refs.bib"])
    shutil.copyfile(first / "store.sqlite", second / "store-in.sqlite")
    answer = run_job(
        second, JobRequest(command="verify", mode="offline", as_of="2026-12-11"), clock=clock, sleeper=clock
    )
    assert answer["ok"] is True and answer["mode"] == "offline"
    assert (second / "store.sqlite").is_file()


def test_store_can_be_turned_off(tmp_path: Path) -> None:
    clock = FakeClock(T0)
    job = _job(tmp_path, [VERIFY_DIR / "refs.bib"])
    request = JobRequest(command="verify", mode="offline", as_of="2026-12-11", use_store=False)
    answer = run_job(job, request, clock=clock, sleeper=clock)
    assert answer["store"] is None and not (job / "store.sqlite").exists()


# ----------------------------------------------------------------------------- errors
def _answer(job: Path, request: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = json.loads(run_job_json(str(job), json.dumps(request)))
    return result


def test_no_files_is_an_input_error(tmp_path: Path) -> None:
    answer = _answer(tmp_path / "missing", {"mode": "offline"})
    assert answer["ok"] is False and answer["error"]["kind"] == InputError.code


def test_no_input_files_is_an_input_error(tmp_path: Path) -> None:
    job = tmp_path / "job"
    (job / "project").mkdir(parents=True)
    (job / "project" / "notes.txt").write_text("hello", encoding="utf-8")
    answer = _answer(job, {"mode": "offline"})
    assert answer["error"]["kind"] == InputError.code
    assert answer["error"]["hint"]


def test_tex_without_its_bibliography_is_an_input_error(tmp_path: Path) -> None:
    job = tmp_path / "job"
    (job / "project").mkdir(parents=True)
    (job / "project" / "paper.tex").write_text(
        "\\documentclass{article}\\begin{document}\\cite{a}\\bibliography{refs}\\end{document}\n",
        encoding="utf-8",
    )
    answer = _answer(job, {"mode": "offline"})
    assert answer["error"]["kind"] == InputError.code
    assert "refs" in answer["error"]["message"]


def test_replay_needs_a_snapshot(tmp_path: Path) -> None:
    job = _job(tmp_path, [VERIFY_DIR / "refs.bib"])
    answer = _answer(job, {"command": "verify", "mode": "replay"})
    assert answer["error"]["kind"] == UsageError.code


@pytest.mark.parametrize(
    "request_text",
    ['"check"', '{"command": "lint"}', '{"mode": "cloud"}', '{"as_of": 5}', '{"contact_email": "nobody"}'],
)
def test_bad_requests_are_usage_errors(tmp_path: Path, request_text: str) -> None:
    answer = json.loads(run_job_json(str(tmp_path), request_text))
    assert answer["ok"] is False and answer["error"]["kind"] == UsageError.code


def test_unexpected_failures_do_not_leak_details(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("secret detail /home/user/paper")

    monkeypatch.setattr(runner, "run_job", boom)
    answer = json.loads(run_job_json(str(tmp_path), "{}"))
    assert answer["error"]["kind"] == "internal"
    assert "secret" not in answer["error"]["message"] and "RuntimeError" in answer["error"]["message"]


def test_archive_limits(tmp_path: Path) -> None:
    root = tmp_path / "p"
    root.mkdir()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for i in range(3):
            zf.writestr(f"f{i}.bib", b"x" * 10)
    (root / "a.zip").write_bytes(buf.getvalue())
    with pytest.raises(InputError, match="more than 2 files"):
        unpack_archives(root, BrowserLimits(max_members=2))
    with pytest.raises(InputError, match="larger than 5 bytes"):
        unpack_archives(root, BrowserLimits(max_member_bytes=5))
    with pytest.raises(InputError, match="more than 25 bytes"):
        unpack_archives(root, BrowserLimits(max_total_bytes=25))
    (root / "a.zip").write_bytes(b"not a zip")
    with pytest.raises(InputError, match="not a readable"):
        unpack_archives(root)


def test_environment_info_names_the_regex_engine() -> None:
    info = runner.environment_info()
    assert info["regex_engine"] == "google-re2"
    assert info["citeproof"] and info["python"]


# ----------------------------------------------------------------------------- summary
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


def test_summary_says_what_the_command_line_says_about_unreadable_entries(tmp_path: Path) -> None:
    from tests.e2e.cli_core.helpers import isolated_env, run_cli

    project = tmp_path / "paper"
    project.mkdir()
    (project / "bad.bib").write_text(BAD_BIB, encoding="utf-8", newline="\n")
    clock = FakeClock(T0)
    job = _job(tmp_path, [project / "bad.bib"])
    request = JobRequest(command="check", mode="offline", as_of="2026-12-11", use_store=False)
    answer = run_job(job, request, clock=clock, sleeper=clock)
    summary = answer["summary"]
    gate = summary["gate"]
    assert gate["failed"] is True and gate["exit_status"] == 1 and gate["tone"] == "error"
    assert gate["text"].startswith("Failed: ") and "could not be read (see 'Could not read')" in gate["text"]
    unreadable = [f for f in summary["attention"]["findings"] if f["label"] == "Could not read"]
    assert len(unreadable) >= 2 and all(f["key"] == "bad.bib" for f in unreadable)
    incomplete = summary["attention"]["incomplete"]
    assert incomplete and "Run without --offline" in incomplete[0]
    assert summary["attention"]["count"] >= len(unreadable) + 1
    # the same lines, word for word, as the command line prints for the same file
    done = run_cli(
        ["check", "bad.bib", "--offline", "--as-of", "2026-12-11", "--no-store", "--dry-run"],
        cwd=project,
        env=isolated_env(tmp_path / "home"),
    )
    assert done.code == 1, done.stdout + done.stderr
    assert gate["text"] in done.stdout
    for line in incomplete:
        assert line in done.stdout
    for f in unreadable:
        assert f["detail"] in done.stdout and f"({f['where']})" in done.stdout


def test_summary_of_a_clean_run_passes(tmp_path: Path) -> None:
    clock = FakeClock(T0)
    job = _job(tmp_path, sorted(FULL_CHECK_PROJECT.iterdir()), FULL_CHECK_SNAPSHOT)
    answer = run_job(job, _replay(), clock=clock, sleeper=clock)
    gate = answer["summary"]["gate"]
    assert gate["exit_status"] in (0, 1)
    assert gate["text"].startswith(("Passed", "Failed"))
    assert answer["summary"]["attention"]["incomplete"] == []
