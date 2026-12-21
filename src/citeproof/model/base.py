"""Base class, scalar types and canonical serialization for every CiteProof model.

Determinism contract (ARCHITECTURE.md section 11):

* Every model is a pydantic v2 ``CPModel``: ``extra="forbid"``, frozen, no custom
  serializers. Collections are ``tuple`` (ordered) or ``dict`` (serialized with sorted
  keys). ``set``/``frozenset`` are never used in models.
* ``canonical_json()`` produces the one byte representation used for hashing, storage
  and export: UTF-8, ``sort_keys``, no insignificant whitespace, ``allow_nan=False``,
  trailing newline.
* Fields annotated with :data:`VOLATILE` (wall-clock timestamps, durations, host data)
  are written to storage but excluded from ``stable_json()``/``content_hash()``, so the
  run result hash never depends on time.
* Fields annotated with :data:`PRIVATE` (host name) are never exported by default:
  :meth:`CPModel.export_json` drops them; reports use ``export_json``, not
  ``canonical_json`` (storage only).
* Fields declared with :data:`OMIT_IF_NONE` (``Field(exclude_if=OMIT_IF_NONE)``) are left out
  of every serialization while they are ``None``. Optional fields added after a release use
  it, so the bytes (and hashes) of results that do not use them stay what they were.
* Floats are only allowed through :data:`Score` (rounded to 6 decimal places, range
  0..1). Weights are integers (milli-bits); PDF coordinates are signed integer
  centipoints (glyphs outside the visible page box have negative coordinates); sizes are
  non-negative.
* Free text inside hashed models must not carry run-specific noise (object reprs such as
  ``at 0x7f3a...``, absolute temp paths). :data:`DeterministicText` enforces that.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, date, datetime
from typing import Annotated, Any, ClassVar, Final

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field
from pydantic_core import to_jsonable_python

__all__ = [
    "OMIT_IF_NONE",
    "PRIVATE",
    "VOLATILE",
    "CPModel",
    "CentipointSize",
    "Centipoints",
    "DeterministicText",
    "IsoDate",
    "Millibits",
    "NonEmptyStr",
    "RelPath",
    "Score",
    "Sha256Hex",
    "SortedStrs",
    "UtcDatetime",
    "canonical_dumps",
    "check_deterministic_text",
    "export_jsonable",
    "sha256_hex",
    "stable_jsonable",
]

#: ``json_schema_extra`` marker for fields excluded from stable hashes.
VOLATILE: Final[dict[str, Any]] = {"citeproof_volatile": True}
#: ``json_schema_extra`` marker for fields that are volatile AND never exported by default (host).
PRIVATE: Final[dict[str, Any]] = {"citeproof_volatile": True, "citeproof_private": True}


def OMIT_IF_NONE(value: Any) -> bool:
    """``exclude_if`` predicate: the field is not serialized while it is ``None``."""
    return value is None


#: Run-specific noise that must never reach a hashed text field. A ``0x...`` right after a
#: slash is part of an identifier (the DOI ``10.1553/0x0031aefb``), not an object address.
_OBJECT_REPR = re.compile(r"(?<!/)\b0x[0-9a-fA-F]{6,}\b")
#: Absolute filesystem paths other than the sandbox mount point ``/work``. URLs are allowed
#: (the ``//`` of a scheme is excluded by the look-behind), and so is a slash right after a
#: closing bracket, which occurs inside registered DOIs such as
#: ``10.36721/pjps/30/3(special)/03.06.2017/5695/1133-1138`` and never starts a path.
_ABS_PATH = re.compile(r"(?<![\w/:.~)\]}-])/(?!work(?:/|\b))[A-Za-z0-9_.~-]+/")


def canonical_dumps(obj: Any) -> bytes:
    """Serialize JSON-compatible data to canonical bytes (sorted keys, compact, UTF-8, ``\\n``)."""
    text = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return text.encode("utf-8") + b"\n"


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _round6(v: float) -> float:
    r = round(float(v), 6)
    return 0.0 if r == 0 else r  # normalise -0.0


def _to_utc(v: datetime) -> datetime:
    return v.astimezone(UTC)


def check_deterministic_text(v: str) -> str:
    """Reject object reprs and absolute host paths (normalize engine work dirs to ``/work``)."""
    if _OBJECT_REPR.search(v):
        raise ValueError("text contains an object address (0x...); use a fixed template with args")
    if _ABS_PATH.search(v):
        raise ValueError("text contains an absolute host path; normalize it to '/work' or a relative path")
    return v


def _sorted_unique(v: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(sorted(set(v)))


def _rel_path(v: str) -> str:
    if v.startswith("/") or "\\" in v or (len(v) > 1 and v[1] == ":"):
        raise ValueError("paths in models must be project-relative POSIX paths (privacy: no absolute paths)")
    if any(part == ".." for part in v.split("/")):
        raise ValueError("'..' is not allowed in project-relative paths")
    return v


Sha256Hex = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
NonEmptyStr = Annotated[str, Field(min_length=1)]
Score = Annotated[float, Field(ge=0.0, le=1.0), AfterValidator(_round6)]
Millibits = int  # Fellegi-Sunter weight in 1/1000 bit; integer so sums are exact.
Centipoints = int  # signed 1/100 PDF point; coordinates are rounded before storage (may be < 0).
CentipointSize = Annotated[int, Field(ge=0)]  # non-negative lengths (widths, font sizes) in 1/100 pt.
UtcDatetime = Annotated[AwareDatetime, AfterValidator(_to_utc)]
SortedStrs = Annotated[tuple[str, ...], AfterValidator(_sorted_unique)]
RelPath = Annotated[str, Field(min_length=1), AfterValidator(_rel_path)]
DeterministicText = Annotated[str, AfterValidator(check_deterministic_text)]


def _calendar_date(v: str) -> str:
    try:
        date.fromisoformat(v)
    except ValueError:
        raise ValueError(f"{v} is not a calendar date") from None
    return v


IsoDate = Annotated[str, Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"), AfterValidator(_calendar_date)]


def _is_volatile(field: Any) -> bool:
    extra = field.json_schema_extra
    return isinstance(extra, dict) and bool(extra.get("citeproof_volatile"))


def _is_private(field: Any) -> bool:
    extra = field.json_schema_extra
    return isinstance(extra, dict) and bool(extra.get("citeproof_private"))


def _omitted(field: Any, value: Any) -> bool:
    """True when ``value`` of ``field`` is left out of serializations (``exclude_if``)."""
    predicate = getattr(field, "exclude_if", None)
    return predicate is not None and bool(predicate(value))


def export_jsonable(value: Any, *, include_private: bool = False) -> Any:
    """JSON-compatible data with every field (VOLATILE included) except PRIVATE ones."""
    if isinstance(value, CPModel):
        out: dict[str, Any] = {}
        for name, field in type(value).model_fields.items():
            if _is_private(field) and not include_private:
                continue
            item = getattr(value, name)
            if _omitted(field, item):
                continue
            out[field.alias or name] = export_jsonable(item, include_private=include_private)
        return out
    if isinstance(value, (list, tuple)):
        return [export_jsonable(v, include_private=include_private) for v in value]
    if isinstance(value, dict):
        return {str(k): export_jsonable(v, include_private=include_private) for k, v in value.items()}
    return to_jsonable_python(value, bytes_mode="base64")


def stable_jsonable(value: Any) -> Any:
    """Recursively convert to JSON-compatible data, dropping VOLATILE fields of CPModels."""
    if isinstance(value, CPModel):
        out: dict[str, Any] = {}
        for name, field in type(value).model_fields.items():
            if _is_volatile(field):
                continue
            item = getattr(value, name)
            if _omitted(field, item):
                continue
            out[field.alias or name] = stable_jsonable(item)
        return out
    if isinstance(value, (list, tuple)):
        return [stable_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): stable_jsonable(v) for k, v in value.items()}
    return to_jsonable_python(value, bytes_mode="base64")


class CPModel(BaseModel):
    """Root of all CiteProof models: frozen, strict about unknown keys, canonical JSON."""

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        populate_by_name=True,
        validate_default=True,
        ser_json_bytes="base64",
        val_json_bytes="base64",
        use_enum_values=False,
    )

    #: Bumped when the serialized shape of the model changes incompatibly.
    schema_version: ClassVar[int] = 1

    def canonical_json(self) -> bytes:
        """All fields (VOLATILE and PRIVATE included) as canonical bytes. STORAGE ONLY.

        Reports and API responses use :meth:`export_json`, which drops PRIVATE fields.
        """
        return canonical_dumps(self.model_dump(mode="json", by_alias=True))

    def export_json(self, *, include_private: bool = False) -> bytes:
        """Canonical bytes for export (JSON report, SARIF properties, HTML, API): no PRIVATE fields."""
        return canonical_dumps(export_jsonable(self, include_private=include_private))

    def stable_json(self) -> bytes:
        """Canonical bytes without VOLATILE fields; the input of every content hash."""
        return canonical_dumps(stable_jsonable(self))

    def content_hash(self) -> str:
        """SHA-256 hex digest of :meth:`stable_json`."""
        return sha256_hex(self.stable_json())
