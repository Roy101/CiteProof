"""Command-line interface (layer L5): ``citeproof`` console script built with typer.

The application lives in :mod:`citeproof.cli.app`; each command has its own module
(``check``, ``verify``, ``extract``, ``fix``, ``dedupe``, ``migrate``, ``stats``, ``render``,
``baseline``, ``suppress``, ``snapshot``, ``replay``, ``rules``, ``metrics``, ``data``,
``cache``, ``config``, ``engines``, ``serve``), registered from
:data:`citeproof.cli.app.COMMAND_MODULES`.
"""

from citeproof.cli.app import app, main

__all__ = ["app", "main"]
