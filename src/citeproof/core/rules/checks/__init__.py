"""Built-in deterministic check functions (escape hatch for logic the declarative AST cannot express).

The built-in :class:`~citeproof.core.rules.registry.CheckRegistry` is assembled from:

* the fixed module tuple :data:`BUILTIN_CHECK_MODULES` ``(bibtex, common, consistency,
  identifiers, metadata, status, style)``; each module contributes its module-level
  ``CHECKS: tuple[CheckSpec, ...]`` (a module without ``CHECKS`` contributes nothing, so a
  new module without checks yet simply adds none);
* the engine's own **fact projections** (:data:`FACT_CHECKS`): checks that only project a
  precomputed fact into findings and belong to no check module (RULE_SPECIFICATION.md
  sections 4.1 and 5.2): ``facts.stage_findings``, ``coverage.unresolved_keys``,
  ``coverage.citations_detectable``,
  ``duplicates.conflicting_near_duplicates``, ``duplicates.shared_identifier_conflicts``,
  ``duplicates.related_records``,
  ``extraction.low_confidence`` and ``extraction.read_tier``.

Plugin checks (entry point group ``citeproof.checks``) are added per run with
:func:`builtin_registry`. Nothing is registered globally: the registry is a value.
All checks here are pure functions of ``(CheckInput, params)``.
"""

from __future__ import annotations

from collections.abc import Iterable
from types import ModuleType
from typing import Final, Literal

from pydantic import Field, field_validator

from citeproof.core.refparse.reasons import DOI_ONLY_REASON
from citeproof.core.rules.checks import (
    bibtex,
    common,
    consistency,
    identifiers,
    metadata,
    status,
    style,
)
from citeproof.core.rules.registry import CheckRegistry, CheckSpec
from citeproof.model.base import CPModel
from citeproof.model.enums import Confidence, ReadTier, RecordSourceFormat, RelatedKind
from citeproof.model.rules_context import CheckInput, CheckOutcome, SubFinding

__all__ = [
    "BUILTIN_CHECK_MODULES",
    "FACT_CHECKS",
    "STAGE_FINDING_CODES",
    "builtin_checks",
    "builtin_registry",
]

#: The fixed, ordered tuple of built-in check modules (ARCHITECTURE.md, rule engine).
BUILTIN_CHECK_MODULES: Final[tuple[ModuleType, ...]] = (
    bibtex,
    common,
    consistency,
    identifiers,
    metadata,
    status,
    style,
)

#: The fixed stage-finding codes of RULE_SPECIFICATION.md section 4.1.
STAGE_FINDING_CODES: Final[tuple[str, ...]] = (
    "bibtex.failed_block",
    "consistency.author_name_variants",
    "consistency.duplicate_label",
    "consistency.numbering_gap",
    "consistency.sort_order",
    "consistency.title_case_mix",
    "consistency.venue_name_variants",
    "coverage.no_citations",
    "engine.approval_orphaned",
    "engine.deprecated_rule",
    "engine.provider_unavailable",
    "engine.replay_differs",
    "engine.suppression_expired",
    "engine.suppression_unjustified",
    "engine.suppression_unused",
    "extract.anchor_mismatch",
    "extract.content_ignored",
    "extract.segmentation_uncertain",
    "render.error",
    "render.unavailable",
)


class _NoParams(CPModel):
    """Checks without parameters reject any key."""


class _StageFindingsParams(CPModel):
    code: str

    @field_validator("code")
    @classmethod
    def _known(cls, v: str) -> str:
        if v not in STAGE_FINDING_CODES:
            raise ValueError(f"unknown stage-finding code {v!r} (RULE_SPECIFICATION.md section 4.1)")
        return v


class _RelatedParams(CPModel):
    kinds: tuple[RelatedKind, ...] = Field(min_length=1)
    side: Literal["source", "any"] = "any"


class _LowConfidenceParams(CPModel):
    below: Confidence


class _ReadTierParams(CPModel):
    tier: ReadTier


