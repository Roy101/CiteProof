"""Review endpoints that change project state, end to end through the TestClient.

* An approval made through the API is recorded as USER evidence and changes the next run's
  ``RunManifest.state.approvals_sha256`` and its corrected ``.bib``.
* A suppression without a justification is a 400; suppressions are applied by the next run and
  go to the suppression file when the project configures one.
* A baseline taken from a run is used by the next run, and ``/runs/{rid}/compare`` sorts the
  findings into new, unchanged, updated and absent ones.
* The rule configuration changes the next run's effective severities and disabled rules.
* Snapshot import verifies the bundle: a zip-slip or tampered bundle is refused with 409 and
  nothing is stored.
"""

from __future__ import annotations

import hashlib
import io
import re
import zipfile
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

import pytest

from citeproof.api.routes.corrections import CorrectionView
from citeproof.api.routes.rules import RuleConfigView, RuleView
from citeproof.api.routes.snapshots import SnapshotView
from citeproof.api.routes.suppressions import BaselineView, CompareView, SuppressionView, suppression_id
from citeproof.model.enums import ApprovalState, BaselineState, EvidenceKind, Severity
from citeproof.model.evidence import Evidence
from citeproof.model.issue import SuppressionRecord
from citeproof.pipeline.admin import read_suppressions
from tests.e2e.api_core.helpers import assert_export, assert_page, isolated_environment
from tests.e2e.api_review.helpers import (
    API,
    DEDUPE_BODY,
    REFS_BODY,
    ProjectWorld,
    _project,
    all_pages,
    bundle_as_written_here,
    open_project_world,
    start_run,
)
from tests.golden.verify_bib import scenario as verify_bib

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.slow]


@pytest.fixture
def dedupe(tmp_path: Path) -> Iterator[ProjectWorld]:
    with isolated_environment(tmp_path / "home"):
        w = open_project_world(tmp_path, "dedupe")
        try:
            yield w
        finally:
            w.close()


@pytest.fixture
def refs(tmp_path: Path) -> Iterator[ProjectWorld]:
    with isolated_environment(tmp_path / "home"):
        w = open_project_world(tmp_path, "refs")
        try:
            yield w
        finally:
            w.close()


# ----------------------------------------------------------------------------- approvals
def _entry(bib: bytes, key: str) -> str:
    text = bib.decode("utf-8")
    start = text.index("{" + key + ",")
    return text[start : text.index("\n}", start)]


