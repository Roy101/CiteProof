# How to find errors, duplicates and incomplete entries in a BibTeX file

To find duplicate BibTeX entries, compare the entries of the `.bib` file by DOI or arXiv id and by title, authors, year and venue, and check each entry against the BibTeX or biblatex data model for missing fields and broken syntax. CiteProof, a free and open-source BibTeX checker, does both in one run: it groups entries that are the same publication, proposes the entry to keep and the citation keys to migrate, and reports missing required fields, duplicate keys, unbalanced braces and undefined `@string` macros. Your `.bib` file is never changed; corrected and merged copies are written next to it. Only `citeproof migrate-keys --write`, if you run it, rewrites citation keys in your `.tex` files.

## Steps

{% if has_browser %}
1. Open the [browser edition]({{ browser_href }}), drop the `.bib` file (and the `.tex` files that cite it) on the page and press **Start check**.
{% else %}
1. Open the browser edition on the CiteProof website (it is not part of this build of the website), drop the `.bib` file (and the `.tex` files that cite it) on the page and press **Start check**.
{% endif %}
2. Or, on the command line, find the duplicates and write a merged copy:

   ```bash
   # report duplicate and related entries; adding the .tex files shows which keys are cited
   citeproof dedupe refs.bib paper.tex
   # write refs.merged.bib and changes.diff with the confirmed duplicates merged
   citeproof dedupe refs.bib paper.tex --merge confirmed
   # rename the old keys in the .tex files: first the diff, then in place
   citeproof migrate-keys --map citeproof-out/migration-map.json paper.tex
   citeproof migrate-keys --map citeproof-out/migration-map.json paper.tex --write
   ```

3. For syntax and missing fields, run the full check: `citeproof check refs.bib`, and open `citeproof-out/report.html`.

In the merged copy, the removed duplicates stay in the file as `@comment` blocks, so nothing is lost. `--merge probable` also merges the probable duplicates; review them first.

## Where your BibTeX came from

CiteProof checks every entry the same way wherever it was copied from, but each source has faults of its own. These are the common ones in computer science, with the rule that reports each:

