# 10 — Static-analysis conventions, SARIF 2.1.0 output, and a declarative YAML rule engine

*CiteProof research note. Written 2026-12-11. Everything in the runtime described here is deterministic and rule-based (no ML).*

**Evidence tags:** `[VERIFIED-LIVE]` means I ran it in this session and the output is quoted. `[VERIFIED-DOCS <url>]` means I read it in current official documentation or the spec text. `[UNVERIFIED]` means it is my own belief or design choice and still needs a check.

**Environment used for every live result** `[VERIFIED-LIVE]`: Python 3.12.15 (uv venv). Packages: jsonschema 4.26.0, referencing 0.37.0, pydantic 2.14.4 (pydantic-core 2.50.5), PyYAML 6.0.4, ruamel.yaml 0.19.1, json-logic-qubit 0.9.1, cel-python 0.5.0 (which brings in lark 1.3.1, google-re2 1.1.20261208, pendulum 3.3.0 and jmespath 1.1.0), poppler pdftotext 26.01.0, TeX Live 2026 bibtex.
The full prototype source is in the appendix, so this note is self-contained.

---

## 0. Decisions (TL;DR)

| Topic | Decision | Why (short) |
|---|---|---|
| Output formats | Use a native JSON report as the internal model. Export to **SARIF 2.1.0**, plus text and ESLint-style "stylish" output. | SARIF is the OASIS standard. GitHub code scanning, VS Code SARIF viewers and many CI tools ingest it. |
| Rule metadata | Follow ESLint `meta` and SonarQube conventions: `id`, `name`, `type/category`, `severity`, `docs/help_uri`, `fixable` (here `correction_policy`), `schema` (here the params models), `deprecated` (here a DeprecatedInfo-like object), `tags`, `version`. | These are familiar to users and map 1:1 to SARIF `reportingDescriptor`. |
| Severity vocabulary | Users set `off / info / warning / error`, mapped to SARIF `none / note / warning / error`. ESLint aliases `0/1/2` and `"warn"` are accepted **only at the CLI or config layer** and normalised before validation. | SARIF `level` enum and ESLint config semantics. The exit code is non-zero only on `error`. |
| Condition language | Use a **custom small AST with a fixed operator whitelist**: `exists, equals, matches (RE2), in_list, similarity, check, all/any/not`. It uses Kleene three-valued logic. | It is deterministic, cannot escape into Python, has explicit missing-data semantics, and was the fastest measured option (4.1 µs vs 9.4 µs for JSONLogic and 239 µs for CEL). See §5. |
| Escape hatch | Use `check: {name, params}`. This dispatches to a registry of named, versioned, pure Python functions whose params are validated by pydantic. Unknown names are rejected **at load time**. | Some checks cannot be expressed declaratively (page ranges, year plausibility, name parsing, ISSN checksums). |
| YAML loader | **ruamel.yaml** (`YAML(typ="rt")`). | It parses YAML 1.2, so `no` and `on` stay strings. Duplicate keys are an error. It gives line and column for every key and item, so errors can be reported as `file:line:col`. All of this was measured (§6). |
| Rule validation | **pydantic v2** models are authoritative, using a callable `Discriminator` so error paths are clean. A JSON Schema is exported from the same models for editors and CI. | One source of truth. Errors map back to YAML line and column. |
| Regex engine | Use **google-re2** for every rule-supplied pattern. | It runs in linear time and rejects backreferences. Measured: `^(a+)+$` on 26×"a"+"b" took 3.15 s with `re` and 0.0001 s with `re2`. |
| Fingerprints | `partialFingerprints` has two keys: `citeproofIdentity/v1` = H(rule, key, field, occurrence) and `citeproofValue/v1` = H(identity, H(normalised original value)). | Baseline matching then yields SARIF `new / unchanged / updated / absent`. Moving an entry within the file does not change either key (measured). |
| Suppressions | Inline directive `citeproof-disable-next-entry RULE[,RULE] -- justification` (BibTeX ignores it, measured), plus an external suppression file. A missing justification is itself a finding. So is an unused directive. | Mirrors ESLint `-- description` and `reportUnusedDisableDirectives`. Maps to SARIF `suppressions[].kind = inSource / external`. |
| Metrics docs | Use a template derived from the ISO/IEC 25024 concepts of QM, QME, measurement function and target entity, with an explicit numerator, denominator and missing-data policy. | §9. |

---

## 1. ESLint conventions worth copying

### 1.1 Rule `meta` `[VERIFIED-DOCS https://eslint.org/docs/latest/extend/custom-rules]`
- **`type`** is one of `"problem"`, `"suggestion"` or `"layout"`. The CLI `--fix-type` option filters on it.
- **`docs`** has `description` (a short description), `recommended` (whether the rule is enabled in the `recommended` config of `@eslint/js`) and `url` (the URL of the full documentation). The `frozen` and `dialects` fields also exist. `docs` is optional for custom rules and required for core rules.
- **`fixable`** is `"code"` or `"whitespace"`. It is mandatory for fixable rules and omitted otherwise. `hasSuggestions: true` is mandatory when a rule returns suggestions. ESLint keeps *fixes*, which are applied automatically, separate from *suggestions*, which need a human. CiteProof's `correction_policy.mode: suggest | autofix` mirrors this split.
- **`schema`** is `object | array | false` and is mandatory when the rule has options. **`defaultOptions`** are merged recursively under user options.
- **`messages`** with `messageId` keep message text stable and testable.
- **`deprecated`** is `boolean | DeprecatedInfo`. The old top-level `replacedBy` is itself deprecated.

### 1.2 Rule deprecation `[VERIFIED-DOCS https://eslint.org/docs/latest/extend/rule-deprecation]`
`DeprecatedInfo` fields, all optional:
- `message`
- `url`
- `replacedBy: ReplacedByInfo[]`. An empty array means there is explicitly no replacement.
- `deprecatedSince`
- `availableUntil: string | null`

`ReplacedByInfo` has `message`, `url`, `plugin: ExternalSpecifier` and `rule: ExternalSpecifier`. `ExternalSpecifier` has `name` and `url`.
**CiteProof adoption:** rule `deprecated: {message, deprecated_since, replaced_by[], available_until}`. A deprecated rule **never runs**, but its ID stays registered so that old suppressions and baselines still resolve. In SARIF the replacing rule lists the old ID in `reportingDescriptor.deprecatedIds`; that property exists in the schema `[VERIFIED-LIVE]` and the prototype emits `"deprecatedIds": ["CP-META-099"]` on CP-META-001. **Rule IDs are never reused.**

### 1.3 Severity configuration and disable comments `[VERIFIED-DOCS https://eslint.org/docs/latest/use/configure/rules]`
- Severity values are `"off"`/`0`, `"warn"`/`1` (no effect on the exit code) and `"error"`/`2` (exit code 1). Options use array form: `["error", {...}]`. In a later config object, a bare severity overrides only the severity and keeps earlier options. Inline config has the highest priority.
- Disable comments:
  - Block form: `/* eslint-disable */ … /* eslint-enable */`, optionally with rule lists.
  - File level: `/* eslint-disable */` at the top of the file.
  - Line level: `// eslint-disable-line`.
  - Next line: `// eslint-disable-next-line rule-a, rule-b`.
  - Plugin rules are written as `plugin/rule`.
- A **justification** follows the directive after two or more dashes: `-- reason`.
- `linterOptions.noInlineConfig` (`--no-inline-config`) disables all inline comments. `linterOptions.reportUnusedDisableDirectives` defaults to `"warn"`. `reportUnusedInlineConfigs` defaults to `"off"`.

**CiteProof adoption.** BibTeX has no comment syntax inside entries, but bibtex ignores text between entries; verified in §8.1. So directives live on their own line before an entry:
```
citeproof-disable-next-entry CP-META-004 -- Accepted 2031 preprint; confirmed with editor.
citeproof-disable-file CP-STYLE-005 -- Venue requires URL-form DOIs.
```
For LaTeX `.tex` and `.bbl` files the same text follows `%`. Policy:
1. A directive **without** a justification is ignored and reported as `CP-SUPP-001`.
2. A directive that matches nothing is reported as `CP-SUPP-002`, in the spirit of ESLint `reportUnusedDisableDirectives`.
3. `--no-inline-suppressions` turns all directives off, mirroring `noInlineConfig`.

---

## 2. SonarQube issue model (for quality gates and new-code baselines)

`[VERIFIED-DOCS https://docs.sonarsource.com/sonarqube-server/latest/user-guide/rules/overview/]` and `[VERIFIED-DOCS https://docs.sonarsource.com/sonarqube-server/latest/user-guide/rules/software-qualities/]`:
- SonarQube has two modes.
  - **MQR (Multi-Quality Rule) mode:** each rule maps to one or more *software qualities* (Security, Reliability, Maintainability). Each mapping has a severity of Blocker, High, Medium, Low or Info.
  - **Standard Experience:** rule *types* are Bug, Vulnerability, Code Smell and Security Hotspot ("Security Hotspots are being phased out"). Severities are Blocker, Critical, Major, Minor and Info.
  - Mapping between them: Blocker→Blocker, Critical→High, Major→Medium, Minor→Low.
- Issue statuses include **Accepted** (fix later) and **False positive**. A new issue is assigned to the last committer on the line `[VERIFIED-DOCS https://docs.sonarsource.com/sonarqube-server/latest/user-guide/issues/introduction/]`.
- **Effort / technical debt:**
  - `sqale_index` ("A measure of effort to fix all code smells"; 8-hour days).
  - `sqale_debt_ratio = technical debt / (cost to develop one line × lines)`, with a default of 30 min per line.
  - Maintainability rating A ≤ 5 %, B < 10 %, C < 20 %, D < 50 %, E ≥ 50 % `[VERIFIED-DOCS https://docs.sonarsource.com/sonarqube-server/latest/user-guide/code-metrics/metrics-definition/]`.
  - Per-rule remediation-effort fields (constant or linear) exist in SonarQube's rule model `[UNVERIFIED — not on the pages fetched]`.
- **Quality gate:** "a set of conditions against which the code is measured". Each condition applies to new code or to overall code. The default "Sonar way" gate on new code requires:
  - no new issues;
  - all new hotspots reviewed;
  - coverage ≥ 80.0 %;
  - duplication ≤ 3.0 %.

  A **fudge factor** ignores the coverage and duplication conditions until there are at least 20 new lines `[VERIFIED-DOCS https://docs.sonarsource.com/sonarqube-server/latest/quality-standards-administration/managing-quality-gates/introduction-to-quality-gates/]`.
- **New-code definitions:** "Previous version" (the default), "Number of days" (default 30, max 90), "Specific analysis" (branch level only) and "Reference branch" `[VERIFIED-DOCS https://docs.sonarsource.com/sonarqube-server/latest/project-administration/clean-as-you-code-settings/defining-new-code/]`.

