"""Architecture fitness tests: layering (no cycles, pure core), purity, forbidden dependencies.

See ARCHITECTURE.md section 3 (module map) and section 11 (determinism enforcement).
"""

from __future__ import annotations

import ast
import importlib
import importlib.metadata
import pathlib
import pkgutil
import re
import tomllib

import pytest

import citeproof

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "citeproof"

# Allowed internal imports per top-level package (prefixes of citeproof.<pkg>).
ALLOWED_INTERNAL: dict[str, set[str]] = {
    "model": {"model"},
    "errors": set(),
    "config": {"config", "model", "errors"},
    "core": {"core", "model", "errors", "config"},
    "formats": {"formats", "core", "model", "errors"},
    "extract": {"extract", "core", "model", "errors"},
    "report": {"report", "core", "model", "errors", "config", "branding"},
    "providers": {"providers", "core", "model", "errors"},
    "render": {"render", "adapters", "formats", "core", "model", "errors", "config"},
    "adapters": {"adapters", "providers", "extract", "model", "errors", "config", "core", "branding"},
    "snapshot": {"snapshot", "adapters", "providers", "model", "errors", "config", "core"},
    "plugins": {"providers", "core", "render", "model", "errors"},
    "pipeline": {
        "pipeline",
        "adapters",
        "providers",
        "render",
        "snapshot",
        "extract",
        "formats",
        "core",
        "report",
        "model",
        "errors",
        "config",
        "plugins",
    },
    "cli": {
        "cli",
        "pipeline",
        "report",
        "config",
        "model",
        "errors",
        "adapters",
        "snapshot",
        "plugins",
        "api",
        "branding",
    },
    "api": {
        "api",
        "web",
        "pipeline",
        "report",
        "config",
        "model",
        "errors",
        "adapters",
        "snapshot",
        "branding",
    },
    "web": {"web", "pipeline", "report", "config", "model", "errors", "branding"},
    # The browser edition's worker entry point (a delivery layer like cli/api/web).
    "browser": {
        "browser",
        "pipeline",
        "render",
        "snapshot",
        "plugins",
        "adapters",
        "providers",
        "config",
        "model",
        "errors",
    },
    "data": set(),
    # the closing line and one-sentence summary every surface prints (a leaf: stdlib only)
    "branding": set(),
    "__init__": set(),
    "__main__": {"cli"},
}

# Intra-core layer order: normalize < compare < matching < verdict/duplicates/consistency
# < rules < corrections < stats. refparse, hashing and diagnostics are leaves usable by all.
_CORE_LEAVES = {"refparse", "hashing", "diagnostics"}
CORE_ALLOWED: dict[str, set[str]] = {
    "__init__": set(),
    "refparse": set(),
    "hashing": set(),
    "diagnostics": set(),
    "normalize": {"refparse"},
    "compare": {"normalize"},
    "matching": {"normalize", "compare"},
    "verdict": {"normalize", "compare", "matching"},
    "duplicates": {"normalize", "compare", "matching"},
    "consistency": {"normalize", "compare", "matching", "refparse"},
    "rules": {"normalize", "compare", "matching", "verdict", "duplicates", "consistency"},
    "corrections": {"normalize", "compare", "matching", "rules"},
    "stats": {
        "normalize",
        "compare",
        "matching",
        "verdict",
        "duplicates",
        "consistency",
        "rules",
        "corrections",
    },
}

# Pure layers: no I/O, clock, randomness, environment, subprocess, network or SQLite.
PURE = {"model", "core", "formats", "extract", "report", "providers", "config"}
IMPURE_MODULES = {
    "os",
    "sys",
    "io",
    "codecs",
    "locale",
    "platform",
    "importlib",
    "zipfile",
    "tarfile",
    "shutil",
    "tempfile",
    "glob",
    "subprocess",
    "socket",
    "ssl",
    "sqlite3",
    "httpx",
    "requests",
    "urllib.request",
    "http.client",
    "random",
    "secrets",
    "uuid",
    "time",
    "threading",
    "multiprocessing",
    "asyncio",
    "concurrent",
    "pdfplumber",
    "pypdfium2",
    "pdfminer",
    "tenacity",
    "fastapi",
    "uvicorn",
}
# config is pure data + hashing; its loader reads files and is the single exception.
PURE_EXCEPTIONS = {"config/loader.py"}
FORBIDDEN_CALLS = {"open", "input", "exec", "eval", "compile", "id", "hash", "globals", "vars", "__import__"}
FORBIDDEN_ATTRS = {
    "now",
    "utcnow",
    "today",
    "read_text",
    "read_bytes",
    "write_text",
    "write_bytes",
    "open",
    "iterdir",
    "glob",
    "rglob",
    "stat",
}

