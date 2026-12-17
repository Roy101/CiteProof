"""Atomic output writes (temp file + rename) into the output directory; never writes outside it.

:class:`OutputDir` is bound to one base directory (the report output directory, or the
project root for explicitly requested in-place writes such as an approved ``.bib``
correction). Every write:

* takes a project-relative POSIX path (no absolute paths, no ``..``, no backslashes, no
  empty or ``.`` segments);
* creates missing parent directories and checks, after resolving symlinks, that the
  parent still lies inside the base directory (a symlinked sub-directory that points
  elsewhere is refused);
* refuses to replace a target that is a symlink or not a regular file;
* writes a temporary file in the same directory, flushes and ``fsync``s it, sets mode
  0644, and renames it over the target with ``os.replace`` (atomic on POSIX), then
  ``fsync``s the directory. On any failure the temporary file is removed and the target
  is unchanged.

Path violations raise :class:`~citeproof.errors.UsageError` (exit 2): they come from
configuration or command-line arguments. Operating-system failures (permissions, a full
disk) raise :class:`~citeproof.errors.StorageError` (exit 6).
"""

from __future__ import annotations

import contextlib
import os
import stat
import tempfile
from collections.abc import Mapping
from pathlib import Path, PurePosixPath

from citeproof.errors import StorageError, UsageError

__all__ = ["FILE_MODE", "OutputDir", "check_relative_path"]

#: Permissions of written files (independent of the process umask, for reproducibility).
FILE_MODE = 0o644


def check_relative_path(rel: str) -> PurePosixPath:
    """Validate an output path relative to the base directory and return it."""
    if not rel or "\x00" in rel or "\\" in rel:
        raise UsageError(f"invalid output path {rel!r}")
    if rel.startswith("/") or (len(rel) > 1 and rel[1] == ":"):
        raise UsageError(f"output path {rel!r} must be relative to the output directory")
    parts = rel.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise UsageError(f"output path {rel!r} must not contain empty, '.' or '..' segments")
    return PurePosixPath(rel)


class OutputDir:
    """Writes files atomically below one base directory."""

    def __init__(self, base: str | os.PathLike[str], *, create: bool = True) -> None:
        path = Path(base)
        try:
            if create:
                path.mkdir(parents=True, exist_ok=True)
            self._base = path.resolve(strict=True)
        except OSError as exc:
            raise StorageError(
                f"output directory {os.fspath(base)!r} is unavailable ({exc.strerror})"
            ) from None
        if not self._base.is_dir():
            raise UsageError(f"output directory {os.fspath(base)!r} is not a directory")

    @property
    def base(self) -> Path:
        return self._base

    def target(self, rel: str) -> Path:
        """Absolute target path of ``rel`` (validated lexically; parents are not created)."""
        return self._base.joinpath(*check_relative_path(rel).parts)

    def _parent(self, rel_path: PurePosixPath) -> Path:
        current = self._base
        for part in rel_path.parts[:-1]:
            current = current / part
            try:
                current.mkdir(exist_ok=True)
            except FileExistsError:
                pass  # a non-directory: caught by the checks below
            except OSError as exc:
                raise StorageError(
                    f"cannot create output directory for {rel_path.as_posix()!r} ({exc.strerror})"
                ) from None
            try:
                real = current.resolve(strict=True)
            except (OSError, RuntimeError):
                raise UsageError(
                    f"output path {rel_path.as_posix()!r}: {part!r} cannot be resolved"
                ) from None
            if not real.is_relative_to(self._base):
                raise UsageError(f"output path {rel_path.as_posix()!r} escapes the output directory")
            if not real.is_dir():
                raise UsageError(f"output path {rel_path.as_posix()!r}: {part!r} is not a directory")
        return self._base.joinpath(*rel_path.parts[:-1]).resolve(strict=True)

    def write_bytes(self, rel: str, data: bytes) -> Path:
        """Atomically write ``data`` to ``rel``; returns the absolute target path."""
        rel_path = check_relative_path(rel)
        parent = self._parent(rel_path)
        target = parent / rel_path.name
        try:
            st = os.lstat(target)
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise StorageError(f"cannot inspect output {rel!r} ({exc.strerror})") from None
        else:
            if not stat.S_ISREG(st.st_mode):
                raise UsageError(
                    f"output {rel!r} exists and is not a regular file (symlinks are not replaced)"
                )
        tmp_name: str | None = None
        try:
            fd, tmp_name = tempfile.mkstemp(dir=parent, prefix=f".{rel_path.name}.", suffix=".tmp")
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp_name, FILE_MODE)
            os.replace(tmp_name, target)
            tmp_name = None
            self._fsync_dir(parent)
        except OSError as exc:
            raise StorageError(f"cannot write output {rel!r} ({exc.strerror})") from None
        finally:
            if tmp_name is not None:
                with contextlib.suppress(OSError):
                    os.unlink(tmp_name)
        return target

    def write_text(self, rel: str, text: str, *, encoding: str = "utf-8") -> Path:
        """Atomically write ``text`` (no newline translation; lone surrogates round-trip)."""
        return self.write_bytes(rel, text.encode(encoding, errors="surrogateescape"))

    def write_many(self, files: Mapping[str, bytes]) -> tuple[Path, ...]:
        """Write several files in sorted path order (each one atomically)."""
        for rel in files:
            check_relative_path(rel)
        return tuple(self.write_bytes(rel, files[rel]) for rel in sorted(files))

    @staticmethod
    def _fsync_dir(directory: Path) -> None:
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
        try:
            dfd = os.open(directory, flags)
        except OSError:
            return  # not supported on this platform/filesystem; the rename is still atomic
        try:
            with contextlib.suppress(OSError):
                os.fsync(dfd)
        finally:
            os.close(dfd)
