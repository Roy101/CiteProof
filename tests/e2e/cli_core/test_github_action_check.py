"""The ``check`` step of the GitHub Action against the real command, replaying committed snapshots.

The same cases as .github/workflows/action-test.yml, without GitHub: a clean bibliography
passes, a fabricated and a retracted reference fail, and unreachable registries fail only with
fail-on-unchecked. The step's outputs, job summary and annotations are read back from the
files GitHub would read. The last tests run the steps of action.yml itself through bash.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

import pytest
from ruamel.yaml import YAML

import citeproof
from tests.e2e.cli_core.helpers import isolated_env

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

ROOT = Path(__file__).resolve().parents[3]
HELPER = ROOT / "packaging" / "github-action" / "citeproof_action.py"
CLEAN_BIB = Path("tests/golden/extract_pdf_tex/project/refs.bib")
CLEAN_SNAPSHOT = Path("tests/golden/full_check/snapshot.cpsnap")
BAD_BIB = Path("tests/fixtures/e2e/verify_small/refs.bib")
BAD_SNAPSHOT = Path("tests/fixtures/e2e/verify_small/snapshot.cpsnap")
PARTIAL_BIB = Path("tests/fixtures/github-action/partial.bib")


@pytest.fixture(scope="module")
def helper() -> ModuleType:
    spec = importlib.util.spec_from_file_location("citeproof_action_e2e", HELPER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["citeproof_action_e2e"] = module
    spec.loader.exec_module(module)
    return module


def _citeproof() -> str:
    found = shutil.which("citeproof", path=str(Path(sys.executable).parent))
    if found is None:
        pytest.skip("the citeproof program is not installed next to this Python")
    return found


def _workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "repo"
    for rel in (CLEAN_BIB, CLEAN_SNAPSHOT, BAD_BIB, BAD_SNAPSHOT, PARTIAL_BIB):
        (ws / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / rel, ws / rel)
    return ws


def _run(helper: ModuleType, tmp_path: Path, **inputs: str) -> tuple[int, dict[str, str], str, str]:
    ws = _workspace(tmp_path)
    out, summary = tmp_path / "github_output", tmp_path / "step_summary"
    env = {
        **isolated_env(tmp_path / "home"),
        "GITHUB_WORKSPACE": str(ws),
        "GITHUB_OUTPUT": str(out),
        "GITHUB_STEP_SUMMARY": str(summary),
        "CPA_CITEPROOF": _citeproof(),
        **{"CPA_" + k.upper(): v for k, v in inputs.items()},
    }
    code = helper.main(["check"], env)
    values = dict(line.split("=", 1) for line in out.read_text(encoding="utf-8").splitlines())
    return code, values, summary.read_text(encoding="utf-8"), str(ws)


def test_a_clean_bibliography_passes(helper: ModuleType, tmp_path: Path) -> None:
    code, out, summary, ws = _run(
        helper, tmp_path, files=CLEAN_BIB.as_posix(), replay=CLEAN_SNAPSHOT.as_posix(), as_of="2026-12-11"
    )
    assert code == 0
    assert (out["exit-code"], out["result"], out["references"], out["verified"]) == ("0", "passed", "5", "5")
    assert (out["errors"], out["unchecked"], out["snapshot-file"]) == ("0", "0", "")
    assert Path(out["sarif-file"]).is_file() and Path(out["sarif-file"]).is_relative_to(ws)
    assert summary.startswith("### CiteProof check passed")


def test_a_fabricated_reference_fails(
    helper: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, summary, _ = _run(
        helper, tmp_path, files=BAD_BIB.as_posix(), replay=BAD_SNAPSHOT.as_posix(), as_of="2026-12-12"
    )
    assert code == 0  # the step succeeds; "finish" applies the exit status
    assert (out["exit-code"], out["result"], out["errors"], out["needs-attention"]) == (
        "1",
        "failed",
        "3",
        "1",
    )
    log = capsys.readouterr().out.splitlines()
    annotations = [line for line in log if line.startswith(("::error ", "::warning ", "::notice "))]
    # the command's own output ran with workflow commands switched off
    assert sum(line.startswith("::stop-commands::") for line in log) == 1
    assert annotations[0].startswith(f"::error file={BAD_BIB.as_posix()},line=")
    assert any("title=CP-INT-001::" in a for a in annotations)
    assert "| error | CP-INT-001 |" in summary
    assert helper.main(["finish"], {"CPA_EXIT_CODE": out["exit-code"]}) == 1


@pytest.mark.parametrize(("fail_on_unchecked", "exit_code"), [("true", "1"), ("false", "0")])
def test_unreachable_registries_fail_only_with_fail_on_unchecked(
    helper: ModuleType, tmp_path: Path, fail_on_unchecked: str, exit_code: str
) -> None:
    _, out, summary, _ = _run(
        helper,
        tmp_path,
        files=PARTIAL_BIB.as_posix(),
        replay=BAD_SNAPSHOT.as_posix(),
        strict="false",
        fail_on_unchecked=fail_on_unchecked,
        as_of="2026-12-12",
        annotations="false",
    )
    assert (out["exit-code"], out["unchecked"]) == (exit_code, "2")
    assert "2 references could not be checked against the registries" in summary


def test_a_strict_replay_without_the_answers_is_an_error(helper: ModuleType, tmp_path: Path) -> None:
    _, out, summary, _ = _run(
        helper, tmp_path, files=PARTIAL_BIB.as_posix(), replay=BAD_SNAPSHOT.as_posix(), as_of="2026-12-12"
    )
    assert (out["exit-code"], out["result"], out["sarif-file"]) == ("5", "error", "")
    assert summary.startswith("### CiteProof check could not run")


# ----------------------------------------------------------------------------- action.yml
# The composite action itself: its steps run as GitHub runs them (each ``run:`` script through
# ``bash --noprofile --norc -eo pipefail``, a fresh GITHUB_OUTPUT file per step, after a failing
# step only the steps whose condition holds without success() run, ``continue-on-error`` keeps
# a failure from failing the action), with the expressions of action.yml resolved from the
# inputs and the outputs and outcomes of earlier steps. The steps that use other actions are not
# run; their ``if`` and ``with`` are resolved, so the test sees what they would receive, and a
# test may make one of them fail. The install step needs PyPI, so the program of this checkout
# stands in for the one it would install.
_EXPR = re.compile(r"\$\{\{\s*(.*?)\s*\}\}")
_COMPARISON = re.compile(r"([\w.-]+)\s*(==|!=)\s*'([^']*)'")


@dataclass
class ActionRun:
    status: int  # exit status of the action: that of the first failing step, else 0
    outputs: dict[str, str]
    summary: str
    log: str
    ran: list[str]  # ids or names of the steps that ran
    used: dict[str, dict[str, str]]  # resolved ``with`` of the steps that use other actions


def _parse_outputs(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    lines = iter(text.splitlines())
    for line in lines:
        if "<<" in line and ("=" not in line or line.index("<<") < line.index("=")):
            name, delimiter = line.split("<<", 1)
            body: list[str] = []
            for part in lines:
                if part == delimiter:
                    break
                body.append(part)
            values[name] = "\n".join(body)
        elif line:
            name, value = line.split("=", 1)
            values[name] = value
    return values


def _run_action(tmp_path: Path, failing: frozenset[str] = frozenset(), **given: str) -> ActionRun:
    action = YAML(typ="safe").load((ROOT / "action.yml").read_text(encoding="utf-8"))
    ws = _workspace(tmp_path)
    inputs = {name: str(spec.get("default", "")) for name, spec in action["inputs"].items()}
    inputs.update({k.replace("_", "-"): v for k, v in given.items()})
    steps: dict[str, dict[str, str]] = {"python": {"python-path": sys.executable}}
    outcomes: dict[str, str] = {}
    summary = tmp_path / "step_summary"

    def value(expr: str) -> str:
        head, _, rest = expr.partition(".")
        if head == "inputs":
            return inputs[rest]
        if head == "steps":
            step_id, _, tail = rest.partition(".")
            if tail == "outcome":
                return outcomes.get(step_id, "")
            kind, _, name = tail.partition(".")
            assert kind == "outputs", expr
            return steps.get(step_id, {}).get(name, "")
        assert expr == "github.action_path", f"expression not understood by the test: {expr}"
        return str(ROOT)

    def resolve(text: str) -> str:
        return _EXPR.sub(lambda m: value(m.group(1)), text)

    def condition(text: str | None, failed: bool) -> bool:
        if text is None:
            return not failed
        inner = _EXPR.fullmatch(text.strip())
        terms = [t.strip() for t in (inner.group(1) if inner else text).split("&&")]
        result = "!cancelled()" in terms or not failed  # success() unless a status function is named
        for term in terms:
            if term == "!cancelled()":
                continue
            match = _COMPARISON.fullmatch(term)
            assert match is not None, f"condition not understood by the test: {text}"
            left, op, literal = match.groups()
            result &= (value(left) == literal) == (op == "==")
        return result

    base = {
        **isolated_env(tmp_path / "home"),
        "GITHUB_WORKSPACE": str(ws),
        "GITHUB_STEP_SUMMARY": str(summary),
        "RUNNER_TEMP": str(tmp_path / "runner-temp"),
        "GITHUB_ACTION_PATH": str(ROOT),
    }
    status, log, ran, used = 0, [], [], {}
    for index, step in enumerate(action["runs"]["steps"]):
        key = step.get("id") or step["name"]
        if not condition(step.get("if"), status != 0):
            continue
        if "uses" in step:
            used[key] = {k: resolve(str(v)) for k, v in (step.get("with") or {}).items()}
            outcomes[key] = "failure" if key in failing else "success"
            if key in failing and not step.get("continue-on-error") and status == 0:
                status = 1
            continue
        if key == "install":  # needs PyPI: the program of this checkout stands in
            steps["install"] = {"citeproof": _citeproof(), "version": citeproof.__version__}
            continue
        output = tmp_path / f"output-{index}"
        output.touch()
        script = tmp_path / f"step-{index}.sh"
        script.write_text(step["run"], encoding="utf-8")
        env = {
            **base,
            "GITHUB_OUTPUT": str(output),
            **{k: resolve(str(v)) for k, v in (step.get("env") or {}).items()},
        }
        assert step["shell"] == "bash"
        done = subprocess.run(
            ["bash", "--noprofile", "--norc", "-eo", "pipefail", str(script)],  # noqa: S607
            env=env,
            cwd=ws,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        ran.append(key)
        log.append(done.stdout + done.stderr)
        steps[key] = _parse_outputs(output.read_text(encoding="utf-8"))
        outcomes[key] = "success" if done.returncode == 0 else "failure"
        if done.returncode != 0 and status == 0:
            status = done.returncode
    outputs = {name: resolve(spec["value"]) for name, spec in action["outputs"].items()}
    text = summary.read_text(encoding="utf-8") if summary.exists() else ""
    return ActionRun(status, outputs, text, "".join(log), ran, used)


def _bash() -> None:
    if shutil.which("bash") is None or os.name == "nt":
        pytest.skip("runs the bash steps of action.yml on Linux or macOS")


def test_the_action_passes_a_clean_bibliography(tmp_path: Path) -> None:
    _bash()
    got = _run_action(
        tmp_path, files=CLEAN_BIB.as_posix(), replay=CLEAN_SNAPSHOT.as_posix(), as_of="2026-12-11"
    )
    assert got.status == 0, got.log
    assert got.ran == ["check", "Apply the result"]
    out = got.outputs
    assert (out["exit-code"], out["result"], out["references"], out["verified"]) == ("0", "passed", "5", "5")
    assert (out["errors"], out["needs-attention"], out["unchecked"]) == ("0", "0", "0")
    assert out["citeproof-version"] == citeproof.__version__
    assert re.fullmatch(r"[0-9a-f]{64}", out["result-hash"])
    for name in ("sarif-file", "json-file", "html-file"):
        assert Path(out[name]).is_file(), name
    assert out["snapshot-file"] == ""  # a replay records no new snapshot
    # no code scanning upload by default; the reports are kept as the default artifact
    assert set(got.used) == {"python", "artifact"}
    assert got.used["artifact"]["name"] == "citeproof-report"
    assert got.used["artifact"]["path"] == out["report-dir"]
    assert got.used["python"]["update-environment"] == "False"
    assert got.summary.startswith("### CiteProof check passed\n\nExit status 0: ")
    assert "| 5 | 5 | 0 | 0 | 0 |" in got.summary
    assert "The reports are in the workflow artifact `citeproof-report`." in got.summary


def test_the_action_fails_with_the_status_of_the_check_and_uploads_sarif(tmp_path: Path) -> None:
    _bash()
    got = _run_action(
        tmp_path,
        files=BAD_BIB.as_posix(),
        replay=BAD_SNAPSHOT.as_posix(),
        as_of="2026-12-12",
        sarif="true",
        artifact_name="",
    )
    assert got.status == 1, got.log
    assert got.ran == ["check", "Apply the result"]  # the reports were kept before it failed
    assert (got.outputs["exit-code"], got.outputs["result"], got.outputs["errors"]) == ("1", "failed", "3")
    upload = got.used["sarif"]
    assert upload == {"sarif_file": got.outputs["sarif-file"], "category": "citeproof"}
    assert Path(upload["sarif_file"]).is_file()
    assert "artifact" not in got.used  # artifact-name is empty
    # code scanning shows the findings, so the step adds no annotations of its own
    assert not re.search(r"^::(error|warning|notice) file=", got.log, re.M)
    assert "::error title=CiteProof::citeproof check exited with status 1: a finding" in got.log
    assert "| error | CP-INT-001 |" in got.summary


def test_an_unchecked_reference_fails_the_action_by_default(tmp_path: Path) -> None:
    _bash()
    kwargs = {"files": PARTIAL_BIB.as_posix(), "replay": BAD_SNAPSHOT.as_posix(), "strict": "false"}
    default = _run_action(tmp_path / "default", as_of="2026-12-12", **kwargs)
    allowed = _run_action(tmp_path / "allowed", as_of="2026-12-12", fail_on_unchecked="false", **kwargs)
    assert (default.status, default.outputs["unchecked"]) == (1, "2"), default.log
    assert "This fails the check (fail-on-unchecked)." in default.summary
    assert (allowed.status, allowed.outputs["unchecked"]) == (0, "2"), allowed.log
    assert "This does not fail the check" in allowed.summary


def test_an_invalid_input_stops_the_action_before_the_check(tmp_path: Path) -> None:
    _bash()
    got = _run_action(
        tmp_path, files=CLEAN_BIB.as_posix(), replay=CLEAN_SNAPSHOT.as_posix(), fail_on="sometimes"
    )
    assert got.status == 2
    assert got.ran == ["check"]  # neither the uploads nor the final step run
    assert got.used == {"python": got.used["python"]}
    assert got.outputs["exit-code"] == ""
    assert "::error title=CiteProof action::input fail-on: use error, warning, info, off" in got.log
    assert "$ " not in got.log  # nothing was started


def test_the_uploaded_sarif_carries_the_category_of_the_input(tmp_path: Path) -> None:
    # code scanning takes the category from runs[].automationDetails.id when the file has one
    _bash()
    got = _run_action(
        tmp_path,
        files=BAD_BIB.as_posix(),
        replay=BAD_SNAPSHOT.as_posix(),
        as_of="2026-12-12",
        sarif="true",
        sarif_category="paper-a",
    )
    sarif = json.loads(Path(got.used["sarif"]["sarif_file"]).read_bytes())
    assert [r["automationDetails"]["id"] for r in sarif["runs"]] == ["paper-a/"]
    assert got.used["sarif"]["category"] == "paper-a"


@pytest.mark.parametrize("check_passes", [True, False])
def test_a_failed_upload_keeps_the_reports_and_the_result_of_the_check(
    tmp_path: Path, check_passes: bool
) -> None:
    _bash()
    bib, snapshot, as_of = (
        (CLEAN_BIB, CLEAN_SNAPSHOT, "2026-12-11") if check_passes else (BAD_BIB, BAD_SNAPSHOT, "2026-12-12")
    )
    got = _run_action(
        tmp_path,
        failing=frozenset({"sarif"}),
        files=bib.as_posix(),
        replay=snapshot.as_posix(),
        as_of=as_of,
        sarif="true",
    )
    assert "artifact" in got.used  # the reports are kept all the same
    assert got.ran == ["check", "Apply the result"]
    assert "::error title=CiteProof::the upload to code scanning failed" in got.log
    if check_passes:
        assert got.status == 1 and got.outputs["exit-code"] == "0"
    else:
        assert got.status == 1 and "citeproof check exited with status 1" in got.log


@pytest.mark.parametrize(("fail_on_unchecked", "exit_code"), [("true", "1"), ("false", "0")])
def test_an_unreadable_reference_is_not_counted_as_unchecked(
    helper: ModuleType, tmp_path: Path, fail_on_unchecked: str, exit_code: str
) -> None:
    # As the CLI's --fail-on-unchecked ("1 of 5 references not checked"): the two references it
    # could not read are never looked up and are reported as findings (CP-EXT-004) instead.
    ws = tmp_path / "repo"
    ws.mkdir()
    shutil.copyfile(ROOT / "tests/golden/paste_check/project/refs.txt", ws / "refs.txt")
    shutil.copyfile(ROOT / "tests/golden/paste_check/snapshot.cpsnap", ws / "snapshot.cpsnap")
    out, summary = tmp_path / "github_output", tmp_path / "step_summary"
    env = {
        **isolated_env(tmp_path / "home"),
        "GITHUB_WORKSPACE": str(ws),
        "GITHUB_OUTPUT": str(out),
        "GITHUB_STEP_SUMMARY": str(summary),
        "CPA_CITEPROOF": _citeproof(),
        "CPA_FILES": "refs.txt",
        "CPA_REPLAY": "snapshot.cpsnap",
        "CPA_STRICT": "false",
        "CPA_FAIL_ON": "off",
        "CPA_FAIL_ON_UNCHECKED": fail_on_unchecked,
        "CPA_ANNOTATIONS": "false",
        "CPA_AS_OF": "2026-12-12",
    }
    assert helper.main(["check"], env) == 0
    values = dict(line.split("=", 1) for line in out.read_text(encoding="utf-8").splitlines())
    text = summary.read_text(encoding="utf-8")
    assert (values["exit-code"], values["unchecked"]) == (exit_code, "1"), text
    assert "1 reference could not be checked against the registries" in text
    assert "2 references could not be read, so they were not looked up" in text
    if exit_code == "1":
        assert "This fails the check (fail-on-unchecked)." in text
    else:
        assert "This does not fail the check" in text and "This fails the check" not in text


def test_a_file_name_starting_with_a_dash_is_checked_as_a_file(helper: ModuleType, tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    shutil.copyfile(ROOT / CLEAN_BIB, ws / "--out=injected.bib")
    out, summary = tmp_path / "github_output", tmp_path / "step_summary"
    env = {
        **isolated_env(tmp_path / "home"),
        "GITHUB_WORKSPACE": str(ws),
        "GITHUB_OUTPUT": str(out),
        "GITHUB_STEP_SUMMARY": str(summary),
        "CPA_CITEPROOF": _citeproof(),
        "CPA_FILES": "*.bib",
        "CPA_REPLAY": CLEAN_SNAPSHOT.as_posix(),
        "CPA_AS_OF": "2026-12-11",
    }
    assert helper.main(["check"], env) == 0
    values = dict(line.split("=", 1) for line in out.read_text(encoding="utf-8").splitlines())
    assert values["exit-code"] == "0" and values["references"] == "5"
    assert not (ws / "injected.bib").exists()
    assert Path(values["report-dir"]) == ws / "citeproof-out"
