"""Regression tests for the precision rules on the source of a value: aggregator records, venue
written forms, corporate authors printed as persons, formula titles and version ties decided
by author spelling. Each case is a minimised reference from the development corpus whose
earlier verdict, link or correction was wrong."""

from __future__ import annotations

from citeproof.core.matching.comparators import compare_authors
from citeproof.core.matching.resolver import VERSION_TIE_RULE
from citeproof.core.verdict.policy import (
    AGGREGATOR_RULE,
    PLATFORM_VENUE_FLAG,
    RENDERED_RULE,
    venue_written_form,
)
from citeproof.model import DiffOp, Outcome, Verdict, VerificationResult, WorkKind
from citeproof.model.enums import RecordSourceFormat
from citeproof.model.record import Person
from tests.unit.matching.builders import rview
from tests.unit.verdict.builders import Run, doi_id, entry, provider_record, view


def rules(res: VerificationResult) -> set[str]:
    return {t.rule for t in res.trace if t.rule}


def results(res: VerificationResult, rule: str) -> set[str]:
    return {t.result for t in res.trace if t.rule == rule}


# -- verdict.aggregator_values@1 ---------------------------------------------------------------

DIEU_TITLE = "Über die Kompliziertheit von Automaten"


def _dieu(journal: str) -> VerificationResult:
    """dieu1972 (dev): the entry names "J. Inf. Process. Cybern."; the only record is an
    OpenAlex work (no DOI) whose venue is a later journal of the same field."""
    rec = entry(
        {
            "author": "Dieu, Phan Dinh",
            "title": DIEU_TITLE,
            "journal": journal,
            "volume": "8",
            "number": "4",
            "pages": "209--236",
            "year": "1972",
        },
        entry_type="article",
    )
    oa = provider_record(
        "openalex",
        "W2093744123",
        title=DIEU_TITLE,
        authors="Phan Dinh Dieu",
        year=1972,
        container="Journal of automata, languages and combinatorics",
        volume="8",
        issue="4",
        pages="209-236",
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.search("openalex", Outcome.FOUND, oa)
    return run.decide()


def test_an_aggregator_only_venue_difference_is_no_accusation() -> None:
    """Before: METADATA_MISMATCH with a journal CHANGE to the aggregator's venue. The difference
    is only with an aggregator record, so nothing is claimed: no link, no correction."""
    res = _dieu("J. Inf. Process. Cybern.")
    assert res.verdict is not Verdict.METADATA_MISMATCH
    assert res.verdict not in (Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS)
    assert res.best_match is None and res.field_differences == ()
    assert results(res, AGGREGATOR_RULE) >= {"no_link", "withheld"}


def test_an_aggregator_record_that_agrees_still_links() -> None:
    res = _dieu("Journal of automata, languages and combinatorics")
    assert res.verdict is Verdict.VERIFIED
    assert AGGREGATOR_RULE not in rules(res)


def test_an_aggregator_only_correctable_value_is_withheld() -> None:
    """zhang2010 (validation): the entry's pages 33-48; the only record (OpenAlex) says "3".
    Before, pages were changed to "3"; now the value is withheld and nothing is proposed."""
    title = "Robust image corner detection based on the chord-to-point distance accumulation technique"
    rec = entry(
        {
            "author": "Zhang, Wei-Chuan and Shui, Peng-Lang",
            "title": title,
            "journal": "Journal of Signal Processing",
            "pages": "33-48",
            "year": "2010",
        },
        entry_type="article",
    )
    oa = provider_record(
        "openalex",
        "W2390134671",
        title=title,
        authors="Wei-Chuan Zhang; Peng-Lang Shui",
        year=2010,
        container="Journal of Signal Processing",
        pages="3",
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.search("openalex", Outcome.FOUND, oa)
    res = run.decide()
    assert res.verdict is Verdict.VERIFIED
    assert res.field_differences == ()
    assert results(res, AGGREGATOR_RULE) == {"withheld"}


def test_a_registry_value_is_still_proposed_next_to_an_aggregator() -> None:
    """The same entry without pages, with a Crossref record in the work's cluster: the
    registry's pages are proposed (the aggregator's value is never preferred)."""
    title = "Robust image corner detection based on the chord-to-point distance accumulation technique"
    doi = "10.1000/jsp.2010.3"
    rec = entry(
        {
            "author": "Zhang, Wei-Chuan and Shui, Peng-Lang",
            "title": title,
            "journal": "Journal of Signal Processing",
            "year": "2010",
        },
        entry_type="article",
    )
    crossref = provider_record(
        "crossref",
        doi,
        title=title,
        authors="Wei-Chuan Zhang; Peng-Lang Shui",
        year=2010,
        doi=doi,
        container="Journal of Signal Processing",
        pages="33-48",
    )
    oa = provider_record(
        "openalex",
        "W2390134671",
        title=title,
        authors="Wei-Chuan Zhang; Peng-Lang Shui",
        year=2010,
        doi=doi,
        container="Journal of Signal Processing",
        pages="3",
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.search("crossref", Outcome.FOUND, crossref)
    run.search("openalex", Outcome.FOUND, oa)
    res = run.decide()
    pages = [d for d in res.field_differences if d.field == "pages"]
    assert [(d.op, d.after) for d in pages] == [(DiffOp.ADD, "33--48")]


def test_an_aggregator_only_author_list_is_no_accusation() -> None:
    """akomfrah2010 (dev): a film cited by its director; the only record (OpenAlex) lists the
    producers too. Before: METADATA_MISMATCH with the four names proposed."""
    rec = entry({"author": "Akomfrah", "title": "The Nine Muses", "year": "2010"}, entry_type="book")
    oa = provider_record(
        "openalex",
        "W2949786054",
        title="The Nine Muses",
        authors="John Akomfrah; Trevor Mathison; David Lawson; Lina Gopaul",
        year=2010,
        kind=WorkKind.BOOK,
    )
    run = Run(rec, WorkKind.BOOK)
    run.search("openalex", Outcome.FOUND, oa)
    res = run.decide()
    assert res.verdict is not Verdict.METADATA_MISMATCH
    assert res.field_differences == () and res.best_match is None
    assert "no_link" in results(res, AGGREGATOR_RULE)


def test_an_ebook_platform_is_no_venue() -> None:
    """rosenberg2010 (validation, typeset): the reference prints the publisher where a venue
    would be; Crossref's book record has no venue and OpenAlex's names its e-book platform
    ("Springer eBooks"). The platform is no venue, so the reference is not left unconfirmed."""
    title = "The Pillars of Computation Theory: State, Encoding, Nondeterminism"
    doi = "10.1007/978-0-387-09639-1"
    rec = entry(
        {"author": "Rosenberg, A. L.", "title": title, "journal": "Springer New York", "year": "2010"},
        entry_type="misc",
    )
    crossref = provider_record(
        "crossref", doi, title=title, authors="Arnold L. Rosenberg", year=2010, kind=WorkKind.BOOK, doi=doi
    )
    oa = provider_record(
        "openalex",
        "W2490930245",
        title=title,
        authors="Arnold L. Rosenberg",
        year=2010,
        kind=WorkKind.BOOK,
        doi=doi,
        container="Springer eBooks",
        flags=(PLATFORM_VENUE_FLAG,),
    )
    run = Run(rec, WorkKind.OTHER)
    run.search("crossref", Outcome.FOUND, crossref)
    run.search("openalex", Outcome.FOUND, oa)
    res = run.decide()
    assert res.verdict in (Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS)
    assert not any(d.field in ("journal", "booktitle") for d in res.field_differences)


# -- venue.written_form@2 ----------------------------------------------------------------------


def test_one_letter_abbreviations_next_to_a_full_word() -> None:
    """king1978 (validation): "MIS Q." is the ISO 4 form of "MIS Quarterly"."""
    assert venue_written_form("MIS Q.", "MIS Quarterly")
    assert venue_written_form("MIS Q", "MIS Quarterly")
    assert not venue_written_form("Q. J.", "Quarterly Journal")
    assert not venue_written_form("MIS Q.", "MIS Quarterly Executive")


def test_a_cut_venue_is_completed_from_the_reference_text() -> None:
    """courcelle1980 (dev, IEEEtran): the extractor kept "Fundam" of "Fundam. Informaticae";
    the printed venue is a written form of "Fundamenta Informaticae", not another venue."""
    doi = "10.3233/fi-1980-3109"
    raw = (
        "\\bibitem{courcelle} B.~Courcelle and J.-C. Raoult, ``Completions of ordered magmas,'' "
        "\\emph{Fundam. Informaticae}, vol.~3, no.~1, p. 105, 1980."
    )
    rec = entry(
        {
            "author": "Courcelle, B. and Raoult, J.-C.",
            "title": "Completions of ordered magmas",
            "journal": "Fundam",
            "volume": "3",
            "number": "1",
            "pages": "105",
            "year": "1980",
        },
        entry_type="article",
        source_format=RecordSourceFormat.BBL_BIBITEM,
        raw_text=raw,
    )
    crossref = provider_record(
        "crossref",
        doi,
        title="Completions of ordered magmas",
        authors="B. Courcelle; J.-C. Raoult",
        year=1980,
        doi=doi,
        container="Fundamenta Informaticae",
        volume="3",
        issue="1",
        pages="105-116",
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.search("crossref", Outcome.FOUND, crossref)
    res = run.decide()
    assert res.verdict is Verdict.VERIFIED_WITH_CORRECTIONS
    assert not any(d.field == "journal" for d in res.field_differences)
    assert RENDERED_RULE in rules(res)


def test_another_venue_in_the_text_stays_a_difference() -> None:
    """The written form must cover the whole extracted venue: "Phys. Rev. D" is not a form of
    "Physical Review"."""
    doi = "10.3233/fi-1980-3109"
    raw = (
        "\\bibitem{courcelle} B.~Courcelle and J.-C. Raoult, ``Completions of ordered magmas,'' "
        "\\emph{Phys. Rev. D}, vol.~3, no.~1, p. 105, 1980."
    )
    rec = entry(
        {
            "author": "Courcelle, B. and Raoult, J.-C.",
            "title": "Completions of ordered magmas",
            "journal": "Phys. Rev. D",
            "volume": "3",
            "number": "1",
            "pages": "105",
            "year": "1980",
        },
        entry_type="article",
        source_format=RecordSourceFormat.BBL_BIBITEM,
        raw_text=raw,
    )
    crossref = provider_record(
        "crossref",
        doi,
        title="Completions of ordered magmas",
        authors="B. Courcelle; J.-C. Raoult",
        year=1980,
        doi=doi,
        container="Physical Review",
        volume="3",
        issue="1",
        pages="105-116",
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.search("crossref", Outcome.FOUND, crossref)
    res = run.decide()
    assert res.verdict is Verdict.METADATA_MISMATCH
    assert any(d.field == "journal" for d in res.field_differences)


# -- authors.corporate_split@1 and formula titles ---------------------------------------------

ATLAS_TITLE = (
    "Probing lepton flavour violation via neutrinoless $$\\varvec{\\tau \\longrightarrow 3\\mu }$$ "
    "τ ⟶ 3 μ decays with the ATLAS detector"
)


def test_a_collaboration_printed_as_a_person_is_the_collaboration() -> None:
    """atlascollaboration2016 (dev, plainnat): "{Atlas Collaboration}" was read back as the
    person "Collaboration, Atlas"; it is the record's corporate author."""
    rec = entry(
        {
            "author": "Collaboration, Atlas and Aad, G. and Abbott, B. and others",
            "title": "t",
            "year": "2016",
        },
        entry_type="article",
    )
    record = provider_record(
        "crossref",
        "10.1140/epjc/s10052-016-4041-9",
        title="t",
        authors=(
            Person(raw="ATLAS Collaboration", literal="Atlas Collaboration"),
            Person(raw="Aad, G.", family="Aad", given="G."),
            Person(raw="Abbott, B.", family="Abbott", given="B."),
            Person(raw="Abdallah, J.", family="Abdallah", given="J."),
        ),
        year=2016,
    )
    assert compare_authors(view(rec, WorkKind.JOURNAL_ARTICLE), rview(record))[0] == "all_family"


def test_a_registry_title_with_a_display_formula_is_not_proposed() -> None:
    """atlascollaboration2016 (dev, plainnat): the registry title keeps a TeX display formula
    next to its plain rendering; before, that title was proposed and the reference called a
    mismatch."""
    doi = "10.1140/epjc/s10052-016-4041-9"
    rec = entry(
        {
            "author": "{Atlas Collaboration} and Aad, G. and Abbott, B.",
            "title": "Probing lepton flavour violation via neutrinoless $$varvectau longrightarrow 3mu $$ "
            "τ ⟶ 3 μ decays with the ATLAS detector",
            "journal": "The European Physical Journal C",
            "volume": "76",
            "number": "5",
            "pages": "232",
            "year": "2016",
            "doi": doi,
        },
        entry_type="article",
    )
    crossref = provider_record(
        "crossref",
        doi,
        title=ATLAS_TITLE,
        authors=(
            Person(raw="ATLAS Collaboration", literal="Atlas Collaboration"),
            Person(raw="Aad, G.", family="Aad", given="G."),
            Person(raw="Abbott, B.", family="Abbott", given="B."),
        ),
        year=2016,
        doi=doi,
        container="The European Physical Journal C",
        volume="76",
        issue="5",
        pages="232",
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.lookup("crossref", doi_id(doi), Outcome.FOUND, crossref)
    run.ra(doi, Outcome.FOUND)
    res = run.decide()
    assert res.verdict is Verdict.VERIFIED
    assert not any(d.field == "title" for d in res.field_differences)


# -- resolve.version_tie@3 ---------------------------------------------------------------------


def test_versions_that_differ_only_in_author_spelling_tie() -> None:
    """deluca2018 (validation, typeset): authors, title and year only. OpenAlex's merged work
    (published kind) splits "Valerio De Luca" like the reference, DataCite's preprint record
    writes "De Luca", so the published record scored far higher and its DOI and journal were
    proposed. Nothing the reference gives (identifier, year, venue, pages) prefers either
    version: AMBIGUOUS, nothing proposed."""
    rec = entry(
        {
            "author": "Luca, V. De and Mitridate, A. and Redi, M. and Smirnov, J. and Strumia, A.",
            "title": "Colored dark matter",
            "year": "2018",
        },
        entry_type="misc",
    )
    oa = provider_record(
        "openalex",
        "W2781849668",
        title="Colored dark matter",
        authors="Valerio De Luca; Andrea Mitridate; Michele Redi; Juri Smirnov; Alessandro Strumia",
        year=2018,
        doi="10.1103/physrevd.97.115024",
        arxiv="1801.01135",
        container="Physical Review D",
        pages="115024",
    )
    names = [("De Luca", "Valerio"), ("Mitridate", "Andrea"), ("Redi", "Michele"), ("Smirnov", "Juri")]
    names.append(("Strumia", "Alessandro"))
    preprint = provider_record(
        "datacite",
        "10.48550/arxiv.1801.01135",
        title="Colored Dark Matter",
        authors=tuple(Person(raw=f"{f}, {g}", family=f, given=g) for f, g in names),
        year=2018,
        kind=WorkKind.PREPRINT,
        doi="10.48550/arxiv.1801.01135",
        arxiv="1801.01135",
    )
    run = Run(rec, WorkKind.OTHER)
    run.search("openalex", Outcome.FOUND, oa)
    run.search("datacite", Outcome.FOUND, preprint)
    resolution = run.resolution()
    assert resolution.best is not None
    margin = resolution.best.result.total_weight - min(r.total_weight for r in resolution.version_tied)
    assert margin > 5000  # far beyond the ambiguity margin: the tie is not a weight tie
    res = run.decide()
    assert res.verdict is Verdict.AMBIGUOUS
    assert res.field_differences == ()
    assert VERSION_TIE_RULE in rules(res)


def test_a_year_that_names_the_version_breaks_the_tie() -> None:
    """The same records with the preprint dated a year earlier and an entry of the published
    year: the year prefers the published version, so the tie needs the weights to be close."""
    rec = entry(
        {
            "author": "Luca, V. De and Mitridate, A. and Redi, M. and Smirnov, J. and Strumia, A.",
            "title": "Colored dark matter",
            "year": "2018",
        },
        entry_type="misc",
    )
    oa = provider_record(
        "openalex",
        "W2781849668",
        title="Colored dark matter",
        authors="Valerio De Luca; Andrea Mitridate; Michele Redi; Juri Smirnov; Alessandro Strumia",
        year=2018,
        doi="10.1103/physrevd.97.115024",
        arxiv="1801.01135",
        container="Physical Review D",
    )
    preprint = provider_record(
        "datacite",
        "10.48550/arxiv.1801.01135",
        title="Colored Dark Matter",
        authors=tuple(
            Person(raw=f"{f}, {g}", family=f, given=g)
            for f, g in [("De Luca", "Valerio"), ("Mitridate", "Andrea"), ("Redi", "Michele")]
        ),
        year=2017,
        kind=WorkKind.PREPRINT,
        doi="10.48550/arxiv.1801.01135",
        arxiv="1801.01135",
    )
    run = Run(rec, WorkKind.OTHER)
    run.search("openalex", Outcome.FOUND, oa)
    run.search("datacite", Outcome.FOUND, preprint)
    assert not run.resolution().version_tied
