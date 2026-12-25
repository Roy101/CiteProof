"""Whatever addresses, pages and checks a counting server sees, its totals file holds only
dates, field names, two-letter country codes, page addresses of the website and numbers:
never an address, a hash of one, or anything a visitor sent."""

from __future__ import annotations

import datetime as dt
import ipaddress
import json
import re

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from citeproof.adapters.usage_store import USAGE_FILE, UsageDay
from citeproof.pipeline.usage import UsageCounter

pytestmark = [pytest.mark.property, pytest.mark.posix]

PAGES = ("/", "/about", "/faq.html", "/guides.html", "/privacy.html")
FIELDS = set(UsageDay().to_json()) | {"format", "since", "days"}
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
COUNTRY = re.compile(r"[A-Z]{2}")
MONTH = re.compile(r"\d{4}-\d{2}")


def _strings(value: object, out: list[tuple[str, str]], where: str = "") -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            out.append((where, k))
            _strings(v, out, k)
    elif isinstance(value, list):
        for v in value:
            _strings(v, out, where)
    elif isinstance(value, str):
        out.append((where + "=", value))


def _allowed(where: str, text: str) -> bool:
    if where in ("visit_countries", "check_countries"):
        return bool(COUNTRY.fullmatch(text))
    if where == "pages":
        return text in PAGES
    if where == "days":
        return bool(DAY.fullmatch(text))
    if where == "since=":
        return bool(DAY.fullmatch(text))
    if where == "geo=":
        return bool(MONTH.fullmatch(text))
    return text in FIELDS


visits = st.lists(
    st.tuples(st.ip_addresses(), st.sampled_from(PAGES)),
    min_size=1,
    max_size=40,
)


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(seen=visits, checks=st.lists(st.tuples(st.booleans(), st.booleans()), max_size=5))
def test_the_totals_hold_no_identifier(
    tmp_path_factory: pytest.TempPathFactory,
    seen: list[tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, str]],
    checks: list[tuple[bool, bool]],
) -> None:
    folder = tmp_path_factory.mktemp("usage")
    counter = UsageCounter(folder, None, now=lambda: dt.datetime(2027, 1, 5, 12, tzinfo=dt.UTC)).open()
    try:
        for address, page in seen:
            counter.page_view(address, page)
        for api, ok in checks:
            counter.check_started(api=api)
            counter.check_ended("ZZ", ok=ok)
        counter.flush()
    finally:
        counter.close()
    raw = (folder / USAGE_FILE).read_text(encoding="utf-8")
    found: list[tuple[str, str]] = []
    _strings(json.loads(raw), found)
    bad = [(w, t) for w, t in found if not _allowed(w, t)]
    assert not bad, bad
    for address, _page in seen:
        assert str(address) not in raw or len(str(address)) < 4
    # the other files of the folder are empty locks
    assert {p.name for p in folder.iterdir()} == {USAGE_FILE, "usage.lock", "usage.server.lock"}
    for lock in ("usage.lock", "usage.server.lock"):
        assert (folder / lock).read_bytes() == b""
