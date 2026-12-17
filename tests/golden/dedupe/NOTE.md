# Golden scenario `dedupe`

An offline `dedupe` run (ingest, parse, normalize, duplicates, rules) over a bibliography in
which every case of the specification's duplicate-detection list was planted, and a manuscript
that cites some of the keys.

## Inputs (`project/`)

`refs.bib` (16 entries, written for this scenario; the metadata of the well-known papers is
public bibliographic data):

- `he2016deep` / `HeZRS16`: the same DOI written in two forms, differently formatted author
  names, brace-protected title, venue abbreviation, `770--778` vs `770-778` -> **confirmed**.
- `He2015resnet`: the arXiv preprint of the same paper -> **related** `preprint_of` (to the
  confirmed group and to `bogus2016`), never merged.
- `bogus2016`: identical metadata with a different DOI -> **identifier conflict** (CP-DUP-008),
  never merged.
- `ren2015faster` / `ren2017faster`: conference paper and its later journal extension with an
  identical title and author list -> **related** `extended_version`.
- `kriz2017` / `kriz2017erratum`: an article and its erratum -> **related** `erratum`.
- `vanbeethoven` / `beethovenL`: particle placement and capitalization variants -> **probable**.
- `doe2020a` / `doe2020b`: no identifiers, abbreviated authors, journal abbreviation
  (`J. Informetr.`, resolved through the packaged venue lists), incomplete metadata and a custom
  field -> **probable**; a second, different `doe2020b` -> identical key on a different
  publication -> **rename** `doe2020b_2`.
- `sparseX` (DOI x) / `sparseY` (no DOI) / `sparseZ` (DOI y): the transitive chain. `sparseY`
  and `sparseZ` are grouped, the merge with `sparseX` is refused and logged.

`paper.tex` cites `he2016deep` once and `HeZRS16` twice (so `HeZRS16` is canonical and
CP-DUP-003/004 fire), `vanbeethoven`, `doe2020a`, `doe2020b` and `sparseY`.

## Expected output (`expected/dedupe.json`)

The canonical JSON (export form) of the duplicate groups, related links, key migration map and
key renames, plus every CP-DUP issue (rule id, key, message). Record ids derive from the input
bytes, so the file is the same on every machine.

## Updating

`CITEPROOF_UPDATE_GOLDEN=1 .venv/bin/pytest tests/golden/dedupe` rewrites the expected file.
Review the diff and state the reason. The migration map records the configuration hash, so a
change of the default configuration changes this file.
