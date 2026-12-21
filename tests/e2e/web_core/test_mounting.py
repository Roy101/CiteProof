"""Further web modules are mounted from the fixed module tuple of the app, and the run
navigation and global navigation show their pages only once they are served."""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from citeproof.web.views import NavItem, has_page, render_page, run_nav
from tests.e2e.web_core.helpers import BIB_BYTES, page, run_id_of, start_check, web_world


def _module(name: str, router: APIRouter) -> types.ModuleType:
    module = types.ModuleType(f"citeproof.web.{name}")
    module.router = router  # type: ignore[attr-defined]
    return module


def test_review_and_further_page_modules_are_mounted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    review = APIRouter()

    @review.get("/runs/{run_id}/issues", response_class=HTMLResponse)
    async def issues(request: Request, run_id: str) -> HTMLResponse:
        items = run_nav(request, run_id, "/issues", {"issues": 7})
        return render_page(
            request,
            "pages/error.html.j2",
            {"status": 200, "code": "ok", "detail": "issues", "title": "Issues"},
            title="Issues",
            run_items=items,
        )

    more = APIRouter()

    @more.get("/settings", response_class=HTMLResponse)
    async def settings(request: Request) -> HTMLResponse:
        assert has_page(request, "/settings")
        return render_page(
            request,
            "pages/error.html.j2",
            {"status": 200, "code": "ok", "detail": "settings", "title": "Settings"},
            title="Settings",
            current="/settings",
        )

    monkeypatch.setitem(sys.modules, "citeproof.web.views_review", _module("views_review", review))
    monkeypatch.setitem(sys.modules, "citeproof.web.views_more", _module("views_more", more))
    with web_world(tmp_path) as world:
        assert world.client.app.state.web_modules == (  # type: ignore[attr-defined]
            "views",
            "views_review",
            "views_more",
            "views_workspace",
        )
        rid = run_id_of(start_check(world.client, [("refs.bib", BIB_BYTES)], offline="1"))
        world.services.worker.wait(rid, timeout_s=600)
        text, _ = page(world.client, f"/runs/{rid}")
        assert f'<a href="/runs/{rid}/issues">Issues<span class="count">' in text
        assert '<a href="/settings">Settings</a>' in text
        text, _ = page(world.client, f"/runs/{rid}/issues")
        assert (
            f'<a href="/runs/{rid}/issues" aria-current="page">Issues<span class="count">7</span></a>' in text
        )
        text, _ = page(world.client, "/settings")
        assert '<a href="/settings" aria-current="page">Settings</a>' in text


def test_pages_that_are_not_served_are_not_linked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("views_review", "views_more"):
        monkeypatch.setitem(sys.modules, f"citeproof.web.{name}", types.ModuleType(f"citeproof.web.{name}"))
    with web_world(tmp_path) as world:
        assert world.client.app.state.web_modules == ("views", "views_workspace")  # type: ignore[attr-defined]
        rid = run_id_of(start_check(world.client, [("refs.bib", BIB_BYTES)], offline="1"))
        world.services.worker.wait(rid, timeout_s=600)
        text, _ = page(world.client, f"/runs/{rid}")
        for suffix in ("/issues", "/duplicates", "/corrections", "/citations", "/style", "/stats"):
            assert f'href="/runs/{rid}{suffix}"' not in text
        assert 'href="/settings"' not in text and 'href="/rules"' not in text
        assert NavItem("Projects", "/").href == "/"
