# 00 — CiteProof research summary (consolidated, implementation-oriented)

> **Superseded in part by the design decisions of 2026-12-11** (`docs/SPEC.md`, REQUIREMENTS.md §2, ARCHITECTURE.md ADR-001/002/004). There is no AI/ML at runtime: GROBID, CERMINE, AnyStyle, PyMuPDF/pymupdf4llm, embeddings, NLI and LLMs are excluded, and the "claims" extra (semantic claim verification) is dropped. PDF extraction is the deterministic pdfplumber + pypdfium2 path of note 08 only; hishel, aiolimiter, unidecode and pybtex-as-`.bst`-renderer are not used. Where this note says otherwise, it is kept only as background evidence.

Consolidated on 2026-12-11 from notes 01–11 in a completeness review. Contradictions between notes are resolved here, and each affected note has a "## Corrections" section. Tags follow the notes: [VERIFIED-LIVE], [VERIFIED-DOCS], [UNVERIFIED].

**Spot-checks re-run during the review** (UA `CiteProof/0.1 (https://github.com/citeproof/citeproof)`, no email) [VERIFIED-LIVE]:
- **Crossref:** pool headers (`public-single` 5/s with concurrency 1; `public-array` 1/s with concurrency 1). The docs table matches.
- **Crossref Wakefield `updated-by`:** RW correction 17269 and RW retraction 4036.
- **`doi.org/ra` batch:** Crossref / DataCite / "DOI does not exist".
- **OpenAlex:** budget headers. Pulled works are returned by `filter=doi:` without `include_pulled`.
- **DBLP:** 202 without `app=`; 200 JSON/XML with `app=CiteProof_0.1`.
- **DataCite:** `IsVersionOf` on an arXiv DOI.
- **arXiv:** `export.arxiv.org` returned 200, and the ToU text was re-read.
- **Semantic Scholar:** real 404 for `DOI:10.1038/nature14539`, confirmed through batch, so it is not throttling.
- **GROBID:** 0.9.1 container is running, and the repo has moved to `grobidOrg/grobid`.
- **PyPI:** versions checked, plus bibtexparser's `pylatexenc~=2.10` constraint.
- **Retraction Watch:** GitLab CSV HEAD (68,817,920 bytes, etag).

---

## 1. Key decisions

| Topic | Decision | Source note |
|---|---|---|
| Python | `requires-python >=3.12`; CI on 3.12, 3.13 and 3.14. The floor of 3.11 comes from citeproc-py, rapidfuzz, typer and fastapi. 3.15 is untested. | 06 §6 |
| LLM | None anywhere. *(Design decision: the optional NLI/LLM claim verification proposed in 07 Part C is dropped.)* | 07 Part C |
| HTTP | `httpx` 0.29 (pin `<0.30`; avoid 1.0.dev), `hishel` 2.1 cache *or* a hand-rolled SQLite cache, `aiolimiter`/token buckets per host, `tenacity` for retry. | 06, 02, 03 |
| BibTeX I/O | **bibtexparser 2.1.0** for lossless round-trip (`parse_stack=[]` / `unparse_stack=[]` for write-back). **pybtex 0.26.1** for `#` macro expansion, name parsing and the pure-Python `.bst` interpreter. | 06 §1 |
| LaTeX parsing | **pylatexenc 2.11, pinned `<3`**. This is forced by bibtexparser's `pylatexenc~=2.10`. Use the regex fallback scanner alongside it. Also use `.aux`/`.bcf`/`.bbl`/`.blg` artefacts when present. | 05 §4, 11 §6, review |
| Fuzzy matching | **rapidfuzz 3.14.7**. Use `fuzz.ratio` on normalised titles. Don't use `token_set_ratio` for duplicate decisions. Use `anyascii` for ASCII folding, **not GPL `unidecode`**. | 11, 06 |
| PDF | *(Design decision: GROBID is excluded; the deterministic **pdfplumber + pypdfium2** extractor of 08 is the only PDF path.)* Original recommendation: GROBID 0.9.1 CRF as default, 08 as fallback. Hyperref `cite.*` destinations act as an oracle. | 05, 08, review |
| Formatting | CSL through **citeproc-py 0.13.1** (core, plus post-fixes and known-gap suppression). **pandoc** is an optional extra, preferred if installed. Real **`bibtex` + official `.bst`** in a sandbox when TeX is present, otherwise pybtex's `.bst` engine. Never pass off a CSL rendering as `.bst` output. | 06, 09, review |
| Rules / output | Custom whitelisted condition AST, ruamel.yaml, pydantic v2 rule models, google-re2 for user regexes, native JSON → **SARIF 2.1.0**, fingerprints and baselines. | 10 |
| Dedup | Identifier rules, then Fellegi–Sunter with fixed integer weights, then constrained union-find. Preprint/published pairs are *related*, never merged. | 11 |

