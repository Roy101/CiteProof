"""Reference lists in the browser edition's job runner (run here under CPython), and the same
pasted list through every surface: the page's runner, the command line (``check -``) and the
services behind the web pages and the REST API give the same artifact id and result hash."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from citeproof.adapters.clock import FakeClock
from citeproof.browser.runner import JobRequest, run_job, run_job_json
from citeproof.cli.app import build_app
from citeproof.config.models import RunOptions
from citeproof.errors import InputError, UsageError
from citeproof.formats.reflist.canonical import PASTED_FILE_NAME, canonical_bytes
from citeproof.model.enums import RunMode
from citeproof.pipeline.service_impl import LocalServices, RunEnvironment
from tests.browser.test_fetch_transport import T0
from tests.e2e.cli_core.helpers import isolated_env
from tests.support.full_reading import capped_styles, full_reading
from tests.unit.formats_reflist.helpers import APA, docx

LIST = "\n".join(APA) + "\n"
AS_OF = "2026-12-11"
#: Five forms of one paste (CRLF, BOM, final blank lines, non-ASCII text).
PASTES = (
    LIST,
    LIST.replace("\n", "\r\n"),
    "﻿" + LIST,
    LIST + "\n\n\n",
    ("Müller, K. (2020). Über Straßen und Wege. Zeitschrift für Verkehr, 3, 1-9.\n" + LIST).replace(
        "\n", "\r\n"
    ),
)


def _job(tmp: Path, files: dict[str, bytes]) -> Path:
    job = tmp / "job"
    (job / "project").mkdir(parents=True)
    for name, data in files.items():
        target = job / "project" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return job


def _offline(**kwargs: Any) -> JobRequest:
    return JobRequest(command="check", mode="offline", as_of=AS_OF, use_store=False, **kwargs)


def test_a_named_pasted_list_is_read(tmp_path: Path) -> None:
    job = _job(tmp_path, {PASTED_FILE_NAME: canonical_bytes(LIST)})
    clock = FakeClock(T0)
    answer = run_job(job, _offline(reference_lists=(PASTED_FILE_NAME,)), clock=clock, sleeper=clock)
    assert answer["ok"] is True and answer["inputs"] == [PASTED_FILE_NAME]
    assert answer["summary"]["references"] == 3


def test_lists_are_read_only_when_named(tmp_path: Path) -> None:
    bib = b"@article{a, title={A title}, author={Doe, Jane}, journal={J}, year={2020}}\n"
    files = {"refs.bib": bib, "notes.txt": LIST.encode(), "draft.docx": docx(*APA), "paper/more.txt": b"x"}
    clock = FakeClock(T0)
    answer = run_job(_job(tmp_path / "a", files), _offline(), clock=clock, sleeper=clock)
    assert answer["inputs"] == ["refs.bib"]
    named = run_job(
        _job(tmp_path / "b", files), _offline(reference_lists=("draft.docx",)), clock=clock, sleeper=clock
    )
    assert named["inputs"] == ["draft.docx", "refs.bib"]


@pytest.mark.parametrize(
    ("names", "fragment"),
    [
        (["../escape.txt"], "is not a reference list"),
        (["refs.bib"], "is not a reference list"),
        (["absent.txt"], "was not among the files"),
    ],
)
def test_bad_list_names_are_input_errors(tmp_path: Path, names: list[str], fragment: str) -> None:
    job = _job(tmp_path, {"refs.bib": b"@misc{a, title={T}}\n"})
    answer = json.loads(run_job_json(str(job), json.dumps({"mode": "offline", "reference_lists": names})))
    assert answer["ok"] is False and answer["error"]["kind"] == InputError.code
    assert fragment in answer["error"]["message"]


@pytest.mark.parametrize(
    "request_text",
    ['{"reference_lists": "a.txt"}', '{"reference_lists": [1]}', '{"read_as": "turabian"}'],
)
def test_bad_list_requests_are_usage_errors(tmp_path: Path, request_text: str) -> None:
    answer = json.loads(run_job_json(str(tmp_path), request_text))
    assert answer["ok"] is False and answer["error"]["kind"] == UsageError.code


def _snapshot_of(tmp: Path, text: str) -> Path:
    """A snapshot of an offline run of the pasted list (made by the runner itself)."""
    job = _job(tmp, {PASTED_FILE_NAME: canonical_bytes(text)})
    clock = FakeClock(T0)
    answer = run_job(job, _offline(reference_lists=(PASTED_FILE_NAME,)), clock=clock, sleeper=clock)
    assert answer["ok"] is True, answer
    return job / "snapshot.cpsnap"


def _browser(tmp: Path, text: str, snapshot: Path) -> tuple[str, str]:
    job = _job(tmp, {PASTED_FILE_NAME: canonical_bytes(text)})
    shutil.copyfile(snapshot, job / "snapshot-in.cpsnap")
    request = JobRequest(command="check", mode="replay", strict=False, reference_lists=(PASTED_FILE_NAME,))
    answer = run_job(job, request)
    report = json.loads((job / "out" / "report.json").read_text(encoding="utf-8"))
    return str(answer["result_hash"]), str(report["manifest"]["inputs"][0]["artifact_id"])


def _cli(tmp: Path, text: str, snapshot: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
    here = tmp / "cli"
    here.mkdir(parents=True)
    monkeypatch.chdir(here)
    env = isolated_env(tmp / "cli-home")
    done = CliRunner().invoke(
        build_app(),
        ["check", "-", "--replay", str(snapshot), "--format", "json", "--no-color"],
        env=env,
        input=text.encode("utf-8"),
    )
    assert done.exit_code == 0, done.output
    report = json.loads((here / "citeproof-out" / "report.json").read_text(encoding="utf-8"))
    return str(report["manifest"]["result_hash"]), str(report["manifest"]["inputs"][0]["artifact_id"])


def _service(tmp: Path, text: str, snapshot: Path) -> tuple[str, str]:
    """The path of the web pages and the REST API: store the paste, run through the worker."""
    env = RunEnvironment(user_store=tmp / "svc-home" / "store.sqlite")
    services = LocalServices.open(workspace=tmp / "workspace", env=env)
    try:
        pid = services.projects.create_project("paste").project_id
        services.projects.store_paste(pid, text)
        options = RunOptions(
            command="check", mode=RunMode.REPLAY, snapshot=str(snapshot), strict_replay=False
        )
        result = services.worker.wait(services.projects.start_run(pid, options), timeout_s=600)
    finally:
        services.close()
    manifest = result.outcome.manifest
    return manifest.result_hash, manifest.inputs[0].artifact_id


@pytest.mark.parametrize("index", range(len(PASTES)))
def test_the_same_paste_gives_the_same_result_on_every_surface(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, index: int
) -> None:
    text = PASTES[index]
    snapshot = _snapshot_of(tmp_path / "record", text)
    browser = _browser(tmp_path / "browser", text, snapshot)
    cli = _cli(tmp_path, text, snapshot, monkeypatch)
    service = _service(tmp_path, text, snapshot)
    assert browser == cli == service


def test_a_list_over_the_limit_is_refused_by_the_runner(tmp_path: Path) -> None:
    """The default limit (500 references) refuses a longer pasted list before any lookup, with
    the check's own words."""
    many = "\n".join(
        f"{i}. Doe, J. (2020). Title number {i}. Journal, 1, {i}-{i + 1}." for i in range(1, 502)
    )
    job = _job(tmp_path, {PASTED_FILE_NAME: canonical_bytes(many)})
    request = {
        "command": "check",
        "mode": "offline",
        "as_of": AS_OF,
        "use_store": False,
        "reference_lists": [PASTED_FILE_NAME],
    }
    answer = json.loads(run_job_json(str(job), json.dumps(request)))
    assert answer["ok"] is False and answer["error"]["kind"] == InputError.code
    assert "at most 500 are checked at once" in answer["error"]["message"]


