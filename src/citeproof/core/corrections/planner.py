"""Correction planning (VERIFICATION_PROTOCOL.md section 14; RULE_SPECIFICATION.md section 6).

:func:`plan_corrections` turns the facts of a run into reviewable :class:`Correction`\\ s. It is
pure and deterministic; it never deletes an entry, never replaces a work by another one and
never generates a value: every proposed value comes from external evidence (a registry record
of the entry's own work cluster), from a deterministic rule applied to the entry's own content,
or from another member of a duplicate group.

Sources of field diffs
    1. **Registry differences.** ``VerificationResult.field_differences`` holds, per entry, the
       differences against the adopted record of the entry's work cluster (section 14.1, with
       the authority order and the agreeing lineages). Only ``VERIFIED_WITH_CORRECTIONS``,
       ``METADATA_MISMATCH`` and ``ID_POINTS_ELSEWHERE`` carry them. A rule whose correction
       policy names a ``field`` and takes its value from ``evidence.*`` (for example
       CP-META-006 ``volume``) claims the difference of that field: the diff gets the rule id
       and the rule's policy decides the mode. Differences no rule claims (an author list, an
       entry type) form one verdict correction per entry (``reason = "verdict:<VERDICT>"``),
       always ``suggest``. A field outside the verdict comparison (a user rule's ``issn``) may
       take the rule's evidence value under the same verdicts.
    2. **Rule repairs.** A policy with a ``field`` and no evidence source (CP-SYN-008 month
       macro, CP-INT-008 DOI repair, CP-INT-010 DOI from URL) takes the check's ``expected``
       value (basis ``rule``).
    3. **Duplicate consolidation.** ``DuplicateGroup.proposed_diffs`` (basis
       ``consolidation``) on the canonical entry, and the key-reference rewrites
       (:class:`KeyReference`, ``crossref``/``xdata``/... naming a migrated key) of the group's
       key migrations. Both always need approval. A value donated only by a member whose own
       identity is in doubt (verdict ``IDENTIFIER_CONFLICT``, ``ID_POINTS_ELSEWHERE``,
       ``HYBRID_SUSPECTED`` or ``LIKELY_FABRICATED``) is withheld: it may belong to another
       publication.

Writing values
    Registry values are written by :func:`citeproof.core.corrections.protect.format_value`
    (brace protection, LaTeX encoding, delimiters). A value that cannot be written safely is
    withheld (the issue stays). A difference in a value inherited through
    ``crossref``/``xdata`` targets the parent (``FieldDiff.target_record_id`` and the parent's
    logical key and field name); the child is never given a copy of the parent's field. When
    another entry inherits the same parent value, a registry difference found for one child is
    withheld (note ``shared_parent:<field>``): editing the parent would change every sibling
    on evidence about one of them. The child and its siblings are listed for review
    (``correction:shared_parent``).

Mode (section 14.3, RULE_SPECIFICATION.md section 6)
    ``autofix`` only for a rule with an ``autofix`` policy when every gate holds for every
    diff: verdict ``VERIFIED_WITH_CORRECTIONS``; a ``.bib`` entry; no removal; basis neither
    ``consolidation`` nor ``user``; an identity field (and a ``basis: identifier_lookup``
    policy) only from an identifier lookup; at least ``requires_agreement`` agreeing source
    lineages; no conflicting value in the adopted set (:data:`CONFLICT_FIELDS`; a field
    whose conflicts cannot be checked is not autofixed); the value is the entry's own (not
    inherited); no brace protection was dropped. Otherwise the correction is ``suggest``
    with ``reason = "downgraded:<gate>"``.

Approvals (ARCHITECTURE.md section 5.1, ADR-023)
    The state of a correction is the stored approval with the same ``correction_id`` (a hash
    of the diffs' content identities: logical key, field, op, before, after). Approvals that
    match no correction of the run are orphaned and published as the stage finding
    ``engine.approval_orphaned`` (CP-ENG-003); approvals in state ``applied`` are not
    reported (their change is already in the file, so their correction is gone by design).

Review required
    One :class:`ReviewRequired` row per entry that needs a person: a verdict other than
    ``VERIFIED``/``VERIFIED_WITH_CORRECTIONS``, a retraction status, a pending suggested
    correction, a non-canonical duplicate member, a key rename or a low-confidence
    extraction. Such entries are kept and listed, never removed or substituted.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final

from citeproof.core.corrections.protect import (
    FormattedValue,
    Style,
    delimit,
    format_value,
    inner_value,
    needs_latex,
)
from citeproof.core.matching.comparators import record_view
from citeproof.core.normalize.dates import MONTH_MACROS
from citeproof.core.normalize.latex import latex_to_text
from citeproof.core.normalize.names import family_key, parse_name_list
from citeproof.core.normalize.titles import TitleSource, normalize_title, strip_markup
from citeproof.model.correction import IDENTITY_FIELDS, Correction, FieldDiff
from citeproof.model.duplicates import DuplicateGroup, KeyRename
from citeproof.model.enums import (
    ApprovalState,
    Confidence,
    CorrectionMode,
    DiffBasis,
    DiffOp,
    RecordSourceFormat,
    RetractionStatus,
    Verdict,
)
from citeproof.model.evidence import EvidenceRef
from citeproof.model.fields import FieldValue
from citeproof.model.issue import Issue
from citeproof.model.provider import ProviderRecord
from citeproof.model.record import BibRecord, record_sort_key
from citeproof.model.rules import CorrectionPolicy, Rule
from citeproof.model.rules_context import SubFinding
from citeproof.model.suggestion import ReviewRequired
from citeproof.model.verdict import VerificationResult

__all__ = [
    "CONFLICT_FIELDS",
    "ORPHAN_CODE",
    "PLAN_RULE",
    "CorrectionPlan",
    "KeyReference",
    "autofix_gate",
    "plan_corrections",
    "select_applicable",
]

PLAN_RULE: Final = "corrections.plan@1"
ORPHAN_CODE: Final = "engine.approval_orphaned"

#: Verdicts whose registry differences may be proposed (section 14).
_DIFF_VERDICTS: Final = frozenset(
    {Verdict.VERIFIED_WITH_CORRECTIONS, Verdict.METADATA_MISMATCH, Verdict.ID_POINTS_ELSEWHERE}
)
#: Verdicts that need no review of the entry itself.
_SETTLED_VERDICTS: Final = frozenset({Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS})
_REVIEW_RETRACTION: Final = frozenset(
    {
        RetractionStatus.RETRACTED,
        RetractionStatus.PARTIALLY_RETRACTED,
        RetractionStatus.WITHDRAWN,
        RetractionStatus.REMOVED,
        RetractionStatus.EXPRESSION_OF_CONCERN,
        RetractionStatus.AMBIGUOUS,
    }
)
#: Verdicts under which an entry's own values may belong to another work: such an entry never
#: donates a value to its duplicate group's canonical entry.
_UNTRUSTED_DONORS: Final = frozenset(
    {
        Verdict.IDENTIFIER_CONFLICT,
        Verdict.ID_POINTS_ELSEWHERE,
        Verdict.HYBRID_SUSPECTED,
        Verdict.LIKELY_FABRICATED,
    }
)
_BIB_FORMATS: Final = frozenset({RecordSourceFormat.BIBTEX_ENTRY, RecordSourceFormat.BIBLATEX_ENTRY})

#: Field names the verdict policy may use for one compared field (``year`` may be written as
#: ``date``, ``number`` as ``issue``, ``journal`` as ``journaltitle``).
_ALIASES: Final[Mapping[str, frozenset[str]]] = {
    "year": frozenset({"year", "date"}),
    "date": frozenset({"year", "date"}),
    "number": frozenset({"number", "issue"}),
    "issue": frozenset({"number", "issue"}),
    "journal": frozenset({"journal", "journaltitle"}),
    "journaltitle": frozenset({"journal", "journaltitle"}),
}
#: Fields the verdict policy compares (section 3); a rule may not bypass its decision for them.
_COMPARED: Final = frozenset(
    {
        "title",
        "author",
        "year",
        "date",
        "journal",
        "journaltitle",
        "booktitle",
        "volume",
        "number",
        "issue",
        "pages",
        "publisher",
        "doi",
        "@type",
    }
)


# -- adopted-set values for the conflict check (section 14.2) ---------------------------------


def _fold(text: str | None) -> str:
    return " ".join((text or "").casefold().split())


def _title_values(r: ProviderRecord) -> tuple[str, ...]:
    if not r.title:
        return ()
    out = [normalize_title(r.title, TitleSource.MARKUP).key]
    if r.subtitle:
        out.append(normalize_title(f"{r.title}: {r.subtitle}", TitleSource.MARKUP).key)
    return tuple(out)


def _authors(r: ProviderRecord) -> tuple[str, ...]:
    if not r.authors:
        return ()
    fams = [family_key(p) for p in r.authors if not p.is_others]
    return (" ".join(f for f in fams if f),)


def _single(get: Callable[[ProviderRecord], str | None]) -> Callable[[ProviderRecord], tuple[str, ...]]:
    def values(r: ProviderRecord) -> tuple[str, ...]:
        v = get(r)
        return (_fold(v),) if v is not None and v.strip() else ()

    return values


def _pages(r: ProviderRecord) -> str | None:
    p = record_view(r).pages
    return None if p is None else p.bibtex()


def _year(r: ProviderRecord) -> str | None:
    if r.issued is not None:
        return str(r.issued.year)
    return str(r.year_set[0]) if r.year_set else None


_CONTAINER = _single(lambda r: strip_markup(r.container_title) if r.container_title else None)
_ISSUE = _single(lambda r: r.issue)

#: Per field, the comparable values of one adopted-set record. A field missing here cannot be
#: checked for conflicts, so it is never autofixed.
CONFLICT_FIELDS: Final[Mapping[str, Callable[[ProviderRecord], tuple[str, ...]]]] = {
    "title": _title_values,
    "author": _authors,
    "year": _single(_year),
    "date": _single(_year),
    "journal": _CONTAINER,
    "journaltitle": _CONTAINER,
    "booktitle": _CONTAINER,
    "volume": _single(lambda r: r.volume),
    "number": _ISSUE,
    "issue": _ISSUE,
    "pages": _single(_pages),
    "publisher": _single(lambda r: strip_markup(r.publisher) if r.publisher else None),
    "doi": _single(lambda r: r.identifiers.doi),
}


def _proposed_key(name: str, after: str) -> str:
    if name == "title":
        return normalize_title(after, TitleSource.PLAIN).key
    if name == "author":
        people = parse_name_list(after)
        return " ".join(f for f in (family_key(p) for p in people.persons if not p.is_others) if f)
    return _fold(after)


def _conflict(name: str, after: str, adopted: Sequence[ProviderRecord] | None) -> str | None:
    """``None`` if no adopted-set record disagrees with ``after``; else the gate name."""
    if adopted is None or not adopted:
        return "conflict_unknown"
    get = CONFLICT_FIELDS.get(name)
    if get is None:
        return "conflict_unknown"
    key = _proposed_key(name, after)
    for r in adopted:
        values = get(r)
        if values and key not in values:
            return "conflict"
    return None


# -- inputs and outputs ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class KeyReference:
    """A key-reference field (``crossref``, ``xdata``, ``related``, ...) of ``record_id`` that
    names a migrated key: ``after`` is its new decoded value; ``rule_id`` is the rule of the
    duplicate group whose migration it follows (CP-DUP-001 or CP-DUP-002)."""

    record_id: str
    field: str
    after: str
    rule_id: str


@dataclass(frozen=True, slots=True)
class CorrectionPlan:
    corrections: tuple[Correction, ...]
    issues: tuple[Issue, ...]
    orphaned_approvals: tuple[str, ...]
    stage_findings: dict[str, tuple[SubFinding, ...]]
    review_required: tuple[ReviewRequired, ...]


@dataclass
class _Draft:
    """A correction under construction (one record, one rule or the verdict)."""

    record_id: str
    rule_id: str | None
    reason: str
    policy: CorrectionPolicy | None
    diffs: list[FieldDiff] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    gates: list[str] = field(default_factory=list)
    attach: list[tuple[str, str | None, str | None]] = field(default_factory=list)
    correction_id: str | None = None


@dataclass(frozen=True, slots=True)
class _Target:
    record: BibRecord
    name: str
    value: FieldValue | None
    #: Other entries inheriting the same parent value (empty for an own field).
    siblings: tuple[str, ...] = ()


# -- planning --------------------------------------------------------------------------------


class _Planner:
    def __init__(
        self,
        records: Sequence[BibRecord],
        verifications: Sequence[VerificationResult],
        adopted: Mapping[str, Sequence[ProviderRecord]],
        ascii_artifacts: Mapping[str, bool],
    ) -> None:
        self.records = {r.record_id: r for r in records}
        self.verifications = {v.record_id: v for v in verifications}
        self.adopted = adopted
        ascii_map: dict[str, bool] = {}
        for r in records:
            if r.artifact_id in ascii_artifacts:
                ascii_map[r.artifact_id] = ascii_artifacts[r.artifact_id]
            else:
                ascii_map[r.artifact_id] = ascii_map.get(r.artifact_id, True) and r.raw_text.isascii()
        self.ascii = ascii_map
        #: (parent record id, inherited raw value) -> the children inheriting it.
        inheritors: dict[tuple[str, str | None], set[str]] = {}
        for r in records:
            for fv in r.inherited.values():
                parent_id = fv.provenance.inherited_from
                if parent_id:
                    inheritors.setdefault((parent_id, fv.raw), set()).add(r.record_id)
        self.inheritors = inheritors
        #: Records to review because a parent edit was withheld (record id -> reasons).
        self.shared_parent_review: dict[str, set[str]] = {}

    # -- targets and values

    def target(self, record: BibRecord, name: str) -> _Target | None:
        """Where ``record``'s value of ``name`` is written: its own field, the parent's field
        for an inherited value, or the record itself when the field is absent (ADD)."""
        own = record.fields.get(name)
        if own is not None:
            return _Target(record, name, own)
        inherited = record.inherited.get(name)
        if inherited is None:
            return _Target(record, name, None)
        parent = self.records.get(inherited.provenance.inherited_from or "")
        if parent is None:
            return None
        siblings = tuple(
            sorted(self.inheritors.get((parent.record_id, inherited.raw), set()) - {record.record_id})
        )
        if name in parent.fields and parent.fields[name].raw == inherited.raw:
            return _Target(parent, name, parent.fields[name], siblings)
        same = sorted(n for n, fv in parent.fields.items() if fv.raw == inherited.raw)
        if len(same) != 1:
            return None
        return _Target(parent, same[0], parent.fields[same[0]], siblings)

    def shared_parent(self, record: BibRecord, tgt: _Target, field_name: str, draft: _Draft) -> bool:
        """Whether a registry value for ``record`` would edit a parent value other entries
        inherit too; if so the edit is withheld and the entries are listed for review."""
        if not tgt.siblings:
            return False
        draft.notes.append(f"shared_parent:{field_name}")
        for rid in (record.record_id, tgt.record.record_id, *tgt.siblings):
            self.shared_parent_review.setdefault(rid, set()).add("correction:shared_parent")
        return True

    def latex(self, target: BibRecord, original: str | None) -> bool:
        return needs_latex(original or target.raw_text, file_ascii=self.ascii.get(target.artifact_id, False))

    def registry_diff(
        self, record: BibRecord, diff: FieldDiff, rule_id: str | None, draft: _Draft
    ) -> FieldDiff | None:
        """A verdict-policy difference made writable (target, raw value), or ``None``."""
        if diff.field == "@type":
            if diff.after is None:
                return None
            formatted = format_value("@type", diff.after)
            if formatted is None:
                draft.notes.append("withheld:@type")
                return None
            return _rebuild(diff, record, record, "@type", diff.before, formatted.raw, rule_id)
        tgt = self.target(record, diff.field)
        if tgt is None:
            draft.notes.append(f"withheld:{diff.field}")
            return None
        if self.shared_parent(record, tgt, diff.field, draft):
            return None
        before = tgt.value.raw if tgt.value is not None else None
        if diff.op is DiffOp.REMOVE:
            if before is None:
                return None
            return _rebuild(diff, record, tgt.record, tgt.name, before, None, rule_id)
        if diff.after is None:
            return None
        formatted = format_value(
            tgt.name,
            diff.after,
            original_raw=before,
            delimiter=tgt.value.delimiter if tgt.value is not None else None,
            latex=self.latex(tgt.record, before),
        )
        if formatted is None:
            draft.notes.append(f"withheld:{diff.field}")
            return None
        if formatted.dropped:
            draft.notes.append("protection_dropped:" + ",".join(formatted.dropped))
            draft.gates.append("protection")
        if before is not None and formatted.raw == before:
            return None
        return _rebuild(diff, record, tgt.record, tgt.name, before, formatted.raw, rule_id)

    def value_diff(
        self,
        record: BibRecord,
        name: str,
        formatted: FormattedValue,
        *,
        basis: DiffBasis,
        rule_id: str | None,
        evidence: tuple[EvidenceRef, ...] = (),
        agreeing: tuple[str, ...] = (),
        tgt: _Target | None = None,
    ) -> FieldDiff | None:
        tgt = tgt if tgt is not None else self.target(record, name)
        if tgt is None:
            return None
        before = tgt.value.raw if tgt.value is not None else None
        if before is not None and before == formatted.raw:
            return None
        return FieldDiff(
            record_id=record.record_id,
            target_record_id=None if tgt.record.record_id == record.record_id else tgt.record.record_id,
            logical_key=_logical_key(tgt.record),
            key=record.key,
            field=tgt.name,
            op=DiffOp.ADD if before is None else DiffOp.CHANGE,
            before=before,
            after=formatted.raw,
            basis=basis,
            evidence=evidence,
            rule_id=rule_id,
            agreeing_lineages=agreeing if evidence else (),
        )

    # -- mode

    def mode(self, draft: _Draft, diffs: Sequence[FieldDiff]) -> tuple[CorrectionMode, str]:
        policy = draft.policy
        if policy is None or policy.mode is not CorrectionMode.AUTOFIX:
            return CorrectionMode.SUGGEST, draft.reason
        record = self.records[draft.record_id]
        v = self.verifications.get(draft.record_id)
        gates = list(draft.gates)
        for d in diffs:
            gate = autofix_gate(
                d,
                policy,
                verdict=v.verdict if v is not None else None,
                source_format=record.source_format,
                adopted=self.adopted.get(draft.record_id),
            )
            if gate is not None:
                gates.append(gate)
        if gates:
            return CorrectionMode.SUGGEST, f"downgraded:{gates[0]}"
        return CorrectionMode.AUTOFIX, draft.reason


def autofix_gate(
    diff: FieldDiff,
    policy: CorrectionPolicy,
    *,
    verdict: Verdict | None,
    source_format: RecordSourceFormat,
    adopted: Sequence[ProviderRecord] | None,
) -> str | None:
    """The first runtime gate (RULE_SPECIFICATION.md section 6, VERIFICATION_PROTOCOL.md
    section 14.3) that ``diff`` fails under ``policy``, or ``None`` if it may be autofixed."""
    if verdict is not Verdict.VERIFIED_WITH_CORRECTIONS:
        return "verdict"
    if source_format not in _BIB_FORMATS:
        return "source_format"
    if diff.op is DiffOp.REMOVE:
        return "removal"
    if diff.basis in (DiffBasis.CONSOLIDATION, DiffBasis.USER, DiffBasis.RULE):
        return "basis"
    if policy.basis == "identifier_lookup" and diff.basis is not DiffBasis.IDENTIFIER_LOOKUP:
        return "identifier_lookup"
    if diff.field in IDENTITY_FIELDS and diff.basis is not DiffBasis.IDENTIFIER_LOOKUP:
        return "identity_field"
    if diff.target_record_id is not None and diff.target_record_id != diff.record_id:
        return "inherited"
    if len(diff.agreeing_lineages) < policy.requires_agreement:
        return "agreement"
    return _conflict(diff.field, _registry_text(diff), adopted)


def _registry_text(diff: FieldDiff) -> str:
    """The proposed value as text, for comparison with the adopted set."""
    raw = diff.after or ""
    inner = inner_value(raw)
    return latex_to_text(inner if inner is not None else raw)


def _logical_key(record: BibRecord) -> str:
    if record.logical_key:
        return record.logical_key
    if record.key:
        return f"key:{record.key.casefold()}"
    return f"key:{record.record_id}"


def _rebuild(
    diff: FieldDiff,
    record: BibRecord,
    target: BibRecord,
    name: str,
    before: str | None,
    after: str | None,
    rule_id: str | None,
) -> FieldDiff | None:
    op = diff.op
    if op is DiffOp.CHANGE and before is None:
        op = DiffOp.ADD
    if op is DiffOp.ADD and before is not None:
        op = DiffOp.CHANGE
    if op is DiffOp.CHANGE and before == after:
        return None
    return FieldDiff(
        record_id=record.record_id,
        target_record_id=None if target.record_id == record.record_id else target.record_id,
        logical_key=_logical_key(target),
        key=record.key,
        field=name,
        op=op,
        before=before if op is not DiffOp.ADD else None,
        after=after,
        basis=diff.basis,
        evidence=diff.evidence,
        rule_id=rule_id if rule_id is not None else diff.rule_id,
        agreeing_lineages=diff.agreeing_lineages,
    )


def _aliases(name: str) -> frozenset[str]:
    return _ALIASES.get(name, frozenset({name}))


def _is_suppressed(issue: Issue) -> bool:
    return bool(issue.suppressions)


def _rule_value(name: str, expected: str, original: FieldValue | None) -> FormattedValue | None:
    """A rule's expected value as a raw value: a month macro or a bare number stays bare."""
    text = expected.strip()
    if not text:
        return None
    if name == "month" and text.casefold() in MONTH_MACROS:
        return FormattedValue(text.casefold())
    style: Style = "brace"
    if original is not None and original.delimiter == "quote":
        style = "quote"
    if original is not None and original.delimiter == "bare" and text.isdigit():
        style = "bare"
    raw = delimit(text, style)
    return None if raw is None else FormattedValue(raw)


