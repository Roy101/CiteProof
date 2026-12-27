# Golden scenario `verify_bib`

`refs.bib` has 40 entries. Between them they reach every verdict of the decision table in
VERIFICATION_PROTOCOL.md section 7.1. `scenario.EXPECTED_VERDICTS` lists the verdict expected
for each key.

## Provenance of `snapshot.cpsnap`

- Recorded live on 2026-12-12 with `CITEPROOF_LIVE=1 .venv/bin/python -m tests.golden.verify_bib.scenario record`.
- Command `verify`, as_of 2026-12-11, default configuration (Semantic Scholar, PubMed and Europe
  PMC enabled, as in 1.0).
- No contact email and no API keys were configured. The User-Agent was the generic
  `CiteProof/<version> (+https://github.com/citeproof/citeproof)`.
- Snapshot id `8a251e39c9b00a0c13a53782e443926492e8dd7bb85899ab0701392265976a90` (87 exchanges:
  86 of the 88 first recorded and one DBLP search recorded on 2026-12-26; see the history below).
- 88 HTTP exchanges recorded:

  | Provider | Exchanges |
  |---|---|
  | crossref | 27 (200) |
  | openalex | 25 (200) |
  | dblp | 12 (200) |
  | semanticscholar | 11 (3 x 200, 7 x 404, 1 x 429: the keyless pool) |
  | datacite | 7 (6 x 200, 1 x 404) |
  | doi.org/ra | 3 (200) |
  | arxiv | 1 (200) |
  | pubmed | 1 (200) |
  | europepmc | 1 (200) |

  The Semantic Scholar 429 answer is kept as recorded: it makes Semantic Scholar's coverage
  row `unavailable(rate_limited)` for that search. Semantic Scholar is not in the provider
  relevance table, so this does not change any verdict.
- No Retraction Watch dataset was installed. Its coverage row is therefore
  `unavailable(disabled)`, and the retraction status of the Wakefield entries comes from the
  registries' own update notices.
- The bodies are the registries' responses, unmodified. A test checks that the recorded URLs
  carry no credential parameters. A scan of the recording found no e-mail addresses in any body.

The fabricated entries use identifiers that did not resolve on the recording date:
`10.1038/s41586-019-9999-z`, `10.1016/j.cell.2020.99.999`, `10.1016/j.jtbi.2019.99.017` and arXiv
`2401.99999`.

Two entries exercise specific rows:

- `elsewhere2018pmid` carries PMID 29999991, which PubMed resolves to an unrelated paper
  (`ID_POINTS_ELSEWHERE`).
- `unresolved2019notitle` has an unregistered DOI and no title, so no search can be made and
  fewer than two relevant registries are reachable (`UNRESOLVED`, row 9).

## Updating

1. Re-record the snapshot with the command above. Live answers change over time, so the
   verdicts can move.
2. Compare the new verdicts with `EXPECTED_VERDICTS`.
3. Regenerate `expected/result.json` with
   `CITEPROOF_UPDATE_GOLDEN=1 .venv/bin/pytest tests/golden/verify_bib`.
4. Review the diff before committing.

## Re-recording history

- First recording: 87 exchanges (snapshot `aad131c7...`).
- Re-recorded the same day after the query plan started consulting Europe PMC for every
  biomedical work (VERIFICATION_PROTOCOL.md section 9.1 step 5): an entry with a PMID and no
  PMCID is now also looked up at Europe PMC by its PMID, which the first recording did not
  contain. `elsewhere2018pmid` therefore gains a Europe PMC coverage row and a second
  `id.resolves_to_other_work` signal from the Europe PMC record (same independence group, so
  it counts once). Every verdict is unchanged. The other differences are live-answer drift:
  Semantic Scholar's keyless pool answered 429 for one search instead of three, which only
  moves which coverage rows of that (non-relevant) provider are `unavailable(rate_limited)`,
  and the evidence ids (and so the evidence order) of re-fetched bodies.
- Reduced to 86 exchanges (snapshot `c4e46e57...`) without contacting any registry: the
  OpenAlex work W2626778328 carries the arXiv DOI of "Attention Is All You Need" while its
  primary location is NeurIPS, so the mapping now keeps that DOI as a `location` relation
  (`openalex.mixed_versions@1`). The DOI is then no longer confirmed by the relation lookup, and
  its two exchanges (doi.org/ra and the OpenAlex DOI lookup for `10.48550/arxiv.1706.03762`)
  are no longer made. The bundle was rebuilt from an online run answered from the previous
  recording; every remaining body is unchanged.
- No re-recording. `vaswani2017short` moved from `METADATA_MISMATCH` to `UNVERIFIED` when
  values held only by an aggregator stopped being enough to state a mismatch
  (`verdict.aggregator_values@1`, VERIFICATION_PROTOCOL.md section 14.1). The only record that
  matches it is the OpenAlex work; the full author list and the pages come from OpenAlex alone,
  and no registry of record (Crossref, DataCite, DBLP) answered with the same work. The entry is
  now reported as not confirmed instead of as a mismatch, and no author or pages correction is
  proposed from the OpenAlex record. `lecun2015science` still covers row 8.
- One DBLP exchange added (snapshot `8a251e39...`), recorded live on 2026-12-26 without contact
  email or API keys; every other request was answered from the previous recording and no other
  body changed. The OpenAlex work W2626778328 merges the arXiv preprint of "Attention Is All You
  Need" with the NeurIPS paper, and a match only such a work holds no longer stops the search
  (VERIFICATION_PROTOCOL.md section 9.4), so `vaswani2017short` now asks DBLP. DBLP returns the
  proceedings record `conf/nips/VaswaniSPUJGKP17`, the published half of the merged work
  (`resolve.merged_work_version@1`), and it moves from `UNVERIFIED` to `METADATA_MISMATCH`: the
  entry lists three of the eight authors without `and others`, which a registry of record now
  confirms (author and pages corrections are proposed from DBLP's record). `hybrid2017attention`
  (three other people under the same title) stays `UNVERIFIED`: DBLP finds nothing for its first
  author.
- No re-recording. `authors.family_sequence@1` became `@2` (a given name read in swapped order
  no longer agrees with the other side's given name, VERIFICATION_PROTOCOL.md section 8.2 step
  6) and the trace shows each author's primary family key (`lecun; bengio; hinton` instead of
  `lecun; bengio; geoffrey`). No verdict changed.
