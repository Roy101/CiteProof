# CiteProof architecture

Status: revision 2, 2026-12-11. Section 27 is the decision log: the design issues found in the first revision and how each was resolved. Authoritative inputs: `docs/SPEC.md` (product specification) and the design decisions recorded on 2026-12-11 (`REQUIREMENTS.md` section 2). Research notes under `docs/research/` supply the evidence. Where a research note conflicts with a design decision, the design decision wins. In particular, GROBID and the "claims" extra in docs/research/05, 07 and 08 and in 00-SUMMARY are **not** part of this architecture.

This document is the design contract for the code base. The code contracts it refers to already exist and compile:

- `src/citeproof/model/`: the canonical models, including the rule evaluation context (`model/rules_context.py`)
- `src/citeproof/providers/base.py` and `transport.py`: the provider, dataset and transport ports
- `src/citeproof/snapshot/recorder.py` and `replay.py`: the snapshot sink and source contracts
- `src/citeproof/pipeline/stages/*.py`: one typed `In`/`Out` contract per stage; `pipeline/services.py`: the application services shared by API and web
- `src/citeproof/config/models.py`: the configuration model and the non-hashed `RunOptions`
- `src/citeproof/errors.py`: the error taxonomy
- a docstring-only module at every other path listed in section 3

Companion documents: `VERIFICATION_PROTOCOL.md` (the per-reference algorithm: normalization, query plan, scoring, hard constraints, ambiguity, abstention, signal catalogue, relevance matrix, correctable-differences predicate, hybrid definition, decision table, correction and retraction rules, default thresholds) and `RULE_SPECIFICATION.md` (rule context schema, check signature, `required_evidence` semantics, rule id catalogue).

The tests in `tests/test_contracts.py`, `tests/test_review_contracts.py` (one regression test per decision-log entry, section 27) and `tests/test_architecture.py` enforce the model invariants and the layering rules.

---

## Contents

1. Scope and hard constraints
2. System context
3. Layers, package map and dependency direction
4. Pipeline stages
5. Canonical data model
6. Provider interface
7. Provider catalogue
8. Evidence and provenance model
9. Caching, rate limiting and retry
10. Snapshots and offline replay
11. Determinism guarantees and enforcement
12. Sandbox design
13. PDF extraction design
14. Security and privacy model
15. Configuration model
16. Error taxonomy
17. Extension points
18. REST API resource map
19. Web UI page map and visual system
20. CLI command map
21. Storage (SQLite) design
22. Rule engine, SARIF, suppressions and baselines
23. Duplicates, consistency and statistics
24. Testing strategy
25. Architecture decision records
26. Open issues
27. Decision log

---

## 1. Scope and hard constraints

CiteProof is a local-first static-analysis tool for bibliographies. It covers the following:

- It verifies references against authoritative registries.
- It grades how likely a reference is to be fabricated, never on absence alone.
- It proposes evidence-backed corrections.
- It renders official citation styles and compares the result with the manuscript.
- It detects duplicates and manuscript-wide citation inconsistencies.
- It reports results as JSON, CSV, SARIF, HTML and corrected BibTeX.

The following constraints apply to every component:

| # | Constraint | How it is enforced |
|---|---|---|
| C1 | No AI or ML at runtime. That excludes LLMs, embeddings, NLI, neural or CRF extractors (GROBID, CERMINE, AnyStyle) and PyMuPDF/pymupdf4llm. | ADR-001. `tests/test_architecture.py::test_forbidden_dependencies` and `test_declared_dependencies_exclude_forbidden`. |
| C2 | Every decision is made by a deterministic algorithm, an explicit rule, a formal style specification or retrieved metadata. | Pure core (section 3). Kleene rule evaluator (section 22). Fixed-weight linkage (section 23). |
| C3 | Identical inputs, configuration, software versions, evidence snapshot (which fixes `as_of_date`) and project state give an identical result hash. | Section 11. Every run creates a snapshot, even an empty one. |
| C4 | No bibliographic fact is generated without external evidence. | `Provenance` validator: provider values must reference `Evidence`. `FieldDiff` validator: every diff needs evidence or a rule id. `CorrectionPolicy`: autofix values must come from `evidence.*`. |
| C5 | Never classify a reference as fabricated solely because search found nothing. | Section 5.7, the fixed `SIGNAL_CATALOGUE` and the `VerificationResult` validator (two distinct strong groups, at least one not `search`; two distinct relevant reachable search registries; no MATCH/POSSIBLE/ABSTAIN candidate). |
| C6 | Local-first and private. Only minimal query data leaves the machine, and never manuscript text. | `OutboundQuery` + `PrivacyPolicy` (DOI-only identifiers by default; PDF titles only at HIGH confidence) checked again by `PrivacyGuardTransport` (section 14). Credentials are transport slots. |
| C7 | Missing engines report `unavailable`. Output is never faked. | `RenderResult` validator. ADR-003 and ADR-004. |
| C8 | Entries are never removed automatically, and another publication is never substituted silently. | `DiffOp.REMOVE` is field-level only and never autofix; removing an identifier needs evidence. `AUTOFIX` of identity fields (doi, title, author, year, type, ...) is allowed only from a lookup of an identifier already in the entry. `KeyMigration` is limited to confirmed or probable duplicates. |

---

## 2. System context

```mermaid
flowchart LR
  user([Researcher / CI job])
  subgraph local["Local machine (all processing)"]
    cli[citeproof CLI]
    web[Web UI + REST API<br/>127.0.0.1 only]
    core[CiteProof core<br/>pure, deterministic]
    store[(SQLite: cache,<br/>evidence store,<br/>project state)]
    tex[[TeX Live: bibtex,<br/>kpsewhich, biber]]
    pandoc[[pandoc optional,<br/>GPL subprocess]]
    bwrap[[bubblewrap +<br/>prlimit]]
  end
  subgraph remote["Registries (HTTPS, minimal query data only)"]
    ra[doi.org/ra]
    cr[Crossref]
    dc[DataCite]
    oa[OpenAlex]
    dblp[DBLP]
    ax[arXiv]
  end
  rw[(Retraction Watch CSV<br/>user-fetched, local)]
  user --> cli & web
  cli & web --> core
  core <--> store
  core -->|sandboxed| bwrap --> tex & pandoc
  core -->|OutboundQuery only| ra & cr & dc & oa & dblp & ax
  rw --> store
```

Semantic Scholar (title search, slow and low priority without an API key), PubMed (PMID lookups) and Europe PMC (DOI, PMID and PMCID lookups) are also 1.0 providers (scope decision of 2026-12-11) and are not shown.

The inputs can be given individually or combined:

- PDF manuscripts
- `.bib` files (BibTeX or biblatex)
- `.tex` sources
- `.bbl` files (bibtex or biber)
- `.aux` and `.bcf` artifacts
- custom `.bst` or `.csl` styles

The outputs are the reports and files described in sections 18 and 20, stored in the project state and evidence store.

---

## 3. Layers, package map and dependency direction

### 3.1 Layers

Imports go downward only. Every package depends on `model` and `errors`. `tests/test_architecture.py::ALLOWED_INTERNAL` encodes the allowed edges exactly, and `test_layer_graphs_are_acyclic` checks by topological sort (for both the layer map and the intra-core map) that the map has no cycles. Relative imports are banned by ruff (`TID252`, `ban-relative-imports = "all"`) and, in addition, resolved to absolute names by the layering test, so `from ..adapters import x` inside `core` is caught.

```mermaid
flowchart TB
  subgraph L5["L5 delivery"]
    cli; api; web
  end
  subgraph L4["L4 application"]
    pipeline
  end
  subgraph L3["L3 adapters (all I/O lives here)"]
    adapters; render; snapshot; plugins
  end
  subgraph L2["L2 ports + provider mappings (pure given a Transport / DatasetIndex)"]
    providers
  end
  subgraph L1["L1 pure deterministic core"]
    core; formats; extract; report
  end
  subgraph L0["L0 contracts"]
    model; config; errors; branding
  end
  L5 --> L4 --> L3 --> L2 --> L1 --> L0
  L3 --> L1
  L4 --> L1
```

**Intra-core order.** Sub-packages of `core` form their own DAG (`tests/test_architecture.py::CORE_ALLOWED`), so contributors cannot create cycles such as `core.rules <-> core.matching`:

```text
refparse, hashing, diagnostics          (leaves)
normalize        -> refparse
compare          -> normalize
matching         -> normalize, compare
verdict          -> normalize, compare, matching
duplicates       -> normalize, compare, matching
consistency      -> normalize, compare, matching, refparse
rules            -> normalize, compare, matching, verdict, duplicates, consistency
corrections      -> normalize, compare, matching, rules
stats            -> everything above
```

**Pure layers.** These are `model`, `config` (except `config/loader.py`), `core`, `formats`, `extract`, `report` and `providers`. They must not import any of:

- `os`, `sys`, `io`, `codecs`, `locale`, `platform`, `importlib` (incl. `importlib.metadata`)
- `shutil`, `tempfile`, `glob`, `zipfile`, `tarfile`
- `subprocess`, `socket`, `ssl`, `sqlite3`
- `httpx`, `requests`, `urllib.request`, `http.client`
- `random`, `secrets`, `uuid`, `time`
- `threading`, `multiprocessing`, `asyncio`, `concurrent`
- `pdfplumber`, `pypdfium2`, `pdfminer`
- `tenacity`, `fastapi`, `uvicorn`

They must not call `open()`, `eval()`, `exec()`, `compile()`, `id()`, `hash()`, `globals()`, `vars()`, `input()` or `__import__()`. They must not use the attributes `.now()`, `.today()`, `.utcnow()`, `.read_text()`, `.read_bytes()`, `.write_text()`, `.write_bytes()`, `.open()`, `.iterdir()`, `.glob()`, `.rglob()` or `.stat()`. Iterating a `set`/`frozenset` expression (a `set(...)` call, a set literal or a set comprehension) without `sorted()` is flagged by an AST lint. All of this is checked by AST in `tests/test_architecture.py`.

Pure code receives everything it needs as arguments: text, bytes, `RawPdf` data, config sections, the `as_of_date`, transports and dataset indexes.

**Forbidden distributions.** `test_forbidden_dependencies`, `test_declared_dependencies_exclude_forbidden` and `test_resolved_environment_excludes_forbidden` check direct imports, the declared dependencies, the installed environment (`importlib.metadata.distributions()`) and the resolved closure in `uv.lock` against an expanded list (ML, learned linkage and layout packages: torch, tensorflow, transformers, sentence-transformers, huggingface_hub, tokenizers, scikit-learn, scipy, splink, dedupe, recordlinkage, nltk, spacy, docling, unstructured, layoutparser, grobid clients, pymupdf, unidecode, ...).

### 3.2 Package map

Every listed module exists with a docstring stating its responsibility. Modules marked **planned** must not be implemented before 1.0 (section 7).

| Package | Layer | Responsibility | Key modules |
|---|---|---|---|
| `citeproof.model` | L0 | Canonical pydantic v2 models, enums, canonical JSON, export, rule context schema. Depends on nothing internal. | `base`, `enums`, `identifiers`, `person`, `location`, `fields`, `bibfile`, `evidence`, `record`, `provider`, `matching`, `verdict`, `correction`, `issue`, `duplicates`, `citation`, `links`, `document`, `render`, `suggestion`, `metrics`, `snapshot`, `manifest`, `rules`, `rules_context` |
| `citeproof.config` | L0 | Config models, config hash, `RunOptions`, TOML loader and overrides | `models`, `loader` |
| `citeproof.errors` | L0 | Exception taxonomy and exit codes | |
| `citeproof.branding` | L0 | The one-sentence summary, the paste-box label and the closing line ("tagline") that every surface prints: CLI, web app, HTML report, documentation site and browser edition (`tests/integration/test_surface_parity.py`). Standard library only | |
| `citeproof.core.refparse` | L1 | Shared free-text reference grammars used by both PDF extraction and `formats.bbl` (hand-written `thebibliography`): author-list FSM, numeric and author-year grammars, style detection, uncertainty reason registry | `authors`, `numeric`, `author_year`, `detect`, `reasons` |
| `citeproof.core.normalize` | L1 | Text, LaTeX, identifier, name, title, venue, page and date normalization. **The only place structured views are built** (authors, editors, identifiers, issued, type). Crossref/xdata inheritance. Logical keys. | `text`, `latex`, `identifiers`, `names`, `titles`, `venues`, `pages`, `dates`, `records`, `inheritance` |
| `citeproof.core.compare` | L1 | Strict and loose text normalization, token diff | `textnorm`, `tokendiff` |
| `citeproof.core.matching` | L1 | Query planning (the privacy boundary), comparators, fixed-weight Fellegi–Sunter scoring, constraints, work clusters, resolver | `queries`, `comparators`, `scoring`, `constraints`, `resolver` |
| `citeproof.core.verdict` | L1 | Signals (catalogue re-export and emission rules), verdict policy, retraction synthesis | `signals`, `policy`, `retraction` |
| `citeproof.core.duplicates` | L1 | Blocking, relations, linkage, constrained clustering, canonical selection, consolidation, migration map, related links | `blocking`, `relations`, `linkage`, `clustering`, `canonical`, `consolidate`, `migration` |
| `citeproof.core.consistency` | L1 | Cross-artifact alignment (`RecordLink`), coverage, abbreviations, author formatting, capitalization, ordering, attribution | `alignment`, one module each for the rest |
| `citeproof.core.rules` | L1 | Rule loading from text, immutable `CheckRegistry`, context builder, evaluator, engine, fingerprints, suppressions, baseline, gating | `loader`, `registry`, `checks/*`, `context`, `evaluator`, `engine`, `fingerprints`, `suppressions`, `baseline`, `gating` |
| `citeproof.core.corrections` | L1 | Field-diff planning (rule policies + duplicate consolidations) and brace/LaTeX protection | `planner`, `protect` |
| `citeproof.core.stats` | L1 | Metric definitions and computation | `definitions`, `compute` |
| `citeproof.core.hashing` | L1 | Stable ids, the result hash, `state_hashes` | |
| `citeproof.core.diagnostics` | L1 | Fixed message templates for `Diagnostic` codes (never `str(exc)`) | |
| `citeproof.formats` | L1 | Pure codecs for `.bib`, `.bbl`, `.tex`, `.aux` and `.bcf`, plus format detection. The `.bib` reader emits raw `FieldValue`s with spans, the `BibFile` block structure and the macro table only; it builds no structured views. | `detect`, `bibtex/{reader,writer,directives}`, `bbl/{thebibliography,biblatex,macros}`, `latex/{scanner,aux,bcf,keymigrate}` |
| `citeproof.extract.pdf` | L1 | Rule-based PDF layout and citations over `RawPdf`; reference field parsing delegates to `core.refparse` | `raw`, `chars`, `words`, `layout`, `lines`, `sections`, `splitter`, `joiner`, `citations`, `anchors`, `selfcheck` |
| `citeproof.report` | L1 | Pure `Report -> bytes` for JSON, CSV, SARIF (and its validator), HTML, diffs and suggestions; uses `export_json` (PRIVATE fields dropped) | `json_report`, `csv_report`, `sarif`, `sarif_validate`, `html_report`, `diff`, `suggestions` |
| `citeproof.providers` | L2 | Provider, dataset and transport ports; per-registry request and mapping code; **static** table of built-in providers | `base`, `transport`, `registry`, `doi_ra`, `crossref`, `datacite`, `openalex`, `dblp`, `arxiv`, `retraction_watch`, `semanticscholar`, `pubmed`, `europepmc` |
| `citeproof.adapters` | L3 | The only I/O: HTTP, SQLite, filesystem, sandbox, PDF readers, clock/sleeper, packaged data | `http/*`, `storage/*`, `fs/*`, `sandbox/*`, `pdf/*`, `clock`, `data` |
| `citeproof.render` | L3 | Style engines: bibtex in the sandbox, pandoc, citeproc-py; style resolution; replay of recorded `RenderRun`s | `base`, `styles`, `bibtex`, `pandoc`, `citeproc_py` |
| `citeproof.snapshot` | L3 | `SnapshotBuilder` (sink), `RecordingTransport`, deterministic bundle export and import, `ReplayTransport`, engine comparison | `recorder`, `bundle`, `replay` |
| `citeproof.plugins` | L3 | **All** entry-point discovery, in a deterministic order, returning a `PluginSet` value | |
| `citeproof.pipeline` | L4 | `RunContext`, one module per stage with typed `In`/`Out`, orchestrator, application services (the only thing `api` and `web` call) | `context`, `stages/*`, `orchestrator`, `services` |
| `citeproof.cli` | L5 | typer CLI (`citeproof`): `app` plus one module per command | `app`, `check`, `verify`, `extract`, `fix`, `dedupe`, `migrate`, `stats`, `render`, `baseline`, `suppress`, `snapshot`, `replay`, `rules`, `metrics`, `data`, `cache`, `config`, `engines`, `serve`, `users` |
| `citeproof.api` | L5 | FastAPI app and routers (`api` extra); calls `pipeline.services` only | `app`, `routes/*` |
| `citeproof.web` | L5 | Jinja2 views, filters, templates, static CSS and JS; calls `pipeline.services` only | `views`, `filters`, `templates/`, `static/` |
| `citeproof.data` | data | Rules, metrics, SARIF schema, CSL snapshot, venue lists, word lists, provider relevance table | (package data) |

Notes on placement:

- `report.html_report` receives a configured `jinja2.Environment` from the adapter layer. Template loading is I/O, rendering is pure.
- `render` sits at L3 because it runs subprocesses through `adapters.sandbox`. citeproc-py runs in-process but is grouped with the other engines.
- `providers/registry.py` is a static table of built-in classes (`BUILTIN_PROVIDERS`, with a `phase` of `"1.0"` or `"planned"`). It performs no discovery. Plugins found by `plugins.discover()` are merged by the pipeline.
- The check registry is an immutable `CheckRegistry` value built per run (built-ins plus plugins, sorted by name) and passed to the loader and engine. There is no module-level mutable registry.

---

## 4. Pipeline stages

```mermaid
flowchart LR
  A[ingest] --> B[parse] --> C[normalize] --> D[align] --> E[retrieve]
  E --> F[resolve] --> G[verdict] --> H[duplicates] --> I[consistency]
  I --> J[render / compare] --> K[rules: ONE pass, all scopes]
  K --> L[corrections] --> M[stats] --> N[report]
  E -. Transport stack .- net[(providers / cache / snapshot)]
  J -. sandbox / snapshot .- eng[[bibtex / pandoc]]
```

`pipeline.stages.STAGE_ORDER` is normative. Every stage module declares frozen `In`/`Out` dataclasses and `run(ctx: RunContext, inp: In) -> Out`.

| Stage | Input → output | Pure code | I/O |
|---|---|---|---|
| `ingest` | paths → `InputArtifact[]` sorted by `artifact_id`. Roles and formats are detected by content. | `formats.detect` | `adapters.fs.inputs` (size limits, no symlink escape, encoding detection) |
| `parse` | artifacts → `Document`: `BibFile` (blocks, macros, suppression directives) and raw `BibRecord`s for `.bib`; `.bbl` items; citations from `.tex`/`.aux`/`.bcf`; PDF references and citations; `Diagnostic[]` | `formats.*`, `extract.pdf.*`, `core.refparse` | `adapters.pdf.{plumber,pdfium}` → `RawPdf` |
| `normalize` | raw `FieldValue`s → structured views (authors, identifiers, issued, type) with `view_uncertainty`; crossref/xdata inheritance (`BibRecord.inherited`); logical keys. Each transform id is recorded in `Provenance.transforms`. | `core.normalize.*` | none |
| `align` | records of several artifacts → `RecordLink[]` (key, then hyperref anchor, then printed label, then fixed-weight metadata match with abstention; order only as the weakest method) and citation resolution | `core.consistency.alignment` | none |
| `retrieve` | records → `Candidate[]`, `ProviderCoverage`, `Evidence[]`. Plan order: identifier lookups (DOI → doi.org/ra → the registry that owns it; arXiv → DataCite 10.48550 then arXiv), then searches from title, surnames and year, which run when identifier validation fails or no identifier exists. Identifiers are sorted and chunked deterministically (`max_batch`). Providers run **sequentially** in 1.0. | `core.matching.queries` (plan + privacy policy), `providers.*` | Transport stack (section 9) and snapshot sink (section 10) |
| `resolve` | record × candidates → `MatchResult[]`: comparators, hard constraints, integer weight sum, thresholds, work clusters, ambiguity margin across clusters, abstention | `core.matching.*` | none |
| `verdict` | matches + coverage + signals + retraction evidence → `VerificationResult[]` | `core.verdict.*` | none |
| `duplicates` | records (+ relation evidence, + `\cite` counts) → `DuplicateGroup[]`, `RelatedLink[]`, `KeyRename[]`, `KeyMigrationMap` | `core.duplicates.*` | none |
| `consistency` | document + links + groups → citation, document and group facts | `core.consistency.*` | none |
| `render` | style + records → `RenderResult` → `StyleComparison[]` (expected record × actual record per `RecordLink`) | `core.compare.*`, `formats.bbl.*` (decode) | `render.*` via `adapters.sandbox`, or a recorded `RenderRun` in replay |
| `rules` | **one** engine pass over all scopes (`entry`, `citation`, `group`, `document`) after every fact exists → `Issue[]` (sorted), `RuleApplicability[]`; suppressions (inline + external, expiry against `as_of_date`) and baseline states applied | `core.rules.*` | Rule YAML text is read by `adapters.data` and the project config |
| `corrections` | rule correction policies + duplicate consolidations + stored approvals (matched by content identity) → `Correction[]`; orphaned approvals → `CP-ENG` diagnostics | `core.corrections.*` | approvals are read from `adapters.storage.project_store` |
| `stats` | everything above → `MetricValue[]` for both populations | `core.stats.*` | Metric YAML via `adapters.data` |
| `report` | `Report` (manifest + result + rule descriptors) → bytes per format → files and project state (not under `--dry-run`) | `report.*` | `adapters.fs.outputs`, `adapters.storage.project_store` |

Partial pipelines (`verify`, `dedupe`, `stats`, `render` and so on) run a subset of the stages. The orchestrator declares the dependencies between stages. A skipped stage contributes empty tuples, and `RunManifest.command` and `RunManifest.stages_run` record exactly which stages ran. The orchestrator collects stage outputs, builds `AnalysisResult` (whose validators reject unsorted or duplicate collections), computes `result_hash = AnalysisResult.content_hash()`, and writes the `RunManifest`.

**Why one rule pass.** Entry-scope rules need facts from later stages (duplicate membership, style comparison, citation counts). All fact-producing stages therefore run first, then one rule pass, then corrections, which consume both rule correction policies and duplicate consolidations, so every proposed diff goes through the same approval path. `RULE_SPECIFICATION.md` lists the facts available per scope. The final `issues` tuple is sorted once by the total key `issue_sort_key` (section 11).

---

## 5. Canonical data model

The models live in `src/citeproof/model/`. Every model is a `CPModel` with these properties:

- frozen and `extra="forbid"`
- `canonical_json()`: sorted keys, compact, UTF-8, trailing newline. This is the **storage** form and includes VOLATILE and PRIVATE fields.
- `export_json(include_private=False)`: the **export** form used by every report writer. Fields marked `PRIVATE` (for example `RunManifest.host`) are dropped by default.
- `stable_json()` and `content_hash()`, which exclude fields marked `VOLATILE`
- collections are tuples or dicts, never sets; every tuple that reaches a result is sorted by a declared total key and the owning model's validator checks it
- floats only through `Score` (rounded to 6 decimal places)
- weights in integer milli-bits; PDF coordinates in **signed** integer centipoints (`Centipoints`; glyphs outside the page box have negative coordinates and get the uncertainty reason `outside_page_box`), sizes in non-negative `CentipointSize`
- datetimes are timezone-aware and normalized to UTC; dates that drive results are `IsoDate` strings
- free text that enters the hashed result (`Diagnostic.args`, `TraceStep.detail`, `ConstraintOutcome.detail`, `Signal.detail`, `Issue.message`) is `DeterministicText`: object reprs (`0x7f…`) and absolute host paths other than `/work` are rejected. Diagnostics carry a `code` plus structured `args` and are rendered from fixed templates (`core.diagnostics.TEMPLATES`), never from `str(exc)`.

```mermaid
classDiagram
  class InputArtifact { artifact_id; path; format; role; size }
  class Document { artifacts; bib_files; records; citations; manuscript_authors; detected_style }
  class BibFile { artifact_id; blocks; macros; directives }
  class BibRecord { record_id; logical_key; key; label; entry_type; fields; duplicate_fields; parents; inherited; authors; identifiers; issued; view_uncertainty; raw_text; entry_close_offset }
  class FieldValue { name; raw_name; raw; value; delimiter; field_span; value_span; macro_refs; text_span; provenance; uncertainty }
  class Provenance { kind; location; evidence; inherited_from; transforms; rule_ids }
  class Uncertainty { confidence; reasons; alternatives }
  class Exchange { exchange_id; request_fingerprint; provider; status; headers; body_sha256; transport_error; retrieved_at* }
  class Evidence { evidence_id; kind; provider; exchange_id; dataset_lookup_id; render_run_id; outcome; not_found_rule; json_paths_used }
  class ProviderRecord { provider; provider_record_id; identifiers; title; authors; issued; work_kind; relations; updates; evidence }
  class Candidate { candidate_id; record_id; work_cluster_id; retrieval; query; provider_record }
  class MatchResult { comparisons; constraints; total_weight; decision; work_cluster_id; trace }
  class VerificationResult { verdict; signals; best_match; alternatives; coverage; thresholds; relevance_table_version; field_differences; retraction }
  class RecordLink { source_record_id; target_record_id; method; uncertainty }
  class Issue { rule_id; severity; logical_key; field; discriminator; location; original; expected; evidence; fingerprints; baseline_state; suppressions }
  class Correction { correction_id; record_id; diffs; mode; state }
  class DuplicateGroup { group_id; class; members; pairs; canonical_record_id; key_migrations }
  class RunManifest { command; stages_run; inputs; config_hash; rules_hash; state; style; versions; snapshot_id; as_of_date; result_hash; host+ }
  Document "1" o-- "*" InputArtifact
  Document "1" o-- "*" BibFile
  Document "1" o-- "*" BibRecord
  BibRecord "1" o-- "*" FieldValue
  FieldValue --> Provenance
  FieldValue --> Uncertainty
  Evidence --> Exchange : exchange_id
  Provenance --> Evidence : EvidenceRef
  ProviderRecord --> Evidence : EvidenceRef
  Candidate --> ProviderRecord
  MatchResult --> Candidate : candidate_id
  VerificationResult --> MatchResult
  RecordLink --> BibRecord : record_id x2
  Issue --> Correction
  Issue --> Evidence : EvidenceRef
  DuplicateGroup --> BibRecord : record_id
```

Fields marked `*` are VOLATILE (stored, not hashed); `+` marks PRIVATE (not exported by default).

### 5.1 Identity of things

| Object | Identifier | Stable across bibliography versions? |
|---|---|---|
| Input artifact | `artifact_id` = SHA-256 of the bytes | no (content) |
| Record | `record_id` = `artifact_id[:16]:ordinal`: display and intra-run joins only | no |
| Record (logical) | `logical_key`: `key:<casefold(key)>` (the n-th repeat of a key in one file adds `#n`); keyless PDF references `pdf:<H(normalized title, first-author family, year)[:16]>`; only when the title is unknown `label:<printed label>` with the uncertainty reason `label_only_identity` | yes (edits, insertions and renumbering do not change it) |
| Citation | `occurrence_id` = `artifact_id[:16]:c<ordinal>` | no |
| Exchange | `exchange_id` = SHA-256 of the non-volatile exchange JSON | content |
| Evidence | `evidence_id` = SHA-256 of the non-volatile evidence JSON (`Evidence.build`) | content |
| Dataset lookup / render run | `lookup_id` / `run_id` = content hash; snapshot keys `dataset_fingerprint` = H(dataset, version, key), `render_fingerprint` = H(engine name, style sha, input sha, options sha) | content |
| Snapshot | `snapshot_id` = SHA-256 of (`format`, `as_of_date`, `datasets`, sorted entries) | content |
| Correction | `correction_id` = `Correction.compute_id(diffs)` = H(sorted diff identities); a diff identity is H(`logical_key`, field, op, before, after). Independent of `record_id` and of evidence ids, so approvals survive edits elsewhere in the file and provider refreshes. | yes |
| Duplicate group | `group_id` = `DuplicateGroup.compute_id(sorted member record_ids)` | no (re-derived per run) |
| Issue | fingerprints `citeproofIdentity/v1` and `citeproofValue/v1` over `logical_key` (section 22) | yes |
| Run result | `result_hash` = `AnalysisResult.content_hash()` | everything non-volatile |