def plan_corrections(
    *,
    records: Sequence[BibRecord],
    issues: Sequence[Issue],
    groups: Sequence[DuplicateGroup] = (),
    verifications: Sequence[VerificationResult] = (),
    rules: Sequence[Rule] = (),
    approvals: Mapping[str, str] | None = None,
    adopted: Mapping[str, Sequence[ProviderRecord]] | None = None,
    key_references: Sequence[KeyReference] = (),
    key_renames: Sequence[KeyRename] = (),
    ascii_artifacts: Mapping[str, bool] | None = None,
) -> CorrectionPlan:
    """Plan the corrections of one run (see the module docstring).

    ``adopted`` maps a record id to the provider records of its best candidate's work cluster
    (for the conflict check); ``ascii_artifacts`` says per artifact whether its bytes are
    ASCII (else the record texts decide); ``approvals`` maps a ``correction_id`` to its stored
    :class:`ApprovalState` value."""
    planner = _Planner(records, verifications, adopted or {}, ascii_artifacts or {})
    rules_by_id = {r.id: r for r in rules}
    approvals = dict(approvals or {})

    # registry differences still unclaimed, per record
    pool: dict[str, list[FieldDiff]] = {
        v.record_id: list(v.field_differences)
        for v in verifications
        if v.verdict in _DIFF_VERDICTS and v.field_differences and v.record_id in planner.records
    }

    def claim(record_id: str, names: frozenset[str]) -> list[FieldDiff]:
        diffs = pool.get(record_id, [])
        taken = [d for d in diffs if d.field in names]
        if taken:
            pool[record_id] = [d for d in diffs if d.field not in names]
        return taken

    drafts: list[_Draft] = []

    # entry-scope rule issues, grouped by (rule, record, field)
    by_rule: dict[tuple[str, str, str | None], list[Issue]] = {}
    for issue in issues:
        if issue.record_id is None or issue.record_id not in planner.records:
            continue
        if issue.correction_policy is CorrectionMode.NONE:
            continue
        by_rule.setdefault((issue.rule_id, issue.record_id, issue.field), []).append(issue)

    for (rule_id, record_id, issue_field), group in sorted(
        by_rule.items(), key=lambda kv: (kv[0][0], record_sort_key(kv[0][1]), kv[0][2] or "")
    ):
        rule = rules_by_id.get(rule_id)
        policy = rule.correction_policy if rule is not None else None
        name = policy.field if policy is not None and policy.field is not None else None
        if name is None and rule is None:
            name = issue_field  # rules unknown: the issue's field, evidence values only
        if name is None:
            continue
        record = planner.records[record_id]
        from_ref = policy.from_ref if policy is not None else None
        from_evidence = policy is None or (from_ref is not None and from_ref.startswith("evidence."))
        if any(_is_suppressed(i) for i in group):
            if from_evidence:
                claim(record_id, _aliases(name))
            continue
        draft = _Draft(record_id, rule_id, f"rule:{rule_id}", policy)
        draft.attach.extend((i.rule_id, i.record_id, i.field) for i in group)
        if from_evidence:
            for d in claim(record_id, _aliases(name)):
                built = planner.registry_diff(record, d, rule_id, draft)
                if built is not None:
                    draft.diffs.append(built)
            if not draft.diffs and name not in _COMPARED:
                built = _evidence_fallback(planner, record, name, group, rule_id, draft)
                if built is not None:
                    draft.diffs.append(built)
        else:
            expected = next((i.expected for i in group if i.expected is not None), None)
            if expected is not None:
                tgt = planner.target(record, name)
                formatted = _rule_value(tgt.name, expected, tgt.value) if tgt is not None else None
                if tgt is not None and formatted is not None:
                    built = planner.value_diff(
                        record, name, formatted, basis=DiffBasis.RULE, rule_id=rule_id, tgt=tgt
                    )
                    if built is not None:
                        draft.diffs.append(built)
        drafts.append(draft)

    # registry differences no rule claimed: one verdict correction per record
    for record_id in sorted(pool, key=record_sort_key):
        diffs = pool[record_id]
        if not diffs:
            continue
        record = planner.records[record_id]
        v = planner.verifications[record_id]
        draft = _Draft(record_id, None, f"verdict:{v.verdict.value}", None)
        for d in diffs:
            built = planner.registry_diff(record, d, None, draft)
            if built is not None:
                draft.diffs.append(built)
        names = {d.field for d in diffs}
        draft.attach.extend(
            (i.rule_id, i.record_id, i.field)
            for i in issues
            if i.record_id == record_id
            and i.field in names
            and i.correction_policy is not CorrectionMode.NONE
        )
        drafts.append(draft)

    # duplicate consolidation
    group_issue = {
        (i.rule_id, i.logical_key): i for i in issues if i.logical_key and i.logical_key.startswith("group:")
    }
    for g in sorted(groups, key=lambda x: x.group_id):
        if not g.proposed_diffs:
            continue
        logical = "group:" + ",".join(sorted(m.logical_key for m in g.members))
        rule_ids = sorted({d.rule_id for d in g.proposed_diffs if d.rule_id})
        gissue = next((group_issue[(r, logical)] for r in rule_ids if (r, logical) in group_issue), None)
        if gissue is not None and _is_suppressed(gissue):
            continue
        canonical = planner.records.get(g.canonical_record_id)
        if canonical is None:
            continue
        draft = _Draft(
            canonical.record_id, rule_ids[0] if rule_ids else None, f"consolidation:{g.group_id}", None
        )
        if gissue is not None:
            draft.attach.append((gissue.rule_id, None, logical))
        donors = [planner.records[m.record_id] for m in g.members if m.record_id in planner.records]
        for d in g.proposed_diffs:
            built = _consolidation_diff(planner, canonical, donors, d, draft)
            if built is not None:
                draft.diffs.append(built)
        drafts.append(draft)

    # key references to migrated keys
    refs: dict[tuple[str, str], list[KeyReference]] = {}
    for ref in key_references:
        if ref.record_id in planner.records:
            refs.setdefault((ref.record_id, ref.rule_id), []).append(ref)
    for (record_id, ref_rule), items in sorted(
        refs.items(), key=lambda kv: (record_sort_key(kv[0][0]), kv[0][1])
    ):
        record = planner.records[record_id]
        draft = _Draft(record_id, ref_rule, "key_migration", None)
        for ref in sorted(items, key=lambda r: r.field):
            own = record.fields.get(ref.field)
            if own is None or own.raw is None:
                continue
            style: Style = "quote" if own.delimiter == "quote" else "brace"
            raw = delimit(ref.after, style)
            if raw is None or raw == own.raw:
                continue
            draft.diffs.append(
                FieldDiff(
                    record_id=record_id,
                    logical_key=_logical_key(record),
                    key=record.key,
                    field=ref.field,
                    op=DiffOp.CHANGE,
                    before=own.raw,
                    after=raw,
                    basis=DiffBasis.CONSOLIDATION,
                    rule_id=ref_rule,
                )
            )
        drafts.append(draft)

    corrections = _finalize(planner, drafts, approvals)
    by_id = {c.correction_id: c for c in corrections}
    issues_out = _attach(issues, drafts, by_id)
    current = set(by_id)
    orphaned = tuple(
        sorted(
            cid
            for cid, state in approvals.items()
            if cid not in current and state != ApprovalState.APPLIED.value
        )
    )
    findings: dict[str, tuple[SubFinding, ...]] = {}
    if orphaned:
        findings[ORPHAN_CODE] = tuple(
            SubFinding(
                discriminator=cid,
                message_args={"detail": f"correction {cid[:12]} ({approvals[cid]})"},
            )
            for cid in orphaned
        )
    review = _review_required(planner, corrections, groups, key_renames)
    return CorrectionPlan(
        corrections=tuple(sorted(corrections, key=lambda c: c.correction_id)),
        issues=issues_out,
        orphaned_approvals=orphaned,
        stage_findings=findings,
        review_required=review,
    )


