"""The core resources end to end through the TestClient: a project is created, ``refs.bib`` is
uploaded, a ``verify`` run answers from the recorded registry exchanges, and every endpoint
returns schema-valid export JSON without PRIVATE fields."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from citeproof.api.routes.projects import ProjectDetail, ProjectView, safe_file_name, upload_path
from citeproof.api.routes.records import RecordDetail, RecordView
from citeproof.api.routes.runs import RunView
from citeproof.api.routes.system import EnginesView, HealthView, ProviderView, VersionView
from citeproof.errors import UnsupportedFormatError
from citeproof.model.document import InputArtifact
from citeproof.model.enums import Severity, Verdict
from citeproof.model.evidence import Evidence
from citeproof.model.issue import Issue, issue_sort_key
from citeproof.model.manifest import RunManifest
from tests.e2e.api_core.helpers import (
    ApiWorld,
    assert_export,
    assert_page,
    import_snapshot,
    isolated_environment,
    open_world,
)
from tests.golden.full_check import scenario as full_check
from tests.golden.verify_bib import scenario as verify_bib

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.slow]

API = "/api/v1"


class World:
    """The shared app, its project and its finished online run."""

    def __init__(self, api: ApiWorld, project_id: str, run_id: str) -> None:
        self.api = api
        self.project_id = project_id
        self.run_id = run_id

    @property
    def client(self) -> Any:
        return self.api.client


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Iterator[World]:
    base = tmp_path_factory.mktemp("api")
    with isolated_environment(base / "home"):
        api = open_world(base)
        try:
            created = api.client.post(f"{API}/projects", json={"name": "paper"})
            assert created.status_code == 201, created.text
            assert_export(created.json(), ProjectDetail)
            assert created.headers["location"] == f"{API}/projects/{created.json()['project_id']}"
            pid = created.json()["project_id"]
            bib = (verify_bib.GOLDEN_DIR / verify_bib.BIB).read_bytes()
            up = api.client.post(
                f"{API}/projects/{pid}/inputs", files=[("files", ("refs.bib", bib, "text/x-bibtex"))]
            )
            assert up.status_code == 201, up.text
            started = api.client.post(
                f"{API}/projects/{pid}/runs", json={"command": "verify", "as_of": verify_bib.AS_OF}
            )
            assert started.status_code == 202, started.text
            run_id = started.json()["run_id"]
            api.services.worker.wait(run_id, timeout_s=600)
            yield World(api, pid, run_id)
        finally:
            api.close()


def _all_pages(client: Any, url: str, params: dict[str, Any] | None = None, limit: int = 7) -> list[Any]:
    items: list[Any] = []
    cursor = None
    while True:
        query = dict(params or {}, limit=limit)
        if cursor:
            query["cursor"] = cursor
        resp = client.get(url, params=query)
        assert resp.status_code == 200, resp.text
        data = resp.json()
        items.extend(data["items"])
        cursor = data["next_cursor"]
        if cursor is None:
            return items


# ----------------------------------------------------------------------------- system
def test_health_version_engines(world: World) -> None:
    client = world.client
    assert_export(client.get(f"{API}/health").json(), HealthView)
    version = assert_export(client.get(f"{API}/version").json(), VersionView)
    assert isinstance(version, VersionView) and version.api == "v1"
    engines = client.get(f"{API}/engines")
    assert engines.status_code == 200
    view = assert_export(engines.json(), EnginesView)
    assert isinstance(view, EnginesView)
    names = [t.name for t in view.tools]
    assert {"bibtex", "biber", "bwrap", "kpsewhich", "pandoc", "prlimit"} <= set(names)
    assert names == sorted(names)
    for tool in view.tools:
        assert tool.available or tool.reason  # an unavailable tool always says why
    assert {r.name for r in view.renderers} >= {"bibtex"}
    assert client.get(f"{API}/engines").json() == engines.json()  # probed once, then cached


def test_providers_report_key_presence_only(tmp_path: Path) -> None:
    secrets = {
        "CITEPROOF_CONTACT_EMAIL": "someone@example.org",
        "CITEPROOF_SEMANTICSCHOLAR_API_KEY": "sk-very-secret-value",
    }
    with isolated_environment(tmp_path / "home", secrets):
        api = open_world(tmp_path)
        try:
            resp = api.client.get(f"{API}/providers")
        finally:
            api.close()
    assert resp.status_code == 200
    assert "someone@example.org" not in resp.text and "sk-very-secret-value" not in resp.text
    data = resp.json()
    views = [assert_export(item, ProviderView) for item in data["items"]]
    by_name = {v.name: v for v in views if isinstance(v, ProviderView)}
    assert list(by_name) == sorted(by_name)
    assert {"crossref", "openalex", "doi_ra", "semanticscholar"} <= set(by_name)
    assert by_name["semanticscholar"].api_key_present
    assert not by_name["crossref"].api_key_present
    assert all(v.contact_email_present for v in by_name.values())
    assert by_name["crossref"].capabilities is not None and by_name["crossref"].builtin
    assert by_name["crossref"].counts_as_registry and not by_name["doi_ra"].counts_as_registry


def test_providers_of_one_project(world: World) -> None:
    resp = world.client.get(f"{API}/providers", params={"project": world.project_id})
    assert resp.status_code == 200
    assert all(not item["api_key_present"] for item in resp.json()["items"])
    unknown = world.client.get(f"{API}/providers", params={"project": "0" * 16})
    assert unknown.status_code == 404


# ----------------------------------------------------------------------------- projects and inputs
def test_projects_list_and_detail(world: World) -> None:
    client = world.client
    page = client.get(f"{API}/projects").json()
    projects = assert_page(page, ProjectView)
    assert [p["project_id"] for p in projects] == [world.project_id]
    assert projects[0]["inputs"] == 1 and projects[0]["latest_run_id"] == world.run_id
    detail = assert_export(client.get(f"{API}/projects/{world.project_id}").json(), ProjectDetail)
    assert isinstance(detail, ProjectDetail) and detail.name == "paper"
    assert client.get(f"{API}/projects/{'f' * 16}").status_code == 404
    dup = client.post(f"{API}/projects", json={"name": "paper"})
    assert dup.status_code == 400 and "already exists" in dup.json()["detail"]
    bad = client.post(f"{API}/projects", json={"name": "../escape"})
    assert bad.status_code == 400


def test_uploads_are_content_addressed_and_idempotent(world: World) -> None:
    client = world.client
    bib = (verify_bib.GOLDEN_DIR / verify_bib.BIB).read_bytes()
    inputs = assert_page(client.get(f"{API}/projects/{world.project_id}/inputs").json(), InputArtifact)
    digest = hashlib.sha256(bib).hexdigest()
    assert inputs == [
        {
            "artifact_id": digest,
            "encoding": "utf-8",
            "format": "bibtex",
            "path": f"uploads/{digest[:16]}/refs.bib",
            "role": "bibliography",
            "size": len(bib),
        }
    ]
    root = Path(client.get(f"{API}/projects/{world.project_id}").json()["root"])
    stored = root / "uploads" / digest[:16] / "refs.bib"
    assert stored.read_bytes() == bib
    again = client.post(
        f"{API}/projects/{world.project_id}/inputs", files=[("files", ("C:\\papers\\refs.bib", bib))]
    )
    assert again.status_code == 201 and again.json()["items"] == inputs
    assert len(client.get(f"{API}/projects/{world.project_id}/inputs").json()["items"]) == 1


def test_upload_and_registration_errors(world: World, tmp_path: Path) -> None:
    client = world.client
    url = f"{API}/projects/{world.project_id}/inputs"
    exe = client.post(url, files=[("files", ("tool.exe", b"MZ"))])
    assert exe.status_code == 422 and exe.json()["type"] == "urn:citeproof:error:input.unsupported_format"
    empty = client.post(url, files=[("other", ("refs.bib", b"@misc{a,}"))])
    assert empty.status_code == 400
    text = client.post(url, content=b"refs.bib", headers={"content-type": "text/plain"})
    assert text.status_code == 400 and "multipart" in text.json()["detail"]
    outside = client.post(url, json={"paths": ["../outside.bib"]})
    assert outside.status_code == 422
    malformed = client.post(url, json={"files": ["refs.bib"]})
    assert malformed.status_code == 400
    unknown = client.post(f"{API}/projects/{'0' * 16}/inputs", files=[("files", ("refs.bib", b"x"))])
    assert unknown.status_code == 404


def test_upload_size_limit(tmp_path: Path) -> None:
    from citeproof.api.app import ApiSettings

    with isolated_environment(tmp_path / "home"):
        api = open_world(
            tmp_path, settings=ApiSettings(workspace=tmp_path / "workspace", max_upload_bytes=64)
        )
        try:
            pid = api.client.post(f"{API}/projects", json={"name": "small"}).json()["project_id"]
            big = api.client.post(f"{API}/projects/{pid}/inputs", files=[("files", ("refs.bib", b"%" * 65))])
            assert big.status_code == 422 and "upload limit" in big.json()["detail"]
            ok = api.client.post(f"{API}/projects/{pid}/inputs", files=[("files", ("refs.bib", b"%" * 64))])
            assert ok.status_code == 201
        finally:
            api.close()


def test_json_registration_of_project_files(tmp_path: Path) -> None:
    project = tmp_path / "paper"
    project.mkdir()
    bib = (verify_bib.GOLDEN_DIR / verify_bib.BIB).read_bytes()
    (project / "refs.bib").write_bytes(bib)
    with isolated_environment(tmp_path / "home"):
        api = open_world(tmp_path, roots=(project,))
        try:
            pid = api.client.get(f"{API}/projects").json()["items"][0]["project_id"]
            resp = api.client.post(f"{API}/projects/{pid}/inputs", json={"paths": ["refs.bib"]})
            assert resp.status_code == 201
            assert [a["path"] for a in resp.json()["items"]] == ["refs.bib"]
        finally:
            api.close()


def test_safe_file_names() -> None:
    assert safe_file_name("../../etc/refs.bib") == "refs.bib"
    assert safe_file_name("C:\\Users\\me\\My Paper (final).TEX") == "My_Paper_final.tex"
    assert safe_file_name(".bib") == "upload.bib"
    assert safe_file_name("Literatur-Übersicht.bib") == "Literatur-_bersicht.bib"
    with pytest.raises(UnsupportedFormatError):
        safe_file_name("refs.bib.exe")
    with pytest.raises(UnsupportedFormatError):
        safe_file_name("")
    assert upload_path(b"x", "a.bib").startswith("uploads/2d711642b726b044/")


# ----------------------------------------------------------------------------- runs
def test_run_status_summary_and_manifest(world: World) -> None:
    client = world.client
    view = assert_export(client.get(f"{API}/runs/{world.run_id}").json(), RunView)
    assert isinstance(view, RunView)
    assert view.status == "finished" and view.error is None and view.command == "verify"
    assert view.summary is not None and view.summary.records == 40
    report = world.api.services.runs.report(world.run_id)
    assert view.result_hash == report.manifest.result_hash
    expected = Counter(verify_bib.EXPECTED_VERDICTS.values())
    assert view.summary.verdicts == dict(sorted(expected.items()))
    manifest_resp = client.get(f"{API}/runs/{world.run_id}/manifest")
    manifest = assert_export(manifest_resp.json(), RunManifest)
    assert manifest == report.manifest.model_copy(update={"host": None})
    assert "host" not in manifest_resp.json()
    runs = assert_page(client.get(f"{API}/projects/{world.project_id}/runs").json(), RunView)
    assert world.run_id in [r["run_id"] for r in runs]


def test_run_errors(world: World) -> None:
    client = world.client
    url = f"{API}/projects/{world.project_id}/runs"
    assert client.get(f"{API}/runs/nope").status_code == 404
    assert client.get(f"{API}/runs/{world.project_id}-999").status_code == 404
    assert client.get(f"{API}/runs/{world.project_id}-999/manifest").status_code == 404
    replay = client.post(url, json={"mode": "replay"})
    assert replay.status_code == 400 and "snapshot_id" in replay.json()["detail"]
    stray = client.post(url, json={"snapshot_id": "a" * 8})
    assert stray.status_code == 400
    strict = client.post(url, json={"strict": True})
    assert strict.status_code == 400
    path = client.post(url, json={"mode": "replay", "snapshot_id": "../../x.cpsnap"})
    assert path.status_code == 400  # snapshots are named by id only
    command = client.post(url, json={"command": "migrate-keys"})
    assert command.status_code == 400
    config = client.post(url, json={"overrides": ["matching.no_such_key=1"]})
    assert config.status_code == 400 and config.json()["type"].startswith("urn:citeproof:error:config")
    missing = client.post(url, json={"mode": "replay", "snapshot_id": "0123456789abcdef"})
    assert missing.status_code == 409 and missing.json()["type"] == "urn:citeproof:error:snapshot"
    empty = client.post(f"{API}/projects", json={"name": "empty"}).json()["project_id"]
    no_inputs = client.post(f"{API}/projects/{empty}/runs", json={})
    assert no_inputs.status_code == 422 and "no inputs" in no_inputs.json()["detail"]


def test_replay_through_the_api_reproduces_the_online_result(world: World) -> None:
    client = world.client
    sid = import_snapshot(world.api.services.env.user_store, verify_bib.SNAPSHOT)  # type: ignore[arg-type]
    started = client.post(
        f"{API}/projects/{world.project_id}/runs",
        json={"command": "verify", "mode": "replay", "snapshot_id": sid[:12], "strict": True},
    )
    assert started.status_code == 202, started.text
    assert started.headers["location"] == f"{API}/runs/{started.json()['run_id']}"
    rid = started.json()["run_id"]
    world.api.services.worker.wait(rid, timeout_s=600)
    replayed = client.get(f"{API}/runs/{rid}").json()
    online = client.get(f"{API}/runs/{world.run_id}").json()
    assert replayed["status"] == "finished" and replayed["mode"] == "replay"
    assert replayed["result_hash"] == online["result_hash"]
    assert replayed["snapshot_id"] == sid
    conflict = client.post(
        f"{API}/projects/{world.project_id}/runs",
        json={"command": "verify", "mode": "replay", "snapshot_id": sid, "as_of": "2020-01-01"},
    )
    assert conflict.status_code == 400 and "as-of" in conflict.json()["detail"]


def test_a_failing_run_reports_its_error(world: World) -> None:
    """A strict replay of another project's snapshot misses requests after it has started."""
    client = world.client
    sid = import_snapshot(world.api.services.env.user_store, full_check.SNAPSHOT)  # type: ignore[arg-type]
    started = client.post(
        f"{API}/projects/{world.project_id}/runs",
        json={"command": "verify", "mode": "replay", "snapshot_id": sid, "strict": True},
    )
    assert started.status_code == 202, started.text
    rid = started.json()["run_id"]
    with pytest.raises(Exception):  # noqa: B017 - the worker re-raises the run's error
        world.api.services.worker.wait(rid, timeout_s=600)
    view = assert_export(client.get(f"{API}/runs/{rid}").json(), RunView)
    assert isinstance(view, RunView)
    assert view.status == "failed" and view.error is not None and view.error.code == "snapshot.miss"
    assert view.summary is None
    assert client.get(f"{API}/runs/{rid}/manifest").status_code == 404
    assert client.get(f"{API}/runs/{rid}/records").status_code == 404


