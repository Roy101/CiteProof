# Changelog

All notable changes to CiteProof. Versions follow [semantic versioning](https://semver.org/).

## 0.2.3 (2026-12-26)

### Precision fix: author lists

- An author list whose given names are right but whose family names are wrong is no longer
  accepted as a match. Earlier versions treated two names written without a comma
  (`Ashish Smith` and `Ashish Vaswani`, `A. Smith` and `A. Vaswani`, `Wei Wang` and
  `Wei Zhang`, and the same names written family-first, `Smith Ashish` or `Smith A`) as
  agreeing whenever their given names were equal, because the alternate family-first reading
  of a two-word name (kept so that `Zhang Wei` matches `Wei Zhang`) was compared with the other
  name's given name. A reference with the right title and venue could then be reported
  VERIFIED even with the first author, or most authors, wrong. This was a precision bug in
  every earlier version. The family-first reading now agrees with the other name only when its
  other word fits that name's given name as well (VERIFICATION_PROTOCOL.md section 8.2 step 6).
  Such references are now reported as not confirmed or as a metadata mismatch. Names written
  in another order (`Zhang Wei`, `Zhang W.`, `Wei Zhang`, `Zhang, Wei`), with initials
  (`A. Vaswani`, `Vaswani A`) or as `Family, Given` still agree.
- A reference whose family names are only romanized differently from the record's on every
  author (`Wei Chang` for `Wei Zhang`, `Jae Lee` for `Jae Yi`), or written family-first with a
  two-word given name and no comma (`Zhang Wei Ming`), is no longer certified through the given
  names, and it is not called a suspected hybrid either: names that may be one person are never
  counted as evidence of another work's authors (section 8.2 step 8). Such references are now
  UNVERIFIED or UNRESOLVED; earlier versions reported many of them VERIFIED.
- Duplicate detection uses the same comparison: two entries of one title whose authors share
  only their given names are no longer grouped as duplicates, and one no longer lends the
  other its author list.
- The author comparison shown in the trace now lists each author's family name. It showed the
  alphabetically first of each author's keys, which for a registry name written "Given Family"
  was often the given name (the comparison itself used every key). The comparator is now
  `authors.family_sequence@2`.

### Conference papers without a DOI

- A paper without a DOI (common for NeurIPS, ICML, ICLR, AAAI, IJCAI and ACL Anthology papers)
  whose only match was an OpenAlex work that merges the arXiv preprint with the published paper
  was left UNVERIFIED, because the search stopped before asking DBLP. The search now goes on
  to the registries of record after OpenAlex in the work kind's order (for a conference paper,
  DBLP) while that is so, and DBLP's record of the published paper confirms it: such
  references are now VERIFIED, or VERIFIED_WITH_CORRECTIONS when details such as the pages are
  missing, or METADATA_MISMATCH when the reference states something the record contradicts.
  Example: "Attention Is All You Need" (NeurIPS 2017), cited without a DOI.
- DBLP's proceedings record is treated as the published half of the merged OpenAlex work
  (`resolve.merged_work_version@1`), not as a second, competing work, so most of these
  references are no longer reported AMBIGUOUS when DBLP's record does not name the arXiv id. A
  few still are, when DBLP and OpenAlex list different authors.
- The confirmation is strict. DBLP's record must be a match for the reference under the usual
  rules, and it must agree with the merged work on the exact title, every author's family
  name, the venue and the year (at most one year apart). It must be a journal or proceedings
  article of a registry of record (Crossref, DataCite, DBLP, arXiv, PubMed): a sibling paper
  with a similar title ("Faster ..." for "Fast ..."), a data set or software deposit, a book, a
  journal extension or a paper at another conference never confirms it, and a record that
  agrees with the reference less well than the merged work on title, year or venue (a student
  abstract or workshop paper with the same title) never replaces it as the match. A preprint record (DBLP's CoRR record, arXiv's DataCite record) never
  confirms a citation that states the published paper's volume, pages or venue
  (`verdict.merged_versions_preprint@1`). Semantic Scholar and plugin search providers are not
  asked to confirm, and when DBLP cannot be reached the reference stays UNVERIFIED, never
  LIKELY_FABRICATED.
