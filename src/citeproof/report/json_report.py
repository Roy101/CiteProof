"""Canonical JSON report (the export form of :class:`~citeproof.model.manifest.Report`) plus the
JSON Schema export of the models.

* :func:`json_report` is the full ``Report`` (manifest, analysis result and rule descriptors)
  serialized with :meth:`~citeproof.model.base.CPModel.export_json`: canonical bytes (sorted
  keys, compact, UTF-8, trailing newline) with PRIVATE fields such as ``RunManifest.host``
  dropped. VOLATILE fields (timestamps) are kept; they are excluded from the result hash, not
  from the report.
* :func:`parse_json_report` reads such a file back into a validated ``Report``.
* :func:`json_schemas` exports the JSON Schemas generated from the same pydantic models, so
  the published schema and the validators can never drift apart. The report schema is the
  *serialization* schema: every exported report validates against it.
* :func:`duplicates_json` is the duplicate-group export (groups, related links, key renames and
  the key migration map) and :func:`evidence_json` lists the evidence records of a run,
  including the sanitized request of every registry query ("what was sent").
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Final

from pydantic import BaseModel, TypeAdapter

from citeproof.config.models import CiteProofConfig
from citeproof.model.base import canonical_dumps, export_jsonable, stable_jsonable
from citeproof.model.duplicates import KeyMigrationMap
from citeproof.model.evidence import Evidence
from citeproof.model.manifest import Report, RunManifest
from citeproof.model.rules import RuleFileAdapter
from citeproof.model.suggestion import ManuscriptSuggestion
from citeproof.report.textsafe import escape_json_bytes

__all__ = [
    "DUPLICATES_FORMAT",
    "EVIDENCE_FORMAT",
    "JSON_SCHEMA_DIALECT",
    "SCHEMA_FILES",
    "duplicates_json",
    "evidence_json",
    "json_report",
    "json_schema",
    "json_schemas",
    "parse_json_report",
    "provenance",
]

#: Draft of every exported schema (pydantic v2 generates 2020-12 compatible schemas).
JSON_SCHEMA_DIALECT: Final = "https://json-schema.org/draft/2020-12/schema"

#: ``format`` marker and version of the companion JSON exports.
DUPLICATES_FORMAT: Final = "citeproof-duplicates"
EVIDENCE_FORMAT: Final = "citeproof-evidence"
_EXPORT_VERSION: Final = 1

_SUGGESTIONS = TypeAdapter(tuple[ManuscriptSuggestion, ...])

#: Exported schema file name -> (schema title, model or type adapter, pydantic schema mode).
SCHEMA_FILES: Final[Mapping[str, tuple[str, Any, str]]] = {
    "citeproof-config.schema.json": ("CiteProof configuration", CiteProofConfig, "validation"),
    "citeproof-key-migration-map.schema.json": ("CiteProof key migration map", KeyMigrationMap, "validation"),
    "citeproof-report.schema.json": ("CiteProof JSON report", Report, "serialization"),
    "citeproof-rule-file.schema.json": ("CiteProof rule file", RuleFileAdapter, "validation"),
    "citeproof-suggestions.schema.json": ("CiteProof manuscript suggestions", _SUGGESTIONS, "serialization"),
}


def json_report(report: Report, *, include_private: bool = False) -> bytes:
    """The canonical JSON report. PRIVATE fields (the host name) are dropped unless asked for.
    Direction controls in strings are written as ``\\uXXXX`` escapes (:mod:`.textsafe`)."""
    return escape_json_bytes(report.export_json(include_private=include_private))


def parse_json_report(data: bytes | str) -> Report:
    """Read a JSON report back into a validated :class:`Report` (all model validators run)."""
    return Report.model_validate_json(data)


def json_schema(file_name: str) -> dict[str, Any]:
    """The JSON Schema registered under ``file_name`` in :data:`SCHEMA_FILES`."""
    try:
        title, target, mode = SCHEMA_FILES[file_name]
    except KeyError:
        known = ", ".join(sorted(SCHEMA_FILES))
        raise ValueError(f"unknown schema file {file_name!r}; known: {known}") from None
    if isinstance(target, type) and issubclass(target, BaseModel):
        schema = target.model_json_schema(mode=mode)  # type: ignore[arg-type]
    else:
        schema = target.json_schema(mode=mode)
    out: dict[str, Any] = {"$schema": JSON_SCHEMA_DIALECT}
    out.update(schema)
    out["title"] = title
    return out


def json_schemas() -> dict[str, bytes]:
    """Every exported schema as canonical bytes, keyed by file name."""
    return {name: canonical_dumps(json_schema(name)) for name in sorted(SCHEMA_FILES)}


def provenance(manifest: RunManifest) -> dict[str, Any]:
    """The run identity carried by every companion export: hashes, snapshot, date and versions."""
    return {
        "as_of_date": manifest.as_of_date,
        "command": manifest.command,
        "config_hash": manifest.config_hash,
        "result_hash": manifest.result_hash,
        "rules_hash": manifest.rules_hash,
        "snapshot_id": manifest.snapshot_id,
        "state": export_jsonable(manifest.state),
        "style": export_jsonable(manifest.style) if manifest.style is not None else None,
        "versions": export_jsonable(manifest.versions),
    }


def duplicates_json(report: Report) -> bytes:
    """Duplicate groups, related links, key renames and the key migration map, with provenance."""
    result = report.result
    mmap = result.key_migration_map
    return canonical_dumps(
        {
            "format": DUPLICATES_FORMAT,
            "version": _EXPORT_VERSION,
            "provenance": provenance(report.manifest),
            "duplicate_groups": export_jsonable(result.duplicate_groups),
            "related_links": export_jsonable(result.related_links),
            "key_renames": export_jsonable(result.key_renames),
            "key_migration_map": export_jsonable(mmap) if mmap is not None else None,
        }
    )


def evidence_json(manifest: RunManifest, evidence: Iterable[Evidence]) -> bytes:
    """The evidence records of a run, sorted by id and without VOLATILE fields.

    Each HTTP record carries the provider, method and sanitized URL of the request that was
    sent (credentials and contact addresses are never part of it), so the export answers
    "what was sent" for every query. Records with the same id are listed once.
    """
    unique = {e.evidence_id: e for e in evidence}
    return canonical_dumps(
        {
            "format": EVIDENCE_FORMAT,
            "version": _EXPORT_VERSION,
            "provenance": provenance(manifest),
            "evidence": [stable_jsonable(unique[k]) for k in sorted(unique)],
        }
    )