def _evidence_fallback(
    planner: _Planner, record: BibRecord, name: str, group: Sequence[Issue], rule_id: str, draft: _Draft
) -> FieldDiff | None:
    """A field the verdict policy does not compare, taken from the rule's evidence value under
    a verdict that allows registry corrections."""
    v = planner.verifications.get(record.record_id)
    if v is None or v.verdict not in (Verdict.VERIFIED_WITH_CORRECTIONS, Verdict.METADATA_MISMATCH):
        return None
    issue = next((i for i in group if i.expected is not None and i.evidence), None)
    if issue is None or issue.expected is None:
        return None
    tgt = planner.target(record, name)
    if tgt is None:
        return None
    if planner.shared_parent(record, tgt, name, draft):
        return None
    before = tgt.value.raw if tgt.value is not None else None
    formatted = format_value(
        tgt.name,
        issue.expected,
        original_raw=before,
        delimiter=tgt.value.delimiter if tgt.value is not None else None,
        latex=planner.latex(tgt.record, before),
    )
    if formatted is None:
        return None
    basis = next((d.basis for d in v.field_differences), DiffBasis.SEARCH_MATCH)
    if basis not in (DiffBasis.IDENTIFIER_LOOKUP, DiffBasis.SEARCH_MATCH):
        basis = DiffBasis.SEARCH_MATCH
    return planner.value_diff(
        record, name, formatted, basis=basis, rule_id=rule_id, evidence=tuple(issue.evidence), tgt=tgt
    )


