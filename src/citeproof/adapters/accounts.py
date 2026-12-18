"""Accounts and private sessions of a shared ``citeproof serve`` server.

Two kinds of people use a server that other computers can reach:

* **Accounts.** A users file (TOML) names each person and keeps only a salted scrypt hash of
  their access code, never the code itself. ``citeproof users add NAME`` makes a strong random
  code, prints it once and stores its hash. Each account has a private folder below the server
  workspace, ``<workspace>/.users/<account id>/``, created on first use. The account id is a
  random value kept in the users file (``folder``), so a new person who is given the name of a
  removed account starts with an empty folder; ``users add NAME --reuse-folder ID`` gives an
  earlier folder back on purpose. Entries written before the ``folder`` key existed keep the
  folder derived from the name.
* **Private sessions.** Without a users file, each browser gets an unguessable random session
  id in a cookie, signed with a key that only the server knows (kept in the workspace, readable
  by its owner only), and a private folder ``<workspace>/.sessions/<session id hash>/``. A
  cookie value the server did not sign is never accepted, so nobody can choose a session id
  for someone else's browser. The folder name is a hash of the session id, so the cookie value
  is never written to disk. Folders of sessions not used for some days can be removed with
  ``citeproof serve-cleanup``.

The ``.users`` and ``.sessions`` folders are made readable by the server's owner only, so other
people who can log in to the server machine cannot read the private workspaces.

The users file looks like this (only hashes; the file is written with owner-only
permissions)::

    # CiteProof server accounts. Only salted hashes of the access codes are kept here.
    [users."alice"]
    admin = false
    folder = "9c1d0e7f2b8a4c6d5e3f1a0b9c8d7e6f"
    lookup = "3f0c5e1d9a7b2c4e"
    token_hash = "scrypt$16384$8$1$<salt>$<hash>"

``lookup`` is a short hash of the access code that finds the account without trying every
hash; the access codes are 256-bit random values, so it reveals nothing usable.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import shutil
import stat
import tomllib
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final

from citeproof.adapters.platform import new_file_flags
from citeproof.errors import ConfigError, UsageError

__all__ = [
    "ACCOUNTS_DIR",
    "SESSIONS_DIR",
    "Account",
    "SessionFolder",
    "UsersFile",
    "expired",
    "hash_token",
    "legacy_account_id",
    "load_users",
    "new_account",
    "new_folder_id",
    "new_session_id",
    "new_token",
    "private_folder",
    "remove_session_folder",
    "save_users",
    "session_folders",
    "session_key",
    "session_tenant_id",
    "sign_session",
    "signed_session_id",
    "token_lookup",
    "touch_session",
    "valid_folder_id",
    "valid_session_id",
    "valid_user_name",
    "verify_token",
]

#: Folder of the account workspaces below the server workspace.
ACCOUNTS_DIR: Final = ".users"
#: Folder of the private-session workspaces below the server workspace.
SESSIONS_DIR: Final = ".sessions"
#: File whose modification time records when a private session was last used.
_LAST_USED: Final = "last-used"
#: File in ``.sessions`` holding the key that signs private-session ids.
_SESSION_KEY: Final = "session.key"
_KEY_BYTES: Final = 32

#: scrypt cost parameters of new hashes (about 16 MiB of memory per check).
_SCRYPT_N: Final = 2**14
_SCRYPT_R: Final = 8
_SCRYPT_P: Final = 1
_SCRYPT_LEN: Final = 32
_SALT_BYTES: Final = 16
_MAX_SCRYPT_N: Final = 2**20

_USER_NAME: Final = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_SESSION_ID: Final = re.compile(r"[A-Za-z0-9_-]{43}")
_TENANT_ID: Final = re.compile(r"[0-9a-f]{32}")
_LOOKUP: Final = re.compile(r"[0-9a-f]{16}")

_ACCOUNT_DOMAIN: Final = b"citeproof serve account v1\x00"
_SESSION_DOMAIN: Final = b"citeproof serve private session v1\x00"
_LOOKUP_DOMAIN: Final = b"citeproof serve access code lookup v1\x00"
_SIGN_DOMAIN: Final = b"citeproof serve private session signature v1\x00"
_HEADER: Final = (
    "# CiteProof server accounts. Only salted hashes of the access codes are kept here.\n"
    "# Manage this file with 'citeproof users add | list | remove'.\n"
)


# ----------------------------------------------------------------------------- access codes
def new_token() -> str:
    """A new access code: 256 random bits, URL-safe text (43 characters)."""
    return secrets.token_urlsafe(32)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def hash_token(token: str, *, salt: bytes | None = None) -> str:
    """A salted scrypt hash of ``token``: ``scrypt$N$r$p$<salt>$<hash>`` (base64url parts)."""
    if not token:
        raise UsageError("an empty access code cannot be stored")
    used = salt if salt is not None else secrets.token_bytes(_SALT_BYTES)
    digest = hashlib.scrypt(
        token.encode("utf-8"), salt=used, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=_SCRYPT_LEN
    )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${_b64(used)}${_b64(digest)}"


def verify_token(token: str, encoded: str) -> bool:
    """True when ``token`` matches the stored hash ``encoded`` (constant-time comparison)."""
    parts = encoded.split("$")
    if len(parts) != 6 or parts[0] != "scrypt" or not token:
        return False
    try:
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        salt, expected = _unb64(parts[4]), _unb64(parts[5])
    except ValueError:
        return False
    if not (2 <= n <= _MAX_SCRYPT_N and n & (n - 1) == 0 and 1 <= r <= 32 and 1 <= p <= 16 and expected):
        return False
    try:
        digest = hashlib.scrypt(
            token.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=len(expected), maxmem=256 * 1024 * 1024
        )
    except ValueError:
        return False
    return hmac.compare_digest(digest, expected)


def token_lookup(token: str) -> str:
    """The short lookup hash of an access code (16 hex digits)."""
    return hashlib.sha256(_LOOKUP_DOMAIN + token.encode("utf-8")).hexdigest()[:16]


# ----------------------------------------------------------------------------- users file
def valid_user_name(name: str) -> bool:
    """User names: lower-case letters, digits, ``.``, ``_`` and ``-``; at most 64 characters."""
    return _USER_NAME.fullmatch(name) is not None and ".." not in name


def legacy_account_id(name: str) -> str:
    """The folder id of an account entry without a ``folder`` key: derived from the name."""
    return hashlib.sha256(_ACCOUNT_DOMAIN + name.encode("utf-8")).hexdigest()[:32]


def new_folder_id() -> str:
    """A new random account folder id (32 hex digits)."""
    return secrets.token_hex(16)


def valid_folder_id(value: str) -> bool:
    return _TENANT_ID.fullmatch(value) is not None


@dataclass(frozen=True)
class Account:
    """One account of the users file."""

    name: str
    token_hash: str
    lookup: str
    admin: bool = False
    #: The random folder id (``None``: an entry written before folder ids existed).
    folder_id: str | None = None

    @property
    def account_id(self) -> str:
        """The id of the account, also the name of its folder."""
        return self.folder_id if self.folder_id is not None else legacy_account_id(self.name)

    def folder(self, workspace: Path) -> Path:
        """The private folder of this account below the server workspace."""
        return workspace / ACCOUNTS_DIR / self.account_id


@dataclass(frozen=True)
class UsersFile:
    """The accounts of a server, sorted by name."""

    accounts: tuple[Account, ...] = ()

    def get(self, name: str) -> Account | None:
        return next((a for a in self.accounts if a.name == name), None)

    def by_id(self, ident: str) -> Account | None:
        return next((a for a in self.accounts if a.account_id == ident), None)

    def authenticate(self, token: str) -> Account | None:
        """The account whose access code is ``token`` (``None`` when there is none)."""
        if not token:
            return None
        wanted = token_lookup(token)
        for account in self.accounts:
            # every candidate is checked, so the time taken does not depend on which matched
            if hmac.compare_digest(account.lookup, wanted) and verify_token(token, account.token_hash):
                return account
        return None

    def with_account(self, account: Account) -> UsersFile:
        others = tuple(a for a in self.accounts if a.name != account.name)
        return UsersFile(tuple(sorted((*others, account), key=lambda a: a.name)))

    def without(self, name: str) -> UsersFile:
        return UsersFile(tuple(a for a in self.accounts if a.name != name))


def new_account(name: str, *, admin: bool = False, folder_id: str | None = None) -> tuple[Account, str]:
    """A new account and its access code (the code is returned once and never stored).

    The account gets a new, empty folder unless ``folder_id`` names an existing one."""
    if folder_id is not None and not valid_folder_id(folder_id):
        raise UsageError(f"invalid folder id {folder_id!r}: it has 32 hexadecimal digits")
    if not valid_user_name(name):
        raise UsageError(
            f"invalid user name {name!r}: use lower-case letters, digits, '.', '_' or '-' "
            "(at most 64 characters, starting with a letter or digit)"
        )
    token = new_token()
    folder = folder_id if folder_id is not None else new_folder_id()
    account = Account(
        name=name, token_hash=hash_token(token), lookup=token_lookup(token), admin=admin, folder_id=folder
    )
    return account, token


def load_users(path: Path) -> UsersFile:
    """Read a users file; a missing file has no accounts."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return UsersFile()
    except OSError as exc:
        raise ConfigError(f"cannot read the users file {path}: {exc.strerror or 'read error'}") from None
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"the users file {path} is not valid TOML: {exc}") from None
    users = data.get("users", {})
    unknown = sorted(set(data) - {"users"})
    if unknown or not isinstance(users, Mapping):
        raise ConfigError(f"the users file {path} may only contain [users.<name>] tables")
    accounts: list[Account] = []
    for name, entry in users.items():
        if not isinstance(name, str) or not valid_user_name(name) or not isinstance(entry, Mapping):
            raise ConfigError(f"the users file {path} has an invalid user entry {name!r}")
        token_hash, lookup, admin = entry.get("token_hash"), entry.get("lookup"), entry.get("admin", False)
        folder = entry.get("folder")
        extra = sorted(set(entry) - {"token_hash", "lookup", "admin", "folder"})
        if (
            extra
            or (folder is not None and (not isinstance(folder, str) or not valid_folder_id(folder)))
            or not isinstance(token_hash, str)
            or not token_hash.startswith("scrypt$")
            or not isinstance(lookup, str)
            or not _LOOKUP.fullmatch(lookup)
            or not isinstance(admin, bool)
        ):
            raise ConfigError(
                f"the users file {path} has an invalid entry for {name!r}: it needs token_hash, "
                "lookup, admin and folder only (add users with 'citeproof users add')"
            )
        accounts.append(
            Account(name=name, token_hash=token_hash, lookup=lookup, admin=admin, folder_id=folder)
        )
    ids = [a.account_id for a in accounts]
    if len(set(ids)) != len(ids):
        raise ConfigError(f"the users file {path} gives one folder to two accounts")
    return UsersFile(tuple(sorted(accounts, key=lambda a: a.name)))


