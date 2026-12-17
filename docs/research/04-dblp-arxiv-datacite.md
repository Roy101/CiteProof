# 04 — DBLP, arXiv, DataCite: API research notes for CiteProof

Researched 2026-12-11. All live requests used `User-Agent: CiteProof/0.1 (https://github.com/citeproof/citeproof)`, no email, a few requests per service, with 1–5 s between them.

Labels:
- **[VERIFIED-LIVE]**: seen in a real response today.
- **[VERIFIED-DOCS url]**: stated in official documentation fetched today.
- **[REPORTED url]**: third-party or forum statement. Not official, and could not be confirmed.
- **[UNVERIFIED]**: not confirmed.

---

## 0. TL;DR / blockers

| Service | Status today | Blocker? |
|---|---|---|
| DBLP search + `.bib` | Works **only if the request carries `app=<name>_<version>`**. Without it, every request (dblp.org, dblp.uni-trier.de and dblp.dagstuhl.de, any User-Agent) gets **HTTP 202 + an Anubis "Making sure you're not a bot!" HTML page**. | Soft blocker: always add `app=CiteProof_<ver>` and detect challenge pages. |
| arXiv `export.arxiv.org/api/query` | `http://` → **301** to `https://`. `https://` returned **HTTP 429 "Rate exceeded."** for several minutes, even on our first request. That 429 has no `Retry-After` header. After about 6 minutes of silence it answered 200, with requests 5 s apart. A mixed `id_list` with an old-style **versioned** ID (`hep-th/9711200v2`) gave **HTTP 500** twice. | **Intermittent. A reliability risk, not a hard blocker.** Fall back to OAI-PMH (worked) and to DataCite (arXiv DOIs). See §2. |
| arXiv OAI-PMH `oaipmh.arxiv.org/oai` | `GetRecord` works (200). | None. |
| DataCite REST `api.datacite.org` | Works with no key. Rate limit tiers are per IP. | None. Optionally let the user configure a `mailto` to get the higher tier. |

---

## 1. DBLP

### 1.1 The HTTP 202 is an Anubis bot challenge, not "Accepted"

[VERIFIED-LIVE] `GET https://dblp.org/search/publ/api?q=attention%20is%20all%20you%20need&format=json&h=2`, without `app=`:

```
HTTP/2 202
content-type: text/html; charset=utf-8
refresh: 2; url=/.within.website/x/cmd/anubis/api/pass-challenge?challenge=...&id=...&redir=%2Fsearch%2Fpubl%2Fapi%3Fq%3D...
set-cookie: dblp_org-cookie-verification-8702d140=...; Domain=dblp.org; ...
<!doctype html>...<title>Making sure you&#39;re not a bot!</title>...
<script id="anubis_challenge" type="application/json">{"rules":{"algorithm":"metarefresh","difficulty":1}, ...}
... This website is running Anubis version <code>v1.27.0</code>.
```

