"""Contract tests for the statistics output models (docs/STATISTICS.md)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from citeproof.model import (
    RESULT_SORT_KEYS,
    STRATUM_DIMENSIONS,
    MetricDefinition,
    MetricTerm,
    MetricUnit,
    MetricValue,
    Population,
    ratio_value,
)

ORIG = Population.ORIGINAL_ENTRIES
UNIQ = Population.UNIQUE_PUBLICATIONS


def _ratio(stratum: str, n: int, d: int) -> MetricValue:
    return MetricValue(
        key="field_completeness",
        version="1.0.0",
        kind="ratio",
        population=ORIG,
        stratum=stratum,
        numerator=n,
        denominator=d,
        value=ratio_value(n, d),
    )


def test_stratified_values_are_distinct_under_the_sort_key() -> None:
    a = _ratio("article/journal", 3, 4)
    b = _ratio("article/author|editor", 4, 4)
    total = _ratio("", 7, 8)
    keys = {RESULT_SORT_KEYS["metrics"](m) for m in (a, b, total)}
    assert len(keys) == 3
    assert RESULT_SORT_KEYS["metrics"](total) < RESULT_SORT_KEYS["metrics"](b)


@pytest.mark.parametrize("bad", ["/article", "article/", "a b", "article//journal", "é"])
def test_stratum_syntax(bad: str) -> None:
    with pytest.raises(ValidationError):
        _ratio(bad, 1, 1)


def test_rule_id_and_provider_strata_are_legal() -> None:
    _ratio("CP-STYLE-001", 0, 2)
    _ratio("crossref", 1, 2)


def test_distribution_has_no_scalar_value() -> None:
    ok = MetricValue(
        key="author_distribution",
        version="1.0.0",
        kind="distribution",
        population=UNIQ,
        numerator=5,
        denominator=2,
        breakdown={"doe/j": 2, "roe/r": 2, "poe/a": 1},
    )
    assert ok.value is None
    with pytest.raises(ValidationError, match="scalar"):
        MetricValue(
            key="year_distribution",
            version="1.0.0",
            kind="distribution",
            population=ORIG,
            numerator=1,
            denominator=1,
            value="1",
            breakdown={"2020": 1},
        )


def _definition(**over: object) -> MetricDefinition:
    base: dict[str, object] = dict(
        key="field_completeness",
        name="Required-field completeness",
        version="1.0.0",
        unit=MetricUnit.FIELD,
        kind="ratio",
        populations=(ORIG, UNIQ),
        definition="d",
        measurement_function="X = A / B",
        numerator=MetricTerm(id="A", description="a"),
        denominator=MetricTerm(id="B", description="b"),
        applicability="a",
        missing_data_policy="m",
        stratified_by=("entry_type", "field"),
    )
    base.update(over)
    return MetricDefinition(**base)


def test_definition_stratification_vocabulary() -> None:
    assert _definition().stratified_by == ("entry_type", "field")
    assert set(STRATUM_DIMENSIONS) >= {"entry_type", "field", "rule_id", "provider"}
    for bad in (
        dict(stratified_by=("entry_type", "entry_type")),
        dict(stratified_by=("venue",)),
        dict(populations=(UNIQ, ORIG)),
        dict(populations=(ORIG, ORIG)),
        dict(stratified_by=(), emits_total=False),
    ):
        with pytest.raises(ValidationError):
            _definition(**bad)
