# 02 — Crossref REST API, DOI content negotiation, RA lookup, retractions

Researched 2026-12-11. Every fact is tagged:
- **[VERIFIED-LIVE]**: seen in a real request made on 2026-12-11. The request used User-Agent `CiteProof/0.1 (https://github.com/citeproof/citeproof)` and, for polite-pool tests, `mailto=citeproof@example.org`, a placeholder address that is not real.
- **[VERIFIED-DOCS url]**: stated in current official documentation or an official Crossref post.
- **[UNVERIFIED]**: not confirmed. Treat as an assumption.

---

## 1. Endpoints at a glance

| Purpose | Endpoint | Status |
|---|---|---|
| One work by DOI | `GET https://api.crossref.org/works/{doi}` (a `/v1/` prefix also works) | [VERIFIED-LIVE] |
| Search or filter works | `GET https://api.crossref.org/works?query.bibliographic=…&query.author=…&filter=…&rows=…&select=…` | [VERIFIED-LIVE] |
| Registration agency of a DOI (Crossref) | `GET https://api.crossref.org/works/{doi}/agency` | [VERIFIED-LIVE] |
| Registration agency of a DOI (doi.org, batch) | `GET https://doi.org/ra/{doi1},{doi2}` | [VERIFIED-LIVE] |
| Citation formats (any RA) | `GET https://doi.org/{doi}` with an `Accept:` header (302 redirect, then 200) | [VERIFIED-LIVE] |
| Crossref transform | `GET https://api.crossref.org/works/{doi}/transform/{mime}` | [VERIFIED-LIVE] |
| Does a handle exist (cheap check, any RA) | `GET https://doi.org/api/handles/{doi}` | [VERIFIED-LIVE] |
| List of work types | `GET https://api.crossref.org/types` | [VERIFIED-LIVE] |
| Retraction Watch CSV | `https://gitlab.com/crossref/retraction-watch-data` (`retraction_watch.csv`) | [VERIFIED-LIVE] + [VERIFIED-DOCS] |

---

## 2. Rate limits, pools and etiquette (changed in Dec 2025 and again in Jul 2026)

