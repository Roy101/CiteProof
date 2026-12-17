# Typographic dashes are test data here.
# ruff: noqa: RUF001
"""Reference-section location, splitting and citation finding on small documents compiled with
pdflatex at test time (the sources are written here; nothing is downloaded).

Each document reproduces one failure pattern of real papers: a figure label reading
"Reference" after the list, a list without a printed heading (REVTeX), bracketed intervals,
parenthesised numeric citations (Science), affiliation superscripts on the title page,
alphabetic labels without hyperref, and author-year items that match no entry.
"""

from __future__ import annotations

import subprocess
from functools import cache
from pathlib import Path

import pytest

from citeproof.adapters.data import read_bytes
from citeproof.adapters.pdf.plumber import read_pdf
from citeproof.extract.pdf.joiner import DEFAULT_WORDLIST, WordList
from citeproof.extract.pdf.selfcheck import PdfExtraction, extract_pdf
from tests.support.engines import require_tools

pytestmark = [pytest.mark.integration, pytest.mark.tex]

PREAMBLE = r"""\documentclass{article}
\usepackage[T1]{fontenc}
\pdfinfoomitdate=1 \pdftrailerid{} \pdfsuppressptexinfo=-1
"""

REFS_NUMBERED = r"""
\begin{thebibliography}{9}
\bibitem{r1} A. Turing. Computing machinery and intelligence. Mind, 59(236):433--460, 1950.
\bibitem{r2} C. E. Shannon. A mathematical theory of communication. Bell System Technical Journal, 27(3):379--423, 1948.
\bibitem{r3} D. E. Knuth. The Art of Computer Programming, volume 1. Addison-Wesley, 1968.
\bibitem{r4} J. McCarthy. Recursive functions of symbolic expressions. Communications of the ACM, 3(4):184--195, 1960.
\bibitem{r5} E. W. Dijkstra. A note on two problems in connexion with graphs. Numerische Mathematik, 1:269--271, 1959.
\bibitem{r6} C. A. R. Hoare. Quicksort. The Computer Journal, 5(1):10--16, 1962.
\bibitem{r7} R. W. Floyd. Algorithm 97: Shortest path. Communications of the ACM, 5(6):345, 1962.
\bibitem{r8} N. Wirth. Program development by stepwise refinement. Communications of the ACM, 14(4):221--227, 1971.
\end{thebibliography}
"""

