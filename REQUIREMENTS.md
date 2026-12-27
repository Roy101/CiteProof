# CiteProof requirements

Status: baseline 1.0.0, 2026-12-11. This document turns the authoritative specification `docs/SPEC.md` and the design decisions of 2026-12-11 into numbered, testable requirements. It is consistent with `ARCHITECTURE.md` (revision 2), `RULE_SPECIFICATION.md` and `VERIFICATION_PROTOCOL.md`, and it uses their names for models, modules, verdicts, rule ids, rule categories and CLI commands. Where those documents give the mechanism, this document gives the obligation and how it is checked.

Precedence: `docs/SPEC.md` and the design decisions win over this document. This document wins over the research notes in `docs/research/`. Where a requirement and a validator in `src/citeproof/model/` disagree, the disagreement is a bug to be resolved in favour of the stricter of the two.

---

## Contents

1. Conventions
2. Design decisions (source codes OD-n)
3. Functional requirements (FR)
4. Non-functional requirements (NFR)
5. Constraints
6. Out of scope
7. Assumptions and open items
8. Traceability matrix: every SPEC bullet to requirements

---

## 1. Conventions

**Identifiers.** `FR-nnn` is a functional requirement and `NFR-nnn` a non-functional one. Ids are stable: a withdrawn requirement keeps its id and is marked *withdrawn*; ids are never reused.

**Source.** The section of `docs/SPEC.md` that the requirement comes from, using these codes:

| Code | SPEC section |
|---|---|
| `SPEC §C` | Strict architectural constraints |
| `SPEC §In` | Input support |
| `SPEC §1` … `SPEC §10` | Core functionality 1 (Reference extraction) to 10 (Engineering practice) |
| `SPEC §SSA` | Static and Statistical Bibliography Analysis (introductory paragraph) |
| `SPEC §DD` | Duplicate detection |
| `SPEC §ST` | Statistical analysis |
| `SPEC §SA` | Static analysis |
| `SPEC §RI` | Reporting and integration |
| `SPEC §OP` | Design principles (recorded 2026-12-11) |
| `OD-n` | Design decision n of 2026-12-11 (section 2) |

`ARCH §n`, `RS §n` and `VP §n` point to the section of `ARCHITECTURE.md`, `RULE_SPECIFICATION.md` and `VERIFICATION_PROTOCOL.md` that specifies the mechanism.

**Verification method.**

| Code | Method | Where it runs |
|---|---|---|
| U | Unit test: pure function, model validator or AST/static check over the source tree | `pytest`, no network, no TeX |
| I | Integration test: several components or a real external tool (bibtex, bwrap, pandoc, SQLite, recorded HTTP fixtures) | `pytest -m "tex or sandbox or integration"` |
| E | End-to-end test: the `citeproof` CLI, the REST API through FastAPI `TestClient`, or the web UI pages, on fixture projects | `pytest -m e2e` |
| B | Benchmark: the EVALUATION.md harness over the reproducible benchmark set, from snapshots, on the reference hardware | `bench/` (`citeproof-bench`, a separate uv workspace member; not shipped in the `citeproof` wheel; EVALUATION.md §8) |

A requirement can name several methods; each one must pass. "Recorded fixtures" means `FixtureTransport` answers; no test depends on live registries.

**Release.** `1.0` is required for the first release. `1.1` and `post-1.0` follow the phasing of ARCH ADR-025; the requirement still holds and its acceptance criterion applies when that release is cut. Until then the related function is available through the route stated in the requirement (usually the CLI or the reports), never as a placeholder.

**Reference hardware** (performance requirements): Linux x86-64, 4 physical cores, 16 GB RAM, SSD, CPython 3.12, TeX Live 2026. EVALUATION.md may only tighten the stated limits.

---

## 2. Design decisions

These decisions were recorded on 2026-12-11 and override the research notes.

| Code | Decision |
|---|---|
| OD-1 | Zero AI/ML at runtime. No GROBID, CERMINE, AnyStyle, PyMuPDF/pymupdf4llm, embeddings, NLI or LLMs. The research "claims" extra is dropped. Fellegi–Sunter linkage is allowed only with fixed, configured weights. |
| OD-2 | PDF extraction is deterministic: pdfplumber (chars, positions, fonts) + pypdfium2 (hyperref destinations, pre-scan), own layout and reading-order algorithms, per-style grammars/FSMs. pdfminer layout analysis (`LAParams`) is never enabled. Every extracted field carries explicit uncertainty. Hyperref `cite.*` anchors are a runtime signal and a test oracle. |
| OD-3 | Formatting uses official `.bst` styles through a real bibtex run in a bubblewrap sandbox; CiteProof writes the `.aux`, escapes non-ASCII to LaTeX, enforces rlimits and timeouts, no network. CSL: pandoc citeproc (optional extra, GPL subprocess) preferred, citeproc-py fallback with documented known-gap suppression. Engine name and version go into the evidence. A missing engine is reported as `unavailable`; output is never faked. |
| OD-4 | Python ≥ 3.12 (developed on 3.12 with uv). Package `citeproof` in a `src/` layout. Dependencies from 00-SUMMARY §1 minus forbidden ones; anyascii instead of unidecode. |
| OD-5 | Web UI: FastAPI + server-rendered Jinja2 + small hand-written vanilla JS and CSS; no Node build. It looks like a professional engineering tool (SonarQube, GitHub code scanning): restrained neutral palette, severity colours only, dense aligned tables, monospace for keys and BibTeX, 1 px borders, no gradients, emoji, sparkles or "AI" wording, keyboard accessible, WCAG AA contrast. |
| OD-6 | SQLite for the HTTP response cache, the content-addressed evidence store and project state (runs, approvals, suppressions). |
| OD-7 | Reproducibility: content-addressed, exportable and importable evidence snapshots; offline replay purely from a snapshot; the result hash excludes timestamps and wall-clock data; all outputs stably sorted; config hash, software versions and snapshot id recorded in every report. |
| OD-8 | Privacy and local-first: only minimal query data (DOI, title, author surnames, year) leaves the machine, never manuscript text. Offline mode; providers enabled individually; contact email and API keys only from user configuration, with no defaults, never sent unless configured. |
| OD-9 | Provider outcomes are tri-state `found` / `not_found` / `unavailable`; 429, 5xx, timeouts and anti-bot pages are never `not_found`. doi.org/ra is checked before concluding that a DOI does not exist. |
| OD-10 | Never classify a reference as fabricated solely because search found nothing. Graded verdicts; `LIKELY_FABRICATED` only when several independent strong signals agree and enough providers were reachable. |
| OD-11 | Static-analysis model: YAML rules via ruamel.yaml validated by pydantic v2; whitelisted tri-state condition AST plus a registry of named deterministic checks; google-re2; SARIF 2.1.0 validated against the official schema plus the all-or-none suppressions/baselineState rule; stable fingerprints; baselines, justified suppressions, regression detection, dry-run, severity thresholds for CI exit codes. |
| OD-12 | Duplicates: identifier rules, then fixed-weight scoring, then constrained clustering with cannot-links; classes confirmed / probable / related / unrelated; canonical entry, field consolidation, key migration map; parser-based, byte-preserving LaTeX key migration; never auto-delete entries. |
| OD-13 | Statistics: each metric has a formal definition, numerator, denominator, applicability and missing-data policy, computed over original entries and unique publications. No weighted quality scores. |
| OD-14 | Deliverables are real and tested. No placeholder or demo data in production paths. |
| OD-15 | Scope (2026-12-11): Semantic Scholar, PubMed and Europe PMC, the statistics and metrics commands, and every REST API endpoint and web page that SPEC.md asks for are in 1.0; only biber/biblatex rendering, the poppler cross-check, per-provider thread pools and ISO 25012 metric tags stay post-1.0. |
| OD-16 | Distribution on every platform (2026-12-12): native installs on Linux, macOS and Windows; a sandbox per operating system (bwrap, `sandbox-exec`, a Job Object, with rlimits and a timeout where none exists); standalone programs; a container image; a browser edition in Pyodide; a documentation site on any static host with an optional custom domain; the same `result_hash` in every edition. |

---

## 3. Functional requirements

### 3.1 Inputs

| ID | Requirement | Source | Acceptance criterion | Verif. | Rel. |
|---|---|---|---|---|---|
| FR-001 | CiteProof accepts PDF manuscripts, `.bib` files (BibTeX and biblatex), LaTeX sources (`.tex`), `.bbl` files (bibtex- and biber-generated), custom `.bst` and `.csl` styles, and `.aux`/`.bcf` artifacts, individually or in any combination in one run. | SPEC §In | For each format alone and for a combined fixture project (PDF + `.bib` + `.tex` + `.bbl` + `.bst`), `citeproof check` exits 0 or 1 (never 3), and `RunManifest.inputs` lists every artifact with its `InputFormat` and `InputRole`. | E | 1.0 |
| FR-002 | Format and role are detected from content, not from the file extension alone (`formats.detect`). | SPEC §In | Fixtures with a wrong or missing extension are classified correctly; an undetectable file produces `UnsupportedFormatError` (exit 3) naming the file. | U | 1.0 |
| FR-003 | Each artifact is identified by `artifact_id` = SHA-256 of its bytes; artifacts are sorted by `artifact_id`; paths in models are project-relative. | OD-7 | Renaming or moving an input file (same bytes) leaves `result_hash` unchanged; models reject absolute paths (`RelPath`). | U, E | 1.0 |
| FR-004 | The `.bib` reader produces a `BibFile` (blocks `entry`, `string`, `preamble`, `comment`, `implicit_comment`, `failed` with byte spans; the `@string` macro table; inline suppression directives) and raw `BibRecord`s whose `FieldValue`s keep `raw`, `raw_name`, `delimiter`, `field_span`, `value_span` and `macro_refs`. Repeated fields go to `duplicate_fields`. | SPEC §In, SPEC §5 | The blocks of every fixture `.bib` tile the file exactly (concatenated spans = file bytes); a repeated field is kept and reported as `CP-SYN-003`; a malformed entry becomes a `failed` block and `CP-SYN-001` while the other entries are parsed. | U | 1.0 |
| FR-005 | `crossref`, `xdata` and `xref` parents are resolved; inherited values follow bibtex/biber semantics (for example `booktitle <- title` for `inproceedings <- proceedings`) and carry `ProvenanceKind.INHERITED` with `inherited_from`. | SPEC §In, SPEC §5 | Fixture with a `crossref` child: `effective_fields()` contains the inherited `booktitle`; `fields` does not; a missing parent key yields `CP-SYN-007`. | U | 1.0 |
| FR-006 | LaTeX sources are scanned for the `\cite` family (natbib and biblatex variants, starred forms, optional arguments, multi-key lists, `\nocite`), `\bibliography`/`\addbibresource`, `\bibliographystyle`, `\author` and hand-written `thebibliography`; `.aux` and `.bcf` citations are read. Comments and verbatim environments are ignored. | SPEC §In, SPEC §7 | A fixture covering each command form yields the expected `CitationOccurrence`s with `via`, keys and `.tex` line; a `\cite` inside a `%` comment or `verbatim` yields none. | U | 1.0 |
| FR-007 | `.bbl` files are parsed: bibtex-generated and hand-written `thebibliography` via the shared `core.refparse` grammars and macro decoding, and biber `\entry` records. | SPEC §In | Golden `.bbl` fixtures from IEEEtran, splncs04, elsarticle-num, apacite and a biber run decode to the expected records and labels. | U | 1.0 |
| FR-008 | Text decoding is robust: `.bib`/`.tex` encoding detection, `surrogateescape` for undecodable bytes, LaTeX accent macros and Unicode decoded to the same normalized value. | SPEC §1, SPEC §In | `{\"o}`, `\"{o}` and `ö` normalize equal; a Latin-1 `.bib` decodes without loss; an invalid byte never raises. | U | 1.0 |
| FR-009 | Partial failures do not abort a run: an unreadable entry, page or file section becomes a `Diagnostic` or an `Issue`. Only an input that cannot be processed at all raises an `input.*` error (exit 3). | SPEC §1, SPEC §10 | Fixtures: truncated PDF, `.bib` with one broken entry, `.tex` with unbalanced braces. Each run completes and reports the defect with a diagnostic code; a zero-byte PDF exits 3. | I | 1.0 |

### 3.2 PDF reference extraction

| ID | Requirement | Source | Acceptance criterion | Verif. | Rel. |
|---|---|---|---|---|---|
| FR-010 | `adapters.pdf` reads chars, fonts, positions and link annotations with pdfplumber (`laparams=None`) and named destinations and `/PageLabels` with pypdfium2 into a `RawPdf`; coordinates are rounded to signed integer centipoints before any sort. | SPEC §1, OD-2 | AST test: no `LAParams` reference and no `laparams` other than `None` in `src/`. Two extractions of each fixture PDF in separate processes give identical `RawPdf` canonical JSON. | U | 1.0 |
| FR-011 | Layout analysis is rule-based: header/footer removal, band XY-cut, gutter detection for one-, two- and three-column pages, and line building with superscript handling (`extract.pdf.layout`, `lines`). | SPEC §1, OD-2 | On every multi-column fixture with hyperref anchors, the extracted reference order equals the anchor order (100 %). | I, B | 1.0 |
| FR-012 | The reference section is located by a heading regex table and its end detected by style change (`extract.pdf.sections`). | SPEC §1 | Fixtures with "References", "Bibliography", "Literatur", numbered headings and an appendix after the references locate the start and end correctly. | U | 1.0 |
| FR-013 | Entries are split by `[n]` or `n.` markers, by hanging indent, or by hyperref anchors; multiline entries are joined, including entries that continue across a column break or a page break (`splitter`, `joiner`). | SPEC §1 | Fixtures with an entry split across columns and one split across pages each yield exactly one entry; the entry count equals the oracle count on all fixtures. | U, I | 1.0 |
| FR-014 | De-hyphenation uses a pinned word list whose SHA-256 is recorded; every join decision is recorded, and an undecidable one adds `dehyphenation_ambiguous` with both readings as `Alternative`s. | SPEC §1, OD-2 | Unit cases from docs/research/08 §3 (for example `attention-based`, `tree-bank`) produce the documented reading or an alternative; the word-list hash appears in `SoftwareVersions.data`. | U | 1.0 |
| FR-015 | Characters are normalized: ligatures expanded, combining accents composed (NFC), non-Latin scripts preserved, unmapped `(cid:N)` glyphs reported with a reason code and never guessed. | SPEC §1 | `ﬁ` becomes `fi`; `e` + U+0301 becomes `é`; a Cyrillic and a CJK author name survive unchanged; an unmapped CID produces the reason `cid_glyph_unmapped` and confidence below HIGH. | U | 1.0 |
| FR-016 | Reference fields are parsed by per-style grammars and finite-state machines in `core.refparse` (style detection; numeric and author-year grammars; author-list FSM), shared with `formats.bbl.thebibliography`. Each field carries a `text_span`, the grammar rule id and a `Confidence`. | SPEC §1, OD-2 | The 16 author-list cases of docs/research/08 §4 parse correctly; numeric, author-year, Vancouver-style and initials-first fixtures parse into the expected fields with spans that index `raw_text`. | U | 1.0 |
| FR-017 | In-text citations are extracted: numeric with lists and ranges (`[3–5]`, `[1, 4-6]` expanded to members), superscript numerics (gated by style), author-year forms (`Smith et al., 2020`; `Smith and Doe 2020a`) driven by the parsed list, and hyperref links. Each occurrence records the physical page and the page label. | SPEC §1, SPEC §7 | Citation recall and precision against hyperref links on the fixture set are ≥ 0.98 each; a range `[3–5]` yields occurrences for 3, 4 and 5; each occurrence carries `pdf_page`. | U, I, B | 1.0 |
| FR-018 | Extraction uncertainty is explicit. Every value has a `Confidence`; any confidence below HIGH carries reason codes from `core.refparse.reasons.REASONS`; a value that cannot be determined is `None` with `UNKNOWN`; competing readings are `Alternative`s in grammar order. Nothing is silently guessed. | SPEC §1, OD-2 | Model validator rejects confidence < HIGH without reasons. Fixture with an ambiguous title/venue boundary yields `field_boundary_ambiguous` and no fabricated value. | U | 1.0 |
| FR-019 | Hyperref `cite.*` destinations are used at runtime as a high-confidence signal for entry starts and citation-to-reference links (`LinkMethod.hyperref_anchor`), and in tests as the extraction oracle. | OD-2 | With anchors present, every citation link has method `hyperref_anchor` and confidence EXACT; with `pdf.use_hyperref_anchors = false`, results are still produced with lower confidence. | I | 1.0 |
| FR-020 | Glyphs outside the page box keep signed coordinates and add `outside_page_box`; extraction never crashes on offset MediaBox/CropBox, bleed or rotated pages. | SPEC §1 | Fixtures with an offset CropBox and a rotated page complete without error. | U | 1.0 |
| FR-021 | `extract.pdf.selfcheck` validates the extraction (numbered labels form 1..N, anchor and entry counts agree, no empty entries); each failure adds a reason code and lowers confidence. | SPEC §1 | A fixture with a missing label 7 of 1..20 reports the gap as a reason on the neighbouring entries. | U | 1.0 |
| FR-022 | Uncertain extractions surface as `extraction` issues (`CP-EXT-001`, `CP-EXT-002`), and the extracted-BibTeX export annotates each uncertain field with its confidence and reasons. | SPEC §1, SPEC §8 | For a fixture with three MEDIUM fields, the export contains three annotations and the report three `CP-EXT-001` issues. | I | 1.0 |
| FR-023 | A PDF without a usable text layer (scanned image) is reported as not extractable (`ExtractionError` diagnostic, references `UNKNOWN`); no OCR is attempted. | SPEC §C, OD-1 | An image-only fixture PDF produces the diagnostic and no extracted entries; no OCR package is importable (NFR-001). | I | 1.0 |
| FR-024 | `citeproof extract PDF|BBL…` writes the extracted BibTeX with uncertainty annotations and supports `--min-confidence`. | SPEC §1, SPEC §8 | E2E on fixtures: output parses with the project's own `.bib` reader; entries below `--min-confidence` are written to the review-required section, not dropped. | E | 1.0 |