def test_a_replayed_list_with_corrections_gives_the_golden_corrected_list(tmp_path: Path) -> None:
    """The browser runner, replaying the ``paste_check`` snapshot (a list with four changed
    references), writes the corrected list of the command line and the service byte for byte:
    the corrected list patches the user's text, so it does not depend on a style renderer. The
    list is read in full (:mod:`tests.support.full_reading`), as the golden is."""
    with full_reading():
        corrected = _replayed_corrected_list(tmp_path)
    from tests.golden.paste_check import scenario as paste_check

    golden = (paste_check.EXPECTED_DIR / "references.corrected.txt").read_bytes()
    assert corrected == golden
    assert paste_check.run_replay().outputs["references.corrected.txt"] == golden


def test_a_replayed_list_checked_by_doi_only_keeps_every_reference_as_given(tmp_path: Path) -> None:
    """With every style capped to DOI only the browser runner writes no detail into the
    corrected list: each reference line is the user's own."""
    from tests.golden.paste_check import scenario as paste_check

    with capped_styles():
        corrected = _replayed_corrected_list(tmp_path).decode("utf-8").splitlines()
    given = (paste_check.PROJECT / "refs.txt").read_text(encoding="utf-8").splitlines()
    assert given[0] == "References"
    assert corrected == given[1:]


