# CiteProof verification protocol

Status: normative, revision 2 (2026-12-11). Verdict policy version `1.0.0` (`VerdictConfig.policy_version`). Companion to ARCHITECTURE.md section 5.7.

This document specifies the exact, deterministic algorithm that verifies **one reference**. The following are the executable form of this document:

- the models in `src/citeproof/model/verdict.py` (`SIGNAL_CATALOGUE`, `ProviderCoverage`, `VerdictThresholds`, `ProviderRelevanceTable`, `VerificationResult`) and `src/citeproof/model/matching.py`
- the configuration in `src/citeproof/config/models.py` (`MatchingConfig`, `VerdictConfig`, `PrivacyPolicy`, `ProviderConfig`)
- the packaged table `src/citeproof/data/verification/provider_relevance.yaml`

Where this text and those validators disagree, the validators win and this document is a bug.

There is no learned component anywhere in this protocol: no weighted "suspicion score", no probability, no model. Every number is a configured constant (section 17). Every decision is either the first matching row of a fixed table or a comparison of an integer sum with an integer threshold. Every fact a decision uses carries evidence.

Section numbers 2 to 7 are referenced from code and from ARCHITECTURE.md and must stay stable.

---

## Contents

0. Algorithm overview and determinism rules
1. Inputs and vocabulary
2. Signal catalogue
3. Correctable-differences predicate
4. Hybrid definition
5. Provider relevance by work kind
6. Documented not-found rules
7. Verdict decision table
8. Normalization
9. Provider query plan
10. Candidate scoring
11. Hard identity constraints and the candidate decision
12. Best candidate, version policy and ambiguity
13. Abstention rules
14. Field-level correction rules
15. Retraction status protocol
16. Evidence requirements per decision
17. Configuration and default thresholds
18. Worked examples
19. Relation to the code contracts

---

## 0. Algorithm overview and determinism rules

### 0.1 The algorithm for one reference

The stages `normalize`, `retrieve`, `resolve` and `verdict` (ARCHITECTURE.md section 4) execute these steps in this order. Each step is pure except step 3, which talks to providers through the transport stack.

| Step | What happens | Section | Code |
|---|---|---|---|
| 1 | Normalize the entry: title keys, names, venue, DOI readings, arXiv id, pages, years, work kind, version class. | 8, 1.1 | `core.normalize.*` |
| 2 | Plan the provider requests: identifier phase, then search phase, per work kind, within budgets and the privacy policy. | 9 | `core.matching.queries` |
| 3 | Execute the plan. Every answer is tri-state (`found` / `not_found` / `unavailable`) and backed by evidence. Build one coverage row per consulted provider. | 9.5, 9.6 | `providers.*`, transport stack |
| 4 | Build candidates, normalize provider records, and assign work clusters and version relations. | 1.3, 8.7 | `core.matching.resolver` |
| 5 | Score every candidate: comparators, Fellegi–Sunter weights, SBMV validation. | 10 | `core.matching.comparators`, `scoring` |
| 6 | Evaluate the hard identity constraints and decide MATCH / POSSIBLE / ABSTAIN / NON_MATCH per candidate. | 11 | `core.matching.constraints`, `resolver` |
| 7 | Select the best candidate, apply the version policy, and test ambiguity. | 12 | `core.matching.resolver` |
| 8 | Extract signals. | 2, 4 | `core.verdict.signals` |
| 9 | Apply the decision table. | 7, 13 | `core.verdict.policy` |
| 10 | Compute field differences. | 3, 14 | `core.verdict.policy`, `core.corrections.planner` |
| 11 | Determine retraction status (orthogonal to the verdict). | 15 | `core.verdict.retraction` |

### 0.2 Determinism rules

These rules apply to every step. Each is a requirement on the implementation and is covered by tests.

1. **Records are processed in `record_sort_key` order.** Within a record, requests are issued in plan order (section 9). A per-run request budget is therefore exhausted at the same point on every run with the same inputs.
2. **Scores are rounded before comparison.** Every similarity is a `Score` (rounded to 6 decimal places, `rapidfuzz` scores divided by 100 first). Thresholds are inclusive (`score >= threshold`). The agreement *level* is recorded next to the raw score, so a last-ulp difference cannot change a decision silently.
3. **Weights are integers.** All weights are integer milli-bits. Sums are exact and independent of summation order.
4. **Every ordering has a total tie-break.** Candidates: `(-total_weight, candidate_id)`. Provider result rank is informational only. Library tie order (for example `rapidfuzz.process.extract`) is never relied on.
5. **Every comparator, constraint and rule id is versioned** (`title.indel_ratio@1`, `year.tolerance@1`, `doi_ra.does_not_exist@1`). Changing behaviour means a new version id and a `policy_version` bump.
6. **The clock is never read.** The only notion of "today" is the run's `as_of_date` (ARCHITECTURE.md section 10).
7. **Sets never reach output.** Every collection that reaches a result is a sorted tuple.

---

## 1. Inputs and vocabulary

For one reference (a `BibRecord`) the policy receives:

- **The entry view.** These are the normalized fields, the structured views (`authors`, `identifiers`, `issued`) and their `Uncertainty`.
- **The entry's work kind** (section 1.1) and **version class** (section 1.2).
- **Candidates and match results.** Each candidate has a `MatchResult`: comparisons, constraint outcomes, an integer `total_weight`, a decision (`match`, `possible`, `abstain`, `non_match`), a `work_cluster_id` and a trace.
- **Coverage.** There is one `ProviderCoverage` row per consulted provider: its role, outcome, reason, request count and `relevant_to_work_kind`. A provider that was not consulted for this reference (not in the plan, or skipped by the early-stop rule of section 9.4) has no row.
- **Identifier lookup results.** These include doi.org/ra for every DOI reading.
- **Retraction evidence.** This feeds `RetractionReport` only and never the verdict.
- **Thresholds.** These are `VerdictThresholds` (from `VerdictConfig`, never below the floors of 2 and 2), the `MatchingConfig` values, and the relevance table version.

**Reachable.** A provider is *reachable* for this reference when all of these hold:

- its coverage outcome is `found` or `not_found`
- it sent at least one request
- its role is `search_registry`
- `relevant_to_work_kind` is true

`reachable_search_providers()` returns the distinct names of the reachable providers. doi.org/ra (`registration_agency`), arXiv (`id_registry`) and datasets never count.

### 1.1 Work kind of an entry

`core.normalize.records` derives the work kind. The first matching rule wins. The order matters: notice titles and preprint markers are tested before the entry type, because `@article{..., journal = {arXiv preprint arXiv:1706.03762}}` (the Google Scholar export form) is a preprint, not a journal article.

| # | Entry | Work kind |
|---|---|---|
| 1 | The normalized title matches the notice grammar (section 8.1, `NOTICE_RE`) | `notice` |
| 2 | Any of: the DOI has prefix `10.48550`; `eprint` with `archiveprefix`/`eprinttype` = `arXiv` and no container other than a preprint venue; the container (`journal`, `journaltitle`, `booktitle`, `howpublished`, `publisher`) matches the preprint-venue grammar (section 8.3, `PREPRINT_VENUE_RE`) | `preprint` |
| 3 | `@article` with `journal`/`journaltitle` | `journal_article` |
| 4 | `@inproceedings`, `@conference` | `proceedings_article` |
| 5 | `@incollection`, `@inbook` | `book_chapter` |
| 6 | `@proceedings`, `@collection` | `edited_book` |
| 7 | `@book`, `@mvbook` | `book` |
| 8 | `@phdthesis`, `@mastersthesis`, `@thesis` | `thesis` |
| 9 | `@techreport`, `@report` | `report` |
| 10 | `@dataset` | `dataset` |
| 11 | `@software` | `software` |
| 12 | `@standard` | `standard` |
| 13 | `@online`/`@misc` with a `url` and none of the above | `webpage` |
| 14 | any other type | `other` |
| 15 | a PDF reference whose type could not be inferred at confidence HIGH or better | `unknown` |

A provider record's work kind comes from the provider's type vocabulary (section 8.7).

### 1.2 Version class

Every work kind has a version class:

- `preprint` for the kind `preprint`
- `any` for `other` and `unknown`
- `published` for every other kind

Two version classes are *compatible* when they are equal or either one is `any`. The version class drives the version policy (section 12.2) and the `version.class@1` constraint (section 11).

### 1.3 Work clusters and version relations

**Work cluster.** Candidates that share a normalized DOI, an arXiv base id (without version), a PMID or a DBLP key form one work cluster, computed transitively over these identifiers only. A DOI `10.48550/arxiv.<id>` and the arXiv id `<id>` are the same identifier. The cluster id is the lexicographically smallest member identifier, written `arxiv:...`, `dblp:...`, `doi:...` or `pmid:...`. A candidate without any shared identifier forms its own cluster, `cand:<candidate_id>`. Clusters are computed before any ambiguity test and before counting agreeing sources.

**Aggregator identifiers (`resolve.aggregator_identifier@1`).** An identifier that an aggregator record (OpenAlex, Semantic Scholar) carries joins the cluster only when no registry or DBLP record that holds the same identifier is more than one year apart from the aggregator record. An aggregator that mixes the 1986 year of a chapter with the DOI of its 1988 reprint therefore does not put the two versions in one cluster. Two editions of a book are never one cluster: their DBLP keys and DOIs differ, and the cluster is built from identifiers only.

