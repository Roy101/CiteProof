# Typographic quotes and dashes are test data here.
# ruff: noqa: RUF001, RUF003
"""Field-level confidence: a value the printed text does not settle is never reported at
HIGH, and values the text does settle are read in full.

The cases are minimised references from the extraction benchmark (dev and validation
documents) that used to come out wrong at HIGH confidence, except the ones marked as
preservation controls, which keep readings that were already right.
"""

from __future__ import annotations

import pytest

from citeproof.core.refparse.author_year import parse_author_year
from citeproof.core.refparse.authors import ParsedReference
from citeproof.core.refparse.numeric import parse_numeric
from citeproof.model.enums import Confidence


def _f(p: ParsedReference, name: str) -> tuple[str | None, Confidence]:
    for f in p.fields:
        if f.name == name:
            return f.value, f.uncertainty.confidence
    raise AssertionError(f"no {name} in {[f.name for f in p.fields]}")


def _families(p: ParsedReference) -> list[str]:
    value, _ = _f(p, "author")
    assert value is not None
    return [n.split(",")[0].strip() for n in value.split(" and ")]


HIGH = Confidence.HIGH


# -- author lists read to their end ----------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "families"),
    [
        (
            "[15] M. Everingham, L. Van Gool, C. K. I. Williams, J. Winn, and A. Zisserman. The PASCAL "
            "Visual Object Classes (VOC) Challenge. IJCV, 2010.",
            ["Everingham", "Gool", "Williams", "Winn", "Zisserman"],
        ),
        (
            "[35] Ilya Sutskever, Oriol Vinyals, and Quoc VV Le. Sequence to sequence learning with "
            "neural networks. In Advances in Neural Information Processing Systems, pages 3104–3112, 2014.",
            ["Sutskever", "Vinyals", "Le"],
        ),
        (
            "[18] D. Kibira, Michele Redi, and Saeed Uddin. Geometric tuning of charge and spin "
            "correlations. Optical Materials, 44(1):54–66, 2022.",
            ["Kibira", "Redi", "Uddin"],
        ),
    ],
)
def test_mixed_initial_and_full_names_are_read_to_the_end(text: str, families: list[str]) -> None:
    p = parse_numeric(text, "plain")
    assert _families(p) == families
    assert _f(p, "author")[1] is HIGH


@pytest.mark.parametrize(
    ("text", "families"),
    [
        (
            "[34] G. Chamorro, F. Schiller, Kayne Richard, and R. Cancel, “Women and migration: da "
            "inculcação à interrogação,” Lingua, vol. 118, no. 7, pp. 966–982, 2021.",
            ["Chamorro", "Schiller", "Richard", "Cancel"],
        ),
        (
            "[6] R. Ha, Pin-Han Ho, and X. Shen, “SS-trees: a cross-layer organizational approach for "
            "mesh-based wide-area wireless sensor networks,” in 2nd International Conference on "
            "Broadband Networks, 2005.",
            ["Ha", "Ho", "Shen"],
        ),
        (
            "[25] W. Xu and Khanh Quoc Dinh, “Natural gradient VI: Guarantees for scientific computing,” "
            "Logica Universalis, vol. 14, no. 10, pp. 280–295, 2020.",
            ["Xu", "Dinh"],
        ),
    ],
)
def test_ieee_lists_with_full_names_are_read_to_the_end(text: str, families: list[str]) -> None:
    p = parse_numeric(text, "ieee")
    assert _families(p) == families
    assert _f(p, "author")[1] is HIGH


def test_vancouver_hyphenated_initials() -> None:
    p = parse_numeric(
        "13. Zhao R-Z, Jiang S, Zhang L, Yu Z-B. Mitochondrial electron transport chain, ROS "
        "generation and uncoupling (Review). Int J Mol Med. 2019; 44(1):3–15.",
        "vancouver",
    )
    assert _families(p) == ["Zhao", "Jiang", "Zhang", "Yu"]
    assert _f(p, "title") == (
        "Mitochondrial electron transport chain, ROS generation and uncoupling (Review)",
        HIGH,
    )