### 5.2 Records, fields and files

`BibRecord.fields` keeps every source field, custom ones included, as a `FieldValue` holding:

- `raw`: the LaTeX as written, used for byte-preserving output; `raw_name` keeps the original field-name case
- `value`: decoded Unicode, used for comparison
- `delimiter` (`brace`, `quote`, `bare`, `concat`), `field_span` (whole `name = value`, for REMOVE), `value_span` (for CHANGE) and `macro_refs` (`journal = tpami`), so the writer works purely on original bytes plus spans; `BibRecord.entry_close_offset` is the insertion point for ADD
- `text_span`: code-point offsets into `BibRecord.raw_text` for fields parsed from free text (PDF, hand-written `thebibliography`), where byte offsets into the artifact mean nothing
- `provenance` and `uncertainty`

A repeated field is kept in `BibRecord.duplicate_fields` (first occurrence wins in `fields`), so `CP-SYN` can report it. `BibFile` (one per `.bib` artifact, `Document.bib_files`) tiles the file into blocks (`entry`, `string`, `preamble`, `comment`, `implicit_comment`, `failed`) with byte spans, holds the `@string` macro table and the inline `citeproof-disable-next-entry` directives as `SuppressionDirective`s.

**Inheritance.** `BibRecord.parents` lists `crossref`/`xdata`/`xref` references (`ParentRef`: kind, key, resolved record id). `fields` holds only the entry's own fields. `core.normalize.inheritance` fills `BibRecord.inherited` following bibtex/biber semantics (for example `booktitle <- title` for `inproceedings <- proceedings`); inherited values carry `ProvenanceKind.INHERITED` and `Provenance.inherited_from`. `effective_fields()` merges both views for matching. A correction to an inherited value targets the parent (`FieldDiff.target_record_id`), and the writer never materializes parent fields into children.

The structured views (`authors`, `editors`, `identifiers`, `issued`) are derived deterministically by `core.normalize` only. Their own uncertainty is in `BibRecord.view_uncertainty`, so "absent in source" and "could not parse" are distinguishable. Any `Confidence` below `high` must carry reason codes. `Uncertainty.alternatives` are `Alternative{reading, field_assignments}` in grammar order, so competing field assignments are expressible. A missing value is `None` with `Confidence.UNKNOWN`. Values are never guessed.

`Document.manuscript_authors` (with provenance: `\author` in `.tex`, PDF title page with uncertainty, or `[manuscript] authors` in config) feeds `self_citation_ratio`; the metric is not applicable when the list is empty.

### 5.3 Provider side

- `OutboundQuery` is the only shape that can describe data sent to a registry (section 14). A title sent in a search carries `title_confidence` and `title_reasons` so the privacy policy can be checked.
- `ProviderRecord` is normalized external metadata. Each one carries an `EvidenceRef` that names the JSON paths read. `relations`, `updates` and `short_container_titles` must be sorted by a total key (`relation_sort_key`, `update_sort_key`), so the server's JSON key order never leaks into results.
- `LookupResult` is tri-state. Its validators enforce these rules:
  - `found` ⇒ there is at least one record.
  - `unavailable` ⇒ a reason is given.
  - every result is backed by evidence, except `unavailable` with a reason in `NO_EVIDENCE_REASONS` (`disabled`, `unsupported`, `privacy_blocked`), which send no request.

### 5.4 Matching

- `FieldComparison` records the comparator id with its version, the raw `Score`, the agreement level and the configured integer weight.
- `ConstraintOutcome` uses `TriState`.
- Candidates are grouped into **work clusters** before any ambiguity test (`Candidate.work_cluster_id`, `MatchResult.work_cluster_id`: `doi:<doi>`, `arxiv:<base id>`, `pmid:`, `dblp:` or `cand:<candidate_id>` when no shared identifier exists). The same work returned by Crossref, OpenAlex and DBLP is one cluster, so it cannot create a spurious `AMBIGUOUS` verdict.
- `MatchResult.trace` is the ordered list of decision steps. Each step names the versioned rule or policy that produced it.

### 5.5 Issues and corrections

An `Issue` carries the fields the spec requires:

- rule id and rule version
- severity and category
- message (`DeterministicText`)
- affected record (`record_id`, `logical_key`, key), field, location
- original and expected values
- evidence references
- correction policy and an optional fix
- `discriminator` and fingerprints
- SARIF `baseline_state` and `suppressions`, which are either set on every issue or on none (enforced by the `AnalysisResult` validator)

A `FieldDiff` is the field-level difference. It names `record_id`, `logical_key`, `target_record_id` (the parent for inherited values), `field` (with `@type` for the entry type), `op`, `before`, `after`, a `basis` (`DiffBasis`: `identifier_lookup`, `search_match`, `rule`, `consolidation`, `user`) and `agreeing_lineages`. Every diff, REMOVE included, needs evidence or a rule id. Removing an identifier field needs evidence that it points elsewhere.

A `Correction` groups diffs for review. `mode` is `suggest` or `autofix`. `AUTOFIX` is refused by the validator for:

- any field in `IDENTITY_FIELDS` (doi, title, author, year, date, `@type`, eprint, isbn, pmid) unless the basis is `identifier_lookup` (a lookup of an identifier already in the entry); a DOI found by search is always a suggestion
- `consolidation` and `user` diffs and every REMOVE

Agreement is counted in **source lineages**, not providers (`PROVIDER_LINEAGE`: OpenAlex and Semantic Scholar count as `crossref` lineage; PubMed and Europe PMC as `nlm`).

### 5.6 Duplicates, links, citations, rendering, suggestions, metrics, manifest

- `DuplicateGroup` (classes `confirmed` and `probable` only) and `PairDecision` (section 23). Validators enforce: `group_id` equals the hash of the members; the canonical record is a member; every pair references members; no pair inside a group carries a cannot-link; `cannot_link_checked_all_pairs` is `True` (every member pair was checked at merge time, not only blocked pairs); every key migration points to the canonical member's key.
- Related publications are pairwise `RelatedLink`s (record or group on each side, kind, evidence), so chains (preprint → conference → journal) are representable. Identical citation keys become `KeyRename` proposals (`key` → `key_2`) addressed by record id.
- `KeyMigrationMap` is flattened, cycle-free and records `key_comparison` (`casefold` for bibtex, `exact` for biber).
- `RecordLink` aligns records across artifacts (PDF reference ↔ `.bib` entry ↔ `.bbl` item) with a `LinkMethod` (`key`, `hyperref_anchor`, `label`, `order`, `metadata`) and an uncertainty. `StyleComparison` names both `expected_record_id` and `actual_record_id` and the link method.
- `CitationOccurrence` records how it was found (`via`), the keys or printed labels, and the resolved records; citations are sorted by `occurrence_sort_key`.
- `RenderResult`: an `unavailable` result carries a reason and no output. A produced result records its engine and evidence. Output is discarded when a limit is hit. Parsed `EngineFinding`s (code, key, line) are hashed; raw `engine_messages` are VOLATILE.
- `ManuscriptSuggestion` (location with page, page label or line; record and key; rule ids; original and proposed text; evidence; `page_unavailable_reason` when neither a PDF nor `.synctex` gives a page) and `ReviewRequired` (record, reasons) feed the suggestions export and the review-required `.bib`.
- `MetricDefinition` and `MetricValue` hold exact integer numerators and denominators plus the value as a decimal string or `null`. Validators: denominator 0 ⇒ value `null`; ratios have numerator ≤ denominator and value = `ratio_value(n, d)` (6 dp, ROUND_HALF_EVEN); distributions sum their breakdown to the numerator and have value `null`. A stratified metric (`MetricDefinition.stratified_by`, e.g. per entry type and field, or per rule) emits one `MetricValue` per `stratum`; `(key, population, stratum)` is unique. `RuleApplicability` counts must sum to `evaluated`.
- `RunManifest` (version 2) records `command`, `stages_run`, mode, inputs, `config_hash`, `rules_hash`, `state` (`StateHashes`: suppressions, baseline, approvals), `style` (with its SHA-256), software versions (packages, engines, plugins, packaged data hashes and user-fetched dataset versions), the mandatory `snapshot_id` and `as_of_date`, and the `result_hash`. `host` is PRIVATE. `Report` adds `rules: tuple[RuleDescriptor, ...]` so SARIF `reportingDescriptor`s are produced purely, and its validator checks that `manifest.result_hash` equals the result's hash.

### 5.7 Verdict semantics

`citeproof.model.enums.Verdict` and `core.verdict.policy` implement the verdicts. The decision table below is the normative summary. `VERIFICATION_PROTOCOL.md` holds the full protocol: signal catalogue, provider relevance matrix, correctable-differences predicate and hybrid definition.

**Signals** (`Signal`) have a code from the fixed `model.verdict.SIGNAL_CATALOGUE`. The catalogue fixes each code's `IndependenceGroup` and maximum strength; the `Signal` validator rejects any other group or a higher strength. Groups are never chosen per provider. Signals in the same group count once. A STRONG signal must carry at least one `EvidenceRef` and a `basis_confidence` of `exact` or `high` (a field extracted at MEDIUM or LOW confidence can never produce a strong signal).

| Group | Signal codes | Max strength |
|---|---|---|
| `doi_ra` | `doi.not_registered`: doi.org/ra says "DOI does not exist" for **every** reading of the DOI (after stripping trailing punctuation and URL escapes; all dehyphenation alternatives looked up; `readings_checked` records them). Must reference `doi_ra` evidence. | strong |
| `id_resolution` | `id.not_registered` (non-DOI identifier documented as non-existent, all readings), `id.resolves_to_other_work` | strong |
| `search` | `search.no_candidate`: no candidate at or above `lower` in at least `min_reachable_providers` relevant reachable search registries | strong |
| `hybrid` | `hybrid.fields_from_two_works`, `hybrid.authors_disjoint_on_exact_title` | strong |
| `venue` | `venue.not_publishing_in_year`, `venue.issn_unregistered` | moderate |
| `internal` | `internal.doi_prefix_venue_mismatch`, `internal.year_after_as_of_date`, `internal.page_range_implausible` | weak |

**Coverage.** `ProviderCoverage` has one row per provider (unique, sorted) with its `ProviderRole` (`search_registry`, `id_registry`, `registration_agency`, `dataset`; fixed for built-ins in `FIXED_PROVIDER_ROLES`), outcome, `unavailable_reason` iff unavailable, request count (≥ 1 unless the reason sends no request: disabled, offline, not in snapshot, privacy blocked, run budget exhausted) and `relevant_to_work_kind`. `reachable_search_providers()` counts distinct providers with role `search_registry`, outcome `found`/`not_found`, ≥ 1 request and `relevant_to_work_kind`. Relevance comes from the packaged `data/verification/provider_relevance.yaml` (`ProviderRelevanceTable`, version recorded in `VerificationResult.relevance_table_version` and its SHA-256 in `SoftwareVersions.data`). doi.org/ra and datasets never count.

**Decision table.** The first matching row wins. The `trace` records which row matched.

| # | Condition | Verdict |
|---|---|---|
| 1 | No provider answered (every coverage row is `unavailable`) | `NOT_CHECKED` |
| 2 | Two identifiers of the record resolve to works that conflict (cannot-link between them) | `IDENTIFIER_CONFLICT` |
| 3 | An identifier resolves (`found`) but the hard identity constraints against the entry fail. Metadata search still runs, and its match, if any, is reported as the suggested target. | `ID_POINTS_ELSEWHERE` |
| 4 | The hybrid predicate of VERIFICATION_PROTOCOL.md §4 holds | `HYBRID_SUSPECTED` |
| 5 | The best two candidates from **different work clusters** are both MATCH and within `ambiguity_margin` | `AMBIGUOUS` |
| 6 | The best candidate is a MATCH and there are no field differences | `VERIFIED` |
| 7 | The best candidate is a MATCH and every difference satisfies the correctable-differences predicate (VERIFICATION_PROTOCOL.md §3) | `VERIFIED_WITH_CORRECTIONS` |
| 8 | The best candidate is a MATCH, or a POSSIBLE reached by identifier, but an identity-relevant field differs | `METADATA_MISMATCH` |
| 9 | No match, and coverage is insufficient: fewer than `min_reachable_providers` relevant reachable search registries, or an `unavailable` identifier lookup | `UNRESOLVED` |
| 10 | No MATCH, POSSIBLE or ABSTAIN candidate anywhere, enough coverage, the relevance table is loaded, and STRONG signals from at least `min_strong_signal_groups` (≥ 2) distinct groups of which at least one is not `search` | `LIKELY_FABRICATED` |
| 11 | Otherwise. This includes "searched widely, found nothing" for entries without a DOI, books, theses and software. | `UNVERIFIED` |

The `VerificationResult` validator enforces rows 1, 5, 6, 7, 9, 10 and 11 independently of the policy code, using `VerdictThresholds` recorded in the result (floors `MIN_STRONG_SIGNAL_GROUPS = MIN_REACHABLE_PROVIDERS = 2` are shared with `VerdictConfig`, which may only raise them). "Search found nothing" contributes at most one strong group and can therefore never produce `LIKELY_FABRICATED`, alone or with a second provider. Work kinds with fewer than two relevant registries (books, theses, reports, software, unknown) can never be `LIKELY_FABRICATED`.

**Retraction.** Retraction status is orthogonal to the verdict. It is stored in `RetractionReport` and surfaced through `status` rules.

---

## 6. Provider interface

The interface lives in `src/citeproof/providers/base.py` and `src/citeproof/providers/transport.py`.

```python
class Provider(ABC):
    name: ClassVar[str]; adapter_version: ClassVar[str]
    def __init__(self, transport: Transport, context: ProviderContext): ...  # context: timeout_s, search_rows, max_pages, contact presence
    def capabilities(self) -> ProviderCapabilities          # role, RateLimitPolicy, search_fields, max_batch, search_rows,
                                                            # max_pages, batch_absence_means, response_headers_read, licence
    def lookup_by_id(self, identifier: Identifier) -> ProviderCall
    def search(self, query: OutboundQuery) -> ProviderCall   # default: UNAVAILABLE(unsupported)
    def lookup_batch(self, ids: tuple[Identifier, ...]) -> tuple[ProviderCall, ...]
    def send_or_unavailable(self, query, request) -> HttpResponse | ProviderCall  # TransportError -> recorded UNAVAILABLE

class RegistrationAgencyResolver(ABC):                      # doi.org/ra
    def resolve(self, dois) -> (tuple[RaResult, ...], tuple[Evidence, ...])

class DatasetIndex(Protocol):                               # implemented by adapters.storage
    def lookup(self, dataset: str, key: str) -> DatasetAnswer | None   # rows + dataset version + content hash
class DatasetProvider(ABC):                                 # retraction_watch; receives a DatasetIndex, not a Transport
    def lookup_by_id(self, identifier: Identifier) -> ProviderCall    # DATASET evidence -> DatasetLookup snapshot entry

class Transport(Protocol):
    def send(self, request: HttpRequest) -> HttpResponse      # raises TransportError(reason) if no response
```

- **Determinism.** A provider is a pure function of its inputs and the responses it receives. It reads timestamps from `HttpResponse.retrieved_at` or `TransportError.retrieved_at`. It never reads the clock, the environment, the filesystem or SQLite, and it never sees secrets.
- **Exchange vs Evidence.** The transport layer records *what happened on the wire* as an `Exchange` (section 8). Only the provider knows what a response *means* (a 404 is NOT_FOUND for Crossref but not for every registry), so the provider builds `Evidence` that points at the exchange (`exchange_for_response` / `exchange_for_error` compute the same `exchange_id` the recorder stores). A transport never builds Evidence.
- **Tri-state contract.** The table in the `providers/base.py` docstring is normative. `default_http_outcome()` maps 429, 5xx, 401, 403, 3xx and 202 (anti-bot) to `UNAVAILABLE`, and the `Evidence` validator enforces the same mapping. Only the provider may declare `NOT_FOUND`, only for a *documented* "no such record" response with HTTP status 200, 400, 404 or 410 (or DATASET evidence), and only with a versioned `not_found_rule` (for example `crossref.404_text_plain@1`; the Crossref rule requires the allow-listed `content-type: text/plain`).
- **Transport failures are evidence.** A timeout, DNS or network error, an offline miss, a replay miss or an exhausted per-run request budget produces `Evidence(kind=HTTP, http_status=None, outcome=UNAVAILABLE, reason)` pointing at an `Exchange` with `transport_error` set. Only `disabled`, `unsupported` and `privacy_blocked` produce no evidence, because nothing was sent.
- **Batches.** Identifiers are sorted, de-duplicated and chunked into `max_batch` slices. Every batch `HttpRequest.queries` lists one `OutboundQuery` per identifier ("what was sent"). Absence of an id from a batch answer is `NOT_FOUND` only where `batch_absence_means = "not_found"` (doi.org/ra); otherwise the id is re-tried singly. The cache stores per-id slices under a synthetic per-id fingerprint linked to the parent exchange, so adding one DOI to a `.bib` does not invalidate every chunk.
- **DOI rule.** Before any conclusion that a DOI does not exist, the resolver step `identifier.doi.ra` must have run, for every reading of the DOI. A Crossref 404 for a DataCite or mEDRA DOI is a routing fact, not a non-existence signal.
- **`ProviderCall`** pairs the `LookupResult` with every `Evidence` it produced, in request order. The validator checks that the ids match.
- **Capabilities** are shown at `GET /api/v1/providers` and on the Settings page. `response_headers_read` must be a subset of the response header allow-list.
- **Testing.** `FixtureTransport` maps request fingerprints to recorded `HttpResponse`s, to an `UnavailableReason` (raised as `TransportError`) or to a sequence of answers (for example 503 then 200). Unknown requests raise `TransportError(NOT_IN_SNAPSHOT)`. Every provider ships recorded fixtures for these cases: found, not found, 429, 5xx, timeout, anti-bot, and schema drift.

```mermaid
sequenceDiagram
  participant P as pipeline (retrieve)
  participant Q as core.matching.queries
  participant Pr as Provider (e.g. Crossref)
  participant T as Memo→PrivacyGuard→Recording→Caching→Retrying→RateLimited→Httpx
  participant S as snapshot sink / evidence store
  P->>Q: plan(record, PrivacyPolicy) → OutboundQuery[]
  P->>Pr: lookup_by_id(Identifier) / search(OutboundQuery)
  Pr->>T: send(HttpRequest{queries})  (no secrets; Credential slots only)
  T->>S: Recording: Exchange + blob (response OR transport error)
  T-->>Pr: HttpResponse (status, allow-listed headers, body) | TransportError(reason)
  Pr-->>P: ProviderCall(LookupResult tri-state, Evidence[] → exchange_id)
  P->>S: store Evidence
```

---

## 7. Provider catalogue

Pacing defaults follow `00-SUMMARY` §2. The configuration can only *tighten* them.

**1.0 providers** (`providers.registry.builtin_names("1.0")`, `config.models.DEFAULT_PROVIDERS`):

| Provider (`name`) | Role | Lookup by | Search | Default pacing | Key | Default |
|---|---|---|---|---|---|---|
| `doi_ra` | registration_agency | DOI (batched, comma-separated) | – | 2/s, concurrency 1 | none | on |
| `crossref` | search_registry | DOI | title + surnames + year (`query.bibliographic` built from those fields only) | public: 5/s single, 1/s list, concurrency 1. Polite pacing applies only if the user configured an email. | optional (Plus) | on |
| `datacite` | search_registry | DOI (incl. 10.48550 arXiv) | title | 1/s | none | on |
| `openalex` | search_registry | DOI (singleton, free) | title (`include_pulled=true`) | 5/s, budget header rule | optional | on |
| `dblp` | search_registry (domain: CS; never counts towards fabrication coverage) | DBLP key | title (+ surnames) | 1 request / 1.5 s, `app=CiteProof_<ver>` | none | on |
| `arxiv` | id_registry | arXiv id | – (existence via DataCite first) | 1 request / 3 s, single connection | none | on |
| `retraction_watch` | dataset | DOI, PMID (local index via `DatasetIndex`) | – | n/a (DATASET evidence) | none | on if the user has fetched it |

**Scope (amended 2026-12-11):** `semanticscholar`, `pubmed` and `europepmc` are in 1.0. Still post-1.0: per-provider thread pools, the poppler cross-check, ISO 25012 metric tags. ADR-019 is confirmed, so public identifiers (arXiv, PMID, DBLP, ISBN, ISSN, ...) are sent by default (section 14), and users may restrict them.

Publisher APIs (Springer, Elsevier, IEEE) are out of scope for 1.0. ACM is never scraped.

---

## 8. Evidence and provenance model

Two layers, so that the recorder and the providers never need each other's knowledge:

- **Exchange** (`model/snapshot.py`, transport layer). One per request outcome: `request_fingerprint`, provider, method, sanitized URL, **either** `status` with allow-listed response `headers` and `body_sha256`, **or** `transport_error` (an `UnavailableReason`). `retrieved_at`, `attempts`, `elapsed_ms` and `from_cache` are VOLATILE. `exchange_id` is the content hash. The recorder writes Exchanges only.
- **Response header allow-list.** `RESPONSE_HEADER_ALLOWLIST` = `content-type`, `retry-after`, `location`, `x-concurrency-limit`, `etag`, plus the prefixes `x-ratelimit-` and `x-rate-limit-`. Names are lower-cased and sorted; everything else (cookies, server banners) is dropped by `HttpxTransport` and rejected by `HttpResponse`. Headers are part of the exchange id and of the bundle, so replay can rebuild an identical `HttpResponse`.
- **Evidence** (`model/evidence.py`, provider layer). It holds:
  - the provider and adapter version
  - `exchange_id` (HTTP), `dataset_lookup_id` (DATASET) or `render_run_id` (RENDER)
  - the request fingerprint, method and sanitized URL, HTTP status (None for a transport error)
  - the tri-state outcome, its reason, and for NOT_FOUND the `not_found_rule`
  - the response SHA-256, media type and size
  - the JSON paths used and the query interpretation (for example the OpenAlex OQL)
  - for local engines and datasets: an `EngineInfo` or `dataset_version`

  `retrieved_at`, `attempts`, `elapsed_ms` and `from_cache` are VOLATILE. Evidence is also produced for `USER` (approvals).
- **Request fingerprint.** `HttpRequest.fingerprint()` hashes the provider, method, URL, sorted public parameters, sorted public headers and the body hash. Credentials and the `queries` audit list are excluded. The fingerprint is the key for the memo, the cache, the snapshot and the fixtures.
- **Blobs.** Raw response bodies (and render outputs) are stored once, by SHA-256, compressed with zlib in the evidence store. Evidence is never edited. A changed response produces new evidence.
- **Provenance chain.** Every `FieldValue` has a `Provenance`:
  - kind (`input`, `extracted`, `normalized`, `inherited`, `provider`, `consolidated` or `user`)
  - source location; `inherited_from` for inherited values
  - evidence references
  - an ordered list of transform ids, such as `latex.decode@1` or `normalize.doi@1`
  - the extraction rule ids

  A provider-derived value cannot exist without an `EvidenceRef`. That rule is a validator.
- **Explainability.** From any issue or correction the UI can walk this chain:

  ```text
  Issue.evidence → Evidence → Exchange (status, headers) → blob (raw response) + json_paths_used
  Issue → Correction → FieldDiff.evidence (+ basis, agreeing_lineages)
  ```

  `MatchResult.trace` and the rule `trace` explain *why* the decision was made.

---

## 9. Caching, rate limiting and retry

The transports compose as decorators, outermost first. The concrete ones live in `adapters/http` and `snapshot`; `MemoTransport`, `PrivacyGuardTransport` and `FixtureTransport` are in `providers/transport.py`.

```text
online : Memo( PrivacyGuard( Recording( Caching( Retrying( RateLimited( Httpx ))))))
offline: Memo( PrivacyGuard( Recording( Caching( OfflineTerminal ))))   # miss → TransportError(OFFLINE), recorded
replay : Memo( PrivacyGuard( Replay(snapshot) ))                      # miss → NOT_IN_SNAPSHOT | SnapshotMissError (strict)
```

- **Memo: one outcome per fingerprint per run.** The first outcome for a request fingerprint, including a `TransportError` or an UNAVAILABLE response, is reused for every later identical request in the same run. Without it, two records sharing a DOI could get 503 then 200 live but the same answer on replay. `SnapshotBuilder` additionally raises `DeterminismViolation` if two different outcomes are ever recorded for one fingerprint.
- **Privacy guard.** Checks every `HttpRequest.queries` against the run's `PrivacyPolicy` and raises `PrivacyViolation` (a planning bug, exit 70) instead of sending.
- **Cache.** SQLite `http_cache` keyed by request fingerprint. Responses are stored by status class:
  - 2xx, plus the documented not-found responses (404 and similar)
  - `UNAVAILABLE` responses are never cached
  - 429, 5xx, timeouts and anti-bot pages are never cached

  TTLs (online mode only):
  - `ttl_days` (7) for metadata
  - `retraction_ttl_days` (1) for responses whose evidence feeds retraction status (Crossref works, OpenAlex singletons)
  - `negative_ttl_days` (1) for NOT_FOUND

  **Offline mode ignores TTLs** (results must not depend on the wall clock); a stale hit is marked `stale=true` in volatile exchange metadata. A cache hit still produces an exchange in the run's snapshot, with `from_cache=true` and the original `retrieved_at`.
- **Rate limiting and retry.** `Retrying` sits *outside* `RateLimited`, so **every attempt** passes the gate. Both share a per-provider `GateState`: a 429 or `Retry-After` sets `blocked_until` for the whole provider, not only for the one request. `RateLimitPolicy` holds the minimum interval (separate for search and list calls), concurrency, `max_retries`, backoff, `max_retry_after_s` (beyond it the 429 is returned and maps to `UNAVAILABLE(rate_limited)`; a CI run never sleeps for hours) and `header_rules: tuple[RateHeaderRule, ...]` (header name, meaning `remaining`/`limit`/`interval`/`reset`, action), for example OpenAlex `x-ratelimit-remaining-usd` → `BUDGET_EXHAUSTED`, Crossref `x-rate-limit-limit`/`x-rate-limit-interval`, `x-concurrency-limit`. A `cost` rule gives the price of a list request; `RateLimitPolicy.budget_scope` (`all` or `list`) says which requests a spent budget stops. OpenAlex declares `list`: its keyless budget pays only for searches and `filter=doi:` lists, so once the remaining budget is below the last list price those fail fast as `BUDGET_EXHAUSTED` while the free singletons keep flowing, and the budget refusal (a 429) does not block the provider. A spent budget is remembered per provider, scope and UTC day in the user store (`provider_budget_spent`). Retry and rate limiting take an injected `Clock` and `Sleeper` (`adapters/clock.py`), so they are tested with `FakeClock`. 4xx responses other than 429 are never retried.
- **Concurrency.** Providers run **sequentially** in 1.0 (ADR-007 revised). This also settles SQLite writes: one connection, one writer (section 21).
- **Timeouts and budgets.** Per request (`ProviderConfig.timeout_s`, passed via `ProviderContext`). The per-provider run budget is a **request count** (`ProviderConfig.max_requests_per_run`), not wall time; requests beyond it become `UNAVAILABLE(run_budget_exhausted)` deterministically and are recorded.
- **Identification.** The User-Agent is `CiteProof/<version> (+https://citeproof.usask.ca/)` and never contains an email address. Credentials such as `mailto` or `x-api-key` are injected only by `HttpxTransport` and only when they are configured.

