# CiteProof

**CiteProof is a free, open-source, rule-based reference checker that verifies BibTeX, LaTeX
and PDF references and pasted reference lists against scholarly registries and flags likely
fabricated, wrong or retracted citations.** Check every reference in your paper before you submit it. No AI, and your
manuscript is never sent to a registry.

Check references online, guides and browser edition: <https://citeproof.usask.ca> ·
Desktop app downloads: <https://github.com/Roy101/CiteProof/releases> ·
Python package: <https://pypi.org/project/citeproof/> ·
Container image: `ghcr.io/roy101/citeproof`

CiteProof reads your bibliography (`.bib`), your LaTeX source (`.tex`, `.aux`, `.bcf`, `.bbl`),
the PDF of your paper, or a reference list you paste or give as `.txt`, `.docx` or `.odt`
(APA, MLA, IEEE, Harvard, Vancouver, Chicago and others; Harvard, Chicago and MLA are checked
in full, other styles by DOI only in 0.2.4), and checks each reference against Crossref,
DataCite, OpenAlex, DBLP, arXiv, Semantic Scholar, PubMed, Europe PMC, doi.org and Retraction
Watch. It tells you:

- which references are **verified**, which have **wrong or missing details** (authors, year,
  title, venue, pages, DOI), and which **could not be found anywhere** and need a closer look;
- which cited works have been **retracted** or corrected;
- which references may be **fake or hallucinated**: a DOI that belongs to another work, details
  mixed from two papers, or a work no registry knows (graded with care: "not found" alone is
  never called fake);
- **duplicates** in your bibliography and **citations** that point nowhere or are never used;
- whether your reference list matches the **citation style** you chose;
- the exact **BibTeX corrections**, each backed by the registry record it came from.

Results come as an HTML report you can open in any browser, plus JSON, CSV, SARIF and corrected
BibTeX files. CiteProof never changes your files: corrections are written to copies, and you
decide what to apply.

### What makes it different

- **No AI, no guessing.** CiteProof uses fixed, documented rules only. There is no machine
  learning, no language model and no generated text anywhere in it. Every correction comes from
  a registry record; nothing is invented.
- **Same input, same answer.** The same files, settings and recorded evidence always give the
  same result, down to the last byte, on Windows, macOS, Linux, in Docker and in the browser.
  Each run carries a `result_hash` that proves it.
- **Fair to your references.** A reference that a search did not find is never called fake.
  Registries that are down or slow count as "unavailable", not as "not found", and a reference
  is only marked *likely fabricated* when several independent signals agree.
- **Private.** Your manuscript stays on your computer. The only data sent to a registry is the
  minimum needed to look a reference up: a DOI or other public identifier, or a title with author
  surnames and a year. The command line, desktop app, Docker image and REST API never send
  usage data and need no sign-up and no CiteProof or vendor account; the only accounts are the
  optional local ones you create on your own server with `citeproof users add`. (The public
  server at citeproof.usask.ca keeps daily totals of visits and checks, without cookies and
  without keeping any address; the browser edition is not counted. See its privacy page.)

## Four ways to use CiteProof

Pick whichever suits you; they all give the same results.

### 1. In your browser, nothing to install

Open the CiteProof website (the GitHub Pages site of this repository), paste your reference
list into the box on the home page and choose **Check in your browser**; or choose **Open in
browser** and drag your `.bib`, `.tex` or PDF files (or a `.txt`, `.docx` or `.odt` reference
list) onto the page. Press **Start check**. The
whole program runs inside your browser: your files are never uploaded anywhere. The first visit
downloads the program once; after that it starts quickly.

A browser cannot run TeX or other programs, so the checks that need them (rendering with a
BibTeX `.bst` style, pandoc output) are shown as "unavailable" there. For a pasted list the
browser edition gives the report, the corrected list and the list of problems as downloads;
choosing which changes go into the corrected list, one reference at a time, needs the web
interface (desktop app, Docker or `citeproof serve`).

### 2. Desktop app: download and double-click

