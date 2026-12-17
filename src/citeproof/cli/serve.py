"""``citeproof serve``: the web UI and the REST API on this computer.

The server binds to ``127.0.0.1`` by default, so only this computer can reach it. Another
address must be given explicitly with ``--host`` and prints a warning, because the API can
read the projects it serves. Who may see what on such a server:

* ``--users FILE`` (accounts): each person signs in with their own access code (made by
  ``citeproof users add``) and sees only their own projects and runs.
* ``--private-sessions``, and the default of a server on another address without a token
  (outside a container): each browser gets a private workspace kept by a cookie.
* ``--token`` (or ``CITEPROOF_SERVE_TOKEN``, which keeps it out of the process list) without
  the above: everyone who knows the token shares one workspace. The server says so when it
  starts.

The projects served are the folders named with ``--project-root`` and ``--project``, the
current folder when it holds a paper (a ``.bib``, ``.tex``, ``.bbl``, ``.bcf`` or ``.aux``
file, ``citeproof.toml`` or ``.citeproof``), and the projects in the workspace folder. With
accounts or private sessions, the named folders are seen by administrators only, or read-only
by everyone with ``--shared-project``.

The server needs the optional web packages (``pipx install "citeproof[api]"``); without them
the command says so and exits with status 2.
"""

from __future__ import annotations

import importlib
import ipaddress
import os
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Final

import typer
from pydantic import SecretStr

from citeproof.adapters.accounts import load_users
from citeproof.cli.common import Console, GlobalOptions, command_hiding
from citeproof.cli.config import admin_root
from citeproof.cli.users import USERS_ENV
from citeproof.errors import ConfigError, InputError, UsageError

__all__ = ["DEFAULT_HOST", "DEFAULT_PORT", "SERVE_HELP", "is_loopback", "register"]

DEFAULT_HOST: Final = "127.0.0.1"
DEFAULT_PORT: Final = 8000
TOKEN_ENV: Final = "CITEPROOF_SERVE_TOKEN"  # noqa: S105 - a variable name, not a secret
#: Comma-separated host names a non-loopback server without a token answers (no DNS rebinding).
ALLOWED_HOSTS_ENV: Final = "CITEPROOF_ALLOWED_HOSTS"
#: Set by the container image: the published port is chosen outside, with ``docker run -p``.
CONTAINER_ENV: Final = "CITEPROOF_IN_CONTAINER"

SERVE_HELP: Final = f"""Start the REST API (and the web UI, when installed) on this computer.

By default the server listens on {DEFAULT_HOST} (this computer only). Open the printed address
in a browser; stop the server with Ctrl+C. With --offline, runs started through the server
never contact a registry.

\b
Examples:
  citeproof serve
  citeproof serve --port 9000 --project ../other-paper
  citeproof serve --host 0.0.0.0 --users serve-users.toml
  citeproof serve --host 0.0.0.0 --private-sessions
  citeproof serve --host 0.0.0.0 --token "$(openssl rand -hex 16)"

On another address, choose who sees what: --users gives each person an account and a private
workspace ('citeproof users add NAME' makes the access codes); --private-sessions (the default
there without --token) gives each browser a private workspace but does not check who anyone
is, so anyone who reaches the server can start checks (at most 3 waiting at a time per
browser); --token alone lets everyone who knows the token share one workspace.
"""

_INSTALL_HINT: Final = 'the web server needs the optional packages: pipx install "citeproof[api]"'


def is_loopback(host: str) -> bool:
    """True for addresses only this computer can reach (``127.0.0.0/8``, ``::1``, ``localhost``)."""
    name = host.strip().strip("[]").lower()
    if name == "localhost":
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def _api() -> Any:
    try:
        return importlib.import_module("citeproof.api.app")
    except ImportError as exc:
        raise ConfigError(f"{_INSTALL_HINT} ({exc.name or 'a module'} is missing)") from None


