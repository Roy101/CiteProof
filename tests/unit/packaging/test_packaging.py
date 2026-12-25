"""Packaging metadata: pyproject.toml, the URL build hook, README, LICENSE and the CI workflow."""

from __future__ import annotations

import importlib.util
import re
import tomllib
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parents[3]


def _pyproject() -> dict[str, Any]:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def _hook_module() -> ModuleType:
    pytest.importorskip("hatchling")
    spec = importlib.util.spec_from_file_location("citeproof_hatch_build", ROOT / "hatch_build.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_project_metadata_is_complete() -> None:
    project = _pyproject()["project"]
    assert project["readme"] == "README.md"
    assert (ROOT / "README.md").is_file()
    assert project["license"].startswith("MIT")
    for name in project["license-files"]:
        assert (ROOT / name).is_file(), name
    assert "MIT License" in (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert project["scripts"] == {"citeproof": "citeproof.cli:main"}
    assert set(project["dynamic"]) == {"version", "urls"}
    assert "urls" not in project  # filled by the build hook from one setting
    classifiers = project["classifiers"]
    for system in ("Operating System :: MacOS", "Operating System :: Microsoft :: Windows"):
        assert system in classifiers
    for minor in ("3.12", "3.13", "3.14"):
        assert f"Programming Language :: Python :: {minor}" in classifiers
    assert not [c for c in classifiers if c.startswith("License ::")]  # the expression is used


def test_web_ui_packages_are_base_dependencies() -> None:
    project = _pyproject()["project"]
    names = {re.split(r"[<>=!~;\[ ]", d, maxsplit=1)[0].lower() for d in project["dependencies"]}
    assert {"fastapi", "uvicorn", "python-multipart"} <= names
    # the old extra stays as an alias with the same requirements
    assert set(project["optional-dependencies"]["api"]) <= set(project["dependencies"])


def test_distribution_setting_exists_and_has_no_placeholder() -> None:
    settings = _pyproject()["tool"]["citeproof"]["distribution"]
    assert set(settings) == {"repository", "homepage", "documentation"}
    for value in settings.values():
        assert "<" not in value and "example" not in value.lower()


def test_urls_are_derived_from_the_repository() -> None:
    hook = _hook_module()
    assert hook.project_urls("") == {}
    urls = hook.project_urls("https://github.com/Some-Owner/citeproof.git")
    assert urls == {
        "Homepage": "https://github.com/Some-Owner/citeproof",
        "Source": "https://github.com/Some-Owner/citeproof",
        "Issues": "https://github.com/Some-Owner/citeproof/issues",
        "Releases": "https://github.com/Some-Owner/citeproof/releases",
        "Changelog": "https://github.com/Some-Owner/citeproof/blob/main/CHANGELOG.md",
        "Documentation": "https://some-owner.github.io/citeproof/",
    }
    custom = hook.project_urls("https://github.com/o/citeproof/", "https://citeproof.example.org")
    assert custom["Documentation"] == "https://citeproof.example.org/"
    assert custom["Homepage"] == "https://github.com/o/citeproof"
    # the project's own website as the home page; a documentation page is linked as it is
    site = hook.project_urls(
        "https://github.com/o/citeproof",
        "https://citeproof.example.org/quick-start.html",
        "https://citeproof.example.org",
    )
    assert site["Homepage"] == "https://citeproof.example.org/"
    assert site["Documentation"] == "https://citeproof.example.org/quick-start.html"
    assert site["Source"] == "https://github.com/o/citeproof"
    assert hook.project_urls("https://github.com/o/o.github.io")["Documentation"] == "https://o.github.io/"
    other = hook.project_urls("https://git.example.org/team/citeproof")
    assert "Documentation" not in other
    assert other["Issues"] == "https://git.example.org/team/citeproof/issues"


@pytest.mark.parametrize(
    "bad",
    [
        "http://github.com/o/r",
        "github.com/o/r",
        "https://github.com/o/r?x=1",
        "https://github.com/o/r#a",
        "ftp://x",
    ],
)
def test_bad_repository_urls_are_refused(bad: str) -> None:
    hook = _hook_module()
    with pytest.raises(ValueError, match="https://"):
        hook.project_urls(bad)


class _FakeHook:
    """Stand-in for hatchling's hook object: only ``root`` is used."""

    def __init__(self, root: Path) -> None:
        self.root = str(root)


def test_hook_prefers_the_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hook = _hook_module()
    (tmp_path / "pyproject.toml").write_text(
        '[tool.citeproof.distribution]\nrepository = "https://github.com/a/citeproof"\ndocumentation = ""\n',
        encoding="utf-8",
    )
    update = hook.CustomMetadataHook.update
    metadata: dict[str, Any] = {}
    monkeypatch.delenv(hook.ENV_VAR, raising=False)
    update(_FakeHook(tmp_path), metadata)  # type: ignore[arg-type]
    assert metadata["urls"]["Source"] == "https://github.com/a/citeproof"
    monkeypatch.setenv(hook.ENV_VAR, "https://github.com/b/citeproof")
    update(_FakeHook(tmp_path), metadata)  # type: ignore[arg-type]
    assert metadata["urls"]["Source"] == "https://github.com/b/citeproof"
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'x'\n", encoding="utf-8")
    monkeypatch.delenv(hook.ENV_VAR)
    update(_FakeHook(tmp_path), metadata)  # type: ignore[arg-type]
    assert metadata["urls"] == {}


def test_sdist_patterns_are_anchored_at_the_root() -> None:
    """An unanchored pattern such as ``tests`` also matches ``bench/tests``, which would put the
    benchmark harness into the sdist; every include must start at the project root."""
    include = _pyproject()["tool"]["hatch"]["build"]["targets"]["sdist"]["include"]
    assert include
    assert [p for p in include if not p.startswith("/")] == []
    for pattern in include:
        assert (ROOT / pattern.lstrip("/")).exists(), pattern


def test_readme_offers_every_way_to_install() -> None:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    for needle in (
        "pipx install citeproof",
        "uv tool install citeproof",
        "citeproof serve",
        "docker compose up",
        "browser edition",
        "Releases",
    ):
        assert needle in text, needle
    for word in ("TODO", "TBD", "<owner>", "<user>", "lorem"):
        assert word not in text


def _workflow() -> dict[str, Any]:
    data = YAML(typ="safe").load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def test_ci_matrix_covers_three_systems_and_three_pythons() -> None:
    jobs = _workflow()["jobs"]
    matrix = jobs["test"]["strategy"]["matrix"]
    assert matrix["os"] == ["ubuntu-latest", "macos-latest", "windows-latest"]
    assert matrix["python"] == ["3.12", "3.13", "3.14"]
    assert jobs["test"]["strategy"]["fail-fast"] is False
    assert jobs["install"]["strategy"]["matrix"]["os"] == matrix["os"]


def test_ci_is_least_privilege_offline_and_pins_actions_by_sha() -> None:
    wf = _workflow()
    assert wf["permissions"] == {"contents": "read"}
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "CITEPROOF_LIVE" not in re.sub(r"#.*", "", text)  # live tests never run in CI
    assert "secrets." not in text
    uses = re.findall(r"uses:\s*(\S+)(.*)", text)
    assert uses
    for ref, comment in uses:
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", ref), ref
        assert re.search(r"#\s*v\d+", comment), f"{ref} needs a version comment"
    for job in wf["jobs"].values():
        for step in job["steps"]:
            if str(step.get("uses", "")).startswith("actions/checkout@"):
                assert step["with"]["persist-credentials"] is False


def test_line_endings_are_never_converted() -> None:
    lines = (ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines()
    assert "* -text" in lines
