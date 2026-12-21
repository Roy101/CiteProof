"""``citeproof extract PDF|BBL...``: the references of a PDF, a ``.bbl`` file or a
``thebibliography`` environment as BibTeX, with their uncertainty.

Nothing is looked up: the references are read by the deterministic PDF and LaTeX readers and
written as they were printed, never completed or corrected. Each entry carries an
``x-citeproof-confidence`` field (the lowest confidence of the entry and its fields) and is
preceded by an ``@comment`` block with its source, printed label and the reasons for every
field below ``high`` confidence.

``--min-confidence`` (default ``medium``) splits the entries: those whose entry and fields all
reach the level go to ``extracted.bib``, the others to ``review-required.bib``. No entry is
dropped. ``--format`` adds the usual report files (``json``, ``html``, ...). ``--dry-run``
prints ``extracted.bib`` instead of writing files.
"""

from __future__ import annotations

from typing import Annotated, Any, Final

import typer

from citeproof.cli.common import GlobalOptions, command, prepare_run, run_and_report, updated
from citeproof.cli.fix import display_path, emit_bytes, extra_report_outputs, write_files, written_line
from citeproof.errors import UsageError
from citeproof.model.enums import Confidence
from citeproof.report import bib_exports
from citeproof.report.html_report import format_location

__all__ = ["EXTRACT_HELP", "extract", "register"]

EXTRACT_HELP: Final = """Read the reference list of a PDF or .bbl file and write it as BibTeX.

INPUTS are PDF files, .bbl files, .tex files with a thebibliography environment (folders
work too), or a reference list (.txt, .docx, .odt, or - for standard input). Add the .bib
file to reuse its keys for the entries it matches. Nothing is looked up online and nothing
is corrected: every entry is marked with its confidence.

\b
Examples:
  citeproof extract paper.pdf
  citeproof extract paper.bbl --min-confidence high
  citeproof extract paper.pdf refs.bib --format json,html
  citeproof extract paper.pdf --dry-run > extracted.bib
  citeproof extract references.docx

Entries below --min-confidence go to review-required.bib instead of extracted.bib; none is
dropped. Levels: exact, high, medium, low, unknown.
"""

_LEVELS: Final = tuple(c.value for c in Confidence)
_OWN_FORMATS: Final = frozenset({"bib-extracted", "bib-review"})
_EXTRACTED_FILE: Final = "extracted.bib"
_REVIEW_FILE: Final = "review-required.bib"


def _level(value: str) -> Confidence:
    name = value.strip().lower()
    if name not in _LEVELS:
        raise UsageError(f"--min-confidence {value}: use one of {', '.join(_LEVELS)}")
    return Confidence(name)


@command
def extract(
    inputs: Annotated[
        list[str] | None,
        typer.Argument(
            help="PDF, .bbl or .tex files (or folders), or reference lists (.txt, .docx, .odt).",
            metavar="PDF|BBL|TXT|DOCX...",
            show_default=False,
        ),
    ] = None,
    min_confidence: Annotated[
        str,
        typer.Option(
            "--min-confidence",
            help="Entries below this confidence go to review-required.bib: exact, high, medium, low or "
            "unknown.",
            metavar="LEVEL",
        ),
    ] = Confidence.MEDIUM.value,
    *,
    g: GlobalOptions,
) -> None:
    """Read the reference list of a PDF or .bbl file and write it as BibTeX."""
    threshold = _level(min_confidence)
    local = g if (g.replay or g.offline) else updated(g, offline=True)
    flags: dict[str, Any] = {} if g.formats else {"report.formats": []}
    prepared = prepare_run("extract", tuple(inputs or ()), local, flag_values=flags)
    console = prepared.console
    result = run_and_report(
        prepared, progress=f"Reading the references of {len(prepared.request.paths)} input file(s)..."
    )
    report = result.outcome.report
    entries = bib_exports.extracted_entries(report)
    if not entries:
        given = ", ".join(prepared.request.paths)
        console.error(
            f"no reference list was found in {given}",
            "Give a PDF with a text layer, a .bbl file or a .tex file with a thebibliography environment; "
            "a scanned PDF without text cannot be read.",
        )
        raise typer.Exit(3)

    accepted = [e for e in entries if not e.review_required(threshold)]
    review = [e for e in entries if e.review_required(threshold)]
    extracted_bytes = bib_exports.bib_extracted(report, min_confidence=threshold)
    review_bytes = bib_exports.bib_extracted(report, min_confidence=threshold, below=True)

    c = console
    # with --dry-run stdout carries the BibTeX only, so the summary goes to stderr
    say = c.note if g.dry_run else c.out
    records = {r.record_id: r for r in report.result.records}
    sources = sorted({records[e.record_id].location.path or "" for e in entries} - {""})
    err = g.dry_run
    say(
        c.style(f"Extracted {len(entries)} reference{'s' if len(entries) != 1 else ''}", "heading", err=err)
        + c.style(f" from {', '.join(sources)}" if sources else "", "muted", err=err)
    )
    level = threshold.value
    if g.verbose:
        width = min(max((len(e.key) for e in entries), default=8), 32)
        for e in entries:
            lowest = min([e.confidence, *(a.confidence for a in e.annotations)], key=lambda x: x.rank)
            tone = "warning" if e.review_required(threshold) else "neutral"
            where = format_location(records[e.record_id].location)
            say(f"  {e.key:<{width}}  {c.style(f'{lowest.value:<7}', tone, err=err)}  {where}")

    if g.dry_run:
        say(f"  {len(accepted)} at or above '{level}' confidence, {len(review)} below (for review)")
        say("  Nothing written (--dry-run); the extracted BibTeX is printed on stdout.")
        emit_bytes(extracted_bytes)
        if review:
            emit_bytes(b"\n" + review_bytes)
        return

    outputs = extra_report_outputs(result, prepared, _OWN_FORMATS | {"bib"})
    outputs[_EXTRACTED_FILE] = extracted_bytes
    outputs[_REVIEW_FILE] = review_bytes
    names = write_files(outputs, result.output_dir)
    out_dir = result.output_dir
    c.out(
        f"  {len(accepted):>4} at or above '{level}' confidence  "
        f"{display_path(out_dir / _EXTRACTED_FILE, prepared.cwd)}"
    )
    c.out(
        f"  {len(review):>4} below '{level}' (review each)     "
        f"{display_path(out_dir / _REVIEW_FILE, prepared.cwd)}"
    )
    others = [n for n in names if n not in (_EXTRACTED_FILE, _REVIEW_FILE)]
    if others:
        c.out(f"  Reports    {written_line(others, out_dir, prepared.cwd)}")
    c.note(
        "These entries are read from the document, not verified: run 'citeproof check' on the "
        "extracted file to verify them against the registries."
    )


def register(app: typer.Typer) -> None:
    app.command("extract", help=EXTRACT_HELP, no_args_is_help=True)(extract)
