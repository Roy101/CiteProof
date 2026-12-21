r"""Parser-based, byte-preserving citation-key migration in LaTeX sources (``.tex``).

Given a key map (``old -> new``, usually the :class:`~citeproof.model.duplicates.KeyMigrationMap`
of the duplicate engine), :func:`migrate_tex` rewrites the keys of every recognised citation
command of one file and returns the new bytes, the edits and a unified diff. Nothing is
written here: callers show the diff (the default) and write the bytes only when asked.

How it works (docs/research/11 section 6):

* The file is scanned by :func:`citeproof.formats.latex.scanner.scan_tex`, which locates the
  commands with two independent front ends (pylatexenc and a fallback lexer). Both treat
  ``%`` comments, ``\verb``-like macros and verbatim-like environments (``verbatim``,
  ``lstlisting``, ``minted``, ``comment``, declared ``fancyvrb`` environments, ...) as
  opaque, so keys written there are never seen and never changed.
* Every key reference carries the exact code-point span of the key itself; surrounding
  spaces, line breaks and comments inside the key list are not part of it. Commands in
  ``\iffalse`` blocks, in macro definitions and after ``\end{document}`` are rewritten too
  (a rename keeps them consistent); keys containing ``#`` (macro parameters) are not.
* Where the two front ends disagree about a command, its keys are left alone and a
  ``tex.migration_skipped_disagreement`` diagnostic is emitted instead of guessing.
* Edits are applied to the original **bytes** (code-point spans are converted to byte
  offsets), so line endings, encodings and invalid bytes outside the key spans survive
  unchanged. After splicing, :func:`verify_preserved` proves that every byte outside the
  edited spans is identical; a violation is an internal error, never silent output.
* Keys are compared case-insensitively for bibtex (``bibtex_casefold``) and exactly for
  biber (``biber_exact``), as in :data:`~citeproof.model.duplicates.KeyComparison`.
* After a merge a command can cite the same key twice (``\cite{a,b}`` with ``b -> a``).
  This is reported (``tex.migration_repeated_key``); with ``drop_repeated_keys`` the repeat
  and its preceding comma are removed, unless a comment sits between them.
* Hand-written ``\bibitem`` labels are renamed only with ``rewrite_bibitems``; otherwise a
  mapped ``\bibitem`` key is reported.

Pure: bytes in, values out.
"""

from __future__ import annotations

import difflib
import itertools
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Final, Literal

from citeproof.core.diagnostics import diagnostic
from citeproof.errors import InternalError, UsageError
from citeproof.formats.latex.scanner import CiteKind, KeyRef, TexScan, safe_arg, scan_tex
from citeproof.model.duplicates import KeyComparison, KeyMigrationMap, normalize_key
from citeproof.model.fields import Diagnostic

__all__ = [
    "EditAction",
    "KeyEdit",
    "KeyMap",
    "TexMigration",
    "build_key_map",
    "combined_diff",
    "key_map_from_migration_map",
    "migrate_files",
    "migrate_tex",
    "unified_diff",
    "verify_preserved",
]

#: ``rename`` replaces a key; ``drop`` removes a repeated key with its preceding comma.
EditAction = Literal["rename", "drop"]

#: A citation key as it can appear in a key list (what the scanner reads as one key).
_VALID_KEY: Final = re.compile(r"[^\s,%{}#\\]+")
_DEFAULT_LABEL: Final = "input.tex"


# ---------------------------------------------------------------------------------------------
# key maps
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class KeyMap:
    """A validated key map: ``(normalized old key, new key)`` pairs sorted by old key.

    Exact identity pairs (``k -> k``) are dropped. Chains (``a -> b``, ``b -> c``) and keys
    with two different targets are refused when the map is built.
    """

    comparison: KeyComparison
    pairs: tuple[tuple[str, str], ...]

    def lookup(self, key: str) -> str | None:
        """The new key for ``key`` under the map's key comparison, or None."""
        norm = normalize_key(key, self.comparison)
        lo, hi = 0, len(self.pairs)
        while lo < hi:
            mid = (lo + hi) // 2
            if self.pairs[mid][0] < norm:
                lo = mid + 1
            else:
                hi = mid
        if lo < len(self.pairs) and self.pairs[lo][0] == norm:
            return self.pairs[lo][1]
        return None

    def __len__(self) -> int:
        return len(self.pairs)


