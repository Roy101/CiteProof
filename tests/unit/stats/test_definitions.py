"""Packaged metric definitions: parsing, agreement with docs/STATISTICS.md, no weights."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from ruamel.yaml import YAML

from citeproof.core.stats.compute import SUPPORTED_POPULATIONS
from citeproof.core.stats.definitions import (
    CATALOGUE_KEYS,
    MetricDefinitionError,
    parse_metric_definition,
    parse_metric_definitions,
)
from citeproof.model.enums import Population
from citeproof.pipeline.stages.stats import load_metric_definitions
from tests.unit.stats.helpers import METRICS_DIR, ROOT, definitions

STATISTICS_MD = ROOT / "docs" / "STATISTICS.md"
POP = {"E": Population.ORIGINAL_ENTRIES, "U": Population.UNIQUE_PUBLICATIONS}


def _catalogue_table() -> dict[str, dict[str, Any]]:
    """Rows of the section 4 overview table of docs/STATISTICS.md."""
    text = STATISTICS_MD.read_text(encoding="utf-8")
    section = text.split("## 4. Catalogue overview", 1)[1].split("### 4.1", 1)[0]
    rows: dict[str, dict[str, Any]] = {}
    for line in section.splitlines():
        m = re.match(r"^\| `([a-z_]+)` \| (\w+) \| (\w+) \| ([EU, ]+) \| ([^|]+) \|", line)
        if not m:
            continue
        key, kind, unit, pops, strat = m.groups()
        rows[key] = {
            "kind": kind,
            "unit": unit,
            "populations": tuple(POP[p.strip()] for p in pops.split(",")),
            "stratified_by": tuple(s.strip() for s in strat.split(",")) if strat.strip() != "\u2013" else (),
        }
    return rows


def test_catalogue_keys_match_the_document() -> None:
    table = _catalogue_table()
    assert list(table) == list(CATALOGUE_KEYS)
    assert len(CATALOGUE_KEYS) == 23


def test_one_yaml_file_per_metric() -> None:
    names = sorted(p.name for p in METRICS_DIR.glob("*.yaml"))
    assert names == sorted(f"{k}.yaml" for k in CATALOGUE_KEYS)
    assert {d.key for d in definitions()} == set(CATALOGUE_KEYS)


@pytest.mark.parametrize("key", CATALOGUE_KEYS)
def test_definition_agrees_with_the_catalogue(key: str) -> None:
    row = _catalogue_table()[key]
    d = next(x for x in definitions() if x.key == key)
    assert d.kind == row["kind"]
    assert d.unit.value == row["unit"]
    assert d.populations == row["populations"]
    assert d.stratified_by == row["stratified_by"]
    assert d.version == "1.0.0"
    assert d.definition and d.applicability and d.missing_data_policy
    assert d.numerator.id == "A"
    if d.kind == "count":
        assert d.denominator is None and d.measurement_function == "X = A"
    else:
        assert d.denominator is not None and d.denominator.id == "B"
    assert d.populations == SUPPORTED_POPULATIONS[key]
    assert d.emits_total is (key != "provider_outcome_distribution")


def test_completeness_metrics_carry_the_iso_characteristic() -> None:
    tagged = {d.key for d in definitions() if d.iso25012_characteristic == "completeness"}
    assert tagged == {"doi_coverage", "field_completeness", "entry_completeness"}


def _walk_keys(node: Any) -> list[str]:
    if isinstance(node, dict):
        return [str(k) for k in node] + [k for v in node.values() for k in _walk_keys(v)]
    if isinstance(node, list):
        return [k for v in node for k in _walk_keys(v)]
    return []


def test_no_packaged_metric_has_a_weight_key() -> None:
    """No weighted or composite scores (docs/STATISTICS.md section 7)."""
    yaml = YAML(typ="safe", pure=True)
    files = sorted(METRICS_DIR.iterdir())
    assert files
    for path in files:
        if path.name.startswith("."):
            continue
        keys = _walk_keys(yaml.load(path.read_text(encoding="utf-8")))
        assert not [k for k in keys if "weight" in k.casefold()], path.name


def test_packaged_definitions_load_through_the_data_adapter() -> None:
    assert load_metric_definitions() == definitions()


def _yaml(**over: str) -> str:
    base = {
        "key": "doi_coverage",
        "name": "DOI coverage",
        "version": "1.0.0",
        "unit": "entry",
        "kind": "ratio",
        "populations": "[original_entries]",
        "definition": "d",
        "measurement_function": "X = A / B",
        "numerator": "{id: A, description: a}",
        "denominator": "{id: B, description: b}",
        "applicability": "a",
        "missing_data_policy": "m",
    }
    base.update(over)
    return "".join(f"{k}: {v}\n" for k, v in base.items() if v != "")


def test_parse_valid_definition() -> None:
    d = parse_metric_definition(_yaml(), "doi_coverage.yaml")
    assert d.key == "doi_coverage" and d.denominator is not None


@pytest.mark.parametrize(
    ("text", "name", "problem"),
    [
        (_yaml(), "other.yaml", "file name must be doi_coverage.yaml"),
        (_yaml(weight="2"), "doi_coverage.yaml", "weighted metrics are not allowed"),
        (_yaml(numerator="{id: A, description: a, weights: {x: 1}}"), "doi_coverage.yaml", "weighted"),
        (_yaml(denominator=""), "doi_coverage.yaml", "ratio metrics need a denominator"),
        (_yaml(populations="[unique_publications, original_entries]"), "doi_coverage.yaml", "sorted"),
        (_yaml(kind="score"), "doi_coverage.yaml", "kind"),
        ("- a list\n", "doi_coverage.yaml", "must be a YAML mapping"),
        ("key: [unclosed\n", "doi_coverage.yaml", "invalid YAML"),
        (_yaml(extra="x"), "doi_coverage.yaml", "extra"),
    ],
)
def test_parse_rejects(text: str, name: str, problem: str) -> None:
    with pytest.raises(MetricDefinitionError, match=re.escape(problem)):
        parse_metric_definition(text, name)


def test_duplicate_keys_are_rejected(tmp_path: Path) -> None:
    with pytest.raises(MetricDefinitionError, match="also defined"):
        parse_metric_definitions([("a/doi_coverage.yaml", _yaml()), ("b/doi_coverage.yaml", _yaml())])


def test_definitions_are_sorted_by_key() -> None:
    keys = [d.key for d in definitions()]
    assert keys == sorted(keys)