def test_an_api_approval_changes_the_next_run(refs: ProjectWorld) -> None:
    client = refs.client
    first = refs.report(refs.run_id)
    target = next(
        c for c in first.result.corrections if c.key == "hochreiter1997nodoi" and c.diffs[0].field == "doi"
    )
    doi = str(target.diffs[0].after)
    original = (verify_bib.GOLDEN_DIR / verify_bib.BIB).read_bytes()
    before = client.get(f"{API}/runs/{refs.run_id}/exports/bib-corrected")
    assert before.status_code == 200
    assert not re.search(r"\n\s*doi\s*=", _entry(before.content, "hochreiter1997nodoi"))

    resp = client.patch(
        f"{API}/corrections/{target.correction_id}", json={"state": "APPROVED", "note": "checked the DOI"}
    )
    assert resp.status_code == 200, resp.text
    view = assert_export(resp.json(), CorrectionView)
    assert isinstance(view, CorrectionView)
    assert view.project_id == refs.project_id and view.decision is not None
    assert view.decision.state is ApprovalState.APPROVED and view.decision.note == "checked the DOI"
    assert view.decision.evidence_id is not None
    evidence = assert_export(client.get(f"{API}/evidence/{view.decision.evidence_id}").json(), Evidence)
    assert isinstance(evidence, Evidence) and evidence.kind is EvidenceKind.USER
    body = client.get(f"{API}/evidence/{view.decision.evidence_id}/body")
    assert b'"decision":"approved"' in body.content and target.correction_id.encode() in body.content
    listed = all_pages(client, f"{API}/runs/{refs.run_id}/corrections", {"key": "hochreiter1997nodoi"})
    assert [
        i["decision"]["state"] for i in listed if i["correction"]["correction_id"] == target.correction_id
    ] == ["approved"]

    second_run = refs.run(REFS_BODY)
    second = refs.report(second_run)
    assert second.manifest.state.approvals_sha256 != first.manifest.state.approvals_sha256
    assert second.manifest.result_hash != first.manifest.result_hash
    approved = next(c for c in second.result.corrections if c.correction_id == target.correction_id)
    assert approved.state is ApprovalState.APPROVED
    after = client.get(f"{API}/runs/{second_run}/exports/bib-corrected")
    entry = _entry(after.content, "hochreiter1997nodoi")
    assert re.search(r"\n\s*doi\s*=", entry) and doi.strip("{}") in entry
    diff = client.get(f"{API}/runs/{second_run}/exports/diff").content.decode("utf-8")
    assert "+++ b/refs.bib" in diff and doi.strip("{}") in diff
    assert (refs.root / verify_bib.BIB).read_bytes() == original  # the input itself is never changed
    assert client.get(f"{API}/runs/{refs.run_id}/exports/bib-corrected").content == before.content

    # the evidence export of an online run lists the evidence the report cites
    evidence_json = client.get(f"{API}/runs/{second_run}/exports/json", params={"file": "evidence.json"})
    assert evidence_json.status_code == 200 and b'"evidence":[' in evidence_json.content

    withdrawn = client.patch(f"{API}/corrections/{target.correction_id}", json={"state": "proposed"})
    assert withdrawn.status_code == 200 and withdrawn.json()["decision"] is None
    third = refs.report(refs.run(REFS_BODY))
    assert third.manifest.state.approvals_sha256 == first.manifest.state.approvals_sha256
    assert third.manifest.result_hash == first.manifest.result_hash

    rejected = client.patch(
        f"{API}/corrections/{target.correction_id}", json={"state": "rejected", "note": ""}
    )
    assert rejected.json()["decision"]["state"] == "rejected"
    assert (
        client.patch(f"{API}/corrections/{target.correction_id}", json={"state": "applied"}).status_code
        == 400
    )
    assert client.patch(f"{API}/corrections/{target.correction_id}", json={"note": "x"}).status_code == 400
    assert client.patch(f"{API}/corrections/{'0' * 64}", json={"state": "approved"}).status_code == 404


def test_a_correction_shared_by_two_projects_needs_the_project(refs: ProjectWorld) -> None:
    """Correction ids are content hashes: a second project with the same files proposes the same
    ids, so a decision must name its project and is stored in that project only."""
    client = refs.client
    first = refs.report(refs.run_id)
    assert first.result.corrections, "the verify_bib scenario proposes corrections"
    cid = first.result.corrections[0].correction_id
    twin, _ = _project(refs.api, "twin", verify_bib.GOLDEN_DIR, (verify_bib.BIB,))
    start_run(refs.api, twin, REFS_BODY)

    ambiguous = client.patch(f"{API}/corrections/{cid}", json={"state": "approved", "note": ""})
    assert ambiguous.status_code == 400, ambiguous.text
    assert "several projects" in ambiguous.json()["detail"]
    assert client.get(f"{API}/corrections/{cid}").status_code == 400

    done = client.patch(
        f"{API}/corrections/{cid}", params={"project_id": twin}, json={"state": "approved", "note": "ok"}
    )
    assert done.status_code == 200, done.text
    assert done.json()["project_id"] == twin
    shown = client.get(f"{API}/corrections/{cid}", params={"project_id": twin}).json()
    assert shown["decision"]["state"] == "approved"
    other = client.get(f"{API}/corrections/{cid}", params={"project_id": refs.project_id}).json()
    assert other["decision"] is None

    missing = client.patch(
        f"{API}/corrections/{cid}", params={"project_id": "0000000000000000"}, json={"state": "approved"}
    )
    assert missing.status_code == 404


