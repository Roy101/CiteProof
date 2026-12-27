"""Shared helpers of the web page tests: an app over recorded registry answers, form tokens,
uploads and a parser that collects the structure of a page."""

from __future__ import annotations

import io
import re
import time
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from fastapi.testclient import TestClient
from httpx import Response

from citeproof.api.app import ApiSettings
from tests.e2e.api_core.helpers import ApiWorld, isolated_environment, open_world
from tests.golden.verify_bib import scenario as verify_bib
from tests.unit.report_html.helpers import HtmlCheck, check_html

__all__ = [
    "BIB_BYTES",
    "HtmlCheck",
    "csrf_of",
    "page",
    "start_check",
    "web_world",
    "zip_bytes",
]

#: The bibliography of the recorded scenario (40 entries).
BIB_BYTES: bytes = (verify_bib.GOLDEN_DIR / verify_bib.BIB).read_bytes()
_TOKEN = re.compile(r'name="csrf_token" value="([0-9a-f]{64})"')


@contextmanager
def web_world(base: Path, *, settings: ApiSettings | None = None) -> Iterator[ApiWorld]:
    """An app with a workspace whose online runs answer from recorded registry exchanges."""
    with isolated_environment(base / "home"):
        world = open_world(base, settings=settings)
        try:
            yield world
        finally:
            world.close()


def csrf_of(client: TestClient, path: str = "/") -> str:
    """The CSRF token of the forms on ``path`` (the browser cookie is kept by ``client``)."""
    response = client.get(path)
    assert response.status_code == 200, response.text
    match = _TOKEN.search(response.text)
    assert match is not None, "the page has no form with a CSRF token"
    return match.group(1)


def start_check(
    client: TestClient,
    files: list[tuple[str, bytes]],
    *,
    follow_queue: bool = True,
    **fields: str,
) -> Response:
    """Submit the New check form (without following the redirect to the progress page).

    The form waits a moment for the run to be recorded and otherwise answers with the queue
    page of the check (on a busy machine); with ``follow_queue`` that page is followed until it
    redirects to the run's progress page, and that redirect is returned."""
    data = {"csrf_token": csrf_of(client), **fields}
    response = client.post(
        "/checks",
        data=data,
        files=[("files", (name, content, "application/octet-stream")) for name, content in files],
        follow_redirects=False,
    )
    if not follow_queue:
        return response
    deadline = time.monotonic() + 600
    while response.status_code == 303 and response.headers["location"].startswith("/queue/"):
        location = response.headers["location"]
        answer = client.get(location, follow_redirects=False)
        if answer.status_code == 303:
            response = answer
            continue
        assert answer.status_code == 200 and time.monotonic() < deadline, (location, answer.status_code)
        time.sleep(0.1)
    return response


def run_id_of(response: Response) -> str:
    """The run id of the progress page a check redirected to."""
    assert response.status_code == 303, response.text
    location = response.headers["location"]
    match = re.fullmatch(r"/runs/([^/]+)/progress", location)
    assert match is not None, location
    return match.group(1)


def page(client: TestClient, path: str, status: int = 200) -> tuple[str, HtmlCheck]:
    """GET ``path``; its text and parsed structure (well-formedness is asserted)."""
    response = client.get(path, follow_redirects=False)
    assert response.status_code == status, (path, response.status_code, response.text[:500])
    assert response.headers["content-type"].startswith("text/html")
    checker = check_html(response.content)
    assert checker.errors == [], (path, checker.errors)
    return response.text, checker


def zip_bytes(members: list[tuple[str, bytes]]) -> bytes:
    """A .zip archive holding ``members`` (name, content)."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in members:
            archive.writestr(name, content)
    return buffer.getvalue()


def settings_for(base: Path, **kwargs: object) -> ApiSettings:
    """Server settings with the test workspace."""
    return ApiSettings(workspace=base / "workspace", **kwargs)  # type: ignore[arg-type]
