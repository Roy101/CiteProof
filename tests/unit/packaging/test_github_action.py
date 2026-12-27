"""The GitHub Action: action.yml, its self-test workflow and packaging/github-action/citeproof_action.py."""

from __future__ import annotations

import importlib.util
import io
import json
import re
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from ruamel.yaml import YAML

import citeproof

ROOT = Path(__file__).resolve().parents[3]
ACTION = ROOT / "action.yml"
SELF_TEST = ROOT / ".github" / "workflows" / "action-test.yml"
HELPER = ROOT / "packaging" / "github-action" / "citeproof_action.py"
REQUIREMENTS = ROOT / "packaging" / "github-action" / "requirements.txt"

#: branding.color values GitHub accepts (metadata syntax reference).
BRANDING_COLORS = {"white", "black", "yellow", "blue", "green", "orange", "red", "purple", "gray-dark"}


def _yaml(path: Path) -> dict[str, Any]:
    data = YAML(typ="safe").load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


@pytest.fixture(scope="module")
def helper() -> ModuleType:
    spec = importlib.util.spec_from_file_location("citeproof_action", HELPER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["citeproof_action"] = module  # dataclasses resolve their module
    spec.loader.exec_module(module)
    return module


def _steps(data: dict[str, Any]) -> Iterator[dict[str, Any]]:
    if "runs" in data:
        yield from data["runs"]["steps"]
    for job in (data.get("jobs") or {}).values():
        yield from job["steps"]


# ----------------------------------------------------------------------------- version pin
def test_the_action_installs_the_release_of_its_own_commit(helper: ModuleType) -> None:
    action = _yaml(ACTION)
    assert action["inputs"]["version"]["default"] == citeproof.__version__
    assert citeproof.__version__ == helper.ACTION_VERSION


def test_the_docs_name_the_current_release_of_the_action() -> None:
    for page in (ROOT / "docs" / "site" / "pages" / "ci.md", ROOT / "README.md"):
        refs = set(re.findall(r"uses: Roy101/CiteProof@(v[\w.]+)", page.read_text(encoding="utf-8")))
        assert refs == {f"v{citeproof.__version__}"}, (page.name, refs)


# ----------------------------------------------------------------------------- metadata
def test_action_metadata_is_complete() -> None:
    action = _yaml(ACTION)
    assert action["runs"]["using"] == "composite"
    assert action["branding"]["color"] in BRANDING_COLORS
    assert action["branding"]["icon"]
    for name, spec in action["inputs"].items():
        assert re.fullmatch(r"[a-z][a-z0-9-]*", name), name
        assert spec["description"].strip(), name
        assert isinstance(spec.get("default", ""), str), f"{name}: defaults are strings"
    assert [n for n, s in action["inputs"].items() if s.get("required")] == ["files"]
    step_ids = {s.get("id") for s in action["runs"]["steps"]}
    for name, spec in action["outputs"].items():
        ref = re.fullmatch(r"\$\{\{ steps\.([\w-]+)\.outputs\.([\w-]+) \}\}", spec["value"])
        assert ref is not None, name
        assert ref.group(1) in step_ids, name


def test_every_input_reaches_the_helper_or_an_action() -> None:
    action = _yaml(ACTION)
    used: set[str] = set()
    for step in action["runs"]["steps"]:
        text = json.dumps({k: step.get(k) for k in ("env", "with", "if")})
        used |= set(re.findall(r"inputs\.([\w-]+)", text))
        for key, value in (step.get("env") or {}).items():
            ref = re.fullmatch(r"\$\{\{ inputs\.([\w-]+) \}\}", str(value))
            if ref is not None:  # CPA_<INPUT> names the input it carries
                assert key == "CPA_" + ref.group(1).upper().replace("-", "_"), key
    assert used == set(action["inputs"])


def test_no_expression_is_ever_part_of_a_script() -> None:
    """Inputs and outputs reach scripts through environment variables only (script injection)."""
    for path in (ACTION, SELF_TEST):
        for step in _steps(_yaml(path)):
            if "run" in step:
                assert "${{" not in step["run"], (path.name, step.get("name"))
                assert step.get("shell") == "bash", (path.name, step.get("name"))


def test_actions_are_pinned_by_full_commit_hash() -> None:
    for path in (ACTION, SELF_TEST):
        text = path.read_text(encoding="utf-8")
        uses = re.findall(r"^\s*(?:-\s*)?uses:\s*(\S+)(.*)$", text, re.M)
        assert uses
        for ref, comment in uses:
            if ref == "./":
                continue
            assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", ref), ref
            assert re.search(r"#\s*v\d+", comment), f"{ref} needs a version comment"


def test_self_test_is_least_privilege_offline_and_covers_three_systems() -> None:
    wf = _yaml(SELF_TEST)
    assert wf["permissions"] == {"contents": "read"}
    assert set(wf["on"]) == {"push", "pull_request", "workflow_dispatch"}
    job = wf["jobs"]["action"]
    assert job["strategy"]["matrix"]["os"] == ["ubuntu-latest", "macos-latest", "windows-latest"]
    assert job["strategy"]["fail-fast"] is False
    text = SELF_TEST.read_text(encoding="utf-8")
    assert "secrets." not in text and "contact-email" not in text
    for step in _steps(wf):
        if str(step.get("uses", "")).startswith("actions/checkout@"):
            assert step["with"]["persist-credentials"] is False
        if step.get("uses") == "./":
            assert step["with"].get("replay"), step["name"]  # never a live lookup
            assert step["with"].get("wheel"), step["name"]  # the wheel of this commit
            if step["with"].get("strict", "true") != "true":
                assert "unchecked" in step["name"] or "unchecked" in step.get("id", "")


def test_the_release_runs_the_action_with_the_published_package() -> None:
    """After the PyPI upload, the tag's action installs its default version from PyPI (no
    wheel) and checks offline, on the three systems."""
    job = _yaml(ROOT / ".github" / "workflows" / "release.yml")["jobs"]["action"]
    assert job["needs"] == "pypi" and job["if"] == "startsWith(github.ref, 'refs/tags/v')"
    assert job["strategy"]["matrix"]["os"] == ["ubuntu-latest", "macos-latest", "windows-latest"]
    assert "permissions" not in job  # the workflow's contents: read
    local = [s for s in job["steps"] if s.get("uses") == "./"]
    assert len(local) == 1
    given = local[0]["with"]
    assert given["replay"] and "wheel" not in given and "version" not in given
    assert given.get("strict", "true") == "true"


def test_requirements_match_the_lock_file() -> None:
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is not installed")
    argv = [uv, "export", "--locked", "--offline", "--no-dev", "--no-emit-project", "--no-header"]
    done = subprocess.run(
        [*argv, "--format", "requirements-txt"], cwd=ROOT, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout == REQUIREMENTS.read_text(encoding="utf-8"), (
        "regenerate packaging/github-action/requirements.txt with: "
        "uv export --locked --no-dev --no-emit-project --no-header --format requirements-txt "
        "-o packaging/github-action/requirements.txt"
    )


# ----------------------------------------------------------------------------- inputs
@pytest.mark.parametrize(
    ("value", "words"),
    [
        ("refs.bib", ["refs.bib"]),
        ("paper/refs.bib paper/main.tex", ["paper/refs.bib", "paper/main.tex"]),
        ("a.bib\n  b.bib\r\n\tc.bib\n", ["a.bib", "b.bib", "c.bib"]),
        ('"my paper/refs (v2).bib" main.tex', ["my paper/refs (v2).bib", "main.tex"]),
        (r"paper\refs.bib C:\work\x.bib", [r"paper\refs.bib", r"C:\work\x.bib"]),
        ('a"b c"d', ["ab cd"]),
        ("", []),
        ("   \n ", []),
    ],
)
def test_split_words(helper: ModuleType, value: str, words: list[str]) -> None:
    assert helper.split_words(value) == words


def test_an_unclosed_quote_is_an_error(helper: ModuleType) -> None:
    with pytest.raises(helper.ActionInputError, match="not closed"):
        helper.split_words('"refs.bib')


@given(
    words=st.lists(
        st.text(alphabet=st.characters(blacklist_characters='"'), min_size=1).filter(str.strip), max_size=6
    )
)
def test_quoted_words_split_back_to_themselves(helper: ModuleType, words: list[str]) -> None:
    assert helper.split_words(" \n".join(f'"{w}"' for w in words)) == words


@pytest.mark.parametrize("value", ['""', 'refs.bib ""', '" "', '"\t"'])
def test_an_empty_file_name_is_an_error(helper: ModuleType, value: str) -> None:
    # "" names the current folder: the whole repository would be checked
    with pytest.raises(helper.ActionInputError, match="empty file name"):
        helper.split_words(value)


def test_a_name_with_glob_characters_that_exists_is_that_file(helper: ModuleType, tmp_path: Path) -> None:
    (tmp_path / "[draft] refs.bib").write_text("", encoding="utf-8")
    (tmp_path / "d.bib").write_text("", encoding="utf-8")
    assert helper.expand_files(["[draft] refs.bib"], tmp_path) == ["[draft] refs.bib"]
    with pytest.raises(helper.ActionInputError, match="matches no file"):
        helper.expand_files(["[x]*.bib"], tmp_path)


def test_globs_expand_sorted_without_repeats(helper: ModuleType, tmp_path: Path) -> None:
    for name in ("paper/b.bib", "paper/a.bib", "paper/sub/c.bib", "paper/main.tex"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("", encoding="utf-8")
    got = helper.expand_files(["paper/**/*.bib", "paper/a.bib", "paper/main.tex"], tmp_path)
    assert [Path(p).as_posix() for p in got] == [
        "paper/a.bib",
        "paper/b.bib",
        "paper/sub/c.bib",
        "paper/main.tex",
    ]
    with pytest.raises(helper.ActionInputError, match="matches no file"):
        helper.expand_files(["nothing/*.bib"], tmp_path)


def test_glob_matches_use_forward_slashes_and_equal_paths_are_one_file(
    helper: ModuleType, tmp_path: Path
) -> None:
    for name in ("paper/a.bib", "paper/sub/c.bib"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("", encoding="utf-8")
    got = helper.expand_files(["./paper/a.bib", "paper/**/*.bib", "paper/sub/../a.bib"], tmp_path)
    assert got == ["./paper/a.bib", "paper/sub/c.bib"]


def _env(**values: str) -> dict[str, str]:
    return {"CPA_" + k.upper(): v for k, v in values.items()}


def test_check_inputs_defaults(helper: ModuleType, tmp_path: Path) -> None:
    (tmp_path / "refs.bib").write_text("", encoding="utf-8")
    got = helper.read_check_inputs(_env(files="refs.bib"), tmp_path)
    assert got.files == ("refs.bib",)
    assert got.fail_on == "error" and got.fail_on_unchecked is True
    assert got.baseline is None  # the default baseline file does not exist yet
    assert got.formats == ("json", "sarif")
    assert got.replay is None and got.strict is False
    assert got.sarif is False and got.annotations is True and got.summary is True
    assert got.out == (tmp_path / "citeproof-out").resolve()
    argv = helper.check_argv("citeproof", got)
    assert argv == [
        "citeproof",
        "check",
        "--project-root",
        str(tmp_path.resolve()),
        "--out",
        str((tmp_path / "citeproof-out").resolve()),
        "--format",
        "json,sarif",
        "--fail-on",
        "error",
        "--fail-on-unchecked",
        "--no-color",
        "--",
        "refs.bib",
    ]


def test_files_come_after_a_double_dash(helper: ModuleType, tmp_path: Path) -> None:
    # a file a pull request adds may be named like an option (--config=..., --baseline=...)
    (tmp_path / "--out=x.bib").write_text("", encoding="utf-8")
    got = helper.read_check_inputs(_env(files="*.bib", extra_args="--set\nci.x=1"), tmp_path)
    argv = helper.check_argv("cp", got)
    assert argv[-2:] == ["--", "--out=x.bib"]
    assert argv.index("--set") < argv.index("--")


def test_check_inputs_all_set(helper: ModuleType, tmp_path: Path) -> None:
    (tmp_path / ".citeproof").mkdir()
    (tmp_path / ".citeproof" / "baseline.json").write_text("{}", encoding="utf-8")
    env = _env(
        files="refs.bib",
        fail_on="Warning",
        fail_on_unchecked="FALSE",
        formats="html, csv json",
        replay="run.cpsnap",
        as_of="2026-12-11",
        config="ci.toml",
        sarif="true",
        extra_args="--set\nci.fail_on_regression=false\n",
    )
    got = helper.read_check_inputs(env, tmp_path)
    assert got.baseline == str(tmp_path.resolve() / ".citeproof" / "baseline.json")  # used once it exists
    assert got.annotations is False  # code scanning shows the findings
    argv = helper.check_argv("cp", got)
    assert argv[argv.index("--format") + 1] == "json,sarif,html,csv"
    assert argv[argv.index("--fail-on") + 1] == "warning"
    assert "--fail-on-unchecked" not in argv
    assert argv[argv.index("--replay") + 1 :][:2] == ["run.cpsnap", "--strict"]
    assert argv[-5:] == ["--no-color", "--set", "ci.fail_on_regression=false", "--", "refs.bib"]
    assert helper.read_check_inputs({**env, "CPA_BASELINE": "none"}, tmp_path).baseline is None


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"fail_on": "sometimes"}, "input fail-on"),
        ({"fail_on_unchecked": "yes"}, "input fail-on-unchecked"),
        ({"annotations": "maybe"}, "input annotations"),
        ({"as_of": "11/12/2026"}, "input as-of"),
        ({"as_of": "2026-13-45"}, "input as-of"),
        ({"as_of": "\uff12\uff10\uff12\uff16-01-01"}, "input as-of"),
        ({"out": "."}, "input out"),
        ({"sarif_category": "a b"}, "input sarif-category"),
        ({"project_root": "missing"}, "input project-root"),
        ({"files": ""}, "input files"),
        ({"sarif": "true", "project_root": "paper"}, "input sarif"),
        ({"baseline": "accepted.json"}, "input baseline"),
    ],
)
def test_invalid_inputs(helper: ModuleType, tmp_path: Path, values: dict[str, str], message: str) -> None:
    (tmp_path / "paper").mkdir()
    env = _env(**{"files": "refs.bib", **values})
    with pytest.raises(helper.ActionInputError, match=message):
        helper.read_check_inputs(env, tmp_path)


