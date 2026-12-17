r"""``citeproof migrate-keys --map MAP TEX...``: rename citation keys in LaTeX files.

The keys are rewritten by the parser-based, byte-preserving key migration
(:mod:`citeproof.pipeline.keymigration`): only keys inside ``\cite``-family and ``\nocite``
arguments change, never text in comments or verbatim environments, and every other byte of the
file stays as it was (this is checked before anything is shown or written).

MAP is one of:

* the ``migration-map.json`` written by ``citeproof dedupe`` (or ``check``);
* the ``migration-map.csv`` written next to it, or any CSV/TSV file with ``from`` and ``to``
  columns, or simply two columns ``old,new`` (lines starting with ``#`` are ignored);
* a JSON object ``{"old": "new", ...}``.

By default nothing is written: the unified diff is printed on stdout (ready for ``git apply``)
and notes go to stderr. ``--write`` rewrites the files in place (atomically, keeping their
permissions); ``--dry-run`` always wins over ``--write``.
"""

from __future__ import annotations

import contextlib
import csv
import io
import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, Final

import typer
from pydantic import ValidationError

from citeproof.adapters.fs.outputs import OutputDir
from citeproof.cli.common import Console, GlobalOptions, command
from citeproof.cli.fix import emit_bytes
from citeproof.errors import InputError, StorageError, UsageError
from citeproof.model.duplicates import KeyComparison, KeyMigrationMap
from citeproof.pipeline.keymigration import TexMigration, build_key_map, diagnostic_message, migrate_tex
from citeproof.report.diff import FileChange, diff_report

__all__ = ["MIGRATE_HELP", "load_key_map", "migrate_keys", "register"]

MIGRATE_HELP: Final = r"""Rename citation keys in LaTeX files, as a diff or in place.

MAP lists the old and new keys: the migration-map.json or migration-map.csv written by
'citeproof dedupe', a CSV file with the columns old,new, or a JSON object {"old": "new"}.
Only keys inside \cite-like commands change; comments, verbatim text and every other byte
stay as they are. Without --write nothing is changed and the diff is printed.

\b
Examples:
  citeproof migrate-keys --map citeproof-out/migration-map.json paper.tex
  citeproof migrate-keys --map renames.csv chapters/ --write
  citeproof migrate-keys --map citeproof-out/migration-map.json paper.tex > keys.diff
"""

#: File suffixes a folder given as input contributes.
TEX_SUFFIXES: Final[tuple[str, ...]] = (".tex", ".ltx")
_MAX_MAP_BYTES: Final = 16 * 1024 * 1024
_MAX_FILES: Final = 500


# ----------------------------------------------------------------------------- the key map
def _comparison(value: str | None, default: KeyComparison) -> KeyComparison:
    if value is None or not value.strip():
        return default
    name = value.strip()
    if name == "biber_exact":
        return "biber_exact"
    if name == "bibtex_casefold":
        return "bibtex_casefold"
    raise UsageError(f"unknown key comparison {value!r} in the key map (use bibtex_casefold or biber_exact)")


def _from_json(text: str, label: str, default: KeyComparison) -> tuple[list[tuple[str, str]], KeyComparison]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise InputError(
            f"key map {label} is not valid JSON (line {exc.lineno}, column {exc.colno})"
        ) from None
    if isinstance(data, dict) and "migrations" in data:
        try:
            mmap = KeyMigrationMap.model_validate(data)
        except ValidationError as exc:
            first = exc.errors(include_url=False, include_input=False)[0]
            where = ".".join(str(x) for x in first["loc"])
            raise InputError(
                f"key map {label} is not a valid migration map ({where}: {first['msg']})"
            ) from None
        return [(m.from_key, m.to_key) for m in mmap.migrations], mmap.key_comparison
    if isinstance(data, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in data.items()):
        return sorted(data.items()), default
    raise InputError(
        f'key map {label}: expected a migration map from \'citeproof dedupe\' or an object {{"old": "new"}}'
    )