### 3.3 External metadata providers

| ID | Requirement | Source | Acceptance criterion | Verif. | Rel. |
|---|---|---|---|---|---|
| FR-030 | Providers implement the `Provider` port (`capabilities`, `lookup_by_id`, `search`, `lookup_batch`) and are pure given a `Transport`; dataset providers implement `DatasetProvider` over a `DatasetIndex`. | SPEC §2 | The shared provider conformance suite passes for every provider. | U | 1.0 |
| FR-031 | Built-in 1.0 providers use the official APIs: `doi_ra` (doi.org/ra), `crossref` (REST `/works`), `datacite` (REST `/dois`), `openalex` (`/works`), `dblp` (search API and record API with `app=`), `arxiv` (export API), and the `retraction_watch` dataset. | SPEC §2 | Each provider ships recorded fixtures for found, not found, 429, 5xx, timeout, anti-bot and schema drift, and passes the conformance suite on all of them. | U, I | 1.0 |
| FR-032 | Semantic Scholar, PubMed and Europe PMC are provided through the same port and conformance suite. They count towards fabrication coverage only after a new relevance-table version lists them. | SPEC §2 | Same as FR-031 for each; `provider_relevance.yaml` version bumped when added. Before release, their modules carry the `PLANNED` docstring and are not selectable. | U, I | post-1.0 |
| FR-033 | Additional permitted sources can be added as plugins (entry-point group `citeproof.providers`). A plugin provider is disabled until enabled in `[providers.<name>]` and counts towards coverage only if the relevance table lists it. | SPEC §2 | A test plugin is discovered in sorted order, recorded in `SoftwareVersions.plugins`, rejected by the conformance suite if its capabilities are incomplete, and inactive by default. | U | 1.0 |
| FR-034 | Outcomes are tri-state. 429, 5xx, 401, 403, 3xx, 202/anti-bot, timeouts, network errors, offline misses, replay misses and an exhausted run budget map to `UNAVAILABLE` with an `UnavailableReason`. `NOT_FOUND` is declared only by the provider, only for a documented response (HTTP 200, 400, 404 or 410, or DATASET evidence) and only with a versioned `not_found_rule` (VP §6). | SPEC §2, OD-9 | The `Evidence` validator rejects `NOT_FOUND` for each forbidden status and without a rule; conformance fixtures for 429, 503, timeout and the DBLP 202 page all yield `UNAVAILABLE`; an HTML Crossref 404 yields `UNAVAILABLE(unexpected_response)`. | U | 1.0 |
| FR-035 | Before any conclusion that a DOI does not exist, every reading of the DOI (VP §2.1) is checked at doi.org/ra; the owning registration agency then routes the lookup. A Crossref 404 for a DataCite or mEDRA DOI is a routing fact, not a non-existence signal. | SPEC §2, SPEC §3, OD-9 | A fixture DataCite DOI with a Crossref 404 resolves via DataCite and emits no `doi.not_registered`; `doi.not_registered` without `doi_ra` evidence for every reading is rejected by the `Signal` validator. | U, I | 1.0 |
| FR-036 | DOI strings are cleaned (prefix removal, percent-decoding, trailing punctuation, unbalanced closing brackets, lower-casing) and all dehyphenation and alternative readings are generated in a fixed order (VP §2.1). | SPEC §3 | Table-driven unit cases cover each cleanup step and a two-reading line-break DOI. | U | 1.0 |
| FR-037 | Responses are cached persistently in the SQLite `http_cache`, keyed by request fingerprint, with TTLs per category (metadata 7 days, retraction 1 day, negative 1 day). `UNAVAILABLE` responses (429, 5xx, timeouts, anti-bot) are never cached. Offline mode ignores TTLs and flags stale hits. | SPEC §2, OD-6 | Second identical online run within TTL sends zero network requests (transport spy); a 503 is not in the cache afterwards; an expired entry is still used offline and marked `stale`. | I | 1.0 |
| FR-038 | Retries: `Retrying` wraps `RateLimited`, uses bounded backoff and `max_retries`, honours `Retry-After` up to `max_retry_after_s` (beyond it the result is `UNAVAILABLE(rate_limited)`), and never retries 4xx other than 429. Clock and sleeper are injected. | SPEC §2 | `FakeClock` tests: 503-503-200 succeeds after two retries; 404 is not retried; `Retry-After: 7200` returns at once as `rate_limited`. | U | 1.0 |
| FR-039 | Rate limiting per provider follows the default pacing of ARCH §7 (configuration may only tighten it), applies to every attempt, honours header rules (for example OpenAlex `x-ratelimit-remaining-usd`), and blocks the whole provider after a 429. | SPEC §2 | `FakeClock` test: recorded inter-request intervals are never below the configured minimum; a looser configured value is rejected at load. | U | 1.0 |
| FR-040 | Each request has a timeout (`ProviderConfig.timeout_s`); each provider has a per-run request-count budget (`max_requests_per_run`); requests beyond it become `UNAVAILABLE(run_budget_exhausted)` deterministically and are recorded. | SPEC §2 | With a budget of 3 and 5 planned requests, exactly requests 4 and 5 are `run_budget_exhausted`, identically across runs and in replay. | U | 1.0 |
| FR-041 | Within one run, the first outcome for a request fingerprint (including an error) is reused for every identical request (`MemoTransport`); two different outcomes for one fingerprint raise `DeterminismViolation`. | SPEC §2, OD-7 | Fixture 503-then-200 for one fingerprint used by two records gives both records the same outcome, live and on replay. | U | 1.0 |
| FR-042 | Identifier batches are sorted, de-duplicated and chunked by `max_batch`; absence from a batch answer is `NOT_FOUND` only where `batch_absence_means = "not_found"` (doi.org/ra), otherwise the id is retried singly; the cache stores per-id slices. | SPEC §2 | n DOIs use ⌈n / max_batch⌉ doi.org/ra requests; adding one DOI to the `.bib` re-requests only that DOI's chunk slice. | U, I | 1.0 |
| FR-043 | Evidence provenance: every request outcome is an `Exchange` (sanitized URL, allow-listed headers, body SHA-256 or transport error) and the provider builds `Evidence` (provider, adapter version, outcome, reason, `not_found_rule`, JSON paths used, query interpretation). Bodies are stored once by SHA-256 (zlib). Evidence is immutable. Every provider-derived value references evidence. | SPEC §2, SPEC §C | Validators reject a `PROVIDER` provenance without `EvidenceRef`; evidence-store round-trip reproduces ids; a changed response creates new evidence and leaves the old row unchanged. | U, I | 1.0 |
| FR-044 | Retraction and update status is determined from Crossref `updated-by`/`update-to`, OpenAlex `is_retracted`/`is_pulled`, and the local Retraction Watch dataset; it is stored in `RetractionReport` (statuses of `RetractionStatus`, including `ambiguous` on conflict and `none_found` with the sources checked), is orthogonal to the verdict and never asserts "not retracted". | SPEC §2, SPEC §SA | Fixtures: Wakefield (retracted, two sources), a correction, a conflicting `update-to` direction (ambiguous), an unchecked entry (`not_checked`). Rules `CP-STAT-001` (retracted), `CP-STAT-005` (corrected) and `CP-STAT-006` (ambiguous) fire accordingly; `CP-STAT-002`, `-004`, `-007` and `-008` cover expressions of concern, withdrawals, cited notices and reinstatements (RS §15). | U | 1.0 |
| FR-045 | Retraction Watch and the ISSN LTWA are downloaded only by the explicit `citeproof data fetch retraction-watch|ltwa` command into the user cache, versioned by etag or SHA, and indexed in SQLite; the version used is recorded in `SnapshotManifest.datasets` and `SoftwareVersions.datasets`. | SPEC §2, OD-8 | No run downloads a dataset implicitly (socket spy); after `data fetch` against a recorded fixture, lookups return DATASET evidence with the dataset version. | I, E | 1.0 |
| FR-046 | Providers can be enabled and disabled individually in configuration and per command (`verify --providers`); a disabled provider yields `UNAVAILABLE(disabled)` with no request. | SPEC §2, OD-8 | With only `crossref` enabled, no other provider's transport is called; coverage rows show `disabled`. | U, E | 1.0 |
| FR-047 | Provider failures never abort a run. Coverage (`ProviderCoverage`: one row per provider with role, outcome, reason, request count, relevance) is part of every `VerificationResult` and is shown in reports and the UI. | SPEC §2 | With all providers returning 503 (fixture), `check` completes, every entry is `NOT_CHECKED`, and the report lists the reasons. | I, E | 1.0 |

### 3.4 Identity resolution and verdicts

| ID | Requirement | Source | Acceptance criterion | Verif. | Rel. |
|---|---|---|---|---|---|
| FR-060 | Query planning (`core.matching.queries`) runs identifier lookups first (DOI → doi.org/ra → owning registry; arXiv → DataCite 10.48550, then arXiv where permitted), then searches built only from title, author surnames and year when identifier validation fails or no identifier exists. Crossref `query.bibliographic` is built from those fields, never from the raw reference string. | SPEC §3, OD-8 | Plan snapshots for fixture entries match the expected ordered `OutboundQuery` lists; no query contains venue, abstract or raw text. | U | 1.0 |
| FR-061 | Normalization (`core.normalize`) of titles (strict and loose), names (pybtex `Person`: particles, `Jr`, initials; anyascii folding), identifiers, dates, venues (vendored JabRef CC0 and NLM lists, optional LTWA) and pages is deterministic and idempotent, and each transform id is recorded in `Provenance.transforms`. | SPEC §3, SPEC §DD | Hypothesis property tests: `normalize(normalize(x)) == normalize(x)` for every normalizer; transform ids present on normalized values. | U | 1.0 |
| FR-062 | Field comparison uses exact identifier equality and established string-similarity algorithms (indel ratio, Levenshtein ratio, token Jaccard from rapidfuzz) on normalized values. Each `FieldComparison` records comparator id and version, score (6 dp), agreement level (`exact`, `near`, `similar`, `diff`) and the configured integer weight. | SPEC §3 | Table-driven comparator tests; scores serialized with exactly 6 decimal places. | U | 1.0 |
| FR-063 | Matching uses fixed-weight Fellegi–Sunter scoring: integer milli-bit weights per field and agreement level, and thresholds `upper`, `lower` and `ambiguity_margin`, all from configuration. No weights are estimated from data. | SPEC §3, OD-1 | Changing a weight in `[matching.weights]` changes `config_hash` and the decision predictably; AST test finds no EM/estimation code and no learned-linkage dependency (NFR-004). | U | 1.0 |
| FR-064 | Hard identity constraints (conflicting identifiers, title-similarity floor with author overlap or year gap, work-kind conflicts) are evaluated in tri-state; a `false` constraint forbids MATCH regardless of weight; an `unknown` constraint gives `ABSTAIN`. | SPEC §3 | A candidate with a high weight but a different DOI is never MATCH; a candidate with no comparable fields abstains. | U | 1.0 |
| FR-065 | Candidates are grouped into work clusters (shared DOI, arXiv base id, PMID or DBLP key) before any ambiguity test, so one work returned by several registries cannot cause `AMBIGUOUS`. | SPEC §3 | The same work from Crossref, OpenAlex and DBLP forms one cluster and yields `VERIFIED`, not `AMBIGUOUS`. | U | 1.0 |
| FR-066 | Candidate ambiguity is detected: two MATCH candidates from different work clusters within `ambiguity_margin` give `AMBIGUOUS`, with both candidates in `alternatives`. | SPEC §3 | Fixture with two same-title works by the same authors in different years within the margin. | U | 1.0 |
| FR-067 | Explicit abstention: when data is insufficient (no title and no identifier, an unknown constraint, a low-confidence extracted title) the resolver abstains and records why; it never picks a candidate by default. | SPEC §3 | Fixtures with only a year, and with a LOW-confidence title, produce `ABSTAIN` and a trace step naming the abstention rule. | U | 1.0 |
| FR-068 | Every `MatchResult` carries an ordered `trace`; each step names the versioned rule or policy that produced it. | SPEC §3, SPEC §10 | Every trace step in fixture outputs names a rule id with a version suffix. | U | 1.0 |
| FR-069 | Verdicts are exactly the values of `Verdict` (`VERIFIED`, `VERIFIED_WITH_CORRECTIONS`, `METADATA_MISMATCH`, `ID_POINTS_ELSEWHERE`, `IDENTIFIER_CONFLICT`, `HYBRID_SUSPECTED`, `AMBIGUOUS`, `UNVERIFIED`, `UNRESOLVED`, `LIKELY_FABRICATED`, `NOT_CHECKED`), assigned by the decision table of ARCH §5.7 / VP §7 (first matching row wins; the row is recorded in the trace). | SPEC §3, OD-10 | One fixture per table row produces that row's verdict and trace entry. | U | 1.0 |
| FR-070 | A reference is never classified as fabricated solely because search found nothing. `LIKELY_FABRICATED` requires STRONG signals from at least `min_strong_signal_groups` (≥ 2) distinct groups, at least one of them not `search`; at least `min_reachable_providers` (≥ 2) relevant reachable search registries; a loaded relevance table; no MATCH or POSSIBLE candidate; and `verdict.allow_likely_fabricated`. The `VerificationResult` validator enforces this independently of the policy code. | SPEC §3, OD-10 | Hypothesis test over generated signal and coverage sets: no input with only `search` signals, or with one reachable provider, validates as `LIKELY_FABRICATED`. The VP §18 worked examples give the stated verdicts. | U | 1.0 |
| FR-071 | A STRONG signal requires at least one `EvidenceRef` and `basis_confidence` EXACT or HIGH; signal codes, groups and maximum strengths come only from `SIGNAL_CATALOGUE`. | SPEC §1, SPEC §3 | Validator rejects a STRONG signal built on a MEDIUM field, an unknown code, or a group other than the catalogue's. | U | 1.0 |
| FR-072 | Work kind is derived by VP §1.1; work kinds with fewer than two relevant registries (books, theses, reports, standards, software, web pages, other, unknown) can never be `LIKELY_FABRICATED`. | SPEC §3, OD-10 | A thesis, book and software fixture that nothing finds are `UNVERIFIED`. | U | 1.0 |
| FR-073 | The provider relevance table is packaged data (`data/verification/provider_relevance.yaml`), lists every `WorkKind`, and its version and SHA-256 are recorded in each `VerificationResult` and in `SoftwareVersions.data`. | SPEC §3 | Loading an incomplete table fails; the version appears in every verification result. | U | 1.0 |
| FR-074 | `VERIFIED_WITH_CORRECTIONS` versus `METADATA_MISMATCH` is decided by the correctable-differences predicate of VP §3, per field. | SPEC §3, SPEC §5 | Table-driven cases for each field row of VP §3 (year ±1, page range, venue abbreviation, capitalization-only title, reordered authors, different DOI). | U | 1.0 |
| FR-075 | `HYBRID_SUSPECTED` is decided by the hybrid predicate of VP §4 (field groups T, A, V, I split between two candidates of different clusters, both partial weights ≥ `lower`, neither a whole-entry MATCH); the trace records `Sx` and `Sy`. | SPEC §3, SPEC §9 | A fixture with the title of work X and the authors and DOI of work Y is `HYBRID_SUSPECTED`; a fixture with only venue details from Y is not. | U | 1.0 |
| FR-076 | Verdict thresholds can only be raised from the floors (2 reachable providers, 2 strong groups) and are recorded in each result (`VerdictThresholds`). | SPEC §3 | Config with `min_strong_signal_groups = 1` is rejected with `file:line`. | U | 1.0 |

