"""Regression tests for the precision rules on references whose differences are not defects:
line breaks of typeset text, book series, errata filed as articles, punctuation and spacing of
titles, repository copies, author lists printed with "et al." and short values printed but not
extracted. Each case is a minimised reference from the development corpus whose earlier
verdict or correction was wrong."""

from __future__ import annotations

from typing import Any

from citeproof.core.verdict.policy import (
    READING_RULE,
    RENDERED_RULE,
    REPOSITORY_COPY_RULE,
)
from citeproof.model import Outcome, Verdict, VerificationResult, WorkKind
from citeproof.model.enums import Confidence, RecordSourceFormat
from citeproof.model.fields import Alternative, Uncertainty
from citeproof.model.record import BibRecord
from tests.unit.verdict.builders import Run, doi_id, provider_record
from tests.unit.verdict.builders import entry as _entry


def entry(
    fields: dict[str, str],
    *,
    source_format: RecordSourceFormat = RecordSourceFormat.BIBTEX_ENTRY,
    **kw: Any,
) -> BibRecord:
    """An entry; a PDF reference has no citation key, only a logical key."""
    if source_format is not RecordSourceFormat.PDF_REFERENCE:
        return _entry(fields, source_format=source_format, **kw)
    rec = _entry(fields, source_format=RecordSourceFormat.BBL_BIBITEM, **kw)
    data = {**dict(rec), "source_format": source_format, "key": None, "logical_key": "label:1"}
    return BibRecord(**data)


def rules(res: VerificationResult) -> set[str]:
    return {t.rule for t in res.trace if t.rule}


def fields_of(res: VerificationResult) -> set[str]:
    return {d.field for d in res.field_differences}


DEHYPHENATION = Uncertainty(confidence=Confidence.MEDIUM, reasons=("dehyphenation_ambiguous",))


# -- verdict.reading_alternative@1 -------------------------------------------------------------


