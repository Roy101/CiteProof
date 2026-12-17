"""Fixtures for the website build tests: the build script loaded as a module, and one
default build shared by the tests of a module."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[3]


def load_build_site() -> ModuleType:
    name = "citeproof_build_site"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / "build_site.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def site() -> ModuleType:
    pytest.importorskip("markdown_it")
    return load_build_site()


@pytest.fixture(scope="session")
def default_bundle(site: ModuleType) -> dict[str, bytes]:
    """The bundle built with no optional setting."""
    return dict(site.bundle_files(site.Settings()))


@pytest.fixture(scope="session")
def full_bundle(site: ModuleType, tmp_path_factory: pytest.TempPathFactory) -> dict[str, bytes]:
    """The bundle built with a domain, a repository and a small browser edition folder."""
    browser = tmp_path_factory.mktemp("browser")
    (browser / "index.html").write_text(
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Browser</title>'
        '<script src="app.js" type="module"></script></head><body><a href="../index.html">Docs</a>'
        "</body></html>\n",
        encoding="utf-8",
    )
    (browser / "app.js").write_text("export const ready = true;\n", encoding="utf-8")
    (browser / "pkg").mkdir()
    (browser / "pkg" / "core.wasm").write_bytes(b"\x00asm\x01\x00\x00\x00")
    settings = site.Settings(
        domain="citeproof.example.org",
        repository=site.parse_repository("https://github.com/Example-Owner/CiteProof"),
        browser_dir=browser,
    )
    return dict(site.bundle_files(settings))