**Version relation.** Two clusters `c1` and `c2` are *version-related* when one of the following holds. The relation is evaluated pairwise and is **not** transitive, so a preprint can never chain two different published works together (the same guarantee as the duplicate engine's cannot-link rule, docs/research/11 section 2.4).

1. **Registry relation evidence** links an identifier of `c1` to an identifier of `c2`:
   - Crossref `is-preprint-of`, `has-preprint`, `is-version-of`, `has-version`, `is-identical-to`. `is-preprint-of` counts only when the subject record is `posted-content` with subtype `preprint`, because figshare supplements also assert it (docs/research/11 section 3.1).
   - DataCite `IsVersionOf`, `HasVersion`, `IsPreviousVersionOf`, `IsNewVersionOf`, `IsIdenticalTo`, `IsPreprintOf`, `HasPreprint`, with `relatedIdentifierType = DOI`.
   - arXiv `<arxiv:doi>` (relation `arxiv:doi`) and, when it is absent, a DOI written in `<arxiv:journal_ref>` after `doi:` or a resolver URL (relation `arxiv:journal_ref`; the rest of the journal reference is free text and is not read; a `10.48550` DOI is arXiv's own and is ignored).
   - One OpenAlex work whose `ids`/`locations` contain identifiers of both clusters.
2. **The deterministic preprint predicate** (docs/research/11 section 2.5): exactly one of the two is of version class `preprint`; the title level between them is `exact` or `near`; the author level is `all_family`; and the preprint's earliest year is not later than the published record's latest year.
3. **A merged work and its published record (`resolve.merged_work_version@1`).** One member is an aggregator record flagged `openalex.preprint_doi_moved` (an OpenAlex work that holds an arXiv preprint and its published version, with neither one's identifier as its own, section 13, A27), and the other is a journal or proceedings article of a registry of record (Crossref, DataCite, DBLP, arXiv or PubMed; never an aggregator or a plugin provider); the title level between them is `exact` (a `near` title holds for sibling papers by the same authors, "Fast ..." and "Faster ...", "Part I" and "Part II"), the author level is `all_family`, the years are at most one apart, and the venue level is not `diff` (a journal extension or a paper at another conference is another version). The registry record is then the published half of the merged work, not a competing work. A preprint-class record (DBLP CoRR, arXiv), a data set, software, a book or a report never qualifies through this rule, so a preprint record still never confirms a published citation. When the merged work is the strongest match and the related registry record would replace it as the best match (section 12.1, `version_adjusted`), the registry record must compare with the entry at least as well as the merged work on title, year and venue; otherwise (a student abstract, a workshop paper with the same title) the merged work stays the best match, uncertified (A27).

**Preprint-of.** Some of these links also say *which* version is the published one: they point from a preprint to its published version (`preprint_of`, the rule context's `entry.published_version_doi`). They are Crossref `is-preprint-of` (only on a `posted-content` preprint), DataCite `IsPreprintOf`, DataCite `IsVersionOf` **on a preprint record** (arXiv's DataCite records name the journal DOI an author supplies with `IsVersionOf`; on any other record `IsVersionOf` only names another version, for example a Zenodo version naming its concept DOI), arXiv `arxiv:doi` and arXiv `arxiv:journal_ref`. A target that is the record's own DOI or a `10.48550` DOI is never a published version.

A conference paper and its extended journal version are **not** version-related. They are different publications (docs/research/11, Faster R-CNN NIPS 2015 / TPAMI 2017).

---

## 2. Signal catalogue

Every signal code, its independence group and its maximum strength are fixed in `SIGNAL_CATALOGUE`. A policy may emit a signal at a *lower* strength than its maximum, never higher. Signals in the same group count once. Every signal records `basis_fields` (the entry fields it relied on) and `basis_confidence` (the lowest confidence among them). A STRONG signal requires `basis_confidence` ∈ {`exact`, `high`} and at least one `EvidenceRef`.

### 2.1 DOI readings (applies to `doi.*` and `id.*`)

Every DOI is normalized by the steps of section 8.4 before any registry lookup. That procedure produces an ordered, de-duplicated set of **readings**: the base reading plus one reading per alternative (dehyphenation at an ambiguous line break, `Uncertainty.alternatives`). Every reading is checked at doi.org/ra. `Signal.readings_checked` lists them. An identifier "does not exist" only if **every** reading is reported absent.

At most `MAX_IDENTIFIER_READINGS` (4) readings are checked. If an identifier has more, the first four in reading order are checked and the basis confidence of any signal about that identifier is MEDIUM, so it can never be STRONG.

### 2.2 Codes

| Code | Group | Max strength | Emitted when (all conditions) |
|---|---|---|---|
| `doi.not_registered` | `doi_ra` | strong | doi.org/ra answered (not `unavailable`) for every reading of the entry's DOI, and every answer is the documented "DOI does not exist" status (`not_found_rule = doi_ra.does_not_exist@1`). The DOI field has confidence ≥ HIGH. The signal references the `doi_ra` evidence. |
| `id.not_registered` | `id_resolution` | strong | A non-DOI identifier (arXiv id, PMID, DBLP key, OpenAlex id, Semantic Scholar paper id or CorpusId; never a PMCID, which Europe PMC does not own) is NOT_FOUND by its owning registry under a documented `not_found_rule`, for every reading. For arXiv: DataCite answered 404 for `10.48550/arxiv.<id>` **and** arXiv answered `totalResults = 0`. Only for identifier types permitted by the privacy policy. |
| `id.resolves_to_other_work` | `id_resolution` | strong | An identifier lookup is FOUND and the resolved record is another work: title similarity (section 10.2) below `title_similar`, **and** either no author family overlap (section 8.2) or a year gap (section 8.6) greater than `year_tolerance`. Needs entry title and authors or year at confidence ≥ HIGH; otherwise the signal is not emitted. Never emitted when one title contains the other token for token and the shorter has at least four tokens (`title.contained@1`: a typeset title that absorbed the author list still names the record's work), nor when another registry's record for the same identifier agrees with the entry (`id.agreement@1`: the disagreeing copy is a deposit error, and its candidate stays NON_MATCH), nor for an alternative reading of an entry identifier of which another reading was looked up and is a MATCH (`signal.reading_confirmed@1`: a DOI cut at a line break, `10.4018/ijcee` for the confirmed `10.4018/ijcee.2011040104`, names the journal, not a second work). |
| `search.no_candidate` | `search` | strong | The entry has a title with confidence ≥ HIGH and a work kind with ≥ 2 relevant registries. A search was planned. At least `min_reachable_providers` distinct reachable providers answered their search. **No candidate from any provider and any retrieval mode has `total_weight ≥ lower`**, whatever its decision. A candidate that failed a hard constraint still blocks this signal. The signal cites the search evidence of every reachable provider. **Title markup (`signal.title_markup@1`):** the signal is strong only when the entry's title, as searched and as written, carries no math or markup residue: no `$`, no backslash command, no `^{` or `_{`, no MathML tag, no unbalanced brace, and no math macro name fused to its argument after the backslash was lost (`sqrts`, `mathrmTeV`, `mathbf…`, `varvec…`). Registries do not index such residue, so a search for it can miss a real work. With residue the signal is emitted **moderate** (its detail names the residue) and never counts as a strong group. |
| `hybrid.fields_from_two_works` | `hybrid` | strong | The two-works predicate H1 (section 4) holds. |
| `hybrid.authors_disjoint_on_exact_title` | `hybrid` | strong | Predicate H2 (section 4) holds. |
| `venue.not_publishing_in_year` | `venue` | moderate | At least 2 reachable registries know the venue (ISSN or exact normalized container title), and none lists any work in that venue for the cited year. Not emitted in 1.0 (no provider plans the venue query); reserved. |
| `venue.issn_unregistered` | `venue` | moderate | The cited ISSN has a valid check digit but is unknown to every reachable registry that supports ISSN lookups. Reserved in 1.0, like the previous row. |
| `internal.doi_prefix_venue_mismatch` | `internal` | weak | The DOI prefix belongs to a registrant that, according to the resolved or searched records, does not publish the cited venue. |
| `internal.year_after_as_of_date` | `internal` | weak | The cited year is later than the year of the run's `as_of_date`. |
| `internal.page_range_implausible` | `internal` | weak | The page range is descending after expansion (section 8.8), or longer than `PAGE_RANGE_MAX` (500) pages for a journal or proceedings article. |

Moderate and weak signals never count towards the strong-group requirement. They are reported for explanation and feed rules.

---

## 3. Correctable-differences predicate

A field difference is *correctable* when it is a known kind of citation sloppiness that leaves the identity of the work unchanged. `VERIFIED_WITH_CORRECTIONS` requires that the best candidate is a MATCH and that **every** difference between the entry and the adopted record (section 14.1) is correctable. A difference that is not correctable is *identity-relevant* and leads to row 8 (`METADATA_MISMATCH`).

Differences are computed on normalized values (section 8). "Missing" means that the entry has no value or its value has confidence UNKNOWN. A field is compared only when the adopted record has a value for it. When the best candidate's version class differs from the entry's (section 12.2), the version-specific fields (`journal`/`booktitle`, `volume`, `number`, `pages`, `publisher`, `doi`, entry type) are not compared at all.

**What is not a difference.** These produce no `FieldDiff` and do not affect the verdict:

- title differences in capitalization, braces, LaTeX markup, diacritics, punctuation or a retraction stamp. Capitalization is the domain of the consistency rules (`CP-CONS`). Spaces next to a punctuation mark are no difference either (`title.punctuation@1`: a deposit's "ent ‐6,7‐ seco ‐kaurane" against a reference's "ent-6,7-seco-kaurane").
- author differences only in given names, initials, diacritics, particles position or `Jr.`, and author lists truncated with `and others`/`et al.` whose given prefix matches
- an entry year equal to any year in the record's year set (section 8.6)
- container values that are equivalent (section 8.3), including abbreviation versus full title
- DOI differences only in case or resolver prefix

| Field | Correctable iff |
|---|---|
| `year` / `date` | the entry is missing, or the distance to the record's year set is ≤ `year_tolerance` |
| `pages` | always (pages are never identity-relevant on their own) |
| `volume`, `number`/`issue`, `month` | always |
| `journal` / `booktitle` (container) | the entry is missing. A non-equivalent container is identity-relevant: the entry claims a different venue. |
| `publisher`, `address`, `issn`, `isbn`, `url` | always |
| `doi` | the entry has **no** DOI. A different DOI is never correctable (rows 2, 3 and 8). |
| `title` | the entry title equals the record's main title (the part before the first `:`) and the record has a subtitle with ≥ 1 token, and the main title has ≥ 4 tokens; or the two titles are the same words once punctuation marks are deleted (`title.punctuation@1`: "SU4" for "SU(4)", "Maz'ya" for "Mazya", "waste-water" for "wastewater"; at least eight letters and digits); the title is then proposed. Words run together or split apart ("ofent" for "of ent") and any other token difference are identity-relevant. |
| `author` | the entry is missing. Missing, extra or reordered family names are identity-relevant. |
| entry type | the entry type is `misc`, `unpublished` or `online` and the record's work kind is more specific. Any other type conflict is identity-relevant, except that an entry whose title makes it a notice ("Erratum to ...") and a record whose own title is a notice of the same grammar agree when the record's type maps to the entry's written type (`verdict.notice_type@1`: Crossref files most errata as `journal-article`, cited as `@article`). |

A diff to a correctable field becomes a `FieldDiff` with `basis = identifier_lookup` when the best candidate was retrieved by looking up an identifier already present in the entry, and with `basis = search_match` otherwise. Diffs to identity fields (`IDENTITY_FIELDS`) with `search_match` are always `SUGGEST`. This includes adding a DOI that was found by search. See section 14 and ARCHITECTURE.md section 5.5.

---

## 4. Hybrid definition

A reference is a hybrid when parts of it describe one work and other parts describe a different work. Two predicates define it. Either one makes the hybrid predicate hold (row 4).

**Field groups.** Partition the entry's fields into four groups:

- `T` = {title}
- `A` = {authors}
- `V` = {container, year, volume, issue, pages}
- `I` = {doi, other identifiers}

A group *agrees* with a candidate when every field of the group that is present on both sides has comparator level `exact`, `near`, `all_family`, `same` or `pm1`, and at least one field of the group is present on both sides. A group *disagrees* when at least one field has level `diff` or `none`. Missing fields neither agree nor disagree.

**H1, fields from two works.** There are two candidates `X` and `Y` such that all of these hold:

1. `X` and `Y` are in different work clusters and are not version-related (section 1.3). Each was reached with evidence.
2. There are two non-empty, disjoint sets of field groups `Sx` and `Sy` such that every group in `Sx` agrees with `X` and disagrees with `Y`, and every group in `Sy` agrees with `Y` and disagrees with `X`.
3. `Sx ∪ Sy` contains `T`, and it contains `A` or `I`. A hybrid must split the identity-bearing fields, not only venue details. In addition (`hybrid.sides@1`), each of `Sx` and `Sy` contains an identity-bearing group (`T`, `A` or `I`), and `Sx ∪ Sy` contains `A`: a year or venue that agrees with another record (another edition, a series volume, another paper of the same issue) is a coincidence, not a second work. The authors group counts as agreeing with a candidate only when the agreement rests on more than one name (`hybrid.author_side@1`): both lists have at least two family names, or both have exactly one and neither is truncated ("et al."). An `all_family` level over a list cut to its first name ("Asadi, P. A. A., et al." against a single-author record by an Asadi; "Lander ES, Linton LM, Birren B, et al." against another paper by Eric S. Lander) is another paper by an author of that name, not a second work the reference took its authors from. Neither `Sx` nor `Sy` may be the identifier group alone (`hybrid.identifier_side@1`): a DOI that lands on another work while every other field agrees with one work is a wrong identifier, stated by `id.resolves_to_other_work`.
4. The partial weight of `Sx` against `X` and the partial weight of `Sy` against `Y` are both ≥ `lower`. A partial weight is the sum of the comparison weights of the fields in the groups.
5. Neither `X` nor `Y` is a MATCH for the whole entry. If one of them is, the case is a MATCH with differences (rows 6–8).
6. The entry fields in `Sx ∪ Sy` have confidence ≥ HIGH.

When H1 holds, the policy emits `hybrid.fields_from_two_works` citing both candidates' evidence, and `MatchResult.trace` records `Sx` and `Sy`.

**H2, authors disjoint on an exact title.** There is a candidate `X` such that all of these hold:

1. The normalized title key of `X` equals the entry's (level `exact`).
2. The title key has at least `HYBRID_MIN_TITLE_TOKENS` (5) tokens that are not in the packaged English stopword list. Short generic titles ("Deep learning") are excluded because different works share them.
3. Both author lists are complete (no `and others`, `ProviderRecord.authors_truncated` false), both have confidence ≥ HIGH, neither contains a corporate (`literal`) name, and no person of one list may be a person of the other (section 8.2 step 8).
4. The entry lists at least `HYBRID_MIN_AUTHORS` (2) persons. With a single listed author, a different name on the exact-title record is as likely a wrong or misspelled author (an identity error that row 8 reports) as a second work (`khan`, `pinner`).
5. `X` is a journal article, a proceedings article or a preprint. A book, chapter, review, data set or record of unknown type with the same title by other people is another kind of work with the same name.

When H2 holds, the policy emits `hybrid.authors_disjoint_on_exact_title` citing the evidence of `X`.

**Scope (`hybrid.scope@1`).** H1 and H2 are evaluated only for entries whose work kind is a journal or proceedings article. Books, chapters, theses, reports and notices share titles with reviews, reprints, other editions and series volumes by other people (`cassidy`: "Handbook of Attachment"; `bowlby`, `churchward`, `fabrega` a thesis), so an exact title by other authors is no evidence of a merged reference there.

**Precedence.** The policy evaluates H1 and H2 only when no candidate is a MATCH. A MATCH always takes precedence over a hybrid suspicion: its differences are handled by rows 6–8.

---

## 5. Provider relevance by work kind

Only *relevant* search registries count towards coverage (section 1). A registry is relevant for a work kind when a work of that kind is expected to be indexed there, so that its silence carries information. The table is packaged data, `data/verification/provider_relevance.yaml`, version 1.0.0. Its SHA-256 is recorded in `SoftwareVersions.data`, and its version is recorded in every `VerificationResult.relevance_table_version`.

| Work kind | Relevant registries (1.0.0) | Can reach `LIKELY_FABRICATED`? |
|---|---|---|
| `journal_article` | crossref, openalex | yes |
| `proceedings_article` | crossref, openalex | yes |
| `book_chapter` | crossref, openalex | yes |
| `edited_book` | crossref, openalex | yes |
| `notice` | crossref, openalex | yes |
| `preprint` | datacite, openalex | yes |
| `book` | crossref | no (fewer than 2) |
| `dataset`, `software` | datacite | no |
| `thesis`, `report`, `standard`, `webpage`, `other`, `unknown` | none | no |

Rationale:

- DBLP is a domain registry for computer science. Its silence outside computer science is expected, so it never counts, although its *matches* are used.
- arXiv is an identifier registry. Preprints are covered through DataCite (10.48550 DOIs) and OpenAlex.
- Books, theses, reports, standards and web pages have poor and uneven registry coverage. Fewer than two relevant registries means they can only become `UNVERIFIED`, never `LIKELY_FABRICATED`. This is deliberate: the false-accusation rate matters more than recall for these kinds.
- Proceedings articles count Crossref as relevant although NeurIPS, ICML and ICLR have no Crossref DOIs (docs/research/01 section 6.1). This is safe because `search.no_candidate` alone can never produce `LIKELY_FABRICATED`: a second, non-search strong group is required (section 7.2).
- Semantic Scholar, PubMed and Europe PMC are implemented but are **not** in the table yet. They are added in a new table version only after calibration (ARCHITECTURE.md open issue 6; EVALUATION.md section 7.2). Until then they never count towards fabrication coverage. Semantic Scholar misses are not informative (coverage gaps, keyless 429s).

The table must list every `WorkKind`. `ProviderRelevanceTable` rejects incomplete tables.

---

## 6. Documented not-found rules

A provider may declare `NOT_FOUND` only under a versioned rule. The rule ids below are the initial set. Each one is confirmed by a recorded fixture when its provider is implemented (ARCHITECTURE.md open issue 8). Everything else is `UNAVAILABLE`, or a search answer without a usable candidate.

| Rule id | Provider | Response |
|---|---|---|
| `doi_ra.does_not_exist@1` | doi_ra | HTTP 200 JSON. The entry for the DOI has `status: "DOI does not exist"`. A sent DOI missing from the answer (an empty list, a dropped DOI) is `UNAVAILABLE(unexpected_response)`, never NOT_FOUND: doi.org answers every DOI it was sent, a nonexistent one included (`batch_absence_means = "unknown"`). Any other `status` value is `UNAVAILABLE(unexpected_response)`. |
| `crossref.404_text_plain@1` | crossref | HTTP 404 with `content-type: text/plain` and the body `Resource not found.`. An HTML 404 is `UNAVAILABLE(unexpected_response)`. |
| `crossref.search_no_items@1` | crossref | HTTP 200 `work-list` JSON whose `message.items` is empty and whose `message.total-results` is the integer 0: a search that was answered without a candidate. An empty page with any other total is `UNAVAILABLE(unexpected_response)`. |
| `datacite.404_json@1` | datacite | HTTP 404 whose JSON:API body has an `errors[]` item with `status` "404". A 404 with any other body is `UNAVAILABLE(unexpected_response)`. |
| `datacite.search_empty@1` | datacite | HTTP 200 search answer with `data: []` and `meta.total = 0`. An empty page with `meta.total > 0` is `UNAVAILABLE(unexpected_response)`. |
| `openalex.404_singleton@1` | openalex | HTTP 404 with a JSON body `"error": "Not Found"` on a singleton `/works/doi:...` or `/works/W...` request. An HTML 404 is `UNAVAILABLE(unexpected_response)`. Absence from a `filter=doi:` batch is never NOT_FOUND: the DOI is re-tried singly. |
| `openalex.search_no_results@1` | openalex | HTTP 200 JSON title search with `meta.count = 0` and `results = []`. With `meta.timed_out` true the answer is `UNAVAILABLE(timeout)`; empty `results` with a positive count is `UNAVAILABLE(unexpected_response)`. |
| `arxiv.total_results_zero@1` | arxiv | HTTP 200 Atom with `opensearch:totalResults = 0` and no entry for an `id_list` query. An Atom error entry (`<id>https://arxiv.org/api/errors</id>` or `<title>Error</title>`) is `UNAVAILABLE(server_error)`. |
| `dblp.404_key@1` | dblp | HTTP 404 on `/rec/{key}.xml` whose body is DBLP's own error page, recognised by its `<title>dblp: error 404</title>` (not an Anubis page; any other 404 page, such as the front-end server's Apache page, is `UNAVAILABLE(unexpected_response)`). HTTP 202 and any Anubis page are `UNAVAILABLE(anti_bot)`. |
| `dblp.search_no_hits@1` | dblp | HTTP 200 JSON publication search with `result.hits.@total = "0"` and no `hit`. |
| `semanticscholar.404_paper@1` | semanticscholar | HTTP 404 JSON `{"error": "Paper with id <id> not found"}` on a `/paper/{id}` lookup. Semantic Scholar has coverage gaps, so this is a coverage fact for Semantic Scholar only. A `null` in a `/paper/batch` answer is never NOT_FOUND: the id is re-tried singly. |
| `semanticscholar.404_title_match@1` | semanticscholar | HTTP 404 JSON `{"error": "Title match not found"}` on `/paper/search/match`: a search answered without a candidate. |
| `pubmed.esummary_uid_error@1` | pubmed | HTTP 200 ESummary JSON whose `result.<pmid>` is `{"uid": "<pmid>", "error": "cannot get document summary"}` without a `title`. Any other `error` text, a missing `result.<pmid>`, or a `uid` that does not echo the requested PMID is `UNAVAILABLE(unexpected_response)`. |
| `europepmc.hit_count_zero@1` | europepmc | HTTP 200 search JSON with `hitCount = 0`, an empty `resultList.result`, and a `request.queryString` equal to the query that was sent (Europe PMC also answers `hitCount 0` to a malformed query). Europe PMC does not own DOIs: this means only "Europe PMC has no record". |
| `retraction_watch.no_row@1` | retraction_watch | DATASET evidence: the installed Retraction Watch index has no row whose original-paper or notice DOI/PMID equals the key. It means "no Retraction Watch record", never "not retracted". Datasets never count towards coverage. |

Two facts about routing:

- A Crossref 404 for a DOI whose registration agency is not Crossref is a routing fact. It is never a non-existence signal. CiteProof does not send that request in the first place (section 9.2).
- Existence of a DOI is decided by doi.org/ra only. A registry 404 for a DOI that doi.org/ra lists as registered with that registry is recorded as the trace step `identifier.doi.registry_inconsistent` and produces no signal. The DOI then counts as not checked (row 9), like a registered DOI of an agency without a 1.0 registry (mEDRA, JaLC, KISTI, ...) that the OpenAlex singleton does not return: its record could not be read.
- The search rules (`*.search_*`, `semanticscholar.404_title_match@1`, `europepmc.hit_count_zero@1` for a search) only give the search its `not_found` coverage outcome. They are never a non-existence signal by themselves; `search.no_candidate` is decided by the verdict policy.

Every rule in the table is confirmed by a recorded fixture under `tests/fixtures/http/<provider>/` (Retraction Watch: by the dataset integration tests).

---

## 7. Verdict decision table

### 7.1 The table

The first row that matches wins. `VerificationResult.trace` records the row and the facts it used.

| # | Condition (exact) | Verdict |
|---|---|---|
| 1 | Every coverage row is `unavailable`, or there is no coverage row (nothing could be asked). | `NOT_CHECKED` |
| 2 | Two identifiers of the entry (for example the `doi` field and a different DOI in `url`, or a DOI and an arXiv id) both resolve (`found`), to records in different work clusters that are not version-related, and the two records cannot-link: comparing the two records with each other, `title.floor@1` or `year.tolerance@1` is `false`, or their author lists share no family name. | `IDENTIFIER_CONFLICT` |
| 3 | `id.resolves_to_other_work` was emitted for an identifier of the entry. The search phase still ran; its best MATCH, if any and not ambiguous, is `best_match` (the suggested target) and the identifier record is in `alternatives`. When the search result is ambiguous (two works, or two versions, within the margin) there is no suggested target. | `ID_POINTS_ELSEWHERE` |
| 4 | The hybrid predicate (H1 or H2, section 4) holds. | `HYBRID_SUSPECTED` |
| 5 | The best candidate is a MATCH, is not a validated identifier match (section 12.1), and another MATCH candidate from a different work cluster that is not version-related to it has `best.total_weight − other.total_weight < ambiguity_margin`; or the entry names no version and a MATCH of the other version class is within the margin (version tie, section 12.3). | `AMBIGUOUS` |
| 6 | The best candidate is a MATCH and there are no field differences (section 3). | `VERIFIED` |
| 7 | The best candidate is a MATCH and every difference is correctable (section 3). | `VERIFIED_WITH_CORRECTIONS` |
| 8 | The best candidate is a MATCH, or a POSSIBLE retrieved by an identifier already in the entry, and at least one identity-relevant difference exists. | `METADATA_MISMATCH` |
| 9 | No MATCH, and coverage is insufficient: fewer than `min_reachable_providers` reachable providers, **or** an identifier of the entry could not be checked (its lookup, at doi.org/ra or at the owning registry, is `unavailable` for any reason, including `privacy_blocked`, `disabled`, `unsupported`, `offline` and `run_budget_exhausted`; or a DOI that doi.org/ra lists as registered was returned by neither its agency's registry nor the OpenAlex singleton). | `UNRESOLVED` |
| 10 | All of the conditions in section 7.2. | `LIKELY_FABRICATED` |
| 11 | Otherwise. This includes "searched widely, found nothing" for entries without a DOI, books, theses, software, abstaining candidates and POSSIBLE candidates reached by search. | `UNVERIFIED` |

### 7.2 LIKELY_FABRICATED versus UNRESOLVED and UNVERIFIED

`LIKELY_FABRICATED` (row 10) requires **every** one of these conditions. The `VerificationResult` validator re-checks (a), (c), (d) and (e) independently of the policy code.

| | Condition | Checked by |
|---|---|---|
| a | No candidate, from any provider and any retrieval mode, has decision `match`, `possible` or `abstain`. | policy + validator |
| b | No identifier lookup of the entry is `unavailable` (otherwise row 9 applies first). | policy (row order) |
| c | At least `min_reachable_providers` (default and floor 2) **distinct** providers are reachable: role `search_registry`, outcome `found`/`not_found` for every request planned for them, ≥ 1 request, relevant for the entry's work kind. | policy + validator |
| d | The relevance table is loaded (`relevance_table_version` is set). | validator |
| e | STRONG signals from at least `min_strong_signal_groups` (default and floor 2) distinct independence groups, of which at least one is not `search`. | validator |
| f | `verdict.allow_likely_fabricated` is true. | policy |

Because rows 3 and 4 precede row 10, and `search.no_candidate` is the only signal of the `search` group, the combinations that can actually reach row 10 in 1.0 are:

| Strong groups present | Example | Verdict |
|---|---|---|
| `doi_ra` + `search` | DOI absent at doi.org/ra in every reading, and Crossref and OpenAlex both searched and found nothing ≥ `lower` | `LIKELY_FABRICATED` |
| `id_resolution` (`id.not_registered`) + `search` | arXiv id unknown to DataCite and arXiv (arXiv allowed by privacy), and DataCite and OpenAlex found nothing | `LIKELY_FABRICATED` |
| `doi_ra` + `id_resolution` (`id.not_registered`) | Both identifiers absent; the searches answered and found candidates ≥ `lower` that were NON_MATCH (otherwise `search` would also be present) | `LIKELY_FABRICATED` only if (a)–(f) hold |
| `search` only | No identifier, nothing found anywhere | `UNVERIFIED` |
| `doi_ra` only | DOI absent, but searches unavailable or fewer than 2 relevant registries reachable | `UNRESOLVED` |
| any, with one relevant registry unavailable | OpenAlex timed out or its budget was exhausted | `UNRESOLVED` |

Consequences, stated as tests:

- **"Search found nothing" can never produce `LIKELY_FABRICATED`**, alone or with any number of providers, because it contributes one group and that group is `search`.
- **Unavailability can never produce `LIKELY_FABRICATED`.** A 429, 5xx, timeout, anti-bot page, offline miss or exhausted budget is `unavailable`, which removes the provider from the reachable set and, for an identifier lookup, triggers row 9.
- **Extraction errors can never produce `LIKELY_FABRICATED`.** A strong signal needs basis confidence EXACT or HIGH, and every DOI reading must be absent.
- **Work kinds with fewer than two relevant registries can never produce `LIKELY_FABRICATED`** (books, theses, reports, standards, web pages, software, datasets, `other`, `unknown`).
- **A title with math or markup residue can never produce `LIKELY_FABRICATED` through the `search` group** (`signal.title_markup@1`, section 2.2). Example from the development corpus: a genuine ATLAS paper whose DOI has a typo (`doi.not_registered`) and whose title reads `... from $$sqrts=8$$ s = 8 $${mathrmTeV}$$ TeV pp collisions ...`; no registry search finds it under that title. With both searches answered and empty it is `UNVERIFIED` (row 11), not `LIKELY_FABRICATED`. None of the 126 fabricated titles of the development and validation splits carries such residue, so the rule costs no fabrication recall there.
- **Reachability does not depend on one registry by name.** Conditions (b) and (c) count the reachable relevant registries of the entry's work kind (section 5); the policy code names no registry. Because table 1.0.0 lists exactly two relevant registries for every kind that can reach row 10, both must answer; a registry that was unavailable (including an exhausted OpenAlex budget) is never counted as `not_found`, so the entry stays `UNRESOLVED`. A third registry is added only with the calibration evidence of section 5.


### 7.3 Plain-text references: the read-tier envelope

A reference read from a plain-text list (pasted text, `.txt`, `.docx`, `.odt`; source format
`text_reference`) carries a read tier set by `formats.reflist.gate` before anything is looked
up. The tier bounds the verdict; the policy applies the envelope after the table of section 7.1
(trace `verdict.text_envelope@1`) and the `VerificationResult` validator checks it again.
`identity_fields_high` is true when the tier is `readable`, title, first author and year were
read with confidence HIGH or above, and none of the reasons of
`core.refparse.reasons.IDENTITY_UNRELIABLE_REASONS` is present.

Before the tier is set, `formats.reflist.caps` lowers the confidence of fields printed in shapes
the reference grammars are known to misread in plain text (a title that may run on into the venue
or stop early, a title that opens with the rest of the author list, an irregular or corporate
author, numbers or quotations inside the title, a weakly detected style, a glued label). A cap
never changes a value and never raises a confidence; a cap on the title or the author takes the
reference out of `readable`, and its reason code withholds `identity_fields_high`. Since 0.2.2
two self-consistency checks apply to every grammar (`formats.reflist.caps_fields`): the title must
not begin with what the name grammar reads as a name of the list (initials with or without full
stops, lower-case particles, a one-capital family such as `Ó Brannagh`, a group author before
the title, a family name read that is an article or link word such as `The`), and must not end
with a place and a publisher joined by a colon; a part number
followed by a subtitle, a locator that goes on as prose (`vol. 2 of a series`) or an unread
sentence of prose after the title of a reference with no container makes the title boundary a
guess.

| Read tier | Looked up | Verdicts possible | `identity_fields_high` |
|---|---|---|---|
| `readable` | identifier and search phases | every verdict; `LIKELY_FABRICATED`, `ID_POINTS_ELSEWHERE`, `IDENTIFIER_CONFLICT`, `HYBRID_SUSPECTED`, `METADATA_MISMATCH` and `VERIFIED_WITH_CORRECTIONS` only when `identity_fields_high` is true, otherwise they become `UNVERIFIED` with no field differences | true or false |
| `identifier_only` | identifier phase only; no search is planned, so the search registries have no coverage row | every verdict except the four accusing ones and `METADATA_MISMATCH` (they become `UNVERIFIED`); `VERIFIED_WITH_CORRECTIONS` stays, but its differences are reported only, never written into the corrected list ("partly read": compare by hand) | false |
| `unreadable` | nothing | `NOT_CHECKED` only, every coverage row `unavailable(input_unreadable)` with no request | false |
| `structured` (and every other source format) | as section 7.1 | as section 7.1 | absent |

Consequences, stated as tests (`tests/integration/paste_safety/`):

- **A reference that was not read reliably is never accused, charged or corrected**: whatever
  the registries answer, a `readable` reference carrying any reason of
  `IDENTITY_UNRELIABLE_REASONS` (on the reference or on its title, author or year) receives none
  of the four accusing verdicts, no `METADATA_MISMATCH`, no field differences and no change in
  the corrected list (`test_unreliable_reading.py`); the reference list says in plain words that
  it could not be read reliably and was not compared.
- **A reference that was not read reliably is never accused**: with every provider answering
  `not_found` and every DOI unregistered, no `unreadable` or `identifier_only` reference, and no
  `readable` reference without `identity_fields_high`, receives one of the four verdicts above.
- **An unreadable reference is never looked up**: no provider request is made for it.
- **Two references run together are never one reference**: whatever the style, and whichever of
  the two prints the DOI, a candidate holding two references is not `readable` (a second
  reference opening after a whole reference makes it `unreadable`, `entry_merged_suspected`; a
  line inside a numbered or blank-line list that starts a whole reference gives the candidate an
  uncertain boundary), so the first reference is never accused with the second one's DOI.
- **The result states the record's tier**: the verdict stage checks that every text reference's
  result carries the record's read tier and the `identity_fields_high` recomputed from the
  record; a run where they differ fails.

**Safety net (CiteProof 0.2.0).** Three further rules apply to text references only, after the
envelope, whatever the reader did. The reasons that mean "not read reliably" are listed in
`core.refparse.reasons.READING_UNRELIABLE_REASONS` (the identity reasons, the field reasons of
`READING_FIELD_REASONS` and the entry reasons of `READING_ENTRY_REASONS`). Since 0.2.2 that set
is every registered reason that is not listed in `READING_NEUTRAL_REASONS` (how a list was split,
text dropped before reading, notes on a value read, and the codes of other inputs), so a reason
a reader adds is counted as "not read reliably" until it is classified as neutral
(`tests/unit/registries/test_reading_classes.py`).

- **`verdict.text_basis@1`.** An accusing verdict or `METADATA_MISMATCH` on a `readable`
  reference needs every field it may rest on (author, editor, title, year, journal, booktitle,
  volume, number, pages, DOI) that was read to be read at confidence HIGH or above with no
  reason of `READING_UNRELIABLE_REASONS`, no entry reason of `READING_ENTRY_REASONS`, and a
  title of at least two words of two or more letters. A venue read starting like text of
  another field (a lone Roman or Arabic numeral and a stop, `I. The Zeltic Journal`; a
  part label, `Part II.`; `In`; a person's name, `A. Smith,` or `Smith, A.`) shows that the
  reading crossed a field boundary and fails the test too (since 0.2.2); such a reference is not
  changed in the corrected list either. Otherwise the verdict becomes
  `UNVERIFIED` with no field differences and the step is traced
  (`tests/integration/paste_safety/test_safety_net.py`, `tests/unit/report_reflist/test_text_basis.py`,
  `tests/unit/report_reflist/test_irregular_reading.py`).
- **`verdict.text_cross_check@1`** (0.2.2). An identity difference of a pasted reference
  (row 8) is charged as `METADATA_MISMATCH` only when at least one of its identity differences is
  confirmed by something independent of the one comparison that found it. Not confirmed are: a
  venue that starts like another field, or whose words abbreviate, in order, words of a name the
  record or the shipped venue lists give the venue (words of the name may be left out: `Proc
  Biol Sci`; a word of six or more letters may differ by one letter; a one-word acronym); an
  author list whose printed names are each a form of a record name, in the record's order (a
  part of a compound family, a particle or suffix run into the name, a given name in the family
  slot, a one-letter slip, co-authors left out), or a record author list holding an entry that
  is not a person's name (digits, an e-mail address, a phrase of five or more words such as an
  affiliation, characters decoded with the wrong character set); a title that differs only in
  spacing, punctuation, case or short words, or a record title that repeats its own main title.
  Also not confirmed (0.2.2): printed names that are the record's names in
  another order, each near a distinct record name (registries often deposit the corresponding
  author first; the order is reported, and the difference reads "the same family names in
  another order"); printed names with no near record name that are all short (four letters or
  fewer: `Wu`, `Yi`, `Pak`, `Choe`), whose romanisations cannot be told from another person;
  names equal under `verdict.name_romanisation@1` (`shch`/`sch`/`sh`/`sc`, `ee`/`y`/`j`/`i`,
  `oo`/`u`, `tsch`/`tch`/`ts`/`tz`/`c`, `w`/`v` and a final `off`/`ov`, `yo`/`jo`/`e` after a
  consonant, the Hepburn and Kunrei pairs `tsu`/`tu`, `chi`/`ti`, `shi`/`si`, `fu`/`hu`,
  `ji`/`zi`, the Korean `Jeong`/`Jung`/`Chung`, an `h` after a consonant and doubled letters
  folded, then one letter apart for names of five letters or more; 0.2.2 added the forms after
  `oo`/`u`); a venue that is the record's venue followed by a bracketed place or edition
  (`Lancet (London, England)`, `J. Phys. (Paris)`; not a bracket holding digits, one letter or a
  section word) or an abbreviated venue followed by one capitalised place word (`C. R. Acad. Sci.
  Paris`; `verdict.venue_qualifier@1`, 0.2.2); a venue in a written form of `verdict.venue_forms@1` (a
  proceedings name with `Proc.`, `Conference`, an ordinal or a year on one side only; a word
  of capitals spelling the first letters of a run of the record's words, `JQR Lowland Surface`;
  capitals joined by `&` spelling the whole name, `Q&L`); a book title of a chapter or
  proceedings record, whose record often names only the series (`verdict.part_container@1`); a
  title that differs in a number written as a word (`three` for `3`) or only in a part number
  (`, part I`: `verdict.text_title_part@2`); a year more than 30 years from the printed one (a
  registry placeholder or a reprint, `verdict.year_fault@1`); a record author list made only of
  group names (`verdict.group_record@1`, 0.2.2: every name, joined from its parts, has two or
  more words and starts with "The", holds "task force" or holds an organisation word such as
  Consortium, Collaboration, Investigators, Group, Committee or Society), which says nothing
  about the persons printed. When no identity difference is
  confirmed, nothing is charged or linked: `UNVERIFIED`. A printed name the record lacks,
  another year within 30 years and another venue name stay identity differences
  (`tests/unit/verdict/test_text_cross_check.py`,
  `tests/integration/paste_safety/test_cross_check.py`).
- **`verdict.text_title_part@2`** (0.2.2). A pasted title that is the record's title up to an
  inner part, the rest left out, is no title difference: the part may follow `:`, `;`, `. `, a
  dash or an opening bracket (`Title. A reply`, `Title – a reply`, `Title (Extended
  abstract)`), with four words or more before it. A part number is not
  such a part: a title that differs from the record's only by a part number at its end, on
  either side, keeps the difference, which is reported and never charged.
- **`verdict.text_fabrication_basis@1`** (0.2.2). Row 10 (`LIKELY_FABRICATED`) does not apply to
  a pasted reference when a candidate the registries returned agrees with it on every printed
  author (in order), the year, the volume and the first page, whatever its title (a translated
  or retitled work whose DOI was misprinted): the title search finding nothing is then no
  evidence that the work does not exist. The reference is `UNVERIFIED` and the step is traced.
- **`verdict.text_search_identity@1`.** When the best candidate of a text reference was found
  by a search, not through the reference's own identifier, and it differs in title, authors,
  year or venue (row 8), the candidate may be another work or another version: it is not
  charged and not linked, so the reference is `UNVERIFIED` with no field differences and the
  reference list says which field differed. The same difference reached through the
  reference's own DOI is still `METADATA_MISMATCH`.
- **`verdict.version_doi@1`.** A DOI proposed by a record is checked against the version
  relations the registries return (`IsVersionOf`, `HasVersion`, `IsNewVersionOf`,
  `IsPreviousVersionOf`, preprint and published pairs, a preprint work kind, the version
  clusters of the resolution) and against an arXiv version suffix (`vN`). A DOI that belongs to
  another version of the same work is traced and never written: the corrected list says
  "another version of this work has the DOI X".
- **`verdict.text_venue_part@1`.** A venue read from a pasted reference whose shorter reading
  (the part before its first comma, or the venue without trailing volume or issue numbers:
  "MIS Q. 2", "Lecture Notes in Computer Science, Springer") names the record's venue, its
  series or one of its short titles is no venue difference: the extra words are the reader's
  boundary. The rule only withdraws a difference.
- **`match.script@1`.** A title or a list of names in one script (Latin) is not comparable with
  a record's title or names in another (Han, Kana, Hangul, Cyrillic, ...): the comparison counts
  as missing, not as a disagreement. `id.resolves_to_other_work`, the hybrid rules H1 and H2,
  the title and author differences and a venue difference across scripts do not use it.
  Applies to every input (pasted lists and `.bib` alike).
- **`hybrid.text_second_side@2`.** For a pasted reference, H2 (another work with the same title
  by other authors) also needs the reference to agree with that work in its identifier, its
  pages, or its venue together with a year within `year_tolerance`; a work whose printed year,
  volume or first page disagrees with that record's is never a second side (0.2.2: a recurring
  title of a serial, such as a special-issue introduction, a reply or an annual report, in
  another year or issue). A genuine work that is not indexed, whose title another paper shares,
  is otherwise `UNVERIFIED`.
- **`verdict.text_elsewhere_form@1`** (0.2.2). For a pasted reference, row 3 does not use a
  record of the reference's own identifier as another work when at least half of the printed
  names (of the shorter list; family names of four letters or fewer are not counted) are forms
  of the record's names (the forms of `verdict.text_cross_check@1`, romanisations included) and
  the years agree within `year_tolerance`: the record may hold the original-language title of a
  work printed with its English title. The reference is `UNVERIFIED` and the step is traced.
- **`hybrid.one_work@2`** (0.2.2). For a pasted reference, neither H1 nor H2 holds when one
  record explains the reference: it agrees on title and authors and nothing of its year, venue
  and pages disagrees (the reference has a wrong identifier: `ID_POINTS_ELSEWHERE` when
  `id.resolves_to_other_work` holds, `UNVERIFIED` otherwise; a DOI that lands on another paper
  of the same issue is the common case), or it agrees on the title and on the identifier and
  differs only in its authors. The latter is one work with an author difference (row 8 decides
  whether it is charged), never two works mixed. Without an identifier, a record that agrees on
  title, venue and locators but whose authors are wholly other comparable names is still a
  hybrid; names that differ only in form are not counted as different (`hybrid.text_names@1`).
- **`hybrid.text_names@1`** (0.2.2). For a pasted reference, a record's authors make a hybrid
  side (H1) or a disjoint author list (H2) only when no printed name is a form of one of the
  record's names (the forms of `verdict.text_cross_check@1`, romanisations included), at least
  one printed name is longer than four letters, and the record's author list holds only
  persons' names (not only group names, `verdict.group_record@1`). Otherwise the author group is
  not compared.
- **`hybrid.one_work_retitled@1`** (0.2.2). For a pasted reference, neither H1 nor H2 holds when
  a record agrees with the reference on its identifier, its authors in order, its year, volume
  and first page, whatever its title: it is the cited work under another title (an
  original-language title of a translated paper), so a second work with the printed title does
  not make the reference a hybrid.
- **`verdict.text_fabrication_script@1`** (0.2.2). A pasted reference whose printed title is
  mostly in a script other than Latin, or transliterated from one (two or more words with the
  marks of a transliteration: `zh`, `kh`, `shch`, `yy`, or a final `yj`, `ij`, `oj`, `yi`; 0.2.2),
  is not called `LIKELY_FABRICATED` when the searches find nothing: the registries often hold such a work only under an English or transliterated title,
  and the search uses the printed title. The step is traced and the reference is `UNVERIFIED`.
- **`search.translated_title@1`.** A pasted reference that says its title is translated ("(in
  Chinese)", "[in Russian]", "in Japanese") gives no `search.no_candidate` signal: the
  registries may hold it under its original title.
- **`verdict.author_forms@1`.** Names written in another script, and one part of a record's
  compound family name printed alone ("García J" for "García Márquez, Juan"), name by name in
  order, are no author difference. The rule only withdraws a difference.
- **`verdict.registry_author_subset@1`.** When, for a pasted reference, the only identity
  difference is the author list and every record lists fewer authors than the reference, each
  of them one of the reference's authors in order (a registry deposit with the first author
  only, or a reference that added an author), neither a difference nor a link is stated:
  `UNVERIFIED`. Another order of the
  same authors stays a difference, and a `.bib` entry keeps the difference.
- **`verdict.text_preprint@1`.** A pasted reference that cites a preprint (an arXiv id, an
  `eprint` field, a preprint server as its venue) whose search found only a published,
  non-preprint record is not linked to it, and its year, venue and DOI are not corrections:
  `UNVERIFIED`.
- **Venue written forms.** A venue abbreviation is also compared with the record's venue title
  before a subtitle (`J Trauma` for "Journal of Trauma: Injury, Infection & Critical Care").
- **`verdict.publisher_as_venue@1`.** For a pasted reference, a venue that names the record's
  publisher (a chapter, reference entry or proceedings paper printed without its book:
  `Title. Northfield Press; 2018. p. 1-18.`, `in: . Northfield Press, pp. 1-18`) is no venue
  difference. The reader also holds such a venue below HIGH (`container_role_uncertain`).
- **`verdict.text_merged@2`** (was `@1`). When the record fetched by a pasted reference's own
  identifier is another work than the one read (fewer than half of the record title's content
  words are in the title read), the text holds a second reference when either (a) at least 80% of
  the record title's content words, and at least two, are printed outside the span read as the
  title, within a window as long as that title, compared after the `&`/`and` fold, so a short
  title, a subtitle left out or one misspelt word still count; or the main title before a colon
  is printed there; or (b) the DOI follows two or more words that were assigned to no field after
  the last locator or venue read (a title-first reference glued on before its DOI), access notes
  and months excepted. Then `UNVERIFIED`, with no identifier difference and no DOI change. When
  no title was read, the `@1` rule (four or more words, printed exactly) still applies.
- **`verdict.text_version_doi@1`.** A pasted reference whose identifier names a preprint while
  it prints a published venue is not linked (`UNVERIFIED`): its DOI names another version.
- **`verdict.text_subtitle@1`.** For a pasted reference, a record title that only appends a
  subtitle to the printed title (a section label, a running head, a real subtitle) is no
  difference; it is never written into the corrected list.
- **`verdict.numeral_system@1`.** A Roman and an Arabic volume or issue number of the same value
  (`XII` and `12`) are no difference for a pasted reference.
- **Authors printed.** An author "missing" from a pasted reference whose family names all occur
  in the reference text is not reported as an addition (the reader cut the name list short).
- **`verdict.text_version_search@1`.** A DOI that a search proposes for a pasted reference is
  never proposed when the registry declares it a version of another work (a sibling Zenodo
  version, a preprint and its article, a reissue): which version the list means is not known.
  When such a proposal was the only link, the reference stays `UNVERIFIED`.

**Registry names held whole (`authors.unsplit_name@1`, section 10.2).** A registry record whose
family name holds a whole personal name and no given name (DataCite `familyName: "Ada
Lovelace"`) also has the family key of its last word, so "Lovelace, A." is not another family.
The key is used only to withdraw a "family names differ" statement on a pasted reference; matching
and every other input are unchanged.

**Corrected-list anchoring.** A field change is written into the corrected list only when the
matched record is tied to the reference either by the reference's own DOI (read reliably,
resolving to the record, and title, first author and year agreeing) or by a match on title
(exact or near), every author family name, the exact year and at least one of venue, volume or
pages, each read at HIGH confidence with no reliability reason. Title, year, volume, issue and
pages are never written from a record found by a search, and since 0.2.2 neither is its DOI
(`reflist.search_doi@1`); such differences are reported, to compare by hand.