**CiteProof adoption (design, `[UNVERIFIED]` as a product decision):**
- One rule has one `category` (metadata, existence, style, duplicate, consistency, format) and one severity. Three axes like MQR's would be overkill for bibliographies.
- Optional `effort_minutes` per rule could estimate "fix time" for a report.
- Quality gate for bibliographies, `citeproof.gate.yaml`:
  - `new_error_findings == 0`
  - `suspected_fabricated == 0` (overall, not only new)
  - `doi_coverage_new >= 0.9`
  - `unverifiable_ratio <= 0.05`

  A fudge factor, e.g. ratio conditions ignored when fewer than 5 new entries, avoids failing a gate on one bad entry in a two-entry diff.
- New-code definition: **reference bibliography**. A baseline file stored in the repository is the natural analogue of SonarQube's "Reference branch" (§8).

---

## 3. SARIF 2.1.0

### 3.1 Schema and minimal valid log `[VERIFIED-LIVE]`
I downloaded the official schema from `https://docs.oasis-open.org/sarif/sarif/v2.1.0/errata01/os/schemas/sarif-schema-2.1.0.json`. It is 112,768 bytes. `"$schema": "http://json-schema.org/draft-04/schema#"`, so validate with **`Draft4Validator`**. Top-level `required = ['runs', 'version']`, and `version` has `enum: ['2.1.0']`.

The smallest log that validates:
```json
{"version":"2.1.0","runs":[]}
```
The smallest *useful* log that validates:
```json
{"version":"2.1.0",
 "$schema":"https://docs.oasis-open.org/sarif/sarif/v2.1.0/errata01/os/schemas/sarif-schema-2.1.0.json",
 "runs":[{"tool":{"driver":{"name":"CiteProof"}},"results":[]}]}
```
Required properties found in the schema `[VERIFIED-LIVE]`:
- `run`: `tool`
- `toolComponent`: `name`
- `reportingDescriptor`: `id`
- `result`: `message` only. `ruleId` is optional in the schema.
- `suppression`: `kind`
- `fix`: `artifactChanges`
- `artifactChange`: `artifactLocation`, `replacements`
- `replacement`: `deletedRegion`

Enumerations:
- `result.level`: `none | note | warning | error` (default `warning`)
- `result.kind`: `notApplicable | pass | fail | review | open | informational` (default `fail`)
- `baselineState`: `new | unchanged | updated | absent`
- `suppression.kind`: `inSource | external`
- `suppression.status`: `accepted | underReview | rejected`
- `run.columnKind`: `utf16CodeUnits | unicodeCodePoints`

`region.startColumn` has `minimum: 1`. `propertyBag.tags` must be unique strings.

### 3.2 Validation script (ran as shown)
```python
"""Validate SARIF logs against the official OASIS 2.1.0 schema (draft-04)."""
import copy, json, sys
from jsonschema import Draft4Validator
schema = json.load(open(sys.argv[1]))
Draft4Validator.check_schema(schema)
v = Draft4Validator(schema)
for path in sys.argv[2:]:
    log = json.load(open(path))
    errs = sorted(v.iter_errors(log), key=lambda e: list(e.absolute_path))
    print(f"{path}: {'VALID' if not errs else f'{len(errs)} errors'}")
    for e in errs[:5]: print("   ", "/".join(map(str, e.absolute_path)), "->", e.message[:120])
# negative tests on the last log
base = json.load(open(sys.argv[-1]))
def mutate(name, fn):
    l = copy.deepcopy(base); fn(l)
    errs = list(v.iter_errors(l))
    print(f"NEG {name:38}: {len(errs)} error(s); first: {errs[0].message[:90] if errs else '-'}")
r0 = lambda l: l["runs"][0]["results"][0]
mutate("version 2.0.0", lambda l: l.__setitem__("version", "2.0.0"))
mutate("result without message", lambda l: r0(l).pop("message"))
mutate("level 'warn'", lambda l: r0(l).__setitem__("level", "warn"))
mutate("startColumn 0", lambda l: r0(l)["locations"][0]["physicalLocation"]["region"].__setitem__("startColumn", 0))
mutate("suppression kind 'inline'", lambda l: next(r for r in l["runs"][0]["results"] if r.get("suppressions"))["suppressions"][0].__setitem__("kind", "inline"))
mutate("baselineState 'fixed'", lambda l: r0(l).__setitem__("baselineState", "fixed"))
mutate("partialFingerprints int value", lambda l: r0(l)["partialFingerprints"].__setitem__("x", 1))
mutate("tool.driver without name", lambda l: l["runs"][0]["tool"]["driver"].pop("name"))
mutate("duplicate tags", lambda l: l["runs"][0]["tool"]["driver"]["rules"][0]["properties"].__setitem__("tags", ["a", "a"]))
mutate("unknown top-level prop", lambda l: l.__setitem__("foo", 1))
```
Measured output:
```
out/minimal0.sarif: VALID
out/minimal.sarif: VALID
out/v1.sarif: VALID
out/v2.sarif: VALID
NEG version 2.0.0                         : 1 error(s); first: '2.0.0' is not one of ['2.1.0']
NEG result without message                : 1 error(s); first: 'message' is a required property
NEG level 'warn'                          : 1 error(s); first: 'warn' is not one of ['none', 'note', 'warning', 'error']
NEG startColumn 0                         : 1 error(s); first: 0 is less than the minimum of 1
NEG suppression kind 'inline'             : 1 error(s); first: 'inline' is not one of ['inSource', 'external']
NEG baselineState 'fixed'                 : 1 error(s); first: 'fixed' is not one of ['new', 'unchanged', 'updated', 'absent']
NEG partialFingerprints int value         : 1 error(s); first: 1 is not of type 'string'
NEG tool.driver without name              : 1 error(s); first: 'name' is a required property
NEG duplicate tags                        : 1 error(s); first: ['a', 'a'] has non-unique elements
NEG unknown top-level prop                : 1 error(s); first: Additional properties are not allowed ('foo' was unexpected)
```
Note the ESLint word `warn` is **invalid** in SARIF. That is the reason for the normalisation layer described in §0.

### 3.3 Spec rules that JSON Schema cannot check (important)
I read these in the spec text `[VERIFIED-DOCS https://docs.oasis-open.org/sarif/sarif/v2.1.0/errata01/os/sarif-v2.1.0-errata01-os-complete.html]`:
- **§3.27.23 `suppressions`.**
  - An absent or null value means "suppression information not available".
  - An array, even an empty one, means the information is available. An empty array means not suppressed.
  - "The `suppressions` values for all result objects in theRun SHALL be either all null or all non-null."
- **§3.27.24 `baselineState`.**
  - `new`: detected now, not in the baseline.
  - `unchanged`: in both runs, with no change the tool considers significant.
  - `updated`: in both runs, with a significant change.
  - `absent`: in the baseline, not detected now.
  - "If `baselineState` is present on any result object in theRun, it SHALL be present on every such result object."
  - `run.baselineGuid` identifies the baseline run.
- **§3.27.17 `partialFingerprints`.** Values are strings. Keys are *versioned hierarchical strings* such as `prohibitedWordHash/v3`. A result-management system should use the greatest version common to both results. This is why the CiteProof keys end in `/v1`.
- **§3.14.27 `columnKind`.** It SHALL be present when the producer processes text artifacts and results are non-empty. The values are `utf16CodeUnits` and `unicodeCodePoints`. Python string offsets count **code points**, so CiteProof emits `"columnKind": "unicodeCodePoints"`.
- **§3.33.7 `logicalLocation.kind`.**
  - Suggested values for code are function, member, module, namespace, resource, type, returnType, parameter and variable.
  - For XML/HTML: element, attribute, text, comment, processingInstruction, dtd and declaration.
  - The schema description also lists `object`, `array`, `property` and `value` for JSON.
  - Values "MAY be used in other contexts as appropriate".
- **§3.35.2 suppression `kind`.** `inSource` means suppressed by a construct in the artifact itself. `external` means suppressed in an external persistent store.

My first prototype was **schema-valid but not spec-conformant**: it put `suppressions` on 1 of 9 results and `baselineState` on 8 of 9. So CiteProof needs a second validator `[VERIFIED-LIVE]`:
```python
"""SARIF rules that JSON Schema cannot express (all-or-none, ruleIndex consistency, columnKind)."""
import json, sys
for path in sys.argv[1:]:
    log, probs = json.load(open(path)), []
    for run in log["runs"]:
        res, rules = run.get("results", []), run["tool"]["driver"].get("rules", [])
        for prop in ("suppressions", "baselineState"):
            n = sum(prop in r for r in res)
            if 0 < n < len(res): probs.append(f"{prop} present on {n}/{len(res)} results (3.27.23/3.27.24)")
        if res and "columnKind" not in run: probs.append("columnKind missing (3.14.27)")
        for r in res:
            if "ruleIndex" in r and rules[r["ruleIndex"]]["id"] != r["ruleId"]: probs.append(f"ruleIndex mismatch {r['ruleId']}")
    print(path, "OK" if not probs else probs)
```
Before the fix: `out/v2.sarif ['suppressions present on 1/9 results (3.27.23/3.27.24)', 'baselineState present on 8/9 results (3.27.23/3.27.24)']`. After the fix: `out/v1.sarif OK`, `out/v2.sarif OK`.

### 3.4 Logical locations for BibTeX entries (design; spec allows it)
SARIF has no BibTeX vocabulary, so I chose the JSON-ish kinds `[UNVERIFIED — design choice]`:
- An entry is `kind: "object"` with `name` and `fullyQualifiedName` equal to the citation key and `properties: {"bibtex/entryType": ...}`.
- A field is `kind: "property"` with `fullyQualifiedName` `key.field` and `parentIndex` pointing to the entry.

The logical locations are stored once in `run.logicalLocations[]`. Results refer to them by `index` plus `fullyQualifiedName`. For PDF inputs with no stable physical line, results carry the logical location and a `physicalLocation` with page-level info; that design is covered in other notes. Emitted, validated output `[VERIFIED-LIVE]`:
```json
"logicalLocations": [
 {"fullyQualifiedName": "smith2020deep", "index": 0, "kind": "object", "name": "smith2020deep",
  "properties": {"bibtex/entryType": "article"}},
 {"fullyQualifiedName": "vaswani2017", "index": 1, "kind": "object", "name": "vaswani2017",
  "properties": {"bibtex/entryType": "inproceedings"}},
 {"fullyQualifiedName": "vaswani2017.title", "index": 2, "kind": "property", "name": "title", "parentIndex": 1}]
```

