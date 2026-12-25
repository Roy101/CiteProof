# Benchmark v4: the held-out test release for the paste track of CiteProof 0.2.2

This file describes `bench/data/corpus-v4`, `bench/data/pools-v4` and
`bench/data/realstrings-v4/test-real-2`. The results on them are reported in EVALUATION.md.

**Why a v4.** corpus-v3 and test-real were scored once as the held-out sets of the paste track
of CiteProof 0.2.0 (EVALUATION.md 13.30). From CiteProof 0.2.2 on, corpus-v1, corpus-v2,
corpus-v3, test-real and real-dev are all **development data**. The 0.2.2 claim about pasted
reference lists, with or without a DOI, rests on corpus-v4 and test-real-2. Both were built
before anyone ran CiteProof on them, by one sourcing step, and kept sealed until the held-out
scoring.

## corpus-v4 (synthetic renderings of new works)

Built with the procedure of corpus-v2 and corpus-v3 (EVALUATION.md 2.16), changing only what
a new held-out set needs:

- **Pool generation 4** (`generators/sources/generation.py`, `GENERATION_4`). Other PMC
  subjects, other arXiv categories and submission years, another collaboration, other windows
  for the humanities journals, open-access books and non-English journals, other DataCite
  subjects, other RFC and NIST windows. Rank salts are prefixed `g4/`; the DBLP keep fraction
  is raised (factor 7) so that enough candidates are left after the exclusion.
- **Wider exclusion.** Generation 4 leaves out every candidate whose work id, DOI, arXiv id,
  DBLP key, PMID, normalized title (three tokens or more) or related version is in **any set
  CiteProof was developed or scored on**: pool generations 1-3, corpora v1-v3, test-real,
  real-dev, the DOI list of real-dev-2, the converted external set and the repository's test
  fixtures and goldens. `--exclude` now also takes corpus folders, fixture folders and files
  of DOIs (`Exclusion.from_paths`); `source` refuses generation 4 without the three earlier
  pool folders. The real-dev-2 DOI list, which was written while the pools were sourced,
  was added after the first overlap check found 3 shared identity keys; every source was then
  run again with it (from the HTTP cache) and the corpus rebuilt.
- **Pools** (`pools-v4`): 1,291 works. DBLP 576, PubMed Central 285, humanities 194, arXiv
  physics 166, DataCite 41, standards 29. The logs under `pools-v4/logs` list every query,
  every skipped candidate with its reason and the request counts. `names`, `vocab` and the
  first 13,338 doi.org/ra answers are the files of pools-v3; 5,277 answers were added for the
  generated candidate DOIs of this build (18,615 rows).
- **Retries.** Crossref answered part of the requests with HTTP 429 (rate limit). As the
  fetcher never retries within a run, the failed sources were run again; each run reads the
  answers it already has from the cache and asks only for what failed. The logs are those of
  the last run of each source. 8 requests still failed and their candidates are not in the
  pools.
