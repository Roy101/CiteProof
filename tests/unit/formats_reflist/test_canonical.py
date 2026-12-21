"""Canonical form of pasted text."""

from __future__ import annotations

from citeproof.formats.reflist.canonical import PASTED_FILE_NAME, canonical_bytes, canonical_text


def test_byte_order_mark_and_line_ends_are_removed() -> None:
    assert canonical_text("\ufeffa\r\nb\rc\n") == "a\nb\nc\n"


def test_canonical_bytes_are_utf8_without_bom() -> None:
    assert canonical_bytes("\ufeffM\u00fcller\r\n") == "M\u00fcller\n".encode()


def test_lone_surrogates_never_raise() -> None:
    # as a browser's TextEncoder: every lone surrogate becomes U+FFFD
    assert canonical_bytes("a\udc80b") == "a\ufffdb\n".encode()
    assert canonical_bytes("a\ud800b") == "a\ufffdb\n".encode()


def test_pasted_file_name_is_a_txt_name() -> None:
    assert PASTED_FILE_NAME.endswith(".txt")


def test_canonical_text_is_idempotent_and_changes_nothing_else() -> None:
    raw = "\ufeffCafe\u0301 \u00a0 Title\r\n\r\nline\rend  \n"
    once = canonical_text(raw)
    assert canonical_text(once) == once
    assert once == "Cafe\u0301 \u00a0 Title\n\nline\nend  \n"  # no NFC, spaces kept


def test_only_a_leading_byte_order_mark_is_removed() -> None:
    assert canonical_text("a\ufeffb") == "a\ufeffb"


def test_the_same_list_from_every_surface_gives_the_same_bytes() -> None:
    lf = "Smith, J. (2019). A title.\nJones, K. (2020). Another.\n"
    surfaces = [lf, lf.replace("\n", "\r\n"), "\ufeff" + lf, lf.replace("\n", "\r")]
    assert {canonical_bytes(s) for s in surfaces} == {lf.encode()}
    # final line ends: none, one or several give the same stored bytes; an empty paste stays empty
    endings = [lf.rstrip("\n"), lf, lf + "\n", lf + "\r\n\r\n", "\ufeff" + lf.rstrip("\n")]
    assert {canonical_bytes(s) for s in endings} == {lf.encode()}
    assert {canonical_bytes(s) for s in ("a", "a\n", "a\n\n")} == {b"a\n"}
    assert canonical_bytes("") == b"" and canonical_bytes("\n\n") == b""
