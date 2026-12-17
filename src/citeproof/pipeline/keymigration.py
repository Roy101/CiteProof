"""Citation-key migration of LaTeX files for the delivery layers (``citeproof migrate-keys``).

The command line and the REST API do not import the codecs in :mod:`citeproof.formats`
directly; this module gives them the parser-based, byte-preserving key migration of
:mod:`citeproof.formats.latex.keymigrate` and the message text of its diagnostics.

* :func:`build_key_map` validates an ``old -> new`` mapping (invalid keys, a key mapped to two
  targets and chains are refused with a :class:`~citeproof.errors.UsageError`).
* :func:`migrate_tex` rewrites the citation keys of one file and returns the new bytes, the
  edits, the diagnostics and a ``git``-style unified diff; it never writes anything.
* :func:`diagnostic_message` renders a diagnostic of the migration as text.
"""

from __future__ import annotations

from citeproof.core.diagnostics import render
from citeproof.formats.latex.keymigrate import KeyEdit, KeyMap, TexMigration, build_key_map, migrate_tex
from citeproof.model.fields import Diagnostic

__all__ = ["KeyEdit", "KeyMap", "TexMigration", "build_key_map", "diagnostic_message", "migrate_tex"]


def diagnostic_message(diagnostic: Diagnostic) -> str:
    """The message text of a diagnostic (its fixed template filled with its arguments)."""
    return render(diagnostic)
