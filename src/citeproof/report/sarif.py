"""SARIF 2.1.0 export of a :class:`~citeproof.model.manifest.Report`.

The log has exactly one run whose content is derived from the report alone, so equal reports
give byte-identical logs (canonical JSON: sorted keys, compact, UTF-8, trailing newline; no
timestamps, host names or absolute paths).

* **Rules.** Every :class:`~citeproof.model.rules.RuleDescriptor` of ``Report.rules`` becomes a
  ``reportingDescriptor`` (sorted by id): ``id``, ``name``, ``shortDescription``,
  ``fullDescription``, ``help``, ``helpUri``, ``defaultConfiguration`` (``level`` via
  :data:`~citeproof.model.rules.SARIF_LEVEL` of the default severity, ``enabled``) and
  ``properties.tags`` = category + rule tags. A deprecated rule's id is listed in the
  ``deprecatedIds`` of each rule that replaces it.
* **Results.** One per :class:`~citeproof.model.issue.Issue`, in the report's issue order.
  ``ruleIndex`` is set when the rule has a descriptor. ``level`` comes from the effective
  severity; a baseline ``absent`` issue is ``kind: pass`` with ``level: none``.
  ``partialFingerprints`` carry ``citeproofIdentity/v1`` and ``citeproofValue/v1``.
  ``baselineState`` and ``suppressions`` are copied from the issue; the
  ``AnalysisResult`` validator already guarantees they are set on all issues or on none
  (SARIF 3.27.23 and 3.27.24).
* **Logical locations.** Stored once in ``run.logicalLocations``: a bibliography entry is
  ``kind: object`` (name and fully qualified name = citation key, with ``#n`` for the n-th
  repetition of a key; keyless PDF references use their logical key), a field is
  ``kind: property`` named ``<entry>.<field>`` with ``parentIndex`` pointing to its entry.
  Results refer to them by ``index`` and ``fullyQualifiedName``.
* **Physical locations.** The artifact URI is the project-relative path (percent-encoded),
  with ``index`` into ``run.artifacts`` when the artifact is a run input. Text regions use
  1-based lines and columns counted in Unicode code points (``run.columnKind:
  unicodeCodePoints``); ``endColumn`` is exclusive, as in
  :class:`~citeproof.model.location.SourceLocation`. Byte offsets are added only when the
  line/column range is complete, so the text and binary views always describe the same
  bytes (SARIF 3.30.1). A PDF is a binary artifact without byte positions for its text, and
  SARIF forbids text regions in binary artifacts, so a PDF location has no ``region``: the
  page, printed page label and bounding boxes (integer centipoints, origin top-left) are in
  ``physicalLocation.properties``.
* **Corrections** are described in ``result.properties["citeproof/correction"]`` (field,
  operation, before/after raw values, basis). No SARIF ``fixes`` are emitted: applying a
  BibTeX correction needs the span writer of the corrected-bibliography export, which
  handles delimiters, macros and brace protection.
* **Run properties** record the manifest: command, mode, stages, config hash, rules hash,
  state hashes, style, snapshot id, ``as_of_date``, result hash, enabled providers and all
  software versions. VOLATILE (timing) and PRIVATE (host) fields are never written.

The log is checked by :mod:`citeproof.report.sarif_validate` (official schema plus the rules
the schema cannot express).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final
from urllib.parse import quote

from citeproof.model.base import canonical_dumps, stable_jsonable
from citeproof.model.correction import Correction
from citeproof.model.document import InputArtifact
from citeproof.model.enums import BaselineState, InputFormat, InputRole, Severity
from citeproof.model.issue import Issue, Suppression
from citeproof.model.location import SourceLocation
from citeproof.model.manifest import Report, RunManifest
from citeproof.model.record import BibRecord
from citeproof.model.rules import SARIF_LEVEL, RuleDescriptor
from citeproof.report.textsafe import escape_json_bytes

__all__ = [
    "COLUMN_KIND",
    "FP_IDENTITY",
    "FP_VALUE",
    "SARIF_SCHEMA_URI",
    "SARIF_VERSION",
    "TOOL_NAME",
    "artifact_uri",
    "build_sarif",
    "to_sarif",
]

SARIF_VERSION: Final = "2.1.0"
SARIF_SCHEMA_URI: Final = (
    "https://docs.oasis-open.org/sarif/sarif/v2.1.0/errata01/os/schemas/sarif-schema-2.1.0.json"
)
TOOL_NAME: Final = "CiteProof"
COLUMN_KIND: Final = "unicodeCodePoints"
FP_IDENTITY: Final = "citeproofIdentity/v1"
FP_VALUE: Final = "citeproofValue/v1"

_SEMVER = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*))*))?"
    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)

#: GitHub code scanning reads ``properties["problem.severity"]`` (error, warning, recommendation).
_PROBLEM_SEVERITY: Final[dict[Severity, str]] = {
    Severity.ERROR: "error",
    Severity.WARNING: "warning",
    Severity.INFO: "recommendation",
}

_ARTIFACT_ROLE: Final[dict[InputRole, str]] = {
    InputRole.BIBLIOGRAPHY: "analysisTarget",
    InputRole.MANUSCRIPT: "analysisTarget",
    InputRole.COMPILED_ARTIFACT: "analysisTarget",
    InputRole.STYLE: "userSpecifiedConfiguration",
}

# RFC 3986 sub-delimiters and ':' '@' are legal in a path segment; '/' separates segments.
_URI_SAFE: Final = "/!$&'()*+,;=:@"


def artifact_uri(path: str) -> str:
    """Relative URI reference of a project-relative POSIX path (UTF-8 percent-encoding)."""
    uri = quote(path, safe=_URI_SAFE)
    # A first segment containing ':' would be read as a URI scheme (RFC 3986 section 4.2).
    first = uri.split("/", 1)[0]
    if ":" in first:
        uri = "./" + uri
    return uri


# --------------------------------------------------------------------------- rules
def _short_description(d: RuleDescriptor) -> str:
    words = d.name.replace("-", " ").replace("_", " ").strip()
    return (words[:1].upper() + words[1:]) if words else d.id


def _descriptor(d: RuleDescriptor, deprecated_ids: tuple[str, ...]) -> dict[str, Any]:
    full = d.description.strip() or _short_description(d)
    props: dict[str, Any] = {
        "tags": sorted({d.category.value, *d.tags}),
        "precision": d.precision,
        "citeproof/category": d.category.value,
        "citeproof/version": d.version,
        "citeproof/defaultSeverity": d.default_severity.value,
        "citeproof/effectiveSeverity": d.effective_severity.value,
    }
    problem = _PROBLEM_SEVERITY.get(d.effective_severity)
    if problem is not None:
        props["problem.severity"] = problem
    if d.deprecated:
        props["citeproof/deprecated"] = True
        props["citeproof/replacedBy"] = list(d.replaced_by)
    out: dict[str, Any] = {
        "id": d.id,
        "name": d.name,
        "shortDescription": {"text": _short_description(d)},
        "fullDescription": {"text": full},
        "help": {"text": full},
        "defaultConfiguration": {
            "enabled": d.default_severity is not Severity.OFF,
            "level": SARIF_LEVEL[d.default_severity],
        },
        "properties": props,
    }
    if d.help_uri:
        out["helpUri"] = d.help_uri
    if deprecated_ids:
        out["deprecatedIds"] = list(deprecated_ids)
    return out


def _descriptors(rules: tuple[RuleDescriptor, ...]) -> list[dict[str, Any]]:
    ordered = sorted(rules, key=lambda r: r.id)
    replaced: dict[str, list[str]] = {}
    for d in ordered:
        if d.deprecated:
            for new_id in d.replaced_by:
                replaced.setdefault(new_id, []).append(d.id)
    return [_descriptor(d, tuple(sorted(dict.fromkeys(replaced.get(d.id, ()))))) for d in ordered]


# --------------------------------------------------------------------------- artifacts
@dataclass(frozen=True, slots=True)
class _Artifacts:
    by_id: Mapping[str, int]
    by_path: Mapping[str, int]
    formats: Mapping[str, InputFormat]
    objects: list[dict[str, Any]]

    def index_of(self, loc: SourceLocation) -> int | None:
        if loc.artifact_id is not None and loc.artifact_id in self.by_id:
            idx = self.by_id[loc.artifact_id]
            if loc.path is None or self.objects[idx]["location"]["uri"] == artifact_uri(loc.path):
                return idx
            return None
        if loc.artifact_id is None and loc.path is not None:
            return self.by_path.get(loc.path)
        return None

    def is_pdf(self, loc: SourceLocation) -> bool:
        if loc.pdf_page is not None or loc.regions:
            return True
        return loc.artifact_id is not None and self.formats.get(loc.artifact_id) is InputFormat.PDF


def _artifact(a: InputArtifact) -> dict[str, Any]:
    out: dict[str, Any] = {
        "location": {"uri": artifact_uri(a.path)},
        "length": a.size,
        "hashes": {"sha-256": a.artifact_id},
        "roles": [_ARTIFACT_ROLE[a.role]],
        "properties": {"citeproof/format": a.format.value, "citeproof/role": a.role.value},
    }
    if a.encoding is not None:
        out["encoding"] = a.encoding
    return out


def _artifacts(manifest: RunManifest) -> _Artifacts:
    objects = [_artifact(a) for a in manifest.inputs]
    by_id = {a.artifact_id: i for i, a in enumerate(manifest.inputs)}
    paths: dict[str, list[int]] = {}
    for i, a in enumerate(manifest.inputs):
        paths.setdefault(a.path, []).append(i)
    # A path given twice (two different byte contents) is ambiguous without an artifact id.
    by_path = {p: ix[0] for p, ix in paths.items() if len(ix) == 1}
    formats = {a.artifact_id: a.format for a in manifest.inputs}
    return _Artifacts(by_id=by_id, by_path=by_path, formats=formats, objects=objects)


# --------------------------------------------------------------------------- physical locations
def _text_region(loc: SourceLocation) -> dict[str, Any] | None:
    region: dict[str, Any] = {}
    complete = False
    if loc.line is not None:
        region["startLine"] = loc.line
        if loc.column is not None:
            region["startColumn"] = loc.column
        if loc.end_line is not None:
            region["endLine"] = loc.end_line
            if loc.end_column is not None:
                end_ok = loc.end_line > loc.line or loc.column is None or loc.end_column >= loc.column
                if end_ok:
                    region["endColumn"] = loc.end_column
        complete = {"startColumn", "endLine", "endColumn"} <= region.keys()
    if loc.byte_start is not None and loc.byte_end is not None and (loc.line is None or complete):
        region["byteOffset"] = loc.byte_start
        region["byteLength"] = loc.byte_end - loc.byte_start
    return region or None


def _pdf_properties(loc: SourceLocation) -> dict[str, Any]:
    props: dict[str, Any] = {}
    if loc.pdf_page is not None:
        props["citeproof/page"] = loc.pdf_page
    if loc.page_label is not None:
        props["citeproof/pageLabel"] = loc.page_label
    if loc.regions:
        props["citeproof/regions"] = [
            {
                "page": r.page,
                "x0": r.bbox.x0,
                "top": r.bbox.top,
                "x1": r.bbox.x1,
                "bottom": r.bbox.bottom,
                "unit": "centipoint",
            }
            for r in loc.regions
        ]
    return props


def _physical(loc: SourceLocation, arts: _Artifacts) -> dict[str, Any] | None:
    if loc.path is None:
        return None
    art: dict[str, Any] = {"uri": artifact_uri(loc.path)}
    idx = arts.index_of(loc)
    if idx is not None:
        art["index"] = idx
    out: dict[str, Any] = {"artifactLocation": art}
    if arts.is_pdf(loc):
        props = _pdf_properties(loc)
        if props:
            out["properties"] = props
        return out
    region = _text_region(loc)
    if region is not None:
        out["region"] = region
    return out


# --------------------------------------------------------------------------- logical locations
@dataclass(frozen=True, slots=True)
class _EntryRef:
    logical_key: str
    name: str
    suffix: str  # "#n" for the n-th repetition of a key, else ""
    keyless: bool  # PDF/label identities: the logical key is the fully qualified name


def _entry_ref(issue: Issue, rec: BibRecord | None) -> _EntryRef | None:
    lk = issue.logical_key or (rec.logical_key if rec is not None else None)
    key = issue.key if issue.key is not None else (rec.key if rec is not None else None)
    if lk is None:
        if key is None:
            return None
        lk = "key:" + key.casefold()
    if lk.startswith("key:"):
        suffix = ""
        body = lk[4:]
        if "#" in body and body.rsplit("#", 1)[1].isdigit():
            suffix = "#" + body.rsplit("#", 1)[1]
        if rec is not None and rec.key is not None:
            name = rec.key
        elif key is not None:
            name = key
        else:
            name = body.rsplit("#", 1)[0] if suffix else body
        return _EntryRef(logical_key=lk, name=name, suffix=suffix, keyless=False)
    label = rec.label if rec is not None and rec.label else None
    return _EntryRef(logical_key=lk, name=label or key or lk, suffix="", keyless=True)


class _LogicalLocations:
    """Collects entry and field nodes, then lays them out with stable indexes."""

    def __init__(self) -> None:
        self._entries: dict[str, dict[str, Any]] = {}  # logical_key -> info
        self._fields: dict[str, set[str]] = {}
        self.objects: list[dict[str, Any]] = []
        self._index: dict[tuple[str, str | None], int] = {}

    def add(self, ref: _EntryRef, rec: BibRecord | None, field: str | None) -> None:
        info = self._entries.get(ref.logical_key)
        if info is None:
            info = {"names": set(), "record": None, "ref": ref}
            self._entries[ref.logical_key] = info
        info["names"].add(ref.name)
        if rec is not None and (info["record"] is None or rec.record_id < info["record"].record_id):
            info["record"] = rec
        if field is not None:
            self._fields.setdefault(ref.logical_key, set()).add(field)

    def layout(self) -> None:
        used: set[str] = set()
        for lk in sorted(self._entries):
            info = self._entries[lk]
            ref: _EntryRef = info["ref"]
            rec: BibRecord | None = info["record"]
            name = rec.key if rec is not None and rec.key is not None and not ref.keyless else None
            if name is None:
                name = sorted(info["names"])[0]
            fqn = lk if ref.keyless else name + ref.suffix
            if fqn in used:
                fqn = lk
            used.add(fqn)
            entry_index = len(self.objects)
            props: dict[str, Any] = {"citeproof/logicalKey": lk}
            if rec is not None:
                props["citeproof/entryType"] = rec.entry_type
                props["citeproof/sourceFormat"] = rec.source_format.value
            self.objects.append(
                {
                    "index": entry_index,
                    "kind": "object",
                    "name": name,
                    "fullyQualifiedName": fqn,
                    "properties": props,
                }
            )
            self._index[(lk, None)] = entry_index
            for field in sorted(self._fields.get(lk, ())):
                idx = len(self.objects)
                self.objects.append(
                    {
                        "index": idx,
                        "kind": "property",
                        "name": field,
                        "fullyQualifiedName": f"{fqn}.{field}",
                        "parentIndex": entry_index,
                    }
                )
                self._index[(lk, field)] = idx

    def reference(self, ref: _EntryRef, field: str | None) -> dict[str, Any]:
        idx = self._index[(ref.logical_key, field)]
        return {"index": idx, "fullyQualifiedName": self.objects[idx]["fullyQualifiedName"]}


# --------------------------------------------------------------------------- results
def _suppression(s: Suppression, arts: _Artifacts) -> dict[str, Any]:
    out: dict[str, Any] = {"kind": s.kind.value, "status": s.status.value, "justification": s.justification}
    if s.location is not None:
        phys = _physical(s.location, arts)
        if phys is not None:
            out["location"] = {"physicalLocation": phys}
    return out


def _correction(c: Correction) -> dict[str, Any]:
    diffs = []
    for d in c.diffs:
        item: dict[str, Any] = {
            "field": d.field,
            "op": d.op.value,
            "before": d.before,
            "after": d.after,
            "basis": d.basis.value,
            "logicalKey": d.logical_key,
        }
        if d.rule_id is not None:
            item["ruleId"] = d.rule_id
        if d.target_record_id is not None:
            item["targetRecordId"] = d.target_record_id
        if d.evidence:
            item["evidenceIds"] = sorted(dict.fromkeys(e.evidence_id for e in d.evidence))
        if d.agreeing_lineages:
            item["agreeingLineages"] = list(d.agreeing_lineages)
        diffs.append(item)
    out: dict[str, Any] = {
        "correctionId": c.correction_id,
        "mode": c.mode.value,
        "state": c.state.value,
        "diffs": diffs,
    }
    if c.reason:
        out["reason"] = c.reason
    return out


def _result_properties(issue: Issue) -> dict[str, Any]:
    props: dict[str, Any] = {
        "citeproof/category": issue.category.value,
        "citeproof/ruleVersion": issue.rule_version,
        "citeproof/severity": issue.severity.value,
        "citeproof/correctionPolicy": issue.correction_policy.value,
    }
    optional: dict[str, str | None] = {
        "citeproof/key": issue.key,
        "citeproof/field": issue.field,
        "citeproof/logicalKey": issue.logical_key,
        "citeproof/recordId": issue.record_id,
        "citeproof/original": issue.original,
        "citeproof/expected": issue.expected,
    }
    props.update({k: v for k, v in optional.items() if v is not None})
    if issue.discriminator:
        props["citeproof/discriminator"] = issue.discriminator
    if issue.evidence:
        props["citeproof/evidence"] = [
            {"evidenceId": e.evidence_id, "provider": e.provider, "jsonPaths": list(e.json_paths)}
            for e in issue.evidence
        ]
    if issue.trace:
        props["citeproof/trace"] = [
            {"step": t.step, "rule": t.rule, "result": t.result, "detail": t.detail} for t in issue.trace
        ]
    if issue.fix is not None:
        props["citeproof/correction"] = _correction(issue.fix)
    return props


def _result(
    issue: Issue,
    rule_index: Mapping[str, int],
    arts: _Artifacts,
    logical: _LogicalLocations,
    entry: _EntryRef | None,
) -> dict[str, Any]:
    absent = issue.baseline_state is BaselineState.ABSENT
    out: dict[str, Any] = {
        "ruleId": issue.rule_id,
        "level": "none" if absent else SARIF_LEVEL[issue.severity],
        "message": {"text": issue.message.strip() or issue.rule_id},
        "partialFingerprints": {FP_IDENTITY: issue.fingerprints.identity, FP_VALUE: issue.fingerprints.value},
        "properties": _result_properties(issue),
    }
    if absent:
        out["kind"] = "pass"
    if issue.rule_id in rule_index:
        out["ruleIndex"] = rule_index[issue.rule_id]
    location: dict[str, Any] = {}
    if issue.location is not None:
        phys = _physical(issue.location, arts)
        if phys is not None:
            location["physicalLocation"] = phys
    if entry is not None:
        location["logicalLocations"] = [logical.reference(entry, issue.field)]
    if location:
        out["locations"] = [location]
    related: list[dict[str, Any]] = []
    seen: list[dict[str, Any]] = []
    for rl in issue.related_locations:
        phys = _physical(rl, arts)
        if phys is not None and phys not in seen:  # SARIF 3.27.22: unique location objects
            seen.append(phys)
            related.append({"id": len(related), "physicalLocation": phys})
    if related:
        out["relatedLocations"] = related
    if issue.baseline_state is not None:
        out["baselineState"] = issue.baseline_state.value
    if issue.suppressions is not None:
        out["suppressions"] = [_suppression(s, arts) for s in issue.suppressions]
    return out


# --------------------------------------------------------------------------- run
def _run_properties(m: RunManifest) -> dict[str, Any]:
    props: dict[str, Any] = {
        "citeproof/manifestVersion": m.manifest_version,
        "citeproof/command": m.command,
        "citeproof/mode": m.mode.value,
        "citeproof/stagesRun": list(m.stages_run),
        "citeproof/configHash": m.config_hash,
        "citeproof/rulesHash": m.rules_hash,
        "citeproof/state": stable_jsonable(m.state),
        "citeproof/snapshotId": m.snapshot_id,
        "citeproof/asOfDate": m.as_of_date,
        "citeproof/resultHash": m.result_hash,
        "citeproof/providersEnabled": list(m.providers_enabled),
        "citeproof/versions": stable_jsonable(m.versions),
    }
    if m.style is not None:
        props["citeproof/style"] = stable_jsonable(m.style)
    return props


def _processes_text(manifest: RunManifest, results: list[dict[str, Any]]) -> bool:
    if any(a.format is not InputFormat.PDF for a in manifest.inputs):
        return True
    for r in results:
        for loc in r.get("locations", ()):
            if "region" in loc.get("physicalLocation", {}):
                return True
    return False


def build_sarif(report: Report) -> dict[str, Any]:
    """The SARIF 2.1.0 log of ``report`` as JSON-compatible data (one run)."""
    manifest, result = report.manifest, report.result
    rules = _descriptors(report.rules)
    rule_index = {r["id"]: i for i, r in enumerate(rules)}
    arts = _artifacts(manifest)
    records = {r.record_id: r for r in result.records}

    logical = _LogicalLocations()
    entries: list[_EntryRef | None] = []
    for issue in result.issues:
        rec = records.get(issue.record_id) if issue.record_id is not None else None
        ref = _entry_ref(issue, rec)
        entries.append(ref)
        if ref is not None:
            logical.add(ref, rec, issue.field)
    logical.layout()

    results = [
        _result(issue, rule_index, arts, logical, ref)
        for issue, ref in zip(result.issues, entries, strict=True)
    ]

    driver: dict[str, Any] = {"name": TOOL_NAME, "version": manifest.versions.citeproof, "rules": rules}
    if _SEMVER.match(manifest.versions.citeproof):
        driver["semanticVersion"] = manifest.versions.citeproof
    run: dict[str, Any] = {
        "tool": {"driver": driver},
        "automationDetails": {"id": f"citeproof/{manifest.command}/"},
        "results": results,
        "properties": _run_properties(manifest),
    }
    if arts.objects:
        run["artifacts"] = arts.objects
    if logical.objects:
        run["logicalLocations"] = logical.objects
    if _processes_text(manifest, results):
        run["columnKind"] = COLUMN_KIND
    return {"$schema": SARIF_SCHEMA_URI, "version": SARIF_VERSION, "runs": [run]}


def to_sarif(report: Report) -> bytes:
    """Canonical bytes of :func:`build_sarif` (sorted keys, compact, UTF-8, trailing newline)."""
    return escape_json_bytes(canonical_dumps(build_sarif(report)), visible=True)
