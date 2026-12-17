"""``citeproof fix BIB [TEX...]``: corrected and review-required ``.bib`` copies plus a unified diff.

The analysis is the one of ``check`` without statistics and reports. What is written into the
corrected copies:

* every correction a person approved (stored in the project, for example through the web UI);
* with ``--approve-autofix``, also the ``autofix`` corrections: values read from a lookup of an
  identifier the entry already has, on which no registry disagrees.

Suggestions that wait for a decision are never written; they are listed in
``review-required.bib``. LaTeX files given as inputs get the key migration of confirmed
duplicates (probable ones too with ``duplicates.merge_probable``) in the diff.

By default the command only prints the unified diff (stdout, ready for ``git apply``); notes go
to stderr. ``--write`` (or ``--out DIR``) writes ``<name>.corrected.bib`` per bibliography,
``review-required.bib`` and ``changes.diff`` to the output folder. The input files are never
changed.

This module also holds the small helpers the other file-producing commands share
(:func:`input_sources`, :func:`emit_bytes`, :func:`write_files`, :func:`display_path`).
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Annotated, Any, Final

import typer

from citeproof.adapters.fs.inputs import read_input
from citeproof.cli.common import GlobalOptions, PreparedRun, command, prepare_run, run_and_report
from citeproof.errors import InputError, UsageError
from citeproof.model.enums import ApprovalState, CorrectionMode, InputFormat
from citeproof.pipeline.service_impl import RunResult, report_files
from citeproof.pipeline.stages import report as report_stage
from citeproof.pipeline.stages.corrections import apply_corrections
from citeproof.report import bib_exports
from citeproof.report.diff import diff_report

__all__ = [
    "FIX_HELP",
    "display_path",
    "emit_bytes",
    "extra_report_outputs",
    "fix",
    "input_sources",
    "register",
    "write_files",
]

FIX_HELP: Final = """Write the approved corrections into copies of your .bib files and show the diff.

BIB is a .bib file (several are fine); TEX files are optional and add the citation-key
migration of confirmed duplicates to the diff. By default only the unified diff is printed;
--write (or --out DIR) also writes NAME.corrected.bib, review-required.bib and changes.diff.
Your input files are never changed.

\b
Examples:
  citeproof fix refs.bib
  citeproof fix refs.bib --approve-autofix
  citeproof fix refs.bib paper.tex --write
  citeproof fix refs.bib --approve-autofix --out fixed/
  citeproof fix refs.bib > changes.diff && git apply changes.diff