def _wang(title: str, uncertainty: Uncertainty | None) -> VerificationResult:
    """wang2017jtl4 (validation, PDF): the line break of "pressure-parametrization" was read
    without its hyphen; the extraction recorded the other reading."""
    doi = "10.1140/epjc/s10052-017-4827-4"
    raw = (
        f"[45] Deng Wang, Yang-Jie Yan, and Xin-He Meng. {title}. "
        "The European Physical Journal C, 77(4):263, 2017. doi: 10.1140/epjc/s10052-017-4827-4."
    )
    rec = entry(
        {
            "author": "Wang, Deng and Yan, Yang-Jie and Meng, Xin-He",
            "title": title,
            "journal": "The European Physical Journal C",
            "volume": "77",
            "number": "4",
            "pages": "263",
            "year": "2017",
            "doi": doi,
        },
        source_format=RecordSourceFormat.PDF_REFERENCE,
        raw_text=raw,
        field_uncertainty=None if uncertainty is None else {"title": uncertainty},
    )
    crossref = provider_record(
        "crossref",
        doi,
        title="A new pressure-parametrization unified dark fluid model",
        authors="Deng Wang; Yang-Jie Yan; Xin-He Meng",
        year=2017,
        doi=doi,
        container="The European Physical Journal C",
        volume="77",
        issue="4",
        article_number="263",
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.search("crossref", Outcome.FOUND, crossref)
    return run.decide()


def test_an_alternative_reading_of_a_line_break_is_no_title_defect() -> None:
    """Before: METADATA_MISMATCH with a title change "pressureparametrization" ->
    "pressure-parametrization"; the reference prints the hyphenated word at a line end."""
    unc = DEHYPHENATION.model_copy(
        update={
            "alternatives": (Alternative(reading="A new pressure-parametrization unified dark fluid model"),)
        }
    )
    res = _wang("A new pressureparametrization unified dark fluid model", unc)
    assert res.verdict is Verdict.VERIFIED
    assert READING_RULE in rules(res)


def test_a_dehyphenation_flag_without_alternative_still_explains_the_hyphen() -> None:
    res = _wang("A new pressureparametrization unified dark fluid model", DEHYPHENATION)
    assert res.verdict is Verdict.VERIFIED
    assert READING_RULE in rules(res)


def test_without_the_extraction_flag_the_hyphen_is_a_difference() -> None:
    """A hyphen the extraction did not mark as a possible line break is the reference's own."""
    res = _wang("A new pressureparametrization unified dark fluid model", None)
    assert "title" in fields_of(res)
    assert READING_RULE not in rules(res)


def test_words_run_together_are_not_explained_by_a_line_break() -> None:
    """zhou20082tuh (dev, PDF): "ofent-6,7-seco-kaurane ... theIsodonspecies" lost the spaces of
    italic words; deleting hyphens does not make "ofent" into "of ent"."""
    doi = "10.1002/rcm.3864"
    title = (
        "Electrospray ionization tandem mass spectrometric analysis ofent-6,7-seco-kaurane "
        "diterpenoids from theIsodonspecies"
    )
    rec = entry(
        {
            "author": "Zhou, Y. and Yang, B.-L. and Yang, J.",
            "title": title,
            "journal": "Rapid Communications in Mass Spectrometry",
            "volume": "23",
            "number": "1",
            "pages": "138--146",
            "year": "2009",
            "doi": doi,
        },
        source_format=RecordSourceFormat.PDF_REFERENCE,
        raw_text=f"[9] Y. Zhou, B.-L. Yang, and J. Yang. {title}. Rapid Communications in Mass "
        "Spectrometry, 23(1):138-146, 2009.",
        field_uncertainty={"title": DEHYPHENATION},
    )
    crossref = provider_record(
        "crossref",
        doi,
        title="Electrospray ionization tandem mass spectrometric analysis of ent \u20106,7\u2010 seco "
        "\u2010kaurane diterpenoids from the Isodon species",
        authors="Y. Zhou; B.-L. Yang; J. Yang",
        year=2009,
        doi=doi,
        container="Rapid Communications in Mass Spectrometry",
        volume="23",
        issue="1",
        pages="138-146",
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.search("crossref", Outcome.FOUND, crossref)
    res = run.decide()
    assert res.verdict is Verdict.METADATA_MISMATCH
    assert "title" in fields_of(res)


def test_a_flagged_booktitle_with_a_line_break_hyphen_is_no_venue_defect() -> None:
    """matos2017xo7w (dev, PDF): "The Fourteenth Marcel Gross-mann Meeting" was called another
    venue than "The Fourteenth Marcel Grossmann Meeting"."""
    doi = "10.1142/9789813226609_0224"
    raw = (
        "[33] T. Matos and V. H. Robles, \u201cScalar field (wave) dark matter,\u201d in The "
        "Fourteenth Marcel Gross-mann Meeting. WORLD SCIENTIFIC, 2017, pp. 2051\u20132057."
    )
    rec = entry(
        {
            "author": "Matos, T. and Robles, V. H.",
            "title": "Scalar field (wave) dark matter",
            "booktitle": "The Fourteenth Marcel Gross-mann Meeting",
            "publisher": "WORLD SCIENTIFIC",
            "pages": "2051--2057",
            "year": "2017",
        },
        entry_type="inproceedings",
        source_format=RecordSourceFormat.PDF_REFERENCE,
        raw_text=raw,
        field_uncertainty={"booktitle": DEHYPHENATION},
    )
    crossref = provider_record(
        "crossref",
        doi,
        title="Scalar field (wave) dark matter",
        authors="T. Matos; V. H. Robles",
        year=2017,
        doi=doi,
        kind=WorkKind.PROCEEDINGS_ARTICLE,
        container="The Fourteenth Marcel Grossmann Meeting",
        pages="2051-2057",
        publisher="WORLD SCIENTIFIC",
    )
    run = Run(rec, WorkKind.PROCEEDINGS_ARTICLE)
    run.search("crossref", Outcome.FOUND, crossref)
    res = run.decide()
    assert res.verdict is Verdict.VERIFIED_WITH_CORRECTIONS
    assert fields_of(res) == {"doi"}
    assert READING_RULE in rules(res)


def _willenbrock(doi_field: str, raw_doi: str, fmt: RecordSourceFormat) -> VerificationResult:
    """willenbrock2014xgft (dev): the DOI is broken across a line with a hyphen in the bbl and
    PDF tracks; the bbl reader kept the first line only, the PDF reader kept the hyphen."""
    doi = "10.1146/annurev-nucl-102313-025623"
    head = "\\bibitem[Willenbrock and Zhang(2014)]{w}\n" if fmt is RecordSourceFormat.BBL_BIBITEM else "[39] "
    raw = (
        f"{head}Scott Willenbrock and Cen Zhang.\nEffective field theory beyond the standard model.\n"
        f"Annual Review of Nuclear and Particle Science, 64(1):83--100, 2014.\n\\doi{{{raw_doi}}}."
    )
    rec = entry(
        {
            "author": "Willenbrock, Scott and Zhang, Cen",
            "title": "Effective field theory beyond the standard model",
            "journal": "Annual Review of Nuclear and Particle Science",
            "volume": "64",
            "number": "1",
            "pages": "83--100",
            "year": "2014",
            "doi": doi_field,
        },
        source_format=fmt,
        raw_text=raw,
    )
    crossref = provider_record(
        "crossref",
        doi,
        title="Effective field theory beyond the standard model",
        authors="Scott Willenbrock; Cen Zhang",
        year=2014,
        doi=doi,
        container="Annual Review of Nuclear and Particle Science",
        volume="64",
        issue="1",
        pages="83-100",
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    reading = rec.identifiers.doi or doi_field
    run.ra(reading, Outcome.NOT_FOUND)
    run.lookup("crossref", doi_id(reading), Outcome.NOT_FOUND)
    run.search("crossref", Outcome.FOUND, crossref)
    return run.decide()


def test_a_doi_broken_across_bbl_lines_is_no_doi_defect() -> None:
    """Before: METADATA_MISMATCH "doi differs" with a change to the full DOI."""
    res = _willenbrock(
        "10.1146/annurev-nucl-102-", "10.1146/annurev-nucl-102-\n313-025623", RecordSourceFormat.BBL_BIBITEM
    )
    assert res.verdict is Verdict.VERIFIED
    assert READING_RULE in rules(res)


def test_a_pdf_doi_with_a_line_break_hyphen_is_no_doi_defect() -> None:
    res = _willenbrock(
        "10.1146/annurev-nucl-102-313-025623",
        "10.1146/annurev-nucl-102-313-025623",
        RecordSourceFormat.PDF_REFERENCE,
    )
    assert res.verdict is Verdict.VERIFIED
    assert READING_RULE in rules(res)


def test_a_bbl_doi_with_a_hyphen_inside_a_line_stays_a_difference() -> None:
    """The same hyphen inside a line of a ``.bbl`` comes from the ``.bib``: a real defect."""
    res = _willenbrock(
        "10.1146/annurev-nucl-102-313-025623",
        "10.1146/annurev-nucl-102-313-025623",
        RecordSourceFormat.BBL_BIBITEM,
    )
    assert res.verdict is Verdict.METADATA_MISMATCH
    assert "doi" in fields_of(res)


# -- verdict.book_series@1 ----------------------------------------------------------------------


def _book(publisher_as_venue: str, series: str) -> VerificationResult:
    """sun202476jr (dev, bbl): a typeset book reference whose publisher was read as its venue;
    the Crossref book record's container is the series it appeared in."""
    doi = "10.1007/978-3-031-44748-8"
    raw = (
        "\\bibitem{sun202476jr}\nY.~Sun, \\emph{Cloud Edge Computing}.\n"
        f"\\newblock {publisher_as_venue}, 2024."
    )
    rec = entry(
        {
            "author": "Sun, Yan",
            "title": "Cloud Edge Computing",
            "journal": publisher_as_venue,
            "year": "2024",
        },
        source_format=RecordSourceFormat.BBL_BIBITEM,
        raw_text=raw,
    )
    crossref = provider_record(
        "crossref",
        doi,
        title="Cloud Edge Computing",
        authors="Yan Sun",
        year=2024,
        doi=doi,
        kind=WorkKind.BOOK,
        container=series,
        publisher=publisher_as_venue,
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.search("crossref", Outcome.FOUND, crossref)
    return run.decide()


def test_a_books_series_is_not_the_references_venue() -> None:
    """Before: METADATA_MISMATCH with a journal change "Springer Nature Switzerland" ->
    "SpringerBriefs in Computer Science"."""
    res = _book("Springer Nature Switzerland", "SpringerBriefs in Computer Science")
    assert res.verdict is not Verdict.METADATA_MISMATCH
    assert "journal" not in fields_of(res)
    assert res.best_match is not None


def test_a_book_series_that_shares_no_word_does_not_block_the_link() -> None:
    """fasshauer200736gq (dev): "WORLD SCIENTIFIC" against "Interdisciplinary Mathematical
    Sciences" is no evidence of another venue: the book record is still linked."""
    res = _book("WORLD SCIENTIFIC", "Interdisciplinary Mathematical Sciences")
    assert res.verdict in (Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS)
    assert "journal" not in fields_of(res)


def _unet(
    container: str,
    *,
    series: str | None,
    flags: tuple[str, ...] = (),
    booktitle: str = "Medical Image Computing and Computer-Assisted Intervention -- MICCAI 2015",
    shorts: tuple[str, ...] = (),
) -> VerificationResult:
    """ronneberger2015doi: the U-Net chapter in MICCAI 2015 (LNCS 9351), every field correct."""
    doi = "10.1007/978-3-319-24574-4_28"
    fields = {
        "author": "Ronneberger, Olaf and Fischer, Philipp and Brox, Thomas",
        "title": "U-Net: Convolutional Networks for Biomedical Image Segmentation",
        "booktitle": booktitle,
        "editor": "Navab, Nassir and Hornegger, Joachim and Wells, William M. and Frangi, Alejandro F.",
        "volume": "9351",
        "pages": "234--241",
        "publisher": "Springer International Publishing",
        "year": "2015",
        "doi": doi,
    }
    if series is not None:
        fields["series"] = series
    rec = entry(fields, entry_type="incollection")
    crossref = provider_record(
        "crossref",
        doi,
        title="U-Net: Convolutional Networks for Biomedical Image Segmentation",
        authors="Olaf Ronneberger; Philipp Fischer; Thomas Brox",
        year=2015,
        doi=doi,
        kind=WorkKind.BOOK_CHAPTER,
        container=container,
        volume="9351",
        pages="234-241",
        flags=flags,
        short_container_titles=shorts,
    )
    run = Run(rec, WorkKind.BOOK_CHAPTER)
    run.lookup("crossref", doi_id(doi), Outcome.FOUND, crossref)
    return run.decide()


LNCS = "Lecture Notes in Computer Science"


def test_a_chapters_series_is_not_its_booktitle() -> None:
    """Before: METADATA_MISMATCH with booktitle "... MICCAI 2015" -> "Lecture Notes in Computer
    Science", although the entry names that series in its own series field."""
    res = _unet(LNCS, series=LNCS)
    assert res.verdict is Verdict.VERIFIED
    assert "booktitle" not in fields_of(res)


def test_the_volume_title_of_a_series_chapter_verifies_the_booktitle() -> None:
    res = _unet(
        "Medical Image Computing and Computer-Assisted Intervention \u2013 MICCAI 2015",
        series=None,
        flags=("crossref.series_container",),
    )
    assert res.verdict is Verdict.VERIFIED
    assert "booktitle" not in fields_of(res)


MICCAI = "Medical Image Computing and Computer-Assisted Intervention \u2013 MICCAI 2015"


def test_a_booktitle_naming_the_series_of_a_series_volume_verifies() -> None:
    """lecun1998efficient (LNCS 1524) written with booktitle = the series: no difference."""
    res = _unet(MICCAI, series=None, flags=("crossref.series_container",), booktitle=LNCS, shorts=(LNCS,))
    assert res.verdict is Verdict.VERIFIED
    assert "booktitle" not in fields_of(res)


def test_a_booktitle_naming_another_series_is_a_mismatch_without_a_proposal() -> None:
    """bugayenko2009nhux (validation, V-SWAP): the booktitle names another series than the
    record's. Before the series was kept with the short titles this was VERIFIED; whether the
    booktitle should name the volume or the series is not known, so no value is proposed."""
    res = _unet(
        MICCAI,
        series=None,
        flags=("crossref.series_container",),
        booktitle="Lecture Notes in Social Networks",
        shorts=(LNCS,),
    )
    assert res.verdict is Verdict.METADATA_MISMATCH
    assert "booktitle" not in fields_of(res)
    assert any(
        t.step == "difference" and "booktitle" in t.detail and "withheld" in t.detail for t in res.trace
    )


# -- verdict.notice_type@1 ----------------------------------------------------------------------

ERRATUM = (
    "Erratum to \u201cEnhanced signal detection in neuroimaging by means of regional control of the "
    "global false discovery rate\u201d [NeuroImage 38 (2007) 43\u201356]"
)


def _langers(entry_type: str) -> VerificationResult:
    """langers2008i6q7 (validation, bib): an ``@article`` citing an erratum; Crossref files the
    erratum as a journal article."""
    doi = "10.1016/j.neuroimage.2008.01.036"
    rec = entry(
        {
            "author": "Langers, Dave R.M. and Jansen, Jacobus F.A. and Backes, Walter H.",
            "title": ERRATUM,
            "journal": "NeuroImage",
            "volume": "40",
            "number": "4",
            "pages": "1930",
            "year": "2008",
            "doi": doi,
        },
        entry_type=entry_type,
    )
    crossref = provider_record(
        "crossref",
        doi,
        title=ERRATUM,
        authors="Dave R.M. Langers; Jacobus F.A. Jansen; Walter H. Backes",
        year=2008,
        doi=doi,
        container="NeuroImage",
        volume="40",
        issue="4",
        pages="1930",
    )
    openalex = provider_record(
        "openalex",
        "W2076540281",
        title=ERRATUM,
        authors="Dave R.M. Langers; Jacobus F.A. Jansen; Walter H. Backes",
        year=2008,
        doi=doi,
        kind=WorkKind.NOTICE,
        container="NeuroImage",
        volume="40",
        issue="4",
        pages="1930",
    )
    run = Run(rec, WorkKind.NOTICE)
    run.lookup("crossref", doi_id(doi), Outcome.FOUND, crossref)
    run.lookup("openalex", doi_id(doi), Outcome.FOUND, openalex)
    return run.decide()


def test_an_article_citing_an_erratum_is_not_of_the_wrong_type() -> None:
    """Before: METADATA_MISMATCH "@type change: type notice vs journal_article"."""
    res = _langers("article")
    assert res.verdict is Verdict.VERIFIED
    assert "@type" not in fields_of(res)


def test_another_written_type_for_an_erratum_stays_a_type_difference() -> None:
    res = _langers("inproceedings")
    assert res.verdict is Verdict.METADATA_MISMATCH


# -- title.punctuation@1 ------------------------------------------------------------------------


def _title_case(entry_title: str, record_title: str) -> VerificationResult:
    doi = "10.1016/j.physletb.2012.09.001"
    rec = entry(
        {
            "author": "Dirnberger, Michael and Gattringer, Christof",
            "title": entry_title,
            "journal": "Physics Letters B",
            "volume": "716",
            "pages": "350--355",
            "year": "2012",
            "doi": doi,
        }
    )
    crossref = provider_record(
        "crossref",
        doi,
        title=record_title,
        authors="Michael Dirnberger; Christof Gattringer",
        year=2012,
        doi=doi,
        container="Physics Letters B",
        volume="716",
        pages="350-355",
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.search("crossref", Outcome.FOUND, crossref)
    return run.decide()


def test_a_title_differing_only_in_punctuation_is_correctable() -> None:
    """dirnberger2012dmap (validation): "SU4" for "SU(4)" was METADATA_MISMATCH; punctuation is a
    correctable title difference (VERIFICATION_PROTOCOL.md section 3)."""
    res = _title_case(
        "{No coincidence of center percolation and deconfinement in {SU4} lattice gauge theory}",
        "No coincidence of center percolation and deconfinement in SU(4) lattice gauge theory",
    )
    assert res.verdict is Verdict.VERIFIED_WITH_CORRECTIONS
    assert "title" in fields_of(res)


def test_a_title_with_another_word_is_still_identity_relevant() -> None:
    res = _title_case(
        "No coincidence of center percolation and deconfinement in SU(3) lattice gauge theory",
        "No coincidence of center percolation and deconfinement in SU(4) lattice gauge theory",
    )
    assert res.verdict is not Verdict.VERIFIED_WITH_CORRECTIONS


def test_spaces_a_deposit_puts_around_hyphens_are_no_difference() -> None:
    """Control: a deposit's "ent \u20106,7\u2010 seco \u2010kaurane" against a reference that
    prints "ent-6,7-seco-kaurane": the reference is right, nothing is claimed or proposed. (This
    already held before ``title.punctuation@1``.)"""
    res = _title_case(
        "Analysis of ent-6,7-seco-kaurane diterpenoids from the Isodon species",
        "Analysis of ent \u20106,7\u2010 seco \u2010kaurane diterpenoids from the Isodon species",
    )
    assert res.verdict is Verdict.VERIFIED


def test_an_entity_without_semicolon_is_a_correctable_title_difference() -> None:
    """zhao2023catb (validation): "Hypothesis \\&amp Verification" (no semicolon) was
    METADATA_MISMATCH; it is a typing defect of the same title."""
    res = _title_case(
        "{3D-Aware Hypothesis \\&amp Verification for Generalizable Relative Object Pose Estimation}",
        "3D-Aware Hypothesis & Verification for Generalizable Relative Object Pose Estimation",
    )
    assert res.verdict is Verdict.VERIFIED_WITH_CORRECTIONS


# -- verdict.repository_copy@1 ------------------------------------------------------------------


def _dowdle(journal: str | None) -> VerificationResult:
    """dowdle1998h2ru (dev): a 1998 Bulletin of the WHO article; the only matching registry
    record is a 2026 Zenodo deposit of a copy (DataCite, no container)."""
    fields = {
        "author": "Dowdle, W R",
        "title": "The principles of disease elimination and eradication",
        "volume": "76",
        "pages": "22-25",
        "year": "1998",
    }
    if journal is not None:
        fields["journal"] = journal
    rec = entry(fields)
    deposit = provider_record(
        "datacite",
        "10.5281/zenodo.18192410",
        title="The principles of disease elimination and eradication",
        authors="W R Dowdle",
        year=1998,
        doi="10.5281/zenodo.18192410",
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.search("datacite", Outcome.FOUND, deposit)
    run.search("crossref", Outcome.NOT_FOUND)
    return run.decide()


def test_a_repository_copy_is_not_the_published_article() -> None:
    """Before: VERIFIED_WITH_CORRECTIONS with the Zenodo DOI added to the journal article."""
    res = _dowdle("Bulletin of the World Health Organization")
    assert res.verdict not in (Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS)
    assert res.best_match is None and res.field_differences == ()
    assert REPOSITORY_COPY_RULE in rules(res)


def test_a_deposit_is_linked_when_the_entry_names_no_venue() -> None:
    res = _dowdle(None)
    assert res.verdict is Verdict.VERIFIED_WITH_CORRECTIONS
    assert REPOSITORY_COPY_RULE not in rules(res)


# -- verdict.rendered_text@1: "et al." and short printed values ----------------------------------


def _white(authors: str | None, raw_names: str) -> VerificationResult:
    """white20175iqt (dev, PDF): the author list "LO White, M Ising, K von Klitzing, ... et al."
    was read into the title, so no author was extracted."""
    doi = "10.1111/jcpp.12700"
    title = "Reduced hair cortisol after maltreatment mediates externalizing symptoms"
    fields = {
        "title": title,
        "journal": "Journal of Child Psychology and Psychiatry",
        "volume": "58",
        "pages": "998--1007",
        "year": "2017",
        "doi": doi,
    }
    if authors is not None:
        fields["author"] = authors
    rec = entry(
        fields,
        source_format=RecordSourceFormat.PDF_REFERENCE,
        raw_text=f"[36] {raw_names} {title}. Journal of Child Psychology and Psychiatry, 58:998\u20131007, "
        "2017. doi: 10.1111/jcpp.12700.",
    )
    crossref = provider_record(
        "crossref",
        doi,
        title=title,
        authors="Lars O. White; Marcus Ising; Kai von Klitzing; Susan Sierau; Andrea Michel",
        year=2017,
        doi=doi,
        container="Journal of Child Psychology and Psychiatry",
        volume="58",
        issue="9",
        pages="998-1007",
    )
    run = Run(rec, WorkKind.JOURNAL_ARTICLE)
    run.search("crossref", Outcome.FOUND, crossref)
    return run.decide()


def test_names_printed_before_et_al_are_no_missing_author() -> None:
    """Before: "author add" (author missing) for a reference that prints its authors."""
    res = _white(None, "LO White, M Ising, K von Klitzing, S Sierau, et al.")
    assert "author" not in fields_of(res)
    assert RENDERED_RULE in rules(res)


def test_other_names_before_et_al_leave_the_author_missing() -> None:
    res = _white(None, "LO Black, M Ising, K von Klitzing, et al.")
    assert "author" in fields_of(res)


def test_an_extracted_list_with_another_person_is_not_excused_by_et_al() -> None:
    """vecchiato2011zdvz (dev): an extracted list that names a person twice is a real difference
    even though the reference ends with "et al."."""
    res = _white(
        "White, L. O. and Ising, M. and Ising, M. and others",
        "L. O. White, M. Ising, M. Ising, et al.",
    )
    assert res.verdict is Verdict.METADATA_MISMATCH


def _publisher(raw_tail: str) -> VerificationResult:
    """vanduijsen2022mcw5 (dev, PDF): "IEEE" is printed as the publisher but was not extracted."""
    doi = "10.23919/mipro55190.2022.9803707"
    title = "Structuring a switched mode power supply course, part i: Lectures"
    venue = (
        "2022 45th Jubilee International Convention on Information, Communication and Electronic Technology"
    )
    rec = entry(
        {
            "author": "van Duijsen, P. J. and Zuidervliet, D. C.",
            "title": title,
            "booktitle": venue,
            "pages": "1319--1324",
            "year": "2022",
            "doi": doi,
        },
        entry_type="incollection",
        source_format=RecordSourceFormat.PDF_REFERENCE,
        raw_text=f"[42] P. J. van Duijsen and D. C. Zuidervliet. {title}. In {venue}, pages "
        f"1319\u20131324. {raw_tail} doi: {doi}.",
    )
    crossref = provider_record(
        "crossref",
        doi,
        title=title,
        authors="P. J. van Duijsen; D. C. Zuidervliet",
        year=2022,
        doi=doi,
        kind=WorkKind.PROCEEDINGS_ARTICLE,
        container=venue,
        pages="1319-1324",
        publisher="IEEE",
    )
    run = Run(rec, WorkKind.PROCEEDINGS_ARTICLE)
    run.search("crossref", Outcome.FOUND, crossref)
    return run.decide()


def test_a_short_publisher_printed_in_the_text_is_not_missing() -> None:
    res = _publisher("IEEE, 2022.")
    assert "publisher" not in fields_of(res)
    assert res.verdict is Verdict.VERIFIED


def test_a_short_publisher_not_printed_is_still_missing() -> None:
    res = _publisher("2022.")
    assert "publisher" in fields_of(res)
