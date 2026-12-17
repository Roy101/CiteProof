"""The canonical JSON report, its schema export and the duplicate and evidence exports."""

from __future__ import annotations

import json
from typing import Any

import jsonschema
import pytest

from citeproof.config.models import CiteProofConfig
from citeproof.model.base import canonical_dumps, export_jsonable
from citeproof.model.duplicates import KeyMigrationMap
from citeproof.model.manifest import Report
from citeproof.report.json_report import (
    DUPLICATES_FORMAT,
    EVIDENCE_FORMAT,
    JSON_SCHEMA_DIALECT,
    SCHEMA_FILES,
    duplicates_json,
    evidence_json,
    json_report,
    json_schema,
    json_schemas,
    parse_json_report,
    provenance,
)
from tests.support.factories import make_evidence, make_request
from tests.unit.report_json_csv_diff.builders import base_report


def _keys(value: Any) -> set[str]:
    """Every object key anywhere in a JSON document."""
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in _keys(v)}
    if isinstance(value, list):
        return {k for v in value for k in _keys(v)}
    return set()


def _validator(name: str) -> jsonschema.Draft202012Validator:
    schema = json_schema(name)
    jsonschema.Draft202012Validator.check_schema(schema)
    return jsonschema.Draft202012Validator(schema)


@pytest.fixture(scope="module")
def report() -> Report:
    return base_report()


class TestJsonReport:
    def test_default_export_has_no_host_key(self, report: Report) -> None:
        assert report.manifest.host == "lab-pc-07"
        data = json_report(report)
        assert "host" not in _keys(json.loads(data))
        assert b"lab-pc-07" not in data

    def test_private_fields_only_on_request(self, report: Report) -> None:
        data = json.loads(json_report(report, include_private=True))
        assert data["manifest"]["host"] == "lab-pc-07"

    def test_is_the_export_form_of_the_report(self, report: Report) -> None:
        data = json_report(report)
        assert data == report.export_json()
        assert data == canonical_dumps(export_jsonable(report))

    def test_canonical_bytes(self, report: Report) -> None:
        data = json_report(report)
        assert data.endswith(b"}\n") and data.count(b"\n") == 1

        def hook(pairs: list[tuple[str, object]]) -> dict[str, object]:
            keys = [k for k, _ in pairs]
            assert keys == sorted(keys)
            return dict(pairs)

        json.loads(data, object_pairs_hook=hook)

    def test_volatile_fields_are_kept(self, report: Report) -> None:
        manifest = json.loads(json_report(report))["manifest"]
        assert manifest["started_at"] is not None and manifest["finished_at"] is not None

    def test_contains_manifest_result_and_rules(self, report: Report) -> None:
        data = json.loads(json_report(report))
        assert set(data) == {"manifest", "result", "rules"}
        manifest = data["manifest"]
        for name in ("config_hash", "rules_hash", "snapshot_id", "as_of_date", "result_hash", "versions"):
            assert manifest[name]
        assert set(manifest["state"]) == {"approvals_sha256", "baseline_sha256", "suppressions_sha256"}

    def test_round_trip(self, report: Report) -> None:
        parsed = parse_json_report(json_report(report))
        assert parsed.manifest.host is None
        assert parsed.result == report.result
        assert parsed.manifest.result_hash == report.manifest.result_hash
        assert json_report(parsed) == json_report(report)

    def test_parse_rejects_a_tampered_result(self, report: Report) -> None:
        data = json.loads(json_report(report))
        data["result"]["issues"][0]["message"] = "changed"
        with pytest.raises(ValueError, match="result_hash"):
            parse_json_report(json.dumps(data))

    def test_validates_against_the_exported_schema(self, report: Report) -> None:
        validator = _validator("citeproof-report.schema.json")
        errors = list(validator.iter_errors(json.loads(json_report(report))))
        assert errors == []

    def test_schema_rejects_a_foreign_key(self, report: Report) -> None:
        validator = _validator("citeproof-report.schema.json")
        data = json.loads(json_report(report))
        data["manifest"]["unexpected"] = 1
        assert not validator.is_valid(data)
        data = json.loads(json_report(report))
        data["result"]["verifications"][0]["verdict"] = "PROBABLY_FINE"
        assert not validator.is_valid(data)


