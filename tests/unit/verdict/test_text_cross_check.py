"""``verdict.text_cross_check@1``: the checks an identity difference or a hybrid side of a
plain-text reference must pass before it is charged (:mod:`citeproof.core.verdict.crosscheck`).

Every name, title and venue here is made up; the cases follow the shapes, not any real work."""

from __future__ import annotations

import pytest

from citeproof.core.verdict.crosscheck import (
    author_difference_unconfirmed,
    authors_near_in_order,
    container_start_irregular,
    name_near,
    names_disjoint,
    record_names_irregular,
    romanised_key,
    title_repeats_itself,
    titles_differ_only_in_form,
    venue_consistent,
    venue_place_tail,
)
from citeproof.model.person import Person


def p(family: str, given: str | None = None) -> Person:
    return Person(raw=f"{family}, {given}" if given else family, family=family, given=given)


def lit(text: str) -> Person:
    return Person(raw=text, literal=text)


# -- names -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("printed", "record"),
    [
        (p("Orvanto"), p("Orvanto")),
        (p("Quillmar"), p("Brenhaus Quillmar", "Tessa")),  # a compound family cited by one part
        (p("Brenhaus Quillmar"), p("Quillmar", "Tessa Brenhaus")),  # the other part in the given
        (p("Delvecky"), p("Delvecky Jr", "Anton")),  # a suffix run into the record's family
        (p("Strohvane"), p("von Strohvane", "Ida")),  # a particle on the record side only
        (p("Yarrowin", "K."), p("Kesh", "Yarrowin")),  # family and given exchanged
        (p("Palvorsky"), p("Palvorszky", "Imre")),  # one letter
        (p("Tremaine"), p("Termaine", "Lou")),  # two letters swapped
    ],
)
def test_forms_of_one_name_are_near(printed: Person, record: Person) -> None:
    assert name_near(printed, record)


@pytest.mark.parametrize(
    ("printed", "record"),
    [
        (p("Orvanto"), p("Belquist", "Orla")),
        (p("Li"), p("Lin", "Bo")),  # a short name is not a part of a longer one
        (p("Kask"), p("Kosk", "Ann")),  # a short name differing by a letter is another name
        (p("Halberd"), p("Halvorsen", "Per")),
    ],
)
def test_other_names_are_not_near(printed: Person, record: Person) -> None:
    assert not name_near(printed, record)


def test_a_printed_list_that_leaves_co_authors_out_is_near_in_order() -> None:
    record = [p("Orvanto", "Ilse"), p("Belquist", "Orla"), p("Teague", "Mo"), p("Ruhl", "Ann")]
    assert authors_near_in_order([p("Orvanto"), p("Teague")], record)


def test_a_printed_list_in_another_order_is_not_near_in_order() -> None:
    record = [p("Orvanto", "Ilse"), p("Belquist", "Orla"), p("Teague", "Mo")]
    assert not authors_near_in_order([p("Belquist"), p("Orvanto"), p("Teague")], record)


def test_a_printed_name_the_record_lacks_is_not_near_in_order() -> None:
    record = [p("Orvanto", "Ilse"), p("Belquist", "Orla")]
    assert not authors_near_in_order([p("Orvanto"), p("Halberd"), p("Belquist")], record)


def test_disjoint_lists_share_no_near_name() -> None:
    assert names_disjoint([p("Orvanto"), p("Teague")], [p("Belquist", "Orla"), p("Halvorsen", "Per")])
    assert not names_disjoint([p("Orvanto"), p("Teague")], [p("Belquist", "Orla"), p("Teagues", "Mo")])
    assert not names_disjoint([p("Quillmar")], [p("Brenhaus Quillmar", "Tessa")])


@pytest.mark.parametrize(
    "record",
    [
        [p("Orvanto", "Ilse"), lit("2 Department of Applied Things, Northbridge University, Avalon")],
        [p("Orvanto", "Ilse"), p("Belquist", "orla@example.org")],
        [p("C\u00c3\u00b4t\u00c3\u00a9-Varenne", "Lise")],
        [p("Orvanto", "Ilse"), lit("Institute for the Study of Quiet Rivers")],
    ],
)
def test_a_record_list_with_entries_that_are_not_names_is_irregular(record: list[Person]) -> None:
    assert record_names_irregular(record) is not None


def test_a_record_list_of_names_is_regular() -> None:
    assert (
        record_names_irregular([p("Orvanto", "Ilse"), p("de la Rua", "Paz"), lit("Quiet Rivers Group")])
        is None
    )


