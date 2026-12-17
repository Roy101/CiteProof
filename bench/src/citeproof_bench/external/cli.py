"""``citeproof-bench fetch badalova-mayr``: fetch, verify and convert suite ``X``.

The bench application calls :func:`register` for this module. The command is added to the
``fetch`` command group, which is created here when no other module has created it yet.

Exit codes: 0 success, 2 usage (for example an unpinned ``--version``), 3 data integrity
(the record, licence, checksums, counts or baseline differ from the pins, the source is
unavailable, or ``--check`` found a difference with the committed files).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Annotated, Any, Final

import typer

from citeproof_bench.external.badalova_mayr import IntegrityError, baseline_markdown, check_record, convert
from citeproof_bench.external.pins import BADALOVA_MAYR_PINS, PinnedRecord, pinned_record
from citeproof_bench.external.zenodo import FILES_DIR, RECORD_FILE, SourceUnavailable, fetch_record

__all__ = ["DEFAULT_OUT", "fetch_group", "register", "run_fetch"]

#: The committed suite ``X`` folder (``bench/data/external/badalova-mayr``).
DEFAULT_OUT: Final = Path(__file__).resolve().parents[3] / "data" / "external" / "badalova-mayr"

EXIT_OK: Final = 0
EXIT_USAGE: Final = 2
EXIT_DATA: Final = 3


def _default_source_dir(pin: PinnedRecord) -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "citeproof-bench" / "sources" / f"zenodo-{pin.record_id}"


def _load_local(pin: PinnedRecord, source_dir: Path) -> tuple[dict[str, Any], dict[str, bytes]]:
    record_path = source_dir / RECORD_FILE
    if not record_path.is_file():
        raise IntegrityError([f"{record_path} is missing (run without --offline first)"])
    try:
        record = json.loads(record_path.read_bytes())
    except ValueError:
        raise IntegrityError([f"{record_path} is not JSON"]) from None
    if not isinstance(record, dict):
        raise IntegrityError([f"{record_path} is not a JSON object"])
    files = {
        f.name: (source_dir / FILES_DIR / f.name).read_bytes()
        for f in pin.files
        if (source_dir / FILES_DIR / f.name).is_file()
    }
    return record, files


def run_fetch(
    version: str,
    *,
    source_dir: Path | None,
    out: Path,
    offline: bool,
    check: bool,
) -> int:
    """The command body; returns the exit code."""
    pin = pinned_record(version)
    if pin is None:
        pinned = ", ".join(p.version for p in BADALOVA_MAYR_PINS)
        typer.echo(f"error: version {version} is not pinned (pinned: {pinned})", err=True)
        return EXIT_USAGE
    folder = source_dir or _default_source_dir(pin)
    try:
        if offline:
            record, files = _load_local(pin, folder)
        else:
            fetched = fetch_record(pin, folder)
            record, files = fetched.record, fetched.files
            typer.echo(
                f"fetched record {pin.record_id} ({fetched.requests} requests; "
                f"reused: {', '.join(fetched.reused) or 'none'}) into {folder}"
            )
        problems = check_record(record, pin)
        if problems:
            raise IntegrityError(problems)
        conversion = convert(files, pin)
    except SourceUnavailable as exc:
        typer.echo(f"error: source unavailable: {exc}", err=True)
        return EXIT_DATA
    except IntegrityError as exc:
        typer.echo(f"error: record {pin.record_id} version {pin.version} differs from the pins:", err=True)
        for problem in exc.problems:
            typer.echo(f"  - {problem}", err=True)
        return EXIT_DATA
    if check:
        differences = []
        for name, data in conversion.files.items():
            target = out / name
            if not target.is_file() or target.read_bytes() != data:
                differences.append(name)
        if differences:
            typer.echo(f"error: files differ from {out}: {', '.join(differences)}", err=True)
            return EXIT_DATA
        typer.echo(f"{len(conversion.files)} files in {out} match the conversion")
    else:
        out.mkdir(parents=True, exist_ok=True)
        for name, data in conversion.files.items():
            (out / name).write_bytes(data)
        typer.echo(f"wrote {len(conversion.files)} files to {out}")
    total = len(conversion.gold)
    verified = sum(1 for g in conversion.gold if g.in_gen)
    typer.echo(
        f"{total} references: {verified} verified, {total - verified} problematic; "
        f"licence {pin.licence_id}; SHA-256 values match the pins"
    )
    typer.echo(baseline_markdown(conversion.baseline), nl=False)
    return EXIT_OK


def badalova_mayr(
    version: Annotated[str, typer.Option("--version", help="Dataset version to fetch.")] = "1.3.0",
    source_dir: Annotated[
        Path | None,
        typer.Option(
            "--source-dir",
            help="Folder for the downloaded record and files "
            "(default: $XDG_CACHE_HOME/citeproof-bench/sources/zenodo-<record>).",
        ),
    ] = None,
    out: Annotated[Path, typer.Option("--out", help="Folder for the converted files.")] = DEFAULT_OUT,
    offline: Annotated[
        bool, typer.Option("--offline", help="Use the files already in --source-dir; make no request.")
    ] = False,
    check: Annotated[
        bool, typer.Option("--check", help="Write nothing; fail if the files in --out differ.")
    ] = False,
) -> None:
    """Fetch the Badalova & Mayr dataset from Zenodo, verify it and convert it (suite X)."""
    code = run_fetch(version, source_dir=source_dir, out=out, offline=offline, check=check)
    if code:
        raise typer.Exit(code)


def fetch_group(app: typer.Typer) -> typer.Typer:
    """The ``fetch`` command group of ``app``, created if no module has added it yet."""
    for group in app.registered_groups:
        if group.name == "fetch" and group.typer_instance is not None:
            return group.typer_instance
    group_app = typer.Typer(name="fetch", help="Download and verify benchmark data.", no_args_is_help=True)
    app.add_typer(group_app, name="fetch")
    return group_app


def register(app: typer.Typer) -> None:
    """Add ``fetch badalova-mayr`` to ``app``."""
    fetch_group(app).command("badalova-mayr")(badalova_mayr)
