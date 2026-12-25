# ruff: noqa: RUF001
"""Confidence caps of plain-text references: one positive and one negative fixture per cap
(parser-quality failure patterns), and the lower-only property."""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from citeproof.core.refparse.authors import ParsedReference
from citeproof.core.refparse.detect import parse_reference
from citeproof.formats.reflist.caps import CAP_REASONS, Cap, apply_caps, cap_reference, find_caps
from citeproof.model.enums import Confidence
from tests.unit.formats_reflist.helpers import APA

HIGH = Confidence.HIGH.rank


def caps_of(text: str, style: str, **kw: object) -> tuple[ParsedReference, ParsedReference, tuple[str, ...]]:
    parsed = parse_reference(text, style)
    capped, reasons = cap_reference(parsed, text, **kw)  # type: ignore[arg-type]
    return parsed, capped, reasons


def conf(p: ParsedReference, name: str) -> Confidence:
    f = p.field(name)
    assert f is not None, name
    return f.uncertainty.confidence


# -- one positive fixture per cap ---------------------------------------------------------------------

POSITIVE: list[tuple[str, str, str, str, Confidence]] = [
    # (cap, style, text, field lowered, highest confidence left)
    (
        "title_tail_ambiguous",
        "apa",
        "Saravia, L. (2017). Neutral: a stochastic spatial multispecies model. figshare. "
        "https://doi.org/10.6084/m9.figshare.969692",
        "title",
        Confidence.MEDIUM,
    ),
    (
        "title_tail_ambiguous",
        "apa",
        "Winograd, T., & Flores, F. (1992). Erkenntnis Maschinen verstehen - zur Neugestaltung von "
        "Computersystemen, 2. Auflage (pp. 1–350). Rotbuch Verlag.",
        "title",
        Confidence.MEDIUM,
    ),
    (
        "title_tail_ambiguous",
        "apa",
        "White, L., & Klein, A. (2017). Commentary: The importance of exploring effects of maltreatment. "
        "A response to Fisher (2017). Journal of Child Psychology and Psychiatry, 58(10), 1170-1172.",
        "title",
        Confidence.MEDIUM,
    ),
    (
        "title_tail_ambiguous",
        "vancouver",
        "23. Wojtowytsch S. Stochastic gradient descent with noise of machine learning type. Part I: "
        "Discrete time analysis. arXiv; 2021. doi:10.1007/s00332-023-09903-3",
        "title",
        Confidence.MEDIUM,
    ),
    (
        "title_tail_ambiguous",
        "mla",
        "Tchir, T. Who's on Stage? Performative Disclosure in Hannah Arendt's Account of Political "
        "Action. 2009, https://doi.org/10.7939/r32027. University of Alberta Library.",
        "title",
        Confidence.MEDIUM,
    ),
    (
        "title_contains_venue",
        "apa",
        "Moult, I., & Zhu, H. X. (2018). Simplicity from recoil: The three-loop soft function and "
        "factorization for the energy-energy correlation & Co. Journal of High Energy Physics, "
        "2018(8), 160. https://doi.org/10.1007/jhep08(2018)160",
        "title",
        Confidence.LOW,
    ),
    (
        "title_contains_venue",
        "acm",
        "[14] Stefanie Peschel, Christian L Müller, and Martin Depner. 2020. NetCoMi: network "
        "construction and comparison for microbiome data in R. Briefings in Bioinformatics 22, 4 "
        "(2020), bbaa290. https://doi.org/10.1093/bib/bbaa290",
        "title",
        Confidence.LOW,
    ),
    (
        "title_internal_abbreviation",
        "apa",
        "Graham, R. L., Knuth, D. E., & Patashnik, O. (1994). Concrete Mathematics: A Foundation for "
        "Computer Science, 2nd Ed. Addison-Wesley.",
        "title",
        Confidence.MEDIUM,
    ),
    (
        "title_starts_with_name",
        "vancouver",
        "23. Uddin S, Bhat RA, Bashir I-ul, et al (2015) Systematic of particle thermal freeze-out "
        "in a hadronic fireball at RHIC. Adv High Energy Phys 2015:154853",
        "title",
        Confidence.LOW,
    ),
    (
        "title_starts_with_name",
        "vancouver",
        "23. Rayalam S, Della‐Fera MA, Ambati S, Yang JY, Baile CA. Effect of low-dose aspirin on "
        "platelet aggregation. J Nutr. 2008;138(4):123-9.",
        "title",
        Confidence.LOW,
    ),
    (
        "title_starts_with_name",
        "vancouver",
        "4. Ha RW, Pin-Han Ho, Shen XS. SS-trees: a cross-layer organizational approach for mesh-based "
        "wide-area wireless sensor networks. In: 13th IEEE International On-Line Testing Symposium "
        "(IOLTS 2007). IEEE; 2007. p. 93–100.",
        "title",
        Confidence.LOW,
    ),
    (
        "author_list_shape_irregular",
        "vancouver",
        "5. Bashir I-ul, Uddin S. Systematic of particle thermal freeze-out. Adv High Energy Phys. "
        "2015;2015:154853.",
        "author",
        Confidence.MEDIUM,
    ),
    (
        "corporate_author_suspected",
        "vancouver",
        "1. World Health Organization. Global tuberculosis report 2020. Geneva: WHO; 2020.",
        "author",
        Confidence.MEDIUM,
    ),
    (
        "numbers_inside_title",
        "vancouver",
        '12. Smith J. Erratum to "Brain maps" [NeuroImage 38 (2007) 43–56]. NeuroImage. 2008;40(4):1930.',
        "pages",
        Confidence.MEDIUM,
    ),
    (
        "nested_quotes",
        "chicago",
        "Rodriguez-Morales, F., J. Li, and D. G.-G. Alvestegui. 2021. “Correction to “A Compact, "
        "Reconfigurable Radar for Snow Thickness Evaluation and Altimetry.” IEEE Journal of Selected "
        "Topics in Applied Earth Observations and Remote Sensing 14: 8729–29.",
        "title",
        Confidence.MEDIUM,
    ),
    # a nickname in quotation marks among the names, read as the title or next to it
    (
        "quoted_name_in_authors",
        "vancouver",
        "12. Marlow T “Robin”. Sediment budgets of small upland catchments. Journal of Upland Hydrology. "
        "2019;7:1–13. doi:10.9999/juh.2019.0007",
        "title",
        Confidence.LOW,
    ),
    (
        "quoted_name_in_authors",
        "apa",
        "Marlow, T. “Robin” . (2019). Sediment budgets of small upland catchments. Journal of Upland "
        "Hydrology, 7, 1–13. https://doi.org/10.9999/juh.2019.0007",
        "title",
        Confidence.LOW,
    ),
    (
        "quoted_name_in_authors",
        "ieee",
        "[12] T. “Robin” . Marlow, “Sediment budgets of small upland catchments,” Journal of Upland "
        "Hydrology, vol. 7, pp. 1–13, 2019.",
        "title",
        Confidence.LOW,
    ),
    (
        "quoted_name_in_authors",
        "acm",
        "[12] Theresa “Robin” Marlow. 2019. Sediment budgets of small upland catchments. Journal of Upland "
        "Hydrology 7, (2019), 1–13.",
        "title",
        Confidence.LOW,
    ),
    (
        "title_boundary_guessed",
        "apa",
        "Quillan, G. (2021). Odile Varn, Histoire des marais. Le temps de Mai 68: Paris, Brnd.",
        "title",
        Confidence.MEDIUM,
    ),
    (
        "author_grammar_ambiguous",
        "apa",
        "Qorvan, Zeltmann (2012). Effect of slow fluctuations on cluster-forming fluids. Qorv Brnd, 15, 23604.",
        "author",
        Confidence.MEDIUM,
    ),
    (
        "field_boundary_ambiguous",
        "apa",
        "Quorvan, T. (1998). Peat cover after drainage. Zelt Health Perspect 106, Suppl 2: 737–742.",
        "journal",
        Confidence.MEDIUM,
    ),
]


