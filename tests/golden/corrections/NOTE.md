# Golden scenario `corrections`

A replay of the committed `verify_bib` snapshot (`tests/golden/verify_bib`, 40 entries that
reach every row of the verdict decision table) with the `fix` command: every stage up to and
including `corrections`, strict replay, `as_of` 2026-12-11, default configuration.

## Expected files

- `expected/corrections.json`: the planned corrections (entry key, mode, approval state,
  reason, every diff with its target entry, field, operation, before and after raw values,
  basis, rule id, agreeing lineages and the number of evidence references), the
  review-required rows, and the issues that carry a fix.
- `expected/refs.corrected.bib`: `refs.bib` with every planned correction approved and
  written through the span writer. Corrections that a person would have to choose between
  are written in correction-id order; a later one whose `before` value no longer matches is
  skipped.

## What the scenario shows

- Registry values for `volume`, `number` and `pages` are `autofix` only when the verdict is
  `VERIFIED_WITH_CORRECTIONS`, the value came from a lookup of the entry's own identifier,
  and no record of the adopted cluster disagrees (`silver2016pages` pages and
  `lecun2015nopages` pages are downgraded because another registry reports a different page
  range).
- Identity fields (`doi`, `year`, `title`, `author`) are always suggestions.
- `METADATA_MISMATCH` entries get suggestions only (`downgraded:verdict`); entries without an
  identified work (`AMBIGUOUS`, `HYBRID_SUSPECTED`, `UNRESOLVED`, `LIKELY_FABRICATED`, ...) get
  none and are listed for review instead.
- Consolidation values donated by group members whose own identity is in doubt
  (`IDENTIFIER_CONFLICT` entries `conflict2015` and `conflict2url`) are withheld.
- An organisation author (`The Editors of The Lancet`) is written as one braced name.

The approval tests copy `refs.bib` to a temporary project: an unrelated edit keeps a stored
approval, and writing `shannon1948year`'s year without braces changes the correction's
identity, so the stored approval is reported by CP-ENG-003.

Rewrite with `CITEPROOF_UPDATE_GOLDEN=1 .venv/bin/pytest tests/golden/corrections` and review
the diff.