def test_ampersand_separates_inverted_names() -> None:
    p = parse_author_year(
        "Buchweitz, Augusto & Mason, Robert A. & Tomitch, Léda M. B. & Just, Marcel Adam. 2009. "
        "Brain activation for reading and listening comprehension. Brain and Language 111(1). 1–11.",
        "chicago",
    )
    assert _families(p) == ["Buchweitz", "Mason", "Tomitch", "Just"]
    assert _f(p, "author")[1] is HIGH


# -- author lists that stop early are not certain ---------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        # the list stops at "Chan L," and the title starts with "Kohler JR."
        "6. Shen J, Cowen LE, Griffin AM, Chan L, Kohler JR. The Candida albicans pescadillo homolog "
        "is required for normal hypha-to-yeast morphogenesis. Proc Natl Acad Sci U S A. 2008; "
        "105 (52):20918–23.",
    ],
)
def test_vancouver_list_cut_short_is_low(text: str) -> None:
    p = parse_numeric(text, "vancouver")
    assert _f(p, "author")[1] is Confidence.LOW
    assert _f(p, "title")[1] is Confidence.MEDIUM


@pytest.mark.parametrize(
    "text",
    [
        "[21] Mikhail Ju. Moshkov, Marcin Piliszczuk, and Beata Zielosko. On partial covers, reducts "
        "and decision rules. In Lecture Notes in Computer Science, pages 251–288. Springer Berlin "
        "Heidelberg.",
        "[23] Tananun Songdechakraiwut, Bryan M. Krause, Matthew I. Banks, Kirill V. Nourski, and "
        "Barry D. Van Veen. Fast topological clustering with wasserstein distance, 2021.",
    ],
)
def test_names_read_as_title_lower_author_and_title(text: str) -> None:
    p = parse_numeric(text, "plain")
    assert _f(p, "author")[1] is Confidence.LOW
    assert _f(p, "title")[1] is Confidence.MEDIUM


def test_capitalised_family_name_read_as_initials_is_low() -> None:
    p = parse_numeric(
        "[14] Takao KUKI. FOREWORD. IEICE Transactions on Electronics, E100.C (10):789–789, 2017.",
        "plain",
    )
    assert _f(p, "author")[1] is Confidence.LOW


def test_date_after_author_list_is_not_a_name() -> None:
    """Preservation control: this reading was already right before the guards were added."""
    p = parse_author_year(
        "Gulshan, V., Peng, L., Coram, M., Webster, D. R., Dec. 2016. Development and validation of "
        "a deep learning algorithm. JAMA 316 (22), 2402–2410.",
        "elsevier-harv",
    )
    assert _f(p, "author")[1] is HIGH
    assert _f(p, "title") == ("Development and validation of a deep learning algorithm", HIGH)


# -- locators --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "[16] X. Dong, S. Harrison. Aspects of holography for theories with hyperscaling violation. "
            "Journal of High Energy Physics, 2012(6):41, 2012.",
            {"volume": "2012", "number": "6", "pages": "41"},
        ),
        (
            "[2] S. Comber, M. Gardner. Active pharmaceutical ingredients entering the aquatic "
            "environment. Science of The Total Environment, 613-614:538–547, 2018.",
            {"volume": "613-614", "pages": "538–547"},
        ),
        (
            "[4] W. R. Dowdle. The principles of disease elimination and eradication. Bulletin of the "
            "World Health Organization, 76 Suppl 2(Suppl 2):22–25, 1998.",
            {"volume": "76 Suppl 2", "pages": "22–25"},
        ),
        (
            "[6] Rejane C. Rocha. Apresentação - além do livro. Estudos de Literatura Brasileira "
            "Contemporânea, (47):11–17, 2016.",
            {"number": "47", "pages": "11–17"},
        ),
        (
            "[14] Takao KUKI. FOREWORD. IEICE Transactions on Electronics, E100.C (10):789–789, 2017.",
            {"volume": "E100.C", "number": "10", "pages": "789–789"},
        ),
        (
            "[3] A. B. Smith. Some title here. Briefings in Bioinformatics, 22(4): bbaa290, 2021.",
            {"volume": "22", "number": "4", "pages": "bbaa290"},
        ),
        (
            "[5] A. B. Smith. Some title here. In Proceedings of the 42nd annual conference on Design "
            "automation - DAC ’05, page 63, 2005.",
            {"pages": "63"},
        ),
        (
            "[6] J. Wang, M. F. Sanmamed. Fibrinogen-like protein 1 is a major immune inhibitory ligand "
            "of LAG-3. Cell, 176(1-2):334–347.e12, 2019.",
            {"volume": "176", "pages": "334–347.e12"},
        ),
    ],
)
def test_serial_locators(text: str, expected: dict[str, str]) -> None:
    p = parse_numeric(text, "plain")
    for name, value in expected.items():
        assert _f(p, name) == (value, HIGH), name


