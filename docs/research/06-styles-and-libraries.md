# 06 — Bibliography parsing/formatting libraries, citation styles, toolchain

Researched 2026-12-11 for CiteProof. Tags:
- **[VERIFIED-LIVE]**: I saw it happen in a real request, install or run on this machine today.
- **[VERIFIED-DOCS url]**: from current official docs or a repository file.
- **[UNVERIFIED]**: not confirmed.

The tests used small local scripts (not part of the project) for bibtexparser, pybtex,
citeproc-py, and LaTeX decoding and ASCII folding, plus `.bst` runs and a uv lock test.

---

## 0. TL;DR

| Need | Recommendation | Why |
|---|---|---|
| Read/write BibTeX with full fidelity | **bibtexparser 2.1.0** (stable since 2026-09-08) | Keeps keys, `@string`, `@preamble`, comments, field order, custom fields and inner `{Braces}`. Broken entries come back as `ParsingFailedBlock` instead of raising. |
| BibTeX semantics: macro concatenation, crossref lookup, name splitting, `.bst` execution in pure Python | **pybtex 0.26.1**, used as a helper | Expands `#` concatenation. Its pure-Python BibTeX interpreter gave **byte-identical** `.bbl` output to TeX Live `bibtex` for IEEEtran and splncs04. Its writer is lossy and its parser strict, so do not use it as the round-trip store. |
| Format to CSL styles (APA, IEEE, …) | **citeproc-py 0.13.1** | Works on 3.12, 3.13 and 3.14. All 15 tested styles render. Has known CSL gaps (§2.2), so treat the output as "good, not publisher-exact". |
| Publisher-exact LaTeX output | Official `.bst` files through TeX Live `bibtex` when available, otherwise pybtex's BibTeX engine | TeX Live 2026 is installed here and has all four target `.bst` files. |
| Python target | **3.12 floor (`requires-python >=3.12`), develop and run CI on 3.12, 3.13 and 3.14** | Everything installs and passes the tests on all three. Several dependencies need ≥3.11. |
| ASCII folding | **anyascii** (ISC), not `unidecode` | `unidecode` is GPL-2.0+. That is a licence trap for a permissive open-source tool. |

Blockers: none. Caveats:
1. citeproc-py does not support `punctuation-in-quote`, `initialize="false"`, or citation-number collapsing (§2.2).
2. `vancouver.csl` and `chicago-note-bibliography.csl` no longer exist under those names (§3).
3. bibtexparser's `LatexDecodingMiddleware` cuts DOIs and URLs at `%` (§1.1.6).

---

## 1. BibTeX parsing

### 1.1 bibtexparser v2

**Release status [VERIFIED-LIVE PyPI JSON `https://pypi.org/pypi/bibtexparser/json`]**
- Latest is `2.1.0`, uploaded 2026-10-02, `requires_python >=3.10`, MIT licence.
- Release history:
  - 2.0.0b8: 2024-12-04
  - 2.0.0b9: 2026-01-29
  - 2.0.0b10: 2026-09-04
  - **2.0.0 (stable): 2026-09-08**
  - 2.0.1: 2026-09-10
  - 2.1.0: 2026-10-02
- The v1 line is still maintained (1.4.4, 2026-01-29).
- **No pre-release flag is needed any more.** Pin `bibtexparser>=2.1,<3`.

GitHub release notes [VERIFIED-LIVE GitHub API `repos/sciunto-org/python-bibtexparser/releases`]:
- v2.0.0 is "a full re-write … identical to v2.0.0b10".
- v2.1.0 adds `dict(entry)` support (`Entry.keys()`, `__iter__`) and gives a v1-style dict with the keys `ENTRYTYPE` and `ID`.
- v2.0.0b10:
  - fixes the "Unknown block type" warning for failed blocks
  - adds `DuplicateFieldKeyBlock.entry`
  - adds `SortBlocksMiddleware`
  - honours enclosing (`{}` vs `""`) when writing
  - makes writing a failed block without raw text raise a clear error
- v2.0.0b9 has a breaking change: it renames `write_file` parameters.
- Only dependency: `pylatexenc`.
- Docs: https://bibtexparser.readthedocs.io/en/main/ (HTTP 200).

#### 1.1.1 API surface (introspected on 2.1.0) [VERIFIED-LIVE]

```python
import bibtexparser
from bibtexparser import middlewares as m
# top-level: BibtexFormat, Library, parse_file, parse_string, write_file, write_string, model, middlewares, writer, splitter
bibtexparser.parse_string(bibtex_str, parse_stack=None, append_middleware=None, library=None) -> Library
bibtexparser.write_string(library, unparse_stack=None, prepend_middleware=None, bibtex_format=None, **kwargs) -> str
# Library attrs: add, remove, replace, blocks, entries, entries_dict, strings, strings_dict, preambles, comments, failed_blocks
# model: Block, Entry, Field, String, Preamble, ExplicitComment, ImplicitComment,
#        ParsingFailedBlock, DuplicateBlockKeyBlock, DuplicateFieldKeyBlock, MiddlewareErrorBlock
# Entry: .key, .entry_type, .fields (list[Field] in source order), .fields_dict, e["title"], e["x"]=..., set_field(Field),
#        .start_line, .raw (original text), dict(e) -> {'ENTRYTYPE','ID',...}
# middlewares: ResolveStringReferencesMiddleware, RemoveEnclosingMiddleware, AddEnclosingMiddleware,
#   LatexDecodingMiddleware(keep_braced_groups=None, keep_math_mode=None, decoder=None), LatexEncodingMiddleware,
#   SeparateCoAuthors, SplitNameParts (-> NameParts(first, von, last, jr)), MergeNameParts, MergeCoAuthors,
#   MonthIntMiddleware, MonthAbbreviationMiddleware, MonthLongStringMiddleware, NormalizeFieldKeys,
#   SortBlocksByTypeAndKeyMiddleware, SortBlocksMiddleware, SortFieldsAlphabeticallyMiddleware,
#   SortFieldsCustomMiddleware(order: tuple[str,...], case_sensitive=False)
# default_parse_stack()   == [ResolveStringReferencesMiddleware, RemoveEnclosingMiddleware]
# default_unparse_stack() == [AddEnclosingMiddleware]
# BibtexFormat attrs: indent, value_column ("auto" or int), trailing_comma, block_separator, parsing_failed_comment
```

