"""Shared runs and file-system snapshots for the report stage tests."""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
from collections.abc import Sequence
from pathlib import Path

from citeproof.adapters.clock import FakeClock
from citeproof.config.models import CiteProofConfig, DuplicatesConfig, ReportConfig, RunOptions
from citeproof.model.enums import RunMode
from citeproof.pipeline.orchestrator import RunOutcome, Runtime, run_pipeline
from citeproof.pipeline.wiring import ReplayInput
from tests.golden.full_check import scenario as full_check
from tests.golden.verify_bib import scenario as verify_bib

__all__ = [
    "DEDUPE",
    "copy_project",
    "db_dump",
    "dedupe_check",
    "tree",
    "verify_check",
]

ROOT = Path(__file__).resolve().parents[3]
DEDUPE = ROOT / "tests" / "golden" / "dedupe" / "project"


def copy_project(src: Path, dst: Path, names: Sequence[str]) -> Path:
    dst.mkdir(parents=True, exist_ok=True)
    for name in names:
        shutil.copy(src / name, dst / name)
    return dst


def tree(root: Path) -> dict[str, str]:
    """Every file below ``root`` (relative POSIX path -> SHA-256), directories included as ``/``.

    SQLite's ``-shm`` file is the shared-memory index of a WAL database: readers update their
    read marks in it, so only its presence is recorded. The database and its ``-wal`` file are
    hashed like every other file."""
    out: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_dir():
            out[rel + "/"] = "dir"
        elif rel.endswith(".sqlite-shm"):
            out[rel] = "present"
        else:
            out[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def db_dump(conn: sqlite3.Connection) -> list[str]:
    """The full SQL dump of a database (schema and every row)."""
    return list(conn.iterdump())


def verify_check(formats: Sequence[str], *, root: Path | None = None, dry_run: bool = True) -> RunOutcome:
    """``check`` replayed from the ``verify_bib`` snapshot over its 40-entry ``refs.bib``."""
    bundle = verify_bib.load_bundle()
    options = RunOptions(
        command="check",
        mode=RunMode.REPLAY,
        snapshot=bundle.manifest.snapshot_id,
        strict_replay=True,
        as_of=verify_bib.AS_OF,
        dry_run=dry_run,
    )
    clock = FakeClock(verify_bib.START)
    runtime = Runtime(
        clock=clock,
        sleeper=clock,
        project_root=str(root or verify_bib.GOLDEN_DIR),
        replay=ReplayInput(manifest=bundle.manifest, source=bundle),
    )
    cfg = CiteProofConfig(report=ReportConfig(formats=tuple(formats)))
    return run_pipeline((verify_bib.BIB,), config=cfg, options=options, runtime=runtime)


def dedupe_check(
    root: Path, formats: Sequence[str], *, tex: bytes | None = None, merge_probable: bool = False
) -> RunOutcome:
    """An offline, dry-run ``check`` over a copy of the duplicate project (``.tex`` + ``.bib``);
    ``tex`` replaces the manuscript; ``merge_probable`` sets ``duplicates.merge_probable``."""
    copy_project(DEDUPE, root, ("paper.tex", "refs.bib"))
    if tex is not None:
        (root / "paper.tex").write_bytes(tex)
    clock = FakeClock(full_check.START)
    options = RunOptions(command="check", mode=RunMode.OFFLINE, as_of=full_check.AS_OF, dry_run=True)
    runtime = Runtime(clock=clock, sleeper=clock, project_root=str(root))
    cfg = CiteProofConfig(
        report=ReportConfig(formats=tuple(formats)),
        duplicates=DuplicatesConfig(merge_probable=merge_probable),
    )
    return run_pipeline(("paper.tex", "refs.bib"), config=cfg, options=options, runtime=runtime)