def _replayed_corrected_list(tmp_path: Path) -> bytes:
    from tests.golden.paste_check import scenario as paste_check

    others = sorted(set(paste_check.config().providers) - paste_check.PROVIDERS)
    toml = "".join(f"[providers.{name}]\nenabled = false\n" for name in others)
    files = {"refs.txt": (paste_check.PROJECT / "refs.txt").read_bytes(), "citeproof.toml": toml.encode()}
    job = _job(tmp_path, files)
    shutil.copyfile(paste_check.SNAPSHOT, job / "snapshot-in.cpsnap")
    clock = FakeClock(T0)
    request = JobRequest(
        command="check",
        mode="replay",
        as_of=paste_check.AS_OF,
        use_store=False,
        reference_lists=("refs.txt",),
    )
    answer = run_job(job, request, clock=clock, sleeper=clock)
    assert answer["ok"] is True
    return (job / "out" / "references.corrected.txt").read_bytes()


def test_the_page_refuses_a_long_paste_with_the_checks_limit_and_words() -> None:
    """``app.js`` refuses a paste over the default character limit before it copies the text,
    with the words of :func:`citeproof.formats.reflist.limit_problem`."""
    from citeproof.config.models import InputConfig
    from citeproof.formats.reflist import ReflistLimits, limit_problem

    app = (Path(__file__).resolve().parents[2] / "site" / "browser" / "app.js").read_text(encoding="utf-8")
    limit = InputConfig().max_reflist_chars
    assert f"const MAX_PASTE_CHARS = {limit};" in app
    message = limit_problem("x" * (limit + 5), ReflistLimits())
    assert message == (
        f"The list has {limit + 5} characters; at most {limit} are checked at once. "
        "Split it into parts and check each part."
    )
    assert '" are checked at once. Split it into parts and check each part."' in app


def test_the_fallback_board_shows_red_for_likely_fabricated_only() -> None:
    """``app.js`` builds its own count board when a report carries no ``data-code``; red
    ("error") is kept for likely fabricated, as in the web app and the HTML report."""
    import re

    app = (Path(__file__).resolve().parents[2] / "site" / "browser" / "app.js").read_text(encoding="utf-8")
    rows = re.search(r"const VERDICT_ROWS = \[(.*?)\n\];", app, re.S)
    assert rows is not None
    tones = dict(re.findall(r'\["([A-Z_]+)", "([a-z]+)"', rows.group(1)))
    assert tones["ID_POINTS_ELSEWHERE"] == "warning"
    assert [code for code, tone in tones.items() if tone == "error"] == ["LIKELY_FABRICATED"]
