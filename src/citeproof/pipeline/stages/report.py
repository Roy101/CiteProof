"""Stage 'report': Report -> bytes per format (report.*), written through adapters.fs.outputs unless
dry-run.

:func:`run` turns the finished :class:`~citeproof.model.manifest.Report` into the files of the
formats selected by ``report.formats`` (:data:`FORMAT_FILES` lists what each format produces).
It writes nothing: the bytes come back as ``file name -> bytes`` so the same call serves the
CLI, the REST exports and the tests. :func:`write_outputs` writes them atomically below the
output directory (:func:`output_directory`); the orchestrator calls it only when the run is not
a dry run.

Format names (``--format``, ``report.formats``):

* ``json``: ``report.json`` (the full report, PRIVATE fields dropped) and ``evidence.json``
  (the evidence records of the run: what was sent to which registry, and what came back);
* ``csv``: the six CSV tables (``references.csv``, ``issues.csv``, ...);
* ``sarif``: ``report.sarif``, checked against the vendored SARIF 2.1.0 schema and the
  specification rules before it is returned;
* ``html``: ``report.html``, one self-contained file;
* ``bib``: shorthand for ``bib-corrected``, ``bib-extracted`` and ``bib-review``;
* ``bib-corrected``: ``<stem>.corrected.bib`` per ``.bib`` input (approved and autofix
  corrections written into a copy; the input is never changed);
* ``bib-extracted``: ``extracted.bib`` (references read from PDFs and ``.bbl`` files, with
  their uncertainty);
* ``bib-review``: ``review-required.bib``;
* ``diff``: ``changes.diff``, one unified diff of the corrected ``.bib`` copies and of the
  ``.tex`` key migration proposed by the duplicate analysis (applies with ``patch -p1``);
* ``migration-map``: ``migration-map.json`` and ``migration-map.csv``;
* ``suggestions``: ``suggestions.json``, ``suggestions.csv`` and ``suggestions.md``;
* ``duplicates``: ``duplicates.json``;
* ``reflist``: for a run that read a plain-text reference list (pasted text, ``.txt``,
  ``.docx``, ``.odt``): ``references.corrected.txt`` (the list with the changes found,
  paste-back ready), ``references.annotated.txt`` (every reference with its result and
  evidence), ``reference-list.json``, ``reference-list.csv`` and ``references.bib``
  (:mod:`citeproof.report.reflist_exports`); nothing for other runs;
* ``all``: every format above.

Every output is a pure function of the report, the input bytes and the evidence records, so a
replay of the same snapshot gives byte-identical files.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Final

from citeproof.adapters import data as packaged
from citeproof.adapters.fs.outputs import OutputDir, check_relative_path
from citeproof.adapters.templates import load_stylesheet, template_environment
from citeproof.config.models import CiteProofConfig
from citeproof.core.corrections.planner import select_applicable
from citeproof.errors import InternalError, UsageError
from citeproof.formats.latex.keymigrate import KeyMap, build_key_map, migrate_tex
from citeproof.model.base import sha256_hex
from citeproof.model.enums import DuplicateClass, InputFormat
from citeproof.model.evidence import Evidence
from citeproof.model.manifest import Report
from citeproof.pipeline.context import RunContext
from citeproof.pipeline.stages.corrections import apply_corrections
from citeproof.pipeline.stages.stats import load_metric_definitions
from citeproof.report import bib_exports, reflist_exports
from citeproof.report.csv_report import csv_reports
from citeproof.report.diff import FileChange, added_fields, diff_report
from citeproof.report.html_report import render_html
from citeproof.report.json_report import duplicates_json, evidence_json, json_report
from citeproof.report.sarif import to_sarif
from citeproof.report.sarif_validate import SCHEMA_RESOURCE, SarifSchema, ensure_valid
from citeproof.report.suggestions import suggestions_csv, suggestions_json, suggestions_markdown

__all__ = [
    "ALIASES",
    "DIFF_FILE",
    "FORMATS",
    "FORMAT_FILES",
    "ReportIn",
    "ReportOut",
    "expand_formats",
    "file_changes",
    "fill_lines",
    "migrated_keys",
    "output_directory",
    "run",
    "write_outputs",
]

#: Every format name, in the order the files are produced.
FORMATS: Final[tuple[str, ...]] = (
    "json",
    "csv",
    "sarif",
    "html",
    "bib-corrected",
    "bib-extracted",
    "bib-review",
    "diff",
    "migration-map",
    "suggestions",
    "duplicates",
    "reflist",
)

#: Names that stand for several formats.
ALIASES: Final[Mapping[str, tuple[str, ...]]] = {
    "bib": ("bib-corrected", "bib-extracted", "bib-review"),
    "all": FORMATS,
}

#: Name of the unified diff file.
DIFF_FILE: Final = "changes.diff"

#: The fixed file names of each format (``bib-corrected`` adds one file per ``.bib`` input).
FORMAT_FILES: Final[Mapping[str, tuple[str, ...]]] = {
    "json": ("evidence.json", "report.json"),
    "csv": (
        "duplicates.csv",
        "issues.csv",
        "metrics.csv",
        "metrics_breakdown.csv",
        "references.csv",
        "related.csv",
    ),
    "sarif": ("report.sarif",),
    "html": ("report.html",),
    "bib-corrected": (),
    "bib-extracted": ("extracted.bib",),
    "bib-review": ("review-required.bib",),
    "diff": (DIFF_FILE,),
    "migration-map": ("migration-map.csv", "migration-map.json"),
    "suggestions": ("suggestions.csv", "suggestions.json", "suggestions.md"),
    "duplicates": ("duplicates.json",),
    "reflist": (),
}


@dataclass(frozen=True, slots=True)
class ReportIn:
    """``sources`` maps ``artifact_id`` to the bytes the run analysed (needed for the corrected
    ``.bib`` copies and the diff); ``evidence`` are the run's evidence records (``evidence.json``).
    ``approve_autofix`` writes autofix corrections into the corrected copies besides approved
    ones, ``accept_safe`` the safe ones (``citeproof fix --accept-safe``); ``merge_probable``
    lets the diff migrate the citation keys of probable duplicates besides confirmed ones;
    ``validate_sarif`` checks the SARIF log against the official schema before returning.
    """

    report: Report
    formats: tuple[str, ...]
    sources: Mapping[str, bytes] = field(default_factory=dict)
    evidence: tuple[Evidence, ...] = ()
    approve_autofix: bool = True
    accept_safe: bool = False
    merge_probable: bool = False
    validate_sarif: bool = True


@dataclass(frozen=True, slots=True)
class ReportOut:
    outputs: dict[str, bytes]  # file name -> bytes


def expand_formats(formats: Iterable[str]) -> tuple[str, ...]:
    """The formats named by ``formats`` (aliases expanded), in :data:`FORMATS` order.

    Names are case-insensitive and may carry surrounding blanks; an unknown name raises
    :class:`~citeproof.errors.UsageError` (it comes from configuration or ``--format``)."""
    wanted: set[str] = set()
    unknown: list[str] = []
    for raw in formats:
        name = raw.strip().lower()
        if not name:
            continue
        if name in ALIASES:
            wanted.update(ALIASES[name])
        elif name in FORMATS:
            wanted.add(name)
        else:
            unknown.append(raw)
    if unknown:
        known = ", ".join((*FORMATS, *sorted(ALIASES)))
        raise UsageError(f"unknown report format(s): {', '.join(sorted(unknown))} (known: {known})")
    return tuple(f for f in FORMATS if f in wanted)


@lru_cache(maxsize=1)
def _sarif_schema() -> SarifSchema:
    """The vendored SARIF 2.1.0 schema, compiled once per process (its hash is checked)."""
    return SarifSchema.from_bytes(packaged.read_bytes(SCHEMA_RESOURCE))


def _checked_sources(report: Report, sources: Mapping[str, bytes]) -> dict[str, bytes]:
    """The input bytes of the run's artifacts, each checked against its content hash."""
    out: dict[str, bytes] = {}
    for artifact in report.manifest.inputs:
        data = sources.get(artifact.artifact_id)
        if data is None:
            continue
        if sha256_hex(data) != artifact.artifact_id:
            raise InternalError(f"the bytes given for {artifact.path} are not the bytes the run analysed")
        out[artifact.artifact_id] = data
    return out