# ----------------------------------------------------------------------------- suppressions
def _identity(world: ProjectWorld, rule_id: str, key: str) -> str:
    report = world.report(world.run_id)
    return next(
        i.fingerprints.identity for i in report.result.issues if i.rule_id == rule_id and i.key == key
    )


def test_suppression_needs_a_justification(dedupe: ProjectWorld) -> None:
    client = dedupe.client
    url = f"{API}/projects/{dedupe.project_id}/suppressions"
    ident = _identity(dedupe, "CP-COV-002", "bogus2016")
    for body in (
        {"rule_id": "CP-COV-002", "identity": ident},
        {"rule_id": "CP-COV-002", "identity": ident, "justification": "   "},
        {"rule_id": "CP-COV-002", "key": "bogus2016", "justification": ""},
    ):
        resp = client.post(url, json=body)
        assert resp.status_code == 400, body
        assert resp.json()["code"] == "usage" and "justification" in resp.json()["detail"]
    assert client.get(url).json()["total"] == 0
    bad = [
        ({"rule_id": "not a rule", "identity": ident, "justification": "x"}, 400),
        ({"rule_id": "CP-COV-002", "identity": "abc", "justification": "x"}, 400),
        ({"rule_id": "CP-COV-002", "identity": ident, "key": "bogus2016", "justification": "x"}, 400),
        ({"rule_id": "CP-COV-002", "justification": "x"}, 400),
        ({"rule_id": "CP-COV-002", "key": "nokey", "justification": "x"}, 404),
        ({"rule_id": "CP-COV-002", "identity": ident, "justification": "x", "status": "maybe"}, 400),
        ({"rule_id": "CP-COV-002", "identity": ident, "justification": "x", "expires": "soon"}, 400),
    ]
    for body, status in bad:
        assert client.post(url, json=body).status_code == status, body
    assert client.post(f"{API}/projects/{'0' * 16}/suppressions", json=bad[0][0]).status_code in (400, 404)


def test_suppression_lifecycle_in_the_project_state(dedupe: ProjectWorld) -> None:
    client = dedupe.client
    url = f"{API}/projects/{dedupe.project_id}/suppressions"
    resp = client.post(
        url,
        json={
            "rule_id": "cp-cov-002",
            "key": "BOGUS2016",
            "justification": "Kept on purpose: cited in the appendix",
            "author": "J. Doe",
            "expires": "2099-12-31",
        },
    )
    assert resp.status_code == 201, resp.text
    created = [assert_export(i, SuppressionView) for i in resp.json()["items"]]
    assert len(created) == 1
    view = created[0]
    assert isinstance(view, SuppressionView)
    ident = _identity(dedupe, "CP-COV-002", "bogus2016")
    assert view.record.identity == ident and view.record.rule_id == "CP-COV-002"
    assert view.source == "project" and not view.expired
    assert resp.headers["location"].endswith(f"/suppressions/{view.suppression_id}")
    assert view.suppression_id == suppression_id(view.record)
    page = client.get(url).json()
    assert_page(page, SuppressionView)
    assert [i["suppression_id"] for i in page["items"]] == [view.suppression_id]
    assert all_pages(client, url, {"rule": "CP-COV-002"}) == page["items"]
    assert all_pages(client, url, {"rule": "CP-DUP-001"}) == []

    run2 = dedupe.run(DEDUPE_BODY)
    second = dedupe.report(run2)
    first = dedupe.report(dedupe.run_id)
    assert second.manifest.state.suppressions_sha256 != first.manifest.state.suppressions_sha256
    suppressed = all_pages(client, f"{API}/runs/{run2}/issues", {"suppressed": "true"})
    assert [(i["rule_id"], i["key"]) for i in suppressed] == [("CP-COV-002", "bogus2016")]
    assert suppressed[0]["suppressions"][0]["justification"] == "Kept on purpose: cited in the appendix"

    gone = client.delete(f"{url}/{view.suppression_id}")
    assert gone.status_code == 204 and gone.content == b""
    assert client.get(url).json()["total"] == 0
    assert client.delete(f"{url}/{view.suppression_id}").status_code == 404
    third = dedupe.report(dedupe.run(DEDUPE_BODY))
    assert third.manifest.state.suppressions_sha256 == first.manifest.state.suppressions_sha256

    expired = client.post(
        url,
        json={"rule_id": "CP-COV-002", "identity": ident, "justification": "old", "expires": "2001-01-01"},
    )
    assert expired.json()["items"][0]["expired"] is True


