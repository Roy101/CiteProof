"""Author formatting (given-name format mix, name variants) and venue consistency (abbreviation
mix, name variants)."""

from __future__ import annotations

from pathlib import Path

import pytest

from citeproof.core.consistency.abbreviations import (
    VENUE_NAME_VARIANTS,
    split_abbreviation_mix_item,
    venue_abbreviation_mix,
    venue_form,
    venue_of,
    written_venue_form,
)
from citeproof.core.consistency.authors import (
    AUTHOR_NAME_VARIANTS,
    author_format_mix,
    entry_format,
    given_tokens,
    same_person,
    split_format_mix_item,
    written_form,
)
from citeproof.core.normalize.names import parse_name
from citeproof.model.enums import Confidence
from citeproof.model.fields import Uncertainty
from citeproof.model.person import Person
from tests.unit.consistency.helpers import project, venue_index


def _person(raw: str) -> Person:
    person, _ = parse_name(raw)
    assert person is not None
    return person


@pytest.mark.parametrize(
    ("given", "tokens"),
    [
        ("John", [("john", False)]),
        ("J.", [("j", True)]),
        ("J. A.", [("j", True), ("a", True)]),
        ("J.A.", [("j", True), ("a", True)]),
        ("J.-P.", [("j", True), ("p", True)]),
        ("Jean-Pierre", [("jeanpierre", False)]),
        ("JA", [("j", True), ("a", True)]),
        ("Li", [("li", False)]),
        ("John A.", [("john", False), ("a", True)]),
    ],
)
def test_given_tokens(given: str, tokens: list[tuple[str, bool]]) -> None:
    assert [(t.folded, t.initial) for t in given_tokens(given)] == tokens


def test_same_person() -> None:
    assert same_person(_person("He, Kaiming"), _person("He, K."))
    assert same_person(_person("Smith, John"), _person("Smith, John A."))
    assert same_person(_person("Müller, Jürgen"), _person("Muller, J."))
    assert not same_person(_person("Smith, John"), _person("Smith, James"))
    assert not same_person(_person("Smith, J."), _person("Jones, J."))
    assert not same_person(_person("Wang, X."), _person("Wang, Y."))
    assert not same_person(_person("{ATLAS Collaboration}"), _person("{ATLAS Collaboration}"))


def test_written_form() -> None:
    assert written_form(_person("Smith, J. A.")) == written_form(_person("Smith, J.A."))
    assert written_form(_person("van Beethoven, Ludwig")) == "Ludwig van Beethoven"


FORMAT_BIB = r"""
@article{full1, author = {He, Kaiming and Sun, Jian}, title = {T}, journal = {J}, year = {2016}}
@article{full2, author = {LeCun, Yann and Hinton, Geoffrey}, title = {T}, journal = {J}, year = {2015}}
@article{full3, author = {Shannon, Claude E.}, title = {T}, journal = {J}, year = {1948}}
@article{init1, author = {He, K. and Zhang, X.}, title = {T}, journal = {J}, year = {2015}}
@article{mixed1, author = {Doe, Jane and Roe, R.}, title = {T}, journal = {J}, year = {2020}}
@article{corp, author = {{World Health Organization}}, title = {T}, journal = {J}, year = {2020}}
"""


def test_author_format_mix(tmp_path: Path) -> None:
    p = project(tmp_path, {"refs.bib": FORMAT_BIB})
    items = [split_format_mix_item(i) for i in p.out.document_facts.author_format_mix]
    assert items == [
        ("a mix of initials and full names", "full names", "mixed1"),
        ("initials", "full names", "init1"),
    ]


def test_author_format_consistent(tmp_path: Path) -> None:
    bib = FORMAT_BIB.replace("He, K. and Zhang, X.", "He, Kaiming and Zhang, Xiangyu").replace(
        "Roe, R.", "Roe, Robert"
    )
    p = project(tmp_path, {"refs.bib": bib})
    assert p.out.document_facts.author_format_mix == ()


def test_compatible_names_without_a_shared_coauthor_are_not_one_person(tmp_path: Path) -> None:
    # 'K. He' (init1) and 'Kaiming He' (full1) are compatible, but nothing shows they are one person.
    p = project(tmp_path, {"refs.bib": FORMAT_BIB})
    assert AUTHOR_NAME_VARIANTS not in p.out.document_facts.stage_findings


