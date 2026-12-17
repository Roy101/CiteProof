"""``citeproof baseline create | show | compare``: accept today's findings so CI fails only on new ones.

* ``baseline create INPUTS...`` runs the full check and stores every current, unsuppressed
  finding in a baseline file (default ``.citeproof/baseline.json`` in the project folder). The
  file is canonical JSON without timestamps, so it can be committed. The baseline is also
  recorded in the project state, and the snapshot of the run is pinned so that ``cache prune``
  keeps it.
* ``baseline show [FILE]`` summarises a baseline file; ``--verbose`` lists every entry.
* ``baseline compare INPUTS...`` runs the check against the baseline and lists what is new,
  unchanged, updated and gone. Like ``check --baseline``, it exits with status 1 when a new
  finding reaches ``--fail-on`` or a finding became more severe.

Findings are matched by content fingerprints, never by line numbers, so editing other entries
does not turn accepted findings into new ones.
"""

from __future__ import annotations

import contextlib
import os
from collections import Counter
from pathlib import Path
from typing import Annotated, Any, Final

import typer

from citeproof.adapters.fs.outputs import OutputDir
from citeproof.adapters.storage.evidence_store import EvidenceStore
from citeproof.cli.common import Console, GlobalOptions, PreparedRun, command, prepare_run, run_and_report
from citeproof.cli.config import admin_root, print_table, project_store, user_store
from citeproof.errors import InputError, IntegrityError, UsageError
from citeproof.model.enums import BaselineState, Severity
from citeproof.model.issue import Issue, issue_sort_key
from citeproof.pipeline.admin import baseline_from_report, read_baseline
from citeproof.pipeline.service_impl import RunResult, evaluate_run_gate, parse_run_id

__all__ = ["BASELINE_HELP", "DEFAULT_BASELINE", "register"]

#: Where a baseline goes when no file is named (relative to the project folder).
DEFAULT_BASELINE: Final = ".citeproof/baseline.json"

BASELINE_HELP: Final = """Accept the current findings so that CI fails only on new ones.

\b
Examples:
  citeproof baseline create refs.bib main.tex
  citeproof baseline show
  citeproof baseline compare refs.bib main.tex
  citeproof check refs.bib main.tex --fail-on error --baseline .citeproof/baseline.json
"""

_FILE_OPT = Annotated[
    Path | None,
    typer.Option(
        "--file",
        "-f",
        help=f"Baseline file (default: {DEFAULT_BASELINE} in the project folder).",
        metavar="FILE",
        show_default=False,
    ),
]
_INPUTS = Annotated[
    list[str] | None,
    typer.Argument(help="Files or folders to check.", metavar="INPUTS...", show_default=False),
]
_TONE: Final = {"error": "error", "warning": "warning", "info": "info"}
_SEV_WORD: Final = {Severity.ERROR: "error", Severity.WARNING: "warning", Severity.INFO: "note"}


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'s' if n != 1 else ''}"


def _severity_counts(severities: list[Severity]) -> str:
    counts = Counter(severities)
    return ", ".join(
        _plural(counts.get(s, 0), _SEV_WORD[s]) for s in (Severity.ERROR, Severity.WARNING, Severity.INFO)
    )


def _resolve(path: Path, base: Path) -> Path:
    expanded = Path(os.path.expanduser(os.fspath(path)))
    return (expanded if expanded.is_absolute() else base / expanded).resolve()


def _rel(path: Path, cwd: Path) -> str:
    try:
        rel = os.path.relpath(path, cwd)
    except ValueError:  # another drive on Windows
        return str(path)
    return str(path) if rel.startswith(".." + os.sep + "..") else rel


def _no_reports(g: GlobalOptions) -> dict[str, Any]:
    """Report files only when --format asks for them."""
    return {} if g.formats else {"report.formats": []}