#### 1.1.2 Observed behaviour on a messy sample [VERIFIED-LIVE]

Input:

```
% leading comment
@string{ieee = "IEEE Transactions"}
@preamble{"\newcommand{\noop}[1]{}"}
@comment{jabref-meta: x}
@article{Smith2020, title = {The {DNA} of {Deep Learning}}, author = {Smith, John and M{\"u}ller, Hans and others},
  journal = ieee # " on Things", year = 2020, customfield = {keep me}, crossref = {parent},}
@inproceedings{parent, booktitle={Proc. Parent}, year={2019}}
@article{broken, title = {missing brace, year=2020
@misc{dup, title={A}}
@misc{dup, title={B}}
```

Result with the default stack:

```
entries   [('Smith2020','article'), ('parent','inproceedings'), ('dup','misc')]
strings   [('ieee','IEEE Transactions')]
preambles ['"\\newcommand{\\noop}[1]{}"']
comments  ["ImplicitComment:'% leading comment'", "ExplicitComment:'jabref-meta: x'"]
failed    [('ParsingFailedBlock','BlockAbortedException','@article{broken, title = {missing brace,'),
           ('DuplicateBlockKeyBlock', ..., '@misc{dup, title={B}}')]
fields    [('title','The {DNA} of {Deep Learning}'), ('author','Smith, John and M{\\"u}ller, Hans and others'),
           ('journal','ieee # " on Things"'), ('year','2020'), ('customfield','keep me'), ('crossref','parent')]
start_line 4
```

Takeaways:
- **Recovery:**
  - The broken entry is cut off at the next `@`. bibtexparser logs `Parsing of @article block (line 13) aborted on line 14 … Unexpected block start`.
  - The following `@misc` still parses.
  - The duplicate key becomes a `DuplicateBlockKeyBlock`.
  - This is ideal for a linter: report `failed_blocks` with `start_line`.
- Inner capitalization braces `{DNA}` are kept. Only the outer delimiter is removed by `RemoveEnclosingMiddleware`.
- Custom fields and field order are kept. Mutating an entry appends new fields at the end (`e['year']='2021'` updates in place; `set_field(Field('doi',…))` appends).
- **Limitation:** `ResolveStringReferencesMiddleware` resolves a bare macro (`journal = j` → `Journal`) but **not** `#` concatenation. `j # " of Y"` stays as the literal string `j # " of Y"`. To expand these, use pybtex or write a small concatenation resolver.
- `crossref`, `xdata` and `@set` are parsed as plain fields or entries (`@xdata{pubdata,…}` becomes an entry of type `xdata`). **No inheritance resolution exists.** CiteProof must implement crossref and xdata merging itself (the rules are simple: the child's fields win; for BibTeX crossref, `booktitle` is filled from the parent's `title`).

#### 1.1.3 Writing [VERIFIED-LIVE]

- Default `write_string` keeps comments, `@string`, `@preamble` and field order.
- It writes `parsing failed` blocks verbatim behind `% WARNING Parsing failed for the following 1 lines.`
- It changes `"…"` to `{…}` and bare numbers `2020` to `{2020}`.

For near-byte-faithful round-trip (only whitespace and indentation normalised), parse and write with empty stacks:

```python
lib = bibtexparser.parse_string(src, parse_stack=[])         # keep raw "..." / {...} / numbers
out = bibtexparser.write_string(lib, unparse_stack=[])       # @string{ieee = "IEEE Transactions"}, year = 2020
```

Custom formatting example (output verified):

```python
fmt = bibtexparser.BibtexFormat(); fmt.indent = "  "; fmt.value_column = "auto"; fmt.trailing_comma = True; fmt.block_separator = "\n"
bibtexparser.write_string(lib, bibtex_format=fmt, prepend_middleware=[m.SortFieldsCustomMiddleware(order=("author","title"))])
# @book{b1,
#   author    = {A, B},
#   title     = {Book},
#   ...
```

#### 1.1.4 Names [VERIFIED-LIVE]

`append_middleware=[m.SeparateCoAuthors(), m.SplitNameParts()]` produces:

```
[NameParts(first=['John'], von=[], last=['Smith'], jr=[]), NameParts(first=['Hans'], von=[], last=['M{\\"u}ller'], jr=[]), NameParts(first=[], von=[], last=['others'], jr=[])]
```

- `others` comes through as a pseudo-author. Treat it as "et al." and do not query APIs with it.

