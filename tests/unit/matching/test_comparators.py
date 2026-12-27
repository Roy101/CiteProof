"""Comparators (VERIFICATION_PROTOCOL.md section 10.2) and the measured comparator table of
docs/research/11 section 1.3."""

from __future__ import annotations

import pytest
from rapidfuzz import fuzz

from citeproof.config.models import MatchingConfig
from citeproof.core.matching.comparators import (
    COMPARATOR_IDS,
    FIELD_ORDER,
    FamilyKeys,
    WorkView,
    compare_all,
    compare_authors,
    compare_identifier,
    compare_pages,
    compare_title,
    compare_venue,
    compare_year,
    entry_view,
    family_overlap,
    first_author_similarity,
    identifier_key,
    person_family_keys,
    record_view,
    unsplit_name_view,
    view_identifiers,
)
from citeproof.core.normalize.pages import parse_pages
from citeproof.core.normalize.titles import TitleSource, normalize_title
from citeproof.core.normalize.venues import normalize_venue
from citeproof.model import Confidence, IdentifierType, WorkKind
from citeproof.model.fields import Alternative, Uncertainty
from tests.unit.matching.builders import CFG, entry, persons, provider_record


def tview(title: str, years: tuple[int, ...] = ()) -> WorkView:
    key = normalize_title(title, TitleSource.PLAIN).key
    return WorkView(work_kind=WorkKind.JOURNAL_ARTICLE, title_keys=(key,), years=years)


def aview(names: str, *, truncated: bool = False) -> WorkView:
    ps = tuple(p for p in persons(names) if not p.is_others)
    fams = tuple(person_family_keys(p) for p in ps)
    return WorkView(
        work_kind=WorkKind.OTHER,
        authors=ps,
        author_families=fams,
        authors_truncated=truncated or "others" in names,
    )


# -- docs/research/11 section 1.3 --------------------------------------------------------------

NOTE11 = [
    # (a, b, rapidfuzz ratio measured in docs/research/11, expected level)
    (
        "BERT: Pre-training of Deep Bidirectional Transformers for Language Understanding",
        "{BERT}: Pre-Training of Deep Bidirectional Transformers for Language Understanding",
        100.0,
        "exact",
    ),
    ("Attention Is All You Need", "attention is all you need", 100.0, "exact"),
    ("A study of G{\\\"o}del's theorems", "A Study of G\u00f6del\u2019s Theorems", 100.0, "exact"),
    (
        "Deep residual learning for image recognition",
        "Identity mappings in deep residual networks",
        41.3793,
        "diff",
    ),
    (
        "Language Models are Few-Shot Learners",
        "Language models are unsupervised multitask learners",
        72.7273,
        "diff",
    ),
    (
        "Neural machine translation by jointly learning to align and translate",
        "Neural machine translation by jointly learning to align and translate (extended version)",
        89.0323,
        "similar",
    ),
    (
        "ImageNet classification with deep convolutional neural networks",
        "Erratum: ImageNet classification with deep convolutional neural networks",
        94.0299,
        "similar",
    ),
]


@pytest.mark.parametrize(("a", "b", "ratio", "level"), NOTE11)
def test_note11_comparator_table(a: str, b: str, ratio: float, level: str) -> None:
    ka = normalize_title(a, TitleSource.LATEX).key
    kb = normalize_title(b, TitleSource.LATEX).key
    va = WorkView(work_kind=WorkKind.OTHER, title_keys=(ka,))
    vb = WorkView(work_kind=WorkKind.OTHER, title_keys=(kb,))
    lvl, _, _, score = compare_title(va, vb, CFG)
    assert score == pytest.approx(round(ratio / 100, 6), abs=1e-6)
    assert lvl == level
    # never token_set_ratio: it scores the subset titles (rows 6-7) 100
    if level == "similar":
        assert fuzz.token_set_ratio(ka, kb) == 100.0


def test_gpt2_gpt3_titles_fall_below_title_floor() -> None:
    _, _, _, score = compare_title(
        tview("Language Models are Few-Shot Learners"),
        tview("Language models are unsupervised multitask learners"),
        CFG,
    )
    assert score is not None and 0.70 < score < CFG.title_floor