SOURCES: dict[str, str] = {
    "figure_label": PREAMBLE
    + r"""\begin{document}
Prior work \cite{r1,r2} and \cite{r3}.
"""
    + REFS_NUMBERED
    + r"""
\appendix
\section{Extra results}
Some appendix text describing the plot below.
\begin{figure}[h]
\centering
\fbox{\begin{minipage}{0.5\textwidth}\centering\sffamily\scriptsize
Reference\\[2em]
\rule{3cm}{0.4pt}\quad Ours
\end{minipage}}
\caption{Comparison with the baseline.}
\end{figure}
\end{document}
""",
    "no_heading": PREAMBLE
    + r"""\renewcommand{\refname}{}
\begin{document}
Body text citing \cite{r1}, \cite{r2,r3} and \cite{r4}.
"""
    + REFS_NUMBERED.replace(
        r"\begin{thebibliography}", r"\renewcommand{\section}[2]{}\begin{thebibliography}"
    )
    + r"""\clearpage
\begin{figure}[h]\centering\sffamily\tiny reference\quad\rule{2cm}{0.4pt}\caption{A plot.}\end{figure}
\end{document}
""",
    "intervals": PREAMBLE
    + r"""\usepackage{amssymb}
\begin{document}
Prior work [1--4] studied this. Others [5, 6] too.
The parameter $x$ lies in the interval [2, 4] for all runs, and in [1, 3] otherwise.
We sample $y \in [5, 6]$ uniformly. Table entries [7, 8] are listed.
See [8].
"""
    + REFS_NUMBERED
    + r"""\end{document}
""",
    "paren_numeric": PREAMBLE
    + r"""\makeatletter\renewcommand{\@biblabel}[1]{#1.}\makeatother
\begin{document}
Computers can play chess (1, 2) and learn (3). Search was studied (4--6) and refined (7).
The value satisfies
\begin{equation} v = f(s) \end{equation}
as in Eq. (1), and programs improve (8).
"""
    + REFS_NUMBERED
    + r"""\end{document}
""",
    "affiliations": PREAMBLE
    + r"""\makeatletter\renewcommand{\@biblabel}[1]{#1.}\makeatother
\title{A Study}
\author{David Silver,$^{1}$ Thomas Hubert,$^{1}$ Julian Schrittwieser$^{2}$\\
$^{1}$DeepMind, London \quad $^{2}$University College London}
\date{}
\begin{document}
\maketitle
\section*{Abstract}
Computers play games well.\textsuperscript{3} Search helps.\textsuperscript{4,5}
Programs improve.\textsuperscript{6} Graphs matter.\textsuperscript{7}
"""
    + REFS_NUMBERED
    + r"""\end{document}
""",
    "alpha_labels": PREAMBLE
    + r"""\begin{document}
Learning to learn [ADG+16, BES10] and sentiment [BES10]; books [Knu84]; tasks [WPN+19].
\begin{thebibliography}{WPN+19}
\bibitem[ADG+16]{a} M. Andrychowicz, M. Denil, S. Gomez, M. W. Hoffman, D. Pfau, T. Schaul, and
N. de Freitas. Learning to learn by gradient descent by gradient descent. In Advances in Neural
Information Processing Systems, pages 3981--3989, 2016.
\bibitem[BES10]{b} S. Baccianella, A. Esuli, and F. Sebastiani. SentiWordNet 3.0: an enhanced
lexical resource for sentiment analysis and opinion mining. In LREC, volume 10, pages
2200--2204, 2010.
\bibitem[Knu84]{c} D. E. Knuth. The TeXbook. Addison-Wesley, Reading, Massachusetts, 1984.
\bibitem[WPN+19]{d} A. Wang, Y. Pruksachatkun, N. Nangia, A. Singh, J. Michael, F. Hill,
O. Levy, and S. R. Bowman. SuperGLUE: A stickier benchmark for general-purpose language
understanding systems. In Advances in Neural Information Processing Systems, 2019.
\end{thebibliography}
\end{document}
""",
    "author_year_unresolved": PREAMBLE
    + r"""\begin{document}
Optimizers differ (Kingma and Ba, 2015; Polyak and Juditsky, 1992; Ruppert, 1988).
Dropout (Hinton et al., 2012b) helps, as Roux and Fitzgibbon (2010) argue.
\begin{thebibliography}{3}
\bibitem[Kingma and Ba(2015)]{k} Kingma, Diederik P and Ba, Jimmy. Adam: A method for
stochastic optimization. In International Conference on Learning Representations, 2015.
\bibitem[Ruppert(1988)]{r} Ruppert, David. Efficient estimations from a slowly convergent
Robbins-Monro process. Technical report, Cornell University, 1988.
\bibitem[Zeiler(2012)]{z} Zeiler, Matthew D. Adadelta: An adaptive learning rate method.
arXiv preprint arXiv:1212.5701, 2012.
\end{thebibliography}
\end{document}
""",
}


@cache
def _words() -> WordList:
    return WordList.from_bytes(read_bytes(DEFAULT_WORDLIST), DEFAULT_WORDLIST)


@cache
def _build(name: str, root: str) -> PdfExtraction:
    (pdflatex,) = require_tools("pdflatex")
    work = Path(root) / name
    work.mkdir(parents=True, exist_ok=True)
    (work / "doc.tex").write_text(SOURCES[name], encoding="utf-8")
    for _ in range(2):
        subprocess.run(
            [pdflatex, "-interaction=nonstopmode", "-halt-on-error", "-no-shell-escape", "doc.tex"],
            cwd=work,
            capture_output=True,
            check=True,
            timeout=120,
        )
    return extract_pdf(read_pdf((work / "doc.pdf").read_bytes()), _words())


