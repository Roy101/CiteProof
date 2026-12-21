# Benchmark v3: the held-out test release for the paste track of CiteProof 0.2.0

This file describes `bench/data/corpus-v3`, `bench/data/pools-v3` and
`bench/data/realstrings-v3`. The results on them are reported in EVALUATION.md (section
13.30).

**Why a v3.** corpus-v2 was scored once as the held-out set of the paste track (EVALUATION.md
13.29) and missed the reading targets. From CiteProof 0.2.0 on, the corpus-v2 paste outcomes
are a **development set** of the paste path ("v2-paste-dev"). The 0.2.0 claim about pasted
reference lists, with or without a DOI, rests on corpus-v3 and test-real. Both were built
before anyone ran CiteProof on them, by one sourcing step, and kept sealed until the held-out
scoring.

## corpus-v3 (synthetic renderings of new works)

Built with the procedure of corpus-v2 (EVALUATION.md 2.16), changing only what a new held-out
set needs:

- **Pool generation 3** (`generators/sources/generation.py`, `GENERATION_3`). Other PMC subjects,
  other arXiv categories and submission years, another collaboration, other windows for the
  humanities journals, open-access books and non-English journals, other DataCite subjects,
  other RFC and NIST windows. Rank salts are prefixed `g3/`. Every candidate whose work id,
  DOI, arXiv id, DBLP key, PMID, normalized title (three tokens or more) or related version
  is in pool generation 1 **or** 2 is skipped (`--exclude bench/data/pools --exclude
  bench/data/pools-v2`; `source` refuses generation 3 without both).
- **Pools** (`pools-v3`): 1,306 works. DBLP 586, PubMed Central 284, humanities 194, arXiv
  physics 166, DataCite 47, standards 29. The logs under `pools-v3/logs` list every query,
  every skipped candidate with its reason (14 skipped as "in an earlier pool generation") and
  the request counts. `names`, `vocab` and the first 8,928 doi.org/ra answers are the files
  of pools-v2. 4,410 answers were added for the generated candidate DOIs of this build
  (13,338 rows, 225 batched requests).
