# CiteProof statistics: formal metric catalogue

Status: contract, version 1.0.0 of the catalogue, 2026-12-11.

Authoritative inputs: `docs/SPEC.md` ("Statistical analysis") and `ARCHITECTURE.md` section 23. This document defines every metric that `core.stats` computes. The packaged YAML definitions under `src/citeproof/data/metrics/*.yaml` (one `MetricDefinition` per file) must agree with it field for field. If they disagree, this document wins and the YAML is a bug.

Requirements from the specification that this catalogue implements:

- Descriptive statistics for: bibliography size, unique publications, duplicate groups, publication years, publication types, venues, publishers, authors, citation frequencies, self-citation, DOI coverage, metadata completeness, verification outcomes and citation style violations.
- Each metric is computed over original entries and over unique publications where applicable.
- Each metric has a formally documented definition, numerator, denominator, applicability conditions and missing-data policy.
- There are no weighted quality scores.

Contents

1. Principles
2. Common framework
3. Shared derivations
4. Catalogue overview
5. Metric definitions
6. Mapping to `MetricDefinition` and `MetricValue`
7. Metrics that are deliberately not provided
8. Changing a metric

---

## 1. Principles

1. **Descriptive only.** A metric counts or divides facts that already exist in the `AnalysisResult`: records, citations, record links, duplicate groups, related links, verification results, issues and rule applicability counts. No metric creates new facts, and no metric reads provider responses directly.
2. **No composite or weighted scores.** No metric adds, multiplies or averages other metrics, and no metric assigns weights to entries, fields, rules or severities. Section 7 lists rejected designs.
3. **Exact arithmetic.** Numerators and denominators are exact integers. A ratio's value is `ratio_value(A, B)`: the exact rational A/B, rounded to 6 decimal places with ROUND_HALF_EVEN and serialized as a decimal string. Floats are never used. Percent display (one decimal place, half-even) is presentation only and never part of the result hash.
4. **Unknown is not zero.** A subject whose relevant value is missing or cannot be determined is counted in `excluded_unknown`. It is never put into the numerator or the denominator, and never into a distribution bucket. A denominator of 0 makes the value `null`, shown as "not applicable", never `0` or `1`.
5. **Deterministic.** Each metric is a pure function of the `AnalysisResult`, the `Document` (for manuscript authors) and the versioned packaged data (venue lists, required-field tables), whose hashes are recorded in `RunManifest.versions.data`. Output order follows `RESULT_SORT_KEYS["metrics"]` = `(key, population, stratum)`. Breakdown keys are serialized in sorted order by canonical JSON.
6. **Thresholds are configuration, not definition.** Whether 0.43 DOI coverage is "good" is not part of any metric. Metrics do not set the CI exit code. Exit codes come only from issue severities (`ci.fail_on`).

---

## 2. Common framework

### 2.1 Subjects and the two populations

**Records.** `R` is `AnalysisResult.records`: every `BibRecord` from every input artifact (`.bib` entries, `.bbl` items, `thebibliography` items, PDF references).

**Rendering projection.** A `RecordLink(left, right)` states that `right` is a rendering of the structured record `left`: a `.bbl` item of a `.bib` entry, or a PDF reference of a `.bib` entry or `.bbl` item. The projection `π: R → R` is defined as follows:

- If `r` is the `right_record_id` of one or more `RecordLink`s and the projections of all their left records are the same record `p`, then `π(r) = p`. The chain `PDF → .bbl → .bib` is followed to its end, and a PDF reference linked both to a `.bib` entry and to that entry's `.bbl` item projects to the entry. A cycle is an internal error (`InternalError`), never a silent cut.
- Otherwise `π(r) = r`. This covers records that are not the right side of any link, and records whose alignment is ambiguous because their left records project to two or more different records. An ambiguous record stays a subject of its own.

**Original entries (`E`, population `original_entries`).** `E = { r ∈ R : π(r) = r }`, the records that are not a rendering of another record. Consequences:

- `.bib` + `.tex`: `E` is the `.bib` entries, including uncited ones and `crossref` parents. A shared library with 2,000 entries has `bibliography_size = 2000`. The cited subset is described by `cited_entry_ratio`.
- PDF only: `E` is the extracted references.
- `.bib` + PDF: `E` is the `.bib` entries plus every PDF reference that was not aligned to one. An unaligned PDF reference is a bibliography item without a source entry, which is a fact worth counting.
- Duplicate entries in `E` are counted separately. That is the point of this population.

**Unique publications (`U`, population `unique_publications`).** Take the duplicate groups with `class ∈ {confirmed, probable}`. Project each group's members through `π` and keep only the projected members that are in `E`. Groups with fewer than two distinct projected members are ignored. A projected group never contains a cannot-link pair (the `DuplicateGroup` validator guarantees this), so the groups are disjoint after projection. `U` is the partition of `E` into these groups plus singletons. `related` links (preprint, extended version, erratum, retraction notice) are **not** collapsed: a preprint and its journal version are two publications.

**Attribute rule for `U` (canonical-record rule).** Unless a metric states otherwise, a publication's attributes (type, year, venue, publisher, authors, identifiers, fields, verdict, retraction status) are those of the record `π(canonical_record_id)` of its group. For a singleton, they are those of its only entry. Proposed consolidations (`DuplicateGroup.consolidation`) are **not** used, because they are proposals awaiting approval. Two metrics aggregate over members instead of using the canonical record. Each says so explicitly:

- citation counts are summed over occurrences that cite any member;
- `style_violation_*` exists for `original_entries` only.

The **unit** of a subject is `entry` in `E` and `publication` in `U`. A YAML `unit: entry` means "one subject of the population".

### 2.2 Metric kinds and value semantics

| Kind | Numerator `A` | Denominator `B` | `value` | `breakdown` |
|---|---|---|---|---|
| `count` | the count | none (`null`) | `str(A)` | empty |
| `ratio` | qualifying applicable subjects | applicable subjects with a determinable value | `ratio_value(A, B)`; `null` when `B = 0` | empty |
| `distribution` | sum of the bucket counts | applicable subjects with a determinable value | always `null` | bucket → count, summing to `A` |

For a single-valued distribution (one bucket per subject, e.g. year), `A = B`. For a multi-valued distribution (several buckets per subject, e.g. authors), `A ≥ B`: `A` counts incidences, `B` counts contributing subjects. These invariants are enforced by the `MetricValue` validators.

### 2.3 Partition of subjects and the missing-data policy

For subject-based metrics, every subject `s` of the population `P` falls into exactly one of three classes:

