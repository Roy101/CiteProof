# ruff: noqa: RUF001
"""Regression tests of the full paste check (0.2.0): venues, locators and DOIs.

Each test pins a general rule with made-up works of the unassigned prefix ``10.9999`` (no real
publication, no benchmark reference) and runs the real pipeline against
:class:`~tests.support.paste_world.PasteWorld` (no network).

* A publisher printed where a container would stand (Vancouver ``Publisher; 2018``, Elsevier
  ``in: . Publisher``) is no venue difference (``verdict.publisher_as_venue@1``).
* A reference glued to a title-first reference does not lend it the second one's DOI
  (``verdict.text_merged@1``).
* ``&`` and ``and`` in a title are one word (``normalize.title_and@1``, both tracks).
* A SICI DOI ending in ``-#`` is read whole; a republication year ``1859/2009`` is ambiguous.
* Harvard ``Journal, 12(3), pp.`` is read as volume and issue; a wrong volume is then found.
* A single author head in Vancouver, GB/T document-type marks, a translated title in brackets,
  back-reference tails and access dates do not feed wrong values.
* A published article cited with its preprint's DOI is not plain VERIFIED.
* Article numbers, single registry pages, numeral systems, season issues and appended subtitles
  are reported, never written; an abbreviated page range keeps its form.
* A replacement DOI is written only when a DOI registry names that DOI.
* A heading inside a list and repeated-author dashes do not break the list.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from citeproof.model.enums import ReadTier, Verdict
from citeproof.model.verdict import ACCUSING_VERDICTS
from citeproof.report.reflist_exports import plan_changes
from tests.integration.paste_safety.test_unreliable_reading import _pairs, _run
from tests.support.full_reading import full_reading
from tests.support.paste_world import PASTE_LIST, WORKS, PasteWorld, Work

pytestmark = [pytest.mark.integration, pytest.mark.slow]

NEVER = ACCUSING_VERDICTS | {Verdict.METADATA_MISMATCH}
OK = {Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS}


@pytest.fixture(autouse=True)
def _read_in_full() -> object:
    with full_reading():
        yield


def _results(
    tmp_path: Path, text: str, extra: dict[str, Work] | None = None, world: PasteWorld | None = None
):  # type: ignore[no-untyped-def]
    w = world or PasteWorld({**WORKS, **(extra or {})})
    return _pairs(_run(tmp_path, text if text.endswith("\n") else text + "\n", w))


def _one(tmp_path: Path, text: str, extra: dict[str, Work] | None = None):  # type: ignore[no-untyped-def]
    pairs = _results(tmp_path, text, extra)
    assert len(pairs) == 1
    return pairs[0]


def _changes(record, v):  # type: ignore[no-untyped-def]
    applied = [(c.field, c.before, c.after) for c in plan_changes(record, v) if c.applied]
    reported = [(c.field, c.before, c.after) for c in plan_changes(record, v) if not c.applied]
    return applied, reported


def _w(
    title: str,
    authors: list[tuple[str, str]],
    year: int,
    journal: str = "",
    vol: str = "",
    iss: str = "",
    pages: str = "",
    **kw: object,
) -> Work:
    return Work(title, tuple(authors), year, journal, vol, iss, pages, **kw)  # type: ignore[arg-type]


# -- publisher printed in the container slot ----------------------------------------------------

_CH = {
    "10.9999/ch.1": _w(
        "Cellulose based hydrogels for chronic wound dressings",
        [("Ivan", "Orlov"), ("Ida", "Rand")],
        2018,
        "Handbook of Wound Materials",
        pages="1-18",
        kind="reference-entry",
        publisher="Northfield Academic Press",
    ),
    "10.9999/ch.2": _w(
        "Cellulose based hydrogels for chronic wound dressings",
        [("Ivan", "Orlov"), ("Ida", "Rand")],
        2018,
        pages="1-18",
        kind="book-chapter",
        publisher="Northfield Academic Press",
    ),
    "10.9999/pc.1": _w(
        "Graph sketches for streaming joins",
        [("Uma", "Rao")],
        2019,
        "Proceedings of the Data Systems Meeting",
        pages="10-19",
        kind="proceedings-article",
        publisher="Data Society",
    ),
}


@pytest.mark.parametrize(
    "line",
    [
        "26. Orlov I, Rand I. Cellulose based hydrogels for chronic wound dressings. Northfield Academic Press; 2018. p. 1-18. doi:10.9999/ch.1",
        "Orlov, I., Rand, I., 2018. Cellulose based hydrogels for chronic wound dressings, in: . Northfield Academic Press, pp. 1-18. https://doi.org/10.9999/ch.1",
        "Orlov, I., Rand, I., 2018. Cellulose based hydrogels for chronic wound dressings, in: . Northfield Academic Press, pp. 1-18. https://doi.org/10.9999/ch.2",
        "Rao, U., 2019. Graph sketches for streaming joins, in: . Data Society, pp. 10-19. https://doi.org/10.9999/pc.1",
        "27. Rao U. Graph sketches for streaming joins. Data Society; 2019. p. 10-19. doi:10.9999/pc.1",
        "27. Rao U. Graph sketches for streaming joins. Data Society; 2019. p. 10-19.",
    ],
)
def test_a_publisher_in_the_container_slot_is_no_venue_difference(tmp_path: Path, line: str) -> None:
    _, v = _one(tmp_path, line, _CH)
    assert v.verdict not in NEVER


# -- a title-first reference glued to the one before --------------------------------------------

_ORG = {
    "10.9999/org.1": _w(
        "Global glacier change bulletin number four",
        [],
        2020,
        "Glacier Service Reports",
        "4",
        "",
        "1-90",
        kind="report",
    )
}


@pytest.mark.parametrize(
    "text",
    [
        "Quist, R. (2018). Lichen growth curves on alpine boulders. Arctic Botany Notes, 2(1), 10-20. Global glacier change bulletin number four (2020). Glacier Service Reports, 4, 1-90. https://doi.org/10.9999/org.1",
        "Quist, R. (2018). Lichen growth curves on alpine boulders. Arctic Botany Notes, 2(1), 10-20.Global glacier change bulletin number four (2020). Glacier Service Reports, 4, 1-90. https://doi.org/10.9999/org.1",
        'Quist, Rolf. 2018. "Lichen Growth Curves on Alpine Boulders." Arctic Botany Notes 2 (1): 10-20. "Global Glacier Change Bulletin Number Four." 2020. Glacier Service Reports 4: 1-90. https://doi.org/10.9999/org.1.',
        'Quist, Rolf. "Lichen Growth Curves on Alpine Boulders." Arctic Botany Notes, vol. 2, no. 1, 2018, pp. 10-20. "Global Glacier Change Bulletin Number Four." Glacier Service Reports, vol. 4, 2020, pp. 1-90, https://doi.org/10.9999/org.1.',
    ],
)
def test_a_title_first_reference_glued_on_does_not_lend_its_doi(tmp_path: Path, text: str) -> None:
    for record, v in _results(tmp_path, text, _ORG):
        assert v.verdict not in NEVER
        applied, _ = _changes(record, v)
        assert not [c for c in applied if c[0] == "doi"]


def test_the_same_two_references_on_their_own_lines_are_read_positive_control(tmp_path: Path) -> None:
    text = (
        "Quist, R. (2018). Lichen growth curves on alpine boulders. Arctic Botany Notes, 2(1), 10-20.\n"
        "Global glacier change bulletin number four (2020). Glacier Service Reports, 4, 1-90. https://doi.org/10.9999/org.1\n"
    )
    verdicts = [v.verdict for _, v in _results(tmp_path, text, _ORG)]
    assert len(verdicts) == 2 and verdicts[1] in OK


# -- '&' and 'and' ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("registry", "printed"),
    [
        ("Rivers & reservoirs: sediment budgets", "Rivers and reservoirs: Sediment budgets"),
        ("Rivers &amp; reservoirs: sediment budgets", "Rivers and reservoirs: Sediment budgets"),
        ("Rivers and reservoirs: sediment budgets", "Rivers & reservoirs: Sediment budgets"),
    ],
)
def test_ampersand_and_and_are_one_word_in_titles(tmp_path: Path, registry: str, printed: str) -> None:
    extra = {"10.9999/amp.1": _w(registry, [("Ada", "Nash")], 2015, "Hydro Systems", "3", "2", "10-30")}
    _, v = _one(
        tmp_path,
        f"Nash, A. (2015). {printed}. Hydro Systems, 3(2), 10-30. https://doi.org/10.9999/amp.1",
        extra,
    )
    assert v.verdict is Verdict.VERIFIED


def test_another_title_word_is_still_a_difference_positive_control(tmp_path: Path) -> None:
    extra = {
        "10.9999/amp.1": _w(
            "Rivers & reservoirs: sediment budgets",
            [("Ada", "Nash")],
            2015,
            "Hydro Systems",
            "3",
            "2",
            "10-30",
        )
    }
    _, v = _one(
        tmp_path,
        "Nash, A. (2015). Rivers or reservoirs: Sediment budgets. Hydro Systems, 3(2), 10-30. https://doi.org/10.9999/amp.1",
        extra,
    )
    assert v.verdict is not Verdict.VERIFIED


# -- SICI check character '#' and republication years ------------------------------------------

_SICI = "10.9999/(SICI)1097-4636(199601)30:1<1::AID-JBM1>3.0.CO;2-#"


@pytest.mark.parametrize(
    "line",
    [
        f"Vogt, L. (1996). Hydrogel coatings for orthopaedic screws. Journal of Implant Materials, 30(1), 1-9. https://doi.org/{_SICI}",
        f'[3] L. Vogt, "Hydrogel coatings for orthopaedic screws," J. Implant Mater., vol. 30, no. 1, pp. 1-9, 1996, doi: {_SICI}.',
        f"Vogt, L. (1996) 'Hydrogel coatings for orthopaedic screws', Journal of Implant Materials, 30(1), pp. 1-9. Available at: https://doi.org/{_SICI}.",
    ],
)
def test_a_sici_doi_ending_in_a_hash_is_read_whole(tmp_path: Path, line: str) -> None:
    extra = {
        _SICI.casefold(): _w(
            "Hydrogel coatings for orthopaedic screws",
            [("Lena", "Vogt")],
            1996,
            "Journal of Implant Materials",
            "30",
            "1",
            "1-9",
        )
    }
    record, v = _one(tmp_path, line, extra)
    assert str(record.fields["doi"].value).casefold() == _SICI.casefold()
    assert v.verdict in OK


def test_a_republication_year_is_no_year_difference(tmp_path: Path) -> None:
    extra = {
        "10.9999/old.1": _w(
            "On the motion of glaciers in narrow valleys",
            [("Edwin", "Tyndell")],
            2009,
            "Classic Earth Texts",
            "1",
            "1",
            "1-40",
        )
    }
    record, v = _one(
        tmp_path,
        "Tyndell, E. (1859/2009). On the motion of glaciers in narrow valleys. Classic Earth Texts, 1(1), 1-40. https://doi.org/10.9999/old.1",
        extra,
    )
    assert v.verdict not in NEVER
    applied, _ = _changes(record, v)
    assert not [c for c in applied if c[0] == "year"]


# -- Harvard volume and issue after the journal -------------------------------------------------


def test_harvard_volume_and_issue_are_read_apart_from_the_journal(tmp_path: Path) -> None:
    record, v = _one(
        tmp_path,
        "Albrecht, K. and Moreno, P. (2019) 'Sediment transport in braided river channels', Journal of Fluvial Dynamics, 12(3), pp. 145-167. doi:10.9999/jfd.2019.0145.",
    )
    assert record.fields["journal"].value == "Journal of Fluvial Dynamics"
    assert record.fields["volume"].value == "12" and record.fields["number"].value == "3"
    assert v.verdict is Verdict.VERIFIED


def test_harvard_wrong_volume_is_found_positive_control(tmp_path: Path) -> None:
    record, v = _one(
        tmp_path,
        "Dvorak, M. and Lindqvist, A. (2021) 'Grain boundary diffusion in sintered ceramics', Materials Interfaces Quarterly, 44(4), pp. 512-530. doi:10.9999/miq.2021.0512.",
    )
    assert record.fields["volume"].value == "44"
    assert ("volume", "44", "45") in [(d.field, d.before, d.after) for d in v.field_differences]


def test_a_conference_place_and_date_are_not_part_of_the_proceedings_name(tmp_path: Path) -> None:
    extra = {
        "10.9999/conf.7": _w(
            "Sparse sensing of river ice",
            [("Uma", "Rao")],
            2021,
            "Proceedings of the Cold Regions Sensing Conference",
            pages="5-9",
            kind="proceedings-article",
        )
    }
    record, v = _one(
        tmp_path,
        '[4] U. Rao, "Sparse sensing of river ice," in Proc. Cold Regions Sensing Conf. (CRSC), Kyoto, Japan, Jun. 5–8, 2021, pp. 5–9, doi: 10.9999/conf.7.',
        extra,
    )
    assert "Jun" not in str(record.fields["booktitle"].value)
    assert v.verdict not in NEVER


# -- names, document-type marks, translated titles, tails ---------------------------------------


def test_a_single_vancouver_author_is_never_added_again(tmp_path: Path) -> None:
    extra = {
        "10.9999/pp.1": _w(
            "Microbial mats in hypersaline lagoons",
            [("Rita", "Gomes")],
            2020,
            kind="posted-content",
            publisher="bioRxiv",
        )
    }
    record, v = _one(
        tmp_path, "5. Gomes R. Microbial mats in hypersaline lagoons. bioRxiv; 2020. doi:10.9999/pp.1", extra
    )
    assert not [d for d in v.field_differences if d.field == "author" and d.before is None]
    applied, reported = _changes(record, v)
    assert not [c for c in applied + reported if c[0] == "author" and c[1] is None]


def test_a_gbt_document_type_mark_is_not_read_as_a_reliable_title(tmp_path: Path) -> None:
    extra = {
        "10.9999/gb.1": _w(
            "Sediment cores from northern fjord basins",
            [("Wei", "Zhang"), ("Stewart", "Cao")],
            2020,
            "Journal of Fjord Studies",
            "2",
            "4",
            "55-70",
        )
    }
    record, v = _one(
        tmp_path,
        "[6] Zhang Wei, Cao Stewart. Sediment cores from northern fjord basins[J]. Journal of Fjord Studies, 2020, 2(4): 55-70. DOI: 10.9999/gb.1.",
        extra,
    )
    assert record.read_tier is not ReadTier.READABLE
    assert v.verdict not in NEVER


def test_a_translated_title_in_brackets_is_not_part_of_the_title(tmp_path: Path) -> None:
    extra = {
        "10.9999/j.2001.5638": _w(
            "Qualité du sommeil chez les infirmières de nuit",
            [("Marta A.", "Rossi"), ("Jean-Paul", "Novak"), ("Mpho", "Mahlangu")],
            2001,
            "Journal of Rural Nursing",
            "59",
            "4",
            "13-24",
        )
    }
    record, v = _one(
        tmp_path,
        "Rossi, M. A., Novak, J.-P., & Mahlangu, M. (2001). Qualité du sommeil chez les infirmières de nuit [Sleep quality among night nurses]. Journal of Rural Nursing, 59(4), 13–24. https://doi.org/10.9999/j.2001.5638",
        extra,
    )
    assert "[" not in str(record.fields["title"].value)
    assert v.verdict in OK


def test_a_back_reference_tail_is_not_read_as_pages(tmp_path: Path) -> None:
    extra = {
        "10.9999/k.1": _w(
            "Self-reported sleep quality among shift workers",
            [("Kyung", "Kim")],
            2003,
            "Plant Physiology and Ecology",
            "51",
            "4",
            "1837-1852",
        )
    }
    record, _ = _one(
        tmp_path,
        "Kim, K. (2003). Self-reported sleep quality among shift workers. Plant Physiology and Ecology, 51(4), 1837–1852. https://doi.org/10.9999/k.1 (cited on pp. 12, 45)",
        extra,
    )
    assert "1837" in str(record.fields["pages"].value)


def test_an_access_date_is_never_the_publication_year(tmp_path: Path) -> None:
    extra = {
        "10.9999/v.1": _w(
            "pH buffering capacity of acidified forest soils",
            [("Els", "Van Damme")],
            2020,
            "Forest Soil Research",
            "99",
            "2",
            "",
            article_number="e23171",
        )
    }
    record, v = _one(
        tmp_path,
        "Van Damme, Els. “pH buffering capacity of acidified forest soils.” Forest Soil Research, vol. 99, no. 2, 2020, e23171, https://doi.org/10.9999/v.1. Accessed 5 May 2024.",
        extra,
    )
    year = record.fields.get("year")
    assert year is None or str(year.value) == "2020"
    applied, _ = _changes(record, v)
    assert not [c for c in applied if c[0] == "year"]


def test_a_percent_encoded_resolver_doi_is_read(tmp_path: Path) -> None:
    extra = {
        "10.9999/sib.123": _w(
            "Permafrost carbon release under shrub expansion",
            [("Tove", "Lund")],
            2017,
            "Frost Science",
            "5",
            "2",
            "20-40",
        )
    }
    record, v = _one(
        tmp_path,
        "Lund, T. (2017). Permafrost carbon release under shrub expansion. Frost Science, 5(2), 20-40. https://dx.doi.org/10.9999%2Fsib.123",
        extra,
    )
    assert str(record.fields["doi"].value) == "10.9999/sib.123"
    assert v.verdict is Verdict.VERIFIED


# -- versions -----------------------------------------------------------------------------------


def test_a_published_article_cited_with_its_preprint_doi_is_not_plain_verified(tmp_path: Path) -> None:
    extra = {
        "10.9999/pre.1": _w(
            "Learning sparse codes for river sonar images",
            [("Olaf", "Berg"), ("Pia", "Holt")],
            2020,
            kind="posted-content",
        ),
        "10.9999/pub.1": _w(
            "Learning sparse codes for river sonar images",
            [("Olaf", "Berg"), ("Pia", "Holt")],
            2021,
            "Journal of Sonar Imaging",
            "7",
            "2",
            "50-70",
        ),
    }
    _, v = _one(
        tmp_path,
        "Berg, O., & Holt, P. (2021). Learning sparse codes for river sonar images. Journal of Sonar Imaging, 7(2), 50-70. https://doi.org/10.9999/pre.1",
        extra,
    )
    assert v.verdict is not Verdict.VERIFIED
    assert v.verdict not in NEVER


# -- corrected-list changes that must be reported, never written -------------------------------

_PLE = "Hale, N. (2021). Root exudate profiles of drought stressed sedges. Plant Letters, 17(4), {p}. https://doi.org/10.9999/ple.2021.1004512"


@pytest.mark.parametrize("printed", ["e1004512", "1004512", "4512", "Article 1004512"])
def test_an_article_number_is_never_replaced_by_a_first_page(tmp_path: Path, printed: str) -> None:
    extra = {
        "10.9999/ple.2021.1004512": _w(
            "Root exudate profiles of drought stressed sedges",
            [("Nora", "Hale")],
            2021,
            "Plant Letters",
            "17",
            "4",
            "1-19",
        )
    }
    record, v = _one(tmp_path, _PLE.format(p=printed), extra)
    applied, _ = _changes(record, v)
    assert not [c for c in applied if c[0] == "pages"]


def test_a_printed_range_is_never_replaced_by_a_single_registry_page(tmp_path: Path) -> None:
    extra = {
        "10.9999/ple.2021.0088": _w(
            "Leaf wax chemistry of alpine willows",
            [("Nora", "Hale")],
            2021,
            "Plant Letters",
            "17",
            "4",
            "145",
        )
    }
    record, v = _one(
        tmp_path,
        "Hale, N. (2021). Leaf wax chemistry of alpine willows. Plant Letters, 17(4), 146–167. https://doi.org/10.9999/ple.2021.0088",
        extra,
    )
    applied, _ = _changes(record, v)
    assert not [c for c in applied if c[0] == "pages"]


def test_a_wrong_page_range_is_still_written_positive_control(tmp_path: Path) -> None:
    record, v = _one(
        tmp_path,
        "Dvorak, M., & Lindqvist, A. (2021). Grain boundary diffusion in sintered ceramics. Materials Interfaces Quarterly, 45(4), 512–533. https://doi.org/10.9999/miq.2021.0512",
    )
    applied, _ = _changes(record, v)
    assert [c for c in applied if c[0] == "pages"]


_ROM = "Hale, N. (2011). Seed bank persistence in {m} meadows. Plant Letters, 12({i}), 10-20. https://doi.org/10.9999/rom.2011.000{n}"
_ROM_WORKS = {
    "10.9999/rom.2011.0001": _w(
        "Seed bank persistence in grazed meadows",
        [("Nora", "Hale")],
        2011,
        "Plant Letters",
        "XII",
        "3",
        "10-20",
    ),
    "10.9999/rom.2011.0002": _w(
        "Seed bank persistence in burned meadows",
        [("Nora", "Hale")],
        2011,
        "Plant Letters",
        "12",
        "III",
        "10-20",
    ),
    "10.9999/rom.2011.0003": _w(
        "Seed bank persistence in mown meadows", [("Nora", "Hale")], 2011, "Plant Letters", "12", "3", "10-20"
    ),
}


@pytest.mark.parametrize(
    ("m", "i", "n"), [("grazed", "3", 1), ("burned", "3", 2), ("mown", "iii", 3), ("mown", "Spring", 3)]
)
def test_a_numeral_system_or_a_season_issue_is_never_written(tmp_path: Path, m: str, i: str, n: int) -> None:
    record, v = _one(tmp_path, _ROM.format(m=m, i=i, n=n), _ROM_WORKS)
    assert v.verdict not in NEVER
    applied, _ = _changes(record, v)
    assert not [c for c in applied if c[0] in {"volume", "number"}]


@pytest.mark.parametrize(
    "subtitle", ["SEDGE EXUDATES IN DROUGHT", "Original Research Report", "A field study in two valleys"]
)
def test_an_appended_subtitle_is_never_written(tmp_path: Path, subtitle: str) -> None:
    title = "Root exudate profiles under drought conditions"
    extra = {
        "10.9999/sub.1": _w(
            title,
            [("Nora", "Hale")],
            2021,
            "Plant Letters",
            "17",
            "4",
            "20-39",
            subtitle=(subtitle,),
            openalex_title=f"{title}: {subtitle}",
        )
    }
    record, v = _one(
        tmp_path,
        f"Hale, N. (2021). {title}. Plant Letters, 17(4), 20-39. https://doi.org/10.9999/sub.1",
        extra,
    )
    applied, _ = _changes(record, v)
    assert not [c for c in applied if c[0] == "title"]
    assert v.verdict in OK


@pytest.mark.parametrize(
    ("line", "after"),
    [
        (
            "1. Hale N. Bark beetle outbreaks in montane spruce. Forest Letters. 2011;12(3):441-5. doi:10.9999/ab.2011.0438",
            "438-45",
        ),
        (
            "Hale, Nora. “Bark Beetle Outbreaks in Montane Spruce.” Forest Letters, vol. 12, no. 3, 2011, pp. 441–5, https://doi.org/10.9999/ab.2011.0438.",
            "438–45",
        ),
    ],
)
def test_an_abbreviated_page_range_keeps_its_form(tmp_path: Path, line: str, after: str) -> None:
    extra = {
        "10.9999/ab.2011.0438": _w(
            "Bark beetle outbreaks in montane spruce",
            [("Nora", "Hale")],
            2011,
            "Forest Letters",
            "12",
            "3",
            "438-445",
        )
    }
    record, v = _one(tmp_path, line, extra)
    for field, _, value in _changes(record, v)[0]:
        if field == "pages":
            assert value == after


class _AggregatorOnlyWorld(PasteWorld):
    """The work of the second reference of :data:`PASTE_LIST` is known to OpenAlex only."""


def test_a_replacement_doi_known_to_an_aggregator_only_is_never_written(tmp_path: Path) -> None:
    works = dict(WORKS)
    mel = works["10.9999/mel.2020.0201"]
    works["10.9999/mel.2020.0201"] = Work(
        mel.title,
        mel.authors,
        mel.year,
        mel.journal,
        mel.volume,
        mel.issue,
        mel.pages,
        hidden=frozenset({"crossref", "doi_ra"}),
    )
    for record, v in _results(tmp_path, PASTE_LIST, world=_AggregatorOnlyWorld(works)):
        applied, _ = _changes(record, v)
        assert ("doi", "10.9999/jfd.2019.0145", "10.9999/mel.2020.0201") not in applied


# -- list structure -----------------------------------------------------------------------------


def test_a_heading_inside_a_list_does_not_make_the_list_unreadable(tmp_path: Path) -> None:
    text = (
        "References\n\n"
        "Albrecht, K., & Moreno, P. (2019). Sediment transport in braided river channels. Journal of Fluvial Dynamics, 12(3), 145–167. https://doi.org/10.9999/jfd.2019.0145\n\n"
        "Secondary Sources\n\n"
        "Dvorak, M., & Lindqvist, A. (2021). Grain boundary diffusion in sintered ceramics. Materials Interfaces Quarterly, 45(4), 512–530. https://doi.org/10.9999/miq.2021.0512\n\n"
        "Haddad, F., & Pritchard, O. (2016). Groundwater recharge beneath irrigated orchards. Journal of Hydrological Exchange, 21(2), 33–51.\n"
    )
    pairs = _results(tmp_path, text)
    readable = [r for r, _ in pairs if r.read_tier is ReadTier.READABLE]
    assert len(readable) == 3
    assert all(v.verdict not in NEVER for _, v in pairs)


def test_repeated_author_dashes_start_a_new_reference(tmp_path: Path) -> None:
    text = (
        "Albrecht, Klara, and Pablo Moreno. 2019. “Sediment Transport in Braided River Channels.” Journal of Fluvial Dynamics 12 (3): 145–67. https://doi.org/10.9999/jfd.2019.0145.\n"
        "———. 2021. “Grain Boundary Diffusion in Sintered Ceramics.” Materials Interfaces Quarterly 45 (4): 512–30.\n"
        "Haddad, Fatima. 2016. “Groundwater Recharge beneath Irrigated Orchards.” Journal of Hydrological Exchange 21 (2): 33–51.\n"
    )
    pairs = _results(tmp_path, text)
    assert len(pairs) == 3
    assert all(v.verdict not in NEVER for _, v in pairs)
    assert pairs[0][1].verdict is Verdict.VERIFIED


# -- a DOI typo that lands on another article of the same issue --------------------------------


def test_a_doi_typo_landing_on_another_article_of_the_issue_points_elsewhere(tmp_path: Path) -> None:
    extra = {
        "10.9999/derm.2001.0008": _w(
            "Calcium ointments in the care of chronic plaques",
            [("Lena", "Skov"), ("Colm", "Dunne")],
            2001,
            "Journal of Skin Therapy",
            "2",
            "2",
            "95-120",
        ),
        "10.9999/derm.2001.0009": _w(
            "Topical retinoids for photoaged skin",
            [("Petra", "Holm")],
            2001,
            "Journal of Skin Therapy",
            "2",
            "2",
            "121-130",
        ),
    }
    _, v = _one(
        tmp_path,
        "Skov, L., & Dunne, C. (2001). Calcium ointments in the care of chronic plaques. Journal of Skin "
        "Therapy, 2(2), 95-120. https://doi.org/10.9999/derm.2001.0009",
        extra,
    )
    # ``hybrid.identifier_side@1``: the other work agrees on the identifier only
    assert v.verdict is not Verdict.HYBRID_SUSPECTED


# -- a DOI found by a search that names one version of several ---------------------------------


def test_a_version_doi_found_by_a_search_is_never_proposed(tmp_path: Path) -> None:
    title = "Growth percentile tables for school cohorts"
    extra = {
        "10.9999/zen.101": _w(
            title,
            [("Bo", "Damsk")],
            2024,
            "Data Notes",
            "3",
            "1",
            "1-9",
            relations=(("is-version-of", ("10.9999/zen.100",)),),
        ),
        "10.9999/zen.100": _w(
            title,
            [("Bo", "Damsk")],
            2024,
            "Data Notes",
            "3",
            "1",
            "1-9",
            relations=(("has-version", ("10.9999/zen.101",)),),
        ),
    }
    for record, v in _results(tmp_path, f"Damsk, B. (2024). {title}. Data Notes, 3(1), 1-9.", extra):
        assert v.verdict not in NEVER
        assert any(t.rule == "verdict.text_version_search@1" for t in v.trace)
        applied, reported = _changes(record, v)
        assert not [c for c in applied + reported if c[0] == "doi"]
