"""Shape of the SARIF export: rules, results, locations, fingerprints, run properties."""

from __future__ import annotations

import json
from typing import Any

import pytest

from citeproof.model.base import canonical_dumps
from citeproof.model.manifest import Report
from citeproof.report.sarif import (
    COLUMN_KIND,
    FP_IDENTITY,
    FP_VALUE,
    SARIF_SCHEMA_URI,
    TOOL_NAME,
    artifact_uri,
    build_sarif,
    to_sarif,
)
from tests.unit.report_sarif.builders import BIB_ID, bib_report, empty_report, pdf_only_report, pdf_report


def _run(report: Report) -> dict[str, Any]:
    run: dict[str, Any] = build_sarif(report)["runs"][0]
    return run


def _by_rule(run: dict[str, Any], rule_id: str) -> dict[str, Any]:
    found: list[dict[str, Any]] = [r for r in run["results"] if r["ruleId"] == rule_id]
    (result,) = found
    return result


def test_envelope_and_driver() -> None:
    log = build_sarif(bib_report())
    assert log["version"] == "2.1.0"
    assert log["$schema"] == SARIF_SCHEMA_URI
    (run,) = log["runs"]
    driver = run["tool"]["driver"]
    assert driver["name"] == TOOL_NAME
    assert driver["version"] == driver["semanticVersion"] == "1.0.0"
    assert run["automationDetails"] == {"id": "citeproof/check/"}
    assert run["columnKind"] == COLUMN_KIND == "unicodeCodePoints"


def test_rules_are_reporting_descriptors() -> None:
    report = bib_report()
    rules = _run(report)["tool"]["driver"]["rules"]
    assert [r["id"] for r in rules] == [d.id for d in report.rules]
    meta = next(r for r in rules if r["id"] == "CP-META-002")
    assert meta["name"] == "title-mismatch"
    assert meta["shortDescription"] == {"text": "Title mismatch"}
    assert meta["fullDescription"] == meta["help"] == {"text": "Title mismatch."}
    assert meta["helpUri"] == "https://example.org/rules/CP-META-002"
    assert meta["defaultConfiguration"] == {"enabled": True, "level": "warning"}
    assert meta["properties"]["tags"] == ["metadata", "title"]  # category + tags, unique and sorted
    assert meta["properties"]["problem.severity"] == "warning"
    assert meta["deprecatedIds"] == ["CP-META-099"]
    old = next(r for r in rules if r["id"] == "CP-META-099")
    assert old["properties"]["citeproof/deprecated"] is True
    assert old["properties"]["citeproof/replacedBy"] == ["CP-META-002"]
    off = next(r for r in rules if r["id"] == "CP-EXT-001")
    assert off["defaultConfiguration"] == {"enabled": False, "level": "none"}
    assert off["properties"]["citeproof/effectiveSeverity"] == "info"
    assert off["properties"]["problem.severity"] == "recommendation"
    style = next(r for r in rules if r["id"] == "CP-STYLE-005")
    assert style["defaultConfiguration"]["level"] == "note"
    assert style["properties"]["citeproof/effectiveSeverity"] == "warning"


def test_results_follow_issue_order_with_levels_and_rule_indexes() -> None:
    report = bib_report()
    run = _run(report)
    assert [r["ruleId"] for r in run["results"]] == [i.rule_id for i in report.result.issues]
    rules = run["tool"]["driver"]["rules"]
    for result, issue in zip(run["results"], report.result.issues, strict=True):
        assert result["partialFingerprints"] == {
            FP_IDENTITY: issue.fingerprints.identity,
            FP_VALUE: issue.fingerprints.value,
        }
        assert result["message"]["text"] == issue.message
        if "ruleIndex" in result:
            assert rules[result["ruleIndex"]]["id"] == result["ruleId"]
    assert "ruleIndex" not in _by_rule(run, "X-LOCAL-001")  # no descriptor: SARIF 3.27.6
    assert _by_rule(run, "CP-STAT-001")["level"] == "error"
    assert _by_rule(run, "CP-STYLE-005")["level"] == "warning"  # effective severity
    assert _by_rule(run, "X-LOCAL-001")["level"] == "note"


