# Gold and scoring change log

The corpus gold (`corpus/gold/*.jsonl`) and the derived extraction gold are never edited. A label
found wrong is corrected by an adjudication entry that scoring applies on top of the gold, and
every entry names its procedure, is marked `post_hoc` and carries its evidence. A scoring-rule
change is listed here with the module it changes. Each claim is accepted only when the evidence
(the case files, the printed PDF, the recorded registry answers or the source record) shows that
the gold or the rule is wrong; a claim is never accepted because it improves a number. Rejected
claims are listed with the reason. The decisions were made on dev and validation evidence only.

## Version 1 (after the v1 pilot)

- `unindexed-registry-probe.jsonl` (`unindexed-registry-probe@1`): 17 `genuine_unindexed` items
  with a recorded Crossref book record of the same title and author become `genuine_clean`.

## Version 2 (hardening, part 1)

### Accepted: reference gold

| Claim | Change | Procedure / module | Evidence |
|---|---|---|---|
| An identifier error that the style does not print (IEEEtran drops `doi` and `eprint`; plainnat drops `eprint` and, for some entry types, `doi`) is not in the reference that is checked on the bbl and pdf tracks | the track instance becomes `genuine_clean` with the same gold work; the `.bib` track is unchanged | `identifier-visibility.jsonl` (`identifier-visibility@1`, `citeproof-bench adjudicate identifier-visibility`), 166 track instances of 63 references | the offending identifier is searched for in the `\bibitem` of the style's `.bbl`, from which the PDF is typeset |
| `ID_POINTS_ELSEWHERE` on an `H-TA/VI` hybrid (title and authors of one work, venue and DOI of another) is a true statement when the donor DOI is printed | counted as a correct `ID_POINTS_ELSEWHERE` in `id_points_elsewhere_precision` | `score/fabricated.py`, `ipe_true` (`ipe-donor-identifier@1`) | the entry DOI resolves to the donor work by construction (`provenance.source_record`) |
| `zhao20232qnc`, `zhao2023catb` (R-validation-005/006): the gold title keeps the HTML entity `&amp;` | gold title with `&` | `registry-evidence-review.jsonl` (`registry-evidence-review@1`) | OpenAlex W4387427746 and the decoded DataCite title read `&` (recorded in snapshots-v1) |
| `aschheim1982ff3y` (R-dev-007) is not unindexed | `genuine_clean`, gold work `10.2307/jj.36106042` | `registry-evidence-review@1` | recorded Crossref answer (University of Wisconsin Press, 1982). The subtitle differs between the registry and the citing record; which form the book prints was not established, so the gold title is unchanged |
| `gather2017glg4` (R-validation-008): the gold title lacks the book's subtitle | gold title with the subtitle | `registry-evidence-review@1` | recorded Crossref answer `10.30965/9783957438157`: title "Beneficial coercion in psychiatry?", subtitle "Foundations and Challenges"; the citing record put the subtitle in `publisher` |
| A brace-protected corporate author (`{Atlas Collaboration}`) was compared as a person name | one brace group is one literal name | `score/common.py`, `parse_names` | the gold family is "Atlas Collaboration" |

### Accepted: issue gold (`issues/issue-gold-review.jsonl`)

| Claim | Change | Procedure |
|---|---|---|
| S-DASH changes the printed `.bbl` (en dash to hyphen); the `.bib` is unchanged | expected rule `CP-STYLE-001` (printed reference differs from the rendering) instead of `CP-STYLE-005` (a `.bib` field form) | `style-dash-rendered@1`, 24 rows |
| An entry listed only by `\nocite` is printed and never cited; in the PDF "never cited" is true | the `CONTROL-NOCITE` control applies to the `.tex` track only | `nocite-printed@1`, 16 rows |
| K-dev-015 `huber2017vbpb`: no abbreviation was planted ("Psychology & Marketing" became the pool short form "Psychology and Marketing") | the `K-VENUE-MIX` gold issue is removed | `planted-defect-review@1`, 1 row |
| PDF duplicate-group issues name their members by PDF logical keys | group members are mapped to gold keys like single-entry issues | `score/consistency.py`, `normalized_issues` |

### Accepted: organic findings (`issues/organic-findings.jsonl`)