def _toml_text(users: UsersFile) -> str:
    lines = [_HEADER]
    for a in users.accounts:
        lines.append(f'\n[users."{a.name}"]\n')
        lines.append(f"admin = {'true' if a.admin else 'false'}\n")
        if a.folder_id is not None:
            lines.append(f'folder = "{a.folder_id}"\n')
        lines.append(f'lookup = "{a.lookup}"\n')
        lines.append(f'token_hash = "{a.token_hash}"\n')
    return "".join(lines)


def save_users(path: Path, users: UsersFile) -> None:
    """Write the users file atomically, readable by its owner only."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    data = _toml_text(users).encode("utf-8")
    try:
        fd = os.open(tmp, new_file_flags(), stat.S_IRUSR | stat.S_IWUSR)
        try:
            os.write(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise ConfigError(f"cannot write the users file {path}: {exc.strerror or 'write error'}") from None


# ----------------------------------------------------------------------------- folders
def private_folder(path: Path) -> Path:
    """Create ``path`` (and its parents) and make it readable by its owner only."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if stat.S_IMODE(path.stat().st_mode) != 0o700:
        path.chmod(0o700)
    return path


# ----------------------------------------------------------------------------- private sessions
def session_key(workspace: Path) -> bytes:
    """The key that signs private-session ids, made once and kept in ``<workspace>/.sessions``
    (owner-only), so that sessions survive a restart of the server."""
    folder = private_folder(workspace / SESSIONS_DIR)
    path = folder / _SESSION_KEY
    try:
        fd = os.open(path, new_file_flags(), stat.S_IRUSR | stat.S_IWUSR)
    except FileExistsError:
        pass
    except OSError as exc:
        raise ConfigError(f"cannot create the session key {path}: {exc.strerror or 'write error'}") from None
    else:
        try:
            os.write(fd, secrets.token_bytes(_KEY_BYTES))
            os.fsync(fd)
        finally:
            os.close(fd)
    try:
        key = path.read_bytes()
    except OSError as exc:
        raise ConfigError(f"cannot read the session key {path}: {exc.strerror or 'read error'}") from None
    if len(key) != _KEY_BYTES:
        raise ConfigError(f"the session key {path} is damaged: delete it (every private session then ends)")
    return key


