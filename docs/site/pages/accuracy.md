# How accurate is CiteProof?

In short: when CiteProof checks your `.bib` file, LaTeX source or PDF, every reference it called likely fabricated on its held-out test was fabricated, and it called no real reference fabricated. Pasted reference lists (and `.txt`, `.docx` or `.odt` lists) are checked in full, with or without a DOI, only in the Harvard and Chicago author-date styles: those are the only two of ten styles that passed a new held-out test. Lists in every other style are checked by DOI only in version 0.2.0. A flag is a reason to look closely at a reference, not proof.

## What the numbers mean for you

- **BibTeX, LaTeX and PDF: checked in full.** On a held-out test, every reference CiteProof called likely fabricated was fabricated, and no real reference was called fabricated. A flag is a reason to look closely at a reference, not proof; a reference CiteProof cannot find is reported as unverified, which is not an accusation.
- **Pasted reference lists in Harvard or Chicago author-date style: checked in full, with or without a DOI.** Each reference is read into its title, authors, year, journal and DOI and checked like a `.bib` entry. When CiteProof cannot read a reference reliably it says so: a reference whose DOI alone was read ("partly read") is looked up by that DOI, and one it could not read at all is listed as not checked. Neither is ever called fabricated, and no detail of either is written into your corrected list: compare them by hand.
- **Pasted reference lists in any other style: checked by DOI only in versions 0.2.0 and 0.2.1.** On the new held-out test, lists in APA, MLA, Chicago notes and bibliography, IEEE, ACM, Vancouver, Springer and Elsevier Harvard style either had too many misread titles, or a wrong statement about a real reference, or a wrong change in the corrected list. So in these styles each reference is looked up by its DOI only, is never called fabricated, and no detail is written into your corrected list; a reference without a DOI is listed but not checked. To have every reference checked in full, give CiteProof your `.bib` file, your LaTeX source or the PDF of your paper.

On a held-out test of 53 bibliographies with 1,112 references, built before the final scoring and never used for tuning, CiteProof's "likely fabricated" flags were correct in 108 of 108 cases, and 0 of 944 real references were accused of being fabricated. Of 1,128 in-scope suggested corrections, 1,115 were correct (99%); separately, 35 suggested corrections came from the record of a different work than the one cited, mostly on `.bbl` and PDF input. 47 of 47 reported duplicate pairs were real duplicates. The ground truth of this test is registry-derived: it was built from registry records by a fixed procedure and has not been verified by hand.

## Results

| Measure | Held-out test result |
| --- | ---: |
| "Likely fabricated" flags that were correct | 108 of 108 |
| Real references accused of being fabricated | 0 of 944 |
| In-scope suggested corrections that were correct | 1,115 of 1,128 (99%) |
| Suggested corrections taken from a different work | 35 |
| Reported duplicate pairs that were real duplicates | 47 of 47 |

These figures come from the held-out test in {% if evaluation_url %}[EVALUATION.md, section 13.25]({{ evaluation_url }}){% else %}EVALUATION.md, section 13.25, in the CiteProof source repository{% endif %}, which gives every measure, the precision figures with their 95% confidence intervals. The ground truth is registry-derived, not human-verified, so an error in a registry record can be an error in the ground truth.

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
| ACM | Checked by DOI only | 24 of 1,059 | 3 | 141 of 1,484 |
| APA 7 | Checked by DOI only | 13 of 1,062 | 1 | 134 of 1,498 |
| Chicago (author-date) | Checked in full | 2 of 1,282 | 0 | 96 of 1,495 |
| Chicago (notes and bibliography) | Checked by DOI only | 0 of 1,275 | 1 | 94 of 1,476 |
| Elsevier Harvard | Checked by DOI only | 14 of 1,086 | 0 | 167 of 1,516 |
| Harvard | Checked in full | 1 of 1,207 | 0 | 164 of 1,528 |
| IEEE | Checked by DOI only | 14 of 1,280 | 4 | 72 of 1,484 |
| MLA 9 | Checked by DOI only | 0 of 1,264 | 1 | 153 of 1,503 |
| Springer (numbered) | Checked by DOI only | 10 of 1,132 | 2 | 152 of 1,423 |
| Vancouver | Checked by DOI only | 7 of 1,129 | 2 | 144 of 1,445 |

APA 7 and Elsevier Harvard also had one misread reference each in the lists copied from Word. Chicago notes and bibliography and MLA 9 are read by the same reader, so one style's wrong change caps both. CiteProof aims to read all but 1 reference in 20; in clean text it could not read 6.4% of the Chicago author-date references and 10.7% of the Harvard ones, above that aim. A reference it cannot read is listed as not checked, never accused and never changed.

CiteProof decides by the style it reads a list as, not by the style the list was written in: a list read as Harvard or Chicago author-date is checked in full, any other list by DOI only. On this test a few lists were read as another style (2 of 51 Springer lists as Chicago author-date, 5 of 108 MLA 9 and Chicago notes lists as Harvard, 4 of 54 Chicago author-date lists and 2 of 53 Harvard lists as styles checked by DOI only); their results are in the figures of the style they were written in.

The full results, per style, per kind of copy and for the real lists, are in {% if evaluation_paste_url %}[EVALUATION.md, section 13.30]({{ evaluation_paste_url }}){% else %}EVALUATION.md, section 13.30, in the CiteProof source repository{% endif %}.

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

- **108 of 108 is precision, not recall.** Every "likely fabricated" flag was right, but CiteProof does not catch every fabricated reference: some were not flagged, and some cannot be detected by design on the input format they were given in. EVALUATION.md gives the recall figures.
- **Other verdicts were sometimes wrong.** On the same test, some findings of a DOI pointing to another paper, of a reference mixing two works, and of differing details were wrong, and some references were called verified although they held an error. EVALUATION.md lists each figure and the known failure cases.
- **Some corrections came from the wrong work.** The correction figure counts the corrections within the scope the test scores. Separately, 35 suggested corrections were taken from the record of a different work than the one cited (16 on `.bbl` input, 15 on PDF input, 4 on `.bib` input), and 4 of 1,158 corrections were harmful. Check a suggested correction against the evidence shown before you accept it.
- **Zero is an observation, not a guarantee.** No real reference was called fabricated on this test; that does not prove it cannot happen on yours. Every verdict comes with the evidence behind it, so you can check it.
- **Without an OpenAlex key, fewer fakes are found on busy days.** Without a key, OpenAlex allows a small number of searches a day, enough for about four typical bibliographies; beyond that, further searches are held back and counted as unavailable, which lowers the number of "likely fabricated" flags, never raises it (EVALUATION.md, section 13.26).
- **Version 0.1.0 was scored again.** The figures on this page are the frozen first scoring. Fixes made after it are part of version 0.1.0; scored again on the same recording, that code gives 1,111 of 1,128 in-scope corrections correct; the fabrication flags, the duplicate pairs and the 35 corrections from a different work are unchanged. That re-scoring is not a new held-out test; it is in section 13.26. In 0.2.0, 22 verdict rows of 8 references differ from 0.1.0 on that recording; none of them is a row of the headline measures T1 to T6 (EVALUATION.md, section 13.30).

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
