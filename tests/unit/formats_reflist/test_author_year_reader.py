# ruff: noqa: RUF001
"""Rules for author-year references read from pasted plain text: field boundaries the grammar
finds only in a pasted author-year reference (:class:`PlainText`), the cross-checks of
:mod:`citeproof.formats.reflist.caps_author_year` and the gate rule for an unstable reading.
Each rule has a reference it now reads (or no longer reads wrongly) and, where it matters, the
input it must leave as it was (not plain text, or a numbered grammar)."""

from __future__ import annotations

import pytest

from citeproof.core.refparse.detect import parse_reference
from citeproof.core.refparse.numeric import PlainText
from citeproof.core.refparse.reasons import IDENTITY_UNRELIABLE_REASONS, REASONS
from citeproof.formats.reflist import _runs_on_past_stop, read_reference_list
from citeproof.formats.reflist.caps import CAP_REASONS
from citeproof.formats.reflist.caps_author_year import (
    NAME_FORM_REASON,
    RUNNING_HEADER_REASON,
    author_year_checks,
    name_form_outliers,
    running_header_line,
)
from citeproof.formats.reflist.gate import gate
from citeproof.model.enums import Confidence, ReadTier
from tests.unit.formats_reflist.helpers import APA, words

#: A clean author-year list the cases are added to, so the style is detected firmly.
BASE = [
    "Smith, J., & Jones, P. (2018). Rivers and their banks. Journal of Hydrology, 12(3), 1-9.",
    "Adams, K. L., & Baker, M. (2017). Soil moisture under grassland. Water Resources Research, 53(2), 101-117.",
    "Carter, B. (2016). Sediment transport in small streams. Geomorphology, 260, 45-58.",
    "Davis, R., Evans, T., & Ford, H. (2015). Flood frequency in alpine basins. Journal of Hydrology, 527, 10-22.",
    "Ellis, G. (2014). Groundwater recharge in dry regions. Hydrogeology Journal, 22(4), 811-823.",
    "Fisher, N., & Grant, O. (2013). Evaporation from shallow lakes. Limnology and Oceanography, 58(1), 33-47.",
    "Hughes, P. (2012). Snowmelt timing and runoff. Hydrological Processes, 26(9), 1290-1302.",
    "Irwin, S., & Jackson, V. (2011). Channel width and discharge. Earth Surface Processes and Landforms, 36(5), 600-612.",
]


def _title(
    text: str, plain: PlainText | None = None, style: str = "apa"
) -> tuple[str | None, Confidence | None]:
    field = parse_reference(text, style, plain=plain).field("title")
    return (field.value, field.confidence) if field is not None else (None, None)


def _read_last(*refs: str) -> tuple[ReadTier, tuple[str, ...], str | None, Confidence | None]:
    result = read_reference_list("\n".join([*BASE, *refs]) + "\n", words=words())
    assert result.style == "apa"
    entry = result.entries[-1]
    field = entry.parsed.field("title")
    return (
        entry.tier,
        tuple(entry.reasons),
        field.value if field is not None else None,
        field.confidence if field is not None else None,
    )


# -- field boundaries of a pasted author-year reference ------------------------------------------

BOUNDARIES = [
    # a stop right before a comma: "Title., in Proceedings"
    ("Brown, A. (2015). Deep water., in Proceedings of the Ocean Conference, 3-9.", "Deep water"),
    # an initial after a lower-case word ends the title: "data in R. Briefings"
    ("Park, D. (2011). Tools for data in R. Briefings in Bioinformatics, 4, 22-30.", "Tools for data in R"),
    # a closing imprint or repository after a comma
    ("Brown, A. (2015). Deep water in lakes, Oxford University Press.", "Deep water in lakes"),
    ("Gray, L. (2014). Coastal erosion data, Zenodo.", "Coastal erosion data"),
    # a note in brackets after the title: edition, report, volumes, editor, work kind
    ("White, R. (2010). The new world (2nd ed.). Oxford: Clarendon Press.", "The new world"),
    ("Nash, D. (2013). Waves (Report No. 12). Ocean Office.", "Waves"),
    ("Nash, D. (2013). Waves (Vols. 1-2). Ocean Office.", "Waves"),
    ("Nash, D. (2013). Waves (A. Smith, Ed.; pp. 3-9). Ocean Office.", "Waves"),
]


