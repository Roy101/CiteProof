# Frequently asked questions

## Can CiteProof detect fake or hallucinated citations?

It finds the references that need a closer look, and says why. Each reference is looked up by its DOI or other identifier and by its title, authors and year. CiteProof reports a DOI that belongs to a different work, a DOI that the DOI system does not know, an entry that mixes the details of two different papers, and a work that no registry could find. When strong evidence of at least two independent kinds agrees, the verdict is *Likely fabricated*; a reference that was only not found stays *Unverified*, because many real works are missing from the registries. The final judgement is yours: the report shows the evidence behind every verdict. The steps are in [How to check a paper for fake or hallucinated citations](fake-references.html), and the measured results on the [accuracy page](accuracy.html).

## How accurate is CiteProof?

For `.bib`, LaTeX and PDF inputs: on a held-out test of 53 bibliographies with 1,112 references, built before the final scoring and never used for tuning, 108 of 108 "likely fabricated" flags were correct and 0 of 944 real references were accused of being fabricated; of 1,128 in-scope suggested corrections, 1,115 were correct (99%); separately, 35 suggested corrections came from the record of a different work; and 47 of 47 reported duplicate pairs were real. The ground truth of that test is registry-derived, not human-verified, and CiteProof does not catch every fabricated reference. These are the frozen first scoring; a re-scoring of the released code on the same recording is in EVALUATION.md section 13.26. How well pasted reference lists are read and checked is on the [accuracy page](accuracy.html), which also explains the test, and {% if evaluation_url %}[EVALUATION.md]({{ evaluation_url }}){% else %}EVALUATION.md in the source repository{% endif %} gives every figure.

## Why is a reference unverified but not called fabricated?

Not finding a reference is not proof that it does not exist. Many real works are missing from the registries, especially books, theses, reports, software, datasets, web pages and older or regional publications. A search can also miss a work whose title was written differently. CiteProof therefore keeps several outcomes apart:

| Verdict | What it means |
| --- | --- |
| <span class="badge tone-verified" data-verdict="VERIFIED">Verified</span> | a registry record matches the reference, and nothing differs |
| <span class="badge tone-corrected" data-verdict="VERIFIED_WITH_CORRECTIONS">Verified with corrections</span> | it matches, and the differences can be corrected from the record |
| <span class="badge tone-warning" data-verdict="METADATA_MISMATCH">Metadata mismatch</span> | it matches, but a detail that identifies the work differs (for example the authors) |
| <span class="badge tone-error" data-verdict="ID_POINTS_ELSEWHERE">Identifier points elsewhere</span> | the DOI or other identifier belongs to a different work |
| <span class="badge tone-warning" data-verdict="IDENTIFIER_CONFLICT">Identifier conflict</span> | two identifiers of the entry lead to two different works |
| <span class="badge tone-warning" data-verdict="HYBRID_SUSPECTED">Hybrid suspected</span> | details of two different works seem to be mixed in one entry |
| <span class="badge tone-warning" data-verdict="AMBIGUOUS">Ambiguous</span> | two different works match about equally well |
| <span class="badge tone-neutral" data-verdict="UNVERIFIED">Unverified</span> | searched, nothing suitable found; this is common for real but unindexed works |
| <span class="badge tone-neutral" data-verdict="UNRESOLVED">Unresolved</span> | not enough registries could be reached, or an identifier could not be checked |
| <span class="badge tone-error" data-verdict="LIKELY_FABRICATED">Likely fabricated</span> | strong, independent evidence that the work does not exist |
| <span class="badge tone-neutral" data-verdict="NOT_CHECKED">Not checked</span> | no registry could be asked at all (offline, or all unavailable) |

*Likely fabricated* needs strong signals from at least two independent kinds of evidence, at least one of them other than "a search found nothing", and at least two relevant registries that actually answered. For example: the DOI is unknown to the DOI system itself, *and* two registries searched and found nothing close. "A search found nothing" alone never leads to it, however many registries were searched, and neither does any number of unavailable registries. Kinds of works that fewer than two registries cover (books, theses, reports, software and others) never get this verdict.

## A registry was down. Does that count against my references?

No. A registry that is down, slow, rate-limited or that returns a "please prove you are human" page is recorded as *unavailable*, never as "not found". Such a reference becomes *Unresolved* or *Not checked*, which says "could not be decided", not "wrong". Run the check again later, or use `--fail-on-unchecked` in CI so that an outage cannot make a check pass by accident.

## Does CiteProof use AI or machine learning?

No, at no point. Matching, grading and corrections are fixed, documented rules with fixed integer weights, published in the [rule reference](rules.html) and the verification protocol. There is no language model, no embedding, no trained model and no text generation. That is why the same input always gives the same result, and why every finding can be traced to its evidence.

## Will CiteProof change my files?

Not unless you ask. Corrections are written to copies (`--format bib-corrected` and `citeproof fix`), every change is shown as a diff first, and suggested corrections wait for your approval. CiteProof never deletes an entry and never replaces one publication with another: duplicates are reported with a proposed canonical entry, and citation keys in `.tex` files are only rewritten by `citeproof migrate-keys --write` after a dry run.

## Where does a correction come from?

Every proposed value comes from a registry record, and the report links each correction to that record (the evidence) and to the rule that proposed it. Values are never guessed or completed from patterns. Automatic fixes to the fields that identify a work (title, authors, year, DOI) are only taken from a lookup of an identifier that is already in your entry; any other change to them is a suggestion you review. CiteProof therefore cannot silently "correct" your reference into a different paper. See [Check the DOIs in a BibTeX file](check-dois.html).

## Why can the same check give a different result next month?

