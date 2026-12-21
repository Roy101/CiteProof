# The typographic quotes and dashes of the styles are part of the fixtures.
"""Two references run together are never read as one reference, in any style.

A reference that lost its number, a missing blank line, two references on one line or a manual
line break inside a document paragraph all make one candidate hold two references. Whatever
the style and whichever of the two prints the DOI, the candidate must never be ``readable``
(its identity fields would be the first reference's, its DOI possibly the second's: an
accusation of the first or a wrong correction). Also: damaged text and identifiers, and the
reader's running time on hostile input.
"""

from __future__ import annotations

import re
import time

import pytest

from citeproof.formats.reflist import read_reference_list
from citeproof.formats.reflist.gate import merged_suspected, second_reference_opening
from citeproof.formats.reflist.normalize import normalize_list
from citeproof.formats.reflist.split import holds_two_references, opens_like_reference, split_list
from citeproof.model.enums import Confidence, ReadTier
from tests.unit.formats_reflist.helpers import words
from tests.unit.formats_reflist.styles import STYLES

_LABEL_RE = re.compile(r"^\s*(?:\[\d+\]|\d+\.)\s*")


def _bodies(style: str) -> list[str]:
    return [_LABEL_RE.sub("", r) for r in STYLES[style]]


def _layouts(parts: list[str]) -> dict[str, str]:
    return {
        "one-line": "\n".join(parts),
        "blank": "\n\n".join(parts),
        "numbered": "\n".join(f"{k + 1}. {p}" for k, p in enumerate(parts)),
        "bracket": "\n".join(f"[{k + 1}] {p}" for k, p in enumerate(parts)),
    }


def _merged_lists(style: str, swap: bool) -> list[tuple[str, str, str, str]]:
    refs = _bodies(style)
    if swap:  # the second reference prints the DOI: glue it after one that does not
        refs = [refs[1], refs[0], refs[2], refs[3]]
    out = []
    for i in range(len(refs) - 1):
        for glue in (" ", "\n"):
            merged = refs[i] + glue + refs[i + 1]
            parts = [*refs[:i], merged, *refs[i + 2 :]]
            for layout, text in _layouts(parts).items():
                if glue == "\n" and layout == "one-line":
                    continue  # that is the unmerged list
                out.append((layout, refs[i], refs[i + 1], text + "\n"))
    return out


def _flat(text: str) -> str:
    return " ".join(text.split())


@pytest.mark.parametrize("swap", [False, True], ids=["doi-first", "doi-on-swallowed"])
@pytest.mark.parametrize("style", sorted(STYLES))
def test_two_references_run_together_are_never_readable(style: str, swap: bool) -> None:
    for layout, first, second, text in _merged_lists(style, swap):
        reading = read_reference_list(text, words=words())
        for e in reading.entries:
            raw = _flat(e.raw_text)
            if _flat(first)[:30] in raw and _flat(second)[:30] in raw:
                assert e.tier is not ReadTier.READABLE, (style, layout, e.raw_text, e.reasons)
                assert not e.identity_fields_high
                assert e.tier is not ReadTier.IDENTIFIER_ONLY, (style, layout, e.raw_text)


@pytest.mark.parametrize(
    "opening",
    [
        "Albrecht, K., & Moreno, P. (2019). T.",  # several authors with initials (APA)
        "Albrecht, K. and Moreno, P. (2019) T.",  # Harvard
        "Albrecht, Karin, and Pablo Moreno. 2019. T.",  # Chicago, MLA: full given names
        "Brennan LT, Ochoa R. Thermal.",  # Vancouver
        "Brennan LT, Ochoa R (2020) Thermal.",  # Springer
        "L. T. Brennan, R. Ochoa, and H. Sato, “Thermal",  # IEEE
        "Laura T. Brennan, Rosa Ochoa, and Hiro Sato. 2020. Thermal",  # ACM
        "World Health Organization. (2019). Global",  # an organisation
    ],
)
def test_a_second_opening_of_any_style_is_recognised(opening: str) -> None:
    assert opens_like_reference(opening)


@pytest.mark.parametrize(
    "inside",
    [
        "Physical Review C 97, 3 (2018), 034613.",  # a journal and its volume
        "Preprint, 2014. https://doi.org/10.48550/arxiv.1401.1530.",  # a genre and a year
        "GESIS Data Archive, 2006, https://doi.org/10.4232/1.4330.",  # a publisher and a year
        "Journal Name (2016). https://doi.org/10.1/x",  # a venue and a year
        "In Proceedings of the International Conference, 2013. ACM, 60-73.",
    ],
)
def test_venues_and_publishers_are_not_openings(inside: str) -> None:
    assert not opens_like_reference(inside)


