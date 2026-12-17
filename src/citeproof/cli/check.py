"""``citeproof check``: the full analysis (verification, duplicates, consistency, style, rules,
corrections, statistics) and every requested report.

The CI gate (``--fail-on``, default ``ci.fail_on`` = ``error``) fails the command with exit 1
when a new, unsuppressed finding reaches the threshold, or when a finding rose in severity
compared with the ``--baseline``. ``--write-baseline`` stores the run's findings as a baseline
file for later runs.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any, Final

import typer

from citeproof.adapters.fs.outputs import OutputDir
from citeproof.cli.common import (
    GlobalOptions,
    PreparedRun,
    command,
    prepare_run,
    print_summary,
    run_and_report,
)
from citeproof.errors import InputError, UsageError
from citeproof.model.enums import Severity
from citeproof.pipeline.attention import gate_line
from citeproof.pipeline.service_impl import RunResult, baseline_bytes

__all__ = [
    "ALLOW_UNSANDBOXED_HELP",
    "ALLOW_UNSANDBOXED_KEY",
    "CHECK_HELP",
    "check",
    "finish_gated_run",
    "register",
    "style_flags",
]

#: The setting behind ``--allow-unsandboxed-styles``.
ALLOW_UNSANDBOXED_KEY: Final = "sandbox.allow_unsandboxed_styles"
#: Help text of ``--allow-unsandboxed-styles`` (``check`` and ``render``).
ALLOW_UNSANDBOXED_HELP: Final = (
    "Also run a .bst file of your own and the citeproc-py fallback when this computer has no OS "
    "sandbox for style engines (Windows, or Linux without bubblewrap). They then run with resource "
    "limits only. Official styles always run. Same as sandbox.allow_unsandboxed_styles = true."
)

CHECK_HELP: Final = """Check references, citations and style, and write the reports.

INPUTS are .bib, .tex, .aux, .bcf, .bbl or .pdf files, or folders that contain them. A .tex
file given alone brings in the bibliography it names (\\bibliography or \\addbibresource) or
its .bbl file.

\b
Examples:
  citeproof check refs.bib
  citeproof check paper.tex
  citeproof check paper-folder/ --format html,csv
  citeproof check refs.bib --offline

\b
In CI, run from the repository root so that SARIF paths are relative to it
(a folder with .git, citeproof.toml or .citeproof is taken as the project folder;
otherwise give --project-root .):
  citeproof check paper/refs.bib paper/main.tex --project-root . --format sarif \\
      --fail-on error --fail-on-unchecked --baseline .citeproof/baseline.json
  citeproof check paper/refs.bib --write-baseline .citeproof/baseline.json

