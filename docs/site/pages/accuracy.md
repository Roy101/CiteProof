# How accurate is CiteProof?

In short: when CiteProof checks your `.bib` file, LaTeX source or PDF, every reference it called likely fabricated on its held-out test was fabricated, and it called no real reference fabricated. Pasted reference lists (and `.txt`, `.docx` or `.odt` lists) are checked in full, with or without a DOI, only in the Harvard, Chicago author-date, Chicago notes-bibliography and MLA styles, which passed a new held-out test. Lists in every other style are checked by DOI only in this version, APA included: it passed, but most Springer lists, which did not, are read as APA. A flag is a reason to look closely at a reference, not proof.

## Results

On the held-out test of `.bib`, LaTeX and PDF input:

| Measure | Held-out test result |
| --- | ---: |
| "Likely fabricated" flags that were correct | 108 of 108 |
| Real references accused of being fabricated | 0 of 944 |
| In-scope suggested corrections that were correct | 1,115 of 1,128 (99%) |
| Suggested corrections taken from a different work | 35 |
| Reported duplicate pairs that were real duplicates | 47 of 47 |

The held-out test had 53 bibliographies with 1,112 references, built before the final scoring and never used for tuning. Of 1,128 in-scope suggested corrections, 1,115 were correct (99%); separately, 35 suggested corrections came from the record of a different work than the one cited, mostly on `.bbl` and PDF input. 47 of 47 reported duplicate pairs were real duplicates. The ground truth of this test is registry-derived: it was built from registry records by a fixed procedure and has not been verified by hand.

These figures come from the held-out test in {% if evaluation_url %}[EVALUATION.md, section 13.25]({{ evaluation_url }}){% else %}EVALUATION.md, section 13.25, in the CiteProof source repository{% endif %}, which gives every measure, the precision figures with their 95% confidence intervals. The ground truth is registry-derived, not human-verified, so an error in a registry record can be an error in the ground truth.

## What the numbers mean for you

- **BibTeX, LaTeX and PDF: checked in full.** On a held-out test, every reference CiteProof called likely fabricated was fabricated, and no real reference was called fabricated. A flag is a reason to look closely at a reference, not proof; a reference CiteProof cannot find is reported as unverified, which is not an accusation.
- **Safe fixes (version 0.2.4).** On the `.bib` files of the earlier tests (175 bibliographies, 7,162 references), Accept all safe fixes wrote 406 values (342 added fields and 64 fixes), all on verified entries, and none was wrong against the ground truth or in a registry's own notation. These sets were used while building 0.2.4, so this is not a held-out result, and the ground truth mostly comes from Crossref, where most of the values come from too. Anything less certain stays a suggestion for you to approve (EVALUATION.md, section 13.34).
- **Pasted reference lists in Harvard, Chicago author-date, Chicago notes-bibliography or MLA style: checked in full, with or without a DOI.** Each reference is read into its title, authors, year, journal and DOI and checked like a `.bib` entry. When CiteProof cannot read a reference reliably it says so: a reference whose DOI alone was read ("partly read") is looked up by that DOI, and one it could not read at all is listed as not checked. Neither is ever called fabricated, and no detail of either is written into your corrected list: compare them by hand.
- **Pasted reference lists in any other style: checked by DOI only in this version.** On the new held-out test, lists in ACM, Elsevier Harvard, IEEE, Springer and Vancouver style had more than 1 misread reference in 200, or a wrong statement about a real reference, or both; APA passed, but most Springer lists are read as APA, so APA lists are capped too. So in these styles each reference is looked up by its DOI only, is never called fabricated, and no detail is written into your corrected list; a reference without a DOI is listed but not checked. To have every reference checked in full, give CiteProof your `.bib` file, your LaTeX source or the PDF of your paper.

## Pasted reference lists: the held-out test of version 0.2.2

For version 0.2.2 a new test was built, apart from the work on the reader and from every earlier test, and kept sealed until it was run: works CiteProof had never been tested or tuned on, written out as 535 lists with 18,663 references in ten citation styles, as clean text, as copies from Word, PDF and web pages, with damaged lines, and as `.docx` files. A second part held 75 real reference lists as their publishers deposited them, 2,166 references from 57 journals that no earlier test used; half of them had their DOI removed. The rule that decides which styles are checked in full was written down before the test, the scoring was frozen beforehand, and the test was run once. It was run with every style read in full; the version you use checks the capped styles by DOI only, and that version was not tested again.

