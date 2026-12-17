"""``citeproof replay SNAPSHOT INPUTS...``: the full ``check`` analysis answered purely from a
snapshot.

Nothing is contacted: every registry answer and every style rendering comes from the snapshot
(a ``.cpsnap`` bundle or the id of a snapshot in the user store), and the reference date is
the snapshot's. The run is recorded as a ``check`` in replay mode, so replaying the snapshot of
a ``check`` over the same inputs and configuration reproduces its reports byte for byte.
``--strict`` turns a lookup the snapshot did not record into an error (exit 5) instead of an
``unavailable`` answer.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Final

import typer

from citeproof.cli.check import run_check
from citeproof.cli.common import GlobalOptions, command, updated
from citeproof.errors import UsageError

__all__ = ["REPLAY_HELP", "register", "replay"]

REPLAY_HELP: Final = """Re-run the analysis from a snapshot, without contacting any registry.

SNAPSHOT is a .cpsnap file (see 'citeproof snapshot export') or a snapshot id.

\\b
Examples:
  citeproof replay run.cpsnap refs.bib paper.tex
  citeproof replay run.cpsnap refs.bib --strict --format sarif
"""


@command
def replay(
    snapshot: Annotated[
        str, typer.Argument(help="Snapshot file or id.", metavar="SNAPSHOT", show_default=False)
    ],
    inputs: Annotated[
        list[str] | None,
        typer.Argument(help="Files or folders to check.", metavar="INPUTS...", show_default=False),
    ] = None,
    fail_on: Annotated[
        str | None,
        typer.Option(
            "--fail-on",
            help="Exit with status 1 when a new finding has this severity or higher (default: error).",
            metavar="SEVERITY",
            show_default=False,
        ),
    ] = None,
    baseline: Annotated[
        Path | None,
        typer.Option(
            "--baseline", help="Compare with this baseline file.", metavar="FILE", show_default=False
        ),
    ] = None,
    *,
    g: GlobalOptions,
) -> None:
    """Re-run the analysis from a snapshot, without contacting any registry."""
    if g.offline:
        raise UsageError("replay never contacts a registry: --offline is not needed")
    if g.replay is not None and g.replay != snapshot:
        raise UsageError("give the snapshot once: either as SNAPSHOT or with --replay")
    run_check("check", tuple(inputs or ()), updated(g, replay=snapshot), fail_on=fail_on, baseline=baseline)


def register(app: typer.Typer) -> None:
    app.command("replay", help=REPLAY_HELP, no_args_is_help=True)(replay)