# Never allowed anywhere (design decision: zero AI/ML at runtime; licence constraints).
# Import names (top-level module) ...
FORBIDDEN_EVERYWHERE = {
    "torch",
    "tensorflow",
    "keras",
    "jax",
    "transformers",
    "sentence_transformers",
    "sklearn",
    "scipy",
    "onnxruntime",
    "openai",
    "anthropic",
    "langchain",
    "llama_cpp",
    "spacy",
    "nltk",
    "fitz",
    "pymupdf",
    "pymupdf4llm",
    "unidecode",
    "grobid_client",
    "refextract",
    "cermine",
    "anystyle",
    "faiss",
    "chromadb",
    "numpy",
    "splink",
    "dedupe",
    "recordlinkage",
    "huggingface_hub",
    "tokenizers",
    "docling",
    "unstructured",
    "layoutparser",
    "hishel",
}
# ... and distribution names, checked against the RESOLVED environment and uv.lock.
FORBIDDEN_DISTRIBUTIONS = {
    "torch",
    "tensorflow",
    "keras",
    "jax",
    "transformers",
    "sentence-transformers",
    "scikit-learn",
    "scipy",
    "onnxruntime",
    "openai",
    "anthropic",
    "langchain",
    "llama-cpp-python",
    "spacy",
    "nltk",
    "pymupdf",
    "pymupdf4llm",
    "unidecode",
    "grobid-client-python",
    "refextract",
    "faiss-cpu",
    "chromadb",
    "numpy",
    "splink",
    "dedupe",
    "recordlinkage",
    "huggingface-hub",
    "tokenizers",
    "docling",
    "unstructured",
    "layoutparser",
    "hishel",
}