def test_suppressions_go_to_the_configured_file(dedupe: ProjectWorld) -> None:
    client = dedupe.client
    (dedupe.root / "citeproof.toml").write_text(
        '[rules]\nsuppressions_file = ".citeproof/suppressions.yaml"\n'
    )
    url = f"{API}/projects/{dedupe.project_id}/suppressions"
    stored = SuppressionRecord(
        rule_id="CP-DUP-008", identity=_identity(dedupe, "CP-DUP-008", "sparseX"), justification="state copy"
    )
    dedupe.api.services.suppressions.add(dedupe.project_id, stored)
    resp = client.post(
        url, json={"rule_id": "CP-COV-002", "key": "kriz2017", "justification": "In the appendix"}
    )
    assert resp.status_code == 201, resp.text
    view = SuppressionView.model_validate(resp.json()["items"][0])
    assert view.source == "file" and view.file == ".citeproof/suppressions.yaml"
    path = dedupe.root / ".citeproof" / "suppressions.yaml"
    records = read_suppressions(path.read_text("utf-8"))
    assert [(r.rule_id, r.identity) for r in records] == [("CP-COV-002", view.record.identity)]
    listed = all_pages(client, url)
    assert sorted((i["source"], i["record"]["rule_id"]) for i in listed) == [
        ("file", "CP-COV-002"),
        ("project", "CP-DUP-008"),
    ]
    run2 = dedupe.run(DEDUPE_BODY)
    suppressed = all_pages(client, f"{API}/runs/{run2}/issues", {"suppressed": "true"})
    assert sorted((i["rule_id"], i["key"]) for i in suppressed) == [
        ("CP-COV-002", "kriz2017"),
        ("CP-DUP-008", "sparseX"),
    ]
    assert client.delete(f"{url}/{view.suppression_id}").status_code == 204
    assert read_suppressions(path.read_text("utf-8")) == ()
    assert client.delete(f"{url}/{suppression_id(stored)}").status_code == 204
    assert client.get(url).json()["total"] == 0


# ----------------------------------------------------------------------------- baseline and compare
def _drop_entry(path: Path, key: str) -> None:
    text = path.read_text("utf-8")
    start = text.index("@article{" + key + ",")
    end = text.index("\n}\n", start) + 3
    path.write_text(
        text[:start] + text[end:] + "@misc{brandnew2024, title = {A Brand New Entry},\n"
        "  author = {Doe, Jane}, year = {2024}}\n",
        "utf-8",
    )


