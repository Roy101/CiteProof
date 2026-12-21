"""The users file, the access-code hashes, the private sessions and the tenancy bookkeeping."""

from __future__ import annotations

import os
import stat
import sys
from collections.abc import Iterator
from concurrent.futures import Future
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from citeproof.adapters.accounts import (
    ACCOUNTS_DIR,
    SESSIONS_DIR,
    Account,
    UsersFile,
    expired,
    hash_token,
    legacy_account_id,
    load_users,
    new_account,
    new_session_id,
    new_token,
    remove_session_folder,
    save_users,
    session_folders,
    session_key,
    session_tenant_id,
    sign_session,
    signed_session_id,
    token_lookup,
    touch_session,
    valid_session_id,
    valid_user_name,
    verify_token,
)
from citeproof.adapters.clock import FakeClock
from citeproof.config.models import CiteProofConfig, RunOptions
from citeproof.errors import ConfigError, UsageError
from citeproof.pipeline.service_impl import (
    LocalServices,
    QueuedRun,
    QueueFullError,
    RunEnvironment,
    RunRequest,
)
from citeproof.pipeline.tenancy import ACCOUNT_SESSION_IDLE, MAX_PENDING_RUNS, Tenancy, TenancyMode

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


# ----------------------------------------------------------------------------- access codes
def test_new_tokens_are_long_and_random() -> None:
    tokens = {new_token() for _ in range(50)}
    assert len(tokens) == 50
    assert all(len(t) == 43 for t in tokens)


def test_hash_and_verify() -> None:
    token = new_token()
    encoded = hash_token(token)
    assert encoded.startswith("scrypt$16384$8$1$")
    assert token not in encoded
    assert verify_token(token, encoded)
    assert not verify_token(token + "x", encoded)
    assert not verify_token("", encoded)
    # salted: the same code hashes differently each time, and both verify
    again = hash_token(token)
    assert again != encoded and verify_token(token, again)
    # a fixed salt gives a fixed hash
    assert hash_token("abc", salt=b"0" * 16) == hash_token("abc", salt=b"0" * 16)


@pytest.mark.parametrize(
    "encoded",
    [
        "",
        "plain",
        "bcrypt$1$2$3$4$5",
        "scrypt$16384$8$1$salt",
        "scrypt$x$8$1$AAAA$AAAA",
        "scrypt$3$8$1$AAAA$AAAA",  # N must be a power of two
        "scrypt$4194304$8$1$AAAA$AAAA",  # far too costly
        "scrypt$16384$8$1$AAAA$",
    ],
)
def test_malformed_hashes_never_verify(encoded: str) -> None:
    assert not verify_token("anything", encoded)


def test_empty_code_cannot_be_hashed() -> None:
    with pytest.raises(UsageError):
        hash_token("")


def test_lookup_is_short_and_stable() -> None:
    assert token_lookup("abc") == token_lookup("abc")
    assert token_lookup("abc") != token_lookup("abd")
    assert len(token_lookup("abc")) == 16


# ----------------------------------------------------------------------------- users file
@pytest.mark.parametrize("name", ["alice", "a", "bob-2", "x.y_z", "0lab"])
def test_valid_user_names(name: str) -> None:
    assert valid_user_name(name)


@pytest.mark.parametrize("name", ["", "Alice", "-x", ".hidden", "a/b", "a..b", "a b", "ä", "x" * 65, "../x"])
def test_invalid_user_names(name: str) -> None:
    assert not valid_user_name(name)
    with pytest.raises(UsageError):
        new_account(name)


def test_legacy_account_ids_are_stable_and_distinct() -> None:
    assert legacy_account_id("alice") == legacy_account_id("alice")
    assert legacy_account_id("alice") != legacy_account_id("bob")
    ident = legacy_account_id("alice")
    assert len(ident) == 32 and all(c in "0123456789abcdef" for c in ident)


def test_new_accounts_get_a_new_folder_even_under_a_reused_name(tmp_path: Path) -> None:
    first, _ = new_account("alice")
    again, _ = new_account("alice")
    assert first.folder_id is not None and again.folder_id is not None
    assert first.account_id != again.account_id
    assert first.account_id != legacy_account_id("alice")
    assert first.folder(tmp_path) != again.folder(tmp_path)
    # an earlier folder is given back only on purpose
    kept, _ = new_account("alice", folder_id=first.account_id)
    assert kept.folder(tmp_path) == first.folder(tmp_path)
    with pytest.raises(UsageError):
        new_account("alice", folder_id="../etc")


