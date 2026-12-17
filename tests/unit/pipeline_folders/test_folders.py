"""Figure PDFs of a paper's folder are not manuscripts (they are skipped and named in a note)."""

from __future__ import annotations

from pathlib import Path

from citeproof.browser.runner import find_inputs
from citeproof.cli.common import expand_inputs
from citeproof.pipeline.folders import skipped_note, split_folder_pdfs

TOP = Path("/paper")


def _paths(*names: str) -> list[Path]:
    return [TOP / n for n in names]


def test_figure_pdfs_in_subfolders_are_skipped() -> None:
    files = _paths("main.tex", "main.pdf", "refs.bib", "figures/plot.pdf", "figures/flow.PDF")
    kept, skipped = split_folder_pdfs(TOP, files)
    assert kept == _paths("main.tex", "main.pdf", "refs.bib")
    assert skipped == _paths("figures/plot.pdf", "figures/flow.PDF")


def test_the_output_of_a_tex_file_in_a_subfolder_is_kept() -> None:
    files = _paths("paper/Main.tex", "paper/main.pdf", "paper/figs/a.pdf", "slides.pdf")
    kept, skipped = split_folder_pdfs(TOP, files)
    assert kept == _paths("paper/Main.tex", "paper/main.pdf", "slides.pdf")
    assert skipped == _paths("paper/figs/a.pdf")


def test_a_folder_without_latex_sources_keeps_every_pdf() -> None:
    files = _paths("a/one.pdf", "b/two.pdf", "refs.bib")
    assert split_folder_pdfs(TOP, files) == (files, [])


def test_the_note_names_the_files() -> None:
    one = skipped_note(TOP, _paths("figures/plot.pdf"))
    assert one.startswith("Skipped 1 PDF file in subfolders that is not the output of a .tex file")
    assert "figures/plot.pdf" in one
    many = skipped_note(TOP, _paths(*(f"f/{i}.pdf" for i in range(7))))
    assert "Skipped 7 PDF files" in many and "and 2 more" in many


def _folder(tmp_path: Path) -> Path:
    root = tmp_path / "paper"
    (root / "figures").mkdir(parents=True)
    (root / "main.tex").write_text("\\cite{a}\\bibliography{refs}", encoding="utf-8")
    (root / "refs.bib").write_text("@misc{a, title={A}}", encoding="utf-8")
    (root / "main.pdf").write_bytes(b"%PDF-1.4\n")
    (root / "figures" / "plot.pdf").write_bytes(b"%PDF-1.4\n")
    return root


def test_the_command_line_skips_figures_with_a_note(tmp_path: Path) -> None:
    root = _folder(tmp_path)
    notes: list[str] = []
    files = expand_inputs([str(root)], tmp_path, notes=notes)
    assert [f.relative_to(root).as_posix() for f in files] == ["main.pdf", "main.tex", "refs.bib"]
    assert len(notes) == 1 and "figures/plot.pdf" in notes[0]
    # a figure named on the command line is still checked
    named = expand_inputs([str(root / "figures" / "plot.pdf")], tmp_path)
    assert named == (root / "figures" / "plot.pdf",)


def test_the_browser_edition_finds_the_same_inputs(tmp_path: Path) -> None:
    root = _folder(tmp_path)
    kept, skipped = split_folder_pdfs(root, find_inputs(root))
    assert [f.relative_to(root).as_posix() for f in kept] == ["main.pdf", "main.tex", "refs.bib"]
    assert [f.relative_to(root).as_posix() for f in skipped] == ["figures/plot.pdf"]