def _from_table(text: str, label: str, default: KeyComparison) -> tuple[list[tuple[str, str]], KeyComparison]:
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    if not lines:
        return [], default
    delimiter = "\t" if "\t" in lines[0] else ","
    rows = [
        [cell.strip() for cell in row]
        for row in csv.reader(io.StringIO("\n".join(lines)), delimiter=delimiter)
    ]
    header = [h.lower() for h in rows[0]]
    old_col, new_col, cmp_col = 0, 1, None
    body = rows
    if "from" in header and "to" in header:
        old_col, new_col = header.index("from"), header.index("to")
        cmp_col = header.index("key_comparison") if "key_comparison" in header else None
        body = rows[1:]
    elif header[:2] in (["old", "new"], ["old_key", "new_key"]):
        body = rows[1:]
    pairs: list[tuple[str, str]] = []
    comparisons: set[str] = set()
    for n, row in enumerate(body, start=2 if body is not rows else 1):
        if len(row) <= max(old_col, new_col):
            raise InputError(f"key map {label}: row {n} needs an old and a new key")
        old, new = row[old_col].lstrip("'"), row[new_col].lstrip("'")
        if not old or not new:
            raise InputError(f"key map {label}: row {n} has an empty key")
        pairs.append((old, new))
        if cmp_col is not None and len(row) > cmp_col and row[cmp_col]:
            comparisons.add(row[cmp_col])
    if len(comparisons) > 1:
        raise InputError(f"key map {label} mixes key comparisons ({', '.join(sorted(comparisons))})")
    return pairs, _comparison(next(iter(comparisons), None), default)


def load_key_map(path: Path, *, exact: bool = False) -> tuple[list[tuple[str, str]], KeyComparison]:
    """The ``(old, new)`` pairs of a key map file and its key comparison."""
    default: KeyComparison = "biber_exact" if exact else "bibtex_casefold"
    try:
        size = path.stat().st_size
        if size > _MAX_MAP_BYTES:
            raise InputError(f"key map {path} is larger than {_MAX_MAP_BYTES // (1024 * 1024)} MiB")
        data = path.read_bytes()
    except FileNotFoundError:
        raise InputError(f"key map {path} does not exist") from None
    except IsADirectoryError:
        raise InputError(f"key map {path} is a folder: give the map file") from None
    except OSError as exc:
        raise InputError(f"key map {path} cannot be read ({exc.strerror})") from None
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise InputError(f"key map {path} is not UTF-8 text") from None
    label = str(path)
    if text.lstrip().startswith(("{", "[")):
        pairs, comparison = _from_json(text, label, default)
    else:
        pairs, comparison = _from_table(text, label, default)
    if exact:
        comparison = "biber_exact"
    return pairs, comparison


# ----------------------------------------------------------------------------- the files
def _tex_files(inputs: Sequence[str], cwd: Path) -> list[Path]:
    if not inputs:
        raise UsageError("no LaTeX file given: name the .tex files (or a folder) whose citations to rename")
    found: dict[str, Path] = {}
    for raw in inputs:
        path = Path(os.path.expanduser(raw))
        path = path if path.is_absolute() else cwd / path
        if path.is_dir():
            for dirpath, dirnames, filenames in os.walk(path):
                dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d != "citeproof-out")
                for name in sorted(filenames):
                    if name.lower().endswith(TEX_SUFFIXES) and not name.startswith("."):
                        f = Path(dirpath) / name
                        found.setdefault(os.path.normcase(str(f.resolve())), f)
        elif path.is_file():
            found.setdefault(os.path.normcase(str(path.resolve())), path)
        elif path.exists():
            raise InputError(f"input {raw} is not a regular file")
        else:
            raise InputError(f"input {raw} does not exist")
        if len(found) > _MAX_FILES:
            raise InputError(f"more than {_MAX_FILES} LaTeX files: name the files to migrate")
    if not found:
        raise InputError("the folders given contain no .tex files")
    return [found[k] for k in sorted(found)]


def _label(path: Path, base: Path) -> str:
    """The path shown in the diff: relative to ``base`` (POSIX separators)."""
    try:
        return path.resolve().relative_to(base).as_posix()
    except ValueError:
        return path.resolve().as_posix().lstrip("/")


def _base_folder(files: Sequence[Path], cwd: Path) -> Path:
    here = cwd.resolve()
    resolved = [f.resolve() for f in files]
    if all(f.is_relative_to(here) for f in resolved):
        return here
    try:
        return Path(os.path.commonpath([str(f.parent) for f in resolved]))
    except ValueError:  # Windows: files on different drives
        drives = sorted({f.drive or f.anchor for f in resolved})
        raise InputError(
            f"the files are on different drives ({', '.join(drives)}): they need one project folder",
            hint="Copy them into one folder, or run the command once per drive.",
        ) from None


