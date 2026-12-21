# ruff: noqa: RUF001
"""Reading caps of the full paste check (0.2.0). Every journal abbreviation here is made up
(``Qorv.``, ``Zelt.``, ``Brnd.``), so a rule cannot rest on a word list: a reading that may be
wrong is never ``readable`` with its identity fields HIGH.
"""

from __future__ import annotations

import pytest

from citeproof.formats.reflist import read_reference_list
from citeproof.model.enums import ReadTier
from tests.support.full_reading import full_reading
from tests.unit.formats_reflist.helpers import words


def _entries(text: str) -> list[object]:
    with full_reading():
        return list(read_reference_list(text, words=words()).entries)


def _not_trusted(text: str) -> None:
    for e in _entries(text):
        assert not e.identity_fields_high, e.raw_text  # type: ignore[attr-defined]
        assert e.tier is not ReadTier.READABLE, (e.raw_text, e.reasons)  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "line",
    [
        # Elsevier numbered: the first abbreviated word of the journal after the comma title
        "[1] A. Okonkwo, P. Moreno, Soil carbon storage in boreal peatlands, Qorv. Zelt Brnd. 16 (2010) 145–167.",
        "[1] L. Brennan, Urban heat islands in mid-sized cities, Qorv Zel. Qorv Brnd. 11 (2012) 201–219.",
        # physics and chemistry styles print no article title
        "[1] K. L. Osborne, M. Tanaka, and R. Patel, Qorv. Zelt. 15, 135 (2012).",
        "[1] X. Silva, A. Garcia, L. Brennan and N. Johansson, Qorv Brnd. Zelt., 2013, 119, 1230–1257.",
        "[1] A. Castellanos, J. Qorv. Zelt. Res. 25, 2081 (2005).",
        # a dotted particle cut at its full stop
        "[1] P. Moreno, B. St. John, Glacier retreat in the Andes, Qorv. Zelt. 14 (2018) 1–19.",
        # initials of a name at the start of the title
        "(1) Pritchard, K. J. S. Mill on peer feedback. Qorv. Zelt. Syst. 2014, 9 (11), 81–94.",
    ],
)
def test_a_reading_that_may_put_venue_or_name_words_in_the_title_is_not_trusted(line: str) -> None:
    _not_trusted(line + "\n")


@pytest.mark.parametrize("sep", ["\n", "\n\n"])
def test_din_name_list_rests_are_not_read_as_the_title_in_any_layout(sep: str) -> None:
    text = sep.join(
        [
            "SILVA, Xavier ; GARCIA, Anna ; BRENNAN, Lucia ; u. a.: Why soil carbon storage matters for the "
            "Andes. In: Qorv Imaginary Brnd 119 (2013), Nr. 12, S. 1230–1257",
            "GARCIA, Mehmet ; JOHANSSON, Xavier ; TEN BRINK, Ingrid: In search of urban heat islands in "
            "mid-sized cities. In: Journal of Urban Climate 12 (2015), Nr. 3, S. 45–67",
        ]
    )
    for e in _entries(text + "\n"):
        title = e.parsed.value("title") or ""  # type: ignore[attr-defined]
        if title.startswith(("u. a.", "TEN BRINK")):
            assert e.tier is not ReadTier.READABLE  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "line",
    [
        "Le Roux, Jose Luis, Oluwaseun de la Cruz, and Dmitri Tanaka. “Soil carbon in limpets.” Qorv Brnd "
        "92, no. 10 (2012): 2084–2111.",
        "Da Silva, Ana Maria, and Wen Kim. “Coral bleaching in the Red Sea.” Qorv Brnd 12, no. 3 (2015): 45–67.",
    ],
)
def test_two_word_family_and_given_names_are_not_split_at_high(line: str) -> None:
    _not_trusted(line + "\n")


