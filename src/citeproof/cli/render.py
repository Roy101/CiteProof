"""``citeproof render BIB --style S``: render the bibliography with an official citation style, in
the sandbox, and optionally compare it with the reference list of the manuscript.

* A ``.bst`` style (``plain``, ``IEEEtran``, ... found through ``kpsewhich``, or a ``.bst`` file)
  is rendered by the real ``bibtex`` under bubblewrap; a CSL style (``csl:ieee``, ``csl:apa``,
  ... from the bundled snapshot, or a ``.csl`` file) by pandoc, or citeproc-py when pandoc is
  missing. Neither is ever used in place of the other.
* ``--compare PDF|BBL`` adds the printed reference list to compare with: every rendered entry
  that is aligned with a printed reference is compared token by token, and the differences
  are listed (and reported as CP-STYLE findings).
* A missing engine or style is reported as unavailable with its reason, and the command still
  succeeds; with ``--require-engine`` it fails with exit status 4 instead.

Without ``--style`` the style comes from the configuration, from a ``.bst``/``.csl`` file given
as input, or from ``\\bibliographystyle`` in a ``.tex``/``.aux`` input. The rendering is printed;
the reports (JSON and HTML by default) are written like those of ``check``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any, Final

import typer

from citeproof.cli.check import ALLOW_UNSANDBOXED_HELP, ALLOW_UNSANDBOXED_KEY, style_flags
from citeproof.cli.common import Console, GlobalOptions, command, prepare_run, run_and_report, updated
from citeproof.cli.engines import engine_hints, tool_rows
from citeproof.cli.fix import written_line
from citeproof.errors import UsageError
from citeproof.model.enums import RenderStatus, Severity, StyleKind
from citeproof.model.manifest import Report
from citeproof.model.render import RenderResult, StyleComparison
from citeproof.pipeline.service_impl import report_files
from citeproof.report import bib_exports

__all__ = ["RENDER_HELP", "register", "render"]

RENDER_HELP: Final = """Render a .bib file in a citation style and compare it with the manuscript.

BIB is the .bib file; --style is a BibTeX style name (plain, IEEEtran, splncs04, ...),
csl:<id> for a bundled CSL style (csl:ieee, csl:apa, ...), or a .bst or .csl file. BibTeX
styles run in a sandbox with the real bibtex; CSL styles run with pandoc or citeproc-py.

\b
Examples:
  citeproof render refs.bib --style plain
  citeproof render refs.bib --style csl:ieee
  citeproof render refs.bib --style IEEEtran --compare paper.pdf
  citeproof render refs.bib paper.aux --compare paper.bbl
  citeproof render refs.bib --style plain --require-engine

When an engine is missing the style is reported as unavailable (exit status 0);
--require-engine makes that an error (exit status 4).

