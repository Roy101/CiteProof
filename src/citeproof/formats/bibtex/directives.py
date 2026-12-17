"""Inline suppression directives: ``citeproof-disable-next-entry RULE[,RULE] -- justification``.

The grammar (RULE_SPECIFICATION.md section 11) is shared by every text format:

* In a ``.bib`` file the directive is a line between entries; a leading ``%`` is optional
  (bibtex and biber ignore all text outside entries anyway).
* In ``.tex`` and ``.bbl`` files it follows ``%`` (callers pass ``require_percent=True``).

:func:`scan_directives` finds directive lines in a piece of text and returns them with
code-point offsets relative to that text. Converting the offsets to byte offsets and
:class:`~citeproof.model.bibfile.SuppressionDirective` locations is the caller's job (the
``.bib`` reader does it for :attr:`BibFile.directives`). Pure: text in, tuples out.

Rule ids are recorded as written (upper-cased); unknown or deprecated ids are resolved
later by :mod:`citeproof.core.rules.suppressions` (CP-ENG-006). A directive whose rule list
is empty or malformed is not a directive and is ignored here. A missing or empty
justification is kept as ``None`` (that is the CP-ENG-001 finding).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

__all__ = ["DIRECTIVE_KEYWORD", "DirectiveMatch", "parse_directive_line", "scan_directives"]

#: The only directive scope in release 1.0 (no file-wide or wildcard directives).
DIRECTIVE_KEYWORD = "citeproof-disable-next-entry"

_RULE_ID = re.compile(r"^CP-[A-Z]+-[0-9]{3}$")
# Optional leading whitespace and '%' signs, the keyword, then the rest of the line.
_LINE = re.compile(
    r"^(?P<lead>[ \t]*(?P<pct>%+)?[ \t]*)" + re.escape(DIRECTIVE_KEYWORD) + r"(?:[ \t]+(?P<rest>.*?))?[ \t]*$"
)


@dataclass(frozen=True, slots=True)
class DirectiveMatch:
    """One directive line.

    ``start``/``end`` are code-point offsets of the directive text (from the ``%`` or the
    keyword to the last non-blank character) relative to the scanned text.
    """

    rule_ids: tuple[str, ...]
    justification: str | None
    start: int
    end: int


def parse_directive_line(line: str, *, require_percent: bool = False) -> DirectiveMatch | None:
    """Parse one line (without its line terminator); ``None`` when it is not a directive."""
    m = _LINE.match(line)
    if m is None or (require_percent and m.group("pct") is None):
        return None
    rest = m.group("rest") or ""
    rules_part, sep, just_part = rest.partition("--")
    raw_ids = [r.strip().upper() for r in rules_part.split(",")]
    if not raw_ids or any(not _RULE_ID.match(r) for r in raw_ids):
        return None
    rule_ids: list[str] = []
    for r in raw_ids:
        if r not in rule_ids:
            rule_ids.append(r)
    justification = just_part.strip() if sep else ""
    start = len(line) - len(line.lstrip(" \t"))
    end = len(line.rstrip(" \t"))
    return DirectiveMatch(
        rule_ids=tuple(rule_ids),
        justification=justification or None,
        start=start,
        end=end,
    )


def scan_directives(text: str, *, require_percent: bool = False) -> tuple[DirectiveMatch, ...]:
    """Every directive line in ``text``, in source order, with offsets relative to ``text``.

    Lines end at ``\\n``; a preceding ``\\r`` is treated as part of the terminator.
    """
    out: list[DirectiveMatch] = []
    if DIRECTIVE_KEYWORD not in text:
        return ()
    pos = 0
    n = len(text)
    while pos <= n:
        nl = text.find("\n", pos)
        line_end = n if nl < 0 else nl
        content_end = line_end - 1 if line_end > pos and text[line_end - 1] == "\r" else line_end
        line = text[pos:content_end]
        if DIRECTIVE_KEYWORD in line:
            d = parse_directive_line(line, require_percent=require_percent)
            if d is not None:
                out.append(
                    DirectiveMatch(
                        rule_ids=d.rule_ids,
                        justification=d.justification,
                        start=pos + d.start,
                        end=pos + d.end,
                    )
                )
        if nl < 0:
            break
        pos = nl + 1
    return tuple(out)
