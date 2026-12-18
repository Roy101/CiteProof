# CiteProof

**CiteProof is a free, open-source, rule-based reference checker that verifies BibTeX, LaTeX
and PDF references against scholarly registries and flags likely fabricated, wrong or retracted
citations.** Check every reference in your paper before you submit it. No AI, and your
manuscript is never sent to a registry.

Website and browser edition: <https://citeproof.palashroy.me> ·
Python package: <https://pypi.org/project/citeproof/> ·
Container image: `ghcr.io/roy101/citeproof`

CiteProof reads your bibliography (`.bib`), your LaTeX source (`.tex`, `.aux`, `.bcf`, `.bbl`) or
the PDF of your paper, and checks each reference against Crossref, DataCite, OpenAlex, DBLP,
arXiv, Semantic Scholar, PubMed, Europe PMC, doi.org and Retraction Watch. It tells you:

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
  optional local ones you create on your own server with `citeproof users add`. (The website can count anonymous visits and finished checks
  in its browser edition, without cookies; see its privacy page.)

## Four ways to use CiteProof

Pick whichever suits you; they all give the same results.

### 1. In your browser, nothing to install

Open the CiteProof website (the GitHub Pages site of this repository) and choose **Open the
browser edition**. Drag your `.bib`, `.tex` or PDF files onto the page and press **Check**. The
whole program runs inside your browser: your files are never uploaded anywhere. The first visit
downloads the program once; after that it starts quickly.

A browser cannot run TeX or other programs, so the checks that need them (rendering with a
BibTeX `.bst` style, pandoc output) are shown as "unavailable" there.

### 2. Desktop app: download and double-click

Download the CiteProof file for your system (Windows, macOS on Apple silicon or Intel, or
Linux) from the **Releases** page of this repository and unzip it. It starts CiteProof on your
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
```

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
(clearing the cookies loses it; `citeproof serve-cleanup` removes old ones). `--token CODE`
alone makes one workspace shared by everyone who knows the code. See the privacy page of the
documentation for details.

## Everyday use

| Task | Command |
| --- | --- |
| Check without contacting any registry (cached answers only) | `citeproof check refs.bib --offline` |
| Choose report formats | `citeproof check refs.bib --format html,csv,sarif` |
| Fail a CI job on errors | `citeproof check refs.bib main.tex --format sarif --fail-on error` |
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

- [How to check a BibTeX file for fake or hallucinated references](https://citeproof.palashroy.me/fake-references.html)
- [How to check the DOIs in a BibTeX file](https://citeproof.palashroy.me/check-dois.html)
- [How to find retracted papers in your reference list](https://citeproof.palashroy.me/retracted-references.html)
- [How to check LaTeX and PDF references before submission](https://citeproof.palashroy.me/latex-pdf-references.html)
- [How to find duplicate and incomplete BibTeX entries](https://citeproof.palashroy.me/bibtex-duplicates.html)
- [How accurate is CiteProof?](https://citeproof.palashroy.me/accuracy.html): the held-out test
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
uv sync --extra dev --extra api --extra pandoc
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
