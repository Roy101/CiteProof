"""Rule YAML schema: rule metadata + whitelisted condition AST (docs/research/10 section 7).

This module defines the SHAPE of rules only. Load-time semantics live in
:mod:`citeproof.core.rules`:

* ``loader`` reads YAML with ruamel.yaml (YAML 1.2, duplicate keys rejected), validates
  with :data:`RuleFileAdapter`, maps pydantic error locations to ``file:line:col``,
  rejects duplicate ids, unknown ``check`` names and invalid ``check`` params (each
  registered check has its own pydantic params model);
* :class:`Rule` itself validates every ``Ref`` as a full path against the typed context
  schema in :mod:`citeproof.model.rules_context` (root legal for the scope, every segment
  an existing field), and ``required_evidence.fields`` against ``ProviderFacts``;
* ``evaluator`` implements Kleene three-valued logic (True/False/None) with no
  short-circuiting so traces are complete and order independent.

Semantics: ``preconditions`` decide applicability (anything but True => not applicable,
counted for metrics); ``conditions`` True => an Issue; ``required_evidence`` not met =>
"not evaluable" (neither pass nor finding). A requirement ``{source: X, fields: [f..]}``
is met iff provider X's outcome for the entry is FOUND and every listed ProviderFacts
field is non-null; ``source: any`` is met iff at least ``min_sources`` independent source
LINEAGES (``model.correction.PROVIDER_LINEAGE``) meet it. UNAVAILABLE never meets it.
"""

from __future__ import annotations

from typing import Annotated, Any, Final, Literal

from pydantic import Discriminator, Field, Tag, TypeAdapter, field_validator, model_validator

from citeproof.model.base import CPModel
from citeproof.model.correction import IDENTITY_FIELDS
from citeproof.model.enums import CorrectionMode, RuleCategory, Severity
from citeproof.model.re2_fallback import load_re2, uses_any_byte
from citeproof.model.rules_context import ProviderFacts, is_legal_ref, ref_value_kind

#: google-re2, or the pure-Python fallback with the same syntax and semantics where google-re2
#: cannot be installed (the browser edition).
re2 = load_re2()

__all__ = [
    "CATEGORY_AREA",
    "CATEGORY_SLUG",
    "CORRECTION_KINDS",
    "SARIF_LEVEL",
    "AllOf",
    "AnyOf",
    "Check",
    "CheckCall",
    "Compare",
    "Condition",
    "CorrectionKind",
    "CorrectionPolicy",
    "Deprecation",
    "Equals",
    "Exists",
    "InList",
    "Matches",
    "NotOp",
    "Ref",
    "RequiredEvidence",
    "Rule",
    "RuleDescriptor",
    "RuleFileAdapter",
    "Similarity",
    "iter_condition_nodes",
    "re2_options",
]


def re2_options() -> Any:
    """RE2 options used for every rule pattern (UTF-8, no stderr logging)."""
    opts = re2.Options()
    opts.log_errors = False
    return opts


SARIF_LEVEL: Final[dict[Severity, str]] = {
    Severity.OFF: "none",
    Severity.INFO: "note",
    Severity.WARNING: "warning",
    Severity.ERROR: "error",
}

#: Category -> area of built-in rule ids (``CP-<AREA>-NNN``; RULE_SPECIFICATION.md section 9).
CATEGORY_AREA: Final[dict[RuleCategory, str]] = {
    RuleCategory.SYNTAX: "SYN",
    RuleCategory.INTEGRITY: "INT",
    RuleCategory.METADATA: "META",
    RuleCategory.DUPLICATES: "DUP",
    RuleCategory.CONSISTENCY: "CONS",
    RuleCategory.STYLE: "STYLE",
    RuleCategory.STATUS: "STAT",
    RuleCategory.COVERAGE: "COV",
    RuleCategory.EXTRACTION: "EXT",
    RuleCategory.ENGINE: "ENG",
}

#: Category -> long slug used for built-in rule file names, SARIF taxa and the UI
#: (the spec's names: "BibTeX syntax", "reference integrity", ...).
CATEGORY_SLUG: Final[dict[RuleCategory, str]] = {
    RuleCategory.SYNTAX: "bibtex-syntax",
    RuleCategory.INTEGRITY: "reference-integrity",
    RuleCategory.METADATA: "metadata-accuracy",
    RuleCategory.DUPLICATES: "duplicates",
    RuleCategory.CONSISTENCY: "citation-consistency",
    RuleCategory.STYLE: "style-compliance",
    RuleCategory.STATUS: "publication-status",
    RuleCategory.COVERAGE: "manuscript-coverage",
    RuleCategory.EXTRACTION: "extraction-uncertainty",
    RuleCategory.ENGINE: "engine-diagnostics",
}

