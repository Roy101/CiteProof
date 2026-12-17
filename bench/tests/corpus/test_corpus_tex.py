"""bibtex and pdflatex in the sandbox: rendering and byte-identical PDFs."""

from __future__ import annotations

import pytest
from citeproof_bench.generators import compile as tex

BIB = b"""@article{smith2020,
  author = {Smith, John and M\xc3\xbcller, Anna},
  title = {A study of graphs},
  journal = {Journal of Graphs},
  volume = {5},
  pages = {10--20},
  year = {2020},
  doi = {10.1000/xyz},
}
"""
DOC = (
    b"\\documentclass{article}\n\\usepackage[T1]{fontenc}\n\\usepackage{url}\n\\usepackage[numbers]{natbib}\n"
    b"\\begin{document}\n\\nocite{*}\n\\bibliographystyle{plainnat}\n\\bibliography{refs}\n\\end{document}\n"
)


@pytest.fixture(scope="module")
def tools() -> tex.TexTools:
    t = tex.TexTools()
    if not t.available:
        pytest.skip("TeX Live or the sandbox is unavailable")
    return t


@pytest.mark.tex
@pytest.mark.sandbox
@pytest.mark.parametrize("style", tex.BST_STYLES)
def test_every_style_renders(tools: tex.TexTools, style: str) -> None:
    result = tex.render_bbl(tools, BIB, style)
    assert result.ok and result.output is not None
    text = result.output.decode("utf-8")
    assert "smith2020" in text and "graphs" in text.lower()


@pytest.mark.tex
@pytest.mark.sandbox
def test_pdf_is_reproducible(tools: tex.TexTools) -> None:
    bbl = tex.render_bbl(tools, BIB, "plainnat")
    assert bbl.output is not None
    one = tex.compile_pdf(tools, DOC, bbl.output)
    two = tex.compile_pdf(tools, DOC, bbl.output)
    assert one.ok and one.output is not None and one.output.startswith(b"%PDF")
    assert one.output == two.output


@pytest.mark.tex
@pytest.mark.sandbox
def test_unknown_style_is_reported(tools: tex.TexTools) -> None:
    result = tex.render_bbl(tools, BIB, "no-such-style-xyz")
    assert not result.ok and result.reason and "not found" in result.reason