def _session_mac(key: bytes, session_id: str) -> str:
    return _b64(hmac.new(key, _SIGN_DOMAIN + session_id.encode("ascii"), hashlib.sha256).digest())


def sign_session(key: bytes, session_id: str) -> str:
    """The cookie value of a private session: its id and a signature under the server's key."""
    return f"{session_id}.{_session_mac(key, session_id)}"


def signed_session_id(key: bytes, value: str) -> str | None:
    """The session id of a cookie value the server signed (``None`` for any other value)."""
    session_id, sep, mac = value.partition(".")
    if not sep or not valid_session_id(session_id) or not _SESSION_ID.fullmatch(mac):
        return None
    return session_id if hmac.compare_digest(mac, _session_mac(key, session_id)) else None


def new_session_id() -> str:
    """A new private-session id (256 random bits, 43 URL-safe characters)."""
    return secrets.token_urlsafe(32)


def valid_session_id(value: str) -> bool:
    return _SESSION_ID.fullmatch(value) is not None


def session_tenant_id(session_id: str) -> str:
    """The folder name of a private session: a hash of its id (the id is never stored)."""
    return hashlib.sha256(_SESSION_DOMAIN + session_id.encode("ascii")).hexdigest()[:32]


def touch_session(folder: Path, now: datetime, *, every: timedelta = timedelta(hours=1)) -> bool:
    """Record that a private session was used, at most once per ``every`` and only for an
    existing folder; True when the record was written."""
    if not folder.is_dir():
        return False
    marker = folder / _LAST_USED
    stamp = now.timestamp()
    try:
        if marker.is_file() and stamp - marker.stat().st_mtime < every.total_seconds():
            return False
        marker.touch()
        os.utime(marker, (stamp, stamp))
    except OSError:
        return False
    return True


