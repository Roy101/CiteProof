"""Merging duplicate entries into a copy of the bibliography (``citeproof dedupe --merge``).

A merge never deletes anything. For every selected duplicate group:

* the canonical entry receives the group's consolidation (empty fields filled from the other
  members, custom fields carried over, the longest author list, and with biber the ``ids``
  alias), planned by :func:`citeproof.core.corrections.planner.plan_corrections` exactly as
  the ``fix`` command plans it, so values keep the donor's own raw text and delimiters;
* ``.bib`` key-reference fields (``crossref``, ``xdata``, ...) that name a merged key are
  rewritten to the canonical key;
* every other member is turned into an ``@comment`` block by changing its entry type (the rest
  of its text is unchanged), so BibTeX and biber ignore it and it can be restored by hand. A
  member whose text contains ``@`` is left as it is (an ``@`` would end the comment for
  BibTeX) and reported.

The user's ``--merge`` request is the approval of these corrections; they are applied through
the byte-preserving span writer (:func:`citeproof.pipeline.stages.corrections.apply_corrections`)
to the input bytes, and the caller writes the result to a new file.

A merge is refused (:class:`~citeproof.errors.UsageError` naming the keys) when the run has no
citation data (no ``.tex``, ``.aux``, ``.bcf`` or PDF input) and a key that would disappear is
not kept resolvable by an ``ids`` alias: its citations could not be migrated.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final

from citeproof.core.corrections.planner import plan_corrections
from citeproof.errors import UsageError
from citeproof.model.correction import Correction, FieldDiff
from citeproof.model.duplicates import DuplicateGroup, KeyMigrationMap, normalize_key
from citeproof.model.enums import (
    ApprovalState,
    CorrectionMode,
    DiffBasis,
    DiffOp,
    DuplicateClass,
    InputFormat,
)
from citeproof.model.manifest import Report
from citeproof.model.record import BibRecord
from citeproof.pipeline.stages.corrections import apply_corrections, key_references
from citeproof.report.bib_exports import bibliography_inputs

__all__ = ["CITATION_FORMATS", "MergePlan", "MergedBib", "apply_merge", "merged_name", "plan_merge"]

#: Inputs that tell which keys are cited.
CITATION_FORMATS: Final = frozenset({InputFormat.LATEX, InputFormat.AUX, InputFormat.BCF, InputFormat.PDF})
#: Rule of the merge of each duplicate class (RULE_SPECIFICATION.md section 15).
_MERGE_RULE: Final[Mapping[DuplicateClass, str]] = {
    DuplicateClass.CONFIRMED: "CP-DUP-001",
    DuplicateClass.PROBABLE: "CP-DUP-002",
}


@dataclass
class MergePlan:
    """The approved corrections of a merge and the members that stay as they are."""

    groups: list[DuplicateGroup] = field(default_factory=list)
    consolidations: list[Correction] = field(default_factory=list)
    comment_outs: list[tuple[int, Correction]] = field(default_factory=list)  # (ordinal, correction)
    kept: list[tuple[str, str]] = field(default_factory=list)  # (key, reason)
    aliases_only: bool = False


@dataclass(frozen=True)
class MergedBib:
    """One merged ``.bib``: ``name`` is the output file name; ``commented`` the number of entries
    turned into comments; ``skipped`` the ``(correction_id, reason)`` pairs the writer refused."""

    path: str
    name: str
    before: bytes
    after: bytes
    commented: int
    skipped: tuple[tuple[str, str], ...]

    @property
    def changed(self) -> bool:
        return self.after != self.before


def merged_name(path: str) -> str:
    """``refs.bib`` -> ``refs.merged.bib``; ``lib/a.bib`` -> ``lib/a.merged.bib``."""
    head, sep, base = path.rpartition("/")
    stem, dot, ext = base.rpartition(".")
    name = f"{stem}.merged.{ext}" if dot and stem else f"{base}.merged.bib"
    return f"{head}{sep}{name}"


def _aliases(group: DuplicateGroup) -> set[str]:
    """Keys that the canonical entry's proposed ``ids`` field keeps resolvable."""
    out: set[str] = set()
    for d in group.proposed_diffs:
        if d.field == "ids" and d.after is not None and d.effective_target == group.canonical_record_id:
            text = d.after.replace("{", " ").replace("}", " ")
            out.update(part.strip() for part in text.split(",") if part.strip())
    return out


def _approved(c: Correction) -> Correction:
    data = c.model_dump(by_alias=True)
    data["state"] = ApprovalState.APPROVED
    return Correction.model_validate(data)


