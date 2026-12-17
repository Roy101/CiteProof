# LaTeX fixtures

Sources for the LaTeX, `.aux` and `.bcf` tests in `tests/unit/formats_latex/`.

## `corpus/`: written for this project

Each directory holds a small LaTeX document written for these tests, its `refs.bib`, and the
compiler output used as the citation-order oracle:

| Directory | Package / backend | Oracle files |
|---|---|---|
| `natbib_numbers` | natbib, bibtex | `main.aux` |
| `biblatex_biber` | biblatex, biber | `main.aux`, `main.bcf` |
| `biblatex_bibtex` | biblatex with `backend=bibtex` | `main.aux` |
| `includes` | `\input`, `\include`, bare `\input file` | `main.aux`, `chapters/ch1.aux` |
| `thebibliography_manual` | hand-written `thebibliography` | `main.aux` |
| `crlf_unicode` | natbib, CRLF line endings, UTF-8 text | `main.aux` |

The oracle files are the output of one `pdflatex -interaction=nonstopmode -no-shell-escape main.tex`
run with TeX Live 2026 (pdfTeX 1.40.29, natbib 8.31b, biblatex 3.22a). The `tex`-marked test in
`test_oracle.py` recompiles each document in a temporary directory and checks that the citation
records still agree with the committed files. Licence: same as the project.

To regenerate after editing a document:

```bash
cd tests/fixtures/tex/corpus/<name>
pdflatex -interaction=nonstopmode -no-shell-escape main.tex
rm -f main.log main.pdf main.out main.run.xml main-blx.bib
```

## `arxiv/`: third-party sources (CC BY 4.0)

Unmodified LaTeX source files from two arXiv e-prints, distributed under the Creative Commons
Attribution 4.0 International licence (<https://creativecommons.org/licenses/by/4.0/>). Only the
`.tex` files the main file reads are included (figures, style files and bibliographies are
omitted). The `.aux` file next to each is the output of one `pdflatex -no-shell-escape` run of
the complete e-print with TeX Live 2026.

| Directory | Work | Authors | Source |
|---|---|---|---|
| `2403.00032` | *Time to Cite: Modeling Citation Networks using the Dynamic Impact Single-Event Embedding Model* (v1) | Nikolaos Nakis, Abdulkadir Celikkanat, Louis Boucherie, Sune Lehmann, Morten Mørup | <https://arxiv.org/abs/2403.00032> |
| `2403.03680` | *A field- and time-normalized Bayesian approach to measuring the impact of a publication* (v1) | Emilio Gómez-Déniz, Pablo Dorta-González | <https://arxiv.org/abs/2403.03680> |

The licence of each e-print was read from the arXiv OAI-PMH `arXivRaw` record
(`http://creativecommons.org/licenses/by/4.0/`).
