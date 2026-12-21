# ruff: noqa: RUF001
"""Reading pasted numbered reference lists (IEEE, ACM, Vancouver, Springer, Elsevier, LNCS,
Nature, Science, PNAS, ACS, ...): the grammar rules that only a pasted numbered reference uses
(``numeric.plain_*``) and the self-consistency caps of
:mod:`citeproof.formats.reflist.numeric_caps`.

Every rule has a fixture it applies to and one it leaves alone. The grammar rules leave every
other input (PDF, .bbl, author-date lists) as it was: each is tested with the option off too."""

from __future__ import annotations

import pytest

from citeproof.core.refparse.detect import parse_reference
from citeproof.core.refparse.numeric import (
    NUMERIC_GRAMMARS,
    PlainText,
    _boundaries,
    _is_sentence_dot,
    _quoted_title,
    _segment_kind,
    _starts_field,
)
from citeproof.formats.reflist import read_reference_list
from citeproof.formats.reflist.caps import cap_reference
from citeproof.formats.reflist.numeric_caps import (
    NUMERIC_CAP_RULES,
    _comma_tail,
    _glued,
    _names_list_title,
    _title_is_name,
    _vancouver_start,
    numeric_caps,
)
from citeproof.model.enums import Confidence, ReadTier
from tests.unit.formats_reflist.helpers import words

# -- grammar rules (numeric.plain_*) -------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "word"),
    [
        ("Kernel tuning on AIX 5L. IBM J Res Dev", "5L."),  # a capital glued to a digit
        ("Turbulent flows. Part I. SIAM J Appl Math", "Part I."),  # a part number
        ("Collected papers. Volume B. Hogarth", "Volume B."),
    ],
)
def test_plain_letter_stop_ends_a_sentence_in_a_numbered_list_only(text: str, word: str) -> None:
    i = text.index(word) + len(word) - 1
    assert _is_sentence_dot(text, i, 0, numeric=True)
    assert not _is_sentence_dot(text, i, 0)  # PDF, .bbl, author-date: an initial as before


@pytest.mark.parametrize("text", ["Smith J. A. Brown. Title", "Reviewed by K. M. Oh. Hogarth"])
def test_plain_letter_stop_keeps_initials(text: str) -> None:
    for i, ch in enumerate(text):
        if ch == "." and i > 0 and text[i - 1].isupper() and (i < 2 or not text[i - 2].isalnum()):
            assert not _is_sentence_dot(text, i, 0, numeric=True), text[: i + 1]


def test_plain_no_place_starts_a_field() -> None:
    for text in ("n.p.: Hogarth; 1990.", "s.l.: s.n.; 1990.", "s. n.; 1990"):
        assert _starts_field(text, 0, comma=False, numeric=True)
        assert not _starts_field(text, 0, comma=False)
    assert not _starts_field("no place given", 0, comma=False, numeric=True)


def _ends(text: str, *, numeric: bool) -> list[str]:
    return [
        text[: b.title_end] for b in _boundaries(text, 0, len(text), "sentence", plain=True, numeric=numeric)
    ]


@pytest.mark.parametrize(
    ("text", "title"),
    [
        (
            "Deep residual networks in Proceedings of the IEEE Conference on Computer Vision, 2016",
            "Deep residual networks",
        ),
        (
            "Attention for sequence models in Advances in Neural Information Processing Systems 30",
            "Attention for sequence models",
        ),
        (
            "Graph matching in The Tenth International Conference on Learning Representations",
            "Graph matching",
        ),
        ("Graph matching in 2019 IEEE International Conference on Robotics", "Graph matching"),
        ("Graph matching in Proc. ICRA, 2019", "Graph matching"),
    ],
)
def test_plain_in_meeting_ends_the_title(text: str, title: str) -> None:
    assert title in _ends(text, numeric=True)
    assert title not in _ends(text, numeric=False)


@pytest.mark.parametrize(
    "text",
    [
        "Learning in the wild: field notes on teaching, 2019",
        "Bias in machine learning conference reviews, 2019",  # no meeting name after "in"
        "Advances in materials for hydrogen storage, 2019",
    ],
)
def test_plain_in_meeting_needs_a_meeting_name(text: str) -> None:
    assert _ends(text, numeric=True) == _ends(text, numeric=False)