def _corrected(
    report: Report, sources: Mapping[str, bytes], approve_autofix: bool, accept_safe: bool = False
) -> tuple[bib_exports.CorrectedBib, ...]:
    missing = [a.path for a in bib_exports.bibliography_inputs(report) if a.artifact_id not in sources]
    if missing:
        raise InternalError(f"the report stage needs the bytes of {', '.join(sorted(missing))}")
    return bib_exports.corrected_bibs(
        report, sources, apply_corrections, approve_autofix=approve_autofix, accept_safe=accept_safe
    )


def migrated_keys(report: Report, *, merge_probable: bool = False) -> KeyMap | None:
    """The key map of the run's migrations (confirmed duplicates, plus probable ones with
    ``merge_probable``), or ``None`` when nothing is migrated."""
    mmap = report.result.key_migration_map
    if mmap is None:
        return None
    allowed = (
        {DuplicateClass.CONFIRMED, DuplicateClass.PROBABLE} if merge_probable else {DuplicateClass.CONFIRMED}
    )
    pairs = [(m.from_key, m.to_key) for m in mmap.migrations if m.cls in allowed]
    if not pairs:
        return None
    return build_key_map(pairs, mmap.key_comparison)


def file_changes(
    report: Report,
    sources: Mapping[str, bytes],
    *,
    approve_autofix: bool = True,
    accept_safe: bool = False,
    merge_probable: bool = False,
) -> tuple[FileChange, ...]:
    """The changes the run proposes, as ``FileChange`` entries sorted by path.

    * every ``.bib`` input with at least one accepted correction (approved; autofix when
      ``approve_autofix``; safe ones when ``accept_safe``), changed by the byte-preserving span
      writer;
    * every LaTeX input whose citation keys the run's key migration map renames (confirmed
      duplicates; probable ones too with ``merge_probable``), rewritten by the parser-based key
      migration. Both are proposals: the inputs themselves are never changed.
    """
    checked = _checked_sources(report, sources)
    changes: dict[str, FileChange] = {}
    for bib in _corrected(report, checked, approve_autofix, accept_safe):
        if bib.changed:
            changes[bib.path] = FileChange(bib.path, checked[bib.artifact_id], bib.data)
    key_map = migrated_keys(report, merge_probable=merge_probable)
    if key_map is not None:
        for artifact in sorted(report.manifest.inputs, key=lambda a: (a.path, a.artifact_id)):
            if artifact.format is not InputFormat.LATEX or artifact.artifact_id not in checked:
                continue
            migration = migrate_tex(checked[artifact.artifact_id], key_map, path=artifact.path)
            if migration.changed:
                changes[artifact.path] = FileChange(artifact.path, migration.original, migration.migrated)
    return tuple(changes[p] for p in sorted(changes))


