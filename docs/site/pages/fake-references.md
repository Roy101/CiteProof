# How to check a paper for fake or hallucinated citations

A fake or hallucinated citation is a reference that does not match a real work: the work was never published, or the entry mixes the title of one paper with the authors, year or DOI of another. To find them, look up every reference in the scholarly registries by its DOI and by its title, authors and year, and call a reference fabricated only when independent kinds of evidence agree. CiteProof, a free and open-source reference checker, does this for a `.bib` file, a LaTeX paper, a PDF or a pasted reference list read as Harvard, Chicago or MLA in one run, with fixed rules and no AI; a reference that was only not found stays *Unverified*. A pasted list in any other style is checked by DOI only in this version, and none of its references is called fabricated.

## Steps

1. **Get the references.** The `.bib` file gives the most reliable result: in Overleaf, download it from the file list, or the whole project as a `.zip` (**File**, then **Download**, then **Download as source (.zip)**). A `.tex` file, the `.bbl` file LaTeX wrote, the PDF of the paper, or the reference list itself (pasted, or as a `.txt`, `.docx` or `.odt` file) also work; see [Check a reference list](reference-lists.html).
{% if has_browser %}
2. **Open the [browser edition]({{ browser_href }}).** Wait until it says it is ready, paste the list or drop the file on the page, keep **Full check** and **Online**, and press **Start check**.
{% else %}
2. **Open the browser edition** on the CiteProof website (it is not part of this build of the website), or use the command below. Drop the file on the page, keep **Full check** and **Online**, and press **Start check**.
{% endif %}
3. **Read the verdicts.** The overview counts the references by verdict, and the full report shows the evidence behind each one: which registries were asked, what they answered, and which rule decided.
4. **Find the original source** of every flagged reference: the publisher's page, the DOI, or the library record. Replace the entry with the work you actually read, or remove the citation.