def test_child_env_carries_the_contact_email_but_no_action_input(helper: ModuleType, tmp_path: Path) -> None:
    env = {**_env(files="refs.bib", contact_email="me@example.org"), "PATH": "/bin"}
    got = helper.child_env(env, helper.read_check_inputs(env, tmp_path))
    assert got["CITEPROOF_CONTACT_EMAIL"] == "me@example.org"
    assert got["PATH"] == "/bin" and got["NO_COLOR"] == "1" and got["PYTHONUTF8"] == "1"
    assert not [k for k in got if k.startswith("CPA_")]


@pytest.mark.parametrize("version", ["0.2.4; --index-url x", "latest", "1.0 --pre", "==1.0", "1.0/../x"])
def test_install_accepts_release_numbers_only(helper: ModuleType, version: str) -> None:
    with pytest.raises(helper.ActionInputError, match="input version"):
        helper.install({"CPA_VERSION": version, "RUNNER_TEMP": "/nonexistent"})


def test_install_accepts_a_wheel_file_only(helper: ModuleType, tmp_path: Path) -> None:
    with pytest.raises(helper.ActionInputError, match="input wheel"):
        helper.install({"CPA_WHEEL": str(tmp_path / "citeproof.tar.gz"), "RUNNER_TEMP": str(tmp_path)})