- Such a reference sends one more search to each registry of record left in its plan (for a
  conference paper, one DBLP search), and no other request. Replaying a 0.2.2 benchmark
  deposit with `--strict` therefore needs 0.2.2: 0.2.3 asks for requests the deposit does not
  hold.

## 0.2.2 (2026-12-25)

### Reference lists

- A list read as MLA or Chicago notes-bibliography is now checked in full, with or without a
  DOI, like a list read as Harvard or Chicago author-date. Lists read as any other style (APA,
  IEEE, Vancouver, ACM, Springer, Elsevier and the styles that are not recognised) stay checked
  by DOI only. The decision comes from a new held-out test (EVALUATION.md, section 13.32),
  written before the test was run: five of ten styles passed it (Harvard, Chicago author-date,
  Chicago notes-bibliography, MLA and APA). ACM, Elsevier Harvard and IEEE each made a wrong
  statement about a real reference, and ACM, Elsevier Harvard, Springer and Vancouver misread
  more than 1 reference in 200 that they read as clear. APA lists stay checked by DOI only
  because most Springer lists are read as APA.
- A DOI that belongs to another work is no longer written into the corrected list. The DOI of
  the matching work is reported so you can compare by hand. A DOI found by a search is never
  written in either: only details from the record of the reference's own DOI are (in practice
  pages, volume and issue).
- A reference whose venue reading ran into another field (a part numeral, "In", a person's
  name) is neither accused nor changed.
- A pasted reference is called METADATA_MISMATCH only when the difference is confirmed
  independently of the reading. Differences of form are reported, not charged: another
  romanisation of a name (Wu and Woo, Yi and Lee, Sherbakov and Shcherbakov), short family
  names, authors listed in another order, standard venue abbreviations (Proc., A&A, IEEE
  TGRS), a proceedings record that names its series, a subtitle after ". " or a dash, a
  number written as a word, a part number, and a registry year far from the printed one.
- One work with an author problem is no longer reported as two works (HYBRID_SUSPECTED) when
  the title, venue, year and locators agree.
- A reference whose printed DOI does not resolve is not called fabricated when an indexed work
  agrees on its authors, year, volume and first page, for example when the title is printed in
  another language.
- The reader lowers its confidence in a title that starts with what reads as the rest of an
  author list (undotted initials, name particles such as von or van der, group authors, names
  such as Ó Briain) or ends with an imprint, a part numeral or prose after a locator. Such a
  reference is checked by its DOI only, or listed as not checked.
- More title boundaries are treated as uncertain: a title that ends in a locator label
  (`v.`, `p.`), in a volume before an abbreviated journal (Bluebook), in an abbreviated journal
  cut at its first full stop (AGU, Copernicus), in initials, or that holds a translator's or
  editor's note, a part number before a comma or a word broken at a line end. Names glued
  together are now found with accented letters too.
- A paper whose registry record lists only a group (a consortium, collaboration or
  investigators byline) is not accused when the reference names the writing committee.
- A reference whose DOI record holds the title in another language is not reported as two
  works when another work carries the printed title; a title in a non-Latin script is not
  called fabricated because a search for it finds nothing.
- A DOI of another part of a series (Part I for a printed Part II) is not linked, and nothing is
  written from it. Pages that only touch at one page no longer count as agreeing, so an erratum
  deposited with the article's title does not change the issue or the pages. Volume, issue and
  pages are not written while the title differs.
- An abbreviated last page is written in full when the short form would be misread
  (`1299–1308`, not `1299–308`).
- No journal is suggested as an addition when the reference prints a venue that was not read.
- A reference that prints the English title of a work registered under its original-language
  title is not said to carry a DOI of another work when most printed names differ from the
  record's only in form (a one-letter slip, one part of a compound name, `oe` for `ø`).
- More romanisations of a name are one person: `ts`/`c` (Kuznecov), `ju`/`yu`, `w`/`v`,
  `tsch`/`ch`, Hepburn and Kunrei Japanese (Tsuchiya, Tutiya), Jeong, Jung and Chung.
