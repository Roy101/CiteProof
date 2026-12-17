"""``citeproof users``, ``citeproof serve-cleanup`` and the ways ``citeproof serve`` shares a server."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import pytest

from citeproof.adapters.accounts import SESSIONS_DIR, load_users
from citeproof.cli import serve as serve_cmd
from citeproof.pipeline.tenancy import TenancyMode
from tests.e2e.cli_admin.helpers import invoke, isolated_env

pytestmark = pytest.mark.e2e

#: A listen address that every interface accepts (no server is started in these tests).
ALL = ".".join(["0"] * 4)


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, str, int]] = []

    def __call__(self, app: Any, host: str, port: int) -> None:
        self.calls.append((app, host, port))


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return isolated_env(tmp_path / "home")


def test_users_add_list_remove(tmp_path: Path, env: dict[str, str]) -> None:
    users = tmp_path / "users.toml"
    added = invoke(["users", "add", "alice", "--users", str(users)], env)
    assert added.exit_code == 0, added.output
    code = added.stdout.strip()
    assert len(code) == 43
    assert code not in users.read_text(encoding="utf-8")
    assert "shown only now" in added.stderr
    account = load_users(users).authenticate(code)
    assert account is not None and account.name == "alice" and not account.admin
    admin = invoke(["users", "add", "root", "--admin", "--users", str(users), "--quiet"], env)
    assert admin.exit_code == 0 and len(admin.stdout.strip()) == 43  # the code is printed even when quiet
    again = invoke(["users", "add", "alice", "--users", str(users)], env)
    assert again.exit_code == 2 and "already" in again.stderr
    bad = invoke(["users", "add", "Not/Valid", "--users", str(users)], env)
    assert bad.exit_code == 2
    listed = invoke(["users", "list", "--users", str(users)], env)
    assert listed.exit_code == 0
    assert "alice" in listed.stdout and "root" in listed.stdout and "administrator" in listed.stdout
    assert code not in listed.stdout and "scrypt" not in listed.stdout
    removed = invoke(["users", "remove", "alice", "--users", str(users)], env)
    assert removed.exit_code == 0 and "stay" in removed.stdout
    assert load_users(users).get("alice") is None
    assert invoke(["users", "remove", "alice", "--users", str(users)], env).exit_code == 2


def test_a_reused_name_gets_a_new_folder_unless_asked(tmp_path: Path, env: dict[str, str]) -> None:
    users = tmp_path / "users.toml"
    assert invoke(["users", "add", "alice", "--users", str(users)], env).exit_code == 0
    first = load_users(users).get("alice")
    assert first is not None
    again = invoke(["users", "add", "alice", "--users", str(users)], env)
    assert again.exit_code == 2 and f"--reuse-folder {first.account_id}" in again.stderr
    removed = invoke(["users", "remove", "alice", "--users", str(users)], env)
    assert removed.exit_code == 0 and f"--reuse-folder {first.account_id}" in removed.stdout
    assert invoke(["users", "add", "alice", "--users", str(users)], env).exit_code == 0
    fresh = load_users(users).get("alice")
    assert fresh is not None and fresh.account_id != first.account_id
    invoke(["users", "remove", "alice", "--users", str(users)], env)
    kept = invoke(["users", "add", "alice", "--reuse-folder", first.account_id, "--users", str(users)], env)
    assert kept.exit_code == 0, kept.output
    assert load_users(users).get("alice").account_id == first.account_id  # type: ignore[union-attr]
    # one folder is never given to two accounts
    taken = invoke(["users", "add", "bob", "--reuse-folder", first.account_id, "--users", str(users)], env)
    assert taken.exit_code == 2 and "belongs to the account 'alice'" in taken.stderr
    bad = invoke(["users", "add", "carol", "--reuse-folder", "../x", "--users", str(users)], env)
    assert bad.exit_code == 2


def test_users_file_from_the_environment(tmp_path: Path, env: dict[str, str]) -> None:
    users = tmp_path / "from-env.toml"
    result = invoke(["users", "add", "bob"], {**env, "CITEPROOF_SERVE_USERS": str(users)})
    assert result.exit_code == 0, result.output
    assert load_users(users).get("bob") is not None


def test_users_help_has_examples(env: dict[str, str]) -> None:
    for args in (["users", "--help"], ["serve-cleanup", "--help"]):
        result = invoke(args, env)
        assert result.exit_code == 0 and "Examples:" in result.stdout


def test_serve_with_accounts(tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    rec = _Recorder()
    monkeypatch.setattr(serve_cmd, "run_server", rec)
    monkeypatch.chdir(tmp_path)
    users = tmp_path / "users.toml"
    missing = invoke(["serve", "--host", ALL, "--users", str(users)], env)
    assert missing.exit_code == 3 and "users add" in missing.stderr
    assert invoke(["users", "add", "alice", "--users", str(users)], env).exit_code == 0
    both = invoke(["serve", "--host", ALL, "--users", str(users), "--token", "t0ken-value"], env)
    assert both.exit_code == 2
    result = invoke(["serve", "--host", ALL, "--users", str(users), "--workspace", str(tmp_path)], env)
    assert result.exit_code == 0, result.output
    assert "Accounts from" in result.stderr and "own projects" in result.stderr
    app = rec.calls[-1][0]
    assert app.state.settings.tenancy_mode is TenancyMode.ACCOUNTS
    assert app.state.tenancy.workspace == tmp_path


def test_serve_on_another_address_without_a_token_is_private(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    rec = _Recorder()
    monkeypatch.setattr(serve_cmd, "run_server", rec)
    monkeypatch.chdir(tmp_path)
    result = invoke(["serve", "--host", ALL], env)
    assert result.exit_code == 0, result.output
    assert "Private sessions" in result.stderr and "serve-cleanup" in result.stderr
    assert rec.calls[-1][0].state.settings.tenancy_mode is TenancyMode.PRIVATE
    # a shared token keeps one shared workspace, and says so
    shared = invoke(["serve", "--host", ALL, "--token", "t0ken-value"], env)
    assert shared.exit_code == 0
    assert "this server is shared" in shared.stderr and "--users" in shared.stderr
    assert rec.calls[-1][0].state.settings.tenancy_mode is TenancyMode.SINGLE
    # private sessions behind a token
    both = invoke(["serve", "--host", ALL, "--token", "t0ken-value", "--private-sessions"], env)
    assert both.exit_code == 0
    assert rec.calls[-1][0].state.settings.tenancy_mode is TenancyMode.PRIVATE
    # this computer only: unchanged
    local = invoke(["serve"], env)
    assert local.exit_code == 0 and "warning" not in local.stderr and "Private" not in local.stderr
    assert rec.calls[-1][0].state.settings.tenancy_mode is TenancyMode.SINGLE
    assert rec.calls[-1][0].state.tenancy is None


def test_project_folders_on_a_shared_server(
    tmp_path: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    rec = _Recorder()
    monkeypatch.setattr(serve_cmd, "run_server", rec)
    monkeypatch.chdir(tmp_path)
    paper = tmp_path / "paper"
    paper.mkdir()
    hidden = invoke(["serve", "--host", ALL, "--project", str(paper)], env)
    # private sessions have no administrators: a named folder is shown to nobody, and said so
    assert hidden.exit_code == 0 and "not shown to anyone" in hidden.stderr, hidden.output
    assert "administrators only" not in hidden.stderr
    assert "serving" not in hidden.stdout
    assert rec.calls[-1][0].state.settings.share_projects is False
    # a paper found in the current folder is not served to private sessions at all
    (tmp_path / "refs.bib").write_text("@misc{a, title={A}}\n", encoding="utf-8")
    here = invoke(["serve", "--private-sessions"], env)
    assert here.exit_code == 0 and "serving" not in here.stdout and "not shown" not in here.stderr
    assert rec.calls[-1][0].state.settings.roots == ()
    # with accounts, administrators see the folders
    users = tmp_path / "users.toml"
    assert invoke(["users", "add", "alice", "--users", str(users)], env).exit_code == 0
    admins = invoke(["serve", "--users", str(users), "--project", str(paper)], env)
    assert admins.exit_code == 0 and "administrators only" in admins.stderr, admins.output
    shared = invoke(["serve", "--host", ALL, "--project", str(paper), "--shared-project"], env)
    assert shared.exit_code == 0 and "read-only" in shared.stderr
    assert rec.calls[-1][0].state.settings.share_projects is True


def test_serve_cleanup(tmp_path: Path, env: dict[str, str]) -> None:
    workspace = tmp_path / "ws"
    old = workspace / SESSIONS_DIR / ("a" * 32)
    new = workspace / SESSIONS_DIR / ("b" * 32)
    other = workspace / "my-paper"
    for folder in (old, new, other):
        folder.mkdir(parents=True)
    long_ago = time.time() - 200 * 86400
    (old / "last-used").write_text("", encoding="utf-8")
    os.utime(old / "last-used", (long_ago, long_ago))
    (new / "last-used").write_text("", encoding="utf-8")
    dry = invoke(["serve-cleanup", "--workspace", str(workspace), "--dry-run"], env)
    assert dry.exit_code == 0, dry.output
    assert "would remove " + "a" * 32 in dry.stdout and "b" * 32 not in dry.stdout
    assert old.is_dir()
    done = invoke(["serve-cleanup", "--workspace", str(workspace), "--older-than", "30"], env)
    assert done.exit_code == 0, done.output
    assert not old.exists() and new.is_dir() and other.is_dir()
    nothing = invoke(["serve-cleanup", "--workspace", str(workspace)], env)
    assert nothing.exit_code == 0 and "No private session" in nothing.stdout
    assert invoke(["serve-cleanup", "--older-than", "0", "--workspace", str(workspace)], env).exit_code == 2
