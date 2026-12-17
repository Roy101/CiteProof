# Key-migration fixtures

- `sample.tex`: one manuscript exercising every citation-command family (natbib, biblatex,
  multicite, volcite, `\defcitealias`, a user wrapper), comments, `\verb`, `\lstinline` and the
  `verbatim`, `lstlisting` and `minted` environments. Written by hand for these tests.
- `map.json`: the key map applied to it.
- `sample.expected.tex`: the expected migrated file.
- `sample.expected.diff`: the expected unified diff (three context lines).

Regenerate the two expected files only after checking the change by hand.