def test_author_name_variants(tmp_path: Path) -> None:
    bib = FORMAT_BIB.replace("{He, K. and Zhang, X.}", "{He, K. and Sun, J.}")
    p = project(tmp_path, {"refs.bib": bib})
    found = p.out.document_facts.stage_findings[AUTHOR_NAME_VARIANTS]
    # each person vouches for the other: both are written in two ways
    assert [f.discriminator for f in found] == ["he:k", "sun:j"]
    assert found[0].message_args["detail"] == "'K. He' (init1); 'Kaiming He' (full1)"


def test_initials_of_different_people_are_not_reported(tmp_path: Path) -> None:
    # Minimised from a benchmark bibliography: two different papers, 'Y. Chen' and 'Y.-b. Chen'
    # were reported as one author written in two ways.
    bib = r"""
@article{du2024, author = {Du, J. and Chen, Y. and Zhang, L.}, title = {T}, journal = {J}, year = {2024}}
@article{hardwick2012, author = {Hardwick, J. M. and Chen, Y.-b. and Jonas, E. A.}, title = {T},
  journal = {J}, year = {2012}}
"""
    p = project(tmp_path, {"refs.bib": bib})
    assert AUTHOR_NAME_VARIANTS not in p.out.document_facts.stage_findings


def test_name_variant_between_versions_of_one_paper_is_reported(tmp_path: Path) -> None:
    # The preprint and the published version share their coauthors: one person, two spellings.
    bib = r"""
@article{pyrgelis2016a, author = {Pyrgelis, Apostolos and Ross, Gordon J. and Cristofaro, Emiliano De},
  title = {T}, journal = {J}, year = {2016}}
@misc{pyrgelis2016b, author = {Pyrgelis, Apostolos and Ross, Gordon and Cristofaro, Emiliano De},
  title = {T}, year = {2016}}
"""
    p = project(tmp_path, {"refs.bib": bib})
    found = p.out.document_facts.stage_findings[AUTHOR_NAME_VARIANTS]
    assert [f.discriminator for f in found] == ["ross:gj"]


def test_ambiguous_initials_are_not_clustered(tmp_path: Path) -> None:
    bib = r"""
@article{a, author = {Smith, John}, title = {T}, journal = {J}, year = {2016}}
@article{b, author = {Smith, James}, title = {T}, journal = {J}, year = {2016}}
@article{c, author = {Smith, J.}, title = {T}, journal = {J}, year = {2016}}
"""
    p = project(tmp_path, {"refs.bib": bib})
    assert AUTHOR_NAME_VARIANTS not in p.out.document_facts.stage_findings


# -- venues ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("venue", "form"),
    [
        ("IEEE Trans. Pattern Anal. Mach. Intell.", "abbreviated"),
        ("IEEE Transactions on Pattern Analysis and Machine Intelligence", "full"),
        ("Proc. IEEE Int. Conf. Comput. Vis.", "abbreviated"),
        ("Advances in Neural Information Processing Systems", "full"),
        ("CVPR 2020", "abbreviated"),
        ("IEEE TPAMI", "abbreviated"),
        ("Int'l Conf. on Data Engineering", "abbreviated"),
        ("Nature", None),
        ("Science", None),
        ("IEEE Access", "full"),
    ],
)
def test_venue_form_by_spelling(venue: str, form: str | None) -> None:
    assert venue_form(venue) == form


def test_venue_form_with_the_packaged_lists() -> None:
    index = venue_index()
    # NLM abbreviations carry no full stops; the lists know them
    assert venue_form("J Biol Chem", index) == "abbreviated"
    assert venue_form("Journal of Biological Chemistry", index) == "full"
    assert venue_form("J Biol Chem") == "full"  # by spelling alone it reads as words


@pytest.mark.parametrize(
    ("venue", "form"),
    [
        # official names that were reported as abbreviated venues (benchmark bibliographies)
        ("NeuroImage", None),
        ("Lingua", None),
        ("L\u2019annuaire du Coll\u00e8ge de France", "full"),
        # a PDF reference whose venue was cut inside a sentence
        (
            'Orthodox daughters and the "mind-body problem" in contemporary jewish american fiction. sho',
            "full",
        ),
        # genuine abbreviations stay abbreviated
        ("Bull. EATCS", "abbreviated"),
        ("ICLR", "abbreviated"),
        ("Theory Comput Syst", "abbreviated"),
    ],
)
def test_official_names_are_not_abbreviations(venue: str, form: str | None) -> None:
    assert venue_form(venue, venue_index()) == form


