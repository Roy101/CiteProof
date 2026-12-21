# Changelog

All notable changes to CiteProof. Versions follow [semantic versioning](https://semver.org/).

## 0.2.0 (2026-12-21)

### Reference lists

- A reference list can now be pasted into a *Paste your reference list* box, in the browser
  edition, the desktop app and the web interface, or given as a `.txt`, `.docx` or `.odt`
  file. On the command line, name the file (`citeproof check refs.txt`) or give `-` to read the
  list from standard input. A folder scan never picks up these files. One check takes up to
  500 references or 200,000 characters.
- A list read as Harvard or Chicago author-date is checked in full, with or without a DOI: each
  reference is read into its authors, title, year, venue and DOI and looked up like a `.bib`
  entry.
- A list read as any other style (APA, MLA, IEEE, Vancouver, Chicago notes-bibliography, ACM,
  Springer, Elsevier and others) is checked by DOI only in this version: each reference with a
  DOI is looked up by that DOI, no reference is called fabricated, a reference without a DOI is
  listed but not checked, and no detail is written into the corrected list. Only these two of
  ten styles passed the held-out test (EVALUATION.md, section 13.30). For a full check in any
  style, check the `.bib` file, the LaTeX source or the PDF.
- A reference that cannot be read reliably is never accused or changed. A partly read
  reference (only its DOI read reliably) is looked up by that DOI and nothing found through it
  is written in: compare by hand. A reference that cannot be read at all is listed as not
  checked, with the reason.
- The style is detected from the references. *Read as* (`--read-as`) reads a list as APA, MLA,
  IEEE, Harvard, Vancouver or Chicago author-date instead.
- A corrected list (`references.corrected.txt`): the same references in the same order and in
  your own style, with only the details a registry record corrects written in. Changes that
  need your judgement are marked Review; in the web interface each change can be left out.
  A list of problems (`references.annotated.txt`) and a `.bib` file of the list are written
  too.

### Web interface and hosted server

- Private sessions: on a server reached by other people, each browser gets its own workspace
  without an account. It is deleted 2 hours after its last visit (`citeproof serve
  --session-hours`, and `citeproof serve-cleanup` for a cron job).
- "Delete my checks now" erases the visitor's workspace at once, after a confirmation step.
- Hosted server edition: `deploy/` holds an nginx site file with its error pages, a
  `docker run` script, a systemd unit, a cleanup cron job and a runbook (`deploy/README.md`).
  The server limits checks per browser and per network address (`serve
  --checks-per-address`), gives each check one time budget for all its PDFs, and answers
  "busy" with status 503 and `Retry-After`. The visitor's address is kept only as an in-memory
  keyed hash for the per-address limit; it is never logged or stored.
- A waiting check lost in a server restart now shows "This check did not start" with a button
  to start again.

### Website and apps

- Redesigned website: the home page starts with the paste box, and guide pages cover the
  common tasks, among them a new "Check a reference list" page; the guide to fake references
  also covers hallucinated citations.
- Redesigned web interface, browser edition and HTML report: a calmer result headline, a
  Reference list table with the result of each reference in plain words, and red used only
  for *Likely fabricated*.
- New closing line on every surface: "Made with ♥ for researchers around the world by Palash
  Roy at the Software Research Lab and the Interactive Software Engineering Lab".

### Benchmark

- corpus-v3: a new held-out test of pasted lists, scored once with a rule written down before
  the test. 535 written-out lists with 18,770 references in ten styles, and 25 real reference
  lists with 438 references. No real reference was called fabricated (0 of 968 and 0 of 438).
  Harvard and Chicago author-date passed; the other eight styles did not. The results per
  style are on the accuracy page and in EVALUATION.md, section 13.30.

### Other changes

- When a snapshot is replayed, the requests are built as the version that recorded it built
  them, so snapshots recorded by 0.1.0 replay unchanged.

## 0.1.0 (2026-12-17)

First release.
