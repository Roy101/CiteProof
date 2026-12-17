"""Run manifest and the top-level analysis result whose hash identifies a run's outcome.

Determinism tuple (ARCHITECTURE.md section 11): equal ``inputs``, ``config_hash``,
``rules_hash``, ``state`` (suppressions, baseline, approvals), ``versions`` (packages,
engines, plugins, data and dataset hashes), ``style`` and ``snapshot_id`` (which covers
``as_of_date`` and the dataset versions) imply an equal ``result_hash``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from pydantic import Field, model_validator

from citeproof.model.base import PRIVATE, VOLATILE, CPModel, IsoDate, Sha256Hex, UtcDatetime
from citeproof.model.citation import CitationOccurrence, occurrence_sort_key
from citeproof.model.correction import Correction
from citeproof.model.document import InputArtifact, StyleRef
from citeproof.model.duplicates import DuplicateGroup, KeyMigrationMap, KeyRename, RelatedLink
from citeproof.model.enums import RunMode
from citeproof.model.evidence import EngineInfo
from citeproof.model.fields import Diagnostic
from citeproof.model.issue import Issue, issue_sort_key
from citeproof.model.links import RecordLink
from citeproof.model.metrics import MetricValue, RuleApplicability
from citeproof.model.record import BibRecord, record_sort_key
from citeproof.model.render import RenderResult, StyleComparison
from citeproof.model.rules import RuleDescriptor
from citeproof.model.suggestion import ManuscriptSuggestion, ReviewRequired
from citeproof.model.verdict import VerificationResult

__all__ = ["RESULT_SORT_KEYS", "AnalysisResult", "Report", "RunManifest", "SoftwareVersions", "StateHashes"]


class SoftwareVersions(CPModel):
    citeproof: str
    python: str = Field(description="'3.12.15' (major.minor.micro)")
    unicodedata: str = Field(description="unicodedata.unidata_version")
    packages: dict[str, str] = Field(
        description="Resolved closure of output-affecting packages (incl. transitive, e.g. pydantic-core, "
        "latexcodec): name -> exact version. Must agree with uv.lock."
    )
    engines: tuple[EngineInfo, ...] = Field(default=(), description="bibtex, kpsewhich, pandoc, bwrap ...")
    plugins: dict[str, str] = Field(
        default_factory=dict, description="Loaded entry-point plugins -> version."
    )
    data: dict[str, str] = Field(
        default_factory=dict,
        description="Packaged data hashes: rules, metrics, provider relevance table, CSL snapshot, venue "
        "lists, word lists.",
    )
    datasets: dict[str, str] = Field(
        default_factory=dict,
        description="User-fetched datasets used (Retraction Watch, LTWA): name -> version@sha256.",
    )


class StateHashes(CPModel):
    """Hashes of the project state that changes results (canonical JSON of the EFFECTIVE sets).

    An empty set hashes like any other value, so 'no suppressions' is also recorded.
    """

    suppressions_sha256: Sha256Hex = Field(description="Effective external suppressions (file + store).")
    baseline_sha256: Sha256Hex = Field(description="Baseline used for baseline_state, or of 'null'.")
    approvals_sha256: Sha256Hex = Field(description="Approval decisions keyed by correction_id.")


def _by(key: Callable[[Any], Any]) -> Callable[[Sequence[Any]], bool]:
    def ok(items: Sequence[Any]) -> bool:
        keys = [key(x) for x in items]
        return keys == sorted(keys) and len(set(keys)) == len(keys)

    return ok


#: Total sort key of every AnalysisResult collection. Keys are unique within a collection.
RESULT_SORT_KEYS: dict[str, Callable[[Any], Any]] = {
    "records": lambda r: (r.artifact_id, r.ordinal),
    "citations": lambda c: occurrence_sort_key(c.occurrence_id),
    "record_links": lambda li: (li.left_record_id, li.right_record_id),
    "verifications": lambda v: record_sort_key(v.record_id),
    "issues": issue_sort_key,
    "corrections": lambda c: c.correction_id,
    "duplicate_groups": lambda g: g.group_id,
    "related_links": lambda li: (li.a, li.b, li.kind.value),
    "key_renames": lambda k: record_sort_key(k.record_id),
    "renders": lambda r: (r.style.kind.value, r.style.name, r.engine.name if r.engine else ""),
    "style_comparisons": lambda s: (s.expected_record_id, s.actual_record_id, s.level),
    "metrics": lambda m: (m.key, m.population.value, m.stratum),
    "rule_applicability": lambda a: a.rule_id,
    "diagnostics": lambda d: d.stable_json(),
    # Ends with the proposal, the page reason and the full location: one finding can propose
    # several values for the same printed reference (one per differing author, say), and
    # those are distinct suggestions.
    "suggestions": lambda s: (
        s.location.path or "",
        s.location.line or 0,
        s.location.pdf_page or 0,
        s.record_id or "",
        tuple(s.rule_ids),
        s.original_text,
        s.key or "",
        s.proposed_text is None,
        s.proposed_text or "",
        s.page_unavailable_reason or "",
        s.location.stable_json(),
    ),
    "review_required": lambda r: record_sort_key(r.record_id),
}


class AnalysisResult(CPModel):
    """The deterministic outcome. ``result_hash`` = SHA-256 of its stable JSON.

    Every collection is sorted by :data:`RESULT_SORT_KEYS` and unique under it (use
    :meth:`canonical` to build one from unsorted stage outputs). SARIF all-or-none:
    ``baseline_state`` and ``suppressions`` are set on every issue or on none.
    """

    records: tuple[BibRecord, ...]
    citations: tuple[CitationOccurrence, ...] = ()
    record_links: tuple[RecordLink, ...] = ()
    verifications: tuple[VerificationResult, ...] = ()
    issues: tuple[Issue, ...] = ()
    corrections: tuple[Correction, ...] = ()
    duplicate_groups: tuple[DuplicateGroup, ...] = ()
    related_links: tuple[RelatedLink, ...] = ()
    key_migration_map: KeyMigrationMap | None = None
    key_renames: tuple[KeyRename, ...] = ()
    renders: tuple[RenderResult, ...] = ()
    style_comparisons: tuple[StyleComparison, ...] = ()
    metrics: tuple[MetricValue, ...] = ()
    rule_applicability: tuple[RuleApplicability, ...] = ()
    diagnostics: tuple[Diagnostic, ...] = ()
    suggestions: tuple[ManuscriptSuggestion, ...] = ()
    review_required: tuple[ReviewRequired, ...] = ()

    @classmethod
    def canonical(cls, **collections: Any) -> AnalysisResult:
        """Sort every collection by its total key, then validate."""
        sorted_cols = {
            name: tuple(sorted(value, key=RESULT_SORT_KEYS[name])) if name in RESULT_SORT_KEYS else value
            for name, value in collections.items()
        }
        return cls(**sorted_cols)

    @model_validator(mode="after")
    def _canonical_order(self) -> AnalysisResult:
        for name, key in RESULT_SORT_KEYS.items():
            if not _by(key)(getattr(self, name)):
                raise ValueError(f"AnalysisResult.{name} must be sorted by its total key and unique")
        if self.issues:
            if len({i.baseline_state is None for i in self.issues}) != 1:
                raise ValueError("baseline_state must be set on all issues or on none (SARIF)")
            if len({i.suppressions is None for i in self.issues}) != 1:
                raise ValueError("suppressions must be set on all issues or on none (SARIF)")
        return self


class RunManifest(CPModel):
    """Recorded in every report. Everything that determines the result is here (plus the snapshot)."""

    manifest_version: int = 2
    command: str = Field(pattern=r"^[a-z][a-z\-]*$", description="CLI/API run command, e.g. 'check'.")
    stages_run: tuple[str, ...] = Field(description="Stages executed, in pipeline order.")
    mode: RunMode
    inputs: tuple[InputArtifact, ...]
    config_hash: Sha256Hex
    rules_hash: Sha256Hex
    state: StateHashes
    style: StyleRef | None = Field(default=None, description="Resolved style incl. its content sha256.")
    versions: SoftwareVersions
    snapshot_id: Sha256Hex = Field(
        description="Evidence snapshot used/produced. Always present (an empty snapshot when nothing was "
        "fetched), so as_of_date is content-addressed."
    )
    as_of_date: IsoDate = Field(
        description="Reference date: an explicit run input (--as-of, default: today's UTC date at run "
        "start), stored in and taken from the snapshot on replay."
    )
    providers_enabled: tuple[str, ...] = ()
    result_hash: Sha256Hex
    started_at: UtcDatetime | None = Field(default=None, json_schema_extra=VOLATILE)
    finished_at: UtcDatetime | None = Field(default=None, json_schema_extra=VOLATILE)
    host: str | None = Field(
        default=None, json_schema_extra=PRIVATE, description="Never exported by default."
    )

    @model_validator(mode="after")
    def _sorted(self) -> RunManifest:
        ids = [a.artifact_id for a in self.inputs]
        if ids != sorted(set(ids)):
            raise ValueError("inputs must be unique and sorted by artifact_id")
        if list(self.providers_enabled) != sorted(set(self.providers_enabled)):
            raise ValueError("providers_enabled must be sorted and unique")
        if self.style is not None and self.style.sha256 is None:
            raise ValueError("the manifest records the resolved style's sha256")
        return self


class Report(CPModel):
    manifest: RunManifest
    result: AnalysisResult
    rules: tuple[RuleDescriptor, ...] = Field(
        default=(), description="Descriptors of every loaded rule, sorted by id (SARIF reportingDescriptors)."
    )

    @model_validator(mode="after")
    def _consistent(self) -> Report:
        if self.manifest.result_hash != self.result.content_hash():
            raise ValueError("manifest.result_hash must equal result.content_hash()")
        ids = [r.id for r in self.rules]
        if ids != sorted(set(ids)):
            raise ValueError("rules must be unique and sorted by id")
        return self