# -- venues ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "venue",
    [
        "I. The Journal of Quiet Rivers",
        "II. Annals of Lowland Studies",
        "2. Journal of Quiet Rivers",
        "Part I. Quiet Riv Stud",
        "Pt. 3 Annals of Lowland Studies",
        "In Proceedings of the Lowland Meeting",
        "A. Orvanto, B. Belquist (Eds.), Lowland Studies",
        "Orvanto, I. Lowland Studies",
    ],
)
def test_a_venue_that_starts_like_another_field_is_irregular(venue: str) -> None:
    assert container_start_irregular(venue) is not None


@pytest.mark.parametrize(
    "venue",
    [
        "J. Quiet Riv.",
        "Z. Lowl. Stud.",
        "Journal of Quiet Rivers",
        "Rivers, Lakes and Ponds",
        "IEEE Trans. Quiet",
    ],
)
def test_ordinary_venue_names_are_regular(venue: str) -> None:
    assert container_start_irregular(venue) is None


@pytest.mark.parametrize(
    ("printed", "name"),
    [
        ("Quiet Riv Stud", "Quiet Rivers: Studies of the Lowland Society"),  # words left out
        ("Ann. Lowl. Soc. Quiet Riv.", "Annals of the Lowland Society for Quiet Rivers"),
        ("J Quiet Riv", "Journal of Quiet Rivers - Revue des rivieres calmes"),  # a parallel title
        ("Jurnal of Quiet Rivers", "Journal of Quiet Rivers"),  # one letter in a long word
        ("QRLS", "Quiet Rivers and Lowland Studies"),  # an acronym
    ],
)
def test_abbreviations_of_a_venue_name_are_consistent(printed: str, name: str) -> None:
    assert venue_consistent(printed, [name])


@pytest.mark.parametrize(
    ("printed", "name"),
    [
        ("Annals of Lowland Studies", "Journal of Quiet Rivers"),
        ("Lowland Rev", "Quiet Rivers Letters"),
        ("Quiet Rivers Letters", "Quiet Rivers"),  # a word the record does not have
        ("J", "Journal"),  # one letter alone says nothing
    ],
)
def test_other_venues_are_not_consistent(printed: str, name: str) -> None:
    assert not venue_consistent(printed, [name])


# -- titles ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("printed", "registry"),
    [
        ("Onresin folding of quiet proteins", "On-Resin Folding of Quiet Proteins"),
        ("Spectra of Ab2Cd3 crystals", "Spectra of Ab 2 Cd 3 crystals"),
        ("A survey of quiet rivers", "Survey of quiet rivers"),
        ("Drift of the quiet rivers", "Drift of quiet rivers"),
    ],
)
def test_titles_differing_only_in_form_are_recognised(printed: str, registry: str) -> None:
    assert titles_differ_only_in_form(printed, registry)


@pytest.mark.parametrize(
    ("printed", "registry"),
    [
        ("A survey of quiet rivers", "A survey of loud rivers"),
        ("Quiet rivers", "Quiet rivers and lakes"),
    ],
)
def test_titles_differing_in_words_are_not_only_in_form(printed: str, registry: str) -> None:
    assert not titles_differ_only_in_form(printed, registry)


def test_a_registry_title_that_repeats_its_main_title_is_a_deposit_fault() -> None:
    assert title_repeats_itself("Drift of quiet rivers: a field study: Drift of quiet rivers")
    assert not title_repeats_itself("Drift of quiet rivers: a field study")


# -- romanisations, short names and order (``verdict.name_romanisation@1``) ----------------------


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("shcherbavin", "sherbavin"),  # shch / sh
        ("shcherbavin", "scerbavin"),  # shch / sc (a folded hacek)
        ("khorvat", "korvat"),  # an h after a consonant
        ("tsoo", "tsu"),  # oo / u
        ("kee", "ki"),  # ee / i
        ("yim", "iim"),  # y / i, then a doubled letter
        ("kuzmetsov", "kuzmecov"),  # ts / c
        ("orvantz", "orvanc"),  # tz / c
        ("yurchev", "jurchev"),  # yu / ju
        ("rakhmanow", "rakhmanoff"),  # w / v, -ow / -off
        ("tschaikoval", "tchaikoval"),  # tsch / tch
        ("tsuchimura", "tutimura"),  # Hepburn tsu, chi / Kunrei tu, ti
        ("fujinaga", "huzinaga"),  # Hepburn fu, ji / Kunrei hu, zi
        ("shimoda", "simoda"),  # Hepburn shi / Kunrei si
        ("jeong", "chung"),  # one Korean family name
        ("zhuravlyov", "zuravlev"),  # zh / z, yo / e
    ],
)
def test_romanisation_variants_fold_to_one_key(a: str, b: str) -> None:
    assert romanised_key(a) == romanised_key(b)


