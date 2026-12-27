# CiteProof rule specification

Status: normative, version 1.1.0 (2026-12-11). This document goes with ARCHITECTURE.md section 22 and VERIFICATION_PROTOCOL.md. The code is the executable form of the contracts, and the code wins where the two disagree:

| Contract | Module |
|---|---|
| Rule schema, condition AST, category maps, correction kinds | `src/citeproof/model/rules.py` |
| Evaluation context, legal paths, value kinds, `CheckInput`, `CheckOutcome`, `SubFinding` | `src/citeproof/model/rules_context.py` |
| `CheckSpec`, `CheckRegistry` | `src/citeproof/core/rules/registry.py` |
| Fingerprints, logical keys | `src/citeproof/core/rules/fingerprints.py` |
| `Issue`, `Fingerprints`, `Suppression`, `SuppressionRecord`, `BaselineEntry` | `src/citeproof/model/issue.py` |
| `Correction`, `FieldDiff`, identity fields, source lineages | `src/citeproof/model/correction.py` |
| `RuleApplicability` | `src/citeproof/model/metrics.py` |
| Built-in rule packs (one file per category) | `src/citeproof/data/rules/<category-slug>.yaml` |
| Consistency of this document with the packs | `tests/test_builtin_rules.py` |

The loader (`core/rules/loader.py`), the context builder (`core/rules/context.py`), the evaluator, the engine and every check function are written against this document. Tables fenced by `<!-- name:begin -->` / `<!-- name:end -->` comments are machine-read by `tests/test_builtin_rules.py`; keep their column layout.

Contents:

1. Concepts
2. Rule files and the YAML rule schema
3. Condition language (grammar and tri-state semantics)
4. Evaluation context
5. Named-check registry
6. Correction policies
7. Required evidence
8. Severity levels, overrides and CI thresholds
9. Categories and the rule id scheme
10. Fingerprints
11. Suppressions
12. Baselines, regression detection and dry-run
13. Versioning and deprecation
14. Required fields by entry type (CP-SYN-004)
15. Rule catalogue
16. Traceability to SPEC.md
17. Changes from the 1.0.0 draft of this document

---

## 1. Concepts

- A **rule** is a declarative YAML object (section 2). It never contains code. Logic that a declarative condition cannot express lives in a **named check**: a pure, versioned, registered Python function (section 5).
- Every rule has a **scope**, which fixes its **subject** and the context roots it may read:

  | Scope | Subject (one evaluation per) | Roots |
  |---|---|---|
  | `entry` | `BibRecord` (a `.bib` entry, `.bbl` item, `thebibliography` item or PDF reference) | `entry`, `evidence`, `ctx` |
  | `citation` | `CitationOccurrence` (one `\cite`-family command, `.aux` citation, hyperref link or PDF citation) | `citation`, `ctx`, `document` |
  | `group` | `DuplicateGroup` (confirmed or probable cluster) | `group`, `ctx` |
  | `document` | the run (once) | `document`, `ctx` |

- Evaluating a rule on a subject yields exactly one **outcome**: *not applicable*, *not evaluable*, *passed*, *finding* or *unknown* (section 3.6). A finding produces one or more **issues** (`model.issue.Issue`): stable rule id, severity, category, affected reference, original value, expected value where available, evidence references, correction policy, optional `Correction`, fingerprints, trace.
- All fact-producing stages run before the single rule pass (ARCHITECTURE.md section 4, ADR-024). Rules never call providers, never read files and never see the clock.
- Everything is deterministic: rules are applied in id order; subjects in their canonical order; issues are sorted once with `issue_sort_key`.

---

## 2. Rule files and the YAML rule schema

### 2.1 Files and packs

- A rule file is YAML 1.2, loaded by ruamel.yaml in round-trip mode (`typ="rt"`) with duplicate keys rejected; no Python objects are constructed. The top level is a mapping with the single key `rules`, whose value is a list of rule objects (`model.rules.RuleFileAdapter` validates that list).
- Built-in rules ship as package data in `src/citeproof/data/rules/`, **one file per category**, named after the category slug (section 9): `bibtex-syntax.yaml`, `reference-integrity.yaml`, `metadata-accuracy.yaml`, `duplicates.yaml`, `citation-consistency.yaml`, `style-compliance.yaml`, `publication-status.yaml`, `manuscript-coverage.yaml`, `extraction-uncertainty.yaml`, `engine-diagnostics.yaml`. Within a file, rules are ordered by id.
- Additional packs come from `rules.paths` in the configuration or from the `citeproof.rulepacks` entry point group (ARCHITECTURE.md section 17). Their ids must use their own prefix; `CP-` is reserved.
- The SHA-256 of the canonical JSON of every loaded rule (sorted by id) is the `rules_hash` recorded in every report. Strings that YAML would read as numbers, booleans or null (`"1.0.0"`, `"@type"`) must be quoted.

### 2.2 Fields

`model.rules.Rule` is the schema. Unknown keys are rejected (`extra="forbid"`).

| Field | Type / constraint | Required | Meaning |
|---|---|---|---|
| `id` | `^[A-Z][A-Z0-9]{1,9}-[A-Z]{2,8}-[0-9]{3}$` | yes | Stable rule id (section 9). For `CP-` ids the area must match the category (`CATEGORY_AREA`); the model rejects a mismatch. |
| `name` | kebab-case `^[a-z0-9]+(-[a-z0-9]+)*$` | yes | Short stable name; SARIF `reportingDescriptor.name`. Unique across loaded packs. |
| `description` | non-empty text | yes | What the rule detects and why it matters; SARIF `fullDescription`. The first sentence is the short description. |
| `category` | `RuleCategory` value (section 9) | yes | Category; drives the id area, the file, the SARIF tag and the UI grouping. |
| `severity` | `off`, `info`, `warning`, `error` | yes | Default severity (section 8). Projects override it with `rules.severity_overrides`. |
| `scope` | `entry`, `citation`, `group`, `document` | no, default `entry` | Subject and legal roots (section 1). |
| `field` | field name, `@type`, or null | no | The field the issue is attached to. Fingerprint component; also the source of `${original}`. A check's `SubFinding.field` overrides it per sub-finding. |
| `message` | `string.Template` text | yes | Issue message (section 2.3). |
| `preconditions` | condition | no | Applicability. Anything but `true` makes the subject *not applicable*. Absent means always applicable. |
| `conditions` | condition | yes | Violation test. `true` makes a *finding*. |
| `required_evidence` | list of `{source, fields, min_sources}` | no, default `[]` | Evidence that must be present for the rule to be *evaluable* (section 7). |
| `correction_policy` | `{mode, field, from_ref, requires_agreement, basis}` | no, default `{mode: none}` | Correction policy (section 6). |
| `applicable_formats` | non-empty list of `bibtex`, `biblatex`, `bbl`, `latex`, `pdf`, `text` | yes | Input formats the subject must come from (section 3.6, step 2). |
| `applicable_styles` | list of style names, or `"*"` | no, default `["*"]` | Style names (`IEEEtran`, `csl:apa`) the rule applies to; `*` means all. Style *classes* (numeric, author-year) are tested in `preconditions` through `ctx.*`, so that custom styles are covered. |
| `version` | semver string | yes | Rule version (section 13). |
| `deprecated` | `false`, `true` or `{message, deprecated_since, replaced_by, available_until}` | no, default `false` | Deprecation (section 13). |
| `tags` | at most 10 strings | no | Free tags; SARIF `properties.tags` (after the category slug). |
| `help_uri` | URI | no | SARIF `helpUri`. |
| `precision` | `very-high`, `high`, `medium`, `low` | no, default `high` | SARIF `properties.precision`: expected false-positive rate of a finding, independent of severity. |

### 2.3 Message templates

`message` is a Python `string.Template`. `$$` is a literal dollar. The loader rejects any `${name}` that is neither in the fixed set for the rule's scope nor declared in `CheckSpec.message_args` of a check the rule calls. At runtime a name whose value is null renders as `(unknown)`; values are inserted verbatim (no truncation) and the result is NFC-normalized. Messages never contain timestamps, absolute paths or wall-clock data.

<!-- message-names:begin -->
| Scope | Fixed names |
|---|---|
| entry | `key` `type` `field` `original` `expected` `provider` `verdict` `style` `backend` |
| citation | `keys` `labels` `page` `expected` `style` `backend` |
| group | `keys` `canonical` `count` `expected` `style` `backend` |
| document | `expected` `style` `backend` |
<!-- message-names:end -->

Meaning: `key` citation key or printed label; `type` entry type; `field` the issue's field; `original` that field's raw value as written; `expected` the issue's expected value (from the check's `expected`, else the value at `correction_policy.from_ref`); `provider` the provider of `evidence.best` (or of the first satisfied requirement); `verdict` the entry's verdict; `style` the style name from `ctx.style`; `backend` `ctx.backend`; `keys` the subject's keys (comma-joined, in subject order); `labels` the printed labels; `page` the manuscript page; `canonical` the canonical key of the group; `count` the group size.

---

## 3. Condition language

### 3.1 Grammar

A condition is a YAML mapping with **exactly one** operator key; the discriminator rejects any other shape with error type `unknown_operator`. There is no `eval`, no expression string, no arithmetic, no indexing and no function call other than `check`.

```ebnf
condition   = exists | equals | matches | in_list | similarity | compare | check
            | all | any | not ;
exists      = "exists"     ":" ref ;
equals      = "equals"     ":" "{" "ref" ":" ref "," ( "value" ":" scalar | "other" ":" ref )
                                [ "," "normalize" ":" norm ] "}" ;
matches     = "matches"    ":" "{" "ref" ":" ref "," "pattern" ":" re2 "}" ;
in_list     = "in_list"    ":" "{" "ref" ":" ref "," "values" ":" "[" scalar { "," scalar } "]"
                                [ "," "normalize" ":" norm ] "}" ;
similarity  = "similarity" ":" "{" "ref" ":" ref "," "other" ":" ref
                                [ "," "metric" ":" metric ] [ "," "normalize" ":" norm ]
                                "," ( "gte" | "lt" ) ":" number01 "}" ;
compare     = "compare"    ":" "{" "ref" ":" ref "," "op" ":" cmpop ","
                                ( "value" ":" number | "other" ":" ref ) "}" ;
check       = "check"      ":" "{" "name" ":" checkname [ "," "params" ":" mapping ] "}" ;
all         = "all"        ":" "[" condition { "," condition } "]" ;
any         = "any"        ":" "[" condition { "," condition } "]" ;
not         = "not"        ":" condition ;

ref         = root { "." segment } ;              (* regex ^(entry|evidence|ctx|group|citation|document)(\.[A-Za-z0-9_\-]+)+$ *)
root        = "entry" | "evidence" | "ctx" | "group" | "citation" | "document" ;
scalar      = string | integer | boolean ;        (* null is not a value: use "not: {exists: ref}" *)
norm        = "none" | "casefold" | "nfkc_casefold" | "ascii_fold" ;
metric      = "indel_ratio" | "levenshtein_ratio" | "token_jaccard" ;   (* default indel_ratio *)
cmpop       = "lt" | "le" | "gt" | "ge" | "eq" | "ne" ;
checkname   = ns "." ident { "." ident } ;        (* ^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$ *)
re2         = string ;                            (* RE2 syntax, compiled at load time *)
```

