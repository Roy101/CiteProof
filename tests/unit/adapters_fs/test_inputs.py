"""adapters.fs.inputs: size limits, symlink escape, artifact ids, decoding ."""

from __future__ import annotations

import codecs
import hashlib
import os
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from citeproof.adapters.fs.inputs import (
    InputLimits,
    decode_text,
    encode_text,
    read_input,
    read_inputs,
    resolve_input_path,
)
from citeproof.errors import InputError
from citeproof.model.document import InputArtifact
from citeproof.model.enums import InputFormat, InputRole

BIB = b"@article{a, title={T}}\n"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "sub").mkdir(parents=True)
    (root / "refs.bib").write_bytes(BIB)
    (root / "sub" / "paper.tex").write_bytes(b"\\cite{a}\n")
    (tmp_path / "outside.bib").write_bytes(b"@misc{secret}\n")
    (tmp_path / "outside_dir").mkdir()
    (tmp_path / "outside_dir" / "x.bib").write_bytes(b"@misc{x}\n")
    return root


# -- identity -------------------------------------------------------------------------------------


def test_artifact_id_is_sha256_and_path_is_project_relative(project: Path) -> None:
    raw = read_input(project, "refs.bib")
    assert raw.artifact_id == hashlib.sha256(BIB).hexdigest()
    assert raw.rel_path == "refs.bib"
    assert raw.data == BIB
    assert raw.size == len(BIB)
    nested = read_input(project, project / "sub" / "paper.tex")  # absolute path inside the root
    assert nested.rel_path == "sub/paper.tex"
    # usable in the model (RelPath rejects absolute paths)
    art = InputArtifact(
        artifact_id=raw.artifact_id,
        path=raw.rel_path,
        format=InputFormat.BIBTEX,
        role=InputRole.BIBLIOGRAPHY,
        size=raw.size,
    )
    assert art.path == "refs.bib"


def test_same_bytes_same_id_after_move(project: Path, tmp_path: Path) -> None:
    other = tmp_path / "moved"
    other.mkdir()
    (other / "renamed.bib").write_bytes(BIB)
    assert read_input(other, "renamed.bib").artifact_id == read_input(project, "refs.bib").artifact_id


def test_lexical_normalization_inside_root(project: Path) -> None:
    assert read_input(project, "sub/../refs.bib").rel_path == "refs.bib"
    assert read_input(project, "./sub//paper.tex").rel_path == "sub/paper.tex"


def test_read_inputs_sorted_and_deduplicated(project: Path) -> None:
    (project / "b.bib").write_bytes(b"@misc{b}\n")
    out = read_inputs(project, ["sub/paper.tex", "refs.bib", "b.bib", "./refs.bib"])
    assert [r.rel_path for r in out] == sorted(
        ["sub/paper.tex", "refs.bib", "b.bib"],
        key=lambda p: hashlib.sha256((project / p).read_bytes()).hexdigest(),
    )
    assert [r.artifact_id for r in out] == sorted(r.artifact_id for r in out)
    # same content under two names: both kept, ordered by path
    (project / "copy.bib").write_bytes(BIB)
    twins = [r.rel_path for r in read_inputs(project, ["refs.bib", "copy.bib"])]
    assert twins == ["copy.bib", "refs.bib"]


# -- escapes --------------------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["../outside.bib", "sub/../../outside.bib"])
def test_lexical_escape_rejected(project: Path, path: str) -> None:
    with pytest.raises(InputError, match="outside the project root"):
        read_input(project, path)


def test_absolute_path_outside_rejected(project: Path, tmp_path: Path) -> None:
    with pytest.raises(InputError, match="outside the project root"):
        read_input(project, tmp_path / "outside.bib")
    with pytest.raises(InputError, match="outside the project root"):
        read_input(project, "/etc/passwd")


@pytest.mark.posix
def test_symlink_file_escape_rejected(project: Path, tmp_path: Path) -> None:
    (project / "evil.bib").symlink_to(tmp_path / "outside.bib")
    with pytest.raises(InputError, match="symlink that escapes the project root"):
        read_input(project, "evil.bib")


@pytest.mark.posix
def test_symlink_dir_escape_rejected(project: Path, tmp_path: Path) -> None:
    (project / "linkdir").symlink_to(tmp_path / "outside_dir", target_is_directory=True)
    with pytest.raises(InputError, match="escapes the project root"):
        read_input(project, "linkdir/x.bib")


@pytest.mark.posix
def test_absolute_symlink_to_etc_rejected(project: Path) -> None:
    (project / "passwd.bib").symlink_to("/etc/passwd")
    with pytest.raises(InputError, match="escapes"):
        read_input(project, "passwd.bib")


@pytest.mark.posix
def test_symlink_inside_root_allowed(project: Path) -> None:
    (project / "alias.bib").symlink_to("refs.bib")
    raw = read_input(project, "alias.bib")
    assert raw.rel_path == "alias.bib"
    assert raw.data == BIB


@pytest.mark.posix
def test_symlinked_project_root_is_fine(project: Path, tmp_path: Path) -> None:
    alias = tmp_path / "alias_root"
    alias.symlink_to(project, target_is_directory=True)
    assert read_input(alias, "refs.bib").rel_path == "refs.bib"
    assert read_input(alias, alias / "sub" / "paper.tex").rel_path == "sub/paper.tex"


@pytest.mark.posix
def test_symlink_loop_and_missing(project: Path) -> None:
    (project / "loop1").symlink_to("loop2")
    (project / "loop2").symlink_to("loop1")
    with pytest.raises(InputError):
        read_input(project, "loop1")
    with pytest.raises(InputError, match="does not exist"):
        read_input(project, "missing.bib")
    (project / "dangling.bib").symlink_to("nowhere.bib")
    with pytest.raises(InputError, match="does not exist"):
        read_input(project, "dangling.bib")


