"""Hand-computed metric values on the 30-entry fixture (``fixture30.py``), both populations.

Populations: E = the 30 entries. The confirmed group {a01, a02} (canonical a01) and the
probable group {p01, p02, p03} (canonical p02) collapse, so |U| = 30 - 1 - 2 = 27.

Citations (counting source latex_command; the aux occurrence of t01 is ignored, the
``\\nocite{m02}`` is not counted, ``\\cite{missing}`` resolves to nothing but is counted):
9 counted occurrences. n(e): a01 2; a02, p01, p02, p03, r01, b01, x01, x04, o01 1; the other
20 entries 0. n(u): G1 2 (c0, c1), G2 2 (c2, c3), r01, b01, x01, x04, o01 1, 20 others 0.

Self-citation (M = Doe, Jane; Roe, Richard): TRUE a01, a02, r01, b02 (editor), t01, x04,
u01, pr01 (editor), bk01 = 9; UNKNOWN p02 (``others``), m02 (no names), x01 (``Doe`` without
a given name, rule M5), mn01 (no names) = 4; FALSE 17 (t02 ``Doe, Mark`` included).

Required fields (bibtex table): unsatisfied slots x03/journal, b03/publisher, i02/booktitle,
ma02/school; the three ``misc`` entries are not applicable.
"""

from __future__ import annotations

import pytest

from citeproof.model.metrics import MetricValue
from citeproof.pipeline.wiring import load_venue_index
from tests.unit.stats import fixture30
from tests.unit.stats import helpers as h
from tests.unit.stats.helpers import E, U, summary, value


@pytest.fixture(scope="module")
def metrics() -> tuple[MetricValue, ...]:
    result, _ = fixture30.build()
    out = h.compute(
        result,
        authors=fixture30.MANUSCRIPT_AUTHORS,
        style_rules=fixture30.STYLE_RULES,
        venue_index=load_venue_index(),
    )
    assert [d.code for d in out.diagnostics] == ["stats.citation_source"]
    assert out.diagnostics[0].args == {"via": "latex_command"}
    return out.metrics


def test_every_metric_is_computed(metrics: tuple[MetricValue, ...]) -> None:
    assert h.keys_of(metrics) == {d.key for d in h.definitions()}
    assert len(h.definitions()) == 23


def test_size_and_duplicates(metrics: tuple[MetricValue, ...]) -> None:
    assert summary(value(metrics, "bibliography_size")) == (30, None, "30", 0, 0)
    assert summary(value(metrics, "unique_publications", U)) == (27, None, "27", 0, 0)
    assert summary(value(metrics, "duplicate_groups")) == (2, None, "2", 0, 0)
    assert value(metrics, "duplicate_groups", E, "confirmed").numerator == 1
    assert value(metrics, "duplicate_groups", E, "probable").numerator == 1
    assert summary(value(metrics, "duplicate_rate")) == (3, 30, "0.100000", 0, 0)
    # preprint r01 -> a01 and i01 -> group G2 count; the erratum inside group G1 does not.
    assert value(metrics, "related_link_count").numerator == 2
    assert value(metrics, "related_link_count", E, "preprint_of").numerator == 1
    assert value(metrics, "related_link_count", E, "other_version").numerator == 1
    assert value(metrics, "related_link_count", E, "erratum").numerator == 0


def test_year_distribution(metrics: tuple[MetricValue, ...]) -> None:
    e = value(metrics, "year_distribution", E)
    assert e.breakdown == {
        "1984": 1, "2001": 1, "2005": 1, "2010": 1, "2011": 1, "2012": 2, "2015": 2, "2016": 2,
        "2017": 3, "2018": 2, "2019": 2, "2020": 3, "2021": 2, "2022": 2, "2023": 2, "2024": 1,
    }  # fmt: skip
    assert summary(e) == (28, 28, None, 2, 0)  # m02 (no year), i03 ("in press")
    u = value(metrics, "year_distribution", U)
    assert u.breakdown["2017"] == 1 and u.breakdown["2020"] == 2
    assert summary(u) == (25, 25, None, 2, 0)


def test_type_distribution(metrics: tuple[MetricValue, ...]) -> None:
    e = value(metrics, "type_distribution", E)
    common = {
        "book": 3, "booklet": 1, "incollection": 1, "manual": 1, "mastersthesis": 2, "misc": 3,
        "phdthesis": 1, "proceedings": 1, "techreport": 1, "unpublished": 1,
    }  # fmt: skip
    assert e.breakdown == {**common, "article": 9, "inproceedings": 6}
    assert summary(e) == (30, 30, None, 0, 0)
    u = value(metrics, "type_distribution", U)
    assert u.breakdown == {**common, "article": 8, "inproceedings": 4}
    assert summary(u) == (27, 27, None, 0, 0)


