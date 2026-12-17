"""Golden metric values: the running example of docs/STATISTICS.md section 4.1 and the
30-entry fixture of ``tests/unit/stats``.

See ``NOTE.md``. Rewrite with ``CITEPROOF_UPDATE_GOLDEN=1`` and review the diff.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, ClassVar

import pytest

from citeproof.core.stats.compute import StatsOutput
from citeproof.model.base import canonical_dumps, export_jsonable
from citeproof.pipeline.wiring import load_venue_index
from tests.golden.stats import running_example
from tests.support.golden import assert_golden
from tests.unit.stats import fixture30
from tests.unit.stats import helpers as h
from tests.unit.stats.helpers import E, U, summary, value

EXPECTED = Path(__file__).resolve().parent / "expected"


def _example() -> StatsOutput:
    result, _ = running_example.build()
    return h.compute(
        result,
        authors=running_example.MANUSCRIPT_AUTHORS,
        style_rules=running_example.STYLE_RULES,
        venue_index=load_venue_index(),
    )


def _fixture30() -> StatsOutput:
    result, _ = fixture30.build()
    return h.compute(
        result,
        authors=fixture30.MANUSCRIPT_AUTHORS,
        style_rules=fixture30.STYLE_RULES,
        venue_index=load_venue_index(),
    )


def _view(out: StatsOutput) -> dict[str, Any]:
    return {
        "metrics": [export_jsonable(m) for m in out.metrics],
        "diagnostics": [export_jsonable(d) for d in out.diagnostics],
    }


class TestStatsGolden:
    pytestmark: ClassVar[list[pytest.MarkDecorator]] = [pytest.mark.golden]

    def test_running_example_bytes(self) -> None:
        assert_golden(canonical_dumps(_view(_example())), EXPECTED / "running_example.json")

    def test_fixture30_bytes(self) -> None:
        assert_golden(canonical_dumps(_view(_fixture30())), EXPECTED / "fixture30.json")

    def test_two_computations_are_identical(self) -> None:
        assert canonical_dumps(_view(_example())) == canonical_dumps(_view(_example()))


def test_running_example_matches_section_5() -> None:
    """The example values of docs/STATISTICS.md section 5."""
    m = _example().metrics
    assert value(m, "bibliography_size").value == "8"
    assert value(m, "unique_publications", U).value == "6"
    assert value(m, "duplicate_groups").value == "2"
    assert value(m, "duplicate_groups", E, "confirmed").value == "1"
    assert value(m, "duplicate_groups", E, "probable").value == "1"
    assert summary(value(m, "duplicate_rate")) == (2, 8, "0.250000", 0, 0)
    assert value(m, "related_link_count").value == "1"
    assert value(m, "related_link_count", E, "preprint_of").value == "1"

    year_e = value(m, "year_distribution", E)
    assert year_e.breakdown == {"1984": 1, "2017": 2, "2019": 1, "2020": 2, "2021": 1}
    assert summary(year_e) == (7, 7, None, 1, 0)
    year_u = value(m, "year_distribution", U)
    assert year_u.breakdown == {"1984": 1, "2017": 1, "2019": 1, "2020": 1, "2021": 1}
    assert summary(year_u) == (5, 5, None, 1, 0)

    assert value(m, "type_distribution", E).breakdown == {
        "article": 4,
        "book": 1,
        "inproceedings": 2,
        "misc": 1,
    }
    assert value(m, "type_distribution", U).breakdown == {
        "article": 3,
        "book": 1,
        "inproceedings": 1,
        "misc": 1,
    }

    # The packaged venue alias list maps "NeurIPS" to its full name, so the two spellings of
    # entries 1 and 2 share a bucket here (the section 5.8 text assumes an acronym that is not
    # in the lists and shows them apart). The population U is unaffected.
    venue_e = value(m, "venue_distribution", E)
    assert venue_e.breakdown == {
        "advances in neural information processing systems": 2,
        "eprint:arxiv": 1,
        "ieee transactions on pattern analysis and machine intelligence": 1,
        "journal of machine learning research": 2,
        "nature": 1,
    }
    assert summary(venue_e) == (7, 7, None, 0, 1)
    venue_u = value(m, "venue_distribution", U)
    assert venue_u.breakdown == {
        "advances in neural information processing systems": 1,
        "eprint:arxiv": 1,
        "ieee transactions on pattern analysis and machine intelligence": 1,
        "journal of machine learning research": 1,
        "nature": 1,
    }
    assert summary(venue_u) == (5, 5, None, 0, 1)

    pub_e = value(m, "publisher_distribution", E)
    assert pub_e.breakdown == {"addison wesley": 1}
    assert summary(pub_e) == (1, 1, None, 2, 5)
    assert summary(value(m, "publisher_distribution", U)) == (1, 1, None, 1, 4)

    authors_e = value(m, "author_distribution", E)
    assert authors_e.breakdown == {
        "doe/": 1, "doe/j": 2, "knuth/d": 1, "poe/a": 1, "roe/r": 2, "shazeer/n": 2, "smith/a": 3,
        "vaswani/a": 2,
    }  # fmt: skip
    assert (authors_e.numerator, authors_e.denominator) == (14, 8)
    authors_u = value(m, "author_distribution", U)
    assert authors_u.breakdown == {
        **authors_e.breakdown, "doe/j": 1, "shazeer/n": 1, "smith/a": 2, "vaswani/a": 1,
    }  # fmt: skip
    assert (authors_u.numerator, authors_u.denominator) == (10, 6)

    assert value(m, "citation_occurrence_count").value == "6"
    assert value(m, "citation_frequency", E).breakdown == {"0": 2, "1": 3, "2": 2, "3": 1}
    assert value(m, "citation_frequency", U).breakdown == {"0": 1, "1": 2, "2": 2, "4": 1}
    assert summary(value(m, "cited_entry_ratio", E)) == (6, 8, "0.750000", 0, 0)
    assert summary(value(m, "cited_entry_ratio", U)) == (5, 6, "0.833333", 0, 0)

    assert summary(value(m, "self_citation_ratio", E)) == (4, 6, "0.666667", 2, 0)
    assert summary(value(m, "self_citation_ratio", U)) == (3, 4, "0.750000", 2, 0)

    assert summary(value(m, "doi_coverage", E)) == (3, 7, "0.428571", 0, 1)
    assert summary(value(m, "doi_coverage", U)) == (2, 5, "0.400000", 0, 1)

    assert summary(value(m, "field_completeness", E)) == (27, 28, "0.964286", 0, 1)
    assert summary(value(m, "field_completeness", E, "article/year")) == (3, 4, "0.750000", 0, 0)
    assert summary(value(m, "field_completeness", E, "article/journal")) == (4, 4, "1.000000", 0, 0)
    assert summary(value(m, "field_completeness", E, "book/author|editor")) == (1, 1, "1.000000", 0, 0)

    assert summary(value(m, "entry_completeness", E)) == (6, 7, "0.857143", 0, 1)
    assert summary(value(m, "entry_completeness", E, "article")) == (3, 4, "0.750000", 0, 0)
    assert summary(value(m, "entry_completeness", E, "inproceedings")) == (2, 2, "1.000000", 0, 0)
    assert summary(value(m, "entry_completeness", E, "book")) == (1, 1, "1.000000", 0, 0)
    assert summary(value(m, "entry_completeness", U)) == (4, 5, "0.800000", 0, 1)
    assert summary(value(m, "entry_completeness", U, "article")) == (2, 3, "0.666667", 0, 0)

    assert value(m, "verdict_distribution", E).breakdown == {
        "UNRESOLVED": 1, "VERIFIED": 6, "VERIFIED_WITH_CORRECTIONS": 1,
    }  # fmt: skip
    assert value(m, "verdict_distribution", U).breakdown == {"UNRESOLVED": 1, "VERIFIED": 5}
    assert summary(value(m, "verified_ratio", E)) == (7, 7, "1.000000", 1, 0)
    assert summary(value(m, "verified_ratio", U)) == (5, 5, "1.000000", 1, 0)

    crossref = value(m, "provider_outcome_distribution", E, "crossref")
    assert crossref.breakdown == {"found": 6, "not_found": 1, "unavailable": 1}
    assert crossref.numerator == 8

    assert value(m, "retraction_status_distribution", E).breakdown == {"none_found": 7, "not_checked": 1}
    assert value(m, "retraction_status_distribution", U).breakdown == {"none_found": 5, "not_checked": 1}

    assert value(m, "style_violation_count").value == "5"
    assert value(m, "style_violation_count", E, "CP-STYLE-001").value == "2"
    assert value(m, "style_violation_count", E, "CP-STYLE-005").value == "3"
    assert value(m, "style_violation_count", E, "CP-STYLE-002").value == "0"
    assert value(m, "style_violation_count", E, "CP-STYLE-003").value == "0"
    assert summary(value(m, "style_violation_rate", E, "CP-STYLE-001")) == (2, 7, "0.285714", 1, 0)
