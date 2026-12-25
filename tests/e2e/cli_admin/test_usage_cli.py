"""``citeproof usage show | reset | check`` (the operator's view of the totals) and
``citeproof serve --usage-dir`` (only on a public server with private sessions, never on
Windows, with what it says at start-up)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from citeproof.adapters.usage_store import USAGE_FILE, UsageDay, add_deltas, read_totals
from citeproof.cli import serve as serve_cmd
from tests.e2e.cli_admin.helpers import invoke, isolated_env
from tests.support.mmdb_writer import country_database

pytestmark = [pytest.mark.e2e, pytest.mark.posix]

ALL = ".".join(["0"] * 4)


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return isolated_env(tmp_path / "home")


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    where = tmp_path / "usage"
    where.mkdir()
    add_deltas(
        where,
        {
            "2027-01-05": UsageDay(
                visits=4,
                page_views=9,
                checks_started=3,
                checks_finished=2,
                checks_failed=1,
                checks_api=1,
                visit_countries={"CA": 3, "DE": 1},
                check_countries={"CA": 2},
                pages={"/": 6, "/faq.html": 3},
                geo="2026-12",
            ),
            "2027-01-06": UsageDay(
                visits=1, page_views=1, visit_countries={"IN": 1}, pages={"/": 1}, capped=True
            ),
        },
    )
    return where


def test_show(folder: Path, env: dict[str, str]) -> None:
    result = invoke(["usage", "show", "--dir", str(folder)], env)
    assert result.exit_code == 0, result.output
    out = result.stdout
    assert "Usage totals since 2027-01-05 (2 days with counts):" in out
    assert "visits 5, page views 10, checks started 3, finished 2, failed or stopped 1" in out
    assert "(through the REST API: 1)" in out
    assert "visits by country: CA 3 DE 1 IN 1" in out
    assert "finished checks by country: CA 2" in out
    table = out[out.index("DAY") :]
    assert table.index("2027-01-06") < table.index("2027-01-05")  # the most recent day first
    assert "/faq.html" in out and "Country database: 2026-12" in out
    assert "lower bound (memory cap reached): 2027-01-06" in out
    one = invoke(["usage", "show", "--dir", str(folder), "--days", "1"], env)
    assert one.exit_code == 0 and "VIEWS (1 DAYS)" in one.stdout


def test_show_json_is_the_file(folder: Path, env: dict[str, str]) -> None:
    result = invoke(["usage", "show", "--dir", str(folder), "--json"], env)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == json.loads((folder / USAGE_FILE).read_text(encoding="utf-8"))


def test_show_from_the_environment_and_without_totals(tmp_path: Path, env: dict[str, str]) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    result = invoke(["usage", "show"], {**env, "CITEPROOF_USAGE_DIR": str(empty)})
    assert result.exit_code == 0 and "Nothing has been counted" in result.stdout
    no_dir = invoke(["usage", "show"], env)
    assert no_dir.exit_code == 2 and "--dir DIR" in no_dir.stderr
    missing = invoke(["usage", "show", "--dir", str(tmp_path / "nope")], env)
    assert missing.exit_code == 2 and "does not exist" in missing.stderr
    bad_days = invoke(["usage", "show", "--dir", str(empty), "--days", "0"], env)
    assert bad_days.exit_code == 2


def test_reset_needs_yes(folder: Path, env: dict[str, str]) -> None:
    before = (folder / USAGE_FILE).read_bytes()
    result = invoke(["usage", "reset", "--dir", str(folder)], env)
    assert result.exit_code == 2
    assert "Add --yes to do it." in result.stdout
    assert (folder / USAGE_FILE).read_bytes() == before
    assert sorted(p.name for p in folder.iterdir()) == ["usage.json", "usage.lock"]


def test_reset_keeps_a_backup(folder: Path, env: dict[str, str]) -> None:
    before = (folder / USAGE_FILE).read_bytes()
    result = invoke(["usage", "reset", "--dir", str(folder), "--yes", "--since", "2027-02-01"], env)
    assert result.exit_code == 0, result.output
    assert "The usage totals start again from 2027-02-01." in result.stdout
    (backup,) = folder.glob("usage-before-reset-*.json")
    assert backup.read_bytes() == before and backup.name in result.stdout
    totals = read_totals(folder)
    assert totals is not None and totals.since == "2027-02-01" and totals.days == {}
    bad = invoke(["usage", "reset", "--dir", str(folder), "--yes", "--since", "soon"], env)
    assert bad.exit_code == 2 and "YYYY-MM-DD" in bad.stderr


def test_check(folder: Path, env: dict[str, str]) -> None:
    pytest.importorskip("maxminddb")
    good = invoke(["usage", "check", "--dir", str(folder)], env)
    assert good.exit_code == 0, good.output
    assert "usage.json: valid, 2 days since 2027-01-05." in good.stdout
    assert "missing, so every country is unknown" in good.stdout
    assert f"citeproof data fetch ip-country --dir {folder}" in good.stdout
    country_database(folder / "dbip-country-lite.mmdb", {"24.64.0.0/16": "CA"})
    with_db = invoke(["usage", "check", "--dir", str(folder)], env)
    assert (
        with_db.exit_code == 0
        and "dbip-country-lite.mmdb: valid, DBIP-Country-Lite of 2025-12." in with_db.stdout
    )
    (folder / "dbip-country-lite.mmdb").write_bytes(b"not a database")
    bad_db = invoke(["usage", "check", "--dir", str(folder)], env)
    assert bad_db.exit_code == 1 and "problem: dbip-country-lite.mmdb" in bad_db.stdout
    (folder / "dbip-country-lite.mmdb").unlink()
    (folder / USAGE_FILE).write_text(
        '{"format": 1, "since": "2027-01-05", "days": {"x": 1}}', encoding="utf-8"
    )
    bad = invoke(["usage", "check", "--dir", str(folder)], env)
    assert bad.exit_code == 1, bad.output
    assert "problem: usage.json:" in bad.stdout and "citeproof usage reset --yes" in bad.stdout
    shown = invoke(["usage", "show", "--dir", str(folder)], env)
    assert shown.exit_code != 0 and "citeproof usage check" in shown.stderr


def test_usage_is_hidden_from_the_short_help(env: dict[str, str]) -> None:
    root = invoke(["--help"], env)
    assert root.exit_code == 0
    assert "users" in root.stdout or "serve" in root.stdout  # the command list is there
    assert not re.search(r"^  usage {2,}", root.stdout, re.MULTILINE)
    assert re.search(r"^  users {2,}", root.stdout, re.MULTILINE)
    own = invoke(["usage", "--help"], env)
    assert own.exit_code == 0 and "no address, no user agent" in " ".join(own.stdout.split())


# ----------------------------------------------------------------------------- serve
class _Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, str, int]] = []

    def __call__(self, app: Any, host: str, port: int) -> None:
        self.calls.append((app, host, port))


HOSTED = [
    "serve",
    "--host",
    ALL,
    "--allowed-host",
    "citeproof.usask.ca",
    "--private-sessions",
    "--secure-cookies",
]


def test_serve_usage_dir_on_the_hosted_server(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("fastapi")
    rec = _Recorder()
    monkeypatch.setattr(serve_cmd, "run_server", rec)
    monkeypatch.chdir(tmp_path)
    usage = tmp_path / "usage"
    result = invoke([*HOSTED, "--workspace", str(tmp_path), "--usage-dir", str(usage)], env)
    assert result.exit_code == 0, result.output
    assert usage.is_dir() and usage.stat().st_mode & 0o777 == 0o700
    assert f"Counting visits and checks as daily totals in {usage} (no addresses kept)." in result.stderr
    assert f"citeproof data fetch ip-country --dir {usage}" in result.stderr
    app = rec.calls[0][0]
    assert app.state.settings.usage_dir == usage
    assert app.state.usage is not None and app.state.usage.enabled
    app.state.usage.close()


def test_serve_usage_dir_names_the_database(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("maxminddb")
    rec = _Recorder()
    monkeypatch.setattr(serve_cmd, "run_server", rec)
    usage = tmp_path / "usage"
    usage.mkdir()
    country_database(usage / "dbip-country-lite.mmdb", {"24.64.0.0/16": "CA"})
    result = invoke([*HOSTED, "--workspace", str(tmp_path)], {**env, "CITEPROOF_USAGE_DIR": str(usage)})
    assert result.exit_code == 0, result.output
    assert "Countries from the IP to Country Lite database by DB-IP (2025-12), CC BY 4.0." in result.stderr
    rec.calls[0][0].state.usage.close()


@pytest.mark.parametrize(
    "args",
    [
        ["serve"],  # this computer only
        ["serve", "--host", ALL, "--token", "t0ken-value"],  # no private sessions
        ["serve", "--allowed-host", "citeproof.usask.ca", "--token", "t0ken-value"],
    ],
)
def test_serve_refuses_usage_dir_elsewhere(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    rec = _Recorder()
    monkeypatch.setattr(serve_cmd, "run_server", rec)
    monkeypatch.chdir(tmp_path)
    result = invoke([*args, "--usage-dir", str(tmp_path / "usage")], env)
    assert result.exit_code == 2, result.output
    assert "--usage-dir applies to a public server with private sessions only" in result.stderr
    assert rec.calls == [] and not (tmp_path / "usage").exists()


def test_serve_refuses_usage_dir_on_windows(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    rec = _Recorder()
    monkeypatch.setattr(serve_cmd, "run_server", rec)
    monkeypatch.setattr("citeproof.cli.serve.sys.platform", "win32")
    result = invoke([*HOSTED, "--workspace", str(tmp_path), "--usage-dir", str(tmp_path / "usage")], env)
    assert result.exit_code == 2, result.output
    assert "not available on Windows" in result.stderr
    assert rec.calls == []


def test_serve_needs_the_parent_of_the_usage_dir(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    rec = _Recorder()
    monkeypatch.setattr(serve_cmd, "run_server", rec)
    result = invoke([*HOSTED, "--workspace", str(tmp_path), "--usage-dir", str(tmp_path / "a" / "b")], env)
    assert result.exit_code == 3, result.output
    assert "its parent folder does not exist" in result.stderr
    assert rec.calls == []


def test_data_list_names_the_country_database_as_a_servers_file(env: dict[str, str]) -> None:
    listing = invoke(["data", "list"], env)
    assert listing.exit_code == 0, listing.output
    line = next(row for row in listing.stdout.splitlines() if row.startswith("ip-country"))
    assert "absent (for a server's usage counts only)" in line and "not installed" not in line
    unknown = invoke(["data", "fetch", "everything"], env)
    assert unknown.exit_code == 2 and "use ip-country, ltwa or retraction-watch" in unknown.stderr
