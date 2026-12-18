"""Engine probes: discovery, version parsing, executable hashes, bind paths and unavailability."""

from __future__ import annotations

import dataclasses
import hashlib
import importlib.util
import os
import stat
import sys
from pathlib import Path

import pytest

from citeproof.adapters.sandbox import probe as probe_mod
from citeproof.adapters.sandbox.probe import (
    PROBES,
    ToolProbe,
    collapse_paths,
    executable_sha256,
    is_under,
    probe_all,
    probe_biber,
    probe_bibtex,
    probe_bwrap,
    probe_kpsewhich,
    probe_pandoc,
    probe_prlimit,
    probe_python,
    probe_tool,
    symbolic_path,
    symbolic_paths,
)

pytestmark = pytest.mark.integration


def _fake_tool(directory: Path, name: str, banner: str, *, exit_code: int = 0) -> Path:
    """An executable shell script that prints ``banner`` for ``--version``."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    body = "#!/bin/sh\n"
    if banner:
        body += f"printf '%s\\n' '{banner}'\n"
    body += f"exit {exit_code}\n"
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP)
    return path


# -- path helpers ---------------------------------------------------------------------------------


def test_is_under() -> None:
    assert is_under("/usr", "/usr")
    assert is_under("/usr/local/texlive", "/usr")
    assert is_under("/usr/local/", "/usr/")
    assert not is_under("/usrlocal", "/usr")
    assert not is_under("/opt/x", "/usr")


@pytest.mark.posix
def test_collapse_paths_sorts_dedupes_and_drops_nested_and_system() -> None:
    paths = ["/opt/tex/bin", "/opt/tex", "/usr/lib/x", "relative/dir", "/home/a/venv", "/home/a/venv/", ""]
    assert collapse_paths(paths) == ("/home/a/venv", "/opt/tex")
    assert collapse_paths(["/usr/local/texlive/2026"], roots=()) == ("/usr/local/texlive/2026",)


def test_executable_sha256_matches_hashlib(tmp_path: Path) -> None:
    tool = _fake_tool(tmp_path, "x", "x 1")
    assert executable_sha256(str(tool)) == hashlib.sha256(tool.read_bytes()).hexdigest()
    tool.write_text("#!/bin/sh\necho changed-content-of-other-length\n", encoding="utf-8")
    assert executable_sha256(str(tool)) == hashlib.sha256(tool.read_bytes()).hexdigest()


# -- unavailable tools ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("probe", "reason"),
    [
        (probe_bwrap, "bubblewrap not installed"),
        (probe_prlimit, "prlimit not installed"),
        (probe_bibtex, "bibtex not found (TeX Live not installed)"),
        (probe_kpsewhich, "kpsewhich not found (TeX Live not installed)"),
        (probe_biber, "biber not installed"),
    ],
)
def test_missing_tool_is_unavailable_with_fixed_reason(probe: object, reason: str, tmp_path: Path) -> None:
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    result = probe(str(empty))  # type: ignore[operator]
    assert isinstance(result, ToolProbe)
    assert not result.available
    assert result.reason == reason
    assert result.version is None and result.executable_sha256 is None
    with pytest.raises(ValueError, match="unavailable"):
        result.engine_info()


def test_missing_pandoc_is_unavailable(tmp_path: Path) -> None:
    result = probe_pandoc(str(tmp_path), prefer_bundled=False)
    assert not result.available
    assert result.reason == "pandoc not installed (neither on PATH nor pypandoc_binary)"


@pytest.mark.posix
def test_tool_without_version_output_is_unavailable(tmp_path: Path) -> None:
    _fake_tool(tmp_path / "bin", "bwrap", "")
    result = probe_bwrap(str(tmp_path / "bin"))
    assert not result.available
    assert result.reason == "bwrap did not report a version"


@pytest.mark.posix
def test_tool_with_unrecognized_banner_is_unavailable(tmp_path: Path) -> None:
    _fake_tool(tmp_path / "bin", "bibtex", "Something Else 1.0")
    result = probe_bibtex(str(tmp_path / "bin"))
    assert not result.available
    assert result.reason == "bibtex reported an unrecognized version banner"


def test_non_executable_file_is_not_found(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "prlimit").write_text("not executable", encoding="utf-8")
    assert probe_prlimit(str(bin_dir)).reason == "prlimit not installed"


# -- version parsing on fake tools ----------------------------------------------------------------


@pytest.mark.posix
@pytest.mark.parametrize(
    ("name", "banner", "version"),
    [
        ("bwrap", "bubblewrap 0.11.1", "0.11.1"),
        ("prlimit", "prlimit from util-linux 2.41.3", "2.41.3"),
        ("bibtex", "BibTeX 0.99e (TeX Live 2026)", "0.99e (TeX Live 2026)"),
        ("biber", "biber version: 2.22", "2.22"),
    ],
)
def test_version_is_parsed_from_banner(name: str, banner: str, version: str, tmp_path: Path) -> None:
    bin_dir = tmp_path / "opt" / "tools" / "bin"
    tool = _fake_tool(bin_dir, name, banner)
    result = probe_tool(name, str(bin_dir))
    assert result.available, result.reason
    assert result.version == version
    assert result.banner == banner
    assert result.executable == str(tool)
    assert result.resolved == os.path.realpath(tool)
    assert result.executable_sha256 == hashlib.sha256(tool.read_bytes()).hexdigest()
    # The executable's directory is outside /usr, so it must be bound read-only.
    assert os.path.realpath(bin_dir) in result.bind_paths


@pytest.mark.posix
def test_symlinked_tool_binds_both_directories_and_hashes_the_target(tmp_path: Path) -> None:
    real = _fake_tool(tmp_path / "real", "bwrap-real", "bubblewrap 9.9")
    link_dir = tmp_path / "links"
    link_dir.mkdir()
    (link_dir / "bwrap").symlink_to(real)
    result = probe_bwrap(str(link_dir))
    assert result.available
    assert result.executable == str(link_dir / "bwrap")
    assert result.resolved == str(real)
    assert result.executable_sha256 == hashlib.sha256(real.read_bytes()).hexdigest()
    assert set(result.bind_paths) == {str(link_dir), str(tmp_path / "real")}


@pytest.mark.posix
def test_engine_info_records_name_version_sha_isolation_and_bound_paths(tmp_path: Path) -> None:
    tool = _fake_tool(tmp_path / "bin", "bwrap", "bubblewrap 0.11.1")
    result = probe_bwrap(str(tmp_path / "bin"))
    info = result.engine_info("bwrap", {"style_sha256": "0" * 64})
    assert info.name == "bwrap"
    assert info.version == "0.11.1"
    assert info.executable_sha256 == hashlib.sha256(tool.read_bytes()).hexdigest()
    assert info.isolation == "bwrap"
    assert info.detail["bound_paths"] == str(tmp_path / "bin")
    assert info.detail["style_sha256"] == "0" * 64


def test_probe_tool_rejects_unknown_names() -> None:
    with pytest.raises(ValueError, match="unknown engine"):
        probe_tool("latexmk")


def test_probe_all_is_sorted_and_complete(tmp_path: Path) -> None:
    results = probe_all(str(tmp_path))
    assert [r.name for r in results] == sorted(PROBES)
    assert {r.name for r in results} == {
        "biber",
        "bibtex",
        "bwrap",
        "kpsewhich",
        "pandoc",
        "prlimit",
        "python",
    }
    for r in results:
        assert r.available or r.reason


@pytest.mark.posix
def test_probes_are_deterministic(tmp_path: Path) -> None:
    _fake_tool(tmp_path / "bin", "bwrap", "bubblewrap 0.11.1")
    assert probe_bwrap(str(tmp_path / "bin")) == probe_bwrap(str(tmp_path / "bin"))


# -- python and pandoc ----------------------------------------------------------------------------


def test_python_probe_describes_the_running_interpreter() -> None:
    result = probe_python()
    assert result.available
    assert result.executable == sys.executable
    assert result.version == ".".join(str(p) for p in sys.version_info[:3])
    assert result.executable_sha256 == executable_sha256(os.path.realpath(sys.executable))
    bound = result.bind_paths
    assert any(is_under(os.path.realpath(sys.prefix), b) for b in bound) or is_under(
        os.path.realpath(sys.prefix), "/usr"
    )
    # Nested or system paths are collapsed away.
    assert list(bound) == sorted(bound)
    assert collapse_paths(bound) == bound
    assert result.engine_info("bwrap").detail["implementation"] == sys.implementation.name


def test_bundled_pandoc_location_without_pypandoc(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    assert probe_mod._bundled_pandoc() is None


@pytest.mark.pandoc
def test_pandoc_probe_reports_version_and_source() -> None:
    result = probe_pandoc()
    assert result.available, result.reason
    assert result.version is not None and result.version[0].isdigit()
    assert dict(result.detail)["source"] in {"pypandoc_binary", "PATH"}
    assert result.executable_sha256 is not None and len(result.executable_sha256) == 64


@pytest.mark.tex
def test_tex_probes_report_versions_and_tex_tree() -> None:
    bibtex = probe_bibtex()
    kpse = probe_kpsewhich()
    assert bibtex.available and kpse.available
    assert bibtex.version is not None and bibtex.version.startswith("0.99")
    assert bibtex.banner is not None and bibtex.banner.startswith("BibTeX ")
    # The TeX tree is either under /usr (bound anyway) or listed as a bind path.
    texroot = os.path.realpath(os.path.dirname(os.path.dirname(os.path.dirname(bibtex.resolved or ""))))
    assert is_under(texroot, "/usr") or any(is_under(texroot, b) for b in bibtex.bind_paths)


@pytest.mark.sandbox
def test_bwrap_probe_on_this_machine() -> None:
    result = probe_bwrap()
    assert result.available
    assert result.version is not None and result.version[0].isdigit()


@pytest.mark.posix
def test_tex_tree_outside_usr_is_bound(tmp_path: Path) -> None:
    """A TeX Live installed outside /usr (e.g. /opt) gets its tree bound read-only."""
    root = tmp_path / "texlive" / "2026"
    bin_dir = root / "bin" / "x86_64-linux"
    (root / "texmf-dist" / "web2c").mkdir(parents=True)
    (root / "texmf-dist" / "web2c" / "texmf.cnf").write_text("% cnf\n", encoding="utf-8")
    (root / "texmf.cnf").write_text("% cnf\n", encoding="utf-8")
    bin_dir.mkdir(parents=True)
    kpse = bin_dir / "kpsewhich"
    kpse.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        "  --version) echo 'kpathsea version 6.4.2';;\n"
        f"  -expand-var=*) printf '%s\\n' '{root}' '{root}/texmf-dist' '{tmp_path}/missing' '' 'relative';;\n"
        f"  -all) printf '%s\\n' '{root}/texmf.cnf' '{root}/texmf-dist/web2c/texmf.cnf';;\n"
        "esac\n",
        encoding="utf-8",
    )
    kpse.chmod(0o755)
    bibtex = bin_dir / "bibtex"
    bibtex.write_text("#!/bin/sh\necho 'BibTeX 0.99e (TeX Live 2026)'\n", encoding="utf-8")
    bibtex.chmod(0o755)
    for result in (probe_kpsewhich(str(bin_dir)), probe_bibtex(str(bin_dir))):
        assert result.available, result.reason
        assert result.bind_paths == (str(root),)
        assert result.engine_info("bwrap").detail["bound_paths"] == str(root)


def test_python_binds_never_include_sys_path_entries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    extra = tmp_path / "on-sys-path"
    extra.mkdir()
    monkeypatch.syspath_prepend(str(extra))
    monkeypatch.syspath_prepend("/")
    result = probe_python()
    assert result.available
    assert "/" not in result.bind_paths
    assert not any(is_under(str(extra), b) for b in result.bind_paths)


def test_python_is_unavailable_when_a_bind_would_expose_home() -> None:
    bound = probe_python().bind_paths
    if not bound:
        pytest.skip("the interpreter lives under /usr; nothing outside it is bound")
    result = probe_python(home=os.path.join(bound[0], "some-user"))
    assert not result.available
    assert result.reason is not None and "home directory" in result.reason


@pytest.mark.posix
def test_symbolic_paths_hide_host_specific_prefixes() -> None:
    venv = os.path.realpath(sys.prefix)
    home = os.path.realpath(os.path.expanduser("~"))
    tex = "/usr/local/texlive/2026/bin/x86_64-linux"
    if not is_under(venv, "/usr"):
        assert symbolic_path(os.path.join(venv, "lib", "x")) == "<venv>/lib/x"
        assert symbolic_path(venv) == "<venv>"
    if home != "/" and not is_under(os.path.join(home, "zz"), venv):
        assert symbolic_path(os.path.join(home, "bin")) == "~/bin"
    assert symbolic_path(tex) == tex
    assert symbolic_paths(["/opt/a", tex]) == f"/opt/a:{tex}"


def test_engine_info_identity_does_not_depend_on_the_checkout(monkeypatch: pytest.MonkeyPatch) -> None:
    probe = probe_python()
    if not probe.bind_paths:
        pytest.skip("nothing outside /usr is bound")
    first = probe.engine_info("bwrap")
    # an absolute, resolved path on every platform (on Windows "/srv" gains a drive letter)
    other = os.path.realpath(os.path.join(os.sep, "srv", "other-checkout", ".venv"))
    moved = dataclasses.replace(
        probe,
        bind_paths=tuple(
            b.replace(os.path.realpath(sys.prefix), other) if is_under(b, os.path.realpath(sys.prefix)) else b
            for b in probe.bind_paths
        ),
    )
    monkeypatch.setattr(sys, "prefix", other)
    assert moved.engine_info("bwrap") == first