def test_abbreviation_tie_reports_nothing(tmp_path: Path) -> None:
    bib = r"""
@article{a, author = {A, B}, title = {T}, journal = {Journal of Machine Learning Research}, year = {2016}}
@article{b, author = {A, B}, title = {T}, journal = {IEEE Trans. Pattern Anal. Mach. Intell.}, year = {2016}}
"""
    p = project(tmp_path, {"refs.bib": bib})
    assert p.out.document_facts.venue_abbreviation_mix == ()


def test_publishers_and_institutions_are_not_venues(tmp_path: Path) -> None:
    # Minimised from R-dev-009 / R-validation-009 (.bbl, IEEEtran and plainnat): the printed
    # publisher of a @misc ('WORLD SCIENTIFIC') and the institution of a @techreport with the
    # style's 'Tech. Rep.' were read as journals and called abbreviated venues.
    bib = r"""
@article{a, author = {A, B}, title = {T}, journal = {Journal of Machine Learning Research}, year = {2016}}
@article{b, author = {A, B}, title = {T}, journal = {Physical Review Letters}, year = {2016}}
@misc{c, author = {A, B}, title = {T}, journal = {WORLD SCIENTIFIC}, year = {2022}}
@techreport{d, author = {A, B}, title = {T}, journal = {RFC Editor, Tech. Rep}, year = {2014}}
"""
    p = project(tmp_path, {"refs.bib": bib})
    assert p.out.document_facts.venue_abbreviation_mix == ()


def test_uncertain_printed_venue_is_not_judged(tmp_path: Path) -> None:
    # Minimised from R-dev-005 (.bbl, IEEEtran): a venue read with an ambiguous field boundary
    # held authors and a title ("Figueiredo, D. Lemler, ... Language and Speech").
    bib = r"""
@article{a, author = {A, B}, title = {T}, journal = {Journal of Machine Learning Research}, year = {2016}}
@article{b, author = {A, B}, title = {T}, journal = {Physical Review Letters}, year = {2016}}
@article{c, author = {A, B}, title = {T}, journal = {Lemler, D. and Bentley, D., Language and Speech}, year = {2024}}
"""
    p = project(tmp_path, {"refs.bib": bib})
    recs = list(p.document.records)
    fv = recs[2].fields["journal"]
    low = fv.model_copy(
        update={"uncertainty": Uncertainty(confidence=Confidence.LOW, reasons=("field_boundary_ambiguous",))}
    )
    recs[2] = recs[2].model_copy(update={"fields": {**recs[2].fields, "journal": low}})
    assert venue_of(recs[2]) is None
    assert venue_abbreviation_mix(recs, venue_index()) == ()
    assert venue_of(recs[0]) == "Journal of Machine Learning Research"


def test_written_venue_form() -> None:
    assert written_venue_form("Proceedings of the 33rd International Conference") == (
        "Proceedings of the International Conference"
    )
    assert written_venue_form("Proc. CVPR 2019") == written_venue_form("Proc. CVPR 2020")
    assert written_venue_form("Advances in Neural Information Processing Systems 32") == (
        "Advances in Neural Information Processing Systems"
    )


VENUE_BIB = r"""
@article{a, author = {A, B}, title = {T}, journal = {IEEE Transactions on Pattern Analysis and Machine Intelligence}, year = {2017}}
@article{b, author = {A, B}, title = {T}, journal = {IEEE Trans. Pattern Anal. Mach. Intell.}, year = {2016}}
@article{c, author = {A, B}, title = {T}, journal = {Journal of Machine Learning Research}, year = {2016}}
@article{d, author = {A, B}, title = {T}, journal = {Nature}, year = {2016}}
@inproceedings{e, author = {A, B}, title = {T}, booktitle = {Advances in Neural Information Processing Systems 30}, year = {2017}}
@inproceedings{f, author = {A, B}, title = {T}, booktitle = {Advances in Neural Information Processing Systems 31}, year = {2018}}
@article{g, author = {A, B}, title = {T}, journal = {arXiv preprint arXiv:1234.56789}, year = {2018}}
"""


