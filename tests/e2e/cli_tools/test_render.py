"""``citeproof render``: the sandboxed bibtex rendering compared with a ``.bbl`` (the
``style_compare`` golden), replay of the recorded rendering, and engine availability:
unavailable is reported (exit 0) unless ``--require-engine`` is given (exit 4)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from citeproof.model.base import canonical_dumps
from citeproof.report.json_report import parse_json_report
from tests.e2e.cli_tools.helpers import GOLDEN, copy_project, isolated_env, outputs, run_cli
from tests.golden.style_compare.test_style_compare_golden import stable_view

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

PROJECT = GOLDEN / "style_compare" / "project"
PATHS = ["paper.aux", "paper.bbl", "refs.bib"]
VENV_BIN = str(Path(sys.executable).parent)


@pytest.fixture(scope="module")
def rendered(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, str], str]:
    tmp = tmp_path_factory.mktemp("render")
    project = copy_project(PROJECT, tmp / "project", PATHS)
    env = isolated_env(tmp / "home")
    done = run_cli(
        ["render", "refs.bib", "paper.aux", "--compare", "paper.bbl", "--no-color"], cwd=project, env=env
    )
    assert done.code == 0, done.stdout + done.stderr
    return project, env, done.stdout


@pytest.mark.tex
@pytest.mark.sandbox
def test_comparison_matches_the_style_compare_golden(rendered: tuple[Path, dict[str, str], str]) -> None:
    project, _, stdout = rendered
    written = outputs(project / "citeproof-out")
    assert sorted(written) == ["evidence.json", "report.html", "report.json"]
    report = parse_json_report(written["report.json"])
    assert report.manifest.command == "render"
    view = stable_view(SimpleNamespace(result=report.result))  # type: ignore[arg-type]
    # compared, never rewritten: the golden file belongs to the style comparison scenario
    assert (
        canonical_dumps(view) == (GOLDEN / "style_compare" / "expected" / "style_compare.json").read_bytes()
    )
    assert "Style unsrt" in stdout
    assert "[1]    Ashish Vaswani, Noam Shazeer" in stdout
    assert "13 of 16 entries match exactly" in stdout
    assert "style: '770 \u2013 778'  printed: '770-778'" in stdout
    assert "jumper2021highly" in stdout


@pytest.mark.tex
@pytest.mark.sandbox
def test_replay_renders_from_the_snapshot(rendered: tuple[Path, dict[str, str], str], tmp_path: Path) -> None:
    project, env, _ = rendered
    first = parse_json_report(outputs(project / "citeproof-out")["report.json"])
    again = copy_project(PROJECT, tmp_path / "again", PATHS)
    done = run_cli(
        [
            "render",
            "refs.bib",
            "paper.aux",
            "--compare",
            "paper.bbl",
            "--replay",
            first.manifest.snapshot_id,
            "--strict",
        ],
        cwd=again,
        env=env,
    )
    assert done.code == 0, done.stderr
    replayed = parse_json_report(outputs(again / "citeproof-out")["report.json"])
    assert replayed.manifest.result_hash == first.manifest.result_hash
    assert replayed.manifest.mode.value == "replay"


def test_missing_engine_is_reported_as_unavailable(tmp_path: Path) -> None:
    project = copy_project(PROJECT, tmp_path / "project", PATHS)
    env = {**isolated_env(tmp_path / "home"), "PATH": VENV_BIN}
    done = run_cli(["render", "refs.bib", "--style", "plain", "--no-color"], cwd=project, env=env)
    assert done.code == 0, done.stderr
    assert "Style plain" in done.stdout
    assert "unavailable: " in done.stdout
    assert "citeproof engines" in done.stderr


def test_require_engine_fails_with_exit_4_when_tex_is_missing(tmp_path: Path) -> None:
    project = copy_project(PROJECT, tmp_path / "project", PATHS)
    env = {**isolated_env(tmp_path / "home"), "PATH": VENV_BIN}
    inputs = {n: (project / n).read_bytes() for n in PATHS}
    done = run_cli(["render", "refs.bib", "--style", "plain", "--require-engine"], cwd=project, env=env)
    assert done.code == 4, done.stdout + done.stderr
    assert "style plain cannot be rendered" in done.stderr
    assert "Install TeX Live" in done.stderr
    assert {n: (project / n).read_bytes() for n in PATHS} == inputs
    assert not (project / "citeproof-out").exists()


def _tex_dir_without_bwrap() -> str | None:
    bibtex = shutil.which("bibtex")
    if bibtex is None or shutil.which("kpsewhich") is None:
        return None
    folder = os.path.dirname(bibtex)
    if shutil.which("bwrap", path=folder) is not None:
        return None
    return folder


@pytest.mark.tex
def test_without_bwrap_official_styles_render_with_limits_only(tmp_path: Path) -> None:
    folder = _tex_dir_without_bwrap()
    if folder is None or not sys.platform.startswith("linux"):
        pytest.skip("TeX Live and bubblewrap share a folder here; PATH cannot hide bubblewrap alone")
    project = copy_project(PROJECT, tmp_path / "project", PATHS)
    env = {**isolated_env(tmp_path / "home"), "PATH": os.pathsep.join([folder, VENV_BIN])}
    done = run_cli(
        ["render", "refs.bib", "--style", "plain", "--require-engine", "--no-color"], cwd=project, env=env
    )
    assert done.code == 0, done.stdout + done.stderr
    assert "rlimits-only (limits-only)" in done.stdout
    report = parse_json_report(outputs(project / "citeproof-out")["report.json"])
    (engine,) = report.manifest.versions.engines
    assert engine.isolation == "rlimits-only" and engine.detail["sandbox_level"] == "limits-only"


@pytest.mark.tex
def test_without_bwrap_a_user_bst_needs_allow_unsandboxed_styles(tmp_path: Path) -> None:
    folder = _tex_dir_without_bwrap()
    if folder is None or not sys.platform.startswith("linux"):
        pytest.skip("TeX Live and bubblewrap share a folder here; PATH cannot hide bubblewrap alone")
    project = copy_project(PROJECT, tmp_path / "project", PATHS)
    plain = subprocess.run(
        [os.path.join(folder, "kpsewhich"), "plain.bst"], capture_output=True, text=True, check=False
    ).stdout.strip()
    if not plain:
        pytest.skip("plain.bst is not installed")
    (project / "mystyle.bst").write_bytes(Path(plain).read_bytes())
    env = {**isolated_env(tmp_path / "home"), "PATH": os.pathsep.join([folder, VENV_BIN])}
    args = ["render", "refs.bib", "--style", "mystyle.bst", "--no-color", "--dry-run"]
    refused = run_cli([*args, "--require-engine"], cwd=project, env=env)
    assert refused.code == 4, refused.stdout + refused.stderr
    assert "runs only inside an OS sandbox" in refused.stderr
    assert "--allow-unsandboxed-styles" in refused.stderr
    allowed = run_cli([*args, "--require-engine", "--allow-unsandboxed-styles"], cwd=project, env=env)
    assert allowed.code == 0, allowed.stdout + allowed.stderr
    assert "rlimits-only (limits-only)" in allowed.stdout


@pytest.mark.pandoc
@pytest.mark.sandbox
def test_csl_style(tmp_path: Path) -> None:
    project = copy_project(PROJECT, tmp_path / "project", ["refs.bib"])
    done = run_cli(
        ["render", "refs.bib", "--style", "csl:ieee", "--no-color", "--dry-run"],
        cwd=project,
        env=isolated_env(tmp_path / "home"),
    )
    assert done.code == 0, done.stderr
    assert "Style csl:ieee" in done.stdout
    assert "[1]    A. Vaswani et al." in done.stdout
    assert "none written (--dry-run)" in done.stdout


def test_usage_errors(tmp_path: Path) -> None:
    project = copy_project(PROJECT, tmp_path / "project", PATHS)
    env = {**isolated_env(tmp_path / "home"), "PATH": VENV_BIN}
    done = run_cli(["render", "refs.bib", "--dry-run"], cwd=project, env=env)
    assert done.code == 2
    assert "no citation style: give --style" in done.stderr
    done = run_cli(["render", "refs.bib", "--style", "plain", "--compare", "refs.bib"], cwd=project, env=env)
    assert done.code == 2
    assert "give the PDF or the .bbl file" in done.stderr
    done = run_cli(["render", "paper.aux", "--style", "plain", "--dry-run"], cwd=project, env=env)
    assert done.code == 2
    assert "render needs a .bib file" in done.stderr
    done = run_cli(["render", "refs.bib", "--style", "missing.bst"], cwd=project, env=env)
    assert done.code == 3
    assert "style file missing.bst does not exist" in done.stderr


def test_unknown_style_names_the_style_not_tex(tmp_path: Path) -> None:
    """With TeX Live installed, an unknown style name is the problem, not a missing TeX."""
    if shutil.which("kpsewhich") is None or shutil.which("bibtex") is None:
        pytest.skip("needs TeX Live")
    project = copy_project(PROJECT, tmp_path / "project", PATHS)
    env = isolated_env(tmp_path / "home")
    done = run_cli(
        ["render", "refs.bib", "--style", "nosuchstyle", "--offline", "--dry-run"], cwd=project, env=env
    )
    assert done.code == 0, done.stdout + done.stderr
    assert "Install TeX Live" not in done.stderr
    assert "Check the style name" in done.stderr
