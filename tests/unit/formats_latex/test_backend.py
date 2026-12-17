"""Bibliography backend detection (bibtex or biber) from .bcf, .aux and LaTeX sources."""

from __future__ import annotations

import pytest

from citeproof.formats.latex.auxfile import detect_backend, read_aux, read_aux_tree
from citeproof.formats.latex.bcf import read_bcf
from citeproof.formats.latex.scanner import scan_project, scan_tex
from tests.unit.formats_latex.corpus import load


@pytest.mark.parametrize(
    ("src", "backend"),
    [
        ("\\usepackage{biblatex}", "biber"),
        ("\\usepackage[backend=biber]{biblatex}", "biber"),
        ("\\usepackage[style=apa, backend=bibtex]{biblatex}", "bibtex"),
        ("\\usepackage[backend=bibtex8]{biblatex}", "bibtex"),
        ("\\bibliographystyle{plain}", "bibtex"),
        ("\\bibliography{refs}", "bibtex"),
        ("\\usepackage{natbib}", "bibtex"),
        ("\\cite{a}", "unknown"),
        ("% \\usepackage{biblatex}", "unknown"),
    ],
)
def test_from_tex(src: str, backend: str) -> None:
    assert detect_backend(tex=[scan_tex(src)]).backend == backend


def test_from_aux() -> None:
    assert detect_backend(aux=[read_aux(b"\\bibdata{r}")]).backend == "bibtex"
    assert detect_backend(aux=[read_aux(b"\\abx@aux@cite{0}{k}")]).backend == "biber"
    blx = read_aux(b"\\abx@aux@cite{0}{k}\\bibdata{main-blx,refs}\\bibstyle{biblatex}")
    assert detect_backend(aux=[blx]).backend == "bibtex"
    assert detect_backend(aux=[read_aux(b"\\relax")]).source == "none"


def test_compiled_artifacts_take_precedence() -> None:
    tex = scan_tex("\\usepackage[backend=biber]{biblatex}")
    aux = read_aux(b"\\abx@aux@cite{0}{k}\\bibdata{main-blx}")
    found = detect_backend(tex=[tex], aux=[aux])
    assert (found.backend, found.source) == ("bibtex", "aux")


def test_unreadable_bcf_is_not_evidence() -> None:
    assert detect_backend(bcf=[read_bcf(b"junk")]).backend == "unknown"


@pytest.mark.parametrize(
    ("directory", "backend", "source"),
    [
        ("corpus/natbib_numbers", "bibtex", "aux"),
        ("corpus/biblatex_biber", "biber", "bcf"),
        ("corpus/biblatex_bibtex", "bibtex", "aux"),
        ("corpus/crlf_unicode", "bibtex", "aux"),
    ],
)
def test_corpus(directory: str, backend: str, source: str) -> None:
    files = load(directory)
    tex = scan_project("main.tex", files).scans
    aux = read_aux_tree("main.aux", files).files
    bcf = [read_bcf(files["main.bcf"])] if "main.bcf" in files else []
    found = detect_backend(tex=tex, aux=aux, bcf=bcf)
    assert (found.backend, found.source) == (backend, source)
    # The source alone agrees with the compiled artifacts.
    assert detect_backend(tex=tex).backend == backend
