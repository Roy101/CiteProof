"""``citeproof serve``: the web UI and the REST API on this computer.

The server binds to ``127.0.0.1`` by default, so only this computer can reach it. Another
address must be given explicitly with ``--host`` and prints a warning, because the API can
read the projects it serves. Who may see what on such a server:

* ``--users FILE`` (accounts): each person signs in with their own access code (made by
  ``citeproof users add``) and sees only their own projects and runs.
* ``--private-sessions``, and the default of a server on another address without a token
  (outside a container): each browser gets a private workspace kept by a cookie. The server
  deletes a workspace ``--session-hours`` hours after its last visit (default: 2 on another
  address, 90 days on this computer only), never while one of its checks is running.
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

import dataclasses
import importlib
import ipaddress
import os
import sys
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
from citeproof.pipeline.tenancy import DEFAULT_SESSION_DAYS, EXPOSED_SESSION_HOURS

__all__ = ["DEFAULT_HOST", "DEFAULT_PORT", "SERVE_HELP", "is_loopback", "register"]

DEFAULT_HOST: Final = "127.0.0.1"
DEFAULT_PORT: Final = 8000
TOKEN_ENV: Final = "CITEPROOF_SERVE_TOKEN"  # noqa: S105 - a variable name, not a secret
#: Comma-separated host names a non-loopback server without a token answers (no DNS rebinding).
ALLOWED_HOSTS_ENV: Final = "CITEPROOF_ALLOWED_HOSTS"
#: Set by the container image: the published port is chosen outside, with ``docker run -p``.
CONTAINER_ENV: Final = "CITEPROOF_IN_CONTAINER"
#: Folder of the public website in its server layout (``--site-dir``).
SITE_DIR_ENV: Final = "CITEPROOF_SITE_DIR"
#: Search-engine verification codes, written on the home page when the website is served.
GOOGLE_VERIFICATION_ENV: Final = "CITEPROOF_GOOGLE_SITE_VERIFICATION"
BING_VERIFICATION_ENV: Final = "CITEPROOF_BING_SITE_VERIFICATION"
#: Folder of the usage totals of a public server (``--usage-dir``).
USAGE_DIR_ENV: Final = "CITEPROOF_USAGE_DIR"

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
  citeproof serve --host 0.0.0.0 --private-sessions --session-hours 6
  citeproof serve --host 0.0.0.0 --token "$(openssl rand -hex 16)"

On another address, choose who sees what: --users gives each person an account and a private
workspace ('citeproof users add NAME' makes the access codes); --private-sessions (the default
there without --token) gives each browser a private workspace but does not check who anyone
is, so anyone who reaches the server can start checks (at most 3 waiting at a time per
browser); --token alone lets everyone who knows the token share one workspace.

The server deletes a private session's workspace {EXPOSED_SESSION_HOURS} hours after its last visit on
another address or behind a proxy (--session-hours changes it; {DEFAULT_SESSION_DAYS} days on this
computer only).
Workspaces of accounts stay until their owner deletes them. Everyone can delete their own checks
at once ("Delete my checks now" on the web pages, DELETE /api/v1/workspace).
"""

#: Default and largest --checks-per-address (the whole server holds 30 checks at most).
_PER_ADDRESS: Final = 10
_MAX_PER_ADDRESS: Final = 30
#: Longest --session-hours (400 days, the longest cookie lifetime browsers keep).
_MAX_SESSION_HOURS: Final = 400 * 24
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
    session_hours: int | None = None,
    hosted: bool = False,
    checks_per_address: int | None = None,
    site_dir: Path | None = None,
    google_site_verification: str | None = None,
    bing_site_verification: str | None = None,
    usage_dir: Path | None = None,
    trusted_proxies: tuple[str, ...] = (),
) -> Any:
    """The ASGI application of the REST API and web UI (it opens and closes its own services).
    ``hosted``: a public server with private sessions, which many people use at once; it gets
    the limits of :class:`~citeproof.pipeline.service_impl.HostedLimits` and a smaller upload
    limit. ``checks_per_address`` replaces the hosted limit of checks waiting or running
    from one network address."""
    api = _api()
    extra: dict[str, Any] = {}
    if hosted:
        from citeproof.pipeline.service_impl import HostedLimits

        limits = HostedLimits()
        if checks_per_address is not None:
            limits = dataclasses.replace(limits, max_per_address=checks_per_address)
        extra = {"hosted": limits, "max_upload_bytes": api.HOSTED_MAX_UPLOAD}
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
        session_hours=session_hours,
        site_dir=site_dir,
        google_site_verification=google_site_verification,
        bing_site_verification=bing_site_verification,
        usage_dir=usage_dir,
        trusted_proxies=trusted_proxies,
        **extra,
    )
    return api.create_app(settings)


