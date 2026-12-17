"""Engine discovery and version probes: bwrap, prlimit, bibtex, kpsewhich, biber, pandoc and the
Python interpreter (resolved path, version, SHA-256 of the executable, read-only bind paths).

A probe never raises and never guesses: a tool that cannot be found or does not report a
version is ``available=False`` with a fixed reason (for example ``"bubblewrap not installed"``).
Every probe takes an optional ``search_path`` (a ``PATH``-style string) so that callers and tests
can probe a different environment, for example one without bubblewrap.

``bind_paths`` lists the host directories (outside ``/usr``) that the sandbox runner must bind
read-only so that the tool can run inside the namespace: the directory of the executable, the
TeX Live tree for bibtex/kpsewhich, the virtual environment and base interpreter for Python.
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from citeproof.adapters.sandbox import host
from citeproof.adapters.sandbox.levels import level_detail
from citeproof.model.evidence import EngineInfo

__all__ = [
    "PROBES",
    "SYSTEM_ROOTS",
    "ToolProbe",
    "collapse_paths",
    "executable_sha256",
    "is_under",
    "probe_all",
    "probe_biber",
    "probe_bibtex",
    "probe_bwrap",
    "probe_kpsewhich",
    "probe_pandoc",
    "probe_prlimit",
    "probe_python",
    "probe_tool",
    "symbolic_path",
    "symbolic_paths",
]

#: Host trees that the sandbox always binds read-only; paths below them need no extra bind.
SYSTEM_ROOTS: tuple[str, ...] = ("/usr",)

#: Seconds a ``--version`` call may take before the tool is reported unavailable.
_VERSION_TIMEOUT_S = 10.0
#: Longest version banner kept (first line of ``--version``).
_MAX_BANNER = 200

#: ``name -> (regex over the first --version line, group with the version)``.
_VERSION_PATTERNS: Mapping[str, re.Pattern[str]] = {
    "bwrap": re.compile(r"^bubblewrap\s+(\S+)"),
    "prlimit": re.compile(r"^prlimit\s+from\s+util-linux\s+(\S+)"),
    "bibtex": re.compile(r"^BibTeX\s+(\S+(?:\s+\([^)]*\))?)"),
    "kpsewhich": re.compile(r"^kpathsea\s+version\s+(\S+)"),
    "biber": re.compile(r"^biber\s+version:\s*(\S+)"),
    "pandoc": re.compile(r"^pandoc(?:\.exe)?\s+(\S+)"),
}

#: TeX Live variables whose directories bibtex/kpsewhich read (never TEXMFHOME/TEXMFVAR: user data).
_TEX_TREE_VARS: tuple[str, ...] = ("TEXMFROOT", "TEXMFDIST", "TEXMFLOCAL", "TEXMFSYSVAR", "TEXMFSYSCONFIG")


@dataclass(frozen=True)
class ToolProbe:
    """What a probe found out about one tool.

    ``executable`` is the absolute path used to invoke the tool (it may be a symlink, as a venv's
    ``bin/python`` is); ``resolved`` is its real path, whose bytes ``executable_sha256`` hashes.
    """

    name: str
    available: bool
    reason: str | None = None
    executable: str | None = None
    resolved: str | None = None
    version: str | None = None
    banner: str | None = None
    executable_sha256: str | None = None
    bind_paths: tuple[str, ...] = ()
    detail: tuple[tuple[str, str], ...] = field(default=())

    @classmethod
    def unavailable(cls, name: str, reason: str, executable: str | None = None) -> ToolProbe:
        return cls(name=name, available=False, reason=reason, executable=executable)

    def engine_info(
        self, isolation: str | None = None, extra_detail: Mapping[str, str] | None = None
    ) -> EngineInfo:
        """The :class:`EngineInfo` for evidence and manifests (only for an available tool).

        A known ``isolation`` mode adds its sandbox level (``detail["sandbox_level"]``).
        """
        if not self.available or self.version is None:
            raise ValueError(f"{self.name} is unavailable; an unavailable engine has no EngineInfo")
        detail: dict[str, str] = dict(self.detail)
        detail.update(level_detail(isolation))
        if self.bind_paths:
            detail["bound_paths"] = symbolic_paths(self.bind_paths)
        if extra_detail:
            detail.update(extra_detail)
        return EngineInfo(
            name=self.name,
            version=self.version,
            executable_sha256=self.executable_sha256,
            isolation=isolation,
            detail=detail,
        )


# -- path helpers -----------------------------------------------------------------------------


def _symbolic_roots() -> list[tuple[str, str]]:
    roots = [
        (os.path.realpath(sys.prefix), "<venv>"),
        (os.path.realpath(sys.base_prefix), "<python>"),
        (os.path.realpath(os.path.expanduser("~")), "~"),
    ]
    kept = [
        r
        for r in roots
        if r[0] != "/" and not any(is_under(r[0], s) or is_under(s, r[0]) for s in SYSTEM_ROOTS)
    ]
    return sorted(kept, key=lambda r: (-len(r[0]), r[1]))


def symbolic_path(path: str) -> str:
    """``path`` with the host-specific prefix replaced: ``<venv>`` (``sys.prefix``), ``<python>``
    (``sys.base_prefix``) or ``~`` (home). Recorded engine details then do not depend on the
    user name or checkout location, so identical renders on two hosts hash the same."""
    for root, symbol in _symbolic_roots():
        if is_under(path, root):
            rest = os.path.normpath(path)[len(root.rstrip("/")) :]
            return symbol + rest
    return path


def symbolic_paths(paths: Iterable[str]) -> str:
    """``:``-joined :func:`symbolic_path` values (the ``bound_paths`` engine detail)."""
    return ":".join(symbolic_path(p) for p in paths)


def is_under(path: str, root: str) -> bool:
    """True when ``path`` equals ``root`` or lies below it (pure string test on normalized paths)."""
    path = os.path.normpath(path)
    root = os.path.normpath(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def collapse_paths(paths: Iterable[str], roots: Iterable[str] = SYSTEM_ROOTS) -> tuple[str, ...]:
    """Sorted, de-duplicated absolute paths without entries nested in another entry or in ``roots``."""
    root_list = [os.path.normpath(r) for r in roots]
    unique = sorted({os.path.normpath(p) for p in paths if p and os.path.isabs(p)})
    kept: list[str] = []
    for p in unique:
        if any(is_under(p, r) for r in root_list) or any(is_under(p, k) for k in kept):
            continue
        kept.append(p)
    return tuple(kept)


@lru_cache(maxsize=64)
def _sha256_cached(path: str, size: int, mtime_ns: int) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def executable_sha256(path: str) -> str:
    """SHA-256 of the file's bytes (cached per path, size and modification time)."""
    st = os.stat(path)
    return _sha256_cached(path, st.st_size, st.st_mtime_ns)