def build_app(
    *,
    roots: list[Path],
    token: str | None,
    host: str,
    port: int,
    host_explicit: bool,
    workspace: Path | None,
    offline: bool = False,
    allowed_hosts: tuple[str, ...] = (),
    users_file: Path | None = None,
    private_sessions: bool = False,
    share_projects: bool = False,
    secure_cookies: bool = False,
) -> Any:
    """The ASGI application of the REST API and web UI (it opens and closes its own services)."""
    api = _api()
    settings = api.ApiSettings(
        host=host,
        port=port,
        host_explicit=host_explicit,
        token=SecretStr(token) if token else None,
        roots=tuple(roots),
        workspace=workspace,
        offline=offline,
        allowed_hosts=allowed_hosts,
        users_file=users_file,
        private_sessions=private_sessions,
        share_projects=share_projects,
        secure_cookies=secure_cookies,
    )
    return api.create_app(settings)


def _run_server(app: Any, host: str, port: int) -> None:
    try:
        import uvicorn
    except ImportError:
        raise ConfigError(f"{_INSTALL_HINT} (uvicorn is missing)") from None
    uvicorn.run(
        app,
        host=host,
        port=port,
        log_level="warning",
        access_log=False,
        server_header=False,
        proxy_headers=False,
    )


#: Replaced by tests so that no real server starts.
run_server: Callable[[Any, str, int], None] = _run_server


#: Run options that apply to one run, not to a server (refused below, and kept out of the help).
_RUN_ONLY: Final = ("replay", "strict", "as_of", "dry_run", "no_store", "out", "formats")