def _run_server(app: Any, host: str, port: int) -> None:
    try:
        import uvicorn
    except ImportError:
        raise ConfigError(f"{_INSTALL_HINT} (uvicorn is missing)") from None
    uvicorn.run(app, host=host, port=port, **_api().uvicorn_options())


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
                "this host name; on 127.0.0.1: also answer this name, passed on by a proxy on this "
                f"computer (repeatable; or set {ALLOWED_HOSTS_ENV}, comma-separated)."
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
            "address, or with --allowed-host behind a proxy, without --token or --users). This keeps "
            "browsers apart; it does not check who anyone is.",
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
    session_hours: Annotated[
        int | None,
        typer.Option(
            "--session-hours",
            help=f"With private sessions: delete a browser's workspace this many hours after its last "
            f"visit (default {EXPOSED_SESSION_HOURS} on another address, {DEFAULT_SESSION_DAYS} days on this "
            "computer only). The session cookie lasts as long.",
            metavar="HOURS",
            show_default=False,
        ),
    ] = None,
    site_dir: Annotated[
        Path | None,
        typer.Option(
            "--site-dir",
            help="Also serve the public website built for this server (scripts/build_site.py --layout "
            f"server) at its own addresses beside the checker (or set {SITE_DIR_ENV}).",
            metavar="DIR",
            envvar=SITE_DIR_ENV,
            show_envvar=False,
            show_default=False,
        ),
    ] = None,
    checks_per_address: Annotated[
        int | None,
        typer.Option(
            "--checks-per-address",
            help="On a public server with private sessions behind a proxy that passes on X-Real-IP: "
            f"checks one network address may have waiting or running (default {_PER_ADDRESS}; a lab or "
            "campus network behind one address shares them).",
            metavar="N",
            show_default=False,
        ),
    ] = None,
    usage_dir: Annotated[
        Path | None,
        typer.Option(
            "--usage-dir",
            help="On a public server with private sessions behind a proxy that passes on X-Real-IP: "
            "count visits and checks as daily totals in this folder, without cookies and without "
            f"keeping any address (or set {USAGE_DIR_ENV}).",
            metavar="DIR",
            envvar=USAGE_DIR_ENV,
            show_envvar=False,
            show_default=False,
        ),
    ] = None,
    trusted_proxy: Annotated[
        list[str] | None,
        typer.Option(
            "--trusted-proxy",
            help="Believe the X-Real-IP header also from this address or network (repeatable), "
            "besides loopback: the gateway of the Docker bridge when nginx on the host reaches "
            "this server in a container. No other peer is believed.",
            metavar="ADDR",
            show_default=False,
        ),
    ] = None,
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
    # a server on 127.0.0.1 that answers a host name passed on by a proxy on this computer
    # (nginx) is as public as that name: it gets the same privacy defaults as one on another
    # address
    proxied = not exposed and bool(allowed) and not in_container
    public = exposed or proxied
    if session_hours is not None and not 1 <= session_hours <= _MAX_SESSION_HOURS:
        raise UsageError(f"--session-hours {session_hours}: use a number from 1 to {_MAX_SESSION_HOURS}")
    # a server other computers reach, without a token or accounts: every browser gets its own
    # workspace, so nobody sees the projects of someone else
    private = private_sessions or (public and not token and users_file is None and not in_container)
    if session_hours is not None and not private:
        raise UsageError("--session-hours applies to private sessions only (--private-sessions)")
    if checks_per_address is not None:
        if not 1 <= checks_per_address <= _MAX_PER_ADDRESS:
            raise UsageError(
                f"--checks-per-address {checks_per_address}: use a number from 1 to {_MAX_PER_ADDRESS}"
            )
        if not (private and public):
            raise UsageError(
                "--checks-per-address applies to a public server with private sessions only "
                "(--private-sessions with --host or --allowed-host)"
            )
    if usage_dir is not None:
        if sys.platform == "win32":
            raise UsageError("--usage-dir needs POSIX file locks: it is not available on Windows")
        if not (private and public):
            raise UsageError(
                "--usage-dir applies to a public server with private sessions only "
                "(--private-sessions with --host or --allowed-host)"
            )
    proxies: list[str] = []
    for given in trusted_proxy or ():
        try:
            network = ipaddress.ip_network(given.strip(), strict=False)
        except ValueError:
            raise UsageError(
                f"--trusted-proxy {given}: give an IP address or a network such as 172.17.0.1"
            ) from None
        proxies.append(str(network.network_address) if network.num_addresses == 1 else str(network))
    # the public name of a server many people use behind an HTTPS proxy (citeproof.usask.ca)
    public_name = next((h for h in allowed if not is_loopback(h.strip("[]"))), None)
    behind_proxy = public_name is not None and secure_cookies and private
    if exposed and in_container and behind_proxy:
        c.note(
            f"CiteProof serves https://{public_name}/ through the HTTPS proxy in front of "
            "this container; keep the container's port published on 127.0.0.1 only."
        )
    elif exposed and in_container:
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
        if session_hours is None and public:
            session_hours = EXPOSED_SESSION_HOURS
        kept = (
            f"{session_hours} hour{'s' if session_hours != 1 else ''}"
            if session_hours is not None
            else f"{DEFAULT_SESSION_DAYS} days"
        )
        c.note(
            "  Private sessions: each browser gets its own workspace, kept by a cookie (clearing the "
            f"cookies loses access to it). The server deletes a workspace {kept} after its last visit; "
            "everyone can delete their own at once. Sessions do not check who anyone is: use --users "
            "to let only named people in."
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
    elif not exposed and allowed and not in_container:
        c.note(
            f"  It also answers requests for {', '.join(sorted(set(allowed)))} that a proxy on this "
            "computer passes on."
        )
    site = _folder(site_dir, "website folder") if site_dir is not None else None
    usage = _usage_folder(usage_dir) if usage_dir is not None else None
    if usage is not None:
        for line in usage_notes(usage):
            c.note(line)
    if (usage is not None or checks_per_address is not None) and in_container and not proxies:
        c.note(
            "X-Real-IP is believed only from loopback: behind the Docker bridge, pass its gateway "
            "with --trusted-proxy (deploy/docker-run.sh does), or no visit and no address is seen."
        )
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
        session_hours=session_hours if private else None,
        hosted=private and public,
        checks_per_address=checks_per_address,
        site_dir=site,
        google_site_verification=os.environ.get(GOOGLE_VERIFICATION_ENV, "").strip() or None,
        bing_site_verification=os.environ.get(BING_VERIFICATION_ENV, "").strip() or None,
        usage_dir=usage,
        trusted_proxies=tuple(dict.fromkeys(proxies)),
    )
    shown = f"[{address}]" if ":" in address and not address.startswith("[") else address
    if in_container and not is_loopback(address) and behind_proxy:
        c.out(f"CiteProof is running for https://{public_name}/ (a server many people use).")
        if g.offline:
            c.out("  Offline: runs started here never contact a registry.")
        run_server(app, address, port)
        return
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


