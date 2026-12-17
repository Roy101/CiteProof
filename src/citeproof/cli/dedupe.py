"""``citeproof dedupe BIB...``: duplicate groups, canonical entries, related publications and the
citation-key migration map; with ``--merge``, a merged copy of the bibliography.

Detection is local (no registry is contacted): identifier rules, fixed-weight record linkage
and constrained clustering (ARCHITECTURE.md section 23). The command prints the groups with
their canonical entry, the related publications (preprint, extended version, erratum), keys
used twice for different publications and refused merges, and writes ``duplicates.json``,
``duplicates.csv``, ``related.csv`` and ``migration-map.json``/``.csv``.

``--merge confirmed`` (or ``--merge probable``, which also merges probable duplicates) writes
``<name>.merged.bib`` and ``changes.diff`` to the output folder. Nothing is deleted:

* every non-canonical member is kept in the file as an ``@comment`` block (its text unchanged
  apart from the entry type), so BibTeX and biber ignore it and it can be restored by hand;
* the canonical entry receives the consolidated values of the group (empty fields filled from
  the other members, custom fields carried over) and, with ``--ids-alias`` and biber, an
  ``ids`` field with the old keys;
* LaTeX inputs get their citation keys migrated in the diff.

A merge is refused when the old keys could still be cited somewhere CiteProof cannot see: when
no ``.tex``, ``.aux``, ``.bcf`` or PDF file is given, unless every old key stays resolvable
through a biblatex ``ids`` alias. The inputs are never changed.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Annotated, Any, Final

import typer

from citeproof.cli.common import (
    Console,
    GlobalOptions,
    PreparedRun,
    command,
    prepare_run,
    run_and_report,
    updated,
)
from citeproof.cli.fix import display_path, extra_report_outputs, input_sources, write_files, written_line
from citeproof.errors import UsageError
from citeproof.model.duplicates import DuplicateGroup, RelatedLink
from citeproof.model.enums import DuplicateClass
from citeproof.model.manifest import Report
from citeproof.model.record import BibRecord
from citeproof.pipeline.merge import apply_merge, plan_merge
from citeproof.pipeline.service_impl import RunResult
from citeproof.pipeline.stages import report as report_stage
from citeproof.report import bib_exports
from citeproof.report.csv_report import duplicates_csv, related_csv
from citeproof.report.diff import FileChange, diff_report
from citeproof.report.json_report import duplicates_json

__all__ = ["DEDUPE_HELP", "dedupe", "register"]

DEDUPE_HELP: Final = """Find duplicate and related entries in .bib files, optionally merging them.

INPUTS are .bib files; add the .tex (or .aux or PDF) files that cite them so CiteProof knows
which keys are in use and can choose the most-cited key as the one to keep.

\b
Examples:
  citeproof dedupe refs.bib
  citeproof dedupe refs.bib paper.tex
  citeproof dedupe refs.bib paper.tex --merge confirmed
  citeproof dedupe refs.bib paper.tex --merge probable
  citeproof dedupe refs.bib --merge confirmed --ids-alias

