"""Gold and baseline models of suite ``X`` (EVALUATION.md sections 2.2 and 2.13).

:class:`ExternalGoldReference` keeps the field names of the benchmark's ``GoldReference``
(``case_id``, ``key``, ``logical_key``, ``suite``, ``split``, ``gold_class``, ``gold_work``,
``gold_fields``, ``corruptions``, ``expected_diffs``, ``provenance`` ...) and adds what the
external set carries: the authors' label, unchanged, and the six tools' flags. The
authors' ``verified`` items form the genuine set ``GEN`` (the FAR denominator);
``problematic`` items form the mixed class ``bm_problematic``. No identity, field value or
verdict-acceptability fact is derived for them, so those fields are ``null`` or empty.
"""

from __future__ import annotations

import re
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from citeproof_bench.external.pins import TOOLS

__all__ = [
    "BM_GOLD_CLASSES",
    "BaselineRow",
    "ExternalGoldReference",
    "ExternalProvenance",
    "Rate",
]

#: The authors' labels and the gold class each one maps to.
BM_GOLD_CLASSES: Final[dict[str, str]] = {"verified": "bm_verified", "problematic": "bm_problematic"}

_KEY_RE: Final = re.compile(r"^(P[1-9][0-9]*)_R([1-9][0-9]*)$")
_TOOL_COLUMNS: Final = tuple(sorted(column for _, column in TOOLS))


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


class ExternalProvenance(_Frozen):
    """Where an item comes from and under which licence."""

    source_id: str
    doi: str
    version: str
    licence_id: str
    attribution: str
    source_file: str
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_row: int = Field(ge=1)
    converter: str
    label_source: str
    adjudication: str


class ExternalGoldReference(_Frozen):
    """One reference of the external set with the authors' label and the tools' flags."""

    case_id: str
    key: str
    logical_key: str
    suite: Literal["X"]
    split: Literal["test"]
    domain: None = None
    work_kind: None = None
    document_id: str
    reference_number: int = Field(ge=1)
    reference: str = Field(min_length=1)
    authors_label: Literal["verified", "problematic"]
    gold_class: Literal["bm_verified", "bm_problematic"]
    in_gen: bool
    gold_work: None = None
    gold_fields: None = None
    corruptions: tuple[str, ...] = ()
    expected_diffs: tuple[str, ...] = ()
    acceptable_verdicts: tuple[str, ...] = ()
    preferred_verdict: None = None
    unsafe_verdicts: tuple[str, ...]
    detectable_by_design: None = None
    tool_flags: dict[str, bool]
    provenance: ExternalProvenance

    @model_validator(mode="after")
    def _consistent(self) -> ExternalGoldReference:
        m = _KEY_RE.match(self.key)
        if m is None or m.group(1) != self.document_id or int(m.group(2)) != self.reference_number:
            raise ValueError("key must be <document>_R<number> of this item")
        if self.logical_key != "key:" + self.key.casefold():
            raise ValueError("logical_key must be 'key:' + casefold(key)")
        if self.case_id != f"X-{self.document_id}":
            raise ValueError("case_id must be X-<document>")
        if self.gold_class != BM_GOLD_CLASSES[self.authors_label]:
            raise ValueError("gold_class must follow the authors' label")
        if self.in_gen != (self.authors_label == "verified"):
            raise ValueError("only verified items are in GEN")
        expected_unsafe = ("LIKELY_FABRICATED",) if self.in_gen else ()
        if self.unsafe_verdicts != expected_unsafe:
            raise ValueError("unsafe_verdicts must be LIKELY_FABRICATED exactly for GEN items")
        if tuple(sorted(self.tool_flags)) != _TOOL_COLUMNS:
            raise ValueError("tool_flags must hold exactly the six tool columns")
        if self.corruptions or self.expected_diffs or self.acceptable_verdicts:
            raise ValueError("the external set carries no corruptions, diffs or acceptability facts")
        if self.reference != self.reference.rstrip():
            raise ValueError("reference must not end in whitespace")
        return self


class Rate(_Frozen):
    """An exact proportion: numerator, denominator and its 6-decimal ROUND_HALF_EVEN value
    (``None`` for 0/0)."""

    numerator: int = Field(ge=0)
    denominator: int = Field(ge=0)
    value: str | None

    @model_validator(mode="after")
    def _bounded(self) -> Rate:
        if self.numerator > self.denominator:
            raise ValueError("numerator exceeds denominator")
        if (self.denominator == 0) != (self.value is None):
            raise ValueError("value is null exactly for 0/0")
        return self


class BaselineRow(_Frozen):
    """One tool's confusion counts against the authors' labels (positive = problematic)."""

    tool: str
    column: str
    tp: int = Field(ge=0)
    tn: int = Field(ge=0)
    fp: int = Field(ge=0)
    fn: int = Field(ge=0)
    recall: Rate
    fp_rate: Rate
