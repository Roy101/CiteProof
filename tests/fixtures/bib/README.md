# `.bib` and format-detection fixtures

Provenance and licence: every file in this directory and in `detect/` was made for the test
suite (`detect/bibtex_generated.bbl` and `detect/biber_generated.bbl` have the shape of BibTeX
and biber output for a few test entries). They contain no third-party content beyond
bibliographic facts and are distributed under the project's MIT licence.

- `detect/minimal.pdf` is a 335-byte single-page PDF written by hand in a text editor
  (catalog, page tree and one empty page, no fonts or content stream). It only exercises
  format detection by magic bytes.
- `messy_note06.bib` reproduces the malformed-input patterns catalogued in research note 06
  with invented entries.