def test_plain_semicolon_end_is_a_boundary_but_not_an_html_entity() -> None:
    text = "A survey of catalysis; American Chemical Society: Washington, 2010"
    assert "A survey of catalysis" in _ends(text, numeric=True)
    assert "A survey of catalysis" not in _ends(text, numeric=False)
    entity = "Salt &amp; Pepper noise removal; Hogarth, 2010"
    ends = _ends(entity, numeric=True)
    assert "Salt &amp" not in ends
    assert "Salt &amp; Pepper noise removal" in ends
    spaced = "Wind ; Rain and snow; Hogarth, 2010"  # a space before the mark: not a field end
    assert "Wind " not in _ends(spaced, numeric=True)


def test_plain_semicolon_end_leaves_both_readings_in_doubt() -> None:
    text = "6. J. Smith, A survey of catalysis; Monographs in Chemistry; American Chemical Society: Washington, 2010."
    p = parse_reference(text, "elsevier-num", plain=PlainText())
    f = p.field("title")
    assert f is not None
    assert f.value == "A survey of catalysis"
    assert f.uncertainty.confidence is Confidence.LOW
    p_pdf = parse_reference(text, "elsevier-num")
    f_pdf = p_pdf.field("title")
    assert f_pdf is not None and f_pdf.value != "A survey of catalysis"


@pytest.mark.parametrize(
    ("segment", "kind"),
    [
        ("(2025).", ("start", 0, -1)),  # a year alone after the title
        ("2022. p. 1–5", ("start", 1, -1)),  # a chapter's page note after the publisher
    ],
)
def test_plain_locator_start_year_segments(segment: str, kind: tuple[str, int, int]) -> None:
    assert _segment_kind(segment, 0, len(segment), numeric=True) == kind
    assert _segment_kind(segment, 0, len(segment)) != kind


def test_plain_locator_start_article_number() -> None:
    seg = "A60 (2013)."
    k_numeric = _segment_kind(seg, 0, len(seg), numeric=True)
    assert k_numeric is not None and k_numeric[0] == "start"
    k_pdf = _segment_kind(seg, 0, len(seg))
    assert k_pdf is None or k_pdf[0] != "start"
    word = "Acknowledgements (2013)."  # a word, not an article number
    assert _segment_kind(word, 0, len(word), numeric=True) == _segment_kind(word, 0, len(word))


def test_plain_quoted_in_ends_a_quoted_title() -> None:
    g = NUMERIC_GRAMMARS["ieee"]
    text = '"Deep residual networks" in Advances in Neural Information Processing Systems, 2016, pp. 1–9.'
    r = _quoted_title(text, 0, g, numeric=True)
    assert r is not None and r.field is not None
    assert r.field.value == "Deep residual networks"
    r_pdf = _quoted_title(text, 0, g)
    assert r_pdf is None or r_pdf.field is None or r_pdf.field.value != "Deep residual networks"
    # a quotation inside a title still goes on: lower-case words after "in"
    inner = '"Losers" in waiting: the politics of loss. Hogarth, 2016.'
    r_inner = _quoted_title(inner, 0, g, numeric=True)
    assert r_inner is None or r_inner.title is None or r_inner.field.value != "Losers"


def test_numbered_list_with_article_numbers_reads_the_title() -> None:
    text = (
        "1. J. Smith, Dark matter halos of dwarf galaxies. A&A 554, A60 (2013).\n"
        "2. K. Brown, Stellar winds in binaries. Astrophys. J. 818, 28 (2016).\n"
        "3. L. Green, Cold gas in clusters. Mon. Not. R. Astron. Soc. 4, 1–9 (2019).\n"
    )
    r = read_reference_list(text, words=words())
    first = r.entries[0]
    f = first.parsed.field("title")
    assert f is not None and f.value == "Dark matter halos of dwarf galaxies"


# -- caps (numeric_caps) ---------------------------------------------------------------------------


def _caps(style: str, text: str) -> list[str]:
    p = parse_reference(text, style, plain=PlainText())
    return [reason for reason, _ in numeric_caps(p, text)]


