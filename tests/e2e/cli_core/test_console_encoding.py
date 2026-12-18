"""Terminal output on consoles and pipes whose encoding is not UTF-8.

A Windows console or pipe often uses a code page such as cp1252, and a POSIX shell with
``LANG=C`` may use ASCII. The command must still succeed there: characters the stream cannot
encode are replaced in the terminal output, the tagline falls back to its plain form, and the
report files stay UTF-8 and byte-identical to a run on a UTF-8 terminal.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from citeproof import __version__
from citeproof.cli.app import TAGLINE, TAGLINE_ASCII
from tests.e2e.cli_core.helpers import isolated_env

pytestmark = [pytest.mark.e2e]

ENCODINGS = ("cp1252", "ascii")

#: Two copies of one work whose keys, names and title are not ASCII.
NON_ASCII_BIB = """@article{Gödel1931,
  author = {Gödel, Kurt and Erdős, Paul},
  title = {Über formal unentscheidbare Sätze — eine Übersicht ♥},
  journal = {Monatshefte für Mathematik},
  year = {1931}
}

@article{Erdős♥1931,
  author = {Gödel, Kurt and Erdős, Paul},
  title = {Über formal unentscheidbare Sätze — eine Übersicht ♥},
  journal = {Monatshefte für Mathematik},
  year = {1931}
}
"""


def _run(args: list[str], *, cwd: Path, home: Path, encoding: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, "-m", "citeproof", *args],
        cwd=cwd,
        env=isolated_env(home, {"PYTHONIOENCODING": encoding, "NO_COLOR": "1"}),
        capture_output=True,
        timeout=300,
        check=False,
    )


def _assert_no_traceback(done: subprocess.CompletedProcess[bytes]) -> None:
    err = done.stderr.decode("utf-8", "replace")
    assert "Traceback" not in err and "UnicodeEncodeError" not in err, err


@pytest.mark.parametrize("encoding", ENCODINGS)
def test_version_uses_the_plain_tagline(tmp_path: Path, encoding: str) -> None:
    done = _run(["--version"], cwd=tmp_path, home=tmp_path / "home", encoding=encoding)
    _assert_no_traceback(done)
    assert done.returncode == 0
    assert done.stdout.decode("ascii").splitlines() == [f"citeproof {__version__}", TAGLINE_ASCII]


def test_version_keeps_the_heart_on_utf8(tmp_path: Path) -> None:
    done = _run(["--version"], cwd=tmp_path, home=tmp_path / "home", encoding="utf-8")
    assert done.returncode == 0
    assert done.stdout.decode("utf-8").splitlines() == [f"citeproof {__version__}", TAGLINE]


@pytest.mark.parametrize("encoding", ENCODINGS)
def test_root_help_ends_with_the_plain_tagline(tmp_path: Path, encoding: str) -> None:
    done = _run(["--help"], cwd=tmp_path, home=tmp_path / "home", encoding=encoding)
    _assert_no_traceback(done)
    assert done.returncode == 0
    assert done.stdout.decode("ascii").rstrip().splitlines()[-1].strip() == TAGLINE_ASCII


@pytest.fixture(scope="module")
def utf8_report(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    """``report.json`` of the non-ASCII project checked on a UTF-8 terminal."""
    root = tmp_path_factory.mktemp("utf8")
    project = root / "project"
    project.mkdir()
    (project / "refs.bib").write_text(NON_ASCII_BIB, encoding="utf-8", newline="\n")
    done = _run(_check_args(), cwd=project, home=root / "home", encoding="utf-8")
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    text = done.stdout.decode("utf-8")
    assert "Gödel1931" in text and "Erdős♥1931" in text
    return (project / "out" / "report.json").read_bytes()


def _check_args() -> list[str]:
    return [
        "check",
        "refs.bib",
        "--offline",
        "--no-store",
        "--verbose",
        "--as-of",
        "2026-12-11",
        "--out",
        "out",
    ]


@pytest.mark.parametrize("encoding", ENCODINGS)
def test_check_prints_non_ascii_keys(tmp_path: Path, encoding: str, utf8_report: bytes) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "refs.bib").write_text(NON_ASCII_BIB, encoding="utf-8", newline="\n")
    done = _run(_check_args(), cwd=project, home=tmp_path / "home", encoding=encoding)
    _assert_no_traceback(done)
    assert done.returncode == 0
    text = done.stdout.decode(encoding, "replace")
    assert "Not checked" in text
    assert "del1931" in text and "refs.bib:1:1" in text
    if encoding == "cp1252":
        assert "Gödel1931" in text
    assert (project / "out" / "report.json").read_bytes() == utf8_report
