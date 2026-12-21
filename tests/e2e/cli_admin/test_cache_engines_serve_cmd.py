"""``citeproof cache``, ``citeproof engines`` and ``citeproof serve``, plus the help texts of every
administration command."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from citeproof.adapters.storage.evidence_store import EvidenceStore
from citeproof.adapters.storage.sqlite import USER_STORE_SCHEMA, open_database
from citeproof.cli import serve as serve_cmd
from citeproof.cli.config import format_table
from citeproof.cli.serve import is_loopback
from citeproof.pipeline.service_impl import user_store_path
from tests.e2e.cli_admin.helpers import ANSI, checked_project, invoke, isolated_env
from tests.e2e.cli_core.helpers import run_cli

pytestmark = pytest.mark.e2e

#: A listen address that every interface accepts (no server is started in these tests).
ALL = ".".join(["0"] * 4)

ADMIN = (
    "baseline",
    "suppress",
    "snapshot",
    "rules",
    "data",
    "cache",
    "config",
    "engines",
    "serve",
    "stats",
    "metrics",
)


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return isolated_env(tmp_path / "home")


# ----------------------------------------------------------------------------- cache
def _snapshots(env: dict[str, str]) -> list[tuple[str, bool]]:
    conn = open_database(user_store_path(env), USER_STORE_SCHEMA)
    try:
        return [(s.snapshot_id, s.pinned) for s in EvidenceStore(conn).list_snapshots()]
    finally:
        conn.close()


def test_cache_commands_without_a_store(env: dict[str, str]) -> None:
    for args in (["cache", "stats"], ["cache", "prune"], ["cache", "clear"]):
        result = invoke(args, env)
        assert result.exit_code == 0, result.output
        assert "does not exist yet" in result.stdout
    assert not user_store_path(env).exists()  # looking never creates it


def test_cache_stats_prune_keeps_pinned_snapshots(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    project = checked_project(tmp_path / "p", env)
    monkeypatch.chdir(project)
    # a baseline pins its run's snapshot; a second plain run adds an unpinned one
    assert invoke(["baseline", "create", ".", "--offline", "--as-of", "2026-12-10"], env).exit_code == 0
    before = _snapshots(env)
    assert any(p for _, p in before) and any(not p for _, p in before)
    stats = invoke(["cache", "stats"], env)
    assert stats.exit_code == 0, stats.output
    assert "snapshots" in stats.stdout and "pinned" in stats.stdout
    assert "No datasets installed" in stats.stdout
    dry = invoke(["cache", "prune", "--older-than", "0", "--dry-run"], env)
    assert dry.exit_code == 0 and "nothing removed" in dry.stdout
    assert _snapshots(env) == before
    pruned = invoke(["cache", "prune", "--older-than", "0"], env)
    assert pruned.exit_code == 0, pruned.output
    after = _snapshots(env)
    assert after == [(sid, True) for sid, pinned in before if pinned]
    assert "Pinned snapshots" in pruned.stdout
    negative = invoke(["cache", "prune", "--older-than", "-1"], env)
    assert negative.exit_code == 2


def test_cache_clear(tmp_path: Path, env: dict[str, str]) -> None:
    checked_project(tmp_path / "p", env)
    result = invoke(["cache", "clear", "--provider", "crossref"], env)
    assert result.exit_code == 0, result.output
    assert "from crossref" in result.stdout and "Snapshots, evidence and datasets are kept" in result.stdout
    assert _snapshots(env)  # snapshots survive a clear


# ----------------------------------------------------------------------------- engines
def test_engines_lists_engines_and_tools(env: dict[str, str]) -> None:
    result = invoke(["engines", "--json"], env)
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["engines"][0]["name"] == "bibtex"
    assert {t["name"] for t in data["tools"]} >= {"bibtex", "kpsewhich", "pandoc", "bwrap", "biber"}
    for row in [*data["engines"], *data["tools"]]:
        assert row["available"] or row["reason"]  # a missing tool always says why
    text = invoke(["engines"], env)
    assert text.exit_code == 0
    assert "Style engines" in text.stdout and "Tools" in text.stdout
    assert not ANSI.search(text.stdout)  # no colour when not on a terminal


def test_engines_report_missing_tools_as_unavailable(tmp_path: Path, env: dict[str, str]) -> None:
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    result = run_cli(["engines", "--json"], cwd=tmp_path, env={**env, "PATH": str(empty)})
    assert result.code == 0, result.stderr
    data = json.loads(result.stdout)
    tools = {t["name"]: t for t in data["tools"]}
    assert tools["bibtex"]["available"] is False and tools["bibtex"]["reason"]
    bibtex = data["engines"][0]
    assert bibtex["name"] == "bibtex" and bibtex["available"] is False and bibtex["reason"]
    plain = run_cli(["engines"], cwd=tmp_path, env={**env, "PATH": str(empty)})
    assert "unavailable" in plain.stdout and "Install TeX Live" in plain.stdout


# ----------------------------------------------------------------------------- serve
class _Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, str, int]] = []

    def __call__(self, app: Any, host: str, port: int) -> None:
        self.calls.append((app, host, port))


def test_serve_defaults_to_loopback(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("fastapi")
    rec = _Recorder()
    monkeypatch.setattr(serve_cmd, "run_server", rec)
    monkeypatch.chdir(tmp_path)
    result = invoke(["serve"], env)
    assert result.exit_code == 0, result.output
    assert "http://127.0.0.1:8000/" in result.stdout
    assert "warning" not in result.stderr
    app, host, port = rec.calls[0]
    assert (host, port) == ("127.0.0.1", 8000)
    assert hasattr(app, "routes")


def test_serve_names_the_api_when_there_are_no_web_pages(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("fastapi")
    rec = _Recorder()
    monkeypatch.setattr(serve_cmd, "run_server", rec)
    monkeypatch.chdir(tmp_path)
    result = invoke(["serve", "--port", "9124"], env)
    assert result.exit_code == 0, result.output
    app = rec.calls[0][0]
    if app.state.web_modules:
        assert "REST API" not in result.stdout
    else:
        assert "serving the REST API for 0 project folders at http://127.0.0.1:9124/api/v1/" in result.stdout
        assert "http://127.0.0.1:9124/api/v1/openapi.json" in result.stdout


def test_serve_warns_off_loopback(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("fastapi")
    rec = _Recorder()
    monkeypatch.setattr(serve_cmd, "run_server", rec)
    monkeypatch.chdir(tmp_path)
    result = invoke(["serve", "--host", ALL, "--port", "9123"], env)
    assert result.exit_code == 0, result.output
    assert "warning:" in result.stderr and "--token" in result.stderr
    assert rec.calls[0][1:] == (ALL, 9123)
    with_token = invoke(["serve", "--host", ALL, "--token", "t0ken-value"], {**env})
    assert with_token.exit_code == 0
    assert "Protect it" not in with_token.stderr
    assert "t0ken-value" not in with_token.stdout + with_token.stderr


def test_serve_in_a_container_names_the_published_address(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("fastapi")
    rec = _Recorder()
    monkeypatch.setattr(serve_cmd, "run_server", rec)
    monkeypatch.chdir(tmp_path)
    container = {**env, "CITEPROOF_IN_CONTAINER": "1", "CITEPROOF_ALLOWED_HOSTS": "localhost,127.0.0.1,[::1]"}
    result = invoke(["serve", "--host", ALL, "--port", "8000"], container)
    assert result.exit_code == 0, result.output
    assert "warning:" not in result.stderr and f"http://{ALL}" not in result.stdout
    assert "Open http://127.0.0.1:<port>/ in your browser" in result.stdout
    assert "-p 127.0.0.1:" in result.stderr
    assert "answers only requests addressed to 127.0.0.1, [::1], localhost" in result.stderr
    app = rec.calls[0][0]
    assert app.state.settings.allowed_hosts == ("127.0.0.1", "[::1]", "localhost")
    more = invoke(["serve", "--host", ALL, "--allowed-host", "paper-box.lan"], container)
    assert more.exit_code == 0, more.output
    assert "paper-box.lan" in rec.calls[1][0].state.settings.allowed_hosts


def test_serve_in_a_container_behind_an_https_proxy_names_the_public_address(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hosted server (deploy/docker-run.sh) prints its public address, not the advice for
    a container on someone's own computer."""
    pytest.importorskip("fastapi")
    rec = _Recorder()
    monkeypatch.setattr(serve_cmd, "run_server", rec)
    monkeypatch.chdir(tmp_path)
    container = {**env, "CITEPROOF_IN_CONTAINER": "1", "CITEPROOF_ALLOWED_HOSTS": "localhost,127.0.0.1,[::1]"}
    args = ["serve", "--host", ALL, "--port", "8000", "--private-sessions", "--session-hours", "2"]
    result = invoke(
        [*args, "--allowed-host", "citeproof.usask.ca", "--secure-cookies", "--workspace", str(tmp_path)],
        container,
    )
    assert result.exit_code == 0, result.output
    assert "CiteProof is running for https://citeproof.usask.ca/" in result.stdout
    assert "Open http://127.0.0.1:<port>/" not in result.stdout
    assert "listens on every address" not in result.stderr
    assert "through the HTTPS proxy" in result.stderr


