"""Sorted lists with opaque cursors: pages are stable, cover every item once, survive inserts and
refuse cursors of another listing."""

from __future__ import annotations

import base64
import json

import pytest

from citeproof.api.app import MAX_LIMIT, paginate
from citeproof.errors import UsageError

pytestmark = [pytest.mark.e2e]

ITEMS = [{"name": f"item{i:03d}", "n": i} for i in range(0, 50, 2)]


def _key(item: dict[str, object]) -> tuple[str | int, ...]:
    return (str(item["name"]), int(item["n"]))  # type: ignore[call-overload]


def _page(
    items: list[dict[str, object]], cursor: str | None, limit: int, scope: str = "s"
) -> dict[str, object]:
    resp = paginate(items, key=_key, scope=scope, cursor=cursor, limit=limit)
    assert resp.media_type == "application/json"
    return json.loads(resp.body)  # type: ignore[no-any-return]


def _all(items: list[dict[str, object]], limit: int) -> list[dict[str, object]]:
    out: list[dict[str, object]] = []
    cursor = None
    while True:
        page = _page(items, cursor, limit)
        out.extend(page["items"])  # type: ignore[arg-type]
        cursor = page["next_cursor"]  # type: ignore[assignment]
        if cursor is None:
            return out


@pytest.mark.parametrize("limit", [1, 3, 7, 25, 100])
def test_pages_cover_every_item_once_in_order(limit: int) -> None:
    shuffled = ITEMS[::-1]
    assert _all(shuffled, limit) == sorted(ITEMS, key=_key)
    first = _page(shuffled, None, limit)
    assert first["total"] == len(ITEMS) and first["limit"] == limit


def test_pages_are_stable_and_survive_inserts() -> None:
    first = _page(ITEMS, None, 5)
    second = _page(ITEMS, first["next_cursor"], 5)  # type: ignore[arg-type]
    assert _page(ITEMS, first["next_cursor"], 5) == second  # same cursor, same page
    grown = [*ITEMS, {"name": "item000a", "n": -1}, {"name": "item999", "n": 99}]
    after_insert = _page(grown, first["next_cursor"], 5)  # type: ignore[arg-type]
    assert after_insert["items"] == second["items"]  # an insert before the cursor shifts nothing
    assert after_insert["total"] == len(grown)


def test_cursor_is_opaque_and_bound_to_its_listing() -> None:
    cursor = _page(ITEMS, None, 2)["next_cursor"]
    assert isinstance(cursor, str) and "item" not in cursor
    with pytest.raises(UsageError, match="another listing"):
        _page(ITEMS, cursor, 2, scope="other")
    for bad in ("%%%", "bm90IGpzb24", base64.urlsafe_b64encode(b'{"k": "x"}').decode()):
        with pytest.raises(UsageError, match="invalid cursor"):
            _page(ITEMS, bad, 2)


def test_last_page_has_no_cursor_and_limits_are_checked() -> None:
    last = _page(ITEMS, None, len(ITEMS))
    assert last["next_cursor"] is None
    assert _page([], None, 10) == {"items": [], "limit": 10, "next_cursor": None, "total": 0}
    for limit in (0, -1, MAX_LIMIT + 1):
        with pytest.raises(UsageError, match="limit"):
            _page(ITEMS, None, limit)