@pytest.mark.parametrize(("cap", "style", "text", "field", "most"), POSITIVE)
def test_cap_fires_and_lowers(cap: str, style: str, text: str, field: str, most: Confidence) -> None:
    parsed, capped, reasons = caps_of(text, style)
    assert cap in reasons
    assert cap in capped.uncertainty.reasons
    assert conf(capped, field).rank <= most.rank
    f = capped.field(field)
    assert f is not None and cap in f.uncertainty.reasons
    # never a value change
    assert [(f.name, f.value, f.span) for f in capped.fields] == [
        (f.name, f.value, f.span) for f in parsed.fields
    ]


def test_identity_caps_lower_the_entry() -> None:
    for cap, style, text, field, _ in POSITIVE:
        if field in ("title", "author"):
            _, capped, _ = caps_of(text, style)
            assert capped.uncertainty.confidence.rank < HIGH, cap


def test_numbers_inside_title_leaves_the_identity_fields() -> None:
    text = POSITIVE[13][2]
    parsed, capped, _ = caps_of(text, "vancouver")
    assert conf(capped, "volume").rank <= Confidence.MEDIUM.rank
    assert conf(capped, "author") == conf(parsed, "author")


def test_style_detection_weak_caps_the_entry() -> None:
    _, capped, reasons = caps_of(APA[2], "apa", style_weak=True)
    assert reasons == ("style_detection_weak",)
    assert capped.uncertainty.confidence is Confidence.MEDIUM
    assert conf(capped, "title") is Confidence.HIGH