#### 1.1.5 Python versions [VERIFIED-LIVE]

- Identical behaviour on 3.12.15 and 3.14.4. The only difference is a typing repr.
- Also imports on 3.13.17.

#### 1.1.6 **Gotcha: LatexDecodingMiddleware corrupts DOIs and URLs** [VERIFIED-LIVE]

```
url  = {https://x.org/a_b%20c}  -> 'https://x.org/a_b'
doi  = {10.1000/a%b_c}          -> '10.1000/a'
title= {The {DNA} of {B}ayesian M{\"u}ller}
   keep_braced_groups=None -> 'The DNA of Bayesian Müller'   (protection info lost)
   keep_braced_groups=True -> 'The {DNA} of Bayesian Müller' (single-letter {B} braces still dropped)
```

Recommendations:
- **Never** run LaTeX decoding over `url`, `doi`, `eprint`, `file` or `howpublished` (when it holds a `\url`).
- Never write decoded text back to the `.bib`.
- Keep the raw value as the source of truth.
- Compute a separate normalised view (pylatexenc → Unicode → casefold/anyascii) for matching only.

### 1.2 pybtex 0.26.1

**Release status [VERIFIED-LIVE PyPI]**
- 0.26.1, uploaded 2026-04-03, `>=3.8`, MIT.
- Repository moved to **Codeberg**: https://codeberg.org/pybtex/pybtex. Docs: https://docs.pybtex.org/.
- Dependencies: `latexcodec`, `pyyaml`.

What it does [VERIFIED-LIVE]:
- **Expands `@string` macros including `#` concatenation**: `journal = ieee # " on Things"` → `'IEEE Transactions on Things'`.
- Has crossref lookup: `entry._find_field("booktitle", bib_data)` returned `'Proc. Parent'`.
  - Caveat: in one run the built-in Python `plain` style raised `FieldIsMissing: missing booktitle in child` for a crossref'd `@inproceedings`. Do not rely on pybtex's Python styles for crossref.
- Name parsing: `von Neumann, John` → first `['John']`, prelast `['von']`, last `['Neumann']`.
- **Pure-Python BibTeX `.bst` interpreter**: running the CLI `pybtex foo.aux` with `\bibstyle{splncs04}` or `\bibstyle{IEEEtran}` gave a `.bbl` **identical** to TeX Live `bibtex` output (diff empty).
  - It still needs the `.bst` file on disk (it found them through kpathsea/TEXMF here). [VERIFIED-LIVE]