@dataclass(frozen=True)
class SessionFolder:
    """The folder of one private session and when it was last used."""

    path: Path
    last_used: datetime


def _last_used(folder: Path) -> float:
    marker = folder / _LAST_USED
    try:
        return marker.stat().st_mtime if marker.is_file() else folder.stat().st_mtime
    except OSError:
        return 0.0


def session_folders(workspace: Path) -> Iterator[SessionFolder]:
    """The private-session folders below ``workspace``, sorted by name (symbolic links are skipped)."""
    root = workspace / SESSIONS_DIR
    if not root.is_dir() or root.is_symlink():
        return
    for child in sorted(root.iterdir()):
        if child.is_symlink() or not child.is_dir() or not _TENANT_ID.fullmatch(child.name):
            continue
        yield SessionFolder(child, datetime.fromtimestamp(_last_used(child), tz=UTC))


def remove_session_folder(workspace: Path, folder: Path) -> None:
    """Delete one private-session folder (only a real folder directly below ``<workspace>/.sessions``)."""
    root = (workspace / SESSIONS_DIR).resolve()
    if folder.is_symlink() or folder.resolve().parent != root or not _TENANT_ID.fullmatch(folder.name):
        raise UsageError(f"{folder} is not a private-session folder of {workspace}")
    shutil.rmtree(folder)


def expired(folders: Iterable[SessionFolder], now: datetime, days: int) -> tuple[SessionFolder, ...]:
    """The folders last used more than ``days`` days before ``now``."""
    limit = now - timedelta(days=days)
    return tuple(f for f in folders if f.last_used < limit)
