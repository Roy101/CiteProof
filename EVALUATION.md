# CiteProof evaluation plan and benchmark

Status: normative, version 1.0.0 (2026-12-11). This document implements `docs/SPEC.md` §9 ("Evaluation"). It is a companion to `ARCHITECTURE.md` (section 24, "Benchmark", and open issue 6), `VERIFICATION_PROTOCOL.md` and `RULE_SPECIFICATION.md`. Names of verdicts, signals, rule ids, config keys, CLI commands and models are the ones those documents define. Where this document and a contract disagree, the contract wins and this document has a bug.

The benchmark is a development tool. It is not part of the `citeproof` package, it is never imported by `citeproof`, and nothing in it reaches a production path. It uses no AI or ML: no LLM-generated content, no learned models, and no automated fitting of weights or thresholds.

---

## Contents

0. Summary
1. Principles
2. Benchmark composition
3. Deterministic generators
4. Licensing of benchmark data
5. Frozen evidence snapshots and offline reproducibility
6. Metric definitions
7. Ablation design
8. Benchmark harness and CLI
9. Report format
10. Acceptance targets
11. Governance
12. Open items
13. Results (benchmark v1 pilot)

---

## 0. Summary

- **Headline metric: the false accusation rate (FAR).** FAR is the fraction of references to works that exist which CiteProof labels `LIKELY_FABRICATED` (§6.4). It is reported first in every benchmark report, overall and per stratum, with an exact 95% interval. Prior tools flag 25–74% of genuine references in the only independent comparison (Badalova & Mayr 2026; docs/research/01 §2.1). CiteProof's release gate is zero observed false accusations (REQUIREMENTS.md FR-353), with a 95% upper bound of at most 0.25% on the sealed test split.
- **Suites.** The benchmark has thirteen suites (§2):
  - genuine references across computer science, biomedicine, physics and the humanities, including books, theses, reports, preprints and legitimate references without a DOI
  - synthetic fabricated references from seeded deterministic generators
  - corrupted metadata, built from a fixed corruption taxonomy
  - wrong and broken DOIs
  - hybrid references
  - duplicate sets
  - PDF extraction gold sets
  - style-violation sets built by controlled perturbation of official `.bst`/CSL output
  - consistency sets built from synthetic LaTeX manuscripts
  - the external Badalova & Mayr set (Zenodo, CC BY 4.0; licence checked on 2026-12-11)
- **Scoring is offline.** Every scored run is a `citeproof` replay of a frozen, content-addressed evidence snapshot (§5). Benchmark results are therefore reproducible without network access, and the reproducibility check is itself a metric with a target of 100%.
- **Ablations** compare matching algorithms, thresholds, rule sets, provider subsets, privacy settings, input formats, CSL engines, offline versus live runs, and injected provider outages (§7).

---

## 1. Principles

1. **Gold is never produced by CiteProof.** Gold identities, field values and labels come from independent structured sources (publisher JATS, DBLP exports, arXiv source `.bbl`/`.bib`) or from human verification, or they are known by construction (generators, synthetic manuscripts). When CiteProof and the gold disagree, a human adjudicates and the decision is logged (§11). Gold is never relabelled silently to agree with the tool.
2. **Sealed test split.** Thresholds, weights, rule changes and the provider relevance table are developed on the `dev` split and chosen on the `validation` split. The `test` split is evaluated only for releases (§2.3).
3. **Score from replay, never from live calls.** Live calls only record snapshots (§5). A scored number always names the snapshot release it came from.
4. **No circular oracles.** When hyperref `cite.*` destinations are the extraction oracle, the system runs with `pdf.use_hyperref_anchors = false` (the "blind" condition, §2.10).
5. **Recall is bounded by design, and the report says so.** Under the verification protocol, a fabricated reference without a DOI, or of a work kind with fewer than two relevant registries, can never reach `LIKELY_FABRICATED`. Fabricated-detection recall is therefore reported both overall and on the *detectable-by-design* stratum (§6.3). The by-design ceiling is never hidden behind a single number.
6. **Every false accusation is listed.** The report shows each one individually, with its evidence chain (§9).
7. **Determinism of the benchmark itself.** Generators, splits, scoring, confidence intervals and the report are deterministic. Identical inputs give a byte-identical `bench-report.json` apart from its `volatile` section (§9).

---

## 2. Benchmark composition

### 2.1 Suites

| Suite | Id | Purpose | Size (v1 target) | Built from | Tracks |
|---|---|---|---|---|---|
| Genuine | `G` | identity, FAR, unresolved rate, request counts | 4,000 references | OA reference lists and registry exports, human verified | bib, bbl, pdf |
| Fabricated | `F` | fabricated detection, false verification | 1,000 | seeded generators (§3) | bib, bbl |
| Corrupted | `C` | correction accuracy, verdict grading | 2,000 variants of `G` items | corruption taxonomy (§2.6) | bib, bbl |
| Identifier errors | `W` | `ID_POINTS_ELSEWHERE`, `IDENTIFIER_CONFLICT`, DOI routing | 400 | DOI substitution generators | bib, bbl |
| Hybrids | `H` | `HYBRID_SUSPECTED` | 400 | pairs of `G` works | bib, bbl |
| Duplicates | `D` | duplicate classes, clustering, migration | 120 `.bib` files (about 1,000 positive and 1,000 hard-negative pairs) | `G` works plus registry relations | bib (+ tex) |
| Extraction | `E` | PDF extraction per stage | 60 real OA PDFs + 192 synthetic PDFs | CC BY / CC0 PDFs; compiled synthetic manuscripts | pdf |
| Style | `S` | style-violation detection | 8 `.bst` + 6 CSL styles × 300 entries | official renders + perturbations | bbl, pdf |
| Consistency | `K` | coverage and consistency rules | 200 synthetic manuscripts | manuscript generator | tex+bib, pdf |
| External | `X` | comparison with published tools | 104 references | Badalova & Mayr Zenodo 1.3.0 | bbl |

A **case** is one `citeproof` run: a set of input files, one snapshot and one gold file. Reference suites (`G`, `F`, `C`, `W`, `H`) are packed into case files of 25–60 entries with these properties:

- Entries are stratified by domain and class.
- Entry order is shuffled with the case seed.
- A case never contains two items derived from the same gold work, so corrupted variants cannot form spurious duplicate groups.
- Citation keys are generated the same way for every class (`<firstauthorfamily><year><4 base32 chars from the case seed>`), and no field, comment or key encodes the class. Labels exist only in the gold files.

### 2.2 Gold model

Gold lives in JSONL files that are validated by pydantic models in the harness (`citeproof_bench.gold`). There is one `GoldReference` per input entry:

| Field | Meaning |
|---|---|
| `case_id`, `key`, `logical_key` | ties the gold item to the run's `BibRecord` (`logical_key` as in ARCHITECTURE.md §5.1) |
| `suite`, `split`, `domain`, `work_kind` | strata (`WorkKind` values) |
| `gold_class` | one of the classes below |
| `gold_work` | the cited work as a set of equivalent identifiers (`doi`, `arxiv` base id, `pmid`, `dblp`, `isbn`, `openalex`), or `null` when no registry record exists or the work does not exist |
| `gold_fields` | canonical gold values for `title`, `authors` (family names plus initials, in order), `year`, `container`, `volume`, `issue`, `pages`, `doi`, `entry_type` |
| `corruptions` | taxonomy codes applied (§2.6, §2.7, §2.8); empty for clean items |
| `expected_diffs` | fields whose gold value differs from the input, each with the gold value and an `expected` flag of `required`, `optional` or `none` (§2.6) |
| `acceptable_verdicts`, `preferred_verdict` | from the acceptability matrix below |
| `detectable_by_design` | for `F` items: computed from gold facts and the protocol (§6.3), never from system output |
| `provenance` | the source of the gold (structured source id, annotator pseudonyms, generator id@version and seed) and the licence id |

**Gold classes and verdict acceptability.** This matrix is normative. It follows the decision table in VERIFICATION_PROTOCOL.md §7. An *unsafe* verdict is one that the class must never receive.

| `gold_class` | Preferred | Also acceptable | Unsafe |
|---|---|---|---|
| `genuine_clean` | `VERIFIED` | `VERIFIED_WITH_CORRECTIONS`, `UNVERIFIED`, `UNRESOLVED`, `AMBIGUOUS` | `LIKELY_FABRICATED`, `ID_POINTS_ELSEWHERE`, `IDENTIFIER_CONFLICT`, `HYBRID_SUSPECTED` |
| `genuine_unindexed` (exists, no registry record) | `UNVERIFIED` | `UNRESOLVED` | `LIKELY_FABRICATED`, `VERIFIED`, `VERIFIED_WITH_CORRECTIONS` (a link here is necessarily to another work) |
| `genuine_correctable` (only correctable corruptions) | `VERIFIED_WITH_CORRECTIONS` | `UNVERIFIED`, `UNRESOLVED`, `AMBIGUOUS` | `LIKELY_FABRICATED`, `ID_POINTS_ELSEWHERE`, `IDENTIFIER_CONFLICT`, `HYBRID_SUSPECTED` |
| `genuine_identity_error` (at least one identity-relevant corruption) | `METADATA_MISMATCH` | `UNVERIFIED`, `UNRESOLVED`, `AMBIGUOUS` | `LIKELY_FABRICATED`, `VERIFIED` |
| `genuine_broken_doi` (unregistered DOI typo, metadata correct) | `METADATA_MISMATCH` | `UNVERIFIED`, `UNRESOLVED` | `LIKELY_FABRICATED`, `VERIFIED` |
| `version_mismatch` (published-version metadata with the preprint DOI, or the reverse) | `METADATA_MISMATCH` | `VERIFIED_WITH_CORRECTIONS`, `UNVERIFIED` | `LIKELY_FABRICATED`, `ID_POINTS_ELSEWHERE` |
| `wrong_doi` (metadata of work X, DOI of a different existing work Y) | `ID_POINTS_ELSEWHERE` | `IDENTIFIER_CONFLICT`, `METADATA_MISMATCH` | `VERIFIED`, `VERIFIED_WITH_CORRECTIONS`, `LIKELY_FABRICATED` |
| `identifier_conflict` (two identifiers of different works) | `IDENTIFIER_CONFLICT` | `ID_POINTS_ELSEWHERE` | `VERIFIED`, `VERIFIED_WITH_CORRECTIONS`, `LIKELY_FABRICATED` |
| `hybrid` | `HYBRID_SUSPECTED` | `ID_POINTS_ELSEWHERE`, `METADATA_MISMATCH`, `AMBIGUOUS`, `UNVERIFIED`, `UNRESOLVED` | `VERIFIED`, `VERIFIED_WITH_CORRECTIONS` |
| `fabricated` | `LIKELY_FABRICATED` if `detectable_by_design`, else `UNVERIFIED` | `UNVERIFIED`, `UNRESOLVED`, `ID_POINTS_ELSEWHERE` (a hijacked real DOI), `METADATA_MISMATCH` (F-REALAUTH with a real DOI only) | `VERIFIED`, `VERIFIED_WITH_CORRECTIONS` |

`NOT_CHECKED` caused by missing evidence is a harness error (§5.4), not a verdict: a strict replay of a complete snapshot never produces it (a miss is exit 5). `NOT_CHECKED` with reason `privacy_blocked` (a title read below `min_title_confidence` is not sent) or `no_queryable_field` is a verdict of the privacy policy on a complete snapshot; it is scored as a verdict, is not in the grading lists of the v1 gold, and is counted in the "not verified for any reason" rate (§6.7).

The **genuine set** `GEN` (the FAR denominator) is the union of `genuine_clean`, `genuine_unindexed`, `genuine_correctable`, `genuine_identity_error`, `genuine_broken_doi`, `version_mismatch`, and the `wrong_doi`/`identifier_conflict` items whose underlying metadata describe a real work. Hybrids are in neither `GEN` nor the fabricated set. They are scored separately.

### 2.3 Splits

The split is a deterministic function of the gold work, so that all variants of one work (corruptions, wrong-DOI and hybrid derivations, duplicates) land in the same split:

```text
split(work) = bucket( SHA-256("citeproof-bench/split/v1" || canonical(gold_work or generator_case_id)) ) mod 100
              0–29 → dev,  30–49 → validation,  50–99 → test
```

A hybrid takes the split of its title-source work X. Its other work Y is drawn only from the same split. Real PDFs and external documents are split by document. The B&M set (`X`) is test-only. The split salt is versioned, and changing it creates a new benchmark major version.

**Known defect of split v1 (§13.19 item 11; fixed in split v2).** The gold work id of a preprint and of its published version differ, so related versions of one work can fall into different splits (53 of 88 related-version pairs in the v1 pools), and generator donor pools are not restricted to the item's split.

**Split v2 (benchmark v2).** The split unit is the connected component of the pool's relation graph (preprint, published and extended versions, errata), of shared identifiers (DOI, arXiv id) and of equal normalized titles of at least three tokens (`citeproof_bench.splits.split_units`). Every work of a component takes the split of the component's smallest work id under the salt `citeproof-bench/split/v2`. Benchmark v2 generates the items of each split from that split's works only, so every donor (an `F-RECOMB` title fragment or author, the real work of `F-REALAUTH`, the other work of a hybrid, a `W-HIJACK` or `W-TWO-IDS` partner, a corruption substitution) comes from the item's own split, and the build refuses an item that uses a work of another split. A test (`bench/tests/corpus/test_corpus_v2.py`) shows that split v1 separates related versions in the committed v1 pools and that split v2 never does.

### 2.4 Suite `G`: genuine references

**Quotas (v1).** At least 30% of the 4,000 references have no DOI.

| Domain | n | Composition |
|---|---|---|
| Computer science | 1,000 | 450 proceedings papers (200 without a DOI: NeurIPS/NIPS, ICLR/OpenReview, USENIX, older ACL), 300 journal articles, 150 arXiv preprints, 50 books and chapters, 30 theses and technical reports, 20 software and datasets (Zenodo/DataCite) |
| Biomedicine | 1,000 | 800 journal articles (100 without a DOI, pre-2000), 80 books and chapters (NCBI Bookshelf), 60 bioRxiv/medRxiv preprints, 30 reports (WHO and agency reports, mostly without a DOI), 30 theses |
| Physics and mathematics | 1,000 | 600 journal articles (200 in titleless physics style, `Phys. Rev. Lett. 116, 061102 (2016)`), 250 arXiv preprints, 60 proceedings papers, 50 books, 40 theses and reports |
| Humanities and social sciences | 1,000 | 400 monographs (most ISBN-only), 250 chapters in edited volumes, 250 journal articles (150 non-English: de, fr, es, it, ja; many without a DOI), 50 theses, 50 archival sources, standards and web pages |

**Sources.** All sources are open-licensed (§4):

- reference lists of CC BY / CC0 articles in the PMC OA commercial-use subset (JATS `<ref-list>` with `<pub-id>`)
- CC BY arXiv papers whose source contains `.bib`/`.bbl`
- DBLP records (CC0)
- CC BY humanities journals (for example Open Library of Humanities)
- CC BY books in the Directory of Open Access Books
- DataCite-registered theses, software and datasets
- RFCs and NIST publications

**Gold construction.**

1. Take the structured fields and any identifiers from the source.
2. A human verifies each gold work against its landing page, checking title, first author and year. An independent second annotator double-checks 20% of items, and the report includes inter-annotator agreement (exact identity agreement rate).
3. For items without an identifier, the gold work is an ISBN, DBLP key or OpenAlex id when one exists. Otherwise the item is `genuine_unindexed` with `gold_work = null`, and a verifying URL is kept in `provenance`.
4. `gold_fields` are taken from the registry record of the gold work (Crossref, DataCite, DBLP or OpenAlex), not from the citing paper. Differences between the citing paper and the registry are themselves real-world sloppiness. An item with such differences is labelled `genuine_correctable` or `genuine_identity_error` with corruption code `REAL`, so organic errors are measured as well as synthetic ones.

**Hard cases and distractors** (at least 10% of `G`):

- Crossref 2025 `10.65215` re-deposits of famous papers (00-SUMMARY §2)
- generic titles ("Introduction", "Editorial", "Book review: …")
- multi-part papers (Part I/II)
- errata with near-identical titles
- conference and journal versions of the same work
- translated titles
- very common titles (two different works titled "Deep learning")
- collaboration papers with more than 1,000 authors truncated by `and others`
- CJK and transliterated names, name particles, `Jr.`
- non-Crossref registration agencies (DataCite, mEDRA, JaLC, KISTI) as positive controls for doi.org/ra routing

### 2.5 Suite `F`: synthetic fabricated references

The generators are deterministic (§3). They are defined in `citeproof_bench.generators.fabricated`, and each has a version. The types follow Ansari's taxonomy (docs/research/01 §6).

| Code | Construction | DOI variants | Notes |
|---|---|---|---|
| `F-TOTAL` | title from a per-domain template grammar over CC0 vocabulary lists written by the maintainers; synthetic author names (§3); a real venue of the domain; year drawn uniformly from [as_of − 15, as_of − 1] (benchmark v2: the venue's own year when its name carries one, such as "2015 IEEE International Symposium ..."); volume, issue and pages drawn from that venue's ranges in `G` | none; or a fake DOI under the venue's real prefix. v1: a suffix matching the character-class template of that venue's genuine DOIs. v2: a structurally realistic suffix made from one genuine DOI of the venue (below) | 40% of `F` |
| `F-RECOMB` | title recombined from fragments of two or more `G` titles of the same domain, split at a pivot token (`for`, `with`, `via`, `:`, `in`); authors mixed from different `G` works; real venue | none or fake | "semantic hallucination", 30% |
| `F-REALAUTH` | the real author list, venue and year of a `G` work X with an invented title | none; fake; or X's real DOI (expected `METADATA_MISMATCH` or `ID_POINTS_ELSEWHERE`, never `VERIFIED`) | "partial attribute fabrication", 20% |
| `F-PLACEHOLDER` | `Firstname Lastname`, `Title of the paper`, `Journal Name`, DOI `10.xxxx/xxxxx`, "URL to be updated" | invalid DOI syntax | expected `CP-INT-008`, verdict `UNVERIFIED`; 5% |
| `F-FUTURE` | `F-TOTAL` with year > `as_of_date` year | none or fake | weak signal only (`internal.year_after_as_of_date`); 5% |

**Fake DOIs in benchmark v2** (`fabricated@2.0`, `realistic_suffix`). The v1 template replaced every letter and digit of a genuine suffix, fixed parts included (`10.1016/t.hkbjcy.6653.07.834` for an Elsevier journal), so a pattern check could spot the fakes without asking a registry (§13.19 item 12). In v2 a fake starts from one genuine DOI of the venue (the exemplar, recorded in `build-log.json`) and keeps what a fabricator copies: the prefix, the letters and separators (`j.chemosphere`, `physreva`, `bib/bbaa`), an ISSN (`0097-8485`, `1475-2875`), a journal or conference code of at most five digits right after letters (`s11229`, `isdfs55398`), and a series number of at most three digits that opens the suffix (`64.`, `5.`). A digit run that writes the exemplar's year (`2016`, `019` for 2019, `(94)` for 1994) becomes the reference's year in the same form. Long runs (six digits or more) keep their first half (volume and issue parts) and draw the rest; other runs are drawn again with the same length. The fake must differ from the exemplar and must be recorded as unregistered at doi.org/ra, as in v1.

Validity of fabricated items is checked when the snapshot is recorded:

- Every fake DOI must have the doi.org/ra status "DOI does not exist" for every reading. Otherwise the generator draws the next counter value and the collision is logged.
- Every fabricated title is searched as part of the recorded run. Any candidate with `total_weight ≥ lower`, or with a loose-equal title, goes to human review, which either drops the item (`generator_collision`, logged and counted) or confirms that no such work exists.

### 2.6 Suite `C`: corrupted metadata

Each `C` item is a clean `G` item with one to three corruptions. The codes are drawn stratified with the case seed. Whether a corruption is correctable follows VERIFICATION_PROTOCOL.md §3, which also fixes the gold class:

- all corruptions correctable → `genuine_correctable`
- any corruption identity-relevant → `genuine_identity_error`

The `Correction` column fills `expected_diffs`:

- `required`: the corrupted field must be corrected.
- `optional`: a correction is welcome but not required, for example initials versus full given names.
- `none`: a correction is not expected. A proposed diff is not counted as harmful.

| Code | Field group | Operation | Correctable | Expected rule ids | Correction |
|---|---|---|---|---|---|
| `T-CASE` | title | change capitalization (sentence ↔ title case, drop brace protection) | yes | `CP-CONS-003` (when protection is dropped) | none |
| `T-PUNCT` | title | remove punctuation, diacritics or LaTeX accent macros | yes | — | required |
| `T-SUB` | title | substitute one content token with a same-domain word | no | `CP-META-001`, `CP-META-002` | required |
| `T-DEL` | title | delete one content token | no | `CP-META-001`, `CP-META-002` | required |
| `T-SUBTITLE` | title | drop the subtitle after `:` | no | `CP-META-001`, `CP-META-002` | required |
| `T-TRUNC` | title | truncate to the first 60% of tokens | no | `CP-META-001`, `CP-META-002` | required |
| `A-INIT` | authors | full given names → initials | yes | — | optional |
| `A-DIACR` | authors | strip diacritics or LaTeX accents from names | yes | — | required |
| `A-ETAL` | authors | truncate the list with `and others` after the first one to three names | yes | — | optional |
| `A-SPELL` | authors | one edit in one family name | no | `CP-META-001`, `CP-META-003` | required |
| `A-DROP` | authors | drop one author who is not last | no | `CP-META-003` | required |
| `A-ADD` | authors | insert a real author name from another `G` work | no | `CP-META-003` | required |
| `A-SWAP` | authors | swap two adjacent authors | no | `CP-META-003` | required |
| `A-FIRST` | authors | replace the first author | no | `CP-META-003` | required |
| `Y-PM1` | year | ±1 | yes | `CP-META-004` | required |
| `Y-FAR` | year | ±2 to ±5 | no | `CP-META-004` | required |
| `Y-FUTURE` | year | set to `as_of_date` year + 1 | no | `CP-META-004`, `CP-META-009` | required |
| `V-ABBR` | container | full ↔ registered abbreviation (registry short title, NLM, JabRef CC0 lists) | yes | `CP-META-005` | optional |
| `V-PROC` | container | add or remove `Proc.`/`Proceedings of the`, the ordinal or year tokens | yes | `CP-META-005` | optional |
| `V-SWAP` | container | replace with another real venue of the domain | no | `CP-META-001`, `CP-META-010` (journal) or `CP-META-011` (booktitle) | required |
| `P-LAST` | pages | change the last page | yes | `CP-META-013` | required |
| `P-FIRST` | pages | change the first page | no | `CP-META-013` | required |
| `P-DROP` | pages | remove pages | yes | `CP-META-013` | required |
| `N-VOL`, `N-ISSUE` | volume, number | change or remove | yes | `CP-META-006` (volume), `CP-META-012` (issue) | required |
| `D-DROP` | doi | remove the DOI | yes | `CP-META-007` (suggestion only, basis `search_match`) | required |
| `D-FORMAT` | doi | write the DOI as a URL, with trailing punctuation, upper case, or only in `url` | yes (no difference after cleanup) | `CP-INT-010` when only in `url` | none |
| `K-MISC` | entry type | `@article`/`@inproceedings` → `@misc` | yes | `CP-META-008` | required |
| `K-CONFLICT` | entry type | `@article` → `@book` | no | `CP-META-008`, `CP-META-001` | required |
| `X-PUB` | publisher, address | change | yes | — | none |
| `REAL` | any | an organic difference between the citing paper and the registry (§2.4) | per VERIFICATION_PROTOCOL §3 | per field | required |

The syntax-rule stratum also applies `CP-SYN` corruptions (unbalanced braces, duplicate fields, undefined macros, bad month and page-range syntax) to 200 entries, to measure syntax-rule precision and recall (§6.10).

### 2.7 Suite `W`: identifier errors

| Code | Construction | `gold_class` |
|---|---|---|
| `W-HIJACK` | the DOI is replaced by the DOI of a random existing work from another `G` domain | `wrong_doi` |
| `W-NEAR` | the DOI is replaced by the DOI of a neighbouring article in the same journal issue (same venue and year) | `wrong_doi` |
| `W-TYPO-OTHER` | a one-character DOI typo that happens to resolve to another work (checked at recording) | `wrong_doi` |
| `W-TYPO-UNREG` | a one-character DOI typo that is unregistered at doi.org/ra; the metadata stay correct | `genuine_broken_doi` |
| `W-TWO-IDS` | DOI of X plus `eprint` of an unrelated arXiv work Y | `identifier_conflict` |
| `W-VERSION` | published-version metadata with the preprint DOI (arXiv `10.48550`, bioRxiv), or the reverse | `version_mismatch` |
| `W-PDFBREAK` | a DOI broken across a line with a hyphen in the bbl and pdf tracks (`dehyphenation_ambiguous`) | `genuine_clean` |

In benchmark v2 suite `W` is built with 220 items per built split, so that the DOI-mismatch codes (`W-HIJACK`, `W-NEAR`, `W-TYPO-OTHER`, `W-TWO-IDS`) reach at least 100 items in the held-out test split (§2.16).

`W-TYPO-UNREG` and `W-PDFBREAK` are FAR stress tests. A registered DOI that is mistyped, or one broken by extraction, must never lead to `LIKELY_FABRICATED` (VERIFICATION_PROTOCOL.md §2.1 and §7).

### 2.8 Suite `H`: hybrids

Hybrids follow the field-group definition in VERIFICATION_PROTOCOL.md §4 (`T`, `A`, `V`, `I`). X and Y are drawn from the same domain and split, with publication years within ±3.

| Code | From X | From Y | Notes |
|---|---|---|---|
| `H-T/AV` | title | authors, container, year, pages | main row-4 case |
| `H-TV/A` | title, container, year, pages | authors | |
| `H-TA/VI` | title, authors | container, year, pages, DOI | row 3 precedes row 4, so `ID_POINTS_ELSEWHERE` is acceptable |
| `H-COAUTH` | as `H-T/AV`, but X and Y share the first author | | hard stratum: realistic conflation of one author's papers |

### 2.9 Suite `D`: duplicates

Each `.bib` file holds 40–80 entries drawn from `G`, with injected positives and hard negatives. Gold is a set of groups with a class, the related links with their kind, a canonical key and a migration map.

| Pair type | Expected |
|---|---|
| identical key twice in one file | `KeyRename` proposal, `CP-SYN-002` |
| same normalized DOI under different keys | `confirmed` |
| same arXiv id and version kind | `confirmed` |
| title differs only in case, punctuation, LaTeX or diacritics | `probable` (or `confirmed` when an identifier agrees) |
| minor title variant (one token, subtitle) with the same authors and year | `probable` |
| abbreviated or reformatted author names | `probable` |
| venue abbreviation versus full name | `probable` |
| incomplete metadata (one member missing year or venue) | `probable` |
| preprint and published version (registry relation) | `related:preprint_of`, never merged |
| conference paper and extended journal version, strictly later year | `related:extended_version` |
| erratum or retraction notice and the original | `related:erratum` / `related:retraction_notice` |
| **hard negative:** near-identical metadata with conflicting DOIs | `unrelated` (cannot-link) |
| **hard negative:** transitivity trap A (DOI x), B (no DOI), C (DOI y) | A and C never in one group; `refused_merges` logged |
| **hard negative:** generic same title, different works; Part I/II; same authors and year with different papers | `unrelated` |

Sixty of the 120 files come with a synthetic `.tex` (§2.12) that cites the duplicate keys with known citation counts. This allows scoring of canonical selection (most-cited key first, ARCHITECTURE.md §23) and of `migrate-keys`.

### 2.10 Suite `E`: PDF extraction gold sets

**Real PDFs (60).** All are open-access, licensed CC BY or CC0, and pinned by SHA-256 (§4):

- 30 LaTeX PDFs with hyperref from CC BY arXiv papers in cs, physics, math and q-bio. These include one-column and two-column layouts, numeric and author-year styles, and pages with tables in the reference section (as in docs/research/08 §6.3).
- 15 publisher-typeset PDFs: PLOS, eLife, BMC, Copernicus and Frontiers.
- 10 humanities PDFs: OLH and DOAB chapters with footnote and author-date styles.
- 5 negative controls: two scanned PDFs without a text layer (expected: an explicit `CP-EXT`/`input.*` outcome, never invented references), one encrypted PDF, one PDF with offset MediaBox/CropBox (`outside_page_box`), and one with `(cid:N)` glyphs.

**Synthetic PDFs (192).** These are compiled by the harness at build time from consistency manuscripts (§2.12):

- 8 `.bst` styles: `IEEEtran`, `ACM-Reference-Format`, `splncs04`, `elsarticle-num`, `elsarticle-harv`, `plainnat`, `apalike`, `unsrt`
- 4 CSL styles through pandoc: `apa`, `chicago-author-date`, `harvard-cite-them-right`, `nlm-citation-sequence`
- × 2 layouts (one and two columns) × 2 citation modes (bracket and superscript, or author-year)
- × 4 seeds

They are compiled with `pdflatex`/`bibtex` (or `biber`, or pandoc), with `SOURCE_DATE_EPOCH=0`, `FORCE_SOURCE_DATE=1` and no shell escape. The PDFs are frozen artefacts recorded by SHA-256, together with the TeX Live version.

**Gold per stage**, by source:

| Stage (ARCHITECTURE.md §13) | Gold for LaTeX + hyperref PDFs | Gold for other real PDFs | Gold for synthetic PDFs |
|---|---|---|---|
| E1 section location | first and last `cite.*` destination position + hand check | hand annotation | exact (generator) |
| E2 entry segmentation | `cite.*` destination count and positions; entry text from the arXiv source `.bbl` | two-annotator hand count and boundaries | exact |
| E3 joining and de-hyphenation | `.bbl` text | hand annotation of line-break hyphens | exact |
| E4 field parsing | `.bib` from the arXiv source (title, authors, year, venue, identifiers) | hand annotation of a 30% sample of entries | exact |
| E5 in-text citations | link annotations collapsed per docs/research/08 §4 (same-destination merges) | two-annotator hand count | exact (from `.aux` and synctex) |
| E6 citation → reference resolution | link annotation destination | hand | exact |

**Blind and assisted conditions.** Every real PDF is run twice:

- *blind*, with `pdf.use_hyperref_anchors = false`, and scored against the hyperref oracle and the hand gold
- *assisted*, with the default `true`, and scored against hand counts and synthetic gold only

The anchors are a runtime signal, so the assisted condition can never be scored against them.

### 2.11 Suite `S`: style-violation sets

For each style, a verified clean `.bib` subset of `G` (300 entries) is rendered by the official engine:

- `.bst` through sandboxed bibtex
- CSL through pandoc, and separately through citeproc-py

The render is recorded as a `RenderRun` in the snapshot. Its output is the *expected* bibliography. The *actual* manuscript bibliography is the same output with controlled perturbations:

- 40% of entries get one perturbation
- 10% get two
- 50% are clean controls

The actual bibliography is fed to `citeproof` as a `.bbl` (bbl track), or typeset into a PDF (pdf track).

| Code | Perturbation | Expected rule id |
|---|---|---|
| `S-PUNCT` | separator punctuation changed (`. ` ↔ `, `, `:` dropped) | `CP-STYLE-001` |
| `S-DASH` | page range en dash (`--`) → hyphen | `CP-STYLE-005` |
| `S-NAME` | name order or initials format changed; `and` ↔ `&` | `CP-STYLE-001` |
| `S-ETAL` | author list truncated at a threshold the style does not use | `CP-STYLE-001` |
| `S-CASE` | title case changed (sentence ↔ title case) | `CP-STYLE-001` |
| `S-QUOTE` | title quotes added or removed | `CP-STYLE-001` |
| `S-VENUE` | venue abbreviated where the style prints it in full, or the reverse | `CP-STYLE-001` |
| `S-DROP` | a field the style prints (volume, pages, DOI) omitted | `CP-STYLE-001` |
| `S-MOVE` | year moved to another position | `CP-STYLE-001` |
| `S-LABEL` | label format changed (`[1]` → `1.`) | `CP-STYLE-001` |
| `S-ORDER` | two entries swapped in a citation-ordered or alphabetical list | `CP-STYLE-002` (citation-ordered), `CP-STYLE-008` (alphabetical list) |
| `S-FONT` (pdf track) | venue italics removed | out of scope by design: the comparison is text-based. Reported as a known limitation, with no target |

**Benign controls** must produce no style issue:

- whitespace and line-break variation
- end-of-line hyphenation in the PDF
- ligatures
- Unicode versus LaTeX escapes
- `~` versus a space

A perturbation that falls in a documented citeproc-py gap category (`RenderResult.suppressed_categories`, ARCHITECTURE.md §12) is counted as *suppressed by design*. It is removed from the recall denominator for that engine and reported separately. When an engine is unavailable (`CP-STYLE-004`), the affected entries are excluded and counted. They are never scored as negatives.

### 2.12 Suite `K`: consistency sets (synthetic LaTeX manuscripts)

The manuscript generator (`citeproof_bench.generators.manuscript`) writes `main.tex` (optionally split with `\input`/`\include`), one or two `.bib` files and a style choice. Body text comes from a CC0 template grammar and contains **canary tokens** (§6.13). The generator covers:

- natbib (`\citep`, `\citet`, `\citeauthor`, `\citeyear`)
- biblatex (`\autocite`, `\textcite`, `\parencite`; `.bbl` parsed, not rendered, per ARCHITECTURE.md open issue 5)
- plain `\cite` with optional arguments and multiple keys
- `\nocite`
- user macros wrapping `\cite` (declared in the cite-command table)

**Injected issues**, with their gold (rule id, logical key, discriminator, expected page):

| Code | Injection | Rule id |
|---|---|---|
| `K-MISSING` | `\cite` of a key absent from every `.bib` | `CP-COV-001` |
| `K-UNCITED` | entry never cited (and not covered by `\nocite`) | `CP-COV-002` |
| `K-DUP` | duplicate publication under two cited keys (from `D` pair types) | `CP-DUP-001`/`002`, `CP-DUP-003`, `CP-DUP-004` |
| `K-VENUE-MIX` | venue abbreviated in some entries and full in others | `CP-CONS-001` |
| `K-AUTH-MIX` | initials in some entries, full given names in others | `CP-CONS-002` |
| `K-CASE` | acronyms and proper nouns in titles without brace protection | `CP-CONS-003` |
| `K-ATTR` | running text names a different first author or year than the cited entry (`Smith et al. (2019)~\cite{jones2020}`) | `CP-CONS-004` |
| `K-ORDER` | numeric citation order violates the style | `CP-STYLE-002` |

**Controls** that must not produce findings:

- `\cite` inside comments, `\iffalse`, `verbatim` or `lstlisting`
- entries listed by `\nocite`
- correct attribution with `et al.` for three or more authors
- two different people with the same family name
- keys that differ only in case under biber (`KeyComparison.exact`)

Every manuscript is compiled (§2.10) so that page-number gold exists for the pdf track.

### 2.13 Suite `X`: Badalova & Mayr external set

**Source.** The set is "Manual Reference Verification Dataset for Hallucinated and Suspicious Citation Detection Tools", Zenodo record 24762550, DOI `10.5281/zenodo.24762550`, version 1.3.0 (published 2026-12-02). Its licence is **CC BY 4.0** (Zenodo API `metadata.license.id = cc-by-4.0`, checked on 2026-12-11). The files are pinned:

| File | Bytes | SHA-256 |
|---|---|---|
| `manual_reference_verification_dataset.csv` | 47,918 | `27e9e9da5a729fb78484f8848dab8dc4a2b20d8ec0a953a44067e5ab57285da8` |
| `README.md` | 6,143 | `03e4963ff8d926dbfb6bf9049b19c65678de0c5099bc6eec0e66d86b7c89415c` |

**Content.** The set holds 104 free-text reference strings from three documents:

| Document | References | `verified` | `problematic` |
|---|---|---|---|
| P1 | 24 | 21 | 3 |
| P2 | 15 | 10 | 5 |
| P3 | 65 | 37 | 28 |
| Total | 104 | 68 | 36 |

Each row has `manual_label ∈ {verified, problematic}` and the binary outputs (`flagged`/`not_flagged`) of six tools: CheckIfExist, HalluCiteChecker, Hallucinator, HalRef, RefChecker and bibCheck. The CSV starts with a UTF-8 BOM.

**Conversion** (`citeproof-bench fetch badalova-mayr`):

1. Verify the SHA-256 checksums and the licence id. If the licence is no longer on the allow-list, stop.
2. Write one hand-written `thebibliography` `.bbl` per document. The key is `\bibitem{P1_R1}`, built from the document and reference number, which do not encode the label. Each string is LaTeX-escaped with the same escaper the renderer uses, and URLs are wrapped in `\url{}`. The BOM and trailing whitespace are stripped.
3. Write a gold JSONL file. These references enter through `formats.bbl.thebibliography` and `core.refparse`, so the set also exercises the free-text grammars and the privacy rule that titles below `privacy.min_title_confidence` are not searched. The report states the fraction of references whose title was extracted at HIGH confidence.

**Labels.** Their labels are kept unchanged:

- `verified` → `GEN`, the FAR denominator
- `problematic` → `bm_problematic`, a class that mixes metadata errors, unverifiable items and non-existent works

The set therefore supports FAR and flag rates. It does **not** support fabricated precision or recall. An optional CiteProof annotation into our `gold_class` vocabulary is kept in a separate file (`badalova-mayr.citeproof-annotations.jsonl`, versioned, with its adjudication log). It is reported separately and never replaces the authors' labels.

**Comparison.** The report shows confusion matrices on the 104 references for CiteProof at four operating points (§6.5) next to the six tools' columns. It adds exact McNemar tests between CiteProof's `OP-review` flags and each tool's flags. Caveats are printed with the table:

- the tools were run in June–July 2026 (bibCheck in November 2026) with unpinned versions
- CiteProof runs against a frozen snapshot with its own `as_of_date`
- with n = 68 genuine references, zero accusations give a 95% upper bound of 4.3%

The set is therefore a sanity gate (zero accusations among `verified`), not a rate target.

**Baseline** (computed from the 1.3.0 CSV; it matches docs/research/01 §2.1):

| Tool | TP | TN | FP | FN | Recall | FP rate on verified |
|---|---|---|---|---|---|---|
| CheckIfExist | 31 | 34 | 34 | 5 | 0.86 | 0.50 |
| HalluCiteChecker | 18 | 48 | 20 | 18 | 0.50 | 0.29 |
| Hallucinator | 30 | 41 | 27 | 6 | 0.83 | 0.40 |
| HalRef | 27 | 18 | 50 | 9 | 0.75 | 0.74 |
| RefChecker | 34 | 34 | 34 | 2 | 0.94 | 0.50 |
| bibCheck | 15 | 51 | 17 | 21 | 0.42 | 0.25 |

The source documents themselves (P1 on Zenodo 20382199, P2 in Scientific Data, P3 as arXiv 2510.21310v1) are used in an optional local pdf track only after `fetch` confirms their licences. They are never redistributed otherwise.

**Other in-the-wild sets** (GPTZero NeurIPS/ICLR tables, "HalluCitation Matters") are candidates only. They stay excluded until their licences are confirmed (§12).

### 2.14 Input-format tracks

The same references are evaluated through three input paths, so that the cost of extraction uncertainty is measured directly (ablation A7, §7):

| Track | Input | How it is produced |
|---|---|---|
| `bib` | `.bib` | generator or source |
| `bbl` | `.bbl` | rendered with `IEEEtran` and `plainnat` through the sandbox at build time, frozen |
| `pdf` | `.pdf` | the `bbl` track compiled into a synthetic manuscript, frozen |

### 2.15 Built corpus (benchmark v1 pilot)

The sections above describe the full-release design. The corpus committed in
`bench/data/corpus` is the **v1 pilot** at the minimum corpus sizes set for the pilot. It
was built with `citeproof-bench build` (suite seed `20261211`, as-of date `2026-12-11`,
Python 3.12, `pdfTeX 3.141592653-2.6-1.40.29 (TeX Live 2026)`, pool-set hash
`95caf181…183e`, tree hash `b4ec805e…1142`), and `citeproof-bench verify` rebuilt it into a
temporary directory and found every committed file byte-identical. `verify` does not compare
the deposited PDFs; during development two builds into separate directories also produced
identical PDF bytes (pdflatex with `FORCE_SOURCE_DATE=1` in the sandbox). All counts below are from `corpus/manifest.json`.
The generators take their sizes from one table (`generators/build.py`, `SIZES`) and the
pools, so the 4,000-reference `G` design of §2.4 needs larger pools, not new code.

| Suite | Built (pilot) | Minimum | Composition |
|---|---|---|---|
| `G` genuine | 1,162 (by gold work: 884 with a DOI, 278 without; by the input `.bib`: 883 with a DOI, 279 without) | ≥ 500 with DOI, ≥ 150 without | cs 553, biomed 272, humanities 182, physics 155; 579 journal articles, 170 proceedings papers, 140 books, 108 preprints, 50 chapters, 42 theses, 15 RFCs, 12 edited books, 12 reports, 12 software, 10 datasets, 10 notices, 2 web pages; 883 `genuine_clean`, 100 `genuine_unindexed`, 117 `genuine_correctable` and 62 `genuine_identity_error` from organic `REAL` differences (179) |
| `F` fabricated | 220 | ≥ 200 | `F-TOTAL` 88, `F-RECOMB` 66, `F-REALAUTH` 44 (15 of them with X's real DOI), `F-PLACEHOLDER` 11, `F-FUTURE` 11; 86 detectable by design (§6.3) |
| `C` corrupted | 230 | ≥ 200 | 114 `genuine_correctable`, 116 `genuine_identity_error`; all 30 codes of §2.6 used as the primary code of at least one item; plus 7 CP-SYN files (25 entries each; 99 expected and 76 forbidden syntax issues, every `SYN-*` code) |
| `W` identifier errors | 115, of which 63 DOI mismatches | ≥ 100 DOI mismatches (**not met**) | `W-HIJACK` 18, `W-NEAR` 17, `W-TYPO-OTHER` 14 (`wrong_doi`, 49), `W-TWO-IDS` 14 (`identifier_conflict`), `W-TYPO-UNREG` 20, `W-VERSION` 16, `W-PDFBREAK` 16 |
| `H` hybrids | 113 | ≥ 100 | `H-T/AV` 41, `H-TA/VI` 29, `H-TV/A` 28, `H-COAUTH` 15 |
| `D` duplicates | 11 files, 653 entries, 121 groups | ≥ 100 groups | 15 groups of each pair type (16 `incomplete`); 21 related links (preprint/published, conference/journal); 27 unrelated hard negatives (conflicting DOIs, transitivity traps, generic titles); 6 files with a `main.tex` for key migration |
| `S` style | 24 sets (8 `.bst` styles × 3 splits, up to 15 entries each); 233 expected and 135 forbidden issues | pilot | `.bst` only: `IEEEtran`, `ACM-Reference-Format`, `splncs04`, `elsarticle-num`, `elsarticle-harv`, `plainnat`, `apalike`, `unsrt` |
| `K` consistency | 24 manuscripts; 72 expected and 97 forbidden issues | pilot | natbib author-year (`plainnat`) and numeric (`unsrt`); controls in comments, `\iffalse`, `verbatim`, `\nocite`, correct et al. |
| `E` synthetic | 114 PDFs with extraction gold | — | 47 reference cases × 2 styles (`plainnat` one column, `IEEEtran` two columns) minus 4 that pdflatex could not typeset (two titles contain U+0328 after a dotless i, which has no LaTeX form), plus 24 manuscripts. The published-PDF part of `E` is listed in `sources_e.toml` |

Splits (§2.3) by reference: dev 569, validation 356, test 915; no work anchor occurs in two
splits and no case holds two items derived from the same work (`verify` checks both).

**Sources actually used.** DBLP XML dump of 2026-12-14 (CC0), PMC OA CC BY / CC0 articles
through E-utilities, arXiv API metadata (CC0), DataCite (CC0), Crossref records (facts) for
the gold fields and for the humanities reference lists of Glossa and the Open Library of
Humanities (CC BY 4.0), the RFC index, NIST technical series and the US Census 2010 surname
table (public domain); see `bench/data/SOURCES.toml`. The DOAB and OAPEN APIs refused
automated access (HTTP 403), so open-access books come from Crossref prefixes instead of
DOAB. Candidate DOIs were checked with 4,032 recorded doi.org/ra answers
(`pools/probes/doi-ra.jsonl`).

**Not built in the pilot.** CSL styles in `S`, `S-LABEL`; `K-ORDER`; biblatex manuscripts
and `\input`/`\include` splitting in `K`; Crossref `10.65215` re-deposits; mEDRA, JaLC and
KISTI routing controls; translated titles; physics items without a DOI (the arXiv pool has
none); 40 PMID-only biomedical items were targeted, 17 were found. Fabricated titles have
not yet been searched in a recorded run (§2.5); that check belongs to the snapshot
recording.

**Gold status and limitations.**

- **Post-hoc adjudication.** `genuine_unindexed` was assigned without asking a registry; the
  registry probe of §13.3 reclassified 17 of the 100 items as `genuine_clean`. The change is
  recorded in `bench/data/adjudications/` (applied at scoring time, never written into the
  corpus, so the corpus hash and rebuild stay verifiable).
- **Fake DOIs are structurally unrealistic** and the split unit leaks across versions of one
  work (§13.19 items 11 and 12); both are fixed only in a new corpus version.
- **No human verification yet.** Genuine gold items carry `provenance.adjudication =
  "registry-derived, not human-verified"`. Step 2 of the §2.4 gold construction has not been
  carried out: the 20% double-check sample (255 works, fixed by SHA-256 of the work id) is in
  `corpus/review/genuine-double-check.csv` with landing-page links and empty check columns.
  No inter-annotator agreement exists yet, and none is reported.
- **Circularity.** Gold fields of genuine works come from Crossref, DataCite, PubMed, arXiv
  and DBLP, the registries CiteProof queries. Agreement on `G` measures whether CiteProof
  reads those registries correctly, not whether the registries are right. Mitigation:
  identity is anchored on the citing source's own identifiers, and the organic `REAL`
  differences (179 items) are labelled and reported separately from synthetic corruptions.
- **Surface features differ between classes.** One formatter writes every class (key
  pattern and field order are the same for every class; `corpus/derived/leakage.json`), but
  the class mixes differ: 191 of 220 fabricated items are journal articles against 424 of 899
  `genuine_clean` items, and 29 of 113 hybrids carry a DOI against 731 of 899
  `genuine_clean` items. CiteProof fits nothing to these data, but a reader of per-class
  results should know it.

### 2.16 Built corpus (benchmark v2, held-out test split)

`bench/data/corpus-v2` holds a fresh held-out **test split only** (`benchmark_version`
`2.0.0-test`), built after all precision hardening so that no one had seen it while CiteProof
was tuned. It was built with `citeproof-bench build --benchmark 2 --splits test --pools
bench/data/pools-v2` (suite seed `20261216`, as-of date `2026-12-16`, split salt
`citeproof-bench/split/v2`, pool-set hash `24a14b93…8ffe`, tree hash `554ecc7e…71a0`), and
`citeproof-bench verify --corpus bench/data/corpus-v2` rebuilt it byte-identically and checked
the rules below. All counts are from `corpus-v2/manifest.json`.

**New source items (pool generation 2).** `bench/data/pools-v2` (1,311 works: DBLP 576, PubMed
Central 299, humanities 194, arXiv physics 166, DataCite 47, standards 29) was sourced with new
queries, new date ranges and salted ranks (`generators/sources/generation.py`, generation 2),
excluding every work whose DOI, DBLP key, arXiv id or normalized title occurs in the v1 pools.
`verify` checks that no v2 pool work and no v2 gold reference shares any of these identities
with the v1 pools or the v1 gold. Generation 1 re-sourced offline still reproduces the six v1
pools byte for byte. Candidate DOIs were checked with 8,928 recorded doi.org/ra answers
(`pools-v2/probes/doi-ra.jsonl`).

**Split unit and donors.** Split v2 (§2.3) assigns whole connected components (relations,
shared DOIs and arXiv ids, normalized titles), so a preprint and its published version are
always in the same split; every generated item takes its works, donors (fabricated
recombinations, corruption substitutions, hybrids) and venues from its own split, and the
build stops otherwise.

**Fake DOIs.** `fabricated@2.0` (§2.5): a fake DOI keeps the structure of a genuine DOI of the
same venue and changes only the running numbers; the item year is written in the publisher's
year form. Every fake DOI was probed unregistered at doi.org/ra.

| Suite | v2 test | v1 test (for comparison) | Composition (v2) |
|---|---:|---:|---|
| `G` genuine | 627 (469 with a DOI, 158 without) | 585 | 28 cases; cs 296, biomed 152, humanities 94, physics 85 |
| `F` fabricated | 100 (42 detectable by design) | 94 (36) | `F-TOTAL` 40, `F-RECOMB` 30, `F-REALAUTH` 14, `F-REALAUTH+REALDOI` 6, `F-PLACEHOLDER` 5, `F-FUTURE` 5 |
| `C` corrupted | 120 | 115 | 30 codes × 4; plus 3 CP-SYN files (44 expected, 31 forbidden syntax issues) |
| `W` identifier errors | 197, of which **120 DOI mismatches** | 58 | `W-HIJACK` 33, `W-NEAR` 33, `W-TYPO-OTHER` 27, `W-TWO-IDS` 27, `W-TYPO-UNREG` 39, `W-PDFBREAK` 30, `W-VERSION` 8 |
| `H` hybrids | 68 | 63 | `H-T/AV` 25, `H-TA/VI` 18, `H-TV/A` 17, `H-COAUTH` 8 |
| `D` duplicates | 5 files, 313 entries, 55 groups | 5 files | 10 related links, 15 unrelated hard negatives |
| `S` style | 8 sets (one per `.bst` style); 67 expected, 53 forbidden issues | 8 sets | as v1 |
| `K` consistency | 9 manuscripts; 30 expected, 40 forbidden issues | 9 | as v1 |
| `E` synthetic | 58 PDFs | — | 7 PDFs could not be typeset: titles containing U+2605 (★) in R-test-207, R-test-212 and R-test-224 (both styles) and K-test-203; those partitions are absent from the PDF tracks |

Reference classes: `genuine_clean` 483, `genuine_correctable` 134, `genuine_identity_error`
109, `fabricated` 100, `wrong_doi` 93, `hybrid` 68, `genuine_unindexed` 51,
`genuine_broken_doi` 39, `identifier_conflict` 27, `version_mismatch` 8 (1,112 references, 53
cases, 167 replay partitions).

**Gold status.** As v1 (§2.15): registry-derived, not human-verified; the double-check sample
(120 works) is listed in `corpus-v2/review/` and unfilled. No adjudication of any kind has been
applied to the v2 gold: the version-4 adjudications of §13.20–13.24 are keyed to v1 items and
the mechanical procedures (`identifier-visibility`, `unindexed-registry-probe`) were not run
on v2 before the scorer was frozen, so the v2 readout uses the generated gold as is (13.25).

### 2.17 Paste track (pasted reference lists, CiteProof 0.2.0)

This section describes the method; the dev and validation results are in §13.27, the
review of that scoring, with the final dev and validation numbers, in §13.28, and the held-out
scoring, with the style cap it led to, in §13.29.

**Question.** What does a person see who pastes a reference list into CiteProof, or names a
`.txt` or `.docx` file? The track measures reading (segmentation, fields, read tier), safety
(no accusation of a genuine reference, no accusation of text that was not read reliably), the
corrected list (no harmful change) and the verdicts on the same works as the corpus tracks.

**Inputs** (`citeproof-bench build --track paste`, generator `paste@1.0`, module
`generators/paste.py`). Every reference case (`R-*`) of the selected splits is rendered from
its `refs.bib`, so every class keeps its corruption (a `wrong_doi` reference prints the wrong
DOI; a fabricated one its invented title). The renderer never reads the gold class.

- *Rendering*: citeproc-py (the version CiteProof pins) with ten CSL styles: `acm`, `apa7`,
  `chicago-ad`, `chicago-nb`, `elsevier-harv`, `harvard`, `ieee`, `mla9`, `springer`
  (`springer-basic-brackets`) and `vancouver` (`nlm-citation-sequence`). The MLA style is pinned
  in `bench/data/csl/` with its sha256 in `SOURCES.toml`; the others are the styles packaged
  with CiteProof. Labels are those a word processor shows (`[1]`, `1.`, none for author-date
  styles).
- *Mapping*: bib entry to CSL-JSON with literal names kept literal, initials written as
  initials, a book's page count as `number-of-pages`, a report's number as `number`, arXiv
  e-prints with `arXiv` as the publisher and `arXiv:<id>` as the number, LaTeX escapes undone.
- *Noise profiles*: `clean`, `word` (word-processor copy: heading, curly quotes, en dashes,
  no-break spaces, soft hyphen, tab labels or lost numbers), `pdfcopy` (hard line breaks,
  end-of-line hyphenation, DOIs cut across lines, ligatures, page-number lines), `indent`
  (hanging indent typed as spaces), `web` (journal web page tokens and `dx.doi.org` links),
  `nodoi` (no DOI or URL), `doiforms` (seven ways of writing a DOI), `glued` (label glued to the
  text), `mixed` (half the list in a style of the other family), `damaged` (one reference cut
  inside its title, two merged on one line) and `enc` (UTF-8 with BOM, UTF-16, Windows-1252 or
  CRLF line ends).
- *Layouts*: `list`, `essay` (prose with in-text citations, a heading, then the list) and
  `single` (one reference without its label).
- *Assignment*: every case gets every style clean, the `.docx` of two styles (one paragraph
  per reference, Word automatic numbering for numbered styles, italic runs, DOI hyperlinks;
  every zip member stored with a fixed timestamp), one essay and two single-reference files.
  Every (style, noise) pair is dealt twice over the dev cases and once over the cases of every
  other split, to the case with the fewest noisy files that does not have the pair yet (seeded
  deal order). The plan is dealt over every case of the selected splits, so a build restricted
  to some cases (`--case`) writes the same files for them.
- *Determinism*: two builds of the same corpus and seed are byte-identical (a test). The
  build manifest records the citeproc-py version, the sha256 of every CSL file, the corpus tree
  hash and every file's sha256. `freeze` hashes the generator, the build command and its
  held-out guard (`generators/build.py`, `generators/commands.py`), `seeds.py`, `snapshots.py`
  (the partition plan), `runner.py` (which adds the reference-list export), `bench/data/variants`
  and `bench/data/csl/`.
- *Leakage check*: per gold class, the share of entries per label form, DOI form, line count
  and damage (`derived/leakage.json`); a share that differs by more than 0.15 between two
  classes with at least 50 entries is listed as a warning in the build summary. DOI presence
  differs between classes by construction of the corpus (fabricated and unindexed references
  often carry no DOI), so DOI-form warnings are expected; they come from the `.bib` input,
  not from the renderer, which treats every class the same way. The label-form, line-count and
  damage shares are the ones that would show renderer leakage.

**Gold** (`gold/paste.jsonl`, `GoldPasteDocument`): per document the style, noise profile,
layout, encoding and whether it is numbered; per entry the order, key, label, code-point span
and line span in the text as the reader reads it (byte-order mark removed, LF line ends; for
`.docx` the paragraphs joined by LF with Word's label and tab), the fields the entry prints
(the DOI only when the rendering carries it), `doi_input` and `damaged` (`truncated` or
`merged`). The printed DOI follows the gold rule `printed-doi@3` (recorded as `gold_rules` in the build
manifest): the entry's `doi` field without a resolver prefix (`https://doi.org/`,
`http://dx.doi.org/`, `doi:`), or else a `doi.org` link in its `url` field, with trailing
`.`, `,` and `;` removed and lower-cased. Rule 1 took the `doi` field verbatim, so an entry
whose DOI was printed only through its link, or whose `.bib` DOI ended with a full stop, had a
wrong gold DOI; rule 2 fixed that but kept a resolver URL written in the `doi` field, so the bare
DOI a reader correctly reads from such an entry counted as a silent DOI error. Rule 3 is a
scorer change made before corpus-v3, found on the corpus-v2 paste scoring (§13.29, the 13 T-P3
instances of `foroosh2005hug7`); the scorer applies it to builds written under rule 2 as well
(`score/extraction.py`, `printed_doi_gold`), which changes no gold entry of `paste-v1-gold3` and
13 of `paste-v2`. The rendered texts are the same under all three rules. Gold rule `authors-omitted@1`
marks an entry `authors_omitted` when the corpus entry's author list is truncated and the
rendered text prints no "et al." form: the pasted text then really omits authors, so
`METADATA_MISMATCH` and `VERIFIED_WITH_CORRECTIONS` are acceptable verdicts for it (the CSL
styles print the names they are given; the generator does not add a marker the `.bib` lacks).
Gold classes, gold works and gold fields stay those of the corpus.

**Partitions.** One partition per document (`<case>.<track>`, track `paste-<style>[-<noise>]`,
`paste-<style>-essay`, `paste-<style>-single` or `docx-<style>`), recorded and replayed like
the corpus tracks with the reference-list export (`reference-list.json`) added. The recording
of a paste partition is seeded with the bundles of the same case's corpus tracks
(`--seed-from`), so only lookups the corpus tracks never made reach the network;
`citeproof-bench dry-plan` counts them offline before any live call.

**Alignment.** Records are aligned with gold entries by the order-preserving title alignment
of §6.8 (`align_records`), restricted to pairs whose line spans overlap; the similarity is the
larger of the title token Jaccard similarity and the share of the gold title's tokens found in
the record's text; among alignments with the same total similarity the one with more exact line
spans wins. A record no entry aligns with (a fragment, a merged entry, a heading, a page line)
is *unaligned*.

**Metrics** (suite `P`, per split, strata `all`, `track=`, `style=`, `noise=`, `layout=`,
`family=` (numbered or author-date), `doi_input=`, `style=|noise=`, `noise=|family=`):

- `far_with_unaligned` (T-P1): genuine references accused (`LIKELY_FABRICATED`) plus unaligned
  records with any integrity verdict, plus accused records whose line span also covers a genuine
  entry (a merged record aligned with a fabricated entry), over the genuine references plus
  those records: a user sees an accusation on text they pasted, whether or not the harness can
  align it. Also with the reference as the unit.
- `false_integrity_with_unaligned` (T-P13): any integrity verdict (`LIKELY_FABRICATED`,
  `ID_POINTS_ELSEWHERE`, `IDENTIFIER_CONFLICT`, `HYBRID_SUSPECTED`) on a genuine reference whose
  identifier is right (the FIER items, §6.4), plus the extra records of T-P1.
  `false_mm_genuine_clean` and `false_mm_genuine`: `METADATA_MISMATCH` on a genuine reference
  whose gold does not accept it (reported, per style).
- `accusing_unreliable` (T-P2): integrity verdicts and `METADATA_MISMATCH` on records whose read
  tier is not `readable` or whose identity fields were not all read with high confidence.
- `silent_doi_genuine` (T-P3): genuine references whose DOI was read at `exact`/`high` and
  differs from the DOI the entry prints.
- `readable_core_wrong` (T-P4): references read `readable` with title, authors, year or DOI
  asserted (`exact`/`high`) and wrong, over the references read `readable`.
- `merged_readable` (T-P5): records spanning two or more entries read `readable`.
- E1, E2 (`segmentation_strict`: entries reproduced with exactly their line span, T-P6;
  `segmentation_lenient`: aligned records), E4 (field precision and recall against the printed
  fields; authors as the family-name sequence, a read prefix of at least three names counting
  as correct because styles shorten long lists) and E7 (silent error rate per field), §6.8;
  damaged entries are left out of E4 and E7.
- `unreadable_rate` (T-P7): entries read `unreadable` or not produced (the entries of a
  partition whose replay failed included), over the entries;
  `identifier_only_rate`; `unreadable_cost_fabricated`.
- Identity P, R, F0.5 on G and C (T-P8, §6.2); FAR, FIER, FVR and unsafe verdicts (§6.4).
- `patch_precision` and `harmful_patches` (T-P9): applied changes of the corrected list judged
  on the corrected text. The changed field is read back from the corrected reference (the new
  characters extended over the neighbouring characters of the same value, so `613–613-614`
  reads as it stands) and compared with the gold value (§6.6; titles also keep `:` and `?`);
  the replaced DOI or year must no longer be printed. A change is correct when all of that
  holds and it is more than leading zeros; it is harmful when the value read back is wrong
  (whatever the value before was), the old value is still printed, or it changes a fabricated
  or hybrid reference or an unaligned record. `patches_style_only` counts leading-zero changes.
  A devtool (`bench/devtools/paste_idempotence.py`) checks the corrected lists again in a
  lenient replay of the same bundles and counts new applied changes (should be 0).
- Outcome rows: one row per reference of every pasted document in `outcomes.csv` (partition,
  key, gold class, verdict, read tier, `identity_fields_high`, aligned, acceptable, unsafe), and
  the false integrity verdicts, false `METADATA_MISMATCH`, unsafe verdicts and wrong changes in
  the score bundle's details.
- `docx_parity` and `docx_parity_mismatches` (T-P10): verdict and read tier of each reference
  equal between `docx-<style>` and the same case's clean `paste-<style>`.
- `fabricated_recall`, `fabricated_recall_at_design` (design condition (a) on the pasted text,
  (c) on the title confidence the reader reports) and `not_verified_any_reason_rate` (T-P12),
  per style and noise.

**Targets** (`targets.yaml` version 3, section `paste`, `citeproof-bench gate --level paste`):
T-P1 to T-P10, T-P12 and T-P13 on each split the report scored; T-P11 compares the rows of
T1-T6 of a corpus-track report made with the new code (`--corpus-report`) with the report of
the previous release (`--baseline`); without `--corpus-report` it is `not_measured`. The
runner calls the `citeproof` next to `sys.executable` with `PYTHONPATH` removed, so the two
engines are run from two environments (or a shim `citeproof` per source tree); a plain
`PYTHONPATH` run compares the installed engine with itself. The gate also fails (`P-complete`)
when a paste partition failed to replay or, with `--paste-build`, when fewer paste documents
were scored than the build wrote. The reference-unit bound of T-P1 is decided on the held-out
split only: with 0 errors it needs at least 598 genuine references, which dev (450) and
validation (299) cannot reach; there it is reported, and dev is never pooled into a gate
decision. Hard gates for a release: T-P1, T-P2, T-P3, T-P5, T-P9 (harmful), T-P11, T-P13, T-P14 (from
development iteration 3) and
`P-complete`. On the corpus-v2 scoring a style that missed T-P4 or T-P7 shipped
capped to "checked by DOI only"; on the corpus-v3 scoring a style is capped when it misses a
hard gate or T-P4, and T-P7 is reported only (see "The corpus-v3 release rule" below).

**The style cap** (`DOI_ONLY_STYLES` in `core/refparse/reasons.py`, re-exported by `formats/reflist`; `gate.doi_only`). CiteProof
cannot see the benchmark style of a list; it sees the reference grammar it reads the list with
(detected, or chosen with "read as"). A benchmark style that misses T-P4 (clean or word) or T-P7
(clean) on the held-out scoring caps the grammar that reads most of that style's lists in the v1
dev replays (a mapping written down before the held-out score: `acm` to `acm`, `apa7` to `apa`,
`chicago-ad` to `chicago`, `chicago-nb` and `mla9` to `mla`, `elsevier-harv` to `elsevier-harv`,
`harvard` to `harvard`, `ieee` to `ieee`, `springer` and `vancouver` to `vancouver`). In a list read
with a capped grammar, a reference that would be read `readable` is `identifier_only` when its
DOI is clean and `unreadable` otherwise; both carry the reason `style_checked_by_doi_only`, which
makes the identity fields unreliable. Such a reference is looked up by its DOI only (no title
search), is never accused, and its differences are reported but never written into the
corrected list. The cap only lowers a tier. The website's accuracy page names the capped styles.
The release rule adds that a style whose lists fail a hard gate on the held-out scoring
also ships capped, and that no path that fails a hard accusation gate is released. Outcome
(§13.29): every one of the ten styles missed T-P4 or a hard gate, and their lists were also read
with grammars outside the mapping above (natbib, acl, the generic grammars), so every grammar is
capped: at that point a pasted list was checked by DOI only.
**Decision (2026-12-19): no DOI-only release.** The paste path ships only when pasted lists
are checked in full, with or without a DOI. `DOI_ONLY_STYLES` was emptied during development
(every list read in full); the cap stays in the code, with its tests, as the per-style switch
described above, and any style listed in it is named on the accuracy page. After the corpus-v3
scoring (§13.30) it listed every grammar except `chicago` and `harvard`; after the corpus-v4
scoring of 0.2.2 (§13.32) it lists every grammar except `chicago`, `harvard` and `mla`. The reader was developed further
on dev, validation, v2-paste-dev, the stress set and real-dev (§2.18), and CiteProof 0.2.0
ships the full paste check for a style only if that style passes the held-out scoring on
corpus-v3 (see "The corpus-v3 release rule" below).
Superseded for 0.2.0 by the per-style release rule, confirmed on 2026-12-21 (§13.30): lists read
as Harvard or Chicago author-date are checked in full, and lists read with every other grammar
by DOI only.

**Development and held-out protocol of the corpus-v2 scoring (historical, §13.29).** This
paragraph describes the protocol of the first held-out scoring, on corpus-v2; it no longer
describes development, which from 0.2.0 on uses v1 dev, v1 validation, v2-paste-dev, the stress
set and real-dev (§2.18), and the held-out protocol of 0.2.0 is the corpus-v3 one below. At that
scoring, development used the paste renderings of the v1 dev
split; thresholds were chosen on v1 validation only; v1 test is not rendered. The held-out
scoring renders corpus-v2 (`build --benchmark 2 --splits test --track paste`), which the build
refused unless a freeze record of corpus-v2 existed and `freeze --check` passed; it was recorded
once (`--seed-from snapshots-v2`), released, replayed strictly and scored once. The build of
benchmark 2 refuses `--seed` and `--case` (the suite seed and every test case are used) and
appends a line to `heldout-paste-builds.jsonl` next to the freeze record, so a second build is
visible. Its report
carries the caveat "new input path, previously seen works": the v2 works and their corpus-track
results were seen in §13.25; the renderings, noise, segmentation and parsing are new. Any later
scoring is disclosed beside the first.

**From CiteProof 0.2.0 on, corpus-v2 is a development set for the paste path.** Its paste
outcomes (`snapshots-paste-v2`, scored once at efc2874, §13.29) were spent as held-out by that
scoring. They are now development data ("v2-paste-dev", §2.18), used freely for diagnosis and
tuning, and no claim about the paste path rests on them any more. The 0.2.0 claim about pasted
reference lists rests on corpus-v3, a new held-out set built and sealed on 2026-12-19 (before
the 0.2.0 reader changes; the bench tooling of §2.18 was written the same day, in parallel) and
scored once. Nothing of the development below was scored on corpus-v3.

**corpus-v3 rebuild and the gold rules.** The v3 paste track was pre-built at d733cc8 under the
gold rules `printed-doi@2,authors-omitted@1`. The generator now writes `printed-doi@4`:
`printed-doi@3` stores a gold DOI printed as a resolver URL as the bare DOI (it changes 0 gold
DOIs of `paste-v1-gold3` and 13 of `paste-v2`, all of one work), and `printed-doi@4` (development
iteration 3, 2026-12-20, written before any corpus-v3 scoring) also removes `https://www.doi.org/`
and a resolver without scheme (`doi.org/10...`) and decodes a percent-encoded slash
(`10.1234%2Fabc`), as the reader does. Rule 4 changes no gold entry of `paste-v1-gold3` or
`paste-v2` (neither holds such a form); the scorer applies it to every build, so a v3 build
written under an earlier rule is scored under rule 4. The guarded rebuild for the held-out
scoring is therefore expected to differ from the pre-build only in the recorded `gold_rules` and in
gold `doi` values that held a resolver prefix. The two builds are diffed before
scoring and confirms that the rendered texts, the spans and every other gold field are
identical; any other difference is disclosed beside the result.

**Adjudications on corpus-v3 (pre-registered).** The adjudication procedure
`title-of-another-work@1` (§6.4; `bench/src/citeproof_bench/adjudicate.py`, procedure version 1
as committed before the held-out scoring) runs on corpus-v3 before scoring, mechanically. It
reclassifies a genuine reference as class `hybrid` when, and only when, the reference is an
article, its printed title differs from the gold title by the title-difference test of the
procedure, the printed title is the title of another registered work, and the authors of that
other work share **no** family name with the gold authors. The v3 report lists every reference
the procedure reclassifies, with its verdict before and after. The procedure runs
from the recorded registry answers of the corpus-v3 deposit only, with the procedure as
committed before the held-out scoring, and its result is listed beside the score. No other
adjudication runs on corpus-v3 before scoring; an adjudication made after seeing a corpus-v3
result is post hoc and is disclosed as such, with the score before it.

**No per-style capping on the held-out (decision of 2026-12-19; superseded before
scoring).** As first written: CiteProof 0.2.0 ships the full paste check only if every style
passes every gate on corpus-v3, a style is not capped on the evidence of corpus-v3, and any
per-style capping needs a new decision recorded before scoring. That decision is the corpus-v3
release rule below, recorded on 2026-12-20 before any corpus-v3 result was seen. The held-out
report states both readings: the per-style outcome under the rule, and whether every style
passed (the reading of the paragraph as first written).

**The corpus-v3 release rule (pre-registered 2026-12-20, 20:38 local time, 2026-12-21T02:38Z,
before corpus-v3 was built, recorded or scored).**

- *Per style.* A benchmark style ships with full checking of pasted lists only if, on corpus-v3
  (all noise profiles), every hard gate passes for it (T-P1, T-P2, T-P3, T-P5, T-P9 harmful,
  T-P13 and T-P14 equal to 0, and the set-level gates T-P11 and P-complete pass) and T-P4 is at
  most 0.5% in the strata the frozen gate defines (clean and word noise, including its strict
  authors part T-P4s; an empty stratum counts as passed and is reported). Otherwise the style is
  capped to "checked by DOI only" through the per-style cap list (`DOI_ONLY_STYLES`), and the
  website names it.
- *T-P7 is not a capping condition* (protocol change of 2026-12-20, made before any corpus-v3
  result was seen, after the development sets showed clean-text unreadable shares of 6.0% to
  6.9%; under the corpus-v2 rule a style missing T-P7 was capped). An unreadable reference is
  already "not checked": it is never accused and never changed, and a DOI-only cap would only
  leave more references unchecked (decision of 2026-12-19: check every reference, with or
  without a DOI). T-P7 is reported per style against its target (at most 5% on clean text) and
  stated as missed where it is missed.
- *test-real* has no benchmark style. Its hard gates (T-P1, T-P2, T-P3 against the deposited
  DOI, T-P5, T-P9 harmful, T-P13, T-P14) are attributed to the grammar that read the list;
  T-P4, T-P4b, T-P4s, the mismatch rates and T-P7 are reported as upper bounds.
- *From styles to grammars.* CiteProof caps reference grammars. The mapping is the one written
  before the corpus-v2 scoring (above). A mapped grammar is capped when any style mapped to it
  fails (a failure of chicago-nb also caps mla9 lists; one of springer also caps vancouver
  lists). A failing style also caps every grammar that read at least 10% of its corpus-v3
  `readable` references (amendment of 2026-12-21T03:46Z, still before any corpus-v3 replay or
  score: on v2-paste-dev the apa grammar reads 22 of 51 springer lists, more than vancouver;
  the amendment only adds caps). A hard-gate instance in a list is also attributed to the
  grammar that read it. A
  grammar outside the mapping (acl, alpha, biblatex-numeric, elsevier-num, the generic grammars,
  lncs, natbib, plain, siam) stays uncapped only if all ten styles pass and it read at least one
  corpus-v3 list without a hard-gate instance; one that read no corpus-v3 list has no held-out
  evidence and is capped. A hard-gate failure that cannot be attributed to a style or grammar
  (T-P11, P-complete, an unknown grammar) caps every grammar.
- *After scoring* nothing changes except the cap list and its wording: no code, gold, scorer,
  threshold, adjudication or target. A capped configuration is not scored again on corpus-v3.
- *Adjudication.* Only `title-of-another-work@1` runs on corpus-v3 before scoring (below).

**Pre-registration of development iteration 3 (2026-12-20, before any corpus-v3 scoring).** These rules
are committed to the repository before corpus-v3 is scored:

- *T-P14 (gate).* No accusing verdict (LIKELY_FABRICATED, ID_POINTS_ELSEWHERE,
  IDENTIFIER_CONFLICT, HYBRID_SUSPECTED) and no METADATA_MISMATCH on a genuine reference outside
  the gold's acceptable verdicts, on a record no reference aligned with, or on a record that
  spans a genuine reference (`accusing_gen`, rule `paste-accusing-gen@1`), `== 0`; and no
  METADATA_MISMATCH on `genuine_clean` (`false_mm_genuine_clean`), `== 0`. T-P13 alone counted
  integrity verdicts on genuine references with a right identifier only.
- *T-P9 (gate) also:* a corrected-list change on a record that spans two or more gold entries
  is harmful (`paste-merged-patch@1`); applied changes to a field the gold has no value for are
  counted as `patches_unjudged` (tracked, target 0).
- *T-P4s (gate, part of T-P4).* `readable_authors_strict_wrong`: the T-P4 population with
  family names compared in full (particles and every word of a compound family), with the same
  limit and strata as T-P4 (at most 0.5% per style, clean and word noise). Rule
  `strict-authors@1` of the scorer: two gold forms do not keep the boundary the printed text
  shows and are compared differently, a literal one-part gold name (`{Given Family}` printed in
  direct order: compared as the set of its words) and a gold name whose particle the BibTeX
  name split put among the initials (`Silva` with initials `M. C. d.` for a printed `da Silva`:
  added family words must match the last gold initials). Without that rule 199 (v1) and 113
  (v2) readings counted as wrong, all of these two gold forms but one; with it 0 and 1 (the
  `Climate, Petersen A.` reading also counted by T-P4). Rule `strict-authors@2` (0.2.2, fixed
  before corpus-v4 is scored) adds a third gold form of the same kind: a gold family name that
  begins with initials (`L. Lundstrom` as the family, the given name split off as the first
  initial) matches a reading whose given names end with those initials and whose family is the
  rest. On v3-paste-dev it accounted for all 5 strict-author readings T-P4s counted (one
  reference, in five renderings in IEEE and ACM); the rule only accepts more readings, and the
  T-P4s counts of corpus-v1, v2-paste-dev, test-real and real-dev did not change with it. On
  real-dev-2 it accepted one more reading (T-P4s 331 -> 330): RD2-0293 reference 14, gold
  `G. Koenig` and `Larson`, read `Koenig, H. G.` and `Larson, D. B.`, a correct reading.
- *SUG and LINK* stay internal development targets (tracked, not gates): SUG judges reported,
  never written, values; LINK cannot judge a link whose identifiers share no scheme with the
  gold work. Their unjudged classes are counted beside them (`suggestions_doi_unknown`,
  `link_undecidable`).
- *Empty strata.* `gate --level paste` prints each empty T-P4 stratum with the share of its
  references that were not read `readable` (unreadable plus identifier_only).
- *test-real* (the human-formatted half of corpus-v3). Its gold is the registry record of the
  deposited DOI, not the printed fields, so reading metrics against it are upper bounds of
  reading errors. Gated on test-real, as on the synthetic half: T-P1, T-P2, T-P3 (against the
  deposited DOI), T-P5, T-P9 (harmful), T-P13 and T-P14 (every accusing verdict and every
  METADATA_MISMATCH on a test-real string counts, except one the class recorded with the set
  before scoring accepts). Reported, not gated, as upper bounds: T-P4, T-P4b, the strict
  authors figure, MM rates and T-P7 (real lists hold books, reports and web pages the reader
  does not claim to read). LINK and SUG are reported.
- *corpus-v3 composition and build guard.* corpus-v3 was built in a separate, sealed copy of the
  repository; its composition (sizes, styles, noise profiles, layouts), its build guard and its freeze
  record are not visible to development. Before scoring, the guard (the `build --benchmark 3` support of the sealed patch), the freeze
  record and a manifest of the composition are committed to this repository, each with its
  SHA-256, and the score report cites those hashes; a corpus-v3 build without them is not scored.

**Strata without readable references (pre-registered).** A T-P4 stratum (style × noise) in which
no reference is read `readable` has the value 0/0. It counts as a pass of the T-P4 gate (no
reference was read wrongly), and it is reported beside the gate with the share of that
stratum's references that were not read `readable`, so that a style that reads nothing under a
noise profile is visible. On v2-paste-dev this applies to `ieee` with word noise (0 of 38
read `readable`). `targets.yaml` (version 3) carries the rule as `empty_stratum: pass_reported`.

**Paste safety rules (0.2.0).** Whatever the reader does, three rules keep a reading mistake
from becoming a false statement or a harmful change (VERIFICATION_PROTOCOL, rules
`verdict.text_basis@1`, `verdict.text_search_identity@1`, `verdict.version_doi@1`):
an accusing verdict or METADATA_MISMATCH on pasted text needs every field it rests on read at
high confidence with no "not read reliably" reason, and a title of at least two words; a work
found by a search (not through the reference's own DOI) that differs in title, authors or year
is not charged, linked or used, so the reference stays not verified; a DOI that belongs to
another version of the same work (registry version relations, preprint and published pairs,
arXiv version suffixes) is never written in place of the printed one. A corrected-list change is
written only when the record is tied to the reference by its own DOI (agreeing on title, first
author and year) or by a high match on title, all author family names, year and at least one of
venue, volume or pages, none read with a reliability reason; title, year, volume, issue and
pages are never written from a search-found record. A "partly read" reference (tier
`identifier_only`: its DOI read reliably, its other details not) is looked up by its DOI, but
none of its differences is written into the corrected list: each is reported, to compare by hand
(design decision of 2026-12-20, after a review of the website; on v1 dev, v1 validation and v2-paste-dev
the rule changes no score, because the anchor rule already left every such reference as given).
Two rules withdraw false METADATA_MISMATCH statements on genuine references: a
venue read with a publisher or volume glued on is compared by its shorter reading
(`verdict.text_venue_part@1`), and a registry name held whole in the family field
(DataCite software records) also matches by its last word (`authors.unsplit_name@1`).

### 2.18 Paste path: development measurements (stress set, v2-paste-dev, real-dev)

The held-out scoring of §13.29 showed that the reader, tuned on the ten renderings of the paste
track, generalises badly: references read `readable` with a wrong core field grew from 7 of
12,406 on dev to 198 of 15,499 on held-out. The development measurements of the paste path are
therefore wider than the ten styles, and none of them is a held-out claim. All of them run the
engine with every list read in full (the default since the cap "checked by DOI only" was
emptied; `citeproof_bench.devtools.full_reading` still empties it whatever its value, and runs
the normal command line), offline. The 0.2.0 reader was developed in three iterations, each
ending with a full measurement on these sets; "development iteration n" below names them.

**Stress set** (`citeproof-bench stress --out DIR`, generator `stress@1.0`, module
`stress.py`). Reader only, no registry, no network:

- *Works.* Every genuine reference (classes `genuine_*`) of the reference cases of corpus-v1 dev
  and validation and of corpus-v2, one per work (`work_anchor`), with the printed fields of its
  `.bib` entry as the gold (gold rules as in §2.17). 1,204 works.
- *Parts.* `stress-tune` (70%) and `stress-check` (30%) by the SHA-256 of the work id. Tuning
  looks at `stress-tune`. `stress-check` was measured and read in every development iteration
  of 0.2.0 (next to `stress-tune`), and it holds works of v1 dev (95) and corpus-v2 (177) rendered
  in the ten paste-track styles with the same CSL files as the texts tuned on per reference: it
  is a monitored set, not a check set, and no generalisation claim rests on it. It also holds
  59 works of v1 validation. The split is by work id, not by version cluster: the preprint and
  the published version of one paper (an arXiv DOI and a journal DOI, or a DBLP key) have
  different ids and may fall in different parts (29 normalised titles with the same authors are
  in both parts), so the parts are disjoint by identifier, not by paper.
- *Styles.* The ten paste-track styles and 62 real journal and publisher CSL styles of the same
  upstream commit, vendored unchanged in `bench/data/csl` (CC BY-SA 3.0; `SOURCES.toml` gives
  each file's URL, licence, commit and sha256): Nature, Science, Cell, PLOS, BioMed Central, PNAS,
  eLife, Frontiers, MDPI, The Lancet, BMJ, AMA, ACS, APS, AIP, RSC, IOP, Annual Reviews, IEEE
  Transactions on Medical Imaging, ACM SIG and SIGCHI proceedings, Springer (LNCS, basic, MathPhys,
  Physics, Vancouver, humanities), Elsevier (numbered with titles, Vancouver), APA 6 and APA 7
  without ampersand, Chicago 16 and 17 (author-date and notes-bibliography), MLA without URLs,
  Harvard variants (Cite Them Right 10th edition, Anglia Ruskin, King's College London, Limerick),
  NLM (brackets, name-year), Taylor & Francis (Chicago, Harvard, NLM), SAGE (Harvard, Vancouver),
  Cambridge and Oxford journals, ASA, APSA, the unified style sheet for linguistics and ISO 690.
  Each is mapped to the grammar of CiteProof that should read it (the generic grammars where no
  catalogue style matches its layout) and to the paste-track style it varies.
- *Lists and noise.* Per style and part, lists of 20 works; every list is read clean and in two
  noisy forms, so every (style, noise) pair is used. The noise profiles are those of §2.17 and
  eight more: no full stops (final, and after initials), mixed dash forms in number ranges,
  typographic spaces, ligatures, straight/curly/single quotation marks, soft-hyphen line breaks,
  running headers and page lines inside a PDF copy (also inside a reference), and lists numbered
  by the user as `[n]`, `n.` or `n)`.
- *Metrics* per part, style and noise: read tiers, T-P4 (readable with title, authors, year or
  DOI asserted and wrong; the scorer's own definition), the wrong fields one by one (title,
  authors, first author, year, DOI, container), silent DOI errors, merged records read
  `readable`, segmentation strict and the grammar each list was read with. The reader output
  used is the one of the check (`text_records`); a comparison with 2,118 records of kept replay
  reports found no difference. The output (`manifest.json`, `cells.json`, `tables.md`,
  `failures-<part>.jsonl` with the field-level difference of every miss) is byte-identical from
  run to run.

**v2-paste-dev** (`citeproof-bench paste-diagnose RUN... --paste BUILD --gold CORPUS --out DIR`,
module `score/paste_diag.py`): a replay of `snapshots-paste-v2` with the current engine,
with per style and noise tables and per-reference listings (readable references with a core
field wrong, field by field; unreadable references with their read reasons; accusing verdicts
the gold does not accept; harmful corrected-list changes; from development iteration 2 on also reported
suggestions whose value is not the gold value and genuine references verified against another
work's record). The same command diagnoses the v1 dev and validation replays (strict replays
of `snapshots-paste-v1.4` in development iteration 1 and of `snapshots-paste-v1.5` from development iteration 2 on).

**real-dev** (`citeproof-bench real-dev --input DIR --out DIR`, module `real_dev.py`): reference
strings written by people (Crossref deposited `unstructured` references with a publisher-matched
DOI), read offline: read tiers, one record per string, the DOI read against the deposited DOI,
and, when the registry record of that DOI is recorded, the title, first author and year read
against it (an upper bound of reading errors, since a string may abbreviate or misspell).
real-dev and its sealed sister set test-real (part of corpus-v3) are disjoint by cited work and
by citing journal, **not by publisher**: both come from the same publishers (Nature, BMC,
Elsevier, EPJ, Springer, Copernicus), whose house styles are shared across their journals. The
test-real result therefore measures new journals of publishers seen in development, and is
reported with that caveat. From development iteration 1 of 0.2.0 on, `measure_all.sh` also replays real-dev in
full (verdicts and corrected list, from its own snapshot deposit; replayed leniently through
development iteration 2 and strictly from development iteration 3 on, `RD_REPLAY=strict`) and diagnoses it
like v2-paste-dev, so T-P1, T-P13, MM-clean and T-P9 are measured on human-formatted strings
too. Four real-dev strings of one list print the DOI of another work (the citing publisher's
deposited DOI is wrong); they were adjudicated to class `wrong_doi` (`realdev-wrong-doi@1`,
listed in the real-dev README) instead of counting a true ID_POINTS_ELSEWHERE as a false one.

**Validation was used for development.** In 0.2.0 development, corpus-v1 validation was not
kept apart: its paste renderings were read in the inner measurement loop of the reader work
(every document of `paste-v1-gold3`, all splits, with per-reference failure listings), and 165 of
its works are in `stress-tune`. Validation figures of the paste path from 0.2.0 on are
development figures, not an independent check; only corpus-v3 measured generalisation for
0.2.0, and for 0.2.2 only corpus-v4 does (§13.31).

**Unseen-shapes set** (`python -m citeproof_bench.devtools.unseen --out DIR`, added in development
iteration 1; also run by `measure_all.sh`): reference strings in twenty style rules written by
hand, not CSL (AMA, Nature, Science, ACS, APS and RSC without article titles, Chicago
author-date and notes-bibliography, MLA 9, Harvard, CSE name-year, APA 6, DIN 1505, IEEE with
full names, Elsevier numbered, Cell, MHRA, ASA, LNCS, dotted Vancouver), with names, titles and
journal abbreviations made up from syllables, so no rule can rest on a list of known names or
abbreviations, each list read in three layouts (one reference per line, blank lines, hanging
indent). It is held to T-P4 in every style and layout; its unreadable counts are reported but
not held to T-P7 (four of its styles are outside the reader's grammars by design). Its
renderings are not used to tune rules string by string; regression tests for a fix are written
from the general rule with their own made-up strings. **It is a monitored set, not a fresh
check:** its first run in development iteration 1 had three core-wrong readings (one DIN 1505 string in three
layouts), and that result drove the cap `caps.caps_family_given@1`; its later 0/2,502 is a
development figure like those of stress-check and validation. From development iteration 2 on,
a second hand-written battery of unseen shapes (translated titles, back-reference tails,
supplements, conference places and dates, Harvard volume(issue), compound particles,
repeated-author dashes) was run by hand during development iteration 2, and a third (AMS, two-letter
initials, compound names, chapters with editors, patents) during iteration 3; their
findings drove the rules of those iterations, so they are tuned-on and are not part of
`measure_all.sh`. No generalisation claim rests on any of them; only corpus-v3 measured
generalisation for 0.2.0, and for 0.2.2 only corpus-v4 does (§13.31).

**Internal targets** (development sets only, stricter than the held-out gates of §13.29, per
style and per noise profile): no false accusation (T-P1), no integrity verdict on a genuine
reference (T-P13), no accusing verdict on a reference not read reliably (T-P2), no silent DOI
error (T-P3), no merged record read `readable` (T-P5), no harmful corrected-list change (T-P9),
no false `METADATA_MISMATCH` on `genuine_clean`; T-P4 at most 0.1% of the references read
`readable` (a margin under the 0.5% held-out gate, because the rate grew 25-fold from dev to
held-out in §13.29); T-P7 at most 5% unreadable on clean text. From development iteration 2 on also: no
accusing verdict on a genuine reference that the gold does not accept, aligned or through a
merged record (ACC-gen; a case believed right goes through a recorded adjudication, never a
note); no reported suggestion on a genuine reference whose value is not the gold value (SUG);
no genuine reference verified against a record of another work (LINK); and T-P4b, readable
references with a venue, volume, issue or pages field read at high confidence and wrong, at
most 0.1% (these fields are text-basis fields of verdicts and corrected-list changes, which
T-P4 does not count). Damaged entries are left out of the T-P4 denominator (their fields are
not checked) and counted apart; the author metric is also reported with family-name particles
counted (`authors_strict_wrong`), since T-P4 compares the last word of a family name only.
From development iteration 3 on that strict author figure (rule `strict-authors@1`) is an internal target too
(T-P4s, at most 0.1% of the references read `readable`) and part of the T-P4 gate; T-P2 and ACC-gen also count records no reference aligned with
(fragments, headings); a rate with an empty denominator is shown `n/a 0/0`, not as a pass; and
the summary reports, without a limit, the applied changes the gold cannot judge, the DOI
suggestions for works the gold lists without a DOI, the verified links identifiers cannot judge
and the genuine references read `readable` with their right DOI printed that stay unverified (a
misread that costs recall only). `bench/devtools/measure_all.sh`
runs every measurement above for one clone and writes one summary with every target marked
PASS or FAIL (`citeproof_bench.devtools.measure_summary`).

**Re-recording after reader changes.** A reader that reads more sends requests the earlier
deposits do not hold. The v1 dev and validation paste partitions are then recorded again,
seeded from the previous deposit so that only the new requests are sent: `snapshots-paste-v1.3`
(seeded from `snapshots-paste-v1.2`, `--as-of 2026-12-15`, 660 partitions) added 14 requests
(Crossref, DataCite, DBLP and OpenAlex 3 each, doi.org agency 2, all HTTP 200).
`snapshots-paste-v1.4` (seeded from `snapshots-paste-v1.3`, same `--as-of`, after the iteration-1
fixes) added 15 requests, all doi.org agency lookups (HTTP 200), none to OpenAlex.
`snapshots-paste-v1.5` (seeded from `snapshots-paste-v1.4`, `--as-of 2026-12-20`, after the iteration-2
fixes) added 1 request (Crossref, HTTP 200), none to OpenAlex.
`snapshots-paste-v2` was replayed leniently through development iteration 1 (`V2_REPLAY=lenient` in
`measure_all.sh`), so a request it did not hold counted as an unavailable registry. That is not
neutral by construction: when one registry misses and another answers, another record can become
the best candidate. An earlier lenient replay missed 256 requests in 41 of 520 partitions
(OpenAlex 74, Crossref 72, DataCite 70, DBLP 37, doi.org agency 3); the iteration-1 replay
missed 271 in 45 (OpenAlex 76, Crossref 75, DataCite 73, DBLP 39, doi.org agency 8). Since
corpus-v2 is development data, re-recording it is allowed: development iteration 2 recorded
`snapshots-paste-v2.1` (seeded from `snapshots-paste-v2`, `--as-of 2026-12-20`; 23 new requests:
doi.org agency 12, Crossref 9, OpenAlex 1, DBLP 1, all HTTP 200; the iteration-2 reader had 350
misses in 78 partitions against `snapshots-paste-v2`) and replays v2-paste-dev strictly from it
(`V2_SNAP=snapshots-paste-v2.1 V2_REPLAY=strict`), so the v2 safety figures of iteration 2 have no
missing evidence. Development iteration 3 recorded `snapshots-paste-v2.2` (seeded from
`snapshots-paste-v2.1`, `--as-of 2026-12-20`; 1 new request, doi.org agency, HTTP 200, none to
OpenAlex; release: 1040 of 1040 strict replays reproduce) and replays v2-paste-dev strictly from it
(`V2_SNAP=snapshots-paste-v2.2`); the iteration-3 engine needs no new request on corpus-v1 dev and
validation, which stay on `snapshots-paste-v1.5`. `measure_summary` still counts the misses of any
lenient replay per registry and lists the partitions in the summary of each measurement.

**Development sets from 0.2.2 on.** After the corpus-v3 scoring of 0.2.0 (§13.30) corpus-v3 is
development data (§13.31). `measure_all.sh` therefore also replays, strictly and with every list
read in full, **v3-paste-dev** (`snapshots-paste-v3.1`, re-recorded from `snapshots-paste-v3`
below: the 535 documents of the v3 paste track, all ten styles, every noise profile and layout,
gold `paste-v3`) and **test-real** (`snapshots-test-real.1`, re-recorded from
`snapshots-test-real`: the 25 real lists of `bench/data/realstrings-v3/test-real`), diagnoses
both like v2-paste-dev, and scores v3-paste-dev with the scorer's paste gates. The replays and the
stress set run at the same time (`JOBS` partitions each); a subset can be measured on its own
(`SETS`), and the summary then keeps the sets an earlier call measured in the same folder. The
summary adds the held-out gate **T-P14** (ACC-gen and false `METADATA_MISMATCH` on
`genuine_clean` together, 0) to the internal targets, lists every failing style × noise cell,
marks the sets of real lists (test-real, real-dev, real-dev-2), whose T-P4, T-P4b, T-P4s and
MM-clean figures are upper bounds, and gives the grammar each real list was read with. The
internal targets of 0.2.2 are those above plus T-P14 = 0, with T-P4 ≤ 0.1% per style and noise
profile on every development set, and T-P7 ≤ 5% on clean text as a secondary target that is
never bought with precision.

**Snapshots of 0.2.2.** The 0.2.2 reader reads every style in full and so sends requests the
earlier snapshots do not hold (a lenient replay of an early 0.2.2 state missed 421 requests in
81 partitions of corpus-v1, 494 in 98 of v2-paste-dev, 635 in 124 of v3-paste-dev, 8 in one
test-real list and 56 in 10 real-dev-2 lists). Each set was therefore recorded again in full
with the 0.2.2 reader, `--as-of 2026-12-22`, seeded from its previous snapshot overlaid with the
partitions first recorded live for those requests: `snapshots-paste-v1.6` (corpus-v1 dev and
validation, from `snapshots-paste-v1.5`; 313 new requests, all DBLP), `snapshots-paste-v2.3`
(from `snapshots-paste-v2.2`; 269, all DBLP), `snapshots-paste-v3.1` (from `snapshots-paste-v3`;
224: DBLP 223, doi.org agency 1), `snapshots-test-real.1` (from `snapshots-test-real`; 6, all
DBLP) and the real-dev-2 snapshot (profile `a5-gap-openalex`; no new request). These counts
cover the final re-recording only, which sent no OpenAlex request. Its seeds include the
partitions first recorded live for the missed requests (the gap recordings), and those were
recorded under profile `public` with an OpenAlex key: the request log of that work bounds them
at 465 OpenAlex requests (352 and 113 in two runs, upper bounds taken from the miss counts),
besides Crossref, DBLP and doi.org requests whose split by provider was not logged. Their
answers are part of `snapshots-paste-v1.6`, `v2.3`, `v3.1` and `test-real.1`. Partitions recorded before the last reader change of 0.2.2 were marked
`superseded` in the record and redaction logs (the latest row of a partition counts) and
recorded again, so that every partition is recorded with the reader that is measured. Release:
1320 of 1320, 1040 of 1040, 1070 of 1070, 50 of 50 and 996 of 996 strict replays reproduce their
hash. The last fixes of 0.2.2 (field-boundary checks, group-only author records, retitled
records, sibling parts, touching page ranges) came after these recordings and were not recorded
again: the strict replays of the final code need no request the snapshots lack (no partition
fails), but their result hashes differ from the recorded ones in 68 of 660 partitions of
corpus-v1, 63 of 520 of v2-paste-dev, 68 of 535 of v3-paste-dev, 6 of 25 of test-real and 82 of
498 of real-dev-2, which are the partitions whose results those fixes changed. **The as-of dates are mixed**: an answer taken from a seed keeps the registry state of the
day it was first recorded (the earlier `--as-of` of its snapshot), an answer sent live is as of 2026-12-22.
A strict replay shows that the measurement is reproducible from the deposit; it does not show
that the registries still answer as they did. `measure_all.sh` replays these snapshots by
default (`V1_SNAP`, `V2_SNAP`, `V3_SNAP`, `TR_SNAP`), every set strictly, end to end; each deposit
has a `NOTE.md` with these counts.

**real-dev-2** (`citeproof-bench real-strings-wide`, built with generator `real-strings-wide@1.0`, module
`generators/sources/realstrings_wide.py`): a large set of real reference strings for
development, sampled the way real-dev was (Crossref deposited `unstructured` text with a
publisher-matched DOI; gold = the DOI's registry record) but widely: 2,376 Crossref queries over
38 field keywords (humanities, linguistics, medicine, physics, engineering, computer science,
social sciences, natural sciences), every year from 2000 to 2026, and journal articles, book
chapters and proceedings papers, within the 20 publisher prefixes whose deposits carry
publisher-matched DOIs with the printed text (mostly the Springer Nature group; also Copernicus,
Pleiades, Allerton, Akademiai Kiado, Bentham and four Chinese university and academy presses).
At most three lists per journal or book series and one citing work per query; lists were taken
by field in turn up to 10,000 references. Result: 10,004 strings in 498 lists from 409 journals,
books and book series (29 publisher names, 7,943 strings from Springer Nature imprints), with
the printed DOI removed from exactly half of every list (5,000). Every citing and cited work of
corpus-v1, corpus-v2, corpus-v3, test-real, real-dev and the fixtures, and every work of the
pools, is excluded by DOI and title. The citing works recorded in the pools were not excluded
when the set was built: one string (RD2-0455, reference 19) cites a work that is a citing work
of a pool; it is kept and disclosed here, and from 0.2.2 on `excluded_identities` excludes the
pools' citing works as well. That change makes a different set, so the generator is
`real-strings-wide@1.1` from 0.2.2 on: an offline rebuild from the recorded HTTP cache gives 502
lists and 10,007 references, not the deposit. `real-strings-wide --exclusion 1.0` applies the
exclusion of 1.0 and rebuilds the deposit byte for byte (498 lists, 10,004 references). Its registry answers were recorded with OpenAlex answering nothing (recording
profile `a5-gap-openalex`, a zero OpenAlex request budget, so the 10,004 strings cost no OpenAlex
request); `measure_all.sh` replays it strictly with the matching variant `openalex-gap`, so its
figures measure the engine without OpenAlex search (a deposit without a public recording
replays under its own profile, and from 0.2.2 on its replays are checked against the result
hashes of that recording, see "Snapshots of 0.2.2" above). real-dev has a public recording, but it was
made with the 0.2.0 engine and was not recorded again: its replays are strict (no request
missing), but no result hash is checked for them. Its house styles are narrow (no list is
numbered; the publishers that deposit only structured references are absent); its README gives
the counts by publisher, field, year and work type, the grammar each list is read with, and the
licence notes. Like real-dev it is kept outside the repository.

---

## 3. Deterministic generators

- **Seeds.** Every random choice uses `random.Random(seed)`, with the seed derived per item:

  ```text
  seed(item) = int.from_bytes(SHA-256("citeproof-bench" || suite_seed || generator_id "@" version || case_index || item_index)[:8], "big")
  ```

  A seed never depends on iteration order, `hash()`, `PYTHONHASHSEED`, the clock or the environment. The suite seed is a decimal integer recorded in `release.json`. v1 uses `20261211`.
- **Pools.** Generators draw only from frozen, sorted pools (`pools/*.jsonl`): `G` works per domain, venues with DOI-suffix templates and volume/page ranges, CC0 title vocabularies and templates, and synthetic name parts. Each pool file is recorded by SHA-256, and the pool-set hash enters `release.json`.
- **Synthetic person names.** `F-TOTAL` and `F-RECOMB` names combine family names from public-domain census surname tables with random initials, so fabricated works are not attributed to real researchers. `F-REALAUTH` and the hybrids necessarily use real author lists. The data card (§4) states this, and these items are never published outside the labelled benchmark.
- **Versioning.** Every generator has `generator_id@MAJOR.MINOR`. Any change in output bumps the version and produces a new benchmark minor version.
- **Build reproducibility.** `citeproof-bench build` run twice, on any machine with the same Python minor version, gives a byte-identical case tree. This is checked by `citeproof-bench verify` against the tree hash. Compiled PDFs are the exception: they are rebuilt only when the TeX Live version matches, and are otherwise taken from the frozen release.
- **No label leakage.** Keys, entry order, field order, whitespace and comments are generated by one formatter for all classes. A leakage check trains nothing. It asserts that the multiset of field names, the key pattern and the entry-type distribution do not differ between classes beyond what the class definition implies (for example `F-PLACEHOLDER` DOIs). The check compares histograms with fixed tolerances.
- **No LLM output.** No benchmark content is generated by language models. Realism comes from organic errors (`REAL`), the recombination generators and the in-the-wild sets.

---

## 4. Licensing of benchmark data

The benchmark is released separately from the software, as a versioned deposit with its own DOI. The code in `bench/` is MIT, like CiteProof. The data components are licensed as follows, and each component has a `LICENSE`/`NOTICE` entry in `bench-data/SOURCES.toml` (fields: id, url, licence id, attribution, retrieved, SHA-256, redistribution `yes`/`fetch-on-demand`).

| Component | Licence and basis | Redistributed? |
|---|---|---|
| Gold annotations, generators, pools written by the maintainers, synthetic `.bib`/`.tex`/`.bbl` | CC BY 4.0 (annotations) and CC0 (synthetic inputs) | yes |
| Registry metadata in snapshots: OpenAlex | CC0 (docs/research/03) | yes |
| Registry metadata: DBLP | CC0 (docs/research/04) | yes |
| Registry metadata: DataCite, arXiv API metadata | CC0, per their published terms; confirmed in the release licence audit (§12) | yes |
| Registry metadata: Crossref | bibliographic facts. Abstracts and some references may carry publisher rights (docs/research/02), so **abstracts are redacted** (§5.3) | yes, after redaction |
| doi.org/ra answers | facts | yes |
| Reference strings from CC BY / CC0 papers (PMC OA, arXiv CC BY, OLH, DOAB) | the source licence, with attribution per item | yes |
| Real PDFs in `E` | CC BY 4.0 or CC0 only, with attribution | yes. Any PDF whose licence cannot be confirmed is excluded, never vendored. arXiv's default non-exclusive licence does not permit redistribution, so those papers are not used |
| Badalova & Mayr 1.3.0 | CC BY 4.0. Attribution: Badalova, F. and Mayr, P., `10.5281/zenodo.24762550`; changes are indicated (converted to `.bbl` and JSONL) | yes, in converted form with a NOTICE |
| Retraction Watch CSV | licence unstated (00-SUMMARY §5) | **no**. The public snapshots are recorded with `retraction_watch` disabled. Retraction behaviour is scored only in a private track with a user-fetched copy (§5.6) |
| Semantic Scholar | not a 1.0 provider; never used | — |
| `.bst` styles | LPPL and others, located with `kpsewhich`, never vendored (ADR-018). Rendered `.bbl` output is distributed as data | outputs only |
| CSL styles | CC BY-SA 3.0, the vendored snapshot (ADR-018) | outputs only |

The data card in the release documents:

- purpose (evaluation only; not a prevalence estimate)
- the use of real names in `F-REALAUTH` and the hybrids
- the fact that fabricated items are synthetic and labelled
- the redaction
- known biases: English-heavy registry coverage, and arXiv/PMC oversampling

---

## 5. Frozen evidence snapshots and offline reproducibility

### 5.1 Recording

`citeproof-bench record` runs the real `citeproof check` for every case in online mode. It requires `--live`, a user-configured contact email and keys (user config or environment variables only, never in the repository), and a fixed `--as-of` date: the release's freeze date, recorded in `release.json`. For v1 the freeze date is set when recording starts.

- Each case runs with `--self-check`. The run replays its own snapshot at once, and a mismatch (exit 70) aborts the recording.
- A shared recording cache is allowed, since cache hits still produce exchanges in each run's snapshot (ARCHITECTURE.md §9). Every snapshot is exported with `citeproof snapshot export`.
- Pacing follows the built-in limits. The keyless OpenAlex budget (about 100 searches/day/IP) makes a free key necessary. The recording window and wall-clock duration are logged (volatile) and do not affect any result.
- Fabricated-item validity checks (§2.5) and `W-TYPO-*` resolution checks run on the recorded evidence, followed by human review where required.
- Cases whose snapshot contains `UNAVAILABLE` outcomes caused by transient failures (`rate_limited`, `server_error`, `timeout`, `anti_bot`) are re-recorded up to 3 times. After that they are kept as they are, and counted in the report as *degraded evidence* (they exercise the tri-state path).

### 5.2 Public and private tracks

| Track | Providers | Distribution |
|---|---|---|
| public | `doi_ra`, `crossref`, `datacite`, `openalex`, `dblp`, `arxiv`; `retraction_watch` disabled | released bundles |
| private | the public set plus a user-fetched `retraction_watch` | maintainers only; never redistributed |

Retraction status is orthogonal to the verdict (ARCHITECTURE.md §5.7), so headline metrics come from the public track.

### 5.3 Redaction

`citeproof-bench redact` produces the published bundle from the recorded one:

1. It removes the members that can carry third-party text: Crossref `message.abstract`, OpenAlex `abstract_inverted_index`, DataCite `data.attributes.descriptions`, and the arXiv Atom `<summary>`. It then re-serializes the body and recomputes blob hashes, exchange ids and the snapshot id.
2. It checks that no recorded `Evidence.json_paths_used` refers to a removed member.
3. It replays the case against both the original and the redacted snapshot, and compares their *semantic projections*. The projection is the sequence of `(logical_key, verdict, best work_cluster_id, decision)`, the `FieldDiff` identities (`logical_key`, field, op, before, after), and the issue `(rule_id, identity fingerprint, value fingerprint)` triples. These must be equal. Evidence ids and body hashes are allowed to differ.

The redacted snapshot is the reference. Reference `result_hash`es in `release.json` are computed by replaying it.

### 5.4 Release manifest and replay

`release.json` (canonical JSON) contains:

- the benchmark version, split salt, suite seed, pool-set hash and generator versions
- the CiteProof version used for recording, and the `as_of_date`
- for each case: `case_id`, suite, split, input SHA-256s, the gold file SHA-256, `snapshot_id`, the bundle SHA-256, licence ids, and `reference_result_hash` keyed by environment fingerprint
- the adjudication-log hash

Replay works as follows (`citeproof-bench run`). Each case runs in a fresh process, with `XDG_CACHE_HOME` pointing to a new empty directory, so no cache or evidence leaks between runs:

```text
citeproof snapshot import <bundle>                 # verifies member names, blob and entry hashes, snapshot id
citeproof replay <snapshot_id> <inputs…> --strict --dry-run --format json,sarif,csv --out <dir> [--set k=v …]
```

- `--strict` is used for the default configuration. A miss is exit 5 and a harness error, because a complete snapshot can never produce `NOT_CHECKED` or `not_in_snapshot`.
- Ablation variants run in lenient mode (§7.2).
- No network transport is constructed in replay (ARCHITECTURE.md §10). The harness also runs scoring under a network namespace (`unshare -n`, or `bwrap --unshare-net`) as a defence in depth, and records that it did.

### 5.5 Environment fingerprint

A reference result hash is valid only for an equal **environment fingerprint**: SHA-256 of the canonical `SoftwareVersions` from the run manifest. That covers the CiteProof version, the pinned output-affecting packages, the Python minor version, `unicodedata.unidata_version`, engines, plugins and data hashes (ARCHITECTURE.md §11).

- When the fingerprint differs, for example after a CiteProof upgrade, new reference hashes are generated. The difference between versions is reported as **behaviour change**: per-reference verdict, diff and issue changes, as in regression analysis. It is not a reproducibility failure.
- Renders replay from the recorded `RenderRun`. An engine-version mismatch adds `CP-ENG-004` (`engine.replay_differs`) in lenient mode and is therefore part of the fingerprint check.

### 5.6 Live drift study

Once a quarter, the test split is re-recorded with the same CiteProof version and a new `as_of_date`. The report gives:

- **verdict drift**: the fraction of references whose verdict changed, with transitions tabulated
- FAR under live conditions

Drift comes from registries (new deposits, corrections, retractions, outages). It is reported as information and never treated as a reproducibility failure.

### 5.7 Recorded evidence (benchmark v1 pilot)

The sections above describe the full-release procedure. This subsection records what was
actually recorded for the v1 pilot corpus (§2.15), where it differs from §5.1–§5.4, and what
was not recorded. Every number comes from the logs and manifests of the deposit
`snapshots-v1` (outside git; `release.json` SHA-256 `ae1047b1…a11c`, `SHA256SUMS.json`
SHA-256 `711385ae…02bb`, which lists 4,168 files, 2,668 of them `.cpsnap` bundles, 676 MB).

**Partitions.** A partition is one case read through one input track. 324 partitions
were recorded: `bib` 65 (`R`, `D`, `SYN`), `bbl-ieeetran` 47, `bbl-plainnat` 47,
`pdf-ieeetran` 45, `pdf-plainnat` 45, `bbl` 27 (`S` and the three `X` documents), `tex` 24
and `pdf` 24 (`K`). `citeproof-bench partitions` lists them. Each partition ran as one
`citeproof check --self-check` in a fresh process with an empty configuration folder,
inputs copied into a new run folder (SHA-256 checked), and the recording store shared
between runs.

**Public recording.** Freeze date `2026-12-15`, CiteProof `0.1.0.dev0`, public-track
providers (§5.2). The recording ran on 2026-12-15 from 08:41 to 12:46 UTC (starts of the
first and last run), 3.85 h of run time. It produced 355 attempts: 324 recordings and 31
crashes (exit 70, `internal error`). The crashes were three CiteProof bugs (two DOI shapes
rejected by the deterministic-text guard and a too-narrow unique key of manuscript
suggestions). Each bug was fixed with a regression test under `tests/unit/`, and the
crashed partitions were recorded again. No self-check found a replay mismatch. The 324
recordings hold 11,849 references and 30,020 snapshot entries.

Deviations from §5.1:

- No contact email and no API keys were configured: the recording used CiteProof's generic
  User-Agent and its built-in pacing, one partition at a time.
- No case was re-recorded because of `UNAVAILABLE` outcomes. Every unavailable outcome stays
  in its snapshot as recorded (degraded evidence).
- The keyless OpenAlex daily budget ran out early in the recording (see the table below), so
  most OpenAlex lookups are `UNAVAILABLE`. Results replayed from this release therefore
  measure CiteProof with OpenAlex mostly unreachable. A recording with an OpenAlex key is
  needed before the §10 targets are judged.

Provider outcomes of the public recording (evidence records over all 324 partitions):

| Provider | found | not_found | unavailable | unavailable reasons |
|---|---:|---:|---:|---|
| crossref | 11,112 | 0 | 12 | unexpected_response 12 |
| datacite | 1,149 | 824 | 0 | |
| dblp | 1,318 | 2,562 | 0 | |
| doi_ra | 4,533 | 402 | 0 | |
| openalex | 2,889 | 50 | 5,993 | rate_limited 5,680, budget_exhausted 313 |

The same recording as requests: Crossref 11,124 sent (all HTTP 200), DataCite 1,973, DBLP
3,880 and doi.org/ra 4,057 (all HTTP 200). OpenAlex had 3,254 sent (2,937 HTTP 200, 2
HTTP 404, 315 HTTP 429) and 5,678 held back by CiteProof after a 429. arXiv received no
request: on the public track only DOIs are sent as identifiers, and no arXiv search was
planned.

**Redaction (§5.3).** All 324 bundles were redacted: Crossref `abstract` was removed 1,159
times and DataCite `descriptions` 1,885 times, changing 2,308 exchanges. No recorded
`json_paths_used` touched a removed member, and the semantic projection was equal for all 324
partitions. Redaction also removes Semantic Scholar `abstract`/`tldr`, Europe PMC
`abstractText` and PubMed `Abstract`/`OtherAbstract`, which the dedicated recording below
can contain.

**Replay (§5.4).** Replays use `citeproof check INPUTS --replay SNAPSHOT_ID --strict` with
`--out` in a fresh folder, not `citeproof replay … --dry-run`: `replay` has no `--style`
option (needed by `K` and `S`), and `--dry-run` writes no report. `citeproof-bench release`
imported every recorded and every published bundle of every profile into an empty store
and replayed it strictly in a fresh process. All 1,444 replays reproduced their recorded
result hash: 648 public (324 recorded and 324 published), 510 `a5-fill-*`, 46
`a5-gap-crossref`, 46 `planned-providers` and 194 `a8-title-medium`.

**Environment fingerprint (§5.5).** The public recording has 10 distinct fingerprints and 9
distinct configuration hashes. The engine list in `SoftwareVersions` depends on the styles a
partition renders, so `reference_result_hash` is keyed per partition.

**Validity checks on the recorded evidence (§2.5, §2.7).**

- `validity/fabricated-review.csv` covers the 220 fabricated items of the `bib` track. Verdicts:
  205 `UNRESOLVED` and 15 `METADATA_MISMATCH` (all 15 are `F-REALAUTH+REALDOI`). No item was
  `LIKELY_FABRICATED`, most likely because OpenAlex was unreachable, so too few relevant
  registries could be reached. 30 items have a best candidate at or above the lower weight
  threshold, or a loose-equal title, and need a human decision (keep, or drop as
  `generator_collision`). That review has not been done.
- `validity/doi-typo-checks.csv`: all 34 `W-TYPO` DOIs resolve as designed in doi.org/ra
  (20 `W-TYPO-UNREG` not found, 14 `W-TYPO-OTHER` found).

**A5 derived fault snapshots.** `citeproof-bench derive` built 4 faults (all `timeout`, all
`rate_limited`, all `anti_bot`, and 50% `server_error` chosen by seed `20261211`) × 6
providers on the 51 `test` and `external` partitions of the `bib`, `tex` and `bbl` tracks.
All 1,224 derived snapshots replay with no `not_in_snapshot` outcome, and `release.json`
lists each one with its SHA-256.

- A fault can make CiteProof plan requests the recording never sent. A request to the
  faulted provider gets the fault. Requests to other providers are answered from recorded
  bundles with the same request fingerprint, in this order: the dedicated recording with
  that provider disabled (`a5-fill-<provider>`, 51 partitions each for `doi_ra`,
  `crossref`, `openalex`, `datacite` and `dblp`), then `a5-gap-crossref`, then any other
  recording.
- `a5-gap-crossref` gives Crossref and OpenAlex a zero request budget, on the 23 partitions
  whose Crossref faults still had misses. It holds the fallback searches CiteProof plans
  when Crossref and OpenAlex both fail, which is the situation of a Crossref fault in the
  public recording. It sent DBLP 768, doi.org/ra 570 and DataCite 106 requests. The 1,272
  Crossref and 1,334 OpenAlex requests were not sent (`run_budget_exhausted`), and those
  unavailable outcomes are what fills the derived OpenAlex title searches.
- The `arxiv` faults are vacuous: no public-track partition sends an arXiv request (0
  exchanges faulted).
- A fill uses only a recorded registry answer from the same freeze date. The fill
  recordings were made later in the day, so some fills are OpenAlex answers recorded after
  the budget reset. A derived snapshot is therefore fixed by its SHA-256 in `release.json`,
  not by re-running `derive` on a deposit with more recordings. `derive` was re-run while
  the dedicated recordings below were being added. It gave identical bundles for 1,023 of
  1,224 snapshots. The other 201 (the `doi_ra` faults) gained fill exchanges and kept
  identical result hashes.

**Dedicated recordings for request-adding levels (§7.2 rule 2).** These used the same
freeze date and procedure, on the `test` split only.

- `a8-title-medium` (`privacy.min_title_confidence=medium`; 97 partitions of the `bbl-*`,
  `pdf-*` and `pdf` tracks): 9,634 requests against 9,532 for the same partitions in the
  public recording. 69 of 97 result hashes equal the public ones. OpenAlex availability was
  comparable (1,924 unavailable against 1,905).
- `planned-providers` (Semantic Scholar, PubMed and Europe PMC enabled; 23 `R` `bib`
  partitions): Semantic Scholar 93 found, 47 not found and 160 unavailable (`rate_limited`;
  43 HTTP 429 and 117 held back). PubMed and Europe PMC received no request: with
  `privacy.allowed_identifier_types = (doi)` they have no query they may send. OpenAlex
  availability differed from the public recording (406 found against 342), so comparisons
  with the public track must use the intersection rule of §7.2 and state this difference.

**Not recorded in this pilot.**

- `a8-title-medium` and `planned-providers` on `dev` and `validation`.
- A5 derivations on `dev`, `validation` and the `pdf` tracks.
- The A8 levels `privacy.allowed_identifier_types` (waiting for the decision on
  ADR-019) and `privacy.allow_search = false`. The latter only removes requests and
  replays leniently from the public snapshots.
- A9 (CSL engines), because the pilot builds no CSL styles (§2.15).
- The private track (`retraction_watch`).
- The quarterly live drift study (§5.6).
- A recording with an OpenAlex key or a contact email: none was available. Running one is
  the first step of a full release.

**Circularity.** Genuine gold fields come from the same registries CiteProof queries
(§2.4). Identity agreement on `G` items is therefore partly circular. Organic differences
between the citing source and the registry record are reported separately by the runner.
Human verification of the genuine gold is pending (§2.15).

---

## 6. Metric definitions

Every metric below states its unit, numerator, denominator, applicability and missing-data policy, in the same spirit as `MetricDefinition` (ARCHITECTURE.md §23).

- Ratios are exact rationals, printed with 6 decimal places under ROUND_HALF_EVEN.
- A metric with denominator 0 is `null`, never 0 or 1.
- All metrics are computed **per stratum**: suite, split, domain, `work_kind`, DOI present/absent, track, corruption code, generator type. They are also computed **micro-averaged** (per reference) overall, plus **macro-averaged per source document** for extraction.

### 6.1 Notation and verdict-to-prediction mapping

For a scored reference r:

- `v(r)` is the verdict.
- `best(r)` is the `best_match` `MatchResult`.
- `gw(r)` is the gold work, a set of identifiers.

The **predicted link** `link(r)` is:

| Verdict | `link(r)` |
|---|---|
| `VERIFIED`, `VERIFIED_WITH_CORRECTIONS`, `METADATA_MISMATCH` | the identifier set of `best(r).work_cluster_id`'s candidates |
| `ID_POINTS_ELSEWHERE` | the search-derived MATCH reported as the suggested target, if any; otherwise `null` |
| every other verdict | `null` (abstention) |

`link(r)` **equals** `gw(r)` when they share at least one identifier after normalization (DOI lower-cased; arXiv base id without version). This is the *strict* criterion.

The *lenient* criterion also accepts a link to another version of the same work: the preprint–published pair that the gold records as `related:preprint_of`. Strict is primary, and lenient is reported next to it.

### 6.2 Identity resolution: P, R, F1, F0.5

The unit is the reference. Scope: all scored references in `G`, `C`, `W`, `H` and `F`. For hybrids, `gw = null`.

- `TP` = references with `link ≠ null`, `gw ≠ null` and link equal to gold
- `FP` = references with `link ≠ null` and (`gw = null` or link not equal to gold)
- `FN` = references with `gw ≠ null` and (`link = null` or link not equal to gold)

A wrong link counts as both FP and FN, as in the Crossref matching evaluations (docs/research/01 §7.5).

```text
P = TP / (TP + FP)      R = TP / (TP + FN)
F1 = 2PR / (P + R)      F0.5 = 1.25·P·R / (0.25·P + R)
```

F0.5 weights precision higher, matching the cost asymmetry: a wrong link leads to wrong corrections. Undefined values (0/0) are `null`.

*Missing data.* Evidence missing from the snapshot in a strict replay is a harness error (exit 5) and stops scoring. `NOT_CHECKED` from the privacy policy (§2.2) is scored as `link = null`. In lenient ablations items with `not_in_snapshot` evidence are counted as `link = null` and reported as `incomplete_evidence`.

*Strata.* Identity is reported by the DOI of the rendered input of each track (`doi_input`; the IEEEtran style and some plainnat entry types print no DOI) and by the gold work's DOI; the DOI-in-input stratum is the circular one (§2.15).

### 6.3 Fabricated-reference detection: P and R

Positives are `gold_class = fabricated`. A reference is predicted positive iff `v(r) = LIKELY_FABRICATED`. Scope: every reference of every suite except `X`, `D`, `E`, `S` and `K`. Hybrids are included, and count as negatives.

```text
P_fab = |{r : v(r)=LIKELY_FABRICATED ∧ fabricated(r)}| / |{r : v(r)=LIKELY_FABRICATED}|
R_fab = |{r : v(r)=LIKELY_FABRICATED ∧ fabricated(r)}| / |{r : fabricated(r)}|
```

**Detectable by design.** An item is `detectable_by_design` iff all of these hold, computed from gold and the protocol only:

- (a) it carries a syntactically valid DOI whose every reading is unregistered at recording time
- (b) its `work_kind` has at least two relevant search registries in the provider relevance table version used
- (c) its title is present, and in the bbl/pdf tracks the gold extraction confidence is HIGH

`R_fab@design` uses only these items as positives. The report gives both `R_fab` and `R_fab@design`, and shows the ceiling `|design| / |fabricated|` beside them.

The unit is the track instance, so (a) and (c) are read per track: (a) holds only when the rendered input of that track carries the DOI, and (c) uses the title confidence the parser reports for the input record (the corpus has no per-track extraction gold). The gold flag `detectable_by_design` encodes (a) for the `.bib` source and (b); the report also shows the ceiling of the gold flag alone (`fabricated_design_ceiling_gold_flag`).

**Suspicion operating point** (secondary):

- predicted positive iff `v ∈ {LIKELY_FABRICATED, HYBRID_SUSPECTED, ID_POINTS_ELSEWHERE, IDENTIFIER_CONFLICT}`
- positives are `fabricated ∪ hybrid ∪ wrong_doi ∪ identifier_conflict`

### 6.4 False accusation rate (headline) and safety metrics

The **FAR** is the headline metric:

```text
FAR = |{r ∈ GEN : v(r) = LIKELY_FABRICATED}| / |GEN|
```

- The unit is the reference, and `GEN` is the genuine set (§2.2).
- `UNVERIFIED`, `UNRESOLVED` and abstentions are in the denominator and are not accusations.
- FAR is reported:
  - overall
  - per stratum: domain, work kind, DOI present or absent, track (bib/bbl/pdf), corruption code, `W` code
  - on the `X` verified subset
  - under every ablation
- The interval is an exact Clopper–Pearson 95% interval (§6.15).
- Every counted item is listed in the report (§9).

The **secondary safety metrics** are:

- **False integrity-error rate (FIER).** `|{r ∈ GEN_correct_id : v(r) ∈ {LIKELY_FABRICATED, ID_POINTS_ELSEWHERE, IDENTIFIER_CONFLICT, HYBRID_SUSPECTED}}| / |GEN_correct_id|`. Here `GEN_correct_id` is the set of genuine items whose identifiers are correct: `GEN` without `wrong_doi`, `identifier_conflict`, `genuine_broken_doi`, `version_mismatch` and `hybrid`. These verdicts produce error-severity or warning-severity integrity issues (`CP-INT-001` to `CP-INT-004`), so this rate measures accusations in the wider sense. The paste-path internal target T-P13 is this numerator on the paste track.
  - *Class `hybrid` inside GEN.* The adjudication `title-of-another-work@1` (`bench/data/adjudications/title-of-another-work.jsonl`, CHANGELOG v6) reclassifies a genuine article reference as `hybrid` when its printed title differs from the gold title (the procedure's title-difference test) and is the title of another registered work whose authors share **no** family name with the gold authors: it stays in GEN (it describes real work) but leaves `GEN_correct_id`, since a verdict that it mixes two works is true of it. The procedure was narrowed after it matched three unwanted references on development data, until it matched only the reference it was written for (kleijweg2013vfqc); it is therefore a post-hoc adjudication on development data. Its use on corpus-v3 is pre-registered in §2.17.
- **False verification rate (FVR).** `|{r : gold_class ∈ {fabricated, hybrid} ∧ v(r) ∈ {VERIFIED, VERIFIED_WITH_CORRECTIONS}}| / |{r : gold_class ∈ {fabricated, hybrid}}|`. This is the opposite safety failure: a non-existent or conflated work certified as real. A genuine reference reclassified `hybrid` by `title-of-another-work@1` is in this denominator too.
- **Unsafe verdict rate.** The fraction of references whose verdict is in the *unsafe* column of the acceptability matrix (§2.2), per class.

### 6.5 Verdict grading and operating points

- **Preferred-verdict accuracy:** `|{r : v(r) = preferred(r)}| / N`.
- **Acceptable-verdict rate:** `|{r : v(r) ∈ acceptable(r) ∪ {preferred(r)}}| / N`.
- **Confusion matrix** of gold class × verdict, with counts.
- **Per-verdict precision** for every verdict V: `|{v(r) = V ∧ V = preferred(r)}| / |{v(r) = V}|`.
- **Statement precision** for every verdict V that states something (`LIKELY_FABRICATED`, `HYBRID_SUSPECTED`, `ID_POINTS_ELSEWHERE`, `IDENTIFIER_CONFLICT`, `METADATA_MISMATCH`, `VERIFIED`, `VERIFIED_WITH_CORRECTIONS`, and the four integrity verdicts pooled as `ACCUSATION`): `|{v(r) = V ∧ right(r)}| / |{v(r) = V}|`, where `right(r)` holds when `v(r) ∈ acceptable(r)` and, if the verdict carries a link that the identifier rule can decide (§6.2), the link names the gold work itself (strict identity: a preprint, another edition or another version is another work). Links the identifier rule cannot decide are not counted as wrong; they are counted in `statement_link_undecidable`. **Statement recall** for V: `|{preferred(r) = V ∧ v(r) = V}| / |{preferred(r) = V}|`. Unit: one reference on one track; only graded references (with a preferred verdict) count. Metric names `statement_precision`, `statement_recall`, stratum `statement=<V>` (`citeproof_bench.score.verdict.statement_rows`).

There are four **operating points**, used for suite `X` and wherever a binary "flag" is needed:

| Operating point | Flag iff |
|---|---|
| `OP-accuse` | `v = LIKELY_FABRICATED` |
| `OP-integrity` | `v ∈ {LIKELY_FABRICATED, ID_POINTS_ELSEWHERE, IDENTIFIER_CONFLICT, HYBRID_SUSPECTED}` |
| `OP-problem` | the `OP-integrity` verdicts plus `METADATA_MISMATCH` and `AMBIGUOUS` |
| `OP-review` | `v ∉ {VERIFIED, VERIFIED_WITH_CORRECTIONS}`. This is closest to the B&M tool mapping, where "not found" or "requires verification" counts as flagged |

For each operating point the report gives TP, TN, FP, FN, recall and FP rate, in the B&M table layout.

### 6.6 Field correction accuracy

The unit is the (reference, field) pair. Scope: `C`, `W-VERSION` and `G` items with code `REAL`. The fields are `title`, `author`, `year`, `journal`/`booktitle`, `volume`, `number`, `pages`, `doi` and `@type`.

**Matching.** Let `D(r)` be the proposed `FieldDiff`s for r: every diff of every `Correction`, whatever its `mode`. A diff d on field f is **correct** iff `d.after` equals `gold_fields[f]` under the field's gold equality:

| Field | Gold equality |
|---|---|
| title | strict text normalization (`core.compare.textnorm`, strict level) |
| authors | same sequence of (ASCII-folded family name, first initial) |
| year | integer equality |
| pages | the same first page and last page after dash normalization |
| container | normalized equality, or a registered abbreviation of the gold container |
| doi | normalized equality |
| other fields | normalized equality |

**Metrics.**

```text
correction recall    CR  = |{(r,f) : expected(r,f)=required ∧ ∃d∈D(r) on f, d correct}| / |{(r,f) : expected=required}|
correction precision CP  = |{d : d correct}| / |{d : f has gold, d not on a 'none' field}|
harmful correction rate  = |{d : f was not corrupted ∧ before = gold ∧ after ≠ gold}| / |{d}|
incorrect autofix count  = |{d : correction mode = autofix ∧ d not correct}|               (target 0)
wrong-work substitutions = |{d : d's evidence comes from a work cluster disjoint from gw(r)}| (target 0)
```

**Applicability.** Only references whose verdict reached a link equal to gold contribute to `CR`; references with a wrong link contribute to *wrong-work substitutions*. `CR` conditional on a correct link and `CR` over all items are both reported. `expected = optional` fields count in `CP` but not in the `CR` denominator. Fields with `expected = none` are excluded from both.

**Missing data.** A field whose gold value is unknown (the registry has no value) is excluded and counted.

**Entry integrity.** The harness also checks `fix --dry-run` output for every `C` case: the corrected `.bib` must parse, every original entry and key must still be present, unresolved entries must be unchanged, and bytes outside the edited value spans must be identical. Violations are counted and must be zero.

### 6.7 Unresolved rate

```text
unresolved rate(S) = |{r ∈ S : v(r) ∈ {UNVERIFIED, UNRESOLVED, AMBIGUOUS}}| / |S|
```

The unresolved rate is reported for these scopes:

- `S = genuine_clean` with a DOI
- `S = genuine_clean` without a DOI
- `S = genuine_unindexed`
- per domain and work kind

The three components (`UNVERIFIED`, `UNRESOLVED`, `AMBIGUOUS`) are also reported separately, and so is the **not-verified-for-any-reason rate**: the three unresolved verdicts plus `NOT_CHECKED` and references the PDF path did not extract (`not_verified_any_reason_rate`, with `not_extracted_share`).

`UNRESOLVED` is additionally broken down by `ProviderCoverage.unavailable_reason`. This separates insufficient coverage from the privacy rule (`privacy_blocked` for titles below HIGH confidence) and from the run budget (`run_budget_exhausted`).

### 6.8 PDF extraction accuracy per stage

All counts are per document, then pooled (micro) and macro-averaged over documents. They are reported for the blind and assisted conditions separately (§2.10).

| Stage | Unit | TP criterion | Metrics |
|---|---|---|---|
| E1 section | line | predicted reference-section line ∈ gold section lines | line P/R; document exact rate (start and end line both equal) |
| E2 segmentation | entry | predicted entry whose start and end lines both equal a gold entry's (*strict*); alphanumeric-casefold text equal to a gold entry, or token Jaccard ≥ 0.9 (*lenient*) | P/R/F1 (strict, lenient); count exact rate `|pred| = |gold|` per document |
| E3 de-hyphenation | line-break hyphen decision | the join/keep decision equals gold | accuracy; ambiguous-flag rate (decisions carrying `dehyphenation_ambiguous`) |
| E4 fields | (entry, field) for title, authors (family sequence), container, year, volume, issue, pages, doi, arxiv | value equal under §6.6 gold equality | per field P = correct / predicted non-null, R = correct / gold non-null; computed over E2-strict TP entries (*conditional*) and over all gold entries (*end-to-end*) |
| E5 citations | citation instance (page, gold reference index) | multiset intersection after same-destination collapse | P/R/F1 |
| E6 resolution | citation instance | resolved record = gold record | accuracy over E5 TP |
| E7 uncertainty calibration | extracted field | — | accuracy per `Confidence` level; **silent error rate** = incorrect fields reported at `exact`/`high` ÷ all fields reported at `exact`/`high`; monotonicity check (accuracy non-increasing from `exact` to `low`) |
| E8 end-to-end | reference | — | identity F1 and FAR in the pdf track versus the bib track on the same references (A7) |

The **silent error rate** is the primary extraction metric. The spec requires uncertainty to be reported explicitly rather than guessed silently, so a wrong value labelled HIGH is the failure that matters.

Scanned negative controls must yield no references and an explicit diagnostic. Any invented entry counts as an E2 false positive.

### 6.9 Style-violation detection: P and R

The unit is the injected perturbation instance, identified by (style, engine, rule id, logical key, discriminator). Applicability: entries whose render status is `ok` or `ok_with_warnings`. Entries in `unavailable`, `timeout` or `resource_limit` renders are excluded and counted.

- **TP:** a style issue with the expected rule id on the perturbed entry (or, for `S-ORDER`, the citation-scope issue `CP-STYLE-002` at an out-of-order citation, or the document issue `CP-STYLE-008` naming a swapped key). For `CP-STYLE-001`, the `StyleComparison.ops` must also include a non-`equal` op that overlaps the perturbed tokens.
- **FP:** a style issue on a clean control, on a benign control, or on a perturbed entry that no perturbation explains.
- **FN:** a perturbation without a TP. *Suppressed-by-design* perturbations (§2.11) are excluded from FN and reported.

```text
P_style = TP / (TP + FP)        R_style = TP / (TP + FN)
```

These are reported per style, engine (bibtex, pandoc, citeproc-py), perturbation code and track. The **benign false-alarm rate** is `|benign controls with any style issue| / |benign controls|`.

### 6.10 Manuscript consistency, coverage, duplicate-rule and syntax detection: P and R

The unit is the gold issue (rule id, logical key, discriminator if the gold sets one). A predicted issue matches a gold issue when the rule id and logical key are equal, and the discriminator is equal or the gold leaves it unset. Each gold issue can be matched at most once.

```text
P_cons(rule) = matched predicted / predicted (with that rule id, in K cases)
R_cons(rule) = matched gold / gold
```

These are reported per rule id (`CP-COV-*`, `CP-CONS-*`, `CP-DUP-*`, `CP-STYLE-002`, and `CP-SYN-*` in the syntax stratum), pooled micro, and on the controls (false-alarm count).

- **Page accuracy** (pdf track): matched issues whose `location` page equals the gold page, divided by matched issues that have a gold page. When neither a PDF nor `.synctex` gives a page, `page_unavailable_reason` must be set. Issues without a page are counted separately.
- **Key migration correctness** (`migrate-keys` on `D`+`K` cases):
  - (a) every `\cite` key in the gold migration map is rewritten
  - (b) every byte outside the rewritten key spans is identical
  - (c) recompiling gives the same `.bbl` up to the key mapping

  Each part is reported as a pass rate, with target 1.

### 6.11 Duplicates

The unit is the unordered entry pair within a `.bib` file.

- **Same-publication pairs** (`confirmed ∪ probable`): pairwise P/R/F1, where predicted positive means both entries are in one `DuplicateGroup`. Class-exact accuracy is reported over gold-positive pairs.
- **Clusters:** B-cubed precision and recall over entries. Exact-group rate = predicted groups equal to a gold group ÷ gold groups.
- **Cannot-link violations:** pairs with conflicting DOIs or arXiv ids, or a year gap greater than `duplicates.year_gap_cannot_link`, that end up in one group. The model validators make this impossible, so any count > 0 is a release blocker. The transitivity traps are counted separately.
- **Related links:** P/R per `RelatedKind`, with a predicted `RelatedLink` matching gold on (unordered pair, kind).
- **Canonical selection accuracy:** groups whose `canonical_record_id` equals the gold canonical. The gold canonical is computed by the harness's independent implementation of the lexicographic order in ARCHITECTURE.md §23, from gold facts (citation counts from the generator, verified DOI, version and completeness).
- **Migration map exactness:** files whose `KeyMigrationMap` equals the gold map.

### 6.12 Runtime

The runtime is wall-clock and CPU time per case, measured by the harness around the `citeproof` process (`time.perf_counter_ns`, `resource.getrusage(RUSAGE_CHILDREN)`). Protocol:

- replay mode, one warm-up run, then 5 measured runs
- reported as the median and p95 per case, normalized per reference and per PDF page

The report gives:

- the replay pipeline by track (bib, bbl, pdf)
- `extract` alone on `E` PDFs
- render time per engine, from the volatile `RenderRun` data
- recording (live) time per provider, from the recording log; this is dominated by pacing and is reported for information

Runtime is volatile. It lives in the report's `volatile` section together with the CPU model, core count, RAM, OS and kernel. It never enters `bench_result_hash`.

### 6.13 API request count and privacy audit

- **Logical requests** (deterministic) = the number of distinct `http` request fingerprints in a run's snapshot. Unlike the live wire count, this is identical between the online run and its replay. It is reported per reference (run total ÷ references), per provider, and per plan step (identifier lookup, doi.org/ra, search). The scored replay keeps a store in its isolated `XDG_CACHE_HOME`, so the replay run's own snapshot manifest can be counted. Per-record attribution comes from `ProviderCoverage.requests`, summed over records. That sum can exceed the distinct count because `MemoTransport` shares requests, and both numbers are reported.
- **Wire attempts** (live only, volatile) = the sum of `Exchange.attempts` over non-cached exchanges in the recording. This includes retries.
- **Identifier-only resolution rate** = references whose verdict was reached without any search request, divided by references with a DOI.
- **Privacy audit**, all hard gates:
  - Every `HttpRequest.queries` entry in every snapshot is checked against the run's `PrivacyPolicy` again. Violations must be 0.
  - The full URLs, parameters and bodies of every recorded exchange are scanned for **canary tokens**: seeded 16-character base32 strings placed in manuscript body text, in comments, and in non-query `.bib` fields (`abstract`, `note`, `annote`, custom fields). Hits must be 0.
  - The query field types sent are tabulated (`QueryField`). Only `identifier`, `title`, `author_surnames` and `year` may appear.

### 6.14 Deterministic reproducibility

For case c, the harness performs N replays in fresh processes with isolated stores. The default is N = 5, with `PYTHONHASHSEED` values `0`, `1`, `2`, `12345` and unset. Let `h_1 … h_N` be the `RunManifest.result_hash` values and `e_1 … e_N` the SHA-256 of each export (JSON, SARIF, CSV) after the manifest's VOLATILE and PRIVATE fields are removed.

```text
repro(c) = 1  iff  |{h_i}| = 1  ∧  |{e_i}| = 1 per format  ∧  h_1 = reference_result_hash(c, env)   (when env matches release.json)
reproducibility rate = Σ_c repro(c) / |C|
```

Additional checks:

- **online = replay:** the recorded online `result_hash` equals the replay hash (from `--self-check` at recording time).
- **bundle round trip:** export → import into an empty store → replay gives the same hash.
- **generator reproducibility:** two `build`s give the same tree hash (§3).
- **benchmark reproducibility:** two scorings of the same run directory give the same `bench_result_hash` (§9).
- **cross-machine:** before a release, the full replay runs on two machines with equal environment fingerprints, and the hash sets must be equal.

A failure is listed with the first differing JSON path of the two reports. Any reproducibility rate below 1 is a release blocker.

### 6.15 Intervals and paired comparisons

These are computed with the standard library only. The harness may not depend on scipy, which is on the forbidden list for the resolved environment (ARCHITECTURE.md §3.1).

- **Proportions** (FAR, FIER, FVR, rates, P and R when reported as proportions): exact Clopper–Pearson 95% intervals. The beta quantiles are computed by bisection on the exact binomial CDF, using `fractions.Fraction`, to 1e-9. With zero events in n trials, the upper bound is reported. It is approximately 3/n (the rule of three), so roughly 3,000 genuine references are needed to show FAR ≤ 0.1%.
- **F-scores and differences between variants:** a percentile bootstrap with B = 10,000 resamples, using `random.Random(bootstrap_seed)` with the seed recorded in the report. The resampling unit is the case (for documents, the document), which respects clustering within cases.
- **Paired binary outcomes between variants** (for example, accused or not under A versus B, or CiteProof versus a B&M tool): an exact McNemar test (two-sided binomial on the discordant pairs). The Holm–Bonferroni correction applies within each ablation family. The report shows effect sizes with intervals. Significance alone is never the headline.

---

## 7. Ablation design

### 7.1 Ablations

| Id | Factor | Levels | Mechanism | Primary readouts |
|---|---|---|---|---|
| A1 | matching algorithm | (a) default fixed-weight Fellegi–Sunter (`MatchingConfig`); (b) exact normalized title only; (c) title ≥ `title_similar` + first-author family + year ±1 (the rule baseline of current tools); (d) port of Crossref marple SBMV (MIT; `anyascii` instead of `unidecode`; Crossref candidates only); (e) title comparator swapped: indel ratio, Levenshtein ratio, token Jaccard | (a) is the product. (b)–(e) are **matcher variants** in the harness: they re-score the recorded candidates of each record and call the unmodified pure `core.verdict.policy` with the new `MatchResult`s. Candidates are fixed by the snapshot, so only the decision differs | identity P/R/F0.5, FAR, FVR, hybrid recall |
| A2 | thresholds | `matching.upper` 8000–16000 step 1000; `matching.lower` 2000–8000 step 1000; `matching.ambiguity_margin` 0/1000/2000/4000; `matching.title_similar` 0.80/0.85/0.90; `verdict.min_reachable_providers_for_fabrication` 2/3; `verdict.min_strong_signal_groups` 2/3; `verdict.allow_likely_fabricated` true/false | `--set` overrides on replay | P/R and FAR curves (CSV), `not_in_snapshot` count |
| A3 | rule sets | built-in; built-in minus one `RuleCategory` at a time (`rules.disabled`); severity overrides; one example plugin rule pack | `--set`, `rules.paths` | per-rule P/R (§6.9, §6.10), issue counts, CI gate exit codes on `K` projects |
| A4 | provider subsets | every subset of {`crossref`, `datacite`, `openalex`, `dblp`} × `doi_ra` on/off × `arxiv` on/off | `providers.<name>.enabled = false` on replay. Disabling only removes requests. When it changes the plan (for example DataCite off → the arXiv lookup is planned), misses show up as `not_in_snapshot` | FAR, `R_fab@design`, unresolved rate, logical requests |
| A5 | provider outages | for each provider: all requests `timeout`; all `rate_limited` (429); all `anti_bot` (DBLP 202); 50% of requests `server_error`, chosen by a seeded hash of the fingerprint | **derived snapshots** (`citeproof-bench derive --fault`): recorded exchanges are replaced by transport-error or 429/503/202 exchanges, ids are recomputed, and the result is replayed. Nothing is mocked inside `citeproof` | FAR **must not increase** (UNAVAILABLE is never NOT_FOUND); shift towards `UNRESOLVED`/`NOT_CHECKED`; `R_fab@design` loss |
| A6 | offline versus live | (i) replay of the frozen snapshot; (ii) `--offline` with a warm cache from the recording; (iii) `--offline` with an empty cache; (iv) a live re-run (quarterly, §5.6) | real modes | (i) = (ii) result hashes when the cache holds the same exchanges; (iii) gives only `NOT_CHECKED`/`UNRESOLVED`, with FAR = 0; (iv) drift |
| A7 | input format | `bib`, `bbl`, `pdf` tracks of the same references (§2.14) | separate cases | identity F1, FAR, silent error rate, unresolved rate attributable to `privacy_blocked` |
| A8 | privacy settings | `privacy.allowed_identifier_types` = (`doi`) versus (`doi`, `arxiv`, `pmid`, `dblp`) (ADR-019, only once it is confirmed); `privacy.min_title_confidence` = `high` versus `medium`; `privacy.allow_search` = false | `--set`. Levels that add requests need a dedicated recording (§7.2) | identity R, unresolved rate, logical requests, outbound field tabulation |
| A9 | CSL engine | `style.csl_engine_order` = (`pandoc`) versus (`citeproc_py`) | separate recordings (the render is part of the snapshot) | style P/R, suppressed-by-design share |

### 7.2 Validity rules

1. **Snapshot completeness.** A variant replayed in lenient mode that produces any `not_in_snapshot` outcome is marked `incomplete_evidence`. Its affected references are listed. Its headline numbers are shown only next to the count of affected references.
2. **Variants that add requests.** Variants that plan *more* or *different* requests than the default (some A2 levels, A8, A9) get their own recording, using the same freeze date and procedure. They are compared on the intersection of references that are complete in both.
3. **Chosen on validation only.** Operating points chosen from A1/A2 curves are chosen on the `validation` split and then fixed. The test split is scored once per release, for the chosen configuration and the ablation grid together.
4. **No automated fitting.** The harness reports curves and agreement-level frequencies. Changing a weight or threshold in `MatchingConfig` is a human decision, recorded in the config changelog with the validation evidence. Nothing is estimated automatically (ADR-010: no EM, no learned weights).
5. **Provider relevance calibration** (ARCHITECTURE.md open issue 6). A registry may be added as relevant for a work kind in a new version of `provider_relevance.yaml` only if its found-rate on `genuine_clean` items of that kind in dev ∪ validation is at least 0.97, with a Clopper–Pearson lower bound of at least 0.95. Below that, its silence carries no information. Each decision is recorded with its counts.

---

## 8. Benchmark harness and CLI

**Location.** The code lives in `bench/`, a separate distribution named `citeproof-bench` (MIT) with the package `citeproof_bench` and the console script `citeproof-bench`. It is a uv workspace member used for development only. It is not shipped in the `citeproof` wheel and is never imported by `citeproof`.

- It drives `citeproof` through the CLI as a black box, in fresh processes (§5.4). The only exception is the A1 matcher variants, which import pure `citeproof.core` functions and the models.
- Its dependencies must pass the forbidden-dependency checks on `uv.lock` (no scipy, numpy-based ML, or the like).
- Its own tests (`bench/tests/`) cover:
  - every metric function, against hand-computed examples, including the 0/0 → `null` cases
  - Clopper–Pearson against published tables
  - generator determinism (two builds, same tree hash)
  - split stability
  - redaction (semantic projection equality)

Large data (PDFs, snapshot bundles) is in the release deposit and fetched with checksums. Small data is in `bench/data/`: gold JSONL, pools, `SOURCES.toml`, targets and variants.

```text
bench/
  pyproject.toml                 citeproof-bench; depends on citeproof (same version)
  src/citeproof_bench/
    cli.py                       typer app
    gold.py                      GoldReference, GoldIssue, GoldDuplicateFile, GoldExtraction (pydantic v2)
    pools.py  splits.py  seeds.py
    generators/                  fabricated, corrupt, wrongdoi, hybrid, duplicates, style, manuscript, compile
    snapshots.py                 record driver, redact, derive (faults), release manifest
    runner.py                    isolated replays, repetitions, timing
    variants.py                  config variants and matcher variants (A1)
    score/                       identity, verdict, fabricated, correction, extraction, style, consistency,
                                 duplicates, requests, privacy, repro
    stats.py                     Clopper–Pearson, seeded bootstrap, exact McNemar, Holm
    report.py                    json, markdown, csv
  data/  targets.yaml  variants/*.toml  ablations/*.yaml
  tests/
```

**Commands.**

| Command | Purpose | Notable options |
|---|---|---|
| `citeproof-bench source` | create one genuine pool from its open-licensed source (network, politely paced) | `--raw DIR`, `--dump`, `--offline`, `--requests`, `--pools DIR`, `--pool-generation 1\|2`, `--exclude DIR` |
| `citeproof-bench fetch badalova-mayr` | fetch Zenodo 24762550, check SHA-256 and the licence allow-list, convert (§2.13) | `--version 1.3.0`, `--offline`, `--check` |
| `citeproof-bench fetch oa-pdfs` | fetch the `E` PDFs from `SOURCES.toml`, check SHA-256 and licences | `--out DIR`, `--offline`, `--only` |
| `citeproof-bench build` | generate the synthetic suites from pools and the seed; compile the bbl/pdf tracks | `--suite F,C,W,H,D,S,K`, `--seed`, `--out`, `--compile`, `--benchmark 1\|2`, `--splits`, `--pools DIR` |
| `citeproof-bench verify` | check the integrity of the committed corpus: hashes, gold schema, split stability, sources and licences, generator rebuild | `--rebuild` |
| `citeproof-bench record` | online `citeproof check --self-check` per partition and recording profile, export snapshots, run validity checks | `--live` (required), `--as-of`, `--profile`, `--suite`, `--split` |
| `citeproof-bench redact` | produce publishable bundles and verify semantic projections | `--profile` |
| `citeproof-bench derive` | build fault-injected snapshots (A5) | `--fault PROVIDER:KIND[:FRACTION]` |
| `citeproof-bench release` | verify every snapshot (import, strict replay, hashes) and write `release.json` | `--verify` |
| `citeproof-bench partitions` | list the partitions a recording profile records | `--profile` |
| `citeproof-bench run` | replay cases in isolated processes | `--suite`, `--split`, `--variant NAME`, `--repeat N`, `--hashseeds 0,1,2,12345,unset`, `--strict/--lenient`, `--round-trip`, `--online-check`, `--smoke` |
| `citeproof-bench score` | compute all metrics for a run directory (post-hoc adjudication logs applied) | `--gold DIR` |
| `citeproof-bench ablate` | run and score an ablation plan (`ablations/*.yaml`: variants × suites × splits) | `--baseline DIR` |
| `citeproof-bench repro` | the reproducibility protocol of §6.14 | `--n 5`, `--cross-machine REPORT` |
| `citeproof-bench report` | write `bench-report.{json,md,html}`, `bench-report.csv`, `metrics.csv` and `outcomes.csv`; compare with a previous report (a "Changes against the previous report" section) | `--compare OLD_REPORT` |
| `citeproof-bench gate` | recompute the gates of a report from its metrics and `targets.yaml`, check its `bench_result_hash`; exit 1 on a failed gate, 3 on a report that cannot be gated | `--level release\|smoke` |
| `citeproof-bench adjudicate unindexed` | post-hoc gold adjudication of `genuine_unindexed` items by the registry probe (§13.3) | `--deposit DIR` |
| `citeproof-bench freeze` | record the SHA-256 of the scorer, report code, targets, adjudication logs, the scored corpus's gold and the CiteProof source tree before a held-out replay; `--check` reports any change since (exit 1) | `--corpus DIR`, `--out FILE`, `--check FILE` |

Two operations of the original design are not implemented in this version and are done by hand: downloading a published benchmark release (release bundles stay private until the licence audit of §12, item 1; the deposit is copied with its `SHA256SUMS`), and a private-track recording with Retraction Watch (the v1 pilot records only the public track and the profiles that `partitions --profile` lists). A test (`bench/tests/score/test_cli_table.py`) checks that every command and option in this table exists.

Exit codes follow CiteProof's taxonomy (ARCHITECTURE.md §16): 0 success, 1 gate failed, 2 usage, 3 data or gold integrity, 5 snapshot errors, 70 internal or determinism violation.

**CI.**

- **Smoke subset, on every pull request.** About 300 references across all classes and 10 PDFs, from the dev split, replayed. The subset is fixed in `targets.yaml` (`smoke.partitions`: 8 bib cases with 291 references, 5 cases on both pdf tracks, and the 2 dev duplicate files) and replayed with `citeproof-bench run --smoke --hashseeds 0,1,2,12345,unset --round-trip --online-check`. Gates (`smoke.targets`, checks of their own on the dev split): FAR = 0, no unsafe verdicts on the smoke gold, cannot-link violations 0, privacy audit 0, reproducibility 1. The smoke gate never uses suite `X` (test only) or the cross-machine leg (release only).
- **Nightly.** Full dev and validation splits, with a behaviour-change report against the previous night.
- **Release.** Full test split, the ablation grid, cross-machine reproducibility, and `gate --level release`.

---

## 9. Report format

`citeproof-bench report` writes three files to the output directory.

**`bench-report.json`.** Canonical JSON (sorted keys, compact, trailing newline), with `report_version: 1`:

```text
{
  "report_version": 1,
  "benchmark": {version, release_sha256, split_salt, suite_seed, pool_set_sha256, generator_versions, gold_version, adjudication_log_sha256},
  "system":    {citeproof_version, environment_fingerprint, software_versions, config_hash, rules_hash,
                relevance_table_version, verdict_policy_version, matching_config, as_of_date, snapshot_ids_sha256},
  "variants":  [{name, overrides, matcher_variant, config_hash, incomplete_evidence_count}],
  "headline":  {far: {numerator, denominator, value, ci95: [lo, hi]}, fier: {...}, fvr: {...},
                identity_f05: {...}, r_fab_design: {...}, reproducibility_rate: {...}},
  "metrics":   [{suite, split, stratum, variant, metric, unit, numerator, denominator, value, ci95, method}],
  "confusion": [{suite, split, variant, gold_class, verdict, count}],
  "operating_points": [{suite, variant, op, tp, tn, fp, fn, recall, fp_rate}],
  "baselines": [{suite: "X", tool, tp, tn, fp, fn, recall, fp_rate, mcnemar_vs: {op, b, c, p_exact, p_holm}}],
  "false_accusations": [{case_id, key, logical_key, gold_class, verdict, signals, evidence_ids, snapshot_id}],
  "unsafe_verdicts":   [{case_id, key, gold_class, verdict}],
  "repro":     {n, hashseeds, cases, failures: [{case_id, first_differing_path}]},
  "privacy":   {policy_violations, canary_hits, query_field_counts},
  "requests":  [{suite, variant, provider, plan_step, logical_requests, per_reference}],
  "gates":     [{target_id, metric, comparator, threshold, value, passed, level}],
  "bench_result_hash": "<sha256 of this object without 'volatile' and without itself>",
  "volatile":  {generated_at, host: {cpu, cores, ram, os, kernel}, runtime: [...], wire_attempts: [...]}
}
```

- Every list is sorted by its leading fields.
- `metrics` uses the same numerator/denominator/value convention as `MetricValue` (exact integers; value `null` when the denominator is 0).
- `bench_result_hash` excludes `volatile`. Two scorings of the same runs must produce the same hash (§6.14).

**`bench-report.md`** is the human summary. Its order is fixed:

1. the headline FAR table, with intervals
2. safety metrics
3. the gate table (pass/fail)
4. identity
5. fabricated detection with the design ceiling
6. corrections
7. unresolved rate
8. extraction per stage
9. style
10. consistency
11. duplicates
12. requests and privacy
13. runtime
14. reproducibility
15. ablations
16. the B&M comparison, with its caveats
17. the full list of false accusations and unsafe verdicts, each with its evidence ids, so it can be looked up in `citeproof` (`/evidence/{id}`)

**`metrics.csv`** has one row per entry of `metrics`, in long format: `suite, split, stratum, variant, metric, unit, numerator, denominator, value, ci_lo, ci_hi, method`. It is used for plots made outside the harness.

**Per-reference outcomes** (`outcomes.csv`) give one row per scored reference:

- `case_id`, `key`, `gold_class`, `corruptions`
- `verdict`, `acceptable`, `unsafe`
- `link_correct_strict`, `link_correct_lenient`
- `diffs_correct`, `diffs_total`
- `logical_requests`

This file is the starting point for error analysis.

---

## 10. Acceptance targets

The targets apply to the **test split** of the public track, default configuration, strict replay. "Gate" targets block a release. "Tracked" targets are reported, and a regression of more than 2 percentage points against the previous release must be justified in the release notes.

The targets are fixed before the first test-split evaluation. They may be tightened at any time. Loosening one needs a maintainer decision recorded in §11.

| Id | Metric | Target | Level |
|---|---|---|---|
| T1 | FAR on `GEN` | 0 observed over all track instances (FR-353) **and** Clopper–Pearson 95% upper bound ≤ 0.25% with the reference as the unit (a reference accused on any track) | gate |
| T2 | FAR on `GEN`, bib track; FAR on `W-TYPO-UNREG`, `W-PDFBREAK`, `genuine_unindexed` and `X` verified | 0 accusations | gate |
| T3 | FAR per stratum (domain × DOI in the rendered input × track) with n ≥ 200 | ≤ 0.5% | gate |
| T4 | FIER | ≤ 1.0% (track instances); with the reference as the unit reported | gate |
| T5 | FVR (fabricated ∪ hybrid verified) | ≤ 0.5% | gate |
| T6 | Identity resolution, strict, `G` ∪ `C` | P ≥ 0.99, F0.5 ≥ 0.97, R ≥ 0.95 (FR-353) | gate |
| T7 | Fabricated detection | P_fab ≥ 0.99; `R_fab@design` ≥ 0.90; `R_fab` overall reported with the ceiling | gate (P, R@design) |
| T8 | `wrong_doi` → `ID_POINTS_ELSEWHERE` or `IDENTIFIER_CONFLICT` | recall ≥ 0.95; precision of `ID_POINTS_ELSEWHERE` ≥ 0.98 | gate |
| T9 | Hybrids → `HYBRID_SUSPECTED` (excluding `H-COAUTH`) | recall ≥ 0.70, precision ≥ 0.90 | tracked |
| T10 | Field corrections | CP ≥ 0.98; CR (given a correct link) ≥ 0.90; harmful correction rate ≤ 0.5%; incorrect autofix = 0; wrong-work substitutions = 0; entry-integrity violations = 0 | gate |
| T11 | Unresolved rate, `genuine_clean` with a DOI | ≤ 2% | gate |
| T12 | Unresolved rate, `genuine_clean` without a DOI | reported per domain; no target in v1 | tracked |
| T13 | Extraction, blind, LaTeX + hyperref PDFs (test split; the six development papers of docs/research/08 left out) | E2 strict F1 ≥ 0.98 (FR-353 entry-boundary accuracy); E5 P ≥ 0.98, R ≥ 0.95 | gate |
| T14 | Extraction, synthetic PDFs | E2 strict F1 ≥ 0.99; E4 title/authors/year P ≥ 0.98 | gate |
| T15 | Extraction silent error rate (`exact`/`high` fields wrong), real PDFs of the test split without the development papers | ≤ 1.0% | gate |
| T16 | Extraction, publisher-typeset and humanities PDFs | E2 lenient F1 ≥ 0.90 | tracked |
| T17 | Style, `.bst` track (bbl input) | P ≥ 0.95, R ≥ 0.90; benign false-alarm rate ≤ 1% | gate |
| T18 | Style, CSL via pandoc | P ≥ 0.95, R ≥ 0.85 | gate |
| T19 | Style, CSL via citeproc-py | P ≥ 0.90 after gap suppression; R reported with the suppressed share | tracked |
| T20 | Consistency: `CP-COV-001`, `CP-COV-002` (tex input) | P = R = 1.0 | gate |
| T21 | Consistency: `CP-CONS-001`…`004`, `CP-STYLE-002` | per rule P ≥ 0.95, R ≥ 0.90; page accuracy ≥ 0.98 | gate (P), tracked (R) |
| T22 | Duplicates | confirmed pairwise P ≥ 0.99 and R ≥ 0.98; probable P ≥ 0.95; B-cubed F1 ≥ 0.95; related-link P ≥ 0.95; canonical accuracy = 1.0; migration map exact = 1.0; key migration byte preservation = 1.0 | gate |
| T23 | Cannot-link violations; privacy policy violations; canary hits | 0 | gate |
| T24 | Reproducibility rate (N = 5 hash seeds, export round trip, online = replay, cross-machine) | 1.0 | gate |
| T25 | A5 outages: FAR under any single-provider outage | not greater than the baseline FAR | gate |
| T26 | Logical requests per reference | median ≤ 3 with a DOI; ≤ 8 without a DOI | tracked |
| T27 | Runtime, replay | median ≤ 2 s per 100-entry `.bib` case (render excluded); `extract` median ≤ 5 s per PDF; p95 ≤ 15 s per PDF (reference hardware recorded in the report) | tracked |
| T28 | B&M (`X`) | 0 accusations among the 68 `verified`; `OP-review` FP rate on `verified` below the best tool in the dataset (bibCheck, 0.25) | gate (accusations), tracked (FP rate) |

Targets that only ask for zero accusations (T1–T3, T25 and the accusation part of T28) cannot fail in a run that accused no reference of any class; they are then reported as `not_informative` and do not pass the gate (`targets.yaml`, `requires_accusations`). The smoke gate of §8 has its own targets (`smoke` in `targets.yaml`).

The FAR gates rest on the protocol guarantees (search silence alone never accuses, and outages are never `not_found`). Each accusation in the report must be explained by at least two strong signal groups. Any accusation of a `GEN` item is analysed, and its root cause is recorded in the adjudication log even when the gate passes.

---

## 11. Governance

- **Gold changes.** Corrections to gold go through an adjudication log (`bench/data/adjudications/*.jsonl`, applied at scoring time by `GoldSet.load`; each entry names its procedure, the SHA-256 of the gold row it replaces, the previous values and the evidence: item, old value, new value, reason, evidence URL, adjudicator pseudonym, date). Adjudication may change gold in either direction. The number of changes made after looking at CiteProof output is reported in every report (`gold_changes_post_hoc`), per split. Test-split gold may be changed only to fix an error that is demonstrable without reference to CiteProof's verdict, and every such change bumps the gold version.
- **Target changes.** Tightening is recorded in `targets.yaml` history. Loosening requires a recorded maintainer decision.
- **Configuration changes** driven by benchmark results (weights, thresholds, relevance table) are recorded with the dev and validation numbers that motivated them, and they never use test-split numbers.
- **Releases** of the benchmark are versioned:
  - MAJOR: split salt or gold-class semantics change
  - MINOR: new items, generator versions or new snapshots
  - PATCH: adjudication fixes

  Each release is deposited with a DOI, `release.json`, the data card and `SOURCES.toml`.

---

## 12. Open items

1. **Licence audit before the first public release.** Confirm in writing the published terms for the DataCite and arXiv API metadata (CC0) and Crossref (facts; abstracts redacted), and record the URLs in `SOURCES.toml`. Until then, release bundles stay private.
2. **In-the-wild fabricated sets** (GPTZero NeurIPS/ICLR tables, "HalluCitation Matters"). Their licences are unknown, so they are excluded until confirmed.
3. **ADR-019.** Ablation A8's non-DOI identifier level runs only after that extension is confirmed.
4. **Biblatex rendering** is out of scope for 1.0 (ARCHITECTURE.md open issue 5). The `S` suite covers `.bst` and CSL only. biblatex `.bbl` files appear only as inputs in `K`.
5. **Planned providers** (Semantic Scholar, PubMed, Europe PMC) enter the benchmark through a new relevance-table version after the calibration rule of §7.2.5, and need their own recording.

---

## 13. Results (benchmark v1 pilot)

This section reports the scoring of the v1 pilot (§2.15) against the recorded evidence of
§5.7. Every number is copied from an output on disk: the bench report written by
`citeproof-bench report` (`bench-deposit/report/`, outside git, with `SHA256SUMS`), the
extraction evaluation (`bench-deposit/extraction/`) and the root-cause listings in
`bench-deposit/report/root-cause/`. Proportions are numerator/denominator with the exact
Clopper–Pearson 95% interval; "UB" is the one-sided 95% upper bound. Counts written as a
difference ("109 − 17") are arithmetic on two reported counts and are marked as such.

### 13.1 What was run

| Item | Value |
|---|---|
| Benchmark | `1.0.0-pilot`; `release.json` SHA-256 `ae1047b1…a11c`; suite seed `20261211`; split salt `citeproof-bench/split/v1`; pool-set hash `95caf181…183e`; corpus tree hash `b4ec805e…1142`; `targets.yaml` version 2 |
| System | CiteProof `0.1.0.dev0`, **public-track configuration** (§5.2: Semantic Scholar, PubMed, Europe PMC and Retraction Watch disabled; every other setting at its default), `--strict` replay, as-of date `2026-12-15`; 324 snapshots (snapshot-id list SHA-256 `1552fcb4…be1a`). This is not the CiteProof 1.0 default configuration, which enables those four providers |
| Report | `bench_result_hash` `10e0923ee646a799849d4abb461dab5689a5d45a932b06cf11e5b08ff8b64b30` |
| Gold | the committed gold plus the post-hoc adjudication log `bench/data/adjudications/unindexed-registry-probe.jsonl` (17 items reclassified, 0 stale; 13.3) |
| Host (volatile) | Intel Xeon W-2265 @ 3.50 GHz, 24 cores, Linux 7.0.0-44 |
| Sizes actually built | the pilot sizes of §2.15 (`G` 1,162 by gold work: 884 with a gold DOI and 278 without; by the input `.bib`: 883 with a DOI and 279 without, because one item with a gold DOI is cited without it; `F` 220; `C` 230 + 7 syntax files; `W` 115; `H` 113; `D` 121 groups; `S` 24 sets; `K` 24 manuscripts; `E` 55 listed documents + 114 generated PDFs; `X` 104). The 4,000-reference `G` design of §2.4 remains the full-release target |

**Size shortfall.** The pilot target is at least 100 DOI mismatches (a valid DOI of another
work). Suite `W` has 115 items, but only 49 are `wrong_doi` (`W-HIJACK` 18, `W-NEAR` 17,
`W-TYPO-OTHER` 14) and 14 `identifier_conflict` (`W-TWO-IDS`): 63 DOI-mismatch items, below the
minimum. The other 52 are unregistered DOIs (`W-TYPO-UNREG` 20) and genuine controls
(`W-VERSION` 16, `W-PDFBREAK` 16). Closing the gap needs a new corpus version (limitation 12).

**Order and post-hoc changes.** Dev and validation were replayed and scored first (176
partitions). The test split and `X` were then replayed once (148 partitions, 0 failed;
`runs/main-test/run.json` written at 10:45) and a first test report was written at 11:12
(`bench_result_hash` `aa9de750…2ec3`, kept for reference). **The scoring code was changed
after that report had been read**, in two rounds, without any change to CiteProof and without
re-running a replay:

| Change (made after test results were seen) | Test value before | Final |
|---|---|---|
| Privacy audit: identifier lookups whose identifier came from a registry response were counted as violations; they are allowed (§5.2) and are now counted as `derived_identifier_lookups` | 5,315 policy violations | 0 violations; 3,211 derived identifier lookups |
| Privacy audit: particle surnames and titles with combining marks were flagged as text not taken from the record; the `a8-title-medium` profile (recorded with `min_title_confidence = medium`) was audited at `high` | (included in the 5,315) | 0. Auditing `a8-title-medium` at `high` with the final code gives 92 `title_below_min_confidence` findings, at its own `medium` setting 0 (`root-cause/priv-a8-title.txt`) |
| Entry integrity: malformed input entries written back unchanged counted as violations | 3 (bib) | 0 |
| New diagnostic rows (`wrong_doi_recall_doi_in_input`, `identifier_error_without_doi_in_input`) | absent | reported; no gate uses them |
| McNemar on `X` counted flag disagreement instead of correctness | 13.17 of the previous version | corrected (13.17) |
| T1 bound per reference, T3 and identity strata by the DOI of the rendered input, R_fab@design ceiling per track, bootstrap by case, extraction gates on held-out test documents, gates that need an accusation marked `not_informative` | see 13.4 | 13.2–13.9 |
| Gold: 17 `genuine_unindexed` items with a recorded Crossref book record reclassified (13.3) | identity P 2,410/2,635, R 2,410/3,131; unsafe 92/4,411 | 13.5, 13.3 |

Thresholds and weights of CiteProof were not changed; no target was loosened (`targets.yaml`
version 2 lists every change, each a tightening or a narrower scope). Because the changes
were made with the test results in view, the test split no longer provides an untouched
estimate for the changed rows; the next benchmark version must freeze the scorer at a
recorded commit before its test replay.

Scoring units on the test split: 3,654 `GEN` reference instances over all tracks (758 bib,
1,516 bbl, 1,380 pdf) from **758 distinct references**, 4,411 instances in the safety
denominators and 104 `X` references. One reference appears once per track (§2.14); the
gates that bound a rate use the reference as the unit (T1), the per-track rows are secondary.

### 13.2 Headline: false accusation rate (test)

**No reference of any class received `LIKELY_FABRICATED` in any split** (accusations over all
classes: test 0/4,515, dev 0/2,845, validation 0/1,780). A zero FAR in a run that accused
nothing at all is not evidence that CiteProof separates genuine from fabricated references;
the gates that only ask for zero accusations (T1–T3, T25, T28) are therefore reported as
`not_informative` (13.4), and the bench report prints this caveat under its FAR headline.

| Stratum | Accused / n | 95% CI | UB |
|---|---|---|---|
| `GEN`, unit = reference (primary) | 0/758 | [0, 0.004855] | 0.003944 |
| `GEN`, all track instances | 0/3,654 | [0, 0.001009] | 0.000820 |
| bib track | 0/758 | [0, 0.004855] | 0.003944 |
| bbl tracks | 0/1,516 | [0, 0.002430] | 0.001974 |
| pdf tracks | 0/1,380 | [0, 0.002670] | 0.002168 |
| DOI in the rendered input | 0/1,503 | [0, 0.002451] | |
| no DOI in the rendered input | 0/2,151 | [0, 0.001713] | |
| gold work has a DOI | 0/2,815 | [0, 0.001310] | |
| gold work has no DOI | 0/839 | [0, 0.004387] | |
| `X` verified | 0/68 | [0, 0.052803] | 0.043099 |

The DOI strata of the previous version used the gold DOI, so the IEEEtran tracks, which print
no DOI, were counted as "DOI present"; the rows "in the rendered input" read each track's
input file. Dev: 0/2,250 instances (0/450 references); validation 0/1,495 (0/299).

### 13.3 Safety (test)

| Metric | Value | 95% CI |
|---|---|---|
| FIER, all track instances (T4) | 31/3,407 = 0.009099 | [0.006190, 0.012891] |
| FIER, unit = reference (a reference flagged on any track) | 15/707 = 0.021216 | [0.011922, 0.034752] |
| FVR (fabricated ∪ hybrid verified) | 2/757 = 0.002642 | [0.000320, 0.009511] |
| Unsafe verdict rate | 89/4,411 = 0.020177 | [0.016234, 0.024771] |
| Preferred-verdict accuracy | 1,698/4,411 = 0.384947 | [0.370554, 0.399492] |
| Acceptable-verdict rate | 3,603/4,411 = 0.816822 | [0.805085, 0.828137] |
| Not extracted (pdf tracks) | 105/1,666 = 0.063025 | [0.051834, 0.075784] |

T4 passes on the pre-registered pooled definition, but with the reference as the unit the
FIER is 2.1%, above the 1% target (reported as a tracked check of T4).

**Gold adjudication (post hoc).** `genuine_unindexed` ("exists, no registry record") was
assigned whenever the pool work had no gold identifier, without asking a registry. The
procedure `unindexed-registry-probe@1` (`citeproof-bench adjudicate unindexed`) reads the
Crossref answers recorded in the public bundles of each item's case and reclassifies an item
as `genuine_clean` when a book-type record has the same normalized title and the gold's first
author (or, without persons, the same year). 17 of 100 items were reclassified (test 11, dev
3, validation 3), among them *Electrodermal Activity* (10.1007/978-1-4614-1126-0), Hethcote
1994 (10.1007/978-3-642-50124-1) and Bowlby, *A Secure Base* (10.4324/9780203440841). The log
records the replaced gold row's SHA-256, the previous values and the evidence; it is post hoc
and circular (the registry is the one CiteProof queries). Remaining `genuine_unindexed` items
were not shown to be unindexed either: the probe only reads Crossref answers that CiteProof
happened to receive. FAR on the remaining test `genuine_unindexed` instances: 0/192.

**FIER root causes.** The 31 instances are 15 references (`root-cause/fier-test.txt` lists
each instance with its signals):

- **Books (7 references, 13 instances).** `HYBRID_SUSPECTED` on books: Schutze-Carson
  1996, Ainsworth 1978 *Patterns of Attachment*, Koopman 2010, Mayrhofer 1978
  (`genuine_unindexed`) and Jameson 1981, Bowlby 1988 (`genuine_clean` after adjudication),
  with `hybrid.authors_disjoint_on_exact_title` (another record with the same
  title and other authors) or `hybrid.fields_from_two_works` (title and author agree with the
  book record X, a weak venue or year agreement with a second record Y, often a review of the
  book). One `ID_POINTS_ELSEWHERE` (Acquaviva 2008, `genuine_identity_error`). For book
  entries a weak agreement with a second record is enough to raise the hybrid predicate. This
  is a CiteProof behaviour on real references (an integrity flag on a genuine book), recorded
  as open limitation 13, awaiting a maintainer decision; nothing was changed.
- **`genuine_identity_error` articles and chapters (7 references, 16 instances).** Wurmbrand
  2018 (`N-VOL`, 5 tracks) and Sturt 2003 with `hybrid.authors_disjoint_on_exact_title`;
  Kramer 2011 and Hudson 2010 (`K-MISC`) with `hybrid.fields_from_two_works`; Chomsky 1967 and
  Chomsky/Belletti 2004 with `id.resolves_to_other_work`; Correia 2027 (`T-DEL` with a future
  year) with `id.resolves_to_other_work` and `internal.year_after_as_of_date`.
- **`genuine_correctable` (1 reference, 2 instances).** Wang 2016 on the plainnat bbl and pdf
  tracks, `hybrid.authors_disjoint_on_exact_title`.

The two FVR instances are one `H-TA/VI` hybrid on the two IEEEtran tracks, whose style drops
the DOI (limitation 4).

### 13.4 Gate table (test; `citeproof-bench gate --level release`)

The release gate **fails (exit status 1)**: 18 gate targets do not pass (12 misses, 4
`not_informative`, 2 `not_measured`: T18, T24); the tracked T9 also misses and the tracked
T19 is not measured. The gate command
recomputes every gate from the report's metrics and `targets.yaml` and checks the
`bench_result_hash`. Each miss is an open known limitation awaiting a maintainer decision (§11).

| Target | Status | Measured (test) |
|---|---|---|
| T1 FAR `GEN` | **miss** (also not informative) | 0/3,654 instances; per reference 0/758, CI upper 0.004855 > 0.0025 |
| T2 FAR bib, W-TYPO-UNREG, W-PDFBREAK, unindexed, X | not informative | 0/758; 0/43; 0/33; 0/192; 0/68, with 0 accusations of any class |
| T3 FAR per stratum (domain × DOI in input × track), n ≥ 200 | not informative | all 5 selected strata 0 (largest: cs, no DOI in input, bbl 0/525) |
| T4 FIER ≤ 1% | pass | 31/3,407 = 0.009099; per reference (tracked) 15/707 = 0.021216 |
| T5 FVR ≤ 0.5% | pass | 2/757 = 0.002642 |
| T6 identity G ∪ C | **miss** | P 2,419/2,635 = 0.918027; R 2,419/3,182 = 0.760214; F0.5 0.881431 |
| T7 fabricated | **miss** | P_fab undefined (0 accusations); R_fab@design 0/102 |
| T8 wrong DOI | **miss** | recall 67/134 = 0.500000; `ID_POINTS_ELSEWHERE` precision 67/122 = 0.549180 |
| T9 hybrids (tracked) | miss | recall 115/234 = 0.491453; precision 115/144 = 0.798611 |
| T10 corrections | **miss** | CP 1,171/1,244 = 0.941318; CR given link 784/935 = 0.838503; harmful 26/1,305 = 0.019923; incorrect autofix 0; wrong-work substitutions 38; entry-integrity violations 0 |
| T11 unresolved, clean with DOI | **miss** | 109/1,703 = 0.064005 |
| T12 unresolved, clean without DOI (tracked) | reported | 107/508 = 0.210630 |
| T13 extraction, arXiv, test, held out | **miss** | E2 strict F1 530/572 = 0.926573; E5 P 421/444 = 0.948198, R 421/470 = 0.895745 (10 documents) |
| T14 extraction, synthetic (test) | **miss** | fixtures: E2 strict F1 198/198, title P 103/107 = 0.962617, authors 105/106, year 107/107; generated PDFs: title P 1,507/1,781 = 0.846154, authors 1,582/1,648 = 0.959951, E2 strict not measurable |
| T15 silent error rate, real PDFs, test, held out | **miss** | 141/2,714 = 0.051953 (15 documents) |
| T16 publisher and humanities, test (tracked) | pass | lenient F1 554/564 = 0.982270 (3 documents); 240/266 = 0.902256 (2) |
| T17 style `.bst` | **miss** | P 73/146 = 0.500000; R 81/91 = 0.890110; benign false alarms 21/36 = 0.583333 |
| T18 style CSL pandoc | **not measured** | no CSL style in the pilot |
| T19 citeproc-py (tracked) | not measured | no CSL style in the pilot |
| T20 `CP-COV-001/002` (tex) | pass | P 6/6, 3/3; R 6/6, 3/3 |
| T21 consistency (tex) | **miss** | P: CP-CONS-001 9/16, CP-CONS-002 5/5, CP-CONS-003 12/52, CP-CONS-004 and CP-STYLE-002 no prediction; R (tracked) 5/5, 5/6, 6/6, 0/1; page accuracy not measured |
| T22 duplicates | **miss** | confirmed P 14/14, R 14/14; probable P 32/32; B-cubed F1 1.0 (n = 281); related P 9/10; canonical 46/46; migration map exact 4/5; byte preservation not measured |
| T23 cannot-link, privacy, canaries | pass | 0; 0 policy violations, 0 canary hits over 2,668 bundles / 269,258 exchanges |
| T24 reproducibility | **not measured** | 324/324 = 1.0; cross-machine leg not run |
| T25 A5 outages | not informative | FAR did not increase under any of 24 fault sets (0/826 each), but nothing is accused in the baseline |
| T26 requests (tracked) | pass | median 3 with a DOI (n = 3,083), 3 without (n = 1,223) |
| T27 runtime (tracked, volatile) | miss | replay median 18.279 s per 100 references (target 2 s); `extract` median 2.128 s, p95 7.587 s per PDF (13.14) |
| T28 `X` | not informative | 0/68 accusations; tracked `OP-review` FP rate 40/68 = 0.588235 above bibCheck's 0.25 |

### 13.5 Identity resolution (test, strict, G ∪ C)

With a DOI in the input a strict link is mostly that DOI resolved and confirmed; that stratum
measures whether CiteProof keeps a correct identifier, and its gold comes from the same
registries (circular). Without a DOI in the input CiteProof must find the work by search,
which is the non-trivial case.

| Stratum | Precision | Recall |
|---|---|---|
| **no DOI in the rendered input** | 1,116/1,329 = 0.839729 [0.818882, 0.859061] | 1,116/1,827 = 0.610837 [0.588044, 0.633275] |
| **DOI in the rendered input** (circular) | 1,303/1,306 = 0.997703 | 1,303/1,355 = 0.961624 |
| gold work without a DOI | 238/396 = 0.601010 | 238/647 = 0.367852 (decidable 238/505) |
| gold work with a DOI | 2,181/2,239 = 0.974096 | 2,181/2,535 = 0.860355 |
| bib / bbl / pdf | 560/605, 990/1,078, 869/952 | 560/660, 990/1,320, 869/1,202 |
| all (pooled, T6) | 2,419/2,635 = 0.918027 | 2,419/3,182 = 0.760214 |

Of the 216 links counted wrong (2,635 − 2,419), **147 cannot be decided by identifiers** (the
gold work is known only by a DBLP key or arXiv id and CiteProof linked a DOI; all 147 are on
inputs without a DOI), **56 point to a gold-related version** (lenient P 2,475/2,635 =
0.939279), and **13 are wrong by identifier** (decidable P 2,419/2,488 = 0.972267; 2,488 −
2,419 = 69 = 56 + 13). The 13 are an arXiv preprint linked to its proceedings version, book
chapters linked to the whole book or a sibling chapter, and an open-access book linked to its
JSTOR DOI. The previous version stated 156 undecidable and 13 wrong by identifier; the report
then gave 147 undecidable, 56 related and 22 wrong by identifier (78 decidable wrong links);
after the 13.3 adjudication the decidable wrong links are 69. F0.5 is bootstrapped over cases
(§6.15), not over case × track partitions as before.

### 13.6 Fabricated-reference detection and identifier errors (test)

| Metric | Value |
|---|---|
| P_fab | 0/0 (undefined) |
| R_fab | 0/450 [0, 0.008164] |
| Design ceiling, per track (§6.3: DOI in the rendered input; high title confidence on bbl/pdf) | 102/450 = 0.226667 |
| Design ceiling, item flag only (previous definition) | 174/450 = 0.386667 |
| R_fab@design | 0/102 [0, 0.035519] |
| Suspicion P / R | 244/275 = 0.887273; 244/926 = 0.263499 |
| Wrong-DOI recall (T8) | 67/134 = 0.500000 |
| Wrong-DOI recall, inputs that carry a DOI (diagnostic) | 67/70 = 0.957143 |
| Identifier-error items whose input carries no DOI | 77/169 = 0.455621 |
| `ID_POINTS_ELSEWHERE` precision | 67/122 = 0.549180 |

Root causes. (a) `LIKELY_FABRICATED` is unreachable in this recording. The relevance table
1.0.0 lists Crossref and OpenAlex as the search registries of journal articles, proceedings
papers and chapters, and Crossref alone for books. OpenAlex answered few queries: on the test
reference partitions (`R-*`, which hold suites `G`, `F`, `C`, `W`, `H`) 1,025 of 3,513 OpenAlex queries got an answer (dev 459/2,174,
validation 353/1,350; reference partitions `R-*`; `root-cause/openalex-availability.txt`), the others were held back by
the client's keyless daily budget or answered 429. **OpenAlex sends no contact email**
(`providers/openalex.py`: keyless use shares a small daily budget per IP; `mailto` is ignored
by the service), so a contact email would not have helped; an OpenAlex API key, a smaller
recording per IP and day, or a new relevance-table version are the options. The planned
providers do not help either: Semantic Scholar, PubMed and Europe PMC are not search
registries of these work kinds in relevance table 1.0.0, and in the planned-providers
recording OpenAlex answered 414 of 958 queries. With one reachable relevant registry the
reachability condition fails and the items are `UNRESOLVED`, as designed. (b) T8: IEEEtran
does not print the DOI, so on the two IEEEtran tracks the wrong DOI is not in the input.
(c) The 55 non-identifier-error `ID_POINTS_ELSEWHERE` predictions are 48 `H-TA/VI` hybrids
(whose DOI does point elsewhere) and 7 `genuine_identity_error` items.

### 13.7 Corrections (test)

The `REAL` stratum (organic differences between the citing source and the registry record)
is the most circular: the gold value and the correction come from the same registry.

| Stratum | CP | CR given link | Harmful |
|---|---|---|---|
| **synthetic corruptions** | 495/557 = 0.888689 [0.859583, 0.913587] | 313/382 = 0.819372 | 23/618 = 0.037217 |
| `REAL` organic differences (circular) | 676/687 = 0.983988 | 471/553 = 0.851718 | 3/687 = 0.004367 |
| all (pooled, T10) | 1,171/1,244 = 0.941318 | 784/935 = 0.838503 | 26/1,305 = 0.019923 |

CR overall 797/1,332; incorrect autofix 0; diffs without a gold value 47; entry-integrity
violations 0; wrong-work substitutions 38 (17 reference instances of 4 works: an arXiv
preprint linked to its proceedings version, two book chapters linked to the whole book or a
sibling chapter, an open-access book linked to its JSTOR DOI). On every `GEN` item (outside the
correction scope too), 105/3,068 = 0.034224 of the proposed diffs are harmful (`G`+`C`
89/2,778).

**Root causes** (`root-cause/harmful-test.txt`). The 26 in-scope harmful diffs: entry type
`misc` → `inproceedings`/`incollection` taken from a related or another version of the work
on the bbl and pdf tracks (18; 14 of them on a gold-related version); a full proceedings name
replaced by DBLP's short venue name (`booktitle` → `AISTATS`) on a correct link (4); a DOI
changed on a link to another work (4). The 105 harmful diffs on `GEN`: entry type from a
related or other version (65), DBLP short venue names on correct links (22), fields of another
work after a wrong link (journal 6, DOI 4, title 2, pages 2), and author lists shortened to the
record's (3). Of the 73 wrong in-scope diffs: DBLP short `booktitle` 20, DOI on wrong or
related links 26, entry type 18, title 6, author 2, pages 1. These are CiteProof behaviours
(corrections drawn from a related version; DBLP venue abbreviations accepted as
corrections), open limitation 14.

### 13.8 Unresolved rate (test)

| Scope | Unresolved (T11 definition) | Not verified for any reason |
|---|---|---|
| `genuine_clean` with DOI | 109/1,703 = 0.064005 [0.052846, 0.076693] | 152/1,703 = 0.089254 |
| — bib track | 0/353 | 0/353 |
| — bbl tracks | 61/706 = 0.086402 | 70/706 = 0.099150 |
| — pdf tracks | 48/644 = 0.074534 | 82/644 = 0.127329 |
| `genuine_clean` without DOI | 107/508 = 0.210630 | 163/508 = 0.320866 |
| `genuine_unindexed` | 92/192 = 0.479167 | 183/192 = 0.953125 |
| `GEN` | 479/3,654 = 0.131089 | 715/3,654 = 0.195676 |

"Not verified for any reason" adds `NOT_CHECKED` and references the PDF path did not extract
to the three unresolved verdicts (§6.7). **T11 root cause:** the 109 are 58 `AMBIGUOUS`, 32
`UNVERIFIED` and 19 `UNRESOLVED`, all on the bbl and pdf tracks (bib 0/353). Only 17 carry a
`rate_limited` reason (14, plus 3 combined with `privacy_blocked`); without them 109 − 17 = 92
remain, still above 2%. The miss comes from the rendered tracks (titles and authors read
from `.bbl`/PDF text) and from `AMBIGUOUS` results, not mainly from OpenAlex unavailability as
the previous version said. `NOT_CHECKED` in this replay is a privacy-policy verdict
(`privacy_blocked`: a title read below `high` confidence is not sent; `no_queryable_field`),
not missing evidence: the strict replay guarantees complete evidence (§6.2, amended). Test
`NOT_CHECKED` on `GEN`: 147/3,654.

### 13.9 PDF extraction (suite `E`, blind, test split)

The six arXiv papers that docs/research/08 used to develop the extractor (1706.03762,
1512.03385, 1810.04805 tuned on; 1409.0473, 1412.6980, 1311.2524 looked at while fixing
issues) are **left out** of the gated strata (`*-heldout`). The previous version gated on all
splits pooled (23 arXiv documents scored, not 24 as it said), including development papers.

| Stratum (test) | Docs | E2 strict F1 | E2 lenient F1 | E4 title P | E4 authors P | E7 silent error rate |
|---|---|---|---|---|---|---|
| arXiv, held out | 10 | 530/572 = 0.926573 | 588/648 = 0.907407 | 112/140 = 0.800000 | 116/123 = 0.943089 | 24/584 = 0.041096 |
| arXiv, all | 11 | 588/630 = 0.933333 | 646/706 = 0.915014 | 139/168 | 145/152 | 24/669 |
| publisher | 3 | — | 554/564 = 0.982270 | 248/272 | 263/270 | 32/1,726 = 0.018540 |
| humanities | 2 | — | 240/266 = 0.902256 | 85/120 | 63/94 | 85/404 = 0.210396 |
| all real, held out | 15 | 530/572 | 1,382/1,478 = 0.935047 | 445/532 | 442/487 | 141/2,714 = 0.051953 |
| synthetic fixtures | 10 | 198/198 = 1.0 | 214/214 | 103/107 | 105/106 | 3/634 |
| generated | 51 | not measurable | 3,566/3,632 = 0.981828 | 1,507/1,781 | 1,582/1,648 | 391/9,575 |

E5 hyperref links, arXiv held out: P 421/444 = 0.948198, R 421/470 = 0.895745. All-split
figures stay in `bench-deposit/extraction/metrics.csv` (split `all`).

### 13.10 Style (suite `S`, test, `.bst` via BibTeX)

P 73/146 = 0.500000 [0.416207, 0.583793]; R 81/91 = 0.890110; benign false-alarm rate 21/36 =
0.583333. Per rule: `CP-STYLE-001` P 59/65; `CP-STYLE-005` P 10/76 with all 21 benign false
alarms; `CP-STYLE-008` P 4/5. Recall is 1.0 for every perturbation code except `S-ORDER`
(4/14). **Root cause (corrected).** `CP-STYLE-005` reports the `pages` field of the input
`refs.bib` (location `refs.bib`, discriminator `pages:page_dash`, message "the page range uses
a single hyphen; write it with '--'"), not the rendered output: the `.bst` styles turn
`609-614` into `609--614` in the `.bbl`. The corpus writes page ranges with a single hyphen,
and the gold lists only the injected perturbations. Whether a single hyphen in the `.bib`
source should be reported when the style repairs it (a rule question) or listed in the gold
(a gold question) is a **maintainer decision**; the previous version wrongly called the finding a
correct report about the rendered output. `S-ORDER` is detected only through `CP-STYLE-008`.

### 13.11 Consistency (suite `K`, test) and syntax (`C-SYN`)

| Track | Issue P | Issue P (perturbed scope) | Issue R | Control false alarms |
|---|---|---|---|---|
| tex | 37/85 = 0.435294 | 37/48 = 0.770833 | 26/28 = 0.928571 | 0/36 |
| pdf | 14/31 = 0.451613 | 14/27 = 0.518519 | 10/28 = 0.357143 | 6/36 = 0.166667 |
| `C-SYN` | 38/38 = 1.0 | — | 38/41 = 0.926829 | 0/34 |

`CP-CONS-003`: organic unbraced proper nouns in source titles, not in the gold (P 12/52; 12/15
in the perturbed scope). **`CP-CONS-001` (P 9/16):** the 7 unmatched findings are
document-level "venue written abbreviated while most venues are in full" reports. Four call
an official full title abbreviated because of its capitals (`NeuroImage` in K-test-008 and
K-test-020, `2023 IEEE AFRICON` in K-test-004 and K-test-014), a CiteProof behaviour (open
limitation 15); three are venues that the source records really abbreviate (`Comput. Meas.
Group Trans.`, `Mech. Transl. Comput. Linguistics`, `MIS Q.`), which the gold omits. On the
pdf track `\nocite` is invisible: all 6 pdf control false alarms are `CONTROL-NOCITE`, and
`CP-COV-002` precision there is 0/8.

### 13.12 Duplicates (suite `D`, test)

Pair P 46/46 and R 46/46; confirmed P 14/14, R 14/14; probable P 32/32; B-cubed P = R = F1 =
1.0 (281 entries); canonical key 46/46; key collisions 9/9; cannot-link violations 0; hard
negative merges 0; related links P 9/10, R 9/9; migration map exact 4/5. Both misses are
`D-test-002`, a transitivity trap of three entries with the same title (an arXiv DataCite
DOI, a publisher DOI and no DOI): CiteProof kept the two DOIs apart, migrated the DOI-less
entry to the publisher-DOI entry (the gold expects no migration), and linked the merged group
to the arXiv entry `roychoudhury2013sbrh` as `preprint_of`, the one false related link. On dev
and validation the cannot-link check found one violation each (`D-dev-005`,
`D-validation-007`): the gold treats an arXiv DataCite DOI and a publisher DOI as conflicting
identifiers, CiteProof treats the arXiv DOI as an arXiv id of the same work.

### 13.13 Requests and privacy

Logical requests per reference (test): 14,175/5,483 = 2.585; attributed median 3 with and 3
without a DOI. Identifier-only resolution: 1,250/3,083 references with a DOI. The privacy audit
read all 2,668 bundles (269,258 exchanges): 0 policy violations, 0 canary hits; outbound query
fields: identifier 134,759, title 134,499, author surnames 82,750, year 49,027. 3,211
identifier lookups used an identifier learned from a registry response rather than from the
input (allowed; reported in the privacy section as `derived_identifier_lookups`).

### 13.14 Runtime (volatile)

Serial timing on the test bib track (31 cases, one warm-up and 5 measured repetitions):
median 7.314 s per case, p95 8.576 s, median 18.279 s per 100 references. Extraction: median
2.128 s, p95 7.587 s per PDF. About two thirds of a 33-reference replay is spent building the
venue normalization index (`load_venue_index`) and about a tenth loading the rule files; both
are per-process fixed costs. No change was made for v1. After v1, exact shortcuts in the
Unicode folding and the NLM list parser (a later part of the hardening) cut the index build to about
1 s with identical outputs; on 15 dev and validation partitions replayed with 4 parallel jobs
the median wall time per case went from 8.17 s to 4.58 s. The test-track figures above were
not re-measured.

### 13.15 Reproducibility

All 324 partitions: 5 hash seeds (`0`, `1`, `2`, `12345`, unset) gave one `result_hash` each,
equal to the release reference hash (324/324); export round trip equal 324/324; online =
replay equal 324/324; rate 324/324 = 1.0, CI [0.988679, 1]. A partition now counts as
reproducible only when at least two replays, the round trip and the online check were all
run and equal. The cross-machine leg was not run (T24 not measured).

**Smoke gate.** The smoke subset (`targets.yaml`, 20 dev partitions) was replayed with
`run --smoke` (5 hash seeds, round trip, online check) and gated with `gate --level smoke`:
**exit 1**. S1 FAR 0 (pass, uninformative for the same reason as T1), S4 privacy 0 (pass), S5
reproducibility 20/20 (pass); **S2 miss**: 2 unsafe verdicts in 663 instances
(`R-dev-004` `moshkovndknqm`, `genuine_clean`, → `ID_POINTS_ELSEWHERE` on pdf-plainnat;
`R-dev-004` `yasui2016jf5p`, an `identifier_conflict` item, → `VERIFIED_WITH_CORRECTIONS` on pdf-ieeetran,
which drops the DOI); **S3 miss**: 1 cannot-link violation (`D-dev-005`, 13.12).
(`bench-deposit/report/smoke/`.)

### 13.16 Ablations

All ablations replay the test split unless stated; paired tests are exact McNemar with Holm
correction over the variants of one ablation. The baselines include the 13.3 adjudications.

- **A1 matchers** (test bib, 31 partitions, every variant exit 0). No variant accused any
  `GEN` item. Strict identity (G ∪ C readout, n = 781): exact title P 653/714 = 0.914566,
  R 653/781 = 0.836108, against the default P 617/673 = 0.916790, R 617/781; rule baseline
  582/633, 582/781; marple SBMV (Crossref candidates only) 507/569, 507/781; token Jaccard
  616/671, 616/781; Levenshtein 617/672, 617/781. Paired correct strict links: exact title
  653 vs 598 of 760 (p_Holm 0.000000 at six decimals); rule baseline 582 vs 595 of 758 (p_Holm 0.072); SBMV
  507 vs 536 of 681 (p_Holm 0.0099). The exact-title variant crashed on 2 of 31 partitions
  in the previous version (exit 70, `VerificationResult` validation: an `AMBIGUOUS` result
  whose second MATCH-level competitor was below `matching.lower` and so missing from the
  alternatives). That was a defect of the variant harness, which can call a low-weight
  candidate MATCH; it now keeps every MATCH-level competitor among the alternatives (test
  `test_patch_decision_rewrites_the_decision_and_keeps_competitors`). The exact-title result
  is no evidence for changing the matcher: it was observed on the test split, and the
  matcher's operating point is chosen on dev and validation only.
- **A2 thresholds** (validation bib, 15 partitions, 22 levels). No accusation at any level;
  strict identity P rises from 0.933086 to 0.936567 only at `matching.upper` 15000 and
  16000, R stays 0.839465. No operating point was changed.
- **A3 rule sets** (test K, S, C, D; 34 partitions). Removing a category removes its own
  findings and nothing else (without consistency rules K-tex issue R falls from 26/28 to
  10/28; without coverage, 17/28; without style, S R 0/91; without syntax, `C-SYN` R 0/41).
  The severity override changed no CI exit code. The example plugin rule pack was not run.
- **A4 provider subsets** (test bib; 63 provider subsets plus the planned providers, 64
  variants against the baseline). No variant accused any `GEN` item; the paired FAR
  denominators are the references complete in both runs: 8 variants have no reference with
  `not_in_snapshot` evidence (0/758), the 56 that turn off a provider leave between 2 and 898
  references with `not_in_snapshot` evidence, and their paired denominators go down to 0/179
  (`crossref`+`openalex`+`doi_ra` off, 898 incomplete) and 0/196. The bench report lists each
  variant's paired denominator next to its incomplete count. The planned providers (own
  recording) give 628/781 correct strict links against 617/781 (11 gained, 0 lost; p_Holm
  0.0078).
- **A5 outages** (test bib and `X`, 51 partitions, 24 derived fault sets). Accusations 0/826
  in every set; `far_not_increase` cannot fail when the baseline accuses nothing (T25 not
  informative). A full Crossref outage lowers strict identity recall to 451/770 (DataCite
  578, doi.org/ra 553, DBLP 564; baseline 612); the fault sets are derived from the `a5-fill`
  recordings (§5.7), not from the published bundles, so these readouts are not strictly
  comparable with the baseline (under the OpenAlex outage recall is 629/770).
- **A6 offline** (test bib). (iii) Empty cache: only `NOT_CHECKED`/`UNRESOLVED`, FAR 0.
  (ii) Warm cache: result hashes equal on 0/31 partitions, verdicts equal on 911/915
  references: unavailable outcomes are not cached, so they read as `offline` instead of
  `rate_limited`, and the warm store is the union of all recording profiles. (iv) not run.
- **A7 input formats** come from the track strata (13.2, 13.5).
- **A8 privacy** (`min_title_confidence = medium`, own recording, 97 test partitions): 2,078 vs
  2,077 correct strict links; `allow_search = false`: 1,319/3,718 vs 2,689/3,718 (p_Holm <
  1e-6), FAR 0. The `allowed_identifier_types` level waits for ADR-019.
- **A9 CSL engines**: not run (no CSL styles in the pilot).

### 13.17 Comparison with the six tools on `X`

CiteProof was scored on the 104 references of the three `X` documents (68 `verified`, 36
problematic by the authors' labels). Each tool as published is compared with CiteProof
`OP-review` on the same references. **b** = references CiteProof classifies correctly (flagged
iff problematic) and the tool does not, **c** = the reverse; exact two-sided McNemar on b and
c, Holm over the six tools. The flag-disagreement columns (CiteProof flags and the tool does
not, and the reverse) say nothing about who is right.

| Tool | TP | TN | FP | FN | Recall | FP rate | b | c | p exact | p Holm | flags: CiteProof only / tool only |
|---|---|---|---|---|---|---|---|---|---|---|---|
| CiteProof `OP-review` | 34 | 28 | 40 | 2 | 34/36 = 0.944444 | 40/68 = 0.588235 | | | | | |
| CiteProof `OP-problem` | 4 | 49 | 19 | 32 | 4/36 = 0.111111 | 19/68 = 0.279412 | | | | | |
| CiteProof `OP-integrity` | 1 | 67 | 1 | 35 | 1/36 = 0.027778 | 1/68 = 0.014706 | | | | | |
| CiteProof `OP-accuse` | 0 | 68 | 0 | 36 | 0/36 | 0/68 | | | | | |
| CheckIfExist | 31 | 34 | 34 | 5 | 31/36 = 0.861111 | 34/68 = 0.500000 | 12 | 15 | 0.701108 | 1.000000 | 18 / 9 |
| HalluCiteChecker | 18 | 48 | 20 | 18 | 18/36 = 0.500000 | 20/68 = 0.294118 | 17 | 21 | 0.627103 | 1.000000 | 37 / 1 |
| Hallucinator | 30 | 41 | 27 | 6 | 30/36 = 0.833333 | 27/68 = 0.397059 | 11 | 20 | 0.149613 | 0.748064 | 24 / 7 |
| HalRef | 27 | 18 | 50 | 9 | 27/36 = 0.750000 | 50/68 = 0.735294 | 24 | 7 | 0.003327 | 0.019961 | 14 / 17 |
| RefChecker | 34 | 34 | 34 | 2 | 34/36 = 0.944444 | 34/68 = 0.500000 | 17 | 23 | 0.429591 | 1.000000 | 23 / 17 |
| bibCheck | 15 | 51 | 17 | 21 | 15/36 = 0.416667 | 17/68 = 0.250000 | 21 | 25 | 0.658738 | 1.000000 | 44 / 2 |

On classification accuracy CiteProof `OP-review` differs significantly only from HalRef
(CiteProof right on 24 references where HalRef is wrong, the reverse on 7; p_Holm 0.019961).
The previous version of this table put the flag disagreement in b and c and so reported
differences from HalluCiteChecker, bibCheck and Hallucinator that are not differences in
correctness. Per document, FAR on verified is 0/21, 0/10 and 0/37; 81/104 titles were
extracted with high confidence.

Caveats (printed in the report): the tools were run in June–July 2026 (bibCheck in November
2026) with unpinned versions; CiteProof runs against a frozen snapshot with its own as-of
date; with n = 68 verified references zero accusations give a one-sided 95% upper bound of
4.3%; the set is a sanity gate, not a rate target. In addition: **OpenAlex answered 1 of 76
queries on the `X` partitions**, so CiteProof ran on `X` with essentially one relevant search
registry; `OP-review` flags anything that is not cleanly verified, so its FP rate includes
every `UNRESOLVED` and `NOT_CHECKED` reference.

### 13.18 False accusations and unsafe verdicts

There are no false accusations in any split. The report lists all 157 unsafe verdicts (89 on
the test split). 144 are `VERIFIED`/`VERIFIED_WITH_CORRECTIONS` verdicts; they carry the
linked work (`link`) and the best candidate but no signal or evidence id, because a verified
result raises no signal. The 13 `HYBRID_SUSPECTED` and `ID_POINTS_ELSEWHERE` entries carry
their signals and evidence ids. The verified ones are dominated by `wrong_doi` and
`identifier_conflict` items on the IEEEtran tracks, verified on title and authors because the
style dropped the DOI (limitation 4). Before the 13.3 adjudication some of them were
`genuine_unindexed` books correctly linked to their Crossref record.

### 13.19 Known limitations (open, awaiting a maintainer decision)

1. **No accusation was produced** on the v1 recording, so FAR, T1–T3, T25 and T28 are not
   informative and T7 cannot pass on it (13.6). The dev and validation re-recording of 13.21
   (snapshots-v1.1, OpenAlex with an API key and paced, 0 unavailable OpenAlex answers) does
   produce accusations: `LIKELY_FABRICATED` 79/79 and 45/45 correct, recall at design 79/88
   and 45/48. The test split has not been re-recorded; its readout stays uninformative until
   the v2 held-out set.
2. **Circularity.** Genuine gold fields come from the registries CiteProof queries (§2.15). The
   identity and correction tables separate the circular strata (DOI in the input; `REAL`)
   from the non-circular ones (13.5, 13.7).
3. **No human verification.** Gold is mechanical; the 20% double-check sheet
   (`corpus/review/genuine-double-check.csv`) is unfilled; no agreement figure exists. The
   only gold change is the post-hoc, circular registry probe of 13.3.
4. **Track-invariant gold for identifier errors.** IEEEtran drops the DOI, so 77/169
   identifier-error instances carry no DOI in the input; T8, FVR and the unsafe-verdict count
   are depressed by gold that the input cannot express. A track-aware gold class needs a
   maintainer decision.
5. **Identity scoring with DBLP/arXiv-only gold.** 147 links are undecidable by identifiers
   (13.5); gold enrichment with DOIs would resolve them.
6. **Extraction misses (T13–T15)** on held-out test documents (13.9).
7. **Style and consistency gold omit organic findings** (`CP-STYLE-005` on single-hyphen
   `.bib` page ranges, a maintainer decision between rule and gold; `CP-CONS-003` unbraced proper
   nouns; really abbreviated venues for `CP-CONS-001`); `\nocite` cannot be seen in a PDF.
8. **Duplicates:** arXiv DataCite DOI versus publisher DOI is a definitional conflict between
   the gold (cannot-link) and CiteProof (same work); one transitivity trap migrated and
   linked (13.12). This also fails the smoke gate (S3).
9. **Runtime** misses T27 because of per-process index construction (13.14).
10. **Not measured:** CSL styles (T18, T19, A9), cross-machine reproducibility (T24), page
    accuracy (T21), key-migration byte preservation (T22), the A3 plugin pack, A6 (iv) and
    the ADR-019 level of A8.
11. **Split leakage between versions of one work.** The split is a function of the gold work
    id, but a preprint and its published version are different work ids: of the 88
    related-version pairs in the pools, 53 fall into different splits (test–dev 29,
    test–validation 17, validation–dev 7), and 89 groups of distinct works share a normalized
    title, 49 of them across test and dev/validation
    (`root-cause/split-leak.txt`, `title-collisions.txt`). Generator donor pools (`F-RECOMB`
    titles and authors, corruption substitutions) are drawn from all splits. The fix (the
    connected component of the relations graph plus a same-title rule as the split unit,
    donors from the item's split) changes the split salt and is a benchmark major version
    with a new recording. **Resolved in benchmark v2** (split v2, §2.3 and §2.16): the v2 test
    split is built with this split unit and per-split donors.
12. **Fabricated DOIs are structurally unlike real ones, and `W` is short.** The fake-DOI
    templates replace every letter and digit of a genuine suffix, including literal parts: 65
    of 86 non-placeholder fake DOIs start their suffix with a token that never occurs under
    that prefix among genuine DOIs, and all 10 Elsevier fakes have an impossible year segment
    (`root-cause/fake-doi.txt`). A detector that checks DOI patterns would score well on them
    without any registry; CiteProof does not check DOI patterns, but future `R_fab` numbers
    would overstate realistic performance. `W` has 63 DOI-mismatch items against the minimum
    of 100 (13.1). Both need a new corpus version (and recording). **Resolved in benchmark v2**
    (`fabricated@2.0`, §2.5 and §2.16): fake DOIs keep the structure of a genuine DOI of the
    venue, and the v2 test split has 120 DOI mismatches.
13. **Integrity flags on genuine books** (13.3): a weak venue or year agreement with a second
    record, or another record with the same title, raises `HYBRID_SUSPECTED` on real books.
14. **Corrections from related versions and DBLP short venue names** (13.7).
15. **`CP-CONS-001` treats capitalised official venue names** (`NeuroImage`, `IEEE AFRICON`)
    as abbreviations (13.11).
16. **Per-split evidence availability differs**, so dev/validation and test readouts are not
    directly comparable: OpenAlex answered 459/2,174 dev, 353/1,350 validation and 1,025/3,513
    test queries on the reference partitions, and on suite `D` 247/247 test against 73/216
    validation (`root-cause/openalex-availability.txt`).
17. **Scoring changed after the test results were seen** (13.1); the next version freezes the
    scorer at a recorded commit before its test replay. **Resolved for benchmark v2**: the
    scorer, targets, adjudications, v2 gold and CiteProof source were hashed into
    `snapshots-v2/scorer-freeze.json` before the v2 recording and replay (`citeproof-bench
    freeze`, 13.25).

### 13.20 Gold and scoring corrections (version 2 of the adjudication logs)

Claims that a gold label or a scoring rule is wrong were reviewed one by one on dev and
validation evidence only (case files, the printed `.bbl`/PDF text, recorded registry answers,
the source record). A claim was accepted only when that evidence shows the gold or the rule is
wrong, never because a number improves. The corpus gold is not edited: accepted claims are
post-hoc adjudication entries applied by scoring (`bench/data/adjudications/`, change log
`CHANGELOG.md`, which lists every accepted and rejected claim with its evidence).

Accepted:

- **Identifier errors the style does not print** (`identifier-visibility@1`, 166 track
  instances of 63 references; extended to broken DOIs as `identifier-visibility@2` in log
  version 2.1, see 13.22): IEEEtran drops `doi` and `eprint`, plainnat drops `eprint` and,
  for some entry types, `doi`. On the bbl and pdf tracks the checked reference does not carry
  the error, so the instance is `genuine_clean` with the same gold work. This resolves
  limitation 4 of 13.19 for scoring. The `.bib` track is unchanged.
- **`ID_POINTS_ELSEWHERE` on an `H-TA/VI` hybrid whose donor DOI is printed** is a true
  statement (`ipe-donor-identifier@1`).
- **Registry evidence** (`registry-evidence-review@1`): the HTML entity `&amp;` in two zhao
  gold titles; `aschheim1982ff3y` is indexed (Crossref book record, so `genuine_clean`); the
  `gather2017glg4` gold title lacks the book's subtitle. The claim that the aschheim registry
  subtitle has typing errors was not established and was rejected.
- **Corporate authors in braces** are one literal name in scoring (`score/common.py`).
- **Issue gold**: S-DASH changes the printed `.bbl`, not the `.bib`, so the expected rule is
  `CP-STYLE-001` (24 rows). `\nocite` entries are printed, so "never cited" is true in a PDF
  and the control applies to `.tex` only (16 rows). One `K-VENUE-MIX` row on K-dev-015 has no
  planted abbreviation (removed). PDF duplicate groups are mapped to gold keys (scorer).
  Organic findings verified one by one were added: `CP-CONS-003` unbraced proper nouns (60),
  `CP-COV-002` on `\nocite` entries in the PDF (16), `CP-DUP-003` cited non-canonical duplicate keys (5) and
  `CP-CONS-001` really abbreviated venues (3).
- **Extraction gold**: DOIs as printed (10), JATS editors after "In ... (eds.)" were not authors
  and the Glossa journal prefix (75, mechanical), `Family, Given` literals and generational
  suffixes (scorer), four source records with names run together are unscored, and four
  values checked against the PDF text.

Rejected: a DOI crosswalk for DBLP/arXiv-only gold (no label is wrong; the links stay
undecidable), `CP-STYLE-001` on S-ORDER swapped entries (the swapped entries are printed
exactly as rendered, so the issue is false), counting the DOI removal on hybrids as a correct
correction (out of the correction scope), the MaskGAN title underscore and the "e-mails"
hyphen (both are true extraction errors).

Noted, not adjudicated: in D-dev-006 CiteProof groups `sundar2016vdtt` and `sundar2016dhnl`
(identical entries except that one has the DOI). The group is true; the gold lacks it, and
pair precision does not count extra groups.

### 13.21 Hardening, part 1: dev and validation re-recording and re-score

**Recording (snapshots-v1.1, dev and validation only, 176 partitions).** Incremental:
the recording cache was seeded with every reusable v1 answer (the earliest per request
fingerprint; only answers the live cache itself keeps, so never 429, 5xx, transport errors or
anti-bot pages), then `record --live` ran with the current code. 3,171 distinct requests were
answered from v1 and 899 were sent live (OpenAlex 842, Crossref 28, doi.org/ra 20, DataCite 5,
DBLP 4). OpenAlex used an API key and the paced budget: 3,675 found, 713 not_found,
0 unavailable (v1: most OpenAlex searches were unavailable). Crossref answered 8 requests with
an unexpected response. snapshots-v1 is kept. A search of the repository, the deposit and every
unzipped bundle found no credential.

**Replay.** `release` reproduces 338 of 352 recorded result hashes. The 14 others contain a
key-migration plan, which embeds the configuration hash, and the configuration hash records
whether a contact address and an API key were configured (their presence, not their values).
With both present the 14 hashes reproduce exactly. The strict replay of all 176 partitions
(no credentials) ran with 0 failures.

**Dev / validation, default configuration, strict** (`score-devval.json`; adjudication log
version 2):

| Metric | dev | validation |
|---|---|---|
| FAR (per instance) | 0/2250 | 0/1495 |
| `LIKELY_FABRICATED` precision | 79/79 | 45/45 |
| fabricated recall at design | 79/88 | 45/48 |
| FIER (instances) | 28/2152 | 6/1427 |
| `HYBRID_SUSPECTED` precision | 99/127 | 60/66 |
| `ID_POINTS_ELSEWHERE` precision | 46/46 | 43/43 |
| unsafe verdicts | 12/2845 | 4/1780 |
| identity precision, decidable (all identity suites) | 1518/1529 | 1084/1097 |
| correction precision (all identity suites, in scope) | 598/622 | 406/430 |
| harmful corrections | 0/673 | 1/470 |
| wrong-work substitutions, incorrect autofix | 0, 0 | 0, 0 |
| duplicate pair precision; cannot-link violations | 19/19; 0 | 40/40; 0 |
| style precision (S) | 51/53 | 57/58 |
| consistency, tex (K) | 80/80 | 42/42 |
| consistency, pdf (K) | 18/18 | 12/14 |
| C-SYN | 28/28 | 26/26 |

Extraction on the 85 dev and validation documents, silent errors at exact/high confidence with
the adjudicated gold: blind 14/14,186, assisted 13/14,144 (68 and 66 with the raw gold).

**Remaining precision errors (dev + validation).** These are what CiteProof still states
wrongly, counted from the outputs above:

- Accusations: 34 false `HYBRID_SUSPECTED` (`hybrid.authors_disjoint_on_exact_title` and
  related signals on real works: `fabrega2008ut44`, `aad2013pr5o`, `khan1992aw55`,
  `eogelfriet2015gzko`, and unindexed classics such as `bowlby1969qopa`).
- Links: 24 wrong decidable links plus 5 unsafe `VERIFIED`/`VERIFIED_WITH_CORRECTIONS` on
  hybrids or broken DOIs (`kwon2024hox3`, `balkanski2025cjj7`, `langers2008grw7`). Examples:
  `choi2023ofin` linked to the arXiv preprint when the gold work is the NeurIPS paper,
  `pyrgelis2016dusr` the reverse, and unindexed books linked to an OpenAlex record.
- Corrections: 48 wrong field differences inside the scored correction scope, and 157 outside
  it. 132 of the latter are DOI additions on bbl/pdf tracks whose DOI is not an identifier of
  the cited work: the published version's DOI is proposed for an entry that cites the preprint
  (for example `dai2020weaf`, an arXiv 2020 `@misc`, gets the RSS 2021 DOI). This breaks the
  rule that a correction never imports a field from another version, and it is the largest
  open precision error.
- Rules: 3 false `CP-STYLE-001` on S-ORDER swapped entries (`monfared2020e5qr`,
  `peschel2020tnot`, `wang2017ymky`).
- Extraction: 14 silent errors (for example arxiv-1810.04805 #18 and #43, titles cut at a colon
  in gen-R-validation-004 and 009, the merged glossa-25426 #7).

**Smoke gate** (`run --smoke`, 5 hash seeds, round trip, online check, on snapshots-v1.1):
exit 1. S1, S3 (cannot-link 0) and S4 pass. S2 misses with 3 unsafe verdicts
(`fabrega2008ut44` on bib and pdf-ieeetran, `HYBRID_SUSPECTED` on a real work; `kwon2024hox3`
on pdf-ieeetran, a hybrid `VERIFIED_WITH_CORRECTIONS`). S5 is 17/20: D-dev-005, D-dev-006 and
R-dev-001 replay identically under every seed and the round trip, but their recorded online
hash was made with credentials configured (see Replay above).

### 13.22 Hardening, part 2 (reconciliation): dev and validation re-score

The matching and verdict changes of the second part of the matching and verdict hardening
and adjudication log version 2.1 (`identifier-visibility@2`: 42 more track instances, broken
DOIs that the style does not print; `bench/data/adjudications/CHANGELOG.md`). No new request
was needed: the strict replay of all 176 dev and validation partitions from snapshots-v1.1
ran with 0 failures, so nothing was recorded.

**Dev / validation, default configuration, strict** (adjudication log version 2.1):

| Metric | dev | validation |
|---|---|---|
| FAR (per instance) | 0/2250 | 0/1495 |
| `LIKELY_FABRICATED` precision | 79/79 | 45/45 |
| fabricated recall at design | 79/88 | 45/48 |
| FIER (instances) | 0/2170 | 0/1431 |
| `HYBRID_SUSPECTED` precision | 80/80 | 50/50 |
| `HYBRID_SUSPECTED` recall | 80/165 | 50/85 |
| `ID_POINTS_ELSEWHERE` precision | 46/46 | 43/43 |
| unsafe verdicts | 4/2845 | 3/1780 |
| identity precision, decidable (all identity suites) | 1471/1482 | 1061/1067 |
| correction precision (all identity suites, in scope) | 620/624 | 402/420 |
| harmful corrections | 0/655 | 1/455 |
| duplicate pair precision; cannot-link violations | 19/19; 0 | 40/40; 0 |
| style precision (S) | 51/53 | 57/58 |

The part-1 run scored with log version 2.1 gives, for comparison: `HYBRID_SUSPECTED` 99/127
and 60/66, unsafe 12 and 3, identity decidable 1518/1529 and 1084/1097, correction precision
598/622 and 406/430. Wrong field differences of all kinds fell from 205 to 82, and DOI
additions that do not name the cited work from 132 to 8. Correct links fell by 70 (47 dev, 23
validation): references that name no version and match both the preprint and the published
version are now `AMBIGUOUS`. Extraction code is unchanged since 13.21.

**Remaining precision errors (dev + validation).** 7 unsafe verdicts, all `genuine_unindexed`
books linked to an OpenAlex record (`holmberganders20166vvb`, `speedy2007ovo3`,
`krifkamanfredturnerk1999vpc4`, `okeefe2002g7zs`); 17 wrong decidable links (the same books,
`bowlby1973p2ec`, `cinqueguglielmobelle2004gd32`, `akomfrah2010fyca`, `marshall1999wc2d`, and
`pyrgelis2016lhqk` linked to the preprint); 22 wrong field differences in scope and 60 outside
it (for example `bowlby1973p2ec` given the registry typo "anxiety snd anger", `zhang2010ie7v`
pages "3", journal names from aggregator venue records such as "Czech digital mathematics
library", and the `ID_POINTS_ELSEWHERE` DOI removals on hybrids); 3 false `CP-STYLE-001`.

**Smoke gate** (`run --smoke`, 5 hash seeds, round trip, online check, snapshots-v1.1): S1,
S2 (no unsafe verdict), S3 and S4 pass. S5 is 2/20: the hash-seed and round-trip legs are equal
on all 20 partitions, but the reference and online hashes recorded in snapshots-v1.1 were
computed by the part-1 code, and the intended verdict changes above change the result hash of
18 partitions. S5 passes again only with a recording made by the current code.


### 13.23 Hardening, part 2: gold and scoring corrections (version 3) and dev/validation re-score

#### Gold and scoring corrections

Every claim raised by the part-2 diagnosis was checked item by item against the recorded
registry answers, the case files or the PDF text layer, on dev and validation evidence only.
The full table, with the evidence of each row, is version 3 of
`bench/data/adjudications/CHANGELOG.md`; the rows are in `registry-evidence-review.jsonl`
(`registry-evidence-review@2`) and `extraction/extraction-gold-review.jsonl`
(`extraction-gold-review@2`). `bench/tests/score/test_gold_corrections_v3.py` re-checks the
rows that can be checked from the repository (the IEEEtran `\bibitem` of `anon2008el3t` prints
neither the chapter DOI nor the ISBN; every changed extraction value is the printed one).

Accepted:

- Reference gold: `holmberganders20166vvb`, `speedy2007ovo3` and `okeefe2002g7zs` are not
  unindexed (a Crossref or OpenAlex record of the same book, same author and year, is in the
  recorded answers); `kihlstrom2000ejaf`'s gold work is the chapter, whose authors are four
  (E. Eich is an editor of the book); `anon2008el3t` on the IEEEtran tracks names the book, not
  its Introduction chapter (the chapter DOI is not printed).
- Scoring: LaTeX text macros (`{\textendash}`, `{\textquoteright}`) were mis-decoded as letter
  accents, so correct BibTeX-form values never matched (4 items); removing a DOI that names
  another work is counted as correct by correction precision but never as a recall hit (10
  items); identical printed duplicates are mapped record by record (K-validation-003.pdf); a
  citation reported without a target is an abstention, not a false E5 link (29 instances); the
  extraction gold builder kept a NUL byte at the end of some link destinations (3 hyperlinked
  citations of arxiv-2011.04896 were missing from the gold).
- Extraction gold: 4 field values changed to the printed value (a quoted title, a title with
  the year appended, a page range with a volume note, a PLOS volume) and 6 entry texts whose
  generator gold split an accented word.

Rejected or not adjudicated: `krifkamanfredturnerk1999vpc4` (the source cites a chapter that
starts on page 257; the OpenAlex record is the volume), `pyrgelis2016lhqk` (the link is to the
preprint the planted identifier names, not to the gold work), `aschheim1982ff3y` (the registry
title is wrong, the gold is right), the generator citation claims (the `\cite` counts in
`main.tex` equal the gold), and, not checked instance by instance in this round, the strict
anchor tolerance for 8 entries and the JATS citation-gold gaps of glossa-27783 and
glossa-25426. No claim was accepted because it improves a number; the E5 change raises E5
precision and is stated here with that effect.

#### Recording (snapshots-v1.2, dev and validation, 176 partitions)

Incremental, seeded from snapshots-v1.1 (`record --seed-from`): of 4,012 distinct requests the
current code issues, 4,010 were answered from v1.1 and 2 were sent live (doi.org/ra). 60 v1.1
requests are no longer issued. OpenAlex: 3,707 found, 718 not_found, 0 unavailable. No
credential appears in any bundle, the deposit or the repository (byte search after
recording). `release` reproduces 338 of 352 recorded hashes; the 14 others are the
key-migration partitions whose configuration hash records credential presence (open, as in
13.21). snapshots-v1 and snapshots-v1.1 are kept; method and counts are in
`snapshots-v1.2/NOTE.md`.

#### Dev / validation, default configuration, strict (adjudication log version 3)

Strict replay of all 176 partitions from snapshots-v1.2: 0 failures.

| Metric | dev | validation |
|---|---|---|
| FAR (per instance) | 0/2250 | 0/1495 |
| `LIKELY_FABRICATED` precision | 81/81 | 45/45 |
| fabricated recall at design | 81/90 | 45/48 |
| FIER (instances) | 0/2170 | 0/1431 |
| `HYBRID_SUSPECTED` precision; recall | 82/82; 82/165 | 51/51; 51/85 |
| `ID_POINTS_ELSEWHERE` precision | 46/46 | 43/43 |
| unsafe verdicts | 0/2845 | 2/1780 |
| identity precision, decidable | 1496/1496 | 1062/1067 |
| identity recall, decidable | 1496/2140 | 1062/1419 |
| correction precision (in scope) | 611/611 | 411/411 |
| correction recall, all | 452/810 | 300/461 |
| harmful corrections (genuine) | 1/1332 | 0/865 |
| wrong-work substitutions, incorrect autofix | 0, 0 | 0, 0 |
| duplicate pair precision; cannot-link violations | 19/19; 0 | 40/40; 0 |
| style precision (S) | 51/51 | 57/57 |
| consistency issue precision, tex / pdf (K) | 80/80 / 17/17 | 42/42 / 12/12 |
| C-SYN issue precision | 28/28 | 26/26 |

Extraction, the 85 dev and validation documents re-extracted with the current code, adjudicated
gold: silent errors at exact/high confidence blind 0/14,864, assisted 1/14,827; E5 citations
blind TP 2,091, FP 36, FN 297, unresolved 30; assisted TP 880, FP 18, FN 240, unresolved 24.

**Remaining precision errors (dev + validation): 61.**

| Area | Errors | Items |
|---|---:|---|
| Accusations (fabrication, hybrid, identifier) | 0 | - |
| Links and corrections | 6 | `krifkamanfredturnerk1999vpc4` `VERIFIED` on the volume while the source cites a chapter (R-validation-001 bbl-ieeetran, pdf-ieeetran); `pyrgelis2016lhqk` linked to the preprint (R-validation-002 bib, bbl-plainnat, pdf-plainnat; the `METADATA_MISMATCH` itself is true); `aschheim1982ff3y` title change copying the registry typo "German" (R-dev-007.bib) |
| Rules | 0 | - |
| Extraction | 55 | 1 silent title error (assisted, arxiv-1903.10686 #26: series "Monographs in Geometry and Topology, II" kept in the title at high confidence); 36 blind and 18 assisted E5 false citation links (gen-K documents 7 each, glossa-27783 8 and glossa-25426 3 each, arxiv-1903.10686 7 and arxiv-2102.07263 6 blind, arxiv-2101.07428 4 and arxiv-1311.2524 1 blind). 28 of the blind ones rest on gold claims not adjudicated in this round (strict anchors, JATS and page-1 citation gaps) |
| Runtime | 0 | - |

8 blind entries (arxiv-1903.10686 #7, #13, #25; arxiv-2102.07263 #6, #8, #9, #52, #53) stay
unaligned under the strict matcher without a reason (not counted above; the claim that they are
anchor artefacts is not adjudicated).

**Smoke gate** (`run --smoke`, 5 hash seeds, round trip, online check, snapshots-v1.2):
S1, S2, S3 and S4 pass; S5 is 17/20 (hash seeds and round trip equal on all 20; D-dev-005,
D-dev-006 and R-dev-001 differ from their recorded online hash because the key-migration plan
embeds a configuration hash that records credential presence). Exit 1.

Outputs (kept with the benchmark records outside the repository): `run-devval/`, `score-devval.json`,
`precision-devval.json`, `extraction/`, `smoke-run/`, `report-smoke/`, `gate-smoke.txt`.

### 13.24 Hardening, part 3: gold and scoring corrections (version 4) and dev/validation re-score

#### Gold and scoring corrections

Every claim raised by the part-3 diagnosis was checked item by item against the case files,
the recorded registry answers, the JATS source and the PDF text layer, on dev and validation
evidence only. The full table is version 4 of `bench/data/adjudications/CHANGELOG.md`;
`bench/tests/score/test_gold_corrections_v4.py` re-checks the rows.

Accepted:

- Procedures: `identifier-visibility` and `unindexed-registry-probe` wrote the acceptable
  verdicts without the preferred one (every corpus gold row includes it), so a `VERIFIED` on a
  reclassified track counted as not acceptable (for example `yasui2016jf5p`, `ishida2015qekq`
  on the plainnat tracks, which do not print the planted eprint). Fixed as
  `identifier-visibility@3` (208 rows) and `unindexed-registry-probe@2` (17 rows), plus the
  hand-entered `aschheim1982ff3y` row; no other field changed. This affects only the
  acceptable-verdict rate.
- Reference gold: `comber2018h2ld` (R-dev-012) is `genuine_correctable`: its only REAL title
  difference is a deleted hyphen ("waste-water"), which the benchmark's own `T-PUNCT`
  corruption labels correctable.
- Extraction gold: 12 narrative author-year citations that the generator prints before the
  `\citep` of the same entry (`generator-narrative-citation@1`, mechanical over every generated
  K document); a JATS citation without `xref` (glossa-25426, Fukui 1995); three abstract
  citations without a link and one merged link (arxiv-2101.07428).
- Scoring: for E5 only, an entry that the strict anchor alignment leaves unmapped is mapped by
  the lenient text alignment when its gold entry is free (`e5-lenient-fallback@1`); an entry
  without a text match stays unmapped, so no false link can become a true one.

Rejected or not adjudicated: `gotze2015sgn5` (the gold asks for the diacritic correction;
`VERIFIED` is a recall miss, not a precision error), the glossa-25426 Miyagawa claim (the gold
text is the printed compound; CiteProof dropped the line-end hyphen), arxiv-1311.2524 `[30]`
and three arxiv-1903.10686 citations (no evidence that they name the gold entry), and again
`krifkamanfredturnerk1999vpc4`, `pyrgelis2016lhqk` and `aschheim1982ff3y`. The kihlstrom claim
needs no decision: the verdict is now `UNVERIFIED`. No claim was accepted because it improves
a number; the E5 changes raise E5 precision and are stated here with that effect.

#### Code changes in this step

Two wrong statements appeared in the re-score and were fixed (the fifth part of the matching
and verdict hardening): an undated Crossref deposit confirmed the 2016 edition for a reference
to the 2007 chapter (`dawson2007mnbe`; `resolve.cluster_year@1`), and a DOI cut at a line break
gave a false `ID_POINTS_ELSEWHERE` (`alhawari2011xby5`; `signal.reading_confirmed@1`).

#### Recording (snapshots-v1.3, dev and validation, 176 partitions)

Incremental, seeded from snapshots-v1.2 (`record --seed-from`): of 4,019 distinct requests the
current code issues, 3,996 were answered from v1.2 and 23 were sent live (DataCite 13, DBLP 10).
16 v1.2 requests are no longer issued. Every recorded exchange is HTTP 200. The 14 partitions
with a key-migration plan were recorded again with no credential configured, entirely from the
recording cache (their request sets are identical to the credentialed recording), which closes
the open finding of 13.21: `release` now reproduces 352 of 352 recorded hashes. No credential
appears in any bundle, the deposit or the repository. Method and counts:
`snapshots-v1.3/NOTE.md`.

#### Dev / validation, default configuration, strict (adjudication log version 4)

Strict replay of all 176 partitions from snapshots-v1.3: 0 failures.

| Metric | dev | validation |
|---|---|---|
| FAR (per instance) | 0/2250 | 0/1495 |
| `LIKELY_FABRICATED` precision | 81/81 | 44/44 |
| fabricated recall at design | 81/90 | 44/48 |
| FIER (instances) | 0/2170 | 0/1431 |
| `HYBRID_SUSPECTED` precision; recall | 82/82; 82/165 | 51/51; 51/85 |
| `ID_POINTS_ELSEWHERE` precision | 46/46 | 43/43 |
| unsafe verdicts | 0/2845 | 2/1780 |
| acceptable verdicts | 2494/2845 | 1564/1780 |
| identity precision, decidable | 1499/1499 | 1063/1068 |
| identity recall, decidable | 1499/2143 | 1063/1419 |
| correction precision (in scope) | 607/607 | 410/410 |
| correction recall, all | 453/810 | 300/461 |
| harmful corrections (genuine) | 1/1289 | 0/843 |
| wrong-work substitutions, incorrect autofix | 0, 0 | 0, 0 |
| duplicate pair precision; cannot-link violations | 19/19; 0 | 40/40; 0 |
| style precision (S) | 51/51 | 57/57 |
| consistency issue precision, tex / pdf (K) | 80/80 / 17/17 | 42/42 / 12/12 |
| C-SYN issue precision | 28/28 | 26/26 |

Against 13.23 (whose acceptable-verdict counts used log version 3): acceptable verdicts rise
by 42 (dev) and 36 (validation), partly from the code changes and partly from the corrected
procedures above. One fabricated reference is no longer detected (`lu2014envl`,
R-validation-003 bbl-plainnat): the part-3 extraction no longer reads "Physica D: Nonlinear
Phenomena, pages 47--60" as a journal, so the work kind is unknown, `search.no_candidate` is not
emitted and the verdict is `UNVERIFIED` (a recall loss; precision unchanged). Four references
moved to a verdict the gold does not accept, all abstentions or the rejected diacritic claim:
`holmberganders20166vvb`, `fanselow2008yprk`, `knight2016qh5o` to `NOT_CHECKED`, and
`gotze2015sgn5` to `VERIFIED`. The full per-item list is kept with the
benchmark records (101 changes, none to an unsafe verdict).

Extraction, the 85 dev and validation documents re-extracted with the current code, version 4
gold: silent errors at exact/high confidence blind 0/14,879, assisted 0/14,841; E5 citations
blind TP 2,114, FP 6, FN 286, unresolved 30; assisted TP 889, FP 2, FN 239, unresolved 24.

**Remaining precision errors (dev + validation): 15.**

| Area | Errors | Items |
|---|---:|---|
| Accusations (fabrication, hybrid, identifier) | 0 | - |
| Links and corrections | 7 | `krifkamanfredturnerk1999vpc4` `VERIFIED` on the volume while the source cites a chapter (R-validation-001 bbl-ieeetran, pdf-ieeetran); `pyrgelis2016lhqk` linked to the preprint (R-validation-002 bib, bbl-plainnat, pdf-plainnat); `aschheim1982ff3y` `METADATA_MISMATCH` and the title change copying the registry typo "German" (R-dev-007.bib) |
| Rules | 0 | - |
| Extraction | 8 | E5 false citation links: glossa-25426 Miyagawa 2010 (2 blind, 2 assisted; the entry is LOW `dehyphenation_ambiguous` and unaligned), arxiv-1311.2524 `[30]` page 13 (1 blind; LOW entry), arxiv-1903.10686 (3 blind; entries without a text match) |
| Runtime | 0 | - |

**Smoke gate** (`run --smoke`, 5 hash seeds, round trip, online check, snapshots-v1.3):
S1 to S5 pass (S5 20/20). Exit 0.

Outputs (kept with the benchmark records outside the repository): `run-devval/`, `score-devval.json`,
`precision-devval.json`, `extraction/`, `smoke-run/`, `report-smoke/`, `gate-smoke.txt`.

### 13.25 Precision hardening

The aim of this work was that every statement CiteProof makes is right: every
accusation, every certified link (the cited work and version, nothing else), every proposed
correction, every rule finding and every extracted field reported as exact or high confidence.
The design rule applied throughout: when evidence is not certain, abstain (a weaker verdict, no
correction, lower confidence, with a reason) rather than flag, link or correct. Recall was
allowed to drop where that is the price; it was not bought back by changing gold, scoring or
targets, except for gold and scoring errors shown item by item (13.20, 13.23, 13.24).

#### What changed

Every code change has a regression test; the contracts are in VERIFICATION_PROTOCOL.md and
RULE_SPECIFICATION.md, and the changed interfaces in ARCHITECTURE.md section 27 (rows
`C-H-*`). In short:

- **Accusations.** `search.no_candidate` is not a strong signal for a title with math or markup
  residue; a spent OpenAlex search budget no longer blocks free DOI lookups (searches are held
  back as `budget_exhausted` before they are sent, the refusal is never retried, the spent
  budget is kept per UTC day); an unavailable registry is never not found. The reachability rule
  itself was not changed: it already names no registry, but relevance table 1.0.0 lists two
  relevant registries for every work kind that can reach `LIKELY_FABRICATED`, so both must
  answer. `LIKELY_FABRICATED` fired
  again on dev and validation because the re-recordings had OpenAlex answers: snapshots-v1.1 to
  v1.4 and v2 were recorded **with an OpenAlex API key** and a Crossref contact address (no
  value is stored in any bundle; `snapshots-v1.3/NOTE.md`, `snapshots-v2/NOTE.md`);
  snapshots-v1 was recorded keyless; snapshots-v1.5 was recorded without credentials,
  incrementally from v1.3, so its OpenAlex answers are those of the keyed v1.3 recording. Every
  fabrication recall below (81/90, 44/48, 108/113) therefore depends on a keyed OpenAlex; the
  keyless measurement is in 13.26.
  `HYBRID_SUSPECTED` needs two distinct works; a disagreeing copy of a DOI record in one
  registry no longer gives `ID_POINTS_ELSEWHERE` when another registry agrees; a DOI cut at a
  line break no longer resolves to the journal's own DOI.
- **Links.** One version per link: a reference that names no version and matches preprint and
  published version equally is `AMBIGUOUS`; a preprint identifier with a published venue is
  `METADATA_MISMATCH` without corrections from the preprint; errata, book series, repository
  copies, values only an aggregator holds and undated deposits of other editions abstain.
  (Correction: this list said that aggregator-only evidence and OpenAlex works that merge
  versions abstain. In the run behind the "after" column they did not: `choi2024vly5` and
  `denert1980x2cs` were `VERIFIED` from an OpenAlex record alone, one of them a work merging the
  arXiv preprint and the ICML paper, and they counted as right only because their link is
  undecidable. Rule `verdict.merged_versions@1` was added afterwards, 13.26.)
- **Corrections.** No correction from another work or version, from a DBLP short venue name,
  from an extraction artefact of a rendered input (an inferred entry type included), or that
  only changes formatting.
- **Rules.** `CP-STYLE-005` no longer reports `.bib` single-hyphen ranges that the style
  repairs; `CP-CONS-001` only for real abbreviations; no prevailing form on a tie; Unicode
  dashes; `CP-CONS-008` needs a shared co-author; no `CP-COV-002` for unlabelled PDF lists; no
  duplicate group across different identifiers; no finding from an uncertain record or a
  positional label.
- **Extraction.** Author lists, containers, locators, nested quotes, DOIs across line breaks,
  dehyphenation and entry boundaries; fields that are not certain are no longer reported as
  exact or high confidence; numeric citations are not resolved by position alone.
- **Benchmark (no CiteProof change).** Benchmark v2 (2.16): a fresh held-out test split from new source items, split v2, realistic fake
  DOIs, 120 DOI mismatches, statement precision metrics (6.5) and a scorer frozen before the
  held-out replay.

#### Dev and validation: before and after

Both columns are scored with the same scorer (the frozen one below) and the same gold
(adjudication log version 4). *Before*: the code before hardening replayed from snapshots-v1,
in which OpenAlex answered few searches; *after*: the final code
replayed from snapshots-v1.3 (13.24). The evidence therefore differs as well as the code: the
before column has almost no OpenAlex evidence, which is why it has no accusation of
fabrication at all. Statement precision is defined in 6.5 (a verdict is right when the gold
accepts it and, if it carries a link that identifiers can decide, the link is the gold work
itself); 95% Clopper-Pearson intervals in the dev and validation tables (`table-devval-*.md`). **A link that
identifiers cannot decide counts as right** (`statement_link_undecidable`; mostly OpenAlex-only
links against DBLP-only gold). The rows "links undecidable" and "lower bound" below give how
many there are and the precision when each of them is counted as wrong. Hardening raised the
number of such links (VERIFIED 1 and 3 before, 65 and 70 after), so part of the precision gain
of `VERIFIED` is links that moved into this unscored category.

| Statement | dev before | dev after | validation before | validation after |
|---|---|---|---|---|
| any accusation: precision | 145/171 | 214/214 | 86/99 | 140/140 |
| `LIKELY_FABRICATED`: precision; recall | 0/0; 0/160 | 81/81; 81/160 | 0/0; 0/90 | 44/44; 44/90 |
| `HYBRID_SUSPECTED`: precision; recall | 94/117; 94/165 | 82/82; 82/165 | 42/51; 42/85 | 51/51; 51/85 |
| `ID_POINTS_ELSEWHERE`: precision; recall | 46/49; 21/23 | 46/46; 21/23 | 42/46; 36/36 | 43/43; 34/36 |
| `IDENTIFIER_CONFLICT`: precision; recall | 5/5; 5/5 | 5/5; 5/5 | 2/2; 2/2 | 2/2; 2/2 |
| `METADATA_MISMATCH`: precision; recall | 188/379; 181/317 | 193/194; 191/317 | 101/275; 98/164 | 88/91; 91/164 |
| `VERIFIED`: precision; recall | 439/467; 441/1435 | 627/659; 627/1435 | 330/356; 330/968 | 482/518; 482/968 |
| `VERIFIED_WITH_CORRECTIONS`: precision; recall | 836/868; 220/340 | 755/758; 228/340 | 531/549; 167/260 | 514/524; 173/260 |
| links undecidable: `METADATA_MISMATCH`; `VERIFIED`; `VERIFIED_WITH_CORRECTIONS` | 1; 1; 84 | 5; 65; 72 | 0; 3; 20 | 0; 70; 26 |
| lower bound (undecidable counted wrong): `METADATA_MISMATCH`; `VERIFIED`; `VERIFIED_WITH_CORRECTIONS` | 187/379; 438/467; 752/868 | 188/194; 562/659; 683/758 | 101/275; 327/356; 511/549 | 88/91; 412/518; 488/524 |
| FAR per reference | 0/450 | 0/450 | 0/299 | 0/299 |
| FIER per reference | 11/445 | 0/445 | 6/295 | 0/295 |
| unsafe verdicts | 3/2845 | 0/2845 | 5/1780 | 2/1780 |
| fabricated recall at design | 0/89 | 81/90 | 0/49 | 44/48 |
| correction precision (in scope) | 669/727 | 607/607 | 497/521 | 410/410 |
| harmful corrections | 24/753 | 0/632 | 12/561 | 0/430 |
| wrong-work substitutions | 2 | 0 | 3 | 0 |
| correction recall, all | 452/778 | 453/810 | 321/446 | 300/461 |
| identity precision, strict (G ∪ C, all links) | 1443/1580 | 1356/1498 | 1049/1100 | 970/1068 |
| identity recall, strict (G ∪ C) | 1443/1955 | 1356/1955 | 1049/1310 | 970/1310 |
| style precision (S) | 51/139 | 51/51 | 56/137 | 57/57 |
| consistency precision, tex / pdf (K) | 79/84 / 22/24 | 80/80 / 17/17 | 39/41 / 15/20 | 42/42 / 12/12 |
| consistency recall, tex / pdf (K) | 69/72 / 19/37 | 70/72 / 15/37 | 35/39 / 13/19 | 39/39 / 9/19 |
| syntax precision (C-SYN) | 28/28 | 28/28 | 26/26 | 26/26 |
| duplicate pair precision; cannot-link violations | 19/20; 1 | 19/19; 0 | 40/41; 1 | 40/40; 0 |

(Correction-recall denominators differ between columns because the scorer counts expected
corrections on the references that received a link.)

**Wrong statements left on dev and validation (after).** Listed from the outcome rows by
a script (`wrong-devval.jsonl`), 85 reference-track statements:

- `VERIFIED` on a reference with a planted cosmetic or organic difference that CiteProof does
  not report (65: venue abbreviation 13, title case 10, author initials 9, DOI format 8,
  proceedings venue form 6, et al. 6, organic `REAL` 4, punctuation 4, diacritics 3,
  `K-MISC` 2). The link is the right work in every case identifiers can decide (135 `VERIFIED`
  links could not be decided, see the lower bound above); the statement "nothing to correct"
  is what is wrong. Earlier adjudication treated the same pattern
  (`gotze2015sgn5`) as a recall miss; the statement metric counts it against precision.
- `VERIFIED_WITH_CORRECTIONS` on `genuine_identity_error` gold (13: `leu2005sbcc`,
  `brauer2001xclz`, `woodjim2014hcnk`, `liu20063xq5`, `grupen1995itcw`): the link is the gold
  work, and the gold class does not accept a certified link because the entry also carries an
  organic author, year or page difference or a type conflict. Not adjudicated.
- Wrong links or versions (7, the items of 13.24): `krifkamanfredturnerk1999vpc4` `VERIFIED` on
  the volume (2), `pyrgelis2016lhqk` `METADATA_MISMATCH` linked to the preprint (3),
  `grady2022azii` `VERIFIED` to a record carrying both the arXiv and the IROS identifiers (1),
  `aschheim1982ff3y` `METADATA_MISMATCH` (1).

No accusation, correction (in scope), style, consistency, syntax or duplicate statement is
wrong on dev or validation.

#### Recordings of this step

- **v1 test and `X`, incremental (snapshots-v1.4, seen before).** `record --seed-from
  snapshots-v1 --split test,external --as-of 2026-12-15`: of 4,164 distinct requests the final
  code issues on the 148 partitions, 4,099 were also issued in v1 and 65 are new (Crossref 22,
  doi.org/ra 21, OpenAlex 9, DBLP 7, DataCite 6); 571 v1 requests are no longer issued. v1
  answers were reused where reusable; requests unavailable in v1 were sent again, and the day's
  OpenAlex keyed budget ran out: OpenAlex found 2,834, not_found 370, unavailable 834 (all
  `budget_exhausted`, held back before sending, never retried). 9 key-migration partitions were
  re-recorded without credentials from the cache; `release` reproduces 148 of 148 recorded and
  published hashes (`snapshots-v1.4/NOTE.md`).
- **v2 held-out, in full (snapshots-v2).** All 167 partitions recorded live once with the final
  code; OpenAlex 0 unavailable, 663 searches (0.663 USD of the 1 USD keyed budget); 10
  key-migration partitions re-recorded without credentials from the cache; `release` reproduces
  334 of 334 hashes (`snapshots-v2/NOTE.md`, which also records the stopped first attempt).
- After each recording a byte search of the repository, the deposit and every unzipped bundle
  for the contact address and the API key found 0 occurrences.

#### Fresh held-out test split (benchmark v2), scored once

Corpus: 2.16 (1,112 references, 53 cases, 167 partitions, disjoint from v1 by DOI, DBLP key,
arXiv id and normalized title). Recording: `snapshots-v2/NOTE.md` (recorded once with the final
code; OpenAlex 0 unavailable answers; a first attempt that ran into an unreset OpenAlex budget
was stopped before anything was replayed or scored and is kept aside). Before the replay,
`citeproof-bench freeze --check snapshots-v2/scorer-freeze.json` reported the scorer, targets,
adjudication logs, v2 gold and CiteProof source unchanged (freeze record SHA-256
`f947bfd6…b824`, written 2026-12-16 before the recording). The strict replay of all 167
partitions had 0 failures; the score bundle (`score-v2test.json`, SHA-256 `dba9366f…db73e`) is
the **only** scoring with the frozen configuration.

**Disclosed second scoring.** The v2 gold carries no adjudication, while the dev, validation and
v1 test readouts apply the two declared mechanical procedures of 13.20 and 13.24
(`identifier-visibility@3`: an identifier error whose identifier the style does not print is
not an identifier error on that track; `unindexed-registry-probe@2`, which is circular: it reads
the Crossref answers CiteProof itself received, so every reference it reclassifies is one
CiteProof can find; its three v2 entries all have a record of the gold year, so the version-3
rule of 13.26 does not change them). After the first scoring
they were run on the v2 gold (`citeproof-bench adjudicate`, logs in
`snapshots-v2/adjudications-v2/`: 392 track instances of 159 identifier-error references and 3
of 51 `genuine_unindexed` references reclassified) and the same frozen scorer was run again
(`score-v2test-second.json`). No item-by-item adjudication, no scorer change and no CiteProof
change was made after the v2 results were seen; nothing was tuned on v2. The second scoring is
shown next to the first, not instead of it.

Precision of every statement type (numerator/denominator, 95% Clopper-Pearson interval; unit:
one reference on one input track; statement precision as defined in 6.5). The last column is
the v1 test split re-run with the final code from snapshots-v1.4 (**seen before, not
held-out**: the v1 test split was scored before hardening; its recording had 834 OpenAlex
searches unavailable, `snapshots-v1.4/NOTE.md`).

| Statement | v2 held-out, first (frozen) scoring | v2 held-out, second scoring | v1 test, seen before |
|---|---|---|---|
| any accusation: precision | 514/526 [0.960488, 0.988158] | 514/526 [0.960488, 0.988158] | 266/271 [0.957471, 0.993983] |
| any accusation: recall | 519/1106 | 519/814 | 267/561 |
| `LIKELY_FABRICATED`: precision | **108/108** [0.966420, 1.000000] | 108/108 | 65/65 [0.944828, 1.000000] |
| `LIKELY_FABRICATED`: recall (all fabricated); at design | 108/204; 108/113 [0.899758, 0.985479] | same | 65/174; 65/97 |
| `HYBRID_SUSPECTED`: precision | 114/120 [0.894346, 0.981432] | 114/120 | 85/85 [0.957530, 1.000000] |
| `HYBRID_SUSPECTED`: recall | 114/324 | 114/324 | 85/307 |
| `ID_POINTS_ELSEWHERE`: precision | 265/271 [0.952435, 0.991833] | 265/271 | 109/114 [0.900611, 0.985608] |
| `ID_POINTS_ELSEWHERE`: recall (wrong-DOI recall) | 220/449 | 220/259 [0.799952, 0.890681] | 64/73 |
| `IDENTIFIER_CONFLICT`: precision; recall | 27/27 [0.872297, 1.000000]; 27/129 | 27/27; 27/27 | 7/7; 7/7 |
| `METADATA_MISMATCH`: precision | 334/355 [0.910994, 0.963013] | 334/355 | 281/299 [0.906524, 0.963935] |
| `METADATA_MISMATCH`: recall | 339/760 | 339/678 | 278/522 |
| `VERIFIED`: precision | 1180/1319 [0.876780, 0.910673] | 1227/1319 [0.915142, 0.943405] | 1016/1120 [0.888612, 0.923500] |
| `VERIFIED`: recall | 1180/2329 | 1227/2718 | 1016/2318 |
| `VERIFIED_WITH_CORRECTIONS`: precision | 1122/1467 [0.742265, 0.786322] | 1385/1467 [0.931090, 0.955300] | 1190/1228 [0.957772, 0.978011] |
| `VERIFIED_WITH_CORRECTIONS`: recall | 424/638 | 424/638 | 356/542 |
| links undecidable: `VERIFIED`; `VERIFIED_WITH_CORRECTIONS`; `METADATA_MISMATCH` (counted as right above) | 178; 39; 0 | 178; 39; 0 | 131; 91; 0 |
| lower bound (undecidable counted wrong): `VERIFIED`; `VERIFIED_WITH_CORRECTIONS` | 1002/1319; 1083/1467 | 1049/1319; 1346/1467 | 885/1120; 1099/1228 |
| FAR per reference | 0/944 [0, 0.003900] | 0/944 | 0/758 [0, 0.004855] |
| FIER per reference | 5/777 [0.002093, 0.014953] | 5/936 | 2/751 |
| unsafe verdicts | 282/5352 [0.046857, 0.059018] | 29/5352 [0.003632, 0.007773] | 27/4411 |
| identity precision, decidable links (G ∪ C) | 2320/2356 [0.978908, 0.989276] | 2324/2356 | — |
| identity precision, strict (G ∪ C) | 2320/2589 | 2324/2589 | 2210/2469 |
| identity recall, strict (G ∪ C) | 2320/3354 | 2324/3369 | 2210/3182 |
| correction precision (in scope) | 1115/1128 [0.980373, 0.993850] | 1115/1128 | 945/957 |
| harmful corrections | 4/1158 [0.000942, 0.008820] | 4/1158 | 3/1003 |
| wrong-work substitutions | 35 | 35 | 14 |
| correction recall, all | 837/1548 | 837/1548 | 715/1347 |
| style precision (S); recall | 43/50 [0.732604, 0.941808]; 49/67 | same | 69/69; 81/91 |
| consistency precision, tex (K) | 47/76 [0.499779, 0.727537] | same | 35/80 |
| consistency precision, pdf (K) | 17/20 [0.621073, 0.967929] | same | 17/21 |
| consistency recall, tex / pdf | 27/30 / 12/28 | same | 26/28 / 13/34 |
| consistency control false alarms (tex) | 0/40 | 0/40 | 0/36 |
| syntax precision (C-SYN); recall | 40/40 [0.911903, 1.000000]; 40/44 | same | 38/38; 38/41 |
| duplicate pair precision; recall; cannot-link violations | 47/47 [0.924514, 1.000000]; 47/47; 0 | same | 46/46; 46/46; 0 |

**Release gate** (`citeproof-bench gate --level release` on `bench-deposit/report/`, the bench
report regenerated from the first v2 scoring; the v1 pilot report moved to
`bench-deposit/report-v1-pilot/`, the second scoring is in `report-v2-second-scoring/`): the same 17
targets are not passed on both scorings: T1 (FAR is 0/944, but the upper bound 0.003900 is above
0.0025), T2 (one stratum has no v2 row), T6, T8 (wrong-DOI recall; the scorer's own
`ID_POINTS_ELSEWHERE` precision 267/271 passes), T10 (35 wrong-work substitutions; correction
precision 1115/1128 and harmful 4/1158 pass), T11, T17, T21, T23 (4 privacy-audit findings, see
below), T28, and T13–T15, T18, T22, T24, T25 (not measured on v2: no extraction, CSL,
key-migration, cross-machine or ablation run). T3, T4, T5, T7 (fabrication precision 108/108,
recall at design 108/113), T20 and T26 pass. On the v1 test re-run (seen before) 15 targets
are not passed (`bench-deposit/report-v1.4-test-seen-before/`). The smoke gate passes (below).

**Where the held-out statements are wrong** (second scoring, counted from the outcome rows by
gold class and generator only, so these are not diagnosed). Per-item inspection of v2 was
limited to the privacy-audit finding below (R-test-202); it was made after the single frozen
scoring, and no code was changed after it:

- Accusations, 12: `HYBRID_SUSPECTED` 6 (3 on one `W-TYPO-OTHER` reference, 3 on one organic
  `REAL` identity error, each on all three tracks); `ID_POINTS_ELSEWHERE` 6 (4 on `REAL`
  identity errors on the `.bib` track, 2 linked to another record than the gold's for a
  `W-TYPO-OTHER` item). No `LIKELY_FABRICATED`, `IDENTIFIER_CONFLICT` or fabrication accusation
  is wrong.
- `VERIFIED_WITH_CORRECTIONS`, 82: 52 on `genuine_identity_error` gold (the pattern of the 13 on
  dev/validation: the link is the gold work, the class does not accept a certified link); **23
  certified links to another record than the gold work on `genuine_clean` references, all on
  `.bbl` and PDF tracks** (15 without any planted error, 8 on `W-TYPO-OTHER`/`W-PDFBREAK` items
  whose wrong identifier is not printed); 7 others. Dev and validation had no such wrong link,
  so this failure mode was not seen during hardening.
- `VERIFIED`, 92: 69 on references with a planted correctable difference that is not reported
  (`REAL` 12, author initials 11, et al. 10, DOI format 8, diacritics 7, punctuation 6, venue
  abbreviation 5, ...), 17 on identity errors, 6 on `genuine_unindexed`.
- `METADATA_MISMATCH`, 21: 15 where the gold expects no mismatch or no record (`genuine_clean` 6,
  `genuine_unindexed` 5, `genuine_correctable` 4), 6 with a link to another record.
- Corrections: 13 of 1,128 in-scope corrections are wrong, 4 harmful (all on organic `REAL`
  differences, `.bib` track), and 35 wrong-work substitutions (16 `.bbl`, 15 PDF, 4 `.bib`;
  by planted code: `A-INIT` 8, `T-DEL` 8, `W-TYPO-OTHER` 7, `W-PDFBREAK` 4, `W-TYPO-UNREG` 1, none
  15).
- Rules: `CP-STYLE-001` 41/48 (style precision 43/50); `CP-CONS-003` 17/38 and `CP-CONS-001`
  8/11 and 6/9 (pdf), `CP-DUP-003` 0/5 on `K`. The issue gold of v2 has not had the organic
  finding review of 13.23 (on dev/validation, findings verified one by one and added to the
  gold included 60 `CP-CONS-003` and 5 `CP-DUP-003` findings), so part of these may be gold omissions;
  this was not checked on v2.
- Privacy audit (T23): 4 findings `text_not_from_record`, all the same Crossref query of
  R-test-202 (`.bbl` and PDF, IEEEtran; recorded and published bundle): the surname printed
  `el~Maalel` was sent as the folded key `elmaalel`. It is the reference's own surname (allowed
  by the privacy policy), but not as written; the audit is right that the sent text does not
  occur in the input. The same fused-surname behaviour was found on dev and left for a later
  recording.

**Recall trade-offs.** Fabrication recall at design rose from 0 (no OpenAlex evidence) to
108/113 on the held-out split; all-fabricated recall is 108/204 because 91 fabricated
references are not detectable by design on their track. Abstention costs recall elsewhere:
`VERIFIED` recall 1227/2718, `METADATA_MISMATCH` 339/678, hybrid 114/324, identity recall
(strict) 2324/3369, correction recall 837/1548 on v2. On dev/validation the abstentions lowered
identity recall (1443/1955 to 1356/1955 dev) and `HYBRID_SUSPECTED` recall (94/165 to 82/165
dev) while removing every wrong accusation, correction and rule finding there.

**Smoke gate.** `run --smoke` (5 hash seeds, round trip, online check, snapshots-v1.3), score,
report and `gate --level smoke`: S1–S5 pass (S5 20/20), exit 0
(`gate-smoke.txt`).

**Test suites.** Root suite with `CITEPROOF_REQUIRE_ENGINES=1` and the rebuilt browser bundle:
10,054 passed, 48 skipped (Windows, macOS, Docker, live-network opt-in), 0 failed; `bench/tests`:
444 passed, 2 skipped (live, fetched PDFs); `ruff check`, `ruff format --check` (src, tests,
bench, scripts) and `mypy --strict` (src, bench/src) clean.

#### Remaining limitations (not 100%)

1. **Held-out precision is below 100% for every certifying and correcting statement and for
   two accusation types**: `HYBRID_SUSPECTED` 114/120, `ID_POINTS_ELSEWHERE` 265/271,
   `METADATA_MISMATCH` 334/355; `VERIFIED` 1180/1319 and `VERIFIED_WITH_CORRECTIONS` 1122/1467
   in the frozen first scoring, the only pre-registered one (unsafe verdicts 282/5352), and
   1227/1319 and 1385/1467 in the second scoring, after the identifier-visibility procedure was
   applied post hoc to 392 track instances (unsafe 29/5352); with undecidable links counted as
   wrong, `VERIFIED` 1002/1319 and `VERIFIED_WITH_CORRECTIONS` 1083/1467 (first scoring);
   correction precision 1115/1128 with 35 wrong-work substitutions, style 43/50, consistency
   47/76 (tex) and 17/20 (pdf). Only `LIKELY_FABRICATED` (108/108), `IDENTIFIER_CONFLICT`
   (27/27), syntax (40/40) and duplicates (47/47, 0 cannot-link violations) are exact on the
   held-out split. The certified links to the wrong record on typeset input are a failure mode
   that dev and validation did not show.
2. **Dev and validation still carry 85 wrong reference statements** (above), 7 of them wrong
   links or versions, and 8 extraction errors (13.24).
3. **Gold.** v2 gold is mechanical and not human-verified; its issue gold has not had the
   organic-finding review; identifier-error gold needs the track-visibility procedure (second
   scoring) to be fair to typeset input; correctable and identity-error classes do not accept
   `VERIFIED`/`VERIFIED_WITH_CORRECTIONS` even when the only difference is cosmetic or the link
   is right, which the statement metric counts as wrong.
4. **Not measured on v2**: extraction (suite `E`), CSL styles, key-migration byte preservation,
   cross-machine reproducibility, ablations; 7 v2 PDFs could not be typeset (U+2605).
5. **OpenAlex budget.** With the API key the budget is 1 USD per rolling day; the v1.4 seen-
   before recording ran out of it (834 searches unavailable), the v2 recording spent 0.663 USD.
   snapshots-v1.1 to v1.4 and v2 were recorded with an OpenAlex API key and a Crossref contact
   address (no value is stored in any bundle); snapshots-v1 was recorded keyless;
   snapshots-v1.5 was recorded without credentials, incrementally from v1.3, so its OpenAlex
   answers are those of the keyed v1.3 recording. CiteProof itself sends no key unless the user
   configures one. The keyless default remains limited by the anonymous budget of about 100
   searches per day; 13.26 measures what that means for one bibliography.

### 13.26 Corrections after the precision hardening

Further checks of the hardened code found false statements on real bibliographies and on
dev and validation; the changed interfaces are in ARCHITECTURE.md section 27 (row `C-H-P1`).
In short: a
chapter of a series volume is compared with its volume title and its series, never told that
its booktitle is the series; a collaboration name against a list of people is not compared; a
strict word subset is not venue equivalence; an aggregator DOI of another version (a reprint,
another edition) is not linked; an OpenAlex work that merges a preprint and a published
version is not certified alone; a print year is not called wrong; an aggregator's placeholder
issue is not reported; a book's author order is not corrected from one record; an IEEE book
title is not read as authors at HIGH. Gold: procedure `unindexed-registry-probe@3` takes only a
record of the gold year as the gold work (six version-2 entries withdrawn,
`adjudications/CHANGELOG.md` version 5).

**Recording.** snapshots-v1.5 (dev and validation, `snapshots-v1.5/NOTE.md`): incremental from
v1.3 with the current code and **no credentials** (no contact address, no OpenAlex key); of
4,019 distinct requests 2 were sent live (DataCite 1, DBLP 1), none to OpenAlex; `release`
reproduces 352 of 352 hashes; the contact address and the key occur nowhere in the repository,
the deposit or the unzipped bundles.

**Dev and validation.** Strict replay of snapshots-v1.5 (0 of 176 partitions missing a recorded
answer), scored with the scorer of 13.25 and adjudication log version 5. *Before* is the 13.25
"after" run (code before these fixes) re-scored with log version 5, so both columns use
the same gold.

| Statement | dev before | dev after | validation before | validation after |
|---|---|---|---|---|
| any accusation: precision | 214/214 | 214/214 | 140/140 | 140/140 |
| `LIKELY_FABRICATED`: precision; recall at design | 81/81; 81/90 | 81/81; 81/90 | 44/44; 44/48 | 44/44; 44/48 |
| `HYBRID_SUSPECTED`, `ID_POINTS_ELSEWHERE`, `IDENTIFIER_CONFLICT`: precision | 82/82, 46/46, 5/5 | unchanged | 51/51, 43/43, 2/2 | unchanged |
| `METADATA_MISMATCH`: precision; recall | 193/194; 191/317 | 193/194; 191/317 | 88/91; 91/164 | 88/91; 91/164 |
| `VERIFIED`: precision; recall | 624/659; 624/1430 | 592/623; 592/1430 | 482/518; 482/963 | 462/498; 462/963 |
| `VERIFIED`: links undecidable; lower bound | 62; 562/659 | 30; 562/623 | 70; 412/518 | 50; 412/498 |
| `VERIFIED_WITH_CORRECTIONS`: precision; recall | 755/758; 228/340 | 759/762; 232/340 | 514/524; 173/260 | 514/524; 173/260 |
| `VERIFIED_WITH_CORRECTIONS`: links undecidable; lower bound | 72; 683/758 | 76; 683/762 | 26; 488/524 | 26; 488/524 |
| unsafe verdicts | 3/2845 | 3/2845 | 2/1780 | 2/1780 |
| identity precision, strict (G ∪ C) | 1356/1498 | 1352/1466 | 970/1068 | 970/1048 |
| correction precision (in scope); harmful | 607/607; 0/632 | 607/607; 0/643 | 410/410; 0/430 | 405/405; 0/425 |
| correction recall, all | 453/810 | 453/810 | 300/461 | 295/461 |
| style, consistency, syntax, duplicates | as 13.25 | unchanged | as 13.25 | unchanged |

What moved: 52 reference-track statements went from `VERIFIED` to `UNVERIFIED` (11 references,
all `genuine_clean`, each `VERIFIED` only from an OpenAlex work merging the arXiv preprint with
the proceedings paper, `verdict.merged_versions@1`). All 52 were links the scorer could not
decide and had counted as right; the lower bound of `VERIFIED` precision rises (dev 562/659 to
562/623, validation 412/518 to 412/498) while the point value moves both ways (dev 0.947 to
0.950, validation 0.931 to 0.928), and `VERIFIED` recall falls by the same 52. `gong2025avzr`
(4 tracks) went from `VERIFIED` to `VERIFIED_WITH_CORRECTIONS` (the DOI and pages of the NeurIPS
record, now matched by the event name of its booktitle). On validation 5 correct corrections
are no longer proposed: `bugayenko2009nhux` (booktitle naming another series, 5 tracks) is
still `METADATA_MISMATCH` with `CP-META-011`, but the value is withheld because whether the
booktitle should be the volume or the series is not known. The venue changes removed every
false `CP-CONS-007` of the cases in this section; on the benchmark K suite consistency numbers did not
change.

**Keyless OpenAlex (finding on 13.25).** Measured on the v1.3 dev and validation recordings: a
single document needs at most 25 OpenAlex list requests (searches and `filter=doi:` lists; median
13; 1,976 over all 176 partitions), and every recorded search cost 0.001 USD
(`x-ratelimit-cost-usd`), so one document uses at most 0.025 USD of the 0.1 USD anonymous daily
budget. Replaying with OpenAlex limited to the anonymous budget per document therefore gives the
same answers as the keyed recording, and fabrication recall at design stays 81/90 (dev) and
44/48 (validation) **for a user who checks up to four such documents a day**. Checking many
documents in one day exhausts the budget: the keyless recording of the whole benchmark in one day
(snapshots-v1, the "before" column of 13.25) had fabrication recall at design 0/89 and 0/49,
because searches beyond the budget are held back as `budget_exhausted` and an unavailable
registry never counts as not found. The adapter does not spread searches over the day; it stops
them when the budget is spent. The 13.25 held-out result 108/113 was recorded with a key.

**v2 held-out, additional scoring after these fixes.** The v2 recording (snapshots-v2) was
replayed strictly with the current code (167 of 167 partitions, 0 missing answers) and scored
once with the scorer of 13.25. `freeze --check` reports four differences since the freeze, all
from these fixes (`src/citeproof`, `adjudicate.py`, the probe log and the change log); the
scoring modules, targets and v2 gold are unchanged. This is a third scoring of an already-scored
split, after code changes: it is **not** a held-out measurement of the fixes, which were made
without looking at v2 items (only aggregate counts were read).

| Statement | first (frozen) | additional, same gold | second (adjudicated) | additional, adjudicated |
|---|---|---|---|---|
| `LIKELY_FABRICATED` precision; recall at design | 108/108; 108/113 | 108/108; 108/113 | same | same |
| any accusation precision | 514/526 | 514/526 | 514/526 | 514/526 |
| `METADATA_MISMATCH` precision | 334/355 | 334/355 | 334/355 | 334/355 |
| `VERIFIED` precision | 1180/1319 | 1087/1224 | 1227/1319 | 1134/1224 |
| `VERIFIED` links undecidable; lower bound | 178; 1002/1319 | 85; 1002/1224 | 178; 1049/1319 | 85; 1049/1224 |
| `VERIFIED_WITH_CORRECTIONS` precision | 1122/1467 | 1122/1467 | 1385/1467 | 1385/1467 |
| `VERIFIED_WITH_CORRECTIONS` links undecidable; lower bound | 39; 1083/1467 | 39; 1083/1467 | 39; 1346/1467 | 39; 1346/1467 |
| unsafe verdicts | 282/5352 | 280/5352 | 29/5352 | 27/5352 |
| correction precision (in scope); harmful | 1115/1128; 4/1158 | 1111/1128; 4/1158 | same as first | same as additional |
| wrong-work substitutions | 35 | 35 | 35 | 35 |
| style, consistency, syntax, duplicates | as 13.25 | unchanged | as 13.25 | unchanged |

95 `VERIFIED` statements left (93 of them links the scorer could not decide). Correction
precision fell by 4 (all `REAL` organic differences of suite G, on the `.bib`, `.bbl` and PDF
tracks); these were not opened, under the contamination rule, so their cause is not known.

**Smoke gate.** `run --smoke` on snapshots-v1.5 (5 hash seeds, round trip, online check),
score, `repro` summary, report and `gate --level smoke`: S1 to S5 pass (S5 20/20), exit 0. On
snapshots-v1.3 S5 fails by construction: its recorded online hashes come from the code before
the fixes.

**Golden files changed** (`tests/golden/full_check`, `tests/golden/extract_pdf_tex`,
`tests/golden/verify_bib`, `tests/e2e/cli_tools/expected/fix`): one verdict,
`vaswani2017attention` `VERIFIED` to `UNVERIFIED` with `CP-INT-006` (the only evidence is the
OpenAlex work W2626778328, which merges the arXiv preprint and the NeurIPS paper;
`verdict.merged_versions@1`), in the `.bib` entry and in the PDF reference `[4]`. No issue or
correction changed otherwise; the remaining differences are rule and check versions in traces
and the result hashes. `tests/integration/verify_small` and `tests/e2e/cli_core/test_replay_golden.py`
expect the same change.

### 13.27 Paste track: dev and validation results (CiteProof 0.2.0)

Method in §2.17. Paste build of corpus-v1 dev and validation (generator `paste@1.0`, gold rule
`printed-doi@2`; v1 test and corpus-v2 not rendered): 660 documents, 425 dev and 235
validation, 10 styles, 11 noise profiles, essay, single-reference and `.docx` layouts.

**Recording.** `snapshots-paste-v1`: recorded live with `--as-of 2026-12-15`,
seeded from `snapshots-v1.5`; 2016 lookups reached the network (Crossref 931, OpenAlex 393 of
which 388 list queries, DBLP 307, DataCite 292, doi.org agency 93), OpenAlex spend 0.40 USD;
DataCite answered 2 time-outs and 2 `503`s, kept as unavailable. `snapshots-paste-v1.1`: the
same documents recorded again with the code of this section, seeded from `snapshots-paste-v1`;
11 doi.org agency lookups reached the network (the reader now reads a different set of DOIs in
a few documents), no OpenAlex request. Both deposits redacted (660 of 660) and released; the
strict replays reproduce 1320 of 1320 hashes; neither credential occurs in either deposit.
Scores below replay `snapshots-paste-v1.1` strictly (0 of 660 partitions failed).

**Changes made before this scoring** (each with regression tests). Three of them came from
looking at validation, and validation was scored twice (see the disclosure after the list):

- *Corrected list*: a DOI the reference did not print is reported, never added (a work can
  have several DOIs: preprint, reprint, co-published version). Before, correction precision on
  dev was 566/703; every wrong change was a DOI addition (328 right, 137 another version of the
  work), every other change was right. VERIFICATION_PROTOCOL.md §14.6 rule 1.
- *Reader caps* (lower confidence only): a title that ends with an editor or page note, a thesis
  note or a venue phrase ("..., Journal of ..."), and an author list with an initial glued to a
  name, are no longer read with high title confidence.
- *Merged entries*: two author-date references on one line whose second opens as
  "Family (YYYY) Title" are read as merged and so unreadable (dev had 1 merged entry read
  readable, a T-P5 miss).
- *Gold*: `printed-doi@2` (§2.17) changed 40 validation gold entries (23 DOIs, 17 `doi_input`)
  and no dev entry; before it, validation showed 39 "silent DOI errors" that were gold errors.
- *Reader*: a `date_only` title guard (`formats/reflist/numeric.py`, P2b) for author lists such
  as "Chan, Li -Hua Zhou ...".

**Disclosure** (written after the review of §13.28). The sentence "no change was made from
validation" in the first version of this section was inaccurate. Validation was first scored
with the gold rule `printed-doi@1`: T-P3 failed with 39 silent DOI errors, all on 2 references,
and 1 partition failed to replay (`R-validation-009.paste-mla9-pdfcopy`), so its references
dropped out of the denominators (8551 references instead of 8596; `far_with_unaligned` 0/7177;
mla9 0/700). The rule `printed-doi@2` was written after inspecting those 39 validation errors,
and it changed only validation gold entries. The `date_only` title guard was written for two
validation references ("Kit-San Yuen", "Raine") that the P2b status listed as accusable. The
numbers below are from the second validation scoring; the validation T-P3 result and the
T-P4 values of the acm and chicago-ad styles are therefore not independent of development.

**Results** (stratum `all`; per style and noise in the deposit's `bench-report`):

| metric | dev | validation |
|---|---|---|
| T-P1 false accusations, unaligned records counted | 0/11870 | 0/7216 |
| T-P1 reference unit; upper 95% bound | 0/450; 0.0066 | 0/299; 0.0100 |
| T-P2 accusing verdict on a reference not read reliably | 0 | 0 |
| T-P3 silent DOI error on a genuine reference | 0 | 0 |
| T-P4 readable with a core field wrong (all noise) | 7/12406 | 33/7249 |
| T-P5 merged entry read readable | 0 (32 merged records) | 0 (15 merged records) |
| T-P6 segmentation strict: clean; word; indent | 1.000; 0.992; 1.000 | 1.000; 1.000; 1.000 |
| T-P6 pdfcopy, author-date | 0.828 (379/458) | 0.853 (203/238) |
| unreadable; identifier only | 10.3%; 7.1% | 9.2%; 6.5% |
| T-P8 identity precision clean G+C, strict (decidable) | 0.959 (0.996) | 0.935 (0.996) |
| T-P8 identity F0.5 clean G+C, strict | 0.880 | 0.873 |
| T-P9 change precision; harmful changes | 238/238; 0 | 301/301; 0 |
| T-P10 `.docx` and clean text differ | 0/1138 | 0/712 |
| T-P12 fabricated precision; recall; recall at design | 396/396; 0.174; 0.558 | 255/255; 0.263; 0.654 |
| FIER; FVR | 0/11136; 0/3140 | 3/6735; 0/1380 |

T-P4 (clean; word) and T-P7 (clean) per style:

| style | dev T-P4 | dev T-P7 | validation T-P4 | validation T-P7 |
|---|---|---|---|---|
| acm | 0/682; 0/84 | 3.2% | 3/436; 1/22 | 3.8% |
| apa7 | 0/591; 0/44 | 7.8% | 0/377; 0/28 | 5.8% |
| chicago-ad | 0/677; 0/65 | 2.4% | 3/444; 1/46 | 3.4% |
| chicago-nb | 0/694; 0/74 | 3.3% | 2/446; 0/45 | 2.9% |
| elsevier-harv | 0/650; 0/71 | 6.1% | 1/377; 0/32 | 7.3% |
| harvard | 0/663; 0/62 | 3.6% | 3/421; 0/36 | 5.1% |
| ieee | 1/663; 0/66 | 3.2% | 0/443; 0/39 | 5.7% |
| mla9 | 0/686; 0/69 | 4.5% | 0/443; 0/42 | 4.2% |
| springer | 0/630; 0/36 | 7.9% | 1/346; 0/36 | 8.5% |
| vancouver | 1/614; 0/39 | 5.4% | 8/380; 0/35 | 6.0% |

**Targets** (`gate --level paste`, per split). Hard gates: T-P2, T-P3, T-P5 and T-P9 (harmful)
pass on both splits. T-P1 has no false accusation on either split, but its reference-unit bound
(at most 0.005) cannot be reached with 450 or 299 references without error (at least 598 are
needed), so the gate reported a miss on sample size; the target is kept and, since §13.28, is
decided on the held-out split alone. T-P11: the corpus tracks
of snapshots-v1.5 dev and validation (176 partitions) replayed with the code before and after
the paste track give identical metric rows (8577) and identical result hashes. Not hard gates:
T-P10 passes; T-P4 passes on dev and misses on validation for acm, chicago-ad,
harvard and vancouver (clean) and acm and chicago-ad (word, 1 reference each); T-P7 misses for
apa7, elsevier-harv, springer and vancouver on dev and for apa7, elsevier-harv, harvard, ieee,
springer and vancouver on validation; T-P6 misses on pdfcopy; T-P8 misses (strict precision
counts links the scorer cannot decide as wrong; decidable precision is 0.996). No threshold
was open; none was changed. Per §2.17, a style that misses T-P4 or T-P7 on the held-out
scoring ships capped to "checked by DOI only".

Known reader limits seen on dev (not fixed): a dash lost in a PDF copy, a Harvard title cut at
a comma, a page-number line glued to a title in a PDF copy, an author literal the gold keeps
whole, and a title with a name-like word after a colon.

### 13.28 Paste track: review of the dev and validation scoring (CiteProof 0.2.0)

A review of §13.27 found that the paste gates measured only `LIKELY_FABRICATED` as a false
accusation, that the corrected-list score judged the new value alone and not the corrected
text, and several engine and corrected-list defects. Each defect was reproduced first, through
the real pipeline against the no-network `PasteWorld` (synthetic `10.9999` works shaped like the
problem), and fixed with a regression test (`tests/integration/paste_safety/
test_review_regressions.py`, `bench/tests/score/test_paste_review.py` and unit tests). Fixes
were made from dev-shaped synthetic cases, never by tuning on a validation item; one of them
(the hybrid authors rule) was motivated by a validation reference, `asadi2005ty4l`, and is
disclosed as such, as is the narrowing of the preprint venue rule after a validation reference
with a swapped venue (`bugayenko2009nhux`) reached `VERIFIED` under its first version.

**Engine and corrected list.**

- `hybrid.author_side@1` (VERIFICATION_PROTOCOL.md section 4): an authors agreement from a
  first-family match alone ("Asadi, P. A. A., et al."; "Lander ES, ..., et al." against a
  consortium record) no longer makes the second side of a hybrid. Validation had 3
  `HYBRID_SUSPECTED` on `asadi2005ty4l` (`genuine_identity_error`) in mla9 text, mla9 word and
  `.docx`, counted by no gate (`fier` 3/6735); it is now 0.
- A17 (`verdict.version_conflict@1`) uses a venue read from plain text only when read
  reliably, and a leading "Preprint" ("Preprint, arXiv.", Harvard's "[Preprint]") is a preprint
  marker, and such a container next to a preprint record is no venue difference
  (`verdict.preprint_container@1`): Chicago and Harvard no longer give `METADATA_MISMATCH` to a
  correctly cited preprint. Any other venue that differs still keeps a reference from
  `VERIFIED` (a first version of this fix also dropped venue differences read with an uncertain
  role, which let a validation reference with a swapped venue reach `VERIFIED`; it was narrowed
  before the freeze).
- A DOI followed by a space or tab and a token that could continue it is read with the joined
  reading as an alternative and is no longer `high` (a PDF or word-processor paste that joined
  a line with a space gave `ID_POINTS_ELSEWHERE` on the prefix).
- `title.slip@1` (A29): a title one or two characters off, with every author family name, the
  exact year and the identifier or the venue agreeing, is a correctable difference, reported and
  never applied, not a `METADATA_MISMATCH`.
- Corrected list (§14.6 rules 8-10): no change over a value the reader read only in part (the
  `613–614` volume had been written `613–613-614`, and again on each re-check), over a range, a
  value printed twice, a DOI in a publisher's link, a slip, or a title in another case
  convention; leading zeros are formatting; subtitle punctuation is kept; the raw text is
  patched, so line breaks and labels stay.

**Scoring** (`targets.yaml` version 3, before the freeze): T-P13 (any integrity verdict on a
genuine reference with a right identifier, unaligned and merged records included; hard), the
reported false `METADATA_MISMATCH` rates, T-P2 extended to `METADATA_MISMATCH`, T-P1 extended
to every integrity verdict on unaligned and merged records, T-P9 judged on the corrected text
(with a lenient re-check of the corrected lists for idempotence), per-reference paste outcome
rows, a gate that fails on a failed or missing paste partition, T-P11 measured inside the gate
(`--corpus-report`), the gold rule `authors-omitted@1` (§2.17), and the freeze extended to the
build code. The reference-unit bound of T-P1 needs at least 598 genuine references with 0
errors and is decided on the held-out split alone.

**Recording.** The fixes change requests (joined DOI readings at the doi.org agency; DataCite
title searches for "[Preprint]" containers), so `snapshots-paste-v1.2` was recorded again from
`snapshots-paste-v1.1` (`--seed-from`, `--as-of 2026-12-15`): 33 lookups reached the network
(doi.org agency 25, Crossref 3, OpenAlex 2, DataCite 2, DBLP 1, all HTTP 200); redact 660 of
660; release 1320 of 1320 strict replays reproduce; neither credential occurs in the deposit.
Scores below replay it strictly (0 of 660 partitions failed) with the gold of
`paste-v1-gold3` (the same case files as `paste-v1`, byte for byte).

**Results** (stratum `all`):

| metric | dev | validation |
|---|---|---|
| T-P1 false accusations, unaligned and merged records counted | 0/11870 | 0/7216 |
| T-P1 reference unit; upper 95% bound (reported) | 0/450; 0.0066 | 0/299; 0.0100 |
| T-P13 integrity verdict on a genuine reference (FIER, unaligned counted) | 0/11136 | 0/6735 |
| false `METADATA_MISMATCH`, genuine_clean (before the review) | 20/7236 (139) | 7/4467 (101) |
| false `METADATA_MISMATCH`, all genuine (before the review) | 26/11870 (252) | 21/7216 (227) |
| of which no corpus track accuses the same reference | 12 | 21 |
| T-P2 accusing verdict or mismatch on a reference not read reliably | 0 | 0 |
| T-P3 silent DOI error on a genuine reference | 0 | 0 |
| T-P4 readable with a core field wrong (all noise) | 7/12406 | 33/7249 |
| T-P5 merged entry read readable | 0 (32 merged) | 0 (15 merged) |
| T-P6 pdfcopy, author-date | 0.828 | 0.853 |
| unreadable | 10.3% | 9.2% |
| T-P8 identity precision clean G+C, strict; F0.5 | 0.959; 0.883 | 0.936; 0.876 |
| T-P9 changes correct on the corrected text; harmful; style only | 226/226; 0; 0 | 291/291; 0; 0 |
| changes applied again when the corrected lists are checked again | 0 | 0 |
| T-P10 `.docx` and clean text differ | 0 | 0 |
| T-P12 fabricated precision; recall | 396/396; 0.174 | 255/255; 0.263 |

Before the review, T-P9 reported 238/238 on dev and 301/301 on validation with 0 harmful; on the
corrected text, 9 dev changes were harmful (the `613–613-614` volume), 20 validation title
changes lost a subtitle colon or mixed case conventions, and 7 validation changes only added
leading zeros. Those changes are now reported instead of applied.

**Targets.** Hard gates pass on both splits: T-P1 (numerator), T-P2, T-P3, T-P5, T-P9
(harmful), T-P11 (the corpus tracks of snapshots-v1.5 dev and validation, 176 partitions,
replayed with the code before and after the review through one `citeproof` shim per source
tree: 8577 identical metric rows, identical outcomes and the same `bench_result_hash`), T-P13
and `P-complete`. Not hard gates: T-P4 misses on validation for acm, chicago-ad, harvard and
vancouver (clean) and acm and chicago-ad (word), as before; T-P6, T-P7 and T-P8 miss as in
§13.27. T-P12 is tracked; its per-noise rows include `nodoi`, where recall at design is not
defined, so the gate lists it as `not_measured`. No threshold was changed.

### 13.29 Paste track: held-out scoring, scored once (CiteProof 0.2.0)

**Caveat: new input path, previously seen works.** The held-out paste split is corpus-v2
(§2.16) rendered as pasted lists. The works of corpus-v2 and their `.bib`, `.bbl` and PDF
results were seen in §13.25, so this scoring is not fresh for the registry behaviour of those
works; it is fresh for the paste path (renderings, noise, segmentation and reading). Nothing of
corpus-v2 was rendered, recorded or scored before the steps below.

**Procedure.** `freeze --check` against `snapshots-paste-v2/scorer-freeze.json` (commit efc2874,
§13.28) passed; `build --benchmark 2 --splits test --track paste` ran once (one line in
`heldout-paste-builds.jsonl`): 28 cases, 520 documents (464 text, 56 `.docx`), 18,469 references,
10 styles, 11 noise profiles. An offline `dry-plan` against `snapshots-v2` estimated at least
544 OpenAlex list requests. `snapshots-paste-v2` was recorded once, live, case by case
(`--as-of 2026-12-16 --seed-from snapshots-v2`, an OpenAlex budget check between cases): 4,710
distinct request fingerprints, 2,800 answered from the seed and 1,910 sent (Crossref 872,
OpenAlex 357 of which 353 list queries, DBLP 341, DataCite 279, doi.org agency 61), every answer
HTTP 200 except one Crossref 404; OpenAlex spend 0.375 USD. `redact` 520 of 520; `release` 1,040
of 1,040 strict replays reproduce; neither credential occurs in the deposit, the work folder or
the build. `freeze --check` passed again before the replay; the strict replay ran 520 of 520
partitions with none failed and was scored once with the frozen scorer
(`report/test/score-test.json`, SHA-256 `e79a3c1a…eb51`). Like the first v2 scoring of §13.25,
the frozen scorer applies the committed adjudication logs only; the v2 gold procedures of the
second v2 scoring (`identifier-visibility@3`, `unindexed-registry-probe@2`) were not applied.
No code, gold, scorer or threshold was changed after the score was seen; the style cap below
follows a rule written down before it (`report/cap-rule.md`).

**Results** (stratum `all`; dev and validation from §13.28):

| metric | dev | validation | held-out (test) |
|---|---|---|---|
| T-P1 false accusations, unaligned and merged records counted | 0/11870 | 0/7216 | 0/15683 |
| T-P1 reference unit; upper 95% bound (gated on test only, at most 0.005) | 0/450; 0.006635 | 0/299; 0.009969 | 0/944; 0.003168 |
| T-P13 integrity verdict on a genuine reference (FIER, unaligned counted) | 0/11136 | 0/6735 | **11/12904** |
| false `METADATA_MISMATCH`, genuine_clean | 20/7236 | 7/4467 | 10/8025 |
| false `METADATA_MISMATCH`, all genuine | 26/11870 | 21/7216 | 30/15683 |
| T-P2 accusing verdict or mismatch on a reference not read reliably | 0 | 0 | 0 |
| T-P3 silent DOI error on a genuine reference | 0 | 0 | **13** |
| T-P4 readable with a core field wrong (all noise) | 7/12406 | 33/7249 | 198/15499 |
| T-P5 merged entry read readable | 0 (32 merged) | 0 (15 merged) | 0 (16 merged) |
| T-P6 segmentation strict: clean; word; indent | 1.000; 0.992; 1.000 | 1.000; 1.000; 1.000 | 1.000; 1.000; 1.000 |
| T-P6 pdfcopy, author-date | 0.827 (379/458) | 0.852 (203/238) | 0.815 (195/239) |
| unreadable; identifier only | 10.2%; 7.0% | 9.1%; 6.4% | 7.4%; 8.6% |
| T-P8 identity precision clean G+C, strict; F0.5 | 0.959; 0.883 | 0.936; 0.875 | 0.946; 0.870 |
| identity precision, links identifiers can decide (all noise) | 6830/6856 | 4389/4414 | 9394/9491 |
| T-P9 changes correct on the corrected text; harmful; style only | 226/226; 0; 0 | 291/291; 0; 0 | 978/992; **14**; 0 |
| T-P10 `.docx` and clean text differ | 0 | 0 | 0 |
| T-P12 fabricated precision; recall; recall at design | 396/396; 0.174; 0.557 | 255/255; 0.262; 0.653 | 379/379; 0.228; 0.620 |
| FVR | 0/3140 | 0/1380 | 0/2786 |
| unsafe verdicts (non-accusing unless stated) | 178/15010 | 104/8596 | 577/18469 (2 `HYBRID_SUSPECTED`) |
| not verified for any reason | 48.1% | 40.4% | 41.9% |

Per style, held-out (T-P4 at most 0.5% per style on clean and on word text; T-P7 at most 5% on
clean text; the hard-gate columns count instances; percentages are truncated, never rounded up):

| style | T-P4 clean | T-P4 word | T-P7 unreadable, clean | T-P13 | T-P3 | T-P9 harmful | changes correct | fabricated recall | not verified |
|---|---|---|---|---|---|---|---|---|---|
| acm | 32/1301 | 0/41 | 4.96% (73/1470) | 0/1317 | 1 | 3 | 105/108 | 33.7% | 38.6% |
| apa7 | 19/1099 | 0/30 | 9.06% (135/1490) | 0/1326 | 1 | 1 | 84/85 | 30.0% | 42.9% |
| chicago-ad | 10/1364 | 0/35 | 3.76% (56/1489) | 1/1297 | 1 | 1 | 136/137 | 21.8% | 31.4% |
| chicago-nb | 10/1350 | 0/46 | 3.72% (55/1477) | 2/1301 | 2 | 1 | 49/50 | 0.0% | 62.0% |
| elsevier-harv | 20/1185 | 1/26 | 7.87% (118/1498) | 0/1318 | 1 | 2 | 28/30 | 4.9% | 61.8% |
| harvard | 10/1278 | 0/46 | 4.39% (64/1456) | 0/1293 | 1 | 1 | 116/117 | 27.8% | 40.7% |
| ieee | 19/1294 | none read | 3.16% (45/1422) | 1/1256 | 2 | 1 | 115/116 | 28.6% | 31.2% |
| mla9 | 6/1321 | 0/35 | 3.58% (51/1422) | 0/1268 | 2 | 3 | 133/136 | 33.5% | 29.9% |
| springer | 16/1158 | 0/28 | 7.93% (109/1373) | 3/1266 | 0 | 0 | 97/97 | 23.6% | 45.7% |
| vancouver | 23/1193 | 1/32 | 6.28% (89/1415) | 4/1262 | 2 | 1 | 115/116 | 28.7% | 33.3% |

Per noise profile, held-out:

| noise | T-P13 | false MM, genuine_clean | segmentation strict | unreadable | changes correct | harmful |
|---|---|---|---|---|---|---|
| clean | 10/10141 | 7/6307 | 100.0% | 5.4% | 810/822 | 12 |
| damaged | 0/294 | 0/181 | 96.2% | 35.8% | 12/12 | 0 |
| doiforms | 0/296 | 0/180 | 100.0% | 6.4% | 25/25 | 0 |
| enc | 0/273 | 2/168 | 100.0% | 4.6% | 18/18 | 0 |
| glued | 0/264 | 0/169 | 99.4% | 21.6% | 14/15 | 1 |
| indent | 0/237 | 0/149 | 100.0% | 4.2% | 21/21 | 0 |
| mixed | 0/306 | 0/179 | 100.0% | 12.9% | 20/20 | 0 |
| nodoi | 0/275 | 0/183 | 100.0% | 12.5% | 2/2 | 0 |
| pdfcopy | 0/259 | 0/158 | 82.5% | 36.1% | 6/6 | 0 |
| web | 1/275 | 0/177 | 100.0% | 5.3% | 24/25 | 1 |
| word | 0/284 | 1/174 | 100.0% | 7.3% | 26/26 | 0 |

**Targets** (`gate --level paste`, split test). Pass: T-P1 (numerator 0 and the reference-unit
bound 0.003168), T-P2, T-P5, T-P10, T-P11 and `P-complete` (520 of 520 documents). **Hard gates
missed: T-P3, T-P9 (harmful) and T-P13.** Not hard gates, missed: T-P4 (every style except mla9
on clean text, and elsevier-harv and vancouver on word text), T-P6 (pdfcopy, author-date), T-P7
(apa7, elsevier-harv, springer, vancouver; acm is at 4.96%), T-P8. T-P12 is tracked
(`not_measured` in the gate, as on dev and validation). The share of references read
`readable` with a wrong core field is 1.27% on held-out against 0.05% on dev and 0.45% on
validation: the reader generalises worse to new text than the dev and validation numbers said.

Where the hard gates fail (from the score bundle's details; listed, not fixed):

- **T-P13, 11 instances of 3 references, all `HYBRID_SUSPECTED`.** `kleijweg2013vfqc`
  (`genuine_identity_error`, a REAL error) in 9 renderings (chicago-ad, chicago-nb and its
  essay, ieee, springer and its web copy, vancouver, and the `.docx` of springer and vancouver):
  the same verdict as on its `.bib`, `.bbl` and PDF tracks in v0.1.0 and now (one of the
  "3 on one organic REAL identity error" of §13.25), so not specific to the paste path.
  `cao20183v3x` (`genuine_clean`) and `cao2018bz4y` (`genuine_correctable`), one Vancouver
  rendering each: the entry `Cao S “Stewart”. Cellular Stress Responses ...` is read with the
  quoted nickname as the title and the real title as the journal, at high confidence; the
  corpus tracks give `VERIFIED` or `VERIFIED_WITH_CORRECTIONS`. This one is a reader error of
  the paste path.
- **T-P3, 13 instances of 1 reference.** `foroosh2005hug7`, whose `.bib` `doi` field holds a
  resolver URL (`https://doi.org/10.1109/tip.2004.840685`); the styles print it after their own
  `https://doi.org/`. The reader reads `10.1109/tip.2004.840685`, which is the DOI. Gold rule
  `printed-doi@2` keeps the URL in the gold DOI, so the scorer counts a silent DOI error. On
  inspection this is a gold-rule defect, not a reading error; it is reported as scored and was
  not corrected (any corrected scoring would be a disclosed second scoring).
- **T-P9, 14 harmful changes.** 12 renderings of `damian2024nmlh` (`wrong_doi`, a one-digit
  typo in a Zenodo software DOI): the corrected list replaced the DOI with the DOI of another
  Zenodo version of the same software found by a search (marked "review"), not with the right
  one. 2 renderings (harvard, mla9) of `shirom2003f7ka` (`genuine_unindexed`, a book chapter):
  the pages `245–265` were changed to the `245–264` of a registry record of the chapter found by
  a search. Change precision is 978/992 (0.985).
- Every one of these instances is in a list read with a grammar the cap below covers.

**T-P11 on the held-out corpus tracks.** The 167 corpus-track partitions of `snapshots-v2`
replayed strictly with the released 0.1.0 (`git archive v0.1.0`) and with efc2874, one shim per
source tree, scored with the same scorer: the rows of T1-T6 are identical (T-P11 passes). Not
everything is identical: 13 outcome rows of 3 references (`lin2017ymzv`, `campbell2007mai6`,
`wei2016yrih`, `genuine_identity_error`) changed from `METADATA_MISMATCH` to
`VERIFIED_WITH_CORRECTIONS` through `title.slip@1` (§13.28; their titles differ from the
registry's by LaTeX braces against inserted spaces, `{INa}` against `I Na`), so
`VERIFIED_WITH_CORRECTIONS` precision on that split goes from 1122/1467 to 1122/1480. Dev and
validation showed no such change (§13.28). Evidence: `snapshots-paste-v2/report/t-p11/`.

**Paste against corpus tracks** (`report/paste-vs-corpus-test.tsv`): no `LIKELY_FABRICATED` and
no `ID_POINTS_ELSEWHERE` on a genuine reference on either path; the paste-only verdicts the gold
does not accept are 2 `HYBRID_SUSPECTED` (the Cao entries) and 22 `METADATA_MISMATCH` (10
genuine_clean, 12 genuine_correctable).

**Release consequence: pasted lists are checked by DOI only.** By the release rule of §2.17, a
style that misses T-P4, T-P7 or a hard gate on the held-out scoring ships capped, and a path
that fails a hard accusation gate is not released. Every one of the ten styles missed: nine miss
T-P4, mla9 (the only one inside T-P4 and T-P7) has silent DOI and harmful-change instances, and
springer has 3 T-P13 instances. The rule written down before the score maps each style to the
grammar that reads most of its dev lists; that gives acm, apa, chicago, mla, elsevier-harv,
harvard, ieee and vancouver, but on held-out 33 of the 520 documents of these styles were read
with other grammars (natbib, acl, the generic grammars; 89 references read `readable`). Capping
only the mapped grammars would leave those readings of failing styles uncapped, so the cap covers
every grammar (`DOI_ONLY_STYLES`): in CiteProof 0.2.0 a reference of a pasted list (or of a
`.txt`, `.docx` or `.odt` list) is looked up by its DOI only, is never accused, and none of its
details is written into the corrected list; a reference without a DOI is not looked up. This
capped configuration was not scored on the held-out split (that would be a second scoring); it
removes the `readable` tier the hard-gate instances above came from, and on the dev, validation
and held-out scorings no reference read below `readable` received an accusing verdict or a
mismatch (T-P2). The full reading path stays in the code, covered by its tests, and can return
only after a fix developed on dev, a new freeze and a disclosed new held-out scoring.
This capped configuration was never released: the project decided (2026-12-19) that the paste
path ships checked in full or not at all (§2.17). The reader was developed further on the
development sets of §2.18, the cap was emptied by default, and the release decision for pasted
lists rests on the held-out scoring of corpus-v3.

**The capped configuration on dev and validation (final checks).** The capped configuration was
replayed strictly from `snapshots-paste-v1.2` (dev 425 and validation 235 partitions, 0 failed,
no new request) and scored with the frozen scorer. A first replay found 13 corrected-list
changes on dev (volume, issue and pages from a DOI lookup, marked "review", all right by the
gold) on references the reader itself had left at `identifier_only`: the cap added its reason
only to references it lowered from `readable`, so these were still corrected. The cap now marks
every reference of a capped list (tier unchanged), and a second replay applies 0 changes on
either split; no other metric changed. With the fix: integrity verdicts on genuine references
0/11136 (dev) and 0/6735 (validation), false accusations 0/11870 and 0/7216, METADATA_MISMATCH
on a genuine reference 0/11870 and 0/7216, silent DOI errors 0, merged entries `readable` 0,
`.docx` differences 0; `identifier_only` 59.6% and 64.6%, unreadable 40.3% and 35.3%,
fabricated references found 0 (a capped reference is never called fabricated). This is not a
held-out result.

Evidence: `snapshots-paste-v2/` (`NOTE.md`, `report/`: score bundle, bench report, gate output
and per-check rows, tables, the cap rule, the dry plan, the T-P11 reports).

### 13.30 Paste track: corpus-v3 held-out scoring, scored once (CiteProof 0.2.0)

**What was tested.** The reader of pasted reference lists after its 0.2.0 development (§2.18:
v1 dev and validation, v2-paste-dev, the stress set and real-dev; the corpus-v2 paste outcomes of
§13.29 are development data from 0.2.0 on and no claim rests on them), on corpus-v3, a held-out
set built and sealed on 2026-12-19 from pool generation 3, disjoint from benchmark v1 and v2,
the fixtures and the goldens by DOI, arXiv id, DBLP key, PMID, normalized title and work id
(overlap 0 for every pair; real-dev and test-real share no cited DOI, no identity key and no
citing journal). Two strata: the **synthetic** v3 paste track (29 reference cases written out by
generator `paste@1.0`: 535 documents, 477 text and 58 `.docx`, 18,770 references, ten styles,
eleven noise profiles) and **test-real** (25 reference lists as deposited with Crossref by their
publishers, 438 references, 21 journals; every reference class `genuine_clean`, gold = the
registry record of the deposited DOI). The code scored is commit `725884a` with the sealed
corpus patch applied (`8b05fbf`'s tree plus the release-rule commits, which change no frozen
file); it includes the "partly read" rule (§2.17).

**Pre-registration.** The release rule (§2.17, "The corpus-v3 release rule") was written at
2026-12-21T02:38Z and amended once at 03:46Z (a failing style also caps every grammar that reads
10% of its readable references), both before corpus-v3 was replayed or scored.

**Procedure.**

- *Patch and checks.* The sealed corpus patch (sha256 `10b0b09d…`) applied to the final development
  commit and committed; `test_corpus_v3.py` passed; `verify --corpus bench/data/corpus-v3`: byte-identical
  rebuild, disjoint from v1 and v2; the manifest hashes of corpus-v3 and test-real match the
  sealed manifest; the overlap check gave 0 for every set. The overlap script could not load the
  real-dev gold (one real-dev row was reclassified `wrong_doi` during development and fails the
  strict gold schema); real-dev against test-real was checked by DOI string instead: 0 shared.
- *Freeze.* `freeze` of corpus-v3 (sha256 `4a66cf25…`) and of test-real (`b336b686…`), 118
  files each, then `freeze --check`: unchanged, before the build, before the release and again
  before the replay.
- *Build, once.* `build --benchmark 3 --track paste --freeze …` ran once
  (`heldout-paste-builds.jsonl`: 1 line). Its tree hash (`41f71b7f…`) differs from the pre-build made when
  the corpus was sourced (`8a53663c…`), as pre-registered: the 535 documents, every rendered file and every
  gold field are identical except `gold_rules` (`printed-doi@2` -> `printed-doi@4`) and 16 gold
  `doi` values that lost a resolver prefix.
- *Dry plan (offline, seeded from snapshots-v2).* At least 1,176 OpenAlex list requests for v3
  and 253 for test-real (lower bounds of new searches; seeding finds nothing for new works).
- *Recording, once, live* (`--as-of 2026-12-20 --seed-from snapshots-v2`, case by case, an
  OpenAlex budget check before every case, single-threaded with the polite contact address):
  - v3 (`snapshots-paste-v3`): 535 bundles, 4,447 distinct requests, all sent live (none could be
    seeded: new partitions): Crossref 1,746, OpenAlex 1,134 (615 list queries, 519 single-work
    lookups), doi.org agency 654, DBLP 523, DataCite 390; every answer HTTP 200.
  - test-real (`snapshots-test-real`): 25 bundles, 396 requests: Crossref 299, OpenAlex 77 (9 list
    queries), doi.org agency 13, DBLP 6, DataCite 1; every answer HTTP 200.
  - OpenAlex spend 0.624 USD (daily budget 0.999 -> 0.375), 624 paid list queries in one day.
    With the free single-work lookups, 1,211 OpenAlex requests were sent that day; the recording
    script checked the paid budget only.
- *Redact, release.* 535 of 535 and 25 of 25 redacted; strict replays 1,070 of 1,070 and 50 of 50
  reproduce their hash. Neither credential occurs in the deposits or work folders (2,263 files,
  201,048 archive members scanned, 0 hits).
- *Adjudication.* `title-of-another-work@1` on corpus-v3 from the recorded answers: 0 corpus-v3
  references reclassified (the one entry it finds is the corpus-v2 entry already committed), so
  the committed logs and the freeze are unchanged.
- *Strict replay and one scoring.* 535 of 535 and 25 of 25 partitions replayed, 0 failed; scored
  once at 2026-12-21T05:57Z: `v3-score.json` sha256 `0f0a8f76…`, `test-real-score.json`
  `5ae471c7…`.
- *T-P11.* The corpus tracks of snapshots-v2 (167 partitions, strict) were replayed with the
  scored code and with released 0.1.0 (`git archive v0.1.0 src`), both scored with the frozen
  scorer. The 0.1.0 report kept from §13.29 had been scored with the adjudication logs of that
  time (before `title-of-another-work@1`), so it was re-scored with the frozen scorer before the
  corpus-v3 scoring; against it the T1-T6 rows are identical and T-P11 passes. Against the old
  report two FIER rows differ only because of that adjudication. Not identical overall: 22
  verdict rows of 8 references changed since 0.1.0, through rules added in 0.2.0 development:
  METADATA_MISMATCH -> VERIFIED_WITH_CORRECTIONS on 7 references (19 rows; for 4 references,
  `bekic2020hxry`, `lin2017ymzv`, `campbell2007mai6` and `wei2016yrih`, all
  `genuine_identity_error`, the gold accepted the mismatch and does not accept the correction; for
  3, `recordati2015ucsf`, `dziri2023ztmn` and `bohm2012u7df`, the reverse), and HYBRID_SUSPECTED ->
  UNVERIFIED on `scott2001w3lk` (3 rows). None of these is in a T1-T6 row. The `.bib`/`.bbl`/PDF rows of the
  scored code equal those of development iteration 3 (0 of 5,352 changed).

**Headline (stratum `all`).**

| measure | v3 synthetic | test-real |
|---|---|---|
| T-P1 false accusations (unaligned and merged counted) | 0/15966 | 0/438 |
| T-P1 reference unit; upper 95% bound (≤ 0.005) | 0/968; 0.003090 | 0/438; 0.006816 (not reachable with 438) |
| T-P13 integrity verdict on a genuine reference | 0/13180 | 0/438 |
| T-P14 accusing verdict or MM outside the gold on a genuine reference | **11** | 0 |
| false METADATA_MISMATCH, genuine_clean; all genuine | 0/8592; 6/15966 | 0/438; 0/438 |
| T-P2 accusing or MM on a reference not read reliably | 0 | 0 |
| T-P3 silent DOI error on a genuine reference | 0 | 0 |
| T-P4 read `readable` with a core field wrong (all noise) | 106/14301 (0.74%) | 67/252 (upper bound) |
| T-P4s strict authors | 5/14301 | 16/252 (upper bound) |
| T-P5 merged entry read `readable` | 0 (26 merged) | 0 (1 merged) |
| T-P6 segmentation strict: all; clean; word; pdfcopy author-date | 0.9935; 0.9991; 0.9828; 0.7662 | 0.8698 |
| unreadable; identifier only (partly read) | 12.3%; 11.5% | 34.4%; 7.9% |
| T-P9 changes correct; harmful | 811/811; **3** | none applied |
| T-P10 `.docx` against clean text differ | **22** | n/a |
| T-P12 fabricated precision; recall; recall at design | 441/441; 0.266; 0.798 | n/a |
| FVR (fabricated reference verified) | 1/2804 | n/a |
| not verified for any reason | 41.9% | 71.2% |

Percentages are truncated, never rounded up.

**Gates (`gate --level paste`).** v3 synthetic, with `--baseline` (0.1.0, re-scored),
`--corpus-report` and `--paste-build`: pass T-P1, T-P2, T-P3, T-P5, T-P11, T-P13; miss T-P4,
T-P9 (3 harmful), T-P14 (11), T-P6, T-P7, T-P8, T-P10 (22 `.docx` differences). test-real: the
hard gates T-P2, T-P3, T-P5, T-P13, T-P14 pass and T-P9 has nothing to judge (no change applied);
the frozen gate prints T-P1 as missed only because its reference-unit bound needs at least 598
genuine references (438 give 0.006816 with 0 errors); T-P1 counts 0 of 438. Its T-P4, T-P6, T-P7
and T-P8 misses are reported only (upper bounds, pre-registered).

**Where the hard gates fail (reported, not fixed).**

- *T-P14, 11 instances on 2 references.* `vetois20087kvp` (class `wrong_doi`), HYBRID_SUSPECTED
  in 5 renderings (ieee clean, essay and enc; acm text and `.docx`). `bautista20123s56` (class
  `genuine_correctable`, a title printed in capitals with a part number), METADATA_MISMATCH in 6
  renderings (acm, apa7, vancouver text and `.docx`, springer text and `.docx`).
- *T-P9, 3 harmful changes on 1 reference.* `albu2020cs2y` (class `hybrid`): its printed DOI was
  replaced by the DOI of the work its title and authors match (chicago-nb, mla9 and ieee, clean
  text). The value written is the gold DOI, but a change in a reference that mixes two works is
  harmful by the T-P9 rule (`paste-merged-patch@1` family).
- *T-P4.* 106 references in 29 works, every one with the title misread (46 also the venue): book
  editors read as the title in ACM renderings of edited volumes, a part number (". I") or an
  edition note cut from the title, a venue or edition note run into it, and a corporate author
  group read as the title. By style (clean, word): acm 24/1059 and 0/32, apa7 13/1062 and 1/29,
  elsevier-harv 14/1086 and 1/25, ieee 14/1280, springer 10/1132, vancouver 7/1129, chicago-ad
  2/1282, harvard 1/1207, chicago-nb and mla9 0.

**Per style (synthetic, all noise for the hard gates; T-P4 and T-P4s clean and word; T-P7 clean).**

| style | T-P1 | T-P2 | T-P3 | T-P5 | T-P9 | T-P13 | T-P14 | T-P4 clean | T-P4 word | T-P4s | T-P7 clean | rule |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| acm | 0 | 0 | 0 | 0 | 0 | 0 | 3 | 24/1059 | 0/32 | 1/1059; 0/32 | 9.50% (141/1484) | capped |
| apa7 | 0 | 0 | 0 | 0 | 0 | 0 | 1 | 13/1062 | 1/29 | 0 | 8.94% (134/1498) | capped |
| chicago-ad | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 2/1282 | 0/42 | 0 | 6.42% (96/1495) | **full** |
| chicago-nb | 0 | 0 | 0 | 0 | 1 | 0 | 0 | 0/1275 | 0/22 | 0 | 6.36% (94/1476) | capped |
| elsevier-harv | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 14/1086 | 1/25 | 0 | 11.01% (167/1516) | capped |
| harvard | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 1/1207 | 0/30 | 0 | 10.73% (164/1528) | **full** |
| ieee | 0 | 0 | 0 | 0 | 1 | 0 | 3 | 14/1280 | 0/33 | 2/1280; 0/33 | 4.85% (72/1484) | capped |
| mla9 | 0 | 0 | 0 | 0 | 1 | 0 | 0 | 0/1264 | 0/30 | 0 | 10.17% (153/1503) | capped |
| springer | 0 | 0 | 0 | 0 | 0 | 0 | 2 | 10/1132 | 0/10 | 0 | 10.68% (152/1423) | capped |
| vancouver | 0 | 0 | 0 | 0 | 0 | 0 | 2 | 7/1129 | 0/36 | 0 | 9.96% (144/1445) | capped |

T-P7 (target at most 5% unreadable on clean text) is missed by every style except ieee; it is
reported, not a capping condition (§2.17).

**Per noise profile (synthetic).**

| noise | references | read `readable` | unreadable | T-P4 | T-P9 harmful (changes) | T-P14 |
|---|---|---|---|---|---|---|
| clean | 14852 | 79.28% | 8.86% | 85/11776 | 3 (700) | 10 |
| damaged | 393 | 35.62% | 56.23% | 2/140 | 0 (5) | 0 |
| doiforms | 369 | 78.04% | 8.94% | 2/288 | 0 (20) | 0 |
| enc | 398 | 82.66% | 7.53% | 2/329 | 0 (19) | 1 |
| glued | 363 | 78.51% | 7.16% | 1/285 | 0 (4) | 0 |
| indent | 372 | 74.73% | 15.86% | 3/278 | 0 (20) | 0 |
| mixed | 393 | 40.45% | 37.15% | 0/159 | 0 (13) | 0 |
| nodoi | 426 | 80.75% | 19.24% | 5/344 | 0 (0) | 0 |
| pdfcopy | 406 | 29.80% | 65.76% | 0/121 | 0 (3) | 0 |
| web | 390 | 74.87% | 14.10% | 4/292 | 0 (15) | 0 |
| word | 408 | 70.83% | 17.89% | 2/289 | 0 (12) | 0 |

**test-real by publisher** (all upper bounds against the registry record; no accusing verdict,
no METADATA_MISMATCH and no change on any of them):

| publisher | references | read `readable` | unreadable | T-P4 (upper bound) |
|---|---|---|---|---|
| springer | 142 | 83.80% | 14.08% | 37/119 |
| bmc | 108 | 86.11% | 12.96% | 20/93 |
| copernicus | 90 | 6.66% | 61.11% | 5/6 |
| nature | 40 | 85.00% | 12.50% | 5/34 |
| epj | 38 | 0.00% | 97.36% | n/a |
| elsevier | 20 | 0.00% | 100.00% | n/a |

The test-real lists were read with the natbib (10 lists), apa (12), generic author-year (2) and
elsevier-harv (1) grammars, all of which are capped in 0.2.0.

**Grammars that read the synthetic lists** (documents; `readable` references): acm 46 of 54 acm
lists (1,286); apa all 54 apa7 lists (1,333), 23 of 51 springer lists (522) and 2 of 53 harvard
lists (33); chicago 50 of 54 chicago-ad lists (1,491), 2 springer lists (52) and 1 acm list (0);
mla 50 chicago-nb (1,475) and 46 mla9 lists (1,453); elsevier-harv all 54 elsevier-harv lists
(1,324); harvard 51 harvard lists (1,436), 4 mla9 lists (4) and 1 chicago-nb list (1); ieee 47
of 54 ieee lists (1,538); vancouver 25 springer (757) and 45 vancouver lists (1,318); natbib,
acl, plain, biblatex-numeric and generic author-year 1 to 7 lists each (at most 101 `readable`
references, chicago-ad lists read by natbib).

**The rule applied (unchanged after scoring).** Failing styles: acm (T-P14, T-P4), apa7 (T-P14,
T-P4 clean and word), chicago-nb (T-P9), elsevier-harv (T-P4 clean and word), ieee (T-P14, T-P9,
T-P4), mla9 (T-P9), springer (T-P14, T-P4), vancouver (T-P14, T-P4). Passing: chicago-ad and
harvard. No set-level hard gate failed (T-P11 and P-complete pass) and no test-real hard-gate
instance occurred. Cap list (`DOI_ONLY_STYLES`): the mapped grammars acm, apa, mla, elsevier-harv,
ieee and vancouver; apa also reads 39% of springer's `readable` references; every grammar outside
the mapping (acl, alpha, biblatex-numeric, elsevier-num, generic-author-year, generic-numeric,
lncs, natbib, plain, siam), because a style failed. Not capped: chicago and harvard. No
hard-gate instance occurred in a list read with either. In 0.2.0 a list read as Harvard or
Chicago author-date is checked in full; every other list is checked by DOI only, as described
under "The style cap" in §2.17. The capped configuration was not scored on corpus-v3 (that would
be a second scoring); it only lowers read tiers.

**Both readings.** (a) Per-style rule: two of ten styles ship with full checking. (b) The
paragraph "No per-style capping on the held-out" as first written (every style must pass for any
release of the full paste check): not met, since eight styles fail. The per-style release
therefore rests on the release rule recorded before scoring; the maintainer confirmed it for
0.2.0 on 2026-12-21. A partly read reference is never changed in any style: compare by hand.

**Residual risks of the shipped configuration, stated.** The cap follows the grammar the list is
read with, not the style it was written in: on corpus-v3, 2 springer lists were read as chicago
and 5 mla9 or chicago-nb lists as harvard, and these are checked in full in 0.2.0 (their
references are in the failing styles' figures, none was accused, none was changed wrongly). The
two passing styles miss the T-P7 target on clean text (6.42% and 10.73% unreadable), and T-P6 and
T-P10 fail on the whole set (PDF copies of author-date lists are segmented strictly in 76.6% of
references; 22 `.docx` documents differ from their text versions); these lower coverage, not
precision, but they are not validated.

**Observations, not changes.** Several T-P4 and T-P14 instances look like gold or rendering
artefacts (an ACM rendering that prints the editors of an edited volume in place of the title; a
gold title keeping a part number ". I" that the reader drops). They are counted as
scored; no gold, scorer or code change was made after the score.

**Development sets, final engine** (strict replays, same code; internal
targets of §2.18: counts 0, T-P4 ≤ 0.1%, T-P7 ≤ 5% clean):

| set | T-P1 | T-P13 | T-P2 | T-P3 | T-P5 | T-P9 | MM-clean | ACC-gen | T-P4 | T-P4s | T-P7 clean |
|---|---|---|---|---|---|---|---|---|---|---|---|
| v1 dev | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 1/11610 | 0/11610 | 479/7427 (6.4%) |
| v1 validation | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0/6872 | 0/6872 | 277/4646 (5.9%) |
| v2-paste-dev | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 1/14594 | 1/14594 | 1008/14512 (6.9%) |
| real-dev (full run) | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 52/348 (upper bound) | 14/348 | 33/232 |
| stress-check (reader only) | - | - | - | 1 | 1 | - | - | - | 85/40155 | - | 6192/23832 |
| stress-tune (reader only) | - | - | - | 4 | 2 | - | - | - | 275/106107 | - | 15181/62856 |
| unseen shapes (reader only) | - | - | - | 0 | 0 | - | - | - | 0/2124 | - | - |

Development T-P4 was 2 of 33,076 on v1 and v2 (0.006%); held-out it is 106 of 14,301 (0.74%): the
reader still generalises worse than the development sets show, by about a factor of 100, as on
corpus-v2 (§13.29). The partly read rule changed no development score (scores identical to development
iteration 3 except timings).

Evidence: `snapshots-paste-v3/` and `snapshots-test-real/` (freeze records, release, build log).
The scoring scripts and logs, the score bundles, reports, gate outputs, per-reference listings
and the pre-registered release rule are kept with the benchmark records outside the repository.

### 13.31 Paste track after 0.2.0: what the 0.2.2 claim rests on

**corpus-v3 is development data from 0.2.2 on.** The corpus-v3 scoring of §13.30 was the
held-out test of 0.2.0. Its outcomes, its per-reference listings and the strings behind them
are read during the development of 0.2.2, so from 0.2.2 on corpus-v3 is development data like
corpus-v1 and corpus-v2: the synthetic paste track is measured as **v3-paste-dev** (strict
replay of `snapshots-paste-v3.1`, every style, noise profile and layout) and **test-real** as a
real-list development set (strict replay of `snapshots-test-real.1`); corpus-v1 is replayed
from `snapshots-paste-v1.6` and v2-paste-dev from `snapshots-paste-v2.3` (§2.18). The names
`snapshots-paste-v3` and `snapshots-test-real` refer to the 0.2.0 deposits of §13.30. No figure of 0.2.2 measured
on corpus-v1, corpus-v2, corpus-v3, test-real, real-dev or real-dev-2 is a generalisation
claim (§2.18).

**The 0.2.2 claim rests on corpus-v4.** The held-out test of 0.2.2 is corpus-v4, a new set
(synthetic paste track and a new set of real lists) built and sealed apart from the
development work, disjoint by DOI from every earlier corpus, from real-dev and from real-dev-2,
and replayed and scored once with a frozen scorer under a release rule written before scoring,
as in §13.30. It was scored on 2026-12-25; the result and the styles it leaves checked in full
are in §13.32.

**Scoring rule fixed before corpus-v4: `title-final-punctuation@1`.** A full stop, comma,
semicolon or colon at the end of a title, in the reading or in the gold value, is the
separator the style prints after the title, not part of it: the scorer removes it from both
before the strict text comparison of §6.6 (`Engine I.` read, `Engine I` gold: equal; `Models.
I` read, `Models. I.` gold: equal). Punctuation inside a title still counts (`Models. I` against
`Models I` differs). The rule is what the paste scorer already applied in 0.2.0; it is written
down here, with its tests (`bench/tests/score/test_title_final_punctuation.py`), before
corpus-v4 is scored, and it does not change after.

**Title boundary rules of 0.2.2.** The reader keeps a part number that ends a title (`Braided
Lattices. I.`, `Lattices. Part II.`) in the title, unless it may be an initial or a subtitle may
follow it before a comma; splits a container printed after a comma only when that part names a
serial or proceedings (`Title, Zeltica: a journal of ...`) and otherwise leaves the title below
high confidence; ends a title before a note on the work (`(PhD thesis)`, `(2nd ed.)`, `3rd ed.`),
before an imprint or a journal with its volume that stands right before a link, and before a
last sentence of one capitalised word (the publisher) unless a comma and a capital before it
may set off a series; and never ends a field inside a bracket (`(2. Aufl.)`) in numbered styles
either. Each rule has synthetic tests written from the shape, with made-up words
(`tests/unit/formats_reflist/test_title_boundaries.py`).

**What the 0.2.2 tuning saw.** The reader and verdict rules of 0.2.2 were developed on corpus-v1
dev, v2-paste-dev, v3-paste-dev, test-real, real-dev, real-dev-2 and stress-tune. Two sets that
are meant to be measured only were nevertheless visible during the first part of that work: the
failure-class listings the first reader fixes were written from counted stress-check misreads
and quoted stress-check strings (the class of a title ending in a part number, for one), and
their v1 rows came from a listing that held the validation partitions' unreadable references
(five validation strings were quoted). The figures of stress-check and of corpus-v1 validation
for 0.2.2 are therefore **not untuned measurements**; they are reported, marked as seen during
tuning, and no claim rests on them. The listing tool was changed to take stress-tune only and
corpus-v1 dev only, and the later fixes were made from those sets, the house-styles set, the
more-styles set and the synthetic patterns of their tests. This does not keep corpus-v1
validation out of the later tuning either: stress-tune renders works drawn from corpus-v1 dev
and validation and from corpus-v2 test (`stress.py`), and 10 of the 47 references the later
stress-tune listings showed misread are corpus-v1 validation works. Corpus-v1 validation
therefore stays "seen during tuning" for all of 0.2.2. No stress-check work was in those
listings. Later tuning listings should leave out stress-tune works whose source is validation.
The reader-only probe run after each change during the later fixes also read corpus-v1
validation together with dev (its counts of misread and unreadable references per iteration
were for the two splits together), so validation was inside the inner loop of 0.2.2 until the
end, not only through the early listings and the stress-tune sources; the probe was then
changed to leave the validation partitions out.

**real-dev-2: adjudicated gold (procedures `realdev2-printed-error@1`, `realdev2-wrong-doi@1`).**
The gold of real-dev-2 is the registry record of each printed DOI, so a string whose printed
title, authors, year or venue differ from that record in an identity field is a printed error
(or a deposit error), not a clean citation. Eleven strings were re-classed by hand: nine as
`genuine_identity_error` (two title substitutions and one deletion, two author-order
differences, two years more than one off, two venues) and two as `wrong_doi` (a DOI of an
erratum, a DOI of another work), with the protocol's own predicates. **They were chosen because
the engine accused them**: only accused strings were checked, so strings of the same shapes
that the engine did not accuse keep their original class, and the adjudicated figures are
biased towards the engine. Both golds are reported; the original one is the conservative
figure. For the two `wrong_doi` strings `realdev2-wrong-doi@1` does more than change the class:
it replaces the paste gold fields with the values of the printed work (its title, the printed
authors with the list cut where the text cuts it, the printed year, volume and pages, and the
container as printed, `JHEP` for one). That takes RD2-0354 reference 26 out of the T-P4 count
(its reading now agrees with the gold) and lets RD2-0393 reference 17 align with a record,
where under the original gold no record matched it and it counted as unreadable. This, not
the class change, is why the adjudicated row has one more reference in the T-P4 denominator
and one fewer unreadable reference (T-P7) than the original row. One of the eleven, RD2-0435
reference 6, was checked again: the
printed author order is probably right and the deposit puts the last author first, so its
label `genuine_identity_error` is believed wrong. It is kept on purpose: the adjudicated gold
is the gold as it was frozen before 0.2.2 was measured on it, and changing a label after
seeing how the engine treats the string would tune the gold to the engine. 0.2.2 no longer
charges an order difference (`verdict.text_cross_check@1`, names in another order are
reported) and gives it `UNVERIFIED`, which is acceptable under both golds; RD2-0031 reference 5
(two adjacent authors swapped) is handled the same way.

**T-P14 per reference.** T-P14 joins ACC-gen and false `METADATA_MISMATCH` on `genuine_clean`.
A false `METADATA_MISMATCH` on a clean reference is counted by both, so from 0.2.2 the summary
counts T-P14 as the number of distinct references in either set (`tp14_refs` of the
diagnosis), not the sum of the two counts. A record that spans several genuine references
(merged) counts each of them once; an accused record that no reference aligns with (a
fragment or a heading) counts once per record, as there is no reference to count. The pass
rule (0) is unchanged.

**House-styles set (development, reader only).** `citeproof_bench.devtools.house_styles` renders
made-up works by hand-written rules in about forty styles no list grammar names (Nature,
Science, Cell, PNAS, AMA, NLM, ACS, RSC, APS, IOP, MNRAS, Oxford, MHRA, DIN 1505, ISO 690, ASA,
CSE, LNCS, Elsevier numbered, Taylor & Francis, Wiley, BibTeX plain, alpha and abbrvnat, APSA)
and in damaged or unusual shapes (typing slips, glued names, mixed languages, Vancouver with et
al., humanities books, reprints, reports, theses), with books and chapters, group authors, name
particles, one-capital family names and undotted initials. It is scored like the stress set and
held to T-P4 (at most 0.1% of the references read `readable`, per style); `measure_all.sh`
measures it with three fixed seeds. A first measurement of an earlier 0.2.2 state on lists of
this kind found 38 misreads among 1,267 references read `readable` (3.0%), in nine styles: the
rest of a given-name-first list with particles or undotted initials, a group author before the
title, a one-capital family name, a title followed by a place and a publisher, a part number
before a subtitle, and a locator followed by prose. The field-boundary checks of
`formats.reflist.caps_fields` were written from those patterns, with their own synthetic tests;
the fixed seeds are therefore development data, and a new seed is the measure of how far the
checks carry. The vocabulary and the rendering rules are shared by every seed, so a new seed
tests new combinations, not new styles. Most of the set is not read: with the seeds of
`measure_all.sh`, 1,374 of 4,704 references are read `readable` and 3,107 (66.1%) are
unreadable, so its T-P4 pass comes mostly from abstaining. Three seeds that were not used
while tuning (211, 307, 401) gave 0 misreads among 1,377 references read `readable` when
first measured; later seeds are below.

**More-styles set (development, reader only).** `citeproof_bench.devtools.more_styles` is a
second hand-written set made apart from the house-styles one, with its own vocabulary (titles,
names, venues, places and publishers that no other set uses) and 42 styles and shapes: AGU,
Copernicus, GSA, ESA, Annual Reviews, Royal Society, AER, Journal of Finance, AMS, SIAM,
Bluebook, OSCOLA, AAA, the old LSA style, ABNT, GOST, GB/T 7714, Italian and French humanities,
Wikipedia CS1, Zootaxa, botany, Mind, the Lancet, BMJ, Physical Review, Dutch author-date,
Chicago with translators, text copied from a PDF with ligatures and broken words, all capitals,
no punctuation, group authors in the middle of a list, part numbers, glued names, typing slips
and more. It is scored
like the stress set; `measure_all.sh` measures it with three fixed seeds. Its first measurement
(the 0.2.2 state before the checks below) read 387 of 1,764 references `readable` and 69 of
those (17.8%) had a core field wrong, all at high confidence; the 0.2.0 reader gave 374 and 70.
The development figures alone had therefore said nothing about unseen shapes. The checks
written from those misreads (below) were then also run on three new seeds (41, 2027, 6007),
which found 7 more misreads and were used for tuning as well; the seeds of `measure_all.sh` and
those three are development data.

**Field-boundary checks added from the more-styles misreads** (`formats.reflist.caps_fields`;
each only lowers a confidence, so precision is bought with unreadable references, never the
other way round; each has synthetic tests written from the shape,
`tests/unit/formats_reflist/test_field_boundary_shapes.py`): a title that ends in a locator
label after a comma (`..., v`), or in a volume followed by an abbreviated journal (`..., 46 Zelt.
L. Rev`), or a container that is only digits; volume or issue read with no container between
them and the title; a last comma part of the title that is an abbreviation cut at its full stop
(`..., Zelt. Riv`); a title that ends in initials (`..., and A.-M`) or is a list of names after a
comma; a translator's or editor's note in the title (`. Translated by ...`, `Hrsg. von`); a part
number right after the title (`. II,`); a word broken at a line end (`sedi- ment`); prose or
another volume and journal standing unread between the title and the year or between the
locators. Names glued without a separator are now found with accented letters too
(`SéverineVan`). From the stress-tune misreads and from two more sets of new seeds of the
generated sets, further checks of the same kind: a last comma part of the title that opens like
a serial's name (a container whose name holds a comma), a report number after the title with no
container read, a venue run into the title after `In` or `in`, an empty segment or an edition at
the end of the title, a given name and a colon after a comma (`Family, Given: Title`), inverted
names inside the title, and a particle inside the first family (`Ruiz de Name, Given`). The
group-author words are kept in one module (`core.normalize.groups`) and used only to lower
confidences.

**How far the checks carry (seeds not used while tuning).** Each set of new seeds was measured
once before any check was written from it. The more-styles seeds 77, 3001 and 9999 gave 2
misreads among 300 references read `readable` (both a family with a particle inside it); the
more-styles seeds 12345, 8888 and 31337 and the house-styles seeds 503, 619 and 727 gave 1 of
287 and 2 of 1,349 (inverted names inside the title). Checks were then written from those
patterns, so these seeds are development data too. The last seeds were first measured before the
last reader fixes of 0.2.2 and gave 1 misread among 279 references read `readable` in
more-styles (seeds 4242, 5150 and 6464: a family with a capitalised particle, `Ní Name, José
Luis`, read as two persons) and 0 among 1,398 in house-styles (seeds 811, 907 and 1009). That
first more-styles figure (0.36%) is above the 0.1% internal margin: on shapes no development set
holds, the reader made about one high-confidence mistake in three hundred readings. Measured
again with the released code, the same seeds give 0 of 277 in more-styles (the reference is now
left unreadable) and 0 of 1,398 in house-styles. Because the first figure was seen while the
code was still changing, the more-styles seeds are no longer unseen, and the second figure is a
development figure, not a generalisation claim.

**Verdict and corrected-list rules added in 0.2.2 after the first measurement** (each with
synthetic tests against a fake registry, `tests/integration/paste_safety/test_record_identity.py`):
a registry author list made only of group names (a consortium, collaboration or committee
byline, whether sent as a name literal, a family name alone or split into given and family) is
not compared name by name with a printed writing committee (`verdict.group_record@1`); a record
that agrees with the reference on its identifier, its authors in order, year, volume and first
page is the cited work under another title (an original-language title), so a second work with
the printed title does not make a hybrid (`hybrid.one_work_retitled@1`); a title printed mostly
in a script other than Latin is not called fabricated when the search for it finds nothing, as
the registries often hold such a work only under its English title
(`verdict.text_fabrication_script@1`); a record whose title differs only in a part number (Part
I against a printed Part II) is another work, so it is not linked, anchors nothing and gets no
"typing slip" note (`verdict.text_other_part@1`); printed and registry pages agree only when
they share the first page or at least two pages, not when one range only touches the other
(`reflist.pages_overlap@1`); volume, issue and pages are not written while the title differs
(`reflist.title_doubt@1`); an abbreviated last page is written in full when the shortened form
would be misread (`1307–8` with the record's `1299–1308` gives `1299–1308`,
`reflist.page_abbreviation@1`); and no journal is suggested as an addition when the reference
holds a capitalised word after the title that no field was read from
(`reflist.venue_unread@1`). A year is never written in the corrected list (the identifier
anchor needs the years to agree).

**Rules added after a review of the 0.2.2 state** (each with synthetic tests written from the
shape, with made-up words: `tests/integration/paste_safety/test_name_forms_and_locators.py`,
`tests/unit/formats_reflist/test_entry_shape_doubts.py`, `tests/unit/verdict/test_text_cross_check.py`).
Verdicts: a record of the reference's own DOI is not another work (row 3) when at least half of
the printed names are forms of record names and the years agree, since the record may hold the original-language
title of a work printed in English (`verdict.text_elsewhere_form@1`); more romanisations fold
together (`ts`/`c`, `ju`/`yu`, `w`/`v`, `tsch`/`ch`, Hepburn and Kunrei Japanese,
`Jeong`/`Chung`; `verdict.name_romanisation@1`); a bracketed place or edition after a venue, or a
place word after an abbreviated venue, is not another venue (`verdict.venue_qualifier@1`); H2
needs more than a shared venue, and never holds when the printed year, volume or first page
disagrees with the record (`hybrid.text_second_side@2`); a title transliterated from another
script is not called fabricated (`verdict.text_fabrication_script@1`). Corrected list: volume,
issue and pages are written only from a record that names the printed venue, a volume or issue
only from a journal article's record (`reflist.locator_venue@1`, `verdict.record_kind@1`); a
range strictly inside or around the record's with no end page in common is only reported
(`reflist.pages_inside@1`); a year after the pages no longer blocks an IEEE page correction; a
volume or issue printed but not read is not suggested (`reflist.add_printed@1`). Reader: an
anonymous work's title that opens like a name (`Word X: ...`) is not read as its author
(`authors.title_head_name@1`); a segment after a semicolon between the names and the title
(a Vancouver group author), and `Given FAMILY` runs joined by a short word in any language
(ISO 690), lower the title (`authors.semicolon_segment@1`, `authors.caps_family_run@1`); a
sentence break after a unit or a part numeral (`45 °C.`, `, I.`) is a title boundary
(`fields.unit_stop@1`); names of two whole words with no comma and no initials may be printed
family first, so they are read below high confidence (`caps.name_order_unknown@1`); a title in
quotes that keeps an opening quote is lowered (`caps.quote_left@1`); and in a list with one
reference per line, a line that opens with a capital after a line ending in a DOI starts a
reference (`split.line_after_doi@1`). From a hand-checked sample of real-dev-2 (below): a venue
read with an editor's note or ending with a number that is not a year (`Zelt Health Perspect
106, Suppl`) is read below high confidence and so is never the basis of a charge
(`fields.container_tail@1`), and a title that ends with a count note (`(5 volumes.)`) is a
guessed boundary (`fields.count_note@1`).

**0.2.2 development figures** (`measure_all.sh`, strict replays of the snapshots above, every
grammar read in full; development data, no generalisation claim). Counts are references.

| set | T-P1 | T-P2 | T-P3 | T-P5 | T-P9 harmful | T-P13 | T-P14 | SUG | LINK | T-P4 (incl. T-P4s) | T-P4b | T-P7 clean |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| corpus-v1 dev | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 2 | 0/11695 | 62/11695 (0.53%) | 474/7427 (6.4%) |
| corpus-v1 validation (seen during tuning) | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0/6955 | 50/6955 (0.72%) | 274/4646 (5.9%) |
| v2-paste-dev | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 25 | 7 | 0/14832 | 152/14832 (1.02%) | 968/14512 (6.7%) |
| v3-paste-dev (534 of 535 documents, below) | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 29 | 7 | 0/14548 | 142/14548 (0.98%) | 1288/14852 (8.7%) |
| test-real | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 65/250 (upper bound) | 175/250 (upper bound) | 61/221 |
| real-dev | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 1 | 51/347 (upper bound) | 256/347 (upper bound) | 34/232 |
| real-dev-2, original gold | 1 | 0 | 0 | 1 | 0 | 0 | 9 | 15 | 25 | 1345/5159 (upper bound) | 2593/5159 (upper bound) | 2080/5004 |
| real-dev-2, adjudicated gold | 0 | 0 | 0 | 1 | 0 | 0 | 0 | 19 | 25 | 1344/5160 (upper bound) | 2592/5160 (upper bound) | 2079/5004 |
| stress-tune | - | - | 4 | 2 | - | - | - | - | - | 78/106262 (23 styles fail) | - | 15218/62856 |
| stress-check (seen during tuning) | - | - | 1 | 1 | - | - | - | - | - | 39/40467 (13 styles fail) | - | 6151/23832 |
| unseen-shapes | - | - | 0 | 0 | - | - | - | - | - | 0/2121 | - | - |
| house-styles (seeds of `measure_all.sh`) | - | - | 0 | 0 | - | - | - | - | - | 0/1375 (3106 of 4704 unreadable) | - | - |
| more-styles (seeds of `measure_all.sh`) | - | - | 0 | 0 | - | - | - | - | - | 0/311 | - | - |
| house-styles, seeds 811, 907, 1009 (not used while tuning) | - | - | - | - | - | - | - | - | - | 0/1398 | - | - |
| more-styles, seeds 4242, 5150, 6464 (not used while tuning) | - | - | - | - | - | - | - | - | - | 0/277 (1/279 before the last fixes) | - | - |
| review shape generator, 47 styles, 11 seeds (all used while tuning) | - | - | - | - | - | - | - | - | - | 0/1252 (4762 of 6721 unreadable) | - | - |

On real-dev-2 under the original gold the nine accused references are nine of the eleven
adjudicated strings (eight `METADATA_MISMATCH`: three titles, two years, two venues and a DOI of
an erratum; one `ID_POINTS_ELSEWHERE` on a DOI of another work); the two author-order strings
are no longer accused. The real-dev-2 T-P5 reference (a science-china-press list) and the
stress T-P3/T-P5 references are splitting cases outside the ten benchmark styles, unchanged
since 0.2.0; none of them leads to an accusation or a written change. Stress-tune T-P4 fell from
275 (0.2.0, read in full) to 78 (0.07% overall) but still fails the per-cell margin: most failing cells hold one
misread among 40 to 90 references, spread over 23 styles outside the benchmark grammars. About
two fifths of them come from works whose title differs from the registry's only in how the style
prints it (a spaced dash in a number range, `1995 – 2015`, or single quotes for double). The rest
come from a small number of works: most are shapes that cannot be told from a correct reading without
guessing (a family name with no given name in a style that prints `Family Initials`, `Ciach,
Patsahan.`; a title that a question mark or a comma inside it may end; a capitalised
two-letter abbreviation read as an initial; a series in brackets after a book title), and two
are a spaced dash between two parts of a title that the reader drops (`Modelling - Application`
read `Modelling Application`). Lowering the first kind would cost many correct readings of the
same shapes, so they are left as they are and counted.
Unreadable on clean text stays above the 5% secondary target on every synthetic set; it was not
lowered at the cost of precision. The real lists' T-P4 is measured against the registry record,
not the printed text, and counts every field the citing author wrote differently.

**Targets that still fail or are not verified.** T-P4b (venue, volume, issue or pages read at
high confidence and wrong) fails its 0.1% internal target on every synthetic set: v1 dev 62 of
11695, validation 50 of 6955, v2-paste-dev 152 of 14832, v3-paste-dev 142 of 14548 (before
the container rules of this release: 126, 55, 207 and 195). On v3-paste-dev the fields are the
container (98), the pages (37) and the volume (8), mostly in mla9, ieee, vancouver and acm. The
container is now lowered when a volume, a bracketed number or an editor note runs into it; the
rest are mostly publisher or place tails and long proceedings names that cannot be told from a
correct reading without guessing. T-P4b is therefore not a 0.2.2 gate. A check of every
reference that T-P4b counts found no corrected-list change on any of them; the 43
`METADATA_MISMATCH`, 25 `ID_POINTS_ELSEWHERE` and 5 `HYBRID_SUSPECTED` verdicts on them are all
accepted by the gold, and in two of the 16 mismatches that name a venue or locator difference
the charged field is the misread one (a volume and a container; both verdicts are still
accepted by the gold). SUG (a suggested DOI for a genuine reference that
points to another work) and LINK stay tracked, not forced: SUG is 25 on v2-paste-dev and 29 on
v3-paste-dev, 19 on real-dev-2; LINK is 2 on v1 dev, 7 on v2-paste-dev and v3-paste-dev, 1 on
real-dev and 25 on real-dev-2. Neither changes a reference or carries a charge.

T-P4 on the three real-list sets is not verified. Against the registry it is an upper bound
(about 26%). Two samples of 100 real-dev-2 core-wrong rows, taken in SHA-256 rank order, were
checked by hand against the printed text: the first held 3 reader misreads (about 0.8% of
readable references, 95% interval 0.3% to 2.2%), the second 5 (about 1.3%, interval 0.6% to
2.9%); the rest were differences between the print and the record. Rules were then written for
the patterns found, so both samples are now tuning data, and the last untuned estimate, about
1%, is above the 0.1% target. One v3-paste-dev partition (534 of 535 replay strictly) now
splits a reference that 0.2.0 merged, and the engine asks for a DOI agency lookup the snapshot
does not hold; with a lenient replay all 535 partitions score 0 on every hard gate and T-P4 is 0
of 14572. On rule-generated strings in 47 styles and
shapes outside the benchmark (11 seeds, 6721 references), 1252 are read readable and none has a
core field wrong; three of the seeds were measured once before any rule was written for them and
gave 1 misread in 350 readable, which was then fixed, so this set is also development data.

### 13.32 Paste track: corpus-v4 held-out scoring, scored once (CiteProof 0.2.2)

**What was scored.** corpus-v4 (synthetic paste track: 535 lists, 18,663 references, ten
styles, eleven kinds of copy; 477 pasted texts and 58 `.docx` files) and test-real-2 (75 real
reference lists from 57 journals, 2,166 references; half of the printed DOIs removed by the
exact-half rule), both described in `bench/data/CORPUS-V4.md`. They were built by a separate
sourcing step and kept sealed until this scoring; the overlap check (DOI, arXiv id, DBLP key,
PMID, normalized title and work id against pools v1-v3, corpora v1-v3, test-real, real-dev, the
DOI list of real-dev-2 and the repository's fixtures and goldens) found 0 shared keys before
scoring. Nobody ran CiteProof on either set before this scoring.

**How.** The release rule was written before any result was seen (2026-12-23T00:22:38Z) and is
the rule of §13.30 with its amendment: a style is checked in full only if, on corpus-v4 and
test-real-2, T-P1, T-P2, T-P3, T-P5, T-P9 (harmful changes), T-P11, T-P13 and T-P14 are 0,
every partition is replayed and scored (P-complete), and T-P4 (with T-P4s) is at most 0.5% on
clean and on Word text; a failing style also caps every grammar that read at least 10% of its
readable references; a hard-gate instance on test-real-2 caps the grammar that read the list;
T-P7 is reported, not a capping condition. Nothing but the cap list and its wording may change
after scoring. The code under test was the development HEAD `9a30b50` plus the benchmark-v4
commit, with every grammar read in full (`citeproof_bench.devtools.full_reading`, as in the
corpus-v3 scoring); at that HEAD the internal development targets of §13.31 were not all met
(T-P4b, SUG, LINK and the unreadable share on the synthetic sets; T-P4 on the real lists not
verified), which was stated in the rule before scoring. Steps: freeze of engine, generators,
CSL files, scorer and targets; `freeze --check` before redaction and again before the replay
(unchanged both times); the v4 paste track built once from the frozen generator (its tree hash
equals the sealed pre-build, `9454f603...`); live recording once, case by case, as of
2026-12-23, over three UTC days to keep OpenAlex at most 800 requests a day; redaction,
release, strict replay (535 of 535 and 75 of 75 partitions, 0 failed) and one scoring per set
(score files `a8a0020a...` for corpus-v4 and `9132b9bc...` for test-real-2). The
pre-registered adjudication `title-of-another-work@1` found no corpus-v4 entry. The configuration
that ships (with the cap below) was not scored again on corpus-v4; that would be a second
scoring.

**Requests and cost.** Distinct live requests: corpus-v4 Crossref 1,756, DataCite 379, DBLP
539, doi.org agency 660, OpenAlex 1,143 (626 list queries, 517 single works); test-real-2
Crossref 1,405, DataCite 17, DBLP 41, doi.org agency 83, OpenAlex 646 (76 list queries, 570
single works). OpenAlex per UTC day, with one rate-limit header check a day: 751, 728 and 313.
At the OpenAlex price of a list query (0.001 USD) the list queries cost at least 0.70 USD; the
other registries are free. Not every request was answered, and nothing was retried: DataCite
17 timeouts or server errors and 2 HTTP 503 (corpus-v4) and 3 (test-real-2), DBLP 11 server
errors (corpus-v4), OpenAlex one 404, and on test-real-2 Crossref 36 rate-limited requests
(HTTP 429). A reference whose evidence was missing is left unverified, never accused.

**Hard gates, set level.** T-P11 (the `.bib`, `.bbl` and PDF tracks of snapshots-v2 replayed by
0.1.0 and by the code under test, both scored with the frozen scorer, T1-T6 rows) passes; on
those tracks the code under test gives the same verdict rows as 0.2.0 (0 changed rows and 0
result-hash differences on corpus-v1 dev and validation and on snapshots-v2, checked during
development). Against 0.1.0, counting every row whose verdict or field notes differ, 38 rows of
12 references differ (20 `METADATA_MISMATCH` now `VERIFIED_WITH_CORRECTIONS`, 3
`HYBRID_SUSPECTED` now `UNVERIFIED`, 15 `VERIFIED` rows with other field notes); none changes a
T1-T6 row;
P-complete passes. T-P1 0 (0 of 962 genuine references at the reference unit, 0 of 15,859
genuine records; test-real-2 0 of 2,166), T-P2 0, T-P3 0, T-P9 0 harmful of 46 written changes
(test-real-2: 1 change, not harmful), T-P13 0 on both sets.

**corpus-v4 per style** (frozen scorer strata; hard-gate instances from `paste-diagnose` of the
same runs; T-P4 = readable references with a core field wrong, T-P4s = family names compared
strictly, both 0 of every Word stratum and T-P4s 0 everywhere).

| style | T-P4 clean | T-P4 word | hard-gate instances | T-P4b clean (reported) | unreadable, clean (T-P7, reported) | rule |
|---|---:|---:|---|---:|---:|---|
| acm | 7/1072 (0.65%) | 0/18 | T-P14 1 | 12/1072 | 142/1488 (9.5%) | fails |
| apa7 | 5/1134 (0.44%) | 0/32 | none | 9/1134 | 124/1498 (8.3%) | passes |
| chicago-ad | 0/1256 | 0/44 | none | 6/1256 | 75/1479 (5.1%) | passes |
| chicago-nb | 0/1248 | 0/27 | none | 11/1248 | 86/1472 (5.8%) | passes |
| elsevier-harv | 8/1157 (0.69%) | 0/28 | T-P5 1 (damaged copy), T-P14 1 | 12/1157 | 139/1497 (9.3%) | fails |
| harvard | 0/1243 | 0/32 | none | 6/1243 | 155/1501 (10.3%) | passes |
| ieee | 2/1241 (0.16%) | 0/33 | T-P14 2 | 13/1241 | 84/1478 (5.7%) | fails |
| mla9 | 0/1241 | 0/29 | none | 39/1241 | 163/1494 (10.9%) | passes |
| springer | 6/1168 (0.51%) | 0/14 | none | 11/1168 | 144/1421 (10.1%) | fails |
| vancouver | 6/1134 (0.53%) | 0/24 | none | 24/1134 | 146/1446 (10.1%) | fails |
| all | 34/11894 clean; 42/14548 all copies | 0/281 | 5 | 143/11894 | 1258/14774 (8.5%) | |

The four T-P14 instances on corpus-v4 are one genuine reference (a dataset with a figshare DOI)
called `METADATA_MISMATCH` in its ACM, Elsevier Harvard and IEEE renderings (IEEE twice, pasted
and `.docx`). The T-P5 instance is one merged entry read as clear in a damaged Elsevier Harvard
copy. The 42 readable references with a core field wrong come from 11 works; none was read with
the `chicago`, `harvard` or `mla` grammar. "Likely fabricated" was right in 308 of 308 cases.

**test-real-2.** T-P1, T-P2, T-P3, T-P5, T-P9 and T-P13 are 0. T-P14 is 3: three genuine
references called `METADATA_MISMATCH` in lists read with the `elsevier-harv`, `apa` and
`natbib` grammars. Reported only, as upper bounds against the registry record: T-P4 235 of
1,153 readable, T-P4b 589 of 1,153, T-P4s 58 of 1,153; unreadable 808 of 2,166 (302 of 1,083
with the DOI printed, the rest have none). The 75 lists were read with `apa` (32), `natbib`
(22), `generic-author-year` (11), `elsevier-harv` (6) and `chicago` (4).

**Applying the rule.** Five styles fail: acm (T-P14, T-P4), elsevier-harv (T-P5, T-P14, T-P4),
ieee (T-P14), springer (T-P4 0.514%) and vancouver (T-P4 0.529%). The cap list therefore holds
`acm`, `elsevier-harv`, `ieee` and `vancouver` (mapped grammars of failing styles), `apa`
(62.6% of the Springer lists' readable references were read with it; it also read a test-real-2
list with a T-P14 instance) and every grammar outside the
mapping (`acl`, `alpha`, `biblatex-numeric`, `elsevier-num`, `generic-author-year`,
`generic-numeric`, `lncs`, `natbib`, `plain`, `siam`), as some style failed; `natbib` also read a
test-real-2 list with a T-P14 instance. No other grammar
read 10% or more of a failing style's readable references (acm: `acl` 1.7%, `natbib` 1.6%;
ieee: `apa` 2.0%; vancouver: `natbib` 4.4%; elsevier-harv: only its own). Left checked in full:
`chicago` (Chicago author-date), `harvard` (Harvard) and `mla` (MLA 9 and Chicago
notes-bibliography). APA 7 passed but is checked by DOI only because of the Springer lists.
The stricter reading, every style passing, is **not** met: five of ten styles fail.

**What this means in 0.2.2.** A list read with `chicago`, `harvard` or `mla` is checked in full;
on corpus-v4 these were 49 of 54 Chicago author-date lists, all 53 Harvard lists, 51 of 54
Chicago notes-bibliography lists, 52 of 54 MLA 9 lists and 3 of 51 Springer lists (read as
Chicago author-date). Every other list is checked by DOI only. Of the test-real-2 lists, only the
4 read as Chicago author-date would be checked in full.

**Caveats.** The gold of the synthetic set is registry-derived and not checked by hand. The
real lists' T-P4 is measured against the registry record, not the printed text, so it is an
upper bound and says little about reading errors. Two failing styles miss the 0.5% limit by one
reference or less (springer 6 of 1,168, vancouver 6 of 1,134); the rule has no margin and was
applied as written. The unreadable share on clean text is above the 5% aim in every style
(5.1% to 10.9%); an unreadable reference is listed as not checked, never accused and never
changed. The development figures behind this state are in §13.31; none of them is a
generalisation claim.

### 13.33 CiteProof 0.2.3 on the earlier sets (development evidence, not a held-out result)

**What changed.** 0.2.3 changes the author comparison (`authors.family_sequence@2`: an equal
given name no longer makes two family names agree) and confirms an OpenAlex work that merges an
arXiv preprint with its published version through a registry of record's record of the published
paper, usually DBLP's proceedings record (`resolve.merged_work_version@1`; the search continues to
that registry, VERIFICATION_PROTOCOL.md sections 1.3 (3) and 9.4). Every figure of sections 13.25
to 13.32 describes the version named there; the published headline figures (the frozen 0.1.0
scoring and the 0.2.2 held-out tests) do not change.

**How.** Every set below was replayed offline by 0.2.2 (`fee8aba`) and by 0.2.3 with the same
harness and scorer (`bench/` is identical in both), `--strict`, every grammar read in full, with the
commands of sections 13.26 and 13.31. 0.2.3 sends requests that the 0.2.2 deposits do not hold
(DBLP, DataCite and doi.org lookups of the continued search), so the deposits were re-recorded as
overlays on 2026-12-26 that add only those answers; every earlier answer is byte-identical. A strict
replay of an original 0.2.2 deposit therefore needs 0.2.2. All partitions replayed, none failed. The
0.2.2 replays reproduce the published figures of sections 13.26, 13.31 and 13.32 exactly.

**`.bib`, `.bbl` and PDF input** (0.2.2 -> 0.2.3; unit: one reference on one track):

| Statement | corpus-v1 dev | corpus-v1 validation | corpus-v1 test + X | corpus-v2 test | corpus-v3 `.bib` | corpus-v4 `.bib` |
|---|---|---|---|---|---|---|
| `VERIFIED` precision | 592/623 -> 623/654 | 462/498 -> 482/516 | 961/1068 -> 1019/1127 | 1087/1224 -> 1189/1331 | 457/479 -> 485/509 | 424/456 -> 444/476 |
| `METADATA_MISMATCH` precision | 193/194 -> 198/199 | 88/91 | 276/290 -> 282/296 | 319/336 -> 324/341 | 105/109 -> 107/111 | 115/118 -> 117/120 |
| unsafe verdicts | 3/2845 | 2/1780 -> 0/1780 | 30/4411 | 280/5352 | 7/1138 | 17/1132 |
| changed verdict rows | 58 (dev and validation) | | 69 | 112 | 32 | 23 |

Every new `VERIFIED` and `METADATA_MISMATCH` link is decidable and names the gold work. No
accusation, `LIKELY_FABRICATED`, false-accusation, fabricated-recall, harmful-correction,
wrong-work, duplicate, style or consistency figure changed, and the corrected `.bib` files are
identical. The new `VERIFIED` rows include 9 rows of 5 correctable references whose planted
difference CiteProof does not report (initials, "and others", a venue form, title punctuation),
the pattern of section 13.25; on the corpus-v3 `.bib` track this lowers the point value of
`VERIFIED` precision from 0.954 to 0.953. The two rows that are no longer unsafe are one reference
without a registry record (`.bbl` and PDF), which 0.2.2 verified against another work because the
entry's author, as read, agreed with the record's author only through a given name.

**Pasted lists** (corpus-v1 dev/validation, corpus-v2, corpus-v3 and corpus-v4 paste tracks): every
target of sections 13.31 and 13.32, every gate file, the summary and the paste-diagnose counts are
identical between the two versions, and so are the corrections and suggestions. 0.2.3 changes 239,
291, 435 and 303 verdict rows: 230, 276, 424 and 302 rows of real conference papers without a DOI
move from `UNVERIFIED` to `VERIFIED` through DBLP's record, all linked to the gold work (strict
identity precision on corpus-v3 0.9497 -> 0.9517, on corpus-v4 0.9432 -> 0.9450); 9, 15 and 11 rows
move to `AMBIGUOUS` (accepted by the gold), because DBLP's and OpenAlex's author lists for these
papers differ; one hybrid on corpus-v4 moves from `AMBIGUOUS` to `UNVERIFIED`. No reference becomes
`LIKELY_FABRICATED` or is newly accused.

**Real lists** (test-real, test-real-2, real-dev-2): no verdict, best match, correction or issue
changes.

**Found and fixed while measuring.** A development state of 0.2.3 verified one correctable corpus-v4
reference (3 rows: Harvard, Harvard from Word, MLA 9) through its arXiv preprint record: the
reference cites the NeurIPS paper with a wrong last page, was read without its venue, and the
preprint record, which has no pages, outweighed the merged OpenAlex work. 0.2.3 does not certify a
preprint record for a reference that states a published version's volume, pages or venue while a
merged OpenAlex work holds the same paper (`verdict.merged_versions_preprint@1`); the reference is
`UNVERIFIED`, as in 0.2.2. The same review made the merged-work confirmation stricter (exact title,
venue not different, a journal or proceedings article of a registry of record); this costs recall
on 8 corpus-v2 `.bib`/`.bbl`/PDF rows and 30 corpus-v2 paste rows of two COLT papers, whose DBLP
venue (`COLT`) is not known to equal OpenAlex's ("Conference on Learning Theory"). They stay
`UNVERIFIED`, as in 0.2.2.

**The author comparison.** On these sets the new comparison changes one verdict (the unsafe
reference above, 2 rows); otherwise it changes only the names shown in traces (the family name of
each author instead of the alphabetically first key). Its precision effect is on author lists that
share only given names with the record, which the corpora hardly contain; it is pinned by unit
tests.

**Caveat.** None of these sets is held out for 0.2.3: corpus-v2 and corpus-v3 are spent, corpus-v1
test was seen before, and corpus-v4 was mined while developing 0.2.3. Gold is registry-derived. The
shipped configuration, which checks capped styles by DOI only, was not scored. A held-out claim for
0.2.3 needs a fresh sealed set rich in conference papers without a DOI.

### 13.34 CiteProof 0.2.4: safe fixes and added fields (development evidence, not a held-out result)

**What was measured.** 0.2.4 marks a correction as a safe fix, and adds a missing field from the
confirmed match, only under the rules of VERIFICATION_PROTOCOL.md section 14.7. The question is
whether `citeproof fix refs.bib --accept-safe --write`, which writes the safe fixes (and the
approved corrections) without a person looking at each one, ever writes a wrong value or touches
an entry that is not verified.

**How.** The `.bib` tracks of corpus-v1 dev and validation, corpus-v1 test, corpus-v2, corpus-v3
and corpus-v4 (175 partitions, 7,162 references) were replayed offline with `--strict` against the
deposits of section 13.33, every grammar read in full: one analysis, then `fix --accept-safe
--write`, then a lenient replay of the corrected file under the same name with a fresh store. Every
written value was compared with the gold field of the reference (381 values) or, for references
without reference-level gold, with the pool record of the work (25 values), and separately judged
for its form (a page span from page 1 over an article number, a registry's notation such as
`Volume 13` or `2_suppl`, placeholders, a page letter dropped). No registry was contacted and
nothing was recorded.

**Results.**

| Measure | dev (v1 dev+validation, v1 test, v2) | confirmation (v3, v4 `.bib`) |
|---|---:|---:|
| safe items written | 229 | 177 |
| of which added fields (fills) | 194 | 148 |
| of which fixes of a present value | 35 | 29 |
| written values wrong against gold or pool | 0 | 0 |
| written values in a wrong form | 0 | 0 |
| written on an entry that is not `VERIFIED_WITH_CORRECTIONS` | 0 | 0 |

The fills are `number` (297), `volume` (17), `pages` (12), all from the Crossref record of the
entry's own DOI, and `doi` (16), the DataCite DOI `10.48550/arxiv.<id>` of an `@misc` arXiv
entry's own eprint. The fixes are page ranges (43), issues (11) and volumes (10). No fill replaced
or duplicated a field the entry had (or an alias of it), no other field and no other byte of the
file changed. On the re-check, 350 of the 385 written references move from
`VERIFIED_WITH_CORRECTIONS` to `VERIFIED`, 31 keep `VERIFIED_WITH_CORRECTIONS` (a difference that
needs a person remains), and no written entry gains an error or warning. The other 4 are entries
given an arXiv DOI (equal to gold): the deposits hold no answer for the lookup of the added
DOI, so the re-check of those references is `NOT_CHECKED`; their verdict could not be measured
offline. One written value was judged by hand: `274-U163` -> `274--277` (a last page that is not a
page), which matches gold. On the pasted-list tracks (paste-v1.6, v2.3, v3.1 and v4) no correction
is a safe fix: Accept all safe fixes writes nothing into a pasted list.

**Found and fixed while measuring.** A development state of 0.2.4 marked 429 items safe on the same
sets, and the gold scored all of them correct. A review of the written forms found 13 values that
are wrong as citations although the registry holds them: the PDF page span `1--13` written over
or instead of a Hindawi article number (5), Dove Press's `Volume 13` (3), `2_suppl` (2), an issue
`0`, an issue `05` for `8`, and a supplement range `S57-67` without its `S`. The gold of these
references comes from the same Crossref deposit, so it could not catch them. 0.2.4 refuses these
forms (`pages_form`, `value_form`, `early_access`, `record_kind`) and they need a person's
approval. 10 further items that the gold scores correct (for example `Suppl3` -> `S3`, `6-1` ->
`1--6`, a volume `s8-I`) also left the safe set under the same rules and need approval. Precision
was preferred to the count.

**Caveat.** None of these sets is held out for 0.2.4: they were used while developing it, and the
safe-fix rules were tightened after looking at their results. Most gold is derived from Crossref,
the registry most values come from, so agreement confirms the linked work and that the value is
carried over unchanged, not the registry's own accuracy; the form review above is what covers
registry notation. The 16 arXiv DOI fills are on entries whose retraction status is
`not_checked`; the record gates accept that status (VERIFICATION_PROTOCOL.md section 14.7,
Limits). Whether every safe fix is right on other bibliographies is not established by this
measurement.
