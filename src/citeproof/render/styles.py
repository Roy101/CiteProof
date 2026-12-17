"""Style resolution: ``.bst`` through ``kpsewhich``, CSL from the vendored pinned snapshot, user
and plugin style files, CSL locale pinning, and the style-family alias table.

Sources (ARCHITECTURE.md section 12, ADR-018):

* **BibTeX styles** are located in the local TeX installation with ``kpsewhich`` and never
  vendored. ``kpsewhich`` runs in an empty temporary directory, so a ``.bst`` lying in the
  current directory cannot shadow the installed one; a project's own ``.bst`` is a user style
  (``style.file``). The file's SHA-256 becomes ``StyleRef.sha256`` (source ``"kpsewhich"``).
* **CSL styles** come from ``citeproof/data/csl``: styles and locales of the CSL project,
  vendored unmodified at the commits recorded in ``SOURCES.toml``. Every file is checked
  against its pinned SHA-256 before use; an altered file makes the style unavailable. Names
  that the CSL project renamed resolve through the vendored ``renamed-styles.json``
  (``vancouver`` -> ``nlm-citation-sequence``). Source: ``"csl-snapshot@<styles commit>"``.
* **User styles** (``style.file`` or a style given as an input artifact) are content-hashed
  (source ``"user"``, ``artifact_id`` = the hash). A dependent CSL style resolves its
  independent parent from the snapshot; the parent is recorded in ``ResolvedStyle.parent``.
* **Plugin styles** (entry-point group ``citeproof.styles``) are consulted only when no
  built-in style of that name exists; they are hashed like user files (source
  ``"plugin:<name>"``).

Locales (CSL only) are pinned too: the requested tag (``style.locale``), else the style's
``default-locale``, else ``en-US``. A tag without a vendored file falls back to the language's
primary dialect from the vendored ``locales.json`` (the CSL locale fallback); a language
without any vendored locale makes the style unavailable.

Nothing is fetched at run time and no style is ever substituted: every failure is a
:class:`~citeproof.render.base.StyleUnavailable` with a fixed reason.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import tomllib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from functools import cache
from importlib.resources.abc import Traversable
from pathlib import Path, PurePosixPath
from typing import Any, Final

from lxml import etree

from citeproof.adapters import data as packaged
from citeproof.adapters.fs.inputs import DEFAULT_LIMITS, InputLimits, read_input
from citeproof.config.models import StyleConfig
from citeproof.errors import UnsupportedFormatError
from citeproof.formats.detect import detect_format
from citeproof.model.document import StyleRef
from citeproof.model.enums import InputFormat, StyleKind
from citeproof.render.base import ResolvedLocale, ResolvedStyle, StyleUnavailable

__all__ = [
    "CSL_DIR",
    "CSL_PREFIX",
    "DEFAULT_LOCALE",
    "KNOWN_UNDISTRIBUTED_BST",
    "MAX_STYLE_BYTES",
    "RECORDED_BST_LOCATION",
    "STYLE_FAMILIES",
    "BstLocator",
    "BstLookup",
    "CslDataError",
    "CslSnapshot",
    "PluginStyle",
    "StyleFamily",
    "StyleResolver",
    "VendoredStyle",
    "default_snapshot",
    "family",
    "format_style_name",
    "kpsewhich_locator",
    "parse_style_name",
    "plugin_styles",
    "tex_tree_locator",
]

#: Packaged data directory of the CSL snapshot (relative to ``citeproof.data``).
CSL_DIR: Final = "csl"
#: Prefix that selects a CSL style in ``style.style`` (``"csl:ieee"``).
CSL_PREFIX: Final = "csl:"
DEFAULT_LOCALE: Final = "en-US"
#: Upper bound for any style or locale file (the largest vendored style is about 250 KB).
MAX_STYLE_BYTES: Final = 4 * 1024 * 1024
#: Seconds allowed for one ``kpsewhich`` call.
KPSEWHICH_TIMEOUT: Final = 10.0

_NAME_RE: Final = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.\-]{0,127}$")
_LOCALE_RE: Final = re.compile(r"^(?P<lang>[a-z]{2,3})(?:-[A-Z][a-z]{3})?(?:-(?:[A-Z]{2}|[0-9]{3}))?$")
_SHA_RE: Final = re.compile(r"^[0-9a-f]{64}$")
_COMMIT_RE: Final = re.compile(r"^[0-9a-f]{40}$")
_CSL_NS: Final = "http://purl.org/net/xbiblio/csl"
_Q: Final = "{" + _CSL_NS + "}"

#: Publisher ``.bst`` files that TeX Live does not ship (research note 09 section 1). When
#: ``kpsewhich`` cannot find one, the reason says where it comes from; nothing is substituted.
KNOWN_UNDISTRIBUTED_BST: Final[frozenset[str]] = frozenset(
    {
        "spbasic",
        "spmpsci",
        "spphys",
        "sn-apa",
        "sn-basic",
        "sn-chicago",
        "sn-mathphys-ay",
        "sn-mathphys-num",
        "sn-nature",
        "sn-vancouver-ay",
        "sn-vancouver-num",
    }
)


# -- style names and families ----------------------------------------------------------------------


def _check_name(name: str, what: str) -> str:
    if not _NAME_RE.fullmatch(name):
        raise ValueError(f"invalid {what} name {name!r}")
    if name.lower().endswith((".bst", ".csl")):
        raise ValueError(f"give the {what} name without its file extension: {name!r}")
    return name


def parse_style_name(spec: str) -> tuple[StyleKind, str]:
    """``"IEEEtran"`` -> ``(BST, "IEEEtran")``; ``"csl:ieee"`` -> ``(CSL, "ieee")``.

    The grammar is that of ``style.style``; a file name or path raises ``ValueError``.
    """
    if spec.startswith(CSL_PREFIX):
        return StyleKind.CSL, _check_name(spec[len(CSL_PREFIX) :], "CSL style")
    return StyleKind.BST, _check_name(spec, "BibTeX style")


def format_style_name(kind: StyleKind, name: str) -> str:
    """Inverse of :func:`parse_style_name`."""
    return f"{CSL_PREFIX}{name}" if kind is StyleKind.CSL else name


@dataclass(frozen=True, slots=True)
class StyleFamily:
    """A style family of the specification and its concrete ``.bst`` and CSL styles.

    The first entry of each tuple is the family's primary style of that kind. ``custom`` has
    no built-in styles: it stands for a user ``.bst`` or ``.csl`` file.
    """

    name: str
    label: str
    bst: tuple[str, ...]
    csl: tuple[str, ...]

    def style_names(self) -> tuple[str, ...]:
        """``style.style`` spellings of every concrete style, ``.bst`` first."""
        return (*self.bst, *(format_style_name(StyleKind.CSL, c) for c in self.csl))


STYLE_FAMILIES: Final[tuple[StyleFamily, ...]] = (
    StyleFamily("ieee", "IEEE", ("IEEEtran",), ("ieee",)),
    StyleFamily("acm", "ACM", ("ACM-Reference-Format",), ("association-for-computing-machinery",)),
    StyleFamily(
        "springer",
        "Springer",
        ("splncs04",),
        ("springer-basic-brackets", "springer-lecture-notes-in-computer-science"),
    ),
    StyleFamily(
        "elsevier",
        "Elsevier",
        ("elsarticle-num",),
        ("elsevier-harvard", "elsevier-with-titles", "elsevier-vancouver"),
    ),
    StyleFamily("apa", "APA", (), ("apa",)),
    StyleFamily("chicago", "Chicago", (), ("chicago-author-date", "chicago-notes-bibliography")),
    StyleFamily("harvard", "Harvard", (), ("harvard-cite-them-right",)),
    StyleFamily("vancouver", "Vancouver", (), ("nlm-citation-sequence",)),
    StyleFamily("custom", "custom", (), ()),
)
_FAMILIES_BY_NAME: Final[dict[str, StyleFamily]] = {f.name: f for f in STYLE_FAMILIES}


def family(name: str) -> StyleFamily:
    """The style family called ``name`` (case-insensitive); ``KeyError`` if unknown."""
    return _FAMILIES_BY_NAME[name.strip().casefold()]


# -- the vendored CSL snapshot ---------------------------------------------------------------------


class CslDataError(Exception):
    """The vendored CSL data is inconsistent with its manifest (altered, missing or unlisted)."""


@dataclass(frozen=True, slots=True)
class _ManifestFile:
    path: str
    kind: str
    sha256: str
    size: int


@dataclass(frozen=True, slots=True)
class VendoredStyle:
    """A style of the snapshot (for listings: CLI, web UI, ``/engines``)."""

    style_id: str
    title: str
    sha256: str


@dataclass(frozen=True, slots=True)
class _CslInfo:
    style_id: str | None
    title: str | None
    license: str | None
    default_locale: str | None
    parent_id: str | None


def _csl_parser() -> etree.XMLParser:
    return etree.XMLParser(
        resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False, remove_comments=True
    )


def _last_segment(url: str) -> str:
    return url.rstrip("/").rsplit("/", 1)[-1]


def _csl_info(data: bytes) -> _CslInfo:
    """Metadata of a CSL style; ``ValueError`` if ``data`` is not a usable CSL style."""
    try:
        root = etree.fromstring(data, _csl_parser())
    except (etree.XMLSyntaxError, ValueError) as exc:
        raise ValueError("the file is not well-formed XML") from exc
    if root.tag != f"{_Q}style":
        raise ValueError("the root element is not a CSL <style>")
    info = root.find(f"{_Q}info")

    def text(tag: str) -> str | None:
        el = info.find(f"{_Q}{tag}") if info is not None else None
        value = (el.text or "").strip() if el is not None else ""
        return value or None

    parent: str | None = None
    lic: str | None = None
    if info is not None:
        for link in info.findall(f"{_Q}link"):
            if link.get("rel") == "independent-parent" and link.get("href"):
                parent = _last_segment(str(link.get("href")))
        rights = info.find(f"{_Q}rights")
        if rights is not None:
            lic = rights.get("license") or (rights.text or "").strip() or None
    style_id = text("id")
    if parent is None and root.find(f"{_Q}bibliography") is None and root.find(f"{_Q}citation") is None:
        raise ValueError("the CSL style has neither a <citation> nor a <bibliography> and no parent")
    default_locale = root.get("default-locale") or None
    return _CslInfo(
        style_id=_last_segment(style_id) if style_id else None,
        title=text("title"),
        license=lic,
        default_locale=default_locale,
        parent_id=parent,
    )


class CslSnapshot:
    """The vendored CSL styles and locales, read through their pinned manifest.

    ``root`` is the packaged data root (``citeproof.data``) or any directory laid out like it
    (tests use a copy). Every :meth:`read` checks size and SHA-256 against ``SOURCES.toml``.
    """

    def __init__(self, root: Traversable | None = None) -> None:
        self._root = root
        manifest = tomllib.loads(packaged.read_text(f"{CSL_DIR}/SOURCES.toml", root=root))
        meta = manifest.get("meta")
        if not isinstance(meta, dict) or meta.get("schema") != 1:
            raise CslDataError("csl/SOURCES.toml: unsupported or missing [meta] schema")
        styles_commit = meta.get("styles_commit")
        locales_commit = meta.get("locales_commit")
        if not isinstance(styles_commit, str) or not _COMMIT_RE.fullmatch(styles_commit):
            raise CslDataError("csl/SOURCES.toml: meta.styles_commit is not a full commit SHA")
        if not isinstance(locales_commit, str) or not _COMMIT_RE.fullmatch(locales_commit):
            raise CslDataError("csl/SOURCES.toml: meta.locales_commit is not a full commit SHA")
        self.styles_commit: str = styles_commit
        self.locales_commit: str = locales_commit
        files: dict[str, _ManifestFile] = {}
        for raw in manifest.get("file", ()):
            entry = self._entry(raw)
            if entry.path in files:
                raise CslDataError(f"csl/SOURCES.toml lists {entry.path!r} twice")
            files[entry.path] = entry
        self._files = dict(sorted(files.items()))
        self._style_ids = tuple(
            sorted(PurePosixPath(p).stem for p, f in self._files.items() if f.kind == "style")
        )
        self._locale_tags = tuple(
            sorted(
                PurePosixPath(p).stem.removeprefix("locales-")
                for p, f in self._files.items()
                if f.kind == "locale"
            )
        )
        renamed = json.loads(self.read("renamed-styles.json"))
        index = json.loads(self.read("locales/locales.json"))
        if not isinstance(renamed, dict) or not isinstance(index, dict):
            raise CslDataError("csl: renamed-styles.json or locales.json is not a JSON object")
        self._renamed: dict[str, str] = {str(k): str(v) for k, v in sorted(renamed.items())}
        dialects = index.get("primary-dialects", {})
        if not isinstance(dialects, dict):
            raise CslDataError("csl: locales.json has no primary-dialects object")
        self._primary: dict[str, str] = {str(k): str(v) for k, v in sorted(dialects.items())}

    @staticmethod
    def _entry(raw: Any) -> _ManifestFile:
        if not isinstance(raw, dict):
            raise CslDataError("csl/SOURCES.toml: every [[file]] is a table")
        path, kind, sha, size = raw.get("path"), raw.get("kind"), raw.get("sha256"), raw.get("bytes")
        if not isinstance(path, str) or not isinstance(kind, str):
            raise CslDataError("csl/SOURCES.toml: [[file]] needs a path and a kind")
        if not isinstance(sha, str) or not _SHA_RE.fullmatch(sha):
            raise CslDataError(f"csl/SOURCES.toml: {path!r} has no valid sha256")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise CslDataError(f"csl/SOURCES.toml: {path!r} has no valid byte count")
        return _ManifestFile(path=path, kind=kind, sha256=sha, size=size)

    # -- identity -------------------------------------------------------------------------------

    @property
    def source(self) -> str:
        """``StyleRef.source`` of vendored styles."""
        return f"csl-snapshot@{self.styles_commit}"

    @property
    def locale_source(self) -> str:
        return f"csl-locales@{self.locales_commit}"

    def manifest(self) -> dict[str, tuple[str, int]]:
        """``path -> (sha256, bytes)`` of every listed file, sorted by path."""
        return {p: (f.sha256, f.size) for p, f in self._files.items()}

    def style_ids(self) -> tuple[str, ...]:
        return self._style_ids

    def locale_tags(self) -> tuple[str, ...]:
        return self._locale_tags

    def renamed(self) -> Mapping[str, str]:
        return dict(self._renamed)

    def primary_dialects(self) -> Mapping[str, str]:
        return dict(self._primary)

    # -- verified reads -------------------------------------------------------------------------

    def read(self, path: str) -> bytes:
        """Bytes of a listed file after checking its size and SHA-256 (``CslDataError`` if not)."""
        entry = self._files.get(path)
        if entry is None:
            raise CslDataError(f"csl/{path} is not listed in csl/SOURCES.toml")
        try:
            data = packaged.read_bytes(f"{CSL_DIR}/{path}", root=self._root)
        except FileNotFoundError:
            raise CslDataError(f"csl/{path} is listed in csl/SOURCES.toml but missing") from None
        if len(data) != entry.size or hashlib.sha256(data).hexdigest() != entry.sha256:
            raise CslDataError(f"csl/{path} does not match its pinned sha256 in csl/SOURCES.toml")
        return data

    def verify(self) -> None:
        """Check every listed file and that no unlisted data file exists (``CslDataError``)."""
        listed = set(self._files)
        present = {name[len(CSL_DIR) + 1 :] for name in packaged.list_files(CSL_DIR, root=self._root)} - {
            "SOURCES.toml",
            "NOTICE",
        }
        if present - listed:
            raise CslDataError(f"csl: unlisted data files {sorted(present - listed)}")
        for path in self._files:
            self.read(path)

    def styles(self) -> tuple[VendoredStyle, ...]:
        """Every vendored style with its title, sorted by id."""
        out: list[VendoredStyle] = []
        for sid in self._style_ids:
            path = f"styles/{sid}.csl"
            info = _csl_info(self.read(path))
            out.append(VendoredStyle(style_id=sid, title=info.title or sid, sha256=self._files[path].sha256))
        return tuple(out)

    # -- lookups --------------------------------------------------------------------------------

    def canonical_style_id(self, name: str) -> tuple[str | None, str | None]:
        """``(vendored id, renamed-to)``: the vendored id for ``name`` (direct or via
        ``renamed-styles.json``), and the rename target when the name was renamed."""
        if name in self._style_ids:
            return name, None
        target = self._renamed.get(name)
        if target is None:
            return None, None
        return (target if target in self._style_ids else None), target

    def locale(self, requested: str) -> ResolvedLocale | None:
        """The pinned locale for ``requested`` (exact file, else the primary dialect)."""
        m = _LOCALE_RE.fullmatch(requested)
        if m is None:
            return None
        tag = requested if requested in self._locale_tags else self._primary.get(m.group("lang"))
        if tag is None or tag not in self._locale_tags:
            return None
        data = self.read(f"locales/locales-{tag}.xml")
        return ResolvedLocale(
            tag=tag,
            requested=requested,
            data=data,
            sha256=hashlib.sha256(data).hexdigest(),
            source=self.locale_source,
        )


@cache
def default_snapshot() -> CslSnapshot:
    """The packaged snapshot (manifest parsed once per process; reads are still verified)."""
    return CslSnapshot()


# -- kpsewhich -------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BstLookup:
    """Result of locating a ``.bst``: an absolute ``path``, or ``None`` with a ``reason``.

    ``tool_missing`` distinguishes "no TeX installation" from "style not installed".
    """

    path: str | None
    reason: str | None = None
    tool_missing: bool = False

    def __post_init__(self) -> None:
        if (self.path is None) == (self.reason is None):
            raise ValueError("a BstLookup has either a path or a reason")


BstLocator = Callable[[str], BstLookup]

#: ``ResolvedStyle.location`` of an official ``.bst`` taken from a replayed snapshot.
RECORDED_BST_LOCATION: Final = "recorded in the snapshot"


def _kpsewhich_env(exe: str, empty_dir: str) -> dict[str, str]:
    """A minimal environment for ``kpsewhich``: only the installed TeX trees are searched."""
    return {
        "PATH": os.pathsep.join([os.path.dirname(os.path.abspath(exe)), "/usr/bin", "/bin"]),
        "LC_ALL": "C",
        "HOME": empty_dir,
        "TEXMFHOME": empty_dir,
        "TEXMFVAR": empty_dir,
        "TEXMFCONFIG": empty_dir,
    }


def kpsewhich_locator(executable: str | None = None, *, timeout: float = KPSEWHICH_TIMEOUT) -> BstLocator:
    """A locator that asks ``kpsewhich <name>.bst`` (found on ``PATH`` unless given).

    ``kpsewhich`` runs with an empty temporary working directory, no input, a timeout and a
    scrubbed environment: ``BSTINPUTS``, ``TEXINPUTS``, ``TEXMFCNF`` and the rest of the host
    environment are dropped, and ``HOME``, ``TEXMFHOME``, ``TEXMFVAR`` and ``TEXMFCONFIG`` point at
    the empty directory, so a personal ``~/texmf`` or a search-path variable can never shadow the
    installed TeX distribution's style. Its own failure is reported as a reason, never as a found
    style.
    """
    exe = executable if executable is not None else shutil.which("kpsewhich")

    def locate(name: str) -> BstLookup:
        _check_name(name, "BibTeX style")
        if exe is None or not os.path.isfile(exe):
            return BstLookup(
                None, "kpsewhich is not installed (no TeX installation found)", tool_missing=True
            )
        with tempfile.TemporaryDirectory(prefix="citeproof-kpse-") as cwd:
            try:
                proc = subprocess.run(  # noqa: S603 - fixed argv, validated name, no shell
                    [exe, f"{name}.bst"],
                    cwd=cwd,
                    env=_kpsewhich_env(exe, cwd),
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    timeout=timeout,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                return BstLookup(None, "kpsewhich did not answer within the time limit", tool_missing=True)
            except OSError:
                return BstLookup(None, "kpsewhich could not be run", tool_missing=True)
        out = proc.stdout.decode("utf-8", "surrogateescape")
        lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
        if proc.returncode != 0 or not lines:
            return BstLookup(None, f"BibTeX style '{name}.bst' is not installed (kpsewhich found no file)")
        path = lines[0]
        if not os.path.isabs(path):
            path = os.path.join(cwd, path)
        if not os.path.isfile(path):
            return BstLookup(None, f"BibTeX style '{name}.bst' is not installed (kpsewhich found no file)")
        return BstLookup(path)

    return locate


def tex_tree_locator(root: str | os.PathLike[str]) -> BstLocator:
    """A locator over a copy of TeX distribution styles: ``<root>/bibtex/bst/**/<name>.bst``.

    For runtimes that cannot start ``kpsewhich`` (the browser edition carries the official
    styles of the TeX distribution it was built with, unmodified). When several folders hold
    the same name, the first by sorted relative path wins. A missing ``root`` is reported like
    a missing TeX installation; the styles found keep source ``kpsewhich`` because they are
    the distribution's own files, byte for byte.
    """
    base = Path(root) / "bibtex" / "bst"

    def locate(name: str) -> BstLookup:
        _check_name(name, "BibTeX style")
        if not base.is_dir():
            return BstLookup(
                None, "kpsewhich is not installed (no TeX installation found)", tool_missing=True
            )
        found = sorted(
            (p for p in base.rglob(f"{name}.bst") if p.is_file()),
            key=lambda p: p.relative_to(base).as_posix(),
        )
        if not found:
            return BstLookup(None, f"BibTeX style '{name}.bst' is not installed (kpsewhich found no file)")
        return BstLookup(str(found[0]))

    return locate


# -- plugin styles ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PluginStyle:
    """A style contributed by an entry point of the ``citeproof.styles`` group."""

    name: str
    kind: StyleKind
    data: bytes = field(repr=False)


def plugin_styles(loaded: Iterable[tuple[str, object]]) -> tuple[PluginStyle, ...]:
    """Validate ``(entry-point name, loaded object)`` pairs from the ``citeproof.styles`` group.

    The object (or the result of calling it, if it is callable) must have a ``kind``
    (``"bst"``/``"csl"`` or :class:`StyleKind`) and ``data`` (``bytes``). Invalid plugins raise
    ``ValueError``. The result is sorted by ``(kind, name)``.
    """
    out: dict[tuple[str, str], PluginStyle] = {}
    for ep_name, obj in loaded:
        name = _check_name(ep_name, "plugin style")
        value = obj() if callable(obj) else obj
        kind_raw, data = getattr(value, "kind", None), getattr(value, "data", None)
        kind_value = kind_raw.value if isinstance(kind_raw, StyleKind) else kind_raw
        if not isinstance(kind_value, str) or kind_value not in {k.value for k in StyleKind}:
            raise ValueError(f"style plugin {name!r} has no valid kind ('bst' or 'csl')")
        kind = StyleKind(kind_value)
        if not isinstance(data, bytes) or not data:
            raise ValueError(f"style plugin {name!r} provides no style bytes")
        if (kind.value, name) in out:
            raise ValueError(f"style plugin {name!r} is registered twice")
        out[(kind.value, name)] = PluginStyle(name=name, kind=kind, data=data)
    return tuple(out[k] for k in sorted(out))


# -- the resolver ----------------------------------------------------------------------------------


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _unavailable(kind: StyleKind, name: str, reason: str, source: str) -> StyleUnavailable:
    return StyleUnavailable(ref=StyleRef(kind=kind, name=name, source=source), reason=reason)


class StyleResolver:
    """Resolve style names, families and files to :class:`ResolvedStyle` values.

    ``snapshot`` defaults to the packaged CSL snapshot and ``bst_locator`` to
    :func:`kpsewhich_locator`; both are injectable so tests and the pipeline can supply
    their own. ``plugins`` are the validated ``citeproof.styles`` plugin styles.

    ``recorded_bst`` (replays only) maps the name of an official ``.bst`` to the exact bytes
    recorded in the replayed snapshot. Such a style is taken from the snapshot, before
    ``kpsewhich`` is asked, so a replay gives the recorded result on a computer without TeX or
    with another copy of the style. Its ``location`` is :data:`RECORDED_BST_LOCATION`.
    ``recorded_missing_bst`` (replays only) maps the name of an official ``.bst`` that the
    recorded run could not find to the reason it gave; the replay reports the same reason
    instead of asking ``kpsewhich``.
    """

    def __init__(
        self,
        *,
        snapshot: CslSnapshot | None = None,
        bst_locator: BstLocator | None = None,
        plugins: Iterable[PluginStyle] = (),
        max_style_bytes: int = MAX_STYLE_BYTES,
        recorded_bst: Mapping[str, bytes] | None = None,
        recorded_missing_bst: Mapping[str, str] | None = None,
    ) -> None:
        self._snapshot = snapshot
        self._locator = bst_locator
        self._plugins = {(p.kind, p.name): p for p in plugins}
        self._max = max_style_bytes
        self._recorded = dict(recorded_bst or {})
        self._recorded_missing = dict(recorded_missing_bst or {})

    @property
    def snapshot(self) -> CslSnapshot:
        if self._snapshot is None:
            self._snapshot = default_snapshot()
        return self._snapshot

    def _locate(self, name: str) -> BstLookup:
        if self._locator is None:
            self._locator = kpsewhich_locator()
        return self._locator(name)

    # -- by name --------------------------------------------------------------------------------

    def resolve(self, spec: str, *, locale: str | None = None) -> ResolvedStyle | StyleUnavailable:
        """Resolve a ``style.style`` value (``"IEEEtran"``, ``"csl:apa"``)."""
        kind, name = parse_style_name(spec)
        return self.resolve_named(kind, name, locale=locale)

    def resolve_named(
        self, kind: StyleKind, name: str, *, locale: str | None = None
    ) -> ResolvedStyle | StyleUnavailable:
        if kind is StyleKind.BST:
            return self.resolve_bst(name)
        return self.resolve_csl(name, locale=locale)

    def resolve_ref(self, ref: StyleRef, *, locale: str | None = None) -> ResolvedStyle | StyleUnavailable:
        """Resolve a detected style (``Document.detected_style``) by kind and name."""
        return self.resolve_named(ref.kind, ref.name, locale=locale)

    def resolve_bst(self, name: str) -> ResolvedStyle | StyleUnavailable:
        """A ``.bst`` from the TeX installation (``kpsewhich``), else a plugin style."""
        _check_name(name, "BibTeX style")
        recorded = self._recorded.get(name)
        if recorded is not None and len(recorded) <= self._max:
            return ResolvedStyle(
                ref=StyleRef(kind=StyleKind.BST, name=name, sha256=_sha(recorded), source="kpsewhich"),
                data=recorded,
                requested=name,
                location=RECORDED_BST_LOCATION,
            )
        missing = self._recorded_missing.get(name)
        if missing is not None:
            return _unavailable(StyleKind.BST, name, missing, "kpsewhich")
        found = self._locate(name)
        if found.path is None:
            plugin = self._plugins.get((StyleKind.BST, name))
            if plugin is not None:
                return self._from_plugin(plugin, locale=None)
            reason = str(found.reason)
            if not found.tool_missing and name in KNOWN_UNDISTRIBUTED_BST:
                reason = (
                    f"BibTeX style '{name}.bst' is not part of TeX Live; it ships with the "
                    "publisher's LaTeX template: give it as a user style file (style.file)"
                )
            return _unavailable(StyleKind.BST, name, reason, "kpsewhich")
        too_big = f"BibTeX style '{name}.bst' exceeds the style size limit"
        try:
            if os.path.getsize(found.path) > self._max:
                return _unavailable(StyleKind.BST, name, too_big, "kpsewhich")
            data = Path(found.path).read_bytes()
        except OSError:
            return _unavailable(StyleKind.BST, name, f"BibTeX style '{name}.bst' cannot be read", "kpsewhich")
        if len(data) > self._max:
            return _unavailable(StyleKind.BST, name, too_big, "kpsewhich")
        sha = _sha(data)
        return ResolvedStyle(
            ref=StyleRef(kind=StyleKind.BST, name=name, sha256=sha, source="kpsewhich"),
            data=data,
            requested=name,
            location=found.path,
        )

    def resolve_csl(self, name: str, *, locale: str | None = None) -> ResolvedStyle | StyleUnavailable:
        """A CSL style from the snapshot (renamed ids followed), else a plugin style."""
        _check_name(name, "CSL style")
        snap = self.snapshot
        style_id, renamed_to = snap.canonical_style_id(name)
        if style_id is None:
            plugin = self._plugins.get((StyleKind.CSL, name))
            if plugin is not None:
                return self._from_plugin(plugin, locale=locale)
            if renamed_to is not None:
                reason = (
                    f"CSL style '{name}' was renamed to '{renamed_to}', which is not in the vendored "
                    "CSL snapshot: give it as a user style file (style.file)"
                )
            else:
                reason = (
                    f"CSL style '{name}' is not in the vendored CSL snapshot: "
                    "give it as a user style file (style.file)"
                )
            return _unavailable(StyleKind.CSL, name, reason, snap.source)
        path = f"styles/{style_id}.csl"
        try:
            data = snap.read(path)
        except CslDataError:
            return _unavailable(
                StyleKind.CSL,
                style_id,
                f"vendored CSL style '{style_id}' does not match its pinned sha256",
                snap.source,
            )
        info = _csl_info(data)
        ref = StyleRef(kind=StyleKind.CSL, name=style_id, sha256=_sha(data), source=snap.source)
        return self._finish_csl(ref, data, info, requested=name, location=f"{CSL_DIR}/{path}", locale=locale)

    # -- families -------------------------------------------------------------------------------

    def resolve_family(
        self, name: str, *, locale: str | None = None
    ) -> tuple[ResolvedStyle | StyleUnavailable, ...]:
        """Every concrete style of a family (``.bst`` first, then CSL, in table order)."""
        fam = family(name)
        return tuple(self.resolve(spec, locale=locale) for spec in fam.style_names())

    # -- files ----------------------------------------------------------------------------------

    def resolve_file(
        self,
        data: bytes,
        *,
        file_name: str,
        locale: str | None = None,
        source: str = "user",
    ) -> ResolvedStyle | StyleUnavailable:
        """A user style from its bytes; the kind comes from the content (and the extension).

        ``StyleRef.name`` is the file's stem, ``sha256`` and ``artifact_id`` the content hash.
        """
        stem = PurePosixPath(file_name.replace("\\", "/")).name
        stem = stem.rsplit(".", 1)[0] if "." in stem else stem
        stem = stem or "style"
        kind = self._file_kind(data, file_name)
        if kind is None:
            return _unavailable(
                StyleKind.BST if file_name.lower().endswith(".bst") else StyleKind.CSL,
                stem,
                "the style file is neither a BibTeX .bst nor a CSL style",
                source,
            )
        if len(data) > self._max:
            return _unavailable(kind, stem, "the style file exceeds the style size limit", source)
        sha = _sha(data)
        ref = StyleRef(kind=kind, name=stem, sha256=sha, artifact_id=sha, source=source)
        if kind is StyleKind.BST:
            return ResolvedStyle(ref=ref, data=data, requested=stem, location=file_name)
        try:
            info = _csl_info(data)
        except ValueError:
            return _unavailable(kind, stem, "the CSL style file is not a valid CSL style", source)
        return self._finish_csl(ref, data, info, requested=stem, location=file_name, locale=locale)

    def resolve_path(
        self,
        project_root: str | os.PathLike[str],
        path: str | os.PathLike[str],
        *,
        locale: str | None = None,
        limits: InputLimits = DEFAULT_LIMITS,
    ) -> ResolvedStyle | StyleUnavailable:
        """A user style file below ``project_root`` (read with the input safety checks).

        A path that cannot be read raises :class:`~citeproof.errors.InputError`: the user
        named the file explicitly, so this is an input error, not a missing engine.
        """
        raw = read_input(project_root, path, limits)
        return self.resolve_file(raw.data, file_name=raw.rel_path, locale=locale)

    def resolve_config(
        self,
        config: StyleConfig,
        *,
        project_root: str | os.PathLike[str],
        detected: StyleRef | None = None,
        style_inputs: Mapping[str, tuple[str, bytes]] | None = None,
        limits: InputLimits = DEFAULT_LIMITS,
    ) -> ResolvedStyle | StyleUnavailable | None:
        """The run's style: ``style.file``, else ``style.style``, else the detected style.

        A detected style with an ``artifact_id`` (a ``.bst``/``.csl`` given as an input) is
        taken from ``style_inputs`` (``artifact_id -> (project-relative path, bytes)``);
        any other detected style is resolved by kind and name. ``None`` means no style was
        configured or detected (style checks do not run).
        """
        if config.file is not None:
            return self.resolve_path(project_root, config.file, locale=config.locale, limits=limits)
        if config.style is not None:
            return self.resolve(config.style, locale=config.locale)
        if detected is None:
            return None
        if detected.artifact_id is not None:
            found = (style_inputs or {}).get(detected.artifact_id)
            if found is None:
                return StyleUnavailable(
                    ref=detected.model_copy(update={"sha256": None}),
                    reason="the detected style file is not among the run's inputs",
                )
            rel_path, data = found
            return self.resolve_file(data, file_name=rel_path, locale=config.locale)
        return self.resolve_ref(detected, locale=config.locale)

    def _file_kind(self, data: bytes, file_name: str) -> StyleKind | None:
        try:
            fmt = detect_format(data, file_name).format
        except UnsupportedFormatError:
            return None
        if fmt is InputFormat.BST:
            return StyleKind.BST
        if fmt is InputFormat.CSL:
            return StyleKind.CSL
        return None

    def _from_plugin(self, plugin: PluginStyle, *, locale: str | None) -> ResolvedStyle | StyleUnavailable:
        source = f"plugin:{plugin.name}"
        suffix = ".bst" if plugin.kind is StyleKind.BST else ".csl"
        result = self.resolve_file(plugin.data, file_name=plugin.name + suffix, locale=locale, source=source)
        if isinstance(result, StyleUnavailable):
            return result
        if result.kind is not plugin.kind:
            reason = f"style plugin '{plugin.name}' provides a different style kind"
            return _unavailable(plugin.kind, plugin.name, reason, source)
        ref = result.ref.model_copy(update={"artifact_id": None})
        return ResolvedStyle(
            ref=ref,
            data=result.data,
            requested=plugin.name,
            location=source,
            title=result.title,
            license=result.license,
            default_locale=result.default_locale,
            locale=result.locale,
            parent=result.parent,
        )

    # -- CSL details ----------------------------------------------------------------------------

    def _finish_csl(
        self,
        ref: StyleRef,
        data: bytes,
        info: _CslInfo,
        *,
        requested: str,
        location: str,
        locale: str | None,
    ) -> ResolvedStyle | StyleUnavailable:
        snap = self.snapshot
        render_data = data
        parent_ref: StyleRef | None = None
        if info.parent_id is not None:
            parent_id, renamed_to = snap.canonical_style_id(info.parent_id)
            if parent_id is None:
                shown = renamed_to or info.parent_id
                return StyleUnavailable(
                    ref=ref.model_copy(update={"sha256": None}),
                    reason=(
                        f"dependent CSL style '{ref.name}' needs its parent style '{shown}', "
                        "which is not in the vendored CSL snapshot"
                    ),
                )
            try:
                render_data = snap.read(f"styles/{parent_id}.csl")
            except CslDataError:
                return StyleUnavailable(
                    ref=ref.model_copy(update={"sha256": None}),
                    reason=f"vendored CSL style '{parent_id}' does not match its pinned sha256",
                )
            parent_ref = StyleRef(
                kind=StyleKind.CSL, name=parent_id, sha256=_sha(render_data), source=snap.source
            )
        parent_info = _csl_info(render_data) if parent_ref is not None else info
        default_locale = info.default_locale or parent_info.default_locale
        wanted = locale or default_locale or DEFAULT_LOCALE
        try:
            resolved_locale = snap.locale(wanted)
        except CslDataError:
            resolved_locale = None
            reason = f"vendored CSL locale for '{wanted}' does not match its pinned sha256"
        else:
            reason = f"CSL locale '{wanted}' is not in the vendored CSL locale snapshot"
        if resolved_locale is None:
            return StyleUnavailable(ref=ref.model_copy(update={"sha256": None}), reason=reason)
        return ResolvedStyle(
            ref=ref,
            data=render_data,
            requested=requested,
            location=location,
            title=info.title or parent_info.title,
            license=info.license or parent_info.license,
            default_locale=default_locale,
            locale=resolved_locale,
            parent=parent_ref,
        )
