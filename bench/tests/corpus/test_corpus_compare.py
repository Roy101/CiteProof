"""The independent re-implementation of the protocol's comparison rules used to label REAL items."""

from __future__ import annotations

from citeproof_bench.generators.compare import (
    classify_real,
    families_equal,
    pages_pair,
    title_correctable,
    title_vkey,
    venue_equivalent,
    year_distance,
)
from citeproof_bench.pools import PoolAuthor, PoolFields


def _a(family: str, given: str = "") -> PoolAuthor:
    return PoolAuthor(family=family, given=given)


def test_title_key_folds_case_markup_dashes_and_diacritics() -> None:
    assert title_vkey("<i>Deep</i>  Learning—for Café") == title_vkey("deep learning for cafe")
    assert title_vkey("RETRACTED: A study") == title_vkey("A study")
    assert title_vkey("Self‐attention") == title_vkey("self attention")  # noqa: RUF001 - a Unicode hyphen on purpose


def test_title_correctable() -> None:
    assert title_correctable("A Study", "a study") is None
    long_main = "Learning to rank with many relevant features"
    assert title_correctable(long_main, long_main + ": a subtitle") is True
    assert title_correctable("Short", "Short: subtitle") is False  # main title too short to be safe
    assert title_correctable("A different paper", "Learning to rank") is False


def test_family_comparison_handles_particles_and_transliteration() -> None:
    assert families_equal((_a("van der Berg"),), (_a("Berg"),), False)
    assert families_equal((_a("Müller"),), (_a("Mueller"),), False)
    assert families_equal((_a("Smith"),), (_a("Smith"), _a("Jones")), True)
    assert not families_equal((_a("Smith"),), (_a("Smith"), _a("Jones")), False)
    assert not families_equal((_a("Jones"), _a("Smith")), (_a("Smith"), _a("Jones")), False)


def test_venue_equivalence() -> None:
    assert venue_equivalent("Journal of Machine Learning Research", "journal of machine learning research")
    assert venue_equivalent(
        "Proceedings of the 30th International Conference on Machine Learning",
        "International Conference on Machine Learning",
    )
    assert venue_equivalent(
        "J. Mach. Learn. Res.", "Journal of Machine Learning Research", ("J. Mach. Learn. Res.",)
    )
    assert not venue_equivalent("Nature", "Science")


def test_pages_and_years() -> None:
    assert pages_pair("123-9") == ("123", "129")
    assert pages_pair("pp. 10--20") == ("10", "20")
    assert pages_pair("e1001") == ("e1001", None)
    assert pages_pair(None) is None
    record = PoolFields(entry_type="article", title="T", year=2020, years=(2019, 2020))
    assert year_distance(2019, record) == 0
    assert year_distance(2022, record) == 2


def test_classify_real_separates_correctable_and_identity_differences() -> None:
    record = PoolFields(
        entry_type="article",
        title="A long title about graph neural networks",
        year=2020,
        authors=(_a("Smith", "John"),),
        pages="10-20",
        volume="5",
    )
    same = classify_real(record, record)
    assert same.diffs == () and not same.identity_relevant
    citing = record.model_copy(update={"pages": "10-21", "volume": "6"})
    result = classify_real(citing, record)
    assert {d.field for d in result.diffs} >= {"pages", "volume"}
    other = record.model_copy(update={"title": "Something else entirely"})
    assert classify_real(other, record).identity_relevant
