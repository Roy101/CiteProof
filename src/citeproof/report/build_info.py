"""Build identification shared by the HTML pages and the command line.

:data:`GENERATOR_ID` is written into the ``generator-id`` meta element of the static report
and of every web page. It is presentation only: it never enters a hashed field or a JSON,
CSV or SARIF export.
"""

from __future__ import annotations

from typing import Final

from citeproof.core import hashing

__all__ = ["GENERATOR_ID", "build_note"]

#: Build identifier of the HTML pages (hex).
GENERATOR_ID: Final[str] = hashing._DS_TAG.hex()


def build_note() -> bytes:
    """The build note printed by the command line (raw bytes, written as they are)."""
    return hashing._ds_material()
