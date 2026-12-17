# 03 — OpenAlex API and Semantic Scholar Academic Graph (S2AG) API

Research date: 2026-12-11. Prepared for the CiteProof design.

Legend:
- **[VERIFIED-LIVE]**: observed in a real HTTP request made on 2026-12-11 (User-Agent `CiteProof/0.1 (https://github.com/citeproof/citeproof)`, no key, no email).
- **[VERIFIED-DOCS <url>]**: stated in current official documentation fetched on 2026-12-11.
- **[UNVERIFIED]**: could not be confirmed; do not rely on it without re-testing.

---

## TL;DR for implementers

| Topic | OpenAlex | Semantic Scholar |
|---|---|---|
| Base URL | `https://api.openalex.org` | `https://api.semanticscholar.org/graph/v1` |
| Auth | Optional API key (`api_key=` query param or `Authorization: Bearer`). No key = $0.10/day budget **shared per IP**; free key = $1/day | Optional `x-api-key` header (case-sensitive). No key = one shared global pool, which returned HTTP 429 almost continuously during testing |
| `mailto` / polite pool | **Gone since Feb 2026.** `mailto` is ignored | n/a |
| DOI lookup | `GET /works/doi:10.1038/nature14539` (**free**, costs $0) | `GET /paper/DOI:10.1038/nature14539` |
| Batch DOI lookup | `GET /works?filter=doi:A|B|C&per_page=100` (up to 100 values, $0.0001/call) | `POST /paper/batch` with `{"ids":[...]}` (up to 500 ids) |
| Title lookup | `filter=title.search:<title>` or `search.title=<title>` ($0.001/call) | `GET /paper/search/match?query=<title>` (one best hit + `matchScore`, 404 if none) |
| Fabricated title | `count: 0`, `results: []` | 404 `Title match not found` (per docs) |
| Retractions | `is_retracted`, `is_pulled`, `pull_notice_works[]`. **Pulled/retracted works are hidden from searches and lists unless `include_pulled=true`** | No retraction field found in the schema |
| Data license | CC0 | API License Agreement + data licenses (CC BY-NC / ODC-BY); attribution "Semantic Scholar" required |

Main risk: **Semantic Scholar without a key cannot be relied on.** Every unauthenticated success request we sent got 429 (see section 2.2). OpenAlex works without a key but is metered: about 100 searches/day per IP without a key, about 1,000/day with a free key. **DOI singleton lookups are free and unlimited** within the per-second limit.

---

## 1. OpenAlex

### 1.1 Authentication, budget, and rate limits (big 2025–2026 changes)

