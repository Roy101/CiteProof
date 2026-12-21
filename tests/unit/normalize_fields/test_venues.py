"""Venue normalization and equivalence (VERIFICATION_PROTOCOL.md section 8.3) on synthetic lists.

The vendored lists are covered by ``test_venue_data.py``.
"""

from __future__ import annotations

import pytest

from citeproof.core.normalize import venues
from citeproof.core.normalize.titles import TitleSource

JABREF = """"Physical Review Letters","Phys. Rev. Lett.","PRL"
"Journal of Machine Learning Research","J. Mach. Learn. Res."

"Journal of Physics A","J. Phys. A"
"Journal of Physics B","J. Phys. B"
"Half row"
"""

MEDLINE = """--------------------------------------------------------
JrId: 1
JournalTitle: Nature
MedAbbr: Nature
ISSN (Print): 0028-0836
ISSN (Online): 1476-4687
IsoAbbr: Nature
NlmId: 0410462
--------------------------------------------------------
JrId: 2
JournalTitle: The New England journal of medicine
MedAbbr: N Engl J Med
ISSN (Print): 0028-4793
ISSN (Online): 1533-4406
IsoAbbr: N. Engl. J. Med.
NlmId: 0255562
--------------------------------------------------------
JrId: 3
JournalTitle: Without abbreviation
MedAbbr:
IsoAbbr:
NlmId: 1
"""

ALIASES = """
[[venue]]
names = ["International Conference on Machine Learning", "ICML"]

[[venue]]
names = ["Only one name"]
"""


@pytest.fixture(scope="module")
def index() -> venues.VenueIndex:
    rows = (
        *venues.parse_jabref_csv(JABREF, "jabref.csv"),
        *venues.parse_medline(MEDLINE, "medline.txt"),
        *venues.parse_aliases(ALIASES, "aliases.toml"),
    )
    return venues.VenueIndex.build(rows)


# -- parsing --------------------------------------------------------------------------------


def test_parse_jabref_csv() -> None:
    rows = venues.parse_jabref_csv(JABREF, "jabref.csv")
    assert [r.full for r in rows] == [
        "Physical Review Letters",
        "Journal of Machine Learning Research",
        "Journal of Physics A",
        "Journal of Physics B",
    ]
    assert rows[0].abbreviations == ("Phys. Rev. Lett.", "PRL")
    assert rows[0].source == "jabref.csv"


def test_parse_medline() -> None:
    rows = venues.parse_medline(MEDLINE, "medline.txt")
    assert len(rows) == 2  # the record without abbreviations is skipped
    nejm = rows[1]
    assert nejm.full == "The New England journal of medicine"
    assert nejm.abbreviations == ("N. Engl. J. Med.", "N Engl J Med")
    assert nejm.issns == ("0028-4793", "1533-4406")


def test_parse_aliases_and_manifest() -> None:
    rows = venues.parse_aliases(ALIASES, "aliases.toml")
    assert len(rows) == 1 and rows[0].abbreviations == ("ICML",)
    manifest = venues.parse_sources_manifest(
        """
[[file]]
path = "b.csv"
format = "jabref-csv"
source = "s"
url = "u"
license = "CC0-1.0"
retrieved = "2026-12-12"
bytes = 3
sha256 = "x"

[[file]]
path = "a.toml"
format = "aliases-toml"
source = "s"
url = "u"
license = "MIT"
retrieved = "2026-12-12"
bytes = 1
sha256 = "y"
upstream_revision = "abc"
note = "n"
"""
    )
    assert [f.path for f in manifest] == ["a.toml", "b.csv"]
    assert manifest[0].upstream_revision == "abc" and manifest[1].upstream_revision is None
    idx = venues.VenueIndex.from_files(manifest, {"a.toml": ALIASES, "b.csv": JABREF})
    assert idx.sources == ("a.toml", "b.csv")
    with pytest.raises(KeyError):
        venues.VenueIndex.from_files(manifest, {"a.toml": ALIASES})
    bad = (venues.SourceFile("c", "xml", "", "", "", "", "", 0),)
    with pytest.raises(ValueError, match="unknown venue list format"):
        venues.VenueIndex.from_files(bad, {"c": ""})


