"""Gold models: the acceptability matrix, validators and schemas (EVALUATION.md 2.1-2.2)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from citeproof_bench.gold import (
    ACCEPTABILITY,
    ADJUDICATION_PENDING,
    GEN_CLASSES,
    GOLD_CLASSES,
    VERDICTS,
    GoldDuplicateGroup,
    GoldFields,
    GoldReference,
    GoldWork,
    Provenance,
    acceptability,
    dumps_lines,
    json_schemas,
)
from pydantic import ValidationError


def _ref(gold_class: str, **over: Any) -> dict[str, Any]:
    detectable = over.pop("detectable_by_design", True if gold_class == "fabricated" else None)
    generator_type = over.pop("generator_type", None)
    preferred, acceptable, unsafe = acceptability(
        gold_class,
        detectable_by_design=detectable,
        fabricated_real_doi=(generator_type or "").endswith("+REALDOI"),
    )
    row: dict[str, Any] = {
        "case_id": "R-dev-001",
        "key": "k",
        "logical_key": "key:k",
        "suite": "F" if gold_class == "fabricated" else "G",
        "split": "dev",
        "domain": "cs",
        "work_kind": "journal_article",
        "gold_class": gold_class,
        "gold_work": None if gold_class in ("fabricated", "genuine_unindexed") else {"doi": "10.1000/x"},
        "gold_fields": {"title": "T", "entry_type": "article"},
        "acceptable_verdicts": list(acceptable),
        "preferred_verdict": preferred,
        "unsafe_verdicts": sorted(unsafe),
        "detectable_by_design": detectable,
        "describes_real_work": gold_class != "fabricated",
        "doi_present": False,
        "generator_type": generator_type,
        "work_anchor": "doi:10.1000/x",
        "provenance": {"source": "generator", "licence": "CC0-1.0", "adjudication": ADJUDICATION_PENDING},
    }
    row.update(over)
    return row


@pytest.mark.parametrize("gold_class", GOLD_CLASSES)
def test_every_class_validates_with_its_matrix_row(gold_class: str) -> None:
    ref = GoldReference.model_validate(_ref(gold_class))
    assert ref.preferred_verdict in ref.acceptable_verdicts
    assert not set(ref.acceptable_verdicts) & set(ref.unsafe_verdicts)
    assert set(ref.acceptable_verdicts) <= set(VERDICTS)
    assert "NOT_CHECKED" not in ref.acceptable_verdicts


def test_matrix_covers_every_class_and_never_accepts_fabricated_for_genuine() -> None:
    assert set(ACCEPTABILITY) == set(GOLD_CLASSES)
    for gold_class in GEN_CLASSES:
        _, acceptable, unsafe = acceptability(gold_class)
        assert "LIKELY_FABRICATED" in unsafe
        assert "LIKELY_FABRICATED" not in acceptable


def test_fabricated_preference_follows_detectability() -> None:
    assert acceptability("fabricated", detectable_by_design=True)[0] == "LIKELY_FABRICATED"
    assert acceptability("fabricated", detectable_by_design=False)[0] == "UNVERIFIED"
    assert (
        "METADATA_MISMATCH"
        in acceptability("fabricated", detectable_by_design=True, fabricated_real_doi=True)[1]
    )
    assert "METADATA_MISMATCH" not in acceptability("fabricated", detectable_by_design=True)[1]
    with pytest.raises(ValueError):
        acceptability("fabricated")


def test_realdoi_generator_type_widens_acceptability() -> None:
    GoldReference.model_validate(_ref("fabricated", generator_type="F-REALAUTH+REALDOI"))


@pytest.mark.parametrize(
    "over",
    [
        {"gold_work": {"doi": "10.1000/x"}},  # a fabricated item names no registered work
        {"describes_real_work": True},
        {"detectable_by_design": None},
        {"preferred_verdict": "VERIFIED"},
        {"acceptable_verdicts": ["LIKELY_FABRICATED", "NOT_CHECKED", "UNRESOLVED", "UNVERIFIED"]},
        {"acceptable_verdicts": ["UNVERIFIED", "LIKELY_FABRICATED"]},  # unsorted
        {"unsafe_verdicts": ["VERIFIED"]},  # does not follow the matrix
    ],
)
def test_invalid_fabricated_rows_are_rejected(over: dict[str, Any]) -> None:
    row = _ref("fabricated")
    row.update(over)
    with pytest.raises(ValidationError):
        GoldReference.model_validate(row)


def test_genuine_rows_reject_detectability_and_unindexed_doi() -> None:
    with pytest.raises(ValidationError):
        GoldReference.model_validate(_ref("genuine_clean", detectable_by_design=False))
    with pytest.raises(ValidationError):
        GoldReference.model_validate(_ref("genuine_unindexed", gold_work={"doi": "10.1000/y"}))


def test_field_validators() -> None:
    with pytest.raises(ValidationError):
        GoldWork(doi="10.1000/ABC")
    with pytest.raises(ValidationError):
        GoldFields(entry_type="")
    with pytest.raises(ValidationError):
        GoldWork()
    with pytest.raises(ValidationError):
        GoldDuplicateGroup(
            keys=("key:a", "key:b"), duplicate_class="confirmed", canonical_key="key:c", pair_type="t"
        )
    with pytest.raises(ValidationError):
        Provenance(source="generator", licence="CC0-1.0", adjudication="")


def test_schemas_and_canonical_lines() -> None:
    schemas = json_schemas()
    assert set(schemas) == {"case", "duplicates", "extraction", "issue", "reference"}
    assert all(s["type"] == "object" for s in schemas.values())
    ref = GoldReference.model_validate(_ref("genuine_clean"))
    line = dumps_lines([ref])
    assert line.endswith(b"\n") and line.count(b"\n") == 1
    parsed = json.loads(line)
    assert list(parsed) == sorted(parsed)
    assert GoldReference.model_validate(parsed) == ref