Exit status 1 means a finding at or above --fail-on, a regression against the baseline, or
(with --fail-on-unchecked) a reference that could not be checked against the registries.
"""


def style_flags(style: str | None, root: Path, cwd: Path) -> dict[str, Any]:
    """``--style`` as configuration: a ``.bst``/``.csl`` file path, or a style name."""
    if style is None:
        return {}
    candidate = Path(style)
    if candidate.suffix.lower() in (".bst", ".csl"):
        path = candidate if candidate.is_absolute() else cwd / candidate
        if not path.is_file():
            raise InputError(f"style file {style} does not exist")
        try:
            rel = path.resolve().relative_to(root)
        except ValueError:
            raise InputError(
                f"style file {style} lies outside the project folder {root}: copy it there"
            ) from None
        return {"style.file": rel.as_posix()}
    return {"style.style": style}


def _project_relative(path: Path, cwd: Path, root: Path, option: str) -> str:
    full = path if path.is_absolute() else cwd / path
    try:
        return full.resolve().relative_to(root).as_posix()
    except ValueError:
        raise UsageError(f"{option} {path} lies outside the project folder {root}") from None


def _write_baseline(prepared: PreparedRun, result: RunResult, target: Path) -> Path:
    full = target if target.is_absolute() else prepared.cwd / target
    full = full.resolve()
    return OutputDir(full.parent).write_bytes(full.name, baseline_bytes(result.outcome))


def finish_gated_run(
    prepared: PreparedRun,
    result: RunResult,
    *,
    write_baseline: Path | None = None,
    fail_on_unchecked: bool = False,
) -> None:
    """Print the summary, write the baseline when asked, and apply the CI gate (exit 1).

    Writing a baseline accepts the run's findings, so that run passes the severity gate.
    With ``fail_on_unchecked`` a run in which some reference could not be checked against the
    registries (offline, unreachable or rate-limited registries) fails too.
    """
    extra: list[str] = []
    if write_baseline is not None:
        written = _write_baseline(prepared, result, write_baseline)
        extra.append(f"{'Baseline':<11} written to {written}")
    gate = gate_line(
        result,
        prepared.config,
        wrote_baseline=write_baseline is not None,
        fail_on_unchecked=fail_on_unchecked,
    )
    line, failed, tone = gate.text, gate.failed, gate.tone
    nothing_read = not line
    print_summary(prepared, result, gate_line=line, gate_failed=failed, gate_tone=tone, extra_lines=extra)
    if nothing_read:
        names = ", ".join(a.path for a in result.outcome.manifest.inputs) or "the inputs"
        raise InputError(
            f"no references could be read from {names}",
            hint="Give a PDF with a text layer (not a scan), or fix the bibliography file named above; "
            "'citeproof extract FILE' shows what is read from a file.",
        )
    if failed:
        if prepared.console.quiet:
            prepared.console.plain_err(f"citeproof: {line}")
        raise typer.Exit(1)


@command
def check(
    inputs: Annotated[
        list[str] | None,
        typer.Argument(help="Files or folders to check.", metavar="INPUTS...", show_default=False),
    ] = None,
    fail_on: Annotated[
        str | None,
        typer.Option(
            "--fail-on",
            help="Exit with status 1 when a new finding has this severity or higher: error, warning, info "
            "or off (default: error).",
            metavar="SEVERITY",
            show_default=False,
        ),
    ] = None,
    baseline: Annotated[
        Path | None,
        typer.Option(
            "--baseline",
            help="Compare with this baseline file; only new findings and regressions fail the run.",
            metavar="FILE",
            show_default=False,
        ),
    ] = None,
    write_baseline: Annotated[
        Path | None,
        typer.Option(
            "--write-baseline",
            help="Store this run's findings as a baseline file.",
            metavar="FILE",
            show_default=False,
        ),
    ] = None,
    self_check: Annotated[
        bool,
        typer.Option(
            "--self-check", help="Replay the run's own snapshot and confirm the result is identical."
        ),
    ] = False,
    fail_on_unchecked: Annotated[
        bool,
        typer.Option(
            "--fail-on-unchecked",
            help="Also exit with status 1 when a reference could not be checked against the registries "
            "(offline, or registries unreachable). Recommended in CI.",
        ),
    ] = False,
    style: Annotated[
        str | None,
        typer.Option(
            "--style",
            help="Citation style to check against: a .bst name (plain, IEEEtran), csl:<id>, "
            "or a .bst/.csl file.",
            metavar="STYLE",
            show_default=False,
        ),
    ] = None,
    allow_unsandboxed_styles: Annotated[
        bool, typer.Option("--allow-unsandboxed-styles", help=ALLOW_UNSANDBOXED_HELP)
    ] = False,
    *,
    g: GlobalOptions,
) -> None:
    """Check references, citations and style, and write the reports."""
    run_check(
        "check",
        tuple(inputs or ()),
        g,
        fail_on=fail_on,
        baseline=baseline,
        write_baseline=write_baseline,
        self_check=self_check,
        style=style,
        fail_on_unchecked=fail_on_unchecked,
        allow_unsandboxed_styles=allow_unsandboxed_styles,
    )


def run_check(
    command_name: str,
    inputs: tuple[str, ...],
    g: GlobalOptions,
    *,
    fail_on: str | None = None,
    baseline: Path | None = None,
    write_baseline: Path | None = None,
    self_check: bool = False,
    style: str | None = None,
    fail_on_unchecked: bool = False,
    allow_unsandboxed_styles: bool = False,
) -> None:
    """The ``check`` command (also behind ``replay``)."""
    if write_baseline is not None and g.dry_run:
        raise UsageError("--write-baseline writes a file: it cannot be combined with --dry-run")
    flags: dict[str, Any] = {}
    if fail_on is not None:
        value = fail_on.strip().lower()
        if value not in {s.value for s in Severity}:
            raise UsageError(f"--fail-on {fail_on}: use error, warning, info or off")
        flags["ci.fail_on"] = value
    if allow_unsandboxed_styles:
        flags[ALLOW_UNSANDBOXED_KEY] = True

    def path_flags(root: Path, cwd: Path) -> dict[str, Any]:
        extra = style_flags(style, root, cwd)
        if baseline is not None:
            full = baseline if baseline.is_absolute() else cwd / baseline
            if not full.is_file():
                raise InputError(
                    f"baseline file {baseline} does not exist: create it with --write-baseline {baseline}"
                )
            extra["rules.baseline_file"] = _project_relative(baseline, cwd, root, "--baseline")
        return extra

    prepared = prepare_run(
        command_name,
        inputs,
        g,
        flag_values=flags,
        self_check=self_check,
        path_flags=path_flags,
        require_bibliography=True,
    )
    result = run_and_report(prepared)
    finish_gated_run(prepared, result, write_baseline=write_baseline, fail_on_unchecked=fail_on_unchecked)


def register(app: typer.Typer) -> None:
    app.command("check", help=CHECK_HELP, no_args_is_help=True)(check)