def test_baseline_and_compare(dedupe: ProjectWorld) -> None:
    client = dedupe.client
    pid = dedupe.project_id
    url = f"{API}/projects/{pid}/baseline"
    empty = assert_export(client.get(url).json(), BaselineView)
    assert isinstance(empty, BaselineView)
    assert empty.active is None and empty.baselines == () and not empty.file.exists
    no_baseline = client.get(f"{API}/runs/{dedupe.run_id}/compare")
    assert no_baseline.status_code == 404 and "baseline" in no_baseline.json()["detail"]

    resp = client.put(url, json={"run_id": dedupe.run_id})
    assert resp.status_code == 200, resp.text
    view = BaselineView.model_validate(resp.json())
    first = dedupe.report(dedupe.run_id)
    unsuppressed = [i for i in first.result.issues if i.severity is not Severity.OFF]
    assert view.active is not None and view.active.run_id == dedupe.run_id
    assert view.active.entries == len(
        {(i.rule_id, i.fingerprints.identity, i.fingerprints.value) for i in unsuppressed}
    )
    assert view.active.by_severity == dict(sorted(Counter(i.severity.value for i in unsuppressed).items()))
    assert view.file.path == ".citeproof/baseline.json" and view.file.exists and view.file.matches_active
    data = (dedupe.root / ".citeproof" / "baseline.json").read_bytes()
    assert hashlib.sha256(data).hexdigest() == view.active.baseline_id

    same = CompareView.model_validate(client.get(f"{API}/runs/{dedupe.run_id}/compare").json())
    assert same.baseline.source == "active" and same.baseline.baseline_id == view.active.baseline_id
    assert same.counts == {"new": 0, "unchanged": len(unsuppressed), "updated": 0, "absent": 0}

    _drop_entry(dedupe.root / "refs.bib", "kriz2017erratum")
    run2 = dedupe.run(DEDUPE_BODY)
    second = dedupe.report(run2)
    assert second.manifest.state.baseline_sha256 != first.manifest.state.baseline_sha256
    states = Counter(i.baseline_state for i in second.result.issues)
    assert states[BaselineState.NEW] >= 1 and states[BaselineState.ABSENT] >= 1

    compare = assert_export(client.get(f"{API}/runs/{run2}/compare").json(), CompareView)
    assert isinstance(compare, CompareView)
    new_keys = {i.key for i in compare.new}
    absent_keys = {i.key for i in compare.absent}
    assert "brandnew2024" in new_keys and "kriz2017erratum" in absent_keys
    assert compare.counts["new"] == states[BaselineState.NEW]
    assert compare.counts["absent"] == states[BaselineState.ABSENT]
    assert compare.counts["unchanged"] == states[BaselineState.UNCHANGED]
    by_run = CompareView.model_validate(
        client.get(f"{API}/runs/{run2}/compare", params={"baseline": dedupe.run_id}).json()
    )
    assert by_run.baseline.source == "run" and by_run.counts == compare.counts
    by_prefix = CompareView.model_validate(
        client.get(f"{API}/runs/{run2}/compare", params={"baseline": view.active.baseline_id[:10]}).json()
    )
    assert by_prefix.baseline.source == "stored" and by_prefix.counts == compare.counts
    only_new = CompareView.model_validate(
        client.get(f"{API}/runs/{run2}/compare", params={"state": "new"}).json()
    )
    assert only_new.new == compare.new and only_new.unchanged == () and only_new.counts == compare.counts
    assert client.get(f"{API}/runs/{run2}/compare", params={"state": "old"}).status_code == 400
    assert client.get(f"{API}/runs/{run2}/compare", params={"baseline": "abcdef0123"}).status_code == 404

    # the run's inputs changed: the corrected copies of the first run can no longer be produced
    stale = client.get(f"{API}/runs/{dedupe.run_id}/exports/bib-corrected")
    assert stale.status_code == 409 and stale.json()["code"] == "snapshot.integrity"

    other = client.put(url, json={"run_id": f"{'0' * 16}-1"})
    assert other.status_code == 400 and "another project" in other.json()["detail"]
    assert client.put(url, json={"run_id": f"{pid}-99"}).status_code == 404
    assert client.put(url, json={}).status_code == 400

    newer = BaselineView.model_validate(client.put(url, json={"run_id": run2}).json())
    assert newer.active is not None and newer.active.run_id == run2 and len(newer.baselines) == 2
    off = BaselineView.model_validate(client.put(url, json={"run_id": None}).json())
    assert off.active is None and len(off.baselines) == 2 and not off.file.matches_active
    third = dedupe.report(dedupe.run(DEDUPE_BODY))
    assert all(i.baseline_state is None for i in third.result.issues)


