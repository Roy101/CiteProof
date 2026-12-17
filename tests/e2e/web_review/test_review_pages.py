"""The review pages over finished runs: issues, evidence, duplicates and corrections render
without JavaScript, give severity as text as well as colour, keep evidence bodies inert, and
persist correction decisions through the approval service (visible through the REST API)."""

from __future__ import annotations

import re
from collections.abc import Iterator

import pytest
from markupsafe import escape

from citeproof.model.enums import Severity
from citeproof.report.html_report import anchor_id
from tests.e2e.web_review.helpers import Worlds, csrf_of, open_worlds, page, store_evidence

SEVERITY_TEXT = {"error": "Error", "warning": "Warning", "info": "Info"}


@pytest.fixture(scope="module")
def worlds(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Worlds]:
    with open_worlds(tmp_path_factory.mktemp("web-review")) as w:
        yield w


def _review_paths(w: Worlds) -> list[str]:
    review = w.review
    paths = []
    for rid in (review.paper_run, review.dedupe_run, w.refs_run):
        paths += [f"/runs/{rid}/issues", f"/runs/{rid}/duplicates", f"/runs/{rid}/corrections"]
    return paths


def _evidence_ids(text: str) -> list[str]:
    return sorted(set(re.findall(r'href="/evidence/([0-9a-f]{64})\?run=', text)))


# ----------------------------------------------------------------------------- every page
def test_every_review_page_renders_without_javascript(worlds: Worlds) -> None:
    for path in _review_paths(worlds):
        text, checker = page(worlds.client, path)
        tags = [t for t, _ in checker.tags]
        assert {"header", "nav", "main", "footer"} <= set(tags), path
        assert 'class="skip-link" href="#main"' in text
        assert checker.headings.count(1) == 1, path
        for tag, attrs in checker.tags:
            if tag == "script":
                assert str(attrs.get("src", "")).startswith("/static/js/") and "defer" in attrs
            assert "style" not in attrs, (path, tag)
            if tag == "th":
                assert attrs.get("scope") in ("col", "row"), (path, attrs)
        # every heading level follows the previous one without skipping
        for before, after in zip(checker.headings, checker.headings[1:], strict=False):
            assert after <= before + 1, (path, checker.headings)


def test_run_navigation_marks_the_review_page(worlds: Worlds) -> None:
    rid = worlds.refs_run
    report = worlds.report(rid)
    text, _ = page(worlds.client, f"/runs/{rid}")
    for suffix in ("issues", "duplicates", "corrections"):
        assert f'href="/runs/{rid}/{suffix}"' in text
    issues = sum(1 for i in report.result.issues if i.severity is not Severity.OFF)
    text, _ = page(worlds.client, f"/runs/{rid}/issues")
    assert (
        f'<a href="/runs/{rid}/issues" aria-current="page">Issues</a><span class="count">{issues}</span>'
        in text
    )
    text, _ = page(worlds.client, f"/runs/{rid}/corrections")
    assert f'<a href="/runs/{rid}/corrections" aria-current="page">Corrections</a>' in text


def test_unknown_runs_and_evidence_are_html_404_pages(worlds: Worlds) -> None:
    for path in ("/runs/nope/issues", "/runs/nope/corrections", "/runs/nope/duplicates"):
        text, _ = page(worlds.client, path, status=404)
        assert "Not found" in text
    text, _ = page(worlds.client, "/evidence/" + "0" * 64, status=404)
    assert "not in the local evidence store" in text
    text, _ = page(worlds.client, "/evidence/not-an-id", status=404)
    assert "64 hexadecimal digits" in text