# ----------------------------------------------------------------------------- records
def test_records_list_filters_and_pagination(world: World) -> None:
    client = world.client
    url = f"{API}/runs/{world.run_id}/records"
    first_resp = client.get(url, params={"limit": 5})
    assert client.get(url, params={"limit": 5}).content == first_resp.content  # byte-identical
    first = first_resp.json()
    assert_page(first, RecordView)
    every = _all_pages(client, url)
    assert len(every) == 40 and first["total"] == 40
    assert _all_pages(client, url, limit=40) == every == _all_pages(client, url, limit=3)
    assert {r["key"]: r["verdict"] for r in every} == verify_bib.EXPECTED_VERDICTS
    fabricated = _all_pages(client, url, {"verdict": "likely_fabricated,ID_POINTS_ELSEWHERE"})
    assert sorted(r["key"] for r in fabricated) == sorted(
        k
        for k, v in verify_bib.EXPECTED_VERDICTS.items()
        if v in (Verdict.LIKELY_FABRICATED, Verdict.ID_POINTS_ELSEWHERE)
    )
    search = _all_pages(client, url, {"q": "LECUN2015"})
    assert sorted(r["key"] for r in search) == ["lecun2015deep", "lecun2015nopages", "lecun2015science"]
    by_doi = _all_pages(client, url, {"q": "10.1038/nature14539"})
    assert "lecun2015deep" in [r["key"] for r in by_doi]
    unknown = client.get(url, params={"verdict": "FAKE"})
    assert unknown.status_code == 400 and "unknown verdict" in unknown.json()["detail"]
    cursor = first["next_cursor"]
    other = client.get(url, params={"verdict": "VERIFIED", "cursor": cursor})
    assert other.status_code == 400  # a cursor belongs to one filter


