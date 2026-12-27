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
    inherited); no brace protection was dropped; a ``pages`` value is a page range
    (``pages_form``: an article number or a single page always needs approval). Otherwise the
    correction is ``suggest`` with ``reason = "downgraded:<gate>"``. The conflict check
    compares canonical values (a page range as ``first--last`` whatever its dash).

Fills and safe corrections (section 14.7, ``corrections.fill@1``)
    A correction that adds one field the entry lacks (``pages``, ``volume``, ``number``, the
    venue, ``doi``, ``publisher``) from a registry of record is a ``fill``
    (:class:`~citeproof.model.enums.CorrectionKind`). :func:`fill_gate` decides whether it is
    safe: a verified entry, the field and every alias absent, no inheritance, a field the entry
    type prints, a registry-of-record source of the same version, no retrieved record of the
    work that disagrees, an identifier lookup (or two independent lineages), a well-formed
    value and no competing value. A fill that fails keeps its mode and gets the note
    ``fill:<gate>``. A venue fill that passes leaves the verdict correction it would join and
    becomes its own correction. ``safe`` = an ``autofix`` correction (or a fill that passes)
    of an entry that needs no review for another reason: the set "Accept all safe fixes"
    approves.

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

import re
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
from citeproof.core.matching.constraints import version_class
from citeproof.core.normalize.dates import MONTH_MACROS
from citeproof.core.normalize.latex import latex_to_text
from citeproof.core.normalize.names import family_key, parse_name_list
from citeproof.core.normalize.pages import parse_pages, roman_value
from citeproof.core.normalize.titles import TitleSource, normalize_title, strip_markup
from citeproof.core.normalize.venues import PLATFORM_VENUE_FLAG, SERIES_CONTAINER_FLAG
from citeproof.model.correction import IDENTITY_FIELDS, REGISTRIES_OF_RECORD, Correction, FieldDiff
from citeproof.model.duplicates import DuplicateGroup, KeyRename
from citeproof.model.enums import (
    ApprovalState,
    Confidence,
    CorrectionKind,
    CorrectionMode,
    DiffBasis,
    DiffOp,
    RecordSourceFormat,
    RetractionStatus,
    RetrievalMode,
    Verdict,
    WorkKind,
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
    "CORRECTION_REASONS",
    "FILL_FIELDS",
    "FILL_GATES",
    "FILL_RULE",
    "ORPHAN_CODE",
    "PLAN_RULE",
    "CorrectionPlan",
    "FillContext",
    "KeyReference",
    "autofix_gate",
    "correction_review_reasons",
    "fill_gate",
    "is_fill",
    "plan_corrections",
    "record_gate",
    "select_applicable",
]

