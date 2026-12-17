# Typographic quotes and dashes are test data here.
# ruff: noqa: RUF001, RUF003
"""Publishers, schools and series are never reported as a journal or as part of a title at HIGH.

Every case is a minimised reference from the extraction benchmark (dev and validation
documents) whose field came out wrong at HIGH confidence; each has a twin whose reading the
printed text does settle.
"""

from __future__ import annotations

from citeproof.core.refparse.authors import ParsedReference
from citeproof.core.refparse.numeric import parse_numeric
from citeproof.model.enums import Confidence


def _f(p: ParsedReference, name: str) -> tuple[str | None, Confidence, tuple[str, ...]]:
    for f in p.fields:
        if f.name == name:
            return f.value, f.uncertainty.confidence, f.uncertainty.reasons
    raise AssertionError(f"no {name} in {[f.name for f in p.fields]}")


def _names(p: ParsedReference) -> set[str]:
    return {f.name for f in p.fields}


def test_series_after_the_title_is_not_read_into_it_at_high() -> None:
    # arxiv-1903.10686 [MMR94]: "Monographs in Geometry and Topology, II" is the series
    p = parse_numeric(
        "[MMR94] John W. Morgan, Tomasz Mrowka, and Daniel Ruberman. The L2-moduli space and a "
        "vanishing theorem for Donaldson polynomial invariants. Monographs in Geometry and Topology, "
        "II. International Press, Cambridge, MA, 1994.",
        "alpha",
    )
    _, conf, reasons = _f(p, "title")
    assert conf is Confidence.MEDIUM and "title_boundary_guessed" in reasons
    title = next(f for f in p.fields if f.name == "title")
    assert [a.reading for a in title.uncertainty.alternatives] == [
        "The L2-moduli space and a vanishing theorem for Donaldson polynomial invariants"
    ]
    # the imprint is not a journal
    assert "journal" not in _names(p) and "booktitle" not in _names(p)
    assert _f(p, "year") == ("1994", Confidence.HIGH, ())


def test_a_translated_title_after_a_full_stop_stays_in_the_title() -> None:
    # gen-R-dev-001.plainnat, Kessassi 2025: the parenthesised French title is part of the title
    p = parse_numeric(
        "[12] Celia Kessassi. Modelling the induction of social stress in immersive virtual reality "
        "simulations. (Modéliser l'induction de stress social dans des simulations immersives en "
        "réalité virtuelle). PhD thesis, IMT Atlantique, 2025.",
        "plain",
    )
    value, conf, _ = _f(p, "title")
    assert conf is Confidence.HIGH
    assert value is not None and value.endswith(
        "(Modéliser l'induction de stress social dans des simulations immersives en réalité virtuelle)"
    )


def test_single_sentence_title_before_the_imprint_stays_high() -> None:
    p = parse_numeric("[Kn84] Donald E. Knuth. The TeXbook. Addison-Wesley, Reading, MA, 1984.", "alpha")
    assert _f(p, "title")[:2] == ("The TeXbook", Confidence.HIGH)
    assert "journal" not in _names(p)


def test_publisher_without_locators_is_not_a_journal() -> None:
    cases = [
        # arxiv-1512.03385 [2], [3]; gen-R-dev-009.ieeetran #24; arxiv-2011.04896 [1];
        # arxiv-2009.04792 [15]; gen-R-dev-001.plainnat #9; gen-R-dev-008.ieeetran #36
        (
            "[2] C. M. Bishop. Neural networks for pattern recognition. Oxford university press, 1995.",
            "plain",
        ),
        ("[3] W. L. Briggs, S. F. McCormick, et al. A Multigrid Tutorial. Siam, 2000.", "plain"),
        ("[24] X. Hu, Dynamic Data-Driven Simulation. WORLD SCIENTIFIC, 2022.", "ieee"),
        ("[1] H. Beigi, Fundamentals of Speaker Recognition. Springer, 2011.", "ieee"),
        ("[15] S. Few, Information dashboard design. O’Reilly Media, Inc., 2006.", "ieee"),
        (
            "[9] M. Dawson, A. Schell, and D. Filion. The electrodermal system. Cambridge Univeristy Press, "
            "Cambridge, 2007.",
            "plain",
        ),
        ("[36] W. Gould, Ed., Yeats Annual No. 18. Open Book Publishers, 2013.", "ieee"),
        ("[Fu] W.Fulton, Intersection Theory. Springer, Berlin, 1984.", "alpha"),
        # tests/fixtures/pdf (plainnat_twocol #9): an edition after the place
        (
            "[9] Leslie Lamport. LaTeX: A Document Preparation System. Addison-Wesley, Reading, MA, 2nd "
            "edition, 1994.",
            "plain",
        ),
    ]
    for text, style in cases:
        p = parse_numeric(text, style)
        assert "journal" not in _names(p) and "booktitle" not in _names(p), text


def test_thesis_and_report_institutions_are_not_journals() -> None:
    # gen-R-dev-001.ieeetran #25 and #18
    p = parse_numeric(
        "[25] R. Koppitz, “Effect of deformation history on punching resistance of reinforced concrete "
        "slabs,” Ph.D. dissertation, Lausanne, EPFL, 2015.",
        "ieee",
    )
    assert "journal" not in _names(p)
    assert p.entry_type == "phdthesis"
    p = parse_numeric(
        "[18] J. Schaad, “S/MIME capabilities for public key definitions,” RFC Editor, Tech. Rep., 2012.",
        "ieee",
    )
    assert "journal" not in _names(p)
    assert p.entry_type == "techreport"


