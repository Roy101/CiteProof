"""Read packaged data (rules, metrics, CSL snapshot, venue lists, word lists, SARIF schema) via
importlib.resources and hash it for the manifest.

Packaged data lives in the ``citeproof.data`` package. It is addressed by POSIX names
relative to that package (``"rules/bibtex-syntax.yaml"``). Package plumbing is not data:
``__init__.py``, ``__pycache__``, ``*.pyc`` and hidden files (``.gitkeep``) are ignored by
every listing and hash.

Hashes (all SHA-256 hex):

* :func:`data_hashes` gives ``SoftwareVersions.data``: one entry per top-level item of the
  package (``"rules"``, ``"metrics"``, ``"verification"``, ``"csl"``, ...). A directory
  hashes the canonical JSON of its sorted ``[name, sha256(bytes)]`` pairs, so an empty
  directory still has a well-defined hash.
* :func:`rules_hash` is the run's ``rules_hash`` (ARCHITECTURE.md section 15): the SHA-256
  over the sorted ``(logical name, bytes)`` of every loaded rule file, built-in
  (:func:`builtin_rule_files`, logical names ``builtin:rules/<file>``) and user
  (:func:`user_rule_files`, logical names ``user:<file name>`` so moving the project or
  the rule file's directory does not change it).

Every function takes an optional ``root`` (any :class:`~importlib.resources.abc.Traversable`,
for example a :class:`pathlib.Path`) so a different data tree can be read, which tests use.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterable, Iterator
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import PurePosixPath

from citeproof.adapters.fs.inputs import DEFAULT_LIMITS, InputLimits, read_input
from citeproof.model.base import canonical_dumps, sha256_hex

__all__ = [
    "DATA_PACKAGE",
    "RULE_SUFFIXES",
    "builtin_rule_files",
    "data_hashes",
    "data_root",
    "file_sha256",
    "list_files",
    "read_bytes",
    "read_text",
    "rules_hash",
    "tree_hash",
    "user_rule_files",
]

DATA_PACKAGE = "citeproof.data"
RULE_SUFFIXES: tuple[str, ...] = (".yaml", ".yml")


def data_root() -> Traversable:
    """The packaged data directory."""
    return resources.files(DATA_PACKAGE)


def _ignored(name: str) -> bool:
    return name.startswith(".") or name in ("__init__.py", "__pycache__") or name.endswith((".pyc", ".pyo"))


def _check_name(name: str) -> tuple[str, ...]:
    parts = tuple(name.split("/"))
    if not name or name.startswith("/") or "\\" in name or any(p in ("", ".", "..") for p in parts):
        raise ValueError(f"invalid packaged data name {name!r}")
    if any(_ignored(p) for p in parts):
        raise ValueError(f"{name!r} is package plumbing, not packaged data")
    return parts


def _resolve(name: str, root: Traversable | None) -> Traversable:
    node = root if root is not None else data_root()
    for part in _check_name(name):
        node = node.joinpath(part)
    return node


def read_bytes(name: str, *, root: Traversable | None = None) -> bytes:
    """Bytes of the packaged data file ``name`` (``FileNotFoundError`` if absent)."""
    node = _resolve(name, root)
    if not node.is_file():
        raise FileNotFoundError(f"packaged data file {name!r} does not exist")
    return node.read_bytes()


def read_text(name: str, *, root: Traversable | None = None) -> str:
    """Strict UTF-8 text of a packaged data file (packaged data is always UTF-8)."""
    return read_bytes(name, root=root).decode("utf-8")


def _walk(node: Traversable, prefix: str) -> Iterator[str]:
    for child in node.iterdir():
        if _ignored(child.name):
            continue
        name = f"{prefix}{child.name}"
        if child.is_dir():
            yield from _walk(child, f"{name}/")
        elif child.is_file():
            yield name


def list_files(
    subdir: str = "",
    *,
    suffixes: tuple[str, ...] = (),
    root: Traversable | None = None,
) -> tuple[str, ...]:
    """Sorted names (relative to the data package) of the data files below ``subdir``.

    ``suffixes`` filters by file extension (case-sensitive). A missing ``subdir`` lists
    nothing.
    """
    node = _resolve(subdir, root) if subdir else (root if root is not None else data_root())
    if not node.is_dir():
        return ()
    prefix = f"{subdir}/" if subdir else ""
    names = (n for n in _walk(node, prefix) if not suffixes or n.endswith(suffixes))
    return tuple(sorted(names))


def file_sha256(name: str, *, root: Traversable | None = None) -> str:
    """SHA-256 of one packaged data file."""
    return hashlib.sha256(read_bytes(name, root=root)).hexdigest()


def _pairs_hash(pairs: Iterable[tuple[str, str]]) -> str:
    return sha256_hex(canonical_dumps([[n, h] for n, h in sorted(pairs)]))


def tree_hash(subdir: str, *, root: Traversable | None = None) -> str:
    """Hash of a data directory: canonical JSON of its sorted ``[name, sha256]`` pairs.

    Names are relative to ``subdir`` so a directory hashes the same wherever it lives.
    """
    cut = len(subdir) + 1
    return _pairs_hash((name[cut:], file_sha256(name, root=root)) for name in list_files(subdir, root=root))


def data_hashes(*, root: Traversable | None = None) -> dict[str, str]:
    """``SoftwareVersions.data``: one hash per top-level packaged data item, sorted by name."""
    base = root if root is not None else data_root()
    out: dict[str, str] = {}
    for child in sorted(base.iterdir(), key=lambda c: c.name):
        if _ignored(child.name):
            continue
        if child.is_dir():
            out[child.name] = tree_hash(child.name, root=base)
        elif child.is_file():
            out[child.name] = hashlib.sha256(child.read_bytes()).hexdigest()
    return out


def builtin_rule_files(*, root: Traversable | None = None) -> tuple[tuple[str, bytes], ...]:
    """The packaged rule files as sorted ``(logical name, bytes)`` pairs.

    Logical names are ``builtin:rules/<file>``.
    """
    return tuple(
        (f"builtin:{name}", read_bytes(name, root=root))
        for name in list_files("rules", suffixes=RULE_SUFFIXES, root=root)
    )


def user_rule_files(
    project_root: str | os.PathLike[str],
    paths: Iterable[str],
    limits: InputLimits = DEFAULT_LIMITS,
) -> tuple[tuple[str, bytes], ...]:
    """Read user rule files (``rules.paths``) below the project root.

    They go through :func:`citeproof.adapters.fs.inputs.read_input` (size limit, no symlink
    escape). Logical names are ``user:<file name>``; the result is sorted by
    ``(logical name, sha256)`` so equal file names stay in a deterministic order.
    """
    out: list[tuple[str, str, bytes]] = []
    for p in paths:
        raw = read_input(project_root, p, limits)
        out.append((f"user:{PurePosixPath(raw.rel_path).name}", raw.artifact_id, raw.data))
    out.sort(key=lambda t: (t[0], t[1]))
    return tuple((name, data) for name, _, data in out)


def rules_hash(files: Iterable[tuple[str, bytes]]) -> str:
    """``rules_hash``: SHA-256 over the sorted ``(logical name, sha256(bytes))`` pairs."""
    return _pairs_hash((name, hashlib.sha256(data).hexdigest()) for name, data in files)
