r"""LaTeX ``.aux`` files: read ``\citation``, ``\bibcite``, ``\bibstyle``, ``\bibdata`` and the
biblatex ``\abx@aux@cite`` records, and write the ``job.aux`` that CiteProof hands to bibtex.

Reading (:func:`read_aux`, :func:`read_aux_tree`):

* Only commands at brace depth 0 count, so a ``\cite`` copied into ``\@writefile{lof}{...}``
  is not a citation.
* ``\citation{a,b}`` (LaTeX kernel, natbib; one line per citing command) gives the keys
  in written order; ``\citation{*}`` is ``\nocite{*}``.
* biblatex writes ``\abx@aux@cite{<refsection>}{key}`` (biblatex >= 3.14; older versions
  ``\abx@aux@cite{key}``) once per key and ``\abx@aux@nociteall`` for ``\nocite{*}``. With
  ``backend=bibtex`` it also writes ``\citation`` lines (plus the internal
  ``biblatex-control`` key); the ``\abx@aux@cite`` records are then authoritative.
* ``\@input{chapter.aux}`` (written by ``\include``) is followed in place by
  :func:`read_aux_tree`, so the key sequence matches the document order.

Writing (:func:`build_job_aux`): CiteProof never passes user paths to bibtex. The aux names
the fixed files ``style`` and ``refs`` (ARCHITECTURE.md section 12) and every key is
validated against ``[^{}\\,%\s#~]+``.

Pure: text in, values out. Malformed commands become ``aux.*`` diagnostics.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Final, Literal

from citeproof.core.diagnostics import diagnostic
from citeproof.formats.latex.bcf import BcfFile
from citeproof.formats.latex.scanner import TexScan, TextIndex, decode_source, safe_arg
from citeproof.model.base import sha256_hex
from citeproof.model.citation import CitationOccurrence
from citeproof.model.enums import CitationVia
from citeproof.model.fields import Diagnostic
from citeproof.model.location import SourceLocation

__all__ = [
    "BIBLATEX_CONTROL_KEY",
    "JOB_AUX_KEY_RE",
    "NOCITE_ALL",
    "AuxBibcite",
    "AuxCitation",
    "AuxFile",
    "AuxTree",
    "Backend",
    "BackendDetection",
    "build_job_aux",
    "detect_backend",
    "read_aux",
    "read_aux_tree",
]

#: The wildcard key of ``\nocite{*}``.
NOCITE_ALL: Final = "*"
#: biblatex's internal entry in ``<job>-blx.bib`` (``backend=bibtex`` only).
BIBLATEX_CONTROL_KEY: Final = "biblatex-control"
#: Keys CiteProof is willing to write into a ``job.aux``.
JOB_AUX_KEY_RE: Final = re.compile(r"[^{}\\,%\s#~]+")
_NAME_RE: Final = re.compile(r"[A-Za-z][A-Za-z0-9._-]*")
_CONTROL: Final = re.compile(r"\\([A-Za-z@]+)")

AuxCommand = Literal["citation", "abx@aux@cite", "abx@aux@nociteall"]
Backend = Literal["bibtex", "biber", "unknown"]
#: biblatex ``backend=`` values that run a bibtex binary.
_BIBTEX_BACKENDS: Final = frozenset({"bibtex", "bibtex8", "bibtexu"})


@dataclass(frozen=True, slots=True)
class AuxCitation:
    """One citation record: its command, keys in written order and code-point span."""

    command: AuxCommand
    keys: tuple[str, ...]
    refsection: int | None
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class AuxBibcite:
    """``\\bibcite{key}{label}``; ``fields`` are the brace groups of natbib's
    ``{{num}{year}{{short}}{{long}}}`` form (one item for plain styles)."""

    key: str
    label: str
    fields: tuple[str, ...]
    start: int


@dataclass(frozen=True, slots=True)
class AuxFile:
    """Everything read from one ``.aux`` file."""

    artifact_id: str
    path: str | None
    citations: tuple[AuxCitation, ...]
    bibcites: tuple[AuxBibcite, ...]
    bibstyles: tuple[str, ...]
    bibdata: tuple[str, ...]
    inputs: tuple[tuple[str, int], ...]
    biblatex: bool
    diagnostics: tuple[Diagnostic, ...]
    index: TextIndex = field(repr=False, compare=False)

    @property
    def bibstyle(self) -> str | None:
        """The style bibtex uses: the first ``\\bibstyle`` (bibtex rejects the others)."""
        return self.bibstyles[0] if self.bibstyles else None

    def citing_records(self) -> tuple[AuxCitation, ...]:
        """The records that define the citation order (see the module docstring)."""
        if self.biblatex:
            return tuple(c for c in self.citations if c.command != "citation")
        return self.citations

    def cited_keys(self) -> tuple[str, ...]:
        """Cited keys in order, repeats included; ``*`` for ``\\nocite{*}``."""
        return tuple(k for c in self.citing_records() for k in c.keys)

    def labels(self) -> dict[str, str]:
        """``key -> printed label`` from ``\\bibcite`` (last one wins, as in LaTeX)."""
        return {b.key: b.label for b in self.bibcites}

    def location(self, start: int, end: int) -> SourceLocation:
        return self.index.location(start, end, artifact_id=self.artifact_id, path=self.path)

    def occurrences(self, first_ordinal: int = 0) -> tuple[CitationOccurrence, ...]:
        """One :class:`CitationOccurrence` per citing record (``via = aux``)."""
        prefix = self.artifact_id[:16]
        return tuple(
            CitationOccurrence(
                occurrence_id=f"{prefix}:c{first_ordinal + n}",
                via=CitationVia.AUX,
                command=c.command,
                keys=c.keys,
                location=self.location(c.start, c.end),
            )
            for n, c in enumerate(self.citing_records())
        )


def _groups(s: str, i: int, count: int) -> tuple[list[tuple[int, int]], int] | None:
    """``count`` brace groups starting at ``i`` (blanks allowed in between): inner spans."""
    spans: list[tuple[int, int]] = []
    n = len(s)
    for _ in range(count):
        while i < n and s[i] in " \t":
            i += 1
        if i >= n or s[i] != "{":
            return None
        end = _close(s, i)
        if end is None:
            return None
        spans.append((i + 1, end - 1))
        i = end
    return spans, i


def _close(s: str, i: int) -> int | None:
    """``s[i] == '{'``: the offset after its matching ``}``, or None."""
    depth = 0
    j, n = i, len(s)
    while j < n:
        c = s[j]
        if c == "\\":
            j += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return j + 1
        j += 1
    return None


def _top_groups(text: str) -> list[str]:
    """The top-level brace groups of ``text`` (contents), or ``[text]`` if it has none."""
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        if text[i] == "{":
            end = _close(text, i)
            if end is None:
                return [text]
            out.append(text[i + 1 : end - 1])
            i = end
        elif text[i] in " \t\r\n":
            i += 1
        else:
            return [text]
    return out or [text]


def _strip_braces(text: str) -> str:
    t = text.strip()
    while len(t) >= 2 and t[0] == "{" and _close(t, 0) == len(t):
        t = t[1:-1].strip()
    return t


def _split(text: str) -> tuple[str, ...]:
    return tuple(k.strip() for k in text.split(",") if k.strip())


class _AuxReader:
    def __init__(self, data: bytes | str, artifact_id: str | None, path: str | None) -> None:
        self.text, self.encoding, _ = decode_source(data)
        raw = data if isinstance(data, bytes) else data.encode("utf-8", errors="surrogateescape")
        self.artifact_id = artifact_id or sha256_hex(raw)
        self.path = path
        self.index = TextIndex(self.text, self.encoding)
        self.diagnostics: list[Diagnostic] = []

    def diag(self, code: str, args: Mapping[str, str], start: int, end: int) -> None:
        loc = self.index.location(start, end, artifact_id=self.artifact_id, path=self.path)
        self.diagnostics.append(diagnostic(code, args, loc))

    def malformed(self, name: str, pos: int) -> None:
        self.diag(
            "aux.malformed_command",
            {"command": "\\" + name, "line": str(self.index.line(pos))},
            pos,
            pos + 1 + len(name),
        )

    def run(self) -> AuxFile:
        s = self.text
        citations: list[AuxCitation] = []
        bibcites: list[AuxBibcite] = []
        bibstyles: list[tuple[str, int]] = []
        bibdata: list[str] = []
        inputs: list[tuple[str, int]] = []
        biblatex = False
        depth = 0
        i, n = 0, len(s)
        while i < n:
            c = s[i]
            if c == "{":
                depth += 1
                i += 1
                continue
            if c == "}":
                depth = max(0, depth - 1)
                i += 1
                continue
            if c == "%" and depth == 0:
                k = s.find("\n", i)
                i = n if k < 0 else k
                continue
            if c != "\\":
                i += 1
                continue
            m = _CONTROL.match(s, i)
            if m is None:
                i += 2
                continue
            name = m.group(1)
            if depth > 0:
                i = m.end()
                continue
            pos, after = i, m.end()
            i = after
            if name.startswith("abx@aux@"):
                biblatex = True
            if name == "citation":
                got = _groups(s, after, 1)
                if got is None:
                    self.malformed(name, pos)
                    continue
                [(a, b)], i = got
                citations.append(AuxCitation("citation", _split(s[a:b]), None, pos, i))
            elif name == "abx@aux@cite":
                got = _groups(s, after, 1)
                if got is None:
                    self.malformed(name, pos)
                    continue
                [(a, b)], i = got
                second = _groups(s, i, 1)
                refsection: int | None = None
                key = s[a:b].strip()
                if second is not None:  # biblatex >= 3.14: {refsection}{key}
                    [(c2, d2)], i = second
                    section = s[a:b].strip()
                    refsection = int(section) if section.isdigit() else None
                    key = s[c2:d2].strip()
                if not key:
                    self.malformed(name, pos)
                    continue
                citations.append(AuxCitation("abx@aux@cite", (key,), refsection, pos, i))
            elif name == "abx@aux@nociteall":
                citations.append(AuxCitation("abx@aux@nociteall", (NOCITE_ALL,), None, pos, after))
            elif name == "bibcite":
                got = _groups(s, after, 2)
                if got is None:
                    self.malformed(name, pos)
                    continue
                [(a, b), (c2, d2)], i = got
                parts = tuple(_strip_braces(g) for g in _top_groups(s[c2:d2]))
                bibcites.append(AuxBibcite(s[a:b].strip(), parts[0] if parts else "", parts, pos))
            elif name == "bibstyle":
                got = _groups(s, after, 1)
                if got is None:
                    self.malformed(name, pos)
                    continue
                [(a, b)], i = got
                bibstyles.append((s[a:b].strip(), pos))
            elif name == "bibdata":
                got = _groups(s, after, 1)
                if got is None:
                    self.malformed(name, pos)
                    continue
                [(a, b)], i = got
                bibdata.extend(_split(s[a:b]))
            elif name == "@input":
                got = _groups(s, after, 1)
                if got is None:
                    self.malformed(name, pos)
                    continue
                [(a, b)], i = got
                target = s[a:b].strip()
                if target:
                    inputs.append((target, pos))
        if len(bibstyles) > 1:
            pos = bibstyles[1][1]
            self.diag(
                "aux.multiple_bibstyle", {"style": safe_arg(bibstyles[0][0])}, pos, pos + len("\\bibstyle")
            )
        plain_citations = any(c.command == "citation" for c in citations)
        # A document with a hand-written thebibliography has \bibcite but no \bibstyle and
        # needs no database; anything else citing without \bibdata cannot run bibtex.
        manual = bool(bibcites) and not bibstyles
        if plain_citations and not bibdata and not biblatex and not manual:
            self.diag("aux.no_bibdata", {}, 0, 0)
        return AuxFile(
            artifact_id=self.artifact_id,
            path=self.path,
            citations=tuple(citations),
            bibcites=tuple(bibcites),
            bibstyles=tuple(st for st, _ in bibstyles),
            bibdata=tuple(bibdata),
            inputs=tuple(inputs),
            biblatex=biblatex,
            diagnostics=tuple(self.diagnostics),
            index=self.index,
        )


def read_aux(data: bytes | str, *, artifact_id: str | None = None, path: str | None = None) -> AuxFile:
    """Read one ``.aux`` file. Never raises on malformed content."""
    return _AuxReader(data, artifact_id, path).run()


@dataclass(frozen=True, slots=True)
class AuxTree:
    """A main ``.aux`` and the files it includes via ``\\@input``, in reading order."""

    main: str
    files: tuple[AuxFile, ...]
    order: tuple[tuple[str, int], ...]
    diagnostics: tuple[Diagnostic, ...]

    def file(self, path: str) -> AuxFile | None:
        for f in self.files:
            if f.path == path:
                return f
        return None

    @property
    def biblatex(self) -> bool:
        return any(f.biblatex for f in self.files)

    def cited_keys(self) -> tuple[str, ...]:
        """Cited keys in document order across all files (``*`` for ``\\nocite{*}``)."""
        by_path = {f.path: f for f in self.files}
        biblatex = self.biblatex
        out: list[str] = []
        for path, idx in self.order:
            rec = by_path[path].citations[idx]
            if biblatex and rec.command == "citation":
                continue
            out.extend(rec.keys)
        return tuple(out)

    @property
    def bibstyle(self) -> str | None:
        for f in self.files:
            if f.path == self.main:
                return f.bibstyle
        return None

    @property
    def bibdata(self) -> tuple[str, ...]:
        main = self.file(self.main)
        return main.bibdata if main is not None else ()


def read_aux_tree(
    main: str,
    files: Mapping[str, bytes | str],
    *,
    artifact_ids: Mapping[str, str] | None = None,
    max_depth: int = 32,
) -> AuxTree:
    """Read ``main`` and every ``\\@input``-ed ``.aux`` among ``files`` (paths relative to
    the main file's directory, where LaTeX writes them). A missing file gives
    ``aux.unreadable_include``; a repeated file on the include path is read once."""
    ids = artifact_ids or {}
    base = posixpath.dirname(main)
    parsed: dict[str, AuxFile] = {}
    order: list[tuple[str, int]] = []
    diagnostics: list[Diagnostic] = []

    def visit(path: str, stack: tuple[str, ...]) -> None:
        if path not in parsed:
            parsed[path] = read_aux(files[path], artifact_id=ids.get(path), path=path)
        aux = parsed[path]
        events: list[tuple[int, int, int | str]] = [(c.start, 1, n) for n, c in enumerate(aux.citations)]
        events.extend((pos, 0, target) for target, pos in aux.inputs)
        for pos, _k, item in sorted(events, key=lambda e: (e[0], e[1])):
            if isinstance(item, int):
                order.append((path, item))
                continue
            joined = posixpath.normpath(posixpath.join(base, item)) if base else posixpath.normpath(item)
            loc = aux.location(pos, pos + len("\\@input"))
            if joined.startswith("../") or joined.startswith("/") or joined not in files:
                diagnostics.append(diagnostic("aux.unreadable_include", {"path": safe_arg(item)}, loc))
                continue
            if joined in stack or len(stack) >= max_depth:
                continue
            visit(joined, (*stack, joined))

    if main not in files:
        raise KeyError(main)
    visit(main, (main,))
    # \bibdata lives in the main .aux only: an included file citing without one is normal.
    # The check is made once for the whole tree, against the main file.
    for path, aux in list(parsed.items()):
        if path != main and any(d.code == "aux.no_bibdata" for d in aux.diagnostics):
            kept = tuple(d for d in aux.diagnostics if d.code != "aux.no_bibdata")
            parsed[path] = replace(aux, diagnostics=kept)
    root = parsed[main]
    plain = any(c.command == "citation" for f in parsed.values() for c in f.citations)
    manual = any(f.bibcites for f in parsed.values()) and not root.bibstyles
    already = any(d.code == "aux.no_bibdata" for d in root.diagnostics)
    if (
        plain
        and not root.bibdata
        and not already
        and not manual
        and not any(f.biblatex for f in parsed.values())
    ):
        diagnostics.append(diagnostic("aux.no_bibdata", {}, root.location(0, 0)))
    return AuxTree(
        main=main,
        files=tuple(parsed[p] for p in sorted(parsed)),
        order=tuple(order),
        diagnostics=tuple(diagnostics),
    )


def build_job_aux(keys: Iterable[str], *, style: str = "style", database: str = "refs") -> bytes:
    """The bytes of a ``job.aux`` citing ``keys`` in order with ``\\bibstyle{style}`` and
    ``\\bibdata{database}``.

    ``style`` and ``database`` must be plain file base names (letters, digits, ``._-``; no
    paths), and every key must match :data:`JOB_AUX_KEY_RE` (``*`` is accepted for
    ``\\nocite{*}``); anything else raises :class:`ValueError`. Keys are written one per
    ``\\citation`` line in the given order; bibtex sorts or orders them as the style says.
    """
    for name in (style, database):
        if not _NAME_RE.fullmatch(name) or ".." in name:
            raise ValueError("style and database must be plain base names")
    lines = ["\\relax"]
    for key in keys:
        if key != NOCITE_ALL and not JOB_AUX_KEY_RE.fullmatch(key):
            raise ValueError(f"citation key {key!r} cannot be written to a .aux file")
        lines.append(f"\\citation{{{key}}}")
    lines.append(f"\\bibstyle{{{style}}}")
    lines.append(f"\\bibdata{{{database}}}")
    return ("\n".join(lines) + "\n").encode("utf-8")


@dataclass(frozen=True, slots=True)
class BackendDetection:
    """The bibliography backend and the artifact kind that decided it.

    ``source`` is ``bcf``, ``aux``, ``tex`` or ``none``; ``reason`` is a fixed phrase.
    Compiled artifacts (``.bcf``, ``.aux``) describe the run that actually happened and take
    precedence over the source's package options.
    """

    backend: Backend
    source: Literal["bcf", "aux", "tex", "none"]
    reason: str


def _aux_backend(aux: AuxFile) -> BackendDetection | None:
    if aux.biblatex:
        if any(d.endswith("-blx") for d in aux.bibdata) or aux.bibstyle == "biblatex":
            return BackendDetection("bibtex", "aux", "biblatex aux with a bibtex database list")
        return BackendDetection("biber", "aux", "biblatex aux without bibtex commands")
    if aux.bibdata or aux.bibstyles:
        return BackendDetection("bibtex", "aux", "bibstyle/bibdata commands")
    return None


def _tex_backend(scan: TexScan) -> BackendDetection | None:
    biblatex = scan.package("biblatex")
    if biblatex is not None:
        backend = (biblatex.option("backend") or "biber").strip().lower()
        if backend in _BIBTEX_BACKENDS:
            return BackendDetection("bibtex", "tex", "biblatex with a bibtex backend option")
        return BackendDetection("biber", "tex", "biblatex package (biber backend)")
    if scan.bibliography_styles or any(r.command == "bibliography" for r in scan.bib_resources):
        return BackendDetection("bibtex", "tex", "bibliography/bibliographystyle commands")
    if scan.package("natbib") is not None:
        return BackendDetection("bibtex", "tex", "natbib package")
    return None


def detect_backend(
    *,
    tex: Iterable[TexScan] = (),
    aux: Iterable[AuxFile] = (),
    bcf: Iterable[BcfFile] = (),
) -> BackendDetection:
    """Decide whether the bibliography is processed by bibtex or biber.

    Order of evidence: a readable ``.bcf`` (only biblatex with biber writes one) -> biber;
    the ``.aux`` (``\\abx@aux@`` records without ``\\bibdata`` -> biber, ``\\bibdata``/
    ``\\bibstyle`` -> bibtex); the LaTeX source (``biblatex`` with its ``backend`` option,
    default biber; ``\\bibliography``/``\\bibliographystyle``/natbib -> bibtex);
    otherwise ``unknown``.
    """
    for b in bcf:
        if b.version is not None:
            return BackendDetection("biber", "bcf", "biber control file present")
    for a in aux:
        found = _aux_backend(a)
        if found is not None:
            return found
    for sc in tex:
        found = _tex_backend(sc)
        if found is not None:
            return found
    return BackendDetection("unknown", "none", "no backend evidence")
