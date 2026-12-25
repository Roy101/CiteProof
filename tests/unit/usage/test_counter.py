"""The usage counter: one count per visitor and page a day, a new key each day, the cap, the
counts of checks, thread safety, and never an error into a request."""

from __future__ import annotations

import datetime as dt
import gc
import inspect
import ipaddress
import threading
from pathlib import Path
from typing import Any

import pytest

from citeproof.adapters.usage_store import USAGE_FILE, UsageDay, read_totals
from citeproof.pipeline import usage as usage_module
from citeproof.pipeline.usage import UsageCounter
from tests.support.mmdb_writer import country_database

pytestmark = pytest.mark.posix

IP = ipaddress.ip_address


class Clock:
    def __init__(self, start: dt.datetime) -> None:
        self.now = start

    def __call__(self) -> dt.datetime:
        return self.now


class Salts:
    """Distinct salt objects, so that a test can tell whether an old one is still held."""

    def __init__(self) -> None:
        self.made: list[bytes] = []
        self.count = 0

    def __call__(self) -> bytes:
        self.count += 1
        salt = bytes([self.count]) * 32
        self.made.append(salt)
        return salt


def _counter(tmp_path: Path, clock: Clock, salts: Salts | None = None, **kwargs: Any) -> UsageCounter:
    return UsageCounter(tmp_path, None, now=clock, new_salt=salts or Salts(), **kwargs).open()


def _day(counter: UsageCounter, day: str) -> UsageDay:
    totals = counter.snapshot()
    assert totals is not None
    return totals.days[day]


START = dt.datetime(2027, 1, 5, 10, 0, tzinfo=dt.UTC)


def test_one_count_per_visitor_and_page_a_day(tmp_path: Path) -> None:
    clock = Clock(START)
    counter = _counter(tmp_path, clock)
    for _ in range(3):  # reloads, the back button
        counter.page_view(IP("1.2.3.4"), "/")
    counter.page_view(IP("1.2.3.4"), "/faq.html")
    counter.page_view(IP("5.6.7.8"), "/")
    day = _day(counter, "2027-01-05")
    assert (day.visits, day.page_views) == (2, 3)
    assert day.pages == {"/": 2, "/faq.html": 1}
    assert day.visit_countries == {"ZZ": 2}  # no database: unknown
    # the next day the same visitor counts again
    clock.now = START + dt.timedelta(days=1)
    counter.page_view(IP("1.2.3.4"), "/")
    assert _day(counter, "2027-01-06").visits == 1
    assert _day(counter, "2027-01-05").visits == 2


def test_addresses_of_one_ipv6_network_are_one_visitor(tmp_path: Path) -> None:
    counter = _counter(tmp_path, Clock(START))
    counter.page_view(IP("2a01:4f8:1:2::1"), "/")
    counter.page_view(IP("2a01:4f8:1:2:ffff::9"), "/")
    counter.page_view(IP("2a01:4f8:1:3::1"), "/")
    counter.page_view(IP("::ffff:1.2.3.4"), "/")
    counter.page_view(IP("1.2.3.4"), "/")
    assert _day(counter, "2027-01-05").visits == 3


def _holds(obj: object, target: bytes, seen: set[int] | None = None) -> bool:
    """Whether ``obj`` (an object's attributes, recursively) holds ``target`` itself."""
    seen = set() if seen is None else seen
    if obj is target:
        return True
    if id(obj) in seen or isinstance(obj, (str, int, float, bool, type(None))):
        return False
    seen.add(id(obj))
    if isinstance(obj, dict):
        return any(_holds(k, target, seen) or _holds(v, target, seen) for k, v in obj.items())
    if isinstance(obj, (list, tuple, set, frozenset)):
        return any(_holds(v, target, seen) for v in obj)
    attrs = getattr(obj, "__dict__", None)
    return attrs is not None and _holds(attrs, target, seen)


