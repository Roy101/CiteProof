"""CiteProof reads the converted ``.bbl`` files through its CLI (offline, fresh process).

Every reference becomes one record under its ``P<n>_R<m>`` key, and the share of titles
extracted at HIGH confidence (reported with suite X) is computed from the JSON report."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from citeproof_bench.external.badalova_mayr import GOLD_FILE, load_gold, title_confidence

DATA = Path(__file__).resolve().parents[2] / "data" / "external" / "badalova-mayr"
CITEPROOF = Path(sys.executable).with_name("citeproof")


@pytest.mark.skipif(not CITEPROOF.is_file(), reason="the citeproof console script is not installed")
def test_offline_check_reads_every_reference(tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    for name in ("P1.bbl", "P2.bbl", "P3.bbl"):
        (work / name).write_bytes((DATA / name).read_bytes())
    env = {k: v for k, v in os.environ.items() if not k.startswith("CITEPROOF_")}
    env["XDG_CACHE_HOME"] = str(tmp_path / "cache")
    env["XDG_DATA_HOME"] = str(tmp_path / "data")
    env["XDG_CONFIG_HOME"] = str(tmp_path / "config")
    proc = subprocess.run(  # noqa: S603 - fixed arguments
        [
            str(CITEPROOF),
            "check",
            "P1.bbl",
            "P2.bbl",
            "P3.bbl",
            "--offline",
            "--no-store",
            "--as-of",
            "2026-12-15",
            "--project-root",
            ".",
            "--out",
            "out",
            "--format",
            "json",
        ],
        cwd=work,
        env=env,
        capture_output=True,
        check=False,
        timeout=300,
    )
    assert proc.returncode == 0, proc.stderr.decode()
    report = json.loads((work / "out" / "report.json").read_bytes())
    gold = load_gold((DATA / GOLD_FILE).read_bytes())
    keys = sorted(r["key"] for r in report["result"]["records"])
    assert keys == sorted(g.key for g in gold)
    summary = title_confidence(report, [g.key for g in gold])
    assert summary.denominator == 104
    assert 0 < summary.numerator <= 104
