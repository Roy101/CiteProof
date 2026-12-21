# CiteProof: authoritative product specification

This is the product specification of CiteProof (2026-12-11). It supersedes an earlier draft, which allowed GROBID, LLM-optional claim verification and similar features; that draft no longer applies.

---

# CiteProof: Deterministic Bibliography Verification and Citation Auditing

CiteProof is a production-quality, open-source, entirely rule-based tool for verifying academic references, detecting potentially fabricated bibliographies, correcting bibliographic metadata, checking citation styles, and identifying manuscript-wide citation inconsistencies.

## Strict architectural constraints

- No artificial intelligence or machine learning components.
- No LLM APIs, inference, embeddings, neural classifiers, vector databases, or agent-based runtime processing.
- No ML-based PDF extraction tools.
- No generated or inferred bibliographic facts without external evidence.
- All decisions must be made through deterministic algorithms, explicit rules, formal formatting specifications, or externally retrieved metadata.
- Identical inputs, configurations, software versions, and evidence snapshots must produce identical validation results.

## Input support

Support individual or combined submission of:

- PDF manuscripts
- BibTeX files
- LaTeX source files
- BBL files
- Custom bibliography style files

## Core functionality

### 1. Reference extraction

Implement deterministic PDF reference extraction using text positions, layout analysis, regular expressions, finite-state parsing, and reference parsing grammars.

Support numbered and author-year citation styles, multi-column manuscripts, multiline references, page breaks, citation ranges, and Unicode characters.

Report extraction uncertainty explicitly rather than silently guessing missing fields.

### 2. External metadata verification

Implement modular providers for Crossref, DBLP, OpenAlex, DataCite, Semantic Scholar, arXiv, and other permitted authoritative sources.

Retrieve publication metadata through official APIs wherever possible.

Implement persistent caching, retries, rate limiting, timeouts, provider failure handling, and evidence provenance.

### 3. Deterministic identity resolution

Use exact identifiers, normalized titles, author lists, publication years, venue identifiers, and established string similarity algorithms.

Implement configurable matching thresholds, field weights, hard identity constraints, candidate ambiguity detection, and explicit abstention rules.

Never classify a publication as fabricated solely because a search returned no results.

### 4. Rule engine

Implement an extensible YAML-based validation engine.

Every rule must define:

- Unique rule identifier
- Description and category
- Preconditions
- Validation conditions
- Severity
- Required evidence
- Correction policy
- Applicable input formats
- Applicable citation styles

Separate reference integrity, metadata accuracy, bibliography syntax, formatting compliance, and manuscript consistency rules.

### 5. Bibliography correction

Generate complete corrected BibTeX files using externally verified metadata.

Preserve original citation keys, comments, macros, custom fields, capitalization protection, cross-references, and unresolved entries wherever possible.

Provide field-level differences and source evidence for every correction.

Never silently substitute another publication or remove an unresolved reference.

### 6. Citation formatting

Support IEEE, ACM, Springer, Elsevier, APA, Chicago, Harvard, Vancouver, and custom styles.

Use official bibliography styles and machine-readable citation specifications wherever available.

Separate bibliographic metadata validation from rendered citation style validation.

Perform sandboxed bibliography rendering and compare the expected output against the extracted manuscript bibliography.

### 7. Manuscript consistency

Identify missing references, uncited entries, duplicate publications, inconsistent abbreviations, inconsistent author formatting, title capitalization issues, citation ordering violations, and explicitly detectable author or year attribution mismatches.

Provide manuscript page numbers, reference identifiers, applicable rule IDs, and proposed corrections.

Do not perform semantic claim verification or infer whether an article supports a scientific claim.

### 8. User interface and exports

Provide a web interface, CLI, and REST API.

Include reference-level and field-level audit results, evidence inspection, rule configuration, correction approval, and export functionality.

Generate corrected BibTeX, extracted BibTeX, review-required BibTeX, HTML reports, JSON reports, CSV reports, unified differences, and manuscript correction suggestions.

### 9. Evaluation