def test_unknown_name_without_locators_is_at_most_medium() -> None:
    # gen-R-validation-005.plainnat #5 (a school) and arxiv-1311.2524 [17] (a journal): the text
    # does not say which
    for text in (
        "[5] Evangelia Chrysikou. The social invisibility of mental health facilities. University "
        "College London, 2017.",
        "[17] P. Felzenszwalb, R. Girshick, D. McAllester, and D. Ramanan. Object detection with "
        "discriminatively trained part based models. TPAMI, 2010.",
    ):
        p = parse_numeric(text, "plain")
        _, conf, reasons = _f(p, "journal")
        assert conf is Confidence.MEDIUM and reasons == ("container_role_uncertain",), text


def test_journal_with_locators_stays_high() -> None:
    p = parse_numeric(
        "[12] T. Bui-Thanh and O. Ghattas. Analysis of the hessian. Inverse Problems, 28(5):055002, 2012.",
        "plain",
    )
    assert _f(p, "journal")[:2] == ("Inverse Problems", Confidence.HIGH)


def test_place_and_publisher_before_chapter_pages_are_an_imprint() -> None:
    # arxiv-2011.04896 [29]: "Berlin, Heidelberg: Springer Berlin Heidelberg" was the journal
    p = parse_numeric(
        "[29] D. A. van Leeuwen and N. Brümmer, An Introduction to Application-Independent Evaluation "
        "of Speaker Recognition Systems. Berlin, Heidelberg: Springer Berlin Heidelberg, 2007, pp. 330–353.",
        "ieee",
    )
    assert "journal" not in _names(p)
    assert _f(p, "publisher")[0] == "Springer Berlin Heidelberg"
    assert _f(p, "pages")[0] == "330–353"


def test_volume_word_is_not_part_of_the_container() -> None:
    # arxiv-1903.10686 [MT12] and arxiv-1810.04805 (Levesque et al. 2011)
    p = parse_numeric(
        "[MT12] Gregory W Moore and Yuji Tachikawa. On 2d TQFTs whose values are holomorphic symplectic "
        "varieties. In Proc. Symp. Pure Math, volume 85, page 191, 2012.",
        "alpha",
    )
    assert _f(p, "booktitle")[0] == "Proc. Symp. Pure Math"
    assert _f(p, "volume")[0] == "85"


def test_article_number_pages_keep_the_whole_range() -> None:
    # arxiv-2101.07428 [CHJ20] and [BHO19]: "19:1–19:21" was read as pages "19"
    p = parse_numeric(
        "[CHJ20] T. M. Chan, S. Har-Peled, and M. Jones. On locality-sensitive orderings and their "
        "applications. ACM Trans. Algorithms, 16(2):19:1–19:21, 2020.",
        "alpha",
    )
    assert _f(p, "pages")[:2] == ("19:1–19:21", Confidence.HIGH)
    assert (_f(p, "volume")[0], _f(p, "number")[0]) == ("16", "2")
    p = parse_numeric(
        "[BHO19] K. Buchin, S. Har-Peled, and D. Oláh. A spanner for the day after. In 35th International "
        "Symposium on Computational Geometry, SoCG 2019, pages 19:1–19:15, 2019.",
        "alpha",
    )
    assert _f(p, "pages")[0] == "19:1–19:15"
    # a volume before the colon is not an article number
    p = parse_numeric(
        "[DHS11] J. Duchi, E. Hazan, and Y. Singer. Adaptive subgradient methods. The Journal of Machine "
        "Learning Research, 12:2121–2159, 2011.",
        "alpha",
    )
    assert (_f(p, "volume")[0], _f(p, "pages")[0]) == ("12", "2121–2159")


def test_title_holding_the_year_and_pages_is_not_high() -> None:
    # arxiv-1908.06424 [M]: "surfaces.," hid the end of the title
    p = parse_numeric(
        "[M] D.Mumford, Rational equivalence for 0-cycles on surfaces., J.Math Kyoto Univ. 9, 1968, 195-204.",
        "alpha",
    )
    assert _f(p, "title")[1] is Confidence.MEDIUM
    # a year inside a hyphenated name is part of the title
    p = parse_numeric(
        "[S17] A. Author. SemEval-2017 task 1: semantic similarity. In Proc. SemEval, 2017.", "alpha"
    )
    assert _f(p, "title")[1] is Confidence.HIGH


def test_a_journal_name_with_a_colon_and_an_issue_is_not_an_imprint() -> None:
    # gen-R-dev-011.ieeetran, Ward 1892: "Shofar: An ..." has the shape "Place: Publisher", but
    # the issue number makes it a journal; the volume "s8-I" is not part of its name
    p = parse_numeric(
        "[7] C. A. Ward, “Mummy wheat,” Shofar: An Interdisciplinary Journal of Jewish Studies, "
        "vol. s8-I, no. 18, pp. 363–363, 1892.",
        "ieee",
    )
    assert _f(p, "journal") == (
        "Shofar: An Interdisciplinary Journal of Jewish Studies",
        Confidence.HIGH,
        (),
    )
    assert _f(p, "number")[0] == "18"
