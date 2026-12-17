"""``citeproof-bench fetch badalova-mayr``: registration, offline conversion, exit codes."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
import typer
from citeproof_bench.external import cli as external_cli
from citeproof_bench.external.pins import PinnedRecord
from typer.testing import CliRunner

Synthetic = tuple[PinnedRecord, dict[str, bytes]]


def _app() -> typer.Typer:
    app = typer.Typer()

    @app.callback()
    def main() -> None:
        """Test application."""

    external_cli.register(app)
    return app


def _source(tmp_path: Path, pin: PinnedRecord, files: dict[str, bytes], record: dict[str, object]) -> Path:
    source = tmp_path / "source"
    (source / "files").mkdir(parents=True)
    (source / "record.json").write_text(json.dumps(record), encoding="utf-8")
    for name, data in files.items():
        (source / "files" / name).write_bytes(data)
    return source


@pytest.fixture
def use_pin(monkeypatch: pytest.MonkeyPatch, synthetic: Synthetic) -> PinnedRecord:
    pin = synthetic[0]
    monkeypatch.setattr(external_cli, "pinned_record", lambda v: pin if v == pin.version else None)
    return pin


def test_fetch_group_is_shared() -> None:
    app = typer.Typer()
    first = external_cli.fetch_group(app)
    assert external_cli.fetch_group(app) is first
    external_cli.register(app)
    assert [g.name for g in app.registered_groups] == ["fetch"]
    assert [c.name for c in first.registered_commands] == ["badalova-mayr"]


def test_help_lists_the_command() -> None:
    result = CliRunner().invoke(_app(), ["fetch", "--help"])
    assert result.exit_code == 0
    assert "badalova-mayr" in result.output


def test_unpinned_version_is_a_usage_error(tmp_path: Path) -> None:
    result = CliRunner().invoke(
        _app(), ["fetch", "badalova-mayr", "--version", "9.9.9", "--offline", "--source-dir", str(tmp_path)]
    )
    assert result.exit_code == 2
    assert "version 9.9.9 is not pinned (pinned: 1.3.0)" in result.output


def test_offline_without_source_is_a_data_error(tmp_path: Path) -> None:
    result = CliRunner().invoke(
        _app(),
        ["fetch", "badalova-mayr", "--offline", "--source-dir", str(tmp_path), "--out", str(tmp_path / "o")],
    )
    assert result.exit_code == 3
    assert "record.json is missing" in result.output
    assert not (tmp_path / "o").exists()


def test_offline_conversion_writes_and_checks(
    tmp_path: Path,
    synthetic: Synthetic,
    use_pin: PinnedRecord,
    record_factory: Callable[..., dict[str, object]],
) -> None:
    pin, files = synthetic
    source = _source(tmp_path, pin, files, record_factory(pin))
    out = tmp_path / "out"
    args = ["fetch", "badalova-mayr", "--version", pin.version, "--offline", "--source-dir", str(source)]
    result = CliRunner().invoke(_app(), [*args, "--out", str(out)])
    assert result.exit_code == 0, result.output
    assert "3 references: 2 verified, 1 problematic" in result.output
    assert "| bibCheck | 0 | 2 | 0 | 1 | 0.00 | 0.00 |" in result.output
    assert sorted(p.name for p in out.iterdir()) == [
        "MANIFEST.json",
        "NOTICE",
        "P1.bbl",
        "P2.bbl",
        "badalova-mayr.gold.jsonl",
        "baseline.json",
    ]
    check = CliRunner().invoke(_app(), [*args, "--out", str(out), "--check"])
    assert check.exit_code == 0, check.output
    (out / "P1.bbl").write_bytes(b"edited")
    check = CliRunner().invoke(_app(), [*args, "--out", str(out), "--check"])
    assert check.exit_code == 3
    assert "files differ" in check.output and "P1.bbl" in check.output
    assert (out / "P1.bbl").read_bytes() == b"edited"


def test_licence_change_stops_before_writing(
    tmp_path: Path,
    synthetic: Synthetic,
    use_pin: PinnedRecord,
    record_factory: Callable[..., dict[str, object]],
) -> None:
    pin, files = synthetic
    record = record_factory(
        pin,
        metadata={
            "version": pin.version,
            "publication_date": pin.publication_date,
            "title": pin.title,
            "license": {"id": "cc-by-nc-nd-4.0"},
        },
    )
    source = _source(tmp_path, pin, files, record)
    out = tmp_path / "out"
    result = CliRunner().invoke(
        _app(),
        [
            "fetch",
            "badalova-mayr",
            "--version",
            pin.version,
            "--offline",
            "--source-dir",
            str(source),
            "--out",
            str(out),
        ],
    )
    assert result.exit_code == 3
    assert "licence id is 'cc-by-nc-nd-4.0', expected 'cc-by-4.0'" in result.output
    assert not out.exists()


def test_checksum_change_stops_before_writing(
    tmp_path: Path,
    synthetic: Synthetic,
    use_pin: PinnedRecord,
    record_factory: Callable[..., dict[str, object]],
) -> None:
    pin, files = synthetic
    source = _source(tmp_path, pin, {**files, "README.md": b"# Changed\n"}, record_factory(pin))
    out = tmp_path / "out"
    result = CliRunner().invoke(
        _app(),
        [
            "fetch",
            "badalova-mayr",
            "--version",
            pin.version,
            "--offline",
            "--source-dir",
            str(source),
            "--out",
            str(out),
        ],
    )
    assert result.exit_code == 3
    assert "README.md has SHA-256" in result.output
    assert not out.exists()


def test_unavailable_source_is_a_data_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, use_pin: PinnedRecord
) -> None:
    from citeproof_bench.external.zenodo import SourceUnavailable

    def unavailable(pin: PinnedRecord, folder: Path) -> None:
        raise SourceUnavailable("https://zenodo.org/api/records/1", "HTTP 429")

    monkeypatch.setattr(external_cli, "fetch_record", unavailable)
    result = CliRunner().invoke(
        _app(), ["fetch", "badalova-mayr", "--version", use_pin.version, "--source-dir", str(tmp_path)]
    )
    assert result.exit_code == 3
    assert "source unavailable" in result.output and "HTTP 429" in result.output


def test_default_source_dir_uses_the_cache_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from citeproof_bench.external.pins import BADALOVA_MAYR_PINS

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    folder = external_cli._default_source_dir(BADALOVA_MAYR_PINS[0])
    assert folder == tmp_path / "citeproof-bench" / "sources" / "zenodo-24762550"
