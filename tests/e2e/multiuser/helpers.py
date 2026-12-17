"""Shared helpers of the multi-user tests: a server with accounts or private sessions, one
person's finished check, and the route table of the app."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Response

from citeproof.adapters.accounts import UsersFile, new_account, save_users
from citeproof.api.app import ApiSettings
from citeproof.pipeline.service_impl import LocalServices
from citeproof.pipeline.tenancy import Tenancy
from tests.e2e.api_core.helpers import BASE_URL, ApiWorld, open_world
from tests.golden.verify_bib import scenario as verify_bib

__all__ = [
    "API",
    "BIB",
    "Person",
    "Route",
    "accounts_world",
    "fill",
    "half_bib",
    "login",
    "pick_ids",
    "route_table",
]

API = "/api/v1"
BIB: bytes = (verify_bib.GOLDEN_DIR / verify_bib.BIB).read_bytes()
_PARAM = re.compile(r"\{([^}:]+)(?::[^}]+)?\}")
_CSRF = re.compile(r'name="csrf_token" value="([0-9a-f]{64})"')


@dataclass(frozen=True)
class Route:
    """One route of the app: a method and a path template."""

    method: str
    path: str

    @property
    def params(self) -> tuple[str, ...]:
        return tuple(_PARAM.findall(self.path))

    @property
    def api(self) -> bool:
        return self.path.startswith("/api/")


def _walk(routes: Any, prefix: str = "") -> Iterator[tuple[str, frozenset[str]]]:
    for route in routes:
        path = getattr(route, "path", None)
        if isinstance(path, str):
            yield prefix + path, frozenset(getattr(route, "methods", None) or ())
            continue
        inner = getattr(route, "original_router", None)
        if inner is None:
            continue
        context = getattr(route, "include_context", None)
        yield from _walk(inner.routes, prefix + str(getattr(context, "prefix", "") or ""))


def route_table(app: FastAPI) -> tuple[Route, ...]:
    """Every route of the app (included routers followed), without ``HEAD`` and the static files."""
    out = {
        Route(method, path)
        for path, methods in _walk(app.routes)
        for method in methods
        if method != "HEAD" and not path.startswith("/static")
    }
    assert len(out) > 80, "the route table looks incomplete"
    return tuple(sorted(out, key=lambda r: (r.path, r.method)))


def fill(route: Route, values: Mapping[str, str]) -> str:
    """The path of ``route`` with its parameters replaced by ``values``."""
    missing = [p for p in route.params if p not in values]
    assert not missing, (
        f"{route.method} {route.path}: no test value for the path parameter(s) {missing}; "
        "add them to the id maps of the multi-user tests"
    )
    return _PARAM.sub(lambda m: values[m.group(1)], route.path)


@dataclass
class Person:
    """One person on the server: a browser (cookie jar) and, with accounts, an access code."""

    client: TestClient
    code: str | None = None
    ids: dict[str, str] = field(default_factory=dict)
    #: Kinds of id the person has no value of their own for (see :func:`pick_ids`).
    absent: set[str] = field(default_factory=set)

    @property
    def auth(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.code}"} if self.code else {}

    def api(self, method: str, url: str, **kwargs: Any) -> Response:
        headers = {**self.auth, **kwargs.pop("headers", {})}
        return self.client.request(method, url, headers=headers, **kwargs)

    def csrf(self, path: str = "/") -> str:
        page = self.client.get(path)
        assert page.status_code == 200, page.text
        match = _CSRF.search(page.text)
        assert match is not None
        return match.group(1)


def login(person: Person) -> None:
    """Sign ``person``'s browser in with their access code."""
    assert person.code is not None
    token = person.csrf("/login")
    resp = person.client.post(
        "/login", data={"csrf_token": token, "token": person.code, "next": "/"}, follow_redirects=False
    )
    assert resp.status_code == 303, resp.text


@dataclass
class Server:
    """A server with accounts (``alice``, ``bob`` and the administrator ``root``)."""

    world: ApiWorld
    people: dict[str, Person]
    users_file: Path

    @property
    def app(self) -> FastAPI:
        app: FastAPI = self.world.client.app  # type: ignore[assignment]
        return app

    @property
    def tenancy(self) -> Tenancy:
        tenancy: Tenancy = self.app.state.tenancy
        return tenancy

    def browser(self, **kwargs: Any) -> TestClient:
        return TestClient(self.app, base_url=kwargs.pop("base_url", BASE_URL), **kwargs)

    def services_of(self, person: Person) -> LocalServices:
        """The services that hold ``person``'s projects (for reading ids in assertions)."""
        assert person.code is not None
        tenant = self.tenancy.bearer(person.code)
        assert tenant is not None
        return self.tenancy.services_for(tenant, write=False)

    def close(self) -> None:
        for person in self.people.values():
            person.client.close()
        self.world.close()


