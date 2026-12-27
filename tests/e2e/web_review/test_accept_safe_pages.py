"""The one-click "Accept all safe fixes" on the web pages, end to end through the TestClient.

* The corrections page shows the safe set (counts, one primary button) and the run overview
  links to it; both work without JavaScript.
* The confirmation page counts the set per kind and field and carries its digest; the POST needs
  the CSRF token, approves exactly that set and returns to the corrections page with a notice.
* A stale digest re-renders the confirmation page with a 409 and approves nothing.
* An approved added field is labelled with its registry and has a Revert button; the downloads
  linked from the pages reflect the decisions stored now.

The accessibility audit of the confirmation page runs with every page in tests/e2e/web_a11y.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from citeproof.model.enums import ApprovalState, CorrectionKind
from tests.e2e.web_review.helpers import Worlds, csrf_of, open_worlds, page

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.slow]

API = "/api/v1"


@pytest.fixture
def worlds(tmp_path: Path) -> Iterator[Worlds]:
    with open_worlds(tmp_path) as w:
        yield w


def _pending_safe(worlds: Worlds) -> list[str]:
    return [c.correction_id for c in worlds.report(worlds.refs_run).result.corrections if c.safe]


def _stored(worlds: Worlds) -> dict[str, ApprovalState]:
    decisions = worlds.review.api.services.approvals.decisions(worlds.refs)
    return {cid: state for cid, (state, _) in decisions.items()}


def _digest(text: str) -> str:
    match = re.search(r'name="digest" value="([0-9a-f]{64})"', text)
    assert match is not None, "the confirmation page carries no digest"
    return match.group(1)


def test_the_panel_the_overview_link_and_the_confirmation_page(worlds: Worlds) -> None:
    rid = worlds.refs_run
    safe = _pending_safe(worlds)
    assert safe
    queue, _ = page(worlds.client, f"/runs/{rid}/corrections")
    assert 'id="safe-title"' in queue and "Accept all safe fixes" in queue
    assert f'href="/runs/{rid}/corrections/accept-safe"' in queue
    assert queue.count('class="button primary"') == 1
    assert queue.count('<span class="badge tone-neutral">Safe fix</span>') == len(safe)
    assert "<script" not in queue.split('id="safe-title"', 1)[1].split("</section>", 1)[0]
    overview, _ = page(worlds.client, f"/runs/{rid}")
    assert f'href="/runs/{rid}/corrections/accept-safe"' in overview
    assert f"{len(safe)} safe fix" in overview

    confirm, _ = page(worlds.client, f"/runs/{rid}/corrections/accept-safe")
    assert f"Accept {len(safe)} safe fix" in confirm
    assert 'name="csrf_token"' in confirm and _digest(confirm)
    assert "<caption" in confirm and 'scope="col"' in confirm
    # each fill is listed with the registry its value comes from
    report = worlds.report(rid)
    for c in report.result.corrections:
        if c.safe and c.kind is CorrectionKind.FILL:
            assert str(c.diffs[0].after).strip("{}") in confirm
    # the values are shown, not folded away, for a short list; each table region has its own name
    assert '<details class="section" open>' in confirm
    assert 'aria-label="Scrollable table"' not in confirm
    # a fill waiting for a decision is not yet "added"
    fill = next(c for c in report.result.corrections if c.safe and c.kind is CorrectionKind.FILL)
    pending = queue.split(f'id="corr-{fill.correction_id[:16]}"', 1)[1].split("</article>", 1)[0]
    assert "From " in pending and "Added from " not in pending


def test_accepting_needs_the_csrf_token(worlds: Worlds) -> None:
    rid = worlds.refs_run
    confirm, _ = page(worlds.client, f"/runs/{rid}/corrections/accept-safe")
    digest = _digest(confirm)
    url = f"/runs/{rid}/corrections/accept-safe"
    missing = worlds.client.post(url, data={"digest": digest}, follow_redirects=False)
    assert missing.status_code == 403
    wrong = worlds.client.post(url, data={"digest": digest, "csrf_token": "x" * 43}, follow_redirects=False)
    assert wrong.status_code == 403
    forged = worlds.client.post(
        url,
        data={"digest": digest, "csrf_token": csrf_of(worlds.client, url)},
        headers={"Origin": "https://elsewhere.example", "Sec-Fetch-Site": "cross-site"},
        follow_redirects=False,
    )
    assert forged.status_code == 403
    assert _stored(worlds) == {}


def test_accept_then_revert_one_added_field(worlds: Worlds) -> None:
    rid = worlds.refs_run
    url = f"/runs/{rid}/corrections/accept-safe"
    queue = f"/runs/{rid}/corrections"
    confirm, _ = page(worlds.client, url)
    token = csrf_of(worlds.client, url)
    resp = worlds.client.post(
        url,
        data={"csrf_token": token, "digest": _digest(confirm), "note": "checked", "next": queue},
        follow_redirects=False,
    )
    assert resp.status_code == 303, resp.text
    location = resp.headers["location"]
    safe = _pending_safe(worlds)
    assert location == f"{queue}?safe={len(safe)}"
    stored = _stored(worlds)
    assert {cid for cid, s in stored.items() if s is ApprovalState.APPROVED} == set(safe)
    text, _ = page(worlds.client, location)
    assert f"{len(safe)} safe fixes accepted. The corrected .bib download includes them." in text
    # nothing waits any more: no primary button, and the confirmation page says so
    assert 'id="safe-title"' not in text
    again, _ = page(worlds.client, url)
    assert "No safe fix waits for a decision in this run." in again

    # an approved fill: labelled, with a Revert button
    report = worlds.report(rid)
    fill = next(c for c in report.result.corrections if c.safe and c.kind is CorrectionKind.FILL)
    article = text.split(f'id="corr-{fill.correction_id[:16]}"', 1)[1].split("</article>", 1)[0]
    assert "Added from " in article and "check it" in article
    assert 'value="rejected">Revert</button>' in article and 'value="approved">Approve' not in article
    assert "Revert leaves the field out of the corrected .bib" in article
    # accepting again approves nothing new, and the notice says so
    nothing, _ = page(worlds.client, f"{queue}?safe=0")
    assert "Nothing new to accept: the safe fixes were already approved." in nothing
    assert "0 safe fixes accepted" not in nothing
    # the downloads on the page reflect the stored decisions
    href = f"{API}/runs/{rid}/exports/bib-corrected?decisions=current"
    assert href in text
    value = str(fill.diffs[0].after).strip("{}")
    assert value in worlds.client.get(href).text

    resp = worlds.client.post(
        f"/corrections/{fill.correction_id}/decision",
        data={"csrf_token": token, "state": "rejected", "next": queue, "project_id": worlds.refs},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert _stored(worlds)[fill.correction_id] is ApprovalState.REJECTED
    corrected = worlds.client.get(href).text
    start = corrected.index("{" + fill.key + ",")
    assert value not in corrected[start : corrected.index("\n}", start)]


def test_a_stale_set_is_shown_again_with_a_409(worlds: Worlds) -> None:
    rid = worlds.refs_run
    url = f"/runs/{rid}/corrections/accept-safe"
    confirm, _ = page(worlds.client, url)
    token = csrf_of(worlds.client, url)
    first = _pending_safe(worlds)[0]
    worlds.client.post(
        f"/corrections/{first}/decision",
        data={"csrf_token": token, "state": "rejected", "next": url, "project_id": worlds.refs},
        follow_redirects=False,
    )
    resp = worlds.client.post(
        url, data={"csrf_token": token, "digest": _digest(confirm)}, follow_redirects=False
    )
    assert resp.status_code == 409
    assert "The safe fixes changed since this page was shown" in resp.text
    assert _digest(resp.text) != _digest(confirm)
    assert _stored(worlds) == {first: ApprovalState.REJECTED}


def test_a_malformed_digest_approves_nothing(worlds: Worlds) -> None:
    rid = worlds.refs_run
    url = f"/runs/{rid}/corrections/accept-safe"
    token = csrf_of(worlds.client, url)
    resp = worlds.client.post(url, data={"csrf_token": token, "digest": "<b>x</b>"}, follow_redirects=False)
    assert resp.status_code == 400 and "<b>x</b>" not in resp.text
    assert _stored(worlds) == {}


def test_unknown_runs_are_404_pages(worlds: Worlds) -> None:
    page(worlds.client, "/runs/no-such-run-1/corrections/accept-safe", status=404)


def test_notices_only_show_fixed_text(worlds: Worlds) -> None:
    rid = worlds.refs_run
    text, _ = page(worlds.client, f"/runs/{rid}/corrections?safe=<b>x</b>")
    assert "<b>x</b>" not in text and "accepted." not in text