def test_record_detail(world: World) -> None:
    client = world.client
    records = _all_pages(client, f"{API}/runs/{world.run_id}/records", limit=40)
    target = next(r for r in records if r["key"] == "kingma2014adam")
    resp = client.get(f"{API}/runs/{world.run_id}/records/{target['record_id']}")
    detail = assert_export(resp.json(), RecordDetail)
    assert isinstance(detail, RecordDetail)
    assert detail.record.key == "kingma2014adam"
    assert detail.verification is not None
    assert detail.verification.verdict is Verdict.VERIFIED_WITH_CORRECTIONS
    assert detail.field_comparison and detail.field_comparison == detail.verification.best_match.comparisons  # type: ignore[union-attr]
    assert all(i.record_id == target["record_id"] for i in detail.issues)
    missing = client.get(f"{API}/runs/{world.run_id}/records/0000000000000000:0")
    assert missing.status_code == 404


# ----------------------------------------------------------------------------- issues
def test_issues_filters_and_stable_pages(world: World) -> None:
    client = world.client
    url = f"{API}/runs/{world.run_id}/issues"
    report = world.api.services.runs.report(world.run_id)
    every = _all_pages(client, url, limit=9)
    for item in every[:10]:
        assert_export(item, Issue)
    assert every == [json.loads(i.export_json()) for i in report.result.issues]
    assert [issue_sort_key(Issue.model_validate(i)) for i in every] == sorted(
        issue_sort_key(Issue.model_validate(i)) for i in every
    )
    assert _all_pages(client, url, limit=4) == every
    warnings = _all_pages(client, url, {"severity": "warning"})
    assert warnings and all(i["severity"] == Severity.WARNING for i in warnings)
    rule = every[0]["rule_id"]
    assert {i["rule_id"] for i in _all_pages(client, url, {"rule": rule})} == {rule}
    integrity = _all_pages(client, url, {"category": "integrity"})
    assert integrity and {i["category"] for i in integrity} == {"integrity"}
    assert len(_all_pages(client, url, {"suppressed": "false"})) == len(every)
    assert _all_pages(client, url, {"suppressed": "true"}) == []
    for name, value in (("severity", "fatal"), ("category", "nope"), ("baseline_state", "old")):
        bad = client.get(url, params={name: value})
        assert bad.status_code == 400, name
    assert client.get(url, params={"suppressed": "maybe"}).status_code == 400


