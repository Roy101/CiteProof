"""The usage totals file: canonical form, schema, atomic writes that add, locks, file mode."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from citeproof.adapters import usage_store
from citeproof.adapters.usage_store import (
    USAGE_FILE,
    UsageDay,
    UsageStoreError,
    UsageTotals,
    add_deltas,
    hold_server_lock,
    parse_totals,
    read_totals,
    render_totals,
    reset,
)

pytestmark = pytest.mark.posix

DAY = UsageDay(
    visits=40,
    page_views=131,
    checks_started=9,
    checks_finished=8,
    checks_failed=1,
    checks_api=1,
    visit_countries={"CA": 31, "IN": 4, "US": 3, "ZZ": 2},
    check_countries={"CA": 7, "IN": 1},
    pages={"/": 60, "/about": 9, "/accuracy.html": 12},
    capped=False,
    geo="2026-12",
)


def _valid() -> dict[str, object]:
    data: dict[str, object] = json.loads(
        render_totals(UsageTotals(since="2027-01-05", days={"2027-01-05": DAY}))
    )
    return data


def test_canonical_round_trip(tmp_path: Path) -> None:
    totals = add_deltas(tmp_path, {"2027-01-05": DAY})
    text = (tmp_path / USAGE_FILE).read_text(encoding="ascii")
    assert text == render_totals(totals) and text.endswith("}\n")
    assert text.startswith('{\n "days": {\n  "2027-01-05": {\n   "capped": false,')
    assert json.dumps(json.loads(text), indent=1, sort_keys=True) + "\n" == text
    assert read_totals(tmp_path) == totals == UsageTotals(since="2027-01-05", days={"2027-01-05": DAY})
    assert parse_totals(text) == totals


def test_nothing_counted_yet(tmp_path: Path) -> None:
    assert read_totals(tmp_path) is None
    with pytest.raises(UsageStoreError):
        add_deltas(tmp_path, {})


def test_flushes_add_instead_of_overwriting(tmp_path: Path) -> None:
    add_deltas(tmp_path, {"2027-01-05": DAY})
    again = add_deltas(
        tmp_path, {"2027-01-05": DAY, "2027-01-06": UsageDay(visits=1, visit_countries={"DE": 1})}
    )
    assert again.since == "2027-01-05"
    first = again.days["2027-01-05"]
    assert first.visits == 80 and first.page_views == 262 and first.visit_countries["CA"] == 62
    assert first.pages == {"/": 120, "/about": 18, "/accuracy.html": 24}
    assert again.days["2027-01-06"].visit_countries == {"DE": 1}


def test_a_flush_after_a_reset_adds_only_its_own_counts(tmp_path: Path) -> None:
    add_deltas(tmp_path, {"2027-01-05": DAY})
    backup = reset(tmp_path, "2027-01-06", stamp="20270106T100000Z")
    assert backup is not None and backup.name == "usage-before-reset-20270106T100000Z.json"
    assert parse_totals(backup.read_text(encoding="ascii")).days["2027-01-05"] == DAY
    assert read_totals(tmp_path) == UsageTotals(since="2027-01-06")
    # the running server's next flush: counts of the day before the reset are dropped
    after = add_deltas(tmp_path, {"2027-01-05": DAY, "2027-01-06": UsageDay(visits=2)})
    assert after == UsageTotals(since="2027-01-06", days={"2027-01-06": UsageDay(visits=2)})
    with pytest.raises(UsageStoreError, match="already exists"):
        reset(tmp_path, "2027-01-06", stamp="20270106T100000Z")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda d: d.update(format=2), "format"),
        (lambda d: d.update(extra=1), "unknown fields"),
        (lambda d: d.update(since="2027-1-5"), "since"),
        (lambda d: d.update(since="2027-02-30"), "real date"),
        (lambda d: d["days"].update({"yesterday": d["days"]["2027-01-05"]}), "date"),
        (lambda d: d["days"]["2027-01-05"].update(visits=-1), "visits"),
        (lambda d: d["days"]["2027-01-05"].update(visits=1.5), "visits"),
        (lambda d: d["days"]["2027-01-05"].update(visits=True), "visits"),
        (lambda d: d["days"]["2027-01-05"].update(address="1.2.3.4"), "unknown fields"),
        (lambda d: d["days"]["2027-01-05"].pop("pages"), "lacks"),
        (lambda d: d["days"]["2027-01-05"]["visit_countries"].update(ca=1), "country code"),
        (lambda d: d["days"]["2027-01-05"]["visit_countries"].update({"1.2.3.4": 1}), "country code"),
        (lambda d: d["days"]["2027-01-05"]["check_countries"].update(CAN=1), "country code"),
        (lambda d: d["days"]["2027-01-05"]["pages"].update({"/search?q=x": 1}), "page address"),
        (lambda d: d["days"]["2027-01-05"]["pages"].update({"/../etc/passwd": 1}), "page address"),
        (lambda d: d["days"]["2027-01-05"]["pages"].update({"/Mozilla 5.0": 1}), "page address"),
        (
            lambda d: d["days"]["2027-01-05"]["pages"].update({f"/p{i}.html": 1 for i in range(300)}),
            "entries",
        ),
        (lambda d: d["days"]["2027-01-05"].update(capped="no"), "capped"),
        (lambda d: d["days"]["2027-01-05"].update(geo="December"), "geo"),
    ],
)
def test_schema_refusals(change: object, message: str) -> None:
    data = _valid()
    change(data)  # type: ignore[operator]
    with pytest.raises(UsageStoreError, match=message):
        parse_totals(json.dumps(data))


@pytest.mark.parametrize("text", ["", "not json", "[]", '{"format": 1}'])
def test_unreadable_files(text: str) -> None:
    with pytest.raises(UsageStoreError):
        parse_totals(text)


def test_a_corrupt_file_is_never_overwritten(tmp_path: Path) -> None:
    (tmp_path / USAGE_FILE).write_text('{"format": 1, "since": "2027-01-05", "days": {"x": 1}}\n')
    before = (tmp_path / USAGE_FILE).read_bytes()
    with pytest.raises(UsageStoreError):
        add_deltas(tmp_path, {"2027-01-06": UsageDay(visits=1)})
    with pytest.raises(UsageStoreError):
        read_totals(tmp_path)
    assert (tmp_path / USAGE_FILE).read_bytes() == before


def test_an_interrupted_write_leaves_the_old_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    add_deltas(tmp_path, {"2027-01-05": DAY})
    before = (tmp_path / USAGE_FILE).read_bytes()

    def broken(src: object, dst: object) -> None:
        raise OSError("disk gone")

    monkeypatch.setattr("citeproof.adapters.usage_store.os.replace", broken)
    with pytest.raises(OSError, match="disk gone"):
        add_deltas(tmp_path, {"2027-01-05": DAY})
    monkeypatch.undo()
    assert (tmp_path / USAGE_FILE).read_bytes() == before
    assert not (tmp_path / (USAGE_FILE + ".tmp")).exists()


def test_the_file_is_readable_by_its_owner_only(tmp_path: Path) -> None:
    old = os.umask(0)
    try:
        add_deltas(tmp_path, {"2027-01-05": DAY})
    finally:
        os.umask(old)
    assert stat.S_IMODE((tmp_path / USAGE_FILE).stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "usage.lock").stat().st_mode) == 0o600


def test_a_second_server_on_the_same_folder_is_refused(tmp_path: Path) -> None:
    with hold_server_lock(tmp_path):
        with pytest.raises(UsageStoreError, match="another server"), hold_server_lock(tmp_path):
            pass
        # reading and writing (usage show, reset) still work while a server counts
        add_deltas(tmp_path, {"2027-01-05": DAY})
        assert read_totals(tmp_path) is not None
    with hold_server_lock(tmp_path):  # free again once the first one stopped
        pass


def test_windows_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("citeproof.adapters.usage_store.sys.platform", "win32")
    with pytest.raises(UsageStoreError, match="Windows"):
        read_totals(tmp_path)
    with pytest.raises(UsageStoreError, match="Windows"), hold_server_lock(tmp_path):
        pass


def test_page_keys() -> None:
    for good in ("/", "/about", "/faq.html", "/guides/x.html", "/docs/"):
        assert usage_store.is_page_key(good), good
    for bad in ("", "about", "/x.md", "/a b.html", "/?q=1", "//", "/" + "a" * 300 + ".html"):
        assert not usage_store.is_page_key(bad), bad