PLAN_RULE: Final = "corrections.plan@1"
#: Versioned id of the fill gates (VERIFICATION_PROTOCOL.md section 14.7).
FILL_RULE: Final = "corrections.fill@1"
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
    """``after`` (decoded text) in the form :data:`CONFLICT_FIELDS` gives for ``name``. A page
    value is compared in its canonical BibTeX form: the decoded ``725--737`` reads ``725\u2013737``
    (en dash), which is the same range."""
    if name == "pages":
        canonical = parse_pages(after).bibtex()
        return _fold(canonical if canonical is not None else after)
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
        retrievals: Mapping[str, Mapping[str, RetrievalMode]] | None = None,
        in_review: frozenset[str] = frozenset(),
    ) -> None:
        self.records = {r.record_id: r for r in records}
        self.verifications = {v.record_id: v for v in verifications}
        self.adopted = adopted
        #: Per record id, how each provider record of its cluster was retrieved (by evidence id).
        self.retrievals: Mapping[str, Mapping[str, RetrievalMode]] = retrievals or {}
        #: Records listed for review for a reason of their own (duplicate member, key rename).
        self.in_review = in_review
        #: Identities of registry diffs whose written value dropped brace protection.
        self.dropped: set[str] = set()
        #: Artifacts whose entries name the journal ``journaltitle`` (the biblatex name) and never
        #: ``journal``: a venue fill follows the file's own convention. ``journal`` is the default,
        #: since biblatex reads it as an alias of ``journaltitle``.
        journal_names: dict[str, set[str]] = {}
        for r in records:
            journal_names.setdefault(r.artifact_id, set()).update(
                f for f in ("journal", "journaltitle") if f in r.fields
            )
        self.journaltitle_artifacts = frozenset(
            a for a, names in journal_names.items() if names == {"journaltitle"}
        )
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
        if before is not None and formatted.raw == before:
            return None
        built = _rebuild(diff, record, tgt.record, tgt.name, before, formatted.raw, rule_id)
        if formatted.dropped:
            draft.notes.append("protection_dropped:" + ",".join(formatted.dropped))
            draft.gates.append("protection")
            if built is not None:
                self.dropped.add(built.identity())
        return built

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
                entry_type=record.entry_type,
            )
            if gate is not None:
                gates.append(gate)
        if gates:
            return CorrectionMode.SUGGEST, f"downgraded:{gates[0]}"
        return CorrectionMode.AUTOFIX, draft.reason

    # -- fills

    def fill_context(self, record_id: str, diff: FieldDiff, competing: frozenset[str]) -> FillContext:
        return FillContext(
            record=self.records[record_id],
            verification=self.verifications.get(record_id),
            cluster=self.adopted.get(record_id, ()),
            retrievals=self.retrievals.get(record_id, {}),
            in_review=record_id in self.in_review,
            protection_dropped=diff.identity() in self.dropped,
            competing=competing,
        )

    def fill_name(self, record: BibRecord, diff: FieldDiff) -> FieldDiff:
        """A venue fill of an ``@article`` is written as ``journaltitle`` in a file whose entries
        name the journal only that way."""
        if (
            diff.field == "journal"
            and record.entry_type == "article"
            and record.artifact_id in self.journaltitle_artifacts
        ):
            return diff.model_copy(update={"field": "journaltitle"})
        return diff


def autofix_gate(
    diff: FieldDiff,
    policy: CorrectionPolicy,
    *,
    verdict: Verdict | None,
    source_format: RecordSourceFormat,
    adopted: Sequence[ProviderRecord] | None,
    entry_type: str | None = None,
) -> str | None:
    """The first runtime gate (RULE_SPECIFICATION.md section 6, VERIFICATION_PROTOCOL.md
    section 14.3) that ``diff`` fails under ``policy``, or ``None`` if it may be autofixed.

    ``entry_type`` (the entry's ``@type``) enables the ``record_kind`` gate: a value taken from
    a record of another known kind of publication (a journal article for an ``@inproceedings``)
    is never written without approval. (A fill, to be safe, needs the kind to match:
    :func:`fill_gate` G6.)"""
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
    text = _registry_text(diff)
    src = _source_record(diff, adopted or ())
    gate = value_form(diff.field, _before_text(diff), text, src)
    if gate is not None:
        return gate
    if (
        src is not None
        and entry_type is not None
        and src.work_kind not in _NEUTRAL_KINDS
        and not _kind_matches(entry_type, src, diff.field)
    ):
        return "record_kind"
    return _conflict(diff.field, text, adopted)


def _registry_text(diff: FieldDiff) -> str:
    """The proposed value as text, for comparison with the adopted set."""
    raw = diff.after or ""
    inner = inner_value(raw)
    return latex_to_text(inner if inner is not None else raw)


def _before_text(diff: FieldDiff) -> str | None:
    """The entry's value the diff replaces, as text (``None`` for an addition)."""
    if diff.op is not DiffOp.CHANGE or diff.before is None:
        return None
    inner = inner_value(diff.before)
    return latex_to_text(inner if inner is not None else diff.before)


def _page_range(text: str) -> bool:
    """``text`` is one strictly ascending page range ``first--last`` written in full
    (``725--737``, ``S12--S19``): not an article number, a single page (``1--1``), an
    abbreviated range (``1425--37``), an open range or a list of ranges."""
    pages = parse_pages(text)
    if pages.kind != "range" or len(pages.segments) != 1 or pages.ascending is not True:
        return False
    seg = pages.segments[0]
    return seg.last is not None and seg.last != seg.first and not seg.expanded and not seg.open_ended


def _page_digits(page: str | None) -> str:
    return "".join(ch for ch in page or "" if ch.isdigit())


