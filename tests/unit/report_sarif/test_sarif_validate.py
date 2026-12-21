"""The vendored schema, the second validator and rejected mutations of valid logs."""

from __future__ import annotations

import copy
import hashlib
import json
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from citeproof.adapters.data import data_root, read_bytes
from citeproof.errors import InternalError
from citeproof.report.sarif import build_sarif
from citeproof.report.sarif_validate import (
    SCHEMA_RESOURCE,
    SCHEMA_SHA256,
    SCHEMA_SOURCE_URL,
    SarifSchema,
    SarifValidationError,
    ensure_valid,
    parse_log,
    spec_problems,
    validate,
)
from tests.unit.report_sarif.builders import bib_report, pdf_report

FIXTURES = Path(__file__).resolve().parent / "fixtures"

Log = dict[str, Any]


# --------------------------------------------------------------------------- vendored schema
def test_vendored_schema_is_the_recorded_oasis_file() -> None:
    data = read_bytes(SCHEMA_RESOURCE)
    assert hashlib.sha256(data).hexdigest() == SCHEMA_SHA256
    schema = json.loads(data)
    assert schema["$schema"] == "http://json-schema.org/draft-04/schema#"
    assert schema["id"] == SCHEMA_SOURCE_URL
    assert schema["properties"]["version"]["enum"] == ["2.1.0"]


def test_sources_manifest_lists_every_schema_file_with_hash_and_size() -> None:
    folder = data_root().joinpath("schemas")
    manifest = tomllib.loads(folder.joinpath("SOURCES.toml").read_text(encoding="utf-8"))
    listed = {f["path"]: f for f in manifest["file"]}
    present = sorted(
        p.name
        for p in folder.iterdir()
        if p.is_file() and not p.name.startswith(".") and p.name != "SOURCES.toml"
    )
    assert sorted(listed) == present
    for name, entry in listed.items():
        data = folder.joinpath(name).read_bytes()
        assert hashlib.sha256(data).hexdigest() == entry["sha256"]
        assert len(data) == entry["bytes"]
    assert listed["sarif-2.1.0.json"]["url"] == SCHEMA_SOURCE_URL
    assert listed["sarif-2.1.0.json"]["sha256"] == SCHEMA_SHA256


def test_schema_bytes_with_another_hash_are_refused() -> None:
    data = read_bytes(SCHEMA_RESOURCE)
    with pytest.raises(ValueError, match="sha256"):
        SarifSchema.from_bytes(data + b" ")
    SarifSchema.from_bytes(data + b" ", verify_sha256=False)  # still a valid schema


def test_minimal_logs_validate(sarif_schema: SarifSchema) -> None:
    assert validate({"version": "2.1.0", "runs": []}, sarif_schema) == ()
    log = {"version": "2.1.0", "runs": [{"tool": {"driver": {"name": "CiteProof"}}, "results": []}]}
    assert validate(log, sarif_schema) == ()


# ------------------------------------------------------------------ docs/research/10 example
def _note10_log() -> Log:
    """The docs/research/10 section 3.5 result in a run with the section 3.4 logical locations."""
    fx = json.loads((FIXTURES / "note10_section3_5.json").read_text(encoding="utf-8"))
    rules = [
        {"id": "CP-FMT-003", "shortDescription": {"text": "Page range format"}},
        fx["descriptor"],
        {"id": "CP-META-002", "shortDescription": {"text": "Title mismatch"}},
    ]
    return {
        "version": "2.1.0",
        "$schema": SCHEMA_SOURCE_URL,
        "runs": [
            {
                "tool": {"driver": {"name": "CiteProof", "rules": rules}},
                "columnKind": "unicodeCodePoints",
                "logicalLocations": fx["logicalLocations"],
                "results": [fx["result"]],
            }
        ],
    }


