"""``citeproof users add | list | remove`` and ``citeproof serve-cleanup``: people on a shared server.

A server that other computers reach (``citeproof serve --host ...``) can give each person a
private workspace:

* With a users file (``citeproof serve --users FILE``), each person signs in with their own
  access code. ``users add NAME`` makes a strong random code, prints it once and keeps only a
  salted hash of it; ``users list`` shows the accounts; ``users remove NAME`` deletes an
  account. Its projects stay on disk, but a new account never inherits them, even under the
  same name: ``users add NAME --reuse-folder ID`` gives an earlier account's folder back on
  purpose.
* Without a users file, ``citeproof serve --private-sessions`` gives each browser a private
  workspace kept by a cookie (this keeps browsers apart; it does not say who anyone is).
  ``serve-cleanup`` deletes the workspaces of sessions older than their lifetime.
"""

from __future__ import annotations

import os
from datetime import UTC, timedelta
from pathlib import Path
from typing import Annotated, Final

import typer

from citeproof.adapters.accounts import (
    SESSIONS_DIR,
    empty_trash,
    expired,
    load_users,
    new_account,
    read_session_lifetime,
    remove_session_folder,
    revoke_session,
    runs_a_check,
    save_users,
    session_folders,
)
from citeproof.adapters.clock import SystemClock
from citeproof.adapters.platform import user_data_dir
from citeproof.cli.common import Console, GlobalOptions, command
from citeproof.cli.config import print_table
from citeproof.errors import UsageError
from citeproof.pipeline.tenancy import DEFAULT_SESSION_DAYS, lifetime_text

__all__ = ["USERS_ENV", "USERS_HELP", "default_users_file", "register"]

#: Environment variable naming the users file (used by ``serve`` and ``users``).
USERS_ENV: Final = "CITEPROOF_SERVE_USERS"

USERS_HELP: Final = f"""Manage the accounts of a shared server (citeproof serve --users FILE).

Each account gets a private workspace: people see only their own projects and runs. The
users file keeps only a salted hash of each access code; 'users add' prints the code once.
The file is FILE given with --users, else ${USERS_ENV}, else serve-users.toml in the CiteProof
data folder.

Each account gets a new, empty folder, so a person given the name of a removed account does
not see that account's projects. To give a removed account's projects to a new account on
purpose, pass the folder id that 'users remove' printed: users add NAME --reuse-folder ID.

\b
Examples:
  citeproof users add alice
  citeproof users add bob --admin
  citeproof users list
  citeproof users remove alice
"""

CLEANUP_HELP: Final = f"""Delete expired private-session workspaces.

A server started with --private-sessions keeps each browser's projects in a folder below the
workspace. The running server deletes them itself after their lifetime (--session-hours); this
command does the same from a scheduled job, or after the server has stopped: it removes the
folders of sessions unused for more than --older-than-hours hours, or --older-than days.
Without either it uses the lifetime the server was last started with (recorded in the
workspace), else {DEFAULT_SESSION_DAYS} days. With --dry-run it only lists them.

\b
Examples:
  citeproof serve-cleanup --dry-run
  citeproof serve-cleanup --workspace /srv/citeproof/workspace
  citeproof serve-cleanup --older-than 30 --workspace /srv/citeproof
  citeproof serve-cleanup --older-than-hours 2 --workspace /srv/citeproof
"""

_FileOption = Annotated[
    Path | None,
    typer.Option(
        "--users",
        help=f"The users file (default: ${USERS_ENV}, else serve-users.toml in the data folder).",
        metavar="FILE",
        show_default=False,
    ),
]


def default_users_file() -> Path:
    """The users file used when none is named: ``$CITEPROOF_SERVE_USERS``, else
    ``serve-users.toml`` in the per-user data folder."""
    named = os.environ.get(USERS_ENV, "").strip()
    if named:
        return Path(os.path.expanduser(named))
    data = user_data_dir(os.environ)
    if data is None:
        raise UsageError("there is no place for the users file: name one with --users FILE")
    return data / "serve-users.toml"


def _file(path: Path | None) -> Path:
    chosen = path if path is not None else default_users_file()
    expanded = Path(os.path.expanduser(os.fspath(chosen)))
    return expanded if expanded.is_absolute() else Path.cwd() / expanded


@command
def add(
    name: Annotated[str, typer.Argument(help="The user name (lower-case letters, digits, '.', '_', '-').")],
    admin: Annotated[
        bool,
        typer.Option(
            "--admin",
            help="An administrator also sees the project folders the server was started with, "
            "and the settings page.",
        ),
    ] = False,
    reuse_folder: Annotated[
        str | None,
        typer.Option(
            "--reuse-folder",
            help="Give the account the folder (and so the projects) of an earlier account: the "
            "folder id that 'users remove' printed.",
            metavar="ID",
            show_default=False,
        ),
    ] = None,
    users: _FileOption = None,
    *,
    g: GlobalOptions,
) -> None:
    """Add an account and print its access code once."""
    c = Console.for_options(g)
    path = _file(users)
    current = load_users(path)
    existing = current.get(name)
    if existing is not None:
        raise UsageError(
            f"there is already an account {name!r} in {path}",
            hint=f"To give {name} a new access code and keep its projects, run "
            f"'citeproof users remove {name}' and then "
            f"'citeproof users add {name} --reuse-folder {existing.account_id}'.",
        )
    folder = reuse_folder.strip().lower() if reuse_folder is not None else None
    if folder is not None:
        holder = current.by_id(folder)
        if holder is not None:
            raise UsageError(f"the folder {folder} belongs to the account {holder.name!r}")
    account, token = new_account(name, admin=admin, folder_id=folder)
    save_users(path, current.with_account(account))
    c.note(f"Added {'administrator' if admin else 'account'} {name} to {path}.")
    if folder is not None:
        c.note(f"The account uses the existing folder .users/{folder} of the server workspace.")
    c.note("The access code is shown only now; CiteProof keeps only a hash of it:")
    typer.echo(token)  # printed even with --quiet: it cannot be shown again