### Dependency core (locked versions on 2026-12-11)
bibtexparser 2.1.0, pybtex 0.26.1, citeproc-py 0.13.1, pylatexenc 2.11, anyascii 0.3.3, rapidfuzz 3.14.7, httpx 0.29.0, tenacity 9.2.1, hishel 2.1.0, aiolimiter 1.3.0, pydantic 2.14.4, typer 0.29.3, lxml 6.2.1 (not 7.0b), jinja2 3.1.6, pdfplumber 0.11.11, pypdfium2 5.15.2, ruamel.yaml 0.19.1, google-re2.

Extras: `api` (fastapi, uvicorn), `pandoc` (pypandoc_binary, GPL binary). *(The proposed `claims` extra, sentence-transformers + NLI model, is dropped by design decision.)*

**Forbidden dependencies:**
- PyMuPDF / pymupdf4llm (AGPL, and pymupdf4llm pulls in an ML layout model)
- refextract (GPL)
- unidecode (GPL)
- LPPL `.bst` files vendored into the package (locate them with `kpsewhich` instead)

---

## 2. Providers: auth, rate limits, essentials

| Provider | Endpoint(s) | Auth | Rate limit | Key response paths | Gotchas |
|---|---|---|---|---|---|
| **doi.org RA** | `GET https://doi.org/ra/{doi1},{doi2}` | none | not documented | `[i].RA` or `[i].status == "DOI does not exist"` | **Step 1 for every DOI.** A Crossref 404 does not mean the DOI is fake. |
| **Crossref** | `/works/{doi}`; `/works?query.bibliographic=&query.author=&filter=&rows=&select=` | none. `mailto=` param + UA puts you in the polite pool. Plus: `crossref-api-key: Bearer` | Public 5/s single, 1/s list, concurrency 1. Polite 10/s, 3/s, concurrency 3. Plus 150/s. Limits are **per email** since Jul 2026, so use the user's own email and never ship a default. | `message.title[0]`, `author[].{given,family,ORCID}`, `issued.date-parts`, `container-title[0]`, `volume/issue/page/article-number`, `type`, `updated-by[]`, `update-to[]`, `relation.{is-preprint-of,has-preprint}` | 404 is `text/plain`. 400 is validation-failure JSON. 429 has an empty body. 403 means blocked. `select` is invalid on `/works/{doi}`. `cursor=*` for deep paging; `rows` max 1000. Search always returns hits, including 2025 `10.65215` re-deposits of famous papers, so validate every candidate. |
| **DataCite** | `/dois/{doi}`; `/dois?query=titles.title:"…"&client-id=arxiv.content&page[size]=` | none | per IP per 5 min: 500 unidentified, 1000 with an email in the UA or `mailto`, 3000 authenticated | `data.attributes.{titles[],creators[].{familyName,givenName,name},publicationYear,types.resourceTypeGeneral,relatedIdentifiers[],version,dates[]}` | Lots of Zenodo look-alike items. arXiv `resourceTypeGeneral` may be `Text` or `Preprint`. 404 → `{"errors":[…]}`. |
| **OpenAlex** | `/works/doi:{doi}` (free); `/works?filter=doi:a|b` (≤100 values); `filter=title.search:` | optional key (`Authorization: Bearer` or `api_key=`). `mailto` is **ignored** since Feb 2026. | Keyless **$0.10/day shared per IP** (about 100 searches). Free key $1/day. 10 req/s keyless, 30 req/s keyed. Singleton $0, list $0.0001, search $0.001. | `display_name`, `authorships[].{raw_author_name,author.display_name}`, `publication_year`, `primary_location.source.display_name`, `locations[].version`, `biblio.*` (strings), `is_retracted`, `is_pulled`, `pull_notice_works[]`, `meta.x_query.oql` | Always send `include_pulled=true` on searches. Watch the `x-ratelimit-remaining-usd` header. 429 body has a `reason` and a `Retry-After` header. Cursor paging beyond page 1 needs a key. Merges preprint and published versions into one work. |
| **Semantic Scholar** | `/graph/v1/paper/{DOI:|ARXIV:|CorpusId:…}`, `/paper/search/match`, `POST /paper/batch` (≤500 ids) | `x-api-key` (optional, but **effectively required**) | Keyless: one shared pool, near-constant 429. Keyed: 1 req/s. 429 has no `Retry-After`. | `paperId`, `externalIds.{DOI,ArXiv,DBLP}`, `title`, `year`, `authors[].name`, `matchScore` | Titles are case-mangled and names abbreviated. Real DOI coverage gaps (nature14539 → 404). No retraction field. Attribution required, CC BY-NC components, no bulk redistribution. |
| **DBLP** | `https://dblp.org/search/publ/api?q=&format=json&h=&c=0&app=CiteProof_<ver>`; `/rec/{key}.bib|.xml?app=` | none, but **`app=` is mandatory in practice** | ≥1–2 s between requests. 429 with `Retry-After`. | `result.hits.@total`, `hits.hit[].info.{title,authors.author,venue,year,doi,key,type}` | Without `app=` you get a 202 Anubis HTML page: treat it as *unavailable* and never parse it. All numbers are strings. A single author comes back as an object, not a list. Titles have a trailing `.` and HTML entities. Strip the 4-digit name suffix ("Wei Wang 0001"). DOI search doesn't work. Fallbacks: SPARQL `sparql.dblp.org`, then the XML dump. CC0. |
| **arXiv** | `https://export.arxiv.org/api/query?id_list=|search_query=` (Atom); OAI-PMH `https://oaipmh.arxiv.org/oai?verb=GetRecord&metadataPrefix=arXivRaw` | none | **1 request / 3 s, single connection** (ToU). Intermittent 429 "Rate exceeded" (plain text, no `Retry-After`). | `entry/id` (with version), `title`, `author/name`, `published` (v1), `arxiv:doi`, `arxiv:journal_ref` | An HTTP 500 on old-style versioned IDs was seen. Error entries have `<id>https://arxiv.org/api/errors</id>`. Unknown ID → `totalResults 0`. **Prefer DataCite `10.48550/arXiv.{id}`** for existence and metadata. |
| **PubMed E-utilities** | `esummary.fcgi?db=pubmed&id=&retmode=json&tool=citeproof`; `esearch …term={doi}[doi]` | optional `api_key` | 3/s, or 10/s with a key | `result[pmid].pubtype[]`, `.references[].reftype` | Send `email` only if the user configures it. |
| **Europe PMC** | `/europepmc/webservices/rest/search?query=DOI:"…"&resultType=core&format=json` | none | not documented | `pubTypeList.pubType`, `commentCorrectionList` | `isOpenAccess` is not a licence. |