def _accepted(report: Report, inp: ReportIn) -> tuple[str, ...]:
    """The ids of the corrections the corrected copies write under ``inp``'s consent
    (:func:`~citeproof.core.corrections.planner.select_applicable`): the review list names the
    fields they add without needing the input bytes."""
    chosen = select_applicable(
        report.result.corrections, approve_autofix=inp.approve_autofix, accept_safe=inp.accept_safe
    )
    return tuple(c.correction_id for c in chosen)


def fill_lines(report: Report, applied: Iterable[str]) -> tuple[str, ...]:
    """The diff header lines naming every field a written fill adds (:func:`added_fields`)."""
    return added_fields(report.result.corrections, applied)


def _format_outputs(fmt: str, inp: ReportIn, sources: Mapping[str, bytes]) -> dict[str, bytes]:
    report = inp.report
    if fmt == "json":
        return {
            "report.json": json_report(report),
            "evidence.json": evidence_json(report.manifest, inp.evidence),
        }
    if fmt == "csv":
        return csv_reports(report)
    if fmt == "sarif":
        sarif = to_sarif(report)
        if inp.validate_sarif:
            ensure_valid(sarif, _sarif_schema())
        return {"report.sarif": sarif}
    if fmt == "html":
        html = render_html(
            report,
            template_environment(),
            stylesheet=load_stylesheet(),
            metric_definitions=load_metric_definitions(),
        )
        return {"report.html": html}
    if fmt == "bib-corrected":
        return {
            bib.name: bib.data for bib in _corrected(report, sources, inp.approve_autofix, inp.accept_safe)
        }
    if fmt == "bib-review":
        return {"review-required.bib": bib_exports.bib_review(report, applied=_accepted(report, inp))}
    if fmt in ("bib-extracted", "migration-map"):
        return bib_exports.export_files(report, (fmt,))
    if fmt == "diff":
        changes = file_changes(
            report,
            sources,
            approve_autofix=inp.approve_autofix,
            accept_safe=inp.accept_safe,
            merge_probable=inp.merge_probable,
        )
        corrected = _corrected(report, sources, inp.approve_autofix, inp.accept_safe)
        applied = sorted({cid for bib in corrected for cid in bib.applied})
        return {DIFF_FILE: diff_report(changes, report.manifest, notes=fill_lines(report, applied))}
    if fmt == "suggestions":
        return {
            "suggestions.json": suggestions_json(report),
            "suggestions.csv": suggestions_csv(report),
            "suggestions.md": suggestions_markdown(report),
        }
    if fmt == "duplicates":
        return {"duplicates.json": duplicates_json(report)}
    if fmt == "reflist":
        return reflist_exports.export_files(report)
    raise InternalError(f"report format {fmt!r} has no writer")  # pragma: no cover - FORMATS is closed