@pytest.fixture(scope="module")
def build(tmp_path_factory: pytest.TempPathFactory):  # type: ignore[no-untyped-def]
    root = str(tmp_path_factory.mktemp("built-pdfs"))
    return lambda name: _build(name, root)


def _codes(x: PdfExtraction) -> list[str]:
    return [d.code for d in x.diagnostics]


def test_a_figure_label_after_the_list_does_not_hide_it(build) -> None:  # type: ignore[no-untyped-def]
    x = build("figure_label")
    assert x.status == "ok" and x.heading == "References"
    assert len(x.entries) == 8
    assert "pdf.reference_heading_rejected" in _codes(x)


def test_a_list_without_a_heading_is_found_by_its_markers(build) -> None:  # type: ignore[no-untyped-def]
    x = build("no_heading")
    assert x.status == "ok" and x.heading is None
    assert len(x.entries) == 8
    assert "reference_heading_missing" in x.reasons
    assert sorted({e for c in x.citations for e in c.entries}) == [1, 2, 3, 4]


def test_intervals_are_never_high_confidence_citations(build) -> None:  # type: ignore[no-untyped-def]
    x = build("intervals")
    by_text = {c.text: c for c in x.citations}
    assert by_text["[1–4]"].uncertainty.confidence.value == "high"
    assert by_text["[8]"].uncertainty.confidence.value == "high"
    for text in ("[2, 4]", "[1, 3]", "[7, 8]"):
        c = by_text[text]
        assert c.uncertainty.confidence.value == "low"
        assert "numeric_citation_ambiguous" in c.uncertainty.reasons
    assert sum(1 for c in x.citations if c.text == "[5, 6]") == 1  # "Others [5, 6]"; "y ∈ [5, 6]" dropped


def test_parenthesised_numeric_citations(build) -> None:  # type: ignore[no-untyped-def]
    x = build("paren_numeric")
    got = [(c.text, c.entries) for c in x.citations]
    assert ("(1, 2)", (1, 2)) in got
    assert ("(3)", (3,)) in got
    assert ("(4–6)", (4, 5, 6)) in got
    assert ("(8)", (8,)) in got
    assert all("numeric_parenthesis_citation" in c.uncertainty.reasons for c in x.citations)
    # "Eq. (1)" and the equation label "(1)" are not citations
    assert sum(1 for c in x.citations if c.entries == (1,) or 1 in c.entries) == 1


def test_affiliation_superscripts_are_not_citations(build) -> None:  # type: ignore[no-untyped-def]
    x = build("affiliations")
    sup = [c for c in x.citations if c.kind == "superscript"]
    assert sorted(e for c in sup for e in c.entries) == [3, 4, 5, 6, 7]
    assert all(c.page == 1 for c in sup)


def test_alphabetic_labels_split_without_hyperref(build) -> None:  # type: ignore[no-untyped-def]
    x = build("alpha_labels")
    assert x.split_mode == "alpha_label"
    assert [e.label for e in x.entries] == ["ADG+16", "BES10", "Knu84", "WPN+19"]
    assert sorted({e for c in x.citations for e in c.entries}) == [1, 2, 3, 4]
    assert "pdf.selfcheck.uncited_reference" not in _codes(x)


def test_author_year_items_without_an_entry_stay_visible(build) -> None:  # type: ignore[no-untyped-def]
    x = build("author_year_unresolved")
    group = next(c for c in x.citations if c.text.startswith("(Kingma"))
    assert [t.entries for t in group.targets] == [(1,), (2,), ()]
    assert group.targets[2].label.startswith("Polyak and Juditsky")
    assert "citation_target_unresolved" in group.uncertainty.reasons
    assert group.uncertainty.confidence.value == "low"
    unresolved = {t.label for c in x.citations for t in c.targets if not t.entries}
    assert {"Hinton et al., 2012b", "Roux and Fitzgibbon 2010"} <= unresolved
    # Zeiler is never cited: reported; nothing else is
    assert [d.args["label"] for d in x.diagnostics if d.code == "pdf.selfcheck.uncited_reference"] == [
        "Zeiler(2012)"
    ]