CAPPED: list[tuple[str, str, str]] = [
    # (reason, style, text)
    (
        "title_starts_with_name",
        "ieee",
        "[1] M. Oh, K.M Die Notwendigkeit der Dinge, Z. Phil., vol. 3, pp. 1–9, 2001.",
    ),
    (
        "title_starts_with_name",
        "vancouver",
        "1. Smith J, eds: Nouvelles études sur les ponts. Paris: Hogarth; 2001.",
    ),
    (
        "title_starts_with_name",
        "vancouver",
        "1. Smith J. Van den Berghe G, Verbruggen SCAT. Early feeding in children. Lancet. 2001;3:1-9.",
    ),
    (
        "title_starts_with_name",
        "ieee",
        "[1] J. Smith, DE SOUSA, J.R., DE SOUZA, J. Spin waves in magnets, Phys. Rev., vol. 3, pp. 1–9, 2001.",
    ),
    (
        "title_starts_with_name",
        "ieee",
        "[1] J. Smith, Emiliano and ROSS, Gordon. Copyright in the cloud, Phys. Rev., vol. 3, pp. 1–9, 2001.",
    ),
    (
        "title_starts_with_name",
        "ieee",
        "[1] J. Smith, karim .: Correction to spin waves, Phys. Rev., vol. 3, pp. 1–9, 2001.",
    ),
    ("title_starts_with_name", "vancouver", "1. Smith J. J, The philosophies of science. Hogarth; 2001."),
    (
        "author_list_shape_irregular",
        "ieee",
        "[1] M. MaxAdorno and K. Brown, Spin waves in magnets, Phys. Rev., vol. 3, pp. 1–9, 2001.",
    ),
    (
        "author_list_shape_irregular",
        "lncs",
        "1. Yue Wu, Dexter A.: Spin waves in magnets. Phys. Rev. 3, 1–9 (2001)",
    ),
    (
        "author_list_shape_irregular",
        "ieee",
        "[1] Calabrese, Andrea, Morphophonological rules of Italian, Phys. Rev., vol. 3, pp. 1–9, 2001.",
    ),
    ("title_tail_ambiguous", "vancouver", "1. Smith J. Oh M-hwan. Angew Chem. 2001;31:1-9."),
    (
        "title_tail_ambiguous",
        "ieee",
        "[1] J. Smith, ‘I’m not responsible for this!’. Phys. Rev., vol. 3, pp. 1–9, 2001.",
    ),
    ("title_tail_ambiguous", "vancouver", "1. Lemny S. Anouchka Vasak, 1797. Rev Hist. 2022;5:1-9."),
    (
        "title_tail_ambiguous",
        "vancouver",
        "1. Smith J. Open access books, Open Book Publishers. Hogarth; 2001.",
    ),
    ("title_tail_ambiguous", "vancouver", "1. Smith J. Chemistry of carbenes, PhD thesis. Hogarth; 2001."),
    ("title_tail_ambiguous", "vancouver", "1. Smith J. Chemistry of carbenes, Angew. Chem. 2001;31:1-9."),
    (
        "title_contains_venue",
        "vancouver",
        "1. Smith J. Objekt-Orientiertheit in der Praxis, vol. 14. Hogarth; 2001.",
    ),
    (
        "title_contains_venue",
        "ieee",
        "[1] J. Smith, Robot soccer at Osaka University “Trackies 2001.” In Lecture Notes in Computer "
        "Science, vol. 3, pp. 1–9, 2001.",
    ),
]

CLEAN: list[tuple[str, str]] = [
    ("vancouver", "1. Smith J. Vitamin D. Early feeding in children. Lancet. 2001;3:1-9."),
    ("vancouver", "1. Smith J. Deep Learning. Angew Chem. 2001;31:1-9."),
    ("vancouver", "1. Smith J. DSS, Economic outlook. Hogarth; 2001."),
    ("vancouver", "1. Smith J. Chemistry of carbenes, in particular. Angew Chem. 2001;31:1-9."),
    ("vancouver", "1. Smith J, Brown K. Kernel tuning on AIX 5L. IBM J Res Dev. 2004;4:1-9."),
    ("ieee", "[1] M. MacDonald and K. Brown, Spin waves in magnets, Phys. Rev., vol. 3, pp. 1–9, 2001."),
    ("ieee", '[1] J. Smith, "I’m not responsible for this!" Phys. Rev., vol. 3, pp. 1–9, 2001.'),
    ("lncs", "1. Wu, Y., Dexter, A.: Spin waves in magnets. Phys. Rev. 3, 1–9 (2001)"),
]


@pytest.mark.parametrize(("reason", "style", "text"), CAPPED)
def test_numeric_cap_fires(reason: str, style: str, text: str) -> None:
    assert reason in _caps(style, text)


@pytest.mark.parametrize(("style", "text"), CLEAN)
def test_numeric_caps_leave_clean_readings_alone(style: str, text: str) -> None:
    assert _caps(style, text) == []


