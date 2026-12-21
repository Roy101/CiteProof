"""Stage 'ingest': Load input paths through adapters.fs (size limits, no symlink escape), detect
formats by content, assign roles, sort by artifact_id.

The paths are resolved against ``IngestIn.root`` (the project root); a path outside it, a
symlink escape, a non-regular file or an oversized file is an
:class:`~citeproof.errors.InputError` (exit 3). The same bytes given under two names are one
artifact (the first name in ``(artifact_id, path)`` order is kept), because ``artifact_id`` is
the SHA-256 of the content and the document requires unique ids.

**LaTeX include graph.** Every ``.tex`` input is scanned for ``\\input``, ``\\include``,
``\\subfile``, ``\\import`` and their variants, and the files they name are read like inputs
(same root, limits and symlink checks) and added as manuscript artifacts, transitively. So a
chapter reached only through ``\\input{chap}`` contributes its citations, is counted for
canonical selection and coverage, and is rewritten by key migration. A target is tried as
LaTeX resolves it (``x.tex`` then ``x``; ``\\include`` reads ``x.tex``) relative to the main
file's directory and to the including file's directory; a target that is missing, outside the
project root, unreadable or not LaTeX is skipped (the scanner of the including file reports
nothing more about it). At most :data:`MAX_INCLUDED_FILES` files are added.
"""

from __future__ import annotations

import posixpath
from dataclasses import dataclass, field
from typing import Final

from citeproof.adapters.fs.inputs import (
    DEFAULT_LIMITS,
    InputLimits,
    RawInput,
    decode_text,
    read_input,
    read_inputs,
)
from citeproof.errors import InputError
from citeproof.formats.detect import Detection, detect_format
from citeproof.formats.latex.scanner import IncludeRef, scan_tex
from citeproof.model.document import InputArtifact
from citeproof.model.enums import InputFormat
from citeproof.pipeline.context import RunContext

__all__ = [
    "MAX_INCLUDED_FILES",
    "IngestIn",
    "IngestOut",
    "artifact_encoding",
    "artifact_text",
    "include_candidates",
    "run",
]

#: Upper bound on the files added by following LaTeX includes.
MAX_INCLUDED_FILES: Final = 1000
_INCLUDE_ONLY_TEX: Final = frozenset({"include", "includefrom", "subincludefrom"})
_FROM_MAIN: Final = frozenset({"import", "inputfrom", "includefrom"})
_FROM_INCLUDER: Final = frozenset({"subimport", "subinputfrom", "subincludefrom"})
_BINARY_VARIANTS: Final = frozenset({"docx", "odt"})
_UTF16_VARIANTS: Final = frozenset({"utf-16-le", "utf-16-be"})


@dataclass(frozen=True, slots=True)
class IngestIn:
    paths: tuple[str, ...]
    root: str = "."
    limits: InputLimits = field(default=DEFAULT_LIMITS)


@dataclass(frozen=True, slots=True)
class IngestOut:
    artifacts: tuple[InputArtifact, ...]
    contents: dict[str, bytes]  # artifact_id -> bytes


def _relative(path: str) -> str | None:
    """A normalized relative POSIX path, or ``None`` when it is absolute or leaves its base."""
    if not path or path.startswith("/") or (len(path) > 1 and path[1] == ":"):
        return None
    norm = posixpath.normpath(path.replace("\\", "/"))
    if norm in (".", "..") or norm.startswith("../"):
        return None
    return norm


def artifact_encoding(data: bytes, detection: Detection) -> str | None:
    """The text encoding recorded for an input: None for binary inputs (PDF, Word and
    OpenDocument documents), the UTF-16 variant for UTF-16 text named ``.txt`` (also without
    a byte-order mark), else the encoding :func:`decode_text` finds."""
    if detection.format is InputFormat.PDF:
        return None
    if detection.format is InputFormat.REFLIST:
        if detection.variant in _BINARY_VARIANTS:
            return None
        if detection.variant in _UTF16_VARIANTS:
            return detection.variant
    return decode_text(data).encoding


