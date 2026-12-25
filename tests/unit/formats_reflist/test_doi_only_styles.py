"""A reference style capped to "checked by DOI only" (EVALUATION.md sections 2.17 and 13.32).

A style whose lists miss the readable-but-wrong target or a hard threshold on the held-out scoring (corpus-v4) is listed in
``DOI_ONLY_STYLES``. In 0.2.2 every grammar is capped except ``chicago``, ``harvard`` and ``mla``. A
capped style's references are never read as ``readable``: a reference with a clean
DOI is checked by that DOI alone (``identifier_only``), one without is ``unreadable``. Both
carry ``style_checked_by_doi_only``, which makes the identity fields unreliable, so such a
reference is never searched by title, never accused and never corrected from a title match.
"""

from __future__ import annotations

import pytest

from citeproof.core.refparse.reasons import IDENTITY_UNRELIABLE_REASONS, REASONS
from citeproof.formats import reflist
from citeproof.formats.reflist import DOI_ONLY_STYLES, read_reference_list
from citeproof.formats.reflist.gate import DOI_ONLY_REASON, GateResult, doi_only
from citeproof.model.enums import Confidence, ReadTier
from tests.unit.formats_reflist.helpers import APA, words

_LIST = "\n\n".join(APA)


def _read(style: str = "detect") -> reflist.ReflistReading:
    return read_reference_list(_LIST, words=words(), style=style)


def test_the_reason_is_registered_and_makes_the_identity_unreliable() -> None:
    assert DOI_ONLY_REASON == "style_checked_by_doi_only"
    assert DOI_ONLY_REASON in REASONS
    assert DOI_ONLY_REASON in IDENTITY_UNRELIABLE_REASONS


def test_the_capped_styles_are_reference_grammar_styles() -> None:
    from citeproof.report.reflist_exports import STYLE_NAMES

    assert set(DOI_ONLY_STYLES) <= set(STYLE_NAMES)


#: The grammars whose lists passed the corpus-v4 scoring (EVALUATION.md section 13.32).
_FULL: frozenset[str] = frozenset({"chicago", "harvard", "mla"})


def test_the_shipped_cap_is_every_grammar_but_chicago_harvard_and_mla() -> None:
    """The cap list decided by the pre-registered corpus-v4 rule (section 13.32)."""
    from citeproof.report.reflist_exports import STYLE_NAMES

    assert set(STYLE_NAMES) - DOI_ONLY_STYLES == _FULL
    assert not (_FULL & DOI_ONLY_STYLES)


def test_a_shipped_apa_list_is_checked_by_doi_only() -> None:
    reading = _read()
    assert reading.style == "apa"
    assert [e.tier for e in reading.entries] == [
        ReadTier.UNREADABLE,
        ReadTier.IDENTIFIER_ONLY,
        ReadTier.IDENTIFIER_ONLY,
    ]
    for e in reading.entries:
        assert DOI_ONLY_REASON in e.reasons


@pytest.mark.parametrize("style", ["detect", "apa"])
def test_a_list_is_read_in_full_without_the_cap(monkeypatch: pytest.MonkeyPatch, style: str) -> None:
    monkeypatch.setattr(reflist, "DOI_ONLY_STYLES", frozenset())
    reading = _read(style)
    assert reading.style == "apa"
    assert [e.tier for e in reading.entries] == [ReadTier.READABLE] * 3
    for e in reading.entries:
        assert DOI_ONLY_REASON not in e.reasons


def test_without_the_cap_the_list_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reflist, "DOI_ONLY_STYLES", frozenset())
    reading = _read()
    assert reading.style == "apa"
    assert [e.tier for e in reading.entries] == [ReadTier.READABLE] * 3


@pytest.mark.parametrize("style", ["detect", "apa"])
def test_a_capped_style_is_checked_by_doi_only(monkeypatch: pytest.MonkeyPatch, style: str) -> None:
    monkeypatch.setattr(reflist, "DOI_ONLY_STYLES", frozenset({"apa"}))
    reading = _read(style)
    assert reading.style == "apa"
    no_doi, with_doi, with_doi_2 = reading.entries
    assert no_doi.tier is ReadTier.UNREADABLE
    assert with_doi.tier is ReadTier.IDENTIFIER_ONLY
    assert with_doi_2.tier is ReadTier.IDENTIFIER_ONLY
    for e in reading.entries:
        assert DOI_ONLY_REASON in e.reasons
        assert DOI_ONLY_REASON in e.parsed.uncertainty.reasons
        assert e.identity_fields_high is False
    # the unreadable one has every field lowered, the DOI ones keep their clean DOI
    assert all(f.uncertainty.confidence.rank <= Confidence.LOW.rank for f in no_doi.parsed.fields)
    doi = with_doi.parsed.field("doi")
    assert doi is not None and doi.value is not None and doi.value.lower() == "10.1109/cvpr.2016.90"