### 3.5 Rule engine

| ID | Requirement | Source | Acceptance criterion | Verif. | Rel. |
|---|---|---|---|---|---|
| FR-090 | Rules are YAML 1.2 files loaded by ruamel.yaml in round-trip mode (no Python object construction, duplicate keys rejected) and validated by the pydantic v2 `Rule` model; every error is reported as `file:line:col: loc: message`. | SPEC §4, OD-11 | Fixtures with a duplicate key, an unknown field, a bad severity and a YAML tag (`!!python/object`) each fail with the right line and column. | U | 1.0 |
| FR-091 | Every loaded rule has a value for each attribute the SPEC requires: unique `id`, `description` and `category`, `preconditions`, validation `conditions`, `severity`, `required_evidence`, `correction_policy`, `applicable_formats` and `applicable_styles`, plus `name`, `scope`, `field`, `message` and `version`. Omitted optional attributes take their documented explicit defaults (no preconditions = always applicable; no required evidence; correction mode `none`; styles `*`), and `rules show` prints all of them. | SPEC §4 | Schema test: a rule missing `id`, `description`, `category`, `conditions`, `severity`, `applicable_formats` or `version` is rejected; `rules show CP-META-002` prints all nine SPEC attributes. | U, E | 1.0 |
| FR-092 | Rules are separated into the categories `syntax`, `integrity`, `metadata`, `duplicates`, `consistency`, `style`, `status`, `coverage`, `extraction` and `engine` (id prefixes `CP-SYN` … `CP-ENG`, ARCH §22). Each rule belongs to exactly one category, and the prefix of a built-in id matches its category. | SPEC §4, SPEC §SA | Test over the built-in catalogue: prefix ↔ category consistent; every category of SPEC §4 and SPEC §SA has at least one built-in rule. | U | 1.0 |
| FR-093 | Conditions use the whitelisted AST only (`exists`, `equals`, `matches`, `in_list`, `similarity`, `check`, `all`, `any`, `not`; exactly one operator per node), evaluated with Kleene three-valued logic without short-circuiting; a null ref is `unknown` except under `exists`; every node value goes into the trace. No `eval`. | SPEC §4, OD-11 | Truth-table tests for `all`/`any`/`not` over {true, false, unknown}; the trace is identical when the children of `all` are reordered; AST test finds no `eval`/`exec`/`compile` in pure layers. | U | 1.0 |
| FR-094 | Named deterministic check functions live in an immutable per-run `CheckRegistry` (built-ins plus plugins from `citeproof.checks`, sorted by name, duplicates rejected); each has a namespaced name, a version, a scope and a params model, and the signature `(facts, params) -> CheckOutcome`. | SPEC §4, OD-11 | A rule naming an unknown check or passing invalid params fails at load; checks are pure (architecture test over `core.rules.checks`). | U | 1.0 |
| FR-095 | Every rule-supplied regular expression uses google-re2 and is compiled at load time. | OD-11 | A pattern with a backreference is rejected at load; `^(a+)+$` on 26 × `a` + `b` evaluates in < 10 ms. | U | 1.0 |
| FR-096 | The loader rejects: duplicate rule ids across packs, ref paths not legal for the rule's scope (`is_legal_ref`), unknown `message` template names, `required_evidence.fields` not in `ProviderFacts`, and correction policies that break RS §6 (autofix without `from_ref` under `evidence.*`; autofix on an identity field without `basis: identifier_lookup`). | SPEC §4, SPEC §5 | One negative fixture per check. | U | 1.0 |
| FR-097 | `required_evidence` semantics (RS §7): if a requirement does not hold, the rule is *not evaluable* for that subject and emits nothing; `source: any` counts distinct source lineages. An unavailable provider therefore never yields a finding. | SPEC §4, OD-9 | With Crossref `UNAVAILABLE` (fixture), `CP-META-002` emits no issue and counts the entry as `not_evaluable`. | U | 1.0 |
| FR-098 | Per-rule applicability counts satisfy `evaluated = not_applicable + not_evaluable + passed + findings + unknown` and are reported. | SPEC §4, SPEC §ST | `RuleApplicability` validator; counts present in the JSON report. | U | 1.0 |
| FR-099 | `applicable_formats` and `applicable_styles` restrict evaluation: a rule is not applicable to subjects from other input formats or under other styles. | SPEC §4 | A rule limited to `bib` does not fire on PDF-only records; a rule limited to `IEEEtran` does not fire under `splncs04`. | U | 1.0 |
| FR-100 | Rules run in one engine pass over all scopes (`entry`, `citation`, `group`, `document`) after all fact-producing stages; issues are sorted once by `issue_sort_key`. | SPEC §4 | Entry-scope rules that use duplicate membership and style comparison facts fire in a full `check` run. | I | 1.0 |
| FR-101 | The built-in rule catalogue of RS §15 ships in `data/rules/*.yaml` (one file per category, RS §2.1); each built-in rule has at least one positive and one negative fixture test; ids are stable and never reused. | SPEC §4, SPEC §10 | A test enumerates RS §15 ids, checks each is loaded and has both fixtures. | U | 1.0 |
| FR-102 | The engine is extensible: rule packs via `rules.paths` or the `citeproof.rulepacks` entry point, with their own id prefix (`CP-` reserved); `rules_hash` covers the bytes of every loaded rule file. | SPEC §4 | A local pack `ACME-META-001` loads and fires; a pack using `CP-` is rejected; editing a pack changes `rules_hash`. | U, E | 1.0 |
| FR-103 | `citeproof rules list|show|validate|schema` lists the catalogue, shows a rule, validates YAML (`file:line:col`) and emits the JSON Schema and legal-path catalogue. `citeproof metrics list|show`, which does the same for metrics, follows in 1.1 (ARCH §20); in 1.0 the metric definitions appear in the JSON and HTML reports (FR-231). | SPEC §4, SPEC §8 | E2E on built-in and broken fixture packs; `validate` exits 2 on errors. | E | 1.0 / 1.1 |

### 3.6 Static-analysis workflow

| ID | Requirement | Source | Acceptance criterion | Verif. | Rel. |
|---|---|---|---|---|---|
| FR-120 | Every issue contains a stable rule identifier and rule version, severity, category, message, the affected reference (`record_id`, `logical_key`, citation key), field, location (file:line:column, or PDF page with bounding box), original value, expected value where available, evidence references and the correction policy (with a fix where one exists). | SPEC §SA, SPEC §7 | `Issue` model validator; the JSON report schema test checks that each issue in the golden reports has every field. | U | 1.0 |
| FR-121 | Issues have stable fingerprints `citeproofIdentity/v1` and `citeproofValue/v1` (ARCH §22) over `logical_key`, field and discriminator, never over line numbers, ordinals or printed labels. | SPEC §SA, OD-11 | Inserting an entry, reordering entries, adding a `\cite` elsewhere and renumbering a PDF bibliography leave every identity fingerprint unchanged (`tests/test_review_contracts.py`). | U | 1.0 |
| FR-122 | Dry-run (`--dry-run`) evaluates everything but writes no project files and no project state (inputs, `.citeproof/`, project store unchanged); `--no-store` additionally skips cache, evidence and snapshot writes. | SPEC §SA, OD-11 | E2E: hash the project tree and project store before and after a dry run: identical; with `--no-store` the user store is unchanged too. | E | 1.0 |
| FR-123 | Severity thresholds: `ci.fail_on` / `--fail-on` set the exit code; the run exits 1 when an unsuppressed finding at or above the threshold exists (with a baseline: a new one, or an updated one with a higher severity, ARCH §22). Exit codes follow ARCH §16. | SPEC §SA, SPEC §RI | E2E matrix over thresholds `info`, `warning`, `error` on one fixture with one finding of each severity. | E | 1.0 |
| FR-124 | Severities can be overridden and rules disabled per project (`rules.severity_overrides`, `rules.disabled`, `off`); the effective severity is reported per rule. | SPEC §4, SPEC §SA | Overriding `CP-STYLE-005` to `off` removes its issues and shows it as disabled in `rules list` and SARIF. | U, E | 1.0 |
| FR-125 | Suppressions require a justification. Inline `citeproof-disable-next-entry RULE[,RULE] -- justification` directives (in `.bib`, `.tex`, `.bbl`) and the external `.citeproof/suppressions.yaml` (rule id, identity, optional value, justification, status, author, optional expiry) are supported. A directive without justification is reported as `CP-ENG-001`, an unused one as `CP-ENG-002`, an expired one (against `as_of_date`) as `CP-ENG-005`. Suppressed issues remain in the output with their suppression, never deleted. | SPEC §SA, OD-11 | Fixture project with each case; external entries without `justification` fail to load; SARIF shows `suppressions[].justification`. | U, E | 1.0 |
| FR-126 | Baselines: `baseline create|show|compare` and `check --baseline/--write-baseline`. Each result has a baseline state: `unchanged` (value fingerprint matches), `updated` (identity only), `new`; unmatched baseline items appear as `absent`. | SPEC §SA, OD-11 | Two-version fixture (`v1.bib`, `v2.bib`) gives the expected state for each issue. | U, E | 1.0 |
| FR-127 | Regression detection between bibliography versions: with `ci.fail_on_regression`, a new issue at or above the threshold or an updated issue with higher severity fails the gate (exit 1); the comparison is also available as `GET /runs/{rid}/compare`. | SPEC §SA | E2E on the two-version fixture: introducing one new error exits 1; fixing one exits 0 and shows it `absent`. | E | 1.0 |
| FR-128 | The effective suppressions, the baseline and the approvals are hashed into `RunManifest.state`. | OD-7, OD-11 | Changing a justification changes `state.suppressions_sha256` and `result_hash`; not changing them leaves both unchanged. | U | 1.0 |

### 3.7 Bibliography correction

| ID | Requirement | Source | Acceptance criterion | Verif. | Rel. |
|---|---|---|---|---|---|
| FR-140 | CiteProof generates a complete corrected BibTeX file: every input entry and block is present, and every change comes from an approved or autofix `FieldDiff` backed by external evidence or a rule. | SPEC §5, SPEC §8 | For each fixture, the corrected file parses, has the same number of entries and blocks as the input, and every changed byte lies in the span of an applied diff. | I | 1.0 |
| FR-141 | Correction is byte-preserving: original citation keys, comments, `@string` macros and macro references, `@preamble`, custom fields, field order, delimiters, whitespace, capitalization braces, `crossref`/`xdata` fields and unresolved entries are kept exactly. | SPEC §5 | Applying an empty diff set yields a byte-identical file; hypothesis test: bytes outside edited value spans are unchanged for random diff sets. | U | 1.0 |
| FR-142 | Written values preserve capitalization protection (`core.corrections.protect`): words that were brace-protected stay protected, and acronyms and proper nouns in a corrected title are protected; non-ASCII is written in the file's existing convention (LaTeX escapes or UTF-8). | SPEC §5 | Correcting `{BERT}: pre-training` keeps `{BERT}`; a title change adding `DNA` writes `{DNA}`. | U | 1.0 |
| FR-143 | A correction to an inherited value targets the parent entry (`FieldDiff.target_record_id`); parent fields are never materialized into children. | SPEC §5 | Fixture: fixing a `booktitle` inherited via `crossref` edits the parent only. | U | 1.0 |
| FR-144 | Every correction is field-level and carries `before`, `after`, `op`, `basis`, `agreeing_lineages` and evidence (or a rule id for pure syntax fixes). ADD inserts at `entry_close_offset`; REMOVE applies to a field only and removing an identifier needs evidence that it points elsewhere. | SPEC §5, SPEC §C | `FieldDiff` validators; the corrections view and the JSON report list the evidence id for every diff. | U | 1.0 |
| FR-145 | No silent substitution of another publication: `AUTOFIX` of identity fields (doi, title, author, year, date, `@type`, eprint, isbn, pmid) only with `basis = identifier_lookup` of an identifier already in the entry; a DOI found by search is always a suggestion; entries with verdict `ID_POINTS_ELSEWHERE`, `IDENTIFIER_CONFLICT`, `HYBRID_SUSPECTED` or `AMBIGUOUS` receive no identity autofix; `requires_agreement` counts distinct source lineages. | SPEC §5, SPEC §C | `Correction` validator rejects each forbidden combination; E2E: `fix --approve-autofix` on the DOI-mismatch fixture changes no identity field. | U, E | 1.0 |
| FR-146 | Unresolved references are never removed: entries are never deleted by any correction or merge; unresolved and uncertain entries are kept unchanged in the corrected file and listed in the review-required file. | SPEC §5, SPEC §DD | Entry count of corrected output always equals the input; `DiffOp` has no entry-level remove. | U, E | 1.0 |
| FR-147 | Correction approval: corrections have states `proposed`, `approved`, `rejected`, `applied`; approvals are stored in the project store as USER evidence keyed by the content identity `correction_id`, survive edits elsewhere in the file and provider refreshes with the same value, and orphaned approvals are reported as `CP-ENG-003`. Bulk approval requires explicit selection. | SPEC §5, SPEC §8 | E2E: approve via API, edit an unrelated entry, re-run: approval still applied; change the proposed value: new proposal, old approval orphaned. | U, E | 1.0 |
| FR-148 | A review-required BibTeX file lists every entry that needs human review (`ReviewRequired` with reasons: verdict, unresolved, low confidence, pending suggestion), with the reasons as comments. | SPEC §8 | Golden output for the benchmark sample project. | I | 1.0 |
| FR-149 | `citeproof fix BIB [TEX…]` writes the corrected and review-required `.bib` and a unified diff to the output directory; by default (dry run) it only prints the diff; input files are never modified in place. | SPEC §5, SPEC §8 | E2E: input bytes unchanged after `fix`; outputs present with `--out`. | E | 1.0 |
| FR-150 | Safe fixes: "Accept all safe fixes" (web corrections page, `citeproof fix --accept-safe`, `POST /runs/{rid}/corrections/accept-safe`) approves in one action exactly the corrections marked `safe` (VERIFICATION_PROTOCOL.md section 14.7): never one of an entry that is not `VERIFIED`/`VERIFIED_WITH_CORRECTIONS`, retracted, a reference-list item, read with low confidence or under review for another reason. The request names the set by its digest; a set that changed since is refused (409) and nothing is approved; repeating it approves nothing new. | SPEC §5, SPEC §8 | Unit: every gate; E2E: API stale digest 409, idempotent repeat, CSRF-protected web form, private hosted sessions see only their own set. | U, E | 1.0 |
| FR-151 | Added fields: a field the entry lacks (journal or booktitle, volume, number, pages, doi) is filled only from the registry record of the confirmed match (Crossref, DataCite, DBLP, arXiv, PubMed; never an aggregator alone, never DBLP venue names, never publisher), never across preprint and published versions or from a record of another kind of publication, never when another retrieved record disagrees, never in a registry's own notation (`Volume 13`, `2_suppl`, `0`, a PDF page span `1--13`, early-access placeholders), never a container field on an entry that inherits from a `crossref`/`xdata` parent (pages and doi only when absent from the whole chain), and never over a value the author wrote. Each written fill is labelled with its registry in the web UI, the diff header and the review-required file (`fill:added`) and can be reverted individually; no non-standard field is written. | SPEC §5 | Unit: one regression test per excluded category; golden CLI `fix --accept-safe`. | U, E | 1.0 |
| FR-152 | Exports reflect current decisions on request: `?decisions=current` on `bib-corrected`, `diff` and `bib-review` applies the decisions stored in the project now; without it the exports are those of the run, byte for byte. | SPEC §8 | E2E: accepted fixes appear with `decisions=current` and not without; other formats refuse the parameter (400). | E | 1.0 |

