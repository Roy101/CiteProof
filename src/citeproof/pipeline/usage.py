"""How much a public CiteProof server is used: daily totals, kept without any identifier.

Only ``citeproof serve --usage-dir DIR`` on a public server with private sessions counts;
the desktop app, ``citeproof check``, a local server, the browser edition and every static
build count nothing, and the program never sends anything anywhere. The server counts the
requests it answers anyway: there is no script, no cookie and nothing stored in the browser.

What is counted (one UTC day at a time):

* a **page view**: a browser opening a page (:func:`counted_page`): ``/``, ``/about`` or a
  page of the website (a ``.html`` file), never the browser edition below ``/browser/``, a
  file, the REST API, an error, a redirect, a link preview, a crawler or another automated
  client, and never when the browser sends Global Privacy Control or Do Not Track. Each
  page counts at most once a day per visitor key.
* a **visit**: a visitor key with at least one counted page view that day. The visitor key
  is the IPv4 address, or the /64 prefix of an IPv6 address (:func:`visitor_key`), so a lab
  behind one address counts once.
* a **check** started (accepted by the run queue) and ended (finished with a result, or
  failed or stopped), by the web form or the REST API, with the country of the request that
  started it (``ZZ`` when the browser sent GPC or DNT).

How repeat visits are recognised without keeping an address (:class:`UsageCounter`): the
counter holds, for the current day only, a random key made at the first count of the day and
the first 8 bytes of ``HMAC-SHA256(key, visitor key)`` (and of the visitor key with the
page) in two sets in memory. At the first count of a new day, or at the flush after
midnight, the key is replaced and both sets are emptied. The key and the sets are never
written, logged or returned. The address lives only in the local variables of one call,
and the user agent is only read by :func:`counted_page`.

What is written (:mod:`citeproof.adapters.usage_store`): per day, the numbers of visits,
page views and checks, visits and finished checks per country, and page views per page.

:func:`public_summary` makes the public object (``GET /api/v1/usage`` and the pages):
the totals, the last 30 days, the countries and continents, each with its dates.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import ipaddress
import logging
import re
import secrets
import threading
from collections.abc import Callable, Container, Iterable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from citeproof.adapters.ip_country import UNKNOWN, IpCountry
from citeproof.adapters.usage_store import (
    UsageDay,
    UsageStoreError,
    UsageTotals,
    add_deltas,
    hold_server_lock,
    read_totals,
)
from citeproof.pipeline.countries import Country, continent_groups

__all__ = [
    "AUTOMATED_UA",
    "BROWSER_PREFIX",
    "MAX_KEYS_PER_48",
    "MAX_KEYS_PER_DAY",
    "SUMMARY_FORMAT",
    "UsageCounter",
    "counted_page",
    "counted_pages",
    "objects_to_counting",
    "public_summary",
    "summary_off",
    "summary_unavailable",
    "visitor_key",
]

_log = logging.getLogger(__name__)

SUMMARY_FORMAT: Final = 1
#: Most visitor keys (and, apart, page keys) one day remembers: about 15 MB. At the cap the
#: day is marked ``capped``: its visits are incomplete (new visitors were not counted).
MAX_KEYS_PER_DAY: Final = 200_000
#: Most new visitor keys one IPv6 /48 network may add in one day: one /48 holds 65,536 /64
#: keys, so without this one network could fill the day's cap. Beyond it the day is marked
#: ``capped`` as well.
MAX_KEYS_PER_48: Final = 256
#: The browser edition: its page is pinned by the hash in ``bundle.json`` and never counted.
BROWSER_PREFIX: Final = "/browser/"
#: Pages of the server itself that count.
SERVER_PAGES: Final = frozenset({"/", "/about"})
#: Pages of the website that never count (the static hosts' "not found" page).
_NOT_COUNTED: Final = frozenset({"/404.html", "/index.html"})

#: User agents of automated clients: crawlers, link previews, monitors, headless browsers and
#: HTTP libraries. A reviewed list (tests/unit/usage/test_rules.py has the table of real
#: browser and client strings it must tell apart). Matched case-insensitively anywhere.
AUTOMATED_UA: Final = re.compile(
    r"bot\b|bot/|crawl|spider|slurp|scrap|headless|lighthouse|pagespeed|chrome-lighthouse|"
    r"gtmetrix|pingdom|uptime|monitor|statuscake|site24x7|validator|preview|embed|"
    r"facebookexternalhit|whatsapp|telegram|slack|discord|skype|linkedin|twitter|"
    r"google-|googleother|feedfetcher|mediapartners|apis-google|bingpreview|yandex|baidu|"
    r"petal|bytespider|ahrefs|semrush|mj12|dotbot|seznam|applebot|amazonbot|gptbot|chatgpt|"
    r"oai-searchbot|-user/|-ai\b|perplexity|ccbot|cohere|diffbot|python|curl|wget|httpx|"
    r"aiohttp|requests|java/|okhttp|go-http|node-fetch|axios|phantomjs|selenium|webdriver|"
    r"playwright|puppeteer|electron|httrack|libwww|zgrab|masscan|nmap|nikto|sqlmap",
    re.IGNORECASE,
)
_SPECULATIVE: Final = re.compile(r"prefetch|prerender", re.IGNORECASE)

IpAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


# ----------------------------------------------------------------------------- rules
def counted_pages(site_files: Iterable[str]) -> frozenset[str]:
    """The addresses whose views count: ``/``, ``/about`` and each ``.html`` file of the
    website, except the "not found" page and everything below ``/browser/``."""
    pages = {
        path
        for path in site_files
        if path.endswith(".html") and path not in _NOT_COUNTED and not path.startswith(BROWSER_PREFIX)
    }
    return frozenset(pages | SERVER_PAGES)


def objects_to_counting(headers: Mapping[str, str]) -> bool:
    """Whether the browser asks not to be counted: ``Sec-GPC: 1`` or ``DNT: 1``. ``headers``
    has lower-case names."""
    return headers.get("sec-gpc", "").strip() == "1" or headers.get("dnt", "").strip() == "1"


def counted_page(
    *,
    method: str,
    path: str,
    status: int,
    content_type: str,
    headers: Mapping[str, str],
    pages: Container[str],
) -> bool:
    """Whether one answered request is a counted page view (a pure function; ``headers``
    has lower-case names). The address is checked by the caller, before: a request that did
    not come through the trusted proxy is never counted."""
    if method != "GET" or path not in pages:
        return False
    if status == 200:
        if content_type.split(";", 1)[0].strip().lower() != "text/html":
            return False
    elif status != 304:
        return False
    if headers.get("sec-fetch-dest", "") != "document" or headers.get("sec-fetch-mode", "") != "navigate":
        return False
    if _SPECULATIVE.search(headers.get("sec-purpose", "")) or _SPECULATIVE.search(headers.get("purpose", "")):
        return False
    if objects_to_counting(headers):
        return False
    agent = headers.get("user-agent", "")
    return agent.startswith("Mozilla/5.0 (") and AUTOMATED_UA.search(agent) is None


def visitor_key(address: IpAddress) -> bytes:
    """The visitor key of an address: the 4 bytes of an IPv4 address, or the first 8 bytes
    (the /64 network) of an IPv6 address. An IPv4 address written as IPv6 is IPv4."""
    if isinstance(address, ipaddress.IPv6Address):
        mapped = address.ipv4_mapped
        if mapped is None:
            return address.packed[:8]
        address = mapped
    return address.packed


def _network_48(address: IpAddress) -> bytes | None:
    """The first 6 bytes (the /48 network) of an IPv6 address; ``None`` for IPv4."""
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is None:
        return address.packed[:6]
    return None


# ----------------------------------------------------------------------------- counter
@dataclass
class _Delta:
    """Counts of one day not yet written."""

    visits: int = 0
    page_views: int = 0
    checks_started: int = 0
    checks_finished: int = 0
    checks_failed: int = 0
    checks_api: int = 0
    visit_countries: dict[str, int] = field(default_factory=dict)
    check_countries: dict[str, int] = field(default_factory=dict)
    pages: dict[str, int] = field(default_factory=dict)
    capped: bool = False
    geo: str | None = None

    def frozen(self) -> UsageDay:
        return UsageDay(
            visits=self.visits,
            page_views=self.page_views,
            checks_started=self.checks_started,
            checks_finished=self.checks_finished,
            checks_failed=self.checks_failed,
            checks_api=self.checks_api,
            visit_countries=dict(sorted(self.visit_countries.items())),
            check_countries=dict(sorted(self.check_countries.items())),
            pages=dict(sorted(self.pages.items())),
            capped=self.capped,
            geo=self.geo,
        )


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def _new_salt() -> bytes:
    return secrets.token_bytes(32)


def _bump(table: dict[str, int], key: str) -> None:
    table[key] = table.get(key, 0) + 1


class UsageCounter:
    """The counts of one server process (see the module documentation).

    ``now`` and ``new_salt`` are injectable for tests. Every public method is safe to call
    from any thread and never raises into a request: a counting problem is logged (its type
    only) and the count is lost. :meth:`open` reads the folder; a file that breaks the
    schema, or a folder another server counts into, turns counting off for this run.
    """

    def __init__(
        self,
        folder: Path,
        countries: IpCountry | None,
        *,
        now: Callable[[], dt.datetime] = _utc_now,
        new_salt: Callable[[], bytes] = _new_salt,
        max_keys: int = MAX_KEYS_PER_DAY,
    ) -> None:
        self.folder = folder
        self.countries = countries
        self._now = now
        self._new_salt = new_salt
        self._max_keys = max_keys
        self._lock = threading.Lock()
        self._day: str | None = None
        self._salt: bytes | None = None
        self._seen_visits: set[int] = set()
        self._seen_views: set[int] = set()
        self._per_48: dict[int, int] = {}
        self._pending: dict[str, _Delta] = {}
        self._stored: UsageTotals | None = None
        self._enabled = False
        self._problem: str | None = None
        self._stack = ExitStack()
        self._logged: set[str] = set()

    # -------------------------------------------------------------- life cycle
    def open(self) -> UsageCounter:
        """Take the folder's server lock and read its totals. Returns ``self``."""
        try:
            self._stack.enter_context(hold_server_lock(self.folder))
            self._stored = read_totals(self.folder)
        except (UsageStoreError, OSError) as exc:
            self._stack.close()
            self._problem = str(exc) if isinstance(exc, UsageStoreError) else type(exc).__name__
            _log.error("usage counting is off: %s", self._problem)
            return self
        self._enabled = True
        return self

    def close(self) -> None:
        """Write what is left and release the folder."""
        self.flush()
        with self._lock:
            self._enabled = False
            self._forget_day()
        self._stack.close()

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def problem(self) -> str | None:
        """Why counting is off, when it is (a corrupt file, another server)."""
        return self._problem

    # -------------------------------------------------------------- the day
    def _today(self) -> str:
        return self._now().astimezone(dt.UTC).date().isoformat()

    def _forget_day(self) -> None:
        # the caller holds the lock: drop the day's key and every hash made with it
        self._salt = None
        self._seen_visits.clear()
        self._seen_views.clear()
        self._per_48.clear()

    def _roll(self) -> str:
        """The current day, after replacing the key and emptying the sets at a new day (the
        caller holds the lock)."""
        today = self._today()
        if today != self._day:
            self._forget_day()
            self._day = today
        return today

    def _delta(self, day: str) -> _Delta:
        delta = self._pending.get(day)
        if delta is None:
            delta = self._pending[day] = _Delta()
        if self.countries is not None:
            delta.geo = self.countries.month
        return delta

    def _mac(self, data: bytes) -> int:
        if self._salt is None:
            self._salt = self._new_salt()
        return int.from_bytes(hmac.new(self._salt, data, hashlib.sha256).digest()[:8], "big")

    def _logged_once(self, what: str, exc: BaseException) -> None:
        name = f"{what}:{type(exc).__name__}"
        if name not in self._logged:
            self._logged.add(name)
            _log.error("usage counting: %s failed (%s)", what, type(exc).__name__)

    # -------------------------------------------------------------- counting
    def country_of(self, address: IpAddress | None) -> str:
        """The country of ``address`` (``ZZ`` without a database or an address)."""
        if address is None or self.countries is None:
            return UNKNOWN
        try:
            return self.countries.lookup(address)
        except Exception as exc:
            self._logged_once("country lookup", exc)
            return UNKNOWN

    def page_view(self, address: IpAddress, path: str) -> None:
        """Count a page view of ``path`` (already a counted page) from ``address``."""
        try:
            key = visitor_key(address)
            with self._lock:
                if not self._enabled:
                    return
                day = self._roll()
                delta = self._delta(day)
                visit = self._mac(key)
                view = self._mac(key + b"\0" + path.encode("utf-8"))
                network = _network_48(address)
                group = self._mac(b"/48\0" + network) if network is not None else None
                if visit not in self._seen_visits:
                    if group is not None and self._per_48.get(group, 0) >= MAX_KEYS_PER_48:
                        # one network adding keys beyond any lab's size: neither its visits
                        # nor its page views count any more today
                        delta.capped = True
                        return
                    if len(self._seen_visits) >= self._max_keys:
                        delta.capped = True
                    else:
                        if group is not None:
                            self._per_48[group] = self._per_48.get(group, 0) + 1
                        self._seen_visits.add(visit)
                        delta.visits += 1
                        _bump(delta.visit_countries, self.country_of(address))
                if view not in self._seen_views:
                    if len(self._seen_views) >= self._max_keys:
                        delta.capped = True
                    else:
                        self._seen_views.add(view)
                        delta.page_views += 1
                        _bump(delta.pages, path)
        except Exception as exc:
            self._logged_once("a page view", exc)

    def check_started(self, *, api: bool) -> None:
        """Count a check accepted by the run queue."""
        try:
            with self._lock:
                if not self._enabled:
                    return
                delta = self._delta(self._roll())
                delta.checks_started += 1
                if api:
                    delta.checks_api += 1
        except Exception as exc:
            self._logged_once("a check start", exc)

    def check_ended(self, country: str, *, ok: bool) -> None:
        """Count a check that ended: finished with a result (``ok``), or failed or stopped.
        Finished checks are counted by the country of the request that started them."""
        try:
            with self._lock:
                if not self._enabled:
                    return
                delta = self._delta(self._roll())
                if ok:
                    delta.checks_finished += 1
                    _bump(delta.check_countries, country if re.fullmatch(r"[A-Z]{2}", country) else UNKNOWN)
                else:
                    delta.checks_failed += 1
        except Exception as exc:
            self._logged_once("a check end", exc)

    # -------------------------------------------------------------- writing
    def flush(self) -> None:
        """Add the counts not yet written to the file (also starts a new day after midnight,
        so the day's key is dropped even when nobody visits)."""
        with self._lock:
            if self._enabled:
                self._roll()
            pending = {day: d.frozen() for day, d in self._pending.items()}
            self._pending = {}
            if not self._enabled:
                return
        pending = {day: d for day, d in pending.items() if not d.is_empty()}
        if not pending:
            return
        try:
            stored = add_deltas(self.folder, pending)
        except UsageStoreError as exc:
            with self._lock:
                self._enabled = False
                self._problem = str(exc)
                self._stored = None
                self._forget_day()
            _log.error("usage counting is off: %s", exc)
            return
        except OSError as exc:
            # a full disk or the like: keep the counts for the next flush
            with self._lock:
                for day, frozen in pending.items():
                    self._pending[day] = _merge(self._pending.get(day), frozen)
            self._logged_once("writing the totals", exc)
            return
        with self._lock:
            self._stored = stored

    def snapshot(self) -> UsageTotals | None:
        """The totals as written, with the counts not yet written added (``None``: nothing
        counted yet, or counting is off)."""
        with self._lock:
            if not self._enabled:
                return None
            stored = self._stored
            pending = {day: d.frozen() for day, d in self._pending.items()}
        pending = {day: d for day, d in pending.items() if not d.is_empty()}
        if stored is None:
            if not pending:
                return None
            stored = UsageTotals(since=min(pending))
        days = dict(stored.days)
        for day, delta in pending.items():
            if day >= stored.since:
                days[day] = days.get(day, UsageDay()).plus(delta)
        return UsageTotals(since=stored.since, days=dict(sorted(days.items())))