---

## 10. Snapshots and offline replay

```mermaid
flowchart LR
  run[run] -->|RecordingTransport / DatasetProvider / render| sb[SnapshotBuilder]
  sb --> snap[SnapshotManifest<br/>id = H(format, as_of_date, datasets, sorted entries)]
  snap -->|export| zip[.cpsnap deterministic ZIP]
  zip -->|import + verify hashes| es2[(other machine)]
  es2 --> rep[ReplayTransport + recorded datasets + recorded renders] --> same[identical result_hash]
```

- **Always a snapshot.** Every run (online, offline or replay; with or without providers) creates a snapshot, possibly with no entries, so `snapshot_id` is never null and always covers the run's `as_of_date`. `as_of_date` is an explicit run input (`--as-of`, default today's UTC date at run start, taken by the CLI from `adapters.clock`). In replay it is taken from the snapshot, and a conflicting `--as-of` is a usage error. It is the only notion of "today" that the core sees (year plausibility, suppression expiry).
- **Entries.** `SnapshotEntry(kind, fingerprint, record_id, blob_ids)` with three kinds:
  - `http`: request fingerprint → `Exchange` (response or transport error) + body blob
  - `dataset`: `dataset_fingerprint(dataset, version, key)` → `DatasetLookup` (rows used) — Retraction Watch, LTWA
  - `render`: `render_fingerprint(engine name, style sha, input sha, options sha)` → `RenderRun` (exit status, `EngineInfo`) + `.bbl`/`.blg`/stdout blobs

  `SnapshotManifest.datasets` records the user-fetched dataset versions used.
- **Bundle.** A `.cpsnap` file is a ZIP that contains `manifest.json`, `exchanges/<id>.json`, `datasets/<id>.json`, `renders/<id>.json` and `blobs/<sha256>`. Entries are sorted, timestamps are fixed at 1980-01-01 00:00, permissions are fixed at 0644, and compression is DEFLATE at a fixed level, so the same snapshot gives a byte-identical bundle.
- **Import.** Import checks the following before it registers the snapshot:
  - member names must match `^(manifest\.json|(exchanges|datasets|renders)/[0-9a-f]{64}\.json|blobs/[0-9a-f]{64})$` (no zip-slip)
  - size limits
  - every blob hash
  - every exchange, lookup and run id (`expected_id()`)
  - the snapshot id
- **Replay.** `citeproof replay SNAPSHOT INPUTS…` (or `check --replay`) uses `ReplayTransport` only, so no network code path is constructed. Because the provider logic is deterministic, the same requests are re-derived. `ReplayTransport` rebuilds `HttpResponse(status, allow-listed headers, blob)` or re-raises `TransportError(recorded reason)`, so a recorded timeout replays as a timeout. Dataset lookups are answered from the recorded `DatasetLookup`s. Renders are answered from the recorded `RenderRun`; an official `.bst` recorded with its run (output `style.bst`) is taken from the snapshot, so the replay needs no TeX; `compare_engine` compares the local engine's name and version with the recorded ones (the executable hash is recorded but not compared, because it differs between processor architectures and builds of one release) and fails under `--strict` or adds a `CP-ENG` diagnostic in lenient mode; with no local engine the recorded output is used without a finding. A miss produces `UNAVAILABLE(not_in_snapshot)` in lenient mode, or exit code 5 under `--strict`.
- **Self-check.** `check --self-check` replays the run's own snapshot immediately and compares the result hashes. A mismatch is a `DeterminismViolation` (exit 70). `tests/test_review_contracts.py` covers a recorded timeout and a 503-then-200 sequence.
- **Retention.** Snapshots referenced by runs or baselines are pinned. `cache prune` removes unpinned blobs older than the TTL.

---

## 11. Determinism guarantees and enforcement

**Guarantee.** Suppose the following are equal:

- input bytes
- configuration (`config_hash`)
- rule set (`rules_hash`)
- software versions (CiteProof, the exact-pinned output-affecting packages, Python minor version and `unicodedata.unidata_version`, engines, plugins and data hashes)
- evidence snapshot (`snapshot_id`, which also fixes `as_of_date` and the user-fetched dataset versions)
- project state (`RunManifest.state`: SHA-256 of the effective suppressions, the baseline and the approvals)
- the resolved style content (`RunManifest.style.sha256`)

Then `result_hash` is equal, and every export except the manifest's VOLATILE and PRIVATE fields is byte-identical. `run mode` (online, offline, replay), file paths and configured credentials (contact email, API keys; their values and their presence) are deliberately **not** part of the tuple: an online run and its replay must agree, and so must runs with and without credentials over the same evidence. Credentials and fixed companion values that travel only with them (PubMed's `tool`) are `Credential` slots, outside the request fingerprint and the sanitized URL, so the recorded evidence does not depend on them either.

| Mechanism | Where |
|---|---|
| Canonical JSON (`sort_keys`, compact, `allow_nan=False`, trailing newline) | `model.base.canonical_dumps` |
| VOLATILE fields (timestamps, durations, host) excluded from hashes | `model.base.stable_jsonable` |
| Secrets hash as `null` (no value, no presence) | `config.models.CiteProofConfig.stable_json` |
| No sets in models. Multi-valued string fields are `SortedStrs`. Every emitted collection is sorted by an explicit total key and validated: `AnalysisResult` checks records, issues (`issue_sort_key`: None-safe `(path or '', line or 0, pdf_page or 0, rule_id, identity, value)` with stable JSON as the last tie-break), unique `(rule_id, identity, value)`, citations, verifications, groups, links, metrics `(key, population, stratum)` and the SARIF all-or-none rule. Provider mappings sort relations and updates. | models (`RESULT_SORT_KEYS`), `core.hashing` |
| Integer milli-bit weights; scores rounded to 6 decimal places before comparison and output; exact rational metrics with ROUND_HALF_EVEN decimal strings | `model.base.Score`, `core.matching.scoring`, `core.stats.compute` |
| PDF coordinates rounded to centipoints before any sort; total sort keys with a stable index; pdfminer `LAParams` never used | `adapters.pdf.plumber`, `extract.pdf.*` |
| No clock, randomness or environment in the pure layers; no `id()`/`hash()`; no unsorted set iteration. `as_of_date` is a run input recorded in the snapshot. | `tests/test_architecture.py` |
| Kleene evaluator without short-circuiting, so the trace is order-independent | `core.rules.evaluator` |
| RE2 for every rule regex; regexes compiled at load time | `model.rules.MatchesArgs` |
| Output-affecting dependencies pinned with `==`; the full resolved closure locked in `uv.lock`; installed versions of the output-affecting closure (including pydantic-core, latexcodec, charset-normalizer) recorded in `SoftwareVersions.packages`; a test checks pins, lock and environment agree | `pyproject.toml`, `uv.lock`, `SoftwareVersions`, `test_lockfile_agrees_with_exact_pins_and_environment` |
| No free text from exceptions or engines in hashed fields: `DeterministicText`, diagnostic templates, VOLATILE raw engine messages, the sandbox work dir is always `/work` | `model.base`, `core.diagnostics` |
| Replays reproduce transport failures, datasets and renders, not only HTTP bodies; one outcome per fingerprint per run | sections 9 and 10 |
| Engines run with `LC_ALL=C`, `SOURCE_DATE_EPOCH=0`, fixed `max_print_line`, and inputs escaped to LaTeX | `render.bibtex`, `adapters.sandbox` |
| Plugins load in sorted order, with their versions recorded | `citeproof.plugins` |
| Concurrency never decides order: results are keyed and sorted after collection | `pipeline.orchestrator` |

CI checks:

- `test_hash_independent_of_pythonhashseed` (already present) runs the hash in fresh processes under different `PYTHONHASHSEED` values.
- A golden two-process test per fixture PDF and `.bib` will be added.
- Replay equality is tested for every recorded end-to-end scenario.
- The suite runs on Python 3.12, 3.13 and 3.14. The result hash is only promised equal within the same Python minor version, because `unicodedata` versions differ.

---

## 12. Sandbox design

`adapters/sandbox/runner.py` provides the sandbox, and `render/bibtex.py` and `render/pandoc.py` use it. Findings come from docs/research/09 §2.

```mermaid
flowchart TB
  rec[records] --> esc[escape non-ASCII to LaTeX<br/>pylatexenc UnicodeToLatexEncoder]
  esc --> dir[fresh temp dir:<br/>refs.bib, style.bst, job.aux written by CiteProof]
  dir --> bw[bwrap --unshare-all --die-with-parent --new-session --clearenv<br/>--ro-bind /usr /usr --symlink usr/lib /lib --symlink usr/lib64 /lib64 --symlink usr/bin /bin<br/>--ro-bind TEXMF --ro-bind ENGINE_DIR --bind tmp /work --chdir /work<br/>--proc /proc --dev /dev --setenv PATH ...]
  bw --> pl[prlimit --cpu --fsize --as  (no NPROC)]
  pl --> bt[bibtex job]
  bt --> out[.bbl / .blg captured]
  out --> map{exit status}
  map -->|0| ok[ok / ok_with_warnings]
  map -->|2| err[error: keep .bbl, report]
  map -->|1| fatal[error]
  map -->|signal / timeout| lim[timeout / resource_limit: discard output]
```

- **File names.** CiteProof writes `job.aux` itself with `\citation{…}`, `\bibstyle{style}` and `\bibdata{refs}`. File names are fixed. User paths never reach argv, `\bibstyle` or `\bibdata`, because bibtex ignores `openin_any` (docs/research/09). Citation keys are validated against `[^{}\\,%\s#~]+`.
- **Environment.** `openout_any=p`, `openin_any=p` (defence in depth), `shell_escape=f`, `BIBINPUTS=.`, `BSTINPUTS=.`, `LC_ALL=C`, `max_print_line=10000` and `SOURCE_DATE_EPOCH=0`. No network namespace (`--unshare-all`).
- **Binds.** `/usr` read-only, plus `--symlink usr/lib /lib`, `--symlink usr/lib64 /lib64` and `--symlink usr/bin /bin` (needed by the dynamic loader on merged-/usr systems). The runner resolves each engine's executable (`shutil.which` + `realpath`) and read-only binds its directory when it lies outside `/usr`: TeX Live under `/usr/local/texlive/<year>/bin/<arch>` and the `pypandoc_binary` pandoc inside the venv. `PATH` is set explicitly to the bound directories. The bound paths are recorded in `EngineInfo.detail` in symbolic form (`<venv>`, `<python>` and `~` replace `sys.prefix`, `sys.base_prefix` and the home directory, so evidence ids do not depend on the user name or checkout location). The citeproc-py interpreter binds only its installation and the directories of the packages its isolated worker imports, never the working directory or `PYTHONPATH`, and is unavailable if a bind would expose `/` or the home directory. The work directory is always mounted at `/work`, so no random temp path reaches messages.
- **Limits.** Wall timeout (10 s), `RLIMIT_CPU` (10 s), `RLIMIT_FSIZE` (5 MiB), `RLIMIT_AS` (1 GiB). Output from a killed run is discarded.
- **Sandbox per operating system** (`adapters/sandbox/`; all platform code branches on `adapters.sandbox.host.host_os()`). Every run records its isolation mode in `EngineInfo.isolation` and the matching **sandbox level** in `EngineInfo.detail["sandbox_level"]` (`adapters/sandbox/levels.py`):

  | Host | Isolation mode | Level | Confinement |
  |---|---|---|---|
  | Linux with a working bwrap (`sandbox.use_bwrap`) | `bwrap` | `os-sandbox` | namespaces as above, no network, read-only root, only `/work` writable; rlimits through `prlimit` |
  | Linux without bwrap, other POSIX systems | `rlimits-only` | `limits-only` | rlimits, scrubbed environment, private temp dir, wall timeout |
  | macOS | `sandbox-exec` | `os-sandbox` | a profile generated per run (`adapters/sandbox/macos.py`): `(deny network*)`; `(deny file-write*)` except the run's private temp dir and `/dev/null`; `(deny file-read*)` of `/Users`, `/Volumes`, the home and temp directories except the engine's own directories; `(deny process-fork)`; `(deny process-exec*)` except the engine; rlimits before `exec` (`RLIMIT_AS` best effort: macOS does not enforce it) |
  | macOS without a working `sandbox-exec` | `rlimits-only` | `limits-only` | as on Linux without bwrap |
  | Windows | `job-object` | `limits-only` | a Job Object per run (`adapters/sandbox/windows.py`, ctypes): `JOB_OBJECT_LIMIT_PROCESS_MEMORY`, `JOB_OBJECT_LIMIT_JOB_TIME`, `JOB_OBJECT_LIMIT_ACTIVE_PROCESS` = 4 (a launcher such as a virtual environment's `python.exe` runs the real program as a child), `KILL_ON_JOB_CLOSE`, `DIE_ON_UNHANDLED_EXCEPTION`; the process starts suspended and is resumed only once it is in the job; limit messages arrive on the job's completion port; scrubbed environment (system variables only; temp and profile variables point into the work dir); output above the file-size limit is detected after the run |
  | Windows without Job Objects | `timeout-only` | `none` | scrubbed environment, private temp dir, wall timeout |

  The profile and the Job Object limits are generated deterministically from the configuration and the probed engine paths. The bwrap self-test and a `sandbox-exec` self-test (`true` under a generated profile) decide whether the OS sandbox is usable; if not, the runner falls back to limits-only and records the reason. Windows has no OS sandbox CiteProof can apply without administrator rights, so its best level is `limits-only`.
- **Untrusted styles.** *Official* styles (a `.bst` found by `kpsewhich`, a CSL style from the pinned snapshot) render at every level. A user-supplied `.bst` (project file or plugin) and the citeproc-py fallback renderer (a full interpreter parsing the style) are *untrusted* (`SandboxJob.untrusted`): they run only at the `os-sandbox` level unless the user passes `--allow-unsandboxed-styles` (`check`, `render`) or sets `sandbox.allow_unsandboxed_styles = true`. The older name `sandbox.allow_unisolated` sets the same field, so the config hash does not depend on the spelling. Otherwise the render is `unavailable` with a fixed reason that names the flag. pandoc always runs with its own `--sandbox`, so CSL styles rendered by pandoc are not untrusted.
- **Determinism.** The sandbox level describes the environment and never changes a verdict. It is recorded in the RENDER evidence (the `EngineInfo` of the `RenderRun`) and in `RunManifest.versions.engines`, and shown in the reports (Engines and Renderings tables), by `citeproof render` and by `citeproof engines`. A replay uses the recorded runs, so the same snapshot gives the same `result_hash` on every platform and edition.
- **Pandoc** runs with `--sandbox --citeproc` through the same runner. Input is CSL JSON produced by CiteProof, and the style and locale come from the pinned snapshot.
- **citeproc-py** runs in a subprocess (`python -I -B -c WORKER`) through the same runner, never in-process (design decision of 2026-12-11). Style findings in the documented gap categories are suppressed (`RenderResult.suppressed_categories`, `data/csl_known_gaps.yaml`): punctuation-in-quote, label separators, `initialize="false"`, NLM month spacing, raw dates, citation-number collapsing.
- **Snapshot.** Every render is a `RenderRun` snapshot entry (section 10) with the `.bbl`, `.blg` and stdout as blobs (and, for an official `.bst`, the style file as `style.bst`), so replay on another machine, or in the browser, reuses the recorded output and compares engine names and versions instead of silently re-rendering with a different TeX Live.
- **Evidence.** Every render produces `RENDER` evidence containing:
  - engine name, version and executable SHA-256
  - isolation mode
  - style and locale SHA-256
  - `max_print_line`
  - pylatexenc version
  - input hash
- **Never faked.** A CSL rendering is never presented as `.bst` output, and the reverse is also true.

---

## 13. PDF extraction design

Design decision: rule-based only, following docs/research/08 §5.

1. **Adapter.** `adapters.pdf` reads the PDF into a `RawPdf`:
   - pdfplumber `page.chars` and link annotations, with `laparams=None`
   - pypdfium2 named destinations and `/PageLabels`
   - all coordinates rounded to centipoints
2. **Pure pipeline.** `extract.pdf` processes the `RawPdf` in this order:
   1. `chars` (composition, ligatures, `(cid:N)`)
   2. `words`
   3. `layout`: header and footer removal, band XY-cut, gutter detection, merging
   4. `lines` (superscripts)
   5. `sections` (heading regex table, end detection by style)
   6. `splitter`: `[n]` or `n.` markers, hanging indent, or hyperref anchors
   7. `joiner`: de-hyphenation against a pinned word list whose hash is recorded
   8. `core.refparse`: style detection, then a per-style FSM. Each field carries a `text_span`, a rule id and a confidence.
   9. `citations`: numeric with ranges, superscripts (gated), author-year driven by the parsed list, hyperref links
   10. `selfcheck`
3. **Hyperref `cite.*` destinations** play two roles. At runtime they are a high-confidence signal for entry starts and for citation→reference links. In tests they are the oracle.
4. **Uncertainty.** Every split, join and field decision that is not certain adds a reason code (registry: `core.refparse.reasons.REASONS`) to `Uncertainty`. These surface as `extraction` category issues (`CP-EXT-*`), and the extracted BibTeX export annotates them. Uncertain extractions cannot produce strong verdict signals: a STRONG signal needs `basis_confidence` EXACT or HIGH, and an identifier with `dehyphenation_ambiguous` (or any alternative reading) yields `doi.not_registered` only if **every** reading is absent at doi.org/ra (section 5.7).
   A field is HIGH only when the printed text settles both its value and its boundaries:
   - **Line breaks.** A field whose text holds an ambiguous line-break decision is at most MEDIUM, with the other reading as an alternative. This covers a compound prefix (`Pre-`/`training`), a hyphen before a capital letter (`Relation-`/`Adapter`), and a DOI broken after `.`, `-` or `)`. Names keep HIGH across a hyphen kept before a capital letter (`Pin-`/`Han`).
   - **Boundaries.** `core.refparse` caps fields whose boundary the text does not settle, with the reason `field_boundary_ambiguous`. Examples: an author list that stops before more names, a title that holds a locator, a date or a name list, and a container cut where its name goes on. The cap is LOW for authors and containers and MEDIUM for titles. Such titles are therefore never sent as search queries (section 14).
   - **Layout and section boundaries.** A bare number at a page edge is judged only as a page number: it is removed in the margin band, when it follows the page sequence of other pages, or when it is the outermost line and roman, in step with one other page, or in a document of fewer than three text pages (`2045` ending a DOI is kept). A band too short to have its own gutter inherits the gutter of the band above, or the page gutter, if no row crosses it; lone page numbers are left out of the gutter projection. A spacing-split list (no markers, no indent) is split at a page or column top when 90 % of its gap-separated runs open like an author-date entry (`SplitConfig.opening_pct`). The section ends at a heading-style line only when that style carries less than 10 % of the first entries' text (`SectionConfig.heading_style_body_pct`), so a SIAM heading set in the entry font is not an end; a lettered appendix heading must start with capitals, and a biography end needs a degree or position verb.
   - **Abstentions added in part 2 of the hardening.** A letter read from a math symbol font (`CMSY`, `MSAM`, `Symbol` and similar, `selfcheck.is_symbol_font`) puts its field at MEDIUM with `math_symbol_glyph`. In a numbered list, an entry that holds another entry's `[n]` marker after a space is LOW with `column_order_uncertain`, and any entry with a line of uncertain column order is at most MEDIUM. A single letter before a line-end hyphen keeps the hyphen (`e-mails`, `X-ray`); a join of two known words of four or more letters is ambiguous (`waste-water`) unless the second part is a word ending (`genera-tors`, `steward-ship`). In `core.refparse`, a given-name-like word before a colon, a colon right after an author list with a written-out given name, two or more written-out persons with no title, a title ending in a spaced full stop, and a caseless-script author list with two equally strong readings are capped (`field_boundary_ambiguous`, `title_boundary_guessed`, `author_grammar_ambiguous`).
   - **Abstentions added in part 3 of the hardening.** A title read through a full stop up to the segment that holds the year or the locators is MEDIUM (`title_boundary_guessed`, the first sentence as the alternative) when the sentence after the stop reads like a series or an edition (`Monographs in ...`, `Lecture Notes`, `..., II`, `2nd edn.`); a sentence without such words (a translated title in parentheses) stays in the title at HIGH. A title that holds a year set off by commas while no year was found outside it is MEDIUM. A name after the title with no volume, issue or pages and no `In` cue is a journal at most MEDIUM (`container_role_uncertain`); when it names a thesis or a report (`Ph.D. dissertation, EPFL`, `RFC Editor, Tech. Rep.`) or is an imprint (`Publisher[, Place...][, 2nd edn.]`, `Place: Publisher` before chapter pages) it is not a container at all; with a volume or an issue number a colon name is a journal (`Shofar: An Interdisciplinary Journal of Jewish Studies, vol. s8-I, no. 18`), and a volume the locator grammar cannot read (`s8-I`) is still cut off the journal name. An article-number page range (`19:1–19:21`) is read whole, and a trailing `volume`/`number` word is not part of a container. In a two-column document, a band without a gutter of its own, above it or on its page takes the document's gutter when no row crosses it and no row is a table row (the last two lines of a list at the top of the right column).
   - **Citations by printed number.** When every entry of a numeric list carries a unique printed number and the numbers are not 1..N, a numeric or superscript citation resolves by the printed number (`find_citations(numbers=...)`); a number no entry carries is an unresolved target (`citation_target_unresolved`, LOW) rather than a link to the entry at that position.
5. **Coordinates and hidden text.** Glyphs outside the visible page box (offset MediaBox/CropBox, bleed, rotation) keep their signed coordinates and add the reason `outside_page_box`; extraction never crashes on them. The reader also tracks the clipping region (clip paths `W`/`W*` and form XObject `/BBox`es, each as its bounding box, restored with `Q`); a glyph that lies wholly outside it adds the reason `outside_clip_path`. `RawPdf` keeps every glyph; `extract.pdf.chars.normalize_page` leaves out glyphs that are not visible (`is_hidden`: outside the clip, or wholly more than 1 pt outside the page box), so the clipped rest of an included PDF page never yields entries or citations. A glyph that only straddles the page edge is kept.
6. **Shared grammars.** The free-text reference grammars live in `core.refparse` and are shared with `formats.bbl.thebibliography` (hand-written `\bibitem` lists). Field results carry `text_span` (code-point offsets into `raw_text`), a rule id and a confidence.
7. **Planned, not 1.0:** a poppler `pdftotext -bbox-layout` cross-check (GPL, subprocess).

---

## 14. Security and privacy model

**Data leaving the machine.** The only data that can leave is an `OutboundQuery`:

- **For lookups:** one persistent identifier present in the input, of a type in `privacy.allowed_identifier_types`. The default is every public identifier type (ADR-019, confirmed on 2026-12-11). Users may restrict it.
- **For searches:** a title (at most 512 characters, no control characters), at most 10 surnames (each without any whitespace, so tabs and newlines are rejected), and a year. A title extracted from a PDF is sent only at `title_confidence` ≥ `privacy.min_title_confidence` (default HIGH) and without a blocking reason (`field_boundary_ambiguous`, `column_order_uncertain`), so merged body text cannot leak. `privacy.allow_search = false` disables searches entirely.

`PrivacyPolicy.violations(query)` is the single predicate. It is applied twice: by `core.matching.queries` when planning (a refused query becomes `UNAVAILABLE(privacy_blocked)` with no request) and by `PrivacyGuardTransport`, the outermost transport, on every `HttpRequest.queries` (a violation there is a bug: `PrivacyViolation`, exit 70). Raw reference strings, venues, abstracts and manuscript text cannot be represented in the model. The queries sent are recorded per request, and the UI can list them ("What was sent").

Two values are added at the transport layer:

- the contact email and API keys, only when the user configured them (there are no defaults)
- DBLP's non-personal `app=CiteProof_<ver>`

**Offline and selective use.** The following modes exist:

- `network.mode = offline`: cache only
- `replay`: snapshot only
- per-provider `enabled` flags

Semantic Scholar, PubMed and Europe PMC receive only `OutboundQuery` values like every other provider; PubMed's `email`/`tool` parameters and Europe PMC's `email` are sent only when a contact email is configured. Retraction Watch data and the ISSN LTWA are fetched only by an explicit `citeproof data fetch …` command. Docker images are never pulled. There is no telemetry and no update check.

**Secrets:**

- They are read only from the user config file or environment variables (`CITEPROOF_CONTACT_EMAIL`, `CITEPROOF_<PROVIDER>_API_KEY`).
- They are held as `SecretStr` and are never part of requests, fingerprints, evidence, logs, reports or the config hash. Not even their presence is hashed: a configured credential changes only which requests may be sent and how fast, which the evidence already records, so runs with and without credentials over the same evidence give the same `config_hash` and `result_hash`. `config show`, the settings page and `GET /providers` still say whether each one is set.
- A project `citeproof.toml` that contains secrets produces a warning.

**Untrusted inputs:**

- Size limits per artifact, and page and entry limits.
- Text is decoded with `surrogateescape`.
- pdfplumber runs with a per-page time budget enforced by the adapter.
- lxml runs with `resolve_entities=False` and `no_network=True` (no XXE).
- YAML is loaded with ruamel round-trip, which builds no Python objects, and duplicate keys are rejected.
- Rule regexes use RE2 (no ReDoS).
- Rule conditions use a whitelisted AST (no `eval`).
- Snapshot ZIP members are whitelisted by name.
- TeX and pandoc run in the sandbox (section 12).

**Web/API:**

- Binds to `127.0.0.1` by default. Binding to any other address requires `--host` and prints a warning. An optional bearer token is available.
- **People on a shared server** (`pipeline.tenancy`, `adapters.accounts`). On `127.0.0.1` without a users file there is one user, as before. Otherwise the server runs in one of three modes (`ApiSettings.tenancy_mode`):
  - *accounts* (`--users FILE`): a TOML users file lists each person with only a salted scrypt hash of their access code and a 16-hex lookup hash (codes are 256-bit random values made by `citeproof users add`, printed once). The web pages sign in on `/login` and keep a random session id (server memory, 12 hours idle) in the `citeproof_account` cookie; the REST API takes the access code as a bearer token. Removing an account or giving it a new code ends its sessions. Each account's folder id is a random value kept in the users file (`folder`), so a new person given the name of a removed account starts with an empty folder; `users add NAME --reuse-folder ID` gives an earlier folder back on purpose (entries without `folder` keep the folder derived from the name). The administrator flag is read again with the users file: a demoted administrator loses the `--project` folders at the next request.
  - *private sessions* (`--private-sessions`, and the default on another address without `--token` or `--users`, outside a container): each browser gets an unguessable session id in the `citeproof_private` cookie (`HttpOnly`, `SameSite=Lax`, `Max-Age` the session lifetime after the last use: `--session-hours` hours, 2 by default on another address, 90 days on a loopback address). The cookie value is the id plus an HMAC-SHA256 signature under a server key kept in `<workspace>/.sessions/session.key` (owner-only, so sessions survive a restart); a value the server did not sign is replaced by a new session, so nobody can plant a known session id in someone else's browser (session fixation). The folder of a session is named by a hash of the id, so the id is never stored. Private sessions keep browsers apart; they do not check who anyone is. A cross-site request without the cookie that is not a top-level navigation never gets a new one (it would replace the browser's session). Clearing the cookies loses access. The server deletes a session's folder once it has not been used for the session lifetime (`Tenancy.sweep`: on requests at most once a minute and every 5 minutes on a timer), never while one of its checks is waiting or running (such a session's use is recorded instead); use is recorded at most every 1/24 of the lifetime (5 minutes for 2 hours), and each record renews the cookie. `citeproof serve-cleanup --older-than-hours N` (or `--older-than DAYS`) does the same from a scheduled job. Account folders are never deleted on their own. "Delete my checks now" (`/workspace/delete`, one confirmation step with the CSRF token; `DELETE /api/v1/workspace`) erases the requester's whole folder at once through `Tenancy.delete_workspace`, which holds off new checks of that person while it deletes (`RunWorker.closing`), refuses with `409 workspace_busy` while one of their checks is waiting or running, never touches the `--project` folders, forgets the cached services and finished checks of that person, and in a private session clears the cookie.
  - *shared token* (`--token` alone): one workspace for everyone who knows the token, unchanged; the server warns that it is shared.
  Each account or session (a `Tenant`) gets its own `LocalServices` over `<workspace>/.users/<account id>/` or `<workspace>/.sessions/<session hash>/`: its own projects folder and user store (evidence, snapshots, cache). The request guard resolves the tenant and puts its services on the request; `api.get_services` and `web.services_of` return them, and the app-wide services know no project. A project, run, correction, evidence or snapshot id of someone else is therefore unknown to every route and answers `404`, exactly like an id that does not exist (`tests/e2e/multiuser` walks the route table to check this). All tenants share one run worker; each person may have at most `MAX_PENDING_RUNS` (3) checks waiting or running (more answer `429`, code `queue_full`), and the queue page names the check that is running now only when it is the person's own. `<workspace>/.users` and `<workspace>/.sessions` are made owner-only (`0700`) when the server starts, so other accounts on the server machine cannot read the private workspaces from disk. Folders named with `--project` are visible to administrators (`admin = true`) and, with `--shared-project`, read-only to everyone: requests that change data get services without those folders. `/settings` (the operator's contact email and API keys) is for administrators only.