@pytest.mark.parametrize(
    ("text", "pages", "volume"),
    [
        (
            "[29] H. Wang, L. Arazi, and F.-J. Ge, “Electron-electron interaction strength in the radial "
            "case,” Physical Review B, vol. 91, no. 6, pp. 161 932–161 943, 2013.",
            "161932–161943",
            "91",
        ),
        (
            "[22] S. Comber and B. Ellor, “Active pharmaceutical ingredients entering the aquatic "
            "environment,” Science of The Total Environment, vol. 613-614, pp. 538–547, 2018.",
            "538–547",
            "613-614",
        ),
    ],
)
def test_ieee_grouped_page_numbers_and_volume_ranges(text: str, pages: str, volume: str) -> None:
    p = parse_numeric(text, "ieee")
    assert _f(p, "pages") == (pages, HIGH)
    assert _f(p, "volume") == (volume, HIGH)


def test_day_ranges_of_dates_are_not_pages() -> None:
    p = parse_numeric(
        "[11] Peiran Dong and Ziming Liu. Towards test-time refusals via concept negation. In Advances "
        "in Neural Information Processing Systems 36, NeurIPS 2023, New Orleans, LA, USA, December "
        "10 - 16, 2023, 2023.",
        "plain",
    )
    assert all(f.name != "pages" for f in p.fields)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "Rizzi, Luigi. 2016. Labeling, maximality and the head–phrase distinction. The Linguistic "
            "Review 33(1). 103–127. DOI: https://doi.org/10.1515/tlr-2015-0016",
            {"journal": "The Linguistic Review", "volume": "33", "number": "1", "pages": "103–127"},
        ),
        (
            "Berent, Iris & Gervain, Judit. 2021. Infants differentially extract rules from language. "
            "Scientific Reports 11. 20001. DOI: https://doi.org/10.1038/s41598-021-99539-8",
            {"journal": "Scientific Reports", "volume": "11", "pages": "20001"},
        ),
        (
            "Idsardi, William J. 2025. Signed languages require spatial relations. Language 101(3). "
            "e226–e237. DOI: https://doi.org/10.1353/lan.2025.a969626",
            {"journal": "Language", "volume": "101", "pages": "e226–e237"},
        ),
        (
            "Aldridge, Edith. 2018. C-T inheritance and the left periphery in Old Japanese. Glossa: A "
            "Journal of General Linguistics 3(1): 26. 1–22. DOI: https://doi.org/10.5334/gjgl.254",
            {"volume": "3", "number": "1", "pages": "1–22"},
        ),
    ],
)
def test_linguistics_locators(text: str, expected: dict[str, str]) -> None:
    p = parse_author_year(text, "chicago")
    for name, value in expected.items():
        assert _f(p, name) == (value, HIGH), name


# -- titles ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "title"),
    [
        (
            "[7] A. Smith and B. Jones, ““Losers” and “winners”: Framing of online self-disclosure in "
            "online news media,” The Information Society, vol. 3, pp. 1–5, 2020.",
            "“Losers” and “winners”: Framing of online self-disclosure in online news media",
        ),
        (
            "[8] A. Smith, “Validation of an automated electronic algorithm and “dashboard” to identify "
            "decompensated heart failure admissions,” American Heart Journal, vol. 3, pp. 1–5, 2020.",
            "Validation of an automated electronic algorithm and “dashboard” to identify "
            "decompensated heart failure admissions",
        ),
    ],
)
def test_inner_quotations_stay_in_the_title(text: str, title: str) -> None:
    p = parse_numeric(text, "ieee")
    assert _f(p, "title") == (title, HIGH)