Registries change: records are added, corrected or retracted. The result depends on the evidence available at the time. To repeat a check exactly, replay its snapshot (`citeproof check refs.bib --replay run.cpsnap --strict`): with the same files, settings, software version and snapshot, every edition gives the same `result_hash`, byte for byte.

## Are the browser edition, the desktop app, Docker and pip really the same?

Yes. They run the same Python code with the same rules and the same pinned libraries, and a test compares their `result_hash` for the same inputs, settings and snapshot. The only difference is what each environment can run: the browser edition cannot run TeX or pandoc, so in a new check those renderings say "unavailable: needs TeX" there instead of producing a result. A snapshot keeps the style renderings it recorded, and the official `.bst` files they used, so replaying it gives the same result in every edition, with or without TeX.

## Which files can I check?

`.bib` bibliographies (BibTeX and biblatex), LaTeX sources (`.tex`), the files LaTeX produces (`.aux`, `.bcf`, `.bbl`), PDFs of papers that contain text, and reference lists in any common style (APA, MLA, IEEE, Harvard, Vancouver, Chicago, ACM, Springer, Elsevier): pasted into the *Paste references* box, or as a `.txt`, `.docx` or `.odt` file. In this version a reference list read as Harvard, Chicago author-date, MLA or Chicago notes-bibliography is checked in full, with or without a DOI; a list read as any other style is checked by DOI only, because on the held-out test the other styles did not pass (APA passed, but most Springer lists, which did not, are read as APA, so APA lists are checked by DOI only too). In a list checked by DOI only, a reference is never called fabricated, a reference without a DOI is listed but not checked, and no detail is written into the corrected list. A reference that cannot be read reliably is never accused or changed, and one that cannot be read at all is listed as not checked and left unchanged. For a full check in any style, give CiteProof your `.bib` file, LaTeX source or PDF. See [Check a reference list](reference-lists.html) and [How accurate is CiteProof?](accuracy.html). A scanned PDF without a text layer cannot be read; CiteProof reports that instead of guessing. The browser edition and the web interface also accept a `.zip` of the paper's folder. See [Check LaTeX and PDF references before submission](latex-pdf-references.html).

## Can CiteProof find retracted papers in my bibliography?

Yes. It reads the publication status of every identified work from Crossref, PubMed, Europe PMC and OpenAlex records and reports retracted and withdrawn works, expressions of concern and corrections. The desktop app, Docker and the Python package can also use the Retraction Watch dataset after `citeproof data fetch retraction-watch`. See [Find retracted papers in a reference list](retracted-references.html).

## Does it find duplicate BibTeX entries?

Yes. Entries with the same DOI or arXiv id are reported as confirmed duplicates, entries that only agree on title, authors, year and venue as probable ones, and `citeproof dedupe --merge confirmed` writes a merged copy with a key map for your `.tex` files. See [Find duplicate and incomplete BibTeX entries](bibtex-duplicates.html).

## Does it find the published version of my arXiv citation?

Yes, when a registry links the two: a Crossref `is-preprint-of` relation, the DOI in the arXiv record's journal reference, a DataCite `IsPreprintOf` relation, or both versions in the same `.bib` file. CiteProof then suggests the published version for you to approve. Many papers have no such link yet, and then it does not report the preprint; see [arXiv preprints](check-dois.html#arxiv-preprints-that-have-a-published-version).

## Does it check ICLR, NeurIPS and ICML papers that have no DOI?

Yes, by title, authors and year in the registries that offer a title search: Crossref, DBLP, OpenAlex, Semantic Scholar and DataCite. How often that finds the paper for these venues has not been measured; a paper no registry finds stays *Unverified*, which is not an accusation.

## Can I check a paper I am reviewing without uploading it?

Yes, with the browser edition: it reads the PDF inside your browser, nothing is uploaded, and only the lookups (a DOI, or a title with author surnames and a year) go to the registries. Confirm every flag by hand before you write it in a review; see [Checking a paper you review](fake-references.html#checking-a-paper-you-review).

## Which styles of a pasted list get a full check?

Harvard, Chicago author-date, MLA and Chicago notes-bibliography, with or without a DOI. Lists in IEEE, ACM, APA, Vancouver and the other styles are checked by DOI only in this version. A `.bib` file, LaTeX source or PDF is checked in full whatever its style; see [Styles and what is checked](reference-lists.html#styles-and-what-is-checked).

## Which citation styles can it check?

BibTeX styles (`.bst`) found in your TeX installation, such as `plain`, `IEEEtran` or `ACM-Reference-Format`, and CSL styles from the bundled style collection (`csl:<id>`). CiteProof renders the style in a sandbox and compares the result with your PDF or `.bbl`. Rendering with biblatex/biber styles is not supported yet and is reported as unavailable.

## Is it free? Can I use it at work?

Yes. CiteProof is open source under the MIT licence. The registries it queries have their own terms, listed on the [privacy page](privacy.html#which-registry-receives-what).

## Who can see my results?

Only you. The reports are files on your computer (or, in the browser edition, in your browser). {% if server %}A check started on the [home page](./) of this server is kept in your private session on the server: nobody else can open it, and the server deletes it a while after your last visit, or at once with **Delete my checks now**. CiteProof has no sign-up and no telemetry.{% else %}CiteProof has no central service, no sign-up and no telemetry.{% endif %} {% if counting %}This website counts anonymous visits and finished online checks, without cookies and without anything about your files; see [Counting on this website](privacy.html#counting-on-this-website).{% elif server %}<!--citeproof:counting-note-->This server counts nothing.<!--/citeproof:counting-note-->{% else %}This copy of the website counts nothing.{% endif %}