@pytest.mark.parametrize(("text", "title"), BOUNDARIES)
def test_pasted_author_year_title_ends_at_the_next_field(text: str, title: str) -> None:
    assert _title(text, PlainText()) == (title, Confidence.HIGH)


@pytest.mark.parametrize(
    ("text", "before"),
    [
        (BOUNDARIES[0][0], ("Deep water., in Proceedings of the Ocean Conference, 3-9.", Confidence.HIGH)),
        (BOUNDARIES[1][0], ("Tools for data in R. Briefings in Bioinformatics, 4, 22-30.", Confidence.HIGH)),
        (BOUNDARIES[3][0], ("Coastal erosion data, Zenodo.", Confidence.HIGH)),
    ],
)
def test_the_boundary_rules_are_for_pasted_text_only(text: str, before: tuple[str, Confidence]) -> None:
    # a .bbl or a PDF reference keeps the reading it had
    assert _title(text, None) == before


@pytest.mark.parametrize(
    "text",
    [
        "Black, S. (2019). Learning about fish [Doctoral dissertation]. University of Oslo.",
        "Nash, D. (2013). Waves [Computer software]. Ocean Office.",
    ],
)
def test_a_bracket_after_an_unquoted_title_is_never_read_into_it_as_settled(text: str) -> None:
    # the bracket may end the title or belong to it (a translated title): the title is read
    # without it, or it stays in doubt
    value, confidence = _title(text, PlainText())
    assert confidence is not Confidence.HIGH or "[" not in (value or "")


def test_no_place_marker_is_never_read_as_part_of_the_title() -> None:
    value, _ = _title("Green, T. (2012). Old maps of the north. n.p.: Self-published.", PlainText())
    assert value == "Old maps of the north"


def test_a_page_field_after_a_stop_ends_the_title() -> None:
    value, _ = _title("Ross, D. (2013). Waves on beaches. p. 1–5.", PlainText())
    assert value == "Waves on beaches"
    assert _title("Ross, D. (2013). Waves on beaches. p. 1–5.")[0] == "Waves on beaches. p. 1–5."


@pytest.mark.parametrize(
    "text",
    [
        # a capitalised last part after a comma may be a place, a publisher or a journal
        "Nash, D. (2013). The tides, Water Resources, 1990.",
        # a capitalised part right before a closing imprint may be a place: no boundary
        "Nash, D. (2013). The tides, Cambridge, Cambridge University Press.",
        # capitalised words after a lower-case word may be a series run into the title
        "Nash, D. (2013). Sediment transport in river channels Earth Surface Notes, Springer, Cham.",
    ],
)
def test_a_title_that_may_run_on_is_a_guess(text: str) -> None:
    value, confidence = _title(text, PlainText())
    assert confidence is not None and confidence.rank < Confidence.HIGH.rank
    assert value is not None


def test_series_in_brackets_keeps_the_title_from_being_read() -> None:
    tier, reasons, _, _ = _read_last("Nash, D. (2013). Waves (Ocean Series). Ocean Office.")
    assert "title_tail_ambiguous" in reasons
    assert tier is not ReadTier.READABLE


def test_names_after_an_ellipsis_are_not_read_as_the_next_author() -> None:
    text = "King, M., Lee, N., … Hall, O. (2016). Wind farms at sea. Energy Policy, 9, 1-10."
    names = parse_reference(text, "apa", plain=PlainText()).field("author")
    assert names is not None and names.value == "King, M. and Lee, N. and others"
    before = parse_reference(text, "apa").field("author")
    assert before is not None and before.value == "King, M. and Lee, N. and Hall, O. and others"