# ----------------------------------------------------------------------------- issues
def test_issues_list_every_issue_with_severity_as_text(worlds: Worlds) -> None:
    rid = worlds.refs_run
    report = worlds.report(rid)
    issues = [i for i in report.result.issues if i.severity is not Severity.OFF]
    text, checker = page(worlds.client, f"/runs/{rid}/issues")
    rows = re.findall(r'<tr data-severity="(error|warning|info)"[ >]', text)
    assert len(rows) == len(issues)
    # severity always as text next to the colour: every badge says its severity in words
    badges = re.findall(r'<span class="badge tone-(\w+)" data-severity="(\w+)">([^<]*)</span>', text)
    assert badges
    for tone, severity, label in badges:
        assert label == SEVERITY_TEXT[severity]
        assert tone == {"error": "error", "warning": "warning", "info": "info"}[severity]
    # rule ids, messages, locations and identity fingerprints are listed
    for issue in issues[:10]:
        assert issue.rule_id in text
        assert str(escape(str(issue.message))) in text
        assert issue.fingerprints.identity[:12] in text
    assert ">refs.bib:" in text
    table = next(a for t, a in checker.tags if t == "table" and a.get("id") == "issues-table")
    assert {"data-sortable", "data-keynav", "data-filterable"} <= set(table)
    # filter form is a GET form with labelled controls
    assert 'method="get" action="/runs/' in text and '<label for="iss-severity">Severity</label>' in text
    # every filter control is set in the text font, the rule select too
    selects = [a for t, a in checker.tags if t == "select"]
    assert {str(a.get("id")) for a in selects} >= {"iss-severity", "iss-rule", "iss-category"}
    assert all("mono" not in str(a.get("class", "")) for a in selects)


def test_issue_filters(worlds: Worlds) -> None:
    rid = worlds.refs_run
    report = worlds.report(rid)
    issues = [i for i in report.result.issues if i.severity is not Severity.OFF]
    total = len(issues)
    errors = sum(1 for i in issues if i.severity is Severity.ERROR)
    text, _ = page(worlds.client, f"/runs/{rid}/issues?severity=error")
    assert f"{errors} of {total} issues match." in text
    assert len(re.findall(r'<tr data-severity="error"[ >]', text)) == errors
    assert '<tr data-severity="warning"' not in text

    rule = issues[0].rule_id
    by_rule = sum(1 for i in issues if i.rule_id == rule)
    text, _ = page(worlds.client, f"/runs/{rid}/issues?rule={rule.lower()}")
    assert f"{by_rule} of {total} issues match." in text

    category = issues[0].category.value
    by_category = sum(1 for i in issues if i.category.value == category)
    text, _ = page(worlds.client, f"/runs/{rid}/issues?category={category}")
    assert f"{by_category} of {total} issues match." in text

    text, _ = page(worlds.client, f"/runs/{rid}/issues?q=wakefield1998")
    assert f"of {total} issues match." in text and "wakefield1998" in text

    text, _ = page(worlds.client, f"/runs/{rid}/issues?q=no-such-thing-anywhere")
    assert "No issue matches the filter." in text and ">Clear</a>" in text

    text, _ = page(worlds.client, f"/runs/{rid}/issues?suppressed=yes")
    assert "No issue matches the filter." in text
    text, _ = page(worlds.client, f"/runs/{rid}/issues?suppressed=no")
    assert f"{total} of {total} issues match." in text

    # unknown filter values are ignored, never echoed
    text, _ = page(worlds.client, f"/runs/{rid}/issues?severity=<script>&category=nope")
    assert "<script>" not in text and f"{total} issues, most serious first" in text


def test_severities_with_no_issue_are_collapsed_into_one_line(worlds: Worlds) -> None:
    rid = worlds.review.dedupe_run
    report = worlds.report(rid)
    present = {i.severity for i in report.result.issues if i.severity is not Severity.OFF}
    text, _ = page(worlds.client, f"/runs/{rid}/issues")
    summary = text.split('<div class="page-title">', 1)[1].split("</div>", 1)[0]
    for severity in (Severity.ERROR, Severity.WARNING, Severity.INFO):
        badge = f'data-severity="{severity.value}"'
        if severity in present:
            assert badge in summary
        else:
            assert badge not in summary
    missing = [s for s in (Severity.ERROR, Severity.WARNING, Severity.INFO) if s not in present]
    if missing:
        assert re.search(r"No [a-z ]+ issues\.", summary), summary