# -- normalization --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "key", "core"),
    [
        (
            "Proceedings of the 37th International Conference on Machine Learning",
            "proceedings of the 37th international conference on machine learning",
            ("machine", "learning"),
        ),
        (
            "Proc. of the Twenty-First Annual Conference on Learning Theory, COLT '08",
            "proc of the twenty first annual conference on learning theory colt 08",
            ("learning", "theory", "colt"),
        ),
        (
            "The Thirty-Fourth AAAI Conference on Artificial Intelligence 2020",
            None,
            ("aaai", "artificial", "intelligence"),
        ),
        ("Journal of the {ACM}", "journal of the acm", ("journal", "acm")),
        (
            "Advances in Neural Information Processing Systems",
            None,
            ("advances", "neural", "information", "processing", "systems"),
        ),
        ("2nd Workshop on Fiftieth Things", None, ("workshop", "things")),
        ("", "", ()),
    ],
)
def test_normalize_venue(raw: str, key: str | None, core: tuple[str, ...]) -> None:
    result = venues.normalize_venue(raw)
    if key is not None:
        assert result.key == key
    assert result.core == core
    assert result.transforms[-1] == venues.VENUE


def test_acronyms_and_provider_markup() -> None:
    v = venues.normalize_venue("IEEE Conference on Computer Vision and Pattern Recognition (CVPR 2019)")
    assert v.acronyms == ("cvpr",)
    assert venues.normalize_venue("Foo (Bar Baz)").acronyms == ()
    markup = venues.normalize_venue("Journal of <i>Physics</i> &amp; Chemistry", TitleSource.MARKUP)
    assert markup.key == "journal of physics chemistry"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("arXiv preprint arXiv:1706.03762", True),
        ("ArXiv", True),
        ("CoRR", True),
        ("bioRxiv", True),
        ("medRxiv", True),
        ("SSRN Electronic Journal", True),
        ("Research Square", True),
        ("TechRxiv", True),
        ("ChemRxiv", True),
        ("OSF Preprints", True),
        ("Preprints.org", True),
        ("Corrosion Science", False),
        ("Nature", False),
        ("Journal of arXiv studies", False),
    ],
)
def test_preprint_venues(raw: str, expected: bool) -> None:
    assert venues.is_preprint_venue(raw) is expected
    assert venues.normalize_venue(raw).is_preprint is expected


# -- equivalence ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("a", "b", "via"),
    [
        ("Nature", "{N}ature", "key"),
        ("Physical Review Letters", "Phys. Rev. Lett.", "abbreviation"),
        ("Phys Rev Lett", "PRL", "abbreviation"),  # two abbreviations of one row
        ("The New England Journal of Medicine", "N Engl J Med", "abbreviation"),
        ("ICML", "International Conference on Machine Learning", "abbreviation"),
        (
            "Proc. of the 37th International Conference on Machine Learning",
            "International Conference on Machine Learning",
            "core_equal",
        ),
        (
            "Proceedings of the 2019 Conference on Learning Theory",
            "Conference on Learning Theory (COLT)",
            "core_equal",
        ),
        (
            "Proceedings of the IEEE Conference on Computer Vision and Pattern Recognition (CVPR)",
            "CVPR",
            "acronym",
        ),
        ("CVPR '19", "IEEE Conference on Computer Vision and Pattern Recognition (CVPR)", "acronym"),
    ],
)
def test_equivalent(index: venues.VenueIndex, a: str, b: str, via: str) -> None:
    result = venues.venues_equivalent(a, b, index=index)
    assert result.equivalent and result.via == via
    assert result.comparator == venues.EQUIVALENCE
    reverse = venues.venues_equivalent(b, a, index=index)
    assert reverse.equivalent and reverse.via == via


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Nature", "Science"),
        ("J. Phys. A", "J. Phys. B"),
        ("Journal of Physics A", "J. Phys. B"),  # different rows: never transitive
        ("Learning", "International Conference on Learning Representations"),  # smaller core < 2 tokens
        ("Pattern Recognition", "CVPR"),
        ("", "Nature"),
        ("", ""),
    ],
)
def test_not_equivalent(index: venues.VenueIndex, a: str, b: str) -> None:
    assert not venues.venues_equivalent(a, b, index=index).equivalent