**Locator doubt (`reflist.locator_doubt@2`).** A locator change anchored by the
identifier needs another printed locator that agrees with the record: a pages change only when
the printed and registry ranges overlap or share the first page, and never for a single printed
page (a pinpoint page or an article number); a volume or issue change only when the printed
pages agree with or overlap the record's. Otherwise every locator difference is reported, with a
note that the DOI may belong to another item (an erratum, an abstract, a reprint). A supplement
letter on both ends of a range (`S145–S167` against `145–167`) is therefore only reported.
Ranges agree only when they share the first page or at least two pages
(`reflist.pages_overlap@1`, 0.2.2): a range that touches the other at one end page only
(`120–140` against `100–120`, the next item of the issue or an erratum) does not. While the
record's title differs from the printed one in more than form, no volume, issue or pages are
written (`reflist.title_doubt@1`, 0.2.2); a record whose title differs only in a part number
(Part I against a printed Part II) is another work and anchors nothing
(`verdict.text_other_part@1`). An abbreviated last page is written the way the reference
abbreviates it, except when that would drop a digit that changes (`1307–8` corrected to the
record's `1299–1308` is written `1299–1308`) or the first page has one or two digits
(`reflist.page_abbreviation@1`). A journal is not suggested as an addition when the reference
holds a capitalised word after the title that no field was read from (`reflist.venue_unread@1`).
Volume, issue and pages are written only from a record whose venue agrees with the printed one
when the reference prints a venue (a record with no container title may be another version of
the work), and a volume or issue only from a journal article's record, whose volume counts the
journal's volumes; the work kind of the record is traced (`verdict.record_kind@1`) and a
proceedings or chapter record's volume, usually a series number, is only reported
(`reflist.locator_venue@1`, 0.2.2). A printed range strictly inside or strictly around the
record's range, with neither end page in common, is a pinpoint or a span of the reader's own
and is only reported (`reflist.pages_inside@1`, 0.2.2). A year after the pages (`pp. 145–176,
2019,`) is not a second part of a page list (0.2.2). A volume or issue the record would add is
not suggested when its number is printed in the reference outside every field read
(`J. Zelt. 121, 68–87`, `reflist.add_printed@1`, 0.2.2).

**Locator doubt (`reflist.locator_doubt@1`).** A volume, issue or pages change is reported, not
written, when the printed value is part of a joined token (`7&8`, `7/8`, `11/13`, a second page
range `145–167, 170–175`, `+e1`), when the record holds a locator the reading lacks (the reader
may have put a value in the wrong field: an article number read as the issue), when a printed
locator equals the record's value of another locator field (a shifted pair), or when the
record's volume is the year. A DOI change is reported, not written, when the reference text
holds two reference heads (two author-year slots) before the DOI. A single printed first page is
corrected to the record's first page only, not widened to its range.

**Corrected-list writing.** Reported, never written: a single printed page token that
may be an article number (a letter prefix, five or more digits, outside the record's range, or a
record range starting at 1); a printed page range against a record holding one page; an issue
printed as a word (a season or month); a title change that only appends a subtitle, or inserts
words in capitals. A volume or issue written in another numeral system is the same value. A
page change keeps the reference's abbreviated form (`441–5` becomes `438–45`). A replacement DOI
is written only when a Crossref, DataCite or doi.org answer names that DOI itself.

**Further reading rules (pasted lists only).** Each rule only lowers what is read, or moves a
token to the field it belongs to: a translated title in square brackets before the venue is not
part of the title, and a bracket of two or more words left at the end of a title holds the title
below HIGH (`numeric.translated_title@2`); a year in brackets (`Journal Name (2015)`,
`numeric.venue_year_tail@1`) and a page or volume cue (`Venue. pp`, `numeric.venue_cue_tail@1`)
at the end of a venue are not part of it; a volume printed before an issue cue (`21, no. 2`) is
read with it (`numeric.volume_before_issue_cue@1`); the ACM form with no issue
(`Container 166, (2017), 120–131`) is read (`numeric.acm_no_issue@1`); an ordinal after a volume
colon (`Systems 23: 24th Annual ...`) is not a page (`numeric.colon_ordinal@1`); one number of a
joint volume or issue (`613–614`, `7&8`) is held below HIGH (`numeric.joint_locator@1`); a
capitalised particle before a family name in a first-name-first list (`Els Van Damme`) belongs to
the family name (`refparse.capital_particle@1`); a venue that opens with an article, or that
follows the year with no locator and no identifier, may be a subtitle and is held below HIGH
(`caps.article_venue@2`).

**Name, venue, identifier and locator rules (pasted lists, and both tracks where stated).**

- **`authors.swapped_name@1`**. A registry person who holds the printed words in another split
  (`given: Nguyen, family: Thi Lan`; `given: Nguyen Thi, family: Lan`, a display name split at
  its last word; `family: Nguyen Thi Lan` or literal `Thi Lan Nguyen` alone) is the person
  printed `Nguyen, T. L.`: the printed family's words are the first or last words of the
  registry's whole name (three or more words: a swapped two-word name is as likely the
  reference's slip), and the printed initials are the first letters of exactly its other
  words. A compound family printed in part from its inside (`Asadi` of `Ali Akbar
  Asadi-Pooya`) does not fit. On both
  tracks the view only withdraws a "family names differ" statement (author difference, hybrid
  signal); matching uses it for pasted references only. A different person stays a
  difference.
- **`venue.written_form@3`** (both tracks). Also the same venue: an acronym of the record's
  significant words (`PNFS`), a word-by-word contraction (`Proc. North. Fluv. Soc.`), a form
  without a leading article (`Il`, `La`, `Le`, `Der`, `Die`, `The`), with a country tag
  (`USA`, `U.S.A.`, `UK`, `Engl`) or without a series or section word.
- **`verdict.doi_alias@1`** (both tracks). When a registry answered the lookup of the printed
  DOI with a record that carries another DOI (an alias, or a redirect to the primary DOI), the
  printed DOI names that work: the two DOIs are no difference, and the other fields decide.
- **`gate.identifier_annotated@2`.** A DOI that follows, within 120 characters and after the
  end of the title as read, a cue that it names another item (`Dataset:`, `Data available at`,
  `Supplementary material`, `Reprinted from/in`, `Erratum in`, `Corrigendum`, `Comment in:`,
  `Retraction`) is not the reference's own identifier: the reading carries
  `identifier_annotated`, which makes the identity unreliable. A cue inside the title is the
  work's own name (`Data from: ...` of a data repository, `Correction to: ...`), and its DOI is
  its own (version 1 also looked inside the title).
- **`gate.second_locator@1`.** Two complete locator blocks (volume, issue and pages) after the
  title mark a reference as merged (`entry_merged_suspected`).
- **`numeric.physics_first_page@1`.** In `Journal V, P (Year)` with nothing after the year, P is
  the first page (or article number), read below HIGH (`locator_role_uncertain`), never the
  issue.
- **`normalize.direction_marks@2`.** U+200E, U+200F and U+061C in the user's text mark the line
  as holding invisible controls (unreadable; nothing is written into it), as the other controls.
- **Reader caps** (each only lowers a confidence): an unquoted numbered title whose boundary is
  only a comma before an abbreviated venue, or that ends at `?`/`!` or a sentence before such a
  venue (`numeric.abbreviation_split@1`); a numbered-list title right after a comma that ends the
  author list, as with two-letter initials `Ch`, `Fi` (`numeric.author_comma_gap@1`); a name
  printed given name first with two or more capitalised words after the given name
  (`caps.given_first_compound@1`); an editor or edition clause inside a container
  (`caps.container_editor_clause@1`); a patent number with grouped digits
  (`caps.patent_number@1`); a part label followed by a colon and words (`No. 2: field
  data`) printed in the reference but not inside the title as read (`caps.title_part_label@2`;
  version 1 also capped titles that hold the label, as `... Part I: Methods`).

---

## 8. Normalization

Every transform is pure and versioned (`normalize.<name>@<n>`), and its id is recorded in `Provenance.transforms`. Normalization never invents a value. A value that cannot be determined is `None` with confidence UNKNOWN and a reason code.

### 8.1 Titles (`normalize.title_key@1`, `normalize.title_and@1`, `normalize.title_search@1`)

The **comparison key** follows the measured procedure of docs/research/11 section 1.2, with stamp handling added (docs/research/03 correction 4):

1. **Decode.** For `.bib`/`.bbl`/`.tex` values: record the brace-protected tokens first (section 14.5), then decode LaTeX with pylatexenc `LatexNodes2Text(math_mode='verbatim', strict_latex_spaces=True)`. For provider values: `html.unescape`, then remove markup tags (`<[^>]+>`: JATS `<i>`, `<sub>`, `<scp>`, MathML) keeping their text content.
2. **Strip one retraction stamp.** Remove a leading match of `STAMP_RE = ^(retracted(\s+article)?|withdrawn|notice\s+of\s+retraction)\s*[:.\-–—]?\s*` (case-insensitive) and record the flag `title_stamp:<stamp>`. The stamp is evidence for section 15, never part of the title.
3. **Fold.** Inline math (`$...$`, kept verbatim by step 1) is rendered to Unicode text (pylatexenc `math_mode='text'`; font and style macros keep only their argument, `_` and `^` are dropped), so `$\alpha$-helix` and a registry's `α-helix`, or `$\mathcal{O}(n)$` and `O(n)`, fold alike. Invisible format characters (U+00AD, U+200B–U+200D, U+2060, U+FEFF) are deleted. Then Unicode NFKD, remove combining marks (category `Mn`), `casefold()`. No romanization: CJK and other scripts stay as they are.
4. **Hyphens.** Replace U+2010–U+2015, `-` and `/` with a space.
5. **Punctuation.** Replace every character matching `[^\w\s]` with a space. This also removes DBLP's trailing period.
6. **Whitespace.** Collapse runs of whitespace to one space and strip. A token that is a single Greek letter (a symbol such as `α` in `α-helix`) becomes its name (`alpha`; `lamda` is spelled `lambda`); Greek words are unchanged.

Stopwords are **not** removed from the key ("Attention Is All You Need" would lose most of its tokens). The packaged stopword list is used only for the H2 token count (section 4).

**Variants for comparison.** A record's title variants are: its title; its title + `": "` + subtitle (when a separate subtitle exists); each alternate title (OpenAlex `alternate_titles`, DataCite `titles[]` with a `titleType`). The entry's variants are its full title only. The **main title** of a value is the text before its first `:`.

**Notice grammar.** `NOTICE_RE = ^(retraction(\s+note|\s+notice|\s+of)?|erratum|corrigendum|correction(\s+to)?|addendum|expression\s+of\s+concern|editorial\s+expression\s+of\s+concern|withdrawal)\b`, applied to the key after step 2. A stamp such as `RETRACTED:` is removed by step 2 first, so a retracted article is never mistaken for its notice.

The **search form** (what is sent) is the decoded title after steps 1 and 2, in NFC, with control characters removed and whitespace collapsed. For OpenAlex the literal upper-case words `AND`, `OR` and `NOT` are lower-cased. It is truncated at a token boundary to 512 characters (the `OutboundQuery` limit).

**`&` and `and` (`normalize.title_and@1`).** The key turns `&` into a space, so `Rivers & reservoirs` and `Rivers and reservoirs` have different keys. Two title keys that are equal once the word `and` is removed from both are the same title (an exact title match and no title difference), whichever side prints which. The key itself is unchanged, so logical keys, fingerprints and similarity scores of other titles stay as they were. A provider's `&amp;` is decoded in step 1; an `&amp;` copied into a `.bib` title stays a correctable difference.

### 8.2 Person names (`normalize.names@1`)

1. **Split the list** with pybtex at top-level `and` (ADR-021). `others` (or `et al.` in free text) sets the truncation flag and is not a person.
2. **Split each name** into First / von / Last / Jr with pybtex `Person`. A fully braced name (`{ATLAS Collaboration}`) is a `literal` (corporate) name.
3. **Family key.** Fold `von + last`: NFKC, then `anyascii` (ADR-017), `casefold()`, then remove every non-word character, so `van Beethoven` → `vanbeethoven` and `O'Neil` → `oneil`. Exception: when every letter of the name is in a CJK script (Han, Hiragana, Katakana, Hangul), the key is the NFKC string unchanged, without romanization (docs/research/11 section 1.4, rule 4d).
4. **Initials.** The first letter of each given-name token, splitting on whitespace, `.` and `-`, after the same folding: `Jean-Pierre` → `jp`, `J.-P.` → `jp`.
5. **Alternate keys.** For every name, also compute:
   - (a) German transliteration before folding (ä→ae, ö→oe, ü→ue, ß→ss and the capitals), so `Müller` matches `Mueller`;
   - (b) the family key without particles (`beethoven`);
   - (c) for an unsplit two-token name without a comma, the swapped order (marked `swapped`; CJK family-first order). The swapped key is the person's given name read as a family name; it is kept apart from the other keys (step 6);
   - (d) on provider names: DBLP's four-digit homonym suffix stripped (`re.sub(r"\s+\d{4}$", "", name)`);
   - (e) for the comparison (`authors.corporate_split@1`): a person whose family name is a group word (`collaboration`, `consortium`, `group`, `team`, `committee`, ...; `CORPORATE_WORDS`) also has the key of given and family names together, so "Collaboration, Atlas" (a person-name reading of a printed "Atlas Collaboration") is compatible with the literal `{Atlas Collaboration}`. The key is appended; the person's first key is unchanged.
   - (f) `authors.corporate_vs_persons@1`: when one list holds only corporate (literal) names and the other only persons, or one list is a single corporate name and the other a long person list (a collaboration paper cited by its collaboration name), the two lists are **not comparable**. The comparator returns `uncertain` (weight 0), and no rule or correction compares, counts or replaces the authors.
6. **Compatibility.** Two family keys are *compatible* when a primary or alternate key of one equals a primary or alternate key of the other, or when the swapped key (step 5 (c)) of one equals a primary or alternate key of the other and the swapped reading's other word fits: the initials of the word the swapped reading takes as the given name and the other person's given initials are both known and one is a prefix of the other. Two swapped keys never make two persons compatible: they are the two given names, so `Ashish Smith` and `Ashish Vaswani` are different people while `Zhang Wei` and `Wei Zhang` are one. For the same reason `Smith Ashish` (written family-first without a comma, so parsed with family `Ashish`) is not `Ashish Vaswani`: its swapped reading is family `Smith`, given `Ashish`, and the plain reading meets only the record's given name. Two persons are compatible when their family keys are compatible and the shorter initials string is a prefix of the longer one (empty initials are compatible with anything).
7. **Overlap count.** Walk the first list in order. For each family, take the first not yet used compatible family of the second list. The number of pairs found is the overlap. This greedy walk is deterministic.
8. **Disjointness.** Where author lists must be *disjoint* to count as evidence against a reference (H2, section 4; the author part of `id.resolves_to_other_work`; the cannot-link test of row 2), two persons count as possibly one when they are compatible (step 6) or when any of their keys are equal, the swapped keys and the first word of a name of three or more words written without a comma (`Zhang Wei Ming`, read as given `Zhang Wei`) included. An equal given name proves nothing about the family, so it never makes a match (step 6), but it does keep a reference whose family names are romanized differently (`Wei Chang` and `Wei Zhang`, `Jae Lee` and `Jae Yi`) or written family-first with a two-word given name from being called a hybrid: it abstains instead.

Provider names are mapped into the same model: Crossref `given`/`family` (or `name` for organisations); DataCite `familyName`/`givenName`, falling back to `name` split at the first comma; OpenAlex `authorships[].raw_author_name`, falling back to `author.display_name`, split by pybtex; DBLP `author.text` after step 5(d), split by pybtex; arXiv `author/name`, split by pybtex.

### 8.3 Venues (`normalize.venue@1`)

1. Decode and fold exactly as the title key (section 8.1, steps 1 and 3–6).
2. The **core tokens** are the key's tokens minus: a leading `the`; the boilerplate tokens `proceedings`, `proc`, `of`, `the`, `in`, `on`, `annual`, `conference`, `conf`, `international`, `intl`, `int`; ordinals (`\d+(st|nd|rd|th)` and the English ordinal words up to `fiftieth`); four-digit years `(19|20)\d\d`; and apostrophe years (`'\d\d`).
3. **Equivalence** (`venue.equivalence@1`). Two venue values are equivalent when any of these holds:
   - (a) their keys are equal;
   - (b) one is listed as an abbreviation of the other in the record's `short_container_titles` or in the packaged abbreviation lists (JabRef CC0 subsets, NLM `J_Medline`, the packaged venue alias list), compared by key;
   - (c) their core-token sets are **equal** once each side's parenthesized acronym and bare numbers (the volume of a numbered series) are left out, and both or neither name an event (a key token among `proceedings`, `proc`, `conference`, `conf`, `symposium`, `symp`, `workshop`, `congress`, `meeting`): `Lancet` ~ `The Lancet`, `Conference on Learning Theory (COLT)` ~ `Proceedings of the 2019 Conference on Learning Theory`. A strict subset is **not** equivalence: `Machine Learning` vs `Journal of Machine Learning Research`, `Physical Review` vs `Physical Review Letters`, and the journal `Machine Learning` vs `International Conference on Machine Learning` are different venues. Such a pair (a strict subset whose smaller side has ≥ 2 core tokens, or equal cores of which only one names an event) is *uncertain*: `venue.equivalence@1` gives the weightless level `uncertain`, the metadata `venue` comparator states no difference, and CP-CONS-007 does not group them;
   - (c') rule (c) applied to the event name a booktitle starts with (`event_head`): for a value that names an event or has a bare number, the text before the first `:`, `,`, `;`, `(` or spaced dash, skipping a leading `ACRONYM YEAR -` part (`Forty-first International Conference on Machine Learning, ICML 2024, Vienna` ~ `International Conference on Machine Learning`; `COLT 2013 - The 26th Annual Conference on Learning Theory, ...` ~ `Conference on Learning Theory`). A journal is never cut (`Biochimica et Biophysica Acta: Molecular Basis of Disease` is another journal than `Biochimica et Biophysica Acta`); and (b) is also tried with the series name before a volume number (`Advances in Neural Information Processing Systems 33: ...` against the packaged list);
   - (d) one side is a single token equal to a parenthesized acronym in the other (`... (CVPR)` ~ `CVPR`).

   The user-fetched ISSN LTWA is never used for equivalence, only for ISO 4 rule checks (docs/research/11 section 4).
4. **Preprint-venue grammar.** `PREPRINT_VENUE_RE = ^(arxiv(\s+preprint)?|corr|biorxiv|medrxiv|ssrn|research\s+square|techrxiv|chemrxiv|osf\s+preprints|preprints\.org)\b` on the key. A match marks the value as a preprint venue (section 1.1, rule 2). A key that starts with the word `preprint` (Chicago's "Preprint, arXiv.") is a preprint marker: the rest of the key is tested, and `Preprint` alone is a preprint venue.

Venue differences are never a hard constraint. They contribute weight (section 10) and, for a MATCH, may be an identity-relevant difference (section 3).

### 8.4 DOIs (`normalize.doi@1`)

1. **Sources.** The `doi` field; a DOI resolver URL in `url`, `howpublished` or `note` (`https?://(dx\.)?doi\.org/(10\..+)`); biblatex `eprinttype = doi`; PDF text after `doi:` or a resolver URL. Each source is a separate identifier occurrence. Two different normalized DOIs in one entry are two identifiers (section 7.1, row 2).
2. **LaTeX unescape, minimal.** Only `\_`, `\%`, `\#`, `\&`, `\textunderscore` and grouping braces `{}` are undone. DOIs are otherwise kept verbatim and are never run through the general LaTeX decoder.
3. **Unicode.** NFKC. Remove U+00AD (soft hyphen) and U+200B–U+200D and U+FEFF. Map U+2010, U+2011, U+2012, U+2013 and U+2212 to `-`. Strip surrounding whitespace. Internal whitespace is removed only when the field's uncertainty carries `line_break_in_identifier`; otherwise internal whitespace makes the DOI invalid.
4. **Resolver prefixes.** Remove, case-insensitively: `https?://(dx\.)?doi\.org/`, `info:doi/`, `doi:\s*` and `DOI\s*:?\s*`. After a resolver URL, drop a `?query` or `#fragment` (the resolver ignores them; `https://doi.org/10.1145/x?utm_source=y` is `10.1145/x`). A bare DOI keeps every character.
5. **Percent-decoding.** Decode `%XX` escapes once (`%2F` → `/`, `%3C` → `<`).
6. **Trailing punctuation.** Repeatedly strip trailing `.`, `,`, `;`, `:`, `"` and `'`, and a trailing `>` unless it closes a SICI segment (step 8). Strip a trailing `)`, `]` or `}` only while it is unbalanced inside the DOI, so `10.1016/s0140-6736(97)11096-0` keeps its parentheses.
7. **Case.** Lower-case. DOIs are case-insensitive.
8. **Validate** against `^10\.[0-9]{4,9}/[^\s"<>]+$`, after setting aside SICI angle segments `<[^<>\s/"]*::[^<>\s/"]*>`: registered Wiley SICI DOIs such as `10.1002/(sici)1097-4636(199709)36:3<281::aid-jbm1>3.0.co;2-l` contain one, and `<` or `>` anywhere else (HTML debris such as `</a>`) is still invalid. A DOI that fails is syntactically invalid: no lookup is made and `CP-INT-008` reports it.
9. **Readings.** The base reading, plus, for each ambiguous line break at a `-` (`dehyphenation_ambiguous`), the reading with and without that hyphen (only the first 8 such hyphens vary; with more, the readings are truncated), plus each `Uncertainty.alternatives` reading. De-duplicate, keep the base reading first, sort the rest lexicographically, cap at `MAX_IDENTIFIER_READINGS` (section 2.1).
10. **arXiv DOIs.** `10.48550/arxiv.<id>` is also recorded as the arXiv id `<id>` (section 8.5).

### 8.5 arXiv identifiers (`normalize.arxiv@1`)

1. **Sources.** `eprint` with `archiveprefix`/`eprinttype` = `arXiv`; `arXiv:` tokens in `journal`, `note`, `howpublished`; `arxiv.org/abs/<id>` and `arxiv.org/pdf/<id>(.pdf)?` URLs; CoRR entries (`journal = CoRR`, `volume = abs/<id>`); `10.48550/arXiv.<id>` DOIs.
2. **Strip** the prefix, a `.pdf` suffix and surrounding whitespace.
3. **Version.** Split a trailing `v(\d+)` into `arxiv_version`.
4. **New style.** `^(\d{2})(\d{2})\.(\d{4,5})$`. The month `\2` is `01`–`12`. The suffix has 5 digits iff `YYMM ≥ 1501`, otherwise 4 digits, and `YYMM ≥ 0704`.
5. **Old style.** `^([a-z]+(-[a-z]+)*)(\.[a-z]+(-[a-z]+)*)?/(\d{2})(\d{2})(\d{3})$` (case-insensitive), with `YYMM` between `9108` and `0703`. The base id is `archive/YYMMNNN` with the archive lower-cased: a subject class (`math.AG`, `cond-mat.str-el`) is not part of the identifier, and arXiv and the DataCite DOI `10.48550/arXiv.<id>` use the form without it.
6. An id that fails both patterns is invalid and is not looked up.
7. The base id is the arXiv identifier. The version never takes part in identity or clustering.

### 8.6 Years and dates (`normalize.dates@1`)

**Entry year.**

1. Take biblatex `date` if present, else `year`.
2. Extract the first match of `(?<!\d)(1[5-9]\d\d|20\d\d|21\d\d)(?!\d)`. A single trailing letter (`2019a`, author-year disambiguation) is dropped with the reason `year_suffix_letter`.
3. A range or alternative (`2019/2020`, `2019--2020`) gives the first year, with the second as an `Alternative`.
4. Values without a year (`in press`, `forthcoming`, `n.d.`) give `None` with the reason `year_not_numeric`.

**Record year set.** A record's *year set* `Y` is the set of all years the registry reports for the work:

- Crossref: `issued`, `published-print`, `published-online`, `posted` (a `[[null]]` date part is ignored, docs/research/01 section 6.2)
- DataCite: `publicationYear` and every `dates[]` year (for arXiv, one per version)
- OpenAlex: `publication_year`, and `publication_date`'s year
- DBLP: `year`
- arXiv: the years of `published` (v1) and `updated`
- Semantic Scholar: `year` and the year of `publicationDate` (they can differ: an arXiv date versus the conference year)
- PubMed / Europe PMC: the MEDLINE publication year (month and day only when unambiguous)

**Undated records take their cluster's years (`resolve.cluster_year@1`).** A record whose year set is empty takes, for matching, the years of the records of its work cluster that share an identifier with it directly (the same DOI, arXiv id, PMID or DBLP key: the same work, section 1.3). A Crossref chapter deposit without a date (`10.1017/9781107415782.010`, "The electrodermal system", 4th edition of the Handbook of Psychophysiology) and its OpenAlex record of the same DOI (2016) are one work, so a reference to the 2007 chapter is compared with 2016 and the edition is not confirmed. Nothing is filled when no sibling has a year; a record that has a year keeps its own.

**Distance.** The year distance between the entry and a record is `min |entry_year − y|` over `y ∈ Y`. The year comparator and the `year.tolerance@1` constraint use this distance. An online-first year and a print year therefore both count as correct.

### 8.7 Provider work-kind mapping (`normalize.provider_kind@1`)

| Provider field | Value → `WorkKind` |
|---|---|
| Crossref `type` | `journal-article` → `journal_article` (→ `notice` when the title matches `NOTICE_RE` and the record has `update-to`); `proceedings-article` → `proceedings_article`; `posted-content` with subtype `preprint` → `preprint`, other subtypes → `other`; `book-chapter`, `book-section`, `book-part`, `reference-entry` → `book_chapter`; `book`, `monograph`, `reference-book` → `book`; `edited-book`, `proceedings` → `edited_book`; `dissertation` → `thesis`; `report` → `report`; `standard` → `standard`; `dataset`, `database` → `dataset`; `component`, `peer-review`, `grant`, `journal`, `journal-issue`, `journal-volume`, `proceedings-series`, `book-series`, `book-set`, `report-series` → `other` with the flag `fragment_or_container` |
| DataCite `types.resourceTypeGeneral` | `Preprint` → `preprint`; `Text` with prefix `10.48550` or an `identifiers[]` entry of type `arXiv` → `preprint` (older arXiv DOIs carry `Text`, docs/research/04 correction 2); `JournalArticle` → `journal_article`; `ConferencePaper` → `proceedings_article`; `Book` → `book`; `BookChapter` → `book_chapter`; `Dissertation` → `thesis`; `Report` → `report`; `Dataset` → `dataset`; `Software`, `ComputationalNotebook` → `software`; `Standard` → `standard`; anything else → `other` |
| OpenAlex `type` + `primary_location.source.type` | `preprint` → `preprint`; `article` with source type `journal` → `journal_article`, with `conference` → `proceedings_article`, with `repository` → `preprint`; `book-chapter` → `book_chapter`; `book` → `book`; `dissertation` → `thesis`; `report` → `report`; `dataset` → `dataset`; `standard` → `standard`; `retraction`, `erratum` → `notice`; `paratext`, `peer-review`, `supplementary-materials` → `other` with `fragment_or_container`; anything else → `other` |
| DBLP `type` | `Journal Articles` → `journal_article`, or `preprint` when the venue is `CoRR`; `Conference and Workshop Papers` → `proceedings_article`; `Informal and Other Publications` → `preprint` when the venue is `CoRR`, else `other`; `Parts in Books or Collections` → `book_chapter`; `Editorship` → `edited_book`; `Books and Theses` → `thesis` for keys starting `phd/`, else `book`; `Data and Artifacts` → `dataset`; anything else → `other` |
| arXiv | always `preprint` |
| Semantic Scholar `publicationTypes` + `venue` | venue `arXiv`/`arXiv.org` → `preprint`; else the first of `Book` → `book`, `BookSection` → `book_chapter`, `Dataset` → `dataset`; else `Conference` without a journal type → `proceedings_article`, a journal type (`JournalArticle`, `Review`, `MetaAnalysis`, `CaseReport`, `ClinicalTrial`, `Study`) without `Conference` → `journal_article`, both → decided by `publicationVenue.type`, else `unknown`; only `Editorial`, `LettersAndComments` or `News`, or any other type → `other`; no types → `unknown` |
| PubMed / Europe PMC publication types + `doctype` | `Retraction Notice`, `Retraction of Publication`, `Published Erratum`, `Expression of Concern` → `notice`; `Preprint` → `preprint`; else `doctype` `book`/`chapter` → the book kinds, `citation` (or a `Journal Article`/`research-article` type without a doctype) → `journal_article` |

### 8.8 Pages and article numbers (`normalize.pages@1`)

1. Remove `pp.`/`p.` prefixes and surrounding whitespace.
2. Map `–`, `—`, `−`, `‐`, `--` and the word `to` to one separator, and split into first and last page.
3. Expand an abbreviated last page (`1425-37` → `1425-1437`) when it has fewer digits than the first page and is numerically smaller (marple does the same).
4. Keep roman numerals (`xii–xv`) as strings; they compare by string equality only.
5. A single token with a letter prefix (`e0123456`), or the value of `eid`/`articleno`, is an article number, not a page.
6. Provider values are parsed the same way (Crossref `page` and `article-number`, OpenAlex `biblio.first_page`/`last_page`, DBLP `pages`).
7. Leading zeros of a numeric article number are not significant: `061102` equals `61102` (Physical Review Letters prints six digits, Crossref deposits five).

---

## 9. Provider query plan

`core.matching.queries` builds the plan for one entry from the normalized view, the work kind, the configuration and the `PrivacyPolicy`. Every planned request is an `OutboundQuery`. A query the privacy policy refuses becomes `UNAVAILABLE(privacy_blocked)` with no request (ARCHITECTURE.md section 14). A disabled provider gives `UNAVAILABLE(disabled)` with no request.

### 9.1 Phase I: identifiers

1. **doi.org/ra first, for every DOI reading.** All DOI readings of the whole run are de-duplicated, sorted and sent to doi.org/ra in batches of `max_batch`. Each reading gets one of three answers: a registration agency (`Crossref`, `DataCite`, `mEDRA`, `JaLC`, `KISTI`, `CNKI`, `Airiti`, `OP`, `Public`, ...), "DOI does not exist", or unavailable.
2. **Route each registered reading to its agency's registry:**

   | Agency | Lookup | Then |
   |---|---|---|
   | Crossref | `crossref` `/works/{doi}` | `openalex` `/works/doi:{doi}` singleton (free; cross-check, retraction flags) |
   | DataCite | `datacite` `/dois/{doi}` | `openalex` singleton |
   | any other agency | none in 1.0 | `openalex` singleton only. If OpenAlex has no record, the identifier is "registered but not validated" and the search phase runs. |

   A reading that does not exist is not routed anywhere. A Crossref request is never sent for a DataCite DOI, so the "Crossref 404 for an arXiv DOI" failure mode cannot occur.
3. **arXiv ids** (only when `arxiv` is in `privacy.allowed_identifier_types`, ADR-019). First `datacite` `/dois/10.48550/arxiv.<id>`. If DataCite answers 404, then `arxiv` `id_list=<id>` (no version, one id per request; old-style ids never batched with new-style ids, docs/research/04 section 2.3b). The derived DOI inherits the privacy type of its source, `arxiv`, which the default policy allows (ADR-019 confirmed); a user who removes `arxiv` from the list also disables the derived DOI unless the entry itself contains the `10.48550` DOI.
4. **Other persistent identifiers**, each routed to the registry that owns or indexes it, in this order (`IDENTIFIER_ROUTES`). Each is sent only when its type is in `privacy.allowed_identifier_types` (ADR-019: every type by default). A type the user removed from the list gives `UNAVAILABLE(privacy_blocked)` and nothing is sent; a disabled provider gives `UNAVAILABLE(disabled)`.

   | Identifier | Provider | Plan step |
   |---|---|---|
   | DBLP key | `dblp` `/rec/{key}.xml?app=CiteProof_<ver>` | `identifier.dblp` |
   | PMID | `pubmed` (esummary) | `identifier.pmid` |
   | PMCID | `europepmc` (`PMCID:<id>`) | `identifier.pmcid` |
   | OpenAlex work id | `openalex` `/works/<id>` | `identifier.openalex` |
   | Semantic Scholar paper id | `semanticscholar` `/paper/<id>` | `identifier.s2` |
   | Semantic Scholar CorpusId | `semanticscholar` `/paper/CorpusId:<id>` | `identifier.s2_corpus` |

   PMID and DBLP key define work clusters (section 1.3). PMCID, OpenAlex and Semantic Scholar ids are lookup identifiers only: one OpenAlex or Semantic Scholar work may hold several versions, so they never join clusters. A record found by looking up the entry's own identifier is a candidate whose identifier comparison is `same`; a documented absence at the identifier's owner (PubMed for a PMID, DBLP for a key, OpenAlex and Semantic Scholar for their ids) is a `id.not_registered` signal. ISBN and ISSN have no lookup and are comparison fields only.
5. **Europe PMC for biomedical works.** An entry that carries a PMID or a PMCID is a biomedical work, and Europe PMC is consulted once for it: through the PMCID route above, or, for an entry with a PMID and no PMCID, by its PMID (`EXT_ID:<pmid> AND SRC:MED`, step `identifier.pmid.europepmc`, after the PubMed lookup; it needs `pmid` allowed). Europe PMC owns neither identifier: its records add a candidate (a second NLM source carrying the PMCID, the DOI, the publication types and the comment/correction links, section 15), and its `hitCount = 0` is never an absence fact. A PMID that PubMed did not answer is still checked when Europe PMC returned its record.

**Validation.** Every record found in phase I becomes a candidate with `retrieval = identifier_lookup` and is resolved like any other (sections 10 and 11). A phase-I candidate that is a MATCH is a **validated identifier match**.

### 9.2 Phase II: search

Phase II runs when **no** identifier of the entry produced a validated identifier match. That covers entries without identifiers, unregistered identifiers, identifiers pointing elsewhere, identifiers that resolved only to POSSIBLE, and unavailable or unvalidated lookups. It requires a title whose confidence is at least `privacy.min_title_confidence` and that has no blocking reason. Without such a title, every planned search is `UNAVAILABLE(privacy_blocked)`.

**Provider order per work kind** (sequential, ARCHITECTURE.md ADR-007):

| Work kind | Search order |
|---|---|
| `journal_article`, `proceedings_article`, `book_chapter`, `edited_book`, `book`, `notice` | crossref → openalex → dblp |
| `preprint` | datacite → openalex → crossref → dblp |
| `dataset`, `software` | datacite → openalex |
| `thesis`, `report`, `standard`, `webpage` | openalex → crossref → datacite |
| `other`, `unknown` | crossref → openalex → datacite → dblp |

The relevant registries of section 5 always come first, so the providers that determine coverage are consulted before the budget-limited or domain-specific ones.

**What each search sends.** Only the fields below are ever sent (`OutboundQuery`). The surnames are the family names of the first up to `SEARCH_MAX_SURNAMES` (3) authors, as single tokens (their ASCII-folded family key form, without whitespace).

| Provider | Request | Fields sent | Default rows |
|---|---|---|---|
| crossref | `/works?query.bibliographic=<title> <surnames> <year>&rows=<n>&select=<fixed list>` (no filters; the year may be wrong, docs/research/02 section 9) | title, surnames, year | 10 |
| openalex | `/works?filter=title.search:<title>&include_pulled=true&per_page=<n>&select=<fixed list>` (`include_pulled` is mandatory, docs/research/03 section 1.5) | title | 10 |
| datacite | `/dois?query=titles.title:"<title>"&page[size]=<n>`, plus `client-id=arxiv.content` for the `preprint` kind when an arXiv marker is present | title | 10 |
| dblp | `/search/publ/api?q=<title tokens> <first surname>&format=json&h=<n>&c=0&app=CiteProof_<ver>` | title, first surname | 10 |

`<n>` is `ProviderConfig.search_rows` if configured, otherwise the default above (the provider's `ProviderCapabilities.search_rows`). One result page is read (`max_pages = 1`).

### 9.3 Relation lookups

After phase II, at most **one** relation lookup (`RetrievalMode.RELATION`) may be made per entry: when the adopted record (section 14.1) carries a DOI that was seen only in an OpenAlex or DBLP record, the DOI is looked up at doi.org/ra and its agency's registry, so that a DOI is only ever proposed from its own registry record (section 14.3). The lookup is planned only for a DOI of an allowed identifier type and only when the entry has no DOI.

The follow-up requests go through `Provider.lookup_related` (steps `relation.doi.ra`, `relation.doi.registry`, `relation.doi.openalex`). It sends the same request as an identifier lookup, but the query and the candidates carry `retrieval = relation`, so a record found this way is never treated as a lookup of the entry's own identifier (it is never a validated identifier match and never an "id" candidate of section 11.1).

### 9.4 Early stop

After each provider in the search order, the search phase stops when all of these hold:

1. the best candidate so far is a MATCH;
2. its SBMV support (section 10.3) includes at least one version-specific feature (`container`, `volume`, `first_page`) or an identifier;
3. no other MATCH so far is in a different, not version-related cluster within `ambiguity_margin`.

**Merged works (`verdict.merged_versions@1`, `verdict.merged_versions_preprint@1`).** A stop is not taken while the verdict would not certify the best candidate because of a merged OpenAlex work (section 13, A27): no adopted record is a registry of record's, or the best is the preprint's record of a merged work and the entry, which does not cite a preprint, states a published version's volume, pages or venue. The search then goes on with the registries of record left in the work kind's order (for a conference or journal paper, DBLP; for an entry of unknown kind, DataCite and DBLP); other providers (OpenAlex, Semantic Scholar, plugin search providers) are skipped, since their records cannot say which version is cited. Conditions 1-3 are evaluated again after each of them. When a registry adds candidates and the conditions no longer hold (a competing match), the search continues as an ordinary search, every remaining provider included.

Providers after the stop are not consulted and have no coverage row. Early stop never happens without a MATCH, so it can never reduce the coverage that `LIKELY_FABRICATED` or `UNRESOLVED` depend on. Condition 2 means an entry with only a title and authors keeps searching, so that a conference and journal version of the same title can still be found as competitors (section 18.5).

### 9.5 Budgets

| Budget | Value | Where |
|---|---|---|
| doi.org/ra | one batch slot per DOI reading; readings capped at 4 per identifier | policy constant `MAX_IDENTIFIER_READINGS` |
| identifier phase | ≤ 1 registry lookup + ≤ 1 OpenAlex singleton per registered DOI reading; ≤ 2 requests per arXiv id; ≤ 1 per DBLP key | policy |
| search phase | ≤ 1 search request per provider in the plan, 1 page | policy, `ProviderConfig.max_pages` (default 1) |
| relation lookups | ≤ 1 per entry | policy |
| per provider per run | `ProviderConfig.max_requests_per_run` (default unlimited). Requests beyond it are `UNAVAILABLE(run_budget_exhausted)`, recorded. | config |
| per request | `ProviderConfig.timeout_s` (default 20 s); `max_retries` (default from `RateLimitPolicy`, 3); `max_retry_after_s` 60 | config / capabilities |
| OpenAlex keyless | the shared per-IP budget (0.1 USD per UTC day in the recorded headers) pays only for list requests: a title search or `filter=doi:` batch costs 0.001 USD, a singleton costs nothing (`RateLimitPolicy.budget_scope = "list"`). The gate reads `x-ratelimit-remaining-usd` and the price of list requests (`x-ratelimit-cost-usd`, `x-ratelimit-cost-required-usd`); once the remaining budget is below that price, list requests are `UNAVAILABLE(budget_exhausted)` without being sent, while singletons are still sent. The budget refusal (a 429 whose body says `daily_budget` or whose headers show a remaining budget at zero or below the price, `openalex.budget_answer@1`) is `UNAVAILABLE(budget_exhausted)`, never `rate_limited`, and its `Retry-After` (the time to the reset) does not block the singletons. A spent budget is kept in the user store per provider and UTC day, so a later run of the same day does not send searches that would be refused | `RateHeaderRule`, `RateLimitPolicy.budget_scope` |
| per provider per UTC day | `RateLimitPolicy.daily_request_budget` (none of the built-in providers declares one; a plugin provider may). At most that many network requests per provider and UTC day (each retry counts; cache hits do not). The count is kept in the user store, so it holds across the runs of one day; with `--no-store` it is kept in memory for the run. Beyond it a request is `UNAVAILABLE(budget_exhausted)` and is not sent | `ProviderCapabilities.rate_limit` |
| doi.org/ra stored answers | every batch answer is also stored as one slice per DOI. A later chunk whose whole batch is not stored asks for each DOI with a stored slice alone (answered from the cache, or from the replayed snapshot) and sends only the other DOIs as one batch (FR-042) | cache |

Users without an OpenAlex key should set `providers.openalex.max_requests_per_run` (about 90 searches fit the keyless daily budget, docs/research/03 section 1). DOI singletons are free and do not count against that budget.

### 9.6 Coverage rows

One `ProviderCoverage` row is built per provider consulted for this entry, aggregating all of that provider's calls for the entry in plan order:

- `requests` = the number of requests attempted for the entry (a memo or cache hit counts, because it produced an exchange).
- outcome:
  - `unavailable`, with the reason of the first unavailable call, if **any** planned call was unavailable. A provider is reachable only if every request planned for it got an answer.
  - otherwise `found` if any call returned records.
  - otherwise `not_found`.
- `relevant_to_work_kind` from the relevance table for the entry's work kind.

doi.org/ra gets a `registration_agency` row: `found` when at least one reading has an agency, `not_found` when all readings do not exist, `unavailable` otherwise. The Retraction Watch dataset gets a `dataset` row.

---

## 10. Candidate scoring

### 10.1 Candidates

Every record returned by a provider is a `Candidate` with `candidate_id = <provider>:<provider_record_id>`. Records with the `fragment_or_container` flag still become candidates (they may block `search.no_candidate`), but they fail `kind.compatible@1`. Search results are taken in provider rank order up to `search_rows`. Rank is informational only.

### 10.2 Comparators and Fellegi–Sunter weights

Each comparator returns a level. The weight is `MatchingConfig.weights[field][level]`, an integer in milli-bits (`round(1000 · log2(m/u))` for hand-configured `m` and `u`, docs/research/11 section 2.2). A missing value on either side gives level `missing` and weight 0. `total_weight` is the integer sum. `FieldComparison` records the comparator id, both values, the score, the level and the weight.

| Field | Comparator | Scorer and levels |
|---|---|---|
| identifier | `identifier.same@1` | `same` when a DOI reading or the arXiv base id of the entry equals one of the candidate's (exact string equality after normalization); otherwise `missing`. A *different* identifier is not a weight; it is the constraint `identifier.conflict@1`. |
| title | `title.indel_ratio@1` | `rapidfuzz.fuzz.ratio` (normalized Indel similarity) on the title keys, divided by 100, maximized over the record's title variants (section 8.1). `exact` if the keys are equal; `near` if score ≥ `title_near`; `similar` if score ≥ `title_similar`; else `diff`. `token_set_ratio` and Jaro–Winkler are never used for titles: they score subset titles ("X" vs "X: Erratum") and shared prefixes ("Language models are few-shot learners" vs "… unsupervised multitask learners": 0.73 ratio, 0.86 token-set) too high (docs/research/11 section 1.3). |
| authors | `authors.family_sequence@2` | Over the family keys (section 8.2; two swapped keys are never compatible, step 6). `all_family`: the lists are pairwise compatible family by family over their full length, or over the shorter length when either list is truncated. `first_family`: the first families are compatible. `some_overlap`: the overlap count is ≥ 1. `none`: otherwise. |
| authors (not comparable) | `authors.corporate_vs_persons@1` | `uncertain` (weight 0) when one list is corporate and the other persons (section 8.2 step 5 (f)). |
| year | `year.distance@1` | `exact` at distance 0; `pm1` at distance 1; `diff` otherwise (distance as in section 8.6). |
| venue | `venue.equivalence@1` | `same` if equivalent (section 8.3); `uncertain` (weight 0, like `missing`) for a word-subset pair (section 8.3 step 3 (c)); `diff` otherwise. |
| pages | `pages.first_last@1` | After parsing (section 8.8): `same` if the first pages are equal and the last pages are equal or one is absent, or the article numbers are equal; `diff` otherwise. |

**Default weights** (`MatchingConfig.weights`, milli-bits; docs/research/11 section 2.2, plus the identifier row):

| Field | Levels |
|---|---|
| identifier | same 19858 (`m = 0.95`, `u = 10⁻⁶`) |
| title | exact 10814, near 5129, similar 1000, diff −6626 |
| authors | all_family 9731, first_family 2322, some_overlap −1000, none −6490 |
| year | exact 4087, pm1 263, diff −4824 |
| venue | same 4907, diff −1293 |
| pages | same 12773, diff −1737 |

What the default thresholds mean in practice (`upper` 12000, `lower` 4000):

- title exact + year exact = 14901: MATCH-level weight
- title exact + first author = 13136: MATCH-level weight
- title near + all authors = 14860: MATCH-level weight
- venue + first page + year = 21767: MATCH-level weight without a title (journal references without titles, docs/research/01 section 4.3)
- title exact alone = 10814: POSSIBLE
- identifier alone = 19858: weight above `upper`, but `evidence.corroboration@1` (section 11) caps it at POSSIBLE

### 10.3 SBMV validation, adapted from Crossref marple

Crossref's Search-Based Matching with Validation (`gitlab.com/crossref/marple`, MIT, P 0.981 / R 0.946; docs/research/01 section 4.4) validates every search hit locally before accepting it. CiteProof ports its validation idea to structured entries. It never sends the raw reference string, and it never uses the provider's relevance score, which is uncalibrated across queries (docs/research/02 section 3.5). The port uses `anyascii`, not `unidecode`.

**Features.** Each feature is present when the *entry* has the value. Its candidate value `c ∈ [0, 1]` is:

| Feature | Candidate value |
|---|---|
| `title` | the title comparator's score |
| `first_author` | `rapidfuzz.fuzz.ratio(entry first family key, candidate first family key) / 100`, maximized over alternate keys (marple uses `partial_ratio` on the raw string; structured keys make `ratio` the faithful equivalent) |
| `year` | 1 at distance 0; 0.5 at distance 1 (marple's half credit); 0 otherwise |
| `container` | 1 if the venues are equivalent, else 0 |
| `volume`, `issue`, `first_page`, `last_page`, `article_number` | one feature per integer in the entry's field (leading zeros stripped): 1 if the same integer occurs in the candidate's corresponding field, else 0. An entry number the candidate cannot explain therefore counts against it, as marple's "unmatched features" do. |

**Similarity** (`sbmv.similarity@1`) is the generalized Jaccard `Σ min(e, c) / Σ max(e, c)` with the entry vector all ones. That is `Σ c / |features|`, rounded to 6 decimal places.

**Support** (`sbmv.support@1`) counts the agreeing features among `title` (c ≥ `title_floor`), `first_author` (c ≥ 0.7, marple), `year` (c ≥ 0.5), `container` (c = 1), `volume` (c = 1) and `first_page` or `article_number` (c = 1).

**Required support** is `sbmv_support_journal` (4) for a candidate of kind `journal_article` and `sbmv_support_other` (3) for every other kind (marple), capped by availability, because CS proceedings and preprints often have no volume or pages (docs/research/01 section 4.4): `R_eff = max(2, min(R, A))`, where `A` is the number of support features present on *both* sides.

The **SBMV gate** passes when `support ≥ R_eff` and `similarity ≥ sbmv_accept` (0.34, marple's acceptance threshold). It applies to candidates retrieved by search or relation lookup. A candidate retrieved by an identifier already in the entry is exempt, because the identifier is its support. The gate result is recorded as the constraint `sbmv.validation@1` (section 11) and the trace records similarity, support and `R_eff`.

---

## 11. Hard identity constraints and the candidate decision

### 11.1 Constraints

Each constraint is a `ConstraintOutcome` with a Kleene value:

- `true`: satisfied
- `false`: violated
- `unknown`: the inputs exist but the truth cannot be determined

A constraint whose inputs are absent is **not applicable**. It is not listed, and the trace records `skipped`, so missing data never causes abstention.

Each constraint has an effect when it is `false`:

- **break**: the candidate is NON_MATCH
- **cap**: the candidate is at most POSSIBLE

The effect depends on how the candidate was retrieved. Candidates retrieved by an identifier already in the entry ("id") get weaker effects, so that an entry with a correct DOI but a garbled title becomes `METADATA_MISMATCH`, not `UNVERIFIED`. Search and relation candidates are "search".

| Constraint | Applies when | `false` when | `unknown` when | Effect (search / id) |
|---|---|---|---|---|
| `identifier.conflict@1` | both sides have a DOI (or both an arXiv id) | the identifiers differ, are not version-related, **and** the entry's own identifier produced a validated identifier match | the identifiers differ and the entry's identifier lookup is unavailable or unvalidated (registered at an agency without a 1.0 registry, or resolved only to POSSIBLE) | break / n.a. |
| `title.floor@1` | both titles present | title score < `title_floor` (0.75) | as `false`, but the entry title confidence is below HIGH | break / cap |
| `year.tolerance@1` | both have years | year distance > `year_tolerance` (1) for kinds `journal_article`, `proceedings_article`, `book_chapter`, `preprint`, `notice` | the distance exceeds the tolerance for `book`, `edited_book`, `thesis`, `report`, `standard`, `dataset`, `software`, `webpage`, `other`, `unknown` (editions, reprints, versions) | break / cap |
| `kind.compatible@1` | both kinds known (not `unknown`) | the pair is incompatible: (a) either side `fragment_or_container`; (b) exactly one side is `notice`; (c) `book` vs `book_chapter`, or `edited_book` vs `proceedings_article`/`book_chapter`; (d) `dataset`/`software` vs any text kind; (e) `thesis` vs any non-thesis kind | – | break / cap |
| `version.class@1` | both version classes known | the classes are incompatible (section 1.2) | – | cap / cap |
| `authors.overlap@1` | both lists have ≥ 1 parsed family | `min(nA, nB) ≥ author_overlap_min_authors` (3) and overlap / `min(nA, nB)` < `author_overlap_min` (0.6); or `min(nA, nB) < 3` and the overlap is 0 | as `false`, but either list has confidence below HIGH or contains a corporate name | cap / cap |
| `evidence.corroboration@1` | always | fewer than two comparisons have a positive weight, or none of the positive ones is `title` or `authors` (an identifier alone, or a year and a venue alone, never verify a reference) | – | cap / cap |
| `sbmv.validation@1` | search and relation candidates | the SBMV gate fails (section 10.3) | – | cap / n.a. |

Compatible kind pairs include `journal_article` ~ `proceedings_article` and `proceedings_article` ~ `book_chapter` (Crossref registers LNCS proceedings papers as `book-chapter`). Pairs with `other` or `unknown` are always compatible. A pair in different version classes is handled by `version.class@1`, not `kind.compatible@1`.

Thresholds cross-checked against the research:

- `title_floor` 0.75 is marple's title support threshold. It rejects the GPT-2/GPT-3 title confusion (Indel ratio 0.727, docs/research/11 section 1.3), which 0.70 would not.
- `author_overlap_min` 0.6 for ≥ 3 authors is the threshold RefChecker, HaRC and HalRef all use (docs/research/01 section 7.1).
- `year_tolerance` 1 follows "year off by ±1 is normal variation" (docs/research/01 section 7.1) and the duplicate engine's cannot-link (docs/research/11 section 2.4). The year *set* already absorbs online-first versus print years.

### 11.2 The candidate decision (`resolve.decision@1`)

Evaluated in this order, first match wins:

1. `total_weight < lower` → `non_match`
2. any constraint with effect *break* is `false` → `non_match`
3. for an id candidate, `id.resolves_to_other_work` holds (section 2.2) → `non_match`
4. any constraint is `unknown` → `abstain`
5. `total_weight ≥ upper` and no constraint with effect *cap* is `false` → `match`
6. otherwise → `possible`

The trace records each constraint, the weight sum and the rule that decided. A candidate that is `non_match` with `total_weight ≥ lower` still blocks `search.no_candidate` (section 2.2).

---

## 12. Best candidate, version policy and ambiguity

### 12.1 Selection (`resolve.best@1`)

1. **A validated identifier match wins.** If any id candidate is a MATCH, the best is the id MATCH with the highest weight (ties by `candidate_id`). No ambiguity test is made against search candidates, and search normally did not run (section 9.2).
2. **Otherwise the best MATCH.** Order MATCH candidates by `(-total_weight, candidate_id)`. Call the first one `B0`.
3. **Version adjustment.** Among the MATCH candidates in `B0`'s cluster or version-related to it, choose the one whose version class equals the entry's (published entry → published record; preprint entry → preprint record), by `(-total_weight, candidate_id)`. If none has the entry's class, keep `B0`. An entry of version class `any` (it names no version) prefers no class: `B0` stands (a record of unknown type is not preferred over a stronger preprint or published match), and a tie between the two versions is decided by section 12.3. When `B0` is a merged OpenAlex work (`openalex.preprint_doi_moved`), the chosen record replaces it only if it compares with the entry at least as well on title, year and venue (comparison weights, section 1.3 (3)). This is `B`.
4. **Otherwise the best POSSIBLE**, with id candidates first, then `(-total_weight, candidate_id)`.
5. **Otherwise the best ABSTAIN**, then the best NON_MATCH with `total_weight ≥ lower`, for display only. Otherwise `best_match` is empty.

`alternatives` holds every other candidate with `total_weight ≥ lower`, sorted by `(-total_weight, candidate_id)` (the order the model validator requires).

### 12.2 Version policy for matching

- A published entry is verified against the published version, and a preprint entry against the preprint. When only the other version is found, `version.class@1` caps it at POSSIBLE. The verdict is then `UNVERIFIED` (row 11) with the other version as an alternative. CiteProof does not claim that a cited venue exists because the preprint does.
- When both versions are MATCH-level and version-related, they are not competitors (no `AMBIGUOUS`), and the entry's own version is the best.
- A cited preprint whose published version is known (relation evidence) is still `VERIFIED` against the preprint. The published version is surfaced by the duplicate stage as a `RelatedLink` and by `CP-STAT-003`, never as a correction.
- An OpenAlex work whose own DOI is the arXiv DOI while its primary location is a named source that is not a repository or preprint venue (`openalex.mixed_versions@1`) keeps the arXiv DOI and id as `location` relations instead of its own identifiers (flag `openalex.preprint_doi_moved`), so it never stands for the preprint.
- An OpenAlex work whose primary location is a repository that is not a preprint server (a university archive, a digital library) takes its venue, publisher and kind from its first location in a journal, conference or book source, or has no venue when there is none (`openalex.repository_location@1`): a repository's name is never a venue and its host never the publisher ("Czech digital mathematics library" for a Kybernetika article). An e-book platform ("Springer eBooks") is flagged `openalex.platform_venue` and is never taken for a venue (sections 13 A19, 14.3).
- An OpenAlex work merges versions (docs/research/03 section 1, docs/research/11 section 3.5). Its kind comes from its type and primary location, and its DOI may belong to another version. Such a DOI is never adopted directly (section 14.3).

### 12.3 Ambiguity (`resolve.ambiguity@1`)

Let `B` be the best MATCH from step 2 or 3 of section 12.1 (not a validated identifier match). The *competitors* are the MATCH candidates that are in a different work cluster from `B` and not version-related to it. If some competitor `C` has `w(B) − w(C) < ambiguity_margin`, the result is `AMBIGUOUS` (row 5), with `B` as `best_match` and the competitors in `alternatives`. Otherwise `B` stands, and the trace records the margin to the nearest competitor.

**Version tie (`resolve.version_tie@3`).** When the entry names no version (version class `any`: a `misc` entry, or a typeset item with only authors, title and year) and `B` is a preprint or a published record, a MATCH of the other version class (not `any`) **in `B`'s work cluster or in a version-related cluster** within `ambiguity_margin` of `B` also makes the result `AMBIGUOUS`: choosing the preprint or the published version would be a guess. Version 3 also ties such a MATCH outside the margin when its identifier, year, venue and pages comparisons have the same levels as `B`'s: nothing the entry gives prefers either version, and the weight gap comes from how each record spells the authors or the title (`deluca`: OpenAlex's merged work splits "Valerio De Luca" as the typeset reference does, DataCite's preprint writes "De Luca"). Version 2 added the same cluster: an aggregator record that carries both the arXiv id and the published DOI puts both versions in one cluster (`sihag`: the NeurIPS paper and its arXiv preprint of the same year). `Resolution.version_tied` lists those candidates, and the `VerificationResult` validator accepts such a same-cluster version tie as the second MATCH of an `AMBIGUOUS` result (the tie step is in the trace). A version tie does not hold the search open (section 9.4): more registries cannot tell which version is cited.

The default margin of 2000 milli-bits is a likelihood ratio of 4. Any single distinguishing field exceeds it (venue same versus diff: 6200; first versus all authors: 7409; pages: 12773), so `AMBIGUOUS` arises only when the entry's own fields cannot tell the candidates apart. That is the rebiber rule "near-equal scores → human review" (docs/research/01 section 7.4), restricted to genuinely different works.

---

**Aggregator DOI of another version (`resolve.aggregator_doi_version@1`).** A search MATCH on an aggregator record (OpenAlex, Semantic Scholar) whose DOI belongs to a registry record that is not itself a MATCH, and that differs from the entry in year, pages or venue where the aggregator record does not, is capped at `POSSIBLE` (a `version.class@1`-style cap, traced). The aggregator has mixed two versions: the entry's metadata with another version's DOI (a 1986 chapter and its 1988 reprint in another book). Neither the DOI nor that record's pages are proposed.

**Reports (`version.class@1`).** A technical report is another version than a journal article, a proceedings paper, a chapter, a book or a thesis of the same title: the pair is incompatible (cap).

## 13. Abstention rules

CiteProof abstains rather than guess. Each rule below names what happens instead of a decision.

| # | Situation | Behaviour |
|---|---|---|
| A1 | No identifier and no title at confidence ≥ `privacy.min_title_confidence` (for example a PDF title with `field_boundary_ambiguous`) | Searches are `UNAVAILABLE(privacy_blocked)`; nothing is sent; the verdict is `NOT_CHECKED` (row 1) |
| A2 | A hard constraint is `unknown` for a candidate with weight ≥ `lower` | The candidate is `abstain`; `LIKELY_FABRICATED` is impossible (validator); the verdict falls through to `UNVERIFIED` with the candidate in `alternatives` |
| A3 | Two MATCH candidates of different works within the margin | `AMBIGUOUS`; no corrections are proposed |
| A4 | An identifier lookup could not be made or answered (including privacy, disabled, unsupported, offline, budget) | `UNRESOLVED` unless a MATCH exists; never `LIKELY_FABRICATED` |
| A5 | Fewer than `min_reachable_providers` relevant registries answered | `UNRESOLVED` unless a MATCH exists |
| A6 | Basis fields below confidence HIGH (typical for PDF input) | No STRONG signal can rest on them; identifier readings are all checked; at most `MAX_IDENTIFIER_READINGS` readings |
| A7 | The work kind has fewer than 2 relevant registries | `LIKELY_FABRICATED` impossible; "nothing found" is `UNVERIFIED` |
| A8 | `verdict.allow_likely_fabricated = false` | Row 10 is skipped; the result is `UNVERIFIED` with all signals reported |
| A9 | A provider value is missing or malformed (Crossref `issued: [[null]]`, a DBLP string number that does not parse) | The comparison is `missing` (weight 0), never `diff` |
| A10 | The version class of the found record differs from the entry's | The candidate is at most POSSIBLE (section 12.2) |
| A11 | Retraction sources disagree on direction or only a title stamp exists | `RetractionStatus.AMBIGUOUS` (section 15); never "not retracted" |
| A12 | An all-upper-case registry title, or a registry title containing markup that cannot be converted to LaTeX deterministically | No title correction is proposed (section 14.4) |
| A13 | The best record was retrieved by the entry's identifier, is only POSSIBLE, and its title is below `title_floor` and does not contain (nor is contained in) the entry title (`verdict.identifier_record@1`) | Row 8 does not apply: the record is not shown to be the cited work (it may be the work an invented reference borrowed its identifier from). No difference is proposed; the verdict falls through to rows 9-11 |
| A14 | Both titles carry numbers and no title of the best record has the entry's digit runs (`title.numbers@1`: bulletin no. 658 versus no. 659, a later survey wave) | No link: the record is a sibling in a series. `best_match` is empty, the record stays in `alternatives`, no difference is proposed |
| A15 | The best record was found by search, its pages share no page with the entry's, and its volume or issue differs too (`locator.conflict@1`) | No link: a recurring item (book reviews, abstracts) of another issue. As A14 |
| A16 | A `misc`/`unpublished`/`online` entry with no venue and no identifier is matched by search to a journal, proceedings or chapter record that differs in an identity field (`verdict.version_unknown@1`) | No link and no `METADATA_MISMATCH`: the entry may cite the preprint under its own title. As A14 |
| A17 | The entry names a published (non-preprint) journal or booktitle while the adopted record is a preprint (`verdict.version_conflict@1`) | `METADATA_MISMATCH` with no field difference: which version is cited is not known, so nothing of the preprint record is proposed. A venue read from plain text (section 7.3) counts only when it was read at HIGH and carries no reason of `IDENTITY_UNRELIABLE_REASONS` (`container_role_uncertain` included): a field not read reliably is never the basis of a mismatch. A pasted container that is a preprint marker or a preprint server ("Preprint, arXiv.", "[Preprint]. arXiv.") next to a preprint record is no venue difference either (`verdict.preprint_container@1`); any other container that differs stays a difference, reliably read or not, and one not read reliably holds the verdict back to `UNVERIFIED` (section 7.3) |
| A18 | An entry read from typeset text (bibitem, `thebibliography`, PDF) whose difference is an artefact of extraction (`verdict.rendered_text@1`): an inferred entry type; an author list whose record family names appear in order with their given names, initials or initials run together ("LO" for "Lars O.") in the reference text; when no author was extracted from a list printed with "et al.", the record's first three family names in order; another value of at least eight characters printed verbatim in the reference text; a shorter value with a letter that the reference text holds more often than the extracted fields do ("IEEE" printed as the publisher); a venue cut short by the extractor whose continuation in the reference text is a written form of the record's venue | The difference is not reported (trace `not_a_defect`). The `\bibitem[...]{...}` head and a leading `[n]` label are not part of the reference text |
| A19 | The best candidate is a MATCH without identity-relevant differences, the entry prints a venue, no venue difference is proposed (a DBLP short name is never proposed), every venue comparison of the adopted records is `diff`, and the venue of every adopted record that has one shares no distinctive word, no word prefix and no substring with the entry's (`verdict.venue_unconfirmed@1`) | No link and no correction: the reference may combine this work's title and authors with another work's venue (`kwon`: a NeurIPS 2025 paper printed with the booktitle and pages of ICWS 2024). The verdict falls through to rows 9-11 |
| A20 | The entry names no version and both versions match within the margin, or with the same identifier, year, venue and pages levels, in one work cluster or in version-related ones (`resolve.version_tie@3`, section 12.3) | `AMBIGUOUS`; no corrections are proposed |
| A21 | A value only an aggregator record holds (OpenAlex, Semantic Scholar: no registry or DBLP record of the adopted set has a value for the field; `verdict.aggregator_values@1`) | The value is never proposed. A correctable difference with such a value is withheld (traced, as section 14.4: if nothing else differs the verdict is `VERIFIED`). When every identity-relevant difference is of that kind (a repository copy's venue, a successor journal's name, a parsed display name, a deposit's typo in the title) the record is not shown to be the cited work: no link, no correction, no `METADATA_MISMATCH`; the verdict falls through to rows 9-11 |
| A22 | A registry title that keeps a TeX display formula (`$$...$$`) next to its plain rendering | The title is not proposed and the title difference is correctable (withheld): the deposit, not the reference, carries the defect |
| A23 | An entry read from typeset text whose difference a line break explains (`verdict.reading_alternative@1`): a PDF DOI that differs from the record's only in hyphens; a `.bbl` or LaTeX item whose text, with its line-end hyphens joined, holds the record's value; a field whose extraction recorded another reading (`Uncertainty.alternatives`) equal to the record's value; a field marked `dehyphenation_ambiguous` that equals the record's value, or whose reference text holds it (at least 16 letters and digits), once hyphens are deleted | The difference is not reported (trace `not_a_defect`). Words must still be separated alike ("ofent" is not "of ent"), and a hyphen inside a line of a `.bbl` ("waste-water") or in a field the extraction did not mark stays a difference |
| A24 | The adopted record is a whole book or edited volume, or a chapter or proceedings paper whose container is a series: the record lists two container titles (the series and the volume; Crossref then keeps the volume title and flags `crossref.series_container`), or its container equals the entry's own `series` (`verdict.book_series@1`; chapters are covered since the precision review) | Its container title is the series it appeared in, not a venue the reference must print: the venue is neither compared nor added, and A19 does not apply (a typeset book reference's "venue" is usually its publisher) |
| A25 | The best record was found by search, is a DataCite journal or proceedings article that names no container, and the entry names a venue (`verdict.repository_copy@1`) | No link and no correction: the record is a repository's deposit of a copy (Zenodo, an institutional archive), another deposit than the published article the entry names. As A14. An entry that gives the DOI itself, or names no venue (software, a data set), is not affected |
| A26 | The adopted records of a book list the same persons as the entry in another order, and fewer than two non-aggregator lineages give that order (`verdict.book_author_order@1`) | No author correction and no identity-relevant difference: the order of a first edition's title page is not established by one record |
| A27 | No adopted record is a registry of record's (Crossref, DataCite, DBLP, arXiv, PubMed) and one is an OpenAlex work that merges a preprint with a published version (`openalex.preprint_doi_moved`; `verdict.merged_versions@1`); or the best match is a preprint-class record, the entry's version class is not `preprint`, the entry states a volume, pages or a venue the preprint record does not name, and a merged OpenAlex work that is a MATCH holds the same work with no registry of record's published record among the matches (`verdict.merged_versions_preprint@1`) | No link (`UNVERIFIED`): which version the work stands for is not known until a registry of record confirms it, and a preprint record carries no published venue or pages to compare with a published citation. The search goes on to ask them (section 9.4), and their published record of the same work is version-related to the merged work (section 1.3 (3)) |
| A28 | One author list is corporate and the other persons (`authors.corporate_vs_persons@1`) | Authors are not compared: no author difference, no `CP-META-003`/`CP-META-014`, no author correction |
| A29 | The entry title and a full title of the adopted record differ by at most 2 characters on their title keys (at least 20 characters long), while every author family name and the exact year agree and the identifier or the venue compares as the same (`title.slip@1`) | A typing slip on one side or the other ("Germany" for "German", "Choosen"): the title difference is correctable, not identity-relevant, so it is no `METADATA_MISMATCH`; the corrected list reports it and never applies it (section 14.6). Without an identifier or a venue to tie the two, one letter may separate a preprint's title from its published version's, and the rule does not apply |

---

## 14. Field-level correction rules

Corrections are proposed only for verdicts `VERIFIED_WITH_CORRECTIONS` (correctable differences) and `METADATA_MISMATCH` (all differences, `SUGGEST` only). `ID_POINTS_ELSEWHERE` may additionally propose replacing or removing the identifier (section 14.3). No provider-derived correction is ever proposed for `AMBIGUOUS`, `HYBRID_SUSPECTED`, `IDENTIFIER_CONFLICT`, `UNVERIFIED`, `UNRESOLVED`, `LIKELY_FABRICATED` or `NOT_CHECKED`. Rule-based (syntax and format) diffs are independent of the verdict.

### 14.1 The adopted record: never cross publication identity

The **adopted set** is the best candidate together with every other candidate **in the same work cluster** (the same DOI, arXiv id, PMID or DBLP key) **and of the same version class as the best** (preprint, published or unknown; `verdict.same_version_values@1`) whose decision is MATCH, or which was retrieved by the entry's own identifier and is not NON_MATCH. Candidates that are merely version-related (the preprint of a published entry, or the reverse) are **not** in the adopted set. A cluster can hold both versions of a work (an aggregator record carries the arXiv id and the published DOI); the records of the other version class in it supply no value either, so a reference matched to the preprint is never given the published version's DOI, venue or pages (`dai`: a 2020 arXiv reference was given the DOI of the 2021 RSS paper). Values from another work cluster are never used, so a correction can never silently attach another publication.

For each field, the adopted value is taken from the first source in the **authority order** that has a value:

| Cluster | Authority order |
|---|---|
| has a Crossref-registered DOI | crossref → openalex → dblp |
| has a DataCite-registered DOI (including arXiv) | datacite → arxiv → openalex → dblp |
| no DOI (for example a DBLP-only proceedings paper) | dblp → openalex → crossref → datacite |

Aggregator records (OpenAlex, Semantic Scholar) never supply a value on their own (`verdict.aggregator_values@1`, A21): the value comes from the first registry or DBLP record in the order that has one; an aggregator's value is only used to confirm the entry (section 14.2 rule 3).

Field-specific exceptions:

- **authors**: a source with `authors_truncated` is skipped when a later source has the full list and agrees on the prefix.
- **year**: the proposed value is Crossref `published-print` when present, else `issued` (or the first source's year). A year is proposed only when the entry year is outside the record's year set.
- **title**: retraction stamps and markup are never adopted (section 14.4).
- **pages**: the page range; if absent, the article number.

### 14.2 Agreement and conflicts

For the adopted value of a field, `agreeing_lineages` lists the source lineages (`PROVIDER_LINEAGE`; OpenAlex counts as Crossref) of every adopted-set record whose normalized value equals it. A **conflict** exists when another lineage in the adopted set has a non-equivalent value for the same field. The conflict policy:

1. The adopted value still follows the authority order. CiteProof never averages, merges or invents values.
2. A field with a conflict is always `SUGGEST`, never `AUTOFIX`, and the conflicting values with their evidence are listed in the issue.
3. If the entry's value equals any source's value, no diff is proposed for that field. The entry already agrees with an authoritative source.

### 14.3 Per-field rules

| Field | Proposed when | Op | Mode limit |
|---|---|---|---|
| `doi` | The entry has no DOI, and the adopted DOI comes from a record retrieved from that DOI's own registry (Crossref or DataCite), whose version class equals the entry's. A DOI seen only in OpenAlex or DBLP is first confirmed by the relation lookup (section 9.3). A `10.48550` or `posted-content` DOI is never added to a published entry, and a repository deposit's DOI is never added to an entry that names a venue (A25). | ADD | SUGGEST (identity field from search) |
| `doi` (`ID_POINTS_ELSEWHERE`) | The entry DOI resolves to another work. If search found a MATCH with a DOI: CHANGE to it. Otherwise: REMOVE, with the identifier record and `id.resolves_to_other_work` as evidence. | CHANGE / REMOVE | SUGGEST; REMOVE is never AUTOFIX |
| `title` | An identity-relevant title difference (METADATA_MISMATCH), or a missing subtitle (section 3) | CHANGE | SUGGEST unless basis `identifier_lookup` |
| `author` | The family-name sequence differs (METADATA_MISMATCH). Never for given-name, initial or truncation differences. Value written as `Family, Given and ...`, particles as the von part. | CHANGE | SUGGEST unless basis `identifier_lookup` |
| `year` | The entry year is outside the record's year set | CHANGE | SUGGEST unless basis `identifier_lookup` |
| `journal`/`booktitle` | Missing (ADD), or not equivalent (CHANGE). An abbreviation versus a full title is **not** a correction (that is `CP-META-005`/consistency): no CHANGE when the entry venue is a written form of the record's (`venue.written_form@3`, which adds the acronym, contraction, article, country-tag and series forms of section 7; `@2`: the same number of significant words, each a prefix of the record's word of at least three letters, or of one letter next to a word of at least three, as "Fundam. Informaticae" for "Fundamenta Informaticae" and "MIS Q." for "MIS Quarterly"; or the part before `:` or `=` of one side equals the other with spaces ignored, as "Euro surveillance : bulletin ..." for "Eurosurveillance"). DBLP's journal and booktitle are its own short names ("NeurIPS"): they may confirm the entry's venue but are never proposed, and a venue CHANGE needs a non-DBLP record with a venue. An OpenAlex e-book platform name (`openalex.platform_venue`) is no venue, and the container of a whole book or edited volume is its series, never proposed or compared (`verdict.book_series@1`, A24). For an entry read from typeset text, a venue the extractor cut short ("Fundam" of "Fundam. Informaticae") is no difference when the reference text, from the extracted venue on, continues it into a written form of the record's venue (`verdict.rendered_text@1`). | ADD / CHANGE | rule policy |
| `volume`, `number`, `pages`, `publisher`, `issn`, `isbn` | Missing, or different after normalization | ADD / CHANGE | rule policy |
| `@type` | `misc`/`unpublished`/`online` and the record kind is more specific | CHANGE | SUGGEST |
| `url`, `note`, `abstract`, `keywords`, `file`, custom fields | Never | – | – |

**Inherited values.** A difference in a value inherited through `crossref`/`xdata` targets the parent record (`FieldDiff.target_record_id`). The writer never materializes parent fields into children.

**AUTOFIX** is possible only when every one of these holds; otherwise the mode is `SUGGEST`:

- the verdict is `VERIFIED_WITH_CORRECTIONS`
- the rule's correction policy allows `autofix`
- identity fields have basis `identifier_lookup` (`Correction` validator)
- the value is confirmed by at least `requires_agreement` distinct lineages, with no conflict (section 14.2). Page values are compared in their canonical form (`parse_pages`, then the BibTeX form), so `{725--737}` from Crossref and `725-737` from OpenAlex agree.
- a `pages` value is one strictly ascending page range `a--b` written in full; an article number or a single page (`e1000403`, `40`, `1--1`), an abbreviated range (`1425--37`), a range that would replace an article number or a single page in the entry (`7192646` -> `1--13`), a range from page 1 where the entry's value did not start there (Crossref gives some article-numbered journals the page span of the article's PDF), and a change that only drops or adds a page's letter prefix or suffix (`S57-67` -> `57--67`: a supplement page whose `S` one registry leaves out) are `downgraded:pages_form` and need a person's approval
- a `volume` or `number` value is a plain designation: a number without a leading zero, optionally with one letter (`12A`), `S<n>`, a roman numeral or an ascending range (`1-2`); a registry's own notation (`Volume 13`, `2_suppl`, `0`, `05`) and a change that only rewrites the notation of the entry's value (`suppl 2` -> `S2`) are `downgraded:value_form`
- a value from a record of an article published ahead of its issue (Crossref volume `PP`, whose issue `99` and pages `1-1` are placeholders) is `downgraded:early_access`
- a value of the publication (venue, volume, number, pages, doi) from a record of another known kind of publication than the entry type cites (a journal article for an `@inproceedings`, a proceedings paper for an `@article`) is `downgraded:record_kind`; a record of unknown kind or a preprint is left to the other gates
- the diff is not a REMOVE

### 14.4 Values that are never adopted

- retraction stamps (`RETRACTED:`, `WITHDRAWN:`, `Notice of Retraction`)
- DBLP's trailing title period and homonym suffixes
- markup-bearing titles (JATS, MathML) that cannot be converted to LaTeX deterministically
- all-upper-case registry titles (a case transformation would be an invented fact)
- registry titles with a TeX display formula (`$$...$$`) kept next to its plain rendering (A22)
- values only an aggregator record holds (A21)
- Semantic Scholar casing and abbreviated given names (when that provider exists)

In these cases the difference is still reported. Only the proposed value is withheld.

### 14.5 Capitalization brace protection and LaTeX encoding (`corrections.protect@1`)

Before decoding, the reader records the user's brace-protected tokens: every top-level `{...}` group in the raw title that is not a command argument (`{BERT}`, `{ImageNet}`, `{G}aussian`), and whether the whole title is double-braced (`{{...}}`). When a registry title is adopted:

1. Tokenize the registry title.
2. For each protected group of the original, find its first not yet used occurrence in the registry title by folded comparison (section 8.1, steps 3–6) and replace that occurrence with the original braced text verbatim. The user's protection states the intended capitalization, so it wins over the registry's casing.
3. A protected group that does not occur in the new title is dropped and listed in the issue.
4. If the original was double-braced, the whole new title is double-braced.
5. **Encoding.** If the original raw value contained LaTeX accent macros, or the file contains only ASCII, non-ASCII characters are encoded to LaTeX with pylatexenc `UnicodeToLatexEncoder(non_ascii_only=True)` with braces around every encoded character. Otherwise Unicode is written as is.

The same encoding rule applies to author names. DOIs and URLs are always written verbatim.

### 14.6 The corrected reference list (`report.reflist_exports`)

A run that read a plain-text reference list (section 7.3) also writes that list back, corrected.
The rules:

1. **The user's text is patched, never rewritten.** A change replaces only the characters of the
   changed field (the span the reader recorded), right to left, so everything else of the
   reference is kept byte for byte: author names, notes such as "Advance online publication" or
   "(Original work published 1950)", PMIDs, URLs, the user's DOI prefix (`doi:`, `DOI `,
   `https://doi.org/`) and the user's page-range dash. The list is never re-rendered in a style.
   A DOI the reference did not print is never added: it is reported with the record it came
   from, because a work can have several DOIs (a preprint, a reprint or a co-published version)
   and the one found may not be the version the user cited.
2. **Fields that may change**: year, volume, issue, pages and the DOI. Titles, author names and
   venues are reported in the problem list but not changed.
3. **Only confirmed values.** A change is applied only for a `VERIFIED_WITH_CORRECTIONS` reference
   (or the DOI case of rule 5) whose differences come from the best match, and only to a field
   read at HIGH whose reading carries no reason of `IDENTITY_UNRELIABLE_REASONS`; a year that
   differs by one (preprint, online-first and print years differ legitimately) is marked
   **review**. A value found only by a search, a DOI included (`reflist.search_doi@1`, 0.2.2),
   and every difference of a reference whose DOI was read with LOW confidence are reported only. When the match looks
   like another version of the work (its venue differs, or its year differs while the pages are
   missing or differ), year, volume, issue and pages are reported only.
4. **Review is visible and reversible.** Every changed reference is listed with the old and the new
   value and the evidence; a review change is marked as such and carries a checkbox on the run
   page, so the user can leave it out of the copied and the downloaded list.
5. **A DOI of another work is never replaced** (`reflist.doi_elsewhere@2`, 0.2.2). When the
   record of the printed DOI disagrees with the reference on title or authors
   (`ID_POINTS_ELSEWHERE`, or a candidate retrieved by that DOI with another title or no shared
   author name, whatever the verdict), the reference may cite the work its title names with a
   wrong DOI, or it may mix two works (a hybrid), and the text cannot tell which. The DOI of the
   work that matches the title and authors is reported with its evidence, and the note says to
   compare by hand; the reference is kept as given. (0.2.0 wrote a replacement marked review
   when the match was HIGH; on the held-out corpus-v3 that replaced the DOI of a hybrid.)
5a. **A partly read reference is never changed** (design decision, 0.2.0). A reference of tier
   `identifier_only` ("partly read": its DOI was read reliably, its title, authors or year were
   not) is looked up by its DOI, but none of its differences is written into the corrected list:
   each is reported with the note "Only the DOI of this reference was read reliably, so nothing
   found through it is written into the corrected list. Compare with the registry record by
   hand." Its label says "partly read: looked up by its DOI", and the list summary counts it as
   partly read.
6. **Nothing is removed.** A likely fabricated, unreadable or unverified reference stays in the
   corrected list exactly as given, with a note in the annotated list and on the run page.
   Lines that were not read as references (a "References" heading, prose before the list) are
   not copied: the corrected list holds the references only.
7. **Idempotent.** Checking a corrected list again with the same registry answers applies no
   further change.
8. **The change must stay readable as one value** (review of the 0.2.0 paste scoring). A
   change is only reported, not applied, when: the registry value contains the value read
   (the reader's span covered only part of the printed value, as the `614` of a volume
   printed `613–614`); a volume or issue is a range or list on either side; the value read
   occurs again in the reference (a DOI printed in a `doi:` form and in a link, a year printed
   again as "Published 2017." or followed by a letter such as `2017a`); a DOI sits inside a
   publisher's link rather than after a resolver (`https://doi.org/`, `dx.doi.org`, `doi:`) or
   on its own; the title differs by a slip of one or two characters (A29), or the registry
   title follows another case convention than the reference's. Leading zeros of a volume,
   issue or page number are formatting, never a change. A new DOI is written in upper case
   when the user's was.
9. **Titles keep their joins.** When the registry title adds words to the user's (a subtitle),
   the registry's punctuation at the join is kept (`:`, `?`) and the user's final punctuation
   stays.
10. **The raw text is patched.** The spans the reader recorded on its normalized text are
    mapped back to the text as the user gave it, so line breaks, hanging indents and web-link
    labels of a changed reference stay; a change whose characters are not found in the raw
    text is reported only.

Output files (`GET /runs/{rid}/exports/reflist?file=`, the CLI output directory and the run
page): `references.corrected.txt` (the corrected list), `references.annotated.txt` (each
reference with its result and changes), `reference-list.json` and `reference-list.csv` (one row
per reference) and `references.bib` (the references as BibTeX, a changed or added value marked
with its source). The pasted text is stored as `pasted-references.txt` in canonical form (NFC,
LF line ends, exactly one final line end); the browser edition writes the same bytes.
`result_hash` identifies the exact input bytes and names, so the same list saved as
`refs.txt`, or with CRLF line ends, gives a different `result_hash` while the verdicts and the
corrected list are the same.

### 14.7 Safe fixes and added fields (`corrections.fill@1`)

"Accept all safe fixes" (web corrections page, `citeproof fix --accept-safe`,
`POST /runs/{rid}/corrections/accept-safe`) approves in one action every correction marked
`safe`. The planner marks a correction `safe` only when nothing about the entry or the value
calls for a person's judgement; when in doubt a correction is not safe and stays in the review
queue. Two kinds of correction can be safe:

- **a fix** (`kind: fix`): an `autofix` correction (section 14.3, whose form gates every value
  has passed) of an entry that passes the record gates below, that changes values only and
  takes every value from registry evidence (no removal, no rule or duplicate-consolidation
  value, identity fields only from the identifier lookup). An addition is safe only as a fill:
  a field added from an aggregator alone (OpenAlex, Semantic Scholar) is never safe. An
  `autofix` correction that is not safe gets `; safe:<gate>` in its `reason`, naming why
  (a record gate, `source` for an addition that is not a fill, `value_source`);
- **an added field** (`kind: fill`): one diff that adds a field the entry lacks, from the
  registry record of the confirmed match, passing every fill gate below. Fills keep the mode
  their rule gives them (mostly `suggest`): a value is written only with the user's consent.

A single ADD from a registry of record (`crossref`, `datacite`, `dblp`, `arxiv`, `pubmed`) on an
entry that passes the record gates is a fill whether or not it passes the other gates; one that
fails a gate keeps its mode and gets `; fill:<gate>` in its `reason`, naming the first failing
gate. On an entry that fails a record gate the same diff is a plain correction (`kind: fix`), so
a reference that is not verified never shows a value "added from" a registry.

| Gate | A fill is safe only when |
|---|---|
| `verdict` (record) | the verdict is `VERIFIED` or `VERIFIED_WITH_CORRECTIONS` |
| `retraction` (record) | no retraction, withdrawal or expression of concern is reported |
| `source_format` (record) | the record is a `.bib` or biblatex entry (a reference list or PDF reference has no entry to fill) |
| `extraction` (record) | the entry was read with high or exact confidence |
| `review` (record) | the entry is not a non-canonical member of a duplicate group and no key rename is pending |
| `absent` | the diff is an ADD and the entry has no value, even an empty one, under any name of the field (`journal`/`journaltitle`/`booktitle`, `number`/`issue`, `pages`/`eid`/`articleno`/`numpages`, `volume`, `doi`) |
| `inherited` | the entry has no `crossref`/`xdata` parent, or (for `pages` and `doi`) no parent in the chain has the field |
| `entry_type` | the type prints the field: `@article` journal, volume, number, pages, doi; `@inproceedings`/`@conference`/`@incollection`/`@inbook` booktitle, pages, doi; every other type doi only |
| `source` | the value's record is a registry of record in the cluster, never an aggregator; no venue from DBLP (its short names); never `publisher` (Crossref member names and DataCite's `arXiv` are not the imprint a reference prints) |
| `version` | the record has the entry's version class (preprint or published) and no record of the cluster is of the other class: a preprint's value never fills a published citation, and the reverse |
| `agreement` | every other retrieved record of the work that has the field agrees, aggregators included (normalized as in section 14.2) |
| `basis` | a `doi` comes from the record retrieved by the entry's own identifier (so a DOI found by search is never safe); other fields from that record, or from a search match confirmed by two independent lineages |
| `form` | for a published entry, the record is the kind of publication its type cites (`@article`: a journal article; `@inproceedings`, `@conference`, `@incollection`, `@inbook`: a proceedings paper or a chapter), so a conference paper takes no venue, pages or DOI from its journal version; pages: one range as in section 14.3 (written in full, strictly ascending, not from page 1, not from an early-access record); venue: no series-container or e-book platform flag, not a book series named as a booktitle (`Lecture Notes in ...`, `Communications in Computer and Information Science`, ...), not the container of a whole book; volume/number: a plain designation (section 14.3) from a journal-article record that is not early access; doi: the record's own DOI, from its registration agency, not a dataset, software or other versioned kind, and no `10.48550`/posted-content DOI for a published entry |
| `writable` | writing the value keeps the user's brace protection (section 14.5) |
| `unique` | no other correction proposes a different value for the same field |

**Field names.** A fill writes `journal`, `booktitle`, `volume`, `number`, `pages` or `doi`,
escaped like every written value (section 14.5). In a file whose entries name the journal only
`journaltitle` (biblatex), a journal fill is written as `journaltitle`; `issue` and `eid` are
never written. No non-standard field is added.

**Marked for review.** Every written fill is listed in the diff header (`# added fields (from
the registry record; check them):`, one line per field with its registry and evidence id), in
`review-required.bib` (reason `fill:added`, with the value and its source) and on the web
corrections page ("Added from Crossref", with a Revert button). A fill waiting for a decision
has the reason `fill:pending`.

**Limits.** The record gates accept a retraction status `not_checked` (the retraction sources
were not reached, or are off in an offline or replayed run without their answers): the
reference list and the report show that status, and a fill's value does not depend on it. The
`agreement` gate compares the records that were retrieved: when the other registries were
unavailable or rate-limited, a cluster may hold the source record alone, and the gate then has
nothing to compare. The form gates exist for that case.

**The safe set** of a run is every safe correction not rejected under the decisions stored now.
Its digest is the SHA-256 of the canonical JSON `{"v": 1, "ids": [sorted ids]}`; the accepting
request carries the digest of the set it showed, and a different current digest (a safe
correction was rejected or its decision withdrawn in between, or the run is no longer the
project's latest; approving one keeps the digest) is refused with `409` and approves nothing.
The set is computed and its digest compared inside the write transaction that stores the
approvals, so a decision stored by another request cannot be overwritten. Accepting the same set again approves nothing new. Each approval is stored as
its own USER evidence record (`"via": "accept_safe"` and the set's digest). Exports with
`?decisions=current` (`bib-corrected`, `diff`, `bib-review`) apply the decisions stored now, so a
download includes accepted fixes without a new run. The headers of such an export keep the run's command and `snapshot_id`; its `result_hash` and `approvals_sha256` describe the result under those decisions (a replay of the run reproduces the run's own `result_hash`).

---

## 15. Retraction status protocol

Retraction status is orthogonal to the verdict. It never changes a verdict, it is stored in `VerificationResult.retraction` (`RetractionReport`), and it is surfaced through the `status` rules (`CP-STAT-001`…`CP-STAT-008`; RULE_SPECIFICATION.md §15).

### 15.1 Subject

The **subject** is the set of DOIs and PMIDs of the best candidate's work cluster, when the best candidate is a MATCH or a POSSIBLE retrieved by the entry's own identifier. For `ID_POINTS_ELSEWHERE` it is the suggested target, if any. Otherwise the status is `not_checked`. Retraction status is never computed for a record the entry does not cite.

### 15.2 Sources (1.0)

| Source | What is read | Evidence |
|---|---|---|
| Crossref | `updated-by[]` on the subject's Crossref record (from the identifier lookup or the search `select`), with `type`, notice `DOI`, `source` (`publisher` or `retraction-watch`), `record-id`, `updated` date | HTTP evidence, JSON paths |
| Retraction Watch | the user-fetched local CSV, indexed on `OriginalPaperDOI` and `OriginalPaperPubMedID`: `RetractionNature`, `RetractionDOI`, `RetractionDate`, `Record ID` | DATASET evidence with the dataset version |
| OpenAlex | `is_retracted`, `is_pulled`, `pull_notice_works[]` (`link_type`), from the singleton or from a search hit (searches always use `include_pulled=true`) | HTTP evidence |
| PubMed / Europe PMC | NLM publication types as flags (`pubtype:retracted_publication`, `pubtype:retraction_notice`, `pubtype:expression_of_concern`, `pubtype:published_erratum`, `pubtype:corrected_and_republished_article`) and forward comment/correction links ("Retraction in", "Expression of concern in", "Erratum in", ...) as `updates` with source `pubmed` or `europepmc` and the notice PMID as `record_id` | HTTP evidence |

### 15.3 Algorithm (`retraction.status@1`)

1. **Collect** `UpdateNotice`s for the subject from every source. Map types:
   - Crossref `type` verbatim to `UpdateType`: `retraction`, `partial_retraction`, `withdrawal`, `removal`, `expression_of_concern`, `correction`, `erratum`, `reinstatement`, `new_version`, else `other`
   - Retraction Watch `RetractionNature`: Retraction → `retraction`, Correction → `correction`, Expression of concern → `expression_of_concern`, Reinstatement → `reinstatement`
   - OpenAlex `pull_notice_works[].link_type`: `retraction`, `withdrawal`, `removal`
2. **De-duplicate** by `(type, notice_doi or record_id, source)` and sort by `update_sort_key`.
3. **Direction check.** Crossref `update-to` on the subject is ignored unless the subject itself is a notice (kind `notice`). The retracted Surgisphere article carries `update-to` entries that point at its own notices (docs/research/02 section 5.2). When the subject is a notice, the entry cites the notice instead of the paper; this is visible as `work_kind = notice`.
4. **Rank.** `retraction` 6 > `removal` 5 > `withdrawal` 4 > `partial_retraction` 3 > `expression_of_concern` 2 > `correction` = `erratum` 1. `new_version` and `other` are kept as notices but do not set a status.
5. **Reinstatement.** If a `reinstatement` notice is dated later than every notice of rank ≥ 3, the status is `reinstated`. If the dates cannot be compared (missing), the status is `ambiguous`.
6. **Status** is the class of the highest-ranked notice: `retracted`, `removed`, `withdrawn`, `partially_retracted`, `expression_of_concern`, `corrected`.
7. **Label disagreement.** When two sources give different types for the same notice DOI (Retraction Watch "correction" versus PubMed "Retraction in" for Wakefield's 2004 notice, docs/research/07 section A.4), the higher rank is used and `ambiguity` records `label_disagreement:<notice doi>`.
8. **Flags without notices.**
   - OpenAlex `is_retracted = true` with no notice from any source → `retracted`, with a notice of source `openalex`.
   - `is_pulled = true`, `is_retracted = false` and no notice → `ambiguous` (`pulled_without_notice`).
   - A registry title stamp only (`title_stamp:*`, section 8.1), with no notice and no flag → `ambiguous` (`title_stamp_only`).
9. **Nothing found.** If at least one source answered and none reported anything → `none_found`, with `sources_checked` and `sources_unavailable` listed. If no source answered → `not_checked`.

The protocol never asserts "not retracted". `none_found` means "none found in these sources as of this snapshot". Responses that feed retraction status are cached for `cache.retraction_ttl_days` (1 day) online, and the Retraction Watch dataset version is recorded in `SnapshotManifest.datasets`.

---

## 16. Evidence requirements per decision

Every decision must be reconstructible from the evidence store alone (ARCHITECTURE.md section 8). The table lists the minimum.

| Decision | Required evidence (all must be present in the result) |
|---|---|
| Any candidate | `ProviderRecord.evidence` (exchange id + JSON paths used); the `OutboundQuery` that produced it; `MatchResult` with every comparison (comparator id, both values, score, level, weight), every constraint outcome and the decision trace |
| Coverage row | evidence of every request counted in `requests`, including recorded transport failures; none only for `disabled`, `unsupported`, `privacy_blocked` |
| `doi.not_registered` | doi_ra evidence for **every** reading (`readings_checked`), each with `not_found_rule = doi_ra.does_not_exist@1` |
| `id.not_registered` | the owning registry's NOT_FOUND evidence with its `not_found_rule`, for every reading (arXiv: DataCite 404 and arXiv `totalResults = 0`) |
| `id.resolves_to_other_work` | the identifier lookup evidence and the `MatchResult` showing the failed constraints |
| `search.no_candidate` | the search evidence of every reachable provider; the candidate list with all weights below `lower` |
| `hybrid.*` | the evidence of both candidates (H1) or of the exact-title candidate (H2); the trace with `Sx`/`Sy` or the author lists |
| `VERIFIED` | `best_match` (MATCH) with its evidence; for an id match also the doi_ra evidence of the routing |
| `VERIFIED_WITH_CORRECTIONS` | as `VERIFIED`, plus a `FieldDiff` per difference, each with evidence from the adopted set and `agreeing_lineages` |
| `METADATA_MISMATCH` | `best_match` with evidence; the identity-relevant differences as `FieldDiff`s (SUGGEST) |
| `ID_POINTS_ELSEWHERE` | the identifier record and its signal; the search evidence; the suggested target, if any |
| `IDENTIFIER_CONFLICT` | both identifier records and the record-versus-record constraint outcomes |
| `HYBRID_SUSPECTED` | the hybrid signal and its evidence |
| `AMBIGUOUS` | the best and every competitor within the margin, with their weights and clusters |
| `UNRESOLVED` | the coverage rows showing which provider or identifier lookup was unavailable and why |
| `UNVERIFIED` | the coverage rows and the candidates considered |
| `LIKELY_FABRICATED` | strong signals from ≥ 2 groups (≥ 1 not `search`), each with its evidence; ≥ 2 reachable relevant coverage rows; `relevance_table_version`; `thresholds` |
| `NOT_CHECKED` | the coverage rows (all unavailable), or none |
| Retraction status other than `not_checked` | an `UpdateNotice` with evidence per notice; `sources_checked` and `sources_unavailable` |
| Correction | `FieldDiff.evidence` (or `rule_id` for rule diffs), `basis`, `agreeing_lineages`; conflicting values listed |

Every report records the `config_hash`, the software versions (including the SHA-256 of `provider_relevance.yaml`), the `snapshot_id` and the `as_of_date`, so a verdict can be replayed offline from the snapshot alone (ARCHITECTURE.md section 10).

---

## 17. Configuration and default thresholds

### 17.1 Configurable values

Configuration keys are given as `section.key` of `citeproof.toml`. "Floor" means the configuration may only raise the value.

| Key | Default | Meaning | Cross-check |
|---|---|---|---|
| `matching.weights.identifier.same` | 19858 | entry identifier equals candidate's | `round(1000·log2(0.95/10⁻⁶))` |
| `matching.weights.title.{exact,near,similar,diff}` | 10814, 5129, 1000, −6626 | title levels | docs/research/11 §2.2 (m/u table) |
| `matching.weights.authors.{all_family,first_family,some_overlap,none}` | 9731, 2322, −1000, −6490 | author levels | docs/research/11 §2.2 |
| `matching.weights.year.{exact,pm1,diff}` | 4087, 263, −4824 | year levels | docs/research/11 §2.2 |
| `matching.weights.venue.{same,diff}` | 4907, −1293 | venue levels | docs/research/11 §2.2 |
| `matching.weights.pages.{same,diff}` | 12773, −1737 | pages levels | docs/research/11 §2.2 |
| `matching.upper` | 12000 | MATCH weight threshold (milli-bits) | docs/research/11 §2.2 |
| `matching.lower` | 4000 | POSSIBLE threshold; also the `search.no_candidate` cut | docs/research/11 §2.2 |
| `matching.ambiguity_margin` | 2000 | top-2 margin across different works | rebiber rule, docs/research/01 §7.4 |
| `matching.title_near` | 0.95 | `near` level | docs/research/11 prototype (ratio ≥ 95) |
| `matching.title_similar` | 0.85 | `similar` level; `id.resolves_to_other_work` | docs/research/11 prototype (ratio ≥ 85) |
| `matching.title_floor` | 0.75 | `title.floor@1` | marple support 0.75 (docs/research/01 §4.4); rejects GPT-2/3 (0.727) |
| `matching.author_overlap_min` | 0.6 | `authors.overlap@1` ratio | RefChecker, HaRC, HalRef 0.6 (docs/research/01 §7.1) |
| `matching.author_overlap_min_authors` | 3 | list length from which the ratio applies | RefChecker (≥ 3 authors) |
| `matching.year_tolerance` | 1 | `year.tolerance@1` | docs/research/01 §7.1, docs/research/11 §2.4 |
| `matching.sbmv_accept` | 0.34 | SBMV similarity floor | marple accept 0.34 |
| `matching.sbmv_support_journal` | 4 | SBMV support, journal articles | marple |
| `matching.sbmv_support_other` | 3 | SBMV support, other kinds | marple |
| `verdict.policy_version` | `1.0.0` | recorded in every result | – |
| `verdict.min_reachable_providers_for_fabrication` | 2 (floor 2) | condition (c) of section 7.2 | `MIN_REACHABLE_PROVIDERS` |
| `verdict.min_strong_signal_groups` | 2 (floor 2) | condition (e) of section 7.2 | `MIN_STRONG_SIGNAL_GROUPS` |
| `verdict.allow_likely_fabricated` | true | condition (f) | – |
| `privacy.allowed_identifier_types` | all public identifier types | identifier types that may be sent | design decision, ADR-019 (confirmed 2026-12-11) |
| `privacy.allow_search` | true | searches at all | – |
| `privacy.min_title_confidence` | `high` | titles sent in searches | ARCHITECTURE.md §14 |
| `privacy.blocked_title_reasons` | `field_boundary_ambiguous`, `column_order_uncertain` | titles never sent | ARCHITECTURE.md §14 |
| `providers.<p>.enabled` | true | per provider | – |
| `providers.<p>.timeout_s` | 20 | per request | docs/research/02 §9 |
| `providers.<p>.search_rows` | crossref 10, openalex 10, datacite 10, dblp 10 | candidates per search | docs/research/02 §3.4 (rows 5–10) |
| `providers.<p>.max_pages` | 1 | result pages per search | – |
| `providers.<p>.max_requests_per_run` | unlimited | deterministic run budget | ARCHITECTURE.md §9 |
| `providers.<p>.max_retries` | capability default (3) | retries of 429/5xx/timeouts | – |
| `cache.ttl_days` | 7 | metadata TTL (online) | docs/research/00 §2 |
| `cache.retraction_ttl_days` | 1 | retraction-feeding responses | docs/research/00 §2, docs/research/03 §3 |
| `cache.negative_ttl_days` | 1 | NOT_FOUND answers | – |
| `input.reflist_style` | `detect` | read a plain-text list in this style (`apa`, `mla`, `harvard`, `chicago`, `ieee`, `vancouver`); CLI `--read-as`, REST `reflist_style` | – |
| `input.max_reflist_references` | 500 (at most 5000) | most references in one list; a longer list is refused before any lookup | – |
| `input.max_reflist_chars` | 200000 (at most 1000000) | most characters in one list | – |

The two list limits are taken from the server's own configuration in the web interface and the
REST API; a project's `citeproof.toml` cannot raise them there. On the command line the project
file and `--set` apply as for every other key.

### 17.2 Fixed policy constants

These are part of the policy version. Changing them requires a new `policy_version`. They are not configurable because each one guards against false accusations or keeps outbound data minimal.

| Constant | Value | Purpose |
|---|---|---|
| `MAX_IDENTIFIER_READINGS` | 4 | readings checked per identifier; beyond it the basis is MEDIUM |
| `HYBRID_MIN_TITLE_TOKENS` | 5 | non-stopword tokens needed for H2 |
| `HYBRID_MIN_AUTHORS` | 2 | persons the entry must list for H2 |
| `PAGE_RANGE_MAX` | 500 | `internal.page_range_implausible` |
| `SEARCH_MAX_SURNAMES` | 3 | surnames sent in a search |
| SBMV first-author support | 0.7 | marple |
| SBMV year half credit | 0.5 | marple |
| `R_eff` minimum | 2 | SBMV required support never below 2 |
| relation lookups | 1 per entry | section 9.3 |
| `STAMP_RE`, `NOTICE_RE`, `PREPRINT_VENUE_RE` | section 8 | stamp, notice and preprint grammars |
| `_TITLE_MARKUP_RE` (`signal.title_markup@1`) | section 2.2 | math or markup residue that keeps `search.no_candidate` below strong |

---

## 18. Worked examples

The provider responses quoted below are the live observations recorded in the research notes (tagged [VERIFIED-LIVE] there). Where an example needs a value the notes do not give, it says so and the example is labelled *illustrative*. Weights use the defaults of section 17.

### 18.1 NeurIPS 2017 and the 2025 Crossref re-deposits

Entry (`.bib`, no DOI):

```bibtex
@inproceedings{vaswani2017attention,
  title     = {Attention is All you Need},
  author    = {Vaswani, Ashish and Shazeer, Noam and Parmar, Niki and Uszkoreit, Jakob
               and Jones, Llion and Gomez, Aidan N. and Kaiser, {\L}ukasz and Polosukhin, Illia},
  booktitle = {Advances in Neural Information Processing Systems},
  volume    = {30}, pages = {5998--6008}, year = {2017}}
```

Work kind `proceedings_article` (version class `published`). No identifier, so phase II runs in the order crossref → openalex → dblp. Crossref receives `query.bibliographic=Attention is All you Need Vaswani Shazeer Parmar 2017`.

**Crossref** answers with three `posted-content` records, all titled "Attention Is All You Need", all dated 2025, under the prefix 10.65215 (`10.65215/pc26a033`, `/ysbyhc05`, `/2q58a426`; docs/research/01 section 6.1, docs/research/02 section 3.5). For each of them (assuming the deposit lists all eight authors):

| Comparison | Level | Weight |
|---|---|---|
| title | exact | 10814 |
| authors | all_family | 9731 |
| year (2017 vs {2025}) | diff | −4824 |
| venue, pages, identifier | missing | 0 |
| **total** | | **15721** |

The weight alone is above `upper`, which is exactly the trap of a title-and-authors matcher: it would "correct" the year to 2025 and attach a wrong DOI. The constraints stop it:

- `year.tolerance@1` is `false` (distance 8 > 1, a break constraint for proceedings articles)
- `version.class@1` is `false` (posted-content preprint vs a published entry)
- SBMV: similarity 2/7 = 0.286 < 0.34; support 2 < `R_eff` 3

All three are NON_MATCH. They are three different clusters, but no MATCH exists, so there is no ambiguity. Their weight (≥ `lower`) still blocks `search.no_candidate`.

**OpenAlex** (`filter=title.search:Attention is All you Need&include_pulled=true`) returns W2626778328: publication year 2017, a NeurIPS location and an arXiv location, DOI `10.48550/arxiv.1706.03762` (docs/research/11 section 3.5; docs/research/03 section 1.6):

| Comparison | Level | Weight |
|---|---|---|
| title | exact | 10814 |
| authors | all_family | 9731 |
| year | exact | 4087 |
| venue ("advances in neural information processing systems" and "neural information processing systems": one row of the packaged alias list; the word subset alone is no longer enough) | same | 4907 |
| pages (OpenAlex `biblio` assumed empty, *illustrative*) | missing | 0 |
| **total** | | **29539** |

All constraints are `true`. SBMV similarity is 4/7 = 0.571, and support is 4 (title, first author, year, container), with `R_eff` = 3. Decision: MATCH. Cluster `arxiv:1706.03762` (the arXiv id and its 10.48550 DOI are one identifier). The early-stop rule holds (MATCH, container in the support, no competitor), so DBLP is not consulted.

**Verdict.** The best candidate is the OpenAlex MATCH, and the title differs only in capitalization (not a difference): `VERIFIED`. The OpenAlex DOI belongs to the arXiv location, so it is **not** proposed for this proceedings entry (section 14.3). Coverage: crossref `found`, openalex `found`.

**Variants:**

- **OpenAlex budget exhausted.** OpenAlex is `unavailable(budget_exhausted)`. DBLP then returns `conf/nips/VaswaniSPUJGKP17` (venue NIPS, pages 5998-6008, year 2017; the trailing period of "Attention is All you Need." is removed by normalization) and the CoRR record `journals/corr/VaswaniSPUJGKP17` (docs/research/04 section 1.5). The NIPS record: title 10814 + authors 9731 + year 4087 + pages 12773 + venue (with "NIPS" in the packaged alias list) 4907 = 42312. MATCH. The CoRR record is version-related (the preprint predicate holds) and capped at POSSIBLE by `version.class@1`, so it is not a competitor. Verdict: `VERIFIED`.
- **OpenAlex and DBLP both unavailable.** Only the NON_MATCH re-deposits remain, and only one relevant registry (Crossref) is reachable. Row 9: `UNRESOLVED`. This is never `LIKELY_FABRICATED` and never a "correction" to 2025.

### 18.2 An arXiv DOI that Crossref does not know

Entry:

```bibtex
@misc{vaswani2017arxiv,
  title = {Attention Is All You Need}, author = {Vaswani, Ashish and ...},
  year = {2017}, eprint = {1706.03762}, archivePrefix = {arXiv},
  doi = {10.48550/arXiv.1706.03762}}
```

DOI normalization gives `10.48550/arxiv.1706.03762` (lower-cased). It is also the arXiv id `1706.03762`. Work kind `preprint` (rule 2). Phase I:

1. doi.org/ra answers `[{"DOI":"10.48550/arXiv.1706.03762","RA":"DataCite"}]` (docs/research/02 section 6).
2. Routing sends `datacite /dois/10.48550/arxiv.1706.03762` → 200 (`resourceTypeGeneral: Preprint`, `publicationYear: 2017`, version 7, docs/research/04 section 2.5), and an OpenAlex singleton.

A tool that asks Crossref `/works/10.48550/arXiv.1706.03762` gets a 404, and a naive implementation would report a non-existent DOI. CiteProof never sends that request (section 9.1). Even if a Crossref 404 were recorded, rule `crossref.404_text_plain@1` makes it a NOT_FOUND for Crossref only, which is a routing fact. `doi.not_registered` requires doi_ra evidence, and doi.org/ra said the DOI exists.

DataCite candidate: identifier same 19858 + title exact 10814 + authors all_family 9731 + year exact 4087 = 44490. Corroboration holds (title and authors), so the decision is MATCH, a validated identifier match. The search phase is skipped. Verdict: `VERIFIED`. The arXiv id is the same identifier as the DOI, so no separate arXiv lookup is needed (and under the default privacy policy none would be sent). Coverage: doi_ra `found`, datacite `found`, openalex `found`; no Crossref row.

### 18.3 Wakefield 1998: verified and retracted

Entry:

```bibtex
@article{wakefield1998,
  author  = {Wakefield, A. J. and Murch, S. H. and Anthony, A. and ...},
  title   = {Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and pervasive
             developmental disorder in children},
  journal = {The Lancet}, volume = {351}, number = {9103}, pages = {637--641}, year = {1998},
  doi     = {10.1016/S0140-6736(97)11096-0}}
```

DOI normalization: `10.1016/s0140-6736(97)11096-0`. The trailing `)` is balanced and is kept. doi.org/ra → Crossref. `crossref /works/{doi}` returns the title `"RETRACTED: Ileal-lymphoid-nodular hyperplasia, …"` (docs/research/02 section 5.2). The stamp is removed by `STAMP_RE` and recorded as `title_stamp:retracted`, so the title level is `exact`. With identifier, title, authors, year, venue and pages all agreeing, the weight is 19858 + 10814 + 9731 + 4087 + 4907 + 12773 = 62170. MATCH, validated identifier match. Verdict: `VERIFIED`. The stamp is never adopted into the title (section 14.4).

Retraction (section 15). The subject is `10.1016/s0140-6736(97)11096-0` (PMID 9500320 if known).

- Crossref `updated-by` [VERIFIED-LIVE]: `correction`, notice `10.1016/s0140-6736(04)15715-2`, source `retraction-watch`, record 17269, 2004-03-06; `retraction`, notice `10.1016/s0140-6736(10)60175-4`, source `retraction-watch`, record 4036, 2010-02-06.
- OpenAlex singleton: `is_retracted: true`, `is_pulled: true`, `pull_notice_works` with `link_type: retraction` (docs/research/03 section 1.5).
- Retraction Watch CSV (if fetched): records 4036 (Retraction) and 17269 (Correction).

The highest rank is `retraction`: status `retracted`, with both notices and `sources_checked = [crossref, openalex, retraction_watch]`. `CP-STAT-001` (error) fires while the verdict stays `VERIFIED`: the reference is genuine, and it cites a retracted paper. When PubMed is added, its "Retraction in" label for the 2004 notice disagrees with Retraction Watch's "correction". The status stays `retracted` and `ambiguity` records `label_disagreement:10.1016/s0140-6736(04)15715-2`.

**Without the DOI**, the search phase runs. An OpenAlex title search without `include_pulled=true` would have returned the retraction notice "Retraction—Ileal-lymphoid-…" and other records, but not the article itself (docs/research/03 section 1.5). CiteProof always sends `include_pulled=true`. The notice, if returned, is of kind `notice`, and `kind.compatible@1` (notice vs journal article) makes it NON_MATCH, so the paper is never confused with its notice.

### 18.4 A fabricated reference, with and without a DOI

Entry (the live test of docs/research/01 section 6.2):

```bibtex
@article{smith2022neural,
  author = {Smith, J. and Lee, K.},
  title = {Neural reference verification with contrastive graph priors},
  journal = {Journal of Machine Learning Research}, volume = {23}, pages = {1--34}, year = {2022}}
```

**Without a DOI.** Crossref answers with relevance-ranked noise. The `component` record `10.1021/acs.jcim.6c01926.s001` (with `issued [[null]]`, so its year is missing) is `fragment_or_container`. `10.1038/s42256-022-00447-x` ("Molecular contrastive learning of representations via graph neural networks", 2022) has a title score of 0.463 (`diff`, below the floor), no author overlap (`none`), year `exact`, venue `diff`: 4087 − 6626 − 6490 − 1293 = −10322 before pages. The third hit is similar. OpenAlex answers `count: 0` (`not_found`, docs/research/03 section 1.4). No candidate reaches `lower`, so `search.no_candidate` is emitted. That is one strong group, `search` only. Verdict: `UNVERIFIED` (row 11, `CP-INT-006`, info), never `LIKELY_FABRICATED`.

**With `doi = {10.9999/doesnotexist.xyz}`.** doi.org/ra answers `"status":"DOI does not exist"` (docs/research/02 section 6), which emits `doi.not_registered` (group `doi_ra`, readings `[10.9999/doesnotexist.xyz]`). No registry lookup is routed. The searches run as above, so `search.no_candidate` is emitted too. Crossref and OpenAlex are both reachable and relevant for `journal_article`. Two strong groups, one not `search`, no MATCH/POSSIBLE/ABSTAIN: `LIKELY_FABRICATED` (row 10, `CP-INT-001`).

**Same, but OpenAlex timed out.** One reachable relevant registry: `UNRESOLVED` (row 9).

**Same, but the DOI came from a PDF line break** (`10.9999/does-` / `notexist.xyz`, *illustrative*), with `dehyphenation_ambiguous`. Both readings `10.9999/does-notexist.xyz` and `10.9999/doesnotexist.xyz` are sent to doi.org/ra. `doi.not_registered` is emitted only if both are absent. If either exists, it is routed and validated like any DOI.

### 18.5 Faster R-CNN: version years, extension and ambiguity

DBLP lists three records with identical titles and author lists (docs/research/11 section 3.4): `conf/nips/RenHGS15` (NIPS 2015, no DOI), `journals/corr/RenHG015` (CoRR 2015, `10.48550/ARXIV.1506.01497`) and `journals/pami/RenHG017` (TPAMI 2017, `10.1109/TPAMI.2016.2577031`).

**Full journal entry** (`@article`, TPAMI, volume 39, number 6, pages 1137–1149, year 2017; the volume, issue and pages are *illustrative* here). Crossref returns the TPAMI record with the year set {2016 (online), 2017 (print)}. The year distance is 0 (an entry year of 2016 would also be 0). Title + authors + year + venue + pages = 10814 + 9731 + 4087 + 4907 + 12773 = 42312: MATCH, and the search stops. The entry has no DOI, so `doi` ADD `10.1109/tpami.2016.2577031` is proposed with basis `search_match`, as `SUGGEST`. Verdict: `VERIFIED_WITH_CORRECTIONS`.

**Title-and-authors-only entry** (`@article`, no venue, year or pages). Every record scores 10814 + 9731 = 20545.

- The CoRR record is a preprint, so `version.class@1` caps it at POSSIBLE.
- TPAMI and NIPS are both MATCH. The early-stop rule does not apply, because the SBMV support has no version-specific feature. The two are different clusters and not version-related: a conference paper and its journal extension are different publications.
- The margin is 0 < 2000, so the verdict is `AMBIGUOUS` (row 5) and no correction is proposed.
- Adding `journal = {IEEE Transactions on Pattern Analysis and Machine Intelligence}` moves the margin to 4907 − (−1293) = 6200 and resolves it.

### 18.6 A hybrid reference (*illustrative*)

The title comes from He et al. (CVPR 2016, `10.1109/cvpr.2016.90`), and the authors and venue from Krizhevsky et al. (NIPS 2012):

```bibtex
@inproceedings{hybrid,
  title = {Deep Residual Learning for Image Recognition},
  author = {Krizhevsky, Alex and Sutskever, Ilya and Hinton, Geoffrey E.},
  booktitle = {Advances in Neural Information Processing Systems}, year = {2012}}
```

- Candidate `X` (ResNet, CVPR 2016): `T` agrees (exact); `A` disagrees (`none`); `V` disagrees (year diff, venue diff).
- Candidate `Y` (the 2012 NIPS paper, "ImageNet classification with deep convolutional neural networks"): `T` disagrees (`diff`, below the floor); `A` agrees (`all_family`); `V` agrees (year exact, venue same).

`Sx = {T}` (partial weight 10814 ≥ 4000) and `Sy = {A, V}` (9731 + 4087 + 4907 = 18725 ≥ 4000). `Y` has 12099 in total but fails `title.floor@1`, and `X` fails `year.tolerance@1`, so neither is a MATCH. H1 holds. H2 also holds against `X`: the title has 5 non-stopword tokens and no author family overlaps. Verdict: `HYBRID_SUSPECTED` (`CP-INT-004`), with both works as evidence and no corrections.

### 18.7 Two identifiers that disagree (*illustrative*)

An entry with `doi = {10.1109/CVPR.2016.90}` and `eprint = {1603.05027}` (arXiv, with `arxiv` allowed by privacy). The DOI resolves to "Deep residual learning for image recognition". The arXiv id resolves through DataCite to "Identity mappings in deep residual networks". The two records are different clusters and not version-related, and their title score is 0.414 < 0.75 (docs/research/11 section 1.3), so they cannot-link. Row 2: `IDENTIFIER_CONFLICT` (`CP-INT-003`), whatever the rest of the entry says.

---

## 19. Relation to the code contracts

This revision of the protocol made these changes to the contracts. Each one is covered by a test in `tests/test_review_contracts.py`.

1. **`MatchingConfig`** (`config/models.py`) gained the constraint and validation thresholds this protocol specifies: `title_floor`, `author_overlap_min`, `author_overlap_min_authors`, `year_tolerance`, `sbmv_accept`, `sbmv_support_journal`, `sbmv_support_other`. It also gained the weight row `identifier.same = 19858`, and a validator for `title_floor ≤ title_similar ≤ title_near`. The specification requires configurable hard constraints, and these values were previously unrepresented.
2. **`VerificationResult`** (`model/verdict.py`) now rejects `LIKELY_FABRICATED` when any candidate is `abstain`, not only `match` or `possible`. An abstaining candidate (a hard constraint was `unknown`) may be the cited work, so an accusation must be impossible while it exists (section 13, A2).
3. Docstrings in `model/verdict.py`, `model/enums.py` and `core/verdict/signals.py` now point at section 2 (the signal catalogue), where they previously said section 3.

Open points carried over from ARCHITECTURE.md:

- the per-provider `not_found_rule` fixtures (open issue 8)
- the calibration of the relevance table and of the thresholds in section 17 against the EVALUATION.md benchmark (open issue 6). Thresholds are tuned on a separate validation split, never on the test split (docs/research/01 section 7.5).
