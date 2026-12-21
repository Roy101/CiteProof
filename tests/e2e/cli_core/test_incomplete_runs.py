"""A run that could not check everything says so: unchecked references, unreadable inputs, a
manuscript whose bibliography is missing, malformed keys and unsupported files.

The commands run in-process through the typer application (offline, nothing is written), so
no registry is contacted.
"""

from __future__ import annotations

import ntpath
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from citeproof.cli import common
from citeproof.cli.app import build_app
from citeproof.cli.common import display_message, expand_inputs, find_project_root
from citeproof.errors import InputError
from tests.e2e.cli_core.helpers import BIB, TEX, isolated_env, write_project

pytestmark = pytest.mark.e2e

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
ALL_CLEAR = "No likely fabricated, misidentified, retracted, missing or uncited references."


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return isolated_env(tmp_path / "home")


def invoke(args: list[str], env: dict[str, str], cwd: Path, monkeypatch: pytest.MonkeyPatch) -> Result:
    monkeypatch.chdir(cwd)
    return CliRunner().invoke(build_app(), args, env=env)


def _check(project: Path, env: dict[str, str], mp: pytest.MonkeyPatch, *args: str) -> Result:
    return invoke(["check", *args, "--offline", "--dry-run", "--no-color"], env, project, mp)