def _page_prefix_only(before: str, after: str) -> bool:
    """A page of ``after`` differs from the entry's only by a letter prefix or suffix
    (``S57-67`` -> ``57--67``): a supplement or electronic page whose letter one registry
    drops, so the change may remove a correct part of the locator."""
    old, new = parse_pages(before).segments, parse_pages(after).segments
    if not old or not new:
        return False
    for a, b in ((old[0].first, new[0].first), (old[0].last, new[0].last)):
        if a and b and a != b and _page_digits(a) != "" and _page_digits(a) == _page_digits(b):
            return True
    return False


#: A volume or issue designation a correction may write without approval: a number without a
#: leading zero (optionally with one letter, ``12A``), a supplement number ``S2``, a roman
#: numeral or a range of numbers (a double issue, ``1-2``). Anything else (``Volume 13``,
#: ``2_suppl``, ``PP``, ``0``, ``05``) is a registry's own notation and needs a person.
_DESIGNATION_RE: Final = re.compile(
    r"[1-9][0-9]{0,5}[A-Za-z]?|S[1-9][0-9]{0,3}|([1-9][0-9]{0,5})-([1-9][0-9]{0,5})"
)
_ROMAN_DESIGNATION_RE: Final = re.compile(r"[ivxlcdm]+|[IVXLCDM]+")
#: Words a registry may write before a designation; they carry no value of their own.
_DESIGNATION_WORDS: Final = frozenset({"volume", "vol", "issue", "iss", "no", "nr", "num", "number", "n"})
_SUPPLEMENT_WORDS: Final = frozenset({"suppl", "supp", "supplement", "sup", "s"})
#: Crossref's volume for an article published ahead of its issue (IEEE "Early Access"); the
#: record's issue (``99``) and pages (``1-1``) are placeholders too.
_EARLY_ACCESS_VOLUMES: Final = frozenset({"pp"})


def _designation(text: str) -> bool:
    value = text.strip()
    match = _DESIGNATION_RE.fullmatch(value)
    if match is not None:
        return match.group(1) is None or int(match.group(1)) < int(match.group(2))
    return _ROMAN_DESIGNATION_RE.fullmatch(value) is not None and roman_value(value.lower()) is not None


def _designation_key(text: str) -> tuple[str, ...]:
    """The content of a volume or issue value without its notation: ``Volume 13`` and ``13``,
    ``suppl 2`` and ``2_suppl``, ``05`` and ``5`` have the same key."""
    out: list[str] = []
    for word in re.findall(r"[a-z]+|[0-9]+", text.casefold()):
        if word in _DESIGNATION_WORDS:
            continue
        if word in _SUPPLEMENT_WORDS:
            out.append("suppl")
        else:
            out.append(word.lstrip("0") or "0" if word.isdigit() else word)
    return tuple(sorted(out))


def value_form(name: str, before: str | None, after: str, src: ProviderRecord | None) -> str | None:
    """The form gate of a ``pages``, ``volume`` or ``number``/``issue`` value (shared by the
    autofix gates and G9 of :func:`fill_gate`), or ``None`` when the value may be written
    without approval. ``before`` is the entry's value a change replaces (decoded text), ``after``
    the proposed one, ``src`` the registry record it comes from (when known).

    * ``pages_form``: the new value is not a full, strictly ascending page range; or the entry's
      value is an article number or a single page (a journal that numbers its articles: a
      range read from the article's PDF is not its locator); or the range starts at page 1 and
      the entry's value did not (Crossref gives some article-numbered journals the PDF's own
      page span, ``1-13``); or the change only drops or adds a page's letter prefix or suffix
      (``S57-67`` -> ``57--67``);
    * ``value_form``: a volume or issue that is not a plain designation (:func:`_designation`),
      or a change that only rewrites the notation of the entry's value;
    * ``early_access``: the record is an article published ahead of its issue (volume ``PP``),
      whose volume, issue and pages are placeholders."""
    if name not in ("pages", "volume", "number", "issue"):
        return None
    if src is not None and (src.volume or "").strip().casefold() in _EARLY_ACCESS_VOLUMES:
        return "early_access"
    if name == "pages":
        if not _page_range(after):
            return "pages_form"
        if before is not None and parse_pages(before).kind != "range":
            return "pages_form"
        first = parse_pages(after).first
        if first == "1" and (before is None or parse_pages(before).first != "1"):
            return "pages_form"
        if before is not None and _page_prefix_only(before, after):
            return "pages_form"
        return None
    if not _designation(after):
        return "value_form"
    if before is not None and _designation_key(before) == _designation_key(after):
        return "value_form"
    return None


