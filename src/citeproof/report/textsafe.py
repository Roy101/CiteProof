"""Display safety for text a report shows from its inputs.

A reference copied from a web page or a word processor can hold invisible characters that
change how the text around them is displayed: the bidirectional embeddings, overrides and
isolates (U+202A-U+202E, U+2066-U+2069), the direction marks (U+200E, U+200F, U+061C) and
control characters. Shown as they are, they can make a report display something other than
what the file holds. Every renderer therefore shows them as a visible code instead:

* :func:`escape_controls` for text (HTML, SARIF messages, plain-text reports): each such
  character becomes ``[U+202E]``; tab and line ends are kept;
* :func:`escape_direction` for the cells of the CSV tables: only the direction controls, so any
  other text still reads back from the CSV as it was;
* :func:`escape_json_bytes` for JSON documents: each direction control, which can only occur
  inside a JSON string, becomes its ``\\uXXXX`` escape, so the document still reads back to
  the same strings (``report.json``, ``reference-list.json``); SARIF, whose strings are shown
  to people as they are, gets the visible code instead.

Text without these characters is returned unchanged (same object), so reports of inputs that
do not hold them are byte-identical to what they were.
"""

from __future__ import annotations

import re
from typing import Final

__all__ = [
    "CONTROL_PATTERN",
    "DIRECTION_CONTROLS",
    "escape_controls",
    "escape_direction",
    "escape_json_bytes",
    "has_controls",
]

#: Bidirectional embeddings, overrides and isolates, and the direction marks.
DIRECTION_CONTROLS: Final[frozenset[str]] = frozenset(
    {
        *(chr(c) for c in range(0x202A, 0x202F)),
        *(chr(c) for c in range(0x2066, 0x206A)),
        "\u200e",
        "\u200f",
        "\u061c",
    }
)

#: Direction controls, C0 controls other than tab and line ends, DEL and C1 controls.
_UNSAFE: Final = re.compile(
    "[\u202a-\u202e\u2066-\u2069\u200e\u200f\u061c\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]"
)
#: The characters :func:`escape_controls` replaces (one per match).
CONTROL_PATTERN: Final[re.Pattern[str]] = _UNSAFE
_UNSAFE_BYTES: Final = re.compile(
    "|".join(re.escape(ch.encode("utf-8").decode("latin-1")) for ch in sorted(DIRECTION_CONTROLS))
)


def has_controls(text: str) -> bool:
    """True when ``text`` holds a character :func:`escape_controls` would replace."""
    return _UNSAFE.search(text) is not None


def escape_controls(text: str) -> str:
    """``text`` with every direction control and control character shown as ``[U+XXXX]``."""
    if _UNSAFE.search(text) is None:
        return text
    return _UNSAFE.sub(lambda m: f"[U+{ord(m.group(0)):04X}]", text)


_DIRECTION: Final = re.compile("[\u202a-\u202e\u2066-\u2069\u200e\u200f\u061c]")


def escape_direction(text: str) -> str:
    """``text`` with every direction control shown as ``[U+XXXX]``; other characters as they
    are (CSV cells: a spreadsheet shows control characters as boxes, but a direction control
    reorders the text around it)."""
    if _DIRECTION.search(text) is None:
        return text
    return _DIRECTION.sub(lambda m: f"[U+{ord(m.group(0)):04X}]", text)


def escape_json_bytes(data: bytes, *, visible: bool = False) -> bytes:
    """UTF-8 JSON with every direction control written as a ``\\uXXXX`` escape (the JSON
    serializer already escapes control characters), or, with ``visible`` (documents whose
    strings are shown to people, such as SARIF messages), as the code ``[U+XXXX]``."""
    text = data.decode("latin-1")
    if _UNSAFE_BYTES.search(text) is None:
        return data

    def code(m: re.Match[str]) -> str:
        point = ord(m.group(0).encode("latin-1").decode("utf-8"))
        return f"[U+{point:04X}]" if visible else f"\\u{point:04x}"

    return _UNSAFE_BYTES.sub(code, text).encode("latin-1")
