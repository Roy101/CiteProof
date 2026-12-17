# CiteProof benchmark data (data card)

This directory holds the frozen inputs and the built corpus of the CiteProof benchmark
(EVALUATION.md sections 2-4). Everything here is produced by `citeproof-bench` from
declared sources; no file is edited by hand.

## Layout

| Path | Content |
|---|---|
| `SOURCES.toml` | every source: URL, licence, attribution, retrieval date, SHA-256 of raw dumps |
| `sources_e.toml` | the published PDFs of suite E (fetched on demand, never committed) |
| `pools/genuine/*.jsonl` | genuine works per domain, with registry-derived gold fields and the citing record where one exists |
| `pools/names/surnames.jsonl` | US Census 2010 surnames (public domain), for synthetic authors |
| `pools/vocab/titles.json` | CC0 title templates and word lists for synthetic titles |
| `pools/probes/doi-ra.jsonl` | recorded doi.org/ra answers for every generated candidate DOI |
| `pools/logs/*.json` | what each sourcing run asked, skipped and received |
| `corpus/` | the built corpus: `manifest.json`, `gold/`, `cases/`, `schema/`, `derived/`, `review/` |
| `external/` | the converted Badalova & Mayr set (suite X) |

## Rebuilding

```bash
citeproof-bench build --deposit /path/outside/the/repository   # writes corpus/ and the PDFs
citeproof-bench verify                                          # hashes, schemas, splits, licences, rebuild
```

The build is offline. `--no-compile` skips the bbl and pdf tracks (no TeX Live needed);
the committed corpus was built with them, so a byte-identical rebuild needs the TeX Live
version recorded in `corpus/manifest.json`. Compiled PDFs go only to the deposit folder
with `deposit-manifest.json`; they are never committed.

Generated DOIs are checked against recorded doi.org/ra answers. A build that meets an
unanswered candidate writes `corpus/probe-requests.txt`; `citeproof-bench source doi-probes
--requests corpus/probe-requests.txt --raw DIR` records the answers (network, one request per
20 DOIs) and the next build uses them. The committed corpus has no pending requests.

## Purpose and limits

- **Evaluation only.** The class mix is designed, not sampled: the corpus says nothing
  about how often fabricated or erroneous references occur in real manuscripts.
- **Gold of genuine items is registry-derived and not yet human-verified.** Each genuine
  item carries `provenance.adjudication = "registry-derived, not human-verified"`. The 20%
  double-check sample (fixed by SHA-256 of the work id) is listed with landing-page links in
  `corpus/review/genuine-double-check.csv` for manual checking. No inter-annotator agreement
  has been measured.
- **Post-hoc adjudications.** `adjudications/*.jsonl` corrects gold labels found wrong by a
  declared mechanical procedure, without editing the corpus (whose tree hash and rebuild stay
  verifiable). Scoring applies each entry only if the gold row still has the recorded
  SHA-256. `unindexed-registry-probe.jsonl` (procedure `unindexed-registry-probe@3`,
  `citeproof-bench adjudicate unindexed`) reclassifies 11 `genuine_unindexed` items whose
  recorded Crossref answers contain a book record with the same title, author and year as
  `genuine_clean` (version 2 also took a later reissue when no record had the gold year; it
  reclassified 17). The procedure is post hoc (made after results were seen) and circular.
  Version 2 of the logs (`adjudications/CHANGELOG.md`) adds track-level entries
  (`identifier-visibility.jsonl`: an identifier error that the style does not print is not in
  the bbl/pdf reference), reviewed registry evidence (`registry-evidence-review.jsonl`),
  issue-level entries (`issues/*.jsonl`: add, remove or update one gold issue row, matched by
  its SHA-256) and extraction-gold entries (`extraction/*.jsonl`: one field of one extraction
  gold entry, matched by its previous value). Every accepted and rejected claim is listed in
  the change log with its evidence.
- **Known corpus defects (v1).** Related versions of one work (preprint and published) can
  fall into different splits, generator donors are not restricted to the item's split, the
  fake DOIs of `F` replace literal parts of real suffix patterns (impossible years, journal
  codes), and `W` has 63 DOI-mismatch items against a minimum of 100. A new corpus version
  fixes these (EVALUATION.md section 13.19).
- **Circularity.** Gold fields of genuine works come from Crossref, DataCite, PubMed, arXiv
  or DBLP, the same registries CiteProof queries. Agreement with these fields shows that
  CiteProof reads the registries correctly, not that the registries are right. Identity is
  anchored on the citing source's own identifiers where it has them, and organic differences
  between a citing record and the registry (corruption code `REAL`) are labelled separately.
- **Real names.** `F-REALAUTH` items and hybrids use real author lists, by definition of
  those classes. `F-TOTAL` and `F-RECOMB` authors combine Census surnames with random
  initials. Fabricated items are synthetic and labelled as such in the gold files; they must
  not be published outside the labelled benchmark.
- **Known biases.** English-heavy registry coverage; computer science (DBLP) and PMC/arXiv
  are over-represented; the physics pool has no items without a DOI; the humanities pool
  relies on Crossref-deposited reference lists of two CC BY journals and open-access book
  prefixes, because the DOAB and OAPEN APIs refused automated access when the pools were built.
- **Surface features.** `corpus/derived/leakage.json` lists, per gold class, the key
  pattern, field-name shares and entry-type shares of the reference-track entries. One
  formatter writes every class, but the classes are not identically distributed (for
  example, fabricated items are mostly journal articles); see EVALUATION.md section 2.15.

## Licences

Gold annotations: CC BY 4.0. Synthetic inputs (`.bib`, `.tex`, rendered `.bbl`): CC0.
Pool records keep the licence of their source, named per record (`licence`) and per source
in `SOURCES.toml`. The `.bst` styles are not vendored; only their output is distributed.