- A venue printed with a place or edition in brackets (`Lancet (London, England)`, `J. Phys.
  (Paris)`) or a place after an abbreviation is not charged as another venue.
- An exact title by other people in the same journal (a special-issue introduction, a reply,
  an annual report) in another year, volume or issue is no longer reported as a second work.
- A transliterated original-language title (`Uderzhanie azota ...`) with a mistyped DOI is not
  called fabricated.
- Volume, issue and pages are written only from a record that names the printed journal; a
  volume or issue only from a journal article's record (a proceedings record's volume counts
  the series). A printed range inside or around the record's range with no end page in common
  (a pinpoint citation) is not changed. IEEE pages followed by the year are now corrected like
  the volume and issue. A volume or issue printed but not read is not suggested as missing.
- The reader no longer takes the opening of an anonymous work's title (`Vitamin D: ...`) for
  its author; a group author after a semicolon (Vancouver), upper-case family names joined by
  `a`, `och`, `y` and the like (ISO 690), a title ending in a unit or part numeral (`45 °C.`,
  `, I.`), names printed family first without a comma and a title in single quotes that holds
  quoted words all lower the reading's confidence instead of producing a wrong field. So do a
  venue that ends with a volume or a supplement or holds the editors' names, and a title that
  ends with a note such as `(5 volumes.)`.
- In a list with one reference per line, a line after a line that ends in a DOI starts a new
  reference when it opens with a capital, so a reference that opens oddly is not merged with
  the one before it.

### Website and web interface

- The home page says what CiteProof checks in its heading and first lines, names the
  registries, and shows the measured result of the held-out test with a link to Accuracy.
- The website and the checker share one top bar (Guides, Quick start, Accuracy, FAQ, About, a
  Source code link and a Check references button).
- About says who makes CiteProof and where, and gives a BibTeX entry to cite it.
- Usage numbers: where this server counts visits, the usage page shows the visits, finished
  checks and countries it counted, with their definitions and known errors, and says that
  nothing is counted when counting is off. Once a week of counts with a finished check exists,
  the home page also shows the finished checks and their countries; About says what is
  counted and links to the usage page. The static website and the desktop app show no
  numbers.
- Guides for computer-science papers: venue policies on references (with their sources and
  the date they were read), Overleaf projects, undefined citations, a list to work through
  before submitting, a check of a conference template's own `.bst`, Google Scholar BibTeX
  faults and arXiv preprints that have been published.
- The table of reference styles and what is checked is built from the program's own list;
  a list in a style checked by DOI only says so beside the result.
- Result pages: "Download corrected .bib" is a button above the other downloads; finding messages show DOIs
  without BibTeX braces, without internal code names and with "reference 1" for a numbered
  list; a reference that was not found, or whose identifier points elsewhere, shows "What to
  do" with title searches on DBLP and Crossref (opened only by the user); the Error chip is
  red; on a phone the run sections wrap and affected keys are listed one per line.
- Structured data: AboutPage and breadcrumbs for About, guide pages as articles, a fixed
  first publication date, the labs and the university as the source organisation.

### Usage counting on the public server

- `citeproof serve --usage-dir DIR` (environment `CITEPROOF_USAGE_DIR`; a public server with
  private sessions only, not on Windows) keeps daily totals of visits, page views and checks
  in `DIR/usage.json`: no cookie, no script, no outside service, and no address or user-agent
  string written anywhere. A visit is a page of the website, the checker or the About page
  opened by a browser, counted once a day per network address through a keyed hash whose key
  is replaced at midnight UTC. Crawlers, link previews, prefetches, files, the REST API, error
  pages and browsers that send Global Privacy Control or Do Not Track are not counted as
  visits. Checks are counted when they start and when they end, with the country of the
  request that started them (country unknown when that request sent Global Privacy Control or
  Do Not Track).
- Countries come from the IP to Country Lite database by DB-IP (CC BY 4.0), kept in the same
  folder: `citeproof data fetch ip-country --dir DIR` gets the current month. The running
  server picks a new file up within 10 minutes. Without the file, or without the optional
  `server` extra (`maxminddb`), every country is unknown.