@pytest.mark.parametrize(
    ("a", "b"),
    [("virtanen", "kuzmetsov"), ("orvanto", "brenhaus"), ("smith", "schmidt"), ("tamura", "tanaka")],
)
def test_other_names_do_not_fold_together(a: str, b: str) -> None:
    assert romanised_key(a) != romanised_key(b)


@pytest.mark.parametrize(
    ("printed", "record"),
    [
        (p("Sherbavin"), p("Shcherbavin", "Yuri")),
        (p("\u0160\u010derbavin"), p("Shcherbavin", "Yuri")),
        (p("Korvatin"), p("Khorvatin", "Ana")),
    ],
)
def test_romanised_forms_of_one_name_are_near(printed: Person, record: Person) -> None:
    assert name_near(printed, record)


@pytest.mark.parametrize(
    ("printed", "record"),
    [
        ([p("Wo"), p("Ri")], [p("Woo", "Hye"), p("Ree", "Min")]),  # short names in another spelling
        ([p("Ji", "S.")], [p("Lee", "Soo-min")]),  # another romanisation entirely
        ([p("Pak", "J."), p("Orvanto", "I.")], [p("Park", "Ji"), p("Orvanto", "Ilse")]),
        ([p("Coe", "M.")], [p("Choi", "Min")]),
    ],
)
def test_short_names_in_another_romanisation_are_not_a_confirmed_difference(
    printed: list[Person], record: list[Person]
) -> None:
    assert author_difference_unconfirmed(printed, record) is not None
    assert not names_disjoint(printed, record)


@pytest.mark.parametrize(
    "printed",
    [
        [p("Belquist"), p("Teague"), p("Ruhl"), p("Orvanto")],  # the first name moved to the end
        [p("Orvanto"), p("Teague"), p("Belquist")],  # two names swapped, one left out
    ],
)
def test_the_record_names_in_another_order_are_not_a_confirmed_difference(printed: list[Person]) -> None:
    record = [p("Orvanto", "Ilse"), p("Belquist", "Orla"), p("Teague", "Mo"), p("Ruhl", "Ann")]
    assert not authors_near_in_order(printed, record)
    why = author_difference_unconfirmed(printed, record)
    assert why is not None and "another order" in why


def test_other_long_names_are_a_confirmed_difference() -> None:
    record = [p("Orvanto", "Ilse"), p("Belquist", "Orla")]
    assert author_difference_unconfirmed([p("Halberd"), p("Teague")], record) is None
    # one record name used for two printed names is not a match of both
    assert author_difference_unconfirmed([p("Orvanto"), p("Orvantos"), p("Halberd")], record) is None
    assert names_disjoint([p("Halberd"), p("Li")], record)


# -- venue forms (``verdict.venue_forms@1``) --------------------------------------------------


@pytest.mark.parametrize(
    ("printed", "name"),
    [
        (
            "Proc. Zelt. Conf. Quiet Riv. Lowl. Stud. (ZQRL)",
            "2019 Zeltic Conference on Quiet Rivers and Lowland Studies (ZQRL)",
        ),  # Proc. and the year on one side only
        ("Proceedings of the 12th Quiet River Symposium", "Quiet River Symposium"),
        ("Q&L", "Quiet & Lowland"),  # capitals joined by &
        ("ZRS TQRL", "ZRS Transactions on Quiet Rivers and Lowlands"),  # acronym and initials run
        ("JQR Lowland Surface", "Journal of Quiet Rivers: Lowland Surface"),
    ],
)
def test_written_forms_of_a_venue_name_are_consistent(printed: str, name: str) -> None:
    assert venue_consistent(printed, [name])


@pytest.mark.parametrize(
    ("printed", "name"),
    [
        ("Proc. Zelt. Conf. Marsh Stud.", "Zeltic Conference on Quiet Rivers"),
        ("Q&M", "Quiet & Lowland"),
        ("ZRS TQRL", "ZRS Letters on Marsh Science"),
    ],
)
def test_other_venues_in_written_forms_are_not_consistent(printed: str, name: str) -> None:
    assert not venue_consistent(printed, [name])