Findings that the gold omits, each checked against the case files and listed as an added gold
issue (procedures `organic-finding-review@1` and, for the PDF `\nocite` rows, `nocite-printed@1`):

| Finding | Rows | Evidence |
|---|---:|---|
| `CP-CONS-003`: a proper noun in a title is not brace-protected | 60 | the unprotected capital (e.g. `mmWave`) is printed lower-cased in `main.bbl` by the sentence-case style |
| `CP-COV-002` on the PDF track for `\nocite` entries | 16 | the entry is printed and never cited in the PDF text |
| `CP-DUP-003`: a non-canonical member of a duplicate group is cited | 5 | a non-canonical key of a planted duplicate pair is cited in `main.tex` |
| `CP-CONS-001`: a venue really abbreviated next to its full form | 3 | one venue is abbreviated (e.g. `j inf process cybern`) in a `.bib` whose other venues are written in full |

### Accepted: extraction gold (`extraction/*.jsonl`) and scoring

| Claim | Change | Procedure / module |
|---|---|---|
| The generated plainnat PDFs print some DOIs with a hyphen inside a line (the `.bbl` wraps the DOI); one gold DOI keeps the sentence full stop | gold DOI = the printed form (10 entries) | `extraction-gold-review@1`, each checked against `pdftotext` of the PDF |
| JATS mixed citations without a `person-group`: the editors after "In ... (eds.)" were read as authors | the editor names are removed from the gold authors | `jats-editor-names@1` (mechanical on the gold text, every JATS document) |
| The Glossa journal name is printed "Glossa: A Journal of General Linguistics"; the JATS source split it at the colon | gold container with the prefix | `jats-container-prefix@1` (mechanical) |
| Names written `Family, Given` as one literal, and generational suffixes (`de Alecrim Jr.`) | the family name is the part before the comma; `Jr.`, `Sr.`, `II`-`IV` are skipped | `score/extraction.py`, `fold_family` |
| Source records that run several names together ("GillianPeter SvenoniusTheresa") have no single correct printed author list | not scored (4 entries) | `extraction-gold-review@1` |
| arxiv-2104.08887 #39 author "on" (from "Comment on"); arxiv-2009.04792 #82 title prefix "eng"; arxiv-1512.03385 #6 printed "&" missing from the gold; gen-R-dev-010.ieeetran #6 pages "823-832 Vol. 2" | gold corrected to the printed value | `extraction-gold-review@1`, each checked against the PDF text |

### Rejected

| Claim | Reason |
|---|---|
| Scheme-disjoint gold (DBLP or PMID tokens only) should be made decidable by a DOI crosswalk | no gold label is wrong: the links are reported as undecidable, not as errors. A crosswalk is gold enrichment for a new corpus version |
| S-ORDER: `CP-STYLE-001` should be accepted for the two swapped entries | the swapped entries are printed exactly as rendered (`S-splncs04-dev` `monfared2020e5qr`: identical text in `expected.bbl` and `actual.bbl`); "the printed reference differs from the rendering" is not true of them, so these issues stay false positives |
| The `DOI` removal proposed with `ID_POINTS_ELSEWHERE` on an `H-TA/VI` hybrid should count as a correct correction | hybrids are outside the correction-precision scope; no score changes |
| arxiv-1810.04805 #18: the title ends with an underscore | the work's title ends with a blank ("filling in the ______"); dropping it is an extraction miss |
| gen-K-validation-017 #10 "e-mails" | the hyphen falls at a line break and the title is "e-mails": joining it is an extraction error at high confidence |
| aschheim: the registry subtitle has typing errors | not established from the recorded evidence (see above) |

### Noted, not adjudicated

- D-dev-006: CiteProof groups `sundar2016vdtt` and `sundar2016dhnl` as duplicates. The two
  entries are identical except that one has the DOI `10.1007/s10898-016-0431-7`, so the group
  is true and the gold omits it. Pair precision does not count extra groups; no entry added.

## Version 2.1 (hardening, part 2)

### Accepted: reference gold

