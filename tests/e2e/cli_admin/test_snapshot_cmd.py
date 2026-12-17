"""``citeproof snapshot export | import | list | show``: a byte-identical export/import round trip
through the command line, verified imports, and replays from an imported snapshot."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest

from tests.e2e.cli_admin.helpers import AS_OF, checked_project, invoke, isolated_env
from tests.e2e.cli_core.helpers import run_cli, write_project

pytestmark = pytest.mark.e2e


def _snapshot_id(project: Path) -> str:
    report = json.loads((project / "citeproof-out" / "report.json").read_text(encoding="utf-8"))
    return str(report["manifest"]["snapshot_id"])


def test_export_import_round_trip_is_byte_identical(tmp_path: Path) -> None:
    """Acceptance: export -> import into another user store -> export gives the same bytes."""
    first = isolated_env(tmp_path / "home1")
    second = isolated_env(tmp_path / "home2")
    project = write_project(tmp_path / "paper")
    run = run_cli(
        [
            "check",
            "refs.bib",
            "main.tex",
            "--offline",
            "--fail-on",
            "off",
            "--as-of",
            AS_OF,
            "--format",
            "json",
        ],
        cwd=project,
        env=first,
    )
    assert run.code == 0, run.stderr
    sid = _snapshot_id(project)

    a = run_cli(
        ["snapshot", "export", sid[:10], "--output", str(tmp_path / "a.cpsnap")], cwd=project, env=first
    )
    assert a.code == 0, a.stderr
    assert f"Exported snapshot {sid[:16]}" in a.stdout
    imported = run_cli(["snapshot", "import", str(tmp_path / "a.cpsnap")], cwd=tmp_path, env=second)
    assert imported.code == 0, imported.stderr
    assert f"Imported snapshot {sid[:16]}" in imported.stdout
    b = run_cli(["snapshot", "export", sid, "-o", str(tmp_path / "b.cpsnap")], cwd=tmp_path, env=second)
    assert b.code == 0, b.stderr
    assert (tmp_path / "a.cpsnap").read_bytes() == (tmp_path / "b.cpsnap").read_bytes()
    # exporting twice from the same store gives the same bytes as well
    c = run_cli(["snapshot", "export", sid, "-o", str(tmp_path / "c.cpsnap")], cwd=project, env=first)
    assert c.code == 0
    assert (tmp_path / "c.cpsnap").read_bytes() == (tmp_path / "a.cpsnap").read_bytes()

    # the imported snapshot replays the run in the second store, with the same result
    replay = run_cli(
        [
            "replay",
            sid[:12],
            "refs.bib",
            "main.tex",
            "--strict",
            "--fail-on",
            "off",
            "--format",
            "json",
            "--out",
            str(tmp_path / "replayed"),
        ],
        cwd=project,
        env=second,
    )
    assert replay.code == 0, replay.stderr
    original = json.loads((project / "citeproof-out" / "report.json").read_text(encoding="utf-8"))
    again = json.loads((tmp_path / "replayed" / "report.json").read_text(encoding="utf-8"))
    assert again["manifest"]["result_hash"] == original["manifest"]["result_hash"]


def test_list_and_show(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = isolated_env(tmp_path / "home")
    empty = invoke(["snapshot", "list"], env)
    assert empty.exit_code == 0 and "No snapshots yet" in empty.stdout
    project = checked_project(tmp_path / "p", env)
    sid = _snapshot_id(project)
    listing = invoke(["snapshot", "list"], env)
    assert listing.exit_code == 0, listing.output
    assert listing.stdout.splitlines()[0].split()[:3] == ["SNAPSHOT", "AS", "OF"]
    assert sid[:16] in listing.stdout and AS_OF in listing.stdout
    shown = invoke(["snapshot", "show", sid[:8]], env)
    assert shown.exit_code == 0, shown.output
    assert f"Snapshot {sid}" in shown.stdout and f"as of    {AS_OF}" in shown.stdout
    as_json = invoke(["snapshot", "show", sid, "--json"], env)
    manifest = json.loads(as_json.stdout)
    assert manifest["snapshot_id"] == sid and manifest["as_of_date"] == AS_OF
    monkeypatch.chdir(tmp_path)
    exported = invoke(["snapshot", "export", sid[:8]], env)
    assert exported.exit_code == 0, exported.output
    bundle = tmp_path / f"{sid[:16]}.cpsnap"
    assert bundle.is_file()
    from_file = invoke(["snapshot", "show", bundle.name], env)
    assert from_file.exit_code == 0 and str(bundle) in from_file.stdout


def test_unknown_and_ambiguous_ids_are_snapshot_errors(tmp_path: Path) -> None:
    env = isolated_env(tmp_path / "home")
    no_store = invoke(["snapshot", "export", "abcdef1234"], env)
    assert no_store.exit_code == 5
    assert "citeproof snapshot import" in no_store.stderr
    checked_project(tmp_path / "p", env)
    short = invoke(["snapshot", "show", "abc"], env)
    assert short.exit_code == 5 and "at least 8 characters" in short.stderr
    unknown = invoke(["snapshot", "show", "ffffffffffff"], env)
    assert unknown.exit_code == 5 and "no snapshot" in unknown.stderr


def _zip_slip(source: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(source)) as zin, zipfile.ZipFile(buf, "w") as zout:
        for info in zin.infolist():
            zout.writestr(info, zin.read(info))
        zout.writestr("../../evil.txt", b"owned")
    return buf.getvalue()


def test_import_rejects_unsafe_and_tampered_bundles(tmp_path: Path) -> None:
    env = isolated_env(tmp_path / "home")
    project = checked_project(tmp_path / "p", env)
    sid = _snapshot_id(project)
    good = tmp_path / "good.cpsnap"
    assert invoke(["snapshot", "export", sid, "-o", str(good)], env).exit_code == 0
    other = isolated_env(tmp_path / "other")

    slip = tmp_path / "slip.cpsnap"
    slip.write_bytes(_zip_slip(good.read_bytes()))
    result = invoke(["snapshot", "import", str(slip)], other)
    assert result.exit_code == 5
    assert not (tmp_path / "evil.txt").exists() and not (tmp_path.parent / "evil.txt").exists()

    garbage = tmp_path / "garbage.cpsnap"
    garbage.write_bytes(b"not a zip at all")
    bad = invoke(["snapshot", "import", str(garbage)], other)
    assert bad.exit_code == 5 and "not a valid snapshot bundle" in bad.stderr
    assert "citeproof snapshot export" in bad.stderr  # what to do next

    missing = invoke(["snapshot", "import", str(tmp_path / "nope.cpsnap")], other)
    assert missing.exit_code == 3

    # nothing was stored in the other user store by the failed imports
    assert "No snapshots yet" in invoke(["snapshot", "list"], other).stdout


def test_import_pin_and_dry_run(tmp_path: Path) -> None:
    env = isolated_env(tmp_path / "home")
    project = checked_project(tmp_path / "p", env)
    sid = _snapshot_id(project)
    bundle = tmp_path / "s.cpsnap"
    assert invoke(["snapshot", "export", sid, "-o", str(bundle)], env).exit_code == 0
    other = isolated_env(tmp_path / "other")
    dry = invoke(["snapshot", "import", str(bundle), "--dry-run"], other)
    assert dry.exit_code == 0 and "is valid" in dry.stdout
    assert not (tmp_path / "other" / "cache" / "citeproof" / "store.sqlite").exists()
    pinned = invoke(["snapshot", "import", str(bundle), "--pin"], other)
    assert pinned.exit_code == 0 and "pinned" in pinned.stdout
    listing = invoke(["snapshot", "list"], other)
    row = next(line for line in listing.stdout.splitlines() if line.startswith(sid[:16]))
    assert row.split()[-1] == "yes"


def test_export_honours_the_global_out_folder(tmp_path: Path) -> None:
    env = isolated_env(tmp_path / "home")
    project = write_project(tmp_path / "paper")
    run = run_cli(
        ["check", "refs.bib", "--offline", "--fail-on", "off", "--as-of", AS_OF, "--format", "json"],
        cwd=project,
        env=env,
    )
    assert run.code == 0, run.stderr
    sid = _snapshot_id(project)
    done = run_cli(["snapshot", "export", sid, "--out", str(tmp_path / "bundles")], cwd=project, env=env)
    assert done.code == 0, done.stderr
    assert (tmp_path / "bundles" / f"{sid[:16]}.cpsnap").is_file()
    assert not (project / f"{sid[:16]}.cpsnap").exists()
