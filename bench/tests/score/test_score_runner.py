"""Runner helpers: release lookups, isolated environments, export hashes and timing."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from citeproof_bench.runner import Release, _env, _run, export_hashes, timing_stats
from citeproof_bench.variants import DEFAULT, Variant


def _release(tmp_path: Path) -> Release:
    doc = {
        "as_of_date": "2026-12-15",
        "recordings": {
            "public": {
                "settings": ["providers.pubmed.enabled=false"],
                "partitions": {
                    "R-test-001.bib": {
                        "published": {"bundle": "pub/a.cpsnap", "snapshot_id": "s1"},
                        "recorded": {"bundle": "rec/a.cpsnap", "snapshot_id": "s0", "result_hash": "h0"},
                        "reference_result_hash": {"env1": "h1"},
                    }
                },
            }
        },
        "derived": {
            "public": {
                "crossref-timeout": {
                    "partitions": {"R-test-001.bib": {"bundle": "d/a.cpsnap", "snapshot_id": "s2"}}
                }
            }
        },
    }
    (tmp_path / "release.json").write_text(json.dumps(doc))
    return Release.open(tmp_path)


def test_release_lookups(tmp_path: Path) -> None:
    rel = _release(tmp_path)
    assert rel.as_of == "2026-12-15"
    assert rel.settings("public") == ("providers.pubmed.enabled=false",)
    assert rel.bundle(DEFAULT, "R-test-001.bib") == (tmp_path / "pub/a.cpsnap", "s1")
    assert rel.bundle(Variant(name="x", derived="crossref-timeout"), "R-test-001.bib") == (
        tmp_path / "d/a.cpsnap",
        "s2",
    )
    assert rel.bundle(DEFAULT, "missing") is None
    assert rel.recorded_bundle("R-test-001.bib") == (tmp_path / "rec/a.cpsnap", "s0", "h0")
    assert rel.reference_hash("R-test-001.bib", "env1") == "h1"
    assert rel.reference_hash("R-test-001.bib", "other") is None
    assert rel.derived_sets() == ["crossref-timeout"]
    assert len(rel.sha256) == 64


def test_isolated_environment(tmp_path: Path) -> None:
    env = _env(tmp_path, "0")
    assert env["PYTHONHASHSEED"] == "0"
    assert env["XDG_CACHE_HOME"] == str(tmp_path / "cache") and (tmp_path / "cache").is_dir()
    assert "PYTHONHASHSEED" not in _env(tmp_path, "unset")


def test_run_measures_child(tmp_path: Path) -> None:
    res = _run([sys.executable, "-c", "print('ok')"], {"PATH": "/usr/bin:/bin"}, tmp_path)
    assert res.returncode == 0 and res.stdout.strip() == "ok"
    assert res.wall_ns > 0 and res.cpu_ns >= 0


def test_export_hashes_ignore_volatile_manifest_fields(tmp_path: Path) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    for d, t in ((a, "t1"), (b, "t2")):
        d.mkdir()
        (d / "report.json").write_text(
            json.dumps({"manifest": {"started_at": t, "finished_at": t, "result_hash": "h"}})
        )
        (d / "report.sarif").write_text("{}")
        (d / "refs.csv").write_text("x\n")
    ha, hb = export_hashes(a), export_hashes(b)
    assert ha == hb and ha["json"] and ha["bib_corrected"] is None
    (b / "refs.csv").write_text("y\n")
    assert export_hashes(b)["csv"] != ha["csv"]


def test_timing_stats() -> None:
    assert timing_stats([]) == {"median_s": None, "p95_s": None}
    s = timing_stats([1_000_000_000, 3_000_000_000, 2_000_000_000])
    assert s == {"median_s": 2.0, "p95_s": 3.0}


def test_sbmv_variant_only_accepts_crossref_candidates() -> None:
    from types import SimpleNamespace

    from citeproof_bench.variants import _sbmv_crossref

    other = SimpleNamespace(provider_record=SimpleNamespace(provider="openalex"))
    assert _sbmv_crossref(None, None, other, None) is False