def test_title_levels_and_thresholds_are_inclusive() -> None:
    cfg = MatchingConfig(title_near=0.9, title_similar=0.8, title_floor=0.7)
    va = WorkView(work_kind=WorkKind.OTHER, title_keys=("abcdefghij",))
    vb = WorkView(work_kind=WorkKind.OTHER, title_keys=("abcdefghiX",))  # ratio 0.9 exactly
    assert compare_title(va, vb, cfg)[0] == "near"
    assert compare_title(va, va, cfg)[0] == "exact"
    assert compare_title(va, WorkView(work_kind=WorkKind.OTHER), cfg)[0] == "missing"


def test_title_maximized_over_record_variants() -> None:
    rec = provider_record(
        "datacite",
        "10.1000/a",
        title="Deep learning",
        subtitle="a survey of methods",
        alternate_titles=("Tiefes Lernen",),
        doi="10.1000/a",
    )
    rv = record_view(rec)
    assert rv.title_keys == ("deep learning", "deep learning a survey of methods", "tiefes lernen")
    lvl, left, right, score = compare_title(tview("Deep Learning: A Survey of Methods"), rv, CFG)
    assert (lvl, score, right) == ("exact", 1.0, "deep learning a survey of methods")
    assert left == "deep learning a survey of methods"


def test_provider_markup_and_stamps_in_titles() -> None:
    rec = provider_record(
        "crossref",
        "10.1000/b",
        title="RETRACTED: Synthesis of H<sub>2</sub>O &amp; more",
        doi="10.1000/b",
    )
    rv = record_view(rec)
    assert rv.title_keys == ("synthesis of h2o more",)
    assert rv.title_stamps == ("retracted",)


# -- authors -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("a", "b", "level"),
    [
        ("Vaswani, Ashish and Shazeer, Noam", "Vaswani, A. and Shazeer, N.", "all_family"),
        ("Müller, Hans and van Beethoven, Ludwig", "Mueller, H. and Beethoven, L.", "all_family"),
        ("Vaswani, Ashish and others", "Vaswani, A. and Shazeer, N. and Parmar, N.", "all_family"),
        ("Vaswani, Ashish and Shazeer, Noam", "Vaswani, A. and Shazeer, N. and Parmar, N.", "first_family"),
        ("Vaswani, Ashish and Parmar, Niki", "Shazeer, N. and Parmar, N.", "some_overlap"),
        ("Smith, J. and Lee, K.", "Wang, Y. and Cao, Z.", "none"),
        ("Zhang Wei", "Wei, Zhang", "all_family"),
    ],
)
def test_author_levels(a: str, b: str, level: str) -> None:
    assert compare_authors(aview(a), aview(b))[0] == level
    assert compare_authors(aview(b), aview(a))[0] == level  # symmetric


def test_author_missing_and_overlap_is_greedy() -> None:
    assert compare_authors(aview("Smith, J."), WorkView(work_kind=WorkKind.OTHER))[0] == "missing"
    a = aview("Smith, J. and Smith, K. and Lee, A.")
    b = aview("Smith, J. and Lee, A.")
    assert family_overlap(a.author_families, b.author_families) == 2


def test_first_author_similarity_with_a_first_author_without_family_keys() -> None:
    # A registry record can list a first author whose name yields no family key (for example a
    # given name only); the comparison must not fail on the empty key set.
    empty_first = WorkView(
        work_kind=WorkKind.JOURNAL_ARTICLE, author_families=(FamilyKeys(), FamilyKeys(("jonas",)))
    )
    named = WorkView(
        work_kind=WorkKind.JOURNAL_ARTICLE, author_families=(FamilyKeys(("smithe",)), FamilyKeys(("jonas",)))
    )
    assert first_author_similarity(named, empty_first) == 0.0
    assert first_author_similarity(empty_first, named) is None
    assert first_author_similarity(empty_first, empty_first) is None