### 3.5 A full CiteProof result (emitted by the prototype and validated) `[VERIFIED-LIVE]`
```json
{
 "baselineState": "updated",
 "fixes": [
  {
   "artifactChanges": [
    {
     "artifactLocation": {
      "uri": "refs_v2.bib"
     },
     "replacements": [
      {
       "deletedRegion": {
        "endColumn": 47,
        "endLine": 12,
        "startColumn": 16,
        "startLine": 12
       },
       "insertedContent": {
        "text": "Attention is All you Need"
       }
      }
     ]
    }
   ],
   "description": {
    "text": "suggest: set title from evidence.crossref.title"
   }
  }
 ],
 "level": "error",
 "locations": [
  {
   "logicalLocations": [
    {
     "fullyQualifiedName": "vaswani2017.title",
     "index": 2
    }
   ],
   "physicalLocation": {
    "artifactLocation": {
     "uri": "refs_v2.bib"
    },
    "region": {
     "endColumn": 47,
     "endLine": 12,
     "startColumn": 16,
     "startLine": 12
    }
   }
  }
 ],
 "message": {
  "text": "Title of 'vaswani2017' differs from Crossref (similarity 0.774194 < 0.90)."
 },
 "partialFingerprints": {
  "citeproofIdentity/v1": "0655202cc923372567b3dd771cc8d01f",
  "citeproofValue/v1": "90b875b4656c731017c0d32d097720fd"
 },
 "properties": {
  "citeproof/evidenceSnapshot": "evsnap-2026-12-11T00:00:00Z-demo",
  "citeproof/trace": [
   {
    "metric": "levenshtein_ratio",
    "op": "similarity",
    "score": 0.774194
   }
  ]
 },
 "ruleId": "CP-META-002",
 "ruleIndex": 2,
 "suppressions": []
}
```
The rule descriptor for CP-META-001, including the deprecated-ID mapping:
```json
{
 "defaultConfiguration": {
  "enabled": true,
  "level": "warning"
 },
 "deprecatedIds": [
  "CP-META-099"
 ],
 "fullDescription": {
  "text": "A journal article has no DOI although a registry record with a DOI was found."
 },
 "help": {
  "text": "A journal article has no DOI although a registry record with a DOI was found."
 },
 "helpUri": "https://example.invalid/citeproof/rules/CP-META-001",
 "id": "CP-META-001",
 "name": "missing-doi-journal-article",
 "properties": {
  "citeproof/category": "metadata",
  "citeproof/version": "1.0.0",
  "precision": "high",
  "tags": [
   "completeness",
   "doi",
   "metadata"
  ]
 },
 "shortDescription": {
  "text": "missing doi journal article"
 }
}
```
Notes:
- `fixes[].artifactChanges[].replacements[].deletedRegion` plus `insertedContent.text` is the SARIF form of an ESLint fix. A **missing** field becomes an insertion: a zero-length region, where `startColumn == endColumn` on the line after the entry header. The prototype emits this for CP-META-001.
- **Caveat `[UNVERIFIED]`:** inserting the raw Crossref title loses BibTeX case protection (`{…}`) and LaTeX escaping. The correction module must render values through a BibTeX serializer, not paste strings.
- `properties["citeproof/trace"]` carries the evidence trail: similarity score, check name and version. `run.properties` records `citeproof/rulesSha256` and `citeproof/evidenceSnapshot`, which give provenance for reproducibility.
- No timestamps appear in the output. `invocations[].startTimeUtc` must be optional or off by default, or it breaks byte-identical output.

### 3.6 GitHub code-scanning upload constraints `[VERIFIED-DOCS https://docs.github.com/en/code-security/code-scanning/integrating-with-code-scanning/sarif-support-for-code-scanning]`
- **Limits.**
  - Gzip-compressed file: 10 MB.
  - Runs per file: 20.
  - Results per run: 25,000; only the top 5,000 by severity are included.
  - Rules per run: 25,000.
  - Tool extensions per run: 100.
  - Thread-flow locations per result: 10,000 (1,000 kept).
  - Locations per result: 1,000 (100 kept).
  - Tags per rule: 20 (10 kept).
  - Alerts: 1,000,000.

  If any object exceeds its maximum, "the SARIF file is rejected". The page is internally inconsistent about locations: one place says "up to 10", another says 1,000.
- **Required or used properties.**
  - Rules need `shortDescription.text`, `fullDescription.text` and `help.text`.
  - Results need `message.text`, `locations[]`, `artifactLocation.uri`, `region.startLine`, `startColumn`, `endLine` and `endColumn`.
  - "The empty string is not supported for required properties."
  - `help.markdown` is displayed in preference to `help.text`.
  - `properties.precision` takes very-high, high, medium or low.
  - `properties.problem.severity` takes error, warning or recommendation.
  - `properties.security-severity` is a 0.1–10 score for security rules only.
- **Fingerprints.** "Code scanning only uses the `primaryLocationLineHash`" (example `39fa2ee980eb94b0:1`). If it is missing, `upload-sarif` computes it from source files. If it is missing on an API upload, duplicates may appear. **Consequence:** the `citeproof*/v1` keys are ignored by GitHub. The GitHub exporter should *also* set `primaryLocationLineHash` to `<identity-hash-16hex>:<occurrence>`. Whether GitHub accepts arbitrary hex there is `[UNVERIFIED]`, and it needs a live test on a sandbox repository.
- **Category.** `runAutomationDetails.id` is parsed as `category/run-id`. Everything before the last `/` is the category, for example `"citeproof/bibliography/"`.
- **REST upload** `[VERIFIED-DOCS https://docs.github.com/en/rest/code-scanning/code-scanning#upload-an-analysis-as-sarif-data]`: `POST /repos/{owner}/{repo}/code-scanning/sarifs`.
  - Required body: `commit_sha`, `ref`, and `sarif` (gzip, then Base64: `gzip -c f.sarif | base64 -w0`).
  - Optional: `checkout_uri`, `started_at`, `tool_name`, `validate`.
  - Returns HTTP 413 if the payload is too large.
  - Token scope: `security_events`.
  - Rate limit: 1,000 requests per hour.
- **Suppressions.** GitHub's SARIF page does not mention `suppressions`. A third-party action (advanced-security/dismiss-alerts) exists to turn SARIF suppressions into dismissed alerts, and codeql-action issue #1230 (2022) reported that upload-sarif did not support them. So **do not rely on GitHub honouring `suppressions`** `[UNVERIFIED for current behaviour]`.
- **GitHub export profile** (CiteProof `--sarif-profile github`):
  - drop `baselineState: absent` results, which have no location;
  - ensure every rule has `help.text`;
  - require `endLine` and `endColumn`;
  - cap the results per run at 25,000 by severity;
  - set `primaryLocationLineHash`;
  - make URIs repository-relative.

---

## 4. Why not just `eval` / Python expressions
Rule files are configuration that may come from third parties, such as shared style packs. Any condition language must be **non-Turing-complete, side-effect-free and unable to reach Python objects**. That rules out `eval`, `str.format` on rule-supplied templates (which can reach attributes via `{x.__class__}`) and backtracking regexes on rule-supplied patterns. The prototype therefore uses `string.Template.safe_substitute` for messages, which does no attribute access, and RE2 for patterns.

## 5. Condition language: JSONLogic vs CEL vs custom AST

### 5.1 json-logic-qubit 0.9.1 `[VERIFIED-LIVE]`
- On PyPI the latest release is 0.9.1 (uploaded 2018-08-15, "Development Status :: 4 - Beta"). It is effectively unmaintained.
- **JS-style coercion:** `{"==": [{"var":"fields.year"}, 2017]}` with year `"2017"` returns **True**. That is a determinism and readability hazard.
- Missing variable returns `None`, which is silently falsy; there is no "unknown" state.
- **No regex operator.** It raises `ValueError: Unrecognized operation 'matches'`.
- **`add_operation` mutates a module-global registry.** `len(operations)` became 38 after adding one operation.
- **The `method` operator does `getattr(obj, name)` and calls the result.** `{"method": [{"var":"fields.title"}, "upper"]}` returned `ATTENTION IS ALL YOU NEED`. `{"method": ["abc", "__class__"]}` was evaluated as `str()` and returned `''`. So rules can reach arbitrary Python attributes on data objects. It must be removed with `rm_operation('method')` if this library were ever used.
- Measured speed: 9.4 µs per evaluation for a 3-clause condition.

### 5.2 cel-python 0.5.0 `[VERIFIED-LIVE]` and `[VERIFIED-DOCS https://github.com/cloud-custodian/cel-python]`
- Latest release 0.5.0 (2026-01-31), "Development Status :: 4 - Beta", Apache-2.0, cloud-custodian organisation, about 178 stars. The README notes that type coercion is "not generally done", there is **no static type pre-checking**, and it makes no formal cel-spec conformance claim.
- Dependencies: lark, google-re2, pendulum, jmespath and pyyaml. `matches()` uses **re2** (`evaluation.py: function_matches … re2.search`).
- Semantics are strict, which is good for determinism:
  - `entry.fields.year == 2017` raises `CELEvalError … no matching overload`.
  - Missing key access raises `CELEvalError … no such member in mapping: 'pages'`.
  - `has()` is needed for presence tests.
- I found no wall-clock use in the evaluator. `time.time()` appears only in a docstring. CEL has no `now()`, so timestamps must come from the activation.
- Cost: the first compile took 2.8 ms (Lark grammar). Measured evaluation was **239 µs** for the same 3-clause condition, about 58 times slower than the custom AST. Errors point to positions in an expression string, not to YAML lines.
- Verdict: CEL is a credible, safe and portable *spec*. In Python its only implementation is beta, heavy, and slow for 10⁴–10⁵ entry×rule evaluations. Keep it as a future option: the AST below could be compiled *to* CEL later.

### 5.3 Custom AST (recommended) `[VERIFIED-LIVE]`
- **Whitelisted operators:**
  - `exists`
  - `equals {ref, value|other, normalize}`
  - `matches {ref, pattern}` (RE2, compiled at load time)
  - `in_list {ref, values, normalize}`
  - `similarity {ref, other, metric: levenshtein_ratio|token_jaccard, normalize, gte|lt}`
  - `check {name, params}`
  - `all` / `any` / `not`
- **References** are dotted paths restricted to roots `entry.`, `evidence.` and `ctx.` by regex. There is no indexing, call syntax or arithmetic.
- **Kleene three-valued logic:**
  - A missing operand gives `None` (unknown).
  - `all` is False if any child is False, otherwise None if any is None, otherwise True. `any` is the dual.
  - `not None` is `None`.
  - A finding is emitted **only when the condition is `True`**.
  - A precondition that is not `True` (False or unknown) makes the rule *not applicable* for that entry.
  - These counts feed the metrics' applicability and missing-data accounting (§9).
- `all` and `any` evaluate **all** children, with no short-circuit. The evidence trace is then complete and independent of child order.
- Similarity scores are rounded to 6 decimals before comparing with thresholds, so float noise cannot flip a result across platforms.
- Speed: **4.1 µs per evaluation**. 5,000 entries × 5 rules with 6,464 findings evaluated in **0.48 s**; SARIF serialisation took 0.19 s and produced 6.1 MB. The toy `.bib` reader took 3.46 s, but only because its `line_col` is O(n²); that does not matter for the real parser.

Benchmark (ran as shown, N = 10,000):
```
custom AST : True 4.1 us/eval
json-logic : True 9.4 us/eval
cel-python : True 239.1 us/eval
```