@pytest.mark.posix
def test_non_regular_files_rejected(project: Path) -> None:
    with pytest.raises(InputError, match="not a regular file"):
        read_input(project, "sub")
    fifo = project / "pipe.bib"
    os.mkfifo(fifo)
    with pytest.raises(InputError, match="not a regular file"):
        read_input(project, "pipe.bib")


def test_bad_paths_and_root(project: Path, tmp_path: Path) -> None:
    for bad in ("", "a\x00b", "."):
        with pytest.raises(InputError):
            read_input(project, bad)
    with pytest.raises(InputError, match="does not exist"):
        read_input(tmp_path / "no-root", "refs.bib")
    with pytest.raises(InputError, match="not a directory"):
        read_input(project / "refs.bib", "refs.bib")


def test_resolve_input_path(project: Path) -> None:
    real, rel = resolve_input_path(project, "sub/paper.tex")
    assert real == (project / "sub" / "paper.tex").resolve()
    assert rel == "sub/paper.tex"


# -- size limits ----------------------------------------------------------------------------------


def test_oversized_file_rejected(project: Path) -> None:
    limits = InputLimits(max_bytes=100, max_pdf_bytes=1000)
    (project / "big.bib").write_bytes(b"%" * 101)
    (project / "ok.bib").write_bytes(b"%" * 100)
    with pytest.raises(InputError, match="exceeds the size limit of 100 bytes"):
        read_input(project, "big.bib", limits)
    assert read_input(project, "ok.bib", limits).size == 100


def test_pdf_limit_applies_to_pdf_magic(project: Path) -> None:
    limits = InputLimits(max_bytes=100, max_pdf_bytes=1000)
    (project / "paper.pdf").write_bytes(b"%PDF-1.7\n" + b"0" * 500)
    assert read_input(project, "paper.pdf", limits).size == 509
    (project / "huge.pdf").write_bytes(b"%PDF-1.7\n" + b"0" * 1000)
    with pytest.raises(InputError, match="1000 bytes"):
        read_input(project, "huge.pdf", limits)
    # a text file pretending to be large is not let through by renaming it .pdf
    (project / "fake.pdf").write_bytes(b"x" * 500)
    with pytest.raises(InputError, match="100 bytes"):
        read_input(project, "fake.pdf", limits)


def test_sparse_oversized_file_rejected_without_reading(project: Path) -> None:
    # A file far above the limit is refused by its size before any byte is read. The file is
    # small in absolute terms (1 MiB against a 4 KiB limit): NTFS reserves the full length of
    # an extended file, so a very large one would fill the disk on Windows.
    path = project / "sparse.bib"
    with path.open("wb") as fh:
        fh.truncate(1024 * 1024)
    limits = InputLimits(max_bytes=4096, max_pdf_bytes=4096)
    with pytest.raises(InputError, match="exceeds the size limit of 4096 bytes"):
        read_input(project, "sparse.bib", limits)


def test_limits_validation() -> None:
    with pytest.raises(ValueError):
        InputLimits(max_bytes=-1)


# -- decoding -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "text", "encoding", "fallback"),
    [
        (b"plain ascii", "plain ascii", "utf-8", False),
        ("Erd\u0151s, M\u00fcller".encode(), "Erd\u0151s, M\u00fcller", "utf-8", False),
        (codecs.BOM_UTF8 + "M\u00fcller".encode(), "M\u00fcller", "utf-8-sig", False),
        (codecs.BOM_UTF16_LE + "M\u00fcller".encode("utf-16-le"), "M\u00fcller", "utf-16-le", False),
        (codecs.BOM_UTF16_BE + "M\u00fcller".encode("utf-16-be"), "M\u00fcller", "utf-16-be", False),
        ("M\u00fcller, J\u00f6rg".encode("latin-1"), "M\u00fcller, J\u00f6rg", "latin-1", True),
        (b"\x93smart\x94 quotes \xe9", "\u201csmart\u201d quotes \u00e9", "cp1252", True),
        (b"\x81 undefined in cp1252", "\x81 undefined in cp1252", "latin-1", True),
        # mostly UTF-8 with one stray byte: kept as a lone surrogate
        ("\u00fc\u00f6\u00e4 ok ".encode() + b"\xff", "\u00fc\u00f6\u00e4 ok \udcff", "utf-8", True),
    ],
)
def test_decode_text(data: bytes, text: str, encoding: str, fallback: bool) -> None:
    dec = decode_text(data)
    assert (dec.text, dec.encoding, dec.fallback) == (text, encoding, fallback)
    assert encode_text(dec.text, dec.encoding) == data


def test_broken_bom_inputs_fall_through() -> None:
    data = codecs.BOM_UTF8 + b"caf\xe9"
    dec = decode_text(data)
    assert dec.fallback
    assert encode_text(dec.text, dec.encoding) == data
    odd = codecs.BOM_UTF16_LE + b"\x00\xd8"  # unpaired high surrogate in UTF-16
    dec2 = decode_text(odd)
    assert encode_text(dec2.text, dec2.encoding) == odd


@given(st.binary(max_size=512))
def test_decode_never_raises_and_roundtrips(data: bytes) -> None:
    dec = decode_text(data)
    assert encode_text(dec.text, dec.encoding) == data
    assert decode_text(data) == dec  # deterministic


@given(st.text(max_size=200))
def test_valid_utf8_is_never_a_fallback(text: str) -> None:
    data = text.encode("utf-8", errors="surrogatepass")
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return
    dec = decode_text(data)
    assert not dec.fallback