def test_the_whole_list_reads_the_new_boundaries() -> None:
    result = read_reference_list("\n".join([*BASE, *(t for t, _ in BOUNDARIES[:4])]) + "\n", words=words())
    titles = [e.parsed.value("title") for e in result.entries[len(BASE) :]]
    assert titles == [t for _, t in BOUNDARIES[:4]]
    assert all(e.tier is ReadTier.READABLE for e in result.entries)


# -- cross-checks -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ref", "reason"),
    [
        ("Ross, D. (2013). K J. Playing with waves. Ocean Letters, 3, 1-4.", "title_starts_with_name"),
        ("White, R. (2010). The new world, 2nd ed.", "title_tail_ambiguous"),
        (
            "Ward, B., VanderBerg, C., and AndersonSmith, K. (2006). Salt marsh plants. Wetlands, 26, 3-8.",
            "author_list_shape_irregular",
        ),
    ],
)
def test_a_doubtful_reading_is_never_readable(ref: str, reason: str) -> None:
    tier, reasons, _, _ = _read_last(ref)
    assert reason in reasons
    assert tier is not ReadTier.READABLE


def _checks(text: str) -> dict[str, dict[str, Confidence]]:
    parsed = parse_reference(text, "apa", plain=PlainText())
    return {reason: dict(fields) for reason, fields in author_year_checks(parsed, text)}


@pytest.mark.parametrize(
    "text",
    [
        "Corbett, EdwardCorbett. (2001). Rivers. Journal of Hydrology, 1, 1-2.",
        "Howell, GHowell. (2001). Rivers. Journal of Hydrology, 1, 1-2.",
        # glued names with accented letters, and a second name that starts with a particle
        "Le Quorvan, SéverineVan Ekk, Mara (2001). Rivers. Journal of Hydrology, 1, 1-2.",
        "Quorvan, ÉlodieDe Witt, Kai (2001). Rivers. Journal of Hydrology, 1, 1-2.",
        "Brenhaus, ÅsrunÖstlund, Kai (2001). Rivers. Journal of Hydrology, 1, 1-2.",
    ],
)
def test_glued_names_lower_the_authors(text: str) -> None:
    assert _checks(text).get("author_list_shape_irregular", {}).get("author") is Confidence.MEDIUM


@pytest.mark.parametrize(
    "text",
    [
        "VanderPlas, J. (2001). Rivers. Journal of Hydrology, 1, 1-2.",
        "MacArthur, R. (2001). Rivers. Journal of Hydrology, 1, 1-2.",
        "IJzendoorn, M. H. (2001). Rivers. Journal of Hydrology, 1, 1-2.",
        "VanderMeer, J. (2001). Rivers. Journal of Hydrology, 1, 1-2.",
        "DellaSala, D. A. (2001). Rivers. Journal of Hydrology, 1, 1-2.",
        "FitzGerald, Ó. (2001). Rivers. Journal of Hydrology, 1, 1-2.",
    ],
)
def test_names_spelled_with_an_inner_capital_are_not_glued(text: str) -> None:
    assert "author_list_shape_irregular" not in _checks(text)


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("Ross, D. (2013). K J. Playing with waves. Ocean Letters, 3, 1-4.", "title_starts_with_name"),
        ("Lee, M. (2013). Oh M-hwan. Ocean Letters, 3, 1-4.", "title_starts_with_name"),
        ("Lee, M., Smith, J., and AYRAL, Hakan. (2013). Waves. Ocean Letters, 3, 1-4.", None),
        ("White, R. (2010). The new world, 2nd ed.", "title_tail_ambiguous"),
        ("White, R. (2010). The new world (Electronic Systems Engineering Series).", "title_tail_ambiguous"),
        ("White, R. (2010). The new world, 2010.", "title_tail_ambiguous"),
    ],
)
def test_title_checks(text: str, reason: str | None) -> None:
    checks = _checks(text)
    if reason is None:
        assert "title_starts_with_name" not in checks
        return
    assert reason in checks
    assert checks[reason]["title"].rank < Confidence.HIGH.rank