def test_the_second_opening_check_ignores_names_inside_a_title() -> None:
    text = (
        "Smith, J. (2020). Reading the classics. Kaspi, A. (1831). Introduction to world history, "
        "edited again. Educar em Revista, 34(7), 20-31."
    )
    start = text.index("Kaspi")
    assert second_reference_opening(text) == start  # a whole reference after a whole reference
    # the same text when the grammar read the title up to "edited again": inside the title
    assert second_reference_opening(text, text.index("Educar") - 2) is None


def test_a_single_reference_has_no_second_opening() -> None:
    for refs in STYLES.values():
        for ref in refs:
            body = _LABEL_RE.sub("", ref)
            assert second_reference_opening(body) is None, body
            assert not merged_suspected(body, float(len(body)), author_date=True)


def test_a_harvard_reference_with_one_name_and_a_bracketed_year_is_a_second_opening() -> None:
    # two Harvard references on one line; the second has one family name before its year
    text = (
        "Okafor, R., Lindgren, P. and Mehta, S.W. (2016) \u201cSeasonal patterns of river "
        "salinity\u201d, Bulletin of Coastal Hydrology, pp. 41\u201358. Hartley (2001) A Short "
        "Commentary on the Coastal Letters."
    )
    assert second_reference_opening(text) == text.index("Hartley")
    assert merged_suspected(text, 160.0, author_date=True)
    # a venue word with a bracketed year is not a name
    venue = "Okafor, R. (2016) Seasonal salinity. Accessed 2020. Nature (2019) Reviewed Elsewhere 2020."
    assert second_reference_opening(venue) is None


def test_initials_n_d_are_not_a_year() -> None:
    # "C. R. N. D. Silva": the initials N. D. are not "n.d." (no date)
    text = "Simmons, N., Silva, C. R. N. D., Cotton, S. L., Sofotasios, P. C., Yoo, S. K. (2020). On fading."
    assert second_reference_opening(text) is None


def _segments(text: str):  # type: ignore[no-untyped-def]
    return split_list(normalize_list(text).lines).segments


def test_numbered_list_with_a_line_that_lost_its_number() -> None:
    apa = _bodies("apa")
    text = f"1. {apa[0]}\n{apa[1]}\n2. {apa[3]}\n3. {_bodies('harvard')[2]}\n"
    seg = _segments(text)
    assert seg[0].boundary is Confidence.MEDIUM and "entry_boundary_uncertain" in seg[0].reasons
    assert all(s.boundary is Confidence.HIGH for s in seg[1:])


def test_numbered_list_with_a_sub_number() -> None:
    text = (
        "1. Albrecht, K., & Moreno, P. (2019). Sediment transport. Journal of Fluvial Dynamics, 12(3), 145-167.\n"
        "2. Brennan, L. T. (2020). Thermal tolerance of limpets. Marine Ecology Letters, 8(2), 201-219.\n"
        "2.1 Castellanos, D. (2018). Phonological drift. Journal of Language Variation, 30(1), 77-98. "
        "https://doi.org/10.9999/jlv.2018.0077\n"
        "3. Dvorak, M., & Lindqvist, A. (2021). Grain boundary diffusion. Materials Interfaces Quarterly, "
        "45(4), 512-530.\n"
    )
    reading = read_reference_list(text, words=words())
    second = reading.entries[1]
    assert "Castellanos" in second.raw_text
    assert second.tier is ReadTier.UNREADABLE and not second.identity_fields_high


@pytest.mark.parametrize("style", ["mla", "harvard", "chicago-ad", "vancouver", "ieee"])
def test_blank_line_list_with_one_blank_line_missing(style: str) -> None:
    refs = _bodies(style)
    text = f"{refs[0]}\n\n{refs[1]}\n{refs[2]}\n\n{refs[3]}\n"
    seg = _segments(text)
    assert len(seg) == 3
    assert seg[1].boundary is Confidence.MEDIUM and "entry_boundary_uncertain" in seg[1].reasons
    assert seg[0].boundary is Confidence.HIGH and seg[2].boundary is Confidence.HIGH