# ----------------------------------------------------------------------------- evidence
def test_evidence_and_its_body(world: World) -> None:
    client = world.client
    report = world.api.services.runs.report(world.run_id)
    ids = sorted(
        {ref.evidence_id for v in report.result.verifications for s in v.signals for ref in s.evidence}
    )
    assert ids
    with_body = None
    for evidence_id in ids:
        resp = client.get(f"{API}/evidence/{evidence_id}")
        assert resp.status_code == 200, resp.text
        evidence = assert_export(resp.json(), Evidence)
        assert isinstance(evidence, Evidence) and evidence.evidence_id == evidence_id
        if evidence.response_sha256 is not None and with_body is None:
            with_body = evidence
    assert with_body is not None
    body = client.get(f"{API}/evidence/{with_body.evidence_id}/body")
    assert body.status_code == 200
    assert body.headers["content-type"].startswith("text/plain")
    assert body.headers["content-disposition"].startswith("attachment;")
    assert body.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in body.headers["content-security-policy"]
    assert hashlib.sha256(body.content).hexdigest() == with_body.response_sha256
    assert body.headers["x-citeproof-body-sha256"] == with_body.response_sha256
    assert client.get(f"{API}/evidence/{'0' * 64}").status_code == 404
    assert client.get(f"{API}/evidence/{'0' * 64}/body").status_code == 404
    assert client.get(f"{API}/evidence/not-an-id").status_code == 404