| Criterion | JSONLogic (qubit) | CEL (cel-python) | Custom AST |
|---|---|---|---|
| Deterministic | yes, but JS coercion | yes (strict types) | yes (strict, 6-dp rounding) |
| Escape to host language | **`method` op = getattr** | no | no |
| Missing data | silent `None`→falsy | exception / `has()` | explicit 3-valued |
| Regex | none (must add, global) | RE2 | RE2 |
| Similarity / domain ops | must add (global) | custom functions | first-class |
| YAML line numbers in errors | no | no (string positions) | **yes** (pydantic loc → ruamel lc) |
| Maintenance | 2018, beta | 2026, beta | ours (~400 LOC) |
| Speed (µs/eval) | 9.4 | 239 | **4.1** |

---

## 6. YAML loader: ruamel.yaml (chosen) vs PyYAML `[VERIFIED-LIVE]`
Probe input:
```yaml
id: CP-META-001
severity: warn
severity: error      # duplicate key
country: no
version: 1.10
date: 2026-01-01
on: yes
conditions: {all: [{exists: doi}]}
```
| Behaviour | PyYAML 6.0.4 `safe_load` | ruamel.yaml 0.19.1 `YAML(typ="rt")` |
|---|---|---|
| Duplicate key | **silently last-wins** (`severity: 'error'`) | **`DuplicateKeyError`** with both line numbers |
| `country: no` | `False` (YAML 1.1 "Norway problem") | `'no'` (YAML 1.2) |
| `on: yes` | key `True: True` | `'on': 'yes'` |
| `version: 1.10` | `1.1` (float!) | `1.1` (float!) |
| `date: 2026-01-01` | `datetime.date` | `datetime.date` |
| Line/col | only via `yaml.compose()` node marks | `node.lc.key("conditions") → (6, 0)`, `seq.lc.item(0) → (8, 6)` |

**Decision: ruamel.yaml round-trip loader.** It is YAML 1.2, rejects duplicates, and gives line and column per key and item. It is deterministic: no tags execute code, and `typ="rt"` only builds CommentedMap and CommentedSeq. The `version: 1.10 → 1.1` hazard affects both loaders. It is solved in the schema: `version` must be a **string** matching `^\d+\.\d+\.\d+$`. The loader then reported `bad.yaml:13:3: 0/version: Input should be a valid string`. Pin the ruamel.yaml version, because its API has changed between minor releases `[UNVERIFIED as a general claim]`.

---

## 7. Rule schema, example rule file, check registry

### 7.1 Example rule file (loaded and executed) `[VERIFIED-LIVE]`
```yaml
# CiteProof core rules (prototype). Strings that look like numbers/booleans MUST be quoted.
- id: CP-META-001
  name: missing-doi-journal-article
  description: A journal article has no DOI although a registry record with a DOI was found.
  category: metadata
  severity: warning
  message: "Entry '${key}' (@article) has no doi field; registry evidence suggests '${expected}'."
  preconditions:
    equals: {ref: entry.type, value: article, normalize: casefold}
  conditions:
    all:
      - not: {exists: entry.fields.doi}
      - exists: evidence.crossref.doi
  required_evidence:
    - {source: crossref, fields: [doi]}
  correction_policy: {mode: suggest, field: doi, from_ref: evidence.crossref.doi, requires_agreement: 1}
  applicable_formats: [bibtex, biblatex]
  version: "1.0.0"
  tags: [doi, completeness]
  help_uri: https://example.invalid/citeproof/rules/CP-META-001

- id: CP-META-002
  name: title-mismatch-registry
  description: Title differs substantially from the title recorded by the registry for the same DOI.
  category: metadata
  severity: error
  message: "Title of '${key}' differs from Crossref (similarity ${score} < 0.90)."
  preconditions:
    all:
      - exists: entry.fields.title
      - exists: evidence.crossref.title
  conditions:
    similarity: {ref: entry.fields.title, other: evidence.crossref.title, metric: levenshtein_ratio, lt: 0.90}
  required_evidence:
    - {source: crossref, fields: [title]}
  correction_policy: {mode: suggest, field: title, from_ref: evidence.crossref.title}
  applicable_formats: [bibtex, biblatex, bbl]
  version: "1.1.0"
  tags: [title, accuracy]

- id: CP-FMT-003
  name: invalid-page-range
  description: The pages field is not a single page or an ascending numeric range.
  category: format
  severity: warning
  message: "pages '${value}' of '${key}' is not a valid range."
  preconditions: {exists: entry.fields.pages}
  conditions:
    not:
      check: {name: bibtex.page_range_valid, params: {ref: entry.fields.pages}}
  applicable_formats: [bibtex, biblatex]
  version: "1.0.0"

- id: CP-META-004
  name: implausible-year
  description: Year is not a 4-digit year between 1450 and snapshot year + 1.
  category: consistency
  severity: error
  message: "year '${value}' of '${key}' is implausible."
  preconditions: {exists: entry.fields.year}
  conditions:
    not:
      check: {name: common.year_plausible, params: {ref: entry.fields.year}}
  applicable_formats: [bibtex, biblatex, bbl, pdf]
  version: "1.0.0"

- id: CP-STYLE-005
  name: doi-in-url-field
  description: A DOI resolver URL is placed in the url field instead of the doi field.
  category: style
  severity: info
  message: "'${key}' stores a DOI resolver URL in url; use the doi field."
  conditions:
    all:
      - matches: {ref: entry.fields.url, pattern: '^https?://(dx\.)?doi\.org/'}
      - not: {exists: entry.fields.doi}
  applicable_formats: [bibtex, biblatex]
  applicable_styles: [ieee, acm, "*"]
  version: "1.0.0"

- id: CP-META-099
  name: doi-missing-legacy
  description: Legacy rule kept only so old suppressions and baselines resolve.
  category: metadata
  severity: "off"
  message: "legacy"
  conditions: {not: {exists: entry.fields.doi}}
  applicable_formats: [bibtex]
  version: "0.9.0"
  deprecated:
    message: Superseded by CP-META-001 which requires registry evidence.
    deprecated_since: "0.4.0"
    replaced_by: [CP-META-001]
```
Field semantics:
- **`id`** is permanent (`CP-<AREA>-NNN`) and never reused. **`name`** is the kebab-case human alias, like an ESLint rule name. Both appear in SARIF (`id`, `name`).
- **`category`** goes to SARIF `properties.tags`. **`severity`** is the default level; user config may override it, exactly as in ESLint.
- **`preconditions`** decide *applicability*. False or unknown means the rule is not applicable and the entry is excluded from that rule's denominator. **`conditions`** decide whether there is a *violation*.
- **`required_evidence`** lists which registry sources and fields must be present in the evidence snapshot. In the full engine, if they are missing the rule's result is `not evaluable`. It is never a pass and never a finding.
- **`correction_policy`**:
  - `none` means report only.
  - `suggest` emits a SARIF `fix` but never applies it automatically.
  - `autofix` is allowed only if `requires_agreement` sources agree on the same normalised value.
- **`applicable_formats`** and **`applicable_styles`** filter the rule before evaluation. `"*"` means any style.
- **`version`** is the rule's semver. A bump in the major version changes the identity fingerprint namespace: `/v2`.
- **`deprecated`** is `false` or a `{message, deprecated_since, replaced_by[], available_until}` object (§1.2). **`tags`** are free text, capped at 10 for GitHub.

