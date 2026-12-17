"""The committed ``.bbl`` fixtures are what the installed BibTeX and biber produce.

Runs BibTeX with every official style on ``bibtex/sample.bib`` and biber on the biblatex
document, in temporary directories, and checks the output bytes equal the fixtures, so the
decoded-text and field-equality tests describe current TeX Live output. Skips cleanly when
the tools are not installed.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from citeproof.formats.bbl.thebibliography import read_bbl
from tests.support.engines import engine_missing
from tests.unit.formats_bbl.fixtures import ALL_STYLES, BIBLATEX, BIBTEX, CITED, style_bbl

pytestmark = [pytest.mark.tex]


def _env(workdir: Path) -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(workdir),
        "LC_ALL": "C",
        "max_print_line": "10000",
        "openout_any": "p",
        "shell_escape": "f",
    }


def _bibtex(style: str, workdir: Path) -> bytes:
    kpsewhich = shutil.which("kpsewhich")
    bibtex = shutil.which("bibtex")
    if kpsewhich is None or bibtex is None:
        engine_missing("bibtex or kpsewhich not found")
    bst = subprocess.run(
        [kpsewhich, f"{style}.bst"], capture_output=True, text=True, check=False
    ).stdout.strip()
    if not bst:
        engine_missing(f"{style}.bst is not installed")
    shutil.copyfile(BIBTEX / "sample.bib", workdir / "refs.bib")
    shutil.copyfile(bst, workdir / "style.bst")
    cites = "".join(f"\\citation{{{k}}}\n" for k in CITED)
    (workdir / "job.aux").write_text(
        f"\\relax\n{cites}\\bibstyle{{style}}\n\\bibdata{{refs}}\n", encoding="ascii"
    )
    subprocess.run(
        [bibtex, "-terse", "job"],
        cwd=workdir,
        env=_env(workdir),
        capture_output=True,
        check=False,
        timeout=60,
    )
    return (workdir / "job.bbl").read_bytes()


@pytest.mark.parametrize("style", ALL_STYLES)
def test_bibtex_output_matches_fixture(style: str, tmp_path: Path) -> None:
    produced = _bibtex(style, tmp_path)
    assert produced == style_bbl(style)
    assert [i.text for i in read_bbl(produced).items] == [i.text for i in read_bbl(style_bbl(style)).items]


@pytest.mark.slow
def test_biber_output_matches_fixture(tmp_path: Path) -> None:
    pdflatex = shutil.which("pdflatex")
    biber = shutil.which("biber")
    if pdflatex is None or biber is None:
        engine_missing("pdflatex or biber not found")
    for name in ("doc.tex", "sample.bib", "rich.bib"):
        shutil.copyfile(BIBLATEX / name, tmp_path / name)
    env = _env(tmp_path)
    subprocess.run(
        [pdflatex, "-interaction=nonstopmode", "-no-shell-escape", "doc.tex"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        check=False,
        timeout=120,
    )
    subprocess.run(
        [biber, "--quiet", "doc"], cwd=tmp_path, env=env, capture_output=True, check=False, timeout=120
    )
    produced = (tmp_path / "doc.bbl").read_bytes()
    assert produced == (BIBLATEX / "numeric.bbl").read_bytes()
