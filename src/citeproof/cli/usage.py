"""``citeproof usage show | reset | check``: the usage totals of a public server.

A server started with ``citeproof serve --usage-dir DIR`` keeps daily totals of visits,
page views and checks in ``DIR/usage.json`` (:mod:`citeproof.pipeline.usage`). These
commands read and manage that file. They need access to the folder itself, so only the
server's operator can run them (on the VM: ``sudo docker exec citeproof citeproof usage show
--dir /data/usage``). None of them needs the server stopped: they take the folder's lock,
and a running server adds only its new counts to what it finds at its next write.

* ``show`` prints the totals since counting started, one row per day for the last days, the
  page views per page and the month of the country database (``--json``: the file itself).
* ``reset --yes`` keeps the file as ``usage-before-reset-<time>.json`` and starts again,
  from today or from ``--since``. Without ``--yes`` it only says what it would do.
* ``check`` reads the file and the country database and says, in plain words, what is wrong
  with them (exit status 1).
"""

from __future__ import annotations

import datetime as dt
import os
from pathlib import Path
from typing import Annotated, Final

import typer

from citeproof.adapters.ip_country import DATABASE_FILE, IpCountryError, inspect_database, reader_available
from citeproof.adapters.usage_store import (
    USAGE_FILE,
    UsageDay,
    UsageStoreError,
    UsageTotals,
    read_totals,
    render_totals,
    reset,
)
from citeproof.cli.common import Console, GlobalOptions, command
from citeproof.cli.config import print_table
from citeproof.errors import StorageError, UsageError

__all__ = ["USAGE_HELP", "register"]

USAGE_DIR_ENV: Final = "CITEPROOF_USAGE_DIR"

USAGE_HELP: Final = """Read or reset the usage totals of a public server (citeproof serve --usage-dir).

\b
Examples:
  citeproof usage show --dir /srv/citeproof/usage
  citeproof usage show --dir /srv/citeproof/usage --days 7
  citeproof usage show --dir /srv/citeproof/usage --json
  citeproof usage check --dir /srv/citeproof/usage
  citeproof usage reset --dir /srv/citeproof/usage --yes

The totals hold dates, country codes, page addresses and numbers only: no address, no user
agent and nothing else about a visitor.
"""

_DirOption = Annotated[
    Path | None,
    typer.Option(
        "--dir",
        help=f"The server's usage folder (--usage-dir; or set {USAGE_DIR_ENV}).",
        metavar="DIR",
        envvar=USAGE_DIR_ENV,
        show_envvar=False,
        show_default=False,
    ),
]


def _folder(raw: Path | None) -> Path:
    if raw is None:
        raise UsageError(f"name the server's usage folder with --dir DIR (or set {USAGE_DIR_ENV})")
    expanded = Path(os.path.expanduser(os.fspath(raw)))
    full = expanded if expanded.is_absolute() else Path.cwd() / expanded
    if not full.is_dir():
        raise UsageError(f"usage folder {raw} does not exist")
    return full


def _read(folder: Path) -> UsageTotals | None:
    try:
        return read_totals(folder)
    except UsageStoreError as exc:
        raise StorageError(
            f"{folder / USAGE_FILE}: {exc}", hint="'citeproof usage check' explains it."
        ) from None


def _top(countries: dict[str, int], n: int = 5) -> str:
    ranked = sorted(countries.items(), key=lambda kv: (-kv[1], kv[0]))[:n]
    return " ".join(f"{code} {count}" for code, count in ranked) or "-"


def _plus(days: list[UsageDay]) -> UsageDay:
    out = UsageDay()
    for day in days:
        out = out.plus(day)
    return out


