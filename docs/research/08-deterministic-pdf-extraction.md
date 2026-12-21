# 08 — Deterministic, rule-based PDF reference extraction

> **Superseded in part by the design decisions of 2026-12-11** (`docs/SPEC.md`, REQUIREMENTS.md §2, ARCHITECTURE.md ADR-001/002/004). There is no AI/ML at runtime: GROBID, CERMINE, AnyStyle, PyMuPDF/pymupdf4llm, embeddings, NLI and LLMs are excluded, and the "claims" extra (semantic claim verification) is dropped. PDF extraction is the deterministic pdfplumber + pypdfium2 path of note 08 only; hishel, aiolimiter, unidecode and pybtex-as-`.bst`-renderer are not used. Where this note says otherwise, it is kept only as background evidence.

Status: research and prototype notes, written 2026-12-11.
Scope: getting reference lists and in-text citations out of born-digital PDFs **without any AI/ML**. That rules out GROBID, CERMINE, AnyStyle, ParsCit, pymupdf4llm/pymupdf_layout and anything with a learned model, and it means identical inputs must give identical outputs.

Evidence tags: **[VERIFIED-LIVE]** means I ran it on this machine (Python 3.12.15 via uv, Linux). **[VERIFIED-DOCS url]** means it comes from official docs or package metadata. **[UNVERIFIED]** means it is my opinion or not checked.

The full prototype source is in Appendix A and Appendix B, so these notes are self-contained.

---

## 0. TL;DR / recommendation

