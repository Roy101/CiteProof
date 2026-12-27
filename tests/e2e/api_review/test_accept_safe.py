"""``GET /runs/{rid}/corrections/safe`` and ``POST /runs/{rid}/corrections/accept-safe``, end to
end through the TestClient (VERIFICATION_PROTOCOL.md section 14.7).

* The safe set lists only safe corrections of verified ``.bib`` entries; its digest names it.
* Accepting it approves exactly those corrections, each with its own USER evidence; accepting the
  same set again approves nothing new; a stale digest (a decision taken since, or a newer run)
  is a 409 and changes nothing.
* ``?decisions=current`` exports include the accepted fixes without a new run; without it the
  exports are byte for byte those of the run.
* A single accepted fill is reverted with ``PATCH /corrections/{cid}``.
* Another session's runs are refused like unknown ones: tests/e2e/multiuser covers every route.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from citeproof.adapters.storage.project_store import ProjectStore
from citeproof.api.routes.corrections import AcceptSafeView, SafeSetSummary
from citeproof.core.corrections.safe import safe_digest
from citeproof.model.enums import ApprovalState, CorrectionKind, EvidenceKind, Verdict
from tests.e2e.api_core.helpers import assert_export, isolated_environment
from tests.e2e.api_review.helpers import API, REFS_BODY, ProjectWorld, all_pages, open_project_world

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.slow]

_SETTLED = {Verdict.VERIFIED, Verdict.VERIFIED_WITH_CORRECTIONS}


@pytest.fixture
def refs(tmp_path: Path) -> Iterator[ProjectWorld]:
    with isolated_environment(tmp_path / "home"):
        w = open_project_world(tmp_path, "refs")
        try:
            yield w
        finally:
            w.close()


def _safe(world: ProjectWorld, run_id: str | None = None) -> SafeSetSummary:
    resp = world.client.get(f"{API}/runs/{run_id or world.run_id}/corrections/safe")
    assert resp.status_code == 200, resp.text
    view = assert_export(resp.json(), SafeSetSummary)
    assert isinstance(view, SafeSetSummary)
    return view


def _accept(world: ProjectWorld, digest: str, run_id: str | None = None, note: str = "") -> tuple[int, Any]:
    resp = world.client.post(
        f"{API}/runs/{run_id or world.run_id}/corrections/accept-safe", json={"digest": digest, "note": note}
    )
    return resp.status_code, resp.json()


def test_the_safe_set_has_only_safe_corrections_of_verified_bib_entries(refs: ProjectWorld) -> None:
    report = refs.report(refs.run_id)
    view = _safe(refs)
    assert view.latest and view.project_id == refs.project_id
    assert view.count == len(view.pending_ids) > 0
    assert view.digest == safe_digest(view.correction_ids)
    by_id = {c.correction_id: c for c in report.result.corrections}
    verdicts = {v.record_id: v.verdict for v in report.result.verifications}
    for cid in view.correction_ids:
        c = by_id[cid]
        assert c.safe and c.state is ApprovalState.PROPOSED
        assert verdicts[c.record_id] in _SETTLED
    assert set(view.correction_ids) == {c.correction_id for c in report.result.corrections if c.safe}
    assert sum(view.by_kind.values()) == sum(view.by_field.values()) == view.count
    # the list filters agree with the set
    listed = all_pages(refs.client, f"{API}/runs/{refs.run_id}/corrections", {"safe": "true"})
    assert {i["correction"]["correction_id"] for i in listed} == set(view.correction_ids)
    fills = all_pages(refs.client, f"{API}/runs/{refs.run_id}/corrections", {"kind": "fill"})
    assert all(i["correction"]["kind"] == "fill" for i in fills) and fills


@pytest.mark.parametrize(("param", "value"), [("kind", "patch"), ("safe", "maybe")])
def test_an_unknown_filter_value_is_a_400(refs: ProjectWorld, param: str, value: str) -> None:
    resp = refs.client.get(f"{API}/runs/{refs.run_id}/corrections", params={param: value})
    assert resp.status_code == 400, resp.text


def test_accepting_approves_exactly_the_set_and_is_idempotent(refs: ProjectWorld) -> None:
    client = refs.client
    view = _safe(refs)
    before_run = client.get(f"{API}/runs/{refs.run_id}/exports/bib-corrected")
    status, body = _accept(refs, view.digest, note="checked")
    assert status == 200, body
    done = assert_export(body, AcceptSafeView)
    assert isinstance(done, AcceptSafeView)
    assert set(done.approved) == set(view.pending_ids) and done.already_approved == ()
    decisions = refs.api.services.approvals.decisions(refs.project_id)
    assert {cid for cid, (state, _) in decisions.items() if state is ApprovalState.APPROVED} == set(
        view.correction_ids
    )
    # one USER evidence per approval, naming the set it came from
    listed = all_pages(client, f"{API}/runs/{refs.run_id}/corrections", {"safe": "true"})
    for item in listed:
        decision = item["decision"]
        assert decision["state"] == "approved" and decision["note"] == "checked"
        evidence = client.get(f"{API}/evidence/{decision['evidence_id']}").json()
        assert evidence["kind"] == EvidenceKind.USER.value
        raw = client.get(f"{API}/evidence/{decision['evidence_id']}/body").content
        assert b'"via":"accept_safe"' in raw and view.digest.encode() in raw

    # after: the set still names the same corrections, none of them waiting any more
    again = _safe(refs)
    assert again.digest == view.digest and again.count == 0 and again.pending_ids == ()
    status, body = _accept(refs, view.digest)
    assert status == 200 and body["approved"] == [] and set(body["already_approved"]) == set(view.pending_ids)

    # the run's own exports do not move; ?decisions=current includes the accepted fixes
    assert client.get(f"{API}/runs/{refs.run_id}/exports/bib-corrected").content == before_run.content
    current = client.get(f"{API}/runs/{refs.run_id}/exports/bib-corrected", params={"decisions": "current"})
    assert current.status_code == 200 and current.content != before_run.content
    report = refs.report(refs.run_id)
    fills = [c for c in report.result.corrections if c.correction_id in view.correction_ids]
    for c in fills:
        assert str(c.diffs[0].after).strip("{}") in current.text
    diff = client.get(f"{API}/runs/{refs.run_id}/exports/diff", params={"decisions": "current"}).text
    if any(c.kind is CorrectionKind.FILL for c in fills):
        assert "added fields (from the registry record; check them):" in diff
    review = client.get(f"{API}/runs/{refs.run_id}/exports/bib-review", params={"decisions": "current"}).text
    assert "fill:added" in review or not any(c.kind is CorrectionKind.FILL for c in fills)


def test_a_stale_digest_is_a_409_and_changes_nothing(refs: ProjectWorld) -> None:
    view = _safe(refs)
    status, body = _accept(refs, "0" * 64)
    assert status == 409, body
    assert refs.api.services.approvals.decisions(refs.project_id) == {}
    # a decision taken after the set was shown changes the set: the old digest is refused
    first = view.pending_ids[0]
    resp = refs.client.patch(f"{API}/corrections/{first}", json={"state": "rejected"})
    assert resp.status_code == 200, resp.text
    status, _ = _accept(refs, view.digest)
    assert status == 409
    fresh = _safe(refs)
    assert first not in fresh.correction_ids and fresh.digest != view.digest
    status, body = _accept(refs, fresh.digest)
    assert status == 200 and first not in body["approved"]
    states = refs.api.services.approvals.decisions(refs.project_id)
    assert states[first][0] is ApprovalState.REJECTED


def test_the_set_is_read_and_checked_inside_the_transaction_that_approves_it(
    refs: ProjectWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A decision stored by another request between the digest check and the approvals must not
    # be overwritten: the stored decisions are read inside the write transaction (BEGIN IMMEDIATE),
    # which blocks any other writer until the approvals are committed.
    seen: list[bool] = []
    original = ProjectStore.approvals

    def approvals(self: ProjectStore) -> Any:
        seen.append(self.conn.in_transaction)
        return original(self)

    view = _safe(refs)
    monkeypatch.setattr(ProjectStore, "approvals", approvals)
    status, body = _accept(refs, view.digest)
    assert status == 200, body
    assert seen and all(seen)


def test_an_older_run_cannot_be_accepted(refs: ProjectWorld) -> None:
    old = _safe(refs)
    newer = refs.run(REFS_BODY)
    assert not _safe(refs).latest and _safe(refs, newer).latest
    status, body = _accept(refs, old.digest)
    assert status == 409, body
    assert refs.api.services.approvals.decisions(refs.project_id) == {}


def test_a_malformed_digest_is_a_422_or_400(refs: ProjectWorld) -> None:
    for digest in ("", "xyz", "g" * 64):
        status, _ = _accept(refs, digest)
        assert status in (400, 422)
    assert refs.api.services.approvals.decisions(refs.project_id) == {}


def test_an_accepted_fill_is_reverted_one_by_one(refs: ProjectWorld) -> None:
    view = _safe(refs)
    report = refs.report(refs.run_id)
    fill = next(
        c
        for c in report.result.corrections
        if c.correction_id in view.pending_ids and c.kind is CorrectionKind.FILL
    )
    assert _accept(refs, view.digest)[0] == 200
    resp = refs.client.patch(f"{API}/corrections/{fill.correction_id}", json={"state": "rejected"})
    assert resp.status_code == 200, resp.text
    entry_value = str(fill.diffs[0].after).strip("{}")
    current = refs.client.get(
        f"{API}/runs/{refs.run_id}/exports/bib-corrected", params={"decisions": "current"}
    )
    start = current.text.index("{" + fill.key + ",")
    entry = current.text[start : current.text.index("\n}", start)]
    assert not re.search(rf"\n\s*{fill.diffs[0].field}\s*=", entry), entry
    assert entry_value not in entry


def test_decisions_current_is_refused_for_other_formats(refs: ProjectWorld) -> None:
    for fmt in ("json", "html", "sarif", "csv"):
        resp = refs.client.get(f"{API}/runs/{refs.run_id}/exports/{fmt}", params={"decisions": "current"})
        assert resp.status_code == 400, (fmt, resp.text)
    resp = refs.client.get(f"{API}/runs/{refs.run_id}/exports/diff", params={"decisions": "later"})
    assert resp.status_code == 400


def test_decisions_current_without_new_decisions_is_the_run_export(refs: ProjectWorld) -> None:
    for fmt in ("bib-corrected", "bib-review"):
        run = refs.client.get(f"{API}/runs/{refs.run_id}/exports/{fmt}").content
        current = refs.client.get(
            f"{API}/runs/{refs.run_id}/exports/{fmt}", params={"decisions": "current"}
        ).content
        assert current == run, fmt


def test_an_unknown_run_is_a_404(refs: ProjectWorld) -> None:
    assert refs.client.get(f"{API}/runs/no-such-run-1/corrections/safe").status_code == 404
    status, _ = _accept(refs, "0" * 64, run_id="no-such-run-1")
    assert status == 404