def test_the_day_key_is_replaced_and_forgotten_at_midnight(tmp_path: Path) -> None:
    clock = Clock(START)
    salts = Salts()
    counter = _counter(tmp_path, clock, salts)
    counter.page_view(IP("1.2.3.4"), "/")
    assert len(salts.made) == 1
    first = salts.made[0]
    assert _holds(counter, first)
    assert len(counter._seen_visits) == 1
    clock.now = START.replace(hour=23, minute=59) + dt.timedelta(minutes=2)  # past midnight UTC
    counter.flush()  # the flush task, with no visit at all
    salts.made.clear()  # the test's own record of the keys it handed out
    assert not _holds(counter, first)
    assert not counter._seen_visits and not counter._seen_views
    gc.collect()
    # nothing but this test's own frame refers to the old key any more
    assert all(inspect.isframe(r) for r in gc.get_referrers(first))
    counter.page_view(IP("1.2.3.4"), "/")
    assert len(salts.made) == 1 and salts.made[0] != first
    assert _day(counter, "2027-01-06").visits == 1


def test_the_salt_and_keys_are_never_written(tmp_path: Path) -> None:
    salts = Salts()
    counter = _counter(tmp_path, Clock(START), salts)
    counter.page_view(IP("1.2.3.4"), "/")
    counter.flush()
    data = b"".join(p.read_bytes() for p in tmp_path.iterdir() if p.is_file())
    assert salts.made[0] not in data and salts.made[0].hex().encode() not in data
    assert b"1.2.3.4" not in data and bytes([1, 2, 3, 4]) not in data


def test_the_cap_marks_the_day_and_never_inflates(tmp_path: Path) -> None:
    counter = _counter(tmp_path, Clock(START), max_keys=3)
    for n in range(10):
        counter.page_view(IP(f"1.2.3.{n}"), "/")
    day = _day(counter, "2027-01-05")
    assert day.capped and day.visits == 3 and day.page_views == 3
    counter.page_view(IP("1.2.3.0"), "/")  # already seen: still nothing added
    assert _day(counter, "2027-01-05").visits == 3
    counter.flush()
    totals = read_totals(tmp_path)
    assert totals is not None and totals.days["2027-01-05"].capped


def test_one_ipv6_48_network_adds_a_limited_number_of_visitors(tmp_path: Path) -> None:
    """One /48 holds 65,536 /64 visitor keys: beyond MAX_KEYS_PER_48 new ones a day it adds
    nothing more, and the day is marked incomplete; other networks still count."""
    clock = Clock(START)
    counter = _counter(tmp_path, clock)
    limit = usage_module.MAX_KEYS_PER_48
    for n in range(limit + 50):
        counter.page_view(IP(f"2a01:4f8:1:{n:x}::1"), "/")
    day = _day(counter, "2027-01-05")
    assert day.visits == limit and day.page_views == limit and day.capped
    counter.page_view(IP("2a01:4f8:1:0::99"), "/faq.html")  # a known visitor, a new page
    assert _day(counter, "2027-01-05").page_views == limit + 1
    counter.page_view(IP("2a01:4f9:1:1::1"), "/")  # another /48
    counter.page_view(IP("1.2.3.4"), "/")  # IPv4 is not limited this way
    assert _day(counter, "2027-01-05").visits == limit + 2
    # a new day starts the limit again
    clock.now = START + dt.timedelta(days=1)
    counter.page_view(IP("2a01:4f8:1:ffff::1"), "/")
    assert _day(counter, "2027-01-06").visits == 1


def test_checks_are_counted_with_their_country(tmp_path: Path) -> None:
    counter = _counter(tmp_path, Clock(START))
    counter.check_started(api=False)
    counter.check_started(api=True)
    counter.check_started(api=False)
    counter.check_ended("DE", ok=True)
    counter.check_ended("ZZ", ok=True)
    counter.check_ended("CA", ok=False)
    counter.check_ended("bad", ok=True)
    day = _day(counter, "2027-01-05")
    assert (day.checks_started, day.checks_api, day.checks_finished, day.checks_failed) == (3, 1, 3, 1)
    assert day.check_countries == {"DE": 1, "ZZ": 2}


