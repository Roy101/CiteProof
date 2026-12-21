# 07: Retraction detection, publisher and other permitted sources, evidence-grounded claim verification

> **Superseded in part by the design decisions of 2026-12-11** (`docs/SPEC.md`, REQUIREMENTS.md §2, ARCHITECTURE.md ADR-001/002/004). There is no AI/ML at runtime: GROBID, CERMINE, AnyStyle, PyMuPDF/pymupdf4llm, embeddings, NLI and LLMs are excluded, and the "claims" extra (semantic claim verification) is dropped. PDF extraction is the deterministic pdfplumber + pypdfium2 path of note 08 only; hishel, aiolimiter, unidecode and pybtex-as-`.bst`-renderer are not used. Where this note says otherwise, it is kept only as background evidence.

Research date: 2026-12-11. Live tests ran from the lab machine with `User-Agent: CiteProof/0.1 (https://github.com/citeproof/citeproof)`. No personal email was sent anywhere. The one Unpaywall test used the placeholder `citeproof-test@example.org`.

Legend:
- **[VERIFIED-LIVE]**: observed in a real HTTP response today.
- **[VERIFIED-DOCS url]**: stated in official documentation fetched today.
- **[UNVERIFIED]**: not confirmed. Treat it as an assumption.

Test fixtures used throughout:

| Case | DOI | PMID / PMCID | OpenAlex |
|---|---|---|---|
| Wakefield 1998 (retracted 2010; partial retraction 2004) | `10.1016/S0140-6736(97)11096-0` | 9500320 | W2117847125 |
| Wakefield retraction notice (2010) | `10.1016/S0140-6736(10)60175-4` | 20137807 | W4245876183 |
| Surgisphere / Mehra Lancet 2020 (retracted) | `10.1016/S0140-6736(20)31180-6` | 32450107 / PMC7255293 | W3027680906 |
| Unretracted CC BY PMC control | `10.1002/glia.70273` | 43157935 / PMC13849428 | - |

---

## Part A: Retraction detection

### A.1 Crossref REST API (`updated-by` / `update-to`). This includes Retraction Watch data and is the primary source.

