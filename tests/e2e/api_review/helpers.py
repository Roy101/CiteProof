"""Shared set-up of the review endpoint tests: an app with two projects and their finished runs.

* ``paper``: the project of the ``full_check`` golden scenario (``paper.pdf``, ``paper.tex``,
  ``refs.bib``), checked by a strict replay of the committed snapshot, so every stage runs
  (verification, style rendering, comparisons, corrections, statistics) without the network.
* ``dedupe``: the planted duplicates of the ``dedupe`` golden scenario (``paper.tex``,
  ``refs.bib``), analysed by an offline ``dedupe`` run.
"""

from __future__ import annotations

import json
import shutil
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from citeproof.model.manifest import Report
from citeproof.snapshot.bundle import export_bundle, read_bundle
from tests.e2e.api_core.helpers import ApiWorld, import_snapshot, open_world
from tests.golden.dedupe import test_dedupe_golden as dedupe_golden
from tests.golden.full_check import scenario as full_check
from tests.golden.verify_bib import scenario as verify_bib

__all__ = [
    "API",
    "DEDUPE_BODY",
    "REFS_BODY",
    "ProjectWorld",
    "ReviewWorld",
    "all_pages",
    "bundle_as_written_here",
    "open_project_world",
    "open_review_world",
    "replay_body",
    "start_run",
]

API = "/api/v1"

#: True when the zlib module is zlib-ng (CPython 3.14 on Windows), whose DEFLATE output differs
#: from the reference zlib that wrote the committed bundles.
ZLIB_NG = hasattr(zlib, "ZLIBNG_VERSION") or "zlib-ng" in zlib.ZLIB_RUNTIME_VERSION


def bundle_as_written_here(committed: bytes) -> bytes:
    """A committed snapshot bundle as this machine exports it.

    The members are fixed, but the compressed bytes depend on the zlib implementation. With
    the reference zlib the export must be the committed bundle byte for byte.
    """
    again = export_bundle(read_bundle(committed))
    if not ZLIB_NG:
        assert again == committed
    return again


@dataclass
class ReviewWorld:
    api: ApiWorld
    paper: str  # project id
    paper_root: Path
    paper_run: str
    snapshot_id: str
    dedupe: str
    dedupe_root: Path
    dedupe_run: str

    @property
    def client(self) -> TestClient:
        return self.api.client

    def report(self, run_id: str) -> Report:
        return self.api.services.runs.report(run_id)

    def close(self) -> None:
        self.api.close()


def start_run(api: ApiWorld, project_id: str, body: dict[str, Any]) -> str:
    """Start a run through the API and wait until it has finished."""
    resp = api.client.post(f"{API}/projects/{project_id}/runs", json=body)
    assert resp.status_code == 202, resp.text
    run_id = str(resp.json()["run_id"])
    api.services.worker.wait(run_id, timeout_s=600)
    status = api.client.get(f"{API}/runs/{run_id}").json()
    assert status["status"] == "finished", status
    return run_id


def replay_body(snapshot_id: str) -> dict[str, Any]:
    return {"command": "check", "mode": "replay", "snapshot_id": snapshot_id, "strict": True}


DEDUPE_BODY: dict[str, Any] = {"command": "dedupe", "mode": "offline", "as_of": full_check.AS_OF}


def _project(api: ApiWorld, name: str, source: Path, paths: tuple[str, ...]) -> tuple[str, Path]:
    created = api.client.post(f"{API}/projects", json={"name": name})
    assert created.status_code == 201, created.text
    pid = str(created.json()["project_id"])
    root = api.settings.workspace / name if api.settings.workspace is not None else Path()
    for rel in paths:
        shutil.copy(source / rel, root / rel)
    registered = api.client.post(f"{API}/projects/{pid}/inputs", json={"paths": list(paths)})
    assert registered.status_code == 201, registered.text
    return pid, root


def open_review_world(base: Path) -> ReviewWorld:
    """Both projects with one finished run each (call inside ``isolated_environment``)."""
    api = open_world(base)
    try:
        paper, paper_root = _project(api, "paper", full_check.PROJECT, full_check.PATHS)
        assert api.services.env.user_store is not None
        sid = import_snapshot(api.services.env.user_store, full_check.SNAPSHOT)
        paper_run = start_run(api, paper, replay_body(sid))
        dedupe, dedupe_root = _project(api, "dedupe", dedupe_golden.PROJECT, dedupe_golden.PATHS)
        dedupe_run = start_run(api, dedupe, DEDUPE_BODY)
    except BaseException:
        api.close()
        raise
    return ReviewWorld(api, paper, paper_root, paper_run, sid, dedupe, dedupe_root, dedupe_run)


@dataclass
class ProjectWorld:
    """An app with one project and its first finished run."""

    api: ApiWorld
    project_id: str
    root: Path
    run_id: str

    @property
    def client(self) -> TestClient:
        return self.api.client

    def report(self, run_id: str) -> Report:
        return self.api.services.runs.report(run_id)

    def run(self, body: dict[str, Any]) -> str:
        return start_run(self.api, self.project_id, body)

    def close(self) -> None:
        self.api.close()


#: Runs of the ``refs`` project: an online check answered by the recorded registry exchanges.
REFS_BODY: dict[str, Any] = {"command": "check", "as_of": verify_bib.AS_OF}


def open_project_world(base: Path, which: str) -> ProjectWorld:
    """``dedupe`` (offline ``dedupe`` run over the planted duplicates) or ``refs`` (online
    ``check`` of the ``verify_bib`` bibliography, answered by recorded registry exchanges)."""
    api = open_world(base)
    try:
        if which == "dedupe":
            pid, root = _project(api, "dedupe", dedupe_golden.PROJECT, dedupe_golden.PATHS)
            body = DEDUPE_BODY
        elif which == "refs":
            pid, root = _project(api, "refs", verify_bib.GOLDEN_DIR, (verify_bib.BIB,))
            body = REFS_BODY
        else:  # pragma: no cover - test set-up error
            raise ValueError(which)
        run_id = start_run(api, pid, body)
    except BaseException:
        api.close()
        raise
    return ProjectWorld(api, pid, root, run_id)


def all_pages(
    client: TestClient, url: str, params: dict[str, Any] | None = None, limit: int = 7
) -> list[Any]:
    """Every item of a paginated listing, following ``next_cursor``."""
    items: list[Any] = []
    cursor: str | None = None
    while True:
        query = {**(params or {}), "limit": limit}
        if cursor:
            query["cursor"] = cursor
        resp = client.get(url, params=query)
        assert resp.status_code == 200, resp.text
        page = resp.json()
        items.extend(page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            assert page["total"] == len(items)
            return items


def exported(model: Any) -> Any:
    """The export JSON form of a model, as the API returns it."""
    return json.loads(model.export_json())