| Measure | Written-out lists | Real lists |
| --- | ---: | ---: |
| Real references called fabricated | 0 of 962 | 0 of 2,166 |
| "Likely fabricated" flags that were correct | 308 of 308 | none made |
| Wrong statements about a real reference (details differ) | 4 | 3 |
| References read as clear whose title, author, year or DOI was misread | 42 of 14,548 | up to 235 of 1,153 |
| Changes written into the corrected list, and the wrong ones among them | 46; 0 wrong | 1; 0 wrong |
| References that could not be read | 2,104 of 18,663 | 808 of 2,166 |

The 4 wrong statements on the written-out lists concern one reference, a dataset, in three styles. On the real lists the expected answer is the registry record, not the printed text, so the misread figure there is an upper bound; the 3 wrong statements were in lists read as APA, Elsevier Harvard and an author-year style CiteProof does not recognise, all checked by DOI only in this version. Of the 75 real lists, 4 were read as Chicago author-date and would be checked in full.

A style is checked in full only if, on this test, it had no wrong accusation, no wrong statement about a real reference, no wrong change in the corrected list, no two references read as one, and at most 1 misread reference in 200 among those it read as clear. The table gives each style's result on clean pasted text.

| Style | In this version | Misread, though read as clear | Wrong statements and wrong changes | Could not be read |
| --- | --- | ---: | ---: | ---: |
| ACM | {{ style_check("acm") }} | 7 of 1,072 | 1 | 142 of 1,488 |
| APA 7 | {{ style_check("apa") }} | 5 of 1,134 | 0 | 124 of 1,498 |
| Chicago (author-date) | {{ style_check("chicago") }} | 0 of 1,256 | 0 | 75 of 1,479 |
| Chicago (notes and bibliography) | {{ style_check("mla") }} | 0 of 1,248 | 0 | 86 of 1,472 |
| Elsevier Harvard | {{ style_check("elsevier-harv") }} | 8 of 1,157 | 1 | 139 of 1,497 |
| Harvard | {{ style_check("harvard") }} | 0 of 1,243 | 0 | 155 of 1,501 |
| IEEE | {{ style_check("ieee") }} | 2 of 1,241 | 2 | 84 of 1,478 |
| MLA 9 | {{ style_check("mla") }} | 0 of 1,241 | 0 | 163 of 1,494 |
| Springer (numbered) | {{ style_check("lncs") }} | 6 of 1,168 | 0 | 144 of 1,421 |
| Vancouver | {{ style_check("vancouver") }} | 6 of 1,134 | 0 | 146 of 1,446 |

APA 7 passed, but most Springer lists are read as APA, so APA lists are checked by DOI only with them. Elsevier Harvard also read two references as one in a damaged copy. Springer and Vancouver missed the limit of 1 in 200 narrowly (6 of 1,168 and 6 of 1,134); the rule was applied as written. Chicago notes and bibliography and MLA 9 are read by the same reader, which passed in both. CiteProof aims to read all but 1 reference in 20; in clean text it could not read between 5.1% (Chicago author-date) and 10.9% (MLA 9) of the references in each style, above that aim in every style. A reference it cannot read is listed as not checked, never accused and never changed.

CiteProof decides by the style it reads a list as, not by the style the list was written in: a list read as Harvard, Chicago author-date or MLA is checked in full, any other list by DOI only. On this test 49 of 54 Chicago author-date lists, all 53 Harvard lists, 51 of 54 Chicago notes and bibliography lists, 52 of 54 MLA 9 lists and 3 of 51 Springer lists (read as Chicago author-date) would be checked in full. The expected answers of the written-out lists come from registry records by a fixed procedure and were not checked by hand.

Version 0.2.3 gives the same results as 0.2.2 on every measure of this test. It also confirms through DBLP many conference papers without a DOI (NeurIPS, ICML, ICLR and others) that 0.2.2 left unverified: on the written-out lists, 302 reference rows, every one linked to the right paper. That was measured on this test after it had been used, so it is not a new held-out result (EVALUATION.md, section 13.33).

The full results, per style, per kind of copy and for the real lists, are in {% if evaluation_paste_url %}[EVALUATION.md, section 13.32]({{ evaluation_paste_url }}){% else %}EVALUATION.md, section 13.32, in the CiteProof source repository{% endif %}.

## Pasted reference lists: the held-out test of version 0.2.0

To test pasted lists, 29 new bibliographies, built from works CiteProof had never been tested on, were written out as reference lists the way a word processor or a PDF copy gives them: 535 lists with 18,770 references, in ten citation styles, as clean text, as copies from Word, PDF and web pages, with damaged lines, and as `.docx` files. A second part held 25 real reference lists as their publishers deposited them, 438 references from 21 journals. The rule that decides which styles are checked in full was written down before the test, and the test was run once, with the scoring frozen beforehand.