Create a reproducible benchmark of genuine references, synthetically fabricated references, corrupted metadata, DOI mismatches, hybrid references, duplicate records, and legitimate references without DOIs.

Evaluate:

- Reference identity resolution precision and recall
- Fabricated-reference detection precision and recall
- False accusation rate
- Metadata correction accuracy
- PDF extraction accuracy
- Citation style violation detection
- Manuscript consistency detection
- Execution time
- API request count
- Deterministic reproducibility

Compare different matching algorithms, rule configurations, and provider combinations through ablation experiments.

### 10. Engineering practice

The design is written down in REQUIREMENTS.md, ARCHITECTURE.md, RULE_SPECIFICATION.md, VERIFICATION_PROTOCOL.md, and EVALUATION.md, and the code follows them.

Existing open-source tools and the registries' API documentation were reviewed first. Established libraries are reused wherever appropriate.

The deterministic core comes before the user interfaces. Unit, integration, regression, and end-to-end tests cover it.

Every feature is functional and tested. There are no placeholder results, simulated verification, or hardcoded demonstration data in place of real functionality.

The system must be explainable, reproducible, configurable, local-first, and independent of all AI services.

---

## Static and Statistical Bibliography Analysis

CiteProof must follow the architectural philosophy of established static analysis tools such as ESLint and SonarQube. It must analyze bibliographies through deterministic rules, measurable quality indicators, and externally verified evidence.

### Duplicate detection

Implement a dedicated duplicate detection engine capable of detecting:

- Identical citation keys.
- Identical publications with different citation keys.
- Entries with identical normalized DOIs.
- Entries with equivalent titles but different capitalization or punctuation.
- Entries with minor title variations.
- Entries with abbreviated or differently formatted author names.
- Entries with different venue abbreviations.
- Entries containing incomplete or conflicting metadata.
- Preprint and published versions.
- Related conference and extended journal publications.

Distinguish confirmed duplicates, probable duplicates, related publications, and unrelated publications.

Use deterministic normalization, string similarity, identifier matching, and explicit metadata constraints.

Represent duplicate publications as groups. Prevent erroneous transitive grouping when members contain conflicting publication identifiers.

For every duplicate group, provide:

- All affected citation keys.
- Original bibliographic records.
- Matching evidence.
- Triggered rule identifiers.
- Recommended canonical entry.
- Proposed field-level consolidation.
- Citation-key migration map.

Never automatically remove entries when their citation usage is unknown. When LaTeX source files are available, support safe, parser-based citation-key migration.

### Statistical analysis

Implement descriptive statistics for bibliography size, unique publications, duplicate groups, publication years, publication types, venues, publishers, authors, citation frequencies, self-citation, DOI coverage, metadata completeness, verification outcomes, and citation style violations.

Calculate statistics over both original entries and unique publications where applicable.

Every metric must have a formally documented definition, numerator, denominator, applicability conditions, and missing-data policy.

Do not use arbitrary weighted quality scores.

### Static analysis

Implement configurable rule categories for:

- BibTeX syntax.
- Reference integrity.
- Bibliographic metadata.
- Duplicate publications.
- Citation consistency.
- Citation style compliance.
- Publication status.
- Manuscript citation coverage.

Every issue must contain a stable rule identifier, severity, affected reference, original value, expected value where available, evidence, and correction policy.

Support dry-run analysis, configurable severity thresholds, rule suppression with justification, baseline comparisons, and regression detection between bibliography versions.

### Reporting and integration

Generate interactive HTML reports, JSON, CSV, SARIF, corrected BibTeX, duplicate groups, citation-key migration maps, and unified diffs.

Provide a CLI suitable for local use and continuous integration.

The tool must be entirely deterministic with respect to fixed inputs, configuration, software versions, and external evidence snapshots.

No AI, ML, LLM, embeddings, or neural inference may be used in any application component.

---

## Design principles

- The web UI looks professional and restrained, like a mature engineering and analysis tool (SonarQube, GitHub code scanning): neutral colours, dense aligned tables, no gradients, glassmorphism, emoji, sparkle icons or marketing wording.
