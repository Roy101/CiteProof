"""Static-analysis issues (findings), fingerprints, suppressions and baseline entries."""

from __future__ import annotations

from pydantic import Field, field_validator, model_validator

from citeproof.model.base import VOLATILE, CPModel, DeterministicText, IsoDate, UtcDatetime
from citeproof.model.correction import Correction
from citeproof.model.enums import (
    BaselineState,
    CorrectionMode,
    RuleCategory,
    Severity,
    SuppressionKind,
    SuppressionStatus,
)
from citeproof.model.evidence import EvidenceRef
from citeproof.model.location import SourceLocation
from citeproof.model.matching import TraceStep

__all__ = ["BaselineEntry", "Fingerprints", "Issue", "Suppression", "SuppressionRecord", "issue_sort_key"]

_FP = r"^[0-9a-f]{32}$"


class Fingerprints(CPModel):
    """SARIF ``partialFingerprints`` (research note 10 section 8.2; ARCHITECTURE.md section 22).

    identity = H("v1", rule_id, logical_key or "<document>", field or "<entry>", discriminator)
    value    = H("v1", identity, H(NFC+whitespace-collapsed original value or "<absent>"))

    * ``logical_key`` is :attr:`BibRecord.logical_key` (``key:<casefold key>[#n]`` or the
      content-derived ``pdf:<hash>`` for keyless PDF references), never a printed label
      or a record ordinal, so renumbering/reordering references keeps identities.
    * ``discriminator`` is supplied by the rule: "" for one finding per (rule, record,
      field); the offending token for per-token checks; for citation-scope rules the hash of
      the normalized citing context plus the ordinal among IDENTICAL contexts. It is never
      a document position.
    Both truncated to 32 hex chars. No line numbers: moving an entry keeps both stable.
    Implementation: :mod:`citeproof.core.rules.fingerprints`.
    """

    identity: str = Field(pattern=_FP, alias="citeproofIdentity/v1")
    value: str = Field(pattern=_FP, alias="citeproofValue/v1")


def _non_blank(value: str) -> str:
    """A justification must say something: whitespace alone is refused (as for inline
    directives, where it is CP-ENG-001)."""
    if not value.strip():
        raise ValueError("a suppression needs a justification (whitespace alone is not one)")
    return value


class Suppression(CPModel):
    """SARIF ``suppression`` object attached to an Issue."""

    kind: SuppressionKind
    status: SuppressionStatus = SuppressionStatus.ACCEPTED
    justification: str = Field(min_length=1)
    location: SourceLocation | None = Field(default=None, description="Where the inSource directive is.")

    @field_validator("justification")
    @classmethod
    def _justified(cls, value: str) -> str:
        return _non_blank(value)


class SuppressionRecord(CPModel):
    """Persistent external suppression (project state / suppression file). Justification is mandatory."""

    rule_id: str
    identity: str = Field(pattern=_FP)
    value: str | None = Field(
        default=None, pattern=_FP, description="If set, only this exact value is suppressed."
    )
    justification: str = Field(min_length=1)
    status: SuppressionStatus = SuppressionStatus.ACCEPTED
    author: str | None = None
    created: UtcDatetime | None = Field(default=None, json_schema_extra=VOLATILE)
    expires: IsoDate | None = Field(
        default=None,
        description="Last day (inclusive) the suppression applies, compared with the run's as_of_date "
        "only (never the wall clock).",
    )

    @field_validator("justification")
    @classmethod
    def _justified(cls, value: str) -> str:
        return _non_blank(value)

    def active_on(self, as_of_date: str) -> bool:
        """True if the suppression applies on ``as_of_date`` (ISO dates compare lexically)."""
        unexpired = self.expires is None or as_of_date <= self.expires
        return self.status is SuppressionStatus.ACCEPTED and unexpired


class BaselineEntry(CPModel):
    rule_id: str
    key: str | None
    field: str | None
    severity: Severity
    fingerprints: Fingerprints


class Issue(CPModel):
    rule_id: str
    rule_version: str
    severity: Severity
    category: RuleCategory
    message: DeterministicText
    logical_key: str | None = Field(default=None, description="Fingerprint component; None = document.")
    discriminator: str = Field(default="", description="Fingerprint component (see Fingerprints).")
    record_id: str | None = Field(default=None, description="None for document-level issues.")
    key: str | None = Field(
        default=None, description="Citation key or printed label of the affected reference."
    )
    field: str | None = None
    location: SourceLocation | None = None
    related_locations: tuple[SourceLocation, ...] = ()
    original: str | None = None
    expected: str | None = None
    evidence: tuple[EvidenceRef, ...] = ()
    correction_policy: CorrectionMode = CorrectionMode.NONE
    fix: Correction | None = None
    fingerprints: Fingerprints
    baseline_state: BaselineState | None = Field(
        default=None, description="Set on all issues or none (SARIF)."
    )
    suppressions: tuple[Suppression, ...] | None = Field(
        default=None, description="None = not computed; () = computed, not suppressed (SARIF 3.27.23)."
    )
    trace: tuple[TraceStep, ...] = ()

    @model_validator(mode="after")
    def _shape(self) -> Issue:
        if self.severity is Severity.OFF and self.baseline_state is not BaselineState.ABSENT:
            raise ValueError("severity 'off' issues are not emitted (except baseline 'absent' records)")
        if self.fix is not None and self.correction_policy is CorrectionMode.NONE:
            raise ValueError("a fix requires correction_policy suggest/autofix")
        return self


def issue_sort_key(i: Issue) -> tuple[str, int, int, str, str, str]:
    """Total, None-safe order of issues: location, then rule, then fingerprints.

    (rule_id, identity, value) is unique per result, so the key is total.
    """
    loc = i.location
    return (
        (loc.path or "") if loc else "",
        (loc.line or 0) if loc else 0,
        (loc.pdf_page or 0) if loc else 0,
        i.rule_id,
        i.fingerprints.identity,
        i.fingerprints.value,
    )