# ----------------------------------------------------------------------------- reports
def _result(level: str, rule: str, uri: str, line: int, **extra: Any) -> dict[str, Any]:
    loc = {
        "physicalLocation": {
            "artifactLocation": {"uri": uri},
            "region": {"startLine": line, "endLine": line + 3},
        }
    }
    return {"level": level, "ruleId": rule, "message": {"text": f"{rule} text"}, "locations": [loc], **extra}


def test_sarif_findings(helper: ModuleType, tmp_path: Path) -> None:
    sarif = {
        "runs": [
            {
                "results": [
                    _result("note", "CP-N", "paper/refs.bib", 9),
                    _result("warning", "CP-W", "paper/refs.bib", 5),
                    _result("error", "CP-E2", "paper/refs.bib", 7),
                    _result("error", "CP-E1", "paper/refs.bib", 7),
                    _result("error", "CP-S", "paper/refs.bib", 1, suppressions=[{"kind": "external"}]),
                    _result("error", "CP-U", "paper/refs.bib", 1, baselineState="unchanged"),
                    _result("error", "CP-A", "paper/refs.bib", 1, baselineState="absent"),
                    _result("error", "CP-NEW", "paper/refs.bib", 2, baselineState="new"),
                    _result("error", "CP-OUT", "../elsewhere.bib", 3),
                    _result("none", "CP-X", "paper/refs.bib", 3),
                ]
            }
        ]
    }
    findings, suppressed = helper.sarif_findings(sarif, tmp_path, tmp_path)
    assert suppressed == 1
    assert [(f.level, f.rule) for f in findings] == [
        ("error", "CP-OUT"),  # outside the workspace: no file
        ("error", "CP-NEW"),
        ("error", "CP-E1"),
        ("error", "CP-E2"),
        ("warning", "CP-W"),
        ("note", "CP-N"),
    ]
    assert findings[0].path is None
    assert findings[1].path == "paper/refs.bib" and (findings[1].line, findings[1].end_line) == (2, 5)