| Decision | Recommendation |
|---|---|
| Primary extraction library | **pdfplumber 0.11.11 (MIT)**, used only for chars, words and annotations. Never call its `laparams` / pdfminer layout analysis in the pipeline. pdfminer.six (MIT) comes along as its parser. |
| Secondary library | **pypdfium2 5.15.2 (BSD-3/Apache-2.0, PDFium build 159.0.8149)**. It is about 7x faster for raw text and handles named destinations and links well. Use it for fast pre-scan and hyperref named destinations. Do not use it for diacritics (see §2.4). |
| Optional cross-check | **poppler `pdftotext -bbox-layout` 26.01.0**, run as a subprocess. Poppler is GPL-2/3, so keep it an optional external tool and never link it. It composes accents correctly and its reading order beat ours on one hard page (R-CNN p.15). |
| Must avoid | **PyMuPDF** (AGPL-3.0 or commercial). **pymupdf4llm** depends on `pymupdf_layout`, which is an ML layout model. **pdfminer `LAParams` with `boxes_flow != None`**, which I measured as non-deterministic (§2.5). |
| refextract (CERN) | Rule-based and maintained (1.1.7, 2026-10-01), but **GPL-2.0-or-later**. It shells out to pdftotext. It worked on numbered styles and failed badly on author-year (3 garbage refs for BERT; 207 and 406 "refs" for two ICLR papers). Use it as design inspiration only, not as a dependency. |
| Algorithm | char → word (ratio tolerance, accent composition, ligature expansion) → header/footer removal → **band XY-cut + whitespace-gutter column detection + same-gutter band merging** → baseline line building with superscript tagging → reference heading regex (last match wins) plus end detection by heading style → section font filter → split by sequential `[n]`/`n.` markers, otherwise by hanging indent → rule-based de-hyphenation with a pinned word list → FSM author parser → in-text matching (numeric/superscript/author-year) driven by the parsed reference list. |
| Ground truth | Use the **hyperref `cite.*` named destinations and link annotations** that are in most LaTeX PDFs (all 5 arXiv LaTeX PDFs tested except Adam's). They give a free, deterministic oracle for evaluation, and at runtime a high-confidence signal for entry starts and citation→reference links. |

Measured prototype accuracy (§6). "Dev" means the three papers I tuned on. "Held-out" means three more papers. The first-run numbers on held-out papers were worse, and I fixed some issues after seeing them; see §6.3.

| Paper | Style | Refs found / true | In-text citations P / R (instance-level) |
|---|---|---|---|
| 1706.03762 Attention (dev) | 1-col, `[n]` | 40/40 | 1.00 / 1.00 (76 citations) |
| 1512.03385 ResNet (dev) | 2-col CVPR, `[n]` | 50/50 | 1.00 / 1.00 (177) |
| 1810.04805 BERT (dev) | 2-col ACL, author-year | 56/56 | 1.00 / 0.99 (97/98; the one "miss" is a gold artifact, §6.2) |
| 1409.0473 Bahdanau (held-out) | 1-col ICLR, author-year | 29/29 | 1.00 / 0.984 (61/62) |
| 1412.6980 Adam (held-out, no hyperref) | 1-col ICLR, author-year | 23/23 | 34/34 vs hand count, 0 FP |
| 1311.2524 R-CNN (held-out) | 2-col + full-width tables in the refs | **30/43** | 1.00 / 0.65 |
| synthetic `cite` and `cite[superscript]` LaTeX docs | numeric ranges, superscripts, footnote | 6/6 each | 9/9 each, footnote marker correctly rejected |

---

## 1. Library evaluation

### 1.1 Versions, licences, Python 3.12 [VERIFIED-LIVE via `uv pip install` + `importlib.metadata`; licences also cross-checked against PyPI JSON https://pypi.org/pypi/<name>/json]

| Package | Version installed | Licence (metadata) | Py 3.12 | Runtime deps | ML? |
|---|---|---|---|---|---|
| pdfminer.six | 20260107 | MIT | yes (requires ≥3.10) | charset-normalizer, cryptography | none (grep of site-packages for torch/onnxruntime/tensorflow/sklearn/transformers imports: no hits) |
| pdfplumber | 0.11.11 | MIT (classifier) | yes (≥3.8) | pdfminer.six, pillow, pypdfium2 | none (same grep) |
| pypdfium2 | 5.15.2 (PDFium 159.0.8149, `sourcebuild-toolchained`) | BSD-3-Clause, Apache-2.0 (+ bundled dep licences) | yes | none (ships `libpdfium.so`) | PDFium is a classic C++ renderer/text extractor. I found no ML in it [UNVERIFIED for the full C++ tree; the Python layer has no ML imports, VERIFIED-LIVE]. |
| poppler-utils `pdftotext` | 26.01.0 (Ubuntu pkg 26.01.0-2ubuntu0.3) | GPL-2 or GPL-3 (`/usr/share/doc/poppler-utils/copyright`) | n/a (binary) | – | none |
| refextract | 1.1.7 (uploaded 2026-10-01) | **GPL-2.0-or-later** | yes (classifiers list 3.11–3.14; `>=3.11,<3.15`) | inspire-utils, pypdf, lxml, python-magic, … + external `pdftotext` | none: regex + knowledge-base files (`refextract/references/kbs`) |
| PyMuPDF | 2.2 on PyPI | **"Dual Licensed - GNU AFFERO GPL 3.0 or Artifex Commercial License"** | – | – | core is not ML, but see next row |
| pymupdf4llm | 2.2 | (no licence field) | – | `requires_dist = ['pymupdf==2.2', 'pymupdf_layout==2.2']` | **yes**: pymupdf_layout is the ML layout add-on, so forbidden [VERIFIED-DOCS https://pypi.org/pypi/pymupdf4llm/json; the claim that pymupdf_layout is ML-based is from my prior knowledge, UNVERIFIED this session] |

Licence policy for CiteProof [UNVERIFIED legal opinion]: an MIT/BSD/Apache core is fine. Calling GPL `pdftotext` as an optional external executable is the usual way to keep GPL code out of the linked work, but have counsel confirm this before shipping. Do not vendor refextract code (GPL) or PyMuPDF (AGPL).

### 1.2 What each gives us [VERIFIED-LIVE, `code/explore.py`]

| Need | pdfplumber (`page.chars`) | pypdfium2 | pdftotext `-bbox-layout` / `-tsv` |
|---|---|---|---|
| per-char bbox | yes: `x0,x1,top,bottom,doctop,matrix,upright` | yes: `textpage.get_charbox(i)` (PDF coords, y up) | word bbox only |
| font name / size | yes: `fontname` (e.g. `AECCXO+NimbusRomNo9L-Regu`), `size` | via raw `FPDFText_GetFontInfo` / `FPDFText_GetFontSize` | **no** font info |
| page number | `page_number` on every object | page index | `<page>` element |
| word grouping | `extract_words(x_tolerance / x_tolerance_ratio, extra_attrs=[...])` | none (generated spaces in text) | `<flow><block><line><word>` |
| rotated text | `upright` flag (used to drop the arXiv side stamp: 21 non-upright words on BERT p.1) | char angle API | `-nodiag` |
| links / named dests | `page.annots` with `data['Dest']` | `FPDF_GetNamedDest`, `FPDFDest_GetLocationInPage` | no |
| speed (whole 15-16 page paper, all chars) | ~1.9-2.1 s | **~0.27-0.31 s** | ~0.1 s |

Main observations:

1. **pdfplumber's default word tolerance merges words in tight TeX spacing.** On 1706.03762 p.1, `extract_words()` returned `'Providedproperattributionisprovided,Google…'` (119 words). With `x_tolerance=1.5` or `x_tolerance_ratio=0.15` it returned 396 correct words. Use `x_tolerance_ratio` (scales with font size).
2. **Ligatures:** pdfplumber returns the `fi`/`fl` glyph as one char object whose `text` is `'fi'` (38 such chars in 1706.03762). `WordExtractor(expand_ligatures=True)` (the default) also expands U+FB00–FB06. One unmapped glyph appeared as `'(cid:80)'` (CMEX9 math font, p.4). Treat `(cid:N)` as "unknown glyph", never as text. pypdfium2's text had 0 ligature code points.
3. **Separate TeX accents (important for author names):** pdfTeX often draws `ä` as `a` plus a spacing `¨` glyph. Outputs for "Oscar Täckström" (BERT p.11):
   - pdftotext: `Täckström` with **combining** U+0308 (NFC gives ä): correct.
   - pdfplumber `extract_text`: `Ta¨ckstro¨m` (spacing diaeresis after the base).
   - pypdfium2: `Tackstr ¨ om` (accent displaced, extra spaces): worst.
   - The prototype's `compose_accents()` (Appendix A) re-attaches each spacing accent to the letter it horizontally overlaps most and NFC-composes it. Verified on `Jürgen Müller, Ana García, Loïc Barrault` in a synthetic bibtex PDF (dotless ı + ¨ → ï handled).

### 1.3 Determinism (identical output across runs) [VERIFIED-LIVE, `code/determinism.py`]

SHA-256 over (text, font, size, x0, top) of every char/box, three or more fresh processes each:

| Extractor | 1706.03762 | 1810.04805 |
|---|---|---|
| pdfplumber `page.chars` (no laparams) | identical ×3 | identical ×3 |
| pypdfium2 text + charboxes | identical ×3 | identical ×3 |
| pdftotext -bbox-layout | identical ×3 | identical ×3 |
| **pdfminer `extract_pages(laparams=LAParams())`** | identical ×3 | **4 different hashes in 12 runs, even with a fixed `PYTHONHASHSEED`** |
| pdfminer `LAParams(boxes_flow=None)` | – | identical ×6 |
| CiteProof prototype JSON output | – | identical ×5 (BERT), ×3 (ResNet) |

Root cause, found by reading the installed source (`pdfminer/layout.py` lines ~827-901 in 20260107): `group_textboxes` keeps a heap of `(skip_isany, dist, id(obj1), id(obj2), obj1, obj2)`. When two distances tie, the **memory address `id()`** breaks the tie, and addresses change from run to run. Observed effect: three identical-size table-header boxes `'(Acc)'` on BERT p.8 swapped order between runs. Note also that `python -I` ignores `PYTHONHASHSEED`. Hash randomisation was not the cause here (fixed seeds still varied), but the pipeline should not iterate over Python `set`s of objects anyway.

**Rules for CiteProof:**
- never use pdfminer's hierarchical grouping (`boxes_flow` must be `None`, or skip LAParams entirely as pdfplumber does by default, `laparams=None` [VERIFIED-LIVE `pdfplumber/pdf.py` line 44]);
- sort only with total keys made of rounded floats plus a stable index;
- add a CI test that runs each fixture PDF twice in separate processes and diffs the JSON.

Whether upstream has a fix or issue for this is **[UNVERIFIED]**: a web search found nothing specific. Docs for `boxes_flow`: [VERIFIED-DOCS https://pdfminersix.readthedocs.io/en/latest/reference/composable.html].

---

## 2. Algorithms (as implemented in the prototype, with what worked)

### 2.1 Words
`compose_accents(page.chars)` → `WordExtractor(x_tolerance_ratio=0.15, extra_attrs=["size","fontname"], expand_ligatures=True)` → drop `upright == False`. Because extra_attrs splits words at font changes, re-join adjacent pieces when the gap is between -0.5 pt and 0.12 × size. Without this the output contained `Networks , 5(2)`.

### 2.2 Header/footer removal
A line is a header/footer if it is among the 2 top-most or 2 bottom-most lines of its page by geometry (not reading order), or lies in a 7% margin band, **and** it is either a page number (`[0-9ivxlc]{1,5}`, `page n of m`) or its digit-normalised text repeats on ≥ max(3, 40%) of pages. A fixed 7% band alone missed the ICLR running header `Published as a conference paper at ICLR 2015`, which sits at 7.5% of page height. That header was then parsed as 2 bogus references in Adam; this rule fixed it.

### 2.3 Columns and reading order (band XY-cut + gutter + merge)
1. **Gutter detection (whitespace projection):** histogram of x coverage by words narrower than half the page, searched in the 30-70% width window. A run is a gutter candidate if ≤ 2% of words cross it and it is ≥ 6 pt wide. Shrink it to its least-covered sub-run. This matters because ACL hanging-indent entry starts sit at x=307 inside the 297-318 whitespace; without the shrink, BERT's right-column entry starts were classified as "spanning". Then require ≥ 6 distinct rows on each side and vertical overlap. Without that check, a 3-line synthetic page was split into 2 "columns".
2. **Classify words** against the gutter centre line: crossing it → spanning; otherwise left/right by centre.
3. **Bands (horizontal XY-cuts):** split the page where a full-width strip ≥ `band_gap` has no words. Detect the gutter per band. A small band inherits the page gutter if none of its words cross it.
4. **Merge consecutive bands with the same gutter (±4 pt).** This is the standard fix for XY-cut's column interleaving when both columns happen to have whitespace at the same y.
5. Order inside a band: spanning lines cut the band into segments; each segment is output as column 0 then column 1.
6. Sensitivity: `band_gap` ∈ {4, 6, 8, 12} pt gave identical results on all 6 papers (only 12 pt lost one Bahdanau citation) [VERIFIED-LIVE `code/sweep.py`].

Known failure: R-CNN p.15. A full-width table (column-like cells), its caption, a figure and the two-column reference list continuation share one band with a misplaced gutter. `[30] … scene:` and `[31] X. Ren …` were merged into one line and 13 entries were lost. poppler's flow analysis (used by refextract) got this page right: 43/43. Mitigations to build: (a) filter captions (`^(Table|Fig\.?|Figure)\s*\d+[:.]`) and table rows (numeric-token density) before gutter detection; (b) use the hyperref `cite.*` destinations as entry anchors when present (R-CNN has all 43); (c) cross-check against `pdftotext -bbox-layout` blocks when the reference count and the marker sequence disagree.

### 2.4 Lines and superscripts
Cluster normal-size words by baseline (`bottom`, tolerance 2 pt). Words with size ≤ 0.85 × the dominant size are attached to the line whose span contains their baseline. They are tagged as superscripts when the baseline rise is ≥ 1 pt, and written as `^{…}` in the line text so the citation regexes can see them. Line attributes: page, column, x0, top, bottom, dominant (font, size).

### 2.5 Locating the reference section
- Heading regex (multilingual, optional numbering `7`, `VII.`, `A.`): `References`, `Reference(s) cited`, `Bibliography`, `Literature cited`, `Works cited`, `Literatur(verzeichnis)`, `Références (bibliographiques)`, `Bibliographie`, `Referencias`, `Bibliografía`, `Riferimenti bibliografici`, `Referências (bibliográficas)`, `Literatuur`, `Список литературы`, `Литература`, `参考文献`, `참고문헌`, `文献`. The **last** match wins, which skips tables of contents. It matched `References` (ResNet, Attention, BERT, R-CNN) and `REFERENCES` (Adam).
- End of section is the first later line that is (a) the same (font, size) style as the heading, or (b) larger than both the reference text and the heading, or (c) matches `^(Appendix|Appendices|Supplementary|Anhang|Annexe|A Xxx)` in the heading font. Ends found: `A. Object Detection Baselines` (ResNet), `Attention Visualizations` (Attention), `Appendix for "BERT…"` (BERT; the appendix sits in the right column of the last reference page), `APPENDIX` (Adam).
- Then keep only lines whose size is within ±0.3 pt of the modal reference font size. In R-CNN this removed 433 lines of tables at 9.5 pt and 7.5 pt (references are 9.0 pt).

### 2.6 Splitting entries
- **Mode detection:** count markers that continue the sequence 1, 2, 3, … for `^\[(\d{1,4})\]` and `^(\d{1,3})\.\s`. Use numbered mode if there are ≥ 3. A plain count is not enough: BERT continuation lines like `2018. Contextual…` first made `n.` mode fire.
- **Numbered:** start a new entry only when the marker equals the expected next number. This protects against lines that start with `[12]` inside text.
- **Hanging indent (author-year):** per (page, column), the left margin is the min x0 of section lines; a line with x0 ≤ margin + 1.5 pt starts a new entry. 56/56 BERT, 29/29 Bahdanau, 23/23 Adam.
- Backref page lists (R-CNN entries end `… In CVPR, 2013. 6, 7`) must be stripped as a recognised `backref` feature [designed, not yet in the prototype].

### 2.7 Joining lines and de-hyphenation
Join with a space. If a line ends with `letters-` and the next line starts with a lowercase letter:
1. join without the hyphen if the joined word is in the pinned word list or the left part is capitalised (names: `Ko-ray` → Koray);
2. keep the hyphen if the left part is a compound prefix (`self`, `multi`, `co`, …) or if both halves are words and the joined form is not (`attention-based`, `co-adaptation`);
3. otherwise join.

Result on 83 decisions across the 3 dev papers: wrong after the rules were added: `Deeplysupervised` (title-case left part), `tree-bank` (should be `treebank`), `Multigranularity` (should probably be `Multi-granularity`). That is about 3/83 ≈ 3.6%. Before the dictionary rule, `attentionbased` was also wrong. Remaining ambiguity is **inherent**. So every de-hyphenation is recorded as evidence (`("dehyphenate","image")`), and all comparisons with Crossref/DBLP titles must use keys that ignore hyphens and spaces. The word list (`/usr/share/dict/words`, sha256 prefix `9e66281f7e51445e`) must be **vendored and hashed** into the evidence snapshot so output stays deterministic.

### 2.8 In-text citations (page numbers come from the PDF page index; printed page labels should also be read via `/PageLabels`, not yet done)
- **Numeric:** `\[(\d{1,4}(?:\s*[-–—]\s*\d{1,4})?(?:\s*[,;]\s*\d{1,4}(?:\s*[-–—]\s*\d{1,4})?)*)\]`. Ranges are expanded (`[1–4]` → 1,2,3,4) and accepted only if every number is in 1..N. That rejects `[0, 1]` intervals and the like.
- **Superscript:** `^{1–4}` tokens from §2.4, enabled **only if the document has < 3 bracket citations**. Footnote markers are rejected when a footnote line in the lower 40% of the same page starts with that number. Without the gate, Attention got 32 FPs (footnote marks ¹ ⁴ etc. and ResNet table superscripts). Remaining ambiguity: a superscript `1` on a page that also has footnote 1 is reported as ambiguous.
- **Author-year:** driven by the parsed reference list, not by a generic pattern. For each reference with first-author surname Sn, second surname Sn2, n authors, year Y and suffix s:
  - n ≥ 3 → `Sn et al.`
  - n = 2 → `Sn (and|&) [particles] Sn2`
  - n = 1 → `Sn` not followed by `et al`/`and`
  - followed by `,? \(? (other years, )* Y s`, including the shared-year form `2018a,b`.
  
  Requiring "et al." only for 3+ authors removed the one BERT FP: `Clark et al., 2018` was wrongly assigned to the 2-author `Clark and Gardner 2018`.
- **hyperref links:** when present, `page.annots` with `Dest = cite.KEY` give the exact citation location and target reference. CiteProof should use them as a **corroborating signal** and report disagreements; they are author-generated, deterministic data, not inference.

### 2.9 Field parsing: FSM author parser (Appendix B)
Three grammars, picked by testing the first two comma-separated pieces:
- **family-given** (APA/natbib/ICLR/Springer/Harvard): `Surname, G.` or `Surname, Given` pairs consumed by a state loop (PAIR → SEP → PAIR …, with `et al.`/`and others` as terminal). Confidence 0.9 when the second piece is initials-only, 0.75 for full given names.
- **vancouver**: `Smith J, Doe AB` (first piece = surname + 1-3 capitals, no period). Confidence 0.85.
- **given-family** (ACL/NeurIPS/IEEE `A. B. Surname`): block ends at `(YYYY)`, `. YYYY.`, or the first period not after an initial. Family = last token plus lowercase particles (`van den Oord`). Confidence 0.7.

All 16 unit cases parsed correctly [VERIFIED-LIVE], including `Hinton, G.E. and Salakhutdinov, R.R.`, `Forcada, M. L. and Ñeco, R. P. (1997)`, `Tjong Kim Sang, E. F. and De Meulder, F.`, `Vaswani, A., …, et al. (2017)` and `Smith J, Doe AB, Lee C.`. Bugs found on the way and fixed: initials vs given-name ordering (`G.E.` was read as given `G`); `Zeiler, Matthew D. Adadelta…`; and `Samuel R. Bowman,` misread as Vancouver. Swapping the naive "Given Surname" parser for this FSM raised Bahdanau recall from 0.71 to 0.984 and Adam from 0 to 34/34.

Per-style grammars to build next. Same FSM approach, one module per style; each field carries `(value, span, rule_id, confidence)`:

| Style | Order / author sep | Year position | Title | Container | Other cues |
|---|---|---|---|---|---|
| IEEE | `A. B. Surname, …, and C. Surname,` | end, before `.` | `"Title,"` in quotes | italic venue, `vol. 5, no. 2, pp. 1–10` | `[n]` label |
| ACM | `Given Surname, … and Given Surname.` | `YYYY.` after authors | sentence | `In Proc. …` / journal `5, 2 (2019)` | `https://doi.org/…` |
| APA 7 | `Surname, G. G., & Surname, G.` | `(YYYY[a]).` | sentence case | italic journal, `5(2), 1–10` | `https://doi.org/` |
| Springer (LNCS / basic) | `Surname, G., Surname, G.:` | `(YYYY)` at end (LNCS) | after colon | `In: Eds. (eds.) Book. LNCS, vol. 1, pp. 1–10. Springer` | `:` after authors |
| Elsevier (numbered/Harvard) | `G. Surname, G. Surname,` | end / after authors | sentence | `J. Abbr. 5 (2019) 1–10` | `[n]` or author-year |
| Chicago (author-date) | `Surname, Given, and Given Surname.` | `YYYY.` after authors | `"Title."` | `Journal 5 (2): 1–10` | first author inverted only |
| Harvard | `Surname, G. and Surname, G.` | `(YYYY)` | `'Title'` | `Journal, 5(2), pp. 1–10` | `Available at:` |
| Vancouver | `Surname AB, Surname C.` | `YYYY;5(2):1-10.` | sentence | NLM abbreviation | `et al.` after 6 authors |

Field confidence model: combine rule-specific priors (e.g. DOI by regex 0.99, year inside parentheses 0.95, title between delimiters 0.8, fallback "rest of string" 0.4) with fixed, hand-configured penalties (missing expected delimiter −0.2, competing parse within 0.05 → mark as `ambiguous` and emit both). No learned weights. Report the full list of applied rule IDs as the evidence trail.

---

## 3. refextract evaluation [VERIFIED-LIVE, venv `venv-rx`, `code/rx*.py`]

- Installs cleanly on 3.12. It is rule-based: regexes (`references/regexs.py`) and knowledge bases (`references/kbs/`); a grep for ML-library imports found nothing. PDF text comes from `subprocess.Popen([pdftotext, layout_option, "-q", "-enc", "UTF-8", fpath, "-"])` (`documents/pdf.py`), so poppler is required.
- Useful idea worth copying (own implementation, not the GPL code): `references/pdf.py::extract_texkeys_and_urls_from_pdf` reads hyperref named destinations `cite.*` with pypdf, sorts them by page/column/y, and attaches texkeys and URLs to references when the counts match.

| PDF | refextract refs | issue |
|---|---|---|
| 1706.03762 | 40 (all with texkey) | `[40]` raw_ref absorbed the appendix figure text (`…August 2013. 12\fAttention Visualizations Input-Input Layer5 …`) |
| 1512.03385 | 51 | `[50]` duplicated and absorbed appendix "A. Object Detection Baselines…" (two >450-char refs); texkeys dropped because 51 ≠ 50 |
| 1810.04805 | **3** | author-year list not found; returned appendix fragments |
| 1311.2524 | 43 (texkey 43) | correct count; one >450-char entry |
| 1409.0473 | **207** | author-year list fragmented |
| 1412.6980 | **406** | author-year list fragmented |

Field parsing was weak even on the successful numbered papers: Attention had 40 refs, `author` populated on 8, `title` on 0.
Verdict: not suitable as a dependency (GPL, poor on author-year). It is a good regression baseline for numbered styles.

---

## 4. Why hyperref destinations matter (free oracle + runtime signal) [VERIFIED-LIVE `code/dests.py`, `code/annots.py`]

| PDF | named dests | `cite.*` dests | cite link annots |
|---|---|---|---|
| 1512.03385 | 107 | 50 (= true ref count) | 177 |
| 1706.03762 | 99 | 40 (= true) | 76 |
| 1810.04805 | 143 | 56 (= hand count) | 209 raw links |
| 1311.2524 | – | 43 | – |
| 1409.0473 | – | 29 | – |
| 1412.6980 | – | 0 (no hyperref anchors; also a broken xref table, so poppler reported `xref num 342 not found`) | – |

Gotchas found while using links as gold:
- natbib `\citet` and line-broken links produce 2 annotations for one citation. Merge consecutive same-destination annotations on the same line within 40 pt, or when the first ends at the column's right edge and the next starts on the following line.
- The opposite mistake (merging any next-line repeat) wrongly dropped legitimate repeated citations of `[41]` on ResNet p.1, turning 0 FP into 11 "FP".
- The residual BERT "FN" `(1, Radford)` is a gold artifact. I counted by hand: pdftotext shows exactly 3 `Radford et al., 2018` on p.1 and we found 3.

---

## 5. Recommended CiteProof design

```
PdfSource (pdfplumber chars + annots, pypdfium2 named dests/page labels)  -- all deterministic, MIT/BSD/Apache
  ├─ CharNormalizer: accent composition, ligature expansion, (cid:N) → U+FFFD + diagnostic, NFC
  ├─ WordBuilder: x_tolerance_ratio, font-change rejoin
  ├─ PageLayout: header/footer → band XY-cut → gutter → same-gutter merge → line builder (+superscripts)
  ├─ SectionLocator: heading regex table (i18n), end-by-style, font filter, caption/table filter
  ├─ EntrySplitter: [n] | n. | hanging-indent | (anchor mode: hyperref cite.* positions)
  ├─ Joiner: de-hyphenation with pinned word list → decisions logged
  ├─ FieldParser: style detector → per-style FSM grammar → fields with (value, span, rule_id, confidence)
  ├─ CitationFinder: numeric | superscript (gated) | author-year (driven by the parsed reference list) | hyperref links
  └─ Report: every artefact carries page, bbox, rule ids → ESLint-like issues
Optional: PopplerCrossCheck (subprocess pdftotext -bbox-layout) when splitter confidence is low.
```

Determinism checklist:
- pin library versions and the PDFium build;
- record versions, word-list hash and config hash in the report header;
- use no pdfminer LAParams grouping;
- round coordinates (e.g. to 0.01 pt) before every sort and use total sort keys;
- never iterate over `set`/`dict` of objects without sorting;
- keep `PYTHONHASHSEED` irrelevant: no set ordering in output;
- add a two-process golden-output CI test on fixture PDFs.

Self-consistency checks to report as issues:
- numbered labels not equal to 1..N;
- reference count ≠ `cite.*` destination count;
- references never cited;
- citations to numbers > N;
- entries > 450 characters (contamination);
- excluded-line count in the reference section;
- ambiguous de-hyphenations;
- footnote/superscript ambiguity.

---

## 6. Measured results (details)

### 6.1 Method
Reference counts are the hand count from reading the extracted list, confirmed against the hyperref `cite.*` destination count. Entry boundaries:
- numbered: labels must equal 1..N, and entry text is compared (alphanumeric-normalised) with an independent poppler split. Agreement was 50/50 ResNet and 37/40 Attention; I inspected the 3 disagreements by hand (poppler form-feed / justified spacing) and ours was correct;
- BERT: first-author surname sequence compared with a hand-typed list, 56/56.

In-text citations: (page, reference-index) multisets compared with the collapsed hyperref link annotations. Destination → index mapping is by (page, column, −y) order of `cite.*` destinations. Adam has no links, so it was hand-counted from `pdftotext` plus manual reading: 34 citations, including `(Polyak & Juditsky, 1992)`, which pdftotext breaks with a `P` from a ∑ glyph.

### 6.2 Dev papers (final prototype)
```
dl/1512.03385.pdf runtime 1.88s mode numbered-bracket refs 50 gold refs (cite.* dests) 50
 in-text instance-level: {'tp': 177, 'fp': 0, 'fn': 0, 'P': 1.0, 'R': 1.0, 'F1': 1.0}
dl/1706.03762.pdf runtime 2.09s mode numbered-bracket refs 40 gold refs (cite.* dests) 40
 in-text instance-level: {'tp': 76, 'fp': 0, 'fn': 0, 'P': 1.0, 'R': 1.0, 'F1': 1.0}
dl/1810.04805.pdf runtime 2.04s mode hanging-indent refs 56 gold refs (cite.* dests) 56
 in-text instance-level: {'tp': 97, 'fp': 0, 'fn': 1, 'P': 1.0, 'R': 0.99, 'F1': 0.995}   # fn = gold artifact
```

### 6.3 Held-out papers: first run, then after fixes (honest accounting)
| Paper | first run (refs; in-text P/R) | after fixes | fixes applied (general, not paper-specific) |
|---|---|---|---|
| 1409.0473 | 29/29; 1.00 / 0.71 | 29/29; 1.00 / 0.984 | FSM author parser (inverted names) |
| 1412.6980 | 25 (2 bogus header entries); 16 matches | 23/23; 34/34 hand count, 0 FP | geometric header rule, author parser |
| 1311.2524 | 30/43; 1.00 / 0.65 | unchanged | open: table + caption + 2-col refs on one page (§2.3) |

Remaining Bahdanau miss: on p.14 a display equation is placed between `(Cho` and `et al., 2014a)` in reading order. The fix is to skip math-font lines (CMMI/CMSY/CMEX fonts) when joining for citation search.

### 6.4 Synthetic LaTeX fixtures (TeX Live 2026, `pdflatex` + `bibtex`, `unsrt`)
Sources are in `tex/`. `\usepackage{cite}` renders `[1–4]`, `[5]`, `[6]`, `[2, 3]`, plus `[1]` on p.2. `\usepackage[superscript]{cite}` renders `work¹⁻⁴`, `claim.⁵` (the package moves the superscript after punctuation) and footnote `here¹`. Both: 9/9 citations correct, footnote rejected, accents in `Jürgen Müller, Ana García, Loïc Barrault` correct. Generating fixtures from .bib and .tex is the recommended way to build a **regression corpus with exact ground truth** for every style (IEEE, ACM, APA via biblatex-apa, Springer, Elsevier, Chicago, Harvard, Vancouver), since `.bst`/biblatex output is deterministic.

### 6.5 Performance
Full pipeline: 1.3-3.8 s per paper (12-21 pages), dominated by pdfplumber char extraction. If needed, pypdfium2 could supply chars about 7x faster, but it needs its own accent composition and word building [UNVERIFIED speed of that full path].

---

## 7. Reproduce

```bash
S=./pdfx   # any local working directory
uv venv -p 3.12 $S/venv && uv pip install -p $S/venv/bin/python pdfminer.six pdfplumber pypdfium2
mkdir -p $S/dl && cd $S/dl && for id in 1706.03762 1512.03385 1810.04805; do curl -sSL -o $id.pdf https://arxiv.org/pdf/$id; done
cd $S && for f in dl/*.pdf; do venv/bin/python -I code/evalproto.py $f; done
```
Fixture hashes (sha256 prefix): 1512.03385 `b0807ea05a15a6ee`, 1706.03762 `8a1dcf4e5c15028d`, 1810.04805 `50297787a0fffdc3`, 1311.2524 `55f43b77c8631323`, 1409.0473 `ea2054307791085b`, 1412.6980 `e025df1924608fbe`. arXiv can serve a new version under the same id, so pin the hashes (or `vN` URLs) in the test corpus.

Key snippet, the determinism probe that exposed the pdfminer issue:
```python
# PYTHONHASHSEED=0 python -P -s determinism_probe.py  -> different hashes across runs
from pdfminer.high_level import extract_pages
from pdfminer.layout import LTTextContainer, LAParams
import hashlib, sys
h = hashlib.sha256()
for page in extract_pages(sys.argv[1], laparams=LAParams()):   # boxes_flow=0.5 -> id()-tie-broken heap
    for el in page:
        if isinstance(el, LTTextContainer):
            h.update(el.get_text().encode()); h.update(repr(el.bbox).encode())
print(h.hexdigest()[:16])
```

Sources: [pdfminer.six composable API (LAParams)](https://pdfminersix.readthedocs.io/en/latest/reference/composable.html), [pdfminer.six converting PDF to text](https://pdfminersix.readthedocs.io/en/latest/topic/converting_pdf_to_text.html), PyPI JSON for each package (https://pypi.org/pypi/{pdfminer.six,pdfplumber,pypdfium2,PyMuPDF,pymupdf4llm,refextract,pypdf}/json), [refextract](https://github.com/inspirehep/refextract).

---

## Appendix A — prototype `refproto.py` (as run)

```python
"""CiteProof prototype: deterministic, rule-based reference + in-text citation extraction.

Pipeline: pdfplumber chars/words (NO pdfminer layout analysis) -> header/footer removal ->
column detection by whitespace-gutter projection -> line building (superscript aware) ->
reading order (spanning blocks / column segments) -> reference heading + end detection ->
entry splitting (numbered markers or hanging indent) -> de-hyphenation -> in-text citations.
"""
from __future__ import annotations

import json
import re
import statistics
import sys
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field

import pdfplumber

# ----------------------------------------------------------------------------- config
CFG = {
    "x_tolerance_ratio": 0.15,   # word gap = 0.15 * font size (fixes merged words in tight TeX spacing)
    "margin_band": 0.07,         # header/footer zone (fraction of page height)
    "gutter_min_width": 6.0,     # pt; min empty vertical strip to call a column gutter
    "gutter_search": (0.30, 0.70),
    "gutter_max_cover": 0.02,    # fraction of text lines allowed to cross the gutter
    "line_tol": 2.0,             # pt; baseline clustering tolerance
    "sup_size_ratio": 0.85,      # superscript: size <= ratio * line size
    "sup_rise": 1.0,             # pt; baseline raise for superscript
    "hang_tol": 1.5,             # pt; x tolerance for hanging-indent entry starts
    "band_gap": 8.0,             # pt; full-width horizontal whitespace that separates layout bands (XY-cut)
    "min_rows": 6,               # rows needed on each side of a gutter
}
LIGATURES = {"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl",
             "ﬅ": "st", "ﬆ": "st"}
HEADING_RE = re.compile(
    r"^(?:[0-9IVXLC]+\.?\s+|[A-Z]\.?\s+)?(references?(?:\s+cited)?|bibliography|literature\s+cited|works\s+cited|"
    r"literatur(?:verzeichnis)?|r[ée]f[ée]rences(?:\s+bibliographiques)?|bibliographie|referencias|"
    r"bibliograf[íi]a|riferimenti\s+bibliografici|refer[êe]ncias(?:\s+bibliogr[áa]ficas)?|literatuur|"
    r"список\s+литературы|литература|参考文献|참고문헌|文献)\s*:?$",
    re.IGNORECASE,
)
END_RE = re.compile(r"^(?:appendix|appendices|supplementary|anhang|annexe?|[A-Z]\.?\s+[A-Z][a-z])", re.I)
BRACKET_START = re.compile(r"^\[(\d{1,4})\]\s*")
DOT_START = re.compile(r"^(\d{1,3})\.\s+(?=\S)")
NUM_CITE = re.compile(r"\[(\d{1,4}(?:\s*[-–—]\s*\d{1,4})?(?:\s*[,;]\s*\d{1,4}(?:\s*[-–—]\s*\d{1,4})?)*)\]")
YEAR_RE = re.compile(r"\b(1[89]\d{2}|20\d{2})([a-z])?\b")
def _load_words(path="/usr/share/dict/words"):
    # A pinned, versioned word list is part of the "evidence snapshot" (hash it in the report header).
    try:
        return frozenset(w.strip().lower() for w in open(path, encoding="utf-8") if w.strip().isalpha())
    except OSError:
        return frozenset()


WORDS = _load_words()
COMPOUND_PREFIXES = {"self", "non", "multi", "cross", "semi", "co", "pre", "post", "sub", "inter", "intra",
                     "large", "fine", "end", "real", "state", "two", "one", "high", "low", "long", "short"}


@dataclass
class Line:
    page: int          # 1-based physical page
    col: int           # -1 = spanning/full width, 0..k columns
    x0: float
    x1: float
    top: float
    bottom: float
    size: float
    font: str
    text: str
    sups: list = field(default_factory=list)   # superscript strings found in the line

    @property
    def sig(self):  # heading style signature
        return (self.font.split("+")[-1], round(self.size, 1))


SPACING_ACCENTS = {"\u00a8": "\u0308", "\u00b4": "\u0301", "`": "\u0300", "\u02c6": "\u0302", "\u02dc": "\u0303",
                   "\u00b8": "\u0327", "\u02c7": "\u030c", "\u02d8": "\u0306", "\u02da": "\u030a",
                   "\u02d9": "\u0307", "\u02dd": "\u030b", "\u00af": "\u0304"}


def compose_accents(chars):
    """TeX draws accented letters as base glyph + separate spacing accent glyph. Re-attach each accent to
    the letter it horizontally overlaps most (same text line) and NFC-compose: 'Ta¨ckstro¨m' -> 'Täckström'."""
    chars = [dict(c) for c in chars]
    drop = set()
    for i, c in enumerate(chars):
        mark = SPACING_ACCENTS.get(c["text"])
        if not mark:
            continue
        best, best_ov = None, 0.0
        for j in range(max(0, i - 3), min(len(chars), i + 4)):
            b = chars[j]
            if j == i or not b["text"].isalpha() or abs(b["bottom"] - c["bottom"]) > b["size"] * 0.6:
                continue
            ov = min(c["x1"], b["x1"]) - max(c["x0"], b["x0"])
            if ov > best_ov:
                best, best_ov = j, ov
        if best is not None and best_ov >= 0.4 * (c["x1"] - c["x0"]):
            base = chars[best]["text"].replace("\u0131", "i")   # dotless i + accent (Lo\u0131\u0308c -> Loïc)
            chars[best]["text"] = unicodedata.normalize("NFC", base + mark)
            drop.add(i)
    return [c for k, c in enumerate(chars) if k not in drop]


def norm(s: str) -> str:
    for k, v in LIGATURES.items():
        s = s.replace(k, v)
    return unicodedata.normalize("NFC", s)


# ----------------------------------------------------------------------------- layout
def find_gutters(words, width):
    """Whitespace projection: x-ranges in the search window crossed by <= max_cover of words."""
    lo, hi = int(width * CFG["gutter_search"][0]), int(width * CFG["gutter_search"][1])
    body = [w for w in words if (w["x1"] - w["x0"]) < width * 0.5]
    if len(body) < 20:
        return []
    cover = [0] * (int(width) + 2)
    for w in body:
        for x in range(int(w["x0"]), int(w["x1"]) + 1):
            cover[x] += 1
    limit = max(1, int(CFG["gutter_max_cover"] * len(body)))
    runs, start = [], None
    for x in range(lo, hi + 1):
        empty = cover[x] <= limit
        if empty and start is None:
            start = x
        if (not empty or x == hi) and start is not None:
            end = x if not empty else x + 1
            if end - start >= CFG["gutter_min_width"]:
                runs.append((start, end))
            start = None
    # one gutter per page is enough for the prototype: the widest one
    if not runs:
        return []
    best = max(runs, key=lambda r: (r[1] - r[0], -r[0]))
    # shrink to the least-covered sub-run (entry-start words of hanging indents sit inside the run)
    mn = min(cover[best[0]:best[1]])
    subs, st = [], None
    for x in range(best[0], best[1] + 1):
        ok = x < best[1] and cover[x] == mn
        if ok and st is None:
            st = x
        if not ok and st is not None:
            subs.append((st, x)); st = None
    best = max(subs, key=lambda r: (r[1] - r[0], -r[0]))
    # need text on both sides
    gc = (best[0] + best[1]) / 2
    L = [w for w in body if w["x1"] <= gc]
    Rr = [w for w in body if w["x0"] >= gc]
    rows = lambda ws: {round(w["bottom"]) for w in ws}
    if len(rows(L)) < CFG["min_rows"] or len(rows(Rr)) < CFG["min_rows"]:
        return []
    lo_y, hi_y = max(min(w["top"] for w in L), min(w["top"] for w in Rr)), min(max(w["bottom"] for w in L), max(w["bottom"] for w in Rr))
    return [best] if hi_y - lo_y > 3 * CFG["min_rows"] else []  # columns must overlap vertically


def build_lines(words, page_no, col):
    """Cluster words into lines by baseline; attach smaller raised words as superscripts."""
    if not words:
        return []
    sizes = Counter(round(w["size"], 1) for w in words)
    body_size = sizes.most_common(1)[0][0]
    normal = sorted([w for w in words if w["size"] > body_size * CFG["sup_size_ratio"]],
                    key=lambda w: (round(w["bottom"], 1), w["x0"]))
    small = [w for w in words if w["size"] <= body_size * CFG["sup_size_ratio"]]
    groups = []
    for w in normal:
        if groups and abs(w["bottom"] - groups[-1]["base"]) <= CFG["line_tol"]:
            groups[-1]["w"].append(w)
        else:
            groups.append({"base": w["bottom"], "w": [w]})
    for w in small:  # attach to the line whose vertical span contains the small word's baseline
        target = None
        for g in groups:
            top = min(x["top"] for x in g["w"])
            if top - 1 <= w["bottom"] <= g["base"] + 1:
                target = g
                break
        if target is None:  # a line made only of small text (footnote, caption)
            groups.append({"base": w["bottom"], "w": [w]})
            groups.sort(key=lambda g: g["base"])
        else:
            target["w"].append(w)
            if target["base"] - w["bottom"] >= CFG["sup_rise"]:
                w["_sup"] = True
    lines = []
    for g in groups:
        ws = sorted(g["w"], key=lambda w: w["x0"])
        fsz = Counter((w["fontname"], round(w["size"], 1)) for w in ws if not w.get("_sup")) or \
            Counter((w["fontname"], round(w["size"], 1)) for w in ws)
        font, size = fsz.most_common(1)[0][0]
        parts, sups = [], []
        prev = None
        for w in ws:
            t = norm(w["text"])
            if prev is not None and parts and -0.5 < w["x0"] - prev["x1"] < 0.12 * w["size"]:
                parts[-1] += ("^{" + t + "}") if w.get("_sup") else t   # same word, font change
                if w.get("_sup"):
                    sups.append(t)
                prev = w
                continue
            prev = w
            if w.get("_sup"):
                sups.append(t)
                parts.append("^{" + t + "}")
            else:
                parts.append(t)
        lines.append(Line(page_no, col, ws[0]["x0"], max(w["x1"] for w in ws), min(w["top"] for w in ws),
                          g["base"], size, font, " ".join(parts), sups))
    return lines


def _order_band(words, gc, page_no):
    """Order one band: no gutter -> top-to-bottom; gutter -> spanning lines cut the band into segments,
    inside each segment column 0 then column 1."""
    if gc is None:
        return sorted(build_lines(words, page_no, 0), key=lambda l: (l.top, l.x0))
    cols = {0: [], 1: [], -1: []}
    for w in words:
        cols[-1 if (w["x0"] < gc - 1 and w["x1"] > gc + 1) else 0 if (w["x0"] + w["x1"]) / 2 < gc else 1].append(w)
    span = build_lines(cols[-1], page_no, -1)
    col_lines = {c: build_lines(cols[c], page_no, c) for c in (0, 1)}
    ordered, prev = [], -1e9
    for top in sorted({l.top for l in span}) + [1e9]:
        for c in (0, 1):
            ordered += [l for l in sorted(col_lines[c], key=lambda l: (l.top, l.x0)) if prev <= l.top < top]
        ordered += [l for l in span if l.top == top]
        prev = top
    return ordered


def xy_bands(words):
    """Horizontal cuts of a recursive XY-cut: split where no word occupies a full-width strip >= band_gap."""
    ws = sorted(words, key=lambda w: w["top"])
    bands, cur, bottom = [], [], None
    for w in ws:
        if cur and w["top"] - bottom >= CFG["band_gap"]:
            bands.append(cur); cur = []
        cur.append(w)
        bottom = w["bottom"] if bottom is None or not cur[:-1] else max(bottom, w["bottom"])
    if cur:
        bands.append(cur)
    return bands


def page_lines(page, page_no):
    from pdfplumber.utils.text import WordExtractor
    chars = compose_accents(page.chars)
    words = WordExtractor(x_tolerance_ratio=CFG["x_tolerance_ratio"], extra_attrs=["size", "fontname"],
                          expand_ligatures=True).extract_words(chars)
    words = [w for w in words if w["upright"]]          # drops rotated arXiv side stamp
    W = float(page.width)
    page_g = find_gutters(words, W)                       # page-level gutter = prior for small bands
    page_gc = (page_g[0][0] + page_g[0][1]) / 2 if page_g else None
    bands = []
    for b in xy_bands(words):
        g = find_gutters(b, W)
        gc = (g[0][0] + g[0][1]) / 2 if g else None
        if gc is None and page_gc is not None and not any(w["x0"] < page_gc - 1 and w["x1"] > page_gc + 1 for w in b):
            gc = page_gc                                   # small band that does not cross the page gutter
        bands.append([b, gc])
    # merge vertically adjacent bands that share the same gutter (avoids XY-cut column interleaving)
    merged = []
    for b, gc in bands:
        if merged and gc is not None and merged[-1][1] is not None and abs(merged[-1][1] - gc) <= 4:
            merged[-1][0] = merged[-1][0] + b
        else:
            merged.append([b, gc])
    ordered = []
    for b, gc in merged:
        ordered += _order_band(b, gc, page_no)
    return ordered, max(1, sum(1 for _, gc in merged if gc is not None) and 2)


def remove_headers_footers(pages_lines, heights):
    """Header/footer = a line among the 2 top-most / 2 bottom-most lines of its page (geometric, not reading
    order) that is a page number, or whose digit-normalised text repeats on >= max(3, 40%) of pages.
    Lines in the fixed margin band are also tested."""
    key = lambda t: re.sub(r"\d+", "#", t.strip().lower())

    def edge(pl, H):
        by_top = sorted(pl, key=lambda l: l.top)
        ids = {id(l) for l in by_top[:2] + by_top[-2:]}
        ids |= {id(l) for l in pl if l.top < H * CFG["margin_band"] or l.bottom > H * (1 - CFG["margin_band"])}
        return ids

    rep = Counter()
    for pl, H in zip(pages_lines, heights):
        e = edge(pl, H)
        rep.update({key(l.text) for l in pl if id(l) in e})
    need = max(3, int(0.4 * len(pages_lines)))
    out, dropped = [], 0
    for pl, H in zip(pages_lines, heights):
        e = edge(pl, H)
        keep = []
        for l in pl:
            pagenum = re.fullmatch(r"(?:page\s+)?[0-9ivxlc]{1,5}(?:\s+of\s+\d+)?", l.text.strip(), re.I)
            if id(l) in e and (pagenum or rep[key(l.text)] >= need):
                dropped += 1
                continue
            keep.append(l)
        out.append(keep)
    return out, dropped


# ----------------------------------------------------------------------------- references
def join_lines(texts):
    """Join wrapped lines with rule-based de-hyphenation. Returns text and list of decisions."""
    out, decisions = "", []
    for t in texts:
        t = t.strip()
        if not out:
            out = t
            continue
        m = re.search(r"([A-Za-zÀ-ÿ]+)-$", out)
        if m and t[:1].islower():
            left = m.group(1).lower()
            right = re.match(r"[a-zß-ÿ]+", t).group(0) if re.match(r"[a-zß-ÿ]+", t) else ""
            joined_known = (left + right) in WORDS
            parts_known = left in WORDS and right in WORDS
            capitalized = m.group(1)[:1].isupper()
            if not joined_known and not capitalized and (left in COMPOUND_PREFIXES or (WORDS and parts_known)):
                out += t                      # keep hyphen: self-attention
                decisions.append(("keep-hyphen", m.group(1) + "-" + t.split()[0]))
            else:
                out = out[:-1] + t            # drop hyphen: im- age -> image
                decisions.append(("dehyphenate", m.group(1) + t.split()[0]))
        elif out.endswith("-") or out.endswith("/"):
            out += t                          # URL / DOI / Minh- Thang
        else:
            out += " " + t
    return out, decisions


def find_reference_section(lines):
    cands = [i for i, l in enumerate(lines) if HEADING_RE.match(l.text.strip())]
    if not cands:
        return None, None
    start = cands[-1]  # last heading wins (skips table of contents)
    head = lines[start]
    ref_sizes = Counter(round(l.size, 1) for l in lines[start + 1:start + 40])
    ref_size = ref_sizes.most_common(1)[0][0]
    end = len(lines)
    for j in range(start + 1, len(lines)):
        l = lines[j]
        t = l.text.strip()
        same_style = l.sig == head.sig and len(t) < 80 and not BRACKET_START.match(t)
        bigger = l.size > max(ref_size, head.size) + 0.5 and len(t) < 120
        if same_style or bigger or (END_RE.match(t) and l.size >= head.size - 0.1 and len(t) < 80
                                    and l.font == head.font):
            end = j
            break
    return start, end


def split_entries(sec):
    texts = [l.text for l in sec]
    def seq_hits(rx):  # how many markers continue the sequence 1,2,3,...
        k = 1
        for t in texts:
            m = rx.match(t)
            if m and int(m.group(1)) == k:
                k += 1
        return k - 1
    n_br, n_dot = seq_hits(BRACKET_START), seq_hits(DOT_START)
    entries, cur = [], []
    if n_br >= 3 or n_dot >= 3:
        rx = BRACKET_START if n_br >= n_dot else DOT_START
        mode = "numbered-bracket" if rx is BRACKET_START else "numbered-dot"
        expect = None
        for l in sec:
            m = rx.match(l.text)
            if m and (expect is None or int(m.group(1)) == expect):
                if cur:
                    entries.append(cur)
                cur, expect = [l], int(m.group(1)) + 1
            elif cur:
                cur.append(l)
        if cur:
            entries.append(cur)
        return mode, entries
    # hanging indent: per (page, column) left margin
    margin = defaultdict(lambda: 1e9)
    for l in sec:
        margin[(l.page, l.col)] = min(margin[(l.page, l.col)], l.x0)
    for l in sec:
        starts = l.x0 <= margin[(l.page, l.col)] + CFG["hang_tol"]
        if starts and cur:
            entries.append(cur)
            cur = []
        cur.append(l)
    if cur:
        entries.append(cur)
    return "hanging-indent", entries


def parse_entry(text, mode):
    """Tiny rule-based field sniffer (the real grammar lives in per-style parsers)."""
    f = {}
    m = BRACKET_START.match(text) or DOT_START.match(text)
    if m and mode.startswith("numbered"):
        f["label"] = int(m.group(1))
        text = text[m.end():]
    ys = YEAR_RE.findall(text)
    if ys:
        y, suf = ys[0] if mode == "hanging-indent" else ys[-1]
        f["year"], f["year_suffix"] = int(y), suf
    m = re.search(r"arXiv:(\d{4}\.\d{4,5})(v\d+)?", text)
    if m:
        f["arxiv"] = m.group(1)
    m = re.search(r"\b10\.\d{4,9}/[^\s]+", text)
    if m:
        f["doi"] = m.group(0).rstrip(".,")
    from authors import parse_authors
    authors, order, a_end, a_conf = parse_authors(text)
    named = [a for a in authors if "family" in a]
    f["authors_raw"] = [a["family"] for a in named] + (["et al."] if any(a.get("etal") for a in authors) else [])
    f["author_order"], f["author_conf"] = order, a_conf
    if named:
        f["first_author_surname"] = named[0]["family"].split()[-1]
    if len(named) >= 2:
        f["second_author_surname"] = named[1]["family"].split()[-1]
    ys = YEAR_RE.findall(text[a_end:])
    if ys and mode == "hanging-indent":
        f["year"], f["year_suffix"] = int(ys[0][0]), ys[0][1]
    return f


# ----------------------------------------------------------------------------- citations
def expand_numeric(s):
    out = []
    for part in re.split(r"\s*[,;]\s*", s):
        m = re.fullmatch(r"(\d+)\s*[-–—]\s*(\d+)", part)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            out += list(range(a, b + 1)) if 0 < b - a < 50 else [a, b]
        elif part.isdigit():
            out.append(int(part))
    return out


def footnote_marks(lines, heights):
    """Numbers that start footnote text (small, lower part of page) -> {(page, n)}."""
    marks = set()
    for l in lines:
        H = heights[l.page - 1]
        m = re.match(r"^(?:\^\{(\d{1,2})\}|(\d{1,2})(?:\s|$))", l.text)
        if m and l.top > 0.6 * H and (l.size < 9.5 or l.text.startswith("^{")):
            marks.add((l.page, int(m.group(1) or m.group(2))))
    return marks


def numeric_citations(body, n_refs, fn_marks=frozenset()):
    found = []
    n_bracket = sum(len(NUM_CITE.findall(t)) for _, t in body)
    use_sup = n_bracket < 3          # superscript style only when the document does not use [n] markers
    for page, text in body:
        for m in NUM_CITE.finditer(text):
            nums = expand_numeric(m.group(1))
            if nums and all(1 <= n <= n_refs for n in nums):
                found += [(page, n, m.group(0)) for n in nums]
        for m in (re.finditer(r"\^\{([\d,\-–]+)\}", text) if use_sup else ()):  # superscript citations
            nums = expand_numeric(m.group(1))
            if nums and all(1 <= n <= n_refs for n in nums):
                if len(nums) == 1 and (page, nums[0]) in fn_marks:
                    continue          # footnote marker, not a citation (reported as ambiguous in the real tool)
                found += [(page, n, m.group(0)) for n in nums]
    return found


def authoryear_citations(body, refs):
    found = []
    for idx, r in enumerate(refs, 1):
        sn, y = r.get("first_author_surname"), r.get("year")
        if not sn or not y:
            continue
        suf = r.get("year_suffix") or ""
        second = r.get("second_author_surname")
        n_auth = len(r.get("authors_raw") or [])   # 'et al.' in the list counts as 3+
        if n_auth >= 3:      # APA/ACL/Harvard: 3+ authors -> "Sn et al."
            who = rf"{re.escape(sn)}\s+et\s+al\.?"
        elif n_auth == 2:    # "Sn and Sn2" / "Sn & Sn2" (particles like "De" allowed before Sn2)
            who = rf"{re.escape(sn)}\s+(?:and|&)\s+(?:[\w'-]+\s+){{0,3}}{re.escape(second)}"
        else:
            who = rf"{re.escape(sn)}(?!\s+(?:et\s+al|and|&))"
        # parenthetical "Sn et al., 2018a" / narrative "Sn et al. (2018a)" / shared year "2018a,b"
        rx = re.compile(who + rf",?\s*\(?\s*(?:\d{{4}}[a-z]?\s*[,;]\s*)*{y}" +
                        (rf"(?:{suf}|[a-z]?(?:\s*,\s*[a-z])*?\s*,\s*{suf})\b" if suf else r"(?![a-z\d])"))
        for page, text in body:
            for m in rx.finditer(text):
                found.append((page, idx, m.group(0)))
    return found


# ----------------------------------------------------------------------------- driver
def run(path):
    pages_lines, heights, ncols = [], [], []
    with pdfplumber.open(path) as pdf:
        for i, pg in enumerate(pdf.pages, 1):
            ls, nc = page_lines(pg, i)
            pages_lines.append(ls)
            heights.append(float(pg.height))
            ncols.append(nc)
    pages_lines, dropped = remove_headers_footers(pages_lines, heights)
    lines = [l for pl in pages_lines for l in pl]
    s, e = find_reference_section(lines)
    sec_all = lines[s + 1:e]
    # entries share one font size; tables/figure text/captions floated into the section usually do not
    ref_size = Counter(round(l.size, 1) for l in sec_all for _ in l.text).most_common(1)[0][0]
    sec = [l for l in sec_all if abs(l.size - ref_size) <= 0.3]
    excluded = [l.text for l in sec_all if abs(l.size - ref_size) > 0.3]
    mode, ents = split_entries(sec)
    refs = []
    for ent in ents:
        text, dec = join_lines([l.text for l in ent])
        f = parse_entry(text, mode)
        f.update(text=text, page=ent[0].page, dehyphenation=dec)
        refs.append(f)
    # body = everything outside the reference section, joined per page
    body = []
    for pno in range(1, len(pages_lines) + 1):
        pl = [l.text for k, l in enumerate(lines) if l.page == pno and not (s <= k < e)]
        body.append((pno, join_lines(pl)[0]))
    if mode.startswith("numbered"):
        body_lines = [l for k, l in enumerate(lines) if not (s <= k < e)]
        cites = numeric_citations(body, len(refs), footnote_marks(body_lines, heights))
    else:
        cites = authoryear_citations(body, refs)
    return {"file": path, "columns_per_page": ncols, "header_footer_dropped": dropped,
            "heading": lines[s].text, "heading_page": lines[s].page,
            "end_line": lines[e].text if e < len(lines) else None, "mode": mode,
            "ref_font_size": ref_size, "excluded_section_lines": len(excluded),
            "refs": refs, "citations": cites}


if __name__ == "__main__":
    res = run(sys.argv[1])
    print(json.dumps({k: v for k, v in res.items() if k not in ("refs", "citations")}, ensure_ascii=False))
    print("n_refs", len(res["refs"]), "n_cites", len(res["citations"]))
    for r in res["refs"][:2] + res["refs"][-2:]:
        print(json.dumps(r, ensure_ascii=False)[:300])
```

## Appendix B — `authors.py` (FSM author parser, as run)

```python
"""Rule-based author-list parser (finite-state over comma/'and' separated pieces).
Handles: direct 'Given Surname, Given Surname, and Given Surname' (ACL, NeurIPS, IEEE 'A. B. Surname'),
inverted 'Surname, G., Surname, G. and Surname, G.' (APA/natbib/ICLR/Harvard/Springer),
Vancouver 'Surname AB, Surname C'. Returns authors, detected order, end offset, and confidence."""
import re

PART = r"(?:van|von|de|der|den|da|del|della|di|du|dos|la|le|ten|ter|bin|al|el)"
CAP = r"[A-ZÀ-ÞĀ-ž][\w'’\-]*"
SURNAME = rf"(?:(?:{PART}\s+)*{CAP}(?:[\s\-]{CAP}){{0,2}})"
INITIALS = r"(?:[A-ZÀ-Þ]\.?(?:\s?-?\s?[A-ZÀ-Þ]\.?){0,3})"
GIVEN = rf"(?:{INITIALS}(?=[\s,.(]|$)|{CAP}(?:\s+{CAP}){{0,2}}(?:\s+[A-Z]\.?)?)"
SEP = re.compile(r"\s*(?:,\s*(?:and\s+|&\s*)?|\s+(?:and|&)\s+|\s*&\s*)")
INV_PAIR = re.compile(rf"(?P<sur>{SURNAME}),\s+(?P<given>{GIVEN})(?=[\s,.(]|$)")
ETAL = re.compile(r"\s*,?\s*(?:et\s+al\.?|and\s+others)")
VANC = re.compile(rf"(?P<sur>{SURNAME})\s+(?P<ini>[A-Z]{{1,3}})(?=[,.\s])")
YEAR_PAREN = re.compile(r"\(\s*(?:1[89]|20)\d\d[a-z]?\s*\)")


def _inverted(text):
    authors, pos = [], 0
    while True:
        m = INV_PAIR.match(text, pos)
        if not m:
            break
        authors.append({"family": m.group("sur").strip(), "given": m.group("given").strip()})
        pos = m.end()
        e = ETAL.match(text, pos)
        if e:
            authors.append({"etal": True}); pos = e.end(); break
        s = SEP.match(text, pos)
        if not s or not INV_PAIR.match(text, s.end()):
            break
        pos = s.end()
    return authors, pos


def parse_authors(text):
    text = text.strip()
    pieces = [p.strip() for p in re.split(r",|\s+and\s+|\s*&\s*", text[:300])]
    p1 = pieces[0] if pieces else ""
    p2 = pieces[1] if len(pieces) > 1 else ""
    p2_is_initials = bool(re.fullmatch(INITIALS + r"\.?", p2))
    p2_given = re.match(rf"(?:{GIVEN})(?=\.|\s*$|\s*\()", p2 or "")
    p1_single = bool(re.fullmatch(rf"{SURNAME}", p1)) and len(p1.split()) <= 1 + sum(
        1 for t in p1.split() if re.fullmatch(PART, t))
    # 1) inverted: 'Surname, G.'  or  'Surname, Given'
    if p2_is_initials or (p1_single and p2_given and len(pieces) > 1):
        a, end = _inverted(text)
        if a:
            conf = 0.9 if p2_is_initials else 0.75
            return a, "family-given", end, conf
    # 2) Vancouver 'Smith J, Doe AB.'
    if re.fullmatch(rf"{SURNAME}\s+[A-Z]{{1,3}}\.?", p1):
        authors, pos = [], 0
        while True:
            m = VANC.match(text, pos)
            if not m:
                break
            authors.append({"family": m.group("sur"), "given": m.group("ini")}); pos = m.end()
            s = re.match(r",\s*", text[pos:])
            if not s:
                break
            pos += s.end()
        return authors, "vancouver", pos, 0.85
    # 3) direct 'Given Surname, ..., and Given Surname' ; block ends at '(YYYY)', '. YYYY' or first
    #    period not following an initial
    m = YEAR_PAREN.search(text) or re.search(r"\.\s+(?=(?:1[89]|20)\d\d[a-z]?\.)", text) or \
        re.search(r"(?<!\b[A-Z])(?<=\w)\.\s(?![A-Z]\.)", text)
    block = text[:m.start()] if m else text
    out = []
    for a in re.split(r",\s*(?:and\s+)?|\s+and\s+|\s*&\s*", block):
        a = a.strip()
        if not a:
            continue
        if re.fullmatch(r"et\s+al\.?|others", a):
            out.append({"etal": True}); continue
        toks = a.split()
        # family = last token plus preceding lowercase particles ('Aaron van den Oord')
        k = len(toks) - 1
        while k > 0 and re.fullmatch(PART, toks[k - 1], re.I) and k - 1 > 0:
            k -= 1
        out.append({"family": " ".join(toks[k:]).rstrip("."), "given": " ".join(toks[:k])})
    return out, "given-family", (m.start() if m else len(text)), 0.7
```

## Appendix C — `evalproto.py` (hyperref-link gold evaluation, as run)

```python
import sys, ctypes, re, collections, json, time
import os; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import refproto as R
import pdfplumber, pypdfium2 as pdfium, pypdfium2.raw as PR

def cite_dests(p):
    doc = pdfium.PdfDocument(p); out = []
    W = doc[0].get_size()[0]
    for i in range(PR.FPDF_CountNamedDests(doc.raw)):
        ln = ctypes.c_long(0); PR.FPDF_GetNamedDest(doc.raw, i, None, ctypes.byref(ln))
        buf = ctypes.create_string_buffer(ln.value); d = PR.FPDF_GetNamedDest(doc.raw, i, buf, ctypes.byref(ln))
        name = buf.raw[:ln.value].decode('utf-16-le').rstrip('\x00')
        if not name.startswith('cite.'): continue
        a, b, c = ctypes.c_int(), ctypes.c_int(), ctypes.c_int(); x, y, z = ctypes.c_float(), ctypes.c_float(), ctypes.c_float()
        PR.FPDFDest_GetLocationInPage(d, a, b, c, x, y, z)
        pg = PR.FPDFDest_GetDestPageIndex(doc.raw, d) + 1
        out.append((pg, 0 if x.value < W / 2 else 1, -y.value, name))
    out.sort()
    return {name: k + 1 for k, (_, _, _, name) in enumerate(out)}

def link_cites(p, dest_index):
    inst = []
    with pdfplumber.open(p) as pdf:
        for pg in pdf.pages:
            prev = None
            W = float(pg.width); xs = [c['x1'] for c in pg.chars]
            right = {0: max([x for x in xs if x < W / 2] or [W]), 1: max(xs or [W])}
            for a in pg.annots:  # PDF order: a link broken over two lines = consecutive annots
                d = a.get('data', {}); dest = d.get('Dest') or (d.get('A') or {}).get('D')
                if dest is None: continue
                dest = dest.decode() if isinstance(dest, bytes) else str(dest)
                if dest not in dest_index: continue
                # natbib \citet makes two links (name, year) for one citation: collapse neighbours
                if prev and prev[0] == dest and ((abs(prev[1] - a['top']) < 3 and a['x0'] - prev[2] < 40) or
                        (0 < a['top'] - prev[1] < 16 and prev[2] > right[0 if prev[2] < W / 2 else 1] - 12)):
                    prev = (dest, a['top'], a['x1']); continue
                prev = (dest, a['top'], a['x1'])
                inst.append((pg.page_number, dest_index[dest]))
    return inst

def prf(found, gold):
    tp = sum((found & gold).values()); fp = sum((found - gold).values()); fn = sum((gold - found).values())
    p = tp / (tp + fp) if tp + fp else 0; r = tp / (tp + fn) if tp + fn else 0
    return dict(tp=tp, fp=fp, fn=fn, P=round(p, 3), R=round(r, 3), F1=round(2*p*r/(p+r), 3) if p+r else 0)

p = sys.argv[1]
t = time.time(); res = R.run(p); dt = time.time() - t
di = cite_dests(p)
gold_inst = collections.Counter(link_cites(p, di))
found_inst = collections.Counter((pg, n) for pg, n, _ in res['citations'])
print(p, f"runtime {dt:.2f}s", "mode", res['mode'], "refs", len(res['refs']), "gold refs (cite.* dests)", len(di))
print(" refs with year:", sum('year' in r for r in res['refs']), " long(>450ch):", sum(len(r['text'])>450 for r in res['refs']))
print(" in-text instance-level:", prf(found_inst, gold_inst))
print(" in-text (page,ref) set-level:", prf(collections.Counter(set(found_inst)), collections.Counter(set(gold_inst))))
print(" refs never cited (ours):", sorted(set(range(1, len(res['refs'])+1)) - {n for _, n in found_inst}))
print(" refs never cited (links):", sorted(set(range(1, len(di)+1)) - {n for _, n in gold_inst}))
fp = found_inst - gold_inst; fn = gold_inst - found_inst
print(" FP sample", sorted(fp.items())[:12]); print(" FN sample", sorted(fn.items())[:12])
json.dump({k: v for k, v in res.items()}, open(re.sub(r'^.*/', 'out_', p).replace('.pdf', '.json'), 'w'), ensure_ascii=False, indent=1)
```

---

## Corrections

Added in the completeness review of 2026-12-11.

1. **Scope vs project spec.** This note excludes GROBID because it uses learned models (CRF/DL). The CiteProof requirement is "no **LLM**", not "no ML", and the spec names GROBID for PDFs. Consolidated decision (00-SUMMARY.md):
   - **GROBID 0.9.1 (CRF image) is the default PDF path.** File 05 reports that 0.9.1's pdfalto 0.6.2 makes its output deterministic, per the GROBID release notes.
   - **The pdfplumber/pypdfium2 rule-based extractor from this note is the no-Docker fallback** and an independent cross-check.
   - **Hyperref `cite.*` destinations** act as a high-confidence signal in both paths.

   When the two paths disagree, report a low-confidence diagnostic. Do not pick one silently.
2. **Licence note.** pdfplumber (MIT) and pypdfium2 (BSD-3/Apache-2.0) are fine as core dependencies. Keep poppler `pdftotext` (GPL) optional and call it as a subprocess, as recommended here.