def test_venue_distribution(metrics: tuple[MetricValue, ...]) -> None:
    e = value(metrics, "venue_distribution", E)
    assert e.breakdown == {
        "advances in neural information processing systems": 3,
        "eprint:arxiv": 1,
        "handbook of things": 1,
        "ieee transactions on pattern analysis and machine intelligence": 2,
        "journal of machine learning research": 2,
        "nature": 3,
        "science": 1,
        "workshop on synthetic data": 2,
    }
    assert summary(e) == (15, 15, None, 2, 13)  # unknown: x03, i02
    u = value(metrics, "venue_distribution", U)
    assert u.breakdown["advances in neural information processing systems"] == 1
    assert u.breakdown["journal of machine learning research"] == 1
    assert summary(u) == (12, 12, None, 2, 13)


def test_publisher_distribution(metrics: tuple[MetricValue, ...]) -> None:
    e = value(metrics, "publisher_distribution", E)
    assert e.breakdown == {"acm": 1, "addison wesley": 1, "springer": 1, "springer verlag": 1}
    assert summary(e) == (4, 4, None, 8, 18)  # unknown: b03, mn01, six inproceedings
    u = value(metrics, "publisher_distribution", U)
    assert summary(u) == (4, 4, None, 6, 17)


def test_author_distribution(metrics: tuple[MetricValue, ...]) -> None:
    e = value(metrics, "author_distribution", E)
    expected = {
        "brown/b": 2, "doe/": 1, "doe/j": 5, "doe/m": 1, "garcia/m": 1, "he/k": 2, "kim/y": 1,
        "knuth/d": 1, "lee/a": 1, "mueller/h": 1, "muller/h": 1, "poe/a": 1, "poe/e": 1,
        "roe/r": 2, "shazeer/n": 3, "smith/a": 3, "vanbeethoven/l": 1, "vaswani/a": 3,
        "worldhealthorganization/": 1, "zhang/w": 1,
    }  # fmt: skip
    assert e.breakdown == expected
    assert summary(e) == (33, 26, None, 4, 0)  # unknown: b02, pr01 (editors only), m02, mn01
    u = value(metrics, "author_distribution", U)
    assert u.breakdown == {**expected, "doe/j": 4, "smith/a": 2, "shazeer/n": 1, "vaswani/a": 1}
    assert summary(u) == (27, 23, None, 4, 0)


def test_citations(metrics: tuple[MetricValue, ...]) -> None:
    assert summary(value(metrics, "citation_occurrence_count")) == (9, None, "9", 0, 0)
    e = value(metrics, "citation_frequency", E)
    assert e.breakdown == {"0": 20, "1": 9, "2": 1}
    assert summary(e) == (30, 30, None, 0, 0)
    u = value(metrics, "citation_frequency", U)
    assert u.breakdown == {"0": 20, "1": 5, "2": 2}
    assert summary(u) == (27, 27, None, 0, 0)
    assert summary(value(metrics, "cited_entry_ratio", E)) == (10, 30, "0.333333", 0, 0)
    assert summary(value(metrics, "cited_entry_ratio", U)) == (7, 27, "0.259259", 0, 0)


def test_self_citation(metrics: tuple[MetricValue, ...]) -> None:
    assert summary(value(metrics, "self_citation_ratio", E)) == (9, 26, "0.346154", 4, 0)
    assert summary(value(metrics, "self_citation_ratio", U)) == (8, 23, "0.347826", 4, 0)


def test_doi_coverage(metrics: tuple[MetricValue, ...]) -> None:
    # applicable: 9 articles, 6 inproceedings, 1 incollection, 3 books; HAS_DOI a01, a02, x03,
    # x04, x05, i01, o01 (a doi.org URL in the doi field); "not a doi" does not count.
    assert summary(value(metrics, "doi_coverage", E)) == (7, 19, "0.368421", 0, 11)
    assert summary(value(metrics, "doi_coverage", U)) == (6, 16, "0.375000", 0, 11)


def test_field_completeness(metrics: tuple[MetricValue, ...]) -> None:
    assert summary(value(metrics, "field_completeness", E)) == (96, 100, "0.960000", 0, 3)
    assert summary(value(metrics, "field_completeness", E, "article/journal")) == (8, 9, "0.888889", 0, 0)
    assert summary(value(metrics, "field_completeness", E, "article/year")) == (9, 9, "1.000000", 0, 0)
    assert summary(value(metrics, "field_completeness", E, "book/author|editor")) == (3, 3, "1.000000", 0, 0)
    assert summary(value(metrics, "field_completeness", E, "book/publisher")) == (2, 3, "0.666667", 0, 0)
    assert summary(value(metrics, "field_completeness", E, "inproceedings/booktitle")) == (
        5, 6, "0.833333", 0, 0,
    )  # fmt: skip
    assert summary(value(metrics, "field_completeness", E, "mastersthesis/school")) == (
        1,
        2,
        "0.500000",
        0,
        0,
    )
    assert summary(value(metrics, "field_completeness", U)) == (84, 88, "0.954545", 0, 3)
    assert summary(value(metrics, "field_completeness", U, "article/journal")) == (7, 8, "0.875000", 0, 0)
    strata = {m.stratum for m in metrics if m.key == "field_completeness" and m.population is E}
    assert not any(s.startswith("misc/") for s in strata)
    assert len(strata) == 1 + 4 + 4 + 4 + 5 + 4 + 4 + 3 + 4 + 2 + 1 + 1