### 3.8 Citation formatting

| ID | Requirement | Source | Acceptance criterion | Verif. | Rel. |
|---|---|---|---|---|---|
| FR-160 | Supported style families and their official sources: IEEE (`IEEEtran.bst`; CSL `ieee`), ACM (`ACM-Reference-Format.bst`; CSL `association-for-computing-machinery`), Springer (`splncs04.bst`; CSL `springer-basic-brackets`, `springer-lecture-notes-in-computer-science`), Elsevier (`elsarticle-num`, `elsarticle-harv`, `elsarticle-num-names`; CSL `elsevier-with-titles`, `elsevier-harvard`, `elsevier-vancouver`), APA (`apacite.bst`; CSL `apa`), Chicago (CSL `chicago-author-date`, `chicago-notes-bibliography`), Harvard (CSL `harvard-cite-them-right`; `elsarticle-harv`), Vancouver (`vancouver.bst`; CSL `nlm-citation-sequence`), and custom `.bst` or `.csl` files. | SPEC §6 | Each family resolves (`render/styles.py`) and renders a fixture bibliography to the golden output with an available engine; an unknown style name is a usage error listing valid names. | I | 1.0 |
| FR-161 | `.bst` styles render through a real bibtex run in the sandbox (NFR-050): CiteProof writes `job.aux` with fixed file names, validates citation keys, escapes non-ASCII to LaTeX (pylatexenc), locates `.bst` files with `kpsewhich` or uses the user file, and maps the exit status (0 ok, 0 with warnings, 2 error keeping `.bbl`, 1 fatal, signal or timeout discarding output). | SPEC §6, OD-3 | `@pytest.mark.tex` tests for each style of FR-160 and for each exit-status class (vancouver without `journal` gives status 2). | I | 1.0 |
| FR-162 | CSL styles render with pandoc `--sandbox --citeproc` when the `pandoc` extra is installed (preferred), otherwise with citeproc-py; style findings in the documented citeproc-py gap categories (`data/csl_known_gaps.yaml`) are suppressed and listed in `RenderResult.suppressed_categories`. CSL styles and locales come from the vendored pinned snapshot. | SPEC §6, OD-3 | Same bibliography under pandoc and citeproc-py: engine name differs in evidence; a citeproc-py punctuation-in-quote difference produces no `CP-STYLE` issue and is listed as suppressed. | I | 1.0 |
| FR-163 | Every render records RENDER evidence and a `RenderRun` snapshot entry: engine name, version and executable SHA-256, isolation mode, style and locale SHA-256, `max_print_line`, pylatexenc version, input hash; `.bbl`, `.blg` and stdout are stored as blobs. | SPEC §6, OD-3 | Evidence for a fixture render contains every listed field; replay reuses the recorded output. | I | 1.0 |
| FR-164 | Missing engines are reported, never faked: without bibtex, kpsewhich or any CSL engine, and for an untrusted style (a user `.bst`, the citeproc-py fallback) where no OS sandbox exists unless the user allows unsandboxed styles (NFR-052), `RenderResult.status = unavailable` with a reason, `CP-STYLE-004` is emitted, and no style comparison is made. A CSL rendering is never presented as `.bst` output or the reverse. With `--require-engine`, exit 4. | SPEC §6, OD-3 | Tests with `PATH` stripped of each engine; validator rejects an unavailable result with output. | U, I, E | 1.0 |
| FR-165 | Metadata validation and rendered-style validation are separate: verdicts and `CP-META` issues come only from evidence comparison; `CP-STYLE` issues come only from comparing rendered output with the manuscript. | SPEC §6 | Fixture A (correct metadata, wrong printed format) yields only `CP-STYLE`; fixture B (wrong metadata, faithfully rendered) yields only `CP-META`/integrity issues. | I | 1.0 |
| FR-166 | The expected bibliography (decoded rendered `.bbl` or CSL output) is compared with the extracted manuscript bibliography (PDF or `.bbl`) per `RecordLink`, producing `StyleComparison`s (expected and actual record ids, link method, token diff, `style_token_ratio`). | SPEC §6 | Golden comparisons on fixture pairs; a deliberately altered page separator produces a token diff naming that token. | U, I | 1.0 |
| FR-167 | The style is taken from configuration, `--style`, a user style file, or detected from the manuscript (`\bibliographystyle`, `\bibstyle` in `.aux`) and recorded with its content SHA-256 in `RunManifest.style`. | SPEC §6 | Fixture with `\bibliographystyle{IEEEtran}` and no config renders with IEEEtran; the style hash is in the manifest. | U, E | 1.0 |
| FR-168 | `citeproof render BIB --style S [--compare PDF|BBL]` renders and optionally compares; `citeproof engines` and `GET /engines` report availability and versions of bibtex, kpsewhich, biber, pandoc, bwrap and prlimit. | SPEC §6, SPEC §8 | E2E with and without TeX on `PATH`. | E | 1.0 |

### 3.9 Manuscript consistency

| ID | Requirement | Source | Acceptance criterion | Verif. | Rel. |
|---|---|---|---|---|---|
| FR-180 | Records are aligned across artifacts (`RecordLink`: `key`, then `hyperref_anchor`, then `label`, then fixed-weight `metadata` with abstention, `order` only as the weakest method), each with an uncertainty. | SPEC §7 | Fixture with `.bib` + `.bbl` + PDF: every link uses the strongest available method; an ambiguous metadata link abstains. | U | 1.0 |
| FR-181 | Missing references: a cited key or printed label with no bibliography entry yields `CP-COV-001` with each citing location. | SPEC §7, SPEC §SA | Fixture with one undefined `\cite` and one PDF `[41]` beyond a 40-entry list. | I | 1.0 |
| FR-182 | Uncited entries: a bibliography entry never cited yields `CP-COV-002` (not raised for `\nocite{*}`, which is reported as a document fact). | SPEC §7, SPEC §SA | Fixture with two uncited entries and a `\nocite{*}` variant. | I | 1.0 |
| FR-183 | Duplicate publications are reported in the manuscript context (`CP-DUP-001..004`), including a cited key that is not the canonical key of its group (`CP-DUP-003`) and two keys of one publication that are both cited (`CP-DUP-004`). | SPEC §7 | Fixture where two keys of one paper are both cited. | I | 1.0 |
| FR-184 | Inconsistent venue abbreviations across entries (abbreviated in some, full in others) yield `CP-CONS-001`, naming the entries of each form. | SPEC §7 | Fixture with "IEEE Trans. Pattern Anal. Mach. Intell." and "IEEE Transactions on Pattern Analysis and Machine Intelligence". | U | 1.0 |
| FR-185 | Inconsistent author formatting (initials versus full given names, name order) yields `CP-CONS-002`. | SPEC §7 | Fixture mixing `J. Smith` and `John Smith` forms. | U | 1.0 |
| FR-186 | Title capitalization issues (acronyms and proper nouns not protected for the style, so the style would lowercase them) yield `CP-CONS-003` with the protected form as the expected value. | SPEC §7 | Fixture `title = {Deep learning for MRI}` under a sentence-casing style. | U | 1.0 |
| FR-187 | Citation ordering violations (numeric labels not in first-citation order for unsorted styles, or bibliography not alphabetical for sorted styles) yield `CP-STYLE-002` (citation order), `CP-STYLE-008` (reference list not sorted) and `CP-STYLE-009` (unsorted citation group); numbering gaps and duplicate labels yield `CP-STYLE-006` and `CP-STYLE-007`. | SPEC §7 | Fixtures for both style kinds. | U | 1.0 |
| FR-188 | Explicitly detectable author or year attribution mismatches (a narrative citation such as "Smith et al. (2019) [12]" or `\citet{key}` text whose printed author family or year disagrees with the resolved entry) yield `CP-CONS-004`. Nothing is inferred from the content of sentences. | SPEC §7 | Fixture "Jones (2018) [3]" where entry 3 is Smith 2019 gives one issue; a sentence that merely mentions a topic gives none. | U | 1.0 |
| FR-189 | Each manuscript finding gives the manuscript page number (physical page and page label for PDFs, or `.tex` file and line, with the page from `.synctex` when present), the reference identifiers (key, printed label, `logical_key`), the applicable rule ids and a proposed correction (`ManuscriptSuggestion`); when no page can be determined, `page_unavailable_reason` says why. | SPEC §7 | Every coverage and consistency issue in the fixture reports has a page or a reason; suggestions export lists them. | I | 1.0 |

### 3.10 Duplicate detection

| ID | Requirement | Source | Acceptance criterion | Verif. | Rel. |
|---|---|---|---|---|---|
| FR-200 | The duplicate engine (`core.duplicates`) detects each case of SPEC §DD; each case has a labelled fixture pair and the expected class: (a) identical citation keys → `CP-SYN-002` and a `KeyRename` proposal; (b) identical publication under different keys → confirmed or probable; (c) identical normalized DOIs → confirmed; (d) titles differing in capitalization or punctuation → probable (or confirmed with an identifier); (e) minor title variations → probable, while "X" and "X: Erratum" or "Part I/Part II" are not merged; (f) abbreviated or differently formatted author names → probable; (g) different venue abbreviations → probable; (h) incomplete metadata → missing fields neither agree nor disagree, conflicting identifiers → unrelated (cannot-link); (i) preprint and published versions → related `preprint_of`; (j) conference paper and extended journal version → related `extended_version` (journal year strictly later). | SPEC §DD | One fixture per case (a)–(j) produces the stated class; the benchmark duplicate set reports per-case precision and recall. | U, B | 1.0 |
| FR-201 | Pairs are classified as confirmed, probable, related or unrelated by the ordered rules of ARCH §23 (identifier rules, registry relations, cannot-links, then fixed-weight Fellegi–Sunter at or above `duplicates.upper`). Related pairs never form groups; they are `RelatedLink`s (also erratum and retraction-notice links). | SPEC §DD, OD-12 | Each `PairDecision` records the rule that decided it; no `DuplicateGroup` has class related or unrelated. | U | 1.0 |
| FR-202 | Duplicates are represented as groups built by greedy constrained union-find; at every merge the cannot-link predicates are checked for every cross-cluster member pair, independently of blocking, so conflicting identifiers are never grouped transitively. Refused merges are logged. | SPEC §DD, OD-12 | A (DOI x), B (no DOI, similar to both), C (DOI y): A and C are never in one group; `refused_merges` names the pair; `DuplicateGroup` validator rejects a cannot-link pair inside a group. | U | 1.0 |
| FR-203 | For every group the output provides: all citation keys, the original records (raw text and spans), matching evidence (pair decisions with comparisons and weights), triggered rule ids, the recommended canonical entry with its reason (most-cited key, verified DOI, published version, completeness, file order, key), the proposed field-level consolidation (docs/research/11 §5.2 policy; custom fields never dropped), and the citation-key migration map. | SPEC §DD | The JSON duplicate export of the fixture project contains every listed item for every group; validators check that the canonical record is a member and every migration points to its key. | U, I | 1.0 |
| FR-204 | The key migration map is flattened and cycle-free (a cycle is an error); keys are compared case-insensitively for bibtex and exactly for biber; `.bib`-internal references (`crossref`, `xref`, `xdata`, `related`, `ids`, `set`) are rewritten with it. | SPEC §DD | Chain a→b→c flattens to a→c, b→c; a cycle raises; case rules follow the detected backend. | U | 1.0 |
| FR-205 | Entries are never removed automatically. Merging (`dedupe --merge probable` or approved consolidation) keeps non-canonical entries as `@comment` blocks or as biblatex `ids` aliases, and is not offered for a key whose citation usage is unknown (no `.tex`, `.aux` or PDF citation data given) unless the old key stays resolvable through an `ids` alias. | SPEC §DD, OD-12 | E2E: merge without manuscript sources is refused with a message naming the keys; with sources, the old entries remain as `@comment` and the entry count of non-comment entries drops only by the approved merges. | E | 1.0 |
| FR-206 | When LaTeX sources are available, citation keys are migrated by a parser-based, byte-preserving rewrite (`formats.latex.keymigrate`): only keys inside `\cite`-family and `\nocite` arguments change, never text in comments or verbatim; every unedited byte is unchanged (checked invariant). `migrate-keys --map MAP TEX…` prints a unified diff by default and writes only with `--write`. | SPEC §DD, OD-12 | Hypothesis test over generated `.tex` files: output equals input outside rewritten key spans; E2E dry run leaves files unchanged. | U, E | 1.0 |
| FR-207 | `citeproof dedupe BIB…` reports groups, related links, canonical entries and the migration map, and exports them (JSON, CSV, migration map file). | SPEC §DD, SPEC §RI | E2E on the duplicate fixture. | E | 1.0 |

### 3.11 Statistics