- `GET /api/v1/usage` gives the public numbers: totals since counting started, the last 30
  days, and visits and finished checks by continent and country, with the dates they cover.
  The privacy page of the server build says exactly what the server counts, filled in by the
  server itself, and the Markdown copies of the pages point to it.
- `citeproof usage show | check | reset` (an operator's command, hidden from the short help)
  prints the totals, checks the file and the database, or starts the totals again and keeps
  the former file.
- `deploy/docker-run.sh` counts into `$DATA_DIR/usage` (`COUNT_VISITS=0` turns it off),
  fetches the country database once and writes a monthly job for it; the systemd unit and
  `deploy/README.md` ("Usage counting") do the same for a virtual environment.

### Benchmark

- Benchmark v4: pool generation 4, corpus-v4 (54 cases, 1,132 references; a paste track of 535
  lists with 18,663 references in ten styles and eleven kinds of copy) and test-real-2 (75 real
  reference lists, 2,166 references, from journals no earlier set used), disjoint from every
  earlier corpus and development set. Scored once, with the scorer frozen beforehand.
- corpus-v1, corpus-v2 and corpus-v3, with test-real, are development data from 0.2.2 on.

## 0.2.1 (2026-12-24)

This release changes where CiteProof is served and adds an About page; reading and checking
references are unchanged from 0.2.0.

### Web interface

- An About page (`/about`, linked in the top bar and the footer) says what CiteProof does, how
  it checks a reference, what it can read, how to use it, what each verdict means, what the
  server keeps and for how long, and where to get the desktop app, the Python package, the
  Docker image and the source.
- A first visit to New check shows three short steps above the form.
- `deploy/docker-run.sh` stops with a clear message when its argument looks like a version
  (`0.2.1`, `v0.2.1`): the only argument is the public host name, and the version is the
  checked-out release.

### Website: one public address

- The public home of CiteProof is now <https://citeproof.usask.ca>: the checker, and beside it
  the whole website (guides, accuracy, FAQ, privacy, rule reference, usage, the browser
  edition) at the same addresses it had before. The release image carries the website, and
  `citeproof serve --site-dir DIR` (environment `CITEPROOF_SITE_DIR`) serves it; the server
  update (`deploy/README.md`, *Updating*) stays one command and updates both.
- The website's files need no sign-in and no session and set no cookie. The documentation
  pages keep their strict Content-Security-Policy (no script), now also sent as a header; the
  browser edition gets its own policy under `/browser/` only. Every other answer of the server
  except `/` and `/about` carries `X-Robots-Tag: noindex`.
- On the server, `/` and `/about` carry a description, a canonical address and link-preview
  tags, `/` also the structured data and optional search-engine verification tags
  (`CITEPROOF_GOOGLE_SITE_VERIFICATION`, `CITEPROOF_BING_SITE_VERIFICATION`). A visitor without
  checks sees what CiteProof is beside the New check form. `robots.txt` and `sitemap.xml` list
  the public pages only, never the REST API or anyone's checks.
- `scripts/build_site.py --layout server|redirect`. The server build never counts visits; its
  usage numbers are read when the release image is built. The former address,
  citeproof.palashroy.me, now holds only pages that send every visitor to the same page at
  the new address (`pages.yml`, run by hand).
- The canonical address, the package's home page and documentation links, `CITATION.cff`, the
  container label, the README and the User-Agent of every registry request now name
  `https://citeproof.usask.ca`.
- nginx (`deploy/nginx/citeproof.conf`) also compresses WebAssembly, Markdown, text, XML and
  the web manifest: install the file again after the update (optional; the website works
  without it).
- `deploy/docker-run.sh` gives the website folder as `CITEPROOF_SITE_DIR`, which older images
  ignore; a rollback checks out the older release's tag and runs its own script
  (`deploy/README.md`, *Updating*). The first-installation steps name this release.
- An address no route of the server answers gets the not-found page without a private
  session, and a file of the website at an address of the checker is left out at start-up
  with a warning. The Docker workflow, run by hand, builds and checks the image with the
  website before a release.
- The README links the release downloads.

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
