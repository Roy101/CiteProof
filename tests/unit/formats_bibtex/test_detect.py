"""Content-based format detection (FR-002): every format, wrong/missing extensions, failures."""

from __future__ import annotations

import pytest

from citeproof.errors import UnsupportedFormatError
from citeproof.formats.detect import (
    ROLE_BY_FORMAT,
    detect_bbl_backend,
    detect_bib_dialect,
    detect_format,
    role_for,
)
from citeproof.model.enums import InputFormat, InputRole
from tests.unit.formats_bibtex.corpus import BIB_FIXTURES, DETECT, FIXTURES


@pytest.mark.parametrize(
    ("name", "fmt", "variant"),
    [
        ("paper.tex", InputFormat.LATEX, None),
        ("chapter_fragment.tex", InputFormat.LATEX, None),
        ("paper.aux", InputFormat.AUX, None),
        ("biblatex.aux", InputFormat.AUX, None),
        ("bibtex_generated.bbl", InputFormat.BBL, "bibtex"),
        ("biber_generated.bbl", InputFormat.BBL, "biber"),
        ("mystyle.bst", InputFormat.BST, None),
        ("style.csl", InputFormat.CSL, None),
        ("paper.bcf", InputFormat.BCF, None),
        ("minimal.pdf", InputFormat.PDF, None),
        ("biblatex_no_ext", InputFormat.BIBLATEX, "biblatex"),
        ("bibtex_named.tex", InputFormat.BIBTEX, "bibtex"),  # wrong extension: content wins
    ],
)
def test_detects_each_format(name: str, fmt: InputFormat, variant: str | None) -> None:
    d = detect_format((DETECT / name).read_bytes(), name)
    assert (d.format, d.variant) == (fmt, variant)
    assert d.role is ROLE_BY_FORMAT[fmt]


@pytest.mark.parametrize(
    "name", ["paper.tex", "paper.aux", "biber_generated.bbl", "mystyle.bst", "style.csl"]
)
@pytest.mark.parametrize("given_name", [None, "renamed.bib", "renamed.pdf", "noext"])
def test_extension_never_overrides_content(name: str, given_name: str | None) -> None:
    data = (DETECT / name).read_bytes()
    assert detect_format(data, given_name).format is detect_format(data, name).format


@pytest.mark.parametrize("path", BIB_FIXTURES, ids=lambda p: p.name)
def test_bib_fixtures_detect_as_bib(path: object) -> None:
    from pathlib import Path

    assert isinstance(path, Path)
    data = path.read_bytes()
    d = detect_format(data, path.name)
    assert d.role is InputRole.BIBLIOGRAPHY
    expected = InputFormat.BIBLATEX if path.name == "crossref_xdata.bib" else InputFormat.BIBTEX
    assert d.format is expected
    # the same holds without a file name, unless the content has no entry at all
    if b"@" in data:
        assert detect_format(data).format is expected


def test_inconclusive_content_uses_the_extension_hint() -> None:
    assert detect_format(b"", "refs.bib").format is InputFormat.BIBTEX
    assert detect_format(b"% only comments\n", "refs.bib").format is InputFormat.BIBTEX
    assert detect_format(b"", "paper.tex").format is InputFormat.LATEX
    assert detect_format(b"", "x.aux").format is InputFormat.AUX
    assert detect_format(b"", "x.bbl").role is InputRole.COMPILED_ARTIFACT


@pytest.mark.parametrize(
    ("data", "name"),
    [
        ((DETECT / "unknown.txt").read_bytes(), None),  # plain text without a .txt name
        (b"", None),
        (b"", "empty.bst"),  # an empty style program is not a style
        (b"\x00\x01\x02binary", "blob.bib"),
        (b'<?xml version="1.0"?><html/>', "page.xml"),
        (b"\x89PNG\r\n\x1a\n" + b"\x00" * 8, "image.png"),
    ],
)
def test_undetectable_input_raises_naming_the_file(data: bytes, name: str | None) -> None:
    with pytest.raises(UnsupportedFormatError) as exc:
        detect_format(data, name)
    assert (name or "<input>") in str(exc.value)
    assert exc.value.exit_code == 3


def test_pdf_magic_after_leading_junk() -> None:
    assert detect_format(b"\r\n  %PDF-1.7\n...").format is InputFormat.PDF


def test_latin1_bytes_do_not_break_detection() -> None:
    data = (FIXTURES / "latin1.bib").read_bytes()
    assert detect_format(data).format is InputFormat.BIBTEX


def test_bib_dialect_signals() -> None:
    assert detect_bib_dialect("@article{k, title={x}, journal={J}}") == "bibtex"
    assert detect_bib_dialect("@article{k, title={x}, journaltitle={J}}") == "biblatex"
    assert detect_bib_dialect("@online{k, title={x}}") == "biblatex"
    assert detect_bib_dialect("@article{k,\n  Date = {2020-01-02}\n}") == "biblatex"
    # a field value mentioning a biblatex field name is not a field
    assert detect_bib_dialect("@article{k, note={the date = field}}") == "bibtex"


def test_bbl_backend() -> None:
    assert (
        detect_bbl_backend("\\begin{thebibliography}{9}\n\\bibitem{a} A.\n\\end{thebibliography}") == "bibtex"
    )
    assert detect_bbl_backend("\\refsection{0}\n\\entry{a}{article}{}{}\n\\endentry") == "biber"
    assert detect_bbl_backend("nothing") is None


def test_roles_cover_every_format() -> None:
    assert set(ROLE_BY_FORMAT) == set(InputFormat)
    assert role_for(InputFormat.PDF) is InputRole.MANUSCRIPT
    assert role_for(InputFormat.CSL) is InputRole.STYLE