def _consolidation_diff(
    planner: _Planner, canonical: BibRecord, donors: Sequence[BibRecord], diff: FieldDiff, draft: _Draft
) -> FieldDiff | None:
    """A consolidation diff with a raw value: the donor's own raw value when the donor is in
    the same file (macros and delimiters kept), else the proposed text braced. A value only
    donated by a member whose own identity is in doubt (:data:`_UNTRUSTED_DONORS`) is
    withheld: it may belong to another publication."""
    if diff.after is None:
        return None
    matches: list[tuple[BibRecord, FieldValue]] = []
    for donor in donors:
        if donor.record_id == canonical.record_id:
            continue
        fv = donor.fields.get(diff.field)
        if fv is None or fv.raw is None:
            continue
        text = inner_value(fv.raw)
        # Consolidation proposes the source text without delimiters, or the decoded value of a
        # macro reference or ``#`` concatenation: match on both.
        if (
            text == diff.after
            or (text is None and fv.raw.strip() == diff.after)
            or ((fv.macro_refs or fv.delimiter == "concat") and fv.value == diff.after)
        ):
            matches.append((donor, fv))
    trusted = [(d, fv) for d, fv in matches if not _untrusted(planner, d.record_id)]
    if matches and not trusted:
        draft.notes.append(f"withheld:{diff.field}")
        return None
    raw: str | None = None
    for donor, fv in trusted:
        if fv.macro_refs and donor.artifact_id != canonical.artifact_id:
            continue
        raw = (fv.raw or "").strip()
        break
    if raw is None:
        raw = delimit(diff.after)
    if raw is None:
        return None
    own = canonical.fields.get(diff.field)
    before = own.raw if own is not None else None
    if before is not None and before == raw:
        return None
    return FieldDiff(
        record_id=canonical.record_id,
        logical_key=_logical_key(canonical),
        key=canonical.key,
        field=diff.field,
        op=DiffOp.ADD if before is None else DiffOp.CHANGE,
        before=before,
        after=raw,
        basis=DiffBasis.CONSOLIDATION,
        evidence=diff.evidence,
        rule_id=diff.rule_id,
    )