def _check_key(key: str, role: str) -> None:
    if key == "*" or _VALID_KEY.fullmatch(key) is None:
        raise UsageError(f"invalid {role} key in the key map: {safe_arg(key)!r}")


def build_key_map(
    mapping: Mapping[str, str] | Iterable[tuple[str, str]],
    comparison: KeyComparison = "bibtex_casefold",
) -> KeyMap:
    """Validate ``mapping`` (``old -> new``) and build a :class:`KeyMap`.

    Raises :class:`~citeproof.errors.UsageError` for keys that cannot appear in a key list,
    a key mapped to two different targets, or a chain (a target that is itself migrated).
    A rename that only changes letter case is allowed under ``bibtex_casefold``.
    """
    items = sorted(mapping.items() if isinstance(mapping, Mapping) else mapping)
    targets: dict[str, str] = {}
    for old, new in items:
        _check_key(old, "old")
        _check_key(new, "new")
        if old == new:
            continue
        norm = normalize_key(old, comparison)
        previous = targets.get(norm)
        if previous is not None and previous != new:
            raise UsageError(
                f"key {safe_arg(old)!r} is mapped to both {safe_arg(previous)!r} and {safe_arg(new)!r}"
            )
        targets[norm] = new
    for norm, new in sorted(targets.items()):
        target_norm = normalize_key(new, comparison)
        if target_norm != norm and target_norm in targets:
            raise UsageError(
                f"the key map is not flattened: target {safe_arg(new)!r} is itself migrated "
                f"to {safe_arg(targets[target_norm])!r}"
            )
    return KeyMap(comparison=comparison, pairs=tuple(sorted(targets.items())))


def key_map_from_migration_map(migration_map: KeyMigrationMap) -> KeyMap:
    """The :class:`KeyMap` of a duplicate-engine migration map (its own key comparison)."""
    return build_key_map(
        [(m.from_key, m.to_key) for m in migration_map.migrations], migration_map.key_comparison
    )


# ---------------------------------------------------------------------------------------------
# results
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class KeyEdit:
    """One edit: the code-point span ``[start, end)`` and byte span of the original text.

    For ``rename`` the span is exactly the old key; for ``drop`` it runs from the comma
    before the repeated key to the key's end and ``new_key`` is empty.
    """

    action: EditAction
    old_key: str
    new_key: str
    command: str
    status: str
    start: int
    end: int
    byte_start: int
    byte_end: int
    line: int
    column: int
    replacement: bytes


@dataclass(frozen=True, slots=True)
class TexMigration:
    """The migration of one file. ``migrated == original`` when nothing changed."""

    path: str | None
    encoding: str
    original: bytes
    migrated: bytes
    edits: tuple[KeyEdit, ...]
    diagnostics: tuple[Diagnostic, ...]
    diff: str

    @property
    def changed(self) -> bool:
        return self.migrated != self.original

    def renamed(self) -> tuple[tuple[str, str, int], ...]:
        """``(old key, new key, count)`` for every rename, sorted."""
        counts: dict[tuple[str, str], int] = {}
        for e in self.edits:
            if e.action == "rename":
                counts[(e.old_key, e.new_key)] = counts.get((e.old_key, e.new_key), 0) + 1
        return tuple((a, b, n) for (a, b), n in sorted(counts.items()))


# ---------------------------------------------------------------------------------------------
# migration
# ---------------------------------------------------------------------------------------------


@dataclass(slots=True)
class _Planned:
    action: EditAction
    old_key: str
    new_key: str
    command: str
    status: str
    start: int
    end: int