@pytest.mark.parametrize(("reason", "style", "text"), CAPPED)
def test_numeric_caps_only_lower(reason: str, style: str, text: str) -> None:
    p = parse_reference(text, style, plain=PlainText())
    capped, reasons = cap_reference(p, text)
    assert reason in reasons
    before = {f.name: f for f in p.fields}
    for f in capped.fields:
        b = before[f.name]
        assert f.value == b.value and f.span == b.span
        assert f.uncertainty.confidence.rank <= b.uncertainty.confidence.rank


def test_numeric_caps_skip_author_date_readings() -> None:
    text = "Smith, J. (2001). J, The philosophies of science. Hogarth."
    p = parse_reference(text, "apa", plain=PlainText())
    assert p.family != "numeric"
    assert numeric_caps(p, text) == []


def test_numeric_cap_rule_ids_are_documented() -> None:
    import citeproof.formats.reflist.numeric_caps as mod

    doc = mod.__doc__ or ""
    for rule in NUMERIC_CAP_RULES:
        assert rule in doc, rule
    assert len(set(NUMERIC_CAP_RULES)) == len(NUMERIC_CAP_RULES)


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Van den Berghe G, Verbruggen SCAT. Early", True),
        ("don M. Commensal bacteria", True),
        ("Ngomo A-CN. Enhancing linked data", True),
        ("Oh M-hwan", True),
        ("Vitamin D. Early feeding", False),
        ("Hepatitis B, a review", False),
        ("World War II. A history", False),
        ("Smith J2. Something", False),
    ],
)
def test_vancouver_start(title: str, expected: bool) -> None:
    assert _vancouver_start(title) is expected


@pytest.mark.parametrize(
    ("word", "expected"),
    [
        ("MaxAdorno", True),
        ("DanielHarris", True),
        ("WSchmid", True),
        ("Henriettede", False),
        ("HenrietteD", True),
        ("MacDonald", False),
        ("VanDyke", False),
        ("DeAngelis", False),
        ("O'Brien", False),
        ("Smith", False),
    ],
)
def test_glued_names(word: str, expected: bool) -> None:
    assert _glued(word) is expected


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Zi -Wei Ye, Sin-Yee Fung, Kin Chan, and Dong-Yan Jin", True),
        ("Chet Hopp; Felix Halpaap; Anna Berg", True),
        ("Rivers, Lakes and Seas", False),  # one comma
        ("Rivers, Lakes, and the Seas of Europe", False),  # function words
        ("Ships, Ports, and Trade in 1800", False),  # digits
        ("Ships, ports, and trade routes", False),  # mostly lower case
    ],
)
def test_names_list_title(title: str, expected: bool) -> None:
    assert _names_list_title(title) is expected


@pytest.mark.parametrize(
    ("title", "expected"),
    [("Oh M-hwan", True), ("J", True), ("C P", True), ("Editorial", False), ("Deep Learning", False)],
)
def test_title_is_name(title: str, expected: bool) -> None:
    assert _title_is_name(title) is expected


@pytest.mark.parametrize(
    ("title", "after", "expected"),
    [
        ("Chemistry, Angew", ". Inform. 31, 1–9", True),
        ("Histoire, Revue", ", 26, 1–9", True),
        ("Open access, Open Book Publishers", ". 2001.", True),
        ("Carbenes, PhD thesis", ". Hogarth, 2001.", True),
        ("Carbenes, Nondeterminism", ". In: Proceedings of the Logic Meeting, 2001.", False),
        ("Carbenes, in particular", ". Angew. Chem. 31", False),
        ("Carbenes", ". Angew. Chem. 31", False),
    ],
)
def test_comma_tail(title: str, after: str, expected: bool) -> None:
    text = title + after
    assert _comma_tail(title, text, len(title)) is expected


def test_capped_title_makes_the_entry_unreadable_or_identifier_only() -> None:
    text = (
        "1. Smith J. Oh M-hwan. Angew Chem. 2001;31:1-9.\n"
        "2. Brown K. Spin waves in magnets. Phys Rev. 2002;3:1-9.\n"
        "3. Green L. Cold gas in clusters. Astrophys J. 2003;4:1-9.\n"
    )
    r = read_reference_list(text, words=words())
    assert r.entries[0].tier is not ReadTier.READABLE
    assert r.entries[1].tier is ReadTier.READABLE