#: The kinds of record whose container, volume, issue, pages and DOI an entry type may take: a
#: journal article's for an ``@article``, a proceedings paper's or a chapter's for the parts of
#: a book. A conference paper and its journal version are different publications.
_KINDS_FOR_TYPE: Final[Mapping[str, frozenset[WorkKind]]] = {
    "article": frozenset({WorkKind.JOURNAL_ARTICLE}),
    "inproceedings": frozenset({WorkKind.PROCEEDINGS_ARTICLE, WorkKind.BOOK_CHAPTER}),
    "conference": frozenset({WorkKind.PROCEEDINGS_ARTICLE, WorkKind.BOOK_CHAPTER}),
    "incollection": frozenset({WorkKind.PROCEEDINGS_ARTICLE, WorkKind.BOOK_CHAPTER}),
    "inbook": frozenset({WorkKind.PROCEEDINGS_ARTICLE, WorkKind.BOOK_CHAPTER}),
}
#: Record kinds the ``record_kind`` autofix gate leaves to other gates: an unknown kind says
#: nothing about the publication, and a preprint is the version gates' concern (an ``@article``
#: may cite an arXiv preprint).
_NEUTRAL_KINDS: Final = frozenset({WorkKind.UNKNOWN, WorkKind.OTHER, WorkKind.PREPRINT})
#: Fields that belong to the publication (not to the work): the ``record_kind`` gate applies.
_PUBLICATION_FIELDS: Final = frozenset(
    {"journal", "journaltitle", "booktitle", "volume", "number", "issue", "pages", "doi"}
)


def _kind_matches(entry_type: str, src: ProviderRecord, name: str) -> bool:
    """Whether ``src`` is the kind of publication the entry type cites, for field ``name``
    (always true for the other fields and for entry types without a fixed kind)."""
    kinds = _KINDS_FOR_TYPE.get(entry_type)
    return kinds is None or name not in _PUBLICATION_FIELDS or src.work_kind in kinds


# -- fills (section 14.7, corrections.fill@1) ------------------------------------------------

#: Field alias groups a fill may add: the field is "absent" only when no member of its group
#: is in the entry (``number``/``issue``; the venue fields).
_VENUE: Final = frozenset({"journal", "journaltitle", "booktitle"})
_FILL_GROUPS: Final[Mapping[str, frozenset[str]]] = {
    "journal": _VENUE,
    "journaltitle": _VENUE,
    "booktitle": _VENUE,
    "volume": frozenset({"volume"}),
    "number": frozenset({"number", "issue"}),
    "issue": frozenset({"number", "issue"}),
    # an article number written as ``eid``/``articleno`` (with ``numpages``) is the locator
    "pages": frozenset({"pages", "eid", "articleno", "numpages"}),
    "doi": frozenset({"doi"}),
    "publisher": frozenset({"publisher"}),
}
#: Fields a correction may add as a fill (whether it is safe is :func:`fill_gate`'s decision).
FILL_FIELDS: Final = frozenset(_FILL_GROUPS)
#: Fields of the container: never filled on an entry that inherits from a parent entry.
_CONTAINER_LEVEL: Final = frozenset({"journal", "journaltitle", "booktitle", "volume", "number", "issue"})
_PUBLISHED_TYPES: Final = frozenset(
    {"article", "inproceedings", "conference", "incollection", "inbook", "book"}
)
#: G4: per entry type, the fields a fill may add (every other type: ``doi`` only).
_FILL_TYPES: Final[Mapping[str, frozenset[str]]] = {
    "article": frozenset({"journal", "journaltitle", "volume", "number", "pages", "doi"}),
    "inproceedings": frozenset({"booktitle", "pages", "doi"}),
    "conference": frozenset({"booktitle", "pages", "doi"}),
    "incollection": frozenset({"booktitle", "pages", "doi"}),
    "inbook": frozenset({"booktitle", "pages", "doi"}),
}
_DOI_REGISTRIES: Final = frozenset({"crossref", "datacite"})
#: Record kinds whose DOI names one version among several (a dataset or software release) or
#: whose kind is not known: never a DOI fill.
_VERSIONED_KINDS: Final = frozenset({WorkKind.DATASET, WorkKind.SOFTWARE, WorkKind.OTHER, WorkKind.UNKNOWN})
_WHOLE_BOOK: Final = frozenset({WorkKind.BOOK, WorkKind.EDITED_BOOK})
_ARXIV_DOI_PREFIX: Final = "10.48550/"
#: Book series a registry may give as the only container of a chapter or proceedings paper:
#: the series names many volumes, so it is never the booktitle a fill writes.
_SERIES_NAME_RE: Final = re.compile(
    r"(?:lecture notes (?:in|of)\b|communications in computer and information science\b"
    r"|advances in intelligent systems and computing\b|studies in computational intelligence\b"
    r"|ifip advances in information and communication technology\b"
    r"|smart innovation, systems and technologies\b|springer proceedings in\b)",
    re.IGNORECASE,
)

