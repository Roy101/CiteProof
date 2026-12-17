"""``citeproof config show | validate | hash``: the effective configuration, with secrets masked.

* ``config show`` prints the merged configuration (defaults, the user file, the project's
  ``citeproof.toml``, environment secrets and ``--set`` overrides) as TOML. A secret is never
  printed: it appears as ``# key = <set, hidden>``.
* ``config validate [FILE]`` loads and validates the configuration (or the given file in place
  of the project file) and reports every problem as ``file:line: key: message``.
* ``config hash`` prints the configuration hash recorded in every run manifest.

This module also holds the small helpers the other administration commands share: the
project folder of a command that takes no inputs, the configuration of that folder, access to
the user store and the project store, and aligned plain-text tables.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Final

import typer

from citeproof.adapters.clock import Clock, SystemClock
from citeproof.adapters.storage.project_store import ProjectStore
from citeproof.adapters.storage.sqlite import (
    PROJECT_STORE_SCHEMA,
    USER_STORE_SCHEMA,
    open_database,
    project_store_path,
)
from citeproof.cli.common import Console, GlobalOptions, command, discover_plugins
from citeproof.config.loader import LoadedConfig, render_config
from citeproof.errors import InputError
from citeproof.model.fields import Diagnostic
from citeproof.pipeline.service_impl import load_project_config, user_store_path
from citeproof.plugins import PluginSet

__all__ = [
    "CONFIG_HELP",
    "admin_config",
    "admin_root",
    "diagnostic_text",
    "format_table",
    "print_table",
    "project_store",
    "register",
    "user_store",
]

CONFIG_HELP: Final = """Show, validate or hash the effective configuration.

The configuration is merged from the built-in defaults, the user file, the project's
citeproof.toml, the environment (secrets only) and --set overrides. Secrets such as the
contact email and API keys are never printed.

\b
Examples:
  citeproof config show
  citeproof config validate citeproof.toml
  citeproof config hash --set ci.fail_on=warning
