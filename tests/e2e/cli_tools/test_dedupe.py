"""``citeproof dedupe``: groups, related links and the migration map of the planted duplicate
project, and ``--merge``, which keeps every removed duplicate as an ``@comment`` block and is
refused when the citations of the old keys are unknown."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from citeproof.formats.bibtex.reader import read_bib
from citeproof.model.base import canonical_dumps
from citeproof.model.duplicates import KeyMigrationMap
from citeproof.report.json_report import duplicates_json, parse_json_report
from tests.e2e.cli_tools.helpers import (
    EXPECTED,
    GOLDEN,
    apply_diff,
    copy_project,
    diff_body,
    isolated_env,
    outputs,
    run_cli,
    split_diff,
    tree,
)
from tests.golden.dedupe.test_dedupe_golden import stable_view
from tests.support.golden import assert_golden

pytestmark = [pytest.mark.e2e, pytest.mark.slow]

PROJECT = GOLDEN / "dedupe" / "project"
PATHS = ["paper.tex", "refs.bib"]


def _keys(data: bytes) -> list[str]:
    return [r.key or "" for r in read_bib(data, artifact_id="0" * 64, path="refs.bib").records]


@pytest.fixture(scope="module")
def report_run(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str]:
    tmp = tmp_path_factory.mktemp("dedupe")
    project = copy_project(PROJECT, tmp / "project", PATHS)
    done = run_cli(
        ["dedupe", "refs.bib", "paper.tex", "--format", "json", "--no-color"],
        cwd=project,
        env=isolated_env(tmp / "home"),
    )
    assert done.code == 0, done.stderr
    return project, done.stdout


def test_results_match_the_dedupe_golden(report_run: tuple[Path, str]) -> None:
    project, _ = report_run
    written = outputs(project / "citeproof-out")
    assert {
        "duplicates.json",
        "duplicates.csv",
        "related.csv",
        "migration-map.json",
        "migration-map.csv",
        "report.json",
    } <= set(written)
    report = parse_json_report(written["report.json"])
    assert report.manifest.command == "dedupe"
    view = stable_view(SimpleNamespace(result=report.result))  # type: ignore[arg-type]
    # compared, never rewritten: the golden file belongs to the duplicate-detection scenario
    assert canonical_dumps(view) == (GOLDEN / "dedupe" / "expected" / "dedupe.json").read_bytes()
    assert written["duplicates.json"] == duplicates_json(report)
    mmap = KeyMigrationMap.model_validate_json(written["migration-map.json"])
    assert [(m.from_key, m.to_key) for m in mmap.migrations] == [
        (m.from_key, m.to_key)
        for m in report.result.key_migration_map.migrations  # type: ignore[union-attr]
    ]


def test_summary_lists_groups_links_and_renames(report_run: tuple[Path, str]) -> None:
    _, stdout = report_run
    assert "Duplicate groups (4)" in stdout
    assert "confirmed  keep HeZRS16; duplicates: he2016deep" in stdout
    assert "probable   keep vanbeethoven; duplicates: beethovenL" in stdout
    assert "not merged: merge sparseX ~ sparseY refused" in stdout
    assert "He2015resnet is a preprint of HeZRS16 (group)" in stdout
    assert "ren2015faster is extended by ren2017faster" in stdout
    assert "kriz2017erratum is an erratum of kriz2017" in stdout
    assert "doe2020b -> doe2020b_2" in stdout
    assert "Identifier conflicts" in stdout


def test_report_only_run_changes_no_input(tmp_path: Path) -> None:
    project = copy_project(PROJECT, tmp_path / "project", PATHS)
    before = {n: (project / n).read_bytes() for n in PATHS}
    done = run_cli(["dedupe", "refs.bib", "paper.tex"], cwd=project, env=isolated_env(tmp_path / "home"))
    assert done.code == 0, done.stderr
    assert {n: (project / n).read_bytes() for n in PATHS} == before
    assert "changes.diff" not in outputs(project / "citeproof-out")


def test_merge_without_citation_data_is_refused(tmp_path: Path) -> None:
    project = copy_project(PROJECT, tmp_path / "project", ["refs.bib"])
    done = run_cli(
        ["dedupe", "refs.bib", "--merge", "confirmed"], cwd=project, env=isolated_env(tmp_path / "home")
    )
    assert done.code == 2
    assert "--merge would remove the keys" in done.stderr
    assert "HeZRS16" in done.stderr or "he2016deep" in done.stderr
    assert "--ids-alias" in done.stderr
    assert not (project / "citeproof-out" / "refs.merged.bib").exists()


@pytest.fixture(scope="module")
def merged(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str, str]:
    tmp = tmp_path_factory.mktemp("merge")
    project = copy_project(PROJECT, tmp / "project", PATHS)
    done = run_cli(
        ["dedupe", "refs.bib", "paper.tex", "--merge", "probable", "--no-color"],
        cwd=project,
        env=isolated_env(tmp / "home"),
    )
    assert done.code == 0, done.stderr
    return project, done.stdout, done.stderr


def test_merge_matches_the_golden_files(merged: tuple[Path, str, str]) -> None:
    project, stdout, _ = merged
    written = outputs(project / "citeproof-out")
    assert_golden(written["refs.merged.bib"], EXPECTED / "dedupe_merge" / "refs.merged.bib")
    assert_golden(diff_body(written["changes.diff"]), EXPECTED / "dedupe_merge" / "changes.diff")
    assert "Merge      4 group(s); 4 entries kept as @comment in the merged copy" in stdout


def test_merge_keeps_every_entry_and_never_touches_the_inputs(merged: tuple[Path, str, str]) -> None:
    project, _, stderr = merged
    original = (PROJECT / "refs.bib").read_bytes()
    assert (project / "refs.bib").read_bytes() == original
    assert (project / "paper.tex").read_bytes() == (PROJECT / "paper.tex").read_bytes()
    written = outputs(project / "citeproof-out")
    merged_bib = written["refs.merged.bib"]
    before, after = _keys(original), _keys(merged_bib)
    removed = sorted(set(before) - set(after), key=str.casefold)
    assert removed == ["beethovenL", "he2016deep", "sparseZ"]
    # doe2020b appears twice in the input (two publications): the duplicate copy is commented,
    # the other publication stays
    assert len(before) - len(after) == 4
    assert after.count("doe2020b") == 1
    text = merged_bib.decode("utf-8")
    for key in ("he2016deep", "beethovenL", "sparseZ", "doe2020b"):
        assert f"@comment{{{key}," in text
    # every byte of the removed entries is still in the file (only the entry type changed)
    for key in ("he2016deep", "beethovenL", "sparseZ"):
        record = next(r for r in read_bib(original, artifact_id="0" * 64).records if r.key == key)
        body = record.raw_text.split("{", 1)[1]
        assert body in text
    # the diff turns the inputs into the merged copy and migrates the citations
    parts = split_diff(written["changes.diff"])
    assert sorted(parts) == ["paper.tex", "refs.bib"]
    assert apply_diff(original, parts["refs.bib"]) == merged_bib
    tex = apply_diff((PROJECT / "paper.tex").read_bytes(), parts["paper.tex"]).decode("utf-8")
    assert "\\cite{he2016deep}" not in tex and "\\cite{HeZRS16}" in tex
    assert "git apply citeproof-out" in stderr


def test_merge_confirmed_only_comments_the_confirmed_member(tmp_path: Path) -> None:
    project = copy_project(PROJECT, tmp_path / "project", PATHS)
    done = run_cli(
        ["dedupe", "refs.bib", "paper.tex", "--merge", "confirmed"],
        cwd=project,
        env=isolated_env(tmp_path / "home"),
    )
    assert done.code == 0, done.stderr
    merged_bib = outputs(project / "citeproof-out")["refs.merged.bib"]
    removed = set(_keys((PROJECT / "refs.bib").read_bytes())) - set(_keys(merged_bib))
    assert removed == {"he2016deep"}


IDS_BIB = """@article{smith2020,
  author = {Smith, Ann and Jones, Bob},
  title = {A Study of Widgets},
  journaltitle = {Journal of Widgets},
  date = {2020},
  doi = {10.1234/widgets.2020.7}
}