**Status.** Crossref acquired the Retraction Watch (RW) database in Sept 2023. RW retractions are now merged into the Crossref REST API `works` route with `source: "retraction-watch"`, alongside publisher-deposited Crossmark updates (`source: "publisher"`). [VERIFIED-DOCS https://www.crossref.org/documentation/retrieve-metadata/retraction-watch/] [VERIFIED-LIVE]

**Single-DOI lookup (the main path).**
```
GET https://api.crossref.org/works/{doi}?mailto=<user-configured>
```
Observed for Wakefield [VERIFIED-LIVE]:
```json
"message": {
  "DOI": "10.1016/s0140-6736(97)11096-0",
  "type": "journal-article",
  "title": ["RETRACTED: Ileal-lymphoid-nodular hyperplasia, ..."],
  "updated-by": [
    {"DOI": "10.1016/s0140-6736(04)15715-2", "type": "correction", "label": "Correction",
     "source": "retraction-watch", "updated": {"date-parts": [[2004,3,6]], "date-time": "2004-03-06T00:00:00Z", ...},
     "record-id": "17269"},
    {"DOI": "10.1016/s0140-6736(10)60175-4", "type": "retraction", "label": "Retraction",
     "source": "retraction-watch", "updated": {"date-parts": [[2010,2,6]], ...}, "record-id": "4036"}
  ]
}
```
The retraction notice itself carries the inverse link [VERIFIED-LIVE]:
```json
"DOI": "10.1016/s0140-6736(10)60175-4",
"title": ["Retraction—Ileal-lymphoid-nodular hyperplasia, ..."],
"update-to": [{"DOI": "10.1016/s0140-6736(97)11096-0", "type": "retraction", "source": "retraction-watch", "record-id": "4036", ...}]
```

**Important quirk (Surgisphere) [VERIFIED-LIVE].** For `10.1016/S0140-6736(20)31180-6`, the *retracted article itself* has a populated **`update-to`** array: four entries with `type: "retraction"` and `source: "publisher"`, pointing at its own notices (…31174-0, …31290-3, …31324-6, …31528-2). That is the publisher depositing the relation in the wrong direction. The same record also has `updated-by` with `retraction` (RW, record-id 23529 → …31324-6), `expression_of_concern`, `correction` and `erratum` entries. So:
- A naive rule "has `update-to` of type retraction ⇒ this is a retraction notice" mislabels a retracted paper as a notice.
- **Recommended rule:** a work W is *retracted* if any `updated-by[*].type == "retraction"` (any source). If W only has `update-to[*].type == "retraction"`, decide the direction with secondary checks: title prefix `RETRACTED:` vs `Retraction`/`Retraction notice`/`Retraction—`, the work being much longer, OpenAlex `is_retracted`, and PubMed pubtype. If those still don't agree, report "retraction relation present; direction ambiguous". Never silently decide.
- `updated-by`/`update-to` entries are duplicated across `source` values (the same notice can appear once as `publisher` and once as `retraction-watch`) [VERIFIED-LIVE]. Deduplicate by `(DOI, type)` and keep every source as evidence.

**`update-to[].type` values observed:** `retraction`, `correction`, `expression_of_concern`, `erratum` [VERIFIED-LIVE]. The Crossmark schema also defines `withdrawal`, `removal`, `partial_retraction`, `addendum`, `clarification`, `new_version`, and others [UNVERIFIED: exact current list not fetched; read values defensively and map unknowns to "other update"].

**Bulk / filter queries [VERIFIED-LIVE]:**
```
GET https://api.crossref.org/works?filter=update-type:retraction&rows=0
  → "total-results": 82582     (retraction *notices*, i.e. works that have update-to of type retraction)
GET https://api.crossref.org/works?filter=updates:10.1016/s0140-6736(97)11096-0&select=DOI,type,update-to
  → 2 items: the 2004 "correction" notice and the 2010 "retraction" notice
GET https://api.crossref.org/works?filter=is-update:true,update-type:retraction&rows=0  → 82582
```
`filter=updates:{DOI}` is a second way to find notices that target a DOI. It is useful when the target record's `updated-by` is empty, for example when a notice was deposited later and the target is not re-indexed. It is a list query, so it falls under the lower rate limit.

**Rate limits (effective 2025-12-01)** [VERIFIED-DOCS https://www.crossref.org/documentation/retrieve-metadata/rest-api/access-and-authentication/, https://crossref.org/blog/announcing-changes-to-rest-api-rate-limits/ (5 Nov 2025)]:

| Pool | Single DOI | Lists (query/filter) | Concurrency |
|---|---|---|---|
| Public (no mailto) | 5 req/s | 1 req/s | 1 |
| Polite (`mailto=` param or in header) | 10 req/s | 3 req/s | 3 |
| Plus (paid, `crossref-api-key` header) | 150 req/s | 150 req/s | none |

Observed headers [VERIFIED-LIVE]: no mailto on a DOI lookup → `x-rate-limit-limit: 5`, `x-rate-limit-interval: 1s`, `x-concurrency-limit: 1`, `x-api-pool: public-single`. With mailto on a list query → `x-rate-limit-limit: 3`, `x-concurrency-limit: 3`, `x-api-pool: polite-array`. You get 429 when you exceed the limit. **Implementation:** read the `x-rate-limit-*` headers dynamically and do not hard-code limits. `mailto` should be *user-configured* (privacy), with the public pool as fallback.

### A.2 Retraction Watch CSV (bulk, offline)

- **Current source:** `https://gitlab.com/crossref/retraction-watch-data/-/raw/main/retraction_watch.csv`. HEAD returned `200`, `content-length: 68817920` (~69 MB), and an `etag` [VERIFIED-LIVE]. The latest commits are "Retraction Watch data for 2026-12-10" (committed 2026-12-10T23:00 UTC) and the same for 12-09, so it is updated every working day at about 23:00 UTC [VERIFIED-LIVE via GitLab API `GET https://gitlab.com/api/v4/projects/crossref%2Fretraction-watch-data/repository/commits`].
- **Legacy Labs endpoint** `https://api.labs.crossref.org/data/retractionwatch` still returns `200` with `content-disposition: attachment; filename=retractions.csv` [VERIFIED-LIVE]. Crossref says it is no longer maintained and **gives out-of-date data**, so do not use it [VERIFIED-DOCS https://www.crossref.org/labs/retraction-watch/ ; https://community.crossref.org/t/changes-to-delivery-of-retraction-watch-metadata/12368 (Oct 2024)].
- **Columns** [VERIFIED-LIVE header row + README]:
  `Record ID,Title,Subject,Institution,Journal,Publisher,Country,Author,URLS,ArticleType,RetractionDate,RetractionDOI,RetractionPubMedID,OriginalPaperDate,OriginalPaperDOI,OriginalPaperPubMedID,RetractionNature,Reason,Paywalled,Notes,`
  (note the trailing comma, which gives an empty last column). List values are `;`-separated. Missing DOI is blank, `unavailable` or `Unavailable`. Missing PMID is blank or `0`. Dates look like `10/9/2025 0:00` (M/D/YYYY H:MM). `RetractionNature` ∈ {Retraction, Correction, Expression of concern, Reinstatement}. `Reason` uses RW's controlled vocabulary and keeps a trailing `;`.
- **License:** the README and the Crossref docs page **do not state a data license** [VERIFIED-DOCS README fetched live]. Crossref describes the data as "publicly available" [UNVERIFIED whether CC0 or another license applies]. **Recommendation:** download it at runtime into the user cache. Do not vendor or redistribute the CSV inside the CiteProof package until the license is confirmed, and attribute "Retraction Watch Database, via Crossref" in reports.
- **Implementation:** a provider `RetractionWatchLocal` that downloads with `If-None-Match` (etag), parses it into SQLite indexed on normalized `OriginalPaperDOI`, `OriginalPaperPubMedID`, `RetractionDOI`, `RetractionPubMedID`, refreshes at most daily, and works fully offline after the first sync. Crossref notes that a Crossmark-deposited retraction may not be in RW and vice versa, because they are separate sources [VERIFIED-DOCS retraction-watch page]. Use both.
- **Reinstatement:** handle `RetractionNature == Reinstatement` and the `Updated to Retraction` reason (an EoC later retracted, as seen in row 75941) [VERIFIED-LIVE CSV sample].

### A.3 OpenAlex: `is_retracted`, plus the new `is_pulled` / `pull_notice_works`

Live single-work lookup (free, no key) [VERIFIED-LIVE]:
```
GET https://api.openalex.org/works/doi:10.1016/S0140-6736(20)31180-6?select=id,is_retracted,is_pulled,pull_notice_works,has_fulltext,content_urls
{"id":"https://openalex.org/W3027680906","is_retracted":true,"is_pulled":true,
 "pull_notice_works":[
   {"id":"https://openalex.org/W3035365037","display_name":"Retraction—Hydroxychloroquine or chloroquine ...","link_type":"retraction"},
   {"id":"https://openalex.org/W3041438314","display_name":"Retraction and republication: cardiac toxicity of hydroxychloroquine in COVID-19","link_type":"retraction"}],
 "has_fulltext":true,
 "content_urls":{"pdf":"https://content.openalex.org/works/W3027680906.pdf","grobid_xml":"https://content.openalex.org/works/W3027680906.grobid-xml"}}
```
Wakefield: `"is_retracted": true`, `ids.pmid = "https://pubmed.ncbi.nlm.nih.gov/9500320"` [VERIFIED-LIVE].

Key 2025–2026 changes [VERIFIED-DOCS https://help.openalex.org/data/works/pulled.md]:
- **`is_pulled`** covers retracted, withdrawn and removed works, including arXiv withdrawals. It does **not** cover corrections, EoCs, partial retractions, retract-and-replace, or Cochrane reviews withdrawn as out of date, so `is_retracted: true` can come with `is_pulled: false`.
- **Pulled works are excluded from list/search results by default.** Add `include_pulled=true`. **Singleton lookups by ID/DOI always answer.** Filters on `doi:`, `pmid:` etc. also bring them back.
- The flag combines Crossref, Retraction Watch, PubMed, arXiv, title stamps ("RETRACTED:", IEEE "Notice of Retraction") and curations. It is rebuilt nightly, 10–38 h after Crossref.
- `pull_notice_works[]` (`id`, `display_name`, `link_type` ∈ retraction/withdrawal/removal). Only about 4 in 10 pulled works have one, so an empty list does not mean there is no notice. There is also a `/links?filter=target:W…,link_type:retraction` endpoint.

**Pricing / auth (changed Feb 2026)** [VERIFIED-DOCS https://help.openalex.org/api/authentication.md, https://help.openalex.org/access/example-costs.md; https://groups.google.com/g/openalex-users/c/rI1GIAySpVQ]:
- `mailto` and the polite pool are **gone**. Auth uses an API key (`api_key=` query param or `Authorization: Bearer`).
- Without a key you share **$0.10/day per IP**. A free key gives **$1/day**.
- **Singleton lookups are free**. List+filter costs $0.10 per 1,000. Search is more. Content (PDF/TEI) download costs $10 per 1,000.
- Observed headers [VERIFIED-LIVE]: `x-ratelimit-cost-usd: 0` on singleton, `x-ratelimit-limit-usd: 0.1`, `x-ratelimit-remaining-usd: 0.0949`, plus `x-ratelimit-limit: 1000`. The response `meta.notice` on list calls tells keyless clients to get a key.
- The keyless budget is shared per network IP, so on a university network other users drain it. **Recommendation:** OpenAlex as an optional provider with a user-supplied `OPENALEX_API_KEY`. Keyless DOI singletons are acceptable as a fallback. Never call `POST /api-keys` automatically, because it requires the user's real email.

### A.4 PubMed (E-utilities) and Europe PMC

**PubMed ESummary** [VERIFIED-LIVE]:
```
GET https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi?db=pubmed&id=9500320&retmode=json&tool=citeproof[&api_key=..]
result["9500320"].pubtype = ["Journal Article","Research Support, Non-U.S. Gov't","Retracted Publication"]
result["9500320"].references = [ {"refsource":"Lancet. 2010 Feb 6;375(9713):445. doi: 10.1016/S0140-6736(10)60175-4.",
                                  "reftype":"Retraction in","pmid":20137807}, {"reftype":"Expression of concern in",...}, {"reftype":"Comment in",...} ]
result["9500320"].articleids = [{"idtype":"pubmed","value":"9500320"},{"idtype":"doi","value":"10.1016/s0140-6736(97)11096-0"},...]
```
**EFetch XML** [VERIFIED-LIVE]: `<PublicationType UI="D016441">Retracted Publication</PublicationType>` and `<CommentsCorrections RefType="RetractionIn"><RefSource>…</RefSource><PMID>20137807</PMID>`. Other RefTypes seen: `CommentIn`, `ExpressionOfConcernIn`. Retraction notices have pubtype "Retraction of Publication" and RefType `RetractionOf` [UNVERIFIED for this fixture; this is standard MeSH/PubMed vocabulary].

Note: PubMed labels the 2004 Lancet notice `RetractionIn` (a partial retraction of the interpretation), while RW/Crossref label the same DOI a `correction` [VERIFIED-LIVE]. Sources disagree, so report each source's label.

**DOI → PMID** [VERIFIED-LIVE]: `esearch.fcgi?db=pubmed&term=10.1016/S0140-6736(20)31180-6[doi]&retmode=json` → `idlist: ["32450107"]` (querytranslation showed it mapped to `[Publisher ID]`, but it matched correctly). Counting: `term=retracted+publication[pt]` → `count: 36186`.

**Limits** [VERIFIED-DOCS via search of https://www.ncbi.nlm.nih.gov/books/NBK25497/ ; the page itself was behind a browser check]: 3 req/s without a key and 10 req/s with `api_key`. Register `tool` and `email` params. The email must be user-configured, so send only `tool=citeproof` by default. Free, no key needed for low volume.

**Europe PMC REST** (no key) [VERIFIED-LIVE]:
```
GET https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=DOI:"10.1016/S0140-6736(20)31180-6"&resultType=core&format=json
resultList.result[0]: id=32450107, source=MED, pmcid=PMC7255293, isOpenAccess="Y", inPMC="Y", hasPDF="N",
  pubTypeList.pubType = ["Retracted Publication","research-article","Journal Article"],
  commentCorrectionList.commentCorrection[] = {source,id,reference,type:"Retraction in"|"Expression of concern in"|"Erratum in"|"Comment in",orderIn},
  license = null,
  fullTextUrlList.fullTextUrl[] = {availability, availabilityCode:"OA"|"S", documentStyle, site, url}
GET .../rest/search?query=PUB_TYPE:"Retracted Publication"&pageSize=1&format=json → hitCount 36161, cursorMark paging
GET .../rest/{PMCID}/fullTextXML → JATS XML (200 for PMC13849428 and also for PMC7255293)
```
Caution: `isOpenAccess: "Y"` with `license: null` (Surgisphere) is a free-to-read COVID public-health deposit, **not** a reuse license.

### A.5 Recommended retraction pipeline

1. Crossref `works/{doi}`: `updated-by` (and direction-checked `update-to`). Low cost, authoritative, includes RW.
2. Local RW CSV index (offline, daily refresh). Catches PMID-only and non-Crossref-DOI items.
3. Optional: OpenAlex singleton (`is_retracted`, `is_pulled`, `pull_notice_works`). Free per call. It also covers arXiv withdrawals and title stamps.
4. Biomedical: PubMed ESummary `pubtype` / `references[reftype]`, or Europe PMC `pubTypeList` / `commentCorrectionList`.
5. Output a `RetractionStatus` with fields: `status ∈ {retracted, partially_retracted, withdrawn, removed, expression_of_concern, corrected, reinstated, none_found, ambiguous}`, `notices[] {doi, pmid, date, type, source, record_id, url}`, `sources_checked[]`, `sources_disagree: bool`. "None found" means "none found in sources X, Y as of date". Never report "not retracted" with certainty.
6. Also flag a cited DOI that **is itself a retraction notice** (it has `update-to` and the title starts "Retraction"). Authors sometimes cite the notice by mistake.

---

## Part B: Publisher and other permitted sources

| Source | Key? | Live result | Limits | Terms summary | CiteProof role |
|---|---|---|---|---|---|
| **Crossref** | No (mailto optional, Plus paid) | 200 [LIVE] | see A.1 | Metadata is mostly facts; abstracts may carry publisher copyright | **Core** |
| **OpenAlex** | Free key strongly recommended since 2026-02-13 | 200 keyless [LIVE] | $0.10/day keyless per IP, $1/day free key | Data is CC0 [UNVERIFIED at the time of writing; widely documented] | Optional, key-gated (keyless singleton fallback) |
| **PubMed E-utilities** | Optional `api_key` | 200 [LIVE] | 3/s, or 10/s with key [DOCS via search] | NLM terms; PubMed metadata free | **Core for biomedical** |
| **Europe PMC REST** | No | 200 [LIVE] | not found in the documentation [UNVERIFIED] | EMBL-EBI terms; full text only for OA subset | **Core for biomedical** |
| **PMC Article Datasets (AWS S3)** | No | 200 [LIVE] | S3 open data | per-article `license_code`; acknowledge NLM | Optional full-text source |
| **OpenCitations Index v2 / Meta v1** | Optional access token (`authorization` header) | 200 [LIVE] | 180 req/min/IP [DOCS https://api.opencitations.net/index/v2] | **Data CC0** [DOCS https://opencitations.net/about] | Optional: citation counts and existence cross-check |
| **Semantic Scholar Graph API** | Optional key (keyed intro limit 1 RPS) | DOI lookup 200; snippet search **429** keyless [LIVE] | keyless shared pool, throttled | License requires "Semantic Scholar" attribution; no API redistribution; data CC BY-NC/ODC-BY per dataset [DOCS https://www.semanticscholar.org/product/api/license] | Optional |
| **Unpaywall** | **email param mandatory** (422 without) | 200 [LIVE] | 100k/day [UNVERIFIED; only 3rd-party sources] | Rebuilt on OpenAlex May 2025; `evidence` and `updated` fields deprecated | Optional, user email required |
| **CORE API v3** | Free registration key | 429 keyless after a few calls; `x-ratelimit-limit: 10`, retry after 10 min [LIVE] | keyless is tiny | needs registration; terms not fetched (403 to bots) [UNVERIFIED] | Optional, key-gated, low priority |
| **Springer Nature Meta API v2** | **Key required** (401 without) [LIVE] | 401 | Basic: 100/min, 500/day; Premium 300/min, 10k/day [DOCS via search: https://dev.springernature.com/docs/rate-limit-details/rate-limits; page is JS-only] | SN API Terms + TDM reservation policy | Optional, key-gated |
| **Elsevier (Scopus / ScienceDirect)** | Key; content needs institutional entitlement | keyless → 200 with `x-els-status: WARNING - Unauthorized request results in minimized metadata response.` and only `coredata` with links, no title/DOI [LIVE] | Abstract Retrieval 10k/wk 9/s; Scopus Search 20k/wk 9/s; SD Article Retrieval 50k/wk 10/s [DOCS https://dev.elsevier.com/api_key_settings.html] | "New API keys do not provide data or content access by default" [DOCS]; Scopus needs a subscribing institution | Optional, key-gated, institutional users only |
| **IEEE Xplore API** | Key (`apikey`) | keyless → 403 "Developer Inactive" [LIVE] | per-key limits shown at registration only [DOCS] | **Non-commercial use within the licensee's institution; display only in response to an individual query; no redistribution; must delete content when the license ends** [DOCS https://developer.ieee.org/API_Terms_of_Use2] | Optional, key-gated, metadata only, no caching beyond the session |
| **ACM DL** | No public metadata API found | `dl.acm.org/doi/...` → 403 to scripts [LIVE] | — | ACM became fully OA on 2026-01-01; "Basic" DL tier is free with PDFs and "basic text and data mining" [DOCS via search: https://libraries.acm.org/digital-library/policies]; no documented API [UNVERIFIED] | Use **Crossref** for ACM metadata (ACM deposits; verified `10.1145/...` lookup 200, `abstract` absent) and **do not scrape dl.acm.org** |
| **arXiv API / OAI-PMH** | No | 200 [LIVE] | 1 request per 3 s, single connection [DOCS https://info.arxiv.org/help/api/tou.html] | Metadata CC0; e-prints copyrighted, so do not re-host; link to arXiv | **Core** for preprints |

### Sample snippets

**Springer Nature (keyless)** [VERIFIED-LIVE]:
```
GET https://api.springernature.com/meta/v2/json?q=doi:10.1007/s11192-019-03217-6
401 {"status":"Fail","message":"Authentication failed. API key is invalid or missing", ...}
```
With a key the parameter is `api_key=` [UNVERIFIED: not tested with a key; response field paths (`records[].doi`, `records[].title`, `records[].creators[]`, `records[].publicationName`) taken from past docs and not verified today].

**Elsevier keyless** [VERIFIED-LIVE]:
```
GET https://api.elsevier.com/content/abstract/doi/10.1016/S0140-6736(20)31180-6   (Accept: application/json)
200, x-els-status: WARNING - Unauthorized request results in minimized metadata response.
{"abstracts-retrieval-response":{"coredata":{"eid":"2-s2.0-85084991704","pii":"S0140673620311806","prism:url":"...scopus_id/85084991704","link":[...]}}}
```
Keyed: header `X-ELS-APIKey: <key>` (and `X-ELS-Insttoken` for off-campus entitlement) [UNVERIFIED at the time of writing].

**OpenCitations** [VERIFIED-LIVE]:
```
GET https://api.opencitations.net/index/v2/citation-count/doi:10.1016/S0140-6736(20)31180-6 → [{"count":"806"}]
GET https://api.opencitations.net/meta/v1/metadata/doi:10.1016/S0140-6736(97)11096-0
 → [{"id":"doi:10.1016/s0140-6736(97)11096-0 openalex:W2117847125 omid:br/064101394",
     "title":"RETRACTED: Ileal-lymphoid-nodular Hyperplasia, ...",
     "author":"Wakefield, Aj [omid:ra/064103057]; Murch, Sh [...]; ...", "pub_date": ..., ...}]
```
(`id` is a space-separated list of prefixed IDs. `author` is a `; `-joined string with `[omid:…]` suffixes.)

**Semantic Scholar** [VERIFIED-LIVE]:
```
GET https://api.semanticscholar.org/graph/v1/paper/DOI:10.1016/S0140-6736(20)31180-6?fields=title,openAccessPdf,isOpenAccess,publicationTypes,externalIds
{"paperId":"ad95bd...","externalIds":{"MAG":"3027680906","PubMedCentral":"7255293","DOI":"...","CorpusId":218842272,"PubMed":"32450107"},
 "title":"RETRACTED: Hydroxychloroquine ...","isOpenAccess":true,
 "openAccessPdf":{"url":"https://www.thelancet.com/article/S0140673620311806/pdf","status":"BRONZE","license":null},
 "publicationTypes":["JournalArticle"]}
GET https://api.semanticscholar.org/graph/v1/snippet/search?query=...&limit=1   (keyless) → 429 Too Many Requests
```
S2 has no retraction flag in these fields; only the title stamp is visible [VERIFIED-LIVE for this record].

### Recommendations for Part B

- **Core, no key:** Crossref, arXiv, PubMed E-utilities, Europe PMC, local RW CSV. Also DataCite and DBLP, which are covered in other notes.
- **Optional, key or config gated (off by default, enabled when env var is present):** `OPENALEX_API_KEY`, `S2_API_KEY`, `NCBI_API_KEY`, `UNPAYWALL_EMAIL`, `CROSSREF_MAILTO`, `OPENCITATIONS_TOKEN`, `CORE_API_KEY`, `SPRINGER_API_KEY`, `ELSEVIER_API_KEY` (+ `ELSEVIER_INSTTOKEN`), `IEEE_API_KEY`.
- **Publisher APIs (Springer/Elsevier/IEEE)** add little over Crossref for *existence and metadata verification*, and their terms are restrictive. IEEE allows only non-commercial use, per-query display, and no storage. Implement them last, as thin metadata-only providers. Do not persist their responses beyond the run cache, and show a terms notice when the key is configured.
- **ACM:** no API. Rely on Crossref and DBLP. Do not scrape (403 observed, and their ToS would apply).
- Every provider records `{provider, endpoint, request_url_without_secrets, retrieved_at, http_status, response_hash}` in evidence. Strip `api_key`, `email` and `mailto` from logged URLs.

---

## Part C: Evidence-grounded claim verification (optional, pluggable)

### C.1 Legally accessible full text: sources and fields

| Source | How | Observed fields | License signal |
|---|---|---|---|
| **Unpaywall** | `GET https://api.unpaywall.org/v2/{doi}?email=<user email>` | `best_oa_location.{url, url_for_pdf, url_for_landing_page, host_type ('publisher'/'repository'), version ('publishedVersion'/'acceptedVersion'/'submittedVersion'), license, oa_date}`, `oa_locations[]`, `oa_status` ('bronze' here), `is_oa`, `has_repository_copy`, `updated`, `data_standard: 2` [LIVE]. `evidence` and `updated` inside locations now literally read `"deprecated"` [LIVE; DOCS https://blog.openalex.org/major-update-to-unpaywall-database (rewrite launched 2025-05-20)] | `license` often `null` (bronze means free to read, no reuse license) |
| **OpenAlex** | `best_oa_location`, `open_access.oa_url`, `has_fulltext`, `content_urls.{pdf, grobid_xml}` | content API: `https://content.openalex.org/works/{W}.pdf|.grobid-xml?api_key=` costs $10/1000; HEAD is free [DOCS https://help.openalex.org/access/fulltext.md] | `best_oa_location.license`, `license_id` |
| **PMC Article Datasets (AWS)** | `GET https://pmc-oa-opendata.s3.amazonaws.com/metadata/{PMCID}.{ver}.json` (no auth) | `pmcid, version, pmid, doi, title, citation, is_pmc_openaccess, is_manuscript, is_historical_ocr, is_retracted, license_code, xml_url, text_url, pdf_url?, media_urls?` [LIVE] | `license_code` ("CC BY", …, "TDM" for author manuscripts, or `null`) |
| **Europe PMC** | `rest/{PMCID}/fullTextXML` | JATS XML [LIVE] | `license` in search result |
| **arXiv** | `https://arxiv.org/pdf/{id}` (HEAD 200 `application/pdf`) [LIVE]; license via OAI-PMH `https://oaipmh.arxiv.org/oai?verb=GetRecord&identifier=oai:arXiv.org:{id}&metadataPrefix=arXiv` → `<license>http://arxiv.org/licenses/nonexclusive-distrib/1.0/</license>` [LIVE] (old `export.arxiv.org/oai2` now 301s there) | | per-paper `<license>` |
| **Semantic Scholar** | `openAccessPdf.{url,status,license}` | [LIVE] | `license` often null |

**PMC changes in 2026** [VERIFIED-DOCS https://pmc.ncbi.nlm.nih.gov/tools/cloud/, https://www.nlm.nih.gov/pubs/techbull/jf26/jf26_Changes_to_PMC_ArtDsDistribServs_2026.html]: the PMC Article Dataset distribution was restructured. It was announced in Feb 2026, and **legacy FTP/Cloud dataset files were removed the week of 2026-08-24**. The new layout is per-version prefixes `PMCxxxx.N/` in `s3://pmc-oa-opendata` with a JSON metadata object, documented in `https://pmc-oa-opendata.s3.amazonaws.com/README.txt` [LIVE]. The old OA Web Service `https://www.ncbi.nlm.nih.gov/pmc/utils/oa/oa.fcgi` returned **404** today, and `https://pmc.ncbi.nlm.nih.gov/tools/oa-service` also returned 404 [LIVE]. **Do not build on oa.fcgi.** README terms: acknowledge NLM as the source, redistribute only data licensed for redistribution, and keep it current or disclose staleness.

Retracted-paper text note: `PMC7255293.1.json` has `"is_retracted": true, "license_code": null, "is_pmc_openaccess": true` [LIVE]. Another retraction signal, and an example of "readable, but no reuse license".

### C.2 License handling policy (recommended)

- **Fetch, analyse locally, do not redistribute.** CiteProof downloads full text into a local user cache only to compute support scores. Reports quote short spans of at most about 1–2 sentences as evidence, with a link. This matches arXiv's guidance to "link to the abstract page" and not to re-host e-prints [DOCS arXiv ToU], and IEEE/Elsevier restrictions. Never bundle full texts in outputs or package data.
- Record `license` (normalized SPDX-like: `cc-by`, `cc-by-nc`, `cc0`, `arxiv-nonexclusive`, `publisher-tdm`, `free-to-read-unlicensed`, `unknown`) and `version` (published, accepted or submitted) for every evidence document. Accepted and submitted versions may differ from the version of record, so label evidence accordingly.
- Respect Crossref `link[].intended-application == "text-mining"` with Elsevier TDM license URLs (observed on the Surgisphere record [LIVE]). Such links require the user's entitlement and token, so use them only when the user configures an Elsevier key.
- Never bypass paywalls, never use shadow libraries, and do not scrape publisher landing pages (ACM 403, IEEE ToU).
- Configurable `fulltext.allowed_licenses` and `fulltext.enabled=false` by default.

### C.3 Evidence-level taxonomy (abstract-only vs full text)

Every claim-check result must carry an `evidence_scope`:
- `fulltext_licensed`: JATS/TEI/PDF parsed from a source with an explicit license (CC, arXiv, TDM).
- `fulltext_free_to_read`: bronze or unlicensed but legally accessible. Analysed locally, quotes kept minimal.
- `abstract_only`: abstract from Crossref (`abstract`, JATS, often missing; for example the ACM record had none [LIVE]), PubMed EFetch `<AbstractText>` [LIVE], Europe PMC, OpenAlex (`abstract_inverted_index`), or S2.
- `metadata_only`: title only. **Do not verify claims; always abstain.**

Verdicts derived from `abstract_only` evidence should be capped. A "not supported" result from an abstract means "not found in abstract" (→ abstain or `insufficient_evidence`). It must **never** be reported as contradiction unless there is an explicit contradiction with high confidence.

### C.4 Techniques (no-LLM default: local NLI cross-encoder)

Pipeline (SciFact-style: retrieve rationale sentences, then label) [paper: Wadden et al., "Fact or Fiction: Verifying Scientific Claims", arXiv:2004.14974, VERIFIED-LIVE title via arXiv API]:
1. **Claim extraction:** take the citing sentence(s) around `\cite{key}` (citation context ±1 sentence). Strip other citation markers. If a sentence cites several references, note that support may be *joint* and lower confidence.
2. **Passage retrieval in the cited document:** split into sentences or paragraphs (GROBID TEI sections, or JATS `<sec>`/`<p>`). Rank with BM25 (`rank_bm25`, no model) and optionally a small bi-encoder. Keep the top-k (k≈5–10) passages.
3. **NLI scoring:** premise = passage, hypothesis = claim. Aggregate with max-entailment, max-contradiction, plus the margin.
4. **Decision with abstention:** `SUPPORTED` only if p(entail) ≥ τ_e (e.g. 0.8 after calibration) *and* the margin over contradiction is large. `CONTRADICTED` only if p(contra) ≥ τ_c (high, e.g. 0.9) with full-text evidence. Otherwise `INSUFFICIENT_EVIDENCE` (abstain). Also abstain when evidence_scope ∈ {metadata_only}, when the text is too short, or when the claim contains numbers and no passage contains matching numbers (a cheap numeric-consistency heuristic).
5. **Output:** the verdict, the top evidence spans with character offsets and source URL, the model name and version, thresholds, evidence_scope, and license.

Candidate local models (HF Hub metadata fetched live [VERIFIED-LIVE]):

| Model | License | id2label (config.json) | Max pos | Notes |
|---|---|---|---|---|
| `cross-encoder/nli-deberta-v3-base` | apache-2.0 | `0: contradiction, 1: entailment, 2: neutral` | 512 | sentence-transformers CrossEncoder; good default |
| `cross-encoder/nli-deberta-v3-small` | apache-2.0 | (same family) | — | CPU-friendly |
| `MoritzLaurer/DeBERTa-v3-base-mnli-fever-anli` | mit | — | — | robust (ANLI/FEVER) |
| `MoritzLaurer/DeBERTa-v3-large-mnli-fever-anli-ling-wanli` | mit | `0: entailment, 1: neutral, 2: contradiction` | 512 | stronger, slower |
| `tasksource/deberta-base-long-nli` | apache-2.0 | `0: entailment, 1: neutral, 2: contradiction` | 1280 | longer premises (paragraphs) |
| `MoritzLaurer/ModernBERT-large-zeroshot-v2.0` | apache-2.0 | — | — | binary entail/not-entail style [UNVERIFIED labels] |
| `vectara/hallucination_evaluation_model` (HHEM) | apache-2.0 | — | — | consistency scorer, updated 2026-10 [LIVE metadata]; needs `trust_remote_code` [UNVERIFIED] |
| `microsoft/deberta-large-mnli` | mit | — | — | older baseline |

**Label orders differ between models**, so always map through `config.id2label` and never through hard-coded indices.

Scientific-domain options:
- **MultiVerS** (Wadden et al., arXiv:2112.01640; code `github.com/dwadden/multivers`, **MIT**, last push 2023-08 [LIVE]). Full-document (abstract) claim verification with rationale selection. Uses Longformer. It is heavier and its checkpoints are research-grade. Treat it as an optional plugin.
- **SciFact dataset is CC BY-NC 2.0** [LIVE HF card]. Use it for *evaluation* only. A model fine-tuned on it may inherit NC restrictions [UNVERIFIED legal interpretation]. Keep any such model out of the default install.
- **SciFact-Open** (arXiv:2210.13777) shows that performance drops sharply in open-domain settings. Use it to justify conservative thresholds and abstention.

**Optional LLM backend:** same interface (`ClaimVerifier.verify(claim, passages) -> Verdict`). The LLM must be given only retrieved passages, must quote span IDs, and must output `insufficient_evidence` when unsure. Post-check that the quoted spans exist verbatim in the passages, and downgrade to abstain if they do not. SelfCheckGPT-style consistency (arXiv:2303.08896) can be used as an extra abstention signal [paper title VERIFIED-LIVE]. The core never requires it.

**Calibration:** ship default thresholds tuned on a small CC-licensed dev set (e.g. a sample of SciFact for internal evaluation only, plus hand-built citation-context pairs from CC BY PMC papers). Report coverage vs precision. Target high precision on SUPPORTED/CONTRADICTED and accept high abstention.

### C.5 Interaction with retraction status
If the cited work is retracted or pulled, the claim check should still run, but the report must lead with the retraction (notice DOI and date). A "supported" verdict from a retracted paper is a warning, not a pass.

---

## Implementation checklist

1. `providers/crossref.py`: `updated-by` / `update-to` parsing with direction check, dedup across `source`, header-driven rate limiter (public vs polite).
2. `providers/retraction_watch.py`: GitLab CSV sync (etag), SQLite index, `RetractionNature`, `Reason` split on `;`, date parse `%m/%d/%Y %H:%M`, normalization of "unavailable"/0.
3. `providers/openalex.py`: singleton `works/doi:` with `select=` (free); `include_pulled=true` on any list query; key from env; parse the `x-ratelimit-*-usd` headers.
4. `providers/pubmed.py` / `europepmc.py`: ESummary `pubtype` and `references[].reftype`; Europe PMC `pubTypeList` and `commentCorrectionList`.
5. `fulltext/`: resolvers in this order: PMC S3 JSON (license_code) → Europe PMC fullTextXML → arXiv (license via OAI-PMH) → Unpaywall (if email configured) → OpenAlex content (if key configured, metered) → S2 openAccessPdf. Parse with GROBID or JATS. Record evidence_scope, license and version.
6. `claims/`: `ClaimVerifier` protocol; `NliVerifier` (sentence-transformers CrossEncoder, id2label mapping, BM25 retrieval, thresholds, abstention); `LlmVerifier` optional extra; numeric heuristic.
7. Privacy: emails and keys only from user config/env; scrub them from logs and evidence; never auto-register keys.

## Open questions / blockers

- RW CSV **license is unstated**, so do not redistribute it; download at runtime.
- Unpaywall's daily limit and current ToU are not confirmed from an official page (the products page is JS-rendered). Unpaywall needs a user-supplied email, which is a privacy consideration: make it opt-in.
- Springer Nature limits are confirmed only via search snippets of a JS-rendered doc page, and keyed response field paths were not tested.
- No keys were available, so the Springer, Elsevier full, IEEE, CORE and S2-snippet responses are untested.
- The old PMC OA web service (`oa.fcgi`) appears retired (404), so use the S3 metadata JSON.
- OpenAlex keyless budget is shared per IP (it was already about 5% used on this network). Institutional users need their own key.
- Crossref `update-to` direction errors (Surgisphere) mean retraction direction needs heuristics, and an "ambiguous" status must be reportable.

---

## Corrections

Added in the completeness review of 2026-12-11.

1. **Part B table, OpenAlex row.** "Data is CC0 [UNVERIFIED at the time of writing]" was already verified in 03 §1.1 [VERIFIED-DOCS https://help.openalex.org/access/pricing.md]. OpenAlex data is CC0.
2. **§A.3, "Filters on `doi:`, `pmid:` also bring them back".** Confirmed live. A `filter=doi:A|B` list call **without** `include_pulled` returned the pulled Wakefield work (`is_pulled: true`) [VERIFIED-LIVE]. File 03 has been annotated to match.
3. **§A.1, re-verified today.** Wakefield's `updated-by` is still `[correction/retraction-watch/17269, retraction/retraction-watch/4036]`. The public-pool headers are as stated [VERIFIED-LIVE].
4. **§A.2.** The GitLab CSV HEAD still returns 200 with `content-length: 68817920` and an `etag` [VERIFIED-LIVE].
5. **Part B, Semantic Scholar row.** S2 titles do not reliably carry retraction stamps. Wakefield's S2 title has no `RETRACTED:` prefix [VERIFIED-LIVE; see 03 corrections].