Publisher APIs (Springer, Elsevier, IEEE) are key-gated and add little over Crossref, and their terms are restrictive. Implement them last, if at all. ACM has no API; use Crossref and DBLP, and do not scrape. Unpaywall and CORE are optional for full text only.

**Universal rules:**
- Results are tri-state: `found` / `not_found` / `unavailable`. A 429, 5xx, timeout or Anubis page is **never** "not found".
- Cache responses in SQLite keyed by source + normalised identifier. Use a short TTL (about 1–7 days) for retraction fields.
- Keep an evidence record per request: URL with secrets and email removed, timestamp, status, response hash, the JSON paths used, and the query interpretation (OpenAlex OQL).
- Never auto-register keys and never send a personal email unless the user configured it.

---

## 3. GROBID setup (background only; GROBID is not used by CiteProof)

```bash
docker run -d --name citeproof-grobid --init --ulimit core=0 \
  -p 127.0.0.1:8070:8070 grobid/grobid:0.9.1-crf
```

- **Readiness:** check `GET /api/health`, requiring `.ready == true` and `.models.totalFailed == 0`. `GET /api/version` returns `{"version":"0.9.1"}`.
- **Calls:**
  - `POST /api/processFulltextDocument` (multipart field `input`) for manuscript audits: in-text `<ref type="bibr" target="#bN" coords="page,x,y,w,h">`.
  - `processReferences` for bibliography-only work (no coords).
  - `processCitationList` (repeat the `citations` field; POST only) for raw strings from `thebibliography`.
