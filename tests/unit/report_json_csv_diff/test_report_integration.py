"""End to end: real pipeline reports through the JSON, CSV and diff writers.

* The ``verify_bib`` snapshot replayed with the ``stats`` command gives a full report (40
  references, verdicts, issues, duplicate groups, corrections and metrics). Its JSON export
  validates against the exported schema and every CSV file round-trips.
* The corrected ``.bib`` (every planned correction approved) and the ``.tex`` files migrated
  with the duplicate engine's key migration map are written as one diff, which ``patch -p1``
  (and ``git apply``) applies to a copy of the originals, reproducing the new bytes exactly.
"""

from __future__ import annotations

import csv
import io
import json
import shutil
import subprocess
import sys
from pathlib import Path

import jsonschema
import pytest

from citeproof.adapters.clock import FakeClock
from citeproof.config.models import CiteProofConfig, RunOptions
from citeproof.formats.latex.keymigrate import build_key_map, key_map_from_migration_map, migrate_tex
from citeproof.model.enums import ApprovalState, RunMode
from citeproof.model.manifest import Report
from citeproof.pipeline.orchestrator import RunOutcome, Runtime, run_pipeline
from citeproof.pipeline.stages.corrections import apply_corrections
from citeproof.pipeline.wiring import ReplayInput
from citeproof.report.csv_report import COLUMNS, csv_reports, read_csv
from citeproof.report.diff import FileChange, diff_report
from citeproof.report.json_report import duplicates_json, evidence_json, json_report, json_schema
from tests.golden.verify_bib.scenario import AS_OF, BIB, GOLDEN_DIR, START, load_bundle
from tests.integration.style_compare.helpers import pipeline

pytestmark = [pytest.mark.integration, pytest.mark.slow]

ROOT = Path(__file__).resolve().parents[3]
DEDUPE_PROJECT = ROOT / "tests" / "golden" / "dedupe" / "project"
KEYMIGRATE = ROOT / "tests" / "fixtures" / "keymigrate"


@pytest.fixture(scope="module")
def outcome() -> RunOutcome:
    bundle = load_bundle()
    options = RunOptions(
        command="stats",
        mode=RunMode.REPLAY,
        snapshot=bundle.manifest.snapshot_id,
        strict_replay=True,
        as_of=AS_OF,
        dry_run=True,
    )
    clock = FakeClock(START)
    runtime = Runtime(
        clock=clock,
        sleeper=clock,
        project_root=str(GOLDEN_DIR),
        replay=ReplayInput(manifest=bundle.manifest, source=bundle),
    )
    return run_pipeline((BIB,), config=CiteProofConfig(), options=options, runtime=runtime)


@pytest.fixture(scope="module")
def report(outcome: RunOutcome) -> Report:
    return Report(
        manifest=outcome.report.manifest.model_copy(update={"host": "build-host-3"}),
        result=outcome.report.result,
        rules=outcome.report.rules,
    )


class TestFullReport:
    def test_json_has_no_host_and_validates(self, report: Report) -> None:
        data = json_report(report)
        assert b'"host"' not in data and b"build-host-3" not in data
        validator = jsonschema.Draft202012Validator(json_schema("citeproof-report.schema.json"))
        assert list(validator.iter_errors(json.loads(data))) == []
        assert json_report(report) == data

    def test_csv_round_trips(self, report: Report) -> None:
        tables = csv_reports(report)
        for name, data in tables.items():
            rows = list(csv.reader(io.StringIO(data.decode("utf-8"), newline="")))
            buf = io.StringIO(newline="")
            csv.writer(buf, lineterminator="\r\n").writerows(rows)
            assert buf.getvalue().encode("utf-8") == data, name
            table = read_csv(data)
            assert table.columns == COLUMNS[name]
            assert table.comment("config_hash") == report.manifest.config_hash
            assert table.comment("snapshot_id") == report.manifest.snapshot_id
        result = report.result
        refs = read_csv(tables["references.csv"]).dicts()
        assert len(refs) == len(result.records) == 40
        assert {r["key"]: r["verdict"] for r in refs}["fabricated2019doi"] == "LIKELY_FABRICATED"
        assert {r["key"]: r["retraction_status"] for r in refs}["wakefield1998"] == "retracted"
        assert len(read_csv(tables["issues.csv"]).rows) == len(result.issues)
        assert len(read_csv(tables["metrics.csv"]).rows) == len(result.metrics) > 0
        breakdown = read_csv(tables["metrics_breakdown.csv"]).rows
        assert len(breakdown) == sum(len(m.breakdown) for m in result.metrics)
        members = read_csv(tables["duplicates.csv"]).rows
        assert len(members) == sum(len(g.members) for g in result.duplicate_groups) > 0
        assert len(read_csv(tables["related.csv"]).rows) == len(result.related_links)

    def test_companion_exports(self, outcome: RunOutcome, report: Report) -> None:
        dup = json.loads(duplicates_json(report))
        assert len(dup["duplicate_groups"]) == len(report.result.duplicate_groups)
        ev = json.loads(evidence_json(report.manifest, outcome.evidence))
        assert ev["evidence"] and all("retrieved_at" not in e for e in ev["evidence"])
        assert any(e.get("sanitized_url") for e in ev["evidence"])