@command
def list_users(users: _FileOption = None, *, g: GlobalOptions) -> None:
    """List the accounts (names and roles; the access codes are never stored)."""
    c = Console.for_options(g)
    path = _file(users)
    accounts = load_users(path).accounts
    if not accounts:
        c.out(f"No accounts in {path}. Add one with 'citeproof users add NAME'.")
        return
    print_table(
        c,
        ["name", "role", "account id"],
        [[a.name, "administrator" if a.admin else "user", a.account_id] for a in accounts],
    )


@command
def remove(
    name: Annotated[str, typer.Argument(help="The user name.")],
    users: _FileOption = None,
    *,
    g: GlobalOptions,
) -> None:
    """Remove an account; its projects stay on disk."""
    c = Console.for_options(g)
    path = _file(users)
    current = load_users(path)
    account = current.get(name)
    if account is None:
        raise UsageError(f"there is no account {name!r} in {path}")
    save_users(path, current.without(name))
    c.out(
        f"Removed {name}. Its signed-in sessions end with their next request; its projects stay "
        f"in the folder .users/{account.account_id} of the server workspace. A new account does "
        f"not get them, even under the same name, unless it is added with "
        f"--reuse-folder {account.account_id}."
    )


def _workspace(raw: Path | None) -> Path:
    if raw is not None:
        expanded = Path(os.path.expanduser(os.fspath(raw)))
        return (expanded if expanded.is_absolute() else Path.cwd() / expanded).resolve()
    from citeproof.api.app import default_workspace

    return default_workspace(os.environ)


#: How long past its lifetime serve-cleanup keeps a workspace whose check is marked running
#: (longer than any check may run on a server many people use).
_RUNNING_GRACE: Final = timedelta(hours=1)


@command
def serve_cleanup(
    older_than: Annotated[
        int | None,
        typer.Option(
            "--older-than",
            help=(
                "Remove sessions unused for more than this many days (default: the lifetime the "
                f"server was last started with, else {DEFAULT_SESSION_DAYS} days)."
            ),
            metavar="DAYS",
            show_default=False,
        ),
    ] = None,
    older_than_hours: Annotated[
        int | None,
        typer.Option(
            "--older-than-hours",
            help="Remove sessions unused for more than this many hours (instead of --older-than).",
            metavar="HOURS",
            show_default=False,
        ),
    ] = None,
    workspace: Annotated[
        Path | None,
        typer.Option(
            "--workspace",
            help="The workspace folder given to 'citeproof serve' (default: the CiteProof data folder).",
            metavar="DIR",
            show_default=False,
        ),
    ] = None,
    *,
    g: GlobalOptions,
) -> None:
    """Delete expired private-session workspaces."""
    if older_than is not None and older_than_hours is not None:
        raise UsageError("give --older-than (days) or --older-than-hours, not both")
    if older_than is not None and older_than < 1:
        raise UsageError("--older-than needs at least 1 day")
    if older_than_hours is not None and older_than_hours < 1:
        raise UsageError("--older-than-hours needs at least 1 hour")
    c = Console.for_options(g)
    space = _workspace(workspace)
    if older_than_hours is not None:
        lifetime = timedelta(hours=older_than_hours)
    elif older_than is not None:
        lifetime = timedelta(days=older_than)
    else:
        # the lifetime the server promises its visitors: never delete earlier than it would
        recorded = read_session_lifetime(space)
        lifetime = recorded if recorded is not None else timedelta(days=DEFAULT_SESSION_DAYS)
    if not g.dry_run:
        empty_trash(space / SESSIONS_DIR)
    now = SystemClock().now().astimezone(UTC)
    old = expired(session_folders(space), now, lifetime=lifetime)
    if not old:
        c.out(f"No private session in {space} is older than {lifetime_text(lifetime)}.")
        return
    stamp = "%Y-%m-%d" if lifetime >= timedelta(days=1) else "%Y-%m-%d %H:%M UTC"
    removed = 0
    for folder in old:
        when = folder.last_used.strftime(stamp)
        if folder.last_used >= now - lifetime - _RUNNING_GRACE and runs_a_check(folder.path):
            # the server keeps a workspace with a running check in use; it removes it itself
            # once the check has ended (a check left marked running by a server that stopped
            # is removed after the grace time)
            c.out(f"kept {folder.path.name} (a check is running)")
            continue
        removed += 1
        if g.dry_run:
            c.out(f"would remove {folder.path.name} (last used {when})")
        else:
            # its cookie opens nothing again, and a request still under way re-creates nothing
            revoke_session(space, folder.path.name, now)
            remove_session_folder(space, folder.path)
            c.out(f"removed {folder.path.name} (last used {when})")
    verb = "Would remove" if g.dry_run else "Removed"
    c.note(f"{verb} {removed} private session{'s' if removed != 1 else ''} from {space}.")


def register(app: typer.Typer) -> None:
    sub = typer.Typer(help=USERS_HELP, no_args_is_help=True, rich_markup_mode=None)
    sub.command("add")(add)
    sub.command("list")(list_users)
    sub.command("remove")(remove)
    app.add_typer(sub, name="users")
    app.command("serve-cleanup", help=CLEANUP_HELP)(serve_cleanup)
