"""The usage totals of a public server: one small JSON file of daily totals.

``citeproof serve --usage-dir DIR`` keeps, in ``DIR``:

* ``usage.json``: the totals, canonical JSON (sorted keys, ``indent=1``, a trailing
  newline), mode 600. Its only content is dates, two-letter country codes, the addresses of
  the counted pages and non-negative integers: nothing that identifies anyone.
* ``usage.lock``: the lock of each read and write (``fcntl.flock``: exclusive to write,
  shared to read), so that ``citeproof usage show`` and ``reset`` work while the server runs.
* ``usage.server.lock``: held by the one server that counts into the folder. A second
  server on the same folder does not get it and counts nothing instead of mixing its totals
  into the first one's.

The server never overwrites the file with its own totals. It keeps the counts made since its
last write (deltas) and :func:`add_deltas` adds them to what the file holds at that moment,
so a ``reset`` made while the server runs is never undone. Each write goes to
``usage.json.tmp``, is flushed to disk and then renamed over the file, so an interrupted
write leaves the former file intact. A file that breaks the schema is never overwritten: it
raises :class:`UsageStoreError` and stays as it is for its operator to look at.

Counting needs POSIX file locks: on Windows every function raises :class:`UsageStoreError`.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import re
import sys
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, Final

__all__ = [
    "FORMAT",
    "LOCK_FILE",
    "MAX_PAGES",
    "SERVER_LOCK_FILE",
    "USAGE_FILE",
    "UsageDay",
    "UsageStoreError",
    "UsageTotals",
    "add_deltas",
    "hold_server_lock",
    "is_page_key",
    "parse_totals",
    "read_totals",
    "render_totals",
    "reset",
]

FORMAT: Final = 1
USAGE_FILE: Final = "usage.json"
LOCK_FILE: Final = "usage.lock"
SERVER_LOCK_FILE: Final = "usage.server.lock"
#: Most page addresses one day may hold (the website has about 30 pages).
MAX_PAGES: Final = 200

_DATE_RE: Final = re.compile(r"\d{4}-\d{2}-\d{2}")
_MONTH_RE: Final = re.compile(r"\d{4}-(0[1-9]|1[0-2])")
_COUNTRY_RE: Final = re.compile(r"[A-Z]{2}")
_PAGE_RE: Final = re.compile(
    r"/|/about|/(?:[a-z0-9][a-z0-9_-]*/)*[a-z0-9][a-z0-9._-]*\.html|/(?:[a-z0-9][a-z0-9_-]*/)+"
)
_COUNTERS: Final = (
    "checks_api",
    "checks_failed",
    "checks_finished",
    "checks_started",
    "page_views",
    "visits",
)
_DAY_KEYS: Final = frozenset({*_COUNTERS, "capped", "check_countries", "geo", "pages", "visit_countries"})
_TOP_KEYS: Final = frozenset({"days", "format", "since"})


class UsageStoreError(Exception):
    """The usage folder cannot be used: a file that breaks the schema, a lock held by another
    server, or a system without POSIX file locks. The message says which, in plain words."""


def is_page_key(path: str) -> bool:
    """Whether ``path`` has the shape of a counted page's address (``/``, ``/about``,
    ``/<name>.html``, ``/<folder>/``): never a free path or a query."""
    return len(path) <= 200 and _PAGE_RE.fullmatch(path) is not None


@dataclass(frozen=True)
class UsageDay:
    """The totals of one UTC day (or the counts to add to it: a delta has the same shape).

    ``visits`` and ``page_views`` follow the definitions of :mod:`citeproof.pipeline.usage`;
    ``visit_countries`` and ``check_countries`` split visits and finished checks by country
    (``ZZ``: unknown); ``capped`` says that the day's memory of visitor keys was full, so
    that ``visits`` is a lower bound; ``geo`` is the month of the country database used.
    """

    visits: int = 0
    page_views: int = 0
    checks_started: int = 0
    checks_finished: int = 0
    checks_failed: int = 0
    checks_api: int = 0
    visit_countries: Mapping[str, int] = field(default_factory=dict)
    check_countries: Mapping[str, int] = field(default_factory=dict)
    pages: Mapping[str, int] = field(default_factory=dict)
    capped: bool = False
    geo: str | None = None

    def is_empty(self) -> bool:
        """Whether nothing at all was counted (a delta with nothing to add)."""
        return self == UsageDay()

    def plus(self, other: UsageDay) -> UsageDay:
        """This day with the counts of ``other`` added (``capped`` if either is; the
        database month of ``other`` when it names one)."""
        return UsageDay(
            visits=self.visits + other.visits,
            page_views=self.page_views + other.page_views,
            checks_started=self.checks_started + other.checks_started,
            checks_finished=self.checks_finished + other.checks_finished,
            checks_failed=self.checks_failed + other.checks_failed,
            checks_api=self.checks_api + other.checks_api,
            visit_countries=_add(self.visit_countries, other.visit_countries),
            check_countries=_add(self.check_countries, other.check_countries),
            pages=_add(self.pages, other.pages),
            capped=self.capped or other.capped,
            geo=other.geo if other.geo is not None else self.geo,
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "capped": self.capped,
            "check_countries": dict(sorted(self.check_countries.items())),
            "checks_api": self.checks_api,
            "checks_failed": self.checks_failed,
            "checks_finished": self.checks_finished,
            "checks_started": self.checks_started,
            "geo": self.geo,
            "page_views": self.page_views,
            "pages": dict(sorted(self.pages.items())),
            "visit_countries": dict(sorted(self.visit_countries.items())),
            "visits": self.visits,
        }


def _add(a: Mapping[str, int], b: Mapping[str, int]) -> dict[str, int]:
    out = dict(a)
    for key, value in b.items():
        out[key] = out.get(key, 0) + value
    return {k: v for k, v in sorted(out.items()) if v}


@dataclass(frozen=True)
class UsageTotals:
    """Everything ``usage.json`` holds: the first counted day and the totals of each day."""

    since: str
    days: Mapping[str, UsageDay] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return {
            "days": {d: self.days[d].to_json() for d in sorted(self.days)},
            "format": FORMAT,
            "since": self.since,
        }


def render_totals(totals: UsageTotals) -> str:
    """The canonical text of ``usage.json``."""
    return json.dumps(totals.to_json(), indent=1, sort_keys=True, ensure_ascii=True) + "\n"


# ----------------------------------------------------------------------------- schema
def _date(value: object, what: str) -> str:
    if not isinstance(value, str) or not _DATE_RE.fullmatch(value):
        raise UsageStoreError(f"{what} is not a date of the form YYYY-MM-DD")
    try:
        dt.date.fromisoformat(value)
    except ValueError:
        raise UsageStoreError(f"{what} is not a real date") from None
    return value


def _count(value: object, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise UsageStoreError(f"{what} is not a whole number of 0 or more")
    return value


def _table(value: object, what: str, *, key_ok: Any, key_what: str, limit: int) -> dict[str, int]:
    if not isinstance(value, dict):
        raise UsageStoreError(f"{what} is not a table")
    if len(value) > limit:
        raise UsageStoreError(f"{what} has more than {limit} entries")
    out: dict[str, int] = {}
    for key, count in value.items():
        if not isinstance(key, str) or not key_ok(key):
            raise UsageStoreError(f"{what} has an entry that is not {key_what}")
        out[key] = _count(count, f"{what}[{key}]")
    return out


def _day(name: str, value: object) -> UsageDay:
    what = f"day {name}"
    if not isinstance(value, dict):
        raise UsageStoreError(f"{what} is not a table")
    unknown = sorted(str(k) for k in value if k not in _DAY_KEYS)
    if unknown:
        raise UsageStoreError(f"{what} has unknown fields: {', '.join(unknown)}")
    missing = sorted(k for k in _DAY_KEYS if k not in value)
    if missing:
        raise UsageStoreError(f"{what} lacks the fields: {', '.join(missing)}")
    counters = {k: _count(value[k], f"{what}: {k}") for k in _COUNTERS}
    capped = value["capped"]
    if not isinstance(capped, bool):
        raise UsageStoreError(f"{what}: capped is not true or false")
    geo = value["geo"]
    if geo is not None and (not isinstance(geo, str) or not _MONTH_RE.fullmatch(geo)):
        raise UsageStoreError(f"{what}: geo is not a month of the form YYYY-MM")

    def country(key: str) -> bool:
        return _COUNTRY_RE.fullmatch(key) is not None

    return UsageDay(
        **counters,
        visit_countries=_table(
            value["visit_countries"],
            f"{what}: visit_countries",
            key_ok=country,
            key_what="a country code",
            limit=300,
        ),
        check_countries=_table(
            value["check_countries"],
            f"{what}: check_countries",
            key_ok=country,
            key_what="a country code",
            limit=300,
        ),
        pages=_table(
            value["pages"], f"{what}: pages", key_ok=is_page_key, key_what="a page address", limit=MAX_PAGES
        ),
        capped=capped,
        geo=geo,
    )


def parse_totals(text: str) -> UsageTotals:
    """The totals in the text of ``usage.json``; :class:`UsageStoreError` names the first
    place where it breaks the schema."""
    try:
        data = json.loads(text)
    except ValueError:
        raise UsageStoreError(f"{USAGE_FILE} is not valid JSON") from None
    if not isinstance(data, dict):
        raise UsageStoreError(f"{USAGE_FILE} is not a JSON object")
    unknown = sorted(str(k) for k in data if k not in _TOP_KEYS)
    if unknown:
        raise UsageStoreError(f"{USAGE_FILE} has unknown fields: {', '.join(unknown)}")
    if data.get("format") != FORMAT:
        raise UsageStoreError(f"{USAGE_FILE} is not of format {FORMAT}")
    since = _date(data.get("since"), "since")
    raw_days = data.get("days")
    if not isinstance(raw_days, dict):
        raise UsageStoreError("days is not a table")
    days = {_date(name, f"the day {name!r}"): _day(name, value) for name, value in raw_days.items()}
    return UsageTotals(since=since, days=dict(sorted(days.items())))


# ----------------------------------------------------------------------------- files
def _posix() -> None:
    if sys.platform == "win32":
        raise UsageStoreError("usage counting needs POSIX file locks: it is not available on Windows")


@contextlib.contextmanager
def _locked(folder: Path, *, exclusive: bool) -> Iterator[None]:
    _posix()
    import fcntl

    folder.mkdir(parents=True, exist_ok=True)
    fd = os.open(folder / LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        yield
    finally:
        os.close(fd)  # closing the descriptor releases the lock


@contextlib.contextmanager
def hold_server_lock(folder: Path) -> Iterator[None]:
    """Hold the folder's server lock while the block runs; :class:`UsageStoreError` when
    another process (a second server) holds it."""
    _posix()
    import fcntl

    folder.mkdir(parents=True, exist_ok=True)
    fd = os.open(folder / SERVER_LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise UsageStoreError(
                f"another server already counts into {folder}: this one counts nothing"
            ) from None
        yield
    finally:
        os.close(fd)


def _read_unlocked(folder: Path) -> UsageTotals | None:
    path = folder / USAGE_FILE
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        raise UsageStoreError(f"{USAGE_FILE} cannot be read ({type(exc).__name__})") from None
    return parse_totals(text)


def _fsync_folder(folder: Path) -> None:
    with contextlib.suppress(OSError):
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _write_unlocked(folder: Path, totals: UsageTotals) -> None:
    text = render_totals(totals)
    parse_totals(text)  # never write what could not be read back
    tmp = folder / (USAGE_FILE + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    handle: IO[bytes]
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(text.encode("ascii"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, folder / USAGE_FILE)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    _fsync_folder(folder)


def read_totals(folder: Path) -> UsageTotals | None:
    """The totals of ``folder`` (``None``: nothing was counted there yet). A file that breaks
    the schema raises :class:`UsageStoreError`."""
    with _locked(folder, exclusive=False):
        return _read_unlocked(folder)


def add_deltas(folder: Path, deltas: Mapping[str, UsageDay]) -> UsageTotals:
    """Add the counts of ``deltas`` (``{day: counts}``) to the file and return the new
    totals. A missing file is started, with the earliest day of ``deltas`` as its first
    day; days before the file's first day (counted before a ``reset --since``) are dropped.
    A file that breaks the schema is left as it is (:class:`UsageStoreError`)."""
    for name in deltas:
        _date(name, f"the day {name!r}")
    with _locked(folder, exclusive=True):
        current = _read_unlocked(folder)
        if current is None:
            if not deltas:
                raise UsageStoreError("nothing to write: no usage file and no counts")
            current = UsageTotals(since=min(deltas))
        days = dict(current.days)
        for name in sorted(deltas):
            if name >= current.since:  # counts from before a reset's first day are dropped
                days[name] = days.get(name, UsageDay()).plus(deltas[name])
        updated = UsageTotals(since=current.since, days=dict(sorted(days.items())))
        _write_unlocked(folder, updated)
        return updated


def reset(folder: Path, since: str, *, stamp: str) -> Path | None:
    """Start the totals again from ``since`` (empty). The former file is kept as
    ``usage-before-reset-<stamp>.json``; its path is returned (``None``: there was none).
    Counts a running server has not yet written are added after the reset."""
    _date(since, "since")
    if not re.fullmatch(r"[0-9TZ]{1,20}", stamp):
        raise UsageStoreError("the reset stamp must be digits, T and Z only")
    with _locked(folder, exclusive=True):
        backup: Path | None = None
        if (folder / USAGE_FILE).exists():
            backup = folder / f"usage-before-reset-{stamp}.json"
            if backup.exists():
                raise UsageStoreError(f"{backup.name} already exists: try again in a second")
            os.replace(folder / USAGE_FILE, backup)
        _write_unlocked(folder, UsageTotals(since=since))
        return backup