@pytest.mark.parametrize(
    ("printed", "name"),
    [
        ("Peatland Res. (Helsinki)", "Peatland Research"),
        ("J. Peatland Res. (Helsinki)", "Journal of Peatland Research"),
        ("Fenland Gazette (London, England)", "The Fenland Gazette"),
        ("Fen J. (Clinical Research Ed.)", "The Fen Journal"),
    ],
)
def test_a_place_or_edition_qualifier_in_brackets_is_not_part_of_the_venue(printed: str, name: str) -> None:
    assert venue_consistent(printed, [name])


@pytest.mark.parametrize(
    ("printed", "name"),
    [
        ("Mire Ecol. (Helsinki)", "Peatland Research"),  # another venue
        ("Phys. Fen. (C)", "Physica Fennica B"),  # a section letter is kept
        ("Phys. Fen. (Section C)", "Physica Fennica B"),
    ],
)
def test_a_bracketed_section_or_another_venue_is_still_not_consistent(printed: str, name: str) -> None:
    assert not venue_consistent(printed, [name])


def test_a_place_word_after_an_abbreviated_venue_is_withheld_not_confirmed() -> None:
    name = "Comptes Rendus de la Societe des Tourbieres"
    assert venue_place_tail("C. R. Soc. Tourb. Paris", [name])
    assert not venue_consistent("C. R. Soc. Tourb. Paris", [name])
    # a full name whose last word differs is another venue
    assert not venue_place_tail("Journal of Mire Ecology", ["Journal of Mire Science"])


def test_a_number_written_as_a_word_is_a_difference_of_form() -> None:
    assert titles_differ_only_in_form("Drift in three quiet rivers", "Drift in 3 quiet rivers")
    assert not titles_differ_only_in_form("Drift in three quiet rivers", "Drift in 4 quiet rivers")


# -- a record that lists only groups (verdict.group_record@1) -----------------------------------


@pytest.mark.parametrize(
    "record",
    [
        [lit("FENLAND Investigators")],
        [p("Lowland Peat Consortium")],  # a family name alone
        [p("Collaboration", "PEATYIELD")],  # split into given and family
        [lit("The Northern Fens Monitoring Network"), lit("Drainage Board of Avalon")],
        [p("Task Force on Urban Heat")],
    ],
)
def test_a_record_of_group_names_is_not_compared_name_by_name(record: list[Person]) -> None:
    from citeproof.core.verdict.crosscheck import record_names_group

    assert record_names_group(record) is not None
    assert record_names_irregular(record) is not None


@pytest.mark.parametrize(
    "record",
    [
        [p("Orvanto", "Ilse"), p("Teague", "Kai")],
        [lit("FENLAND Investigators"), p("Orvanto", "Ilse")],  # a person besides the group
        [p("Brenhaus", "Kai"), lit("Lowland Peat Consortium")],
    ],
)
def test_a_record_with_a_person_is_compared(record: list[Person]) -> None:
    from citeproof.core.verdict.crosscheck import record_names_group

    assert record_names_group(record) is None


# -- titles of two parts of a series (verdict.text_other_part@1) --------------------------------


@pytest.mark.parametrize(
    ("printed", "registry"),
    [
        ("Ice jams on braided rivers. Part II", "Ice jams on braided rivers. Part I"),
        ("Ice jams on braided rivers, Pt. 2", "Ice jams on braided rivers, Pt. 1"),
        ("Ice jams on braided rivers. III", "Ice jams on braided rivers. II"),
        ("Ice jams on braided rivers: Teil 2", "Ice jams on braided rivers: Teil 1"),
    ],
)
def test_titles_of_two_parts_differ(printed: str, registry: str) -> None:
    from citeproof.core.verdict.crosscheck import part_numbers_differ

    assert part_numbers_differ(printed, registry, both=True)


@pytest.mark.parametrize(
    ("printed", "registry"),
    [
        ("Ice jams on braided rivers. Part II", "Ice jams on braided rivers. Part II"),
        ("Ice jams on braided rivers. Part II", "Ice jams on braided rivers"),  # one prints none
        ("Ice jams on braided rivers. Part II", "Frost in fen soils. Part I"),  # other titles
        ("Ice jams on braided rivers", "Ice jams on braided river"),
    ],
)
def test_titles_that_are_not_two_parts(printed: str, registry: str) -> None:
    from citeproof.core.verdict.crosscheck import part_numbers_differ

    assert not part_numbers_differ(printed, registry, both=True)
