"""``citeproof metrics list | show``: the definitions of the statistics CiteProof computes.

Every metric is defined formally (docs/STATISTICS.md): what is counted (numerator ``A``), out
of what (denominator ``B``), which subjects it applies to, how missing data is treated, and
for which populations it is computed (the original entries, and the unique publications after
duplicates are merged). ``citeproof stats`` computes the values for a project.
"""

from __future__ import annotations

import textwrap
from typing import Annotated, Final

import typer

from citeproof.cli.common import Console, GlobalOptions, command
from citeproof.cli.config import print_table
from citeproof.errors import UsageError
from citeproof.model.base import canonical_dumps
from citeproof.model.metrics import MetricDefinition
from citeproof.pipeline.stages.stats import load_metric_definitions

__all__ = ["METRICS_HELP", "POPULATION_LABEL", "find_metric", "register"]

METRICS_HELP: Final = """List and explain the metrics computed by 'citeproof stats' and 'citeproof check'.

\b
Examples:
  citeproof metrics list
  citeproof metrics show verified_ratio
"""

#: Short names of the two populations every metric may be computed over.
POPULATION_LABEL: Final[dict[str, str]] = {
    "original_entries": "entries",
    "unique_publications": "publications",
}


def find_metric(key: str) -> MetricDefinition:
    """The definition of metric ``key`` (a usage error naming close keys when unknown)."""
    wanted = key.strip().lower()
    defs = load_metric_definitions()
    for d in defs:
        if d.key == wanted:
            return d
    close = [d.key for d in defs if wanted and (wanted in d.key or d.key.startswith(wanted[:4]))]
    hint = f" (did you mean: {', '.join(close[:5])})" if close else ""
    raise UsageError(f"there is no metric {key!r}{hint}; 'citeproof metrics list' lists them")


@command
def list_(
    as_json: Annotated[bool, typer.Option("--json", help="Print the definitions as JSON.")] = False,
    *,
    g: GlobalOptions,
) -> None:
    """List every metric with its kind, unit and populations."""
    defs = load_metric_definitions()
    if as_json:
        payload = [d.model_dump(mode="json") for d in defs]
        typer.echo(canonical_dumps(payload).decode("utf-8"), nl=False)
        return
    c = Console.for_options(g)
    rows = [
        [d.key, d.kind, d.unit.value, ", ".join(POPULATION_LABEL[p.value] for p in d.populations), d.name]
        for d in defs
    ]
    print_table(c, ["KEY", "KIND", "UNIT", "POPULATIONS", "NAME"], rows)
    c.out(c.style(f"{len(defs)} metrics; 'citeproof metrics show KEY' explains one.", "muted"))


def _wrapped(label: str, text: str, width: int, indent: int) -> list[str]:
    body = textwrap.wrap(" ".join(text.split()), width=max(width - indent, 40)) or [""]
    pad = " " * indent
    return [f"{label:<{indent}}{body[0]}", *[f"{pad}{line}" for line in body[1:]]]


@command
def show(
    key: Annotated[str, typer.Argument(help="Metric key, e.g. verified_ratio.", metavar="KEY")],
    as_json: Annotated[bool, typer.Option("--json", help="Print the definition as JSON.")] = False,
    *,
    g: GlobalOptions,
) -> None:
    """Explain one metric: what is counted, out of what, and how missing data is treated."""
    d = find_metric(key)
    if as_json:
        typer.echo(canonical_dumps(d.model_dump(mode="json")).decode("utf-8"), nl=False)
        return
    c = Console.for_options(g)
    c.out(c.style(f"{d.key}  {d.name}", "heading") + c.style(f"  (version {d.version})", "muted"))
    width, indent = 96, 15
    lines: list[str] = []
    lines += _wrapped("Definition", d.definition, width, indent)
    lines += _wrapped("Function", d.measurement_function, width, indent)
    lines += _wrapped(f"Numerator {d.numerator.id}", d.numerator.description, width, indent)
    if d.denominator is not None:
        lines += _wrapped(f"Denominator {d.denominator.id}", d.denominator.description, width, indent)
    lines += _wrapped("Applies to", d.applicability, width, indent)
    lines += _wrapped("Missing data", d.missing_data_policy, width, indent)
    lines += _wrapped("Evidence", d.evidence_dependency, width, indent)
    lines += _wrapped("Kind", f"{d.kind}, counted per {d.unit.value}", width, indent)
    lines += _wrapped(
        "Populations",
        ", ".join(f"{p.value} ({POPULATION_LABEL[p.value]})" for p in d.populations),
        width,
        indent,
    )
    if d.stratified_by:
        lines += _wrapped("Strata", " / ".join(d.stratified_by), width, indent)
    for line in lines:
        c.out(line.rstrip())


def register(app: typer.Typer) -> None:
    sub = typer.Typer(
        name="metrics",
        help=METRICS_HELP,
        no_args_is_help=True,
        add_completion=False,
        rich_markup_mode=None,
        context_settings={"help_option_names": ["-h", "--help"], "max_content_width": 100},
    )
    sub.command("list", help="List every metric with its kind, unit and populations.")(list_)
    sub.command("show", help="Explain one metric (numerator, denominator, applicability, missing data).")(
        show
    )
    app.add_typer(sub, name="metrics")