def _untrusted(planner: _Planner, record_id: str) -> bool:
    v = planner.verifications.get(record_id)
    return v is not None and v.verdict in _UNTRUSTED_DONORS


def _finalize(planner: _Planner, drafts: Iterable[_Draft], approvals: Mapping[str, str]) -> list[Correction]:
    out: dict[str, Correction] = {}
    for draft in drafts:
        if not draft.diffs:
            continue
        unique: dict[str, FieldDiff] = {}
        for d in draft.diffs:
            unique.setdefault(d.identity(), d)
        diffs = tuple(sorted(unique.values(), key=lambda d: (d.field, d.op.value, d.identity())))
        mode, reason = planner.mode(draft, diffs)
        if draft.notes:
            reason = reason + "; " + "; ".join(sorted(set(draft.notes)))
        cid = Correction.compute_id(diffs)
        state = ApprovalState.PROPOSED
        stored = approvals.get(cid)
        if stored is not None and stored in {s.value for s in ApprovalState}:
            state = ApprovalState(stored)
        record = planner.records[draft.record_id]
        draft.correction_id = cid
        if cid in out:
            continue
        out[cid] = Correction(
            correction_id=cid,
            record_id=draft.record_id,
            key=record.key,
            diffs=diffs,
            mode=mode,
            state=state,
            reason=reason,
        )
    return list(out.values())