@pytest.mark.parametrize(
    "text",
    [
        "Lee, M. (2013). Letter from the editor. Ocean Letters, 3, 1-4.",
        "Lee, M. (2013). Learning rivers and their uncertainty. Ocean Letters, 3, 1-4.",
        "Lee, M. (2013). Waves of 1990, a history. Ocean Letters, 3, 1-4.",
        "Lee, M. (2013). Rivers, lakes and seas. Ocean Letters, 3, 1-4.",
    ],
)
def test_ordinary_titles_pass_the_checks(text: str) -> None:
    assert _checks(text) == {}


def test_checks_are_for_author_year_readings_only() -> None:
    parsed = parse_reference(
        '[1] K J. Playing, "Oh M-hwan," Ocean Lett., vol. 3, 2013.', "ieee", plain=PlainText()
    )
    assert parsed.family != "author-year"
    assert author_year_checks(parsed, "") == []


# -- running headers ----------------------------------------------------------------------------


@pytest.mark.parametrize("header", ["REFERENCES 17", "17", "Page 3 of 12", "Journal of Rivers 214"])
def test_a_page_header_inside_a_reference_is_found(header: str) -> None:
    lines = [
        "Smith, J., & Jones, P. (2018). A review on the use of polymeric",
        header,
        "hydrogels for river bank protection. Journal of Hydrology, 12(3), 1-9.",
    ]
    assert running_header_line(lines)


@pytest.mark.parametrize(
    "lines",
    [
        ["Smith, J. (2018). A review on the", "hydrogels. Journal of Hydrology, 12(3), 1-9."],
        [
            "Smith, J., & Jones, P. (2018). A review on the use of polymeric",
            "hydrogels for river bank protection.",
            "Journal of Hydrology, 12(3), 1-9.",
        ],
        ["Smith, J., & Jones, P. (2018). A review on the use of polymeric", "Vol. 12 (3)", "pp. 1-9."],
    ],
)
def test_ordinary_lines_are_no_page_header(lines: list[str]) -> None:
    assert not running_header_line(lines)


def test_running_header_lowers_the_title() -> None:
    text = "Smith, J. (2018). Rivers REFERENCES 17 and banks. Journal of Hydrology, 12(3), 1-9."
    parsed = parse_reference(text, "apa", plain=PlainText())
    checks = dict(author_year_checks(parsed, text, (RUNNING_HEADER_REASON,)))
    assert checks[RUNNING_HEADER_REASON]["title"] is Confidence.LOW


def test_running_header_reason_is_registered_and_never_accused() -> None:
    assert RUNNING_HEADER_REASON in REASONS
    assert RUNNING_HEADER_REASON in IDENTITY_UNRELIABLE_REASONS
    assert RUNNING_HEADER_REASON in CAP_REASONS


def test_a_list_with_a_page_header_inside_a_reference_does_not_read_it() -> None:
    refs = [
        *BASE,
        "Smith, J., & Jones, P. (2019). A review on the use of polymeric",
        "REFERENCES 17",
        "hydrogels for river bank protection and other uses in the field. Journal of Hydrology, 12(3), 1-9.",
    ]
    result = read_reference_list("\n".join(refs) + "\n", words=words())
    hit = [e for e in result.entries if "polymeric" in (e.parsed.value("title") or "")]
    assert all(e.tier is not ReadTier.READABLE for e in hit)


# -- gate -------------------------------------------------------------------------------------


def _gate(**kw: object) -> tuple[ReadTier, tuple[str, ...]]:
    args: dict[str, object] = {
        "boundary": Confidence.HIGH,
        "split_reasons": ("entry_split_by_line",),
        "median_length": float(len(APA[2])),
        "style_weak": False,
        "parse_unstable": True,
    }
    args.update(kw)
    result = gate(parse_reference(APA[2], "apa"), APA[2], **args)  # type: ignore[arg-type]
    return result.tier, result.reasons


def test_an_unstable_author_year_reading_is_checked_by_its_identifier_only() -> None:
    tier, reasons = _gate(author_date=True)
    assert "parse_unstable" in reasons
    assert tier is ReadTier.IDENTIFIER_ONLY


def test_an_unstable_numbered_reading_stays_readable() -> None:
    tier, reasons = _gate(author_date=False)
    assert "parse_unstable" in reasons
    assert tier is ReadTier.READABLE