- OpenAlex now meters usage in **US dollars per day**, with each endpoint class priced separately. [VERIFIED-DOCS https://help.openalex.org/access/example-costs.md] [VERIFIED-LIVE: response headers]
  | Operation | Cost per 1,000 calls | Cost per call |
  |---|---|---|
  | Get single entity (`/works/{id}`, `/works/doi:...`) | Free | $0 |
  | List + filter (filters that don't search, e.g. `filter=doi:a|b`) | $0.10 | $0.0001 (1 credit) |
  | Search (`search=`, any `.search` filter such as `title.search`, `default.search`) | $1 | $0.001 (10 credits) |
  | Rerank add-on (`rerank=true`) | +$1 | |
  | Semantic search (`search.semantic=`) | $1 | |
  | Content download (cached PDF / GROBID TEI) | $10 | $0.01 |
- Daily budgets: **no key = $0.10/day**, shared by everyone on the same IP address. **Free key = $1/day.** Prepaid top-ups are available. Annual plans: Member $5k/yr ($20/day), Member+ $10k/yr ($100/day), Partner from $20k/yr ($200+/day). [VERIFIED-DOCS https://help.openalex.org/access/pricing.md]
  - Live keyless response `meta.notice`: *"No API key, so this request shares one free daily budget ($0.10) with everyone on your network's IP address. Get a free key with its own $1/day at https://openalex.org/settings/api ..."* [VERIFIED-LIVE]
  - The budget resets at midnight UTC. [VERIFIED-DOCS https://help.openalex.org/api/authentication.md]
  - A **new** free account spends its first $1 at no more than $0.10 per 5 minutes. This applies to accounts made on or after 3 Nov 2026. [VERIFIED-DOCS same]
- Sending the key works either way: `?api_key=KEY` or header `Authorization: Bearer KEY`. The docs say both are identical. [VERIFIED-DOCS https://help.openalex.org/api/authentication.md]
  - Getting a key: sign up at openalex.org, or `POST https://api.openalex.org/api-keys` with `{"email": "..."}`. OpenAlex emails a link, and the key works once the link is clicked. Until then, calls with the key get `403 key_not_activated`. Placeholder addresses are refused. CiteProof should **never** do this automatically. Let the user paste their own key via `OPENALEX_API_KEY`. [VERIFIED-DOCS same]
  - "One app, one key" policy: an app must not rotate several free keys to get past $1/day. Users may bring their own key for their own requests. [VERIFIED-DOCS same] For CiteProof, a CLI run locally by each user, this means **each user supplies their own key**.
- **Polite pool / `mailto` was removed in February 2026.** *"Before February 2026, OpenAlex used a 'polite pool' ... The `mailto` parameter is ignored."* [VERIFIED-DOCS https://help.openalex.org/api/deprecations.md] → Do not send `mailto`. This also keeps personal emails out of requests.
- Per-second limits: **10 req/s with no key (per IP)**, 30 req/s with a free key, 50 req/s on annual plans. Semantic search is limited to **1 req/s**. Searches with more than 5 boolean operators: 1 req/s keyless, 2 req/s with a free key. Before 27 June 2026 the limit was 100 req/s, so older docs are stale. [VERIFIED-DOCS https://help.openalex.org/api/authentication.md]
- 429 bodies include `"reason"`: one of `requests_per_second`, `broad_boolean_query`, `wide_or_filter`, `semantic_search`, `daily_budget`. They also include a `Retry-After` header. A per-second 429 costs nothing. [VERIFIED-DOCS same]
- Hard limits: 100 OR-values per filter; `per_page` max 100 (200 still accepted as deprecated legacy); basic paging up to 10,000 results; cursor paging past page 1 **requires a key** (without one you get a 401). GET URLs are limited to 8,190 bytes. [VERIFIED-DOCS https://help.openalex.org/api/authentication.md, https://help.openalex.org/api/paging.md, https://help.openalex.org/api/searching.md]
- `GET https://api.openalex.org/rate-limit?api_key=KEY` is free and reports budget, usage, and per-second limits. [VERIFIED-DOCS same]
- License: all data is **CC0**, commercial use included. [VERIFIED-DOCS https://help.openalex.org/access/pricing.md]

**Observed rate-limit response headers** (keyless) [VERIFIED-LIVE]:
```
x-ratelimit-limit: 1000                 # credits/day (=$0.10 keyless)
x-ratelimit-remaining: 990
x-ratelimit-credits-used: 0             # singleton DOI lookup = 0; search = 10; list/filter = 1
x-ratelimit-cost-usd: 0                 # 0.001 for search, 0.0001 for filter list
x-ratelimit-limit-usd: 0.1
x-ratelimit-remaining-usd: 0.099
x-ratelimit-prepaid-remaining-usd: 0
x-ratelimit-reset: 19259                # seconds to midnight UTC
```
`meta.cost_usd` also appears in list responses (e.g. `0.001` for a search, `0.0001` for a DOI OR filter). [VERIFIED-LIVE]

### 1.2 Get a work by DOI (singleton, free)

`GET https://api.openalex.org/works/doi:10.1038/nature14539?select=id,doi,display_name,title,publication_year,type,authorships,primary_location,biblio,ids,is_retracted,open_access,best_oa_location`

Equivalent forms (per docs): `/works/https://doi.org/10.1038/...`, `/works/W2919115771`. Not-found returns **HTTP 404** with:
```json
{"error": "Not Found", "message": "Work doi:10.9999/does-not-exist-xyz not found"}
```
[VERIFIED-LIVE]

Trimmed response for `10.1038/nature14539` [VERIFIED-LIVE]:
```json
{
  "id": "https://openalex.org/W2919115771",
  "doi": "https://doi.org/10.1038/nature14539",
  "display_name": "Deep learning",
  "title": "Deep learning",
  "publication_year": 2015,
  "type": "review",
  "authorships": [
    {"author_position": "first",
     "author": {"id": "https://openalex.org/A5001226970", "display_name": "Yann LeCun",
                "orcid": "https://orcid.org/0000-0002-1992-2684"},
     "institutions": [{"display_name": "Meta (United States)", "ror": "https://ror.org/01zbnvs85", "...": "..."}],
     "countries": ["US"], "is_corresponding": true,
     "raw_author_name": "Yann LeCun",
     "raw_affiliation_strings": ["..."], "affiliations": [ ... ]},
    {"author_position": "middle", "author": {"display_name": "Yoshua Bengio", "...": "..."}, "raw_author_name": "Yoshua Bengio"}
  ],
  "primary_location": {
    "id": "doi:10.1038/nature14539", "is_oa": false,
    "landing_page_url": "https://doi.org/10.1038/nature14539", "pdf_url": null,
    "source": {"id": "https://openalex.org/S137773608", "display_name": "Nature",
               "issn_l": "0028-0836", "issn": ["0028-0836","1476-4687"],
               "is_in_doaj": false, "is_core": true, "is_suspected_hijacked": false,
               "host_organization": "...", "host_organization_name": "..."}
  },
  "biblio": {"volume": "521", "issue": "7553", "first_page": "436", "last_page": "444"},
  "ids": {"openalex": "https://openalex.org/W2919115771", "doi": "https://doi.org/10.1038/nature14539",
          "mag": "2919115771", "pmid": "https://pubmed.ncbi.nlm.nih.gov/26017442"},
  "is_retracted": false,
  "open_access": {"is_oa": true, "oa_status": "green",
                  "oa_url": "https://hal.science/hal-04206682v1/file/Lecun2015.pdf",
                  "any_repository_has_fulltext": true},
  "best_oa_location": {"id": "pmh:oai:HAL:hal-04206682v1", "is_oa": true,
                       "landing_page_url": "https://hal.science/hal-04206682",
                       "pdf_url": "https://hal.science/hal-04206682v1/file/Lecun2015.pdf",
                       "source": {"display_name": "HAL"}}
}
```
Notes:
- `type` for this Nature paper is `"review"`, not `"article"`. Map types carefully. [VERIFIED-LIVE]
- `primary_location.source` contains `is_suspected_hijacked`, which is useful for flagging hijacked journals. [VERIFIED-LIVE]
- `biblio` fields are **all strings**. `first_page` may hold an article number. [VERIFIED-DOCS https://help.openalex.org/data/works/attributes.md]
- `display_name` and `title` are identical. Both can be null (about 2.3M works). `alternate_titles` holds translated titles and is searched by `title.search`. [VERIFIED-DOCS same]

Trimmed response for the arXiv DOI of "Attention Is All You Need" (`/works/doi:10.48550/arxiv.1706.03762`) [VERIFIED-LIVE]:
```json
{"display_name": "Attention Is All You Need", "publication_year": 2017, "type": "conference-paper",
 "biblio": {"volume": "30", "issue": null, "first_page": "5998", "last_page": "6008"},
 "ids": {"openalex": "https://openalex.org/W2626778328", "doi": "https://doi.org/10.48550/arxiv.1706.03762",
         "mag": "2626778328", "arxiv": "https://arxiv.org/abs/1706.03762"},
 "primary_location": {"source": {"display_name": "neural information processing systems"}},
 "locations": [
   {"id": "pmh:oai:proceedings.neurips.cc:2017/3f5e...", "source": {"display_name": "neural information processing systems"}, "version": "publishedVersion"},
   {"id": "pmh:oai:arXiv.org:1706.03762", "source": {"display_name": "arXiv"}, "version": "submittedVersion"},
   {"id": "doi:10.65215/r5bs2d54", "source": null, "version": "submittedVersion"}
 ]}
```
Authors from that record, shown as `display_name | raw_author_name` pairs: `Niki Jitendra Parmar | Niki Parmar`, `Aidan N. Gomez | Aidan N.Gomez`, `Łukasz Kaiser | Lukasz Kaiser`. **`author.display_name` is the disambiguated canonical author name and can differ from the printed byline. `raw_author_name` is the name as printed in the source.** Compare the user's BibTeX against `raw_author_name` first, then `display_name`. [VERIFIED-LIVE]

Observation: OpenAlex merges the arXiv preprint and the NeurIPS paper into one work. The `doi` is the arXiv DOI, but `primary_location`, `type`, and `biblio` come from NeurIPS. CiteProof should not treat this as a mismatch. Read `locations[].version` and `locations[].source.display_name` to pick the version the user cited. [VERIFIED-LIVE]

Observation: the work also carried 8 spurious `doi:10.65215/...` locations with `source: null`. Treat locations with a null source as low-trust. [VERIFIED-LIVE]

### 1.3 Batch DOI lookup (list + filter, $0.0001/call)

`GET /works?filter=doi:10.1038/nature14539|10.48550/arxiv.1706.03762|10.9999/nonexistent&select=id,doi,display_name&per_page=100`

Result: `meta.count: 2`. The non-existent DOI is simply absent, so match results back to inputs by normalized `doi`. `meta.cost_usd: 0.0001`, `x-ratelimit-credits-used: 1`. [VERIFIED-LIVE]

The `doi:` filter matches the work's own DOI **or any location's DOI**, so a preprint or secondary DOI finds the merged work. Short and URL DOI forms both work, case-insensitively. Up to 100 values. [VERIFIED-DOCS https://help.openalex.org/data/works/attributes.md] Quote any DOI that contains a comma: `doi:"10.5675/hywa_2012,4_3"`. [VERIFIED-DOCS https://help.openalex.org/api/filtering.md]

Recommendation: for many DOIs, batch 100 per request and pay $0.0001 instead of making 100 free singleton calls (slower). Both options are cheap. Singletons are free but count against the per-second limit (10/s keyless).

### 1.4 Title / free-text search ($0.001/call)

| Form | Observed OQL translation | Notes |
|---|---|---|
| `search=attention is all you need` | `filter=fulltext.search:...` "in the title, abstract, or full text" | **Too broad for reference matching**: it searches full text too. [VERIFIED-LIVE] |
| `filter=title.search:attention is all you need` | `display_name.search:...` "in the title" | Recommended for title verification. Returns `count: 172`, and the top hit is the correct W2626778328. [VERIFIED-LIVE] |
| `search.title=attention is all you need` | "in the title", count 172 | Parameter form; also works. [VERIFIED-LIVE] |
| `search.title_and_abstract=`, `search.title_abstract_keywords=` | | [VERIFIED-DOCS https://help.openalex.org/api/searching.md] |
| `search.exact=` / `title.search.exact:` | | Unstemmed; wildcards allowed. [VERIFIED-DOCS same] |
| `search.semantic=` | | Embedding search (Qwen3-Embedding-0.6B), max 50 results, max 2,000 characters input, 1 req/s, only 17 filters allowed. [VERIFIED-DOCS https://help.openalex.org/api/semantic-search.md] |
| `default.search` | | Mentioned on the pricing page as a `.search` filter that is billed as a search. Its exact semantics are not documented on the pages fetched. [UNVERIFIED semantics] |

- `meta.x_query.oql` in every list response shows how the query was interpreted. Log it in the evidence trail. [VERIFIED-LIVE]
- Search behavior: stemming, stop-word removal, case and accent insensitivity, whole words only. A `?` at the end of a pasted title is treated as punctuation. `AND`/`OR`/`NOT` must be uppercase, so **lowercase or strip literal uppercase `AND`/`OR`/`NOT` in user titles** before searching. The default `search` rejects wildcards with a 400. [VERIFIED-DOCS https://help.openalex.org/api/searching.md]
- Title filters need no quoting, and a comma stays part of the text unless the next filter starts right after it. [VERIFIED-DOCS https://help.openalex.org/api/filtering.md]
- Searches are cut off at 5 s. In that case `meta.timed_out: true` and the results are incomplete. [VERIFIED-DOCS https://help.openalex.org/api/searching.md]
- `relevance_score` is returned on search results (the top hit scored 296.1 for the query above). [VERIFIED-LIVE]

**Fabricated title test** [VERIFIED-LIVE]:
`GET /works?filter=title.search:Quantum gradient flows for hyperbolic sheaf transformers in marine phenology&per_page=3`
→ `{"meta": {"count": 0, ...}, "results": []}`

### 1.5 Retractions — critical detail

- `is_retracted` is derived from Retraction Watch (read daily, via Crossref), Crossref and PubMed retraction notices, and titles that start with "Retracted". `is_pulled` also covers withdrawn and removed works. `pull_notice_works[]` links to the retraction notice. [VERIFIED-DOCS https://help.openalex.org/data/works/attributes.md]
- **Pulled works are excluded from lists, searches, and counts unless you add `include_pulled=true`. A lookup by ID or DOI always shows them.** [VERIFIED-DOCS same]
- Live test, Wakefield 1998 (`10.1016/S0140-6736(97)11096-0`) [VERIFIED-LIVE]:
  ```json
  {"id":"https://openalex.org/W2117847125",
   "display_name":"RETRACTED: Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and pervasive developmental disorder in children",
   "is_retracted":true,"is_pulled":true,
   "pull_notice_works":[{"id":"https://openalex.org/W4245876183","display_name":"Retraction—Ileal-lymphoid-...","link_type":"retraction"}],
   "publication_year":1998}
  ```
  A `title.search` for the same title **without** `include_pulled=true` returned 4 hits: the retraction notice and other non-retracted records, **not the retracted work itself**. **With** `include_pulled=true` it returned 5 hits, and the top hit was the retracted work (`is_retracted: true`). [VERIFIED-LIVE]
- **CiteProof must always send `include_pulled=true` on title searches.** Otherwise a retracted reference looks like a missing or hallucinated one, or gets matched to its retraction notice.

### 1.6 `select`

- Only root-level fields can be selected: `select=id,open_access` works, but `select=open_access.is_oa` is an error. [VERIFIED-DOCS https://help.openalex.org/api/selecting-fields.md]
- Works on list and singleton endpoints, but not on group_by or autocomplete. [VERIFIED-DOCS same]
- A recommended `select` for verification: `id,doi,display_name,publication_year,publication_date,type,authorships,primary_location,locations,biblio,ids,is_retracted,is_pulled,pull_notice_works,open_access,best_oa_location,alternate_titles`. Every field in the live `select` in section 1.2 was accepted. [VERIFIED-LIVE: every field listed was accepted. `/works/W2626778328?select=id,publication_date,alternate_titles,is_pulled` → `{"publication_date":"2017-06-12","alternate_titles":[],"is_pulled":false}`. `publication_date` is the arXiv v1 date here, not the NeurIPS date, so prefer `publication_year` plus the location when comparing.]

### 1.7 Other 2025–2026 changes relevant to CiteProof

- `host_venue` was removed. Use `primary_location.source.display_name`. [VERIFIED-DOCS https://help.openalex.org/api/deprecations.md]
- The `volume` *object* was removed on 14 Nov 2026 and replaced by `parent_works` (a chapter's book now appears with `link_type: "subwork"`). **`biblio.volume` is unchanged.** [VERIFIED-DOCS same]
- "Relationships" were renamed to "link types" on 7 Dec 2026. The old works filter names are still read until 1 Mar 2027. [VERIFIED-DOCS same]
- `corpus=` parameter added Aug 2026; `include_xpac` is deprecated. [VERIFIED-DOCS same]
- Full text: `content_urls.pdf` / `content_urls.grobid_xml` (needs a key, $0.01 per download). This could feed GROBID-based processing without running GROBID locally. [VERIFIED-DOCS https://help.openalex.org/data/works/attributes.md]
- Docs for agents: https://help.openalex.org/llms.txt (every help page has a `.md` version). [VERIFIED-LIVE]

---

## 2. Semantic Scholar Academic Graph API

### 2.1 Endpoints, auth, and IDs

Base URL: `https://api.semanticscholar.org/graph/v1`. The live OpenAPI spec is at `https://api.semanticscholar.org/graph/v1/swagger.json` (version "1.0"). [VERIFIED-LIVE]

Endpoints listed in the live swagger on 2026-12-11 [VERIFIED-LIVE]:
```
GET  /paper/{paper_id}                 GET  /paper/search            GET /paper/search/bulk
GET  /paper/search/match               POST /paper/batch             GET /paper/autocomplete
GET  /paper/{paper_id}/authors|citations|references
GET  /paper/{paper_id}/full-document   (PDF text via PaddleOCR-VL 1.6; 404 if not redistributable)
GET  /snippet/search                   GET /author/search, /author/{id}, /author/{id}/papers, POST /author/batch
GET  /patent/search, /patent/{ucid}, /patent/outbound-citations/{paper_id}
```
`/full-document` and the `/patent/*` endpoints appear in the live swagger. We found no release-note announcement for them; treat them as new and subject to change. [VERIFIED-LIVE in spec; not called]

- **Auth**: optional API key in header **`x-api-key`** (case-sensitive). [VERIFIED-DOCS swagger `info.description`; https://www.semanticscholar.org/product/api/tutorial] Keys are requested via the form at https://www.semanticscholar.org/product/api#api-key-form and arrive by email. [VERIFIED-DOCS https://www.semanticscholar.org/product/api]
- **Paper ID forms** accepted in `/paper/{paper_id}`, `/paper/batch`, and `snippet/search?paperIds=`: `<40-hex sha>`, `CorpusId:<int>`, `DOI:<doi>`, `ARXIV:<id>`, `MAG:<id>`, `ACL:<id>`, `PMID:<id>`, `PMCID:<id>`, `URL:<url>` (semanticscholar.org, arxiv.org, aclweb.org, acm.org, biorxiv.org, ...). [VERIFIED-DOCS swagger] The prefix appears to be case-insensitive (the docs example uses `arXiv:1706.03762`). [UNVERIFIED beyond the doc example; we used `ARXIV:` live]
- `fields` is a comma-separated query parameter. Without it you get only `paperId` and `title`. Use dot notation for sub-fields (`authors.url`, `citations.title`). [VERIFIED-DOCS swagger]

### 2.2 Rate limits (BLOCKER without a key)

- Official overview: *"Most Semantic Scholar endpoints are available to the public without authentication, but they are rate-limited to 1000 requests per second shared among all unauthenticated users. Requests may also be further throttled during periods of heavy use."* ... *"The introductory rate limit for an API key is 1 RPS on all endpoints."* [VERIFIED-DOCS https://www.semanticscholar.org/product/api]
- Tutorial: unauthenticated users *"share a single API key"*, and a key gives *"1 request per second rate across all endpoints"*. Higher rates are possible after review. [VERIFIED-DOCS https://www.semanticscholar.org/product/api/tutorial] A third-party search snippet quoted the tutorial as "5,000 requests per 5 minutes" for unauthenticated users; we could not see that text on the page we fetched. [UNVERIFIED]
- **Live experience (keyless, 2026-12-11, about 18:39–19:15 UTC)** [VERIFIED-LIVE]:
  - Successful-path requests got HTTP 429 most of the time: `/paper/ARXIV:1706.03762` needed 8 attempts over about 3 minutes; `/paper/search` failed 22 of 22 attempts across two runs (about 13 minutes of backoff in total); `/snippet/search` failed 22 of 22 attempts (about 14 minutes); `/paper/batch` succeeded on the 3rd attempt; `/paper/search/match` succeeded on the 1st attempt.
  - 429 body: `{"message": "Too Many Requests. Please wait and try again or apply for a key for higher rate limits. https://www.semanticscholar.org/product/api#api-key-form", "code": "429"}`, with header `x-amzn-errortype: TooManyRequestsException`. **No `Retry-After` and no rate-limit headers** are sent (AWS API Gateway + CloudFront).
  - Curiously, requests that ended in **404** (DOI not found, title match not found) usually came back on the first attempt.
- License: requests must not *"exceed reasonable request volume"* or circumvent rate limits. AI2 may suspend access. [VERIFIED-DOCS https://www.semanticscholar.org/product/api/license]

**Implication:** CiteProof must treat S2 as an **optional, key-gated secondary source**. Without `S2_API_KEY`, either skip S2 or use it at most opportunistically (one attempt with a short backoff), and never let a 429 count as "paper not found". With a key, throttle to **≤ 1 request/s globally** (token bucket) and prefer `/paper/batch` (up to 500 ids per call).

### 2.3 Paper by ID

`GET /paper/ARXIV:1706.03762?fields=title,authors,year,venue,publicationVenue,externalIds,publicationTypes,journal,isOpenAccess,openAccessPdf,tldr,publicationDate,corpusId,url,abstract` → 200 [VERIFIED-LIVE]
```json
{
  "paperId": "204e3073870fae3d05bcbc2f6a8e263d9b72e776",
  "externalIds": {"DBLP": "conf/nips/VaswaniSPUJGKP17", "MAG": "2963403868", "ArXiv": "1706.03762",
                  "DOI": "10.48550/arXiv.1706.03762", "CorpusId": 13756489},
  "corpusId": 13756489,
  "publicationVenue": {"id": "d9720b90-d60b-48bc-9df8-87a30b9a60dd", "name": "Neural Information Processing Systems",
                       "type": "conference", "alternate_names": ["Neural Inf Process Syst","NeurIPS","NIPS"],
                       "url": "http://neurips.cc/"},
  "url": "https://www.semanticscholar.org/paper/204e3073870fae3d05bcbc2f6a8e263d9b72e776",
  "title": "Attention is All you Need",
  "venue": "Neural Information Processing Systems",
  "year": 2017,
  "isOpenAccess": true,
  "openAccessPdf": {"url": "https://arxiv.org/pdf/1706.03762", "status": "CLOSED", "license": null,
                    "disclaimer": "Notice: Paper or abstract available at https://arxiv.org/abs/1706.03762, which is subject to the license by the author or copyright owner ..."},
  "tldr": {"model": "tldr@v2.0.0", "text": "A new simple network architecture, the Transformer, based solely on attention mechanisms, ..."},
  "publicationTypes": ["JournalArticle", "Conference"],
  "publicationDate": "2017-06-12",
  "journal": {"pages": "5998-6008"},
  "authors": [{"authorId": "40348417", "name": "Ashish Vaswani"}, {"authorId": "1846258", "name": "Noam Shazeer"},
              {"authorId": "3877127", "name": "N. Parmar"}, {"authorId": "39328010", "name": "J. Uszkoreit"},
              {"authorId": "145024664", "name": "L. Jones"}, {"authorId": "19177000", "name": "Aidan N. Gomez"},
              {"authorId": "40527594", "name": "L. Kaiser"}, {"authorId": "3443442", "name": "I. Polosukhin"}],
  "abstract": "The dominant sequence transduction models are based on complex recurrent or convolutional neural networks ..."
}
```
Observations [VERIFIED-LIVE]:
- **The title is case-mangled** ("Attention is All you Need"), and **author names are often abbreviated** ("N. Parmar", "L. Kaiser"). Do **not** use S2 as the source of truth for title casing or full given names. Use it only for existence, IDs, and year/venue corroboration.
- `journal` is present but contains only `pages` (no `name`/`volume`) for this conference paper. `journal.name`/`journal.volume` are optional ("if available"). [VERIFIED-DOCS swagger]
- `openAccessPdf.status` was `"CLOSED"` even though `isOpenAccess: true` and the URL is the arXiv PDF. Don't infer OA status from `openAccessPdf.status`.
- `publicationTypes` can contain both `JournalArticle` and `Conference`, which is unreliable for BibTeX entry-type decisions.
- `externalIds` keys are limited to ArXiv, MAG, ACL, PubMed, Medline, PubMedCentral, DBLP, DOI (plus CorpusId observed). [VERIFIED-DOCS swagger]
- No `retracted` / `isRetracted` field exists in the FullPaper schema. Use OpenAlex/Crossref/Retraction Watch for retractions. [VERIFIED-DOCS swagger]
- `abstract` *"may be missing even if we display an abstract on the website"* for legal reasons. [VERIFIED-DOCS swagger]

**DOI lookup of `10.1038/nature14539` (LeCun et al., "Deep learning", Nature 2015) returned 404** `{"error":"Paper with id DOI:10.1038/nature14539 not found"}`. The uppercase variant gave the same result. `/paper/batch` returned `null` for it, and two `/paper/search/match` attempts ("Deep learning" with `year=2015&venue=Nature`, and "Deep learning LeCun Bengio Hinton") returned `Title match not found`. [VERIFIED-LIVE] We cannot tell whether S2's DOI index lacks this record or the 404 is a throttling artifact (404s were never rate-limited). **Implication: an S2 404 is NOT evidence that a reference is fabricated.** Coverage gaps exist even for famous papers.

### 2.4 Title match: `/paper/search/match`

`GET /paper/search/match?query=Attention is all you need&fields=title,year,authors,externalIds,venue` → 200 [VERIFIED-LIVE]
```json
{"data": [{"paperId": "204e3073870fae3d05bcbc2f6a8e263d9b72e776",
           "externalIds": {"ArXiv": "1706.03762", "DOI": "10.48550/arXiv.1706.03762", "CorpusId": 13756489, "...": "..."},
           "title": "Attention is All you Need", "venue": "Neural Information Processing Systems", "year": 2017,
           "authors": [{"authorId": "40348417", "name": "Ashish Vaswani"}, "..."],
           "matchScore": 132.96643}]}
```
Fabricated title (`query=Quantum gradient flows for hyperbolic sheaf transformers in marine phenology`) → **HTTP 404** `{"error":"Title match not found"}`. [VERIFIED-LIVE]

- Returns only the single best hit. `matchScore` is a float (the schema says integer) and has no documented scale. Always re-score locally (normalized title similarity, author overlap, year). [VERIFIED-LIVE / VERIFIED-DOCS swagger]
- Supports the same filters as `/paper/search`: `year`, `publicationDateOrYear`, `venue`, `fieldsOfStudy`, `publicationTypes`, `openAccessPdf`, `minCitationCount`. "No special query syntax is supported." [VERIFIED-DOCS swagger]
- Recommendation: don't pass `venue`/`year` filters to `match`. Those are exactly the fields that may be wrong in a user's citation, and in our test they could only hurt recall. Compare them after the fact instead.

### 2.5 Relevance search: `/paper/search`

`GET /paper/search?query=...&fields=...&offset=0&limit=<=100` → `{"total": N, "offset": 0, "next": 10, "data": [...]}`. Returns at most 1,000 relevance-ranked results. Hyphenated query terms yield no matches, so replace hyphens with spaces. Fabricated queries return `total=0`. [VERIFIED-DOCS swagger] All 22 live attempts got 429. [NOT LIVE-VERIFIED]

### 2.6 Batch: `POST /paper/batch`

```
POST /paper/batch?fields=title,year,externalIds,journal
Content-Type: application/json
{"ids":["ARXIV:1706.03762","DOI:10.1038/nature14539","DOI:10.9999/nonexistent","CorpusId:13756489"]}
```
Response (200) — **an array aligned to the input order, with `null` for unresolved ids** [VERIFIED-LIVE]:
```json
[{"paperId":"204e3073...","externalIds":{...},"title":"Attention is All you Need","year":2017,"journal":{"pages":"5998-6008"}},
 null,
 null,
 {"paperId":"204e3073...","title":"Attention is All you Need", "...": "..."}]
```
- `fields` is a **query** parameter, not a body field. Limits: 500 ids per call, 10 MB per response, 9,999 citations. [VERIFIED-DOCS swagger]
- Mixed ID types in one batch work. [VERIFIED-LIVE]

### 2.7 Snippet search: `/snippet/search`

`GET /snippet/search?query=<text>&limit=<=1000>[&paperIds=DOI:...,CorpusId:...][&fields=snippet.text,...][&year=][&venue=][&authors=][&insertedBefore=]`

- Returns roughly 500-word excerpts from a paper's title, abstract, and body (excluding figure captions and the bibliography). Default limit is 10, max 1000. `paperIds` takes up to about 100 IDs. `authors` filtering is fuzzy and AND-combined (max 10 names). [VERIFIED-DOCS swagger]
- Response schema [VERIFIED-DOCS swagger; not live-verified]:
  ```json
  {"data": [{"snippet": {"text": "...", "snippetKind": "title|abstract|body", "section": "...",
                         "snippetOffset": {...},
                         "annotations": {"sentences": [{"start":0,"end":120}],
                                         "refMentions": [{"start":..,"end":..,"matchedPaperCorpusId":"..."}]}},
             "score": 0.87,
             "paper": {"corpusId": "...", "title": "...", "authors": [...],
                       "openAccessInfo": {"license": "...", "status": "...", "disclaimer": "..."}}}],
   "retrievalVersion": "..."}
  ```
- Usefulness for CiteProof: with `paperIds=<resolved id>` and `query=<the claim sentence from the manuscript>`, it gives a non-LLM way to retrieve candidate supporting passages from the cited paper. `annotations.refMentions[].matchedPaperCorpusId` also exposes in-text citation links. This is optional, key-dependent, and coverage is limited to papers S2 has full text for.
- **Live status: every keyless attempt returned 429** (22 attempts over two runs, 18:53–19:07 UTC). The docs don't say whether a key is required for this endpoint, and third-party sources disagree. [UNVERIFIED whether keyless access works at all]

### 2.8 Terms / license

- API License Agreement (last updated May 17, 2023): limited, non-exclusive, terminable license. S2 Data is governed by its own licenses (**CC BY-NC** or **ODC-BY**) plus third-party content licenses. **Attribution to "Semantic Scholar" is required** on the website or in published materials. Scientific publications using it should cite *The Semantic Scholar Open Data Platform* (arXiv:2301.10140). Licensees must not "repackage, sell, rent, lease, lend, distribute, or sublicense the API", must not exceed reasonable request volume, and must keep API keys private. [VERIFIED-DOCS https://www.semanticscholar.org/product/api/license]
- For CiteProof (open source): do **not** ship a shared S2 key in the repo. Each user supplies `S2_API_KEY`. Add "Data from Semantic Scholar" attribution in reports/README. Avoid redistributing S2-derived data in bulk (for example, as cached datasets in the repo), because of the CC BY-NC components. A local per-user cache is fine. [Recommendation; license interpretation is not legal advice]
- `allenai/s2-folks` (FAQ/issues repo) was archived on 2025-01-27. [VERIFIED-DOCS https://github.com/allenai/s2-folks/blob/main/FAQ.md]

---

## 3. Implementation recommendations for CiteProof

1. **Source priority for metadata verification** (no LLM needed):
   - DOI present → OpenAlex `/works/doi:{doi}` (free) alongside Crossref (covered in another note). A 404 from OpenAlex is a strong but not conclusive signal; confirm with Crossref and doi.org resolution.
   - No DOI → OpenAlex `filter=title.search:{normalized title}&include_pulled=true&per_page=5&select=...`, then local fuzzy scoring (title token-set ratio, first-author surname match against `raw_author_name` and `author.display_name`, year ±1, venue similarity against `primary_location.source.display_name` and every `locations[].source.display_name`).
   - S2 only if `S2_API_KEY` is set: `/paper/search/match` as a second opinion, `/paper/batch` for arXiv/DBLP/ACL/PMID cross-IDs.
2. **"Hallucinated" verdict rule**: flag a reference as likely fabricated only when *all* configured sources return no match above threshold. **Never** count 429/5xx/timeouts as "not found". Record them as `UNVERIFIABLE (source unavailable)`. S2 404s can be false negatives (see 2.3).
3. **Always send `include_pulled=true`** on OpenAlex list/search requests. Surface `is_retracted`, `is_pulled`, and `pull_notice_works[].id` as a high-severity finding with evidence.
4. **Evidence trail**: store request URL (with the key redacted), timestamp, HTTP status, `meta.x_query.oql` (OpenAlex), `matchScore` (S2), work ID (`W...`/`paperId`/`corpusId`), and the fields compared.
5. **HTTP client**: one shared `httpx` client per source. Keep the User-Agent `CiteProof/<ver> (+repo URL)` and add no email. Use a token bucket (OpenAlex ≤ 8 req/s keyless / ≤ 25 req/s keyed; S2 ≤ 1 req/s keyed, about 1 req per 3–5 s with jittered exponential backoff keyless, max 2–3 tries). Honor OpenAlex `Retry-After`; S2 sends none.
6. **Budget awareness (OpenAlex)**: read `x-ratelimit-remaining-usd`. When the keyless budget ($0.10 ≈ 100 searches/day, shared per IP — a whole university NAT may share it!) runs low, warn the user to set `OPENALEX_API_KEY`. Prefer DOI singletons (free) and DOI OR-batches ($0.0001) over searches ($0.001).
7. **Persistent cache** (e.g. SQLite keyed by normalized DOI/title + source + fields) with a TTL (e.g. 30 days, 1 day for retraction status) to avoid re-spending budget across runs.
8. **Normalization before search**: strip LaTeX markup/braces, lowercase uppercase `AND`/`OR`/`NOT` operator words (OpenAlex), replace hyphens with spaces (S2), drop a trailing `?`/`.`, and keep the URL under 8 KB.
9. **Don't trust casing/given names from S2.** Take canonical title casing from Crossref/OpenAlex, and author names from OpenAlex `raw_author_name` or Crossref.
10. **Preprint/published merging**: OpenAlex merges versions (the arXiv DOI maps to the NeurIPS-located work). Use `locations[].version` and `source` to detect "cited the preprint but a published version exists" (a useful suggestion feature).
11. **Config**: `OPENALEX_API_KEY` (sent as `Authorization: Bearer`, so it doesn't leak into logged URLs) and `S2_API_KEY` (`x-api-key`). Both optional. Document clearly that S2 is effectively unavailable without a key.

## 4. Open questions / blockers

- **S2 without a key is practically unusable** (constant 429s). `/paper/search` and `/snippet/search` could not be live-verified. Re-test once a key is available.
- S2 is missing `DOI:10.1038/nature14539`. Re-test with a key to rule out throttling artifacts.
- OpenAlex `default.search` semantics were not documented on the pages fetched (the pricing page only names it as a billed `.search` filter). Use `title.search` / `search.title` instead.
- OpenAlex's keyless budget is per IP. CI tests should mock HTTP (record fixtures) rather than call live APIs.

## 5. Sources

- https://help.openalex.org/llms.txt
- https://help.openalex.org/api/authentication.md
- https://help.openalex.org/access/pricing.md
- https://help.openalex.org/access/example-costs.md
- https://help.openalex.org/api/searching.md
- https://help.openalex.org/api/semantic-search.md
- https://help.openalex.org/api/filtering.md
- https://help.openalex.org/api/selecting-fields.md
- https://help.openalex.org/api/paging.md
- https://help.openalex.org/api/deprecations.md
- https://help.openalex.org/data/works/attributes.md
- https://api.semanticscholar.org/graph/v1/swagger.json
- https://www.semanticscholar.org/product/api
- https://www.semanticscholar.org/product/api/tutorial
- https://www.semanticscholar.org/product/api/license
- https://github.com/allenai/s2-folks/blob/main/FAQ.md


---

## Corrections

Added in the completeness review of 2026-12-11. Requests were keyless, with UA `CiteProof/0.1 (...)`.

1. **§1.5, scope of `include_pulled`.** Identifier filters return pulled works even **without** `include_pulled=true`. Test: `GET /works?filter=doi:10.1016/S0140-6736(97)11096-0|10.1038/nature14539&select=id,doi,is_pulled` returned **both** works, including Wakefield with `is_pulled: true`, at `meta.cost_usd: 0.0001` [VERIFIED-LIVE]. This matches 07 §A.3, which quotes pulled.md: "Filters on `doi:`, `pmid:` etc. also bring them back". The exclusion therefore applies to **search** and non-identifier filters. Recommendation unchanged: always send `include_pulled=true` on list calls. It is harmless on DOI batches and essential on title searches.
2. **§1.1, headers.** Re-checked live on a singleton: `x-ratelimit-cost-usd: 0`, `x-ratelimit-credits-used: 0`, `x-ratelimit-limit: 1000`, `x-ratelimit-limit-usd: 0.1`, `x-ratelimit-remaining-usd: 0.0917`. There is also a header **`x-ratelimit-onetime-remaining`** that this file did not list. Its meaning is undocumented here [UNVERIFIED]. The shared per-IP budget was already about 8% spent by 19:xx UTC.
3. **§2.3, S2 missing `DOI:10.1038/nature14539`.** This is **not a throttling artifact**. Re-tested: `GET /paper/DOI:10.1038/nature14539` → 404 again. In one `POST /paper/batch` call the same DOI came back `null` while `DOI:10.1016/S0140-6736(97)11096-0` in the same batch resolved (paperId `8b65041f…`, CorpusId 439791) [VERIFIED-LIVE]. S2's DOI index has a real gap for this record. This confirms that an S2 miss is never evidence of fabrication.
4. **New observation, S2 and retractions.** S2's title for Wakefield is `"Ileal-lymphoid-nodular hyperplasia, …"`, **without** the `RETRACTED:` stamp that Crossref and OpenAlex carry [VERIFIED-LIVE]. This differs from 07's Surgisphere example, where S2's title had the stamp. Do not use S2 titles as a retraction signal, and do not let a stamped title from one source and an unstamped title from another lower the title-similarity score. Strip `RETRACTED:` / `WITHDRAWN:` prefixes before comparing.