### 7.2 Engine source: models, AST, registry, evaluator, loader `[VERIFIED-LIVE]`
```python
"""Prototype: declarative YAML rule engine for CiteProof (deterministic, no eval).

- Rule files loaded with ruamel.yaml (YAML 1.2, duplicate keys rejected, line/col kept).
- Rules validated with pydantic v2 (JSON Schema exported from the same models).
- Conditions are a small AST with a fixed operator whitelist; Kleene 3-valued logic
  (True / False / None=unknown) so missing data is explicit, never silently False.
- Escape hatch: {check: {name, params}} dispatches to a registry of named,
  versioned, deterministic Python check functions whose params are themselves validated.
"""
from __future__ import annotations

import hashlib
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Callable, Literal, Optional, Union

import re2  # google-re2: linear-time regex, no backreferences -> no ReDoS
from pydantic import (BaseModel, ConfigDict, Discriminator, Field, Tag, TypeAdapter,
                      ValidationError, model_validator)
from ruamel.yaml import YAML

# --------------------------------------------------------------------------- #
# 1. Condition AST (whitelisted operators only)
# --------------------------------------------------------------------------- #
Ref = Annotated[str, Field(pattern=r"^(entry|evidence|ctx)(\.[A-Za-z0-9_\-]+)+$")]


class _Op(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Exists(_Op):
    exists: Ref


class EqualsArgs(_Op):
    ref: Ref
    value: Union[str, int, bool, None] = None
    other: Optional[Ref] = None       # compare two refs instead of a literal
    normalize: Literal["none", "casefold", "nfkc_casefold"] = "none"


class Equals(_Op):
    equals: EqualsArgs


class MatchesArgs(_Op):
    ref: Ref
    pattern: str                       # RE2 syntax, compiled at load time

    @model_validator(mode="after")
    def _compile(self):
        try:
            re2.compile(self.pattern)  # rejected at load time, never at run time
        except Exception as e:         # re2.error is not a ValueError subclass
            raise ValueError(f"invalid RE2 pattern {self.pattern!r}: {e}") from None
        return self


class Matches(_Op):
    matches: MatchesArgs


class InListArgs(_Op):
    ref: Ref
    values: list[Union[str, int]]
    normalize: Literal["none", "casefold", "nfkc_casefold"] = "none"


class InList(_Op):
    in_list: InListArgs


class SimilarityArgs(_Op):
    ref: Ref
    other: Ref
    metric: Literal["levenshtein_ratio", "token_jaccard"] = "levenshtein_ratio"
    normalize: Literal["none", "casefold", "nfkc_casefold"] = "nfkc_casefold"
    gte: Optional[float] = Field(default=None, ge=0, le=1)
    lt: Optional[float] = Field(default=None, ge=0, le=1)

    @model_validator(mode="after")
    def _one_bound(self):
        if (self.gte is None) == (self.lt is None):
            raise ValueError("exactly one of gte / lt is required")
        return self


class Similarity(_Op):
    similarity: SimilarityArgs


class CheckCall(_Op):
    name: str
    params: dict[str, Any] = {}


class Check(_Op):
    check: CheckCall


class All(_Op):
    all: list["Condition"] = Field(min_length=1)


class Any_(_Op):
    any: list["Condition"] = Field(min_length=1)


class Not(_Op):
    not_: "Condition" = Field(alias="not")


_TAGS = {Exists: "exists", Equals: "equals", Matches: "matches", InList: "in_list",
         Similarity: "similarity", Check: "check", All: "all", Any_: "any", Not: "not"}


def _cond_tag(v):
    if isinstance(v, dict):
        return next(iter(v)) if len(v) == 1 else None   # exactly one operator per node
    return _TAGS.get(type(v))


Condition = Annotated[
    Union[tuple(Annotated[cls, Tag(tag)] for cls, tag in _TAGS.items())],
    Discriminator(_cond_tag, custom_error_type="unknown_operator",
                  custom_error_message="condition node must have exactly one whitelisted operator: "
                  + ", ".join(sorted(_TAGS.values()))),
]
for _m in (All, Any_, Not):
    _m.model_rebuild()

# --------------------------------------------------------------------------- #
# 2. Rule model
# --------------------------------------------------------------------------- #
Severity = Literal["off", "info", "warning", "error"]
SARIF_LEVEL = {"off": "none", "info": "note", "warning": "warning", "error": "error"}
Source = Literal["crossref", "dblp", "openalex", "datacite", "semanticscholar", "arxiv", "local"]


class RequiredEvidence(_Op):
    source: Union[Source, Literal["any"]]
    fields: list[str] = []
    min_sources: int = Field(default=1, ge=1)


class CorrectionPolicy(_Op):
    mode: Literal["none", "suggest", "autofix"] = "none"
    field: Optional[str] = None
    from_ref: Optional[Ref] = None     # where the corrected value comes from
    requires_agreement: int = Field(default=1, ge=1)   # number of agreeing sources


class Deprecation(_Op):            # modelled on ESLint's DeprecatedInfo
    message: str
    deprecated_since: str
    replaced_by: list[str] = []
    available_until: Optional[str] = None


class Rule(_Op):
    id: str = Field(pattern=r"^CP-[A-Z]{2,8}-[0-9]{3}$")
    name: str = Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")
    description: str
    category: Literal["metadata", "existence", "style", "duplicate", "consistency", "format"]
    severity: Severity
    message: str                       # str.format template over a fixed dict of names
    preconditions: Optional[Condition] = None
    conditions: Condition
    required_evidence: list[RequiredEvidence] = []
    correction_policy: CorrectionPolicy = CorrectionPolicy()
    applicable_formats: list[Literal["bibtex", "biblatex", "bbl", "latex", "pdf"]] = Field(min_length=1)
    applicable_styles: list[str] = ["*"]
    version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")   # quoted string, never float
    deprecated: Union[bool, Deprecation] = False
    tags: list[str] = []
    help_uri: Optional[str] = None
    precision: Literal["very-high", "high", "medium", "low"] = "high"


RuleFile = TypeAdapter(list[Rule])

# --------------------------------------------------------------------------- #
# 3. Check registry (escape hatch for logic a declarative leaf cannot express)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class RegisteredCheck:
    name: str
    version: str
    fn: Callable[..., Optional[bool]]
    params: type[BaseModel]


REGISTRY: dict[str, RegisteredCheck] = {}


def register(name: str, version: str, params: type[BaseModel]):
    def deco(fn):
        if name in REGISTRY:
            raise RuntimeError(f"duplicate check {name}")
        REGISTRY[name] = RegisteredCheck(name, version, fn, params)
        return fn
    return deco


class PageRangeParams(_Op):
    ref: Ref
    allow_single_page: bool = True


@register("bibtex.page_range_valid", "1.0.0", PageRangeParams)
def page_range_valid(ctx: "EvalContext", ref: str, allow_single_page: bool) -> Optional[bool]:
    v = ctx.resolve(ref)
    if v is None:
        return None
    m = re2.fullmatch(r"\s*([0-9]+)\s*(?:-{1,3}|\x{2013})\s*([0-9]+)\s*", v)
    if m:
        return int(m.group(1)) <= int(m.group(2))
    return allow_single_page and re2.fullmatch(r"\s*[0-9]+\s*", v) is not None


class YearRangeParams(_Op):
    ref: Ref
    min_year: int = 1450
    max_year_from: Literal["ctx.snapshot_year"] = "ctx.snapshot_year"   # never wall-clock time
    max_offset: int = 1


@register("common.year_plausible", "1.0.0", YearRangeParams)
def year_plausible(ctx, ref, min_year, max_year_from, max_offset):
    v = ctx.resolve(ref)
    if v is None or not re2.fullmatch(r"[0-9]{4}", v.strip()):
        return None if v is None else False
    return min_year <= int(v) <= int(ctx.resolve(max_year_from)) + max_offset

# --------------------------------------------------------------------------- #
# 4. Evaluator (Kleene three-valued logic)
# --------------------------------------------------------------------------- #
def _norm(s: str, how: str) -> str:
    if how == "casefold":
        return s.casefold()
    if how == "nfkc_casefold":
        return unicodedata.normalize("NFKC", s).casefold()
    return s


def levenshtein_ratio(a: str, b: str) -> float:
    if a == b:
        return 1.0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return 1.0 - prev[-1] / max(len(a), len(b))


def token_jaccard(a: str, b: str) -> float:
    ta, tb = set(re2.findall(r"\w+", a)), set(re2.findall(r"\w+", b))
    return 1.0 if not ta and not tb else len(ta & tb) / len(ta | tb)


@dataclass
class EvalContext:
    data: dict
    trace: list = field(default_factory=list)   # evidence trail for the report

    def resolve(self, ref: str):
        cur: Any = self.data
        for part in ref.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return None
            cur = cur[part]
        return cur if cur != "" else None          # empty string == missing


def evaluate(c, ctx: EvalContext) -> Optional[bool]:
    if isinstance(c, All):
        rs = [evaluate(x, ctx) for x in c.all]     # no short-circuit: full trace, stable
        return False if False in rs else (None if None in rs else True)
    if isinstance(c, Any_):
        rs = [evaluate(x, ctx) for x in c.any]
        return True if True in rs else (None if None in rs else False)
    if isinstance(c, Not):
        r = evaluate(c.not_, ctx)
        return None if r is None else not r
    if isinstance(c, Exists):
        r = ctx.resolve(c.exists) is not None
    elif isinstance(c, Equals):
        a = ctx.resolve(c.equals.ref)
        b = ctx.resolve(c.equals.other) if c.equals.other else c.equals.value
        if a is None or (c.equals.other and b is None):
            r = None
        else:
            r = _norm(str(a), c.equals.normalize) == _norm(str(b), c.equals.normalize)
    elif isinstance(c, Matches):
        a = ctx.resolve(c.matches.ref)
        r = None if a is None else re2.search(c.matches.pattern, a) is not None
    elif isinstance(c, InList):
        a = ctx.resolve(c.in_list.ref)
        r = None if a is None else _norm(str(a), c.in_list.normalize) in {
            _norm(str(v), c.in_list.normalize) for v in c.in_list.values}
    elif isinstance(c, Similarity):
        s = c.similarity
        a, b = ctx.resolve(s.ref), ctx.resolve(s.other)
        if a is None or b is None:
            r = None
        else:
            f = levenshtein_ratio if s.metric == "levenshtein_ratio" else token_jaccard
            score = round(f(_norm(a, s.normalize), _norm(b, s.normalize)), 6)
            r = score >= s.gte if s.gte is not None else score < s.lt
            ctx.trace.append({"op": "similarity", "metric": s.metric, "score": score})
    elif isinstance(c, Check):
        reg = REGISTRY[c.check.name]
        p = reg.params.model_validate(c.check.params)
        r = reg.fn(ctx, **p.model_dump())
        ctx.trace.append({"op": "check", "name": reg.name, "version": reg.version, "result": r})
        return r
    else:  # pragma: no cover
        raise TypeError(type(c))
    return r

# --------------------------------------------------------------------------- #
# 5. Loading with line numbers + load-time validation of check names/params
# --------------------------------------------------------------------------- #
class RuleLoadError(Exception):
    pass


def _lc_lookup(node, loc):
    """Walk ruamel CommentedMap/Seq by a pydantic error loc, return 1-based (line, col)."""
    line, col, prev = 1, 1, None
    for part in loc:
        if part == prev and isinstance(part, str):
            continue                    # discriminator tag repeats the YAML key: skip it
        prev = part
        try:
            if isinstance(part, int):
                ln, cl = node.lc.item(part)
            else:
                if part not in node:
                    break
                ln, cl = node.lc.key(part)
            line, col = ln + 1, cl + 1
            node = node[part]
        except Exception:
            break
    return line, col


def _walk_checks(c):
    if isinstance(c, All):
        for x in c.all:
            yield from _walk_checks(x)
    elif isinstance(c, Any_):
        for x in c.any:
            yield from _walk_checks(x)
    elif isinstance(c, Not):
        yield from _walk_checks(c.not_)
    elif isinstance(c, Check):
        yield c


def load_rules(path: Path) -> tuple[list[Rule], str]:
    raw_bytes = path.read_bytes()
    yaml = YAML(typ="rt")                 # YAML 1.2; DuplicateKeyError on duplicate keys
    doc = yaml.load(raw_bytes)
    try:
        rules = RuleFile.validate_python(doc)
    except ValidationError as e:
        msgs = []
        for err in e.errors():
            ln, cl = _lc_lookup(doc, err["loc"])
            msgs.append(f"{path.name}:{ln}:{cl}: {'/'.join(map(str, err['loc']))}: {err['msg']}")
        raise RuleLoadError("\n".join(sorted(set(msgs), key=lambda m: [int(x) if x.isdigit() else x for x in m.split(":")[1:3]])[:8])) from None
    seen = set()
    for r in rules:
        if r.id in seen:
            raise RuleLoadError(f"{path.name}: duplicate rule id {r.id}")
        seen.add(r.id)
        for cond in (r.preconditions, r.conditions):
            if cond is None:
                continue
            for chk in _walk_checks(cond):
                if chk.check.name not in REGISTRY:
                    raise RuleLoadError(f"{path.name}: {r.id}: unknown check '{chk.check.name}'")
                REGISTRY[chk.check.name].params.model_validate(chk.check.params)
    return rules, hashlib.sha256(raw_bytes).hexdigest()
```
Key implementation points:
- **Callable discriminator.** `Discriminator(_cond_tag)` picks the union member by the node's single key. This produces clean error paths such as `0/conditions/all/all/1`, which `_lc_lookup` maps to YAML line and column. Without it, pydantic tries every union member and reports noise from each one.
- **Load-time validation.**
  - Every `check.name` must exist in `REGISTRY`.
  - Its `params` are validated against the check's own pydantic model.
  - Every RE2 pattern is compiled.
  - Rule IDs must be unique.

  Nothing fails at run time because of a bad rule file.
- **Registry entries are versioned** (`name`, `version`). The trace records the check version, so a report can be reproduced exactly with the same software version.
- **No wall-clock time.** "Year plausible" compares against `ctx.snapshot_year`, which comes from the evidence snapshot, not from `datetime.now()`.