def test_text_location_has_region_bytes_and_artifact_index() -> None:
    run = _run(bib_report())
    (loc,) = _by_rule(run, "CP-META-002")["locations"]
    assert loc["physicalLocation"] == {
        "artifactLocation": {"uri": "refs.bib", "index": 0},
        "region": {
            "startLine": 16,
            "startColumn": 11,
            "endLine": 16,
            "endColumn": 36,
            "byteOffset": 300,
            "byteLength": 26,
        },
    }
    assert run["artifacts"] == [
        {
            "location": {"uri": "refs.bib"},
            "length": 400,
            "hashes": {"sha-256": BIB_ID},
            "roles": ["analysisTarget"],
            "encoding": "utf-8",
            "properties": {"citeproof/format": "bibtex", "citeproof/role": "bibliography"},
        }
    ]


def test_logical_locations_entry_object_and_field_property() -> None:
    run = _run(bib_report())
    table = run["logicalLocations"]
    assert [t["index"] for t in table] == list(range(len(table)))
    by_fqn = {t["fullyQualifiedName"]: t for t in table}
    muller = by_fqn["müller2019"]
    assert muller["kind"] == "object" and muller["name"] == "müller2019"
    assert muller["properties"]["citeproof/entryType"] == "article"
    title = by_fqn["müller2019.title"]
    assert title == {
        "index": title["index"],
        "kind": "property",
        "name": "title",
        "fullyQualifiedName": "müller2019.title",
        "parentIndex": muller["index"],
    }
    # A repeated key keeps its own node: "#1" marks the second occurrence.
    assert by_fqn["Smith2020"]["properties"]["citeproof/logicalKey"] == "key:smith2020"
    assert by_fqn["smith2020#1"]["name"] == "smith2020"
    ref = _by_rule(run, "CP-META-002")["locations"][0]["logicalLocations"]
    assert ref == [{"index": title["index"], "fullyQualifiedName": "müller2019.title"}]
    # Parents precede their fields and every node is referenced by some result.
    referenced = {
        ll["index"]
        for r in run["results"]
        for loc in r.get("locations", ())
        for ll in loc.get("logicalLocations", ())
    }
    parents = {t["parentIndex"] for t in table if "parentIndex" in t}
    assert referenced | parents == set(range(len(table)))


def test_document_level_issue_has_no_location() -> None:
    result = _by_rule(_run(bib_report()), "CP-COV-003")
    assert "locations" not in result
    assert "citeproof/key" not in result["properties"]


def test_related_locations_are_unique_with_ids() -> None:
    result = _by_rule(_run(bib_report()), "CP-SYN-004")
    related = result["relatedLocations"]
    assert [r["id"] for r in related] == [0]  # the duplicated related location is emitted once
    assert related[0]["physicalLocation"]["region"]["startLine"] == 1


def test_suppressions_and_baseline_state_all_or_none() -> None:
    run = _run(bib_report())
    assert all(r["suppressions"] is not None for r in run["results"])
    assert all("baselineState" not in r for r in run["results"])
    (sup,) = _by_rule(run, "CP-STYLE-005")["suppressions"]
    assert sup["kind"] == "inSource"
    assert sup["status"] == "accepted"
    assert sup["justification"] == "publisher requires the resolver URL"
    assert sup["location"]["physicalLocation"]["region"]["startLine"] == 13
    assert _by_rule(run, "CP-STAT-001")["suppressions"] == []

    with_baseline = _run(bib_report(baseline=True))
    states = [r["baselineState"] for r in with_baseline["results"]]
    assert sorted(set(states)) == ["absent", "new", "unchanged", "updated"]
    absent = _by_rule(with_baseline, "CP-DUP-001")
    assert absent["baselineState"] == "absent"
    assert absent["kind"] == "pass" and absent["level"] == "none"
    assert absent["locations"] == [{"logicalLocations": [{"index": 0, "fullyQualifiedName": "lee2019"}]}]


def test_correction_is_described_in_properties_without_fixes() -> None:
    result = _by_rule(_run(bib_report()), "CP-META-002")
    assert "fixes" not in result
    props = result["properties"]
    assert props["citeproof/original"] == "{Deep} Learning"
    assert props["citeproof/expected"] == "Deep Learning in Practice"
    assert props["citeproof/correctionPolicy"] == "suggest"
    (diff,) = props["citeproof/correction"]["diffs"]
    assert diff["op"] == "change"
    assert (diff["before"], diff["after"]) == ("{Deep} Learning", "{Deep} Learning in Practice")
    assert diff["basis"] == "identifier_lookup"
    assert props["citeproof/evidence"][0]["provider"] == "crossref"
    assert props["citeproof/trace"][0]["detail"] == "score=0.774194"