def test_note10_section_3_5_example_validates(sarif_schema: SarifSchema) -> None:
    log = _note10_log()
    assert log["runs"][0]["results"][0]["ruleIndex"] == 2
    assert sarif_schema.problems(log) == ()
    assert spec_problems(log) == ()
    ensure_valid(log, sarif_schema)


# --------------------------------------------------------------------------- mutations
def _r0(log: Log) -> Log:
    """The first result with a text region and a logical location."""
    result: Log = next(
        r
        for r in log["runs"][0]["results"]
        if "region" in r.get("locations", [{}])[0].get("physicalLocation", {})
        and r["locations"][0].get("logicalLocations")
    )
    return result


def _first_region(log: Log) -> Log:
    region: Log = _r0(log)["locations"][0]["physicalLocation"]["region"]
    return region


def _drop_baseline_on_one(log: Log) -> None:
    del log["runs"][0]["results"][-1]["baselineState"]


def _drop_suppressions_on_one(log: Log) -> None:
    del log["runs"][0]["results"][-1]["suppressions"]


def _wrong_rule_index(log: Log) -> None:
    result = next(r for r in log["runs"][0]["results"] if "ruleIndex" in r)
    result["ruleIndex"] = (result["ruleIndex"] + 1) % len(log["runs"][0]["tool"]["driver"]["rules"])


def _rule_index_out_of_range(log: Log) -> None:
    result = next(r for r in log["runs"][0]["results"] if "ruleIndex" in r)
    result["ruleIndex"] = len(log["runs"][0]["tool"]["driver"]["rules"])


def _rule_reference_disagrees(log: Log) -> None:
    result = next(r for r in log["runs"][0]["results"] if "ruleIndex" in r)
    result["rule"] = {"id": result["ruleId"], "index": result["ruleIndex"] + 1}


def _no_column_kind(log: Log) -> None:
    del log["runs"][0]["columnKind"]


def _utf16_column_kind(log: Log) -> None:
    log["runs"][0]["columnKind"] = "utf16CodeUnits"


def _empty_region(log: Log) -> None:
    _first_region(log).clear()
    _first_region(log)["properties"] = {"page": 1}


def _region_ends_before_start(log: Log) -> None:
    region = _first_region(log)
    region["endLine"] = region["startLine"] - 1 if region["startLine"] > 1 else 0


def _column_ends_before_start(log: Log) -> None:
    region = _first_region(log)
    region.update({"startLine": 3, "endLine": 3, "startColumn": 9, "endColumn": 4})


def _absent_kind_with_level(log: Log) -> None:
    _r0(log)["kind"] = "pass"
    _r0(log)["level"] = "error"


def _logical_index_out_of_range(log: Log) -> None:
    ref = _r0(log)["locations"][0]["logicalLocations"][0]
    ref["index"] = len(log["runs"][0]["logicalLocations"])


def _logical_name_disagrees(log: Log) -> None:
    _r0(log)["locations"][0]["logicalLocations"][0]["fullyQualifiedName"] = "someone.else"


def _parent_cycle(log: Log) -> None:
    table = log["runs"][0]["logicalLocations"]
    table[0]["parentIndex"] = 1
    table[1]["parentIndex"] = 0


def _parent_self(log: Log) -> None:
    log["runs"][0]["logicalLocations"][0]["parentIndex"] = 0


def _table_index_wrong(log: Log) -> None:
    log["runs"][0]["logicalLocations"][0]["index"] = 5


def _artifact_index_wrong(log: Log) -> None:
    _r0(log)["locations"][0]["physicalLocation"]["artifactLocation"]["index"] = 7