def usage_notes(folder: Path) -> list[str]:
    """What ``serve`` says at start-up about counting into ``folder``."""
    from citeproof.adapters.ip_country import DATABASE_FILE, IpCountryError, inspect_database

    lines = [f"  Counting visits and checks as daily totals in {folder} (no addresses kept)."]
    database = folder / DATABASE_FILE
    try:
        info = inspect_database(database)
    except IpCountryError as exc:
        hint = f"citeproof data fetch ip-country --dir {folder}"
        if not database.exists():
            lines.append(f"  Countries: unknown (no IP-to-country database in {folder}: {hint}).")
        else:
            lines.append(f"  Countries: unknown ({exc}).")
    else:
        lines.append(f"  Countries from the IP to Country Lite database by DB-IP ({info.month}), CC BY 4.0.")
    return lines


def _usage_folder(raw: Path) -> Path:
    """The folder of ``--usage-dir``, made (readable by this user only) when it is missing."""
    expanded = Path(os.path.expanduser(os.fspath(raw)))
    full = (expanded if expanded.is_absolute() else Path.cwd() / expanded).resolve()
    if not full.parent.is_dir():
        raise InputError(
            f"usage folder {raw}: its parent folder does not exist",
            hint="Create the folder first or choose an existing one.",
        )
    try:
        full.mkdir(mode=0o700, exist_ok=True)
    except OSError as exc:
        raise InputError(f"usage folder {raw} cannot be made ({type(exc).__name__})") from None
    if not full.is_dir():
        raise InputError(f"usage folder {raw} is not a folder")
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