### 7.3 Validation errors with line numbers (measured) `[VERIFIED-LIVE]`
Input `rules/bad.yaml`:
```yaml
- id: CP-META-777
  name: Bad_Name
  description: broken on purpose
  category: metadata
  severity: warn
  message: x
  conditions:
    all:
      - exists: entry.fields.doi
      - eval: "__import__('os').system('id')"
      - similarity: {ref: entry.fields.title, other: evidence.crossref.title}
  applicable_formats: [bibtex]
  version: 1.10
```
Output:
```
RuleLoadError: bad.yaml:2:3: 0/name: String should match pattern '^[a-z0-9]+(-[a-z0-9]+)*$'
bad.yaml:5:3: 0/severity: Input should be 'off', 'info', 'warning' or 'error'
bad.yaml:10:9: 0/conditions/all/all/1: condition node must have exactly one whitelisted operator: all, any, check, equals, exists, in_list, matches, not, similarity
bad.yaml:11:9: 0/conditions/all/all/2/similarity/similarity: Value error, exactly one of gte / lt is required
bad.yaml:13:3: 0/version: Input should be a valid string
```
The `eval:` injection attempt on line 10 is rejected as an unknown operator. Other measured cases:
- RE2 backreference: `bad_regex.yaml:8:5: 0/conditions/matches/matches: Value error, invalid RE2 pattern '(\\w+)\\s\\1': b'invalid escape sequence: \\1'`. `re2.error` is not a `ValueError` and must be wrapped, or pydantic lets it escape unformatted. I hit this.
- Duplicate key: `DuplicateKeyError … found duplicate key "severity" with value "error" (original value: "warning") … line 4, column 3`.

**JSON Schema export.** `RuleFile.json_schema()` produced a valid Draft 2020-12 schema of 8,942 characters. `core.yaml` gives 0 errors with `jsonschema`. `bad.yaml` gives 4 errors where pydantic reports 5, because JSON Schema cannot express the `gte`/`lt` exclusivity validator or RE2 compilation. Ship the schema for editor completion, for example via a `# yaml-language-server: $schema=` comment. Treat **pydantic as authoritative**.

### 7.4 ReDoS: why RE2 `[VERIFIED-LIVE]`
```
re False 3.1531s      # ^(a+)+$ on "a"*26+"b"
re2 False 0.0001s
re2 rejects backreference: Error
```
Python 3.12's `re` has no timeout. RE2 is linear time and is already a dependency of cel-python. It ships wheels as `google-re2`. Its syntax differs slightly from Python's: no lookaround and no backreferences, and the escape is `\x{2013}`, not `–`. Rule authors must be told this.

---

## 8. Suppressions, baselines, regression detection

### 8.1 Inline directives are invisible to BibTeX `[VERIFIED-LIVE]`
`refs_v2.bib` contains two `citeproof-disable-next-entry …` lines between entries. With `\nocite{*}` and `plain.bst`, bibtex reported only `Warning--to sort, need author or key in future2031 (There was 1 warning)`, and `t.bbl` contained 4 `\bibitem`s. The directives cause no errors and no output. For `.tex` and `.bbl` files, use `% citeproof-disable-…`. For biblatex `.bib` files the same between-entry text works, because biber also ignores text outside entries `[UNVERIFIED for biber — test]`.

### 8.2 Fingerprint design `[VERIFIED-LIVE]`
```python
def _h(*parts): return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()
def norm_value(v): return "<absent>" if v is None else " ".join(unicodedata.normalize("NFC", v).split())
def fingerprints(rule_id, key, field_name, value, occurrence):
    ident = _h("v1", rule_id, key.casefold(), field_name or "<entry>", str(occurrence))
    val   = _h("v1", ident, _h(norm_value(value)))
    return {"citeproofIdentity/v1": ident[:32], "citeproofValue/v1": val[:32]}
```
- The **identity** is rule + case-folded key + field + occurrence index. The occurrence index disambiguates duplicate keys in one file. The identity contains no line numbers, so moving entries does not change it.
- The **value** fingerprint adds a hash of the normalised original value: NFC, whitespace collapsed.
- `\x1f` (unit separator) is used as the join character to prevent ambiguous concatenations.
- **Known limitation `[UNVERIFIED design trade-off]`:** renaming a citation key makes the result `new` and the old one `absent`. A later improvement could add a third key `citeproofDoi/v1` (rule + normalised DOI) and match on it as a fallback.

### 8.3 Baseline file and states
Format (canonical JSON, sorted, no timestamps):
```json
{"citeproofBaseline":1,"tool":"0.1.0-proto","results":[
 {"ruleId":"CP-FMT-003","key":"smith2020deep","field":"pages",
  "citeproofIdentity/v1":"a4428d92…","citeproofValue/v1":"f631d69d…"}, …]}
```
The matching algorithm (implemented in `baseline_states`) works as follows:
- If `value` fingerprints are equal, the state is **unchanged**.
- Otherwise, if `identity` is equal, the state is **updated**: same problem, different offending value.
- Otherwise the state is **new**.
- Baseline items with no match are emitted as `kind: "pass"`, `level: "none"`, **absent**.

The CLI writes the baseline with `--write-baseline` and compares with `--baseline`. Accepted findings live in an external suppression file, which maps to SARIF `suppressions[].kind = "external"`. That file has the same structure as the baseline plus a **mandatory** `justification`, plus `status` (`accepted` or `underReview`), `author` and `expires` fields. The baseline is a list of known issues. A suppression is a reviewed decision. Keep them separate, as SonarQube separates "new code" from "Accepted" issues.

Measured run. v1 writes the baseline. v2 fixes the smith pages, changes the vaswani title, adds a suppressed 2031 entry, and adds `lee2019` with an unjustified directive:
```
refs_v2.bib:2:1 warning CP-META-001  [unchanged] Entry 'smith2020deep' (@article) has no doi field; registry evidence suggests '10.1000/jt.2020.42'.
refs_v2.bib:12:16 error   CP-META-002  [updated] Title of 'vaswani2017' differs from Crossref (similarity 0.774194 < 0.90).
refs_v2.bib:21:12 error   CP-META-004  [unchanged/suppressed] year '2031' of 'future2031' is implausible.
refs_v2.bib:22:12 note    CP-STYLE-005 [unchanged] 'future2031' stores a DOI resolver URL in url; use the doi field.
refs_v2.bib:25:1 warning CP-SUPP-001  [new] Suppression directive without '-- justification' is ignored.
refs_v2.bib:26:1 warning CP-META-001  [new] Entry 'lee2019' (@article) has no doi field; registry evidence suggests '10.9999/g.1'.
refs_v2.bib:30:14 error   CP-META-004  [new] year '19x9' of 'lee2019' is implausible.
refs_v2.bib:31:14 note    CP-STYLE-005 [new] 'lee2019' stores a DOI resolver URL in url; use the doi field.
refs_v2.bib:-:- none    CP-FMT-003   [absent] Previously reported issue on 'smith2020deep' is gone.
```
Moving entries to a different place in the file, with extra blank lines and smith2020deep moved to the end, gave **all 5 results `unchanged`** even though every line number changed. **Determinism:** with `PYTHONHASHSEED` set to 0, 1, 12345 and random, the SARIF output had the same SHA-256 (`9d43a1ad4f92dc3a…` before the all-or-none fix, `943d97dd79379cf8…` after).

**Regression gate (CI):** fail when any result is `new` with level `error`, or when any `updated` result has a higher level than before. Report `absent` results as fixed. This is SonarQube's "no new issues" condition applied to bibliographies.

### 8.4 Determinism checklist (applies to the whole report pipeline)
1. Canonical JSON: `sort_keys=True`, `ensure_ascii=False`, `separators=(",",":")`, trailing newline.
2. Sort results by (line, ruleId, identity fingerprint). Sort rules by id.
3. No timestamps, hostnames or absolute paths in output by default. URIs are relative to `--project-root`.
4. Record `rulesSha256`, the evidence snapshot id, the tool version and every check version in `run.properties`.
5. Round floating-point scores to 6 dp before both comparison and output.
6. Never iterate a `set` into the output. The Kleene `in` checks used here only test membership.
7. Use the RE2 regex engine and NFC/NFKC normalisation from the stdlib `unicodedata`. Note that `unicodedata.unidata_version` changes with the Python version, so pin the Python minor version and record `unidata_version` in the report `[UNVERIFIED that it changes outputs in practice; cheap to record]`.

---

## 9. Formally documenting metrics

### 9.1 Basis
ISO/IEC 25024:2015 defines data quality measures for the characteristics in ISO/IEC 25012. It uses these terms (`[VERIFIED-DOCS https://cdn.standards.iteh.ai/samples/35749/cab51b68a7bf4ae39ceade341bd4605a/ISO-IEC-25024-2015.pdf]`, the free preview: terms §4.28–4.36 and §6.1):
- **quality measure (QM)**: "measure that is defined as a measurement function of two or more values of quality measure elements".
- **quality measure element (QME)**: "measure defined in terms of a property and the measurement method for quantifying it".
- **measurement function**: "algorithm or calculation performed to combine two or more quality measure elements".
- **target entity**: "fundamental thing of relevance to the user, about which information is kept, and need to be measured".

ISO/IEC 25012 "categorizes data quality into 15 characteristics". The preview's TOC §8.2–8.16 lists accuracy, completeness, consistency, credibility, currentness, accessibility, compliance, confidentiality, efficiency, precision, traceability, understandability, availability, portability and recoverability. It distinguishes "Inherent" and "System-dependent" points of view. Clause 7 ("Format used for documenting QMs for data") is not in the free preview, so the exact column list of the ISO table is `[UNVERIFIED]`. The template below is consistent with the ISO terms and with the way SonarQube documents metrics: a key, then a formula with a named numerator and denominator, for example `duplicated_lines_density = duplicated_lines / lines * 100` and `coverage = (CT + LC)/(B + EL)` `[VERIFIED-DOCS https://docs.sonarsource.com/sonarqube-server/latest/user-guide/code-metrics/metrics-definition/]`.

### 9.2 Template (one YAML document per metric, validated like rules)
```yaml
key: doi_coverage                       # stable metric key, like a Sonar metric key
name: DOI coverage
version: "1.0.0"
iso25012_characteristic: completeness   # inherent point of view
target_entity: bibliography entry
definition: >
  Share of applicable entries whose doi field is present and syntactically valid.
measurement_function: "X = A / B"
numerator:   {id: A, qme: "count of applicable entries with doi present AND rule CP-FMT-010 (doi-syntax) = pass"}
denominator: {id: B, qme: "count of applicable entries"}
applicability: >
  Entry types article, inproceedings, incollection, book (configurable). Entries whose
  preconditions evaluate to unknown are NOT applicable and are counted in `excluded_unknown`.
missing_data_policy: >
  B = 0 -> value is null (reported "not applicable"), never 0 or 1.
  Entries whose evaluation is `unknown` (Kleene None) are excluded from A and B and reported
  separately as `excluded_unknown` with its own count; value is reported together with
  coverage_of_evaluation = B / (B + excluded_unknown).
scale: ratio; range [0,1]; higher_is_better: true; display: percent, 1 dp, round-half-even
evidence_dependency: none (local only)   # or: crossref snapshot id
interpretation: "≥ 0.90 good (gate default); thresholds are configuration, not part of the definition"
references: [ISO/IEC 25012:2008, ISO/IEC 25024:2015 §6.1]
```
Further metrics to define the same way:
- `verified_ratio` = entries matched in at least one registry ÷ entries with an identifier or enough metadata to query.
- `suspected_fabrication_count` = absolute count.
- `metadata_accuracy` = fields agreeing with the consensus of registries ÷ fields compared. The unit is a field-comparison, not an entry.
- `duplicate_rate` = entries in duplicate clusters minus clusters ÷ entries.
- `currentness` = preprint entries with a published version available ÷ preprint entries.

