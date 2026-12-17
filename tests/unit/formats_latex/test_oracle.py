"""Citation keys from the LaTeX sources agree with the compiled ``.aux`` and ``.bcf`` files.

The committed ``.aux``/``.bcf`` files are the oracle: they were written by pdflatex from the
same sources. LaTeX sometimes writes one ``\\citation`` line twice for a single command
(captions are typeset twice by some packages, as in arXiv 2403.00032), so repeats are
compared where the document is known to be free of that effect, and the sequence of keys in
first-citation order (which numbers the bibliography) is compared everywhere.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from citeproof.formats.latex.auxfile import read_aux_tree
from citeproof.formats.latex.bcf import read_bcf
from citeproof.formats.latex.scanner import scan_project
from tests.support.engines import engine_missing
from tests.unit.formats_latex.corpus import FIXTURES, PROJECTS, first_occurrence, load

# Projects in which no citing command is typeset twice: the full key sequences agree.
_EXACT = {
    "corpus/natbib_numbers",
    "corpus/biblatex_biber",
    "corpus/biblatex_bibtex",
    "corpus/includes",
    "corpus/thebibliography_manual",
    "corpus/crlf_unicode",
    "arxiv/2403.03680",
}


@pytest.mark.parametrize(("directory", "main_tex", "main_aux", "bcf"), PROJECTS, ids=[p[0] for p in PROJECTS])
def test_tex_keys_match_aux(directory: str, main_tex: str, main_aux: str, bcf: str | None) -> None:
    files = load(directory)
    project = scan_project(main_tex, files)
    tree = read_aux_tree(main_aux, files)
    tex_keys = project.cited_keys()
    aux_keys = tree.cited_keys()
    assert tex_keys, "the fixture cites something"
    assert first_occurrence(tex_keys) == first_occurrence(aux_keys)
    assert set(tex_keys) == set(aux_keys)
    if directory in _EXACT:
        assert tex_keys == aux_keys
    assert not project.diagnostics
    assert not tree.diagnostics
    assert not [d for f in tree.files for d in f.diagnostics]
    assert not [d for sc in project.scans for d in sc.diagnostics if d.code != "tex.macro_cite_command"]


def _collapse(keys: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(k for i, k in enumerate(keys) if i == 0 or keys[i - 1] != k)


def test_caption_double_write_is_the_only_difference() -> None:
    files = load("arxiv/2403.00032")
    tex_keys = scan_project("main.tex", files).cited_keys()
    aux_keys = read_aux_tree("main.aux", files).cited_keys()
    assert len(aux_keys) > len(tex_keys)
    # Every extra .aux record repeats the record just before it.
    assert _collapse(aux_keys) == _collapse(tex_keys)


def test_bcf_matches_tex_including_repeats_and_nocite() -> None:
    files = load("corpus/biblatex_biber")
    project = scan_project("main.tex", files)
    bcf = read_bcf(files["main.bcf"], path="main.bcf")
    assert not bcf.diagnostics
    assert bcf.cited_keys() == project.cited_keys()
    assert bcf.cited_keys()[-1] == "*"
    # biblatex gives each key list of a multicite command, and each \\nocite key, its own
    # order number; every other command is one group.
    expected: list[tuple[str, ...]] = []
    for c in project.scans[0].citations:
        if c.name == "nocite":
            expected.extend((k,) for k in c.key_names)
        else:
            expected.extend(tuple(k.key for k in g) for g in c.key_groups)
    assert [o.keys for o in bcf.occurrences()] == expected


def test_bcf_matches_aux_records() -> None:
    files = load("corpus/biblatex_biber")
    bcf = read_bcf(files["main.bcf"])
    tree = read_aux_tree("main.aux", files)
    assert first_occurrence(bcf.cited_keys()) == first_occurrence(tree.cited_keys())


# -- recompilation (needs TeX Live) -------------------------------------------------------------


def _pdflatex() -> str | None:
    return shutil.which("pdflatex")


_COMPILABLE = [p for p in PROJECTS if p[0].startswith("corpus/")]


@pytest.mark.tex
@pytest.mark.slow
@pytest.mark.parametrize(
    ("directory", "main_tex", "main_aux", "bcf"), _COMPILABLE, ids=[p[0] for p in _COMPILABLE]
)
def test_recompiled_aux_matches_committed(
    directory: str, main_tex: str, main_aux: str, bcf: str | None, tmp_path: Path
) -> None:
    exe = _pdflatex()
    if exe is None:
        engine_missing("pdflatex is not installed")
    src = FIXTURES / directory
    work = tmp_path / "work"
    shutil.copytree(src, work)
    for p in work.rglob("*.aux"):
        p.unlink()
    for p in work.rglob("*.bcf"):
        p.unlink()
    proc = subprocess.run(
        [exe, "-interaction=nonstopmode", "-no-shell-escape", "-halt-on-error", main_tex],
        cwd=work,
        capture_output=True,
        timeout=180,
        check=False,
    )
    assert (work / main_aux).exists(), proc.stdout[-2000:]
    fresh = {p.relative_to(work).as_posix(): p.read_bytes() for p in work.rglob("*") if p.is_file()}
    committed = load(directory)
    assert read_aux_tree(main_aux, fresh).cited_keys() == read_aux_tree(main_aux, committed).cited_keys()
    assert scan_project(main_tex, fresh).cited_keys() == read_aux_tree(main_aux, fresh).cited_keys()
    if bcf is not None:
        assert read_bcf(fresh[bcf]).cited_keys() == read_bcf(committed[bcf]).cited_keys()
