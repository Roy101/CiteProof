"""Typed evaluation context of the rule engine, the legal ``Ref`` paths, and the check signature.

This is the contract between rule-pack authors (YAML), :mod:`citeproof.core.rules.context`
(which builds these facts) and :mod:`citeproof.core.rules.registry` (check functions).
RULE_SPECIFICATION.md describes it in prose; this module is normative.

* Every rule ``Ref`` is a dotted path into one of the ROOT models below. A path is legal iff
  it walks model fields, consuming exactly one free segment for every ``dict`` (e.g.
  ``entry.fields.<name>``, ``evidence.<provider|best>.<attr>``). Paths are validated when a
  rule is loaded (:func:`is_legal_ref`), so a typo is a load error, not a rule that silently
  evaluates to unknown.
* Which roots a rule may use depends on its ``scope`` (:data:`SCOPE_ROOTS`).
* ``evidence.<provider>`` holds the facts of that provider's best candidate for the entry;
  ``evidence.best`` holds the facts of the overall best match. A provider that was
  UNAVAILABLE has ``outcome = unavailable`` and null attributes; a rule that reads it gets
  ``unknown``. ``required_evidence`` turns that into "not evaluable" explicitly.
* Check functions have the signature ``(subject: CheckInput, params: <ParamsModel>) ->
  CheckOutcome``. :class:`CheckInput` carries exactly the roots of the rule's scope.
* Facts that only a fact-producing stage can compute over the whole run (parse failures,
  numbering gaps, mixed abbreviations, engine diagnostics) are published as
  :attr:`DocumentFacts.stage_findings` under fixed codes (RULE_SPECIFICATION.md section 4.1);
  the ``facts.stage_findings`` check projects them into issues.
"""

from __future__ import annotations

import types
from enum import Enum
from typing import Any, Final, Literal, Union, get_args, get_origin

from pydantic import BaseModel, Field, model_validator

from citeproof.model.base import OMIT_IF_NONE, CPModel, Score
from citeproof.model.enums import (
    CitationVia,
    Confidence,
    DuplicateClass,
    MatchDecision,
    Outcome,
    ReadTier,
    RecordSourceFormat,
    RelatedKind,
    RetractionStatus,
    UnavailableReason,
    Verdict,
    WorkKind,
)
from citeproof.model.location import SourceLocation

__all__ = [
    "ROOTS",
    "SCOPE_ROOTS",
    "CheckInput",
    "CheckOutcome",
    "CitationFacts",
    "CtxFacts",
    "DocumentFacts",
    "EntryFacts",
    "FieldFacts",
    "GroupFacts",
    "ProviderFacts",
    "Scope",
    "SubFinding",
    "is_legal_ref",
    "ref_catalogue",
    "ref_value_kind",
]

Scope = Literal["entry", "citation", "group", "document"]


class FieldFacts(CPModel):
    value: str | None = None
    raw: str | None = None
    confidence: Confidence = Confidence.EXACT
    inherited: bool = False
    delimiter: str | None = None


