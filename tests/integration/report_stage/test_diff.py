"""The ``diff`` output: corrected ``.bib`` copies and the proposed ``.tex`` key migration, as one
unified diff that ``patch -p1`` and ``git apply`` accept."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest

from citeproof.config.models import CiteProofConfig, RunOptions
from citeproof.core.rules.checks import builtin_registry
from citeproof.formats.latex.keymigrate import migrate_tex
from citeproof.pipeline.context import RunContext
from citeproof.pipeline.orchestrator import RunOutcome
from citeproof.pipeline.stages import report as report_stage
from citeproof.pipeline.stages.report import DIFF_FILE, ReportIn, file_changes, migrated_keys
from citeproof.pipeline.wiring import load_relevance_table
from citeproof.plugins import PluginSet
from tests.golden.verify_bib import scenario as verify_bib
from tests.integration.report_stage.helpers import DEDUPE, dedupe_check, verify_check

pytestmark = pytest.mark.integration

needs_patch = pytest.mark.skipif(shutil.which("patch") is None, reason="needs the patch program")
needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


def _ctx() -> RunContext:
    return RunContext(
        config=CiteProofConfig(),
        options=RunOptions(command="check"),
        as_of_date="2026-12-11",
        checks=builtin_registry(),
        plugins=PluginSet(),
        relevance=load_relevance_table(),
    )


def _sources(outcome: RunOutcome, root: Path) -> dict[str, bytes]:
    return {a.artifact_id: (root / a.path).read_bytes() for a in outcome.manifest.inputs}


@pytest.fixture(scope="module")
def verified() -> RunOutcome:
    return verify_check(("bib-corrected", "diff"))


def _apply(tool: list[str], diff: bytes, workdir: Path) -> None:
    subprocess.run(tool, input=diff, cwd=workdir, check=True, capture_output=True, timeout=60)


# --------------------------------------------------------------------------- corrected .bib
def test_diff_covers_the_corrected_bib(verified: RunOutcome) -> None:
    original = (verify_bib.GOLDEN_DIR / verify_bib.BIB).read_bytes()
    corrected = verified.outputs["refs.corrected.bib"]
    assert corrected != original, "the 40-entry project has autofix corrections"
    diff = verified.outputs[DIFF_FILE]
    assert diff.startswith(b"# citeproof unified diff\n")
    assert b"--- a/refs.bib\n+++ b/refs.bib\n" in diff


@needs_patch
def test_diff_applies_with_patch(verified: RunOutcome, tmp_path: Path) -> None:
    shutil.copy(verify_bib.GOLDEN_DIR / verify_bib.BIB, tmp_path / "refs.bib")
    _apply(["patch", "-p1", "--batch", "--silent"], verified.outputs[DIFF_FILE], tmp_path)
    assert (tmp_path / "refs.bib").read_bytes() == verified.outputs["refs.corrected.bib"]


@needs_git
def test_diff_applies_with_git_apply(verified: RunOutcome, tmp_path: Path) -> None:
    shutil.copy(verify_bib.GOLDEN_DIR / verify_bib.BIB, tmp_path / "refs.bib")
    # Git for Windows sets core.autocrlf, which would rewrite the patched file with CRLF endings.
    _apply(
        ["git", "-c", "core.autocrlf=false", "apply", "--unsafe-paths", "-p1", "-"],
        verified.outputs[DIFF_FILE],
        tmp_path,
    )
    assert (tmp_path / "refs.bib").read_bytes() == verified.outputs["refs.corrected.bib"]


def test_corrected_copy_without_autofix_writes_approved_corrections_only(verified: RunOutcome) -> None:
    sources = _sources(verified, verify_bib.GOLDEN_DIR)
    out = report_stage.run(
        _ctx(), ReportIn(verified.report, ("bib-corrected", "diff"), sources=sources, approve_autofix=False)
    ).outputs
    # Nothing is approved in this run: the copy is the input and the diff has no file section.
    assert out["refs.corrected.bib"] == (verify_bib.GOLDEN_DIR / verify_bib.BIB).read_bytes()
    assert b"\n--- a/" not in out[DIFF_FILE]


def test_the_input_file_is_never_written(verified: RunOutcome) -> None:
    bib = next(a for a in verified.manifest.inputs if a.path == verify_bib.BIB)
    data = (verify_bib.GOLDEN_DIR / verify_bib.BIB).read_bytes()
    assert hashlib.sha256(data).hexdigest() == bib.artifact_id


# --------------------------------------------------------------------------- .tex key migration
def test_diff_migrates_confirmed_keys_in_the_manuscript(tmp_path: Path) -> None:
    out = dedupe_check(tmp_path / "p", ("diff", "migration-map"))
    mmap = out.result.key_migration_map
    assert mmap is not None
    assert {m.from_key: m.cls.value for m in mmap.migrations}["he2016deep"] == "confirmed"
    diff = out.outputs[DIFF_FILE]
    assert b"--- a/paper.tex\n+++ b/paper.tex\n" in diff
    assert b"-ResNets \\cite{he2016deep} and" in diff
    assert b"+ResNets \\cite{HeZRS16} and" in diff
    assert out.outputs["migration-map.json"]


@needs_patch
def test_tex_diff_applies_and_matches_the_key_migration(tmp_path: Path) -> None:
    root = tmp_path / "p"
    out = dedupe_check(root, ("diff",))
    work = tmp_path / "apply"
    work.mkdir()
    shutil.copy(DEDUPE / "paper.tex", work / "paper.tex")
    shutil.copy(DEDUPE / "refs.bib", work / "refs.bib")
    _apply(["patch", "-p1", "--batch", "--silent"], out.outputs[DIFF_FILE], work)
    key_map = migrated_keys(out.report)
    assert key_map is not None
    expected = migrate_tex((DEDUPE / "paper.tex").read_bytes(), key_map, path="paper.tex").migrated
    assert (work / "paper.tex").read_bytes() == expected
    # Only the citation key changed; every other byte of the manuscript is kept.
    assert (
        expected.replace(b"\\cite{HeZRS16} and", b"\\cite{he2016deep} and", 1)
        == (DEDUPE / "paper.tex").read_bytes()
    )


def test_probable_duplicates_are_migrated_only_on_request(tmp_path: Path) -> None:
    root = tmp_path / "p"
    tex = (
        (DEDUPE / "paper.tex")
        .read_bytes()
        .replace(b"\\bibliographystyle", b"Also \\cite{beethovenL}.\n\\bibliographystyle")
    )
    out = dedupe_check(root, ("diff",), tex=tex)
    mmap = out.result.key_migration_map
    assert mmap is not None
    assert {(m.from_key, m.to_key, m.cls.value) for m in mmap.migrations} >= {
        ("beethovenL", "vanbeethoven", "probable"),
        ("he2016deep", "HeZRS16", "confirmed"),
    }
    default = out.outputs[DIFF_FILE]
    assert b"+ResNets \\cite{HeZRS16} and" in default
    assert b"\n Also \\cite{beethovenL}.\n" in default, "probable: left as it is (context line)"

    sources = _sources(out, root)
    changes = {c.path: c for c in file_changes(out.report, sources, merge_probable=True)}
    assert b"Also \\cite{vanbeethoven}." in changes["paper.tex"].after
    merged = report_stage.run(_ctx(), ReportIn(out.report, ("diff",), sources=sources, merge_probable=True))
    assert b"+Also \\cite{vanbeethoven}.\n" in merged.outputs[DIFF_FILE]


def test_merge_probable_configuration_reaches_the_diff(tmp_path: Path) -> None:
    tex = (
        (DEDUPE / "paper.tex")
        .read_bytes()
        .replace(b"\\bibliographystyle", b"Also \\cite{beethovenL}.\n\\bibliographystyle")
    )
    out = dedupe_check(tmp_path / "p", ("diff", "migration-map"), tex=tex, merge_probable=True)
    assert b"+Also \\cite{vanbeethoven}.\n" in out.outputs[DIFF_FILE]
    assert b'"snapshot_id":"' in out.outputs["migration-map.json"]


def test_no_migration_map_means_no_tex_change(verified: RunOutcome) -> None:
    sources = _sources(verified, verify_bib.GOLDEN_DIR)
    assert [c.path for c in file_changes(verified.report, sources)] == ["refs.bib"]
