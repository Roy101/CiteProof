"""``citeproof stats``: metric values over the original entries and the unique publications.

The command runs the analysis of ``check`` (verification, duplicates, consistency, style and
rules) and prints the statistics of docs/STATISTICS.md. Each metric is computed for up to two
populations: the bibliography entries as written, and the unique publications left after
duplicate entries are merged. Ratios are exact (``numerator / denominator``); subjects whose
value is unknown are counted separately and never as a failure.

No report files are written unless ``--format`` asks for them. ``--json`` prints the metric
values as canonical JSON (byte-identical for the same inputs, configuration and snapshot).
"""

from __future__ import annotations

import shutil
from decimal import Decimal
from typing import Annotated, Final

import typer

from citeproof.cli.common import GlobalOptions, command, prepare_run, run_and_report
from citeproof.cli.config import print_table
from citeproof.cli.metrics import POPULATION_LABEL, find_metric
from citeproof.errors import UsageError
from citeproof.model.base import canonical_dumps
from citeproof.model.enums import Population
from citeproof.model.metrics import MetricDefinition, MetricValue
from citeproof.pipeline.service_impl import report_files
from citeproof.pipeline.stages.stats import load_metric_definitions

__all__ = ["STATS_HELP", "format_value", "register", "stats"]

STATS_HELP: Final = """Compute bibliography statistics for the original entries and the unique publications.

INPUTS are .bib, .tex, .aux, .bcf, .bbl or .pdf files, or folders that contain them.
'citeproof metrics list' lists the metrics and 'citeproof metrics show KEY' explains one.

\b
Examples:
  citeproof stats refs.bib
  citeproof stats paper.tex refs.bib --metric verified_ratio --metric year_distribution
  citeproof stats refs.bib --offline --json
"""

_POPULATIONS: Final[dict[str, tuple[Population, ...]]] = {
    "both": (Population.ORIGINAL_ENTRIES, Population.UNIQUE_PUBLICATIONS),
    "entries": (Population.ORIGINAL_ENTRIES,),
    "publications": (Population.UNIQUE_PUBLICATIONS,),
}
#: Distribution buckets shown in the compact table before "+N more".
_BUCKETS: Final = 4


def _bucket_key(item: tuple[str, int]) -> tuple[int, str]:
    return (-item[1], item[0])


def format_value(value: MetricValue, *, full: bool = False) -> str:
    """One metric value as short text: ``50.0% (1 of 2)``, ``12``, ``2019: 3, 2020: 1``."""
    unknown = f", {value.excluded_unknown} unknown" if value.excluded_unknown else ""
    if value.kind == "ratio":
        if value.value is None:
            return f"n/a (none applicable{unknown})"
        pct = (Decimal(value.value) * 100).quantize(Decimal("0.1"))
        return f"{pct}% ({value.numerator} of {value.denominator}{unknown})"
    if value.kind == "count":
        return f"{value.numerator}" + (
            f" ({value.excluded_unknown} unknown)" if value.excluded_unknown else ""
        )
    items = sorted(value.breakdown.items(), key=_bucket_key)
    if not items:
        return "none" + (f" ({value.excluded_unknown} unknown)" if value.excluded_unknown else "")
    shown = items if full else items[:_BUCKETS]
    text = ", ".join(f"{k}: {n}" for k, n in shown)
    if len(items) > len(shown):
        text += f" (+{len(items) - len(shown)} more)"
    if value.excluded_unknown:
        text += f" ({value.excluded_unknown} unknown)"
    return text


def _cut(text: str, width: int) -> str:
    return text if len(text) <= width else text[: max(width - 3, 1)].rstrip(", ") + "..."