def run(ctx: RunContext, inp: ReportIn) -> ReportOut:
    """Contract: pure given ``ctx`` (I/O objects are passed in by the orchestrator).

    Returns ``file name -> bytes`` sorted by name. Two formats never produce the same file
    name; an input whose corrected copy would collide with a fixed file name is refused."""
    del ctx  # the report is self-contained; the context adds nothing to the exports
    sources = _checked_sources(inp.report, inp.sources)
    outputs: dict[str, bytes] = {}
    for fmt in expand_formats(inp.formats):
        for name, data in _format_outputs(fmt, inp, sources).items():
            check_relative_path(name)
            if name in outputs:
                raise UsageError(f"two report outputs would be written to {name!r}")
            outputs[name] = data
    return ReportOut(outputs=dict(sorted(outputs.items())))


def output_directory(config: CiteProofConfig, project_root: str | os.PathLike[str]) -> Path:
    """The directory the report files go to: ``report.output_dir``, relative to the project root
    unless absolute."""
    out = Path(config.report.output_dir)
    return out if out.is_absolute() else Path(project_root) / out


def write_outputs(outputs: Mapping[str, bytes], directory: str | os.PathLike[str]) -> tuple[str, ...]:
    """Write ``outputs`` atomically below ``directory`` (created if missing); returns the written
    file names (POSIX, relative to ``directory``) in sorted order."""
    if not outputs:
        return ()
    OutputDir(directory).write_many(outputs)
    return tuple(PurePosixPath(check_relative_path(n)).as_posix() for n in sorted(outputs))
