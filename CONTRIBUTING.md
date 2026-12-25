# Contributing to CiteProof

Thank you for your interest in CiteProof. This guide explains how the code is organised, how to
set up a development environment, which rules every change must follow, and how to add a
provider, a rule or a citation style.

CiteProof is a deterministic, rule-based static-analysis tool for bibliographies. It verifies
references against authoritative registries (Crossref, DataCite, OpenAlex, DBLP, arXiv,
Semantic Scholar, PubMed, Europe PMC, doi.org/ra, Retraction Watch), grades how likely a
reference is to be fabricated, proposes evidence-backed BibTeX corrections, renders official
citation styles in a sandbox and compares them with the manuscript, detects duplicates and
manuscript-wide inconsistencies, and reports results as JSON, CSV, SARIF, HTML and BibTeX.

## Documents

Read these before a larger change. Where they disagree, the earlier one wins:

1. [`docs/SPEC.md`](docs/SPEC.md): the product specification.
2. [`ARCHITECTURE.md`](ARCHITECTURE.md): layers, data model, pipeline, providers, evidence,
   caching, snapshots, determinism, sandbox, PDF extraction, privacy, configuration, errors,
   API, UI, CLI, storage and the architecture decision records. Its names for models, modules,
   verdicts, rule categories and CLI commands are binding.
3. The code contracts in `src/citeproof/` (`model/`, `providers/base.py`,
   `providers/transport.py`, `pipeline/stages/*`, `config/models.py`, `errors.py`). Where prose
   and validators disagree, the validators win.
4. [`VERIFICATION_PROTOCOL.md`](VERIFICATION_PROTOCOL.md) (signals, provider relevance, the
   verdict decision table) and [`RULE_SPECIFICATION.md`](RULE_SPECIFICATION.md) (rule schema,
   check functions, the rule id catalogue).
5. [`REQUIREMENTS.md`](REQUIREMENTS.md) (numbered requirements with acceptance criteria),
   [`EVALUATION.md`](EVALUATION.md) (benchmark, metrics, release targets) and
   [`docs/STATISTICS.md`](docs/STATISTICS.md) (the metric catalogue).
6. [`docs/research/`](docs/research/00-SUMMARY.md): background notes on registry APIs,
   extraction, rendering, SARIF and record linkage. Start with `00-SUMMARY.md`. The design
   decisions in `REQUIREMENTS.md` section 2 override the notes: GROBID, the "claims" extra and
   everything based on machine learning are not used.

If a contract turns out to be wrong, make the smallest change that fixes it, keep the test
suite green, add a regression test and record the change in `ARCHITECTURE.md` section 27.1.

## Setup