@article{Smith20,
  author = {Ann Smith and Bob Jones},
  title = {A study of widgets},
  journaltitle = {J. Widgets},
  date = {2020},
  pages = {1--9},
  doi = {https://doi.org/10.1234/widgets.2020.7}
}
"""


def test_ids_alias_allows_a_merge_without_citation_data(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "refs.bib").write_text(IDS_BIB, encoding="utf-8", newline="\n")
    env = isolated_env(tmp_path / "home")
    refused = run_cli(["dedupe", "refs.bib", "--merge", "confirmed"], cwd=project, env=env)
    assert refused.code == 2
    assert "smith2020" in refused.stderr
    done = run_cli(["dedupe", "refs.bib", "--merge", "confirmed", "--ids-alias"], cwd=project, env=env)
    assert done.code == 0, done.stderr
    assert "the old keys stay usable through the 'ids' aliases" in done.stdout
    merged_bib = outputs(project / "citeproof-out")["refs.merged.bib"].decode("utf-8")
    assert "@comment{smith2020," in merged_bib
    assert "ids = {smith2020}" in merged_bib


def test_dry_run_writes_nothing(tmp_path: Path) -> None:
    project = copy_project(PROJECT, tmp_path / "project", PATHS)
    before = tree(project)
    done = run_cli(
        ["dedupe", "refs.bib", "paper.tex", "--merge", "probable", "--dry-run"],
        cwd=project,
        env=isolated_env(tmp_path / "home"),
    )
    assert done.code == 0, done.stderr
    assert "none written (--dry-run)" in done.stdout
    assert tree(project) == before


def test_bad_merge_class_and_missing_bibliography(tmp_path: Path) -> None:
    project = copy_project(PROJECT, tmp_path / "project", PATHS)
    env = isolated_env(tmp_path / "home")
    done = run_cli(["dedupe", "refs.bib", "--merge", "all"], cwd=project, env=env)
    assert done.code == 2
    assert "use 'confirmed' or 'probable'" in done.stderr
    # a .tex file alone brings in the bibliography it names
    done = run_cli(["dedupe", "paper.tex", "--dry-run"], cwd=project, env=env)
    assert done.code == 0, done.stdout + done.stderr
    assert "Using refs.bib, the bibliography of paper.tex." in done.stderr
    (project / "lone.tex").write_text("\\documentclass{article}\\begin{document}x\\end{document}\n")
    done = run_cli(["dedupe", "lone.tex"], cwd=project, env=env)
    assert done.code == 2
    assert "dedupe needs a .bib file" in done.stderr