| Measure | Written-out lists | Real lists |
| --- | ---: | ---: |
| Real references called fabricated | 0 of 968 | 0 of 438 |
| Wrong statements about a real reference (mixes two works, details differ) | 11 | 0 |
| References read as clear whose title, author, year or DOI was misread | 106 of 14,301 | up to 67 of 252 |
| Changes written into the corrected list, and the wrong ones among them | 811; 3 wrong | none |
| References that could not be read | 2,309 of 18,770 | 151 of 438 |

The 11 wrong statements concern two references, each in several styles; the 3 wrong changes replaced the DOI of one reference that mixes two works. On the real lists the expected answer is the registry record, not the printed text, so the misread figure there is an upper bound. All 25 real lists were read as styles that 0.2.0 checks by DOI only.

A style is checked in full only if, on this test, it had no wrong accusation, no wrong statement about a real reference, no wrong change in the corrected list, and at most 1 misread reference in 200. The table gives each style's result on clean pasted text.

| Style | In version 0.2.0 | Misread, though read as clear | Wrong statements and wrong changes | Could not be read |
| --- | --- | ---: | ---: | ---: |
| ACM | By DOI only | 24 of 1,059 | 3 | 141 of 1,484 |
| APA 7 | By DOI only | 13 of 1,062 | 1 | 134 of 1,498 |
| Chicago (author-date) | In full | 2 of 1,282 | 0 | 96 of 1,495 |
| Chicago (notes and bibliography) | By DOI only | 0 of 1,275 | 1 | 94 of 1,476 |
| Elsevier Harvard | By DOI only | 14 of 1,086 | 0 | 167 of 1,516 |
| Harvard | In full | 1 of 1,207 | 0 | 164 of 1,528 |
| IEEE | By DOI only | 14 of 1,280 | 4 | 72 of 1,484 |
| MLA 9 | By DOI only | 0 of 1,264 | 1 | 153 of 1,503 |
| Springer (numbered) | By DOI only | 10 of 1,132 | 2 | 152 of 1,423 |
| Vancouver | By DOI only | 7 of 1,129 | 2 | 144 of 1,445 |

APA 7 and Elsevier Harvard also had one misread reference each in the lists copied from Word. Chicago notes and bibliography and MLA 9 are read by the same reader, so one style's wrong change caps both. CiteProof aims to read all but 1 reference in 20; in clean text it could not read 6.4% of the Chicago author-date references and 10.7% of the Harvard ones, above that aim. A reference it cannot read is listed as not checked, never accused and never changed.

CiteProof decides by the style it reads a list as, not by the style the list was written in: in 0.2.0 a list read as Harvard or Chicago author-date was checked in full, any other list by DOI only. On this test a few lists were read as another style (2 of 51 Springer lists as Chicago author-date, 5 of 108 MLA 9 and Chicago notes lists as Harvard, 4 of 54 Chicago author-date lists and 2 of 53 Harvard lists as styles checked by DOI only); their results are in the figures of the style they were written in.

The full results of that test are in EVALUATION.md, section 13.30. Its lists, and the real lists with it, were used to improve the reader for 0.2.2, so they are no longer a test CiteProof has not seen.

### The first test of pasted lists

An earlier version of the list reader was tested on the 53 held-out bibliographies above, written out as 520 lists with 18,469 references ("new input path, previously seen works"). It misread 198 of 15,499 references it read as clear, made 11 wrong statements that a real reference mixes two works, and wrote 14 wrong changes into corrected lists, so it was not released. Those lists were then used to improve the reader, so they are no longer a test CiteProof has not seen; the results are in EVALUATION.md, section 13.29.

## How the test was built

- **Held out.** The 53 test bibliographies (1,112 references) were built from works that share no DOI, DBLP key, arXiv id or title with the data used during development. They were built before the final scoring, and no one looked at them while CiteProof was tuned.
- **Mixed on purpose.** They hold real references (correct ones, ones with correctable errors, and real works missing from the registries), fabricated references, references with a wrong DOI or other identifier, references that mix two works, and duplicate entries.
- **Three input formats.** Each bibliography was checked as a `.bib` file and, where it could be typeset, as LaTeX `.bbl` output and as a PDF. Flags and corrections are counted once per reference and input format.
- **Scored once.** The scoring program and the targets were frozen before the test was run, and nothing was tuned on the results.
- **Fewer registries than a default install.** The test used Crossref, DataCite, OpenAlex, DBLP, arXiv and doi.org. Semantic Scholar, PubMed, Europe PMC and the Retraction Watch data were switched off, so results with the default configuration can differ.
- **With an OpenAlex API key and a Crossref contact address.** The registry answers were recorded with both, so the OpenAlex daily budget did not run out during the test. CiteProof itself sends no key unless you configure one.