def test_first_author_similarity() -> None:
    assert first_author_similarity(aview("Vaswani, A."), aview("Vaswani, Ashish")) == 1.0
    assert first_author_similarity(aview("Vaswani, A."), WorkView(work_kind=WorkKind.OTHER)) == 0.0
    assert first_author_similarity(WorkView(work_kind=WorkKind.OTHER), aview("Vaswani, A.")) is None
    s = first_author_similarity(aview("Vaswanii, A."), aview("Vaswani, A."))
    assert s is not None and 0.9 < s < 1.0


# -- year, venue, pages, identifier -----------------------------------------------------------


@pytest.mark.parametrize(
    ("a", "b", "level"),
    [
        ((2017,), (2017,), "exact"),
        ((2017,), (2016, 2018), "pm1"),
        ((2017,), (2025,), "diff"),
        ((2016,), (2016, 2017), "exact"),
    ],
)
def test_year_levels_use_the_year_set(a: tuple[int, ...], b: tuple[int, ...], level: str) -> None:
    va = WorkView(work_kind=WorkKind.OTHER, years=a)
    vb = WorkView(work_kind=WorkKind.OTHER, years=b)
    assert compare_year(va, vb)[0] == level
    assert compare_year(vb, va)[0] == level
    assert compare_year(va, WorkView(work_kind=WorkKind.OTHER))[0] == "missing"


def test_venue_levels() -> None:
    def v(text: str) -> WorkView:
        return WorkView(work_kind=WorkKind.OTHER, venue=normalize_venue(text, TitleSource.PLAIN))

    neurips = v("Advances in Neural Information Processing Systems")
    # One name's words inside the other's: without the packaged alias list this is no evidence
    # either way (the alias list makes the two NeurIPS names "same").
    assert compare_venue(neurips, v("Neural Information Processing Systems"))[0] == "uncertain"
    assert compare_venue(v("Physical Review"), v("Physical Review Letters"))[0] == "uncertain"
    assert compare_venue(v("Machine Learning"), v("Journal of Machine Learning Research"))[0] == "uncertain"
    assert compare_venue(neurips, v("Advances in Neural Information Processing Systems 30"))[0] == "same"
    assert compare_venue(neurips, v("Nature Machine Intelligence"))[0] == "diff"
    assert compare_venue(neurips, WorkView(work_kind=WorkKind.OTHER))[0] == "missing"
    # a short title of either side makes them equivalent (symmetric)
    pami = WorkView(
        work_kind=WorkKind.OTHER,
        venue=normalize_venue(
            "IEEE Transactions on Pattern Analysis and Machine Intelligence", TitleSource.PLAIN
        ),
        venue_short_titles=("IEEE Trans. Pattern Anal. Mach. Intell.",),
    )
    abbrev = v("IEEE Trans. Pattern Anal. Mach. Intell.")
    assert compare_venue(abbrev, pami)[0] == "same"
    assert compare_venue(pami, abbrev)[0] == "same"
    # a record whose short title is its own name (Crossref: Nature -> "Nature") is not
    # equivalent to every other venue
    nature = WorkView(
        work_kind=WorkKind.OTHER,
        venue=normalize_venue("Nature", TitleSource.PLAIN),
        venue_short_titles=("Nature",),
    )
    assert compare_venue(v("Science"), nature)[0] == "diff"
    assert compare_venue(nature, v("Science"))[0] == "diff"
    assert compare_venue(v("Nature"), nature)[0] == "same"


@pytest.mark.parametrize(
    ("a", "b", "level"),
    [
        ("5998--6008", "5998-6008", "same"),
        ("1425-37", "1425-1437", "same"),
        ("637", "637-641", "same"),
        ("637-641", "638-641", "diff"),
        ("637-641", "637-645", "diff"),
        ("e0123456", "e0123456", "same"),
        ("xii--xv", "xii-xv", "same"),
    ],
)
def test_pages_levels(a: str, b: str, level: str) -> None:
    va = WorkView(work_kind=WorkKind.OTHER, pages=parse_pages(a))
    vb = WorkView(work_kind=WorkKind.OTHER, pages=parse_pages(b))
    assert compare_pages(va, vb)[0] == level
    assert compare_pages(vb, va)[0] == level


