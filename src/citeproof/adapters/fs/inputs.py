"""Read input artifacts safely (size limits, no symlink escape from the project root), compute
artifact ids, decode text (UTF-8 with surrogateescape, Latin-1 fallback recorded).

Reading (:func:`read_input`, :func:`read_inputs`):

* The project root is resolved once. Every input must lie inside it, both lexically (the
  path the user named) and physically (after resolving every symlink). A symlink, or a
  symlinked directory, that points outside the root is rejected with :class:`InputError`.
* Only regular files are read (no directories, FIFOs or devices). The file is opened by its
  resolved path with ``O_NOFOLLOW`` and checked with ``fstat`` on the open descriptor, so it
  cannot be swapped for a symlink between the check and the read.
* Each artifact is bounded by :class:`InputLimits`; at most ``limit + 1`` bytes are read, so
  a file that grows while being read is still refused.
* ``artifact_id`` is the SHA-256 of the exact bytes; ``rel_path`` is the project-relative
  POSIX path (models never store absolute paths). A relative input path is taken relative
  to the project root (callers resolve user-typed, working-directory-relative paths first).

Decoding (:func:`decode_text`) is deterministic and lossless (``encode_text`` returns the
original bytes):

1. a UTF-8 byte-order mark selects ``utf-8-sig``; a UTF-16 BOM selects ``utf-16-le`` or
   ``utf-16-be`` when the bytes decode strictly (the BOM is not part of the text and is
   restored by ``encode_text``);
2. valid UTF-8 decodes as ``utf-8``;
3. bytes that are mostly UTF-8 (they contain well-formed multi-byte sequences and at most
   as many invalid bytes) decode as ``utf-8`` with ``surrogateescape``; the stray bytes
   survive as lone surrogates;
4. anything else is a single-byte legacy file: ``cp1252`` when it uses bytes 0x80-0x9F and
   they all map in cp1252 (Windows "smart quotes"), otherwise ``latin-1``.

Cases 3 and 4 set ``fallback=True``; the caller records the format-specific diagnostic
(``bib.encoding_fallback``, ``tex.encoding_fallback``) with :attr:`DecodedText.encoding`.
"""

from __future__ import annotations

import codecs
import hashlib
import os
import stat
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from citeproof.adapters.platform import read_flags
from citeproof.errors import InputError

__all__ = [
    "DEFAULT_LIMITS",
    "DecodedText",
    "InputLimits",
    "RawInput",
    "decode_text",
    "encode_text",
    "read_input",
    "read_inputs",
    "resolve_input_path",
]

_MIB = 1024 * 1024


@dataclass(frozen=True, slots=True)
class InputLimits:
    """Per-artifact size limits in bytes.

    ``max_bytes`` bounds every artifact; ``max_pdf_bytes`` applies instead to files that
    start with the PDF magic ``%PDF-`` (PDFs with embedded fonts and figures are legitimately
    larger than any text input).
    """

    max_bytes: int = 32 * _MIB
    max_pdf_bytes: int = 256 * _MIB

    def __post_init__(self) -> None:
        if self.max_bytes < 0 or self.max_pdf_bytes < 0:
            raise ValueError("input size limits must be non-negative")


DEFAULT_LIMITS = InputLimits()


@dataclass(frozen=True, slots=True)
class RawInput:
    """The bytes of one input artifact plus its identity."""

    rel_path: str
    artifact_id: str
    data: bytes

    @property
    def size(self) -> int:
        return len(self.data)


@dataclass(frozen=True, slots=True)
class DecodedText:
    """Text decoded from input bytes; ``encode_text(text, encoding) == original bytes``."""

    text: str
    encoding: str
    fallback: bool


# -- paths ---------------------------------------------------------------------------------------


def _project_root(root: str | os.PathLike[str]) -> Path:
    try:
        real = Path(root).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise InputError(f"project root {os.fspath(root)!r} does not exist or cannot be resolved") from exc
    if not real.is_dir():
        raise InputError(f"project root {os.fspath(root)!r} is not a directory")
    return real


def _lexical_rel(root: Path, path: str | os.PathLike[str]) -> str:
    """Project-relative POSIX path of ``path`` without following symlinks."""
    raw = os.fspath(path)
    if raw == "" or "\x00" in raw:
        raise InputError("empty or NUL-containing input path")
    candidate = Path(raw) if Path(raw).is_absolute() else root / raw
    normalized = Path(os.path.normpath(candidate))
    try:
        rel = normalized.relative_to(root)
    except ValueError:
        # A non-resolved absolute path whose prefix is a symlink to the root (e.g. the
        # caller passed the unresolved root): compare against the resolved parent instead.
        try:
            rel = normalized.parent.resolve(strict=True).joinpath(normalized.name).relative_to(root)
        except (OSError, RuntimeError, ValueError):
            raise InputError(f"input {raw!r} lies outside the project root") from None
    posix = PurePosixPath(*rel.parts).as_posix()
    if posix in ("", ".") or any(part == ".." for part in rel.parts):
        raise InputError(f"input {raw!r} lies outside the project root")
    return posix


def resolve_input_path(root: str | os.PathLike[str], path: str | os.PathLike[str]) -> tuple[Path, str]:
    """Return ``(resolved absolute path, project-relative POSIX path)`` for an input.

    Raises :class:`InputError` when the path is outside the project root lexically, when a
    symlink on the way leads outside it, or when the file does not exist.
    """
    real_root = _project_root(root)
    rel = _lexical_rel(real_root, path)
    lexical = real_root.joinpath(*PurePosixPath(rel).parts)
    try:
        real = lexical.resolve(strict=True)
    except FileNotFoundError:
        raise InputError(f"input {rel!r} does not exist") from None
    except (OSError, RuntimeError):
        raise InputError(f"input {rel!r} cannot be resolved (symlink loop or permission)") from None
    if not real.is_relative_to(real_root):
        raise InputError(f"input {rel!r} is a symlink that escapes the project root")
    return real, rel