def test_glued_label_caps_only_when_not_separable() -> None:
    glued = '[3]-R. Smith, "A title of a paper," Nature, vol. 3, pp. 1-9, 2001.'
    _, capped, reasons = caps_of(glued, "ieee", split_reasons=("glued_label",))
    assert "glued_label" in reasons and capped.uncertainty.confidence.rank <= Confidence.MEDIUM.rank
    clean = '[3] R. Smith, "A title of a paper," Nature, vol. 3, pp. 1-9, 2001.'
    _, _, reasons = caps_of(clean, "ieee", split_reasons=("glued_label",))
    assert "glued_label" not in reasons


# -- negative fixtures: the same shapes where they are regular ----------------------------------------

NEGATIVE: list[tuple[str, str, str]] = [
    (
        "title_tail_ambiguous",
        "apa",
        "Bosman, E., Slowinska, A., & Bos, H. (2011). Minemu: The World’s Fastest Taint Tracker. In "
        "Lecture Notes in Computer Science (pp. 1–20). Springer Berlin Heidelberg.",
    ),
    (
        "title_tail_ambiguous",
        "apa",
        "Chan, T. C. (2011). How Do Technology Application and Equity Impact Student Achievement? "
        "International Journal of Cyber Ethics in Education, 1(2), 1–11.",
    ),
    (
        "title_tail_ambiguous",
        "acm",
        "[3] Jane Smith. 2016. A lower bound on the temperature of black holes. Physics Letters B 759, "
        "(2016), 12–19.",
    ),
    (
        "title_contains_venue",
        "chicago",
        "Wojtowytsch, S. 2021. “Stochastic Gradient Descent with Noise of Machine Learning Type. Part I: "
        "Discrete Time Analysis.” Journal of Nonlinear Science 33: 45.",
    ),
    (
        "title_contains_venue",
        "apa",
        "Smith, J. (2015). Life of Dr. Smith in St. Louis. Nature, 521, 436-444.",
    ),
    (
        "title_internal_abbreviation",
        "chicago",
        "Holmberg, Anders. 2016. The Syntax of Yes and No.",
    ),
    (
        "title_starts_with_name",
        "acm",
        "[24] Apisak Worapishet and Wanlop Surakampontorn. 2007. Performance Analysis and Design of "
        "Interstage Peaking for Cascaded CMOS Amplifiers. IEEE Transactions on Circuits and Systems I "
        "54, 6 (2007), 1166–1175.",
    ),
    (
        "author_list_shape_irregular",
        "vancouver",
        "8. Cai R-G, He S, Li D. A hQCD model and its phase diagram in Einstein-Maxwell-Dilaton system. "
        "J High Energy Phys. 2020;2020(3):1-25.",
    ),
    (
        "corporate_author_suspected",
        "apa",
        APA[0],
    ),
    (
        "numbers_inside_title",
        "apa",
        "Smith, J. (2021). COVID-19 in 2020: lessons from 120 hospitals. The Lancet, 397, 1-9.",
    ),
    (
        "nested_quotes",
        "apa",
        "Frey, K. (2019). “Losers” and “Winners”: Framing of online self-disclosure in online news media. "
        "Journalism, 20(4), 1-18.",
    ),
    # quoted titles, and a quoted word the title goes on after, are not nicknames
    (
        "quoted_name_in_authors",
        "vancouver",
        "4. Frey K, Holm R. “Losers” and “Winners”: framing of online self-disclosure. Journalism. "
        "2019;20(4):1-18.",
    ),
    ("quoted_name_in_authors", "ieee", "[3] J. Smith, “Deep learning,” Nature, vol. 521, pp. 436–444, 2015."),
    (
        "quoted_name_in_authors",
        "harvard",
        "Smith, J. (2015) “Deep Learning”, Nature, 521, pp. 436–444.",
    ),
    ("quoted_name_in_authors", "mla", "Smith, John. “Cosmos.” Journal of Things, vol. 3, 2019, pp. 1–9."),
]