def _stage_findings(subject: CheckInput, params: _StageFindingsParams) -> CheckOutcome:
    doc = subject.document
    if doc is None:  # pragma: no cover - CheckInput guarantees the root
        return CheckOutcome(value=None)
    found = doc.stage_findings.get(params.code, ())
    unique: dict[str, SubFinding] = {}
    for sf in sorted(found, key=lambda s: s.discriminator):
        unique.setdefault(sf.discriminator, sf)
    return CheckOutcome(value=bool(unique), findings=tuple(unique.values()))


def _unresolved_keys(subject: CheckInput, params: _NoParams) -> CheckOutcome:
    cit = subject.citation
    if cit is None:  # pragma: no cover
        return CheckOutcome(value=None)
    keys = sorted(set(cit.unresolved_keys))
    findings = tuple(SubFinding(discriminator=k, message_args={"cited_key": k}, key=k) for k in keys)
    return CheckOutcome(value=bool(keys), findings=findings)


def _conflicting_near_duplicates(subject: CheckInput, params: _NoParams) -> CheckOutcome:
    entry = subject.entry
    if entry is None:  # pragma: no cover
        return CheckOutcome(value=None)
    others = sorted(set(entry.conflicting_near_duplicates))
    if not others:
        return CheckOutcome(value=False)
    return CheckOutcome(value=True, message_args={"other_keys": ", ".join(others)})


def _shared_identifier_conflicts(subject: CheckInput, params: _NoParams) -> CheckOutcome:
    entry = subject.entry
    if entry is None:  # pragma: no cover
        return CheckOutcome(value=None)
    others = sorted(set(entry.shared_identifier_conflicts))
    if not others:
        return CheckOutcome(value=False)
    return CheckOutcome(value=True, message_args={"other_keys": ", ".join(others)})


def _related_records(subject: CheckInput, params: _RelatedParams) -> CheckOutcome:
    entry = subject.entry
    if entry is None:  # pragma: no cover
        return CheckOutcome(value=None)
    findings: list[SubFinding] = []
    for kind in sorted(set(params.kinds), key=lambda k: k.value):
        if params.side == "source" and kind not in entry.related_as_source:
            continue
        for other in sorted(set(entry.related_keys.get(kind, ()))):
            findings.append(
                SubFinding(discriminator=f"{kind.value}:{other}", message_args={"other_keys": other})
            )
    findings.sort(key=lambda s: s.discriminator)
    return CheckOutcome(value=bool(findings), findings=tuple(findings))


#: Extraction reasons of a printed reference list split without labels (hanging indents or
#: vertical spacing): its references are cited by author-year text.
_UNLABELLED_LIST_REASONS: Final = frozenset({"entry_split_by_indent", "entry_split_by_spacing"})


def _citations_detectable(subject: CheckInput, params: _NoParams) -> CheckOutcome:
    """Whether every citation of the entry can be detected, so that "never cited" is a fact.

    True for keyed sources (``\\cite`` keys, ``.aux``/``.bcf``) and for printed references with
    labels (numeric or alphabetic citations). False for a reference of an unlabelled PDF list:
    its author-year citations are found by name and year in the running text, which misses
    names with particles, hyphens, diacritics or capitals (``van IJzendoorn``,
    ``Legaz-Garc\u00eda``), so a reference without a detected citation may well be cited."""
    entry = subject.entry
    if entry is None:  # pragma: no cover
        return CheckOutcome(value=None)
    if entry.source_format is not RecordSourceFormat.PDF_REFERENCE:
        return CheckOutcome(value=True)
    return CheckOutcome(value=not (set(entry.extraction_reasons) & _UNLABELLED_LIST_REASONS))


def _low_confidence(subject: CheckInput, params: _LowConfidenceParams) -> CheckOutcome:
    entry = subject.entry
    if entry is None:  # pragma: no cover
        return CheckOutcome(value=None)
    conf = entry.extraction_confidence
    return CheckOutcome(
        value=conf.rank < params.below.rank,
        message_args={"confidence": conf.value, "reasons": ", ".join(sorted(entry.extraction_reasons))},
    )