- **not applicable** (`not_applicable`): the metric's applicability condition is false for `s` (e.g. DOI coverage for a `@misc` entry). Counted, but neither in `A` nor in `B`.
- **unknown** (`excluded_unknown`): the condition is true, or itself undeterminable, but the value needed is missing or has confidence `UNKNOWN`. Counted, but neither in `A` nor in `B`.
- **evaluated**: counted in `B`, and in `A` when it qualifies.

Invariant: `|P| = B + excluded_unknown + not_applicable` for every subject-based ratio and distribution. Readers can therefore compute the evaluation coverage `B / (B + excluded_unknown)` themselves. It is not a separate metric.

When no subject is applicable at all (e.g. `self_citation_ratio` without manuscript authors), a ratio or distribution is still emitted with `B = 0`, `value = null` and `not_applicable = |P|`. "Not applicable" is reported, never hidden.

A `count` has no denominator to carry "not applicable", and a value of `"0"` would wrongly claim a measured zero. A count whose applicability condition fails for the run (`citation_occurrence_count` without citation data, `style_violation_count` without a style evaluation) is therefore **omitted**, and `core.stats` emits a diagnostic naming the metric and the reason.

Precedence: applicability is decided first. If applicability depends on an undeterminable value (e.g. the entry type of a PDF reference with `entry_type` confidence `UNKNOWN`), the subject counts as unknown, not as not applicable.

Retracted, withdrawn and notice records are ordinary subjects in every metric. Their status is reported by `retraction_status_distribution`, never by excluding them elsewhere.

### 2.4 Stratification

Some metrics are reported per stratum, e.g. per entry type and required field, or per rule. `MetricDefinition.stratified_by` declares the dimensions in order, from the closed vocabulary `STRATUM_DIMENSIONS` = `entry_type`, `field`, `rule_id`, `provider`, `duplicate_class`, `related_kind`. Each stratum is a separate `MetricValue` whose `stratum` joins the dimension values with `/`, e.g. `article/journal`, `book/author|editor`, `CP-STYLE-001`, `crossref`. The unstratified total has `stratum = ""` and is emitted when `emits_total` is true. Strata are emitted only for values that occur: entry types and requirements present in the population, rules that were evaluated in this run, providers with a coverage row, classes and kinds with at least one group or link. A stratum that occurs with zero qualifying subjects is emitted with numerator 0. Strata are sorted by the result sort key.

Strata are **partitions, not weights**. A total is the plain sum of its strata's numerators and denominators, never an average of stratum ratios.

### 2.5 What counts as a present value

These predicates are used by every metric:

- **PRESENT(r, f)**: the effective field `f` of `r` (own or inherited, `BibRecord.effective_fields()`) exists, its decoded `value` is non-empty after stripping whitespace, and its `uncertainty.confidence` is not `UNKNOWN`. A value with confidence `LOW` is present; its uncertainty is reported by `CP-EXT-001`, not here.
- **UNDETERMINED(r, f)**: the field exists with confidence `UNKNOWN`.
- **ABSENT(r, f)**: otherwise.
- For the structured views (`authors`, `editors`, `issued`, `entry_type`, `identifiers`), the view's own uncertainty, `BibRecord.view_uncertainty[view]`, is used. A view whose confidence is `UNKNOWN` is undetermined. An empty view with no uncertainty entry is absent.

Both UNDETERMINED and ABSENT count as unknown (`excluded_unknown`) wherever a metric needs the value. A metric that is *about* presence, such as `doi_coverage` or `field_completeness`, counts ABSENT as "not present" (in `B`, not in `A`) and only UNDETERMINED as unknown.

### 2.6 Open issues

Issue-based metrics (`style_violation_count`) count the **open issues** of the run: issues with `severity ≠ off` and `baseline_state ≠ absent`. Suppressed issues are **counted**. A suppression is a triage decision: it does not change the fact that the reference violates the rule, and `RuleApplicability.findings`, which feeds the rates, counts them too. The UI may additionally show the number of suppressed issues. That number is a property of the issue list, not a metric.

---

## 3. Shared derivations

These deterministic functions are defined once and used by the metrics and by the rule context. `EntryFacts.citation_count`, `EntryFacts.cited` and `GroupMember.citation_count` use the same counting function as §3.1.

### 3.1 Counted citation occurrences

Let `O` be `AnalysisResult.citations`. In-text citations are often seen by several readers: a `\cite` in `.tex` also appears as `\citation` in `.aux`, and as a link and as text in the PDF. To avoid counting the same citation twice, exactly one **counting source** is selected, as the first `CitationVia` class with at least one occurrence in this order:

1. `latex_command`
2. `hyperref_link`
3. `pdf_text`
4. `aux`
5. `bcf`

`core.stats` records the chosen source as the diagnostic `stats.citation_source` (args: `via`).

The counted occurrences `O_c` are the occurrences of the counting source, except those whose `command` is `nocite` (case-insensitive). `\nocite{*}` and `\nocite{key}` add entries to the bibliography; they are not citations.

The cited set of an occurrence is `cited(o) = { π(r) : r ∈ o.resolved_record_ids } ∩ E`, a set: an entry named twice in one command counts once.

- Entry citation count: `n(e) = |{ o ∈ O_c : e ∈ cited(o) }|`.
- Publication citation count: `n(u) = |{ o ∈ O_c : cited(o) ∩ u ≠ ∅ }|`. One occurrence citing two members of a group counts once.

**Citation data is available** when the inputs include at least one artifact with role `manuscript`, or an `.aux`/`.bcf` artifact. Without such an artifact, every citation metric is not applicable. With one, a manuscript with zero citations is a valid fact, and every entry has count 0.

### 3.2 Folding and name keys (self-citation, author distribution)

`fold(s)`:

1. Unicode NFKC.
2. NFD, then remove combining marks (category `Mn`).
3. Casefold.
4. Remove every character that is not a Unicode letter or digit (categories `L*`, `N*`).

`fold` does **not** transliterate. Non-Latin scripts are kept as they are ([`docs/research/11-duplicates-record-linkage.md`](research/11-duplicates-record-linkage.md) §1.4, rule 4d: no romanization of CJK), and `anyascii` is not applied here. Person parts are already LaTeX-decoded in the `Person` model. The result depends on `unicodedata.unidata_version`, which is recorded in `SoftwareVersions.unicodedata`.

For a `Person p` with `is_others = false`:

- If `p.literal` is set (corporate or unparseable name): `family_key(p) = fold(p.literal)` and `initials(p) = ""`.
- Otherwise: `family_key(p) = fold(von + family)`, with the particles included (`van Beethoven` → `vanbeethoven`). `initials(p)` is the first character of `fold(token)` for each token of `p.given`, where tokens are split on whitespace, `.` and `-`. Empty tokens are skipped. So `Jean-Pierre` → `jp`, `J.-P.` → `jp`, and a missing given name → `""`.

`others` markers (`is_others = true`) have no key. They set the truncation flag of the list they end.

**Author bucket key** (`author_distribution`): `family_key + "/" + initials[:1]`, e.g. `doe/j`. A name without a given part gives `doe/`. Only the first initial is used, so `Doe, J.` and `Doe, Jane M.` share a bucket. Different people with the same family name and first initial also share one. No alternate keys (transliteration `ue`/`ü`, particle dropping, CJK order swap) are applied, so `Müller` and `Mueller` stay in two buckets. Both effects are documented limitations of a fixed, explainable key.

### 3.3 Deterministic name-matching rule for self-citation

`match(a, m)` compares a reference author `a` with a manuscript author `m`. It is tri-state and returns the result of the first rule that applies:

| # | Condition | Result |
|---|---|---|
| M1 | both `a.orcid` and `m.orcid` are set | TRUE if they are equal, else FALSE (decisive both ways) |
| M2 | `family_key(a) ≠ family_key(m)` | FALSE |
| M3 | `initials(a)` and `initials(m)` both non-empty | TRUE if the shorter is a prefix of the longer (`j` ~ `jm`, `jm` ≁ `jk`), else FALSE |
| M4 | both initials empty (corporate names, whole-string CJK names) | TRUE (the whole-name keys are equal) |
| M5 | exactly one side has no initials | UNKNOWN |

The reference's person list is `L(r) = r.authors` if non-empty, else `r.editors`. `self(r)` is then decided in this order:

1. If the confidence of the used view is below `MEDIUM` (`LOW` or `UNKNOWN`), or `L(r)` contains no person with a key → UNKNOWN. Names that were not parsed reliably are not compared.
2. If `match(a, m)` is TRUE for some `a ∈ L(r)` and `m ∈ M` → TRUE.
3. If some `match(a, m)` is UNKNOWN, or `L(r)` is truncated (`and others`) → UNKNOWN. A truncated list can hide a manuscript author.
4. Otherwise → FALSE.

`M` is `Document.manuscript_authors` without `others` markers. These come, in decreasing precedence, from `[manuscript] authors` in the configuration (provenance `user`), `\author` in `.tex` (`input`), or the PDF title page (`extracted`). The rule is precision-first. It never uses fuzzy string similarity, transliteration alternates or affiliation data.

### 3.4 Venue key (venue distribution)

The venue source field depends on the entry type:

- `article`: `journal` (biblatex: `journaltitle`, else `journal`)
- `inproceedings`, `incollection`, `inbook`: `booktitle`
- any other type with no container field but `eprinttype`/`archiveprefix` (or a recognised arXiv identifier): the bucket `eprint:<fold(server)>`, e.g. `eprint:arxiv`

`venue_key(v)`:

1. Decode LaTeX, then `fold` each whitespace-separated token and join the tokens with single spaces.
2. If the result is a known abbreviation in the packaged venue lists (the JabRef CC0 subsets and NLM lists used by `core.normalize.venues`; their hash is recorded in `versions.data`), replace it with the folded full title.

Steps 1 and 2 are the exact behaviour of `core.normalize.venues.venue_key`. Abbreviations that are not in the lists, such as conference acronyms like `NeurIPS`, stay as separate buckets. The metric does not guess equivalences.

### 3.5 Required-field table (completeness)

The required fields per entry type are the same packaged table that the check `bibtex.required_fields` (rule `CP-SYN-004`) uses, selected by the detected backend:

- `bibtex`: the classic BibTeX data model, e.g. `article`: author, title, journal, year; `book`: author|editor, title, publisher, year
- `biber`: the biblatex data model, e.g. `article`: author, title, journaltitle|journal, date|year
- `unknown`: the bibtex table

A **requirement** is either one field or a `|`-separated set of alternatives. It is satisfied when PRESENT holds for any alternative. It is undetermined when no alternative is PRESENT and at least one is UNDETERMINED. Entry types that are not in the table (or that have no requirements, like `misc`) are not applicable. The table's hash is recorded in `versions.data`, so a change to the table changes the result hash.

### 3.6 DOI presence

`HAS_DOI(r)` holds when PRESENT(r, `doi`) and the value normalizes to a syntactically valid DOI (`IdentifierSet.doi` set from the `doi` field). A DOI that appears only inside `url` or `note` does not count; it is reported by `CP-INT-010`. A syntactically invalid DOI does not count either; it is reported by `CP-INT-008`.

---

## 4. Catalogue overview

| Key | Kind | Unit | Populations | Stratified by | Feature (SPEC) |
|---|---|---|---|---|---|
| `bibliography_size` | count | entry | E | – | bibliography size |
| `unique_publications` | count | publication | U | – | unique publications |
| `duplicate_groups` | count | cluster | E | duplicate_class | duplicate groups |
| `duplicate_rate` | ratio | entry | E | – | duplicate groups |
| `related_link_count` | count | cluster | E | related_kind | duplicate groups (related publications) |
| `year_distribution` | distribution | entry | E, U | – | publication years |
| `type_distribution` | distribution | entry | E, U | – | publication types |
| `venue_distribution` | distribution | entry | E, U | – | venues |
| `publisher_distribution` | distribution | entry | E, U | – | publishers |
| `author_distribution` | distribution | author | E, U | – | authors |
| `citation_occurrence_count` | count | citation | E | – | citation frequencies |
| `citation_frequency` | distribution | entry | E, U | – | citation frequencies |
| `cited_entry_ratio` | ratio | entry | E, U | – | citation frequencies |
| `self_citation_ratio` | ratio | entry | E, U | – | self-citation |
| `doi_coverage` | ratio | entry | E, U | – | DOI coverage |
| `field_completeness` | ratio | field | E, U | entry_type, field | metadata completeness |
| `entry_completeness` | ratio | entry | E, U | entry_type | metadata completeness |
| `verdict_distribution` | distribution | entry | E, U | – | verification outcomes |
| `verified_ratio` | ratio | entry | E, U | – | verification outcomes |
| `provider_outcome_distribution` | distribution | entry | E | provider | verification outcomes |
| `retraction_status_distribution` | distribution | entry | E, U | – | verification outcomes (publication status) |
| `style_violation_count` | count | issue | E | rule_id | citation style violations |
| `style_violation_rate` | ratio | entry | E | rule_id | citation style violations |