Each metric must say whether its unit is an entry, a field or a cluster, and how retracted or withdrawn records are counted.

---

## 10. Open items / not verified
- Whether GitHub accepts a self-computed `primaryLocationLineHash` and how it treats `suppressions` today. Test on a sandbox repository.
- biber's tolerance of between-entry directive text.
- SonarQube per-rule remediation-effort fields: not on the fetched pages.
- The column layout of ISO/IEC 25024 clause 7: paywalled.
- SARIF `logicalLocation.kind` for a BibTeX entry: `object` and `property` are my choice; the spec allows other contexts.

---

## Appendix A — runner used for all measurements (`run_demo.py`) `[VERIFIED-LIVE]`
This is demo code. It includes a toy `.bib` reader; the real parser is the subject of other notes.
```python
"""CiteProof prototype runner: rules -> findings -> suppressions -> baseline -> SARIF 2.1.0."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import unicodedata
from pathlib import Path
from string import Template

sys.path.insert(0, str(Path(__file__).parent))
import citeproof_rules as cr  # noqa: E402

TOOL_NAME, TOOL_VERSION = "CiteProof", "0.1.0-proto"
FP_KEY_ID, FP_KEY_VAL = "citeproofIdentity/v1", "citeproofValue/v1"

# ---------------------------------------------------------------- tiny .bib reader (demo only)
ENTRY_RE = re.compile(r"@(\w+)\s*\{\s*([^,\s]+)\s*,")
FIELD_RE = re.compile(r"\s*([A-Za-z][\w\-]*)\s*=\s*")
DIRECTIVE_RE = re.compile(
    r"^\s*citeproof-disable-(next-entry|file)\s+([A-Z0-9,\- ]+?)\s*(?:--\s*(.*?))?\s*$")


def line_col(text, off):
    line = text.count("\n", 0, off) + 1
    return line, off - (text.rfind("\n", 0, off) + 1) + 1   # 1-based, Unicode code points


def parse_bib(text):
    entries, directives = [], []
    for i, raw in enumerate(text.split("\n"), 1):
        d = DIRECTIVE_RE.match(raw)
        if d:
            directives.append({"line": i, "kind": d.group(1),
                               "rules": [r.strip() for r in d.group(2).split(",") if r.strip()],
                               "justification": (d.group(3) or "").strip()})
    for m in ENTRY_RE.finditer(text):
        etype, key, pos = m.group(1).lower(), m.group(2), m.end()
        fields, depth = {}, 0
        while True:
            fm = FIELD_RE.match(text, pos)
            if not fm:
                break
            name, pos = fm.group(1).lower(), fm.end()
            if text[pos] == "{":
                depth, start = 0, pos + 1
                while True:
                    depth += {"{": 1, "}": -1}.get(text[pos], 0)
                    pos += 1
                    if depth == 0:
                        break
                vstart, vend = start, pos - 1
            elif text[pos] == '"':
                vstart = pos + 1; vend = text.index('"', vstart); pos = vend + 1
            else:
                num = re.match(r"\w+", text[pos:]); vstart, vend = pos, pos + num.end(); pos = vend
            fields[name] = {"value": text[vstart:vend], "start": line_col(text, vstart),
                            "end": line_col(text, vend)}
            comma = re.match(r"\s*,", text[pos:])
            if not comma:
                break
            pos += comma.end()
        entries.append({"type": etype, "key": key, "fields": fields,
                        "line": line_col(text, m.start())[0], "col": line_col(text, m.start())[1]})
    return entries, directives

# ---------------------------------------------------------------- fingerprints
def _h(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


def norm_value(v: str | None) -> str:
    if v is None:
        return "<absent>"
    return " ".join(unicodedata.normalize("NFC", v).split())


def fingerprints(rule_id, key, field_name, value, occurrence):
    ident = _h("v1", rule_id, key.casefold(), field_name or "<entry>", str(occurrence))
    val = _h("v1", ident, _h(norm_value(value)))
    return {FP_KEY_ID: ident[:32], FP_KEY_VAL: val[:32]}

# ---------------------------------------------------------------- run rules
def primary_field(rule):
    for c in (rule.conditions,):
        s = c.model_dump_json(by_alias=True)
        m = re.search(r'"(?:ref|exists)":"entry\.fields\.([\w\-]+)"', s)
        if m:
            return m.group(1)
    return rule.correction_policy.field


def run(rules, entries, evidence, fmt="bibtex", style="ieee"):
    findings, keycount = [], {}
    for e in sorted(entries, key=lambda x: (x["line"], x["key"])):
        occ = keycount.get(e["key"], 0); keycount[e["key"]] = occ + 1
        data = {"entry": {"type": e["type"], "key": e["key"],
                          "fields": {k: v["value"] for k, v in e["fields"].items()}},
                "evidence": evidence["records"].get(e["key"], {}),
                "ctx": {"snapshot_year": evidence["snapshot_year"], "format": fmt, "style": style}}
        for r in rules:
            if r.severity == "off" or r.deprecated or fmt not in r.applicable_formats:
                continue
            if "*" not in r.applicable_styles and style not in r.applicable_styles:
                continue
            ctx = cr.EvalContext(data)
            if r.preconditions is not None and cr.evaluate(r.preconditions, ctx) is not True:
                continue                                  # not applicable (False or unknown)
            res = cr.evaluate(r.conditions, ctx)
            if res is not True:
                continue                                  # None = not evaluable -> metrics only
            fld = primary_field(r)
            fv = e["fields"].get(fld)
            score = next((t["score"] for t in ctx.trace if t["op"] == "similarity"), "")
            expected = ctx.resolve(r.correction_policy.from_ref) if r.correction_policy.from_ref else ""
            msg = Template(r.message).safe_substitute(
                key=e["key"], value=fv["value"] if fv else "", expected=expected or "", score=score)
            findings.append({
                "rule": r, "entry": e, "field": fld, "fieldpos": fv, "message": msg,
                "trace": ctx.trace, "expected": expected,
                "fp": fingerprints(r.id, e["key"], fld, fv["value"] if fv else None, occ)})
    return findings

# ---------------------------------------------------------------- suppressions
def apply_inline_suppressions(findings, entries, directives):
    meta = []  # findings about suppressions themselves (like ESLint unused-disable reporting)
    by_line = sorted(entries, key=lambda e: e["line"])
    for d in directives:
        target = None
        if d["kind"] == "next-entry":
            target = next((e for e in by_line if e["line"] > d["line"]), None)
        used = False
        for f in findings:
            if f["rule"].id not in d["rules"]:
                continue
            if d["kind"] == "next-entry" and f["entry"] is not target:
                continue
            if not d["justification"]:
                continue
            f.setdefault("suppressions", []).append(
                {"kind": "inSource", "status": "accepted", "justification": d["justification"],
                 "location": {"physicalLocation": {"artifactLocation": {"uri": URI},
                                                   "region": {"startLine": d["line"]}}}})
            used = True
        if not d["justification"]:
            meta.append(("CP-SUPP-001", d, "Suppression directive without '-- justification' is ignored."))
        elif not used:
            meta.append(("CP-SUPP-002", d, "Unused suppression directive (no matching finding)."))
    return meta

# ---------------------------------------------------------------- baseline
def baseline_states(findings, baseline):
    if baseline is None:
        return []
    by_val = {b[FP_KEY_VAL]: b for b in baseline["results"]}
    by_id = {b[FP_KEY_ID]: b for b in baseline["results"]}
    matched = set()
    for f in findings:
        if f["fp"][FP_KEY_VAL] in by_val:
            f["baselineState"] = "unchanged"; matched.add(f["fp"][FP_KEY_ID])
        elif f["fp"][FP_KEY_ID] in by_id:
            f["baselineState"] = "updated"; matched.add(f["fp"][FP_KEY_ID])
        else:
            f["baselineState"] = "new"
    return [b for b in baseline["results"] if b[FP_KEY_ID] not in matched]  # -> absent


def write_baseline(findings):
    return {"citeproofBaseline": 1, "tool": TOOL_VERSION,
            "results": sorted(({"ruleId": f["rule"].id, "key": f["entry"]["key"], "field": f["field"],
                                FP_KEY_ID: f["fp"][FP_KEY_ID], FP_KEY_VAL: f["fp"][FP_KEY_VAL]}
                               for f in findings), key=lambda b: (b["ruleId"], b["key"], b[FP_KEY_ID]))}

# ---------------------------------------------------------------- SARIF
SUPP_RULES = [
    {"id": "CP-SUPP-001", "name": "suppression-missing-justification",
     "shortDescription": {"text": "Suppression without justification"},
     "fullDescription": {"text": "Inline suppressions must carry '-- <justification>'; otherwise they are ignored."},
     "defaultConfiguration": {"level": "warning"}},
    {"id": "CP-SUPP-002", "name": "unused-suppression",
     "shortDescription": {"text": "Unused suppression"},
     "fullDescription": {"text": "A suppression directive matched no finding."},
     "defaultConfiguration": {"level": "note"}},
]


def sarif_rule(r):
    d = {"id": r.id, "name": r.name,
         "shortDescription": {"text": r.name.replace("-", " ")},
         "fullDescription": {"text": r.description},
         "help": {"text": r.description},
         "defaultConfiguration": {"level": cr.SARIF_LEVEL[r.severity],
                                  "enabled": r.severity != "off" and not r.deprecated},
         "properties": {"tags": sorted(set(r.tags + [r.category])), "precision": r.precision,
                        "citeproof/version": r.version, "citeproof/category": r.category}}
    if r.help_uri:
        d["helpUri"] = r.help_uri
    if r.deprecated:
        d["properties"]["citeproof/deprecated"] = r.deprecated.model_dump()
    return d


def to_sarif(rules, findings, meta, absent, rules_sha, evidence):
    srules = [sarif_rule(r) for r in sorted(rules, key=lambda r: r.id)] + SUPP_RULES
    # SARIF deprecatedIds lets old IDs map to the replacing rule
    idx = {d["id"]: i for i, d in enumerate(srules)}
    for r in rules:
        if r.deprecated:
            for rep in r.deprecated.replaced_by:
                srules[idx[rep]].setdefault("deprecatedIds", []).append(r.id)
    logical, lidx = [], {}

    def ll(key, etype, field):
        if key not in lidx:
            lidx[key] = len(logical)
            logical.append({"name": key, "fullyQualifiedName": key, "kind": "object",
                            "index": lidx[key], "properties": {"bibtex/entryType": etype}})
        if field is None:
            return lidx[key]
        fq = f"{key}.{field}"
        if fq not in lidx:
            lidx[fq] = len(logical)
            logical.append({"name": field, "fullyQualifiedName": fq, "kind": "property",
                            "index": lidx[fq], "parentIndex": lidx[key]})
        return lidx[fq]

    results = []
    for f in findings:
        e, pos = f["entry"], f["fieldpos"]
        region = ({"startLine": pos["start"][0], "startColumn": pos["start"][1],
                   "endLine": pos["end"][0], "endColumn": pos["end"][1]} if pos
                  else {"startLine": e["line"], "startColumn": e["col"]})
        li = ll(e["key"], e["type"], f["field"] if pos else None)
        res = {"ruleId": f["rule"].id, "ruleIndex": idx[f["rule"].id],
               "level": cr.SARIF_LEVEL[f["rule"].severity],
               "message": {"text": f["message"]},
               "locations": [{"physicalLocation": {"artifactLocation": {"uri": URI}, "region": region},
                              "logicalLocations": [{"index": li, "fullyQualifiedName": logical[li]["fullyQualifiedName"]}]}],
               "partialFingerprints": dict(sorted(f["fp"].items())),
               "properties": {"citeproof/evidenceSnapshot": evidence["snapshot_id"],
                              "citeproof/trace": f["trace"]}}
        if "baselineState" in f:
            res["baselineState"] = f["baselineState"]
        if f.get("suppressions"):
            res["suppressions"] = f["suppressions"]
        cp = f["rule"].correction_policy
        if cp.mode != "none" and f["expected"]:
            if pos:
                change = {"deletedRegion": region, "insertedContent": {"text": f["expected"]}}
            else:  # insert a new field line after the entry header line
                change = {"deletedRegion": {"startLine": e["line"] + 1, "startColumn": 1,
                                            "endLine": e["line"] + 1, "endColumn": 1},
                          "insertedContent": {"text": f"  {cp.field} = {{{f['expected']}}},\n"}}
            res["fixes"] = [{"description": {"text": f"{cp.mode}: set {cp.field} from {cp.from_ref}"},
                             "artifactChanges": [{"artifactLocation": {"uri": URI}, "replacements": [change]}]}]
        results.append(res)
    for rid, d, text in meta:
        results.append({"ruleId": rid, "ruleIndex": idx[rid], "level": srules[idx[rid]]["defaultConfiguration"]["level"],
                        "message": {"text": text},
                        "locations": [{"physicalLocation": {"artifactLocation": {"uri": URI},
                                                            "region": {"startLine": d["line"], "startColumn": 1}}}],
                        "partialFingerprints": {FP_KEY_ID: _h(rid, str(d["rules"]), d["justification"])[:32]}})
    for b in absent:  # findings that disappeared since the baseline
        results.append({"ruleId": b["ruleId"], "ruleIndex": idx[b["ruleId"]], "kind": "pass", "level": "none",
                        "message": {"text": f"Previously reported issue on '{b['key']}' is gone."},
                        "logicalLocations": [], "baselineState": "absent",
                        "partialFingerprints": {FP_KEY_ID: b[FP_KEY_ID], FP_KEY_VAL: b[FP_KEY_VAL]}})
        results[-1].pop("logicalLocations")
    # SARIF 3.27.23 / 3.27.24: suppressions and baselineState are all-or-none per run.
    for res in results:
        res.setdefault("suppressions", [])
        if BASELINE is not None and "baselineState" not in res:
            res["baselineState"] = ("unchanged" if res["partialFingerprints"][FP_KEY_ID] in BASELINE_IDS else "new")
    results.sort(key=lambda r: (r.get("locations", [{}])[0].get("physicalLocation", {}).get("region", {}).get("startLine", 10**9),
                                r["ruleId"], r["partialFingerprints"][FP_KEY_ID]))
    return {"$schema": "https://docs.oasis-open.org/sarif/sarif/v2.1.0/errata01/os/schemas/sarif-schema-2.1.0.json",
            "version": "2.1.0",
            "runs": [{"tool": {"driver": {"name": TOOL_NAME, "version": TOOL_VERSION,
                                          "semanticVersion": "0.1.0",
                                          "informationUri": "https://example.invalid/citeproof",
                                          "rules": srules}},
                      "automationDetails": {"id": "citeproof/bibliography/"},
                      "columnKind": "unicodeCodePoints",
                      "logicalLocations": logical,
                      "results": results,
                      "properties": {"citeproof/rulesSha256": rules_sha,
                                     "citeproof/evidenceSnapshot": evidence["snapshot_id"]}}]}


def canonical_json(o) -> bytes:
    return (json.dumps(o, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n").encode()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("bib"); ap.add_argument("--rules", default="rules/core.yaml")
    ap.add_argument("--evidence", default="data/evidence.json")
    ap.add_argument("--baseline"); ap.add_argument("--write-baseline"); ap.add_argument("--out", required=True)
    a = ap.parse_args()
    BASELINE = json.loads(Path(a.baseline).read_text()) if a.baseline else None
    BASELINE_IDS = {b[FP_KEY_ID] for b in BASELINE["results"]} if BASELINE else set()
    URI = Path(a.bib).name
    rules, rsha = cr.load_rules(Path(a.rules))
    ev = json.loads(Path(a.evidence).read_text())
    entries, directives = parse_bib(Path(a.bib).read_text(encoding="utf-8"))
    fnd = run(rules, entries, ev)
    meta = apply_inline_suppressions(fnd, entries, directives)
    absent = baseline_states(fnd, BASELINE)
    log = to_sarif(rules, fnd, meta, absent, rsha, ev)
    Path(a.out).write_bytes(canonical_json(log))
    if a.write_baseline:
        Path(a.write_baseline).write_bytes(canonical_json(write_baseline(fnd)))
    for r in log["runs"][0]["results"]:
        reg = r.get("locations", [{}])[0].get("physicalLocation", {}).get("region", {})
        print(f"{URI}:{reg.get('startLine','-')}:{reg.get('startColumn','-')} {r['level']:7} {r['ruleId']:12}"
              f" [{r.get('baselineState','-')}{'/suppressed' if r.get('suppressions') else ''}] {r['message']['text']}")
```