class EntryFacts(CPModel):
    """Facts about one record (all fact-producing stages have run before rules)."""

    key: str | None = None
    logical_key: str
    type: str
    original_type: str
    source_format: RecordSourceFormat
    fields: dict[str, FieldFacts] = Field(default_factory=dict)
    duplicate_field_names: tuple[str, ...] = ()
    doi: str | None = None
    arxiv: str | None = None
    year: int | None = None
    author_families: tuple[str, ...] = ()
    author_count: int = 0
    authors_truncated: bool = False
    authors_corporate_only: bool = Field(
        default=False, description="Every author of the entry is a group (literal) name."
    )
    extraction_confidence: Confidence = Confidence.EXACT
    read_tier: ReadTier | None = Field(
        default=None,
        exclude_if=OMIT_IF_NONE,
        description="How reliably a plain-text reference was read; None for other sources.",
    )
    verdict: Verdict | None = None
    work_kind: WorkKind | None = None
    retraction_status: RetractionStatus | None = None
    duplicate_group_id: str | None = None
    duplicate_class: DuplicateClass | None = None
    is_canonical: bool | None = None
    related_as_source: tuple[RelatedKind, ...] = Field(
        default=(),
        description="Sorted, unique kinds of the RelatedLinks whose source side (per 'direction') is "
        "this record, e.g. 'preprint_of' when this record is the preprint of another record. "
        "Feeds CP-STAT-003 (status.superseded_preprint).",
    )
    cited: bool | None = Field(default=None, description="None when no manuscript/aux was given.")
    citation_count: int | None = None
    style_token_ratio: Score | None = None
    style_compared: bool = False
    signals: tuple[str, ...] = Field(
        default=(), description="Sorted verdict signal codes (model.verdict.SIGNAL_CATALOGUE) for this entry."
    )
    unresolved_parents: tuple[str, ...] = Field(
        default=(), description="crossref/xdata/xref target keys that are not in the bibliography."
    )
    published_version_doi: str | None = Field(
        default=None,
        description="DOI of the published version of this preprint, from a registry relation (evidence).",
    )
    related_keys: dict[RelatedKind, tuple[str, ...]] = Field(
        default_factory=dict,
        description="RelatedLink kind -> sorted keys of OTHER records of this run related to this one.",
    )
    conflicting_near_duplicates: tuple[str, ...] = Field(
        default=(),
        description="Keys of records scoring >= matching upper but separated by a cannot-link "
        "identifier conflict.",
    )
    shared_identifier_conflicts: tuple[str, ...] = Field(
        default=(),
        description="Keys of records sharing an identifier with this one although the metadata "
        "disagree (title and authors), so one identifier is probably wrong.",
    )
    extraction_reasons: tuple[str, ...] = Field(
        default=(), description="Sorted uncertainty reason codes (core.refparse.reasons) of the extraction."
    )
    render_findings: tuple[str, ...] = Field(
        default=(), description="Sorted EngineFinding codes the style engine reported for this key."
    )


class ProviderFacts(CPModel):
    """Facts from one provider's best candidate (or the overall best match for ``best``)."""

    outcome: Outcome
    unavailable_reason: UnavailableReason | None = None
    decision: MatchDecision | None = None
    doi: str | None = None
    title: str | None = None
    year: int | None = None
    years: tuple[int, ...] = Field(
        default=(),
        description="Every year the record reports (issued, print, online, posted), sorted and unique: "
        "the year set of the year.distance comparator.",
    )
    container_title: str | None = None
    short_container_titles: tuple[str, ...] = ()
    volume: str | None = None
    issue: str | None = None
    pages: str | None = None
    publisher: str | None = None
    work_kind: WorkKind | None = None
    author_families: tuple[str, ...] = ()
    authors_corporate_only: bool = Field(
        default=False, description="Every author of the record is a group (literal) name."
    )
    is_retracted: bool | None = None
    flags: tuple[str, ...] = ()


class CtxFacts(CPModel):
    as_of_year: int
    style: str | None = None
    input_formats: tuple[str, ...] = ()
    backend: Literal["bibtex", "biber", "unknown"] = "unknown"
    style_class: Literal["numeric", "author-year", "alphabetic", "note", "unknown"] = Field(
        default="unknown",
        description="Citation label class: from the style table for a known style, else detected "
        "(core.refparse.detect).",
    )
    reference_order: Literal["citation", "alphabetical", "unknown"] = Field(
        default="unknown", description="Order of the reference list required by the style."
    )
    title_case_transform: Literal["sentence", "title", "as-is", "unknown"] = Field(
        default="unknown",
        description="What the style does to title capitalization (decides brace protection).",
    )
    style_fields: tuple[str, ...] = Field(
        default=(),
        description="Sorted field names the .bst declares in its ENTRY block; () when unknown or CSL.",
    )


class GroupFacts(CPModel):
    group_id: str
    cls: DuplicateClass
    size: int
    keys: tuple[str, ...] = ()
    canonical_key: str | None = None
    all_cited_known: bool = False
    cited_member_count: int | None = Field(
        default=None, description="Members cited in the manuscript; None when no manuscript/aux was given."
    )


