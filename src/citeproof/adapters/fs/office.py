"""Open a Word (``.docx``) or OpenDocument (``.odt``) file in memory and return its XML parts.

Only named members are read: ``word/document.xml`` (and ``word/numbering.xml`` when present,
for automatic list numbers) for ``.docx``, ``content.xml`` for ``.odt``. Nothing is extracted
to disk. The container is refused, with a message that says what to do instead, when:

* it is not a readable zip file, or the text part is missing;
* its end-of-central-directory record, read before the container is opened, announces more
  than :attr:`OfficeLimits.max_members` members or a central directory larger than
  :attr:`OfficeLimits.max_directory_bytes` (a directory of thousands of entries is never
  parsed), or it is a Zip64 container (a document is never that large);
* it lists more than :attr:`OfficeLimits.max_members` members, a member name is absolute or
  leads outside the container (``..``), or a member name appears twice;
* a part to be read is encrypted (a password-protected document: the zip encryption flag, or
  for ``.odt`` an ``encryption-data`` entry in ``META-INF/manifest.xml``);
* a part to be read is larger than :attr:`OfficeLimits.max_part_bytes` once decompressed
  (:attr:`OfficeLimits.max_numbering_bytes` for the numbering definitions), or
  it decompresses more than :attr:`OfficeLimits.max_ratio` times its stored size (a zip
  bomb). The limits are enforced while reading, not only from the declared sizes.

The XML itself is read by :func:`citeproof.formats.reflist.docx.office_text`.
"""

from __future__ import annotations

import io
import struct
import zipfile
from dataclasses import dataclass
from typing import Final, Literal

from citeproof.errors import InputError

__all__ = [
    "DEFAULT_OFFICE_LIMITS",
    "OfficeLimits",
    "OfficeParts",
    "OfficeReadError",
    "read_office_part",
    "read_office_parts",
]

_MIB: Final = 1024 * 1024
_PARTS: Final = {"docx": "word/document.xml", "odt": "content.xml"}
_NUMBERING: Final = {"docx": "word/numbering.xml"}
_MANIFEST: Final = "META-INF/manifest.xml"
_HINT: Final = "Save the document again as .docx, or paste the reference list as text."


@dataclass(frozen=True, slots=True)
class OfficeLimits:
    max_members: int = 2000
    max_part_bytes: int = 32 * _MIB
    max_ratio: int = 200
    max_numbering_bytes: int = 4 * _MIB
    max_directory_bytes: int = 1 * _MIB


DEFAULT_OFFICE_LIMITS: Final = OfficeLimits()


@dataclass(frozen=True, slots=True)
class OfficeParts:
    """The XML parts read from a document: the text part and, for ``.docx``, the numbering
    definitions (``None`` when the document has none)."""

    main: bytes
    numbering: bytes | None = None


class OfficeReadError(InputError):
    """The document is refused; ``reason`` says why in plain words (without the file name)."""

    def __init__(self, name: str, reason: str) -> None:
        super().__init__(f"{name}: {reason}", hint=_HINT)
        self.reason = reason


def _refuse(name: str, reason: str) -> OfficeReadError:
    return OfficeReadError(name, reason)


def _unsafe_name(name: str) -> bool:
    text = name.replace("\\", "/")
    if text.startswith("/") or (len(text) > 1 and text[1] == ":"):
        return True
    return any(part == ".." for part in text.split("/"))


_EOCD: Final = b"PK\x05\x06"
_EOCD_SIZE: Final = 22
_ZIP64_LOCATOR: Final = b"PK\x06\x07"


def _check_directory(data: bytes, name: str, kind: str, limits: OfficeLimits) -> None:
    """Refuse a container whose central directory is too large before it is parsed."""
    tail_start = max(0, len(data) - (_EOCD_SIZE + 0xFFFF))
    at = data.rfind(_EOCD, tail_start)
    if at < 0 or len(data) - at < _EOCD_SIZE:
        raise _refuse(name, f"it is not a readable .{kind} document")
    entries, directory_size = struct.unpack_from("<HI", data, at + 10)
    zip64 = at >= 20 and data[at - 20 : at - 16] == _ZIP64_LOCATOR
    if zip64 or entries == 0xFFFF or directory_size == 0xFFFFFFFF:
        raise _refuse(name, f"it is not a readable .{kind} document")
    if entries > limits.max_members:
        raise _refuse(name, f"it holds {entries} parts; at most {limits.max_members} are read")
    if directory_size > limits.max_directory_bytes:
        raise _refuse(name, f"its list of parts is larger than {limits.max_directory_bytes // _MIB} MiB")


def _read_member(
    archive: zipfile.ZipFile, info: zipfile.ZipInfo, name: str, limits: OfficeLimits, max_bytes: int
) -> bytes:
    if info.flag_bits & 0x1:
        raise _refuse(name, "it is protected by a password; save it without one")
    if info.file_size > max_bytes:
        raise _refuse(name, f"its text is larger than {max(max_bytes // _MIB, 1)} MiB")
    cap = min(max_bytes, max(info.compress_size, 1) * limits.max_ratio)
    try:
        with archive.open(info) as fh:
            content = fh.read(cap + 1)
    except (zipfile.BadZipFile, OSError, ValueError, EOFError, NotImplementedError, RuntimeError):
        raise _refuse(name, "its text cannot be read") from None
    if len(content) > cap:
        raise _refuse(name, "its text expands too much to be read safely")
    return content


def read_office_parts(
    data: bytes, kind: Literal["docx", "odt"], name: str, limits: OfficeLimits = DEFAULT_OFFICE_LIMITS
) -> OfficeParts:
    """The XML parts of a ``.docx`` / ``.odt`` file (module docstring); ``name`` is used in
    messages. Raises :class:`OfficeReadError`."""
    part = _PARTS[kind]
    _check_directory(data, name, kind, limits)
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError, ValueError):
        raise _refuse(name, f"it is not a readable .{kind} document") from None
    with archive:
        infos = archive.infolist()
        if len(infos) > limits.max_members:
            raise _refuse(name, f"it holds {len(infos)} parts; at most {limits.max_members} are read")
        if any(_unsafe_name(i.filename) for i in infos):
            raise _refuse(name, "it has a part whose name points outside the document")
        names = [i.filename for i in infos]
        if len(set(names)) != len(names):
            raise _refuse(name, "it lists a part twice, so it cannot be read reliably")
        by_name = {i.filename: i for i in infos}
        info = by_name.get(part)
        if info is None:
            raise _refuse(name, f"it has no text part ({part}); it is not a .{kind} document")
        manifest = by_name.get(_MANIFEST) if kind == "odt" else None
        if manifest is not None:
            listing = _read_member(archive, manifest, name, limits, limits.max_directory_bytes)
            if b"encryption-data" in listing:
                raise _refuse(name, "it is protected by a password; save it without one")
        main = _read_member(archive, info, name, limits, limits.max_part_bytes)
        numbering: bytes | None = None
        extra = by_name.get(_NUMBERING.get(kind, ""))
        if extra is not None:
            numbering = _read_member(archive, extra, name, limits, limits.max_numbering_bytes)
    return OfficeParts(main, numbering)


def read_office_part(
    data: bytes, kind: Literal["docx", "odt"], name: str, limits: OfficeLimits = DEFAULT_OFFICE_LIMITS
) -> bytes:
    """The XML text part of a ``.docx`` / ``.odt`` file (module docstring); ``name`` is used in
    messages. Raises :class:`OfficeReadError`."""
    return read_office_parts(data, kind, name, limits).main
