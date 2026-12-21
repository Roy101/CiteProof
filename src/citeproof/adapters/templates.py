"""Jinja2 environment factory and access to the shared stylesheet.

Templates and the stylesheet are package data of :mod:`citeproof.web` (``templates/`` and
``static/css/citeproof.css``). Loading them is I/O, so it lives here; rendering is pure and
happens in :mod:`citeproof.report.html_report` (static report) and the web views.

The environment always autoescapes, fails on undefined variables, trims block whitespace
and keeps the trailing newline, so the same templates give the same bytes for the report
and the web UI.
"""

from __future__ import annotations

from functools import lru_cache
from importlib import resources

from jinja2 import Environment, PackageLoader, StrictUndefined
from markupsafe import Markup

from citeproof.branding import tagline_html

__all__ = [
    "STYLESHEET",
    "TEMPLATE_DIRECTORY",
    "WEB_PACKAGE",
    "load_stylesheet",
    "template_environment",
]

WEB_PACKAGE = "citeproof.web"
TEMPLATE_DIRECTORY = "templates"
#: Path of the shared stylesheet inside :data:`WEB_PACKAGE`.
STYLESHEET = "static/css/citeproof.css"


def template_environment() -> Environment:
    """A fresh environment that loads the package templates (autoescaping, strict undefined)."""
    env = Environment(
        loader=PackageLoader(WEB_PACKAGE, TEMPLATE_DIRECTORY),
        autoescape=True,
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
        auto_reload=False,
    )
    # the footer's closing line of base.html.j2, from citeproof.branding (presentation only)
    env.globals["tagline_html"] = Markup(tagline_html())  # noqa: S704 - built from constants
    return env


@lru_cache(maxsize=1)
def load_stylesheet() -> str:
    """Text of the shared stylesheet (UTF-8), read once per process."""
    resource = resources.files(WEB_PACKAGE).joinpath(*STYLESHEET.split("/"))
    return resource.read_bytes().decode("utf-8")