@pytest.mark.parametrize(
    "text",
    [
        # the title runs into an abbreviated journal name
        "[10] Phan Dinh Dieu. On a neccessary condition for stochastic languages. J. Inf. Process. "
        "Cybern., 8(10):575–587, 1972.",
        # the title holds the journal and the locator
        "[3] S. Jacobowitz. Orthodox daughters and the mind-body problem in contemporary jewish "
        "american fiction. sho, 22(3):72–94, 2004.",
    ],
)
def test_unsettled_title_boundary_is_not_high(text: str) -> None:
    p = parse_numeric(text, "plain")
    assert _f(p, "title")[1].rank < HIGH.rank
    for name in ("journal", "booktitle"):
        if any(f.name == name for f in p.fields):
            assert _f(p, name)[1] is Confidence.LOW


def test_abbreviation_chain_stays_in_the_journal() -> None:
    p = parse_numeric(
        "[22] H. Abels and H. Degen, “Geschäftsgraphik in DTP-anwendungen,” Angew. Inform., vol. 31, "
        "no. 7, pp. 302–311, 1989.",
        "ieee",
    )
    assert _f(p, "journal") == ("Angew. Inform", HIGH)


def test_title_with_tex_math_is_medium_and_keeps_its_container() -> None:
    p = parse_numeric(
        "[4] G. Aad and B. Abbott. Measurement of the charged-particle multiplicity inside jets from "
        "$$sqrts=8$$ s = 8 TeV pp collisions with the ATLAS detector. The European Physical Journal "
        "C, 76(6):322, 2016.",
        "plain",
    )
    assert _f(p, "title")[1] is Confidence.MEDIUM


def test_title_that_runs_into_the_journal_locator_is_not_high() -> None:
    p = parse_author_year(
        "Fukui, Naoki. 2022. Nichi eigo hikaku tojiron to parameter no riron [Comparative syntax of "
        "Japanese and English: On the Fukui and Kuroda systems.] Gengo Kenkyu 161. 1–33.",
        "chicago",
    )
    assert _f(p, "title")[1].rank < HIGH.rank


def test_unpunctuated_author_date_title_is_not_high() -> None:
    """Preservation control: this reading was already right before the guards were added."""
    p = parse_author_year("Grudzinska Gross, I 1989 Stendhal, Travel Writing, and Plagiarism. 18: 231–35.")
    assert _f(p, "title")[1].rank < HIGH.rank


# -- containers ------------------------------------------------------------------------------


def test_imprint_is_cut_from_the_book_title() -> None:
    p = parse_author_year(
        "Hu, J., Wellman, M.P., 1998. Multiagent Reinforcement Learning: Theoretical Framework and an "
        "Algorithm, in: Proceedings of the Fifteenth International Conference on Machine Learning, "
        "Morgan Kaufmann Publishers Inc., San Francisco, CA, USA. pp. 242–250.",
        "elsevier-harv",
    )
    value, conf = _f(p, "booktitle")
    assert value == "Proceedings of the Fifteenth International Conference on Machine Learning"
    assert conf is Confidence.MEDIUM


def test_labelled_note_is_not_place_and_publisher() -> None:
    p = parse_author_year(
        "Li, M., Qin, Z., Ye, J., 2019. Efficient Ridesharing Order Dispatching with Mean Field "
        "Multi-Agent Reinforcement Learning, in: The World Wide Web Conference, ACM, New York, NY, "
        "USA. pp. 983–994. Event-place: San Francisco, CA, USA.",
        "elsevier-harv",
    )
    assert all(f.name not in ("address", "publisher") for f in p.fields)


def test_locator_word_is_not_a_container() -> None:
    """Preservation control: this reading was already right before the guards were added."""
    p = parse_numeric("[9] A. Smith. A title. pp. 1–5, 2015.", "plain")
    assert all(f.name not in ("journal", "booktitle") for f in p.fields)