@command
def create(
    inputs: _INPUTS = None,
    file: _FILE_OPT = None,
    *,
    g: GlobalOptions,
) -> None:
    """Run the check and store every current finding as accepted."""
    if g.dry_run:
        raise UsageError("baseline create writes the baseline file: it cannot be combined with --dry-run")
    prepared = prepare_run("check", tuple(inputs or ()), g, flag_values=_no_reports(g))
    root = prepared.request.project_root
    target = _resolve(file, prepared.cwd) if file is not None else root / DEFAULT_BASELINE
    result = run_and_report(prepared)
    data = baseline_from_report(result.outcome.report)
    written = OutputDir(target.parent).write_bytes(target.name, data)
    _record(prepared, result, data)
    c = prepared.console
    entries = read_baseline(data, source=target.name).entries
    c.out(f"Baseline written to {_rel(written, prepared.cwd)}: {_plural(len(entries), 'finding')} accepted")
    c.out(f"  ({_severity_counts([e.severity for e in entries])}).")
    rel_to_root = target.relative_to(root).as_posix() if target.is_relative_to(root) else str(target)
    inputs_text = " ".join(prepared.request.paths) if len(prepared.request.paths) <= 4 else "INPUTS"
    c.out(
        c.style(
            f"Commit it and run: citeproof check {inputs_text} --fail-on error --baseline {rel_to_root}",
            "muted",
        )
    )


def _record(prepared: PreparedRun, result: RunResult, data: bytes) -> None:
    """Mirror the baseline into the project state and pin the run's snapshot."""
    if result.run_id is None:
        return
    _, number = parse_run_id(result.run_id)
    with project_store(prepared.request.project_root, create=True) as store:
        assert store is not None
        store.save_baseline(data, run_id=number)
    if prepared.request.options.no_store:
        return
    with user_store(create=False) as conn:
        if conn is None:
            return
        # the snapshot of a replayed bundle is not in the user store
        with contextlib.suppress(IntegrityError):
            EvidenceStore(conn).set_pinned(result.outcome.manifest.snapshot_id)


@command
def show(
    file: Annotated[
        Path | None,
        typer.Argument(
            help=f"Baseline file (default: {DEFAULT_BASELINE} in the project folder).",
            metavar="[FILE]",
            show_default=False,
        ),
    ] = None,
    *,
    g: GlobalOptions,
) -> None:
    """Summarise a baseline file (--verbose lists every entry)."""
    root = admin_root(g)
    cwd = Path.cwd()
    path = _resolve(file, cwd) if file is not None else root / DEFAULT_BASELINE
    if not path.is_file():
        raise InputError(
            f"baseline file {_rel(path, cwd)} does not exist: "
            "create it with 'citeproof baseline create INPUTS'"
        )
    baseline = read_baseline(path.read_bytes(), source=_rel(path, cwd))
    c = Console.for_options(g)
    entries = baseline.entries
    c.out(c.style(f"Baseline {_rel(path, cwd)}", "heading"))
    c.out(
        f"  {_plural(len(entries), 'accepted finding')} ({_severity_counts([e.severity for e in entries])})"
    )
    c.out(
        f"  written by CiteProof {baseline.tool or 'unknown'}, "
        f"rules {(baseline.rules_sha256 or 'unknown')[:12]}"
    )
    if not entries:
        return
    c.out("")
    if c.verbose:
        rows = [
            [e.severity.value, e.rule_id, e.key or "-", e.field or "-", e.fingerprints.identity[:12]]
            for e in sorted(entries, key=lambda e: (-e.severity.rank, e.rule_id, e.key or "", e.field or ""))
        ]
        print_table(c, ["SEVERITY", "RULE", "KEY", "FIELD", "IDENTITY"], rows)
        return
    per_rule = Counter((e.rule_id, e.severity) for e in entries)
    rows = [
        [rule, sev.value, str(n)]
        for (rule, sev), n in sorted(per_rule.items(), key=lambda kv: (-kv[0][1].rank, kv[0][0]))
    ]
    print_table(c, ["RULE", "SEVERITY", "COUNT"], rows, right=[2])
    c.out(c.style("--verbose lists every entry.", "muted"))


def _issue_line(i: Issue) -> list[str]:
    return [i.severity.value, i.rule_id, i.key or "-", i.message]