def test_venue_abbreviation_mix(tmp_path: Path) -> None:
    p = project(tmp_path, {"refs.bib": VENUE_BIB})
    items = [split_abbreviation_mix_item(i) for i in p.out.document_facts.venue_abbreviation_mix]
    assert items == [("IEEE Trans. Pattern Anal. Mach. Intell.", "abbreviated", "in full")]


def test_venue_name_variants(tmp_path: Path) -> None:
    p = project(tmp_path, {"refs.bib": VENUE_BIB})
    found = p.out.document_facts.stage_findings[VENUE_NAME_VARIANTS]
    assert len(found) == 1
    assert found[0].message_args["detail"] == (
        "'IEEE Trans. Pattern Anal. Mach. Intell.' (b); "
        "'IEEE Transactions on Pattern Analysis and Machine Intelligence' (a)"
    )


def test_consistent_venues(tmp_path: Path) -> None:
    bib = VENUE_BIB.replace(
        "IEEE Trans. Pattern Anal. Mach. Intell.",
        "IEEE Transactions on Pattern Analysis and Machine Intelligence",
    )
    p = project(tmp_path, {"refs.bib": bib})
    assert p.out.document_facts.venue_abbreviation_mix == ()
    # volume numbers of a proceedings series are not different writings
    assert VENUE_NAME_VARIANTS not in p.out.document_facts.stage_findings


def test_issn_decides_identity(tmp_path: Path) -> None:
    bib = r"""
@article{a, author = {A, B}, title = {T}, journal = {Journal of Informetrics}, issn = {1751-1577}, year = {2017}}
@article{b, author = {A, B}, title = {T}, journal = {J. Informetrics}, issn = {1751-1577}, year = {2016}}
@article{c, author = {A, B}, title = {T}, journal = {Journal of Informetrics}, year = {2016}}
"""
    p = project(tmp_path, {"refs.bib": bib}, with_index=False)
    found = p.out.document_facts.stage_findings[VENUE_NAME_VARIANTS]
    assert len(found) == 1 and "'J. Informetrics' (b)" in found[0].message_args["detail"]


def test_uncertain_printed_names_are_not_classified(tmp_path: Path) -> None:
    # A name list read with an ambiguous boundary may hold title words as given names.
    bib = r"""
@article{a, author = {Smith, John and Jones, Mary}, title = {T}, journal = {J}, year = {2016}}
@article{b, author = {Brown, Peter}, title = {T}, journal = {J}, year = {2016}}
@article{c, author = {Lee, K. and Park, J.}, title = {T}, journal = {J}, year = {2016}}
"""
    p = project(tmp_path, {"refs.bib": bib})
    recs = list(p.document.records)
    assert author_format_mix(recs) == ("initials|full names|c",)
    low = Uncertainty(confidence=Confidence.LOW, reasons=("field_boundary_ambiguous",))
    recs[2] = recs[2].model_copy(update={"view_uncertainty": {"authors": low}})
    assert entry_format(recs[2]) is None
    assert author_format_mix(recs) == ()


def test_distinct_venues_sharing_words_are_not_name_variants(tmp_path: Path) -> None:
    # Minimised from a reference list where CP-CONS-007 said "The same venue is written in
    # different ways" for Machine Learning / JMLR and Physical Review / Physical Review Letters.
    bib = r"""
@article{a, author = {Breiman, Leo}, title = {Random Forests}, journal = {Machine Learning}, year = {2001}}
@article{b, author = {Pedregosa, Fabian}, title = {Scikit-learn}, journal = {Journal of Machine Learning Research}, year = {2011}}
@article{c, author = {Bardeen, John}, title = {Theory of Superconductivity}, journal = {Physical Review}, year = {1957}}
@article{d, author = {Weinberg, Steven}, title = {A Model of Leptons}, journal = {Physical Review Letters}, year = {1967}}
@inproceedings{e, author = {Ioffe, Sergey}, title = {Batch Normalization}, booktitle = {Proceedings of the 32nd International Conference on Machine Learning}, year = {2015}}
"""
    for with_index in (True, False):
        p = project(tmp_path, {"refs.bib": bib}, with_index=with_index)
        assert VENUE_NAME_VARIANTS not in p.out.document_facts.stage_findings
