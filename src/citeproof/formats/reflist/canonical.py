"""Canonical form of a pasted reference list.

Pasted text reaches CiteProof through several surfaces (the command line, the web form, the
REST API, the browser edition). Browsers submit form text with CRLF line ends, a clipboard
may carry a byte-order mark, and a file saved by a word processor may use CR alone. The
canonical form removes exactly these differences and nothing else, so the same paste gives
the same bytes, artifact id and result hash on every surface:

* a leading U+FEFF (byte-order mark) is dropped;
* CRLF and lone CR become LF;
* the stored bytes (:func:`canonical_bytes`) end with exactly one LF: final line ends are
  removed and one is added (an empty paste stays empty), so a textarea, standard input and a
  ``.txt`` file give the same bytes whether the text ended with no, one or several line ends;
* the text is encoded as UTF-8 without a byte-order mark; a lone surrogate (which no UTF-8
  text can hold) becomes U+FFFD, as a browser's ``TextEncoder`` does.

No other change is made: Unicode normalization, white space and typography are left as they
are (reading normalizes them later, :mod:`citeproof.formats.reflist.normalize`). A ``.txt``
file the user names is hashed as it is; only pasted text is canonicalized before it is stored.
:func:`canonical_text` (what the reader reads) keeps the final line ends, so the offsets of a
file's references are those of its own bytes; final line ends never change the reading.

The browser edition has the same function in JavaScript (``site/browser/canonical.js``); a
parity test pins both to the same bytes for the same strings.
"""

from __future__ import annotations

import re
from typing import Final

__all__ = ["PASTED_FILE_NAME", "canonical_bytes", "canonical_text"]

#: The file name under which pasted text is stored (the name is part of the project, so it is
#: fixed: the same paste always gives the same project).
PASTED_FILE_NAME: Final = "pasted-references.txt"

_LONE_SURROGATE: Final = re.compile("[\ud800-\udfff]")


def canonical_text(text: str) -> str:
    """``text`` without a leading byte-order mark and with LF line ends only."""
    if text.startswith("﻿"):
        text = text[1:]
    return text.replace("\r\n", "\n").replace("\r", "\n")


def canonical_bytes(text: str) -> bytes:
    """The stored bytes of pasted ``text``: its canonical form in UTF-8, no byte-order mark,
    ending with exactly one LF (an empty paste stays empty). Never raises: a lone surrogate
    becomes U+FFFD."""
    text = canonical_text(text)
    stripped = text.rstrip("\n")
    text = stripped + "\n" if stripped else ""
    return _LONE_SURROGATE.sub("\ufffd", text).encode("utf-8")
