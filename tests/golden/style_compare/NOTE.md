# Golden scenario `style_compare`

A `.bib`, its `.aux` and a `.bbl` in which three formatting errors were planted, checked
against the style named in the `.aux` (`unsrt`, rendered with the real bibtex in the sandbox).

## Inputs (`project/`)

All three files come from the project's own PDF fixture corpus (`tests/fixtures/pdf`, MIT
licence, see its README for provenance):

- `refs.bib` is `tests/fixtures/pdf/src/refs.bib`, unchanged
  (sha256 `e4eb5afa...89f1`).
- `paper.aux` is `tests/fixtures/pdf/unsrt_cite.aux`, unchanged (sha256 `83c2d297...4c99`).
- `paper.bbl` is `tests/fixtures/pdf/unsrt_cite.bbl` (sha256 `5f7e3acc...1be`) with three
  edits, each an error the style would not make (sha256 of the result `9ee7fdb3...a036`):
  1. `he2016deep`: `pages 770--778` became `pages 770-778` (a hyphen instead of an en dash);
  2. `jumper2021highly`: `et~al.` became `and others.` (the name-list marker printed literally);
  3. `vaswani2017attention`: the first two authors were swapped.

## Expected output (`expected/style_compare.json`)

The canonical JSON of the stable part of the run: the rendering (status, style, engine name,
rendered entries), every style comparison (keys, link method, prepared texts, token ratio, ops)
and every CP-STYLE issue (rule id, key, message, location path). Engine versions and executable
hashes are left out, so the file does not depend on the machine.

The three planted errors give exactly three CP-STYLE-001 issues, one per planted reference;
the thirteen other references compare equal.

## Updating

`CITEPROOF_UPDATE_GOLDEN=1 .venv/bin/pytest tests/golden/style_compare` rewrites the expected
file. Review the diff before committing it: a change in the rendered text of an unchanged
TeX Live style means the TeX installation changed.