class _Migrator:
    def __init__(self, scan: TexScan, key_map: KeyMap, drop_repeated: bool) -> None:
        self.scan = scan
        self.key_map = key_map
        self.drop_repeated = drop_repeated
        self.diagnostics: list[Diagnostic] = []
        self.disputed = frozenset(
            d.location.byte_start
            for d in scan.diagnostics
            if d.code == "tex.scanner_disagreement"
            and d.location is not None
            and d.location.byte_start is not None
            and d.location.byte_end is not None
            and d.location.byte_end > d.location.byte_start
        )

    def diag(self, code: str, args: Mapping[str, str], start: int, end: int) -> None:
        self.diagnostics.append(diagnostic(code, args, self.scan.location(start, end)))

    def line(self, pos: int) -> str:
        return str(self.scan.index.line(pos))

    def _usable(self, ref: KeyRef) -> bool:
        """A key whose span holds exactly the key text (not a wrapper's fixed key or ``*``)."""
        return ref.key != "*" and "#" not in ref.key and self.scan.text[ref.start : ref.end] == ref.key

    def _writable(self, new: str) -> bool:
        return self.scan.encoding == "utf-8" or new.isascii()

    def commands(self) -> list[_Planned]:
        planned: list[_Planned] = []
        text = self.scan.text
        for cmd in self.scan.commands:
            label = "\\" + cmd.name
            disputed = self.scan.index.byte(cmd.start) in self.disputed
            for group in cmd.key_groups:
                finals: list[str | None] = []
                renamed: list[bool] = []
                for ref in group:
                    new = self.key_map.lookup(ref.key) if self._usable(ref) else None
                    if new is None or new == ref.key:
                        finals.append(ref.key if self._usable(ref) else None)
                        renamed.append(False)
                        continue
                    if disputed:
                        self.diag(
                            "tex.migration_skipped_disagreement",
                            {"key": safe_arg(ref.key), "command": label, "line": self.line(ref.start)},
                            ref.start,
                            ref.end,
                        )
                        finals.append(ref.key)
                        renamed.append(False)
                        continue
                    if not self._writable(new):
                        self.diag(
                            "tex.migration_unencodable_key",
                            {
                                "key": safe_arg(new),
                                "encoding": self.scan.encoding,
                                "command": label,
                                "line": self.line(ref.start),
                            },
                            ref.start,
                            ref.end,
                        )
                        finals.append(ref.key)
                        renamed.append(False)
                        continue
                    planned.append(_Planned("rename", ref.key, new, cmd.name, cmd.status, ref.start, ref.end))
                    finals.append(new)
                    renamed.append(True)
                planned = self._repeats(planned, group, finals, renamed, cmd.name, cmd.status, text)
        return planned

    def _repeats(
        self,
        planned: list[_Planned],
        group: tuple[KeyRef, ...],
        finals: list[str | None],
        renamed: list[bool],
        name: str,
        status: str,
        text: str,
    ) -> list[_Planned]:
        """Report (and with ``drop_repeated`` remove) keys repeated because of the migration."""
        first: dict[str, int] = {}
        label = "\\" + name
        for i, final in enumerate(finals):
            if final is None:
                continue
            norm = normalize_key(final, self.key_map.comparison)
            j = first.get(norm)
            if j is None:
                first[norm] = i
                continue
            if not (renamed[i] or renamed[j]):
                continue  # repeated before the migration: not ours to report
            ref = group[i]
            between = text[group[i - 1].end : ref.start]
            comma = between.rfind(",")
            if self.drop_repeated and "%" not in between and comma >= 0:
                start = group[i - 1].end + comma
                planned = [p for p in planned if not (p.start == ref.start and p.end == ref.end)]
                planned.append(_Planned("drop", ref.key, "", name, status, start, ref.end))
                self.diag(
                    "tex.migration_repeated_key_dropped",
                    {"key": safe_arg(final), "command": label, "line": self.line(ref.start)},
                    start,
                    ref.end,
                )
            else:
                self.diag(
                    "tex.migration_repeated_key",
                    {"key": safe_arg(final), "command": label, "line": self.line(ref.start)},
                    ref.start,
                    ref.end,
                )
        return planned

    def bibitems(self, rewrite: bool) -> list[_Planned]:
        planned: list[_Planned] = []
        for item in self.scan.bibitems:
            new = self.key_map.lookup(item.key)
            if new is None or new == item.key:
                continue
            if self.scan.text[item.key_start : item.key_end] != item.key:
                continue
            if not rewrite:
                self.diag(
                    "tex.migration_bibitem_key",
                    {"key": safe_arg(item.key), "line": self.line(item.key_start)},
                    item.key_start,
                    item.key_end,
                )
                continue
            if not self._writable(new):
                self.diag(
                    "tex.migration_unencodable_key",
                    {
                        "key": safe_arg(new),
                        "encoding": self.scan.encoding,
                        "command": "\\bibitem",
                        "line": self.line(item.key_start),
                    },
                    item.key_start,
                    item.key_end,
                )
                continue
            planned.append(
                _Planned("rename", item.key, new, "bibitem", "active", item.key_start, item.key_end)
            )
        return planned