| ID | Requirement | Source | Acceptance criterion | Verif. | Rel. |
|---|---|---|---|---|---|
| FR-230 | Descriptive metrics are provided for: bibliography size (`bibliography_size`), unique publications (`unique_publications`), duplicate groups (`duplicate_groups`, `duplicate_rate`), publication years (`year_distribution`), publication types (`type_distribution`), venues (`venue_distribution`), publishers (`publisher_distribution`), authors (`author_distribution`), citation frequencies (`citation_frequency`), self-citation (`self_citation_ratio`), DOI coverage (`doi_coverage`), metadata completeness (`field_completeness`, per required field), verification outcomes (`verdict_distribution`, `retraction_status_distribution`) and citation style violations (`style_violation_count`, per rule), plus the further metrics of the normative catalogue `docs/STATISTICS.md` §4 (`related_link_count`, `citation_occurrence_count`, `cited_entry_ratio`, `entry_completeness`, `verified_ratio`, `provider_outcome_distribution`, `style_violation_rate`; 23 metrics in total). | SPEC §ST | Each metric key is defined in `data/metrics/*.yaml` and computed on the fixture project with hand-checked expected values. | U | 1.0 |
| FR-231 | Every metric has a formally documented `MetricDefinition`: definition, numerator, denominator, applicability conditions and missing-data policy; the loader rejects a definition missing any of them; the JSON and HTML reports show it next to the value (and `citeproof metrics show KEY` prints it from 1.1). | SPEC §ST, OD-13 | Schema test with one negative fixture per missing attribute. | U, E | 1.0 |
| FR-232 | Metrics are computed for both populations, `original_entries` and `unique_publications` (confirmed and probable groups collapsed; related links not collapsed), where applicable; non-applicable combinations are stated as such. | SPEC §ST, OD-13 | Fixture with 10 entries in 7 unique publications: both rows present with the right denominators. | U | 1.0 |
| FR-233 | Arithmetic is exact: integer numerators and denominators; values as decimal strings rounded to 6 places with ROUND_HALF_EVEN; denominator 0 gives `null`; distributions sum to the numerator; unknown evaluations are counted in `excluded_unknown`. | SPEC §ST | `MetricValue` validators; property test that ratios satisfy n ≤ d and value = `ratio_value(n, d)`. | U | 1.0 |
| FR-234 | No arbitrary weighted or composite quality score exists anywhere (metrics, reports, UI, API). | SPEC §ST, OD-13 | Test: no `MetricKind` or metric definition combines other metrics; template scan finds no "score" field other than match scores. | U | 1.0 |
| FR-235 | `self_citation_ratio` uses `Document.manuscript_authors` (from `.tex` `\author`, the PDF title page with uncertainty, or `[manuscript] authors`); it is not applicable when that list is empty. | SPEC §ST | Fixtures with and without manuscript authors. | U | 1.0 |
| FR-236 | Statistics appear in the JSON, CSV and HTML reports of `check`; the separate `citeproof stats` command, `GET /runs/{rid}/stats`, `GET /metrics` and the Statistics page follow in 1.1. | SPEC §ST, SPEC §8 | Golden reports contain the metric table; 1.1 E2E for the command, endpoints and page. | E | 1.0 / 1.1 |

### 3.12 Snapshots, replay and offline operation