Official styles always render. Where this computer has no OS sandbox (Windows, or Linux
without bubblewrap) they run with resource limits only, and a .bst file of your own is
refused unless you add --allow-unsandboxed-styles.
"""

#: Token differences shown per compared entry (all with --verbose).
_OPS_SHOWN: Final = 3
#: Compared entries with differences listed (all with --verbose).
_DIFFS_SHOWN: Final = 10


def _style_name(result: RenderResult) -> str:
    style = result.style
    return f"csl:{style.name}" if style.kind is StyleKind.CSL else style.name


def _engine_text(result: RenderResult) -> str:
    engine = result.engine
    if engine is None:
        return ""
    text = f"{engine.name} {engine.version}"
    if engine.isolation:
        text += f", {engine.isolation}"
        level = engine.detail.get("sandbox_level")
        if level:
            text += f" ({level})"
    return text


def _print_render(c: Console, result: RenderResult) -> None:
    head = f"Style {_style_name(result)}"
    engine = _engine_text(result)
    c.out(c.style(head, "heading") + (c.style(f"  ({engine})", "muted") if engine else ""))
    if result.status is RenderStatus.UNAVAILABLE:
        c.out(f"  {c.style('unavailable', 'warning')}: {result.reason or 'the style engine is unavailable'}")
        return
    if result.status not in (RenderStatus.OK, RenderStatus.OK_WITH_WARNINGS):
        c.out(f"  {c.style(result.status.value, 'error')}: {result.reason or 'the engine did not finish'}")
    for entry in result.entries:
        label = entry.label or entry.key
        text = entry.text if entry.text is not None else (entry.latex or "")
        c.out(f"  {label:<6} {text}")
    if result.findings and c.verbose:
        c.out(c.style(f"  {len(result.findings)} engine message(s):", "muted"))
        for f in result.findings:
            where = f" ({f.key})" if f.key else ""
            c.out(c.style(f"    {f.code}{where}", "muted"))
    elif result.findings:
        c.out(c.style(f"  {len(result.findings)} engine message(s); --verbose lists them", "muted"))


def _print_comparisons(c: Console, report: Report) -> None:
    comparisons = report.result.style_comparisons
    if not comparisons:
        return
    differing = [x for x in comparisons if any(op.op != "equal" for op in x.ops)]
    same = len(comparisons) - len(differing)
    c.out("")
    c.out(
        c.style("Comparison with the manuscript", "heading")
        + c.style(f"  {same} of {len(comparisons)} entries match exactly", "muted")
    )
    shown = differing if c.verbose else differing[:_DIFFS_SHOWN]
    for x in shown:
        _print_comparison(c, x)
    if len(shown) < len(differing):
        c.out(
            c.style(
                f"  ... and {len(differing) - len(shown)} more (use --verbose or open the report)", "muted"
            )
        )


def _print_comparison(c: Console, x: StyleComparison) -> None:
    c.out(f"  {x.key or x.expected_record_id}  {c.style(f'similarity {x.token_ratio}', 'warning')}")
    ops = [op for op in x.ops if op.op != "equal"]
    for op in ops if c.verbose else ops[:_OPS_SHOWN]:
        if op.op == "replace":
            c.out(f"      style: {op.expected!r}  printed: {op.actual!r}")
        elif op.op == "delete":
            c.out(f"      missing in print: {op.expected!r}")
        else:
            c.out(f"      only in print: {op.actual!r}")
    if not c.verbose and len(ops) > _OPS_SHOWN:
        c.out(c.style(f"      ... {len(ops) - _OPS_SHOWN} more difference(s)", "muted"))


@command
def render(
    inputs: Annotated[
        list[str] | None,
        typer.Argument(
            help="The .bib file, plus optional .tex/.aux files.", metavar="BIB...", show_default=False
        ),
    ] = None,
    style: Annotated[
        str | None,
        typer.Option(
            "--style",
            help="BibTeX style name (plain, IEEEtran), csl:<id> (csl:ieee), or a .bst/.csl file.",
            metavar="STYLE",
            show_default=False,
        ),
    ] = None,
    compare: Annotated[
        list[str] | None,
        typer.Option(
            "--compare",
            help="The PDF or .bbl file whose printed reference list is compared with the rendering.",
            metavar="PDF|BBL",
            show_default=False,
        ),
    ] = None,
    require_engine: Annotated[
        bool,
        typer.Option(
            "--require-engine",
            help="Fail (exit status 4) when the style engine or sandbox is unavailable.",
        ),
    ] = False,
    allow_unsandboxed_styles: Annotated[
        bool, typer.Option("--allow-unsandboxed-styles", help=ALLOW_UNSANDBOXED_HELP)
    ] = False,
    *,
    g: GlobalOptions,
) -> None:
    """Render a .bib file in a citation style and compare it with the manuscript."""
    flags: dict[str, Any] = {}
    if require_engine:
        flags["style.require_engine"] = True
    if allow_unsandboxed_styles:
        flags[ALLOW_UNSANDBOXED_KEY] = True
    for path in compare or ():
        if Path(path).suffix.lower() not in (".pdf", ".bbl"):
            raise UsageError(f"--compare {path}: give the PDF or the .bbl file of the manuscript")
    local = g if (g.replay or g.offline) else updated(g, offline=True)
    prepared = prepare_run(
        "render",
        (*(inputs or ()), *(compare or ())),
        local,
        flag_values=flags,
        path_flags=lambda root, cwd: style_flags(style, root, cwd),
    )
    result = run_and_report(prepared, progress="Rendering the bibliography in the sandbox...")
    report = result.outcome.report
    if not bib_exports.bibliography_inputs(report):
        raise UsageError(
            "render needs a .bib file: name the bibliography (e.g. citeproof render refs.bib --style plain)"
        )
    renders = report.result.renders
    if not renders:
        raise UsageError(
            "no citation style: give --style (e.g. --style plain or --style csl:ieee), or add the .tex or "
            ".aux file that names the \\bibliographystyle"
        )
    result = report_files(
        result,
        prepared.config,
        plugins=prepared.env.plugins,
        write=not prepared.request.options.dry_run,
        explicit_formats=prepared.explicit_formats,
    )
    c = prepared.console
    for r in renders:
        _print_render(c, r)
    _print_comparisons(c, report)
    style_issues = [
        i
        for i in report.result.issues
        if i.rule_id.startswith("CP-STYLE-") and i.severity is not Severity.OFF and not i.suppressions
    ]
    c.out("")
    if style_issues:
        c.out(f"  {'Findings':<10} {len(style_issues)} style finding(s) (details in the report)")
    if any(r.status is RenderStatus.UNAVAILABLE for r in renders):
        hints = engine_hints(tool_rows(), prepared.config.sandbox.allow_unisolated)
        if not hints:
            hints = [
                "Check the style name: .bst styles are looked up with kpsewhich (e.g. plain, IEEEtran), "
                "CSL styles are given as csl:<id> (e.g. csl:ieee) or as a .csl file."
            ]
        for hint in [*hints, "'citeproof engines' shows what is available."]:
            c.note(hint)
    if result.written:
        c.out(f"  {'Reports':<10} {written_line(result.written, result.output_dir, prepared.cwd)}")
    elif prepared.request.options.dry_run:
        c.out(f"  {'Reports':<10} none written (--dry-run)")


def register(app: typer.Typer) -> None:
    app.command("render", help=RENDER_HELP, no_args_is_help=True)(render)