- The same 202 + Anubis page came back for `https://dblp.uni-trier.de/search/publ/api?...`, `https://dblp.dagstuhl.de/search/publ/api?...` and `https://dblp.org/rec/conf/nips/VaswaniSPUJGKP17.bib`. It also came back with curl's default User-Agent. [VERIFIED-LIVE] **The mirrors do not get around it.**
- The FAQ HTML (`/faq/...`) returned an Anubis "Access Denied" page to a browser-like HTTP client. [VERIFIED-LIVE]
- Other projects report the same thing since about Sep–Nov 2026: 202, sometimes 200 or a bare 429 with challenge HTML. Examples: [cryptobib/db#334](https://github.com/cryptobib/db/issues/334), [szeider/mcp-dblp#7](https://github.com/szeider/mcp-dblp/issues/7), [GrayXu/dblp-skills#1](https://github.com/GrayXu/dblp-skills/issues/1). [REPORTED]

### 1.2 The sanctioned fix is the `app=` parameter

[REPORTED https://github.com/bateman/dblp-search-ext/pull/68] A PR author summarises dblp support as: "every API request must carry `app=<app-name>_<version>`", and "punishes more than one request per second". This is the PR author's paraphrase. I found no official dblp page that documents `app=`. [UNVERIFIED as official policy]

[VERIFIED-LIVE] Adding `&app=CiteProof_0.1` gave `HTTP/2 200` with JSON on all of these:
- `https://dblp.org/search/publ/api?...&app=CiteProof_0.1`
- `https://dblp.uni-trier.de/search/publ/api?...&app=CiteProof_0.1` (mirror)
- `https://dblp.org/rec/{key}.bib?app=CiteProof_0.1` (all `param` variants)
- `https://dblp.org/rec/{key}.xml?app=CiteProof_0.1`
- `https://dblp.org/faq/...html?app=CiteProof_0.1` (HTML)

**Do not try to solve or replay the Anubis challenge.** Treat the challenge as a signal that the request is missing `app=` or has been rate-limited.

### 1.3 Official API documentation

[VERIFIED-DOCS https://dblp.org/faq/How+to+use+the+dblp+search+API.html] (fetched with `app=`):
- Endpoints:
  - `https://dblp.org/search/publ/api` (publications)
  - `https://dblp.org/search/author/api` (authors)
  - `https://dblp.org/search/venue/api` (venues)
- Parameters:

| param | meaning | default | cap |
|---|---|---|---|
| `q` | query string | – | – |
| `format` | `xml`, `json`, `jsonp` | `xml` | – |
| `h` | max hits | 30 | 1000 |
| `f` | first hit offset (0-based), for paging | 0 | – |
| `c` | max completion terms | 10 | 1000 (use `c=0` to save bandwidth) |

- The docs say "Part of the search API is still in flux."

[VERIFIED-DOCS https://dblp.org/faq/Am+I+allowed+to+crawl+the+dblp+website.html]:
- Crawling is allowed.
- On overload the server returns "an empty document with a HTTP status '429 Too Many Requests'" and "a 'Retry-After' header field specifying the number of seconds to wait".
- "You should always be fine when waiting for at least one or two second between two consecutive requests."
- Heavy users should "download the whole dblp dataset as a single XML file instead and do your queries locally".
- Respect robots.txt.

I did not trigger a 429 on purpose, so I have not seen a real 429. [UNVERIFIED-LIVE]

License: dblp metadata is CC0 1.0. [VERIFIED-LIVE: the footer links `https://creativecommons.org/publicdomain/zero/1.0/` with the text "CC0 1.0 license"]

### 1.4 Query semantics (observed)

[VERIFIED-LIVE] The echoed `result.query` shows that every term is prefix-matched by default: `q=attention is all you need` → `"attention* is all* you* need*"`.

- Ending a term with `$` makes it exact: `...Need$` → `"... Need"`. This matches the documented CompleteSearch syntax. The exact-syntax FAQ page could not be pinned down, so the rest of that syntax is [UNVERIFIED]. Other operators I believe exist but did not test: `|` (OR) and `-` (NOT). [UNVERIFIED]
- A DOI used as `q` does **not** work: `q=10.1109/DAC18074.2021.9586227` → `"10 1109* DAC18074* 2021* 9586227*"`, 0 hits. To look up by DOI, use Crossref, DataCite or OpenAlex, or the dblp SPARQL endpoint. dblp offers SPARQL at `sparql.dblp.org` (QLever) [REPORTED, not tested].
- Punctuation splits tokens. Strip punctuation and stopwords sensibly before querying. Adding the first author's surname greatly narrows results: "Attention is All you Need Vaswani" → 2 hits (the NIPS paper and the CoRR version).

### 1.5 JSON response shape (observed)

```jsonc
{"result":{
  "query":"Attention* is All* you* Need* Vaswani*",
  "status":{"@code":"200","text":"OK"},
  "time":{"@unit":"msecs","text":"11.83"},
  "completions":{...},
  "hits":{"@total":"2","@computed":"2","@sent":"2","@first":"0",
    "hit":[{
      "@score":"6","@id":"4733300",
      "info":{
        "authors":{"author":[{"@pid":"26/9012","text":"Ashish Vaswani"}, ...]},
        "title":"Attention is All you Need.",
        "venue":"NIPS","pages":"5998-6008","year":"2017",
        "type":"Conference and Workshop Papers","access":"open",
        "key":"conf/nips/VaswaniSPUJGKP17",
        "ee":"https://proceedings.neurips.cc/paper/2017/hash/3f5e...-Abstract.html",
        "url":"https://dblp.org/rec/conf/nips/VaswaniSPUJGKP17"},
      "url":"URL#4733300"},
     {"@score":"6","@id":"4790759","info":{ ...,
        "title":"Attention Is All You Need.","venue":"CoRR","volume":"abs/1706.03762","year":"2017",
        "type":"Informal and Other Publications",
        "key":"journals/corr/VaswaniSPUJGKP17",
        "doi":"10.48550/ARXIV.1706.03762","ee":"https://doi.org/10.48550/arXiv.1706.03762", ...}}]}}}
```

Parser gotchas, all [VERIFIED-LIVE]:
1. **Every number is a string**: `"@total":"2"` and `"year":"2017"`.
2. **No hits means there is no `hit` key**: `"hits":{"@total":"0","@computed":"0","@sent":"0","@first":"0"}`.
3. **A single author is an object, not a list**: `"authors":{"author":{"@pid":"k/DonaldEKnuth","text":"Donald Ervin Knuth"}}`. Normalize with `x if isinstance(x, list) else [x]`. Defensively do the same for `hit` and `ee`. I did not observe them as lists, and `ee` as a list is [UNVERIFIED].
4. **Titles end with a period** that dblp adds: `"Attention is All you Need."`. Strip one trailing `.` before comparing. Do not strip `?` or `!`.
5. **Titles contain HTML entities**: `"...But You Don&apos;t Need All Of It..."`. Run `html.unescape()`.
6. **`doi` is upper-cased for arXiv**: `10.48550/ARXIV.2407.15516`. DOIs are case-insensitive, so lower-case them before comparing.
7. `doi` is missing for many records, such as the NIPS 2017 record. `ee` holds the electronic-edition link, which may be a doi.org URL or a publisher URL.
8. `type` values seen:
   - `"Conference and Workshop Papers"`
   - `"Informal and Other Publications"` (CoRR/arXiv)
   - `"Books and Theses"`
   - Journal articles should be `"Journal Articles"`, but I did not see one today. [UNVERIFIED-LIVE]
9. Other fields seen: `volume` (e.g. `abs/2407.15516` for CoRR), `pages`, `publisher` (books), `access` (`open`/`closed`/`unavailable`).
10. CoRR (arXiv) records live under `journals/corr/...` with `venue: "CoRR"`. A paper often has **two dblp records**: a CoRR preprint and the published version. Prefer the non-CoRR record for "published-version" suggestions.

### 1.6 Author disambiguation suffixes ("Wei Wang 0001")

[VERIFIED-LIVE] JSON `info.authors.author[].text` keeps the suffix: `"Xiaopeng Zhang 0009"`, pid `167/1261-9`.

[VERIFIED-LIVE] The **BibTeX export removes it**: `author = {Xiaopeng Zhang and ...}` for `conf/dac/ZhangYY21`.

[VERIFIED-DOCS https://dblp.uni-trier.de/faq/1474704] "Why are some names followed by a four digit number?":
- The suffix tells homonyms apart.
- The unsuffixed name is meant to serve as a disambiguation page.

The [dblp blog (2020)](https://blog.dblp.org/2020/03/18/name-disambiguation-suffixes-in-dblp) counted 38,822 suffixed bibliographies.

Recommended normalisation: `re.sub(r"\s+\d{4}$", "", name)`. Keep the `@pid` as a stable person ID.

### 1.7 Record export: BibTeX / XML

The base URL is `https://dblp.org/rec/{key}.bib?app=CiteProof_0.1`. The `key` comes from `info.key`, e.g. `conf/nips/VaswaniSPUJGKP17`. [VERIFIED-LIVE]

| URL | Result (observed) |
|---|---|
| `.bib` (default = "standard") | Single entry. Editors and the full booktitle are inlined. Includes `url`, `timestamp`, `biburl`, `bibsource`. |
| `.bib?param=0` ("condensed") | Minimal: author, title, `booktitle = {{NIPS}}`, pages, year. No url, doi or editor. |
| `.bib?param=2` ("crossref") | Entry with `crossref = {DBLP:conf/nips/2017}`, **plus** a second `@proceedings{DBLP:conf/nips/2017, ...}` entry. |
| `.xml` | `<dblp><inproceedings key=... mdate=...>`. Has all `<ee type="oa">` links, `<crossref>`, `<booktitle>NIPS</booktitle>`. US-ASCII encoded. Note: the XML keeps all `ee` links. |
| `.json` | **404**. There is no per-record JSON. Use the search API or `.xml`. |

Content-Type `application/x-bibtex; charset=utf-8` and `Cache-Control: max-age=28800` (8 h). [VERIFIED-LIVE]

The `param=1` value (presumably the default "standard") was not tested. [UNVERIFIED]

BibTeX citation keys are `DBLP:{key}`. The title in the `.bib` has **no trailing period**. The `.bib` output wraps long lines with indentation, so use a proper BibTeX parser.

Sample (`param=0`):
```bibtex
@inproceedings{DBLP:conf/nips/VaswaniSPUJGKP17,
  author       = {Ashish Vaswani and Noam Shazeer and ...},
  title        = {Attention is All you Need},
  booktitle    = {{NIPS}},
  pages        = {5998--6008},
  year         = {2017}
}
```

### 1.8 DBLP implementation recommendations

- Always append `app=CiteProof_{version}` and send the UA.
- Allow at most 1 request/s, and preferably 1 per 1.5–2 s.
- Use `h=5..10` and `c=0`.
- Detect blocking:
  - status 202 **or** `content-type` starting with `text/html` on an API URL **or** a body containing `anubis` → raise `DblpBlocked`.
  - Do not parse that HTML as JSON.
  - Back off and mark the source "unavailable" (not "not found").
- On 429, honour `Retry-After` in seconds.
- Mirror fallback to `dblp.uni-trier.de` is useful for **outages**, not for bot blocks. The FAQ banner showed "Due to maintenance work ... please use server Trier instead." [VERIFIED-LIVE]
- Cache responses (server says max-age=28800).
- For bulk or offline use, offer an optional local dblp XML dump index (`https://dblp.org/xml/dblp.xml.gz`, per the dblp FAQ). Download not tested. [UNVERIFIED-LIVE]
- Matching:
  - Normalise the title: unescape HTML, strip the trailing period, casefold, strip punctuation.
  - Strip the 4-digit author suffix.
  - Compare year and venue.
  - Treat `venue == "CoRR"` as a preprint.

---

## 2. arXiv

### 2.1 Endpoint and transport

- `http://export.arxiv.org/api/query?id_list=1706.03762` → **301** to `https://export.arxiv.org/api/query?id_list=1706.03762`. [VERIFIED-LIVE] **Use https directly.** (The user manual still shows `http://`.)
- **429 problem.** [VERIFIED-LIVE] `https://export.arxiv.org/api/query?...` returned:
  ```
  HTTP/2 429
  content-type: text/html
  server: Google Frontend
  via: 1.1 google, 1.1 varnish, 1.1 varnish
  content-length: 14

  Rate exceeded.
  ```
  - This happened on the **first** https request, about 4 s after the single http request.
  - It repeated after waiting 30 s and after another 60 s.
  - After about 6 more minutes with no requests, the API answered normally (200), with requests spaced 5 s apart (§2.3b).
  - **There was no `Retry-After` header.**
  - The response is plain text, not Atom.
- Others report the same since about 2026-02-25: persistent 429s even at 90 s spacing. [REPORTED https://groups.google.com/a/arxiv.org/g/api/c/pNB3lnxf4mQ, https://github.com/openags/paper-search-mcp/pull/119]
- An arXiv staff member wrote on 2026-02-27: "Yes, we have made changes recently and over time, as the total use of our endpoints change", and pointed to the ToU. [VERIFIED-DOCS https://groups.google.com/a/arxiv.org/g/api/c/ycq8giRdZsQ]
  - The limit seems to apply to an IP or IP range. Our egress is a shared institutional IP, so other users may be using up the quota. [UNVERIFIED hypothesis]

### 2.2 Terms of use / rate limits

[VERIFIED-DOCS https://info.arxiv.org/help/api/tou.html]
- "When using the legacy APIs (including OAI-PMH, RSS, and the arXiv API), make no more than one request every three seconds" and "limit requests to a single connection at a time."
- The limits apply "to all of the machines under your control as a whole". Do not scale out to get around them. "These limits may change in the future."
- For higher rates, contact arXiv support.
- Do not represent the project as endorsed by arXiv. arXiv encourages linking to the abstract page.
- Note: the ToU calls the arXiv API a **"legacy API"**. No replacement metadata API is documented on that page. [VERIFIED-DOCS]
- The 2026-10-01 "updated rate limit policy" blog post is about **submissions only**: "All arXiv rate limit policies apply only to submitters." [VERIFIED-DOCS https://blog.arxiv.org/2026/10/01/updated-rate-limit-policy/] It does not affect the API.

### 2.3 Query API (from the user manual)

[VERIFIED-DOCS https://info.arxiv.org/help/api/user-manual.html]

Parameters:
- `search_query`
- `id_list` (comma-separated)
- `start` (0-based)
- `max_results`: default 10, slices ≤ 2000, total cap 30000; > 30000 → HTTP 400
- `sortBy` = `relevance|lastUpdatedDate|submittedDate`
- `sortOrder` = `ascending|descending`

If both `search_query` and `id_list` are given, `id_list` acts as a filter.

Field prefixes: `ti`, `au`, `abs`, `co`, `jr`, `cat`, `rn`, `id` (use `id_list` instead), `all`.

Syntax:
- Operators: `AND`, `OR`, `ANDNOT`.
- Group with `%28 %29`. Quote phrases with `%22`. Use `+` for spaces.
- Date range: `submittedDate:[YYYYMMDDTTTT+TO+YYYYMMDDTTTT]` (GMT).
- Example: `search_query=ti:%22attention+is+all+you+need%22+AND+au:vaswani&max_results=2`

Versions:
- A bare id returns the **latest** version.
- Appending `vN` returns that version.
- "The `id_list` parameter should be used rather than `search_query=id:xxx` to properly handle article versions."

Atom elements per `<entry>`:
- `id`: the abs URL, including the version, e.g. `http://arxiv.org/abs/1706.03762v7` [VERIFIED-LIVE].
- `published`: the v1 date.
- `updated`, `title`, `summary`.
- `author/name` and optional `arxiv:affiliation`.
- `category` and `arxiv:primary_category`.
- `arxiv:comment`.
- **`arxiv:journal_ref`** and **`arxiv:doi`**: the published-version link.
- `link rel="alternate"` (abs), `link rel="related" title="pdf"`, and `link rel="related" title="doi"` (optional).

Feed-level elements: `opensearch:totalResults`, `opensearch:startIndex`, `opensearch:itemsPerPage`.

Namespaces:
- Atom `http://www.w3.org/2005/Atom`
- `http://arxiv.org/schemas/atom`
- OpenSearch `http://a9.com/-/spec/opensearch/1.1/`

These namespace URIs are [VERIFIED-LIVE].

Errors come back as a feed with one `<entry>`. Its `<summary>` holds the message, e.g. "incorrect id format for 1234.12345".

Results update daily. Cache results and do not repeat a query within a day.

### 2.3b Live observations from the export API [VERIFIED-LIVE]

**Search.** `GET https://export.arxiv.org/api/query?search_query=ti:%22attention+is+all+you+need%22+AND+au:vaswani&max_results=2` → 200 (trimmed):
```xml
<feed xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/" xmlns:arxiv="http://arxiv.org/schemas/atom" xmlns="http://www.w3.org/2005/Atom">
  <title>arXiv Query: search_query=ti:"attention is all you need" AND au:vaswani&amp;id_list=&amp;start=0&amp;max_results=2</title>
  <opensearch:itemsPerPage>2</opensearch:itemsPerPage>
  <opensearch:totalResults>1</opensearch:totalResults>
  <opensearch:startIndex>0</opensearch:startIndex>
  <entry>
    <id>http://arxiv.org/abs/1706.03762v7</id>              <!-- latest version, http:// scheme -->
    <title>Attention Is All You Need</title>
    <updated>2023-08-02T00:41:18Z</updated>                  <!-- date of latest version -->
    <link href="https://arxiv.org/abs/1706.03762v7" rel="alternate" type="text/html"/>
    <link href="https://arxiv.org/pdf/1706.03762v7" rel="related" type="application/pdf" title="pdf"/>
    <summary>The dominant sequence transduction models ...</summary>
    <category term="cs.CL" scheme="http://arxiv.org/schemas/atom"/>
    <published>2017-06-12T17:57:34Z</published>               <!-- v1 date -->
    <arxiv:comment>15 pages, 5 figures</arxiv:comment>
    <arxiv:primary_category term="cs.CL"/>
    <author><name>Ashish Vaswani</name></author> ...
  </entry>
</feed>
```
- The namespaces are confirmed: Atom `http://www.w3.org/2005/Atom`, `arxiv` = `http://arxiv.org/schemas/atom`, `opensearch` = `http://a9.com/-/spec/opensearch/1.1/`.
- The entry `<id>` ends with the version (`v7`). Parse the latest version number from it.
- This live response showed no `arxiv:affiliation`.

**Journal reference and DOI.** `id_list=hep-th/9711200` (old-style, unversioned) → 200:
```xml
<id>http://arxiv.org/abs/hep-th/9711200v3</id>
<updated>1998-01-22T15:42:41Z</updated><published>1997-11-27T23:53:13Z</published>
<arxiv:journal_ref>Adv.Theor.Math.Phys.2:231-252,1998</arxiv:journal_ref>
<arxiv:doi>10.1023/A:1026654312961</arxiv:doi>
<link rel="related" href="https://doi.org/10.1023/A:1026654312961" title="doi"/>
```

**Specific version.** `id_list=1706.03762v1` → `<id>http://arxiv.org/abs/1706.03762v1</id>`. `updated` equals `published` (2017-06-12) and the PDF link is `.../pdf/1706.03762v1`.

**Unknown but well-formed ID.** `id_list=1234.12345` → 200 with `<opensearch:totalResults>0</opensearch:totalResults>` and **no entry**. This is not an error entry. Treat it as "not found".

**Server error.** `id_list=1706.03762,hep-th/9711200v2` and `id_list=hep-th/9711200v2` → **HTTP 500**. The body was an Atom error feed:
```xml
<entry><id>https://arxiv.org/api/errors</id><title>Error</title>
  <summary>The server encountered an internal error and was unable to complete your request. Either the server is overloaded or there is an error in the application.</summary>
  <author><name>arXiv api core</name></author></entry>
```
- An error entry is recognisable by `<id>https://arxiv.org/api/errors</id>` or `<title>Error</title>`.
- It may be a bug with old-style **versioned** IDs, or transient overload. That is [UNVERIFIED], since it only reproduced twice.
- Mitigation: for old-style IDs, query without the version and choose the version from OAI `arXivRaw` or DataCite `dates[]`. Do not batch IDs of different styles together, so one bad ID cannot fail a whole batch.

**Caching.** The feed `<updated>` for one query was about 55 min earlier than the request time, so responses are CDN-cached (Google Frontend + Varnish).

### 2.4 OAI-PMH fallback (worked live)

[VERIFIED-LIVE] `GET https://oaipmh.arxiv.org/oai?verb=GetRecord&identifier=oai:arXiv.org:1706.03762&metadataPrefix=arXiv` → 200 `text/xml`, served by Google Frontend. The `responseDate` was 2026-12-03, so the response looked cached.

```xml
<arXiv xmlns="http://arxiv.org/OAI/arXiv/">
  <id>1706.03762</id><created>2023-08-02</created><updated>2023-08-03</updated>
  <authors><author><keyname>Vaswani</keyname><forenames>Ashish</forenames></author>...</authors>
  <title>Attention Is All You Need</title><categories>cs.CL cs.LG</categories>
  <comments>15 pages, 5 figures</comments><license>http://arxiv.org/licenses/nonexclusive-distrib/1.0/</license>
  <abstract>...</abstract>
```

⚠ In the `arXiv` format, `<created>` was 2023-08-02 for a 2017 paper, so it is **not** the v1 date here. Use `arXivRaw` to get version dates.

[VERIFIED-LIVE] `metadataPrefix=arXivRaw`, identifier `oai:arXiv.org:hep-th/9711200`:
```xml
<arXivRaw xmlns="http://arxiv.org/OAI/arXivRaw/">
  <id>hep-th/9711200</id><submitter>Juan Maldacena</submitter>
  <version version="v1"><date>Thu, 27 Nov 1997 23:53:13 GMT</date><size>21kb</size></version>
  <version version="v2"><date>Mon, 08 Dec 1997 18:59:11 GMT</date>...</version>
  <version version="v3"><date>Thu, 22 Jan 1998 15:42:41 GMT</date>...</version>
  <title>The Large N Limit of Superconformal Field Theories and Supergravity</title>
  <authors>Juan M. Maldacena</authors>          <!-- single string, needs splitting -->
  <categories>hep-th</categories>
  <report-no>HUTP-98/A097</report-no>
  <journal-ref>Adv.Theor.Math.Phys.2:231-252,1998</journal-ref>
  <doi>10.1023/A:1026654312961</doi>
</arXivRaw>
```

OAI-PMH falls under the same 1 req / 3 s ToU. It is a per-ID lookup, not a title search, so it suits verifying a cited arXiv ID but not discovering one.

### 2.5 arXiv DOIs (10.48550) via DataCite

[VERIFIED-LIVE] `https://api.datacite.org/dois/10.48550/arXiv.1706.03762` → 200. Facts from the response:
- `doi` is lower-cased: `10.48550/arxiv.1706.03762`.
- `publisher: "arXiv"`.
- `types.resourceTypeGeneral: "Preprint"`, `types.bibtex: "misc"`.
- `identifiers: [{"identifier":"1706.03762","identifierType":"arXiv"}]`.
- `version: "7"`.
- `dates[]` has one `Submitted`/`Updated` pair per version, with `dateInformation: "v1"…`.
- `url: "https://arxiv.org/abs/1706.03762"`.
- `rightsList[0].rightsUri` is the arXiv licence.

Lookup is case-insensitive: `10.48550/ARXIV.1706.03762` → 200.

**Published-version link** [VERIFIED-LIVE]. When arXiv knows the journal DOI, the DataCite record carries it:
```json
// GET https://api.datacite.org/dois/10.48550/arXiv.hep-th/9711200
"relatedIdentifiers":[{"relationType":"IsVersionOf","relatedIdentifier":"10.1023/a:1026654312961","relatedIdentifierType":"DOI"}]
```
- This matches arXivRaw `<doi>`, lower-cased.
- 1,352,414 arXiv DataCite records have an `IsVersionOf` relation (query `relatedIdentifiers.relationType:IsVersionOf&client-id=arxiv.content`).
- 0 have `IsPreviousVersionOf`.
- 1706.03762 has `relatedIdentifiers: []`, because no DOI was recorded on arXiv.

**This makes DataCite a usable, un-throttled substitute for most arXiv-ID verification while export.arxiv.org 429s.** It covers title, authors, year, version count and published DOI. It does not give `journal_ref` text, comments or categories beyond `subjects`.

Old-style IDs work in the DOI path: `10.48550/arXiv.hep-th/9711200`. [VERIFIED-LIVE]

### 2.6 arXiv implementation recommendations

- Parse IDs with a regex for:
  - new style `\d{4}\.\d{4,5}(v\d+)?`
  - old style `[a-z\-]+(\.[A-Z]{2})?/\d{7}(v\d+)?`
  - `arXiv:` prefixes, abs/pdf URLs, and `10.48550/arXiv.` DOIs
- Keep the version separately.
- Resolution order for a known arXiv ID:
  1. DataCite `GET /dois/10.48550/arXiv.{id}`. Cheap and reliable.
  2. If more is needed (`journal_ref`, comments), the export API with `id_list` (batch up to ~50–100 ids per call), otherwise OAI-PMH `arXivRaw`.
- Title/author search uses the export API `search_query=ti:"..."+AND+au:surname`. It may be unavailable, so **design the pipeline so arXiv search is optional**. Use DataCite `client-id=arxiv.content` title queries as a fallback (§3.4), and Crossref/OpenAlex/S2 as well.
- Rate limiting:
  - Use a global (process-wide) token bucket of 1 request per ≥ 3 s, with a single connection.
  - On 429 with no Retry-After: exponential backoff starting at about 10–30 s, capped. After N failures, mark the source "unavailable" for this run.
  - **Never report "not found" because of a 429.**
- A cited version such as v1 can differ from the latest. Flag the citation when the cited version is not the latest, or when a `journal_ref`/`doi` exists and the citation is to the preprint ("published version available").

---

## 3. DataCite REST API

### 3.1 Basics

- Base URL `https://api.datacite.org`. The test system is `https://api.test.datacite.org`.
- Reading needs no authentication. REST API v2 is current. The v1 `/works`, `/members` and `/data-centers` endpoints are deprecated. [VERIFIED-DOCS https://support.datacite.org/docs/api]
- DataCite asks clients to send a User-Agent that identifies the script, plus a `mailto:` contact. [VERIFIED-DOCS https://support.datacite.org/docs/api]

Rate limits [VERIFIED-DOCS https://support.datacite.org/docs/rate-limit, page updated 2026-08-07], per IP per 5 minutes:

| Tier | Limit | Condition |
|---|---|---|
| Authenticated | 3000 | DataCite credentials |
| Identified | 1000 | User-Agent **with an email address** or `mailto=` query param |
| Unidentified | 500 | anything else |

- doi.org content negotiation: 1000 per 5 min.
- Over the limit → 429. No Retry-After is documented, and DataCite recommends incremental backoff.
- Our UA has no email, so CiteProof is **unidentified (500/5 min)**. Make the contact email a user config option. Do not hard-code one.
- No `X-RateLimit-*` headers were observed. [VERIFIED-LIVE]

### 3.2 Single DOI: `GET /dois/{doi}`

[VERIFIED-LIVE] `https://api.datacite.org/dois/10.48550/arXiv.1706.03762` → 200 `application/json`. Shape (trimmed):

```jsonc
{"data":{"id":"10.48550/arxiv.1706.03762","type":"dois","attributes":{
  "doi":"10.48550/arxiv.1706.03762",
  "titles":[{"title":"Attention Is All You Need"}],
  "creators":[{"name":"Vaswani, Ashish","nameType":"Personal","givenName":"Ashish","familyName":"Vaswani",
               "affiliation":[],"nameIdentifiers":[]}, ...],
  "publisher":"arXiv",                    // string by default
  "publicationYear":2017,                 // integer
  "types":{"ris":"GEN","bibtex":"misc","citeproc":"article","schemaOrg":"CreativeWork",
           "resourceType":"Article","resourceTypeGeneral":"Preprint"},
  "identifiers":[{"identifier":"1706.03762","identifierType":"arXiv"}],
  "relatedIdentifiers":[],
  "version":"7",
  "dates":[{"date":"2017-06-12T17:57:34Z","dateType":"Submitted","dateInformation":"v1"}, ...],
  "subjects":[{"subject":"Computation and Language (cs.CL)","subjectScheme":"arXiv"}, ...],
  "url":"https://arxiv.org/abs/1706.03762",
  "state":"findable",
  "rightsList":[...], "descriptions":[{"description":"The dominant sequence ..."}],
  "container":{...}, "relatedItems":[], "versionCount":..., "versionOfCount":...,
  "citationCount":..., "created":..., "registered":..., "updated":...}}}
```

All attribute keys observed: `doi, prefix, suffix, identifiers, alternateIdentifiers, creators, titles, publisher, container, publicationYear, subjects, contributors, dates, language, types, relatedIdentifiers, relatedItems, sizes, formats, version, rightsList, descriptions, geoLocations, fundingReferences, xml, url, contentUrl, metadataVersion, schemaVersion, source, isActive, state, reason, viewCount, viewsOverTime, downloadCount, downloadsOverTime, referenceCount, citationCount, citationsOverTime, partCount, partOfCount, versionCount, versionOfCount, created, registered, published, updated`.

Notes [VERIFIED-LIVE]:
- `?publisher=true` turns `publisher` into an object: `{"name":"Zenodo"}`.
- `?affiliation=true` changes `affiliation` into an object list. It was empty in the sample.
- `titles` can carry a `titleType` (e.g. `Subtitle`, `AlternativeTitle`); this is from the schema and [UNVERIFIED-LIVE]. Take the entry **without** `titleType` as the main title.
- Organisation creators have `nameType: "Organizational"` and only `name`. Per the schema, [UNVERIFIED-LIVE].

Not found → **404**:
```json
{"errors":[{"status":"404","title":"The resource you are looking for doesn't exist."}]}
```

Content negotiation on the API itself works. [VERIFIED-LIVE]
- `Accept: application/x-bibtex` on `/dois/{doi}` → 200 `application/x-bibtex`.
- Path form `/dois/application/x-bibtex/{doi}` → 200:
```bibtex
@misc{https://doi.org/10.48550/arxiv.1706.03762,
  doi = {10.48550/ARXIV.1706.03762},
  url = {https://arxiv.org/abs/1706.03762},
  author = {Vaswani, Ashish and Shazeer, Noam and ...},
  title = {Attention Is All You Need},
  publisher = {arXiv},
  year = {2017},
  copyright = {arXiv.org perpetual, non-exclusive license}
}
```
Note that the BibTeX key is a URL. Regenerate keys rather than use it.

### 3.3 Version relations

[VERIFIED-LIVE] Zenodo pattern:
- Version DOI `10.5281/zenodo.25101382` has `relatedIdentifiers: [{"relationType":"IsVersionOf","relatedIdentifier":"10.5281/zenodo.25101381","relatedIdentifierType":"DOI"}]`, `version: "1.0"`.
- Concept DOI `10.5281/zenodo.25101381` has `[{"relationType":"HasVersion","relatedIdentifier":"10.5281/zenodo.25101382",...}]`, `versionCount: 1`.

The arXiv pattern is `IsVersionOf` → journal DOI (§2.5).

The DataCite schema also defines other relation types: `IsPreviousVersionOf`, `IsNewVersionOf`, `IsPublishedIn`, `IsIdenticalTo`, `IsSupplementTo`, `Cites`, and so on. I did not confirm them in today's docs. [UNVERIFIED-DOCS]

Recommendation:
- Treat `IsVersionOf`, `IsPreviousVersionOf`, `IsNewVersionOf`, `IsIdenticalTo` and `HasVersion` with `relatedIdentifierType == "DOI"` as candidate "other version" links.
- Then resolve the target via Crossref/DataCite and verify that its title and authors match before suggesting it.

### 3.4 Search: `GET /dois?query=...`

[VERIFIED-LIVE] Elasticsearch query-string syntax on field paths. Use `curl -g`, or URL-encode `[ ]`.
```
GET https://api.datacite.org/dois?query=titles.title:%22Attention%20Is%20All%20You%20Need%22&page[size]=3&fields[dois]=doi,titles,publicationYear,publisher,types,creators
→ {"data":[...],"meta":{"total":122,"totalPages":41,"page":1,...},"links":{"self":...,"next":"...page%5Bnumber%5D=2..."}}
```
- Phrase search matches substrings of longer titles. The top hits were 2026 Zenodo items with titles such as "~~Attention~~ 6GB Is All You Need…". **Always score candidates yourself.** DataCite contains a lot of self-deposited Zenodo material, and these can look like hallucination "confirmations".
- Restricting by repository works: `client-id=arxiv.content` plus `query=titles.title:"Attention Is All You Need" AND creators.familyName:Vaswani` → total 1, `10.48550/arxiv.1706.03762`.
- Combining with a prefix works: `query=relatedIdentifiers.relationType:IsVersionOf AND prefix:10.5281`.
- Paging uses `page[size]` and `page[number]`; there is cursor paging for deep pages, per prior knowledge [UNVERIFIED-LIVE]. Sparse fields use `fields[dois]=a,b,c`.

Other filters such as `resource-type-id`, `published` and `client-id` are documented on DataCite support pages. I tested only `client-id`. [UNVERIFIED-DOCS for the others]

### 3.5 DataCite implementation recommendations

- Use DataCite as the authority for DataCite-registered DOIs: arXiv `10.48550`, Zenodo `10.5281`, figshare, Dryad, institutional repositories, software and datasets.
- Route DOIs by registration agency. Either call `https://doi.org/ra/{doi}` (not tested here), or try Crossref first and fall back to DataCite on 404.
- Normalise:
  - main title = first title without `titleType`
  - authors = `familyName`/`givenName` (fallback `name`, split on comma)
  - year = `publicationYear` (int)
  - type = `types.resourceTypeGeneral` (`Preprint`, `Dataset`, `Software`, `JournalArticle`, `Text`, …)
  - publisher (string, or object with `publisher=true`)
- Evidence record: keep the request URL, `attributes.updated` and the JSON paths used. These support traceable corrections.
- Back off on 429. Budget ≤ 500 requests per 5 min if unidentified.

---

## 4. Cross-source notes for the CiteProof engine

- **Three-state results**: `found` / `not_found` / `unavailable`.
  - DBLP's Anubis 202 and arXiv's 429 are both "unavailable". A reference must never be marked hallucinated because a source was unavailable.
- **Preprint ↔ published linking**, in order of preference:
  1. DataCite `IsVersionOf` on the arXiv DOI.
  2. arXiv `journal_ref`/`doi`.
  3. A dblp non-CoRR record with the same normalised title and authors.
- HTTP client settings:
  - Shared UA.
  - Per-host rate limiters: dblp 1/s with `app=`; arXiv 1/3 s with a single connection; DataCite about 1.5/s.
  - Response caching keyed by URL, honouring dblp `max-age=28800`.
  - Always use `https`.

## Sources

- dblp FAQ, search API: https://dblp.org/faq/How+to+use+the+dblp+search+API.html (fetch with `?app=...`)
- dblp FAQ, crawling and rate limits: https://dblp.org/faq/Am+I+allowed+to+crawl+the+dblp+website.html
- dblp FAQ, name suffixes: https://dblp.uni-trier.de/faq/1474704 ; https://blog.dblp.org/2020/03/18/name-disambiguation-suffixes-in-dblp
- dblp Anubis reports: https://github.com/bateman/dblp-search-ext/pull/68 , https://github.com/cryptobib/db/issues/334 , https://github.com/szeider/mcp-dblp/issues/7 , https://github.com/GrayXu/dblp-skills/issues/1
- arXiv API ToU: https://info.arxiv.org/help/api/tou.html
- arXiv API user manual: https://info.arxiv.org/help/api/user-manual.html
- arXiv API group (rate limits, 2026): https://groups.google.com/a/arxiv.org/g/api/c/ycq8giRdZsQ , https://groups.google.com/a/arxiv.org/g/api/c/pNB3lnxf4mQ
- arXiv submission rate-limit blog (not API): https://blog.arxiv.org/2026/10/01/updated-rate-limit-policy/
- DataCite API: https://support.datacite.org/docs/api ; rate limits: https://support.datacite.org/docs/rate-limit

---

## Corrections

Added in the completeness review of 2026-12-11.

1. **§3.5, `doi.org/ra` was "not tested here".** It was tested in 02 §6 and re-checked today. `GET https://doi.org/ra/10.1038/nature14539,10.48550/arXiv.1706.03762,10.9999/doesnotexist.xyz` → `[{"DOI":…,"RA":"Crossref"},{"DOI":…,"RA":"DataCite"},{"DOI":…,"status":"DOI does not exist"}]` [VERIFIED-LIVE]. Route by RA first. Do **not** use "Crossref 404 → assume DataCite".
2. **§2.5 / §3.5, DataCite `resourceTypeGeneral` for arXiv.** It is not always `Preprint`. Older arXiv DOIs carry `Text`: `10.48550/arXiv.hep-th/9711200` → `Text`, re-checked today, and 11 §3.3 reports `Text` for `1207.7214` [VERIFIED-LIVE]. Identify arXiv records by prefix `10.48550` or `identifiers[].identifierType == "arXiv"`, not by resource type.
3. **Contradiction with 01 §6.4 and 11 §3.4.** Both say DBLP is blocked. The `app=` fix described here was re-verified today: the search API returned 200 JSON and `/rec/conf/nips/VaswaniSPUJGKP17.xml?app=CiteProof_0.1` returned 200 `application/xml`. Without `app` the search API returned 202 `text/html` [VERIFIED-LIVE]. That makes this file authoritative. The SPARQL endpoint (`https://sparql.dblp.org/sparql`, which 11 §3.4 found working live) is a second fallback.
4. **§2.1, arXiv.** Re-checked today: `https://export.arxiv.org/api/query?id_list=1706.03762` → 200, entry `http://arxiv.org/abs/1706.03762v7`, no 429 on a single request [VERIFIED-LIVE]. The ToU text "no more than one request every three seconds … single connection" was re-confirmed on https://info.arxiv.org/help/api/tou.html [VERIFIED-DOCS].
