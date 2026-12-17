"""End to end through the real ``citeproof`` command line, without contacting any registry.

The partition is recorded with ``--offline`` (every lookup becomes a recorded offline miss),
which exercises recording, export, redaction, fault derivation, the strict replays and the
release manifest exactly as a live recording does.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import typer
from citeproof_bench import snapshots as snap
from typer.testing import CliRunner

from citeproof.snapshot.bundle import read_bundle

PARTITION = "SYN-dev-003.bib"
AS_OF = "2026-12-15"

pytestmark = pytest.mark.skipif(
    not (snap.CORPUS_DIR / "gold" / "cases.jsonl").is_file(), reason="the corpus has not been built"
)


def _app() -> typer.Typer:
    app = typer.Typer()
    snap.register(app)
    return app


def _citeproof() -> str:
    try:
        return snap.default_citeproof()
    except FileNotFoundError:  # pragma: no cover - depends on the install
        pytest.skip("citeproof is not installed")


@pytest.fixture(scope="module")
def deposit(tmp_path_factory: pytest.TempPathFactory) -> snap.Deposit:
    root = tmp_path_factory.mktemp("bench-deposit") / "snapshots-v1"
    dep = snap.Deposit(root)
    part = {p.partition_id: p for p in snap.plan_partitions(snap.CORPUS_DIR, snap.EXTERNAL_DIR, None)}[
        PARTITION
    ]
    outcome = snap.record_partition(
        part,
        snap.PROFILES["public"],
        deposit=dep,
        work=root.parent / "work",
        as_of=AS_OF,
        binary=_citeproof(),
        corpus_dir=snap.CORPUS_DIR,
        external_dir=snap.EXTERNAL_DIR,
        pdf_dir=None,
        extra_args=("--offline",),
    )
    assert outcome.status == "recorded", outcome
    return dep


def test_record_writes_bundle_log_and_runs(deposit: snap.Deposit) -> None:
    rows = snap.latest_rows(deposit.record_log("public"))
    row = rows[PARTITION]
    assert row["status"] == "recorded" and row["exit_code"] == 0
    assert row["settings"] == list(snap.PUBLIC_TRACK_SETTINGS)
    bundle_path = deposit.root / row["bundle"]
    bundle = read_bundle(bundle_path)
    assert bundle.snapshot_id == row["snapshot_id"]
    assert snap._sha256_file(bundle_path) == row["bundle_sha256"]
    assert row["entries"] == len(bundle.manifest.entries) > 0
    # offline: every lookup is a recorded miss, counted per provider and never as not_found
    for slot in row["providers"].values():
        assert slot["found"] == slot["not_found"] == 0
    assert (deposit.run_dir("public", PARTITION) / "report.json.gz").is_file()
    report = snap.read_json_gz(deposit.run_dir("public", PARTITION) / "report.json.gz")
    assert report["manifest"]["result_hash"] == row["result_hash"]
    timing = snap._read_jsonl(deposit.timing_log("public"))
    assert timing[-1]["partition_id"] == PARTITION and "seconds" in timing[-1]
    # the run folder is cleaned up; only the store stays
    assert not (deposit.root.parent / "work" / "public" / "runs" / PARTITION).exists()


def test_strict_replay_reproduces_the_recorded_hash(deposit: snap.Deposit, tmp_path: Path) -> None:
    row = snap.latest_rows(deposit.record_log("public"))[PARTITION]
    part = {p.partition_id: p for p in snap.plan_partitions(snap.CORPUS_DIR, snap.EXTERNAL_DIR, None)}[
        PARTITION
    ]
    out = snap.replay_partition(
        part,
        deposit.root / row["bundle"],
        settings=snap.PUBLIC_TRACK_SETTINGS,
        as_of=AS_OF,
        binary=_citeproof(),
        corpus_dir=snap.CORPUS_DIR,
        external_dir=snap.EXTERNAL_DIR,
        pdf_dir=None,
        strict=True,
        scratch=tmp_path,
    )
    assert out.exit_code == 0, out.detail
    assert out.result_hash == row["result_hash"]
    assert out.missing == ()
    # a replay under another configuration that plans other lookups is not reproducible
    other = snap.replay_partition(
        part,
        deposit.root / row["bundle"],
        settings=(*snap.PUBLIC_TRACK_SETTINGS[:-1],),
        as_of=AS_OF,
        binary=_citeproof(),
        corpus_dir=snap.CORPUS_DIR,
        external_dir=snap.EXTERNAL_DIR,
        pdf_dir=None,
        strict=False,
        scratch=tmp_path,
    )
    assert other.result_hash != row["result_hash"]


def test_cli_redact_derive_release(deposit: snap.Deposit) -> None:
    runner = CliRunner()
    app = _app()
    res = runner.invoke(app, ["redact", "--deposit", str(deposit.root), "--jobs", "1"])
    assert res.exit_code == 0, res.output
    red = snap.latest_rows(deposit.redact_log("public"))[PARTITION]
    assert red["status"] == "redacted" and red["projection_equal"] is True
    assert red["exchanges_changed"] == 0  # offline misses carry no bodies
    assert (deposit.root / red["bundle"]).is_file()

    res = runner.invoke(
        app, ["derive", "--deposit", str(deposit.root), "--fault", "crossref:timeout", "--jobs", "1"]
    )
    assert res.exit_code == 0, res.output
    log = snap.latest_rows(deposit.derived("public/crossref-timeout") / "derive-log.jsonl")
    row = log[PARTITION]
    assert row["status"] == "ok" and row["not_in_snapshot"] == 0
    assert row["faulted_exchanges"] > 0
    derived = read_bundle(deposit.root / row["bundle"])
    assert any(
        ex.provider == "crossref" and ex.transport_error is not None and ex.transport_error.value == "timeout"
        for ex in derived.exchanges.values()
    )

    res = runner.invoke(app, ["derive", "--deposit", str(deposit.root), "--fault", "crossref:nonsense"])
    assert res.exit_code == snap.EXIT_USAGE

    res = runner.invoke(app, ["release", "--deposit", str(deposit.root), "--jobs", "2"])
    assert res.exit_code == 0, res.output
    release = json.loads(deposit.release.read_bytes())
    assert deposit.release.read_bytes().endswith(b"\n")
    entry = release["recordings"]["public"]["partitions"][PARTITION]
    assert entry["verification"] == {"published_strict_replay": True, "recorded_strict_replay": True}
    assert (
        entry["recorded"]["result_hash"]
        == snap.latest_rows(deposit.record_log("public"))[PARTITION]["result_hash"]
    )
    assert list(entry["reference_result_hash"].values()) == [red["result_hash"]]
    derived_entry = release["derived"]["public"]["crossref-timeout"]
    assert derived_entry["complete"] == derived_entry["total"] == 1
    assert derived_entry["partitions"][PARTITION]["bundle_sha256"] == row["bundle_sha256"]
    assert derived_entry["partitions"][PARTITION]["seed"] == snap.DEFAULT_FAULT_SEED
    assert release["as_of_date"] == AS_OF
    assert release["split_salt"] == "citeproof-bench/split/v1"
    assert set(release["gold_files"]) >= {"cases.jsonl", "references.jsonl"}
    sums = json.loads((deposit.root / "SHA256SUMS.json").read_bytes())
    assert "release.json" in sums["files"]
    assert sums["files"][red["bundle"]]["sha256"] == red["bundle_sha256"]
    assert (deposit.root / "availability.md").read_text().startswith("## public (1 partitions)")


def test_release_detects_a_tampered_bundle(deposit: snap.Deposit, tmp_path: Path) -> None:
    copy = tmp_path / "copy" / "snapshots-v1"
    shutil.copytree(deposit.root, copy)
    dep = snap.Deposit(copy)
    row = snap.latest_rows(dep.record_log("public"))[PARTITION]
    path = copy / row["bundle"]
    data = bytearray(path.read_bytes())
    data[len(data) // 2] ^= 0xFF
    path.write_bytes(bytes(data))
    res = CliRunner().invoke(
        _app(), ["release", "--deposit", str(copy), "--profile", "public", "--jobs", "2"]
    )
    assert res.exit_code == snap.EXIT_SNAPSHOT, (res.output, res.exc_info)


def test_record_refuses_without_live(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    runner = CliRunner()
    monkeypatch.delenv(snap.LIVE_ENV, raising=False)
    res = runner.invoke(_app(), ["record", "--live", "--as-of", AS_OF, "--deposit", str(tmp_path)])
    assert res.exit_code == snap.EXIT_USAGE
    monkeypatch.setenv(snap.LIVE_ENV, "1")
    res = runner.invoke(_app(), ["record", "--as-of", AS_OF, "--deposit", str(tmp_path)])
    assert res.exit_code == snap.EXIT_USAGE
    res = runner.invoke(_app(), ["record", "--live", "--as-of", "15.12.2026", "--deposit", str(tmp_path)])
    assert res.exit_code == snap.EXIT_USAGE
    assert not any(tmp_path.iterdir())


def test_record_refuses_a_second_freeze_date(deposit: snap.Deposit, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(snap.LIVE_ENV, "1")
    res = CliRunner().invoke(
        _app(),
        [
            "record",
            "--live",
            "--as-of",
            "2027-01-01",
            "--deposit",
            str(deposit.root),
            "--partition",
            PARTITION,
        ],
    )
    assert res.exit_code == snap.EXIT_USAGE
    assert "2026-12-15" in res.output


def test_process_env_is_minimal(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CITEPROOF_CONTACT_EMAIL", "someone@example.org")
    monkeypatch.setenv("SOME_SECRET", "x")
    env = snap.process_env(tmp_path, passthrough=False)
    assert "CITEPROOF_CONTACT_EMAIL" not in env and "SOME_SECRET" not in env
    assert env["XDG_CONFIG_HOME"] == str(tmp_path / "config")
    env = snap.process_env(tmp_path, passthrough=True)
    assert env["CITEPROOF_CONTACT_EMAIL"] == "someone@example.org"
    assert "SOME_SECRET" not in env
    monkeypatch.delenv("CITEPROOF_CONTACT_EMAIL")
    assert "CITEPROOF_CONTACT_EMAIL" not in snap.process_env(tmp_path, passthrough=True)


@pytest.mark.parametrize(
    ("code", "stderr", "status"),
    [
        (70, "error: internal error: ValueError: boom", "internal_error"),
        (70, "error: the replay differs", "self_check_failed"),
        (3, "error: input refs.bib does not exist", "failed"),
    ],
)
def test_record_statuses_from_the_exit_code(tmp_path: Path, code: int, stderr: str, status: str) -> None:
    fake = tmp_path / "fake-citeproof"
    fake.write_text(f"#!/bin/sh\necho '{stderr}' >&2\nexit {code}\n")
    fake.chmod(0o755)
    dep = snap.Deposit(tmp_path / "dep")
    part = {p.partition_id: p for p in snap.plan_partitions(snap.CORPUS_DIR, snap.EXTERNAL_DIR, None)}[
        PARTITION
    ]
    out = snap.record_partition(
        part,
        snap.PROFILES["public"],
        deposit=dep,
        work=tmp_path / "work",
        as_of=AS_OF,
        binary=str(fake),
        corpus_dir=snap.CORPUS_DIR,
        external_dir=snap.EXTERNAL_DIR,
        pdf_dir=None,
    )
    assert out.status == status and out.exit_code == code
    row = snap.latest_rows(dep.record_log("public"))[PARTITION]
    assert row["status"] == status and row["detail"] == stderr
    assert not dep.recorded_bundle("public", PARTITION).exists()