def test_entries_without_a_folder_keep_the_folder_of_their_name(tmp_path: Path) -> None:
    path = tmp_path / "users.toml"
    path.write_text(
        f'[users.alice]\nadmin = false\nlookup = "{"0" * 16}"\ntoken_hash = "{hash_token("x")}"\n',
        encoding="utf-8",
    )
    account = load_users(path).get("alice")
    assert account is not None and account.folder_id is None
    assert account.account_id == legacy_account_id("alice")
    # written back unchanged: still no folder key
    save_users(path, load_users(path))
    assert "folder" not in path.read_text(encoding="utf-8")


def test_users_file_round_trip_keeps_only_hashes(tmp_path: Path) -> None:
    path = tmp_path / "conf" / "users.toml"
    alice, alice_code = new_account("alice")
    bob, bob_code = new_account("bob", admin=True)
    save_users(path, UsersFile().with_account(bob).with_account(alice))
    text = path.read_text(encoding="utf-8")
    assert alice_code not in text and bob_code not in text
    assert "token_hash" in text and '[users."alice"]' in text
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    loaded = load_users(path)
    assert [a.name for a in loaded.accounts] == ["alice", "bob"]
    assert loaded.get("bob") == bob and loaded.get("bob").admin  # type: ignore[union-attr]
    assert loaded.authenticate(alice_code) == alice
    assert loaded.authenticate(bob_code) == bob
    assert loaded.authenticate("not-a-code") is None
    assert loaded.authenticate("") is None
    assert loaded.by_id(alice.account_id) == alice
    removed = loaded.without("alice")
    assert removed.get("alice") is None and removed.authenticate(alice_code) is None
    # no temporary files are left behind
    assert sorted(p.name for p in path.parent.iterdir()) == ["users.toml"]


def test_a_missing_users_file_has_no_accounts(tmp_path: Path) -> None:
    assert load_users(tmp_path / "none.toml").accounts == ()


@pytest.mark.parametrize(
    "text",
    [
        "not toml = = 1",
        "[other]\nx = 1\n",
        '[users."Bad Name"]\ntoken_hash = "scrypt$1"\nlookup = "0123456789abcdef"\n',
        '[users.alice]\ntoken = "plain-text-code"\n',
        '[users.alice]\ntoken_hash = "scrypt$1"\nlookup = "short"\n',
        '[users.alice]\ntoken_hash = "scrypt$1"\nlookup = "0123456789abcdef"\nadmin = "yes"\n',
        '[users.alice]\ntoken_hash = "plain"\nlookup = "0123456789abcdef"\n',
        '[users.alice]\ntoken_hash = "scrypt$1"\nlookup = "0123456789abcdef"\nfolder = "../x"\n',
        '[users.alice]\ntoken_hash = "scrypt$1"\nlookup = "0123456789abcdef"\nfolder = "'
        + "a" * 32
        + '"\n[users.bob]\ntoken_hash = "scrypt$1"\nlookup = "0123456789abcdef"\nfolder = "'
        + "a" * 32
        + '"\n',
    ],
)
def test_invalid_users_files_are_refused(tmp_path: Path, text: str) -> None:
    path = tmp_path / "users.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError):
        load_users(path)


def test_an_account_folder_is_below_the_workspace(tmp_path: Path) -> None:
    account = Account(name="alice", token_hash=hash_token("x"), lookup="0" * 16)
    assert account.folder(tmp_path) == tmp_path / ACCOUNTS_DIR / legacy_account_id("alice")
    fresh, _ = new_account("alice")
    assert fresh.folder(tmp_path) == tmp_path / ACCOUNTS_DIR / str(fresh.folder_id)


# ----------------------------------------------------------------------------- private sessions
def test_session_ids() -> None:
    sid = new_session_id()
    assert valid_session_id(sid)
    assert not valid_session_id(sid[:-1]) and not valid_session_id("../" + sid[3:])
    assert session_tenant_id(sid) == session_tenant_id(sid)
    assert session_tenant_id(sid) != session_tenant_id(new_session_id())
    assert sid not in session_tenant_id(sid)