def test_a_project_root_below_the_workspace_prefixes_paths(helper: ModuleType, tmp_path: Path) -> None:
    sarif = {"runs": [{"results": [_result("error", "CP-E", "refs.bib", 4)]}]}
    findings, _ = helper.sarif_findings(sarif, tmp_path / "paper", tmp_path)
    assert findings[0].path == "paper/refs.bib"


def test_report_verdicts_count_publications(helper: ModuleType) -> None:
    report = {
        "result": {
            "metrics": [
                {
                    "key": "verdict_distribution",
                    "population": "original_entries",
                    "breakdown": {"VERIFIED": 7},
                },
                {
                    "key": "verdict_distribution",
                    "population": "unique_publications",
                    "breakdown": {"VERIFIED": 5, "UNRESOLVED": 1, "NOT_CHECKED": 1, "LIKELY_FABRICATED": 2},
                },
            ]
        }
    }
    facts = helper.RunFacts(exit_code=1, verdicts=helper.report_verdicts(report))
    assert (facts.references, facts.verified, facts.unchecked, facts.needs_attention) == (9, 5, 2, 2)


# ----------------------------------------------------------------------------- GitHub files
def test_escaping_follows_the_actions_toolkit(helper: ModuleType) -> None:
    assert helper.escape_data("100% a\r\nb:c,d") == "100%25 a%0D%0Ab:c,d"
    assert helper.escape_property("a%:b,c\n") == "a%25%3Ab%2Cc%0A"


