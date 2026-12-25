# paste_check

A numbered APA reference list (`project/refs.txt`, the text of
`tests.support.paste_world.PASTE_LIST`) checked with `check`, replayed from `snapshot.cpsnap`.

| # | Reference | Verdict | Corrected list |
|---|-----------|---------|----------------|
| 1 | Albrecht 2019 | VERIFIED | unchanged |
| 2 | Brennan 2020, printed with the DOI of reference 1 | ID_POINTS_ELSEWHERE | unchanged; the DOI of the matching work is reported, compare by hand |
| 3 | Castellanos, year 2017 | VERIFIED_WITH_CORRECTIONS | year 2018, marked review (a year one apart) |
| 4 | Dvorak, pages 512–533 | VERIFIED_WITH_CORRECTIONS | pages 512–530 (the en dash kept) |
| 5 | Haddad, no DOI | VERIFIED_WITH_CORRECTIONS | unchanged; the DOI found by a search is reported, not added |
| 6 | Kowalczyk 2022, unknown to every registry | LIKELY_FABRICATED | unchanged |
| 7 | a note, not a reference | NOT_CHECKED (unreadable) | kept as given |

The registry answers come from `PasteWorld`, a fixed table of works under the unassigned DOI
prefix 10.9999; nothing is contacted. The corrected list patches the user's own text: only the
changed characters are replaced (the year, the page range); a DOI is never added to a reference
that prints none, because a work can have several DOIs, and a printed DOI of another work is
never replaced, because the reference may combine two works. Nothing else of a reference
changes and no style rendering is used.

Re-record (no network):

    PYTHONPATH=src python -m tests.golden.paste_check.scenario record
    CITEPROOF_UPDATE_GOLDEN=1 PYTHONPATH=src python -m pytest tests/golden/paste_check

Then review the diff of `expected/`: a change of the corrected or annotated list is a change of
what users paste back.