def test_short_container_titles() -> None:
    result = venues.venues_equivalent(
        "Nat. Mach. Intell.", "Nature Machine Intelligence", short_titles=["Nat Mach Intell"]
    )
    assert result.equivalent and result.via == "abbreviation"
    assert not venues.venues_equivalent("Nat. Mach. Intell.", "Nature Machine Intelligence").equivalent


def test_record_short_title_equal_to_its_own_venue_proves_nothing() -> None:
    # Crossref lists "Nature" as a short container title of Nature; that must not make
    # every other venue an abbreviation of it.
    assert not venues.venues_equivalent("Science", "Nature", short_titles=["Nature"]).equivalent
    assert venues.venues_equivalent("Nature", "Nature", short_titles=["Nature"]).equivalent


def test_equal_single_token_cores_are_equivalent() -> None:
    result = venues.venues_equivalent("Lancet", "The Lancet")
    assert result.equivalent and result.via == "core_equal"
    assert not venues.venues_equivalent("Nature", "Nature Communications").equivalent


@pytest.mark.parametrize(
    ("a", "b"),
    [
        # A live CP-CONS-007 finding called these one venue written two ways.
        ("Journal of Machine Learning Research", "Machine Learning"),
        ("Physical Review", "Physical Review Letters"),
        # The Springer journal and the ICML proceedings share every core word.
        ("Machine Learning", "Proceedings of the 32nd International Conference on Machine Learning"),
    ],
)
def test_word_subset_is_not_equivalence(index: venues.VenueIndex, a: str, b: str) -> None:
    assert not venues.venues_equivalent(a, b, index=index).equivalent
    assert not venues.venues_equivalent(b, a, index=index).equivalent
    assert venues.venues_core_subset(a, b) and venues.venues_core_subset(b, a)


def test_volume_number_of_a_series_is_not_part_of_the_name() -> None:
    a, b = (
        "Advances in Neural Information Processing Systems",
        "Advances in Neural Information Processing Systems 30",
    )
    assert venues.venues_equivalent(a, b).via == "core_equal"
    assert not venues.venues_core_subset(a, b)
    assert not venues.venues_core_subset("Nature", "Science")


def test_index_lookups(index: venues.VenueIndex) -> None:
    assert index.abbreviations_of("Physical Review Letters") == ("PRL", "Phys. Rev. Lett.")
    assert index.full_titles_of("Phys. Rev. Lett.") == ("Physical Review Letters",)
    assert index.is_known_abbreviation("N. Engl. J. Med.")
    assert not index.is_known_abbreviation("Nature Physics")
    assert index.titles_for_issn("1476-4687") == ("Nature",)
    assert index.rows_for("unknown journal") == ()
    assert not index.share_row("missing", "nature")


def test_normalized_values_are_accepted() -> None:
    a = venues.normalize_venue("Physical Review Letters")
    b = venues.normalize_venue("PRL")
    assert not venues.venues_equivalent(a, b).equivalent  # no index, no short titles


# -- LTWA / ISO 4 ---------------------------------------------------------------------------

# Format as published by the ISSN centre (docs/research/11 section 4): ';'-separated, quoted,
# 'n.a.' = not abbreviated, prefix entries end in '-'.
LTWA = """﻿"WORDS";"ABBREVIATIONS";"LANGUAGES"
"journal";"J.";"eng"
"physic-";"phys.";"eng"
"physics";"phys.";"eng"
"review";"rev.";"eng"
"letter-";"lett.";"eng"
"medicine";"med.";"eng"
"medic-";"med.";"eng"
"england";"n.a.";"eng"
"new";"n.a.";"eng"
"-ology";"-ol.";"eng"
"internation-";"int.";"eng"
"internation-";"intl.";"eng"
"bad row"
"""


def test_parse_ltwa() -> None:
    table = venues.parse_ltwa(LTWA)
    assert table.abbreviate_word("Journal") == "J."
    assert table.abbreviate_word("Physical") == "phys."
    assert table.abbreviate_word("Letters") == "lett."
    assert table.abbreviate_word("England") is None
    assert table.abbreviate_word("International") == "int."  # first occurrence wins
    assert table.abbreviate_word("Biology") == "-ol."
    assert table.abbreviate_word("Nature") is None


def test_iso4_abbreviate() -> None:
    table = venues.parse_ltwa(LTWA)
    assert venues.iso4_abbreviate("Physical Review Letters", table) == "Phys. Rev. Lett."
    assert venues.iso4_abbreviate("The New England Journal of Medicine", table) == "New England J. Med."
    assert venues.iso4_abbreviate("Nature", table) == "Nature"  # single words are never abbreviated
    assert venues.iso4_abbreviate("Journal", table) == "Journal"