def test_the_cap_of_another_style_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reflist, "DOI_ONLY_STYLES", frozenset())
    uncapped = _read()
    monkeypatch.setattr(reflist, "DOI_ONLY_STYLES", frozenset({"ieee"}))
    assert _read() == uncapped
    assert [e.tier for e in _read().entries] == [ReadTier.READABLE] * 3


def test_the_cap_never_raises_a_tier(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reflist, "DOI_ONLY_STYLES", frozenset())
    entry = _read().entries[1]
    for tier in (ReadTier.UNREADABLE, ReadTier.IDENTIFIER_ONLY):
        result = GateResult(tier, ("unparseable",), entry.parsed)
        capped = doi_only(result)
        assert capped.tier is tier
        assert capped.parsed.fields == entry.parsed.fields
        assert doi_only(capped) is capped


def test_a_reference_read_identifier_only_on_its_own_is_marked_doi_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A reference the reader leaves at ``identifier_only`` in a capped list carries the
    reason too, so the corrected list reports its differences and writes none of them."""
    monkeypatch.setattr(reflist, "DOI_ONLY_STYLES", frozenset())
    entry = _read().entries[1]
    result = GateResult(ReadTier.IDENTIFIER_ONLY, ("field_boundary_ambiguous",), entry.parsed)
    capped = doi_only(result)
    assert capped.tier is ReadTier.IDENTIFIER_ONLY
    assert DOI_ONLY_REASON in capped.reasons
    assert DOI_ONLY_REASON in capped.parsed.uncertainty.reasons
    assert "field_boundary_ambiguous" in capped.reasons


def test_the_capped_list_never_carries_a_search_query(monkeypatch: pytest.MonkeyPatch) -> None:
    from citeproof.core.matching.queries import _NO_SEARCH_TIERS

    monkeypatch.setattr(reflist, "DOI_ONLY_STYLES", frozenset({"apa"}))
    assert all(e.tier in _NO_SEARCH_TIERS for e in _read().entries)


_HARVARD = """Talvane, R. and Oskera, M. (2019) 'Seasonal drift in upland pasture soils', Journal of Fictional Agronomy, 12(3), pp. 211-229. doi:10.9999/jfa.2019.0113.

Morrow, P., Quill, A. and Senn, D. (2021) 'Measuring lantern efficiency in coastal towns', Review of Imaginary Engineering, 8(1), pp. 45-60. doi:10.9999/rie.2021.0045.

Brask, E. (2017) 'A survey of invented harbour ledgers', Annals of Made-up History, 30(2), pp. 101-118. doi:10.9999/amh.2017.0101."""

_CHICAGO = """Talvane, Rina, and Mikko Oskera. 2019. "Seasonal Drift in Upland Pasture Soils." Journal of Fictional Agronomy 12 (3): 211-29. https://doi.org/10.9999/jfa.2019.0113.

Morrow, Paul, Ada Quill, and Dana Senn. 2021. "Measuring Lantern Efficiency in Coastal Towns." Review of Imaginary Engineering 8 (1): 45-60. https://doi.org/10.9999/rie.2021.0045.

Brask, Eli. 2017. "A Survey of Invented Harbour Ledgers." Annals of Made-up History 30 (2): 101-18. https://doi.org/10.9999/amh.2017.0101."""

_MLA = """Talvane, Rina, and Mikko Oskera. "Seasonal Drift in Upland Pasture Soils." Journal of Fictional Agronomy, vol. 12, no. 3, 2019, pp. 211-29, https://doi.org/10.9999/jfa.2019.0113.

Morrow, Paul, et al. "Measuring Lantern Efficiency in Coastal Towns." Review of Imaginary Engineering, vol. 8, no. 1, 2021, pp. 45-60, https://doi.org/10.9999/rie.2021.0045.

Brask, Eli. "A Survey of Invented Harbour Ledgers." Annals of Made-up History, vol. 30, no. 2, 2017, pp. 101-18, https://doi.org/10.9999/amh.2017.0101."""


@pytest.mark.parametrize(("text", "grammar"), [(_HARVARD, "harvard"), (_CHICAGO, "chicago"), (_MLA, "mla")])
@pytest.mark.parametrize("chosen", [False, True])
def test_harvard_chicago_and_mla_lists_are_checked_in_full(text: str, grammar: str, chosen: bool) -> None:
    """The three grammars that passed the corpus-v4 scoring read their lists in full, detected or
    chosen with "read as"."""
    reading = read_reference_list(text, words=words(), style=grammar if chosen else "detect")
    assert reading.style == grammar
    assert [e.tier for e in reading.entries] == [ReadTier.READABLE] * 3
    for e in reading.entries:
        assert DOI_ONLY_REASON not in e.reasons
