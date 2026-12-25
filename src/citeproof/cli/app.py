"""The typer application and command registration (ARCHITECTURE.md section 20).

One module per command (``cli/<command>.py``) keeps the commands independent. Each module
exposes ``register(app: typer.Typer) -> None``; :func:`build_app` calls it for every module of
:data:`COMMAND_MODULES` that provides it. Global options (:mod:`citeproof.cli.common`) are
accepted before and after the command name; ``--as-of`` (default: today's UTC date from
``adapters.clock``) sets the run's reference date.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
from typing import Annotated, Any, Final, TextIO

import typer
from typer.core import TyperGroup

from citeproof import __version__, branding
from citeproof.cli.common import configure_stdio, root_callback
from citeproof.report.build_info import build_note

__all__ = [
    "COMMAND_MODULES",
    "TAGLINE",
    "TAGLINE_ASCII",
    "app",
    "build_app",
    "main",
    "registered_modules",
    "tagline",
]

#: The command modules of release 1.0, in the order their commands are listed by ``--help``.
COMMAND_MODULES: Final[tuple[str, ...]] = (
    "check",
    "verify",
    "replay",
    "extract",
    "fix",
    "dedupe",
    "migrate",
    "render",
    "stats",
    "metrics",
    "baseline",
    "suppress",
    "snapshot",
    "rules",
    "data",
    "cache",
    "config",
    "engines",
    "serve",
    "users",
    "usage",
)

_HELP: Final = """Check the references of a paper against the scholarly registries.

CiteProof verifies every reference against Crossref, DataCite, OpenAlex, DBLP, arXiv,
PubMed and other registries, flags likely fabricated, misidentified and retracted works,
proposes corrections backed by registry evidence, and checks citations, duplicates and
citation style. It reads .bib, LaTeX and PDF files and reference lists in any style
(a .txt, .docx or .odt file, or pasted on standard input). It never changes your files.

Examples:

  citeproof check refs.bib

  citeproof check paper.tex refs.bib

  citeproof check my-paper-folder/

  citeproof check paper.pdf --format html,csv

  citeproof check refs.txt

  citeproof check -        (paste the list, then Ctrl-D; on Windows Ctrl-Z, Enter)

  citeproof check refs.bib main.tex --format sarif --fail-on error --baseline .citeproof/baseline.json

Global options can be given before or after the command; 'citeproof COMMAND --help'
lists them. Exit codes: 0 ok, 1 findings at or above --fail-on, 2 usage or configuration,
3 input, 4 style engine, 5 snapshot, 6 storage, 70 internal error.
"""


#: The closing line of ``--version``, of the root ``--help`` and of a check's summary
#: (:data:`citeproof.branding.TAGLINE_TEXT` with U+2665 U+FE0E: a text heart).
TAGLINE: Final = branding.TAGLINE_TERMINAL
#: :data:`TAGLINE` for terminals whose encoding has no heart.
TAGLINE_ASCII: Final = branding.TAGLINE_ASCII


def tagline(stream: TextIO | None = None) -> str:
    """:data:`TAGLINE`, or :data:`TAGLINE_ASCII` when ``stream`` (default: standard output)
    cannot encode it."""
    return branding.terminal_tagline(stream)


def _print_version() -> None:
    typer.echo(f"citeproof {__version__}")
    typer.echo(tagline())


def _version_callback(value: bool) -> None:
    if value:
        _print_version()
        raise typer.Exit(0)


def _build_callback(value: bool) -> None:
    if value:
        typer.echo(build_note())
        raise typer.Exit(0)


class _RootGroup(TyperGroup):
    """The root command: its help ends with :func:`tagline`, chosen when the help is printed."""

    def format_epilog(self, ctx: Any, formatter: Any) -> None:
        super().format_epilog(ctx, formatter)
        formatter.write_paragraph()
        # one line, never wrapped: the closing line is a credit, not help text
        formatter.write(f"{'':>{formatter.current_indent}}{tagline()}\n")


def _root(
    ctx: typer.Context,
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            help="Print the version and exit.",
            callback=_version_callback,
            is_eager=True,
        ),
    ] = False,
    build_provenance: Annotated[
        bool,
        typer.Option(
            "--build-provenance",
            hidden=True,
            callback=_build_callback,
            is_eager=True,
        ),
    ] = False,
) -> None:
    """Check a bibliography against the scholarly registries."""


def _version_command() -> None:
    """Print the CiteProof version."""
    _print_version()


def registered_modules(application: typer.Typer | None = None) -> tuple[str, ...]:
    """The command modules that are registered in ``application`` (default: :data:`app`)."""
    target = application if application is not None else app
    return tuple(getattr(target, "_citeproof_modules", ()))


def build_app(modules: tuple[str, ...] = COMMAND_MODULES) -> typer.Typer:
    """A fresh application with the commands of ``modules`` that provide ``register``."""
    application = typer.Typer(
        name="citeproof",
        cls=_RootGroup,
        help=_HELP,
        no_args_is_help=True,
        add_completion=False,
        rich_markup_mode=None,
        pretty_exceptions_enable=False,
        context_settings={"help_option_names": ["-h", "--help"], "max_content_width": 100},
    )
    application.callback()(root_callback(_root))
    application.command("version")(_version_command)
    done: list[str] = []
    for name in modules:
        module = importlib.import_module(f"citeproof.cli.{name}")
        register: Callable[[typer.Typer], Any] | None = getattr(module, "register", None)
        if register is None:
            continue
        register(application)
        done.append(name)
    application._citeproof_modules = tuple(done)  # type: ignore[attr-defined]
    return application


app = build_app()


def main() -> None:
    """Console-script entry point."""
    configure_stdio()
    app()