def _encode(text: str, encoding: str) -> bytes:
    return text.encode("utf-8" if encoding == "utf-8" else "latin-1", errors="strict")


def _finalize(scan: TexScan, planned: list[_Planned]) -> tuple[KeyEdit, ...]:
    """Sort and de-duplicate the planned edits; overlapping edits are an internal error."""
    unique: dict[tuple[int, int], _Planned] = {}
    for p in planned:
        seen = unique.get((p.start, p.end))
        if seen is not None and (seen.action, seen.new_key) != (p.action, p.new_key):
            raise InternalError("two different edits were planned for the same key span")
        unique.setdefault((p.start, p.end), p)
    ordered = [unique[k] for k in sorted(unique)]
    for a, b in itertools.pairwise(ordered):
        if a.end > b.start:
            raise InternalError("overlapping key-migration edits")
    edits: list[KeyEdit] = []
    for p in ordered:
        line, column = scan.index.line_col(p.start)
        edits.append(
            KeyEdit(
                action=p.action,
                old_key=p.old_key,
                new_key=p.new_key,
                command=p.command,
                status=p.status,
                start=p.start,
                end=p.end,
                byte_start=scan.index.byte(p.start),
                byte_end=scan.index.byte(p.end),
                line=line,
                column=column,
                replacement=_encode(p.new_key, scan.encoding),
            )
        )
    return tuple(edits)


def _splice(original: bytes, edits: tuple[KeyEdit, ...]) -> bytes:
    parts: list[bytes] = []
    last = 0
    for e in edits:
        parts.append(original[last : e.byte_start])
        parts.append(e.replacement)
        last = e.byte_end
    parts.append(original[last:])
    return b"".join(parts)


def verify_preserved(original: bytes, migrated: bytes, edits: Iterable[KeyEdit]) -> bool:
    """True when ``migrated`` equals ``original`` outside the edit spans, piece by piece,
    and each edit span holds exactly its replacement."""
    shift = 0
    last = 0
    for e in sorted(edits, key=lambda x: x.byte_start):
        if e.byte_start < last:
            return False
        if original[last : e.byte_start] != migrated[last + shift : e.byte_start + shift]:
            return False
        new_start = e.byte_start + shift
        if migrated[new_start : new_start + len(e.replacement)] != e.replacement:
            return False
        shift += len(e.replacement) - (e.byte_end - e.byte_start)
        last = e.byte_end
    return original[last:] == migrated[last + shift :] and len(migrated) == len(original) + shift


def _diag_key(d: Diagnostic) -> tuple[int, int, str, tuple[tuple[str, str], ...]]:
    loc = d.location
    start = loc.byte_start if loc is not None and loc.byte_start is not None else -1
    end = loc.byte_end if loc is not None and loc.byte_end is not None else -1
    return start, end, d.code, tuple(sorted(d.args.items()))