"""


# ----------------------------------------------------------------------------- shared helpers
def admin_root(g: GlobalOptions, cwd: Path | None = None) -> Path:
    """The project folder of a command without inputs: ``--project-root`` or the current folder."""
    here = cwd if cwd is not None else Path.cwd()
    if g.project_root is None:
        return here.resolve()
    raw = Path(os.path.expanduser(os.fspath(g.project_root)))
    root = raw if raw.is_absolute() else here / raw
    if not root.is_dir():
        raise InputError(f"project folder {g.project_root} does not exist")
    return root.resolve()


def admin_config(
    g: GlobalOptions,
    root: Path,
    *,
    cwd: Path | None = None,
    plugins: PluginSet | None = None,
    env: Mapping[str, str] | None = None,
    config_file: Path | None = None,
) -> LoadedConfig:
    """The validated configuration of ``root`` with the global ``--config`` and ``--set``."""
    here = cwd if cwd is not None else Path.cwd()
    chosen = config_file if config_file is not None else g.config
    path = None
    if chosen is not None:
        expanded = Path(os.path.expanduser(os.fspath(chosen)))
        path = expanded if expanded.is_absolute() else here / expanded
    return load_project_config(
        root,
        plugins=plugins if plugins is not None else discover_plugins(),
        config_file=path,
        overrides=g.sets,
        env=env,
    )


@contextmanager
def user_store(
    env: Mapping[str, str] | None = None, *, create: bool = False
) -> Iterator[sqlite3.Connection | None]:
    """A connection to the user store (cache, evidence, snapshots, datasets); ``None`` when it
    does not exist yet and ``create`` is false."""
    path = user_store_path(env)
    if not create and not path.exists():
        yield None
        return
    conn = open_database(path, USER_STORE_SCHEMA)
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def project_store(
    root: Path, *, create: bool = False, clock: Clock | None = None
) -> Iterator[ProjectStore | None]:
    """The project store of ``root`` (``.citeproof/project.sqlite``); ``None`` when it does not
    exist yet and ``create`` is false."""
    path = project_store_path(root)
    if not create and not path.exists():
        yield None
        return
    conn = open_database(path, PROJECT_STORE_SCHEMA)
    try:
        yield ProjectStore(conn, clock=clock if clock is not None else SystemClock())
    finally:
        conn.close()


def format_table(
    headers: Sequence[str], rows: Sequence[Sequence[str]], *, right: Sequence[int] = ()
) -> list[str]:
    """Aligned plain-text table lines (two spaces between columns; ``right``: right-aligned
    column indexes). The last column is never padded."""
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    lines = []
    for row in [list(headers), *[list(r) for r in rows]]:
        cells = []
        for i, cell in enumerate(row):
            last = i == len(row) - 1
            if i in right:
                cells.append(cell.rjust(widths[i]))
            else:
                cells.append(cell if last else cell.ljust(widths[i]))
        lines.append("  ".join(cells).rstrip())
    return lines


def print_table(
    console: Console, headers: Sequence[str], rows: Sequence[Sequence[str]], *, right: Sequence[int] = ()
) -> None:
    """Print :func:`format_table` lines, the header line in bold on a colour terminal."""
    lines = format_table(headers, rows, right=right)
    console.out(console.style(lines[0], "heading"))
    for line in lines[1:]:
        console.out(line)


def diagnostic_text(d: Diagnostic) -> str:
    """A configuration load warning as one line of text."""
    if d.code == "config.secret_in_project_file":
        return (
            f"{d.args.get('file', 'the project file')}: {d.args.get('key', 'a key')} holds a secret; keep "
            "secrets in the user configuration or in environment variables, not in a file you may share"
        )
    args = ", ".join(f"{k}={v}" for k, v in sorted(d.args.items()))
    return f"{d.code}" + (f" ({args})" if args else "")


# ----------------------------------------------------------------------------- commands
_FILE_ARG = Annotated[
    Path | None,
    typer.Argument(
        help="Configuration file to check instead of the project's citeproof.toml.",
        metavar="[FILE]",
        show_default=False,
    ),
]


@command
def show(*, g: GlobalOptions) -> None:
    """Print the effective configuration as TOML (secrets masked)."""
    root = admin_root(g)
    loaded = admin_config(g, root)
    c = Console.for_options(g)
    typer.echo(f"# project folder: {root}")
    typer.echo("# sources (lowest precedence first): " + ", ".join(loaded.sources))
    typer.echo(render_config(loaded.config), nl=False)
    for d in loaded.diagnostics:
        c.note(f"{c.style('warning:', 'warning', err=True)} {diagnostic_text(d)}")


@command
def validate(file: _FILE_ARG = None, *, g: GlobalOptions) -> None:
    """Check the configuration and report every problem with its file and line."""
    root = admin_root(g)
    if file is not None and not (file if file.is_absolute() else Path.cwd() / file).is_file():
        raise InputError(f"configuration file {file} does not exist")
    loaded = admin_config(g, root, config_file=file)
    c = Console.for_options(g)
    for d in loaded.diagnostics:
        c.note(f"{c.style('warning:', 'warning', err=True)} {diagnostic_text(d)}")
    c.out(c.style("Configuration is valid", "verified") + f" ({', '.join(loaded.sources)}).")
    c.out(f"config_hash {loaded.config.config_hash()}")


@command
def hash_(*, g: GlobalOptions) -> None:
    """Print the configuration hash (the config_hash of run manifests)."""
    root = admin_root(g)
    loaded = admin_config(g, root)
    typer.echo(loaded.config.config_hash())


def register(app: typer.Typer) -> None:
    sub = typer.Typer(
        name="config",
        help=CONFIG_HELP,
        no_args_is_help=True,
        add_completion=False,
        rich_markup_mode=None,
        context_settings={"help_option_names": ["-h", "--help"], "max_content_width": 100},
    )
    sub.command("show", help="Print the effective configuration as TOML (secrets are never shown).")(show)
    sub.command(
        "validate", help="Check the configuration; problems are reported as file:line: key: message."
    )(validate)
    sub.command("hash", help="Print the configuration hash recorded in run manifests.")(hash_)
    app.add_typer(sub, name="config")
