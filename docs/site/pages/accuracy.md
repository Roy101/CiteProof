# How accurate is CiteProof?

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
- **The released version was scored again.** The figures on this page are the frozen first scoring. Fixes made after it are part of the released version 0.1.0; scored again on the same recording, that code gives 1,111 of 1,128 in-scope corrections correct; the fabrication flags, the duplicate pairs and the 35 corrections from a different work are unchanged. That re-scoring is not a new held-out test; it is in section 13.26.

## Questions

### Does CiteProof catch every fake reference?

No. On the held-out test every reference it flagged as likely fabricated was fabricated, but not every fabricated reference was flagged. It calls a reference likely fabricated only when strong evidence of at least two independent kinds agrees; otherwise the reference stays `UNVERIFIED`, which is not an accusation. See [How to check a BibTeX file for fake references](fake-references.html).

### How often does CiteProof call a real reference fake?

On the held-out test, 0 of 944 real references were called likely fabricated. The ground truth of that test is registry-derived and not human-verified. A real reference that no registry could find is reported as `UNVERIFIED`, which is not an accusation.

### Who checked the ground truth?

No one, by hand. The test data and its expected answers were generated from registry records by a fixed, documented procedure. That makes the test repeatable, but a registry error can make an expected answer wrong.

### Does CiteProof use AI to decide?

No. Every verdict comes from fixed, documented rules with fixed weights, published in the [rule reference](rules.html). The same input and evidence always give the same result.

## Related guides

| Task | Guide |
| --- | --- |
| Invented references that do not exist | [Check a BibTeX file for fake references](fake-references.html) |
| A DOI that points to another paper, or does not exist | [Check the DOIs in a BibTeX file](check-dois.html) |
| Retracted or withdrawn works in the reference list | [Find retracted papers in a reference list](retracted-references.html) |
| A LaTeX paper or its PDF before submission | [Check LaTeX and PDF references before submission](latex-pdf-references.html) |
| Duplicate entries, missing fields, broken syntax | [Find duplicate and incomplete BibTeX entries](bibtex-duplicates.html) |