## Appendix B — json-logic and CEL probes `[VERIFIED-LIVE]`
```python
import json_logic as jl
from json_logic import jsonLogic
entry = {"fields": {"title": "Attention Is All You Need", "year": "2017", "doi": ""}, "type": "inproceedings"}
# 1) normal condition
print("A", jsonLogic({"and": [{"==": [{"var": "type"}, "inproceedings"]}, {"!": {"var": "fields.doi"}}]}, entry))
# 2) JS-style coercion pitfalls
print("B '2017'==2017 ->", jsonLogic({"==": [{"var": "fields.year"}, 2017]}, entry))
print("C '' == 0 ->", jsonLogic({"==": ["", 0]}, {}))
print("D missing var ->", repr(jsonLogic({"var": "fields.nope"}, entry)))
# 3) 'method' operator reaches Python attributes (sandbox concern)
print("E method __class__ ->", jsonLogic({"method": ["abc", "__class__"]}, {}))
print("F method upper ->", jsonLogic({"method": [{"var": "fields.title"}, "upper"]}, entry))
# 4) No regex op built-in
try: print(jsonLogic({"matches": ["abc", "a.c"]}, {}))
except Exception as e: print("G no regex op:", type(e).__name__, e)
# 5) add_operation mutates module-global state
import re
jl.add_operation("matches", lambda s, p: re.fullmatch(p, s) is not None)
print("H custom regex op ->", jsonLogic({"matches": [{"var": "fields.year"}, r"\d{4}"]}, entry))
print("I global ops count", len(jl.operations))
```
Output:
```
A True
B '2017'==2017 -> True
C '' == 0 -> False
D missing var -> None
E method __class__ ->
F method upper -> ATTENTION IS ALL YOU NEED
G no regex op: ValueError Unrecognized operation 'matches'
H custom regex op -> True
I global ops count 38
```
```python
import time, celpy
from celpy import celtypes
env = celpy.Environment()
def run(src, act):
    t=time.perf_counter()
    ast = env.compile(src); prgm = env.program(ast)
    t1=time.perf_counter()
    try: r = prgm.evaluate(act)
    except Exception as e: r = f"EXC {type(e).__name__}: {e}"
    t2=time.perf_counter()
    print(f"{src!r:80} -> {r!r}  compile={1e3*(t1-t):.2f}ms eval={1e3*(t2-t1):.3f}ms")
entry = celpy.json_to_cel({"type": "inproceedings", "fields": {"title": "Attention Is All You Need", "year": "2017", "doi": ""}})
act = {"entry": entry}
run('entry.type == "inproceedings" && entry.fields.doi == ""', act)
run('has(entry.fields.doi)', act)
run('has(entry.fields.pages)', act)
run('entry.fields.pages == ""', act)                      # missing key -> error
run('entry.fields.year.matches("^[0-9]{4}$")', act)        # RE2-style regex
run('int(entry.fields.year) >= 1900', act)
run('entry.fields.year == 2017', act)                     # no coercion: type error / false
run('entry.type in ["article","inproceedings"]', act)
run('size(entry.fields.title) > 5', act)
```
Output (abridged):
```
'entry.type == "inproceedings" && entry.fields.doi == ""' -> BoolType(True)  compile=2.80ms eval=0.480ms
'has(entry.fields.pages)'                                  -> BoolType(False)
'entry.fields.pages == ""'  -> EXC CELEvalError: ("no such member in mapping: 'pages'", <class 'KeyError'>, None)
'entry.fields.year.matches("^[0-9]{4}$")'                  -> BoolType(True)
'entry.fields.year == 2017' -> EXC CELEvalError: ("found no matching overload for ... relation_eq ... (StringType, IntType)")
'entry.type in ["article","inproceedings"]'                -> BoolType(True)
```

## Appendix C — sample inputs
```bibtex
% Sample bibliography v2 (smith fixed pages, vaswani title changed, new entry added)
@article{smith2020deep,
  author  = {Smith, John and Doe, Jane},
  title   = {Deep Learning for Citation Verification},
  journal = {Journal of Testing},
  year    = {2020},
  pages   = {110--120},
}

@inproceedings{vaswani2017,
  author    = {Vaswani, Ashish and others},
  title     = {Attention Is All You Nead Today},
  booktitle = {NeurIPS},
  year      = {2017},
  doi       = {10.5555/3295222.3295349},
}

citeproof-disable-next-entry CP-META-004 -- Placeholder for an accepted 2031 preprint; confirmed with editor.
@misc{future2031,
  title = {A Paper From the Future},
  year  = {2031},
  url   = {https://doi.org/10.1234/abcd},
}

citeproof-disable-next-entry CP-STYLE-005
@article{lee2019,
  author  = {Lee, Kim},
  title   = {Graph Methods},
  journal = {Graphs},
  year    = {19x9},
  url     = {https://dx.doi.org/10.9999/g.1},
}
```
Evidence snapshot:
```json
{"snapshot_id": "evsnap-2026-12-11T00:00:00Z-demo", "snapshot_year": "2026",
 "records": {
  "smith2020deep": {"crossref": {"doi": "10.1000/jt.2020.42", "title": "Deep Learning for Citation Verification"}},
  "vaswani2017":   {"crossref": {"doi": "10.5555/3295222.3295349", "title": "Attention is All you Need"}},
  "lee2019":       {"crossref": {"doi": "10.9999/g.1", "title": "Graph Methods"}}
 }}
```