#: Gate names of :func:`record_gate` and :func:`fill_gate`, in the order they are applied (the
#: first failing one is the ``fill:<gate>`` note).
FILL_GATES: Final[tuple[str, ...]] = (
    "verdict",  # G1
    "retraction",
    "source_format",
    "extraction",
    "review",
    "absent",  # G2
    "inherited",  # G3
    "entry_type",  # G4
    "source",  # G5
    "version",  # G6
    "agreement",  # G7
    "basis",  # G8
    "form",  # G9
    "writable",  # G10
    "unique",  # G11
)


@dataclass(frozen=True, slots=True)
class FillContext:
    """What :func:`fill_gate` needs besides the diff.

    ``cluster``: every retrieved provider record of the best match's work cluster (any provider,
    aggregators included); ``retrievals``: how each of them was retrieved, by evidence id;
    ``in_review``: the entry is listed for review for a reason of its own (a non-canonical
    duplicate member, a key rename); ``protection_dropped``: writing the value dropped brace
    protection; ``competing``: the values (decoded text) other corrections of the entry propose
    for the same field."""

    record: BibRecord
    verification: VerificationResult | None
    cluster: Sequence[ProviderRecord] = ()
    retrievals: Mapping[str, RetrievalMode] = field(default_factory=dict)
    in_review: bool = False
    protection_dropped: bool = False
    competing: frozenset[str] = frozenset()


#: The gates of G1, about the entry rather than the value.
_RECORD_GATES: Final = frozenset(FILL_GATES[:5])


def record_gate(
    record: BibRecord, verification: VerificationResult | None, *, in_review: bool = False
) -> str | None:
    """G1: the first reason the entry itself rules out a safe correction, or ``None``: a verdict
    other than VERIFIED/VERIFIED_WITH_CORRECTIONS, a retraction status to review, a record
    that is not a ``.bib`` entry, an extraction below high confidence, or another reason to
    review the entry (``in_review``)."""
    if verification is None or verification.verdict not in _SETTLED_VERDICTS:
        return "verdict"
    if verification.retraction.status in _REVIEW_RETRACTION:
        return "retraction"
    if record.source_format not in _BIB_FORMATS:
        return "source_format"
    if record.uncertainty.confidence not in (Confidence.EXACT, Confidence.HIGH):
        return "extraction"
    if in_review:
        return "review"
    return None


def _entry_version(record: BibRecord, verification: VerificationResult) -> str:
    vc = version_class(verification.work_kind)
    if vc == "any" and record.entry_type in _PUBLISHED_TYPES:
        return "published"
    return vc


def _source_record(diff: FieldDiff, cluster: Sequence[ProviderRecord]) -> ProviderRecord | None:
    if not diff.evidence:
        return None
    wanted = diff.evidence[0].evidence_id
    return next((r for r in cluster if r.evidence.evidence_id == wanted), None)