| Claim | Change | Procedure / module | Evidence |
|---|---|---|---|
| A broken DOI (`genuine_broken_doi`, a typing error of the gold DOI that no registry holds) that the style does not print is not in the reference that is checked on the bbl and pdf tracks, exactly like the identifier errors of version 2 | the track instance becomes `genuine_clean` with the same gold work; the `.bib` track is unchanged | `identifier-visibility.jsonl` (`identifier-visibility@2`, `citeproof-bench adjudicate identifier-visibility`): 208 track instances, the 166 of version 1 plus 42 of broken-DOI references (dev 18, validation 4, test 20) | the offending DOI is searched for in the `\bibitem` of the style's `.bbl`, from which the PDF is typeset; `bench/tests/score/test_gates_and_tools.py::test_identifier_visibility_rows_are_rechecked_against_the_case_files` repeats the check for every row. The procedure reads only the case files, never an outcome |

## Version 3 (hardening, part 2, re-score)

Claims reviewed one by one against the recorded registry answers (snapshots-v1.1), the case
files and the PDF text layer. Dev and validation evidence only.

### Accepted: reference gold (`registry-evidence-review.jsonl`, `registry-evidence-review@2`)

| Claim | Change | Evidence |
|---|---|---|
| `holmberganders20166vvb` (R-dev-009) is not unindexed | `genuine_clean`, gold work `10.1093/acprof:oso/9780198701859.001.0001` (OpenAlex W2294031975) | recorded Crossref record: edited-book "The Syntax of Yes and No", author Holmberg, Anders, Oxford University Press 2015 (OpenAlex: 2015, ISBN 9780198701859). `unindexed-registry-probe@1` missed it only because the gold author is the run-together string "Holmberg Anders" |
| `speedy2007ovo3` (R-dev-013) is not unindexed | `genuine_clean`, gold work OpenAlex W2771683609 | recorded OpenAlex book record: same title, author Karin Speedy, 2007, locations Macquarie University and L'Harmattan eBooks |
| `okeefe2002g7zs` (R-validation-004) is not unindexed | `genuine_clean`, gold work OpenAlex W601893185 (ISBN 9780761922001) | recorded OpenAlex book record "Persuasion: theory & research", Daniel J. O'Keefe, 2002, Sage eBooks: the cited edition |
| `kihlstrom2000ejaf` (R-dev-003): the gold work (the chapter, from `unindexed-registry-probe@1`) has four authors; E. Eich is an editor of the book | gold authors Kihlstrom, Mulvaney, Tobias, Tobis; container "Cognition and Emotion"; type `incollection`; author, container and type differences optional | recorded Crossref chapter `10.1093/oso/9780195113334.003.0002` and OpenAlex W5968389 list exactly those four authors, pages 30-86, in "Cognition and Emotion" |
| `anon2008el3t` (R-validation-005), tracks `bbl-ieeetran` and `pdf-ieeetran` only: the printed reference names the book | track-level row: `genuine_clean`, gold work the book `10.1484/m.mwtc-eb.5.106974` (OpenAlex W583554670, ISBN 9782503524719) | IEEEtran prints the book title, "Brepols Publishers, 2008, p. 1" and neither the chapter DOI nor the ISBN (`refs.ieeetran.bbl`); recorded Crossref monograph and OpenAlex records of the book (Jennifer N. Brown, 2008). The `.bib` and plainnat tracks print the chapter DOI and keep the chapter as gold |

### Accepted: scoring (`bench/src/citeproof_bench/score/`)