def migrate_tex(
    data: bytes | str,
    key_map: KeyMap,
    *,
    path: str | None = None,
    extra_cite_macros: Mapping[str, CiteKind] | None = None,
    drop_repeated_keys: bool = False,
    rewrite_bibitems: bool = False,
    context_lines: int = 3,
) -> TexMigration:
    """Migrate the citation keys of one LaTeX file.

    ``data`` is the file's bytes (a ``str`` is encoded as UTF-8). ``path`` is the
    project-relative path used in diagnostics and diff headers. ``extra_cite_macros``
    declares further citation commands by signature kind, as for
    :func:`~citeproof.formats.latex.scanner.scan_tex`. Never raises on malformed LaTeX:
    commands that cannot be read are left unchanged and reported.
    """
    original = data if isinstance(data, bytes) else data.encode("utf-8", errors="surrogateescape")
    scan = scan_tex(original, path=path, extra_cite_macros=extra_cite_macros)
    migrator = _Migrator(scan, key_map, drop_repeated_keys)
    planned = migrator.commands() if len(key_map) else []
    if len(key_map):
        planned += migrator.bibitems(rewrite_bibitems)
    edits = _finalize(scan, planned)
    migrated = _splice(original, edits) if edits else original
    if not verify_preserved(original, migrated, edits):
        raise InternalError("key migration changed bytes outside the edited key spans")
    diagnostics = tuple(sorted((*scan.diagnostics, *migrator.diagnostics), key=_diag_key))
    label = path or _DEFAULT_LABEL
    diff = (
        unified_diff(original, migrated, label, encoding=scan.encoding, context_lines=context_lines)
        if edits
        else ""
    )
    return TexMigration(
        path=path,
        encoding=scan.encoding,
        original=original,
        migrated=migrated,
        edits=edits,
        diagnostics=diagnostics,
        diff=diff,
    )


def migrate_files(
    files: Mapping[str, bytes],
    key_map: KeyMap,
    *,
    extra_cite_macros: Mapping[str, CiteKind] | None = None,
    drop_repeated_keys: bool = False,
    rewrite_bibitems: bool = False,
    context_lines: int = 3,
) -> tuple[TexMigration, ...]:
    """Migrate several files (``project-relative path -> bytes``), each on its own, sorted by path."""
    return tuple(
        migrate_tex(
            files[p],
            key_map,
            path=p,
            extra_cite_macros=extra_cite_macros,
            drop_repeated_keys=drop_repeated_keys,
            rewrite_bibitems=rewrite_bibitems,
            context_lines=context_lines,
        )
        for p in sorted(files)
    )


# ---------------------------------------------------------------------------------------------
# unified diffs
# ---------------------------------------------------------------------------------------------


def _lines(text: str) -> list[str]:
    """Lines split at ``\\n`` only, each keeping its terminator (``\\r\\n`` stays intact)."""
    lines = text.split("\n")
    out = [line + "\n" for line in lines[:-1]]
    if lines[-1]:
        out.append(lines[-1])
    return out


def unified_diff(
    before: bytes,
    after: bytes,
    path: str = _DEFAULT_LABEL,
    *,
    encoding: str = "utf-8",
    context_lines: int = 3,
) -> str:
    """A ``git``-style unified diff (``a/<path>``, ``b/<path>``) without timestamps.

    ``encoding`` is the file's decoding (``utf-8`` or the lossless ``latin-1`` fallback);
    a missing final line break is marked as ``patch`` expects.
    """
    codec = "utf-8" if encoding == "utf-8" else "latin-1"
    a = _lines(before.decode(codec, errors="surrogateescape"))
    b = _lines(after.decode(codec, errors="surrogateescape"))
    out: list[str] = []
    for line in difflib.unified_diff(a, b, f"a/{path}", f"b/{path}", n=context_lines, lineterm="\n"):
        if line.endswith("\n"):
            out.append(line)
        else:
            out.append(line + "\n\\ No newline at end of file\n")
    return "".join(out)


def combined_diff(migrations: Iterable[TexMigration]) -> str:
    """The diffs of several files, concatenated in path order."""
    return "".join(m.diff for m in sorted(migrations, key=lambda m: m.path or ""))
