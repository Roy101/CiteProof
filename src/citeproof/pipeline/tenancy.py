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

A private session's workspace lasts :attr:`Tenancy.lifetime` after its last use (two hours on a
server other computers reach, :data:`DEFAULT_SESSION_DAYS` days otherwise); the server deletes
older ones itself (:meth:`Tenancy.sweep`), but never while one of their checks is waiting or
running. Workspaces of accounts are never deleted on their own. Anyone can delete their own
workspace at once (:meth:`Tenancy.delete_workspace`).

Project folders named when the server was started are visible to administrators (accounts
with ``admin = true``). With ``share_projects`` they are also visible to everyone, read-only:
requests that change data get services that do not know these projects.

The delivery layers (``api``, ``web``) use this module only through :class:`Tenancy`.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import secrets
import shutil
import threading
from collections import Counter, OrderedDict
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Final, Literal

from citeproof.adapters.accounts import (
    ACCOUNTS_DIR,
    SESSIONS_DIR,
    Account,
    UsersFile,
    empty_trash,
    expired,
    forget_revocations,
    load_users,
    move_to_trash,
    new_session_id,
    private_folder,
    revoke_session,
    session_folder,
    session_folders,
    session_key,
    session_revoked,
    session_tenant_id,
    sign_session,
    signed_session_id,
    touch_session,
    write_session_lifetime,
)
from citeproof.adapters.clock import Clock, SystemClock
from citeproof.adapters.http.ratelimit import share_pacing_across_runs
from citeproof.errors import UsageError
from citeproof.pipeline.service_impl import (
    HostedLimits,
    LocalApprovalService,
    LocalProjectService,
    LocalRunQueryService,
    LocalServices,
    LocalSuppressionService,
    NotFoundError,
    ProjectRegistry,
    WorkspaceBusyError,
    stop_interrupted_runs,
)

__all__ = [
    "ACCOUNT_COOKIE",
    "ACCOUNT_SESSION_IDLE",
    "DEFAULT_SESSION_DAYS",
    "EXPOSED_SESSION_HOURS",
    "MAX_PENDING_RUNS",
    "PRIVATE_COOKIE",
    "Tenancy",
    "TenancyMode",
    "Tenant",
    "WorkspaceDeletion",
    "cookie_name",
    "lifetime_text",
    "session_touch_interval",
]

#: Cookie of a signed-in account (a random session id kept in the server's memory).
ACCOUNT_COOKIE: Final = "citeproof_account"
#: Cookie of a private session (the session id; its folder name is a hash of it).
PRIVATE_COOKIE: Final = "citeproof_private"
#: Prefix of the name of every cookie a server sets over HTTPS (or with ``--secure-cookies``):
#: a browser accepts such a cookie only from this very host, over HTTPS, for ``Path=/`` and
#: without a ``Domain``, so another host of the same domain or a plain-HTTP answer cannot plant
#: one (a session it knows) in a visitor's browser.
HOST_COOKIE_PREFIX: Final = "__Host-"
#: An account session ends after this long without a request (and when the server stops).
ACCOUNT_SESSION_IDLE: Final = timedelta(hours=12)
#: Days a private-session cookie lasts after its last use (and the default of the cleanup).
DEFAULT_SESSION_DAYS: Final = 90
#: Hours a private workspace lasts after its last use on a server other computers reach.
EXPOSED_SESSION_HOURS: Final = 2
#: Seconds between two sweeps for expired private workspaces started by requests.
SWEEP_EVERY_S: Final = 60.0
#: Checks one person may have waiting or running at once on the shared run worker.
MAX_PENDING_RUNS: Final = 3
#: Shortest time the mark of a deleted private session is kept (its cookie is refused).
REVOKED_KEEP: Final = timedelta(days=7)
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


@dataclass(frozen=True)
class WorkspaceDeletion:
    """What :meth:`Tenancy.delete_workspace` removed."""

    #: Whether there was a workspace folder at all.
    existed: bool
    projects: int
    runs: int


def cookie_name(name: str, *, secure: bool) -> str:
    """The name a cookie is set and read under: with the ``__Host-`` prefix when the cookie is
    ``Secure`` (:data:`HOST_COOKIE_PREFIX`); a server that sets ``Secure`` cookies reads only the
    prefixed name, never the plain one another host could have set."""
    return f"{HOST_COOKIE_PREFIX}{name}" if secure else name


def lifetime_text(lifetime: timedelta) -> str:
    """A lifetime as people say it: ``2 hours``, ``1 hour``, ``90 days``."""
    seconds = int(lifetime.total_seconds())
    if seconds % 86400 == 0:
        days = seconds // 86400
        return f"{days} day{'s' if days != 1 else ''}"
    hours = max(1, round(seconds / 3600))
    return f"{hours} hour{'s' if hours != 1 else ''}"


def session_touch_interval(lifetime: timedelta) -> timedelta:
    """How often the use of a private session is recorded: once an hour, or more often for a
    short lifetime (a 24th of it), so that a workspace in use is never taken for an idle one."""
    return min(timedelta(hours=1), lifetime / 24)