def artifact_text(data: bytes, encoding: str | None) -> str:
    """The text of a text input recorded with ``encoding`` (byte-order mark removed; never
    raises: undecodable UTF-16 code units become U+FFFD)."""
    if encoding in _UTF16_VARIANTS:
        assert encoding is not None
        body = data[2:] if data[:2] in (b"\xff\xfe", b"\xfe\xff") else data
        return body.decode(encoding, errors="replace")
    return decode_text(data).text


def include_candidates(including: str, main_dir: str, inc: IncludeRef) -> tuple[str, ...]:
    """Project-relative paths LaTeX may read for ``inc`` found in the file ``including`` of the
    document whose main file lies in ``main_dir``, in the order they are tried."""
    here = posixpath.dirname(including)
    sub = inc.directory or ""
    if inc.kind in _FROM_MAIN:
        bases = [posixpath.join(main_dir, sub)]
    elif inc.kind in _FROM_INCLUDER:
        bases = [posixpath.join(here, sub)]
    elif inc.kind == "subfile":
        bases = [here, main_dir]
    else:
        bases = [main_dir, here]
    out: list[str] = []
    for base in bases:
        joined = posixpath.join(base, inc.target) if base else inc.target
        if inc.kind in _INCLUDE_ONLY_TEX:
            names = [joined + ".tex"]
        elif joined.endswith(".tex"):
            names = [joined]
        else:
            names = [joined + ".tex", joined]
        for name in names:
            rel = _relative(name)
            if rel is not None and rel not in out:
                out.append(rel)
    return tuple(out)


def _included(root: str, raws: tuple[RawInput, ...], limits: InputLimits) -> list[RawInput]:
    """The LaTeX files reached through the include commands of the ``.tex`` inputs."""
    known = {r.rel_path for r in raws}
    queue: list[tuple[RawInput, str]] = []
    for raw in sorted(raws, key=lambda r: r.rel_path):
        if detect_format(raw.data, raw.rel_path).format is InputFormat.LATEX:
            queue.append((raw, posixpath.dirname(raw.rel_path)))
    added: list[RawInput] = []
    tried: set[str] = set()
    while queue and len(added) < MAX_INCLUDED_FILES:
        raw, main_dir = queue.pop(0)
        scan = scan_tex(raw.data, artifact_id=raw.artifact_id, path=raw.rel_path)
        for inc in sorted(scan.includes, key=lambda i: i.start):
            for cand in include_candidates(raw.rel_path, main_dir, inc):
                if cand in known:
                    break
                if cand in tried:
                    continue
                tried.add(cand)
                try:
                    found = read_input(root, cand, limits)
                except InputError:
                    continue
                if detect_format(found.data, found.rel_path).format is not InputFormat.LATEX:
                    continue
                known.add(found.rel_path)
                added.append(found)
                queue.append((found, main_dir))
                break
            if len(added) >= MAX_INCLUDED_FILES:
                break
    return added


def run(ctx: RunContext, inp: IngestIn) -> IngestOut:
    """Contract: pure given ``ctx`` (I/O objects are passed in by the orchestrator)."""
    explicit = read_inputs(inp.root, inp.paths, inp.limits)
    raws = tuple(
        sorted(
            (*explicit, *_included(inp.root, explicit, inp.limits)), key=lambda r: (r.artifact_id, r.rel_path)
        )
    )
    artifacts: list[InputArtifact] = []
    contents: dict[str, bytes] = {}
    for raw in raws:  # sorted by (artifact_id, rel_path)
        if raw.artifact_id in contents:
            continue
        detection = detect_format(raw.data, raw.rel_path)
        encoding = artifact_encoding(raw.data, detection)
        artifacts.append(
            InputArtifact(
                artifact_id=raw.artifact_id,
                path=raw.rel_path,
                format=detection.format,
                role=detection.role,
                size=raw.size,
                encoding=encoding,
            )
        )
        contents[raw.artifact_id] = raw.data
    return IngestOut(artifacts=tuple(artifacts), contents=contents)
