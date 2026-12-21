# 01 — Prior Art: Bibliography Verification, Hallucinated-Reference Detection, Reference Extraction, Matching

*Research date: 2026-12-11. Project: CiteProof (LLM-free core engine).*

Evidence tags:
- **[VERIFIED-LIVE]**: observed by a real request made on 2026-12-11 (curl, User-Agent `CiteProof/0.1 (https://github.com/citeproof/citeproof)`, no email sent).
- **[VERIFIED-DOCS <url>]**: stated in official docs, the project README, or the paper itself (read 2026-12-11).
- **[UNVERIFIED]**: background knowledge, or a secondary-source claim I could not confirm.

Paper numbers come from the authors' own reports unless noted. Nobody has independently replicated them.

---

## 0. TL;DR for implementers

1. **The best algorithm for matching unstructured references is published and MIT-licensed.** It is Crossref's *Search-Based Matching with Validation* (SBMV). Its production code, including all thresholds, is in `gitlab.com/crossref/marple` (see §4.3). It uses no LLM. It reached P=0.981 / R=0.946 / F1=0.963 on 2,000 real reference strings. We should port it, or reimplement it faithfully, as our Crossref matcher and the baseline for our benchmark.
2. **Every current hallucination detector produces many false accusations.** In the only independent head-to-head test (Badalova & Mayr 2026, 104 references), the *best* tools still flagged **34 of 68 genuine references (50%)** as problematic (§2.1). This is the gap CiteProof should close. Use a conservative, evidence-carrying verdict taxonomy. Treat "not found" as *unverified*, never as *fabricated*. Calibrate against a pre-LLM baseline.
3. **The verdict should rest on identity-level failures.** These are: no record exists; the author list substantially mismatches; an identifier (DOI/arXiv) resolves to a *different* work ("identifier hijacking"). Year off-by-one, venue variants, and preprint-vs-published status should be *warnings or corrections*, not hallucination signals. RefChecker, the Phantom-References paper, and GPTZero all converge on this.
4. **Infrastructure has changed in 2025–2026 [VERIFIED-LIVE]:**
   - Keyless OpenAlex now shares a **$0.10/day budget per IP**.
   - DBLP's public search API returns an **anti-bot challenge page (HTTP 202)** to scripts.
   - Crossref's anonymous pool advertised **1 req/s, concurrency 1**.
   - Semantic Scholar `/paper/search/match` worked without a key.

   Design for offline snapshots and caching, and treat sources as optional.
5. **Extraction errors are the #1 cause of false positives in existing tools.** The causes are parsing PDFs with regexes and being sensitive to BibTeX formatting. Use GROBID (Apache-2.0, v0.9.1 as of Aug 2026) for PDFs. For `.bib`/`.tex` input, structured parsing removes most of this risk. That is a structural advantage we should exploit.

---

## 1. Landscape table

All GitHub metadata below is [VERIFIED-LIVE] via `api.github.com/repos/...` on 2026-12-11, except where marked.

| Tool | Kind | Lang | License | Last push | LLM needed? | Sources |
|---|---|---|---|---|---|---|
| **RefChecker** (markrussinovich/refchecker; PyPI `academic-refchecker` 3.1.21) | hallucination + metadata check | Py | MIT | 2026-12-09 | Optional for extraction; **required** for the hallucination stage | S2, OpenAlex, Crossref, DBLP, ACL Anthology (+ local SQLite snapshots) |
| **Hallucinator** (gianlucasb/hallucinator) | hallucination check | Rust (+Py bindings) | AGPL-3.0 per README (GitHub reports NOASSERTION) | 2026-09-23 | No runtime LLM documented | Crossref, arXiv, DBLP, S2, ACL, Europe PMC, PubMed, DOI resolver, OpenAlex, Open Library, optional SearxNG, offline DBs |
| **HalRef** (davidjurgens/hallucinated-reference-finder) | hallucination check, ACL-style PDFs | Py | MIT per README (GitHub reports no license) | 2026-04-17 | Optional, off by default | S2 → Crossref → DBLP → OpenAlex |
| **HalluCiteChecker** (yusuke1997/HalluCiteChecker; PyPI 0.1.2) | hallucination check, offline/CPU | Py | Apache-2.0 | 2026-07-06 | No | Local ACL Anthology, arXiv, DBLP; DeLFT (GROBID models) for parsing |
| **CheckIfExist** (Abbonato 2026, arXiv:2602.15871) | existence + metadata check (web) | JS/web | MIT (per paper) | repo not located [UNVERIFIED] | No | Crossref → S2 → OpenAlex |
| **HaRC** (PyPI `harcx` 0.2.0, Jan 2026) | `.bib` checker | Py | MIT | — | No | S2, DBLP, Google Scholar, Open Library |
| **bibCheck / biblio-ref** (Inist-CNRS) | ref validation + retraction | JS/Py web service | not shown | — | No | Crossref (token), DataCite, Problematic Paper Screener |
| **GPTZero Hallucination Check** | commercial | — | proprietary | — | Yes ("in-house AI agent") | web, Google Scholar, PubMed, arXiv, Crossref, DOI/URL validation |
| **CiteCheck** (arXiv:2605.27700) | research system | — | — | — | Yes (LLM verifier) | arXiv, Crossref, S2, OpenAlex, web |
| **rebiber** (yuchenlin/rebiber) | arXiv→official BibTeX normalizer | Py | MIT | 2026-12-07 | No | Bundled DBLP + ACL Anthology dumps, optional live DBLP |
| **betterbib** (texworld/betterbib; PyPI 8.0.2) | sync/format/lint `.bib` | **Rust** | **Proprietary** (PyPI license field = "Proprietary"; README requires a TeX World license key) | 2026-11-10 | No | OpenAlex, DOI resolver, Crossref, DBLP, PubMed |
| **bibtex-tidy** (FlamingTempura/bibtex-tidy) | formatter/deduper | TS | MIT | 2026-12-05 | No | none (offline) |
| **CiteAssist** (gipplab/citeassist) | preprint citation/BibTeX generation | Node | MIT | 2026-09-23 | No | — |
| **Zotero retraction check** | retraction alerts | — | AGPL (Zotero) [UNVERIFIED] | — | No | Retraction Watch (DOI/PMID only) |
| **scite Reference Check** | retraction/"supported/disputed" | — | commercial | — | ML classifiers | scite's own index |

Extraction/parsing tools:

| Tool | License | Status | Notes |
|---|---|---|---|
| **GROBID** (grobidOrg/grobid, moved from kermitt2) | Apache-2.0 | latest release **0.9.1, 2026-08-04**; pushed 2026-12-11 [VERIFIED-LIVE] | Best out-of-the-box parser in Tkaczyk 2018 (F1 0.89) |
| **DeLFT** (kermitt2/delft) | Apache-2.0 | active (2026-12-08) | Python re-implementation of GROBID's deep models; used by HalluCiteChecker |
| **biblio-glutton** (kermitt2/biblio-glutton) | (no SPDX reported) | active (2026-10-20) | Self-hosted matching service for GROBID consolidation |
| **CERMINE** (CeON/CERMINE) | **AGPL-3.0** | **last push 2022-06-30** (stale) | F1 0.83 out of the box (Tkaczyk 2018) |
| **AnyStyle** (inukshuk/anystyle; gem 1.6.0) | BSD-2-Clause | last push 2025-05-11 | Ruby CRF (Wapiti) parser + finder; trainable |
| **refextract** (inspirehep/refextract; PyPI 1.1.7) | **GPL-2.0** | active (2026-10-24) | HEP-focused; depends on `pdftotext`; no local macOS install |
| **Neural ParsCit** | — | repo not located via API (GitHub search was rate-limited) [UNVERIFIED] | Per the CiteAssist paper, it doesn't capture date/journal |
| **Science Parse** (allenai/science-parse) | Apache-2.0 | last push 2024-05 | effectively unmaintained |

---

## 2. Hallucinated-reference detectors in depth

### 2.1 Independent evaluation: Badalova & Mayr (2026)