"E" is `original_entries` and "U" is `unique_publications`. Metrics without a U column are population-independent by definition, or are defined on record-level facts (rule evaluations, provider lookups) that the canonical-record rule would misrepresent.

### 4.1 Running example

All examples in section 5 use one project. The input is `refs.bib` (bibtex backend) with eight entries, plus `paper.tex`. The configuration sets `[manuscript] authors = ["Doe, Jane", "Roe, Richard"]`. The DOIs use the test prefix `10.5555`.

| # | Key | Type | Year | Venue as written | DOI | Authors | Verdict | `n(e)` |
|---|---|---|---|---|---|---|---|---|
| 1 | `vaswani17` | inproceedings | 2017 | Advances in Neural Information Processing Systems | – | Vaswani, A. and Shazeer, N. and others | VERIFIED | 3 |
| 2 | `vaswani17b` | inproceedings | 2017 | NeurIPS | – | Vaswani, Ashish and Shazeer, Noam | VERIFIED_WITH_CORRECTIONS | 1 |
| 3 | `doe20` | article | 2020 | J. Mach. Learn. Res. | 10.5555/jmlr.1 | Doe, J. and Smith, A. | VERIFIED | 2 |
| 4 | `doe20x` | article | 2020 | Journal of Machine Learning Research | 10.5555/jmlr.1 | Doe, Jane and Smith, Alan | VERIFIED | 0 |
| 5 | `roe19` | misc (`eprinttype = arXiv`) | 2019 | – | – | Roe, R. | VERIFIED | 1 |
| 6 | `roe21` | article | 2021 | IEEE Trans. Pattern Anal. Mach. Intell. | 10.5555/tpami.2 | Roe, Richard and Poe, A. | VERIFIED | 2 |
| 7 | `knuth84` | book (publisher Addison-Wesley) | 1984 | – | – | Knuth, Donald E. | VERIFIED | 1 |
| 8 | `smith` | article | *(missing)* | Nature | – | Smith, A. and Doe | UNRESOLVED | 0 |

The `paper.tex` citations are:

- `\cite{vaswani17}`
- `\cite{vaswani17,doe20}`
- `\citep{vaswani17}`
- `\cite{vaswani17b,roe19}`
- `\cite{doe20,roe21}`
- `\cite{roe21,knuth84}`
- `\nocite{smith}`, which is not counted

The duplicate and link structure is:

- Group C1 is `{3, 4}`, class `confirmed` (same DOI), canonical 3 (most cited).
- Group P1 is `{1, 2}`, class `probable`, canonical 1 (most cited).
- There is one related link: 5 `preprint_of` 6.

So `E` = {1..8} (|E| = 8) and `U` = {P1, C1, 5, 6, 7, 8} (|U| = 6).

---

## 5. Metric definitions

Each definition uses the same headings. "A" and "B" are the `MetricTerm` ids of the numerator and the denominator.

### 5.1 `bibliography_size`

- **Definition.** Number of original entries in the analysed bibliography.
- **Measurement function.** `X = A`.
- **Numerator.** A = |E|.
- **Denominator.** None.
- **Unit.** entry. **Kind.** count.
- **Scope.** `original_entries` only. The U counterpart is `unique_publications`.
- **Applicability.** Always.
- **Missing-data policy.** None needed: every record is counted, including records with confidence `UNKNOWN` fields and label-only PDF references (`logical_key = label:…`).
- **Example.** A = 8, value `"8"`.

### 5.2 `unique_publications`

- **Definition.** Number of distinct publications after collapsing confirmed and probable duplicate groups (§2.1).
- **Measurement function.** `X = A`.
- **Numerator.** A = |U|.
- **Denominator.** None.
- **Unit.** publication. **Kind.** count.
- **Scope.** `unique_publications` only.
- **Applicability.** Always. Without a duplicates stage, |U| = |E| and the diagnostic `stats.duplicates_not_run` is emitted.
- **Missing-data policy.** Pairs that the duplicate engine could not decide (below `upper`, or refused merges) stay separate publications. There is no "maybe" collapse.
- **Example.** A = 6.

### 5.3 `duplicate_groups`

- **Definition.** Number of duplicate groups with at least two distinct members in `E` after projection.
- **Measurement function.** `X = A`.
- **Numerator.** A = number of projected groups. Stratum `confirmed` or `probable` = number of groups of that class. The total is their sum.
- **Denominator.** None.
- **Unit.** cluster. **Kind.** count. **Stratified by.** `duplicate_class` (values `confirmed`, `probable`); total emitted.
- **Scope.** `original_entries` only. In `U` every group is one publication by construction.
- **Applicability.** Always. Groups of class `related` do not exist; related publications are `RelatedLink`s (see `related_link_count`).
- **Missing-data policy.** None needed.
- **Example.** Total 2, `confirmed` 1, `probable` 1.

### 5.4 `duplicate_rate`

- **Definition.** Share of original entries that are redundant copies of another entry, i.e. entries that disappear when duplicates are collapsed.
- **Measurement function.** `X = A / B`.
- **Numerator.** A = |E| − |U| = Σ over projected groups g of (|g| − 1).
- **Denominator.** B = |E|.
- **Unit.** entry. **Kind.** ratio.
- **Scope.** `original_entries` only.
- **Applicability.** Always. With `B = 0`, the value is `null`.
- **Missing-data policy.** As for `unique_publications`.
- **Example.** A = 8 − 6 = 2, B = 8, value `"0.250000"`.

### 5.5 `related_link_count`

- **Definition.** Number of related-publication links: preprint and published version, conference and extended journal version, erratum, retraction notice, other version.
- **Measurement function.** `X = A`.
- **Numerator.** A = number of `RelatedLink`s whose two endpoints (a record or a group) project to different subjects in `U`. Stratum = the link's `kind`.
- **Denominator.** None.
- **Unit.** cluster (one link). **Kind.** count. **Stratified by.** `related_kind`; total emitted.
- **Scope.** `original_entries` only.
- **Applicability.** Always.
- **Missing-data policy.** Links are emitted only from registry relations or explicit rules (ARCHITECTURE §23, step 2.ii), never inferred here.
- **Example.** Total 1, `preprint_of` 1.

### 5.6 `year_distribution`