@pytest.mark.parametrize(
    "line",
    [
        "[1] A. Okonkwo, P. Moreno, Soil carbon storage in boreal peatlands, Journal of Peat Studies 16 (2010) 145–167.",
        "(1) Moreno, P.; Brennan, L. Glacier retreat in the tropical Andes. Qorv. Zelt. 2018, 14 (2), 1–19.\n"
        "(2) Albrecht, K.; Moreno, P. Sediment transport in braided river channels. Qorv. Brnd. 2019, 12 (3), "
        "145–167.",
        "Moreno, Pablo, and Laura Brennan. “Glacier retreat in the tropical Andes.” Qorv Brnd 14, no. 2 (2018): 1–19.",
    ],
)
def test_ordinary_references_are_still_read_positive_control(line: str) -> None:
    for e in _entries(line + "\n"):
        assert e.tier is ReadTier.READABLE, e.reasons  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "text",
    [
        # a subtitle read as the place of publication (``caps.address_shape@1``)
        "Quillan, G.-R. (2021). Odile Varn, Histoire des marais. Le temps de Mai 68: Paris, Brnd, 2021, 560 p. "
        "Qorv Zelt. https://doi.org/10.9999/q.2021",
        "Ravel, S., 2022. Anouk Tess, 1797. Pour une histoire des vents: Lyon, Zelt, 2022. Qorv Brnd 5. "
        "https://doi.org/10.9999/r.2022",
        # a subtitle read as the journal (``caps.article_venue@1``)
        "Quillan, Andrea. Morphological Patterns. A Theory of Vowel Length. 2019.",
        # two family names that may be one person (``caps.two_families@1``)
        "2. Qorvan, Zeltmann (2012) Effect of slow fluctuations on cluster-forming fluids. Qorv Brnd Zelt "
        "15:23604. https://doi.org/10.9999/q.2012",
        "Qorvan, Zeltmann, 2012. Effect of slow fluctuations on cluster-forming fluids. Qorv Brnd Zelt 15, 23604.",
        # the end of a long name list read as the title (``caps.name_list_title@1``)
        "[3] Ana Quill, Bo Zelt, Cy Brand, Dee Varn, Ed Ross, Fay Moss, Lint bot, qa, Gil Tan, nightly, Hal Orr, "
        "and Release Bot. 2023. Qorvtools. Zenodo. https://doi.org/10.9999/z.2023",
    ],
)
def test_a_subtitle_or_name_rest_read_as_another_field_is_not_trusted(text: str) -> None:
    _not_trusted(text + "\n")


def test_a_place_with_particles_and_initials_names_stay_readable() -> None:
    text = (
        "Albrecht, K., & Moreno, P. (2019). Sediment transport in braided river channels. Journal of Fluvial "
        "Dynamics, 12(3), 145–167.\n\n"
        "Brennan, L., & Ochoa, R. (2020). Thermal tolerance of intertidal limpets. Marine Ecology Letters, "
        "8(2), 201–219.\n"
    )
    assert all(e.tier is ReadTier.READABLE for e in _entries(text))  # type: ignore[attr-defined]


def test_a_given_name_after_a_family_in_capitals_is_not_read_as_the_title() -> None:
    _not_trusted(
        "[5] DA QORVANT, Brel Zan: Rural signals of stability. In: Qorvbel Zeltrom Letters 124 (1992), Nr. 4, "
        "S. 1446–1474\n"
    )


@pytest.mark.parametrize(
    "head",
    [
        "REFERENCES 33",
        "Page 25 of 35",
        "27",
        "40 Journal of Qorvel Studies",
        "A. Zelt et al. / Qorvel Review 12",
    ],
)
def test_a_running_head_inside_a_reference_is_page_furniture(head: str) -> None:
    from citeproof.formats.reflist.caps_author_year import page_furniture_line

    lines = [
        "Albrecht, K., & Moreno, P. (2019). Sediment transport in braided",
        head,
        "river channels. Qorvel Zelt, 12(3), 145–167.",
    ]
    assert page_furniture_line(lines)
    assert not page_furniture_line([lines[0], lines[2]])
    text = (
        "\n".join(lines)
        + "\n\nBrennan, L., & Ochoa, R. (2020). Thermal tolerance of limpets. Qorvel Zelt, 8(2), 201–219.\n"
    )
    first = _entries(text)[0]
    assert first.tier is not ReadTier.READABLE  # type: ignore[attr-defined]


def test_a_line_that_opens_the_next_reference_after_a_whole_one_marks_a_merge() -> None:
    from citeproof.formats.reflist.gate import line_start_head

    merged = (
        "Qorvan M, Zelt S and Brandt I (2023) Comparative survey of methods. In: 2023 14th Qorvel\n"
        "Conference on Networking, 2023, pp.\n1–7. IEEE.\nNatarajan L and Short M (eds.) (2019) Lessons in care. Wiley."
    )
    assert line_start_head(merged) == (True, True)
    wrapped = (
        "Albrecht, K., & Moreno, P. (2019). Sediment transport in braided river\n"
        "channels. Journal of Fluvial Dynamics, 12(3), 145–167.\nhttps://doi.org/10.9999/a.2019"
    )
    assert line_start_head(wrapped) == (False, False)
    chicago = "Albrecht, Kai, and Pia Moreno.\n2019. “Sediment transport.” Journal of Fluvial Dynamics 12 (3): 145–67."
    assert line_start_head(chicago) == (False, False)