# -- reading -------------------------------------------------------------------------------------

_PDF_MAGIC = b"%PDF-"


def _limit_for(head: bytes, limits: InputLimits) -> int:
    return limits.max_pdf_bytes if head.startswith(_PDF_MAGIC) else limits.max_bytes


def _read_bounded(fd: int, rel: str, limits: InputLimits) -> bytes:
    chunks: list[bytes] = []
    total = 0
    limit: int | None = None
    while True:
        chunk = os.read(fd, 1024 * 1024)
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
        if limit is None and total >= len(_PDF_MAGIC):
            limit = _limit_for(b"".join(chunks)[: len(_PDF_MAGIC)], limits)
        if limit is not None and total > limit:
            raise InputError(f"input {rel!r} exceeds the size limit of {limit} bytes")
    data = b"".join(chunks)
    if total > _limit_for(data, limits):
        raise InputError(f"input {rel!r} exceeds the size limit of {_limit_for(data, limits)} bytes")
    return data


def read_input(
    root: str | os.PathLike[str],
    path: str | os.PathLike[str],
    limits: InputLimits = DEFAULT_LIMITS,
) -> RawInput:
    """Read one input artifact below ``root`` (see the module docstring for the checks)."""
    real, rel = resolve_input_path(root, path)
    try:
        pre = os.stat(real)
    except OSError as exc:
        raise InputError(f"input {rel!r} cannot be read ({exc.strerror})") from None
    if not stat.S_ISREG(pre.st_mode):
        raise InputError(f"input {rel!r} is not a regular file")
    # O_NONBLOCK: opening a FIFO swapped in after the check must not block. O_BINARY (Windows):
    # read the raw bytes, no CRLF translation, so a file hashes the same on every system.
    try:
        fd = os.open(real, read_flags(nonblocking=True))
    except OSError as exc:
        raise InputError(f"input {rel!r} cannot be opened ({exc.strerror})") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise InputError(f"input {rel!r} is not a regular file")
        # Cheap early refusal by size; the bounded read below is authoritative.
        if st.st_size > max(limits.max_bytes, limits.max_pdf_bytes):
            raise InputError(
                f"input {rel!r} exceeds the size limit of {max(limits.max_bytes, limits.max_pdf_bytes)} bytes"
            )
        data = _read_bounded(fd, rel, limits)
    except OSError as exc:
        raise InputError(f"input {rel!r} cannot be read ({exc.strerror})") from None
    finally:
        os.close(fd)
    return RawInput(rel_path=rel, artifact_id=hashlib.sha256(data).hexdigest(), data=data)


def read_inputs(
    root: str | os.PathLike[str],
    paths: Iterable[str | os.PathLike[str]],
    limits: InputLimits = DEFAULT_LIMITS,
) -> tuple[RawInput, ...]:
    """Read several inputs; the result is sorted by ``(artifact_id, rel_path)``.

    The same file named twice (also via different spellings) is read once.
    """
    seen: dict[str, RawInput] = {}
    for p in paths:
        raw = read_input(root, p, limits)
        seen.setdefault(raw.rel_path, raw)
    return tuple(sorted(seen.values(), key=lambda r: (r.artifact_id, r.rel_path)))


# -- decoding ------------------------------------------------------------------------------------


def _is_mostly_utf8(data: bytes) -> bool:
    text = data.decode("utf-8", errors="surrogateescape")
    invalid = 0
    multibyte = 0
    for ch in text:
        o = ord(ch)
        if 0xDC80 <= o <= 0xDCFF:
            invalid += 1
        elif o >= 0x80:
            multibyte += 1
    return multibyte > 0 and invalid <= multibyte


def _uses_c1(data: bytes) -> bool:
    return any(0x80 <= b <= 0x9F for b in data)


def decode_text(data: bytes) -> DecodedText:
    """Decode input bytes deterministically and losslessly (module docstring, steps 1-4)."""
    if data.startswith(codecs.BOM_UTF8):
        try:
            return DecodedText(data.decode("utf-8-sig"), "utf-8-sig", fallback=False)
        except UnicodeDecodeError:
            pass  # a BOM followed by broken UTF-8: handled by the generic path below
    else:
        for bom, name in ((codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be")):
            if data.startswith(bom):
                try:
                    return DecodedText(data[len(bom) :].decode(name), name, fallback=False)
                except UnicodeDecodeError:
                    break
    try:
        return DecodedText(data.decode("utf-8"), "utf-8", fallback=False)
    except UnicodeDecodeError:
        pass
    if _is_mostly_utf8(data):
        return DecodedText(data.decode("utf-8", errors="surrogateescape"), "utf-8", fallback=True)
    if _uses_c1(data):
        try:
            return DecodedText(data.decode("cp1252"), "cp1252", fallback=True)
        except UnicodeDecodeError:
            pass  # 0x81, 0x8D, 0x8F, 0x90 or 0x9D are undefined in cp1252
    return DecodedText(data.decode("latin-1"), "latin-1", fallback=True)


def encode_text(text: str, encoding: str) -> bytes:
    """Inverse of :func:`decode_text` for the recorded encoding (lone surrogates round-trip)."""
    if encoding in ("utf-8", "utf-8-sig"):
        return text.encode(encoding, errors="surrogateescape")
    if encoding == "utf-16-le":
        return codecs.BOM_UTF16_LE + text.encode(encoding)
    if encoding == "utf-16-be":
        return codecs.BOM_UTF16_BE + text.encode(encoding)
    return text.encode(encoding)
