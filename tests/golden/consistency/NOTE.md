# Golden scenario `consistency`

Planted and clean projects for the manuscript consistency facts and the rule packs
`citation-consistency` (CP-CONS), `manuscript-coverage` (CP-COV) and the ordering, numbering and
label rules of `style-compliance` (CP-STYLE-002, CP-STYLE-006 to 009). Every planted problem is
listed with the rule that must report it; the clean project must report none of them.

## `latex_planted/` (natbib, `plainnat`)

`paper.tex`, `refs.bib` and `paper.bbl` (written by bibtex from these files, then one label was
edited by hand to make it stale):

- `missing2020key` is cited but not in `refs.bib` -> CP-COV-001.
- `knuth1984literate` is never cited -> CP-COV-002.
- `he2015delving` writes given names as initials, every other entry in full -> CP-CONS-002; its
  authors are written in full in `he2016deep` and `ren2017faster` -> CP-CONS-008 (four names).
- `he2015delving` (`Proc. IEEE Int. Conf. Comput. Vis.`) and `girshick2016region`
  (`IEEE Trans. Pattern Anal. Mach. Intell.`) abbreviate their venues, every other venue is
  written in full -> CP-CONS-001; the latter is the venue of `ren2017faster` written in full ->
  CP-CONS-007.
- `smith2019bayes` has the unprotected tokens `Bayesian` and `BERT` in a sentence-cased style ->
  CP-CONS-003; its `.bbl` label says 2018 while the entry says 2019 -> CP-CONS-004.
- `doe2021whole` wraps its whole title in an extra brace pair -> CP-CONS-006.

`smith2019bayes` and `doe2021whole` are synthetic; the journal "Journal of Synthetic Fixtures"
does not exist. The other entries describe real publications (public bibliographic data).

## `latex_numeric/` (`unsrt`, hand-written `thebibliography`)

- `he2016deep` (`[2]`) is cited before `lecun2015deep` (`[1]`) -> CP-STYLE-002 for `[2]`.
- The list skips number 3 -> CP-STYLE-006.
- Two items carry the label `[5]` -> CP-STYLE-007.

## `pdf/` (built from the `.tex` next to each PDF)

`numeric_planted.pdf` (run with style `unsrt`):

- `[2]` is cited for the first time before `[1]` -> CP-STYLE-002.
- The group `[3, 1]` is not in ascending order -> CP-STYLE-009.
- `[6]` is never cited -> CP-COV-002 (on page 2, where the list is printed).
- Citations are on pages 1 and 2.

`authoryear_planted.pdf` (run with style `plainnat`; every reference is synthetic):

- "Smith et al. (2019)" cites Smith, Doe and Roe 2020 -> CP-CONS-004 (year).
- "(Taylor and Moore, 2015)" names no reference of the list -> CP-COV-001.
- Two references by Garcia from 2016 without an `a`/`b` suffix -> CP-STYLE-007.
- The list is not in alphabetical order (Smith first, Jones before Garcia) -> CP-STYLE-008.

Both PDFs were built with TeX Live 2026 by
`SOURCE_DATE_EPOCH=0 FORCE_SOURCE_DATE=1 pdflatex -interaction=nonstopmode <name>.tex`
(the build is reproducible byte for byte).

## `clean/` (natbib, `plainnat`)

A consistent bibliography: full given names, venues written in full, Title Case titles with every
acronym and proper noun brace-protected, every entry cited, and the `.bbl` that bibtex wrote for
it. No CP-CONS, CP-COV, CP-STYLE-002 or CP-STYLE-006 to 009 issue may be reported.
