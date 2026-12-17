"""Formal metric definitions (loaded from YAML) and computed metric values. No weighted scores."""

from __future__ import annotations

from decimal import ROUND_HALF_EVEN, Decimal
from typing import Literal, get_args

from pydantic import Field, model_validator

from citeproof.model.base import CPModel
from citeproof.model.enums import MetricUnit, Population

__all__ = [
    "STRATUM_DIMENSIONS",
    "MetricDefinition",
    "MetricTerm",
    "MetricValue",
    "RuleApplicability",
    "ratio_value",
]

MetricKind = Literal["ratio", "count", "distribution"]
_SIX_DP = Decimal("0.000001")

#: Closed vocabulary of stratification dimensions (docs/STATISTICS.md section 2.4). A stratified
#: metric emits one MetricValue per stratum; ``MetricValue.stratum`` joins the dimension values
#: with "/" in the declared order ("" is the unstratified total).
StratumDimension = Literal["entry_type", "field", "rule_id", "provider", "duplicate_class", "related_kind"]
STRATUM_DIMENSIONS: tuple[str, ...] = get_args(StratumDimension)
_STRATUM_PATTERN = r"^$|^[A-Za-z0-9_|\-]+(/[A-Za-z0-9_|\-]+)*$"


def ratio_value(numerator: int, denominator: int) -> str | None:
    """Exact ratio as a 6-dp ROUND_HALF_EVEN decimal string; None when the denominator is 0."""
    if denominator == 0:
        return None
    return str((Decimal(numerator) / Decimal(denominator)).quantize(_SIX_DP, rounding=ROUND_HALF_EVEN))


class MetricTerm(CPModel):
    id: str = Field(pattern=r"^[A-Z]$")
    description: str = Field(min_length=1)


class MetricDefinition(CPModel):
    """One document per metric under ``citeproof/data/metrics/`` (research note 10 section 9.2)."""

    key: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    name: str
    version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")
    unit: MetricUnit
    kind: MetricKind
    populations: tuple[Population, ...] = Field(min_length=1)
    definition: str
    measurement_function: str = Field(description="e.g. 'X = A / B' or 'X = A'.")
    numerator: MetricTerm
    denominator: MetricTerm | None = None
    applicability: str
    missing_data_policy: str
    evidence_dependency: str = "none"
    iso25012_characteristic: str | None = None
    stratified_by: tuple[StratumDimension, ...] = Field(
        default=(),
        description="Dimensions of the per-stratum values, in stratum order; () = one value per population.",
    )
    emits_total: bool = Field(
        default=True,
        description="Stratified metrics also emit the unstratified total (stratum '') when True.",
    )

    @model_validator(mode="after")
    def _ratio_needs_denominator(self) -> MetricDefinition:
        if self.kind == "ratio" and self.denominator is None:
            raise ValueError("ratio metrics need a denominator")
        if len(set(self.stratified_by)) != len(self.stratified_by):
            raise ValueError("stratified_by dimensions must be distinct")
        if list(self.populations) != sorted(set(self.populations), key=lambda p: p.value):
            raise ValueError("populations must be unique and sorted")
        if not self.stratified_by and not self.emits_total:
            raise ValueError("an unstratified metric must emit its total")
        return self


class MetricValue(CPModel):
    """A computed metric. Invariants: denominator 0 => value None; ratio value is exactly
    :func:`ratio_value` and numerator <= denominator; a count's value is the numerator;
    a distribution's breakdown sums to the numerator and its value is None.

    ``(key, population, stratum)`` is unique within a result (docs/STATISTICS.md)."""

    key: str
    version: str
    kind: MetricKind
    population: Population
    stratum: str = Field(
        default="",
        pattern=_STRATUM_PATTERN,
        description="'' for the total; otherwise the declared stratified_by values joined by '/', "
        "e.g. 'article/journal' or 'CP-STYLE-001'.",
    )
    numerator: int = Field(ge=0)
    denominator: int | None = Field(default=None, ge=0)
    value: str | None = Field(
        default=None,
        description="Exact decimal string (ROUND_HALF_EVEN, 6 dp) or None when not applicable (B = 0).",
    )
    excluded_unknown: int = Field(default=0, ge=0)
    not_applicable: int = Field(default=0, ge=0)
    breakdown: dict[str, int] = Field(default_factory=dict, description="For distributions: bucket -> count.")

    @model_validator(mode="after")
    def _consistent(self) -> MetricValue:
        if self.denominator == 0 and self.value is not None:
            raise ValueError("denominator 0 means not applicable: value must be None")
        if self.kind == "ratio":
            if self.denominator is None:
                raise ValueError("ratio metrics need a denominator")
            if self.numerator > self.denominator:
                raise ValueError("ratio numerator must not exceed the denominator")
            if self.value != ratio_value(self.numerator, self.denominator):
                raise ValueError("ratio value must equal ratio_value(numerator, denominator)")
        if self.kind == "count" and self.value != str(self.numerator):
            raise ValueError("count value must equal str(numerator)")
        if self.kind == "distribution":
            if self.value is not None:
                raise ValueError("a distribution has no scalar value (value must be None)")
            if sum(self.breakdown.values()) != self.numerator:
                raise ValueError("distribution breakdown must sum to the numerator")
            if any(v < 0 for v in self.breakdown.values()):
                raise ValueError("distribution buckets are non-negative counts")
        elif self.breakdown:
            raise ValueError("only distributions carry a breakdown")
        return self


class RuleApplicability(CPModel):
    """Per-rule evaluation counts (feed metrics and the 'not evaluable' reporting)."""

    rule_id: str
    evaluated: int = Field(ge=0, description="Subjects in scope (format and style filters passed).")
    not_applicable: int = Field(ge=0, description="Preconditions not True.")
    not_evaluable: int = Field(ge=0, description="Required evidence missing or UNAVAILABLE.")
    passed: int = Field(ge=0)
    findings: int = Field(ge=0, description="Subjects with >= 1 issue.")
    unknown: int = Field(ge=0, description="Conditions evaluated to unknown.")

    @model_validator(mode="after")
    def _sums(self) -> RuleApplicability:
        parts = self.not_applicable + self.not_evaluable + self.passed + self.findings + self.unknown
        if parts != self.evaluated:
            raise ValueError(
                "not_applicable + not_evaluable + passed + findings + unknown must equal evaluated"
            )
        return self
