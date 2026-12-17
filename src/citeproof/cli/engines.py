"""``citeproof engines``: which style engines and helper tools this machine has, and their versions.

Two groups are listed:

* the external tools CiteProof can call (bibtex, biber, kpsewhich, pandoc, bubblewrap,
  prlimit and the Python interpreter for the citeproc-py renderer), each probed by running it
  with ``--version``;
* the style engines a run would use with the current configuration: bibtex for ``.bst``
  styles (with the sandbox it runs in) and the CSL engines in their configured order.

A missing tool is shown as ``unavailable`` with the reason; nothing is ever substituted.
``--json`` prints the same information as JSON.
"""

from __future__ import annotations

import json
from typing import Annotated, Any, Final

import typer

from citeproof.adapters.sandbox.host import host_os
from citeproof.adapters.sandbox.probe import probe_all
from citeproof.cli.common import Console, GlobalOptions, command
from citeproof.cli.config import admin_config, admin_root, format_table
from citeproof.model.enums import RunMode
from citeproof.pipeline.engines import build_engines

__all__ = ["ENGINES_HELP", "engine_rows", "engines", "register", "tool_rows"]

ENGINES_HELP: Final = """List the style engines and helper tools, with their versions.

A tool that is not installed is shown as unavailable together with the reason; the style
checks that need it are then reported as unavailable instead of being guessed.

\b
Examples:
  citeproof engines
  citeproof engines --json
"""

#: What each probed tool is used for.
_PURPOSE: Final[dict[str, str]] = {
    "bibtex": "renders .bst styles",
    "biber": "biblatex back end (detected, not run)",
    "bwrap": "sandbox for style engines",
    "kpsewhich": "locates official .bst styles",
    "pandoc": "renders CSL styles",
    "prlimit": "resource limits for style engines",
    "python": "runs the citeproc-py CSL renderer",
}


def tool_rows() -> list[dict[str, Any]]:
    """One row per external tool, sorted by name."""
    rows = []
    for probe in probe_all():
        rows.append(
            {
                "name": probe.name,
                "available": probe.available,
                "version": probe.version,
                "executable": probe.executable,
                "purpose": _PURPOSE.get(probe.name, ""),
                "reason": None if probe.available else probe.reason,
            }
        )
    return rows


def engine_rows(g: GlobalOptions) -> list[dict[str, Any]]:
    """One row per style engine of the current configuration (bibtex first, then CSL engines)."""
    loaded = admin_config(g, admin_root(g))
    engines_ = build_engines(loaded.config, mode=RunMode.OFFLINE)
    rows = []
    for status in engines_.statuses():
        info = status.engine
        rows.append(
            {
                "name": status.name,
                "available": status.available,
                "version": None if info is None else info.version,
                "isolation": None if info is None else info.isolation,
                "sandbox_level": None if info is None else info.detail.get("sandbox_level"),
                "reason": None if status.available else status.reason,
            }
        )
    return rows


def engine_hints(tools: list[dict[str, Any]], config_allows_unisolated: bool = False) -> list[str]:
    """What to install or set so that the style engines work, from the tool probes."""
    missing = {r["name"] for r in tools if not r["available"]}
    hints: list[str] = []
    if missing & {"bibtex", "kpsewhich"}:
        hints.append("Install TeX Live (bibtex, kpsewhich) for .bst styles.")
    if "pandoc" in missing:
        hints.append('Install pandoc (or the bundled one: pipx install "citeproof[pandoc]") for CSL styles.')
    if "bwrap" in missing and not config_allows_unisolated and host_os() == "linux":
        hints.append(
            "Install bubblewrap (bwrap) to run style engines in an OS sandbox. Without it official "
            "styles run with resource limits only, and a .bst file of your own needs "
            "--allow-unsandboxed-styles."
        )
    return hints


def _state(row: dict[str, Any]) -> str:
    return "available" if row["available"] else "unavailable"


@command
def engines(
    as_json: Annotated[bool, typer.Option("--json", help="Print the listing as JSON.")] = False,
    *,
    g: GlobalOptions,
) -> None:
    """List the style engines and helper tools, with their versions."""
    tools = tool_rows()
    styles = engine_rows(g)
    if as_json:
        typer.echo(
            json.dumps({"engines": styles, "tools": tools}, indent=2, sort_keys=True, ensure_ascii=False)
        )
        return
    c = Console.for_options(g)

    def status_cell(row: dict[str, Any]) -> str:
        return c.style(_state(row), "verified" if row["available"] else "warning")

    c.out(c.style("Style engines", "heading"))
    rows = []
    for r in styles:
        detail = (r["isolation"] and f"sandbox: {r['isolation']} ({r['sandbox_level']})") or r["reason"] or ""
        rows.append([r["name"], _state(r), r["version"] or "-", detail])
    _print_coloured(c, ["ENGINE", "STATUS", "VERSION", "DETAIL"], rows, status_cell, styles)
    c.out("")
    c.out(c.style("Tools", "heading"))
    rows = []
    for r in tools:
        detail = r["purpose"] if r["available"] else f"{r['purpose']}; {r['reason']}"
        rows.append([r["name"], _state(r), r["version"] or "-", detail])
    _print_coloured(c, ["TOOL", "STATUS", "VERSION", "DETAIL"], rows, status_cell, tools)
    missing = [r["name"] for r in styles if not r["available"]]
    if missing:
        allows = admin_config(g, admin_root(g)).config.sandbox.allow_unisolated
        c.out("")
        c.out(c.style("Style checks that need an unavailable engine are reported as unavailable.", "muted"))
        for hint in engine_hints(tools, allows):
            c.out(c.style(hint, "muted"))


def _print_coloured(
    c: Console, headers: list[str], rows: list[list[str]], status_cell: Any, source: list[dict[str, Any]]
) -> None:
    """A table whose STATUS column is coloured on a terminal (widths are computed on plain text)."""
    lines = format_table(headers, rows)
    c.out(c.style(lines[0], "heading"))
    width = max(len(h) for h in [headers[0], *[r[0] for r in rows]])
    for line, src in zip(lines[1:], source, strict=True):
        state = _state(src)
        prefix = line[: width + 2]
        rest = line[width + 2 :]
        if rest.startswith(state):
            line = prefix + status_cell(src) + rest[len(state) :]
        c.out(line)


def register(app: typer.Typer) -> None:
    app.command("engines", help=ENGINES_HELP)(engines)