def _norm_dist(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _modules() -> list[pathlib.Path]:
    return sorted(p for p in SRC.rglob("*.py") if "__pycache__" not in p.parts)


def _dotted(path: pathlib.Path) -> str:
    rel = path.relative_to(SRC.parent).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _imports_src(source: str, pkg: str) -> list[str]:
    """Imported module names in ``source`` (a module of package ``pkg``); relative imports resolved."""
    out: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            out.extend(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = pkg.split(".")
                base = base[: len(base) - (node.level - 1)]
                mod = ".".join([*base, node.module] if node.module else base)
            else:
                mod = node.module or ""
            out.append(mod)
            out.extend(f"{mod}.{a.name}" for a in node.names)
    return out


def _imports(path: pathlib.Path) -> list[str]:
    pkg = _dotted(path) if path.name == "__init__.py" else _dotted(path).rpartition(".")[0]
    return _imports_src(path.read_text(encoding="utf-8"), pkg)


def _rel(path: pathlib.PurePath, base: pathlib.PurePath = SRC) -> str:
    """``path`` relative to ``base`` in POSIX form, the spelling every allow-list here uses."""
    return path.relative_to(base).as_posix()


def _package(path: pathlib.Path) -> str:
    rel = path.relative_to(SRC)
    return rel.parts[0].removesuffix(".py")


def _core_sub(path: pathlib.Path) -> str:
    rel = path.relative_to(SRC / "core")
    return rel.parts[0].removesuffix(".py")


@pytest.mark.parametrize("path", _modules(), ids=_rel)
def test_layering(path: pathlib.Path) -> None:
    pkg = _package(path)
    allowed = ALLOWED_INTERNAL[pkg]
    for mod in _imports(path):
        if mod == "citeproof" or mod.startswith("citeproof.__"):
            continue
        if mod.startswith("citeproof."):
            target = mod.split(".")[1]
            assert target in allowed or target == pkg, f"{_rel(path)} imports {mod} (layer violation)"


@pytest.mark.parametrize("path", [p for p in _modules() if _package(p) == "core"], ids=_rel)
def test_core_internal_layering(path: pathlib.Path) -> None:
    sub = _core_sub(path)
    allowed = CORE_ALLOWED[sub] | _CORE_LEAVES | {sub}
    for mod in _imports(path):
        if mod.startswith("citeproof.core."):
            target = mod.split(".")[2]
            assert target in allowed, f"core/{sub} imports {mod} (intra-core layer violation)"


def test_relative_imports_are_resolved() -> None:
    src = "from ..normalize import names\nfrom . import scoring\nfrom ...adapters import clock\n"
    mods = _imports_src(src, "citeproof.core.matching")
    assert {"citeproof.core.normalize", "citeproof.core.matching", "citeproof.adapters"} <= set(mods)


def _has_cycle(graph: dict[str, set[str]]) -> list[str] | None:
    state: dict[str, int] = {}
    stack: list[str] = []

    def visit(n: str) -> list[str] | None:
        state[n] = 1
        stack.append(n)
        for m in sorted(graph.get(n, set()) - {n}):
            if state.get(m) == 1:
                return [*stack[stack.index(m) :], m]
            if m not in state and (c := visit(m)):
                return c
        stack.pop()
        state[n] = 2
        return None

    for n in sorted(graph):
        if n not in state and (c := visit(n)):
            return c
    return None


def test_layer_graphs_are_acyclic() -> None:
    assert _has_cycle(ALLOWED_INTERNAL) is None
    assert _has_cycle(CORE_ALLOWED) is None
    assert _has_cycle({"a": {"b"}, "b": {"a"}}) == ["a", "b", "a"]  # the checker works


@pytest.mark.parametrize("path", _modules(), ids=_rel)
def test_forbidden_dependencies(path: pathlib.Path) -> None:
    rel = _rel(path)
    for mod in _imports(path):
        top = mod.split(".")[0]
        assert top not in FORBIDDEN_EVERYWHERE, f"{rel} imports forbidden {mod}"
        if _package(path) in PURE and rel not in PURE_EXCEPTIONS:
            assert top not in IMPURE_MODULES and mod not in IMPURE_MODULES, f"pure module {rel} imports {mod}"


def _iterates_set(node: ast.AST) -> bool:
    if isinstance(node, (ast.Set, ast.SetComp)):
        return True
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in {"set", "frozenset"}
    )


@pytest.mark.parametrize("path", [p for p in _modules() if _package(p) in PURE], ids=_rel)
def test_pure_layers_have_no_io_clock_or_identity_dependence(path: pathlib.Path) -> None:
    rel = _rel(path)
    if rel in PURE_EXCEPTIONS:
        return
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in FORBIDDEN_CALLS, f"{rel} calls {node.func.id}()"
        if isinstance(node, ast.Attribute) and node.attr in FORBIDDEN_ATTRS:
            raise AssertionError(f"{rel} uses .{node.attr} (clock/filesystem) in a pure layer")
        iters = []
        if isinstance(node, ast.For):
            iters.append(node.iter)
        if isinstance(node, ast.comprehension):
            iters.append(node.iter)
        for it in iters:
            assert not _iterates_set(it), f"{rel}:{it.lineno} iterates a set without sorted()"


def test_pure_exceptions_match_with_windows_separators() -> None:
    """Allow-list keys are POSIX paths; a Windows path to the same module must still match them."""
    for rel in sorted(PURE_EXCEPTIONS):
        assert (SRC / rel).is_file(), f"PURE_EXCEPTIONS lists missing module {rel}"
        win_src = pathlib.PureWindowsPath(r"C:\a\src\citeproof")
        win_path = win_src.joinpath(*rel.split("/"))
        assert str(win_path.relative_to(win_src)) != rel  # backslashes, as on Windows
        assert _rel(win_path, win_src) in PURE_EXCEPTIONS


def test_set_iteration_lint_detects_violations() -> None:
    bad = ast.parse("for x in {1, 2}: pass\n[y for y in set(z)]\n")
    hits = [n for n in ast.walk(bad) if isinstance(n, (ast.For, ast.comprehension)) and _iterates_set(n.iter)]
    assert len(hits) == 2
    ok = ast.parse("for x in sorted({1, 2}): pass\n")
    assert not [n for n in ast.walk(ok) if isinstance(n, ast.For) and _iterates_set(n.iter)]


def test_every_package_has_a_responsibility_docstring() -> None:
    for path in _modules():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        assert ast.get_docstring(tree), f"{_rel(path)} lacks a module docstring"


def test_every_module_imports_cleanly() -> None:
    """Import sweep (pkgutil) over every module, __main__ included: no side effects, no errors."""
    names = [m.name for m in pkgutil.walk_packages(citeproof.__path__, "citeproof.")]
    assert "citeproof.__main__" in names
    expected = {_dotted(p) for p in _modules()}
    assert expected <= {*names, "citeproof"}, sorted(expected - set(names))
    for name in sorted(names):
        try:
            importlib.import_module(name)
        except ModuleNotFoundError as exc:  # optional extras (api) only
            assert exc.name in {"fastapi", "uvicorn", "multipart"}, f"{name}: {exc}"


def test_declared_dependencies_exclude_forbidden() -> None:
    meta = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    names = list(meta["dependencies"]) + [d for ds in meta["optional-dependencies"].values() for d in ds]
    declared = {_norm_dist(re.split(r"[\s=<>!~\[;]", n, maxsplit=1)[0]) for n in names}
    assert not declared & FORBIDDEN_DISTRIBUTIONS, declared & FORBIDDEN_DISTRIBUTIONS


BENCH = ROOT / "bench"


def test_bench_declared_dependencies_exclude_forbidden() -> None:
    """The benchmark harness (a uv workspace member) follows the same no-AI/ML rule."""
    meta = tomllib.loads((BENCH / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    names = list(meta.get("dependencies", [])) + [
        d for ds in meta.get("optional-dependencies", {}).values() for d in ds
    ]
    declared = {_norm_dist(re.split(r"[\s=<>!~\[;]", n, maxsplit=1)[0]) for n in names}
    assert declared, "bench/pyproject.toml declares no dependencies"
    assert not declared & FORBIDDEN_DISTRIBUTIONS, declared & FORBIDDEN_DISTRIBUTIONS
    root = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "bench" in root["tool"]["uv"]["workspace"]["members"]


def test_bench_sources_import_nothing_forbidden() -> None:
    """No module of the benchmark harness or its tests imports a forbidden package."""
    paths = sorted((BENCH / "src").rglob("*.py")) + sorted((BENCH / "tests").rglob("*.py"))
    assert paths
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            mods: list[str] = []
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                mods = [node.module]
            for mod in mods:
                assert mod.split(".")[0] not in FORBIDDEN_EVERYWHERE, f"{_rel(path, ROOT)} imports {mod}"


def test_citeproof_never_imports_the_bench() -> None:
    """The benchmark is development tooling: the shipped package never imports it."""
    for path in _modules():
        for mod in _imports(path):
            assert mod.split(".")[0] != "citeproof_bench", f"{_rel(path)} imports {mod}"


def test_resolved_environment_excludes_forbidden() -> None:
    installed = {_norm_dist(d.metadata["Name"]) for d in importlib.metadata.distributions()}
    assert not installed & FORBIDDEN_DISTRIBUTIONS, installed & FORBIDDEN_DISTRIBUTIONS
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    locked = {_norm_dist(p["name"]) for p in lock["package"]}
    assert not locked & FORBIDDEN_DISTRIBUTIONS, locked & FORBIDDEN_DISTRIBUTIONS


def test_lockfile_agrees_with_exact_pins_and_environment() -> None:
    """uv.lock, the '==' pins in pyproject and the installed versions must agree (C3)."""
    meta = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    # only the requirement before ";" counts: an environment marker may contain "==" too
    requirements = [d.split(";")[0] for d in meta["dependencies"]]
    pins = {_norm_dist(name): ver for name, ver in (r.split("==") for r in requirements if "==" in r)}
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    locked = {_norm_dist(p["name"]): p.get("version") for p in lock["package"]}
    for name, ver in sorted(pins.items()):
        assert locked.get(name) == ver.strip(), f"{name}: pin {ver} vs lock {locked.get(name)}"
        assert importlib.metadata.version(name) == ver.strip(), f"{name} installed version differs"
    # transitive, output-affecting packages are locked too
    for name in ("pydantic-core", "latexcodec", "charset-normalizer"):
        assert name in locked, name
        assert importlib.metadata.version(name) == locked[name], f"{name} installed != locked"


def test_relative_imports_are_banned_by_ruff() -> None:
    cfg = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["ruff"]["lint"]
    assert "TID" in cfg["select"]
    assert cfg["flake8-tidy-imports"]["ban-relative-imports"] == "all"