def test_issue_links_lead_to_references_and_evidence_of_the_run(worlds: Worlds) -> None:
    rid = worlds.refs_run
    text, checker = page(worlds.client, f"/runs/{rid}/issues")
    refs = [h for h in checker.hrefs if h.startswith(f"/runs/{rid}/references/")]
    assert refs
    for href in sorted(set(refs))[:3]:
        page(worlds.client, href)
    evidence = _evidence_ids(text)
    assert evidence
    # anchors of the static report never leak into the web pages
    assert not [h for h in checker.hrefs if h.startswith("#ref-")]


# ----------------------------------------------------------------------------- evidence
def test_evidence_page_shows_what_was_sent_and_the_result(worlds: Worlds) -> None:
    rid = worlds.refs_run
    text, _ = page(worlds.client, f"/runs/{rid}/corrections")
    ids = _evidence_ids(text)
    assert ids
    evidence_id = ids[0]
    text, checker = page(worlds.client, f"/evidence/{evidence_id}?run={rid}")
    assert "What was sent" in text and "Only an identifier" in text
    assert re.search(r'<dt>Request</dt><dd class="mono">GET https://', text)
    assert "Response body" in text and "Fields read from the response" in text
    assert evidence_id in text  # full hash shown
    assert re.search(
        r'<span class="badge tone-(verified|warning|neutral)">(Found|Not found|Unavailable)</span>', text
    )
    # in the context of a run: run navigation, and what in the run relies on the evidence
    assert "Used in run 1" in text
    assert f'href="/runs/{rid}/references/' in text
    assert any(t == "pre" for t, _ in checker.tags)
    # without a run the page still works
    text, _ = page(worlds.client, f"/evidence/{evidence_id}")
    assert "Used in run" not in text


def test_query_parameters_are_listed_one_per_row(worlds: Worlds) -> None:
    store = worlds.review.api.services.env.user_store
    assert store is not None
    evidence = store_evidence(store, b'{"message":{"DOI":"10.1234/xss"}}', "application/json")
    text, _ = page(worlds.client, f"/evidence/{evidence.evidence_id}")
    assert '<th scope="row" class="mono">rows</th><td class="mono">1</td>' in text
    assert '<th scope="row" class="mono">select</th><td class="mono">DOI</td>' in text
    assert "Formatted JSON" in text
    assert "&#34;DOI&#34;: &#34;10.1234/xss&#34;" in text or '"DOI": "10.1234/xss"' in text


def test_evidence_body_is_never_rendered_as_html(worlds: Worlds) -> None:
    store = worlds.review.api.services.env.user_store
    assert store is not None
    body = b'<script>alert("pwned")</script><img src=x onerror=alert(1)><b>bold</b>'
    evidence = store_evidence(store, body, "text/html")
    text, checker = page(worlds.client, f"/evidence/{evidence.evidence_id}")
    assert "<script>alert" not in text
    assert "<img src=x" not in text and "<b>bold</b>" not in text
    assert "&lt;script&gt;alert(&#34;pwned&#34;)&lt;/script&gt;" in text
    assert "&lt;img src=x onerror=alert(1)&gt;" in text
    # the only scripts are the page's own external files, and no element came from the body
    scripts = [a for t, a in checker.tags if t == "script"]
    assert all(str(a.get("src", "")).startswith("/static/js/") for a in scripts)
    assert not [a for t, a in checker.tags if t in ("img", "b")]
    assert not any("onerror" in a for _, a in checker.tags)


