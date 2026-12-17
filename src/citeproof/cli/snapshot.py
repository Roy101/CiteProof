"""``citeproof snapshot export | import | list | show``: evidence snapshots for exact replays.

Every run records what the registries answered (and what the style engines rendered) in a
snapshot in the user store. A snapshot exported to a ``.cpsnap`` bundle lets anyone replay
the analysis offline with the same result (``citeproof replay BUNDLE INPUTS...``): the bundle
is a deterministic ZIP, so exporting the same snapshot always gives the same bytes, and
importing verifies every hash before anything is stored.

Snapshots are named by their id or by a unique prefix of at least 8 characters.
"""

from __future__ import annotations

import os
from collections import Counter
from pathlib import Path
from typing import Annotated, Final

import typer

from citeproof.adapters.fs.outputs import OutputDir
from citeproof.adapters.storage.evidence_store import EvidenceStore
from citeproof.cli.common import Console, GlobalOptions, command
from citeproof.cli.config import print_table, user_store
from citeproof.errors import InputError, SnapshotError
from citeproof.model.snapshot import SnapshotManifest
from citeproof.pipeline.admin import resolve_snapshot_id
from citeproof.pipeline.service_impl import SNAPSHOT_SUFFIX
from citeproof.snapshot.bundle import export_snapshot, import_bundle, read_bundle

__all__ = ["SNAPSHOT_HELP", "register"]

SNAPSHOT_HELP: Final = """Export, import and inspect evidence snapshots (for exact offline replays).

\b
Examples:
  citeproof snapshot list
  citeproof snapshot show 3f2a9c1d
  citeproof snapshot export 3f2a9c1d --output paper-evidence.cpsnap
  citeproof snapshot import paper-evidence.cpsnap
  citeproof replay paper-evidence.cpsnap refs.bib main.tex
"""

_NO_STORE_HINT: Final = (
    "the user store does not exist yet: run 'citeproof check' once, or import a bundle with "
    "'citeproof snapshot import FILE'"
)


def _resolve(path: Path) -> Path:
    expanded = Path(os.path.expanduser(os.fspath(path)))
    return (expanded if expanded.is_absolute() else Path.cwd() / expanded).resolve()


def _shown(path: Path) -> str:
    """``path`` relative to the current folder when it lies below it."""
    try:
        return path.relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        return str(path)


def _store_or_fail(conn: object | None) -> None:
    if conn is None:
        raise SnapshotError(_NO_STORE_HINT)


@command
def list_(*, g: GlobalOptions) -> None:
    """List the snapshots in the user store (oldest first)."""
    c = Console.for_options(g)
    with user_store() as conn:
        infos = () if conn is None else EvidenceStore(conn).list_snapshots()
    if not infos:
        c.out("No snapshots yet: every 'citeproof check' records one.")
        return
    rows = [
        [
            s.snapshot_id[:16],
            s.as_of_date,
            s.created_at[:19].replace("T", " "),
            str(s.entry_count),
            "yes" if s.pinned else "no",
        ]
        for s in infos
    ]
    print_table(c, ["SNAPSHOT", "AS OF", "CREATED (UTC)", "ENTRIES", "PINNED"], rows, right=[3])
    c.out(
        c.style(
            f"{len(infos)} snapshot{'s' if len(infos) != 1 else ''}; ids can be shortened to 8 characters.",
            "muted",
        )
    )


def _manifest_for(ref: str) -> tuple[SnapshotManifest, str]:
    """A stored snapshot by id/prefix, or a ``.cpsnap`` file (verified)."""
    path = Path(os.path.expanduser(ref))
    if ref.endswith(SNAPSHOT_SUFFIX) or path.is_file():
        full = _resolve(path)
        if not full.is_file():
            raise InputError(f"snapshot bundle {ref} does not exist")
        return read_bundle(full).manifest, str(full)
    with user_store() as conn:
        _store_or_fail(conn)
        assert conn is not None
        store = EvidenceStore(conn)
        sid = resolve_snapshot_id(store, ref)
        manifest = store.snapshot(sid)
    if manifest is None:  # pragma: no cover - resolve_snapshot_id found it
        raise SnapshotError(f"there is no snapshot {ref} in the user store")
    return manifest, "user store"