@pytest.mark.parametrize(("cap", "style", "text"), NEGATIVE)
def test_cap_stays_quiet_on_regular_shapes(cap: str, style: str, text: str) -> None:
    _, _, reasons = caps_of(text, style)
    assert cap not in reasons


def test_clean_references_get_no_cap() -> None:
    for text in APA:
        parsed, capped, reasons = caps_of(text, "apa")
        assert reasons == ()
        assert capped is parsed


def test_every_cap_has_a_positive_fixture() -> None:
    # the reasons the reader puts on a reference before the caps run have their own fixtures
    # (``test_list_reasons_lower_an_author_year_reading``)
    covered = {c for c, *_ in POSITIVE} | {
        "style_detection_weak",
        "glued_label",
        "running_header_suspected",
        "name_form_differs",
    }
    assert covered == set(CAP_REASONS)


@pytest.mark.parametrize("reason", ["running_header_suspected", "name_form_differs"])
def test_list_reasons_lower_an_author_year_reading(reason: str) -> None:
    _, capped, reasons = caps_of(APA[2], "apa", split_reasons=(reason,))
    assert reason in reasons
    assert conf(capped, "title") is Confidence.LOW


# -- lower only (property) ------------------------------------------------------------------------------

_STYLES = ("apa", "mla", "harvard", "chicago", "ieee", "vancouver", "acm", "elsevier-harv")
_TEXTS = [t for _, _, t, _, _ in POSITIVE] + [t for _, _, t in NEGATIVE] + APA


def _assert_lower_only(before: ParsedReference, after: ParsedReference) -> None:
    assert after.raw_text == before.raw_text and after.style == before.style
    assert after.entry_type == before.entry_type and after.year_suffix == before.year_suffix
    assert [(f.name, f.value, f.span, f.rule_id) for f in after.fields] == [
        (f.name, f.value, f.span, f.rule_id) for f in before.fields
    ]
    for b, a in zip(before.fields, after.fields, strict=True):
        assert a.uncertainty.confidence.rank <= b.uncertainty.confidence.rank
        assert a.uncertainty.alternatives == b.uncertainty.alternatives
        assert set(b.uncertainty.reasons) <= set(a.uncertainty.reasons)
    assert after.uncertainty.confidence.rank <= before.uncertainty.confidence.rank
    assert after.uncertainty.alternatives == before.uncertainty.alternatives
    if before.authors is not None:
        assert after.authors is not None
        assert after.authors.persons == before.authors.persons
        assert after.authors.uncertainty.confidence.rank <= before.authors.uncertainty.confidence.rank


@settings(max_examples=150, deadline=None)
@given(
    st.sampled_from(_TEXTS),
    st.sampled_from(_STYLES),
    st.integers(min_value=0, max_value=400),
    st.integers(min_value=0, max_value=400),
    st.booleans(),
)
def test_caps_never_change_a_value_nor_raise_confidence(
    text: str, style: str, cut: int, join: int, weak: bool
) -> None:
    """Whole references, truncations and joins of two references, read in any style."""
    variant = text[: max(cut, 20)] if cut % 3 == 0 else text
    if join % 4 == 0:
        variant = variant + " " + _TEXTS[join % len(_TEXTS)]
    parsed = parse_reference(variant, style)
    capped, reasons = cap_reference(parsed, variant, split_reasons=("glued_label",), style_weak=weak)
    _assert_lower_only(parsed, capped)
    assert set(reasons) <= set(CAP_REASONS)


_FIELD_NAMES = ("title", "author", "editor", "year", "journal", "volume", "pages", "doi", "absent")


@settings(max_examples=150, deadline=None)
@given(
    st.sampled_from(_TEXTS),
    st.lists(
        st.tuples(
            st.sampled_from(CAP_REASONS),
            st.dictionaries(st.sampled_from(_FIELD_NAMES), st.sampled_from(list(Confidence)), max_size=4),
            st.none() | st.sampled_from(list(Confidence)),
        ),
        max_size=4,
    ),
)
def test_apply_caps_is_lower_only_for_any_cap(
    text: str, raw: list[tuple[str, dict[str, Confidence], Confidence | None]]
) -> None:
    """Even a cap that names a confidence above the current one never raises it."""
    parsed = parse_reference(text, "apa")
    capped = apply_caps(parsed, [Cap(r, f, e) for r, f, e in raw])
    _assert_lower_only(parsed, capped)
    assert find_caps(capped, text) == find_caps(parsed, text)  # caps read values, which are unchanged
