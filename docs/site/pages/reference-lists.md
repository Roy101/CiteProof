# Check a reference list

Paste a reference list into CiteProof, or give it as a `.txt`, `.docx` or `.odt` file, and its references are checked against the scholarly registries by fixed rules and no AI. A list read as Harvard, Chicago author-date, MLA or Chicago notes-bibliography is checked in full, with or without a DOI. A list read as any other style is checked by DOI only in this version. A reference CiteProof cannot read reliably is never accused or changed.

## Steps

{% if has_browser %}
{% if server %}1. **Paste the list into the checker on the [home page](./)** of this server, or open the [browser edition]({{ browser_href }}) to check it inside your browser.{% else %}1. **Open the [browser edition]({{ browser_href }})**, or paste the list into the box on the [home page](./), which opens it for you.{% endif +%}
{% else %}
1. **Open the browser edition** on the CiteProof website (it is not part of this build of the website), or start the desktop app or `citeproof serve`.
{% endif %}
2. **Paste the list** into *Paste your reference list*, or choose **Upload files** and add a `.txt`, `.docx` or `.odt` file. Copy the whole list, from the first reference to the last. A heading such as "References" is skipped, and numbers such as `[1]` or `1.` are fine.
3. **Leave the style on Detect.** Choose a style under *Style of the list* only if the report shows references read wrongly.
4. **Press Start check** and read the report: every reference in the order you gave them, each with its result in plain words.
5. **Save the corrected list** and the list of problems. Look at every change marked Review, and compare by hand the differences that were not written in, before you paste the list back into your document.

On the command line, with CiteProof installed ([Quick start](quick-start.html#python-package)):

```bash
# a list in a file (.txt, .docx or .odt)
citeproof check refs.txt
# the same list, read as APA instead of detecting the style
citeproof check refs.docx --read-as apa
# paste the list, then Ctrl-D; on Windows Ctrl-Z, Enter
citeproof check -
```

The reports are written to `citeproof-out/`: `report.html`, the corrected list `references.corrected.txt` and the list of problems `references.annotated.txt`. A folder scan never picks up a `.txt`, `.docx` or `.odt` file: a list is read only when you name it. One check takes up to 500 references or 200,000 characters.

## Styles and what is checked

**{{ full_check_hint }}**

CiteProof detects the style of the list from its references, and reads each style by its own rules. *Read as* (or `--read-as`) offers APA, MLA, IEEE, Harvard, Vancouver and Chicago author-date. The other styles are detected only.

On the held-out test of this version, five of ten styles passed for a full check: Harvard, Chicago author-date, Chicago notes-bibliography, MLA and APA (see the [accuracy page](accuracy.html)). APA lists are still checked by DOI only, because most Springer lists, which did not pass, are read as APA. A list read as any other style is checked by DOI only: each reference with a DOI is looked up by that DOI, no reference is called fabricated, a reference without a DOI is listed but not checked, and no detail is written into the corrected list. A PubMed ID (PMID) in a reference is recognised, but it is not yet used to look the reference up.

| Style | Form of a reference | *Read as* | Checked in this version |
| --- | --- | --- | --- |
| Harvard | `Family, A.B. and Family, C. (2020) 'Title', Journal, 12(3), pp. 45–67.` | Yes | {{ style_check("harvard") }} |
| Chicago author-date | `Family, A. B., and C. Family. 2020. "Title." Journal 12 (3): 45–67.` | Yes | {{ style_check("chicago") }} |
| Chicago notes-bibliography | The year near the end | Detected only | {{ style_check("mla") }} |
| APA | `Family, A. B., & Family, C. (2020). Title. Journal, 12(3), 45–67.` | Yes | {{ style_check("apa") }} |
| MLA | `Family, First. "Title." Container, vol. 12, no. 3, 2020, pp. 45–67.` | Yes | {{ style_check("mla") }} |
| IEEE | `[1] A. B. Family and C. Family, "Title," Journal, vol. 12, pp. 45–67, 2020.` | Yes | {{ style_check("ieee") }} |
| Vancouver | `1. Family AB, Family C. Title. Journal. 2020;12(3):45-67.` | Yes | {{ style_check("vancouver") }} |
| ACM | `[1] First Family. 2020. Title. In Proceedings…, 45–67.` | Detected only | {{ style_check("acm") }} |
| Springer | `1. Family, A., Family, C.: Title. In: …` | Detected only | {{ style_check("lncs") }} |
| Elsevier | Numbered, or author-date like Harvard | Detected only | {{ style_check("elsevier-num") }} |

Choosing Harvard, Chicago author-date or MLA under *Read as* for a list written in another style checks it in full with that style's rules, which were not tested on lists in other styles; leave the style on Detect unless the report shows references read wrongly.

A `.bib` file, LaTeX source or PDF is checked in full in every style.

## References that could not be read

A list has to be read from punctuation and order, so not every reference can be read in full. In a list checked in full, each one ends in one of three ways:

| Reading | What CiteProof does |
| --- | --- |
| Read&nbsp;in&nbsp;full | Looked up by its DOI and by its title, authors and year, like a `.bib` entry. It can receive any result, *Likely fabricated* included. |
| Partly&nbsp;read | Only its DOI could be read reliably. It is looked up by that DOI and is never accused or changed: nothing found through it is written into the corrected list, so compare by hand. |
| Not&nbsp;checked | It could not be read, for example two references run together, or no year and no DOI. Nothing is looked up, the reason is given in plain words, and it is copied into the corrected list unchanged. |

*Not checked* is not an accusation. Check such a reference by hand, or give CiteProof the `.bib` file, LaTeX source or PDF it came from.

## The corrected list and Review marks

The corrected list holds the same references in the same order, in the style you wrote them. Only details taken from the registry record of the reference's own DOI are written in: in practice the pages, volume and issue, and rarely the title. The year is never changed: the record must agree with the reference on the year before anything is taken from it. The pages, volume and issue are not changed when the record's title differs from yours or when its pages only touch yours at one page, because the record may then be another item (another part of a series, an erratum, the next article of the issue). Author names and venues are reported, not changed, because every style writes them differently. Nothing found by a search is written in, not even a DOI: it is reported, to compare by hand. Nothing is deleted, reordered or merged.

A DOI that belongs to another work is never replaced: the reference may cite the right work with a wrong DOI, or mix two works, so the report names the DOI of the work that matches the title and authors and leaves the change to you. The report shows the registry record behind each change. A difference that is not written in, such as every difference of a partly read reference or of a list checked by DOI only, is shown as *Not changed*: compare by hand. In the web interface (desktop app, Docker or `citeproof serve`) you can leave out any change, one reference at a time.

The list stays in your browser or on your computer; only a DOI, or a title with author surnames and a year, is sent to a registry ([privacy](privacy.html)).

## Limits

- **Not found is not fake.** Books, theses, reports, software, web pages and older or regional publications are often missing from the registries. They end as *Unverified*, which is not an accusation.
- **A list is harder to read than a `.bib` file.** When you have the `.bib` file or the LaTeX source, check that instead. The [accuracy page](accuracy.html) reports how well pasted lists are read and checked.
- **Scholarly references only.** Journal articles, conference papers, preprints, books and chapters; not legal case citations.
- **Copied text can be damaged.** A list copied from a PDF may have broken lines or lost characters. CiteProof repairs line breaks inside a reference and lists what it could not read.
