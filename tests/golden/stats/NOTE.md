# Golden scenario `stats`

Metric values computed by `core.stats.compute_metrics` from the packaged definitions in
`src/citeproof/data/metrics`, with the packaged venue abbreviation index.

## Inputs

- `running_example.py`: the running example of `docs/STATISTICS.md` section 4.1 (eight BibTeX
  entries read and normalized by the real reader, the `paper.tex` citations, the confirmed group
  `{doe20, doe20x}`, the probable group `{vaswani17, vaswani17b}`, the related link
  `roe19 preprint_of roe21`, verification results, and the style issues and rule applicability
  counts of the section 5.22 and 5.23 examples). `test_running_example_matches_section_5` checks
  every example value of section 5.
- `tests/unit/stats/fixture30.py`: the 30-entry fixture whose values are hand-computed in
  `tests/unit/stats/test_fixture30.py`.

One difference from the section 5.8 text: the packaged venue alias list (`data/venues/aliases.toml`)
lists `NeurIPS` as a name of "Advances in Neural Information Processing Systems", so in the
population `original_entries` both spellings of the example fall into one bucket. The rule of
section 3.4 is applied as written; only the example's premise (an acronym that is not in the lists)
does not hold for this acronym.

## Expected output (`expected/`)

`running_example.json` and `fixture30.json`: the canonical JSON (export form) of every
`MetricValue` and every `stats.*` diagnostic. Record ids are derived from fixed artifact ids, so
the files are the same on every machine.

## Updating

`CITEPROOF_UPDATE_GOLDEN=1 .venv/bin/pytest tests/golden/stats` rewrites the expected files.
Review the diff and state the reason. A change of a metric definition (its `version`), of the
required-field table or of the venue lists changes these files.
