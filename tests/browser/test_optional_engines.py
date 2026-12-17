"""Native-only engines are optional: without pypdfium2 the PDF reader says so and falls back to
label and text alignment; without kpsewhich a shipped TeX tree supplies the official styles."""

from __future__ import annotations

from pathlib import Path

import pytest

from citeproof.adapters.pdf import pdfium, plumber
from citeproof.adapters.pdf.pdfium import PdfiumReadError
from citeproof.render.styles import StyleResolver, tex_tree_locator

REPO = Path(__file__).resolve().parents[2]
PAPER = REPO / "tests" / "golden" / "extract_pdf_tex" / "project" / "paper.pdf"


# ----------------------------------------------------------------------------- pypdfium2
def test_pdfium_reports_unavailable_without_pypdfium2(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pdfium, "pdfium", None)
    monkeypatch.setattr(pdfium, "pdfium_version", None)
    assert pdfium.pdfium_versions() == (pdfium.UNAVAILABLE, pdfium.UNAVAILABLE)
    with pytest.raises(PdfiumReadError) as caught:
        pdfium.read_pdfium(PAPER.read_bytes())
    assert caught.value.reason == pdfium.UNAVAILABLE


def test_pdf_reader_says_why_destinations_are_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    def unavailable(_data: bytes, *, max_pages: int | None = None) -> pdfium.PdfiumInfo:
        raise PdfiumReadError(pdfium.UNAVAILABLE)

    monkeypatch.setattr(plumber, "read_pdfium", unavailable)
    raw = plumber.read_pdf(PAPER.read_bytes())
    codes = [d.code for d in raw.diagnostics]
    assert "engine.unavailable" in codes
    diag = next(d for d in raw.diagnostics if d.code == "engine.unavailable")
    assert dict(diag.args)["engine"] == "pypdfium2"
    assert "labels and text" in dict(diag.args)["reason"]
    assert raw.pages  # the text is still read
    assert not raw.destinations


def test_pdf_reader_with_pypdfium2_reads_destinations() -> None:
    assert pdfium.PDFIUM_AVAILABLE
    raw = plumber.read_pdf(PAPER.read_bytes())
    assert "engine.unavailable" not in [d.code for d in raw.diagnostics]


# ----------------------------------------------------------------------------- TeX tree
def _tree(tmp: Path) -> Path:
    root = tmp / "texmf"
    for rel, data in {
        "bibtex/bst/base/plain.bst": b"ENTRY { author } {} { label }\n",
        "bibtex/bst/zz/plain.bst": b"shadow\n",
        "bibtex/bst/natbib/plainnat.bst": b"natbib\n",
    }.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return root


def test_tex_tree_locator_finds_styles_in_sorted_order(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    locate = tex_tree_locator(root)
    found = locate("plain")
    assert found.path == str(root / "bibtex/bst/base/plain.bst")
    assert locate("plainnat").path is not None
    missing = locate("IEEEtran")
    assert missing.path is None and not missing.tool_missing
    assert "not installed" in str(missing.reason)


def test_tex_tree_locator_without_a_tree_is_like_no_tex(tmp_path: Path) -> None:
    found = tex_tree_locator(tmp_path / "absent")("plain")
    assert found.path is None and found.tool_missing
    assert "no TeX installation" in str(found.reason)


def test_tex_tree_locator_validates_names(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        tex_tree_locator(_tree(tmp_path))("../plain")


def test_resolver_over_a_tex_tree_gives_official_style_refs(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    resolved = StyleResolver(bst_locator=tex_tree_locator(root)).resolve("plain")
    assert resolved.ref.source == "kpsewhich"
    assert resolved.ref.sha256 is not None
    unavailable = StyleResolver(bst_locator=tex_tree_locator(tmp_path / "none")).resolve("plain")
    assert "no TeX installation" in unavailable.reason  # type: ignore[union-attr]