On the command line, with CiteProof installed ([Quick start](quick-start.html#python-package)):

```bash
pipx install citeproof
# the bibliography alone
citeproof check refs.bib
# the paper and the bibliography it uses (adds cited-but-missing and uncited entries)
citeproof check paper.tex
# the PDF of a paper, for example one you are reviewing
citeproof check paper.pdf
# a reference list in any style
citeproof check refs.txt
```

The reports are written to `citeproof-out/`; open `report.html`. `citeproof verify refs.bib` checks the references against the registries and nothing else.

## What a hallucinated citation looks like

Writing tools can produce references that look right: a plausible title, real-sounding authors, a journal that exists, sometimes a DOI. These are the kinds that matter; [What CiteProof reports](#what-citeproof-reports) gives the verdict or rule for each.

| Kind | What it looks like |
| --- | --- |
| Invented work | no registry knows the title, authors or venue; any DOI is unregistered |
| Invented identifier | a DOI, arXiv id or PubMed ID that was never registered |
| Real DOI, wrong paper | the DOI belongs to another work |
| Hybrid ("chimera") entry | one paper's title with another's authors, year or DOI |
| Identifiers that disagree | the DOI and the arXiv id lead to two works |
| Real paper, wrong details | authors, year or title differ from the record |

A hybrid entry is the hardest kind to spot by eye, because every part of it is real; CiteProof finds it when separate fields of the entry match two different works. A retracted paper is real, so it is not a hallucinated citation, but CiteProof reports it too; see [Find retracted papers in a reference list](retracted-references.html).

## Some computer-science venues now check references

CiteProof can run the kind of check that some computer-science venues now run on submissions, before you submit. The policies below were read on 24 December 2026 from each venue's own pages; none of these venues uses or endorses CiteProof.

- **ICLR 2026** treats hallucinated references as a violation of its Code of Ethics and desk-rejects papers that include them ([ICLR blog, November 2025](https://blog.iclr.cc/2025/11/19/iclr-2026-response-to-llm-generated-papers-and-reviews/)).
- **ICML 2027** lists hallucinated references among the grounds for desk rejection ([ICML 2027 peer-review ethics](https://icml.cc/Conferences/2027/PeerReviewEthics)).
- **NeurIPS 2026**: the Position Paper Track rejected 89 papers with two or more manually confirmed hallucinated citations ([NeurIPS blog, December 2026](https://blog.neurips.cc/2026/12/04/reflections-on-the-neurips-2026-position-paper-track/)).

NeurIPS and ICLR had people confirm each case by hand. Do the same with every flag CiteProof raises: it is a reason to look closely, not proof.

## The kinds of fabricated reference and the rules that report them

CiteProof reports each kind of fabricated reference with its own rule, so the report says what is wrong, not only that something is. A study of 100 hallucinated citations in NeurIPS 2025 papers found most of them were invented outright (66%), many were real papers with corrupted details (27%), and a few attached a real identifier to an unrelated paper (4%) ([arXiv:2602.05930](https://arxiv.org/abs/2602.05930)).

| Kind | Rules | What the report shows |
| --- | --- | --- |
| Invented outright | [CP-INT-001](rules.html#CP-INT-001) | *Likely fabricated* when independent kinds of evidence agree; otherwise *Unverified* ([CP-INT-006](rules.html#CP-INT-006)), which is not an accusation |
| Real paper, corrupted details | [CP-INT-004](rules.html#CP-INT-004), [CP-META-002](rules.html#CP-META-002), [CP-META-003](rules.html#CP-META-003), [CP-META-004](rules.html#CP-META-004) | the fields mixed from two works, or each field that differs from the record, with the correction |
| Real DOI attached to another paper | [CP-INT-002](rules.html#CP-INT-002), [CP-INT-003](rules.html#CP-INT-003), [CP-DUP-009](rules.html#CP-DUP-009) | the work the DOI really belongs to, or the two works the identifiers lead to |

## Checking a paper you review

CiteProof's browser edition checks a paper you review without uploading it: it reads the PDF on your computer, inside your browser, and sends only the lookups (a DOI, or a title with author surnames and a year) to the registries. The report lists each reference with its verdict and the registry records behind it. Before you write anything in a review, open those records and check the reference by hand: a reference no registry knows is *Unverified*, and real works such as books, theses and workshop papers are often missing from the registries.

## Check a reference by hand

CiteProof cannot replace reading the source, and a flagged reference takes three short steps to confirm:

1. **Search the exact title** in quotes, in a search engine and in the registry of the field (DBLP for computer science).
2. **Open the DOI** at `https://doi.org/` followed by the DOI, and compare the paper it opens with the reference: title, authors, year and venue.
3. **Check the venue and year**: that the first author published in that venue in that year, for example on the author's DBLP page.

## What CiteProof reports

These verdicts and rules are the ones that matter when you look for fake or hallucinated citations. Each rule links to its entry in the [rule reference](rules.html).

| Verdict or finding | Rule | What it means |
| --- | --- | --- |
| <span class="badge tone-error" data-verdict="LIKELY_FABRICATED">Likely fabricated</span> | [CP-INT-001](rules.html#CP-INT-001) | strong evidence of at least two independent kinds that the work does not exist |
| <span class="badge tone-error" data-verdict="ID_POINTS_ELSEWHERE">Identifier points elsewhere</span> | [CP-INT-002](rules.html#CP-INT-002) | the DOI or other identifier exists, but belongs to a different work |
| <span class="badge tone-warning" data-verdict="IDENTIFIER_CONFLICT">Identifier conflict</span> | [CP-INT-003](rules.html#CP-INT-003) | two identifiers of the entry lead to two different works |
| <span class="badge tone-warning" data-verdict="HYBRID_SUSPECTED">Hybrid suspected</span> | [CP-INT-004](rules.html#CP-INT-004) | the entry mixes two works, for example the title of one paper with the authors or DOI of another |
| DOI not registered | [CP-INT-011](rules.html#CP-INT-011) | doi.org says the DOI does not exist |
| identifier not registered | [CP-INT-012](rules.html#CP-INT-012) | the registry that owns an arXiv id, PubMed ID or DBLP key says it does not exist |
| year in the future | [CP-META-009](rules.html#CP-META-009) | the year is later than the date of the check |
| <span class="badge tone-neutral" data-verdict="UNVERIFIED">Unverified</span> | [CP-INT-006](rules.html#CP-INT-006) | searched, nothing suitable found; this is not an accusation |
| <span class="badge tone-neutral" data-verdict="UNRESOLVED">Unresolved</span> | [CP-INT-007](rules.html#CP-INT-007) | too few registries could be reached to decide anything |

## How "likely fabricated" is decided

*Likely fabricated* needs strong signals from at least two independent kinds of evidence, at least one of them other than "a search found nothing", and at least two relevant registries that actually answered. An example: the DOI is unknown to the DOI system itself, and two registries searched by title, authors and year found nothing close.

"A search found nothing" alone never leads to this verdict, however many registries were searched. A registry that was down, slow or rate-limited counts as unavailable, never as "not found". Kinds of works that fewer than two registries cover, such as books, theses, reports and software, never get this verdict.

A list read as Harvard, Chicago author-date, MLA or Chicago notes-bibliography is checked in full, with or without a DOI. A list read as any other style is checked by DOI only in this version. In a list checked by DOI only, no reference is called fabricated. Even in a list checked in full, fewer verdicts can accuse a reference of a pasted list: only a reference whose authors, title and year were read clearly can be called *Likely fabricated*, *Identifier points elsewhere*, *Identifier conflict* or *Hybrid suspected*. One that could not be read reliably is never accused ([references that could not be read](reference-lists.html#references-that-could-not-be-read)).

The registries asked are Crossref, DataCite, OpenAlex, DBLP, arXiv, PubMed, Europe PMC, Semantic Scholar and doi.org. The [privacy page](privacy.html#which-registry-receives-what) lists what each one receives.

## Limits

- **Not found is not fake.** Many real works are missing from the registries: books, theses, reports, software, datasets, web pages, and older or regional publications. They end as *Unverified*. Check them by hand.
- **It does not catch every fabricated reference.** A fake that copies a real DOI and real authors can look like a real paper with wrong details. The [accuracy page](accuracy.html) gives the measured results and links to the full evaluation.
- **OpenAlex searches have a daily budget.** Without an OpenAlex API key, OpenAlex allows a small number of searches a day; on the benchmark that was enough for about four typical bibliographies a day. Beyond it, CiteProof holds further OpenAlex searches back and counts them as unavailable, so fewer references can reach *Likely fabricated* that day, never more. On the desktop app, Docker or the Python package, set `CITEPROOF_OPENALEX_API_KEY` to use your own key. The browser edition sends no API keys.
- **It does not check that a source supports your sentence.** It checks that a reference exists and is described correctly; whether the work says what your text claims, only reading it can tell.
- **It cannot tell who wrote an entry.** A hand-typed reference with a wrong DOI gets the same finding as one a writing tool produced.
- **The verdict is evidence, not a ruling.** The report shows what every verdict rests on; the decision about a reference is yours.

## Questions

### Can CiteProof tell how a fake reference was made?

No. It checks whether the cited work exists and whether the entry matches it. It cannot tell who or what wrote the entry: a hand-typed reference with a wrong DOI gets the same finding as any other.

### Is a reference marked Unverified fake?

No. *Unverified* means enough registries answered but none confirmed the work. Books, theses, software and many other real works end there. Look for the source yourself before you decide.

### What is a chimera or hybrid citation?

An entry that mixes two real works, for example the title of one paper with the authors or DOI of another. Every part can be found in a registry, so a quick search seems to confirm it. CiteProof reports it as *Hybrid suspected* when separate fields of the entry match two different works.

### Does CiteProof use AI to find hallucinated citations?

No. It uses no AI or machine learning at runtime. Every verdict comes from fixed rules applied to registry records, and the report shows which rule decided and on what evidence.

### Does the check upload my files?

No. In the browser edition the files and a pasted list stay in your browser, and the other editions run on your computer. Only a DOI or other identifier, or a title with up to ten author surnames and a year, is sent to the registries.

### Can it correct a reference that points to the wrong paper?

It proposes corrections only from registry records, and only after you approve them. It never replaces your reference with a different publication on its own. See [Check the DOIs in a BibTeX file](check-dois.html).

## Related guides

| Task | Guide |
| --- | --- |
| A pasted list, or one in a `.txt`, `.docx` or `.odt` file | [Check a reference list](reference-lists.html) |
| A DOI that points to another paper, or does not exist | [Check the DOIs in a BibTeX file](check-dois.html) |
| Retracted or withdrawn works in the reference list | [Find retracted papers in a reference list](retracted-references.html) |
| A LaTeX paper or its PDF before submission | [Check LaTeX and PDF references before submission](latex-pdf-references.html) |
| Duplicate entries, missing fields, broken syntax | [Find duplicate and incomplete BibTeX entries](bibtex-duplicates.html) |
| How often the verdicts are right | [How accurate is CiteProof?](accuracy.html) |
