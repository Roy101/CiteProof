# `.bbl` fixtures

Inputs and reference outputs for the `.bbl` reader tests in `tests/unit/formats_bbl/`.

## Provenance and licence

Every file in this directory was produced by this project and is distributed under the
project's MIT licence. No third-party document is included.

- `bibtex/sample.bib` was written for these tests. `vaswani2017` and `knuth1984` describe real
  publications (bibliographic facts only); `goedel2020` and `incomplete` are synthetic entries
  that exercise accents, math, `\&` and a missing journal.
- `bibtex/<style>.bbl` is the output of BibTeX 0.99e (TeX Live 2026) for `sample.bib` with the
  official TeX Live style `<style>.bst`, citing `vaswani2017`, `goedel2020` and `knuth1984`
  in that order (`max_print_line=10000`). The `tex`-marked test
  `test_live_engines.py` regenerates them and checks they are unchanged.
- `bibtex/note09_expected.json` holds, verbatim, the decoded plain text and raw labels listed
  for these styles in research note 09, section 4.4 (`docs/research/09-bbl-bst-csl-rendering.md`).
- `biblatex/sample.bib`, `biblatex/rich.bib` and `biblatex/doc.tex` were written for these
  tests (`rich.bib` is synthetic apart from the real-world names of organisations).
  `biblatex/numeric.bbl` is the output of `pdflatex doc && biber doc` (biblatex 3.22a,
  biber 2.22, "biblatex bbl format version 3.3").
- `handwritten/manual.bbl` is a hand-written `thebibliography` list with comments, a
  suppression directive and a URL containing `%`.

The `.bbl` files of the PDF corpus in `tests/fixtures/pdf/` (see its README) are read by the
tests too.

## Regenerating

```bash
cd tests/fixtures/bbl/bibtex
for st in IEEEtran ACM-Reference-Format splncs04 elsarticle-num elsarticle-harv \
          elsarticle-num-names apalike apacite plainnat vancouver unsrt plain; do
  d=$(mktemp -d); cp sample.bib "$d/refs.bib"; cp "$(kpsewhich $st.bst)" "$d/style.bst"
  printf '\\relax\n\\citation{vaswani2017}\n\\citation{goedel2020}\n\\citation{knuth1984}\n\\bibstyle{style}\n\\bibdata{refs}\n' > "$d/job.aux"
  (cd "$d" && max_print_line=10000 bibtex -terse job) && cp "$d/job.bbl" "$st.bbl"
done

cd ../biblatex && pdflatex doc && biber doc && cp doc.bbl numeric.bbl
```