def _remove(folder: Path) -> None:
    """Delete a folder moved out of view; a part that cannot be deleted now is left for the
    next sweep (:func:`~citeproof.adapters.accounts.empty_trash`)."""
    with contextlib.suppress(OSError):
        shutil.rmtree(folder, ignore_errors=True)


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
        lifetime: timedelta = timedelta(days=DEFAULT_SESSION_DAYS),
        hosted: HostedLimits | None = None,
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
        if lifetime <= timedelta(0):
            raise UsageError("the private-session lifetime must be positive")
        #: How long a private workspace lasts after its last use (also the cookie's lifetime).
        self.lifetime = lifetime
        #: Limits of a server many people use (private sessions on a public server).
        self.hosted = hosted
        if hosted is not None:
            base.worker.keep_results = False
            base.worker.max_pending = hosted.max_pending
            # one polite client of each registry for the whole server, not one per visitor
            share_pacing_across_runs(True)
        self._last_sweep: float | None = None
        self._lock = threading.Lock()
        self._services: OrderedDict[tuple[str, bool, bool], LocalServices] = OrderedDict()
        self._sessions: dict[str, _AccountSession] = {}
        self._bearers: OrderedDict[bytes, tuple[str, str]] = OrderedDict()
        #: requests under way per tenant, and the tenants whose workspace is being deleted
        self._active: Counter[str] = Counter()
        self._deleting: set[str] = set()
        self._key = secrets.token_bytes(32)
        private_folder(workspace / (ACCOUNTS_DIR if mode is TenancyMode.ACCOUNTS else SESSIONS_DIR))
        self._session_key = session_key(workspace) if mode is TenancyMode.PRIVATE else b""
        if mode is TenancyMode.PRIVATE:
            # serve-cleanup (cron) reads it, so that it deletes nothing the server still keeps
            write_session_lifetime(workspace, lifetime)
            # a check that was running when the server stopped is recorded as stopped
            for found in session_folders(workspace):
                stop_interrupted_runs(found.path / "projects", self.clock)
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
                hosted=self.hosted if tenant.kind == "session" else None,
                workspace_folder=tenant.folder if tenant.kind == "session" else None,
                tenant_folder=tenant.folder,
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
        if sid is not None and session_revoked(self.workspace, session_tenant_id(sid)):
            sid = None  # its workspace was deleted: the old cookie opens nothing again
        if sid is not None:
            tenant = self._session_tenant(sid)
            every = session_touch_interval(self.lifetime)
            renewed = touch_session(tenant.folder, self.clock.now(), every=every)
            # while a check of theirs waits or runs, every request renews the cookie: the
            # sweeper keeps such a workspace (and records its use), so its cookie must last too
            busy = not renewed and tenant.tenant_id in self.base.worker.busy_owners()
            return tenant, (value if renewed or busy else None)
        if not may_create:
            return None, None
        sid = new_session_id()
        return self._session_tenant(sid), sign_session(self._session_key, sid)

    def _session_tenant(self, sid: str) -> Tenant:
        ident = session_tenant_id(sid)
        return Tenant(tenant_id=f"s-{ident}", kind="session", folder=self.workspace / SESSIONS_DIR / ident)

    # ------------------------------------------------------------------------- requests
    def enter_request(self, tenant: Tenant) -> bool:
        """Count a request of ``tenant`` as under way (until :meth:`leave_request`); False (not
        counted) while the tenant's workspace is being deleted: the request must be refused."""
        with self._lock:
            if tenant.tenant_id in self._deleting:
                return False
            self._active[tenant.tenant_id] += 1
        return True

    def leave_request(self, tenant: Tenant) -> None:
        """The request of ``tenant`` counted by :meth:`enter_request` has been answered."""
        with self._lock:
            self._active[tenant.tenant_id] -= 1
            if self._active[tenant.tenant_id] <= 0:
                del self._active[tenant.tenant_id]

    # ------------------------------------------------------------------------- folders
    def account_folder(self, name: str) -> Path | None:
        """Where the account ``name`` keeps its projects (``None``: there is no such account)."""
        account = self.users().get(name)
        return None if account is None else account.folder(self.workspace)

    # ------------------------------------------------------------------------- deletion
    def _forget_services(self, tenant_id: str) -> None:
        with self._lock:
            for key in [k for k in self._services if k[0] == tenant_id]:
                del self._services[key]

    def _check_folder(self, tenant: Tenant) -> Path:
        """The folder of ``tenant``, checked to be its own private folder below the workspace."""
        kind_dir = ACCOUNTS_DIR if tenant.kind == "account" else SESSIONS_DIR
        root = (self.workspace / kind_dir).resolve()
        folder = tenant.folder
        if folder.is_symlink() or folder.resolve().parent != root:
            raise UsageError(f"{folder} is not a private workspace of this server")
        inside = [r for r in self.shared_roots if r == folder.resolve() or folder.resolve() in r.parents]
        if inside:
            raise UsageError("this workspace holds a project folder the server shares: it is not deleted")
        return folder

    @contextmanager
    def _deleting_workspace(self, tenant_id: str, own_requests: int) -> Iterator[None]:
        """Refuse new requests of ``tenant_id`` while its workspace is deleted; refused
        (:class:`~citeproof.pipeline.service_impl.WorkspaceBusyError`) while another of its
        requests is under way (it could write into the folder after the deletion)."""
        with self._lock:
            if tenant_id in self._deleting or self._active.get(tenant_id, 0) > own_requests:
                raise WorkspaceBusyError(
                    "another page or request of yours is still being answered: try again in a moment"
                )
            self._deleting.add(tenant_id)
        try:
            yield
        finally:
            with self._lock:
                self._deleting.discard(tenant_id)

    def delete_workspace(
        self, tenant: Tenant, services: LocalServices | None = None, *, own_requests: int = 0
    ) -> WorkspaceDeletion:
        """Delete everything ``tenant`` keeps on the server at once: projects, runs, uploads,
        reports, evidence and caches (their whole folder), and the services kept for them.

        The folder is first moved out of view in one step (:func:`move_to_trash`), then
        deleted; a part that cannot be deleted at once is deleted by a later sweep, and is never
        shown again. ``own_requests``: requests of ``tenant`` counted by :meth:`request` that
        belong to the caller (1 for the request that asks for the deletion). The project
        folders named when the server was started are never touched. Their waiting checks are
        dropped and a running one is stopped first. A deleted private session is refused from
        then on (its cookie opens nothing again). Raises
        :class:`~citeproof.pipeline.service_impl.WorkspaceBusyError` (nothing was deleted) when
        their running check does not stop in time, while another request of theirs is under
        way, or when the folder cannot be moved."""
        folder = self._check_folder(tenant)
        empty_trash(folder.parent)  # what an earlier deletion could not remove at once
        own = services if services is not None else self.services_for(tenant, write=True)
        with (
            self._deleting_workspace(tenant.tenant_id, own_requests),
            self.base.worker.closing(tenant.tenant_id, stop_checks=True) as closing,
        ):
            projects = runs = 0
            existed = folder.is_dir()
            if existed:
                mine = [
                    info.project_id for info in own.projects.projects() if not self.is_shared(info.project_id)
                ]
                projects = len(mine)
                runs = sum(len(own.runs.runs(pid)) for pid in mine)
                self._forget_services(tenant.tenant_id)
                try:
                    trash = move_to_trash(folder)
                except OSError as exc:
                    raise WorkspaceBusyError(
                        "your checks could not be deleted just now (nothing was deleted): try again"
                    ) from exc
                closing.deleted = True
                _remove(trash)  # out of view already; what is left goes at the next sweep
            else:
                closing.deleted = True
            if tenant.kind == "session":
                revoke_session(self.workspace, tenant.folder.name, self.clock.now())
            self._forget_services(tenant.tenant_id)
        return WorkspaceDeletion(existed=existed, projects=projects, runs=runs)

    def sweep_due(self) -> bool:
        """True when a request should start a sweep (at most one every :data:`SWEEP_EVERY_S`)."""
        if self.mode is not TenancyMode.PRIVATE:
            return False
        now = self.clock.monotonic()
        with self._lock:
            if self._last_sweep is not None and now - self._last_sweep < SWEEP_EVERY_S:
                return False
            self._last_sweep = now
        return True

    def sweep(self, now: datetime | None = None) -> tuple[str, ...]:
        """Delete the private workspaces not used for longer than :attr:`lifetime`; returns the
        names of the folders deleted, in name order.

        A workspace with a check waiting or running is kept, and its use is recorded, so that it
        lasts its full lifetime after the check has finished (also for ``serve-cleanup``)."""
        if self.mode is not TenancyMode.PRIVATE:
            return ()
        when = now if now is not None else self.clock.now()
        empty_trash(self.workspace / SESSIONS_DIR)
        forget_revocations(self.workspace, when, keep=max(self.lifetime, REVOKED_KEEP))
        busy = self.base.worker.busy_owners()
        removed: list[str] = []
        for found in session_folders(self.workspace):
            tenant_id = f"s-{found.path.name}"
            if tenant_id in busy:
                touch_session(found.path, when, every=timedelta(0))
                continue
            if not expired((found,), when, lifetime=self.lifetime):
                continue
            try:
                with self._deleting_workspace(tenant_id, 0), self.base.worker.closing(tenant_id) as closing:
                    if not found.path.is_dir() or not expired(
                        (session_folder(found.path),), when, lifetime=self.lifetime
                    ):
                        continue  # used in the meantime
                    self._forget_services(tenant_id)
                    trash = move_to_trash(found.path)
                    closing.deleted = True
                    revoke_session(self.workspace, found.path.name, when)
                    self._forget_services(tenant_id)
                _remove(trash)
            except (WorkspaceBusyError, OSError, UsageError):
                continue
            removed.append(found.path.name)
        return tuple(removed)