| Source | Typical fault | Rule |
| --- | --- | --- |
| Google Scholar | capitals lost because the title has no braces ("BERT" printed as "Bert"), reported when the style is known (`--style`, or `\bibliographystyle` with TeX installed) and it sets titles in sentence case | [CP-CONS-003](rules.html#CP-CONS-003) |
| Google Scholar | `@article` for a conference paper | [CP-META-008](rules.html#CP-META-008) |
| Google Scholar | the year of the preprint instead of the venue's | [CP-META-004](rules.html#CP-META-004) |
| Google Scholar, Semantic Scholar | no DOI although the work has one | [CP-META-007](rules.html#CP-META-007) |
| Semantic Scholar | an abbreviated venue, or no pages | [CP-META-005](rules.html#CP-META-005) or, for a conference name, [CP-META-011](rules.html#CP-META-011); [CP-META-013](rules.html#CP-META-013) |
| DBLP | the arXiv (CoRR) record copied instead of the venue's record | [CP-STAT-003](rules.html#CP-STAT-003), when a registry links the two versions |
| DBLP | a `crossref` field whose target entry was not copied | [CP-SYN-007](rules.html#CP-SYN-007) |
| IEEE Xplore, ACM DL | the same conference written in several ways across entries | [CP-CONS-007](rules.html#CP-CONS-007) |
| ACM DL, publisher pages | a required field missing, such as the title or the booktitle | [CP-SYN-004](rules.html#CP-SYN-004) |
| arXiv | a `@misc` preprint whose published version is not linked | not reported: see [arXiv preprints](check-dois.html#arxiv-preprints-that-have-a-published-version) |

## What CiteProof reports

### Duplicates

| Problem | Rule |
| --- | --- |
| Entries are the same publication by identifier (same DOI, or same arXiv id) | [CP-DUP-001](rules.html#CP-DUP-001) |
| Entries without a shared identifier agree on title, authors, year and venue | [CP-DUP-002](rules.html#CP-DUP-002) |
| More than one key of the same publication is cited, so it is printed twice | [CP-DUP-004](rules.html#CP-DUP-004) |
| The manuscript cites a key that is not the one to keep | [CP-DUP-003](rules.html#CP-DUP-003) |
| Both a preprint and its published version are present | [CP-DUP-005](rules.html#CP-DUP-005) |
| A conference paper and its extended journal version are present (related, not duplicates) | [CP-DUP-006](rules.html#CP-DUP-006) |
| Entries look alike but carry conflicting identifiers, so they were not grouped | [CP-DUP-008](rules.html#CP-DUP-008) |
| Entries share a DOI or arXiv id but their titles and authors differ | [CP-DUP-009](rules.html#CP-DUP-009) |

### Syntax and fields

| Problem | Rule |
| --- | --- |
| The same citation key occurs twice (compared without letter case, as BibTeX does) | [CP-SYN-002](rules.html#CP-SYN-002) |
| A field occurs twice in one entry | [CP-SYN-003](rules.html#CP-SYN-003) |
| A field required for the entry type is missing | [CP-SYN-004](rules.html#CP-SYN-004) |
| Unbalanced braces or an unterminated quoted string | [CP-SYN-005](rules.html#CP-SYN-005) |
| A field uses an `@string` macro that is defined nowhere | [CP-SYN-006](rules.html#CP-SYN-006) |
| A `crossref`, `xref` or `xdata` field names a missing key | [CP-SYN-007](rules.html#CP-SYN-007) |
| An invalid page range, a malformed year or an unknown entry type | [CP-SYN-009](rules.html#CP-SYN-009), [CP-SYN-011](rules.html#CP-SYN-011), [CP-SYN-010](rules.html#CP-SYN-010) |
| A malformed author or editor list | [CP-SYN-014](rules.html#CP-SYN-014) |
| An unescaped special character such as `&` or `%` | [CP-SYN-016](rules.html#CP-SYN-016) |

### Consistency across the bibliography

| Problem | Rule |
| --- | --- |
| Abbreviated and full venue names are mixed | [CP-CONS-001](rules.html#CP-CONS-001) |
| The same venue is written in different ways | [CP-CONS-007](rules.html#CP-CONS-007) |
| The same author's name is written in different ways | [CP-CONS-008](rules.html#CP-CONS-008) |
| Capitals in a title are not protected with braces, so the style may lower-case them | [CP-CONS-003](rules.html#CP-CONS-003) |

The [rule reference](rules.html#syntax) lists all syntax rules, with the evidence each needs.

## Limits

- **Related is not duplicate.** A preprint and its published article, or a conference paper and its journal version, are reported as related works; both may be cited on purpose. Only entries that are the same publication are merged.
- **Probable duplicates need review.** Entries without a shared identifier are grouped only above a fixed matching threshold, and only `--merge probable` merges them.
- **Missing fields are reported, not invented.** CiteProof does not fill in a missing field on its own; the corrections it proposes come from a registry record of the same work.

## Questions

### How do I find duplicate entries in a .bib file?

Run `citeproof dedupe refs.bib`, or check the file in the browser edition. Entries with the same DOI or arXiv id are confirmed duplicates; entries that only look alike are probable duplicates, listed for review.

### Will merging duplicates break my citations?

No, if you migrate the keys. `citeproof dedupe` writes a key map (`migration-map.json`), and `citeproof migrate-keys` rewrites only the keys inside `\cite`-like commands; comments, verbatim text and every other byte stay as they are. Without `--write` it only prints the diff.

### Does it check biblatex files?

Yes. Required fields follow the BibTeX or the biblatex data model, with alternatives such as `author`/`editor` and `date`/`year` honoured, and values inherited through `crossref` or `xdata` count as present.

## Related guides

| Task | Guide |
| --- | --- |
| Fake or hallucinated citations | [Check a paper for fake or hallucinated citations](fake-references.html) |
| A pasted list, or one in a `.txt`, `.docx` or `.odt` file | [Check a reference list](reference-lists.html) |
| A DOI that points to another paper, or does not exist | [Check the DOIs in a BibTeX file](check-dois.html) |
| Retracted or withdrawn works in the reference list | [Find retracted papers in a reference list](retracted-references.html) |
| A LaTeX paper or its PDF before submission | [Check LaTeX and PDF references before submission](latex-pdf-references.html) |
| How often duplicate pairs are right | [How accurate is CiteProof?](accuracy.html) |