def test_series_name_before_a_volume_number_is_looked_up_in_the_packaged_list() -> None:
    # D-dev-005 (kupfer): DBLP's NeurIPS 2020 booktitle against OpenAlex's source name
    from importlib.resources import files

    text = files("citeproof.data").joinpath("venues/aliases.toml").read_text(encoding="utf-8")
    packaged = venues.VenueIndex.build(venues.parse_aliases(text, "aliases.toml"))
    booktitle = (
        "Advances in Neural Information Processing Systems 33: Annual Conference on Neural "
        "Information Processing Systems 2020, NeurIPS 2020, December 6-12, 2020, virtual"
    )
    found = venues.venues_equivalent(booktitle, "Neural Information Processing Systems", index=packaged)
    assert found.equivalent and found.via == "abbreviation"
    # a head the list does not name stays different, and shared words never count
    assert not venues.venues_equivalent(
        "Proceedings of the 32nd International Conference on Machine Learning 2015",
        "Machine Learning",
        index=packaged,
    ).equivalent
    assert not venues.venues_equivalent(booktitle, "Neural Computation", index=packaged).equivalent


@pytest.mark.parametrize(
    ("booktitle", "record"),
    [
        (
            "Forty-first International Conference on Machine Learning, ICML 2024, Vienna, Austria",
            "International Conference on Machine Learning",
        ),
        (
            "COLT 2013 - The 26th Annual Conference on Learning Theory, June 12-14, 2013",
            "Conference on Learning Theory",
        ),
        (
            "29th USENIX Security Symposium, USENIX Security 2020, August 12-14, 2020",
            "USENIX Security Symposium",
        ),
        (
            "Advances in Neural Information Processing Systems 36: Annual Conference on Neural "
            "Information Processing Systems 2023, NeurIPS 2023",
            "Advances in Neural Information Processing Systems 36",
        ),
    ],
)
def test_the_event_name_a_booktitle_starts_with_is_the_venue(booktitle: str, record: str) -> None:
    # dev and validation DBLP booktitles against the OpenAlex and Crossref venue names
    assert venues.venues_equivalent(booktitle, record).via == "event_head"
    assert venues.venues_equivalent(record, booktitle).via == "event_head"


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Biochimica et Biophysica Acta: Molecular Basis of Disease", "Biochimica et Biophysica Acta"),
        ("Proceedings of the 2019 Workshop on Machine Learning, co-located with ICML", "Machine Learning"),
        ("Proceedings of the 32nd International Conference on Machine Learning, Lille", "Machine Learning"),
    ],
)
def test_a_journal_subtitle_or_another_event_is_not_cut_away(a: str, b: str) -> None:
    assert not venues.venues_equivalent(a, b).equivalent


def test_a_series_short_title_written_as_proceedings_is_equivalent() -> None:
    # luengo2004yngr (validation): LNCS 3036 chapter cited with booktitle "Proceedings of the
    # Lecture Notes in Computer Science"; the series is among the record's short titles
    found = venues.venues_equivalent(
        "Proceedings of the Lecture Notes in Computer Science",
        "Computational Science - ICCS 2004",
        short_titles=("Lecture Notes in Computer Science",),
    )
    assert found.equivalent and found.via == "abbreviation"
    assert not venues.venues_equivalent(
        "Lecture Notes in Social Networks",
        "Product-Focused Software Process Improvement",
        short_titles=("Lecture Notes in Business Information Processing",),
    ).equivalent


@pytest.mark.parametrize(
    ("venue", "expected"),
    [
        ("Preprint, ArXiv", True),
        ("Preprint, bioRxiv", True),
        ("Preprint, Research Square", True),
        ("Preprint", True),
        ("ArXiv", True),
        ("Preprint, Journal of Fluvial Dynamics", False),
        ("Preprints and Reprints Quarterly", False),
        ("Journal of Fluvial Dynamics", False),
    ],
)
def test_a_leading_preprint_word_marks_a_preprint_venue(venue: str, expected: bool) -> None:
    assert venues.is_preprint_venue(venue, TitleSource.PLAIN) is expected