# ----------------------------------------------------------------------------- duplicates
def test_duplicates_page_shows_classes_members_pairs_and_the_migration_map(worlds: Worlds) -> None:
    rid = worlds.review.dedupe_run
    report = worlds.report(rid)
    groups = report.result.duplicate_groups
    assert groups
    text, checker = page(worlds.client, f"/runs/{rid}/duplicates")
    for g in groups:
        assert f'id="{anchor_id("dup", g.group_id)}"' in text
        assert g.cls.value.capitalize() in text
        for member in g.members:
            assert member.logical_key in text
    assert "Pair evidence" in text and "Why canonical" in text and "Canonical entry" in text
    assert "Consolidated fields" in text
    migrations = report.result.key_migration_map.migrations if report.result.key_migration_map else ()
    if migrations:
        assert "Key migration map" in text
        for m in migrations:
            assert f'<th scope="row" class="mono">{escape(m.from_key)}</th>' in text
    # the group index links to each group on the same page
    group_links = [h for h in checker.hrefs if h.startswith("#dup-")]
    assert len(group_links) == len(groups)
    for href in group_links:
        assert href[1:] in checker.ids
    # members link to the reference pages of the run
    assert f'href="/runs/{rid}/references/' in text


def test_duplicates_page_of_a_run_without_duplicates(worlds: Worlds) -> None:
    rid = worlds.review.paper_run
    report = worlds.report(rid)
    text, _ = page(worlds.client, f"/runs/{rid}/duplicates")
    if not report.result.duplicate_groups:
        assert "No duplicate entries were found." in text


# ----------------------------------------------------------------------------- corrections
def test_corrections_queue_lists_every_correction_with_its_evidence(worlds: Worlds) -> None:
    rid = worlds.refs_run
    report = worlds.report(rid)
    corrections = report.result.corrections
    assert corrections
    text, checker = page(worlds.client, f"/runs/{rid}/corrections")
    assert f"{len(corrections)} corrections." in text
    for c in corrections:
        assert f'id="corr-{c.correction_id[:16]}"' in text
        assert f'action="/corrections/{c.correction_id}/decision"' in text
        assert f'value="{c.correction_id}" form="bulk-form"' in text
    # each selection box has a label; the bulk form has the CSRF token and no default selection
    boxes = [
        a
        for t, a in checker.tags
        if t == "input" and a.get("type") == "checkbox" and a.get("name") == "correction"
    ]
    assert len(boxes) == len(corrections)
    assert all("checked" not in a for a in boxes)
    labelled = {a.get("for") for t, a in checker.tags if t == "label"}
    assert all(a.get("id") in labelled for a in boxes)
    # downloads of the corrected and review .bib and the diff
    for fmt in ("bib-corrected", "bib-review", "diff"):
        assert f"/api/v1/runs/{rid}/exports/{fmt}" in text
    assert "/static/js/diff.js" in text


def test_each_correction_names_the_file_of_its_record(worlds: Worlds) -> None:
    rid = worlds.refs_run
    report = worlds.report(rid)
    paths = {r.record_id: r.location.path for r in report.result.records}
    text, _ = page(worlds.client, f"/runs/{rid}/corrections")
    for c in report.result.corrections:
        start = text.index(f'id="corr-{c.correction_id[:16]}-title"')
        head = text[start : text.index("</h3>", start)]
        name = (paths[c.record_id] or "").rsplit("/", 1)[-1]
        assert f'<span class="source-tag">{name}</span>' in head
        # the file tag and the chips after it are separate words, never touching boxes
        assert "</span><span" not in head
    assert "automatic fixes of the .bib entries" in text


def test_corrections_without_any_say_so(worlds: Worlds) -> None:
    rid = worlds.review.dedupe_run
    text, _ = page(worlds.client, f"/runs/{rid}/corrections")
    assert 'id="bulk-form"' not in text
    assert "No corrections" in text or "did not plan any" in text


def _decision(worlds: Worlds, cid: str) -> str:
    resp = worlds.client.get(f"/api/v1/corrections/{cid}")
    assert resp.status_code == 200, resp.text
    return str(resp.json()["decision"])