def _merge(current: _Delta | None, frozen: UsageDay) -> _Delta:
    base = (current.frozen() if current is not None else UsageDay()).plus(frozen)
    return _Delta(
        visits=base.visits,
        page_views=base.page_views,
        checks_started=base.checks_started,
        checks_finished=base.checks_finished,
        checks_failed=base.checks_failed,
        checks_api=base.checks_api,
        visit_countries=dict(base.visit_countries),
        check_countries=dict(base.check_countries),
        pages=dict(base.pages),
        capped=base.capped,
        geo=base.geo,
    )


# ----------------------------------------------------------------------------- summary
_MONTHS: Final = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
#: The attribution of the country database (its licence asks for it where results are shown).
GEO_SOURCE: Final = "IP to Country Lite by DB-IP"
#: Where the attribution that the DB-IP Lite licence asks for points.
GEO_SOURCE_URL: Final = "https://db-ip.com"


def summary_off() -> dict[str, object]:
    """The public object of a server that does not count."""
    return {"format": SUMMARY_FORMAT, "counting": False}


def summary_unavailable() -> dict[str, object]:
    """The public object of a counting server with no readable totals yet."""
    return {"format": SUMMARY_FORMAT, "counting": True, "available": False}


def _date_text(day: dt.date) -> str:
    return f"{day.day} {_MONTHS[day.month - 1]} {day.year}"