class CitationFacts(CPModel):
    via: CitationVia
    command: str | None = None
    keys: tuple[str, ...] = ()
    labels: tuple[str, ...] = ()
    resolved: bool = False
    unresolved_keys: tuple[str, ...] = ()
    context: str = "body"
    page: int | None = None
    order_violation_labels: tuple[str, ...] = Field(
        default=(),
        description="Numeric labels first cited here out of sequence (citation-order styles only).",
    )
    labels_sorted: bool | None = Field(
        default=None, description="Numeric labels of this citation in ascending order; None if not numeric."
    )
    attribution_mismatches: tuple[str, ...] = Field(
        default=(),
        description="Sorted '<cited key>:<author|year>' items: explicit author or year disagreements "
        "between this author-year citation's printed text and the cited entry, computed by "
        "core.consistency.attribution. Feeds CP-CONS-004 (consistency.attribution).",
    )


class DocumentFacts(CPModel):
    record_count: int
    citation_count: int
    cited_but_missing: tuple[str, ...] = ()
    uncited: tuple[str, ...] = ()
    numeric_order_violations: int | None = None
    style: str | None = None
    stage_findings: dict[str, tuple[SubFinding, ...]] = Field(
        default_factory=dict,
        description="Findings precomputed by fact-producing stages, keyed by fixed code "
        "(RULE_SPECIFICATION.md section 4.1); read by the 'facts.stage_findings' check.",
    )
    venue_abbreviation_mix: tuple[str, ...] = Field(
        default=(),
        description="Sorted '<venue>|<form>|<prevailing>' items: the venues written in the less common "
        "form (abbreviated or in full) while the bibliography mixes both forms "
        "(core.consistency.abbreviations). Feeds CP-CONS-001.",
    )
    author_format_mix: tuple[str, ...] = Field(
        default=(),
        description="Sorted '<form>|<prevailing>|<entry key>' items: the entries whose given-name format "
        "(initials vs full names) differs from the bibliography's prevailing format "
        "(core.consistency.authors). Feeds CP-CONS-002.",
    )


#: Root name -> type of the root value. ``evidence`` is keyed by provider name or 'best'.
ROOTS: Final[dict[str, Any]] = {
    "entry": EntryFacts,
    "evidence": dict[str, ProviderFacts],
    "ctx": CtxFacts,
    "group": GroupFacts,
    "citation": CitationFacts,
    "document": DocumentFacts,
}

SCOPE_ROOTS: Final[dict[str, tuple[str, ...]]] = {
    "entry": ("entry", "evidence", "ctx"),
    "citation": ("citation", "ctx", "document"),
    "group": ("group", "ctx"),
    "document": ("document", "ctx"),
}


def _walk(tp: Any, segments: list[str]) -> bool:
    if not segments:
        return True
    origin = get_origin(tp)
    if origin in (Union, types.UnionType):
        return any(_walk(a, segments) for a in get_args(tp) if a is not type(None))
    if origin is dict:
        key_tp, val_tp = get_args(tp)
        if (
            isinstance(key_tp, type)
            and issubclass(key_tp, Enum)
            and segments[0] not in {m.value for m in key_tp}
        ):
            return False  # closed key vocabulary (e.g. RelatedKind)
        return _walk(val_tp, segments[1:])
    if isinstance(tp, type) and issubclass(tp, BaseModel):
        field = tp.model_fields.get(segments[0])
        return field is not None and _walk(field.annotation, segments[1:])
    return False  # scalars and tuples cannot be indexed


def is_legal_ref(scope: str, ref: str) -> bool:
    """True if ``ref`` is a valid path for a rule of ``scope``."""
    root, *rest = ref.split(".")
    if root not in SCOPE_ROOTS.get(scope, ()):
        return False
    return _walk(ROOTS[root], rest)