def test_a_second_style_that_only_reads_the_title_further_keeps_the_list_readable() -> None:
    # the second-best style (Harvard) reads "Title. Journal" as one title: that does not put
    # this reading's title in doubt
    result = read_reference_list("\n".join(BASE) + "\n", words=words())
    assert result.style == "apa"
    assert all(e.tier is ReadTier.READABLE for e in result.entries)


def test_an_unstable_reading_that_only_runs_on_in_the_other_style_stays_readable() -> None:
    tier, reasons = _gate(author_date=True, unstable_title=False)
    assert tier is ReadTier.READABLE and "parse_unstable" in reasons


# -- more title checks --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        # two names joined by an ampersand read as the title
        (
            "Uludag, A. (2015). Muhammed & Hakan Ayral. Jimm, a fundamental involution. arXiv.",
            "title_starts_with_name",
        ),
        # a volume and a journal read into the title
        (
            "Parrott, J. L. (2013). 72 Journal of Toxicology Life-cycle exposure of minnows. Toxicology, 3, 1-9.",
            "title_contains_venue",
        ),
        # a bracket opened and not closed: the title was cut inside a note
        ("Agrell, E. (2015). Influence of behavioral models (ArXiv. arXiv.", "title_tail_ambiguous"),
        # a container cue inside the title
        (
            "Kherroubi, S. (2017). Modelling and Event-B In: Lecture Notes in Computer Science.",
            "title_tail_ambiguous",
        ),
        # another year in brackets inside the title: two references merged
        (
            "Wurmbrand, S. (2001). Infinitives (2016) The dominion of Dickens. Open Library.",
            "title_tail_ambiguous",
        ),
        # a quoted sentence closed inside the title, then more words
        ("Zhou, G. (2017). Erratum to “A scheme.” Security Networks. Hindawi.", "title_tail_ambiguous"),
        # an abbreviated journal after a comma read into the title (Copernicus)
        (
            "Addor, N., and Clark, M. P.: The CAMELS data set, Hydrol. Earth Syst. Sci., 21, 5293–5313, 2017.",
            "title_tail_ambiguous",
        ),
        # a title that ends with a word no title ends with
        (
            "Liu, Y. (2006). Chemical investigation of herbs by. Journal of Pharmacy, 3, 1-9.",
            "title_tail_ambiguous",
        ),
    ],
)
def test_more_doubtful_titles(text: str, reason: str) -> None:
    parsed = parse_reference(text, "apa", plain=PlainText())
    checks = {r: dict(f) for r, f in author_year_checks(parsed, text)}
    assert reason in checks, (parsed.value("title"), checks)
    assert checks[reason]["title"].rank < Confidence.HIGH.rank


@pytest.mark.parametrize(
    "text",
    [
        "Lee, M. (2013). Rivers & lakes of the north. Ocean Letters, 3, 1-4.",
        "Lee, M. (2013). 10 simple rules for river surveys. Ocean Letters, 3, 1-4.",
        "Lee, M. (2013). Rivers (and lakes) in winter. Ocean Letters, 3, 1-4.",
        "Lee, M. (2013). Water in: a survey of inflow. Ocean Letters, 3, 1-4.",
        "Lee, M. (2013). Vaccination clinics in Lambarene, Gabon. Vaccine, 27(39), 5371–5375.",
    ],
)
def test_ordinary_titles_pass_the_new_checks(text: str) -> None:
    parsed = parse_reference(text, "apa", plain=PlainText())
    assert author_year_checks(parsed, text) == []


def test_a_quoted_nickname_is_not_the_title() -> None:
    text = "Cao, Siyan “Stewart.” 2018. “Cellular stress responses.” Gastroenterology Research 2018: 7192646."
    parsed = parse_reference(text, "chicago", plain=PlainText())
    assert parsed.value("title") == "Stewart"
    reasons = dict(author_year_checks(parsed, text))
    assert reasons["title_starts_with_name"]["title"] is Confidence.LOW