@pytest.mark.parametrize(
    ("text", "style"),
    [
        # cut at an abbreviation inside the journal name
        (
            "[45] B. Courcelle and J.-C. Raoult, “Completions of ordered magmas,” Fundam. Informaticae, "
            "vol. 3, no. 1, pp. 105–, 1980.",
            "ieee",
        ),
        # cut at a spaced dash
        (
            "[11] I. Yanovsky, A. Tonner, and A. Akins, “Reconstruction of ICE sheet temperature maps,” "
            "in IGARSS 2023 - 2023 IEEE International Geoscience and Remote Sensing Symposium. IEEE, 2023.",
            "ieee",
        ),
        # cut before "2003. FUZZ ’03."
        (
            "[12] Yue Wu and A. Dexter, “Modelling capabilities of fuzzy relational models,” in The 12th "
            "IEEE International Conference on Fuzzy Systems, 2003. FUZZ ’03. IEEE, pp. 430–435.",
            "ieee",
        ),
        # cut before a bracketed place
        (
            "[7] A. B. Smith. Some title here. In The 23rd International Conference on Artificial "
            "Intelligence and Statistics, AISTATS 2020, 26-28 August 2020, Online [Palermo, Sicily, "
            "Italy], 2020.",
            "plain",
        ),
    ],
)
def test_container_cut_where_its_name_goes_on_is_low(text: str, style: str) -> None:
    p = parse_numeric(text, style)
    containers = [f for f in p.fields if f.name in ("journal", "booktitle")]
    assert containers
    assert all(f.uncertainty.confidence is Confidence.LOW for f in containers)


def test_journal_place_note_is_part_of_the_name() -> None:
    """Preservation control: this reading was already right before the guards were added."""
    p = parse_numeric(
        "[38] J. B. Imboden and W. E. Seaman, “Identification and characterization of a cell-surface "
        "molecule,” Journal of immunology (Baltimore, Md. : 1950), vol. 143, pp. 3100–3103, 1989.",
        "ieee",
    )
    assert _f(p, "journal") == ("Journal of immunology (Baltimore, Md. : 1950)", HIGH)


def test_series_note_after_a_book_title_is_low() -> None:
    p = parse_author_year(
        "Watanabe, Akira. 2007. Topic-focus articulation in Old Japanese. In Kelepir, Meltem & "
        "Öztürk, Balkız (eds.), Proceedings of the 2nd Workshop on Altaic Formal Linguistics (WAFL 2) "
        "(MIT Working Papers in Linguistics 54), 305–319. Cambridge, MA: MITWPL.",
        "chicago",
    )
    assert _f(p, "booktitle")[1] is Confidence.LOW
    assert _f(p, "editor")[1] is HIGH


# -- an IEEE book title is not a list of names ----------------------------------------------------


def test_book_title_with_a_bare_and_is_not_two_names() -> None:
    """IEEEtr book reference: the title was read as two persons ("Recognition, Pattern and
    Learning, Machine") and the publisher as the title, both at HIGH."""
    p = parse_numeric("[1] C. M. Bishop, Pattern Recognition and Machine Learning. Springer, 2006.", "ieee")
    assert _f(p, "author") == ("Bishop, C. M.", HIGH)
    assert _f(p, "title") == ("Pattern Recognition and Machine Learning", HIGH)


def test_a_publisher_read_as_the_title_is_not_high() -> None:
    """When the words before the publisher are still read as names, the title is only the
    publisher's name: neither field is reported as certain."""
    p = parse_numeric("[1] C. M. Bishop, Pattern Recognition, and Machine Learning. Springer, 2006.", "ieee")
    for name in ("author", "title"):
        assert _f(p, name)[1].rank < HIGH.rank


def test_initials_list_with_a_bare_and_before_an_initial_is_one_list() -> None:
    """Control: "A. Smith, B. Jones and C. Brown" is still read as three names."""
    p = parse_numeric("[2] A. Smith, B. Jones and C. Brown, Deep Learning. MIT Press, 2016.", "ieee")
    assert _families(p) == ["Smith", "Jones", "Brown"]