def _sum(days: Iterable[UsageDay]) -> dict[str, int]:
    out = {"visits": 0, "page_views": 0, "checks_started": 0, "checks_finished": 0}
    for d in days:
        out["visits"] += d.visits
        out["page_views"] += d.page_views
        out["checks_started"] += d.checks_started
        out["checks_finished"] += d.checks_finished
    return out


def _by_country(days: Iterable[UsageDay], pick: Callable[[UsageDay], Mapping[str, int]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for d in days:
        for code, n in pick(d).items():
            out[code] = out.get(code, 0) + n
    return out


def _rows(counts: Mapping[str, int], known: Mapping[str, Country]) -> list[dict[str, object]]:
    return [
        {
            "continent": g.continent,
            "total": g.total,
            "countries": [{"code": r.code, "name": r.name, "count": r.count} for r in g.countries],
        }
        for g in continent_groups(counts, known)
    ]


def public_summary(
    totals: UsageTotals, *, now: dt.datetime, countries: Mapping[str, Country]
) -> dict[str, object]:
    """The public object of a counting server (format 1): pure and deterministic. Failed
    checks, checks through the API and the counts per page are never in it.

    Only whole UTC days are published, up to the end of the day before ``now``: the current
    day is never in it, so polling the numbers cannot show a single visit or check as it
    happens (``read_at`` is the end of the last day published, midnight UTC)."""
    today = now.astimezone(dt.UTC).date()
    through = today - dt.timedelta(days=1)
    since = dt.date.fromisoformat(totals.since)
    shown = [d for d in sorted(totals.days) if d <= through.isoformat()]
    days = [totals.days[d] for d in shown]
    cut = (through - dt.timedelta(days=29)).isoformat()
    recent = [totals.days[d] for d in shown if cut <= d]
    visits = _by_country(days, lambda d: d.visit_countries)
    checks = _by_country(days, lambda d: d.check_countries)
    known_visits = {c: n for c, n in visits.items() if c in countries and n > 0}
    known_checks = {c: n for c, n in checks.items() if c in countries and n > 0}
    whole = _sum(days)
    days_counted = max(0, (through - since).days + 1)
    months = sorted({d.geo for d in days if d.geo is not None})
    incomplete_days = sum(1 for d in days if d.capped)
    return {
        "format": SUMMARY_FORMAT,
        "counting": True,
        "available": True,
        "since": totals.since,
        "since_text": _date_text(since),
        "since_month_text": f"{_MONTHS[since.month - 1]} {since.year}",
        "through": through.isoformat(),
        "through_text": _date_text(through),
        "read_at": f"{today.isoformat()}T00:00:00Z",
        "read_at_text": f"up to the end of {_date_text(through)} (UTC)",
        "days_counted": days_counted,
        "home_ready": days_counted >= 7 and whole["checks_finished"] > 0,
        "lower_bound": incomplete_days > 0,
        "incomplete_days": incomplete_days,
        "totals": whole,
        "last_30_days": _sum(recent),
        "countries": {"visits": len(known_visits), "checks": len(known_checks)},
        "continents": {
            "visits": len({countries[c].continent for c in known_visits}),
            "checks": len({countries[c].continent for c in known_checks}),
        },
        "unknown": {
            "visits": sum(n for c, n in visits.items() if c not in known_visits),
            "checks": sum(n for c, n in checks.items() if c not in known_checks),
        },
        "visits_by_continent": _rows(known_visits, countries),
        "checks_by_continent": _rows(known_checks, countries),
        "geo_source": f"{GEO_SOURCE}, {months[-1]}" if months else None,
    }
