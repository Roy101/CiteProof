"""The one-click "Accept all safe fixes" on a hosted server with private sessions (no account):
it works for the visitor who ran the check, and another visitor can neither see the set nor
accept it."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from citeproof.api.app import ApiSettings
from citeproof.model.enums import ApprovalState
from citeproof.pipeline.tenancy import PRIVATE_COOKIE, Tenancy
from tests.e2e.api_core.helpers import BASE_URL, ApiWorld, isolated_environment, open_world
from tests.e2e.multiuser.helpers import API, Person, start_check

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.slow]


@pytest.fixture
def private(tmp_path: Path) -> Iterator[ApiWorld]:
    with isolated_environment(tmp_path / "home"):
        settings = ApiSettings(workspace=tmp_path / "workspace", private_sessions=True, session_hours=2)
        world = open_world(tmp_path, settings=settings)
        try:
            yield world
        finally:
            world.close()


def _browser(world: ApiWorld, **kwargs: Any) -> Person:
    person = Person(TestClient(world.client.app, base_url=BASE_URL, **kwargs))
    person.client.get("/")
    return person


def test_a_private_session_accepts_its_own_safe_fixes_only(private: ApiWorld) -> None:
    tenancy: Tenancy = private.client.app.state.tenancy  # type: ignore[attr-defined]
    mine, theirs = _browser(private), _browser(private)
    tenant, _ = tenancy.private_session(mine.client.cookies[PRIVATE_COOKIE], may_create=False)
    assert tenant is not None
    services = tenancy.services_for(tenant, write=False)
    start_check(mine, services)
    rid, pid = mine.ids["run_id"], mine.ids["project_id"]
    url = f"/runs/{rid}/corrections/accept-safe"

    # the other visitor: not found, on the pages and in the API, and nothing changes
    assert theirs.client.get(url).status_code == 404
    assert theirs.api("GET", f"{API}/runs/{rid}/corrections/safe").status_code == 404
    safe = mine.api("GET", f"{API}/runs/{rid}/corrections/safe").json()
    assert safe["count"] > 0
    stolen = theirs.api("POST", f"{API}/runs/{rid}/corrections/accept-safe", json={"digest": safe["digest"]})
    assert stolen.status_code == 404
    forged = theirs.client.post(
        url, data={"csrf_token": theirs.csrf("/"), "digest": safe["digest"]}, follow_redirects=False
    )
    assert forged.status_code == 404
    assert services.approvals.decisions(pid) == {}

    # the visitor who ran the check
    confirm = mine.client.get(url)
    assert confirm.status_code == 200
    match = re.search(r'name="digest" value="([0-9a-f]{64})"', confirm.text)
    assert match is not None and match.group(1) == safe["digest"]
    done = mine.client.post(
        url, data={"csrf_token": mine.csrf(url), "digest": match.group(1)}, follow_redirects=False
    )
    assert done.status_code == 303, done.text
    stored = services.approvals.decisions(pid)
    assert {cid for cid, (state, _) in stored.items() if state is ApprovalState.APPROVED} == set(
        safe["pending_ids"]
    )
    for person in (mine, theirs):
        person.client.close()