- **Always send** `consolidateHeader=0&consolidateCitations=0` (privacy). Server and client defaults would send metadata to Crossref. Treat any `status="consolidated"` in returned TEI as a configuration error.
- **Also send** `includeRawCitations=1`, `segmentSentences=1`, and `teiCoordinates=ref,biblStruct,s`.
- **Errors:** 503 means busy, so back off. 204 means nothing was extracted.
- **Exposure:** bind to 127.0.0.1 only, because CORS is `*`.
- **Image size and quality:** the CRF image is about 510 MB compressed and 1.7 GB on disk. Its known quality issues: 7 of 40 titles lost, and table-cell citations not linked. The `-full` image (14.8 GB) is an opt-in "accurate" profile.
- **Client:** use a plain `httpx` client, not `grobid-client-python`, which defaults to `consolidate_header=True`.
- **Image pulls:** never auto-pull without consent.

---

## 4. Style sources

- **CSL:** vendor files unmodified from `citation-style-language/styles` at a pinned SHA. The files are CC BY-SA 3.0. Add a NOTICE and a link to citationstyles.org.
  - Correct names: `ieee`, `association-for-computing-machinery`, `springer-basic-brackets`, `springer-lecture-notes-in-computer-science`, `elsevier-harvard`, `elsevier-with-titles`, `elsevier-vancouver`, `apa`, `chicago-author-date`, `chicago-notes-bibliography` / `chicago-shortened-notes-bibliography`, `harvard-cite-them-right`, and `nlm-citation-sequence` (alias `vancouver`).
  - Use `renamed-styles.json` for aliases.
  - Locales are bundled in citeproc-py.
- **Known citeproc-py gaps:**
  - punctuation-in-quote
  - `initialize="false"`
  - citation-number collapsing
  - left-margin separator
  - NLM `2020Mar`
  - raw dates

  Either post-fix these or suppress style findings in those categories.
- **BibTeX:** use the official `.bst` from TeX Live via `kpsewhich`: IEEEtran (LPPL), ACM-Reference-Format (public domain), splncs04 (CC BY 4.0 per the README), elsarticle-num (LPPL).
  - Sandbox: we write the `.aux` ourselves, never pass user paths, use `openout_any=p`, and run under bwrap/rlimits. `openin_any=p` does **not** protect reads.
  - Escape non-ASCII characters to LaTeX before running bibtex.
  - Without TeX, the output status is `unavailable`.
- **Venue abbreviations:**
  - JabRef lists (CC0): vendor the contributor-maintained lists only.
  - NLM `J_Medline.txt` (US government work).
  - **Not** the ISSN LTWA, whose terms are unclear. Make it fetch-on-demand.

## 5. Retraction method