def test_pages_missing_when_unparseable_or_absent() -> None:
    va = WorkView(work_kind=WorkKind.OTHER, pages=parse_pages("1-10"))
    assert compare_pages(va, WorkView(work_kind=WorkKind.OTHER))[0] == "missing"
    assert compare_pages(va, WorkView(work_kind=WorkKind.OTHER, pages=parse_pages("n/a")))[0] == "missing"


def test_identifier_same_includes_arxiv_doi_equivalence() -> None:
    assert identifier_key(IdentifierType.DOI, "10.48550/arxiv.1706.03762") == "arxiv:1706.03762"
    assert identifier_key(IdentifierType.DOI, "10.1109/cvpr.2016.90") == "doi:10.1109/cvpr.2016.90"
    a = WorkView(work_kind=WorkKind.OTHER, arxiv="1706.03762")
    b = WorkView(work_kind=WorkKind.OTHER, doi_readings=(("10.48550/arxiv.1706.03762",),))
    assert compare_identifier(a, b)[0] == "same"
    c = WorkView(work_kind=WorkKind.OTHER, doi_readings=(("10.1000/x",),))
    assert compare_identifier(a, c)[0] == "missing"  # a different identifier is not a weight


def test_compare_all_order_ids_and_weights() -> None:
    a = tview("Attention is all you need", years=(2017,))
    comps = compare_all(a, a, CFG)
    assert tuple(c.field for c in comps) == FIELD_ORDER
    assert all(c.comparator == COMPARATOR_IDS[c.field] for c in comps)
    by = {c.field: c for c in comps}
    assert by["title"].weight == 10814 and by["year"].weight == 4087
    assert by["venue"].weight == 0 and by["venue"].level == "missing"
    bad = MatchingConfig(weights={"title": {"exact": 1}})
    with pytest.raises(KeyError, match=r"matching\.weights\.year\.exact"):
        compare_all(a, a, bad)


# -- views ---------------------------------------------------------------------------------------


def test_entry_view_reads_fields_and_uncertainty() -> None:
    rec = entry(
        {
            "title": "Attention Is All You Need",
            "author": "Vaswani, Ashish and others",
            "journal": "arXiv preprint arXiv:1706.03762",
            "year": "2017",
            "pages": "1--15",
            "doi": "https://doi.org/10.48550/arXiv.1706.03762.",
        },
        field_uncertainty={
            "title": Uncertainty(confidence=Confidence.MEDIUM, reasons=("field_boundary_ambiguous",))
        },
    )
    ev = entry_view(rec, WorkKind.PREPRINT)
    assert ev.title_keys == ("attention is all you need",)
    assert ev.title_search == "Attention Is All You Need"
    assert ev.title_confidence is Confidence.MEDIUM
    assert ev.title_reasons == ("field_boundary_ambiguous",)
    assert ev.authors_truncated and len(ev.authors) == 1
    assert ev.years == (2017,)
    assert ev.dois == ("10.48550/arxiv.1706.03762",)
    assert ev.arxiv == "1706.03762"
    assert ev.id_keys == ("arxiv:1706.03762",)
    assert ev.pages is not None and ev.pages.first == "1"
    assert [i.type for i in view_identifiers(ev)] == [IdentifierType.ARXIV, IdentifierType.DOI]


def test_entry_view_doi_readings_from_alternatives() -> None:
    rec = entry(
        {"title": "X", "doi": "10.9999/does-notexist.xyz"},
        field_uncertainty={
            "doi": Uncertainty(
                confidence=Confidence.MEDIUM,
                reasons=("dehyphenation_ambiguous",),
                alternatives=(Alternative(reading="10.9999/doesnotexist.xyz"),),
            )
        },
    )
    ev = entry_view(rec, WorkKind.JOURNAL_ARTICLE)
    assert ev.doi_readings[0][0] == "10.9999/does-notexist.xyz"
    assert set(ev.dois) == {"10.9999/does-notexist.xyz", "10.9999/doesnotexist.xyz"}