#: The four correction policies of RULE_SPECIFICATION.md section 6, derived by
#: :attr:`Rule.correction_kind` from the stored ``CorrectionMode`` (none/suggest/autofix).
CorrectionKind = Literal["none", "suggest", "requires-approval", "auto-safe"]
CORRECTION_KINDS: Final[tuple[str, ...]] = ("none", "suggest", "requires-approval", "auto-safe")

#: Dotted path into the evaluation context. No indexing, calls or arithmetic.
Ref = Annotated[str, Field(pattern=r"^(entry|evidence|ctx|group|citation|document)(\.[A-Za-z0-9_\-]+)+$")]
Normalize = Literal["none", "casefold", "nfkc_casefold", "ascii_fold"]
Scalar = str | int | bool | None


class _Op(CPModel):
    pass


class Exists(_Op):
    exists: Ref


class EqualsArgs(_Op):
    ref: Ref
    value: Scalar = None
    other: Ref | None = None
    normalize: Normalize = "none"

    @model_validator(mode="after")
    def _one_rhs(self) -> EqualsArgs:
        if self.other is not None and self.value is not None:
            raise ValueError("equals takes either 'value' or 'other', not both")
        if self.other is None and "value" not in self.model_fields_set:
            raise ValueError("equals needs 'value' or 'other' (use 'exists' to test for null)")
        if self.other is None and self.value is None:
            raise ValueError("equals with value null is not allowed; use 'not: {exists: ...}'")
        return self


class Equals(_Op):
    equals: EqualsArgs


class MatchesArgs(_Op):
    ref: Ref
    pattern: str = Field(description="RE2 syntax; compiled at load time (no backreferences, linear time).")

    @model_validator(mode="after")
    def _compile(self) -> MatchesArgs:
        try:
            re2.compile(self.pattern, re2_options())
        except Exception as exc:  # re2.error is not a ValueError subclass
            raise ValueError(f"invalid RE2 pattern {self.pattern!r}: {exc}") from None
        if uses_any_byte(self.pattern):
            # \C can stop inside a UTF-8 character; the pure-Python fallback cannot follow it there.
            raise ValueError(f"invalid RE2 pattern {self.pattern!r}: \\C (any byte) is not allowed")
        return self


class Matches(_Op):
    matches: MatchesArgs


class InListArgs(_Op):
    ref: Ref
    values: tuple[str | int, ...] = Field(min_length=1)
    normalize: Normalize = "none"


class InList(_Op):
    in_list: InListArgs


class SimilarityArgs(_Op):
    ref: Ref
    other: Ref
    metric: Literal["indel_ratio", "levenshtein_ratio", "token_jaccard"] = "indel_ratio"
    normalize: Normalize = "nfkc_casefold"
    gte: float | None = Field(default=None, ge=0, le=1)
    lt: float | None = Field(default=None, ge=0, le=1)

    @model_validator(mode="after")
    def _one_bound(self) -> SimilarityArgs:
        if (self.gte is None) == (self.lt is None):
            raise ValueError("exactly one of 'gte' / 'lt' is required")
        return self


class Similarity(_Op):
    similarity: SimilarityArgs


class CompareArgs(_Op):
    """Numeric comparison. Booleans are not numbers here; a non-numeric operand is unknown."""

    ref: Ref
    op: Literal["lt", "le", "gt", "ge", "eq", "ne"]
    value: int | float | None = None
    other: Ref | None = None

    @field_validator("value", mode="before")
    @classmethod
    def _not_bool(cls, v: Any) -> Any:
        if isinstance(v, bool):
            raise ValueError("compare 'value' must be a number, not a boolean")
        return v

    @model_validator(mode="after")
    def _one_rhs(self) -> CompareArgs:
        if (self.value is None) == (self.other is None):
            raise ValueError("compare takes exactly one of 'value' / 'other'")
        return self


class Compare(_Op):
    compare: CompareArgs


