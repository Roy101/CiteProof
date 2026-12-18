# How to check a BibTeX file for fake or hallucinated references

To check a BibTeX file for fake or hallucinated references, look up every entry in the scholarly registries by its DOI and by its title, authors and year, and call a reference fabricated only when independent kinds of evidence agree. CiteProof, a free and open-source reference checker, does this for a whole `.bib` file in one run: it marks such entries `LIKELY_FABRICATED`, and a reference that was only not found stays `UNVERIFIED`. It is rule-based, with no AI at runtime, and its browser edition checks the file without uploading it.

## Steps

1. **Get the `.bib` file.** In Overleaf, download it from the file list, or download the whole project as a `.zip` (**Menu**, then **Download**, **Source**). A `.tex` file, the `.bbl` file LaTeX wrote, or the PDF of the paper also work.
{% if has_browser %}
2. **Open the [browser edition]({{ browser_href }}).** Wait until it says it is ready, drop the file on the page, keep **Full check** and **Online**, and press **Check references**.
{% else %}
2. **Open the browser edition** on the CiteProof website (it is not part of this build of the website), or use the command below. Drop the file on the page, keep **Full check** and **Online**, and press **Check references**.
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
```

The reports are written to `citeproof-out/`; open `report.html`. `citeproof verify refs.bib` checks the references against the registries and nothing else.

## What CiteProof reports

These verdicts and rules are the ones that matter when you look for invented references. Each rule links to its entry in the [rule reference](rules.html).

| Verdict or finding | Rule | What it means |
| --- | --- | --- |
| `LIKELY_FABRICATED` | [CP-INT-001](rules.html#CP-INT-001) | strong evidence of at least two independent kinds that the work does not exist |
| `ID_POINTS_ELSEWHERE` | [CP-INT-002](rules.html#CP-INT-002) | the DOI or other identifier exists, but belongs to a different work |
| `IDENTIFIER_CONFLICT` | [CP-INT-003](rules.html#CP-INT-003) | two identifiers of the entry lead to two different works |
| `HYBRID_SUSPECTED` | [CP-INT-004](rules.html#CP-INT-004) | the entry mixes two works, for example the title of one paper with the authors or DOI of another |
| DOI not registered | [CP-INT-011](rules.html#CP-INT-011) | doi.org says the DOI does not exist |
| identifier not registered | [CP-INT-012](rules.html#CP-INT-012) | the registry that owns an arXiv id, PubMed ID or DBLP key says it does not exist |
| year in the future | [CP-META-009](rules.html#CP-META-009) | the year is later than the date of the check |
| `UNVERIFIED` | [CP-INT-006](rules.html#CP-INT-006) | searched, nothing suitable found; this is not an accusation |
| `UNRESOLVED` | [CP-INT-007](rules.html#CP-INT-007) | too few registries could be reached to decide anything |

## How "likely fabricated" is decided

`LIKELY_FABRICATED` needs strong signals from at least two independent kinds of evidence, at least one of them other than "a search found nothing", and at least two relevant registries that actually answered. An example: the DOI is unknown to the DOI system itself, and two registries searched by title, authors and year found nothing close.

"A search found nothing" alone never leads to this verdict, however many registries were searched. A registry that was down, slow or rate-limited counts as unavailable, never as "not found". Kinds of works that fewer than two registries cover, such as books, theses, reports and software, never get this verdict.

The registries asked are Crossref, DataCite, OpenAlex, DBLP, arXiv, PubMed, Europe PMC, Semantic Scholar and doi.org. The [privacy page](privacy.html#which-registry-receives-what) lists what each one receives.

## Limits

- **Not found is not fake.** Many real works are missing from the registries: books, theses, reports, software, datasets, web pages, and older or regional publications. They end as `UNVERIFIED`. Check them by hand.
- **It does not catch every fabricated reference.** A fake that copies a real DOI and real authors can look like a real paper with wrong details. The [accuracy page](accuracy.html) gives the measured results and links to the full evaluation.
- **OpenAlex searches have a daily budget.** Without an OpenAlex API key, OpenAlex allows a small number of searches a day; on the benchmark that was enough for about four typical bibliographies a day. Beyond it, CiteProof holds further OpenAlex searches back and counts them as unavailable, so fewer references can reach `LIKELY_FABRICATED` that day, never more. On the desktop app, Docker or the Python package, set `CITEPROOF_OPENALEX_API_KEY` to use your own key. The browser edition sends no API keys.
- **The verdict is evidence, not a ruling.** The report shows what every verdict rests on; the decision about a reference is yours.

## Questions

### Can CiteProof tell how a fake reference was made?

No. It checks whether the cited work exists and whether the entry matches it. It cannot tell who or what wrote the entry: a hand-typed reference with a wrong DOI gets the same finding as any other.

### Is a reference marked UNVERIFIED fake?

No. `UNVERIFIED` means enough registries answered but none confirmed the work. Books, theses, software and many other real works end there. Look for the source yourself before you decide.

### Does the check upload my .bib file?

No. In the browser edition the file stays in your browser, and the other editions run on your computer. Only a DOI or other identifier, or a title with up to ten author surnames and a year, is sent to the registries.

### Can it correct a reference that points to the wrong paper?

It proposes corrections only from registry records, and only after you approve them. It never replaces your reference with a different publication on its own. See [Check the DOIs in a BibTeX file](check-dois.html).

## Related guides

| Task | Guide |
| --- | --- |
| A DOI that points to another paper, or does not exist | [Check the DOIs in a BibTeX file](check-dois.html) |
| Retracted or withdrawn works in the reference list | [Find retracted papers in a reference list](retracted-references.html) |
| A LaTeX paper or its PDF before submission | [Check LaTeX and PDF references before submission](latex-pdf-references.html) |
| Duplicate entries, missing fields, broken syntax | [Find duplicate and incomplete BibTeX entries](bibtex-duplicates.html) |
| How often the verdicts are right | [How accurate is CiteProof?](accuracy.html) |