def fill_gate(diff: FieldDiff, ctx: FillContext) -> str | None:
    """The first gate of ``corrections.fill@1`` (:data:`FILL_GATES`, VERIFICATION_PROTOCOL.md
    section 14.7) that the fill ``diff`` fails, or ``None`` when it is a safe fill.

    Pure; the gates only ever remove fills: a value no gate can vouch for stays a reviewable
    correction."""
    record, v = ctx.record, ctx.verification
    gate = record_gate(record, v, in_review=ctx.in_review)
    if gate is not None or v is None:
        return gate or "verdict"
    name = diff.field
    group = _FILL_GROUPS.get(name)
    # G2: an addition of a field the entry does not have under any name (an empty value counts)
    if (
        group is None
        or diff.op is not DiffOp.ADD
        or diff.effective_target != record.record_id
        or any(n in record.fields for n in group)
    ):
        return "absent"
    # G3: nothing inherited from a crossref/xdata parent; no container field on a child
    if any(n in record.inherited for n in group) or (record.parents and name in _CONTAINER_LEVEL):
        return "inherited"
    # G4: a field the entry type prints
    if name not in _FILL_TYPES.get(record.entry_type, frozenset({"doi"})):
        return "entry_type"
    # G5: a registry of record, never an aggregator; no DBLP venue; never a publisher
    src = _source_record(diff, ctx.cluster)
    if (
        src is None
        or src.provider not in REGISTRIES_OF_RECORD
        or diff.evidence[0].provider != src.provider
        or name == "publisher"
        or (name in _VENUE and src.provider == "dblp")
    ):
        return "source"
    # G6: the source is the entry's version, and the cluster holds no other version
    src_vc = version_class(src.work_kind)
    if src_vc != _entry_version(record, v):
        return "version"
    if any(version_class(r.work_kind) not in (src_vc, "any") for r in ctx.cluster):
        return "version"
    # G7: no retrieved record of the work disagrees (a DOI is compared as written: it is verbatim)
    text = _registry_text(diff) if name != "doi" else (inner_value(diff.after or "") or diff.after or "")
    if _conflict(name, text, ctx.cluster) is not None:
        return "agreement"
    # G8: an identifier lookup (a DOI only so); else two independent lineages
    looked_up = (
        diff.basis is DiffBasis.IDENTIFIER_LOOKUP
        and ctx.retrievals.get(src.evidence.evidence_id) is RetrievalMode.IDENTIFIER_LOOKUP
    )
    if name == "doi":
        if not looked_up:
            return "basis"
    elif not looked_up and len(diff.agreeing_lineages) < 2:
        return "basis"
    # G9: the form of the value
    if _fill_form(name, text, src, record, v) is not None:
        return "form"
    # G10: the value is written as the registry has it
    if ctx.protection_dropped:
        return "writable"
    # G11: no other correction of the entry proposes another value for the field
    key = _proposed_key(name, text)
    if any(_proposed_key(name, other) != key for other in ctx.competing):
        return "unique"
    return None


def _fill_form(
    name: str, text: str, src: ProviderRecord, record: BibRecord, v: VerificationResult
) -> str | None:
    """G9 of :func:`fill_gate`: ``None`` when the value has the form a fill may write. The
    record is first the kind of publication the entry type cites: a conference paper's
    booktitle or pages are never taken from its journal version, nor a journal's name from a
    proceedings paper. (A preprint cited as an ``@article`` is G6's concern: it takes its
    values from the preprint's record.)"""
    if _entry_version(record, v) == "published" and not _kind_matches(record.entry_type, src, name):
        return "form"
    if name == "pages":
        return None if src.pages and value_form(name, None, text, src) is None else "form"
    if name in _VENUE:
        if SERIES_CONTAINER_FLAG in src.flags or PLATFORM_VENUE_FLAG in src.flags:
            return "form"
        if name == "booktitle" and _SERIES_NAME_RE.match(" ".join(text.split())):
            return "form"
        return "form" if src.work_kind in _WHOLE_BOOK else None
    if name in ("volume", "number", "issue"):
        if value_form(name, None, text, src) is not None:
            return "form"
        return None if src.work_kind is WorkKind.JOURNAL_ARTICLE else "form"
    if name == "doi":
        doi = (src.identifiers.doi or "").casefold()
        if src.provider not in _DOI_REGISTRIES or not doi or doi != text.strip().casefold():
            return "form"
        if src.work_kind in _VERSIONED_KINDS:
            return "form"
        published = _entry_version(record, v) == "published"
        if published and (doi.startswith(_ARXIV_DOI_PREFIX) or src.work_kind is WorkKind.PREPRINT):
            return "form"
        return None
    return "form"