class CheckCall(_Op):
    """Reference to a named, versioned, deterministic check function in the registry."""

    name: str = Field(pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
    params: dict[str, Any] = Field(default_factory=dict)


class Check(_Op):
    check: CheckCall


class AllOf(_Op):
    all: tuple[Condition, ...] = Field(min_length=1)


class AnyOf(_Op):
    any: tuple[Condition, ...] = Field(min_length=1)


class NotOp(_Op):
    not_: Condition = Field(alias="not")


_TAGS: Final[dict[type[_Op], str]] = {
    Exists: "exists",
    Equals: "equals",
    Matches: "matches",
    InList: "in_list",
    Similarity: "similarity",
    Compare: "compare",
    Check: "check",
    AllOf: "all",
    AnyOf: "any",
    NotOp: "not",
}


def _cond_tag(v: Any) -> str | None:
    if isinstance(v, dict):
        return next(iter(v)) if len(v) == 1 else None  # exactly one operator per node
    return _TAGS.get(type(v))


Condition = Annotated[
    Annotated[Exists, Tag("exists")]
    | Annotated[Equals, Tag("equals")]
    | Annotated[Matches, Tag("matches")]
    | Annotated[InList, Tag("in_list")]
    | Annotated[Similarity, Tag("similarity")]
    | Annotated[Compare, Tag("compare")]
    | Annotated[Check, Tag("check")]
    | Annotated[AllOf, Tag("all")]
    | Annotated[AnyOf, Tag("any")]
    | Annotated[NotOp, Tag("not")],
    Discriminator(
        _cond_tag,
        custom_error_type="unknown_operator",
        custom_error_message="condition node must have exactly one whitelisted operator: "
        + ", ".join(sorted(_TAGS.values())),
    ),
]

for _m in (AllOf, AnyOf, NotOp):
    _m.model_rebuild()


def iter_condition_nodes(c: Any) -> Any:
    """Yield every node of a condition tree, depth-first, in document order."""
    yield c
    if isinstance(c, AllOf):
        for x in c.all:
            yield from iter_condition_nodes(x)
    elif isinstance(c, AnyOf):
        for x in c.any:
            yield from iter_condition_nodes(x)
    elif isinstance(c, NotOp):
        yield from iter_condition_nodes(c.not_)


class RequiredEvidence(_Op):
    source: str = Field(pattern=r"^([a-z][a-z0-9_]*|any)$", description="Provider name or 'any'.")
    fields: tuple[str, ...] = Field(default=(), description="ProviderFacts attributes that must be non-null.")
    min_sources: int = Field(default=1, ge=1, description="For 'any': independent lineages required.")

    @model_validator(mode="after")
    def _known_fields(self) -> RequiredEvidence:
        unknown = [f for f in self.fields if f not in ProviderFacts.model_fields]
        if unknown:
            raise ValueError(f"required_evidence.fields not in ProviderFacts: {unknown}")
        if self.source != "any" and self.min_sources != 1:
            raise ValueError("min_sources applies to source 'any' only")
        return self


class CorrectionPolicy(_Op):
    mode: CorrectionMode = CorrectionMode.NONE
    field: str | None = None
    from_ref: Ref | None = Field(
        default=None, description="Where the corrected value comes from (evidence.*)."
    )
    requires_agreement: int = Field(
        default=1, ge=1, description="Independent source LINEAGES that must agree (not providers)."
    )
    basis: Literal["identifier_lookup", "any"] = Field(
        default="any",
        description="'identifier_lookup': only values from a lookup of an identifier already in the entry.",
    )

    @model_validator(mode="after")
    def _shape(self) -> CorrectionPolicy:
        if self.mode is CorrectionMode.NONE and (self.field or self.from_ref or self.basis != "any"):
            raise ValueError("mode 'none' takes no field, from_ref or basis")
        if self.mode is CorrectionMode.AUTOFIX and (self.field is None or self.from_ref is None):
            raise ValueError("autofix policies need 'field' and 'from_ref'")
        if self.from_ref is not None and self.field is None:
            raise ValueError("'from_ref' needs 'field' (the field the value is written to)")
        if (
            self.mode is CorrectionMode.AUTOFIX
            and self.from_ref
            and not self.from_ref.startswith("evidence.")
        ):
            raise ValueError("autofix values must come from external evidence")
        if (
            self.mode is CorrectionMode.AUTOFIX
            and self.field in IDENTITY_FIELDS
            and self.basis != "identifier_lookup"
        ):
            raise ValueError(
                f"autofix of identity field {self.field!r} requires basis 'identifier_lookup' (else: suggest)"
            )
        return self


class Deprecation(_Op):
    message: str
    deprecated_since: str
    replaced_by: tuple[str, ...] = ()
    available_until: str | None = None


RuleId = Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9]{1,9}-[A-Z]{2,8}-[0-9]{3}$")]
Format = Literal["bibtex", "biblatex", "bbl", "latex", "pdf", "text"]


