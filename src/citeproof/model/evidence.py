"""Evidence and provenance records (ARCHITECTURE.md section 8).

Every external fact used by CiteProof points at an :class:`Evidence` record. Evidence
is content-addressed: ``evidence_id`` is the SHA-256 of the record's stable JSON (all
fields except ``evidence_id`` itself and VOLATILE ones).

Evidence is an INTERPRETATION built by pure code (the provider, the dataset provider,
the render adapter or the approval service). It points at the recorded input it
interprets: ``exchange_id`` (HTTP), ``dataset_lookup_id`` (DATASET) or
``render_run_id`` (RENDER); those records live in the snapshot
(:mod:`citeproof.model.snapshot`). Because the interpretation is deterministic, replaying
a snapshot rebuilds byte-identical evidence; the snapshot does not need to contain it.

Status rules (normative, ARCHITECTURE.md section 6):

* 202, 3xx, 401, 403, 429 and 5xx are always UNAVAILABLE;
* a transport error (no response) is HTTP evidence with ``http_status`` None and
  ``response_sha256`` None, and always UNAVAILABLE;
* NOT_FOUND needs a documented rule (``not_found_rule``, e.g. ``crossref.404_text_plain@1``)
  and either HTTP status 200/400/404/410 or DATASET evidence.
"""

from __future__ import annotations

from typing import Any

from pydantic import Field, model_validator

from citeproof.model.base import (
    VOLATILE,
    CPModel,
    Sha256Hex,
    SortedStrs,
    UtcDatetime,
    canonical_dumps,
    sha256_hex,
    stable_jsonable,
)
from citeproof.model.enums import EvidenceKind, Outcome, UnavailableReason

__all__ = ["NOT_FOUND_HTTP_STATUSES", "UNAVAILABLE_HTTP_STATUSES", "EngineInfo", "Evidence", "EvidenceRef"]

_PROVIDER = r"^[a-z][a-z0-9_]*$"

#: Statuses that can carry a documented "no such record" answer (decided by the provider).
NOT_FOUND_HTTP_STATUSES: frozenset[int] = frozenset({200, 400, 404, 410})


def _forces_unavailable(status: int) -> bool:
    return status in (202, 401, 403, 429) or 300 <= status < 400 or status >= 500


#: Documentation aid; the predicate above is normative.
UNAVAILABLE_HTTP_STATUSES: str = "202, 3xx, 401, 403, 429, 5xx"


class EngineInfo(CPModel):
    """A local engine/dataset that produced evidence (bibtex, pandoc, citeproc-py, RW CSV)."""

    name: str
    version: str
    executable_sha256: Sha256Hex | None = None
    isolation: str | None = Field(
        default=None,
        description="'bwrap', 'sandbox-exec', 'job-object', 'rlimits-only', 'timeout-only' or 'in-process'; "
        "detail['sandbox_level'] holds the matching level (os-sandbox, limits-only or none).",
    )
    detail: dict[str, str] = Field(
        default_factory=dict, description="Style/locale hashes, max_print_line, ..."
    )