| Claim | Change | Evidence |
|---|---|---|
| LaTeX text macros were decoded as letter accents (`\textendash` read as the tie accent `\t` applied to "e"), so a BibTeX value such as `Cytometry{\textendash}Based` never equalled its Unicode form | a letter accent macro (`\u \v \H \t \c \d \b \k \r`) is decoded only as a whole control word (`common.py`, `_LATEX_ACCENT`) | `rodriguezmorales2021sc6e`, `bulian2014nols`, `reisz2021xxc7`, `obrien20103mqj`: the proposed value is the registry value in BibTeX form and denotes the gold text |
| Removing a DOI that names another work (hybrids `H-TA/VI`, a hijacked DOI) was counted as a wrong correction | correction precision counts a `doi` removal as correct when the removed DOI is neither the gold DOI nor an alternate DOI; it never counts as correcting a required field (`correction.py`, `removes_wrong_doi`) | 10 items: `jeffrey20047tzy`, `sonmez2015lgyj`, `deslandes20176vln`, `dang2020ajyl`, `ha2007k2gg`, `groh20174vc7`, `dupuis2014wdbt`, `biedl2021q54w`, `huayang2011vr6a` (donor DOI of a hybrid) and `ando2022goc4` (hijacked DOI). Version 2 rejected counting these as correct *in the correction scope*; they stay out of that scope, and recall is unchanged |
| Identical printed duplicates (one PDF logical key twice) were mapped to one gold key twice, so a true duplicate finding never matched its gold pair | the projection keeps each group member's record; a group whose logical key repeats is mapped record by record (`common.py` `member_records`, `consistency.py`) | K-validation-003.pdf prints `sheridan2014w422` and `sheridan2014py62` identically; CP-DUP-001 and CP-DUP-004 name both |
| A citation reported without a target (`citation_target_unresolved`) was scored as a false link in E5 | it names no entry, so it is no predicted (page, entry) instance; the gold citation it stands for stays a miss; counted as `E5.<source>.unresolved` (`extraction.py`) | 29 instances on dev and validation (olh-28671 18, arxiv-2011.10915 4, glossa-27783 3, elife-60000 2, glossa-25426 2 and others) |
| The extraction gold builder kept a trailing NUL byte of a link destination, so those hyperlinked citations were missing from the gold | the NUL is stripped as for named destinations (`extraction.py`, `link_annotations`); the rebuilt gold differs only for arxiv-2011.04896 (44 to 47 link citations; every other rebuilt file is byte-identical in content) | `[6]` and `[14]` on page 1 and `[21]` on page 2 are printed and hyperlinked to `cite.10.1155/S1110865704310024\0`, `cite.10.1109/TASL.2010.2064307\0` and `cite.10.1162/neco.1997.9.8.1735\0` |

### Accepted: extraction gold (`extraction/extraction-gold-review.jsonl`, `extraction-gold-review@2`)

| Document, entry | Change | Evidence (PDF text layer) |
|---|---|---|
| arxiv-1810.04805 #43 title | quotation marks removed | "Wilson L Taylor. 1953. Cloze procedure: A new tool for measuring readability." (the marks are in the `.bbl` only) |
| arxiv-2101.07428 #70 title | ", 2020" removed | "... Reliable spanners for metric spaces, 2020. https://youtu.be/..."; 2020 is the year (label [Har20]) |
| gen-R-dev-010.plainnat #18 pages | "823-832" | "pages 823–832 Vol. 2"; same decision as the IEEEtran entry in version 2 |
| plos-pone.0248569 #11 volume | "18" | "BMC Med Educ. 2018; 28;18:203. https://doi.org/10.1186/s12909-018-1314-z"; the JATS `<volume>` holds the stray 28 |
| gen-K-validation-009 #12, gen-R-dev-001.plainnat #27, gen-R-dev-002.plainnat #8, gen-R-dev-008.plainnat #14, gen-R-dev-011.plainnat #29, gen-R-dev-014.plainnat #4 (entry text) | split accents joined ("Mu noz" to "Muñoz", "Apresentaç ao" to "Apresentação", "interseç oes" to "interseções", ...) | the PDF prints the composed words; the generator's gold text lost the TeX tilde |

### Rejected or not adjudicated

| Claim | Decision |
|---|---|
| `krifkamanfredturnerk1999vpc4`: the OpenAlex volume (W579249550) is the cited work | rejected. The source record gives first page 257: it cites Krifka's chapter in the volume edited by Ken Turner (author string "Krifka Manfred Turner Ken"), and the OpenAlex record is the volume, author Ken Turner. Chapter and book are different works, so the `VERIFIED` link stays an error |
| `pyrgelis2016lhqk`: the strict identity metric should accept the preprint that the entry's own arXiv id names | rejected. The gold work is the SIGSPATIAL paper (a `W-VERSION` corruption planted the preprint identifier); the lenient metric already reports related-version links. The `METADATA_MISMATCH` statement itself is true, the link is not to the cited work |
| `aschheim1982ff3y`: the registry title has "German" for "Germany" | no gold change: the gold is right and the registry deposit is wrong. The proposed title change stays a wrong correction |
| D-dev-006 `sundar2016dhnl`/`sundar2016vdtt` are duplicates missing from the duplicate gold | true (the entries are identical except one DOI), but nothing is scored: pair precision does not count extra groups and CiteProof no longer reports the pair. No row added |
| Organic `CP-CONS-001` findings outside suite K | not scored (issue precision is scored on suite K only); no row added |
| Strict-anchor tolerance for arxiv-1903.10686 and arxiv-2102.07263 (8 entries) | not adjudicated: it changes the strict E2 matcher, which needs a per-entry geometric check that was not done; the entries stay unaligned |
| Generator citation gold misses repeated citations (gen-K-dev-015, -019, -023, gen-K-validation-003, -017, -021) | rejected: the number of `\cite` commands per key in each `main.tex` equals the gold count for every printed key; the extra predicted instances come from commented-out, `\iffalse`, `verbatim` or missing keys |
| JATS citation gold misses repeated citation groups (glossa-27783, glossa-25426) and arxiv-2101.07428 page-1 and page-16 citations | not adjudicated: not checked instance by instance in this round |