def test_pdf_location_has_page_and_bbox_without_text_region() -> None:
    run = _run(pdf_report())
    result = _by_rule(run, "CP-EXT-001")
    (loc,) = result["locations"]
    phys = loc["physicalLocation"]
    assert "region" not in phys  # a PDF is binary: no text region (SARIF 3.30.1)
    assert phys["artifactLocation"]["uri"] == "paper.pdf"
    assert phys["properties"] == {
        "citeproof/page": 9,
        "citeproof/pageLabel": "ix",
        "citeproof/regions": [
            {"page": 9, "x0": 7200, "top": 60000, "x1": 54000, "bottom": 61250, "unit": "centipoint"},
            {"page": 10, "x0": 7200, "top": 7200, "x1": 30000, "bottom": 8000, "unit": "centipoint"},
        ],
    }
    entry = run["logicalLocations"][loc["logicalLocations"][0]["index"]]
    assert entry["name"] == "[12]"  # printed label for display
    assert entry["fullyQualifiedName"] == "pdf:0123456789abcdef"  # content-derived identity


def test_paths_are_percent_encoded_relative_uris() -> None:
    run = _run(pdf_report())
    cite = _by_rule(run, "CP-COV-001")["locations"][0]
    assert cite["physicalLocation"]["artifactLocation"]["uri"] == "chapters/intro%20part.tex"
    assert cite["logicalLocations"][0]["fullyQualifiedName"] == "ghost2021"
    assert artifact_uri("refs/Müller & co.bib") == "refs/M%C3%BCller%20&%20co.bib"
    assert artifact_uri("a:b/refs.bib") == "./a:b/refs.bib"  # never read as a URI scheme
    assert artifact_uri("x/a:b.bib") == "x/a:b.bib"


def test_column_kind_only_with_text_artifacts() -> None:
    assert "columnKind" in _run(pdf_report())
    assert "columnKind" not in _run(pdf_only_report())
    assert _run(empty_report())["columnKind"] == "unicodeCodePoints"


def test_run_properties_record_the_manifest_without_volatile_or_private_fields() -> None:
    report = bib_report()
    props = _run(report)["properties"]
    m = report.manifest
    assert props["citeproof/configHash"] == m.config_hash
    assert props["citeproof/rulesHash"] == m.rules_hash
    assert props["citeproof/snapshotId"] == m.snapshot_id
    assert props["citeproof/resultHash"] == m.result_hash
    assert props["citeproof/asOfDate"] == "2026-12-11"
    assert props["citeproof/command"] == "check"
    assert props["citeproof/mode"] == "replay"
    assert props["citeproof/providersEnabled"] == ["crossref", "doi_ra"]
    assert props["citeproof/state"]["baseline_sha256"] == m.state.baseline_sha256
    versions = props["citeproof/versions"]
    assert versions["packages"] == {"bibtexparser": "2.0.0b8", "rapidfuzz": "3.14.3"}
    assert versions["engines"][0]["name"] == "bibtex"
    assert versions["python"] == "3.12.15" and versions["unicodedata"] == "15.1.0"
    text = to_sarif(report).decode("utf-8")
    assert "build-host" not in text
    assert "started_at" not in text and "finished_at" not in text


def test_empty_run() -> None:
    run = _run(empty_report())
    assert run["results"] == []
    assert "logicalLocations" not in run
    assert run["automationDetails"]["id"] == "citeproof/verify/"


def test_bytes_are_canonical_and_deterministic() -> None:
    a, b = to_sarif(bib_report(baseline=True)), to_sarif(bib_report(baseline=True))
    assert a == b
    assert a == canonical_dumps(json.loads(a))
    assert a.endswith(b"\n") and b"\n" not in a[:-1]
    assert "müller2019".encode() in a  # UTF-8, not \\u escapes


def test_volatile_manifest_fields_do_not_change_the_bytes() -> None:
    from datetime import UTC, datetime

    report = bib_report()
    later = report.model_copy(
        update={
            "manifest": report.manifest.model_copy(
                update={"started_at": datetime(2030, 1, 1, tzinfo=UTC), "host": "other-host"}
            )
        }
    )
    assert to_sarif(later) == to_sarif(report)


@pytest.mark.parametrize("build", [bib_report, pdf_report, empty_report])
def test_every_issue_appears_once(build: Any) -> None:
    report: Report = build()
    run = _run(report)
    ids = [
        (r["ruleId"], r["partialFingerprints"][FP_IDENTITY], r["partialFingerprints"][FP_VALUE])
        for r in run["results"]
    ]
    assert len(ids) == len(set(ids)) == len(report.result.issues)