- **Build**: `citeproof-bench build --benchmark 4 --splits test --pools bench/data/pools-v4`.
  - Suite seed `20261221`, as-of date `2026-12-21`, version `4.0.0-test`.
  - Split v2 scheme (salt `citeproof-bench/split/v2`, connected components). Only the test
    split is built. Case numbers start after 400.
  - Generators as in v2 and v3 (`fabricated@2.0`, donors from the item's own split).
  - Tree hash `ff4f02589e155eafc8cbdee22ce27d0c38197d9a57f54b6c643ef9af6ff39de2`.
  - Pool-set hash `00b3bf739524be3ef3b68b97f54ff6d9b48cb2c05a648b2db40dee23e918a091`.
  - `verify --corpus bench/data/corpus-v4` rebuilt it byte-identically with TeX Live 2026
    and checked the gold schema, splits, sources and licences, and that it is disjoint from
    benchmarks v1, v2 **and** v3.

| Suite | v4 test | v3 test |
|---|---:|---:|
| `G` genuine | 638 (486 with a DOI, 152 without); cs 286, biomed 158, humanities 106, physics 88 | 649 |
| `F` fabricated | 100 (36 detectable by design) | 100 (40) |
| `C` corrupted | 120 | 120 |
| `W` identifier errors | 204 | 199 |
| `H` hybrids | 70 | 70 |
| `D` duplicates | 5 files, 325 entries | 5 files, 265 entries |
| `S` style | 8 sets; 70 expected, 50 forbidden issues | 8 sets |
| `K` consistency | 9 manuscripts; 23 expected, 37 forbidden issues | 9 |
| `E` synthetic | 67 PDFs | 56 |

Reference classes: `genuine_clean` 496, `genuine_correctable` 129, `genuine_identity_error`
109, `fabricated` 100, `wrong_doi` 93, `hybrid` 70, `genuine_unindexed` 54,
`genuine_broken_doi` 39, `identifier_conflict` 27, `version_mismatch` 15. That is 1,132
references in 54 cases, 29 of them reference cases (`R-test-401` and on).

**Paste track of corpus-v4.** `build --benchmark 4 --track paste` is guarded like benchmarks 2
and 3: it needs `--freeze` and a passing `freeze --check`, it refuses `--seed`, `--case` and
other splits, and it appends to `heldout-paste-builds.jsonl` next to the freeze record. The
sourcing step pre-built it once, against a freeze of the sourcing clone, outside the
repository. Nobody ran CiteProof on it. It counts as the one build only if the held-out
freeze gives the same tree hash, which it does when the generator, CSL files and corpus are
unchanged:

- 535 documents (477 text, 58 `.docx`) and 18,663 references.
- 10 styles. All 11 noise profiles, 10 documents each. Layouts: list 448, essay 29, single 58.
- The same 140 partition tracks as the v2 and v3 paste tracks.
- Tree hash `9454f6030eceae68d2a42534c150f0b8b1fb4f649225504323b867de26d3ecd5`.

## test-real-2 (real human-formatted reference strings)

`citeproof-bench real-strings-2` (`generators/sources/realstrings.py`, `real-strings@2.0`)
samples references that published articles printed and deposited with Crossref, with the
rules of `real-strings@1.0` (the text exactly as deposited, a DOI asserted by the publisher,
no markup, at least 30 characters, a year, no other printed DOI; gold = the DOI's registry
record) and these changes:

- **One held-out set**, no dev half. Case ids `RS2-test-NNN`.
- **Other publishers.** The publishers that make up most of real-dev and test-real (Nature
  portfolio, BMC, Elsevier, EPJ) are not asked. The table has twelve prefixes: Springer
  journals, Palgrave, Springer Fachmedien, Psychonomic Society, Annals of Surgical Oncology,
  Frontiers of Information Technology and Electronic Engineering, the Journal of Open Source
  Software, Pleiades, Allerton Press, Materials Research Society, RILEM and Copernicus. Few
  publishers deposit publisher-matched unstructured strings; the table was chosen after a
  yield check that counted, per prefix, how many sampled articles had at least 6 usable
  strings (counts only, no text was read).
- **Sampling.** Every year from 2015 to 2026, one Crossref list query per prefix over a
  31-day window from a day chosen by rank (salt `v2/real/day`), up to 2 articles per query,
  lists of 10 to 50 references.
- **Spread.** At most 8 lists per publisher label and 2 per citing journal, in rank order.
- **Exclusion.** No cited work of any other set (pools and corpora v1-v4, test-real, real-dev,
  the real-dev-2 DOI list, fixtures and goldens), no citing article that is a work of those
  sets, and no citing journal of real-dev or test-real.
- **No DOI.** Exactly half of every list (by SHA-256 rank of the citing and cited DOI; an odd
  list rounds by the rank of its citing DOI) has every printed DOI removed with its prefix.
- **Retries.** Crossref answered many registry lookups with HTTP 429. The sampler was run
  three times on one HTTP cache (the third time also excluding the real-dev-2 DOI list) and
  once more offline after pools-v4 was re-sourced. A reference whose registry record could not
  be fetched is dropped (489 lookups still failed), so the set is a sample of the strings
  whose lookups succeeded.

| | test-real-2 |
|---|---:|
| lists (citing articles) | 75 |
| citing journals | 57 |
| references | 2,166 (10 to 50 per list) |
| DOI removed by the half rule | 1,083 |
| DOI printed in the pasted text | 597 |

- By domain: physics 907, multidisciplinary 465, biomed 310, humanities 260, cs 224.
- By publisher label (references): Copernicus 320, Palgrave 260, Psychonomic 257, Pleiades
  218, Springer 220, MRS 214, FITEE 202, Springer Fachmedien 167, Allerton 155, RILEM 78,
  Annals of Surgical Oncology 53, JOSS 22.
- Gold semantics are those of test-real (CORPUS-V3.md): the printed fields are not known, so
  T-P4 and E4 are upper bounds, and `false_mm_genuine_clean` is an upper bound, not a gate.

**Disjointness checked** (counts of shared identity keys: DOI, arXiv id, DBLP key, PMID,
normalized title, work id; real-dev-2 by its DOI list):
- corpus-v4 (pools and gold) against pools v1-v3, corpora v1-v3, test-real, real-dev,
  real-dev-2 and the fixtures and goldens: 0 each.
- test-real-2 cited works against the same sets and corpus-v4: 0 each.
- test-real-2 citing articles against the same sets and corpus-v4: 0 each.
- Citing journals shared with test-real and real-dev: 0 (real-dev-2 was checked by its DOI
  list only: cited and citing works).

**Licence.** As for test-real: reference strings are bibliographic facts distributed openly
by Crossref (`SOURCES.toml`, source `crossref-reference-strings`, licence `facts`); they are
used for evaluation only until their publication in the repository is settled.
