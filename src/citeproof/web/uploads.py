"""Files uploaded through the web pages: loose input files and zipped LaTeX projects.

:func:`collect_uploads` turns the uploaded files of one form into a batch of
``(relative path, bytes)`` pairs for :meth:`LocalProjectService.store_uploads
<citeproof.pipeline.service_impl.LocalProjectService.store_uploads>`, which checks every
path again and writes the files into the project.

A ``.zip`` archive is read in memory and never extracted to disk by this module, so a member
called ``../../etc/passwd`` cannot escape the project folder; such an archive is refused
outright, as are absolute paths, drive letters, symbolic links and encrypted members. Only
bibliography and manuscript files are taken from an archive (``.aux .bbl .bcf .bib .pdf
.tex``); everything else (figures, class files, build output, notes saved as ``.txt``) is
listed as skipped. A reference list (``.txt``, ``.docx``, ``.odt``) is taken only as a file
uploaded on its own, never from an archive. The
number of members, the size of each file and the total size are bounded *while* reading,
so a member that claims to be small but inflates to gigabytes is stopped at the limit.
When every file of an archive lies in one top folder (``paper/main.tex``), that folder is
dropped from the stored paths.
"""

from __future__ import annotations

import io
import posixpath
import re
import stat
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Final

from citeproof.errors import LEGACY_DOCUMENT_HINT, InputError, UnsupportedFormatError

__all__ = [
    "ARCHIVE_SUFFIX",
    "INPUT_SUFFIXES",
    "REFLIST_SUFFIXES",
    "UploadBatch",
    "UploadLimits",
    "collect_uploads",
    "project_name_for",
    "read_archive",
]

#: Suffixes of the files a check reads.
INPUT_SUFFIXES: Final[tuple[str, ...]] = (".aux", ".bbl", ".bcf", ".bib", ".pdf", ".tex")
#: Reference lists: accepted as files uploaded on their own, never from an archive.
REFLIST_SUFFIXES: Final[tuple[str, ...]] = (".txt", ".docx", ".odt")
#: Suffix of a zipped LaTeX project.
ARCHIVE_SUFFIX: Final = ".zip"
_MIB: Final = 1024 * 1024
_SAFE_NAME: Final = re.compile(r"[^A-Za-z0-9._-]+")
_DRIVE: Final = re.compile(r"^[A-Za-z]:")


@dataclass(frozen=True)
class UploadLimits:
    """Bounds of one upload (after archives are expanded)."""

    #: Input files accepted from one form.
    max_files: int = 200
    #: Members an archive may list (files and folders, accepted or not).
    max_members: int = 5000
    #: Size of one text input (.bib, .tex, .bbl, .aux, .bcf) and of one PDF.
    max_text_bytes: int = 32 * _MIB
    max_pdf_bytes: int = 256 * _MIB
    #: Size of everything taken from the upload together.
    max_total_bytes: int = 512 * _MIB
    #: Largest ratio of a member's size to its compressed size (a "zip bomb" passes it); a
    #: member that expands to at most :attr:`ratio_floor_bytes` is never refused for it.
    max_ratio: int = 200
    ratio_floor_bytes: int = 1 * _MIB

    def file_limit(self, name: str) -> int:
        return self.max_pdf_bytes if name.lower().endswith(".pdf") else self.max_text_bytes


@dataclass(frozen=True)
class UploadBatch:
    """The input files of one upload and the archive members that were left out."""

    files: tuple[tuple[str, bytes], ...]
    skipped: tuple[str, ...] = field(default=())
    archives: tuple[str, ...] = field(default=())

    @property
    def total_bytes(self) -> int:
        return sum(len(data) for _, data in self.files)


def _suffix(name: str) -> str:
    base = name.rsplit("/", 1)[-1]
    return "." + base.rsplit(".", 1)[-1].lower() if "." in base else ""


def _base_name(filename: str) -> str:
    """The last path segment of a browser-supplied file name."""
    return filename.replace("\\", "/").rsplit("/", 1)[-1].strip()