def test_entry_completeness(metrics: tuple[MetricValue, ...]) -> None:
    assert summary(value(metrics, "entry_completeness", E)) == (23, 27, "0.851852", 0, 3)
    assert summary(value(metrics, "entry_completeness", E, "article")) == (8, 9, "0.888889", 0, 0)
    assert summary(value(metrics, "entry_completeness", E, "book")) == (2, 3, "0.666667", 0, 0)
    assert summary(value(metrics, "entry_completeness", E, "mastersthesis")) == (1, 2, "0.500000", 0, 0)
    assert summary(value(metrics, "entry_completeness", U)) == (20, 24, "0.833333", 0, 3)
    assert summary(value(metrics, "entry_completeness", U, "inproceedings")) == (3, 4, "0.750000", 0, 0)


def test_verification_outcomes(metrics: tuple[MetricValue, ...]) -> None:
    e = value(metrics, "verdict_distribution", E)
    assert e.breakdown == {
        "ID_POINTS_ELSEWHERE": 1,
        "METADATA_MISMATCH": 1,
        "NOT_CHECKED": 2,
        "UNRESOLVED": 4,
        "UNVERIFIED": 3,
        "VERIFIED": 11,
        "VERIFIED_WITH_CORRECTIONS": 2,
    }
    assert summary(e) == (24, 24, None, 0, 6)
    u = value(metrics, "verdict_distribution", U)
    assert u.breakdown == {**e.breakdown, "VERIFIED": 9, "VERIFIED_WITH_CORRECTIONS": 1}
    assert summary(u) == (21, 21, None, 0, 6)
    assert summary(value(metrics, "verified_ratio", E)) == (13, 18, "0.722222", 4, 8)
    assert summary(value(metrics, "verified_ratio", U)) == (10, 15, "0.666667", 4, 8)


def test_provider_outcomes(metrics: tuple[MetricValue, ...]) -> None:
    crossref = value(metrics, "provider_outcome_distribution", E, "crossref")
    assert crossref.breakdown == {"found": 15, "not_found": 3, "unavailable": 6}
    assert summary(crossref) == (24, 24, None, 0, 6)
    openalex = value(metrics, "provider_outcome_distribution", E, "openalex")
    assert summary(openalex) == (0, 0, None, 0, 30)  # every row is 'disabled'
    dblp = value(metrics, "provider_outcome_distribution", E, "dblp")
    assert dblp.breakdown == {"found": 3}
    assert summary(dblp) == (3, 3, None, 0, 27)
    # outcomes of different providers are never summed
    assert not [m for m in metrics if m.key == "provider_outcome_distribution" and m.stratum == ""]
    assert not [m for m in metrics if m.key == "provider_outcome_distribution" and m.population is U]


def test_retraction_status(metrics: tuple[MetricValue, ...]) -> None:
    e = value(metrics, "retraction_status_distribution", E)
    assert e.breakdown == {"corrected": 1, "none_found": 2, "not_checked": 20, "retracted": 1}
    assert summary(e) == (24, 24, None, 0, 6)
    u = value(metrics, "retraction_status_distribution", U)
    assert u.breakdown == {"corrected": 1, "none_found": 2, "not_checked": 17, "retracted": 1}


def test_style(metrics: tuple[MetricValue, ...]) -> None:
    # open style issues: CP-STYLE-001 x4 (one suppressed, counted; the baseline-absent one is
    # not), CP-STYLE-002 x1, CP-STYLE-006 x1; CP-STYLE-004 and the syntax issue are excluded.
    assert value(metrics, "style_violation_count").numerator == 6
    assert value(metrics, "style_violation_count", E, "CP-STYLE-001").numerator == 4
    assert value(metrics, "style_violation_count", E, "CP-STYLE-002").numerator == 1
    assert value(metrics, "style_violation_count", E, "CP-STYLE-006").numerator == 1
    strata = {m.stratum for m in metrics if m.key == "style_violation_count"}
    assert strata == {"", "CP-STYLE-001", "CP-STYLE-002", "CP-STYLE-006"}
    assert summary(value(metrics, "style_violation_rate", E, "CP-STYLE-001")) == (3, 28, "0.107143", 2, 0)
    assert summary(value(metrics, "style_violation_rate", E, "CP-STYLE-002")) == (1, 9, "0.111111", 0, 0)
    assert summary(value(metrics, "style_violation_rate", E, "CP-STYLE-006")) == (1, 1, "1.000000", 0, 0)
    # the total sums the entry-scope rules only
    assert summary(value(metrics, "style_violation_rate")) == (3, 28, "0.107143", 2, 0)


def test_subject_partition_invariant(metrics: tuple[MetricValue, ...]) -> None:
    """|P| = B + excluded_unknown + not_applicable for every subject-based total."""
    sizes = {E: 30, U: 27}
    slot_metrics = {"field_completeness", "author_distribution", "style_violation_rate"}
    for m in metrics:
        if m.kind == "count" or m.stratum or m.key in slot_metrics:
            continue
        assert m.denominator is not None
        assert m.denominator + m.excluded_unknown + m.not_applicable == sizes[m.population], m.key