def test_countries_come_from_the_database(tmp_path: Path) -> None:
    database = country_database(tmp_path / "db.mmdb", {"1.2.3.0/24": "CA", "2a01:4f8::/32": "DE"})
    from citeproof.adapters.ip_country import IpCountry

    countries = IpCountry.open(database)
    assert countries is not None
    counter = UsageCounter(tmp_path / "usage", countries, now=Clock(START)).open()
    counter.page_view(IP("1.2.3.4"), "/")
    counter.page_view(IP("2a01:4f8::7"), "/")
    counter.page_view(IP("9.9.9.9"), "/")
    counter.page_view(IP("192.168.1.1"), "/")
    day = _day(counter, "2027-01-05")
    assert day.visit_countries == {"CA": 1, "DE": 1, "ZZ": 2}
    assert day.geo == "2025-12"
    assert counter.country_of(IP("1.2.3.9")) == "CA" and counter.country_of(None) == "ZZ"


def test_flush_writes_deltas_and_a_new_counter_keeps_the_totals(tmp_path: Path) -> None:
    clock = Clock(START)
    counter = _counter(tmp_path, clock)
    counter.page_view(IP("1.2.3.4"), "/")
    counter.check_started(api=False)
    counter.close()
    again = _counter(tmp_path, clock)
    again.page_view(IP("1.2.3.4"), "/")  # after a restart the same visitor counts again
    again.flush()
    totals = read_totals(tmp_path)
    assert totals is not None
    assert totals.days["2027-01-05"].visits == 2 and totals.days["2027-01-05"].checks_started == 1
    again.flush()  # nothing new: nothing written
    assert read_totals(tmp_path) == totals


def test_a_corrupt_file_turns_counting_off(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    (tmp_path / USAGE_FILE).write_text("{broken", encoding="utf-8")
    with caplog.at_level("ERROR"):
        counter = _counter(tmp_path, Clock(START))
    assert not counter.enabled and counter.problem is not None
    counter.page_view(IP("1.2.3.4"), "/")
    counter.check_started(api=False)
    counter.flush()
    assert counter.snapshot() is None
    assert (tmp_path / USAGE_FILE).read_text(encoding="utf-8") == "{broken"
    assert "usage counting is off" in caplog.text


def test_a_second_counter_on_the_same_folder_counts_nothing(tmp_path: Path) -> None:
    first = _counter(tmp_path, Clock(START))
    second = _counter(tmp_path, Clock(START))
    assert first.enabled and not second.enabled
    assert second.problem is not None and "another server" in second.problem
    first.close()
    third = _counter(tmp_path, Clock(START))
    assert third.enabled


def test_eight_threads_give_exact_totals(tmp_path: Path) -> None:
    counter = _counter(tmp_path, Clock(START))

    def work(n: int) -> None:
        for i in range(200):
            counter.page_view(IP(f"10.{n}.{i // 256}.{i % 256}"), "/")
            counter.page_view(IP(f"10.{n}.{i // 256}.{i % 256}"), "/faq.html")
            counter.check_started(api=i % 2 == 0)
            counter.check_ended("CA", ok=i % 4 != 0)
            if i % 50 == 0:
                counter.flush()

    threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    counter.flush()
    totals = read_totals(tmp_path)
    assert totals is not None
    day = totals.days["2027-01-05"]
    assert (day.visits, day.page_views) == (1600, 3200)
    assert (day.checks_started, day.checks_api, day.checks_finished, day.checks_failed) == (
        1600,
        800,
        1200,
        400,
    )


def test_a_counting_error_never_reaches_the_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    counter = _counter(tmp_path, Clock(START))

    def broken(address: object) -> bytes:
        raise RuntimeError("1.2.3.4 is a secret")

    monkeypatch.setattr(usage_module, "visitor_key", broken)
    with caplog.at_level("ERROR"):
        counter.page_view(IP("1.2.3.4"), "/")
        counter.page_view(IP("1.2.3.4"), "/")
    assert "1.2.3.4" not in caplog.text and "RuntimeError" in caplog.text
    assert caplog.text.count("RuntimeError") == 1  # logged once


def test_a_full_disk_keeps_the_counts_for_the_next_flush(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    counter = _counter(tmp_path, Clock(START))
    counter.page_view(IP("1.2.3.4"), "/")

    def full(*args: object, **kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(usage_module, "add_deltas", full)
    counter.flush()
    monkeypatch.undo()
    assert counter.enabled
    counter.flush()
    totals = read_totals(tmp_path)
    assert totals is not None and totals.days["2027-01-05"].visits == 1
