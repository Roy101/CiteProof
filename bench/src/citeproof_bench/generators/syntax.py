"""The syntax-rule stratum (EVALUATION.md section 2.6, last paragraph).

Clean genuine entries receive one BibTeX syntax defect each, written directly into the entry
text (so that defects the writer would refuse, such as a repeated field, can be produced).
Every defective entry has an expected :class:`~citeproof_bench.gold.GoldIssue`; the clean
entries of the same file are controls on which no ``CP-SYN`` rule may fire.

Defects: duplicate field (CP-SYN-003), undefined ``@string`` macro (CP-SYN-006), non-standard
month (CP-SYN-008), invalid page range (CP-SYN-009), malformed year (CP-SYN-011), empty field
(CP-SYN-015), unescaped special character (CP-SYN-016) and, last in its file because it can
swallow what follows, unbalanced braces (CP-SYN-005, or CP-SYN-001 when the reader gives up on
the block).
"""

from __future__ import annotations

import random
import re
from typing import Final

from citeproof_bench.generators.common import Entry, format_bib

__all__ = ["DEFECTS", "GENERATOR", "VERSION", "apply_defect"]

GENERATOR: Final = "syntax"
VERSION: Final = "1.0"
DEFECTS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("SYN-DUPFIELD", ("CP-SYN-003",)),
    ("SYN-MACRO", ("CP-SYN-006",)),
    ("SYN-MONTH", ("CP-SYN-008",)),
    ("SYN-PAGES", ("CP-SYN-009",)),
    ("SYN-YEAR", ("CP-SYN-011",)),
    ("SYN-EMPTY", ("CP-SYN-015",)),
    ("SYN-SPECIAL", ("CP-SYN-016",)),
    ("SYN-BRACES", ("CP-SYN-005", "CP-SYN-001")),
)


def _insert_field(text: str, line: str) -> str:
    """Insert ``line`` before the closing brace of a one-entry text."""
    close = text.rstrip().rfind("}")
    return text[:close] + line + "\n" + text[close:]


def apply_defect(code: str, key: str, entry: Entry, rng: random.Random) -> str | None:
    """The entry text with the defect, or None when the entry has no field to corrupt."""
    text = format_bib([(key, entry)])
    if code == "SYN-DUPFIELD":
        year = entry.values.get("year")
        return _insert_field(text, f"  year = {{{year}}},") if year else None
    if code == "SYN-MACRO":
        field = (
            "journal" if "journal" in entry.values else ("booktitle" if "booktitle" in entry.values else None)
        )
        if field is None:
            return None
        return re.sub(
            rf"(?m)^  {field} = \{{.*\}},$",
            f"  {field} = jnlundefined{rng.randrange(100, 999)},",
            text,
            count=1,
        )
    if code == "SYN-MONTH":
        return _insert_field(text, f"  month = {{{rng.choice(['Sept.', 'Febr', 'Summer', '13'])}}},")
    if code == "SYN-PAGES":
        m = re.search(r"(?m)^  pages = \{(\d+)(-+)(\d+)\},$", text)
        if not m or int(m.group(3)) <= int(m.group(1)) + 1:
            return None
        return text[: m.start()] + f"  pages = {{{m.group(3)}{m.group(2)}{m.group(1)}}}," + text[m.end() :]
    if code == "SYN-YEAR":
        y = entry.values.get("year")
        if not y or len(y) != 4:
            return None
        bad = y[:2] + "l" + y[3] if rng.randrange(2) else f"{y}{y[-2:]}"
        return text.replace(f"  year = {{{y}}},", f"  year = {{{bad}}},", 1)
    if code == "SYN-EMPTY":
        return _insert_field(text, "  note = {},")
    if code == "SYN-SPECIAL":
        t = entry.values.get("title")
        if not t:
            return None
        line = next((ln for ln in text.splitlines() if ln.startswith("  title = {")), None)
        if line is None:
            return None
        return text.replace(line, line[:-2] + " & Co},", 1)
    if code == "SYN-BRACES":
        line = next((ln for ln in text.splitlines() if ln.startswith("  title = {")), None)
        if line is None:
            return None
        return text.replace(line, line.replace("title = {", "title = {{", 1), 1)
    raise ValueError(code)