@command_hiding(*_RUN_ONLY)
def serve(
    host: Annotated[
        str | None,
        typer.Option(
            "--host", help="Address to listen on; anything but 127.0.0.1 exposes the server.", metavar="ADDR"
        ),
    ] = None,
    port: Annotated[int, typer.Option("--port", help="Port to listen on.", metavar="PORT")] = DEFAULT_PORT,
    token: Annotated[
        str | None,
        typer.Option(
            "--token",
            help=f"Require this bearer token on every request (or set {TOKEN_ENV}).",
            metavar="TOKEN",
            envvar=TOKEN_ENV,
            show_envvar=False,
            show_default=False,
        ),
    ] = None,
    project: Annotated[
        list[Path] | None,
        typer.Option(
            "--project",
            help="Also serve this project folder (repeatable).",
            metavar="DIR",
            show_default=False,
        ),
    ] = None,
    workspace: Annotated[
        Path | None,
        typer.Option(
            "--workspace",
            help="Folder in which the web UI creates new projects (and lists the ones there).",
            metavar="DIR",
            show_default=False,
        ),
    ] = None,
    allowed_host: Annotated[
        list[str] | None,
        typer.Option(
            "--allowed-host",
            help=(
                "With --host on another address and no token: answer only requests addressed to "
                f"this host name (repeatable; or set {ALLOWED_HOSTS_ENV}, comma-separated)."
            ),
            metavar="NAME",
            show_default=False,
        ),
    ] = None,
    users: Annotated[
        Path | None,
        typer.Option(
            "--users",
            help="Give each person an account and a private workspace; FILE is made with "
            f"'citeproof users add' (or set {USERS_ENV}).",
            metavar="FILE",
            envvar=USERS_ENV,
            show_envvar=False,
            show_default=False,
        ),
    ] = None,
    private_sessions: Annotated[
        bool,
        typer.Option(
            "--private-sessions",
            help="Give each browser a private workspace kept by a cookie (the default on another "
            "address without --token or --users). This keeps browsers apart; it does not check who "
            "anyone is.",
        ),
    ] = False,
    shared_project: Annotated[
        bool,
        typer.Option(
            "--shared-project",
            help="With accounts or private sessions: everyone sees the --project folders, read-only "
            "(otherwise only administrators see them).",
        ),
    ] = False,
    secure_cookies: Annotated[
        bool,
        typer.Option(
            "--secure-cookies",
            help="Mark cookies Secure (for a server reached through an HTTPS proxy).",
        ),
    ] = False,
    *,
    g: GlobalOptions,
) -> None:
    """Start the web UI and the REST API on this computer."""
    if not 1 <= port <= 65535:
        raise UsageError(f"--port {port}: use a number from 1 to 65535")
    ignored = [
        name
        for name, given in (
            ("--replay", g.replay is not None),
            ("--strict", g.strict),
            ("--as-of", g.as_of is not None),
            ("--dry-run", g.dry_run),
            ("--no-store", g.no_store),
            ("--out", g.out is not None),
            ("--format", bool(g.formats)),
        )
        if given
    ]
    if ignored:
        raise UsageError(
            f"serve does not take {', '.join(ignored)}: each run started through the server chooses "
            "its own mode, date and report formats (only --offline applies to the whole server)"
        )
    explicit = host is not None
    address = (host if host is not None else DEFAULT_HOST).strip()
    if not address:
        raise UsageError("--host needs an address, e.g. 127.0.0.1")
    here = admin_root(g)
    # the current folder is served when it was named or holds a paper; an unrelated folder (for
    # example the home folder of someone who started the program by double-clicking) is not
    found_here = g.project_root is None and looks_like_project(here)
    roots = [here] if g.project_root is not None or found_here else []
    for p in project or ():
        roots.append(_folder(p, "project folder"))
    space = _folder(workspace, "workspace folder") if workspace is not None else None
    c = Console.for_options(g)
    allowed = tuple(allowed_host or ()) + tuple(
        name for name in os.environ.get(ALLOWED_HOSTS_ENV, "").split(",") if name.strip()
    )
    in_container = bool(os.environ.get(CONTAINER_ENV))
    users_file = _users_file(users) if users is not None else None
    if users_file is not None and token:
        raise UsageError(
            "--users and --token do not go together: with accounts, each person has an access code"
        )
    if users_file is not None and private_sessions:
        raise UsageError("--users and --private-sessions do not go together: choose one of them")
    exposed = not is_loopback(address)
    # a server other computers reach, without a token or accounts: every browser gets its own
    # workspace, so nobody sees the projects of someone else
    private = private_sessions or (exposed and not token and users_file is None and not in_container)
    if exposed and in_container:
        c.note(
            "CiteProof listens on every address inside this container. Publish its port on this "
            f"computer only (docker run -p 127.0.0.1:{port}:{port}, as compose.yaml does), or protect "
            f"it with {TOKEN_ENV}."
        )
    elif exposed:
        c.note(
            f"{c.style('warning:', 'warning', err=True)} listening on {address} makes the server reachable "
            "from other computers; it can read the projects it serves."
        )
        if not token and users_file is None:
            c.note(
                f"  Anyone who reaches it can start checks: protect it with --users or --token "
                f"({TOKEN_ENV}), or use the default --host {DEFAULT_HOST}."
            )
    if users_file is not None:
        c.note(
            f"  Accounts from {users_file}: each person signs in with their own access code and sees "
            "only their own projects and runs."
        )
    elif private:
        c.note(
            "  Private sessions: each browser gets its own workspace, kept by a cookie (clearing the "
            "cookies loses access to it). Remove old ones with 'citeproof serve-cleanup'. Sessions do "
            "not check who anyone is: use --users to let only named people in."
        )
    elif token and exposed:
        c.note(
            f"{c.style('warning:', 'warning', err=True)} this server is shared: everyone who knows the "
            "token sees every project and run. Use --users to give each person a private workspace."
        )
    if private and not shared_project and found_here:
        # private sessions have no administrators: a folder found here would be shown to nobody
        roots.remove(here)
    if (users_file is not None or private) and roots:
        if shared_project:
            c.note("  The project folders served are visible to everyone, read-only (--shared-project).")
        elif private:
            c.note(
                "  The project folders named are not shown to anyone: private sessions have no "
                "administrators. Add --shared-project to show them to everyone, read-only."
            )
        else:
            c.note("  The project folders served are visible to administrators only.")
    if exposed and not token and allowed:
        c.note(f"  It answers only requests addressed to {', '.join(sorted(set(allowed)))}.")
    app = build_app(
        roots=sorted(set(roots)),
        token=token,
        host=address,
        port=port,
        host_explicit=explicit,
        workspace=space,
        offline=g.offline,
        allowed_hosts=allowed,
        users_file=users_file,
        private_sessions=private,
        share_projects=shared_project,
        secure_cookies=secure_cookies,
    )
    shown = f"[{address}]" if ":" in address and not address.startswith("[") else address
    if in_container and not is_loopback(address):
        # the address inside the container is not the one to open: the port is published outside
        c.out(
            "CiteProof is running. Open http://127.0.0.1:<port>/ in your browser, with the port you "
            f"published (-p 127.0.0.1:<port>:{port}; {port} with compose.yaml)."
        )
        if g.offline:
            c.out("  Offline: runs started here never contact a registry.")
        c.out(c.style("Press Ctrl+C to stop.", "muted"))
        run_server(app, address, port)
        return
    # in private sessions without --shared-project, nobody sees the folders: none is served
    n = 0 if private and not shared_project else len(set(roots))
    folders = f"{n} project folder{'s' if n != 1 else ''}"
    if getattr(getattr(app, "state", None), "web_modules", ("web",)):
        if n:
            c.out(f"CiteProof is serving {folders} at http://{shown}:{port}/")
        else:
            c.out(f"CiteProof is running at http://{shown}:{port}/ (add the files of a paper there)")
    else:
        # this installation has the REST API only: name it instead of pointing at an empty page
        c.out(f"CiteProof is serving the REST API for {folders} at http://{shown}:{port}/api/v1/")
        c.out(f"  OpenAPI document: http://{shown}:{port}/api/v1/openapi.json")
    if g.offline:
        c.out("  Offline: runs started here never contact a registry.")
    c.out(c.style("Press Ctrl+C to stop.", "muted"))
    run_server(app, address, port)


