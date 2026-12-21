"""Reference lists on the command line: ``check refs.txt``, ``.docx`` and ``.odt`` files, the
list on standard input (``-`` or ``--input-format reflist``), ``--read-as``, lists next to a
manuscript, and the files that are refused or never picked up.

The commands run in-process through the typer application, offline, so no registry is
contacted.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from citeproof import branding
from citeproof.cli.app import build_app
from citeproof.formats.reflist.canonical import PASTED_FILE_NAME, canonical_bytes
from tests.e2e.cli_core.helpers import isolated_env
from tests.support.full_reading import capped_styles, full_reading
from tests.unit.formats_reflist.helpers import APA, docx, odt

pytestmark = pytest.mark.e2e

AS_OF = "2026-12-01"
LIST = "\n".join(APA) + "\n"


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return isolated_env(tmp_path / "home")


def _invoke(
    args: list[str], env: dict[str, str], cwd: Path, mp: pytest.MonkeyPatch, stdin: bytes | None = None
) -> Result:
    mp.chdir(cwd)
    return CliRunner().invoke(build_app(), args, env=env, input=stdin)


def _check(
    cwd: Path, env: dict[str, str], mp: pytest.MonkeyPatch, *args: str, stdin: bytes | None = None
) -> Result:
    return _invoke(
        ["check", *args, "--offline", "--as-of", AS_OF, "--no-color", "--format", "json"], env, cwd, mp, stdin
    )


def _report(folder: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((folder / "citeproof-out" / "report.json").read_text(encoding="utf-8"))
    return data


def _inputs(report: dict[str, Any]) -> list[dict[str, Any]]:
    inputs: list[dict[str, Any]] = report["manifest"]["inputs"]
    return inputs


# ----------------------------------------------------------------------------- files named on the command line
@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("refs.txt", LIST.encode()),
        ("refs.docx", docx(*APA)),
        ("refs.odt", odt(*APA)),
    ],
)
def test_a_named_reference_list_is_checked(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch, name: str, data: bytes
) -> None:
    project = tmp_path / "paper"
    project.mkdir()
    (project / name).write_bytes(data)
    done = _check(project, env, monkeypatch, name)
    assert done.exit_code == 0, done.output
    report = _report(project)
    assert [(i["path"], i["format"]) for i in _inputs(report)] == [(name, "reflist")]
    assert len(report["result"]["records"]) == 3


def test_read_as_sets_the_reading_style(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "paper"
    project.mkdir()
    (project / "refs.docx").write_bytes(docx(*APA))
    detected = _check(project, env, monkeypatch, "refs.docx")
    detected_hash = _report(project)["manifest"]["config_hash"]
    chosen = _check(project, env, monkeypatch, "refs.docx", "--read-as", "APA")
    assert detected.exit_code == 0 and chosen.exit_code == 0, chosen.output
    assert _report(project)["manifest"]["config_hash"] != detected_hash  # the choice is configuration
    wrong = _check(project, env, monkeypatch, "refs.docx", "--read-as", "turabian")
    assert wrong.exit_code == 2 and "--read-as turabian" in wrong.stderr


def test_a_folder_scan_never_picks_up_text_or_word_files(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "paper"
    project.mkdir()
    (project / "refs.bib").write_text(
        "@article{a, title={A title}, author={Doe, Jane}, journal={J}, year={2020}}\n", encoding="utf-8"
    )
    (project / "notes.txt").write_text(LIST, encoding="utf-8")
    (project / "draft.docx").write_bytes(docx(*APA))
    done = _check(project, env, monkeypatch, ".")
    assert done.exit_code == 0, done.output
    assert [i["path"] for i in _inputs(_report(project))] == ["refs.bib"]


def test_a_list_next_to_a_manuscript_is_its_bibliography(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "paper"
    project.mkdir()
    (project / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\\cite{x}\\bibliography{missing}\\end{document}\n",
        encoding="utf-8",
    )
    (project / "refs.txt").write_text(LIST, encoding="utf-8")
    done = _check(project, env, monkeypatch, "main.tex", "refs.txt")
    assert done.exit_code == 0, done.output
    assert sorted(i["path"] for i in _inputs(_report(project))) == ["main.tex", "refs.txt"]
    alone = _check(project, env, monkeypatch, "main.tex")
    assert alone.exit_code == 3 and "missing" in alone.stderr


@pytest.mark.parametrize("name", ["refs.doc", "refs.rtf", "refs.pages"])
def test_old_word_processor_files_are_refused_with_a_way_out(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    project = tmp_path / "paper"
    project.mkdir()
    (project / name).write_bytes(b"\xd0\xcf\x11\xe0 not read")
    done = _check(project, env, monkeypatch, name)
    assert done.exit_code == 3, done.output
    assert "files cannot be read" in done.stderr
    assert "Save the file as .docx, or paste the reference list as text." in done.stderr


# ----------------------------------------------------------------------------- standard input
def test_standard_input_is_stored_in_canonical_form_outside_the_current_folder(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    here = tmp_path / "here"
    here.mkdir()
    raw = ("﻿" + LIST.replace("\n", "\r\n") + "\r\n\r\n").encode()
    done = _check(here, env, monkeypatch, "-", stdin=raw)
    assert done.exit_code == 0, done.output
    report = _report(here)  # the reports go to ./citeproof-out
    [entry] = _inputs(report)
    assert entry["path"] == PASTED_FILE_NAME and entry["format"] == "reflist"
    assert sorted(p.name for p in here.iterdir()) == ["citeproof-out"]  # nothing else written here
    stored = list((Path(env["XDG_CACHE_HOME"]) / "citeproof" / "pasted").glob(f"*/{PASTED_FILE_NAME}"))
    assert len(stored) == 1 and stored[0].read_bytes() == canonical_bytes(LIST) == LIST.encode()


def test_the_same_list_gives_the_same_artifact_and_result_from_stdin_and_from_a_file(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    one = tmp_path / "one"
    one.mkdir()
    piped = _check(one, env, monkeypatch, "-", stdin=LIST.replace("\n", "\r\n").encode())
    assert piped.exit_code == 0, piped.output
    other = tmp_path / "other"
    other.mkdir()
    flag = _check(other, env, monkeypatch, "--input-format", "reflist", stdin=("﻿" + LIST + "\n\n").encode())
    assert flag.exit_code == 0, flag.output
    named = tmp_path / "named"
    named.mkdir()
    (named / PASTED_FILE_NAME).write_bytes(canonical_bytes(LIST))
    from_file = _check(named, env, monkeypatch, PASTED_FILE_NAME)
    assert from_file.exit_code == 0, from_file.output
    reports = [_report(one), _report(other), _report(named)]
    assert len({_inputs(r)[0]["artifact_id"] for r in reports}) == 1
    assert len({r["manifest"]["result_hash"] for r in reports}) == 1


@pytest.mark.parametrize(
    ("args", "stdin", "code", "fragment"),
    [
        (["-"], b"", 3, "standard input is empty"),
        (["-"], b"\r\n \n", 3, "standard input is empty"),
        (["-", "refs.txt"], LIST.encode(), 2, "cannot be combined with other inputs"),
        (["-", "--project-root", "."], LIST.encode(), 2, "--project-root cannot be used"),
        (["--input-format", "bibtex"], LIST.encode(), 2, "a reference list only (reflist)"),
        (["refs.txt", "--input-format", "reflist"], LIST.encode(), 2, "applies to standard input only"),
    ],
)
def test_standard_input_misuse_is_explained(
    tmp_path: Path,
    env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    args: list[str],
    stdin: bytes,
    code: int,
    fragment: str,
) -> None:
    here = tmp_path / "here"
    here.mkdir()
    (here / "refs.txt").write_text(LIST, encoding="utf-8")
    done = _check(here, env, monkeypatch, *args, stdin=stdin)
    assert done.exit_code == code, done.output
    assert fragment in done.stderr


def test_no_store_keeps_no_copy_of_the_list(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    here = tmp_path / "here"
    here.mkdir()
    done = _check(here, env, monkeypatch, "-", "--no-store", stdin=LIST.encode())
    assert done.exit_code == 0, done.output
    assert not (Path(env["XDG_CACHE_HOME"]) / "citeproof" / "pasted").exists()


def test_extract_reads_a_list_from_standard_input(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    here = tmp_path / "here"
    here.mkdir()
    done = _invoke(["extract", "-", "--no-color"], env, here, monkeypatch, LIST.encode())
    assert done.exit_code == 0, done.output
    assert "Extracted 3 references" in done.stdout
    assert (here / "citeproof-out" / "extracted.bib").is_file()


def test_help_names_the_reference_list_inputs(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    done = _invoke(["check", "--help"], env, tmp_path, monkeypatch)
    text = " ".join(done.stdout.split())
    assert branding.PASTE_STYLES in text
    assert "pbpaste | citeproof check -" in text and "--read-as" in text and "--input-format" in text


# ---------------------------------------------------------------------------- edge cases
def test_a_list_over_the_limit_is_refused_before_any_lookup(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    here = tmp_path / "here"
    here.mkdir()
    done = _check(here, env, monkeypatch, "-", "--set", "input.max_reflist_references=2", stdin=LIST.encode())
    assert done.exit_code == 3, done.output
    assert "at most 2 are checked" in done.output


def test_the_summary_names_list_references_and_the_corrected_list(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    with full_reading():
        done = _replay_paste_list(tmp_path, env, monkeypatch)
    assert "Likely fabricated" in done.output, done.output
    assert "Kowalczyk 2022 (6.)" in done.output
    assert str(Path("citeproof-out") / "references.corrected.txt") in done.output
    assert "(your list, with the details found to differ written in)" in done.output


def test_the_summary_says_a_list_is_checked_by_doi_only(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """With every style capped to DOI only, no pasted reference is accused and the summary
    says that no detail is written into the corrected list."""
    with capped_styles():
        done = _replay_paste_list(tmp_path, env, monkeypatch)
    assert "Likely fabricated" not in done.output, done.output
    assert "(your list; checked by DOI only, so no detail is written in)" in done.output
    assert "details found to differ written in" not in done.output


def _replay_paste_list(tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> Result:
    from tests.support.paste_world import PASTE_LIST

    project = tmp_path / "paper"
    project.mkdir()
    (project / "refs.txt").write_text(PASTE_LIST, encoding="utf-8")
    snapshot = Path(__file__).parents[2] / "golden" / "paste_check" / "snapshot.cpsnap"
    return _invoke(
        [
            "check",
            "refs.txt",
            "--replay",
            str(snapshot),
            "--as-of",
            "2026-12-12",
            "--no-color",
            "--format",
            "json,reflist",
        ],
        env,
        project,
        monkeypatch,
    )