@command
def show(
    folder: _DirOption = None,
    days: Annotated[
        int, typer.Option("--days", help="Days listed one by one (the most recent).", metavar="N")
    ] = 30,
    as_json: Annotated[bool, typer.Option("--json", help="Print the totals file itself.")] = False,
    *,
    g: GlobalOptions,
) -> None:
    """Print the usage totals: since the start, per day, and per page."""
    if not 1 <= days <= 3660:
        raise UsageError(f"--days {days}: use a number from 1 to 3660")
    where = _folder(folder)
    c = Console.for_options(g)
    totals = _read(where)
    if totals is None:
        c.out(f"Nothing has been counted in {where} yet.")
        return
    if as_json:
        c.out(render_totals(totals).rstrip("\n"))
        return
    names = sorted(totals.days)
    whole = _plus([totals.days[d] for d in names])
    c.out(
        f"Usage totals since {totals.since} ({len(names)} day{'s' if len(names) != 1 else ''} with counts):"
    )
    c.out(
        f"  visits {whole.visits:,}, page views {whole.page_views:,}, "
        f"checks started {whole.checks_started:,}, finished {whole.checks_finished:,}, "
        f"failed or stopped {whole.checks_failed:,} "
        f"(through the REST API: {whole.checks_api:,})"
    )
    c.out(f"  visits by country: {_top(dict(whole.visit_countries), 10)}")
    c.out(f"  finished checks by country: {_top(dict(whole.check_countries), 10)}")
    shown = names[-days:]
    rows = [
        [
            day,
            f"{totals.days[day].visits:,}",
            f"{totals.days[day].page_views:,}",
            f"{totals.days[day].checks_started:,}",
            f"{totals.days[day].checks_finished:,}",
            f"{totals.days[day].checks_failed:,}",
            _top(dict(totals.days[day].visit_countries)),
        ]
        for day in reversed(shown)
    ]
    c.out("")
    print_table(
        c, ["DAY", "VISITS", "VIEWS", "STARTED", "FINISHED", "FAILED", "TOP COUNTRIES (VISITS)"], rows
    )
    pages = _plus([totals.days[d] for d in shown]).pages
    if pages:
        c.out("")
        ranked = sorted(pages.items(), key=lambda kv: (-kv[1], kv[0]))
        print_table(c, ["PAGE", f"VIEWS ({len(shown)} DAYS)"], [[p, f"{n:,}"] for p, n in ranked])
    months = sorted({geo for d in names if (geo := totals.days[d].geo) is not None})
    c.out("")
    c.out(f"Country database: {months[-1] if months else 'none used (every country is unknown)'}")
    capped = [d for d in names if totals.days[d].capped]
    if capped:
        c.out(f"Days whose visits are a lower bound (memory cap reached): {', '.join(capped)}")


@command
def reset_(
    folder: _DirOption = None,
    yes: Annotated[bool, typer.Option("--yes", help="Really start the totals again.")] = False,
    since: Annotated[
        str | None,
        typer.Option(
            "--since", help="First day of the new totals (default: today, UTC).", metavar="YYYY-MM-DD"
        ),
    ] = None,
    *,
    g: GlobalOptions,
) -> None:
    """Start the totals again (the former file is kept beside it)."""
    where = _folder(folder)
    c = Console.for_options(g)
    now = dt.datetime.now(dt.UTC)
    first = since if since is not None else now.date().isoformat()
    try:
        dt.date.fromisoformat(first)
    except ValueError:
        raise UsageError(f"--since {first}: use a date of the form YYYY-MM-DD") from None
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    if not yes:
        c.out(
            f"This would keep {where / USAGE_FILE} as usage-before-reset-{stamp}.json and start the totals "
            f"again from {first}. Add --yes to do it."
        )
        raise typer.Exit(2)
    try:
        backup = reset(where, first, stamp=stamp)
    except UsageStoreError as exc:
        raise StorageError(str(exc)) from None
    kept = f" The former totals are in {backup.name}." if backup is not None else ""
    c.out(f"The usage totals start again from {first}.{kept}")


@command
def check(folder: _DirOption = None, *, g: GlobalOptions) -> None:
    """Check the totals file and the country database (exit status 1 on a problem)."""
    where = _folder(folder)
    c = Console.for_options(g)
    problems: list[str] = []
    try:
        totals = read_totals(where)
    except UsageStoreError as exc:
        problems.append(
            f"{USAGE_FILE}: {exc}. The server counts nothing while the file is like this; fix it, or "
            "move it away to start the totals again ('citeproof usage reset --yes' keeps it as a backup)."
        )
    else:
        if totals is None:
            c.out(f"{USAGE_FILE}: nothing counted yet (it is written within a minute of the first count).")
        else:
            c.out(f"{USAGE_FILE}: valid, {len(totals.days)} days since {totals.since}.")
    database = where / DATABASE_FILE
    if not database.exists():
        c.out(
            f"{DATABASE_FILE}: missing, so every country is unknown. Get it with "
            f"'citeproof data fetch ip-country --dir {where}'."
        )
    else:
        try:
            info = inspect_database(database)
        except IpCountryError as exc:
            if not reader_available():
                c.out(f"{DATABASE_FILE}: present, but {exc}; every country is unknown.")
            else:
                problems.append(
                    f"{DATABASE_FILE}: {exc}. Fetch it again with 'citeproof data fetch ip-country'."
                )
        else:
            c.out(f"{DATABASE_FILE}: valid, {info.database_type} of {info.month}.")
    for line in problems:
        c.out(f"problem: {line}")
    if problems:
        raise typer.Exit(1)


def register(app: typer.Typer) -> None:
    sub = typer.Typer(
        name="usage",
        help=USAGE_HELP,
        no_args_is_help=True,
        add_completion=False,
        rich_markup_mode=None,
        context_settings={"help_option_names": ["-h", "--help"], "max_content_width": 100},
    )
    sub.command("show", help="Print the usage totals: since the start, per day, and per page.")(show)
    sub.command("reset", help="Start the totals again (the former file is kept beside it).")(reset_)
    sub.command("check", help="Check the totals file and the country database.")(check)
    # an operator's command: hidden from the short help, like the files it reads
    app.add_typer(sub, name="usage", hidden=True)