Defaults: `normalize` is `none` for `equals` and `in_list`, `nfkc_casefold` for `similarity`.

### 3.2 Load-time validation

The model and the loader reject, with `file:line:col: loc: message` (exit 2, `rules.load`):

- an unknown operator, or a node with more or fewer than one operator;
- a ref whose root is not legal for the scope, or whose path does not walk the context model (`rules_context.is_legal_ref`; every segment is checked, and enum-keyed dictionaries such as `entry.related_keys` only accept member values);
- an operator applied to a ref of the wrong value kind (section 3.3);
- an RE2 pattern that does not compile (backreferences, look-around);
- `equals` with both or neither of `value`/`other`, or with `value: null`; `compare` with both or neither, or a boolean value; `similarity` without exactly one of `gte`/`lt`;
- a `check` name missing from the run's `CheckRegistry`, `params` that do not validate against the check's `params_model`, or a check whose scope differs from the rule's;
- `required_evidence.fields` that are not `ProviderFacts` attributes;
- an invalid `correction_policy` (section 6);
- a message name outside section 2.3;
- duplicate ids or names across all loaded packs; a `CP-` id outside the built-in pack; a `CP-` id whose area does not match the category.

### 3.3 Value kinds

`rules_context.ref_value_kind(ref)` classifies the value a legal ref yields:

| Kind | Examples | Operators allowed |
|---|---|---|
| `scalar` | `entry.year`, `entry.verdict`, `evidence.best.title`, `ctx.style_class`; also `entry.fields.<name>`, which in value operators denotes `entry.fields.<name>.value` | all |
| `collection` (tuple or dict) | `entry.signals`, `entry.author_families`, `entry.related_keys.<kind>`, `document.stage_findings.<code>` | `exists`, `in_list` |
| `object` (model) | `evidence.best`, `entry.fields` | `exists` |

### 3.4 Path resolution

Resolving a ref against the subject's context yields one of:

- **value** `v`: the path exists and the value is non-null (and, for a collection, non-empty);
- **null**: the path exists but the value is null or an empty collection; a missing key under `entry.fields` (the field is absent) is null;
- **unresolvable**: the path runs through something that is not known for this subject: `evidence.<p>` for a provider that is absent (not enabled, not queried), or any attribute other than `outcome`/`unavailable_reason` of a provider whose `outcome` is `unavailable`.

Unresolvable is how "429 is never not_found" reaches the rules: nothing derived from an unreachable provider can be `false` or `true`.

### 3.5 Operator semantics (tri-state)

Truth values are Kleene `true`, `false`, `unknown` (Python `True`, `False`, `None`; serialized as `TriState`).

| Operator | value | null | unresolvable |
|---|---|---|---|
| `exists r` | `true` | `false` | `unknown` |
| `equals r v` | compare after `normalize`; enums by wire value; booleans only equal booleans (`true` ≠ `1`) | `unknown` | `unknown` |
| `equals r other` | as above; `unknown` if either side is null or unresolvable | `unknown` | `unknown` |
| `matches r p` | RE2 *search* (anchor with `^`/`$`) on the string; integers are converted with `str()`; booleans give `unknown` | `unknown` | `unknown` |
| `in_list r vs` | scalar: membership after `normalize`; collection: `true` iff any element is a member | scalar `unknown`; empty collection `false` | `unknown` |
| `similarity r o` | both strings, normalized, then the metric rounded to 6 decimals, compared with `gte` (≥) or `lt` (<); two empty strings after normalization give `unknown` | `unknown` | `unknown` |
| `compare r op x` | both numbers (int or float, never bool), floats rounded to 6 decimals, then `op` | `unknown` | `unknown` |
| `check` | `CheckOutcome.value` | | |
| `all` | `false` if any child is `false`; else `unknown` if any child is `unknown`; else `true` | | |
| `any` | `true` if any child is `true`; else `unknown` if any child is `unknown`; else `false` | | |
| `not` | `true`↔`false`; `unknown` stays `unknown` | | |

Normalizations, applied to both operands (to every list value for `in_list`): `none` (identity); `casefold` (`str.casefold`, whitespace collapsed); `nfkc_casefold` (NFKC, casefold, NFKC again, whitespace collapsed); `ascii_fold` (NFKC, then `anyascii`, casefold, whitespace collapsed). Metrics: `indel_ratio` = `rapidfuzz.fuzz.ratio / 100`; `levenshtein_ratio` = `rapidfuzz.distance.Levenshtein.normalized_similarity`; `token_jaccard` = |A∩B| / |A∪B| over whitespace tokens.

Evaluation does **not** short-circuit: every node is evaluated, and each node's operator, resolved operands (values truncated to 200 code points in the trace only) and truth value are appended to `Issue.trace` as `TraceStep`s, in document order. A check that raises is an internal error (exit 70), never a silent `unknown`.

### 3.6 Rule outcome for one subject

For each enabled rule (effective severity not `off`, id not in `rules.disabled`, not deprecated) and each subject of its scope:

1. **Format filter.** The subject's input format must be in `applicable_formats`: `RecordSourceFormat` `bibtex_entry`→`bibtex`, `biblatex_entry`→`biblatex`, `bbl_bibitem`/`biblatex_bbl_entry`→`bbl`, `latex_thebibliography`→`latex`, `pdf_reference`→`pdf`, `text_reference`→`text` (plain-text reference lists: pasted text, `.txt`, `.docx`, `.odt`); `CitationVia` `latex_command`/`aux`/`bcf`→`latex`, `hyperref_link`/`pdf_text`→`pdf`; group and document subjects pass if any of `ctx.input_formats` is listed (the input format `reflist` counts as `text`). Otherwise the subject is skipped and not counted.
2. **Style filter.** `applicable_styles` contains `*` or equals `ctx.style` exactly. Otherwise skipped and not counted. Subjects that pass 1 and 2 are counted in `RuleApplicability.evaluated`.
3. **Preconditions.** Not `true` (that is, `false` or `unknown`) gives *not applicable*.
4. **Required evidence.** Not met gives *not evaluable* (section 7).
5. **Conditions.** `true` gives a *finding*; `false` *passed*; `unknown` *unknown*.

`evaluated = not_applicable + not_evaluable + passed + findings + unknown` (enforced by `RuleApplicability`). The counts feed the metrics; unknown and not-evaluable subjects are reported, never silently treated as passing.

A finding emits one issue per `SubFinding` collected from the check nodes of `conditions` (in document order, de-duplicated by discriminator), or exactly one issue with discriminator `""` when no check reported sub-findings.

---

## 4. Evaluation context

`model.rules_context` is normative; `citeproof rules schema` prints every legal path per scope (`ref_catalogue`, `*` = one free segment). Summary:

**`entry`** (`EntryFacts`):

- identity: `key`, `logical_key` (`key:<casefold>[#n]`, `pdf:<hash>`, `label:<printed>`), `type`, `original_type`, `source_format`;
- fields: `fields.<name>.{value, raw, confidence, inherited, delimiter}` (lower-case names; inherited crossref/xdata values carry `inherited = true`), `duplicate_field_names`, `unresolved_parents`;
- identifiers and names: `doi`, `arxiv`, `year`, `author_families`, `author_count`, `authors_truncated`;
- extraction: `extraction_confidence`, `extraction_reasons`, `read_tier` (plain-text references only: `structured`, `readable`, `identifier_only`, `unreadable`; absent for other sources);
- verification: `verdict`, `work_kind`, `retraction_status`, `signals` (codes from `model.verdict.SIGNAL_CATALOGUE` emitted for this entry), `published_version_doi`;
- duplicates and relations: `duplicate_group_id`, `duplicate_class`, `is_canonical`, `related_as_source`, `related_keys.<RelatedKind>`, `conflicting_near_duplicates`, `shared_identifier_conflicts`;
- citations: `cited`, `citation_count` (both null when no manuscript or `.aux` was given);
- style: `style_compared`, `style_token_ratio`, `render_findings`.

**`evidence`** (`dict[str, ProviderFacts]`), keyed by provider name or `best` (the overall best candidate): `outcome`, `unavailable_reason`, `decision`, `doi`, `title`, `year`, `container_title`, `short_container_titles`, `volume`, `issue`, `pages`, `publisher`, `work_kind`, `author_families`, `is_retracted`, `flags`. A provider that returned no candidate has `outcome = not_found` and null attributes; an unavailable one has `outcome = unavailable` (its attributes are unresolvable, section 3.4); a provider that was not enabled is absent.