def _write_in_place(path: Path, original: bytes, migrated: bytes) -> None:
    try:
        current = path.read_bytes()
        mode = path.stat().st_mode & 0o7777
    except OSError as exc:
        raise StorageError(f"cannot read {path} again before writing ({exc.strerror})") from None
    if current != original:
        raise InputError(f"{path} changed while CiteProof was working: nothing was written to it; run again")
    target = OutputDir(path.parent, create=False).write_bytes(path.name, migrated)
    with contextlib.suppress(OSError):  # permissions cannot always be restored (another owner)
        os.chmod(target, mode)


def _report(console: Console, migrations: Sequence[TexMigration], keys_in_map: int) -> None:
    changed = [m for m in migrations if m.changed]
    renamed = sum(n for m in migrations for _, _, n in m.renamed())
    dropped = sum(1 for m in migrations for e in m.edits if e.action == "drop")
    if changed:
        text = f"{renamed} citation key reference(s) renamed in {len(changed)} of {len(migrations)} file(s)"
        if dropped:
            text += f"; {dropped} repeated key(s) removed"
        console.note(text + ".")
    else:
        console.note(
            f"No citation in the {len(migrations)} file(s) uses a key of the map ({keys_in_map} key(s))."
        )
    for m in migrations:
        for d in m.diagnostics:
            if d.code.startswith("tex.migration_") or d.code == "tex.scanner_disagreement":
                console.note(f"warning: {m.path}: {diagnostic_message(d)}")
    if console.verbose:
        for m in migrations:
            for old, new, n in m.renamed():
                console.note(f"  {m.path}: {old} -> {new} ({n}x)")


@command
def migrate_keys(
    inputs: Annotated[
        list[str] | None,
        typer.Argument(help="LaTeX files or folders.", metavar="TEX...", show_default=False),
    ] = None,
    map_file: Annotated[
        Path | None,
        typer.Option(
            "--map",
            help="Key map: migration-map.json/.csv from 'citeproof dedupe', a CSV old,new or a JSON object.",
            metavar="MAP",
            show_default=False,
        ),
    ] = None,
    write: Annotated[
        bool,
        typer.Option("--write", help="Rewrite the files in place (default: print the diff only)."),
    ] = False,
    exact_keys: Annotated[
        bool,
        typer.Option(
            "--exact-keys",
            help="Match keys exactly, as biber does (default: ignore letter case, as BibTeX does).",
        ),
    ] = False,
    drop_repeated: Annotated[
        bool,
        typer.Option(
            "--drop-repeated",
            help=r"Remove a key that a \cite lists twice after the renaming (e.g. \cite{a,b} with b -> a).",
        ),
    ] = False,
    *,
    g: GlobalOptions,
) -> None:
    """Rename citation keys in LaTeX files, as a diff or in place."""
    console = Console.for_options(g)
    if map_file is None:
        raise UsageError("--map MAP is required: the file that lists the old and new keys")
    cwd = Path.cwd()
    map_path = map_file if map_file.is_absolute() else cwd / map_file
    pairs, comparison = load_key_map(map_path, exact=exact_keys)
    key_map = build_key_map(pairs, comparison)
    files = _tex_files(tuple(inputs or ()), cwd)
    base = _base_folder(files, cwd)
    if write and g.dry_run:
        console.note("--dry-run: no file is changed; the diff is printed instead.")
    in_place = write and not g.dry_run
    migrations: list[TexMigration] = []
    for f in files:
        try:
            data = f.read_bytes()
        except OSError as exc:
            raise InputError(f"input {f} cannot be read ({exc.strerror})") from None
        migrations.append(migrate_tex(data, key_map, path=_label(f, base), drop_repeated_keys=drop_repeated))
    if not len(key_map):
        console.note("The key map renames no key.")
    _report(console, migrations, len(key_map))
    changed = [(f, m) for f, m in zip(files, migrations, strict=True) if m.changed]
    if not in_place:
        if changed:
            diff = diff_report([FileChange(m.path or f.name, m.original, m.migrated) for f, m in changed])
            emit_bytes(diff)
            console.note("Nothing was changed; add --write to rewrite the files.")
        return
    for f, m in changed:
        _write_in_place(f, m.original, m.migrated)
    if changed:
        console.note(f"Rewrote {len(changed)} file(s): " + ", ".join(m.path or "" for _, m in changed))


def register(app: typer.Typer) -> None:
    app.command("migrate-keys", help=MIGRATE_HELP, no_args_is_help=True)(migrate_keys)