### 2.1 Official table
[VERIFIED-DOCS https://www.crossref.org/documentation/retrieve-metadata/rest-api/access-and-authentication/, page last updated 2025-10-16]

| Pool | Request type | Rate (per second) | Concurrency |
|---|---|---|---|
| Public | DOI lookup (`/works/{doi}`) | 5 | 1 |
| Public | Filters and queries (lists) | 1 | 1 |
| Polite | DOI lookup | 10 | 3 |
| Polite | Filters and queries | 3 | 3 |
| Plus (paid) | All | 150 | none |

- **Joining the polite pool:** add `mailto=` as a query parameter, or put the email in the agent header. Crossref recommends doing both: send `mailto` and a descriptive `User-Agent`. [VERIFIED-DOCS same page]
- **Metadata Plus:** send the header `crossref-api-key: Bearer <key>`. A success shows `x-api-pool: plus`; an invalid key returns 401. [VERIFIED-DOCS same page]
- **History:** limits were revised from 1 Dec 2025. [VERIFIED-DOCS https://crossref.org/blog/announcing-changes-to-rest-api-rate-limits/]
- **Latest change, 21 Jul 2026:** [VERIFIED-DOCS https://community.crossref.org/t/refining-rest-api-limits-for-improved-stability-and-reliability/16137]
  - List-returning requests are now limited to 1/s (public) and 3/s (polite). Single-record limits are unchanged at 5/s and 10/s.
  - **Limits now apply per email address.** Users who share a default address are limited together.
  - Crossref does not validate addresses, but repeated use of invalid ones can lead to a block.
  - A new header, `x-rate-limit-type`, was announced. I did **not** see it in my responses (see 2.2).
- **Retraction annotations in the Labs API are deprecated** (29 May 2026). See section 5.

### 2.2 Headers observed live [VERIFIED-LIVE]

| Request | x-api-pool | x-rate-limit-limit | x-rate-limit-interval | x-concurrency-limit |
|---|---|---|---|---|
| `/works/{doi}`, no mailto | `public-single` | 5 | 1s | 1 |
| `/works/{doi}?mailto=…` | `polite-single` | 10 | 1s | 3 |
| `/works/{doi}`, UA `CiteProof/0.1 (…; mailto:x@example.org)`, no param | `polite-single` | 10 | 1s | 3 |
| `/works?query…`, no mailto | `public-array` | 1 | 1s | 1 |
| `/works?query…&mailto=…` | `polite-array` | 3 | 1s | 3 |

These match the docs table.

- **Email in the User-Agent also works.** A `mailto:` inside the User-Agent string alone was enough to reach the polite pool.
- **429 handling:** I got an **HTTP 429** with an empty body after a burst of sequential list requests. The burst included a loop through `/works/{doi}` plus filter calls within about 1 second. The same request succeeded after waiting 5 seconds. No `Retry-After` header was examined. [VERIFIED-LIVE]
- **Blocks:** blocked clients get a 403. [VERIFIED-DOCS access-and-authentication page]
- **Server:** the response header shows `server: Jetty(9.4.40.v20210413)`. [VERIFIED-LIVE]

### 2.3 Implementation rules for CiteProof
1. **Require the user's own email** in config (`CITEPROOF_MAILTO` / `--mailto`). Never ship a default address, because limits are counted per email and shared defaults get throttled together.
   - Send it as `mailto=` and also in the UA: `CiteProof/<ver> (https://github.com/citeproof/citeproof; mailto:<user email>)`.
   - Without an email, run at public limits: 5/s single, 1/s lists, concurrency 1.
2. **Use two token-bucket limiters**, one for single lookups and one for list requests. Size them dynamically from `x-rate-limit-limit`/`x-rate-limit-interval`, and cap concurrency with a semaphore set from `x-concurrency-limit`. Use the polite defaults (10/s single, 3/s list, 3 concurrent) and stay a bit below them.
3. **On a 429:** exponential backoff with jitter, starting at 1–2 s. Honour `Retry-After` if present (behaviour [UNVERIFIED]).
4. **On a 403:** stop and tell the user (possible block).
5. **On a 5xx or timeout:** retry at most 3 times.
6. **Prefer DOI lookups over searches.** Searches have a 3× lower rate.
7. **Batch known DOIs with a multi-DOI filter.** `filter=doi:A,doi:B,...` returns several records in one list request (see 3.4). Each such call counts against the list limit, so it is only worth it when there are many DOIs. Up to how many DOIs per call is [UNVERIFIED]; keep URLs under about 4 KB.
8. **Cache responses on disk** (e.g. sqlite, keyed by lowercase DOI) with a TTL. Crossref asks clients to cache. [VERIFIED-DOCS https://www.crossref.org/documentation/retrieve-metadata/rest-api/tips-for-using-the-crossref-rest-api/]
   - Use a shorter TTL, such as 7 days, for the retraction fields, since `updated-by` can change.

---

## 3. `/works/{doi}` and `/works` search

### 3.1 Single DOI [VERIFIED-LIVE]
```
GET https://api.crossref.org/works/10.1038/nature14539?mailto=you@uni.edu
→ 200 application/json
{"status":"ok","message-type":"work","message-version":"1.0.0","message":{...}}
```

**DOI handling:**
- DOIs are case-insensitive: `10.1038/NATURE14539` returned the same record.
- Crossref returns the DOI in lowercase in `message.DOI`.
- The slash and parentheses in the DOI worked unencoded, e.g. `10.1016/S0140-6736(97)11096-0`.
- Characters such as `#`, `?`, `%`, `+`, `;`, `<`, `>` and spaces must be percent-encoded. Use `urllib.parse.quote(doi, safe="/()")`. This encoding detail is [UNVERIFIED-in-detail], but it is standard URL hygiene.
- `select=` on `/works/{doi}` returns **400**. `select` only works on list routes.

**Nonexistent DOI** [VERIFIED-LIVE]:
```
GET https://api.crossref.org/works/10.9999/doesnotexist.xyz
→ 404, content-type: text/plain, body: "Resource not found."
```

**DataCite DOIs return 404 on Crossref.** `10.48550/arXiv.1706.03762` (an arXiv DOI) also returns `404 Resource not found.` from `api.crossref.org/works/`. A 404 from Crossref therefore does **not** mean the DOI is fake. Always check the registration agency (section 6) before flagging a reference as hallucinated.

### 3.2 Keys present in a work record
Observed for nature14539 [VERIFIED-LIVE]:
```
DOI, ISSN, URL, alternative-id, assertion, author, container-title, content-domain, created,
deposited, indexed, is-referenced-by-count, issn-type, issue, issued, journal-issue, language,
license, link, member, original-title, page, prefix, published, published-online, published-print,
publisher, reference, reference-count, references-count, relation, resource, score,
short-container-title, short-title, source, subject, subtitle, title, type, update-policy, volume
```

**Trimmed values:**
```json
"title": ["Deep learning"],
"container-title": ["Nature"],
"short-container-title": ["Nature"],
"published-print":  {"date-parts": [[2015, 5, 28]]},
"published-online": {"date-parts": [[2015, 5, 27]]},
"issued":           {"date-parts": [[2015, 5, 27]]},
"published":        {"date-parts": [[2015, 5, 27]]},
"volume": "521", "issue": "7553", "page": "436-444",
"type": "journal-article",
"publisher": "Springer Science and Business Media LLC",
"ISSN": ["0028-0836", "1476-4687"],
"issn-type": [{"value":"0028-0836","type":"print"},{"value":"1476-4687","type":"electronic"}],
"relation": {"has-review":[{"id-type":"doi","id":"10.3410/f.725516248.793534414","asserted-by":"object"}]},
"score": 1,
"author": [
  {"given":"Yann","family":"LeCun","sequence":"first","affiliation":[],
   "role":[{"vocabulary":"crossref","role":"author"}]},
  {"given":"Yoshua","family":"Bengio","sequence":"additional", ...}
]
```

**Notes for parsing:**
- `title`, `container-title`, `short-container-title`, `subtitle` and `original-title` are **arrays**. Use `[0]` if non-empty. [VERIFIED-LIVE]
- **Dates** are `{"date-parts": [[Y, M, D]]}`, and month or day may be missing; for example the DataCite CSL record had only `[[2017]]`. [VERIFIED-LIVE]
  - Fields that can be absent: `published-print`, `published-online`, `issued`, `published`; also `created`, `deposited` and `indexed`, which carry `date-time` and `timestamp`.
  - For citation year, prefer `issued`, then `published-print`, then `published-online`. `issued` and `published` both equalled the earliest date (online) here.
  - **Year mismatches:** a print-vs-online year difference is a common source of "wrong year" false positives, so accept either year when matching.
- **Authors** [VERIFIED-LIVE]: `given`, `family`, `sequence` (`first` or `additional`), `affiliation` (a list of `{name}`), `role`.
  - With ORCID present: `"ORCID": "https://orcid.org/0009-0002-4998-9596", "authenticated-orcid": false`. The ORCID value is a full URL.
  - Organisation authors use `name` instead of `given`/`family` [UNVERIFIED-live; documented in the Crossref API JSON format].
  - Editors appear under `editor`.
- `article-number` [VERIFIED-LIVE]: Scientific Reports `10.1038/s41598-025-10902-5` has `"article-number":"25928","volume":"15","issue":"1"` and no `page`.
- `ISBN` [VERIFIED-LIVE]: a list of strings, e.g. `"ISBN":["9780203074510"]`. `isbn-type` cannot be requested with `select` on list routes.
- `event` [VERIFIED-LIVE]: proceedings articles can carry `{"acronym":…,"name":…}`.
- `page` is a string, e.g. `"436-444"`, using a hyphen-minus in Crossref JSON. Crossref's BibTeX output uses an en-dash `436–444`. [VERIFIED-LIVE]
- `score` is only meaningful in query results; it was 1 on a direct lookup.

### 3.3 `type` values from `GET /types` [VERIFIED-LIVE]
```
book-section, monograph, report-component, report, peer-review, book-track, journal-article,
book-part, other, book, journal-volume, book-set, reference-entry, proceedings-article, journal,
component, book-chapter, proceedings-series, report-series, proceedings, database, standard,
reference-book, posted-content, journal-issue, dissertation, grant, dataset, book-series, edited-book
```

**Mapping to BibTeX:**

| Crossref type | BibTeX entry |
|---|---|
| journal-article | @article |
| proceedings-article | @inproceedings |
| book-chapter, book-section, book-part | @incollection or @inbook |
| book, monograph, edited-book, reference-book | @book |
| posted-content (preprints) | @misc or @online |
| dissertation | @phdthesis |
| report | @techreport |
| dataset | @misc or @dataset |

### 3.4 Search: query fields, filters, select, rows

**Searching by citation** [VERIFIED-LIVE]:
```
GET https://api.crossref.org/works?query.bibliographic=LeCun+Bengio+Hinton+Deep+learning+Nature+2015
    &rows=3&select=DOI,title,author,score,type,issued,container-title&mailto=…
→ message.total-results: 9567496
  items[0]: DOI 10.1038/nature14539, score 65.8451
  items[1]: 10.1145/3448250 "Deep learning for AI"
```

**Response shape:**
```
message.items[], message.total-results, message.items-per-page,
message.query.start-index, message.facets
```

**Valid field queries**, taken from the API's own validation error [VERIFIED-LIVE]:
```
affiliation, degree, event-acronym, bibliographic, container-title, publisher-name, author,
event-theme, standards-body-acronym, chair, event-location, translator, funder-name, event-name,
publisher-location, title, standards-body-name, contributor, description, editor, event-sponsor
```

**Valid filters on /works**, also from the validation error, [VERIFIED-LIVE]. The ones relevant to CiteProof:
- `doi`, `issn`, `isbn`, `type`, `prefix`, `member`, `container-title`, `article-number`, `orcid`, `alternative-id`
- `from-pub-date`, `until-pub-date`, `from-issued-date`, `until-issued-date`, `from-print-pub-date`, `from-online-pub-date`, `from-posted-date`
- `is-update`, `update-type`, `updates`, `has-update`, `from-update-date`, `until-update-date`, `has-update-policy`
- `relation.type`, `relation.object`, `relation.object-type`, `has-relation`
- `has-orcid`, `has-authenticated-orcid`, `has-abstract`, `has-references`
- `from-index-date`, `until-index-date`

The full list is longer; there is **no** `has-isbn` filter.

**Valid `select` fields** [VERIFIED-LIVE]:
```
abstract, URL, resource, member, posted, score, created, degree, update-policy, short-title,
license, ISSN, container-title, issued, update-to, issue, prefix, approved, indexed, article-number,
clinical-trial-number, accepted, author, group-title, DOI, is-referenced-by-count, updated-by, event,
chair, standards-body, original-title, funder, translator, published, archive, published-print,
alternative-id, subject, subtitle, published-online, publisher-location, content-domain, reference,
title, link, type, publisher, volume, references-count, ISBN, issn-type, assertion, deposited, page,
contributor, content-created, short-container-title, relation, editor
```
`subtype` and `isbn-type` are *not* selectable.

**Errors:** unknown filters, selects or fields return HTTP 400 with JSON like:
```json
{"status":"failed","message-type":"validation-failure",
 "message":[{"type":"filter-not-available","value":"bogus-filter","message":"..."}]}
```
The `type` values seen were `filter-not-available`, `select-not-available` and `field-query-not-available`. [VERIFIED-LIVE]

**Combining query fields and filters** [VERIFIED-LIVE]:
```
/works?query.bibliographic=Deep+learning&query.author=LeCun
      &filter=from-pub-date:2015,until-pub-date:2015,type:journal-article&rows=2&sort=score
→ total-results 2; first = 10.1038/nature14539
```

**Multiple DOIs** in one call (repeating a filter means OR) [VERIFIED-LIVE]:
```
/works?filter=doi:10.1038/nature14539,doi:10.1016/S0140-6736(97)11096-0&select=DOI,updated-by
→ total-results 2
```

**Paging:**
- `rows` defaults to 20, maximum 1000; use `cursor=*` with `next-cursor` for deep paging. [VERIFIED-DOCS tips page]
- CiteProof only needs `rows=5..10`.

### 3.5 Search pitfalls (important for hallucination detection)

**Search results are not proof.** `query.bibliographic=Attention is all you need&query.author=Vaswani` returned three `posted-content` items with that exact title [VERIFIED-LIVE]:
- DOIs `10.65215/...`, publisher "Shenzhen Medical Academy of Research and Translation", dated 2025.
- Scores about 38.
- None of them is the real paper, which is the arXiv/DataCite DOI or the NeurIPS proceedings.

**Rules that follow:**
- **Never accept the top hit on score alone.** Re-score candidates locally:
  - normalized title similarity
  - author family-name overlap, especially the first author
  - year within ±1
  - container or venue similarity
  - type compatibility
- **Treat `score` as a relative value** within one response. It is not calibrated across queries.
- **Check other sources before flagging.** For CS/ML papers the canonical record is often not in Crossref at all: arXiv is in DataCite, and NeurIPS has no DOIs. Consult DataCite, OpenAlex, Semantic Scholar, DBLP and arXiv before declaring a reference "not found".

---

## 4. Relations (preprint ↔ version of record)

[VERIFIED-LIVE] `relation` is an object whose keys are relation types and whose values are lists of `{"id-type","id","asserted-by"}`:
```json
// preprint → VoR   (filter=relation.type:is-preprint-of, 715,604 results)
{"DOI":"10.1364/opticaopen.29459153.v1","type":"posted-content",
 "relation":{"is-preprint-of":[{"id-type":"doi","id":"10.1364/OE.572415","asserted-by":"subject"}]}}
// VoR → preprint   (filter=relation.type:has-preprint, 591,964 results)
{"DOI":"10.1002/mrc.4964","type":"journal-article",
 "relation":{"has-preprint":[{"id-type":"doi","id":"10.31219/osf.io/65x9p","asserted-by":"object"}]}}
// also seen: "has-review"
```

**Other relation types** (`is-version-of`, `has-version`, `is-review-of`, `is-supplement-to`, …) exist in the Crossref relations schema. They are [UNVERIFIED-live].

**Use in CiteProof:**
- If a cited DOI is `posted-content` with `is-preprint-of`, suggest "a published version exists" and show the evidence DOI.
- **Coverage is incomplete.** The relation is absent for many arXiv↔journal pairs, partly because arXiv is not in Crossref.

---

## 5. Retractions, corrections and expressions of concern (Crossmark + Retraction Watch)

### 5.1 Model
[VERIFIED-DOCS https://crossref.org/documentation/retrieve-metadata/retraction-watch/, updated 2025-01-19]
- Since Crossref acquired the Retraction Watch (RW) database in 2023, RW retractions are in the production REST API. The production retraction schema launched in January 2025. [VERIFIED-DOCS https://community.crossref.org/t/deprecating-retraction-watch-annotations-in-the-labs-api/15884]
- **On the notice record:** `update-to` holds the DOI of the content being retracted or corrected.
- **On the retracted or corrected work:** `updated-by` holds the notice DOI(s).
- `source` is `"publisher"` (Crossmark deposits) or `"retraction-watch"`.
- `record-id` appears only for RW entries; it equals the RW CSV `Record ID`.
- **Labs API retraction annotations are deprecated** as of 29 May 2026: they get no new updates. Use the production `/works/{doi}` and `updated-by` instead. [VERIFIED-DOCS deprecation post]

### 5.2 Live examples [VERIFIED-LIVE]

**Wakefield 1998** (`10.1016/S0140-6736(97)11096-0`):
- Title starts with `"RETRACTED: "`.
- `relation` is `{}` and there is no `update-to`.
- `updated-by`:
```json
[
 {"DOI":"10.1016/s0140-6736(04)15715-2","type":"correction","label":"Correction",
  "source":"retraction-watch","updated":{"date-parts":[[2004,3,6]],"date-time":"2004-03-06T00:00:00Z","timestamp":1078531200000},
  "record-id":"17269"},
 {"DOI":"10.1016/s0140-6736(10)60175-4","type":"retraction","label":"Retraction",
  "source":"retraction-watch","updated":{"date-parts":[[2010,2,6]], ...},"record-id":"4036"}
]
```

**The notice** `10.1016/s0140-6736(10)60175-4` has:
```json
"update-to":[{"DOI":"10.1016/s0140-6736(97)11096-0","type":"retraction","label":"Retraction","source":"retraction-watch",...,"record-id":"4036"}]
```

**Surgisphere / Lancet 2020** (`10.1016/S0140-6736(20)31180-6`):
- `updated-by` mixes both sources:
  - RW: `expression_of_concern`, `correction`, `retraction`
  - publisher: `retraction`, `erratum` ×3
- **Publisher data quirk:** the retracted article *itself* also carries `update-to`. It lists four entries with `type: retraction`, `source: publisher`, pointing at the notice DOIs. Do not assume that a record with `update-to` is a notice.
- `update-policy: "https://doi.org/10.1016/elsevier_cm_policy"`, which shows the work is Crossmark-enabled.

**`update-type` values seen:**
- `retraction`, `correction`, `erratum`, `expression_of_concern` [VERIFIED-LIVE]
- Others (`withdrawal`, `removal`, `addendum`, `clarification`, `new_version`, `reinstatement`, …) are [UNVERIFIED]. Handle unknown values generically by keeping the `label`.

### 5.3 Queries [VERIFIED-LIVE]
- `filter=update-type:retraction` returned `total-results: 82582` notice records. Each item's `update-to` lists the retracted DOIs, sometimes twice, once per source.
- `filter=updates:{doi}` returns all notices pointing at a DOI. For Wakefield it returned 2 items: the correction notice "Retraction of an interpretation" and the retraction notice.
- `is-update:true` is listed as a valid filter. `has-update`/`has-update-policy` are also valid; their semantics are [UNVERIFIED].

### 5.4 Retraction Watch CSV [VERIFIED-LIVE + VERIFIED-DOCS]
- **Location:** `https://gitlab.com/crossref/retraction-watch-data`, branch `main`, single file `retraction_watch.csv` plus a README.
  - The last activity was 2026-12-10, and the docs say it is updated every working day.
  - Size was 68,817,920 bytes.
  - Raw URL: `https://gitlab.com/crossref/retraction-watch-data/-/raw/main/retraction_watch.csv`
- **Header** (note the trailing comma, which gives an empty last column):
```
Record ID,Title,Subject,Institution,Journal,Publisher,Country,Author,URLS,ArticleType,RetractionDate,
RetractionDOI,RetractionPubMedID,OriginalPaperDate,OriginalPaperDOI,OriginalPaperPubMedID,
RetractionNature,Reason,Paywalled,Notes,
```
- Lists inside a field are `;`-separated. [VERIFIED-DOCS]
- **Old Labs endpoint:** `https://api.labs.crossref.org/data/retractionwatch?mailto=…` still exists. HEAD returned `405 allow: GET`; a full GET was not tried. The docs say it "still works for now" but recommend GitLab. [VERIFIED-LIVE partial]
- **Licence:** the licence terms for the RW data were not confirmed in this pass [UNVERIFIED]. Check the README in the repo before redistributing the data.

### 5.5 Recommendation for CiteProof
- **Online mode:** look at `updated-by[*]` on every resolved Crossref DOI.
  - Flag **RETRACTED** if any `type == "retraction"` (also `withdrawal`/`removal`).
  - Flag **EXPRESSION OF CONCERN** and **CORRECTED** with lower severity.
  - Show the notice DOI, date, `source` and RW `record-id` as evidence.
  - Also treat a title starting with `RETRACTED:` / `WITHDRAWN:` as a weak signal.
- **Offline or non-Crossref DOIs:** optionally `git pull` or download the RW CSV into a local index keyed by lowercase `OriginalPaperDOI`, with `RetractionNature` and `RetractionDOI`. This also covers PubMed IDs and some non-Crossref DOIs.
- **Notices themselves:** if the cited DOI is a notice (it has `update-to` and the title starts with "Retraction"), warn that the citation points to the notice, not the paper.

---

## 6. DOI registration agency lookup [VERIFIED-LIVE]

```
GET https://doi.org/ra/10.1038/nature14539,10.9999/doesnotexist.xyz
→ [{"DOI":"10.1038/nature14539","RA":"Crossref"},
   {"DOI":"10.9999/doesnotexist.xyz","status":"DOI does not exist"}]

GET https://doi.org/ra/10.48550/arXiv.1706.03762
→ [{"DOI":"10.48550/arXiv.1706.03762","RA":"DataCite"}]

GET https://api.crossref.org/works/10.48550/arXiv.1706.03762/agency
→ {"status":"ok","message-type":"work-agency","message":{"DOI":"10.48550/arxiv.1706.03762",
   "agency":{"id":"datacite","label":"DataCite"}}}
GET https://api.crossref.org/works/10.9999/doesnotexist.xyz/agency → 404
```

- **`doi.org/ra`** accepts comma-separated DOIs. The maximum batch size is [UNVERIFIED].
- **Handle API** for a cheap existence check:
  - `https://doi.org/api/handles/10.1038/nature14539?type=URL` returns `{"responseCode":1,...,"values":[{"type":"URL","data":{"value":"https://www.nature.com/articles/nature14539"}}]}`.
  - A nonexistent DOI returns `"responseCode":100` (HANDLE NOT FOUND). The HTTP status for that case was not captured.
- **Recommended DOI pipeline:**
  1. Normalize the DOI.
  2. Look it up on `doi.org/ra`.
  3. Route to Crossref, DataCite (`api.datacite.org`) or mEDRA etc.
  4. If "DOI does not exist", the DOI is **not registered**. That is strong hallucination evidence, after first checking for typos and OCR errors.

---

## 7. doi.org content negotiation [VERIFIED-LIVE + VERIFIED-DOCS https://citation.doi.org/docs.html (updated 2024-11-07)]

```
curl -L -H "Accept: application/vnd.citationstyles.csl+json" https://doi.org/10.1038/nature14539
→ 302 Location: https://api.crossref.org/v1/works/10.1038%2Fnature14539/transform → 200 CSL-JSON

curl -L -H "Accept: application/vnd.citationstyles.csl+json" https://doi.org/10.48550/arXiv.1706.03762
→ 302 Location: https://data.crosscite.org/10.48550%2FarXiv.1706.03762 → 200 CSL-JSON (DataCite)
  {"type":"article","DOI":"10.48550/ARXIV.1706.03762","title":"Attention Is All You Need",
   "author":[{"family":"Vaswani","given":"Ashish"},...],"issued":{"date-parts":[[2017]]},
   "publisher":"arXiv","URL":"https://arxiv.org/abs/1706.03762","version":"7", ...}

curl -L -H "Accept: application/x-bibtex" https://doi.org/10.1038/nature14539
→ @article{LeCun_2015, title={Deep learning}, volume={521}, ISSN={1476-4687},
   url={http://dx.doi.org/10.1038/nature14539}, DOI={10.1038/nature14539}, number={7553},
   journal={Nature}, publisher={Springer Science and Business Media LLC},
   author={LeCun, Yann and Bengio, Yoshua and Hinton, Geoffrey}, year={2015}, month=May, pages={436–444} }

curl -L -H "Accept: application/x-bibtex" https://doi.org/10.48550/arXiv.1706.03762
→ @misc{https://doi.org/10.48550/arxiv.1706.03762, doi = {10.48550/ARXIV.1706.03762}, ...
   author = {Vaswani, Ashish and ...}, title = {Attention Is All You Need}, publisher = {arXiv}, year = {2017}, ...}

curl -L -H "Accept: text/x-bibliography; style=apa" https://doi.org/10.1038/nature14539
→ LeCun, Y., Bengio, Y., & Hinton, G. (2015). Deep learning. Nature, 521(7553), 436–444. https://doi.org/10.1038/nature14539

Nonexistent DOI → 404 text/html (DOI-not-found HTML page)
```

**What the outputs look like:**
- Crossref's CSL-JSON via `/transform` is essentially the full Crossref work JSON (it includes `indexed`, `license`, …).
- The Crossref BibTeX is a single line with a leading space, and its key is `LeCun_2015`.
- The DataCite BibTeX uses the URL as the key and `@misc`.
- Crossref also serves BibTeX directly via `https://api.crossref.org/works/{doi}/transform/application/x-bibtex`.

**Content types listed by the docs:**

| Content type | Supported by |
|---|---|
| CSL-JSON, BibTeX, `text/x-bibliography`, RDF XML/Turtle | Crossref, DataCite, mEDRA |
| RIS (`application/x-research-info-systems`) | Crossref, DataCite |
| unixref/unixsd XML | Crossref only |
| schema.org JSON-LD, DataCite XML | DataCite only |

`text/x-bibliography` takes `style=` (a CSL style id) and `locale=`.

**Recommendations:**
- Use CSL-JSON content negotiation as the **RA-agnostic fallback**, e.g. for DataCite, mEDRA, JaLC, KISTI.
- For Crossref DOIs, prefer `api.crossref.org/works/{doi}`. It gives richer fields (`updated-by`, `relation`, `ISSN`) and has documented rate limits.
- Do CiteProof's own formatting with citeproc-py and CSL styles locally rather than relying on `text/x-bibliography`. The doi.org rate limits are [UNVERIFIED].

---

## 8. Terms of use

- **Facts metadata:** Crossref states its metadata is generally free to reuse, with no sign-up needed for the public and polite pools. The specific CC0/"facts" licence wording was not re-fetched in this pass [UNVERIFIED]. Abstracts and references may carry publisher rights.
- **Expected etiquette** [VERIFIED-DOCS access-and-authentication and tips pages]:
  - identify yourself with `mailto` and a User-Agent
  - cache responses
  - back off on 429
  - avoid repeated identical requests
  - use the annual public data file or the Plus snapshot for bulk work

---

## 9. Implementation checklist (Python, no LLM)

- [ ] `CrossrefClient(mailto: str | None, plus_key: str | None)`:
  - `httpx` with HTTP/2, timeout about 20 s
  - UA `CiteProof/<ver> (https://github.com/citeproof/citeproof; mailto:<email>)`
  - adds `mailto=` to every request
- [ ] Separate limiters for `single` and `list`, initialised to the polite or public defaults and adjusted from the `x-rate-limit-*` and `x-concurrency-limit` headers. Log `x-api-pool`.
- [ ] `get_work(doi)` handling:
  - 404 → check `doi.org/ra`, then route to DataCite or mark not registered
  - 429 → backoff
  - 403 → abort with a message
  - 400 → parse the validation-failure message list
- [ ] `search(ref)`:
  - `query.bibliographic` = the raw reference string or title + authors + venue + year
  - optional `query.author`
  - `filter=from-pub-date:Y-1,until-pub-date:Y+1` only as a second pass, because the year may be wrong
  - `rows=10`
  - `select=DOI,title,author,issued,published-print,published-online,container-title,short-container-title,volume,issue,page,article-number,type,publisher,ISSN,ISBN,relation,updated-by,update-to,score`
  - Local re-scoring and a match threshold, with the evidence recorded.
- [ ] Retraction status from `updated-by`, with an optional RW CSV offline index.
- [ ] Preprint and published-version linking via `relation.is-preprint-of` / `has-preprint`.
- [ ] Normalisation:
  - titles: unescape HTML and strip `<i>`/`<sub>` JATS tags. Crossref titles can contain markup [UNVERIFIED-live in this pass, widely observed].
  - pages: convert en-dash to hyphen.
  - DOIs: lowercase for comparison.
- [ ] Test fixtures: save the JSON responses for nature14539, Wakefield, Surgisphere, an arXiv DOI (404 on Crossref; DataCite via `ra`) and `10.9999/doesnotexist.xyz`.

## Sources
- https://www.crossref.org/documentation/retrieve-metadata/rest-api/access-and-authentication/
- https://www.crossref.org/documentation/retrieve-metadata/rest-api/tips-for-using-the-crossref-rest-api/
- https://crossref.org/blog/announcing-changes-to-rest-api-rate-limits/
- https://community.crossref.org/t/refining-rest-api-limits-for-improved-stability-and-reliability/16137
- https://crossref.org/documentation/retrieve-metadata/retraction-watch/
- https://www.crossref.org/blog/retraction-watch-retractions-now-in-the-crossref-api/
- https://community.crossref.org/t/deprecating-retraction-watch-annotations-in-the-labs-api/15884
- https://gitlab.com/crossref/retraction-watch-data
- https://citation.doi.org/docs.html

---

## Corrections

Added in the completeness review of 2026-12-11.

1. **§5.4, Labs Retraction Watch endpoint.** This section shows only a HEAD request returning 405. File 07 §A.2 reports that a full GET of `https://api.labs.crossref.org/data/retractionwatch` returns 200 with `retractions.csv`. Crossref, however, says that endpoint is **no longer maintained and serves out-of-date data** [VERIFIED-DOCS https://www.crossref.org/labs/retraction-watch/]. Use only the GitLab CSV, re-checked today: HEAD 200, `content-length: 68817920`, with an `etag` that can drive `If-None-Match` [VERIFIED-LIVE].
2. **§5.4, licence.** File 07 read the GitLab README and the Crossref docs page and found **no data licence stated**. The licence is therefore still open. Download the CSV at runtime and do not redistribute it.
3. **Re-verified today [VERIFIED-LIVE]:**
   - The public pool headers (`public-single` 5/1s with concurrency 1, `public-array` 1/1s with concurrency 1).
   - The `updated-by` content for Wakefield: correction from RW, record 17269; retraction from RW, record 4036.
   - The `doi.org/ra` batch output (Crossref / DataCite / "DOI does not exist").
   - The docs table on the access-and-authentication page still lists 5/1, 1/1, 10/3, 3/3 and Plus 150.