@given(value=st.text())
def test_escaped_properties_cannot_end_a_command(helper: ModuleType, value: str) -> None:
    out = helper.escape_property(value)
    assert not set(out) & {":", ",", "\r", "\n"}
    unescaped = out.replace("%2C", ",").replace("%3A", ":").replace("%0A", "\n").replace("%0D", "\r")
    assert unescaped.replace("%25", "%") == value


def test_annotations_are_capped_per_level(helper: ModuleType) -> None:
    findings = [helper.Finding("error", f"CP-{i}", "m", "refs.bib", i + 1, i + 2) for i in range(12)]
    findings.append(helper.Finding("note", "CP-N", "a, b: c", None, None, None))
    lines, left_out = helper.annotation_lines(findings)
    assert left_out == 2
    assert lines[0] == "::error file=refs.bib,line=1,endLine=2,title=CP-0::m"
    assert lines[-1] == "::notice title=CP-N::a, b: c"
    assert len(lines) == 11


def test_outputs_with_line_breaks_use_a_delimiter(helper: ModuleType) -> None:
    buf = io.StringIO()
    helper.write_outputs(buf, {"a": "1", "b": "x\ny"})
    text = buf.getvalue().splitlines()
    assert text[0] == "a=1"
    assert text[1].startswith("b<<CITEPROOF_") and text[2:4] == ["x", "y"]
    assert text[4] == text[1].split("<<", 1)[1]