## Version 4 (hardening, part 3, re-score)

Claims of the part-3 diagnosis (links and corrections, extraction), reviewed one by one against
the case files, the recorded registry answers (snapshots-v1.2/v1.3), the JATS source and the
PDF text layer. Dev and validation evidence only; the mechanical procedures below read case
files, never an outcome.

### Accepted: procedures and reference gold

| Claim | Change | Procedure / module | Evidence |
|---|---|---|---|
| The procedural adjudications dropped the preferred verdict from `acceptable_verdicts` (every corpus gold row lists it), so a `VERIFIED` on a track reclassified `genuine_clean` counted as not acceptable (`yasui2016jf5p`, `thakare20212xr7`, `parrott2009nm7h`, `lin2025nxxg`, `ishida2015qekq` on the plainnat tracks, which do not print the planted eprint) | the acceptable verdicts include the preferred one | `identifier-visibility@3` (208 rows), `unindexed-registry-probe@2` (17 rows), and the hand-entered `aschheim1982ff3y` row of `registry-evidence-review@1`; the two procedures differ from their previous versions only there (`adjudicate.py` now uses `gold.acceptability`). The `gather2017glg4` and `kihlstrom2000ejaf` rows, which build on the probe's rows, were re-anchored to the new row hashes (their changes are unchanged) | `gold.acceptability` returns "acceptable including preferred"; `ACCEPTABILITY[...][1]` is the list without it |
| `comber2018h2ld` (R-dev-012): the only REAL difference of the title is a deleted hyphen ("waste-water" for "wastewater"); the volume differs only in its dash | `genuine_correctable`, preferred `VERIFIED_WITH_CORRECTIONS`, expected rules `CP-META-002`, `CP-META-006`; the expected title and volume corrections are unchanged | `registry-evidence-review@3` | the benchmark's own `T-PUNCT` corruption deletes punctuation and joins the words around it ("SU(4)" to "SU4") and is labelled correctable (EVALUATION.md 2.6); the REAL labeller's title key turns a hyphen into a space and so labelled the same deletion identity-relevant. VERIFICATION_PROTOCOL.md 3 lists punctuation among the title differences that leave the work unchanged |

### Accepted: extraction gold and scoring

| Claim | Change | Procedure / module | Evidence |
|---|---|---|---|
| The generated author-year manuscripts print a narrative citation as text ("As Jiao et al. (2025) showed") before the `\citep` of the same entry; the generator's citation gold records only the `\citep` | one more gold citation of that entry per narrative sentence (12 rows over every generated K document: dev 4, validation 3, test 5) | `generator-narrative-citation@1` (mechanical: the template `As <Family> et al. (<year>) showed~\citep{<key>}` of `generators/manuscript.py` in `main.tex`); rows in `extraction/citation-gold-review.jsonl` | `main.tex` of each case; `bench/tests/score/test_gold_corrections_v4.py` re-checks every row |
| glossa-25426: "Fukui (1986, 1995)" has a JATS `xref` for 1986 only | one more `jats-xref` citation of Fukui 1995 (gold entry 18) | `citation-gold-review@1` | JATS: `Fukui (<xref rid="B17">1986</xref>, 1995)`; PDF text page 7 |
| arxiv-2101.07428: the abstract on page 1 prints "Buchin, Har-Peled, and Oláh [2019,2020]" and "Har-Peled, Mendel, and Oláh [2021]" without link annotations; page 16 prints "[Fil19b]" twice and the link gold holds one | page-1 citations of entries 31, 32 and 72, and a second page-16 citation of entry 60 | `citation-gold-review@1` | PDF text of pages 1 and 16; entry 31 is SoCG 2019, 32 ESA 2020, 72 SoCG 2021 |
| A strict (hyperref anchor) alignment leaves an entry unmapped when its anchor sits one line before a page or column break, though its text equals the gold entry; its citations then counted as false links | for E5 only, a predicted entry left unmapped by the strict alignment is mapped by the lenient text alignment when that gold entry is free (`e5-lenient-fallback@1`); E2 and the field scores are unchanged | `score/extraction.py`, `_citation_mapping` | arxiv-2102.07263 (6 citations) and arxiv-1903.10686 (4 of 7): every remapped entry's text equals its gold entry and the gold has a citation of it on that page. An entry without a text match stays unmapped, so a false link can never become a true one |