def _comment_out(record: BibRecord, group: DuplicateGroup, canonical_key: str) -> Correction:
    diff = FieldDiff(
        record_id=record.record_id,
        logical_key=record.logical_key or record.record_id,
        key=record.key,
        field="@type",
        op=DiffOp.CHANGE,
        before=record.original_entry_type,
        after="comment",
        basis=DiffBasis.CONSOLIDATION,
        rule_id=_MERGE_RULE[group.cls],
    )
    return Correction(
        correction_id=Correction.compute_id((diff,)),
        record_id=record.record_id,
        key=record.key,
        diffs=(diff,),
        mode=CorrectionMode.SUGGEST,
        state=ApprovalState.APPROVED,
        reason=f"merged into {canonical_key}",
    )


def _selected_map(report: Report, keys: set[str]) -> KeyMigrationMap | None:
    mmap = report.result.key_migration_map
    if mmap is None:
        return None
    migrations = tuple(m for m in mmap.migrations if normalize_key(m.from_key, mmap.key_comparison) in keys)
    data = mmap.model_dump(by_alias=True)
    data["migrations"] = [m.model_dump(by_alias=True) for m in migrations]
    return KeyMigrationMap.model_validate(data)


def plan_merge(
    report: Report, classes: frozenset[DuplicateClass], sources: Mapping[str, bytes] | None = None
) -> MergePlan:
    """The corrections that merge the groups of ``classes`` (see the module docstring).

    ``sources`` (``artifact_id -> bytes``) tells whether each file is pure ASCII, which decides
    how non-ASCII values are written."""
    result = report.result
    records = {r.record_id: r for r in result.records}
    citations_known = any(a.format in CITATION_FORMATS for a in report.manifest.inputs)
    plan = MergePlan(aliases_only=not citations_known)
    blocked: list[str] = []
    merged_keys: set[str] = set()
    for group in result.duplicate_groups:
        if group.cls not in classes:
            continue
        canonical = records.get(group.canonical_record_id)
        if canonical is None or canonical.key is None:
            continue
        members = [
            records[m.record_id]
            for m in group.members
            if m.record_id != group.canonical_record_id and m.record_id in records
        ]
        bib_members = [r for r in members if r.location.byte_start is not None and r.key is not None]
        if not bib_members:
            continue
        aliases = _aliases(group)
        unresolvable = [r.key for r in bib_members if r.key is not None and r.key not in aliases]
        if not citations_known and unresolvable:
            blocked.extend(unresolvable)
            continue
        plan.groups.append(group)
        mode = result.key_migration_map.key_comparison if result.key_migration_map is not None else None
        for r in bib_members:
            if r.key is not None and mode is not None:
                merged_keys.add(normalize_key(r.key, mode))
            if "@" in r.raw_text[1:]:
                plan.kept.append(
                    (r.key or r.record_id, "its text contains '@', which would end a comment block")
                )
                continue
            plan.comment_outs.append((r.ordinal, _comment_out(r, group, canonical.key)))
    if blocked:
        keys = ", ".join(sorted(set(blocked), key=str.casefold))
        raise UsageError(
            f"--merge would remove the keys {keys}, and no .tex, .aux or PDF file shows where they are "
            "cited: add the files that cite them, or keep the old keys as biblatex aliases with "
            "--ids-alias (biber only)"
        )
    if plan.groups:
        planned = plan_corrections(
            records=result.records,
            issues=(),
            groups=plan.groups,
            key_references=key_references(result.records, _selected_map(report, merged_keys)),
            ascii_artifacts={aid: data.isascii() for aid, data in (sources or {}).items()},
        )
        plan.consolidations = [_approved(c) for c in planned.corrections]
    return plan


def apply_merge(report: Report, sources: Mapping[str, bytes], plan: MergePlan) -> list[MergedBib]:
    """The merged bytes of every ``.bib`` input: consolidations first, then the comment-outs
    from the end of the file backwards, so the earlier entries keep their positions."""
    out: list[MergedBib] = []
    for artifact in bibliography_inputs(report):
        data = sources[artifact.artifact_id]
        prefix = artifact.artifact_id[:16] + ":"
        applied = apply_corrections(
            data, plan.consolidations, artifact_id=artifact.artifact_id, path=artifact.path
        )
        current = applied.data
        skipped = list(applied.skipped)
        commented = 0
        mine: Sequence[tuple[int, Correction]] = [
            (o, c) for o, c in plan.comment_outs if c.record_id.startswith(prefix)
        ]
        for _, correction in sorted(mine, key=lambda oc: -oc[0]):
            step = apply_corrections(
                current, (correction,), artifact_id=artifact.artifact_id, path=artifact.path
            )
            current = step.data
            commented += len(step.applied)
            skipped.extend(step.skipped)
        out.append(
            MergedBib(
                path=artifact.path,
                name=merged_name(artifact.path),
                before=data,
                after=current,
                commented=commented,
                skipped=tuple(skipped),
            )
        )
    return out