--merge writes NAME.merged.bib and changes.diff to the output folder: removed duplicates stay
in the file as @comment blocks, and the .tex citations are migrated in the diff. Your input
files are never changed.
"""

_OWN_FORMATS: Final = frozenset({"duplicates", "migration-map", "diff", "bib-corrected"})
_RELATED_TEXT: Final[Mapping[str, str]] = {
    "preprint_of": "is a preprint of",
    "extended_version": "is extended by",
    "erratum": "is an erratum of",
    "retraction_notice": "is a retraction notice for",
    "other_version": "is another version of",
}


# ----------------------------------------------------------------------------- output
def _key_of(ref: str, records: Mapping[str, BibRecord], groups: Mapping[str, DuplicateGroup]) -> str:
    if ref.startswith("group:"):
        group = groups.get(ref.removeprefix("group:"))
        if group is not None:
            canonical = records.get(group.canonical_record_id)
            return f"{canonical.key if canonical and canonical.key else group.canonical_record_id} (group)"
        return ref
    rec = records.get(ref)
    return (rec.key or rec.label or ref) if rec is not None else ref


def _related_line(
    link: RelatedLink, records: Mapping[str, BibRecord], groups: Mapping[str, DuplicateGroup]
) -> str:
    a, b = _key_of(link.a, records, groups), _key_of(link.b, records, groups)
    first, second = (a, b) if link.direction == "a_to_b" else (b, a)
    return f"{first} {_RELATED_TEXT.get(link.kind.value, link.kind.value.replace('_', ' '))} {second}"


def _print_groups(c: Console, report: Report) -> None:
    result = report.result
    records = {r.record_id: r for r in result.records}
    groups = {g.group_id: g for g in result.duplicate_groups}
    n_entries = sum(1 for r in result.records if r.location.byte_start is not None)
    c.out(c.style("CiteProof duplicates", "heading") + c.style(f"  {n_entries} entries", "muted"))
    c.out("")
    if result.duplicate_groups:
        c.out(c.style(f"Duplicate groups ({len(result.duplicate_groups)})", "heading"))
        ordered = sorted(
            result.duplicate_groups,
            key=lambda g: (
                g.cls is not DuplicateClass.CONFIRMED,
                _key_of(g.canonical_record_id, records, groups).casefold(),
            ),
        )
        for g in ordered:
            canonical = records.get(g.canonical_record_id)
            keep = canonical.key if canonical is not None and canonical.key else g.canonical_record_id
            others = [m.key or m.record_id for m in g.members if m.record_id != g.canonical_record_id]
            tone = "error" if g.cls is DuplicateClass.CONFIRMED else "warning"
            why = f"  ({', '.join(g.canonical_reason)})" if g.canonical_reason and c.verbose else ""
            c.out(
                f"  {c.style(f'{g.cls.value:<9}', tone)}  keep {keep}; duplicates: {', '.join(others)}{why}"
            )
            for refused in g.refused_merges:
                c.out(c.style(f"             not merged: {refused}", "muted"))
    else:
        c.out(c.style("No duplicate entries.", "verified"))
    if result.related_links:
        c.out("")
        c.out(c.style(f"Related publications ({len(result.related_links)}, never merged)", "heading"))
        for link in result.related_links:
            c.out(f"  {_related_line(link, records, groups)}")
    if result.key_renames:
        c.out("")
        c.out(c.style(f"Same key, different publications ({len(result.key_renames)})", "heading"))
        for k in result.key_renames:
            c.out(f"  {k.from_key} -> {k.to_key} (rename proposed for the later entry)")
    dup_issues = [i for i in result.issues if i.rule_id.startswith("CP-DUP-") and not i.suppressions]
    conflicts = [i for i in dup_issues if i.rule_id == "CP-DUP-008"]
    if conflicts:
        c.out("")
        c.out(c.style(f"Identifier conflicts ({len(conflicts)}, never merged)", "heading"))
        for i in conflicts:
            c.out(f"  {i.key or ''}  {i.message}")


@command
def dedupe(
    inputs: Annotated[
        list[str] | None,
        typer.Argument(
            help=".bib files, plus optional .tex/.aux/PDF files.", metavar="BIB...", show_default=False
        ),
    ] = None,
    merge: Annotated[
        str | None,
        typer.Option(
            "--merge",
            help="Write a merged copy: 'confirmed' merges confirmed duplicates, 'probable' also the "
            "probable ones.",
            metavar="CLASS",
            show_default=False,
        ),
    ] = None,
    ids_alias: Annotated[
        bool,
        typer.Option(
            "--ids-alias",
            help="Keep the old keys usable through a biblatex 'ids' field on the kept entry (biber only).",
        ),
    ] = False,
    *,
    g: GlobalOptions,
) -> None:
    """Find duplicate and related entries in .bib files, optionally merging them."""
    classes: frozenset[DuplicateClass] | None = None
    if merge is not None:
        value = merge.strip().lower()
        if value not in ("confirmed", "probable"):
            raise UsageError(f"--merge {merge}: use 'confirmed' or 'probable'")
        classes = (
            frozenset({DuplicateClass.CONFIRMED, DuplicateClass.PROBABLE})
            if value == "probable"
            else frozenset({DuplicateClass.CONFIRMED})
        )
    flags: dict[str, Any] = {} if g.formats else {"report.formats": []}
    if merge is not None and merge.strip().lower() == "probable":
        flags["duplicates.merge_probable"] = True
    if ids_alias:
        flags["duplicates.use_biblatex_ids_alias"] = True
    local = g if (g.replay or g.offline) else updated(g, offline=True)
    prepared = prepare_run("dedupe", tuple(inputs or ()), local, flag_values=flags)
    result = run_and_report(prepared, progress="Looking for duplicate entries...")
    report = result.outcome.report
    if not bib_exports.bibliography_inputs(report):
        raise UsageError("dedupe needs a .bib file: name the bibliography (e.g. citeproof dedupe refs.bib)")
    c = prepared.console
    if not c.quiet:
        _print_groups(c, report)
    mmap = report.result.key_migration_map
    if ids_alias and mmap is not None and mmap.key_comparison != "biber_exact":
        c.note(
            "--ids-alias applies to biblatex with biber; this bibliography is processed by BibTeX, so "
            "no alias is added."
        )
    outputs: dict[str, bytes] = extra_report_outputs(result, prepared, _OWN_FORMATS)
    outputs.update(
        {
            "duplicates.json": duplicates_json(report),
            "duplicates.csv": duplicates_csv(report),
            "related.csv": related_csv(report),
            "migration-map.json": bib_exports.migration_map_json(report),
            "migration-map.csv": bib_exports.migration_map_csv(report),
        }
    )
    extra_lines: list[str] = []
    if classes is not None:
        extra_lines = _merge(prepared, result, classes, outputs)
    _finish(prepared, result, outputs, extra_lines)


def _merge(
    prepared: PreparedRun, result: RunResult, classes: frozenset[DuplicateClass], outputs: dict[str, bytes]
) -> list[str]:
    report = result.outcome.report
    c = prepared.console
    sources = input_sources(result, prepared)
    plan = plan_merge(report, classes, sources)
    if not plan.groups:
        return [f"{'Merge':<10} nothing to merge"]
    merged = apply_merge(report, sources, plan)
    changes: dict[str, FileChange] = {
        ch.path: ch
        for ch in report_stage.file_changes(
            report, sources, approve_autofix=False, merge_probable=DuplicateClass.PROBABLE in classes
        )
    }
    for m in merged:
        if m.changed:
            changes[m.path] = FileChange(m.path, m.before, m.after)
        outputs[m.name] = m.after
    outputs[report_stage.DIFF_FILE] = diff_report([changes[p] for p in sorted(changes)], report.manifest)
    n_comment = sum(m.commented for m in merged)
    lines = [
        f"{'Merge':<10} {len(plan.groups)} group(s); {n_comment} entr{'y' if n_comment == 1 else 'ies'} "
        "kept as @comment in the merged copy"
    ]
    for key, why in plan.kept:
        c.note(f"warning: {key} was not merged: {why}; remove it by hand after review.")
    for m in merged:
        for cid, why in m.skipped:
            c.note(f"warning: {m.path}: a merge step ({cid[:12]}) was skipped ({why}).")
    tex = [p for p, ch in changes.items() if not p.lower().endswith(".bib") and ch.before != ch.after]
    if tex:
        lines.append(f"{'':<10} citations migrated in {len(tex)} LaTeX file(s) (in changes.diff)")
    if plan.aliases_only:
        lines.append(f"{'':<10} the old keys stay usable through the 'ids' aliases")
    return lines


def _finish(
    prepared: PreparedRun, result: RunResult, outputs: dict[str, bytes], extra_lines: Sequence[str]
) -> None:
    c = prepared.console
    c.out("")
    for line in extra_lines:
        c.out(f"  {line}")
    if prepared.g.dry_run:
        c.out(f"  {'Reports':<10} none written (--dry-run)")
        return
    names = write_files(outputs, result.output_dir)
    c.out(f"  {'Reports':<10} {written_line(names, result.output_dir, prepared.cwd)}")
    if report_stage.DIFF_FILE in names:
        diff_path = display_path(result.output_dir / report_stage.DIFF_FILE, prepared.request.project_root)
        c.note(
            "Review the merged copy and the diff; to apply them to your files, run "
            f"'git apply {diff_path}' in the project folder."
        )


def register(app: typer.Typer) -> None:
    app.command("dedupe", help=DEDUPE_HELP, no_args_is_help=True)(dedupe)
