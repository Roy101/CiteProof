"""The ``citeproof-bench`` command line (EVALUATION.md section 8).

Like ``citeproof.cli.app``, the application registers its commands from a fixed tuple of
modules. Every module that exists and exposes ``register(app)`` adds its commands; a module
of the tuple that is not installed is skipped, and :func:`registered_modules` reports what was
registered. Commands that belong to a shared group (``fetch``) obtain it with :func:`group`,
so ``citeproof-bench fetch badalova-mayr`` and ``citeproof-bench fetch oa-pdfs`` live in
different modules.

Exit codes: 0 success, 1 gate failed, 2 usage, 3 data or gold integrity, 5 snapshot errors,
70 internal or determinism violation.
"""

from __future__ import annotations

import importlib
import importlib.util
from collections.abc import Callable
from typing import Any, Final

import typer

from citeproof_bench import __version__

__all__ = ["COMMAND_MODULES", "app", "build_app", "group", "main", "registered_modules"]

#: Command modules, in ``--help`` order.
COMMAND_MODULES: Final[tuple[str, ...]] = (
    "citeproof_bench.generators.commands",
    "citeproof_bench.external.cli",
    "citeproof_bench.pdf_fetch",
    "citeproof_bench.snapshots",
    "citeproof_bench.runner",
    "citeproof_bench.report",
    "citeproof_bench.adjudicate",
    "citeproof_bench.freeze",
    "citeproof_bench.stress",
    "citeproof_bench.score.paste_diag",
)

#: Shared command groups and their help texts.
GROUPS: Final[dict[str, str]] = {
    "fetch": "Download and verify pinned external data (checksums and licences are checked).",
}

_HELP: Final = """Build, record, replay and score the CiteProof benchmark.

The corpus is generated from frozen pools with seeded, deterministic generators; evidence is
recorded once and every scored run is an offline replay.
"""


def group(application: typer.Typer, name: str) -> typer.Typer:
    """The shared sub-application ``name`` of ``application`` (created on first use).

    An existing group of that name, added by any module, is reused.
    """
    for registered in application.registered_groups:
        if registered.name == name and registered.typer_instance is not None:
            return registered.typer_instance
    if name not in GROUPS:
        raise KeyError(f"unknown command group {name!r}")
    sub = typer.Typer(
        name=name,
        help=GROUPS[name],
        no_args_is_help=True,
        add_completion=False,
        rich_markup_mode=None,
        pretty_exceptions_enable=False,
    )
    application.add_typer(sub, name=name)
    return sub


def registered_modules(application: typer.Typer | None = None) -> tuple[str, ...]:
    target = application if application is not None else app
    return tuple(getattr(target, "_bench_modules", ()))


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"citeproof-bench {__version__}")
        raise typer.Exit(0)


def build_app(modules: tuple[str, ...] = COMMAND_MODULES) -> typer.Typer:
    application = typer.Typer(
        name="citeproof-bench",
        help=_HELP,
        no_args_is_help=True,
        add_completion=False,
        rich_markup_mode=None,
        pretty_exceptions_enable=False,
        context_settings={"help_option_names": ["-h", "--help"], "max_content_width": 100},
    )

    @application.callback()
    def _root(
        version: bool = typer.Option(
            False, "--version", help="Print the version and exit.", callback=_version_callback, is_eager=True
        ),
    ) -> None:
        """Build, record, replay and score the CiteProof benchmark."""

    done: list[str] = []
    for name in modules:
        if importlib.util.find_spec(name.rsplit(".", 1)[0]) is None or importlib.util.find_spec(name) is None:
            continue
        module = importlib.import_module(name)
        register: Callable[[typer.Typer], Any] | None = getattr(module, "register", None)
        if register is None:
            continue
        register(application)
        done.append(name)
    application._bench_modules = tuple(done)  # type: ignore[attr-defined]
    return application


app = build_app()


def main() -> None:
    """Console-script entry point."""
    app()


if __name__ == "__main__":
    main()