| ID | Requirement | Source | Acceptance criterion | Verif. | Rel. |
|---|---|---|---|---|---|
| FR-250 | Every run (online, offline or replay; with or without providers) creates an evidence snapshot with entries of kind `http`, `dataset` and `render`; `snapshot_id` is a content hash over format, `as_of_date`, datasets and sorted entries and is never null. | OD-7 | A run with all providers disabled still has a `snapshot_id`; two runs with the same exchanges have the same id. | U, I | 1.0 |
| FR-251 | `citeproof snapshot export|import|list|show` exports a snapshot as a deterministic `.cpsnap` ZIP (sorted members, fixed timestamps 1980-01-01, mode 0644, fixed DEFLATE level) and imports it after verifying member names, sizes, every blob hash, every exchange, lookup and run id, and the snapshot id. | OD-7 | Exporting the same snapshot twice gives byte-identical files; tampered, zip-slip and oversized bundles are rejected with exit 5. | U, E | 1.0 |
| FR-252 | Offline replay (`citeproof replay SNAPSHOT INPUTS…` or `check --replay`) re-runs analysis purely from a snapshot: no network transport is constructed; recorded responses, transport errors, dataset lookups and renders are reproduced; a miss is `UNAVAILABLE(not_in_snapshot)`, or exit 5 under `--strict`; a different local engine or style is `CP-ENG-004` (lenient) or a failure (strict). | OD-7, SPEC §RI | Replay of every recorded E2E scenario (including a timeout and a 503-then-200) gives the original `result_hash` with sockets blocked. | E | 1.0 |
| FR-253 | `check --self-check` replays the run's own snapshot immediately and compares result hashes; a mismatch is `DeterminismViolation` (exit 70). | OD-7 | E2E on fixture projects passes; an injected nondeterministic check makes it exit 70. | E | 1.0 |
| FR-254 | `as_of_date` is an explicit run input (`--as-of`, default today's UTC date taken once at run start), recorded in the snapshot; in replay it comes from the snapshot and a conflicting `--as-of` is a usage error. It is the only notion of "today" in the core. | OD-7 | Replay a year later gives the same result; `--as-of` conflicting with the snapshot exits 2. | U, E | 1.0 |
| FR-255 | Offline mode (`--offline`, `network.mode = offline`) answers only from the cache; misses are `UNAVAILABLE(offline)` and recorded. | OD-8 | E2E with sockets blocked: run completes; unanswered lookups show `offline`. | E | 1.0 |
| FR-256 | Snapshots referenced by runs or baselines are pinned; `citeproof cache stats|prune|clear` maintains the store, and `prune` never removes pinned blobs. | OD-6, OD-7 | Prune after a baseline is set keeps its snapshot importable and replayable. | I | 1.0 |

### 3.13 Reports and exports

| ID | Requirement | Source | Acceptance criterion | Verif. | Rel. |
|---|---|---|---|---|---|
| FR-260 | JSON report: the full `Report` (manifest, `AnalysisResult`, rule descriptors) in export form (`export_json`, PRIVATE fields dropped), with a published JSON Schema generated from the models. | SPEC §8, SPEC §RI | Golden JSON reports validate against the exported schema; no `host` key in default exports. | U, E | 1.0 |
| FR-261 | CSV reports for issues, references (verdicts) and metrics: RFC 4180, UTF-8, fixed column order, stably sorted rows, and a header comment with config hash, rules hash, snapshot id and versions. | SPEC §8, SPEC §RI | Golden CSV files; parsing with Python `csv` round-trips. | U | 1.0 |
| FR-262 | SARIF 2.1.0: rules as `reportingDescriptor`s, logical and physical locations (`columnKind: unicodeCodePoints`; PDF page and bbox in `region.properties`), `partialFingerprints`, `suppressions` and `baselineState` on all results or none, `run.properties` with config hash, rules hash, snapshot id and versions. Every SARIF output is validated against the vendored official schema with jsonschema and by `report.sarif_validate`. | SPEC §RI, OD-11 | Golden SARIF validates; a hand-broken log (baselineState on some results only, wrong `ruleIndex`) is rejected by `sarif_validate`. | U | 1.0 |
| FR-263 | Interactive HTML report: one self-contained file (embedded CSS, no external requests) built from the same templates as the web UI; readable without JavaScript; embedded vanilla JS adds filtering, sorting and diff toggling; it contains reference-level and field-level results, issues, evidence summaries, duplicates, statistics and the manifest. | SPEC §8, SPEC §RI | Golden HTML report: no `http(s)://` resource references; all tables present with JS disabled (parsed by lxml); the JS file passes a test that it touches no network APIs. | U, E | 1.0 |
| FR-264 | BibTeX exports: corrected (FR-140), extracted (FR-022), review-required (FR-148). | SPEC §8, SPEC §RI | Each export is produced by `check --format bib` and via the API exports endpoint. | E | 1.0 |
| FR-265 | Unified diffs: original versus corrected `.bib`, and original versus migrated `.tex` (standard `diff -u` format, `a/` and `b/` project-relative paths). | SPEC §8, SPEC §RI | `patch -p1 --dry-run` applies each golden diff cleanly to the original. | I | 1.0 |
| FR-266 | Manuscript correction suggestions export (`ManuscriptSuggestion`s: location with page or line, key, rule ids, original and proposed text, evidence) as JSON and as a plain-text list sorted by location. | SPEC §8 | Golden suggestions file for the consistency fixture. | U | 1.0 |
| FR-267 | Duplicate groups and citation-key migration maps are exportable as JSON and CSV. | SPEC §RI | Golden files; the migration map JSON is accepted by `migrate-keys --map`. | U, E | 1.0 |
| FR-268 | Every report and export records the config hash, rules hash, state hashes, style SHA-256, software versions, snapshot id, `as_of_date` and result hash (`RunManifest`). | OD-7 | Test over every format: these values are present (SARIF `run.properties`, CSV header comment, HTML footer, JSON manifest, `.bib` header comment, diff header). | U | 1.0 |
| FR-269 | Reports are written to `--out` in the formats selected by `--format json,csv,sarif,html,bib,diff`, and are also available through the API exports endpoint and the UI. | SPEC §8 | E2E for each format value. | E | 1.0 |

### 3.14 Command-line interface

| ID | Requirement | Source | Acceptance criterion | Verif. | Rel. |
|---|---|---|---|---|---|
| FR-280 | The `citeproof` CLI (typer) provides the 1.0 commands `check`, `verify`, `extract`, `fix`, `dedupe`, `migrate-keys`, `render`, `replay`, `snapshot`, `baseline`, `suppress`, `rules`, `data fetch`, `cache`, `config`, `engines`, `serve` and `version`, with the global options of ARCH §20; `stats` and `metrics` follow in 1.1. | SPEC §8, SPEC §RI | E2E: `--help` for each command; one functional test per command on fixtures. | E | 1.0 |
| FR-281 | The CLI is suitable for continuous integration: non-interactive, deterministic exit codes (ARCH §16), `--quiet`, `--no-color`, SARIF output, baseline gating, and fully functional offline or in replay with no network. | SPEC §RI | E2E: the documented CI command (`check refs.bib main.tex --format sarif --fail-on error --baseline …`) in replay mode exits 0/1 as expected; no prompt is ever issued (stdin closed). | E | 1.0 |
| FR-282 | `citeproof config show|validate|hash` shows the effective configuration with secrets masked, validates it (unknown keys with `file:line`) and prints the config hash. Precedence: defaults < user file < project file < environment (secrets only) < CLI `--set` and flags. | SPEC §10, OD-8 | E2E: masked output never contains a configured key; precedence matrix test. | U, E | 1.0 |
| FR-283 | `citeproof suppress add|list|remove` manages external suppressions and requires `--justification`. | SPEC §SA | E2E: `add` without justification exits 2. | E | 1.0 |

### 3.15 REST API

| ID | Requirement | Source | Acceptance criterion | Verif. | Rel. |
|---|---|---|---|---|---|
| FR-300 | A REST API under `/api/v1` (FastAPI, `citeproof[api]` extra, served by `citeproof serve`) provides the 1.0 endpoints of ARCH §18: health, version, engines, providers, projects and inputs, runs (start, status, manifest), records and record detail, issues, evidence and raw body, duplicates and migration map, corrections and `PATCH /corrections/{cid}`, suppressions, baseline, snapshots (list, show, export, import) and exports. Citations, render, stats, metrics, rules CRUD/validate, rule-config and compare are also in 1.0 (OD-15). | SPEC §8 | `TestClient` tests for every 1.0 endpoint on a fixture project; the OpenAPI document lists exactly the implemented endpoints. | E | 1.0 |
| FR-301 | API routers and web views call only `pipeline.services`, so API and UI return the same data. | SPEC §8 | Architecture test on imports; one test compares record detail from the API with the page's data. | U, E | 1.0 |
| FR-302 | Errors are RFC 9457 `application/problem+json` with `type = urn:citeproof:error:<code>` and the status mapping of ARCH §16. | SPEC §8 | One test per error class. | E | 1.0 |
| FR-303 | Lists are stably sorted and paginated with an opaque cursor; bodies use the canonical models in export form. | SPEC §8, OD-7 | Paging through issues returns each exactly once in `issue_sort_key` order. | E | 1.0 |
| FR-304 | Correction approval through the API records USER evidence and is visible in later runs (FR-147). | SPEC §8 | E2E PATCH then re-run. | E | 1.0 |

### 3.16 Web interface

| ID | Requirement | Source | Acceptance criterion | Verif. | Rel. |
|---|---|---|---|---|---|
| FR-320 | A server-rendered web interface (Jinja2 + vanilla JS/CSS, no build step) provides the 1.0 pages Projects, Run overview, References, Reference detail, Issues, Evidence, Duplicates and Corrections; the pages Citations, Style, Statistics, Rules, Suppressions and baseline, Snapshots and Settings follow in 1.1 (ARCH §19). | SPEC §8, OD-5 | E2E: every 1.0 page returns 200 with real fixture data and no JS. | E | 1.0 / 1.1 |
| FR-321 | Reference-level and field-level audit results: the References table (key, verdict, issues, providers reached, retraction status, filterable) and the Reference detail page (field-by-field original versus each provider value with evidence links, match trace, issues, proposed diffs). | SPEC §8 | E2E: detail page of a `VERIFIED_WITH_CORRECTIONS` fixture shows each differing field with its evidence link. | E | 1.0 |
| FR-322 | Evidence inspection: request (sanitized URL and the exact query fields sent), status, outcome and reason, hashes, JSON paths used, and the raw body as escaped text or a `text/plain` attachment. | SPEC §8, OD-8 | E2E: a body containing `<script>` renders escaped; download has `nosniff`. | E | 1.0 |
| FR-323 | Rule configuration: through the project configuration file and CLI (`rules`, `config`), the rule-config API, and the Rules page (catalogue with default and effective severity, per-project overrides and disabling, YAML validation form). | SPEC §8 | E2E via config file and via the rule-config API (the Rules page follows in the web UI phase), with the change visible in the next run's effective severities. | E | 1.0 |
| FR-324 | Correction approval: approve or reject each proposed diff; bulk approval only for explicitly selected rows; state-changing forms carry CSRF tokens. | SPEC §8, SPEC §5 | E2E: POST without CSRF token is rejected; approve-all without selection is impossible. | E | 1.0 |
| FR-325 | Export: every export format of FR-269 can be downloaded from a run page. | SPEC §8 | E2E download of each format; bytes equal the CLI output for the same run. | E | 1.0 |
| FR-326 | Run progress is shown with an `aria-live` region; runs are executed by a single run worker. | SPEC §8 | E2E: starting two runs queues the second. | E | 1.0 |

### 3.17 Evaluation

| ID | Requirement | Source | Acceptance criterion | Verif. | Rel. |
|---|---|---|---|---|---|
| FR-350 | A reproducible benchmark exists with labelled ground truth in seven categories: genuine references, synthetically fabricated references, corrupted metadata, DOI mismatches, hybrid references, duplicate records, and legitimate references without DOIs (including books, theses and software). Each item records its source and licence; synthetic items are produced by a deterministic, seeded generator whose recipe is documented in EVALUATION.md (development tooling, not shipped). All provider answers are stored as snapshots, so the benchmark runs offline. | SPEC §9 | The harness verifies the dataset manifest hash and runs end to end in replay with sockets blocked. | B | 1.0 |
| FR-351 | The harness computes, with formulas defined in EVALUATION.md: identity-resolution precision and recall; fabricated-reference detection precision and recall; false accusation rate (genuine references given `LIKELY_FABRICATED`, and separately given any of `LIKELY_FABRICATED`, `ID_POINTS_ELSEWHERE`, `IDENTIFIER_CONFLICT`, `HYBRID_SUSPECTED`); metadata correction accuracy (proposed diffs equal to gold values); PDF extraction accuracy (entry boundaries and per-field exact match against hyperref oracles and gold); style-violation detection precision and recall; manuscript-consistency detection precision and recall; execution time per stage; API request count per provider; deterministic reproducibility (result-hash equality across 3 processes, 3 `PYTHONHASHSEED` values and replay). | SPEC §9 | Benchmark report contains every metric with counts (numerator and denominator), not only ratios. | B | 1.0 |
| FR-352 | Ablation experiments compare matching algorithms (comparator sets and weight tables), rule configurations (rule packs and severity sets) and provider combinations (subsets of the 1.0 providers), all replayed from the same snapshots. | SPEC §9 | The benchmark report contains one table per ablation axis; each row records its config hash. | B | 1.0 |
| FR-353 | Release gates on the benchmark under the default configuration: zero genuine references `LIKELY_FABRICATED`; ≤ 1 % of genuine references in the wider accusation set of FR-351; identity-resolution precision ≥ 0.99 and recall ≥ 0.95; PDF entry-boundary accuracy ≥ 0.98; deterministic reproducibility 100 %. EVALUATION.md may only tighten these. *(Status of the benchmark run of 2026-12-15: not met. `citeproof-bench gate --level release` exits 1 on the v1 pilot, run in the public-track configuration (Semantic Scholar, PubMed, Europe PMC and Retraction Watch disabled), not the default configuration; zero genuine references were accused, but no reference of any class was accused (LIKELY_FABRICATED never occurred), so the zero-accusation requirement is not informative on this recording; reproducibility was 324/324 on one machine; identity resolution, PDF entry boundaries and other EVALUATION.md §10 targets were missed. The misses are open known limitations awaiting a maintainer decision, EVALUATION.md §13.4 and §13.19.)* | SPEC §9, OD-10 | Benchmark run in CI on release branches fails if a gate is missed. | B | 1.0 |
| FR-354 | The benchmark includes the external Badalova & Mayr set (suite `X`, 104 references, CC BY 4.0, pinned Zenodo version and SHA-256), converted without inference, and compares CiteProof with the six published tools on the same references with exact McNemar tests and Holm correction. | SPEC §9 | `bench/tests/external/`; the converted files reproduce byte for byte from the pinned download; the bench report has the comparison table. | B | 1.0 |
| FR-355 | Gold provenance is explicit: every gold item records its source, licence and adjudication status. Gold derived from registry records is labelled `registry-derived, not human-verified` until a person has checked it, a 20% double-check sheet with landing-page links is produced for the maintainer, and no agreement figure is reported before it is filled in. Splits are assigned from the work anchor before any scoring, and thresholds are never fitted on the test split. | SPEC §9, EVALUATION.md §1 | `bench/tests/corpus/` (gold validators, double-check sample, no split leakage); `citeproof-bench verify`. | B | 1.0 |

### 3.18 Engineering practice

| ID | Requirement | Source | Acceptance criterion | Verif. | Rel. |
|---|---|---|---|---|---|
| FR-370 | The documents REQUIREMENTS.md, ARCHITECTURE.md, RULE_SPECIFICATION.md, VERIFICATION_PROTOCOL.md and EVALUATION.md exist at the repository root. | SPEC §10 | A repository test asserts that each file exists and is non-empty. | U | 1.0 |
| FR-371 | Existing open-source tools and external API documentation are reviewed and the review is kept current: the notes `docs/research/01` to `11`; each provider module docstring cites the API documentation it implements and the date it was checked. | SPEC §10 | Test: every provider module docstring contains a documentation URL and an ISO date. | U | 1.0 |
| FR-372 | Established libraries are reused where appropriate (bibtexparser, pybtex, pylatexenc, anyascii, rapidfuzz, pdfplumber, pypdfium2, citeproc-py, google-re2, lxml, pydantic, ruamel.yaml, httpx, tenacity, typer, jinja2, jsonschema, FastAPI) instead of reimplementing them. | SPEC §10, OD-4 | `pyproject.toml` declares them with the ADR-015 pin policy; lock/pin/environment agreement test passes. | U | 1.0 |
| FR-373 | The deterministic core is implemented and tested before the frontend: the API and web layers depend only on `pipeline.services`, and the UI milestones followed the core milestones. | SPEC §10 | Layering tests (`tests/test_architecture.py`). | U | 1.0 |
| FR-374 | Comprehensive tests exist at every level: unit, integration, regression (golden reports and replay equality) and end-to-end (CLI, API, UI pages); CI runs them on Python 3.12, 3.13 and 3.14. | SPEC §10 | CI configuration runs all markers; every requirement in this document names at least one test that passes. | U, I, E | 1.0 |
| FR-375 | Every implemented feature is functional and tested; production paths contain no placeholder results, simulated verification or hard-coded demonstration data. A feature that is not yet available reports that it is unavailable (or is absent), never fake output. | SPEC §10, OD-14 | Test scans `src/citeproof` (excluding test fixtures) for demo and sample data markers and for hard-coded verdicts; every `PLANNED` module is not reachable from the CLI, API or UI. | U | 1.0 |

---

## 4. Non-functional requirements

### 4.1 No AI or ML

| ID | Requirement | Source | Acceptance criterion | Verif. | Rel. |
|---|---|---|---|---|---|
| NFR-001 | No artificial-intelligence or machine-learning component exists in any application component: no LLM APIs or clients, no inference, embeddings, neural or CRF classifiers, vector databases or agent-based runtime processing. | SPEC §C, SPEC §RI, OD-1 | `test_forbidden_dependencies`, `test_declared_dependencies_exclude_forbidden` and `test_resolved_environment_excludes_forbidden` pass for imports, declared dependencies, the installed environment and `uv.lock` against the forbidden list (torch, tensorflow, transformers, sentence-transformers, huggingface_hub, tokenizers, scikit-learn, scipy, splink, dedupe, recordlinkage, nltk, spacy, onnxruntime, faiss, chromadb, openai, anthropic, langchain, …). | U | 1.0 |
| NFR-002 | No ML-based PDF extraction: no GROBID, CERMINE, AnyStyle, PyMuPDF/pymupdf4llm, docling, unstructured, layoutparser, refextract or OCR engine. | SPEC §C, OD-1, OD-2 | Same tests; the PDF adapter imports only pdfplumber, pdfminer.six (parser only) and pypdfium2. | U | 1.0 |
| NFR-003 | No AI service is a runtime dependency: no code path contacts an AI service and the tool works fully without one. | SPEC §C, SPEC §10 | Test: no AI-service host names or SDKs in `src/`; the full E2E suite passes with sockets limited to the recorded fixtures. | U, E | 1.0 |
| NFR-004 | All decisions are made by deterministic algorithms, explicit rules, formal style specifications or retrieved metadata. Every weight and threshold is an explicit configured or packaged value; nothing is learned or estimated from data at runtime (Fellegi–Sunter only with fixed weights). | SPEC §C, OD-1 | Config and packaged data hold every weight (hashed); AST test finds no estimation/training code. | U | 1.0 |
| NFR-005 | No bibliographic fact is generated or inferred without external evidence: provider-derived values need an `EvidenceRef`; autofix values come only from `evidence.*`; diffs need evidence or a rule id. | SPEC §C | Model validators (C4 in ARCH §1) with negative tests. | U | 1.0 |

### 4.2 Determinism and reproducibility

| ID | Requirement | Source | Acceptance criterion | Verif. | Rel. |
|---|---|---|---|---|---|
| NFR-010 | Identical input bytes, configuration (`config_hash`), rule set (`rules_hash`), software versions, evidence snapshot (`snapshot_id`, fixing `as_of_date`), project state and resolved style give an identical `result_hash`, and every export except the manifest's VOLATILE and PRIVATE fields is byte-identical. | SPEC §C, SPEC §RI, OD-7 | Two-process golden test per fixture PDF and `.bib`: identical hashes and byte-identical exports. | E | 1.0 |
| NFR-011 | Results do not depend on hash randomization, set ordering, dictionary insertion order from external data, thread timing or the file-system order. | SPEC §C | `test_hash_independent_of_pythonhashseed` under 3 seeds; AST lint for unsorted set iteration; provider mappings sort relations and updates. | U | 1.0 |
| NFR-012 | An online run and its replay give the same `result_hash` (run mode and paths are not part of the hashed tuple). | OD-7 | Replay equality for every recorded E2E scenario. | E | 1.0 |
| NFR-013 | The result hash excludes timestamps, durations, host data, cache flags and raw engine messages (VOLATILE); hashed free text is `DeterministicText` (no object reprs, no host paths other than `/work`). | OD-7 | VOLATILE exclusion tests; validator rejects `0x7f…` reprs and absolute paths. | U | 1.0 |
| NFR-014 | All outputs are stably sorted by declared total keys and validated (`AnalysisResult` validators, `issue_sort_key`). | OD-7 | Validators reject unsorted or duplicate collections. | U | 1.0 |
| NFR-015 | Pure layers (`model`, `config` except the loader, `core`, `formats`, `extract`, `report`, `providers`) read no clock, randomness, environment, file system, network or database. | SPEC §C | `tests/test_architecture.py` purity tests. | U | 1.0 |
| NFR-016 | Numbers are deterministic: integer milli-bit weights, signed integer centipoint coordinates, scores rounded to 6 decimals before comparison, exact rational metrics. | SPEC §C | Model tests; no float in hashed models except `Score`. | U | 1.0 |
| NFR-017 | Output-affecting dependencies are pinned exactly, the full closure is locked in `uv.lock`, and installed versions (plus Python minor version and `unicodedata.unidata_version`, engines, plugins, packaged-data hashes and dataset versions) are recorded in `SoftwareVersions`. Equality is promised within one Python minor version. | SPEC §C, OD-7 | `test_lockfile_agrees_with_exact_pins_and_environment`; manifest contains all version fields. | U | 1.0 |
| NFR-018 | External engines run with `LC_ALL=C`, `SOURCE_DATE_EPOCH=0`, fixed `max_print_line` and a fixed `/work` directory, so the same engine, style and input give the same output. | SPEC §C, OD-3 | Two sandboxed runs of each style give byte-identical `.bbl` files. | I | 1.0 |
| NFR-019 | Providers run sequentially in 1.0; any later concurrency never decides order (results keyed and sorted after collection). | SPEC §C | Orchestrator test with a fixture transport that answers in reverse order. | U | 1.0 |

### 4.3 Privacy and local-first operation

| ID | Requirement | Source | Acceptance criterion | Verif. | Rel. |
|---|---|---|---|---|---|
| NFR-030 | Only `OutboundQuery` data can leave the machine: for lookups, one persistent identifier present in the input of a permitted type; for searches, a title (≤ 512 characters, no control characters), at most 10 surnames without whitespace, and a year. Manuscript text, abstracts, raw reference strings and venues are never sent. | SPEC §SSA, OD-8 | `PrivacyGuardTransport` tests; hypothesis fuzzing of planner inputs: no request body or URL contains any 8-gram from the manuscript body text of the fixtures. | U, I | 1.0 |
| NFR-031 | By default every public persistent identifier type (DOI, arXiv, PMID, PMCID, ISBN, ISSN, DBLP, OpenAlex, S2) may be sent (ADR-019, confirmed 2026-12-11); users can restrict `privacy.allowed_identifier_types`, and a restricted type is never sent. | OD-8 | Default config plans arXiv, PMID and DBLP lookups; a config restricted to DOI plans none. | U | 1.0 |
| NFR-032 | A title extracted from a PDF is sent only at confidence ≥ `privacy.min_title_confidence` (default HIGH) and without a blocking reason (`field_boundary_ambiguous`, `column_order_uncertain`); `privacy.allow_search = false` disables searches. | OD-8 | Planner returns `UNAVAILABLE(privacy_blocked)` with no request for a MEDIUM title. | U | 1.0 |
| NFR-033 | The privacy policy is enforced twice: at planning, and by the outermost transport on every request; a violation at the transport is `PrivacyViolation` (exit 70) and nothing is sent. | OD-8 | Injected bad query reaches the guard and is refused; the inner transport records no call. | U | 1.0 |
| NFR-034 | Offline mode, replay mode and per-provider enable flags exist; in offline and replay modes no socket is opened. | OD-8 | E2E with a socket guard that fails on any connect. | E | 1.0 |
| NFR-035 | The contact email and API keys come only from the user configuration file or `CITEPROOF_CONTACT_EMAIL` / `CITEPROOF_<PROVIDER>_API_KEY`; there are no defaults; they are sent only when configured, only to their provider, never in the User-Agent; they are held as `SecretStr` and never appear in fingerprints, evidence, logs, reports, snapshots or the config hash (neither their values nor their presence are hashed, so runs with and without credentials over the same evidence give the same result hash). A project `citeproof.toml` containing secrets produces a warning. | OD-8 | Tests grep every output, log, snapshot bundle and the SQLite store of a run with a configured dummy key and email: no occurrence; default config sends no `mailto`. | U, E | 1.0 |
| NFR-036 | No telemetry, no update checks, no implicit downloads (datasets only through `data fetch`), no Docker pulls. | OD-8, SPEC §10 | Socket guard during `serve` start-up and a full offline run: no connection. | E | 1.0 |
| NFR-037 | The queries sent are recorded per request and listable ("What was sent") in the evidence view and the JSON report. | OD-8 | E2E: evidence page lists the fields of each request. | E | 1.0 |
| NFR-038 | Exports drop PRIVATE fields (for example `RunManifest.host`) by default and use project-relative paths. | OD-8 | Test asserts no `host` key in default exports. | U | 1.0 |
| NFR-039 | All processing is local; the web server binds to `127.0.0.1` by default. | SPEC §10, OD-8 | `serve` without `--host` listens on loopback only. | E | 1.0 |

### 4.4 Security

| ID | Requirement | Source | Acceptance criterion | Verif. | Rel. |
|---|---|---|---|---|---|
| NFR-050 | Style engines run sandboxed: `bwrap --unshare-all` (no network) with `--clearenv`, read-only binds of `/usr` and the resolved engine directories, the work directory at `/work`; `prlimit` with `RLIMIT_CPU` 10 s, `RLIMIT_FSIZE` 5 MiB, `RLIMIT_AS` 1 GiB; wall timeout 10 s; output of a killed run is discarded. | SPEC §6, OD-3 | `@pytest.mark.sandbox` tests: an absolute `\bibdata{/etc/passwd}` reads nothing, a looping `.bst` is killed within the limit, an oversized output is truncated and discarded, a `.bst` attempting a network or write outside `/work` fails. | I | 1.0 |
| NFR-051 | User paths never reach engine argv, `\bibstyle` or `\bibdata`; citation keys are validated against `[^{}\\,%\s#~]+`; `openout_any=p`, `openin_any=p`, `shell_escape=f`. | OD-3 | Keys with `}` or `\` are rejected before rendering. | U, I | 1.0 |
| NFR-052 | Sandbox per operating system (OD-16): bwrap on Linux and `sandbox-exec` on macOS give the level `os-sandbox`; rlimits (POSIX without an OS sandbox) and a Job Object (Windows) give `limits-only`; a timeout alone gives `none`. Official styles (`kpsewhich` `.bst`, the pinned CSL snapshot) render at every level; a user-supplied `.bst` and the citeproc-py fallback are `unavailable` below `os-sandbox` unless `--allow-unsandboxed-styles` or `sandbox.allow_unsandboxed_styles = true` (an accepted spelling of `sandbox.allow_unisolated`). Every run records `EngineInfo.detail["sandbox_level"]`, and the reports show it. *(Revised on 2026-12-14; it replaced the rule "without bwrap every render is unavailable unless `allow_unisolated`".)* | OD-3, OD-16 | Tests with bwrap hidden, with the macOS and Windows probes patched, and real-OS tests on the CI matrix. | U, I | 1.0 |
| NFR-053 | Untrusted inputs are bounded and parsed safely: per-artifact size limits, page and entry limits, a per-page time budget for pdfplumber, `surrogateescape` decoding, lxml with `resolve_entities=False` and `no_network=True`, YAML without object construction. | SPEC §In | Fixtures: XXE Atom document, billion-laughs YAML, 10 000-page PDF stub, oversized `.bib`: each refused or bounded without crash. | U, I | 1.0 |
| NFR-054 | Rule regexes cannot cause ReDoS (RE2) and rule conditions cannot execute code (whitelisted AST, no `eval`). | OD-11 | FR-093 and FR-095 tests. | U | 1.0 |
| NFR-055 | Snapshot bundles are imported only after the member-name whitelist, size limits and hash checks pass (no zip-slip). | OD-7 | FR-251 negative fixtures. | U | 1.0 |
| NFR-056 | The web/API layer uses CSRF tokens on state-changing forms, `SameSite=Strict` cookies, Jinja autoescape, the CSP `default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; frame-ancestors 'none'` with no inline script, `text/plain` attachments with `X-Content-Type-Options: nosniff` for raw evidence, content-addressed upload names under the project directory, an optional bearer token, and a warning when bound to a non-loopback address. | SPEC §8 | E2E header assertions on every page; upload with `../` in the filename is stored by hash. | E | 1.0 |

### 4.5 Performance and resource use

All limits are measured by the benchmark harness on the reference hardware (section 1) from snapshots, so network latency is excluded unless stated.

| ID | Requirement | Source | Acceptance criterion | Verif. | Rel. |
|---|---|---|---|---|---|
| NFR-070 | PDF reference extraction of a 20-page two-column paper takes ≤ 5 s (research prototype: 1.3–3.8 s for 12–21 pages) and scales linearly with pages. | SPEC §9 | Benchmark timing per fixture PDF; regression > 20 % against the previous release fails. | B | 1.0 |
| NFR-071 | Rule evaluation of the built-in catalogue over 5 000 entries takes ≤ 5 s, and serializing 6 000 findings to SARIF ≤ 2 s. | SPEC §9 | Benchmark on a generated 5 000-entry `.bib`. | B | 1.0 |
| NFR-072 | Duplicate detection over 5 000 entries takes ≤ 30 s (blocking keeps comparisons sub-quadratic). | SPEC §9 | Benchmark; the number of compared pairs is reported. | B | 1.0 |
| NFR-073 | A replayed `check` of a 500-entry `.bib` plus a 30-page PDF takes ≤ 60 s excluding sandboxed rendering; each render finishes within the 10 s wall limit. | SPEC §9 | Benchmark timing per stage. | B | 1.0 |
| NFR-074 | Network use is minimal and reported: at most one request per request fingerprint per run; doi.org/ra batches (⌈n / max_batch⌉ requests for n DOIs); searches only when identifier validation fails or is impossible; a second run within TTL sends no request; request counts per provider appear in the manifest and the benchmark. | SPEC §2, SPEC §9 | FR-037, FR-041, FR-042 tests; benchmark "API request count" metric. | I, B | 1.0 |
| NFR-075 | Peak memory stays ≤ 1 GiB for a 5 000-entry `.bib` or a 50-page PDF. | SPEC §9 | Benchmark records peak RSS. | B | 1.0 |
| NFR-076 | Web pages render server-side in ≤ 1 s for a run with 5 000 issues (paginated lists). | SPEC §8 | Benchmark with `TestClient` timing. | B | 1.0 |

### 4.6 User interface and accessibility

| ID | Requirement | Source | Acceptance criterion | Verif. | Rel. |
|---|---|---|---|---|---|
| NFR-090 | The web UI and the HTML report meet WCAG 2.1 level AA. | OD-5, SPEC §OP | The checks NFR-091 to NFR-095 pass on every page; a manual keyboard and screen-reader pass is recorded in the release checklist. | E | 1.0 |
| NFR-091 | Text and severity colours have contrast ≥ 4.5:1 on `#ffffff` and `#f6f8fa` (palette of ARCH §19); severity and verdict are always also given as text, never by colour alone. | OD-5 | Unit test computes WCAG contrast for every colour token in the CSS; template test: every severity badge contains its text label. | U | 1.0 |
| NFR-092 | Every action is reachable by keyboard; focus is always visible (2 px `#0969da` ring); a skip link exists; shortcuts (`j`/`k`, `/`, `Enter`, `?`) are inactive while typing in a field; there is no keyboard trap. | OD-5 | E2E HTML assertions (tabindex, skip link target, no positive tabindex); JS unit test for shortcut guarding in fields. | U, E | 1.0 |
| NFR-093 | Semantic markup: landmarks, headings in order, `<table>` with `<th scope>`, labelled form controls, `aria-live` for run progress. | OD-5 | E2E: lxml-based checks on every page. | E | 1.0 |
| NFR-094 | No motion by default; `prefers-reduced-motion` respected. | OD-5 | CSS test: no `animation`/`transition` outside a reduced-motion-safe block. | U | 1.0 |
| NFR-095 | Every page works without JavaScript (GET pages render, forms POST); JS only enhances (filtering, sorting, keyboard navigation, diff toggling). | OD-5 | E2E: all 1.0 pages render and the approval flow completes with JS absent. | E | 1.0 |
| NFR-096 | Visual system of a professional engineering tool: neutral palette with colour only for severity and verdict; the packaged Archivo (text, 14 px body) and JetBrains Mono (13 px, for keys, identifiers, BibTeX, hashes and diffs) fonts with system fallbacks (`system-ui`, `ui-monospace`); 1 px hairlines; radius ≤ 4 px; no gradients, no shadows beyond 1 px, no glassmorphism, no emoji, no sparkle or "magic" icons and no "AI" wording; dense tables (row height set by the `--row-height` token, 32 px), right-aligned numerals, sticky headers (ARCHITECTURE.md section 19). | SPEC §OP, OD-5 | Unit lint over CSS (no `gradient`, `backdrop-filter`, `border-radius` > 4 px, `box-shadow` other than 1 px) and over templates and JS strings (no emoji code points; no "AI", "magic", "smart", "sparkle", "assistant" wording). | U | 1.0 |
| NFR-097 | All UI assets are served locally; no external fonts, CDNs or trackers. | OD-5, OD-8 | Template and CSS scan for external URLs. | U | 1.0 |

### 4.7 Licensing

| ID | Requirement | Source | Acceptance criterion | Verif. | Rel. |
|---|---|---|---|---|---|
| NFR-110 | CiteProof is MIT-licensed open source; every in-process runtime dependency has a permissive licence compatible with MIT (MIT, BSD, Apache-2.0, ISC, PSF, MPL-2.0 file-level). No GPL or AGPL code is imported. | SPEC (title), OD-4 | Test reads licence metadata of the resolved runtime closure and checks it against an allow-list. | U | 1.0 |
| NFR-111 | GPL tools (pandoc; planned poppler) run only as optional subprocesses through the sandbox, installed via an extra, never required. | OD-3 | Without the `pandoc` extra all features except pandoc rendering work; no `import pypandoc` in pure layers. | U, E | 1.0 |
| NFR-112 | `.bst` files (LPPL and others) are located with `kpsewhich` and never vendored. | OD-3 | Test: no `.bst` file in the package or wheel. | U | 1.0 |
| NFR-113 | CSL styles are vendored unmodified at a pinned commit with a NOTICE (CC BY-SA 3.0) and a link to citationstyles.org. | SPEC §6 | Test: hash of each vendored style equals the pinned manifest; NOTICE present. | U | 1.0 |
| NFR-114 | Retraction Watch data and the ISSN LTWA are fetched by the user and never shipped in the package or the test suite (tests use synthetic rows); a snapshot bundle contains only the dataset rows the run used, and its manifest names the dataset and version. | SPEC §2 | Wheel content test; bundle inspection test. | U | 1.0 |
| NFR-115 | Provider terms are respected: DBLP `app=` parameter, arXiv 1 request per 3 s on one connection, Crossref pacing by pool, OpenAlex budget headers, no scraping (ACM never scraped), attribution where required. Vendored venue lists (JabRef CC0, NLM J_Medline) carry source and licence records. | SPEC §2 | Provider capability tests; `data/venues/SOURCES.toml` test. | U | 1.0 |
| NFR-116 | ASCII folding uses anyascii; unidecode is forbidden. | OD-4 | Forbidden-dependency tests. | U | 1.0 |

### 4.8 Reliability and error handling

| ID | Requirement | Source | Acceptance criterion | Verif. | Rel. |
|---|---|---|---|---|---|
| NFR-120 | Remote failures are outcomes, not exceptions; a run completes whatever the registries do. Exit codes follow ARCH §16 (0, 1 gate, 2 usage/config, 3 input, 4 required engine, 5 snapshot, 6 storage, 70 internal). | SPEC §2, SPEC §RI | E2E per exit code. | E | 1.0 |
| NFR-121 | SQLite stores use WAL, foreign keys, a busy timeout, `PRAGMA user_version` migrations and `BEGIN IMMEDIATE` writes; a schema mismatch is `StorageError` (exit 6); an interrupted run leaves both stores consistent. | OD-6 | Integration test kills a run mid-write and re-opens the stores; migration test from each earlier `user_version`. | I | 1.0 |
| NFR-122 | Diagnostics carry a code and structured args rendered from fixed templates (`core.diagnostics`), never `str(exc)`; internal errors are always reported. | SPEC §10 | Model validator; test that every diagnostic code has a template. | U | 1.0 |

### 4.9 Explainability, configurability and maintainability

| ID | Requirement | Source | Acceptance criterion | Verif. | Rel. |
|---|---|---|---|---|---|
| NFR-130 | Explainability: from any verdict the trace names the decision-table row and its facts; from any issue the evidence chain leads to the raw response (`Issue → Evidence → Exchange → blob + json_paths_used`); from any correction to its diffs, basis, lineages and evidence. | SPEC §10 | E2E: for every issue in the golden reports, each evidence id resolves via `GET /evidence/{id}` and its body. | E | 1.0 |
| NFR-131 | Configurability: all thresholds, weights, provider settings, privacy options, rule severities, sandbox limits and styles are configurable (TOML, ARCH §15) with `extra="forbid"` and `file:line` errors; configuration changes are reflected in `config_hash`. | SPEC §10, SPEC §3 | Config tests per section. | U | 1.0 |
| NFR-132 | Layering, purity, acyclicity and module docstrings are enforced by `tests/test_architecture.py`; relative imports are banned (ruff `TID252`); ruff and mypy pass in CI. | SPEC §10 | CI jobs. | U | 1.0 |
| NFR-133 | Extension without modifying the core: providers, checks, rule packs and styles through the entry-point groups of ARCH §17, discovered only by `citeproof.plugins.discover()` in sorted order. | SPEC §2, SPEC §4 | Test plugin package exercises each group. | I | 1.0 |
| NFR-134 | Portability: CPython 3.12–3.14 on Linux, macOS and Windows; installable with pipx, uv or pip (the web UI is part of every install); per-user folders follow each operating system; no Node, Docker or system service required. Without TeX, bwrap or pandoc every feature except the corresponding rendering works. | OD-4, OD-16 | CI matrix (ubuntu, macos, windows × 3.12–3.14); install test of the built wheel and sdist; E2E in an environment without TeX on `PATH`. | E | 1.0 |
| NFR-135 | Standalone programs for Windows x64, macOS (arm64, x86_64) and Linux x64: no Python needed; starting the program without arguments serves the web UI on `127.0.0.1` and opens the default browser; with arguments it is the `citeproof` command line. Each archive carries a plain quick start, and `SHA256SUMS` is published with them. | OD-16 | `tests/unit/launcher/`, `tests/unit/packaging/`; the release workflow smoke-tests every built program (version, golden replay, launcher start and stop). | U, E | 1.0 |
| NFR-136 | Container image with TeX Live styles, bubblewrap and pandoc for linux/amd64 and linux/arm64, running as a non-root user, with a `compose.yaml` that serves the web UI on `127.0.0.1:8000`. | OD-16 | `tests/unit/docker_image/`; `scripts/docker_smoke.py` (replay, serve, token) in the Docker workflow. | U, E | 1.0 |
| NFR-137 | Browser edition: the Python core in Pyodide, every asset from the same static bundle (relative URLs, no CDN), files never leave the browser, only `OutboundQuery` requests go to the registries; engines that need processes report `unavailable`. | OD-16 | `tests/browser/` (headless Chrome parity, fetch transport, storage, RE2 fallback). | U, E | 1.0 |
| NFR-138 | Documentation site and browser edition build to one static bundle for GitHub Pages or any static host; the custom domain is one optional build setting (`SITE_DOMAIN` writes `CNAME`); the build fails on broken links or resources from other sites. | OD-16 | `tests/integration/site_build/`. | I | 1.0 |
| NFR-139 | Cross-edition determinism: the pip install, the standalone program, the container image and the browser edition give the same `result_hash` for the same inputs, configuration and evidence snapshot. A snapshot carries the official `.bst` files its renderings used, so a replay needs no TeX; a replay compares the recorded engine by name and version. | NFR-010, OD-16 | `tests/integration/render_replay/`; `scripts/smoke_install.py` (CI install job and release workflow on every system); `scripts/docker_smoke.py`; `tests/browser/test_browser_parity.py` | I, E | 1.0 |

---

## 5. Constraints

These are fixed design constraints; they are not negotiable within 1.0 and each is enforced by the requirement given.

| # | Constraint | Enforced by |
|---|---|---|
| K-1 | No AI/ML at runtime (section 6 lists what this excludes). | NFR-001 to NFR-004 |
| K-2 | Python ≥ 3.12, developed on 3.12 with uv; package `citeproof` in a `src/` layout; MIT licence. | NFR-134, NFR-110 |
| K-3 | Runtime dependencies as declared in `pyproject.toml` (ADR-015 pin policy): bibtexparser 2.1.0, pybtex 0.26.1 (parsing and name splitting only; never as a `.bst` renderer), pylatexenc 2.11, anyascii, rapidfuzz, citeproc-py, pdfplumber, pdfminer.six, pypdfium2, google-re2, lxml, pydantic v2, ruamel.yaml, httpx < 0.30, tenacity, typer, jinja2, jsonschema, FastAPI, uvicorn, python-multipart; extras `api` (kept as an alias), `pandoc` (pypandoc_binary), `dev`; dependency group `docs` (build only). | FR-372, NFR-017 |
| K-4 | PDF: pdfplumber chars with `laparams=None` and pypdfium2 only; pdfminer layout analysis never enabled. | FR-010, NFR-002 |
| K-5 | `.bst` rendering only by a real bibtex run in the sandbox of the operating system (NFR-052); CSL by pandoc (preferred) or citeproc-py (fallback). biber/biblatex rendering is not part of 1.0 (biblatex `.bbl` files are parsed). | FR-161, FR-162, NFR-050 |
| K-6 | Web stack: FastAPI, Jinja2 server rendering, hand-written vanilla JS and CSS; no Node build, no SPA framework, no htmx. | FR-320, OD-5 |
| K-7 | Storage: SQLite only (user store and project store, ARCH §21). | NFR-121, OD-6 |
| K-8 | Rules: YAML + ruamel.yaml + pydantic v2, whitelisted Kleene AST, named check registry, google-re2; SARIF 2.1.0. | FR-090 to FR-096, FR-262 |
| K-9 | Synchronous HTTP (httpx); providers run sequentially in 1.0. | NFR-019 |
| K-10 | Outbound data limited to `OutboundQuery` (DOI by default; title, surnames, year for searches). | NFR-030 to NFR-033 |
| K-11 | The architecture contracts (`ARCHITECTURE.md`, `src/citeproof/model`, provider and transport ports, stage contracts) are final; names of models, modules, verdicts, rule ids, categories and CLI commands used here are theirs. | all |

---

## 6. Out of scope

The following are explicitly excluded. A request for any of them is a change to `docs/SPEC.md`, not to this document.

| # | Excluded | Reason |
|---|---|---|
| X-1 | **Semantic claim verification**: judging whether a cited article supports a statement, reading sentence content to assess support, NLI, or the research "claims" extra. Only explicitly detectable author/year attribution mismatches (FR-188) are in scope. | SPEC §7, OD-1 |
| X-2 | **Any AI or ML at runtime**: LLMs and LLM APIs, embeddings, vector databases, neural or CRF models, NLI, learned or active-learning record linkage (EM-estimated Fellegi–Sunter weights, dedupe, splink), agent-based processing. | SPEC §C, OD-1 |
| X-3 | **ML-based or GPL/AGPL in-process PDF tools**: GROBID, CERMINE, AnyStyle, PyMuPDF/pymupdf4llm, docling, refextract; **OCR** of scanned PDFs (reported as not extractable, FR-023). | SPEC §C, OD-1, OD-2 |
| X-4 | Weighted or composite "quality" or "suspicion" scores. | SPEC §ST, OD-13 |
| X-5 | Classifying a reference as fabricated on absence of search results alone; a binary real/fake classification. | SPEC §3, OD-10 |
| X-6 | Automatic deletion of bibliography entries; silent substitution of another publication. | SPEC §5, SPEC §DD |
| X-7 | Publisher APIs (Springer, Elsevier, IEEE) in 1.0; scraping of any site (ACM in particular). | ARCH §7 |
| X-8 | pybtex's Python `.bst` interpreter as a renderer; biber/biblatex rendering in 1.0; citeproc-js and hayagriva. | ARCH ADR-003, ADR-004, open issue 5 |
| X-9 | Telemetry, update checks, implicit downloads. (Docker images were excluded here until distribution on every platform was added (OD-16); the container image is now NFR-136. CiteProof itself never pulls an image.) | OD-8 |
| X-10 | A hosted multi-user service (user accounts, roles, remote deployment hardening beyond the optional bearer token). | OD-8, ARCH §14 |
| X-11 | *Withdrawn on 2026-12-14*: rendering on macOS and Windows is in scope (NFR-052). | OD-3 |
| X-12 | Redistribution of Retraction Watch data or the ISSN LTWA. | NFR-114 |

---

## 7. Assumptions and open items

| # | Item | Effect on requirements |
|---|---|---|
| A-1 | ADR-019 (non-DOI identifiers in outbound lookups) was confirmed on 2026-12-11. | NFR-031 makes public identifiers the default. |
| A-2 | The SARIF 2.1.0 schema, the CSL snapshot SHA and the venue lists with `SOURCES.toml` are not yet vendored (ARCH open issue 2). | FR-262, NFR-113 and NFR-115 cannot pass until they are. |
| A-3 | The provider relevance table v1.0.0 is deliberately conservative and must be calibrated on the benchmark (ARCH open issue 6). | FR-072/FR-073 use v1.0.0; any change is a new table version. |
| A-4 | Semantic Scholar, PubMed and Europe PMC are post-1.0 (ADR-025) although SPEC §2 names Semantic Scholar. | FR-032 tracks them; the 1.0 release notes must state the deferral. |
| A-5 | Some UI pages and API endpoints are 1.1 (ADR-025): their data is already in the reports and the CLI. | FR-236, FR-300, FR-320, FR-323. |
| A-6 | GitHub code-scanning acceptance of `suppressions` and self-computed fingerprints is unverified (ARCH open issue 4). | FR-262 validates against the schema; GitHub ingestion is checked manually before release. |
| A-7 | Not-found rule ids per provider are confirmed by recorded fixtures as providers are implemented (ARCH open issue 8). | FR-034 acceptance uses those fixtures. |

---

## 8. Traceability matrix

Every bullet and requirement sentence of `docs/SPEC.md` maps to at least one requirement.

### Strict architectural constraints (SPEC §C)

| SPEC item | Requirements |
|---|---|
| No artificial intelligence or machine learning components | NFR-001, NFR-004, X-2 |
| No LLM APIs, inference, embeddings, neural classifiers, vector databases, or agent-based runtime processing | NFR-001, NFR-003, X-2 |
| No ML-based PDF extraction tools | NFR-002, FR-010, FR-023, X-3 |
| No generated or inferred bibliographic facts without external evidence | NFR-005, FR-018, FR-043, FR-144 |
| All decisions through deterministic algorithms, explicit rules, formal formatting specifications, or externally retrieved metadata | NFR-004, FR-063, FR-069, FR-093 |
| Identical inputs, configurations, software versions, and evidence snapshots produce identical results | NFR-010 to NFR-019, FR-252 |

### Input support (SPEC §In)

| SPEC item | Requirements |
|---|---|
| Individual or combined submission | FR-001 |
| PDF manuscripts | FR-001, FR-010 to FR-024 |
| BibTeX files | FR-001, FR-004, FR-005, FR-008 |
| LaTeX source files | FR-001, FR-006 |
| BBL files | FR-001, FR-007 |
| Custom bibliography style files | FR-001, FR-160, FR-167 |

### 1. Reference extraction

| SPEC item | Requirements |
|---|---|
| Deterministic PDF extraction using text positions, layout analysis, regular expressions, finite-state parsing, reference grammars | FR-010, FR-011, FR-012, FR-016 |
| Numbered and author-year citation styles | FR-013, FR-016, FR-017 |
| Multi-column manuscripts | FR-011, FR-013 |
| Multiline references | FR-013, FR-014 |
| Page breaks | FR-013 |
| Citation ranges | FR-017 |
| Unicode characters | FR-008, FR-015 |
| Report extraction uncertainty explicitly | FR-018, FR-021, FR-022, FR-071 |

### 2. External metadata verification

| SPEC item | Requirements |
|---|---|
| Modular providers: Crossref, DBLP, OpenAlex, DataCite, Semantic Scholar, arXiv, other permitted sources | FR-030, FR-031, FR-032, FR-033, FR-044 |
| Official APIs wherever possible | FR-031, NFR-115 |
| Persistent caching | FR-037 |
| Retries | FR-038 |
| Rate limiting | FR-039 |
| Timeouts | FR-040 |
| Provider failure handling | FR-034, FR-047, NFR-120 |
| Evidence provenance | FR-043, NFR-130 |

### 3. Deterministic identity resolution

| SPEC item | Requirements |
|---|---|
| Exact identifiers, normalized titles, author lists, years, venue identifiers, established string similarity | FR-035, FR-036, FR-060, FR-061, FR-062 |
| Configurable matching thresholds and field weights | FR-063, NFR-131 |
| Hard identity constraints | FR-064 |
| Candidate ambiguity detection | FR-065, FR-066 |
| Explicit abstention rules | FR-067 |
| Never fabricated solely because search returned no results | FR-070, FR-072, X-5 |

### 4. Rule engine

| SPEC item | Requirements |
|---|---|
| Extensible YAML-based validation engine | FR-090, FR-094, FR-102 |
| Unique rule identifier | FR-091, FR-096 |
| Description and category | FR-091, FR-092 |
| Preconditions | FR-091, FR-093 |
| Validation conditions | FR-091, FR-093 |
| Severity | FR-091, FR-124 |
| Required evidence | FR-091, FR-097 |
| Correction policy | FR-091, FR-096 |
| Applicable input formats | FR-091, FR-099 |
| Applicable citation styles | FR-091, FR-099 |
| Separate integrity, metadata, syntax, formatting and consistency rules | FR-092, FR-101 |

### 5. Bibliography correction

| SPEC item | Requirements |
|---|---|
| Complete corrected BibTeX from externally verified metadata | FR-140, FR-145 |
| Preserve keys, comments, macros, custom fields, capitalization protection, cross-references, unresolved entries | FR-141, FR-142, FR-143, FR-146 |
| Field-level differences and source evidence for every correction | FR-144, FR-265 |
| Never silently substitute another publication or remove an unresolved reference | FR-145, FR-146, X-6 |

### 6. Citation formatting

| SPEC item | Requirements |
|---|---|
| IEEE, ACM, Springer, Elsevier, APA, Chicago, Harvard, Vancouver, custom styles | FR-160 |
| Official bibliography styles and machine-readable citation specifications | FR-161, FR-162, NFR-112, NFR-113 |
| Separate metadata validation from rendered style validation | FR-165 |
| Sandboxed rendering and comparison with the extracted manuscript bibliography | FR-161, FR-163, FR-164, FR-166, NFR-050 |

### 7. Manuscript consistency

| SPEC item | Requirements |
|---|---|
| Missing references | FR-181 |
| Uncited entries | FR-182 |
| Duplicate publications | FR-183, FR-200 |
| Inconsistent abbreviations | FR-184 |
| Inconsistent author formatting | FR-185 |
| Title capitalization issues | FR-186 |
| Citation ordering violations | FR-187 |
| Explicitly detectable author or year attribution mismatches | FR-188 |
| Page numbers, reference identifiers, rule IDs, proposed corrections | FR-189, FR-120, FR-266 |
| No semantic claim verification | X-1, FR-188 |

### 8. User interface and exports

| SPEC item | Requirements |
|---|---|
| Web interface | FR-320 to FR-326, NFR-090 to NFR-097 |
| CLI | FR-280 to FR-283 |
| REST API | FR-300 to FR-304 |
| Reference-level and field-level audit results | FR-321, FR-263 |
| Evidence inspection | FR-322, NFR-037 |
| Rule configuration | FR-323, FR-124, FR-103 |
| Correction approval | FR-147, FR-150, FR-151, FR-152, FR-304, FR-324 |
| Export functionality | FR-269, FR-325 |
| Corrected, extracted, review-required BibTeX | FR-140, FR-022, FR-148, FR-264 |
| HTML, JSON, CSV reports | FR-263, FR-260, FR-261 |
| Unified differences | FR-265 |
| Manuscript correction suggestions | FR-266 |

### 9. Evaluation

| SPEC item | Requirements |
|---|---|
| Benchmark: genuine, synthetic fabricated, corrupted metadata, DOI mismatches, hybrids, duplicates, legitimate without DOIs | FR-350, FR-354, FR-355 |
| Identity resolution precision and recall | FR-351, FR-353 |
| Fabricated-reference detection precision and recall | FR-351 |
| False accusation rate | FR-351, FR-353 |
| Metadata correction accuracy | FR-351 |
| PDF extraction accuracy | FR-351, FR-353, FR-011 |
| Citation style violation detection | FR-351 |
| Manuscript consistency detection | FR-351 |
| Execution time | FR-351, NFR-070 to NFR-076 |
| API request count | FR-351, NFR-074 |
| Deterministic reproducibility | FR-351, FR-353, NFR-010 |
| Ablations over matching algorithms, rule configurations, provider combinations | FR-352 |

### 10. Engineering practice

| SPEC item | Requirements |
|---|---|
| REQUIREMENTS.md, ARCHITECTURE.md, RULE_SPECIFICATION.md, VERIFICATION_PROTOCOL.md, EVALUATION.md | FR-370 |
| Review open-source tools and API documentation | FR-371 |
| Reuse established libraries | FR-372 |
| Deterministic core before the frontend | FR-373 |
| Unit, integration, regression and end-to-end tests | FR-374 |
| Every feature functional and tested; no placeholders, simulated verification or demo data | FR-375, OD-14 |
| Explainable | NFR-130, FR-068 |
| Reproducible | NFR-010 to NFR-019, FR-250 to FR-254 |
| Configurable | NFR-131 |
| Local-first | NFR-030 to NFR-039 |
| Independent of all AI services | NFR-001, NFR-003 |

### Static and statistical analysis (SPEC §SSA)

| SPEC item | Requirements |
|---|---|
| Static-analysis philosophy (ESLint, SonarQube): deterministic rules, measurable indicators, verified evidence | FR-090 to FR-128, FR-230 to FR-236 |

### Duplicate detection (SPEC §DD)

| SPEC item | Requirements |
|---|---|
| Identical citation keys | FR-200 (a) |
| Identical publications with different keys | FR-200 (b) |
| Identical normalized DOIs | FR-200 (c) |
| Equivalent titles differing in capitalization or punctuation | FR-200 (d) |
| Minor title variations | FR-200 (e) |
| Abbreviated or differently formatted author names | FR-200 (f) |
| Different venue abbreviations | FR-200 (g) |
| Incomplete or conflicting metadata | FR-200 (h), FR-202 |
| Preprint and published versions | FR-200 (i), FR-201 |
| Related conference and extended journal publications | FR-200 (j), FR-201 |
| Confirmed, probable, related, unrelated | FR-201 |
| Deterministic normalization, similarity, identifier matching, explicit constraints | FR-061, FR-062, FR-201 |
| Groups; no erroneous transitive grouping | FR-202 |
| Per group: keys, original records, evidence, rule ids, canonical entry, consolidation, migration map | FR-203, FR-204, FR-267 |
| Never automatically remove entries when citation usage is unknown | FR-205, FR-146 |
| Safe, parser-based citation-key migration with LaTeX sources | FR-206 |

### Statistical analysis (SPEC §ST)

| SPEC item | Requirements |
|---|---|
| Bibliography size, unique publications, duplicate groups, years, types, venues, publishers, authors, citation frequencies, self-citation, DOI coverage, completeness, verification outcomes, style violations | FR-230, FR-235 |
| Over original entries and unique publications | FR-232 |
| Definition, numerator, denominator, applicability, missing-data policy | FR-231, FR-233 |
| No arbitrary weighted quality scores | FR-234, X-4 |

### Static analysis (SPEC §SA)

| SPEC item | Requirements |
|---|---|
| Categories: BibTeX syntax, reference integrity, bibliographic metadata, duplicates, citation consistency, style compliance, publication status, citation coverage | FR-092, FR-101, FR-044 |
| Issue: stable rule id, severity, affected reference, original value, expected value, evidence, correction policy | FR-120, FR-121 |
| Dry-run analysis | FR-122 |
| Configurable severity thresholds | FR-123, FR-124 |
| Rule suppression with justification | FR-125, FR-283 |
| Baseline comparisons | FR-126 |
| Regression detection between bibliography versions | FR-127 |

### Reporting and integration (SPEC §RI)

| SPEC item | Requirements |
|---|---|
| Interactive HTML, JSON, CSV, SARIF | FR-263, FR-260, FR-261, FR-262 |
| Corrected BibTeX, duplicate groups, migration maps, unified diffs | FR-264, FR-267, FR-265 |
| CLI for local use and continuous integration | FR-280, FR-281 |
| Entirely deterministic for fixed inputs, configuration, versions, snapshots | NFR-010 to NFR-019 |
| No AI, ML, LLM, embeddings or neural inference in any component | NFR-001 to NFR-003 |

### Design principles (SPEC §OP)

| SPEC item | Requirements |
|---|---|
| Professional, clean UI like SonarQube or GitHub code scanning; no gradients, glassmorphism, emoji, sparkle icons or "AI" wording | NFR-096, NFR-091, NFR-097 |