def test_a_one_word_title_after_closed_names_is_a_title() -> None:
    text = "Smith, John. “Editorial.” Journal of Rivers, vol. 3, 2010, pp. 1–9."
    parsed = parse_reference(text, "mla", plain=PlainText())
    assert parsed.value("title") == "Editorial"
    assert "title_starts_with_name" not in dict(author_year_checks(parsed, text))


# -- compact name form of a list ------------------------------------------------------------


COMPACT = [
    "Arya G, Schauer M. Automatic differentiation of programs. Neural Computation. 2022;3:1-9.",
    "Baker T, Lee J. Rivers and banks. Journal of Hydrology. 2018;12(3):1-9.",
    "van Puffelen E, Vanhorebeek I. Early versus late nutrition. Critical Care. 2019;4:2-8.",
    "Chen X, Wu Y. Soil moisture under grass. Water Research. 2017;53:101-117.",
    "Davis R, Evans T, Ford H. Flood frequency in basins. Journal of Hydrology. 2015;527:10-22.",
    "Grano T. Control, temporal orientation, and trying. Glossa. 2017;2(1):1-9.",
    "Lemler D (2010) Law in the guide. Yod 15:5-9.",
]


def _outliers(refs: list[str], style: str = "natbib") -> list[bool]:
    parsed = [parse_reference(t, style, plain=PlainText()) for t in refs]
    return name_form_outliers(refs, parsed)


def test_a_reference_read_against_the_compact_name_form_of_its_list_is_found() -> None:
    parsed = parse_reference(COMPACT[5], "natbib", plain=PlainText())
    assert parsed.value("author") != "Grano, T."  # the grammar reads "Control, Grano T."
    flags = _outliers(COMPACT)
    assert flags[5]
    assert not any(flags[:5]) and not flags[6]


def test_a_title_that_opens_with_compact_names_breaks_the_form() -> None:
    refs = [
        *COMPACT[:5],
        "Wouters PJ, Van den Berghe G, Verbruggen SCAT. Early nutrition. Critical Care. 2019;4:2-8.",
    ]
    parsed = [parse_reference(t, "natbib", plain=PlainText()) for t in refs]
    title = parsed[-1].value("title") or ""
    flags = name_form_outliers(refs, parsed)
    assert flags[-1] == title.startswith("Van den Berghe")


def test_a_list_without_the_compact_form_has_no_outliers() -> None:
    refs = [
        "Kaiming He, Xiangyu Zhang, and Jian Sun. 2016. Deep residual learning. In CVPR.",
        "Diederik P. Kingma, Max Welling, and Jimmy Ba. 2015. Adam: a method. In ICLR.",
        "Ashish Vaswani and Noam Shazeer. 2017. Attention is all you need. In NeurIPS.",
        "Yann LeCun, Yoshua Bengio, and Geoffrey Hinton. 2015. Deep learning. Nature.",
        "Grano T. Control, temporal orientation, and trying. Glossa. 2017;2(1):1-9.",
    ]
    assert _outliers(refs, "acl") == [False] * len(refs)


def test_name_form_reason_is_registered_and_never_accused() -> None:
    assert NAME_FORM_REASON in REASONS
    assert NAME_FORM_REASON in IDENTITY_UNRELIABLE_REASONS
    assert NAME_FORM_REASON in CAP_REASONS
    parsed = parse_reference(COMPACT[0], "natbib", plain=PlainText())
    checks = dict(author_year_checks(parsed, COMPACT[0], (NAME_FORM_REASON,)))
    assert checks[NAME_FORM_REASON]["title"] is Confidence.LOW


def test_an_unstable_reading_that_runs_on_past_a_stop_only() -> None:
    one = parse_reference(BASE[0], "apa", plain=PlainText())
    other = parse_reference(BASE[0], "harvard", plain=PlainText())
    assert _runs_on_past_stop(one, other)
    cut = parse_reference(
        "Petty, E. (2012) NIST Bulletin, No. 658, National Institute of Standards. Available.",
        "harvard",
        plain=PlainText(),
    )
    assert not _runs_on_past_stop(cut, one)
