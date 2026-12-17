"""Validate SARIF 2.1.0 logs: the vendored official OASIS schema plus the specification rules
that JSON Schema cannot express.

The schema (``data/schemas/sarif-2.1.0.json``, draft-04) is the unmodified OASIS file:

* source: :data:`SCHEMA_SOURCE_URL`
* SHA-256: :data:`SCHEMA_SHA256` (:meth:`SarifSchema.from_bytes` refuses other bytes)

This module is pure: callers read the schema bytes (``adapters.data.read_bytes(SCHEMA_RESOURCE)``)
and pass them in.

The second validator (:func:`spec_problems`) checks, per run:

* ``suppressions`` set on all results or none (3.27.23) and ``baselineState`` set on all
  results or none (3.27.24);
* ``ruleIndex`` inside ``tool.driver.rules`` and naming the descriptor whose id is ``ruleId``
  (3.27.6), and ``rule.index`` equal to ``ruleIndex`` when both are present (3.52.5);
* ``columnKind`` present when results carry text regions (3.14.27), and equal to the
  producer's unit (``unicodeCodePoints`` for CiteProof) when ``column_kind`` is given;
* every region contains ``startLine``, ``charOffset`` or ``byteOffset`` (3.30.1), and a
  text region does not end before it starts (3.30.2);
* a result whose ``kind`` is not ``fail`` has ``level`` ``none`` (3.27.10);
* logical locations: run-level ``index`` equals the array position, ``parentIndex`` names
  another existing entry without cycles (3.33.8), result references point into
  ``run.logicalLocations`` and agree with the cached object's properties (3.33.3), and a
  location without a physical location has logical locations (3.28.4);
* ``artifactLocation.index`` points into ``run.artifacts`` and agrees with its URI (3.4.5);
* ``relatedLocations`` ids unique within a result (3.28.2);
* ``partialFingerprints`` keys are versioned hierarchical strings (``name/vN``, 3.27.17);
* ``message.text`` is non-empty (code-scanning consumers reject empty required strings).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal, TypeGuard

from jsonschema import Draft4Validator  # type: ignore[import-untyped]

from citeproof.errors import InternalError

__all__ = [
    "SCHEMA_RESOURCE",
    "SCHEMA_SHA256",
    "SCHEMA_SOURCE_URL",
    "SarifProblem",
    "SarifSchema",
    "SarifValidationError",
    "ensure_valid",
    "parse_log",
    "spec_problems",
    "validate",
]

SCHEMA_RESOURCE: Final = "schemas/sarif-2.1.0.json"
SCHEMA_SOURCE_URL: Final = (
    "https://docs.oasis-open.org/sarif/sarif/v2.1.0/errata01/os/schemas/sarif-schema-2.1.0.json"
)
SCHEMA_SHA256: Final = "c3b4bb2d6093897483348925aaa73af03b3e3f4bd4ca38cef26dcb4212a2682e"

_REGION_KEYS: Final = ("region", "contextRegion", "deletedRegion")


@dataclass(frozen=True, slots=True)
class SarifProblem:
    """One reason a log is not valid. ``path`` is a JSON Pointer into the log."""

    source: Literal["json", "schema", "spec"]
    path: str
    message: str
    section: str = ""

    def __str__(self) -> str:
        ref = f" (SARIF {self.section})" if self.section else ""
        return f"{self.source}: {self.path or '/'}: {self.message}{ref}"


class SarifValidationError(InternalError):
    """A produced SARIF log failed validation (a bug in the producer, never user input)."""

    def __init__(self, problems: Sequence[SarifProblem]) -> None:
        self.problems: tuple[SarifProblem, ...] = tuple(problems)
        shown = "; ".join(str(p) for p in self.problems[:5])
        more = f" (+{len(self.problems) - 5} more)" if len(self.problems) > 5 else ""
        super().__init__(f"invalid SARIF log: {shown}{more}")


def _pointer(parts: Sequence[object]) -> str:
    return "".join("/" + str(p).replace("~", "~0").replace("/", "~1") for p in parts)


class SarifSchema:
    """The compiled official SARIF 2.1.0 schema (draft-04)."""

    def __init__(self, schema: Mapping[str, Any]) -> None:
        Draft4Validator.check_schema(schema)
        self._validator = Draft4Validator(schema)

    @classmethod
    def from_bytes(cls, data: bytes, *, verify_sha256: bool = True) -> SarifSchema:
        """Compile the schema from its file bytes, checking the vendored SHA-256 by default."""
        digest = hashlib.sha256(data).hexdigest()
        if verify_sha256 and digest != SCHEMA_SHA256:
            raise ValueError(f"SARIF schema bytes have sha256 {digest}, expected {SCHEMA_SHA256}")
        schema = json.loads(data.decode("utf-8"))
        if not isinstance(schema, dict):
            raise ValueError("the SARIF schema is not a JSON object")
        return cls(schema)

    def problems(self, log: Any) -> tuple[SarifProblem, ...]:
        found = [
            SarifProblem("schema", _pointer(list(e.absolute_path)), e.message)
            for e in self._validator.iter_errors(log)
        ]
        return tuple(sorted(found, key=lambda p: (p.path, p.message)))


# --------------------------------------------------------------------------- parsing
def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"duplicate object key {k!r}")
        out[k] = v
    return out


def _no_constant(name: str) -> Any:
    raise ValueError(f"{name} is not valid JSON")


def parse_log(data: bytes) -> Any:
    """Strict JSON parsing for SARIF: UTF-8, no duplicate keys, no NaN or Infinity."""
    return json.loads(data.decode("utf-8"), object_pairs_hook=_no_duplicates, parse_constant=_no_constant)


# --------------------------------------------------------------------------- spec rules
def _dicts(value: Any) -> list[dict[str, Any]]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _is_int(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _walk_regions(node: Any, path: list[object]) -> Iterator[tuple[list[object], dict[str, Any]]]:
    if isinstance(node, dict):
        for key in sorted(node):
            child = node[key]
            if key in _REGION_KEYS and isinstance(child, dict):
                yield [*path, key], child
            elif key != "properties":
                yield from _walk_regions(child, [*path, key])
    elif isinstance(node, list):
        for i, child in enumerate(node):
            yield from _walk_regions(child, [*path, i])


def _region_problems(region: dict[str, Any], path: list[object]) -> list[SarifProblem]:
    out: list[SarifProblem] = []
    where = _pointer(path)
    if not any(k in region for k in ("startLine", "charOffset", "byteOffset")):
        out.append(
            SarifProblem("spec", where, "region has none of startLine, charOffset, byteOffset", "3.30.1")
        )
    start, end = region.get("startLine"), region.get("endLine")
    if _is_int(start) and _is_int(end) and end < start:
        out.append(SarifProblem("spec", where, f"endLine {end} is before startLine {start}", "3.30.2"))
    scol, ecol = region.get("startColumn"), region.get("endColumn")
    same_line = _is_int(start) and (end is None or end == start)
    if same_line and _is_int(scol) and _is_int(ecol) and ecol < scol:
        out.append(SarifProblem("spec", where, f"endColumn {ecol} is before startColumn {scol}", "3.30.2"))
    if (
        "startColumn" in region or "endLine" in region or "endColumn" in region
    ) and "startLine" not in region:
        out.append(SarifProblem("spec", where, "line/column properties without startLine", "3.30.2"))
    return out


def _logical_table_problems(table: list[dict[str, Any]], base: list[object]) -> list[SarifProblem]:
    out: list[SarifProblem] = []
    for i, obj in enumerate(table):
        where = _pointer([*base, i])
        if "index" in obj and obj["index"] != i:
            out.append(
                SarifProblem("spec", where, f"index {obj['index']!r} differs from position {i}", "3.33.3")
            )
        parent = obj.get("parentIndex")
        if parent is None:
            continue
        if not _is_int(parent) or not 0 <= parent < len(table) or parent == i:
            out.append(SarifProblem("spec", where, f"parentIndex {parent!r} names no other entry", "3.33.8"))
            continue
        seen = {i}
        cur: Any = parent
        while _is_int(cur) and 0 <= cur < len(table):
            if cur in seen:
                out.append(SarifProblem("spec", where, "parentIndex chain has a cycle", "3.33.8"))
                break
            seen.add(cur)
            cur = table[cur].get("parentIndex")
    return out


def _location_problems(
    loc: dict[str, Any],
    path: list[object],
    logical: list[dict[str, Any]],
    artifacts: list[dict[str, Any]],
    *,
    primary: bool,
) -> list[SarifProblem]:
    out: list[SarifProblem] = []
    where = _pointer(path)
    phys = loc.get("physicalLocation")
    refs = loc.get("logicalLocations")
    if primary and not isinstance(phys, dict) and not (isinstance(refs, list) and refs):
        out.append(
            SarifProblem("spec", where, "location has neither physical nor logical locations", "3.28.4")
        )
    for j, ref in enumerate(_dicts(refs)):
        rwhere = _pointer([*path, "logicalLocations", j])
        if "index" not in ref:
            continue
        idx = ref["index"]
        if not _is_int(idx) or not 0 <= idx < len(logical):
            out.append(
                SarifProblem("spec", rwhere, f"index {idx!r} is outside run.logicalLocations", "3.33.3")
            )
            continue
        cached = logical[idx]
        for key, value in sorted(ref.items()):
            if key != "index" and key in cached and cached[key] != value:
                out.append(
                    SarifProblem("spec", rwhere, f"{key} differs from run.logicalLocations[{idx}]", "3.33.3")
                )
    if isinstance(phys, dict):
        art = phys.get("artifactLocation")
        if isinstance(art, dict) and "index" in art:
            awhere = _pointer([*path, "physicalLocation", "artifactLocation"])
            idx = art["index"]
            if not _is_int(idx) or not 0 <= idx < len(artifacts):
                out.append(SarifProblem("spec", awhere, f"index {idx!r} is outside run.artifacts", "3.4.5"))
            else:
                cached_loc = artifacts[idx].get("location")
                cached_uri = cached_loc.get("uri") if isinstance(cached_loc, dict) else None
                if "uri" in art and cached_uri is not None and art["uri"] != cached_uri:
                    out.append(
                        SarifProblem("spec", awhere, f"uri differs from run.artifacts[{idx}]", "3.4.5")
                    )
    return out


def _result_problems(
    res: dict[str, Any],
    path: list[object],
    rules: list[dict[str, Any]],
    logical: list[dict[str, Any]],
    artifacts: list[dict[str, Any]],
) -> list[SarifProblem]:
    out: list[SarifProblem] = []
    where = _pointer(path)
    if "ruleIndex" in res:
        idx = res["ruleIndex"]
        if not _is_int(idx) or not 0 <= idx < len(rules):
            out.append(
                SarifProblem("spec", where + "/ruleIndex", f"{idx!r} is outside tool.driver.rules", "3.27.6")
            )
        elif "ruleId" in res and rules[idx].get("id") != res["ruleId"]:
            out.append(
                SarifProblem(
                    "spec",
                    where + "/ruleIndex",
                    f"rules[{idx}].id is {rules[idx].get('id')!r}, result ruleId is {res['ruleId']!r}",
                    "3.27.6",
                )
            )
        rule = res.get("rule")
        if isinstance(rule, dict) and "index" in rule and rule["index"] != idx:
            out.append(SarifProblem("spec", where + "/rule/index", "differs from ruleIndex", "3.52.5"))
    kind, level = res.get("kind", "fail"), res.get("level")
    if kind != "fail" and level is not None and level != "none":
        out.append(SarifProblem("spec", where + "/level", f"kind {kind!r} requires level 'none'", "3.27.10"))
    message = res.get("message")
    if isinstance(message, dict) and "text" in message and not str(message["text"]).strip():
        out.append(SarifProblem("spec", where + "/message/text", "message text is empty", "3.11.8"))
    fps = res.get("partialFingerprints")
    if isinstance(fps, dict):
        for key in sorted(fps):
            name, _, version = key.rpartition("/v")
            if not name or not version.isdigit():
                out.append(
                    SarifProblem(
                        "spec",
                        where + "/partialFingerprints",
                        f"key {key!r} is not versioned ('name/vN')",
                        "3.27.17",
                    )
                )
    for i, loc in enumerate(_dicts(res.get("locations"))):
        out += _location_problems(loc, [*path, "locations", i], logical, artifacts, primary=True)
    ids: list[Any] = []
    for i, loc in enumerate(_dicts(res.get("relatedLocations"))):
        lpath: list[object] = [*path, "relatedLocations", i]
        out += _location_problems(loc, lpath, logical, artifacts, primary=False)
        if "id" in loc:
            if loc["id"] in ids:
                out.append(
                    SarifProblem("spec", _pointer([*lpath, "id"]), f"duplicate id {loc['id']!r}", "3.28.2")
                )
            ids.append(loc["id"])
    for rpath, region in _walk_regions(res, path):
        out += _region_problems(region, rpath)
    return out


def _all_or_none(
    results: list[dict[str, Any]], prop: str, section: str, path: list[object]
) -> list[SarifProblem]:
    present = [i for i, r in enumerate(results) if r.get(prop) is not None]
    if 0 < len(present) < len(results):
        missing = next(i for i, r in enumerate(results) if r.get(prop) is None)
        return [
            SarifProblem(
                "spec",
                _pointer([*path, missing]),
                f"{prop} is set on {len(present)} of {len(results)} results; it must be set on all or none",
                section,
            )
        ]
    return []


def spec_problems(log: Any, *, column_kind: str | None = "unicodeCodePoints") -> tuple[SarifProblem, ...]:
    """Specification rules the JSON schema cannot express (see the module docstring).

    ``column_kind`` is the unit the producer is expected to use; ``None`` accepts either.
    """
    if not isinstance(log, dict):
        return (SarifProblem("spec", "", "a SARIF log is a JSON object"),)
    out: list[SarifProblem] = []
    for r, run in enumerate(_dicts(log.get("runs"))):
        base: list[object] = ["runs", r]
        tool = run.get("tool")
        driver = tool.get("driver") if isinstance(tool, dict) else None
        rules = _dicts(driver.get("rules")) if isinstance(driver, dict) else []
        logical = _dicts(run.get("logicalLocations"))
        artifacts = _dicts(run.get("artifacts"))
        results = _dicts(run.get("results"))
        out += _all_or_none(results, "suppressions", "3.27.23", [*base, "results"])
        out += _all_or_none(results, "baselineState", "3.27.24", [*base, "results"])
        out += _logical_table_problems(logical, [*base, "logicalLocations"])
        has_text = False
        for i, res in enumerate(results):
            out += _result_problems(res, [*base, "results", i], rules, logical, artifacts)
            for _, region in _walk_regions(res, []):
                if "startLine" in region or "charOffset" in region:
                    has_text = True
        if has_text and "columnKind" not in run:
            out.append(
                SarifProblem("spec", _pointer(base), "columnKind is required for text results", "3.14.27")
            )
        if column_kind is not None and "columnKind" in run and run["columnKind"] != column_kind:
            out.append(
                SarifProblem(
                    "spec",
                    _pointer([*base, "columnKind"]),
                    f"columnKind is {run['columnKind']!r}, expected {column_kind!r}",
                    "3.14.27",
                )
            )
    return tuple(out)


def validate(
    log: Any, schema: SarifSchema, *, column_kind: str | None = "unicodeCodePoints"
) -> tuple[SarifProblem, ...]:
    """All problems of ``log`` (parsed JSON, or bytes parsed with :func:`parse_log`)."""
    if isinstance(log, (bytes, bytearray)):
        try:
            log = parse_log(bytes(log))
        except (UnicodeDecodeError, ValueError) as exc:
            return (SarifProblem("json", "", type(exc).__name__ + ": " + str(exc)),)
    return schema.problems(log) + spec_problems(log, column_kind=column_kind)


def ensure_valid(log: Any, schema: SarifSchema, *, column_kind: str | None = "unicodeCodePoints") -> None:
    """Raise :class:`SarifValidationError` unless ``log`` passes both validators."""
    problems = validate(log, schema, column_kind=column_kind)
    if problems:
        raise SarifValidationError(problems)