def test_a_wrapped_reference_is_not_two_references() -> None:
    for refs in STYLES.values():
        for ref in refs:
            body = _LABEL_RE.sub("", ref)
            half = body.rfind(" ", 0, len(body) // 2)
            assert not holds_two_references([body[:half], body[half + 1 :]]), body


# -- damaged identifiers and text -------------------------------------------------------------------

_HEAD = (
    "Albrecht, K., & Moreno, P. (2019). Sediment transport in braided river channels. "
    "Journal of Fluvial Dynamics, 12(3), 145-167. "
)
_REST = (
    "Castellanos, D. (2018). Phonological drift in isolated island dialects. Journal of Language "
    "Variation, 30(1), 77-98.\n"
    "Dvorak, M., & Lindqvist, A. (2021). Grain boundary diffusion in sintered ceramics. Materials "
    "Interfaces Quarterly, 45(4), 512-530.\n"
)


def _first(tail: str):  # type: ignore[no-untyped-def]
    return read_reference_list(_HEAD + tail + "\n" + _REST, words=words()).entries[0]


def test_a_word_glued_to_a_doi_is_not_a_clean_doi() -> None:
    e = _first("doi:10.9999/jfd.2019.0145PMID:31234567")
    doi = e.parsed.field("doi")
    assert doi is not None and doi.uncertainty.confidence is Confidence.LOW
    assert [a.reading for a in doi.uncertainty.alternatives] == ["10.9999/jfd.2019.0145"]
    assert "identifier_glued_to_text" in e.reasons and not e.identity_fields_high


def test_a_doi_cut_by_an_ellipsis_is_not_a_clean_doi() -> None:
    e = _first("https://doi.org/10.9999/mel...")
    doi = e.parsed.field("doi")
    assert doi is not None and doi.uncertainty.confidence is Confidence.LOW
    assert "identifier_cut_short" in e.reasons and not e.identity_fields_high


def test_a_whole_doi_stays_clean() -> None:
    e = _first("https://doi.org/10.9999/jfd.2019.0145")
    doi = e.parsed.field("doi")
    assert doi is not None and doi.uncertainty.confidence is Confidence.HIGH
    assert e.tier is ReadTier.READABLE and e.identity_fields_high


@pytest.mark.parametrize("char", ["‮", "⁦", "\x01", "\x00", "\x85"])
def test_control_characters_are_removed_reported_and_never_read(char: str) -> None:
    reading = read_reference_list(
        _HEAD + f"https://doi.org/10.9999/{char}jfd.2019.0145\n" + _REST, words=words()
    )
    e = reading.entries[0]
    assert e.tier is ReadTier.UNREADABLE and "invisible_control_characters" in e.reasons
    doi = e.parsed.field("doi")
    assert doi is None or char not in (doi.value or "")
    assert char not in e.text
    assert [d.reason for d in reading.dropped] == ["invisible_control_characters"]
    assert reading.entries[1].tier is ReadTier.READABLE


def test_direction_marks_make_the_line_unreadable() -> None:
    """``normalize.direction_marks@2``: U+200E, U+200F and U+061C are controls like the
    others; a line holding one is not read (and nothing is written into it)."""
    for mark in ("\u200e", "\u200f", "\u061c"):
        e = _first(f"https://doi.org/10.9999/jfd.2019{mark}.0145")
        assert e.tier is ReadTier.UNREADABLE and "invisible_control_characters" in e.reasons


def test_undecodable_text_is_never_read() -> None:
    for bad in ("\udcff\udcfe", "�"):
        reading = read_reference_list(
            _HEAD.replace("braided", f"braided {bad}") + "\n" + _REST, words=words()
        )
        e = reading.entries[0]
        assert e.tier is ReadTier.UNREADABLE and "text_encoding_damaged" in e.reasons
        assert "\udcff" not in e.raw_text and e.raw_text.encode("utf-8")
        assert e.raw_text.count("�") == len(bad)  # one for one: offsets are kept


# -- running time on hostile input ------------------------------------------------------------------

_BUDGET = 3.0  # seconds; a quadratic or worse pattern takes minutes on these inputs


@pytest.mark.parametrize(
    ("name", "make"),
    [
        ("names", lambda n: ("A-" * n)[:n]),
        ("brackets", lambda n: "[" * n + "1"),
        ("dois", lambda n: ("10.1234/" * n)[:n] + " x"),
        ("urls", lambda n: ("https://" * n)[:n] + " x"),
        ("doi-prefixes", lambda n: ("doi:10.1/" * n)[:n] + " x"),
    ],
)
def test_a_long_line_is_read_in_linear_time(name: str, make) -> None:  # type: ignore[no-untyped-def]
    text = make(199_000)
    start = time.perf_counter()
    reading = read_reference_list(text + "\n", words=words())
    assert time.perf_counter() - start < _BUDGET, name
    assert all(e.tier is ReadTier.UNREADABLE for e in reading.entries)