Download the CiteProof file for your system (Windows, macOS on Apple silicon or Intel, or
Linux) from the [Releases page](https://github.com/Roy101/CiteProof/releases) of this
repository and unzip it. It starts CiteProof on your
own computer and opens it in your default web browser. No Python or other software is needed,
and CiteProof keeps running on your computer only, until you close its window. The
`QUICKSTART.txt` file in the folder says the same in more detail.

- **Windows:** right-click the zip file and choose **Extract All**. Open the extracted folder,
  then the `citeproof-...-windows-x64` folder inside it, and double-click `citeproof.exe`. Do not
  start it from inside the zip file: it needs the `_internal` folder next to it. If SmartScreen
  warns about a new download, choose **More info**, then **Run anyway**.
- **macOS (15 or later):** double-click the zip file, open the folder and double-click
  `citeproof`. The first time, macOS says it cannot check the developer: choose **Done**, open
  **System Settings > Privacy & Security**, scroll down and choose **Open Anyway** next to the
  message about `citeproof`, then confirm with your password. (Since macOS 15, right-click >
  **Open** no longer skips this check.) If macOS keeps asking about the files inside the folder,
  open Terminal and run `xattr -dr com.apple.quarantine ` followed by the folder (drag the folder
  onto the Terminal window to type its path), then start `citeproof` again.
- **Linux:** unpack the `.tar.gz` file, open a terminal in the folder and run `./citeproof`.

### 3. Docker: one command, every feature

If you have [Docker](https://docs.docker.com/get-docker/), the CiteProof image includes TeX Live
(for `.bst` style rendering), the sandbox and pandoc. Download `compose.yaml` from the latest
release on the **Releases** page into an empty folder and run:

```bash
docker compose up
```

Then open <http://127.0.0.1:8000/> in your browser. Stop it with Ctrl+C or
`docker compose down`. Without Compose, one command does the same:
`docker run --rm -p 127.0.0.1:8000:8000 -v citeproof-data:/data ghcr.io/OWNER/REPOSITORY`
(the image name in lower case). From a checkout of this repository, `docker compose up --build`
builds the image locally first.

### 4. Python package (command line and web UI)

With Python 3.12, 3.13 or 3.14 on Windows, macOS or Linux, install CiteProof as a tool with
[pipx](https://pipx.pypa.io/) or [uv](https://docs.astral.sh/uv/):

```bash
pipx install citeproof        # or: uv tool install citeproof
```

Every release also attaches the wheel to its **Releases** page; you can install that file
directly, for example `pipx install ./citeproof-<version>-py3-none-any.whl` after downloading it.

Then check a paper from its folder:

```bash
citeproof check refs.bib                  # a bibliography
citeproof check paper.tex                 # a LaTeX paper and the bibliography it uses
citeproof check paper.pdf                 # the PDF of a paper
citeproof check my-paper-folder/          # everything CiteProof finds in a folder
citeproof check refs.txt                  # a reference list in any style (also .docx, .odt)
citeproof check -                         # paste the list, then Ctrl-D; on Windows Ctrl-Z, Enter
pbpaste | citeproof check -               # the reference list on the clipboard (macOS)
```

A reference list may be in any common style: APA, MLA, IEEE, Harvard, Vancouver, Chicago,
and the ACM, Springer and Elsevier styles, which are detected. Add
`--read-as apa` (or `mla`, `harvard`, `chicago` for Chicago author-date, `ieee`, `vancouver`) if the
style is not detected. A `.txt`, `.docx` or `.odt` file is read only when you name it: a folder scan never picks
one up. The web interface, the desktop app and the browser edition have a **Paste references**
tab with a *Paste your reference list* box for the same lists (by default up to 500 references or 200,000
characters).

In version 0.2.4 a pasted list (or a `.txt`, `.docx` or `.odt` list) read as Harvard, Chicago
author-date, MLA or Chicago notes-bibliography is checked in full, with or without a DOI: each
reference is read into its authors, title, year, venue and DOI and looked up like a `.bib` entry.
A list read as any other style (APA, IEEE, Vancouver, ACM, Springer, Elsevier and others) is
checked by DOI only: on the held-out test (EVALUATION.md, section 13.32) five of ten styles passed
(these four and APA), and APA lists stay checked by DOI only because most Springer lists, which did
not pass, are read as APA. In a list checked by DOI only, a reference is never called
fabricated, a reference without a DOI is listed but not checked, and no detail is written into
the corrected list. In every style, a reference CiteProof cannot read reliably is never accused
or changed: if only its DOI was read, it is looked up by that DOI and you compare by hand. One
it cannot read at all is listed as "not checked" with the reason and copied into the corrected
list unchanged. The corrected list (`references.corrected.txt`) keeps your style and your text;
only the details a registry record corrects are written in, and the changes to look at, such as
a replaced DOI, are marked "Review". For a full check in any style, give CiteProof the `.bib`
file, the LaTeX source or the PDF of your paper.

The reports are written to `citeproof-out/` (open `report.html`). Or start the web interface,
which works exactly like the desktop app:

```bash
citeproof serve                           # then open http://127.0.0.1:8000/
```

`pip install citeproof` works too, preferably inside a virtual environment. The web interface is
part of every install; `pip install "citeproof[api]"` is accepted for older instructions.

Optional extras: a TeX distribution (TeX Live or MiKTeX) lets CiteProof render your `.bst` style
and compare it with your PDF, and `pip install "citeproof[pandoc]"` adds pandoc for CSL output in
document formats. Without them those checks say "unavailable"; nothing else changes.

On macOS, the prebuilt packages need macOS 15 or later. On older macOS versions, use the
browser edition or Docker.

### A server for several people

To let colleagues use one CiteProof server, give each of them an account, so that people see
only their own projects and runs:

```bash
citeproof users add alice --users serve-users.toml     # prints Alice's access code once
citeproof serve --host 0.0.0.0 --users serve-users.toml
```

Without `--users`, a server on another address gives each browser its own private workspace
(clearing the cookies loses it). `--token CODE` alone makes one workspace shared by everyone
who knows the code.

What a hosted server keeps, and for how long: each person's uploaded files, checks, reports
and saved registry answers, in their own folder on the server only. A private session's
workspace is deleted by the server 2 hours after its last visit (`--session-hours N` changes
it; never while one of its checks is running); an account's workspace stays until its owner
deletes it. Everyone can delete their own at once with "Delete my checks now" at the foot of
every page (or `DELETE /api/v1/workspace`).

To run such a server behind nginx with HTTPS, use the ready files in [`deploy/`](deploy/):
an nginx site file, a `docker run` script, a systemd unit for a Python install without
Docker, and a cleanup job; [`deploy/README.md`](deploy/README.md) goes through it step by
step. See the privacy page of the documentation for details.

## Everyday use

| Task | Command |
| --- | --- |
| Check without contacting any registry (cached answers only) | `citeproof check refs.bib --offline` |
| Choose report formats | `citeproof check refs.bib --format html,csv,sarif` |
| Fail a CI job on errors | `citeproof check refs.bib main.tex --format sarif --fail-on error` |
| Check on every push with GitHub Actions | `uses: Roy101/CiteProof@v0.2.4` with `files: refs.bib main.tex` ([details](https://citeproof.usask.ca/ci.html)) |
| Review proposed corrections | `citeproof fix refs.bib` (shows the diff; `--write` saves a corrected copy) |
| Find duplicate entries | `citeproof dedupe refs.bib` |
| Render your style and compare | `citeproof render refs.bib --style plain` |
| Repeat a run exactly | `citeproof check refs.bib --replay run.cpsnap --strict` |
| See all commands | `citeproof --help` |

Registry lookups work without any account. Setting a contact email
(`CITEPROOF_CONTACT_EMAIL=you@example.org`, or `network.contact_email` in the user
configuration) gives you the registries' faster "polite" service.

### Where CiteProof keeps its files

| | Linux | macOS | Windows |
| --- | --- | --- | --- |
| User configuration (`config.toml`) | `~/.config/citeproof` | `~/Library/Application Support/citeproof` | `%APPDATA%\citeproof` |
| Cache, evidence and snapshots | `~/.cache/citeproof` | `~/Library/Caches/citeproof` | `%LOCALAPPDATA%\citeproof\Cache` |
| Projects created in the web interface | `~/.local/share/citeproof/projects` | `~/Library/Application Support/citeproof/projects` | `%LOCALAPPDATA%\citeproof\projects` |

`XDG_CONFIG_HOME`, `XDG_CACHE_HOME` and `XDG_DATA_HOME` override these on every system. A
project's own settings live in `citeproof.toml` next to the paper, and its state in the
`.citeproof/` folder there.

## Guides

Step-by-step guides on the website, one per task:

- [Check a reference list](https://citeproof.usask.ca/reference-lists.html): pasted, or as
  `.txt`, `.docx` or `.odt`, in APA, MLA, IEEE, Harvard, Vancouver, Chicago, ACM, Springer or Elsevier style
- [How to check a paper for fake or hallucinated citations](https://citeproof.usask.ca/fake-references.html)
- [How to check the DOIs in a BibTeX file](https://citeproof.usask.ca/check-dois.html)
- [How to find retracted papers in your reference list](https://citeproof.usask.ca/retracted-references.html)
- [How to check LaTeX and PDF references before submission](https://citeproof.usask.ca/latex-pdf-references.html)
- [How to find duplicate and incomplete BibTeX entries](https://citeproof.usask.ca/bibtex-duplicates.html)
- [How accurate is CiteProof?](https://citeproof.usask.ca/accuracy.html): the held-out test
  results, with the details in [EVALUATION.md](EVALUATION.md#fresh-held-out-test-split-benchmark-v2-scored-once).

## Documentation

- [Product specification](docs/SPEC.md): everything CiteProof checks.
- [Verification protocol](VERIFICATION_PROTOCOL.md): how a reference is graded, signal by signal.
- [Rule specification](RULE_SPECIFICATION.md): the rule format and the catalogue of every finding.
- [Statistics](docs/STATISTICS.md): the definitions of every metric in the reports.
- [Architecture](ARCHITECTURE.md): how CiteProof is built, its data model and its guarantees.
- [Requirements](REQUIREMENTS.md) and [evaluation](EVALUATION.md): what is promised and how it
  is measured.

## Development

CiteProof is written in Python 3.12+ and uses [uv](https://docs.astral.sh/uv/):

```bash
uv sync --extra dev --extra api --extra pandoc --extra server
.venv/bin/pytest                                   # the offline test suite
.venv/bin/ruff check src tests && .venv/bin/mypy src
```

Tests that need TeX Live, bubblewrap or pandoc skip themselves when the tool is missing; tests
that talk to the real registries run only with `CITEPROOF_LIVE=1`. Continuous integration runs
the suite on Linux, macOS and Windows with Python 3.12, 3.13 and 3.14, and installs the built
packages on each system to check that they give the same `result_hash`.

[CONTRIBUTING.md](CONTRIBUTING.md) describes the layout of the code, the rules every change follows
(determinism, evidence, privacy, no AI at runtime) and how to add a provider, a rule or a style.

## Citing CiteProof

If you use CiteProof in your research, please cite it. [CITATION.cff](CITATION.cff) holds the
citation metadata; GitHub shows them under "Cite this repository" on the repository page.

## Licence

CiteProof is released under the [MIT licence](LICENSE). It ships unmodified third-party data
files under their own terms: CSL citation styles and locales (CC BY-SA 3.0), journal
abbreviation lists (CC0 and U.S. public domain) and an English word list (SCOWL licence). See the
`NOTICE` files in `src/citeproof/data`.

---

Made with ♥ for researchers around the world by [Palash Roy](https://palashroy.me/) at the
[Software Research Lab](https://srlab.usask.ca/) and the
[Interactive Software Engineering Lab](https://ise.usask.ca/)