- CSRF tokens on state-changing forms, cookies `HttpOnly` (`SameSite=Strict` for the CSRF and shared-token cookies, `SameSite=Lax` for the account and private-session cookies, so that a link from another site keeps the session), `Secure` over HTTPS or with `--secure-cookies` behind an HTTPS proxy.
- Jinja autoescape.
- CSP `default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; frame-ancestors 'none'`. There is no inline script.
- **The public website beside the checker** (`citeproof serve --site-dir DIR`, `web.site_files`; `deploy/docker-run.sh` sets `CITEPROOF_SITE_DIR=/opt/citeproof-site`, the environment form of the option, so that a rolled-back older image, which has no such option, still starts). `DIR` is the website built in its server layout (`scripts/build_site.py --layout server`): the documentation pages, the browser edition, `robots.txt`, `sitemap.xml` and `site.json`, which carries the site's address, the two content security policies of the build and the home page's structured data. The request guard answers a `GET`/`HEAD` of a file of the folder after the host and cross-site checks and before token, account or session handling: no sign-in, no private session, no cookie, an `ETag` (SHA-256 prefix computed at start-up) with `Cache-Control: no-cache`. Files below `/browser/` get the browser edition's policy (`'wasm-unsafe-eval'`, its worker, the registries in `connect-src`), every other file the documentation pages' policy (`default-src 'none'`, no script), both with `frame-ancestors 'none'`; the server's own pages keep the CSP above. The browser edition shares the checker's origin, and with it the visitor's cookies: a script injected under `/browser/` could make same-origin requests to the API and to the visitor's private pages, so its policy must never allow inline scripts or `'unsafe-eval'` (a test pins this), and its report frame stays sandboxed without `allow-scripts` or `allow-same-origin`. A file of the website at an address a route of the server answers (`/about`, `/static/...`, `/api/...`) is left out at start-up with a warning, so the website can never take the place of a page of the checker. `/index.html` and `/index.html.md` redirect to `/`, `/browser` to `/browser/`; hidden files, `site.json`, `404.html`, `CNAME` and symbolic links are never served. A folder without a valid `site.json` logs one warning and the server runs without the website. With a website, `/` and `/about` carry a description, a canonical link and Open Graph tags (and on `/` the structured data from `site.json` and the optional verification tags from `CITEPROOF_GOOGLE_SITE_VERIFICATION` / `CITEPROOF_BING_SITE_VERIFICATION`), a visitor without checks sees what CiteProof is beside the New check form, and the pages link to the guides on the same host. Every other answer of the server carries `X-Robots-Tag: noindex`. An address no route answers (a mistyped or former address) gets the not-found page without a private session.
- Raw evidence bodies are served as `text/plain` attachments with `X-Content-Type-Options: nosniff`.
- Uploads are stored under the project directory with content-addressed names.

**Outputs.** Paths in models are project-relative (`RelPath` validator). `RunManifest.host` is VOLATILE and PRIVATE: `export_json()` drops it, and every report writer uses `export_json()`; a test asserts that the default JSON export contains no `host` key.

**Licences:**

- pandoc and poppler are GPL and only run as optional subprocesses.
- `.bst` files are located with `kpsewhich` and never vendored.
- CSL styles are CC BY-SA and vendored unmodified at a pinned SHA, with a NOTICE.
- Retraction Watch data is never redistributed.
- Semantic Scholar attribution is recorded.

---

## 15. Configuration model

The model is `src/citeproof/config/models.py`, and `config/loader.py` loads and merges it.

```toml
# citeproof.toml (project) - example
# contact_email: put it in the user config (~/.config/citeproof/config.toml) or CITEPROOF_CONTACT_EMAIL

[privacy]
allowed_identifier_types = ["doi", "arxiv", "isbn", "issn", "pmid", "pmcid", "dblp", "openalex", "s2", "s2_corpus"]   # default (ADR-019 confirmed)
min_title_confidence = "high"

[providers.dblp]
enabled = true
max_requests_per_run = 500
search_rows = 5

[matching]
upper = 12000              # integer milli-bits
lower = 4000
ambiguity_margin = 2000
[matching.weights.title]
exact = 10814
near = 5129
similar = 1000
diff = -6626

[verdict]
min_reachable_providers_for_fabrication = 2   # may only be raised
min_strong_signal_groups = 2                  # may only be raised

[rules]
paths = ["rules/local.yaml"]
severity_overrides = { "CP-STYLE-005" = "off" }
suppressions_file = ".citeproof/suppressions.yaml"
baseline_file = ".citeproof/baseline.json"

[style]
style = "IEEEtran"         # .bst name or "csl:<id>"
# file = "styles/custom.bst"  # user style: the path is not hashed, its content is (RunManifest.style.sha256)

[manuscript]
authors = ["Doe, Jane"]    # overrides extraction for self_citation_ratio

[sandbox]
wall_timeout_s = 10
# allow_unsandboxed_styles = true  # also run a user .bst / citeproc-py without an OS sandbox

[ci]
fail_on = "error"
fail_on_regression = true
```

- **Precedence, lowest to highest:**
  1. defaults
  2. the user file
  3. the project file
  4. the environment (secrets only)
  5. CLI `--set section.key=value` and dedicated flags such as `--style`
- **Validation.** `extra="forbid"` throughout. Unknown keys are reported with `file:line`. Provider sections are checked against the provider names known at load time (built-ins from `providers.registry` plus discovered plugins: `check_provider_names(known)`), not against a hard-coded list.
- **Config hash.** `CiteProofConfig.config_hash()` is the SHA-256 of the stable JSON. Excluded (VOLATILE): output paths, cache path, report formats, `network.mode`, `rules.paths`, `rules.suppressions_file`, `rules.baseline_file` and `style.file`. **Content** is hashed instead: rule files in `rules_hash`, suppressions/baseline/approvals in `RunManifest.state`, the resolved style in `RunManifest.style.sha256`. Secrets contribute nothing, not even their presence (every secret field hashes as `null`). The hash therefore does not change when a project moves or between an online run and its replay. It appears in every report, the SARIF `run.properties` and the CSV header comment.
- **Run options.** Mode, snapshot, strict replay, `--as-of`, `--dry-run`, `--no-store` and `--self-check` are a separate, non-hashed `RunOptions` value (recorded as `RunManifest.mode`, `snapshot_id`, `as_of_date`, `command`).
- **Rules hash.** The SHA-256 over the sorted (logical name, bytes) of every loaded rule file, built-in and user. It is reported separately as `rules_hash`.

---

## 16. Error taxonomy

The taxonomy is defined in `src/citeproof/errors.py`. Remote failures are **not** exceptions: they are `Outcome.UNAVAILABLE` with an `UnavailableReason`. Partial parse failures are not exceptions either: they are `Diagnostic` or `Issue` objects.

| Exception | `code` | Exit | Meaning |
|---|---|---|---|
| `UsageError` | `usage` | 2 | bad CLI usage |
| `ConfigError` / `RuleLoadError` | `config` / `rules.load` | 2 | invalid configuration or rule file (`file:line:col`) |
| `InputError`, `UnsupportedFormatError`, `ParseError`, `ExtractionError` | `input.*` | 3 | an input cannot be processed at all |
| `SandboxError`, `EngineUnavailableError` | `sandbox`, `engine.unavailable` | 4 | only when the user required the engine (`--require-engine`) |
| `SnapshotError`, `SnapshotMissError`, `IntegrityError` | `snapshot.*` | 5 | bad bundle, strict-replay miss, hash mismatch |
| `StorageError` | `storage` | 6 | SQLite failure or schema mismatch |
| `GateFailed` | `gate.failed` | 1 | findings at or above `ci.fail_on`, or a regression |
| `InternalError`, `PrivacyViolation`, `DeterminismViolation` | `internal.*` | 70 | bugs; always reported |

The API maps these to RFC 9457 `application/problem+json` with `type = "urn:citeproof:error:<code>"`:

- 400: config and usage errors
- 422: input errors
- 409: snapshot integrity errors
- 503: engine unavailable when required
- 500: internal errors

---

## 17. Extension points

| Extension | Mechanism | Contract |
|---|---|---|
| Custom provider | entry point group `citeproof.providers` → `Provider` or `DatasetProvider` subclass | `providers/base.py`. Must declare capabilities, including `role` and `search_fields`. Must pass the shared provider conformance tests against its own recorded fixtures. Disabled until enabled in config (`[providers.<name>]`, validated against the names known at load time). A plugin provider counts towards fabrication coverage only if the relevance table lists it. |
| Custom check function | entry point group `citeproof.checks` → a `CheckSpec(name, version, scope, params_model, fn)` | Pure, deterministic, signature `(subject: CheckInput, params) -> CheckOutcome` (RULE_SPECIFICATION.md §5). The name must be namespaced (`acme.isbn_publisher_match`). Added to the per-run immutable `CheckRegistry`. |
| Rule pack | entry point group `citeproof.rulepacks` → a directory of YAML files, or `rules.paths` in config | `model/rules.py` schema. Rule ids use the pack's own prefix (`ACME-META-001`). `CP-` is reserved. |
| Style | user `.bst` or `.csl` file (`style.file`, or given as an input artifact), or entry point group `citeproof.styles` | Content hashed into `RunManifest.style.sha256` and the evidence. Runs in the same sandbox. |
| Metric | YAML under `data/metrics` or a plugin rule pack | `MetricDefinition` schema |
| Output format | `report.*` modules (internal for 1.0) | Pure `Report → bytes` |

All discovery happens in `citeproof.plugins.discover()`, which returns a `PluginSet` value (sorted by group, name, distribution). Plugin versions go into `SoftwareVersions.plugins`, so they participate in the determinism guarantee. No module holds global mutable plugin state.

---

## 18. REST API resource map

The base path is `/api/v1`. It is served by `citeproof serve`; its packages (FastAPI, Uvicorn, python-multipart) are base dependencies, so every install has it (the `api` extra remains as an alias). JSON bodies use the canonical models in export form (no PRIVATE fields). Lists are sorted and paginated with `?cursor=&limit=`, and the cursor is opaque. Routers call `pipeline.services` (`ProjectService`, `RunQueryService`, `ApprovalService`, `SuppressionService`) only; the web views call the same services, so API and UI cannot drift.