def fit_rows(rows: list[list[str]], columns: int) -> list[list[str]]:
    """Shorten the value cells so that each table line fits ``columns`` characters (the full
    values are in --verbose, --metric KEY and the reports)."""
    if not rows:
        return rows
    label_width = max(len(r[0]) for r in rows)
    n = len(rows[0]) - 1
    if n <= 0:
        return rows
    room = max((columns - 1 - label_width - 2 * n) // n, 16)
    return [[r[0], *(_cut(cell, room) for cell in r[1:])] for r in rows]


@command
def stats(
    inputs: Annotated[
        list[str] | None,
        typer.Argument(help="Files or folders to analyse.", metavar="INPUTS...", show_default=False),
    ] = None,
    metric: Annotated[
        list[str] | None,
        typer.Option(
            "--metric",
            help="Only this metric (repeatable); its strata and every bucket are shown.",
            metavar="KEY",
            show_default=False,
        ),
    ] = None,
    population: Annotated[
        str,
        typer.Option(
            "--population",
            help="entries (as written), publications (duplicates merged) or both.",
            metavar="WHICH",
        ),
    ] = "both",
    as_json: Annotated[
        bool, typer.Option("--json", help="Print the metric values as canonical JSON.")
    ] = False,
    *,
    g: GlobalOptions,
) -> None:
    """Compute bibliography statistics for the original entries and the unique publications."""
    pops = _POPULATIONS.get(population.strip().lower())
    if pops is None:
        raise UsageError(f"--population {population}: use entries, publications or both")
    wanted: list[MetricDefinition] = (
        [find_metric(k) for k in metric] if metric else list(load_metric_definitions())
    )
    keys = {d.key for d in wanted}
    prepared = prepare_run("stats", tuple(inputs or ()), g)
    result = run_and_report(prepared)
    if prepared.explicit_formats:
        result = report_files(
            result,
            prepared.config,
            plugins=prepared.env.plugins,
            write=not prepared.request.options.dry_run,
            explicit_formats=prepared.explicit_formats,
        )
    values = [v for v in result.outcome.result.metrics if v.key in keys and v.population in pops]
    if as_json:
        typer.echo(canonical_dumps([v.model_dump(mode="json") for v in values]).decode("utf-8"), nl=False)
        return
    c = prepared.console
    manifest = result.outcome.manifest
    n_refs = len(result.outcome.result.records)
    c.out(
        c.style("Statistics", "heading")
        + c.style(
            f"  {n_refs} reference{'s' if n_refs != 1 else ''}, "
            f"as of {manifest.as_of_date}, {manifest.mode.value}",
            "muted",
        )
    )
    detailed = bool(metric) or c.verbose
    by_key: dict[tuple[str, str, str], MetricValue] = {
        (v.key, v.population.value, v.stratum): v for v in values
    }
    headers = ["METRIC", *[POPULATION_LABEL[p.value].upper() for p in pops]]
    rows: list[list[str]] = []
    for d in sorted(wanted, key=lambda x: x.key):
        strata = sorted({s for (k, _p, s) in by_key if k == d.key})
        if not strata:
            continue
        for stratum in strata:
            if stratum and not detailed:
                continue
            label = d.key if not stratum else f"  {stratum}"
            cells = []
            for p in pops:
                v = by_key.get((d.key, p.value, stratum))
                cells.append("-" if v is None else format_value(v, full=detailed))
            rows.append([label, *cells])
    if rows and not detailed:
        rows = fit_rows(rows, shutil.get_terminal_size((100, 24)).columns)
    if rows:
        c.out("")
        print_table(c, headers, rows)
    else:
        c.out("No metric values (nothing applicable to these inputs).")
    c.out("")
    note = "Ratios are exact; unknown values are counted separately, never as failures."
    if not detailed:
        note += " --metric KEY or --verbose shows strata and every bucket in full."
    c.out(c.style(note, "muted"))
    if result.written:
        c.out(c.style(f"Reports written to {result.output_dir}", "muted"))


def register(app: typer.Typer) -> None:
    app.command("stats", help=STATS_HELP, no_args_is_help=True)(stats)