"Detecting Hallucinated and Suspicious Citations: What Current Tools Can and Cannot Do", arXiv:2607.22693v3 (7 Dec 2026), accepted in *Quantitative Science Studies*. [VERIFIED-DOCS https://arxiv.org/abs/2607.22693]. I read the full PDF text.

- **Test set:** 104 manually verified references from 3 documents. 68 are genuine and 36 are problematic: wrong titles, mismatched authors or venues, unresolved or incorrect DOIs, unverifiable items, and inconsistent publication status.
- **Dataset:** public on Zenodo, `doi:10.5281/zenodo.24762550`. **Use it as an external test set.**

Results (Table 4 of the paper):

| Tool | TP | TN | **FP (genuine refs flagged)** | FN | Recall | FP rate |
|---|---|---|---|---|---|---|
| CheckIfExist | 31 | 34 | 34 | 5 | 0.86 | 0.50 |
| HalluCiteChecker | 18 | 48 | 20 | 18 | 0.50 | 0.29 |
| Hallucinator | 30 | 41 | 27 | 6 | 0.83 | 0.40 |
| HalRef | 27 | 18 | 50 | 9 | 0.75 | 0.74 |
| RefChecker | 34 | 34 | 34 | 2 | 0.94 | 0.50 |
| BibCheck | 15 | 51 | 17 | 21 | 0.42 | 0.25 |

(I computed recall and FP rate from the table.)

- **Common limitations the authors name:**
  - inaccurate extraction from PDFs
  - sensitivity to BibTeX formatting
  - limited database coverage
  - API restrictions
  - having to configure GROBID or LLM extractors
- **Their conclusion:** tool output "should not be treated as a final decision". They call for "transparent, multi-source" systems.
- General AI-text detectors (Pangram) are **not suitable**, because they don't verify references.

**Lesson:** no existing open tool reaches a false-positive rate below about 25% on genuine references in this test. The ones with high recall flag half of all real references. **CiteProof's differentiator should be precision on genuine references**, reported honestly with confidence intervals.

### 2.2 RefChecker (Russinovich)

[VERIFIED-DOCS https://github.com/markrussinovich/refchecker]

- **Inputs:** arXiv ID/URL, PDF, `.tex`, `.bib`/`.bbl`, plain text. It can also scan whole OpenReview venues.
- **Verification sources:** Semantic Scholar, OpenAlex, Crossref, DBLP, ACL Anthology. It falls back to USENIX program pages. Optional local SQLite snapshots are refreshed every 24 h (about 90 GB for the slim S2 DB).
- **Statuses:**
  - *Error*: author/title/DOI conflict, wrong arXiv ID
  - *Warning*: year difference, venue variation
  - *Suggestion*: add DOI/arXiv URL
  - *Unverified*: no match anywhere
  - *Hallucination*: LIKELY / UNCERTAIN / UNLIKELY
- **Stage 1 pre-filter (no LLM):** a reference is escalated when it is:
  - unverified, **or**
  - below **60% author overlap** (only for references with ≥3 authors), **or**
  - in an identifier conflict, **or**
  - a URL failure.

  Year off-by-one and venue variation alone are **not** escalated.
- **Stage 2 (LLM + web search):** the LLM must find a *dedicated page* for the work, not just a mention in someone else's bibliography.
- **Stage 3:** it re-runs title/author/year comparison against what the LLM found. This can clear stale errors.
- **Hallucination checks need an LLM** (OpenAI/Anthropic/Google/Azure). With `--no-llm` it does regex/structural extraction and falls back to GROBID for PDFs.
- The README notes GPT-4o "may hallucinate DOIs" during extraction. This is a reason *not* to use LLM extraction in our core.
- **Outputs:** JSON / JSONL / CSV / text; corrected BibTeX/bibitem.
- **Speed:** S2 takes about 1–2 s/ref with a key vs 5–10 s without.
- **Used in:** "Phantom References" (Russinovich, Kumar, Salem, arXiv:2607.00738, Jul 2026). That paper counted only *identity-level* failures: non-existent work, or substantial author mismatch. Venue/year/status differences and name variants were excluded. Findings:
  - reference-level rate usually **<1%**
  - in 2025 about **1 in 20** NeurIPS and USENIX Security papers had **≥2** likely-hallucinated references
  - about **$0.04/paper** auditing cost

  [VERIFIED-DOCS https://arxiv.org/abs/2607.00738]

### 2.3 Hallucinator (Stringhini)

[VERIFIED-DOCS https://github.com/gianlucasb/hallucinator]

- MuPDF text extraction. It finds the References section and parses title and authors.
- It queries 10+ databases in parallel and **stops at the first match**.
- **Statuses:**
  - *Verified*: title and authors match
  - *Verified (Web Search)*: title only
  - *Author Mismatch*
  - *Not Found*: explicitly "could be too new, unindexed, or timeout"; timed-out DBs are reported
  - *Retracted*: from Crossref retraction metadata
  - *Skipped*: URLs and titles under 5 words
- **Offline DBs** for DBLP, ACL, arXiv, IACR, OpenAlex. It warns when a DB is **stale (>30 days)**. It notes that the arXiv snapshot keeps only the *latest-version titles*, so a reference citing an earlier title may be missed.
- It reports that **online DBLP is blocked by bot protection**. I confirmed this live (§6).
- **Good practices to copy:**
  - report which sources timed out (so "not found" is qualified)
  - skip very short titles
  - warn about stale snapshots
  - track title history across arXiv versions

### 2.4 HalRef (Jurgens)

[VERIFIED-DOCS https://github.com/davidjurgens/hallucinated-reference-finder]

- PDF via pdfminer.six/pypdf/pdfplumber. The regex is tuned to ACL natbib, so it is **style-specific**.
- Lookup order: S2 → Crossref → DBLP → OpenAlex. It stops early at **title similarity >0.90**.
- Retry strategies: drop the subtitle; first author + year; partial title; venue constraint.
- **Thresholds:** title **0.85**, author **0.6**.
- **Hallucination score weights:** title 30%, authors 25%, author order 15%, year 15%, cross-DB consensus 15%. The flag threshold is user-set (examples use 0.3 and 0.5).
- **Signals:** not found, wrong first author, swapped author order, year mismatch, different title, low consensus (found in one DB only).
- The README admits low consensus and title differences "can also occur with genuine references". This is consistent with HalRef's 74% FP rate in §2.1. **Lesson:** "found in only one DB" is a weak signal and must not raise suspicion by itself.
- Its extraction quality on 10 ACL papers: precision 73–99%, recall 37–90%.
- README claim: "OpenAlex requires an API key as of February 2026". Live behaviour is more nuanced; see §6.

### 2.5 HalluCiteChecker (Sakai, Kamigaito, Watanabe — NAIST)

[VERIFIED-DOCS https://arxiv.org/abs/2604.26835]

- Offline, CPU-only, "seconds on a laptop". Apache-2.0.
- Uses DeLFT (GROBID models) for parsing. Default local DBs are ACL Anthology, arXiv, DBLP. Matching is mainly title-based fuzzy matching (per Badalova & Mayr).
- It had the second-lowest FP rate but missed 50% of problems. That is the expected trade-off of title-only matching against narrow, CS-only coverage.
- Same group: "HalluCitation Matters" (arXiv:2601.18724) found **~300 papers** with ≥1 hallucinated citation in ACL/NAACL/EMNLP 2024–25. About half were at EMNLP 2025, and >100 were main/Findings papers. [VERIFIED-DOCS https://arxiv.org/abs/2601.18724]

### 2.6 CheckIfExist (Abbonato 2026)

[VERIFIED-DOCS https://arxiv.org/html/2602.15871v1]

- Strips LaTeX, then queries the Crossref top-3. If there are no candidates, it queries S2. If the best score is **<70** or issues are found, it cross-checks with S2 + OpenAlex. Authors confirmed by ≥2 sources get **+10**.
- It marks a reference "exists" when the best score is **>50**.
- **Similarity:** normalized Levenshtein after lowercasing and stripping non-alphanumerics.
- **Confidence:** when title >80 and author <90, confidence = `S_title − 0.5·(100 − S_author)`.
- **Penalties:** title mismatch −20, author mismatch −20, journal −10..−20, each "fabricated author" −10..−20.
- **Fabricated-author heuristic:** capitalized tokens that match no title word, journal, year, or real author. This is fragile. It is a plausible cause of its 50% FP rate.
- Batch mode waits 800 ms between requests.
- The paper reports **no quantitative evaluation**, and its thresholds are "empirically calibrated" with no data.

### 2.7 HaRC (`harcx`)

[VERIFIED-DOCS https://pypi.org/project/harcx/]

- **Papers:** DOI → arXiv (via S2) → title search in S2/DBLP/Google Scholar.
- **Books:** ISBN (Open Library) → title search.
- **Verified** = found + author score ≥**0.6** + year within **±1**. It also checks URL reachability, with URL-title match ≥0.6.
- Approximate rate limits it states: S2 ~3/s, DBLP ~1/s, Google Scholar ~0.5/s (scraping), Open Library ~1/s.

### 2.8 bibCheck (Inist-CNRS; Gaillard et al., INFORSID 2026)

[VERIFIED-DOCS https://github.com/Inist-CNRS/web-services/tree/main/services/biblio-ref]. Method summary from Badalova & Mayr Table 2.

- DOI or arXiv identifier lookup with metadata comparison. Without a DOI, it searches Crossref and compares title, first author, year, and source.
- Retraction and problematic-paper checks via the **Problematic Paper Screener** CSV (downloaded at build time).
- Needs a Crossref token (`CROSSREF_API_KEY`) in v3.x.
- It had the lowest FP rate (25%) but also the lowest recall (42%).

### 2.9 GPTZero Hallucination Check (commercial)

[VERIFIED-DOCS https://gptzero.me/news/iclr-2026/] and [https://gptzero.me/news/neurips/]

- An "in-house AI agent" flags citations that can't be found online. **A flag is not proof.** A human expert verifies each one.
- **Vendor-reported errors:** about 99/100 flawed citations caught (low FN). FP is "higher" because anything unverifiable is flagged.
- **Definitions:**
  - "hallucitation" / "vibe citation": combining or paraphrasing real titles, authors, or locators; fabricating authors, titles, URLs/DOIs, or containers; guessed first names; added or dropped authors; reworded titles
  - NOT counted: spelling errors, dead URLs, missing locators. These are "flawed", i.e. plausibly human.
- **ICLR 2026:** 300 of ~20,000 submissions scanned → 90 flagged → **50 confirmed** after human review.
- **NeurIPS 2025:** 4,841 of 5,290 accepted papers scanned → **100 confirmed** hallucinated citations in ~51–53 papers.
- Fortune reports that ICLR hired GPTZero for future checks [UNVERIFIED — secondary source].

### 2.10 CiteCheck (Khajavi et al., arXiv:2605.27700v2, Oct 2026)

[VERIFIED-DOCS https://arxiv.org/html/2605.27700]

- Pipeline: rule-based parser with LLM fallback → arXiv → Crossref → S2 → OpenAlex → LLM web search.
- Candidates are accepted on a normalized Levenshtein title threshold. An LLM verifier scores 0–10, and the thresholds τM=1.25 / τE=7.25 map the score to **Exact / Minor / Major**.
- **Benchmark:** 982 real physics citations corrupted by GPT-4o-mini (356 valid / 300 minor / 326 major). Macro-F1 88.7. Major-class F1 98.3, Minor 81.7.
- **Lesson:** "minor" corruptions of real papers are the hardest class. Synthetic corruption benchmarks overstate performance (single generator, single domain).

### 2.11 Retraction-oriented tools

- **Zotero + Retraction Watch:** works only for items with DOI or PMID (about 3/4 of RW data). It checks without uploading the library. "Expressions of concern" do not trigger alerts. [VERIFIED-DOCS https://www.zotero.org/blog/retracted-item-notification/]
- **scite Reference Check:** labels references supported/disputed/retracted using scite's own data, not Retraction Watch. Pricing info found is 2021–22 and stale [UNVERIFIED current].
- Retraction Watch data has been distributed through Crossref since 2023 [UNVERIFIED here — see the Crossref API research note].

---

## 3. Formatting and normalization tools (non-hallucination)

- **rebiber** [VERIFIED-DOCS https://github.com/yuchenlin/rebiber]
  - Replaces arXiv/unofficial entries with official DBLP/ACL Anthology records and **keeps cite keys**.
  - **Title matching:** normalized keys. A digit-preserving key is tried first ("16x16" ≠ "32x32"), then a letters-only key.
  - **Author guard:** first-author surname match, or ≥2 surname overlap. Empty author lists never match. "et al." is stripped.
  - Live DBLP results prefer non-arXiv hits and are skipped when several published hits remain (ambiguity → abstain).
  - Options: `--dry-run/--report`, `--used-in file.tex` (only cited keys), `--protect-titles`.
  - Data is refreshed monthly by a GitHub Action. Known coverage gaps: COLM, SIGMOD after 2022, ICLR/ICML/CVPR 2026. PyPI has only a 2021 release.
  - **Copy:** the digit-preserving title key; the ambiguity-abstain rule; `--used-in`.
- **betterbib** [VERIFIED-DOCS https://github.com/texworld/betterbib; VERIFIED-LIVE PyPI]
  - **No longer open source:** v8.0.2 is Rust, the license is "Proprietary", and it needs a TeX World license key even for CI.
  - Subcommands: `sync` (enrich from OpenAlex → DOI → Crossref → DBLP → PubMed; stops at the first "confident, unique match"; `--check` for CI), `format`, `check --fix` (lint rules, e.g. BIB10 journal abbreviation), `convert` (BibTeX/BibLaTeX/RIS/CSL-JSON), `doi-to`, `cache`.
  - Protects hand-edited entries with a `betterbib-skip` field.
  - Its license change leaves room for a FOSS replacement, which strengthens CiteProof's case.
- **bibtex-tidy** [VERIFIED-DOCS https://github.com/FlamingTempura/bibtex-tidy]
  - `--duplicates=doi,key,abstract,citation`; `--merge=first|last|combine|overwrite`
  - sorting, alignment, `--escape=new` (package-independent), `--unescape`
  - Good reference for our dedupe/merge semantics and CLI ergonomics.
- **doi2bib:** single DOI → BibTeX with no fuzzy matching [secondary source; UNVERIFIED in detail]. It is equivalent to DOI content negotiation (`Accept: application/x-bibtex` on doi.org), which we will implement directly.
- **CiteAssist** (Kaesberg, Ruas, Wahle, Gipp; SDP 2024): generates citation/BibTeX annotations for preprints. MIT. Not a verifier. [VERIFIED-DOCS https://aclanthology.org/2024.sdp-1.10]
- **OneCite** (PyPI): resolves raw reference text via Crossref/PubMed/arXiv/DataCite/Google Books [secondary; UNVERIFIED in detail].

---

## 4. Reference matching / record linkage literature (Crossref, Tkaczyk)

### 4.1 "Matchmaker, matchmaker, make me a match" (Tkaczyk, Crossref blog, 12 Nov 2018)

[VERIFIED-DOCS https://crossref.org/blog/matchmaker-matchmaker-make-me-a-match]

- **Synthetic set:** 2,500 random Crossref items, plus **up to 2 similar "distractor" documents each, found via search** → 7,374 items.
- Each item was rendered in **11 styles**:
  - ACS, AIP, Elsevier-without-titles, APA, Chicago author-date, MLA
  - AIP + APA with random noise
  - "degraded", "one author", "title scrambled"
- DOIs were removed from the strings.
- **Metrics:** P/R/F1 per target document, averaged, with 95% CIs and paired t-tests.

| Approach | P | R | F1 |
|---|---|---|---|
| Legacy (parse + fuzzy DB match) | 0.9933 | 0.4203 | 0.5289 |
| SBM simple threshold | 0.9890 | 0.7127 | 0.7866 |
| SBM normalized threshold | 0.9872 | 0.7905 | 0.8354 |
| **SBMV** | 0.9923 | 0.7902 | **0.8448** |

- Search-based matching struggles on **short strings, i.e. styles without titles**. A score normalized by length helps.

### 4.2 "Reference matching: for real this time" (Tkaczyk, 18 Dec 2018)

[VERIFIED-DOCS https://www.crossref.org/blog/reference-matching-for-real-this-time/]

- **Real set:** sample 100k Crossref records → extract unstructured reference strings *without member-supplied DOI* → randomly pick **2,000**. The target DOI or **null** was assigned mostly manually.
- Thresholds were tuned on a **separate** set to maximize F1.
- **Metrics:** pooled over all citation links.

| Approach | P | R | F1 |
|---|---|---|---|
| Legacy | **0.9895** | 0.8685 | 0.9251 |
| SBM simple | 0.8686 | 0.8191 | 0.8431 |
| SBM normalized | 0.7712 | 0.9121 | 0.8358 |
| **SBMV** | 0.9809 | **0.9456** | **0.9629** |

- **SBMV confusion:**
  - 1,129 correct DOI
  - **791 correctly unmatched** (about 40% of real strings have no target!)
  - 58 missed
  - 7 wrong DOI
  - 15 matched when they shouldn't have been
- **Error causes:**
  - bad/incomplete Crossref metadata
  - missing or incorrect info in the reference
  - noise (HTML/XML markup, several refs merged, spacing/typos)
  - **matching a related document**: book vs chapter, proceedings vs thesis
- **Lesson:** synthetic data misrepresents real performance. SBM *without* validation is worse than legacy on real data.

### 4.3 Structured references (Tkaczyk, 8 Jul 2019)

[VERIFIED-DOCS https://crossref.org/blog/what-if-i-told-you-that-bibliographic-references-can-be-structured/]

- SBMV for structured references: concatenate all fields → `query.bibliographic` → take top-k candidates → fuzzy field-by-field validation score → accept the best above a threshold.
- **Results (2,000 test + 2,000 validation, manually verified):**
  - Legacy: P 0.9929 / R 0.9280 / F1 0.9593
  - **SBMV: P 0.9831 / R 0.9495 / F1 0.9660**
  - SBM without validation was the worst on precision.
- **Data facts:**
  - 43% of open/limited references lack both a DOI and an unstructured string
  - **76% of structured refs without DOI lack an article title**
  - 15% have fewer than 4 fields

  So title-only verification is insufficient for publisher-deposited reference data. (This is less of a problem for our `.bib` input, but relevant for PDFs and short citation styles.)

### 4.4 Current production code: `crossref/marple` (MIT, © 2025 Crossref)

[VERIFIED-LIVE: GitLab API, `last_activity_at` 2026-12-11; source files read]

- Repo: https://gitlab.com/crossref/marple. Crossref's metadata-matching program page names `sbmv` as the recommended strategy for unstructured references. [VERIFIED-DOCS https://crossref.org/community/special-programs/metadata-matching; page updated 2026-11-27]
- **Program status:** the program started April 2025. Funder matching (to ROR) is in production. **Rebuilding reference matching is Phase 3 ("still to come").**
- Reference strategies in `crossref_matcher/strategies/reference/`:
  - `sbmv` (combined)
  - `sbmv_unstructured`
  - `sbmv_orig`
  - `parsed_doi`
  - `parsed_isbn`
  - `cs_combined`
  - `nn_unstructured` (neural; has a model dir `resources/data/models/reference_nn_unstructured`)

**`reference-sbmv` logic** (`strategy.py`):
1. If a DOI parses out of the input → return it (`parsed_doi`).
2. Else, if an ISBN parses out → return it (`parsed_isbn`).
3. Else, if the input is structured JSON: run SBMV-unstructured on `unstructured-citation`, **and** on a string concatenated from `author, journal-title, volume, issue, first-page, year, series-title, volume-title, proceedings-title, article-title`. Take the single highest-confidence result.
4. Else, run SBMV-unstructured on the raw string.

**`reference-sbmv-unstructured`**: exact constants, copied from the source:
- **Pre-cleaning:** strip DOIs (`10.\d{4,9}/...`), `arXiv:\d+`, anything in `[...]`, and "Retrieved ... http..." tails.
- **Query:** `GET https://api.crossref.org/works?query.bibliographic=<ref>&mailto=...`
  - The client is rate-limited to 10 calls/s; Crossref's own client uses `mailto=marple@crossref.org`.
  - **We must use our own contact or none.**
- **Candidate selection:** always keep the top hit. Keep further hits while `score / len(ref_string) >= 0.4` and stop at the first that fails.
- **Validation similarity** = *generalized Jaccard* `Σmin/Σmax` over a weighted feature dict:
  - `score`: cand `score/100` vs `max(1, score/100)`
  - `score_norm`: `score/len(ref)` vs `max(1, …)`
  - **Every integer** in the candidate's volume, year, issue, page, article-number, title, container-title is looked up in the multiset of integers in the reference string (leading zeros stripped; the first 5 characters of the ref are skipped).
  - Abbreviated page ranges are expanded first (`1425-37` → `1425-1437`). If volume == year, the number is counted twice.
  - First author or editor family name (unidecoded, lowercased): `rapidfuzz.fuzz.partial_ratio` against the **first 5×len(name) characters** of the ref.
  - **Year ±1 gets half credit (0.5).**
  - Any leftover integers in the reference count as **unmatched features** with weight 1. They penalize candidates that don't explain the ref's numbers.
- **"Support" gate before scoring.** Count:
  - title `partial_ratio > 0.75`
  - year found
  - volume matched
  - first author `> 0.7`
  - first page matched
  - container-title numbers (proceedings only)

  `journal-article` needs **support ≥ 4**; other types need **≥ 3**. Otherwise similarity = 0.
- **Accept** the best candidate if similarity **≥ 0.34**. The returned confidence is that similarity.

Implementation notes for CiteProof:
- This is **deterministic, LLM-free, and Python (rapidfuzz + unidecode)**. Licence-compatible (MIT) for porting with attribution.
- It is tuned for *journal* references with volume/issue/pages. For CS conference papers and arXiv preprints, which often lack volume and pages, the support gate (≥3 for non-journal types) can reject true matches. We need source-specific validators (arXiv, DBLP, S2), and we need to evaluate on CS-heavy data.
- It matches **only against Crossref**. Not-in-Crossref ≠ non-existent; see live example §6.1.
- In my live test (§6.2), `issued.date-parts` came back as `[[null]]` for a `component` record. Code must guard for this. Marple checks `issued[0][0] is not None`.

### 4.5 "How good is your matching?" (Tkaczyk & Buttrick, Crossref blog, 6 Nov 2024)

Evaluation methodology for our benchmark. [VERIFIED-DOCS https://www.crossref.org/blog/how-good-is-your-matching]

1. Build a dataset of **real inputs** in production format, with expected outputs that respect cardinality (including *no match*).
2. Run the strategy.
3. Compare outputs to expectations.
4. Compute metrics.

- **Size:** <100 examples is "probably insufficient"; **1,000–2,000** is "generally acceptable".
- It must be **representative**. Pitfall: sampling from a single source that is already annotated.
- **Do not use accuracy.** Report precision, recall, and F-beta: **F0.5 when fully automated** (precision matters), F2 when a human reviews.
- Crossref's 2026 funder-matching post states "incorrect matches [are] more harmful than missing ones" [VERIFIED-DOCS via search snippet of the Crossref blog; not opened in full].

### 4.6 Other matching/linkage work

- **Guenci, Heibi, Parravicini, Peroni, Soricetti** (arXiv:2511.18408, Nov 2025). Matched Crossref references that lack DOIs to OpenCitations Meta. Crossref holds >1.8B references and >698M lack a DOI. Heuristic matching gave strong precision and limited recall (secondary snippet: 100% precision, 58–69% recall) [abstract VERIFIED-DOCS; numbers UNVERIFIED].
- **GROBID consolidation** [VERIFIED-DOCS https://grobid.readthedocs.io/en/latest/Consolidation/]
  - Crossref results are post-validated by **fuzzy first-author surname** comparison (can be disabled). biblio-glutton is "slightly more reliable".
  - Crossref concurrency per tier: public 1, polite 3, Plus 50. It honours `x-concurrency-limit`.
  - On HTTP 429: exponential backoff with full jitter (base 1 s, cap 60 s), dropping to concurrency 1.
  - On 10k PDFs: polite tier 17 s/doc with 4.7% failures; Plus 4.3 s/doc with 0.85% failures.
- **Classic record linkage** (Fellegi–Sunter probabilistic linkage, blocking, Jaro-Winkler for names): standard background, not re-verified for this note [UNVERIFIED]. SBMV is effectively a hand-tuned Fellegi–Sunter-style weighted agreement score with a blocking step done by the search engine.

---

## 5. Research on LLM citation hallucination (2023–2026)

| Study | Setting | Key numbers | Tag |
|---|---|---|---|
| Walters & Wilder 2023, *Sci Rep* 13:14045 | 84 ChatGPT lit reviews, 636 citations | Fabricated: **55% (GPT-3.5), 18% (GPT-4)**. Substantive errors among real citations: 43% / 24% | VERIFIED-DOCS (search snippets of the Nature/PMC article) |
| JMIR Mental Health 2025 | GPT-4o, 6 reviews, 176 citations | **19.9% fabricated**; nearly 2/3 fabricated or inaccurate | VERIFIED-DOCS (search snippet) |
| Niimi, arXiv:2510.25378 (Oct 2025) | GPT-4.1, 100 CS refs, manual Google Scholar check | Hallucination falls with citation count. Near-verbatim recall above about 1,000 citations; transition at about 100 | VERIFIED-DOCS |
| Zhao, Tang, Qian, arXiv:2603.07287 (Mar 2026) | 4 LLMs × 5 prompt regimes, 17,443 citations, deterministic Crossref + S2 check | **No model >47.5% existence**; 36–61% "Unresolved"; date-window constraints worst | VERIFIED-DOCS |
| Ansari, arXiv:2602.05930 (Feb 2026) | 100 GPTZero-confirmed fabrications in 53 NeurIPS 2025 papers | Taxonomy below; 92% of affected papers have 1–2 bad refs, 8% have 4–13 | VERIFIED-DOCS |
| Bienz, Pearson, Garcia de Gonzalo, arXiv:2602.05867 | 4 HPC conferences, 2021 vs 2025 | 0 papers in 2021; **2–6%** of 2025 papers | VERIFIED-DOCS |
| Sakai et al., arXiv:2601.18724 | ACL/NAACL/EMNLP 2024–25 | ~300 papers | VERIFIED-DOCS |
| Russinovich et al., arXiv:2607.00738 | ICLR/ICML/NeurIPS/USENIX Sec camera-ready | Ref-level <1%; ~1/20 papers with ≥2 in NeurIPS & USENIX 2025 | VERIFIED-DOCS |
| **Zhao, Wang, Stuart, De Vaan, Ginsparg, Yin**, arXiv:2605.07723 (May 2026) | **111M references, 2.5M papers** (arXiv, bioRxiv, SSRN, PMC) | Conservative **146,932** hallucinated citations in 2025. 2025 rates: arXiv 0.39%, bioRxiv 0.21%, SSRN 1.91%, PMC 0.27% | VERIFIED-DOCS (PDF read) |
| Topaz et al., *Lancet* 407:1779 (2026) | PMC OA, 125.6M refs (97.1M with DOI/PMID) | 4,046 fabricated citations in 2,810 papers. 1 in 2,828 papers (2023) → 1 in 458 (2025) → **1 in 277 (early 2026)** | VERIFIED-DOCS via Badalova & Mayr summary; not read directly |

**Ansari's taxonomy** (useful for our verdict codes and synthetic test generation) [VERIFIED-DOCS https://arxiv.org/html/2602.05930]:
- **Total Fabrication (66%)**: nothing real.
- **Partial Attribute Corruption (27%)**: real authors with a wrong title, or a real title with wrong metadata.
- **Identifier Hijacking (4%)**: a valid DOI/arXiv ID that points to a different paper.
- **Placeholder Hallucination (2%)**: "Firstname Lastname", "URL or arXiv ID to be updated".
- **Semantic Hallucination (1%)**: a plausible-sounding title for a work that doesn't exist.
- **All 100 cases** had compound failure modes → **cross-check all attributes jointly**.

**Zhao et al. 2026 methodology** (the most rigorous false-positive control seen) [VERIFIED-DOCS PDF]:
- Title-based matching against a **local Elasticsearch index of Semantic Scholar + OpenAlex** matched 95.1%.
- Manual review showed residual misses were mostly **non-academic sources** or **bad title parsing**.
- An LLM cleaning step (GPT-4o-mini) excluded non-academic strings (unmatched → 2.33%). Re-parsing titles brought it to 1.54%.
- A Google Scholar lookup (via a third-party API) accepted a reference if it found a matching record **or evidence that the same-titled work is cited across multiple papers**.
- Crucially, they **do not classify individual references as hallucinated**. They estimate the *excess* unmatched rate above the **pre-LLM baseline**, which was stable through late 2022.
- **Known false-negative sources:** niche venues, math-heavy documents, fields whose citation styles omit titles.
- **Known false-positive risk:** real title with wrong metadata.
- **Caution:** hallucinated titles are already propagating into Google Scholar via citing papers. "Cited by multiple papers" is therefore weakening as evidence of existence.

**Policy context**:
- **ACL 2026:** >100 accepted papers cited non-existent work, found by an unnamed automated system and every flag confirmed by PCs/SACs. The decision was revised from desk-reject to the resubmission process. [VERIFIED-DOCS https://2026.aclweb.org/acl_statement/]
- **arXiv (CS section, announced 14 May 2026):** one-year ban when there is "incontrovertible evidence" of unchecked LLM output, including hallucinated references. [secondary sources: GPTZero, THE, The Scientist; arXiv's own page not read — UNVERIFIED primary]

The stakes of a false accusation are now real (bans, rejections). **Precision on genuine references is an ethical requirement, not just a metric.**

---

## 6. Live observations (2026-12-11)

### 6.1 Crossref `query.bibliographic` — a famous non-Crossref paper  [VERIFIED-LIVE]

```
GET https://api.crossref.org/works?query.bibliographic=Vaswani A, Shazeer N, et al. Attention is all you need. Advances in Neural Information Processing Systems 30, 2017, 5998-6008&rows=3&select=DOI,title,score,type,issued,container-title,author,page,volume
→ HTTP/2 200
  x-rate-limit-limit: 1
  x-rate-limit-interval: 1s
  x-concurrency-limit: 1
  x-api-pool: public-array
message.total-results: 239757
items[0]: score 59.82, DOI 10.65215/pc26a033, type posted-content, title ["Attention Is All You Need"], issued.date-parts [[2025,8,23]], authors Vaswani, Shazeer, Parmar…
items[1]: 59.09, 10.65215/ysbyhc05, posted-content, same title, 2025
items[2]: 59.04, 10.65215/2q58a426, posted-content, same title, 2025
```

- NeurIPS 2017 has no Crossref DOI, so the top hits are **2025 `posted-content` re-deposits** under another prefix.
- A naive title+author matcher would "correct" the year to 2025 and attach a wrong DOI.
- SBMV-style validation would reject them: the year 2017 is not in the record, and the pages don't match.
- **Lessons:**
  1. Absence from Crossref is normal for CS proceedings.
  2. Validate year, type, and pages, not just title + authors.
  3. Never auto-apply a "correction" from a lower-authority duplicate record. Prefer DBLP/S2/OpenAlex/arXiv for CS venues.
- No `mailto` was sent (rule: no personal email). This landed in the "public" pool at 1 req/s, concurrency 1. Plan a project contact address, or let users configure their own `mailto`.

### 6.2 Crossref — a fabricated reference  [VERIFIED-LIVE]

```
query.bibliographic=Smith J, Lee K. Neural reference verification with contrastive graph priors. Journal of Machine Learning Research 23, 2022, 1-34
items[0]: score 33.78, 10.1021/acs.jcim.6c01926.s001, type component, issued.date-parts [[null]], container-title absent
items[1]: 33.55, 10.1038/s42256-022-00447-x, journal-article, "Molecular contrastive learning of representations via graph neural networks", 2022
items[2]: 33.24, 10.1145/3523150.3523172, proceedings-article, 2022
```

- Search **always returns something**. Relevance scores have no absolute meaning, so validation is mandatory.
- Here `33.78 / len(ref)` ≈ 0.27, below marple's 0.4 candidate cut. Only the forced top-1 candidate would be validated, and it fails the support gate.
- `issued.date-parts` can be `[[null]]`. Handle nulls.

### 6.3 OpenAlex without key  [VERIFIED-LIVE]

```
GET https://api.openalex.org/works?search=attention%20is%20all%20you%20need&per-page=1&select=id,doi,title,publication_year
→ 200
x-ratelimit-cost-usd: 0.001        (a search costs $0.001)
x-ratelimit-limit-usd: 0.1         (keyless daily budget)
x-ratelimit-remaining-usd: 0.0938
meta.notice: "No API key, so this request shares one free daily budget ($0.10) with everyone on your network's IP address. Get a free key with its own $1/day ..."
```

- Keyless use works, but only for about 100 searches/day **per IP, shared**.
- CiteProof must support a user-supplied OpenAlex API key.
- We must not hit OpenAlex for every reference without one, nor auto-request keys.

### 6.4 DBLP search API  [VERIFIED-LIVE]

```
GET https://dblp.org/search/publ/api?q=attention%20is%20all%20you%20need&format=json&h=1
→ HTTP/2 202, HTML "Making sure you're not a bot!" (anti-bot interstitial)
```

- This matches Hallucinator's README note.
- Plan for the DBLP XML dump or offline snapshot, or mirrors (secondary report; not tested here).

### 6.5 Semantic Scholar match endpoint, no key  [VERIFIED-LIVE]

```
GET https://api.semanticscholar.org/graph/v1/paper/search/match?query=Attention%20is%20all%20you%20need&fields=title,year,externalIds
→ 200 {"data":[{"paperId":"204e3073…","externalIds":{"DBLP":"conf/nips/VaswaniSPUJGKP17","ArXiv":"1706.03762","DOI":"10.48550/arXiv.1706.03762","CorpusId":13756489},"title":"Attention is All you Need","year":2017,"matchScore":132.93042}]}
```

- This is a good CS-oriented first-pass resolver. `externalIds` cross-links to DBLP, arXiv, and DOI in one call.
- Unauthenticated limits are shared and strict [per RefChecker/HaRC docs; not measured].

---

## 7. Design lessons for CiteProof

### 7.1 Signals that existing tools use, and how much to trust them

| Signal | Used by | Strength | Our use |
|---|---|---|---|
| Not found in any source | all | **Weak alone.** Coverage gaps (books, reports, theses, non-English, very new, CS proceedings missing from Crossref, timeouts) | → `UNVERIFIED`, never `FABRICATED`, unless corroborated |
| DOI/arXiv ID resolves to a different work (identifier hijacking) | RefChecker, Hallucinator, Ansari taxonomy | **Strong** (machine-checkable) | → high-severity `ID_MISMATCH` with both records as evidence |
| Title found, author list substantially different | RefChecker (<60% overlap, ≥3 authors), Hallucinator, HaRC (0.6), HalRef (0.6) | Strong, if the title match is exact or near-exact | → `AUTHOR_MISMATCH`; strict on first author; show the diff |
| Placeholder text ("Firstname Lastname", "to be updated", "et al." as sole author, `??`) | Ansari | Strong, cheap | → lint rule; no network needed |
| Year off by ±1, venue variant, arXiv vs published | all | Normal human/preprint variation | → `CORRECTION` / warning only (RefChecker, Phantom-References, and GPTZero all exclude these) |
| Found in only one database | HalRef (15% weight) | Weak; caused false positives | → don't penalize |
| "Fabricated author" token heuristics | CheckIfExist | Fragile | avoid |
| Title semantically plausible but unfindable | Ansari (SH), GPTZero | Not machine-decidable | → human-review queue |
| Retraction / expression of concern | Hallucinator (Crossref), Zotero (RW), bibCheck (PPS), scite | Strong, orthogonal | → separate `RETRACTED` / `CONCERN` flag |
| Citation-frequency prior (low-cited → more likely hallucinated) | Niimi 2025 | Statistical only | optional risk prior; never a verdict |

### 7.2 Failure modes (how false accusations happen)

1. **Extraction/parsing errors:** PDF regex parsing, style-specific parsers (HalRef is ACL-only), merged references, LaTeX markup left in titles. → Prefer structured `.bib` input. Use GROBID for PDFs. Strip LaTeX/accents before comparing (marple uses `unidecode`). Keep the raw string as evidence.
2. **Coverage gaps:**
   - NeurIPS/ICLR/ICML often lack Crossref DOIs (§6.1).
   - DBLP online is blocked; keyless OpenAlex is budget-limited.
   - Books, theses, standards, legal sources, grey literature, and non-English works are poorly covered.

   → Multi-source cascade, typed by reference kind. Record *which sources were consulted, and which failed or timed out* (Hallucinator's practice).
3. **Wrong-candidate acceptance:** a related document (book vs chapter, proceedings vs paper, re-deposit vs original, preprint vs version of record). → SBMV-style validation with a type-aware gate. Never auto-correct from a duplicate-looking deposit. Prefer the version of record, with explicit provenance.
4. **Threshold opacity:** most tools' thresholds are uncalibrated or undocumented (CheckIfExist, Hallucinator, betterbib `minimum-score`). → Publish thresholds and calibrate them on held-out real data (Crossref practice). Report F0.5.
5. **LLM-induced errors:** LLM extractors hallucinating DOIs (RefChecker README on GPT-4o). LLM judges are non-reproducible. → Core is LLM-free. Any optional LLM is advisory only and never upgrades a verdict to "fabricated".
6. **Snapshot staleness and versioned titles:** arXiv title changes, new papers. → Warn on snapshot age and query live as a fallback.
7. **Contamination:** hallucinated titles now appear in citing papers and Google Scholar (Zhao et al.). → "Cited elsewhere" is not proof of existence. Require a *dedicated record* for the work (RefChecker's stage-2 rule).

### 7.3 What existing tools do NOT do (opportunities)

- **Calibrated, reproducible precision on genuine references,** with a public benchmark and confidence intervals. No tool reports this. Badalova & Mayr show FP rates of 25–74%.
- **Evidence trails:** for each verdict, show the exact query, the source, the record ID or URL, the retrieval timestamp, the field-level diff, and the scores. Only RefChecker approximates this. Make it a first-class JSON schema.
- **Graded, non-accusatory vocabulary:**
  - `VERIFIED`
  - `VERIFIED_WITH_CORRECTIONS`
  - `MISMATCH(field…)`
  - `ID_POINTS_ELSEWHERE`
  - `UNVERIFIED(sources_tried, failures)`
  - `LIKELY_FABRICATED` only when several independent strong signals agree

  Use GPTZero's real / flawed / hallucinated distinction, but make it deterministic.
- **Corrections with provenance** that keep cite keys (rebiber does this for DBLP/ACL only). Include a dry-run diff and a `--used-in file.tex` scope.
- **Manuscript-level consistency:** cited-but-missing, defined-but-uncited, duplicate entries for the same work under different keys (bibtex-tidy dedupes only by exact key/DOI/abstract). No hallucination tool does this.
- **Retraction checks combined with existence checks** in one report. Only Hallucinator and bibCheck partially do this.
- **Offline-first operation:** cache plus optional snapshots, honouring 2026 API economics (OpenAlex budgets, DBLP bot wall, Crossref pools).
- **A free, open replacement for betterbib** (now proprietary) for sync and format.

### 7.4 Recommended matching architecture (deterministic)

1. **Identifier first** (marple's order: DOI → ISBN; we add arXiv ID, PMID, DBLP key, ACL ID).
   - Resolve the identifier.
   - **Always validate** the resolved metadata against the entry: title similarity plus first-author surname. Mismatch → `ID_POINTS_ELSEWHERE`, and then still search by title (Identifier Hijacking).
2. **Search-based candidate generation per source:**
   - Crossref `query.bibliographic` (full string or concatenated fields)
   - S2 `/paper/search/match`
   - OpenAlex `search` (if key or budget allows)
   - arXiv
   - DBLP (offline)
3. **Validation scoring**, a port of marple SBMV:
   - generalized Jaccard over numbers, title, author, and container features
   - `score/len ≥ 0.4` candidate cut
   - support gate ≥4 (journal) / ≥3 (other)
   - accept at ≥0.34 for Crossref

   Add source-specific validators for records without volume/pages (CS proceedings, arXiv). These use token-set title ratio, first-author surname, author-overlap ratio, and year ±1.
4. **Cross-source agreement** → `VERIFIED`. A single strong match is enough (don't penalize single-source).
5. **Decisions abstain on ambiguity:** two or more distinct published candidates with near-equal scores (rebiber rule) → `AMBIGUOUS`, human review.

### 7.5 Benchmark plan (adapted from Crossref methodology)

- **Real strings, not synthetic only** (Tkaczyk 2018b). Sample reference lists from real `.bib` files and papers across fields, with at least 1,000–2,000 references.
- Annotate a gold record ID or **null**, plus a gold category: genuine / genuine-with-errors (by field) / fabricated (Ansari type).
- Include **hard negatives:** CS proceedings without DOIs, books, theses, standards, non-English works, very recent preprints, re-deposited duplicates (§6.1).
- **Distractors:** add similar real documents, as in Crossref's "up to 2 similar items per sample".
- **External sets:**
  - Badalova & Mayr Zenodo set (`10.5281/zenodo.24762550`, 104 refs)
  - GPTZero's published NeurIPS/ICLR hallucination tables
  - CiteCheck-style synthetic corruptions as a *secondary* stress test
- **Metrics:** precision, recall, F0.5 per verdict class, pooled over links. **Report the false-accusation rate on genuine references separately**, as the headline number. Give 95% CIs (bootstrap) and paired comparisons between versions.
- Tune thresholds on a **separate** validation split.
- **Baseline comparators:** marple SBMV (Crossref only), RefChecker `--no-llm` stage-1, HaRC.

---

## 8. Blockers and open questions

- **DBLP live API is behind an anti-bot wall** [VERIFIED-LIVE]. CS coverage needs the DBLP dump or snapshot (check the licence: DBLP data is CC0 [UNVERIFIED here]).
- **Keyless OpenAlex is too small** for routine use (about 100 searches/day per IP) [VERIFIED-LIVE]. Users need a free key.
- **Crossref public pool (no mailto) was limited to 1 req/s, concurrency 1** [VERIFIED-LIVE]. Polite-pool limits with `mailto` were not tested (no email permitted). Decide on a project contact address.
- **Primary sources not read in full:**
  - arXiv's own May 2026 policy page
  - Topaz et al. (*Lancet*) methods
  - Neural ParsCit current repo
  - CheckIfExist code repository
- **The Badalova & Mayr evaluation is small** (104 refs, 3 documents). Tool versions were not pinned, so the FP numbers are indicative only.
- **marple licensing:** MIT © 2025 Crossref [VERIFIED-LIVE LICENSE file]. Porting is fine with attribution. Note that its HTTP helper hard-codes Crossref's own `mailto`, which we must not reuse.

## 9. Key URLs

- Crossref SBMV production code: https://gitlab.com/crossref/marple (`crossref_matcher/strategies/reference/sbmv*/strategy.py`)
- Legacy eval framework (archived, MIT): https://github.com/CrossRef/reference-matching-evaluation
- Crossref blog posts:
  - https://crossref.org/blog/matchmaker-matchmaker-make-me-a-match
  - https://www.crossref.org/blog/reference-matching-for-real-this-time/
  - https://crossref.org/blog/what-if-i-told-you-that-bibliographic-references-can-be-structured/
  - https://www.crossref.org/blog/how-good-is-your-matching
- Matching program: https://crossref.org/community/special-programs/metadata-matching
- Tool comparison: https://arxiv.org/abs/2607.22693; dataset https://doi.org/10.5281/zenodo.24762550
- Detectors:
  - RefChecker https://github.com/markrussinovich/refchecker
  - Hallucinator https://github.com/gianlucasb/hallucinator
  - HalRef https://github.com/davidjurgens/hallucinated-reference-finder
  - HalluCiteChecker https://github.com/yusuke1997/HalluCiteChecker
  - HaRC https://pypi.org/project/harcx/
- Normalizers:
  - rebiber https://github.com/yuchenlin/rebiber
  - bibtex-tidy https://github.com/FlamingTempura/bibtex-tidy
  - betterbib https://github.com/texworld/betterbib
- GROBID:
  - https://github.com/grobidOrg/grobid
  - https://grobid.readthedocs.io/en/latest/Grobid-service/
  - https://grobid.readthedocs.io/en/latest/Consolidation/
- Studies:
  - arXiv:2602.05930
  - 2605.07723
  - 2607.00738
  - 2603.07287
  - 2601.18724
  - 2602.05867
  - 2510.25378
  - 2605.27700
  - 2602.15871
  - 2604.26835
  - Walters & Wilder doi:10.1038/s41598-023-41032-5
  - Tkaczyk et al. JCDL 2018 doi:10.1145/3197026.3197048 (arXiv:1802.01168): GROBID 0.89 / CERMINE 0.83 / ParsCit 0.75 F1 out of the box; 0.92 / 0.92 / 0.87 retrained [VERIFIED-DOCS via search snippet of the arXiv paper]

---

## Corrections

Added in the completeness review of 2026-12-11. Live checks used UA `CiteProof/0.1 (https://github.com/citeproof/citeproof)` and no email.

1. **§0 item 4 and §8, Crossref limits.** These were overstated. The public-pool limit of 1 req/s with concurrency 1 applies only to **list requests** (`/works?query…`/`filter`). Single-DOI lookups (`/works/{doi}`) get **5 req/s** with concurrency 1 in the public pool. With `mailto`, the polite pool allows 10/s single and 3/s list, concurrency 3. Re-checked live today: `/works/10.1038/nature14539` with no mailto → `x-api-pool: public-single`, `x-rate-limit-limit: 5`, and a query → `public-array`, limit 1 [VERIFIED-LIVE]. The polite pool *was* tested in 02-crossref.md §2.2 with a placeholder address, so the claim in §8 that it was "not tested" is out of date. Since 21 Jul 2026 Crossref counts limits per email, so CiteProof must use the **user's own** mailto and must not ship a project default (02 §2.3).
2. **§0 item 4, §6.4 and §8, DBLP.** The Anubis 202 page appears only when a request lacks `app=`. Adding `&app=CiteProof_<ver>` returns normal JSON/XML/BibTeX. Re-checked live today: without `app` → `202 text/html`; with `app=CiteProof_0.1` → 200 JSON for search and 200 `application/xml` for `/rec/{key}.xml` [VERIFIED-LIVE]. So DBLP is usable live, and the dump/SPARQL route is a fallback, not a requirement. The `app=` convention itself is documented only by third parties (see 04 §1.2). **DBLP data is CC0 1.0**: the site footer, checked in 04 §1.3, says so [VERIFIED-LIVE in 04].
3. **§7.2 item 1, marple uses `unidecode`.** `unidecode` is GPL-2.0+ (06 §6). A port of marple into a permissively licensed CiteProof must swap in `anyascii` (ISC). The two gave identical output on the samples in 06.
4. **Landscape table, GROBID repo.** `api.github.com/repos/kermitt2/grobid` now returns 301 to the renamed repository `grobidOrg/grobid`. The latest release there is 0.9.1, published 2026-08-04 [VERIFIED-LIVE]. File 05 cites `kermitt2/grobid` and gives the same release data, so the two files agree.
