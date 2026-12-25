# Quick start

{% if server %}The quickest way needs nothing at all: paste your reference list or add your paper's files on the [home page](./) of this server, which runs the check here and keeps it in a private session that the server deletes a while after your last visit. Beyond that, there{% else %}There{% endif %} are four ways to run CiteProof. They give the same results for the same files, settings and recorded evidence, so pick the one that is easiest for you.

| Your situation | Use |
| --- | --- |
{% if server %}| You want a result now, on this server | [The checker on the home page](./) |
{% endif %}| You want to try it now and install nothing{% if server %}, and upload nothing{% endif %} | [Browser edition](#browser-edition) |
| You do not use a terminal, on Windows, macOS or Linux | [Desktop app](#desktop-app) |
| You already use Docker, or you want every feature without installing TeX | [Docker](#docker) |
| You use Python or want the command line (scripts, CI) | [Python package](#python-package) |

Every edition except the browser edition opens the same web interface: a page in your browser that runs on your own computer. Paste your reference list or drop your `.bib`, `.tex` or PDF files on it and press **Start check**.

## Browser edition

Works on any system with an up-to-date browser (Chrome, Edge, Firefox or Safari).

{% if has_browser %}
1. [Open the browser edition]({{ browser_href }}).
{% else %}
1. Open the browser edition from the CiteProof website (it is not part of this build of the website).
{% endif %}
2. Wait until the page says it is ready. The first visit downloads the program once (some tens of megabytes); later visits start quickly from your browser's cache.
3. Paste your reference list, or drag your `.bib`, `.tex`, `.aux`, `.bbl` or PDF files onto the page, and press **Start check**.
4. Read the report on the page and save the files you need.

Your files never leave your browser. Only the minimum needed to look a reference up is sent to the registries (see [Privacy](privacy.html)). A browser cannot run TeX or other programs, so rendering with a BibTeX `.bst` style and pandoc output are shown as "unavailable: needs TeX"; every other check works.

## Desktop app

No Python or other software needed. Starting it runs CiteProof on your computer and opens it in your default browser. It listens only on your own computer (`127.0.0.1`), and it stops when you close its window.

{% if repository %}
Download the file for your system from the [latest release]({{ repository.releases }}).
{% else %}
Download the file for your system from the **Releases** page of the CiteProof repository.
{% endif %}

Each download is a folder packed as one file, with a short `QUICKSTART.txt` inside. A `SHA256SUMS` file next to the downloads lets you check that a download is complete and unchanged.

### Desktop app on Windows

1. Download the Windows `.zip` file, right-click it and choose **Extract All**.
2. Open the extracted folder, then the `citeproof-...-windows-x64` folder inside it, and double-click `citeproof.exe`. Do not start it from inside the zip file without extracting it: it needs the `_internal` folder next to it.
3. If Windows says it protected your PC, choose **More info**, then **Run anyway**. Windows remembers this choice.
4. A small window shows the address, and your browser opens CiteProof. Keep the window open while you work; close it to quit.

### Desktop app on macOS

1. Download the macOS file for your Mac: **Apple silicon** (M1 and later) or **Intel**. To check, open the Apple menu, then **About This Mac**.
2. Double-click the download to unzip it, open the folder and double-click `citeproof`.
3. The first time, macOS says it cannot check the developer. Choose **Done**, then open **System Settings**, **Privacy & Security**, scroll down and click **Open Anyway** next to the message about `citeproof`, and confirm with your password. (Since macOS 15, right-click > **Open** no longer skips this check.)
4. Your browser opens CiteProof. Close the small window that opened with it to quit.

If macOS keeps asking about other files in the folder, approve the whole folder at once in Terminal: type `xattr -dr com.apple.quarantine ` (with a space at the end), drag the unzipped folder onto the Terminal window and press Enter.

The desktop app needs macOS 15 or later. On older versions use the browser edition or Docker.

### Desktop app on Linux

Unpack the download and start the program from a terminal:

```bash
tar -xzf citeproof-*-linux-x64.tar.gz
./citeproof-*-linux-x64/citeproof
```

Your browser opens CiteProof. Press Ctrl+C in the terminal to quit. If your browser does not open by itself, copy the address the program prints into it.

The desktop app is also the full command-line tool. It is not on your `PATH`, so run it from its own folder: `./citeproof check refs.bib` in a terminal opened in that folder on Linux and macOS, or `.\citeproof.exe check refs.bib` in PowerShell on Windows (in File Explorer, type `powershell` into the folder's address bar to open one there). It then works like the `citeproof` command below.

## Docker

The Docker image has every feature: TeX Live for `.bst` style rendering, the sandbox and pandoc. Install [Docker Desktop](https://docs.docker.com/get-docker/) (Windows, macOS) or Docker Engine (Linux), then run one command:

{% if repository %}
```bash
docker run --rm -p 127.0.0.1:8000:8000 -v citeproof-data:/data {{ repository.image }}
```
{% else %}
```bash
docker run --rm -p 127.0.0.1:8000:8000 -v citeproof-data:/data ghcr.io/<owner>/citeproof
```

Replace `<owner>` with the GitHub account that publishes CiteProof.
{% endif %}

Then open <http://127.0.0.1:8000/> in your browser. Stop it with Ctrl+C. The `127.0.0.1:` part keeps CiteProof reachable from your own computer only, and the `citeproof-data` volume keeps your projects and cache between runs.

{% if repository %}
With Docker Compose, download [`compose.yaml`]({{ repository.compose_file }}) into an empty folder and run `docker compose up` there; `docker compose down` stops it.
{% else %}
With Docker Compose, download `compose.yaml` from the CiteProof repository into an empty folder and run `docker compose up` there; `docker compose down` stops it.
{% endif %}

The commands are the same on Windows (PowerShell), macOS and Linux.

## Python package

For Python 3.12, 3.13 or 3.14 on Windows, macOS or Linux. Installing CiteProof as a tool with [pipx](https://pipx.pypa.io/) or [uv](https://docs.astral.sh/uv/) keeps it separate from your other Python packages.

### Python on Windows

In PowerShell:

```powershell
py -m pip install --user pipx
py -m pipx ensurepath
# close and reopen PowerShell, then:
pipx install citeproof
```

Or, with uv: `uv tool install citeproof`.

### Python on macOS

In Terminal, with [Homebrew](https://brew.sh/):

```bash
brew install pipx
pipx ensurepath
pipx install citeproof
```

Or, with uv: `uv tool install citeproof`. The prebuilt packages need macOS 15 or later.

### Python on Linux

```bash
# Debian, Ubuntu (on Fedora: sudo dnf install pipx)
sudo apt install pipx
pipx ensurepath
pipx install citeproof
```

Or, with uv: `uv tool install citeproof`.

If `pipx install citeproof` cannot find the package, download the wheel (`citeproof-<version>-py3-none-any.whl`) from the **Releases** page and install that file instead: `pipx install ./citeproof-<version>-py3-none-any.whl` (or `uv tool install` with the same file).

### First check

From the folder of your paper:

```bash
# a bibliography
citeproof check refs.bib
# a LaTeX paper and the bibliography it uses
citeproof check paper.tex
# the PDF of a paper
citeproof check paper.pdf
# a reference list in any style: APA, MLA, IEEE, Harvard, Vancouver, Chicago and others (.txt, .docx, .odt)
citeproof check refs.txt
# a reference list typed or pasted into the terminal: paste the list, then Ctrl-D; on Windows Ctrl-Z, Enter
citeproof check -
# a reference list from the clipboard on macOS (on Linux: xclip -selection clipboard -o | citeproof check -)
pbpaste | citeproof check -
# the web interface, at http://127.0.0.1:8000/
citeproof serve
```

The reports are written to `citeproof-out/`; open `report.html`. `citeproof --help` lists every command.

In this version a pasted reference list (or a `.txt`, `.docx` or `.odt` list) read as Harvard, Chicago author-date, MLA or Chicago notes-bibliography is checked in full, with or without a DOI; a list read as any other style is checked by DOI only. A reference that cannot be read reliably is never accused or changed, and one that cannot be read at all is listed as not checked. A `.bib` file, LaTeX source or PDF is checked in full in every style. See [Check a reference list](reference-lists.html) and [How accurate is CiteProof?](accuracy.html).

What to look for in the report, task by task: [a pasted reference list](reference-lists.html), [fake or hallucinated citations](fake-references.html), [DOIs](check-dois.html), [retracted papers](retracted-references.html), [a LaTeX paper or its PDF before submission](latex-pdf-references.html), and [duplicate or incomplete entries](bibtex-duplicates.html).

`pip install citeproof` works too, preferably inside a virtual environment.

### Check a conference paper (NeurIPS, ICML, ICLR, ACL, ACM, IEEE, Springer LNCS)

CiteProof checks a conference paper from its LaTeX project, whatever the venue's template: the citations in the `.tex` files, the `.bib` file and, after a compile, the `.aux` and `.bbl` files.

- **The whole project.** From Overleaf, choose **File**, then **Download**, then **Download as source (.zip)**, and add the `.zip` to the web interface or the browser edition. On your computer, give the project folder.
- **The `.bib` file alone**, when you only want the references verified: the citation checks (keys cited but missing, entries never cited) then do not run.
- **The venue's own style.** Give the template's `.bst` file with `--style` to compare the printed reference list with it. This needs TeX, and a style file of your own runs inside an operating-system sandbox; on a computer without one (Windows, or Linux without bubblewrap) add `--allow-unsandboxed-styles`.

```bash
# the project folder, compiled once so that the .aux and .bbl files are there
citeproof check paper-folder/
# the same, comparing the reference list with the template's style file
citeproof check paper-folder/ --style paper-folder/icml2026.bst
# the bibliography alone
citeproof check paper-folder/refs.bib
```

Many papers of these venues have no DOI. CiteProof then looks them up by title, authors and year in the registries that offer a title search: Crossref, DBLP, OpenAlex, Semantic Scholar and DataCite; how often that succeeds for these venues has not been measured. The order to fix things in is on [Check LaTeX and PDF references before submission](latex-pdf-references.html#before-you-submit).

## Optional extras

- **TeX** (TeX Live, MacTeX or MiKTeX) lets the desktop app and the Python package render your `.bst` style and compare it with your PDF. On Linux, CiteProof runs BibTeX inside the `bubblewrap` sandbox when it is installed (`sudo apt install bubblewrap`).
- **pandoc** adds CSL output in document formats: `pipx install "citeproof[pandoc]"`.

Without them those checks say "unavailable"; nothing else changes. `citeproof engines` shows what was found.

## Faster registry answers

Registry lookups work without any account. Setting a contact email gives you the registries' faster "polite" service. It is sent only to the registries that ask for one, and only when you set it:

```bash
# where your configuration lives
citeproof config show
# Linux and macOS
export CITEPROOF_CONTACT_EMAIL=you@example.org
# Windows PowerShell
$env:CITEPROOF_CONTACT_EMAIL = "you@example.org"
```

The web interface has the same setting on its **Settings** page.

## Updating and removing

| Edition | Update | Remove |
| --- | --- | --- |
| Browser edition | reload the page | clear the site data in your browser |
| Desktop app | download the new file | delete the file |
| Docker | `docker pull` the image again | `docker image rm` the image |
| pipx | `pipx upgrade citeproof` | `pipx uninstall citeproof` |
| uv | `uv tool upgrade citeproof` | `uv tool uninstall citeproof` |
