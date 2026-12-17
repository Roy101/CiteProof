"""Private workspaces for the people who use one shared ``citeproof serve`` server.

A server reached only from this computer (``127.0.0.1``) has one user, and so has a server
protected by one shared ``--token`` (everyone who knows it shares one workspace). For a
server that several people use, two modes keep each person's work private:

* :attr:`TenancyMode.ACCOUNTS`: a users file names the people; each signs in with their own
  access code (the REST API takes it as a bearer token).
* :attr:`TenancyMode.PRIVATE`: no accounts; each browser gets a private session cookie. The
  cookie carries a session id signed by the server, so a value the server did not hand out is
  never accepted (nobody can plant a known session id in someone else's browser). A private
  session does not say who someone is: it only keeps one browser's work apart from others'.

Each person (a :class:`Tenant`) gets their own application services
(:class:`~citeproof.pipeline.service_impl.LocalServices`) over their own folder: their own
projects, runs, reports, evidence, snapshots and user store. A project or run id of someone
else is simply not known to those services, so every route answers it with ``404`` without a
per-route check. All tenants share one run worker, so runs still execute one at a time; each
person may have at most :data:`MAX_PENDING_RUNS` checks waiting or running at once. Runs of a
person read the datasets the server's owner installed (``citeproof data fetch``) from the
server's user store, read-only; evidence and caches go to the person's own store.

The ``.users`` and ``.sessions`` folders are kept readable by the server's owner only.

Project folders named when the server was started are visible to administrators (accounts
with ``admin = true``). With ``share_projects`` they are also visible to everyone, read-only:
requests that change data get services that do not know these projects.

The delivery layers (``api``, ``web``) use this module only through :class:`Tenancy`.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from enum import StrEnum
from pathlib import Path
from typing import Final, Literal

from citeproof.adapters.accounts import (
    ACCOUNTS_DIR,
    SESSIONS_DIR,
    Account,
    UsersFile,
    load_users,
    new_session_id,
    private_folder,
    session_key,
    session_tenant_id,
    sign_session,
    signed_session_id,
    touch_session,
)
from citeproof.adapters.clock import Clock, SystemClock
from citeproof.pipeline.service_impl import (
    LocalApprovalService,
    LocalProjectService,
    LocalRunQueryService,
    LocalServices,
    LocalSuppressionService,
    NotFoundError,
    ProjectRegistry,
)

__all__ = [
    "ACCOUNT_COOKIE",
    "ACCOUNT_SESSION_IDLE",
    "DEFAULT_SESSION_DAYS",
    "MAX_PENDING_RUNS",
    "PRIVATE_COOKIE",
    "Tenancy",
    "TenancyMode",
    "Tenant",
]

#: Cookie of a signed-in account (a random session id kept in the server's memory).
ACCOUNT_COOKIE: Final = "citeproof_account"
#: Cookie of a private session (the session id; its folder name is a hash of it).
PRIVATE_COOKIE: Final = "citeproof_private"
#: An account session ends after this long without a request (and when the server stops).
ACCOUNT_SESSION_IDLE: Final = timedelta(hours=12)
#: Days a private-session cookie lasts after its last use (and the default of the cleanup).
DEFAULT_SESSION_DAYS: Final = 90
#: Checks one person may have waiting or running at once on the shared run worker.
MAX_PENDING_RUNS: Final = 3
#: Tenant services kept ready at once (older ones are rebuilt on their next request).
_CACHE_SIZE: Final = 256
#: Bearer tokens remembered after a successful check (so the scrypt check runs once).
_BEARER_CACHE: Final = 1024


class TenancyMode(StrEnum):
    """Who shares what on a server."""

    #: One workspace for everybody who can reach the server (this computer, or one shared token).
    SINGLE = "single"
    #: A users file; each account has a private workspace.
    ACCOUNTS = "accounts"
    #: No accounts; each browser session has a private workspace.
    PRIVATE = "private"


@dataclass(frozen=True)
class Tenant:
    """One person on a shared server: an account or a private browser session."""

    tenant_id: str
    kind: Literal["account", "session"]
    folder: Path
    name: str | None = None
    admin: bool = False


@dataclass
class _AccountSession:
    name: str
    token_hash: str
    last_seen: float


class Tenancy:
    """The private workspaces of a shared server (see the module docstring).

    ``base`` provides the run environment (plugins, network, clock) and the run worker;
    ``workspace`` is the server workspace below which the private folders are made.
    """

    def __init__(
        self,
        *,
        mode: TenancyMode,
        base: LocalServices,
        workspace: Path,
        shared_roots: Sequence[Path] = (),
        share_projects: bool = False,
        users_file: Path | None = None,
        clock: Clock | None = None,
    ) -> None:
        if mode is TenancyMode.SINGLE:
            raise ValueError("a single-user server has no tenants")
        if mode is TenancyMode.ACCOUNTS and users_file is None:
            raise ValueError("accounts need a users file")
        self.mode = mode
        self.base = base
        self.workspace = workspace
        self.shared_roots = tuple(sorted({Path(r).resolve() for r in shared_roots}))
        self.share_projects = share_projects
        self.users_file = users_file
        self.clock: Clock = clock if clock is not None else SystemClock()
        self._lock = threading.Lock()
        self._services: OrderedDict[tuple[str, bool, bool], LocalServices] = OrderedDict()
        self._sessions: dict[str, _AccountSession] = {}
        self._bearers: OrderedDict[bytes, tuple[str, str]] = OrderedDict()
        self._key = secrets.token_bytes(32)
        private_folder(workspace / (ACCOUNTS_DIR if mode is TenancyMode.ACCOUNTS else SESSIONS_DIR))
        self._session_key = session_key(workspace) if mode is TenancyMode.PRIVATE else b""
        self._users = UsersFile()
        self._users_stamp: tuple[int, int] | None = None
        self.anonymous = self._build(None, write=False)
        if mode is TenancyMode.ACCOUNTS:
            self.users()  # a broken users file stops the server at start, not at the first sign-in

    # ------------------------------------------------------------------------- services
    def _build(self, tenant: Tenant | None, *, write: bool) -> LocalServices:
        base_env = self.base.env
        if tenant is None:
            registry = ProjectRegistry((), None)
            env = replace(base_env, user_store=None)
        else:
            sees_shared = tenant.admin or (self.share_projects and not write)
            registry = ProjectRegistry(self.shared_roots if sees_shared else (), tenant.folder / "projects")
            store = None if base_env.user_store is None else tenant.folder / "user.sqlite"
            datasets = base_env.dataset_store if base_env.dataset_store is not None else base_env.user_store
            env = replace(
                base_env,
                user_store=store,
                dataset_store=datasets,
                queue_owner=tenant.tenant_id,
                queue_limit=MAX_PENDING_RUNS,
            )
        worker = self.base.worker
        runs = LocalRunQueryService(registry, env, worker)
        return LocalServices(
            projects=LocalProjectService(registry, env, worker),
            runs=runs,
            approvals=LocalApprovalService(registry, env, runs),
            suppressions=LocalSuppressionService(registry, env),
            worker=worker,
            registry=registry,
            env=env,
        )

    def services_for(self, tenant: Tenant, *, write: bool) -> LocalServices:
        """The services of ``tenant``; with ``write``, without the read-only shared projects.

        The administrator flag is part of the cache key: an account that loses it in the users
        file gets services without the server's project folders at its next request."""
        key = (tenant.tenant_id, tenant.admin, write and not tenant.admin)
        with self._lock:
            found = self._services.get(key)
            if found is not None:
                self._services.move_to_end(key)
                return found
        built = self._build(tenant, write=key[2])
        with self._lock:
            found = self._services.setdefault(key, built)
            self._services.move_to_end(key)
            while len(self._services) > _CACHE_SIZE:
                self._services.popitem(last=False)
        return found

    def is_shared(self, project_id: str) -> bool:
        """True for a project folder named when the server was started."""
        try:
            ProjectRegistry(self.shared_roots, None).root(project_id)
        except NotFoundError:
            return False
        return True

    # ------------------------------------------------------------------------- accounts
    def users(self) -> UsersFile:
        """The accounts, read again whenever the users file changes."""
        assert self.users_file is not None
        try:
            st = self.users_file.stat()
            stamp: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
        except OSError:
            stamp = None
        with self._lock:
            if stamp is not None and stamp == self._users_stamp:
                return self._users
        users = load_users(self.users_file)
        with self._lock:
            self._users, self._users_stamp = users, stamp
        return users

    def _account_tenant(self, account: Account) -> Tenant:
        return Tenant(
            tenant_id=f"u-{account.account_id}",
            kind="account",
            folder=account.folder(self.workspace),
            name=account.name,
            admin=account.admin,
        )

    def _current(self, name: str, token_hash: str) -> Account | None:
        account = self.users().get(name)
        if account is None or not hmac.compare_digest(account.token_hash, token_hash):
            return None  # removed, or given a new access code since
        return account

    def login(self, token: str) -> str | None:
        """A new session id for the account whose access code is ``token`` (``None``: unknown code)."""
        if self.mode is not TenancyMode.ACCOUNTS:
            return None
        account = self.users().authenticate(token.strip())
        if account is None:
            return None
        sid = secrets.token_urlsafe(32)
        with self._lock:
            self._expire_sessions()
            self._sessions[sid] = _AccountSession(account.name, account.token_hash, self.clock.monotonic())
        return sid

    def _expire_sessions(self) -> None:
        limit = self.clock.monotonic() - ACCOUNT_SESSION_IDLE.total_seconds()
        for sid in [s for s, v in self._sessions.items() if v.last_seen < limit]:
            del self._sessions[sid]

    def logout(self, sid: str) -> None:
        with self._lock:
            self._sessions.pop(sid, None)

    def account_session(self, sid: str) -> Tenant | None:
        """The account of a session cookie (``None``: unknown, expired or account removed)."""
        if self.mode is not TenancyMode.ACCOUNTS or not sid:
            return None
        now = self.clock.monotonic()
        with self._lock:
            session = self._sessions.get(sid)
            if session is None:
                return None
            if now - session.last_seen > ACCOUNT_SESSION_IDLE.total_seconds():
                del self._sessions[sid]
                return None
            session.last_seen = now
        account = self._current(session.name, session.token_hash)
        if account is None:
            self.logout(sid)
            return None
        return self._account_tenant(account)

    def bearer(self, token: str) -> Tenant | None:
        """The account of a REST API bearer token (the account's access code)."""
        if self.mode is not TenancyMode.ACCOUNTS or not token:
            return None
        key = hmac.new(self._key, token.encode("utf-8", "surrogateescape"), hashlib.sha256).digest()
        with self._lock:
            known = self._bearers.get(key)
            if known is not None:
                self._bearers.move_to_end(key)
        if known is not None:
            account = self._current(*known)
            if account is not None:
                return self._account_tenant(account)
            with self._lock:
                self._bearers.pop(key, None)
        account = self.users().authenticate(token)
        if account is None:
            return None
        with self._lock:
            self._bearers[key] = (account.name, account.token_hash)
            while len(self._bearers) > _BEARER_CACHE:
                self._bearers.popitem(last=False)
        return self._account_tenant(account)

    # ------------------------------------------------------------------------- private sessions
    def private_session(self, value: str | None, *, may_create: bool) -> tuple[Tenant | None, str | None]:
        """The tenant of a private-session cookie value, and a cookie value to send back.

        Only a value this server signed names a session. A missing, malformed or unsigned value
        (one a client chose itself) gets a new session when ``may_create`` (the browser opened a
        page of this server itself); otherwise the request is anonymous and sees nothing. The
        returned cookie value is set when the session is new or its use was just recorded (to
        renew the cookie's lifetime); it is ``None`` otherwise.
        """
        if self.mode is not TenancyMode.PRIVATE:
            return None, None
        sid = signed_session_id(self._session_key, value) if value else None
        if sid is not None:
            tenant = self._session_tenant(sid)
            renewed = touch_session(tenant.folder, self.clock.now())
            return tenant, (value if renewed else None)
        if not may_create:
            return None, None
        sid = new_session_id()
        return self._session_tenant(sid), sign_session(self._session_key, sid)

    def _session_tenant(self, sid: str) -> Tenant:
        ident = session_tenant_id(sid)
        return Tenant(tenant_id=f"s-{ident}", kind="session", folder=self.workspace / SESSIONS_DIR / ident)

    # ------------------------------------------------------------------------- folders
    def account_folder(self, name: str) -> Path | None:
        """Where the account ``name`` keeps its projects (``None``: there is no such account)."""
        account = self.users().get(name)
        return None if account is None else account.folder(self.workspace)