#: Files that make a folder a paper's project folder (besides ``citeproof.toml`` and ``.citeproof``).
_PROJECT_SUFFIXES = frozenset({".bib", ".tex", ".bbl", ".bcf", ".aux"})


def looks_like_project(folder: Path) -> bool:
    """True when ``folder`` has a CiteProof configuration or state, or a bibliography or LaTeX
    file at its top level (only the folder itself is listed, never its subfolders)."""
    if (folder / "citeproof.toml").is_file() or (folder / ".citeproof").is_dir():
        return True
    try:
        return any(p.suffix.lower() in _PROJECT_SUFFIXES and p.is_file() for p in folder.iterdir())
    except OSError:
        return False


def _users_file(raw: Path) -> Path:
    """The users file of ``--users``: it must exist and name at least one account."""
    expanded = Path(os.path.expanduser(os.fspath(raw)))
    full = (expanded if expanded.is_absolute() else Path.cwd() / expanded).resolve()
    if not full.is_file():
        raise InputError(
            f"users file {raw} does not exist",
            hint=f"Create it with 'citeproof users add NAME --users {raw}'.",
        )
    if not load_users(full).accounts:
        raise InputError(
            f"users file {raw} has no accounts",
            hint=f"Add one with 'citeproof users add NAME --users {raw}'.",
        )
    return full


def _folder(raw: Path, what: str) -> Path:
    expanded = Path(os.path.expanduser(os.fspath(raw)))
    full = (expanded if expanded.is_absolute() else Path.cwd() / expanded).resolve()
    if not full.is_dir():
        raise InputError(
            f"{what} {raw} does not exist", hint="Create the folder first or choose an existing one."
        )
    return full


def register(app: typer.Typer) -> None:
    app.command("serve", help=SERVE_HELP)(serve)
