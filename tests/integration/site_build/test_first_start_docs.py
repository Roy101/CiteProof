"""The first-start instructions of the desktop app say what works on the supported systems.

Since macOS 15 (the oldest macOS the app supports), Control-click > Open no longer opens an
unsigned program: System Settings > Privacy & Security > Open Anyway is the way, and
``xattr -dr com.apple.quarantine`` approves the whole folder. The program is not on PATH, so
terminal examples start it from its folder; the Windows zip holds a folder of the same name.
"""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
DOCS = {
    "QUICKSTART.txt": ROOT / "packaging" / "pyinstaller" / "QUICKSTART.txt",
    "quick-start.md": ROOT / "docs" / "site" / "pages" / "quick-start.md",
    "README.md": ROOT / "README.md",
}


@pytest.mark.parametrize("name", sorted(DOCS))
def test_macos_first_start_uses_open_anyway(name: str) -> None:
    text = DOCS[name].read_text(encoding="utf-8")
    assert "Open Anyway" in text
    assert "xattr -dr com.apple.quarantine" in text
    assert "Control-click" not in text
    assert "no longer skips this check" in text


@pytest.mark.parametrize("name", sorted(DOCS))
def test_windows_start_names_the_inner_folder_and_warns_about_the_zip(name: str) -> None:
    text = " ".join(DOCS[name].read_text(encoding="utf-8").split())
    assert "windows-x64" in text and "inside it" in text
    assert "_internal" in text


def test_terminal_examples_start_the_program_from_its_folder() -> None:
    text = DOCS["QUICKSTART.txt"].read_text(encoding="utf-8")
    assert "./citeproof --help" in text and ".\\citeproof.exe --help" in text
    assert "\n    citeproof --help" not in text
    site = DOCS["quick-start.md"].read_text(encoding="utf-8")
    assert "`./citeproof check refs.bib`" in site and "`.\\citeproof.exe check refs.bib`" in site


def test_python_install_paths_name_the_release_wheel() -> None:
    for name in ("quick-start.md", "README.md"):
        text = DOCS[name].read_text(encoding="utf-8")
        assert "pipx install ./citeproof-<version>-py3-none-any.whl" in text, name