**Per-person data.** On a server with accounts or private sessions (section 14), the services a route receives through `get_services` are those of the person who sent the request: every list holds only their projects, runs and snapshots, and any other id answers `404` (never `403`, so the existence of someone else's data does not leak). With accounts, API clients send `Authorization: Bearer <access code>`; the web session cookie may read the API (`GET`) but not change data. `GET /health` needs no sign-in.

**1.0 scope.** health/version/engines/providers, projects and inputs, runs (start, status, manifest), records and record detail, issues, evidence (+ body), duplicates (+ migration map), corrections (+ PATCH), suppressions, baseline, snapshots (list, show, export, import) and exports. The remaining endpoints (citations, render, stats, metrics, rules CRUD/validate, rule-config, compare) are also in 1.0 (scope decision of 2026-12-11). Additional read endpoints: `GET /corrections/{cid}`, `GET /runs/{rid}/exports`, `GET /runs/{rid}/citations/coverage`, `GET /runs/{rid}/render/comparisons`, `GET /metrics/{key}` and `GET /rules/schema`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/health`, `/version` | liveness; versions |
| GET | `/engines` | bibtex, kpsewhich, biber, pandoc, bwrap and prlimit availability and versions |
| GET | `/providers` | capabilities, enabled flag, key *presence* |
| DELETE | `/workspace` | delete my checks now: erase the requester's private workspace (accounts and private sessions only; `409` while one of their checks runs) |
| GET, POST | `/projects` | list or create projects |
| GET | `/projects/{pid}` | project detail |
| GET, POST | `/projects/{pid}/inputs` | list or upload artifacts (multipart) |
| POST | `/projects/{pid}/runs` | start a run `{command, mode, overrides, snapshot_id?}` → 202 with `run_id` |
| GET | `/runs/{rid}` | status and summary counts |
| GET | `/runs/{rid}/manifest` | `RunManifest` |
| GET | `/runs/{rid}/records` | records with verdicts (`?verdict=&q=`) |
| GET | `/runs/{rid}/records/{record_id}` | `BibRecord` + `VerificationResult` + field comparison |
| GET | `/runs/{rid}/issues` | `?severity=&rule=&category=&baseline_state=&suppressed=` |
| GET | `/runs/{rid}/duplicates` | duplicate groups |
| GET | `/runs/{rid}/duplicates/{gid}` | one group |
| GET | `/runs/{rid}/migration-map` | key migration map |
| GET | `/runs/{rid}/citations` | occurrences and coverage matrix |
| GET | `/runs/{rid}/render` | `RenderResult` and `StyleComparison[]` |
| GET | `/runs/{rid}/stats` | `MetricValue[]` |
| GET | `/metrics` | metric definitions |
| GET | `/runs/{rid}/corrections` | proposals (`?state=`, `?mode=`, `?kind=fix\|fill`, `?safe=`, `?key=`) |
| GET | `/runs/{rid}/corrections/safe` | the safe set (VERIFICATION_PROTOCOL.md 14.7): ids, digest, counts per kind and field |
| POST | `/runs/{rid}/corrections/accept-safe` | `{digest, note}` → approves the set named by the digest (409 when it changed); one USER evidence record per approval |
| PATCH | `/corrections/{cid}` | `{state: approved \| rejected, note}` → recorded as USER evidence |
| GET, POST | `/projects/{pid}/suppressions` | list or create (justification required) |
| DELETE | `/projects/{pid}/suppressions/{sid}` | remove |
| GET, PUT | `/projects/{pid}/baseline` | show, or set from `{run_id}` |
| GET | `/runs/{rid}/compare?baseline=` | new, unchanged, updated, absent |
| GET | `/rules` | list rules |
| GET | `/rules/{id}` | rule detail |
| POST | `/rules/validate` | YAML body → errors with line and column |
| GET, PUT | `/projects/{pid}/rule-config` | severity overrides and disabled rules |
| GET | `/evidence/{evidence_id}` | `Evidence` |
| GET | `/evidence/{evidence_id}/body` | raw body (attachment) |
| GET | `/snapshots` | list snapshots |
| GET | `/snapshots/{sid}` | `SnapshotManifest` |
| GET | `/snapshots/{sid}/export` | `.cpsnap` |
| POST | `/snapshots/import` | import a bundle |
| GET | `/runs/{rid}/exports/{format}` | `json`, `csv`, `sarif`, `html`, `bib-corrected`, `bib-extracted`, `bib-review`, `diff`, `migration-map`, `suggestions`, `duplicates`, `reflist` (`?file=` one of `references.corrected.txt`, `references.annotated.txt`, `reference-list.json`, `reference-list.csv`, `references.bib`); `?decisions=current` applies the decisions stored now to `bib-corrected`, `bib-review` and `diff` |

---

## 19. Web UI page map and visual system

The UI is server-rendered with Jinja2. Each page is a GET route that works without JavaScript. Small vanilla JS modules (`static/js/`, no build step) add these enhancements:

- table filtering and sorting
- keyboard navigation (`j`/`k` rows, `/` focuses the filter, `Enter` opens, `?` shows help)
- diff toggling

| Page | URL | Content |
|---|---|---|
| Projects | `/` | project list, last run status, "New run" |
| Run overview | `/runs/{rid}` | verdict distribution table, issue counts by severity and category, baseline delta, manifest (config hash, snapshot id, versions) |
| References | `/runs/{rid}/references` | dense table: key (monospace), verdict, issues, providers reached, retraction status. Filterable. |
| Reference detail | `/runs/{rid}/references/{record_id}` | field-by-field comparison: original vs each provider value with evidence links; match trace; issues; proposed diffs with approve/reject |
| Issues | `/runs/{rid}/issues` | code-scanning-style list: severity, rule id, message, location (file:line or p. N), baseline state, suppression |
| Evidence | `/evidence/{id}` | request (sanitized URL, fields sent), status, outcome, hashes, JSON paths used, raw body viewer (escaped text) |
| Duplicates | `/runs/{rid}/duplicates` | groups with class, members, pair evidence, canonical choice and reason, consolidation table, migration map |
| Citations | `/runs/{rid}/citations` | cited-vs-listed matrix, missing and uncited lists with page numbers |
| Style | `/runs/{rid}/style` | engine and version or "unavailable: reason"; expected vs extracted token diff per reference |
| Statistics | `/runs/{rid}/stats` | metric table: value, numerator / denominator, population, applicability, excluded-unknown; definition shown inline |
| Corrections | `/runs/{rid}/corrections` | review queue; bulk approve requires explicit selection; "Accept all safe fixes" (`/runs/{rid}/corrections/accept-safe`: a confirmation page counting the set, then a CSRF-checked POST carrying its digest); added fields labelled with their registry, each revertible; export corrected or review-required `.bib` and diff |
| Rules | `/rules` | rule catalogue with category, default and effective severity, version, deprecation; per-project overrides form; YAML validation form |
| Suppressions and baseline | `/projects/{pid}/suppressions` | suppressions with justification, status, author, expiry; baseline selection |
| Snapshots | `/snapshots` | list, export, import |
| Settings | `/settings` | providers (enabled, key present yes/no, pacing, terms link), network mode, engines status |

On a server with accounts the pages ask for the personal access code on `/login` and the header names the signed-in account; with private sessions it says "Private session". People who are not administrators do not see the Settings page there (it answers 404).

**1.0 scope.** Projects, Run overview, References, Reference detail, Issues, Evidence, Duplicates and Corrections. Citations, Style, Statistics, Rules, Suppressions and baseline, Snapshots and Settings pages are **planned** for 1.1 (their data is already in the JSON/HTML reports and the CLI).

Visual system ("Swiss timetable", modern palette): white paper, graphite ink, thick graphite rules and one strict left edge, so the state of every reference can be read at a glance, as on a departure board. A dense engineering tool in the spirit of SonarQube or GitHub code scanning, with real colour only in a few confident flat fields: the graphite app bar, the blue primary action and the solid error chip.

**Stylesheets.** `web/static/css/citeproof.css` holds the tokens and every shared component (report, web interface, browser edition, documentation site). `app.css` adds what only the served pages need (tab row, forms, filters, review pages). `fonts.css` holds the `@font-face` rules and is linked only by the web pages. Every colour is a custom property of `:root` in `citeproof.css`; no other rule contains a colour literal (`tests/unit/report_html/test_visual_system.py`, `tests/e2e/web_core/test_static_checks.py`). `scripts/check_contrast.py` resolves the tokens and checks every declared text, focus and control pair against WCAG 2.1 AA.

**Colour tokens.**

| Token | Value | Use |
|---|---|---|
| `--ink` | `#15171c` | graphite: text, rules, table head rule (17.93:1 on white) |
| `--slate` | `#5a6070` | secondary text, neutral chips, control borders (6.28:1) |
| `--slate-strong` | `#3d4350` | info chips (9.92:1) |
| `--hairline` | `#dfe2e7` | 1 px row lines; never text |
| `--surface` / `--surface-strong` | `#f6f7f9` / `#f1f3f6` | wells and `pre` / row hover, dropzone |
| `--paper` | `#ffffff` | page |
| `--bar`, `--bar-text`, `--bar-muted`, `--bar-accent` | `#15171c`, `#ffffff`, `#a9afb9`, `#5c8dff` | app bar, its text (17.93:1, 8.13:1) and its current-page rule and focus ring (5.73:1) |
| `--accent`, `--accent-hover`, `--accent-tint` | `#0057ff`, `#0044cc`, `#e8efff` | links, the primary action (white text 5.52:1), focus ring, current tab, drag-over. Never a state. |
| `--error`, `--error-tint`, `--error-wash` | `#c8102e`, `#fdecee`, `#fef6f7` | error, `LIKELY_FABRICATED`, `ID_POINTS_ELSEWHERE`, retracted: the only solid chip (white text 5.88:1); error notices get the tint; likely fabricated table rows get the paler wash. Red as a field (board row, row ground) is kept for likely fabricated references |
| `--warning`, `--warning-band`, `--warning-line`, `--warning-tint` | `#8a5300`, `#f2b200`, `#d99a00`, `#fdf3dc` | warning and `METADATA_MISMATCH`, `HYBRID_SUSPECTED`, `AMBIGUOUS`, `IDENTIFIER_CONFLICT`: tinted chip with amber-brown text (5.74:1); the amber itself only as a thin band, never text |
| `--info` | `#3d4350` | info: slate outline, never blue |
| `--verified`, `--verified-tint`, `--verified-fill` | `#0f7b4f`, `#e8f5ee`, `#8fceb0` | verified (green outline); verified with corrections (tinted green outline); the board strip |
| `--neutral` | `#5a6070` | `UNVERIFIED`, `UNRESOLVED`, `NOT_CHECKED`: grey outline, not a problem state |
| `--del-text`/`--del-tint`, `--ins-text`/`--ins-tint` | `#a50e26`/`#fdecee`, `#0b6540`/`#e8f5ee` | diffs (6.84:1, 6.35:1) |

Every text token reaches 4.5:1 on white, both surfaces and every tint. Colour is never the only cue: each chip contains its state's words, and the states also differ in form (solid, tint, outline, band).

**State chips** (`_macros/ui.html.j2`: `badge`/`chip`, `verdict`, `severity`). `tone-error` is solid crimson with white text; `tone-warning` an amber tint with an amber line; `tone-verified` a green outline; `tone-corrected` and the `VERIFIED_WITH_CORRECTIONS` verdict a tinted green outline; `tone-info` a slate outline; `tone-neutral` a grey outline. Notices and form errors are a 4 px band in the tone's colour with graphite text.

**Type tokens.** Archivo (variable weight and width) for text, JetBrains Mono for keys, identifiers, rule ids, file:line, hashes, BibTeX and diffs; both SIL OFL 1.1, served from `web/static/fonts/` (provenance and SHA-256 in `FONTS.md` there, checked by `tests/e2e/web_a11y/test_fonts.py`) with `font-display: swap` and system fallbacks (`system-ui`, `ui-monospace`). No font comes from another site. Sizes: `--text-xs` 12 px (chips, table heads), `--text-sm` 13 px (help, mono), `--text-base` 14 px (body, cells), `--text-md` 16 px, `--text-lg` 20 px (h2), `--text-xl` 26 px (h1), `--text-2xl` 24 px (overview headline, weight 600), `--text-figure` 32 px and `--text-figure-key` 36 px (board figures, weight 600); headings 700, nothing heavier. Width: `--stretch-text` 100 %, `--stretch-heading` 104 %, `--stretch-display` 110 % (wordmark, headline, figures); nothing wider, so headings read as a tool, not a poster. Figures are tabular. No uppercase labels, no letter-spaced captions.

**Static report fonts.** The report embeds `citeproof.css` only and keeps `font-src 'none'` in its CSP, so it uses the system fallbacks of the same stacks. Embedding the fonts as base64 would add about 290 KB to every report (several times the size of a typical report), would need `url()` in the embedded stylesheet (which `render_html` refuses) and a `font-src data:` exception; the system stacks keep the file small, self-contained and byte-stable, with the same layout, colours and tokens.

**Static report summary and print.** The report's Summary is the run overview in one file: the numbers board (`ui.numbers_board`), the sentence, one primary action and the two findings tables, followed by a "Verdicts and issues" section (run facts, verdicts, issues by category, baseline, verdict legend). `report.html_report` computes them from the report view (`board_rows`, `headline`, `primary_action`, `fold_findings`; `ReportView.board`, `.headline`, `.primary`, `.fold`), with the same functions the web overview calls, so the board and the sentence partition the publications. Links stay inside the file: error and warning rows lead to their findings row (`#finding-<code>`), corrected references to `#corrections` when the run proposed corrections, everything else to `#references`; a retracted work or a missing cited key to its findings row, and other issues of error severity to `#issues`. Findings and verdicts with nothing found are folded into one grey "None:" row per table. Print rules live in `web/templates/report/print.css.j2`; `render_html` appends them to `citeproof.css` in the one `<style>` element, so the CSP hash covers them. On paper the bar has no fill, text is graphite on white, the contents list and the primary action are hidden, filled fields (the error board row and the solid error chip) become outlines with dark text because browsers drop backgrounds, every top-level section starts a new page, and table rows, panels and board rows are never split.

**Website and browser edition.** Both use the same tokens: `docs/site/assets/site.css` and `site/browser/browser.css` contain no colour literal and are checked with `citeproof.css` by `scripts/check_contrast.py` (`tests/integration/site_build/test_site_style.py`). The website serves the packaged fonts itself (`assets/fonts.css`, `fonts/` with the OFL texts and `FONTS.md`; CSP `font-src 'self'`); the browser edition bundle copies them to `css/fonts.css` and `fonts/`. The page for a missing address inlines its stylesheets (allowed by hash) without `fonts.css`, so it uses the system stacks. On the landing page the hero holds the one blue primary action; the browser-edition link in the bar is a white outline. The link-preview picture is drawn from its SVG source by headless Chrome or Chromium with the packaged fonts (`build_site.py --social-image`).

**Shape and rhythm.** `--rule-strong` 4 px graphite rule above every section; `--rule` 2 px under table heads and above fieldsets and filter bars; 1 px hairlines between rows; `--band` 4 px amber band on warning rows of the numbers board; `--radius` 2 px (never above 4 px); no gradients, no shadows, no glassmorphism, no purple or violet, no decorative shapes, no emoji, no icons that imply "AI" or magic, and no "AI" wording anywhere.

**Layout.** A graphite app bar with the CiteProof wordmark set in type (no logo image) and the main navigation; the current page is underlined in `--bar-accent`. The run sections are a tab row under the bar (current tab: 4 px accent rule and bold), which scrolls sideways on a phone; the report keeps a contents list beside the page. The run overview opens with the sentence that says the run in words, the counts line and the one primary action, beside the numbers board (`ui.numbers_board`: one row per state with references, most serious first, figures that add up to the total, each linking to the filtered list; the likely fabricated row a red band with the figure and label in red on the page's white, the other error row (an identifier that points elsewhere) and warnings a thin amber band with graphite text; no row is a tinted or solid colour field; the row's link carries `data-code`, the verdict code), with the findings tables under them. The sentence comes first in the source, so reading and keyboard order follow it on every screen; on a wide screen the grid places the board in the left column (no CSS `order`). The sentence's key clause is the `h2` of the summary; the rest of it is a paragraph. One primary action per page (`ui.primary_action`), chosen by the worst finding present. Findings with a count of 0 fold into one grey "None:" line (`ui.none_line`). The board rows, the sentence and the action have one implementation, in `report.html_report` (pure, from the report view): `board_rows`, `headline`, `primary_action`, `fold_findings`. `web/overview.py` only calls them with the links of the web pages (References filtered by verdict, Issues filtered by severity or rule), so the web overview and the static report always say the same about a run. The board has one row per verdict that publications have plus "Not verified", so the figures partition the publications; the sentence is built from fixed templates over the same groups (fabricated, identifier elsewhere, closer look, correctable, verified, not confirmed in the reachable registries, undecided, no answer, not verified), and these figures (`Headline.parts`) add up to the total. The error findings that are not verdicts are named in the key clause too and counted apart (`Headline.alerts`): retracted or withdrawn works ("1 cited work has been retracted or withdrawn.") and cited keys missing from the bibliography; with no other lead, issues of error severity lead ("1 issue of error severity needs attention."). The calm, green sentence is used only when the run has none of these. The action is the first of: an error verdict, a retracted work (web: Issues filtered by `CP-STAT-001`; report: its findings row), cited keys missing from the bibliography (`CP-COV-001`), a closer-look verdict, other issues of error severity ("Review 1 issue of error severity"), corrections waiting. Both surfaces show the same order: sentence, counts line, action, then the findings tables at the same spacing. On a phone the order is sentence, board, findings tables.

- **Tables.** Dense (`--row-height` 32 px), right-aligned tabular numerals, sticky headers, `<th scope>`, aligned columns; zero counts in slate.
- **Accessibility.** Skip link, landmarks, `<table>` semantics with `scope`, a visible 2 px accent focus ring with 2 px offset (`--bar-accent` on the bar; inset by 2 px on the links of the sideways-scrolling tab rows, the run sections and the phone bar, whose scroll box would clip an outer ring), `.table-wrap` positioned so visually hidden text in a cell cannot widen the page (reflow at 320 px), every action reachable by keyboard, `aria-live` for run progress, `prefers-reduced-motion` respected and no motion at all by default, every page usable without JavaScript.
- **Shared assets.** The same CSS and templates produce the static HTML report (`report.html_report`), which embeds its CSS, loads nothing and needs no JS to read.
- **Footer.** `base.html.j2` ends every footer (web pages and static report) with the closing line of `citeproof/branding.py`, the one source of it for every surface: "Made with ♥ for researchers around the world by Palash Roy at the Software Research Lab and the Interactive Software Engineering Lab" (`TAGLINE_TEXT`). On the HTML surfaces (`tagline_html()`, a template global of the web app, the report and the documentation site) the three names are plain links with `rel="noopener"` (`TAGLINE_LINKS`: https://palashroy.me/, https://srlab.usask.ca/, https://ise.usask.ca/), in the line's own small slate type, underlined; the heart is U+2665 U+FE0E so it is a text glyph, `aria-hidden`, followed by a visually hidden "love" for screen readers. The documentation site, its humans.txt and the browser edition carry the same line; the command line prints `TAGLINE_TERMINAL` (with `<3` for the heart, `TAGLINE_ASCII`, where the terminal cannot print it). `tests/integration/test_surface_parity.py` fails when a surface differs. The static report links out only to these three pages (links, never loaded). The line is presentation only and never part of a hashed field or of the JSON, CSV or SARIF exports.

---

## 20. CLI command map

The executable is `citeproof`, built with typer. `citeproof --version` (and `citeproof version`) print the version followed by the same closing line as the web footer (`citeproof.branding`), which also ends the root `--help` and the summary of `check`; when the terminal encoding cannot encode U+2665 (for example cp1252) the heart is printed as `<3`. `cli/app.py` holds the root app; each command lives in its own module (`cli/<command>.py`) and registers a sub-app, so each command is self-contained. **1.0 scope:** `check`, `verify`, `extract`, `fix`, `dedupe`, `migrate-keys`, `render`, `replay`, `snapshot`, `baseline`, `suppress`, `rules list|show|validate|schema`, `data fetch`, `cache`, `config`, `engines`, `serve`, `version`. Global options:

- `--config PATH`
- `--set k=v` (repeatable)
- `--offline`, `--replay SNAPSHOT`, `--strict`
- `--as-of YYYY-MM-DD` (reference date; default today's UTC date; must match the snapshot in replay)
- `--dry-run` (no project files and no project state are written; the user cache, evidence store and snapshot are still written so the run is replayable)
- `--no-store` (additionally no cache, evidence or snapshot writes; incompatible with `--self-check`)
- `--project-root DIR`
- `--out DIR`
- `--format json,csv,sarif,html,bib,diff` (comma list)
- `--quiet`, `--no-color`

| Command | Purpose | Notable options |
|---|---|---|
| `check INPUTS…` | Full pipeline: verify, duplicates, consistency, style, rules, corrections, stats, reports | `--fail-on SEVERITY`, `--fail-on-unchecked`, `--baseline FILE`, `--write-baseline FILE`, `--self-check`, `--style S` |
| `verify INPUTS…` | Identity resolution and verdicts only | `--providers crossref,openalex` (enabled providers only) |
| `extract PDF\|BBL…` | Extracted BibTeX with uncertainty annotations | `--min-confidence` |
| `fix BIB [TEX…]` | Write corrected and review-required `.bib` plus a unified diff, from approved or autofix diffs | `--approve-autofix`, `--accept-safe` (also writes the safe fixes, VERIFICATION_PROTOCOL.md 14.7; independent of `--approve-autofix`), `--dry-run` (default prints the diff) |
| `dedupe BIB…` | Duplicate groups, canonical entries, migration map | `--merge probable`, `--ids-alias` |
| `migrate-keys --map MAP TEX…` | Byte-preserving `\cite` key rewrite | `--write` (default dry-run diff) |
| `stats INPUTS…` | Metric values (both populations); also part of `check` | `--metric KEY` |
| `render BIB --style S` | Sandboxed `.bst` or CSL rendering, optional comparison | `--compare PDF\|BBL`, `--require-engine` |
| `baseline create\|show\|compare` | Manage baselines | |
| `suppress add\|list\|remove` | External suppressions | `--justification` (required) |
| `snapshot export\|import\|list\|show` | Bundles | |
| `replay SNAPSHOT INPUTS…` | Analysis purely from a snapshot | `--strict` |
| `rules list\|show\|validate\|schema` | Rule catalogue; validate YAML (`file:line:col`); JSON Schema | |
| `metrics list\|show` | Metric definitions (also part of the JSON and HTML reports) | |
| `data fetch retraction-watch\|ltwa` | Explicit downloads into the user cache | |
| `cache stats\|prune\|clear` | Cache maintenance | |
| `config show\|validate\|hash` | Effective config (secrets masked) | |
| `engines` | Engine availability and versions | |
| `serve` | Web UI and REST API on 127.0.0.1 | `--host`, `--port`, `--token`, `--users`, `--private-sessions`, `--session-hours`, `--allowed-host`, `--shared-project`, `--secure-cookies` |
| `users add\|list\|remove` | Accounts of a shared server (users file with salted hashes; `add` prints the access code once) | `--users FILE`, `--admin` |
| `serve-cleanup` | Remove private-session folders unused for N days or hours | `--older-than`, `--older-than-hours`, `--workspace`, `--dry-run` |
| `version` | Version (implemented) | |

Exit codes are listed in section 16. For CI, run from the repository root (a folder with `.git`, `citeproof.toml` or `.citeproof` is the project folder, so SARIF paths are relative to it) and use `citeproof check refs.bib main.tex --format sarif --fail-on error --fail-on-unchecked --baseline .citeproof/baseline.json`. The command exits 1 on new errors, on any regression, when a bibliography entry could not be read, and (with `--fail-on-unchecked`) when a reference could not be checked against the registries; `--write-baseline` accepts the run's findings and exits 0.

---

## 21. Storage (SQLite) design

There are two databases. Both use WAL mode, `foreign_keys=ON`, a busy timeout, and `PRAGMA user_version` for migrations (`adapters/storage/sqlite.py`).

**Concurrency.** 1.0 runs providers sequentially, so each process has a single writer: one connection per database, owned by the pipeline thread, writes in `BEGIN IMMEDIATE` transactions. Store classes take a connection factory, so a later multi-threaded design (connection per thread, WAL, `BEGIN IMMEDIATE` + `busy_timeout`) does not change their interface. The web server serializes run execution through a single run worker.

**Shared servers.** With accounts or private sessions, each person's projects live in `<workspace>/.users/<account id>/projects/` or `<workspace>/.sessions/<session hash>/projects/`, and each person has their own user store (`user.sqlite` next to it), so evidence, snapshots and cached answers are never shared between people. Datasets downloaded with `citeproof data fetch` are in the operator's user store; runs of a person read them through a read-only connection (`RunEnvironment.dataset_store`, `adapters.storage.dataset_index.open_dataset_reader`) and record the lookups into their own store and snapshot, so a person's check reports Retraction Watch like the operator's own run does. The users file is TOML written atomically with owner-only permissions.

**User store** (`$XDG_CACHE_HOME/citeproof/store.sqlite`), shared across projects:

| Table | Columns (key first) |
|---|---|
| `blobs` | `sha256` PK, `size`, `media_type`, `zdata` (zlib) |
| `exchanges` | `exchange_id` PK, `request_fingerprint`, `provider`, `json` (canonical, allow-listed headers), `blob_sha256` FK nullable |
| `evidence` | `evidence_id` PK, `provider`, `kind`, `exchange_id` FK nullable, `json` (canonical), `first_seen` |
| `http_cache` | `fingerprint` PK, `provider`, `exchange_id` FK, `category` (`metadata`, `retraction`, `negative`), `stored_at`, `expires_at`, `parent_exchange_id` (per-id slices of batch answers) |
| `dataset_lookups` | `lookup_id` PK, `fingerprint`, `json`, `rows_blob_sha256` FK |
| `render_runs` | `run_id` PK, `fingerprint`, `json`, outputs as blob FKs |
| `snapshots` | `snapshot_id` PK, `as_of_date`, `created_at`, `manifest_json`, `pinned` |
| `snapshot_entries` | (`snapshot_id`, `kind`, `fingerprint`) PK, `record_id` (exchange, lookup or run id) |
| `datasets` | `name` PK, `version` (etag or sha), `fetched_at`, `path`; plus a Retraction Watch index `rw_index` (`doi`, `pmid`, `record_id`, `row_json`) |
| `provider_daily_requests` | (`provider`, `day`) PK, `requests` (`RateLimitPolicy.daily_request_budget`, migration 2) |
| `provider_budget_spent` | (`provider`, `scope`, `day`) PK: a provider budget seen spent on that UTC day (migration 3), so a later run of the day does not send the requests the registry would refuse |

**Project store** (`<project>/.citeproof/project.sqlite`):

| Table | Columns |
|---|---|
| `projects` | `project_id` PK, `name`, `root` |
| `inputs` | `artifact_id` PK, `path`, `format`, `role`, `size`, `added_at` |
| `runs` | `run_id` PK (autoincrement; not part of results), `command`, `mode`, `config_hash`, `rules_hash`, `state_json`, `snapshot_id`, `as_of_date`, `result_hash`, `manifest_json`, `report_blob_sha256`, `started_at`, `finished_at` |
| `approvals` | `correction_id` PK (content identity: H(sorted diff identities), section 5.1), `logical_key`, `diffs_json`, `state`, `note`, `decided_by`, `decided_at`, `evidence_id` (USER evidence). Approvals are matched by `correction_id`; approvals that match no current correction are reported as `CP-ENG` orphan diagnostics. |
| `suppressions` | `id` PK, `rule_id`, `identity`, `value`, `justification` NOT NULL, `status`, `author`, `created`, `expires` |
| `baselines` | `baseline_id` PK, `run_id`, `json` (canonical baseline file) |
| `rule_config` | `rule_id` PK, `severity`, `disabled` |

The suppression and baseline files (`.citeproof/suppressions.yaml`, `.citeproof/baseline.json`) are the version-controllable source of truth for CI. The project store mirrors them for the UI.

---

## 22. Rule engine, SARIF, suppressions and baselines

- **Schema.** `model/rules.py` defines these fields:
  - `id` (`CP-<AREA>-NNN`, plugin prefixes allowed)
  - `name` (kebab-case), `description`, `category`, `severity` (`off`, `info`, `warning`, `error`)
  - `scope` (`entry`, `citation`, `group`, `document`)
  - `field`
  - `message` (`${name}` template)
  - `preconditions`, `conditions`
  - `required_evidence`, `correction_policy`
  - `applicable_formats`, `applicable_styles`
  - `version` (semver string), `deprecated`, `tags` (≤ 10), `help_uri`, `precision`

  The evaluation context (which `entry.*`, `evidence.<provider|best>.*`, `ctx.*`, `group.*`, `citation.*` and `document.*` paths exist, with their types) is the typed model in `model/rules_context.py`; `RULE_SPECIFICATION.md` describes it in prose and lists the rule id catalogue. `Rule.descriptor()` gives the `RuleDescriptor` subset carried in `Report.rules`.

  The condition operators are `exists`, `equals`, `matches` (RE2), `in_list`, `similarity` (`indel_ratio`, `levenshtein_ratio`, `token_jaccard`), `compare` (numeric), `check` (a registry call with params), `all`, `any` and `not`. Each node has exactly one operator, selected by a callable discriminator.
- **Area prefixes by category:**

  | Prefix | Category |
  |---|---|
  | `CP-SYN` | syntax |
  | `CP-INT` | integrity |
  | `CP-META` | metadata |
  | `CP-DUP` | duplicates |
  | `CP-CONS` | consistency |
  | `CP-STYLE` | style |
  | `CP-STAT` | status |
  | `CP-COV` | coverage |
  | `CP-EXT` | extraction |
  | `CP-ENG` | engine (for example `CP-ENG-001` unjustified suppression, `CP-ENG-002` unused directive) |

- **Semantics.**
  - A precondition that is not `True` means *not applicable*.
  - `required_evidence {source, fields, min_sources}` is satisfied iff the named provider (or, for `any`, at least `min_sources` distinct source lineages) has outcome FOUND for this entry with every listed `ProviderFacts` field non-null. Otherwise the rule is *not evaluable* for that entry; an UNAVAILABLE provider therefore never produces a finding.
  - A check returns a `CheckOutcome{value, expected, message_args, findings}`; several `SubFinding`s (each with its own `discriminator`) produce several issues for one subject.
  - A condition that is `True` produces an issue.
  - Evaluation uses Kleene logic without short-circuiting, and every step goes into the trace.

  The applicable, not-applicable and not-evaluable counts feed the metrics.
- **Loader.** The loader checks the following:
  - YAML is 1.2 and duplicate keys are rejected.
  - Errors are reported as `file:line:col: loc: message`.
  - Rule ids are unique.
  - Every `check` name exists in the registry, and its params validate against that check's model.
  - Every RE2 pattern compiles.
  - Every ref **path** (not only its root) is legal for the rule's scope (`model.rules_context.is_legal_ref`), so a typo is a load error rather than a rule that silently evaluates to unknown. `rules schema` emits the path catalogue (`ref_catalogue`).
  - `required_evidence.fields` are `ProviderFacts` attributes; `correction_policy` with `mode: autofix` on an identity field must declare `basis: identifier_lookup`.
- **SARIF 2.1.0** (`report/sarif.py`). The log contains:
  - rules as `reportingDescriptor`s (`id`, `name`, `shortDescription`, `defaultConfiguration.level` via `SARIF_LEVEL`, `properties.tags` = category + tags)
  - logical locations: an entry is `object`, a field is `property` with `parentIndex`
  - physical locations with `columnKind: unicodeCodePoints`; for PDFs, the artifact plus the page, page label and bboxes in `physicalLocation.properties` (a PDF is a binary artifact without byte positions for its text, and SARIF 3.30.1 forbids text regions in binary artifacts, so a PDF location has no `region`)
  - `partialFingerprints`
  - `suppressions` and `baselineState` on **all results or none**
  - `run.properties` with the config hash, rules hash, snapshot id and versions

  Validation runs against the vendored official schema with `jsonschema`, plus `sarif_validate` for the rules the schema cannot express.
- **Fingerprints.**

  ```text
  identity = H("v1", rule_id, logical_key | "<document>", field | "<entry>", discriminator)
  value    = H("v1", identity, H(NFC + whitespace-collapsed original | "<absent>"))
  ```

  Both are truncated to 32 hex characters and contain no line numbers, record ordinals or printed labels. `logical_key` is defined in section 5.1 (`key:<casefold>[#n]`, `pdf:<content hash>`, `label:` fallback only for unknown titles). `discriminator` is supplied by the rule: `""` for one finding per (rule, record, field); for several findings it is a content value (the offending token, the author's normalized name, the cited key), or for repeated occurrences the ordinal **among same-key occurrences for the same rule** (never a document-wide position). Adding a `\cite` elsewhere, inserting or reordering entries, or renumbering a PDF bibliography leaves identities unchanged (`tests/test_review_contracts.py`). Implementation: `core.rules.fingerprints`.
- **Suppressions.** Inline directives take the form `citeproof-disable-next-entry RULE[,RULE] -- justification` (`% …` in `.tex` and `.bbl`); the `.bib` reader records them in `BibFile.directives`. External suppressions live in a file with a mandatory justification, plus status, author and expiry (`IsoDate`). Expiry is evaluated against the run's `as_of_date` only (`SuppressionRecord.active_on`), never the wall clock. Missing justifications and unused directives are themselves findings. The effective suppression set, the baseline and the approvals are hashed into `RunManifest.state`.
- **Baselines and regression.** A baseline entry is `unchanged` when the value fingerprint matches, `updated` when only the identity matches, and `new` otherwise. Unmatched baseline items become `absent` results. The gate fails on a new `error`, or on an `updated` result with a higher severity.
- **Dry-run** evaluates everything and writes no project files and no project state (section 20); `--no-store` also skips the user store.
- **Severity thresholds** set the exit code (`ci.fail_on`).

---

## 23. Duplicates, consistency and statistics

**Duplicates** (`core/duplicates`, docs/research/11):

1. Blocking on DOI, arXiv base id, title prefix tokens, and first-author family + year.
2. Pair classification, first match wins:
   1. same normalized DOI, or same arXiv id with the same version kind → `confirmed`
   2. registry relations: preprint (`related:preprint_of`), `update-to` (`related:erratum` or retraction notice), conference→journal with a strictly later year (`related:extended_version`)
   3. cannot-links: conflicting DOIs, conflicting arXiv ids, disjoint identifier sets (`id.disjoint`: both records carry identifiers and share none, unless a third record holds an identifier of each or a registry states they are identical), year gap > 1 → `unrelated`, plus an `identifier-conflict` diagnostic when the Fellegi–Sunter score is at or above `upper`
   4. Fellegi–Sunter with fixed milli-bit weights at or above `upper` → `probable`
3. Greedy constrained union-find over edges sorted by (class rank, weight desc, a, b). **At every merge, the cannot-link predicates (identifier conflicts, disjoint identifiers, year gap) are evaluated for every cross-cluster member pair, independently of blocking**, so A (DOI x) and C (DOI y) in different blocks are never joined through B (no DOI). A refused merge is logged in `refused_merges`. Each group attests `cannot_link_checked_all_pairs = True`, and its validator rejects any cannot-link pair inside it.
4. Canonical selection uses this lexicographic order:
   1. most-cited key
   2. verified DOI
   3. published version
   4. completeness
   5. file order
   6. key
5. Consolidation follows the policy table in docs/research/11 §5.2. Custom fields are never dropped.
6. Migration map: chains are flattened and cycles are an error. Keys are compared case-insensitively for bibtex and exactly for biber (`KeyComparison`, from the detected backend). `.bib`-internal references (`crossref`, `xref`, `xdata`, `related`, `ids`, `set`) are rewritten. Identical citation keys (the same key twice) are not migrations: they produce `KeyRename` proposals (`key` → `key_2`) addressed by record id.
6a. Related publications (preprint → conference → journal extension, erratum, retraction notice) are pairwise `RelatedLink`s between records or groups, never groups themselves, so chains and "duplicate group related to another group" are representable.
7. LaTeX migration is parser-based and byte-preserving, with an invariant proof that every unedited byte is unchanged.
8. Entries are never deleted automatically. Removed duplicates are optionally kept as `@comment` or as biblatex `ids` aliases.

**Consistency** (`core/consistency`):

- cited-but-missing and uncited entries, with page numbers for PDFs
- inconsistent venue abbreviations and author formatting
- title capitalization
- ordering violations
- explicit author-year attribution mismatches

These are facts for `citation`- and `document`-scope rules. There is no semantic claim checking.

**Statistics** (`core/stats`, `data/metrics/*.yaml`):

The formal metric catalogue is `docs/STATISTICS.md`; the YAML definitions must agree with it.


- Every metric is a `MetricDefinition` with a definition, numerator, denominator, applicability and missing-data policy.
- Metrics are computed for `original_entries` and `unique_publications`. For the latter, confirmed and probable groups are collapsed; related links are not.
- A metric with denominator 0 has value `null`.
- Unknown evaluations are counted in `excluded_unknown`.
- There are no weighted or composite scores.
- Initial metrics:
  - `bibliography_size`
  - `unique_publications`
  - `duplicate_groups`
  - `duplicate_rate`
  - `year_distribution`
  - `type_distribution`
  - `venue_distribution`
  - `publisher_distribution`
  - `author_distribution`
  - `citation_frequency`
  - `self_citation_ratio` (author overlap with `Document.manuscript_authors`; not applicable when that list is empty)
  - `doi_coverage`
  - `field_completeness` (per required field)
  - `verdict_distribution`
  - `retraction_status_distribution`
  - `style_violation_count` (per rule)
  - added by `docs/STATISTICS.md`: `related_link_count`, `citation_occurrence_count`, `cited_entry_ratio`, `entry_completeness`, `verified_ratio`, `provider_outcome_distribution`, `style_violation_rate`

---

## 24. Testing strategy

Contract tests already present:

- `tests/test_contracts.py`: model invariants, canonical JSON round-trip and sorted keys, VOLATILE exclusion, PYTHONHASHSEED independence, tri-state rules, privacy shape, transport fingerprinting, config hash, rule YAML validation and rejection, JSON Schema export.
- `tests/test_architecture.py`: layering (with relative imports resolved), intra-core order, acyclicity, purity (I/O modules, `id`/`hash`, path attributes, set iteration), forbidden dependencies (imports, declared, installed, `uv.lock`), lock/pin/environment agreement, ruff `TID252`, docstrings, and an import of every module via `pkgutil` (nothing skipped).
- `tests/test_review_contracts.py`: one regression test per decision-log entry (section 27), including record/replay round trips through `FixtureTransport` with a timeout fixture and a 503-then-200 fixture that assert identical outcomes.

Further tests per area:

- **Unit:** normalizers, comparators, grammars, FSMs, the evaluator, fingerprints, clustering. Property tests with hypothesis for normalizers and the canonical JSON.
- **Provider conformance:** a shared parametrized suite run against each provider's recorded fixtures (found, not_found, 429, 5xx, timeout, anti-bot, drift). This asserts the tri-state mapping and that evidence is complete.
- **Integration:** sandboxed bibtex (`@pytest.mark.tex`, `sandbox`), with security cases including absolute `\bibdata`, a looping `.bst` and an oversized output; pandoc; citeproc-py gap suppression.
- **Regression:** golden reports for fixture projects, plus replay equality.
- **End-to-end:** CLI on fixture projects; API via TestClient; UI pages render with no JS.
- **Determinism:** two-process golden tests; three `PYTHONHASHSEED` values; replay self-check.
- **Benchmark** (EVALUATION.md): genuine, synthetic fabricated, corrupted, DOI-mismatch, hybrid, duplicate and no-DOI references. Reported metrics: precision and recall, **false-accusation rate**, extraction accuracy against hyperref oracles, request counts, timings, and ablations over matchers, rule sets and provider subsets, all from snapshots.

---

## 25. Architecture decision records

### ADR-001: No AI or ML anywhere at runtime

- **Decision.** Excluded: GROBID (CRF/DL), CERMINE, AnyStyle, PyMuPDF/pymupdf4llm (AGPL, plus an ML layout model), embeddings, NLI, LLMs and learned linkage. The research "claims" extra is dropped.
- **Why.** It is a founding design decision of the project (OD-1). It also gives explainability and reproducibility.
- **Rejected alternatives.** GROBID as the default PDF path (docs/research/05 and 00 recommended it); NLI claim checks; dedupe libraries with active learning.
- **Consequence.** PDF extraction accuracy depends on our layout and grammars (section 13), so uncertainty must be explicit.

### ADR-002: PDF stack is pdfplumber chars + pypdfium2, with layout analysis disabled

- **Decision.** Use pdfplumber `chars` and annotations (MIT) and pypdfium2 named destinations and page labels (BSD/Apache). Use our own XY-cut and gutter layout. pdfminer `LAParams` is never used.
- **Why.** `boxes_flow` breaks ties by `id()`, so the output is non-deterministic (measured in docs/research/08).
- **Rejected alternatives.** pdfminer layout; poppler as a dependency (GPL, kept optional as a subprocess); refextract (GPL, fails on author-year styles).

### ADR-003: Official `.bst` styles through a real bibtex run in bubblewrap

- **Decision.** Write the `.aux` ourselves, escape non-ASCII to LaTeX, and run bibtex under `bwrap --unshare-all` with prlimit and a wall timeout. Report `unavailable` when TeX is missing. Revised for distribution on every platform (design decision of 2026-12-12): where no OS sandbox exists (Linux without bwrap, Windows), official styles run with resource limits only and the sandbox level is recorded; a user `.bst` then needs `--allow-unsandboxed-styles` (section 12).
- **Rejected alternatives.**
  - pybtex's Python `.bst` interpreter as a renderer. It is not the official engine and its fidelity is unproven. pybtex is kept for parsing only.
  - Relying on `openin_any`. It does not protect reads (docs/research/09).
  - Docker. It is heavy and not always present.

### ADR-004: CSL engines are pandoc (preferred) and citeproc-py (fallback)

- **Decision.** pandoc `--sandbox --citeproc` as an optional GPL binary via subprocess (`citeproof[pandoc]`). citeproc-py as the pure-Python fallback, with documented known-gap suppression. The engine name and version go into the evidence.
- **Rejected alternatives.**
  - citeproc-py as the only engine: 0/3 exact in four styles.
  - citeproc-js: no Node runtime is available.
  - hayagriva: needs cargo.

### ADR-005: Custom whitelisted condition AST with Kleene logic

- **Rejected alternatives.**
  - Python `eval`.
  - JSONLogic: JS coercions; the `method` operator reaches Python attributes.
  - CEL: about 60× slower and has no explicit missing-data semantics.
- **Consequence.** Rules are data. The escape hatch is a registry of named, versioned check functions.

### ADR-006: Hand-rolled SQLite cache and content-addressed evidence store

- **Decision.** Build our own cache and evidence store on SQLite.
- **Rejected alternatives.** hishel and requests-cache. Their cache keys and storage are not our request fingerprints. They cannot express "never cache UNAVAILABLE", per-category TTLs, or the shared blob store with snapshots. Using them would add a second source of truth.

### ADR-007: Synchronous httpx; providers run sequentially in 1.0 (revised)

- **Decision.** Synchronous httpx. In 1.0 providers run **sequentially**, one transport stack each. A thread per provider is planned for later, behind the same interfaces.
- **Why.** Per-host limits force serial calls per provider (concurrency 1 for Crossref public, arXiv and DBLP), so cross-provider parallelism saves little for bibliographies of typical size. Sequential execution removes a class of nondeterminism (budget hits depending on thread timing) and gives SQLite a single writer without extra machinery. A synchronous design keeps providers simple to test with `FixtureTransport`.
- **Rejected alternatives.** asyncio + aiolimiter: more complex, with no throughput gain under these limits. aiolimiter is dropped from the dependencies. One thread per provider in 1.0: needs a storage actor or connection-per-thread discipline for no measured benefit (review finding, section 27).

### ADR-008: Tri-state provider outcomes and DOI registration agency check

- **Decision.** Outcomes are `found`, `not_found` or `unavailable`. 429, 5xx, timeouts and anti-bot pages are never `not_found`. doi.org/ra is consulted before any claim that a DOI does not exist.
- **Rejected alternative.** A boolean found/not-found model. It turns outages into false accusations.

### ADR-009: Graded verdicts with independent strong signals

- **Decision.** Use the verdict table in section 5.7. `LIKELY_FABRICATED` requires strong signals from at least 2 distinct groups of the fixed `SIGNAL_CATALOGUE` (at least one not `search`), at least 2 distinct relevant reachable search registries, a loaded relevance table, and no MATCH/POSSIBLE candidate. The validator enforces this independently of the policy code.
- **Rejected alternatives.** A binary real/fake classification. Weighted "suspicion scores", which are forbidden and opaque. The prior art flags about 50% of genuine references (docs/research/01).

### ADR-010: Duplicates use identifier rules, then fixed-weight Fellegi–Sunter, then constrained clustering

- **Decision.** Weights are configured integers. Clustering is greedy, with cannot-links. Related publications are never merged.
- **Rejected alternatives.** Plain transitive closure, which merges conflicting DOIs. `token_set_ratio`, which treats "X" and "X: Erratum" as identical. EM-estimated weights, which count as learning.

### ADR-011: Content-addressed snapshots and deterministic ZIP bundles

- **Rejected alternatives.**
  - Using the HTTP cache as the replay source: it is mutable and subject to TTLs.
  - tar: metadata such as mtime and uid needs extra normalization, and zip is simpler to verify member by member.

### ADR-012: Server-rendered UI with Jinja2 and vanilla JS, no Node build

- **Why.** Node is not installed. The UI should work without JS, be auditable, and reuse the same templates for the static HTML report.
- **Rejected alternatives.** React/Vue SPAs; htmx (an extra dependency that buys little here).

### ADR-013: pydantic v2 frozen models with canonical JSON as the single contract

- **Decision.** Integer milli-bits, centipoints, 6-decimal scores, VOLATILE markers, sorted tuples. JSON Schemas are exported from the same models.
- **Rejected alternatives.** dataclasses plus a hand-written schema (two sources of truth); attrs or msgspec (no validation errors with locations).

### ADR-014: Native JSON as the internal model, SARIF 2.1.0 as an export with a second validator

- **Why.** The JSON Schema cannot check the all-or-none rules for `suppressions` and `baselineState`, `ruleIndex` consistency, or `columnKind`.

### ADR-015: Pin output-affecting dependencies exactly; use ranges for infrastructure

- **Output-affecting** (exact pins): bibtexparser, pybtex, pylatexenc 2.11 (forced by bibtexparser), anyascii, rapidfuzz, citeproc-py, pdfplumber, pdfminer.six, pypdfium2, google-re2, lxml.
- **Infrastructure** (compatible ranges): pydantic, ruamel.yaml, httpx `<0.30`, tenacity, typer, jinja2, jsonschema.
- **Lock.** `uv.lock` pins the full resolved closure (transitive packages such as pydantic-core, latexcodec, charset-normalizer, cryptography, rnc2rng). `tests/test_architecture.py::test_lockfile_agrees_with_exact_pins_and_environment` checks that the lock, the `==` pins and the installed environment agree.
- **Recording.** Installed versions of the output-affecting closure are recorded in `SoftwareVersions.packages`.
- **Rejected alternative.** Floating ranges for everything, which breaks C3.

### ADR-016: google-re2 for all rule-supplied regular expressions

- **Why.** Linear time and no backreferences. Patterns are compiled at load time with logging disabled.
- **Rejected alternative.** The stdlib `re`, which is vulnerable to ReDoS (3.15 s vs 0.0001 s measured).

### ADR-017: anyascii for ASCII folding

- **Rejected alternative.** unidecode, which is GPL. Its output was identical on the tested samples.

### ADR-018: Style licensing

- **Decision.**
  - `.bst` files are located with `kpsewhich` and never vendored (LPPL).
  - CSL styles are vendored unmodified at a pinned SHA (CC BY-SA, with a NOTICE).
  - JabRef CC0 contributor lists and NLM `J_Medline` are vendored.
  - The ISSN LTWA is fetch-on-demand only.

### ADR-019: Interpreting "minimal query data"

- **Decision.** Outbound data is limited to:
  - **for lookups:** a persistent identifier *present in the input*: a DOI, or one of arXiv id, ISBN, ISSN, PMID, DBLP key, OpenAlex id or S2 id
  - **for searches:** title, author surnames and year

  Crossref `query.bibliographic` is built from those fields, not from the raw reference string.
- **Why.** Identifiers other than DOIs are needed to verify arXiv, PubMed and DBLP references. They are bibliographic, not manuscript, data.
- **Scope.** The original privacy requirement named DOI, title, surnames and year. This ADR extends that to other persistent identifiers.
- **Status: accepted (2026-12-11).** `privacy.allowed_identifier_types` defaults to all public identifier types; users may restrict it.

### ADR-020: Layering enforced by in-repo AST tests

- **Decision.** Enforce layering with `tests/test_architecture.py`, plus ruff `TID252` to ban relative imports.
- **Rejected alternative.** import-linter, which adds a dependency and cannot check calls such as `open()` or `.now()`.

### ADR-021: pybtex is the single name splitter and macro expander; bibtexparser gives structure and spans only

- **Decision.** `formats.bibtex.reader` uses bibtexparser v2 for block structure, byte spans, field delimiters and the raw macro table only; it emits raw `FieldValue`s and a `BibFile`. `core.normalize` alone derives authors, editors, identifiers and issued, using pybtex `Person` for name splitting and one macro expander (pybtex semantics, applied to the reader's macro table).
- **Why.** Two parsers splitting names or expanding macros can disagree, and the reader and normalizer would then produce different views of the same entry. pybtex mirrors bibtex's own name-splitting rules (`von`/`Jr` parts, brace levels), which the style renderer also relies on.
- **Rejected alternatives.** bibtexparser `splitname` (a second implementation of the same rules); building views in the reader (couples parsing to normalization and duplicates code for `.bbl` and PDF records).

### ADR-022: Exchange (transport) and Evidence (provider) are separate layers

- **Decision.** The transport stack records `Exchange`s (status, allow-listed headers, body hash, or a transport error). Providers build `Evidence` (outcome, reason, `not_found_rule`, JSON paths) that points at an `exchange_id`. Snapshots store exchanges, dataset lookups and render runs; replay rebuilds responses or re-raises recorded errors.
- **Why.** Only the provider knows what a response means, and only the transport sees what happened on the wire. With a single Evidence layer, either the recorder needs provider knowledge or replay cannot rebuild a response (missing headers) or a timeout.
- **Rejected alternative.** Adding `response_headers` to Evidence and having the recorder write Evidence (an alternative considered in the design review, section 27): it still leaves transport errors without a provider outcome at record time.

### ADR-023: Logical keys and content identities for everything that must survive edits

- **Decision.** Fingerprints, suppressions, baselines and approvals key on `logical_key` (section 5.1) and on content (field, op, before, after), never on `record_id`, ordinals, line numbers, printed labels or evidence ids.
- **Why.** `record_id` changes with any byte of the `.bib`; printed labels change with renumbering; evidence ids change whenever a registry refreshes a record. Approvals and baselines must survive all three.
- **Consequence.** Evidence ids are deliberately **excluded** from the approval identity (the design review, section 27, considered including them): a refreshed Crossref response with the same proposed value keeps the approval valid, while a changed value produces a new identity and a new review.

### ADR-024: One rule pass after all facts

- **Decision.** All fact-producing stages run first (verdict, duplicates, consistency, render/compare), then one rule-engine pass over all scopes, then corrections (rule policies and duplicate consolidations), then statistics.
- **Rejected alternative.** `requires_facts` per rule with orchestrator scheduling: more moving parts for no benefit, since every fact stage is cheap compared with retrieval.

### ADR-025: Phased delivery

- **Decision.** 1.0 includes the providers doi_ra, crossref, datacite, openalex, dblp, arxiv and retraction_watch; sequential transports; the CLI commands, API endpoints and UI pages marked 1.0 in sections 18–20. Semantic Scholar, PubMed, Europe PMC, the poppler cross-check, provider thread pools and ISO 25012 tags are **planned**; their modules carry a `PLANNED` docstring and must not be implemented early. *Amended 2026-12-11 (scope review):* Semantic Scholar, PubMed and Europe PMC moved into 1.0; the other items stay planned.
- **Kept although optional:** `Rule.deprecated` (structured `Deprecation`) and `Rule.precision`, and `MetricDefinition.iso25012_characteristic` as an optional field. They are small, already validated and tested, and removing them would churn the schema twice.

---

## 26. Open issues

1. **ADR-019**: resolved; public identifiers may be sent by default (decided 2026-12-11).
2. **Vendoring the SARIF 2.1.0 schema**: done. `data/schemas/sarif-2.1.0.json` is the unmodified OASIS errata01 file; its source URL and SHA-256 are in `data/schemas/SOURCES.toml` and `report.sarif_validate` (`SCHEMA_SOURCE_URL`, `SCHEMA_SHA256`). The CSL snapshot SHA and the venue lists with `SOURCES.toml` are tracked separately.
3. **Licences** of the Retraction Watch CSV and the ISSN LTWA are unclear. They remain user-fetched and are never redistributed.
4. **GitHub code scanning** has not been verified with self-computed `primaryLocationLineHash` or with `suppressions` (docs/research/10 §10).
5. **Biber/biblatex rendering** (`biber --tool`) is out of scope for 1.0. biblatex `.bbl` files are parsed, not rendered.
6. **Relevance table calibration.** `data/verification/provider_relevance.yaml` v1.0.0 is deliberately conservative (VERIFICATION_PROTOCOL.md §5). It must be calibrated against the EVALUATION.md benchmark before any work kind other than journal articles, proceedings articles, book chapters, edited books, notices and preprints can reach `LIKELY_FABRICATED`.
7. **Project documents**: resolved. `REQUIREMENTS.md`, `EVALUATION.md`, `VERIFICATION_PROTOCOL.md` and `RULE_SPECIFICATION.md` exist at the repository root, and `CONTRIBUTING.md` holds the developer guide.
8. **Not-found rules per provider** (`not_found_rule` ids such as `crossref.404_text_plain@1`) are named in the provider docstrings; a new provider must add its rule ids with a recorded fixture to VERIFICATION_PROTOCOL.md §6.

---

## 27. Decision log

Design issues found in the first revision of the contracts (2026-12-11) and how each was resolved. "Fixed" means the contract (model, interface, test or this document) now enforces or specifies it; every fixed item has a regression test in `tests/test_review_contracts.py` or `tests/test_architecture.py` where it is testable at contract level. Duplicate findings are merged.

| # | Severity | Finding | Resolution | Where |
|---|---|---|---|---|
| R1 | blocker | `independence_group` free text; two `search.no_candidate` signals with different group strings accepted as LIKELY_FABRICATED | **Fixed.** `IndependenceGroup` enum; fixed `SIGNAL_CATALOGUE` (code → group, max strength); `Signal` validates against it; ≥ 2 distinct STRONG groups, at least one not `search`; every STRONG signal needs evidence; thresholds from shared constants with `ge` floors; docstring fixed | `model/verdict.py`, `model/enums.py`, §5.7, ADR-009 |
| R2 | blocker | Reachable providers counted as rows, any provider, NOT_FOUND with reason / 0 requests | **Fixed.** One coverage row per provider (unique, sorted); `ProviderCoverage` validator (reason iff unavailable, requests ≥ 1 unless no-request reason); `role` and `relevant_to_work_kind`; `reachable_search_providers()` counts distinct relevant `search_registry` providers; LIKELY_FABRICATED requires `relevance_table_version`; relevance table specified and packaged | `model/verdict.py`, `data/verification/provider_relevance.yaml`, VERIFICATION_PROTOCOL.md §5 |
| R3 | blocker | Transport failures leave no evidence/snapshot entry; replay turns timeout into not_in_snapshot; wall-clock budget | **Fixed.** Transport errors become `Exchange(transport_error)` + `Evidence(http_status=None, UNAVAILABLE)`; recorded and re-raised on replay; run budget is a request count (`RUN_BUDGET_EXHAUSTED`); `LookupResult` needs evidence unless disabled/unsupported/privacy_blocked | `model/snapshot.py`, `model/evidence.py`, `model/provider.py`, `providers/transport.py`, `snapshot/*`, §6, §9, §10 |
| R4 | blocker | One response per fingerprint but repeated requests in a run (503 then 200) | **Fixed.** `MemoTransport` (one outcome per fingerprint per run, including errors) outermost; `SnapshotBuilder` raises `DeterminismViolation` on conflicting outcomes; fixture test 503-then-200 | `providers/transport.py`, `snapshot/recorder.py`, §9 |
| R5 | blocker | Who builds Evidence is contradictory; replay cannot rebuild responses | **Fixed** as proposed: Exchange/Evidence split (ADR-022); `SnapshotEntry(kind, fingerprint, record_id, blob_ids)`; replay rebuilds `HttpResponse` from exchange + blob or re-raises; record/replay contract test with a timeout fixture | `model/snapshot.py`, `snapshot/*`, ADR-022 |
| R6 | major | Response headers not in evidence/snapshot | **Fixed** via the Exchange: allow-listed, lower-cased, sorted headers in `exchange_id` and the bundle; `HttpResponse` rejects other headers; `ProviderCapabilities.response_headers_read` must be allow-listed | `model/snapshot.py`, `providers/transport.py`, `providers/base.py`, §8 |
| R7 | major | Suppressions, baseline, approvals unhashed; expiry clock; no `command` field | **Fixed.** `RunManifest.state` (`StateHashes`), `core.hashing.state_hashes`; expiry against `as_of_date` (`SuppressionRecord.active_on`); `command` and `stages_run` | `model/manifest.py`, `model/issue.py`, §11, §22 |
| R8 | major | `as_of_date` from wall clock when no snapshot | **Fixed** with both proposals: a snapshot is always created (mandatory `snapshot_id`, id covers `as_of_date`), and `--as-of` is an explicit run input checked on replay | `model/manifest.py`, `model/snapshot.py`, `config/models.py::RunOptions`, §10 |
| R9 | major | Datasets and renders not in snapshots | **Fixed.** `DatasetLookup` and `RenderRun` snapshot entries with fingerprints; render outputs as blobs; user-fetched dataset versions in `SnapshotManifest.datasets` and `SoftwareVersions.datasets`; `compare_engine` on replay (strict fail / lenient diagnostic) | `model/snapshot.py`, `snapshot/replay.py`, §10, §12 |
| R10 | major | DuplicateGroup does not enforce no-cannot-link; blocking misses A–C conflicts | **Fixed.** Validators: canonical ∈ members, pairs reference members, no cannot-link pair, `cannot_link_checked_all_pairs`, `group_id` = hash of members, migrations point to canonical key; typed `EvidenceRef`; clustering checks all cross-cluster member pairs at merge time | `model/duplicates.py`, §23 |
| R11 | major | Approvals keyed on `record_id` are orphaned by any edit | **Fixed, with deviation.** `correction_id` = H(diff identities over `logical_key`, field, op, before, after); approvals PK on it; orphans → `CP-ENG` diagnostics. Evidence ids are **excluded** (ADR-023) so registry refreshes do not orphan approvals | `model/correction.py`, §5.1, §21 |
| R12 | major | No cross-artifact alignment; StyleComparison has one record | **Fixed.** `RecordLink` (method, uncertainty) in `AnalysisResult.record_links`, produced by `core.consistency.alignment` in the new `align` stage; `StyleComparison.expected_record_id`/`actual_record_id`/`link_method` | `model/links.py`, `model/render.py`, §4 |
| R13 | major | Extraction errors can create strong signals | **Fixed.** `Signal.basis_confidence` must be EXACT/HIGH for STRONG; `readings_checked` for identifier signals (all readings looked up); DOI cleanup rule documented | `model/verdict.py`, `core/verdict/signals.py`, VERIFICATION_PROTOCOL.md §2 |
| R14 | major | LIKELY_FABRICATED allowed with a MATCH/POSSIBLE candidate | **Fixed.** Rejected if best or any alternative is MATCH/POSSIBLE; UNRESOLVED/UNVERIFIED reject a MATCH best; `doi.not_registered` must reference `doi_ra` evidence | `model/verdict.py` |
| R15 | major | 202/3xx/401/403 not forced to UNAVAILABLE | **Fixed.** Evidence validator; NOT_FOUND only with `not_found_rule` and HTTP 200/400/404/410 or DATASET | `model/evidence.py` |
| R16 | major | AnalysisResult sort/all-or-none not enforced; issue sort key not total | **Fixed.** `AnalysisResult` validators for every collection, unique `(rule_id, identity, value)`, SARIF all-or-none; None-safe total `issue_sort_key` | `model/manifest.py`, `model/issue.py`, §11 |
| R17 | major | Fingerprint uses undefined occurrence and unstable PDF labels | **Fixed.** `logical_key` (`key:`/`pdf:`/`label:`), `#n` for identical keys, `discriminator` defined; tests for renumbering/reordering | `core/rules/fingerprints.py`, `model/issue.py`, §22 |
| R18 | major | Non-DOI identifiers and low-confidence titles leave the machine | **Fixed.** `PrivacyPolicy` (DOI-only default, HIGH title confidence, blocking reasons), enforced in planning and by `PrivacyGuardTransport`; surnames reject all whitespace | `model/provider.py`, `providers/transport.py`, §14 |
| R19 | major | `canonical_json` exports host | **Fixed.** `PRIVATE` marker and `export_json(include_private=False)`; test asserts no `host` key | `model/base.py`, `model/manifest.py`, §5, §14 |
| R20 | major | Centipoints ≥ 0 crash on real PDFs | **Fixed.** Signed coordinates, non-negative sizes, `outside_page_box` reason | `model/base.py`, `model/location.py`, §13 |
| R21 | major | "Distinct candidates" undefined → spurious AMBIGUOUS | **Fixed.** Work clusters (`work_cluster_id` on Candidate and MatchResult); AMBIGUOUS requires MATCHes from different clusters | `model/matching.py`, `model/verdict.py`, §5.4 |
| R22 | major | Agreement counts non-independent sources; autofix of identity fields | **Fixed.** `PROVIDER_LINEAGE` and `agreeing_lineages`; AUTOFIX forbidden on identity fields unless `basis = identifier_lookup`; `CorrectionPolicy.basis` | `model/correction.py`, `model/rules.py`, §5.5 |
| R23 | major | Purity tests miss id/hash, sys/locale/..., path attrs, set iteration, ML packages, environment | **Fixed** as proposed, plus `uv.lock` check | `tests/test_architecture.py`, §3.1 |
| R24 | major | Free text in hashed result (exception reprs, temp paths) | **Fixed.** `Diagnostic(code, args)` + templates; `DeterministicText`; `EngineFinding` hashed, raw messages VOLATILE; `/work` mount | `model/fields.py`, `model/base.py`, `model/render.py`, `core/diagnostics.py` |
| R25 | major | Config hash contains paths and mode; style content unrecorded | **Fixed.** Paths and mode VOLATILE; `RunOptions` separate; `RunManifest.style.sha256`; provider keys validated against registry + plugins | `config/models.py`, `model/document.py`, §15 |
| R26 | major | Crossref inheritance not modelled | **Fixed.** `ParentRef`, `ProvenanceKind.INHERITED`, `Provenance.inherited_from`, `BibRecord.inherited`, `effective_fields()`, `FieldDiff.target_record_id`, `core/normalize/inheritance.py` | `model/record.py`, `model/fields.py`, §5.2 |
| R27 | major | No file-level `.bib` structure, duplicate fields collapse, no spans/delimiters/macros | **Fixed.** `model/bibfile.py` (`BibFile`, `BibBlock`, `MacroDef`, `SuppressionDirective`); `FieldValue.raw_name/delimiter/field_span/value_span/macro_refs`; `BibRecord.duplicate_fields`, `entry_close_offset` | `model/bibfile.py`, `model/fields.py`, `model/record.py` |
| R28 | major | Rule scheduling vs fact availability | **Fixed** with the first proposal: one rule pass after all fact stages, corrections after rules and duplicates (ADR-024) | §4, `pipeline/stages/` |
| R29 | major | Rule engine interface unspecified | **Fixed.** `model/rules_context.py` (typed facts, legal path catalogue, `CheckOutcome`, `SubFinding`); loader validates full paths; `RequiredEvidence` semantics; RULE_SPECIFICATION.md | `model/rules_context.py`, `model/rules.py`, RULE_SPECIFICATION.md |
| R30 | major | Grammars in `extract.pdf` needed by `formats.bbl` | **Fixed.** Moved to `core.refparse` (with reason registry); `extract/pdf/grammars` removed | `core/refparse/`, §3 |
| R31 | major | Retry inside gate; Retry-After uncapped; single budget header; no injectable clock | **Fixed.** `Retrying(RateLimited(Httpx))` with shared `GateState`; `max_retry_after_s`; `RateHeaderRule`s; `Clock`/`Sleeper`/`FakeClock` | `providers/base.py`, `adapters/clock.py`, §9 |
| R32 | major | Batching cache keys, batch privacy record, absence semantics, rows/pages | **Fixed.** Deterministic chunking, per-id cache slices, `HttpRequest.queries`, `batch_absence_means`, `search_rows`/`max_pages` (capabilities, config, context), `timeout_s` in context | `providers/base.py`, `providers/transport.py`, `config/models.py`, §6 |
| R33 | major | Retraction Watch has no port | **Fixed.** `DatasetIndex` Protocol, `DatasetAnswer`, `DatasetProvider`; DATASET snapshot entries | `providers/base.py`, §6, §10 |
| R34 | major | Layering test skips relative imports; no intra-core order; no acyclicity test | **Fixed.** Relative imports resolved and banned (ruff TID252); `CORE_ALLOWED`; topological-sort test | `tests/test_architecture.py`, `pyproject.toml` |
| R35 | major | Entry-point discovery in two places; global check registry | **Fixed.** `providers/registry.py` is a static table; `plugins.discover()` returns `PluginSet`; immutable per-run `CheckRegistry` | `providers/registry.py`, `plugins.py`, `core/rules/registry.py` |
| R36 | major | CLI and stages in single files; no services module | **Fixed.** `cli/<command>.py` + `cli/app.py`; `pipeline/stages/<stage>.py` with typed `In`/`Out`; `pipeline/services.py` | `cli/`, `pipeline/` |
| R37 | major | VERIFICATION_PROTOCOL.md, RULE_SPECIFICATION.md and other docs missing | **Partially fixed.** VERIFICATION_PROTOCOL.md and RULE_SPECIFICATION.md written; relevance matrix packaged and hashed. REQUIREMENTS.md, EVALUATION.md and the contributor guide were written after this revision (open issue 7) | repo root, §26 |
| R38 | minor | MetricValue not tied to numerator/denominator | **Fixed.** Validators per `MetricKind`; `ratio_value` | `model/metrics.py` |
| R39 | minor | REMOVE diffs need no justification | **Fixed.** Evidence or rule id for every op; identifier removal needs evidence | `model/correction.py` |
| R40 | minor | No manuscript author list | **Fixed.** `Document.manuscript_authors` + provenance; `[manuscript] authors` | `model/document.py`, `config/models.py` |
| R41 | minor | No suggestion / review-required models | **Fixed.** `ManuscriptSuggestion` (with `page_unavailable_reason`), `ReviewRequired`, in `AnalysisResult` | `model/suggestion.py` |
| R42 | minor | Related kinds as groups; identical keys; key case | **Fixed.** `RelatedLink`, `KeyRename`, `KeyComparison` | `model/duplicates.py`, §23 |
| R43 | minor | Server key order leaks into relations/updates | **Fixed.** Sort keys and validators on `ProviderRecord` | `model/provider.py` |
| R44 | minor | Dry-run vs cache writes; offline TTL | **Fixed.** Dry-run = no project files/state; `--no-store`; offline ignores TTLs (stale flag) | §9, §20 |
| R45 | minor | Run-mode parameters in config hash; hard-coded provider list | **Fixed** (see R25) | `config/models.py` |
| R46 | minor | bwrap binds only /usr; pandoc in venv | **Fixed (specified).** Bind resolved engine dirs, lib/lib64/bin symlinks, explicit PATH, bound paths recorded | §12 |
| R47 | minor | SQLite multi-thread writes unspecified | **Fixed** by running providers sequentially in 1.0 and a single writer with connection factories (ADR-007 revised) | §21, ADR-007 |
| R48 | minor | bibtexparser vs pybtex ambiguity | **Fixed.** Reader emits raw values; normalize builds views; ADR-021 | §3, ADR-021 |
| R49 | minor | PDF field spans, view uncertainty, structured alternatives | **Fixed.** `FieldValue.text_span`, `BibRecord.view_uncertainty`, `Alternative{reading, field_assignments}` | `model/fields.py`, `model/record.py` |
| R50 | minor | `__main__` lacks guard; no import sweep | **Fixed.** Guard added; `test_every_module_imports_cleanly` imports every module via `pkgutil` | `__main__.py`, `tests/test_architecture.py` |
| R51 | minor | No lockfile; transitive packages float | **Fixed.** `uv.lock` added at the repository root; lock/pin/environment test; closure versions recorded (ADR-015) | `uv.lock`, `tests/test_architecture.py` |
| R52 | minor | Over-engineering for 1.0 | **Partially accepted.** Phasing per ADR-025: planned providers, UI pages, API endpoints, poppler, thread pools. **Rejected:** removing `Deprecation`, `precision` and `iso25012_characteristic`: they are small, optional, already validated and tested, and removing them now would change the rule and metric schemas twice. `S2_CORPUS` and `PMCID` identifier types are kept as enum values (zero cost) but are not in the default privacy policy | ADR-025 |
| R53 | major | Evidence `response_headers` field as proposed in R6 | **Rejected in that form** (superseded by ADR-022): headers live on the `Exchange`, which Evidence references, rather than being duplicated into every Evidence record | ADR-022 |
| R54 | major | Retraction Watch alternative: move to `core/verdict/retraction` with rows as data | **Rejected** in favour of the `DatasetIndex` port, which keeps dataset lookups snapshot-able and uniform with providers | §6 |
| R55 | major | Alternative scheduling via `requires_facts` | **Rejected** (ADR-024) | ADR-024 |

### 27.1 Contract changes after the architecture baseline (from 2026-12-12)

All changes are additive and keep the existing contract tests green. Each has a regression test.

| # | Change | Reason | Where | Regression test |
|---|---|---|---|---|
| C-CORE-1 | `HttpResponse.stale: bool = False` (VOLATILE); `exchange_for_response` copies it to `Exchange.stale` | Offline mode must mark stale cache hits (section 9); the cache layer had no way to pass the flag up to the recorder. Ids and hashes are unchanged | `providers/transport.py` | `tests/unit/http_transport/test_cache.py::test_offline_ignores_ttl_and_marks_stale` |
| C-CORE-2 | `ProviderRecord.year_set` (sorted, unique, 1..9999) and `ProviderRecord.alternate_titles`, both defaulted to `()` | VERIFICATION_PROTOCOL.md 8.6 (year set: online vs print year) and 8.1 (alternate title variants) had no place in the model | `model/provider.py` | `tests/unit/matching/test_provider_record_years_and_titles.py` |
| C-CORE-3 | Defaulted fields on the verify-slice stage contracts: `IngestIn.root/limits`, `RetrieveIn.providers/venue_index/on_evidence`, `RetrieveOut.records`, `ResolveIn.identifier_states/work_kinds/venue_index`, `ResolveOut.resolutions`, `VerdictIn.resolutions/candidates/calls/evidence/roles/venue_index`, `RulesIn.engine_input/directives/suppression_records/baseline/retired_ids`, `RulesOut.descriptors/regressions` | The stages need the inputs of `core.matching.resolver.resolve`, `core.verdict.policy.decide` and the rule engine | `pipeline/stages/{ingest,retrieve,resolve,verdict,rules}.py` | `tests/integration/pipeline_verify/test_stages.py` |
| C-CORE-4 | Uncertainty reasons `line_break_in_identifier`, `year_not_numeric`, `year_suffix_letter` appended to the registry | Named by VERIFICATION_PROTOCOL.md 8.4 and 8.6 but not registered | `core/refparse/reasons.py` | `tests/unit/registries` |
| C-CORE-5 | Semantic Scholar, PubMed and Europe PMC moved from `planned` to `1.0`, enabled by default, with default config sections | Scope decision of 2026-12-11. They are not in the provider relevance table, so they never count towards fabrication coverage until calibrated | `providers/registry.py`, `config/models.py::DEFAULT_PROVIDERS` | `tests/test_phase_gates.py::test_registry_defaults_and_classes_agree`, `tests/test_review_contracts.py::test_run_options_and_provider_names` |
| C-CORE-6 | Not-found rules added to VERIFICATION_PROTOCOL.md section 6: `crossref.search_no_items@1`, `datacite.search_empty@1`, `openalex.search_no_results@1`, `dblp.search_no_hits@1`, `semanticscholar.404_paper@1`, `semanticscholar.404_title_match@1`, `pubmed.esummary_uid_error@1`, `europepmc.hit_count_zero@1`, `retraction_watch.no_row@1` | A `NOT_FOUND` lookup must carry a documented rule; each rule is confirmed by a recorded fixture | VERIFICATION_PROTOCOL.md section 6 | `tests/test_phase_gates.py::test_every_provider_not_found_rule_is_documented_and_vice_versa` |
| C-CORE-7 | `venue.equivalence@1`: a record's short container titles abbreviate that record only (a short title equal to the record's own name no longer makes every venue equivalent), and equal one-token core sets are equivalent (`Lancet` ~ `The Lancet`) | Defect found in the verify golden: `Science` was accepted as equivalent to `Nature` because Crossref lists "Nature" as Nature's short title | `core/normalize/venues.py`, `core/matching/comparators.py::compare_venue`, VERIFICATION_PROTOCOL.md 8.3 | `tests/unit/normalize_fields/test_venues.py`, `tests/unit/matching/test_comparators.py::test_venue_levels` |
| C-CORE-8 | `BibFile.macro_history` (every `@string` definition in file order, defaulted to `()`); `core.normalize.records.macro_table(bib_file, before=None)` | BibTeX expands a macro when it reads the entry: an entry sees only the definitions before it, and a macro defined after it is undefined (`bib.undefined_macro`). `BibFile.macros` keeps only the last definition per name | `model/bibfile.py`, `formats/bibtex/reader.py`, `core/normalize/records.py` | `tests/unit/normalize_records/test_fields.py::test_entries_see_only_the_macro_definitions_before_them` |
| C-CORE-9 | `PrivacyGuardTransport` also checks what a request sends: free text (parameter values, path or body with white space) may contain at most `MAX_UNDECLARED_WORDS` = 3 words (4+ letters) that are in none of the declared queries; `undeclared_words()` exported | The guard checked only the declared `queries`; a provider (a plugin in particular) could declare a permitted query and send other text. Built-in providers use at most two query-syntax words | `providers/transport.py` | `tests/unit/http_transport/test_privacy_guard.py` |
| C-CORE-10 | `evidence.best` is withheld from the rule context under `AMBIGUOUS` and `IDENTIFIER_CONFLICT` (`core.rules.context.COMPETING_VERDICTS`) | The best match is then one of several competing works; field rules (CP-META-004/006/007, ...) proposed its values, including an auto-safe one, across publication identity | `core/rules/context.py`, RULE_SPECIFICATION.md section 6 | `tests/unit/rulepack_metadata_status/test_metadata_pack.py::test_no_field_comparison_against_one_of_several_competing_works` |
| C-CORE-11 | doi.org/ra `batch_absence_means` is `unknown`: a sent DOI missing from the answer is `UNAVAILABLE(unexpected_response)` and is not cached | doi.org answers every sent DOI (a nonexistent one with `DOI does not exist`); an empty or truncated list marked every DOI as non-existent, feeding the STRONG `doi.not_registered` | `providers/doi_ra.py`, VERIFICATION_PROTOCOL.md section 6 | `tests/unit/providers_doi_ra/test_doi_ra.py::test_absent_from_answer_is_unavailable_never_not_found` |
| C-CORE-12 | Not-found rules tightened: `dblp.404_key@1` needs DBLP's `<title>dblp: error 404</title>` page; `crossref.search_no_items@1` needs `total-results` = 0 | A generic Apache 404 naming dblp.org, or an empty Crossref page with a positive total, became a documented absence | `providers/dblp.py`, `providers/crossref.py`, VERIFICATION_PROTOCOL.md section 6 | fixtures `dblp/html_404`, `crossref/search_items_truncated` |
| C-CORE-13 | A registered DOI is *checked* only when its agency's registry or the OpenAlex singleton returned the record; otherwise row 9 | A registered mEDRA/JaLC/KISTI DOI (no 1.0 registry) or a registry 404 for an RA-registered DOI counted as checked, so a real DOI never blocked LIKELY_FABRICATED | `core/verdict/signals.py`, VERIFICATION_PROTOCOL.md sections 7.1 and 9 | `tests/unit/verdict/test_decision_rows.py::test_row_9_registered_medra_doi_blocks_fabricated_with_an_absent_arxiv_id` |
| C-CORE-14 | Normalization: SICI DOIs with `<...::...>` are valid; a resolver URL's `?query`/`#fragment` is dropped; old-style arXiv ids accept any subject class and their base id is `archive/YYMMNNN`; title keys render inline math to Unicode, delete invisible format characters and spell a lone Greek letter (`α` -> `alpha`); page ranges with thousands separators | Registered DOIs, real arXiv ids and registry titles failed to match their entries | `core/normalize/{identifiers,titles,pages}.py`, VERIFICATION_PROTOCOL.md 8.1, 8.4, 8.5 | `tests/unit/normalize_fields/test_identifiers.py`, `tests/unit/normalize_text/test_titles.py`, `tests/unit/normalize_fields/test_dates_pages.py` |
| C-EXT-1 | `core.refparse.reasons.REASONS` gains `entry_split_by_spacing` (additive) | A flush-left reference list without markers or hanging indent is split at vertical gaps; that split needs its own uncertainty reason | `core/refparse/reasons.py` | `tests/unit/pdf_refs/test_extract_synthetic.py::test_flush_left_list_is_split_by_spacing` |
| C-EXT-2 | `core.diagnostics` gains the template `bbl.encoding_fallback` (additive, same wording as `bib.`/`tex.encoding_fallback`) | A `.bbl` that is not valid UTF-8 is decoded with a fallback codec and must say so | `core/diagnostics.py` | `tests/unit/formats_bbl` |
| C-EXT-3 | PDF section end: a line that matches only the lettered-heading half of `END_RE` (`A. Proofs`) ends the reference section only when its style differs from the entries' dominant style; keyword headings (`Appendix`, `Acknowledgments`) are unchanged | On a real IEEEtran PDF (heading in the entry font) the author continuation line `K. Schindler, ...` ended the section after 7 of 30 entries | `extract/pdf/sections.py` | `tests/unit/pdf_layout/test_sections.py::test_author_continuation_line_does_not_end_an_ieee_section` |
| C-EXT-4 | Numeric in-text citations: a bracket group that lists a number twice (`[1,1,2,2]`) is not a citation | Table data on a real PDF produced two false citations with four targets each | `extract/pdf/citations.py` | `tests/unit/pdf_refs/test_extract_synthetic.py::test_bracket_list_with_repeated_numbers_is_not_a_citation` |
| C-EXT-5 | Author-year citations: when a match only adds further years of the same authors (`Chen et al., 2025, 2026`), the shorter match it contains becomes a further target of the same citation instead of being dropped | On a real ACL PDF every multi-year group resolved to one reference only | `extract/pdf/citations.py` | `tests/unit/pdf_refs/test_extract_synthetic.py::test_same_authors_with_several_years_cite_every_year` |
| C-EXT-6 | Author lists: `and N others` (acl_natbib) truncates a list like `and others` | ACL references were parsed with the title `and 1 others` | `core/refparse/authors.py` | `tests/unit/refparse/test_authors.py::test_et_al_and_others` |
| C-EXT-7 | Author lists in direct order: a single capital letter without a period between a given name and the next name word is a middle initial (`Andrew M Dai`); a letter after a family name and before a comma stays a Vancouver initial | acl_natbib prints initials without periods; on the real BERT PDF the author lists of `Dai and Le`, `Brown et al.`, `Kiros et al.` and `Williams et al.` were cut short or lost, so 6 author-year citation targets were silently dropped | `core/refparse/authors.py` | `tests/unit/refparse/test_authors.py::test_middle_initial_without_a_period`, `::test_vancouver_initials_are_not_taken_for_middle_initials` |
| C-CONS-1 | The verdict stage reports `engine.provider_unavailable` (CP-ENG-007): one stage finding per provider that was unavailable for at least one entry, for a reason other than `disabled`, `unsupported` or `privacy_blocked` (`pipeline.stages.verdict.provider_unavailable_findings`) | The rule and its stage-finding code existed, but nothing produced the finding, so the rule could never fire | `pipeline/stages/verdict.py`, `pipeline/orchestrator.py` | `tests/integration/pipeline_verify/test_provider_unavailable.py` |
| C-CONS-2 | Author-year references: ISO 4 venue abbreviations (`Anal.`, `Mach.`, `Intell.`, `Lang.`, `Netw.` and a few more) do not end a sentence, and `, <year>.` after a title that runs to the end of the reference is the year | On a real natbib `.bbl`, `Mask R-CNN. IEEE Trans. Pattern Anal. Mach. Intell.` gave the title `Mask R-CNN. IEEE Trans. Pattern Anal. Mach` and the journal `Intell`, so a correct reference was graded `ID_POINTS_ELSEWHERE` (CP-INT-002, error); a misc entry kept its year inside the title | `core/refparse/numeric.py` | `tests/unit/refparse/test_abbreviated_venues.py` |
| C-CONS-3 | Duplicate printed labels (CP-STYLE-007) compare the year as printed, with its `a`/`b` suffix (read from the reference text after the year span) | Two `LeCun et al. 2015a`/`2015b` references were reported as one label used twice | `core/consistency/ordering.py` | `tests/unit/consistency/test_ordering.py::test_year_suffixes_tell_author_year_labels_apart` |
| C-CONS-4 | Statistics: the rendering projection follows every link of a record when all its left records project to the same record (docs/STATISTICS.md 2.1 updated) | A PDF reference linked both to a `.bib` entry and to that entry's `.bbl` item was treated as ambiguous, so `bibliography_size` counted 21 entries for an 11-entry `.bib` | `core/stats/compute.py` | `tests/unit/stats/test_derivations.py::test_projection_of_a_reference_linked_to_an_entry_and_to_its_rendering` |
| C-CONS-5 | Messages name a record without key and printed label (a PDF reference) by first author and year (`EntrySubject.display`), and show an extracted field's value when it has no source text; `Issue.key`, `Issue.original` and the fingerprints are unchanged | Reports said `'(unknown)'` for every PDF reference and `year (unknown)` for extracted years | `core/rules/engine.py`, `core/rules/context.py` | `tests/unit/rules_engine/test_message_names.py` |
| C-REP-1 | The orchestrator fills `AnalysisResult.suggestions` with `report.suggestions.build_suggestions` after the rule pass, so the JSON and HTML reports list the manuscript suggestions that the `suggestions.*` exports already wrote | The HTML report showed "Manuscript suggestions 0" next to a `suggestions.md` with 16 items | `pipeline/orchestrator.py` | `tests/golden/full_check` (`report.json` now carries the suggestions) |
| C-REP-2 | `report.merge_probable` reaches the report stage from `duplicates.merge_probable`; the exported migration map carries the run's `snapshot_id` | The configuration switch had no effect on the diff; the map always said `snapshot_id: null` | `pipeline/orchestrator.py`, `report/bib_exports.py` | `tests/unit/report_exports/test_migration_map.py` |
| C-QA-1 | Duplicates: a shared DOI/arXiv id contradicted by title and authors is a cannot-link (`doi.metadata_conflict`), reported by the new rule CP-DUP-009; metadata vetoes (`kind.conflict`, `title.numbering`, `pages.conflict`, `given.conflict`) keep distinct publications out of probable groups; same-year conference/journal pairs in different venues are extended versions | A wrong DOI merged two unrelated works and migrated the manuscript's citation; Part I/Part II, thesis/article and different authors with one family name became probable duplicates | `core/duplicates/linkage.py`, `core/rules/context.py`, `data/rules/duplicates.yaml`, `model/rules_context.py` | `tests/unit/duplicates/test_distinct_publications.py` |
| C-QA-2 | Clustering orders equal-strength edges by content-derived tie keys and leaves a record with equally strong edges into mutually exclusive clusters unmerged (reported); the class comes from the merging edges only | Groups and migrations flipped when the `.bib` file was reordered; a redundant probable edge downgraded an identifier-confirmed group | `core/duplicates/clustering.py`, `core/duplicates/engine.py` | `tests/unit/duplicates/test_order_invariance.py` |
| C-QA-3 | Corrections: a registry value inherited by several crossref children is not written to the parent (`shared_parent`); consolidation counts inherited values as present; untrusted donors are matched on decoded macro values; registry text escapes `_ ^ ~ $` outside math and reports dropped font markup | Evidence about one child rewrote every sibling's proceedings; donors bypassed the trust check through macros | `core/corrections/{planner,protect}.py`, `core/duplicates/consolidate.py` | `tests/unit/corrections/test_planner.py`, `tests/unit/corrections/test_protect.py` |
| C-QA-4 | The ingest stage follows `\input`/`\include`/`\subfile`/`\import` of `.tex` inputs inside the project root and adds the reached files as manuscript inputs; apacite/biblatex-apa and `\bibentry` commands are known citation commands | Citations in included chapters were invisible (wrong counts, false CP-COV-002, unmigrated keys) | `pipeline/stages/ingest.py`, `formats/latex/scanner.py` | `tests/integration/report_stage/test_include_graph.py`, `tests/unit/keymigrate/test_migrate.py` |
| C-QA-5 | One spreadsheet formula guard for every CSV cell; blank suppression justifications are refused; the HTML statistics intro states the missing-data policy of docs/STATISTICS.md 2.3; CP-META-007 1.1.0 and `metadata.venue_form_differs` 1.1.0 stop proposing an arXiv DOI for a published paper and a lower-case registry venue | Keys and file names were written raw in migration-map.csv and suggestions.csv; `" "` suppressed issues; misleading proposals were frozen in a golden file | `report/csv_report.py`, `report/bib_exports.py`, `model/issue.py`, `web/templates/report/_statistics.html.j2`, `data/rules/metadata-accuracy.yaml`, `core/rules/checks/metadata.py` | `tests/integration/report_stage/test_csv_formula_guard.py`, `tests/test_review_contracts.py`, `tests/golden/full_check/test_full_check.py::test_no_misleading_registry_proposals` |
| C-CLI-1 | `pipeline.services.open_services(**kwargs)` builds the concrete `LocalServices` (lazy import of `pipeline.service_impl`); the four service Protocols are unchanged. A missing project, run or correction raises `service_impl.NotFoundError` (a `UsageError` with code `not_found`), which the API maps to 404 | The API, the web UI and `serve` had no way to build the services without importing the implementation module | `pipeline/services.py`, `pipeline/service_impl.py` | `tests/e2e/cli_core/test_services.py` |
| C-CLI-2 | Facade modules for the delivery layer: `pipeline.keymigration` (re-exports of `formats.latex.keymigrate`), `pipeline.merge` (duplicate merge plan; members kept as `@comment` blocks), `pipeline.admin` (rule catalogue, rule validation and schema, baselines and their comparison, suppression files, snapshot id prefixes) | `cli` and `api` may not import `core`, `formats`, `providers` or `render` | `pipeline/keymigration.py`, `pipeline/merge.py`, `pipeline/admin.py` | `tests/e2e/cli_tools/**`, `tests/e2e/cli_admin/**`, `tests/test_architecture.py` |
| C-CLI-3 | `report.bib_exports.bib_extracted(report, *, min_confidence=None, below=False)`: additive keyword arguments for `extract --min-confidence`; output without them is byte-identical | The extracted `.bib` could not be filtered by confidence | `report/bib_exports.py` | `tests/e2e/cli_tools/test_extract.py` |
| C-CLI-4 | Rules configured through the API (`rule_config` in the project store) form a configuration layer above the config files and below `--set`/flags, labelled in `config show`; runs started from the API or web UI use `.citeproof/baseline.json` when the project has an active baseline and no `rules.baseline_file` | A rule override made in the API had no effect on the next run | `pipeline/service_impl.py` | `tests/e2e/api_review/test_rule_overlay.py`, `tests/e2e/api_review/test_state_changes.py` |
| C-CLI-5 | HTML report: records are grouped into publications (`group_publications`); `RecordRef` gains `secondary` and `mono`; the navigation lists "Record details" and "References" (publications) separately | A reference present in `.bib`, `.bbl` and PDF was listed three times | `report/html_report.py`, `web/templates/report/**` | `tests/unit/report_html/test_publications.py` |
| C-CLI-6 | API parity: `tests/e2e/test_parity.py` checks that the API's issues and corrections equal the command line's JSON report for the same replayed run; `IMPLEMENTED` lists every command, services and API module | The API and the command line must report the same findings | `tests/e2e/test_parity.py`, `tests/test_phase_gates.py` | same |
| C-CLI-7 | Transport: once two requests of one kind (searches or identifier lookups) in a row have failed after all retries (429, 5xx, timeout, network error), later requests of that provider and kind fail at once with `TransportError` and the last reason (`unavailable`, never `not_found`); after one such failure the next request of the kind is tried once without retries | A first live run waited about three minutes per reference while OpenAlex paused anonymous search (503 with `Retry-After: 60`, retried three times) | `adapters/http/retry.py`, `adapters/http/ratelimit.py` (`GateState.failed_requests`, `GateState.tripped`) | `tests/unit/http_transport/test_retry.py` |
| C-CLI-8 | Terminal summary counts and lists publications (a `.bib` entry with its aligned `.bbl` and PDF records, `report.html_report.group_publications`): the header shows `N references (M records across the input files)`, verdict counts are per publication, and a retraction, misidentification or error rule is listed once per publication | The same retraction was listed three times and a five-entry paper was reported as nine references | `cli/common.py` | `tests/e2e/cli_core/test_summary_publications.py`, `tests/e2e/cli_core/test_replay_golden.py` |
| C-CLI-9 | `GET`/`PATCH /corrections/{cid}` accept `?project_id=`; a correction id proposed by several projects (ids are content hashes) is refused with 400 unless the project is named, instead of the first project being chosen silently. `LocalApprovalService.find`/`proposing_projects` and `decide(..., project_id=)` are additive | An approval for one project was stored in another project that has the same bibliography | `api/routes/corrections.py`, `pipeline/service_impl.py` | `tests/e2e/api_review/test_state_changes.py::test_a_correction_shared_by_two_projects_needs_the_project` |
| C-CLI-10 | `snapshot export` writes into the global `--out` folder when `--output` is not given; `serve` prints the REST API and OpenAPI addresses when no web pages are mounted | `--out` was accepted and silently ignored; the printed address answered 404 | `cli/snapshot.py`, `cli/serve.py` | `tests/e2e/cli_admin/test_snapshot_cmd.py`, `tests/e2e/cli_admin/test_cache_engines_serve_cmd.py` |
| C-CLI-11 | `IsoDate` checks the calendar (`date.fromisoformat`) | `--as-of 2026-02-30` ran and was recorded in the manifest | `model/base.py` | `tests/e2e/cli_core/test_exit_codes.py`, `tests/e2e/api_core/test_hardening.py` |
| C-CLI-12 | `CiteProofError(..., hint=)` carries an optional next step shown by the command line | Generic hints contradicted the error (input-file advice for a missing key map) | `errors.py`, `cli/common.py` | `tests/e2e/cli_core/test_incomplete_runs.py` |
| C-CLI-13 | `RetrieveIn.on_record`, `Runtime.on_progress`, `RunEnvironment.on_progress`: lookup progress callbacks (never in results) | Online runs printed nothing for minutes | `pipeline/stages/retrieve.py`, `pipeline/orchestrator.py`, `pipeline/service_impl.py`, `cli/common.py` | `tests/e2e/cli_core/test_incomplete_runs.py`, `tests/e2e/cli_core/test_first_run_and_registration.py` |
| C-CLI-14 | Terminal summary lists unchecked references, unreadable inputs, a missing bibliography and an unrenderable requested style under "Needs attention" (no all-clear then), and ambiguous/mismatched/unverified references under "Needs a closer look" | A registry outage or a corrupt input ended with the green all-clear and exit 0 | `cli/common.py` | `tests/e2e/cli_core/test_incomplete_runs.py` |
| C-CLI-15 | `check --fail-on-unchecked`; lost bibliography entries fail the gate; a run that read nothing from unreadable inputs exits 3; `--write-baseline` exits 0 | CI passed silently without a check; the baseline bootstrap step failed | `cli/check.py` | `tests/e2e/cli_core/test_incomplete_runs.py`, `tests/e2e/cli_core/test_ci_gate.py` |
| C-CLI-16 | A `.tex` alone brings in its bibliography or `.bbl`; non-input suffixes refused; UTF-16 message; `.git` marks the project folder; cross-drive inputs and keys with line breaks handled | `check paper.tex` read no bibliography; `.sty` and keys with newlines crashed | `cli/common.py`, `cli/migrate.py`, `formats/detect.py`, `core/normalize/records.py`, `core/rules/fingerprints.py`, `pipeline/service_impl.py` | `tests/e2e/cli_core/test_incomplete_runs.py` |
| C-CLI-17 | REST API limits: override allow-list, offline servers, 413 body limit, upload validation before writing, Windows device names, origin port check, canonical run numbers; `serve` refuses per-run options and hides the server header | Remote clients could write reports anywhere, exhaust memory and leave refused uploads on disk | `api/app.py`, `api/routes/{runs,projects}.py`, `cli/serve.py`, `pipeline/service_impl.py` | `tests/e2e/api_core/test_hardening.py`, `tests/e2e/cli_admin/test_cache_engines_serve_cmd.py` |
| C-CLI-18 | YAML anchors/aliases refused in rule and suppression files; echoed credentials redacted in `HttpxTransport`; contact email validated | A 440-byte alias bomb pinned a worker; the contact email reached exported snapshots | `core/rules/{loader,suppressions}.py`, `adapters/http/httpx_transport.py`, `config/models.py` | `tests/e2e/api_core/test_hardening.py`, `tests/unit/http_transport/test_httpx_transport.py` |
| C-WEB-1 | Web pages are mounted by `api/app.py` from the fixed tuple `WEB_MODULES = ("views", "views_review", "views_more", "views_workspace")`; multipart uploads to `/checks` get the upload size limit; HTML error pages; `/login` and `/static/` need no session. `LocalProjectService.store_uploads` (one batch below `uploads/<16 hex>/`, paths re-checked) and `discard_if_empty` are additive | The web UI needs a New check flow that never bypasses the services layer | `api/app.py`, `pipeline/service_impl.py` | `tests/e2e/web_core/**` |
| C-WEB-2 | `pipeline/evidence_access.evidence_detail(services, evidence_id)` returns the evidence record, its exchange and the raw body (unknown ids raise `NotFoundError`) | The web layer may not import the adapters, but the evidence page must show what was sent and the escaped raw body | `pipeline/evidence_access.py` | `tests/e2e/web_review/test_review_pages.py` |
| C-WEB-3 | `pipeline/project_admin.AdminServices`: rule configuration, suppressions (same id as the REST API), baselines and comparison, snapshot export and import, user settings (byte-preserving TOML edits, secrets never leave the module) | The Rules, Suppressions and baseline, Snapshots and Settings pages need the REST behaviour without importing adapters, snapshot or API modules | `pipeline/project_admin.py` | `tests/e2e/web_more/**` |
| C-WEB-4 | HTML report: `report.html_report.display_path` (also the `display_path` filter of the report and the web pages) leaves the `uploads/<id>/` folder out of displayed input paths and locations; the manifest keeps the full path and hash. The summary's Verdicts table gives a row only to verdicts that occur and collapses the rest into one line, as the findings tables do; on a narrow window the contents list goes above the report (WCAG 1.4.10) | Reports of web uploads showed `uploads/8e81ab0a66fd3f99/refs.bib`; zero-count verdict rows buried the findings; at 390 px the contents list squeezed the report | `report/html_report.py`, `web/templates/report/_summary.html.j2`, `web/templates/report/_manifest.html.j2`, `web/static/css/citeproof.css`, `web/filters.py` | `tests/unit/report_html/test_verdict_collapse.py`, golden files regenerated |
| C-WEB-5 | Corrections page names the file of each correction's record and says that only corrections of `.bib` entries reach the corrected copy | An approved correction of a `.bbl` item looked like a `.bib` one and changed no file | `web/views_review.py`, `web/templates/pages/corrections.html.j2` | `tests/e2e/web_review/test_review_pages.py::test_each_correction_names_the_file_of_its_record` |
| C-WEB-6 | Module list: `IMPLEMENTED` lists the web modules and the two pipeline helpers; the `web` package docstring no longer says "Contract stub" | Every 1.0 module is listed as implemented | `tests/test_phase_gates.py`, `web/__init__.py` | `tests/test_phase_gates.py` |
| C-WEB-7 | `FindingRow.suppressed` (default 0): a summary finding whose issues were all suppressed is listed as "Only suppressed findings: ... (n)" instead of in the "No ..." sentence | A suppressed missing citation key was summarised as "no cited keys missing from the bibliography" | `report/html_report.py` | `tests/unit/report_html/test_verdict_collapse.py` |
| C-WEB-8 | The New check and Run the check again forms start with the offline box set from the user configuration (`AdminServices.offline_by_default`) | "Offline by default" in Settings had no effect on checks started from the web UI | `web/views.py` | `tests/e2e/web_more/test_snapshots_settings.py::test_offline_by_default_pre_checks_the_check_forms` |
| C-WEB-9 | `serve` lists the current folder as a project only when it holds a paper or is named with `--project-root` (`cli.serve.looks_like_project`) | Started from a home folder, the server listed it as an empty project | `cli/serve.py` | `tests/e2e/cli_admin/test_cache_engines_serve_cmd.py::test_serve_lists_the_current_folder_only_when_it_holds_a_paper` |
| C-DIST-1 | Per-user directories follow the operating system: an absolute `XDG_CONFIG_HOME`/`XDG_CACHE_HOME`/`XDG_DATA_HOME` wins everywhere; otherwise `~/.config`, `~/.cache`, `~/.local/share` (Linux), `~/Library/Application Support` and `~/Library/Caches` (macOS), `%APPDATA%` and `%LOCALAPPDATA%` (Windows). The pure rules are `config.userdirs.user_dirs`; the probes are in `adapters.platform`. `default_user_config_path`, `default_user_store_path` and `api.app.default_workspace` gain an optional keyword `system` | Native installs on macOS and Windows used Linux paths; on Windows `Path("/x").is_absolute()` is false, so XDG checks depended on the host | `config/userdirs.py`, `config/loader.py`, `adapters/platform.py`, `adapters/storage/sqlite.py`, `api/app.py` | `tests/unit/adapters_platform/` |
| C-DIST-2 | Inputs are opened with `adapters.platform.read_flags()` (`O_BINARY` on Windows; `O_NONBLOCK`/`O_NOFOLLOW`/`O_CLOEXEC` only where they exist); the sandbox runner looks resource-limit signals up by name | Windows has no `O_NONBLOCK` or `SIGXCPU` (the command-line tool failed at import), and without `O_BINARY` the C runtime translates CRLF, so a file would hash differently on Windows | `adapters/fs/inputs.py`, `adapters/sandbox/runner.py` | `tests/unit/adapters_platform/test_import_anywhere.py`, `test_platform.py::test_read_input_works_without_posix_flags` |
| C-DIST-3 | The web packages (FastAPI, Uvicorn, python-multipart) are base dependencies; the `api` extra remains as an alias. Test marker `posix` (skipped on Windows) for tests that need mode bits, symlinks or FIFOs; `.gitattributes` turns off line-ending conversion | `pipx install citeproof` must give `citeproof serve`; golden files contain deliberate CRLF bytes | `pyproject.toml`, `tests/support/pytest_plugin.py`, `.gitattributes` | `tests/unit/support/test_pytest_plugin.py` |
| C-DIST-4 | Sandbox per operating system: `Isolation` gains `sandbox-exec`, `job-object` and `timeout-only`; every run records `EngineInfo.detail["sandbox_level"]` (`os-sandbox`, `limits-only`, `none`); `SandboxRunner.isolation()` always returns a mode (official styles render under limits where no OS sandbox exists); `SandboxJob.untrusted` and `SandboxRunner.refusal`/`isolation_for` refuse a user `.bst` and the citeproc-py fallback below `os-sandbox` unless `--allow-unsandboxed-styles` / `sandbox.allow_unsandboxed_styles` (an accepted spelling of `sandbox.allow_unisolated`, `config.loader.KEY_ALIASES`) | Design decision of 2026-12-12 (distribution on every platform): rendering must work on macOS and Windows without weakening the protection against untrusted styles | `adapters/sandbox/*`, `render/{bibtex,pandoc,citeproc_py}.py`, `config/models.py`, `config/loader.py`, `cli/{check,render,engines}.py`, report templates | `tests/unit/sandbox_platforms/`, `tests/integration/sandbox/test_runner_contract.py`, `tests/e2e/cli_tools/test_render.py` |
| C-DIST-5 | A bibtex run with an official style records the style file as the output `style.bst` of its `RenderRun`; `pipeline.engines.recorded_bst_styles(entries, source)` reads them back (bytes must hash to the run's style hash; a name recorded with two files is ignored) and a replay's `StyleResolver(recorded_bst=...)` takes them before `kpsewhich` (`ResolvedStyle.location` = `render.styles.RECORDED_BST_LOCATION`). The `full_check` golden snapshot was re-recorded (golden `result_hash` then `f7492efc…`; later goldens differ) | A replay of a `.bst` snapshot gave another `result_hash` without TeX (the style became unavailable), so the standalone programs, installs on macOS and Windows and the CI install job could not reproduce a snapshot | `render/bibtex.py`, `render/styles.py`, `pipeline/engines.py`, `pipeline/orchestrator.py`, `tests/golden/full_check/` | `tests/integration/render_replay/test_recorded_styles.py` |
| C-DIST-6 | Replay engine comparison (`snapshot.replay.compare_engine`, `render.bibtex.compare_engines`) compares name and version only; the executable hash stays in `EngineInfo` | The same bibtex release has another binary on arm64 (the arm64 container image refused every snapshot recorded on x86_64) | `snapshot/replay.py`, `render/bibtex.py`, `.github/workflows/docker.yml`, `scripts/docker_smoke.py`, `docs/docker.md` | `tests/test_review_contracts.py::test_engine_comparison_for_render_replay`, `tests/integration/render_bibtex/test_engine.py::test_changed_executable_hash_alone_is_the_same_engine` |
| C-DIST-7 | The request guard accepts `Origin: null` when `Sec-Fetch-Site: same-origin` | Under `Referrer-Policy: no-referrer` browsers send `Origin: null` with the forms of the server's own pages, so every form of the web UI (New check, settings, approvals) answered 403 in a real browser, in every edition | `api/app.py` | `tests/e2e/api_core/test_app.py::test_cross_origin_state_changes_are_refused`, `tests/browser/test_web_ui_forms.py` |
| C-DIST-8 | Module list: `IMPLEMENTED` lists the distribution modules; release workflow tolerates a draft release created at the same moment by the Docker workflow; the release copy of `compose.yaml` uses the lower-case image name; the documentation links the release copy of `compose.yaml`; the browser edition prints finding counts as the command line does | Completeness of the module list; publishing and first-use fixes | `tests/test_phase_gates.py`, `.github/workflows/{release,docker,pages}.yml`, `scripts/build_site.py`, `site/browser/app.js`, `README.md` | `tests/test_phase_gates.py`, `tests/integration/site_build/`, `tests/unit/docker_image/` |
| C-H-R1 | Duplicates: two records whose identifier sets are disjoint cannot-link (`id.disjoint`) unless another record bridges them or a registry states identity; the pair is reported by CP-DUP-008. New entry check `coverage.citations_detectable` (CP-COV-002 precondition). CP-STYLE-005 drops `page_dash`; CP-CONS-005 runs only for `as-is` styles; consistency mixes report nothing on a tie; CP-CONS-008 needs a shared co-author | A preprint DOI and a published DOI were grouped through a copy without identifiers (cannot-link violation); several consistency and style findings were not true for the user | `core/duplicates/{linkage,engine}.py`, `core/consistency/*`, `core/rules/checks/{__init__,metadata,style}.py`, `data/rules/*.yaml` | `tests/unit/duplicates/test_disjoint_identifiers.py` |
| C-H-R2 | Duplicates: the verification's resolved work kind replaces the entry's own only when the verification has a best match; `dup.preprint_heuristic@1` never takes a record that names a journal or proceedings (not a preprint server) as the preprint side. Rules: new entry check `status.title_names_notice` (CP-STAT-007 precondition, 1.1.0); `status.superseded_preprint` 1.1.0 (no claim for an entry naming a published venue or already carrying the published DOI); `consistency.author_format_mix` 1.1.0 (a `.bib` is judged only with a style that prints given names as written); venues and name lists of uncertain printed references are not judged (CP-CONS-001/002/007 1.1.0); element symbols `Bi`/`Co`/`Re` before a hyphen are not judged (CP-CONS-003 1.1.0); a PDF numeric citation inside the printed numbering is not "missing" (CP-COV-001 1.1.0); `entry.style_token_ratio` ignores a positional numeric label (CP-STYLE-001 1.1.0); `group_facts(group, citations, records_by_id)` names printed members by label (or author and year) and identical names by position | A journal article with a wrong arXiv DOI was called a preprint of its own copies; erratum citations were told they resolve to a notice; publishers, report institutions and garbled printed venues were called abbreviated venues; abbreviating styles were told their .bib mixes initials and full names; a reference the PDF extractor did not separate was called a missing citation; a reordered entry was reported as rendered differently; duplicate messages named two printed copies by one logical key | `core/duplicates/{linkage,relations}.py`, `core/consistency/{abbreviations,authors,capitalization,coverage}.py`, `core/rules/context.py`, `core/rules/checks/{consistency,status,style}.py`, `data/rules/*.yaml` | `tests/unit/duplicates/test_wrong_version_identifier.py`, `tests/unit/rulepack_metadata_status/test_status_pack.py`, `tests/unit/consistency/*`, `tests/unit/rules_engine/test_context.py`, `tests/integration/style_compare/test_checks.py` |
| C-H-L1 | `Resolution.version_tied: tuple[MatchResult, ...] = ()` (the MATCHes of the other version class that make the result ambiguous under `resolve.version_tie@1`, now `@2`, see C-H-L2); `may_stop_search` ignores a version tie. `verdict.policy.Difference.not_a_defect: str \| None = None` (an extraction artefact of a typeset entry, `verdict.rendered_text@1`, kept in the trace and never reported). New exported helpers: `constraints.title_contained`, `title_numbers_differ`, `locators_conflict`; `policy.venue_written_form`, `version_conflict`; `openalex.mixed_versions` | Links and corrections must name exactly the cited work and version (VERIFICATION_PROTOCOL.md 2.2, 12.2, 12.3, 13 A13 to A18, 14.1, 14.3). Both fields are defaulted; no stage contract changes, and a version tie does not change the query plan | `core/matching/resolver.py`, `core/matching/constraints.py`, `core/verdict/policy.py`, `providers/openalex.py` | `tests/unit/verdict/test_precision_abstentions.py`, `tests/unit/providers_openalex/test_openalex.py::test_mixed_versions` |
| C-H-L2 | `VerificationResult` validator: an `AMBIGUOUS` result whose trace has an `ambiguity` step `resolve.version_tie@...` with result `ambiguous` may have its second MATCH in the best candidate's own work cluster (another candidate id). `resolve.version_tie@2` (same cluster or version-related), `verdict.same_version_values@1` (adopted set restricted to the best's version class), `verdict.venue_unconfirmed@1` (no link when the printed venue shares nothing with any matched record's venue), `hybrid.scope@1`, `hybrid.sides@1`, `HYBRID_MIN_AUTHORS = 2` and the H2 record kinds; an entry of version class `any` keeps the strongest MATCH in `resolve.best@1` | An aggregator record that carries the arXiv id and the published DOI puts both versions of a work in one cluster; the earlier rule (different clusters only) could not express that tie, and the published version's DOI and venue were proposed for references to the preprint. Hybrid suspicions were raised on books, theses and single-author references with a wrong author (VERIFICATION_PROTOCOL.md 4, 7.1 row 5, 12.1, 12.3, 13 A19 and A20, 14.1, 17.2). No field is added; results of other verdicts are unchanged | `model/verdict.py`, `core/matching/resolver.py`, `core/verdict/policy.py`, `core/verdict/signals.py` | `tests/unit/verdict/test_precision_abstentions.py`, `tests/unit/verdict/test_signals.py`, `tests/unit/matching/test_resolver.py` |
| C-H-L3 | `verdict.policy.Difference.aggregator_only: bool = False` (a value only an aggregator record holds, `verdict.aggregator_values@1`); new exported constants `policy.AGGREGATOR_PROVIDERS`, `AGGREGATOR_RULE`, `PLATFORM_VENUE_FLAG` (equal to `providers.openalex.PLATFORM_VENUE_FLAG`, the record flag `openalex.platform_venue`), `resolver.VERSION_FIELDS`, `comparators.CORPORATE_WORDS`. Rules: `resolve.version_tie@3`, `venue.written_form@2`, `openalex.repository_location@1`, `authors.corporate_split@1`; `verdict.rendered_text@1` also covers a venue cut short by the extractor | OpenAlex's repository copies, e-book platforms, successor journal names, parsed display names and deposit years were proposed as corrections and made genuine references `METADATA_MISMATCH`; a version tie was missed when the records only spelled an author differently (VERIFICATION_PROTOCOL.md 8.2, 12.2, 12.3, 13 A18 and A20 to A22, 14.1, 14.3, 14.4). No model or stage contract changes; the OpenAlex mapping reads the work's locations (evidence `json_paths` change for works with a repository primary location) | `core/verdict/policy.py`, `core/matching/resolver.py`, `core/matching/comparators.py`, `providers/openalex.py` | `tests/unit/verdict/test_precision_sources.py`, `tests/unit/providers_openalex/test_openalex.py` |
| C-H-L4 | `verdict.policy.Difference.record_value` (a string or `None`, default `None`; the record's value even when it may not be adopted) and `Difference.defect_rule: str = RENDERED_RULE` (the rule that found a difference to be no defect, traced instead of `verdict.rendered_text@1`); new exported constants `policy.READING_RULE`, `DEHYPHENATION_REASON`, `BOOK_SERIES_RULE`, `NOTICE_TYPE_RULE`, `TITLE_PUNCTUATION_RULE`, `REPOSITORY_COPY_RULE`, `ET_AL_MIN_NAMES`. Rules: `verdict.reading_alternative@1`, `verdict.book_series@1`, `verdict.notice_type@1`, `title.punctuation@1`, `verdict.repository_copy@1`; `verdict.rendered_text@1` also covers author lists printed with "et al." and short printed values | Line-break hyphens of typeset text, a book's series, errata filed as journal articles, punctuation-only title differences and repository copies made genuine references `METADATA_MISMATCH` or linked another deposit (VERIFICATION_PROTOCOL.md 3, 13 A18 and A23 to A25, 14.3). No model or stage contract changes | `core/verdict/policy.py` | `tests/unit/verdict/test_precision_typeset.py` |
| C-H-F1 | `RateLimitPolicy.budget_scope: Literal["all", "list"] = "all"` and `RateHeaderRule.meaning` value `cost`; `GateState.budget_exhausted` becomes a read-only property (budget spent on the current UTC day); `RateLimitedTransport(..., ledger=)` and the `BudgetLedger` protocol (`DailyUsage` extends it; `MemoryDailyUsage` and `DailyUsageStore` implement it); user store migration 3 (`provider_budget_spent`). `search.no_candidate` may be emitted MODERATE (`signal.title_markup@1`) | The OpenAlex budget refusal blocked the free DOI singletons for the rest of the run (labelled `rate_limited`); a genuine paper with a typo DOI and a math title was one OpenAlex answer away from `LIKELY_FABRICATED`. All new fields are defaulted | `providers/base.py`, `providers/openalex.py`, `adapters/http/{ratelimit,retry}.py`, `adapters/storage/{sqlite,usage_store}.py`, `pipeline/wiring.py`, `core/verdict/signals.py` | `tests/unit/http_transport/test_budget_scope.py`, `tests/unit/verdict/test_fabrication_reachability.py` |
| C-H-P1 | `model.rules_context.ProviderFacts` gains `years: tuple[int, ...] = ()` (every year of the record: issued, print, online, volume year) and `authors_corporate_only: bool = False`; `EntryFacts` gains `authors_corporate_only: bool = False`. New comparator level `uncertain` (`comparators.UNCERTAIN`, weight 0) for `venue.equivalence@1` and the authors comparator. `core.normalize.venues`: `EquivalenceVia` drops `core_subset` and gains `core_equal`; new `venues_core_subset`, `is_entry_series`, `SERIES_CONTAINER_FLAG` (record flag `crossref.series_container`). `core.normalize.names`: `corporate_only`, `authors_comparable`. New check `metadata.year_differs` (CP-META-004 1.1.0), `metadata.field_differs` 1.2.0. Rules: `authors.corporate_vs_persons@1`, `resolve.aggregator_identifier@1`, `resolve.aggregator_doi_version@1`, `verdict.book_author_order@1`, `verdict.merged_versions@1`; `verdict.book_series@1` covers chapters; `version.class@1` treats a report as another version; `report.csv` `matched_work` names the DOI of a Crossref or DataCite best match | A word subset made different journals one venue; an LNCS chapter was told its booktitle is the series; a collaboration paper got 937 author warnings; an aggregator DOI of a 1988 reprint was linked to a 1986 chapter; a print-year was called wrong; an aggregator's placeholder issue was reported; two editions shared a cluster and a book's author order was corrected from one record; an OpenAlex work merging preprint and proceedings was certified (VERIFICATION_PROTOCOL.md 1.3, 8.2, 8.3, 8.8, 10.2, 12.3, 13 A24 and A26 to A28). New fields are defaulted | `model/rules_context.py`, `core/normalize/{venues,names,pages}.py`, `core/matching/{comparators,constraints,resolver}.py`, `core/verdict/policy.py`, `core/rules/{context.py,checks/metadata.py}`, `core/duplicates/linkage.py`, `core/refparse/{authors,numeric}.py`, `providers/crossref.py`, `report/csv_report.py`, `data/rules/metadata-accuracy.yaml` | `tests/unit/verdict/test_wrong_statement_regressions.py`, `tests/unit/normalize_fields/test_venues.py`, `tests/unit/providers_crossref/test_crossref.py`, `tests/unit/rulepack_metadata_status/test_metadata_pack.py`, `tests/unit/refparse/test_field_guards.py`, `tests/unit/duplicates/test_relations.py` |
| C-H-E3 | New reason codes `outside_clip_path` and `container_role_uncertain` (append-only registry). `extract.pdf.layout.layout_page(..., document_gutter: Gutter \| None = None)`; new public `extract.pdf.chars.is_hidden` | Text clipped away by an included figure was read as page text and produced citations printed nowhere; a short band on a column page was read across both columns; series, publishers, schools and institutions were read into titles or as journals at HIGH (section 13 items 4 and 5). New parameters are defaulted; `RawPdf` still holds every glyph | `adapters/pdf/plumber.py`, `extract/pdf/{chars,layout}.py`, `core/refparse/{numeric,reasons}.py` | `tests/integration/pdf_adapters/test_clipping.py`, `tests/unit/pdf_layout/test_layout.py`, `tests/unit/refparse/test_imprints_and_series.py` |
| C-H-E2 | New reason code `math_symbol_glyph` (append-only registry). `extract.pdf.citations.find_citations(..., numbers: Mapping[int, int] \| None = None)`; `SplitConfig.opening_pct: int = 90`; `SectionConfig.heading_style_body_pct: int = 10`; new public `selfcheck.is_symbol_font` and `splitter.AUTHOR_DATE_OPENING_RE` | Fields read at HIGH were wrong (math glyphs, merged two-column fragments, colon titles read as names, caseless-script name lists, joined compounds), citations linked to the wrong entry when the printed numbering skipped, and page numbers or section ends cut entries (section 13 item 4). All new parameters are defaulted; no model or stage contract changes | `core/refparse/{numeric,authors,reasons}.py`, `extract/pdf/{citations,joiner,layout,sections,selfcheck,splitter}.py` | `tests/unit/refparse/test_boundary_abstentions.py`, `tests/unit/pdf_refs/test_extract_abstentions.py`, `tests/unit/pdf_refs/{test_joiner,test_splitter}.py`, `tests/unit/pdf_layout/{test_layout,test_sections}.py` |
| C-BENCH-1 | The root `pyproject.toml` declares `[tool.uv.workspace] members = ["bench"]`; `uv.lock` gains the `citeproof-bench` workspace package and no third-party package. The benchmark harness is never part of the `citeproof` wheel or sdist | EVALUATION.md §8: `bench/` is a uv workspace member with its own command `citeproof-bench` | `pyproject.toml`, `uv.lock` | `tests/test_architecture.py::test_bench_declared_dependencies_exclude_forbidden`, `::test_bench_sources_import_nothing_forbidden`, `::test_citeproof_never_imports_the_bench`, `::test_resolved_environment_excludes_forbidden` |
| C-BENCH-2 | `model.base.check_deterministic_text`: a slash directly after a closing bracket is not the start of a host path, and `0x...` directly after a slash is part of an identifier, not an object address. Paths after `(`, a space, `=` or the start of the text and `at 0x7f...` are still rejected | The registered DOIs `10.36721/pjps/30/3(special)/03.06.2017/...` and `10.1553/0x0031aefb` in a trace or constraint detail aborted the whole run with exit 70 | `model/base.py` | `tests/unit/test_deterministic_text_doi.py` |
| C-BENCH-3 | `RESULT_SORT_KEYS["suggestions"]` ends with the proposed text (`None` last), the page reason and the full location, the same identity `report.suggestions` merges on. Collections that were valid before sort as before | One finding with several proposed values for one printed reference gave suggestions with equal keys, and the result was rejected (exit 70 on 27 PDF partitions) | `model/manifest.py` | `tests/unit/test_suggestion_unique_key.py` |
| C-BENCH-4 | Benchmark bookkeeping: the architecture tests also check the benchmark harness (declared dependencies, imports, and that `citeproof` never imports `citeproof_bench`). EVALUATION.md gains §2.15 (built corpus), §5.7 (recorded evidence) and §13 (results); no target of §10 changed | Completeness of the module list; FR-350 to FR-353 | `tests/test_architecture.py`, `EVALUATION.md` | `tests/test_architecture.py` |
| C-HC-1 | `CiteProofConfig.stable_json()` (and so `config_hash()`) sets every `SecretStr` field to `null` before hashing: neither the contact email, nor an API key, nor their presence enters `config_hash`, `RunManifest.config_hash`, `KeyMigrationMap.config_hash` (part of `result_hash`) or any export. `Credential.carries_secret` (a template without `{value}` is a fixed public companion value sent only when the slot is configured, never redacted); PubMed's `tool` moves from the public params to such a companion credential, so its request fingerprint and sanitized URL no longer depend on a configured email. Configs without secrets keep their hash; no golden value changed. Compatibility: a PubMed exchange recorded by an earlier build with a contact email configured has a fingerprint that includes `tool=CiteProof`; it no longer matches, so a strict replay of such an old snapshot reports that PubMed lookup as missing (`pubmed@1` is kept, because exchanges recorded without an email, and every golden snapshot, still match). Record the snapshot again to replay it | The result hash and the key-migration map differed between runs with and without credentials over the same evidence, and a PubMed lookup recorded with an email could not be replayed without one | `config/models.py`, `providers/transport.py`, `providers/pubmed.py`, `adapters/http/httpx_transport.py`, `adapters/browser/fetch.py` | `tests/integration/credentials_hash/test_credentials_hash.py`, `tests/e2e/cli_core/test_replay_credentials.py`, `tests/test_contracts.py::test_config_hash_ignores_secrets_and_their_presence`, `tests/unit/providers_pubmed/test_pubmed.py::test_tool_and_email_only_with_a_configured_contact_email`, `tests/unit/http_transport/test_httpx_transport.py::test_companion_value_travels_with_its_credential_and_is_not_redacted` |
| C-MU-1 | Per-person workspaces on a shared server: `ApiSettings.users_file`, `private_sessions`, `share_projects`, `secure_cookies`, `session_days` and the property `tenancy_mode`; new modules `pipeline.tenancy` (`Tenancy`, `Tenant`, `TenancyMode`) and `adapters.accounts` (users file, scrypt hashes, private-session folders); `api.app.get_services` and `web.views.services_of` return the services of the request's person (`request.state.services`); new CLI module `users` (`users add\|list\|remove`, `serve-cleanup`). The config key `serve.users_file` is not added (the config models belong to another package); `--users` and `CITEPROOF_SERVE_USERS` name the file | With `--host 0.0.0.0 --token`, everyone who knew the token saw every project, run, snapshot and piece of evidence | `api/app.py`, `web/views.py`, `cli/serve.py`, `cli/users.py`, `cli/app.py`, `pipeline/tenancy.py`, `adapters/accounts.py` | `tests/unit/serve_accounts/test_accounts.py`, `tests/e2e/multiuser/test_isolation.py`, `tests/e2e/multiuser/test_cli_users.py` |
| C-MU-2 | Hardening of shared servers: `RunEnvironment.dataset_store`, `queue_owner`, `queue_limit`; `Runtime.dataset_conn` and `build_wiring(dataset_conn=...)` (a read-only connection to the operator's installed datasets); `QueuedRun.owner`, `service_impl.QueueFullError` (code `queue_full`, HTTP `429`); `Account.folder_id` and the users-file key `folder` (random per account; `users add --reuse-folder ID`), `adapters.accounts.legacy_account_id` replaces `account_id`; signed private-session cookies (`session_key`, `sign_session`, `signed_session_id`); `private_folder` (`0700`); `Tenancy.services_for` keys its cache by the administrator flag; the queue page drops `QueueState.running` when it is someone else's run. Results, hashes and goldens are unchanged | A demoted administrator kept the shared folders; a reused name inherited the old account's data; a client could choose a private-session id (session fixation); private workspaces were readable by other local users; the queue page named another person's running check; one person could fill the shared queue; per-person runs could not see the installed Retraction Watch index | `pipeline/tenancy.py`, `adapters/accounts.py`, `adapters/storage/dataset_index.py`, `pipeline/service_impl.py`, `pipeline/orchestrator.py`, `pipeline/wiring.py`, `api/app.py`, `web/views.py`, `cli/users.py`, `cli/serve.py` | `tests/unit/serve_accounts/test_accounts.py`, `tests/unit/serve_accounts/test_tenant_datasets.py`, `tests/e2e/multiuser/test_isolation.py`, `tests/e2e/multiuser/test_cli_users.py` |
| C-MU-3 | Workspace lifetime and "Delete my checks now": `ApiSettings.session_hours` and `session_lifetime`, `MAX_SESSION_HOURS`; `Tenancy(lifetime=)`, `Tenancy.sweep`, `sweep_due`, `delete_workspace`, `WorkspaceDeletion`, `tenancy.EXPOSED_SESSION_HOURS`, `lifetime_text`, `session_touch_interval`; `RunWorker.busy_owners` and `closing`, `service_impl.WorkspaceBusyError` (code `workspace_busy`, HTTP `409`); `accounts.expired(lifetime=)` and `session_folder`; the app sweeps on requests and on a timer; new route `DELETE /api/v1/workspace` (`WorkspaceDeletedView`) and web module `views_workspace` (`/workspace/delete`, `/workspace/deleted`); `Shell.can_delete_workspace` and `workspace_note`; `serve --session-hours` (default 2 on another address with private sessions), `serve-cleanup --older-than-hours`; a server on a loopback address also answers the `--allowed-host` names (a reverse proxy on the same machine), and with `--secure-cookies` a plain HTTP request is taken as the HTTPS request made to the proxy when checking `Origin`; new `deploy/` folder (nginx site, `docker run` script, systemd unit, cleanup job). Results, hashes and goldens are unchanged | A hosted server kept every private workspace for 90 days, nobody could erase their own work, and there was no tested way to run the server behind nginx | `api/app.py`, `api/routes/system.py`, `web/views.py`, `web/views_workspace.py`, `pipeline/tenancy.py`, `pipeline/service_impl.py`, `adapters/accounts.py`, `cli/serve.py`, `cli/users.py`, `deploy/**` | `tests/e2e/multiuser/test_workspace_privacy.py`, `tests/e2e/multiuser/test_cli_users.py`, `tests/unit/serve_accounts/test_accounts.py`, `tests/unit/deploy/test_deploy_files.py` |
| C-UI-1 | Visual system replaced (section 19): `citeproof.css` holds colour, type and shape tokens on `:root` and the shared components; `app.css` uses the tokens only; new `web/static/css/fonts.css` and `web/static/fonts/` (Archivo, JetBrains Mono, SIL OFL 1.1, SHA-256 in `FONTS.md`) are loaded by the web pages only. New macros in `_macros/ui.html.j2`: `chip`, `numbers_board`, `primary_action`, `none_line`, `button_link`, `breadcrumbs`, `tabs`, `data_table`; `badge` gains an optional `state`. The run overview and the report summary gain the numbers board, the sentence, a single primary action chosen by the worst finding and the folded "None:" lines, computed once in `report.html_report` (`board_rows`, `headline`, `primary_action`, `fold_findings`; `ReportView.board`, `.headline`, `.primary`) and reused by `web/overview.py`. Every footer (web, report, site, browser edition) and `citeproof --version` end with the closing line; the report gains a generator-id `<meta>` element (`report/build_info.py`) and print rules (`report/print.css.j2`). `scripts/check_contrast.py` resolves `var()` against `:root` and checks text inside a coloured field (a selector whose ancestor declares both a text colour and a background, such as the app bar) against that field. The documentation site's header links (`docs/site/assets/site.css`) are white on the graphite bar and its severity chips read Error / Warning / Info. JSON, CSV, SARIF and `result_hash` are unchanged. The HTML report differs in its embedded stylesheet and CSP hash and in its visible summary: the numbers board, the sentence, the primary action, the folded "None:" lines, the footer line and the generator-id `<meta>` element | The project adopted the "Swiss timetable" layout with the modern palette | `web/static/**`, `web/templates/base.html.j2`, `web/templates/pages/**`, `web/templates/report/_summary.html.j2`, `web/templates/report/print.css.j2`, `web/templates/_macros/ui.html.j2`, `web/overview.py`, `web/views.py`, `report/html_report.py`, `report/build_info.py`, `cli/app.py`, `scripts/check_contrast.py`, `scripts/build_site.py`, `scripts/build_browser_bundle.py`, `docs/site/**`, `site/browser/**` | `tests/unit/report_html/test_visual_system.py`, `tests/unit/report_html/test_ui_macros.py`, `tests/unit/report_html/test_overview.py`, `tests/e2e/web_core/test_overview.py`, `tests/e2e/web_a11y/test_css.py`, `tests/e2e/web_a11y/test_fonts.py`, `tests/e2e/web_core/test_static_checks.py`, `tests/unit/cli_banner/`, golden HTML files regenerated |