def test_summary_cells_cannot_break_the_table_or_inject_html(helper: ModuleType) -> None:
    assert helper.md_cell("a | b <img src=x> `c` &\n d") == "a \\| b &lt;img src=x&gt; \\`c\\` &amp; d"
    assert len(helper.md_cell("x" * 1000)) == helper.SUMMARY_MESSAGE_CHARS
    # an escaped separator in the text stays inside the cell; links and emphasis do not render
    assert helper.md_cell("a \\| b") == "a \\\\\\| b"
    assert helper.md_cell("[x](https://e.example) ![i](y) *e* _u_ ~s~") == (
        "\\[x\\]\\(https://e.example\\) \\!\\[i\\]\\(y\\) \\*e\\* \\_u\\_ \\~s\\~"
    )


@given(st.text(max_size=80))
def test_a_summary_cell_has_no_unescaped_separator(helper: ModuleType, value: str) -> None:
    cell = helper.md_cell(value)
    # every | is preceded by an odd number of backslashes
    for i, ch in enumerate(cell):
        if ch == "|":
            run = len(cell[:i]) - len(cell[:i].rstrip("\\"))
            assert run % 2 == 1


def test_summary_of_a_failed_run(helper: ModuleType, tmp_path: Path) -> None:
    inputs = helper.read_check_inputs(_env(files="refs.bib"), tmp_path)
    facts = helper.RunFacts(
        exit_code=1,
        findings=[helper.Finding("error", "CP-INT-001", "'x' likely fabricated", "refs.bib", 3, 9)],
        verdicts={"VERIFIED": 2, "LIKELY_FABRICATED": 1, "UNRESOLVED": 1},
        result_hash="ab" * 32,
        version="0.2.4",
        mode="online",
    )
    md = helper.summary_markdown(facts, inputs, "citeproof-report")
    assert md.startswith("### CiteProof check failed\n")
    assert "| 4 | 2 | 0 | 1 | 1 |" in md
    assert "1 reference could not be checked" in md and "This fails the check" in md
    # a check that passed despite fail-on-unchecked never says it failed
    passed = helper.summary_markdown(
        helper.RunFacts(exit_code=0, verdicts={"VERIFIED": 1, "NOT_CHECKED": 1}), inputs, ""
    )
    assert "This fails the check" not in passed
    assert "Findings: 1 error, 0 warnings, 0 notes. Fail-on level: error." in md
    assert "| error | CP-INT-001 | refs.bib:3 | 'x' likely fabricated |" in md
    assert "CiteProof 0.2.4 · mode online · result hash `abababababababab`" in md


def test_summary_of_a_run_that_could_not_start(helper: ModuleType, tmp_path: Path) -> None:
    inputs = helper.read_check_inputs(_env(files="refs.bib"), tmp_path)
    md = helper.summary_markdown(helper.RunFacts(exit_code=3), inputs, "")
    assert md.startswith("### CiteProof check could not run\n\nExit status 3: an input cannot be processed")
    assert "Findings" not in md and "artifact" not in md


@pytest.mark.parametrize(
    ("raw", "code"), [("0", 0), ("1", 1), ("5", 5), ("", 70), ("x", 70), ("-9", 137), ("-15", 143)]
)
def test_finish_exits_with_the_status_of_the_check(helper: ModuleType, raw: str, code: int) -> None:
    assert helper.main(["finish"], {"CPA_EXIT_CODE": raw}) == code


def test_finish_names_a_signal(helper: ModuleType, capsys: pytest.CaptureFixture[str]) -> None:
    assert helper.main(["finish"], {"CPA_EXIT_CODE": "-9"}) == 137
    assert "terminated by signal 9" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("exit_code", "sarif", "artifact", "code"),
    [
        ("0", "failure", "success", 1),
        ("0", "success", "failure", 1),
        ("1", "failure", "", 1),
        ("0", "", "", 0),
    ],
)
def test_finish_reports_a_failed_upload(
    helper: ModuleType,
    capsys: pytest.CaptureFixture[str],
    exit_code: str,
    sarif: str,
    artifact: str,
    code: int,
) -> None:
    env = {"CPA_EXIT_CODE": exit_code, "CPA_SARIF_OUTCOME": sarif, "CPA_ARTIFACT_OUTCOME": artifact}
    assert helper.main(["finish"], env) == code
    log = capsys.readouterr().out
    assert ("upload to code scanning failed" in log) == (sarif == "failure")
    assert ("upload of the report artifact failed" in log) == (artifact == "failure")


