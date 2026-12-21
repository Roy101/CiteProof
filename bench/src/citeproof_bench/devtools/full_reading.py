"""The ``citeproof`` command line with every reference-list style read in full (development only).

CiteProof 0.2.0 at d733cc8 checks every pasted-list style by DOI only (``DOI_ONLY_STYLES``,
EVALUATION.md section 13.29). The development measurements of the paste path (``measure-all``,
``paste-diagnose``, the strict replays of the development sets) measure the engine that reads
lists in full, so they run ``citeproof`` through this module::

    python -m citeproof_bench.devtools.full_reading check ...

It empties ``DOI_ONLY_STYLES`` wherever the engine reads it, then runs the normal command line
with the given arguments. Nothing else changes; when the cap no longer exists the module only
runs the command line. A scored held-out run never uses it unless the configuration it scores
reads lists in full anyway.
"""

from __future__ import annotations

import importlib
import sys
from typing import Final

__all__ = ["CAP_MODULES", "empty_cap", "main"]

#: Modules that hold a copy of ``DOI_ONLY_STYLES`` (the name is imported into each of them).
CAP_MODULES: Final[tuple[str, ...]] = (
    "citeproof.core.refparse.reasons",
    "citeproof.formats.reflist",
    "citeproof.formats.reflist.gate",
    "citeproof.report.reflist_exports",
)


def empty_cap() -> list[str]:
    """Set ``DOI_ONLY_STYLES`` to the empty set in every module of :data:`CAP_MODULES` that has
    it; return the modules changed."""
    changed: list[str] = []
    for name in CAP_MODULES:
        try:
            module = importlib.import_module(name)
        except ImportError:
            continue
        if hasattr(module, "DOI_ONLY_STYLES"):
            module.DOI_ONLY_STYLES = frozenset()  # type: ignore[attr-defined]
            changed.append(name)
    return changed


def main(argv: list[str] | None = None) -> None:
    """Empty the cap, then run ``citeproof`` with ``argv`` (default: this process's arguments)."""
    empty_cap()
    from citeproof.cli import main as citeproof_main

    if argv is not None:
        sys.argv = ["citeproof", *argv]
    else:
        sys.argv = ["citeproof", *sys.argv[1:]]
    citeproof_main()


if __name__ == "__main__":
    main()