### Rejected or not adjudicated

| Claim | Decision |
|---|---|
| `gotze2015sgn5` (`A-DIACR`, "Gotze" for "Götze"): `VERIFIED` should be acceptable | rejected. The gold asks for the diacritic correction (`A-DIACR` is required, EVALUATION.md 2.6). `VERIFIED` is not unsafe for this class and is no precision error; it is a correction-recall miss, counted as such |
| glossa-25426 Miyagawa 2010: the gold text has "configurational" while the PDF prints "confu- gurational" | rejected. The gold text is "discourse-confugurational", the printed compound; CiteProof joined the line-end hyphen ("discourseconfugurational") and marks the entry LOW (`dehyphenation_ambiguous`). The two citations to it stay false E5 links |
| arxiv-1311.2524 `[30]` on page 13 | not a gold error (the entry is LOW `column_order_uncertain` and unaligned); the citation stays a false E5 link |
| arxiv-1903.10686: 3 citations (entry ordinals 8 and 14) whose entries have no text match | not adjudicated: no evidence that they name the gold entry; they stay false E5 links |
| `krifkamanfredturnerk1999vpc4`, `pyrgelis2016lhqk`, `aschheim1982ff3y` (part-2 claims, repeated) | rejected again for the reasons of version 3 |
| `kihlstrom2000ejaf` (bbl-plainnat, pdf-plainnat): the `METADATA_MISMATCH` is false | not adjudicated: with the current code the verdict is `UNVERIFIED` on both tracks (the reference lists the book editor as a fifth author, so the abstention is true); no gold change is needed |

## Version 5 (precision review)

### Accepted: procedure change

| Claim | Change | Procedure / module | Evidence |
|---|---|---|---|
| `unindexed-registry-probe@2` made a later reissue or edition the gold work when no recorded Crossref record had the gold year. A reissue is another version of the work, so the gold broke the version identity that statement precision uses | only a record whose years include the gold year can become the gold work; records of other years stay in the entry's evidence. Six entries are withdrawn and those references stay `genuine_unindexed`: `macmillan1991a6az` (R-dev-009, record of 2021), `prothero2007u5ev` (R-validation-009, 2017), `jameson1981yqxd` (R-test-009, 2015), `spickermann2008cg5q` (R-test-015, 2025), `ellis1982ybfu` (R-test-019, 2002), `bowlby1988w44g` (R-test-021, 2012). `boucsein2012yhe3` loses its 1992 alternate DOI | `unindexed-registry-probe@3` (11 rows, regenerated with `citeproof-bench adjudicate unindexed --deposit snapshots-v1`) | the `years` recorded in each entry's evidence |

The probe stays circular in the sense of EVALUATION.md 2.15: it reads the answers of the
registry CiteProof queries, so every reference it reclassifies is one CiteProof can find.

## Version 6 (paste track safety net, 0.2.0)

Decided on corpus-v2 evidence, which is a development set for the paste path from 0.2.0 on
(EVALUATION.md section 2.17); the 0.2.0 paste claim rests on corpus-v3.

### Accepted: reference gold and scoring