def test_the_sarif_category_names_the_analysis(helper: ModuleType, tmp_path: Path) -> None:
    sarif = tmp_path / "report.sarif"
    sarif.write_text(
        '{"version": "2.1.0", "runs": [{"automationDetails": {"id": "citeproof/check/"}, "results": []}]}',
        encoding="utf-8",
    )
    helper.set_sarif_category(sarif, "paper-a")
    assert json.loads(sarif.read_bytes())["runs"][0]["automationDetails"]["id"] == "paper-a/"


def test_unreadable_references_are_not_unchecked(helper: ModuleType) -> None:
    report = {
        "result": {
            "verifications": [
                {"verdict": "NOT_CHECKED", "read_tier": "unreadable", "coverage": []},
                {
                    "verdict": "NOT_CHECKED",
                    "read_tier": "readable",
                    "coverage": [{"provider": "crossref", "unavailable_reason": "rate_limited"}],
                },
                {"verdict": "VERIFIED", "read_tier": "readable", "coverage": []},
            ]
        }
    }
    unreadable, reasons = helper.report_coverage(report)
    assert (unreadable, reasons) == (1, ("rate-limited",))
    facts = helper.RunFacts(
        exit_code=1, verdicts={"NOT_CHECKED": 2, "VERIFIED": 1}, unreadable=unreadable, unavailable=reasons
    )
    assert facts.unchecked == 1


def test_unknown_step_is_a_usage_error(helper: ModuleType) -> None:
    assert helper.main(["deploy"], {}) == 2
    assert helper.main([], {}) == 2


def test_program_output_cannot_issue_workflow_commands(
    helper: ModuleType, capfd: pytest.CaptureFixture[str]
) -> None:
    code = helper.run([sys.executable, "-c", "print('::error::injected')"])
    assert code == 0
    out = capfd.readouterr().out.splitlines()
    stop = next(i for i, line in enumerate(out) if line.startswith("::stop-commands::"))
    token = out[stop].split("::stop-commands::", 1)[1]
    assert re.fullmatch(r"[0-9a-f]{32}", token)
    assert out[stop + 1].startswith("$ ")  # the logged command line names input paths
    assert out[stop + 2] == "::error::injected"
    assert out[-1] == f"::{token}::"


def test_the_log_is_written_in_utf8(helper: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    """A finding that quotes a non-ASCII author name must not stop the step on a runner whose
    pipes default to a legacy code page (``-I`` ignores ``PYTHONIOENCODING``)."""
    raw = io.BytesIO()
    legacy = io.TextIOWrapper(raw, encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", legacy)
    helper.utf8_streams()
    print("::error title=CP-META-002::Gödel, Erdős, Dvořák …")
    sys.stdout.flush()
    assert "Erdős, Dvořák …" in raw.getvalue().decode("utf-8")


# ----------------------------------------------------------------------------- fixture
def _entries(bib: str) -> list[str]:
    """The ``@type{...}`` blocks of a BibTeX file, as written."""
    return ["@" + block.rstrip() for block in re.split(r"^@", bib, flags=re.M)[1:]]


def test_the_outage_fixture_is_a_verbatim_subset_of_the_recorded_one() -> None:
    """partial.bib replays verify_small's snapshot; it must keep that file's exact entries so
    that the recorded answers match and only the left-out lookups are missing."""
    fixtures = ROOT / "tests" / "fixtures"
    full = _entries((fixtures / "e2e" / "verify_small" / "refs.bib").read_text(encoding="utf-8"))
    part = _entries((fixtures / "github-action" / "partial.bib").read_text(encoding="utf-8"))
    assert len(part) == 5  # the @string and four of the six entries
    assert set(part) <= set(full)
    assert len(full) - len(part) == 2