@command
def compare(
    inputs: _INPUTS = None,
    file: _FILE_OPT = None,
    fail_on: Annotated[
        str | None,
        typer.Option(
            "--fail-on",
            help="Exit with status 1 when a new finding has this severity or higher (default: error).",
            metavar="SEVERITY",
            show_default=False,
        ),
    ] = None,
    *,
    g: GlobalOptions,
) -> None:
    """Run the check against the baseline: list new, updated and resolved findings."""
    flags: dict[str, Any] = _no_reports(g)
    if fail_on is not None:
        value = fail_on.strip().lower()
        if value not in {s.value for s in Severity}:
            raise UsageError(f"--fail-on {fail_on}: use error, warning, info or off")
        flags["ci.fail_on"] = value

    def path_flags(root: Path, cwd: Path) -> dict[str, Any]:
        target = _resolve(file, cwd) if file is not None else root / DEFAULT_BASELINE
        if not target.is_file():
            raise InputError(
                f"baseline file {_rel(target, cwd)} does not exist: create it with "
                "'citeproof baseline create INPUTS'"
            )
        if not target.is_relative_to(root):
            raise UsageError(f"the baseline file must lie inside the project folder {root}")
        return {"rules.baseline_file": target.relative_to(root).as_posix()}

    prepared = prepare_run("check", tuple(inputs or ()), g, flag_values=flags, path_flags=path_flags)
    result = run_and_report(prepared)
    issues = result.outcome.result.issues
    states = Counter(i.baseline_state for i in issues if i.baseline_state is not None)
    c = prepared.console
    c.out(c.style("Compared with the baseline", "heading"))
    for state, label in (
        (BaselineState.NEW, "new"),
        (BaselineState.UPDATED, "changed"),
        (BaselineState.UNCHANGED, "unchanged"),
        (BaselineState.ABSENT, "resolved"),
    ):
        c.out(f"  {label:<10} {states.get(state, 0):>5}")
    active = [
        i
        for i in sorted(issues, key=lambda i: (-i.severity.rank, issue_sort_key(i)))
        if i.severity is not Severity.OFF
        and not any(s.status.value == "accepted" for s in i.suppressions or ())
    ]
    new = [i for i in active if i.baseline_state is BaselineState.NEW]
    changed = [i for i in active if i.baseline_state is BaselineState.UPDATED]
    gone = [i for i in sorted(issues, key=issue_sort_key) if i.baseline_state is BaselineState.ABSENT]
    for title, items in (("New findings", new), ("Changed findings", changed)):
        if items:
            c.out("")
            c.out(c.style(f"{title} ({len(items)})", "heading"))
            for row in items if c.verbose else items[:20]:
                sev, rule, key, message = _issue_line(row)
                c.out(f"  {c.style(f'{sev:<7}', _TONE.get(sev, 'info'))} {rule:<12} {key:<24} {message}")
            if len(items) > 20 and not c.verbose:
                c.out(c.style(f"  ... and {len(items) - 20} more (--verbose lists them)", "muted"))
    if gone and c.verbose:
        c.out("")
        c.out(c.style(f"Resolved ({len(gone)})", "heading"))
        for i in gone:
            c.out(f"  {i.rule_id:<12} {i.key or '-'}")
    decision = evaluate_run_gate(result.outcome, prepared.config)
    threshold = prepared.config.ci.fail_on
    c.out("")
    if decision.failed:
        reasons = []
        if decision.failing:
            n = len(decision.failing)
            reasons.append(f"{n} new finding{'s' if n != 1 else ''} at or above '{threshold.value}'")
        if decision.regressions:
            n = len(decision.regressions)
            reasons.append(f"{n} finding{'s' if n != 1 else ''} more severe than in the baseline")
        line = "Failed: " + " and ".join(reasons) + " (exit status 1)."
        c.out(c.style(line, "error"))
        if c.quiet:
            c.plain_err(f"citeproof: {line}")
        raise typer.Exit(1)
    c.out(c.style(f"Passed: no new finding at or above '{threshold.value}'.", "verified"))


def register(app: typer.Typer) -> None:
    sub = typer.Typer(
        name="baseline",
        help=BASELINE_HELP,
        no_args_is_help=True,
        add_completion=False,
        rich_markup_mode=None,
        context_settings={"help_option_names": ["-h", "--help"], "max_content_width": 100},
    )
    sub.command(
        "create",
        help="Run the check and store every current finding in a baseline file.",
        no_args_is_help=True,
    )(create)
    sub.command("show", help="Summarise a baseline file (--verbose lists every entry).")(show)
    sub.command(
        "compare",
        help="Run the check against the baseline and list new, changed and resolved findings.",
        no_args_is_help=True,
    )(compare)
    app.add_typer(sub, name="baseline")