def _terminal(tp: Any, segments: list[str]) -> Any:
    """Annotation reached by walking ``segments`` (assumes a legal path)."""
    if not segments:
        return tp
    origin = get_origin(tp)
    if origin in (Union, types.UnionType):
        for a in get_args(tp):
            if a is not type(None) and _walk(a, segments):
                return _terminal(a, segments)
        return None
    if origin is dict:
        return _terminal(get_args(tp)[1], segments[1:])
    return _terminal(tp.model_fields[segments[0]].annotation, segments[1:])


def ref_value_kind(ref: str) -> Literal["collection", "object", "scalar"]:
    """Kind of value a legal ``ref`` yields: tuples/dicts are 'collection' (legal only for
    ``exists`` and ``in_list``), models 'object' (``exists`` only), everything else 'scalar'.
    ``entry.fields.<name>`` is 'scalar': in value operators it denotes the field's ``value``."""
    root, *rest = ref.split(".")
    tp = _terminal(ROOTS[root], rest)
    if get_origin(tp) in (Union, types.UnionType):
        args = [a for a in get_args(tp) if a is not type(None)]
        tp = args[0] if len(args) == 1 else tp
    if get_origin(tp) in (tuple, dict):
        return "collection"
    if tp is FieldFacts:
        return "scalar"  # shorthand: 'entry.fields.<name>' denotes its '.value' in value operators
    if isinstance(tp, type) and issubclass(tp, BaseModel):
        return "object"
    return "scalar"


def _paths(tp: Any, prefix: str) -> list[str]:
    origin = get_origin(tp)
    if origin in (Union, types.UnionType):
        out: list[str] = []
        for a in get_args(tp):
            if a is not type(None):
                out.extend(_paths(a, prefix))
        return out
    if origin is dict:
        return [prefix + ".*", *_paths(get_args(tp)[1], prefix + ".*")]
    if isinstance(tp, type) and issubclass(tp, BaseModel):
        out = []
        for name in sorted(tp.model_fields):
            out.append(f"{prefix}.{name}")
            out.extend(_paths(tp.model_fields[name].annotation, f"{prefix}.{name}"))
        return out
    return []


def ref_catalogue(scope: str) -> tuple[str, ...]:
    """Every legal path for ``scope`` ('*' = one free segment); used by ``rules schema``."""
    out: list[str] = []
    for root in SCOPE_ROOTS[scope]:
        out.extend(_paths(ROOTS[root], root))
    return tuple(sorted(set(out)))


class SubFinding(CPModel):
    """One of several findings a check reports for one subject (per token, per author, ...)."""

    discriminator: str = Field(description="Fingerprint discriminator, e.g. the offending token.")
    field: str | None = None
    original: str | None = None
    expected: str | None = None
    message_args: dict[str, str] = Field(default_factory=dict)
    location: SourceLocation | None = None
    key: str | None = Field(
        default=None,
        description="The key this finding is about when it is not the subject's own key, e.g. one "
        "unresolved key of a multi-key citation; the issue then carries this key and no record.",
    )


class CheckInput(CPModel):
    """What a check function receives: exactly the roots legal for its scope (others None)."""

    scope: Scope
    entry: EntryFacts | None = None
    evidence: dict[str, ProviderFacts] | None = None
    ctx: CtxFacts
    group: GroupFacts | None = None
    citation: CitationFacts | None = None
    document: DocumentFacts | None = None

    @model_validator(mode="after")
    def _roots_of_scope(self) -> CheckInput:
        present = {r for r in ROOTS if getattr(self, r) is not None}
        if present != set(SCOPE_ROOTS[self.scope]):
            raise ValueError(
                f"CheckInput for scope {self.scope!r} must carry exactly {SCOPE_ROOTS[self.scope]}"
            )
        return self


class CheckOutcome(CPModel):
    """Result of a registered check function.

    ``value`` is the Kleene value used by the condition tree. When ``findings`` is
    non-empty and the rule fires, one Issue is emitted per sub-finding (otherwise one per
    subject). ``expected`` and ``message_args`` feed the issue's expected value and message.
    """

    value: bool | None
    expected: str | None = None
    message_args: dict[str, str] = Field(default_factory=dict)
    findings: tuple[SubFinding, ...] = ()


DocumentFacts.model_rebuild()