- **Definition.** Number of subjects per publication year.
- **Measurement function.** `X = A`, with `breakdown[y]` = number of subjects whose year is `y`.
- **Numerator.** A = Σ breakdown = subjects with a determinable year.
- **Denominator.** B = A (single-valued).
- **Bucket.** `issued.year` of the subject, as a 4-digit zero-padded decimal string (`"0999"`, `"2017"`). The year comes from the `issued` view, i.e. from `date`/`year` in the source, never from provider evidence.
- **Unit.** entry. **Kind.** distribution.
- **Scope.** `original_entries` and `unique_publications` (canonical-record rule).
- **Applicability.** Always.
- **Missing-data policy.** If `issued` is absent or undetermined, the subject is counted in `excluded_unknown`. There is no `unknown` bucket. Values such as "in press" or "n.d." have no year and are therefore unknown. A year later than `as_of_date` is bucketed as written; `CP-META-009` reports it.
- **Example.** E: `{"1984":1,"2017":2,"2019":1,"2020":2,"2021":1}`, A = B = 7, `excluded_unknown` = 1 (entry 8). U: `{"1984":1,"2017":1,"2019":1,"2020":1,"2021":1}`, A = 5, `excluded_unknown` = 1.

### 5.7 `type_distribution`

- **Definition.** Number of subjects per normalized entry type.
- **Measurement function.** `X = A`, with `breakdown[t]` = subjects with `entry_type = t`.
- **Numerator.** A = Σ breakdown.
- **Denominator.** B = A.
- **Bucket.** `BibRecord.entry_type`: the normalized lowercase type as written or inferred for PDF references. It is not mapped to `WorkKind`; the verified work kind is part of the verification outcomes.
- **Unit.** entry. **Kind.** distribution.
- **Scope.** E and U.
- **Applicability.** Always.
- **Missing-data policy.** PDF references whose `entry_type` view has confidence `UNKNOWN` are counted in `excluded_unknown`.
- **Example.** E: `{"article":4,"book":1,"inproceedings":2,"misc":1}` (A = 8). U: `{"article":3,"book":1,"inproceedings":1,"misc":1}` (A = 6).

### 5.8 `venue_distribution`

- **Definition.** Number of subjects per normalized venue (journal, proceedings or e-print server).
- **Measurement function.** `X = A`, with `breakdown[v]` = subjects whose `venue_key` is `v` (§3.4).
- **Numerator.** A = Σ breakdown.
- **Denominator.** B = A.
- **Unit.** entry. **Kind.** distribution.
- **Scope.** E and U.
- **Applicability.** The subject's type has a container field (`article`, `inproceedings`, `incollection`, `inbook`), or it is an e-print without a container (§3.4). Other types (`book`, `phdthesis`, `techreport`, `misc` without eprint, …) are not applicable.
- **Missing-data policy.** If the subject is applicable but its venue field is absent or undetermined, it is counted in `excluded_unknown`. If the entry type is undetermined, the subject is also counted in `excluded_unknown`.
- **Example.** E (A = 7, `not_applicable` = 1 for `knuth84`):

  ```json
  {"advances in neural information processing systems":1,
   "eprint:arxiv":1,
   "ieee transactions on pattern analysis and machine intelligence":1,
   "journal of machine learning research":2,
   "nature":1,
   "neurips":1}
  ```

  The two NeurIPS spellings stay apart because the acronym is not in the venue lists. U (A = 5, `not_applicable` = 1): the same buckets without `neurips`, and with `journal of machine learning research` = 1.

### 5.9 `publisher_distribution`

- **Definition.** Number of subjects per publisher as recorded in the bibliography.
- **Measurement function.** `X = A`, with `breakdown[p]` = subjects whose folded `publisher` is `p`.
- **Numerator.** A = Σ breakdown.
- **Denominator.** B = A.
- **Bucket.** The `publisher` field: tokens folded (§3.2) and joined with single spaces (`Addison-Wesley` → `addison wesley`). No alias table: `Springer` and `Springer-Verlag` are separate buckets. Publisher data from providers is not used, because the metric describes the bibliography as written.
- **Unit.** entry. **Kind.** distribution.
- **Scope.** E and U.
- **Applicability.** `publisher` is PRESENT, or the entry type has `publisher` in its data model: `book`, `inbook`, `incollection`, `proceedings`, `inproceedings`, and the biblatex `mvbook`, `bookinbook`, `collection`, `mvcollection`, `mvproceedings`, `reference`, `manual`. All other types are not applicable unless the field is present.
- **Missing-data policy.** If the subject is applicable but `publisher` is absent or undetermined, it is counted in `excluded_unknown`.
- **Example.** E: `{"addison wesley":1}`, A = 1, `excluded_unknown` = 2 (entries 1 and 2, `inproceedings` without publisher), `not_applicable` = 5. U: A = 1, `excluded_unknown` = 1, `not_applicable` = 4.

### 5.10 `author_distribution`

- **Definition.** Number of subjects per author bucket (§3.2). A subject contributes once to each distinct bucket among its authors.
- **Measurement function.** `X = A`, with `breakdown[k]` = subjects with an author whose bucket key is `k`.
- **Numerator.** A = Σ breakdown (author incidences).
- **Denominator.** B = subjects with at least one keyed author (multi-valued: A ≥ B).
- **Unit.** author (incidence). **Kind.** distribution.
- **Scope.** E and U. The number of distinct buckets (`len(breakdown)`) is shown in the UI but is not a separate metric, because it depends on the bucket key's known merges and splits.
- **Applicability.** Always. Editors are **not** counted, and `others` markers have no bucket.
- **Missing-data policy.** If the `authors` view is empty, or has confidence below `MEDIUM`, the subject is counted in `excluded_unknown`. A truncated list contributes its listed authors only; the hidden tail is not estimated.
- **Example.** E: `{"doe/":1,"doe/j":2,"knuth/d":1,"poe/a":1,"roe/r":2,"shazeer/n":2,"smith/a":3,"vaswani/a":2}`, A = 14, B = 8. U: the same keys with `doe/j` 1, `shazeer/n` 1, `smith/a` 2, `vaswani/a` 1; A = 10, B = 6.

### 5.11 `citation_occurrence_count`

- **Definition.** Number of counted in-text citation occurrences (§3.1).
- **Measurement function.** `X = A`.
- **Numerator.** A = |O_c|.
- **Denominator.** None.
- **Unit.** citation. **Kind.** count.
- **Scope.** `original_entries` only. Occurrences are independent of the population.
- **Applicability.** Citation data is available (§3.1). Otherwise the count is omitted and the diagnostic `stats.no_citation_data` is emitted (§2.3).
- **Missing-data policy.** Occurrences that resolve to no record are still counted here. `CP-COV-001` reports them.
- **Example.** A = 6 (the `\nocite` is excluded), source `latex_command`.