# ----------------------------------------------------------------------------- rule configuration
def test_rule_configuration_changes_the_next_run(dedupe: ProjectWorld) -> None:
    client = dedupe.client
    pid = dedupe.project_id
    url = f"{API}/projects/{pid}/rule-config"
    first = dedupe.report(dedupe.run_id)
    assert any(i.rule_id == "CP-COV-002" for i in first.result.issues)
    resp = client.put(
        url,
        json={
            "entries": [
                {"rule_id": "cp-cov-002", "disabled": True},
                {"rule_id": "CP-DUP-008", "severity": "error"},
                {"rule_id": "CP-DUP-003", "severity": None, "disabled": False},
            ]
        },
    )
    assert resp.status_code == 200, resp.text
    view = assert_export(resp.json(), RuleConfigView)
    assert isinstance(view, RuleConfigView)
    assert [(e.rule_id, e.severity, e.disabled) for e in view.entries] == [
        ("CP-COV-002", None, True),
        ("CP-DUP-008", Severity.ERROR, False),
    ]
    assert view.effective_severity_overrides == {"CP-DUP-008": Severity.ERROR}
    assert view.effective_disabled == ("CP-COV-002",)
    assert RuleConfigView.model_validate(client.get(url).json()) == view

    rules = {r["id"]: r for r in all_pages(client, f"{API}/rules", {"project": pid}, limit=200)}
    assert rules["CP-COV-002"]["disabled"] and not rules["CP-COV-002"]["active"]
    assert rules["CP-DUP-008"]["effective_severity"] == "error"
    assert rules["CP-DUP-008"]["default_severity"] == "warning"
    assert_export(rules["CP-DUP-008"], RuleView)
    detail = client.get(f"{API}/rules/CP-DUP-008", params={"project": pid}).json()
    assert detail["effective_severity"] == "error"

    run2 = dedupe.run(DEDUPE_BODY)
    second = dedupe.report(run2)
    assert second.manifest.config_hash != first.manifest.config_hash
    assert not any(i.rule_id == "CP-COV-002" for i in second.result.issues)
    assert {i.severity for i in second.result.issues if i.rule_id == "CP-DUP-008"} == {Severity.ERROR}

    for body in (
        {"entries": [{"rule_id": "CP-NOPE-001", "disabled": True}]},
        {"entries": [{"rule_id": "CP-DUP-008"}, {"rule_id": "cp-dup-008"}]},
        {"entries": [{"rule_id": "CP-DUP-008", "severity": "fatal"}]},
    ):
        assert client.put(url, json=body).status_code == 400, body
    cleared = RuleConfigView.model_validate(client.put(url, json={"entries": []}).json())
    assert cleared.entries == () and cleared.effective_disabled == ()
    third = dedupe.report(dedupe.run(DEDUPE_BODY))
    assert third.manifest.config_hash == first.manifest.config_hash
    assert third.manifest.result_hash == first.manifest.result_hash


def test_rule_configuration_can_enable_a_rule_the_project_file_disables(dedupe: ProjectWorld) -> None:
    client = dedupe.client
    (dedupe.root / "citeproof.toml").write_text('[rules]\ndisabled = ["CP-COV-002"]\n')
    url = f"{API}/projects/{dedupe.project_id}/rule-config"
    assert RuleConfigView.model_validate(client.get(url).json()).effective_disabled == ("CP-COV-002",)
    view = RuleConfigView.model_validate(
        client.put(url, json={"entries": [{"rule_id": "CP-COV-002", "disabled": False}]}).json()
    )
    assert [(e.rule_id, e.disabled) for e in view.entries] == [("CP-COV-002", False)]
    assert view.effective_disabled == ()
    run2 = dedupe.report(dedupe.run(DEDUPE_BODY))
    assert any(i.rule_id == "CP-COV-002" for i in run2.result.issues)


