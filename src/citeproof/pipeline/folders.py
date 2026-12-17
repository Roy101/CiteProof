"""Which PDF files of a paper's folder are manuscripts.

A paper's folder usually holds the compiled paper (``main.pdf`` next to ``main.tex``) and
figures saved as PDF (``figures/plot.pdf``). Only the first has a reference list. When a folder
is checked and it holds LaTeX sources, a PDF counts as a manuscript only when it lies at the top
of the folder or is named after one of the ``.tex`` files (the output of that file); every
other PDF is skipped and named in a note, never listed as an unreadable input. A folder without
LaTeX sources keeps all its PDFs (for example a folder of papers to check).
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

__all__ = ["skipped_note", "split_folder_pdfs"]


def split_folder_pdfs(folder: Path, files: Sequence[Path]) -> tuple[list[Path], list[Path]]:
    """``(kept, skipped)``: the inputs found in ``folder`` without the PDFs that are not manuscripts.

    Both lists keep the order of ``files``.
    """
    tex_stems = {f.stem.casefold() for f in files if f.suffix.lower() == ".tex"}
    if not tex_stems:
        return list(files), []
    kept: list[Path] = []
    skipped: list[Path] = []
    for f in files:
        if f.suffix.lower() != ".pdf" or f.parent == folder or f.stem.casefold() in tex_stems:
            kept.append(f)
        else:
            skipped.append(f)
    return kept, skipped


def skipped_note(folder: Path, skipped: Sequence[Path], *, limit: int = 5) -> str:
    """One line naming the skipped PDF files (relative to ``folder``)."""
    names = [p.relative_to(folder).as_posix() for p in skipped]
    shown = ", ".join(names[:limit]) + (f" and {len(names) - limit} more" if len(names) > limit else "")
    n = len(names)
    return (
        f"Skipped {n} PDF file{'s' if n != 1 else ''} in subfolders that {'are' if n != 1 else 'is'} not "
        f"the output of a .tex file (figures, most likely): {shown}. Name a PDF to check it anyway."
    )