### 5.12 `citation_frequency`

- **Definition.** Histogram of how often subjects are cited: the number of subjects cited exactly `k` times.
- **Measurement function.** `X = A`, with `breakdown[str(k)]` = |{ s : n(s) = k }|. Bucket keys are unpadded decimal strings; consumers sort them numerically.
- **Numerator.** A = Σ breakdown.
- **Denominator.** B = A.
- **Unit.** entry. **Kind.** distribution.
- **Scope.** E with `n(e)`; U with `n(u)` (§3.1: occurrences citing any member count once).
- **Applicability.** Citation data is available. Otherwise all subjects are `not_applicable` and B = 0.
- **Missing-data policy.** Counted occurrences are facts. Occurrences with uncertain resolution (e.g. PDF numeric citations whose label did not resolve) do not contribute to any subject, and no subject is marked unknown because of them.
- **Example.** E: `{"0":2,"1":3,"2":2,"3":1}`, A = 8. U: `n(P1)` = 4, `n(C1)` = 2, `n(roe19)` = 1, `n(roe21)` = 2, `n(knuth84)` = 1, `n(smith)` = 0, giving `{"0":1,"1":2,"2":2,"4":1}`, A = 6.

### 5.13 `cited_entry_ratio`

- **Definition.** Share of subjects cited at least once in the manuscript.
- **Measurement function.** `X = A / B`.
- **Numerator.** A = |{ s : n(s) ≥ 1 }|.
- **Denominator.** B = number of subjects.
- **Unit.** entry. **Kind.** ratio.
- **Scope.** E and U.
- **Applicability.** Citation data is available. Otherwise B = 0, `value = null` and `not_applicable` = |P|.
- **Missing-data policy.** As for `citation_frequency`. An entry cited only through `\nocite` is not cited.
- **Example.** E: A = 6, B = 8, `"0.750000"`. U: A = 5, B = 6, `"0.833333"`.

### 5.14 `self_citation_ratio`

- **Definition.** Share of subjects that have at least one author matching a manuscript author under the deterministic rule of §3.3.
- **Measurement function.** `X = A / B`.
- **Numerator.** A = |{ s : self(s) = TRUE }|.
- **Denominator.** B = |{ s : self(s) ∈ {TRUE, FALSE} }|.
- **Unit.** entry. **Kind.** ratio.
- **Scope.** E and U (canonical-record rule).
- **Applicability.** Defined **only when manuscript authors are known**, i.e. `Document.manuscript_authors` is non-empty after removing `others` markers. Otherwise every subject is `not_applicable`, B = 0, `value = null` and the diagnostic `stats.manuscript_authors_unknown` is emitted. The metric never guesses manuscript authors from the bibliography (e.g. "most frequent author").
- **Missing-data policy.** `self(s) = UNKNOWN` is counted in `excluded_unknown`. That covers unparsed or low-confidence author lists, truncated lists without a match, and an unresolved initial on one side (rule M5).
- **Example.** M = {Doe, Jane; Roe, Richard}.
  - E: TRUE = {3, 4, 5, 6}.
    - 3 and 4: `Doe, J.`/`Doe, Jane` ~ `Doe, Jane` (rule M3).
    - 5 and 6: `Roe, R.`/`Roe, Richard` ~ `Roe, Richard`.
  - FALSE = {2, 7}.
  - UNKNOWN = {1, 8}.
    - 1: no match, and the list is truncated with `and others`.
    - 8: `Doe` has no given name, rule M5.

  E gives A = 4, B = 6, value `"0.666667"`, `excluded_unknown` = 2. U (canonical records 1, 3, 5, 6, 7, 8) gives A = 3, B = 4, `"0.750000"`, `excluded_unknown` = 2.

### 5.15 `doi_coverage`

- **Definition.** Share of applicable subjects that carry a syntactically valid DOI in their `doi` field.
- **Measurement function.** `X = A / B`.
- **Numerator.** A = |{ s applicable : HAS_DOI(s) }| (§3.6).
- **Denominator.** B = applicable subjects, minus those whose `doi` field is UNDETERMINED.
- **Unit.** entry. **Kind.** ratio.
- **Scope.** E and U (canonical-record rule; canonical selection already prefers a verified DOI).
- **Applicability.** Entry types that are normally DOI-registered: `article`, `inproceedings`, `incollection`, `inbook`, `book`. Other types are not applicable: `misc`, theses, reports, preprints without a container, web pages, software, data. Their coverage is not expected and would bias the ratio. This list is part of the metric's versioned definition, not configuration. A PDF reference with an undetermined type is counted in `excluded_unknown`.
- **Missing-data policy.** An absent DOI counts as "no DOI" (in B, not in A); that is what the metric measures. An UNDETERMINED `doi` field (extraction could not read it) is counted in `excluded_unknown`. Whether a DOI *exists* at the registration agency is not a coverage question; it is part of the verification outcomes.
- **Example.** E: applicable {1, 2, 3, 4, 6, 7, 8} (`not_applicable` = 1, `roe19`), HAS_DOI {3, 4, 6}. A = 3, B = 7, `"0.428571"`. U: applicable {P1, C1, 6, 7, 8}, HAS_DOI {C1, 6}. A = 2, B = 5, `"0.400000"`.

### 5.16 `field_completeness`

- **Definition.** Share of required-field slots (subject × requirement of its entry type, §3.5) that are satisfied.
- **Measurement function.** `X = A / B`.
- **Numerator.** A = satisfied slots.
- **Denominator.** B = satisfied + unsatisfied slots.
- **Unit.** field (a requirement slot). **Kind.** ratio. **Stratified by.** `entry_type`, `field`, e.g. stratum `article/journal`, `book/author|editor`. The `field` value is the requirement as written in the table, with `|` between alternatives. The total (stratum `""`) sums all slots; it is not an average of the strata.
- **Scope.** E and U (canonical-record rule).
- **Applicability.** Subjects whose entry type has a row in the required-field table of the detected backend. Other subjects are `not_applicable` (counted per subject in the total only).
- **Missing-data policy.** An undetermined slot (no alternative PRESENT, at least one UNDETERMINED) is counted in `excluded_unknown`, in slots. A subject whose entry type is undetermined contributes no slots and is counted once in the total's `excluded_unknown`. Inherited values (via `crossref`/`xdata`) satisfy a requirement, as they do for bibtex and biber.
- **Example** (bibtex table). E: articles {3, 4, 6, 8} × 4 requirements = 16 slots, of which 15 are satisfied (entry 8 lacks `year`); inproceedings {1, 2} × 4 = 8 slots, all satisfied; book {7} × 4 = 4 slots, all satisfied; `misc` is not applicable.
  - Total: A = 27, B = 28, `"0.964286"`, `not_applicable` = 1.
  - Strata include `article/year` (3/4 = `"0.750000"`), `article/journal` (4/4 = `"1.000000"`) and `book/author|editor` (1/1).