**`ctx`** (`CtxFacts`): `as_of_year` (from the run's `as_of_date`, never the wall clock), `style`, `input_formats`, `backend` (`bibtex`, `biber`, `unknown`), `style_class` (`numeric`, `author-year`, `alphabetic`, `note`, `unknown`), `reference_order` (`citation`, `alphabetical`, `unknown`), `title_case_transform` (`sentence`, `title`, `as-is`, `unknown`), `style_fields` (fields declared in the `.bst` `ENTRY` block). The style facts come from the packaged style table for known styles, from parsing the `.bst` for custom styles, and from `core.refparse.detect` for PDFs without a style; `unknown` otherwise.

**`group`** (`GroupFacts`): `group_id`, `cls`, `size`, `keys`, `canonical_key`, `all_cited_known`, `cited_member_count`.

**`citation`** (`CitationFacts`): `via`, `command`, `keys`, `labels`, `resolved`, `unresolved_keys`, `context`, `page`, `order_violation_labels`, `labels_sorted`, `attribution_mismatches`.

**`document`** (`DocumentFacts`): `record_count`, `citation_count`, `cited_but_missing`, `uncited`, `numeric_order_violations`, `style`, `venue_abbreviation_mix`, `author_format_mix`, `stage_findings.<code>`.

Adding a field to these models is a minor change of this specification; renaming or removing one is a major change.

### 4.1 Stage-finding codes

Some findings can only be computed by a stage over the whole run (parse failures, list numbering, engine bookkeeping). The stage publishes them as `SubFinding`s in `DocumentFacts.stage_findings[<code>]`, each with a content discriminator, an optional location and `message_args.detail`; the `facts.stage_findings` check projects them into document-scope issues. The codes are fixed:

<!-- stage-codes:begin -->
| Code | Producer | Rule |
|---|---|---|
| `bibtex.failed_block` | `formats.bibtex.reader` (failed blocks of `BibFile`) | CP-SYN-001 |
| `consistency.title_case_mix` | `core.consistency.capitalization` | CP-CONS-005 |
| `consistency.venue_name_variants` | `core.consistency.abbreviations` | CP-CONS-007 |
| `consistency.author_name_variants` | `core.consistency.authors` | CP-CONS-008 |
| `render.unavailable` | render stage (`RenderStatus.UNAVAILABLE`) | CP-STYLE-004 |
| `consistency.numbering_gap` | `core.consistency.ordering` | CP-STYLE-006 |
| `consistency.duplicate_label` | `core.consistency.ordering` | CP-STYLE-007 |
| `consistency.sort_order` | `core.consistency.ordering` | CP-STYLE-008 |
| `render.error` | render stage (`ERROR`, `TIMEOUT`, `RESOURCE_LIMIT`) | CP-STYLE-011 |
| `coverage.no_citations` | `core.consistency.coverage` | CP-COV-003 |
| `extract.anchor_mismatch` | `core.consistency.alignment` (hyperref anchors vs labels) | CP-EXT-003 |
| `extract.segmentation_uncertain` | parse stage (`reflist.segmentation_uncertain` diagnostics of `formats.reflist`) | CP-EXT-006 |
| `extract.content_ignored` | parse stage (`reflist.content_ignored` diagnostics of `formats.reflist`) | CP-EXT-007 |
| `engine.suppression_unjustified` | `core.rules.suppressions` | CP-ENG-001 |
| `engine.suppression_unused` | `core.rules.suppressions` | CP-ENG-002 |
| `engine.approval_orphaned` | `core.corrections.planner` | CP-ENG-003 |
| `engine.replay_differs` | `snapshot.replay` (engine comparison) | CP-ENG-004 |
| `engine.suppression_expired` | `core.rules.suppressions` | CP-ENG-005 |
| `engine.deprecated_rule` | `core.rules.engine` (config, suppressions, baseline) | CP-ENG-006 |
| `engine.provider_unavailable` | verify stage (`ProviderCoverage`) | CP-ENG-007 |
<!-- stage-codes:end -->

The `engine.*` codes depend on the main pass (unused suppressions, orphaned approvals). The engine therefore evaluates `engine`-category rules in a final pass, after suppressions, baselines and approvals have been applied to the issues of the main pass. Engine-category issues are themselves never suppressed (section 11).

---

## 5. Named-check registry

### 5.1 Contract

```python
@dataclass(frozen=True, slots=True)
class CheckSpec:                      # core/rules/registry.py
    name: str                         # namespaced: 'bibtex.page_range_valid'
    version: str                      # semver; recorded in the run manifest
    scope: Scope                      # must equal the scope of every rule that calls it
    params_model: type[BaseModel]     # validates the rule's 'params' at load time
    fn: Callable[[CheckInput, BaseModel], CheckOutcome]
    message_args: tuple[str, ...] = ()  # ${names} the check may supply to messages

class CheckInput(CPModel):            # model/rules_context.py
    scope: Scope
    entry | evidence | ctx | group | citation | document   # exactly the roots of the scope

class CheckOutcome(CPModel):
    value: bool | None                # Kleene value used by the condition tree
    expected: str | None              # feeds Issue.expected (and a requires-approval diff without from_ref)
    message_args: dict[str, str]
    findings: tuple[SubFinding, ...]

class SubFinding(CPModel):
    discriminator: str                # content value (section 10)
    field: str | None; original: str | None; expected: str | None
    message_args: dict[str, str]; location: SourceLocation | None
```

Rules for check authors:

- **Purity.** A check is a pure function of `(subject, params)`: no clock, environment, filesystem, network, randomness, global mutable state or iteration over unordered sets into output. Time-related logic uses `ctx.as_of_year`. Reference data (required-field tables, month names, venue lists) are module constants or are passed in `params`, and are covered by the check's `version`. `tests/test_architecture.py` enforces purity for `core.rules.checks`.
- **Tri-state.** Return `None` when the facts needed are null or unresolvable. Never turn missing data into `False`.
- **Polarity.** A check whose name ends in `_valid`, `_match`, `_compatible` or `_equivalent` is a *predicate* (`true` = the property holds; rules wrap it in `not`). Every other built-in check is a *detector* (`true` = a problem was found).
- **Sub-findings.** When a check can find several problems in one subject (one per field, token, author, key, label), it returns them as `SubFinding`s regardless of its polarity; the engine emits one issue per sub-finding when the rule fires.
- **Determinism of output.** `findings` are sorted by discriminator; `message_args` values are plain strings (numbers formatted with at most 6 decimals).
- **Names and registry.** Built-in names are `<module>.<check>` for the module under `core/rules/checks/`; plugin checks use their own namespace (`acme.isbn_publisher_match`) and come from the `citeproof.checks` entry point group. `CheckRegistry` is an immutable value built per run (built-ins plus plugins, sorted by name; duplicate names are an error); `registry.versions()` is recorded in the run manifest.
- **Versioning.** Patch: refactoring with identical results; minor: any change that can change a result; major: a params or scope change (rules that call the check must be updated).

### 5.2 Built-in checks

<!-- checks:begin -->
| Check | Scope | Returns `true` when | Params | Message args | Reads |
|---|---|---|---|---|---|
| `bibtex.brace_balance` | entry | a field has unbalanced braces or an unterminated quoted string; one sub-finding per field | none | none | `fields.*.raw` |
| `bibtex.duplicate_fields` | entry | a field name occurs more than once | none | `fields` | `duplicate_field_names` |
| `bibtex.empty_field` | entry | a field is empty or whitespace only; one sub-finding per field | none | none | `fields.*.raw` |
| `bibtex.key_charset` | entry | the key contains whitespace, `,{}\#%~`, or non-ASCII with `ctx.backend = bibtex` | none | `chars` | `key`, `ctx.backend` |
| `bibtex.known_type` | entry | (predicate) the entry type is defined by the backend's data model | none | none | `type`, `ctx.backend` |
| `bibtex.month_format` | entry | month is not a month macro (or biblatex integer 1-12); `expected` is the macro when the value maps unambiguously | none | none | `fields.month` |
| `bibtex.name_list_syntax` | entry | a name list is not `and`-separated (comma lists, trailing/doubled `and`, more than two commas in a name); one sub-finding per field and problem | `fields: list[str]` | `problem` | `fields.<f>.raw` |
| `bibtex.non_ascii_for_bibtex` | entry | a field contains raw non-ASCII characters; `expected` is the LaTeX-escaped value when every character has an escape | none | `chars` | `fields.*.raw` |
| `bibtex.page_range_valid` | entry | (predicate) the field is a page, an article number or an ascending range | `field: str = "pages"` | none | `fields.<field>.value` |
| `bibtex.required_fields` | entry | a required field (section 14) is missing, alternatives and inherited values honoured; one sub-finding per missing field | `data_model: auto, bibtex or biblatex` | `missing` | `type`, `fields`, `ctx.backend` |
| `bibtex.undefined_macro` | entry | a field references an undefined `@string` macro (its `value` is null and `raw` names the macro); one sub-finding per macro | none | `macro` | `fields.*` |
| `bibtex.unescaped_special` | entry | a text field contains an unescaped `%`, `&` or `#` (url, doi, eprint, file excluded); one sub-finding per field and character | `chars: list[str]`, `fields: list[str] or null` | `char` | `fields.*.raw` |
| `consistency.attribution` | citation | `attribution_mismatches` is non-empty; one sub-finding per `<key>:<aspect>` item | none | `cited_key` `aspect` | `citation.attribution_mismatches` |
| `consistency.author_format_mix` | document | `author_format_mix` is non-empty; one sub-finding per entry. Name lists read with less than high confidence, and printed references read with low confidence, are not classified. When a `.bib` is judged (`bibtex`/`biblatex` in `ctx.input_formats`) the check is unknown unless `ctx.style` prints given names as written (`plain`, `unsrt`, `alpha`, `plainnat`, `unsrtnat`, `amsalpha`, `amsplain`, `ACM-Reference-Format`, their `url` variants) with the bibtex backend | none | `entry` `form` `prevailing` | `document.author_format_mix`, `ctx.style`, `ctx.backend`, `ctx.input_formats` |
| `consistency.title_case_protection` | entry | the title has unprotected acronyms, mixed-case tokens, proper nouns (packaged word list), element symbols (not `Bi`, `Co`, `Re` before a hyphen, which are also English prefixes) or the first word after a colon; one sub-finding per token; `expected` is the brace-protected title | none | `token` | `fields.title.raw`, `ctx.title_case_transform` |
| `consistency.title_overprotected` | entry | the whole title is wrapped in an extra brace pair; `expected` is the title without it | none | none | `fields.title.raw` |
| `consistency.venue_abbreviation_mix` | document | `venue_abbreviation_mix` is non-empty; one sub-finding per venue. Venues are the journal of a journal article and the book title of a part of a book or proceedings; a printed venue counts only when read with at least high confidence (or with only a line-break hyphen uncertain) from a reference not read with low confidence | none | `venue` `form` `prevailing` | `document.venue_abbreviation_mix` |
| `coverage.citations_detectable` | entry | in-text citations can be attached to this reference: true for every non-PDF entry; false for a PDF reference whose list was split by indent or spacing (an unlabelled list, extraction reason `entry_split_by_indent` or `entry_split_by_spacing`) | none | none | `entry.source_format`, `entry.extraction_reasons` |
| `coverage.unresolved_keys` | citation | `unresolved_keys` is non-empty; one sub-finding per key. A PDF numeric label is unresolved only beyond the numbering of an extracted list numbered 1..N | none | `cited_key` | `citation.unresolved_keys` |
| `duplicates.conflicting_near_duplicates` | entry | `conflicting_near_duplicates` is non-empty | none | `other_keys` | `entry.conflicting_near_duplicates` |
| `duplicates.shared_identifier_conflicts` | entry | `shared_identifier_conflicts` is non-empty | none | `other_keys` | `entry.shared_identifier_conflicts` |
| `duplicates.related_records` | entry | `related_keys` has one of `kinds` (with `side: source`, the kind must also be in `related_as_source`); one sub-finding per other key | `kinds: list[RelatedKind]`, `side: source or any` | `other_keys` | `entry.related_keys`, `entry.related_as_source` |
| `extraction.low_confidence` | entry | `extraction_confidence` ranks below `below` | `below: Confidence` | `confidence` `reasons` | `entry.extraction_confidence`, `entry.extraction_reasons` |
| `extraction.read_tier` | entry | the text reference was read at `tier`; `outcome` says what that meant, worded for a list whose style is checked by DOI only when the extraction reason `style_checked_by_doi_only` is present | `tier: ReadTier` | `outcome` | `entry.read_tier`, `entry.extraction_reasons` |
| `facts.stage_findings` | document | `stage_findings[code]` is non-empty; its sub-findings are passed through | `code: str` (section 4.1) | `detail` | `document.stage_findings` |
| `identifiers.arxiv_syntax` | entry | an arXiv id (eprint with archivePrefix arXiv, or `arxiv`) is malformed | none | none | `fields.eprint`, `arxiv` |
| `identifiers.checksum` | entry | an ISBN-10/13 or ISSN fails its check digit; one sub-finding per identifier | `kinds: list of isbn, issn` | `kind` `identifier` | `fields.isbn`, `fields.issn` |
| `identifiers.doi_in_url` | entry | there is no doi field and url/note/howpublished holds a DOI resolver URL; `expected` is the DOI | none | none | `fields.*` |
| `identifiers.doi_syntax` | entry | the doi field is not `10.<registrant>/<suffix>` after removing a resolver prefix; `expected` is a deterministic repair (prefix and trailing punctuation removed) or null | none | none | `fields.doi` |
| `metadata.author_count` | entry | the author count differs from the record's, not explained by `authors_truncated`; undecided when one side names only a group (`authors_corporate_only`) and the other lists people | none | `entry_count` `record_count` | `author_count`, `authors_truncated`, `evidence.best.author_families` |
| `metadata.author_families_match` | entry | (predicate) family names agree with the record in order, after transliteration (anyascii) and particle normalization; when false, one sub-finding per differing author; undecided when one side names only a group (`authors_corporate_only`) and the other lists people (`authors.corporate_vs_persons@1`) | none | `author` | `author_families`, `evidence.best.author_families` |
| `metadata.field_differs` | entry | the entry field and the evidence attribute differ under `comparator` (`title`: loose text; `venue`: venue identity, abbreviations equal, and undecided (no finding) when the difference is not certain: a bare acronym, an extracted value contained in the registry value, a prefix that differs only in spacing, one name's core words a strict subset of the other's (VERIFICATION_PROTOCOL.md section 8.3), the record's container being the book series the entry names in `series`, or the volume title of a series chapter (record flag `crossref.series_container`); `number`: integer forms, undecided when only an aggregator (OpenAlex, Semantic Scholar) holds the record, whose issue values include placeholders such as `1` for volumes without issues; `pages`: dash and article-number forms; `publisher`: legal-form suffixes removed); with `missing_counts`, a missing entry field also counts; `expected` is the evidence value | `field`, `attr`, `comparator`, `missing_counts: bool = false` | none | `fields.<field>`, `evidence.best.<attr>` |
| `metadata.year_differs` | entry | the entry year is none of the matched record's years (`evidence.best.years`: issued, print, online, posted; the year set of `year.distance@1`); `expected` is the issued year | none | none | `year`, `evidence.best.year`, `evidence.best.years` |
| `metadata.type_compatible` | entry | (predicate) the entry type is compatible with `evidence.best.work_kind` (fixed table) | none | `work_kind` | `type`, `evidence.best.work_kind` |
| `metadata.venue_form_differs` | entry | the venue is the same venue as the record's container but written in another form; one sub-finding per field (a registry container title without capital letters is not evaluated; 1.3.0: nor the volume title of a chapter in a series volume, `crossref.series_container`, where a booktitle naming the series is no abbreviated form) | `fields: list[str]` | none | `fields.journal`, `fields.booktitle`, `evidence.best.container_title`, `evidence.best.short_container_titles` |
| `status.superseded_preprint` | entry | the entry is a preprint (`work_kind = preprint`, or `preprint_of` in `related_as_source`), names no journal or proceedings other than a preprint server, and a published version other than its own DOI is known | none | `published` | `work_kind`, `related_as_source`, `related_keys`, `published_version_doi`, `fields`, `doi` |
| `status.title_names_notice` | entry | the entry's own title starts with the words of an update notice (`Erratum`, `Corrigendum`, `Correction to`, `Retraction note`, ...); unknown without a title | none | - | `fields.title` |
| `style.citation_order` | citation | `order_violation_labels` is non-empty; one sub-finding per label | none | `label` | `citation.order_violation_labels` |
| `style.engine_warnings` | entry | the style engine reported findings for this key; one sub-finding per code | none | `warning` | `entry.render_findings` |
| `style.field_format` | entry | a field has a form the style mishandles (aspects: `page_dash`, `et_al_literal`, `doi_resolver_prefix`; `page_dash` is only true for a style that prints page ranges as written, and the built-in CP-STYLE-005 does not use it because every standard `.bst` style runs `n.dashify` and biber normalizes ranges); one sub-finding per field and aspect | `aspects: list[str]` | `problem` | `fields.pages`, `fields.author`, `fields.editor`, `fields.doi` |
| `style.rendered_diff` | entry | `style_token_ratio < 1` for a compared reference; the ratio ignores a numeric label that differs only by the entry's position in the list (the order rules judge it) | none | `ratio` | `style_compared`, `style_token_ratio` |
| `style.unused_field` | entry | the entry has fields not in `ctx.style_fields` and not in `ignore`; one sub-finding per field | `ignore: list[str]` | none | `fields`, `ctx.style_fields` |
<!-- checks:end -->

**Generic checks for user rule packs.** These are registered but no built-in rule uses them, so they are kept out of the table above (which `tests/test_builtin_rules.py` keeps equal to the checks the built-in packs use):

| Check | Scope | Returns `true` when | Params | Message args | Reads |
|---|---|---|---|---|---|
| `common.length_out_of_bounds` | entry | the field's whitespace-collapsed length is below `min_length` or above `max_length` | `field: str`, `min_length: int = 0`, `max_length: int or null` | `length` | `fields.<field>` |
| `common.missing_fields` | entry | one of `fields` is missing or blank; one sub-finding per missing field | `fields: list[str]` | `missing` | `fields` |
| `common.year_valid` | entry | (predicate) `min_year <= year <= ctx.as_of_year + max_ahead` | `min_year: int = 1500`, `max_ahead: int = 1` | none | `year`, `ctx.as_of_year` |

---

## 6. Correction policies

SPEC.md requires a correction policy per rule. There are four **correction kinds**. The YAML stores a `CorrectionMode` (`none`, `suggest`, `autofix`, the wire values of `model.enums.CorrectionMode`, also carried by `Issue.correction_policy` and `Correction.mode`); the kind is derived by `Rule.correction_kind`:

| Kind | YAML `correction_policy` | What the run produces | How it is applied |
|---|---|---|---|
| `none` | `{mode: none}` (default) | the issue only; `expected` may still be shown | never |
| `suggest` | `{mode: suggest}` without `field` (entry, citation or document scope) | advisory: `Issue.expected` and/or a `ManuscriptSuggestion` (manuscript page, original text, proposed text or "manual action"); no `FieldDiff` | never by CiteProof; the author acts on it |
| `requires-approval` | `{mode: suggest, field: F[, from_ref: R]}`, or any `group`-scope rule with `mode: suggest` | a `Correction(mode=suggest, state=proposed)` with `FieldDiff`s; for group rules, the duplicate group's consolidation diffs and key migrations | written to the corrected `.bib` (or `.tex`, for key migrations) only after an explicit approval in the UI, API or approvals store; until then it is listed in the review-required `.bib` |
| `auto-safe` | `{mode: autofix, field: F, from_ref: evidence.*, requires_agreement: N, basis: B}` | a `Correction(mode=autofix)` when every runtime gate holds, else downgraded to `requires-approval` with `reason = "downgraded:<gate>"` | applied by `citeproof fix --approve-autofix` (consent per run) and by approving it; shown as pending otherwise |

Value source. `from_ref` names the evidence attribute the new value comes from (DiffBasis `identifier_lookup` or `search_match`, depending on how the candidate was retrieved). A `requires-approval` policy without `from_ref` takes the value from the check's `expected` (DiffBasis `rule`; format repairs such as a month macro or a brace-protected title). No value is ever generated without either external evidence or a deterministic rule applied to the entry's own content (constraint C4).

Load-time constraints (`model.rules.CorrectionPolicy`, `Rule`):

- `mode: none` takes no `field`, `from_ref` or `basis`;
- `from_ref` requires `field`;
- `autofix` requires `field` and a `from_ref` under `evidence.*`;
- `autofix` of an identity field (`doi`, `title`, `author`, `year`, `date`, `@type`, `eprint`, `isbn`, `pmid`) requires `basis: identifier_lookup`.

Runtime gates for `auto-safe` (all must hold; `Correction`'s validator re-checks the identity-field, removal and basis rules):

1. the entry's best candidate is a MATCH (`evidence.best.decision = match`) and the verdict is `VERIFIED`, `VERIFIED_WITH_CORRECTIONS` or `METADATA_MISMATCH`;
2. at least `requires_agreement` distinct source **lineages** (`model.correction.PROVIDER_LINEAGE`; OpenAlex and Semantic Scholar count as Crossref) report the same normalized value;
3. with `basis: identifier_lookup`, the value comes from a lookup of an identifier already in the entry;
4. the diff is not a removal and its basis is not `consolidation` or `user`;
5. the target field value is not inherited (a fix to an inherited value targets the parent entry and needs approval);
6. a `pages` value is one strictly ascending page range written in full, which does not replace an article number or a single page does not start at page 1 unless the entry's value did, and does not only drop or add a page's letter prefix or suffix (`S57-67` -> `57--67`) (else `downgraded:pages_form`; page values are compared in canonical form, so `725--737` and `725-737` agree);
7. a `volume` or `number` value is a plain designation, not a registry's notation (`Volume 13`, `2_suppl`, `0`), and changes more than the notation (else `downgraded:value_form`);
8. the value does not come from an early-access record (Crossref volume `PP`; else `downgraded:early_access`), nor from a record of another known kind of publication than the entry type cites (else `downgraded:record_kind`).

Safe fixes (VERIFICATION_PROTOCOL.md section 14.7, `corrections.fill@1`). Independently of the policy, the planner sets two derived attributes of each `Correction`: `kind` (`fix`, or `fill` for one diff adding a missing field from a registry of record on a verified `.bib` entry) and `safe` (part of the one-click "Accept all safe fixes" set: an `auto-safe` correction of an entry needing no other review, or a fill passing every fill gate). A fill that fails a gate keeps its mode and gets `; fill:<gate>` in its `reason`; an `autofix` correction that is not safe gets `; safe:<gate>`. Neither attribute changes `correction_id`. One case does change ids: a venue fill that passes the gates leaves the verdict correction it would have joined and becomes a correction of its own, so that correction and the remaining one have new ids, and a stored approval of the old combined correction is reported as orphaned (`CP-ENG-003`). The validator requires a safe correction to be `autofix` or a fill, never a removal, with registry values only.

Invariants that no policy can override: entries are never deleted; identifiers are never removed by a rule policy (removal is proposed only with evidence that the identifier points elsewhere, and needs approval); another publication is never substituted (preprint-to-published replacement is `suggest` only); unresolved references are kept; approvals are matched by `Correction.correction_id` (content identity, ARCHITECTURE.md section 5.1), and approvals that no longer match are reported by CP-ENG-003.

---

## 7. Required evidence

```yaml
required_evidence:
  - {source: crossref, fields: [container_title]}     # a named provider
  - {source: any, fields: [year], min_sources: 2}     # independent lineages
```

Every listed requirement must hold for the subject; otherwise the rule is **not evaluable** for it, no issue is emitted, and the subject is counted in `RuleApplicability.not_evaluable`.

- `source: <provider>` holds iff `evidence.<provider>.outcome = found` and every attribute in `fields` is non-null (non-empty for tuples).
- `source: any` holds iff at least `min_sources` providers from **distinct source lineages** are `found` with all `fields` non-null. `min_sources` is only allowed with `any`.
- `best` is not a source; rules that compare against `evidence.best` require `any` with the compared attributes and test `evidence.best.decision` in their preconditions. Under the verdicts `AMBIGUOUS` and `IDENTIFIER_CONFLICT` the best match is one of several competing works, so `evidence.best` is absent from the context (`core.rules.context.COMPETING_VERDICTS`): no rule compares the entry with it or takes a value from it.
- `unavailable`, `not_found` and absent providers never satisfy a requirement. An unreachable provider therefore produces *not evaluable*, never a finding and never a pass.
- Rules on verdicts (`entry.verdict`) and signals (`entry.signals`) declare no `required_evidence`: the verdict policy and the `VerificationResult` / `Signal` validators already enforce coverage (for example `doi.not_registered` must reference `doi_ra` evidence for every reading; `LIKELY_FABRICATED` needs two reachable relevant registries and strong signals from two independent groups). The issue's `evidence` lists the `EvidenceRef`s of the verification result.
- `Issue.evidence` is the sorted union of: the evidence of the providers that satisfied the requirements, the evidence behind `from_ref`, and the evidence of the verification result for verdict and signal rules.

---

## 8. Severity levels, overrides and CI thresholds

| Severity | Rank | SARIF `level` | Meaning |
|---|---|---|---|
| `off` | 0 | `none` | rule disabled; not evaluated (only baseline `absent` records carry it) |
| `info` | 1 | `note` | informational; incomplete or inconsistent but not wrong |
| `warning` | 2 | `warning` | probably wrong or misleading in the printed bibliography; needs review |
| `error` | 3 | `error` | wrong, broken or non-existent reference, or a cited retracted work |

- **Effective severity** = `rules.severity_overrides[id]` if present, else the rule's default. `off` (or listing the id in `rules.disabled`) disables the rule. Overrides of unknown ids are a configuration error (exit 2); overrides of deprecated ids produce CP-ENG-006. Both reports and SARIF carry default and effective severity (`RuleDescriptor`).
- **Severity is not confidence.** How likely a finding is to be a false positive is `precision`; verdict grading lives in the verdict, not in severity.
- **CI gate** (`core.rules.gating`, `ci.fail_on`, `--fail-on`; default `error`): a result *counts* when it is not suppressed (section 11) and, if a baseline is used, its `baselineState` is `new`. The run fails with exit code **1** (`gate.failed`) when a counting result has effective severity rank ≥ rank of `fail_on`, or, with `ci.fail_on_regression` (default `true`), when an `updated` result has a higher severity than its baseline entry. `--fail-on off` disables the severity gate (regressions still fail when enabled).
- Other exit codes (ARCHITECTURE.md section 16): 0 pass; 2 usage, configuration or rule-load error; 3 unusable input; 4 required engine missing; 5 snapshot error; 6 storage error; 70 internal error. A rule finding is never an exception.

---

## 9. Categories and the rule id scheme

`model.enums.RuleCategory` values are the wire names. `model.rules.CATEGORY_SLUG` gives the long slug used for the pack file, the SARIF category tag and the UI; `CATEGORY_AREA` gives the id area.

| SPEC.md category | `category` | Slug (file) | Id area |
|---|---|---|---|
| BibTeX syntax | `syntax` | `bibtex-syntax` | `CP-SYN` |
| Reference integrity | `integrity` | `reference-integrity` | `CP-INT` |
| Bibliographic metadata | `metadata` | `metadata-accuracy` | `CP-META` |
| Duplicate publications | `duplicates` | `duplicates` | `CP-DUP` |
| Citation consistency | `consistency` | `citation-consistency` | `CP-CONS` |
| Citation style compliance | `style` | `style-compliance` | `CP-STYLE` |
| Publication status | `status` | `publication-status` | `CP-STAT` |
| Manuscript citation coverage | `coverage` | `manuscript-coverage` | `CP-COV` |
| (explicit extraction uncertainty) | `extraction` | `extraction-uncertainty` | `CP-EXT` |
| (tool diagnostics) | `engine` | `engine-diagnostics` | `CP-ENG` |

The SPEC's separation into "reference integrity, metadata accuracy, bibliography syntax, formatting compliance, and manuscript consistency" maps onto `integrity`, `metadata`, `syntax`, `style` and `consistency`/`coverage`.

**Rule ids** have the form `<PREFIX>-<AREA>-<NNN>`:

- `PREFIX`: `CP` for built-in rules (reserved); plugin packs use their own (`ACME-META-001`), 2-10 upper-case alphanumerics starting with a letter.
- `AREA`: for `CP`, the area of the rule's category (enforced). Plugins choose their own areas (2-8 letters).
- `NNN`: three digits, assigned sequentially per area. An id is permanent: it is never renumbered, never reused for another meaning, and stays reserved after the rule is retired (section 13).

---

## 10. Fingerprints

Implemented by `core.rules.fingerprints` (ARCHITECTURE.md section 22):

```text
identity = H("v1", rule_id, logical_key | "<document>", field | "<entry>", discriminator)
value    = H("v1", identity, H(NFC + whitespace-collapsed original | "<absent>"))
H        = SHA-256 over the parts joined with U+001F, hex, truncated to 32 characters
```

They are emitted as SARIF `partialFingerprints` `citeproofIdentity/v1` and `citeproofValue/v1`.

| Scope | `logical_key` | `field` | `discriminator` |
|---|---|---|---|
| entry | the record's `logical_key` | `SubFinding.field`, else `rule.field` | `SubFinding.discriminator`, else `""` |
| citation | `cite:` + the first resolved logical key, else `cite:` + the casefolded first key or label | as above | H(normalized citing context) + `#` + ordinal among identical contexts for this rule, then `/` + the sub-finding discriminator if any |
| group | `group:` + the sorted member logical keys joined with `,` | `null` | `""` |
| document | `<document>` | `SubFinding.field` | `SubFinding.discriminator` |

Discriminators are content values (the offending token, a normalized author name, a cited key, a venue identity, a member logical key), or the ordinal among same-key occurrences of the same rule. They never contain a line number, a record ordinal, a document-wide position or a printed numeric label, so inserting, moving or renumbering entries and citations leaves identities unchanged (`tests/test_review_contracts.py`). `original` is the value the issue is about (`SubFinding.original`, else the raw value of the issue's field, else null).

---

## 11. Suppressions

A suppression is a reviewed decision that a finding is acceptable; it always carries a justification.

**Inline directives** (`SarifSuppression.kind = inSource`):

```text
citeproof-disable-next-entry CP-META-003,CP-STYLE-001 -- Title follows the published erratum.
```

- In `.bib` the directive is a line between entries (bibtex and biber ignore text outside entries); in `.tex` and `.bbl` it follows `%`. The reader records it in `BibFile.directives` (`SuppressionDirective`) with its location.
- It applies to entry-scope issues of the next entry (and citation-scope issues of citations of that entry's key), for the listed rule ids only. There are no file-wide or wildcard directives in 1.0.
- A directive without `-- justification` is ignored and reported as CP-ENG-001; a directive that suppresses nothing (or has no following entry) is reported as CP-ENG-002.

**External suppressions** (`kind = external`): `.citeproof/suppressions.yaml` (`rules.suppressions_file`), a list of `SuppressionRecord {rule_id, identity, value?, justification, status, author, created, expires}`, managed with `citeproof suppress add|list|remove` (`--justification` is required).

- A record matches an issue when `rule_id` and the identity fingerprint are equal and, if `value` is set, the value fingerprint is equal too (so a changed offending value re-surfaces).
- It suppresses only when `active_on(as_of_date)`: `status = accepted` and `expires` (inclusive) not before the run's `as_of_date`. Expired records are reported as CP-ENG-005; `underReview` or `rejected` records are attached to the issue as SARIF suppressions with that status but do not suppress it.
- Records that match nothing are reported as CP-ENG-002.

General rules: suppressed issues stay in every report (SARIF `suppressions`, HTML "suppressed" filter) and never count for the CI gate. When suppressions are computed, every result carries a `suppressions` array (empty if not suppressed); SARIF requires all or none, and `report.sarif_validate` enforces it. Engine-category issues (CP-ENG-*) cannot be suppressed; lower their severity instead. Deprecated rule ids in directives or records produce CP-ENG-006 and are mapped to the replacing rule (section 13). The effective suppression set is hashed into `RunManifest.state`.

---

## 12. Baselines, regression detection and dry-run

A baseline is a snapshot of known findings, so CI fails only on what changed. `citeproof baseline create` or `check --write-baseline FILE` writes it; `check --baseline FILE` (or `rules.baseline_file`) compares against it.

- File: canonical JSON `{"citeproofBaseline": 1, "tool": <version>, "rules_sha256": ..., "results": [BaselineEntry...]}` with `BaselineEntry {rule_id, key, field, severity, fingerprints}`, sorted by `(rule_id, identity, value)`, no timestamps. Only unsuppressed issues with severity above `off` are written.
- Matching, per current issue: **`unchanged`** if a baseline entry has the same value fingerprint; else **`updated`** if one has the same identity fingerprint; else **`new`**. Baseline entries matched by nothing are emitted as **`absent`** results (SARIF `kind: pass`, `level: none`), reported as fixed.
- For a rule that replaces deprecated rules, the identities are also computed with each deprecated id (same logical key, field and discriminator), so deprecation does not turn baselined findings into `new` ones.
- When a baseline is used, every result carries `baselineState` (SARIF all-or-none).
- **Regression** between bibliography versions = a `new` result at or above `fail_on`, or an `updated` result whose effective severity rose (section 8). `citeproof baseline compare OLD NEW` reports the four states without running providers (replay of both snapshots).
- **Dry-run** (`--dry-run`) evaluates everything and computes the exit code, but writes no project files and no project state (no baseline, approvals, suppressions or corrected files); `--no-store` additionally skips the user cache and evidence store.
- The baseline content hash is part of `RunManifest.state`.

---

## 13. Versioning and deprecation

**Rule versions** (`version`, semver):

- *patch*: wording of `message`, `description` or `help_uri`; tags;
- *minor*: anything that can change which subjects fire or their values: conditions, preconditions, params, thresholds, `required_evidence`, default severity, applicable formats or styles, correction policy;
- *major*: a change of identity inputs (scope, `field`, discriminator scheme). Identity changes turn existing baselines and suppressions into `absent`/`new`, so they are announced in the release notes; prefer deprecating the rule and adding a new id.

Check versions follow section 5.1. The rules hash and the check versions are recorded in every report, so a result can always be traced to the exact rule set.

**Deprecation** (modelled on ESLint `DeprecatedInfo`):

```yaml
deprecated:
  message: Split into CP-META-006, CP-META-012 and CP-META-013.
  deprecated_since: "1.2.0"
  replaced_by: [CP-META-006, CP-META-012, CP-META-013]
  available_until: "2.0.0"
```

- A deprecated rule never runs, but stays in its pack and in `Report.rules` (with `deprecated: true` and `replaced_by`), so old suppressions, baselines and configurations still resolve. In SARIF the replacing rules list the old id in `reportingDescriptor.deprecatedIds`.
- Referring to a deprecated id in configuration, a directive, a suppression or a baseline produces CP-ENG-006 naming the replacement; directives and suppressions are applied to the replacing rules (identity recomputed as in section 12).
- After `available_until` the rule is removed from its pack and its id is listed below as retired. A retired id is never reused; referring to it is still CP-ENG-006, not a configuration error.
- `replaced_by` ids must exist (tested).

Retired ids: none.

---

## 14. Required fields by entry type (CP-SYN-004)

`bibtex.required_fields` uses the data model of the detected backend (`data_model: auto`: `ctx.backend`; `biber` means biblatex). `A/B` means one of them; `A+B` both. Values inherited through `crossref`/`xdata` count as present. Entry type aliases are resolved first. The tables are module constants of `core.rules.checks.bibtex`, versioned with the check; sources: `btxdoc` (Patashnik, BibTeXing, 1988) and the biblatex manual, section 2.1.1 (data model `blx-dm.def`).

| bibtex type | Required |
|---|---|
| `article` | author, title, journal, year |
| `book` | author/editor, title, publisher, year |
| `booklet` | title |
| `inbook` | author/editor, title, chapter/pages, publisher, year |
| `incollection` | author, title, booktitle, publisher, year |
| `inproceedings`, `conference` | author, title, booktitle, year |
| `manual` | title |
| `mastersthesis` | author, title, school, year |
| `misc` | none |
| `phdthesis` | author, title, school, year |
| `proceedings` | title, year |
| `techreport` | author, title, institution, year |
| `unpublished` | author, title, note |

| biblatex type | Required |
|---|---|
| `article` | author, title, journaltitle/journal, date/year |
| `book`, `mvbook` | author, title, date/year |
| `inbook`, `bookinbook`, `suppbook` | author, title, booktitle, date/year |
| `booklet` | author/editor, title, date/year |
| `collection`, `mvcollection` | editor, title, date/year |
| `incollection`, `suppcollection` | author, title, booktitle, date/year |
| `dataset`, `manual`, `misc`, `software` | author/editor, title, date/year |
| `online` | author/editor, title, date/year, doi/eprint/url |
| `patent` | author, title, number, date/year |
| `periodical` | editor, title, date/year |
| `proceedings`, `mvproceedings` | title, date/year |
| `inproceedings` | author, title, booktitle, date/year |
| `report` | author, title, type, institution, date/year |
| `thesis` | author, title, type, institution, date/year |
| `unpublished` | author, title, date/year |

Missing *recommended* or *optional* fields that the matched record can supply are metadata findings (CP-META-006, -007, -012, -013), not syntax errors.

---

## 15. Rule catalogue

The complete built-in catalogue, version 1.1.0 (98 rules). Columns:

- **Inputs**: applicable formats (`bib` = bibtex, `bib(latex)` = biblatex, `tex` = latex, `bbl`, `pdf`, `text` = plain-text reference lists; `all` = all six), then the facts and checks the conditions read.
- **Styles**: `all`, or the `ctx` style facts required by the preconditions.
- **Evidence required**: the `required_evidence` (`any[f]` = at least one lineage found with attribute `f`); `verdict` = the coverage rules of the verification result; `signal` = the signal's own evidence; `-` = the input alone.
- **Correction**: the correction kind (section 6).

Every rule has at least one positive and one negative fixture test in the implementation phase; this table and the YAML packs are kept equal by `tests/test_builtin_rules.py`.

<!-- catalogue:begin -->
| Id | Title (`name`) | Category | Scope | Severity | Inputs | Styles | Evidence required | Correction |
|---|---|---|---|---|---|---|---|---|
| CP-SYN-001 | Unparseable block (`unparseable-block`) | bibtex-syntax | document | error | bib, bib(latex); stage `bibtex.failed_block` | all | - | none |
| CP-SYN-002 | Duplicate citation key (`duplicate-citation-key`) | bibtex-syntax | entry | error | bib, bib(latex); `entry.logical_key` (`#n` suffix) | all | - | suggest |
| CP-SYN-003 | Duplicate field in an entry (`duplicate-field`) | bibtex-syntax | entry | warning | bib, bib(latex); `bibtex.duplicate_fields` | all | - | none |
| CP-SYN-004 | Required field missing for the entry type (`missing-required-field`) | bibtex-syntax | entry | error | bib, bib(latex); `bibtex.required_fields` (section 14) | all | - | none |
| CP-SYN-005 | Unbalanced braces or quotes (`unbalanced-braces`) | bibtex-syntax | entry | error | bib, bib(latex); `bibtex.brace_balance` | all | - | none |
| CP-SYN-006 | Undefined @string macro (`undefined-string-macro`) | bibtex-syntax | entry | error | bib, bib(latex); `bibtex.undefined_macro` | all | - | none |
| CP-SYN-007 | crossref/xref/xdata target missing (`missing-crossref-target`) | bibtex-syntax | entry | error | bib, bib(latex); `entry.unresolved_parents` | all | - | none |
| CP-SYN-008 | Non-standard month (`nonstandard-month`) | bibtex-syntax | entry | info | bib, bib(latex); `bibtex.month_format` | all | - | requires-approval |
| CP-SYN-009 | Invalid page range (`invalid-page-range`) | bibtex-syntax | entry | warning | bib, bib(latex); `bibtex.page_range_valid` | all | - | none |
| CP-SYN-010 | Unknown entry type for the backend (`unknown-entry-type`) | bibtex-syntax | entry | warning | bib, bib(latex); `bibtex.known_type` | all | - | none |
| CP-SYN-011 | Malformed year (`malformed-year`) | bibtex-syntax | entry | warning | bib, bib(latex); `entry.fields.year` | all | - | none |
| CP-SYN-012 | Unsafe characters in citation key (`invalid-key-characters`) | bibtex-syntax | entry | warning | bib, bib(latex); `bibtex.key_charset` | all | - | none |
| CP-SYN-013 | Raw non-ASCII with 8-bit bibtex (`raw-non-ascii-for-bibtex`) | bibtex-syntax | entry | info | bib; `bibtex.non_ascii_for_bibtex` | backend=bibtex | - | suggest |
| CP-SYN-014 | Malformed name list (`malformed-name-list`) | bibtex-syntax | entry | error | bib, bib(latex); `bibtex.name_list_syntax` | all | - | none |
| CP-SYN-015 | Empty field (`empty-field`) | bibtex-syntax | entry | info | bib, bib(latex); `bibtex.empty_field` | all | - | none |
| CP-SYN-016 | Unescaped LaTeX special character (`unescaped-special-character`) | bibtex-syntax | entry | warning | bib, bib(latex); `bibtex.unescaped_special` | all | - | none |
| CP-INT-001 | Likely fabricated (`likely-fabricated`) | reference-integrity | entry | error | all; `entry.verdict` = LIKELY_FABRICATED | all | verdict | none |
| CP-INT-002 | Identifier points to another work (`identifier-points-elsewhere`) | reference-integrity | entry | error | all; `entry.verdict` = ID_POINTS_ELSEWHERE | all | verdict | requires-approval |
| CP-INT-003 | Identifiers conflict (`identifier-conflict`) | reference-integrity | entry | error | all; `entry.verdict` = IDENTIFIER_CONFLICT | all | verdict | none |
| CP-INT-004 | Hybrid reference suspected (`hybrid-reference-suspected`) | reference-integrity | entry | warning | all; `entry.verdict` = HYBRID_SUSPECTED | all | verdict | none |
| CP-INT-005 | Ambiguous identity (`ambiguous-identity`) | reference-integrity | entry | warning | all; `entry.verdict` = AMBIGUOUS | all | verdict | none |
| CP-INT-006 | Unverified, not an accusation (`unverified-reference`) | reference-integrity | entry | info | all; `entry.verdict` = UNVERIFIED | all | verdict | none |
| CP-INT-007 | Unresolved, insufficient coverage (`unresolved-insufficient-coverage`) | reference-integrity | entry | info | all; `entry.verdict` = UNRESOLVED | all | verdict | none |
| CP-INT-008 | DOI syntax invalid (`doi-syntax-invalid`) | reference-integrity | entry | error | all; `identifiers.doi_syntax` | all | - | requires-approval |
| CP-INT-009 | ISBN/ISSN check digit invalid (`identifier-checksum-invalid`) | reference-integrity | entry | warning | all; `identifiers.checksum` | all | - | none |
| CP-INT-010 | DOI only inside a URL (`doi-only-in-url`) | reference-integrity | entry | info | all; `identifiers.doi_in_url` | all | - | requires-approval |
| CP-INT-011 | DOI not registered (`doi-not-registered`) | reference-integrity | entry | error | all; `entry.signals` has `doi.not_registered` | all | signal (doi_ra, every reading) | none |
| CP-INT-012 | Non-DOI identifier not registered (`identifier-not-registered`) | reference-integrity | entry | error | all; `entry.signals` has `id.not_registered` | all | signal | none |
| CP-INT-013 | arXiv identifier malformed (`arxiv-id-syntax-invalid`) | reference-integrity | entry | warning | all; `identifiers.arxiv_syntax` | all | - | none |
| CP-INT-014 | Not checked against any source (`not-checked`) | reference-integrity | entry | info | all; `entry.verdict` = NOT_CHECKED | all | verdict | none |
| CP-INT-015 | DOI prefix does not fit the venue (`doi-prefix-venue-mismatch`) | reference-integrity | entry | info | all; `entry.signals` has `internal.doi_prefix_venue_mismatch` | all | signal | none |
| CP-META-001 | Metadata mismatch verdict (`metadata-mismatch`) | metadata-accuracy | entry | warning | all; `entry.verdict` = METADATA_MISMATCH | all | verdict | none |
| CP-META-002 | Title differs (`title-mismatch`) | metadata-accuracy | entry | warning | all; `metadata.field_differs` title | all | any[title] | requires-approval |
| CP-META-003 | Author family names differ (`author-mismatch`) | metadata-accuracy | entry | warning | all; `metadata.author_families_match` | all | any[author_families] | suggest |
| CP-META-004 | Year differs (`year-mismatch`) | metadata-accuracy | entry | warning | all; `metadata.year_differs` | all | any[year] | requires-approval |
| CP-META-005 | Venue written in another form (`venue-form-differs`) | metadata-accuracy | entry | info | all; `metadata.venue_form_differs` | all | any[container_title] | suggest |
| CP-META-006 | Volume missing or differs (`volume-mismatch`) | metadata-accuracy | entry | info | all; `metadata.field_differs` volume | all | any[volume] | auto-safe |
| CP-META-007 | DOI missing, record has one (`doi-missing`) | metadata-accuracy | entry | info | all; `entry.doi`, `evidence.best.doi` (an arXiv DOI only for a preprint, `entry.work_kind`) | all | any[doi] | requires-approval |
| CP-META-008 | Entry type incompatible with work kind (`entry-type-mismatch`) | metadata-accuracy | entry | info | all; `metadata.type_compatible` | all | any[work_kind] | suggest |
| CP-META-009 | Year after the reference date (`year-after-reference-date`) | metadata-accuracy | entry | warning | all; `entry.year` vs `ctx.as_of_year` | all | - | none |
| CP-META-010 | Journal is a different venue (`journal-mismatch`) | metadata-accuracy | entry | warning | all; `metadata.field_differs` journal | all | any[container_title] | requires-approval |
| CP-META-011 | Booktitle is a different venue (`booktitle-mismatch`) | metadata-accuracy | entry | warning | all; `metadata.field_differs` booktitle | all | any[container_title] | requires-approval |
| CP-META-012 | Issue missing or differs (`issue-mismatch`) | metadata-accuracy | entry | info | all; `metadata.field_differs` number | all | any[issue] | auto-safe |
| CP-META-013 | Pages missing or differ (`pages-mismatch`) | metadata-accuracy | entry | info | all; `metadata.field_differs` pages | all | any[pages] | auto-safe |
| CP-META-014 | Author count differs (`author-count-mismatch`) | metadata-accuracy | entry | info | all; `metadata.author_count` | all | any[author_families] | suggest |
| CP-META-015 | Publisher differs (`publisher-mismatch`) | metadata-accuracy | entry | info | all; `metadata.field_differs` publisher | all | any[publisher] | requires-approval |
| CP-DUP-001 | Confirmed duplicate group (`confirmed-duplicate`) | duplicates | group | warning | all; `group.cls` = confirmed | all | - | requires-approval |
| CP-DUP-002 | Probable duplicate group (`probable-duplicate`) | duplicates | group | info | all; `group.cls` = probable | all | - | requires-approval |
| CP-DUP-003 | Non-canonical key cited (`non-canonical-key-cited`) | duplicates | entry | info | bib, bib(latex), tex; `entry.is_canonical`, `entry.cited` | all | - | suggest |
| CP-DUP-004 | Same publication cited under several keys (`duplicate-cited-twice`) | duplicates | group | warning | all; `group.cited_member_count` | all | - | requires-approval |
| CP-DUP-005 | Preprint and published version both present (`preprint-and-published-version-present`) | duplicates | entry | info | all; `duplicates.related_records` preprint_of | all | - | suggest |
| CP-DUP-006 | Conference and extended version both present (`conference-and-extended-version-present`) | duplicates | entry | info | all; `duplicates.related_records` extended_version | all | - | none |
| CP-DUP-007 | Erratum or notice entry present (`erratum-or-notice-entry-present`) | duplicates | entry | info | all; `duplicates.related_records` erratum, retraction_notice | all | - | none |
| CP-DUP-008 | Near duplicate with conflicting identifiers (`near-duplicate-with-conflicting-identifiers`) | duplicates | entry | warning | all; `duplicates.conflicting_near_duplicates` | all | - | none |
| CP-DUP-009 | Shared identifier with different metadata (`shared-identifier-with-different-metadata`) | duplicates | entry | warning | all; `duplicates.shared_identifier_conflicts` | all | - | none |
| CP-CONS-001 | Venue abbreviation mix (`venue-abbreviation-mix`) | citation-consistency | document | info | all; `consistency.venue_abbreviation_mix` | all | - | suggest |
| CP-CONS-002 | Author given-name format mix (`author-format-mix`) | citation-consistency | document | info | all; `consistency.author_format_mix` | all | - | suggest |
| CP-CONS-003 | Title capitalization not brace-protected (`title-capitalization-unprotected`) | citation-consistency | entry | warning | bib, bib(latex); `consistency.title_case_protection` | title_case_transform=sentence | - | requires-approval |
| CP-CONS-004 | Author-year attribution mismatch (`author-year-attribution-mismatch`) | citation-consistency | citation | warning | tex, pdf; `consistency.attribution` | style_class=author-year | - | suggest |
| CP-CONS-005 | Title capitalization mix (`title-capitalization-mix`) | citation-consistency | document | info | all; stage `consistency.title_case_mix` | title_case_transform=as-is | - | suggest |
| CP-CONS-006 | Whole title brace-protected (`title-overprotected`) | citation-consistency | entry | info | bib, bib(latex); `consistency.title_overprotected` | title_case_transform=sentence, title | - | requires-approval |
| CP-CONS-007 | Same venue written differently (`venue-name-variants`) | citation-consistency | document | info | all; stage `consistency.venue_name_variants` | all | - | suggest |
| CP-CONS-008 | Same author written differently (`author-name-variants`) | citation-consistency | document | info | all; stage `consistency.author_name_variants` | all | - | suggest |
| CP-STYLE-001 | Printed reference differs from the style rendering (`rendered-reference-differs`) | style-compliance | entry | warning | bbl, pdf; `style.rendered_diff` | all (style engine) | render evidence | suggest |
| CP-STYLE-002 | Citation order violation (`citation-order-violation`) | style-compliance | citation | warning | tex, pdf; `style.citation_order` | style_class=numeric, reference_order=citation | - | suggest |
| CP-STYLE-003 | Field ignored by the style (`field-ignored-by-style`) | style-compliance | entry | info | bib; `style.unused_field` | .bst ENTRY known | - | none |
| CP-STYLE-004 | Style engine unavailable (`style-engine-unavailable`) | style-compliance | document | info | all; stage `render.unavailable` | all | - | none |
| CP-STYLE-005 | Field form the style mishandles (`style-field-format`) | style-compliance | entry | info | bib, bib(latex); `style.field_format` (`et_al_literal`, `doi_resolver_prefix`) | all | - | suggest |
| CP-STYLE-006 | Numbering gap in the reference list (`reference-numbering-gap`) | style-compliance | document | warning | bbl, tex, pdf; stage `consistency.numbering_gap` | style_class=numeric | - | none |
| CP-STYLE-007 | Duplicate reference label (`duplicate-reference-label`) | style-compliance | document | error | bbl, tex, pdf; stage `consistency.duplicate_label` | all | - | none |
| CP-STYLE-008 | Reference list not in the style's order (`reference-list-not-sorted`) | style-compliance | document | warning | bbl, tex, pdf; stage `consistency.sort_order` | reference_order=alphabetical | - | none |
| CP-STYLE-009 | Unsorted numeric citation group (`unsorted-citation-group`) | style-compliance | citation | info | tex, pdf; `citation.labels_sorted` | style_class=numeric | - | suggest |
| CP-STYLE-010 | Style warned about the entry (`style-engine-warning`) | style-compliance | entry | warning | bib, bib(latex); `style.engine_warnings` | all (style engine) | render evidence | none |
| CP-STYLE-011 | Style rendering failed (`style-render-failed`) | style-compliance | document | warning | all; stage `render.error` | all | render evidence | none |
| CP-STAT-001 | Retracted work cited (`retracted-work-cited`) | publication-status | entry | error | all; `entry.retraction_status` retracted, partially_retracted | all | retraction report | none |
| CP-STAT-002 | Expression of concern (`expression-of-concern`) | publication-status | entry | warning | all; `entry.retraction_status` expression_of_concern | all | retraction report | none |
| CP-STAT-003 | Preprint superseded by a published version (`preprint-superseded`) | publication-status | entry | info | all; `status.superseded_preprint` | all | relation evidence | suggest |
| CP-STAT-004 | Withdrawn or removed work cited (`withdrawn-work-cited`) | publication-status | entry | error | all; `entry.retraction_status` withdrawn, removed | all | retraction report | none |
| CP-STAT-005 | Corrected work cited (`corrected-work-cited`) | publication-status | entry | info | all; `entry.retraction_status` corrected | all | retraction report | none |
| CP-STAT-006 | Retraction status ambiguous (`retraction-status-ambiguous`) | publication-status | entry | info | all; `entry.retraction_status` ambiguous | all | retraction report | none |
| CP-STAT-007 | Notice cited instead of the work (`notice-cited-instead-of-work`) | publication-status | entry | warning | all; `evidence.best.work_kind` = notice, not `status.title_names_notice` | all | any[work_kind] | none |
| CP-STAT-008 | Reinstated work cited (`reinstated-work-cited`) | publication-status | entry | info | all; `entry.retraction_status` reinstated | all | retraction report | none |
| CP-COV-001 | Cited reference missing from the bibliography (`cited-reference-missing`) | manuscript-coverage | citation | error | tex, pdf; `coverage.unresolved_keys` | all | - | suggest |
| CP-COV-002 | Reference never cited (`uncited-reference`) | manuscript-coverage | entry | warning | all; `coverage.citations_detectable`, `entry.cited` | all | - | suggest |
| CP-COV-003 | No citations detected in the manuscript (`no-citations-detected`) | manuscript-coverage | document | warning | tex, pdf; stage `coverage.no_citations` | all | - | none |
| CP-EXT-001 | Extraction confidence below HIGH (`low-confidence-extraction`) | extraction-uncertainty | entry | info | bbl, tex, pdf, text; `extraction.low_confidence` | all | - | none |
| CP-EXT-002 | Identity from printed label only (`label-only-identity`) | extraction-uncertainty | entry | info | bbl, tex, pdf, text; `entry.logical_key` (`label:`) | all | - | none |
| CP-EXT-003 | hyperref anchors disagree with the extraction (`hyperref-anchor-disagreement`) | extraction-uncertainty | document | warning | pdf; stage `extract.anchor_mismatch` | all | - | none |
| CP-EXT-004 | Plain-text reference not read reliably (`unreadable-reference`) | extraction-uncertainty | entry | warning | text; `extraction.read_tier` unreadable | all | - | none |
| CP-EXT-005 | Checked through the identifier only (`identifier-only-check`) | extraction-uncertainty | entry | info | text; `extraction.read_tier` identifier_only | all | - | none |
| CP-EXT-006 | Reference list not split reliably (`list-segmentation-uncertain`) | extraction-uncertainty | document | warning | text; stage `extract.segmentation_uncertain` | all | - | none |
| CP-EXT-007 | Text not read as references (`document-content-ignored`) | extraction-uncertainty | document | info | text; stage `extract.content_ignored` | all | - | none |
| CP-ENG-001 | Suppression without justification (`suppression-without-justification`) | engine-diagnostics | document | warning | all; stage `engine.suppression_unjustified` | all | - | none |
| CP-ENG-002 | Unused suppression (`unused-suppression`) | engine-diagnostics | document | info | all; stage `engine.suppression_unused` | all | - | none |
| CP-ENG-003 | Orphaned approval (`orphaned-approval`) | engine-diagnostics | document | info | all; stage `engine.approval_orphaned` | all | - | none |
| CP-ENG-004 | Replay environment differs (`replay-environment-differs`) | engine-diagnostics | document | warning | all; stage `engine.replay_differs` | all | - | none |
| CP-ENG-005 | Suppression expired (`suppression-expired`) | engine-diagnostics | document | info | all; stage `engine.suppression_expired` | all | - | none |
| CP-ENG-006 | Deprecated rule referenced (`deprecated-rule-configured`) | engine-diagnostics | document | info | all; stage `engine.deprecated_rule` | all | - | none |
| CP-ENG-007 | Provider unavailable (`provider-unavailable`) | engine-diagnostics | document | info | all; stage `engine.provider_unavailable` | all | - | none |
<!-- catalogue:end -->

Notes on the catalogue:

- **Graded integrity.** CP-INT-001 is the only rule that states a reference is probably fabricated, and it reads only the verdict, which can be `LIKELY_FABRICATED` only under the conditions of VERIFICATION_PROTOCOL.md (never from "search found nothing" alone, never for work kinds with fewer than two relevant registries, never with insufficient reachable coverage). CP-INT-006 (UNVERIFIED) and CP-INT-007 (UNRESOLVED) are `info` and their messages say explicitly that they are not evidence of fabrication.
- **Metadata per field.** Field rules fire only against a MATCH (`evidence.best.decision = match`) and only when a provider returned the compared attribute; an `unavailable` provider makes them not evaluable. Identity fields (title, authors, year, DOI, type) are never auto-safe.
- **Duplicates by class.** `confirmed` and `probable` groups are CP-DUP-001/002; related publications (`preprint_of`, `extended_version`, `erratum`, `retraction_notice`) are CP-DUP-005..007 and CP-STAT-003; `unrelated` produces no finding, except CP-DUP-008 when the pair was separated only by a cannot-link identifier conflict and CP-DUP-009 when two entries share an identifier that their titles and authors contradict (such a pair is never grouped and no key is migrated). Identical citation keys are CP-SYN-002. Group corrections (canonical entry, consolidation, key migration) always need approval.
- **Style compliance** compares against the output of the official style run in the sandbox (bibtex `.bst`) or a CSL engine (pandoc citeproc, citeproc-py with documented known-gap suppression). The render evidence records the engine name and version; a missing engine is CP-STYLE-004, never a fabricated comparison.

---

## 16. Traceability to SPEC.md

| SPEC.md requirement | Rules |
|---|---|
| Rule defines id, description, category, preconditions, conditions, severity, required evidence, correction policy, formats, styles | sections 2, 6, 7 (`Rule` model) |
| Separate integrity, metadata, syntax, formatting, manuscript consistency rules | section 9 categories |
| BibTeX syntax | CP-SYN-001..016 |
| Missing required fields by entry type | CP-SYN-004 (section 14) |
| DOI format / DOI not registered / ID points elsewhere / identifier conflict | CP-INT-008, CP-INT-011, CP-INT-002, CP-INT-003 (also CP-INT-009, -010, -012, -013, -015) |
| Hybrid / ambiguous / unresolved / unverified / likely fabricated | CP-INT-004, -005, -007, -006, -001 (CP-INT-014 not checked) |
| Metadata mismatches per field | CP-META-001..015 |
| Retraction, withdrawal, expression of concern, correction | CP-STAT-001, -004, -002, -005 (also -006, -007, -008) |
| Preprint superseded by a published version | CP-STAT-003, CP-DUP-005 |
| Duplicates by class (identical keys, confirmed, probable, related) | CP-SYN-002, CP-DUP-001..008 |
| Missing references / uncited entries | CP-COV-001, CP-COV-002 (CP-COV-003) |
| Citation ordering for numeric styles / numbering gaps | CP-STYLE-002, CP-STYLE-009 / CP-STYLE-006, CP-STYLE-007, CP-STYLE-008 |
| Inconsistent abbreviations | CP-CONS-001, CP-CONS-007, CP-META-005 |
| Inconsistent author formatting | CP-CONS-002, CP-CONS-008 |
| Title capitalization issues / brace protection | CP-CONS-003, CP-CONS-005, CP-CONS-006 |
| Author or year attribution mismatches | CP-CONS-004 |
| Style compliance diffs (rendered vs extracted) | CP-STYLE-001, CP-STYLE-003, CP-STYLE-005, CP-STYLE-010, CP-STYLE-011, CP-STYLE-004 |
| Explicit extraction uncertainty | CP-EXT-001..007 |
| Suppression with justification, baselines, regression, dry-run, severity thresholds | sections 8, 11, 12; CP-ENG-001, -002, -005, -006 |
| Stable rule identifiers, fingerprints | sections 9, 10, 13 |

---

## 17. Changes from the 1.0.0 draft of this document

Nothing had been released, so these are corrections, not deprecations:

- Category slugs, the `compare` operator, value kinds, path resolution (unresolvable), the four correction kinds, `CheckInput`, `CheckSpec.message_args` and the stage-finding codes were added (contract changes listed in `model/rules.py`, `model/rules_context.py`, `core/rules/registry.py`).
- CP-ENG-003 is the orphaned approval (as `model/correction.py` already stated) and CP-ENG-004 the replay difference; the draft had them swapped.
- CP-SYN-001 is document scope (a failed block is not an entry). CP-META-006 covers volume only; issue and pages are CP-META-012 and CP-META-013, so that each has its own auto-safe policy. CP-META-005 is "same venue, other form"; a different venue is CP-META-010/011. CP-STAT-002 covers expressions of concern only; corrections are CP-STAT-005. CP-STYLE-002 is citation scope (one finding per out-of-order citation, with its page). CP-STYLE-001 uses a check instead of a `similarity` over a number.
