# Golden scenario `full_check`

The full `check` pipeline over a PDF, its LaTeX source and its `.bib`, replayed from a snapshot
with `as_of` 2026-12-11 and a fixed clock (`FakeClock` at 2026-12-11T09:00Z). Every stage
runs: ingest, parse, normalize, align, retrieve, resolve, verdict, duplicates, consistency,
render, rules, corrections, stats and report. All report formats are selected (`all`).

## Inputs

The project of the `extract_pdf_tex` scenario (`tests/golden/extract_pdf_tex/project`:
`paper.pdf`, `paper.tex`, `refs.bib`); see that scenario's `NOTE.md` for its provenance and
licence. The files are read in place and never written: the scenario runs as a dry run.

## Provenance of `snapshot.cpsnap`

- Built with `.venv/bin/python -m tests.golden.full_check.scenario record`.
- The registry answers are the unmodified live responses recorded in
  `tests/golden/extract_pdf_tex/snapshot.cpsnap` (18 exchanges, all status 200), served to
  the run through a strict `ReplayTransport`; nothing is contacted live. The run sends its
  requests as the version that made that recording (DBLP's request names it:
  `app=CiteProof_0.1`).
- Rebuilt on 2026-12-26 after the `extract_pdf_tex` snapshot gained its two DBLP searches
  (see its `NOTE.md`).
- The `plain.bst` rendering was produced by the local bibtex (TeX Live 2026, BibTeX 0.99e)
  in the bubblewrap sandbox and recorded with its engine identity and with the `plain.bst`
  file itself (output `style.bst`), so the replay needs neither TeX nor bwrap and gives the
  same `result_hash` with or without them (`tests/integration/render_replay/`).
- Default configuration, no contact email, no API keys.

## Expected files (`expected/`)

Every file the report stage writes: `report.json`, `evidence.json`, the six CSV tables,
`report.sarif`, `report.html`, `refs.corrected.bib`, `extracted.bib`,
`review-required.bib`, `changes.diff`, `migration-map.json` and `.csv`, `suggestions.json`,
`.csv` and `.md`, and `duplicates.json`.

No correction of this run is approved or autofix, so `refs.corrected.bib` equals the input
and `changes.diff` holds only the run header. The project has no duplicates, so the migration
map is empty. Corrected copies and key migrations are covered by
`tests/integration/report_stage/test_diff.py`.

The exports record the software versions of the run, including the Python and Unicode data
versions. The byte comparison is skipped, with the reason given, on an interpreter whose
versions differ from the ones in `expected/report.json`; all other checks still run.

## Updating

1. Rebuild the snapshot with the command above when the `extract_pdf_tex` snapshot or the
   render stage changes.
2. Regenerate the expected files with
   `CITEPROOF_UPDATE_GOLDEN=1 .venv/bin/pytest tests/golden/full_check`.
3. Review the diff before committing.
