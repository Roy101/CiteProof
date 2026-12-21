"""Detection of plain-text lists: the .txt hint, Word/OpenDocument containers, UTF-16 text."""

from __future__ import annotations

import pytest

from citeproof.errors import UnsupportedFormatError
from citeproof.formats.detect import detect_format
from citeproof.model.enums import InputFormat, InputRole
from tests.unit.formats_bibtex.corpus import DETECT
from tests.unit.formats_reflist.helpers import APA, docx, odt, zip_bytes

LIST = ("\n".join(APA) + "\n").encode()


def test_txt_name_makes_plain_text_a_reference_list() -> None:
    d = detect_format(LIST, "refs.txt")
    assert (d.format, d.role, d.variant) == (InputFormat.REFLIST, InputRole.BIBLIOGRAPHY, "text")
    assert detect_format((DETECT / "unknown.txt").read_bytes(), "unknown.txt").format is InputFormat.REFLIST


def test_txt_with_bibtex_content_stays_bibtex() -> None:
    data = b"@article{a, title={T}, author={A}, year={2019}}\n"
    assert detect_format(data, "refs.txt").format is InputFormat.BIBTEX


def test_plain_text_without_a_name_still_raises() -> None:
    with pytest.raises(UnsupportedFormatError):
        detect_format(LIST)


@pytest.mark.parametrize("bom", [b"\xff\xfe", b""])
def test_utf16_txt_is_a_reference_list(bom: bytes) -> None:
    d = detect_format(bom + "\n".join(APA).encode("utf-16-le"), "refs.txt")
    assert (d.format, d.variant) == (InputFormat.REFLIST, "utf-16-le")
    d = detect_format(b"\xfe\xff" + "\n".join(APA).encode("utf-16-be"), "refs.txt")
    assert d.variant == "utf-16-be"


def test_utf16_bib_still_raises() -> None:
    with pytest.raises(UnsupportedFormatError):
        detect_format(b"\xff\xfe" + "@article{a,}".encode("utf-16-le"), "refs.bib")


def test_word_and_opendocument_files() -> None:
    assert detect_format(docx("x"), "refs.docx").variant == "docx"
    assert detect_format(docx("x"), "renamed.bin").variant == "docx"
    d = detect_format(odt("x"), "refs.odt")
    assert (d.format, d.variant) == (InputFormat.REFLIST, "odt")


def test_other_zip_files_are_refused() -> None:
    with pytest.raises(UnsupportedFormatError):
        detect_format(zip_bytes({"a.txt": b"x"}), "archive.zip")


# -------------------------------------------------------------------------------- edge cases
@pytest.mark.parametrize(
    "extra",
    [
        "Knuth, D. E. (1984). \\emph{The TeXbook}. Addison-Wesley.",
        "@NatGeo (National Geographic). (2020). Photo of the day [Tweet]. Twitter.",
        "Adobe (2008). Portable document format %PDF-1.7 (ISO 32000-1).",
        "@article{key, title={T}}",
    ],
)
def test_a_pasted_list_is_never_sniffed(extra: str) -> None:
    data = (extra + "\n" + "\n".join(APA) + "\n").encode("utf-8")
    d = detect_format(data, "pasted-references.txt")
    assert (d.format, d.variant) == (InputFormat.REFLIST, "text")


@pytest.mark.parametrize(
    "extra",
    [
        "Knuth, D. E. (1984). \\emph{The TeXbook}. Addison-Wesley.",
        "@NatGeo (National Geographic). (2020). Photo of the day [Tweet]. Twitter.",
        "Adobe (2008). Portable document format %PDF-1.7 (ISO 32000-1).",
    ],
)
def test_a_named_txt_list_needs_a_real_signature_to_be_another_format(extra: str) -> None:
    data = ("\n".join(APA[:1]) + "\n" + extra + "\n" + "\n".join(APA[1:]) + "\n").encode("utf-8")
    assert detect_format(data, "refs.txt").format is InputFormat.REFLIST


def test_a_txt_file_starting_with_pdf_magic_is_still_a_pdf() -> None:
    assert detect_format(b"%PDF-1.7\n%binary", "paper.txt").format is InputFormat.PDF