- **Build**: `citeproof-bench build --benchmark 3 --splits test --pools bench/data/pools-v3`.
  - Suite seed `20261219`, as-of date `2026-12-19`, version `3.0.0-test`.
  - Split v2 scheme (salt `citeproof-bench/split/v2`, connected components). Only the test
    split is built. Case numbers start after 300.
  - Generators as in v2 (`fabricated@2.0`, donors from the item's own split).
  - Tree hash `3b5901bc5a50bc77bb35eea39e5cc7637c514e2973e70db994efb907aadc5753`.
  - Pool-set hash `02ea5c51c4d74809b5c62ca7324aef20e6ec23ce66922571786d9bb6ba528354`.
  - `verify --corpus bench/data/corpus-v3` rebuilt it byte-identically with TeX Live 2026.
    It also checked the gold schema, splits, sources and licences, and that it is disjoint
    from benchmarks v1 **and** v2 (`_check_disjoint` now takes every earlier major).

| Suite | v3 test | v2 test |
|---|---:|---:|
| `G` genuine | 649 (487 with a DOI, 162 without); cs 317, biomed 138, humanities 100, physics 94 | 627 |
| `F` fabricated | 100 (40 detectable by design) | 100 (42) |
| `C` corrupted | 120 | 120 |
| `W` identifier errors | 199, of which 120 DOI mismatches | 197 (120) |
| `H` hybrids | 70 | 68 |
| `D` duplicates | 5 files, 265 entries | 5 files, 313 entries |
| `S` style | 8 sets; 60 expected, 55 forbidden issues | 8 sets |
| `K` consistency | 9 manuscripts; 26 expected, 38 forbidden issues | 9 |
| `E` synthetic | 56 PDFs (11 PDF compile failures logged in `build-log.json`) | 58 |

Reference classes: `genuine_clean` 521, `genuine_correctable` 122, `genuine_identity_error`
109, `fabricated` 100, `wrong_doi` 93, `hybrid` 70, `genuine_unindexed` 47,
`genuine_broken_doi` 39, `identifier_conflict` 27, `version_mismatch` 10. That is 1,138
references in 54 cases, 29 of them reference cases (`R-test-301` and on).

**Paste track of corpus-v3.** `build --benchmark 3 --track paste` is guarded exactly like
benchmark 2. It needs `--freeze` and a passing `freeze --check`, it refuses `--seed`,
`--case` and other splits, and it appends to `heldout-paste-builds.jsonl` next to the freeze
record. The sourcing step pre-built it once, against a freeze of the sourcing clone, into
the sealed deposit (`sealed-v3/prebuild`). Nobody ran CiteProof on it. It counts as the
"once" build only if the held-out freeze still gives the same tree hash, which it does when
the generator, CSL files and corpus are unchanged:

- 535 documents (477 text, 58 `.docx`) and 18,770 references.
- 10 styles. All 11 noise profiles, 10 documents each. Layouts: list 448, essay 29, single 58.
- Tree hash `8a53663c0752f54e43682d894d06f0c0a457e88fb8f432d351ff49d6b4838165`.

## test-real (real human-formatted reference strings)

`citeproof-bench real-strings` (`generators/sources/realstrings.py`, `real-strings@1.0`)
samples references that published articles printed and deposited with Crossref. A reference
is used when it carries `unstructured` text **and** a DOI asserted by the publisher. The text
is kept exactly; only line breaks inside it become spaces. Gold is the DOI's registry record.
The rules are in the module docstring:

- **Citing articles.** One Crossref list query per publisher prefix and year. There are 34
  prefixes over cs, biomed, physics, humanities and multidisciplinary publishers, and every
  year from 2015 to 2026. Each query asks for one day chosen by rank, and one article per
  query is kept if it has at least 6 usable references.
- **Usable references.** No markup, at least 30 characters, a year, and no other DOI printed.
  At most 20 references per list. Works of pools v1/v2/v3, corpora v1/v2/v3, and the fixtures
  and goldens of the repository are excluded by DOI and title.
- **Halves.** The unit is the **citing journal**: SHA-256 of `citeproof-bench/real-strings/v1|`
  plus the journal's ISSN decides the half. No journal's house style is in both halves. A
  cited DOI that occurs in the dev half is removed from the test half.
  - This is stricter than splitting by the cited work alone. A split by cited work would put
    the same journals' formatting into dev and test, and that is the overfitting that sank
    the v2 held-out reading.
- **No DOI.** In every list, the references whose SHA-256 of `real/nodoi|<citing>|<cited>` is
  even have every printed DOI removed, together with its `doi:` or resolver prefix. Which
  ones is recorded in `meta/references.jsonl` (`doi_stripped`), and the paste gold marks them
  `noise = nodoi`, `doi_input = false`.

Format: a small corpus (`corpus/gold/*.jsonl`, case ids `RS-test-NNN`, every reference
`genuine_clean` with `hard_cases = [real_string]` and `generator_type = REAL-STRING`) and a
paste build (`paste/gold/paste.jsonl`, `paste/cases/<case>/refs.real.txt`, partition track
`paste-real`, style `real-<publisher>`). `record`, `run` and `score` take it unchanged with
`CITEPROOF_BENCH_CORPUS=<...>/corpus` and `CITEPROOF_BENCH_PASTE=<...>/paste`.

**Gold semantics of real strings.**
- The printed fields are not known. `GoldPasteEntry.fields` is the registry record, with
  `doi` only when the text prints it. T-P4 and E4 on real strings therefore count a field
  the citing author wrote differently as a reader error: they are upper bounds.
- An integrity verdict on a real string is a false accusation, because the work exists and
  the publisher matched it.
- `METADATA_MISMATCH` can be right when the citing author erred. `false_mm_genuine_clean` on
  this set is an upper bound, not a gate.

| | real-dev (outside the repository) | test-real (sealed) |
|---|---:|---:|
| lists (citing articles) | 27 | 25 |
| citing journals | 18 | 21 |
| references | 499 | 438 |
| DOI stripped by the hash rule | 267 | 217 |
| DOI printed in the pasted text | 73 | 89 |

**Limits.**
- Few publishers deposit publisher-matched unstructured strings. Every usable string came from
  Springer Nature (Springer, BMC, Nature portfolio, EPJ), Elsevier, Copernicus, Brill and
  (2 strings) ACM.
- The other prefixes deposit structured references only or Crossref-matched DOIs (the yield
  per prefix is in the sampling log).
- test-real has no cs and no humanities strings. The synthetic corpus-v3 covers those domains.
- One real-dev list has 2 references: registry records were missing after the list passed the
  6-reference rule.

**Licence (open item).** Reference strings are bibliographic facts distributed openly by
Crossref (`SOURCES.toml`, source `crossref-reference-strings`, licence `facts`). Whether the
strings of publishers that are not CC BY may be published in the repository is still open.
Until that is settled they are used for evaluation only.

**Disjointness checked** (counts of shared identity keys: DOI, arXiv id, DBLP key, PMID,
normalized title, work id):
- corpus-v3 (pools and gold) against pools v1 and v2, corpora v1 and v2, and the fixtures and
  goldens: 0 each.
- real-dev and test-real against the same sets and against corpus-v3: 0 each.
- Cited DOIs shared by real-dev and test-real: 0.
- Citing journals shared by the halves: 0.