PATCH = shutil.which("patch")
GIT = shutil.which("git")
# GNU patch on Windows translates line endings unless told not to, so the hunks of a CRLF
# file would no longer match; --binary keeps every byte as it is.
PATCH_BINARY = ["--binary"] if sys.platform == "win32" else []
# Git for Windows sets core.autocrlf, and git apply then rewrites the patched files with CRLF
# line endings; the diff must reproduce the corrected bytes exactly.
GIT_APPLY = [str(GIT), "-c", "core.autocrlf=false", "apply"]


def _project(tmp: Path, files: dict[str, bytes]) -> Path:
    tmp.mkdir(parents=True, exist_ok=True)
    for rel, data in files.items():
        target = tmp / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return tmp


@pytest.fixture(scope="module")
def changes(outcome: RunOutcome, tmp_path_factory: pytest.TempPathFactory) -> list[FileChange]:
    # corrected .bib: every planned correction approved
    original_bib = (GOLDEN_DIR / BIB).read_bytes()
    (artifact,) = [a for a in outcome.manifest.inputs if a.path == BIB]
    approved = [c.model_copy(update={"state": ApprovalState.APPROVED}) for c in outcome.result.corrections]
    corrected = apply_corrections(original_bib, approved, artifact_id=artifact.artifact_id, path=BIB).data
    assert corrected != original_bib

    # migrated .tex: the duplicate engine's migration map applied to the manuscript
    work = tmp_path_factory.mktemp("dedupe")
    for name in ("paper.tex", "refs.bib"):
        shutil.copy(DEDUPE_PROJECT / name, work / name)
    dedupe = pipeline(work, ("paper.tex", "refs.bib"), command="dedupe")
    mmap = dedupe.result.key_migration_map
    assert mmap is not None and mmap.migrations
    paper = (DEDUPE_PROJECT / "paper.tex").read_bytes()
    migrated = migrate_tex(paper, key_map_from_migration_map(mmap), path="tex/paper.tex")
    assert migrated.changed

    sample = (KEYMIGRATE / "sample.tex").read_bytes()
    key_map = build_key_map(json.loads((KEYMIGRATE / "map.json").read_text(encoding="utf-8")))
    sample_migrated = migrate_tex(sample, key_map, path="tex/sample.tex")

    return [
        FileChange("refs.bib", original_bib, corrected),
        FileChange("tex/paper.tex", paper, migrated.migrated),
        FileChange("tex/sample.tex", sample, sample_migrated.migrated),
        FileChange("odd dir/no newline.bib", b"@misc{a,\n title={x}}", b"@misc{a,\n title={y}}"),
        FileChange(
            "crlf.bib", b"@misc{a,\r\n title={Caf\xe9}\r\n}\r\n", b"@misc{a,\r\n title={Caf\xe9s}\r\n}\r\n"
        ),
        FileChange("unchanged.bib", b"@misc{u}\n", b"@misc{u}\n"),
    ]


@pytest.mark.skipif(PATCH is None, reason="the patch program is not installed")
def test_patch_reproduces_the_corrected_and_migrated_files(
    changes: list[FileChange], report: Report, tmp_path: Path
) -> None:
    diff = diff_report(changes, report.manifest)
    assert diff.startswith(b"# citeproof unified diff\n")
    project = _project(tmp_path / "project", {c.path: c.before for c in changes})
    (tmp_path / "fix.diff").write_bytes(diff)
    proc = subprocess.run(
        [
            str(PATCH),
            *PATCH_BINARY,
            "-p1",
            "--batch",
            "--forward",
            "--no-backup-if-mismatch",
            "-i",
            str(tmp_path / "fix.diff"),
        ],
        cwd=project,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout.decode() + proc.stderr.decode()
    for c in changes:
        assert (project / c.path).read_bytes() == c.after, c.path
    leftovers = sorted(p.name for p in project.rglob("*") if p.suffix in (".orig", ".rej"))
    assert leftovers == []


@pytest.mark.skipif(PATCH is None, reason="the patch program is not installed")
def test_patch_dry_run_applies_each_file_diff_cleanly(changes: list[FileChange], tmp_path: Path) -> None:
    project = _project(tmp_path / "project", {c.path: c.before for c in changes})
    for c in changes:
        if not c.changed:
            continue
        diff = diff_report([c])
        proc = subprocess.run(
            [str(PATCH), *PATCH_BINARY, "-p1", "--dry-run", "--batch"],
            input=diff,
            cwd=project,
            capture_output=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stdout.decode()


@pytest.mark.skipif(GIT is None, reason="git is not installed")
def test_git_apply_reproduces_the_files(changes: list[FileChange], report: Report, tmp_path: Path) -> None:
    project = _project(tmp_path / "project", {c.path: c.before for c in changes})
    (tmp_path / "fix.diff").write_bytes(diff_report(changes, report.manifest))
    proc = subprocess.run(
        [*GIT_APPLY, "--unsafe-paths", "--whitespace=nowarn", str(tmp_path / "fix.diff")],
        cwd=project,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr.decode()
    for c in changes:
        assert (project / c.path).read_bytes() == c.after, c.path
