# 11 — Deterministic duplicate detection, record linkage, and citation-key migration

*CiteProof research note. Written 2026-12-11. Scope: string similarity, name normalization, record-linkage theory under a no-ML constraint, preprint/published and conference/journal detection, venue-abbreviation resources and their licenses, canonical-entry selection, and byte-exact LaTeX citation-key migration.*

Evidence markers: **[VERIFIED-LIVE]** means I ran the code or API call today and saw the result. **[VERIFIED-DOCS <url>]** means I read it in current official docs or source. **[UNVERIFIED]** means it comes from memory or secondary sources and needs checking before anyone relies on it.

All experiments ran in a local working directory with CPython 3.12.15 and CPython 3.14.4.

---

## 0. TL;DR (decisions for CiteProof)

| Decision | Recommendation |
|---|---|
| String similarity library | **rapidfuzz 3.14.7** (MIT; wheels for cp311–cp315, including free-threaded cp314t). It is deterministic: the output hash was identical across Python 3.12 and 3.14, across `PYTHONHASHSEED`s, and across `workers=1` vs `workers=-1` [VERIFIED-LIVE]. |
| Title comparator | `fuzz.ratio` (normalized Indel) on a normalized title. **Do not use `token_set_ratio` for duplicate decisions**: it returns 100 when one title is a token subset of the other, e.g. "X" vs "X: Erratum" and "X" vs "X (extended version)" [VERIFIED-LIVE]. |
| Name parsing | Use bibtexparser v2's `parse_single_name_into_parts` or pybtex `Person`. Both match BibTeX's own `format.name$` output on every test case [VERIFIED-LIVE]. Build a family key with particles folded in (`vanbeethoven`), plus initials. CJK and transliteration cases need explicit alternate keys. |
| Linkage model | Run deterministic identifier rules first (DOI, arXiv id). Then apply **Fellegi–Sunter with hand-configured m/u, pre-converted to integer milli-bit weights**, so the sums are exact and platform-independent. |
| Clustering | **Greedy constrained merge**: sort edges deterministically by strength, union-find, and refuse any merge that would put a cannot-link pair (conflicting DOI, conflicting arXiv id, year gap > 1) into one cluster. Log every refusal as evidence. |
| Classes | `confirmed_duplicate`, `probable_duplicate`, `related:{preprint_of, extended_version, erratum, …}`, `unrelated`. Related pairs are **never merged**. |
| Preprint ↔ published | Evidence order: Crossref `relation.is-preprint-of`/`has-preprint`; arXiv `<arxiv:doi>`/`journal_ref`; DataCite `IsVersionOf` on the 10.48550 arXiv DOI; DBLP CoRR (`Informal`) records sharing dblp person IDs; OpenAlex `locations[].version`. All of these were checked live (§3). |
| Venue abbreviations to vendor | **JabRef abbrv.jabref.org (CC0-1.0)** [VERIFIED-LIVE] and **NLM `J_Medline.txt`** (US government work) [VERIFIED-DOCS]. Crossref `short-container-title` can be used at runtime. **Do not vendor the ISSN LTWA**: no license statement could be found or fetched (§4). |
| Key migration | Use pylatexenc only to tokenize (to skip comments and verbatim), and a hand-written argument scanner for cite macros. Edits are applied on decoded string offsets with `surrogateescape`, and an invariant check proves that every non-edited byte is identical [VERIFIED-LIVE]. **Bug found:** pylatexenc 2.11's `VerbatimArgsParser('verbatim-environment')` hard-codes `\end{verbatim}`, which breaks `lstlisting`/`minted`. It is fixed in 3.0b2, and a workaround is in the prototype. |

---

## 1. String similarity and normalization

### 1.1 rapidfuzz facts

