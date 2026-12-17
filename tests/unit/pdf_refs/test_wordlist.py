"""The vendored de-hyphenation word list matches its manifest (``data/wordlists/SOURCES.toml``)."""

from __future__ import annotations

import hashlib
import tomllib

from citeproof.adapters.data import list_files, read_bytes, read_text
from citeproof.extract.pdf.joiner import DEFAULT_WORDLIST
from tests.unit.pdf_refs.oracle import wordlist

MANIFEST = "wordlists/SOURCES.toml"
NOT_LISTED = {"wordlists/SOURCES.toml", "wordlists/NOTICE"}


def _manifest() -> list[dict[str, object]]:
    data = tomllib.loads(read_text(MANIFEST))
    assert data["meta"]["schema"] == 1
    files: list[dict[str, object]] = data["file"]
    return files


def test_every_file_is_listed_with_its_hash_and_size() -> None:
    listed = {f"wordlists/{f['path']}" for f in _manifest()}
    present = set(list_files("wordlists")) - NOT_LISTED
    assert listed == present
    for f in _manifest():
        data = read_bytes(f"wordlists/{f['path']}")
        assert hashlib.sha256(data).hexdigest() == f["sha256"], f["path"]
        assert len(data) == f["bytes"], f["path"]
        for key in ("source", "url", "license", "retrieved"):
            assert f.get(key), (f["path"], key)


def test_default_wordlist_is_vendored_and_its_hash_is_recorded() -> None:
    assert DEFAULT_WORDLIST in list_files("wordlists")
    (entry,) = [f for f in _manifest() if f"wordlists/{f['path']}" == DEFAULT_WORDLIST]
    assert wordlist().sha256 == entry["sha256"]
    assert wordlist().ref.sha256 == entry["sha256"]


def test_licence_notice_is_shipped() -> None:
    notice = read_text("wordlists/NOTICE")
    assert "SCOWL" in notice and "Permission to use, copy, modify, distribute and sell" in notice