Limits [VERIFIED-LIVE]:
- `to_string("bibtex")` **drops comments and `@string` definitions** (macros are expanded in place). It converts all delimiters to `"…"`. It keeps `@preamble`.
- Strict by default:
  - a duplicate key raises `BibliographyDataError: repeated bibliography entry`
  - an unclosed brace raises `TokenRequired … '}' expected`
  - `pybtex.errors.set_strict_mode(False)` exists [VERIFIED-DOCS https://docs.pybtex.org/] but was not tested.

Role in CiteProof: a semantic helper for macro expansion and `.bst` formatting without TeX. Not the canonical store.

### 1.3 biblib

[VERIFIED-LIVE PyPI/GitHub API] There are two different projects named biblib:
- PyPI `biblib` 0.1.3: last upload 2018-03-22, homepage wgserve.de. It is unrelated and abandoned.
- `aclements/biblib`: GitHub only, MIT, last push 2024-03-05, 125 stars. It is a strict BibTeX-semantics parser with crossref and name handling, but it is not on PyPI and is unmaintained.

Verdict: **do not use.** Use bibtexparser v2 for storage plus pybtex for semantics.

---

## 2. Formatting

### 2.1 citeproc-py 0.13.1

**Status**
- [VERIFIED-LIVE PyPI/GitHub]
  - 0.13.1 released 2026-12-10 (yesterday). 0.13.0 on 2026-12-05. 0.12.3 on 2026-11-12. 0.12.2 on 2026-11-11 added Python 3.15 and dropped 3.10.
  - `requires_python >=3.11`. Classifiers list 3.11–3.15.
  - Development Status: 3 - Alpha.
  - Licence: BSD-2-Clause-Views.
  - Depends only on `lxml`.
  - Actively maintained in late 2026: disambiguation and year-suffix fixes, page-range-format fixes.
- [VERIFIED-DOCS https://github.com/citeproc-py/citeproc-py README]
  - "aims to implement the CSL 1.0.2 specification"
  - "passes about 60% of the tests in the citeproc-test suite"
  - Listed missing features: disambiguation/year-suffix (now partly fixed, see below), et-al-subsequent-*, **collapsing**, **punctuation-in-quote**, **display**, plus citeproc-js extensions (raw dates, static-ordering, literal names).
  - Output formats: plain, HTML, reStructuredText.
- **Bundled data [VERIFIED-LIVE]**:
  - `citeproc/data/locales/` holds 65 files, including `locales-en-US.xml` and `locales.json`.
  - `citeproc/data/styles/` holds only `harvard-cite-them-right.csl`.
  - The CSL RNG schema is bundled, so validation works offline.
  - **You do not need to download locales separately.** Vendor the styles yourself.

**Working usage (tested) [VERIFIED-LIVE]**:

```python
from citeproc import CitationStylesStyle, CitationStylesBibliography, Citation, CitationItem, Locator, formatter
from citeproc.source.json import CiteProcJSON          # CSL-JSON input (hyphenated keys: "container-title", "issued": {"date-parts": [[2020,3]]})
from citeproc.source.bibtex import BibTeX              # direct BibTeX input also works
style = CitationStylesStyle("styles/ieee.csl", validate=False)   # validate=True uses bundled RNG
bib = CitationStylesBibliography(style, CiteProcJSON(items), formatter.plain)  # or formatter.html
c = Citation([CitationItem("smith2020"), CitationItem("doe2019", locator=Locator("page", "12"))])
bib.register(c)
text = str(bib.cite(c, lambda item: warn(item.key)))  # cite() may return a list-like; always str()
bib.sort()
entries = [str(e) for e in bib.bibliography()]
```

Gotcha: passing `locator="12"` as a plain string crashes with `AttributeError: 'str' object has no attribute 'label'`. Use `Locator(label, value)`.

#### 2.2 Render test results (plain text). Identical on Python 3.12 and 3.14 [VERIFIED-LIVE]

Input: an article (3 authors, DOI, `container-title-short`), a conference paper, and a book.

```
ieee   [1]J. Smith, H. Müller, and A. Lee, “The DNA of deep learning: A survey”, IEEE Trans. Pattern Anal. Mach. Intell., vol. 42, no. 3, pp. 1001–1015, Mar. 2020, doi: 10.1109/TPAMI.2020.1234567.
       [2]J. Doe, “Fast transformers for citation verification”, in Proceedings of the 42nd ACM SIGIR Conference, New York, NY, USA: ACM, Jul. 2019, pp. 55–64. doi: ...
apa    Smith, J., Müller, H., & Lee, A. (2020). The DNA of deep learning: A survey. IEEE Transactions on Pattern Analysis and Machine Intelligence, 42(3), 1001–1015. https://doi.org/10.1109/TPAMI.2020.1234567
       cite: (Smith et al., 2020)
acm    [3]John Smith, Hans Müller, and Ann Lee. 2020. The DNA of deep learning: A survey. IEEE Trans. Pattern Anal. Mach. Intell. 42, 3 (March 2020), 1001–1015. https://doi.org/...
springer-lncs  1.Smith, J., Müller, H., Lee, A.: The DNA of deep learning: A survey. IEEE Trans. Pattern Anal. Mach. Intell. 42, 1001–1015 (2020). https://doi.org/...
springer-basic-brackets  1. Smith J, Müller H, Lee A (2020) The DNA of deep learning: A survey. IEEE Trans Pattern Anal Mach Intell 42:1001–1015. https://doi.org/...
elsevier-with-titles [1]J. Smith, H. Müller, A. Lee, The DNA of deep learning: A survey, IEEE Trans. Pattern Anal. Mach. Intell. 42 (2020) 1001–1015. https://doi.org/...
elsevier-harvard  Smith, J., Müller, H., Lee, A., 2020. The DNA of deep learning: A survey. IEEE Trans. Pattern Anal. Mach. Intell. 42, 1001–1015. https://doi.org/...
elsevier-vancouver [1]Smith J, Müller H, Lee A. The DNA of deep learning: A survey. IEEE Trans Pattern Anal Mach Intell 2020;42:1001–15. https://doi.org/...
harvard-cite-them-right  Smith, J., Müller, H. and Lee, A. (2020) “The DNA of deep learning: A survey”, IEEE Transactions on ..., 42(3), pp. 1001–1015. Available at: https://doi.org/...
nlm-citation-sequence  1.Smith J, Müller H, Lee A. The DNA of deep learning: A survey. IEEE Trans Pattern Anal Mach Intell. 2020Mar;42(3):1001–15. doi:10.1109/...
chicago-author-date  Smith, J., H. Müller, and A. Lee. 2020. “The DNA of Deep Learning: A Survey”. IEEE Transactions ... 42 (3): 1001–15. https://doi.org/...
chicago-notes-bibliography / chicago-shortened-notes-bibliography / modern-language-association / nature: all render
```

What works [VERIFIED-LIVE]:
- `container-title-short` is used.
- Title case for Chicago.
- DOI prefixes and page-range formats work: `1001–15` (chicago), `1001–1015`.
- et-al for IEEE with 9 authors: `X. Auth1 et al.`
- APA lists all 9 authors and cites `(Auth1 et al., 2021)`.
- **Year-suffix disambiguation works**: `(Smith, 2020a)`, `(Smith, 2020b)`, and `(Smith, 2020a; Smith, 2020b, p. 12)`.
- Note-class styles render.
- BibTeX source handles `{World Health Organization}` as a literal name, `{DNA}` case protection and `M{\"u}ller`.
- The HTML formatter emits `<i>…</i>` and `&amp;`.

**CSL features that fail or deviate [VERIFIED-LIVE]**:
1. **`punctuation-in-quote` is ignored.** The code at `model.py:395` is commented out. en-US output is `“…survey”,` but IEEE, Chicago and Harvard-CTR in US English require `“…survey,”`.
2. **`initialize="false"` is ignored.** chicago-author-date.csl uses it 87 times and MLA 15 times. Chicago and MLA therefore print `Smith, J.` instead of `Smith, John`.
3. **Citation collapsing is unsupported.** elsevier-with-titles (`collapse="citation-number"`) gives `[1,2,3,4]`, but it should be `[1–4]`.
4. **`display="left-margin"`** is not separated: plain output is `[1]J. Smith` with no space or tab. Post-process it, or use the HTML formatter and split.
5. Date delimiter bug in NLM: `2020Mar` should be `2020 Mar`.
6. A literal `issued: {"literal":"n.d."}` in APA gives `(n.d., n.d.)`. Omit `issued` instead of passing the literal "n.d.".
7. CSL never converts to sentence case. APA expects sentence case for article titles, so it prints whatever case the input has. The book `Deep Learning` stays title-case.
8. Not tested: et-al-subsequent, `static-ordering`, and the rest of the CSL test suite.

**Verdict:**
- citeproc-py is fine for previews and for "reformat my list into style X" with a disclaimer.
- For publisher-exact LaTeX output, prefer real `.bst` files (§4).
- Possible later options for higher CSL fidelity: citeproc-js through Node, or pandoc/citeproc (Haskell).
  - Neither `node` nor `pandoc` is installed on this machine [VERIFIED-LIVE `which` → nothing].
  - These would be optional extras, never core.
- Do small post-fixes inside CiteProof: a punctuation-in-quote mover for en-US locales, and number-range collapse for numeric styles.

### 2.3 pybtex formatting

- pybtex has its own Python styles (`plain`, `unsrt`, `alpha`, `unsrtalpha`) [VERIFIED-DOCS https://docs.pybtex.org/].
- These are not publisher styles, and they failed on a crossref'd entry in my test.
- Its real value is the **`.bst` interpreter** (§4).

---

## 3. CSL styles repository

Repository: https://github.com/citation-style-language/styles
- [VERIFIED-LIVE GitHub API] Default branch `master`, last push 2026-12-10.
- 2,885 top-level tree items (independent styles) plus `dependent/`.
- `renamed-styles.json` maps old names to new ones.
- Raw URL pattern [VERIFIED-LIVE, HTTP 200]: `https://raw.githubusercontent.com/citation-style-language/styles/master/<name>.csl`

| Wanted | Correct current file | Status | `<title>` (observed) | class / format |
|---|---|---|---|---|
| IEEE | `ieee.csl` | 200 | IEEE Reference Guide version 11.29.2023 (updated 2024-03-27) | in-text / numeric |
| ACM | `association-for-computing-machinery.csl` | 200 | Association for Computing Machinery | numeric |
| Springer | `springer-basic-brackets.csl` | 200 | Springer - Basic (numeric, brackets) | numeric |
| Springer LNCS | `springer-lecture-notes-in-computer-science.csl` | 200 | Springer - Lecture Notes in Computer Science | numeric |
| Elsevier Harvard | `elsevier-harvard.csl` | 200 | Elsevier (author-date/Harvard, with titles) | author-date |
| Elsevier numeric | `elsevier-with-titles.csl` | 200 | Elsevier (numeric, with titles) | numeric |
| Elsevier Vancouver | `elsevier-vancouver.csl` | 200 | Elsevier - NLM/Vancouver (citation-sequence) | numeric |
| APA 7 | `apa.csl` | 200 | APA Style 7th edition (updated 2026-02-07) | author-date |
| Chicago author-date | `chicago-author-date.csl` | 200 | **Chicago Manual of Style 18th edition** (author-date) | author-date |
| Chicago notes-bib | **`chicago-notes-bibliography.csl`** (full notes) or **`chicago-shortened-notes-bibliography.csl`** | 200 | CMOS 18th (notes and bibliography) | note |
| ~~`chicago-note-bibliography.csl`~~ | **404**. Renamed to `chicago-shortened-notes-bibliography` per `renamed-styles.json` | | | |
| Harvard | `harvard-cite-them-right.csl` | 200 | Cite Them Right 12th edition (updated 2026-12-07) | author-date |
| Vancouver | **`nlm-citation-sequence.csl`** | 200 | NLM/Vancouver: Citing Medicine 2nd edition (citation-sequence) | numeric |
| ~~`vancouver.csl`~~ | **404**. `renamed-styles.json`: `"vancouver" -> "nlm-citation-sequence"` (also `vancouver-brackets` → `nlm-citation-sequence-brackets`, `vancouver-author-date` → `nlm-name-year`) | | | |
| Extras | `modern-language-association.csl` (MLA 9), `nature.csl` | 200 | | |

Notes:
- 17th-edition Chicago variants still exist as `chicago-author-date-17th-edition.csl` and `chicago-notes-bibliography-17th-edition.csl`.
- All styles declare `version="1.0"` in the root element, which is normal for CSL 1.0.x styles.
- Use `<category citation-format="numeric|author-date|note|author">` and `class="in-text|note"` from each style as metadata for style-detection labels (§5).

**Locales**: https://github.com/citation-style-language/locales, `locales-en-US.xml` (HTTP 200) [VERIFIED-LIVE].
- It contains `<style-options punctuation-in-quote="true"/>`.
- citeproc-py already bundles 65 locales.

**Licence and attribution [VERIFIED-DOCS styles README and locales README]**
- All styles are under **CC BY-SA 3.0 Unported**. Every tested file carries `<rights license="http://creativecommons.org/licenses/by-sa/3.0/">`.
- Styles README requirements:
  - "any software using CSL styles from this repository must include a clear mention of the CSL project and a link to https://citationstyles.org/"
  - "When redistributing styles, the listings of authors and contributors in the style metadata must be kept as is."
- Locales: same licence. Translators' listings must be kept.

How to vendor:
- Copy the files **unmodified** into `src/citeproof/data/csl/styles/`.
- Add `src/citeproof/data/csl/NOTICE.md`. It should state:
  - the source repository and commit SHA
  - the retrieval date
  - "CC BY-SA 3.0, Citation Style Language project, https://citationstyles.org/"
- Mention the same in the README and in the `--version`/about output.
- Keep the CC BY-SA data files clearly separate from MIT/Apache code. ShareAlike applies to the styles, not to the code that reads them.
- Any modified style must be renamed (new `<id>` and `<title>`), keep the author list, and stay CC BY-SA.
- Provide a `citeproof styles update` command that fetches pinned SHAs. Do not track `master` at runtime.

---

## 4. Official `.bst` files and TeX Live

`which bibtex kpsewhich` [VERIFIED-LIVE]:
- `/usr/local/texlive/2026/bin/x86_64-linux/{bibtex,kpsewhich,biber,latex}`
- BibTeX 0.99e (TeX Live 2026), kpathsea 6.4.2, biber 2.22, tlmgr r80687 (2026-10-18).

| bst | kpsewhich path | Header | Licence |
|---|---|---|---|
| IEEEtran.bst | texmf-dist/bibtex/bst/ieeetran/IEEEtran.bst | v1.14 (2015/08/26), © Michael Shell | **LPPL 1.3**. Modified files must be clearly indicated/renamed |
| ACM-Reference-Format.bst | …/bst/acmart/ | version 2.2, acmart-version 2.19 | **public domain** (header `license = "public domain"`) |
| splncs04.bst | …/bst/llncs/ | makebst-generated | Header says LPPL. The llncs package README says **CC BY 4.0 or later** |
| elsarticle-num.bst | …/bst/elsarticle/ | v2.1, © 2007-2026 Elsevier | **LPPL** |

Also present: elsarticle-harv, plainnat, apalike, apacite. Springer Nature `sn-*.bst` and `spbasic.bst` are **not** in TeX Live here.

Run test [VERIFIED-LIVE]:
- Minimal `.aux` file: `\citation{…}`, `\bibstyle{X}`, `\bibdata{refs}`.
- Command: `openout_any=p bibtex -terse X`.
- Exit 0 for all four styles. ACM gave 1 warning (missing field). Valid `.bbl` output, e.g. splncs04:

```
\bibitem{smith2020}
Smith, J., M{\"u}ller, H., Lee, A.: The {DNA} of deep learning: A survey. IEEE
  Transactions on Pattern Analysis and Machine Intelligence  \textbf{42}(3),
  1001--1015 (2020). \doi{10.1109/TPAMI.2020.1234567}
```

Recommendations:
- **TeX is optional.** If `shutil.which("bibtex")` and `kpsewhich IEEEtran.bst` succeed, run in a temp dir with `openout_any=p` and a timeout.
- Otherwise fall back to the `pybtex` BibTeX engine, which gave identical `.bbl` output. It needs the `.bst` file:
  - Do **not** bundle LPPL `.bst` files by default. Locate them via kpsewhich or a user path.
  - ACM's public-domain file and the CC-BY-4.0 llncs file could be vendored with notices.
- Converting `.bbl` to plain text needs a light LaTeX-to-text pass, e.g. pylatexenc `LatexNodes2Text` with custom handlers for `\bibinfo`, `\newblock`, `\showarticletitle`, `\doi`, `\href`.

---

## 5. Citation-style detection (classifying a reference list)

No ready-made Python library for this was found.
- Known reference *parsers* that could help: GROBID (Java service), AnyStyle (Ruby, https://github.com/inukshuk/anystyle, ML/CRF-based), ParsCit (CRF, LREC 2008, https://aclanthology.org/L08-1291/).
- None of them outputs a "style name".

Recommended: deterministic, LLM-free feature scoring.

**Features**, computed per reference (regexes over the raw string) and aggregated over the list:
- **Label type:**
  - `^\[\d+\]` → bracket-numeric: IEEE, ACM, Elsevier-num, Springer-basic-brackets.
  - `^\d+\.\s` → dot-numeric: LNCS, NLM/Vancouver, Nature.
  - `^\[[A-Z][a-z]+\d{2}\]` → alpha (BibTeX `alpha`).
  - No label → author-date, Chicago or MLA.
- **Year position:**
  - `\(\d{4}[a-z]?\)` right after the authors → APA, Harvard-CTR, Springer-basic.
  - `, \d{4}\.` after the authors → Elsevier-Harvard.
  - Year at the end in parentheses `(2020)` → LNCS.
  - `2020;42(3):1001–15` → Vancouver/NLM.
  - `2020;42:1001–15` → Elsevier-Vancouver.
  - `42 (2020) 1001–1015` → Elsevier-with-titles.
  - `42, 1001–1015 (2020)` → Nature.
- **Author format:**
  - `J. Smith` (initials first) → IEEE, Elsevier-num.
  - `Smith, J.` → APA, LNCS, Harvard.
  - `Smith J,` with no dots → Vancouver, Springer-basic.
  - Full given names → ACM, Chicago, MLA.
  - Conjunction: `&` → APA; `and` → IEEE, ACM, Harvard; none → Vancouver.
- **Title quoting:** `“…”` or `"…"` → IEEE, Chicago, Harvard-CTR, MLA. Unquoted → APA, Vancouver, Springer, Elsevier.
- **Markers:**
  - `vol.`, `no.`, `pp.` → IEEE.
  - `\d+\(\d+\), \d+–\d+` → APA.
  - `pp. ` → Harvard, Elsevier.
  - `In:` → Springer and LNCS.
  - `in:` → Elsevier.
  - `Available at:` → Harvard-CTR.
  - `doi:` vs `https://doi.org/`.
  - `[Online]. Available:` → IEEE.
- **et al. rules:**
  - IEEE truncates when there are more than 6 authors (first author + `et al.`).
  - APA 7 lists up to 20 authors.
  - Vancouver/NLM truncates after 6 (`et al.`).
  - Count authors before `et al.`. In my run, ieee.csl gave `et al.` for 9 authors and APA listed all 9 [VERIFIED-LIVE].

**Labelled training and validation data:** render the same CSL-JSON corpus (for example, verified records) through the vendored CSL styles with citeproc-py, then fit:
- a simple scorer: per-style weighted rules, or
- a logistic regression or Naive Bayes on these features (scikit-learn optional; the hand-weighted rules need no ML).

Output:
- a ranked list with confidence, and
- **consistency findings**, e.g. "refs 3, 7 use `&` while the rest use `and`" and "mixed label formats".

Detection should report a style *family* (numeric-bracket / numeric-dot / author-date / note) with high confidence before naming a specific publisher style.

---

## 6. Dependency install matrix (uv 0.13.5)

Environment: Python 3.12.15 (uv-managed), 3.13.17 (uv auto-download) and 3.14.4 (system).

Test 1: `uv pip install` of the full list in fresh venvs, then importing every module.

| Package | Version resolved | 3.12 | 3.14 | Licence | requires_python |
|---|---|---|---|---|---|
| bibtexparser | 2.1.0 | OK | OK | MIT | >=3.10 |
| citeproc-py | 0.13.1 | OK | OK | BSD-2-Clause-Views | >=3.11 |
| pybtex | 0.26.1 | OK | OK | MIT | >=3.8 |
| rapidfuzz | 3.14.7 | OK | OK | MIT | >=3.11 |
| httpx | 0.29.0 | OK | OK | BSD-3 | >=3.10 |
| tenacity | 9.2.1 | OK | OK | Apache-2.0 | >=3.10 |
| hishel | 2.1.0 (2026-12-05) | OK | OK | BSD | >=3.10 |
| requests-cache | 1.3.3 | OK | OK | BSD-2 | >=3.8 |
| fastapi | 0.167.0 | OK | OK | MIT | >=3.11 |
| uvicorn | 0.56.0 | OK | OK | BSD-3 | >=3.11 |
| pydantic | 2.14.4 | OK | OK | MIT | >=3.10 |
| typer | 0.29.3 | OK | OK | MIT | >=3.11 |
| lxml | 6.2.1 | OK | OK | BSD-3 | >=3.8 |
| pylatexenc | 2.11 | OK | OK | MIT | — |
| unidecode | 1.4.0 | OK | OK | **GPL-2.0+** | — |
| anyascii | 0.3.3 | OK | OK | ISC | — |
| jinja2 | 3.1.6 | OK | OK | BSD | — |
| respx | 0.23.1 | OK | OK | BSD-3 | >=3.8 |
| pytest | 9.2.0 | OK | OK | MIT | — |
| aiolimiter | 1.3.0 | OK | OK | MIT | >=3.10 |

**Warning:** `--prerelease=allow` pulled in **httpx 1.0.dev6** and **lxml 7.0.0b1**. Do not enable prereleases globally. No prerelease is needed any more, because bibtexparser 2 is stable.

Test 2: a `uv lock` on a test `pyproject.toml` (`requires-python >=3.12`) resolved 45 packages with no split markers. `uv sync --all-extras` then imported everything on 3.12.15, 3.13.17 and 3.14.4 [VERIFIED-LIVE]. The bibtexparser, pybtex and citeproc-py tests gave identical output on 3.12 and 3.14.

Other checks:
- pylatexenc + anyascii [VERIFIED-LIVE]:
  - `M{\"u}ller` → `Müller` → `Muller`
  - `Erd\H{o}s` → `Erdős` → `Erdos`
  - `{\o}stergaard` → `østergaard`
  - `$\alpha$` → `α` → `a`
  - anyascii and unidecode gave identical output on all samples.

### Recommended pins

Lock with `uv lock`; these are compatible ranges:

```toml
[project]
requires-python = ">=3.12"
dependencies = [
  "bibtexparser>=2.1,<3",
  "pybtex>=0.26.1,<0.27",
  "citeproc-py>=0.13.1,<0.14",   # 0.x API, pin minor
  "pylatexenc>=2.10,<3",
  "anyascii>=0.3.2",              # instead of GPL unidecode
  "rapidfuzz>=3.14,<4",
  "httpx>=0.28,<0.30",            # NOT 1.0.dev
  "tenacity>=9,<10",
  "hishel>=2.1,<3",               # or requests-cache if sync requests is chosen; don't ship both
  "aiolimiter>=1.2,<2",
  "pydantic>=2.11,<3",
  "typer>=0.16,<1",
  "lxml>=6,<7",                   # NOT 7.0 beta
  "jinja2>=3.1,<4",
]
[project.optional-dependencies]
api = ["fastapi>=0.115", "uvicorn>=0.34"]
[dependency-groups]
dev = ["pytest>=8", "respx>=0.22"]
```

Locked versions today: aiolimiter 1.3.0, anyascii 0.3.3, bibtexparser 2.1.0, citeproc-py 0.13.1, fastapi 0.167.0, hishel 2.1.0, httpcore 1.0.9, httpx 0.29.0, jinja2 3.1.6, latexcodec 3.0.1, lxml 6.2.1, pybtex 0.26.1, pydantic 2.14.4, pydantic-core 2.50.5, pylatexenc 2.11, pytest 9.2.0, rapidfuzz 3.14.7, respx 0.23.1, starlette 1.10.0, tenacity 9.2.1, typer 0.29.3, uvicorn 0.56.0.

hishel 2.x API details were not studied here; check the HTTP-caching research note. [UNVERIFIED]

**Target Python: 3.12 minimum, CI on 3.12, 3.13 and 3.14, develop on 3.13 or 3.14.**
- The floor of 3.11 is forced by citeproc-py, fastapi, typer and rapidfuzz. 3.12 gives a margin and modern typing.
- 3.15 is not tested here. [UNVERIFIED]

---

## 7. Implementation recommendations

1. **Internal model:** keep each bibtexparser `Entry` as the raw record. Keep:
   - the original `raw`, `start_line` and field order
   - a separate normalised view (Unicode, braces stripped, casefolded, anyascii) for matching only
   - a CSL-JSON view for formatting.
2. **Corrections write-back:** use `parse_stack=[]` / `unparse_stack=[]` so untouched entries come back byte-near-identical. Change only the targeted fields. Wrap new values in `{}` and protect acronyms and proper nouns with `{}` (e.g. `{DNA}`, `{Bayesian}`).
3. **Implement yourself** (small amount of code):
   - `#` concatenation macro resolution (or call pybtex)
   - crossref/xdata inheritance
   - a BibTeX → CSL-JSON mapper, with type mapping `article`→`article-journal`, `inproceedings`→`paper-conference`, etc.
   - `others` → et-al flag.
4. **Formatting tiers:**
   - (a) citeproc-py + vendored CSL, plus post-fixes for punctuation-in-quote, number collapsing and left-margin spacing
   - (b) real `bibtex`, or pybtex's BibTeX engine, with official `.bst` files for LaTeX users
   - (c) optional extras later: citeproc-js or pandoc.
5. **Golden tests:**
   - snapshot outputs for the 15 styles (fixture corpus above)
   - round-trip tests for messy `.bib` files: comments, macros, failed blocks, duplicates, `%` in URLs.
6. **Licensing:**
   - code under MIT or Apache-2.0
   - CSL data under CC BY-SA 3.0 with a NOTICE
   - no GPL dependencies (drop unidecode)
   - do not vendor LPPL `.bst` files; resolve them via kpsewhich or a user path.

## Sources
- PyPI JSON API (`https://pypi.org/pypi/<pkg>/json`) and GitHub REST API, queried live 2026-12-11.
- https://github.com/sciunto-org/python-bibtexparser/releases ; https://bibtexparser.readthedocs.io/en/main/
- https://github.com/citeproc-py/citeproc-py (README, releases) ; https://docs.citationstyles.org/en/v1.0.2/specification.html
- https://github.com/citation-style-language/styles (README licensing, renamed-styles.json) ; https://github.com/citation-style-language/locales
- https://docs.pybtex.org/ ; https://codeberg.org/pybtex/pybtex
- https://github.com/aclements/biblib ; https://pypi.org/project/biblib/
- https://github.com/inukshuk/anystyle ; https://aclanthology.org/L08-1291/ (ParsCit)
- Local TeX Live 2026 `.bst` headers and `texmf-dist/doc/latex/llncs/README.md`.

---

## Corrections

Added in the completeness review of 2026-12-11.

1. **§6 pins, pylatexenc.** `"pylatexenc>=2.10,<3"` is required, not merely a choice. bibtexparser 2.1.0 declares `pylatexenc~=2.10` [VERIFIED-LIVE PyPI JSON]. pylatexenc 3.0b2 (mentioned in 05, 09 and 11) therefore cannot coexist with bibtexparser 2.x.
2. **§2.2 vs 09 §0.6, choice of CSL engine.** File 09 measured citeproc-py 0.13.1 against pandoc's citeproc. It found citeproc-py 0/3 exact for IEEE, ACM, Chicago and NLM. Pandoc (`pypandoc_binary` → pandoc 3.9, `--sandbox`) matched in every style tested. Pandoc is GPL and a large binary. The consolidated decision, in 00-SUMMARY.md:
   - **citeproc-py stays the pure-Python core engine**, with the post-fixes listed here and with 09's known-gap suppression.
   - **pandoc is an optional extra** (`citeproof[pandoc]`), run only as a subprocess, and preferred when present.
3. **§6, re-verified PyPI versions today [VERIFIED-LIVE]:**
   - bibtexparser 2.1.0 (>=3.10)
   - citeproc-py 0.13.1 (>=3.11)
   - pybtex 0.26.1
   - RapidFuzz 3.14.7 (>=3.11)
   - httpx 0.29.0
   - pylatexenc 2.11
   - pdfplumber 0.11.11
   - hishel 2.1.0
   - grobid-client-python 0.2.2 (no `requires_python`)
