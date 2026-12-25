# ruff: noqa: RUF001
"""When the registry record is the cited work in another form, nothing is accused; when it is
another work, nothing is written (``verdict.group_record@1``, ``hybrid.one_work_retitled@1``,
``verdict.text_fabrication_script@1``, ``verdict.text_other_part@1``, ``reflist.pages_overlap@1``).

* a record whose author list is only a group (a consortium, collaboration or committee byline)
  cannot show that the printed writing committee is "other people";
* a record that agrees on the identifier, the authors in order, the year, the volume and the
  first page is the cited work under another title (an original-language title of a translated
  paper), so a second work of the printed title does not make the reference a hybrid;
* a title in a non-Latin script is often held by the registries only under its English title,
  so a failed search for it is no sign that the work does not exist;
* a record of a sibling part (Part I against a printed Part II) is another work: it is not
  linked and its locators are never written;
* a record whose pages touch the printed range at one page only (an erratum, the next item of
  the issue) does not confirm the issue or the pages.

The checks run the real pipeline against :class:`~tests.support.paste_world.PasteWorld` over
made-up works under the unassigned prefix 10.9999, each with a positive control.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from citeproof.model.enums import Verdict
from citeproof.report.reflist_exports import plan_changes
from tests.integration.paste_safety.test_cross_check import NEVER, _first, _nothing_written, _run
from tests.support.paste_world import Work

pytestmark = [pytest.mark.integration, pytest.mark.slow]

FEN = "Fen Hydrology Letters"
TRIAL = "Drained peat and the yield of spring barley on lowland farms"
PRINTED_TRIAL = f"Quorvan, T., Brenhaus, K. L., & Ostlund, M. (2019). {TRIAL}. {FEN}, 22(4), 301–312."


@pytest.mark.parametrize(
    "group", ["FENLAND Investigators", "Lowland Peat Consortium", "PEATYIELD Collaboration"]
)
@pytest.mark.parametrize("literal", [False, True])
@pytest.mark.parametrize("doi", [False, True])
def test_a_record_that_lists_only_a_group_is_not_other_authors(
    tmp_path: Path, group: str, literal: bool, doi: bool
) -> None:
    works = {
        "10.9999/fhl.2019.301": Work(
            TRIAL, (("", group),), 2019, FEN, "22", "4", "301-312", groups_as_literals=literal
        )
    }
    text = PRINTED_TRIAL + (" https://doi.org/10.9999/fhl.2019.301" if doi else "") + "\n"
    outcome = _run(tmp_path, text, works)
    _, v = _first(outcome)
    assert v.verdict not in NEVER, v.signals
    _nothing_written(outcome)


def test_a_record_that_lists_other_persons_is_still_a_hybrid(tmp_path: Path) -> None:
    works = {
        "10.9999/fhl.2019.301": Work(
            TRIAL, (("Wren", "Abernathy"), ("Pell", "Castellano")), 2019, FEN, "22", "4", "301-312"
        )
    }
    _, v = _first(_run(tmp_path, PRINTED_TRIAL + "\n", works))
    assert v.verdict is Verdict.HYBRID_SUSPECTED


# -- the cited work under its original-language title --------------------------------------------

ENGLISH = "Grazing pressure and orchid decline in coastal meadows"
ORIGINAL = "Beitedruck og orkidétilbakegang i kystenger"
NORDIC = "Nordisk Botanisk Tidsskrift"
TRANSLATED = (
    f"Halvorsrud, E., & Tvedt, S. (2014). {ENGLISH}. {NORDIC}, 61(3), 211–224. "
    "https://doi.org/10.9999/nbt.2014.211\n"
)


def _translated_world(cited_authors: tuple[tuple[str, str], ...]) -> dict[str, Work]:
    return {
        "10.9999/nbt.2014.211": Work(ORIGINAL, cited_authors, 2014, NORDIC, "61", "3", "211-224"),
        # another work, by other people, that carries the printed English title
        "10.9999/cmr.2009.40": Work(
            ENGLISH,
            (("Rosa", "Penhallow"), ("Ike", "Darrow")),
            2009,
            "Coastal Meadow Review",
            "12",
            "1",
            "40-52",
        ),
    }


def test_a_record_under_another_title_is_not_a_second_work(tmp_path: Path) -> None:
    works = _translated_world((("Eira", "Halvorsrud"), ("Sigve", "Tvedt")))
    _, v = _first(_run(tmp_path, TRANSLATED, works))
    assert v.verdict not in NEVER, v.signals


def test_a_doi_record_by_other_people_is_still_accused(tmp_path: Path) -> None:
    works = _translated_world((("Gunn", "Mathisen"), ("Odd", "Rambeck")))
    _, v = _first(_run(tmp_path, TRANSLATED, works))
    assert v.verdict in {Verdict.HYBRID_SUSPECTED, Verdict.ID_POINTS_ELSEWHERE}


# -- a title in a non-Latin script with a mistyped DOI -------------------------------------------

GREEK = "Η επίδραση της αλατότητας στην ανάπτυξη των φυκών"


def test_a_title_in_another_script_is_not_called_fabricated(tmp_path: Path) -> None:
    works = {
        "10.9999/hml.2012.7": Work(
            "Effect of salinity on algal growth",
            (("Nikos", "Karvelas"),),
            2012,
            "Hellenic Marine Letters",
            "9",
            "2",
            "70-81",
        )
    }
    text = f"Karvelas, N. (2012). {GREEK}. Thalassa, 9(2), 70–81. https://doi.org/10.9999/hml.2012.70\n"
    _, v = _first(_run(tmp_path, text, works))
    assert v.verdict is not Verdict.LIKELY_FABRICATED, v.signals


def test_a_latin_title_that_nobody_holds_is_still_called_fabricated(tmp_path: Path) -> None:
    works = {
        "10.9999/hml.2012.7": Work(
            "Effect of salinity on algal growth",
            (("Nikos", "Karvelas"),),
            2012,
            "Hellenic Marine Letters",
            "9",
            "2",
            "70-81",
        )
    }
    text = (
        "Karvelas, N. (2012). Tidal mixing of brackish water in shallow lagoons. "
        "Thalassa, 9(2), 70–81. https://doi.org/10.9999/hml.2012.70\n"
    )
    _, v = _first(_run(tmp_path, text, works))
    assert v.verdict is Verdict.LIKELY_FABRICATED


# -- the record of a sibling part ----------------------------------------------------------------

PARTS = "Ice jams on braided lowland rivers"
PEOPLE = (("Tessa", "Quorvan"), ("Kai", "Brenhaus"))


def test_the_record_of_another_part_is_not_linked_and_nothing_is_written(tmp_path: Path) -> None:
    works = {
        "10.9999/fhl.2017.50": Work(f"{PARTS}. Part 1", PEOPLE, 2017, FEN, "20", "1", "50-66"),
        "10.9999/fhl.2017.66": Work(f"{PARTS}. Part 2", PEOPLE, 2017, FEN, "20", "1", "66-81"),
    }
    text = (
        f"Quorvan, T., & Brenhaus, K. (2017). {PARTS}. Part 2. {FEN}, 20(1), 66–81. "
        "https://doi.org/10.9999/fhl.2017.50\n"
    )
    outcome = _run(tmp_path, text, works)
    record, v = _first(outcome)
    assert v.verdict not in NEVER
    assert v.verdict is not Verdict.VERIFIED_WITH_CORRECTIONS
    _nothing_written(outcome)
    assert not [c for c in plan_changes(record, v) if c.applied]


# -- a record that touches the printed pages at one page ----------------------------------------

DRIFT = "Seasonal drift of diatoms in lowland canals"


def test_a_record_that_touches_the_printed_pages_at_one_page_is_not_written(tmp_path: Path) -> None:
    works = {
        "10.9999/fhl.2016.40": Work(DRIFT, PEOPLE, 2016, FEN, "19", "3", "40-58"),
        # a correction notice of the same title, in a later issue, starting on the last page
        "10.9999/fhl.2016.c58": Work(DRIFT, PEOPLE, 2016, FEN, "19", "6", "58-59"),
    }
    text = (
        f"Quorvan, T., & Brenhaus, K. (2016). {DRIFT}. {FEN}, 19(3), 40–58. "
        "https://doi.org/10.9999/fhl.2016.c58\n"
    )
    outcome = _run(tmp_path, text, works)
    _, v = _first(outcome)
    assert v.verdict not in NEVER
    _nothing_written(outcome)


def test_a_record_that_shares_most_of_the_pages_is_still_written(tmp_path: Path) -> None:
    works = {"10.9999/fhl.2016.40": Work(DRIFT, PEOPLE, 2016, FEN, "19", "3", "40-58")}
    text = (
        f"Quorvan, T., & Brenhaus, K. (2016). {DRIFT}. {FEN}, 19(3), 40–59. "
        "https://doi.org/10.9999/fhl.2016.40\n"
    )
    record, v = _first(_run(tmp_path, text, works))
    applied = [c for c in plan_changes(record, v) if c.applied]
    assert [c.field for c in applied] == ["pages"]