def test_entry_view_without_structured_views_parses_fields() -> None:
    rec = entry({"title": "T", "author": "Doe, Jane", "year": "2019a"})
    rec = rec.model_copy(update={"authors": (), "issued": None})
    ev = entry_view(rec, WorkKind.OTHER)
    assert [p.family for p in ev.authors] == ["Doe"]
    assert ev.years == (2019,)


def test_record_view_year_set_and_fragment() -> None:
    rec = provider_record(
        "crossref",
        "10.1000/c",
        title="T",
        year=2017,
        years=(2016, 2017),
        doi="10.1000/c",
        flags=("fragment_or_container",),
    )
    rv = record_view(rec)
    assert rv.years == (2016, 2017)
    assert rv.is_fragment
    assert rv.cluster_keys == ("doi:10.1000/c",)


def test_entry_view_never_parses_unexpanded_raw_authors() -> None:
    """A raw author value is expanded before parsing; an unknown macro leaves the authors unknown
    instead of sending the macro name (or quote debris) to a registry as a surname."""
    from citeproof.core.matching.queries import search_surnames
    from citeproof.core.normalize.records import normalize_records
    from citeproof.formats.bibtex.reader import read_bib

    data = (
        b'@article{k, author = jsmith # " and Doe, Jane", title={Attention Is All You Need}, year={2017}}\n'
    )
    read = read_bib(data)
    normalized = normalize_records(read.records, [read.bib_file])[0]
    view = entry_view(normalized, WorkKind.JOURNAL_ARTICLE)
    assert view.authors == () and view.author_families == ()
    assert search_surnames(view) == ()
    # A record that was never normalized: the raw braced list is expanded, not read as a literal.
    raw = read_bib(b"@article{k, author = {Vaswani, Ashish and\n   Shazeer, Noam}, title={T}}\n").records[0]
    view = entry_view(raw, WorkKind.JOURNAL_ARTICLE)
    assert view.author_families == (FamilyKeys(("vaswani",)), FamilyKeys(("shazeer",)))
    assert not view.has_corporate_author
    undefined = read_bib(b"@article{k, author = jsmith, title={T}}\n").records[0]
    assert entry_view(undefined, WorkKind.JOURNAL_ARTICLE).authors == ()


# -- authors.unsplit_name@1 ----------------------------------------------------------------------


def _ev(author: str) -> WorkView:
    return entry_view(entry({"author": author, "title": "T"}), WorkKind.OTHER)


def _unsplit_record(*families: str) -> WorkView:
    from citeproof.core.normalize.names import person_from_parts

    people = tuple(p for p in (person_from_parts(None, f, name=f) for f in families) if p)
    return unsplit_name_view(provider_record("datacite", "d1", title="T", authors=people))


def test_a_registry_name_held_whole_in_the_family_part_matches_its_last_word() -> None:
    # DataCite ``familyName: "Ada Lovelace"`` with no given name
    rv = _unsplit_record("Ada Lovelace", "Charles Babbage")
    assert compare_authors(_ev("Lovelace, Ada and Babbage, Charles"), rv)[0] == "all_family"
    assert compare_authors(_ev("Lovelace, A. and others"), rv)[0] == "all_family"


def test_an_unsplit_registry_name_keeps_its_whole_key_first_and_other_names_still_differ() -> None:
    rv = _unsplit_record("Ada Lovelace")
    assert rv.author_families[0].primary == "adalovelace"
    assert compare_authors(_ev("Babbage, Charles"), rv)[0] == "none"


def test_matching_never_uses_the_unsplit_keys() -> None:
    from citeproof.core.normalize.names import person_from_parts

    people = tuple(p for p in (person_from_parts(None, "Ada Lovelace", name="Ada Lovelace"),) if p)
    rv = record_view(provider_record("datacite", "d1", title="T", authors=people))
    assert compare_authors(_ev("Lovelace, Ada"), rv)[0] == "none"


def test_an_entry_name_is_never_resplit() -> None:
    ev = _ev("Ada Lovelace")
    # the entry side keeps the keys of section 8.2 only: the primary key, and the swapped-order
    # key apart from it
    assert ev.author_families == (FamilyKeys(("lovelace",), ("ada",)),)