def is_fill(diffs: Sequence[FieldDiff]) -> bool:
    """Whether a correction with ``diffs`` is a fill: one addition of a :data:`FILL_FIELDS`
    field with a value from the evidence of a registry of record."""
    if len(diffs) != 1:
        return False
    (d,) = diffs
    return (
        d.op is DiffOp.ADD
        and d.field in FILL_FIELDS
        and d.basis in (DiffBasis.IDENTIFIER_LOOKUP, DiffBasis.SEARCH_MATCH)
        and bool(d.evidence)
        and d.evidence[0].provider in REGISTRIES_OF_RECORD
    )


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
    retrievals: Mapping[str, Mapping[str, RetrievalMode]] | None = None,
) -> CorrectionPlan:
    """Plan the corrections of one run (see the module docstring).

    ``adopted`` maps a record id to the provider records of its best candidate's work cluster
    (for the conflict check and the fill gates); ``retrievals`` maps a record id to how each of
    those records was retrieved (by evidence id; a record retrieved both ways counts as an
    identifier lookup); ``ascii_artifacts`` says per artifact whether its bytes are ASCII
    (else the record texts decide); ``approvals`` maps a ``correction_id`` to its stored
    :class:`ApprovalState` value."""
    in_review = frozenset(
        {m.record_id for g in groups for m in g.members if m.record_id != g.canonical_record_id}
        | {k.record_id for k in key_renames}
    )
    planner = _Planner(records, verifications, adopted or {}, ascii_artifacts or {}, retrievals, in_review)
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

    drafts = _split_fills(planner, drafts)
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


def _competing(drafts: Iterable[_Draft]) -> dict[tuple[str, frozenset[str]], set[str]]:
    """Per (record, field alias group), the decoded values every draft proposes."""
    out: dict[tuple[str, frozenset[str]], set[str]] = {}
    for draft in drafts:
        for d in draft.diffs:
            group = _FILL_GROUPS.get(d.field)
            if group is None or d.after is None:
                continue
            text = _registry_text(d) if d.field != "doi" else (inner_value(d.after) or d.after)
            out.setdefault((d.record_id, group), set()).add(text)
    return out


def _others(competing: Mapping[tuple[str, frozenset[str]], set[str]], diff: FieldDiff) -> frozenset[str]:
    group = _FILL_GROUPS.get(diff.field)
    if group is None:
        return frozenset()
    return frozenset(competing.get((diff.record_id, group), set()))


def _split_fills(planner: _Planner, drafts: Sequence[_Draft]) -> list[_Draft]:
    """A venue fill that passes :func:`fill_gate` leaves the verdict correction it would join
    and becomes its own correction (one diff, its own ``correction_id``); the issues of its
    field go with it. Every other fill is already alone in its rule's correction."""
    competing = _competing(drafts)
    out: list[_Draft] = []
    for draft in drafts:
        if draft.rule_id is not None or not draft.reason.startswith("verdict:"):
            out.append(draft)
            continue
        record = planner.records[draft.record_id]
        keep: list[FieldDiff] = []
        split: list[_Draft] = []
        for d in draft.diffs:
            if d.field in _VENUE and is_fill((d,)):
                named = planner.fill_name(record, d)
                if fill_gate(named, planner.fill_context(draft.record_id, d, _others(competing, d))) is None:
                    part = _Draft(draft.record_id, None, draft.reason, None, diffs=[named])
                    part.attach = [slot for slot in draft.attach if slot[2] in _VENUE]
                    split.append(part)
                    continue
            keep.append(d)
        if split:
            draft.diffs = keep
            draft.attach = [slot for slot in draft.attach if slot[2] not in _VENUE]
        out.append(draft)
        out.extend(split)
    return out


def _finalize(planner: _Planner, drafts: Iterable[_Draft], approvals: Mapping[str, str]) -> list[Correction]:
    drafts = list(drafts)
    competing = _competing(drafts)
    out: dict[str, Correction] = {}
    for draft in drafts:
        if not draft.diffs:
            continue
        unique: dict[str, FieldDiff] = {}
        for d in draft.diffs:
            unique.setdefault(d.identity(), d)
        diffs = tuple(sorted(unique.values(), key=lambda d: (d.field, d.op.value, d.identity())))
        mode, reason = planner.mode(draft, diffs)
        kind, safe, fill_note = _safety(planner, draft.record_id, diffs, mode, competing)
        notes = set(draft.notes)
        if fill_note is not None:
            notes.add(fill_note)
        if notes:
            reason = reason + "; " + "; ".join(sorted(notes))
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
            kind=kind,
            safe=safe,
        )
    return list(out.values())


