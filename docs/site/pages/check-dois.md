# How to check the DOIs in a BibTeX file

To check the DOIs in a BibTeX file, resolve each DOI, compare the record it leads to with the title, authors and year of the entry, and look for DOIs that are malformed, unregistered or shared by two entries. CiteProof, a free and open-source reference checker, does this for every entry of a `.bib` file and reports a DOI that belongs to a different paper as `ID_POINTS_ELSEWHERE`. Corrections come only from registry records, and none is written into your files without your approval.

## Steps

{% if has_browser %}
1. Open the [browser edition]({{ browser_href }}), drop your `.bib` file on the page and press **Start check**. Nothing is installed and the file is not uploaded.
{% else %}
1. Open the browser edition on the CiteProof website (it is not part of this build of the website), drop your `.bib` file on the page and press **Start check**.
{% endif %}
2. Or, on the command line: `citeproof check refs.bib`. The report is `citeproof-out/report.html`.
3. Read the findings of the rules below. Each one names the record the DOI resolved to, so you can compare it with the paper you meant to cite.
4. Review the proposed corrections, then write them into a copy of the file with `citeproof fix`.

```bash
citeproof check refs.bib
# print the corrections as a diff; nothing is written
citeproof fix refs.bib
# also apply the automatic fixes, and write refs.corrected.bib, review-required.bib and changes.diff
citeproof fix refs.bib --approve-autofix --write
```

`citeproof fix` never changes `refs.bib` itself. Corrections that need a decision go to `review-required.bib`; approve them in the web interface (`citeproof serve`) and run `citeproof fix` again. The browser edition offers the corrected `.bib` as a download.

## What CiteProof reports

| Problem | Rule | Correction |
| --- | --- | --- |
| The DOI resolves to a different work | [CP-INT-002](rules.html#CP-INT-002) | suggested, after review |
| Two identifiers of the entry (for example a DOI and an arXiv id) lead to different works | [CP-INT-003](rules.html#CP-INT-003) | none; you decide which is right |
| The DOI is not syntactically valid | [CP-INT-008](rules.html#CP-INT-008) | suggested when a fixed repair exists |
| The DOI does not exist (doi.org says so for every reading of it) | [CP-INT-011](rules.html#CP-INT-011) | none |
| The DOI is only in the `url` field | [CP-INT-010](rules.html#CP-INT-010) | suggested: a `doi` field |
| The entry has no DOI, but the matched record has one | [CP-META-007](rules.html#CP-META-007) | suggested |
| The DOI prefix belongs to a publisher that does not publish the named venue | [CP-INT-015](rules.html#CP-INT-015) | none |
| The DOI is that of a retraction or correction notice, not of the article | [CP-STAT-007](rules.html#CP-STAT-007) | none |
| A preprint is cited although a published version exists | [CP-STAT-003](rules.html#CP-STAT-003) | suggested, never automatic |
| Two entries share a DOI but their titles and authors differ | [CP-DUP-009](rules.html#CP-DUP-009) | none |

An unreachable doi.org never produces "DOI does not exist"; run the check again later.

## Where corrections come from

Every proposed value comes from a registry record (Crossref, DataCite, OpenAlex, DBLP, arXiv, PubMed, Europe PMC or Semantic Scholar), and the report links it to that record and to the rule that proposed it. Values are never guessed. Automatic fixes to the fields that identify a work (title, authors, year, DOI) are only taken from a lookup of an identifier that is already in your entry and that no registry contradicts, so they never take values from the record a wrong DOI points to. Any other change is a suggestion you review against the evidence shown.

## Limits

- **A missing DOI is not always an error.** Many books, theses, reports and older papers have no DOI. CiteProof proposes one only when it identified the work in a registry that has it.
- **Two versions, two DOIs.** A preprint and its published article, or a conference paper and its journal version, have different DOIs. CiteProof reports which version you cite; which one to cite is your decision.
- **Registries can be wrong or late.** A DOI registered today may not yet be in every registry, and a record can be corrected later. The report shows the date of the check, and a snapshot lets you replay it exactly.

## Questions

### How do I check whether a DOI in my .bib points to the right paper?

Run the check and look for `ID_POINTS_ELSEWHERE` ([CP-INT-002](rules.html#CP-INT-002)). CiteProof resolves the DOI and compares the record's title, authors and year with your entry; when they do not belong to the same work, the finding names the record the DOI leads to.

### Can CiteProof add missing DOIs to my bibliography?

It suggests a DOI ([CP-META-007](rules.html#CP-META-007)) when it identified the work in a registry record that has one. The suggestion waits for your approval; nothing is added on its own.

### Does checking DOIs send my bibliography anywhere?

Only the DOI, or a title with up to ten author surnames and a year, is sent to the registries. The `.bib` file itself stays on your computer, or in your browser in the browser edition. See [Privacy](privacy.html).

## Related guides

| Task | Guide |
| --- | --- |
| Fake or hallucinated citations | [Check a paper for fake or hallucinated citations](fake-references.html) |
| A pasted list, or one in a `.txt`, `.docx` or `.odt` file | [Check a reference list](reference-lists.html) |
| Retracted or withdrawn works in the reference list | [Find retracted papers in a reference list](retracted-references.html) |
| A LaTeX paper or its PDF before submission | [Check LaTeX and PDF references before submission](latex-pdf-references.html) |
| Duplicate entries, missing fields, broken syntax | [Find duplicate and incomplete BibTeX entries](bibtex-duplicates.html) |
| How often the corrections are right | [How accurate is CiteProof?](accuracy.html) |
