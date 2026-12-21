# 05: PDF (GROBID) and LaTeX reference and citation extraction

> **Superseded in part by the design decisions of 2026-12-11** (`docs/SPEC.md`, REQUIREMENTS.md §2, ARCHITECTURE.md ADR-001/002/004). There is no AI/ML at runtime: GROBID, CERMINE, AnyStyle, PyMuPDF/pymupdf4llm, embeddings, NLI and LLMs are excluded, and the "claims" extra (semantic claim verification) is dropped. PDF extraction is the deterministic pdfplumber + pypdfium2 path of note 08 only; hishel, aiolimiter, unidecode and pybtex-as-`.bst`-renderer are not used. Where this note says otherwise, it is kept only as background evidence.

Researched: 2026-12-11. Host: Linux, Docker 29.10.2, TeX Live 2026, Python 3.12.15 / 3.13.17 / 3.14.4 (via `uv`).

Legend:
- **[VERIFIED-LIVE]**: observed on this machine today, from a real request or a real run.
- **[VERIFIED-DOCS <url>]**: stated in the official docs fetched today.
- **[UNVERIFIED]**: from memory, or not confirmed.

Experiments used a local working directory (not part of the project) holding the full TEI for
arXiv 1706.03762, the `processReferences` output, a LaTeX test corpus with compiled
natbib/biblatex `.aux`, `.bbl` and `.bcf` files, and small scripts for pylatexenc 3,
pylatexenc 2.11 and TexSoup.

---

## 1. GROBID: versions and images

### 1.1 Releases (GitHub API, `kermitt2/grobid`) [VERIFIED-LIVE]

| tag | published |
|---|---|
| **0.9.1** | 2026-08-04 (latest) |
| 0.9.0 | 2026-04-07 |
| 0.8.2 | 2025-05-11 |
| 0.8.1 | 2024-09-14 |
| 0.8.0 | 2023-11-26 |

0.8.x is no longer current. Target **0.9.1**.

Relevant changes in 0.9.x, from the GitHub release notes [VERIFIED-LIVE: GitHub releases API]:

**0.9.0:**
- Consolidated items are now marked explicitly in the TEI (#1313).
- New `/api/health` reports more detail (#1373).
- Returns XML by default when no `Accept` header is sent (#1405).
- Reworked Crossref integration with better handling of API limits (#1398).
- Separate glutton and Crossref timeouts (#1340).
- Fetches ORCID from Crossref (#1406).
- Upgraded to JDK 21.
- Native ARM64 support and multi-arch Docker images.
- Extracts URLs from PDF annotations (#1315).
- Retrained models.

**0.9.1:**
- Updated pdfalto to 0.6.2, which gives **deterministic output**. Before this, the same PDF could yield different line and block structure across runs. This matters for our reproducibility and evidence trail.
- Superscript citation callouts are now separated from adjacent words.
- Rootless Docker images (#1442).
- Prometheus endpoint `/metrics/prometheus`.
- Sentence-segmentation re-alignment rewritten (#1457).
- pdfalto temp files now go to `grobid-home/tmp`.

### 1.2 Docker images (Docker Hub API) [VERIFIED-LIVE]

| repo:tag | compressed size | pushed |
|---|---|---|
| `grobid/grobid:0.9.1-crf` | 510 MB | 2026-08-04 |
| `grobid/grobid:0.9.1-full` | 14.8 GB | 2026-08-04 |
| `grobid/grobid:0.9.0-crf` / `0.9.0-full` | 501 MB / 10.3 GB | 2026-04-07 |
| `grobid/grobid:0.8.2.1-crf` / `-full` | 410 MB / 9.5 GB | 2025-12-02 |
| `lfoppiano/grobid:latest-crf` (= `latest-develop`) | 439 MB | 2026-12-11 (nightly/dev) |
| `lfoppiano/grobid:latest-full-cpu` | 5.8 GB | 2026-12-11 |

- The pulled `grobid/grobid:0.9.1-crf` image takes **1.72 GB on disk** (510 MB content) [VERIFIED-LIVE].
- `grobid/grobid` holds the official releases. `lfoppiano/grobid` holds the maintainer's development and nightly builds; it uses the same tag conventions but its `latest-*` tags move. **Pin `grobid/grobid:0.9.1-crf`** [VERIFIED-DOCS https://grobid.readthedocs.io/en/latest/Grobid-docker/].

What the docs say about the two image types [VERIFIED-DOCS https://grobid.readthedocs.io/en/latest/Grobid-docker/]:
- **CRF image:** about 500 MB.
- **Full image (DL + CRF):** several GB. `-full-cpu` has no CUDA libraries but is still over 3 GB. GPU variants are `-full-gpu` (CUDA 12.8) and `-full-gpu-cu126`, which is needed for V100/P100 cards.
- **Accuracy:** the full image gives "2 to 4 F1 points on reference parsing and 2 to 5 on citation context identification" over CRF-only. It is slower and uses more memory on CPU.
- **Memory:** about 4 GB for full text, 3 GB for citations, 6–8 GB for intensive batch use.
- **Docker run flags:** use `--init --ulimit core=0`. Port 8070 is the API and 8071 is admin/health.
- **Configuration:** done through a mounted `grobid.yaml`. "Environment-variable configuration is no longer supported."
- **Apple Silicon:** the CRF image runs on arm64, but the docs say Apple Silicon needs `--platform linux/amd64`. This looks inconsistent; we have not tested it on a Mac [UNVERIFIED].

### 1.3 Running container (left running) [VERIFIED-LIVE]

```bash
docker pull grobid/grobid:0.9.1-crf
docker run -d --name citeproof-grobid --init --ulimit core=0 \
  -p 127.0.0.1:8070:8070 grobid/grobid:0.9.1-crf
```

- The container was ready in under 20 s.
- The container runs as `uid=0(root)`. The rootless variant from 0.9.1 is presumably a separate tag; we did not look for it [UNVERIFIED].
- Admin port 8071 is **not** published; only 8070 is bound, to loopback.

Service checks [VERIFIED-LIVE]:

```
GET /api/isalive  -> true                       (text/plain)
GET /api/version  -> {"version":"0.9.1","revision":"0.9.1"}
GET /api/health   -> {"initialized":true,"ready":true,
                      "pool":{"initialized":true,"active":0,"idle":0,"maxActive":10},
                      "models":{"loaded":{"citation":"wapiti","reference-segmenter":"wapiti",
                         "fulltext":"wapiti","segmentation":"wapiti","header":"wapiti",
                         "name-citation":"wapiti", ...},"failed":{},"totalLoaded":12,"totalFailed":0},
                      "grobidHomeConfigured":true}
```

- The engine is `"wapiti"`, which is the CRF engine.
- For readiness checks, use `/api/health` and require `.ready == true` and `.models.totalFailed == 0`. `isalive` alone is not enough.

Default `grobid.yaml` inside the image (`/opt/grobid/grobid-home/config/grobid.yaml`) [VERIFIED-LIVE]:

```yaml
consolidation:
  service: "crossref"          # or "glutton"
  glutton: { url: "http://localhost:8080", timeoutSec: 60 }
  crossref:
    mailto:                    # empty
    token:                     # empty
    timeoutSec: 60
    # minRequestIntervalMs auto: Plus=7ms/150req/s, Polite=100ms/10req/s, Public=200ms/5req/s
    postValidation: true
proxy: { host:, port: }
corsAllowedOrigins: "*"        # NOTE: any web page in the user's browser can POST to localhost:8070
concurrency: 10
poolMaxWait: 1
pdf.pdfalto: { memoryLimitMb: 6096, timeoutSec: 120 }
sentenceDetectorFactory: OpenNLPSentenceDetectorFactory
```

---

## 2. GROBID REST API

**Base URL:** `http://127.0.0.1:8070/api/`.

**Request formats:**
- PDF endpoints take `multipart/form-data`, with the file in field `input`.
- Text endpoints take `application/x-www-form-urlencoded`.

Sources: [VERIFIED-DOCS https://grobid.readthedocs.io/en/latest/Grobid-service/], with live checks as noted.

| Endpoint | Method | Key params (default) | Live |
|---|---|---|---|
| `/api/isalive`, `/api/version`, `/api/health` | GET | none | yes |
| `/api/processFulltextDocument` | POST/PUT | `input` (PDF), `consolidateHeader` (**1**), `consolidateCitations` (0), `consolidateFunders` (0), `includeRawCitations` (0), `includeRawAffiliations` (0), `includeRawCopyrights` (0), `segmentSentences`, `teiCoordinates` (repeatable), `generateIDs`, `start`/`end` (1-based pages, -1 = all), `flavor` | yes, 200 in 23 s for a 15-page PDF |
| `/api/processHeaderDocument` | POST/PUT | `consolidateHeader` (**1**) | yes, 200 |
| `/api/processReferences` | POST/PUT | `input`, `consolidateCitations` (0), `includeRawCitations` (0) | yes, 200 in 1.5 s, 40 refs |
| `/api/processCitation` | POST/PUT | `citations` (one string), `consolidateCitations` (0), `includeRawCitations` (0) | yes |
| `/api/processCitationList` | **POST only** | `citations` (repeat the field for each string), `consolidateCitations`, `includeRawCitations` | yes. GET returns 405. |

Parameter values:
- `consolidateHeader`:
  - 0: none.
  - 1: consolidate and inject all extra metadata. This is **the default**.
  - 2: inject the DOI only.
  - 3: use only an extracted DOI.
- `consolidateCitations`:
  - 0: none (default).
  - 1: inject all metadata.
  - 2: inject the DOI only.

Accept headers:
- The default response is TEI XML.
- `Accept: application/x-bibtex` gives BibTeX from `processReferences`, `processCitation` and `processCitationList`. We confirmed this live for `processCitation`.

Response codes:
- 200 OK.
- 204: no content was extracted.
- 400, 500.
- **503: all engines are busy.** Retry after 5–10 s for full text, 3–6 s for references, 1 s for citation strings.

`teiCoordinates` element names [VERIFIED-DOCS https://grobid.readthedocs.io/en/latest/Coordinates-in-PDF/]: `ref, biblStruct, persName, figure, formula, head, s, p, note, title, affiliation`. Coordinates on `s` require `segmentSentences=1`.

### 2.1 PRIVACY: consolidation must be off by default (both header and citations)

Server-side defaults:
- `consolidateHeader` defaults to **1** on the server.
- With the default config, the server sends the paper's extracted header metadata to **api.crossref.org**, with no `mailto` set.
- Crossref is the default consolidation service. The alternative is a self-hosted biblio-glutton (`service: "glutton"`) [VERIFIED-DOCS https://grobid.readthedocs.io/en/latest/Consolidation/] [VERIFIED-LIVE yaml].

The official Python client is also unsafe by default:
- `grobid-client-python` 0.2.2 defaults to `consolidate_header=True` and `consolidate_citations=False` in `GrobidClient.process()` and `process_paths()` [VERIFIED-LIVE: read the installed source].

**CiteProof rule:**
1. **Always send `consolidateHeader=0` and `consolidateCitations=0` explicitly.** Never rely on defaults.
2. Do the verification ourselves, through our own Crossref, OpenAlex and similar adapters, with our own logging and evidence.
3. Optionally ship a `grobid.yaml` that sets `consolidation.service: "glutton"` with an unroutable URL, so that consolidation cannot reach Crossref even if a flag slips. Mounting a config is the only supported way to configure 0.9.x.

Consolidated output is labelled in the TEI [VERIFIED-DOCS Consolidation page]:
- `status="consolidated"` plus `source="crossref"` or `source="glutton"`: matched and enriched by the service.
- `status="extracted"`: GROBID output only. This is what we saw live on every element.

**Treat any `status="consolidated"` in TEI we receive as a configuration error.**

Security notes:
- `corsAllowedOrigins: "*"` is the default. Bind to `127.0.0.1` only. Do not publish 8071.

### 2.2 Live requests (copy-paste ready)

```bash
# Full text with in-text citation coordinates (privacy-safe)
curl -s -F input=@paper.pdf \
  -F consolidateHeader=0 -F consolidateCitations=0 \
  -F includeRawCitations=1 -F segmentSentences=1 \
  -F teiCoordinates=ref -F teiCoordinates=biblStruct -F teiCoordinates=s \
  http://127.0.0.1:8070/api/processFulltextDocument > paper.tei.xml

# Bibliography only (fast)
curl -s -F input=@paper.pdf -F consolidateCitations=0 -F includeRawCitations=1 \
  http://127.0.0.1:8070/api/processReferences

# Parse one raw reference string (e.g. from a .bbl or a pasted list)
curl -s --data-urlencode 'citations=Smith, J. A., & Doe, R. (2019). ...' \
  -d consolidateCitations=0 -d includeRawCitations=1 \
  http://127.0.0.1:8070/api/processCitation

# Many strings: repeat the field
curl -s --data-urlencode 'citations=...' --data-urlencode 'citations=...' \
  -d consolidateCitations=0 http://127.0.0.1:8070/api/processCitationList
```

### 2.3 Observed TEI for arXiv 1706.03762 ("Attention Is All You Need", v7) [VERIFIED-LIVE]

Run settings: GROBID 0.9.1, CRF image, settings as above.

Counts:
- 40 `listBibl/biblStruct`. This matches the paper's 40 references.
- 228 `<s>` elements.
- 58 `<ref type="bibr">` elements, all with a `target`.
- `ref` types seen: `bibr, figure, table, foot, url`.

**Header / root:**
- Namespace `http://www.tei-c.org/ns/1.0`.
- Paper title at `teiHeader/fileDesc/titleStmt/title[@level="a"][@type="main"]`.
- Paper identifiers at `teiHeader/.../sourceDesc/biblStruct/idno[@type="MD5"]` and `idno[@type="arXiv"]` (here `arXiv:1706.03762v7[cs.CL]`).
- Page sizes come from `facsimile/surface`:
  ```xml
  <facsimile>
    <surface n="1" ulx="0.0" uly="0.0" lrx="612.0" lry="792.0"/>
  ```

**Bibliography location:** `TEI/text/back/div[@type="references"]/listBibl/biblStruct`. In this output, `<div>` sometimes carries an explicit `xmlns`. Use namespace-aware XPath `//tei:back//tei:listBibl/tei:biblStruct`.

Journal or proceedings article with an `analytic` part:

```xml
<biblStruct coords="11,129.58,270.65,376.07,8.64;11,129.58,281.38,374.42,8.82;11,129.27,292.29,140.47,8.82"
            status="extracted" xml:id="b10">
  <analytic>
    <title level="a" type="main">Deep residual learning for image recognition</title>
    <author><persName><forename type="first">Kaiming</forename><surname>He</surname></persName></author>
    ...
  </analytic>
  <monogr>
    <title level="m">Proceedings of the IEEE Conference on Computer Vision and Pattern Recognition</title>
    <meeting>the IEEE Conference on Computer Vision and Pattern Recognition</meeting>
    <imprint>
      <date type="published" when="2016">2016</date>
      <biblScope unit="page" from="770" to="778" />
    </imprint>
  </monogr>
  <note type="raw_reference">Kaiming He, Xiangyu Zhang, Shaoqing Ren, and Jian Sun. Deep residual learning for im- age recognition. In Proceedings of the IEEE Conference on Computer Vision and Pattern Recognition, pages 770-778, 2016.</note>
</biblStruct>
```

Monograph-only entry with an arXiv id. **Note that the title was lost**: the CRF model put it into `note[@type="report_type"]`.

```xml
<biblStruct coords="10,129.58,616.05,374.42,8.82;10,129.58,626.96,100.17,8.82" status="extracted" xml:id="b0">
  <monogr>
    <title/>
    <author><persName><forename type="first">Jimmy</forename><surname>Lei Ba</surname></persName></author>
    ...
    <author><persName><forename type="first">Geoffrey</forename><forename type="middle">E</forename><surname>Hinton</surname></persName></author>
    <idno type="arXiv">arXiv:1607.06450</idno>
    <imprint><date type="published" when="2016">2016</date></imprint>
  </monogr>
  <note type="report_type">Layer normalization. arXiv preprint</note>
  <note type="raw_reference">Jimmy Lei Ba, Jamie Ryan Kiros, and Geoffrey E Hinton. Layer normalization. arXiv preprint arXiv:1607.06450, 2016.</note>
</biblStruct>
```

- Other `idno` forms seen: untyped `<idno>CoRR, abs/1409.0473</idno>`.
- DOI form, from `processCitation`: `<idno type="DOI">10.1016/j.joi.2019.01.005</idno>` plus `<ptr target="https://doi.org/..."/>` inside `analytic`.
- Volume and issue appear as `<biblScope unit="volume">13</biblScope>` and `<biblScope unit="issue">2</biblScope>`.
- Pages appear as `<biblScope unit="page" from="456" to="470"/>`.
- Journal titles appear as `monogr/title[@level="j"]`.

**In-text citations** (sentence-segmented, with coordinates):

```xml
<s coords="2,108.00,100.16,396.00,8.64;2,108.00,111.07,396.00,8.64;2,108.00,121.98,349.16,8.64">
  Recurrent neural networks, long short-term memory
  <ref type="bibr" coords="2,323.57,100.16,16.73,8.64" target="#b12">[13]</ref> and gated recurrent
  <ref type="bibr" coords="2,424.34,100.16,11.75,8.64" target="#b6">[7]</ref> ... machine translation
  <ref type="bibr" coords="2,416.91,121.98,15.89,8.64" target="#b34">[35,</ref><ref type="bibr"
       coords="2,435.76,121.98,7.52,8.64" target="#b1">2,</ref><ref type="bibr"
       coords="2,446.25,121.98,7.27,8.64" target="#b4">5]</ref>.</s>
```

**`coords` format** [VERIFIED-DOCS Coordinates page, consistent with live output]:
- Each box is `page,x,y,w,h`.
- Pages are 1-based.
- The origin is top-left, and units are PDF points.
- Multiple boxes are separated by `;`.

So the **page number is the first integer of `coords`**. A grouped callout "[35, 2, 5]" is split into **one `<ref>` per key**. The bracket characters stay inside the ref text.

### 2.4 Observed quality issues (CRF image, this paper) [VERIFIED-LIVE]

- **Missing titles:** 7 of 40 `biblStruct` have an empty main title (b0, b8, b17, b20, b27, b30, b37). The title text usually survives in `note[@type="raw_reference"]` and sometimes in `note[@type="report_type"]`.
  - **Always request `includeRawCitations=1`.** Use the raw string as fallback evidence and for our own matching.
- **Spurious "uncited" references:** 5 bibliography entries (b13, b22, b25, b38, b39) had no `<ref type="bibr">` pointing at them. They *are* cited, but inside **table cells** (for example `<cell>Huang &amp; Harper (2009) [14]</cell>`), where GROBID did not link callouts.
  - Report "uncited reference" findings from PDFs as low confidence. Optionally run a regex fallback over `<cell>`/`<figDesc>` text for `[n]` patterns.
- **Title loss in `processCitationList`:** "BERT: Pre-training of deep bidirectional transformers…" came back as title "Pre-training of deep bidirectional transformers". The "BERT:" prefix was lost. Expect this kind of loss with CRF.
- **Bad author splits:** the PDF header produced fake authors ("Google Brain", "Google Research").
- **Runtime:** `processFulltextDocument` took about 23 s on CPU for a 15-page paper, the first call after startup. `processReferences` took 1.5 s.

### 2.5 `processReferences` vs `processFulltextDocument` [VERIFIED-LIVE]

- `processReferences` returned the same 40 `biblStruct`, but **without `coords`**, even with `teiCoordinates=biblStruct` sent. The parameter is undocumented for this endpoint. It also returns no in-text refs.
- Use it only for "bibliography-only" mode.
- For a manuscript audit (cited vs listed, page of each callout), use `processFulltextDocument`.

---

## 3. Python client options

| Option | Notes |
|---|---|
| `grobid-client-python` 0.2.2 (PyPI, uploaded 2026-11-06) [VERIFIED-LIVE] | Depends on `requests`, `dateparser`, `beautifulsoup4` and `lxml`. No `requires_python` metadata. Imports fine on Python 3.12, 3.13 and 3.14. Designed for directory batch jobs that write to an output dir. Defaults are **`consolidate_header=True`**, `n=10` workers, and timeout 180 s; `tei_coordinates=True` sends a fixed list (title, persName, affiliation, orgName, formula, figure, ref, biblStruct, head, p, s, note). Includes a TEI-to-JSON converter. |
| **Plain `httpx`** (0.29.0, py ≥3.10, classifiers up to 3.14) [VERIFIED-LIVE PyPI] | **Recommended.** Only about 60 lines of code are needed. We get explicit privacy-safe params, async concurrency we control, 503 backoff, and no `dateparser` dependency. |

Recommended client sketch:

```python
GROBID_SAFE = {"consolidateHeader": "0", "consolidateCitations": "0", "consolidateFunders": "0",
               "includeRawCitations": "1", "segmentSentences": "1"}
COORDS = [("teiCoordinates", t) for t in ("ref", "biblStruct", "s", "head")]

def process_fulltext(client: httpx.Client, pdf: Path) -> str:
    data = list(GROBID_SAFE.items()) + COORDS
    for attempt in range(6):
        with pdf.open("rb") as fh:
            r = client.post("/api/processFulltextDocument", data=data,
                            files={"input": (pdf.name, fh, "application/pdf")}, timeout=300)
        if r.status_code == 503:
            time.sleep(5 * (attempt + 1)); continue
        if r.status_code == 204: return ""          # nothing extracted
        r.raise_for_status(); return r.text
    raise GrobidBusy()
```

**TEI parsing:**
- Use `lxml`, or stdlib `xml.etree` (which worked here), with `ns={"tei": "http://www.tei-c.org/ns/1.0"}`.
- Parse `coords.split(";")` and then `split(",")`, giving `(page:int, x, y, w, h: float)`.
- Map `target="#bN"` to `biblStruct/@xml:id`.

**Docker management from CiteProof:**
- Detect the server via `/api/health`. If it is missing, print the exact `docker run` command.
- Do not auto-pull a 500 MB to 15 GB image without consent.
- Default image: `grobid/grobid:0.9.1-crf`. Allow a `--grobid-url` override.

---

## 4. LaTeX citation extraction

### 4.1 Commands to recognise [VERIFIED-LIVE: grepped installed TeX Live 2026 sources, biblatex 3.22a (2026/09/24) and natbib 8.31b]

- **natbib** (defined in `natbib.sty`): `\cite \citep \citet \Citep \Citet \citealp \Citealp \citealt \Citealt \citeauthor \Citeauthor \citeyear \citeyearpar \citenum \citetext \citepalias \citetalias \citefullauthor`. Each has a starred variant, for example `\citep*`.
- **biblatex** (`biblatex.def`/`.sty`):
  - Single-key commands: `\cite \Cite \parencite \Parencite \footcite \Footcite \footcitetext \textcite \Textcite \smartcite \Smartcite \autocite \Autocite \supercite \citeauthor \Citeauthor \citetitle \Citetitle \citeyear \citedate \citeurl \fullcite \footfullcite \nocite \notecite \pnotecite \fnotecite \volcite \pvolcite \tvolcite \avolcite \citename \citelist \citefield`.
  - **Multicite** variants: `\cites \parencites \textcites \footcites \autocites \smartcites \supercites ...`. These have the syntax `\parencites(pre)(post)[pre][post]{k1}[pre][post]{k2}`.
- **Core LaTeX:** `\cite[p.~3]{a,b}`, `\nocite{*}`, `\bibliography{a,b}`, `\bibliographystyle{}`, `thebibliography` + `\bibitem[label]{key}`.
- **biblatex resources:** `\addbibresource[opts]{file.bib}`, `\bibliography{}` (also accepted), `\printbibliography`.
- **Optional-argument semantics** (natbib and biblatex agree): **one** `[..]` is the *postnote* (`\textcite[12]{b2}` means page 12). **Two** are `[prenote][postnote]` (`\citep[see][p.~3]{..}`).

### 4.2 Library evaluation [VERIFIED-LIVE: tested on a synthetic LaTeX corpus]

| Lib | Version (PyPI) | Py 3.12 / 3.13 / 3.14 | Result |
|---|---|---|---|
| **pylatexenc 3.0b2** (pre-release, 2026-07-28; `pip install --pre`) | 3.0b2 | imports and works on all three | With custom `MacroSpec(name, '*[[{')` it found **all 19** cite, input and bib commands, including `\cite*`, multiline `\cite{\n key_one,\n key_two}`, and `\bibitem[Knuth(1984)]{knuth84}`. It correctly **skipped `%` comments and the `verbatim` environment**. `w.pos_to_lineno_colno(node.pos)` gives a 1-based line and 0-based column. `tolerant_parsing=True` survived an unbalanced `{`. |
| **pylatexenc 2.11** (stable, 2026-07-25) | 2.11 | tested on 3.14: works | Same `LatexWalker`/`MacroSpec`/`pos_to_lineno_colno` API gave identical results. MIT licence. No `requires_python` metadata. |
| **TexSoup 0.3.3** (2026-04-05) | 0.3.3 | works on 3.12 and 3.14 | `find_all([...])` with `.position` (a char offset) worked, and comments and verbatim were skipped. **But it missed `\cite*{star}`.** It found cites inside math and `\newcommand` bodies (`\cite{#1}`), which are false positives. BSD licence. |

Caveats:
- Neither library expands user macros. `\newcommand{\mycite}[1]{\cite{#1}}` followed by `\mycite{custom}` is invisible. To cover this, scan `\newcommand`/`\def` bodies for cite commands and register simple wrappers as aliases. Most papers do not need this.
- Our pylatexenc walk script did not descend into math nodes or macro arguments. Recursive walking must handle `LatexMathNode`, and `nodeargd.argnlist` for cites inside `\footnote{}`, `\caption{}`, and similar.

### 4.3 Compiled artefacts as ground truth [VERIFIED-LIVE: TeX Live 2026, pdfTeX 1.40.29, BibTeX, biber 2.22]

**natbib + BibTeX `.aux`:**

```
\citation{vaswani2017}
\citation{he2016,missingkey}
\bibstyle{plainnat}
\bibdata{refs}
```

**`.bbl` (natbib):** `\begin{thebibliography}{2}`, then `\bibitem[He and Zhang(2016)]{he2016}` and the formatted text with `\newblock`, `\doi{...}`.

**`.blg`:** `Warning--I didn't find a database entry for "missingkey"`.

**biblatex + biber `.aux`:**

```
\abx@aux@cite{0}{vaswani2017}
\abx@aux@segm{0}{0}{vaswani2017}
```

**biblatex `.bcf`** (XML, `bcf:controlfile version="3.11" bltxversion="3.22a"`):

```xml
<bcf:datasource type="file" datatype="bibtex" glob="false">refs.bib</bcf:datasource>
<bcf:citekey order="1" intorder="1">vaswani2017</bcf:citekey>
<bcf:citekey order="2" intorder="2">missingkey</bcf:citekey>
```

**biblatex `.bbl`:** fully structured, so it can be parsed to recover resolved fields:

```
\entry{he2016}{inproceedings}{}{}
  \name{author}{2}{}{ {{...}{ family={He}, given={Kaiming}, ...}} ... }
  \field{title}{Deep Residual Learning}
  \field{year}{2016}
  \field{pages}{770\bibrangedash 778}
  \verb{doi}
  \verb 10.1109/CVPR.2016.90
  \endverb
\endentry
```

**biber warning:** `WARN - I didn't find a database entry for 'missingkey' (section 0)`.

**`.log`** (natbib, then LaTeX/biblatex):

```
Package natbib Warning: Citation `missingkey' on page 1 undefined on input line 5.
LaTeX Warning: Citation 'missingkey' on page 1 undefined on input line 6.
```

- `.log` lines wrap at 79 characters (`max_print_line`), so join continuation lines before regex matching.
- `-recorder` writes a `.fls` file listing every `INPUT` file, which is useful for resolving `\input`/`\include`.

**Never run LaTeX on user input without `-no-shell-escape`.** Compiling should be optional: parse existing `.aux`, `.bbl` and `.bcf` files if present, and compile only if the user requests it.

### 4.4 Recommended approach for line-precise citation locations

1. **Project walker:**
   - Start from the main `.tex` file.
   - Resolve `\input{}`, `\include{}`, `\subfile{}`, and `\import{dir}{file}`/`\subimport` (the last two are not tested), with an implicit `.tex` suffix.
   - Search paths relative to the main file's directory. This is LaTeX's behaviour for `\input` [UNVERIFIED for nested `\import` semantics].
   - Detect cycles and cap recursion depth.
   - Record `(file, line)` for every node, never global offsets.
   - Skip `\includeonly` filtering unless requested.
2. **Parser:**
   - Use **pylatexenc 2.11** (stable) with the API kept 3.x-compatible. Both behaved identically.
   - Register all natbib and biblatex cite macros from 4.1 with argspec `'*[[{'`. Multicite commands (`\cites`, `\parencites`, ...) need a custom arg parser or the regex fallback below.
   - Walk recursively, including math, macro arguments and environments, except `verbatim`, `lstlisting`, `minted` and `comment`.
   - `LatexWalker.pos_to_lineno_colno(pos)` gives the line and column. For multi-line commands, also store the end via `pos + len`.
   - Split each key list on `,` and strip whitespace, compute each key's own offset, and keep the pre- and postnote.
3. **Fallback lexer** (guarantees no silent loss):
   - Use a simple offset-preserving regex scanner: mask `%` comments (respecting `\%`) and verbatim blocks with spaces, then match `\\([A-Za-z]*cite[a-z]*|nocite)\*?` followed by balanced `(..)`, `[..]` and `{..}` groups.
   - Run it alongside the parser and report differences as diagnostics, in case pylatexenc's tolerant mode drops content after a brace error.
4. **Bibliography sources:**
   - `\bibliography{a,b}`: add `.bib` and resolve relative to the main dir; BIBINPUTS/kpsewhich lookup is optional.
   - `\addbibresource{x.bib}`: the full filename is given.
   - Embedded `thebibliography`/`\bibitem`: keys plus raw text. Feed the raw text to GROBID `/api/processCitationList` with `consolidateCitations=0` to get structure.
5. **Cross-check with compiled artefacts when present:**
   - Keys cited come from `.aux` `\citation{}` / `\abx@aux@cite{}` or `.bcf` `bcf:citekey`.
   - Unresolved keys come from `.blg` and `.log`; the latter gives "input line N", but that number is relative to the current file and the file is not named.
   - Rendered entries come from `.bbl`.
   - The source scan remains the authority for file and line. Artefacts confirm completeness, including `\nocite{*}` and macro-generated cites.

---

## 5. Blockers / open items

- **Default consolidation leaks data.** The GROBID server default `consolidateHeader=1` and the official Python client default `consolidate_header=True` would both send PDF metadata to Crossref. This is mitigated by always sending explicit 0s, plus an optional locked-down `grobid.yaml`. This is an implementation requirement, not a blocker.
- **CRF image accuracy.** The CRF image is noticeably weaker: titles were lost in 7 of 40 references, and table citations were not linked. Offer `-full-cpu` (5.8 GB+) or `-full` (14.8 GB) as an "accurate" profile, and always keep the raw reference strings.
- **CORS.** `corsAllowedOrigins: "*"` by default. Always bind to 127.0.0.1.
- **Not verified:**
  - The rootless image tag name.
  - The exact CPU/RAM behaviour of the full image (not pulled).
  - pylatexenc 3.0 final release timing.
  - Whether `processReferences` can return coords. It did not when we tried.
- **Container status:** `citeproof-grobid` (`grobid/grobid:0.9.1-crf`) is **left running** on `127.0.0.1:8070`. Stop it with `docker rm -f citeproof-grobid`.

---

## Corrections

Added in the completeness review of 2026-12-11.

1. **§4.2 / §4.4, "keep the API 3.x-compatible".** pylatexenc 3.x **cannot be installed together with bibtexparser 2.1.0**. bibtexparser's `requires_dist` is `pylatexenc~=2.10`, i.e. `>=2.10,<3` [VERIFIED-LIVE PyPI JSON]. CiteProof must therefore pin **pylatexenc 2.11** (latest stable) and work around 2.11 bugs in its own code:
   - the hard-coded `\end{verbatim}` in `VerbatimArgsParser` (see 11 §0);
   - differences in math rendering (see 09 §4.2).

   Revisit pylatexenc 3 only after bibtexparser relaxes the pin.
2. **§1.1, repository.** `kermitt2/grobid` now redirects (HTTP 301) to **`grobidOrg/grobid`**. The latest release there is 0.9.1, published 2026-08-04T06:56Z [VERIFIED-LIVE GitHub API].
3. **§1.3, re-checked.** The container `citeproof-grobid` (`grobid/grobid:0.9.1-crf`) is still running. `GET /api/version` → `{"version":"0.9.1","revision":"0.9.1"}` [VERIFIED-LIVE].
4. **Relation to 08.** File 08 builds a GROBID-free, rule-based PDF extractor, because GROBID's CRF and DL models are ML (though not LLMs). The two are complementary. GROBID stays the recommended default PDF path, as the project spec says. The 08 extractor serves as the no-Docker fallback and as a cross-check, for example via hyperref `cite.*` destinations. See 00-SUMMARY.md.