# ----------------------------------------------------------------------------- unchecked references
def test_unchecked_references_are_named_and_never_get_the_all_clear(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = write_project(tmp_path / "paper", tex=None, bib=BIB.split("@article{broken2019")[0])
    done = _check(project, env, monkeypatch, "refs.bib")
    assert done.exit_code == 0, done.output
    attention = done.stdout.split("Needs attention", 1)[1]
    assert "Incomplete: 1 of 1 reference could not be checked against the registries" in attention
    assert "unavailable: offline" in attention and "Run without --offline" in attention
    assert ALL_CLEAR not in done.stdout
    assert "but the check is incomplete: 1 of 1 reference not checked against the registries" in done.stdout


def test_fail_on_unchecked_fails_the_gate(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = write_project(tmp_path / "paper", tex=None, bib=BIB.split("@article{broken2019")[0])
    done = _check(project, env, monkeypatch, "refs.bib", "--fail-on-unchecked")
    assert done.exit_code == 1, done.output
    assert "1 of 1 reference not checked against the registries (--fail-on-unchecked)" in done.stdout


# ----------------------------------------------------------------------------- .tex given alone
def test_tex_alone_reads_the_bibliography_it_names(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = write_project(tmp_path / "paper")
    done = _check(project, env, monkeypatch, "main.tex")
    assert "Using refs.bib, the bibliography of main.tex." in done.stderr
    assert "check, 2 references" in done.stdout
    assert "CP-SYN-004" in done.stdout  # broken2019 lacks its journal
    assert done.exit_code == 1


def test_tex_alone_with_a_missing_bibliography_is_an_input_error(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = write_project(tmp_path / "paper", tex=TEX.replace("{refs}", "{nosuchbib}"))
    done = _check(project, env, monkeypatch, "main.tex")
    assert done.exit_code == 3, done.output
    assert "main.tex uses the bibliography nosuchbib.bib, but it was not found next to it" in done.stderr
    assert "citeproof check main.tex refs.bib" in done.stderr


def test_tex_alone_without_any_bibliography_is_an_input_error(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    tex = "\\documentclass{article}\\begin{document}See \\cite{a}.\\end{document}\n"
    project = write_project(tmp_path / "paper", tex=tex)
    done = _check(project, env, monkeypatch, "main.tex")
    assert done.exit_code == 3, done.output
    assert "cites references but names no bibliography" in done.stderr


@pytest.mark.parametrize("fixture", ["tex/arxiv/2403.00032", "tex/corpus/includes"])
def test_folder_with_missing_bibliography_names_the_root_document(
    fixture: str, tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A folder whose main document names a missing bibliography reports that file, not one of
    the files it includes, and does not suggest checking the folder that was just checked."""
    project = tmp_path / "paper"
    shutil.copytree(FIXTURES / fixture, project)
    (project / "refs.bib").unlink(missing_ok=True)
    done = _check(project, env, monkeypatch, ".")
    assert done.exit_code == 3, done.output
    assert "error: main.tex uses the bibliography " in done.stderr
    assert "but it was not found next to it" in done.stderr
    assert "names no bibliography" not in done.stderr
    assert "whole folder" not in done.stderr


def test_tex_alone_uses_its_bbl_file(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = write_project(tmp_path / "paper")
    (project / "refs.bib").unlink()
    (project / "main.bbl").write_text(
        "\\begin{thebibliography}{1}\n\\bibitem{good2020} J. Doe and J. Roe. A Study of Things. "
        "Journal of Studies, 3:1--10, 2020.\n\\end{thebibliography}\n",
        encoding="utf-8",
    )
    done = _check(project, env, monkeypatch, "main.tex")
    assert "Using main.bbl, the bibliography of main.tex." in done.stderr
    assert "check, 1 reference" in done.stdout
    assert "broken2019" in done.stdout  # cited, but not in the .bbl


# ----------------------------------------------------------------------------- missing keys
def test_missing_keys_of_a_multi_key_citation_are_named(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    tex = "\\documentclass{article}\\begin{document}\\cite{good2020,ghost1,ghost2}\\end{document}\n"
    project = write_project(tmp_path / "paper", tex=tex)
    done = _check(project, env, monkeypatch, "refs.bib", "main.tex")
    attention = done.stdout.split("Needs attention", 1)[1].split("\n\n", 1)[0]
    lines = [line.strip() for line in attention.splitlines()]
    assert any(line.startswith("ghost1") and "Missing from the bibliography" in line for line in lines)
    assert any(line.startswith("ghost2") and "Missing from the bibliography" in line for line in lines)
    assert not any(line.startswith("good2020") and "Missing" in line for line in lines)


# ----------------------------------------------------------------------------- unreadable inputs
def test_truncated_bib_is_reported_and_fails(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = write_project(tmp_path / "paper", tex=None, bib="@article{x, title={unterminated")
    done = _check(project, env, monkeypatch, "refs.bib")
    assert done.exit_code == 3, done.output
    assert "Could not read: Block could not be parsed as an entry" in done.stdout
    assert "no references could be read from refs.bib" in done.stderr
    assert ALL_CLEAR not in done.stdout


def test_a_broken_entry_among_good_ones_fails_the_gate(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    bib = BIB.split("@article{broken2019")[0] + "@article{half, title={never closed\n"
    project = write_project(
        tmp_path / "paper", tex=None, bib=bib + BIB.split("\n\n", 1)[0].replace("good", "ok")
    )
    done = _check(project, env, monkeypatch, "refs.bib", "-v")
    assert done.exit_code == 1, done.output
    assert "Could not read" in done.stdout
    assert "1 bibliography entry could not be read" in done.stdout


def test_corrupt_pdf_is_an_input_error_like_extract(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "paper"
    project.mkdir()
    (project / "paper.pdf").write_bytes((FIXTURES / "pdf" / "acm_reference.pdf").read_bytes()[:20000])
    done = _check(project, env, monkeypatch, "paper.pdf")
    assert done.exit_code == 3, done.output
    assert "Could not read" in done.stdout and "The PDF could not be read" in done.stdout
    assert ALL_CLEAR not in done.stdout


def test_key_with_a_line_break_is_a_finding_not_a_crash(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = write_project(
        tmp_path / "paper", tex=None, bib="@article{a\nb, title={X}, author={D, J}, journal={J}, year=2020}\n"
    )
    done = _check(project, env, monkeypatch, "refs.bib")
    assert done.exit_code == 0, done.output
    assert "CP-SYN-012" in done.stdout and "'a\\nb'" in done.stdout


@pytest.mark.parametrize(
    ("name", "fragment"),
    [
        ("nips_2017.sty", ".sty files are not supported inputs"),
        ("plain2.bst", "give it with --style plain2.bst"),
        ("refs.doc", ".doc files cannot be read"),
        ("refs.rtf", ".rtf files cannot be read"),
        ("refs.pages", ".pages files cannot be read"),
    ],
)
def test_unsupported_files_are_refused(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch, name: str, fragment: str
) -> None:
    project = tmp_path / "paper"
    project.mkdir()
    (project / name).write_text("\\def\\leftmargin\n{#1}\n", encoding="utf-8")
    done = _check(project, env, monkeypatch, name)
    assert done.exit_code == 3, done.output
    assert fragment in done.stderr
    if "cannot be read" in fragment:
        assert "Save the file as .docx, or paste the reference list as text." in done.stderr


def test_utf16_bib_says_what_to_do(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "paper"
    project.mkdir()
    (project / "u16.bib").write_bytes(
        "@article{u2020, title={Unicode}, author={Doe, J}, journal={J}, year={2020}}\r\n".encode("utf-16")
    )
    done = _check(project, env, monkeypatch, "u16.bib")
    assert done.exit_code == 3, done.output
    assert "u16.bib is UTF-16 encoded" in done.stderr
    assert "save it with the UTF-8 encoding" in done.stderr


# ----------------------------------------------------------------------------- options and hints
def test_write_baseline_accepts_the_findings(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = write_project(tmp_path / "paper", tex=None)
    monkeypatch.chdir(project)
    done = CliRunner().invoke(
        build_app(), ["check", "refs.bib", "--offline", "--write-baseline", "base.json", "-q"], env=env
    )
    assert done.exit_code == 0, done.output
    assert (project / "base.json").is_file()


@pytest.mark.parametrize("value", ["", " , "])
def test_empty_format_is_a_usage_error(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    project = write_project(tmp_path / "paper", tex=None)
    done = invoke(["check", "refs.bib", "--format", value, "--offline"], env, project, monkeypatch)
    assert done.exit_code == 2
    assert "--format needs at least one format name" in done.stderr


def test_hints_fit_the_error(tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    project = write_project(tmp_path / "paper", tex=None)
    done = invoke(["check", "refs.bib", "--baseline", "nobase.json", "--offline"], env, project, monkeypatch)
    assert done.exit_code == 3
    assert "inputs must lie inside the project folder" not in done.stderr
    assert "Check the file name and its folder" in done.stderr
    cfg = invoke(["check", "refs.bib", "--config", "nope.toml", "--offline"], env, project, monkeypatch)
    assert cfg.exit_code == 2
    assert "Check the path given with --config" in cfg.stderr


def test_messages_are_shown_without_bibtex_braces() -> None:
    assert (
        display_message("Venue of 'he2016' is written as '{CVPR}'.")
        == "Venue of 'he2016' is written as 'CVPR'."
    )
    assert (
        display_message("pages of 'he2016' are '(unknown)'; crossref has '770-778'.")
        == "pages of 'he2016' are missing; crossref has '770-778'."
    )


# ----------------------------------------------------------------------------- project folder
def test_inputs_on_different_drives_are_an_input_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On Windows, os.path.commonpath refuses paths on different drives."""
    project = write_project(tmp_path / "paper", tex=None)
    files = expand_inputs([str(project / "refs.bib")], tmp_path)
    # keep a reference to the real function: on Windows, os.path is ntpath itself
    real_commonpath = ntpath.commonpath
    monkeypatch.setattr(
        common.os.path, "commonpath", lambda _paths: real_commonpath(["C:\\paper", "D:\\bib"])
    )
    with pytest.raises(InputError, match="different drives"):
        find_project_root(files, tmp_path)


def test_a_git_repository_root_is_the_project_folder(tmp_path: Path) -> None:
    """Run from the repository root, SARIF paths stay relative to it (code scanning)."""
    repo = tmp_path / "repo"
    project = write_project(repo / "paper", tex=None)
    (repo / ".git").mkdir()
    files = expand_inputs([str(project / "refs.bib")], repo)
    assert find_project_root(files, repo) == repo.resolve()
    shutil.rmtree(repo / ".git")
    assert find_project_root(files, repo) == project.resolve()


def test_sarif_uri_is_relative_to_the_repository_root(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    repo = tmp_path / "repo"
    write_project(repo / "paper", tex=None)
    (repo / ".git").mkdir()
    done = invoke(
        ["check", "paper/refs.bib", "--offline", "--format", "sarif", "--fail-on", "off"],
        env,
        repo,
        monkeypatch,
    )
    assert done.exit_code == 0, done.output
    sarif = json.loads((repo / "citeproof-out" / "report.sarif").read_text(encoding="utf-8"))
    assert sarif["runs"][0]["artifacts"][0]["location"]["uri"] == "paper/refs.bib"


# ----------------------------------------------------------------------------- style files
def test_style_file_outside_the_project_is_refused(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = write_project(tmp_path / "paper", tex=None)
    (tmp_path / "house.bst").write_text("ENTRY {} {} {}\n", encoding="utf-8")
    done = _check(project, env, monkeypatch, "refs.bib", "--style", str(tmp_path / "house.bst"))
    assert done.exit_code == 3, done.output
    assert "lies outside the project folder" in done.stderr
    missing = _check(project, env, monkeypatch, "refs.bib", "--style", "nope.bst")
    assert missing.exit_code == 3 and "style file nope.bst does not exist" in missing.stderr


def test_style_file_inside_the_project_is_used(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = write_project(tmp_path / "paper", tex=None)
    (project / "styles").mkdir()
    (project / "styles" / "house.bst").write_text("ENTRY {} {} {}\n", encoding="utf-8")
    done = _check(project, env, monkeypatch, "refs.bib", "--style", "styles/house.bst", "--format", "json")
    assert done.exit_code in (0, 1), done.output
    assert "error:" not in done.stderr
    assert "outside the project folder" not in done.output


def test_unknown_style_is_named_in_the_summary(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = write_project(tmp_path / "paper", tex=None)
    done = _check(project, env, monkeypatch, "refs.bib", "--style", "nosuchstyle")
    assert "Style 'nosuchstyle' was not checked" in done.stdout
    assert "'citeproof engines'" in done.stdout


# ----------------------------------------------------------------------------- progress
class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_progress_without_a_terminal_prints_periodic_lines(capsys: pytest.CaptureFixture[str]) -> None:
    clock = _Clock()
    progress = common.Progress(common.Console(), tty=False, clock=clock)
    for done in range(1, 26):
        clock.now += 1.0
        progress(done, 25)
    lines = capsys.readouterr().err.splitlines()
    assert lines == [
        "Looked up 10 of 25 reference records...",
        "Looked up 20 of 25 reference records...",
        "Looked up 25 of 25 reference records.",
    ]
    slow = common.Progress(common.Console(), tty=False, clock=clock)
    clock.now += 31.0
    slow(1, 25)
    assert capsys.readouterr().err == "Looked up 1 of 25 reference records...\n"


def test_progress_on_a_terminal_rewrites_one_line(capsys: pytest.CaptureFixture[str]) -> None:
    progress = common.Progress(common.Console(), tty=True, clock=_Clock())
    progress(1, 2)
    progress(2, 2)
    err = capsys.readouterr().err
    assert err == "\rLooked up 1 of 2 reference records...\rLooked up 2 of 2 reference records...\n"
    quiet = common.Progress(common.Console(quiet=True), tty=True, clock=_Clock())
    quiet(1, 2)
    assert capsys.readouterr().err == ""


# ----------------------------------------------------------------------------- key maps
@pytest.mark.parametrize(
    ("name", "content", "fragment"),
    [
        ("nomap.csv", None, "does not exist"),
        ("rows.csv", "old,new\nonlyone\n", "row 2 needs an old and a new key"),
        ("empty.csv", "old,new\n,new\n", "row 2 has an empty key"),
        (
            "mixed.csv",
            "from,to,key_comparison\na,b,biber_exact\nc,d,bibtex_casefold\n",
            "mixes key comparisons",
        ),
        ("bad.json", "{not json", "is not valid JSON"),
        ("shape.json", "[1, 2]", "expected a migration map"),
        ("latin1.csv", b"old,new\n\xe9,b\n", "is not UTF-8 text"),
    ],
)
def test_invalid_key_maps_say_what_is_wrong(
    tmp_path: Path,
    env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    content: str | bytes | None,
    fragment: str,
) -> None:
    project = write_project(tmp_path / "paper")
    if isinstance(content, bytes):
        (project / name).write_bytes(content)
    elif content is not None:
        (project / name).write_text(content, encoding="utf-8")
    done = invoke(["migrate-keys", "--map", name, "main.tex"], env, project, monkeypatch)
    assert done.exit_code == 3, done.output
    assert fragment in done.stderr
    assert "inputs must lie inside the project folder" not in done.stderr
    assert "Check the file name and its folder" in done.stderr
