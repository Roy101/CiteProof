"""Uploads of the web forms: loose files and zipped LaTeX projects, read in memory with
path checks and size and count limits."""

from __future__ import annotations

import io
import stat
import zipfile

import pytest

from citeproof.errors import InputError, UnsupportedFormatError
from citeproof.web.uploads import UploadBatch, UploadLimits, collect_uploads, project_name_for, read_archive
from tests.e2e.web_core.helpers import zip_bytes


def test_loose_files_keep_their_base_name_and_are_sorted() -> None:
    batch = collect_uploads([("C:\\Users\\me\\paper\\refs.bib", b"@misc{a}"), ("main.tex", b"x"), ("", b"")])
    assert batch.files == (("main.tex", b"x"), ("refs.bib", b"@misc{a}"))
    assert batch.archives == () and batch.skipped == ()
    assert batch.total_bytes == 9


def test_archive_drops_a_single_top_folder_and_lists_skipped_members() -> None:
    data = zip_bytes(
        [
            ("paper/main.tex", b"tex"),
            ("paper/sections/intro.tex", b"intro"),
            ("paper/refs.bib", b"bib"),
            ("paper/fig.pdf", b"%PDF"),
            ("paper/fig.png", b"png"),
            ("paper/.git/config", b"x"),
        ]
    )
    batch = collect_uploads([("paper.zip", data)])
    assert [p for p, _ in batch.files] == ["fig.pdf", "main.tex", "refs.bib", "sections/intro.tex"]
    assert batch.skipped == (".git/config", "fig.png")
    assert batch.archives == ("paper.zip",)
    assert project_name_for(batch) == "paper"


def test_archive_without_a_common_top_folder_keeps_its_paths() -> None:
    batch = collect_uploads([("p.zip", zip_bytes([("main.tex", b"t"), ("bib/refs.bib", b"b")]))])
    assert [p for p, _ in batch.files] == ["bib/refs.bib", "main.tex"]


@pytest.mark.parametrize(
    "name",
    ["../evil.bib", "paper/../../evil.bib", "/etc/evil.bib", "C:/evil.bib", "..\\evil.bib"],
)
def test_zip_slip_members_refuse_the_whole_archive(name: str) -> None:
    data = zip_bytes([("ok.bib", b"@misc{a}"), (name, b"@misc{b}")])
    with pytest.raises(InputError):
        collect_uploads([("evil.zip", data)])


def test_symbolic_links_in_archives_are_skipped() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("refs.bib", b"@misc{a}")
        link = zipfile.ZipInfo("passwd.bib")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(link, "/etc/passwd")
    batch = collect_uploads([("p.zip", buffer.getvalue())])
    assert [p for p, _ in batch.files] == ["refs.bib"]
    assert batch.skipped == ("passwd.bib",)


def test_encrypted_members_are_refused() -> None:
    data = bytearray(zip_bytes([("refs.bib", b"@misc{a}")]))
    # set the "encrypted" flag bit in the local and central headers
    for signature, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        at = data.find(signature)
        data[at + offset] |= 0x1
    with pytest.raises(InputError, match="encrypted"):
        collect_uploads([("p.zip", bytes(data))])


def test_member_count_file_count_and_size_limits() -> None:
    many = zip_bytes([(f"f{i}.png", b"x") for i in range(30)])
    with pytest.raises(InputError, match="lists 30 entries"):
        read_archive(many, "many.zip", UploadLimits(max_members=20), budget=10**6)

    files = zip_bytes([(f"f{i}.bib", b"x") for i in range(6)])
    with pytest.raises(InputError, match="more than 5 input files"):
        collect_uploads([("files.zip", files)], UploadLimits(max_files=5))

    with pytest.raises(InputError, match="more than 1 input files"):
        collect_uploads([("a.bib", b"x"), ("b.bib", b"y")], UploadLimits(max_files=1))

    big = b"%" * 5000
    with pytest.raises(InputError, match="larger than the limit"):
        collect_uploads([("big.bib", big)], UploadLimits(max_text_bytes=4096))
    with pytest.raises(InputError, match="for one check"):
        collect_uploads([("a.bib", big), ("b.bib", big)], UploadLimits(max_total_bytes=8000))


def test_a_member_that_inflates_beyond_its_declared_size_is_stopped() -> None:
    data = bytearray(zip_bytes([("big.bib", b"%" * 100_000)]))
    # lie about the uncompressed size in the central directory (a crafted archive)
    at = data.find(b"PK\x01\x02")
    data[at + 24 : at + 28] = (10).to_bytes(4, "little")
    with pytest.raises(InputError):
        collect_uploads([("lying.zip", bytes(data))], UploadLimits(max_text_bytes=50_000))


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("style.bst", "citation style"),
        ("style.csl", "citation style"),
        ("paper.doc", "cannot be read"),
        ("paper.rtf", "cannot be read"),
        ("paper.md", "not a supported input"),
    ],
)
def test_unsupported_files_are_refused(name: str, message: str) -> None:
    with pytest.raises(UnsupportedFormatError, match=message):
        collect_uploads([(name, b"x")])


def test_nothing_uploaded_and_duplicates_are_refused() -> None:
    with pytest.raises(InputError, match="no files were uploaded"):
        collect_uploads([("", b"")])
    with pytest.raises(InputError, match="twice"):
        collect_uploads([("refs.bib", b"a"), ("REFS.bib", b"b")])
    with pytest.raises(InputError, match="not a readable"):
        collect_uploads([("x.zip", b"not a zip")])
    with pytest.raises(InputError, match="contains no"):
        collect_uploads([("x.zip", zip_bytes([("a.png", b"x")]))])


def test_project_names() -> None:
    assert project_name_for(UploadBatch((("refs.bib", b""), ("paper.tex", b"")))) == "paper"
    assert project_name_for(UploadBatch((("my refs (v2).bib", b""),))) == "my-refs-v2"
    assert project_name_for(UploadBatch((("...bib", b""),))) == "check"
    assert project_name_for(UploadBatch((), archives=("Thesis Final.zip",))) == "Thesis-Final"
