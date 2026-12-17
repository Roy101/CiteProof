"""Shared set-up of the tests of the further web pages.

The world reuses the review projects: ``paper`` (a strict replay of the ``full_check`` golden
snapshot, so every stage ran, including style rendering and statistics) and ``dedupe`` (an
offline ``dedupe`` run over planted duplicates). A form parser reads the values a browser would
submit for a form, so the tests post what the page offers.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlencode

from fastapi.testclient import TestClient
from httpx import Response

from tests.e2e.api_core.helpers import isolated_environment
from tests.e2e.api_review.helpers import ReviewWorld, open_review_world
from tests.e2e.web_core.helpers import HtmlCheck, csrf_of, page

__all__ = [
    "HtmlCheck",
    "csrf_of",
    "form_values",
    "open_more_world",
    "page",
    "post_form",
    "replace",
    "text_of",
]


@contextmanager
def open_more_world(base: Path) -> Iterator[ReviewWorld]:
    """The review projects with one finished run each, with HOME and the user config isolated."""
    with isolated_environment(base / "home"):
        world = open_review_world(base)
        try:
            yield world
        finally:
            world.close()


class _FormReader(HTMLParser):
    """The successful controls of the form posting to ``action`` (as a browser submits it)."""

    def __init__(self, action: str) -> None:
        super().__init__(convert_charrefs=True)
        self.action = action
        self.inside = False
        self.found = False
        self.values: list[tuple[str, str]] = []
        self._select: str | None = None
        self._select_first: str | None = None
        self._select_chosen: str | None = None
        self._textarea: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: (v if v is not None else "") for k, v in attrs}
        if tag == "form" and a.get("action") == self.action and not self.found:
            self.inside = True
            self.found = True
            return
        if not self.inside:
            return
        name = a.get("name")
        if tag == "input" and name and "disabled" not in a:
            kind = a.get("type", "text")
            if kind in ("checkbox", "radio"):
                if "checked" in a:
                    self.values.append((name, a.get("value", "on")))
            elif kind not in ("submit", "button", "file", "reset"):
                self.values.append((name, a.get("value", "")))
        elif tag == "select" and name and "disabled" not in a:
            self._select, self._select_first, self._select_chosen = name, None, None
        elif tag == "option" and self._select is not None:
            value = a.get("value", "")
            if self._select_first is None:
                self._select_first = value
            if "selected" in a:
                self._select_chosen = value
        elif tag == "textarea" and name:
            self._textarea, self._text = name, []

    def handle_data(self, data: str) -> None:
        if self._textarea is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if not self.inside:
            return
        if tag == "form":
            self.inside = False
        elif tag == "select" and self._select is not None:
            chosen = self._select_chosen if self._select_chosen is not None else self._select_first
            if chosen is not None:
                self.values.append((self._select, chosen))
            self._select = None
        elif tag == "textarea" and self._textarea is not None:
            self.values.append((self._textarea, "".join(self._text)))
            self._textarea = None


def form_values(html: str, action: str) -> list[tuple[str, str]]:
    """The name/value pairs the form posting to ``action`` submits unchanged."""
    reader = _FormReader(action)
    reader.feed(html)
    assert reader.found, f"no form posts to {action}"
    return reader.values


def replace(values: list[tuple[str, str]], name: str, *new: str) -> list[tuple[str, str]]:
    """``values`` with every value of ``name`` replaced by ``new`` (none removes the field)."""
    return [(n, v) for n, v in values if n != name] + [(name, v) for v in new]


def post_form(client: TestClient, action: str, values: list[tuple[str, str]]) -> Response:
    """POST url-encoded ``values`` (repeated names kept) without following the redirect."""
    return client.post(
        action,
        content=urlencode(values).encode("ascii"),
        headers={"content-type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )


def text_of(html: str) -> str:
    """The visible text of ``html`` with tags removed and white space collapsed."""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()
