# How to check LaTeX and PDF references before submission

To check the references of a LaTeX paper before submission, check the `.tex` source together with its bibliography, so that every cited key, every entry and every printed reference can be compared with the registries. CiteProof, a free and open-source reference checker, reads `.tex`, `.aux`, `.bcf`, `.bbl` and `.bib` files or the PDF of the paper, and reports citations with no entry, entries that are never cited, and references that are wrong, retracted or likely fabricated. It runs in your browser without uploading the paper, or on your computer.

## Steps

1. **Collect the paper's files.** For a LaTeX project, use its folder: the `.tex` files, the `.bib` file and, after a compile, the `.aux` and `.bbl` files. From Overleaf, download the project as a `.zip` (**Menu**, then **Download**, **Source**). For a finished paper, the PDF alone is enough.
{% if has_browser %}
2. **Open the [browser edition]({{ browser_href }})** and drop the files, the folder or the `.zip` on the page. Keep **Full check** and press **Start check**.
{% else %}
2. **Open the browser edition** on the CiteProof website (it is not part of this build of the website) and drop the files, the folder or the `.zip` on the page. Keep **Full check** and press **Start check**.
{% endif %}
3. **Or use the command line** from the paper's folder (unpack a `.zip` first):

   ```bash
   # a .tex file brings in the bibliography it names (\bibliography or \addbibresource)
   citeproof check paper.tex
   # the whole folder
   citeproof check my-paper-folder/
   # the PDF of the paper
   citeproof check paper.pdf
   # compare the printed reference list with a BibTeX style (needs TeX, or the Docker image)
   citeproof check paper.tex --style IEEEtran
   ```

4. **Fix the findings, recompile, and check again.** The reports are in `citeproof-out/`; open `report.html`.

## What CiteProof reports for a manuscript

| Problem | Rule |
| --- | --- |
| A citation names a key that is not in the bibliography | [CP-COV-001](rules.html#CP-COV-001) |
| A bibliography entry is never cited | [CP-COV-002](rules.html#CP-COV-002) |
| No citation could be found in the manuscript (for example an image-only PDF) | [CP-COV-003](rules.html#CP-COV-003) |
| The printed reference differs from what the chosen style renders | [CP-STYLE-001](rules.html#CP-STYLE-001) |
| Citations are out of the order the style requires | [CP-STYLE-002](rules.html#CP-STYLE-002) |
| The numbering of the reference list has a gap | [CP-STYLE-006](rules.html#CP-STYLE-006) |
| Two references carry the same label | [CP-STYLE-007](rules.html#CP-STYLE-007) |
| The reference list is not sorted as the style requires | [CP-STYLE-008](rules.html#CP-STYLE-008) |
| A reference read from a PDF or `.bbl` was split or joined with low confidence | [CP-EXT-001](rules.html#CP-EXT-001) |

Every reference is also verified against the registries, as for a `.bib` file: see [fake references](fake-references.html), [DOIs](check-dois.html) and [retracted papers](retracted-references.html).

## Checking a PDF

CiteProof reads the reference list of a PDF that contains text, splits it into references, and marks each with the confidence of that split. Uncertain ones are reported ([CP-EXT-001](rules.html#CP-EXT-001)) rather than guessed. To turn the reference list of a PDF into a `.bib` file without looking anything up:

```bash
citeproof extract paper.pdf
```

Entries below the `--min-confidence` level (default `medium`) go to `review-required.bib` instead of `extracted.bib`; none is dropped.

## Citation styles

CiteProof renders your references with the style you name and compares the result with the reference list printed in the PDF or `.bbl`. It uses BibTeX styles (`.bst`, such as `plain`, `IEEEtran`, `splncs04` or `ACM-Reference-Format`) from your TeX installation, and CSL styles from the bundled collection (`csl:ieee`, `csl:apa` and others).

```bash
citeproof render refs.bib --style IEEEtran --compare paper.pdf
```

Rendering needs TeX (or pandoc for CSL output in document formats). The Docker image has both; `citeproof engines` shows what your computer has. Without them the style comparison is reported as unavailable ([CP-STYLE-004](rules.html#CP-STYLE-004)), and every other check still runs.

## Limits

- **The browser edition cannot run TeX or pandoc**, so it reports the style comparison as unavailable. Use the desktop app with TeX installed, the Python package, or Docker for it.
- **A scanned PDF without a text layer cannot be read.** CiteProof says so instead of guessing.
- **Author-year PDFs.** In a PDF whose reference list has no labels, not every citation can be matched to its reference, so uncited references are not reported there ([CP-COV-002](rules.html#CP-COV-002)).
- **biblatex styles.** Rendering with biblatex/biber styles is not supported yet and is reported as unavailable. The `.bcf` and `.bbl` files of a biblatex document are still read.
- **No link to your editor.** CiteProof does not connect to Overleaf or another editor; it reads the files you give it.

## Questions

### Can I check an Overleaf project?

Yes, through its files. Download the project as a `.zip` and drop it on the browser edition, or unpack it and run `citeproof check` on the folder. CiteProof does not log in to Overleaf.

### Do I need to compile the paper first?

No. A `.tex` file brings in the bibliography it names. After a compile, the `.aux`, `.bcf` and `.bbl` files add the citations LaTeX recorded and the reference list it printed.

### Which files can I check?

`.bib` bibliographies (BibTeX and biblatex), LaTeX sources (`.tex`), the files LaTeX produces (`.aux`, `.bcf`, `.bbl`), and PDFs of papers that contain text. The browser edition and the web interface also accept a `.zip` of the paper's folder.

## Related guides

| Task | Guide |
| --- | --- |
| Fake or hallucinated citations | [Check a paper for fake or hallucinated citations](fake-references.html) |
| A pasted list, or one in a `.txt`, `.docx` or `.odt` file | [Check a reference list](reference-lists.html) |
| A DOI that points to another paper, or does not exist | [Check the DOIs in a BibTeX file](check-dois.html) |
| Retracted or withdrawn works in the reference list | [Find retracted papers in a reference list](retracted-references.html) |
| Duplicate entries, missing fields, broken syntax | [Find duplicate and incomplete BibTeX entries](bibtex-duplicates.html) |
| References checked on every push | [Use in CI](ci.html) |
| How often the verdicts are right | [How accurate is CiteProof?](accuracy.html) |
