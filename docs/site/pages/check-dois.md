# How to check the DOIs and details of BibTeX entries

To check the DOIs in a BibTeX file, resolve each DOI, compare the record it leads to with the title, authors and year of the entry, and look for DOIs that are malformed, unregistered or shared by two entries. CiteProof, a free and open-source reference checker, does this for every entry of a `.bib` file and reports a DOI that belongs to a different paper as *Identifier points elsewhere*. Corrections come only from registry records, and none is written into your files without your approval.

## Three checks of every DOI

CiteProof checks each DOI in three steps:

1. **Well-formed**: the DOI is written as a DOI (`10.` followed by a prefix, a slash and a suffix), not hidden in a URL or broken by a space ([CP-INT-008](rules.html#CP-INT-008), [CP-INT-010](rules.html#CP-INT-010)).
2. **Resolves**: doi.org knows the DOI ([CP-INT-011](rules.html#CP-INT-011)).
3. **Matches**: the record the DOI leads to has the entry's title, authors and year ([CP-INT-002](rules.html#CP-INT-002), and the field rules below).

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
# apply every safe fix, including missing fields added from the registry record
citeproof fix refs.bib --accept-safe --write
```

`citeproof fix` never changes `refs.bib` itself. Corrections that need a decision go to `review-required.bib`; approve them in the web interface (`citeproof serve`) and run `citeproof fix` again. The browser edition offers the corrected `.bib` as a download.

## Accept all safe fixes

A **safe fix** is a correction of a verified entry that no retrieved record of the same work disagrees with: a value from the record of the entry's own DOI or arXiv id, or a field the entry lacks (pages, volume, number, journal or booktitle, DOI) added from the registry of record (Crossref, DataCite, DBLP, arXiv or PubMed). Entries that are unverified, mismatched, possibly fabricated, retracted or duplicated never get one, a value you wrote is never replaced by an added field, a preprint's details never fill a published citation (or the reverse), and a conference paper takes nothing from its journal version. A value in a registry's own notation (`Volume 13`, `2_suppl`, an issue `0`, the page span of an article's PDF such as `1--13` for an article number, a supplement page range without its `S`) is never a safe fix. Anything less certain stays in the review queue.

- **Web interface**: the corrections page of a check shows the number of safe fixes and an **Accept all safe fixes** button; the next page lists them by kind and field, and one confirmation approves exactly that list. The run overview links to it.
- **Command line**: `citeproof fix refs.bib --accept-safe --write` writes the safe fixes. It does not include the other automatic fixes (for example on a duplicated or retracted entry); add `--approve-autofix` for those, and check them.
- **API**: `GET /api/v1/runs/{run_id}/corrections/safe` returns the set and its digest; `POST /api/v1/runs/{run_id}/corrections/accept-safe` with `{"digest": ...}` approves it, and answers 409 if the set changed in between (a safe fix was rejected, or a newer check finished).

Added fields are marked for review: the corrections page labels each one "Added from Crossref" (or the registry it came from) with a **Revert** button, `changes.diff` lists them in its header and `review-required.bib` lists their entries with the value and its source. Check them before you submit. The corrected `.bib` download of the web interface includes decisions taken after the check, without a new run.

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

## Entries copied from Google Scholar or a publisher page

CiteProof compares an entry copied from Google Scholar, DBLP or a publisher's page with the registry record of the work, so the faults such exports often carry are reported field by field:

| Fault | Rule |
| --- | --- |
| The year is none of the record's years, for example the preprint's year when the venue's record was matched | [CP-META-004](rules.html#CP-META-004) |
| The entry has no DOI, but the work has one | [CP-META-007](rules.html#CP-META-007) |
| The venue is abbreviated or written in another form than the record's | [CP-META-005](rules.html#CP-META-005) |
| Venues are abbreviated in some entries and written out in others | [CP-CONS-001](rules.html#CP-CONS-001) |
| `@article` for a conference paper, or `@inproceedings` for a journal article | [CP-META-008](rules.html#CP-META-008) |
| An author dropped or added compared with the record (a list that ends in "and others" is not reported) | [CP-META-014](rules.html#CP-META-014) |

## arXiv preprints that have a published version

CiteProof reports an arXiv preprint as superseded ([CP-STAT-003](rules.html#CP-STAT-003)) when a published version of it is known from one of these:

- a Crossref `is-preprint-of` relation of the matched record;
- the DOI in the arXiv record's journal reference;
- a DataCite `IsPreprintOf` relation;
- another entry of the same `.bib` file that the preprint is linked to, in which case both versions are reported together ([CP-DUP-005](rules.html#CP-DUP-005)).

The published version is suggested, and you approve it: replacing a reference is your decision. Many ICLR, NeurIPS and ICML papers have no DOI and no such link; then CiteProof does not report the preprint.

## Where corrections come from

Every proposed value comes from a registry record (Crossref, DataCite, OpenAlex, DBLP, arXiv, PubMed, Europe PMC or Semantic Scholar), and the report links it to that record and to the rule that proposed it. Values are never guessed. Automatic fixes to the fields that identify a work (title, authors, year, DOI) are only taken from a lookup of an identifier that is already in your entry and that no registry contradicts, so they never take values from the record a wrong DOI points to. Any other change is a suggestion you review against the evidence shown.

## Limits

- **A missing DOI is not always an error.** Many books, theses, reports and older papers have no DOI. CiteProof proposes one only when it identified the work in a registry that has it.
- **Two versions, two DOIs.** A preprint and its published article, or a conference paper and its journal version, have different DOIs. CiteProof reports which version you cite; which one to cite is your decision.
- **Registries can be wrong or late.** A DOI registered today may not yet be in every registry, and a record can be corrected later. The report shows the date of the check, and a snapshot lets you replay it exactly.

## Questions

### How do I check whether a DOI in my .bib points to the right paper?

Run the check and look for *Identifier points elsewhere* ([CP-INT-002](rules.html#CP-INT-002)). CiteProof resolves the DOI and compares the record's title, authors and year with your entry; when they do not belong to the same work, the finding names the record the DOI leads to.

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