#: What a plain-text reference of each tier below READABLE gets, in the words of its finding:
#: ``(list read in full, list whose style is checked by DOI only)``.
_READ_TIER_OUTCOMES: Final[dict[ReadTier, tuple[str, str]]] = {
    ReadTier.UNREADABLE: (
        "could not be read reliably, so it was not checked; check its text and punctuation",
        "has no DOI that could be read, and lists in this style are checked by DOI only, so it was "
        "not checked; check it by hand or add its DOI",
    ),
    ReadTier.IDENTIFIER_ONLY: (
        "was checked through its identifier only; its other fields could not be read reliably",
        "was looked up by its DOI only, because lists in this style are checked by DOI only; its "
        "other fields were not compared",
    ),
}


def _read_tier(subject: CheckInput, params: _ReadTierParams) -> CheckOutcome:
    """The reference was read at ``tier``; ``outcome`` says what that meant for it, and why
    (a list whose style is checked by DOI only, extraction reason ``style_checked_by_doi_only``,
    reads every reference without a clean DOI as unreadable and every other one by its DOI)."""
    entry = subject.entry
    if entry is None or entry.read_tier is None:
        return CheckOutcome(value=None)
    if entry.read_tier is not params.tier:
        return CheckOutcome(value=False)
    full, doi_only = _READ_TIER_OUTCOMES.get(params.tier, ("", ""))
    outcome = doi_only if DOI_ONLY_REASON in entry.extraction_reasons else full
    return CheckOutcome(value=True, message_args={"outcome": outcome})


#: Fact projections owned by the engine (no check module of their own).
FACT_CHECKS: Final[tuple[CheckSpec, ...]] = (
    CheckSpec(
        name="coverage.unresolved_keys",
        version="1.0.0",
        scope="citation",
        params_model=_NoParams,
        fn=_unresolved_keys,
        message_args=("cited_key",),
    ),
    CheckSpec(
        name="coverage.citations_detectable",
        version="1.0.0",
        scope="entry",
        params_model=_NoParams,
        fn=_citations_detectable,
    ),
    CheckSpec(
        name="duplicates.conflicting_near_duplicates",
        version="1.0.0",
        scope="entry",
        params_model=_NoParams,
        fn=_conflicting_near_duplicates,
        message_args=("other_keys",),
    ),
    CheckSpec(
        name="duplicates.shared_identifier_conflicts",
        version="1.0.0",
        scope="entry",
        params_model=_NoParams,
        fn=_shared_identifier_conflicts,
        message_args=("other_keys",),
    ),
    CheckSpec(
        name="duplicates.related_records",
        version="1.0.0",
        scope="entry",
        params_model=_RelatedParams,
        fn=_related_records,
        message_args=("other_keys",),
    ),
    CheckSpec(
        name="extraction.low_confidence",
        version="1.0.0",
        scope="entry",
        params_model=_LowConfidenceParams,
        fn=_low_confidence,
        message_args=("confidence", "reasons"),
    ),
    CheckSpec(
        name="extraction.read_tier",
        version="1.0.0",
        scope="entry",
        params_model=_ReadTierParams,
        fn=_read_tier,
        message_args=("outcome",),
    ),
    CheckSpec(
        name="facts.stage_findings",
        version="1.0.0",
        scope="document",
        params_model=_StageFindingsParams,
        fn=_stage_findings,
        message_args=("detail",),
    ),
)


def builtin_checks() -> tuple[CheckSpec, ...]:
    """Every built-in check: module ``CHECKS`` in module order, then the fact projections."""
    specs: list[CheckSpec] = []
    for module in BUILTIN_CHECK_MODULES:
        contributed = getattr(module, "CHECKS", ())
        for spec in contributed:
            if not isinstance(spec, CheckSpec):
                raise TypeError(f"{module.__name__}.CHECKS must contain CheckSpec values only")
            specs.append(spec)
    specs.extend(FACT_CHECKS)
    return tuple(specs)


def builtin_registry(extra: Iterable[CheckSpec] = ()) -> CheckRegistry:
    """The run's registry: built-ins plus ``extra`` (plugin checks); duplicate names raise."""
    return CheckRegistry([*builtin_checks(), *extra])
