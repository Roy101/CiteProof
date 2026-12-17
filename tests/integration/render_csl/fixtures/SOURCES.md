# Test fixtures for the CSL renderers

Both files were written for this test suite and are released under CC0 1.0.

- `refs.bib`: the three test items of research note 09 section 5.1
  (`vaswani2017`, `goedel2020`, `knuth1984`). The metadata of `vaswani2017` and
  `knuth1984` is public bibliographic data; `goedel2020` is an invented entry with
  non-ASCII names, an issue, a month and a DOI-shaped identifier.
- `edge.bib`: invented entries that exercise name particles, suffixes, corporate names,
  the `and others` marker, case protection, an unparseable year, an access date, a thesis,
  a report number and a note.