| Claim | Change | Procedure / module | Evidence |
|---|---|---|---|
| `kleijweg2013vfqc` (R-test-215, `genuine_identity_error`, REAL title error) receives `HYBRID_SUSPECTED` on every track, counted as a false integrity verdict (FIER, T-P13). The reference prints the exact title of another article of the same journal, volume and issue ("Comparing the predictive utility of two screening tools for mental disorder among probationers", Eno Louden, Skeem and Blevins, `10.1037/a0031213`, pages 405-415) with the authors, venue, volume, pages, year and DOI of the gold work (Kleijweg, Verbraak and Van Dijk, `10.1037/a0031334`, pages 435-441). That is the hybrid `H-T/AV` of EVALUATION.md 2.8 made by hand, and "its details match two different works" is true of it | class `hybrid` (preferred `HYBRID_SUSPECTED`, acceptable verdicts of `hybrid` and the row's own), `in_gen = true` (it cites a real work, so `LIKELY_FABRICATED` stays a false accusation in FAR and stays unsafe); gold work and expected differences unchanged. FIER and T-P13 leave class `hybrid` out of their scope, as they leave `wrong_doi` out (`score/verdict.py`, `gen_correct_id`) | `title-of-another-work@1` (`title-of-another-work.jsonl`, 1 row; `citeproof-bench adjudicate title-of-another-work --deposit snapshots-v1.5 --corpus corpus --deposit snapshots-v2 --corpus corpus-v2`). Mechanical: printed `.bib` title equal to the title of a recorded Crossref article of another DOI with no shared author family name; both articles; the printed title shares less than half its words with the gold title and neither holds the other. It reads registry answers and case files, never an outcome | the recorded Crossref search answer for the printed title in `R-test-215.bib.cpsnap` (snapshots-v2) lists both records |

### Rejected

| Claim | Decision |
|---|---|
| The same procedure without the article scope and the title-difference test also matched `lemny2022vxzl` (a review titled with the reviewed book, shared by another review), `saurat2008nqwb` (a Year Book commentary reprinting the article title, a shortened form of the gold title) and `churchsdsrodeckip2022om27` (a chapter cited with its book's title) | not hybrids: a review, a commentary and a book share the title of the work they are about. The procedure was narrowed before it was applied; these stay as built |
| `HYBRID_SUSPECTED` on `kleijweg2013vfqc` should be changed in the verdict policy instead | rejected: the verdict is true (see above); the policy is unchanged and the same verdict stays on the `.bib`, `.bbl` and PDF tracks |

### Loader

One log folder serves corpus and corpus-v2. From this version an entry whose case is not a case
of the gold being loaded (the `R-test-215` entry above, when the v1 corpus is loaded) belongs to
another corpus: it is neither applied nor counted as stale (`adjudicate.apply_adjudications`).
An entry of a loaded case whose row no longer matches is still stale.

## Version 7 (paste track, before corpus-v3)

A scoring-rule change found on the corpus-v2 paste scoring (EVALUATION.md 13.29), made before
the corpus-v3 held-out set is scored. corpus-v2 is a development set for the paste path from
CiteProof 0.2.0 on (EVALUATION.md 2.17), so the evidence below is development evidence.

### Accepted: scoring rule

| Claim | Change | Procedure / module | Evidence |
|---|---|---|---|
| A `.bib` `doi` field that holds a resolver URL (`https://doi.org/10.1109/tip.2004.840685`) prints the DOI `10.1109/tip.2004.840685`; gold rule `printed-doi@2` kept the URL, so the bare DOI a reader correctly reads counted as a silent DOI error (T-P3) and as a wrong core field (T-P4) | gold rule `printed-doi@3`: a resolver prefix (`https://doi.org/`, `http://dx.doi.org/`, `doi:`) in front of the DOI is not part of the printed DOI; the generator writes the bare DOI and the scorer applies the rule to builds written under rule 2 | `generators/paste.py` (`gold_doi`, `bare_doi`, `GOLD_RULES`), `score/extraction.py` (`printed_doi_gold`, `PRINTED_DOI_RULE`) | the 13 T-P3 instances of the v2 paste scoring, all `foroosh2005hug7`, whose renderings print the DOI after the style's own `https://doi.org/`; the reader read `10.1109/tip.2004.840685` in each. The rule changes 13 gold entries of `paste-v2` and none of `paste-v1-gold3`; the rendered texts are unchanged |

The held-out result of EVALUATION.md 13.29 stays as scored (13 T-P3 instances); it is not
re-scored under rule 3.

## Version 8 (paste track, before corpus-v3)

### Loader: every entry names its corpus

Every entry of `identifier-visibility.jsonl` (208, all `corpus`), `registry-evidence-review.jsonl`
(11, `corpus`), `unindexed-registry-probe.jsonl` (11, `corpus`) and `title-of-another-work.jsonl`
(1, `corpus-v2`) gains a `corpus` field, found mechanically from the gold of the two corpora (each
case id is a case of exactly one of them; nothing else in the entries changed). The
`adjudicate` commands write the field from now on. `adjudicate.for_corpus` leaves out an entry
tagged with another corpus, so separation from a later corpus no longer rests on case ids and
gold hashes alone: an entry of corpus or corpus-v2 is neither applied nor stale on corpus-v3,
even when a case id is reused. The held-out scoring confirms 0 applied and 0 stale from these logs.

### Accepted: scoring rules (EVALUATION.md 2.18)

| Claim | Change | Module |
|---|---|---|
| T-P4 counted readable readings of deliberately damaged text in its denominator, where they can never be wrong | damaged entries leave the T-P4 denominator; "damaged read readable" is reported on its own | `score/extraction.py`, `paste_document_scores` |
| Roman against arabic volume or issue numbers and abbreviated page ranges (`441–5` for `441–445`) are one value written two ways | `_style_only` treats them as style; `score/correction.py` `_pages` expands an abbreviated end page | `score/paste.py`, `score/correction.py` |
| A T-P4 stratum with no readable reference (0/0) left the whole target `not_measured` | pre-registered `empty_stratum: pass_reported` on T-P4 (the stratum passes and is listed) | `bench/data/targets.yaml`, `report._check` |
| A title printed inside its own quotation marks (MLA, Chicago for a short work) is the same title | `_title_norm` drops one enclosing pair of quotation marks (`title-quotes@1`) | `score/extraction.py` |
| A letter-prefixed abbreviated range (`D712–22`, `D712–722`) is `D712–D722` | `_pages_key` expands it | `score/extraction.py` |
| A volume or issue printed without its registry label or leading zero (`13` for `Volume 13`, `8` for `08`), and registry pages carrying a volume label (`823-832 Vol. 2`), are one value | paste field equality compares the bare numbers (`locator-form@1`) | `score/extraction.py`, `paste_field_equal` |

## Version 9 (paste track, before corpus-v3)

No adjudication entry changes. Scoring rules and targets added before any corpus-v3 scoring
(pre-registered 2026-12-20, EVALUATION.md 2.17):

| Claim | Change | Module |
|---|---|---|
| T-P9 judged a change on a merged record only against the entry the record aligned with, so a DOI write that replaced the other entry's printed DOI counted as correct | a change on a record spanning two or more gold entries is harmful (`paste-merged-patch@1`) | `score/paste.py`, `patch_facts` |
| T-P9 treated an applied change to a field the gold has no value for as not harmful | counted apart as `patches_unjudged` (tracked, target 0) | `score/paste.py`, `bench/data/targets.yaml` |
| The held-out gates did not cover METADATA_MISMATCH, ID_POINTS_ELSEWHERE or HYBRID_SUSPECTED on a genuine reference whose identifier is not right | gate T-P14: `accusing_gen` (rule `paste-accusing-gen@1`) and `false_mm_genuine_clean`, both `== 0` | `score/paste.py`, `bench/data/targets.yaml` |
| T-P4 compares the last word of a family name only | `readable_authors_strict_wrong` per stratum, gated with T-P4's limit (T-P4s); rule `strict-authors@1`: a literal one-part gold name is compared as its set of words, and a particle the gold keeps among the initials may lead the read family | `score/paste.py`, `score/extraction.py` (`_strict_name_ok`), `bench/data/targets.yaml` |
| Gold rule `printed-doi@3` covered only `https?://(dx.)?doi.org/` and `doi:` | `printed-doi@4`: also `https://www.doi.org/`, a scheme-less `doi.org/`, and a percent-encoded slash decoded; changes no entry of `paste-v1-gold3` or `paste-v2` | `generators/paste.py` (`bare_doi`, `GOLD_RULES`), `score/extraction.py` (`printed_doi_gold`) |
| An empty T-P4 stratum was listed only inside the in-memory check | `gate --level paste` prints each with its not-readable share | `report.py` (`empty_stratum_lines`) |