# ----------------------------------------------------------------------------- snapshot import
def _zip(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _members(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return {n: zf.read(n) for n in zf.namelist()}


def test_snapshot_import(dedupe: ProjectWorld) -> None:
    client = dedupe.client
    url = f"{API}/snapshots"
    before = [s["snapshot_id"] for s in all_pages(client, url)]
    bundle = verify_bib.SNAPSHOT.read_bytes()
    members = _members(bundle)

    slip = _zip({"manifest.json": members["manifest.json"], "../../outside.json": b"{}"})
    refused = client.post(f"{url}/import", content=slip, headers={"content-type": "application/octet-stream"})
    assert refused.status_code == 409 and refused.json()["code"] == "snapshot"
    assert "member name" in refused.json()["detail"]
    blob = next(n for n in members if n.startswith("blobs/"))
    tampered = _zip({**members, blob: members[blob] + b" "})
    bad_hash = client.post(f"{url}/import", content=tampered)
    assert bad_hash.status_code == 409 and bad_hash.json()["code"] == "snapshot.integrity"
    assert client.post(f"{url}/import", content=b"not a zip").status_code == 409
    assert client.post(f"{url}/import", content=b"").status_code == 400
    assert [s["snapshot_id"] for s in all_pages(client, url)] == before  # nothing was stored

    resp = client.post(f"{url}/import", params={"pin": "true"}, content=bundle)
    assert resp.status_code == 201, resp.text
    view = assert_export(resp.json(), SnapshotView)
    assert isinstance(view, SnapshotView)
    assert view.pinned and view.entries > 0 and sum(view.entries_by_kind.values()) == view.entries
    assert resp.headers["location"] == f"{API}/snapshots/{view.snapshot_id}"
    again = client.post(f"{url}/import", files={"file": ("refs.cpsnap", bundle, "application/zip")})
    assert again.status_code == 201 and again.json()["snapshot_id"] == view.snapshot_id
    assert sorted(s["snapshot_id"] for s in all_pages(client, url)) == sorted({*before, view.snapshot_id})
    assert client.get(f"{url}/{view.snapshot_id}/export").content == bundle_as_written_here(bundle)
    no_file = client.post(f"{url}/import", files={"other": ("x", b"y", "text/plain")})
    assert no_file.status_code == 400


def test_snapshot_upload_limit(tmp_path: Path) -> None:
    from citeproof.api.app import ApiSettings
    from tests.e2e.api_core.helpers import open_world

    with isolated_environment(tmp_path / "home"):
        api = open_world(
            tmp_path, settings=ApiSettings(workspace=tmp_path / "workspace", max_upload_bytes=1000)
        )
        try:
            data = verify_bib.SNAPSHOT.read_bytes()
            resp = api.client.post(f"{API}/snapshots/import", content=data)
            assert resp.status_code == 422 and "upload limit" in resp.json()["detail"]
            empty = api.client.get(f"{API}/snapshots").json()
            assert empty["total"] == 0
            assert api.client.get(f"{API}/snapshots/{'a' * 16}").status_code == 404
        finally:
            api.close()


def test_suppression_ids_ignore_justification_and_storage() -> None:
    a = SuppressionRecord(rule_id="CP-SYN-004", identity="a" * 32, justification="one")
    b = SuppressionRecord(rule_id="CP-SYN-004", identity="a" * 32, justification="two", author="x")
    c = SuppressionRecord(rule_id="CP-SYN-004", identity="a" * 32, value="b" * 32, justification="one")
    assert suppression_id(a) == suppression_id(b) != suppression_id(c)
    assert re.fullmatch(r"[0-9a-f]{16}", suppression_id(a))