#: Host variables a Windows program needs to start (``--version`` probes only).
_WINDOWS_PROBE_VARS: tuple[str, ...] = ("PATHEXT", "SYSTEMDRIVE", "SYSTEMROOT", "WINDIR")
#: ``CREATE_NO_WINDOW``: no console window flashes up for a probe on Windows.
_CREATE_NO_WINDOW = 0x08000000


def _scrubbed_env(exe_dir: str, os_name: str | None = None) -> dict[str, str]:
    """The minimal environment of a version probe (platform-specific ``PATH``)."""
    name = os_name if os_name is not None else host.host_os()
    if name != host.WINDOWS:
        return {"PATH": f"{exe_dir}:/usr/bin:/bin", "LC_ALL": "C", "LANG": "C"}
    upper = {k.upper(): v for k, v in os.environ.items()}
    env = {k: upper[k] for k in _WINDOWS_PROBE_VARS if upper.get(k)}
    system_root = env.setdefault("SYSTEMROOT", "C:\\Windows")
    env.update({"PATH": f"{exe_dir};{system_root}\\System32", "LC_ALL": "C", "LANG": "C"})
    return env


def _run_quiet(argv: list[str], exe_dir: str) -> subprocess.CompletedProcess[bytes] | None:
    windows = host.host_os() == host.WINDOWS
    try:
        return subprocess.run(  # noqa: S603  (argv built from a resolved executable path)
            argv,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=_VERSION_TIMEOUT_S,
            env=_scrubbed_env(exe_dir),
            check=False,
            creationflags=_CREATE_NO_WINDOW if windows else 0,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _locate(name: str, search_path: str | None) -> str | None:
    found = shutil.which(name, path=search_path)
    return os.path.abspath(found) if found else None


def _probe_executable(
    name: str,
    executable: str,
    not_runnable: str,
    *,
    version_args: tuple[str, ...] = ("--version",),
    extra_binds: Callable[[str], Iterable[str]] | None = None,
    detail: tuple[tuple[str, str], ...] = (),
) -> ToolProbe:
    """Resolve, hash and version-probe an executable found at ``executable``."""
    resolved = os.path.realpath(executable)
    if not os.path.isfile(resolved) or not os.access(resolved, os.X_OK):
        return ToolProbe.unavailable(name, not_runnable, executable)
    exe_dir = os.path.dirname(executable)
    proc = _run_quiet([executable, *version_args], exe_dir)
    if proc is None:
        return ToolProbe.unavailable(name, not_runnable, executable)
    text = (proc.stdout or proc.stderr).decode("utf-8", "replace")
    first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    if not first:
        return ToolProbe.unavailable(name, f"{name} did not report a version", executable)
    banner = first[:_MAX_BANNER]
    pattern = _VERSION_PATTERNS.get(name)
    match = pattern.search(banner) if pattern else None
    if pattern is not None and match is None:
        return ToolProbe.unavailable(name, f"{name} reported an unrecognized version banner", executable)
    version = match.group(1) if match else banner
    try:
        sha = executable_sha256(resolved)
    except OSError:
        return ToolProbe.unavailable(name, not_runnable, executable)
    binds = [exe_dir, os.path.dirname(resolved)]
    if extra_binds is not None:
        binds.extend(extra_binds(executable))
    return ToolProbe(
        name=name,
        available=True,
        executable=executable,
        resolved=resolved,
        version=version,
        banner=banner,
        executable_sha256=sha,
        bind_paths=collapse_paths(os.path.realpath(b) for b in binds),
        detail=detail,
    )


def _simple(
    name: str,
    missing: str,
    search_path: str | None,
    extra_binds: Callable[[str], Iterable[str]] | None = None,
) -> ToolProbe:
    exe = _locate(name, search_path)
    if exe is None:
        return ToolProbe.unavailable(name, missing)
    return _probe_executable(name, exe, f"{name} could not be run", extra_binds=extra_binds)


# -- individual probes ------------------------------------------------------------------------


def probe_bwrap(search_path: str | None = None) -> ToolProbe:
    """bubblewrap. Whether it can create namespaces is checked by the runner's self-test."""
    return _simple("bwrap", "bubblewrap not installed", search_path)


def probe_prlimit(search_path: str | None = None) -> ToolProbe:
    """util-linux ``prlimit``, which applies the resource limits inside the sandbox."""
    return _simple("prlimit", "prlimit not installed", search_path)


def _tex_tree(kpsewhich: str) -> list[str]:
    """Read-only TeX directories (TEXMFROOT, TEXMFDIST, ... and every texmf.cnf directory)."""
    exe_dir = os.path.dirname(kpsewhich)
    paths: list[str] = []
    expansion = "\n".join(f"${var}" for var in _TEX_TREE_VARS)
    proc = _run_quiet([kpsewhich, f"-expand-var={expansion}"], exe_dir)
    if proc is not None and proc.returncode == 0:
        for value in proc.stdout.decode("utf-8", "replace").splitlines():
            value = value.strip()
            if value and os.path.isabs(value) and os.path.isdir(value):
                paths.append(os.path.realpath(value))
    proc = _run_quiet([kpsewhich, "-all", "texmf.cnf"], exe_dir)
    if proc is not None and proc.returncode == 0:
        for line in proc.stdout.decode("utf-8", "replace").splitlines():
            line = line.strip()
            if line and os.path.isabs(line) and os.path.isfile(line):
                paths.append(os.path.dirname(os.path.realpath(line)))
    return paths


def _tex_binds_for(search_path: str | None) -> Callable[[str], Iterable[str]]:
    def binds(executable: str) -> Iterable[str]:
        kpse = shutil.which("kpsewhich", path=os.path.dirname(executable))
        kpse = kpse or _locate("kpsewhich", search_path)
        return _tex_tree(os.path.abspath(kpse)) if kpse else ()

    return binds


def probe_kpsewhich(search_path: str | None = None) -> ToolProbe:
    """kpsewhich (TeX Live path lookup); its binds include the TeX tree."""
    return _simple(
        "kpsewhich", "kpsewhich not found (TeX Live not installed)", search_path, _tex_binds_for(search_path)
    )


def probe_bibtex(search_path: str | None = None) -> ToolProbe:
    """bibtex (TeX Live); its binds include the TeX tree so that kpathsea finds texmf.cnf."""
    return _simple(
        "bibtex", "bibtex not found (TeX Live not installed)", search_path, _tex_binds_for(search_path)
    )


def probe_biber(search_path: str | None = None) -> ToolProbe:
    """biber (biblatex backend). Probed and reported only; biber rendering is not offered."""
    return _simple("biber", "biber not installed", search_path)


def _bundled_pandoc() -> str | None:
    """The pandoc binary shipped by ``pypandoc_binary`` (located without importing pypandoc)."""
    try:
        spec = importlib.util.find_spec("pypandoc")
    except (ImportError, ValueError):
        return None
    if spec is None or not spec.submodule_search_locations:
        return None
    for location in spec.submodule_search_locations:
        for name in ("pandoc", "pandoc.exe"):
            candidate = Path(location) / "files" / name
            if candidate.is_file():
                return str(candidate.absolute())
    return None


def probe_pandoc(search_path: str | None = None, *, prefer_bundled: bool = True) -> ToolProbe:
    """pandoc: the pinned ``pypandoc_binary`` build when installed (and preferred), else ``PATH``."""
    candidates: list[tuple[str, str]] = []
    bundled = _bundled_pandoc() if prefer_bundled else None
    if bundled is not None:
        candidates.append((bundled, "pypandoc_binary"))
    on_path = _locate("pandoc", search_path)
    if on_path is not None:
        candidates.append((on_path, "PATH"))
    if not candidates:
        return ToolProbe.unavailable("pandoc", "pandoc not installed (neither on PATH nor pypandoc_binary)")
    probes = [
        _probe_executable("pandoc", exe, "pandoc could not be run", detail=(("source", source),))
        for exe, source in candidates
    ]
    return next((p for p in probes if p.available), probes[0])


#: Packages the sandboxed citeproc-py worker imports (located without importing them).
_WORKER_PACKAGES: tuple[str, ...] = ("citeproc", "lxml")


def _package_dirs(names: Iterable[str]) -> list[str]:
    out: list[str] = []
    for name in names:
        try:
            spec = importlib.util.find_spec(name)
        except (ImportError, ValueError):
            continue
        if spec is not None and spec.submodule_search_locations:
            out.extend(os.path.dirname(os.path.abspath(loc)) for loc in spec.submodule_search_locations)
    return out


def _unsafe_bind(path: str, home: str) -> bool:
    """True for ``/`` and for the home directory or any of its ancestors."""
    norm = os.path.normpath(path)
    if norm == "/":
        return True
    return bool(home) and os.path.isabs(home) and is_under(os.path.normpath(home), norm)


def probe_python(home: str | None = None) -> ToolProbe:
    """The running interpreter (used to run the citeproc-py renderer as a sandboxed subprocess).

    Binds cover only what the isolated (``-I``) worker needs: the virtual environment, the
    base installation, the interpreter's directories and the directories holding the packages
    the worker imports. The working directory, ``PYTHONPATH`` and other ``sys.path`` entries
    are never bound. A bind that would be ``/`` or would expose the home directory (``home``,
    default ``$HOME``) makes the interpreter unavailable instead.
    """
    name = "python"
    exe = sys.executable
    if not exe or not os.path.isabs(exe):
        return ToolProbe.unavailable(name, "the Python interpreter path is unknown")
    resolved = os.path.realpath(exe)
    if not os.path.isfile(resolved):
        return ToolProbe.unavailable(name, "the Python interpreter path is unknown", exe)
    version = ".".join(str(part) for part in sys.version_info[:3])
    binds = [sys.prefix, sys.base_prefix, os.path.dirname(exe), os.path.dirname(resolved)]
    binds.extend(_package_dirs(_WORKER_PACKAGES))
    bind_paths = collapse_paths(os.path.realpath(b) for b in binds)
    home_dir = os.path.realpath(home if home is not None else os.path.expanduser("~"))
    if any(_unsafe_bind(b, home_dir) for b in bind_paths):
        return ToolProbe.unavailable(
            name, "the Python installation would expose the root or home directory to the sandbox", exe
        )
    return ToolProbe(
        name=name,
        available=True,
        executable=exe,
        resolved=resolved,
        version=version,
        banner=f"Python {version}",
        executable_sha256=executable_sha256(resolved),
        bind_paths=bind_paths,
        detail=(("implementation", sys.implementation.name),),
    )


def _probe_python_ignoring_path(search_path: str | None = None) -> ToolProbe:
    return probe_python()


#: Tool name -> probe (``python`` ignores ``search_path``: it is always the running interpreter).
PROBES: Mapping[str, Callable[[str | None], ToolProbe]] = {
    "biber": probe_biber,
    "bibtex": probe_bibtex,
    "bwrap": probe_bwrap,
    "kpsewhich": probe_kpsewhich,
    "pandoc": probe_pandoc,
    "prlimit": probe_prlimit,
    "python": _probe_python_ignoring_path,
}


def probe_tool(name: str, search_path: str | None = None) -> ToolProbe:
    """Probe one tool by name (one of :data:`PROBES`)."""
    try:
        probe = PROBES[name]
    except KeyError:
        raise ValueError(f"unknown engine {name!r}; known: {sorted(PROBES)}") from None
    return probe(search_path)


def probe_all(search_path: str | None = None) -> tuple[ToolProbe, ...]:
    """Every known tool, sorted by name (for ``citeproof engines`` and ``GET /engines``)."""
    return tuple(PROBES[name](search_path) for name in sorted(PROBES))