- PyPI as of today: `rapidfuzz 3.14.7`, uploaded 2026-12-01, license `MIT`, `requires_python >=3.11` [VERIFIED-LIVE, PyPI JSON]. That means **Python 3.10 is not supported** by current rapidfuzz.
- Wheels exist for cp311, cp312, cp313, cp314, cp314t (free-threaded) and cp315, on manylinux x86_64/aarch64/ppc64le/s390x/riscv64, musllinux, macOS x86_64/arm64, and Windows win32/amd64/arm64 [VERIFIED-LIVE, from the wheel filenames in the PyPI JSON].
- Installed and ran on CPython 3.12.15 and 3.14.4 with identical scores [VERIFIED-LIVE].
- Determinism: these are pure C++ edit-distance algorithms with no randomness. `process.cdist` on a 3000×3000 ratio matrix gave **bit-identical** results for `workers=1` (0.36 s) and `workers=-1` (0.06 s, 24 cores) [VERIFIED-LIVE]. `process.extract` sorts by score, but CiteProof should impose its own tie-break, `(-score, index)`, rather than rely on library tie order [UNVERIFIED that the library's tie order is stable across versions].
- Scores are Python floats on a 0–100 scale (`fuzz.*`) or 0–1 (`distance.*.normalized_*`). Compare them against **inclusive thresholds and record the level, not the raw float**. Classification is then robust to any last-ulp differences.
- No processor is applied by default: `fuzz.ratio("Attention Is All You Need","attention is all you need")` = 80.0, but 100.0 with `processor=utils.default_process` [VERIFIED-LIVE]. `default_process` lowercases and replaces non-alphanumerics, but **does not strip accents** (`'gödel s  théorème x'`) [VERIFIED-LIVE]. CiteProof therefore needs its own normalizer.

### 1.2 Title normalization (implemented, run)

```python
L2T = LatexNodes2Text(math_mode='verbatim', strict_latex_spaces=True)
def norm_title(s):
    s = L2T.latex_to_text(s)                       # \"{o} -> ö, {BERT} -> BERT, \emph{x} -> x
    s = unicodedata.normalize('NFKD', s)           # ﬁ -> fi, ２ -> 2, é -> e + U+0301
    s = ''.join(c for c in s if not unicodedata.combining(c))
    s = s.casefold()                               # ß -> ss
    s = re.sub(r'[‐-―\-]', ' ', s)        # hyphens/dashes -> space
    s = re.sub(r'[^\w\s]', ' ', s)                 # punctuation -> space
    return ' '.join(s.split())
```

Measured output: `norm_title(r"The {\em Effect} of $\alpha$-decay on \textbf{X} \& Y")` → `the effect of alpha decay on x y`, and `norm_title("ﬁne-tuning ２０２０ Straße")` → `fine tuning 2020 strasse` [VERIFIED-LIVE].

Policy notes:
- **Stopwords:** do **not** remove them for the comparison key. "Attention Is All You Need" loses most of its tokens without them, and titles are short. Use stopword-free tokens only for **blocking keys**, where a stable selection is wanted.
- **Math:** keep it verbatim in the key (`alpha`), because different math means different papers.
- **Erratum markers:** strip a leading `Erratum:|Corrigendum:|Correction to:|Retraction note:` only for the *related-work* test, never for the duplicate key.
- **Trailing period:** removed by the punctuation step. DBLP titles always end with "." [VERIFIED-LIVE, DBLP SPARQL output §3.4].

### 1.3 Comparator behaviour on real pairs (measured)

Output of `code/sim.py` (title pairs after `norm_title`):

```
{"ratio": 100.0, "tsort": 100.0, "tset": 100.0, "jw": 1.0, "lev_nd": 0.0} | bert pre training of deep bidirectional transforme || bert pre training of deep bidirectional transforme
{"ratio": 100.0, "tsort": 100.0, "tset": 100.0, "jw": 1.0, "lev_nd": 0.0} | attention is all you need || attention is all you need
{"ratio": 100.0, "tsort": 100.0, "tset": 100.0, "jw": 1.0, "lev_nd": 0.0} | a study of godel s theorems || a study of godel s theorems
{"ratio": 41.3793, "tsort": 57.4713, "tset": 57.4713, "jw": 0.7078, "lev_nd": 0.8182} | deep residual learning for image recognition || identity mappings in deep residual networks
{"ratio": 72.7273, "tsort": 68.1818, "tset": 86.1538, "jw": 0.8714, "lev_nd": 0.3725} | language models are few shot learners || language models are unsupervised multitask learner
{"ratio": 89.0323, "tsort": 89.0323, "tset": 100.0, "jw": 0.9605, "lev_nd": 0.1977} | neural machine translation by jointly learning to  || neural machine translation by jointly learning to 
{"ratio": 94.0299, "tsort": 94.0299, "tset": 100.0, "jw": 0.9775, "lev_nd": 0.1127} | imagenet classification with deep convolutional ne || imagenet classification with deep convolutional ne
80.0 100.0
'gödel s  théorème x'
the effect of alpha decay on x y
fine tuning 2020 strasse
```

Reading:

- Rows 1–3: LaTeX braces, accents (`G{\"o}del` vs `Gödel’s`) and case all normalize to exact equality.
- Row 4 (two different ResNet papers): every comparator gives a low score.
- Row 5 (GPT-3 vs GPT-2 titles) shows the danger. Jaro-Winkler is 0.87 and `token_set_ratio` is 86 because the titles share a prefix. JW's prefix bonus inflates scores for titles of the "Towards …" or "A survey of …" kind, so **JW should be reserved for names**.
- Rows 6–7: **`token_set_ratio` = 100 for "(extended version)" and "Erratum"**. It must not drive a duplicate decision.

### 1.4 Author name parsing: bibtexparser v2 vs pybtex vs BibTeX itself

Versions: bibtexparser 2.1.0 (2026-10-02, MIT, Python ≥3.10) and pybtex 0.26.1 (MIT) [VERIFIED-LIVE PyPI]. I ran both parsers on hard names (`code/names.py`), then ran **BibTeX itself** with a custom `.bst` printing `{ff}|{vv}|{ll}|{jj}` via `format.name$` (TeX Live 2026):

```
Jr.||Martin Luther~King|                     <- "Martin Luther King, Jr." (malformed input: 'Jr.' becomes First!)
Martin~Luther||King|Jr.                      <- "King, Jr., Martin Luther" (correct 3-part form)
Jean|de|La~Fontaine|                         <- "Jean de La Fontaine" (capitalised 'La' joins Last)
Zhang||Wei|                                  <- "Zhang Wei" (CJK family-first order lost)
Vincent||{van Gogh}|                         <- "{van Gogh}, Vincent" (braced: no von part)
Charles Louis Xavier~Joseph|de~la|Vall{\'e}e~Poussin|
J.-P.||Sartre|
||others|
```

pybtex `Person` and bibtexparser `parse_single_name_into_parts` agreed with each other on all 22 test names (pybtex additionally separates `middle_names`), and agreed with BibTeX on the 8 names checked through `format.name$` [VERIFIED-LIVE]. Either is acceptable. bibtexparser v2 is lighter and is already the BibTeX parser. `split_multiple_persons_names("A. Smith and B. Jones and {Johnson and Johnson} and others")` → `['A. Smith', 'B. Jones', '{Johnson and Johnson}', 'others']` [VERIFIED-LIVE].

Name-key policy, implemented in `code/authors.py`, with this measured output:

```
'M{\\"u}ller, J.-P.'         'Jean-Pierre Müller'     -> muller/jp vs muller/jp compatible=True
'Müller, J.'                 'Mueller, J.'            -> muller/j vs mueller/j compatible=False
'van Beethoven, Ludwig'      'Ludwig van Beethoven'   -> vanbeethoven/l vs vanbeethoven/l compatible=True
'Beethoven, L. van'          'Ludwig van Beethoven'   -> beethoven/lv vs vanbeethoven/l compatible=False
'Doe, J. M.'                 'Doe, Jane'              -> doe/jm vs doe/j compatible=True
'Doe, J. M.'                 'Doe, J. K.'             -> doe/jm vs doe/jk compatible=False
'King, Jr., Martin Luther'   'M. L. King'             -> king/ml vs king/ml compatible=True
'张伟'                         '张伟'                     -> 张伟/ vs 张伟/ compatible=True
'Zhang, Wei'                 'Wei Zhang'              -> zhang/w vs zhang/w compatible=True
'Zhang Wei'                  'Zhang, Wei'             -> wei/z vs zhang/w compatible=False
"O'Neil, Cathy"              'Cathy ONeil'            -> oneil/c vs oneil/c compatible=True
```

Rules derived from these results:

1. **family key** = fold(von + last), with all non-word characters removed (`vanbeethoven`, `oneil`). Hyphenated family names stay joined (`garcia-lopez` → `garcialopez`).
2. **initials** = the first letter of each given-name token, split on whitespace, `.` and `-`. So `Jean-Pierre` → `jp` and `J.-P.` → `jp`.
3. **compatible(a,b)** holds when the family keys are equal and the shorter initials string is a prefix of the longer one. This accepts J~JM and rejects JM~JK.
4. **Known failure modes, each needing an alternate key:**
   - (a) German transliteration `Müller`/`Mueller`: add an alternate key with ä→ae, ö→oe, ü→ue, ß→ss.
   - (b) Particle placement `Beethoven, L. van` vs `Ludwig van Beethoven`: add an alternate family key without particles (`beethoven`).
   - (c) CJK order `Zhang Wei` vs `Zhang, Wei`: when exactly two tokens appear without a comma, also test the swapped order, and score it as a weaker level than a direct match.
   - (d) Unsplittable CJK strings like `张伟`: use the whole string as the family key with no initials. Do **not** romanize. Pinyin conversion requires dictionaries, and the same characters can have several readings.
5. `others` / `et al.` is a truncation marker. Compare author lists only up to the shorter list's length, and never penalize the missing tail.
6. Corporate authors (`{ATLAS Collaboration}`) stay as one braced token. Treat them as a family key with no initials.

---

## 2. Record-linkage theory under a no-learning constraint

### 2.1 Literature (all metadata checked live against Crossref)

- Fellegi, I. P. & Sunter, A. B. (1969). *A Theory for Record Linkage.* JASA 64, 1183–1210. doi:10.1080/01621459.1969.10501049 [VERIFIED-LIVE].
- Hernández, M. A. & Stolfo, S. J. (1995). *The merge/purge problem for large databases.* SIGMOD '95, 127–138. doi:10.1145/223784.223807 [VERIFIED-LIVE]. This paper introduced the sorted-neighbourhood method.
- Hernández & Stolfo (1998). *Real-world Data is Dirty: Data Cleansing and the Merge/Purge Problem.* DMKD 2, 9–37. doi:10.1023/A:1009761603038 [VERIFIED-LIVE]. Covers multi-pass sorted neighbourhood with transitive closure, and discusses the precision loss that closure causes.
- Christen, P. (2012). *Data Matching.* Springer. doi:10.1007/978-3-642-31164-2 [VERIFIED-LIVE]. The standard textbook for blocking, comparison, classification and evaluation.
- Elmagarmid, Ipeirotis & Verykios (2007). *Duplicate Record Detection: A Survey.* IEEE TKDE 19, 1–16. doi:10.1109/TKDE.2007.250581 [VERIFIED-LIVE].
- Papadakis, Skoutas, Thanos & Palpanas (2020). *Blocking and Filtering Techniques for Entity Resolution: A Survey.* ACM CSUR 53, 1–42. doi:10.1145/3377455 [VERIFIED-LIVE].
- Bansal, Blum & Chawla (2004). *Correlation Clustering.* Machine Learning 56, 89–113. doi:10.1023/B:MACH.0000033116.57574.95 [VERIFIED-LIVE].
- Ailon, Charikar & Newman (2008). *Aggregating inconsistent information: ranking and clustering.* JACM 55, 1–27. doi:10.1145/1411509.1411513 [VERIFIED-LIVE]. This is KwikCluster, a 3-approximation for correlation clustering. Note that it uses a **random pivot**; a deterministic pivot order (e.g. sorted key) keeps determinism but loses the expected-ratio guarantee.
- Binette & Steorts (2022). *(Almost) all of entity resolution.* Science Advances 8. doi:10.1126/sciadv.abi8021 [VERIFIED-LIVE].
- Winkler, W. E. (1990). *String comparator metrics and enhanced decision rules in the Fellegi–Sunter model.* ASA Proc. Survey Research Methods, 354–359 [UNVERIFIED page numbers]. This is the source of Jaro-Winkler.
- Wagstaff, Cardie, Rogers & Schrödl (2001). *Constrained K-means clustering with background knowledge.* ICML [UNVERIFIED pages]. Origin of the must-link / cannot-link vocabulary.

### 2.2 Deterministic rules vs Fellegi–Sunter with fixed m/u

- **Deterministic rules** (e.g. "same DOI ⇒ duplicate") are transparent and give certain answers when the identifiers are present and correct. They are brittle when identifiers are missing.
- **Fellegi–Sunter.** For each field comparison level *ℓ*, the weight is log₂(m_ℓ/u_ℓ). Here m = P(level | same work) and u = P(level | different works). The pair score is the sum of the weights. A pair is a link above the upper threshold, a non-link below the lower threshold, and goes to clerical review in between. FS is a *model*; it becomes ML only if m and u are **estimated** (EM, Splink training, etc.). With **hand-configured, versioned m/u** it is an explainable, deterministic scoring rule, which satisfies the CiteProof constraint.
- **Determinism detail:** precompute `round(1000*log2(m/u))` once, as **integer milli-bits**, and keep it in the config. Integer sums are associative and exact, so the result does not depend on summation order or float behaviour. Print the weight table in reports, so every score decomposes into named contributions.
- **Missing values** contribute 0 (neutral). This is standard FS practice [Christen 2012].

Weights used in the prototype (printed by the run):

```
title    {'exact': 10814, 'near': 5129, 'similar': 1000, 'diff': -6626}
authors  {'all_family': 9731, 'first_family': 2322, 'some_overlap': -1000, 'none': -6490}
year     {'exact': 4087, 'pm1': 263, 'diff': -4824}
venue    {'same': 4907, 'diff': -1293}
pages    {'same': 12773, 'diff': -1737}
```

Thresholds: `UPPER = 12000` (probable duplicate) and `LOWER = 4000` (show as near-miss). These are configured, not learned. CiteProof should calibrate them **offline** on a hand-labelled corpus and ship them as constants.

### 2.3 Blocking

Implemented keys, any of which shares a block:
- `doi:` and `arxiv:` (version stripped).
- `t3:` = the 3 alphabetically first tokens longer than 3 characters in the normalized title. This is robust to word-order and stopword noise.
- `a1y:` = first-author family key + year//2 (a 2-year bucket, so preprint/published pairs land together).
- `tp:` = the first 12 characters of the normalized title.

On top of these, a **Hernández–Stolfo sorted-neighbourhood pass** runs over records sorted by `(norm_title, key)` with window 3. On the 13-record sample this gave **28 candidate pairs out of 78** [VERIFIED-LIVE]. For bibliographies (≤ a few thousand entries), the full O(n²) comparison is also affordable: a 3000×3000 `cdist` took 0.06–0.36 s. CiteProof can therefore use blocking only for *external* candidate retrieval and compare all pairs internally, which removes blocking recall loss as a failure source.

### 2.4 The transitive-closure problem and constrained clustering

Pairwise decisions are not transitive. A~B and B~C can both be "probable" while A and C carry different DOIs. Plain union-find (transitive closure) would merge all three, and Hernández & Stolfo (1998) note exactly this false-positive amplification. Three options:

1. **Greedy constrained merge** (implemented). Sort edges by `(class_rank, -score, keyA, keyB)`, which is total and deterministic. Union clusters only if **no cross pair violates a cannot-link** (conflicting DOI, conflicting arXiv id, |Δyear| > 1). Log each refusal.
2. **Correlation clustering** (Bansal et al. 2004) with ±weights: NP-hard, so it needs approximations (KwikCluster). This is deterministic only with a fixed pivot order. It is overkill for clusters of size 2–4.
3. **Clique requirement:** merge only if *every* pair in the merged cluster is ≥ probable. This is strict and simple, and a reasonable option to offer via `--strict`.

Measured run on a constructed conflict (`code/trans.bib`: X has DOI aaa, Y has no DOI, Z has DOI bbb, all with the same title, authors and year):

```
probable_duplicate       X                      Y                      | fs 29539 >= upper 12000 | fs=29539
probable_duplicate       Y                      Z                      | fs 42312 >= upper 12000 | fs=42312
unrelated                X                      Z                      | cannot-link: conflicting DOIs 10.1000/aaa vs 10.1000/bbb ; DIAG identifier-conflict: metadata match (fs>=upper) but DOIs differ; verify which DOI resolves to this work | fs=29539
merged Y~Z
REFUSED merge X~Y: cannot-link [('X', 'Z', 'doi')]
CLUSTERS: [['Y', 'Z']]
```

Y~Z is merged first because it has the stronger score (it also matches on pages). X~Y is then **refused** because X–Z is a DOI cannot-link. The X–Z pair is also flagged `DIAG identifier-conflict`. This is a valuable *fabrication/corruption signal* for CiteProof: identical metadata with two different DOIs means at least one DOI is wrong.

### 2.5 The four classes and their evidence

| Class | Deterministic criteria (first match wins) | Action |
|---|---|---|
| `confirmed_duplicate` | Same normalized DOI; **or** same arXiv base id when both records are preprints (or both published); **or** (future) Crossref `is-identical-to` / DataCite `IsIdenticalTo`. | Auto-fixable: merge, with key migration. |
| `related:erratum` | One title matches `^(erratum|corrigendum|correction|retraction…)` and the remainder has ratio ≥ 95 with the other title; **or** Crossref `update-to` with `type: correction/erratum/retraction` (§3.1). | Never merge. Report "cites erratum separately" (info) or "cites retracted work" (error, if `update-to.type=retraction`). |
| `related:preprint_of` | Exactly one side is a preprint (10.48550 DOI, venue ∈ {CoRR, arXiv, bioRxiv…}, `posted-content`), title is exact or near, and authors are compatible; **or** explicit relation evidence (§3). | Never merge. Suggest "cite the published version" when the published one is also cited, or exists per Crossref/arXiv. |
| `related:extended_version` | Kinds {conference, journal}, journal year **strictly** later, title not "diff", and authors compatible. | Never merge. Info-level note only. |
| `probable_duplicate` | No cannot-link holds, and FS score ≥ UPPER. | Warning. Merge only with `--fix=probable`. |
| `unrelated` | Everything else, including any cannot-link. A cannot-link combined with FS ≥ UPPER emits `DIAG identifier-conflict`. | No action (except the diagnostic). |

Full output of the prototype on `code/sample.bib` (13 entries, covering ResNet in CVPR/arXiv/DBLP style, Faster R-CNN NIPS→TPAMI, ATLAS PLB+arXiv, an erratum, a fabricated-DOI twin, and LaTeX/Unicode/particle name variants):

```
WEIGHTS (milli-bits): {"title": {"exact": 10814, "near": 5129, "similar": 1000, "diff": -6626}, "authors": {"all_family": 9731, "first_family": 2322, "some_overlap": -1000, "none": -6490}, "year": {"exact": 4087, "pm1": 263, "diff": -4824}, "venue": {"same": 4907, "diff": -1293}, "pages": {"same": 12773, "diff": -1737}}
13 records, 78 total pairs, 28 candidate pairs after blocking
confirmed_duplicate      he2016deep             HeZRS16                | same DOI 10.1109/cvpr.2016.90 | fs=42312
probable_duplicate       vanbeethoven           beethovenL             | fs 23339 >= upper 12000 | fs=23339
related:erratum          krizhevsky2017imagenet erratum2020            | one title is an erratum/correction notice of the other | fs=19725
related:extended_version ren2015faster          ren2017faster          | ren2015faster conference 2015 -> ren2017faster journal 2017 | fs=12691
related:preprint_of      He2015resnet           HeZRS16                | He2015resnet is preprint (1512.03385); HeZRS16 is conference | fs=19515
related:preprint_of      He2015resnet           bogus_conflict         | He2015resnet is preprint (1512.03385); bogus_conflict is journal | fs=19515
related:preprint_of      atlas2012              atlas2012arxiv         | atlas2012arxiv is preprint (1207.7214); atlas2012 is journal | fs=24632
related:preprint_of      he2016deep             He2015resnet           | He2015resnet is preprint (1512.03385); he2016deep is conference | fs=19515
unrelated                HeZRS16                he2016identity         | cannot-link: conflicting DOIs 10.1109/cvpr.2016.90 vs 10.1007/978-3-319-46493-0_38 | fs=4162
unrelated                HeZRS16                bogus_conflict         | cannot-link: conflicting DOIs 10.1109/cvpr.2016.90 vs 10.9999/fake.2016.1 ; DIAG identifier-conflict: metadata match (fs>=upper) but DOIs differ; verify which DOI resolves to this work | fs=23339
unrelated                he2016deep             he2016identity         | cannot-link: conflicting DOIs 10.1109/cvpr.2016.90 vs 10.1007/978-3-319-46493-0_38 | fs=4162
unrelated                he2016deep             bogus_conflict         | cannot-link: conflicting DOIs 10.1109/cvpr.2016.90 vs 10.9999/fake.2016.1 ; DIAG identifier-conflict: metadata match (fs>=upper) but DOIs differ; verify which DOI resolves to this work | fs=23339
unrelated                he2016identity         bogus_conflict         | cannot-link: conflicting DOIs 10.1007/978-3-319-46493-0_38 vs 10.9999/fake.2016.1 | fs=5899
merged he2016deep~HeZRS16
merged vanbeethoven~beethovenL
CLUSTERS: [['HeZRS16', 'he2016deep'], ['beethovenL', 'vanbeethoven']]
```

Observations from this run:

- `he2016deep` / `HeZRS16`: same DOI, written as `10.1109/CVPR.2016.90` vs `https://doi.org/10.1109/cvpr.2016.90`. Classified as confirmed.
- `ren2015faster` → `ren2017faster`: **identical title, identical authors**, FS = 12691, which is above UPPER. The **kind/year rule must run before the FS threshold**; otherwise this conference→journal extension would be labelled a duplicate. This matches the live DBLP data in §3.4.
- `bogus_conflict` (same title, authors and year as ResNet CVPR, but a different DOI and venue) is *not* merged. It is flagged as an identifier conflict.
- Output hash `f2b2fec2…4451` was identical on Python 3.12 and 3.14 and for `PYTHONHASHSEED` 0/123/7 [VERIFIED-LIVE]. Sets are only used for membership; every emitted sequence is sorted.

Known gap: the extended-version rule currently fires only on BibTeX type (`inproceedings` vs `article`). CiteProof should derive *kind* from resolved metadata (Crossref `type`: `proceedings-article` vs `journal-article`; DBLP `bibtexType`/`Inproceedings`) rather than the user's entry type, which is often wrong.

---

## 3. Detecting preprint/published pairs from registry evidence (all live)

### 3.1 Crossref

- `filter=relation.type:has-preprint` returned **591,964** works and `relation.type:is-preprint-of` returned **715,604** [VERIFIED-LIVE today]. Example: `10.1364/opticaopen.29459153.v1` (type `posted-content`, subtype `preprint`) → `"is-preprint-of": [{"id-type":"doi","id":"10.1364/OE.572415","asserted-by":"subject"}]`.
- **Noise warning** [VERIFIED-LIVE]:
  - `10.2337/figshare.27068230` has subtype **`other`** (a figshare supplement) yet asserts `is-preprint-of`.
  - `10.1158/1078-0432.ccr-11-3266` lists figshare collection DOIs under `has-preprint`.
  - CiteProof should therefore accept `is-preprint-of` as *related* evidence only when the subject is `type=posted-content` and `subtype=preprint`. When it is not, downgrade the evidence and record `asserted-by` (subject/object).
- Crossref documents `isPreprintOf`/`hasPreprint`, `isVersionOf`/`hasVersion`, `isIdenticalTo`, `isManifestationOf`, `isTranslationOf`, `isReplacedBy`/`Replaces`, etc. as **intra-work** relations, and `isSupplementTo`, `isPartOf`, `isCommentOn`, etc. as inter-work [VERIFIED-DOCS https://www.crossref.org/documentation/schema-library/markup-guide-metadata-segments/relationships/]. The REST API renders these in kebab-case (`is-preprint-of`). Mapping:
  - `is-identical-to` → confirmed duplicate evidence.
  - `is-preprint-of`, `is-version-of`, `is-manuscript-of` → related.
  - `is-translation-of` → related (translation).
- **Errata:** `filter=update-type:correction` returned 220,483 works. Example `10.1088/1361-6595/ab245f` ("Erratum: …") has `update-to: [{"DOI":"10.1088/1361-6595/aaebdb","type":"correction","source":"publisher",…}]` [VERIFIED-LIVE]. This is the deterministic erratum link; the title regex is only a fallback.
- `short-container-title` is present [VERIFIED-LIVE]: TPAMI → `IEEE Trans. Pattern Anal. Mach. Intell.`, CACM → `Commun. ACM`. Physics Letters B → `Physics Letters B` (unabbreviated), so this field is not always an abbreviation.
- Licensing: "almost none of the metadata is subject to copyright, and you may use it for any purpose"; abstracts may be copyrighted [VERIFIED-DOCS https://www.crossref.org/documentation/retrieve-metadata/rest-api/].

### 3.2 arXiv API

`export.arxiv.org/api/query?id_list=1207.7214,1506.01497,1512.03385` [VERIFIED-LIVE]:

```
http://arxiv.org/abs/1512.03385v1 | Deep Residual Learning for Image Recogni | jref= None | doi= None
http://arxiv.org/abs/1506.01497v3 | Faster R-CNN: Towards Real-Time Object D | jref= None | doi= None
http://arxiv.org/abs/1207.7214v2 | Observation of a new particle in the sea | jref= Phys.Lett. B716 (2012) 1-29 | doi= 10.1016/j.physletb.2012.08.020
```

- `<arxiv:doi>` and `<arxiv:journal_ref>` are **author-supplied and often missing**. Faster R-CNN has neither, despite its TPAMI 2017 version, so their absence is *not* evidence against a link.
- Results came back in a different order than `id_list`, so match entries on `<id>` and never rely on position.
- The first call got HTTP **429 "Rate exceeded"** [VERIFIED-LIVE]. CiteProof needs a rate limiter and a cache.

### 3.3 DataCite (arXiv DOIs 10.48550/…)

- `10.48550/arxiv.1207.7214` (resourceTypeGeneral `Text`) carries `relatedIdentifiers: [{"relationType":"IsVersionOf","relatedIdentifier":"10.1016/j.physletb.2012.08.020"}]`.
- `10.48550/arxiv.1706.03762` and `…1512.03385` (`Preprint`) have empty `relatedIdentifiers` [VERIFIED-LIVE]. DataCite therefore mirrors arXiv's doi field and adds nothing beyond it.
- Query `relatedIdentifiers.relationType:IsVersionOf` matched 10,750,985 DOIs. The top hits are Zenodo version DOIs → concept DOIs [VERIFIED-LIVE]. **Zenodo version DOI vs concept DOI of the same record should be treated as `confirmed_duplicate` (same work, different version pointer)**, not as "related".
- DataCite 4.6 relation types include `IsVersionOf`, `HasVersion`, `IsNewVersionOf`, `IsPreviousVersionOf`, `IsIdenticalTo`, `IsVariantFormOf`, `IsOriginalFormOf`, `IsPublishedIn`, `IsTranslationOf` and 29 others [VERIFIED-DOCS https://datacite-metadata-schema.readthedocs.io/en/4.6/appendices/appendix-1/relationType/].

### 3.4 DBLP

- The `dblp.org/search/publ/api`, `dblp.uni-trier.de` and `dblp.dagstuhl.de` endpoints and `dblp.org/rec/*.xml` all returned an **Anubis proof-of-work bot challenge (HTTP 202 HTML)** today, both with a custom UA and with curl's default UA [VERIFIED-LIVE].
- **`https://sparql.dblp.org/sparql` worked** [VERIFIED-LIVE]. CiteProof should support either SPARQL or offline use of the dblp XML/RDF dump (dblp data is CC0 [UNVERIFIED today; site blocked]).
- CoRR record `journals/corr/HeZRS15`: `type = dblp:Informal`, `publishedIn = CoRR`, `publishedInJournalVolume = abs/1512.03385`, `doi = 10.48550/ARXIV.1512.03385`, `bibtexType = bibtex#Article`, `authoredBy = dblp pid URIs`, `omid = …` [VERIFIED-LIVE]. **DBLP does not link the CoRR record to its CVPR version.** The link has to be inferred from an identical title plus identical author pid set.
- Faster R-CNN in DBLP SPARQL [VERIFIED-LIVE]:
  ```
  conf/nips/RenHGS15    Inproceedings  NIPS   2015  (no DOI)
  journals/corr/RenHG015 Article       CoRR   2015  10.48550/ARXIV.1506.01497
  journals/pami/RenHG017 Article       IEEE Trans. Pattern Anal. Mach. Intell. 2017  10.1109/TPAMI.2016.2577031
  ```
  The three have **identical titles and identical author lists**. This is the canonical evidence pattern for `preprint_of` + `extended_version`, and confirms that title+author similarity alone would wrongly call them duplicates.
- dblp **person ids** (`pid/34/7659`) give disambiguated author identity. Equal pid sets are strong evidence for "same author group", which is a requirement for the related classes.

### 3.5 OpenAlex

- `works/doi:10.1016/j.physletb.2012.08.020` → one Work, `W1858542512`, with `ids.arxiv = https://arxiv.org/abs/1207.7214`. Its 70 `locations` carry `version` ∈ {`publishedVersion`, `acceptedVersion`, `submittedVersion`}; the arXiv location is `submittedVersion` [VERIFIED-LIVE].
- `filter=ids.arxiv:1706.03762` → one Work (`conference-paper`, DOI 10.48550/arxiv.1706.03762, locations "neural information processing systems" + arXiv) [VERIFIED-LIVE].
- **OpenAlex merges preprint and published versions into one Work.** CiteProof must not take "same OpenAlex ID" as `confirmed_duplicate`. It means "same work"; the locations' `version` then decides between `preprint_of` and a true duplicate. The two cited records are duplicates only if they map to the same *location* (same DOI or landing URL).
- Today's response carried `meta.notice`: "No API key, so this request shares one free daily budget ($0.10) with everyone on your network's IP address…" [VERIFIED-LIVE]. CiteProof must support an OpenAlex API key and treat OpenAlex as optional.

### 3.6 Deterministic decision procedure for a candidate pair (A,B)

1. Resolve the identifiers. Normalize the DOI (strip the resolver, lowercase). Normalize arXiv to the base id without version, accepting the forms `arXiv:XXXX.XXXXX`, `10.48550/arXiv.X`, and CoRR `abs/X`.
2. Same DOI → **confirmed**. A Zenodo concept DOI linked to a version DOI → **confirmed** (note "version DOI").
3. A Crossref/DataCite `is-identical-to` relation between their DOIs → **confirmed**.
4. A relation `is-preprint-of`/`IsVersionOf` linking their DOIs, **or** arXiv `<arxiv:doi>` = the other's DOI, **or** OpenAlex returns one Work whose locations contain both (one `submittedVersion`) → **related:preprint_of**, with that evidence.
5. Crossref `update-to` from one to the other → **related:erratum/retraction**.
6. No registry evidence: apply the heuristic rules in §2.5, then the cannot-links, then FS.

Each decision stores `(rule_id, inputs, snapshot_id)`. The evidence snapshot makes the result reproducible offline.

---

## 4. Venue abbreviation resources: which can be vendored?

| Resource | License / terms | Vendor? | Notes |
|---|---|---|---|
| **JabRef abbrv.jabref.org** (GitHub `JabRef/abbrv.jabref.org`) | **CC0-1.0** per GitHub license API and `LICENSE.md` [VERIFIED-LIVE]. Last pushed 2026-12-01. | **Yes**, with a provenance caveat. | 20 CSVs. `general` has 1900 lines and `ieee` 279; the 7 lists I downloaded total 51,632 lines [VERIFIED-LIVE]. Format: `"Full","Abbrev"[, "shortest", "frequency"]`. **Caveat:** `journals/README.md` says some lists are *generated from third-party sources*, namely MathSciNet ("From MathSciNet … generated by update_mathscinet.py"), UBC Library, the AEA website, and Medline/Entrez [VERIFIED-LIVE]. CC0 from JabRef cannot waive third-party rights. A conservative choice is to vendor `general`, `ieee`, `acs` and the other contributor-maintained lists, and to fetch `mathematics`/`ubc` at user request. Record the commit SHA in the evidence snapshot. |
| **NLM Catalog `J_Medline.txt`** (`ftp.ncbi.nlm.nih.gov/pubmed/J_Medline.txt`) | US government work: "not subject to copyright protection in the United States … may be freely used or reproduced" [VERIFIED-DOCS https://www.nlm.nih.gov/web_policies.html]. | **Yes** (attribute NLM; note the non-US caveat). | 38,143 journals, 9.1 MB, with fields `JournalTitle`, `MedAbbr`, `IsoAbbr`, `ISSN (Print)`, `ISSN (Online)` and `NlmId` [VERIFIED-LIVE]. Biomedicine only. |
| **ISSN LTWA** (List of Title Word Abbreviations, the basis of ISO 4) | **No license statement found.** `issn.org/services/online-services/access-to-the-ltwa/` returned 403 to curl and to a browser-like HTTP client, and `portal.issn.org/ltwa` returned an Anubis challenge. Web searches turned up no CC or open-data statement [VERIFIED-LIVE that it is unavailable]. | **No** (unclear terms). Instead, offer `citeproof fetch-ltwa`, which downloads the file into the user cache and records its SHA-256. | A CSV is directly downloadable: `wp-content/uploads/2021/07/ltwa_20210702.csv` (56,136 lines, `"WORDS";"ABBREVIATIONS";"LANGUAGES"`, `n.a.` = not abbreviated) and `wp-content/uploads/2024/02/ltwa_20240226.csv` (HTTP 200, 1.47 MB) [VERIFIED-LIVE]. ISO 4 itself is a paid ISO standard. |
| **Crossref `short-container-title`** | Metadata "may be used for any purpose" [VERIFIED-DOCS]. | Runtime lookup per DOI (cache it in the snapshot). | Not always abbreviated (e.g. Physics Letters B) [VERIFIED-LIVE]. |
| **DBLP venue names** (`publishedIn`, streams) | dblp data CC0 [UNVERIFIED today; dblp.org blocked by Anubis]. | Likely yes (CS only). | `publishedIn` gives the short venue ("CVPR", "NIPS", "IEEE Trans. Pattern Anal. Mach. Intell.") [VERIFIED-LIVE via SPARQL]. The stream URI (`streams/journals/corr`) is a stable venue id. |

Design: create a `venues/` data package holding a CSV per source plus a `SOURCES.toml` (URL, license, retrieval date, SHA-256). Matching key: `norm_title(full)` → set of abbreviations. Use ISO-4 matching *only as a rule check*: `abbrev(title)` via the LTWA, when the user has fetched it, compared against what the user wrote.

---

## 5. Canonical entry selection and field-level consolidation

### 5.1 Canonical record within a duplicate cluster (deterministic total order)

Pick the record maximizing this tuple (lexicographic):

1. **Most-cited key in the .tex sources** (count of `\cite` occurrences). This minimizes migration edits and keeps the author's preferred key. *Configurable; the default is on.*
2. Has a DOI that **resolves and verifies** against the registry (status from the verification stage).
3. Is the published version (not a preprint). This only matters within confirmed duplicates; preprint/published pairs are never merged.
4. Field completeness score: count of non-empty fields among {author, title, year, venue, volume, number, pages, doi, publisher}.
5. Earliest occurrence in the `.bib` file (file order, then line).
6. Lexicographically smallest key, as the final tie-break.

### 5.2 Field-level consolidation policy

| Field | Policy |
|---|---|
| doi | Within a confirmed cluster, all DOIs are equal by construction. Write the normalized lowercase form with no resolver prefix, unless the style requires otherwise. |
| title | Use the registry (evidence) value if verified. Otherwise keep the canonical record's value. **Preserve the user's brace protection** (`{BERT}`), re-applying braces to the same tokens when adopting the registry title. |
| author | Prefer the longest list with no `others`. If lists differ beyond initials or diacritics, keep the canonical list and emit an `author-mismatch` finding instead of auto-merging. |
| year | Equal by construction (cannot-link ±1). If they differ by 1, use the verified registry year (Crossref `issued`) and record both. |
| pages | Normalize `--`. If one record is empty, fill from the other. If both are present and differ, keep the verified value and report the other. |
| volume, number, publisher, isbn, issn | Fill empty fields from other members; on conflict, keep the canonical value and report. |
| url, eprint, note, keywords, abstract, file | Union with no data loss: keep the canonical value. If others differ, preserve them in `x-citeproof-merged-<field>` *only if* the user opts in; otherwise just list them in the report. |
| Custom/unknown fields | Never drop. Carry them from the canonical record. Other members' unique custom fields are carried over with a report entry. |

Every adopted value carries provenance in the report: `{field, value, source: "entry:<key>" | "crossref:<doi>@<snapshot>", rule}`.

### 5.3 Citation-key migration map (output artifact)

```json
{
  "citeproof_version": "0.x", "config_hash": "sha256:…", "snapshot": "2026-12-11T…",
  "migrations": [
    {"from": "HeZRS16", "to": "he2016deep", "class": "confirmed_duplicate",
     "evidence": ["same DOI 10.1109/cvpr.2016.90"], "cluster": ["HeZRS16", "he2016deep"]}
  ]
}
```

Rules:
- `to` must be the canonical key and must exist in the output .bib.
- Chains are flattened (A→B, B→C ⇒ A→C), and cycles are a hard error.
- Removed .bib entries can optionally be kept as `@comment{citeproof: HeZRS16 -> he2016deep}`, or as biblatex `ids = {HeZRS16}` on the canonical entry. biblatex's `ids` field gives alias keys, so old `\cite{HeZRS16}` still works even without rewriting the .tex [UNVERIFIED at the time of writing; check the biblatex manual §2.2.3 "Special fields"]. That gives a zero-edit migration option for biblatex users.
- Also rewrite the keys inside the .bib itself: `crossref`, `xref`, `xdata`, `related`, `ids` and `set` fields.

---

## 6. Safe LaTeX citation-key migration (prototype, run)

### 6.1 pylatexenc evaluation

- Version **2.11** (MIT, 2026-07-25; pure Python wheel). A **3.0b2** pre-release exists (2026-07-28) [VERIFIED-LIVE PyPI].
- `LatexWalker(...).get_latex_nodes()` gives every node `pos` and `len`. These are **offsets into the Python `str`, i.e. code points, not bytes**: in a UTF-8 file containing "Résumé —", the node offsets matched `src[pos:pos+len]` of the decoded string [VERIFIED-LIVE]. For byte-exact edits, decode with `errors="surrogateescape"`, edit the str, and re-encode the same way. Invalid UTF-8 bytes (`\xff\xfe`, a Latin-1 `\xe9`) round-trip unchanged [VERIFIED-LIVE].
- A macro node's `len` **includes trailing whitespace** (`'\\cite '` len 6) [VERIFIED-LIVE]. Scan arguments starting from `pos+len`, skipping spaces, one newline and `%` comments.
- The default context knows natbib macros (`cite`, `citep`, `citet`, … with argspec `*[[{`), but **not biblatex** (`\parencite`, `\textcite`, `\autocite`, `\cites`) and **not `\nocite`**. Unknown macros become argument-less macro nodes followed by sibling group nodes [VERIFIED-LIVE].
- Comments become `LatexCommentNode`s; `\verb|…|` and the `verbatim` environment are opaque [VERIFIED-LIVE]. **`lstlisting`, `minted` and `comment` are parsed as normal LaTeX by default**, so a `\cite` inside them would be rewritten [VERIFIED-LIVE].
- **Bug in 2.11:** `VerbatimArgsParser(verbatim_arg_type='verbatim-environment')` does `w.s.find(r'\end{verbatim}', pos)`, a **hard-coded environment name** (`macrospec/_argparsers.py` line 434) [VERIFIED-LIVE source]. When it is registered for `lstlisting`, it swallowed text up to the next `\end{verbatim}`; that silently dropped edits (13 → 9) and, on large inputs, raised `RecursionError`. 3.0b2 uses `r'\end{'+self.verbatim_environment_name+r'}'` (fixed) [VERIFIED-LIVE source of the 3.0b2 wheel]. The prototype subclasses the parser (`EnvVerbatimParser`) to search for the environment's own `\end{name}`.
- Unbounded multicite argument lists (`\cites(pre)(post)[a][b]{k1}[c][d]{k2}…`) cannot be expressed as a fixed pylatexenc argspec. The prototype therefore registers every cite macro with **empty args** and scans the arguments by hand. Nested cites in optional arguments (`\citep[see also \citealp{X}]{Y}`) are then found naturally as separate macro nodes.

### 6.2 Design

1. Read the file as bytes and decode as UTF-8 with surrogateescape.
2. Walk with a context db that (a) makes `verbatim*`, `Verbatim`, `BVerbatim`, `LVerbatim`, `lstlisting`, `minted`, `comment` and `filecontents` opaque, (b) makes `\verb`, `\lstinline`, `\mintinline` and `\Verb` opaque, and (c) declares the cite macros argument-less.
3. For each macro node whose name is in the **signature table** (`std`: `[*][opt][opt]{keys}`; `multi`; `vol`: `[pre]{volume}[pages]{key}`; `field`: `[..][..]{key}[fmt]{field}`; `alias`: `\defcitealias{key}{text}`), scan the arguments with a brace-aware matcher. TeX semantics apply: `]` inside `{}` does not close an optional argument, and a blank line ends argument scanning.
4. Inside the key braces, split on commas while skipping whitespace and `%…\n` comments. Rewrite only the **core key span**, so surrounding spacing and comments survive.
5. Apply the edits in reverse order. Assert there are no overlaps, then assert that **all text outside edit spans is identical** (piecewise comparison).
6. Scan errors (unterminated brace, missing `{`) are **reported, never guessed at**, and the file is left unchanged at that site.

The complete code (`code/migrate.py`, run as shown):

```python
"""Byte-preserving LaTeX citation-key migration (CiteProof research prototype).

pylatexenc's LatexWalker is used ONLY to locate macro tokens that are not inside
comments or verbatim-like environments / \\verb.  Argument scanning of cite
macros is done by a small hand-written scanner so that multicite commands
(\\cites(..)(..)[..]{..}[..]{..}) and odd spacing/comments are handled, and
so every edit is a (start, end, replacement) on exact source offsets.
"""
from __future__ import annotations
import re, sys, difflib
from pylatexenc.latexwalker import (LatexWalker, LatexMacroNode, LatexEnvironmentNode,
                                    LatexGroupNode, LatexMathNode, get_default_latex_context_db)
from pylatexenc.macrospec import EnvironmentSpec, MacroSpec, VerbatimArgsParser

# ---- cite-command signature table (configurable; users may add their own macros)
STD = "std"      # [*] [opt] [opt] {keys}
MULTI = "multi"  # [*] (pre)(post) then repeated [opt][opt]{keys}
VOL = "vol"      # [prenote]{volume}[pages]{key}
FIELD = "field"  # [pre][post]{key}[format]{field}
ALIAS = "alias"  # {key}{text}          (\defcitealias)
natbib = ["cite", "citet", "citep", "citealt", "citealp", "citeauthor", "citefullauthor", "citeyear",
          "citeyearpar", "citenum", "Citet", "Citep", "Citealt", "Citealp", "Citeauthor",
          "citetalias", "citepalias", "nocite"]
biblatex = ["Cite", "parencite", "Parencite", "footcite", "footcitetext", "textcite", "Textcite",
            "smartcite", "Smartcite", "supercite", "autocite", "Autocite", "citetitle", "Citetitle",
            "citedate", "citeurl", "citeyear", "fullcite", "footfullcite", "nocite", "notecite",
            "Notecite", "pnotecite", "Pnotecite", "fnotecite"]
multi = ["cites", "Cites", "parencites", "Parencites", "footcites", "footcitetexts", "smartcites",
         "Smartcites", "textcites", "Textcites", "supercites", "autocites", "Autocites"]
vol = ["volcite", "Volcite", "pvolcite", "Pvolcite", "fvolcite", "ftvolcite", "svolcite", "Svolcite",
       "tvolcite", "Tvolcite", "avolcite", "Avolcite"]
CITE = {**{m: STD for m in natbib + biblatex + ["bibentry", "nobibentry"]},
        **{m: MULTI for m in multi}, **{m: VOL for m in vol},
        **{m: FIELD for m in ["citefield", "citelist", "citename"]}, "defcitealias": ALIAS}

VERBATIM_ENVS = ["verbatim", "verbatim*", "Verbatim", "Verbatim*", "BVerbatim", "LVerbatim", "lstlisting",
                 "minted", "comment", "filecontents", "filecontents*"]
VERB_MACROS = ["verb", "lstinline", "mintinline", "Verb"]   # NB: \verb* handled by pylatexenc

class EnvVerbatimParser(VerbatimArgsParser):
    """pylatexenc 2.11's VerbatimArgsParser('verbatim-environment') hard-codes
    w.s.find(r'\\end{verbatim}') -- wrong for lstlisting/minted/comment. Search for
    the environment's own \\end{name} instead (this is what LaTeX itself does)."""
    def __init__(self, envname):
        super().__init__(verbatim_arg_type="verbatim-environment"); self.envname = envname
    def parse_args(self, w, pos, parsing_state=None):
        from pylatexenc import latexwalker
        from pylatexenc.macrospec import ParsedVerbatimArgs
        end = w.s.find("\\end{%s}" % self.envname, pos)
        if end == -1:
            raise latexwalker.LatexWalkerParseError(s=w.s, pos=pos, msg="no \\end{%s}" % self.envname)
        node = w.make_node(latexwalker.LatexCharsNode, parsing_state=parsing_state,
                           chars=w.s[pos:end], pos=pos, len=end - pos)
        return (ParsedVerbatimArgs(verbatim_chars_node=node), pos, end - pos)

def make_db():
    db = get_default_latex_context_db()
    db.add_context_category("citeproof-verbatim", prepend=True,
        environments=[EnvironmentSpec(e, args_parser=EnvVerbatimParser(e))
                      for e in VERBATIM_ENVS],
        macros=[MacroSpec(m, args_parser=VerbatimArgsParser(verbatim_arg_type="verb-macro")) for m in VERB_MACROS])
    # Strip pylatexenc's arg specs for cite macros: we scan args ourselves.
    db.add_context_category("citeproof-cite", prepend=True, macros=[MacroSpec(m, "") for m in CITE])
    return db

# ---- low-level scanner -----------------------------------------------------------
class ScanError(Exception): pass

def skip_space(s, i):
    """Skip spaces, a single newline and %-comments (TeX: no \\par i.e. no blank line)."""
    nl = 0
    while i < len(s):
        c = s[i]
        if c in " \t": i += 1
        elif c in "\r\n":
            nl += 1
            if nl > 1: break           # blank line = \par ends argument scanning
            i += 2 if s.startswith("\r\n", i) else 1
        elif c == "%":
            j = s.find("\n", i); i = len(s) if j < 0 else j + 1; nl = 0
        else: break
    return i

def match_delim(s, i, open_, close):
    """s[i]==open_; return index after matching close. Braces nest; [ ] / ( ) end at first close at brace depth 0."""
    assert s[i] == open_
    depth, j = 0, i + 1
    while j < len(s):
        c = s[j]
        if c == "\\": j += 2; continue
        if c == "%":
            k = s.find("\n", j); j = len(s) if k < 0 else k + 1; continue
        if c == "{": depth += 1
        elif c == "}":
            if depth == 0:
                if open_ == "{": return j + 1
                raise ScanError(f"unbalanced }} at {j}")
            depth -= 1
        elif c == close and depth == 0 and open_ != "{": return j + 1
        j += 1
    raise ScanError(f"unterminated {open_} at {i}")

def opt(s, i, ch="[", close="]"):
    j = skip_space(s, i)
    if j < len(s) and s[j] == ch: return True, match_delim(s, j, ch, close)
    return False, i

def mandatory(s, i):
    j = skip_space(s, i)
    if j >= len(s) or s[j] != "{": raise ScanError(f"expected {{ at {j}")
    return j, match_delim(s, j, "{", "}")       # (open-brace index, end index)

KEYSEG = re.compile(r"[^\s,%{}]+")
def key_edits(s, lb, rb, mapping, hits):
    """Keys live in s[lb+1 : rb-1]; split on commas, skip whitespace & comments, rewrite cores."""
    edits, j, end = [], lb + 1, rb - 1
    while j < end:
        j = skip_space(s, j)
        if j >= end: break
        if s[j] == ",": j += 1; continue
        m = KEYSEG.match(s, j, end)
        if not m: raise ScanError(f"unexpected char {s[j]!r} in key list at {j}")
        key = m.group()
        if key in mapping:
            edits.append((m.start(), m.end(), mapping[key])); hits.append(key)
        j = m.end()
    return edits

def scan_cite(s, node, kind, mapping, hits):
    i = node.pos + node.len           # just after \macroname (node has no args: see make_db)
    edits = []
    j = skip_space(s, i)
    if j < len(s) and s[j] == "*": i = j + 1
    if kind == STD:
        for _ in range(2):
            ok, i = opt(s, i)
            if not ok: break
        lb, i = mandatory(s, i); edits += key_edits(s, lb, i, mapping, hits)
    elif kind == MULTI:
        for _ in range(2):
            ok, i = opt(s, i, "(", ")")
            if not ok: break
        n = 0
        while True:
            k = i
            for _ in range(2):
                ok, k = opt(s, k)
                if not ok: break
            j = skip_space(s, k)
            if j < len(s) and s[j] == "{":
                lb, i = mandatory(s, k); edits += key_edits(s, lb, i, mapping, hits); n += 1
            else: break
        if n == 0: raise ScanError("multicite without keys")
    elif kind == VOL:
        _, i = opt(s, i); _, i = mandatory(s, i); _, i = opt(s, i)
        lb, i = mandatory(s, i); edits += key_edits(s, lb, i, mapping, hits)
    elif kind == FIELD:
        for _ in range(2):
            ok, i = opt(s, i)
            if not ok: break
        lb, i = mandatory(s, i); edits += key_edits(s, lb, i, mapping, hits)
    elif kind == ALIAS:
        lb, i = mandatory(s, i); edits += key_edits(s, lb, i, mapping, hits)
    return edits

def iter_macros(nodes):
    for n in nodes or []:
        if n is None: continue
        if isinstance(n, LatexMacroNode):
            yield n
            if n.nodeargd and n.nodeargd.argnlist: yield from iter_macros(n.nodeargd.argnlist)
        elif isinstance(n, LatexEnvironmentNode):
            if n.environmentname in VERBATIM_ENVS: continue
            if n.nodeargd and n.nodeargd.argnlist: yield from iter_macros(n.nodeargd.argnlist)
            yield from iter_macros(n.nodelist)
        elif isinstance(n, (LatexGroupNode, LatexMathNode)):
            yield from iter_macros(n.nodelist)

def migrate(src: str, mapping: dict[str, str]):
    w = LatexWalker(src, latex_context=make_db(), tolerant_parsing=True)
    nodes, _, _ = w.get_latex_nodes()
    edits, hits, problems = [], [], []
    for n in iter_macros(nodes):
        kind = CITE.get(n.macroname)
        if not kind: continue
        try: edits += scan_cite(src, n, kind, mapping, hits)
        except ScanError as e:
            line = src.count("\n", 0, n.pos) + 1
            problems.append(f"line {line}: \\{n.macroname}: {e}")
    edits.sort()
    for a, b in zip(edits, edits[1:]):
        if a[1] > b[0]: raise RuntimeError(f"overlapping edits {a} {b}")
    out = src
    for a, b, rep in reversed(edits):
        out = out[:a] + rep + out[b:]
    return out, edits, hits, problems

def migrate_file(path_in, path_out, mapping):
    raw = open(path_in, "rb").read()
    src = raw.decode("utf-8", errors="surrogateescape")      # invalid bytes round-trip unchanged
    out, edits, hits, problems = migrate(src, mapping)
    new = out.encode("utf-8", errors="surrogateescape")
    # Invariant check: everything outside edit spans is byte-identical
    pieces, last = [], 0
    for a, b, rep in edits: pieces.append(src[last:a]); last = b
    pieces.append(src[last:])
    rebuilt_pieces, last2 = [], 0
    off = 0
    for a, b, rep in edits:
        rebuilt_pieces.append(out[last2:a + off]); last2 = a + off + len(rep); off += len(rep) - (b - a)
    rebuilt_pieces.append(out[last2:])
    assert pieces == rebuilt_pieces, "non-edit bytes changed!"
    open(path_out, "wb").write(new)
    return raw, new, edits, hits, problems

if __name__ == "__main__":
    mapping = {"HeZRS16": "he2016deep", "He2015resnet": "he2015deep_arxiv", "beethovenL": "vanbeethoven"}
    raw, new, edits, hits, problems = migrate_file(sys.argv[1], sys.argv[2], mapping)
    print(f"edits={len(edits)} keys_rewritten={sorted(set(hits))} count={len(hits)}")
    print("problems:", problems)
    sys.stdout.writelines(difflib.unified_diff(raw.decode("utf-8", "surrogateescape").splitlines(True),
                          new.decode("utf-8", "surrogateescape").splitlines(True), "before.tex", "after.tex", n=0))
```

### 6.3 Before/after on the sample

Input `code/sample.tex`:

```latex
\documentclass{article}
\usepackage[numbers]{natbib}
% Old key in a comment: \cite{he2016deep} must NOT change
\begin{document}
Résumé — ResNets \cite{he2016deep} and \citep[see][p.~3]{HeZRS16, ren2015faster}.
\citet*{HeZRS16} showed\footnote{Also \citealp{He2015resnet}.} that
\parencite[42]{HeZRS16} \textcite{vanbeethoven} \autocite[cf.][]{HeZRS16}.
\cites(pre)(post)[a][b]{HeZRS16}[c][d]{beethovenL} and \Citeauthor{HeZRS16}.
Inline \verb|\cite{HeZRS16}| stays. % trailing \citep{HeZRS16}
\begin{verbatim}
\cite{HeZRS16}
\end{verbatim}
\nocite{HeZRS16,atlas2012}\nocite{*}
\cite{HeZRS16,%
      he2016deep}
\cite {HeZRS16x} \cite{ HeZRS16 }
\begin{lstlisting}
\cite{HeZRS16}
\end{lstlisting}
\citep[see also \citealp{HeZRS16}]{ren2015faster} \parencite*{HeZRS16}
\volcite[pre]{2}[45]{HeZRS16} \defcitealias{HeZRS16}{Paper~I}
\begin{minted}{latex}
\cite{HeZRS16}
\end{minted}
\lstinline|\cite{HeZRS16}| \textcite{x,  He2015resnet ,y}
\bibliography{refs}
\end{document}
```

Mapping `{"HeZRS16": "he2016deep", "He2015resnet": "he2015deep_arxiv", "beethovenL": "vanbeethoven"}`. Diff (unified, 0 context):

```diff
--- before.tex
+++ after.tex
@@ -5,4 +5,4 @@
-Résumé — ResNets \cite{he2016deep} and \citep[see][p.~3]{HeZRS16, ren2015faster}.
-\citet*{HeZRS16} showed\footnote{Also \citealp{He2015resnet}.} that
-\parencite[42]{HeZRS16} \textcite{vanbeethoven} \autocite[cf.][]{HeZRS16}.
-\cites(pre)(post)[a][b]{HeZRS16}[c][d]{beethovenL} and \Citeauthor{HeZRS16}.
+Résumé — ResNets \cite{he2016deep} and \citep[see][p.~3]{he2016deep, ren2015faster}.
+\citet*{he2016deep} showed\footnote{Also \citealp{he2015deep_arxiv}.} that
+\parencite[42]{he2016deep} \textcite{vanbeethoven} \autocite[cf.][]{he2016deep}.
+\cites(pre)(post)[a][b]{he2016deep}[c][d]{vanbeethoven} and \Citeauthor{he2016deep}.
@@ -13,2 +13,2 @@
-\nocite{HeZRS16,atlas2012}\nocite{*}
-\cite{HeZRS16,%
+\nocite{he2016deep,atlas2012}\nocite{*}
+\cite{he2016deep,%
@@ -16 +16 @@
-\cite {HeZRS16x} \cite{ HeZRS16 }
+\cite {HeZRS16x} \cite{ he2016deep }
@@ -20,2 +20,2 @@
-\citep[see also \citealp{HeZRS16}]{ren2015faster} \parencite*{HeZRS16}
-\volcite[pre]{2}[45]{HeZRS16} \defcitealias{HeZRS16}{Paper~I}
+\citep[see also \citealp{he2016deep}]{ren2015faster} \parencite*{he2016deep}
+\volcite[pre]{2}[45]{he2016deep} \defcitealias{he2016deep}{Paper~I}
@@ -25 +25 @@
-\lstinline|\cite{HeZRS16}| \textcite{x,  He2015resnet ,y}
+\lstinline|\cite{HeZRS16}| \textcite{x,  he2015deep_arxiv ,y}
```

The following were left untouched as intended: the comment on line 3, the trailing `% \citep{HeZRS16}`, `\verb|…|`, `verbatim`, `lstlisting`, `minted`, `\lstinline|…|`, `\cite {HeZRS16x}` (a different key), and `\nocite{*}`.

### 6.4 Byte-exactness and edge cases (measured; `code/bytetest.py`)

```
CRLF edits 14 problems [] CRLF count before/after 28 28 invalid bytes kept True last cite rewritten True
no-op identical: True 0937791a62cc50ef 0937791a62cc50ef
'\\cite{a' -> '\\cite{a' ['line 1: \\cite: unterminated { at 5']
'\\cite' -> '\\cite' ['line 1: \\cite: expected { at 5']
'\\cite\n\n{a}' -> '\\cite\n\n{a}' ['line 1: \\cite: expected { at 6']
'\\cites{a}{b}[p]{c}' -> '\\cites{A}{B}[p]{C}' []
'\\citep[x]{a}' -> '\\citep[x]{A}' []
'\\iffalse \\cite{a} \\fi' -> '\\iffalse \\cite{A} \\fi' []
'\\verb+\\cite{a}+ \\cite{a}' -> '\\verb+\\cite{a}+ \\cite{A}' []
'\\newcommand{\\mycite}[1]{\\cite{#1}} \\mycite{a}' -> '\\newcommand{\\mycite}[1]{\\cite{#1}} \\mycite{a}' []
'\\cite[{]}]{a}' -> '\\cite[{]}]{A}' []
332000 chars, 5200 edits, 1.59s
```

- CRLF line endings are preserved: 28 CRLFs before and after.
- Invalid bytes are preserved.
- With an empty mapping the output is byte-identical to the input (equal SHA-256).
- Throughput: 332,000 characters with 5,200 edits took about 1.6–1.8 s in pure Python. That is fine for theses.

Limitations and policies:

- `\iffalse … \fi` content is still rewritten. This is harmless, since it is a key rename.
- **User-defined wrappers** such as `\newcommand\mycite[1]{\cite{#1}}` are *not* detected. CiteProof should parse `\newcommand`/`\DeclareCiteCommand` definitions or accept a config list (`cite_macros = {mycite = "std"}`). It should warn when an unknown macro whose name contains `cite` is seen.
- `\input`/`\include`/`\subfile`: migrate each file separately, following the same file graph as the analysis stage.
- Catcode changes (`\makeatletter`, custom verbatim via `fancyvrb` `\DefineVerbatimEnvironment`, `\lstnewenvironment`) are invisible to pylatexenc. Read those definitions and add them to `VERBATIM_ENVS`.
- After a merge, a cite can contain the same key twice (`\cite{he2016deep,HeZRS16}` → `\cite{he2016deep,he2016deep}`). Report it, and offer an opt-in fix that drops the second key together with its preceding comma.
- `.aux`/`.bbl` are build artifacts and must be regenerated, not edited.

---

## 7. Implementation checklist for CiteProof

1. Pin `rapidfuzz==3.14.7`, `bibtexparser==2.1.0` and `pylatexenc==2.11` (with the `EnvVerbatimParser` workaround), or move to 3.0 once it is stable. Pin `pybtex==0.26.1` only if needed elsewhere.
2. Normalizers: `norm_title`, `norm_doi`, `norm_arxiv` and `name_key` (+ alternate keys), each covered by golden-output tests.
3. Linkage: identifier rules → registry relation evidence → heuristic related-rules → cannot-links → integer FS. The m/u table, thresholds and rule order live in a versioned config whose hash goes into every report.
4. Clustering: greedy constrained union-find with a refusal log, plus an optional `--strict` clique mode.
5. Evidence snapshot: cache every Crossref, DataCite, arXiv, DBLP-SPARQL and OpenAlex response by request URL and SHA-256. Offline reruns then reproduce byte-identical reports.
6. Rate limits observed today: arXiv 429 on the first burst; DBLP HTML endpoints behind Anubis (use SPARQL or the dump); OpenAlex has a shared no-key budget (support a key).
7. Venue data: vendor the JabRef CC0 lists (excluding the third-party-derived ones) and NLM J_Medline. LTWA is user-fetched only.
8. Key migration emits `migration-map.json`, plus a patch/diff preview by default, and writes files only with `--write`.

## Appendix A: full linkage prototype (`code/linkage.py`, run above)

```python
"""Deterministic bibliography record linkage prototype (CiteProof research).

No learning: Fellegi-Sunter with *configured* m/u, converted once to integer
milli-bit weights so summation is exact and platform-independent.
"""
from __future__ import annotations
import math, re, sys, unicodedata, json, itertools
from dataclasses import dataclass, field
import bibtexparser
from bibtexparser.middlewares.names import parse_single_name_into_parts, split_multiple_persons_names
from pylatexenc.latex2text import LatexNodes2Text
from rapidfuzz import fuzz
from rapidfuzz.distance import JaroWinkler

L2T = LatexNodes2Text(math_mode="verbatim", strict_latex_spaces=True)

# ---------------------------------------------------------------- normalisation
def fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return s.casefold()

def norm_title(s: str) -> str:
    s = fold(L2T.latex_to_text(s))
    s = re.sub(r"[‐-―\-/]", " ", s)
    s = re.sub(r"[^\w\s]", " ", s)
    return " ".join(s.split())

ERRATUM_RE = re.compile(r"^(erratum|corrigendum|correction|addendum|retraction( note)?|retracted|expression of concern)\b[\s:to]*", re.I)

def norm_doi(d: str | None) -> str | None:
    if not d: return None
    d = d.strip()
    d = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:\s*)", "", d, flags=re.I)
    return d.lower() if d.startswith("10.") else None

ARXIV_NEW = re.compile(r"(?:arxiv[:./]\s*)?(\d{4}\.\d{4,5})(v\d+)?", re.I)
ARXIV_OLD = re.compile(r"(?:arxiv[:./]\s*)?([a-z\-]+(?:\.[A-Z]{2})?/\d{7})(v\d+)?", re.I)
def norm_arxiv(*vals) -> str | None:
    for v in vals:
        if not v: continue
        m = ARXIV_NEW.search(v) or ARXIV_OLD.search(v)
        if m: return m.group(1).lower()
    return None

def parse_authors(raw: str | None):
    """-> tuple of (family_key, first_initial) ; 'others' -> marker."""
    if not raw: return (), False
    out, etal = [], False
    for name in split_multiple_persons_names(raw):
        if name.strip().lower() == "others":
            etal = True; continue
        p = parse_single_name_into_parts(name)
        fam = norm_title(" ".join(p.von + p.last))     # particles folded INTO family key
        fam = fam.replace(" ", "")                       # 'van beethoven' == 'vanbeethoven'
        first = norm_title(" ".join(p.first))
        out.append((fam, first[:1]))
    return tuple(out), etal

# ---------------------------------------------------------------- records
PREPRINT_VENUES = {"corr", "arxiv", "biorxiv", "medrxiv", "ssrn", "osf preprints", "techrxiv", "chemrxiv"}
@dataclass(frozen=True)
class Rec:
    key: str; etype: str; title: str; title_raw: str; authors: tuple; etal: bool
    year: int | None; doi: str | None; arxiv: str | None; venue: str; pages: str | None
    @property
    def is_preprint(self):
        return (self.doi or "").startswith("10.48550/") or self.venue in PREPRINT_VENUES or \
               (self.arxiv is not None and self.etype in ("misc", "unpublished", "online", "article") and not self.doi and self.venue in ("", *PREPRINT_VENUES))
    @property
    def kind(self):
        if self.is_preprint: return "preprint"
        return {"inproceedings": "conference", "conference": "conference", "article": "journal"}.get(self.etype, "other")

def load(path):
    lib = bibtexparser.parse_file(path)
    recs = []
    for e in lib.entries:
        f = {k.lower(): v.value for k, v in e.fields_dict.items()}
        authors, etal = parse_authors(f.get("author"))
        y = re.search(r"\d{4}", f.get("year", "") or f.get("date", ""))
        venue = norm_title(f.get("journal") or f.get("booktitle") or "")
        pages = re.sub(r"[–—-]+", "-", f["pages"]) if f.get("pages") else None
        doi = norm_doi(f.get("doi"))
        arx = norm_arxiv(f.get("eprint") if (f.get("archiveprefix", "").lower() == "arxiv" or f.get("eprinttype", "").lower() == "arxiv") else None,
                         f.get("volume") if venue == "corr" else None,
                         doi if doi and doi.startswith("10.48550/") else None)
        recs.append(Rec(e.key, e.entry_type.lower(), norm_title(f.get("title", "")), f.get("title", ""),
                        authors, etal, int(y.group()) if y else None, doi, arx, venue, pages))
    return recs

# ---------------------------------------------------------------- Fellegi-Sunter (fixed m/u)
# m = P(level | match), u = P(level | non-match). Hand-configured, versioned with the config.
FS_CONFIG = {
  "title":   [("exact", .90, .0005), ("near", .07, .002), ("similar", .02, .01), ("diff", .01, .9875)],
  "authors": [("all_family", .85, .001), ("first_family", .10, .02), ("some_overlap", .04, .08), ("none", .01, .899)],
  "year":    [("exact", .85, .05), ("pm1", .12, .10), ("diff", .03, .85)],
  "venue":   [("same", .60, .02), ("diff", .40, .98)],
  "pages":   [("same", .70, .0001), ("diff", .30, .9999)],
}
WEIGHTS = {fld: {lvl: round(1000 * math.log2(m / u)) for lvl, m, u in lv} for fld, lv in FS_CONFIG.items()}  # integer milli-bits

def title_level(a, b):
    if not a or not b: return None
    if a == b: return "exact"
    r = fuzz.ratio(a, b)                    # NOT token_set_ratio: subset titles score 100
    if r >= 95: return "near"
    if r >= 85: return "similar"
    return "diff"

def author_level(A: Rec, B: Rec):
    if not A.authors or not B.authors: return None
    fa, fb = [x[0] for x in A.authors], [x[0] for x in B.authors]
    if fa == fb or (A.etal or B.etal) and (fa[:len(fb)] == fb or fb[:len(fa)] == fa): return "all_family"
    if fa[0] == fb[0]: return "first_family"
    if set(fa) & set(fb): return "some_overlap"
    return "none"

def year_level(a, b):
    if a is None or b is None: return None
    return "exact" if a == b else "pm1" if abs(a - b) == 1 else "diff"

def venue_level(a, b):
    if not a or not b: return None
    return "same" if a == b or fuzz.token_set_ratio(a, b) == 100 else "diff"

def pages_level(a, b):
    if not a or not b: return None
    return "same" if a == b else "diff"

def fs_score(A, B):
    levels = {"title": title_level(A.title, B.title), "authors": author_level(A, B),
              "year": year_level(A.year, B.year), "venue": venue_level(A.venue, B.venue),
              "pages": pages_level(A.pages, B.pages)}
    total = sum(WEIGHTS[f][l] for f, l in levels.items() if l is not None)  # missing -> 0
    return total, levels

UPPER, LOWER = 12000, 4000      # milli-bits; configured, not learned

# ---------------------------------------------------------------- blocking
def blocking_keys(r: Rec):
    ks = []
    if r.doi: ks.append("doi:" + r.doi)
    if r.arxiv: ks.append("arxiv:" + r.arxiv)
    toks = [t for t in r.title.split() if len(t) > 3]
    if toks: ks.append("t3:" + " ".join(sorted(toks)[:3]))
    if r.authors and r.year: ks.append(f"a1y:{r.authors[0][0]}:{r.year // 2}")  # 2-year bucket
    if r.title: ks.append("tp:" + r.title[:12])
    return ks

def candidate_pairs(recs, window=3):
    idx = {}
    for i, r in enumerate(recs):
        for k in blocking_keys(r): idx.setdefault(k, []).append(i)
    pairs = set()
    for ids in idx.values():
        pairs.update(itertools.combinations(sorted(ids), 2))
    # Hernandez-Stolfo sorted neighbourhood on a title-first key
    order = sorted(range(len(recs)), key=lambda i: (recs[i].title, recs[i].key))
    for p in range(len(order)):
        for q in range(p + 1, min(p + window, len(order))):
            pairs.add(tuple(sorted((order[p], order[q]))))
    return sorted(pairs)

# ---------------------------------------------------------------- classification
def classify(A: Rec, B: Rec):
    ev = []
    total, levels = fs_score(A, B)
    ev.append(f"fs={total} levels={levels}")
    # 1. hard identifiers
    if A.doi and A.doi == B.doi:
        return "confirmed_duplicate", ev + [f"same DOI {A.doi}"], total
    if A.arxiv and A.arxiv == B.arxiv and A.is_preprint == B.is_preprint:
        return "confirmed_duplicate", ev + [f"same arXiv id {A.arxiv}"], total
    # 2. erratum / correction notices
    ea, eb = bool(ERRATUM_RE.match(A.title)), bool(ERRATUM_RE.match(B.title))
    if ea != eb:
        base_a, base_b = ERRATUM_RE.sub("", A.title), ERRATUM_RE.sub("", B.title)
        if fuzz.ratio(base_a, base_b) >= 95:
            return "related:erratum", ev + ["one title is an erratum/correction notice of the other"], total
    strong_title = levels["title"] in ("exact", "near")
    strong_auth = levels["authors"] in ("all_family", "first_family", None)
    # 3. preprint vs published
    if A.is_preprint != B.is_preprint and strong_title and strong_auth:
        pre, pub = (A, B) if A.is_preprint else (B, A)
        return "related:preprint_of", ev + [f"{pre.key} is preprint ({pre.arxiv or pre.venue}); {pub.key} is {pub.kind}"], total
    # 4. conference -> journal extension
    if {A.kind, B.kind} == {"conference", "journal"} and levels["title"] != "diff" and strong_auth:
        conf, jour = (A, B) if A.kind == "conference" else (B, A)
        if jour.year and conf.year and jour.year > conf.year:
            return "related:extended_version", ev + [f"{conf.key} conference {conf.year} -> {jour.key} journal {jour.year}"], total
    # 5. cannot-link constraints
    if A.doi and B.doi and A.doi != B.doi:
        if total >= UPPER:   # looks identical but identifiers disagree -> surface, never merge
            return "unrelated", ev + [f"cannot-link: conflicting DOIs {A.doi} vs {B.doi}",
                                      "DIAG identifier-conflict: metadata match (fs>=upper) but DOIs differ; verify which DOI resolves to this work"], total
        return "unrelated", ev + [f"cannot-link: conflicting DOIs {A.doi} vs {B.doi}"], total
    if A.arxiv and B.arxiv and A.arxiv != B.arxiv:
        return "unrelated", ev + [f"cannot-link: conflicting arXiv ids"], total
    if A.year and B.year and abs(A.year - B.year) > 1:
        return "unrelated", ev + [f"cannot-link: years differ by {abs(A.year - B.year)}"], total
    if total >= UPPER:
        return "probable_duplicate", ev + [f"fs {total} >= upper {UPPER}"], total
    return "unrelated", ev, total

def cannot_link(A: Rec, B: Rec):
    if A.doi and B.doi and A.doi != B.doi: return "doi"
    if A.arxiv and B.arxiv and A.arxiv != B.arxiv: return "arxiv"
    if A.year and B.year and abs(A.year - B.year) > 1: return "year"
    return None

RANK = {"confirmed_duplicate": 0, "probable_duplicate": 1}
def cluster(recs, decisions):
    """Greedy constrained merge: strongest edges first; refuse merges violating any cannot-link."""
    parent = list(range(len(recs))); members = {i: [i] for i in range(len(recs))}
    def find(x):
        while parent[x] != x: parent[x] = parent[parent[x]]; x = parent[x]
        return x
    log = []
    edges = sorted(((RANK[c], -s, recs[i].key, recs[j].key, i, j) for (i, j), (c, ev, s) in decisions.items() if c in RANK))
    for _, _, ka, kb, i, j in edges:
        ri, rj = find(i), find(j)
        if ri == rj: continue
        viol = [(recs[x].key, recs[y].key, cannot_link(recs[x], recs[y])) for x in members[ri] for y in members[rj] if cannot_link(recs[x], recs[y])]
        if viol:
            log.append(f"REFUSED merge {ka}~{kb}: cannot-link {viol}"); continue
        root, other = min(ri, rj), max(ri, rj)
        parent[other] = root; members[root] = sorted(members[root] + members.pop(other))
        log.append(f"merged {ka}~{kb}")
    clusters = sorted(sorted(recs[i].key for i in m) for m in members.values() if len(m) > 1)
    return clusters, log

if __name__ == "__main__":
    recs = load(sys.argv[1])
    print("WEIGHTS (milli-bits):", json.dumps(WEIGHTS))
    pairs = candidate_pairs(recs)
    print(f"{len(recs)} records, {len(recs)*(len(recs)-1)//2} total pairs, {len(pairs)} candidate pairs after blocking")
    decisions = {}
    for i, j in pairs:
        decisions[(i, j)] = classify(recs[i], recs[j])
    for (i, j), (c, ev, s) in sorted(decisions.items(), key=lambda kv: (kv[1][0], recs[kv[0][0]].key)):
        if c != "unrelated" or s > LOWER:
            print(f"{c:24} {recs[i].key:22} {recs[j].key:22} | " + " ; ".join(ev[1:]) + f" | fs={s}")
    clusters, log = cluster(recs, decisions)
    print("\n".join(log)); print("CLUSTERS:", clusters)
```

## 8. Files

The experiments used local prototype files (not part of the project): `sim.py`, `names.py`,
`authors.py`, `linkage.py`, `migrate.py`, `bytetest.py` with sample `.bib` and `.tex` inputs,
the raw API responses, and a BibTeX name-split check (`names.bst`). The key code is quoted
above.

---

## Corrections

Added in the completeness review of 2026-12-11.

1. **§3.4 / §4, "DBLP blocked; CC0 unverified".** The Anubis 202 challenge appears only when a request lacks the `app=` parameter. With `&app=CiteProof_<ver>`, both `dblp.org/search/publ/api` and `dblp.org/rec/{key}.xml` returned 200 today [VERIFIED-LIVE; see 04 §1.2 and its corrections]. dblp metadata is **CC0 1.0**, per the dblp site footer [VERIFIED-LIVE in 04 §1.3]. Order of use: live API with `app=` first, then SPARQL, then the XML dump.
2. **§0 key migration: "fixed in pylatexenc 3.0b2".** CiteProof cannot adopt 3.0b2. bibtexparser 2.1.0 requires `pylatexenc~=2.10` [VERIFIED-LIVE PyPI JSON]. Keep the workaround in the prototype as the production solution.