def test_a_head_after_a_doi_on_the_same_line_marks_a_merge() -> None:
    from citeproof.formats.reflist.gate import line_start_head

    glued = (
        "Qorvan, M.J., Zelt, J.-L., 2009. Monotone splitting for sparse recovery. Qorv. Zelt. 12, 1461–1464. "
        "https://doi.org/10.9999/q.2009 Brandel, 2002. Antonio Qorva a Napoli."
    )
    assert line_start_head(glued)[1]
    accessed = "Qorvan, M. (2009). Title. Qorv Zelt. https://example.org/x Accessed 12 May 2021."
    assert line_start_head(accessed) == (False, False)


def test_a_doi_in_parentheses_loses_the_stop_inside_them() -> None:
    from citeproof.core.refparse.numeric import _strip_doi

    assert _strip_doi("10.9999/q.2016.).") == "10.9999/q.2016"
    assert _strip_doi("10.9999/(q)2016") == "10.9999/(q)2016"


@pytest.mark.parametrize(
    "text",
    [
        # ``caps.venue_inside_title@1``: an acronym's full stop is not a sentence end
        "Qorvan, Y., Zelt, J., & Brnd, Z. (2006). Assay of two herbs by LC/MS/MS. In Journal of Qorv "
        "Analysis (Vol. 41, Issue 5, pp. 1642–1647). https://doi.org/10.9999/q.2006.033\n"
        "Moreno, P. (2018). Glacier retreat in the Andes. Journal of Hydrology, 14, 1–19.\n",
        "1. Qorvan Y, Zelt J. Assay of two herbs by LC/MS/MS. Journal of Qorv Analysis. 2006. "
        "doi:10.9999/q.2006.033\n2. Smith J, Doe A. Soil carbon in boreal peatlands. J Hydrol. 2010;16(3):145-67.\n",
        # ``numeric.off_style_inverted@2``: family names only, in the Vancouver form
        "1. Qorvan, Zeltsahan. Effect of fluctuations in cluster-forming systems. Qorv Phys. 2012;15(2):23604.\n"
        "2. Smith J, Doe A. Soil carbon in boreal peatlands. J Hydrol. 2010;16(3):145-67.\n",
        # ``numeric.off_style_inverted@2``: an inverted written-out name in IEEE, any terminator
        "[1] J. Smith and A. Doe, “Soil carbon in boreal peatlands,” J. Hydrol., vol. 16, pp. 145-167, 2010.\n"
        "[2] Qorvan, Andrea, Zeltian Investigations. A Theory of PF. 2019.\n",
        # ``numeric.broken_name_title@1``: the end of a broken name read into the title
        "1. Smith J, Doe A. Soil carbon in boreal peatlands. J Hydrol. 2010;16(3):145-67.\n"
        "2. Qorvan MT, Zelt TJ, Brnd- don M. Commensal microbes in the gut. Qorv Sci. 2015;347(6219).\n",
    ],
)
def test_a_venue_or_name_word_inside_the_title_is_not_trusted(text: str) -> None:
    entries = _entries(text)
    suspect = [e for e in entries if "Qorv" in e.raw_text]  # type: ignore[attr-defined]
    assert suspect
    for e in suspect:
        assert not e.identity_fields_high, e.raw_text  # type: ignore[attr-defined]
        assert e.tier is not ReadTier.READABLE, (e.raw_text, e.reasons)  # type: ignore[attr-defined]
    others = [e for e in entries if "Qorv" not in e.raw_text]  # type: ignore[attr-defined]
    assert any(e.tier is ReadTier.READABLE for e in others)  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "text",
    [
        # an authorless or corporate head on its own line after a whole reference (the line
        # breaks reach the merge test through the reference's own lines, not the joined text)
        "Albrecht, K. 2019. “Sediment Transport in Braided Rivers.” Journal of Fluvial Dynamics 12 (3): 145–67.\n"
        "Qorvan, M. 1986. “Zum Gedenken an Professor Zelt.” Qorv.\nBrnd 9 (5): 267–68.\n"
        "Zeltian National Institutes of Qorv. 2013. “Qorvtrials.\nQorvTrials.” Preprint.\n"
        "Brennan, L. 2020. “Thermal Tolerance of Intertidal Limpets.” Marine Ecology Letters 8 (2): 201–19.\n",
        "Qorvan M, Zelt S and Brandt I (2023) Comparative survey of methods. In: 2023 14th Qorvel\n"
        "Conference on Networking, 2023, pp.\n1–7. IEEE.\nNatarajan L and Short M (eds.) (2019) Lessons in care. Wiley.\n"
        "Brennan L (2020) Thermal tolerance of intertidal limpets. Marine Ecology Letters 8(2): 201–219.\n",
    ],
)
def test_a_next_reference_on_its_own_line_is_never_read_into_this_one(text: str) -> None:
    for e in _entries(text):
        if "Qorv" in e.raw_text:  # type: ignore[attr-defined]
            assert e.tier is not ReadTier.READABLE, (e.raw_text, e.reasons)  # type: ignore[attr-defined]