def _safety(
    planner: _Planner,
    record_id: str,
    diffs: tuple[FieldDiff, ...],
    mode: CorrectionMode,
    competing: Mapping[tuple[str, frozenset[str]], set[str]],
) -> tuple[CorrectionKind, bool, str | None]:
    """``(kind, safe, note)`` of a correction. An addition of one field from a registry of
    record is a fill when its entry passes the record gates (G1: a verified ``.bib`` entry read
    with confidence and needing no other review), so a reference that is not verified never
    shows an "added from" value; it is safe when every fill gate passes, and otherwise gets the
    note ``fill:<gate>`` (except ``source_format``: a reference list or PDF reference has no
    entry to fill). An ``autofix`` correction is safe when its entry passes the record gates,
    it changes values only (an addition is safe only as a fill: never from an aggregator alone)
    and every value is a registry's; otherwise it gets the note ``safe:<gate>``."""
    if is_fill(diffs):
        gate = fill_gate(diffs[0], planner.fill_context(record_id, diffs[0], _others(competing, diffs[0])))
        kind = CorrectionKind.FIX if gate in _RECORD_GATES else CorrectionKind.FILL
        note = None if gate in (None, "source_format") else f"fill:{gate}"
        return kind, gate is None, note
    kind = CorrectionKind.FIX
    if mode is not CorrectionMode.AUTOFIX:
        return kind, False, None
    record = planner.records[record_id]
    gate = record_gate(record, planner.verifications.get(record_id), in_review=record_id in planner.in_review)
    if gate is None and any(d.op is DiffOp.ADD for d in diffs):
        gate = "source"
    if gate is None and not _registry_values(diffs):
        gate = "value_source"
    if gate is None:
        return kind, True, None
    return kind, False, None if gate == "source_format" else f"safe:{gate}"


def _registry_values(diffs: Sequence[FieldDiff]) -> bool:
    """Every diff takes a registry value (no removal, consolidation, user value or rule)."""
    return all(
        d.op is not DiffOp.REMOVE
        and d.basis in (DiffBasis.IDENTIFIER_LOOKUP, DiffBasis.SEARCH_MATCH)
        and (d.field not in IDENTITY_FIELDS or d.basis is DiffBasis.IDENTIFIER_LOOKUP)
        for d in diffs
    )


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
    for record_id, reason in correction_review_reasons(corrections):
        add(record_id, reason)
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


#: Review reasons that follow from the corrections alone (:func:`correction_review_reasons`).
CORRECTION_REASONS: Final = frozenset({"correction:pending", "fill:pending", "fill:added"})


def correction_review_reasons(corrections: Iterable[Correction]) -> tuple[tuple[str, str], ...]:
    """``(record id, reason)`` pairs the corrections give: ``correction:pending`` for a
    suggested correction waiting for a decision (on its record and on every record it edits),
    ``fill:pending`` instead for a fill, and ``fill:added`` for an approved fill (an added value
    a person should check)."""
    out: set[tuple[str, str]] = set()
    for c in corrections:
        fill = c.kind is CorrectionKind.FILL
        if c.mode is CorrectionMode.SUGGEST and c.state is ApprovalState.PROPOSED:
            reason = "fill:pending" if fill else "correction:pending"
            out.add((c.record_id, reason))
            out.update((d.effective_target, reason) for d in c.diffs if d.effective_target != c.record_id)
        elif fill and c.state is ApprovalState.APPROVED:
            out.add((c.record_id, "fill:added"))
    return tuple(sorted(out))


def select_applicable(
    corrections: Iterable[Correction], *, approve_autofix: bool = False, accept_safe: bool = False
) -> tuple[Correction, ...]:
    """The corrections to write into a corrected ``.bib``: the approved ones; with the user's
    per-run consent ``approve_autofix``, the ``autofix`` ones not rejected; with
    ``accept_safe``, the safe ones not rejected. Sorted by ``correction_id``."""
    out = [
        c
        for c in corrections
        if c.state is ApprovalState.APPROVED
        or (
            c.state is ApprovalState.PROPOSED
            and ((approve_autofix and c.mode is CorrectionMode.AUTOFIX) or (accept_safe and c.safe))
        )
    ]
    return tuple(sorted(out, key=lambda c: c.correction_id))