Corrections that need a decision are listed in review-required.bib; approve them in the web
UI ('citeproof serve') and run 'citeproof fix' again.
"""

#: Formats this command writes itself (they need the input bytes and --approve-autofix).
_OWN_FORMATS: Final = frozenset({"bib-corrected", "bib-review", "diff"})
_TEXT_FORMATS: Final = frozenset({InputFormat.BIBTEX, InputFormat.BIBLATEX, InputFormat.LATEX})


# ----------------------------------------------------------------------------- shared helpers
def input_sources(
    result: RunResult, prepared: PreparedRun, formats: Iterable[InputFormat] = _TEXT_FORMATS
) -> dict[str, bytes]:
    """The bytes of the run's inputs of ``formats`` (``artifact_id -> bytes``), read again from
    the project folder; a file that changed since the run is an input error."""
    wanted = set(formats)
    root = prepared.request.project_root
    out: dict[str, bytes] = {}
    for artifact in result.outcome.manifest.inputs:
        if artifact.format not in wanted:
            continue
        raw = read_input(root, artifact.path, prepared.env.input_limits)
        if raw.artifact_id != artifact.artifact_id:
            raise InputError(f"{artifact.path} changed while CiteProof was working: run the command again")
        out[artifact.artifact_id] = raw.data
    return out


def emit_bytes(data: bytes) -> None:
    """Print command output (a diff, BibTeX) on stdout.

    Redirected output gets the exact bytes, so a saved diff applies to files in any encoding
    and with any line ending; a terminal gets the text (invalid bytes replaced)."""
    stream = sys.stdout
    buffer = getattr(stream, "buffer", None)
    if buffer is not None and not _isatty(stream):
        stream.flush()
        buffer.write(data)
        buffer.flush()
        return
    typer.echo(data.decode("utf-8", errors="replace"), nl=False)


def _isatty(stream: Any) -> bool:
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError, OSError):
        return False


def write_files(outputs: Mapping[str, bytes], directory: Path) -> tuple[str, ...]:
    """Write ``outputs`` (file name -> bytes) atomically below ``directory``."""
    return report_stage.write_outputs(outputs, directory)


def display_path(path: Path, cwd: Path) -> str:
    """``path`` relative to the current folder when that is shorter, else absolute."""
    try:
        rel = os.path.relpath(path, cwd)
    except ValueError:  # another drive on Windows
        return str(path)
    return str(path) if rel.startswith(".." + os.sep + "..") else rel


def extra_report_outputs(
    result: RunResult, prepared: PreparedRun, own: Iterable[str] = ()
) -> dict[str, bytes]:
    """The report files of the formats named with ``--format`` (none when ``--format`` is not
    given), except the formats in ``own``, which the command produces itself."""
    named = tuple(f for f in prepared.g.formats if f.strip().lower() not in set(own))
    if not named:
        return {}
    done = report_files(
        result,
        prepared.config,
        plugins=prepared.env.plugins,
        write=False,
        explicit_formats=named,
    )
    return dict(done.outcome.outputs)


def written_line(names: Iterable[str], directory: Path, cwd: Path) -> str:
    listing = sorted(names)
    shown = [display_path(directory / n, cwd) for n in listing[:4]]
    text = ", ".join(shown)
    if len(listing) > 4:
        text += f" (+{len(listing) - 4} more in {display_path(directory, cwd)})"
    return text


# ----------------------------------------------------------------------------- fix
@command
def fix(
    inputs: Annotated[
        list[str] | None,
        typer.Argument(help="The .bib file(s), then optional .tex files.", metavar="BIB [TEX...]"),
    ] = None,
    approve_autofix: Annotated[
        bool,
        typer.Option(
            "--approve-autofix",
            help="Also write the autofix corrections (values from a lookup of the entry's own identifier "
            "that no registry contradicts).",
        ),
    ] = False,
    write: Annotated[
        bool,
        typer.Option(
            "--write",
            help="Write the corrected copies, review-required.bib and changes.diff to the output folder "
            "(--out, default citeproof-out). The inputs are never changed.",
        ),
    ] = False,
    *,
    g: GlobalOptions,
) -> None:
    """Write the approved corrections into copies of your .bib files and show the diff."""
    flags: dict[str, Any] = {}
    if not g.formats:
        flags["report.formats"] = []
    prepared = prepare_run("fix", tuple(inputs or ()), g, flag_values=flags)
    console = prepared.console
    to_disk = write or g.out is not None
    if to_disk and g.dry_run:
        console.note("--dry-run: nothing is written; the diff is printed instead.")
        to_disk = False
    result = run_and_report(
        prepared,
        progress=f"Checking {len(prepared.request.paths)} input file(s) and planning corrections...",
    )
    report = result.outcome.report
    bibs = bib_exports.bibliography_inputs(report)
    if not bibs:
        raise UsageError(
            "fix needs a .bib file: name the bibliography to correct (e.g. citeproof fix refs.bib)"
        )
    sources = input_sources(result, prepared)
    merge_probable = prepared.config.duplicates.merge_probable
    corrected = bib_exports.corrected_bibs(
        report, sources, apply_corrections, approve_autofix=approve_autofix
    )
    changes = report_stage.file_changes(
        report, sources, approve_autofix=approve_autofix, merge_probable=merge_probable
    )
    diff = diff_report(changes, report.manifest)

    corrections = report.result.corrections
    applied = sorted({cid for bib in corrected for cid in bib.applied})
    skipped = sorted({(cid, why) for bib in corrected for cid, why in bib.skipped})
    pending = [
        c for c in corrections if c.state is ApprovalState.PROPOSED and c.mode is CorrectionMode.SUGGEST
    ]
    autofix_waiting = [
        c
        for c in corrections
        if c.mode is CorrectionMode.AUTOFIX and c.state is ApprovalState.PROPOSED and not approve_autofix
    ]
    review = report.result.review_required

    if changes and not to_disk:
        emit_bytes(diff)

    n_bib = sum(1 for b in corrected if b.changed)
    n_tex = len(changes) - n_bib
    if applied:
        console.note(
            f"{len(applied)} correction(s) written into {n_bib} corrected cop{'y' if n_bib == 1 else 'ies'}"
            + (f"; citation keys migrated in {n_tex} LaTeX file(s)" if n_tex > 0 else "")
            + "."
        )
    elif changes:
        console.note(f"No .bib correction to write; citation keys migrated in {n_tex} LaTeX file(s).")
    else:
        console.note("Nothing to change: no approved correction applies to these files.")
    if autofix_waiting:
        console.note(
            f"{len(autofix_waiting)} autofix correction(s) are not included: add --approve-autofix to "
            "write them."
        )
    if pending:
        console.note(
            f"{len(pending)} suggested correction(s) wait for a decision: approve them in the web UI "
            "('citeproof serve') and run 'citeproof fix' again."
        )
    if skipped:
        console.note(
            f"{len(skipped)} correction(s) were skipped because the file no longer matches them "
            "(run the analysis again)."
        )
    if review:
        console.note(
            f"{len(review)} entr{'y needs' if len(review) == 1 else 'ies need'} review (review-required.bib)."
        )

    if not to_disk:
        if not g.dry_run:
            console.note("Nothing was written; add --write to save the corrected copies and the diff.")
        return
    outputs = extra_report_outputs(result, prepared, _OWN_FORMATS | {"bib"})
    outputs.update({bib.name: bib.data for bib in corrected})
    outputs["review-required.bib"] = bib_exports.bib_review(report)
    outputs[report_stage.DIFF_FILE] = diff
    names = write_files(outputs, result.output_dir)
    console.note(f"Written: {written_line(names, result.output_dir, prepared.cwd)}")
    if changes:
        diff_path = display_path(result.output_dir / report_stage.DIFF_FILE, prepared.request.project_root)
        console.note(
            f"To apply the changes to your files, run 'git apply {diff_path}' in the project folder."
        )


def register(app: typer.Typer) -> None:
    app.command("fix", help=FIX_HELP, no_args_is_help=True)(fix)
