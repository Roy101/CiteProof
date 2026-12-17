"""Helpers shared by the reference-grammar tests: the rendered corpus, the expected values from
``corpus.bib`` and a canonical dump of a parse result."""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from citeproof.core.normalize.latex import decode_latex
from citeproof.core.normalize.names import parse_name_list
from citeproof.core.refparse.authors import ParsedReference
from citeproof.formats.bibtex.reader import read_bib

CORPUS = Path(__file__).resolve().parent / "corpus"


@dataclass(frozen=True, slots=True)
class Expected:
    """Values of one ``corpus.bib`` entry as a typeset list prints them."""

    families: tuple[str, ...]
    year: str
    title: str


def _braced(raw: str | None) -> str:
    assert raw is not None
    raw = raw.strip()
    return raw[1:-1] if raw.startswith("{") and raw.endswith("}") else raw


@cache
def expected() -> dict[str, Expected]:
    out: dict[str, Expected] = {}
    for rec in read_bib((CORPUS / "corpus.bib").read_bytes()).records:
        assert rec.key is not None
        f = rec.fields
        families = tuple(p.family or "" for p in parse_name_list(_braced(f["author"].raw)).persons)
        title = decode_latex(_braced(f["title"].raw)).text.replace("{", "").replace("}", "")
        out[rec.key] = Expected(families, _braced(f["year"].raw), title)
    return out


@cache
def rendered() -> dict[str, dict[str, Any]]:
    data: dict[str, dict[str, Any]] = json.loads((CORPUS / "rendered.json").read_text(encoding="utf-8"))
    return data


def same_title(a: str | None, b: str | None) -> bool:
    """Titles equal up to white space, apostrophe form and letter case (styles such as
    ``plain`` change the case of a title; ``vancouver`` keeps it)."""

    def norm(s: str | None) -> str:
        return " ".join((s or "").replace("\N{RIGHT SINGLE QUOTATION MARK}", "'").split()).casefold()

    return norm(a) == norm(b)


def dump(p: ParsedReference) -> list[Any]:
    """A canonical, JSON-serialisable view of a parse (used for determinism checks)."""
    out: list[Any] = [p.style, p.family, p.entry_type, p.year_suffix, p.uncertainty.model_dump(mode="json")]
    for f in p.fields:
        out.append([f.name, f.value, f.span, f.rule_id, f.uncertainty.model_dump(mode="json")])
    if p.authors is not None:
        out.append(
            [
                p.authors.grammar,
                p.authors.truncated,
                p.authors.role,
                p.authors.end,
                [[pp.person.model_dump(mode="json"), pp.span] for pp in p.authors.persons],
            ]
        )
    return out