def test_approve_and_reject_one_correction_from_the_queue(worlds: Worlds) -> None:
    rid = worlds.refs_run
    queue = f"/runs/{rid}/corrections"
    cid = sorted(c.correction_id for c in worlds.report(rid).result.corrections)[0]
    token = csrf_of(worlds.client, queue)
    resp = worlds.client.post(
        f"/corrections/{cid}/decision",
        data={
            "csrf_token": token,
            "state": "approved",
            "note": "checked by hand",
            "next": queue,
            "project_id": worlds.refs,
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"].startswith(f"{queue}?notice=approved#corr-{cid[:16]}")
    assert "approved" in _decision(worlds, cid)
    text, _ = page(worlds.client, f"{queue}?notice=approved")
    assert "Correction approved." in text
    block = text.split(f'id="corr-{cid[:16]}"', 1)[1].split("</article>", 1)[0]
    assert ">Approved</span>" in block and "Note: checked by hand" in block
    assert 'value="proposed">Withdraw decision' in block
    # the filter for approved corrections shows it
    text, _ = page(worlds.client, f"{queue}?state=approved")
    assert f'id="corr-{cid[:16]}"' in text
    assert "1 of " in text

    resp = worlds.client.post(
        f"/corrections/{cid}/decision",
        data={"csrf_token": token, "state": "rejected", "next": queue, "project_id": worlds.refs},
        follow_redirects=False,
    )
    assert resp.status_code == 303 and "rejected" in _decision(worlds, cid)
    resp = worlds.client.post(
        f"/corrections/{cid}/decision",
        data={"csrf_token": token, "state": "proposed", "next": queue, "project_id": worlds.refs},
        follow_redirects=False,
    )
    assert resp.status_code == 303 and _decision(worlds, cid) in ("None", "")


def test_bulk_decisions_need_an_explicit_selection(worlds: Worlds) -> None:
    rid = worlds.refs_run
    queue = f"/runs/{rid}/corrections"
    ids = sorted(c.correction_id for c in worlds.report(rid).result.corrections)
    before = {cid: _decision(worlds, cid) for cid in ids}
    token = csrf_of(worlds.client, queue)
    # nothing selected: refused, and nothing changes
    resp = worlds.client.post(
        f"{queue}/decisions", data={"csrf_token": token, "state": "approved", "next": queue}
    )
    assert resp.status_code == 400
    assert "without an explicit selection" in resp.text
    assert {cid: _decision(worlds, cid) for cid in ids} == before
    # a correction of another run is refused as a whole
    resp = worlds.client.post(
        f"{queue}/decisions",
        data={"csrf_token": token, "state": "approved", "correction": [ids[0], "f" * 64]},
        follow_redirects=False,
    )
    assert resp.status_code == 400
    assert {cid: _decision(worlds, cid) for cid in ids} == before
    # an unknown state is refused
    resp = worlds.client.post(
        f"{queue}/decisions",
        data={"csrf_token": token, "state": "delete", "correction": [ids[0]]},
        follow_redirects=False,
    )
    assert resp.status_code == 400
    # without the CSRF token nothing happens
    resp = worlds.client.post(
        f"{queue}/decisions", data={"state": "approved", "correction": ids[:2]}, follow_redirects=False
    )
    assert resp.status_code == 403
    assert {cid: _decision(worlds, cid) for cid in ids} == before


def test_bulk_approve_and_reject_persist_through_the_approval_service(worlds: Worlds) -> None:
    rid = worlds.refs_run
    queue = f"/runs/{rid}/corrections"
    ids = sorted(c.correction_id for c in worlds.report(rid).result.corrections)
    chosen, others = ids[:2], ids[2:]
    before = {cid: _decision(worlds, cid) for cid in others}
    token = csrf_of(worlds.client, queue)
    resp = worlds.client.post(
        f"{queue}/decisions",
        data={"csrf_token": token, "state": "approved", "note": "bulk", "correction": chosen, "next": queue},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    location = resp.headers["location"]
    assert location.startswith(f"{queue}?bulk=approved&count=2")
    for cid in chosen:
        assert "approved" in _decision(worlds, cid)
    assert {cid: _decision(worlds, cid) for cid in others} == before
    text, _ = page(worlds.client, location)
    assert "2 corrections approved." in text
    # the same decisions are what the approval service holds for the project
    stored = worlds.review.api.services.approvals.decisions(worlds.refs)
    assert all(stored[cid][0].value == "approved" for cid in chosen)

    resp = worlds.client.post(
        f"{queue}/decisions",
        data={"csrf_token": token, "state": "rejected", "correction": chosen[:1], "next": queue},
        follow_redirects=False,
    )
    assert resp.status_code == 303 and "rejected" in _decision(worlds, chosen[0])
    text, _ = page(worlds.client, resp.headers["location"])
    assert "1 correction rejected." in text
    # an off-site return address is never followed
    resp = worlds.client.post(
        f"{queue}/decisions",
        data={"csrf_token": token, "state": "proposed", "correction": chosen, "next": "//elsewhere.example/"},
        follow_redirects=False,
    )
    assert resp.status_code == 303 and resp.headers["location"].startswith(f"{queue}?bulk=proposed")
    for cid in chosen:
        assert _decision(worlds, cid) in ("None", "")


def test_bulk_notice_only_shows_fixed_text(worlds: Worlds) -> None:
    rid = worlds.refs_run
    text, _ = page(worlds.client, f"/runs/{rid}/corrections?bulk=<b>x</b>&count=3")
    assert "<b>x</b>" not in text and 'role="status"' not in text
    text, _ = page(worlds.client, f"/runs/{rid}/corrections?bulk=approved&count=abc")
    assert 'class="notice' not in text


# ----------------------------------------------------------------------------- printed copies
def _printed_copies(worlds: Worlds, rid: str) -> set[str]:
    from citeproof.report.html_report import build_view
    from citeproof.web.views import printed_copy_ids

    return set(printed_copy_ids(build_view(worlds.report(rid))))


def test_findings_on_printed_copies_are_grouped_after_the_entries(worlds: Worlds) -> None:
    rid = worlds.review.paper_run
    printed = _printed_copies(worlds, rid)
    assert printed, "the paper run has .bbl items aligned with .bib entries"
    text, _ = page(worlds.client, f"/runs/{rid}/issues")
    main = text.split('id="printed-issues-title"', 1)[0]
    report = worlds.report(rid)
    on_copies = [
        i
        for i in report.result.issues
        if i.record_id in printed
        and i.category.value not in ("style", "coverage")
        and i.severity is not Severity.OFF
    ]
    if on_copies:
        assert '<details class="printed-issues">' in text
        assert "On the printed copies of these entries" in text
    # a finding that proposes no value shows the value as written, never as a deletion
    style_rows = re.findall(r'<tr[^>]*data-rule="CP-STYLE-003"[^>]*>.*?</tr>', main, flags=re.S)
    for row in style_rows:
        assert "<del" not in row, row
    if any(i.rule_id == "CP-STYLE-003" for i in report.result.issues):
        assert style_rows and all("As written:" in row for row in style_rows)


def test_corrections_of_printed_copies_have_no_decision_form(worlds: Worlds) -> None:
    rid = worlds.review.paper_run
    printed = _printed_copies(worlds, rid)
    report = worlds.report(rid)
    text, _ = page(worlds.client, f"/runs/{rid}/corrections")
    for c in report.result.corrections:
        if c.record_id in printed:
            assert "Printed list only" in text
            assert f'action="/corrections/{c.correction_id}/decision"' not in text
        else:
            assert f'id="corr-{c.correction_id[:16]}"' in text
    # each record of the review list appears once
    review = (
        text.split('id="review-table"', 1)[1].split("</table>", 1)[0] if 'id="review-table"' in text else ""
    )
    rows = re.findall(
        r"<tr>\s*<th scope=\"row\">(.*?)</th>\s*<td class=\"nowrap\">(.*?)</td>", review, flags=re.S
    )
    assert len(rows) == len(set(rows))
