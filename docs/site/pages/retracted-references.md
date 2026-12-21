# How to find retracted papers in your reference list

To find retracted papers in a reference list, identify each cited work in the registries and read its publication status: retraction notices, withdrawals, expressions of concern and corrections. CiteProof, a free and open-source reference checker, does this for every reference of a `.bib` file, a LaTeX paper or a PDF, and reports a retracted work as `retracted-work-cited` ([CP-STAT-001](rules.html#CP-STAT-001)). The status comes from Crossref, PubMed, Europe PMC and OpenAlex records and, once you download it, from the Retraction Watch dataset.

## Steps

{% if has_browser %}
1. Open the [browser edition]({{ browser_href }}), drop your `.bib`, `.tex`, `.bbl` or PDF file on the page and press **Start check**.
{% else %}
1. Open the browser edition on the CiteProof website (it is not part of this build of the website), drop your `.bib`, `.tex`, `.bbl` or PDF file on the page and press **Start check**.
{% endif %}
2. Or install CiteProof ([Quick start](quick-start.html)), download the Retraction Watch dataset once, and check the file:

   ```bash
   # once: download and index the Retraction Watch data on your computer
   citeproof data fetch retraction-watch
   # then, for each paper
   citeproof check refs.bib
   ```

3. Read the publication-status findings in `citeproof-out/report.html`. Each one shows the registry record or notice it rests on.
4. For each retracted or withdrawn work, read the notice and decide: remove the citation, replace it, or keep it and say in the text that the work was retracted.

`citeproof data list` shows whether the dataset is installed. The download happens only when you run `citeproof data fetch`, and nothing about your references is sent to fetch it: the dataset is then searched on your computer.

## What CiteProof reports

| Status | Rule | Severity |
| --- | --- | --- |
| The cited work was retracted, fully or in part | [CP-STAT-001](rules.html#CP-STAT-001) | error |
| The cited work was withdrawn or removed by its publisher | [CP-STAT-004](rules.html#CP-STAT-004) | error |
| An expression of concern was published for it | [CP-STAT-002](rules.html#CP-STAT-002) | warning |
| The entry's DOI is that of a retraction or correction notice, not of the article | [CP-STAT-007](rules.html#CP-STAT-007) | warning |
| A correction or erratum was published for it | [CP-STAT-005](rules.html#CP-STAT-005) | info |
| The sources disagree about whether it was retracted | [CP-STAT-006](rules.html#CP-STAT-006) | info |
| It was retracted and later reinstated | [CP-STAT-008](rules.html#CP-STAT-008) | info |
| A preprint is cited although a published version exists | [CP-STAT-003](rules.html#CP-STAT-003) | info |
| The bibliography holds a retraction notice or erratum next to the article it concerns | [CP-DUP-007](rules.html#CP-DUP-007) | info |

Severities can be changed per project (`citeproof rules list` shows the effective ones). In CI, `--fail-on error` fails the build on a retracted or withdrawn work: see [Use in CI](ci.html).

## Where the status comes from

| Source | What it provides | Editions |
| --- | --- | --- |
| Crossref | retraction, withdrawal, correction and expression-of-concern notices linked to the article | all |
| PubMed, Europe PMC | "retraction in", "erratum in" and similar links of biomedical records | all |
| OpenAlex | the retracted flag of a work | all |
| Retraction Watch dataset | retractions collected by Retraction Watch, distributed by Crossref | desktop app, Docker, Python package, after `citeproof data fetch retraction-watch` |

The browser edition does not install the Retraction Watch dataset; there, retractions are found through the registry records above.

## Limits

- **A retraction is found only for a work that was identified.** A reference that ends as `UNVERIFIED` or `UNRESOLVED` has no status to read. Fix the reference first.
- **Notices can be late or missing.** Publishers do not register every retraction in every registry, and a recent one may not have reached them yet. When the sources disagree, CiteProof says so ([CP-STAT-006](rules.html#CP-STAT-006)) instead of choosing one.
- **Citing a retracted paper can be right.** A paper that discusses the retraction, or the problems of the retracted work, should cite it. The finding tells you about the status; it does not say the citation is wrong. Accept it with a justification (`citeproof suppress`) to keep it out of later runs.

## Questions

### How do I check my bibliography for retracted papers?

Check the `.bib` file (or the LaTeX paper or its PDF) with CiteProof and look for the publication-status findings, above all `retracted-work-cited` and `withdrawn-work-cited`. On your own computer, run `citeproof data fetch retraction-watch` once first to add the Retraction Watch data.

### Does it check retractions offline?

The Retraction Watch dataset is searched on your computer, so it works offline once downloaded. The registry records need a connection, or the local cache of an earlier online check (`citeproof check refs.bib --offline`).

### Does CiteProof find corrections and expressions of concern too?

Yes: corrections and errata ([CP-STAT-005](rules.html#CP-STAT-005)), expressions of concern ([CP-STAT-002](rules.html#CP-STAT-002)) and reinstatements ([CP-STAT-008](rules.html#CP-STAT-008)) are reported, each with the record it rests on.

## Related guides

| Task | Guide |
| --- | --- |
| Fake or hallucinated citations | [Check a paper for fake or hallucinated citations](fake-references.html) |
| A pasted list, or one in a `.txt`, `.docx` or `.odt` file | [Check a reference list](reference-lists.html) |
| A DOI that points to another paper, or does not exist | [Check the DOIs in a BibTeX file](check-dois.html) |
| A LaTeX paper or its PDF before submission | [Check LaTeX and PDF references before submission](latex-pdf-references.html) |
| Duplicate entries, missing fields, broken syntax | [Find duplicate and incomplete BibTeX entries](bibtex-duplicates.html) |
| How often the verdicts are right | [How accurate is CiteProof?](accuracy.html) |