@command
def show(
    snapshot: Annotated[
        str, typer.Argument(help="Snapshot id (or prefix) or a .cpsnap file.", metavar="SNAPSHOT")
    ],
    as_json: Annotated[
        bool, typer.Option("--json", help="Print the snapshot manifest as canonical JSON.")
    ] = False,
    *,
    g: GlobalOptions,
) -> None:
    """Show what a snapshot holds."""
    manifest, where = _manifest_for(snapshot)
    if as_json:
        typer.echo(manifest.canonical_json().decode("utf-8"), nl=False)
        return
    c = Console.for_options(g)
    c.out(c.style(f"Snapshot {manifest.snapshot_id}", "heading"))
    kinds = Counter(e.kind.value for e in manifest.entries)
    fields = [
        ("as of", manifest.as_of_date),
        ("source", where),
        ("entries", ", ".join(f"{n} {k}" for k, n in sorted(kinds.items())) or "none"),
    ]
    if manifest.datasets:
        fields.append(("datasets", ", ".join(f"{k} {v}" for k, v in sorted(dict(manifest.datasets).items()))))
    width = max(len(k) for k, _ in fields)
    for k, v in fields:
        c.out(f"  {k:<{width}}  {v}")
    if c.verbose and manifest.entries:
        c.out("")
        rows = [
            [e.kind.value, e.fingerprint[:16], e.record_id[:16], str(len(e.blob_ids))]
            for e in manifest.entries
        ]
        print_table(c, ["KIND", "FINGERPRINT", "RECORD", "BLOBS"], rows, right=[3])


@command
def export(
    snapshot: Annotated[
        str, typer.Argument(help="Snapshot id or a unique prefix of it.", metavar="SNAPSHOT")
    ],
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            "-o",
            help="Bundle file to write (default: <snapshot id>.cpsnap in --out or the current folder).",
            metavar="FILE",
            show_default=False,
        ),
    ] = None,
    *,
    g: GlobalOptions,
) -> None:
    """Write a snapshot to a .cpsnap bundle (always the same bytes for the same snapshot)."""
    with user_store() as conn:
        _store_or_fail(conn)
        assert conn is not None
        store = EvidenceStore(conn)
        sid = resolve_snapshot_id(store, snapshot)
        data = export_snapshot(store, sid)
    name = f"{sid[:16]}{SNAPSHOT_SUFFIX}"
    if output is not None:
        target = _resolve(output)
    elif g.out is not None:  # the global --out names a folder
        target = _resolve(g.out) / name
    else:
        target = Path.cwd().resolve() / name
    c = Console.for_options(g)
    if g.dry_run:
        c.out(f"Would write {target} ({len(data)} bytes; --dry-run, nothing written).")
        return
    written = OutputDir(target.parent).write_bytes(target.name, data)
    c.out(f"Exported snapshot {sid[:16]} to {written} ({len(data)} bytes).")
    c.out(c.style(f"Replay it with: citeproof replay {_shown(written)} INPUTS...", "muted"))


@command
def import_(
    bundle: Annotated[Path, typer.Argument(help="A .cpsnap bundle.", metavar="FILE")],
    pin: Annotated[bool, typer.Option("--pin", help="Keep the snapshot when the cache is pruned.")] = False,
    *,
    g: GlobalOptions,
) -> None:
    """Verify a .cpsnap bundle and add it to the user store."""
    full = _resolve(bundle)
    if not full.is_file():
        raise InputError(f"snapshot bundle {bundle} does not exist")
    parsed = read_bundle(full)
    c = Console.for_options(g)
    sid = parsed.manifest.snapshot_id
    if g.dry_run or g.no_store:
        c.out(f"Bundle {bundle} is valid: snapshot {sid[:16]} (nothing stored: --dry-run/--no-store).")
        return
    with user_store(create=True) as conn:
        assert conn is not None
        manifest = import_bundle(EvidenceStore(conn), parsed, pinned=pin)
    c.out(
        f"Imported snapshot {manifest.snapshot_id[:16]} "
        f"(as of {manifest.as_of_date}, {len(manifest.entries)} entries)" + (", pinned." if pin else ".")
    )
    c.out(c.style(f"Replay it with: citeproof replay {manifest.snapshot_id[:16]} INPUTS...", "muted"))


def register(app: typer.Typer) -> None:
    sub = typer.Typer(
        name="snapshot",
        help=SNAPSHOT_HELP,
        no_args_is_help=True,
        add_completion=False,
        rich_markup_mode=None,
        context_settings={"help_option_names": ["-h", "--help"], "max_content_width": 100},
    )
    sub.command("list", help="List the snapshots in the user store.")(list_)
    sub.command("show", help="Show what a snapshot (or a .cpsnap file) holds.", no_args_is_help=True)(show)
    sub.command("export", help="Write a snapshot to a deterministic .cpsnap bundle.", no_args_is_help=True)(
        export
    )
    sub.command("import", help="Verify a .cpsnap bundle and add it to the user store.", no_args_is_help=True)(
        import_
    )
    app.add_typer(sub, name="snapshot")
