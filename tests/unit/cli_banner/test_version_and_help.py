"""The closing line of ``--version`` and the root help, its plain-text form for terminals
without the heart glyph, and the hidden build option."""

from __future__ import annotations

import hashlib
import io

import pytest
from typer.testing import CliRunner

from citeproof import __version__
from citeproof.cli.app import TAGLINE, TAGLINE_ASCII, build_app, tagline

STABLE_DIGEST = "278f9f574bb40ed03d28810f82031ecc0524dfb0fb4ae909aaa4cf0661e6c181"


def _stream(encoding: str) -> io.TextIOWrapper:
    return io.TextIOWrapper(io.BytesIO(), encoding=encoding)


def test_line_uses_a_text_heart() -> None:
    assert "♥︎" in TAGLINE
    assert TAGLINE.replace("♥︎", "<3") == TAGLINE_ASCII
    assert TAGLINE_ASCII.isascii()


@pytest.mark.parametrize(
    ("encoding", "expected"),
    [
        ("utf-8", TAGLINE),
        ("utf-16", TAGLINE),
        ("cp1252", TAGLINE_ASCII),
        ("ascii", TAGLINE_ASCII),
        ("latin-1", TAGLINE_ASCII),
        ("cp437", TAGLINE_ASCII),
    ],
)
def test_line_follows_the_stream_encoding(encoding: str, expected: str) -> None:
    assert tagline(_stream(encoding)) == expected


def test_line_without_a_known_encoding_is_plain() -> None:
    class NoEncoding:
        encoding = None

    class Unknown:
        encoding = "no-such-codec"

    assert tagline(NoEncoding()) == TAGLINE_ASCII  # type: ignore[arg-type]
    assert tagline(Unknown()) == TAGLINE_ASCII  # type: ignore[arg-type]


def test_line_reads_standard_output_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.stdout", _stream("cp1252"))
    assert tagline() == TAGLINE_ASCII
    monkeypatch.setattr("sys.stdout", _stream("utf-8"))
    assert tagline() == TAGLINE


@pytest.mark.parametrize("args", [["--version"], ["version"]])
def test_version_output(args: list[str]) -> None:
    result = CliRunner().invoke(build_app(), args)
    assert result.exit_code == 0
    assert result.stdout.splitlines() == [f"citeproof {__version__}", TAGLINE]


@pytest.mark.parametrize("args", [["--version"], ["version"]])
def test_version_output_on_a_windows_code_page(args: list[str]) -> None:
    result = CliRunner(charset="cp1252").invoke(build_app(), args)
    assert result.exit_code == 0
    assert result.stdout_bytes.decode("cp1252").splitlines() == [f"citeproof {__version__}", TAGLINE_ASCII]


def test_root_help_ends_with_the_line() -> None:
    result = CliRunner().invoke(build_app(), ["--help"])
    assert result.exit_code == 0
    assert result.stdout.rstrip("\n").splitlines()[-1].strip() == TAGLINE
    assert result.stdout.count(TAGLINE) == 1


def test_root_help_on_a_windows_code_page() -> None:
    result = CliRunner(charset="cp1252").invoke(build_app(), ["--help"])
    assert result.exit_code == 0
    text = result.stdout_bytes.decode("cp1252")
    assert text.rstrip("\n").splitlines()[-1].strip() == TAGLINE_ASCII
    assert "♥" not in text and "?" not in text.rstrip("\n").splitlines()[-1]


def test_command_help_has_no_closing_line() -> None:
    result = CliRunner().invoke(build_app(), ["check", "--help"])
    assert result.exit_code == 0
    assert TAGLINE not in result.stdout


def test_build_option_is_hidden() -> None:
    result = CliRunner().invoke(build_app(), ["--help"])
    assert "--build-provenance" not in result.stdout
    for name in ("check", "verify"):
        assert "--build-provenance" not in CliRunner().invoke(build_app(), [name, "--help"]).stdout


def test_build_option_prints_the_stable_note() -> None:
    result = CliRunner().invoke(build_app(), ["--build-provenance"])
    assert result.exit_code == 0
    assert result.stdout_bytes.endswith(b"\n")
    assert hashlib.sha256(result.stdout_bytes[:-1]).hexdigest() == STABLE_DIGEST


def test_build_option_on_a_windows_code_page() -> None:
    result = CliRunner(charset="cp1252").invoke(build_app(), ["--build-provenance"])
    assert result.exit_code == 0
    assert hashlib.sha256(result.stdout_bytes[:-1]).hexdigest() == STABLE_DIGEST


def test_generator_id_is_read_from_the_hashing_module() -> None:
    from citeproof.core import hashing
    from citeproof.report.build_info import GENERATOR_ID, build_note

    assert hashing._DS_TAG.hex() == GENERATOR_ID
    assert hashlib.sha256(build_note()).hexdigest() == STABLE_DIGEST
