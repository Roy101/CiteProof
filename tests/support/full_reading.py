"""Reading pasted lists in full, or with styles capped to "checked by DOI only".

By default CiteProof reads every pasted-list style in full (``DOI_ONLY_STYLES`` is empty); the
cap is a per-style release switch (EVALUATION section 2.17). The tests of the reading, matching
and corrected-list engine pin what that engine does for a style read in full: they run under
:func:`full_reading`, which empties ``DOI_ONLY_STYLES`` for their duration whatever the shipped
value. :func:`capped_styles` caps the given styles (every grammar by default) the same way, for
the tests of the cap itself (``tests/unit/formats_reflist/test_doi_only_styles.py``,
``tests/integration/paste_safety/test_doi_only_styles.py`` and the command-line and browser
summaries).
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager

import pytest

from citeproof.formats import reflist
from citeproof.report import reflist_exports

__all__ = ["capped_styles", "every_grammar", "full_reading"]


def every_grammar() -> frozenset[str]:
    """Every reference grammar style id a list may be read with."""
    from citeproof.core.refparse import detect

    return frozenset({*detect._GRAMMARS, detect.GENERIC_AUTHOR_YEAR.style, detect.GENERIC_NUMERIC.style})


@contextmanager
def capped_styles(styles: Iterable[str] | None = None) -> Iterator[None]:
    """``styles`` (default: every grammar) checked by DOI only inside the ``with`` block."""
    capped = every_grammar() if styles is None else frozenset(styles)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(reflist, "DOI_ONLY_STYLES", capped)
        mp.setattr(reflist_exports, "DOI_ONLY_STYLES", capped)
        yield


@contextmanager
def full_reading() -> Iterator[None]:
    """Every style read in full (no style capped to DOI only) inside the ``with`` block."""
    with capped_styles(()):
        yield