class Evidence(CPModel):
    evidence_id: Sha256Hex
    kind: EvidenceKind
    provider: str = Field(
        pattern=_PROVIDER, description="Provider or engine family, e.g. 'crossref', 'doi_ra', 'bibtex'."
    )
    adapter_version: str = Field(
        description="Version of the CiteProof adapter/mapping code that interpreted it."
    )
    request_fingerprint: Sha256Hex | None = Field(
        default=None, description="Hash of the secret-free request (method, URL, sorted params, body hash)."
    )
    exchange_id: Sha256Hex | None = Field(
        default=None, description="HTTP: the snapshot Exchange this evidence interprets."
    )
    dataset_lookup_id: Sha256Hex | None = Field(default=None, description="DATASET: the DatasetLookup.")
    render_run_id: Sha256Hex | None = Field(default=None, description="RENDER: the RenderRun.")
    method: str | None = None
    sanitized_url: str | None = Field(
        default=None, description="URL with api keys, mailto/email and other credentials removed."
    )
    http_status: int | None = Field(default=None, ge=100, le=599)
    outcome: Outcome
    unavailable_reason: UnavailableReason | None = None
    not_found_rule: str | None = Field(
        default=None,
        pattern=r"^[a-z][a-z0-9_]*\.[a-z0-9_.]+@[0-9]+$",
        description="Versioned id of the documented not-found rule, e.g. 'crossref.404_text_plain@1'.",
    )
    response_sha256: Sha256Hex | None = Field(default=None, description="Blob id of the raw response body.")
    response_media_type: str | None = None
    response_size: int | None = Field(default=None, ge=0)
    json_paths_used: SortedStrs = Field(
        default=(), description="JSONPath/XPath expressions read from the body."
    )
    query_interpretation: str | None = Field(default=None, description="e.g. OpenAlex meta.x_query.oql")
    engine: EngineInfo | None = None
    dataset_version: str | None = Field(
        default=None, description="For DATASET evidence: etag or content hash."
    )
    retrieved_at: UtcDatetime = Field(json_schema_extra=VOLATILE)
    attempts: int = Field(default=1, ge=1, json_schema_extra=VOLATILE)
    elapsed_ms: int | None = Field(default=None, ge=0, json_schema_extra=VOLATILE)
    from_cache: bool = Field(default=False, json_schema_extra=VOLATILE)

    @model_validator(mode="after")
    def _invariants(self) -> Evidence:
        if (self.outcome is Outcome.UNAVAILABLE) != (self.unavailable_reason is not None):
            raise ValueError("unavailable_reason is required iff outcome is 'unavailable'")
        if self.kind is EvidenceKind.HTTP and (
            self.request_fingerprint is None or self.sanitized_url is None or self.exchange_id is None
        ):
            raise ValueError("HTTP evidence needs request_fingerprint, sanitized_url and exchange_id")
        if self.kind is EvidenceKind.DATASET and (self.dataset_lookup_id is None or not self.dataset_version):
            raise ValueError("DATASET evidence needs dataset_lookup_id and dataset_version")
        if self.kind is EvidenceKind.RENDER and (self.render_run_id is None or self.engine is None):
            raise ValueError("RENDER evidence needs render_run_id and engine")
        forced = self.http_status is not None and _forces_unavailable(self.http_status)
        if forced and self.outcome is not Outcome.UNAVAILABLE:
            raise ValueError(f"HTTP {self.http_status} must map to outcome 'unavailable'")
        # transport-level failure: no response exists
        transport_failure = self.kind is EvidenceKind.HTTP and self.http_status is None
        has_body = self.response_sha256 is not None
        if transport_failure and (self.outcome is not Outcome.UNAVAILABLE or has_body):
            raise ValueError("HTTP evidence without a status is a transport error: unavailable, no body")
        if (self.outcome is Outcome.NOT_FOUND) != (self.not_found_rule is not None):
            raise ValueError("not_found_rule is required iff outcome is 'not_found'")
        if self.outcome is Outcome.NOT_FOUND:
            http_ok = self.kind is EvidenceKind.HTTP and self.http_status in NOT_FOUND_HTTP_STATUSES
            if not (http_ok or self.kind is EvidenceKind.DATASET):
                raise ValueError("NOT_FOUND requires HTTP status in {200, 400, 404, 410} or DATASET evidence")
        return self

    @classmethod
    def build(cls, **fields: Any) -> Evidence:
        """Construct evidence and fill ``evidence_id`` with its content hash."""
        tmp = cls(evidence_id="0" * 64, **fields)
        return tmp.model_copy(update={"evidence_id": tmp.expected_id()})

    def expected_id(self) -> str:
        """Content hash over all non-volatile fields except ``evidence_id``; stores verify it on import."""
        stable = stable_jsonable(self)
        stable.pop("evidence_id", None)
        return sha256_hex(canonical_dumps(stable))


class EvidenceRef(CPModel):
    """Pointer from a derived fact to the evidence (and the exact paths) it was read from."""

    evidence_id: Sha256Hex
    provider: str = Field(pattern=_PROVIDER)
    json_paths: SortedStrs = ()