def test_session_signatures(tmp_path: Path) -> None:
    key = session_key(tmp_path)
    assert session_key(tmp_path) == key  # kept, so sessions survive a restart
    path = tmp_path / SESSIONS_DIR / "session.key"
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    sid = new_session_id()
    value = sign_session(key, sid)
    assert signed_session_id(key, value) == sid
    assert signed_session_id(b"k" * 32, value) is None  # another server's key
    assert signed_session_id(key, sid) is None  # a bare id the client chose
    assert signed_session_id(key, f"{new_session_id()}.{value.partition('.')[2]}") is None
    assert signed_session_id(key, value[:-1] + ("A" if value[-1] != "A" else "B")) is None
    assert signed_session_id(key, "") is None and signed_session_id(key, ".") is None
    path.write_bytes(b"short")
    with pytest.raises(ConfigError):
        session_key(tmp_path)


def test_session_key_bytes_are_written_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A key with newline bytes reads back as written (no text-mode translation on Windows)."""
    from citeproof.adapters import accounts

    raw = bytes(range(32))  # includes b"\n", b"\r" and b"\x1a"
    monkeypatch.setattr(accounts.secrets, "token_bytes", lambda n: raw[:n])
    assert session_key(tmp_path) == raw
    assert (tmp_path / SESSIONS_DIR / "session.key").read_bytes() == raw


def test_users_file_is_written_with_unix_line_endings(tmp_path: Path) -> None:
    path = tmp_path / "users.toml"
    alice, _code = new_account("alice")
    save_users(path, UsersFile().with_account(alice))
    data = path.read_bytes()
    assert b"\n" in data and b"\r\n" not in data


def test_touch_and_cleanup(tmp_path: Path) -> None:
    root = tmp_path / SESSIONS_DIR
    old = root / ("a" * 32)
    fresh = root / ("b" * 32)
    for folder in (old, fresh):
        folder.mkdir(parents=True)
    assert not touch_session(tmp_path / "missing", NOW)
    assert touch_session(old, NOW - timedelta(days=100))
    assert touch_session(fresh, NOW - timedelta(days=2))
    assert not touch_session(fresh, NOW - timedelta(days=2) + timedelta(minutes=5))  # once an hour
    # folders that do not look like sessions are never listed, let alone removed
    (root / "notes").mkdir()
    (root / ("c" * 32)).write_text("a file", encoding="utf-8")
    if sys.platform != "win32":
        (root / ("d" * 32)).symlink_to(tmp_path)
    folders = list(session_folders(tmp_path))
    assert [f.path.name for f in folders] == ["a" * 32, "b" * 32]
    gone = expired(folders, NOW, 90)
    assert [f.path.name for f in gone] == ["a" * 32]
    remove_session_folder(tmp_path, gone[0].path)
    assert not old.exists() and fresh.is_dir() and (root / "notes").is_dir()
    with pytest.raises(UsageError):
        remove_session_folder(tmp_path, root / "notes")
    with pytest.raises(UsageError):
        remove_session_folder(tmp_path, tmp_path)


# ----------------------------------------------------------------------------- tenancy
@pytest.fixture
def base(tmp_path: Path) -> Iterator[LocalServices]:
    clock = FakeClock(NOW)
    services = LocalServices.open(
        env=RunEnvironment(clock=clock, sleeper=clock, user_store=tmp_path / "store")
    )
    yield services
    services.close()


def test_accounts_sign_in_and_out(tmp_path: Path, base: LocalServices) -> None:
    users = tmp_path / "users.toml"
    alice, code = new_account("alice")
    save_users(users, UsersFile().with_account(alice))
    clock = FakeClock(NOW)
    tenancy = Tenancy(
        mode=TenancyMode.ACCOUNTS, base=base, workspace=tmp_path / "ws", users_file=users, clock=clock
    )
    assert tenancy.login("wrong") is None
    sid = tenancy.login(code)
    assert sid is not None
    tenant = tenancy.account_session(sid)
    assert tenant is not None and tenant.name == "alice" and not tenant.admin
    assert tenant.folder == tmp_path / "ws" / ACCOUNTS_DIR / alice.account_id
    assert tenancy.bearer(code) == tenant
    assert tenancy.bearer(code) == tenant  # remembered
    assert tenancy.bearer("wrong") is None
    # the services of a tenant keep their projects and user store in the tenant's folder
    services = tenancy.services_for(tenant, write=False)
    assert services.registry.workspace == tenant.folder / "projects"
    assert services.env.user_store == tenant.folder / "user.sqlite"
    assert services.worker is base.worker
    assert tenancy.services_for(tenant, write=False) is services
    # idle sessions end
    clock.sleep(ACCOUNT_SESSION_IDLE.total_seconds() + 1)
    assert tenancy.account_session(sid) is None
    sid = tenancy.login(code)
    assert sid is not None
    tenancy.logout(sid)
    assert tenancy.account_session(sid) is None


def test_removing_an_account_ends_its_sessions(tmp_path: Path, base: LocalServices) -> None:
    users = tmp_path / "users.toml"
    alice, code = new_account("alice")
    save_users(users, UsersFile().with_account(alice))
    tenancy = Tenancy(mode=TenancyMode.ACCOUNTS, base=base, workspace=tmp_path / "ws", users_file=users)
    sid = tenancy.login(code)
    assert sid is not None and tenancy.bearer(code) is not None
    save_users(users, UsersFile())
    os.utime(users, ns=(users.stat().st_mtime_ns + 10**9, users.stat().st_mtime_ns + 10**9))
    assert tenancy.account_session(sid) is None
    assert tenancy.bearer(code) is None
    # a new person given the same name gets a new, empty folder: the old code no longer works
    again, new_code = new_account("alice")
    save_users(users, UsersFile().with_account(again))
    os.utime(users, ns=(users.stat().st_mtime_ns + 2 * 10**9, users.stat().st_mtime_ns + 2 * 10**9))
    assert tenancy.bearer(code) is None
    tenant = tenancy.bearer(new_code)
    assert tenant is not None and tenant.folder != alice.folder(tmp_path / "ws")
    # the old folder is given back only on purpose
    kept, kept_code = new_account("alice", folder_id=alice.account_id)
    save_users(users, UsersFile().with_account(kept))
    os.utime(users, ns=(users.stat().st_mtime_ns + 3 * 10**9, users.stat().st_mtime_ns + 3 * 10**9))
    tenant = tenancy.bearer(kept_code)
    assert tenant is not None and tenant.folder == alice.folder(tmp_path / "ws")


def test_an_administrator_who_is_demoted_loses_the_shared_projects(
    tmp_path: Path, base: LocalServices
) -> None:
    shared = tmp_path / "paper"
    shared.mkdir()
    users = tmp_path / "users.toml"
    root, code = new_account("root", admin=True)
    save_users(users, UsersFile().with_account(root))
    tenancy = Tenancy(
        mode=TenancyMode.ACCOUNTS,
        base=base,
        workspace=tmp_path / "ws",
        users_file=users,
        shared_roots=(shared,),
    )
    tenant = tenancy.bearer(code)
    assert tenant is not None and tenant.admin
    assert len(tenancy.services_for(tenant, write=False).registry.ids()) == 1
    save_users(
        users,
        UsersFile().with_account(Account(root.name, root.token_hash, root.lookup, False, root.folder_id)),
    )
    os.utime(users, ns=(users.stat().st_mtime_ns + 10**9, users.stat().st_mtime_ns + 10**9))
    demoted = tenancy.bearer(code)
    assert demoted is not None and not demoted.admin and demoted.tenant_id == tenant.tenant_id
    assert tenancy.services_for(demoted, write=False).registry.ids() == ()
    assert tenancy.services_for(demoted, write=True).registry.ids() == ()


def test_private_folders_are_for_the_owner_only(tmp_path: Path, base: LocalServices) -> None:
    if os.name != "posix":
        pytest.skip("POSIX permissions")
    users = tmp_path / "users.toml"
    save_users(users, UsersFile())
    ws = tmp_path / "ws"
    (ws / ACCOUNTS_DIR).mkdir(parents=True, mode=0o775)
    (ws / ACCOUNTS_DIR).chmod(0o775)  # made by an earlier version, readable by the group
    Tenancy(mode=TenancyMode.ACCOUNTS, base=base, workspace=ws, users_file=users)
    assert stat.S_IMODE((ws / ACCOUNTS_DIR).stat().st_mode) == 0o700
    Tenancy(mode=TenancyMode.PRIVATE, base=base, workspace=ws)
    assert stat.S_IMODE((ws / SESSIONS_DIR).stat().st_mode) == 0o700


def test_tenant_runs_read_the_servers_datasets_and_are_capped(tmp_path: Path, base: LocalServices) -> None:
    tenancy = Tenancy(mode=TenancyMode.PRIVATE, base=base, workspace=tmp_path / "ws")
    tenant, _ = tenancy.private_session(None, may_create=True)
    assert tenant is not None
    env = tenancy.services_for(tenant, write=True).env
    assert env.user_store == tenant.folder / "user.sqlite"
    assert env.dataset_store == base.env.user_store
    assert env.queue_owner == tenant.tenant_id and env.queue_limit == MAX_PENDING_RUNS
    # a person with as many pending checks as allowed cannot queue another one
    worker = base.worker
    pending: Future[Any] = Future()
    fakes = [
        QueuedRun(ticket=f"fake{i}", project_id="0" * 16, position=-i, owner=tenant.tenant_id, future=pending)
        for i in range(MAX_PENDING_RUNS)
    ]
    for job in fakes:
        worker._tickets[job.ticket] = job
    try:
        request = RunRequest(tmp_path, (), CiteProofConfig(), RunOptions(command="check"))
        with pytest.raises(QueueFullError):
            worker.enqueue(request, env)
        with pytest.raises(QueueFullError), worker.reserve(env):
            pass  # no place is free: refused before anything is prepared
        assert worker._reserved == {}
        # a held place counts as pending for other requests of the same person
        del worker._tickets[fakes[-1].ticket]
        with worker.reserve(env):
            assert worker._reserved == {tenant.tenant_id: 1}
            with pytest.raises(QueueFullError), worker.reserve(env):
                pass
            with pytest.raises(QueueFullError):
                worker.enqueue(request, env)
        assert worker._reserved == {}
        worker._tickets[fakes[-1].ticket] = fakes[-1]
    finally:
        for job in fakes:
            del worker._tickets[job.ticket]


def test_private_sessions(tmp_path: Path, base: LocalServices) -> None:
    tenancy = Tenancy(mode=TenancyMode.PRIVATE, base=base, workspace=tmp_path / "ws")
    assert tenancy.private_session(None, may_create=False) == (None, None)
    assert tenancy.private_session("../../etc", may_create=False) == (None, None)
    tenant, cookie = tenancy.private_session(None, may_create=True)
    assert tenant is not None and cookie is not None
    sid = signed_session_id(session_key(tmp_path / "ws"), cookie)
    assert sid is not None and valid_session_id(sid)
    assert tenant.folder == tmp_path / "ws" / SESSIONS_DIR / session_tenant_id(sid)
    same, renewed = tenancy.private_session(cookie, may_create=True)
    assert same == tenant and renewed is None  # no folder yet: nothing to renew
    tenant.folder.mkdir(parents=True)
    _same, renewed = tenancy.private_session(cookie, may_create=True)
    assert renewed == cookie
    other, _ = tenancy.private_session(None, may_create=True)
    assert other is not None and other.tenant_id != tenant.tenant_id
    assert tenancy.login("anything") is None and tenancy.bearer("anything") is None
    # the signed cookie still names the session after a restart of the server
    restarted = Tenancy(mode=TenancyMode.PRIVATE, base=base, workspace=tmp_path / "ws")
    assert restarted.private_session(cookie, may_create=False)[0] == tenant


def test_a_session_id_chosen_by_the_client_is_never_accepted(tmp_path: Path, base: LocalServices) -> None:
    tenancy = Tenancy(mode=TenancyMode.PRIVATE, base=base, workspace=tmp_path / "ws")
    planted = "attackerchosen" + "A" * 29
    assert valid_session_id(planted)
    # the folder of the planted id may even exist: it is still not accepted
    (tmp_path / "ws" / SESSIONS_DIR / session_tenant_id(planted)).mkdir(parents=True)
    assert tenancy.private_session(planted, may_create=False) == (None, None)
    tenant, cookie = tenancy.private_session(planted, may_create=True)
    assert tenant is not None and cookie is not None and planted not in cookie
    assert tenant.folder.name != session_tenant_id(planted)
    forged = f"{planted}.{'A' * 43}"
    assert tenancy.private_session(forged, may_create=False) == (None, None)


def test_shared_projects_are_read_only_for_people_who_are_not_administrators(
    tmp_path: Path, base: LocalServices
) -> None:
    shared = tmp_path / "paper"
    shared.mkdir()
    users = tmp_path / "users.toml"
    alice, _ = new_account("alice")
    admin, _ = new_account("root", admin=True)
    save_users(users, UsersFile().with_account(alice).with_account(admin))
    kwargs = {"base": base, "workspace": tmp_path / "ws", "users_file": users, "shared_roots": (shared,)}
    hidden = Tenancy(mode=TenancyMode.ACCOUNTS, **kwargs)  # type: ignore[arg-type]
    visible = Tenancy(mode=TenancyMode.ACCOUNTS, share_projects=True, **kwargs)  # type: ignore[arg-type]
    for tenancy in (hidden, visible):
        assert len(tenancy.services_for(tenancy._account_tenant(admin), write=True).registry.ids()) == 1
    user_hidden = hidden._account_tenant(alice)
    assert hidden.services_for(user_hidden, write=False).registry.ids() == ()
    user = visible._account_tenant(alice)
    assert len(visible.services_for(user, write=False).registry.ids()) == 1
    assert visible.services_for(user, write=True).registry.ids() == ()
    pid = visible.services_for(user, write=False).registry.ids()[0]
    assert visible.is_shared(pid) and not visible.is_shared("0" * 16)


def test_tenancy_needs_a_mode_with_tenants(tmp_path: Path, base: LocalServices) -> None:
    with pytest.raises(ValueError):
        Tenancy(mode=TenancyMode.SINGLE, base=base, workspace=tmp_path)
    with pytest.raises(ValueError):
        Tenancy(mode=TenancyMode.ACCOUNTS, base=base, workspace=tmp_path)


# ----------------------------------------------------------------------------- expiry in hours
def test_expiry_in_hours(tmp_path: Path) -> None:
    root = tmp_path / SESSIONS_DIR
    stale, fresh = root / ("e" * 32), root / ("f" * 32)
    for folder, age in ((stale, timedelta(hours=2, seconds=1)), (fresh, timedelta(hours=1, minutes=59))):
        folder.mkdir(parents=True)
        assert touch_session(folder, NOW - age, every=timedelta(0))
    folders = list(session_folders(tmp_path))
    assert [f.path.name for f in expired(folders, NOW, lifetime=timedelta(hours=2))] == ["e" * 32]
    assert expired(folders, NOW, 1) == ()  # days still work
    with pytest.raises(UsageError):
        expired(folders, NOW)


def test_a_closing_workspace_takes_no_new_check() -> None:
    services = LocalServices.open(roots=(), workspace=None, env=RunEnvironment())
    worker = services.worker
    env = RunEnvironment(queue_owner="s-closing", queue_limit=MAX_PENDING_RUNS)
    try:
        with worker.closing("s-closing"):
            assert "s-closing" not in worker.busy_owners()
            with pytest.raises(QueueFullError, match="being deleted"), worker.reserve(env):
                pass
        with worker.reserve(env):
            assert "s-closing" in worker.busy_owners()
            # a place held for a check counts as a check: the workspace stays
            with pytest.raises(UsageError, match="still waiting or running"), worker.closing("s-closing"):
                pass
        job = QueuedRun(ticket="t1", project_id="p" * 16, position=1, owner="s-closing", future=Future())
        worker._tickets["t1"] = job
        with pytest.raises(UsageError, match="still waiting or running"), worker.closing("s-closing"):
            pass
        assert job.future is not None
        job.future.set_result(None)
        with worker.closing("s-closing"):
            pass
        # a workspace that was kept (the block did not delete it) keeps its finished checks
        assert "t1" in worker._tickets
        with worker.closing("s-closing") as closing:
            closing.deleted = True
        assert "t1" not in worker._tickets  # finished checks are forgotten with the workspace
    finally:
        services.close()