class TestSchemas:
    def test_every_schema_is_a_valid_2020_12_schema(self) -> None:
        schemas = json_schemas()
        assert list(schemas) == sorted(SCHEMA_FILES)
        for name, data in schemas.items():
            schema = json.loads(data)
            assert schema["$schema"] == JSON_SCHEMA_DIALECT
            assert schema["title"] == SCHEMA_FILES[name][0]
            jsonschema.Draft202012Validator.check_schema(schema)
            assert data == canonical_dumps(schema)

    def test_schema_export_is_deterministic(self) -> None:
        assert json_schemas() == json_schemas()

    def test_unknown_schema(self) -> None:
        with pytest.raises(ValueError, match="unknown schema file"):
            json_schema("nope.json")

    def test_config_schema_accepts_the_default_config(self) -> None:
        validator = _validator("citeproof-config.schema.json")
        assert validator.is_valid(json.loads(CiteProofConfig().model_dump_json()))
        assert not validator.is_valid({"config_version": 2})

    def test_migration_map_schema(self, report: Report) -> None:
        group = report.result.duplicate_groups[0]
        mmap = KeyMigrationMap(
            tool_version="1.0.0",
            config_hash=report.manifest.config_hash,
            snapshot_id=report.manifest.snapshot_id,
            migrations=group.key_migrations,
        )
        validator = _validator("citeproof-key-migration-map.schema.json")
        assert validator.is_valid(json.loads(mmap.export_json()))
        data = json.loads(mmap.export_json())
        del data["migrations"][0]["from"]
        assert not validator.is_valid(data)

    def test_suggestions_schema_accepts_an_empty_list(self) -> None:
        assert _validator("citeproof-suggestions.schema.json").is_valid([])


class TestDuplicatesJson:
    def test_content(self, report: Report) -> None:
        data = json.loads(duplicates_json(report))
        assert data["format"] == DUPLICATES_FORMAT and data["version"] == 1
        assert data["duplicate_groups"] == export_jsonable(report.result.duplicate_groups)
        assert data["related_links"] == [] and data["key_renames"] == []
        assert data["key_migration_map"] is None
        member_keys = [m["key"] for m in data["duplicate_groups"][0]["members"]]
        assert member_keys == ["he2016deep", "HeZRS16"]
        assert data["duplicate_groups"][0]["key_migrations"][0]["from"] == "HeZRS16"

    def test_provenance(self, report: Report) -> None:
        prov = json.loads(duplicates_json(report))["provenance"]
        assert prov == provenance(report.manifest)
        assert prov["config_hash"] == report.manifest.config_hash
        assert prov["snapshot_id"] == report.manifest.snapshot_id
        assert prov["result_hash"] == report.manifest.result_hash
        assert prov["versions"]["packages"]["rapidfuzz"] == "3.14.7"
        assert "host" not in _keys(prov)

    def test_canonical(self, report: Report) -> None:
        data = duplicates_json(report)
        assert data == canonical_dumps(json.loads(data))


class TestEvidenceJson:
    def test_lists_each_request_once_sorted_without_volatile_fields(self, report: Report) -> None:
        a = make_evidence()
        b = make_evidence(request=make_request(provider="openalex"))
        data = json.loads(evidence_json(report.manifest, [b, a, a]))
        assert data["format"] == EVIDENCE_FORMAT
        ids = [e["evidence_id"] for e in data["evidence"]]
        assert ids == sorted({a.evidence_id, b.evidence_id})
        for row in data["evidence"]:
            assert "retrieved_at" not in row and "elapsed_ms" not in row
            assert row["sanitized_url"] and row["method"] == "GET"
        providers = {e["provider"]: e["sanitized_url"] for e in data["evidence"]}
        assert "10.1109/cvpr.2016.90" in providers["crossref"]

    def test_empty(self, report: Report) -> None:
        assert json.loads(evidence_json(report.manifest, []))["evidence"] == []