CiteProof needs Python 3.12 or later and uses [uv](https://docs.astral.sh/uv/). The virtual
environment lives in `.venv/`.

```bash
uv sync --extra dev --extra api --extra pandoc --extra server   # create or update .venv from uv.lock
.venv/bin/citeproof --help
```

Optional tools: TeX Live (for `.bst` rendering), bubblewrap at `/usr/bin/bwrap` (the Linux
sandbox) and pandoc. Tests that need them skip themselves when the tool is missing.

## Commands

```bash
.venv/bin/pytest                                 # full offline suite (network tests skipped)
.venv/bin/pytest -m "tex or sandbox"             # needs TeX Live and bubblewrap
CITEPROOF_REQUIRE_ENGINES=1 .venv/bin/pytest     # engine tests fail instead of skipping
CITEPROOF_LIVE=1 .venv/bin/pytest -m network     # live registry tests (opt-in, real APIs)
CITEPROOF_UPDATE_GOLDEN=1 .venv/bin/pytest tests/golden/<scenario>   # rewrite golden files
CITEPROOF_BENCH=1 .venv/bin/pytest -m benchmark  # evaluation runs
.venv/bin/ruff check src tests                   # lint
.venv/bin/ruff format src tests                  # format (--check to verify only)
.venv/bin/mypy src                               # strict type check
scripts/ci.sh                                    # lint, format check, mypy and the default tiers
```

Change dependencies with `uv add` and `uv lock`. Libraries that affect output are pinned
exactly (`==`) and recorded in every `RunManifest`; infrastructure libraries use ranges
(ADR-015). A test checks that the pins, `uv.lock` and the installed environment agree.

## Test tiers

```text
tests/
  conftest.py            markers, environment switches, hypothesis profiles
  support/               fixture loader, provider conformance suite, golden helpers, processes
  test_architecture.py   layering, purity, forbidden dependencies, lock agreement
  test_contracts.py      model invariants
  test_review_contracts.py   one regression test per architecture review finding
  test_builtin_rules.py  rule files equal the RULE_SPECIFICATION.md section 15 catalogue
  test_metrics_contract.py   statistics output models (docs/STATISTICS.md)
  test_phase_gates.py    implemented versus planned modules, provider rule agreement
  unit/<area>/           one module against hand-made inputs; fast
  property/<area>/       hypothesis properties (determinism, idempotence, order independence)
  integration/<area>/    real SQLite, file system, sandbox, TeX, pandoc
  golden/<scenario>/     committed inputs, snapshot and expected output bytes
  e2e/<area>/            the CLI as a subprocess, the API and web pages through TestClient
  live/<area>/           real registries; opt-in with CITEPROOF_LIVE=1
  browser/               the browser edition in headless Chrome (needs a built bundle)
  fixtures/<area>/       recorded HTTP answers, .bib/.tex/.bbl/.pdf corpora, configurations
```

Environment switches (see `tests/support/pytest_plugin.py`):

| Variable | Effect |
|---|---|
| `CITEPROOF_LIVE=1` | run `network` tests; skipped otherwise |
| `CITEPROOF_BENCH=1` | run `benchmark` tests; skipped otherwise |
| `CITEPROOF_REQUIRE_ENGINES=1` | a `tex`/`sandbox`/`pandoc` test whose engine is missing fails instead of skipping |
| `CITEPROOF_UPDATE_GOLDEN=1` | the golden helpers rewrite expected files |
| `HYPOTHESIS_PROFILE=ci\|dev` | `ci` (default) is derandomized and database-free; `dev` explores with random seeds |

Every test that would talk to a registry runs against recorded responses through an injected
`Transport` (`FixtureTransport` or `ReplayTransport`); the same test never switches to the
network. Live tests are separate functions under `tests/live/`, marked `network`. They check
tri-state invariants and drift only, never volatile metadata values, respect provider pacing,
send at most a handful of requests per provider and use a contact email only if you configured
one. Continuous integration never needs them.

### Provider fixtures

Recorded answers live in `tests/fixtures/http/<provider>/<case>/`:

| File | Content |
|---|---|
| `request.json` | method, sanitized URL, public parameters and headers, body SHA-256, the expected `request_fingerprint` and the queries sent |
| `response.json` | `{status, headers, body_file}` (allow-listed, lower-case, sorted headers) or `{transport_error: <reason>}`, or a list of these for sequences such as 503 then 200 |
| `body.*` | the raw body bytes |
| `NOTE.md` | where and when it was recorded, and the `not_found_rule` it confirms, if any |

`tests/support/http_fixtures.py` checks that the provider's rebuilt request has the recorded
fingerprint, so a changed request shape fails loudly. Record new fixtures with
`CITEPROOF_LIVE=1 .venv/bin/python scripts/record_fixtures.py`; it uses the real stack and
writes sanitized files, so credentials never appear. Failure cases (429, 5xx, timeout,
anti-bot, schema drift) are derived from real recordings and marked `synthetic: true` in
`NOTE.md`. `tests/support/provider_conformance.py` is the shared suite every provider runs over
its fixtures: the tri-state mapping, no `NOT_FOUND` for 429/5xx/401/403/3xx/202/timeouts,
evidence for every lookup, sorted relations, allow-listed headers, no clock reads and identical
output across two invocations.

### Golden files

`tests/golden/<scenario>/expected/` holds exact output bytes. The committed inputs and
snapshot, the fixed `as_of` date and an injected clock make every byte reproducible; exports
leave out volatile and private fields, so nothing is masked. Rewrite them with
`CITEPROOF_UPDATE_GOLDEN=1`, review the diff, and explain every golden change in the change
description. A change that only affects presentation (for example the HTML report footer) must
leave every verdict, issue, correction, `result_hash` and JSON golden unchanged.

### Determinism tests

`tests/support/processes.py` computes each golden scenario's `result_hash` and exports in fresh
interpreters under several `PYTHONHASHSEED` values; they must be equal. A recorded run replayed
offline, and a snapshot exported, imported into a fresh store and replayed, must give the same
`result_hash`. Hashes are compared within one Python minor version.

## Repository layout

```text
src/citeproof/
  model/        frozen pydantic v2 models, enums, canonical JSON, rule schema and context
  config/       configuration models, config hash, RunOptions; loader.py is the only I/O here
  errors.py     error taxonomy and exit codes
  core/         pure core: refparse, normalize, compare, matching, verdict, duplicates,
                consistency, rules (+ checks/), corrections, stats, hashing, diagnostics
  formats/      pure codecs: bibtex, bbl, latex (scanner, aux, bcf, keymigrate), detect
  extract/pdf/  rule-based layout, reading order, splitting and citations over RawPdf
  report/       pure Report -> bytes (json, csv, sarif + validator, html, diff)
  providers/    provider and transport ports, per-registry mapping (pure given a Transport)
  adapters/     all I/O: http, storage (SQLite), file system, sandbox, PDF readers, clock
  render/       style engines: bibtex in the sandbox, pandoc, citeproc-py
  snapshot/     recorder, deterministic bundles, replay transport
  plugins.py    entry-point discovery (sorted, returns a PluginSet)
  pipeline/     RunContext, stages/ (typed In/Out), orchestrator, services
  cli/ api/ web/  delivery; api and web call pipeline.services only
  data/         rules, metrics, schemas, CSL styles, venues, word lists, verification tables
bench/          the benchmark harness (never part of the citeproof package)
scripts/        build, release, fixture recording and check scripts
```

Imports go downward only, from the delivery layer to the models, and the order inside `core`
is acyclic. `tests/test_architecture.py` enforces both (`ALLOWED_INTERNAL`, `CORE_ALLOWED`).
Relative imports are not allowed. Modules marked as planned keep a `PLANNED` docstring until
they are built; `tests/test_phase_gates.py` lists them.

## Rules every change follows

### No AI or machine learning at runtime

CiteProof never calls a language model or any other AI service. There are no LLMs,
embeddings, NLI, neural or CRF models, vector stores or learned record linkage. Forbidden
packages include GROBID clients, CERMINE, AnyStyle, PyMuPDF/pymupdf4llm, refextract, unidecode
(use `anyascii`), torch, transformers, scikit-learn, scipy, splink, dedupe, spacy and nltk.
`tests/test_architecture.py` checks imports, declared dependencies, the installed environment
and `uv.lock`. Fellegi–Sunter linkage uses fixed, configured integer weights only.

### Determinism

The same inputs, configuration, software versions, evidence snapshot and project state give the
same `result_hash` and byte-identical exports.

- The pure layers (`model`, `config` except `loader.py`, `core`, `formats`, `extract`,
  `report`, `providers`) do no I/O: no `os`, `sys`, `io`, `time`, `random`, `uuid`,
  `subprocess`, `sqlite3`, `httpx`, `pdfplumber`, `pypdfium2`, threading, `open()`, `.now()`,
  `.read_text()` and so on (the full list is in `ARCHITECTURE.md` section 3.1). They receive
  text, bytes, `RawPdf`, configuration sections, `as_of_date`, transports and dataset indexes
  as arguments. I/O, clocks (`adapters.clock`) and subprocesses live in `adapters`.
- No clock, randomness, environment, `id()`/`hash()` or unsorted set iteration in pure code.
  Time-dependent logic uses `as_of_date` (`ctx.as_of_year`), which is a run input.
- Serialize with `model.base.canonical_dumps` (sorted keys, compact, no NaN, trailing newline).
  Timestamps, durations and host data are volatile fields, excluded from hashes by
  `stable_jsonable`; secrets are private and dropped by `export_jsonable`.
- Every emitted collection is sorted by an explicit total key (`RESULT_SORT_KEYS`,
  `issue_sort_key`). Round PDF coordinates to centipoints before sorting. Scores use integer
  milli-bit weights and 6-decimal rounding; metrics use exact rationals with ROUND_HALF_EVEN
  strings. Concurrency never decides order.
- Never enable pdfminer `LAParams`: layout analysis is not deterministic.
- No `str(exc)` or engine free text in hashed fields: use the `core.diagnostics` templates and
  `DeterministicText`.
- Do not change the domain-separation constants in `core/hashing.py` or their test; stable ids
  depend on them.

### Evidence only

No bibliographic value is generated or inferred without external evidence. Every correction
(`FieldDiff`) references evidence or a rule id, and automatic fixes take their values only from
`evidence.*`.

### Never "fabricated" because nothing was found

Provider outcomes are tri-state: `found`, `not_found`, `unavailable`. 429, 5xx, timeouts,
authentication errors, redirects and anti-bot pages are `unavailable`, never `not_found`. Check
the DOI registration agency (doi.org/ra) before concluding that a DOI does not exist.
`LIKELY_FABRICATED` needs strong signals from at least two independent groups (at least one of
them not `search`) and enough reachable relevant registries; the `VerificationResult` validator
enforces this. Use the graded verdicts in `model.enums.Verdict`.

### Privacy and local-first

Only an `OutboundQuery` leaves the machine: one DOI (other identifier types only as configured),
or a title with up to 10 surnames and a year. Never manuscript text, raw reference strings,
venues or abstracts. `PrivacyPolicy.violations()` is applied when requests are planned and again
by `PrivacyGuardTransport`. The contact email and API keys come only from user configuration or
environment variables (`SecretStr`, no defaults, never logged, hashed or sent unless
configured). No telemetry and no update checks.

### Never fake output

A missing engine, provider or dataset reports `unavailable` with a reason. No placeholder
results, simulated verification or hard-coded demo data in production code. Test fixtures live
under `tests/` only.

### Preserve user files

Never delete entries, never silently substitute another publication, never drop unresolved
references. Writing is byte-preserving: original keys, comments, macros, custom fields, brace
protection and crossrefs stay as they were. Key migration in `.tex` files is parser-based and a
dry run by default, and `--dry-run` writes no project files or project state.

## Coding conventions

- Models are frozen pydantic v2 classes that subclass `CPModel`. Use sorted tuples
  (`SortedStrs`) instead of sets. Validators enforce invariants; do not bypass them with
  `model_construct`.
- Regular expressions supplied by rules use google-re2 (`re2`) and are compiled when the rules
  are loaded.
- mypy strict, ruff with a line length of 110, absolute imports, and a module docstring in every
  module.
- Code, docstrings, comments, command-line help, templates, fixtures and documents describe the
  software and its behaviour in plain terms.

## How to add a provider

1. Subclass `Provider` (or `DatasetProvider`) from `providers/base.py` in
   `providers/<name>.py`. Declare `name`, `adapter_version` and `capabilities()` (role, rate
   limits, `search_fields`, `max_batch`, licence).
2. Build requests from `OutboundQuery` only. Map responses to a `ProviderCall` with `Evidence`
   through `exchange_for_response` and `exchange_for_error`.
3. Use `default_http_outcome()`. Declare `NOT_FOUND` only for a documented response, with a
   versioned `not_found_rule` (for example `crossref.404_text_plain@1`), and add that rule to
   `VERIFICATION_PROTOCOL.md` section 6.
4. Register the provider in `providers/registry.py` (or, for a plugin, the
   `citeproof.providers` entry point). Add it to `data/verification/provider_relevance.yaml`
   only with a justification.
5. Ship recorded fixtures for found, not found, 429, 5xx, timeout, anti-bot and schema drift
   that pass the shared conformance suite.

## How to add a rule

1. Add YAML to `src/citeproof/data/rules/*.yaml` following `RULE_SPECIFICATION.md`: an id
   `CP-<AREA>-NNN` (never reuse a retired id), category, severity, scope, preconditions,
   conditions, required evidence, correction policy, applicable formats and styles, and a
   version.
2. Prefer declarative conditions. If you need code, add a pure check function under
   `core/rules/checks/`, registered as `CheckSpec(name, version, scope, params_model, fn)` with
   a namespaced name such as `bibtex.page_range_valid`. Discriminators must be content values.
3. Add the id to the catalogue in `RULE_SPECIFICATION.md` section 15;
   `tests/test_builtin_rules.py` keeps the catalogue and the YAML equal.
4. Add at least one positive and one negative fixture test.

## How to add a citation style

- Built-in `.bst` styles resolve through `kpsewhich` (TeX Live). CSL styles come from the
  vendored, pinned snapshot in `data/csl`; record its SHA. Resolution lives in
  `render/styles.py`.
- User styles (`style.file` or the `citeproof.styles` entry point) are content-hashed into
  `RunManifest.style.sha256` and run in the same sandbox.
- CiteProof writes `job.aux` itself with fixed file names, escapes non-ASCII to LaTeX, and runs
  bibtex in the sandbox with resource limits, a timeout and no network. Record the engine name
  and version in the render evidence.
- Never present CSL output as `.bst` output or the other way round. Check the style's licence
  (ADR-018).

## Web interface

The web UI is FastAPI with server-rendered Jinja2 templates and small hand-written vanilla
JavaScript and CSS in `web/static/`: no Node, no build step, no frameworks, no CDNs. Every page
works without JavaScript, and the static HTML report reuses the same CSS and templates without
any script. The visual system is described in `ARCHITECTURE.md` section 19:

- Neutral greys, with colour reserved for severity and verdicts and always paired with text.
- Dense, aligned tables with right-aligned numbers, sticky headers and `<th scope>`.
- Monospace for keys, identifiers, BibTeX, hashes and diffs.
- 1 px borders, small radii, no gradients, shadows, emoji or decorative icons.
- WCAG AA contrast (`scripts/check_contrast.py`), a skip link, landmarks, a visible focus ring,
  full keyboard access, `aria-live` for progress and no motion by default.

## Definition of done

A change is ready when:

- it is real, working functionality covered by tests (unit tests, plus integration or
  end-to-end tests where it crosses layers), with no placeholders, stubs presented as results
  or demo data;
- `.venv/bin/pytest`, `.venv/bin/ruff check src tests`, `.venv/bin/ruff format --check src
  tests` and `.venv/bin/mypy src` pass;
- the layering, purity and forbidden-dependency tests pass, and no new output-affecting
  dependency is added without an exact pin;
- outputs are stably sorted and determinism holds (a re-run and a replay give the same
  `result_hash`);
- provider work has recorded fixtures for every tri-state case, and rules have positive and
  negative fixtures;
- names match `ARCHITECTURE.md`, and the relevant document (`ARCHITECTURE.md`,
  `RULE_SPECIFICATION.md`, `VERIFICATION_PROTOCOL.md`) is updated when behaviour or a contract
  changes;
- user files are untouched unless the user asked for writing, and writes are byte-preserving.
