# Golden scenario `extract_pdf_tex`

A PDF, its LaTeX source and its `.bib`, analysed together and replayed from a recorded
snapshot. The run reads all three inputs, aligns the four printed references of the PDF with
their `.bib` entries (no hyperref, so by metadata), resolves the five `\cite` commands to both
the `.bib` entries and the printed references, verifies all nine records and runs the rules.

## Inputs (`project/`)

- `paper.tex` and `refs.bib` were written for this scenario. They are original test data with
  no third-party content and are distributed under the project's MIT licence; every `.bib`
  entry describes a real publication (bibliographic facts only).
  `hochreiter1997long` is deliberately not cited.
- `paper.pdf` (sha256 `54df0cf9...cdf7a`) was built with TeX Live 2026 (pdfTeX 1.40.29,
  BibTeX 0.99e) from those two files:

  ```bash
  export SOURCE_DATE_EPOCH=1765411200 FORCE_SOURCE_DATE=1
  pdflatex paper.tex && bibtex paper && pdflatex paper.tex && pdflatex paper.tex
  ```

  The `.tex` omits the creation date and the trailer id, so a rebuild with the same TeX Live
  gives the same bytes. Only the PDF is committed (no `.aux`, `.bbl` or log).
  The PDF is likewise MIT licensed; it embeds subsets of the Computer Modern fonts shipped with
  TeX Live, whose licence permits embedding in redistributed documents.

## Provenance of `snapshot.cpsnap`

- Recorded live on 2026-12-13 with
  `CITEPROOF_LIVE=1 .venv/bin/python -m tests.golden.extract_pdf_tex.scenario record`.
- as_of 2026-12-11, default configuration, no contact email and no API keys, generic
  User-Agent.
- Snapshot id `72e7c40532a5...` (see the history below; first recording `8b5b799afea1...`).
- 18 HTTP exchanges, all status 200: Crossref 9, OpenAlex 6, DBLP 2, doi.org/ra 1.
- The bodies are the registries' responses, unmodified. A test checks that the recorded URLs
  carry no credential parameters.

## Stages

`scenario.STAGES` lists the stages that run: ingest, parse, normalize, align, retrieve,
resolve, verdict and rules. They are the `check` stages without duplicates, consistency,
render, corrections, statistics and report, which this release does not provide yet. When
those stages exist, switch the scenario to the plain `check` command and regenerate.

## Updating

1. Re-record the snapshot with the command above (live answers change over time).
2. Regenerate `expected/result.json` with
   `CITEPROOF_UPDATE_GOLDEN=1 .venv/bin/pytest tests/golden/extract_pdf_tex`.
3. Review the diff before committing.

## Re-recording history

- First recording: 19 exchanges (snapshot `8b5b799afea1...`).
- Rebuilt on 2026-12-26 from an online run answered from the first recording, as the version
  that made it; only the two requests that recording lacked were sent live (DBLP, no contact
  email, no API keys). Both are DBLP searches for "Attention Is All You Need": a match that only
  the merged OpenAlex work W2626778328 holds no longer stops the search
  (VERIFICATION_PROTOCOL.md section 9.4), and DBLP's proceedings record confirms the cited
  NeurIPS paper, so `vaswani2017attention` and the PDF's reference to it move from `UNVERIFIED`
  to `VERIFIED`. Three exchanges of the first recording (doi.org/ra, DataCite and the OpenAlex
  DOI lookup of `10.48550/arxiv.1706.03762`) are no longer in the bundle: the run has not made
  them since the OpenAlex mapping keeps that arXiv DOI as a `location` relation
  (`openalex.mixed_versions@1`). Every remaining body is unchanged.
