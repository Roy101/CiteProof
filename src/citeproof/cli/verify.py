"""``citeproof verify``: identity resolution and verdicts only (no duplicates, style or
statistics).

``--providers`` limits the registries that are queried to some of the enabled ones; the DOI
registration agency check and local datasets stay on. The report files of the run are written
like those of ``check``, except corrected ``.bib`` copies and the diff, which need the full
analysis.
"""

from __future__ import annotations

from typing import Annotated, Any, Final

import typer

from citeproof.cli.check import finish_gated_run
from citeproof.cli.common import GlobalOptions, command, discover_plugins, prepare_run, run_and_report
from citeproof.config.models import CiteProofConfig
from citeproof.errors import UsageError
from citeproof.model.enums import Severity
from citeproof.pipeline.service_impl import provider_roles, report_files, restrict_providers

__all__ = ["VERIFY_HELP", "register", "verify"]

VERIFY_HELP: Final = """Verify each reference against the registries and grade it.

INPUTS are .bib, .tex, .aux, .bcf, .bbl or .pdf files, or folders that contain them, or a
reference list (.txt, .docx, .odt, or - for standard input).

\\b
Examples:
  citeproof verify refs.bib
  citeproof verify refs.bib --providers crossref,openalex
  citeproof verify refs.bib --replay snapshot.cpsnap --strict
"""


@command
def verify(
    inputs: Annotated[
        list[str] | None,
        typer.Argument(help="Files or folders to verify.", metavar="INPUTS...", show_default=False),
    ] = None,
    providers: Annotated[
        str | None,
        typer.Option(
            "--providers",
            help="Query only these enabled registries, comma-separated (e.g. crossref,openalex).",
            metavar="LIST",
            show_default=False,
        ),
    ] = None,
    fail_on: Annotated[
        str | None,
        typer.Option(
            "--fail-on",
            help="Exit with status 1 when a finding has this severity or higher: error, warning, info or "
            "off (default: error).",
            metavar="SEVERITY",
            show_default=False,
        ),
    ] = None,
    *,
    g: GlobalOptions,
) -> None:
    """Verify each reference against the registries and grade it."""
    flags: dict[str, Any] = {}
    if fail_on is not None:
        value = fail_on.strip().lower()
        if value not in {s.value for s in Severity}:
            raise UsageError(f"--fail-on {fail_on}: use error, warning, info or off")
        flags["ci.fail_on"] = value
    plugins = discover_plugins()
    roles = provider_roles(plugins)

    def configure(config: CiteProofConfig) -> dict[str, Any]:
        if providers is None:
            return {}
        return restrict_providers(config, providers.split(","), roles)

    prepared = prepare_run(
        "verify", tuple(inputs or ()), g, flag_values=flags, configure=configure, plugins=plugins
    )
    result = run_and_report(prepared)
    result = report_files(
        result,
        prepared.config,
        plugins=prepared.env.plugins,
        write=not prepared.request.options.dry_run,
        explicit_formats=prepared.explicit_formats,
    )
    finish_gated_run(prepared, result)


def register(app: typer.Typer) -> None:
    app.command("verify", help=VERIFY_HELP, no_args_is_help=True)(verify)
