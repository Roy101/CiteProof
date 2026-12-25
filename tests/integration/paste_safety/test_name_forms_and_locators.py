# ruff: noqa: RUF001
"""A reference that names its work in another form is not accused, and a registry record that
may be another version or another count of the work does not rewrite the reference:

* the record of the reference's own DOI holds the original-language title of a work printed
  with its English title, and a printed name differs from the record's only in form (a
  one-letter slip, one part of a compound name, ``oe`` for ``ø``): the DOI is not said to
  point elsewhere (``verdict.text_elsewhere_form@1``);
* names written in another romanisation (``ts``/``c``, ``ju``/``yu``, ``w``/``v``,
  ``tsch``/``ch``, Hepburn and Kunrei Japanese, ``Jeong``/``Chung``) are one person
  (``verdict.name_romanisation@1``);
* a venue printed with a place or edition qualifier (``(Helsinki)``, ``(London, England)``) or
  a place word after an abbreviation is not another venue (``verdict.venue_qualifier@1``);
* a recurring title in the same serial (an introduction, a reply, an annual report) in another
  year, volume or issue is no second work (``hybrid.text_second_side@2``);
* a transliterated original-language title with a mistyped DOI is not called fabricated
  (``verdict.text_fabrication_script@1``);
* volume, issue and pages are written only from a record that names the printed journal, and a
  volume or issue only from a journal article's record (``reflist.locator_venue@1``); a printed
  range inside or around the record's range with no end page in common is not changed
  (``reflist.pages_inside@1``); a year after the pages is no second part of a page list; a
  volume printed but not read is not suggested as missing (``reflist.add_printed@1``);
* a work with no author whose title opens like a name (``Word X: ...``) is not read as having
  that author, so it is never charged with another author (``authors.title_head_name@1``).

The checks run the real pipeline against :class:`~tests.support.paste_world.PasteWorld` over
made-up works under the unassigned prefix 10.9999, each with a positive control.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from citeproof.model.enums import Verdict
from citeproof.report.reflist_exports import plan_changes
from tests.integration.paste_safety.test_cross_check import NEVER, _nothing_written, _run
from tests.support.paste_world import WORKS, Work

pytestmark = [pytest.mark.integration, pytest.mark.slow]

#: Three ordinary companions, so that the list's style is clear.
_APA = (
    "Albrecht, K., & Moreno, P. (2019). Sediment transport in braided river channels. Journal of Fluvial "
    "Dynamics, 12(3), 145–167. https://doi.org/10.9999/jfd.2019.0145\n"
    "Castellanos, D. (2018). Phonological drift in isolated island dialects. Journal of Language Variation, "
    "30(1), 77–98. https://doi.org/10.9999/jlv.2018.0077\n"
    "Dvorak, M., & Lindqvist, A. (2021). Grain boundary diffusion in sintered ceramics. Materials Interfaces "
    "Quarterly, 45(4), 512–530. https://doi.org/10.9999/miq.2021.0512\n"
)
_IEEE = (
    "[2] D. Castellanos, “Phonological drift in isolated island dialects,” Journal of Language Variation, "
    "vol. 30, no. 1, pp. 77–98, 2018, doi: 10.9999/jlv.2018.0077.\n"
    "[3] M. Dvorak and A. Lindqvist, “Grain boundary diffusion in sintered ceramics,” Materials Interfaces "
    "Quarterly, vol. 45, no. 4, pp. 512–530, 2021, doi: 10.9999/miq.2021.0512.\n"
    "[4] F. Haddad and O. Pritchard, “Groundwater recharge beneath irrigated orchards,” Journal of "
    "Hydrological Exchange, vol. 21, no. 2, pp. 33–51, 2016, doi: 10.9999/jhe.2016.0033.\n"
)


def _outcome(tmp_path: Path, line: str, extra: dict[str, Work], companions: str = _APA):  # type: ignore[no-untyped-def]
    works = dict(WORKS)
    works.update(extra)
    return _run(tmp_path, line + "\n" + companions, works)


def _verdict_of(outcome, needle: str):  # type: ignore[no-untyped-def]
    records = {r.record_id: r for r in outcome.result.records}
    for v in outcome.result.verifications:
        if needle in records[v.record_id].raw_text:
            return records[v.record_id], v
    raise AssertionError(needle)


# -- the cited work in another form ---------------------------------------------------------------

_FEN = "Nordisk Myrtidskrift"
_ORIGINAL = "Kvävefastläggning i återvätta högmossar i norra Kvarnland"
_ENGLISH = "Nitrogen retention in rewetted raised bogs of northern Kvarnland"


@pytest.mark.parametrize(
    ("record_names", "printed"),
    [
        ((("Anna", "Lindvqist"), ("Erik", "Joransson")), "Lindqvist, A., & Joranson, E."),  # one-letter slips
        ((("Anna", "Lindvqist Berg"), ("Erik", "Joransson-Ek")), "Lindvqist, A., & Joransson, E."),  # parts
        ((("Bo", "Møllerud"), ("Asta", "Sørvang")), "Moellerud, B., & Soervang, A."),  # ø as oe
    ],
)
def test_a_translated_title_with_a_name_in_another_form_is_not_another_work(
    tmp_path: Path, record_names: tuple[tuple[str, str], ...], printed: str
) -> None:
    work = Work(_ORIGINAL, record_names, 2014, _FEN, "108", "2", "88-102")
    line = f"{printed} (2014). {_ENGLISH}. {_FEN}, 108(2), 88–102. https://doi.org/10.9999/nmt.2014.88"
    outcome = _outcome(tmp_path, line, {"10.9999/nmt.2014.88": work})
    _, v = _verdict_of(outcome, printed[:8])
    assert v.verdict not in NEVER, v.signals
    assert any(t.rule == "verdict.text_elsewhere_form@1" for t in v.trace)
    _nothing_written(outcome)


def test_a_doi_record_by_other_people_with_other_locators_still_points_elsewhere(tmp_path: Path) -> None:
    work = Work(
        _ORIGINAL, (("Gunn", "Mathisrud"), ("Odd", "Rambeck")), 2009, "Myrforskning", "12", "1", "4-9"
    )
    line = (
        f"Lindvqist, A., & Joransson, E. (2014). {_ENGLISH}. {_FEN}, 108(2), 88–102. "
        "https://doi.org/10.9999/nmt.2014.88"
    )
    _, v = _verdict_of(_outcome(tmp_path, line, {"10.9999/nmt.2014.88": work}), "Lindvqist")
    assert v.verdict is Verdict.ID_POINTS_ELSEWHERE


def test_one_near_name_in_a_long_list_does_not_stop_the_charge_positive_control(tmp_path: Path) -> None:
    # another paper of the same year whose list shares one name part with the printed list
    work = Work(
        _ORIGINAL,
        (("Gunn", "Mathisrud"), ("Odd", "Rambeck"), ("Siv", "Lindvqistberg"), ("Ola", "Tveiten")),
        2014,
        "Myrforskning",
        "12",
        "1",
        "4-9",
    )
    line = (
        f"Lindvqist, A., Joransson, E., Brekkhus, T., & Solvang, M. (2014). {_ENGLISH}. {_FEN}, 108(2), "
        "88–102. https://doi.org/10.9999/nmt.2014.88"
    )
    _, v = _verdict_of(_outcome(tmp_path, line, {"10.9999/nmt.2014.88": work}), "Lindvqist")
    assert v.verdict is Verdict.ID_POINTS_ELSEWHERE, v.trace


# -- names in another romanisation ----------------------------------------------------------------

_TITLE = "Nitrogen retention in restored peat bogs of the Kvarn basin"
_VENUE = "Peatland Research Letters"


@pytest.mark.parametrize(
    ("record_names", "printed"),
    [
        ((("Aleksandr", "Kuzmetsov"), ("Boris", "Yurchev")), "Kuzmecov, A., & Jurchev, B."),
        ((("Hyun", "Jeong"), ("Su", "Gang")), "Chung, H., & Kang, S."),
        ((("Kenji", "Tsuchimura"), ("Mai", "Fujinaga")), "Tutimura, K., & Huzinaga, M."),
        ((("Pyotr", "Tchaikoval"), ("Sergei", "Rakhmanoff")), "Tschaikowal, P., & Rakhmanow, S."),
        ((("Yuri", "Zhuravlyov"), ("Sanna", "Virtanen")), "Žuravlev, J., & Virtanen, S."),
    ],
)
@pytest.mark.parametrize("doi", [True, False])
def test_names_in_another_romanisation_are_not_other_people(
    tmp_path: Path, record_names: tuple[tuple[str, str], ...], printed: str, doi: bool
) -> None:
    work = Work(_TITLE, record_names, 2017, _VENUE, "5", "2", "88-102")
    line = f"{printed} (2017). {_TITLE}. {_VENUE}, 5(2), 88–102." + (
        " https://doi.org/10.9999/prl.2017.12" if doi else ""
    )
    outcome = _outcome(tmp_path, line, {"10.9999/prl.2017.12": work})
    _, v = _verdict_of(outcome, printed[:6])
    assert v.verdict not in NEVER, v.signals
    _nothing_written(outcome)


def test_other_names_are_still_other_people_positive_control(tmp_path: Path) -> None:
    work = Work(_TITLE, (("Aleksandr", "Kuzmetsov"), ("Boris", "Yurchev")), 2017, _VENUE, "5", "2", "88-102")
    line = f"Virtanen, S., & Ekholm, J. (2017). {_TITLE}. {_VENUE}, 5(2), 88–102. https://doi.org/10.9999/prl.2017.12"
    _, v = _verdict_of(_outcome(tmp_path, line, {"10.9999/prl.2017.12": work}), "Virtanen")
    assert v.verdict is Verdict.METADATA_MISMATCH


# -- a venue with a place or edition qualifier ----------------------------------------------------


@pytest.mark.parametrize(
    ("record_venue", "printed_venue"),
    [
        ("Peatland Research Letters", "Peatland Res. Lett. (Helsinki)"),
        ("Journal of Peatland Research", "J. Peatland Res. (Helsinki)"),
        ("The Fenland Gazette", "Fenland Gazette (London, England)"),
        ("The Fen Journal", "Fen Journal (Clinical Research Ed.)"),
        ("Comptes Rendus de la Société des Tourbières", "C. R. Soc. Tourb. Paris"),
    ],
)
def test_a_venue_with_a_place_or_edition_qualifier_is_not_another_venue(
    tmp_path: Path, record_venue: str, printed_venue: str
) -> None:
    work = Work(
        _TITLE, (("Aleksandr", "Kuzmetsov"), ("Boris", "Yurchev")), 2017, record_venue, "5", "2", "88-102"
    )
    line = (
        f"Kuzmetsov, A., & Yurchev, B. (2017). {_TITLE}. {printed_venue}, 5(2), 88–102. "
        "https://doi.org/10.9999/prl.2017.12"
    )
    _, v = _verdict_of(_outcome(tmp_path, line, {"10.9999/prl.2017.12": work}), "Kuzmetsov")
    assert v.verdict is not Verdict.METADATA_MISMATCH, v.trace


def test_another_venue_with_a_qualifier_is_still_another_venue_positive_control(tmp_path: Path) -> None:
    work = Work(_TITLE, (("Aleksandr", "Kuzmetsov"), ("Boris", "Yurchev")), 2017, _VENUE, "5", "2", "88-102")
    line = (
        f"Kuzmetsov, A., & Yurchev, B. (2017). {_TITLE}. Mire Ecology Reports (Helsinki), 5(2), 88–102. "
        "https://doi.org/10.9999/prl.2017.12"
    )
    _, v = _verdict_of(_outcome(tmp_path, line, {"10.9999/prl.2017.12": work}), "Kuzmetsov")
    assert v.verdict is Verdict.METADATA_MISMATCH


# -- a recurring title in the same serial ---------------------------------------------------------

_INTRO = "Introduction to the special issue on peatland restoration in the Kvarn basin"


@pytest.mark.parametrize(
    "printed",
    [
        f"Virtanen, S., & Ekholm, J. (2017). {_INTRO}. {_VENUE}, 5(2), 85–87.",  # other year, volume, pages
        f"Virtanen, S., & Ekholm, J. (2012). {_INTRO}. {_VENUE}, 1(4), 85–87.",  # other issue and pages
    ],
)
def test_a_recurring_title_in_the_same_serial_is_no_second_work(tmp_path: Path, printed: str) -> None:
    work = Work(_INTRO, (("Mara", "Quistel"), ("Olle", "Rydmark")), 2012, _VENUE, "1", "1", "1-3")
    outcome = _outcome(tmp_path, printed, {"10.9999/prl.2012.1": work})
    _, v = _verdict_of(outcome, "Virtanen")
    assert v.verdict not in NEVER, v.signals


def test_the_same_item_by_other_authors_is_still_a_hybrid_positive_control(tmp_path: Path) -> None:
    work = Work(_INTRO, (("Mara", "Quistel"), ("Olle", "Rydmark")), 2017, _VENUE, "5", "2", "85-87")
    printed = f"Virtanen, S., & Ekholm, J. (2017). {_INTRO}. {_VENUE}, 5(2), 85–87."
    _, v = _verdict_of(_outcome(tmp_path, printed, {"10.9999/prl.2017.85": work}), "Virtanen")
    assert v.verdict is Verdict.HYBRID_SUSPECTED


# -- a transliterated title with a mistyped DOI --------------------------------------------------


def test_a_transliterated_title_with_a_mistyped_doi_is_not_called_fabricated(tmp_path: Path) -> None:
    work = Work(
        "Nitrogen retention in restored peat bogs of western Kvarnland",
        (("Aleksandr", "Kuzmetsov"), ("Yuri", "Zhuravlyov")),
        2010,
        "Eurasian Mire Science",
        "43",
        "5",
        "88-102",
    )
    line = (
        "Kuzmetsov, A., & Zhuravlyov, Y. (2010). Uderzhanie azota v vosstanovlennykh torfyanykh bolotakh "
        "Zapadnoj Kvarnii. Eurasian Mire Science, 43(5), 88–102. https://doi.org/10.9999/ems.2010.89"
    )
    _, v = _verdict_of(_outcome(tmp_path, line, {"10.9999/ems.2010.88": work}), "Kuzmetsov")
    assert v.verdict is not Verdict.LIKELY_FABRICATED, v.trace


# -- locators from a record that may be another version -------------------------------------------

_DOI = "10.9999/jfd.2019.0145"
_T = "Sediment transport in braided river channels"
_A = (("Klara", "Albrecht"), ("Pablo", "Moreno"))
_PRINTED = (
    "Albrecht, K., & Moreno, P. (2019). Sediment transport in braided river channels. Journal of Fluvial "
    "Dynamics, {v}({i}), {p}. https://doi.org/10.9999/jfd.2019.0145"
)


def _applied(tmp_path: Path, work: Work, line: str, companions: str = _APA) -> list[tuple[str, str | None]]:
    record, v = _verdict_of(_outcome(tmp_path, line, {_DOI: work}, companions), "Albrecht")
    return [(c.field, c.after) for c in plan_changes(record, v) if c.applied]


@pytest.mark.parametrize("kind", ["journal-article", "proceedings-article", "book-chapter"])
@pytest.mark.parametrize(("volume", "pages"), [("12", "150-158"), ("5", "145-160")])
def test_a_record_with_no_container_writes_no_locator(
    tmp_path: Path, kind: str, volume: str, pages: str
) -> None:
    work = Work(_T, _A, 2019, "", volume, "", pages, kind=kind)
    assert _applied(tmp_path, work, _PRINTED.format(v=12, i=3, p="145–167")) == []


def test_a_record_of_the_printed_journal_still_writes_a_page_slip_positive_control(tmp_path: Path) -> None:
    work = Work(_T, _A, 2019, "Journal of Fluvial Dynamics", "12", "3", "145-168")
    assert _applied(tmp_path, work, _PRINTED.format(v=12, i=3, p="145–167")) == [("pages", "145–168")]


def test_a_proceedings_record_volume_is_never_written(tmp_path: Path) -> None:
    work = Work(
        _T,
        _A,
        2019,
        "Proceedings of the Fluvial Conference",
        "1234",
        "",
        "145-167",
        kind="proceedings-article",
    )
    line = (
        "[1] K. Albrecht and P. Moreno, “Sediment transport in braided river channels,” in Proceedings of the "
        "Fluvial Conference, vol. 2, 2019, pp. 145–167, doi: 10.9999/jfd.2019.0145."
    )
    assert _applied(tmp_path, work, line, _IEEE) == []


def test_a_journal_record_volume_is_still_written_positive_control(tmp_path: Path) -> None:
    work = Work(_T, _A, 2019, "Journal of Fluvial Dynamics", "12", "3", "145-167")
    assert _applied(tmp_path, work, _PRINTED.format(v=13, i=3, p="145–167")) == [("volume", "12")]


@pytest.mark.parametrize("printed", ["150–155", "100–200"])
def test_a_range_inside_or_around_the_record_range_is_not_changed(tmp_path: Path, printed: str) -> None:
    work = Work(_T, _A, 2019, "Journal of Fluvial Dynamics", "12", "3", "145-167")
    assert _applied(tmp_path, work, _PRINTED.format(v=12, i=3, p=printed)) == []


@pytest.mark.parametrize(("printed", "written"), [("150–167", "145–167"), ("145–160", "145–167")])
def test_a_range_sharing_an_end_page_is_still_changed_positive_control(
    tmp_path: Path, printed: str, written: str
) -> None:
    work = Work(_T, _A, 2019, "Journal of Fluvial Dynamics", "12", "3", "145-167")
    assert _applied(tmp_path, work, _PRINTED.format(v=12, i=3, p=printed)) == [("pages", written)]


def test_ieee_pages_followed_by_the_year_are_written(tmp_path: Path) -> None:
    work = Work(_T, _A, 2019, "Journal of Fluvial Dynamics", "12", "3", "145-167")
    line = (
        "[1] K. Albrecht and P. Moreno, “Sediment transport in braided river channels,” Journal of Fluvial "
        "Dynamics, vol. 13, no. 4, pp. 145–176, 2019, doi: 10.9999/jfd.2019.0145."
    )
    assert sorted(_applied(tmp_path, work, line, _IEEE)) == [
        ("number", "3"),
        ("pages", "145–167"),
        ("volume", "12"),
    ]


def test_a_page_list_is_still_not_changed_positive_control(tmp_path: Path) -> None:
    work = Work(_T, _A, 2019, "Journal of Fluvial Dynamics", "12", "3", "145-167")
    line = (
        "[1] K. Albrecht and P. Moreno, “Sediment transport in braided river channels,” Journal of Fluvial "
        "Dynamics, vol. 12, no. 3, pp. 145–150, 170–175, 2019, doi: 10.9999/jfd.2019.0145."
    )
    assert _applied(tmp_path, work, line, _IEEE) == []


# -- a work with no author, its title first -------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        "Quillworts R: A survey of fen margins. (2019). Journal of Fluvial Dynamics, 12(3), 145–167. "
        "https://doi.org/10.9999/jfd.2019.0145",
        "Formula K: on the drift of braided channels. (2019). Journal of Fluvial Dynamics, 12(3), 145–167. "
        "https://doi.org/10.9999/jfd.2019.0145",
    ],
)
def test_a_title_that_opens_like_a_name_is_not_an_author_to_accuse(tmp_path: Path, line: str) -> None:
    title = line.split(". (2019)")[0]
    work = Work(title, (("Tove", "Orvik"),), 2019, "Journal of Fluvial Dynamics", "12", "3", "145-167")
    record, v = _verdict_of(_outcome(tmp_path, line, {_DOI: work}), "(2019). Journal of Fluvial")
    assert v.verdict not in NEVER, v.trace
    assert not [c for c in plan_changes(record, v) if c.applied]


def test_a_short_name_near_a_record_name_does_not_stop_the_charge_positive_control(tmp_path: Path) -> None:
    # ``Lee`` is a form of ``Li`` and of many other short names: it says nothing about the work
    work = Work(_ORIGINAL, (("Wen", "Li"), ("Odd", "Rambeck")), 2014, "Myrforskning", "12", "1", "4-9")
    line = f"Lee, J., et al. (2014). {_ENGLISH}. {_FEN}, 108(2), 88–102. https://doi.org/10.9999/nmt.2014.88"
    _, v = _verdict_of(_outcome(tmp_path, line, {"10.9999/nmt.2014.88": work}), "Lee, J.")
    assert v.verdict is Verdict.ID_POINTS_ELSEWHERE, v.trace
