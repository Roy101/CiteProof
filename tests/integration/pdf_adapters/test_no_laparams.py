"""pdfminer layout analysis is never enabled in the PDF adapters (AST scan).

``LAParams`` groups text boxes with distance ties broken by object identity, so its output is
not deterministic. The scan rejects any reference to the name ``LAParams`` (import, call or
attribute) and any ``laparams=`` keyword whose value is not the literal ``None``.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCANNED_DIRS = (
    ROOT / "src" / "citeproof" / "adapters" / "pdf",
    ROOT / "src" / "citeproof" / "extract" / "pdf",
)


#: Callables of pdfplumber and pdfminer that accept a ``laparams`` argument; forwarding
#: ``**kwargs`` into one of them could enable layout analysis.
LAPARAMS_CALLEES = frozenset(
    {
        "open",
        "PDF",
        "__init__",
        "PDFLayoutAnalyzer",
        "PDFPageAggregator",
        "PDFConverter",
        "TextConverter",
        "HTMLConverter",
        "XMLConverter",
        "HOCRConverter",
        "extract_text",
        "extract_text_to_fp",
        "extract_pages",
    }
)


def _callee_name(func: ast.expr) -> str:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def laparams_violations(source: str, filename: str = "<string>") -> list[str]:
    """Every construct in ``source`` that could construct or enable ``LAParams``."""
    out: list[str] = []
    tree = ast.parse(source, filename=filename)
    for node in ast.walk(tree):
        where = f"{filename}:{getattr(node, 'lineno', 0)}"
        if isinstance(node, ast.Name) and node.id == "LAParams":
            out.append(f"{where}: name LAParams")
        elif isinstance(node, ast.Attribute) and node.attr == "LAParams":
            out.append(f"{where}: attribute LAParams")
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                if alias.name.rsplit(".", 1)[-1] == "LAParams":
                    out.append(f"{where}: import LAParams")
        elif isinstance(node, ast.Call):
            for kw in node.keywords:
                if kw.arg is None and _callee_name(node.func) in LAPARAMS_CALLEES:
                    out.append(f"{where}: **kwargs could carry laparams")
                elif (
                    kw.arg is not None
                    and kw.arg.lower() == "laparams"
                    and not (isinstance(kw.value, ast.Constant) and kw.value.value is None)
                ):
                    out.append(f"{where}: laparams is not the literal None")
        elif isinstance(node, ast.Constant) and node.value == "LAParams":
            out.append(f"{where}: string LAParams (getattr/import_module)")
    return out


def _files() -> list[Path]:
    return sorted(p for d in SCANNED_DIRS for p in d.rglob("*.py"))


def test_scan_covers_the_reader_modules() -> None:
    names = {p.relative_to(ROOT).as_posix() for p in _files()}
    assert "src/citeproof/adapters/pdf/plumber.py" in names
    assert "src/citeproof/adapters/pdf/pdfium.py" in names
    assert "src/citeproof/extract/pdf/raw.py" in names


@pytest.mark.parametrize("path", _files(), ids=lambda p: p.relative_to(ROOT).as_posix())
def test_no_code_path_constructs_laparams(path: Path) -> None:
    assert laparams_violations(path.read_text(encoding="utf-8"), path.name) == []


def test_the_reader_passes_laparams_none_explicitly() -> None:
    source = (SCANNED_DIRS[0] / "plumber.py").read_text(encoding="utf-8")
    calls = [
        kw
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        for kw in node.keywords
        if kw.arg == "laparams"
    ]
    assert len(calls) >= 2  # pdfplumber.open(...) and the glyph device
    assert all(isinstance(kw.value, ast.Constant) and kw.value.value is None for kw in calls)


@pytest.mark.parametrize(
    "snippet",
    [
        "from pdfminer.layout import LAParams\n",
        "import pdfminer.layout\nx = pdfminer.layout.LAParams()\n",
        "import pdfplumber\npdfplumber.open(f, laparams={})\n",
        "import pdfplumber\npdfplumber.open(f, laparams=cfg)\n",
        "import pdfplumber\npdfplumber.open(f, **opts)\n",
        "class D(PDFLayoutAnalyzer):\n    def __init__(self, **kw):\n        super().__init__(**kw)\n",
        "import importlib\ngetattr(importlib.import_module('pdfminer.layout'), 'LAParams')\n",
    ],
)
def test_scan_detects_violations(snippet: str) -> None:
    assert laparams_violations(snippet) != []


def test_scan_accepts_laparams_none_and_unrelated_forwarding() -> None:
    assert laparams_violations("import pdfplumber\npdfplumber.open(f, laparams=None)\n") == []
    assert laparams_violations("def f(*a, **k):\n    return super().render_char(*a, **k)\n") == []