1. **Crossref `updated-by[]`** on every resolved Crossref DOI, `type ∈ {retraction, withdrawal, removal, expression_of_concern, correction, erratum, …}`.
   - Deduplicate by `(DOI, type)` and keep all sources (`publisher`, `retraction-watch`) and the `record-id`.
   - `update-to` can point the wrong way (Surgisphere), so check direction with the title prefix and OpenAlex. Report "ambiguous" when they conflict.
2. **Local Retraction Watch CSV:**
   - Source: `gitlab.com/crossref/retraction-watch-data/-/raw/main/retraction_watch.csv`, about 69 MB, updated daily.
   - Sync with an etag. Index into SQLite on `OriginalPaperDOI`/`PubMedID`.
   - The licence is **unstated**, so download it at runtime and never redistribute it.
   - Do not use the Labs endpoint (stale).
3. **OpenAlex singleton:** `is_retracted`, `is_pulled`, `pull_notice_works`. Free, and covers arXiv withdrawals.
4. **Biomedical:** PubMed `pubtype` "Retracted Publication" and `reftype` "Retraction in", or Europe PMC.
5. **Output:** status ∈ {retracted, partially_retracted, withdrawn, removed, expression_of_concern, corrected, reinstated, none_found, ambiguous}, with notices and the sources checked.
   - Never assert "not retracted".
   - Flag citations that point at the notice itself.
   - S2 titles are not a retraction signal.

## 6. Design lessons from prior art (01)

- Independent evaluation (Badalova & Mayr 2026): even the best existing detectors flagged **about 50% of genuine references**. The headline metric is the **false-accusation rate on genuine references**.
- Base verdicts on identity-level failures: no record anywhere, an ID resolving to a different work, or author-list mismatch on a near-exact title. Year ±1, venue variants and preprint-vs-published differences are *corrections or warnings*.
- Use a graded vocabulary: `VERIFIED`, `VERIFIED_WITH_CORRECTIONS`, `MISMATCH(field)`, `ID_POINTS_ELSEWHERE`, `UNVERIFIED(sources, failures)`, `AMBIGUOUS`, and `LIKELY_FABRICATED` only when several independent strong signals agree.
- Port Crossref **marple SBMV** (MIT, P 0.981 / R 0.946). Replace its `unidecode` with `anyascii`, and do not reuse its hard-coded mailto.
- Extraction errors are the main source of false positives. Prefer structured `.bib`/`.tex` input, and keep raw strings as evidence.
- Gaps that competing tools leave open: evidence trails, manuscript consistency (cited vs listed, duplicates under different keys), retraction checks combined with existence checks, offline-first operation, and a free replacement for betterbib (now proprietary).

## 7. Open risks / blockers

1. **Semantic Scholar** is unusable without a key. Treat it as optional. Its search and snippet endpoints were never verified live.
2. **OpenAlex keyless budget** is shared per IP (on campus NAT, others drain it). Users need their own free key, and CI must use recorded fixtures.
3. **arXiv export API** throttles intermittently. Route existence checks through DataCite.
4. **DBLP `app=`** is documented only by third parties. If dblp changes policy, fall back to SPARQL or the dump.
5. **Crossref per-email limits** apply. Without a user email CiteProof runs at public limits (1 list request/s).
6. **Licences still open:**
   - Retraction Watch CSV licence unstated.
   - LTWA terms unclear.
   - pandoc and poppler are GPL (optional subprocess only); get legal confirmation.
   - S2 data includes CC BY-NC components.
7. **pylatexenc is held at 2.x** by bibtexparser. Its 2.11 bugs need local workarounds.
8. **GROBID CRF accuracy** is limited (lost titles, unlinked table citations). Report PDF "uncited reference" findings at low confidence.
9. **Untested:**
   - keyed responses (S2, OpenAlex key flow, Springer, Elsevier, IEEE, CORE)
   - citeproc-js and hayagriva
   - GitHub's handling of `suppressions` and self-computed `primaryLocationLineHash` in SARIF
   - the full CSL test-suite pass matrix
10. **Housekeeping:** the GROBID container `citeproof-grobid` was left running on 127.0.0.1:8070. Remove it with `docker rm -f citeproof-grobid`.
