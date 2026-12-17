"""Helpers that load the LaTeX fixture projects under ``tests/fixtures/tex``."""

from __future__ import annotations

from pathlib import Path

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "tex"

#: (fixture directory relative to FIXTURES, main .tex, main .aux, .bcf or None)
PROJECTS: tuple[tuple[str, str, str, str | None], ...] = (
    ("corpus/natbib_numbers", "main.tex", "main.aux", None),
    ("corpus/biblatex_biber", "main.tex", "main.aux", "main.bcf"),
    ("corpus/biblatex_bibtex", "main.tex", "main.aux", None),
    ("corpus/includes", "main.tex", "main.aux", None),
    ("corpus/thebibliography_manual", "main.tex", "main.aux", None),
    ("corpus/crlf_unicode", "main.tex", "main.aux", None),
    ("arxiv/2403.00032", "main.tex", "main.aux", None),
    ("arxiv/2403.03680", "NPDGPGDE.tex", "NPDGPGDE.aux", None),
)


def load(directory: str) -> dict[str, bytes]:
    """Every file of a fixture project, keyed by its POSIX path relative to the project."""
    root = FIXTURES / directory
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def first_occurrence(keys: tuple[str, ...]) -> tuple[str, ...]:
    """Keys in order of first citation (the order that numbers an unsorted bibliography)."""
    seen: dict[str, None] = {}
    for k in keys:
        seen.setdefault(k, None)
    return tuple(seen)