def accounts_world(base: Path, *, share_projects: bool = False, roots: tuple[Path, ...] = ()) -> Server:
    users = base / "users.toml"
    codes: dict[str, str] = {}
    accounts = UsersFile()
    for name, admin in (("alice", False), ("bob", False), ("root", True)):
        account, code = new_account(name, admin=admin)
        accounts = accounts.with_account(account)
        codes[name] = code
    save_users(users, accounts)
    settings = ApiSettings(
        workspace=base / "workspace", users_file=users, roots=roots, share_projects=share_projects
    )
    world = open_world(base, settings=settings, roots=roots)
    people = {
        name: Person(TestClient(world.client.app, base_url=BASE_URL), code) for name, code in codes.items()
    }
    return Server(world, people, users)


def half_bib() -> bytes:
    """The second half of the scenario's entries: another person's different bibliography."""
    text = BIB.decode("utf-8")
    starts = [m.start() for m in re.finditer(r"(?m)^@", text)]
    return text[starts[len(starts) // 2] :].encode("utf-8")


def start_check(person: Person, services: LocalServices, *, bib: bytes = BIB, name: str = "paper") -> None:
    """Create a project, upload a bibliography and run a finished check (REST API); records
    the project and run ids in ``person.ids``."""
    created = person.api("POST", f"{API}/projects", json={"name": name})
    assert created.status_code == 201, created.text
    pid = created.json()["project_id"]
    up = person.api(
        "POST", f"{API}/projects/{pid}/inputs", files=[("files", ("refs.bib", bib, "text/x-bibtex"))]
    )
    assert up.status_code == 201, up.text
    started = person.api(
        "POST", f"{API}/projects/{pid}/runs", json={"command": "check", "as_of": verify_bib.AS_OF}
    )
    assert started.status_code == 202, started.text
    rid = started.json()["run_id"]
    services.worker.wait(rid, timeout_s=600)
    person.ids.update(project_id=pid, run_id=rid)


def _content_ids(services: LocalServices, run_id: str) -> dict[str, list[str]]:
    """Ids of a run's records, evidence, corrections and duplicate groups, and its snapshot.

    Most of them are content hashes, so two people who check the same reference share some;
    the tests pick ids only one of them has.
    """
    report = services.runs.report(run_id)
    result = report.result
    return {
        "record_id": sorted(r.record_id for r in result.records),
        "evidence_id": sorted(
            {ref.evidence_id for v in result.verifications for s in v.signals for ref in s.evidence}
        ),
        "correction_id": sorted(c.correction_id for c in result.corrections),
        "group_id": sorted(g.group_id for g in result.duplicate_groups),
        "snapshot_id": [report.manifest.snapshot_id] if report.manifest.snapshot_id else [],
        "identity": sorted(i.fingerprints.identity for i in result.issues),
    }


def pick_ids(owner: Person, mine: LocalServices, other: Person, theirs: LocalServices) -> None:
    """Fill ``owner.ids`` with ids of the owner's run that ``other`` does not also have.

    A kind of id the owner has no unique value for gets an id that names nothing, and its name
    goes to ``owner.absent`` (the owner cannot read it either).
    """
    own = _content_ids(mine, owner.ids["run_id"])
    their = _content_ids(theirs, other.ids["run_id"])
    for kind in ("record_id", "evidence_id", "correction_id", "group_id", "snapshot_id"):
        unique = [v for v in own[kind] if v not in set(their[kind])]
        if unique:
            owner.ids[kind] = unique[0]
        else:
            owner.ids[kind] = "f" * (len(own[kind][0]) if own[kind] else 32)
            owner.absent.add(kind)
    rid = owner.ids["run_id"]
    issues = owner.api("GET", f"{API}/runs/{rid}/issues", params={"limit": 1000}).json()["items"]
    taken = set(their["identity"])
    first = next(i for i in issues if i["fingerprints"]["citeproofIdentity/v1"] not in taken)
    made = owner.api(
        "POST",
        f"{API}/projects/{owner.ids['project_id']}/suppressions",
        json={
            "rule_id": first["rule_id"],
            "identity": first["fingerprints"]["citeproofIdentity/v1"],
            "justification": "Kept on purpose",
        },
    )
    assert made.status_code == 201, made.text
    owner.ids["sid"] = made.json()["items"][0]["suppression_id"]