def _member_path(name: str) -> str | None:
    """The checked relative path of an archive member; ``None`` for folders.

    Raises :class:`InputError` for absolute paths, drive letters and ``..`` segments (an
    archive built to write outside its folder is refused as a whole).
    """
    text = name.replace("\\", "/")
    if text.endswith("/"):
        return None
    if text.startswith("/") or _DRIVE.match(text):
        raise InputError(f"the archive member {name!r} has an absolute path; the archive is refused")
    parts = [p for p in text.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise InputError(f"the archive member {name!r} points outside the archive; the archive is refused")
    if not parts:
        return None
    return "/".join(parts)


def _hidden(path: str) -> bool:
    return any(part.startswith(".") or part == "__MACOSX" for part in path.split("/"))


def read_archive(data: bytes, name: str, limits: UploadLimits, budget: int) -> UploadBatch:
    """The input files of a zipped LaTeX project (see the module docstring).

    ``budget`` is the number of bytes still allowed for the whole upload.
    """
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError, ValueError):
        raise InputError(f"{name} is not a readable .zip archive") from None
    files: list[tuple[str, bytes]] = []
    skipped: list[str] = []
    with archive:
        infos = archive.infolist()
        if len(infos) > limits.max_members:
            raise InputError(
                f"{name} lists {len(infos)} entries; at most {limits.max_members} are accepted. "
                "Zip only the folder of the paper."
            )
        for info in infos:
            path = _member_path(info.filename)
            if path is None:
                continue
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode):
                skipped.append(path)
                continue
            if _hidden(path) or _suffix(path) not in INPUT_SUFFIXES:
                skipped.append(path)
                continue
            if info.flag_bits & 0x1:
                raise InputError(f"{name}: {path} is encrypted; upload an archive without a password")
            limit = min(limits.file_limit(path), budget)
            if info.file_size > limit:
                raise InputError(_too_large(f"{name}: {path}", limits, path, budget))
            # stopped while reading: a member that expands far beyond its compressed size
            ratio_cap = max(info.compress_size * limits.max_ratio, limits.ratio_floor_bytes)
            cap = min(limit, ratio_cap)
            try:
                with archive.open(info) as fh:
                    content = fh.read(cap + 1)
            except (zipfile.BadZipFile, OSError, ValueError, EOFError, NotImplementedError):
                raise InputError(f"{name}: {path} cannot be read from the archive") from None
            if len(content) > cap and cap == ratio_cap and ratio_cap < limit:
                raise InputError(
                    f"{name}: {path} expands to more than {limits.max_ratio} times its compressed size; "
                    "the archive is refused",
                    hint="Zip the paper's folder again with an ordinary zip tool.",
                )
            if len(content) > limit:
                raise InputError(_too_large(f"{name}: {path}", limits, path, budget))
            budget -= len(content)
            files.append((path, content))
            if len(files) > limits.max_files:
                raise InputError(f"{name} holds more than {limits.max_files} input files")
    if not files:
        raise InputError(
            f"{name} contains no .bib, .tex, .bbl, .aux, .bcf or .pdf file",
            hint="Zip the folder that holds the paper's .tex and .bib files.",
        )
    tops = {p.split("/", 1)[0] for p, _ in files}
    if len(tops) == 1 and all("/" in p for p, _ in files):
        top = next(iter(tops))
        files = [(p[len(top) + 1 :], d) for p, d in files]
        skipped = [s[len(top) + 1 :] if s.startswith(top + "/") else s for s in skipped]
    return UploadBatch(tuple(sorted(files)), tuple(sorted(skipped)), (name,))


def _too_large(what: str, limits: UploadLimits, name: str, budget: int) -> str:
    file_limit = limits.file_limit(name)
    if budget < file_limit:
        return f"{what}: the upload is larger than the limit of {_mib(limits.max_total_bytes)} for one check"
    return f"{what} is larger than the limit of {_mib(file_limit)} for this kind of file"


def _mib(n: int) -> str:
    return f"{n / _MIB:.0f} MiB" if n >= _MIB else f"{n} bytes"


def collect_uploads(uploads: Sequence[tuple[str, bytes]], limits: UploadLimits | None = None) -> UploadBatch:
    """The input files of one form's uploads: loose files keep their file name, archives are
    expanded (:func:`read_archive`) next to them. Raises :class:`InputError` when nothing
    usable was uploaded, a file is not a supported input, or a limit is passed."""
    lim = limits if limits is not None else UploadLimits()
    files: list[tuple[str, bytes]] = []
    skipped: list[str] = []
    archives: list[str] = []
    budget = lim.max_total_bytes
    for filename, data in uploads:
        name = _base_name(filename)
        if not name and not data:
            continue  # an empty file field
        suffix = _suffix(name)
        if suffix == ARCHIVE_SUFFIX:
            batch = read_archive(data, name, lim, budget)
            files.extend(batch.files)
            skipped.extend(batch.skipped)
            archives.append(name)
        elif suffix in INPUT_SUFFIXES or suffix in REFLIST_SUFFIXES:
            if len(data) > min(lim.file_limit(name), budget):
                raise InputError(_too_large(name, lim, name, budget))
            files.append((name, data))
        elif suffix in (".bst", ".csl"):
            raise UnsupportedFormatError(
                f"{name} is a citation style, not an input: choose the style in the check options"
            )
        elif suffix in (".doc", ".rtf", ".pages"):
            raise UnsupportedFormatError(f"{name}: {suffix} files cannot be read", hint=LEGACY_DOCUMENT_HINT)
        else:
            raise UnsupportedFormatError(
                f"{name or 'a file'} is not a supported input: upload .bib, .tex, .bbl, .aux or .pdf "
                "files, a reference list (.txt, .docx, .odt), or the LaTeX project as a .zip archive"
            )
        budget = lim.max_total_bytes - sum(len(d) for _, d in files)
        if len(files) > lim.max_files:
            raise InputError(f"the upload holds more than {lim.max_files} input files")
    if not files:
        raise InputError(
            "no files were uploaded: choose or drop a .bib, .tex, .bbl, .aux, .pdf, .txt, .docx or .zip file"
        )
    seen: dict[str, str] = {}
    for path, _ in files:
        folded = path.casefold()
        if folded in seen:
            raise InputError(f"the upload contains {path} twice")
        seen[folded] = path
    return UploadBatch(tuple(sorted(files)), tuple(sorted(set(skipped))), tuple(archives))


def project_name_for(batch: UploadBatch) -> str:
    """A readable project name for an upload: the archive's name, else the first ``.tex``
    file's, else the first file's (letters, digits, ``.``, ``_`` and ``-`` only)."""
    if batch.archives:
        stem = batch.archives[0]
    else:
        names = [p for p, _ in batch.files]
        tex = [p for p in names if p.lower().endswith(".tex")]
        stem = posixpath.basename((tex or names or ["check"])[0])
    stem = stem.rsplit(".", 1)[0] if "." in stem else stem
    clean = _SAFE_NAME.sub("-", stem).strip("._-")[:60].strip("._-")
    return clean or "check"