class Rule(_Op):
    """One rule. ``CP-`` ids are reserved for built-in rules; plugins use their own prefix."""

    id: RuleId
    name: str = Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")
    description: str = Field(min_length=1)
    category: RuleCategory
    severity: Severity
    scope: Literal["entry", "citation", "group", "document"] = "entry"
    field: str | None = Field(
        default=None, description="Primary field the rule is about (fingerprint component)."
    )
    message: str = Field(min_length=1, description="string.Template over a fixed set of names (${key}, ...).")
    preconditions: Condition | None = None
    conditions: Condition
    required_evidence: tuple[RequiredEvidence, ...] = ()
    correction_policy: CorrectionPolicy = CorrectionPolicy()
    applicable_formats: tuple[Format, ...] = Field(min_length=1)
    applicable_styles: tuple[str, ...] = ("*",)
    version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")
    deprecated: bool | Deprecation = False
    tags: tuple[str, ...] = Field(default=(), max_length=10)
    help_uri: str | None = None
    precision: Literal["very-high", "high", "medium", "low"] = "high"

    @model_validator(mode="after")
    def _refs_exist(self) -> Rule:
        bad = [r for r in _rule_refs(self) if not is_legal_ref(self.scope, r)]
        if bad:
            raise ValueError(
                f"unknown ref path(s) for scope {self.scope!r}: {bad} "
                "(see 'citeproof rules schema' for the legal paths)"
            )
        misuse = _operand_misuse(self)
        if misuse:
            raise ValueError(f"operator not applicable to the value kind of its ref: {misuse}")
        if self.id.startswith("CP-") and self.id.split("-")[1] != CATEGORY_AREA[self.category]:
            raise ValueError(
                f"built-in id {self.id!r} must use area CP-{CATEGORY_AREA[self.category]} for "
                f"category {self.category.value!r}"
            )
        return self

    @property
    def correction_kind(self) -> CorrectionKind:
        """The policy of RULE_SPECIFICATION.md section 6 (none/suggest/requires-approval/auto-safe).

        ``suggest`` without a target ``field`` is advisory (an expected value or a manuscript
        suggestion, never a FieldDiff); ``suggest`` with a ``field`` -- or on a ``group`` rule,
        whose consolidation diffs come from the duplicates stage -- produces a Correction
        that is applied only after approval; ``autofix`` is auto-safe (applied by
        ``fix --approve-autofix`` when every runtime gate holds, else downgraded).
        """
        mode = self.correction_policy.mode
        if mode is CorrectionMode.NONE:
            return "none"
        if mode is CorrectionMode.AUTOFIX:
            return "auto-safe"
        if self.correction_policy.field is not None or self.scope == "group":
            return "requires-approval"
        return "suggest"

    def descriptor(self, effective_severity: Severity | None = None) -> RuleDescriptor:
        dep = self.deprecated
        return RuleDescriptor(
            id=self.id,
            name=self.name,
            version=self.version,
            category=self.category,
            description=self.description,
            default_severity=self.severity,
            effective_severity=effective_severity or self.severity,
            tags=self.tags,
            help_uri=self.help_uri,
            precision=self.precision,
            deprecated=bool(dep),
            replaced_by=dep.replaced_by if isinstance(dep, Deprecation) else (),
        )


def _operand_misuse(rule: Rule) -> list[str]:
    """Collections only support exists/in_list; models only exists (RULE_SPECIFICATION.md 2.3)."""
    out: list[str] = []
    for root in (rule.preconditions, rule.conditions):
        if root is None:
            continue
        for node in iter_condition_nodes(root):
            if isinstance(node, Exists):
                continue
            allowed = {"scalar", "collection"} if isinstance(node, InList) else {"scalar"}
            for ref in _ref_values(node):
                if is_legal_ref(rule.scope, ref) and ref_value_kind(ref) not in allowed:
                    out.append(f"{_TAGS[type(node)]}: {ref}")
    return out


def _ref_values(node: Any) -> list[str]:
    if isinstance(node, Exists):
        return [node.exists]
    args = getattr(node, next(iter(type(node).model_fields)), None)
    out: list[str] = []
    for attr in ("ref", "other"):
        v = getattr(args, attr, None)
        if isinstance(v, str):
            out.append(v)
    return out


def _rule_refs(rule: Rule) -> list[str]:
    refs: list[str] = []
    for root in (rule.preconditions, rule.conditions):
        if root is not None:
            for node in iter_condition_nodes(root):
                if isinstance(node, (Exists, Equals, Matches, InList, Similarity, Compare)):
                    refs.extend(_ref_values(node))
    if rule.correction_policy.from_ref:
        refs.append(rule.correction_policy.from_ref)
    return refs


class RuleDescriptor(CPModel):
    """The subset of a rule that reports need (SARIF reportingDescriptor, HTML rule table)."""

    id: str
    name: str
    version: str
    category: RuleCategory
    description: str
    default_severity: Severity
    effective_severity: Severity
    tags: tuple[str, ...] = ()
    help_uri: str | None = None
    precision: str = "high"
    deprecated: bool = False
    replaced_by: tuple[str, ...] = ()


RuleFileAdapter: TypeAdapter[list[Rule]] = TypeAdapter(list[Rule])