def _attach(
    issues: Sequence[Issue], drafts: Sequence[_Draft], by_id: Mapping[str, Correction]
) -> tuple[Issue, ...]:
    """The issues with their fix: the correction planned for their (rule, record, field)."""
    fixes: dict[tuple[str, str | None, str | None], Correction] = {}
    for draft in drafts:
        cid = draft.correction_id
        if cid is None or cid not in by_id:
            continue
        for slot in draft.attach:
            fixes.setdefault(slot, by_id[cid])
    out: list[Issue] = []
    for issue in issues:
        slot = (
            (issue.rule_id, None, issue.logical_key)
            if issue.record_id is None
            else (issue.rule_id, issue.record_id, issue.field)
        )
        fix = fixes.get(slot)
        if fix is not None and issue.fix is None and issue.correction_policy is not CorrectionMode.NONE:
            out.append(issue.model_copy(update={"fix": fix}))
        else:
            out.append(issue)
    return tuple(out)


def _review_required(
    planner: _Planner,
    corrections: Sequence[Correction],
    groups: Sequence[DuplicateGroup],
    key_renames: Sequence[KeyRename],
) -> tuple[ReviewRequired, ...]:
    reasons: dict[str, set[str]] = {}

    def add(record_id: str, reason: str) -> None:
        if record_id in planner.records:
            reasons.setdefault(record_id, set()).add(reason)

    for record_id, v in planner.verifications.items():
        if v.verdict not in _SETTLED_VERDICTS:
            add(record_id, f"verdict:{v.verdict.value}")
        if v.retraction.status in _REVIEW_RETRACTION:
            add(record_id, f"retraction:{v.retraction.status.value}")
    for c in corrections:
        if c.mode is CorrectionMode.SUGGEST and c.state is ApprovalState.PROPOSED:
            add(c.record_id, "correction:pending")
            for d in c.diffs:
                if d.effective_target != c.record_id:
                    add(d.effective_target, "correction:pending")
    for g in groups:
        for m in g.members:
            if m.record_id != g.canonical_record_id:
                add(m.record_id, f"duplicate:{g.cls.value}")
    for k in key_renames:
        add(k.record_id, "key:rename")
    for record_id, extra in planner.shared_parent_review.items():
        for reason in extra:
            add(record_id, reason)
    for record_id, record in planner.records.items():
        conf = record.uncertainty.confidence
        if conf not in (Confidence.EXACT, Confidence.HIGH):
            add(record_id, f"extraction:{conf.value}")
    return tuple(
        ReviewRequired(
            record_id=rid,
            key=planner.records[rid].key,
            reasons=tuple(sorted(reasons[rid])),
        )
        for rid in sorted(reasons, key=record_sort_key)
    )


def select_applicable(
    corrections: Iterable[Correction], *, approve_autofix: bool = False
) -> tuple[Correction, ...]:
    """The corrections to write into a corrected ``.bib``: the approved ones and, with the
    user's per-run consent ``approve_autofix``, the ``autofix`` ones not rejected. Sorted by
    ``correction_id``."""
    out = [
        c
        for c in corrections
        if c.state is ApprovalState.APPROVED
        or (approve_autofix and c.mode is CorrectionMode.AUTOFIX and c.state is ApprovalState.PROPOSED)
    ]
    return tuple(sorted(out, key=lambda c: c.correction_id))
