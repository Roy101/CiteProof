"""Shared helpers of the REST API tests: an isolated environment, an app over recorded registry
answers, and checks that a response is schema-valid export JSON."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

from citeproof.adapters.clock import FakeClock
from citeproof.adapters.storage.evidence_store import EvidenceStore
from citeproof.adapters.storage.sqlite import USER_STORE_SCHEMA, open_database
from citeproof.api.app import ApiSettings, create_app
from citeproof.model.base import CPModel
from citeproof.pipeline.service_impl import LocalServices, RunEnvironment
from citeproof.snapshot.bundle import import_bundle
from tests.golden.verify_bib import scenario as verify_bib

__all__ = [
    "BASE_URL",
    "ApiWorld",
    "assert_export",
    "assert_page",
    "import_snapshot",
    "isolated_environment",
    "open_world",
    "private_field_names",
]

#: Requests must name a loopback host while the server listens on one.
BASE_URL = "http://127.0.0.1"


@contextmanager
def isolated_environment(home: Path, extra: dict[str, str] | None = None) -> Iterator[None]:
    """No CiteProof variables or user configuration of the machine running the tests."""
    with pytest.MonkeyPatch.context() as mp:
        for name in list(os.environ):
            if name.startswith("CITEPROOF_"):
                mp.delenv(name)
        mp.setenv("XDG_CONFIG_HOME", str(home / "config"))
        mp.setenv("XDG_CACHE_HOME", str(home / "cache"))
        mp.setenv("HOME", str(home))
        mp.setenv("USERPROFILE", str(home))
        for key, value in (extra or {}).items():
            mp.setenv(key, value)
        yield


@dataclass
class ApiWorld:
    """An app whose online runs answer from the recorded ``verify_bib`` registry exchanges."""

    client: TestClient
    services: LocalServices
    settings: ApiSettings
    base: Path
    #: online runs send the requests of the version that made the recording (scenario.as_recorded)
    recorded: AbstractContextManager[object]

    def close(self) -> None:
        self.client.close()
        self.services.close()
        self.recorded.__exit__(None, None, None)


def open_world(base: Path, *, settings: ApiSettings | None = None, roots: tuple[Path, ...] = ()) -> ApiWorld:
    recorded = verify_bib.as_recorded()
    recorded.__enter__()
    clock = FakeClock(verify_bib.START)
    env = RunEnvironment(
        clock=clock,
        sleeper=clock,
        user_store=base / "home" / "store.sqlite",
        network=verify_bib.fixture_transport(verify_bib.load_bundle()),
    )
    workspace = base / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    services = LocalServices.open(roots=roots, workspace=workspace, env=env)
    cfg = settings if settings is not None else ApiSettings(workspace=workspace)
    app = create_app(cfg, services=services)
    return ApiWorld(TestClient(app, base_url=BASE_URL), services, cfg, base, recorded)


def import_snapshot(store_path: Path, bundle_path: Path) -> str:
    """Import a snapshot bundle into a user store; returns the snapshot id."""
    store_path.parent.mkdir(parents=True, exist_ok=True)
    conn = open_database(store_path, USER_STORE_SCHEMA)
    try:
        return import_bundle(EvidenceStore(conn), bundle_path).snapshot_id
    finally:
        conn.close()


def private_field_names() -> frozenset[str]:
    """Names (and aliases) of every PRIVATE field of every CiteProof model."""
    names: set[str] = set()
    seen: set[type] = set()
    stack: list[type] = [CPModel]
    while stack:
        cls = stack.pop()
        if cls in seen:
            continue
        seen.add(cls)
        stack.extend(cls.__subclasses__())
        fields = getattr(cls, "model_fields", {})
        for name, info in fields.items():
            extra = info.json_schema_extra
            if isinstance(extra, dict) and extra.get("citeproof_private"):
                names.add(info.alias or name)
    return frozenset(names)


def _keys(value: Any) -> Iterator[str]:
    if isinstance(value, dict):
        for k, v in value.items():
            yield k
            yield from _keys(v)
    elif isinstance(value, list):
        for v in value:
            yield from _keys(v)


def assert_export(data: Any, model: type[CPModel]) -> CPModel:
    """``data`` is valid against the model's JSON schema and validator, without PRIVATE fields."""
    schema = model.model_json_schema(mode="serialization", by_alias=True)
    errors = sorted(Draft202012Validator(schema).iter_errors(data), key=lambda e: list(e.path))
    assert not errors, [f"{list(e.path)}: {e.message}" for e in errors[:5]]
    leaked = set(_keys(data)) & private_field_names()
    assert not leaked, leaked
    parsed = model.model_validate(data)
    assert isinstance(parsed, model)
    return parsed


def assert_page(data: Any, model: type[CPModel]) -> list[Any]:
    """A list page: its keys, and every item valid export JSON of ``model``."""
    assert set(data) == {"items", "limit", "next_cursor", "total"}, sorted(data)
    assert isinstance(data["total"], int) and data["total"] >= len(data["items"])
    for item in data["items"]:
        assert_export(item, model)
    return list(data["items"])