### 5.17 `entry_completeness`

- **Definition.** Share of applicable subjects whose required fields are all satisfied.
- **Measurement function.** `X = A / B`.
- **Numerator.** A = subjects with every requirement satisfied.
- **Denominator.** B = applicable subjects without an undetermined requirement.
- **Unit.** entry. **Kind.** ratio. **Stratified by.** `entry_type`; total emitted.
- **Scope.** E and U.
- **Applicability.** As for `field_completeness`.
- **Missing-data policy.** A subject with any undetermined requirement and no unsatisfied one is counted in `excluded_unknown`. A subject with at least one unsatisfied requirement is incomplete regardless of other undetermined ones.
- **Example.** E: `article` 3/4 (`"0.750000"`), `inproceedings` 2/2, `book` 1/1; total A = 6, B = 7, `"0.857143"`, `not_applicable` = 1. U: `article` 2/3, `inproceedings` 1/1, `book` 1/1; total 4/5 = `"0.800000"`.

### 5.18 `verdict_distribution`

- **Definition.** Number of subjects per graded verification verdict (`Verdict`).
- **Measurement function.** `X = A`, with `breakdown[v]` = subjects whose `VerificationResult.verdict` is `v`.
- **Numerator.** A = Σ breakdown.
- **Denominator.** B = A.
- **Unit.** entry. **Kind.** distribution.
- **Scope.** E and U (the canonical record's verdict).
- **Applicability.** Subjects that have a `VerificationResult`. Subjects without one (the verification stage was not run, for example in `dedupe` or `extract`) are `not_applicable`. `NOT_CHECKED` is a bucket, because it is a recorded outcome (verification skipped by policy).
- **Missing-data policy.** None beyond applicability. `UNRESOLVED` (insufficient reachable coverage) is a bucket here. This metric reports outcomes as they are; it does not interpret them.
- **Example.** E: `{"UNRESOLVED":1,"VERIFIED":6,"VERIFIED_WITH_CORRECTIONS":1}`, A = 8. U: `{"UNRESOLVED":1,"VERIFIED":5}`, A = 6.

### 5.19 `verified_ratio`

- **Definition.** Share of conclusively verified subjects among the subjects whose verification reached a conclusion.
- **Measurement function.** `X = A / B`.
- **Numerator.** A = subjects with verdict `VERIFIED` or `VERIFIED_WITH_CORRECTIONS`.
- **Denominator.** B = subjects with any verdict except `UNRESOLVED` and `NOT_CHECKED`. B therefore includes `METADATA_MISMATCH`, `ID_POINTS_ELSEWHERE`, `IDENTIFIER_CONFLICT`, `HYBRID_SUSPECTED`, `AMBIGUOUS`, `UNVERIFIED` and `LIKELY_FABRICATED`.
- **Unit.** entry. **Kind.** ratio.
- **Scope.** E and U.
- **Applicability.** Subjects with a `VerificationResult` whose verdict is not `NOT_CHECKED`.
- **Missing-data policy.** `UNRESOLVED` means that not enough relevant providers were reachable (tri-state `unavailable`). It is a missing-data outcome and is counted in `excluded_unknown`, never as "not verified". `NOT_CHECKED` and missing results are `not_applicable`. The complement 1 − X is **not** a fabrication rate: most non-verified verdicts are metadata problems, and `LIKELY_FABRICATED` is reported only by `verdict_distribution`.
- **Example.** E: A = 7, B = 7, `"1.000000"`, `excluded_unknown` = 1. U: A = 5, B = 5, `"1.000000"`, `excluded_unknown` = 1.

### 5.20 `provider_outcome_distribution`

- **Definition.** Per provider, the number of subjects whose lookup ended `found`, `not_found` or `unavailable` (tri-state `Outcome`).
- **Measurement function.** `X = A`, with `breakdown[o]` = subjects whose `ProviderCoverage` row for this provider has outcome `o`.
- **Numerator.** A = Σ breakdown.
- **Denominator.** B = A.
- **Unit.** entry. **Kind.** distribution. **Stratified by.** `provider`, e.g. `crossref`, `openalex`. No total is emitted (`emits_total: false`): summing outcomes across providers would mix incomparable populations.
- **Scope.** `original_entries` only. Provider lookups are per record.
- **Applicability.** Subjects with a coverage row for the provider. Rows with `unavailable_reason = disabled` are `not_applicable`: a disabled provider was not consulted.
- **Missing-data policy.** `unavailable` is a bucket, not a missing value, because this metric is about reachability. Rate limits, 5xx responses, time-outs, anti-bot pages, offline cache misses and replay misses are all `unavailable`, never `not_found`.
- **Example.** Stratum `crossref`: `{"found":6,"not_found":1,"unavailable":1}`, A = 8.

### 5.21 `retraction_status_distribution`

- **Definition.** Number of subjects per publication-status outcome (`RetractionStatus`) of the retraction and update check.
- **Measurement function.** `X = A`, with `breakdown[s]` = subjects whose `VerificationResult.retraction.status` is `s`.
- **Numerator.** A = Σ breakdown.
- **Denominator.** B = A.
- **Unit.** entry. **Kind.** distribution.
- **Scope.** E and U.
- **Applicability.** Subjects with a `VerificationResult`.
- **Missing-data policy.** The negative value is `none_found` (with the sources checked), never "not retracted". `not_checked` and `ambiguous` are buckets. Readers must not merge `not_checked` into `none_found`.
- **Example.** E: `{"none_found":7,"not_checked":1}` (entry 8 has no identifier to check). U: `{"none_found":5,"not_checked":1}`.

### 5.22 `style_violation_count`

- **Definition.** Number of open issues (§2.6) raised by rules of category `style`, per rule.
- **Measurement function.** `X = A`.
- **Numerator.** A = number of open issues with `category = style` and `rule_id` ≠ `CP-STYLE-004`. Stratum = `rule_id`; the total sums the strata. `CP-STYLE-004` ("style engine unavailable") is excluded: it reports that no comparison was made, not a violation.
- **Denominator.** None.
- **Unit.** issue. **Kind.** count. **Stratified by.** `rule_id`; total emitted.
- **Scope.** `original_entries` only. Style issues concern the printed bibliography as it is, including duplicate entries.
- **Applicability.** A style was resolved for the run and its rendering was evaluated. When no style was resolved, or the rendering engine was unavailable (`RenderResult.status = unavailable`, `CP-STYLE-004` raised), the count is omitted and the diagnostic `stats.style_not_evaluated` is emitted (§2.3). `style_violation_rate` is then emitted with B = 0 and `value = null`.
- **Missing-data policy.** Counts are not normalized. Use `style_violation_rate` for comparisons between bibliographies.
- **Example.** Total 5. Stratum `CP-STYLE-001` 2, `CP-STYLE-005` 3. Evaluated rules without issues are emitted with 0 (§2.4): `CP-STYLE-002` 0, `CP-STYLE-003` 0.

### 5.23 `style_violation_rate`

- **Definition.** Per style rule, the share of evaluable subjects with at least one finding.
- **Measurement function.** `X = A / B`, from the rule's `RuleApplicability` row.
- **Numerator.** A = `findings`.
- **Denominator.** B = `passed + findings`.
- **Unit.** entry (rule subject: an entry, or the document for document-scope rules such as `CP-STYLE-002`). **Kind.** ratio. **Stratified by.** `rule_id`; total emitted, with A and B summed over the style rules of entry scope only. Document-scope rules have one subject, and mixing scopes would change the unit.
- **Scope.** `original_entries` only.
- **Applicability.** Style rules other than `CP-STYLE-004` that have a `RuleApplicability` row. Subjects for which the rule's preconditions are not true are counted in `not_applicable` (`RuleApplicability.not_applicable`).
- **Missing-data policy.** `excluded_unknown = not_evaluable + unknown`. That covers subjects whose required evidence (rendered output) was missing or `unavailable`, and subjects whose conditions evaluated to unknown under Kleene logic. When the style engine is unavailable, every subject is not evaluable, B = 0 and the value is `null`.
- **Example.** `CP-STYLE-001`: evaluated 8, `not_applicable` 0, `not_evaluable` 1 (a reference the PDF extractor could not align), `passed` 5, `findings` 2, `unknown` 0. This gives A = 2, B = 7, `"0.285714"` and `excluded_unknown` = 1.

---

## 6. Mapping to `MetricDefinition` and `MetricValue`

The models are in `src/citeproof/model/metrics.py`.

**`MetricDefinition`** (one YAML document per metric in `data/metrics/<key>.yaml`):

| Section 5 heading | Field |
|---|---|
| key | `key` |
| Definition | `definition` |
| Measurement function | `measurement_function` |
| Numerator | `numerator: {id: A, description}` |
| Denominator | `denominator: {id: B, description}` (omitted for counts) |
| Unit | `unit` (`MetricUnit`) |
| Kind | `kind` |
| Scope | `populations` (sorted, unique) |
| Stratified by | `stratified_by` (from `STRATUM_DIMENSIONS`), `emits_total` |
| Applicability | `applicability` |
| Missing-data policy | `missing_data_policy` |
| Shared data used (venue lists, required-field table, provider data) | `evidence_dependency` |
| ISO/IEC 25012 characteristic (optional) | `iso25012_characteristic`, e.g. `completeness` for `doi_coverage`, `field_completeness` and `entry_completeness` |

`version` follows semantic versioning:

- **Major**: changes the numerator, the denominator or applicability (e.g. adding an entry type to `doi_coverage`).
- **Minor**: adds a stratum or a bucket vocabulary.
- **Patch**: changes wording only.

**`MetricValue`** (one per key × population × stratum; `AnalysisResult.metrics`):

| Field | Meaning |
|---|---|
| `key`, `version` | from the definition |
| `kind` | from the definition |
| `population` | `original_entries` or `unique_publications` |
| `stratum` | `""` (total) or `/`-joined dimension values |
| `numerator`, `denominator` | A and B as exact integers (`denominator = null` for counts) |
| `value` | `ratio_value(A, B)`, `str(A)` for counts, `null` for distributions and for B = 0 |
| `excluded_unknown` | subjects (or slots for `field_completeness`) with unknown values (§2.3) |
| `not_applicable` | subjects for which the metric is not applicable |
| `breakdown` | distribution buckets |

Validators enforce the following. A ratio's value equals `ratio_value` and its numerator does not exceed its denominator. A count's value is its numerator. A distribution's breakdown sums to the numerator and its value is `null`. Only distributions carry a breakdown. B = 0 implies `value = null`. `stratum` matches its grammar. `(key, population, stratum)` is unique and sorted in `AnalysisResult`. Tests: `tests/test_review_contracts.py::test_metric_values_are_consistent` and `tests/test_metrics_contract.py`.

The JSON report contains every `MetricValue`. The CSV export `metrics.csv` has the fixed columns `key, version, population, stratum, kind, numerator, denominator, value, excluded_unknown, not_applicable`. Breakdowns go to `metrics_breakdown.csv` with the columns `key, population, stratum, bucket, count`. The HTML statistics page shows the definition, A/B, population, applicability and `excluded_unknown` next to every value (ARCHITECTURE §19).

---

## 7. Metrics that are deliberately not provided

- **Composite quality or health scores**, e.g. "bibliography score 87/100" or "reference quality index". They need weights, which the specification forbids, and they hide which fact is behind a number.
- **Severity-weighted issue totals**, e.g. error = 5, warning = 2. Issue counts per rule and severity are available as plain counts in the issue list.
- **A "fabrication rate"** as a ratio over all entries. Absence of search results is never evidence of fabrication. `LIKELY_FABRICATED` is a verdict bucket with its own strict conditions (VERIFICATION_PROTOCOL), and a rate over it would invite exactly the misreading the protocol prevents.
- **Average or median citation age** relative to the wall clock. A future version may define an age metric against the run's `as_of_date` (never the wall clock). It is not part of 1.0.
- **Author or venue "impact"** (citation counts from OpenAlex/Semantic Scholar, h-indices). This is not bibliography quality, and it would add provider-dependent facts unrelated to verification.
- **Imputed values**: no metric fills a missing year, type or venue from another source to raise coverage.

---

## 8. Changing a metric

1. Edit this document first, then the YAML, bumping `version` (§6).
2. The packaged metric data hash changes, so `versions.data` and the result hash change. Old reports remain interpretable through the `version` recorded in every `MetricValue`.
3. Add or update a golden test over the running example (§4.1) in `tests/`. The example values in section 5 are the expected outputs of that test.