def _artifact_uri_disagrees(log: Log) -> None:
    _r0(log)["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] = "other.bib"


def _empty_location(log: Log) -> None:
    _r0(log)["locations"] = [{}]


def _duplicate_related_ids(log: Log) -> None:
    loc = {"physicalLocation": {"artifactLocation": {"uri": "refs.bib"}, "region": {"startLine": 1}}}
    loc2 = {"physicalLocation": {"artifactLocation": {"uri": "refs.bib"}, "region": {"startLine": 2}}}
    _r0(log)["relatedLocations"] = [{"id": 0, **loc}, {"id": 0, **loc2}]


def _unversioned_fingerprint(log: Log) -> None:
    _r0(log)["partialFingerprints"]["citeproofIdentity"] = "abc"


def _empty_message(log: Log) -> None:
    _r0(log)["message"]["text"] = "  "


SPEC_MUTATIONS: dict[str, tuple[Callable[[Log], None], str]] = {
    "one result without baselineState": (_drop_baseline_on_one, "3.27.24"),
    "one result without suppressions": (_drop_suppressions_on_one, "3.27.23"),
    "wrong ruleIndex": (_wrong_rule_index, "3.27.6"),
    "ruleIndex out of range": (_rule_index_out_of_range, "3.27.6"),
    "rule.index differs from ruleIndex": (_rule_reference_disagrees, "3.52.5"),
    "columnKind missing": (_no_column_kind, "3.14.27"),
    "columnKind in UTF-16 units": (_utf16_column_kind, "3.14.27"),
    "region without start": (_empty_region, "3.30.1"),
    "region ends before it starts": (_region_ends_before_start, "3.30.2"),
    "column ends before it starts": (_column_ends_before_start, "3.30.2"),
    "kind pass with level error": (_absent_kind_with_level, "3.27.10"),
    "logical index out of range": (_logical_index_out_of_range, "3.33.3"),
    "logical name differs from cached": (_logical_name_disagrees, "3.33.3"),
    "parentIndex cycle": (_parent_cycle, "3.33.8"),
    "parentIndex names itself": (_parent_self, "3.33.8"),
    "run-level index not its position": (_table_index_wrong, "3.33.3"),
    "artifact index out of range": (_artifact_index_wrong, "3.4.5"),
    "artifact uri differs from run.artifacts": (_artifact_uri_disagrees, "3.4.5"),
    "location without physical or logical part": (_empty_location, "3.28.4"),
    "duplicate related location ids": (_duplicate_related_ids, "3.28.2"),
    "unversioned partialFingerprints key": (_unversioned_fingerprint, "3.27.17"),
    "empty message text": (_empty_message, "3.11.8"),
}


def _baseline_log() -> Log:
    return build_sarif(bib_report(baseline=True))


@pytest.mark.parametrize("name", sorted(SPEC_MUTATIONS))
def test_spec_mutation_is_rejected(name: str, sarif_schema: SarifSchema) -> None:
    mutate, section = SPEC_MUTATIONS[name]
    log = _baseline_log()
    assert validate(log, sarif_schema) == ()
    mutated = copy.deepcopy(log)
    mutate(mutated)
    problems = validate(mutated, sarif_schema)
    assert problems, name
    assert section in {p.section for p in problems if p.source == "spec"}, [str(p) for p in problems]
    with pytest.raises(SarifValidationError) as exc:
        ensure_valid(mutated, sarif_schema)
    assert isinstance(exc.value, InternalError)
    assert exc.value.problems == problems


def test_note10_mutations_from_the_acceptance_list_are_rejected(sarif_schema: SarifSchema) -> None:
    log = _note10_log()
    second = copy.deepcopy(_r0(log))
    second["partialFingerprints"] = {"citeproofIdentity/v1": "1" * 32, "citeproofValue/v1": "2" * 32}
    log["runs"][0]["results"].append(second)
    assert validate(log, sarif_schema) == ()

    no_baseline = copy.deepcopy(log)
    del no_baseline["runs"][0]["results"][1]["baselineState"]
    assert [p.section for p in validate(no_baseline, sarif_schema)] == ["3.27.24"]

    wrong_index = copy.deepcopy(log)
    wrong_index["runs"][0]["results"][0]["ruleIndex"] = 1
    problems = validate(wrong_index, sarif_schema)
    assert [p.section for p in problems] == ["3.27.6"]
    assert "CP-META-001" in problems[0].message and "CP-META-002" in problems[0].message


SCHEMA_MUTATIONS: dict[str, Callable[[Log], None]] = {
    "version 2.0.0": lambda log: log.__setitem__("version", "2.0.0"),
    "result without message": lambda log: _r0(log).pop("message"),
    "level warn": lambda log: _r0(log).__setitem__("level", "warn"),
    "startColumn 0": lambda log: _first_region(log).__setitem__("startColumn", 0),
    "suppression kind inline": lambda log: next(r for r in log["runs"][0]["results"] if r["suppressions"])[
        "suppressions"
    ][0].__setitem__("kind", "inline"),
    "baselineState fixed": lambda log: _r0(log).__setitem__("baselineState", "fixed"),
    "partialFingerprints int value": lambda log: _r0(log)["partialFingerprints"].__setitem__("x/v1", 1),
    "driver without name": lambda log: log["runs"][0]["tool"]["driver"].pop("name"),
    "duplicate tags": lambda log: log["runs"][0]["tool"]["driver"]["rules"][0]["properties"].__setitem__(
        "tags", ["a", "a"]
    ),
    "unknown top-level property": lambda log: log.__setitem__("foo", 1),
}


@pytest.mark.parametrize("name", sorted(SCHEMA_MUTATIONS))
def test_schema_mutation_is_rejected(name: str, sarif_schema: SarifSchema) -> None:
    log = _baseline_log()
    _r0(log)["locations"] = [
        {
            "physicalLocation": {
                "artifactLocation": {"uri": "refs.bib"},
                "region": {"startLine": 2, "startColumn": 3},
            }
        }
    ]
    assert validate(log, sarif_schema) == ()
    SCHEMA_MUTATIONS[name](log)
    problems = validate(log, sarif_schema)
    assert any(p.source == "schema" for p in problems), name


def test_problems_carry_json_pointers(sarif_schema: SarifSchema) -> None:
    log = _baseline_log()
    _drop_baseline_on_one(log)
    _r0(log)["level"] = "warn"
    problems = validate(log, sarif_schema)
    last = len(log["runs"][0]["results"]) - 1
    assert [(p.source, p.path) for p in problems] == [
        ("schema", "/runs/0/results/2/level"),
        ("spec", f"/runs/0/results/{last}"),
    ]
    assert "SARIF 3.27.24" in str(problems[1])


# --------------------------------------------------------------------------- byte input
def test_bytes_are_parsed_strictly(sarif_schema: SarifSchema) -> None:
    good = json.dumps({"version": "2.1.0", "runs": []}).encode()
    assert validate(good, sarif_schema) == ()
    for bad in (
        b'{"version":"2.1.0","version":"2.1.0","runs":[]}',
        b'{"version":"2.1.0","runs":[],"x":NaN}',
        b"\xff\xfe",
        b"{",
    ):
        (problem,) = validate(bad, sarif_schema)
        assert problem.source == "json"
    with pytest.raises(ValueError, match="duplicate"):
        parse_log(b'{"a":1,"a":2}')


def test_spec_validator_tolerates_malformed_input() -> None:
    assert [p.message for p in spec_problems([])] == ["a SARIF log is a JSON object"]
    odd = {"runs": [{"tool": 1, "results": [{"ruleIndex": "x", "locations": "nope"}, 5]}, "run"]}
    assert [p.section for p in spec_problems(odd)] == ["3.27.6"]


def test_column_kind_check_can_accept_either_unit() -> None:
    log = _baseline_log()
    _utf16_column_kind(log)
    assert spec_problems(log, column_kind=None) == ()


def test_a_pdf_run_with_text_inputs_is_valid(sarif_schema: SarifSchema) -> None:
    assert validate(build_sarif(pdf_report()), sarif_schema) == ()
