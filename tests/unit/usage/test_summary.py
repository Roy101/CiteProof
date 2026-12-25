"""The public usage object (``GET /api/v1/usage`` and the pages): its exact shape, sorting,
unknown countries, the home-page threshold, lower bounds and determinism."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from citeproof.adapters.usage_store import UsageDay, UsageTotals
from citeproof.pipeline.countries import load_countries
from citeproof.pipeline.usage import public_summary, summary_off, summary_unavailable

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "tests" / "fixtures" / "usage"
COUNTRIES = load_countries()
NOW = dt.datetime(2027, 1, 20, 14, 5, 37, tzinfo=dt.UTC)


def _store() -> UsageTotals:
    return UsageTotals(
        since="2027-01-05",
        days={
            "2027-01-05": UsageDay(
                visits=10,
                page_views=30,
                checks_started=4,
                checks_finished=3,
                checks_failed=1,
                checks_api=2,
                visit_countries={"CA": 6, "US": 2, "ZZ": 2},
                check_countries={"CA": 2, "ZZ": 1},
                pages={"/": 20, "/faq.html": 10},
                geo="2026-12",
            ),
            "2027-01-19": UsageDay(
                visits=5,
                page_views=7,
                checks_started=2,
                checks_finished=2,
                visit_countries={"DE": 3, "IN": 1, "CA": 1},
                check_countries={"DE": 1, "IN": 1},
                pages={"/": 7},
                geo="2027-01",
            ),
        },
    )


def _keys(value: object) -> object:
    """The key structure of a JSON value (lists: the union of their items' structures)."""
    if isinstance(value, dict):
        return {k: _keys(v) for k, v in sorted(value.items())}
    if isinstance(value, list):
        merged: dict[str, object] = {}
        for item in value:
            shape = _keys(item)
            if isinstance(shape, dict):
                merged.update(shape)
        return [merged] if merged else []
    return None


@pytest.mark.parametrize(
    ("name", "made"),
    [
        ("public_summary.json", lambda: public_summary(_store(), now=NOW, countries=COUNTRIES)),
        ("public_summary_off.json", summary_off),
        ("public_summary_unavailable.json", summary_unavailable),
    ],
)
def test_the_key_sets_equal_the_fixtures(name: str, made: object) -> None:
    fixture = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    assert _keys(made()) == _keys(fixture)  # type: ignore[operator]


def test_the_reduced_shapes_are_exact() -> None:
    assert summary_off() == {"format": 1, "counting": False}
    assert summary_unavailable() == {"format": 1, "counting": True, "available": False}


def test_the_numbers() -> None:
    s = public_summary(_store(), now=NOW, countries=COUNTRIES)
    assert s["since"] == "2027-01-05" and s["since_text"] == "5 January 2027"
    assert s["since_month_text"] == "January 2027"
    # whole UTC days only, up to the end of the day before NOW: no hour or minute
    assert s["read_at"] == "2027-01-20T00:00:00Z"
    assert s["read_at_text"] == "up to the end of 19 January 2027 (UTC)"
    assert s["through"] == "2027-01-19" and s["through_text"] == "19 January 2027"
    assert s["days_counted"] == 15
    assert s["totals"] == {"visits": 15, "page_views": 37, "checks_started": 6, "checks_finished": 5}
    # read on 2027-02-05, the last day published is 2027-02-04: 2027-01-05 is 30 days before
    later = public_summary(_store(), now=dt.datetime(2027, 2, 5, tzinfo=dt.UTC), countries=COUNTRIES)
    assert later["last_30_days"] == {"visits": 5, "page_views": 7, "checks_started": 2, "checks_finished": 2}
    assert s["last_30_days"] == s["totals"]
    # ZZ is unknown: never a country or a continent
    assert s["countries"] == {"visits": 4, "checks": 3}
    assert s["continents"] == {"visits": 3, "checks": 3}
    assert s["unknown"] == {"visits": 2, "checks": 1}
    assert s["geo_source"] == "IP to Country Lite by DB-IP, 2027-01"
    # never in the public object: failed checks, API checks, pages, per-day data
    text = json.dumps(s)
    for hidden in ("checks_failed", "checks_api", "pages", "/faq.html", "capped", '"geo"'):
        assert hidden not in text, hidden


def test_sorting() -> None:
    totals = UsageTotals(
        since="2027-01-05",
        days={
            "2027-01-05": UsageDay(
                visits=20,
                visit_countries={"US": 4, "CA": 4, "MX": 1, "DE": 9, "FR": 1, "IN": 1},
            )
        },
    )
    rows = public_summary(totals, now=NOW, countries=COUNTRIES)["visits_by_continent"]
    assert rows == [
        {
            "continent": "Europe",
            "total": 10,
            "countries": [
                {"code": "DE", "name": "Germany", "count": 9},
                {"code": "FR", "name": "France", "count": 1},
            ],
        },
        {
            "continent": "North America",
            "total": 9,
            "countries": [
                {"code": "CA", "name": "Canada", "count": 4},
                {"code": "US", "name": "United States", "count": 4},
                {"code": "MX", "name": "Mexico", "count": 1},
            ],
        },
        {"continent": "Asia", "total": 1, "countries": [{"code": "IN", "name": "India", "count": 1}]},
    ]
    # ties of continents go by name
    tie = UsageTotals(since="2027-01-05", days={"2027-01-05": UsageDay(visit_countries={"IN": 2, "DE": 2})})
    tied = public_summary(tie, now=NOW, countries=COUNTRIES)["visits_by_continent"]
    assert isinstance(tied, list)
    assert [r["continent"] for r in tied] == ["Asia", "Europe"]


@pytest.mark.parametrize(
    ("since", "finished", "ready"),
    [
        ("2027-01-14", 3, False),  # 6 whole days published (14 to 19 January)
        ("2027-01-13", 3, True),  # 7 whole days
        ("2027-01-13", 0, False),  # 7 days, but no finished check yet
    ],
)
def test_home_ready(since: str, finished: int, ready: bool) -> None:
    totals = UsageTotals(since=since, days={since: UsageDay(checks_finished=finished)})
    s = public_summary(totals, now=NOW, countries=COUNTRIES)
    assert s["home_ready"] is ready
    assert s["days_counted"] == (6 if since == "2027-01-14" else 7)


def test_the_current_day_is_never_published() -> None:
    """Polling the numbers must not show a single visit or check as it happens: the counts
    of the current UTC day appear only after it ends."""
    base = _store()
    today = UsageDay(
        visits=1,
        page_views=1,
        checks_started=1,
        checks_finished=1,
        visit_countries={"IS": 1},
        check_countries={"IS": 1},
    )
    with_today = UsageTotals(since=base.since, days={**base.days, "2027-01-20": today})
    before = public_summary(base, now=NOW, countries=COUNTRIES)
    after = public_summary(with_today, now=NOW, countries=COUNTRIES)
    assert before == after
    assert "IS" not in json.dumps(after)
    # the next day it is in
    later = public_summary(with_today, now=NOW + dt.timedelta(days=1), countries=COUNTRIES)
    assert '"IS"' in json.dumps(later)
    # a server that started today publishes no day yet
    fresh = UsageTotals(since="2027-01-20", days={"2027-01-20": today})
    s = public_summary(fresh, now=NOW, countries=COUNTRIES)
    assert s["days_counted"] == 0 and s["totals"] == {
        "visits": 0,
        "page_views": 0,
        "checks_started": 0,
        "checks_finished": 0,
    }


def test_a_capped_day_is_counted_as_incomplete() -> None:
    plain = public_summary(_store(), now=NOW, countries=COUNTRIES)
    assert plain["lower_bound"] is False and plain["incomplete_days"] == 0
    capped = UsageTotals(since="2027-01-05", days={"2027-01-05": UsageDay(visits=3, capped=True)})
    s = public_summary(capped, now=NOW, countries=COUNTRIES)
    assert s["lower_bound"] is True and s["incomplete_days"] == 1


def test_no_database_means_no_attribution() -> None:
    totals = UsageTotals(
        since="2027-01-05", days={"2027-01-05": UsageDay(visits=3, visit_countries={"ZZ": 3})}
    )
    s = public_summary(totals, now=NOW, countries=COUNTRIES)
    assert s["geo_source"] is None and s["countries"] == {"visits": 0, "checks": 0}
    assert s["unknown"] == {"visits": 3, "checks": 0} and s["visits_by_continent"] == []


def test_deterministic() -> None:
    one = json.dumps(public_summary(_store(), now=NOW, countries=COUNTRIES), sort_keys=True)
    two = json.dumps(public_summary(_store(), now=NOW, countries=load_countries()), sort_keys=True)
    assert one == two

    # every number is a non-negative int
    def numbers(value: object) -> list[object]:
        if isinstance(value, dict):
            return [n for v in value.values() for n in numbers(v)]
        if isinstance(value, list):
            return [n for v in value for n in numbers(v)]
        return [value] if isinstance(value, (int, float)) and not isinstance(value, bool) else []

    assert all(isinstance(n, int) and n >= 0 for n in numbers(json.loads(one)))