def test_serve_usage_errors(tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    rec = _Recorder()
    monkeypatch.setattr(serve_cmd, "run_server", rec)
    monkeypatch.chdir(tmp_path)
    assert invoke(["serve", "--port", "0"], env).exit_code == 2
    assert invoke(["serve", "--host", " "], env).exit_code == 2
    missing = invoke(["serve", "--project", "nope"], env)
    assert missing.exit_code == 3 and "does not exist" in missing.stderr
    no_space = invoke(["serve", "--workspace", "nope"], env)
    assert no_space.exit_code == 3 and "workspace folder nope does not exist" in no_space.stderr
    assert "Create the folder first or choose an existing one." in no_space.stderr
    assert "inputs must lie inside the project folder" not in no_space.stderr

    def no_api() -> Any:
        raise serve_cmd.ConfigError(
            'the web server needs the optional packages: pipx install "citeproof[api]"'
        )

    monkeypatch.setattr(serve_cmd, "_api", no_api)
    result = invoke(["serve"], env)
    assert result.exit_code == 2 and "citeproof[api]" in result.stderr
    assert rec.calls == []


@pytest.mark.parametrize(
    ("host", "loop"),
    [
        ("127.0.0.1", True),
        ("127.1.2.3", True),
        ("::1", True),
        ("[::1]", True),
        ("localhost", True),
        (ALL, False),
        ("192.168.1.5", False),
        ("example.org", False),
    ],
)
def test_is_loopback(host: str, loop: bool) -> None:
    assert is_loopback(host) is loop


# ----------------------------------------------------------------------------- help and tables
@pytest.mark.parametrize("name", ADMIN)
def test_help_is_plain_and_has_examples(name: str, env: dict[str, str]) -> None:
    result = invoke([name, "--help"], env)
    assert result.exit_code == 0, result.output
    assert "Examples:" in result.stdout
    assert "citeproof " + name in result.stdout
    for box in ("╭", "│", "╰"):
        assert box not in result.stdout
    lowered = result.stdout.lower()
    for word in (" ai ", "magic", "smart"):
        assert word not in lowered


@pytest.mark.parametrize(
    "args",
    [
        ["baseline", "create", "--help"],
        ["suppress", "add", "--help"],
        ["snapshot", "export", "--help"],
        ["rules", "validate", "--help"],
        ["data", "fetch", "--help"],
        ["cache", "prune", "--help"],
        ["config", "show", "--help"],
        ["metrics", "show", "--help"],
    ],
)
def test_subcommand_help_lists_global_options(args: list[str], env: dict[str, str]) -> None:
    result = invoke(args, env)
    assert result.exit_code == 0, result.output
    assert "--project-root" in result.stdout and "--no-color" in result.stdout


def test_bare_group_prints_its_help(env: dict[str, str]) -> None:
    result = invoke(["snapshot"], env)
    shown = result.stdout + result.stderr
    assert "export" in shown and "import" in shown and "Examples:" in shown


def test_format_table_alignment() -> None:
    lines = format_table(["A", "COUNT", "NAME"], [["x", "5", "first"], ["longer", "12", "second"]], right=[1])
    assert lines == ["A       COUNT  NAME", "x           5  first", "longer     12  second"]


def test_serve_offline_reaches_the_runs(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("fastapi")
    rec = _Recorder()
    monkeypatch.setattr(serve_cmd, "run_server", rec)
    monkeypatch.chdir(tmp_path)
    result = invoke(["serve", "--offline"], env)
    assert result.exit_code == 0, result.output
    assert "Offline" in result.stdout
    app = rec.calls[0][0]
    assert app.state.settings.offline is True


@pytest.mark.parametrize(
    "option", [["--replay", "x.cpsnap"], ["--dry-run"], ["--no-store"], ["--out", "o"], ["--format", "json"]]
)
def test_serve_refuses_run_options(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch, option: list[str]
) -> None:
    rec = _Recorder()
    monkeypatch.setattr(serve_cmd, "run_server", rec)
    monkeypatch.chdir(tmp_path)
    result = invoke(["serve", *option], env)
    assert result.exit_code == 2, result.output
    assert f"serve does not take {option[0]}" in result.stderr
    assert not rec.calls


def test_serve_help_leaves_out_the_options_it_refuses(env: dict[str, str]) -> None:
    result = invoke(["serve", "--help"], env)
    assert result.exit_code == 0, result.output
    for option in ("--replay", "--strict", "--as-of", "--dry-run", "--no-store", "--out", "--format"):
        assert option not in result.stdout, option
    for option in ("--offline", "--host", "--port", "--token", "--workspace", "--project-root"):
        assert option in result.stdout, option
    # the same options stay in the help of a command that takes them
    check = invoke(["check", "--help"], env)
    assert "--replay" in check.stdout and "--as-of" in check.stdout


def test_serve_starts_a_real_server(tmp_path: Path, env: dict[str, str]) -> None:
    """The real command on a free port answers /api/v1/health without a server header."""
    pytest.importorskip("uvicorn")
    import socket
    import subprocess
    import sys
    import time
    import urllib.request

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    proc = subprocess.Popen(
        [sys.executable, "-m", "citeproof", "serve", "--port", str(port), "--offline"],
        cwd=tmp_path,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/health", timeout=2) as resp:
                    assert resp.status == 200
                    assert resp.headers.get("server") is None
                    break
            except OSError:
                if time.monotonic() > deadline or proc.poll() is not None:
                    raise
                time.sleep(0.2)
    finally:
        proc.terminate()
        try:
            proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()


def test_serve_lists_the_current_folder_only_when_it_holds_a_paper(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Started from an unrelated folder (a home folder), the server does not list it as a project;
    a folder with a bibliography, or one named with --project-root, is listed."""
    pytest.importorskip("fastapi")
    rec = _Recorder()
    monkeypatch.setattr(serve_cmd, "run_server", rec)
    plain = tmp_path / "unrelated"
    plain.mkdir()
    (plain / "notes.txt").write_text("not a paper\n", encoding="utf-8")
    monkeypatch.chdir(plain)
    result = invoke(["serve"], env)
    assert result.exit_code == 0, result.output
    assert "project folder" not in result.stdout
    assert "CiteProof is running at http://127.0.0.1:8000/" in result.stdout
    assert serve_cmd.looks_like_project(plain) is False

    result = invoke(["serve", "--project-root", str(plain)], env)
    assert result.exit_code == 0, result.output
    assert "serving 1 project folder at" in result.stdout

    paper = tmp_path / "paper"
    paper.mkdir()
    (paper / "refs.bib").write_text("@misc{a, title={A}}\n", encoding="utf-8")
    monkeypatch.chdir(paper)
    result = invoke(["serve"], env)
    assert result.exit_code == 0, result.output
    assert "serving 1 project folder at" in result.stdout
    assert serve_cmd.looks_like_project(paper) is True
    configured = tmp_path / "configured"
    (configured / ".citeproof").mkdir(parents=True)
    assert serve_cmd.looks_like_project(configured) is True
