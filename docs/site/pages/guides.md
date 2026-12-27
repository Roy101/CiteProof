# Guides to checking references

These guides show how to check the references of a paper with CiteProof, one task per guide: a pasted reference list, fake or hallucinated citations, DOIs, retracted papers, a LaTeX paper or its PDF, and duplicate or incomplete BibTeX entries. Each gives the steps, the findings and rules that report the problem, and the limits of the check.

## Guides

| Task | Guide |
| --- | --- |
| A pasted list, or one in a `.txt`, `.docx` or `.odt` file | [Check a reference list](reference-lists.html) |
| Fake or hallucinated citations | [How to check a paper for fake or hallucinated citations](fake-references.html) |
| A DOI that points to another paper, or does not exist | [How to check the DOIs and details of BibTeX entries](check-dois.html) |
| Retracted or withdrawn works in the reference list | [How to find retracted papers in your reference list](retracted-references.html) |
| A LaTeX paper or its PDF before submission | [How to check LaTeX and PDF references before submission](latex-pdf-references.html) |
| Duplicate entries, missing fields, broken syntax | [How to find errors, duplicates and incomplete entries in a BibTeX file](bibtex-duplicates.html) |

## Before you submit a paper

CiteProof checks a paper's references in one run, but the findings are easiest to work through in this order:

1. **Check the whole LaTeX project**, compiled, so that cited keys missing from the `.bib` file are found too: [Check LaTeX and PDF references before submission](latex-pdf-references.html#before-you-submit).
2. **Look at every reference flagged as possibly fabricated** and confirm it by hand: [fake or hallucinated citations](fake-references.html#check-a-reference-by-hand).
3. **Fix the DOIs that point to another paper**, and the details that differ from the registry record: [DOIs and BibTeX details](check-dois.html).
4. **Replace retracted works**, or say in the text why you cite them: [retracted papers](retracted-references.html).
5. **Merge duplicate entries** and fill in missing fields: [errors and duplicates in a BibTeX file](bibtex-duplicates.html).
6. **Compare the reference list with the venue's style** last, once the entries are right: [citation styles](latex-pdf-references.html#citation-styles).

## Background

| Question | Page |
| --- | --- |
| How often the verdicts are right | [How accurate is CiteProof?](accuracy.html) |
| Every check, with its rule ID and severity | [Rule reference](rules.html) |
| Installing the desktop app, Docker image or Python package | [Quick start](quick-start.html) |
| Short answers to common questions | [Frequently asked questions](faq.html) |
| What is sent to the registries | [Privacy](privacy.html) |
| Checks in continuous integration: the GitHub Action, Overleaf projects | [Use in CI](ci.html) |
