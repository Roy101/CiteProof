"""Zero-configuration use, the terminal summary, colour handling and the help texts, run
in-process through the typer application."""

from __future__ import annotations

import io
import json
import re
import sys
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner, Result

from citeproof.branding import TAGLINE_ASCII, TAGLINE_TERMINAL
from citeproof.cli.app import COMMAND_MODULES, build_app, registered_modules
from citeproof.cli.common import (
    Console,
    GlobalOptions,
    color_enabled,
    configure_stdio,
    expand_inputs,
    find_project_root,
    prepare_run,
)
from citeproof.errors import InputError, UsageError
from citeproof.model.enums import RunMode
from tests.e2e.cli_core.helpers import BIB, isolated_env, write_project

pytestmark = pytest.mark.e2e

ANSI = re.compile(r"\x1b\[[0-9;]*m")


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return isolated_env(tmp_path / "home")


def invoke(args: list[str], env: dict[str, str]) -> Result:
    return CliRunner().invoke(build_app(), args, env=env)


# ----------------------------------------------------------------------------- zero configuration
def test_folder_input_just_works(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = write_project(tmp_path / "my paper")
    (project / "notes.txt").write_text("not an input", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    result = invoke(["check", "my paper", "--offline", "--fail-on", "off"], env)
    assert result.exit_code == 0, result.output
    # the reports go next to the inputs, as JSON and HTML by default
    out = project / "citeproof-out"
    assert sorted(p.name for p in out.iterdir()) == ["evidence.json", "report.html", "report.json"]
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert sorted(a["path"] for a in report["manifest"]["inputs"]) == ["main.tex", "refs.bib"]
    assert report["manifest"]["mode"] == "offline"
    assert (project / ".citeproof" / "project.sqlite").is_file()
    assert "report.html" in result.stdout


def test_summary_leads_with_what_needs_attention(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    tex = "\\documentclass{article}\\begin{document}\\cite{good2020} \\cite{ghost2018}\\end{document}\n"
    project = write_project(tmp_path / "paper", tex=tex)
    monkeypatch.chdir(project)
    result = invoke(["check", ".", "--offline", "--no-store", "--dry-run", "--no-color"], env)
    assert result.exit_code == 1  # the missing journal is an error
    out = result.stdout
    assert out.index("Needs attention") < out.index("References  ") < out.index("Findings")
    assert re.search(r"ghost2018\s+Missing from the bibliography", out)
    assert "Never cited (1): broken2019" in out
    assert "Errors (1)" in out and "CP-SYN-004" in out
    assert "none written (--dry-run)" in out
    # the gate line closes the summary; only the closing line of citeproof.branding follows
    last, gate = out.rstrip().splitlines()[-1], out.rstrip().splitlines()[-3]
    assert last in {TAGLINE_TERMINAL, TAGLINE_ASCII}
    assert gate.endswith("(exit status 1).")
    assert not ANSI.search(out)


def test_verbose_lists_every_reference_and_finding(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = write_project(tmp_path / "paper")
    monkeypatch.chdir(project)
    result = invoke(["check", "refs.bib", "--offline", "--no-store", "--dry-run", "-v"], env)
    assert "good2020" in result.stdout and "broken2019" in result.stdout
    assert "CP-INT-014" in result.stdout  # an info finding, hidden from the default summary
    assert "result_hash " in result.stdout


def test_quiet_prints_only_errors(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = write_project(tmp_path / "paper")
    monkeypatch.chdir(project)
    ok = invoke(["check", "refs.bib", "--offline", "--no-store", "--dry-run", "-q", "--fail-on", "off"], env)
    assert ok.exit_code == 0
    assert ok.stdout == "" and ok.stderr == ""
    failing = invoke(["check", "refs.bib", "--offline", "--no-store", "--dry-run", "--quiet"], env)
    assert failing.exit_code == 1
    assert failing.stdout == ""
    # the gate's verdict is not an error message: no "error:" prefix
    assert failing.stderr.startswith("citeproof: Failed: 1 new finding at or above 'error'"), failing.stderr


def test_outside_the_current_folder_uses_the_inputs_folder(tmp_path: Path) -> None:
    project = write_project(tmp_path / "a" / "paper")
    files = expand_inputs([str(project / "refs.bib")], tmp_path)
    assert find_project_root(files, tmp_path) == project.resolve()
    # a folder with a project configuration is kept as the root
    (tmp_path / "citeproof.toml").write_text("", encoding="utf-8")
    assert find_project_root(files, tmp_path) == tmp_path.resolve()


def test_folder_expansion_skips_hidden_and_report_folders(tmp_path: Path) -> None:
    project = write_project(tmp_path / "p")
    (project / ".git").mkdir()
    (project / ".git" / "x.bib").write_text(BIB, encoding="utf-8")
    (project / "citeproof-out").mkdir()
    (project / "citeproof-out" / "extracted.bib").write_text(BIB, encoding="utf-8")
    (project / "chapters").mkdir()
    (project / "chapters" / "one.TEX").write_text("\\cite{good2020}", encoding="utf-8")
    names = [p.relative_to(project).as_posix() for p in expand_inputs([str(project)], tmp_path)]
    assert names == ["chapters/one.TEX", "main.tex", "refs.bib"]
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(InputError, match="contains no input files"):
        expand_inputs([str(empty)], tmp_path)
    with pytest.raises(UsageError, match="no input given"):
        expand_inputs([], tmp_path)


# ----------------------------------------------------------------------------- run options
def test_prepare_run_builds_the_run_options(tmp_path: Path, env: dict[str, str]) -> None:
    project = write_project(tmp_path / "paper")
    g = GlobalOptions(
        offline=True, as_of="2026-01-31", formats=("sarif", "csv"), sets=("ci.fail_on=warning",)
    )
    prepared = prepare_run("check", ["refs.bib", "main.tex"], g, cwd=project, env=env, self_check=True)
    opts = prepared.request.options
    assert (opts.command, opts.mode, opts.as_of, opts.self_check) == (
        "check",
        RunMode.OFFLINE,
        "2026-01-31",
        True,
    )
    assert prepared.request.paths == ("main.tex", "refs.bib")
    assert prepared.config.report.formats == ("sarif", "csv")
    assert prepared.config.ci.fail_on.value == "warning"
    assert prepared.env.user_store is not None and str(prepared.env.user_store).startswith(
        env["XDG_CACHE_HOME"]
    )


def test_as_of_defaults_to_today_except_in_replay(tmp_path: Path, env: dict[str, str]) -> None:
    project = write_project(tmp_path / "paper")
    online = prepare_run("check", ["refs.bib"], GlobalOptions(), cwd=project, env=env)
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", online.request.options.as_of or "")
    replay = prepare_run("check", ["refs.bib"], GlobalOptions(replay="x.cpsnap"), cwd=project, env=env)
    assert replay.request.options.as_of is None
    assert replay.request.options.mode is RunMode.REPLAY


def test_out_is_relative_to_the_current_folder(tmp_path: Path, env: dict[str, str]) -> None:
    project = write_project(tmp_path / "paper")
    prepared = prepare_run(
        "check", ["paper/refs.bib"], GlobalOptions(out=Path("reports")), cwd=tmp_path, env=env
    )
    assert Path(prepared.config.report.output_dir) == tmp_path / "reports"
    assert prepared.request.project_root == project.resolve()


def test_configured_formats_are_kept(tmp_path: Path, env: dict[str, str]) -> None:
    project = write_project(tmp_path / "paper")
    (project / "citeproof.toml").write_text('[report]\nformats = ["csv"]\n', encoding="utf-8")
    prepared = prepare_run("check", ["refs.bib"], GlobalOptions(), cwd=project, env=env)
    assert prepared.config.report.formats == ("csv",)


def test_global_options_merge() -> None:
    outer = GlobalOptions(offline=True, sets=("a.b=1",), formats=("json",))
    inner = GlobalOptions(sets=("c.d=2",), quiet=True)
    merged = inner.merged(outer)
    assert merged.offline and merged.quiet
    assert merged.sets == ("a.b=1", "c.d=2")
    assert merged.formats == ("json",)


# ----------------------------------------------------------------------------- colour
class _Tty:
    def __init__(self, tty: bool) -> None:
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


def test_colour_only_on_a_terminal_without_no_color() -> None:
    assert color_enabled(_Tty(True), no_color=False, env={})  # type: ignore[arg-type]
    assert not color_enabled(_Tty(False), no_color=False, env={})  # type: ignore[arg-type]
    assert not color_enabled(_Tty(True), no_color=True, env={})  # type: ignore[arg-type]
    # no-color.org: only a non-empty NO_COLOR turns colour off
    assert color_enabled(_Tty(True), no_color=False, env={"NO_COLOR": ""})  # type: ignore[arg-type]
    assert not color_enabled(_Tty(True), no_color=False, env={"NO_COLOR": "1"})  # type: ignore[arg-type]
    assert not color_enabled(_Tty(True), no_color=False, env={"TERM": "dumb"})  # type: ignore[arg-type]


def test_colour_is_always_paired_with_text() -> None:
    console = Console(color=True)
    styled = console.style("Likely fabricated", "error")
    assert ANSI.sub("", styled) == "Likely fabricated"
    assert Console(color=False).style("x", "error") == "x"


# ----------------------------------------------------------------------------- standard streams
def test_redirected_output_ends_lines_with_lf_on_every_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    # Windows gives the standard streams newline=None, which writes every "\n" as "\r\n";
    # newline="\r\n" does the same on any platform.
    raw_out, raw_err = io.BytesIO(), io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw_out, encoding="utf-8", newline="\r\n"))
    monkeypatch.setattr(sys, "stderr", io.TextIOWrapper(raw_err, encoding="utf-8", newline="\r\n"))
    configure_stdio()
    typer.echo('{"a":[1,2]}\n', nl=False)
    typer.echo("note", err=True)
    sys.stdout.flush()
    sys.stderr.flush()
    assert raw_out.getvalue() == b'{"a":[1,2]}\n'
    assert raw_err.getvalue() == b"note\n"


# ----------------------------------------------------------------------------- help
def test_help_has_examples_and_exit_codes(env: dict[str, str]) -> None:
    root = invoke(["--help"], env)
    assert root.exit_code == 0
    assert "citeproof check refs.bib" in root.stdout
    assert "Exit codes: 0 ok" in root.stdout
    for name in ("check", "verify", "replay"):
        sub = invoke([name, "--help"], env)
        assert sub.exit_code == 0, sub.output
        assert "Examples:" in sub.stdout
        for option in (
            "--offline",
            "--replay",
            "--as-of",
            "--dry-run",
            "--no-store",
            "--format",
            "--no-color",
        ):
            assert option in sub.stdout, (name, option)
    check_help = invoke(["check", "--help"], env).stdout
    for option in ("--fail-on", "--baseline", "--write-baseline", "--self-check", "--style"):
        assert option in check_help
    assert "--providers" in invoke(["verify", "--help"], env).stdout
    assert invoke(["--version"], env).stdout.startswith("citeproof ")


def test_core_commands_are_registered() -> None:
    assert {"check", "verify", "replay"} <= set(registered_modules())
    assert registered_modules() == tuple(m for m in COMMAND_MODULES if m in registered_modules())


def test_each_missing_key_of_a_multi_key_citation_is_its_own_finding(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """\\cite{a,b} with both keys missing gives two findings, each carrying its own key (not the
    first key of the group) and no record of another entry; the report summary counts two."""
    tex = (
        "\\documentclass{article}\n\\begin{document}\n\\cite{nokeyA,nokeyB} \\cite{real}\n"
        "\\bibliographystyle{plain}\n\\bibliography{r}\n\\end{document}\n"
    )
    bib = "@article{real,\n  title = {A real paper},\n  author = {Smith, John},\n  journal = {J. Test},\n  year = {2001}\n}\n"
    project = tmp_path / "p"
    project.mkdir()
    (project / "m.tex").write_text(tex, encoding="utf-8")
    (project / "r.bib").write_text(bib, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    result = invoke(["check", "p", "--offline", "--fail-on", "off", "--as-of", "2026-12-14"], env)
    assert result.exit_code == 0, result.output
    report = json.loads((project / "citeproof-out" / "report.json").read_text(encoding="utf-8"))
    missing = [i for i in report["result"]["issues"] if i["rule_id"] == "CP-COV-001"]
    assert sorted((i["key"], i.get("record_id")) for i in missing) == [("nokeyA", None), ("nokeyB", None)]
    assert all(f"'{i['key']}'" in i["message"] for i in missing)
    html = (project / "citeproof-out" / "report.html").read_text(encoding="utf-8")
    start = html.index("Cited but missing from the bibliography")
    row = html[start : html.index("</tr>", start)]
    assert re.search(r">\s*2\s*<", row) and "nokeyA" in row and "nokeyB" in row