## What the numbers do not say

- **108 of 108 is precision, not recall.** Every "likely fabricated" flag was right, but CiteProof does not catch every fabricated reference: some were not flagged, and some cannot be detected by design on the input format they were given in. Of the 113 fabricated references its design can detect on the input given, it flagged 108; counting every fabricated reference of the test, 108 of 204. These recall figures were recorded with an OpenAlex API key; without one, OpenAlex's daily search budget allows about four typical bibliographies a day, and beyond it fewer references are flagged. EVALUATION.md gives every figure.
- **Other verdicts were sometimes wrong.** On the same test, some findings of a DOI pointing to another paper, of a reference mixing two works, and of differing details were wrong, and some references were called verified although they held an error. EVALUATION.md lists each figure and the known failure cases.
- **Some corrections came from the wrong work.** The correction figure counts the corrections within the scope the test scores. Separately, 35 suggested corrections were taken from the record of a different work than the one cited (16 on `.bbl` input, 15 on PDF input, 4 on `.bib` input), and 4 of 1,158 corrections were harmful. Check a suggested correction against the evidence shown before you accept it.
- **Zero is an observation, not a guarantee.** No real reference was called fabricated on this test; that does not prove it cannot happen on yours. Every verdict comes with the evidence behind it, so you can check it.
- **Without an OpenAlex key, fewer fakes are found on busy days.** Without a key, OpenAlex allows a small number of searches a day, enough for about four typical bibliographies; beyond that, further searches are held back and counted as unavailable, which lowers the number of "likely fabricated" flags, never raises it (EVALUATION.md, section 13.26).
- **Version 0.1.0 was scored again.** The figures on this page are the frozen first scoring. Fixes made after it are part of version 0.1.0; scored again on the same recording, that code gives 1,111 of 1,128 in-scope corrections correct; the fabrication flags, the duplicate pairs and the 35 corrections from a different work are unchanged. That re-scoring is not a new held-out test; it is in section 13.26. In 0.2.0, 22 verdict rows of 8 references differ from 0.1.0 on that recording; none of them is a row of the headline measures T1 to T6 (EVALUATION.md, section 13.30). Version 0.2.2 gives the same results as 0.2.0 on `.bib`, `.bbl` and PDF input of that recording (section 13.32). Version 0.2.3 also confirms conference papers without a DOI through DBLP when OpenAlex merges the preprint with the published paper: on that recording 112 reference rows that 0.2.2 left unverified are verified or reported as a stated difference, every one linked to the right paper, and no fabrication flag, accusation or harmful correction changed (EVALUATION.md, section 13.33). This is not a new held-out test.

## Questions

### Does CiteProof catch every fake reference?

No. On the held-out test every reference it flagged as likely fabricated was fabricated, but not every fabricated reference was flagged. It calls a reference likely fabricated only when strong evidence of at least two independent kinds agrees; otherwise the reference stays `UNVERIFIED`, which is not an accusation. See [How to check a paper for fake or hallucinated citations](fake-references.html).

### How often does CiteProof call a real reference fake?

On the held-out test, 0 of 944 real references were called likely fabricated. The ground truth of that test is registry-derived and not human-verified. A real reference that no registry could find is reported as `UNVERIFIED`, which is not an accusation.

### Who checked the ground truth?

No one, by hand. The test data and its expected answers were generated from registry records by a fixed, documented procedure. That makes the test repeatable, but a registry error can make an expected answer wrong.

### Does CiteProof use AI to decide?

No. Every verdict comes from fixed, documented rules with fixed weights, published in the [rule reference](rules.html). The same input and evidence always give the same result.

## Related guides

| Task | Guide |
| --- | --- |
| Fake or hallucinated citations | [Check a paper for fake or hallucinated citations](fake-references.html) |
| A pasted list, or one in a `.txt`, `.docx` or `.odt` file | [Check a reference list](reference-lists.html) |
| A DOI that points to another paper, or does not exist | [Check the DOIs in a BibTeX file](check-dois.html) |
| Retracted or withdrawn works in the reference list | [Find retracted papers in a reference list](retracted-references.html) |
| A LaTeX paper or its PDF before submission | [Check LaTeX and PDF references before submission](latex-pdf-references.html) |
| Duplicate entries, missing fields, broken syntax | [Find duplicate and incomplete BibTeX entries](bibtex-duplicates.html) |
